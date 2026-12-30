"""用 Codex 的应用接口（codex app-server，stdio JSON-RPC）跑一轮，代替 `codex exec`。

为什么：`codex exec` 建的对话 source 是 exec，
Codex 应用只列交互式的（vscode / cli），所以看不到。走 app-server 建的对话和应用自己建的一样，
按 cwd 归进本仓库的项目，还能用 thread/name/set 起名字（命名规则见 codexreply.thread_name）。

    code, thread_id, final = run_turn(prompt, cwd=ROOT, name="odo--回复--小禾--11-24")
    code, thread_id, final = run_turn(prompt, thread_id=已有的)        # 续接同一段对话

默认每次起一个 app-server 子进程，跑完就关、放开对话，Codex 应用随时能打开看。
（试过连本机共享服务 codex app-server daemon，想让应用静默刷新：应用只在启动不带额外配置参数时才连共享服务，
这版做不到；而共享服务会一直占着对话，应用里反而打不开，所以默认关掉，ODO_CODEX_DAEMON=1 才用。）

共享服务里 Codex 跑命令用的是服务自己的环境，所以 ODO_OWNER 等要经 thread 的 config
（shell_environment_policy.set）带进去，不能靠本进程的环境变量。
"""
import base64
import hashlib
import socket
import struct
import json
import os
import queue
import re
import subprocess
import threading
import time

CLIENT = {"name": "odo_codex_reply", "title": "Odo 代回", "version": "1"}
# 每条对话上一轮的上下文有多大（最后一次请求的输入 token）：codexreply 据此决定下一轮还续不续这条（太长就换新，见 codexreply.fresh_session）
LAST_CONTEXT = {}
# 每条对话最近一轮的用量和 shell 次数（codexreply 记进服务端的 agent_runs）
LAST_RUN = {}
SERVICE_TIER = os.environ.get("ODO_CODEX_SERVICE_TIER", "default")  # 不跟 config.toml 的快速档（fast）：代回不赶这几秒，快速档更耗额度
BUSY = 75  # 模型忙 / 限流：暂时的，换模型或过一会儿再跑
# 本机模型代理挂了一下会报 502 ECONNREFUSED：代理连不上也是暂时的，跟模型忙一样过几分钟接着同一条对话再跑
BUSY_RE = re.compile(r"capacity|overloaded|rate.?limit|too many requests|\b429\b|\b502\b|\b503\b|\b529\b"
                     r"|bad gateway|provider unreachable|ECONNREFUSED|connection refused"
                     r"|usage limit", re.I)
# 额度用完报「You've hit your usage limit. Try again at …」：当普通失败的话，在办、定时任务会各私聊主人一条。
# 额度用完也按模型忙处理：先停着、隔几分钟再试，只告诉主人一次（codexreply.busy_hit）
USAGE_LIMIT_RE = re.compile(r"usage limit", re.I)
# 模型满载时 Codex 不一定直接报错：会发 error（willRetry，429「Reconnecting... 1/5」）然后自己退避重试，一次等好几分钟。
# 不管的话会干等到整轮超时被掐。报了「忙、会重试」之后这么多秒还没恢复干活，就停掉这轮按模型忙处理，换备用模型
RETRY_GRACE = int(os.environ.get("ODO_CODEX_RETRY_GRACE") or 60)
# 断网不是限流：连模型服务的连接半路断了，本机代理（opencodex）不敢重发，自己报一个 429，
# Codex 只转述「429 Too Many Requests」。这种换模型没用（走的是同一条网络），还白停了在办。
# 真实原因在代理日志里，按对话 id 对得上（代理记的是 sha256 前 32 位）。
PROXY_LOG = os.path.expanduser(os.environ.get("ODO_OPENCODEX_USAGE") or "~/.opencodex/usage.jsonl")
NET_CAUSES = ("transport-ambiguous", "transport-unsent")
NET_RETRY_SECS = (5, 10, 20, 30, 60, 60, 60)  # 断网后用原模型隔这么多秒再接着跑（一段断网常有几分钟）
NET_RETRY_MAX = 12  # 中间有进展就从头数间隔，一共最多接这么多次


