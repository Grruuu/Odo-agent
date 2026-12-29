"""命令行转给服务端上的 Odo 服务执行（迁移第 4 步，主人 11-24）。

本机配了 ODO_HUB_URL + ODO_HUB_TOKEN（~/.config/feishu/odo.env）后，`python3 -m odo <命令>` 不在本机跑，
而是把参数原样交给服务，在服务那边起一个同样的 `python -m odo <命令>`，输出和退出码原样带回。
用法、参数、输出都不变，别的会话不用改任何东西。--body-file 这类本地文件、「-」表示的 stdin，先在本机读出来一起带过去。

    ODO_LOCAL=1 python3 -m odo …    临时在本机跑（排障用）
"""
import atexit
import base64
import errno
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

# 值是本地文件路径的参数（见 __main__.py）
BIN_OPTS = {"--image", "--attach"}  # 二进制文件（图片）：base64 带过去，服务那边按原样写回
BIN_MARK = "\x00b64:"
FILE_OPTS = {"--image", "--attach", "--body-file", "--text-file", "--content-file", "--conclusion-file", "--file", "--description-file", "--card-file"}
LOCAL_ONLY = {"serve", "codex-reply", "codex-memory", "codex-audit", "tone-check", "doctor", "usermail-attachment", "msg-image", "msg-file", "chat-pack", "doc-media", "drive-file", "doc-export", "workday", "make-docx", "web-read"}  # codex-reply 是本机常驻进程，自己再调 pending / send-* 转到服务端；codex-tasks 写本机 ~/.codex
TIMEOUT = 3700  # choice / query 最多 --wait 3600
RETRY_DELAYS = (1.0, 2.0, 3.0, 4.0)  # 覆盖发版重建容器（约 5-10 秒）和网络瞬断的重试间隔（秒）
DRAIN_RETRY = 45                     # 服务停机收尾（最多 25 秒）加重建容器，最多等这么久
SAFE_RESEND = {"send-note", "send-text", "send-card"}  # 原样重发不会多一条（send.auto_uuid）
_IDEMPOTENT_CMDS = {("run", "start"), ("run", "end"), ("todo", "release"), ("thinking", "stop"), ("thinking", "list")}
_PRE_CONNECT_ERRNOS = {errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH}


def _err_reason(err):
    return err.reason if isinstance(err, urllib.error.URLError) else err


def _is_pre_connect_err(err):
    r = _err_reason(err)
    return isinstance(r, ConnectionRefusedError) or (isinstance(r, OSError) and getattr(r, "errno", None) in _PRE_CONNECT_ERRNOS)


def _is_transient(err):
    """瞬时断连（发版重启容器、对端关闭空闲连接、TCP 重置、短暂断网）才重试，业务错误不重试"""
    r = _err_reason(err)
    if isinstance(r, (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, BrokenPipeError, ConnectionRefusedError)):
        return True
    if _is_pre_connect_err(err):
        return True
    s = str(r) + " " + str(err)
    return any(k in s for k in ("Remote end closed connection", "Connection refused", "Connection reset", "Network is unreachable", "No route to host"))


def _safe_to_retry(argv, err):
    """防重复发消息 / 重复写业务：只有建连前就被拒/不可达（请求未到达服务端），或只读 / 幂等命令才允许自动重试"""
    if _is_pre_connect_err(err):
        return True
    if not argv:
        return False
    sub = tuple(a for a in argv[:2] if not a.startswith("-"))
    if sub in _IDEMPOTENT_CMDS:
        return True
    from . import policy
    _, tier = policy.tool_of(argv)
    return tier == "read"


def should_forward(argv):
    from . import hubauth
    return bool(os.environ.get("ODO_HUB_URL") and os.environ.get("ODO_HUB_TOKEN") and not os.environ.get("ODO_LOCAL")
                and not hubauth.enabled() and argv and argv[0] not in LOCAL_ONLY and argv[0] not in ("-h", "--help")
                and list(argv[:2]) not in (["codex-health", "run"], ["codex-health", "calibrate"],
                                           ["codex-health", "live-collect"], ["codex-health", "quota-probe"]))  # 仅在本机跑：测本机 Codex 代理与 rollout


def pin_streams(argv):
    """`--text-file /dev/stdin`、`--body-file <(…)` 这种只能读一次的，先存成临时文件，后面谁读几遍都一样。

    不然会发出一条空消息：Codex 写的是 `--text-file /dev/stdin <<'TXT'`，正文写全了，发之前的源码检查（codeleak.py）
    先读走了，转给服务端时再读就是空的。「-」不用管：codeleak 读完会放回去。"""
    out, want = [], False
    for arg in argv:
        opt, eq, val = arg.partition("=")
        if want:
            arg, want = _pin(arg), False
        elif opt in FILE_OPTS and eq:
            arg = f"{opt}={_pin(val)}"
        else:
            want = arg in FILE_OPTS
        out.append(arg)
    return out


