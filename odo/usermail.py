"""本人的飞书邮箱。

一律用**本人**授权给 Odo 的飞书令牌（用户身份），他看不到的 Odo 也看不到；每次都要写为什么查（--reason），记进 mail_access。

    python3 -m odo usermail connect     --user ou_ --reason … --flow … --identity … [--name 名字]   接通（= mail-connect）
    python3 -m odo usermail folders     --user ou_ --reason …
    python3 -m odo usermail labels      --user ou_ --reason …   列她邮箱里的标签（全名，嵌套的用 / 连起来）和未读数
    python3 -m odo usermail list        --user ou_ --reason … [--folder INBOX] [--unread] [--limit 10] [--query 关键词] [--scan 40]
                                        [--label 标签全名或 id] [--all]   按标签取信，--all 取全
    python3 -m odo usermail read        --user ou_ --reason … <message_id> [--max-chars 8000]
    python3 -m odo usermail search      --user ou_ --reason … --query 人名、邮箱、单号 [--limit 15]   搜整个邮箱
    python3 -m odo usermail thread      --user ou_ --reason … <thread_id 或 message_id>   一段往来从旧到新，每封只给自己写的部分
    python3 -m odo usermail-attachment  --user ou_ --reason … <message_id> <attachment_id>   附件下到本机、抽文字（本机跑）
    python3 -m odo usermail triage      --user ou_ --reason … --mailbox 公共邮箱 [--also 她自己的公共邮箱 …] [--name 称呼 …]
                                        翻完公共邮箱全部未读，按线程挑出她发过信或点名她的
    python3 -m odo usermail send        --user ou_ --reason … --to a@x [--to …] [--cc …] [--bcc …] --subject … --body-file 正文.md [--html] [--attach 文件 …]
                                        在原邮件上回复：--reply-mail <message_id>（不用 --subject；--to 不写就回原信的对方）；
                                        转发原邮件：--forward-mail <message_id> --to …。两种都接在原往来下面、附原文
                                        结尾带她在飞书设的默认签名（新信、回信各看各的默认）；--signature 名字 指定带哪一份，
                                        对不上、重名、图取不到就不出卡，不换成别的
                                        第一次带某份签名发信返回 need_signature：先问他要不要，再 signature-test（mailsign.py）
    python3 -m odo usermail signature-test --user ou_ --reason …  发测试信到他自己邮箱，再发卡问签名行不行
    python3 -m odo usermail signature   --user ou_ --reason … [--off]  看他的签名测过没有；--off 记下他说不带

- 权限分两份按需申请（经 CRM 中转时是 ODO_EXTRA_SCOPES 的 mail / mail_send），不进默认授权：没开通时整页 20027，会连累所有人。
  读：MAIL_SCOPES（邮箱信息、邮件列表、主题、收发件人、正文和附件、文件夹）；发：MAIL_SEND_SCOPES。改邮件状态、收信规则、邮箱联系人没做。
- 没授权就发授权卡片（同一份权限 12 小时内不重发），返回 waiting_auth。接通（connect）的那次记下等着，他授权完
  relay_tick 接着核对，接通了转交 Codex 告诉他；读和发不等，他授权后 Codex 再调一次。
- **发信从不直接发**：send 只给本人发一张确认卡片（收件人、主题、正文、附件），只有本人点「确认发送」才用他的身份发出，
  点完把结果私聊告诉他。邮件对外、发出去收不回，所以每封都要他本人点一次（不能拿以前的确认当这次的）。
- 在原邮件上回复、转发：点「确认发送」那一刻才建草稿、马上发出（直接发送接口会丢掉引用链，在他飞书里另起一段）。
  没发成就删掉草稿；不确定发没发出去的留着草稿，不重发。
- 找人、找单号用 search（搜整个邮箱）；list --query 只翻最近 --scan 封，按主题、收发件人、摘要筛。
- 附原文前先查里面有没有别人的地址（内部同事、别的客户）：有就不出卡，问过本人再带 --others-ok，或 --no-quote 不附原文。
- 同一件事只能发一次的带 --once-key（长期有效，不是 --dedupe-key 的 7 天）：等点、发了、点了先不发都算用过。
- 读的命令都能加 --mailbox 看她所在的飞书**公共邮箱**（如 marketing@example.com）：先用应用身份查成员名单，
  她是成员（或者是她自己的地址、别名）才读，读一律用她本人的令牌。只发 GET，不改已读未读。
"""
import base64
import contextlib
import hashlib
import html as _html
import json
import os
import re
import time

from . import mailsign, store, userauth
from .config import BASE, DATA_DIR, L2_OFF_MSG, L2_ON, MAIL_DRAFT_SCOPES, MAIL_SCOPES, MAIL_SEND_SCOPES
from .feishu import FeishuError, client
from . import identity as _identity

EXTRA = ["mail"]                 # CRM ODO_EXTRA_SCOPES 里的键
SEND_EXTRA = ["mail_send"]
AUTH_CARD_GAP = 12 * 3600        # 同一个人同一份权限 12 小时内只发一次授权卡片
WAIT_MAX = 7 * 86400             # 接通的授权卡片发出 7 天还没点就不再等
DEFAULT_CHARS = 8000
MAX_ATTACH = 20 * 1024 * 1024    # 发信附件合计上限（存进确认记录里，太大的让本人自己发）
CONFIRM, CANCEL = "确认发送", "先不发"
SEND_FLOW = "odo.mail_send"


class MailConnectError(RuntimeError):
    pass


class NeedSignature(MailConnectError):
    """签名还没给他本人看过"""