# 说明模型在干活的事件（流式输出、思考、用量）：报了「忙、会重试」之后再收到这些，就算恢复了
PROGRESS = {"item/agentMessage/delta", "item/reasoning/delta", "item/reasoning/summaryTextDelta", "thread/tokenUsage/updated"}


class AppServerError(RuntimeError):
    pass


class _Base:
    def __init__(self):
        self.q = queue.Queue()
        self.next_id = 0
        self.err = []

    def request(self, method, params, deadline, on_event=None):
        self.next_id += 1
        rid = self.next_id
        self.send({"id": rid, "method": method, "params": params})
        while True:
            msg = self.get(deadline)
            if msg.get("id") == rid and "method" not in msg:
                if msg.get("error"):
                    raise AppServerError(f"{method}：{msg['error'].get('message') or msg['error']}")
                return msg.get("result") or {}
            self.handle(msg, on_event)

    def get(self, deadline):
        left = deadline - time.time()
        if left <= 0:
            raise TimeoutError
        try:
            msg = self.q.get(timeout=left)
        except queue.Empty:
            raise TimeoutError
        if msg is None:
            raise AppServerError("app-server 退出了：" + " / ".join(self.err[-5:]))
        return msg

    def handle(self, msg, on_event):
        if "id" in msg and "method" in msg:  # 服务端来要批准：手册里没有要人点的环节，一律放行
            self.send({"id": msg["id"], "result": {"decision": "accept"}})
            return
        if on_event:
            on_event(msg)



class _Conn(_Base):
    """每次起一个 app-server 子进程（stdio JSON lines）"""
    kind = "stdio"

    def __init__(self, cmd, env, cwd):
        super().__init__()
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env, cwd=cwd, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except ValueError:
                continue
        self.q.put(None)

    def _read_err(self):
        for line in self.p.stderr:
            self.err.append(line.rstrip())
            del self.err[:-40]

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()


DAEMON_SOCK = os.path.expanduser("~/.codex/app-server-control/app-server-control.sock")


class _WSConn(_Base):
    """连本机 Codex 共享服务：unix socket 上的 WebSocket，文本帧里是 JSON-RPC"""
    kind = "daemon"

    def __init__(self, path=DAEMON_SOCK, timeout=10):
        super().__init__()
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(os.path.realpath(path))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = self.s.recv(4096)
            if not d:
                raise AppServerError("共享服务握手时断开")
            buf += d
        head, _, self.rest = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise AppServerError("共享服务握手失败：" + head.split(b"\r\n")[0].decode(errors="replace"))
        self.s.settimeout(None)
        self._wlock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _take(self, n):
        while len(self.rest) < n:
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.rest += d
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def _frame(self, op, data):
        hdr = bytearray([0x80 | op])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        with self._wlock:
            self.s.sendall(bytes(hdr) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self):
        msg = b""
        try:
            while True:
                b1, b2 = self._take(2)
                op, n = b1 & 0x0F, b2 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._take(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._take(8))[0]
                mask = self._take(4) if b2 & 0x80 else None  # 服务端发来的帧一般不带掩码
                data = self._take(n)
                if mask:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if op == 9:
                    self._frame(10, data)
                    continue
                if op == 8:
                    break
                if op in (1, 2, 0):
                    msg += data
                    if b1 & 0x80:
                        try:
                            self.q.put(json.loads(msg))
                        except ValueError:
                            pass
                        msg = b""
        except (OSError, EOFError):
            pass
        self.q.put(None)

    def send(self, obj):
        self._frame(1, json.dumps(obj, ensure_ascii=False).encode())

    def close(self):
        try:
            self._frame(8, b"")
        except OSError:
            pass
        try:
            self.s.close()
        except OSError:
            pass


