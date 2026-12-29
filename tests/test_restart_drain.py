"""重启不打断正在跑的轮次（codexreply，主人 12-08）：收到 SIGTERM 等手上的轮次跑完再退；
被强杀时正在跑的记在 inflight.json，下次启动接着原对话办。不起子进程、不调 Codex。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import signal
import threading
import time
import unittest
from unittest import mock

from odo import codexreply  # noqa: E402


def done(stdout="", code=0):
    return mock.Mock(returncode=code, stdout=stdout, stderr="")


class InflightTest(unittest.TestCase):
    def setUp(self):
        codexreply._inflight_save({})

    def test_run_records_thread_then_drops(self):
        seen = {}

        def fake(prompt, session, dry, timeout, tag, name, effort, **kw):
            seen["before"] = dict(codexreply._inflight_load())
            kw["on_thread"]("th_new")
            seen["after_thread"] = dict(codexreply._inflight_load())
            return 0, "th_new", "结果：已回复｜办完"
        with mock.patch.object(codexreply, "_run_codex", side_effect=fake), \
                mock.patch.object(codexreply, "_run_record"), \
                mock.patch.object(codexreply, "_note_passive_health"), \
                mock.patch.object(codexreply, "_note_thread"):
            codexreply.run_codex("p", None, name="odo--在办--#421 核库存", meta={"chat_id": "oc_c", "trigger": "todo"})
        (rid, row), = seen["before"].items()
        self.assertEqual(row["trigger"], "todo")
        self.assertEqual(row["thread"], "")
        self.assertEqual(seen["after_thread"][rid]["thread"], "th_new")
        self.assertEqual(codexreply._inflight_load(), {})

    def test_error_is_not_interruption(self):
        with mock.patch.object(codexreply, "_run_codex", side_effect=RuntimeError("boom")), \
                mock.patch.object(codexreply, "_run_record"):
            with self.assertRaises(RuntimeError):
                codexreply.run_codex("p", None, name="odo--在办--x", meta={"trigger": "todo"})
        self.assertEqual(codexreply._inflight_load(), {})

    def test_dry_run_not_recorded(self):
        with mock.patch.object(codexreply, "_run_codex", return_value=(0, "t", "结果：x")) as rc, \
                mock.patch.object(codexreply, "_note_thread"):
            codexreply.run_codex("p", None, dry=True, name="odo--回复--x")
        self.assertIsNone(rc.call_args.kwargs["on_thread"])
        self.assertEqual(codexreply._inflight_load(), {})


class RecoverTest(unittest.TestCase):
    def setUp(self):
        codexreply._inflight_save({})

    def _recover(self, rows, state=None):
        codexreply._inflight_save(rows)
        st = state or {"chats": {}}
        saved = {}
        with mock.patch.object(codexreply, "_run_record") as rr, \
                mock.patch.object(codexreply, "load_state", return_value=st), \
                mock.patch.object(codexreply, "save_state", side_effect=lambda s: saved.update(s)), \
                mock.patch.object(codexreply, "commit_notes"), \
                mock.patch.object(codexreply, "log"), \
                mock.patch.object(codexreply, "run_codex", return_value=(0, "th", "结果：已回复｜办完")) as rc:
            threads = codexreply.recover_interrupted()
            for t in threads:
                t.join(5)
        return rr, rc, saved, threads

    def test_todo_run_resumes_same_thread(self):
        rr, rc, _, threads = self._recover({"r1": {"name": "odo--在办--林小澄（Tess） 3 件", "trigger": "todo", "thread": "th_todo",
                                                   "effort": "high", "chat_id": ""}})
        self.assertEqual(len(threads), 1)
        prompt, thread = rc.call_args.args[:2]
        self.assertEqual(thread, "th_todo")
        self.assertIn("别重发", prompt)
        self.assertEqual(rc.call_args.kwargs["meta"]["trigger"], "restart_resume")
        self.assertIn("interrupted", rr.call_args_list[0].args)
        self.assertEqual(codexreply._inflight_load(), {})

    def test_message_run_pins_thread_for_next_reply(self):
        rr, rc, saved, threads = self._recover(
            {"r2": {"name": "odo--回复--林小澄（Tess）--续 12-08 18:14", "trigger": "message:crm", "thread": "th_msg", "chat_id": "oc_c"}},
            state={"chats": {"oc_c": {"session": "th_old", "via": "app"}}})
        rc.assert_not_called()
        self.assertEqual(threads, [])
        self.assertEqual(saved["chats"]["oc_c"]["session"], "th_msg")

    def test_no_thread_yet_just_closes(self):
        rr, rc, _, threads = self._recover({"r3": {"name": "odo--在办--x", "trigger": "todo", "thread": ""}})
        rc.assert_not_called()
        self.assertEqual(threads, [])
        rr.assert_called_once()

    def test_nothing_left(self):
        rr, rc, _, threads = self._recover({})
        rr.assert_not_called()
        self.assertEqual(threads, [])


class DrainTest(unittest.TestCase):
    def tearDown(self):
        codexreply._work[:] = []
        codexreply._recovering[:] = []
        codexreply._DRAIN.clear()

    def test_waits_for_running_turn(self):
        t = threading.Thread(target=time.sleep, args=(0.5,))
        t.start()
        codexreply._work[:] = [t]
        with mock.patch.object(codexreply, "odo", return_value=done("[]")), \
                mock.patch.object(codexreply, "log"), \
                mock.patch.object(codexreply, "release_run") as rel:
            with self.assertRaises(SystemExit) as cm:
                codexreply.drain_and_exit(max_wait=10)
        self.assertEqual(cm.exception.code, 0)
        self.assertFalse(t.is_alive())
        rel.assert_called_once()

    def test_gives_up_after_max_wait(self):
        stop = threading.Event()
        t = threading.Thread(target=stop.wait, args=(30,), daemon=True)
        t.start()
        codexreply._work[:] = [t]
        logs = []
        try:
            with mock.patch.object(codexreply, "odo", return_value=done("[]")), \
                    mock.patch.object(codexreply, "log", side_effect=logs.append), \
                    mock.patch.object(codexreply, "release_run"):
                with self.assertRaises(SystemExit):
                    codexreply.drain_and_exit(max_wait=1)
        finally:
            stop.set()
        self.assertTrue(any("下次启动接着" in x for x in logs))

    def test_queued_todo_not_started_after_drain(self):
        """排在同一个人后面等锁的在办：轮到它时已经要重启，就放回去，不开新一轮"""
        codexreply._DRAIN.set()
        calls = []
        with mock.patch.object(codexreply, "run_person") as rp, \
                mock.patch.object(codexreply, "chat_turn", return_value=mock.MagicMock()), \
                mock.patch.object(codexreply, "odo", side_effect=lambda *a, **k: calls.append(a) or done()), \
                mock.patch.object(codexreply, "log"):
            codexreply._run_todos([{"id": 532, "chat_id": "oc_x", "for_open_id": "ou_x"}], False)
        rp.assert_not_called()
        self.assertIn(("todo", "release", "532"), calls)

    def test_queue_releases_claimed_left_after_drain(self):
        """一批认领下来的在办串着跑，跑到一半收到重启信号：没轮到的都放回去，不留到认领过期"""
        items = [{"id": 1, "chat_id": "oc_a", "for_name": "甲"},
                 {"id": 2, "chat_id": "oc_b", "for_name": "乙"},
                 {"id": 3, "chat_id": "oc_b", "for_name": "乙"},
                 {"id": 4, "chat_id": "oc_c", "for_name": "丙"}]
        ran, calls = [], []

        def fake_run(group, dry, **kw):
            ran.append([t["id"] for t in group])
            codexreply._DRAIN.set()   # 跑第一个人时收到重启信号
        with mock.patch.object(codexreply, "_run_todos", side_effect=fake_run), \
                mock.patch.object(codexreply, "odo", side_effect=lambda *a, **k: calls.append(a) or done()), \
                mock.patch.object(codexreply, "log"):
            codexreply.run_todo_queue(items, False)
        self.assertEqual(ran, [[1]])
        self.assertEqual(calls, [("todo", "release", "2"), ("todo", "release", "3"), ("todo", "release", "4")])

    def test_queue_runs_all_without_drain(self):
        items = [{"id": 1, "chat_id": "oc_a", "for_name": "甲"}, {"id": 2, "chat_id": "oc_b", "for_name": "乙"}]
        with mock.patch.object(codexreply, "_run_todos") as rt, \
                mock.patch.object(codexreply, "in_work_hours", return_value=True), \
                mock.patch.object(codexreply, "_due_todos", return_value=[]), \
                mock.patch.object(codexreply, "odo") as o:
            codexreply.run_todo_queue(items, False)
        self.assertEqual(rt.call_count, 2)
        o.assert_not_called()

    def _queue(self, items, clicks, **kw):
        """clicks：每办完一组后 _due_todos 依次返回的（异常就抛）；返回 (办的顺序, 每次带的参数)"""
        ran, asked, clicks = [], [], list(clicks)

        def due(*a):
            asked.append(a)
            got = clicks.pop(0) if clicks else []
            if isinstance(got, Exception):
                raise got
            return got
        with mock.patch.object(codexreply, "_run_todos", side_effect=lambda g, dry, **k: ran.append([t["id"] for t in g])), \
                mock.patch.object(codexreply, "in_work_hours", return_value=kw.pop("work", True)), \
                mock.patch.object(codexreply, "_due_todos", side_effect=due), mock.patch.object(codexreply, "log"):
            codexreply.run_todo_queue(items, False, **kw)
        return ran, asked

    def test_clicked_cuts_in_next(self):
        """办完手上这组就轮到它，同一个人剩下的并在一起"""
        T = lambda i, who, **k: {"id": i, "chat_id": f"oc_{who}", "for_name": who, **k}
        items = [T(1, "甲"), T(2, "乙"), T(3, "丙"), T(4, "丁")]
        ran, asked = self._queue(items, [[T(9, "戊", clicked=True)]])
        self.assertEqual(ran, [[1], [9], [2], [3], [4]], "没领过的插进来")
        self.assertEqual(asked[0], ("--no-handoff", "--clicked-only", "--waiting", "2,3,4"))
        ran, _ = self._queue(items, [[T(4, "丁", clicked=True)]])
        self.assertEqual(ran, [[1], [4], [2], [3]], "领了没轮到的提前，不办两遍")
        ran, _ = self._queue(items, [[T(9, "丙", clicked=True)]])
        self.assertEqual(ran, [[1], [9, 3], [2], [4]], "同一个人的并到一起")
        ran, _ = self._queue([T(1, "甲"), T(2, "乙", clicked=True)], [])
        self.assertEqual(ran, [[2], [1]], "一开始就点了的排最前")

    def test_cut_in_failure_and_off_hours_keep_order(self):
        T = lambda i: {"id": i, "chat_id": f"oc_{i}", "for_name": f"人{i}"}
        for bad in (None, RuntimeError("服务端超时")):
            self.assertEqual(self._queue([T(1), T(2), T(3)], [bad, bad])[0], [[1], [2], [3]])
        self.assertEqual(self._queue([T(1), T(2)], [], work=False), ([[1], [2]], []), "下班了不插新的")
        self.assertEqual(self._queue([T(1), T(2)], [], night=True), ([[1], [2]], []))

    def test_signal_only_marks(self):
        codexreply._on_stop_signal(signal.SIGTERM, None)
        self.assertTrue(codexreply._DRAIN.is_set())


class RestartCommandTest(unittest.TestCase):
    def test_sends_sigterm_and_returns(self):
        os.makedirs(codexreply.DATA, exist_ok=True)
        with open(codexreply._mark_path(), "w") as f:
            json.dump({"pid": 424242}, f)
        try:
            with mock.patch.object(codexreply, "_alive", return_value=True), \
                    mock.patch.object(codexreply.os, "kill") as kill, \
                    mock.patch("builtins.print"):
                self.assertEqual(codexreply.request_restart(), 0)
            kill.assert_called_once_with(424242, signal.SIGTERM)
        finally:
            codexreply.release_run()

    def test_not_running(self):
        codexreply.release_run()
        with mock.patch("builtins.print"), mock.patch.object(codexreply.os, "kill") as kill:
            self.assertEqual(codexreply.request_restart(), 1)
        kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
