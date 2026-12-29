"""替她去找别人之前，先经她点头。

有的同事明确说过「直接去找人问问题的，经过我同意再去」：机器人替她办事时自己去问第三个人，她不知情也不一定愿意。

只管 PEOPLE 里 on 的人，别人照旧（手册：对方指了路就直接去找，不反复确认）。拦在发送的总出口（send.send_message），
代码里直接发的通知、催办卡也过这一关。放行只认两样：
  - 任务卡（taskcard.py）上她点了「同意，去问 X」：只对这件在办、这个人有效；
  - 她点名让找、或机器人问过她答应了的那句原话，或她点过的那张选择卡：发送命令加 --agreed <om_…>。
    系统核对是不是她本人说的、是不是在回绝；算不算答应由代回会话判断，凭据留在 contact_consents 里能翻。
没点、点了「先不联系」、后来又说别找了，都不发。回她本人、找主人、只有机器人和智能体的群，不归这里管；
单纯道谢、告诉对方不用弄了，也照发。

名单登记在 odo.config.json 的 `contact_consent`（没有这一项就是谁都不拦）：
    "contact_consent": {
      "ou_xxx": {"rule": 12, "jobs": ["xiaohe-"], "on": true}
    }
`rule` 是她定这条规矩的决定编号（decision，拦下时带给会话看，可不填），`jobs` 是她名下定时任务名的前缀，`on` 开关。
"""
import contextlib
import contextvars
import json
import os
import re
import sys

from . import botconfig, callname, store

PEOPLE = {k: {**v, "jobs": tuple(v.get("jobs") or ())} for k, v in (botconfig.CFG.get("contact_consent") or {}).items()}
DAYS = 14   # 她那句话、她点的同意，多久之内还作数
_AT = re.compile(r"<at\b[^>]*?\b(ou_\w+)|\"tag\":\s*\"at\"[^{}]*?\"(ou_\w+)\"")
# 回绝：「不用和老周对」「先别找他」「不联系」；「要不要问下」「找别人问」不算
_NO = re.compile(r"(?:(?<!用)不用|(?<!要)不要|不必|无需|先别|先不|暂不|(?<![特分区级性个])别(?![人的处家]))[^，,。；;！!？?\n]{0,8}?(?:找|问|联系|催|对|说|发|调)"
                 r"|(?<![找问联系])不(?:找|问|联系)|(?:找|问|发)错")


class ConsentError(ValueError):
    """给的凭据不作数"""


def enabled(open_id):
    return bool((PEOPLE.get(open_id or "") or {}).get("on"))


_cleared = contextvars.ContextVar("consent_cleared", default=False)


@contextlib.contextmanager
def cleared():
    """调用方自己按人核对过了（逐行核过收件人的批量通知），总出口不再拦"""
    t = _cleared.set(True)
    try:
        yield
    finally:
        _cleared.reset(t)


