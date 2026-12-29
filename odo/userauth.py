"""按需授权，以用户身份查他的飞书消息。

主动（Odo 的流程自己判断要查）和被动（用户说「去看下我跟小禾的会话」）走同一个入口：

    from odo import user_search
    r = user_search("ou_xxx", "1Z4E2W090320261030", reason="确认运单在群里有没有人跟进",
                    flow="crm.sample_resend", identity="<签名>")
    # 有有效令牌：直接查完，结果卡片发给本人，r["status"] == "done"，r["results"] 是命中的消息
    # 没有：给本人发授权卡片，r["status"] == "waiting_auth"；他在电脑上同意后，回调存下令牌，
    #       这条查询自动接着跑完并把结果发给他。流程用 get_query / wait_query 取结果。

规矩：授权回调核对授权人就是被问的那个人；结果卡片只发给本人；每次以谁的身份、搜了什么都记在
user_queries；带出来的消息附原会话链接（飞书没有定位到单条消息的链接）。
"""
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

from . import store
from .config import BASE, OAUTH_REDIRECT_URI, PUBLIC_BASE, REDIRECT_URI, AUTH_RELAY, USER_SCOPES, env
from .feishu import FeishuError, client
from .send import drop_tilde, send_card

AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
TOKEN_URL = f"{BASE}/authen/v2/oauth/token"
STATE_TTL = 90 * 86400
KEEPALIVE_AFTER = 20 * 3600
KEEPALIVE_INTERVAL = 6 * 3600
TOKEN_INVALID = {99991668, 99991677, 99991663, 20005}
# 换新令牌时飞书明确说 refresh_token 不能用了（无效 / 过期 / 已撤销 / 已用过）：只有这些才删本地令牌，
# 网络抖动、5xx、没见过的错误码都留着，下次再续（12-02：误删主人令牌，所有同事的中转一起断）
REFRESH_DEAD = {20026, 20037, 20064, 20073, 20074, "invalid_grant"}
OWNER_ALERT_GAP = 12 * 3600
CN = timezone(timedelta(hours=8))
_run_lock = threading.Lock()
_token_lock = threading.Lock()


# ---------------- 令牌 ----------------
def _token_request(body, step):
    body = dict(body, client_id=env("FEISHU_APP_ID"), client_secret=env("FEISHU_APP_SECRET"))
    r = client().session.post(TOKEN_URL, json=body, timeout=20)
    d = r.json()
    if d.get("code", 0) != 0 or "access_token" not in d:
        raise FeishuError(step, d.get("code") or d.get("error"), d.get("error_description") or d.get("msg"))
    return d


def _save_token(open_id, d, clear_cards=True):
    now = store.now()
    store.db().execute(
        """INSERT OR REPLACE INTO user_tokens(open_id, access_token, refresh_token, expires_at,
             refresh_expires_at, scope, updated_at) VALUES(?,?,?,?,?,?,?)""",
        (open_id, d["access_token"], d.get("refresh_token"), now + int(d.get("expires_in") or 0),
         now + int(d.get("refresh_token_expires_in") or 0) if d.get("refresh_token") else None,
         d.get("scope"), now))
    store.db().commit()
    if clear_cards:
        _clear_auth_cards(open_id)


def _clear_auth_cards(open_id):
    """授权到了或令牌失效：之前那张卡片作废，下次缺权限可以重新发"""
    store.db().execute("DELETE FROM meta WHERE key LIKE ?", (f"auth_card:{open_id}:%",))
    store.db().commit()


def drop_token(open_id):
    store.db().execute("DELETE FROM user_tokens WHERE open_id=?", (open_id,))
    store.db().commit()
    _clear_auth_cards(open_id)
    _relayed.pop(open_id, None)


# ---------------- CRM（服务端）中转 ----------------
# 同事的令牌不存本机：每次向 CRM 取，内存里留 10 分钟（CRM 给的令牌离过期至少还有几分钟，过期前它会续）。
_relayed = {}          # open_id -> {"token", "scope", "at"}
_relay_auth_url = {}   # open_id -> CRM 的授权链接（他还没在 CRM 授权时）
RELAY_TTL = 600


def _owner():
    return env("FEISHU_OWNER_OPEN_ID", required=False)


def colleague_redirect_uri():
    """同事在 odo-hub 自己完成飞书授权用的回调地址；未配外部地址时返回空串（回退到 CRM 中转）。"""
    uri = (OAUTH_REDIRECT_URI or "").strip()
    if uri:
        return uri
    host = (urlparse(PUBLIC_BASE).hostname or "").lower()
    if host and host not in ("127.0.0.1", "localhost"):
        return REDIRECT_URI
    return ""


def direct_oauth_enabled(open_id):
    """这位同事的授权卡片是否直接走 odo-hub 自己的回调（不再经 CRM 中转和 ODO_EXTRA_SCOPES）。"""
    return bool(open_id) and open_id != _owner() and bool(colleague_redirect_uri())


def relay_enabled(open_id):
    return bool(AUTH_RELAY) and bool(open_id) and open_id != _owner()


def scopes_ok(open_id, scope):
    """这个人的令牌是否带着 scope 里要的权限（不算 offline_access）；飞书没返回 scope 时先当够用。"""
    granted = token_scopes(open_id)
    if granted is None:
        return True
    need = set((scope or USER_SCOPES).split()) - {"offline_access"}
    return need <= granted or ("bitable:app" in granted and all(n.startswith("base:") for n in need))


class OwnerAuthMissing(FeishuError):
    """中转要用主人的令牌证明身份，主人的令牌没了：这是 Odo 自己的问题，不是同事没授权。"""


class AuthImpossible(FeishuError):
    """飞书上认不出这个人（外部企业的人，或不在 Odo 应用的通讯录范围）：Odo 用不了他的身份，授权卡他也点不成。
    外部群里的人让 Odo 核对表格，中转回 404，不能直接报错。"""


# 用应用身份按 open_id 查通讯录，这几种错误码说明飞书认不出这个人：41050 不在通讯录权限范围（外部企业的人也是这个），
# 41012 不是有效用户（机器人之类），99992351 不是有效的 open_id
UNKNOWN_PERSON_CODES = {41050, 41012, 99992351}
UNKNOWN_PERSON_TTL = 6 * 3600
AUTH_IMPOSSIBLE_MSG = ("飞书上认不出这个人（多半是外部企业的人，或不在 Odo 应用的通讯录范围），Odo 用不了他的身份，"
                       "授权卡他也点不成：别让他点授权，也别借别人的权限替他查。"
                       "只读一份点名的文档时，knowledge-read / doc-export 会先看他本人或他所在的群是不是这份文档的协作者，"
                       "是就改用 Odo 应用身份只读；不是就请文档所有者把他或这个群加为协作者，或请他把内容导出后发过来")


def unknown_person(open_id):
    """飞书上认不出这个人（见 UNKNOWN_PERSON_CODES）。查不成（网络等）当认得出，照旧走授权。结果记 6 小时。"""
    if not (open_id or "").startswith("ou_") or open_id == _owner():
        return False
    key = f"unknown_person:{open_id}"
    hit = store.get_meta(key) or {}
    if hit.get("at") and store.now() - int(hit["at"]) < UNKNOWN_PERSON_TTL:
        return bool(hit.get("unknown"))
    try:
        client().get(f"/contact/v3/users/{open_id}", "按 open_id 认人", user_id_type="open_id")
        unknown = False
    except FeishuError as e:
        if e.code not in UNKNOWN_PERSON_CODES:
            return False
        unknown = True
    except Exception:
        return False
    store.set_meta(key, {"at": store.now(), "unknown": unknown})
    return unknown


