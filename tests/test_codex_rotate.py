"""长对话换新、思考强度分档（codexreply.fresh_session / effort_for，主人 11-27）：不起 Codex。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import tempfile
import unittest
from unittest import mock

from odo import codexapp, codexreply  # noqa: E402


class RotateTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = mock.patch.object(codexreply, "_state_path", return_value=_os.path.join(self.d, "state.json"))
        p.start(); self.addCleanup(p.stop)
        q = mock.patch.object(codexreply, "DATA", self.d)
        q.start(); self.addCleanup(q.stop)

    def test_new_thread_keeps_name(self):
        self.assertEqual(codexreply.fresh_session(None, "odo--回复--小禾"), (None, "odo--回复--小禾"))

    def test_unknown_old_thread_rotates_with_date(self):
        s, n = codexreply.fresh_session("th_old", "odo--回复--小禾")
        self.assertIsNone(s)
        self.assertEqual(n, "odo--回复--小禾--" + codexreply._today())

    def test_same_day_small_context_resumes(self):
        codexapp.LAST_CONTEXT["th1"] = 30000
        codexreply._note_thread("th1", resumed=False)
        self.assertEqual(codexreply.fresh_session("th1", "odo--回复--小禾"), ("th1", "odo--回复--小禾"))

    def test_big_context_rotates_as_continued(self):
        codexapp.LAST_CONTEXT["th2"] = codexreply.ROTATE_TOKENS + 1
        codexreply._note_thread("th2", resumed=False)
        s, n = codexreply.fresh_session("th2", "odo--回复--小禾")
        self.assertIsNone(s)
        self.assertIn("--续 ", n)

    def test_effort_tiers(self):
        item = lambda t: {"new": [{"text": t}]}
        self.assertEqual(codexreply.effort_for(item("帮我写个 AU05 的 brief")), codexreply.DEEP_EFFORT)
        self.assertEqual(codexreply.effort_for(item("这单物流异常了吗，资料发我下")), codexreply.EFFORT)


if __name__ == "__main__":
    unittest.main()
