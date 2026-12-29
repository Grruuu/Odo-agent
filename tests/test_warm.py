"""转来的命令由预加载进程 fork 分身跑（odo/warm.py，主人 12-22）：结果要跟起子进程一模一样，断了绝不重跑。

    python3 -m unittest tests.test_warm -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from odo import hubclient, warm


def _env(**kw):
    # 只带用得上的：别把本机的密钥带进来，断言失败时会整个打印出来
    keep = {k: v for k, v in os.environ.items() if k.startswith("ODO_") or k in ("PATH", "HOME", "LC_CTYPE", "LANG", "TMPDIR")}
    return {**keep, "ODO_LOCAL": "1", **kw}


class WarmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        warm.start()
        for _ in range(400):
            if warm.ready():
                return
            time.sleep(0.05)
        raise AssertionError("预加载进程没起来")

    @classmethod
    def tearDownClass(cls):
        warm.stop()
        shutil.rmtree(warm._dir, True)
        warm._dir = None

    def both(self, argv, stdin=None, **env):
        a = warm.run(argv, stdin, _env(**env), warm.ROOT, 60)
        b = subprocess.run([_sys.executable, "-m", "odo", *argv], input=stdin, capture_output=True, text=True, env=_env(**env), cwd=warm.ROOT)
        return a, b

    def test_same_as_subprocess(self):
        for argv in (["send-card", "--help"], ["todo", "list"], ["todo", "show", "999999"], ["没有这个命令"], ["todo", "due", "--minutes", "abc"]):
            a, b = self.both(argv)
            self.assertEqual((a.returncode, a.stdout, a.stderr), (b.returncode, b.stdout, b.stderr), argv)

    def test_env_is_per_command(self):
        """环境变量只管这一条，不留到下一条"""
        a = warm.run(["send-note", "--to", "oc_x", "--text", "x", "--flow", "t.t"], None, _env(ODO_DRY_RUN="1"), warm.ROOT, 60)
        self.assertEqual(a.returncode, 4)
        self.assertIn("试跑", a.stderr)
        self.assertEqual(warm.run(["todo", "list"], None, _env(), warm.ROOT, 60).returncode, 0)

    def test_preload_never_reads_system_proxy(self):
        """预加载时读了系统代理，Mac 上 fork 出来的分身会段错误；本机设了代理环境变量时看不出来，所以直接盯着这个调用"""
        code = ("import urllib.request as r\ndef boom(): raise SystemExit('预加载时读了系统代理')\nr.getproxies = boom\n"
                "from odo import __main__ as cli\ncli.build_parser()")
        r = subprocess.run([_sys.executable, "-c", code], capture_output=True, text=True, env=_env(), cwd=warm.ROOT)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_many_at_once(self):
        out = []
        ts = [threading.Thread(target=lambda: out.append(warm.run(["todo", "list"], None, _env(), warm.ROOT, 60).returncode)) for _ in range(12)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, [0] * 12)

    def test_run_cli_uses_it(self):
        with mock.patch.object(hubclient.subprocess, "run", side_effect=AssertionError("不该起子进程")):
            code, res = hubclient.run_cli({"argv": ["send-card", "--help"], "files": {}})
        self.assertEqual((code, res["code"]), (200, 0))
        self.assertIn("--body-file", res["stdout"])

    def test_timeout_kills(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            warm.run(["todo", "list"], None, _env(), warm.ROOT, 0)


class FakeServer(unittest.TestCase):
    """假的预加载进程：在不同时候断开"""
    def setUp(self):
        self.old = warm._proc, warm._dir
        warm._dir = tempfile.mkdtemp(prefix="odo-warm-")
        warm._proc = mock.Mock(poll=lambda: None)
        self.s = socket.socket(socket.AF_UNIX)
        self.s.bind(os.path.join(warm._dir, "s"))
        self.s.listen(1)

    def tearDown(self):
        self.s.close()
        shutil.rmtree(warm._dir, True)
        warm._proc, warm._dir = self.old

    def serve(self, reply, before=0):
        """收完请求，等 before 秒，回 reply；再收到什么记进 self.got，然后断开"""
        self.got, self.done = b"", threading.Event()

        def go():
            c, _ = self.s.accept()
            with c:
                n = struct.unpack("!I", warm._recv(c, 4))[0]
                warm._recv(c, n)
                time.sleep(before)
                try:
                    c.sendall(reply)
                    self.got = c.recv(1) if reply else b""
                except OSError:
                    pass
            self.done.set()
        threading.Thread(target=go, daemon=True).start()

    def test_not_started_falls_back(self):
        """没回 S：没跑过，起子进程"""
        self.serve(b"")
        with mock.patch.object(hubclient.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="ok", stderr="")) as r:
            res = hubclient._run_cmd(["todo", "list"], None, _env())
        self.assertEqual(r.call_count, 1)
        self.assertEqual(res.stdout, "ok")

    def test_late_answer_is_not_started(self):
        """应声太慢，这边已经换老办法：不发 G，分身就不会再跑一遍"""
        with mock.patch.object(warm, "CONNECT_WAIT", 0.2):
            self.serve(b"S", before=0.6)
            with self.assertRaises(warm.NotStarted):
                warm.run(["send-note"], None, _env(), warm.ROOT, 5)
        self.assertTrue(self.done.wait(5))
        self.assertEqual(self.got, b"")

    def test_started_then_lost_never_reruns(self):
        """发出 G 再断：可能已经发消息了，报错，不重跑"""
        self.serve(b"S")
        with mock.patch.object(hubclient.subprocess, "run") as r:
            res = hubclient._run_cmd(["send-note", "--to", "oc_x"], None, _env())
        self.assertEqual(r.call_count, 0)
        self.assertEqual((res.returncode, self.got), (1, b"G"))
        self.assertIn("别直接重做", res.stderr)


class OffTest(unittest.TestCase):
    def test_env_off(self):
        with mock.patch.dict(os.environ, {"ODO_WARM": "0"}):
            self.assertFalse(warm.start())


if __name__ == "__main__":
    unittest.main()