class AuthCardSkipped(FeishuError):
    """定时任务里缺本人授权：不发授权卡，这一项跳过。"""


# 定时任务（巡查、复盘）是 Odo 自己起的，不是对方找来的：缺授权就跳过，不替这个给人发授权卡。
# 不然巡查读同事的表会自动发卡，Codex 照巡查规矩又撤回，对方飞书里多一条「消息已撤回」。
NO_AUTH_CARD_AGENTS = {"job"}


def _no_auth_card_session():
    agent = os.environ.get("ODO_HUB_AGENT") or os.environ.get("ODO_AGENT") or ""
    return agent in NO_AUTH_CARD_AGENTS


# 本机是镜像（Odo 服务在服务端，本机配了 ODO_HUB_URL）：主人令牌、授权回调都在服务端，本机库里没有。
# 在本机脚本里直接 import odo.userauth 取同事令牌，会查不到主人令牌、从本机发出「主人令牌失效」卡（服务端的令牌一直有效），
# 回调落在本机、服务端没有这次授权。
MIRROR_MSG = ("本机是镜像：主人令牌和授权都在服务端，本机不取令牌、也不发授权卡。"
              "这条要用 python3 -m odo …（自动转到服务端）跑，别在脚本里直接导入 odo 模块取令牌")


class MirrorNoAuthCard(FeishuError):
    """本机是镜像：授权卡只由服务端发（本机发的卡回调对不上，点了也办不成）。"""


def _refuse_on_mirror(step):
    if _hub_url():
        raise MirrorNoAuthCard(step, None, MIRROR_MSG)


OWNER_MISSING_MSG = ("Odo 这边主人（主人）的令牌失效了，不是他没授权：别让他点授权卡，也别说他没授权；"
                     "已私聊主人重新授权，等主人点完再试，先跟他说这边要晚一点")