def db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS contact_consents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        principal TEXT NOT NULL,     -- 替谁去找（她的 open_id）
        target TEXT NOT NULL,        -- 去找谁：同事 open_id，或群 chat_id
        todo_id INTEGER, run_id TEXT,
        question TEXT,               -- 卡上写的「问什么」，或她的原话
        source TEXT NOT NULL,        -- card 任务卡 / said 她说的 / choice 她点过的选择卡
        message_id TEXT,             -- 哪张卡、哪句话
        status TEXT NOT NULL,        -- asked 还没点 / yes / no / void 没点就换了一轮，不算
        created_at INTEGER, decided_at INTEGER)""")
    return c


def _tx():
    db()
    return store.tx()


# ---------------- 这一轮在替谁办事 ----------------
def _run(run_id):
    if not run_id:
        return None
    from . import runs
    r = runs.db().execute("SELECT agent, subject, chat_id, message_id, todo_ids FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    return dict(r) if r else None


def _todos_of(run):
    from . import runs
    return runs.todos_of(run)


def principal(run_id):
    """这一轮是替名单里的谁办事：回她的话、她在群里叫的、她名下的在办、她的定时任务；不是返回 None"""
    on = [p for p in PEOPLE if enabled(p)]
    run = _run(run_id) if on else None
    if not run:
        return None
    from . import onemessage
    ids = onemessage.requester(run_id)
    if run["agent"] == "group" and run["message_id"]:
        m = store.db().execute("SELECT sender_id FROM messages WHERE message_id=?", (run["message_id"],)).fetchone()
        ids = ids | ({m["sender_id"]} if m else set())
    for p in on:
        if p in ids or (run["agent"] == "job" and (run["subject"] or "").startswith(PEOPLE[p]["jobs"])):
            return p
    return None


def by_name(name):
    """名字、英文名 → 名单里开着的那位"""
    from . import style
    want = {x.lower() for x in style.names_of(name)}
    return next((p for p in PEOPLE if enabled(p) and want & _names(p)), None)


def _names(open_id):
    from . import style
    u = store.user(open_id) or {}
    return {x.lower() for n in (u.get("name"), u.get("en_name")) for x in style.names_of(n)}


# ---------------- 这条是发给谁的 ----------------
def targets(to, content, me, home=()):
    """要她点头的收件人：同事 open_id；群里 @ 了谁就是谁，没 @ 人的是那个群。不归这里管返回 []"""
    from . import agentdir, grouppending, send
    ids = send._targets(to)
    if send._is_owner(ids) or me in ids:
        return []
    if to.startswith("oc_") and (store.chat(to) or {}).get("chat_mode") not in (None, "p2p"):
        if agentdir.is_line(to):
            return []
        skip = {me, os.environ.get("FEISHU_OWNER_OPEN_ID"), grouppending._bot_id(), *store.bot_names()}
        ats = [x for x in dict.fromkeys(a or b for a, b in _AT.findall(content or "")) if x not in skip]
        return ats or ([] if to in home else [to])
    return sorted(x for x in ids if x.startswith("ou_"))[:1] or [to]


def _home(run_id):
    """她提这件事的会话：在这些群里接着说话不算去找别人"""
    run = _run(run_id) or {}
    return {run.get("chat_id"), *(t["chat_id"] for t in _todos_of(run))} - {None, ""}


# ---------------- 点头的记录 ----------------
def ask(me, target, todo_id, question, message_id):
    """任务卡发出去：等她点。返回这条记录的 id"""
    with _tx() as c:
        c.execute("UPDATE contact_consents SET status='void', decided_at=? WHERE todo_id=? AND status='asked'", (store.now(), todo_id))
        return c.execute("""INSERT INTO contact_consents(principal, target, todo_id, question, source, message_id, status, created_at)
                            VALUES(?,?,?,?, 'card', ?, 'asked', ?)""", (me, target, todo_id, question, message_id, store.now())).lastrowid


def decide(cid, yes):
    with _tx() as c:
        c.execute("UPDATE contact_consents SET status=?, decided_at=? WHERE id=? AND status='asked'", ("yes" if yes else "no", store.now(), cid))


def withdraw(todo_id):
    """在办收了、卡换了一轮：还没点的都不算"""
    with _tx() as c:
        c.execute("UPDATE contact_consents SET status='void', decided_at=? WHERE todo_id=? AND status='asked'", (store.now(), todo_id))


def _rows(me, target):
    return db().execute("SELECT * FROM contact_consents WHERE principal=? AND target=? AND created_at>=? AND status<>'void' ORDER BY id DESC",
                        (me, target, store.now() - DAYS * 86400)).fetchall()


def state(me, target, run_id, todos=None):
    """yes / asked / no / None（没问过），以最近一次为准。只看这件在办（含它的主线）和这一轮带的凭据；todos 是调用方自己给的几件在办"""
    if todos is None:
        todos = {x for t in _todos_of(_run(run_id)) for x in (t["id"], t["parent_id"])}
    todos = set(todos) - {None}
    return next((r["status"] for r in _rows(me, target) if r["todo_id"] in todos or (run_id and r["run_id"] == run_id)), None)


# ---------------- --agreed：她说过的那句 ----------------
def _refuses(text, names):
    """这句里有没有回绝找这个人：「先别找小禾，先找老周」对小禾算，对没点名的也算（分不清就不当成答应）"""
    parts = [p.lower() for p in re.split(r"[，,。；;！!\n]", text or "") if p.strip()]
    no = [p for p in parts if _NO.search(p)]
    if any(n in p for p in no for n in names):
        return True
    return bool(no) and not any(n in p for p in parts if p not in no for n in names)


def _said(me, target, om):
    from .userauth import _text
    m = store.db().execute("SELECT * FROM messages WHERE message_id=?", (om,)).fetchone()
    if not m or m["sender_type"] != "user" or m["sender_id"] != me or m["deleted"]:
        raise ConsentError(f"{om} 不是她本人说的（或者撤回了）")
    if m["create_time"] < (store.now() - DAYS * 86400) * 1000:
        raise ConsentError(f"{om} 是 {DAYS} 天前说的，重新问她")
    text, names = _text(m["msg_type"], m["content"]), _names(target)
    if _refuses(text, names):
        raise ConsentError(f"她这句是在说别找：「{text[:60]}」")
    for x in store.db().execute("""SELECT msg_type, content FROM messages WHERE chat_id=? AND sender_id=? AND create_time>?
                                   AND COALESCE(deleted,0)=0 ORDER BY create_time""", (m["chat_id"], me, m["create_time"])).fetchall():
        later = _text(x["msg_type"], x["content"])
        if any(_NO.search(p) and any(n in p.lower() for n in names) for p in re.split(r"[，,。；;！!\n]", later)):
            raise ConsentError(f"她后来又说了「{later[:60]}」")
    return "said", text[:300]


def _chosen(me, om):
    k = store.db().execute("SELECT * FROM choice_cards WHERE message_id=?", (om,)).fetchone()
    if not k:
        return None
    if k["status"] != "chosen" or k["operator"] != me:
        raise ConsentError("那张选择卡她还没点")
    if _NO.search(k["chosen_label"] or ""):
        raise ConsentError(f"那张卡她选的是「{k['chosen_label']}」")
    return "choice", f"{k['question']}：{k['chosen_label']}"


def agree(me, tgts, run_id, ref):
    """登记她的凭据，只对这一轮、这件在办作数"""
    ref = (ref or "").strip()
    todos = _todos_of(_run(run_id))
    for t in tgts:
        if re.fullmatch(r"#?\d+", ref):   # 任务卡上点过同意的那件在办
            r = next((r for r in _rows(me, t) if r["todo_id"] == int(ref.lstrip("#"))), None)
            if not r or r["status"] != "yes":
                raise ConsentError(f"在办 {ref} 的任务卡上，她没点过同意找{_label(t)}")
            source, question, tid, om = "card", r["question"], r["todo_id"], r["message_id"]
        elif ref.startswith("om_"):
            source, question = _chosen(me, ref) or _said(me, t, ref)
            tid, om = todos[0]["id"] if len(todos) == 1 else None, ref
        else:
            raise ConsentError("--agreed 写她那句话或她点过的卡 om_…，或点过同意的在办 id")
        with _tx() as c:
            c.execute("""INSERT INTO contact_consents(principal, target, todo_id, run_id, question, source, message_id, status, created_at, decided_at)
                         VALUES(?,?,?,?,?,?,?, 'yes', ?, ?)""", (me, t, tid, run_id, question, source, om, store.now(), store.now()))


# ---------------- 拦 ----------------
def _label(target):
    return "这个群" if (target or "").startswith("oc_") else f" {callname.of(target)} "


def message(me, target, st):
    who, him = callname.of(me), _label(target)
    head = {"asked": f"任务卡上她还没选要不要找{him}", "no": f"她选了先不找{him}"}.get(st, f"这是替 {who} 去找{him}，她还没点头")
    rule = PEOPLE[me].get("rule")
    return (f"没发：{head}（{who} 说过找人之前先经她同意{f'，决定 #{rule}' if rule else ''}）。\n"
            "- 她点名让找的，或者问过她、她答应了：同一条命令加 --agreed <她那句 om_…，或她点过的那张卡 om_…>\n"
            "- 她没说过：发任务卡让她选，python3 -m odo todo card <在办 id> --title … --fact … --why … --contact \"<open_id> :: 问什么\"，"
            "点了同意在办会叫你，再发\n"
            "- 还没选、选了先不联系：都不找，能自己查的先查，别换个人去问")


def check(to, content, run_id, text=None):
    """该拦返回 (替谁, 找谁, 现在什么状态)；照发返回 None"""
    me = principal(run_id)
    if not me:
        return None
    from . import triage
    for t in targets(to, content, me, _home(run_id)):
        st = state(me, t, run_id)
        if st != "yes" and not triage.is_courtesy_or_closure(content if text is None else text):
            return me, t, st
    return None


def _log(to, to_type, text, flow, hit):
    store.log_send(receive_id=to, receive_id_type=to_type or "chat_id", msg_type="text", content=(text or "")[:2000], flow=flow, asks=0,
                   error=f"consent: {hit[1]} {hit[2] or 'none'}")


def accept(a, to, text):
    """收下 --agreed：核对过才登记，不作数就退出"""
    run_id, ref = store.current_run(), getattr(a, "agreed", None)
    me = principal(run_id) if ref and to else None
    if not me:
        return
    from . import atnames
    try:
        agree(me, targets(to, atnames.fill(to, getattr(a, "reply_to", None), text or ""), me, _home(run_id)), run_id, ref)
    except ConsentError as e:
        print(f"没发：--agreed 不作数，{e}。没有同意就发任务卡让她选（todo card … --contact）", file=sys.stderr)
        sys.exit(6)


def gate(a, text):
    """send-* 发之前先看能不能发：比别的检查早，省得改完措辞才知道不能找（排着晚点发的也在排的时候查）"""
    run_id, to = store.current_run(), getattr(a, "to", None)
    if not run_id or not to or os.environ.get("ODO_DEFERRED") == "1" or not principal(run_id):
        return
    from . import atnames
    accept(a, to, text)
    hit = check(to, atnames.fill(to, getattr(a, "reply_to", None), text or ""), run_id)
    if hit:
        _log(to, getattr(a, "to_type", None), text, getattr(a, "flow", None), hit)
        print(message(*hit), file=sys.stderr)
        sys.exit(6)


def guard(to, to_type, msg_type, content, flow):
    """send.send_message 的总出口：代码里直接发的（催审批卡、直接发文件图片）也过一遍"""
    if _cleared.get() or not principal(store.current_run()):
        return
    from .send import ConsentSend
    from .userauth import _text
    raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = _text(msg_type, raw)
    hit = check(to, raw.replace('\\"', '"'), store.current_run(), text=text)
    if hit:
        _log(to, to_type, text, flow, hit)
        raise ConsentSend(message(*hit))