def _db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS mail_access (id INTEGER PRIMARY KEY, open_id TEXT, action TEXT, detail TEXT,
                 reason TEXT, at INTEGER)""")
    return c


def _audit(open_id, action, detail, reason):
    c = _db()
    c.execute("INSERT INTO mail_access(open_id, action, detail, reason, at) VALUES(?,?,?,?,?)",
              (open_id, action, (detail or "")[:500], (reason or "")[:500], store.now()))
    c.commit()


def _need_reason(reason):
    if not reason or len(reason.strip()) < 2:
        raise MailConnectError("要写清楚为什么以他的身份看邮箱（--reason）")


def _token(open_id, extra=None):
    return userauth.token_for(open_id, extra=extra or EXTRA)


@contextlib.contextmanager
def _one_at_a_time(token):
    """同一个人的邮箱请求一次只发一个（跨进程排队）。
    代回常在一秒内对同一个人开十几个 usermail list，飞书按人限流（99991400），重试也挤不过去。
    锁建不了就照常发，不因为排队这件事办不成。"""
    f = None
    try:
        import fcntl
        d = os.path.join(DATA_DIR, "locks")
        os.makedirs(d, exist_ok=True)
        f = open(os.path.join(d, "mail-" + hashlib.sha1(str(token).encode()).hexdigest()[:16] + ".lock"), "w")
        fcntl.flock(f, fcntl.LOCK_EX)
    except (OSError, ImportError):
        pass
    try:
        yield
    finally:
        if f:
            f.close()            # 关文件就放锁


def _call(method, token, path, params=None, body=None):
    with _one_at_a_time(token):
        r = client().session.request(method, f"{BASE}{path}", params=params, json=body,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
                                     timeout=60)
    try:
        d = r.json()
    except ValueError:
        raise FeishuError(path, r.status_code, r.text[:200])
    if d.get("code") != 0:
        err = FeishuError(path, d.get("code"), d.get("msg"))
        if str(d.get("code")) == RATE_CODE:
            err.wait = _reset_secs(r)
        raise err
    return d.get("data") or {}


def _reset_secs(r):
    """限流时飞书在响应头里说的「几秒后恢复」；没给就 None"""
    try:
        return max(1, min(60, int(r.headers.get("x-ogw-ratelimit-reset"))))
    except (AttributeError, TypeError, ValueError):
        return None


def _get(token, path, params=None):
    return _call("GET", token, path, params=params)


def _auth_card(open_id, key, title, what, reason, identity, flow, scope, extra):
    """发授权卡片（同一份权限 12 小时内不重发），返回给 Codex 看的说明"""
    meta = f"mail_auth_card:{key}:{open_id}"
    last = (store.get_meta(meta) or {}).get("at") or 0
    if time.time() - last < AUTH_CARD_GAP:
        return "已经发过授权卡片，等他点「授权」（12 小时内不重发）"
    if os.environ.get("ODO_DRY_RUN"):
        return "要他授权（试跑不发卡片）"
    userauth.send_auth_card(open_id, title, [
        f"**要做什么**：{what}\n**为什么**：{reason}",
        "授权后我用你的身份办，你看不到的我也看不到。在**电脑上**点下面的按钮，飞书页面里点同意就行",
    ], identity or _identity.FOOT, flow or "odo.mail_auth", scope=scope, extra=extra)
    store.set_meta(meta, {"at": int(time.time())})
    return "发了授权卡片，等他点「授权」"


def _read_token(open_id, reason, identity=None, flow=None):
    """读邮箱用的令牌；没有就发授权卡片，返回 (None, 说明)"""
    token = _token(open_id)
    if token and userauth.scopes_ok(open_id, MAIL_SCOPES):
        return token, None
    return None, _auth_card(open_id, "read", "需要你授权我看一下你的飞书邮箱", "用你的身份看你的飞书邮箱（只读，不会替你发信）",
                            reason, identity, flow, MAIL_SCOPES, EXTRA)


# ---------------- 接通 ----------------
def verify(open_id, token):
    """核对令牌是他本人的、邮箱读得到；返回 {email, name}。对不上抛 MailConnectError。"""
    who = _get(token, "/authen/v1/user_info")
    if who.get("open_id") and who["open_id"] != open_id:
        raise MailConnectError(f"授权的人对不上：令牌是 {who.get('name') or who['open_id']} 的，不是要接通的这个人")
    try:
        prof = _get(token, "/mail/v1/user_mailboxes/me/profile")
    except FeishuError as e:
        if "1230002" in str(e):
            raise MailConnectError("他没有企业邮箱（飞书说这个账号没开通邮箱），接不了")
        raise
    email = prof.get("primary_email_address")
    if not email:
        raise MailConnectError("授权成功了，但飞书没给出他的邮箱地址：他可能还没开通飞书邮箱")
    return {"email": email, "name": who.get("name")}


def _connected(open_id, info):
    rec = {**info, "at": int(time.time())}
    store.set_meta(f"mail_connected:{open_id}", rec)
    store.db().execute("DELETE FROM meta WHERE key=?", (f"mail_wait:{open_id}",))
    store.db().commit()
    return rec


def connect(open_id, reason, flow, identity, name=None):
    token = _token(open_id)
    if token and userauth.scopes_ok(open_id, MAIL_SCOPES):
        try:
            rec = _connected(open_id, verify(open_id, token))
        except FeishuError as e:
            raise MailConnectError(f"用他的授权读邮箱失败：{e}")
        return {"status": "connected", "email": rec["email"], "message": f"接通了：{rec['email']}"}
    wait_key = f"mail_wait:{open_id}"
    wait = store.get_meta(wait_key) or {}
    if time.time() - (wait.get("card_at") or 0) < AUTH_CARD_GAP:
        return {"status": "waiting_auth", "message": "已经发过授权卡片，等他点「授权」（12 小时内不重发）；他点完我会接着核对，接通了转交 Codex 告诉他"}
    if os.environ.get("ODO_DRY_RUN"):
        return {"status": "waiting_auth", "message": "要他授权（试跑不发卡片）"}
    userauth.send_auth_card(open_id, "需要你授权我接通你的飞书邮箱", [
        f"**要做什么**：接通你的飞书邮箱（只读，不会替你发信）\n**为什么**：{reason}",
        "授权后我用你的身份看，你看不到的我也看不到。在**电脑上**点下面的按钮，飞书页面里点同意就行",
    ], identity, flow, scope=MAIL_SCOPES, extra=EXTRA)
    store.set_meta(wait_key, {"card_at": int(time.time()), "since": wait.get("since") or int(time.time()),
                              "reason": reason, "flow": flow, "name": name})
    return {"status": "waiting_auth", "message": "发了授权卡片，等他点「授权」；他点完我会接着核对，接通了转交 Codex 告诉他"}


def resume_waiting(now=None):
    """relay_tick 里调：等着接通的人里，已经授权的，核对接通并转交 Codex 告诉他。返回接通了谁。"""
    now = int(now or time.time())
    done = []
    rows = store.db().execute("SELECT key FROM meta WHERE key LIKE 'mail_wait:%'").fetchall()
    for r in rows:
        oid = r[0].split(":", 1)[1]
        wait = store.get_meta(r[0]) or {}
        if now - (wait.get("since") or now) > WAIT_MAX:
            store.db().execute("DELETE FROM meta WHERE key=?", (r[0],))
            store.db().commit()
            continue
        try:
            token = _token(oid)
            if not token or not userauth.scopes_ok(oid, MAIL_SCOPES):
                continue
            rec = _connected(oid, verify(oid, token))
        except (FeishuError, MailConnectError) as e:
            store.set_meta(r[0], {**wait, "last_error": str(e)[:300], "last_try": now})
            continue
        name = wait.get("name") or rec.get("name") or (store.user(oid) or {}).get("name") or oid
        from . import todos
        todos.handoff(name, "飞书邮箱接通了",
                      f"飞书邮箱已经接通（{rec['email']}），Odo 现在能用本人身份看这个邮箱、在本人点确认后替本人发信。"
                      f"当初为什么接：{wait.get('reason') or '本人要求接通'}", to=oid)
        done.append(oid)
    return done


# ---------------- 读 ----------------
def _b64url(s):
    if not s:
        return ""
    s = s.strip()
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", errors="replace")
    except (ValueError, TypeError):
        return s


def html_to_text(h):
    h = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", h or "")
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = _html.unescape(h)
    h = re.sub(r"[ \t ]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n\n", h).strip()


def _addr(a):
    if not a:
        return ""
    return f"{a.get('name')} <{a.get('mail_address')}>" if a.get("name") else (a.get("mail_address") or "")


def _when(ms):
    from datetime import datetime, timedelta, timezone
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


STATE = {1: "收到", 2: "发出", 3: "草稿"}


def _summary(m):
    return {"message_id": m.get("message_id"), "thread_id": m.get("thread_id"), "at": _when(m.get("internal_date")),
            "state": STATE.get(m.get("message_state"), m.get("message_state")), "subject": m.get("subject") or "",
            "from": _addr(m.get("head_from")), "to": [_addr(x) for x in m.get("to") or []],
            "cc": [_addr(x) for x in m.get("cc") or []], "preview": _b64url(m.get("body_preview")),
            "folder": m.get("folder_id"), "attachments": len(m.get("attachments") or []),
            **({"labels": m["label_ids"]} if m.get("label_ids") else {})}


def _message(token, mid, fmt, box="me"):
    return (_get_retry(token, f"/mail/v1/user_mailboxes/{box}/messages/{mid}", {"format": fmt}) or {}).get("message") or {}


# ---------------- 公共邮箱：她是成员才读 ----------------
BOX_CACHE = 3600


def _app_get(path, **params):
    return client().get(path, "mail_box_check", **params)


def own_addresses(open_id, token):
    """她自己的地址：主地址 + 别名（全小写）"""
    prof = _get(token, "/mail/v1/user_mailboxes/me/profile")
    primary = (prof.get("primary_email_address") or "").lower()
    out = {primary} if primary else set()
    if primary:
        try:
            for a in _app_get(f"/mail/v1/user_mailboxes/{primary}/aliases").get("items") or []:
                if a.get("email_alias"):
                    out.add(a["email_alias"].lower())
        except FeishuError:
            pass
    return out


def _public_mailbox_id(email):
    page = None
    while True:
        params = {"page_size": 100, **({"page_token": page} if page else {})}
        d = _app_get("/mail/v1/public_mailboxes", **params)
        for x in d.get("items") or []:
            if (x.get("email") or "").lower() == email:
                return x.get("public_mailbox_id")
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            return None


def _public_members(box_id):
    out, page = set(), None
    while True:
        params = {"page_size": 100, "user_id_type": "open_id", **({"page_token": page} if page else {})}
        d = _app_get(f"/mail/v1/public_mailboxes/{box_id}/members", **params)
        out |= {x.get("user_id") for x in d.get("items") or [] if x.get("type") == "USER"}
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            return out


def mailbox_for(open_id, token, mailbox):
    """--mailbox 换成飞书接口里的 user_mailbox_id：自己的地址、别名 → me；她是成员的公共邮箱 → 那个地址；别的拒。"""
    box = (mailbox or "me").strip().lower()
    if box == "me":
        return "me"
    if not EMAIL_RE.match(box):
        raise MailConnectError(f"--mailbox「{mailbox}」不是邮箱地址")
    if box in own_addresses(open_id, token):
        return "me"
    key = f"mail_box_ok:{open_id}:{box}"
    hit = store.get_meta(key) or {}
    if time.time() - (hit.get("at") or 0) < BOX_CACHE:
        return box
    box_id = _public_mailbox_id(box)
    if not box_id:
        raise MailConnectError(f"{box} 不是她的地址，也不是飞书公共邮箱，读不了")
    if open_id not in _public_members(box_id):
        raise MailConnectError(f"她不是公共邮箱 {box} 的成员，Odo 也不能替她看；要看先请管理员把她加进去")
    store.set_meta(key, {"at": int(time.time()), "box_id": box_id})
    return box


def folders(open_id, reason, mailbox=None):
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    _audit(open_id, "folders", f"mailbox={box}", reason)
    items = _get(token, f"/mail/v1/user_mailboxes/{box}/folders").get("items") or []
    return {"status": "ok", "mailbox": box, "folders": [{"id": f.get("id"), "name": f.get("name"), "unread": f.get("unread_message_count"),
                                         "system": f.get("folder_type") == 1} for f in items]}


# ---------------- 标签（如读指定标签里的来信） ----------------
SYSTEM_LABELS = {"IMPORTANT": "重要", "OTHER": "其他", "FLAGGED": "星标", "SCHEDULED": "定时发送"}
LABEL_CAP = 2000                 # --all 最多取多少封


def _labels(token, box):
    items = _get_retry(token, f"/mail/v1/user_mailboxes/{box}/labels").get("items") or []
    return [{"id": x.get("id"), "name": x.get("name") or "", "unread": x.get("messages_unread")} for x in items]


def labels(open_id, reason, mailbox=None):
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    _audit(open_id, "labels", f"mailbox={box}", reason)
    return {"status": "ok", "mailbox": box, "labels": _labels(token, box),
            "system_labels": [{"id": k, "name": v} for k, v in SYSTEM_LABELS.items()]}


def resolve_label(items, want, box="me"):
    """按 id 或全名精确认；只给了最后一级（如「简历」）时，恰好一个标签以它结尾才认，否则报候选，不拿关键词凑"""
    w = (want or "").strip().strip("/")
    if not w:
        raise MailConnectError("--label 不能是空的")
    if w.upper() in SYSTEM_LABELS:
        return {"id": w.upper(), "name": SYSTEM_LABELS[w.upper()]}
    for key in (lambda x: x["id"] == w, lambda x: x["name"] == w, lambda x: x["name"].casefold() == w.casefold()):
        hit = [x for x in items if key(x)]
        if len(hit) == 1:
            return {"id": hit[0]["id"], "name": hit[0]["name"]}
    leaf = [x for x in items if x["name"].casefold().endswith("/" + w.casefold())]
    if len(leaf) == 1:
        return {"id": leaf[0]["id"], "name": leaf[0]["name"]}
    where = "她的邮箱" if box == "me" else box
    if leaf:
        raise MailConnectError(f"「{w}」对得上好几个标签：{'、'.join(x['name'] for x in leaf)}，请用全名")
    near = [x["name"] for x in items if w.casefold() in x["name"].casefold()]
    tail = f"；名字里带「{w}」的有：{'、'.join(near[:10])}" if near else \
        (f"；现有标签：{'、'.join(x['name'] for x in items[:20])}" if items else "；她没有自建标签")
    raise MailConnectError(f"{where}里没有叫「{w}」的标签{tail}")


def _since_ms(s):
    """「2026-12-11 09:18」「2026-12-11」，北京时间"""
    from datetime import datetime, timedelta, timezone
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(s.strip(), f).replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
        except ValueError:
            pass
    raise MailConnectError(f"--since 写北京时间「YYYY-MM-DD HH:MM」或「YYYY-MM-DD」，「{s}」看不懂")


def _list_since(token, box, folder, unread, lab, query, since, since_ms):
    """从 since 起的信取全：从新往旧一页页翻，整页都早于 since 就停。
    不然问「上次汇总之后的新信」只能 --all 把整个公邮拉一遍，十几分钟拉不完。"""
    out, failed, seen, page, more = [], [], 0, None, False
    q = (query or "").lower().strip()
    while True:
        params = {"page_size": 20, **({"folder_id": folder} if folder else {}), **({"label_id": lab["id"]} if lab else {}),
                  **({"only_unread": "true"} if unread else {}), **({"page_token": page} if page else {})}
        d = _get_retry(token, f"/mail/v1/user_mailboxes/{box}/messages", params)
        ids = d.get("items") or []
        metas = _metas(token, box, ids, failed)
        seen += len(ids)
        fresh = [m for m in metas if int(m.get("internal_date") or 0) >= since_ms]
        for m in fresh:
            s = _summary(m)
            if not q or q in " ".join([s["subject"], s["from"], *s["to"], *s["cc"], s["preview"]]).lower():
                out.append(s)
        page = d.get("page_token")
        if (metas and not fresh) or not d.get("has_more") or not page:
            break
        if seen >= LABEL_CAP:
            more = True
            break
    res = {"status": "partial" if failed or more else "ok", "mailbox": box, "folder": folder, "since": since,
           "total": len(out), "messages": out}
    if lab:
        res["label"] = lab
    notes = []
    if more:
        notes.append(f"翻了最近 {seen} 封还没到 {since}，更早的没取")
    if failed:
        res["failed"] = len(failed)
        notes.append(f"{len(failed)} 封摘要没取到（飞书限流），不在列表里")
    if notes:
        res["note"] = "；".join(notes)
    return res


def list_messages(open_id, reason, folder=None, unread=False, limit=10, query=None, scan=40, mailbox=None,
                  label=None, all_=False, since=None):
    since_ms = _since_ms(since) if since else None
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    lab = resolve_label(_labels(token, box), label, box) if label else None
    if not lab:
        folder = folder or "INBOX"
    _audit(open_id, "list", f"mailbox={box} folder={folder or ''} label={lab['name'] if lab else ''} "
                            f"unread={unread} all={all_} query={query or ''}" + (f" since={since}" if since else ""), reason)
    if since_ms is not None:
        return _list_since(token, box, folder, unread, lab, query, since, since_ms)
    if all_:
        want = budget = LABEL_CAP
    else:
        want = max(1, min(int(limit), 50))
        budget = max(want, min(int(scan), 100)) if query else want
    ids = _ids(token, box, folder, unread, cap=budget + (1 if all_ else 0), label=lab and lab["id"])
    capped = all_ and len(ids) > LABEL_CAP
    ids = ids[:budget]
    failed = []
    if all_:
        metas = _metas(token, box, ids, failed)
    else:
        metas = (m for i in range(0, len(ids), BATCH) for m in _metas(token, box, ids[i:i + BATCH], failed))   # 够数就停
    q = (query or "").lower().strip()
    out, seen = [], 0
    for m in metas:
        seen += 1
        s = _summary(m)
        if q and q not in " ".join([s["subject"], s["from"], *s["to"], *s["cc"], s["preview"]]).lower():
            continue
        out.append(s)
        if len(out) >= want:
            break
    if failed and not seen:
        raise MailConnectError(f"飞书没给信（多半限流），{len(ids)} 封一封都没取到，过一分钟再查；别当成没有来信")
    res = {"status": "partial" if failed else "ok", "mailbox": box, "folder": folder, "messages": out}
    if lab:
        res["label"] = lab
    if all_:
        res["total"] = len(ids)
        if capped:
            res["note"] = f"这个范围超过 {LABEL_CAP} 封，只取了最近 {LABEL_CAP} 封，更早的没取"
        if failed:
            res["failed"] = len(failed)
            res["note"] = (res.get("note", "") + f"；{len(failed)} 封摘要没取到（飞书限流），不在列表里").lstrip("；")
    elif q:
        res["note"] = f"这里只翻最近的信（搜整个邮箱用 usermail search）：翻了最近 {len(ids)} 封，按主题、收发件人、摘要筛出 {len(out)} 封；更早的要加大 --scan"
    if failed and not all_:
        res["failed"] = len(failed)
        res["note"] = (res.get("note", "") + f"；{len(failed)} 封没取到（多半限流），不在里面，过一分钟再查").lstrip("；")
    return res


def read(open_id, reason, message_id, max_chars=DEFAULT_CHARS, mailbox=None):
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    _audit(open_id, "read", f"{box}/{message_id}" if box != "me" else message_id, reason)
    m = _message(token, message_id, "full", box)
    body = _b64url(m.get("body_plain_text")) or html_to_text(_b64url(m.get("body_html")))
    out = _summary(m)
    out.pop("preview", None)
    out.update({"status": "ok", "bcc": [_addr(x) for x in m.get("bcc") or []], "reply_to": m.get("reply_to"),
                "in_reply_to": m.get("in_reply_to"), "truncated": len(body) > max_chars, "body": body[:max_chars],
                "attachments": [{"id": a.get("id"), "filename": a.get("filename"), "inline": bool(a.get("is_inline")),
                                 "oversize": a.get("attachment_type") == 2} for a in m.get("attachments") or []]})
    if m.get("is_risk"):
        out["risk"] = "飞书标了这封有风险，别点里面的链接"
    return out


# ---------------- 搜整个邮箱、看一段往来 ----------------
SEARCH_CAP = 60


def search_ids(token, query, limit=15):
    out, page = [], None
    while len(out) < limit:
        d = _call("POST", token, "/mail/v1/user_mailboxes/me/search",
                  params={"page_size": 15, **({"page_token": page} if page else {})}, body={"query": query})
        out += [(x.get("meta_data") or {}).get("message_biz_id") or x.get("id") for x in d.get("items") or []]
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            break
    return list(dict.fromkeys(x for x in out if x))[:limit]


def search(open_id, reason, query, limit=15):
    _need_reason(reason)
    if not (query or "").strip():
        raise MailConnectError("--query 不能是空的")
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    _audit(open_id, "search", query, reason)
    failed = []
    ms = _metas(token, "me", search_ids(token, query.strip(), max(1, min(int(limit), SEARCH_CAP))), failed)
    ms.sort(key=lambda m: int(m.get("internal_date") or 0), reverse=True)
    return {"status": "partial" if failed else "ok", "query": query, "messages": [_summary(m) for m in ms],
            **({"failed": len(failed)} if failed else {})}


def thread_messages(token, thread_id):
    """一段往来的全部信（含全文），从旧到新，不含草稿"""
    d = _get_retry(token, f"/mail/v1/user_mailboxes/me/threads/{thread_id}", {"format": "full"})
    ms = [m for m in (d.get("thread") or d).get("messages") or [] if m.get("message_state") != 3]
    return sorted(ms, key=lambda m: int(m.get("internal_date") or 0))


_QUOTE = re.compile(r"^(-{8,}|_{8,}|On .{4,200} wrote:\s*$|在 .{4,80}写道[:：]?\s*$|From:\s*.+|发件人[:：].+|-+\s*Original Message)", re.I)
_ANGLE_URL = re.compile(r"\s?<(https?://|mailto:)[^>]*>")


def clean(text):
    """去掉引用的历史邮件和正文里重复的 <链接>，只留这一封自己写的"""
    out = []
    for line in (text or "").replace("\r", "").split("\n"):
        t = line.strip()
        if t.startswith(">") or _QUOTE.match(t):  # 「> On … wrote:」「> -----」之后都是引用
            break
        out.append(_ANGLE_URL.sub("", line).rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out).strip())


def plain_of(m):
    return _b64url(m.get("body_plain_text")) or html_to_text(_b64url(m.get("body_html")))


def own_text(m):
    """这一封自己写的部分，不含引用的历史"""
    return clean(plain_of(m))


def thread_row(m, chars=1500):
    s = _summary(m)
    return {**{k: s[k] for k in ("message_id", "at", "state", "subject", "from", "to", "cc")}, "text": own_text(m)[:chars],
            "attachments": [a.get("filename") for a in m.get("attachments") or [] if not a.get("is_inline")]}


def thread(open_id, reason, tid):
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    _audit(open_id, "thread", tid, reason)
    try:
        ms = thread_messages(token, tid)
    except FeishuError:
        ms = []
    if not ms:                    # 给的是某一封信的 id
        tid = _message(token, tid, "metadata").get("thread_id")
        if not tid:
            raise MailConnectError("没找到这段往来（填 usermail search 给的 thread_id 或 message_id）")
        ms = thread_messages(token, tid)
    return {"status": "ok", "thread_id": tid, "latest_message_id": ms[-1].get("message_id") if ms else None,
            "messages": [thread_row(m) for m in ms]}


# ---------------- 公共邮箱未读里挑出跟她有关的 ----------------
TRIAGE_WORKERS = 3
SENT_CAP = 600                   # 每个发件箱最多翻多少封
_RE_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|wg|sv|回复|答复|转发)\s*(\[\d+\])?\s*[:：]\s*)+", re.I)


def norm_subject(s):
    return re.sub(r"\s+", " ", _RE_PREFIX.sub("", s or "")).strip().lower()


def _addrs(m, *keys):
    out = set()
    for k in keys:
        v = m.get(k)
        for a in (v if isinstance(v, list) else [v] if v else []):
            if a.get("mail_address"):
                out.add(a["mail_address"].lower())
    return out


RATE_CODE = "99991400"           # 飞书限流


BATCH = 20                       # batch_get 一次最多取几封
RETRY_WAIT = 90                  # 一次请求为限流最多一共等几秒，再久定时任务会超时


def _retry(call, tries=6):
    """限流就等到飞书说的恢复时间再试；没说就退避"""
    waited = 0
    for i in range(tries):
        try:
            return call()
        except FeishuError as e:
            wait = getattr(e, "wait", None) or min(8, 0.5 * 2 ** i)
            if RATE_CODE not in str(e) or i == tries - 1 or waited + wait > RETRY_WAIT:
                raise
            waited += wait
            time.sleep(wait)


def _get_retry(token, path, params=None, tries=6):
    return _retry(lambda: _get(token, path, params), tries)


def _ids(token, box, folder, unread=False, cap=2000, label=None):
    ids, page = [], None
    while len(ids) < cap:
        params = {"page_size": min(20, cap - len(ids))}
        if folder:
            params["folder_id"] = folder
        if label:
            params["label_id"] = label
        if unread:
            params["only_unread"] = "true"
        if page:
            params["page_token"] = page
        d = _get_retry(token, f"/mail/v1/user_mailboxes/{box}/messages", params)
        ids += d.get("items") or []
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            break
    return ids[:cap]


def _batch(token, box, ids):
    return _call("POST", token, f"/mail/v1/user_mailboxes/{box}/messages/batch_get",
                 body={"message_ids": ids, "format": "metadata"}).get("messages") or []


def _metas(token, box, ids, failed=None):
    """取一批信的摘要，按 ids 的顺序；限流就等一会儿重试，实在取不到的记进 failed（不能悄悄少算）。
    逐封取（messages/<id>）整个应用每分钟只有 100 次、所有同事共用，一口气查二三十个人就会全被限流；
    批量取一次 20 封、每秒 10 次。batch_get 不按给的顺序回，取不到的也不报错、只是少一封。"""
    got, lost = {}, []
    for i in range(0, len(ids), BATCH):
        part = ids[i:i + BATCH]
        try:
            ms = _retry(lambda: _batch(token, box, part))
        except FeishuError as e:
            if RATE_CODE in str(e):
                lost += [str(e)[-80:]] * (len(ids) - i)
                break                # 等满了还限流，后面几批也不硬等
            ms = []
            for mid in part:         # 不是限流：可能是其中一封有问题，退回逐封取，别连累整批
                try:
                    ms.append(_message(token, mid, "metadata", box))
                except FeishuError as e1:
                    if RATE_CODE in str(e1):
                        break        # 逐封取也被限流了，剩下的不硬等
        got.update({m["message_id"]: m for m in ms if m.get("message_id")})
        lost += [f"{mid} 没取到" for mid in part if mid not in got]
    if failed is not None:
        failed += lost
    return [got[mid] for mid in ids if mid in got]


def _sent_index(token, box, mine, since_ms):
    """她发出去的信：线程 id、(对方, 主题)、对方地址。按时间倒序翻，翻到 since 之前就停。"""
    threads, pairs, people, n, page = set(), set(), set(), 0, None
    while n < SENT_CAP:
        params = {"page_size": 20, "folder_id": "SENT", **({"page_token": page} if page else {})}
        d = _get_retry(token, f"/mail/v1/user_mailboxes/{box}/messages", params)
        ms = _metas(token, box, d.get("items") or [])
        n += len(ms)
        old = False
        for m in ms:
            if int(m.get("internal_date") or 0) < since_ms:
                old = True
                continue
            if m.get("thread_id"):
                threads.add(m["thread_id"])
            subj = norm_subject(m.get("subject"))
            for a in _addrs(m, "to", "cc", "bcc") - mine:
                people.add(a)
                if subj:
                    pairs.add((a, subj))
        page = d.get("page_token")
        if old or not d.get("has_more") or not page:
            break
    return threads, pairs, people, n


def _named(name, text):
    if re.fullmatch(r"[a-z0-9 ._-]+", name):
        return re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", text) is not None
    return name in text


def _default_names(open_id):
    u = store.user(open_id) or {}
    name = f"{u.get('name') or ''} {u.get('en_name') or ''}".strip()
    out = set()
    for part in re.split(r"[（）()\s/·]+", name):
        if len(part) >= 2:
            out.add(part)
    return out


def triage(open_id, reason, mailbox, also=None, names=None, folder="INBOX", sent_days=180, max_unread=2000):
    """翻完 mailbox 的全部未读，按线程挑出她发过信（同线程，或同一个对方同一个主题）或点名她的。
    只交依据和摘要，要不要回、解决没有由 Codex 读正文判断。只发 GET，不改已读未读。"""
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    mine = own_addresses(open_id, token)
    sent_boxes = ["me"]
    for x in also or []:
        b = mailbox_for(open_id, token, x)
        if b != "me":
            mine.add(b)
            sent_boxes.append(b)
    names = {n.strip().lower() for n in (names or _default_names(open_id)) if n and n.strip()}
    _audit(open_id, "triage", f"mailbox={box} folder={folder} also={','.join(sent_boxes[1:])}", reason)

    ids = _ids(token, box, folder or "INBOX", unread=True, cap=max(1, min(int(max_unread), 5000)))
    failed = []
    unread = _metas(token, box, ids, failed)
    since_ms = (int(time.time()) - int(sent_days) * 86400) * 1000
    s_threads, s_pairs, s_people, s_n = set(), set(), set(), 0
    for b in sent_boxes:
        t, pr, pe, n = _sent_index(token, b, mine, since_ms)
        s_threads |= t; s_pairs |= pr; s_people |= pe; s_n += n

    groups = {}
    for m in unread:
        key = m.get("thread_id") or "s:" + norm_subject(m.get("subject"))
        groups.setdefault(key, []).append(m)
    hits, weak = [], []
    for key, ms in groups.items():
        ms.sort(key=lambda m: int(m.get("internal_date") or 0))
        last = ms[-1]
        basis = []
        for m in ms:
            to = _addrs(m, "to", "cc")
            if to & mine:
                basis.append("收件人或抄送里有她：" + "、".join(sorted(to & mine)))
                break
        text = " ".join(f"{m.get('subject') or ''} {_b64url(m.get('body_preview'))}" for m in ms).lower()
        said = sorted(n for n in names if _named(n, text))
        if said:
            basis.append("提到了：" + "、".join(said))
        senders = set().union(*(_addrs(m, "head_from") for m in ms)) - mine - {box}
        subj = norm_subject(last.get("subject"))
        if any(m.get("thread_id") in s_threads for m in ms if m.get("thread_id")):
            basis.append("这个线程她发过信")
        elif any((a, subj) in s_pairs for a in senders):
            basis.append("同一个对方、同一个主题她发过信")
        s = _summary(last)
        row = {"subject": s["subject"], "from": s["from"], "latest": s["at"], "unread": len(ms),
               "message_id": s["message_id"], "thread_id": last.get("thread_id"), "preview": s["preview"][:200]}
        if basis:
            hits.append({**row, "basis": basis})
        elif senders & s_people:
            weak.append({**row, "basis": ["她跟这个发件人通过信，但不是这件事"]})
    hits.sort(key=lambda r: r["latest"], reverse=True)
    weak.sort(key=lambda r: r["latest"], reverse=True)
    res = {"status": "ok" if not failed else "partial", "mailbox": box, "folder": folder, "unread_messages": len(unread),
            "unread_threads": len(groups), "her_addresses": sorted(mine), "names": sorted(names),
            "sent_scanned": s_n, "sent_days": sent_days, "matched": len(hits), "threads": hits,
            "weak": weak[:30], "weak_total": len(weak),
            "note": "threads 是有依据的；要不要回、是否已解决要逐封 usermail read --mailbox 看正文再判断。"
                    "从公共邮箱本身发出的信看不出是谁发的，不算她的往来。weak 只是联系过发件人，默认不列给她。"}
    if failed:
        res["failed"] = len(failed)
        res["warning"] = (f"共 {len(ids)} 封未读，有 {len(failed)} 封飞书一直没给摘要（多半限流），这次没算进去；"
                          f"过几分钟再跑一次 triage，别当成翻完了")
    return res


def attachment_url(open_id, reason, message_id, attachment_id, mailbox=None):
    _need_reason(reason)
    token, why = _read_token(open_id, reason)
    if not token:
        return {"status": "waiting_auth", "message": why}
    box = mailbox_for(open_id, token, mailbox)
    _audit(open_id, "attachment", f"{box}/{message_id}/{attachment_id}", reason)
    m = _message(token, message_id, "full", box)
    names = {a.get("id"): a.get("filename") for a in m.get("attachments") or []}
    if attachment_id not in names:
        raise MailConnectError("这封邮件里没有这个附件（附件 id 照 usermail read 给的填）")
    d = _get(token, f"/mail/v1/user_mailboxes/{box}/messages/{message_id}/attachments/download_url",
                {"attachment_ids": attachment_id})
    urls = {u.get("attachment_id"): u.get("download_url") for u in d.get("download_urls") or []}
    if not urls.get(attachment_id):
        raise MailConnectError(f"飞书没给出附件下载链接（failed_ids={d.get('failed_ids')}）")
    return {"status": "ok", "filename": names[attachment_id], "url": urls[attachment_id]}


# 附件在本机下（attachtext.extract_text 用 macOS 自带工具抽文字，Codex 要能直接打开图片）
def attachment_local(open_id, reason, message_id, attachment_id, max_chars=20000, mailbox=None):
    import urllib.request
    from . import attachtext as mail, hubclient
    argv = ["usermail", "attachment-url", "--user", open_id, "--reason", reason, message_id, attachment_id]
    if mailbox:
        argv += ["--mailbox", mailbox]
    if hubclient.should_forward(argv):
        info = _hub_json(argv)
    else:
        info = attachment_url(open_id, reason, message_id, attachment_id, mailbox)
    if info.get("status") != "ok":
        return info
    folder = os.path.join(mail.ATTACH_DIR, "feishu", re.sub(r"[^A-Za-z0-9_-]", "_", message_id)[-40:])
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(info["filename"] or attachment_id) or attachment_id)
    if not os.path.exists(path):
        with urllib.request.urlopen(info["url"], timeout=180) as r, open(path + ".part", "wb") as f:
            f.write(r.read())
        os.replace(path + ".part", path)
    text = mail.extract_text(path)
    out = {"status": "ok", "name": info["filename"], "path": path, "size": os.path.getsize(path)}
    if text is None:
        out["note"] = "图片 / 视频没有文字可抽，直接打开 path 看"
    else:
        out["truncated"] = len(text) > max_chars
        out["text"] = text[:max_chars]
    return out


def _hub_json(argv):
    import urllib.request
    from . import hubclient, owner
    payload = hubclient.build_payload(argv)
    if owner.current():
        payload["owner"] = owner.current()
    req = urllib.request.Request(os.environ["ODO_HUB_URL"].rstrip("/") + "/hub/cli",
                                 data=json.dumps(payload, ensure_ascii=False).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['ODO_HUB_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.loads(r.read())
    if res.get("code"):
        raise MailConnectError((res.get("stderr") or res.get("stdout") or "Odo 服务上执行失败").strip()[:500])
    return json.loads(res.get("stdout") or "{}")


# ---------------- 发：本人点确认才发 ----------------
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def _recipients(xs, label):
    out = []
    for x in xs or []:
        for part in re.split(r"[,;，；]\s*", x.strip()):
            if not part:
                continue
            m = re.match(r"^(.*?)\s*<([^>]+)>$", part)
            name, addr = (m.group(1).strip().strip('"'), m.group(2).strip()) if m else ("", part)
            if not EMAIL_RE.match(addr):
                raise MailConnectError(f"{label}「{part}」不是邮箱地址")
            out.append({"mail_address": addr, **({"name": name} if name else {})})
    return out


def _attachments(paths, names=None):
    out, total = [], 0
    for i, p in enumerate(paths or []):
        with open(os.path.expanduser(p), "rb") as f:
            raw = f.read()
        total += len(raw)
        if total > MAX_ATTACH:
            raise MailConnectError(f"附件合计超过 {MAX_ATTACH // 1024 // 1024} MB，请本人自己在飞书邮箱里发")
        name = (names[i] if names and i < len(names) and names[i] else None) or os.path.basename(p)
        out.append({"filename": name, "body": base64.urlsafe_b64encode(raw).decode().rstrip("="), "size": len(raw)})
    return out


# ---------------- 只能发一次的事（长期防重） ----------------
def _once_db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS mail_once (open_id TEXT, key TEXT, status TEXT, card TEXT, sent_message_id TEXT, at INTEGER,
                 PRIMARY KEY(open_id, key))""")
    return c