def _owner_lock():
    import fcntl
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    f = open(os.path.join(DATA_DIR, "owner_alert.lock"), "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def alert_owner_missing():
    """主人的令牌没了：私聊主人一张授权卡（12 小时一张），让他点一下恢复。发失败不影响调用方。"""
    owner = _owner()
    if not owner or _hub_url():   # 镜像上没有主人令牌是常态：主人令牌真失效时由服务端自己发这张
        return None
    try:
        with _owner_lock():
            key = "owner_auth_alert"
            last = store.get_meta(key) or {}
            if last.get("at") and store.now() - int(last["at"]) < OWNER_ALERT_GAP:
                return last.get("message_id")
            if local_token(owner):
                return None
            mid = _send_auth_card_now(owner, "Odo 的主人令牌失效了，点一下重新授权", [
                "同事的读表、写表授权都要用你的令牌向 CRM 证明身份，现在这一环断了，他们的事会卡住。"
                "在**电脑上**点下面的按钮，飞书页面里点同意，点完就恢复"], "Odo", "odo.owner_auth", None, None)
            store.set_meta(key, {"at": store.now(), "message_id": mid})
            return mid
    except Exception:
        return None


def relay_token(open_id, fresh=False, extra=None):
    """向 CRM 取这位同事授权给 Odo 的令牌；没授权时记下 CRM 的授权链接、返回 None。
    extra：这次要用、不在默认授权里的权限（如 ["approval"] 读审批知会，见 CRM ODO_EXTRA_SCOPES），记下的授权链接会带上它。"""
    if not relay_enabled(open_id):
        return None
    hit = _relayed.get(open_id)
    if hit and not fresh and not extra and store.now() - hit["at"] < RELAY_TTL:
        return hit["token"]
    owner = _owner()
    caller = valid_token(owner) if owner else None
    if not caller:
        raise OwnerAuthMissing("向 CRM 取同事的授权", msg=MIRROR_MSG if _hub_url() else OWNER_MISSING_MSG)
    try:
        r = client().session.post(AUTH_RELAY, json={"openId": open_id, **({"extra": list(extra)} if extra else {})},
                                  headers={"Authorization": f"Bearer {caller}"}, timeout=20)
        d = r.json()
    except Exception as e:  # 网络、非 JSON
        raise FeishuError("向 CRM 取同事的授权", msg=str(e)[:200])
    if r.status_code == 200 and d.get("accessToken"):
        _relayed[open_id] = {"token": d["accessToken"], "scope": d.get("scope") or "", "at": store.now()}
        if d.get("authorizeUrl"):   # 令牌缺本次要的权限时（比如只授过写表、现在要查消息）拿它重新授权
            _relay_auth_url[open_id] = d["authorizeUrl"]
        return d["accessToken"]
    if r.status_code == 409 and d.get("authorizeUrl"):
        _relay_auth_url[open_id] = d["authorizeUrl"]
        _relayed.pop(open_id, None)
        return None
    if r.status_code == 404 and unknown_person(open_id):
        raise AuthImpossible("向 CRM 取同事的授权", 404, AUTH_IMPOSSIBLE_MSG)
    raise FeishuError("向 CRM 取同事的授权", r.status_code, d.get("message") or r.text[:200])


def relay_tick(resume=None):
    """问一轮 CRM：等着授权的同事里，已经在 CRM 授权的，接着跑他的事。返回接着跑了谁。"""
    if not AUTH_RELAY:
        return []
    try:  # 等着接通邮箱的人（usermail.py）：授权了就核对、转交 Codex 告诉他
        from . import usermail
        usermail.resume_waiting()
    except Exception:
        pass
    try:  # 等授权的订会议 / 换会议室（meetings.py）
        from . import meetings
        meetings.resume()
    except Exception:
        pass
    ids = sorted({r[0] for t in ("user_queries", "user_writes", "user_workflows", "lark_runs")
                  for r in store.db().execute(f"SELECT DISTINCT open_id FROM {t} WHERE status='waiting_auth'")})
    done = []
    for oid in ids:
        if not relay_enabled(oid):
            continue
        try:
            if not relay_token(oid, fresh=True):
                continue
        except Exception:
            continue
        # 按权限分开接着跑：只授过写表的人，等着查消息的那条先别跑，不然每分钟都会再发一张授权卡片
        from .config import BITABLE_SCOPES, DOCS_READ_SCOPES
        ran = False
        if resume:
            resume(oid); ran = True
        else:
            if scopes_ok(oid, USER_SCOPES):
                globals()["resume"](oid); ran = True
            if scopes_ok(oid, BITABLE_SCOPES):
                from . import userbitable
                userbitable.resume(oid); ran = True
            if scopes_ok(oid, DOCS_READ_SCOPES):
                from . import knowledge
                knowledge.resume(oid); ran = True
            from .config import WORKFLOW_SCOPES
            if scopes_ok(oid, WORKFLOW_SCOPES):
                from . import userworkflow
                userworkflow.resume(oid); ran = True
            from . import larkrun, sheetupdate
            if larkrun.ready(oid):
                larkrun.resume(oid); ran = True
            if scopes_ok(oid, sheetupdate.SHEET_SCOPE):
                sheetupdate.resume(oid); ran = True
        if ran:
            done.append(oid)
    return done


def relay_loop(interval=60):
    """serve 里常驻：同事在 CRM（服务端）上授权完，本机收不到回调，就隔一会儿问一次 CRM，取到了接着跑他等着授权的事。"""
    while True:
        time.sleep(interval)
        try:
            relay_tick()
        except Exception:
            pass


def _refresh_lock():
    """续期的跨进程锁：hub 每条命令单独起一个进程，线程锁拦不住（12-02：三条 bitable-read 同时续主人的令牌，
    飞书 refresh_token 只能用一次，后来的进程续失败就把令牌删了）。"""
    import fcntl
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    f = open(os.path.join(DATA_DIR, "token_refresh.lock"), "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _fresh_from(cur, row, now):
    """别的进程 / 线程刚续过（refresh_token 换了、新令牌还没快过期）就返回它续好的令牌。"""
    if cur and cur["refresh_token"] != row["refresh_token"] and cur["expires_at"] and cur["expires_at"] > now + 120:
        return cur["access_token"]
    return None


def _refresh_row(row):
    """用一次性 refresh_token 换新令牌（跨进程加锁防并发重复消耗）。成功返回新 access_token；
    refresh_token 确实失效时删掉本地令牌、返回 None；临时失败不删，返回 None。"""
    open_id = row["open_id"]
    q = "SELECT * FROM user_tokens WHERE open_id=?"
    with _token_lock, _refresh_lock():
        cur = store.db().execute(q, (open_id,)).fetchone()
        if not cur:
            return None
        now = store.now()
        hit = _fresh_from(cur, row, now)
        if hit:
            return hit
        if not cur["refresh_token"] or (cur["refresh_expires_at"] or 0) <= now + 60:
            drop_token(open_id)
            return None
        try:
            d = _token_request({"grant_type": "refresh_token", "refresh_token": cur["refresh_token"]}, "刷新用户令牌")
        except FeishuError as e:
            again = store.db().execute(q, (open_id,)).fetchone()
            hit = _fresh_from(again, cur, store.now())
            if hit:
                return hit
            if e.code in REFRESH_DEAD:
                drop_token(open_id)
            return None
        except Exception:  # 网络、非 JSON：留着令牌，下次再续
            return None
        if not d.get("scope") and cur["scope"]:
            d = dict(d, scope=cur["scope"])
        # 续期不是新授权、权限没变：不作废那张授权卡，不然缺权限的事每续一次期就再发一张（12-04）
        _save_token(open_id, d, clear_cards=set((d.get("scope") or "").split()) != set((cur["scope"] or "").split()))
        return d["access_token"]


def local_token(open_id):
    """只读本机 / odo-hub user_tokens 里的有效令牌（快过期自动续期），不走 CRM 中转。"""
    row = store.db().execute("SELECT * FROM user_tokens WHERE open_id=?", (open_id,)).fetchone()
    if not row:
        return None
    now = store.now()
    if row["expires_at"] and row["expires_at"] > now + 120:
        return row["access_token"]
    if row["refresh_token"] and (row["refresh_expires_at"] or 0) > now + 60:
        return _refresh_row(row)
    drop_token(open_id)
    return None


def has_direct_grant(open_id):
    """这个人在 Odo 自己的授权卡上授权过、令牌还能用（odo-hub user_tokens 里有、续期凭证没过期）。不续期、不发网络请求。
    CRM 那边没有这种授权的记录：代调 CRM、看授权名单时靠它补上（不然授权几次仍被当成没授权）。"""
    if not open_id:
        return False
    row = store.db().execute("SELECT expires_at, refresh_token, refresh_expires_at FROM user_tokens WHERE open_id=?",
                             (open_id,)).fetchone()
    if not row:
        return False
    now = store.now()
    return bool((row["expires_at"] or 0) > now or (row["refresh_token"] and (row["refresh_expires_at"] or 0) > now))


def valid_token(open_id):
    """有效的 user_access_token：先看 odo-hub 本地 user_tokens，没有再兜底 CRM 中转。"""
    tok = local_token(open_id)
    if tok:
        return tok
    if open_id and open_id == _owner():
        alert_owner_missing()
        return None
    if not relay_enabled(open_id):
        return None
    try:
        return relay_token(open_id)
    except AuthImpossible:
        return None   # 认不出的人：当没授权，要发卡时 send_auth_card 说清为什么发不成


def token_for(open_id, extra=None):
    """需要特定扩展权限（邮件 / 审批）时取令牌：优先本地 user_tokens，缺失再看 CRM 中转。
    开了 odo-hub 直连 OAuth 时，中转连不上或认不出人不抛错（后续发 odo-hub 自己的授权卡）。"""
    tok = local_token(open_id)
    if tok:
        return tok
    if relay_enabled(open_id):
        try:
            return relay_token(open_id, fresh=True, extra=extra)
        except (OwnerAuthMissing, AuthImpossible):
            raise
        except FeishuError:
            if direct_oauth_enabled(open_id):
                return None
            raise
    return None


def keepalive_tick(now=None):
    """定时保活 odo-hub user_tokens：飞书 refresh_token 7 天过期，把 20 小时没续过的提前续一次。"""
    now = int(now or store.now())
    cutoff = now - KEEPALIVE_AFTER
    rows = store.db().execute(
        "SELECT * FROM user_tokens WHERE refresh_token IS NOT NULL AND refresh_token != '' "
        "AND (updated_at IS NULL OR updated_at < ?)", (cutoff,)
    ).fetchall()
    res = {"refreshed": 0, "failed": []}
    for row in rows:
        if row["refresh_expires_at"] and row["refresh_expires_at"] <= now + 60:
            continue
        try:
            if _refresh_row(row):
                res["refreshed"] += 1
            else:
                res["failed"].append(f"{row['open_id']}: 没续成")
        except Exception as e:
            res["failed"].append(f"{row['open_id']}: {e}")
    return res


def keepalive_loop(interval=KEEPALIVE_INTERVAL, first_delay=60):
    """serve 启动后常驻保活本地 user_tokens（每 6 小时一轮，和原 CRM 保活同口径）。"""
    time.sleep(first_delay)
    while True:
        try:
            keepalive_tick()
        except Exception:
            pass
        time.sleep(interval)


def authorize_url(state, scope=None, redirect_uri=None):
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": env("FEISHU_APP_ID"), "response_type": "code",
        "redirect_uri": redirect_uri or REDIRECT_URI, "scope": scope or USER_SCOPES, "state": state})


def short_authorize_url(state, redirect_uri):
    """回调地址以 /callback 结尾时，给出短跳转地址（如 …/odo-oauth/go/<state>），放进卡片兜底文字链接。"""
    if redirect_uri and redirect_uri.endswith("/callback"):
        return redirect_uri[:-len("/callback")] + f"/go/{state}"
    return None


def _state_alive(st):
    """授权卡在 STATE_TTL（90 天）内点几次都行，点过一次不作废：
    看到「已失效」的，全是同一张卡第一次已经授权成功、过后又点了一次，以为没授权上。每次点都是飞书新发的一次性授权码，
    换令牌后照旧核对登录的就是卡片发给的人，重复点只是再授权一次。"""
    return bool(st) and store.now() - st["created_at"] <= STATE_TTL


def handle_go(state):
    """处理 /oauth/go/<state> 短链接：核对未过期后 302 跳到飞书授权页。返回 (status, target_or_html)。"""
    st = store.db().execute("SELECT * FROM auth_states WHERE state=?", (state,)).fetchone()
    if not _state_alive(st):
        return 400, PAGE.format("这个授权链接已经失效了，需要的时候我再发一张授权卡片给你")
    cols = st.keys()
    ruri = (st["redirect_uri"] if "redirect_uri" in cols and st["redirect_uri"] else None) or REDIRECT_URI
    ask = (st["scope"] if "scope" in cols and st["scope"] else None) or _full_ask()[0]
    return 302, authorize_url(state, ask, redirect_uri=ruri)


