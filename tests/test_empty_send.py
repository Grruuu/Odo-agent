"""空正文不许发，/dev/stdin 读几遍都一样（同事收到过一条空消息）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from odo import __main__ as cli, hubclient, send  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BODY = "12 月第 18–20 票都出库了～\n\n**运单号**\n- Axel · UL1"

# 照 main 的顺序走一遍：源码检查先读，转给服务端时再读；不联网
CHAIN = """
import json, sys
sys.path.insert(0, %r)
import _isolate
from unittest import mock
from odo import __main__ as cli, codeleak, hubclient
sent = []
with mock.patch.object(codeleak, "repos", lambda: [%r]), mock.patch.object(hubclient, "should_forward", lambda a: True), \\
     mock.patch.object(hubclient, "forward", lambda a: sent.append(hubclient.build_payload(a)) or 0), \\
     mock.patch.dict("os.environ", {"ODO_OWNER": "codex"}):
    try:
        cli.main(sys.argv[1:])
    except SystemExit as e:
        assert not e.code, e.code
print(json.dumps(sent[0], ensure_ascii=False))
""" % (os.path.join(ROOT, "tests"), ROOT)


class StreamTest(unittest.TestCase):
    def chain(self, *file_args):
        argv = ["send-note", "--to", "oc_misty", *file_args, "--flow", "t"]
        env = {**os.environ, "PYTHONPATH": ROOT}
        r = subprocess.run([sys.executable, "-c", CHAIN, *argv], input=BODY, capture_output=True, text=True, cwd=ROOT, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.splitlines()[-1])

    def test_dev_stdin_survives_leak_check(self):
        for args in (["--text-file", "/dev/stdin"], ["--text-file=/dev/stdin"], ["--text-file", "/dev/fd/0"]):
            with self.subTest(args):
                self.assertEqual(list(self.chain(*args)["files"].values()), [BODY])

    def test_dash_still_works(self):
        self.assertEqual(self.chain("--text-file", "-")["stdin"], BODY)

    def test_fifo_read_twice(self):
        """`--text-file <(cat …)` 是管道，也只能读一次"""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "pipe")
            os.mkfifo(p)
            w = subprocess.Popen([sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('正文')", p])
            got = hubclient.pin_streams(["send-note", "--text-file", p])[-1]
            w.wait()
        for _ in range(2):
            with open(got, encoding="utf-8") as f:
                self.assertEqual(f.read(), "正文")

    def test_ordinary_args_untouched(self):
        argv = ["send-note", "--text", "/dev/stdin", "--text-file", __file__, "--body-file", "/没有/这个", "--file", "-", "--attach=" + ROOT]
        self.assertEqual(hubclient.pin_streams(argv), argv)


class EmptyTest(unittest.TestCase):
    def parse(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                return cli._spoken(cli.build_parser().parse_args(list(argv))), ""
            except SystemExit as e:
                self.assertEqual(e.code, 2)
        return None, err.getvalue()

    def test_cli_refuses(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as f:
            for argv in (["send-note", "--to", "oc_1", "--flow", "t", "--text-file", f.name],
                         ["send-note", "--to", "oc_1", "--flow", "t", "--text", " \n "],
                         ["send-text", "--to", "oc_1", "--flow", "t", "--text", ""],
                         ["send-card", "--to", "oc_1", "--flow", "t", "--title", "标题", "--identity", "x", "--body-file", f.name],
                         ["send-choice", "--to", "oc_1", "--flow", "t", "--title", "选哪个", "--identity", "x", "--option", "A", "--body-file", f.name]):
                with self.subTest(argv):
                    self.assertIn("没发：正文是空的", self.parse(*argv)[1])
            self.assertIn("没改：正文是空的", self.parse("edit-note", "om_1", "--flow", "t", "--text-file", f.name)[1])

    def test_cli_keeps_the_rest(self):
        a, err = self.parse("send-choice", "--to", "oc_1", "--flow", "t", "--title", "选哪个", "--identity", "x", "--option", "A", "--body", "")
        self.assertEqual((a.title, err), ("选哪个", ""))
        self.assertEqual(self.parse("send-note", "--to", "oc_1", "--flow", "t", "--text", "好")[0].text, "好")

    def test_send_layer_refuses(self):
        with mock.patch.object(send, "send_message") as sm, mock.patch.object(send, "client") as cl:
            for text in ("", " \n", "。", None):
                for call in (lambda: send.send_note("oc_1", text, "t"), lambda: send.send_text("oc_1", text, "t"),
                             lambda: send.edit_note("om_1", text, "t")):
                    with self.assertRaises(send.EmptySend):
                        call()
            sm.assert_not_called()
            cl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
