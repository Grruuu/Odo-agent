"""被「对方又说了」拦下的回答，一轮收尾时还没发：续同一条对话补发一次（codexreply._resend_blocked，主人 12-08）。
不起子进程、不调 Codex。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import codexreply  # noqa: E402

ITEM = {"name": "林小澄（Tess）", "last_message_id": "om_x", "open_id": "ou_c", "reason": "crm"}


def done(stdout, code=0):
    return mock.Mock(returncode=code, stdout=stdout, stderr="")


class ResendBlockedTest(unittest.TestCase):
    def test_nothing_blocked_no_extra_turn(self):
        with mock.patch.object(codexreply, "odo", return_value=done("[]")), \
                mock.patch.object(codexreply, "run_codex") as rc:
            self.assertEqual(codexreply._resend_blocked(ITEM, "oc_c", 0, "th", "n", "结果：已回复"), (0, "结果：已回复"))
        rc.assert_not_called()

    def test_blocked_draft_resumes_same_thread(self):
        left = [{"id": 1, "sent_at": 1, "error": "fresh: om_y", "content": json.dumps({"text": "首批 1,080 台，实分 720 台"})}]
        with mock.patch.object(codexreply, "odo", return_value=done(json.dumps(left))), \
                mock.patch.object(codexreply, "effort_for", return_value="high"), \
                mock.patch.object(codexreply, "log"), \
                mock.patch.object(codexreply, "run_codex", return_value=(0, "th", "结果：已回复｜办完")) as rc:
            got = codexreply._resend_blocked(ITEM, "oc_c", 0, "th", "n", "结果：已收尾")
        self.assertEqual(got, (0, "结果：已回复｜办完"))
        prompt, thread = rc.call_args.args[:2]
        self.assertEqual(thread, "th")
        self.assertIn("720", prompt)

    def test_lookup_failure_does_nothing(self):
        with mock.patch.object(codexreply, "odo", return_value=done("", code=1)), \
                mock.patch.object(codexreply, "run_codex") as rc:
            codexreply._resend_blocked(ITEM, "oc_c", 0, "th", "n", "x")
        rc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
