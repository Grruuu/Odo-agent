"""Odo 在处理别人消息时，在那条消息下挂飞书的 Typing 表情，回复发出去后撤掉。

    from odo import thinking
    with thinking("om_xxx", flow="crm.sample_resend"):   # 出错退出也会撤
        ...
        send_card(..., reply_to="om_xxx")

- 统一发送成功后，自动撤掉这个会话里所有还挂着的 Typing（reply_to 指定的那条一定撤）。
- 超过 timeout（默认 300 秒，环境变量 ODO_TYPING_TIMEOUT）还没回复也撤；serve 每 20 秒清理一次，
  启动时先清理一遍，所以进程重启后也能撤。
- 同一条消息挂着时不重复挂。reaction_id 记在 store 的 typing 表里，跨进程都能撤。

情绪表情：对方情绪明显时（哈哈、谢谢、急…）回一个表情，挂上不撤，一条消息最多一个，拿不准不挂。
纯情绪消息（「哈哈哈谢谢」）表情就是回复：不挂 Typing，流程也不再回文字（answered_by_emoji）。

答完收尾：对方把 Odo 的提问答完了、流程也不用再问这个人时，回一个 OK 表情代替文字，Typing 一并撤掉。
    ack("om_xxx")   # 然后流程去找下一个人
办完收尾：对方让 Odo 办的事办完了，在他那条消息上回 DONE，不再发「已更新」这类文字。
    done("om_xxx")
    emotion_for("哈哈哈笑死")  -> ("LAUGH", "笑")
    react_emotion("om_xxx", text)
"""
import contextlib
import hashlib
import logging
import os
import re
import threading
import time

from . import emojipick, emotion, store
from .emojipick import FAMILIES
from .feishu import FeishuError, client

log = logging.getLogger("odo.reactions")
EMOJI = "Typing"  # 默认的处理中表情

# 处理中表情按情况换着挂。
# 每组随机挑一个，同一个会话不连着用同一个。别放情绪表情里用到的（OnIt、LAUGH…），会撞上挂上不撤的那个。
THINKING_POOLS = {
    "read": ["StatusReading", "SMART"],                           # 找资料、看文档
    "act": ["STRIVE", "MeMeMe", "Typing"],                         # 动手办：发货、改表、建单
    "check": ["Typing", "HEADSET"],                                # 查单、查进度、查库存（GLANCE 12-10 起归跟表情「看」）
    "think": ["THINKING", "StatusFlashOfInspiration"],             # 出主意、怎么办、为什么
    "quick": ["OneSecond", "Typing"],                              # 简单问答、回应（Get 留给常驻 ack，避免撞上）
}
THINKING_EMOJIS = {e for pool in THINKING_POOLS.values() for e in pool} | {EMOJI}
KIND_RULES = [  # 按顺序匹配，命中第一条
    ("read", r"资料|文档|立项|MRD|PRD|需求|调研|知识|评审|手册|说明书|规则是"),
    ("act", r"发货|重发|补寄|再寄|配货|取号|提交|改表|回填|建单|拆单|帮我(发|寄|改|建|弄|填|催)|安排"),
    ("check", r"XSDS|KOLC|HZ-|FH-|运单|单号|物流|快递|库存|进度|到哪|查一?下|状态|签收|审批|批了|发了吗|到了吗"),
    ("think", r"怎么|为什么|为啥|建议|想法|觉得|思路|如何|能不能|可不可以|是不是|哪个好|选哪"),
]


def thinking_kind(text):
    t = text or ""
    for kind, pat in KIND_RULES:
        if re.search(pat, t, re.I):
            return kind
    return "quick"


def pick_thinking_emoji(chat_id=None, text=None, kind=None, rng=None):
    import random
    pool = THINKING_POOLS.get(kind or thinking_kind(text)) or [EMOJI]
    last = None
    if chat_id:
        r = store.db().execute("SELECT emoji FROM typing WHERE chat_id=? AND emoji IS NOT NULL ORDER BY started_at DESC LIMIT 1",
                               (chat_id,)).fetchone()
        last = r[0] if r else None
    choices = [e for e in pool if e != last] or pool
    return (rng or random).choice(choices)


