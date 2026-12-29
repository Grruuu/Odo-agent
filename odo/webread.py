"""Odo 自己的浏览器读网页（主人 12-02：查物流老在他电脑上弹窗；12-03：改回有头，弹验证他来过）。

代回进程里 Codex 自带的隐藏浏览器起不来（"browser access host is unavailable"），它就转去操作主人本机的 Chrome
（开标签、按键），窗口一直弹。这里常驻一个 Odo 专用的 Chrome：独立资料夹、只听 127.0.0.1，不碰主人自己的 Chrome。
12-02 是无头的，结果 17TRACK、Track123 都弹验证、一票没查成。12-03 起默认有头：平时窗口缩在程序坞里，
弹了验证就把那一页留着、窗口提到前面，Codex 私聊主人请他过一下，过了再跑同一条命令（cookie 留在资料夹里，之后少弹）。
`ODO_WEBREAD_HEADLESS=1` 换回无头。第一次调用时起，之后复用；每次开一页，读完关掉（弹验证的那页不关）。

    python3 -m odo web-read <网址> [--wait-text 文字] [--fill 文字 --click 按钮字] [--timeout 30] [--js 表达式] [--screenshot 图.png]

只在本机跑，只读：不登录、不填密码、不点提交（--js 只用来点开查询、翻页这类）。
"""
import base64
import fcntl
import itertools
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request

