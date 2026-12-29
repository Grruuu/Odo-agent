"""按天 / 按人把 Odo 的会话整理出来，给复盘类定时任务用。

以前复盘要 Codex 自己写 SQL 翻 messages / sends，又慢又容易漏（群聊、发送的 flow、没人答的提问）。
这里一次给齐：每个会话一组，带对方是谁、去向、每条消息（含 Odo 发的 flow）、Odo 问了还没人答的。

    python3 -m odo digest                         # 今天（北京时间）
    python3 -m odo digest --date 2026-11-24 --days 7 --summary   # 一周，只要每人的数
    python3 -m odo digest --person 小禾        # 只看名字或 open_id 带「小禾」的

只读。单聊全算；群聊只算 Odo 在里面说过话的，`--person` 直接给群的 chat_id 时整个群都算（盯群的定时任务用）。主人本人的单聊默认不算（他和 Odo 的对话是开发和测试）。
"""
import datetime
import json
import re

from . import store
from . import botconfig

_BJ = datetime.timezone(datetime.timedelta(hours=8))
MAX_TEXT = 500
FONT = re.compile(r"</?font[^>]*>")
MAX_TEXT_WATCH = 4000
MAX_MESSAGES = 200


def day_range(date=None, days=1, now=None):
    """北京时间 date 00:00 起 days 天，返回 (开始毫秒, 结束毫秒)。date 是这段的最后一天，不给就是今天。"""
    now = now or datetime.datetime.now(_BJ)
    end_day = datetime.datetime.strptime(date, "%Y-%m-%d").date() if date else now.date()
    start = datetime.datetime.combine(end_day - datetime.timedelta(days=days - 1), datetime.time(), _BJ)
    end = datetime.datetime.combine(end_day + datetime.timedelta(days=1), datetime.time(), _BJ)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def _bj(ms):
    return datetime.datetime.fromtimestamp((ms or 0) / 1000, _BJ).strftime("%m-%d %H:%M")


def _name(open_id, cache):
    if not open_id:
        return "?"
    if open_id not in cache:
        u = store.user(open_id)
        cache[open_id] = (u and (u["name"] or u["en_name"])) or open_id
    return cache[open_id]


# 发给主人的自动提醒：点验证、查手机、代回和模型报错这些，不是主动找他说事
# （不然提醒一天弹十几次，每次都把一小时间隔重新算起，真要跟他说的事一直压着发不出去）
NOTICE_FLOWS = {"odo.web_read_verify", "odo.group_new", "odo.codex_overdue", "odo.frontdesk_notify",
                "codex.reply_notice", "codex.pool", "codex.health", "codex.busy", "codex.unanswered", "codex.reply_dry",
                "codex.reply_error", "codex.reply_restart", "codex.job_error", "codex.todo_error"}


def is_notice(flow, asks=None):
    """是不是系统提醒；借这些 flow 真问了他一句的（asks）不算提醒"""
    return bool(flow) and not asks and (flow in NOTICE_FLOWS or flow.endswith(".alert"))