def _message_text(message_id):
    r = store.db().execute("SELECT msg_type, content FROM messages WHERE message_id=?", (message_id,)).fetchone()
    return message_text(r[0], r[1]) if r else ""
TIMEOUT = int(os.environ.get("ODO_TYPING_TIMEOUT") or 300)
MAX_ATTEMPTS = 5          # 撤表情失败时由清理任务重试的次数
SWEEP_INTERVAL = 20


def _chat_of(message_id):
    r = store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (message_id,)).fetchone()
    if r:
        return r[0]
    try:
        return client().get_message(message_id).get("chat_id")
    except FeishuError:
        return None


class Claimed(RuntimeError):
    """这条消息另一个会话已经在处理（挂着它的 Typing）"""

    def __init__(self, message_id, owner, started_at):
        import datetime
        at = datetime.datetime.fromtimestamp(started_at or 0, datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M:%S")
        super().__init__(f"没挂：这条（{message_id}）另一个会话（{owner}）北京时间 {at} 起已经在处理了，归它回，你这边别再回。"
                         f"确实要接手，先跟那个会话说好，再用 ODO_OWNER={owner} 以它的名义继续。")
        self.message_id, self.owner = message_id, owner


def start(message_id, chat_id=None, flow=None, timeout=None, emoji=None, kind=None, silent=False):
    """挂 Typing。已经挂着就不再挂，返回 None；挂上返回 reaction_id。

    silent=True 只认领、不挂表情：
    别的会话照样看得到认领（typing 表里有行、带 owner），对方在飞书里看不到任何表情。
    之后同一个会话再不带 silent 调一次，就在这行上补挂表情（活要办很久时）。

    挂 Typing 就是认领这条（主人 11-24：两个会话各回了同一个人一遍）：别的会话挂着、还没撤的，抛 Claimed。
    同一个会话、或分不清是谁（owner 为空）的，照旧返回 None。"""
    from . import owner as _owner, silentgroup
    me = _owner.current()
    t = store.now()
    silent = silent or not silentgroup.may_react(message_id)   # 默认不说话的群：只认领，不亮表情
    with store.tx() as c:
        row = c.execute("SELECT stopped_at, owner, started_at, expires_at, reaction_id, emoji FROM typing WHERE message_id=?",
                        (message_id,)).fetchone()
        upgrade = False
        if row and row[0] is None:
            owner_chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
            if me and row[1] and row[1] != me and (row[3] or 0) > t and not (owner_chat and chat_id == owner_chat):
                raise Claimed(message_id, row[1], row[2])
            if silent or row[4] or row[5] or (row[1] and me and row[1] != me):
                return None
            upgrade = True  # 自己静默认领的，现在要亮出表情
        if not upgrade:
            c.execute("""INSERT OR REPLACE INTO typing(message_id, chat_id, reaction_id, flow, started_at, expires_at,
                           stopped_at, stop_reason, attempts, error, owner, emoji, run_id) VALUES(?,?,NULL,?,?,?,NULL,NULL,0,NULL,?,NULL,?)""",
                      (message_id, chat_id or _chat_of_local(message_id), flow, t, t + (timeout or TIMEOUT), me, store.current_run()))
    if silent:
        return None
    if not emoji:
        emoji = pick_thinking_emoji(chat_id or _chat_of_local(message_id), _message_text(message_id), kind)
    store.db().execute("UPDATE typing SET emoji=? WHERE message_id=? AND stopped_at IS NULL", (emoji, message_id))
    try:
        rid = client().add_reaction(message_id, emoji)
    except Exception:
        if upgrade:  # 补挂失败：认领还在，只是没表情
            store.db().execute("UPDATE typing SET emoji=NULL WHERE message_id=? AND reaction_id IS NULL", (message_id,))
        else:
            store.db().execute("DELETE FROM typing WHERE message_id=? AND reaction_id IS NULL", (message_id,))
        raise
    store.set_reaction(message_id, emoji, "app", client().app_id)
    cur = store.db().execute("UPDATE typing SET reaction_id=? WHERE message_id=? AND stopped_at IS NULL",
                             (rid, message_id))
    if cur.rowcount == 0:  # 挂表情的这一会儿已经回复了
        _remove(message_id, rid)
        store.db().execute("UPDATE typing SET reaction_id=? WHERE message_id=?", (rid, message_id))
    if not chat_id:
        cid = _chat_of(message_id)
        if cid:
            store.db().execute("UPDATE typing SET chat_id=? WHERE message_id=?", (cid, message_id))
    return rid


def _chat_of_local(message_id):
    r = store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (message_id,)).fetchone()
    return r[0] if r else None