CHROME = os.environ.get("ODO_CHROME") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEFAULT_PORT = 9335
PORT = int(os.environ.get("ODO_HEADLESS_PORT") or DEFAULT_PORT)
PROFILE = os.path.expanduser(os.environ.get("ODO_HEADLESS_PROFILE") or "~/Library/Application Support/odo/headless-chrome")
TMP_ROOTS = tuple(os.path.realpath(p) for p in ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders"))


def headless():
    return (os.environ.get("ODO_WEBREAD_HEADLESS") or "").strip().lower() in ("1", "true", "yes", "on")

# 每页加载前跑：去掉无头特征；17track 第一次访问会盖一层新手引导、列表里只放演示单号 TestNumber00017，直接标成看过
PRELUDE = """
try { Object.defineProperty(navigator, 'webdriver', {get: () => undefined}); } catch (e) {}
try { if (location.hostname.endsWith('17track.net')) {
  localStorage.setItem('tourDone', JSON.stringify('true')); localStorage.setItem('firstDayTrack', '1'); } } catch (e) {}
"""

TEXT_JS = "document.body ? document.body.innerText : ''"

# 这些站点查询时先显示的占位字，消失了才算查完
DEFAULT_GONE = {"17track.net": ("查询中",), "track123.com": ("Tracking...", "查询中")}


def default_gone(url):
    host = urllib.parse.urlparse(url).hostname or ""
    return next((v for k, v in DEFAULT_GONE.items() if host == k or host.endswith("." + k)), ())


def _get(path, method="GET", timeout=3):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", "replace")
    try:
        return json.loads(body)
    except ValueError:
        return body


def _running():
    try:
        return _get("/json/version", timeout=1)
    except OSError:
        return None


def ensure_browser(wait=15):
    """没在跑就起一个 Chrome（脱离当前进程，命令结束后留着复用）；在跑的有头无头跟设置不一样就先关掉重起"""
    info = _running()
    if info and ("HeadlessChrome" in (info.get("User-Agent") or "")) == headless():
        return info
    if info:
        stop()
        end = time.time() + 10
        while _running() and time.time() < end:
            time.sleep(0.25)
    if not os.path.exists(CHROME):
        raise RuntimeError(f"本机没找到 Chrome：{CHROME}")
    os.makedirs(PROFILE, exist_ok=True)
    os.chmod(PROFILE, 0o700)
    subprocess.Popen([CHROME, *(["--headless=new"] if headless() else []), f"--user-data-dir={PROFILE}", "--remote-debugging-address=127.0.0.1",
                      f"--remote-debugging-port={PORT}", "--no-first-run", "--no-default-browser-check",
                      "--window-size=1400,1000", "--lang=zh-CN", "about:blank"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + wait
    while time.time() < end:
        info = _running()
        if info:
            if not headless():
                _window_state(info, "minimized")  # 平时缩在程序坞里，弹验证再提出来
            return info
        time.sleep(0.25)
    raise RuntimeError("Odo 的 Chrome 没起来")


VERIFY_WAIT = float(os.environ.get("ODO_WEBREAD_VERIFY_WAIT") or 300)  # 弹验证后等主人点几秒
NOTIFY_GAP = 30 * 60  # 同一个站 30 分钟内只通知一次
SHORT_WAIT = 20  # 早就通知过、他没来点的，后面的命令只等这几秒，别每条都干等 5 分钟
TAB_MAX_AGE = int(os.environ.get("ODO_WEBREAD_TAB_MAX_AGE") or NOTIFY_GAP)  # 留着过验证的标签最多留多久
MAX_KEPT_TABS = int(os.environ.get("ODO_WEBREAD_MAX_KEPT_TABS") or 2)  # 最多同时保留几张验证页，防标签堆积


def _is_ephemeral():
    """非默认端口或临时目录起的一次性实例：命令结束自动关掉，避免留下孤儿 Chrome 进程"""
    if PORT != DEFAULT_PORT:
        return True
    full = os.path.realpath(PROFILE)
    return any(full == r or full.startswith(r + os.sep) for r in TMP_ROOTS)


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _update_tabs(fn):
    """用文件锁读写 PROFILE/.tabs.json，记录各标签的创建者和时间（并发调用不互相覆盖）"""
    os.makedirs(PROFILE, exist_ok=True)
    lock_path = os.path.join(PROFILE, ".tabs.lock")
    tabs_path = os.path.join(PROFILE, ".tabs.json")
    try:
        with open(lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    with open(tabs_path, encoding="utf-8") as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        data = {}
                except (OSError, ValueError):
                    data = {}
                res = fn(data)
                tmp = tabs_path + f".{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                os.replace(tmp, tabs_path)
                return res
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
    except OSError:
        return None


def _track_tab(tid, keep=False, now=None):
    at = time.time() if now is None else now
    _update_tabs(lambda d: d.__setitem__(tid, {"at": at, "pid": os.getpid(), "keep": bool(keep)}))


def _untrack_tab(tid):
    _update_tabs(lambda d: d.pop(tid, None))


def prune_tabs(now=None, max_keep=None, max_age=None):
    """清理已退出进程泄漏的标签，以及超时或超上限的旧验证页；不碰 about:blank 和正在运行的并发会话标签"""
    now = time.time() if now is None else now
    max_keep = MAX_KEPT_TABS if max_keep is None else max_keep
    max_age = TAB_MAX_AGE if max_age is None else max_age
    try:
        raw = _get("/json/list", timeout=2)
    except OSError:
        return []
    if not isinstance(raw, list):
        return []
    pages = [t for t in raw if isinstance(t, dict) and t.get("type") == "page" and t.get("id")]
    if len(pages) <= 1:
        return []
    live = {t["id"]: t for t in pages}
    to_close = []

    def plan(tracked):
        for tid in list(tracked):
            if tid not in live:
                tracked.pop(tid, None)
        kept = []
        for t in pages:
            tid = t["id"]
            if (t.get("url") or "") == "about:blank":
                continue
            rec = tracked.get(tid)
            if rec is None:
                # 升级前遗留或会话恢复的未知页：记下首次看到的时间，视同滞留验证页受上限与超时约束
                rec = {"at": now, "pid": 0, "keep": True}
                tracked[tid] = rec
            if not rec.get("keep"):
                if not _pid_alive(rec.get("pid")):
                    to_close.append(tid)
                    tracked.pop(tid, None)
            elif now - float(rec.get("at") or 0) >= max_age:
                to_close.append(tid)
                tracked.pop(tid, None)
            else:
                kept.append((float(rec.get("at") or 0), tid))
        kept.sort()
        while len(kept) > max(0, max_keep):
            _, old_tid = kept.pop(0)
            to_close.append(old_tid)
            tracked.pop(old_tid, None)

    _update_tabs(plan)
    # 至少保留 1 个标签，避免关空最后一个页导致整个常驻 Chrome 退出
    limit = max(0, len(pages) - 1)
    closed = []
    for tid in to_close[:limit]:
        try:
            _get(f"/json/close/{tid}", timeout=2)
            closed.append(tid)
        except OSError:
            pass
    return closed


def _notify_owner(host, blocked):
    """弹验证就私聊主人。同一个站 30 分钟内只发一次"""
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        return "没配 FEISHU_OWNER_CHAT_ID，没通知"
    mark = os.path.join(PROFILE, ".notified.json")
    try:
        with open(mark) as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    if time.time() - seen.get(host, 0) < NOTIFY_GAP:
        return "30 分钟内已经通知过"
    import sys
    text = f"{host} 弹了验证，页面在你电脑上 Odo 的 Chrome 窗口里（已经提到最前面），帮我点一下～点完我接着查"
    r = subprocess.run([sys.executable, "-m", "odo", "send-note", "--to", chat, "--text", text, "--flow", "odo.web_read_verify",
                        "--mood", "none", "--repeat"], capture_output=True, text=True, timeout=60,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if r.returncode:
        return "通知失败：" + (r.stderr or r.stdout).strip()[:200]
    seen[host] = time.time()
    try:
        with open(mark, "w") as f:
            json.dump(seen, f)
    except OSError:
        pass
    return "已私聊主人"


def _notified_ago(host):
    """这个站上次通知主人是几秒前；没通知过返回 None"""
    try:
        with open(os.path.join(PROFILE, ".notified.json")) as f:
            return time.time() - json.load(f)[host]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _verify_wait(host):
    """等他点多久：从通知他那一刻起算满 VERIFY_WAIT；早通知过的只等 SHORT_WAIT"""
    ago = _notified_ago(host)
    return VERIFY_WAIT if ago is None else min(VERIFY_WAIT, max(SHORT_WAIT, VERIFY_WAIT - ago))


# 17TRACK 被限频时，每个单号下面写「查询不到」加这一句：是没查成，不是没有轨迹
LIMITED = re.compile(r"访问太频繁|需要您输入一次验证码")
BOX_WORDS = re.compile(r"安全验证|人机验证|请完成验证|拖动|滑块|verify you are human|i'm not a robot", re.I)


def _paint(page):
    """逼页面画一帧：后台标签页不渲染，淡入动画停在透明度 0，验证框等多久都「看不见」"""
    try:
        page.cmd("Page.captureScreenshot", format="jpeg", quality=10)
    except Exception:
        pass


def find_blocker(page, text, wait=2.0):
    """这一页被验证挡住没有，挡住了返回看到的字。
    验证框是淡入的，后台页里不画一帧就认不出来；
    页面自己写着「访问太频繁」的，认不出框也算"""
    limited = bool(LIMITED.search(text or ""))
    hint = limited or bool(BOX_WORDS.search(text or ""))
    end = time.time() + wait
    while True:
        if hint:
            _paint(page)
        box = page.eval(BLOCKER_JS)
        if box or limited:
            return box or "访问太频繁，要输验证码"
        if not hint or time.time() >= end:
            return None
        time.sleep(0.5)


def mark_unchecked(text):
    """把被验证挡住的单号从「查询不到」改成「没查成」。返回 (正文, 没查成的单号)"""
    nums, out = [], []
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if ln == "查询不到" and i + 1 < len(lines) and LIMITED.search(lines[i + 1]):
            if i:
                nums.append(lines[i - 1])
            out.append("没查成（被验证挡住，不代表没有轨迹）")
        elif LIMITED.search(ln):
            continue
        else:
            out.append(ln)
    if nums:  # 顶上「查询不到 (N)」把没查成的也数进去了，拿掉
        for i in range(len(out) - 1):
            if out[i] == "查询不到" and re.fullmatch(r"\(\d+\)", out[i + 1]):
                del out[i:i + 2]
                break
    return "\n".join(out), nums


def _clean(text):
    return "\n".join(ln for ln in (x.strip() for x in text.split("\n")) if ln)


def _wait_verified(page, wait):
    """等主人把验证点掉；点掉了返回 True。只关掉框、页面还写着「访问太频繁」的不算"""
    end = time.time() + wait
    while time.time() < end:
        time.sleep(2)
        try:
            if not page.eval(BLOCKER_JS) and not LIMITED.search(page.eval(TEXT_JS) or ""):
                return True
        except Exception:
            return False
    return False


def _activate():
    """把 Odo 这个 Chrome 进程提到最前（只认听 PORT 的那个进程，不碰主人自己的 Chrome）。
    光恢复窗口大小不够：窗口会压在别的程序底下，主人看不到（12-04）"""
    try:
        pid = subprocess.run(["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
                             timeout=5).stdout.split()[0]
        subprocess.run(["osascript", "-e", f'tell application "System Events" to set frontmost of '
                        f'(first process whose unix id is {int(pid)}) to true'], capture_output=True, timeout=5)
    except Exception:
        pass


def _new_tab(info):
    """在后台开一页（有头时不把缩着的窗口弹出来）"""
    from websockets.sync.client import connect
    with connect(info["webSocketDebuggerUrl"], open_timeout=5) as ws:
        ws.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": "about:blank", "background": True}}))
        while True:
            m = json.loads(ws.recv(timeout=10))
            if m.get("id") == 1:
                break
    if "error" in m:
        raise RuntimeError("开新页失败：" + str(m["error"].get("message")))
    tid = m["result"]["targetId"]
    return {"id": tid, "webSocketDebuggerUrl": f"ws://127.0.0.1:{PORT}/devtools/page/{tid}"}


def _window_state(info, state, target_id=None):
    """有头时把 Odo 那个 Chrome 窗口缩小（minimized）或提出来（normal）；失败不要紧"""
    try:
        from websockets.sync.client import connect
        with connect(info["webSocketDebuggerUrl"], open_timeout=5) as ws:
            if not target_id:
                ws.send(json.dumps({"id": 1, "method": "Target.getTargets"}))
                while True:
                    m = json.loads(ws.recv(timeout=5))
                    if m.get("id") == 1:
                        break
                pages = [t for t in (m.get("result") or {}).get("targetInfos", []) if t.get("type") == "page"]
                if not pages:
                    return
                target_id = pages[0]["targetId"]
            ws.send(json.dumps({"id": 2, "method": "Browser.getWindowForTarget", "params": {"targetId": target_id}}))
            while True:
                m = json.loads(ws.recv(timeout=5))
                if m.get("id") == 2:
                    break
            wid = (m.get("result") or {}).get("windowId")
            if wid is None:
                return
            ws.send(json.dumps({"id": 3, "method": "Browser.setWindowBounds",
                                "params": {"windowId": wid, "bounds": {"windowState": state}}}))
            while json.loads(ws.recv(timeout=5)).get("id") != 3:
                pass
    except Exception:
        pass


class Page:
    def __init__(self, ws_url):
        from websockets.sync.client import connect
        self.ws = connect(ws_url, max_size=None, open_timeout=10)
        self.ids = itertools.count(1)

    def cmd(self, method, **params):
        i = next(self.ids)
        self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv(timeout=30))
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error'].get('message')}")
                return msg.get("result") or {}

    def eval(self, expr):
        r = self.cmd("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            raise RuntimeError("页面脚本出错：" + str((d.get("exception") or {}).get("description") or d.get("text")))
        return (r.get("result") or {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def wait_text(page, wants, timeout, gone=(), min_wait=3.0, settle=3.0):
    """等到 wants 里任一段文字出现、gone 里的字都消失；没给 wants 就等页面文字不再变（settle 秒）。返回 (正文, 是否等到)"""
    start = changed = time.time()
    last = None
    while True:
        time.sleep(0.5)
        txt = page.eval(TEXT_JS) or ""
        now = time.time()
        if txt != last:
            last, changed = txt, now
        if now - start >= min_wait and not any(g in txt for g in gone):
            if wants:
                if any(w in txt for w in wants):
                    return txt, True
            elif txt.strip() and now - changed >= settle:
                return txt, True
        if now - start >= timeout:
            return txt, False


# 填第一个看得见的多行框 / 文本框（用原生 setter + input 事件，Vue / React 页面才认）
FILL_JS = """(async (text) => {
  const vis = e => e.offsetParent !== null && !e.disabled && !e.readOnly;
  const el = [...document.querySelectorAll('textarea')].find(vis) ||
             [...document.querySelectorAll('input[type=text],input[type=search],input:not([type])')].find(vis);
  if (!el) return 'no-input';
  el.focus();
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, text);
  el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
  return 'ok';
})"""
# 点文字正好等于它的那个按钮（看得见的里面最后一个：页头导航常有同名链接）
CLICK_JS = """(async (label) => {
  const els = [...document.querySelectorAll('button,a,[role=button],div,span,input[type=submit]')]
    .filter(e => e.offsetParent !== null && ((e.innerText || e.value || '').trim() === label));
  const inner = els.filter(e => !els.some(o => o !== e && e.contains(o)));
  const el = inner[inner.length - 1];
  if (!el) return 'no-button';
  el.click(); return 'ok';
})"""

# 看得见的验证框（只认真显示在屏幕上的：Track123 页面里常年藏着一个腾讯验证框在屏幕外）
BLOCKER_JS = """(() => {
  const words = /拖动|滑块|人机验证|安全验证|请完成验证|verify you are human|i'm not a robot/i;
  const shown = e => { const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth) return false;
    for (let p = e; p; p = p.parentElement) { const c = getComputedStyle(p);
      if (c.display === 'none' || c.visibility === 'hidden' || c.opacity === '0') return false; }
    return true; };
  for (const e of document.querySelectorAll('body *')) {
    if (e.children.length > 2) continue;
    const t = (e.textContent || '').trim();
    if (t.length < 60 && words.test(t) && shown(e)) return t;
  }
  return [...document.querySelectorAll('iframe')].some(f => /captcha|challenge|recaptcha|hcaptcha|turnstile/i.test(f.src) && shown(f)) ? 'captcha' : null;
})()"""


def read(url, wait_texts=None, timeout=30, js=None, screenshot=None, max_chars=20000, wait_gone=None, fill=None, click=None):
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError("只读 http / https 网址")
    started_here = not _running()
    info = ensure_browser()
    prune_tabs()
    tab = _new_tab(info)
    _track_tab(tab["id"], keep=False)
    page = Page(tab["webSocketDebuggerUrl"])
    keep = False
    try:
        ua = (info.get("User-Agent") or "").replace("HeadlessChrome", "Chrome")
        if ua:
            page.cmd("Network.setUserAgentOverride", userAgent=ua, acceptLanguage="zh-CN,zh;q=0.9,en;q=0.8")
        page.cmd("Page.enable")
        # 窗口缩在程序坞里时页面可视区可能是 0，验证框、懒加载都认不出来；固定一个视口
        page.cmd("Emulation.setDeviceMetricsOverride", width=1400, height=1000, deviceScaleFactor=0, mobile=False)
        page.cmd("Page.addScriptToEvaluateOnNewDocument", source=PRELUDE)
        page.cmd("Page.navigate", url=url)
        gone = tuple(wait_gone or ()) or default_gone(url)
        acts = fill is not None or click or js
        # 要先操作页面的：先等页面加载稳了再动手，等的字留到操作之后
        text, ok = wait_text(page, None if acts else wait_texts, min(timeout, 15) if acts else timeout, gone)
        out = {}
        if fill is not None:
            out["fill"] = page.eval(f"{FILL_JS}({json.dumps(fill)})")
            time.sleep(0.3)
        if click:
            out["click"] = page.eval(f"{CLICK_JS}({json.dumps(click)})")
        if js:
            out["js"] = page.eval(js)
        if acts:
            text, ok = wait_text(page, wait_texts, timeout, gone, min_wait=1.0)
        out = {"url": page.eval("location.href"), "title": page.eval("document.title"), "waited": ok, **out}
        if screenshot:
            data = page.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=False)["data"]
            path = os.path.abspath(os.path.expanduser(screenshot))
            with open(path, "wb") as f:
                f.write(base64.b64decode(data))
            out["screenshot"] = path
        text = _clean(text)
        blocked = find_blocker(page, text)
        blocker = None
        if blocked and headless():
            blocker = f"页面弹了验证（「{blocked}」）：不要去过，换另一个站查"
        elif blocked:
            host = urllib.parse.urlparse(url).hostname or url
            told = _notify_owner(host, blocked)
            first = "已经通知过" not in told
            if first:  # 通知过的不再抢一次前台、也不再多留一页
                _window_state(info, "normal", tab.get("id"))
                try:
                    page.cmd("Page.bringToFront")
                except Exception:
                    pass
                _activate()
            wait = _verify_wait(host)
            passed = wait > 0 and _wait_verified(page, wait)
            if passed:
                # 主人点掉了：接着等结果、重读
                text, ok = wait_text(page, wait_texts, timeout, gone, min_wait=1.0)
                text = _clean(text)
                _window_state(info, "minimized")
                passed = not LIMITED.search(text)
            if passed:
                out["verified"] = f"弹了验证（「{blocked}」），{told}，他已经点掉了，下面是点掉之后读到的"
            else:
                keep = first  # 这页留着给主人过验证
                if keep:
                    _track_tab(tab["id"], keep=True)
                blocker = (f"页面弹了验证（「{blocked}」），{told}；等了 {wait:.0f} 秒还没过。"
                           "你自己不要去过，也不用再私聊他；先换另一个站查，过一会儿原样再跑同一条命令")
        if blocker:
            out["blocker"] = blocker  # 放在正文前面：输出被截断也看得到
            text, nums = mark_unchecked(text)
            if nums:
                out["not_checked"] = nums
        out["chars"] = len(text)
        out["text"] = text[:max_chars] + ("\n…（截断，加 --max-chars 看更多）" if len(text) > max_chars else "")
        if not ok:
            want = " / ".join(wait_texts or []) or "页面稳定"
            left = [g for g in gone if g in text]
            out["note"] = (f"{timeout:g} 秒内没等到：{want}" + (f"，页面上还有「{'、'.join(left)}」" if left else "") +
                           "（可能还在加载、要验证码，或这个号查不到；可加大 --timeout 再读一次）")
        return out
    finally:
        page.close()
        if not keep:
            try:
                _get(f"/json/close/{tab['id']}")
            except OSError:
                pass
            _untrack_tab(tab["id"])
        if started_here and _is_ephemeral() and not keep:
            try:
                stop()
            except Exception:
                pass


def stop():
    """关掉常驻的 Odo Chrome（排障用）"""
    info = _running()
    if not info:
        return {"stopped": False, "note": "本来就没在跑"}
    from websockets.sync.client import connect
    with connect(info["webSocketDebuggerUrl"], open_timeout=5) as ws:
        ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
    return {"stopped": True}