def token_scopes(open_id):
    """这个人的令牌带着哪些权限；没有令牌或飞书没返回 scope 时为 None。"""
    row = store.db().execute("SELECT scope FROM user_tokens WHERE open_id=?", (open_id,)).fetchone()
    if not row and open_id in _relayed:
        return set(_relayed[open_id]["scope"].split()) or None
    if not row or not row["scope"]:
        return None
    return set(row["scope"].split())


# ---------------- 用户身份调用 ----------------
def _ureq(token, method, path, step, **kw):
    kw.setdefault("timeout", 20)
    r = client().session.request(method, f"{BASE}{path}", headers={"Authorization": f"Bearer {token}"}, **kw)
    try:
        d = r.json()
    except ValueError:
        raise FeishuError(step, r.status_code, r.text[:200])
    if d.get("code") != 0:
        raise FeishuError(step, d.get("code"), d.get("msg"))
    return d.get("data") or {}


def _iso(v, end=False):
    """'2026-11-01' / '2026-11-01 10:00' / 秒级时间戳 → iso8601（北京时间）。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) or str(v).isdigit():
        dt = datetime.fromtimestamp(int(v), CN)
    else:
        s = str(v).strip()
        fmt = "%Y-%m-%d %H:%M" if " " in s else "%Y-%m-%d"
        dt = datetime.strptime(s, fmt).replace(tzinfo=CN)
        if end and fmt == "%Y-%m-%d":
            dt += timedelta(days=1) - timedelta(seconds=1)
    return dt.isoformat(timespec="seconds")


def _text(msg_type, content):
    if msg_type == "merge_forward":
        from . import forwards
        return forwards.text(content)
    try:
        c = json.loads(content) if isinstance(content, str) else (content or {})
    except ValueError:
        return ""
    if msg_type == "text":
        return c.get("text", "")
    if msg_type == "post":
        post = c if "content" in c or "title" in c else next(iter(c.values()), {})
        head = [post["title"]] if post.get("title") else []
        lines = []
        # 图文里的图也要留个记号（截图 + @Odo，图被丢掉，Codex 不知道有图，会照库里旧状态答错）
        marks = {"img": "[图片]", "media": "[视频]"}
        for line in post.get("content") or []:
            lines.append("".join(seg.get("text") or seg.get("user_name")
                                 or (f":{seg['emoji_type']}:" if seg.get("emoji_type") else "")
                                 or marks.get(seg.get("tag"), "") for seg in line))
        # 段与段之间的空行要留着：同事定好的邮件稿靠它分段，丢了 Codex 就把几段连成一块写进信里
        body = re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", "\n".join(lines)).strip("\n")
        lines = head + [body]
        from .msgimage import post_files, post_folders  # 随文字一起发的附件，不列出来 Codex 不知道有文件
        names = [f.get("file_name") or f["file_key"] for f in post_files(c)]
        if names:
            lines.append("[附件] " + "、".join(names) + "（msg-file 下载）")
        lines += [f"[文件夹] {n}" for n in post_folders(c)]
        return "\n".join(x for x in lines if x)
    if msg_type == "interactive":
        parts = [((c.get("header") or {}).get("title") or {}).get("content") or c.get("title") or ""]
        def walk(els):  # 折叠面板里的也要（12-02 分块消息「已理好」收在下拉框里，记录里漏了 Codex 就不知道说过）
            for e in els or []:
                if not isinstance(e, dict):
                    continue
                if e.get("tag") in ("markdown", "lark_md"):
                    parts.append(e.get("content") or "")
                elif e.get("tag") == "collapsible_panel":
                    parts.append(((e.get("header") or {}).get("title") or {}).get("content") or "")
                    walk(e.get("elements"))
        walk((c.get("body") or {}).get("elements") or c.get("elements"))
        return "\n".join(p for p in parts if p)
    if msg_type == "file":
        return f"[文件] {c.get('file_name', '')}"
    if msg_type == "folder":
        return f"[文件夹] {c.get('file_name', '')}".strip()
    return f"[{msg_type}]"


def _name(open_id):
    if not open_id:
        return ""
    u = store.user(open_id)
    if not u:
        from .sync import refresh_user
        refresh_user(open_id)
        u = store.user(open_id)
    return (u or {}).get("name") or open_id


def _who(sid):
    if not sid:
        return ""
    if sid.startswith("ou_"):
        return _name(sid)
    bot = store.get_meta("bot") or {}
    return bot.get("name", "Odo") if sid == bot.get("app_id") else "机器人"


def _chat_name(chat_id, is_p2p, searcher, senders):
    if is_p2p:
        others = [s for s in senders if s and s != searcher]
        return f"与{_who(others[0])}的单聊" if others else "单聊"
    c = store.chat(chat_id)
    if c and c.get("name"):
        return c["name"]
    try:
        return client().chat_info(chat_id).get("name") or "群聊"
    except FeishuError:
        return "群聊"


def _search(token, query, filters, limit):
    body = {"query": (query or "")[:50]}
    f = {}
    for k in ("from_ids", "chat_ids", "chat_type"):
        if filters.get(k):
            f[k] = filters[k]
    tr = {k: v for k, v in (("start_time", _iso(filters.get("start"))), ("end_time", _iso(filters.get("end"), True))) if v}
    if tr:
        f["time_range"] = tr
    if f:
        body["filter"] = f
    hits, params = [], {"page_size": 30, "user_id_type": "open_id"}
    while len(hits) < limit:
        d = _ureq(token, "POST", "/im/v1/messages/search", "以用户身份搜索消息", params=params, json=body)
        hits += d.get("items") or []
        if not d.get("has_more") or not d.get("page_token"):
            break
        params["page_token"] = d["page_token"]
    return hits[:limit]


def _read(token, hit, searcher):
    meta = hit.get("meta_data") or {}
    mid = meta.get("message_id") or hit.get("id")
    m = (_ureq(token, "GET", f"/im/v1/messages/{mid}", "以用户身份读消息",
               params={"card_msg_content_type": "user_card_content", "user_id_type": "open_id"}).get("items") or [{}])[0]
    cid = m.get("chat_id") or meta.get("chat_id")
    t = int(m.get("create_time") or 0)
    context = []
    try:
        around = _ureq(token, "GET", "/im/v1/messages", "以用户身份读上下文", params={
            "container_id_type": "chat", "container_id": cid, "sort_type": "ByCreateTimeAsc",
            "start_time": str(t // 1000 - 1800), "end_time": str(t // 1000 + 1800), "page_size": 50,
            "card_msg_content_type": "user_card_content"}).get("items") or []
        ids = [x["message_id"] for x in around]
        i = ids.index(mid) if mid in ids else -1
        if i >= 0:
            for x in around[max(0, i - 2):i] + around[i + 1:i + 3]:
                context.append({"message_id": x["message_id"], "sender_id": (x.get("sender") or {}).get("id"),
                                "create_time": int(x.get("create_time") or 0),
                                "text": _text(x.get("msg_type"), (x.get("body") or {}).get("content"))})
    except FeishuError:
        pass
    sender = (m.get("sender") or {}).get("id") or meta.get("from_id")
    senders = [sender] + [c["sender_id"] for c in context]
    for c in context:
        c["sender_name"] = _who(c["sender_id"])
    return {
        "message_id": mid, "chat_id": cid,
        "chat_name": _chat_name(cid, meta.get("is_p2p_chat"), searcher, senders),
        "sender_id": sender,
        "sender_name": _who(sender),
        "create_time": t, "msg_type": m.get("msg_type") or meta.get("type"),
        "text": _text(m.get("msg_type"), (m.get("body") or {}).get("content")),
        "link": f"https://applink.feishu.cn/client/chat/open?openChatId={cid}",
        "context": context,
    }


# ---------------- 卡片 ----------------
def _scope_desc(q, f):
    parts = [f"关键词「{q}」" if q else "不限关键词"]
    if f.get("from_ids"):
        parts.append("发送人 " + "、".join(_name(x) for x in f["from_ids"]))
    if f.get("chat_type"):
        parts.append("只看单聊" if f["chat_type"] == "p2p" else "只看群聊")
    if f.get("start") or f.get("end"):
        parts.append(f"时间 {_when(f.get('start')) or '…'} ～ {_when(f.get('end')) or '现在'}")
    return "，".join(parts)


def _when(v):
    """卡片上的时间给人看：翻会话存的是秒级时间戳，原样印出来就成了「1795434233」，换成北京时间；日期字符串照原样。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) or str(v).isdigit():
        return datetime.fromtimestamp(int(v), CN).strftime("%m-%d %H:%M")
    return str(v)