def _pin(path):
    try:
        if not path.startswith(("/dev/stdin", "/dev/fd/", "/proc/self/fd/")) and not stat.S_ISFIFO(os.stat(path).st_mode):
            return path
        with open(path, "rb") as f:
            data = f.read()
    except (OSError, ValueError):
        return path   # 没有这个文件之类的，留给后面照原来的说法报
    d = tempfile.mkdtemp(prefix="odo-stdin-")
    atexit.register(shutil.rmtree, d, True)
    dst = os.path.join(d, os.path.basename(path))   # 文件名照旧，附件会拿它当显示名
    with open(dst, "wb") as f:
        f.write(data)
    return dst


def build_payload(argv, read_file=None, read_stdin=None):
    """把参数里的本地文件换成占位符，内容放进 files；「-」读 stdin"""
    read_file = read_file or (lambda p: open(os.path.expanduser(p), encoding="utf-8").read())
    read_bin = lambda p: BIN_MARK + base64.b64encode(open(os.path.expanduser(p), "rb").read()).decode()
    bin_next = False
    read_stdin = read_stdin or (lambda: sys.stdin.read())
    out, files, stdin = [], {}, None
    want_file = False
    for arg in argv:
        if want_file:
            want_file = False
            if arg == "-":
                stdin = read_stdin()
                out.append(arg)
            else:
                key = f"@@odo-file-{len(files)}"
                files[key] = read_bin(arg) if bin_next else read_file(arg)
                out.append(key)
            continue
        opt, eq, val = arg.partition("=")
        if opt in FILE_OPTS and eq:
            if val == "-":
                stdin = read_stdin()
                out.append(arg)
            else:
                key = f"@@odo-file-{len(files)}"
                files[key] = read_bin(val) if opt in BIN_OPTS else read_file(val)
                out.append(f"{opt}={key}")
            continue
        if arg in FILE_OPTS:
            want_file = True
            bin_next = arg in BIN_OPTS
        out.append(arg)
    # 发信附件（usermail send --attach）：到了服务那边文件名变成临时名，没写 --attach-name 就按原文件名补上
    if "--attach-name" not in argv:
        names = [os.path.basename(argv[i + 1]) for i, x in enumerate(argv[:-1]) if x == "--attach"]
        names += [os.path.basename(x.split("=", 1)[1]) for x in argv if x.startswith("--attach=")]
        for n in names:
            out += ["--attach-name", n]
    return {"argv": out, "files": files, "stdin": stdin}


def forward(argv):
    from . import bigfile, owner
    try:
        argv = bigfile.prepare(argv)  # 超过 30MB 的文件先在本机传云盘，不整个带过去
    except Exception as e:
        print(f"没发：大文件传云盘没成：{e}", file=sys.stderr)
        return 1
    payload = build_payload(argv)
    if owner.current():
        payload["owner"] = owner.current()  # 哪个会话在发：服务那边拿它拦「另一个会话已经回过了」（owner.py）
    if os.environ.get("ODO_RUN"):  # 代回进程起的这一轮：服务那边按它记工具调用、按会话类型判权限（runs.py / policy.py）
        payload["run"] = os.environ["ODO_RUN"]
        payload["agent"] = os.environ.get("ODO_AGENT") or ""
        if os.environ.get("ODO_SUBJECT"):
            payload["subject"] = os.environ["ODO_SUBJECT"]  # 这轮在替谁办：改业务系统只该用他的身份（policy.person_check）
    url = os.environ["ODO_HUB_URL"].rstrip("/") + "/hub/cli"
    data = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['ODO_HUB_TOKEN']}"}
    # 服务端在内网，不走本机代理：Mac 上 HTTP(S)_PROXY 指着 Clash（127.0.0.1:7897），
    # 跑两分钟以上的命令（approval-cc 读几百条审批）会被代理掐断、回一个空的 502（11-27 踩过）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    res, attempt, give_up = None, 0, time.monotonic() + DRAIN_RETRY
    while True:
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            with opener.open(req, timeout=TIMEOUT) as r:
                res = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code == 503 and '"draining"' in text and time.monotonic() < give_up:
                time.sleep(1)   # 服务在停机收尾，这条没执行，什么命令都可以等它起来再发
                continue
            if e.code in (502, 503, 504) and attempt < len(RETRY_DELAYS) and _safe_to_retry(argv, e):
                time.sleep(RETRY_DELAYS[attempt])
                attempt += 1
                continue
            print(f"Odo 服务（{url}）返回 {e.code}：{text[:300]}", file=sys.stderr)
            return 1
        except Exception as e:
            if attempt < len(RETRY_DELAYS) and _is_transient(e) and _safe_to_retry(argv, e):
                time.sleep(RETRY_DELAYS[attempt])
                attempt += 1
                continue
            print(f"连不上 Odo 服务（{url}）：{e}。要临时在本机跑就加 ODO_LOCAL=1", file=sys.stderr)
            if argv and argv[0] in SAFE_RESEND and not _is_pre_connect_err(e):
                print("这条可能已经发出去了。要再发就把同一条命令原样再跑一次：字一个不改、不加 --uuid 和 --repeat，飞书会认出来，不会多发一条。", file=sys.stderr)
            return 1
    sys.stdout.write(res.get("stdout") or "")
    sys.stderr.write(res.get("stderr") or "")
    if res.get("code") == 2 and "invalid choice" in (res.get("stderr") or ""):
        print("（服务端上还没有这个命令：把本机改的代码更新到服务端（见 deploy/hub/README）；临时在本机跑加 ODO_LOCAL=1）", file=sys.stderr)
    return int(res.get("code") or 0)


