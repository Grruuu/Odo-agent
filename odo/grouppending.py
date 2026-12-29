"""群里该 Odo 接的消息。

和私聊一样由服务端算、本机 codex-reply 每 5 秒拉一次（`python3 -m odo pending` 的输出里 reason=group 的就是这里来的），
一个群一条：这个群里所有还没人管的「该接的」消息打成一包交给 Codex，它在群里那条长期对话 `odo--群聊--<群名>` 里接着办。

哪个群听什么写在群登记表 groups.json（四类：被叫到、流程、固定任务、主动发现，见 groups.py；主人 12-01）。只看别人发的，Odo 自己发的不算；别家机器人（系统通知）只有写了 from_app 的规则才算；
别的智能体 @Odo 也接，只在谁 @ 都接的群，连着最多接 BOT_ROUNDS 次，见 _bot_round。
登记表里写了 open 的群不用 @ 也看（主人 12-28）：同事没 @ 任何人的话（open_talk）、别的智能体话里叫到 Odo 名字的（bot_named），见 groups.open_to。
智能体回话多半只引用、不 @（主人 12-27）：引用的是 Odo @ 它的那条，哪个群都算在回 Odo（bot_reply）；Odo 拉的小群（chat-create --bot）里引用 Odo 哪条都算；
只有 Odo 和它的群（bot-line）里它说什么都算（bot_line）。「Completed」「我先看看，马上回你」这种占位都不接（agentdir.busy）。
主动发现的不进群那一包：单独一条 reason=discover，归那个运营的私聊对话办（discover_pending）。

算「已经有人管」的：
  - Odo 之后引用回复过它、@ 过发的人、在它上面挂过 DONE / OK 等表情；
  - 有会话认领过这条或这个群里更晚的一条（Codex 一包看过，回不回是它判断的）；那一轮没跑成的不算（UNSEEN）；
    一轮跑到一半顺手认领、到结束也没回应的不算（_adopted，12-17）；
    同一个群最多两包并行（PARALLEL，主人 12-02）：一包在跑时，它认领之后来的另打一包；并行那包不算看过前一包的（_covered）；
  - 主人本人之后引用回复了它、或 @ 了发的人（他自己接了）。
纯情绪（「@Odo [赞]」）不接。找 Odo 的人说完停 GROUP_SETTLE 秒就接；只 @ 了一下、只发了图片文件的多半还没说完，等他停 GROUP_SETTLE_UNSAID 秒（_waits，主人 12-28）；群里别人说话不影响。
上班时间来的接着就办；下班后来的和私聊一样留到早上，主人发的、急的、正聊着的除外（workhours.reply_due）。
午休里直接 @Odo 的留到 1 点半后（主人 12-14；引用 Odo 的话、固定任务和流程午休照常接）。下班后、午休直接 @Odo 的，前台当场回一句几点办（frontdesk.group_notice，主人 12-14）。那一句不算接了、也不算正聊着；
他接着说要、说急，就当场办（_wants_now），和私聊一样。
"""
import datetime
import json
import os
import re
import time

from . import agentdir, groups, silentgroup, store
from .botconfig import NAME, OWNER_NAME

GROUP_SETTLE = 20          # 秒：找 Odo 的人停这么久就接（主人 12-28，原来一律 60；说完之后隔 20–60 秒又补话的很少）
GROUP_SETTLE_UNSAID = 60   # 秒：他只 @、只发图片文件，要说的多半在下一条；群里没有「他又说了」那道拦截，抢跑就答一半。智能体发的、主动发现的也照旧等这么久
GROUP_WINDOW = 3 * 3600
GROUP_CONTEXT = 20
FOLLOW_MIN = 10   # Odo 在群里刚回过他，他这么多分钟内接着说的（没 @、没引用）也算回 Odo（不然他接着补的那句没人接）
RECALL_SETTLE = 120   # 原消息撤回后等这么多秒再接：多半是改了重发，等他发完
BOT_ROUNDS = 3   # 群里没有同事说话时，别的智能体 @Odo 连着最多接几次：两个机器人互相 @ 会没完没了
BOT_KINDS = ("bot_mention", "bot_named", "bot_reply", "bot_line")
BOT_ROUNDS_WINDOW = 24 * 3600   # 一直没有同事说话的，按这么久以内的算：每天定时 @ 一次的不会接满几次就再也不接
EDIT_WINDOW = 24 * 3600   # 飞书普通消息只能在 24 小时内编辑 / 撤回
BUILTIN_LABEL = {"follow_odo": "紧接着回 Odo 刚回他的话（没 @、没引用）",
                 "named_odo": "提到了 Odo（没 @）",
                 "open_talk": "没 @ 任何人（这个群不用 @ 也给你看，不一定是跟你说的）",
                 "mention_confirm": f"@了 Odo（要{OWNER_NAME}确认才能回）",
                 "source_recalled": "撤回了 Odo 引用回复过的那条（下面是 Odo 当时回的话，看要撤回还是编辑）"}
DISCOVER_FLOW = "codex.discover"   # 主动发现那一轮的认领：不算群里那一包看过了
# 这几种认领不算看过：代回进程重启撤掉的、模型忙没跑成的、跑失败的
UNSEEN = ("orphan", "busy", "failed")
_UNSEEN_SQL = "COALESCE(t.stop_reason,'') NOT IN (%s)" % ",".join(f"'{x}'" for x in UNSEEN)
_FILE_TYPES = ("file",)
_BJ = datetime.timezone(datetime.timedelta(hours=8))


def _bot_id():
    return (store.get_meta("bot") or {}).get("open_id")


