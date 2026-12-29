"""服务模式（Odo 跑在服务端上，主人 11-24）的查看页登录：只放行 Odo 的主人。

不接飞书 OAuth（那要在开放平台登记新的重定向地址）：登录页点一下，Odo 把一条一次性登录链接
私聊发给主人（FEISHU_OWNER_CHAT_ID），点开就在这台浏览器上记 30 天。能收到这条私聊的只有主人自己。

    ODO_HUB=1                 打开服务模式：监听所有网卡，查看页要登录
    ODO_SESSION_SECRET=…      签会话 cookie 用的随机串（只放在服务器的 env 文件里）
    ODO_HUB_BASE=http://…     登录链接里的地址
    ODO_HUB_TOKEN=…           项目后端（CRM）调 /hub/send 的令牌
"""
import hashlib
import hmac
import os
import secrets
import time
from http.cookies import SimpleCookie

from . import store

COOKIE = "odo_session"
SESSION_TTL = 30 * 86400
LINK_TTL = 600
LINK_GAP = 60  # 一分钟内只发一条登录链接


def enabled():
    return os.environ.get("ODO_HUB") == "1"


def _secret():
    s = os.environ.get("ODO_SESSION_SECRET") or ""
    if len(s) < 32:
        raise RuntimeError("服务模式缺少 ODO_SESSION_SECRET（至少 32 位）")
    return s.encode()


def _sign(text):
    return hmac.new(_secret(), text.encode(), hashlib.sha256).hexdigest()


def make_session(now=None):
    exp = int(now or time.time()) + SESSION_TTL
    return f"{exp}.{_sign(str(exp))}"


def valid_session(value, now=None):
    try:
        exp, sig = (value or "").split(".", 1)
        return hmac.compare_digest(sig, _sign(exp)) and int(exp) > int(now or time.time())
    except (ValueError, RuntimeError):
        return False


def session_from_header(cookie_header):
    c = SimpleCookie()
    try:
        c.load(cookie_header or "")
    except Exception:
        return None
    m = c.get(COOKIE)
    return m.value if m else None


def set_cookie_header(value):
    return f"{COOKIE}={value}; Max-Age={SESSION_TTL}; Path=/; HttpOnly; SameSite=Lax"


def api_token_ok(header):
    """项目后端调 /hub/* 用的令牌（ODO_HUB_TOKEN，服务器 env 里各放一份）"""
    want = os.environ.get("ODO_HUB_TOKEN") or ""
    got = (header or "")[7:].strip() if (header or "").startswith("Bearer ") else ""
    return len(want) >= 32 and hmac.compare_digest(got, want)


def request_link(now=None, send=None):
    """给主人发一条一次性登录链接。返回 (ok, 说明)"""
    now = int(now or time.time())
    last = int(store.get_meta("hub_login_sent_at") or 0)
    if now - last < LINK_GAP:
        return False, "刚发过，看一下飞书里 Odo 的私聊"
    owner = os.environ.get("FEISHU_OWNER_CHAT_ID")
    base = (os.environ.get("ODO_HUB_BASE") or "").rstrip("/")
    if not owner or not base:
        return False, "服务器没配 FEISHU_OWNER_CHAT_ID 或 ODO_HUB_BASE"
    token = secrets.token_urlsafe(32)
    store.set_meta("hub_login_token", f"{hashlib.sha256(token.encode()).hexdigest()}:{now + LINK_TTL}")
    store.set_meta("hub_login_sent_at", str(now))
    if send is None:
        from .send import send_note
        send = send_note
    send(owner, f"[点这里登录 Odo 会话查看页]({base}/login/verify?t={token})\n\n10 分钟内有效，只能用一次。", "odo.hub_login")
    return True, "登录链接已发到你飞书里和 Odo 的私聊"


def consume_link(token, now=None):
    saved = store.get_meta("hub_login_token") or ""
    try:
        digest, exp = saved.split(":", 1)
    except ValueError:
        return False
    ok = bool(token) and hmac.compare_digest(digest, hashlib.sha256(token.encode()).hexdigest()) and int(exp) > int(now or time.time())
    if ok:
        store.set_meta("hub_login_token", "")
    return ok


LOGIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Odo 会话</title>
<style>
:root{--bg:#f6f5f2;--card:#fff;--text:#1f1f1f;--muted:#6b6b6b;--accent:#d8327a}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1e1e1e;--text:#eee;--muted:#9a9a9a}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:15px/1.6 -apple-system,"PingFang SC",sans-serif}
.c{background:var(--card);padding:32px 28px;border-radius:14px;width:min(340px,calc(100vw - 32px));box-sizing:border-box;text-align:center}
h1{margin:0 0 20px;font-size:20px}
button{width:100%;padding:11px;border:0;border-radius:9px;background:var(--accent);color:#fff;font-size:15px;cursor:pointer}
button:disabled{opacity:.6;cursor:default}
p{margin:14px 0 0;color:var(--muted);font-size:13px;min-height:1.6em}
</style></head><body><div class="c"><h1>Odo 会话</h1>
<button id="b">发登录链接到我的飞书</button><p id="m"></p></div>
<script>
const b=document.getElementById('b'),m=document.getElementById('m');
b.onclick=async()=>{b.disabled=true;
 try{const r=await fetch('login/request',{method:'POST',headers:{'X-Odo':'1'}});const j=await r.json();m.textContent=j.message||j.error||'';}
 catch(e){m.textContent='没发出去：'+e.message}
 setTimeout(()=>b.disabled=false,3000)};
</script></body></html>"""


VERIFY_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Odo 会话</title>
<style>
:root{--bg:#f6f5f2;--card:#fff;--text:#1f1f1f;--muted:#6b6b6b;--accent:#d8327a}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1e1e1e;--text:#eee;--muted:#9a9a9a}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:15px/1.6 -apple-system,"PingFang SC",sans-serif}
.c{background:var(--card);padding:32px 28px;border-radius:14px;width:min(340px,calc(100vw - 32px));box-sizing:border-box;text-align:center}
h1{margin:0 0 20px;font-size:20px}
button{width:100%;padding:11px;border:0;border-radius:9px;background:var(--accent);color:#fff;font-size:15px;cursor:pointer}
button:disabled{opacity:.6;cursor:default}
p{margin:14px 0 0;color:var(--muted);font-size:13px;min-height:1.6em}
</style></head><body><div class="c"><h1>Odo 会话</h1>
<button id="b">登录</button><p id="m"></p></div>
<script>
const b=document.getElementById('b'),m=document.getElementById('m');
const t=new URLSearchParams(location.search).get('t')||'';
b.onclick=async()=>{b.disabled=true;
 try{const r=await fetch('/login/verify',{method:'POST',headers:{'X-Odo':'1','Content-Type':'application/json'},body:JSON.stringify({t})});
  if(r.ok){location.replace('/');return}
  const j=await r.json();m.textContent=j.error||'';}
 catch(e){m.textContent='没登录上：'+e.message}
 b.disabled=false};
</script></body></html>"""
