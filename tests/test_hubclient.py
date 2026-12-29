"""命令行转给服务端上的 Odo 服务（迁移第 4 步，11-24）。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from unittest import mock

from odo import hubclient


class PayloadTest(unittest.TestCase):
    def test_files_and_stdin(self):
        files = {"/tmp/a.md": "正文 A", "~/c.json": "{}"}
        p = hubclient.build_payload(
            ["send-card", "--to", "oc_1", "--body-file", "/tmp/a.md", "--flow", "x"],
            read_file=lambda path: files[path], read_stdin=lambda: "")
        self.assertEqual(p["argv"], ["send-card", "--to", "oc_1", "--body-file", "@@odo-file-0", "--flow", "x"])
        self.assertEqual(p["files"], {"@@odo-file-0": "正文 A"})
        p = hubclient.build_payload(["send-raw", "--content-file=~/c.json"], read_file=lambda path: files[path])
        self.assertEqual(p["argv"], ["send-raw", "--content-file=@@odo-file-0"])
        p = hubclient.build_payload(["send-note", "--text-file", "-"], read_stdin=lambda: "从 stdin 来")
        self.assertEqual((p["argv"], p["stdin"], p["files"]), (["send-note", "--text-file", "-"], "从 stdin 来", {}))

    def test_plain_args_untouched(self):
        p = hubclient.build_payload(["send-note", "--to", "oc_1", "--text", "--body-file 不是参数", "--flow", "f"])
        self.assertEqual(p["argv"][4], "--body-file 不是参数")
        self.assertEqual(p["files"], {})


class ForwardRuleTest(unittest.TestCase):
    def test_rules(self):
        env = {"ODO_HUB_URL": "http://hub", "ODO_HUB_TOKEN": "t" * 40}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("ODO_LOCAL", None)
            os.environ.pop("ODO_HUB", None)
            self.assertTrue(hubclient.should_forward(["send-note"]))
            self.assertFalse(hubclient.should_forward(["serve"]))
            self.assertFalse(hubclient.should_forward([]))
            with mock.patch.dict(os.environ, {"ODO_LOCAL": "1"}):
                self.assertFalse(hubclient.should_forward(["send-note"]))
            with mock.patch.dict(os.environ, {"ODO_HUB": "1"}):  # 服务自己不再往外转
                self.assertFalse(hubclient.should_forward(["send-note"]))
        with mock.patch.dict(os.environ, {"ODO_HUB_URL": ""}):
            self.assertFalse(hubclient.should_forward(["send-note"]))


class RunCliTest(unittest.TestCase):
    def test_runs_real_command_with_files(self):
        code, res = hubclient.run_cli({"argv": ["send-card", "--help"], "files": {}})
        self.assertEqual((code, res["code"]), (200, 0))
        self.assertIn("--body-file", res["stdout"])

    def test_owner_passed_to_command(self):
        """哪个会话在发要带到服务那边的子进程里（owner.py）；格式不对的丢掉，也不沿用服务自己的环境"""
        from unittest import mock
        seen = {}

        def fake_run(cmd, **kw):
            seen["owner"] = kw["env"].get("ODO_OWNER")
            return mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(hubclient.subprocess, "run", fake_run):
            hubclient.run_cli({"argv": ["send-note", "--help"], "owner": "local_abc-123"})
            self.assertEqual(seen["owner"], "local_abc-123")
            hubclient.run_cli({"argv": ["send-note", "--help"], "owner": "bad owner; rm -rf"})
            self.assertIsNone(seen["owner"])

    def test_rejects(self):
        self.assertEqual(hubclient.run_cli({"argv": ["serve"]})[0], 400)
        self.assertEqual(hubclient.run_cli({"argv": "send-note"})[0], 400)
        self.assertEqual(hubclient.run_cli({"argv": ["send-note"], "files": {"/etc/passwd": "x"}})[0], 400)


class RetryTest(unittest.TestCase):
    def test_retries_read_on_remote_disconnect(self):
        import http.client
        import io
        import json

        calls = {"n": 0}

        class FakeOpener:
            def open(self, req, timeout=None):
                calls["n"] += 1
                if calls["n"] < 2:
                    raise http.client.RemoteDisconnected("Remote end closed connection without response")
                return io.BytesIO(json.dumps({"code": 0, "stdout": "ok", "stderr": ""}).encode())

        env = {"ODO_HUB_URL": "http://hub", "ODO_HUB_TOKEN": "t" * 40}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(hubclient, "RETRY_DELAYS", (0, 0)), \
             mock.patch.object(hubclient.urllib.request, "build_opener", return_value=FakeOpener()):
            rc = hubclient.forward(["pending"])
        self.assertEqual((rc, calls["n"]), (0, 2))

    def test_does_not_retry_send_on_remote_disconnect(self):
        """防重复发消息：发消息遇到 RemoteDisconnected 不能自动重试"""
        import http.client

        calls = {"n": 0}

        class FakeOpener:
            def open(self, req, timeout=None):
                calls["n"] += 1
                raise http.client.RemoteDisconnected("Remote end closed connection without response")

        env = {"ODO_HUB_URL": "http://hub", "ODO_HUB_TOKEN": "t" * 40}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(hubclient, "RETRY_DELAYS", (0, 0)), \
             mock.patch.object(hubclient.urllib.request, "build_opener", return_value=FakeOpener()):
            rc = hubclient.forward(["send-note", "--to", "oc_1", "--text", "hi", "--flow", "f"])
        self.assertEqual((rc, calls["n"]), (1, 1))

    def test_retries_run_end_and_pre_connect_errors(self):
        import errno
        import http.client
        import io
        import json
        import urllib.error

        self.assertGreaterEqual(sum(hubclient.RETRY_DELAYS), 10)
        calls = {"n": 0}

        class FakeOpener:
            def open(self, req, timeout=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise http.client.RemoteDisconnected("Remote end closed connection without response")
                if calls["n"] == 2:
                    raise urllib.error.URLError(OSError(errno.ENETUNREACH, "Network is unreachable"))
                return io.BytesIO(json.dumps({"code": 0, "stdout": "ok", "stderr": ""}).encode())

        env = {"ODO_HUB_URL": "http://hub", "ODO_HUB_TOKEN": "t" * 40}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(hubclient, "RETRY_DELAYS", (0, 0, 0)), \
             mock.patch.object(hubclient.urllib.request, "build_opener", return_value=FakeOpener()):
            rc = hubclient.forward(["run", "end", "r_x", "--status", "done"])
        self.assertEqual((rc, calls["n"]), (0, 3))


if __name__ == "__main__":
    unittest.main()