ONCE_TEXT = {"waiting_confirm": "确认卡还等本人点", "sending": "正在发", "sent": "已经发过", "uncertain": "发过一次、没查清发没发出去",
             "cancelled": "本人点过「先不发」", "superseded": "用不上了，已经作废", "reserved": "另一轮正在出这张卡"}


def once_rows(open_id, keys):
    return {k: dict(r) for k in keys for r in _once_db().execute("SELECT * FROM mail_once WHERE open_id=? AND key=?", (open_id, k)).fetchall()}


def _once_reserve(open_id, keys, again=False):
    """占住这几件事，一个事务里做：两轮撞上只有一边占得到。返回 None，或已经用过的那条"""
    _once_db().commit()
    with store.tx() as t:
        for k in keys:
            r = t.execute("SELECT * FROM mail_once WHERE open_id=? AND key=?", (open_id, k)).fetchone()
            if r and not (again and r["status"] == "cancelled"):
                return dict(r)
        for k in keys:
            t.execute("INSERT OR REPLACE INTO mail_once(open_id, key, status, at) VALUES(?,?,?,?)", (open_id, k, "reserved", store.now()))
    return None


def _once_set(open_id, keys, status, card=None, sent=None):
    """status 为 None 是放开（没出成卡、没发出去）"""
    if not keys:
        return
    c = _once_db()
    for k in keys:
        if status is None:
            c.execute("DELETE FROM mail_once WHERE open_id=? AND key=?", (open_id, k))
        else:
            c.execute("UPDATE mail_once SET status=?, card=COALESCE(?, card), sent_message_id=COALESCE(?, sent_message_id), at=? WHERE open_id=? AND key=?",
                      (status, card, sent, store.now(), open_id, k))
    c.commit()


