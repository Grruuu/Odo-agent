"""复核没人看时代回进程起另一个 Codex 对话代看（主人 11-30）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import agents, codexreply, policy  # noqa: E402

H = {"id": 14, "cmd": "send-note", "to": "oc_g", "at": "11-30 15:08", "where": "项目群", "params": {"text": "17 款共 16,230 件"}}


class ReviewTickTest(unittest.TestCase):
    def setUp(self):
        for k, v in (("DATA", tempfile.mkdtemp()), ("_review_last", 0.0), ("_review_thread", None)):
            p = mock.patch.object(codexreply, k, v)
            p.start()
            self.addCleanup(p.stop)

    def _go(self, dues, code=0, final="结果：放行 全对"):
        dues = list(dues)
        calls = []

        def odo(*a, **k):
            calls.append(a)
            out = json.dumps(dues.pop(0), indent=1) if a[:2] == ("review", "due") else "{}"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        with mock.patch.object(codexreply, "odo", odo), \
             mock.patch.object(codexreply, "run_codex", return_value=(code, "th1", final)) as run:
            t = codexreply.review_tick(now=10 ** 9)
            if t:
                t.join()
        return calls, run

    def test_runs_as_review_agent_with_own_trigger(self):
        calls, run = self._go([[H], []])
        self.assertEqual(run.call_args.kwargs["meta"]["trigger"], "review:14")
        self.assertTrue(run.call_args.kwargs["name"].startswith("odo--复核--"))
        self.assertEqual(policy.agent_for("复核"), "review")
        self.assertIn("16,230", run.call_args.args[0])
        self.assertFalse([c for c in calls if c[:2] == ("review", "escalate")])
        self.assertIn("14", codexreply.load_state()["reviewed"])

    def test_no_decision_goes_to_owner(self):
        calls, _ = self._go([[H], [H]], code=124, final="看到一半")
        self.assertTrue([c for c in calls if c[:3] == ("review", "escalate", "14")])

    def test_not_twice(self):
        self._go([[H], []])
        with mock.patch.object(codexreply, "_review_last", 0.0):
            self.assertFalse(self._go([[H]])[1].called)

    def test_busy_retries_later(self):
        self._go([[H]], code=codexreply.BUSY)
        self.assertNotIn("14", codexreply.load_state().get("reviewed") or {})

    def test_agent_file(self):
        self.assertEqual(agents.tiers("review"), {"read", "write", "send"})
        self.assertFalse(policy.check("review", ["sheet-write", "x"])[2])
        self.assertTrue(policy.check("review", ["review", "approve", "14"])[2])


if __name__ == "__main__":
    unittest.main()
