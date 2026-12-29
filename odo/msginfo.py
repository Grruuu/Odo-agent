"""一条飞书消息是谁发的、在哪个会话（只读，不出正文）。

    python3 -m odo msg-info om_…

流水线替人办事前用它核对：让办的那句话确实是本人说的（主人 12-09：同事那句「这行照办」算本人确认这一次，
所以命令带的消息号必须真是她发的，不能拿别人的话、Odo 自己的话当确认）。只查 Odo 收到过的消息（统一历史），查不到就说没有。

    python3 -m odo msg-info om_… --contains "一段文字"

多回一个 contains：这段文字的每个词是不是都在这条消息里（仍不出正文）。流水线拿它核对「收件地址是她自己发的」，
她自己给的地址不再整条发回给她过目。

Odo 自己发的消息多回 read（有人读过 true / 没人读 false / 查不到 null）和 read_by（谁读了）：改说法之前先看，
没读编辑原消息，读了没回就撤回重发。
"""
import json
import re

from . import store


def _words(text):
    return set(re.findall(r"[0-9a-z\u4e00-\u9fff]+", (text or "").lower()))


def contains(content_text, wanted):
    """wanted 里每个词（字母数字、汉字连成的一段）都出现在这条消息里：Codex 整理过格式、换了顺序也认，多一个她没写的词就不算"""
    need = _words(wanted)
    return bool(need) and need <= _words(content_text)


def readers(message_id):
    """Odo 发的这条谁读过：open_id 列表；查不到（超过 7 天、接口报错、不是 Odo 发的）返回 None。现查飞书，查到的顺手存进库"""
    from . import send
    try:
        items = send.client().read_users(message_id)
    except Exception:
        known = [r["open_id"] for r in store.db().execute("SELECT open_id FROM msg_reads WHERE message_id=?", (message_id,))]
        return known or None
    store.replace_reads(message_id, [(i.get("user_id"), i.get("timestamp")) for i in items])
    return [i.get("user_id") for i in items]


def info(message_id, wanted=None):
    c = store.db()
    m = c.execute("SELECT message_id, chat_id, msg_type, content, sender_type, sender_id, create_time, deleted FROM messages WHERE message_id=?",
                  ((message_id or "").strip(),)).fetchone()
    if not m:
        return {"found": False}
    chat = c.execute("SELECT chat_mode, name FROM chats WHERE chat_id=?", (m["chat_id"],)).fetchone()
    own = c.execute("SELECT name FROM chats WHERE chat_mode='p2p' AND peer_open_id=? LIMIT 1", (m["sender_id"],)).fetchone() \
        if m["sender_type"] == "user" else None
    out = {"found": True, "message_id": m["message_id"], "chat_id": m["chat_id"], "chat_mode": chat["chat_mode"] if chat else None,
           "from_user": m["sender_type"] == "user", "sender_open_id": m["sender_id"] if m["sender_type"] == "user" else None,
           "sender_name": (own["name"] if own else None), "at": (m["create_time"] or 0) // 1000, "deleted": bool(m["deleted"])}
    if m["sender_type"] == "app" and not m["deleted"]:
        who = readers(m["message_id"])
        out["read"], out["read_by"] = (None if who is None else bool(who)), who or []
    if wanted is not None:
        from .userauth import _text
        out["contains"] = contains(_text(m["msg_type"], m["content"]) if m["msg_type"] in ("text", "post") else "", wanted)
    return out


ASK = re.compile(r"补|填|加|登记|录|写|记[到进上]|更新|同步|整理[到进]|\b(isi|isikan|lengkapi|tambah\w*|masukkan|catat|update|fill|add|log|record)\b", re.I)
# 单说的「别」：「分别登记」「分别填」里的不算；「这部分别填」「评分别填」断不准是哪个意思，照旧当成别填
BIE = r"(?<!分)别|(?<=[部评得积打]分)别"
NOT_ASK = re.compile(rf"(先别|{BIE}|不要|不用|先不|不必|暂时不)[^，。,.\s]{{0,4}}(补|填|加|登记|录|写|记|更新|同步|动)|\b(don'?t|do not|jangan)\b|为啥|为什么", re.I)
ASKED_DAYS = 7


def asked(message_id, open_id, want=ASK, stop=NOT_ASK):
    """这条是本人 7 天内发的、明确让补表 / 登记的（「把 11 月到现在的补了」「都登记到表里」）。值不在话里，由调用方查。
    说了别动的、别人发的、撤回的都不算。want / stop：认别的事时换一套说法（标红见 sheetmark.py）"""
    from .userauth import _text
    m = store.db().execute("SELECT msg_type, content, sender_type, sender_id, create_time, deleted FROM messages WHERE message_id=?",
                           ((message_id or "").strip(),)).fetchone()
    if not m or m["deleted"] or m["sender_type"] != "user" or m["sender_id"] != open_id or m["msg_type"] not in ("text", "post"):
        return False
    if store.now() - (m["create_time"] or 0) // 1000 > ASKED_DAYS * 86400:
        return False
    text = _text(m["msg_type"], m["content"]) or ""
    return bool(want.search(text)) and not stop.search(text)


def main(a):
    print(json.dumps(info(a.message_id, getattr(a, "contains", None)), ensure_ascii=False))