def _remove(message_id, reaction_id):
    r = store.db().execute("SELECT emoji FROM typing WHERE message_id=?", (message_id,)).fetchone()
    emoji = (r[0] if r else None) or EMOJI
    try:
        client().remove_reaction(message_id, reaction_id)
    except FeishuError as e:
        # 已经被撤掉 / 消息已撤回：当作撤掉了
        if e.code not in (231003, 231004, 230011, 404):
            raise
    store.set_reaction(message_id, emoji, "app", client().app_id, deleted=True)


def stop(message_id, reason="replied"):
    """撤 Typing。之前没挂返回 False。撤失败时交给清理任务重试。"""
    with store.tx() as c:
        row = c.execute("SELECT reaction_id, attempts FROM typing WHERE message_id=? AND stopped_at IS NULL",
                        (message_id,)).fetchone()
        if not row:
            return False
        c.execute("UPDATE typing SET stopped_at=?, stop_reason=? WHERE message_id=?",
                  (store.now(), reason, message_id))
    rid, attempts = row
    if not rid:
        return True  # 还没挂上；start 那边看到已停会自己撤
    try:
        _remove(message_id, rid)
    except Exception as e:
        attempts += 1
        if attempts < MAX_ATTEMPTS:
            store.db().execute("""UPDATE typing SET stopped_at=NULL, expires_at=?, attempts=?, error=?
                                  WHERE message_id=?""", (store.now(), attempts, str(e), message_id))
        else:
            store.db().execute("UPDATE typing SET attempts=?, error=? WHERE message_id=?",
                               (attempts, str(e), message_id))
        log.warning("撤 Typing 失败 %s: %s", message_id, e)
    return True


CLAIM_FLOW = "codex.reply"   # 代回进程的静默认领（codexreply.handle）：它跑完自己撤，并且要写明跑没跑成


def stop_chat(chat_id, reason="replied", keep_claims=False):
    """keep_claims：代回进程的静默认领不撤。群里最多两包并行（主人 12-02）：一包发了话就把另一包的认领也撤成「回过了」，
    那一包要是模型忙没跑成，记不上 busy，它那几条就再也不列了"""
    extra = " AND NOT (reaction_id IS NULL AND emoji IS NULL AND COALESCE(flow,'')=?)" if keep_claims else ""
    ids = [r[0] for r in store.db().execute(
        "SELECT message_id FROM typing WHERE chat_id=? AND stopped_at IS NULL" + extra, (chat_id, *([CLAIM_FLOW] if keep_claims else [])))]
    for mid in ids:
        stop(mid, reason)
    return ids


def after_send(chat_id, reply_to=None):
    """统一发送成功后调用：撤 reply_to 那条和这个会话里所有挂着的 Typing。不影响发送结果。"""
    try:
        if reply_to:
            stop(reply_to, "replied")
        if chat_id:
            stop_chat(chat_id, "replied", keep_claims=True)
    except Exception as e:
        log.warning("发送后撤 Typing 失败: %s", e)


def sweep():
    """撤掉超时的 Typing（包括之前撤失败要重试的）。"""
    ids = [r[0] for r in store.db().execute(
        "SELECT message_id FROM typing WHERE stopped_at IS NULL AND expires_at<=?", (store.now(),))]
    for mid in ids:
        try:
            stop(mid, "timeout")
        except Exception as e:
            log.warning("清理 Typing 失败 %s: %s", mid, e)
    return ids


