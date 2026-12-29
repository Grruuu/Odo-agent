"""群里说给谁听的，就真的 @ 到谁（主人 12-28）。

- 直接跟别的智能体说话，一律 @ 它：答它那条、在只有它和 Odo 的群里说。「不确定别的智能体是不是和 odo 一样加了一部分免 @ 的设定」，
  多数只有被 @ 才收得到，光引用它收不到。
- 正文里叫了名字（「小禾，周一例会一般几点开」）、没写 <at 的，换成真的 @，同事和智能体都算。只写名字不 @，对方的智能体收不到。

send.send_note / send_text / send_card / edit_note 用。只在正文真像叫了谁的时候才查飞书的群成员；查不到、同名分不清的照原文发，不挡消息。
"""
import re

from . import agentdir, grouppending, nocontact, store, style
from .feishu import client

# 叫名字：在行首或一句话的开头，后面是逗号，或直接接「你 / 您 / 麻烦」。冒号不算（「小禾：3 单」是按人列数）
_CALL = re.compile(r"(^[ \t]*|[。！？!?～~][ \t]*)(\*\*)?([A-Za-z一-鿿][\w·•（）()/| -]{1,19}?)(\*\*)?([ \t]*[，,][ \t]*|[ \t]*(?=[你您]|麻烦))", re.M)
_AT = re.compile(r"<at\b[^>]*?\b(ou_\w+)")


def _is_group(chat_id):
    return bool(chat_id) and (store.chat(chat_id) or {}).get("chat_mode") == "group"


def _agent_names(name):
    """「阿澄 · 市场部」→ 再加 阿澄；「Pico（皮可）」→ 再加 Pico、皮可。「老周（Zhou/周周）的智能伙伴」不拆，拆出来是它主人的名字"""
    name = (name or "").strip()
    out = {name}
    if "·" in name:
        out.add(name.split("·")[0].strip())
    elif re.search(r"[）)]$", name):
        out |= {x.strip() for x in re.split(r"[（()）/]", name)}
    return {x.lower() for x in out if len(x) > 1}


def _person_names(open_id, name=None):
    u = store.user(open_id) or {}
    return {x.lower() for n in (name, u.get("name"), u.get("en_name")) for x in style.names_of(n)}


def _ou(chat_id, sender_id):
    """在群里 @ 这个智能体用的 ou_…。补拉回来的消息发送人是 cli_…，先用库里对上的，没有再按名字对群里现在的机器人（同名的不猜）"""
    if (sender_id or "").startswith("ou_"):
        return sender_id
    ou = next((k for k, app in store.chat_bot_ids(chat_id)[1].items() if app == sender_id), None)
    name = store.bot_names().get(sender_id)
    if ou or not name:
        return ou
    try:
        same = [b.get("bot_id") for b in client().chat_bots(chat_id) if (b.get("bot_name") or "").strip() == name]
    except Exception:  # noqa: BLE001 —— 补 @ 不能挡住发消息
        return None
    return same[0] if len(same) == 1 else None


def agent(chat_id, reply_to, text):
    """这条是直接说给哪个智能体听的：返回要补 @ 的 ou_…，不用补返回 None。
    引用机器人的通知、转头 @ 同事的不算（那是在跟同事说）；它就是在叫 Odo 的，正文里另外 @ 了谁都照样 @ 它"""
    if not _is_group(chat_id):
        return None
    ats = set(_AT.findall(text or ""))
    m = store.db().execute("SELECT * FROM messages WHERE message_id=? AND chat_id=?", (reply_to, chat_id)).fetchone() if reply_to else None
    if m and m["sender_type"] in ("app", "bot") and not store.is_odo(m):
        if ats and not grouppending._bot_calls(m, chat_id, grouppending._bot_id()):
            return None
        ou = _ou(chat_id, m["sender_id"])
    elif agentdir.is_line(chat_id):
        ou = _ou(chat_id, agentdir.line_app(chat_id))
    else:
        return None
    return ou if ou and ou not in ats else None


def first(text):
    """正文开头就 @ 着一个别的智能体：返回它的 ou_…"""
    m = re.match(r"\s*<at\b[^>]*?\b(ou_\w+)", text or "")
    ou = m and m.group(1)
    return ou if ou and ou in store.bot_names() and ou != grouppending._bot_id() else None


def drop_name(text, ou):
    """已经在最前面 @ 它了，正文开头的「小禾，」去掉，不然叫两遍"""
    m = _CALL.match(text or "")
    if m and m.group(1).strip() == "" and m.group(3).strip().lower() in _agent_names(store.bot_names().get(ou)):
        return text[m.end():]
    return text


def fill(chat_id, reply_to, text, at=None):
    """正文里叫了名字、没 @ 的，把名字换成 <at>。at 是这条最前面已经 @ 的人"""
    calls = [m for m in _CALL.finditer(text or "")] if _is_group(chat_id) else []
    said = {m.group(3).strip().lower() for m in calls}
    if not said or not said & _known():
        return text
    try:
        c = client()
        people, bots = {}, {}
        for p in c.chat_members(chat_id):
            for n in _person_names(p.get("member_id"), p.get("name")):
                people.setdefault(n, set()).add(p["member_id"])
        for b in c.chat_bots(chat_id):
            for n in _agent_names(b.get("bot_name")):
                bots.setdefault(n, set()).add(b["bot_id"])
    except Exception:  # noqa: BLE001 —— 补 @ 不能挡住发消息
        return text
    q = store.db().execute("SELECT sender_id FROM messages WHERE message_id=?", (reply_to,)).fetchone() if reply_to else None
    # 引用他那条，飞书已经提醒了；不主动找的人（nocontact）不替它 @
    skip = {at, grouppending._bot_id(), q and q["sender_id"], *nocontact.PEOPLE, *_AT.findall(text)}

    def one(m):
        n = m.group(3).strip().lower()
        ids = people.get(n) or bots.get(n) or set()   # 智能体和它的主人同名的，叫的是人
        if len(ids) != 1 or ids & skip or bool(m.group(2)) != bool(m.group(4)):
            return m.group(0)
        ou = next(iter(ids))
        skip.add(ou)
        return f'{m.group(1)}<at user_id="{ou}"></at> '
    return _CALL.sub(one, text)


def _known():
    """认识的同事和智能体的叫法：正文里那个词不在里面就不用去查飞书（「好啦，」「另外，」）"""
    out = {n for v in store.bot_names().values() for n in _agent_names(v)}
    for u in store.db().execute("SELECT name, en_name FROM users"):
        out |= {x.lower() for n in (u["name"], u["en_name"]) for x in style.names_of(n)}
    return out


def same_ids(ids):
    """这些 ou_… 再加上同一个智能体的 cli_…：它说的话，事件里来的是 ou_…、补拉回来的是 cli_…，按名字对"""
    names = store.bot_names()
    called = {names[i] for i in ids if names.get(i)}
    return set(ids) | {k for k, v in names.items() if v in called}