def supersede(open_id, key, why):
    """还等本人点的那张卡用不上了（比如货已经到了，单号信不用再发）：作废，点了也不发。返回作废成没成"""
    r = once_rows(open_id, [key]).get(key)
    if not r or r["status"] != "waiting_confirm" or not r["card"]:
        return False
    c = store.db()
    n = c.execute("UPDATE choice_cards SET status='superseded' WHERE message_id=? AND status='open'", (r["card"],)).rowcount
    c.commit()
    if not n:
        return False              # 他刚点了，照他点的办
    rec = store.get_meta(f"mail_send:{r['card']}") or {}
    store.set_meta(f"mail_send:{r['card']}", {**rec, "status": "superseded", "payload": None, "done_at": int(time.time())})
    _once_set(open_id, rec.get("once") or [key], "superseded")
    from .choices import card_result
    card_result(r["card"], SEND_FLOW, ("不用发了", "grey"), [why], gap=False, title=_title(rec))
    from . import cardthread
    cardthread.settle(r["card"], SEND_FLOW)
    return True


# ---------------- 在原邮件上回复 / 转发 ----------------
_CLOSING = re.compile(r"^(best( regards)?|kind regards|warm regards|regards|best wishes|cheers|sincerely)\s*([,.!]|$)", re.I)


