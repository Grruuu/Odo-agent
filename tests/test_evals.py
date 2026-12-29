"""将 tests/evals/ 轻量回归评测集接入 unittest，每次发版前自动跑一遍。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from evals import run_eval  # noqa: E402


class EvalSuiteTest(unittest.TestCase):
    def test_all_eval_cases_pass(self):
        passed, failed = run_eval.run_all()
        self.assertGreaterEqual(passed, 20)
        self.assertEqual(failed, [], f"回归评测失败：{failed}")


if __name__ == "__main__":
    unittest.main()