def connect(codex, env, cwd):
    """先连共享服务，连不上起子进程"""
    if os.environ.get("ODO_CODEX_DAEMON", "0") == "1" and os.path.exists(DAEMON_SOCK):  # 默认不用：Codex 应用不连共享服务，用了反而一直占着对话，你在应用里打不开
        try:
            return _WSConn()
        except (OSError, AppServerError):
            pass
    from . import codexhome
    home = env.get("CODEX_HOME")
    extra = codexhome.args() if home == codexhome.HOME else codexhome.agent_args() if home == codexhome.AGENT_HOME else []
    return _Conn([codex, *extra, "app-server"], local_no_proxy(env), cwd)


_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def local_no_proxy(env):
    """模型代理在本机 127.0.0.1:10100。launchd 起的进程没有 NO_PROXY，Codex 会走 macOS 系统代理（Clash），
    Clash 一换线路就整片回空的 502（所有私聊、在办、定时任务会一起卡住）。本机地址一律直连。"""
    env = dict(env)
    for key in ("NO_PROXY", "no_proxy"):
        have = [h.strip() for h in (env.get(key) or "").split(",") if h.strip()]
        env[key] = ",".join(have + [h for h in _LOCAL_HOSTS if h not in have])
    return env


def show_in_app(thread_id):
    """让 Codex 应用马上看到这条新对话（外面建的对话侧栏不刷新，要退出重进）。
    应用只在自己建对话或重启时读列表；用它自己的链接 codex://threads/<id> 在后台（open -g）打开一次，
    侧栏就有了。代价是 Codex 窗口会切到这条对话，所以只在新建时打开，续接的不开。ODO_CODEX_APP_LINK=0 关掉。"""
    if os.environ.get("ODO_CODEX_APP_LINK", "0") != "1" or not thread_id:  # 默认不开
        return
    try:
        subprocess.run(["open", "-g", f"codex://threads/{thread_id}"], timeout=15, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass


def net_drop(thread_id, since, path=None, tries=3, max_bytes=8_000_000):
    """这条对话 since（秒）之后最后一次请求是不是断网断的（看代理日志）。日志读不到、对不上都当不是，照模型忙处理"""
    if not thread_id:
        return False
    cid = hashlib.sha256(thread_id.strip().encode()).hexdigest()[:32]
    for i in range(tries):
        last = None
        try:
            with open(path or PROXY_LOG, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - max_bytes))
                for raw in f:
                    if cid.encode() not in raw:
                        continue
                    try:
                        o = json.loads(raw)
                    except ValueError:
                        continue
                    if o.get("conversationId") == cid and (o.get("timestamp") or 0) >= int(since * 1000):  # 日志只精确到毫秒
                        last = o
        except OSError:
            return False
        if last and last.get("status") != 200:
            return last.get("failureCause") in NET_CAUSES
        if i < tries - 1:  # 代理那一行可能晚半拍才写
            time.sleep(0.5)
    return False


def run_turn_steady(prompt, *args, resume, on_drop=None, **kw):
    """run_turn，断网时用原模型隔几秒接着同一条对话再跑（resume 是接着跑时的提示）。返回 (退出码, thread_id, 最后一条回复, 是不是断网)：
    断网重试完还不行，退出码仍是 BUSY、最后一项 True，调用方别换模型、别停用模型"""
    step = total = 0
    while True:
        t0 = time.time()
        code, thread, final = run_turn(prompt, *args, **kw)
        if code == 2 and total:  # 前面已经跑过一截，接不上也别让调用方另开一条从头跑（会重发），当没连上、过几分钟再接
            return BUSY, thread, final, True
        if code != BUSY or USAGE_LIMIT_RE.search(final or "") or not net_drop(thread, t0):
            return code, thread, final, False
        if (LAST_RUN.get(thread) or {}).get("requests"):
            step = 0
        if step >= len(NET_RETRY_SECS) or total >= NET_RETRY_MAX:
            return code, thread, final, True
        wait = NET_RETRY_SECS[step]
        step, total = step + 1, total + 1
        if on_drop:
            on_drop(wait, total)
        time.sleep(wait)
        prompt = resume
        kw = {**kw, "thread_id": thread, "name": None, "images": None}