def signed_line(name):
    return f"**签名**：{name or '你邮箱里的默认签名'}"


def _download(url):
    import urllib.request
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def _mime(name, data=b""):
    import mimetypes
    if data[:4] == b"\x89PNG":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return mimetypes.guess_type(name or "")[0] or "application/octet-stream"


def _orig_files(token, m, want):
    """原信里的附件（内嵌图、普通附件）取回来；want 返回真的才取"""
    out = []
    for a in m.get("attachments") or []:
        if not want(a):
            continue
        if a.get("attachment_type") == 2:
            raise MailConnectError(f"原信的「{a.get('filename')}」是超大附件，转发带不过去，请本人在飞书邮箱里转")
        d = _get(token, f"/mail/v1/user_mailboxes/me/messages/{m['message_id']}/attachments/download_url", {"attachment_ids": a["id"]})
        url = next((u.get("download_url") for u in d.get("download_urls") or [] if u.get("attachment_id") == a["id"]), None)
        if not url:
            raise MailConnectError(f"原信的附件「{a.get('filename')}」飞书没给下载链接，没拼成，过会儿再试")
        data = _download(url)
        out.append({"filename": a.get("filename") or a["id"], "data": data, "mime": _mime(a.get("filename"), data),
                    "cid": (a.get("cid") or "").strip("<>")})
    return out


def _signature(token, email, use="reply", name=None):
    """她邮箱里的签名：(HTML, 内嵌图, 签名名字)。没点名用她在飞书设的默认（use：reply 回信 / send_mail 新信），没设就是 ("", [], "")，取不到图的去掉那张图。
    点了名的只认那一份：对不上、重名、是空的、图取不到都报错，不换成别的签名"""
    from . import mailthread
    d = _get(token, "/mail/v1/user_mailboxes/me/settings/signatures")
    mine = [x for x in d.get("signatures") or [] if x.get("signature_type") == "USER"]
    if name:
        hit = [x for x in mine if (x.get("name") or "").strip() == name.strip()]
        if len(hit) != 1:
            have = "、".join(f"「{x.get('name')}」" for x in mine) or "一份都没有"
            raise MailConnectError(f"他邮箱里{'有几份' if hit else '没有'}叫「{name}」的签名，没出确认卡。现有的：{have}。先问他用哪份，别换一份就发")
        sig = hit[0]
        if not sig.get("content"):
            raise MailConnectError(f"签名「{name}」是空的，没出确认卡")
    else:
        sid = next((u.get(f"{use}_signature_id") for u in d.get("usages") or [] if (u.get("email_address") or "").lower() == email), None)
        sig = next((x for x in mine if sid and x.get("id") == sid), None)
    if not sig or not sig.get("content"):
        return "", [], ""
    imgs = []
    for i in sig.get("images") or []:
        try:
            data = _download(i["download_url"])
        except (OSError, KeyError, ValueError):
            continue
        fn = i.get("image_name") or "image"
        imgs.append({"filename": fn, "data": data, "mime": _mime(fn, data), "cid": (i.get("cid") or "").strip("<>")})
    imgs = mailsign.fit(imgs, render=True)      # 飞书不收 SVG（code 1236021，整封被拒）：转成 PNG，转不了的跟取不到一样算
    have = {x["cid"] for x in imgs}
    if name and mailthread.cids(sig["content"]) - have:
        raise MailConnectError(f"签名「{name}」里有图片没取到或飞书不收那个格式，没出确认卡。过几分钟再试一次，还不行就登记开发需求")
    return mailsign.pin(mailthread.drop_images(sig["content"], have), imgs), imgs, (sig.get("name") or "").strip() or "默认签名"