# 发过的卡他没点（卡片链接 STATE_TTL（90 天）内都能点；撤回了的不算，他点不到）：
# - 半天以内的不重发，并发读几份文档也只有一张；
# - 更早的旧卡，他正在跟 Odo 说话、这件事又要用授权，就重发一张新的
#   （不然只能让他去翻「某天几点那张授权卡」，他找不到）；
# - 他没在说话（在办里隔天重查这类）照旧不重发。
AUTH_CARD_GAP = STATE_TTL
AUTH_CARD_FRESH = 12 * 3600      # 半天以内发的还在眼前，不算旧卡
TALK_REPLY, TALK_NOW = 24 * 3600, 3600   # 回他私聊的那一轮，他一天内说过的都算（夜里问的早上才回）；别的轮次、群里只算一小时内说过话
_auth_card_lock = threading.Lock()
ONE_CLICK_NOTE = "这次一并授权好，以后查文档、聊天记录、改表、看邮件和审批都不用再点"


def _talking(open_id):
    """他这会儿在不在跟 Odo 说话；转交是 Odo 正要去跟他说事，也算。
    服务自己跑的（没带会话类型）一律不算：relay_tick 每分钟替等授权的人重跑一次，算进来就成了没人开口、隔半天自己发一张"""
    agent = os.environ.get("ODO_HUB_AGENT") or os.environ.get("ODO_AGENT") or ""
    if agent in ("", "handoff"):
        return bool(agent)
    now = store.now()
    return bool(store.db().execute(
        """SELECT 1 FROM messages m JOIN chats c ON c.chat_id=m.chat_id
           WHERE m.sender_id=? AND m.sender_type='user' AND m.create_time>=? AND (c.chat_mode='p2p' OR m.create_time>=?) LIMIT 1""",
        (open_id, (now - (TALK_REPLY if agent == "reply" else TALK_NOW)) * 1000, (now - TALK_NOW) * 1000)).fetchone())


def card_outdated(at):
    """专门要他授权的命令（auth-card 这类）用：上一张是不是旧卡、该重发一张。定时任务里不重发"""
    return store.now() - int(at or 0) >= AUTH_CARD_FRESH and not _no_auth_card_session()


def _full_ask():
    """每张授权卡片都一次要全（和 odo onboard 同一份），返回 (scope, CRM 的 extra)"""
    from .config import EXTRA, FULL_SCOPES
    return FULL_SCOPES, EXTRA


