"""无头后台服务的 HTTP 口：没有管理页面，只有三样
- 用户授权的回调（/oauth/callback、/oauth/go/…）：同事点授权卡片后飞书跳回来；
- 双机模式（ODO_HUB=1）下给执行机和别的项目调的 /hub/* 接口，凭 ODO_HUB_TOKEN 认；
- 本机 127.0.0.1 上的 /api/health，给 doctor 看服务在不在。
查在办、审能力、看运行统计都用命令行（python3 -m odo todo / ability / run …）。"""
import hashlib
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import hubauth, store, sync, userauth
from .config import PUBLIC_BASE

class Handler(BaseHTTPRequestHandler):
    server_version = "odo"

    def log_message(self, fmt, *args):
        if os.environ.get("ODO_WEB_LOG"):
            sys.stderr.write(fmt % args + "\n")

    # ---- 工具 ----
    def _host_ok(self):
        if hubauth.enabled():
            return True  # 服务模式按登录放行，不看 Host
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _authed(self):
        return not hubauth.enabled() or hubauth.valid_session(hubauth.session_from_header(self.headers.get("Cookie")))

    def _redirect(self, to, cookie=None):
        self.send_response(302)
        self.send_header("Location", to)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _hub_public_get(self, p, q):
        """授权回调；返回 True 表示已处理"""
        if p in ("/oauth/callback", "/odo-oauth/callback"):
            code, html = userauth.handle_callback(q)
            self._send(code, html, "text/html; charset=utf-8")
            return True
        m = re.match(r"^/(?:odo-)?oauth/go/([A-Za-z0-9_\-]+)$", p)
        if m:
            code, target = userauth.handle_go(m.group(1))
            if code == 302:
                self._redirect(target)
            else:
                self._send(code, target, "text/html; charset=utf-8")
            return True
        return False

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, msg):
        self._send(code, {"error": msg})

    # ---- 路由 ----
    def do_GET(self):
        if not self._host_ok():
            return self._error(403, "forbidden")
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        try:
            if self._hub_public_get(p, q):
                return
            if p == "/api/health":
                from . import listener
                return self._send(200, {"ok": True, "listener": dict(listener.status)})
            return self._error(404, "not found")
        except Exception as e:
            return self._error(500, str(e))

    def do_POST(self):
        if hubauth.enabled() and urlparse(self.path).path.startswith("/hub/"):
            return self._hub_api(urlparse(self.path).path)
        return self._error(404, "not found")

    def _hub_api(self, p):
        """给各项目后端调的接口（迁移第 3 步，CRM 起）。凭 ODO_HUB_TOKEN 认人，不看登录 cookie。"""
        if not hubauth.api_token_ok(self.headers.get("Authorization")):
            return self._error(401, "令牌不对")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return self._error(400, "bad json")
        if p == "/hub/cli":
            import contextlib
            from . import drain
            from .hubclient import run_cli
            try:
                with drain.hold(reject=True) if drain.worth_waiting(body.get("argv")) else contextlib.nullcontext():
                    if drain.draining():
                        raise drain.Draining()
                    code, res = run_cli(body)
                    return self._send(code, res)
            except drain.Draining:
                return self._send(503, {"error": "Odo 服务正在重启，这条没执行", "draining": True})
        if p == "/hub/chat-pack":
            from . import chatpack
            return chatpack.serve(self, body)
        if p == "/hub/doc-media":
            from . import docmedia
            return docmedia.serve(self, body)
        if p == "/hub/drive-file":
            from . import drivefile
            return drivefile.serve(self, body)
        if p == "/hub/doc-export":
            from . import docexport
            return docexport.serve(self, body)
        if p != "/hub/send":
            return self._error(404, "not found")
        to, to_type, msg_type, content = body.get("to"), body.get("to_type") or "chat_id", body.get("msg_type"), body.get("content")
        if not to or msg_type not in ("text", "interactive", "post") or content is None:
            return self._error(400, "要给 to、msg_type、content")
        from .feishu import FeishuError
        from .send import send_message
        try:
            # mood=""：项目自己定好了内容，服务不再往文字里加尾标
            data = send_message(to, msg_type, content, identity=body.get("identity"), flow=body.get("flow"),
                                to_type=to_type, uuid=body.get("uuid"), mood="")
        except FeishuError as e:
            return self._send(502, {"error": str(e), "feishu": True})
        except ValueError as e:
            return self._error(400, str(e))
        return self._send(200, {"message_id": data.get("message_id"), "chat_id": data.get("chat_id")})


