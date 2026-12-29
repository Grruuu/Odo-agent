"""还没开跑就出错：取背景超时不影响回人；认领后没开跑的放掉认领、过会儿再接"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import subprocess
import types
import unittest
from unittest import mock

from odo import codexreply as cr  # noqa: E402


def _timeout(*a, **k):
    raise subprocess.TimeoutExpired(["odo", *a], 30)


class BackgroundTest(unittest.TestCase):
    def test_timeout_keeps_prompt(self):
        with mock.patch.object(cr, "odo", _timeout):
            text = "\n".join(cr.background_lines({"chat_id": "oc_t", "open_id": "ou_t", "name": "测试甲"}))
        self.assertIn("在办这次没取到", text)
        self.assertIn("开发需求这次没取到", text)

    def test_dev_list_once(self):
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
        with mock.patch.object(cr, "odo", fake):
            cr.background_lines({"chat_id": "oc_t", "name": "测试甲"})
        self.assertEqual(calls.count(("dev", "list")), 1)


class PrefetchTest(unittest.TestCase):
    """背景几段同时取，内容和顺序不变；内务不挡主循环"""
    ITEM = {"chat_id": "oc_t", "open_id": "ou_t", "name": "测试甲", "new": [{"message_id": "om_1", "text": "帮我查下这单"}]}

    def test_fetched_at_once(self):
        """同时取，但三个人一起接起时合起来也不超过 BACKGROUND_PARALLEL 条（服务端每条都占内存）"""
        import threading
        import time
        lock, now, peak = threading.Lock(), [0], [0]

        def fake(*a, **k):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
            return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
        with mock.patch.object(cr, "odo", fake):
            ts = [threading.Thread(target=cr.background_lines, args=(dict(self.ITEM),)) for _ in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        self.assertEqual(peak[0], cr.BACKGROUND_PARALLEL)

    def test_same_queries_once_each(self):
        calls = []

        def fake(*a, **k):
            calls.append(a[:3])
            return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")
        with mock.patch.object(cr, "odo", fake):
            cr.background_lines(dict(self.ITEM))
        self.assertEqual(sorted(calls), sorted([("todo", "list", "--person"), ("dev", "list"), ("ability", "list", "--person"),
                                                ("decision", "list", "--limit"), ("decision", "list", "--with-about")]))

    def test_housekeep_not_blocking(self):
        import threading
        gate, n = threading.Event(), []

        def slow():
            n.append(1)
            gate.wait(5)
        with mock.patch.object(cr, "_housekeep", slow), mock.patch.object(cr, "_house_thread", None):
            cr.housekeep_tick()
            cr.housekeep_tick()   # 上一趟没跑完，不另起
            th = cr._house_thread
            self.assertTrue(th.is_alive())
            gate.set()
            th.join(5)
        self.assertEqual(n, [1])


class RetryTest(unittest.TestCase):
    def run_once(self, st, started=False, reason="chat", claimed=True):
        calls, told = [], []

        def boom(item, dry):
            if claimed:
                item["_claimed"] = True
            if started:
                item["_codex_started"] = True
            raise RuntimeError("x")

        def fake(*a, **k):
            calls.append(a)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        item = {"chat_id": "oc_t", "name": "测试甲", "last_message_id": "om_t", "reason": reason}
        with mock.patch.object(cr, "handle", boom), mock.patch.object(cr, "odo", fake), mock.patch.object(cr, "record", lambda r: None), \
                mock.patch.object(cr, "load_state", lambda: st), mock.patch.object(cr, "save_state", lambda s: None), \
                mock.patch.object(cr, "tell_owner", lambda *a, **k: told.append(a)):
            cr._handle_safe(item, False)
        return calls, told

    def test_not_started_retries_then_tells(self):
        st = {"handled": {}}
        for i in range(len(cr.PREP_RETRY_MIN)):
            calls, told = self.run_once(st)
            self.assertIn(("thinking", "stop", "om_t", "--stop-reason", "busy"), calls)
            self.assertEqual(told, [])
            self.assertNotIn("om_t", st["handled"])
            self.assertEqual(st["retry"]["om_t"]["prep"], i + 1)
        calls, told = self.run_once(st)
        self.assertEqual(len(told), 1)
        self.assertIn("om_t", st["handled"])
        self.assertNotIn("om_t", st["retry"])

    def test_started_never_retries(self):
        st = {"handled": {}}
        calls, told = self.run_once(st, started=True)
        self.assertEqual((calls, len(told)), ([], 1))
        self.assertIn("om_t", st["handled"])

    def test_unclaimed_not_released(self):
        st = {"handled": {}}
        calls, _ = self.run_once(st, claimed=False)
        self.assertEqual(calls, [])
        self.assertNotIn("om_t", st["handled"])

    def test_group_marks_failed(self):
        calls, _ = self.run_once({"handled": {}}, reason="group")
        self.assertIn(("thinking", "stop", "om_t", "--stop-reason", "failed"), calls)


if __name__ == "__main__":
    unittest.main()
