"""转来的命令不再每条冷启动一个 python。

量出来一条 `odo todo show` 真干活 0.08 秒，整条要 1.2 秒，差的都在启动：导入、解析参数定义。
这里常驻一个进程先把代码导好，来一条命令就 fork 一个分身去跑，跑完就退。跟起子进程一样各跑各的，环境变量、标准输入输出都是这条自己的。

- 预加载进程单线程、不连库、不起线程，fork 才安全；服务主进程一堆线程，不能直接 fork 它。
- 分身接好先回「S」，这边再回「G」它才开始跑。没发出 G 就是没跑过，hubclient 照老办法起子进程；发出去了再断，绝不重跑（可能已经发消息了）。
  少了 G 这一步，分身应声慢了几秒，这边已经换老办法跑，它又接着跑一遍，消息就发重了。
- 发版会重建容器，预加载的永远是这一版代码。ODO_WARM=0 关掉。
"""
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POLL = 0.005
CONNECT_WAIT = 5   # 秒：这么久没应声就换老办法
_proc, _dir = None, None
_lock = threading.Lock()


class NotStarted(Exception):
    """这条没开始跑，可以换老办法"""


# ---------------- 服务主进程这边 ----------------
def start():
    """web.serve 启动时调一次；预加载好之前来的命令照老办法跑"""
    global _proc, _dir
    if os.environ.get("ODO_WARM") == "0" or not hasattr(os, "fork"):
        return False
    with _lock:
        if _proc and _proc.poll() is None:
            return True
        _dir = _dir or tempfile.mkdtemp(prefix="odo-warm-")   # 只有自己能进（0700）
        path = os.path.join(_dir, "s")
        if os.path.exists(path):
            os.unlink(path)
        _proc = subprocess.Popen([sys.executable, "-c", "from odo import warm; warm.serve()", path],
                                 stdin=subprocess.DEVNULL, cwd=ROOT, env={**os.environ, "ODO_LOCAL": "1"})
    return True


def stop():
    global _proc
    with _lock:
        if _proc:
            _proc.kill()
            _proc.wait()
            _proc = None


def ready():
    if not _proc:
        return False
    if _proc.poll() is not None:   # 意外退了：重新起一个，这条先照老办法
        start()
        return False
    return os.path.exists(os.path.join(_dir, "s"))


def _recv(c, n):
    b = b""
    while len(b) < n:
        x = c.recv(n - len(b))
        if not x:
            raise EOFError("预加载进程断了")
        b += x
    return b


def run(argv, stdin, env, cwd, timeout):
    """跟 subprocess.run(capture_output, text) 一样的结果；没开始跑抛 NotStarted，超时抛 TimeoutExpired"""
    with tempfile.TemporaryFile() as fi, tempfile.TemporaryFile() as fo, tempfile.TemporaryFile() as fe, \
            socket.socket(socket.AF_UNIX) as c:
        if stdin is not None:
            fi.write(stdin.encode())
            fi.seek(0)
        c.settimeout(CONNECT_WAIT)
        try:
            c.connect(os.path.join(_dir, "s"))
            body = json.dumps({"argv": argv, "env": env, "cwd": cwd, "timeout": timeout}).encode()
            socket.send_fds(c, [struct.pack("!I", len(body))], [fi.fileno(), fo.fileno(), fe.fileno()])
            c.sendall(body)
            _recv(c, 1)
            c.sendall(b"G")
        except (OSError, EOFError) as e:
            raise NotStarted(str(e))
        c.settimeout(timeout + 30)
        try:
            code = struct.unpack("!i", _recv(c, 4))[0]
        except (OSError, EOFError) as e:
            code = 1
            os.lseek(fe.fileno(), 0, os.SEEK_END)
            os.write(fe.fileno(), f"\n这条执行到一半断了，不确定办成没有（{e}）：先读回核对，别直接重做".encode())
        if code == 1000:
            raise subprocess.TimeoutExpired(argv, timeout)
        out = []
        for f in (fo, fe):
            f.seek(0)
            out.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
        return subprocess.CompletedProcess(argv, code, *out)


# ---------------- 预加载进程这边 ----------------
def serve(path=None):
    path = path or sys.argv[1]
    parent = os.getppid()
    from . import __main__ as cli
    cli.build_parser()   # 各命令用到的模块、正则都先备好；定义本身每条现做（里面可能有当天日期这类默认值）
    s = socket.socket(socket.AF_UNIX)
    s.bind(path + ".tmp")
    s.listen(64)
    os.rename(path + ".tmp", path)   # 出现了就是能接了
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)   # 分身跑完自动回收
    s.settimeout(5)
    while os.getppid() == parent:   # 主进程没了就跟着退
        try:
            c, _ = s.accept()
        except OSError:
            continue
        try:
            pid = os.fork()
        except OSError:   # 起不了分身：断开，那边照老办法
            c.close()
            continue
        if pid == 0:
            s.close()
            try:
                _handle(c, cli)
            finally:
                os._exit(1)
        c.close()


def _handle(c, cli):
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    c.settimeout(10)
    head, fds, _, _ = socket.recv_fds(c, 4, 3)
    if len(fds) != 3:
        return
    head += _recv(c, 4 - len(head)) if len(head) < 4 else b""
    req = json.loads(_recv(c, struct.unpack("!I", head)[0]))
    c.sendall(b"S")
    if _recv(c, 1) != b"G":
        return
    pid = os.fork()
    if pid == 0:
        c.close()
        _child(req, fds, cli)
    end = time.monotonic() + req["timeout"]
    while True:
        p, st = os.waitpid(pid, os.WNOHANG)
        if p:
            code = os.waitstatus_to_exitcode(st)
            break
        if time.monotonic() > end:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            code = 1000
            break
        time.sleep(POLL)
    c.settimeout(10)
    c.sendall(struct.pack("!i", code))


def _child(req, fds, cli):
    """跑这一条，收尾跟正常退出的 python 一样：等非守护线程、跑 atexit、刷输出"""
    code = 1
    try:
        for i, fd in enumerate(fds):
            os.dup2(fd, i)
            os.close(fd)
        os.environ.clear()
        os.environ.update(req["env"])
        os.chdir(req["cwd"])
        sys.argv = [os.path.join(ROOT, "odo", "__main__.py"), *req["argv"]]
        try:
            cli.main()
            code = 0
        except SystemExit as e:
            if e.code is None:
                code = 0
            elif isinstance(e.code, int):
                code = e.code & 0xFF
            else:
                print(e.code, file=sys.stderr)
        except BaseException:
            import traceback
            traceback.print_exc()
        import atexit
        threading._shutdown()
        atexit._run_exitfuncs()
    finally:
        for f in (sys.stdout, sys.stderr):
            try:
                f.flush()
            except Exception:
                pass
        os._exit(code)