def sweep_loop():
    while True:
        try:
            sweep()
        except Exception:
            log.exception("清理 Typing 失败")
        time.sleep(SWEEP_INTERVAL)


def active():
    return [dict(r) for r in store.db().execute("SELECT * FROM typing WHERE stopped_at IS NULL")]


@contextlib.contextmanager
def thinking(message_id, chat_id=None, flow=None, timeout=None):
    """处理期间挂 Typing；退出时（包括出错）撤掉。挂表情失败不影响处理。"""
    try:
        start(message_id, chat_id, flow, timeout)
    except Exception as e:
        log.warning("挂 Typing 失败 %s: %s", message_id, e)
    ok = False
    try:
        yield
        ok = True
    finally:
        try:
            stop(message_id, "done" if ok else "error")
        except Exception as e:
            log.warning("撤 Typing 失败 %s: %s", message_id, e)


# ---- 什么时候挂 Typing ----
def answers_question(chat_id, message_id, create_time_ms, parent_id=None):
    """这条是不是在回答 Odo 还没得到回答的提问（日常聊天不挂 Typing，只有回答 Odo 的提问、Odo 要据此往下走时才挂）。

    - 引用回复了 Odo 的一条提问；或
    - 这个会话里 Odo 最近发的一条是提问，而且对方在那之后还没说过话（这条是第一句回答）。
    """
    db = store.db()
    if parent_id and db.execute("SELECT 1 FROM sends WHERE message_id=? AND asks=1", (parent_id,)).fetchone():
        return True
    last = db.execute("""SELECT s.message_id, s.asks, COALESCE(m.create_time, s.sent_at*1000) AS t
                         FROM sends s LEFT JOIN messages m ON m.message_id=s.message_id
                         WHERE s.chat_id=? AND s.error IS NULL AND s.message_id IS NOT NULL
                         ORDER BY t DESC LIMIT 1""", (chat_id,)).fetchone()
    if not last or not last["asks"] or last["t"] > create_time_ms:
        return False
    n = db.execute("""SELECT COUNT(*) FROM messages WHERE chat_id=? AND sender_type='user' AND message_id<>?
                      AND create_time>? AND create_time<=?""",
                   (chat_id, message_id, last["t"], create_time_ms)).fetchone()[0]
    return n == 0