def _own_signature(open_id, token, email, use, name=None):
    """这封要带的签名。他说过不带的就不带；还没看过测试信的不出卡，先问他。这次点了名的照点的带"""
    if not name and mailsign.declined(open_id):
        return "", [], ""
    sig, imgs, sig_name = _signature(token, email, use, name)
    why = mailsign.ask(open_id, sig_name) if sig else None
    if why:
        raise NeedSignature(why)
    return sig, imgs, sig_name


def signature_test(open_id, reason, name=None, use="send_mail", reply_to=None, identity=None, again=False):
    """发一封测试信到他自己邮箱，再发卡问他签名行不行"""
    _need_reason(reason)
    token, why = _read_token(open_id, reason, identity, SEND_FLOW)
    if not token:
        return {"status": "waiting_auth", "message": why}
    if not (_token(open_id, SEND_EXTRA) and userauth.scopes_ok(open_id, MAIL_SEND_SCOPES)):
        return {"status": "waiting_auth", "message": _auth_card(
            open_id, "send", "需要你授权我替你发邮件", "用你的飞书邮箱替你发邮件（每一封都会先给你看，你点确认才发）",
            reason, identity, SEND_FLOW, MAIL_SEND_SCOPES, SEND_EXTRA) + "；他授权后再调一次"}
    email = _primary(token)
    sig, imgs, sig_name = _signature(token, email, use, name)
    if not sig:
        return {"status": "none", "message": "他在飞书里没设默认签名，不用测，直接出确认卡"}

    def post(payload):
        _automation_off(_call("POST", _token(open_id, SEND_EXTRA), "/mail/v1/user_mailboxes/me/messages/send", body=payload))
        _audit(open_id, "signature_test", f"{sig_name} → {email}", reason)
    return mailsign.send_test(open_id, email, sig_name, _with_signature("<p>这是发给你自己的测试信，看看下面的签名对不对。</p>", sig), imgs, post,
                              reply_to=reply_to, identity=identity, again=again)


def signature_state(open_id, off=False):
    if off:
        mailsign.decline(open_id)
    s = mailsign.state(open_id)
    return {"status": "ok", "带不带": "不带" if s.get("none") else "带", "看过说可以的": s.get("ok") or [], "测试信": s.get("testing")}


def _sign_off(text, sig):
    """签名里自带 Best regards 这类结束语的，草稿的落款去掉，不留两份；没有的留着，不然信就没结束语了"""
    from . import mailthread
    return mailthread.strip_sign_off(text) if any(_CLOSING.match(x.strip()) for x in html_to_text(sig).splitlines()) else text


def _primary(token):
    return (_get(token, "/mail/v1/user_mailboxes/me/profile").get("primary_email_address") or "").lower()


def _with_signature(page, sig):
    return f"<div>{page}</div>" + (f'<div class="lark-mail-signature">{sig}</div>' if sig else "")


def _sender_name(open_id, token, email):
    """对方看到的发件人名字：照她自己最近发出的信（邮箱里设的常是英文名，通讯录里是中文名）"""
    key = f"mail_sender_name:{open_id}"
    hit = store.get_meta(key) or {}
    if time.time() - (hit.get("at") or 0) < 86400:
        return hit.get("name") or ""
    ms = _metas(token, "me", _ids(token, "me", "SENT", False, cap=5))
    name = next((m["head_from"]["name"] for m in ms if email in _addrs(m, "head_from") and m["head_from"].get("name")), "")
    store.set_meta(key, {"name": name, "at": int(time.time())})
    return name


def compose_on(open_id, reason, message_id, mode, to, cc, bcc, body, html, files, with_quote=True, others_ok=(), signature=None):
    """在原信上拼一封回复或转发。返回 {raw, message_id, subject, to, quoted, orig_files, signed} 或 {"waiting": 说明}"""
    from . import mailthread
    token, why = _read_token(open_id, reason)
    if not token:
        return {"waiting": why}
    m = _message(token, message_id, "full")
    if not m.get("message_id") or m.get("message_state") == 3:
        raise MailConnectError("没找到这封原信，或者它是草稿（填 usermail search / thread 给的 message_id）")
    if not m.get("smtp_message_id"):
        raise MailConnectError("原信没有邮件编号，接不上原往来")
    own = own_addresses(open_id, token)
    email = _primary(token)
    if mode == "reply":
        sender = _addrs(m, "head_from")
        if not to:
            rt = m.get("reply_to")
            rt = _recipients([rt], "回信地址") if isinstance(rt, str) and rt.strip() else None
            to = [a for a in m.get("to") or []] if sender & own else rt or [m["head_from"]]
        seen = _addrs(m, "head_from", "to", "cc") | mailthread.addresses(str(m.get("reply_to") or ""))
        new = sorted({a["mail_address"].lower() for a in [*to, *cc, *bcc]} - seen - own)
        if new:
            raise MailConnectError(f"{'、'.join(new)} 不在这封原信的收发件人里，不能在这段往来里回给他；换成对的原信，或用转发")
    if not to:
        raise MailConnectError("转发要写收件人（--to）")
    to = [{"mail_address": a["mail_address"], **({"name": a["name"]} if a.get("name") else {})} for a in to]
    h, plain = _b64url(m.get("body_html")), plain_of(m)
    who = {a["mail_address"].lower() for a in [*to, *cc, *bcc]}
    if with_quote:
        extra = mailthread.others(m, h, plain, own | who | {x.strip().lower() for x in others_ok or []})
        if extra:
            raise MailConnectError(f"原文里还有别人的邮箱：{'、'.join(extra)}。先问本人附原文合不合适；她说可以再带 --others-ok <地址>，"
                                   "不合适就带 --no-quote（照样接在原往来下面，只是不附原文）")
    sig, imgs, sig_name = _own_signature(open_id, token, email, "reply", signature)
    text = html_to_text(body) if html else body.strip()
    if sig and not html:
        text = _sign_off(text, sig)
    page = body if html else mailthread.to_html(text)
    need = mailthread.cids(h) if with_quote else set()
    old = mailsign.fit(_orig_files(token, m, lambda a: a.get("is_inline") and (a.get("cid") or "").strip("<>") in need))
    carry = _orig_files(token, m, lambda a: not a.get("is_inline")) if mode == "forward" and with_quote else []
    q_html, q_plain = mailthread.quote(m, _when(m.get("internal_date")) + " (GMT+8)", mailsign.pin(mailthread.drop_images(h, {x["cid"] for x in [*old, *imgs]}), imgs), plain, mode) \
        if with_quote else ("", "")
    inline = list({x["cid"]: x for x in [*old, *imgs] if x["cid"]}.values())   # 她以前信里的签名图和现在的是同一个 cid，只带一份
    name = _sender_name(open_id, token, email)
    subj = mailthread.subject(m.get("subject"), mode)
    try:
        raw, mid = mailthread.eml({"mail_address": email, **({"name": name} if name else {})}, to, cc, bcc, subj,
                                  _with_signature(page, sig) + q_html,
                                  text + ("\n\n" + html_to_text(sig) if sig else "") + ("\n\n" + q_plain if q_plain else ""),
                                  inline, [*carry, *files], m)
    except (mailthread.ThreadError, ValueError) as e:
        raise MailConnectError(f"这封没拼成：{e}") from None
    return {"raw": mailthread.encode(raw), "smtp_id": mid, "subject": subj, "to": to, "text": text, "signed": bool(sig), "sign_name": sig_name,
            "orig": {"at": _when(m.get("internal_date")), "from": _addr(m.get("head_from")), "subject": m.get("subject") or "", "thread_id": m.get("thread_id")},
            "quoted": bool(with_quote), "carried": [{"filename": x["filename"], "size": len(x["data"])} for x in carry]}