def _mention_ids(row):
    try:
        return {(m or {}).get("id") for m in json.loads(row["mentions"] or "[]")}
    except (ValueError, TypeError):
        return set()


def _file_name(row):
    try:
        return (json.loads(row["content"] or "{}") or {}).get("file_name")
    except (ValueError, TypeError):
        return None


def text_of(row):
    from .pending import _text
    if row["msg_type"] in _FILE_TYPES:
        name = _file_name(row)
        return f"[文件] {name}" if name else "[文件]"
    return _text(row["msg_type"], row["content"])


def shown_of(row):
    """给 Codex 看的正文：@_user_2 换成名字，别的智能体写成「@阿宁（机器人）」。规则、关键词照旧认 text_of。
    一条同时 @ 了 Odo 和另一个智能体时，Odo 看到的只是「@_user_1 @_user_2」，不知道对方也被叫了，两边会各办一遍"""
    text = text_of(row) or ""
    try:
        ms = [m for m in json.loads(row["mentions"] or "[]") if m and m.get("key")]
    except (ValueError, TypeError):
        return text
    names, bot = store.bot_names(), _bot_id()
    for m in sorted(ms, key=lambda m: -len(m["key"])):   # 先换 @_user_10 再换 @_user_1
        mid = m.get("id")
        name = "Odo" if bot and mid == bot else store.bot_label(mid) if mid in names else m.get("name")
        if name:
            text = text.replace(m["key"], "@" + name)
    return text


def said_of(row):
    """他自己说的话（转来的聊天不算），对群里的规则用"""
    from .pending import _said
    return _said(row["msg_type"], row["content"]) if row["msg_type"] == "merge_forward" else text_of(row)


def _odo_message_ids(c, chat_id):
    a = {r[0] for r in c.execute("SELECT message_id FROM sends WHERE chat_id=? AND message_id IS NOT NULL AND error IS NULL", (chat_id,))}
    b = {r[0] for r in c.execute(f"SELECT message_id FROM messages WHERE chat_id=? AND {store.odo_sql()}", (chat_id,))}
    return a | b


def _parent(row):
    def get():
        p = row["parent_id"] and store.db().execute(
            "SELECT * FROM messages WHERE message_id=? AND COALESCE(deleted,0)=0", (row["parent_id"],)).fetchone()
        return (p["sender_id"], said_of(p) or "") if p else None
    return get