class PublicHandler(Handler):
    """对外端口只提供 OAuth 回调。"""

    def _host_ok(self):
        return True

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/oauth/callback", "/odo-oauth/callback"):
            code, html = userauth.handle_callback(parse_qs(u.query))
            return self._send(code, html, "text/html; charset=utf-8")
        m = re.match(r"^/(?:odo-)?oauth/go/([A-Za-z0-9_\-]+)$", u.path)
        if m:
            code, target = userauth.handle_go(m.group(1))
            if code == 302:
                return self._redirect(target)
            return self._send(code, target, "text/html; charset=utf-8")
        return self._error(404, "not found")

    def do_POST(self):
        return self._error(404, "not found")


def _thread_serve(httpd):
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return t


def serve(port=8765, open_browser=False, ws=True, mirror=False):
    """mirror=True：镜像模式，只同步消息，不开长连接，也不恢复写表 / 授权任务、不撤 Typing。"""
    if not hubauth.enabled() and os.environ.get("ODO_HUB_URL") and not mirror:
        # 服务已经在别的机器上（双机模式）：本机不能再开长连接——同一个应用两处收消息，飞书会随机只推给其中一处
        print("服务在别的机器上（配了 ODO_HUB_URL），本机只同步、不开长连接", flush=True)
        mirror = True
    if mirror:
        ws = False
        sync.RESPOND = False
    host = "0.0.0.0" if hubauth.enabled() else "127.0.0.1"
    boot = store.now()
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"后台服务：{url}api/health", flush=True)
    _thread_serve(httpd)
    pub = urlparse(PUBLIC_BASE)
    if pub.hostname not in ("127.0.0.1", "localhost"):
        pport = pub.port or 80
        _thread_serve(ThreadingHTTPServer(("0.0.0.0", pport), PublicHandler))
        print(f"OAuth 回调：{PUBLIC_BASE}/oauth/callback", flush=True)
    import faulthandler
    import signal
    from . import drain
    drain.install()  # 停机先把手上的命令做完（drain.py）
    faulthandler.register(signal.SIGUSR1, all_threads=True)  # kill -USR1 <pid> 打印各线程调用栈
    if mirror:
        print("镜像模式：只同步和查看", flush=True)
        threading.Thread(target=sync.marks_loop, daemon=True).start()
        threading.Event().wait()
        return
    restored = store.restore_recalled_from_sends()  # 11-24 前被「This message was recalled」盖掉、sends 里还有原文的，补回来（只跑一次）
    if restored:
        print(f"补回撤回消息原文 {restored} 条", flush=True)
    threading.Thread(target=userauth.recover, daemon=True).start()
    from . import sendattempts
    threading.Thread(target=sendattempts.recover, daemon=True).start()
    from . import meetings, sheetupdate, userbitable
    threading.Thread(target=userbitable.recover, daemon=True).start()
    from . import larkrun, userworkflow
    threading.Thread(target=userworkflow.recover, daemon=True).start()
    threading.Thread(target=larkrun.recover, args=(boot,), daemon=True).start()
    threading.Thread(target=sheetupdate.recover, daemon=True).start()
    threading.Thread(target=meetings.recover, daemon=True).start()
    from . import usermail
    threading.Thread(target=usermail.recover, args=(boot,), daemon=True).start()  # 替本人发信发到一半被重启打断的，查清再改卡
    from . import reactions
    threading.Thread(target=reactions.sweep_loop, daemon=True).start()  # 撤超时的 Typing
    threading.Thread(target=sync.marks_loop, daemon=True).start()  # 补拉表情回应 / 已读
    from . import later
    threading.Thread(target=later.loop, daemon=True).start()  # 查资料这类排着晚点发的回复，到点发出
    from . import pending
    if pending.overdue_minutes() > 0:  # 待回太久没人认领（执行机上的 Codex 没在跑），告诉主人
        threading.Thread(target=pending.overdue_loop, daemon=True).start()
    try:
        if ws:
            from . import listener
            try:
                listener.run()  # 阻塞；断线会自动重连
            except ImportError:
                listener.status.update(error="未安装 lark-oapi，长连接没有启动：pip3 install --user lark-oapi")
                print(listener.status["error"], file=sys.stderr, flush=True)
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