def send(open_id, reason, to, subject, body, cc=None, bcc=None, html=False, attach=None, attach_names=None,
         identity=None, flow=None, reply_to=None, dedupe_key=None, mail=None, mode="reply", with_quote=True, others_ok=None,
         once=None, again=False, signature=None, thread=None, total=None):
    """给本人发确认卡片，本人点「确认发送」才发。mail 给了原信 message_id 就在原信上回复 / 转发（mode）。
    thread：确认卡放进这条消息的话题里，total 是这件事一共几封（cardthread.py）。
    返回 {status: waiting_confirm|waiting_auth|duplicate, …}"""
    from . import cardthread, mailthread
    from .choices import send_choice_card
    _need_reason(reason)
    if thread:
        cardthread.check(open_id, thread, total)
    to_l, cc_l, bcc_l = _recipients(to, "收件人"), _recipients(cc, "抄送"), _recipients(bcc, "密送")
    if not to_l and not mail:
        raise MailConnectError("至少要有一个收件人（--to）")
    if mail and (subject or "").strip():
        raise MailConnectError("在原信上回复、转发用原信的主题，不写 --subject")
    if not mail and not (subject or "").strip():
        raise MailConnectError("要有主题（--subject）")
    if not (body or "").strip():
        raise MailConnectError("正文是空的（--body-file）")
    if dedupe_key:
        dk = f"mail_dedupe:{open_id}:{dedupe_key.strip()}"
        prev = store.get_meta(dk) or {}
        if prev.get("at") and int(time.time()) - int(prev["at"]) < 7 * 86400 and prev.get("status") in ("waiting_confirm", "sending", "sent", "uncertain"):
            return {"status": "duplicate", "card_message_id": prev.get("card_message_id"),
                    "message": f"7 天内已经为 {dedupe_key} 发过确认卡或已发信（{prev.get('status')}），不再重复发"}
    once = list(dict.fromkeys(k.strip() for k in once or [] if k and k.strip()))
    token = _token(open_id, SEND_EXTRA)
    if not (token and userauth.scopes_ok(open_id, MAIL_SEND_SCOPES)):
        return {"status": "waiting_auth", "message": _auth_card(
            open_id, "send", "需要你授权我替你发邮件", "用你的飞书邮箱替你发邮件（每一封都会先给你看，你点确认才发）",
            reason, identity, flow, MAIL_SEND_SCOPES, SEND_EXTRA) + "；他授权后再调一次 usermail send"}
    if mail and not userauth.scopes_ok(open_id, MAIL_DRAFT_SCOPES):
        if not L2_ON:
            raise MailConnectError(L2_OFF_MSG)
        return {"status": "waiting_auth", "message": _auth_card(
            open_id, "draft", "需要你授权我在原邮件上回复", "在你原来的邮件往来里回复或转发（每一封都会先给你看，你点确认才发）",
            reason, identity, flow, MAIL_DRAFT_SCOPES, SEND_EXTRA) + "；他授权后再调一次"}
    signature = (signature or "").strip() or None
    sig, imgs, sig_name, unsigned = "", [], "", False
    if not mail:
        # 新信也带签名。只授权了发信、没授权看邮箱的读不到签名：点了名就先要授权，没点名照常发，卡上写明没带
        if signature:
            rt, why = _read_token(open_id, reason, identity, flow)
            if not rt:
                return {"status": "waiting_auth", "message": why}
        else:
            rt = _token(open_id) if userauth.scopes_ok(open_id, MAIL_SCOPES) else None
        if rt:
            sig, imgs, sig_name = _own_signature(open_id, rt, _primary(rt), "send_mail", signature)
        unsigned = not rt
    files = _attachments(attach, attach_names)
    lst = lambda xs: "、".join(_addr(x) for x in xs)
    built = None
    if mail:
        raw_files = [{"filename": f["filename"], "mime": _mime(f["filename"]),
                      "data": base64.urlsafe_b64decode(f["body"] + "=" * (-len(f["body"]) % 4))} for f in files]
        built = compose_on(open_id, reason, mail, mode, to_l, cc_l, bcc_l, body, html, raw_files, with_quote, others_ok, signature)
        if built.get("waiting"):
            return {"status": "waiting_auth", "message": built["waiting"]}
        to_l, subject = built["to"], built["subject"]
    subject = subject.strip()
    me = (store.get_meta(f"mail_connected:{open_id}") or {}).get("email") or "你的飞书邮箱"
    text = built["text"] if built else html_to_text(body) if html else _sign_off(body.strip(), sig)
    preview = text if len(text) <= 1500 else text[:1500] + "\n…（后面还有，共 %d 字）" % len(text)
    shown = (built["carried"] if built else []) + files
    lines = [f"**发件人**：{me}\n**收件人**：{lst(to_l)}" + (f"\n**抄送**：{lst(cc_l)}" if cc_l else "")
             + (f"\n**密送**：{lst(bcc_l)}" if bcc_l else "") + f"\n**主题**：{subject}"
             + (f"\n**附件**：" + "、".join(f"{a['filename']}（{max(1, a['size'] // 1024)} KB）" for a in shown) if shown else ""),
             f"**正文**\n{preview}"]
    if built:
        o = built["orig"]
        lines.append(("**接在哪封下面**：" if mode == "reply" else "**转发哪封**：") + f"{o['at']} {o['from']}「{o['subject']}」"
                     + ("，附上这封和更早的往来" if built["quoted"] else "，不附原文") + (f"\n{signed_line(built['sign_name'])}" if built["signed"] else ""))
    elif sig:
        lines.append(signed_line(sig_name))
    elif unsigned:
        lines.append("**签名**：没带，你还没授权我看你的邮箱，读不到签名")
    lines.append(f"**为什么发**：{reason}\n确认后我用你的邮箱发出去，发出后收不回")
    if os.environ.get("ODO_DRY_RUN"):
        return {"status": "waiting_confirm", "message": "试跑：不发确认卡片", "preview": lines, **({"raw": built["raw"]} if built else {})}
    if once:
        used = _once_reserve(open_id, once, again)
        if used:
            return {"status": "duplicate", "card_message_id": used.get("card"), "message": f"{used['key']}：{ONCE_TEXT.get(used['status'], used['status'])}，不再出卡"
                    + ("；她明确说要发，再带 --again" if used["status"] == "cancelled" else "")}
    try:
        card = send_choice_card(open_id, ("替你转发这封邮件？" if mode == "forward" else "替你回这封邮件？") if built else "替你发这封邮件？", lines,
                                [{"label": CONFIRM, "type": "primary"}, CANCEL], identity=identity or _identity.FOOT, flow=SEND_FLOW, to_type="open_id",
                                allowed=[open_id], reply_to=thread or reply_to, tag=("待确认", "blue"), in_thread=bool(thread))
    except BaseException:
        _once_set(open_id, once, None)
        raise
    mid = card["message_id"]
    if built:
        payload = {"raw": built["raw"]}
    else:
        payload = {"subject": subject, "to": to_l, "cc": cc_l, "bcc": bcc_l, "dedupe_key": mid,
                   **({"body_html": _with_signature(body if html else mailthread.to_html(text), sig)} if sig else
                      {("body_html" if html else "body_plain_text"): body}),
                   "attachments": [{"filename": a["filename"], "body": a["body"]} for a in files]
                   + [{"filename": i["filename"], "body": base64.urlsafe_b64encode(i["data"]).decode().rstrip("="), "is_inline": True, "cid": i["cid"]}
                      for i in imgs if i["cid"]]}
    store.set_meta(f"mail_send:{mid}", {"open_id": open_id, "reason": reason, "status": "waiting_confirm", "subject": subject, "to": to_l,
                                        "payload": payload, "at": int(time.time()), "dedupe_key": dedupe_key, "once": once,
                                        **({"thread_id": built["orig"]["thread_id"]} if built else {})})
    if dedupe_key:
        store.set_meta(f"mail_dedupe:{open_id}:{dedupe_key.strip()}",
                       {"status": "waiting_confirm", "card_message_id": mid, "at": int(time.time())})
    _once_set(open_id, once, "waiting_confirm", card=mid)
    if thread:
        cardthread.opened(thread, total)
    _audit(open_id, "send_card", f"{subject} → {lst(to_l)}", reason)
    return {"status": "waiting_confirm", "card_message_id": mid,
            "message": "确认卡片发给他了，他点「确认发送」才会发出；发没发 Odo 会私聊告诉他，别再问一遍"}


def sent_history(open_id, days=14):
    """看最近几天这位运营通过 Odo 发起的飞书发信记录（确认中 / 已发 / 失败）"""
    since = int(time.time()) - int(days) * 86400
    rows = _db().execute("""SELECT action, detail, reason, at FROM mail_access
                            WHERE open_id=? AND action IN ('send_card', 'sent') AND at>=?
                            ORDER BY id DESC LIMIT 50""", (open_id, since)).fetchall()
    return {"status": "ok", "count": len(rows),
            "items": [{"action": r["action"], "detail": r["detail"], "reason": r["reason"], "at": r["at"]} for r in rows]}


def _title(rec):
    subject = rec.get("subject") or (rec.get("payload") or {}).get("subject")
    return f"邮件「{subject}」" if subject else "替你发的邮件"


def _close(message_id, rec, status, gap=True, error=None, sent=None, thread_id=None):
    """记下这封的结果（防重、卡片一起改）：cancelled / sent / failed / uncertain"""
    from .choices import card_result
    from .send import send_note
    oid, now = rec["open_id"], int(time.time())
    plain = _why_failed(error)
    subject = rec.get("subject") or (rec.get("payload") or {}).get("subject")
    to = "、".join(x["mail_address"] for x in rec.get("to") or (rec.get("payload") or {}).get("to") or [])
    store.set_meta(f"mail_send:{message_id}", {**rec, "status": status, "payload": rec.get("payload") if status == "failed" else None, "done_at": now,
                                               **({"error": str(error)[:300]} if error else {}), **({"sent_message_id": sent} if sent else {}),
                                               **({"sent_thread_id": thread_id} if thread_id else {})})
    if rec.get("dedupe_key"):
        store.set_meta(f"mail_dedupe:{oid}:{rec['dedupe_key'].strip()}", {"status": status, "card_message_id": message_id, "at": now})
    _once_set(oid, rec.get("once"), None if status == "failed" else status, sent=sent)
    if status == "sent":
        _audit(oid, "sent", f"{subject} ({sent})", rec.get("reason"))
    elif status == "uncertain":
        _audit(oid, "send_uncertain", f"{subject} → {to}: {error}", rec.get("reason"))
    tag, lines, note = {
        "cancelled": (("没发", "grey"), ["这封先不发"], None),
        "sent": (("已发送", "green"), [f"已经用你的邮箱发给 **{to}** 了"], f"这封邮件已经用你的邮箱发给 {to} 了"),
        "failed": (("没发出去", "red"), [f"<font color='red'>{plain}</font>", "内容还在我这儿，要重发跟我说一声～"],
                   f"这封邮件没发出去（{subject}），{plain}。内容还在我这儿，要重发跟我说一声～"),
        "uncertain": (("不确定发没发出去", "orange"), [f"<font color='orange'>{error}</font>", "我不会自动重发，去你的已发送里看一眼，没有的话跟我说一声再发～"],
                      f"这封邮件（{subject}）不确定发没发出去。我不会自动重发，去你的已发送里看一眼，没有的话跟我说一声再发～")}[status]
    if not card_result(message_id, SEND_FLOW, tag, lines, gap=gap, title=_title(rec)) and note:
        send_note(oid, note, flow=SEND_FLOW, to_type="open_id", reply_to=message_id)
    from . import cardthread
    cardthread.settle(message_id, SEND_FLOW)