def run_cli(body):
    """服务这边：照参数起一个 python -m odo，返回 {code, stdout, stderr}"""
    argv, files, stdin = body.get("argv"), body.get("files") or {}, body.get("stdin")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) or argv[0] in LOCAL_ONLY:
        return 400, {"error": "argv 不对"}
    if not isinstance(files, dict) or not all(isinstance(k, str) and k.startswith("@@odo-file-") and isinstance(v, str) for k, v in files.items()):
        return 400, {"error": "files 不对"}
    if not files and stdin is None and not body.get("run"):
        res = run_inproc(argv, body.get("owner"))
        if res is not None:
            return 200, res
    with tempfile.TemporaryDirectory(prefix="odo-cli-") as tmp:
        paths = {}
        for i, (key, text) in enumerate(files.items()):
            paths[key] = os.path.join(tmp, f"f{i}")
            if text.startswith(BIN_MARK):
                with open(paths[key], "wb") as f:
                    f.write(base64.b64decode(text[len(BIN_MARK):]))
            else:
                with open(paths[key], "w", encoding="utf-8") as f:
                    f.write(text)
        real = []
        for a in argv:
            opt, eq, val = a.partition("=")
            real.append(f"{opt}={paths[val]}" if eq and val in paths else paths.get(a, a))
        from . import owner
        env = {k: v for k, v in os.environ.items() if k not in ("ODO_OWNER", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")}
        env["ODO_LOCAL"] = "1"
        if owner.valid(body.get("owner")):
            env["ODO_OWNER"] = body["owner"]
        run = _run_tag(body)
        env.pop("ODO_HUB_RUN", None)
        env.pop("ODO_HUB_AGENT", None)
        if run:
            env["ODO_HUB_RUN"] = run["id"]  # 命令里要看是哪一轮的（复核放行只认为它起的那轮，review.may_decide）
            env["ODO_HUB_AGENT"] = run["agent"]  # 哪类会话：定时任务里不发授权卡（userauth.send_auth_card）
            denied = _check(run, argv)
            if denied:
                return 200, denied
        t0 = time.time()
        try:
            p = _run_cmd(real, stdin, env)
        except subprocess.TimeoutExpired:
            _record(run, argv, 124, t0, "Odo 服务上执行超时")
            return 200, {"code": 124, "stdout": "", "stderr": "Odo 服务上执行超时"}
    _record(run, argv, p.returncode, t0, p.stderr.strip() or p.stdout)  # crm-as 这类把接口报错打在 stdout 里
    return 200, {"code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def _run_cmd(real, stdin, env):
    """跑一条命令：预加载好的进程在就让它 fork 一个分身跑（warm.py，省一秒左右启动），不在、或没接上就起子进程"""
    from . import warm
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if warm.ready():
        try:
            return warm.run(real, stdin, env, cwd, TIMEOUT - 50)
        except warm.NotStarted:
            pass
    return subprocess.run([sys.executable, "-m", "odo", *real], input=stdin, capture_output=True, text=True,
                          timeout=TIMEOUT - 50, env=env, cwd=cwd)


# 代回进程（codex-reply）每 5 秒来拉的几条：在服务进程里直接算，不另起 python -m odo（起一个光启动就要 0.9 秒 CPU，
# 这几条一分钟二十来次，常年占服务端三分之一个核）。只收只读、或只动 Odo 自己库的；带轮次 id 的不走这里（要记运行、判权限）
_parser = None
_parser_lock = threading.Lock()


# 每条认哪些参数（带值的写 int / str）：参数对不上就照旧起子进程，argparse 不会在服务进程里报错
_INPROC_OPTS = {
    ("pending",): {"--window-min": int, "--settle": int, "--include-owner": None, "--takeover": str},
    ("review", "due"): {},
    ("todo", "due"): {"--claim": None, "--minutes": int, "--handoff-only": None, "--no-handoff": None, "--anytime-only": None,
                      "--clicked-only": None, "--waiting": str},
    ("codex-health", "take"): {},
    ("codex-health", "quota-take"): {},
}


def _inproc_key(argv):
    key = ("pending",) if argv[0] == "pending" else tuple(argv[:2])
    opts = _INPROC_OPTS.get(key)
    if opts is None:
        return None
    rest, i = argv[len(key):], 0
    while i < len(rest):
        kind = opts.get(rest[i], False)
        if kind is False:
            return None
        if kind is not None:
            if i + 1 >= len(rest) or rest[i + 1].startswith("-") or (kind is int and not rest[i + 1].isdigit()):
                return None
            i += 1
        i += 1
    return key


def run_inproc(argv, owner_v=None):
    """INPROC 里的命令就地算，返回 {code, stdout, stderr}；不是这几条、或参数解析不了，返回 None，照旧起子进程"""
    key = _inproc_key(argv)
    if key is None:
        return None
    global _parser
    with _parser_lock:
        if _parser is None:
            from .__main__ import build_parser
            _parser = build_parser()
    try:
        a = _parser.parse_args(argv)
    except SystemExit:
        return None
    from . import owner
    try:
        with owner.acting_as(owner_v if owner.valid(owner_v) else None):
            out = _dispatch(key, a)
    except SystemExit as e:
        return {"code": e.code if isinstance(e.code, int) else 1, "stdout": "", "stderr": "" if isinstance(e.code, int) else str(e.code or "")}
    except Exception as e:  # 跟子进程出错一样回非零，代回进程下一轮再来
        return {"code": 1, "stdout": "", "stderr": f"{type(e).__name__}: {e}"}
    return {"code": 0, "stdout": out + "\n", "stderr": ""}


def _dispatch(key, a):
    if key == ("pending",):
        from . import pending
        return pending.main_json(a)
    if key == ("review", "due"):
        from . import review
        return json.dumps(review.main(a), ensure_ascii=False, indent=1)
    if key == ("todo", "due"):
        from . import todos
        return todos.main(a)
    from . import codexhealth
    return codexhealth.main(a)


def _run_tag(body):
    """转发来的这一轮 id 和会话类型；格式不对的当没带"""
    import re
    run, agent = body.get("run"), body.get("agent") or ""
    if not isinstance(run, str) or not re.fullmatch(r"r_[\w-]{4,60}", run):
        return None
    from . import policy
    from . import agents
    known = set(policy.AGENT_TIERS) | set(agents.names())
    subject = body.get("subject")
    subject = subject if isinstance(subject, str) and re.fullmatch(r"ou_\w{4,64}", subject) else ""
    return {"id": run, "agent": agent if agent in known else "", "subject": subject}


def _check(run, argv):
    """按会话类型判这条命令能不能跑：观察期只记，enforce 才拦（policy.py）"""
    from . import people, policy, runs, todos
    tool, tier, ok, why = policy.strict_check(argv, run["agent"], run.get("subject"), people.owner_open_id(), case=lambda tid: todos.whose(tid, run["id"]))
    enforce = True   # 先判这条：后面两条观察期只记，判不过也照样放行
    if ok:
        tool, tier, ok, why = policy.check(run["agent"], argv)
        enforce = policy.enforcing(run["agent"])
    if ok:
        tool, tier, ok, why = policy.person_check(argv, run.get("subject"), _also_for(run.get("subject")))
        enforce = policy.person_enforcing()
    if ok:
        return None
    try:
        runs.event(run["id"], "tool.denied", tool, tier, " ".join(argv), agent=run["agent"], detail=("" if enforce else "observe: ") + why)
    except Exception:
        pass
    if not enforce:
        return None
    tail = "" if tool in getattr(policy, "OWN_ONLY", ()) else "确实需要的话，报给主人。"   # OWN_ONLY 的原因里已经写了接下来怎么办，不用去问主人
    return {"code": 5, "stdout": "", "stderr": f"这条命令没执行：{why}。{tail}"}


def _also_for(subject):
    """除了他本人，这轮还可以用谁的身份：主人本人（Odo 的开发者，测试时以他的身份）"""
    if not subject:
        return set()
    from . import people
    try:
        return {people.owner_open_id()} - {None, ""}
    except Exception:
        return set()


def _record(run, argv, code, t0, stderr):
    if not run:
        return
    from . import policy, runs
    tool, tier = policy.tool_of(argv)
    try:
        runs.event(run["id"], "tool.call", tool, tier, " ".join(argv), code=code, ms=int((time.time() - t0) * 1000),
                   detail=(stderr or "")[-300:] if code else runs.na_line(stderr), agent=run["agent"])
    except Exception:
        pass