def send_auth_card(open_id, title, lines, identity, flow, scope=None, extra=None, ask=False):
    """给本人发授权卡片：lines 是正文段落，底下一个「授权」按钮。回调核对授权人就是 open_id。

    授权原则：
    - scope 是这件事真正要的权限，只用来判断他够不够、要不要发卡；够了就不发。
    - 真要发，就一次把 Odo 用得到的权限都申请上（FULL_SCOPES），以后别的功能不用再点第二次。
    - 发过的卡他没点：半天内的不重发，更早的只在他正跟 Odo 说话时重发一张新的（见 AUTH_CARD_FRESH）；
      ask=True 是专门去请他点的（odo auth-card），旧卡一律重发。并发也只发一张（多个 CLI 子进程同时跑，靠跨进程文件锁防连发）；
      没发的那几件照样记成 waiting_auth，他点完一次就全部接着跑。"""
    import fcntl
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    with _auth_card_lock, open(os.path.join(DATA_DIR, "auth_card.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not local_token(open_id) and relay_enabled(open_id):
            try:
                rtok = relay_token(open_id, fresh=True, extra=_full_ask()[1])
            except (OwnerAuthMissing, AuthImpossible):
                raise   # 主人的令牌没了 / 飞书认不出他：都不是他没授权，不给他发卡
            except FeishuError:
                if not direct_oauth_enabled(open_id):
                    raise
                rtok = None
            if rtok and scopes_ok(open_id, scope):
                _clear_auth_cards(open_id)
                return None  # 他已经在 CRM 授权过、这件事要的权限也够：不发卡片，relay_loop 一分钟内接着跑
        if not local_token(open_id) and unknown_person(open_id):   # 直连授权也一样：外部企业的人点不成 Odo 的授权
            raise AuthImpossible("send_auth_card", None, AUTH_IMPOSSIBLE_MSG)
        if _no_auth_card_session():
            raise AuthCardSkipped("send_auth_card", None,
                                  f"{open_id} 还没授权，定时任务不发授权卡：这一项跳过，别为这个去找他、也别撤回什么")
        key = f"auth_card:{open_id}:"
        last = store.get_meta(key) or {}
        full = set(_full_ask()[0].split())
        # 上一张卡片申请的权限已经包含这件事要的，就算「发过了」；这件事要的它没申请过（刚点完授权，
        # 半小时后要往表里加行，不能被「只发一张」拦住），才发一张新的。
        # 只比这件事要的，不比整份 FULL_SCOPES：FULL_SCOPES 加了新权限，只是读一张表的人，没点过的旧卡不该被当成不够、又发一张
        need = (set((scope or USER_SCOPES).split()) - {"offline_access"}) & full
        import sys
        pending = (last.get("at") and store.now() - int(last["at"]) < AUTH_CARD_GAP and last.get("scope")
                   and need <= set(last["scope"].split()) and not _card_recalled(last.get("message_id")))
        old = pending and card_outdated(last["at"])
        if pending and not (old and (ask or _talking(open_id))):
            how = (f"要请他点，先 odo auth-card --to {open_id} 重发一张，别让他翻旧卡" if old else
                   f"要提就引用那张卡说（--reply-to {last.get('message_id')}），别报日期让他自己翻")
            print(f"授权卡 {_when(int(last['at']))} 发过（{last.get('message_id')}），他还没点，这次没再发：别催，等他点；"
                  f"{how}；这件事记成等授权", file=sys.stderr)
            return last.get("message_id")
        note = [] if full <= set((scope or "").split()) else [ONE_CLICK_NOTE]   # odo onboard 那张本来就讲全了
        _refuse_on_mirror("send_auth_card")
        mid = _send_auth_card_now(open_id, title, list(lines) + note, identity, flow, scope, extra)
        if mid:
            store.set_meta(key, {"at": store.now(), "message_id": mid, "scope": " ".join(sorted(full))})
            if old:
                print(f"上一张授权卡是 {_when(int(last['at']))} 发的，他没点，已经重发一张新的（{mid}）："
                      "跟他说点刚发的这张就行，别提旧的那张", file=sys.stderr)
        return mid


def resend_card(open_id, what, reason, identity=None, flow="odo.auth_card"):
    """请他点授权（odo auth-card）：他还没点的那张是旧卡就重发一张新的，半天内刚发过的返回那张。
    等他授权的几件事不用重跑原命令，他点哪张都一次全部接着办。"""
    from .identity import FOOT
    identity = identity or FOOT
    last = store.get_meta(f"auth_card:{open_id}:") or {}
    if not last.get("at") and valid_token(open_id):
        return {"status": "authorized", "user": open_id, "note": "他授权过，也没有等他点的授权卡；真缺哪项权限，跑原来那条命令会自己发卡"}
    mid = send_auth_card(open_id, f"需要你授权我{what}", [
        f"**为什么要授权**：{reason}",
        "你点完我就接着办。在**电脑上**点下面的按钮，飞书页面里点同意就行",
    ], identity, flow, scope=_full_ask()[0], extra=_full_ask()[1], ask=True)
    if not mid:
        return {"status": "authorized", "user": open_id}
    if mid == last.get("message_id"):
        return {"status": "card_pending", "message_id": mid, "sent_at": last["at"],
                "note": f"这张半天内刚发的，没重发；要提就引用它说（--reply-to {mid}）"}
    return {"status": "card_sent", "message_id": mid, "note": "跟他说点刚发的这张就行，别提旧的那张"}


def _card_recalled(message_id):
    """那张授权卡撤回了没有（撤回的他点不到，不算发过）"""
    if not message_id:
        return False
    c = store.db()
    if c.execute("SELECT 1 FROM messages WHERE message_id=? AND deleted=1", (message_id,)).fetchone():
        return True
    return bool(c.execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='recall' AND error IS NULL",
                          (message_id,)).fetchone())


def _tidy_auth_lines(lines):
    """授权卡正文照写表确认卡的样子排：
    不再一行一个「**改哪里**：」「**为什么改**：」——要办的事写正文，为什么写灰字跟在下面；
    「授权后我先……」单独一段；「在电脑上点下面的按钮……」和一次授权全的说明合成一行灰字放按钮上面。"""
    what, why, promise, hint, other = [], [], [], [], []
    for item in lines:
        if not isinstance(item, str):
            other.append(item)
            continue
        if item == ONE_CLICK_NOTE:
            hint.append(item)
            continue
        for sub in (x.strip() for x in item.split("\n")):
            m = re.match(r"\*\*([^*]{1,8})\*\*[:：]\s*(.+)", sub)
            if m:
                if m.group(1).startswith("为什么"):
                    why.append(drop_tilde(m.group(2)))   # 理由是 Codex 写的，句中「～」像打错字
                else:
                    what.append(m.group(2))
            elif "点下面的按钮" in sub:
                i = sub.find("在**电脑上**")
                if i > 0:
                    promise.append(sub[:i].rstrip("，,。 "))
                    hint.append(sub[i:].replace("**", ""))
                else:
                    hint.append(sub.replace("**", ""))
            elif sub:
                other.append(sub)
    if not what:   # 只有「为什么要授权」：它就是正文
        what, why = why, []
    out = []
    head = what + [f"<font color='grey'>{x}</font>" for x in why]
    if head:
        out.append("\n".join(head))
    out += promise + other
    if hint:
        out.append("<font color='grey'>" + "。".join(h.rstrip("。") for h in hint) + "</font>")
    return out


# 给说英文的同事（people.lang == "en"，主人 12-04）：各功能的授权卡文案都是中文写死的，在这里统一换成英文卡，
# 新功能发的卡也自动跟着换。功能给的说明里本来就是英文的那几句（Codex 写的「为什么查」）原样留着。
_EN_WHAT = (("删除", "delete rows in a Feishu Base"), ("自动化", "set up automations in a Feishu Base"),
            ("加行", "add rows to a Feishu Base"), ("多维表格", "edit a Feishu Base"), ("表格", "edit a Feishu sheet"),
            ("邮箱", "connect your Feishu Mail"), ("审批", "read your approval notifications"),
            ("日程", "view and edit your calendar"), ("消息", "search your Feishu messages"),
            ("文档", "search Feishu docs"))
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _en_auth_card(title, lines):
    what = next((en for k, en in _EN_WHAT if k in (title or "")), "look into this with your Feishu account")
    why = []
    for item in lines:
        if not isinstance(item, str) or item == ONE_CLICK_NOTE:
            continue
        for sub in item.split("\n"):
            sub = re.sub(r"\*\*[^*]{1,8}\*\*[:：]\s*", "", re.sub(r"<[^>]+>", "", sub)).strip()
            if sub and not _CJK.search(sub) and re.search(r"[A-Za-z]{2,}", sub):
                why.append(sub)
    body = (["<font color='grey'>" + "\n".join(why) + "</font>"] if why else []) + [
        "Once you authorize, I work with your own access: I can't see anything you can't, and results go only to you.",
        "<font color='grey'>On your computer, tap the button below and click Agree on the Feishu page. "
        "This one-time authorization also covers docs, chats, sheets, mail and approvals later on.</font>"]
    return f"I need your authorization to {what}", body


def _lang(open_id):
    try:
        from . import people
        return people.lang(open_id)
    except Exception:
        return "zh"


def _send_auth_card_now(open_id, title, lines, identity, flow, scope, extra):
    _refuse_on_mirror("send_auth_card")
    ask_scope = _full_ask()[0]
    en = _lang(open_id) == "en"
    url = None
    fallback_url = None
    if direct_oauth_enabled(open_id):
        # 同事直接走 odo-hub 自己的回调页（ODO_OAUTH_REDIRECT_URI），不再受 CRM ODO_EXTRA_SCOPES 约束
        ruri = colleague_redirect_uri()
        state = secrets.token_urlsafe(24)
        store.db().execute("INSERT INTO auth_states(state, open_id, created_at, redirect_uri, scope) VALUES(?,?,?,?,?)",
                           (state, open_id, store.now(), ruri, ask_scope))
        store.db().commit()
        url = authorize_url(state, ask_scope, redirect_uri=ruri)
        fallback_url = short_authorize_url(state, ruri) or url
    elif relay_enabled(open_id):
        # 未启用 odo-hub 直连回调时，同事走 CRM 的授权页（回调在服务端上），授权完由 relay_loop 接着跑
        url = _relay_auth_url.get(open_id)
    if not url:
        state = secrets.token_urlsafe(24)
        store.db().execute("INSERT INTO auth_states(state, open_id, created_at, redirect_uri, scope) VALUES(?,?,?,?,?)",
                           (state, open_id, store.now(), REDIRECT_URI, ask_scope))
        store.db().commit()
        url = authorize_url(state, ask_scope, redirect_uri=REDIRECT_URI)
    if en:
        title, text = _en_auth_card(title, lines)
    else:
        text = _tidy_auth_lines(lines)
    body = text + [
        {"tag": "button", "element_id": "odo_auth", "type": "primary_filled", "width": "fill",
         "text": {"tag": "plain_text", "content": "Authorize" if en else "授权"},
         "behaviors": [{"type": "open_url", "default_url": url}]},
        # 有人点「授权」没反应（链接是好的，一次没打到回调）：
        # 有的飞书客户端认不出新版卡片按钮，留一个普通文字链接兜底
        (f"<font color='grey'>Button not working? [Open it in your browser]({fallback_url or url})</font>" if en else
         f"<font color='grey'>按钮点了没反应的话，[点这里在浏览器打开]({fallback_url or url})</font>"),
    ]
    d = send_card(open_id, title, body, identity, flow=flow, to_type="open_id")
    return d.get("message_id")


def _send_auth_card(row):
    f = json.loads(row["filters"] or "{}")
    return send_auth_card(row["open_id"], "需要你授权我查一下飞书消息", [
        f"**要查什么**：{_scope_desc(row['query'], f)}\n**为什么查**：{row['reason']}",
        "授权后我用你的身份搜，结果只发给你。在**电脑上**点下面的按钮，飞书页面里点同意就行",
    ], row["identity"], row["flow"])


def _fmt(ms):
    return datetime.fromtimestamp(ms / 1000, CN).strftime("%m-%d %H:%M") if ms else ""


def _clip(s, n=160):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def _evidence_panel(results):
    lines = [f"**{r['sender_name']}** · {_fmt(r['create_time'])} · [{r['chat_name']}]({r['link']})\n"
             f"<font color='grey'>{_clip(r['text'], 80)}</font>" for r in results]
    return {"tag": "collapsible_panel", "expanded": False,
            "header": {"title": {"tag": "markdown", "content": f"依据（{len(results)} 条消息）"},
                       "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
                       "icon_position": "right", "icon_expanded_angle": -180},
            "border": {"color": "grey", "corner_radius": "5px"}, "vertical_spacing": "8px",
            "padding": "8px 8px 8px 8px",
            "elements": [{"tag": "markdown", "content": x} for x in lines]}


def _send_result_card(row, results, conclusion=None, title=None):
    """结果卡片只发给本人：上面是结论，原始消息收在折叠的「依据」里。"""
    f = json.loads(row["filters"] or "{}")
    if not results:
        body = [conclusion or f"按{_scope_desc(row['query'], f)}搜的"]   # 没按钮的卡片标题就是第一句，别再重复「没有搜到」
        title = title or "没有搜到相关消息"
    else:
        body = [conclusion or f"按{_scope_desc(row['query'], f)}搜到 {len(results)} 条，原文在下面。",
                _evidence_panel(results)]
        title = title or (f"关于「{row['query']}」的结论" if conclusion and row["query"] else f"查到 {len(results)} 条相关消息")
    d = send_card(row["open_id"], title, body, row["identity"], flow=row["flow"], to_type="open_id")
    store.db().execute("INSERT OR REPLACE INTO query_results(message_id, query_id) VALUES(?,?)",
                       (d.get("message_id"), row["id"]))
    return d.get("message_id")


def send_query_result(qid, conclusion, title=None):
    """流程看完结果、写好结论后调用：把「结论 + 折叠的依据」发给被查的本人（只能发给本人）。

    结论的写法：标题就是结论本身，带上最要紧的数字（如「发货渠道：规则大部分定了，还有 4 点要问小禾」）。
    正文分「已经定了」「还没定 / 要问谁」两块，粗体小标题开头；已定的按使用时的判断顺序排，
    每条一句话、关键词加粗；没定的合成一句。不要写成「查到 N 条」，细节留给折叠的依据。
    """
    row = _row(qid)
    if not row or row["status"] != "done":
        raise ValueError(f"查询 {qid} 还没有完成")
    mid = _send_result_card(row, json.loads(row["result"] or "[]"), conclusion, title)
    _finish(qid, result_message_id=mid, finished_at=row["finished_at"])
    return mid


# ---------------- 查询 ----------------
def _row(qid):
    return store.db().execute("SELECT * FROM user_queries WHERE id=?", (qid,)).fetchone()


def _finish(qid, **fields):
    fields.setdefault("finished_at", store.now())
    cols = ", ".join(f"{k}=?" for k in fields)
    store.db().execute(f"UPDATE user_queries SET {cols} WHERE id=?", (*fields.values(), qid))
    store.db().commit()


def _run(qid):
    row = _row(qid)
    from . import knowledge
    if knowledge.is_knowledge(row["filters"]):   # 找资料（knowledge.py）和查消息共用这张表，权限不同
        return knowledge.run(qid)
    if json.loads(row["filters"] or "{}").get("scan"):  # 翻会话（userscan.py）只回给调用方；中途断了不能当成查消息重跑——
        _finish(qid, status="failed", error="翻会话中途中断（服务重启），没发任何东西")  # 发版重启时不能重跑成查消息、把原文卡片发出去
        return
    token = valid_token(row["open_id"])
    if token and (relay_enabled(row["open_id"]) or direct_oauth_enabled(row["open_id"])) and not scopes_ok(row["open_id"], USER_SCOPES):
        token = None  # 之前的授权缺查消息权限：重新授权（现在一次申请全部）
    if not token:
        mid = _send_auth_card(row)
        _finish(qid, status="waiting_auth", auth_message_id=mid, finished_at=None)
        return
    _finish(qid, status="running", finished_at=None)
    f = json.loads(row["filters"] or "{}")
    try:
        hits = _search(token, row["query"], f, int(f.get("limit") or 10))
        results = [_read(token, h, row["open_id"]) for h in hits]
    except FeishuError as e:
        if e.code in TOKEN_INVALID:
            drop_token(row["open_id"])
            mid = _send_auth_card(row)
            _finish(qid, status="waiting_auth", auth_message_id=mid, finished_at=None, error=str(e))
            return
        _finish(qid, status="failed", error=str(e))
        return
    mid = _send_result_card(row, results) if f.get("auto_send") else None   # 主人 11-25：默认不把原文列表整包发出去，流程看完写结论再发
    _finish(qid, status="done", result=json.dumps(results, ensure_ascii=False), result_count=len(results),
            result_message_id=mid, error=None)


def user_search(open_id, query, reason, flow, identity, requested_by=None, start=None, end=None,
                from_ids=None, chat_ids=None, chat_type=None, limit=10, auto_send=False):
    """以 open_id 这个人的身份搜他的飞书消息。返回 get_query 的结果。

    auto_send=False：查完不自动发卡片，由流程看完 results 写好结论后调 send_query_result(id, 结论)。
    """
    if not open_id.startswith("ou_"):
        raise ValueError("open_id 应以 ou_ 开头")
    if not reason:
        raise ValueError("要写清楚为什么查（reason），会写在授权卡片里")
    if not identity:
        raise ValueError("要写明这次 Odo 的身份（identity）")
    filters = {k: v for k, v in dict(start=start, end=end, from_ids=from_ids, chat_ids=chat_ids,
                                     chat_type=chat_type, limit=limit).items() if v}
    filters["auto_send"] = bool(auto_send)
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, requested_by, identity, status, created_at)
           VALUES(?,?,?,?,?,?,?, 'pending', ?)""",
        (open_id, query or "", json.dumps(filters, ensure_ascii=False), reason, flow, requested_by, identity,
         store.now()))
    store.db().commit()
    qid = cur.lastrowid
    with _run_lock:
        _run(qid)
    return get_query(qid)


def get_query(qid):
    row = _row(qid)
    if not row:
        return None
    out = {k: row[k] for k in ("id", "open_id", "query", "reason", "flow", "status", "created_at",
                               "finished_at", "result_count", "error")}
    out["filters"] = json.loads(row["filters"] or "{}")
    if row["status"] == "done":
        out["results"] = json.loads(row["result"] or "[]")
    return out


def wait_query(qid, timeout=1800, interval=3):
    end = time.time() + timeout
    while True:
        r = get_query(qid)
        if r is None or r["status"] in ("done", "failed", "denied", "not_applicable") or time.time() >= end:
            return r
        time.sleep(interval)


def recover():
    """serve 启动时把上次中断（停在 running）的查询重新跑一遍，并启动令牌保活与中转轮询。"""
    threading.Thread(target=keepalive_loop, daemon=True).start()
    if AUTH_RELAY:
        threading.Thread(target=relay_loop, daemon=True).start()
    ids = [r[0] for r in store.db().execute("SELECT id FROM user_queries WHERE status='running' ORDER BY id")]
    with _run_lock:
        for qid in ids:
            try:
                _run(qid)
            except Exception as e:
                _finish(qid, status="failed", error=str(e))


def resume(open_id):
    """授权完成后，把这个人等着授权的查消息接着跑完（找资料的由 knowledge.resume 跑，要的权限不同）。"""
    from .knowledge import is_knowledge
    ids = [r[0] for r in store.db().execute(
        "SELECT id, filters FROM user_queries WHERE open_id=? AND status='waiting_auth' ORDER BY id", (open_id,))
        if not is_knowledge(r[1])]
    with _run_lock:
        for qid in ids:
            try:
                _run(qid)
            except Exception as e:
                _finish(qid, status="failed", error=str(e))


# ---------------- 回调 ----------------
PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Odo 授权</title>
<style>body{{font:15px/1.7 -apple-system,"PingFang SC",sans-serif;display:grid;place-items:center;
min-height:90vh;margin:0;color:#1f2329;background:#f5f6f7}}div{{background:#fff;padding:28px 32px;
border-radius:12px;max-width:420px}}</style></head><body><div>{}</div></body></html>"""