# ---- 情绪表情 ----
# 按顺序匹配，命中第一条就用；都不命中不挂。「好的 / 收到」这类不挂（[OK] 同理）。
# 飞书表情在文本里是「[赞]」这样的方括号名，各条把常用的一并认上（只回一个「[赞]」的也要认出来）。
# 英文/数字短词必须加词边界，避免英国邮编 BA2 3QS 命中 3q 等误判（主人 12-01）。
EMOTION_RULES = [
    ("笑", "LAUGH", r"哈{2,}|嘿嘿|嘻嘻|笑死|笑哭|(?<![a-z0-9])(?:h{3,}|xswl|2333|lol)(?![a-z0-9])|😂|🤣|😆|😄|\[(大笑|偷笑|呲牙|憨笑|笑哭|破涕为笑)\]"),
    ("谢", "LOVE", r"谢谢|多谢|感谢|谢啦|谢了|辛苦了|辛苦啦|辛苦你了|(?<![a-z0-9])(?:thx|thanks|thank you|3q)(?![a-z0-9])|🙏|\[(抱拳|合十|双手合十|拜托|感谢|谢谢|送你小红花|玫瑰|送心|致敬)\]"),
    ("爱", "LOVE", r"爱你|么么|❤|♥|😘|🥰|😍|\[(爱心|比心|飞吻|亲亲|红心)\]"),
    ("被夸", "SHY", r"(你|odo)\s*[真好太很也挺]{0,2}(聪明|厉害|棒|牛|给力|靠谱|机智|优秀|能干|贴心|可爱|聪慧)|聪明|机智"),
    ("夸", "YouAreTheBest", r"太棒|真棒|好棒|厉害|牛啊|牛逼|太牛|好牛|绝了|优秀|(?<![a-z0-9])(?:nice|awesome|great job)(?![a-z0-9])|👍|👏|\[(赞|点赞|强|鼓掌|666|good|thumbsup)\]"),
    ("好消息", "PARTY", r"搞定了|搞定啦|太好了|太好啦|收齐了|签收了|通过了|发出去啦|发出来了|完美|🎉|🎊|✨|\[(撒花|庆祝|烟花|礼花)\]"),
    ("急", "OnIt", r"(?<!不)(?<!别)(?<!不太)着急|(?<!不)(?<!别)急急|加急|紧急|十万火急|赶紧|尽快|(?<![a-z0-9])(?:asap|urgent)(?![a-z0-9])|速[!！]|快点|催一下"),
    ("加油", "GoGoGo", r"加油|冲鸭|冲啊|💪|\[(奋斗|肌肉|碰拳|加油)\]"),
    ("安慰", "HUG", r"哭死|崩溃|头大|好难|太难了|心累|呜呜|😭|😢|🥺|\[(泣不成声|泪奔|流泪|大哭|委屈|破防|叹气|吐血)\]"),
    # 下面三条是跟同事的表情学的（主人 12-10）：对方夹了这几个，Odo 贴同类的
    ("尴尬", "FACEPALM", r"\[(捂脸|尬笑|呆无辜|汗|冷汗)\]|🤦"),
    ("新月脸", "BLACKFACE", r"\[新月脸\]"),
    ("看", "GLANCE", r"\[看\]"),
]
# 每条规则贴哪一组（emojipick.FAMILIES，跟同事学的）：组里按大家、对方本人的习惯加权挑，避开这个会话最近用过的（主人 12-01、12-10）
RULE_FAMILY = {"笑": "laugh", "谢": "thanks", "爱": "love", "被夸": "shy", "夸": "praise", "好消息": "news",
               "急": "onit", "加油": "cheer", "安慰": "comfort", "尴尬": "oops", "新月脸": "dark", "看": "look"}
EMOTION_POOLS = {rule: FAMILIES[fam] for rule, fam in RULE_FAMILY.items()}
EMOTION_EMOJIS = {e for pool in EMOTION_POOLS.values() for e in pool}
# 这几类往往含业务进展或需要跟进/安抚/温暖回应：先贴表情，但不算「纯情绪已回完」，流程仍照常处理
# 12-18 复盘：把「被夸」移出静默纯情绪——同事真心夸 Odo（「你太棒了」「@Odo 你好棒哦」）应先贴害羞表情并照常回一句暖话，避免显得冷漠
NON_PURE_RULES = {"急", "好消息", "安慰", "尴尬", "新月脸", "看", "被夸"}   # 只回个 [捂脸] [看] 多半是卡住了、让你看上面那条，照常接
_RULES = [(name, emoji, re.compile(p, re.I)) for name, emoji, p in EMOTION_RULES]


def _sender_of(message_id):
    if not message_id:
        return None
    r = store.db().execute("SELECT sender_id FROM messages WHERE message_id=? AND sender_type='user'", (message_id,)).fetchone()
    return r[0] if r else None


def pick_emotion_emoji(rule_name, chat_id=None, rng=None, person=None):
    fam = RULE_FAMILY.get(rule_name)
    return emojipick.pick(fam, chat_id=chat_id, person=person, rng=rng) if fam else None


def emotion_for(text):
    """按规则判断该回什么表情，返回 (主 emoji_type, 规则名)；拿不准返回 None。"""
    t = emotion.bracketed(re.sub(r"@_user_\d+|@_all", "", text or "")).strip()
    if not t or len(t) > 200:  # 长消息多半在说事，不挂
        return None
    for name, emoji, rx in _RULES:
        if rx.search(t):
            return emoji, name
    return None