def digest(date=None, days=1, person=None, include_owner=False, summary=False, now=None):
    from . import people
    from .pending import _text
    start, end = day_range(date, days, now)
    owner = people.owner_open_id()
    c = store.db()
    names = {}
    flows = {r["message_id"]: (r["flow"], r["asks"]) for r in c.execute(
        "SELECT message_id, flow, asks FROM sends WHERE message_id IS NOT NULL AND error IS NULL AND sent_at>=? AND sent_at<?",
        (start // 1000 - 60, end // 1000 + 60))}
    out = []
    for ch in c.execute("""SELECT DISTINCT m.chat_id, c.chat_mode, c.name, c.peer_open_id FROM messages m
                           LEFT JOIN chats c ON c.chat_id=m.chat_id
                           WHERE m.create_time>=? AND m.create_time<? AND COALESCE(m.deleted,0)=0""", (start, end)).fetchall():
        rows = c.execute("""SELECT message_id, create_time, sender_type, sender_id, msg_type, content, parent_id FROM messages
                            WHERE chat_id=? AND create_time>=? AND create_time<? AND COALESCE(deleted,0)=0
                            AND sender_type IN ('user','app','bot') ORDER BY create_time""", (ch["chat_id"], start, end)).fetchall()  # bot：别的智能体实时推来的
        if not rows:
            continue
        mode = ch["chat_mode"] or "p2p"
        odo_n = sum(1 for r in rows if store.is_odo(r))   # 群里别的机器人（周报、客服机器人）不算自己
        if mode == "group" and not odo_n and person != ch["chat_id"]:
            continue  # 群里 Odo 没说过话的不算它的会话；--person 直接给群的 chat_id 时照算（盯群的定时任务用）
        peer = ch["peer_open_id"] or next((r["sender_id"] for r in rows if r["sender_type"] == "user"), None)
        is_owner = mode == "p2p" and owner and peer == owner
        if is_owner and not include_owner and not person:
            continue  # 点名查（--person 主人 / 主人 / 他的 oc_）照算：不然主人问起为什么发给他，查不到自己刚发的，只好瞎猜
        title = _name(peer, names) if mode == "p2p" else (ch["name"] or ch["chat_id"])
        pf = (people.profile(peer) or {}) if mode == "p2p" and peer else {}
        if person and person.lower() not in f"{title} {('主人 ' + botconfig.OWNER_NAME) if is_owner else ''} {peer or ''} {ch['chat_id']}".lower():
            continue
        limit = MAX_TEXT_WATCH if person == ch["chat_id"] else MAX_TEXT  # 盯群要整段（报价更新常上千字，渠道变动、延误预估在后半段）
        last_user = max((r["create_time"] for r in rows if r["sender_type"] == "user"), default=0)
        msgs, unanswered = [], []
        for r in rows:
            flow, asks = flows.get(r["message_id"], (None, None))
            text = FONT.sub("", _text(r["msg_type"], r["content"]))   # 卡片里的颜色标签：只是灰字蓝字，模型用不到，白占上下文
            m = {"at": _bj(r["create_time"]), "who": "Odo" if store.is_odo(r) else (store.bot_label(r["sender_id"]) if r["sender_type"] in ("app", "bot") else _name(r["sender_id"], names)),
                 "text": text if len(text) <= limit else text[:limit - 1] + "…", "message_id": r["message_id"]}
            if r["sender_type"] in ("app", "bot") and m["who"] != "Odo":
                m["bot"] = True   # 别的智能体说的，不算「他说过话」
            if r["parent_id"]:
                m["reply_to"] = r["parent_id"]
            if flow:
                m["flow"] = flow
            if is_owner and m["who"] == "Odo" and is_notice(flow, asks):
                m["notice"] = True   # 系统提醒，不算 Odo 主动找过他
            msgs.append(m)
            if asks and r["create_time"] > last_user:  # Odo 问了，之后对方在这段时间里没再说话
                unanswered.append({"at": m["at"], "message_id": r["message_id"], "text": m["text"][:120]})
        item = {"chat_id": ch["chat_id"], "mode": mode, "name": title, "open_id": peer if mode == "p2p" else None,
                "route": pf.get("route"), "function": pf.get("function"),
                "count": {"them": len(rows) - odo_n, "odo": odo_n}, "first": msgs[0]["at"], "last": msgs[-1]["at"],
                "flows": sorted({m["flow"] for m in msgs if m.get("flow")}), "unanswered_asks": unanswered}
        if not summary:
            item["messages"] = msgs[-MAX_MESSAGES:]
            if len(msgs) > MAX_MESSAGES:
                item["truncated"] = len(msgs) - MAX_MESSAGES
        out.append(item)
    out.sort(key=lambda x: -(x["count"]["them"] + x["count"]["odo"]))
    return {"from": _bj(start), "to": _bj(end - 1), "conversations": out}


def digest_many(persons, date=None, days=1, include_owner=False, summary=False, now=None):
    """几个人 / 群一起看：每个各算各的（群照样整段），同一个会话只列一次"""
    persons = list(dict.fromkeys(persons or [])) or [None]
    r = None
    for p in persons:
        d = digest(date, days, p, include_owner, summary, now)
        if r is None:
            r = d
            continue
        have = {c["chat_id"]: i for i, c in enumerate(r["conversations"])}
        for c in d["conversations"]:
            if c["chat_id"] not in have:
                r["conversations"].append(c)
            elif p == c["chat_id"]:  # 直接点名这个群的那份不截断，留它
                r["conversations"][have[c["chat_id"]]] = c
    return r


def main_json(args):
    return json.dumps(digest_many(args.person, args.date, args.days, args.include_owner, args.summary), ensure_ascii=False, indent=1)