def handle_callback(params):
    """处理 /oauth/callback，返回 (HTTP 状态码, HTML)。"""
    get = lambda k: (params.get(k) or [""])[0]  # noqa: E731
    state = get("state")
    db = store.db()
    st = db.execute("SELECT * FROM auth_states WHERE state=?", (state,)).fetchone()
    if not st and _hub_url():
        return _forward_callback(params)
    if not _state_alive(st):
        return 400, PAGE.format("这个授权链接已经失效了，需要的时候我再发一张授权卡片给你")
    if get("error"):
        db.execute("UPDATE auth_states SET used_at=?, result='denied' WHERE state=?", (store.now(), state))
        for table in ("user_queries", "user_writes"):
            db.execute(f"UPDATE {table} SET status='denied', finished_at=? WHERE open_id=? AND status='waiting_auth'",
                       (store.now(), st["open_id"]))
        db.commit()
        return 200, PAGE.format("好的，不授权了，我不会用你的身份做任何事")
    cols = st.keys()
    ruri = (st["redirect_uri"] if "redirect_uri" in cols and st["redirect_uri"] else None) or REDIRECT_URI
    try:
        d = _token_request({"grant_type": "authorization_code", "code": get("code"), "redirect_uri": ruri},
                           "用授权码换用户令牌")
        info = _ureq(d["access_token"], "GET", "/authen/v1/user_info", "查询授权人")
    except FeishuError as e:
        return 500, PAGE.format(f"授权没有完成：{e}")
    if info.get("open_id") != st["open_id"]:
        db.execute("UPDATE auth_states SET used_at=?, result=? WHERE state=?",
                   (store.now(), f"mismatch:{info.get('open_id')}", state))
        db.commit()
        return 403, PAGE.format(f"这张授权卡片是发给 {_name(st['open_id'])} 的，"
                                f"当前登录的是 {info.get('name') or '其他人'}，本次授权没有保存。")
    _save_token(st["open_id"], d)
    _relayed.pop(st["open_id"], None)
    db.execute("UPDATE auth_states SET used_at=?, result='ok' WHERE state=?", (store.now(), state))
    db.commit()
    threading.Thread(target=_resume_all, args=(st["open_id"],), daemon=True).start()
    return 200, PAGE.format("授权好了，我接着弄，弄好在飞书里告诉你。这个页面可以关掉了")


