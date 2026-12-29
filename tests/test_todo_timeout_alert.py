"""在办超时第一次不报、连着超时两次才告诉主人（主人 12-02：上游模型排队 15 分钟没出字，马上报是噪音）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexreply as cr  # noqa: E402


def T(i):
    return {"id": i, "title": f"事 {i}", "for_name": "小唐", "chat_id": "oc_x", "waiting_on": "x", "done_when": "y",
            "next_at": 0, "next_bj": "12-02 16:00", "logs": []}


class TodoTimeoutAlertTest(unittest.TestCase):
    def setUp(self):
        self.state = {}
        p = [mock.patch.object(cr, "load_state", side_effect=lambda: self.state),
             mock.patch.object(cr, "save_state", side_effect=lambda s: None),
             mock.patch.object(cr, "_after_todo"), mock.patch.object(cr, "record"),
             mock.patch.object(cr, "fresh_session", side_effect=lambda s, n: (s, n))]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def _run(self, code, todo=T(133)):
        with mock.patch.object(cr, "run_codex", return_value=(code, "th", "超过 15 分钟没跑完")), \
                mock.patch.object(cr, "tell_owner") as tell:
            cr.run_todo(todo)
        return tell

    def test_first_timeout_silent_second_tells(self):
        self._run(124).assert_not_called()
        tell = self._run(124)
        tell.assert_called_once()
        self.assertIn("连着第 2 次超时", tell.call_args[0][0])

    def test_success_resets(self):
        self._run(124)
        self._run(0).assert_not_called()
        self._run(124).assert_not_called()

    def test_busy_keeps_count_and_silent(self):
        self._run(124)
        self._run(cr.BUSY).assert_not_called()
        self._run(124).assert_called_once()

    def test_other_error_tells_at_once(self):
        tell = self._run(1)
        tell.assert_called_once()
        self.assertNotIn("超时", tell.call_args[0][0].split("：")[0])

    def test_group_counts_per_todo(self):
        with mock.patch.object(cr, "run_codex", return_value=(124, "th", "")), mock.patch.object(cr, "tell_owner") as tell:
            cr.run_group([T(1), T(2)])
            tell.assert_not_called()
            cr.run_group([T(1), T(3)])
            tell.assert_called_once()