# 纯情绪消息里除了情绪词，只允许这些语气词 / 称呼 / 标点
_FILLER = re.compile(r"odo|[啊呀呢哦噢喔嗯啦吧哇嘛了的你您大家哈嘿呵真好太很也挺]|[\s\W_]", re.I)
# 12-18 复盘：带第三人称或动作指令的绝不算纯情绪（「好哦，你谢谢他吧」「帮我夸一下」「转告开发」曾被当纯谢吞掉）；
# 用文字真心夸 Odo / 表白（「好爱你，太棒了！」「谢谢你太棒了」）也不静默吞成纯表情，保留纯贴纸（[赞][鼓掌][比心]）和常规「谢谢/哈哈」
_DIRECTIVE_RX = re.compile(r"他|她|它|(?<![a-z])ta(?![a-z])|帮|替|给|转|告诉|问|发|查|办|做|看|回|加|改|删|建|催|夸|表扬|赞赏", re.I)
_VERBAL_PRAISE_RX = re.compile(r"爱你|么么|太棒|真棒|好棒|厉害|牛啊|牛逼|太牛|好牛|绝了|优秀|聪明|机智|给力|靠谱|贴心|可爱")


def is_pure_emotion(text):
    """「哈哈哈谢谢」「辛苦啦～」「[赞]」这类只有情绪、没在说事的消息：表情就是回复，不用再挂 Typing、不用回文字。"""
    hit = emotion_for(text)
    if not hit or hit[1] in NON_PURE_RULES:
        return False
    raw = emotion.bracketed(re.sub(r"@_user_\d+|@_all", "", text or ""))
    no_stickers = re.sub(r"\[[^\]]+\]", "", raw)
    if _DIRECTIVE_RX.search(no_stickers) or _VERBAL_PRAISE_RX.search(no_stickers):
        return False
    t = raw
    for _, _, rx in _RULES:
        t = rx.sub("", t)
    return len(_FILLER.sub("", t)) <= 1


def answered_by_emoji(message_id):
    """这条消息已经用表情回过了（纯情绪消息），流程不要再回。"""
    r = store.db().execute("SELECT pure FROM emotions WHERE message_id=?", (message_id,)).fetchone()
    return bool(r and r[0])


def message_text(msg_type, content):
    from .userauth import _text
    return _text(msg_type, content) if msg_type in ("text", "post") else ""


REACT_DELAY_MIN, REACT_DELAY_MAX = 5, 40   # 秒：自动贴的情绪表情晚这么久（人读到再点，不会 1 秒就贴上）


def react_delay(message_id):
    """自动表情晚几秒贴：按 message_id 定，ODO_REACT_DELAY 可直接指定（测试给 0）。
    以前对方说「哈哈」1 秒内贴上大笑、带「急」的 0 秒贴上「马上办」。"""
    v = os.environ.get("ODO_REACT_DELAY")
    if v is not None:
        return max(0, int(v))
    h = int(hashlib.sha1((message_id or "").encode()).hexdigest(), 16)
    return REACT_DELAY_MIN + h % (REACT_DELAY_MAX - REACT_DELAY_MIN + 1)


def react(message_id, emoji_type, rule="manual", pure=False, delay=0):
    """在消息上挂一个情绪表情（不撤）。这条已经挂过就返回 None。
    停用的表情（emotion.BANNED）换掉再贴。
    delay>0：表里先记下（answered_by_emoji 马上就认，流程不会再回文字），过 delay 秒再真去贴，返回 "later"。"""
    from . import silentgroup
    silentgroup.gate_react(message_id)
    emoji_type = emotion.allowed(emoji_type)
    cur = store.db().execute("INSERT OR IGNORE INTO emotions(message_id, emoji_type, rule, pure, at) VALUES(?,?,?,?,?)",
                             (message_id, emoji_type, rule, 1 if pure else 0, store.now()))
    if cur.rowcount == 0:
        return None
    if delay > 0:
        threading.Thread(target=_react_later, args=(message_id, emoji_type, delay), daemon=True).start()
        return "later"
    return _add(message_id, emoji_type)


def _react_later(message_id, emoji_type, delay):
    time.sleep(delay)
    try:
        _add(message_id, emoji_type)
    except Exception as e:
        log.warning("晚贴情绪表情失败 %s: %s", message_id, e)