def _is_staff(row, bot):
    """发这条的是不是公司同事：发送人的企业跟 @ 到的 Odo 是同一家；消息里没带企业的，看通讯录查不查得到他（外部的人只有群成员名字）"""
    try:
        raw = json.loads(row["raw"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    mine = next((m.get("tenant_key") for m in raw.get("mentions") or [] if m.get("id") == bot), None)
    his = (raw.get("sender") or {}).get("tenant_key")
    if mine and his:
        return mine == his
    return (store.user(row["sender_id"]) or {}).get("source") == "contact"


def _may_call(row, chat_id, bot, owner):
    """他 @Odo 算不算数（groups.json 的 mention）。
    外部群只认主人的话，同事直接 @Odo 就没人接；staff 是同事都算、外部公司的人不算"""
    who = groups.mention(chat_id)
    if who == "anyone" or (owner and row["sender_id"] == owner):
        return True
    return who == "staff" and _is_staff(row, bot)


def trigger(row, chat_id, bot, owner, odo_ids):
    """这条为什么该 Odo 接：(kind, 登记表里的规则或 None)；不该接返回 (None, None)"""
    if silentgroup.on(chat_id):   # 默认不说话的群：主人 @Odo、引用 Odo 的直接回；别人只看当条有没有 @Odo，引用、接着说、别家机器人都不接
        if silentgroup.free(row, odo_ids):   # 限时放开
            return silentgroup.free(row, odo_ids), None
        called = silentgroup.owner_called(row)
        if called:
            return called, None
        if row["sender_type"] != "user" or not bot or bot not in _mention_ids(row):
            return None, None
        return "mention_confirm", None
    if row["sender_type"] in ("app", "bot") and not store.is_odo(row):
        kind, rule = _bot_rule(row, chat_id, owner)   # 别家机器人（系统通知）：写了 from_app 的规则
        if kind:
            return kind, rule
        return _bot_calls(row, chat_id, bot), None
    if row["sender_type"] != "user":
        return None, None
    ids = _mention_ids(row)
    if bot and bot in ids and _may_call(row, chat_id, bot, owner):
        return "mention_odo", None
    if row["parent_id"] and row["parent_id"] in odo_ids:
        return "reply_odo", None  # Odo 在群里说的话有人接着回，往下办
    if not row["parent_id"] and _follows_odo(row, chat_id, odo_ids):
        return "follow_odo", None
    if owner and row["sender_id"] == owner:
        return None, None  # 主人自己发的，没 @Odo 就是他在跟别人说话
    text = said_of(row) or ""
    for r in groups.rules(chat_id):
        if groups.hit(r, row, text, ids, owner, _parent(row)):
            return r["id"], r
    if groups.open_to(row) and not ids - {None} and row["msg_type"] != "sticker":
        return "open_talk", None
    return None, None


def _bot_calls(row, chat_id, bot):
    """别的智能体这条叫没叫 Odo：真的 @了是 bot_mention；不用 @ 的群里话里叫到名字是 bot_named（它写「Odo，小禾想问下……」，@ 的却是小禾）。
    只认谁 @ 都接的群（外部群里对方公司的机器人、只认主人的测试群都不接）。
    多数智能体回话只引用、不 @，不接就一直等不到它"""
    if not bot or groups.mention(chat_id) != "anyone" or agentdir.busy(groups.plain(said_of(row))):
        return None
    if agentdir.is_line(chat_id):
        return None if row["msg_type"] == "sticker" else "bot_line"
    if bot in _mention_ids(row):
        return "bot_mention"
    if row["parent_id"] and _answers_odo(row, chat_id):
        return "bot_reply"
    return "bot_named" if groups.open_to(row) and silentgroup.names_odo(row) else None


def _answers_odo(row, chat_id):
    """它引用的是 Odo 的话：Odo 拉的小群里哪条都算；别的群里要是 Odo @ 它的那条（闲聊里顺手引用 Odo 的不算）"""
    p = store.db().execute(f"SELECT content, mentions FROM messages WHERE message_id=? AND COALESCE(deleted,0)=0 AND {store.odo_sql()}",
                           (row["parent_id"],)).fetchone()
    if not p or agentdir.is_room(chat_id):
        return bool(p)
    names = store.bot_names()   # 同一个机器人，事件里是 ou_…，补拉的是 cli_…，按名字对
    me = names.get(row["sender_id"])
    called = _mention_ids(p) | set(re.findall(r"ou_\w+", p["content"] or ""))   # 卡片里的 @ 只在正文里
    return any(i == row["sender_id"] or (me and names.get(i) == me) for i in called)


def _bot_rule(row, chat_id, owner):
    text = said_of(row) or ""
    for r in groups.rules(chat_id):
        if r.get("from_app") and groups.hit(r, row, text, _mention_ids(row), owner, _parent(row)):
            return r["id"], r
    return None, None


def _bot_round(c, chat_id, row, bot):
    """别的智能体这条叫 Odo（@了，或不用 @ 的群里叫到名字）是连着的第几次：从群里上一条同事说的话算起（最多往前 24 小时），Odo 已经接过几包它们 @ 的，再加这一次。
    按这条发出时算，不按现在算：超了没接的那条，后来同事说话了也不翻出来补接"""
    t = int(row["create_time"] or 0)
    human = c.execute("""SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
                         AND create_time<?""", (chat_id, t)).fetchone()[0]
    since = max(int(human or 0), t - BOT_ROUNDS_WINDOW * 1000, _asked_ms(c, chat_id, t) if agentdir.is_line(chat_id) else 0)
    taken = c.execute(f"""SELECT m.* FROM typing t JOIN messages m ON m.message_id=t.message_id
                          WHERE t.chat_id=? AND t.owner IS NOT NULL AND {_UNSEEN_SQL} AND COALESCE(t.flow,'')<>?
                          AND m.sender_type IN ('app','bot') AND m.create_time>? AND m.create_time<?""",
                      (chat_id, DISCOVER_FLOW, since, t)).fetchall()
    return 1 + sum(1 for m in taken if _bot_calls(m, chat_id, bot) and not store.is_odo(m))


def _asked_ms(c, chat_id, before):
    """只有 Odo 和它的群里没有同事说话，来回次数从 Odo 上一次带着事来问算起：办这件事的那轮（私聊、在办……）发的才算，
    被它叫起来的这个群自己那轮接着回的不算，不然两边能一直聊下去"""
    from . import runs
    runs.db()
    r = c.execute("""SELECT MAX(s.sent_at) FROM sends s LEFT JOIN agent_runs a ON a.id=s.run_id
                     WHERE s.chat_id=? AND s.error IS NULL AND s.message_id IS NOT NULL AND COALESCE(s.msg_type,'')<>'recall'
                     AND s.sent_at*1000<? AND COALESCE(a.chat_id,'')<>?""", (chat_id, before, chat_id)).fetchone()
    return int(r[0] or 0) * 1000


def _line_parent(c, row):
    """它没引用、直接说的：当成在回 Odo 最近问它的那条，好对上是哪件在办"""
    r = c.execute(f"""SELECT message_id FROM messages WHERE chat_id=? AND {store.odo_sql()} AND COALESCE(deleted,0)=0 AND create_time<?
                      ORDER BY create_time DESC LIMIT 1""", (row["chat_id"], row["create_time"])).fetchone()
    return r and r[0]


def _follows_odo(row, chat_id, odo_ids):
    """他这条之前（FOLLOW_MIN 分钟内）群里最近一条别人发的是 Odo 回他的（引用 / 带 --reply-to 回他的某条、或 @ 了他）：
    他是在接 Odo 的话。中间夹着他自己连发的不碍事，夹着别人说话的不算（那是在跟别人聊）"""
    sid, t = row["sender_id"], int(row["create_time"] or 0)
    if not sid or not odo_ids:
        return False
    c = store.db()
    for m in c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND create_time<? AND create_time>=?
                          AND message_id<>? AND sender_type IN ('user','app','bot') ORDER BY create_time DESC""",
                       (chat_id, t, t - FOLLOW_MIN * 60000, row["message_id"])):
        if m["sender_type"] == "user" and m["sender_id"] == sid:
            continue
        if m["message_id"] not in odo_ids:
            return False
        if sid in _mention_ids(m):
            return True
        s = c.execute("SELECT reply_to FROM sends WHERE message_id=? AND error IS NULL AND reply_to IS NOT NULL", (m["message_id"],)).fetchone()
        target = m["parent_id"] or (s and s[0])
        return bool(target and c.execute("SELECT 1 FROM messages WHERE message_id=? AND sender_id=?", (target, sid)).fetchone())
    return False


def trigger_kind(row, chat_id, bot, owner, odo_ids):
    return trigger(row, chat_id, bot, owner, odo_ids)[0]


def _taken(c, chat_id, row, odo_ids, owner, claims):
    """claims：_claims() 的结果；老调用传的整数（认领到的毫秒）照旧当「比它早的都看过了」"""
    mid, t = row["message_id"], int(row["create_time"] or 0)
    if _covered(claims, t) if isinstance(claims, list) else t <= claims:
        return True
    from .pending import _NOT_OFFHOURS   # 前台的下班提示只说了几点办，事还没办，不算接了
    if c.execute(f"SELECT 1 FROM messages WHERE chat_id=? AND parent_id=? AND {store.odo_sql()} AND {_NOT_OFFHOURS} LIMIT 1",
                 (chat_id, mid, store.OFFHOURS_FLOW)).fetchone():
        return True
    if c.execute("""SELECT 1 FROM sends s LEFT JOIN messages m ON m.message_id=s.message_id
                    WHERE s.chat_id=? AND s.reply_to=? AND s.error IS NULL AND s.message_id IS NOT NULL
                    AND COALESCE(s.msg_type,'')<>'recall' AND COALESCE(s.flow,'')<>? AND COALESCE(m.deleted,0)=0 LIMIT 1""",
                 (chat_id, mid, store.OFFHOURS_FLOW)).fetchone():
        return True  # 带 --reply-to 发的在飞书里不是引用（parent_id 为空），只有发送记录知道回的是哪条；撤回了不算
    if row["sender_id"] and any(not store.run_blind(r["run_id"], t // 1000) for r in c.execute(
            f"""SELECT s.run_id FROM messages m LEFT JOIN sends s ON s.message_id=m.message_id AND s.error IS NULL
               WHERE m.chat_id=? AND {store.odo_sql('m.')} AND m.create_time>? AND COALESCE(m.deleted,0)=0 AND m.mentions LIKE ?
               AND COALESCE(s.flow,'')<>?""",
            (chat_id, t, f'%"{row["sender_id"]}"%', store.OFFHOURS_FLOW)).fetchall()):  # 他这条来之前就开跑的那轮 @ 他，是在回他上一条（11-30）
        return True  # Odo 之后 @ 了他（没引用、直接点名回的）
    # Odo 挂过表情算接了；自动贴的情绪表情（emotions 里 pure=0：他话里带情绪、但在说事）不算——
    # 不然他 @Odo 派活时带了句感叹，自动贴了个抱抱，就被当成回过了，事没人办
    if c.execute("""SELECT 1 FROM msg_reactions r WHERE r.message_id=? AND r.operator_type='app' AND COALESCE(r.deleted,0)=0
                    AND NOT EXISTS (SELECT 1 FROM emotions e WHERE e.message_id=r.message_id AND e.emoji_type=r.emoji_type
                                    AND COALESCE(e.pure,0)=0 AND COALESCE(e.rule,'')<>'manual') LIMIT 1""", (mid,)).fetchone():
        return True
    from . import reactions
    if reactions.answered_by_emoji(mid) or silentgroup.asked(mid):
        return True
    # 主人自己引用回了这条、或没引用直接 @ 了发的人：他接了。他之后说别的事不算（11-25 测试：他 @Odo 之后又 @ 了别的机器人，被当成他自己接了）；
    # 引用着别的消息 @ 他也不算，那是在回那一条（不然同事 @Odo 的那条，会因为主人随后引用她更早的一条说别的事，被当成他接了）。
    # 同一个话题里不引用直接说的，飞书也把 parent_id 填成话题首条，照旧算直接 @
    if owner and row["sender_id"] != owner and c.execute(
            """SELECT 1 FROM messages WHERE chat_id=? AND sender_id=? AND create_time>? AND COALESCE(deleted,0)=0
               AND (parent_id=? OR (mentions LIKE ? AND (COALESCE(parent_id,'')='' OR (parent_id=root_id AND thread_id=?)))) LIMIT 1""",
            (chat_id, owner, t, mid, f'%"{row["sender_id"]}"%', row["thread_id"])).fetchone():
        return True
    return False


def _still_unanswered(c, chat_id, row, now_ms, wait_min):
    """规则带 wait_min 的提问：等够 wait_min 分钟，这期间「该答的人」没接才算没人回。
    该答的人 = 他 @ 的人、他引用的那条的发帖人（多半是这票的运营）；接了 = 这些人之后说过话，或任何人引用回复了这条、@ 了提问的人。
    不能按「群里有人说话」算：热闹的流程群里整天有人贴新单子，别人说话不等于有人在回他。"""
    t = int(row["create_time"] or 0)
    if t > now_ms - wait_min * 60 * 1000:
        return False
    asker = row["sender_id"] or ""
    if c.execute("""SELECT 1 FROM messages WHERE chat_id=? AND sender_type='user' AND sender_id<>? AND create_time>? AND COALESCE(deleted,0)=0
                    AND (parent_id=? OR mentions LIKE ?) LIMIT 1""", (chat_id, asker, t, row["message_id"], f'%"{asker}"%')).fetchone():
        return False
    owners = _mention_ids(row) - {None, asker, _bot_id()}
    if row["parent_id"]:
        p = c.execute("SELECT sender_id FROM messages WHERE message_id=?", (row["parent_id"],)).fetchone()
        if p and p[0] and p[0] != asker:
            owners.add(p[0])
    if owners and c.execute(f"""SELECT 1 FROM messages WHERE chat_id=? AND sender_type='user' AND create_time>? AND COALESCE(deleted,0)=0
                                AND sender_id IN ({','.join('?' * len(owners))}) LIMIT 1""", (chat_id, t, *owners)).fetchone():
        return False
    return True


def _fill_due(c, chat_id, row, text, rule, now_ms, claims):
    """规则带 fill 的帖子（群发帖里有空着没填的编号）：等够 wait_min 分钟，缺的还没人在群里补全才叫。
    不看有没有人引用、@ 过发帖人：有人引用帖子说了别的，不等于空着的补上了。
    等待期间别的包认领过更晚的消息也不算看过：那一包里没有这条。"""
    t, wait = int(row["create_time"] or 0), (rule.get("wait_min") or 0) * 60 * 1000
    if t > now_ms - wait or _covered([x for x in claims if x[1] * 1000 >= t + wait], t):
        return False
    left = set(groups.unfilled(rule["fill"], groups.plain(text)))
    for m in c.execute("""SELECT * FROM messages WHERE chat_id=? AND create_time>? AND COALESCE(deleted,0)=0
                          AND sender_type IN ('user','app','bot')""", (chat_id, t)):
        left -= groups.filled(rule["fill"], groups.plain(text_of(m)))
        if not left:
            return False
    return True


def _claimed_upto(c, chat_id, discover=False):
    """这个群里被会话认领过（挂过 Typing，撤了也算）的最晚那条消息的时间（毫秒）：比它早的都算 Codex 一包看过了。
    没跑成的（UNSEEN）不算。主动发现和群里那一包各算各的：前者只看了那一句，后者没去办那一句。"""
    r = c.execute(f"""SELECT MAX(m.create_time) FROM typing t JOIN messages m ON m.message_id=t.message_id
                      WHERE t.chat_id=? AND t.owner IS NOT NULL AND {_UNSEEN_SQL}
                      AND COALESCE(t.flow,''){'=' if discover else '<>'}?""", (chat_id, DISCOVER_FLOW)).fetchone()
    return int(r[0] or 0)


def _claims(c, chat_id):
    """这个群里群那一包的认领（主动发现的不算）：[(那条消息的毫秒, 开始秒, 撤掉的秒或 None, 是否算没看过)]"""
    return [(int(r[0] or 0), int(r[1] or 0), r[2], (r[3] or "") in UNSEEN or _adopted(r)) for r in c.execute(
        """SELECT m.create_time, t.started_at, t.stopped_at, t.stop_reason, t.run_id, t.message_id
           FROM typing t JOIN messages m ON m.message_id=t.message_id
           WHERE t.chat_id=? AND t.owner IS NOT NULL AND COALESCE(t.flow,'')<>?""", (chat_id, DISCOVER_FLOW))]


def _adopted(r):
    """一轮跑到一半顺手认领、那一轮已经结束的（不是为这条开的轮）：不算看过。Odo 真回应过的（引用回、表情、@他）
    _taken 另有判断，照样算接了；没回应的就再列出来，下一包接。跑着的时候照旧算认领，免得两包抢同一条。
    不然：同事 @Odo 答了 Odo 问的话，先开跑的那包顺手静默认领、结束没回；并行那包用了他的答复、关了在办，也没回。
    两包都以为对方会回，他那条就一直算有人管。私聊也是这样判的（pending._claimed_ever）。"""
    if r[2] is None or not r[4]:
        return False
    run = store._run_row(r[4])
    return bool(run) and run["message_id"] != r[5]


def _covered(claims, t):
    """t 这条有没有被哪一包看过。同一个群最多两包并行（主人 12-02）：第二包开跑时第一包还在跑，第一包认领到的那些不在第二包里——
    所以一包算看过了 t，要它认领的那条不早于 t，而且它开跑时没有一包「没跑成、也认领到 t 之后」的还在跑。
    不然第一包模型忙没跑成、第二包跑完了，第一包那几条就再也不列了。"""
    for tc, sc, _, unseen in claims:
        if unseen or tc < t:
            continue
        if not any(ud and td >= t and sd < sc and (xd is None or xd > sc) for td, sd, xd, ud in claims):
            return True
    return False


def _active_claims(c, chat_id, now):
    return [r[0] for r in c.execute("""SELECT owner FROM typing WHERE chat_id=? AND stopped_at IS NULL AND owner IS NOT NULL AND expires_at>?
                                       AND COALESCE(flow,'')<>?""", (chat_id, now, DISCOVER_FLOW))]


def _active_claim(c, chat_id, now):
    r = _active_claims(c, chat_id, now)
    return r[0] if r else None


PARALLEL = 2          # 同一个群最多同时跑几包
CODEX_OWNER = "codex"


def _blocked(c, chat_id, now, takeover):
    """这个群现在不再列新包：别的会话（Claude 等）在这个群里办；Codex 已经有 PARALLEL 包在跑；接管的会话一次一包"""
    owners = _active_claims(c, chat_id, now)
    if not owners:
        return False
    if takeover or any(o != CODEX_OWNER for o in owners):
        return True
    return len(owners) >= PARALLEL


def _speaker(row):
    """群里这条是谁说的：Odo、同事的名字、「阿宁（机器人）」"""
    if store.is_odo(row):
        return "Odo"
    if row["sender_type"] in ("app", "bot"):  # 系统通知这种登记在 groups.json 的 bots，照登记的名字
        return (groups.get(row["chat_id"]).get("bots") or {}).get(row["sender_id"]) or store.bot_label(row["sender_id"])
    return _who(row["sender_id"])


def _who(sender_id, cache={}):
    if sender_id not in cache:
        u = store.user(sender_id) if sender_id else None
        cache[sender_id] = (u and u["name"]) or sender_id or "?"
    return cache[sender_id]


def _window_ms(now, window=GROUP_WINDOW):
    """往回看到哪：至少 window；上班时间里还要看到上次下班——下班后来的留到早上回，代回进程停了半天也不漏（主人 12-01）"""
    from . import workhours
    off = workhours.last_off_start(datetime.datetime.fromtimestamp(now, _BJ))
    return int(min(now - window, off.timestamp())) * 1000


def _too_old(r, row, now_ms):
    """下班后来的从第二天上班算起，不然留到早上就过期了"""
    from . import workhours
    if not r or not r.get("max_age_min"):
        return False
    t = workhours.next_work_start(datetime.datetime.fromtimestamp(int(row["create_time"] or 0) / 1000, _BJ)).timestamp()
    return now_ms > (t + r["max_age_min"] * 60) * 1000


def _recalled_sources(c, cid, now_ms, window_ms, claims):
    """Odo 引用回复（或 --reply-to 回）过的那条被撤回了，Odo 那条还挂着（主人 12-08：同事撤回重发了一条，
    Odo 回的话还引用着「此消息已撤回」）。只看 24 小时内发的、窗口内撤回的；撤回后已有一包开跑看过的不再列。
    返回 (行, 撤回的毫秒)：行是 Odo 那条，sender_id 换成撤回那条的发帖人"""
    out = []
    for r in c.execute(f"""SELECT o.*, src.sender_id AS src_sender, src.recalled_at AS src_recalled, src.message_id AS src_id
                          FROM messages o JOIN messages src ON src.message_id=COALESCE(o.parent_id,
                               (SELECT s.reply_to FROM sends s WHERE s.message_id=o.message_id AND s.error IS NULL AND s.reply_to IS NOT NULL LIMIT 1))
                          WHERE o.chat_id=? AND {store.odo_sql('o.')} AND COALESCE(o.deleted,0)=0 AND o.create_time>=?
                            AND src.sender_type='user' AND COALESCE(src.deleted,0)=1 AND COALESCE(src.recalled_at,0)>=?
                            AND COALESCE(src.recalled_at,0)<=? AND o.msg_type IN ('text','post')
                            AND EXISTS(SELECT 1 FROM sends s WHERE s.message_id=o.message_id AND s.error IS NULL)
                          ORDER BY o.create_time""", (cid, now_ms - EDIT_WINDOW * 1000, window_ms, now_ms - RECALL_SETTLE * 1000)):
        rec = int(r["src_recalled"])
        if int(r["update_time"] or 0) > rec or c.execute(
                "SELECT 1 FROM sends WHERE message_id=? AND error IS NULL AND sent_at*1000>? LIMIT 1", (r["message_id"], rec)).fetchone():
            continue  # 撤回之后 Odo 已经改过这条
        if any(not unseen and tc >= int(r["create_time"] or 0) and sc * 1000 >= rec for tc, sc, _, unseen in claims):
            continue  # 撤回之后开跑的一包看过了
        row = dict(r)
        row.update(sender_id=r["src_sender"], sender_type="user", parent_id=r["src_id"])
        out.append((row, rec))
    return out


def _odo_before_ms(c, cid, t):
    """t 这条之前 Odo 在群里最后一次说话（毫秒）；前台的下班提示不算，不然后来的人都成了「正聊着」"""
    from .pending import _NOT_OFFHOURS
    return int(c.execute(f"""SELECT MAX(create_time) FROM messages WHERE chat_id=? AND {store.odo_sql()} AND COALESCE(deleted,0)=0
                             AND create_time<? AND {_NOT_OFFHOURS}""", (cid, t, store.OFFHOURS_FLOW)).fetchone()[0] or 0)


def waiting_mention(chat_id, message_id):
    """这条是不是群里直接 @Odo、还没人接的：是就返回它之前 Odo 最后一次说话的毫秒（没有是 0），不是返回 None（前台发下班提示前看）"""
    from . import people
    c = store.db()
    row = c.execute("SELECT * FROM messages WHERE message_id=? AND chat_id=? AND COALESCE(deleted,0)=0", (message_id, chat_id)).fetchone()
    if not row:
        return None
    owner, odo_ids = people.owner_open_id(), _odo_message_ids(c, chat_id)
    if trigger_kind(row, chat_id, _bot_id(), owner, odo_ids) != "mention_odo" or _taken(c, chat_id, row, odo_ids, owner, _claims(c, chat_id)):
        return None
    return _odo_before_ms(c, chat_id, int(row["create_time"] or 0))


def _wants_now(c, cid, hits):
    """在回前台的下班提示（「急的话说一声，我加班帮你弄」）：被提示的那个人接着对 Odo 说的、或谁引用那句回的，没说不急就当场办"""
    from . import workhours
    from .pending import _offhours_notice
    t = int(hits[-1][0]["create_time"] or 0)
    off = workhours.last_off_start(datetime.datetime.fromtimestamp(t / 1000, _BJ))
    n = _offhours_notice(c, cid, t + 1, int(off.timestamp()) * 1000)
    if not n:
        return False
    asker = c.execute("SELECT sender_id FROM messages WHERE message_id=?", (n["reply_to"],)).fetchone()
    said = [groups.plain(text) for r, kind, text, _ in hits
            if int(r["create_time"] or 0) > n["sent_at"] * 1000 and (r["parent_id"] == n["message_id"] or (
                kind in ("mention_odo", "reply_odo", "follow_odo") and asker and r["sender_id"] == asker[0]))]
    return bool(said) and not workhours.says_not_urgent(said)


_MARK = re.compile(r"\[(?:图片|视频)\]|\[(?:附件|文件夹)\][^\n]*|" + re.escape(NAME) + r"|[\s,，:：]+", re.I)


def _said(row):
    """这条里有没有他自己说的话：只 @、只喊一声 Odo、只发图片 / 文件 / 转发的聊天，都算还没说"""
    if row["msg_type"] == "audio":
        return True
    return row["msg_type"] in ("text", "post") and bool(_MARK.sub("", groups.plain(text_of(row))))


def _waits(rows, hits, settle=None):
    """{找 Odo 的人: (他最后一条的毫秒, 等他停几秒)}。从他叫 Odo 那条看起，说过话的等 GROUP_SETTLE，还没说的、智能体发的等 GROUP_SETTLE_UNSAID；
    给了 settle 就一律按它"""
    out = {}
    for sid in {h[0]["sender_id"] for h in hits}:
        called = [h[0] for h in hits if h[0]["sender_id"] == sid]
        since = min(int(r["create_time"] or 0) for r in called)
        mine = [r for r in rows if r["sender_type"] in ("user", "app", "bot") and r["sender_id"] == sid]
        said = all(r["sender_type"] == "user" for r in called) and any(
            _said(r) for r in called + [r for r in mine if int(r["create_time"] or 0) >= since])
        out[sid] = (max([int(r["create_time"] or 0) for r in mine] or [0]),
                    settle if settle is not None else GROUP_SETTLE if said else GROUP_SETTLE_UNSAID)
    return out


def _due(c, cid, hits, owner, settle):
    """几点接：主人发的、上班时间来的，说完就接；下班后来的留到早上，急的、正聊着的照接（workhours.reply_due）。
    午休里直接 @Odo 的（前台会说一声）、不用 @ 也看的，留到午休结束；这一包里有固定任务、流程的不等"""
    from . import workhours
    last = hits[-1][0]
    t = int(last["create_time"] or 0)
    at = datetime.datetime.fromtimestamp(t / 1000, _BJ)
    working = workhours.in_work_hours(at)
    lunch = workhours.in_lunch(at) and any(h[1] in ("mention_odo", "open_talk", *BOT_KINDS) and h[1] != "bot_line" for h in hits) and not any(h[3] for h in hits)
    if any(owner and h[0]["sender_id"] == owner for h in hits) or (working and not lunch):
        return t + settle * 1000
    due, why = workhours.reply_due(t, last["message_id"], [groups.plain(h[2]) for h in hits], _odo_before_ms(c, cid, t),
                                   wants_now=_wants_now(c, cid, hits))
    return t + settle * 1000 if working and why != "lunch" else due


def _rows(c, cid, now, window):
    return c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND create_time>=?
                        ORDER BY create_time""", (cid, _window_ms(now, window))).fetchall()


def _recent(c, cid, context):
    rows = c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type IN ('user','app','bot')
                        ORDER BY create_time DESC LIMIT ?""", (cid, context)).fetchall()[::-1]
    return [{"who": _speaker(r), "at": _bj_at(r["create_time"]),
             "message_id": r["message_id"], "text": text_of(r), "shown": shown_of(r)} for r in rows]


def _bj_at(ms):
    from .pending import _bj
    return _bj(ms)


def _new(c, hits):
    hits = [(({**dict(r), "parent_id": _line_parent(c, r)} if kind == "bot_line" and not r["parent_id"] else r), kind, text, rule) for r, kind, text, rule in hits]
    return [{"message_id": r["message_id"], "at": _bj_at(r["create_time"]), "kind": kind, "label": (rule or {}).get("label") or BUILTIN_LABEL.get(kind),
             "duty": (rule or {}).get("duty"), "sop": (rule or {}).get("sop"), "from": _speaker(r),
             "open_id": r["sender_id"], "text": text, "shown": shown_of(r), "msg_type": r["msg_type"], "parent_id": r["parent_id"],
             "replies_to_flow": _flow_of(c, r["parent_id"]), "parent_ms": _time_of(c, r["parent_id"]),
             **({"bot_round": [_bot_round(c, r["chat_id"], r, _bot_id()), BOT_ROUNDS]} if kind in BOT_KINDS else {})} for r, kind, text, rule in hits]


def _time_of(c, message_id):
    r = message_id and c.execute("SELECT create_time FROM messages WHERE message_id=?", (message_id,)).fetchone()
    return int(r[0] or 0) if r else None


def group_pending(now=None, window=GROUP_WINDOW, settle=None, context=GROUP_CONTEXT, takeover=None):
    """takeover：同 pending()——不给就是 Codex 该接的（被接管的群不算）；给了会话名就只列它接管的群"""
    from . import people, reactions, systems
    from .pending import takeover_owner
    now = int(now or time.time())
    now_ms = now * 1000
    bot, owner = _bot_id(), people.owner_open_id()
    c = store.db()
    out = []
    for ch in c.execute("SELECT chat_id, name FROM chats WHERE COALESCE(chat_mode,'group')!='p2p'").fetchall():
        cid = ch["chat_id"]
        if takeover_owner(cid, now) != takeover:  # 群被接管了 Codex 不接
            continue
        rows = _rows(c, cid, now, window)
        if _blocked(c, cid, now, takeover):
            continue
        claims = _claims(c, cid)
        recalled = [] if silentgroup.on(cid) else _recalled_sources(c, cid, now_ms, _window_ms(now, window), claims)
        if not rows and not recalled:
            continue
        odo_ids = _odo_message_ids(c, cid)
        hits = []
        for r in rows:
            kind, rule = trigger(r, cid, bot, owner, odo_ids)
            if not kind or (rule and rule["type"] == "discover"):
                continue
            if kind in BOT_KINDS and _bot_round(c, cid, r, bot) > BOT_ROUNDS:
                continue
            text = text_of(r)
            if not rule and reactions.is_pure_emotion(groups.plain(text)):
                continue
            if _too_old(rule, r, now_ms):
                continue
            if rule and rule.get("fill"):
                if _fill_due(c, cid, r, text, rule, now_ms, claims):
                    hits.append((r, kind, text, rule))
                continue
            if _taken(c, cid, r, odo_ids, owner, claims):
                continue
            if rule and rule.get("wait_min") and not _still_unanswered(c, cid, r, now_ms, rule["wait_min"]):
                continue
            hits.append((r, kind, text, rule))
        for row, _ in recalled:
            hits.append((row, "source_recalled", text_of(row), None))
        hits.sort(key=lambda h: int(h[0]["create_time"] or 0))
        if not hits:
            continue
        waits = _waits(rows, hits, settle)
        if any(at > now_ms - sec * 1000 for at, sec in waits.values()):
            continue  # 找 Odo 的人还在连发，等他说完（只看他们，热闹的群里别人一直在说话也不耽误，11-25）
        last = hits[-1][0]
        out.append({
            "chat_id": cid, "chat_mode": "group", "group_name": ch["name"] or cid, "name": ch["name"] or cid, "reason": "group",
            "duty": groups.duties(cid) or None, "system": systems.by_group(cid), "open_id": last["sender_id"],
            "last_message_id": last["message_id"], "last_at": _bj_at(last["create_time"]),
            "waiting_sec": now - int(hits[0][0]["create_time"] or 0) // 1000, "due_ms": _due(c, cid, hits, owner, waits[last["sender_id"]][1]),
            "new": _new(c, hits), "recent": _recent(c, cid, context), "running": len(_active_claims(c, cid, now)),
            **({"speak": "confirm"} if silentgroup.on(cid) else {}),
            **({"free_until": _bj_at(silentgroup.free_window(cid)[1])} if silentgroup.free_window(cid) else {}),
        })
    from . import quotes
    quotes.annotate(out, now)   # 引用了哪条、那条记在哪件在办里（只当线索，quotes.py）
    return out


def discover_pending(now=None, window=GROUP_WINDOW, settle=GROUP_SETTLE_UNSAID, context=GROUP_CONTEXT):
    """主动发现（主人 12-01）：群里有人派活给某个运营、正好是 Odo 会办的，在她私聊里办。一个群一个人一条，chat_id 是她的私聊，
    所以和她的私聊代回是同一条 Codex 对话、不会同时跑；她的私聊被接管了就不管。"""
    from . import people
    from .pending import _scope, takeover_owner
    now = int(now or time.time())
    now_ms = now * 1000
    bot, owner = _bot_id(), people.owner_open_id()
    c = store.db()
    out = []
    for cid, g in groups.all_groups().items():
        if not any(r["type"] == "discover" for r in groups.rules(cid)) or takeover_owner(cid, now):
            continue
        odo_ids, claimed_ms = _odo_message_ids(c, cid), _claimed_upto(c, cid, discover=True)
        by_dm = {}
        for r in _rows(c, cid, now, window):
            kind, rule = trigger(r, cid, bot, owner, odo_ids)
            t = int(r["create_time"] or 0)
            if rule and rule["type"] == "discover" and t > claimed_ms and not _too_old(rule, r, now_ms):
                by_dm.setdefault(rule["dm"], []).append((r, kind, text_of(r), rule))
        for dm, hits in by_dm.items():
            last = hits[-1][0]
            if int(last["create_time"] or 0) > now_ms - settle * 1000:
                continue
            p2p = c.execute("SELECT chat_id FROM chats WHERE peer_open_id=? AND chat_mode='p2p'", (dm,)).fetchone()
            if not p2p or takeover_owner(p2p[0], now):
                continue
            if c.execute("SELECT 1 FROM typing WHERE message_id=? AND stopped_at IS NULL AND owner IS NOT NULL AND expires_at>?",
                         (last["message_id"], now)).fetchone():
                continue
            as_reason, pf, sysk = _scope(p2p[0], dm, last, now)
            out.append({
                "chat_id": p2p[0], "group_id": cid, "group_name": g.get("name") or cid, "name": _who(dm), "reason": "discover",
                "as_reason": as_reason, "system": sysk, "open_id": dm, "function": pf.get("function"), "tier": pf.get("tier"),
                "last_message_id": last["message_id"], "last_at": _bj_at(last["create_time"]),
                "waiting_sec": now - int(hits[0][0]["create_time"] or 0) // 1000, "due_ms": _due(c, cid, hits, owner, settle),
                "new": _new(c, hits), "recent": _recent(c, cid, context), "dm_recent": _recent(c, p2p[0], 10),
            })
    return out


def blocked_group(run_id):
    """这一轮是主动发现：它是从哪个群看来的，那个群里不许说话（主人 12-01）。不是就返回 None"""
    if not run_id:
        return None
    from . import runs
    r = runs.db().execute("SELECT message_id FROM agent_runs WHERE id=? AND trigger='message:discover'", (run_id,)).fetchone()
    m = r and store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (r["message_id"],)).fetchone()
    return m["chat_id"] if m else None


def _flow_of(c, message_id):
    if not message_id:
        return None
    r = c.execute("SELECT flow FROM sends WHERE message_id=? LIMIT 1", (message_id,)).fetchone()
    return r[0] if r else None


def enabled():
    return os.environ.get("ODO_GROUP_PENDING", "1") != "0"
