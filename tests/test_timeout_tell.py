"""Codex 那一轮超时：先等在办接上，30 分钟还没接上才告诉主人（主人 11-30）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import codexreply, pending, store, todos  # noqa: E402


class PickedUpTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "chats", "todos"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()
        store.register_chat("oc_p", "t", chat_mode="p2p", peer_open_id="ou_p")
        store.register_chat("oc_g", "t", chat_mode="group")

    def _send(self, chat, at, **k):
        store.log_send(**{**dict(message_id=f"om_{at}", chat_id=chat, msg_type="text", content="{}", flow="crm.x", owner="codex", sent_at=at), **k})

    def test_send_after_timeout_counts(self):
        self._send("oc_p", 90)
        self.assertIsNone(pending.picked_up("oc_p", "om_q", 100), "超时之前发的不算")
        self._send("oc_p", 110, owner="local_x")
        self.assertIsNone(pending.picked_up("oc_p", "om_q", 100), "别的会话发的不算")
        self._send("oc_p", 120)
        self.assertEqual(pending.picked_up("oc_p", "om_q", 100), "send")

    def test_group_needs_quote(self):
        self._send("oc_g", 120)
        self.assertIsNone(pending.picked_up("oc_g", "om_q", 100))
        self._send("oc_g", 130, reply_to="om_q")
        self.assertEqual(pending.picked_up("oc_g", "om_q", 100), "send")

    def test_last_said(self):
        self.assertIsNone(pending.last_said("oc_p", "om_q", 100))
        self._send("oc_p", 110, content='{"text": "先回一半"}')
        self._send("oc_p", 120, owner="local_x", content='{"text": "别人说的"}')
        self.assertEqual(pending.last_said("oc_p", "om_q", 100), "先回一半")
        self.assertIsNone(pending.last_said("oc_p", "om_q", 115))

    def test_todo_counts(self):
        todos.add("订会议室", "小禾", "等审批", store.now() + 1800, "订好", chat_id="oc_p", message_id="om_q", goal="订到", deliver_to="小禾")
        self.assertEqual(pending.picked_up("oc_p", "om_q", 100), "todo")
        self.assertIsNone(pending.picked_up("oc_p", "om_other", 100))


class CheckTimeoutsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        p = mock.patch.object(codexreply, "DATA", d)
        p.start()
        self.addCleanup(p.stop)
        st = codexreply.load_state()
        self.now = time.time()
        st["timeouts"] = {"om_q": {"chat_id": "oc_p", "name": "小禾", "last_at": "11-30 15:08:40", "at": self.now, "thread": "odo--回复--小禾", "final": "查到一半"}}
        codexreply.save_state(st)

    def _run(self, out, after):
        with mock.patch.object(codexreply, "odo", return_value=SimpleNamespace(returncode=0, stdout=out, stderr="x")) as o, \
             mock.patch.object(codexreply, "tell_owner") as tell:
            codexreply.check_timeouts(now=self.now + after)
        return o.called, tell.call_args

    def test_quiet_before_30_min(self):
        self.assertEqual(self._run('{"by": null}', 29 * 60), (False, None))

    def test_picked_up_is_silent_then_forgotten(self):
        self.assertEqual(self._run('{"by": "todo"}', 31 * 60), (True, None))
        self.assertEqual(self._run('{"by": null}', 40 * 60), (False, None))

    def test_not_picked_up_tells_once(self):
        _, call = self._run('{"by": null}', 31 * 60)
        self.assertIn("小禾", call.args[0])
        self.assertEqual(self._run('{"by": null}', 40 * 60), (False, None))

    def test_partial_reply_is_not_called_unanswered(self):
        """已经回过一部分，提醒却写「没回上」"""
        st = codexreply.load_state()
        st["timeouts"]["om_q"].update(said="周五上午的来信我还在核对", secs=1500)
        codexreply.save_state(st)
        text = self._run('{"by": null}', 31 * 60)[1].args[0]
        self.assertNotIn("没回上", text)
        for w in ("一部分", "周五上午的来信我还在核对", "25 分钟", "查到一半"):
            self.assertIn(w, text)

    def test_query_failure_waits_then_tells(self):
        self.assertIsNone(self._run("连不上", 31 * 60)[1])
        self.assertIsNotNone(self._run("连不上", 61 * 60)[1])


class ContinueTest(unittest.TestCase):
    """跑满时间被掐断，先续同一条对话把剩下的办完（主人 12-14）"""
    ITEM = {"chat_id": "oc_p", "last_message_id": "om_q", "name": "阿澄", "reason": "crm", "last_at": "12-14 09:33:00"}

    def setUp(self):
        codexreply._DRAIN.clear()
        self.addCleanup(codexreply._DRAIN.clear)

    def _handle(self, turns, said="周五上午的来信我还在核对", item=None):
        told = []

        def odo(*a, **k):
            out = json.dumps({"by": "send", "sent": said}) if a[0] == "picked-up" else "[]"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        with mock.patch.object(codexreply, "DATA", tempfile.mkdtemp()), mock.patch.object(codexreply, "odo", side_effect=odo), \
             mock.patch.object(codexreply, "run_codex", side_effect=turns) as rc, \
             mock.patch.object(codexreply, "build_prompt", return_value="p"), mock.patch.object(codexreply, "fetch_images", return_value=([], [])), \
             mock.patch.object(codexreply, "record"), mock.patch.object(codexreply, "log"), mock.patch.object(codexreply, "commit_notes"), \
             mock.patch.object(codexreply, "discover_followup"), \
             mock.patch.object(codexreply, "tell_owner", side_effect=lambda t, **k: told.append(t)):
            r = codexreply.handle(dict(item or self.ITEM))
            return r, rc, codexreply.load_state(), told

    def test_continues_same_thread_then_done(self):
        r, rc, st, told = self._handle([(124, "t1", "再核对周五"), (0, "t1", "结果：已回复｜办完")])
        self.assertEqual((r["code"], r["result"]), (0, "已回复"))
        self.assertEqual(rc.call_count, 2)
        self.assertEqual(rc.call_args.args[1], "t1")
        self.assertIn("周五上午的来信我还在核对", rc.call_args.args[0])
        self.assertFalse(st.get("timeouts"))
        self.assertIn("om_q", st["handled"])
        self.assertEqual(told, [])

    def test_second_cut_or_busy_is_kept_for_tell(self):
        from odo import codexapp
        for code2 in (124, codexapp.BUSY, 1):
            r, rc, st, told = self._handle([(124, "t1", "a"), (code2, "t1", "b")])
            self.assertEqual((r["code"], rc.call_count), (124, 2))
            self.assertEqual(st["timeouts"]["om_q"]["said"], "周五上午的来信我还在核对")
            self.assertNotIn("om_q", st["retry"])
            self.assertEqual(told, [])

    def test_no_continue_when_restarting_or_discover(self):
        self.assertEqual(self._handle([(124, "t1", "a")], item={**self.ITEM, "reason": "discover"})[1].call_count, 1)
        codexreply._DRAIN.set()
        _, rc, st, _ = self._handle([(124, "t1", "a")])
        self.assertEqual(rc.call_count, 1)
        self.assertIn("om_q", st["timeouts"])

    def test_fits_in_todo_wait(self):
        self.assertLessEqual(codexreply.RUN_TIMEOUT + codexreply.CONTINUE_TIMEOUT, codexreply.CHAT_WAIT_MAX)


class ContinueJobTest(unittest.TestCase):
    """定时任务跑满时间也续一次，还办不完才报（主人 12-23，不然每天报「退出码 124」）"""

    def setUp(self):
        codexreply._DRAIN.clear()
        self.addCleanup(codexreply._DRAIN.clear)

    def _run(self, turns, dry=False, threads=None):
        told, rec = [], []
        meta = {"name": "parcel-watch", "effort": "high", "model": "gpt-6.2-sol"}
        with mock.patch.object(codexreply, "DATA", tempfile.mkdtemp()), \
             mock.patch.object(codexreply, "load_state", return_value={"jobs": {}, "job_threads": threads or {}}), \
             mock.patch.object(codexreply, "save_state"), mock.patch.object(codexreply, "fresh_session", side_effect=lambda s, n: (s, n)), \
             mock.patch.object(codexreply, "run_codex", side_effect=turns) as rc, \
             mock.patch.object(codexreply, "record", side_effect=rec.append), mock.patch.object(codexreply, "log"), \
             mock.patch.object(codexreply, "commit_notes"), \
             mock.patch.object(codexreply, "tell_owner", side_effect=lambda t, **k: told.append(t)):
            import datetime
            codexreply.run_job(meta, "正文", datetime.datetime(2026, 12, 24, 12, 15, tzinfo=codexreply._BJ), dry)
        return rc, rec[-1], told

    def test_continues_same_thread_and_stays_quiet_when_done(self):
        rc, rec, told = self._run([(124, "t1", "还剩阿澄那几位"), (0, "t1", "结果：已办")])
        self.assertEqual((rc.call_count, rec["code"], rec["final"], told), (2, 0, "结果：已办", []))
        self.assertEqual(rc.call_args.args[1], "t1")
        kw = rc.call_args.kwargs
        self.assertEqual((kw["timeout"], kw["effort"], kw["model"]), (codexreply.CONTINUE_TIMEOUT, "high", "gpt-6.2-sol"))
        self.assertNotIn("正文", rc.call_args.args[0])

    def test_still_unfinished_tells_what_is_left(self):
        from odo import codexapp
        for code2 in (124, codexapp.BUSY, 1):
            rc, rec, told = self._run([(124, "t1", "a"), (code2, "t1", "#86 看过了，还剩 5 位没查")])
            self.assertEqual((rc.call_count, rec["code"], len(told)), (2, 124, 1))
            self.assertIn("还剩 5 位没查", told[0])
            self.assertIn("没办完", told[0])

    def test_no_continue_for_other_ends_or_restart(self):
        self.assertEqual(self._run([(0, "t1", "结果：已办")])[0].call_count, 1)
        self.assertEqual(self._run([(1, "t1", "出错")])[0].call_count, 1)
        self.assertEqual(self._run([(124, "t1", "a")], dry=True)[0].call_count, 1)
        codexreply._DRAIN.set()
        self.assertEqual(self._run([(124, "t1", "a")])[0].call_count, 1)

    def test_continue_keeps_thread_opened_after_occupied(self):
        rc, _, _ = self._run([(2, None, ""), (124, "t2", "a"), (0, "t2", "结果：已办")], threads={"parcel-watch": "t_old"})
        self.assertEqual(rc.call_args.args[1], "t2")
        self.assertEqual(rc.call_args.kwargs["name"], rc.call_args_list[1].kwargs["name"])


if __name__ == "__main__":
    unittest.main()