def _add(message_id, emoji_type):
    try:
        rid = client().add_reaction(message_id, emoji_type)
    except Exception:
        store.db().execute("DELETE FROM emotions WHERE message_id=? AND reaction_id IS NULL", (message_id,))
        raise
    store.db().execute("UPDATE emotions SET reaction_id=? WHERE message_id=?", (rid, message_id))
    store.set_reaction(message_id, emoji_type, "app", client().app_id)
    return rid


ACK_EMOJI = "OK"
ACK_POOL = FAMILIES["got"]   # 明白啦 / 收到：了解、OK、赞、我看行、致敬
DONE_EMOJI = "DONE"


def pick_ack_emoji(message_id=None, chat_id=None, rng=None):
    """未指定 --emoji 时按语境挑收尾表情：消息本身带明显情绪就贴对应情绪，否则在 ACK_POOL 轮换不连重复。"""
    cid = chat_id or (_chat_of_local(message_id) if message_id else None)
    person = _sender_of(message_id)
    if message_id:
        hit = emotion_for(_message_text(message_id))
        if hit:
            e = pick_emotion_emoji(hit[1], chat_id=cid, rng=rng, person=person)
            if e:
                return e
    return emojipick.pick("got", chat_id=cid, person=person, rng=rng)


def done(message_id, emoji_type=DONE_EMOJI):
    """对方让 Odo 办的事办完了（「麻烦在系统删下这个渠道」）：在他那条消息上回 DONE，撤 Typing，不回文字。

    主人 11-24：Odo 回一句「收到～这就删」接下 → 去办（挂 Typing）→ 办完在对方那条上回 DONE，不再发「已更新」。
    结果里有对方用得上的信息（数字、要他做的事），用 edit_note 把那句「收到」改成结果，不另发一条。
    """
    return ack(message_id, emoji_type or DONE_EMOJI, rule="done")


def ack(message_id, emoji_type=None, rule="ack", rng=None):
    """对方答完了 Odo 的提问、流程不用再追问这个人：回一个表情当「收到」，不再回文字，同时撤掉 Typing。

    不传 emoji_type 时按语境和 ACK_POOL 自动轮换（不连重复）；传了就按指定的贴。
    一条消息最多一个表情：已经挂过情绪表情（比如「好的谢谢」挂了比心）就不再加，那个表情就算收尾。
    之后 answered_by_emoji 为 True，别的流程看到也不会再回文字。返回这条消息上 Odo 挂的表情。
    """
    # 指定了的也在同组里换着用（--emoji THANKS 会换成送心 / 感谢 / 小红花…，DONE 和勾号、耶轮换）
    chosen = (vary(message_id, emoji_type, rng=rng) if emoji_type else None) or pick_ack_emoji(message_id, rng=rng)
    try:
        react(message_id, chosen, rule=rule, pure=True)
    finally:
        stop(message_id, "acked" if rule == "ack" else rule)  # 加表情失败也撤，别让 Typing 一直挂着
    store.db().execute("UPDATE emotions SET pure=1 WHERE message_id=?", (message_id,))
    r = store.db().execute("SELECT emoji_type FROM emotions WHERE message_id=?", (message_id,)).fetchone()
    return r[0] if r else None


def vary(message_id, emoji_type, rng=None):
    """指定的表情在它那一组里换着用（emojipick）：不在任何组的原样返回。"""
    return emojipick.vary(emoji_type, chat_id=_chat_of_local(message_id), person=_sender_of(message_id), rng=rng)


def react_emotion(message_id, text, delay=0, chat_id=None, rng=None):
    """情绪明显就挂表情，返回 emoji_type；否则 None。长连接自动挂的传 delay=react_delay(message_id)。"""
    hit = emotion_for(text)
    if not hit:
        return None
    emoji = pick_emotion_emoji(hit[1], chat_id=chat_id or _chat_of_local(message_id), rng=rng,
                               person=_sender_of(message_id)) or hit[0]
    return emoji if react(message_id, emoji, hit[1], is_pure_emotion(text), delay=delay) else None