def card_moved(open_id, rec, new):
    """确认卡挪进话题了（cardthread.move）：防重的两本账改指新卡"""
    if rec.get("dedupe_key"):
        store.set_meta(f"mail_dedupe:{open_id}:{rec['dedupe_key'].strip()}",
                       {"status": "waiting_confirm", "card_message_id": new, "at": int(time.time())})
    _once_set(open_id, rec.get("once"), "waiting_confirm", card=new)


def _why_failed(e):
    """卡上给他看的原因：飞书的英文报错他看不懂，原文只留在记录里"""
    if not isinstance(e, FeishuError):
        return str(e or "")
    return "信里有飞书不收的图片格式" if str(e.code) == "1236021" else f"飞书没收这封信（错误码 {e.code}）"


def _posted(token, rec):
    """没收到飞书回执的这封，已发送里有没有：点确认之后、同主题、同收件人。返回那封的摘要或 None"""
    since = ((rec.get("sending_at") or rec.get("at") or 0) - 60) * 1000
    subject = rec.get("subject") or (rec.get("payload") or {}).get("subject")
    want = {x["mail_address"].lower() for x in rec.get("to") or (rec.get("payload") or {}).get("to") or []}
    for m in _metas(token, "me", _ids(token, "me", "SENT", False, cap=20)):
        if int(m.get("internal_date") or 0) >= since and norm_subject(m.get("subject")) == norm_subject(subject) and want <= _addrs(m, "to"):
            return m
    return None


def _look(message_id, rec, why, gap=False):
    """不重发，只去已发送里查清"""
    try:
        token = _token(rec["open_id"])
        m = _posted(token, rec) if token else None
    except Exception:
        m = None
    if m:
        _close(message_id, rec, "sent", gap=gap, sent=m.get("message_id"), thread_id=m.get("thread_id"))
    else:
        _close(message_id, rec, "uncertain", gap=gap, error=why)


def recover(boot):
    """serve 启动时：点了确认、发到一半被重启打断的，去已发送里查清再改卡，不重发"""
    for (k,) in store.db().execute("SELECT key FROM meta WHERE key LIKE 'mail_send:%'").fetchall():
        rec = store.get_meta(k)
        if rec and rec.get("status") == "sending" and rec.get("sending_at") and rec["sending_at"] < boot:
            _look(k.split(":", 1)[1], rec, "发到一半我这边重启了，已发送里没查到这封")


def _send_draft(token, key, rec, raw):
    """建草稿、马上发出，返回飞书的回执。草稿 id 先记下再发；飞书明确没发的删掉草稿，没收到回执的留着"""
    import requests
    path = "/mail/v1/user_mailboxes/me/drafts"
    try:
        d = _call("POST", token, path, body={"raw": raw})
    except (FeishuError, requests.RequestException) as e:
        if isinstance(e, FeishuError) and not _no_receipt(e):
            raise
        raise MailConnectError("建草稿的时候没收到飞书的回执，这封没发，你的草稿箱里可能留了一份") from None
    d = d.get("draft") or d
    did = d.get("id") or d.get("draft_id")
    if not did:
        raise MailConnectError("草稿没建成，这封没发")
    rec["draft_id"] = did
    store.set_meta(key, {**rec, "status": "sending"})
    try:
        d = _call("POST", token, f"{path}/{did}/send", body={})
        _automation_off(d)
        return d
    except (FeishuError, MailConnectError) as e:
        if not _no_receipt(e):
            try:
                _call("DELETE", token, f"{path}/{did}")
            except (FeishuError, requests.RequestException):
                pass
        raise


def _automation_off(d):
    off = d.get("automation_send_disable")
    if off:                   # 他邮箱设置里关了「自动化发信」：飞书回成功，其实没发
        raise MailConnectError(f"你的邮箱设置不让自动发信：{(off or {}).get('reason') or '自动化发信关着'}")


def _no_receipt(e):
    """网关超时、出错的页面（不是飞书的 JSON）：信可能已经发出去了，跟没收到回执一样"""
    return isinstance(e, FeishuError) and str(e.code) in ("500", "502", "503", "504")


def on_choice(message_id):
    """确认卡片被点了（choices._after_chosen 调）。只认本人点的。"""
    import requests
    from . import mailthread
    key = f"mail_send:{message_id}"
    rec = store.get_meta(key)
    if not rec or rec.get("status") != "waiting_confirm":
        return
    from .choices import card_result, get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != rec["open_id"]:
        return
    if c["label"] != CONFIRM:
        _close(message_id, rec, "cancelled")
        return
    rec = {**rec, "sending_at": int(time.time())}
    store.set_meta(key, {**rec, "status": "sending"})
    _once_set(rec["open_id"], rec.get("once"), "sending")
    card_result(message_id, SEND_FLOW, ("发送中", "orange"), ["<font color='grey'>正在用你的邮箱发…</font>"], title="替你发的邮件")
    try:
        token = _token(rec["open_id"], SEND_EXTRA)
        if not token:
            raise MailConnectError("取不到你的授权了，可能已经失效")
        body = dict(rec["payload"])
        if body.get("raw"):
            d = _send_draft(token, key, rec, mailthread.redate(body["raw"]))
        else:
            d = _call("POST", token, "/mail/v1/user_mailboxes/me/messages/send", body=body)
            _automation_off(d)
    except (FeishuError, MailConnectError) as e:
        if _no_receipt(e):
            _look(message_id, rec, "发的时候没收到飞书的回执，已发送里也没查到")
            return
        _close(message_id, rec, "failed", error=e)
        return
    except requests.RequestException:
        _look(message_id, rec, "发的时候没收到飞书的回执，已发送里也没查到")
        return
    _close(message_id, rec, "sent", gap=False, sent=d.get("message_id"), thread_id=d.get("thread_id"))


# ---------------- 命令行 ----------------
def main(a):
    from .cardthread import CardThreadError
    from .send import ThreadSend
    act = getattr(a, "mail_cmd", None) or "connect"
    try:
        if act == "connect":
            r = connect(a.user, a.reason, a.flow, a.identity, a.name)
        elif act == "folders":
            r = folders(a.user, a.reason, getattr(a, "mailbox", None))
        elif act == "labels":
            r = labels(a.user, a.reason, getattr(a, "mailbox", None))
        elif act == "list":
            r = list_messages(a.user, a.reason, a.folder, a.unread, a.limit, a.query, a.scan, getattr(a, "mailbox", None),
                              label=getattr(a, "label", None), all_=getattr(a, "all", False), since=getattr(a, "since", None))
        elif act == "read":
            r = read(a.user, a.reason, a.message_id, a.max_chars, getattr(a, "mailbox", None))
        elif act == "search":
            r = search(a.user, a.reason, a.query, a.limit)
        elif act == "thread":
            r = thread(a.user, a.reason, a.thread_id)
        elif act == "attachment-url":
            r = attachment_url(a.user, a.reason, a.message_id, a.attachment_id, getattr(a, "mailbox", None))
        elif act == "attachment":
            r = attachment_local(a.user, a.reason, a.message_id, a.attachment_id, a.max_chars, getattr(a, "mailbox", None))
        elif act == "triage":
            r = triage(a.user, a.reason, a.mailbox, also=a.also, names=a.name, folder=a.folder,
                       sent_days=a.sent_days, max_unread=a.max_unread)
        elif act == "send":
            from . import cardthread
            held = None if a.thread or a.separate else cardthread.hold(a.user)
            if held:
                return 0, json.dumps(held, ensure_ascii=False, indent=1)
            body = open(os.path.expanduser(a.body_file), encoding="utf-8").read()
            r = send(a.user, a.reason, a.to, a.subject, body, a.cc, a.bcc, a.html, a.attach, a.attach_name,
                     a.identity, a.flow, a.reply_to, getattr(a, "dedupe_key", None),
                     mail=a.reply_mail or a.forward_mail, mode="forward" if a.forward_mail else "reply", with_quote=not a.no_quote,
                     others_ok=a.others_ok, once=a.once_key, again=a.again, signature=a.signature,
                     thread=a.thread, total=a.total)
            r.pop("raw", None)
        elif act == "to-thread":
            from . import cardthread
            _need_reason(a.reason)
            r = cardthread.move(a.user, a.reason, a.thread, a.card)
        elif act == "signature-test":
            r = signature_test(a.user, a.reason, a.signature, "reply" if a.reply else "send_mail", a.reply_to, a.identity, a.again)
        elif act == "signature":
            r = signature_state(a.user, a.off)
        elif act == "history":
            r = sent_history(a.user, getattr(a, "days", 14))
        else:
            return 2, f"错误：不认识的动作 {act}"
    except NeedSignature as e:
        r = {"status": "need_signature", "message": str(e)}      # 正常的一步，不算命令出错
    except (MailConnectError, FeishuError, OSError, ThreadSend, CardThreadError) as e:
        return 2, f"错误：{e}"
    return 0, json.dumps(r, ensure_ascii=False, indent=1)
