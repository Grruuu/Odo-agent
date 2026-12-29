"""代回进程每 5 秒来拉的几条在服务端进程里就地算，不另起 python（hubclient.run_inproc：冷启动一条 0.9 秒 CPU）。

    python3 -m unittest tests.test_hub_inproc -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import threading
import unittest
from unittest import mock

from odo import hubclient, owner, store

# codexreply.py 实际发过来的几种写法
POLLS = [
    ["pending"],
    ["review", "due"],
    ["todo", "due", "--claim", "--minutes", "25", "--handoff-only"],
    ["todo", "due", "--claim", "--minutes", "25", "--no-handoff", "--anytime-only"],
    ["codex-health", "take"],
    ["codex-health", "quota-take"],
]


def _subprocess(argv):
    with mock.patch.object(hubclient, "run_inproc", return_value=None):
        return hubclient.run_cli({"argv": argv})[1]


class KeyTest(unittest.TestCase):
    def test_polls_go_inproc(self):
        for argv in POLLS:
            self.assertIsNotNone(hubclient._inproc_key(argv), argv)

    def test_others_stay_subprocess(self):
        for argv in (["send-note", "--to", "oc_x"], ["todo", "add", "x"], ["todo", "list"], ["review", "list"],
                     ["pending", "--bogus"], ["todo", "due", "--minutes", "abc"], ["todo", "due", "--minutes"],
                     ["codex-health", "take", "extra"], ["pending", "--takeover", "--claim"]):
            self.assertIsNone(hubclient._inproc_key(argv), argv)
            self.assertIsNone(hubclient.run_inproc(argv))


class SameAsSubprocessTest(unittest.TestCase):
    def test_same_output(self):
        """就地算和起子进程结果一样（空库：都是空的；codex-health 没请求时是 null）"""
        for argv in (["pending"], ["review", "due"], ["todo", "due"], ["codex-health", "take"]):
            a, b = hubclient.run_inproc(argv), _subprocess(argv)
            self.assertEqual((a["code"], json.loads(a["stdout"])), (b["code"], json.loads(b["stdout"])), argv)

    def test_takes_request_once(self):
        from odo import codexhealth
        codexhealth.request(mode="light")
        first = json.loads(hubclient.run_cli({"argv": ["codex-health", "take"]})[1]["stdout"])
        self.assertEqual(first["status"], "running")
        self.assertIsNone(json.loads(hubclient.run_inproc(["codex-health", "take"])["stdout"]))


class OwnerTest(unittest.TestCase):
    def test_heartbeat_only_for_codex(self):
        store.set_meta("codex_heartbeat", {})
        hubclient.run_cli({"argv": ["pending"], "owner": "local_abc"})
        self.assertFalse(store.get_meta("codex_heartbeat"))
        hubclient.run_cli({"argv": ["pending"], "owner": "codex"})
        self.assertTrue((store.get_meta("codex_heartbeat") or {}).get("at"))

    def test_acting_as_is_per_thread(self):
        seen = {}
        with mock.patch.dict(_os.environ, {"ODO_OWNER": "env-owner"}):
            with owner.acting_as("codex"):
                t = threading.Thread(target=lambda: seen.update(other=owner.current()))
                t.start()
                t.join()
                self.assertEqual(owner.current(), "codex")
            with owner.acting_as(None):
                self.assertIsNone(owner.current())  # 不读服务自己的环境变量
            self.assertEqual(owner.current(), "env-owner")
        self.assertEqual(seen["other"], "env-owner")

    def test_run_tag_keeps_subprocess(self):
        """带轮次 id 的要记运行、判权限，照旧起子进程"""
        with mock.patch.object(hubclient, "run_inproc") as ip, \
                mock.patch.object(hubclient.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="[]", stderr="")):
            hubclient.run_cli({"argv": ["pending"], "run": "r_abcdef"})
        ip.assert_not_called()

    def test_error_is_nonzero(self):
        with mock.patch("odo.review.main", side_effect=RuntimeError("坏了")):
            res = hubclient.run_inproc(["review", "due"])
        self.assertEqual(res["code"], 1)
        self.assertIn("坏了", res["stderr"])


if __name__ == "__main__":
    unittest.main()