def _hub_url():
    """本机是镜像（Odo 服务在服务端，本机配了 ODO_HUB_URL）时返回服务端的地址；服务端自己返回 None"""
    from . import hubauth
    url = os.environ.get("ODO_HUB_URL")
    return url.rstrip("/") if url and not hubauth.enabled() else None


def _forward_callback(params):
    """主人的授权卡片是服务端发的，回调地址却是 127.0.0.1:8765（主人 11-24：点完显示「已失效」）——
    飞书把浏览器带回本机，本机库里没有这张卡片。原样转给服务端处理（服务端的 /oauth/callback 不用登录），
    用授权码换令牌时服务端的回调地址和授权链接里的一致。同事走 CRM 授权页，不经过这里。"""
    import urllib.error
    import urllib.request
    url = f"{_hub_url()}/oauth/callback?{urlencode({k: (v or [''])[0] for k, v in params.items()})}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # 连不上服务端
        return 502, PAGE.format(f"授权没有完成：我这边暂时连不上（{e}），等一会儿再点一次卡片上的授权")


def _resume_all(open_id):
    """授权完成后，把这个人等着授权的查消息、写多维表格、找资料、邮箱、备货进度表都接着跑。"""
    from .config import BITABLE_SCOPES, DOCS_READ_SCOPES
    if scopes_ok(open_id, USER_SCOPES):
        resume(open_id)
    if scopes_ok(open_id, BITABLE_SCOPES):
        from . import userbitable
        userbitable.resume(open_id)
    if scopes_ok(open_id, DOCS_READ_SCOPES):
        from . import knowledge
        knowledge.resume(open_id)
    try:  # 等授权的通用口子（larkrun.py）
        from . import larkrun
        larkrun.resume(open_id)
    except Exception:
        pass
    try:  # 等授权的建自动化（userworkflow.py）
        from . import userworkflow
        userworkflow.resume(open_id)
    except Exception:
        pass
    try:
        from . import usermail
        usermail.resume_waiting()
    except Exception:
        pass
    try:  # 等授权的订会议 / 换会议室（meetings.py）
        from . import meetings
        meetings.resume(open_id)
    except Exception:
        pass
    try:  # 等授权的改表格、往表末尾加行（sheetupdate.py）
        from . import sheetupdate
        sheetupdate.resume(open_id)
    except Exception:
        pass


def queries(limit=200):
    rows = store.db().execute("SELECT * FROM user_queries ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        u = store.user(r["open_id"]) or {}
        out.append({"id": r["id"], "open_id": r["open_id"], "name": u.get("name") or r["open_id"], "query": r["query"],
                    "filters": json.loads(r["filters"] or "{}"), "reason": r["reason"], "flow": r["flow"],
                    "requested_by": r["requested_by"], "status": r["status"], "created_at": r["created_at"],
                    "finished_at": r["finished_at"], "result_count": r["result_count"], "error": r["error"],
                    "sent": bool(r["result_message_id"])})
    return out
