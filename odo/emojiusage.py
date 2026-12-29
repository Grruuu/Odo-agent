"""同事平时怎么用飞书表情：正文里夹的、在消息下面点的。

给每周的学说话任务（codex/jobs/learn-expression.md）用：一次给齐每种表情谁在用、用了几次、配的是什么话，
再对照 Odo 自己这段时间用了哪些。只读。

    python3 -m odo emoji-usage                 # 最近 7 天
    python3 -m odo emoji-usage --days 14
"""
import json
import re

from . import emotion, store
from .digest import _bj, _name, day_range

MAX_EXAMPLES = 6
SNIPPET = 80
_BRACKET_RX = re.compile(r"\[([一-龥]{1,6})\]")
_NOT_EMOJI = {"图片", "文件", "语音", "视频", "表情包", "卡片", "链接"}


def _post_lines(content):
    try:
        c = json.loads(content) if isinstance(content, str) else (content or {})
    except ValueError:
        return []
    post = c if "content" in c or "title" in c else next(iter(c.values()), {})
    return [line for line in (post.get("content") or []) if isinstance(line, list)]


def _line_text(line):
    return "".join(seg.get("text") or (f"@{seg['user_name']}" if seg.get("user_name") else "")
                   or (f":{seg['emoji_type']}:" if seg.get("emoji_type") else "") for seg in line).strip()


def _cut(s):
    s = " ".join((s or "").split())
    return s if len(s) <= SNIPPET else s[:SNIPPET - 1] + "…"


def usage(date=None, days=7, now=None):
    from . import people
    from .pending import _text
    start, end = day_range(date, days, now)
    owner = people.owner_open_id()
    c = store.db()
    names = {}
    chats = {}

    def chat_kind(chat_id):
        if chat_id not in chats:
            r = c.execute("SELECT chat_mode, name FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
            chats[chat_id] = (r["name"] or "群") if r and r["chat_mode"] == "group" else "单聊"
        return chats[chat_id]

    stats = {}

    def add(kind, etype, who, example):
        s = stats.setdefault(etype, {"emoji_type": etype, "usable": emotion.usable(etype), "inline": 0, "reaction": 0,
                                     "people": set(), "examples": []})
        s[kind] += 1
        s["people"].add(who)
        if len(s["examples"]) < MAX_EXAMPLES:
            s["examples"].append({"kind": kind, **example})

    # 正文里夹的
    for m in c.execute("""SELECT chat_id, sender_id, content, create_time FROM messages
                          WHERE sender_type='user' AND msg_type='post' AND content LIKE '%"emotion"%'
                            AND create_time >= ? AND create_time < ? AND COALESCE(deleted,0)=0
                          ORDER BY create_time""", (start, end)):
        who = "主人" if m["sender_id"] == owner else _name(m["sender_id"], names)
        for line in _post_lines(m["content"]):
            for seg in line:
                if seg.get("tag") == "emotion" and seg.get("emoji_type"):
                    add("inline", seg["emoji_type"], who,
                        {"who": who, "at": _bj(m["create_time"]), "where": chat_kind(m["chat_id"]), "text": _cut(_line_text(line))})

    # 普通文字消息里夹的飞书表情存成「[笑哭]」这种中文名
    for m in c.execute("""SELECT chat_id, sender_id, content, create_time FROM messages
                          WHERE sender_type='user' AND msg_type='text' AND content LIKE '%[%]%'
                            AND create_time >= ? AND create_time < ? AND COALESCE(deleted,0)=0
                          ORDER BY create_time""", (start, end)):
        text = _text("text", m["content"])
        who = "主人" if m["sender_id"] == owner else _name(m["sender_id"], names)
        for name in _BRACKET_RX.findall(text):
            if name not in _NOT_EMOJI:
                add("inline", f"[{name}]", who,
                    {"who": who, "at": _bj(m["create_time"]), "where": chat_kind(m["chat_id"]), "text": _cut(text)})

    # 在消息下面点的
    for r in c.execute("""SELECT r.emoji_type, r.operator_id, r.action_time, m.chat_id, m.sender_type, m.sender_id, m.msg_type, m.content
                          FROM msg_reactions r LEFT JOIN messages m ON m.message_id = r.message_id
                          WHERE r.operator_type='user' AND COALESCE(r.deleted,0)=0 AND r.action_time >= ? AND r.action_time < ?
                          ORDER BY r.action_time""", (start, end)):
        if r["emoji_type"] in ("Typing",):
            continue
        who = "主人" if r["operator_id"] == owner else _name(r["operator_id"], names)
        if r["sender_type"] == "app":
            to = "Odo"
        elif r["sender_id"]:
            to = "主人" if r["sender_id"] == owner else _name(r["sender_id"], names)
        else:
            to = "?"
        add("reaction", r["emoji_type"], who,
            {"who": who, "at": _bj(r["action_time"]), "where": chat_kind(r["chat_id"]) if r["chat_id"] else "?",
             "on": to, "text": _cut(_text(r["msg_type"], r["content"])) if r["content"] else ""})

    out = sorted(stats.values(), key=lambda s: -(s["inline"] + s["reaction"]))
    for s in out:
        s["people"] = sorted(s["people"])

    # Odo 自己这段时间用了哪些（对照）
    odo = {}
    for s in c.execute("""SELECT content FROM sends WHERE msg_type IN ('post','interactive') AND error IS NULL
                          AND sent_at >= ? AND sent_at < ?""", (start // 1000, end // 1000)):
        for etype in emotion.codes_in(s["content"]):
            odo[etype] = odo.get(etype, 0) + 1
    odo_reactions = {r[0]: r[1] for r in c.execute(
        """SELECT emoji_type, COUNT(*) FROM msg_reactions WHERE operator_type='app' AND COALESCE(deleted,0)=0
           AND action_time >= ? AND action_time < ? AND emoji_type NOT IN ('Typing') GROUP BY 1 ORDER BY 2 DESC""", (start, end))}
    return {"from": _bj(start), "to": _bj(end - 1), "emojis": out,
            "odo": {"inline": dict(sorted(odo.items(), key=lambda x: -x[1])), "reaction": odo_reactions}}
