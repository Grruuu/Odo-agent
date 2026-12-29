"""不主动去找的人：主人定了「这类事不要找他，都找另一个人」的名单。

拦的是机器人主动去找他：私聊发给他、在群里 @ 他、把话转交给他，都不发（退出码 6），告诉它改找谁；
派活的人点名要找他也一样。
他自己来找机器人的照常回：回的是他那条消息，或者这一轮是为他开的、他 14 天内在这个私聊里说过话。
`who` 搜到他时也标上改找谁。

名单登记在 odo.config.json 的 `no_contact`（没有这一项就是谁都不拦），手册里同步写一行：
    "no_contact": {
      "ou_xxx": {"name": "老周", "at": "@\\s*(?:老周|Zhou)", "instead": "阿澄", "instead_id": "ou_aaa"}
    }
`at` 是群里文字 @ 他的正则，`instead` / `instead_id` 是改找的人。
"""
import os
import re
import sys

from . import botconfig, store

PEOPLE = dict(botconfig.CFG.get("no_contact") or {})
SPOKE_DAYS = 14


def who_note(open_id):
    """odo who 的结果里带上的话；不在名单里返回 None"""
    p = PEOPLE.get(open_id or "")
    return f"不主动找他，这类事都找 {p['instead']}（{p['instead_id']}）" if p else None


def _spoke(open_id, now=None):
    """他最近在跟机器人的私聊里说过话"""
    since = (int(now or store.now()) - SPOKE_DAYS * 86400) * 1000
    return store.db().execute("""SELECT 1 FROM messages m JOIN chats c ON c.chat_id = m.chat_id
                                 WHERE c.peer_open_id=? AND m.sender_type='user' AND m.sender_id=? AND m.create_time>=? LIMIT 1""",
                              (open_id, open_id, since)).fetchone() is not None


def _replying(open_id, reply_to):
    if not reply_to:
        return False
    r = store.db().execute("SELECT sender_id FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    return bool(r) and r["sender_id"] == open_id


def check(to, text=None, reply_to=None, run_id=None):
    """该拦返回名单里那个人的 open_id，不拦返回 None"""
    if not to:
        return None
    from . import send
    targets = send._targets(to)
    if send._is_owner(targets):
        return None
    for oid, p in PEOPLE.items():
        if _replying(oid, reply_to):
            continue
        if oid in targets:
            r = store._run_row(run_id if run_id is not None else store.current_run())
            if r and r["chat_id"] in targets and _spoke(oid):
                continue
            return oid
        if text and not any(str(t).startswith("ou_") for t in targets) and (
                re.search(r"<at\b[^>]*" + re.escape(oid), text) or re.search(p["at"], text, re.I)):
            return oid
    return None


def message(open_id):
    p = PEOPLE[open_id]
    return (f"没发：不主动找 {p['name']}，私聊、群里 @ 都不行，派活的人点名要找他也一样。"
            f"这件事改找 {p['instead']}（{p['instead_id']}），在办里写着等他的也改成等 {p['instead']}。")


def gate(a, text=None):
    """odo send-* 发之前"""
    if os.environ.get("ODO_DEFERRED") == "1":   # 排着晚点发的，排的时候已经查过
        return
    oid = check(getattr(a, "to", None), text, getattr(a, "reply_to", None))
    if not oid:
        return
    store.log_send(receive_id=a.to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text",
                   content=(text or "")[:2000], flow=getattr(a, "flow", None), asks=0, error="no_contact")
    print(message(oid), file=sys.stderr)
    sys.exit(6)


def handoff_block(open_id, chat_id):
    """转交给名单里的人：他没来找过机器人就不收，返回要告诉会话的话"""
    from . import send
    for t in {x for k in (open_id, chat_id) if k for x in send._targets(k)}:
        if t in PEOPLE and not _spoke(t):
            return message(t).replace("没发：", "没转交：", 1)
    return None
