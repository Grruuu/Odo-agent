"""两个模型都限流时：冷却、不逐条报错、连着半小时才私聊主人一次（主人 11-27 截图）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexreply as cr  # noqa: E402


class BusyTest(unittest.TestCase):
    def setUp(self):
        cr._busy.update(until=0.0, since=None, told=False, limit=False)
        self.told = []
        p = mock.patch.object(cr, "tell_owner", lambda text, flow="": self.told.append(flow))
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(cr, "log", lambda *a, **k: None)
        q.start()
        self.addCleanup(q.stop)

    def test_hit_cools_and_stays_quiet(self):
        cr.busy_hit("todo-1", now=1000)
        self.assertTrue(cr.busy_cooling(now=1001))
        self.assertFalse(cr.busy_cooling(now=1000 + 16 * 60))
        cr.busy_hit("todo-2", now=1000 + 10 * 60)
        self.assertEqual(self.told, [])  # 半小时内不报

    def test_tell_once_after_half_hour_then_recovery(self):
        cr.busy_hit("a", now=1000)
        cr.busy_hit("b", now=1000 + 31 * 60)
        cr.busy_hit("c", now=1000 + 40 * 60)
        self.assertEqual(self.told, ["codex.busy"])  # 只报一次
        cr.busy_ok()
        self.assertEqual(self.told, ["codex.busy", "codex.busy"])  # 报过才说恢复
        self.assertFalse(cr.busy_cooling())

    def test_recovery_silent_if_never_told(self):
        cr.busy_hit("a", now=1000)
        cr.busy_ok()
        self.assertEqual(self.told, [])
        self.assertIsNone(cr._busy["since"])

    def test_mark(self):
        self.assertEqual(cr._busy_mark(cr.BUSY, "x"), cr.BUSY)
        self.assertIsNotNone(cr._busy["since"])
        self.assertEqual(cr._busy_mark(0, "x"), 0)
        self.assertIsNone(cr._busy["since"])
        cr.busy_hit("y")
        cr._busy_mark(1, "z")  # 别的错不算恢复
        self.assertIsNotNone(cr._busy["since"])

    def test_usage_limit_tells_once_right_away(self):  # 12-11 截图：额度用完，在办、定时任务各报一条
        final = "我再翻一下\n（这一轮没跑完（failed）：You’ve hit your usage limit. Try again at Dec 16th, 2026 4:53 PM.）"
        self.assertIn("Try again at Dec 16th", cr._usage_limit(final))
        self.assertEqual(cr._usage_limit("（这一轮没跑完（failed）：at capacity）"), "")
        self.assertEqual(cr._busy_mark(cr.BUSY, "todo-453", final), cr.BUSY)
        self.assertEqual(self.told, ["codex.busy"])  # 不等半小时
        self.assertTrue(cr.busy_limited())
        cr._busy_mark(cr.BUSY, "todo-555", final)
        cr._busy_mark(cr.BUSY, "job-promise-sweep", final)
        self.assertEqual(self.told, ["codex.busy"])  # 后面的不再报
        cr._busy_mark(0, "todo-1")
        self.assertEqual(self.told, ["codex.busy", "codex.busy"])  # 恢复说一声
        self.assertFalse(cr.busy_limited())

    def test_usage_limit_is_busy_code(self):
        from odo import codexapp
        self.assertTrue(codexapp.BUSY_RE.search("You’ve hit your usage limit. Try again at Dec 16th"))

    def test_wait_min(self):
        cr._busy["until"] = 1000 + 7 * 60
        self.assertEqual(cr.busy_wait_min(now=1000), 8)
        cr._busy["until"] = 0
        self.assertEqual(cr.busy_wait_min(now=1000), cr.BUSY_COOL_MIN[0])


if __name__ == "__main__":
    unittest.main()