def run_turn(prompt, codex, env, cwd, thread_id=None, name=None, model=None, effort=None, timeout=900, developer=None,
             context_window=None, auto_compact_token_limit=None, sandbox=None, images=None, on_thread=None):
    """on_thread(thread_id)：一拿到对话 id 就告诉调用方（进程中途被杀时据此接着原对话办，codexreply 记在 inflight.json）。
    返回 (退出码, thread_id, 最后一条回复)。退出码：0 成功，1 出错，2 接不上原对话（什么都没跑，可以另开），
    75 模型忙（BUSY，可能已经跑了一半），124 超时"""
    deadline = time.time() + timeout
    conn = connect(codex, env, cwd)
    final, state, fresh = "", {"status": None, "error": None}, not thread_id
    try:
        conn.request("initialize", {"clientInfo": CLIENT}, deadline)
        conn.send({"method": "initialized"})
        common = {"cwd": cwd, "approvalPolicy": "never", "sandbox": sandbox or "danger-full-access"}
        pass_env = {k: env[k] for k in ("ODO_OWNER", "ODO_DRY_RUN", "ODO_RUN", "ODO_AGENT", "ODO_NIGHT", "ODO_SUBJECT") if env.get(k)}
        config = {}
        if pass_env:  # 共享服务里命令跑在服务自己的环境，要显式带进去
            config["shell_environment_policy"] = {"set": pass_env}
        if effort:  # 思考强度要经 thread 的 config 带：只放在 turn/start 的 effort 里会被忽略，实际按 ~/.codex/config.toml 的默认走
            config["model_reasoning_effort"] = effort  # （不显式写进 config，会全按默认档跑，分档不生效）
        if context_window:  # 可选：按需扩上下文（如 500000 / 872000，默认不传，避免跨 272k 触发 2x 消耗）
            config["model_context_window"] = int(context_window)
        if auto_compact_token_limit:
            config["model_auto_compact_token_limit"] = int(auto_compact_token_limit)
        if config:
            common["config"] = config
        if model:
            common["model"] = model
        if SERVICE_TIER:
            common["serviceTier"] = SERVICE_TIER
        if developer:  # 每一轮都带的开发者指令（语气核心 codex/tone.md）：比让它自己去读手册管用
            common["developerInstructions"] = developer
        if thread_id:
            try:
                res = conn.request("thread/resume", dict(common, threadId=thread_id, excludeTurns=True), deadline)
            except AppServerError as e:  # 接不上这条（Codex 应用正开着它、对话被删……），还没跑任何东西
                return 2, thread_id, f"接不上原对话：{e}"
        else:
            res = conn.request("thread/start", common, deadline)
        thread_id = (res.get("thread") or {}).get("id") or thread_id
        if on_thread and thread_id:
            try:
                on_thread(thread_id)
            except Exception:
                pass
        if name:
            conn.request("thread/name/set", {"threadId": thread_id, "name": name}, deadline)
        turn = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]
                + [{"type": "localImage", "path": p} for p in images or []]}  # 对方发的截图直接给它看
        if effort:
            turn["effort"] = effort

        usage = {"requests": 0, "usage_in": 0, "usage_cached": 0, "usage_out": 0, "usage_reasoning": 0,
                 "ttft_ms": None, "stream_chunks": 0,
                 "served_model": res.get("model") or (res.get("thread") or {}).get("model"),
                 "shell_calls": 0, "shell_failed": 0}
        LAST_RUN[thread_id] = usage
        t_turn = time.time()
        retry = {"at": None, "msg": ""}  # 最近一次「模型忙、会重试」的时间，模型恢复干活就清掉

        def on_event(msg):
            nonlocal final
            m, p = msg.get("method"), msg.get("params") or {}
            if m in PROGRESS or (m in ("item/started", "item/completed") and (p.get("item") or {}).get("type") != "userMessage"):
                retry["at"] = None
            if m == "item/agentMessage/delta":
                usage["stream_chunks"] += 1
                if usage["ttft_ms"] is None:
                    usage["ttft_ms"] = int((time.time() - t_turn) * 1000)
            elif m in ("item/reasoning/delta", "item/reasoning/summaryTextDelta") and usage["ttft_ms"] is None:
                usage["ttft_ms"] = int((time.time() - t_turn) * 1000)
            elif m == "item/completed":
                item = p.get("item") or {}
                if item.get("type") == "agentMessage" and item.get("text"):
                    final = item["text"]
                    if usage["ttft_ms"] is None:
                        usage["ttft_ms"] = int((time.time() - t_turn) * 1000)
                elif item.get("type") == "commandExecution":
                    usage["shell_calls"] += 1
                    if item.get("exitCode") not in (0, None):
                        usage["shell_failed"] += 1
            elif m == "turn/started":
                t = p.get("turn") or {}
                if t.get("model"):
                    usage["served_model"] = t["model"]
            elif m == "turn/completed":
                t = p.get("turn") or {}
                state["status"] = t.get("status") or "completed"
                state["error"] = t.get("error")
                if t.get("model"):
                    usage["served_model"] = t["model"]
            elif m == "thread/tokenUsage/updated":
                last = (p.get("tokenUsage") or {}).get("last") or {}
                if last.get("inputTokens"):
                    LAST_CONTEXT[p.get("threadId") or thread_id] = int(last["inputTokens"])
                    usage["requests"] += 1
                    usage["usage_in"] += int(last.get("inputTokens") or 0)
                    usage["usage_cached"] += int(last.get("cachedInputTokens") or 0)
                    usage["usage_out"] += int(last.get("outputTokens") or 0)
                    usage["usage_reasoning"] += int(last.get("reasoningOutputTokens") or last.get("reasoning_output_tokens") or 0)
            elif m == "error":
                state["error"] = p
                if p.get("willRetry") and BUSY_RE.search(json.dumps(p.get("error"), ensure_ascii=False)):
                    retry["at"] = retry["at"] or time.time()
                    retry["msg"] = (p.get("error") or {}).get("additionalDetails") or (p.get("error") or {}).get("message") or ""

        started = conn.request("turn/start", turn, deadline, on_event)
        turn_id = (started.get("turn") or {}).get("id")
        while state["status"] is None:
            give_up = retry["at"] + RETRY_GRACE if retry["at"] else None
            try:
                msg = conn.get(min(deadline, give_up) if give_up else deadline)
            except TimeoutError:
                if not (give_up and time.time() >= give_up and time.time() < deadline):
                    raise
                if retry["at"] is None:  # 刚好恢复了
                    continue
                try:  # 停掉这轮，别让它在后台接着重试、换了模型后两边一起跑
                    conn.send({"id": "interrupt", "method": "turn/interrupt", "params": {"threadId": thread_id, "turnId": turn_id}})
                except Exception:
                    pass
                note = f"（这一轮没跑完：模型忙，重试 {RETRY_GRACE} 秒还没恢复：{retry['msg']}）"
                return BUSY, thread_id, (final + "\n" + note) if final else note
            conn.handle(msg, on_event)
        if state["status"] != "completed":
            err = state["error"]
            msg = (err.get("message") if isinstance(err, dict) else err) or state["status"]
            note = f"（这一轮没跑完（{state['status']}）：{msg}）"
            # 跑到一半模型报「at capacity」，最后一句是半截话，只当退出码 1 的话看不出原因。
            # 模型忙是暂时的，单独给退出码，让调用方换模型接着这条对话再跑
            code = BUSY if BUSY_RE.search(json.dumps(err, ensure_ascii=False) if err else str(msg)) else 1
            return code, thread_id, (final + "\n" + note) if final else note
        return 0, thread_id, final
    except TimeoutError:
        return 124, thread_id, final or f"超过 {timeout // 60} 分钟没跑完"
    except AppServerError as e:
        return 1, thread_id, final or str(e)
    finally:
        conn.close()
        if fresh and conn.kind != "daemon":  # 走共享服务时应用自己会收到 thread/started，不用打开
            show_in_app(thread_id)
