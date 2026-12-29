"""急件：真急的事在办上打个标，系统卡住几步关键动作，不靠模型记得手册。

防的是：提的人说了「尽快」，问出去没人回，下次查看却被推到第二天，也没告诉提的人卡在谁；
或者被问的人说办不了之后，一整天没再找任何人，只在自己查。

急件在办上存一段 JSON（todos.urgent）：
  by      ops（提的人说急、代回标的）/ auto（系统判的）
  reason  为什么急；since 几时标的
  asks      为这件事去问别人（物流、仓库、审批人……）的那几条消息，一人一条，各算各的：
            om / chat / at            问的那条
            answered_at               被问的人之后在那个会话说过话
            urged_at / swap_at        问出去 URGE_MIN 分钟没回叫醒过一次（去加急）、加急后又过 SWAP_MIN 分钟叫醒过一次（问提的人要不要换人）
            旧数据是单条的 ask / ask_chat / ask_at / answered_at / urged_at / swap_at，load 时转成一条 asks
            （同时等几个人的，只盯一条的话，另外几个人从此没人问、也没到点叫醒）
  eod                       哪天的「下班前必报」已经叫醒过

系统卡住的事：
  1. 上班时间下次查看最多隔 CAP_MIN 分钟（cap_next），隔夜的挪到下个上班时段一开门；到点的急件排在最前面先跑
  2. 双边同步：被问的人一说话，马上叫醒这件接着办；问出去没回，到点叫醒去加急、再问提的人要不要换人。
     给提的人只说有结果的（办成、办不成、货齐了要他核）和要他定的（换不换人）；被问的人的中间话（「稍等」「我看看」、
     发个截图）不转告。对提的人仍守「刚主动找过、他没回，一小时内不再找」（codexreply.capped_until），
     只有要他定的（换不换人、系统刚判成急件）记成 TELL，不受这一条限制（急件绕开这一条的话，一个多小时能给人连发好几条进展）
  3. 每个工作日 EOD 之后叫醒一次：没办完就告诉提的人卡在谁、等了多久、明早几点接着
  4. 被问的人没回时不拦别的事（拦过，结果别的事跟着压了几天）。急件靠第 2 条到点加急、问换不换人盯着；
     隔多久说别的事照手册「一次只说一件」
  5. 自动判急（scan）：寄件、发货、付款这类有实物或对外结果的事，问出去一个工作日没回、或者只在自己查一个工作日没找人，就标上
  6. 寄件 SHIP_DAYS 个工作日发出：寄件、发货的在办接手满 SHIP_DAYS 个工作日还没寄出，不管最近一次问人是几时，直接标上
     （不然每换一个人问、计时就从头算）。判之前先问登记的出库探针（OUT_PROBES）：已出库的不判，
     写着「等出库」但查到没出库的照样判
  7. 按拿到地址起算（ADDRESS_CLOCK，默认没有人）：登记在里面的人，寄件从拿到本次收件地址（todo --address-at，带来源）
     起算 SHIP_DAYS 个工作日，以实际出库或承运商揽收（todo --shipped，或盯单自动记）算发出；取号、面单、提交发货、
     等待里写的「等揽收」都不算，NATURAL 也不能把它跳过。离时限还剩 WARN_LEFT 还没发出先叫醒一次（ship_watch）；
     地址时间不知道的叫醒去核实，到点仍按建在办时间判急，但理由写明「没核实」。发出以后签收跟进照旧盯单。别人的寄件照第 6 条
  8. 按应寄子单逐包算：提的人明确不寄的款（--ship-exclude，要带原话或决定编号）不算进应寄范围，缺货、待配、报错的包
     照样要寄。盯单逐张子单记发出，手工 --shipped 多包时要写 --parcel；要寄的包都发出才停计时，
     末包时间对时限判按时 / 逾期，时间证明不了的写「没核实」、不说达标。见「应寄范围、逐包发出」那一节

业务系统怎么接进来：
  - 出库探针：`rush.register_out_probe(fn)`，fn(todo 行, now) 返回 True 已出库 / False 查到还没出库 / None 不知道。
    在自己系统仓库的工具里登记，底座不带任何业务系统的查询
  - 按拿到地址起算的人：环境变量 ODO_ADDRESS_CLOCK（JSON：{"ou_xxx": "小禾"}）
"""
import datetime
import json
import os
import re
import sys

from . import store
from .botconfig import NAME
from .workhours import BJ, WORK_END, WORK_START, is_workday, next_work_start

CAP_MIN = 30
URGE_MIN = 30
SWAP_MIN = 30
EOD = (17, 30)
DAY = (WORK_END[0] - WORK_START[0]) * 3600 + (WORK_END[1] - WORK_START[1]) * 60   # 一个工作日的上班秒数
SCAN_GAP = 600
TELL = "urgent_tell"    # 要提的人知道、要他定的那几次叫醒（换不换人、系统判成急件）：codexreply.capped_until 见到它不顺延

# 有实物或对外结果的事（寄件、发货、付款、审批……）；内部核数、调研、报告不算
BUSINESS = re.compile(r"寄|发货|发出|补发|改寄|取号|运单|物流|包裹|配货|备货|要货|样品|提审|审批|付款|打款|退款|赔")
# 在等承运商的自然等待：等签收、等揽收……没出异常就不是谁卡着
NATURAL = re.compile(r"签收|妥投|揽收|派送|到货|轨迹|上网|出库|档期")
WAIT_OUT = re.compile(r"出库|揽收")
TROUBLE = re.compile(r"异常|失败|退回|退件|丢|破损|扣关|卡关")
HOLD_OFF = re.compile(r"暂不催|不催|暂缓|先不|搁置|不用急|不急")
SELF = re.compile(rf"^\s*(等\s*)*({re.escape(NAME)}|我自己|自己|只读|复核|核实?|查)", re.I)
OM = re.compile(r"om_[0-9a-z]{16,}")
# @ 了人、又让他做点什么的才算问人（「麻烦过一下这张申请 @老周」）；「@阿澄 已提交」「迁好啦，辛苦」是通知
REQUEST = re.compile(r"麻烦|请|帮忙|帮我|能否|能不能|可以[吗嘛]|可否|看下|看一下|过一下|确认|核对|回我|回复|告诉我|[吗嘛]|(?:不|了没)[～~]")


# 寄件：接手满 SHIP_DAYS 个工作日还没寄出就按急件办（不管等的是谁）。只管单次寄件，不管每周发货这类有自己节奏的备货
SHIP = re.compile(r"寄件|寄出|补寄|重发|改寄|寄到|样品")
SHIP_DAYS = 2
SHIPPED = re.compile(r"到货|签收|妥投|运单号|轨迹")   # 标题说的是寄出以后的事（跟到货、补运单号）
# 标题写着通知设置、历史对账、轨迹复查、每周备货的，即便带「寄件/发货」字眼也不算没发出的寄件（回放里这类误判最多）
NON_SHIP_TITLE = re.compile(r"通知|设置|配置|规则|口径|对账|归属|复查|复核|盘点|统计|每周发货|周备货|备货需求")


def looks_ship(title, goal=None):
    """标题、目标写着寄件发货，又不是通知、对账、统计这类，也不是寄出以后跟签收的"""
    return bool(SHIP.search(f"{title or ''} {goal or ''}")) and not NON_SHIP_TITLE.search(title or "") and not POST_SHIP.search(title or "")


# 等外部对象本人回信 / 核对（等收件人在原信回邮件确认）：不算自己拖着
WAITS_EXTERNAL = re.compile(
    r"^\s*(?:等\s*)*(?:外部|收件人|客户|对方本人|回信|来信|邮件)"
    r"|等[^\n，。；;]{0,28}(?:原信|回信|来信|回邮|收件人回复|客户回复)"
)

# 按拿到地址起算 SHIP_DAYS 个工作日发出的人（open_id → 名字）。默认没有人；
# 谁要这条规矩，写进环境变量 ODO_ADDRESS_CLOCK（JSON：{"ou_xxx": "小禾"}）
def _address_clock_env():
    try:
        d = json.loads(os.environ.get("ODO_ADDRESS_CLOCK") or "{}")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


ADDRESS_CLOCK = _address_clock_env()
POST_SHIP = re.compile(r"到货|签收|妥投|轨迹|异常跟进")   # 标题就是寄出以后的跟进（「运单号」不算：补运单号、等出号都还可能没出库）
WARN_LEFT = 4 * 3600   # 离时限还剩这么多上班秒数还没发出：叫醒一次
# --shipped 的凭据：要说到实际出库或承运商揽收；取号、面单、提交发货都不算
OUT_OK = re.compile(r"出库|揽收|已发货|收件|入网|上网|运输中|签收|妥投")

ASK_KEYS = ("answered_at", "urged_at", "swap_at")
MAX_ASKS = 6


def load(r):
    raw = r["urgent"] if r is not None and "urgent" in r.keys() else None
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("ask") and "asks" not in d:   # 旧的单条
        one = {"om": d["ask"], "chat": d.get("ask_chat"), "at": d.get("ask_at") or 0}
        one.update({k: d[k] for k in ASK_KEYS if d.get(k)})
        d["asks"] = [one]
    for k in ("ask", "ask_chat", "ask_at", *ASK_KEYS):
        d.pop(k, None)
    return d


def asks(u):
    return list((u or {}).get("asks") or [])


def pending_asks(u):
    """还没回的那几条"""
    return [a for a in asks(u) if not a.get("answered_at")]


def _put_ask(c, u, om, chat, at):
    """记下一条问话：单聊里同一个人再问，新的顶掉旧的（追问接着算）；群里按消息算（一个群可能同时问几个人）。
    返回 True 表示有变化"""
    cur = asks(u)
    if any(a["om"] == om for a in cur):
        return False
    group = _is_group(c, chat)
    same = [a for a in cur if not group and a.get("chat") == chat]
    if same and max(a.get("at") or 0 for a in same) > at:
        return False   # 这个人那边已经有更新的一条
    cur = [a for a in cur if a not in same] + [{"om": om, "chat": chat, "at": at}]
    if len(cur) > MAX_ASKS:   # 太多了先丢已经回了的、最早的
        cur.sort(key=lambda a: (not a.get("answered_at"), a.get("at") or 0))
        cur = cur[len(cur) - MAX_ASKS:]
    u["asks"] = sorted(cur, key=lambda a: a.get("at") or 0)
    return True


def _chat_name(c, chat):
    row = c.execute("SELECT name, peer_open_id FROM chats WHERE chat_id=?", (chat,)).fetchone()
    if row and row["name"]:
        return row["name"]
    if row and row["peer_open_id"]:   # 私聊没有会话名：用对方的名字（runs.unsent 补发提示里写「给 小禾 的」）
        u = c.execute("SELECT name FROM users WHERE open_id=?", (row["peer_open_id"],)).fetchone()
        if u and u["name"]:
            return u["name"]
    return chat


def dump(d):
    return json.dumps(d, ensure_ascii=False) if d else None


def bj(ts):
    return datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""


def _dt(ts):
    return datetime.datetime.fromtimestamp(ts, BJ)


def work_secs(a, b):
    """a..b（unix 秒）之间的上班秒数：北京时间工作日 9:00–20:00"""
    if not a or not b or b <= a:
        return 0
    t, end, tot = _dt(a), _dt(b), 0
    while t < end:
        s = t.replace(hour=WORK_START[0], minute=WORK_START[1], second=0, microsecond=0)
        e = t.replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0)
        if is_workday(t):
            lo, hi = max(t, s), min(end, e)
            if hi > lo:
                tot += (hi - lo).total_seconds()
        t = (t + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(tot)


def add_work(start, secs):
    """start 之后再过 secs 个上班秒（北京时间工作日 9:00–20:00）的时刻"""
    t, left = _dt(start), secs
    while True:
        s = t.replace(hour=WORK_START[0], minute=WORK_START[1], second=0, microsecond=0)
        e = t.replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0)
        if is_workday(t) and t < e:
            lo = max(t, s)
            avail = (e - lo).total_seconds()
            if avail >= left:
                return int((lo + datetime.timedelta(seconds=left)).timestamp())
            left -= avail
        t = (t + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


_NEXT_STAMP = re.compile(r"下次 \d{2}-\d{2} \d{2}:\d{2}")
_DEADLINE_BEFORE = re.compile(r"(?:截止|时限|期限|不晚于|最迟|最晚|送到|到货|交期|交付)\s*(?:到|至|为|[:：])?\s*$")
_DEADLINE_AFTER = re.compile(r"^\s*(?:之?前|以前|以内|截止|到货|送达|送到)")
_FRACTION_BEFORE = re.compile(r"(?:实发|已发|已收|发出|完成|签收|出库|通过|进度|共|占)\s*$")
_FRACTION_AFTER = re.compile(r"^\s*(?:包|款|件|票|箱|台|个|条|项|单|份|批|%)")
_DATE_CUE_BEFORE = re.compile(r"(?:等|等到|于|至|到|在|约|改到|延至|排在)\s*$")
_WAIT_DATE = re.compile(
    r"(?<![0-9A-Za-z/#-])(?:(?P<y>20\d{2})[-/年])?(?P<mo>\d{1,2})(?P<sep>[-/月])"
    r"(?P<d>\d{1,2})(?:[日号](?![0-9])|(?![0-9/-]))"
    r"(?:\s*(?P<pm>下午|傍晚|晚上)?\s*(?P<h>\d{1,2})(?:[:：](?P<mi>\d{2})|\s*[点时](?:(?P<half>半)|(?P<mi2>\d{1,2})分?)?)(?!\d))?"
)
_MAX_SCHEDULE_DAYS = 180


def scheduled_until(waiting, now):
    """在等的事（waiting_on）里明确写着等到未来某天 / 某个钟点（约好了日子的不再每 30 分钟空转）：
    返回最早的未来约定时刻（unix 秒），没有则返回 None。
    防护：① 先剥 todos._NEXT_STAMP（「下次 MM-DD HH:MM」），防把系统自己写的下次查看当成约定；
    ② 排除截止/时限日期（「1月11日前送到」「截止 12-23」）；③ 排除分数（「实发 2/3」「2/3 包」）；
    ④ 只给日期没写钟点的，必须晚于今天（返回那天 WORK_END），今天不带钟点不放宽。"""
    text = _NEXT_STAMP.sub("", waiting or "")
    if not text.strip():
        return None
    cur = _dt(now)
    hits = []
    for m in _WAIT_DATE.finditer(text):
        before, after = text[:m.start()], text[m.end():]
        if _DEADLINE_BEFORE.search(before) or _DEADLINE_AFTER.search(after):
            continue
        if _FRACTION_BEFORE.search(before) or _FRACTION_AFTER.search(after):
            continue
        mo, d = int(m["mo"]), int(m["d"])
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        if m["sep"] == "/" and not m["y"] and m["h"] is None and mo <= 9 and d <= 9 and mo <= d and not _DATE_CUE_BEFORE.search(before):
            continue
        year = int(m["y"]) if m["y"] else (cur.year + (1 if mo < cur.month - 6 else 0))
        try:
            day = datetime.date(year, mo, d)
        except ValueError:
            continue
        if m["h"] is not None:
            h, mi = int(m["h"]), int(m["mi"] or m["mi2"] or (30 if m["half"] else 0))
            if m["pm"] and h < 12:
                h += 12
            if h > 23 or mi > 59:
                continue
            t = int(datetime.datetime.combine(day, datetime.time(h, mi), BJ).timestamp())
        else:
            if day <= cur.date():
                continue
            t = int(datetime.datetime.combine(day, datetime.time(*WORK_END), BJ).timestamp())
        if now + CAP_MIN * 60 < t <= now + _MAX_SCHEDULE_DAYS * 86400:
            hits.append(t)
    return min(hits) if hits else None


def _relaxed_until(r, u, now, waiting=None, sh=None):
    """这件急件能不能按约定日期放宽 30 分钟上限（返回允许的最晚时刻，否则 None）：
    必须同时满足：① 没有任何未回问话（pending_asks 为空）；② 不是按拿到地址起算还没发出的寄件（除非暂缓或等提的人拍板）；
    ③ waiting_on 里明确写明了未来日期。"""
    if u and pending_asks(u):
        return None
    w = waiting if waiting is not None else ((r["waiting_on"] if r is not None and "waiting_on" in r.keys() else "") or "")
    if r is not None:
        clock = ship_clock(r, s=sh)
        if clock and not clock["out_at"] and not HOLD_OFF.search(w) and not _waits_requester(r, w):
            return None
    return scheduled_until(w, now)


def cap_next(next_at, now, r=None, u=None, waiting=None, sh=None):
    """急件的下次查看：上班时间最多隔 CAP_MIN 分钟；过了今天下班（或现在不在上班时间）就挪到下个上班时段一开门。
    若无未回问话、非待发的寄件时限件，且 waiting_on 明确写明了未来日期，放宽到那个约定日期。"""
    end = _dt(now).replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0)
    if _in_work(now) and now + CAP_MIN * 60 <= end.timestamp():
        limit = now + CAP_MIN * 60
    else:
        limit = int(next_work_start(end if _in_work(now) else _dt(now)).timestamp())
    if r is not None or waiting is not None:
        until = _relaxed_until(r, u, now, waiting=waiting, sh=sh)
        if until and until > limit:
            return min(next_at, until)
    return min(next_at, limit)


def _ask_of(c, r, text, strict=False):
    """这段进展里提到的、发到提的人以外的会话的那条（为这件事去问别人）：取最新的 (om, chat, sent_at)。
    提的人的单聊不算（在办记在群上时，私聊他交付结果也会落到别的会话）。
    strict（自动判急用）：只认真在问人的——是提问，或 @ 了人又在请他做事；交付结果、「@阿澄 已提交」这类通知不算
    （不然私聊提的人报个结果，会被当成「问出去一个工作日没回」判成急件）。"""
    from .send import _AT_RX
    best = None
    peer = r["for_open_id"] if "for_open_id" in r.keys() else None
    for om in dict.fromkeys(OM.findall(text or "")):
        row = c.execute("""SELECT s.chat_id, MIN(s.sent_at) AS at, MAX(s.asks) AS asks, MAX(s.content) AS content, ch.peer_open_id
                           FROM sends s LEFT JOIN chats ch ON ch.chat_id=s.chat_id
                           WHERE s.message_id=? AND s.error IS NULL""", (om,)).fetchone()
        if not row or not row["chat_id"] or row["chat_id"] == r["chat_id"]:
            continue
        if peer and row["peer_open_id"] == peer:
            continue
        content = row["content"] or ""
        if strict and not row["asks"] and not (_AT_RX.search(content) and REQUEST.search(content)):
            continue
        if not best or (row["at"] or 0) > best[2]:
            best = (om, row["chat_id"], row["at"] or 0)
    return best


def _is_group(c, chat):
    row = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (chat,)).fetchone()
    return bool(row and row["chat_mode"] == "group")


def _ask_mentions(c, ask):
    """这条群问话明确 @ 到的用户 open_id 集合（同时认 messages.mentions 和 sends.content 的 <at>/user_id）"""
    if not ask:
        return set()
    from .send import _AT_RX
    who = set()
    row = c.execute("SELECT mentions FROM messages WHERE message_id=?", (ask,)).fetchone()
    if row and row["mentions"]:
        try:
            who.update((m or {}).get("id") for m in json.loads(row["mentions"] or "[]") if (m or {}).get("id"))
        except ValueError:
            pass
    for srow in c.execute("SELECT content FROM sends WHERE message_id=? AND error IS NULL", (ask,)):
        who.update(_AT_RX.findall(srow["content"] or ""))
    bot = (store.get_meta("bot") or {}).get("open_id")
    return {x for x in who if x and x != "all" and x != bot}


def _group_direct_reply(c, chat, since, ask):
    """群里原问话 @ 到的人在 since 之后的直接回应（没引用原话、也没引用或 @ 别人），返回最早一条 message row"""
    who = _ask_mentions(c, ask)
    if not who:
        return None
    bot = (store.get_meta("bot") or {}).get("open_id")
    q = ",".join("?" * len(who))
    for m in c.execute(f"""SELECT create_time, msg_type, content, parent_id, mentions FROM messages
                           WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
                             AND create_time>? AND sender_id IN ({q}) ORDER BY create_time""",
                       (chat, since * 1000, *sorted(who))).fetchall():
        if m["parent_id"] and m["parent_id"] != ask:
            continue
        try:
            others = {(x or {}).get("id") for x in json.loads(m["mentions"] or "[]")} - {None, bot}
        except ValueError:
            others = set()
        if others:
            continue
        return m
    return None


def _heard_since(c, chat, since, ask=None):
    """这个会话里，since 之后对方有没有动静（说话、点卡片、贴表情）：有就返回最早那次的时间。
    群里谁说话都不算：只认回复这条问话（引用、话题里）、对它点卡片贴表情的（不然群里随便谁一说话就叫醒一次）；
    原问话明确 @ 了人的，被 @ 的人之后在群里没 @ 别人、没引用别人消息的发言也算回了（答了但没点引用的）"""
    group = _is_group(c, chat)
    if group and not ask:
        return None
    reply = " AND (parent_id=? OR root_id=?)" if group else ""
    said = c.execute(f"""SELECT MIN(create_time) FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
                        AND create_time>?{reply}""", (chat, since * 1000, *((ask, ask) if group else ()))).fetchone()[0]
    if group:
        direct = _group_direct_reply(c, chat, since, ask)
        if direct and (not said or direct["create_time"] < said):
            said = direct["create_time"]
    mine = "message_id=?" if group else "message_id IN (SELECT message_id FROM sends WHERE chat_id=?)"
    key = ask if group else chat
    clicked = c.execute(f"SELECT MIN(at) FROM card_actions WHERE {mine} AND at>?", (key, since)).fetchone()[0]
    reacted = c.execute(f"""SELECT MIN(action_time) FROM msg_reactions WHERE operator_type='user' AND COALESCE(deleted,0)=0
                            AND {mine} AND action_time>?""", (key, since * 1000)).fetchone()[0]
    hits = [x for x in (int(said) // 1000 if said else None, int(clicked) if clicked else None,
                        int(reacted) // 1000 if reacted else None) if x]
    return min(hits) if hits else None


def _reply_text(c, chat, since, ask=None, limit=60):
    """问出去之后他说的第一句（换人时要带给提的人看：谁说了做不了、谁指了路）；群里只认回复这条或被 @ 的人直接回的"""
    if not chat:
        return None
    group = _is_group(c, chat)
    if group and not ask:
        return None
    reply = " AND (parent_id=? OR root_id=?)" if group else ""
    row = c.execute(f"""SELECT create_time, msg_type, content FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
                        AND create_time>?{reply} ORDER BY create_time LIMIT 1""",
                    (chat, since * 1000, *((ask, ask) if group else ()))).fetchone()
    if group:
        direct = _group_direct_reply(c, chat, since, ask)
        if direct and (not row or direct["create_time"] < row["create_time"]):
            row = direct
    if not row:
        return None
    from .userauth import _text
    text = re.sub(r"\s+", " ", _text(row["msg_type"], row["content"]) or "").strip()
    return (text[:limit] + "…" if len(text) > limit else text) or None


# 标急件要写不办会耽误什么：
# 去掉纯催促情绪词和提的人自己在等，还剩具体后果/对象，或写明了明确截止时钟/日期 + 业务交付动作才算写了
MOOD = re.compile(r"[急快]+|即刻|立刻|立即|马上|执行|加急|赶紧|尽快|尽量|优先|处理|办理|现在|要求|运营|提的人|本人|自己|明确|"
                  r"他|她|说|催|在?等(?:着|答复|回复|结果|反馈|消息)*|大约|前(?:反馈|回复|答复)|反馈|回复|答复|结果|会耽误|耽误|不办|没有?|无|不清楚|不?知道|"
                  r"[\d\W_的了着要很比较点分]")
# 明确截止时钟/日期 + 业务动作或外部相关方（避免「今天17:00前发」「3点前要回客户」「今天截单」被误拦）
_CONCRETE_DEADLINE = re.compile(
    r"(?:今天|今晚|明天|下班|月底|年底|周[一二三四五六日天]|\d{1,2}[:：]\d{2}|\d{1,2}\s*点|\d{1,2}\s*[月/-]\s*\d{1,2})"
    r".{0,6}(?:发|寄|交|推|审|批|到|送|出库|揽收|截单|上线|开|补|提|回客户|回客人|回群|用)"
)
COST_HINT = ("标急件还要写 --urgent-cost「不办会耽误什么」：货、钱、期限、谁等着用（「仓库在催，两票今天要下推」「月底前要送到」「今天17:00前发」）。"
             "只有「急急急」「即刻执行」这类催的话，或只是他自己在等，不标急件：去掉 --urgent 按普通在办走，不加急别人；"
             "连要办什么都没说清的，先问清再标")


def cost_ok(cost, r):
    from . import triage
    raw = (cost or "").strip()
    if not raw or triage.is_chatter(raw):
        return False
    left = raw
    for n in re.split(r"[（）()/\s]+", r["for_name"] or ""):
        left = left.replace(n, "") if n else left
    if _CONCRETE_DEADLINE.search(left):
        return True
    cleaned = re.sub(r"今天|约|前", "", MOOD.sub("", left))
    return len(cleaned) >= 2


def apply_note(c, r, u, text, now, urgent=None, ask=None, cost=None):
    """todo note / add 时更新急件这一段。urgent：理由（标上）/ "none"（去掉）/ None（不动）；ask：明说的那条提问 om；
    cost：不办会耽误什么，Codex 新标的必须写（已经标着的改理由不用）。
    返回 (新的 urgent dict 或 None, 记进展用的说明列表)"""
    extra = []
    if urgent is not None:
        if urgent.strip().lower() in ("none", "no", "无", "不急"):
            if u:
                extra.append("不再按急件办")
            return None, extra
        reason = urgent.strip()
        if not reason:
            raise ValueError("--urgent 要写为什么急（提的人原话、期限、卡了多久）")
        from . import owner, triage
        todo_kind = r["kind"] if r is not None and "kind" in r.keys() else None
        triage.check_urgent_allowed(todo_kind=todo_kind)
        if not u and owner.current() == "codex" and not cost_ok(cost, r):
            raise ValueError(COST_HINT)
        if (cost or "").strip():
            reason += f"；不办会耽误：{cost.strip()}"
        u = {**(u or {}), "by": (u or {}).get("by") or "ops", "reason": reason, "since": (u or {}).get("since") or now}
        extra.append(f"按急件办：{reason}")
    if not u:
        return None, extra
    raw = ask if isinstance(ask, (list, tuple)) else [ask] if ask else []
    oms = [om.strip() for part in raw for om in part.split(",") if om.strip()]
    if any(x.lower() == "none" for x in oms):
        if asks(u):
            extra.append("急件不再盯任何问话")
        u["asks"] = []
        return u, extra
    hits = []
    for om in oms:
        row = c.execute("SELECT chat_id, MIN(sent_at) AS at FROM sends WHERE message_id=? AND error IS NULL", (om,)).fetchone()
        if not row or not row["chat_id"]:
            raise ValueError(f"--urgent-ask {om} 不是 {NAME} 发出去的消息")
        hits.append((om, row["chat_id"], row["at"] or now))
    if not oms:
        hit = _ask_of(c, r, text, strict=True)   # 只认真在问人的；交付的表、文件不算（不然发出去的附件会被当成问话，到点要去加急一个文件）
        # 进展里顺带提到的旧问话（「已引用小禾 15:48 那条」）不算新问：只认比已经记着的都新的
        if hit and hit[2] >= max([a.get("at") or 0 for a in asks(u)] or [0]):
            hits.append(hit)
    for om, chat, at in hits:
        if _put_ask(c, u, om, chat, at):
            extra.append(f"急件在等 {om} 的答复")
    waiting = pending_asks(u)
    if len(waiting) > 1:
        extra.append(f"急件同时在等 {len(waiting)} 条：" + "、".join(a["om"] for a in waiting))
    return u, extra


def wake(now):
    """到点认领前调用：急件里该马上看的，把 next_at 提到现在并记一笔原因"""
    if not _in_work(now):
        return
    today = _dt(now).date().isoformat()
    eod = _dt(now).replace(hour=EOD[0], minute=EOD[1], second=0, microsecond=0).timestamp()
    with store.tx() as c:
        rows = c.execute("SELECT * FROM todos WHERE status='open' AND urgent IS NOT NULL AND parked_at IS NULL").fetchall()
        for r in rows:
            u = load(r)
            if not u:
                continue
            whys, kind = [], "urgent"
            many = len(pending_asks(u)) > 1
            for a in pending_asks(u):
                who = f"（{_chat_name(c, a['chat'])} 那条 {a['om']}）" if many else ""
                heard = _heard_since(c, a["chat"], a.get("at") or 0, a["om"])
                if heard:
                    a["answered_at"] = heard
                    whys.append(f"被问的人{who} {bj(heard)} 有回应了：这一轮先看他说了什么，接着往下办。他的话让事情有了结果（办成、办不成、"
                                f"货齐了要 {r['for_name']} 核）或者要 {r['for_name']} 定的，才告诉 {r['for_name']}；「稍等」「我看看」、"
                                "发个截图这类中间话不转告，记进 note 就行")
                    continue
                waited = work_secs(a.get("at") or now, now)
                if not a.get("urged_at") and waited >= URGE_MIN * 60:
                    a["urged_at"] = now
                    whys.append(f"急件问出去{who} {waited // 60} 分钟没回：还没应用内加急的，对 {a['om']} 加急一次（odo urgent）")
                elif a.get("urged_at") and not a.get("swap_at") and work_secs(a["urged_at"], now) >= SWAP_MIN * 60:
                    a["swap_at"] = now
                    kind = TELL
                    whys.append(f"加急后又过了 {SWAP_MIN} 分钟还没回{who}：问 {r['for_name']} 一句要不要换个人问，同时说清卡在谁、等了多久，"
                                f"带上这件问过谁、各自怎么答（谁说做不了、谁指了路给谁），说你想换谁；被问的人指过路的，直接去找他指的人，不用问")
            why = "；".join(whys) or None
            end_ts = _dt(now).replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0).timestamp()
            future_wait = _relaxed_until(r, u, now)
            skip_eod = bool(future_wait and future_wait > end_ts and (r["next_at"] or 0) > end_ts)
            if not why and not skip_eod and now >= eod and u.get("eod") != today and not _told_lately(c, r, now):
                u["eod"] = today
                why = (f"下班前必报：还没办完的话，告诉 {r['for_name']} 现在卡在谁、等了多久、明早几点接着办；"
                       "已经说过、之后没有新情况的，不重复说")
            if not why:
                continue
            c.execute("UPDATE todos SET urgent=?, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (dump(u), now, now, r["id"]))
            c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)",
                      (r["id"], now, "system", kind, why))


def _told_lately(c, r, now):
    """一小时内刚给提的人发过：下班前必报往后挪（刚问完他，一分钟后又去报进度）"""
    if not r["chat_id"]:
        return False
    last = c.execute("SELECT MAX(sent_at) FROM sends WHERE chat_id=? AND error IS NULL", (r["chat_id"],)).fetchone()[0]
    return bool(last and now - last < 3600)


def _in_work(now):
    t = _dt(now)
    return is_workday(t) and WORK_START <= (t.hour, t.minute) < WORK_END


# ---- 自动判急 ----
def _texts(c, tid):
    return [x["text"] for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=? ORDER BY at, id", (tid,))]


def _dismissed_at(c, tid):
    """最近一次明确撤掉急件（--urgent none，日志记了「不再按急件办」）的时间：
    这之前发出的同一条旧问话或之前的空查，不再在 10 分钟后被 scan() 反复重判回急件。"""
    row = c.execute("SELECT MAX(at) FROM todo_logs WHERE todo_id=? AND text LIKE '%不再按急件办%'", (tid,)).fetchone()
    return int(row[0] or 0) if row else 0


def judge(c, r, now, out=None):
    """这件在办该不该按急件办；该就返回理由。只看有实物或对外结果的事（结合 todos.kind 与 30 天误判复盘防线）。
    out：这票实际出库了没有（probe_out 问登记的探针），True 已出库 / False 查到还没出库 / None 不知道。
    防三种误判：早就交寄了还判急；已送达的因为「只在自己查」判急；压着没出库的因为写着「等出库」被当成自然等待跳过"""
    if r["parked_at"] or (r["title"] or "").startswith("转交："):
        return None
    kind = r["kind"] if "kind" in r.keys() else None
    if kind in ("non_work", "ack"):
        return None
    w = r["waiting_on"] or ""
    title = r["title"] or ""
    if not BUSINESS.search(" ".join(r[k] or "" for k in ("title", "goal", "done_when"))):
        return None
    dismissed = _dismissed_at(c, r["id"])
    # 明确 --urgent none 撤过的件，一个工作日内不再由「寄件超时」重复重判
    recently_dismissed = bool(dismissed and work_secs(dismissed, now) <= DAY)
    is_non_ship = (kind is not None and kind != "ship") or bool(NON_SHIP_TITLE.search(title))
    clock = None if is_non_ship else ship_clock(r)
    if load_ship(r).get("out_at"):
        out = True
    stuck_in = out is False and bool(WAIT_OUT.search(w))   # 查到确实没出库，「等出库、等揽收」就不是在等承运商
    if clock and not clock["out_at"] and not _waits_requester(r, w) and not WAITS_EXTERNAL.search(w) and not HOLD_OFF.search(w) \
            and not recently_dismissed and now > clock["deadline"]:
        # 等揽收、等出库写在 waiting_on 里也不跳过：没真出库就是没发出
        return ((f"寄件 {bj(clock['start'])} 拿到地址（{clock['src']}）" if clock["verified"]
                 else f"拿到地址的时间没核实，按建在办 {bj(clock['start'])} 起算")
                + f"，{SHIP_DAYS} 个工作日（{bj(clock['deadline'])} 前）还没出库或揽收")
    if HOLD_OFF.search(w) or (NATURAL.search(w) and not TROUBLE.search(w) and not stuck_in):
        return None
    if not clock and not is_non_ship and not recently_dismissed and out is not True \
            and SHIP.search(" ".join(r[k] or "" for k in ("title", "goal"))) and not SHIPPED.search(title) \
            and not _waits_requester(r, w) and not WAITS_EXTERNAL.search(w) \
            and work_secs(r["created_at"], now) > SHIP_DAYS * DAY:
        return f"寄件 {bj(r['created_at'])} 接手，{SHIP_DAYS} 个工作日还没寄出"
    logs = _texts(c, r["id"])
    last_ask = None
    for text in [*logs, w]:
        hit = _ask_of(c, r, text, strict=True)
        if hit and (not last_ask or hit[2] > last_ask[2]):
            last_ask = hit
    if stuck_in and NATURAL.search(w) and not TROUBLE.search(w):
        return None     # 只补「没出库」这一条，别的照旧当自然等待
    if last_ask and last_ask[2] > dismissed and work_secs(last_ask[2], now) > DAY \
            and not _heard_since(c, last_ask[1], last_ask[2], last_ask[0]):
        return f"问出去（{bj(last_ask[2])}）超过一个工作日没回，也没换人"
    if kind in ("query", "dev") or NON_SHIP_TITLE.search(title):
        return None
    if out is True and SHIP.search(" ".join(r[k] or "" for k in ("title", "goal"))) and not TROUBLE.search(f"{title} {w}"):
        return None     # 已经出库，剩下是查轨迹、等签收，不用找人
    since = max(last_ask[2] if last_ask else 0, r["created_at"] or 0, dismissed)
    if SELF.match(w) and work_secs(since, now) > DAY:
        return f"{bj(since)} 之后一个工作日没找任何人，只在自己查"
    return None


def _waits_requester(r, w):
    """等的是提的人自己拍板（他要先问收件人、选颜色……）：不算自己拖着。「全名（英文名）」拆成两个名字认"""
    names = [x for x in re.split(r"[（）()\s]+", r["for_name"] or "") if len(x) >= 2]
    names += [x[1:] for x in names if len(x) == 3 and re.fullmatch(r"[\u4e00-\u9fff]+", x)]   # 三个字的名字也认后两个字
    return any(re.match(rf"^\s*(等\s*)*{re.escape(n)}", w, re.I) for n in names)


# ---- 按拿到地址起算 SHIP_DAYS 个工作日发出 ----
def load_ship(r):
    raw = r["ship"] if r is not None and "ship" in r.keys() else None
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def address_clock(r):
    """这件按拿到地址起算：提的人在 ADDRESS_CLOCK 里、是寄件、不是寄出以后的跟进、不是转交、不是配置 / 对账这类"""
    who = r["for_open_id"] if "for_open_id" in r.keys() else None
    kind = r["kind"] if "kind" in r.keys() else None
    title = r["title"] or ""
    if who not in ADDRESS_CLOCK or title.startswith("转交："):
        return False
    if (kind is not None and kind != "ship") or NON_SHIP_TITLE.search(title):
        return False
    return bool(SHIP.search(" ".join(r[k] or "" for k in ("title", "goal")))) and not POST_SHIP.search(title)


def ship_clock(r, s=None):
    """{start, src, verified, deadline, out_at, out_src, …逐包}；不按拿到地址算的返回 None。
    地址时间没记的先按建在办时间算，verified=False，判急、提示里都写明「没核实」，不悄悄当成拿到地址的时间。
    out_at 是要寄的包全发出以后末包的时间：只发了一部分时是 None，照样计时"""
    if not address_clock(r):
        return None
    s = load_ship(r) if s is None else s
    if s.get("address_at"):
        start, src, ok = s["address_at"], s.get("address_src") or "", True
    else:
        start, src, ok = r["created_at"], "拿到地址的时间没核实，先按建在办时间算", False
    deadline = add_work(start, SHIP_DAYS * DAY)
    return {"start": start, "src": src, "verified": ok, "deadline": deadline,
            "out_at": s.get("out_at"), "out_src": s.get("out_src"),
            "exclude": s.get("exclude") or {}, "pkgs": s.get("pkgs") or {}, "todo": [p["code"] for p in pending_pkgs(s)],
            "sent": sorted((s.get("parcels") or {}).items()), "verdict": verdict(s, deadline) if s.get("out_at") else None}


# ---- 应寄范围、逐包发出 ----
# 一票拆成几张子单、各自取号各自出库时：要所有子单都「已发货」才算发出的话，留单不寄的那张永远不发、就永远不算；
# 手工 --shipped 一记整件就算发出的话，逾期发出也会说「时限已满足」。所以：
#   exclude  {SKU: 依据}         提的人明确说不寄的款，依据要写原话的 om_… 或决定 / 在办编号；缺货、待配货、取号报错的不能排除
#   pkgs     {子单: {skus, track}}   盯单从业务系统看到的这票全部子单（拿到地址之后建的）；没挂盯单就是空的
#   parcels  {子单: {skus, track, lo, hi, src}}   已发出的包：hi 是最早能证明已发的时间（第一次查到已发货 / 承运商揽收时间），
#            lo 是最晚能证明还没发的时间（最后一次查到没发）；手工带 --shipped-at 的 lo=hi=实际时间，不带的 lo 不知道
# 应寄的 SKU = pkgs 里全部 SKU 去掉 exclude；这些 SKU 都在已发出的包里，整件才算发出，out_at 记末包的 hi。
# 按时 / 逾期只按能证明的判：末包最晚也在时限前（所有包 hi ≤ 时限）才说按时；有一包最晚没发的时间已经过了时限就是逾期；
# 其余是「时间没核实」，不能说达标。自动盯单和手工 --shipped 都走这一套
EXCLUDE_SRC = re.compile(r"om_[0-9a-z]{10,}|#\s*\d+|决定\s*#?\s*\d+", re.I)
EXCLUDE_BAD = re.compile(r"缺货|没货|待配|配货中|报错|异常|取号失败|取不了号|库存不足|没库存")


def _items(code, p):
    """一包里的款；业务系统没给明细的子单拿子单号顶着（不知道装了什么，就当它自己要寄，不能因为看不到款就算发完了）"""
    return set(p.get("skus") or []) or {"#" + code}


def _need_skus(s):
    ex = set(s.get("exclude") or {})
    return {k for c, p in (s.get("pkgs") or {}).items() for k in _items(c, p) if k not in ex}


def required_pkgs(s):
    """要寄的子单：里面至少有一款不在 exclude 里"""
    need = _need_skus(s)
    return [dict(p, code=c) for c, p in sorted((s.get("pkgs") or {}).items()) if need & _items(c, p)]


def pending_pkgs(s):
    """要寄、还没发出的子单（按 SKU 对：子单拆过、号变了也认得出已发的那几款）"""
    sent = {k for c, p in (s.get("parcels") or {}).items() for k in _items(c, p)}
    need = _need_skus(s) - sent
    return [p for p in required_pkgs(s) if need & _items(p["code"], p)]


def verdict(s, deadline):
    """整件发出以后：ontime / late / unknown（见上面的说明）"""
    ps = list((s.get("parcels") or {}).values()) or [{"hi": s.get("out_at"), "lo": s.get("out_lo")}]
    if any(p.get("lo") and p["lo"] > deadline for p in ps):
        return "late"
    if all(p.get("hi") and p["hi"] <= deadline for p in ps):
        return "ontime"
    return "unknown"


VERDICT = {"ontime": "按时", "late": "逾期", "unknown": "时间没核实"}


def _settle(s, extra):
    """要寄的包都发出了：记整件发出（末包时间）。pkgs 不知道的（没挂盯单）手工记一次就算整件，照原来"""
    if s.get("out_at") or not s.get("parcels"):
        return
    if s.get("pkgs") and (pending_pkgs(s) or not _need_skus(s)):
        return
    ps = s["parcels"]
    last = max(p.get("hi") or 0 for p in ps.values())
    s.update(out_at=last, out_src="；".join(p.get("src") or c for c, p in sorted(ps.items())))
    if len(ps) > 1:
        extra.append(f"要寄的 {len(ps)} 包都发出了，末包 {bj(last)}")


def _check_shipped(txt):
    if not OUT_OK.search(txt):
        raise ValueError("--shipped 要写实际出库或承运商揽收的凭据（业务系统的出库记录、承运商的揽收记录）；"
                         "取号、面单、提交发货都不算发出")


def _which_pkg(s, parcel):
    """手工 --shipped 记的是哪一包：--parcel 写子单号或运单号；只有一包要寄的可以不写"""
    req = required_pkgs(s)
    if parcel:
        q = parcel.strip()
        pk = sorted((s.get("pkgs") or {}).items())
        hit = [(c, p) for c, p in pk if q in (c, p.get("track"))] or \
              [(c, p) for c, p in pk if q.startswith("_") and c.endswith(q) and "_" not in c[:-len(q)]]   # 只写后缀「_1_2」：前面得是销售单号本身
        if len(hit) > 1:
            raise ValueError(f"{q} 对得上好几包（{'、'.join(c for c, _ in hit)}），写完整子单号")
        if hit:
            c, p = hit[0]
            if not (_need_skus(s) & _items(c, p)):
                raise ValueError(f"{c}（{'、'.join(p.get('skus') or [])}）按决定留单不寄，不用记发出")
            return dict(p, code=c)
        if not s.get("pkgs"):
            raise ValueError("这件还没挂盯单，不知道一共几包：先 --watch 挂上这张单，盯单查过一次再按包记；只有一包就不带 --parcel")
        raise ValueError(f"没有 {q} 这一包；这票的子单：" + "、".join(f"{c}（{'、'.join(p.get('skus') or [])}）" for c, p in sorted(s["pkgs"].items())))
    if len(req) > 1:
        raise ValueError(f"这票要寄 {len(req)} 包，记发出要带 --parcel 写是哪一包（子单号或运单号）："
                         + "、".join(f"{p['code']}（{'、'.join(p.get('skus') or [])}）" for p in req)
                         + "；提的人明确不寄的款用 --ship-exclude 记上依据")
    if not req and s.get("pkgs"):
        raise ValueError("这票的款都按决定不寄了，没有要记发出的包；要寄就先 --ship-exclude none")
    return req[0] if req else None


def apply_ship(r, now, address_at=None, address_src=None, shipped=None, shipped_at=None,
               parcel=None, exclude=None, exclude_src=None, sync=None):
    """todo add / note 记拿到地址的时间、应寄范围、发出的凭据。返回 (新的 ship dict, 记进展用的说明)；什么都没写返回 (None, [])。
    sync：盯单（syswatch）交来的 {"pkgs": {...}, "parcels": [{code, skus, track, lo, hi, src}]}"""
    if address_at is None and not address_src and not shipped and not exclude and not sync:
        return None, []
    s, extra = load_ship(r), []
    was_out = s.get("out_at")
    if address_at is not None or address_src:
        src = (address_src or "").strip()
        if address_at is None or not src:
            raise ValueError("--address-at 和 --address-src 要一起写：几时拿到这次的收件地址，凭哪条（他贴地址的 om_…、表行、邮件）")
        if address_at > now + 300:
            raise ValueError(f"拿到地址的时间 {bj(address_at)} 还没到")
        s.update(address_at=address_at, address_src=src)
        s.pop("warned", None)
        extra.append(f"拿到地址 {bj(address_at)}（{src}），{SHIP_DAYS} 个工作日发出的时限到 {bj(add_work(address_at, SHIP_DAYS * DAY))}")
    if exclude:
        if exclude.strip().lower() in ("none", "无"):
            s.pop("exclude", None)
            extra.append("应寄范围恢复成这票全部的款")
        else:
            src = (exclude_src or "").strip()
            if not EXCLUDE_SRC.search(src):
                raise ValueError("--ship-exclude 要带 --exclude-src 写提的人明确说不寄的依据：原话那条 om_…，或决定 / 在办编号 #…")
            if EXCLUDE_BAD.search(src) and not re.search(r"不寄|不发|留单|不要了|取消", src):
                raise ValueError("缺货、待配货、取号报错的包照样要寄，不能排除；只有提的人明确说这款不寄（留单、不要了）才排除")
            skus = [x for x in re.split(r"[,，、\s]+", exclude.strip().upper()) if x]
            s["exclude"] = {**(s.get("exclude") or {}), **{k: src for k in skus}}
            extra.append(f"应寄范围去掉 {'、'.join(skus)}（{src}）")
    if sync:
        if sync.get("pkgs") is not None:
            s["pkgs"] = sync["pkgs"]
        for p in sync.get("parcels") or []:
            got = s.setdefault("parcels", {})
            if p["code"] in got:
                continue
            got[p["code"]] = {k: p.get(k) for k in ("skus", "track", "lo", "hi", "src")}
            extra.append(f"{p['code']}（{'、'.join(p.get('skus') or [])}）已发出：{p.get('src')}，"
                         + (f"{bj(p['lo'])} 还没发、{bj(p['hi'])} 查到已发" if p.get("lo") else f"{bj(p.get('hi'))} 查到已发"))
    if shipped:
        txt = shipped.strip()
        _check_shipped(txt)
        p = _which_pkg(s, parcel)
        code = p["code"] if p else "整件"
        if p and code in (s.get("parcels") or {}) and not shipped_at:
            raise ValueError(f"{code} 已经记过发出了；要补实际揽收时间就带 --shipped-at")
        s.setdefault("parcels", {})[code] = {"skus": (p or {}).get("skus") or [], "track": (p or {}).get("track"),
                                            "lo": shipped_at, "hi": shipped_at or now, "src": txt}
        if code == "整件" or not s.get("pkgs"):
            s.pop("out_at", None)    # 只有一包：照原来按这次记的算
        elif was_out:
            s.pop("out_at", None)    # 补了某一包的实际时间：末包时间重算
        extra.append(f"{'' if code == '整件' else code + ' '}已发出：{txt}（{bj(shipped_at) if shipped_at else bj(now) + ' 记的，实际时间没核实'}）")
    _settle(s, extra)
    if s.get("out_at") and (s.get("out_at") != was_out):
        clock_start = s.get("address_at") or r["created_at"]
        v = verdict(s, add_work(clock_start, SHIP_DAYS * DAY))
        extra.append(f"整件发出：{VERDICT[v]}（时限 {bj(add_work(clock_start, SHIP_DAYS * DAY))}）")
    elif s.get("pkgs") and s.get("parcels") and not s.get("out_at"):
        left = pending_pkgs(s)
        if left and (shipped or (sync and sync.get("parcels"))):
            extra.append("还没发的：" + "、".join(f"{p['code']}（{'、'.join(p.get('skus') or [])}）" for p in left) + "，接着计时")
    return s, extra


def ship_out_now(old, new):
    """这次记完整件刚发出（之前没有）"""
    return bool(new and new.get("out_at") and not (old or {}).get("out_at"))


def ship_done_unmark(u):
    """记了发出之后，系统因为「到时限没发出」判的急件撤掉（签收照常盯单）；提的人说急、别的原因判的不动"""
    return bool(u and u.get("by") == "auto" and re.search(r"还没出库或揽收|还没寄出", u.get("reason") or ""))


def ship_watch(now, dry_run=False):
    """按拿到地址起算的寄件：地址时间没记的叫醒一次去核实；离时限还剩 WARN_LEFT 还没发出的叫醒一次（期限前复查）。
    已经是急件的不再预警（急件本来就 30 分钟看一次），核实地址照样叫。返回 [(id, 为什么)]"""
    out = []
    if not ADDRESS_CLOCK:
        return out
    with store.tx() as c:
        rows = c.execute("SELECT * FROM todos WHERE status='open' AND parked_at IS NULL AND for_open_id IN (%s)"
                         % ",".join("?" * len(ADDRESS_CLOCK)), tuple(ADDRESS_CLOCK)).fetchall()
        for r in rows:
            clock = ship_clock(r)
            if not clock or clock["out_at"]:
                continue
            w = r["waiting_on"] or ""
            if _waits_requester(r, w) or HOLD_OFF.search(w):
                continue
            s, whys, kind = load_ship(r), [], "note"
            if not clock["verified"] and not s.get("verify_asked"):
                s["verify_asked"] = now
                whys.append(f"这件寄件还没记拿到本次收件地址的时间（{r['for_name']} 要拿到地址 {SHIP_DAYS} 个工作日内发出）：去找他给地址的那条消息、表行或邮件，"
                            f"记 `todo note {r['id']} --address-at \"12-16 14:30\" --address-src \"om_…/表行/邮件\"`；"
                            f"查不到就写明查不到。没记之前先按建在办 {bj(clock['start'])} 算，时限 {bj(clock['deadline'])}")
            left = work_secs(now, clock["deadline"])
            if not load(r) and 0 < left <= WARN_LEFT and s.get("warned") != clock["deadline"]:
                s["warned"] = clock["deadline"]
                kind = "urgent"
                whys.append(f"离发出的时限 {bj(clock['deadline'])} 只剩约 {max(1, round(left / 3600))} 个上班小时，还没出库或揽收："
                            f"这一轮查清卡在谁、推一步；预计赶不上就先告诉 {r['for_name']} 卡在哪、预计几时能发")
            if not whys:
                continue
            out.append((r["id"], "；".join(whys)))
            if dry_run:
                continue
            c.execute("UPDATE todos SET ship=?, next_at=MIN(next_at, ?), updated_at=? WHERE id=?",
                      (json.dumps(s, ensure_ascii=False), now, now, r["id"]))
            c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)",
                      (r["id"], now, "system", kind, "；".join(whys)))
    return out


def ship_lines(t):
    """在办提示里寄件时限这一段（codexreply.build_todo_prompt 用）"""
    k = t.get("ship_info")
    if not k:
        return []
    who = t.get("for_name") or "提的人"
    ex = k.get("exclude") or {}
    ex_txt = ("；按决定不寄：" + "、".join(f"{s}（{src}）" for s, src in sorted(ex.items()))) if ex else ""
    if k.get("out_at"):
        v = k.get("verdict")
        tail = {"ontime": f"末包在时限 {k.get('deadline_bj')} 前发出，按时。",
                "late": f"末包晚于时限 {k.get('deadline_bj')}，**逾期发出**：跟{who}说进展时照实说晚了，不说「按时」。",
                "unknown": f"末包的实际时间没核实，不能说按时（时限 {k.get('deadline_bj')}）：去承运商查揽收时间，"
                           f"`todo note {t['id']} --shipped \"凭据\" --parcel <子单> --shipped-at \"12-16 15:20\"` 补上。"}.get(v, "")
        return [f"📦 已发出（{k.get('out_bj')}：{k.get('out_src')}）{ex_txt}。{tail}发出的计时停了，接下来按签收跟进。", ""]
    start = (f"{k.get('start_bj')} 拿到地址（{k.get('src')}）" if k.get("verified")
             else f"拿到地址的时间还没核实，先按建在办 {k.get('start_bj')} 算（核实后 `todo note {t['id']} --address-at … --address-src …`）")
    sent = k.get("sent") or []
    part = ""
    if sent:
        part = ("已发出：" + "、".join(f"{c}（{bj(p.get('hi'))}）" for c, p in sent)
                + "；还没发：" + ("、".join(k.get("todo") or []) or "盯单还没对上") + "。只发了一部分，计时照旧，余下的包接着盯。")
    return [f"📦 **{SHIP_DAYS} 个工作日内发出**（{who}要求拿到地址后 {SHIP_DAYS} 个工作日内发出）：{start}，时限 {k.get('deadline_bj')}{ex_txt}。{part}"
            f"只有实际出库（业务系统的出库记录）或承运商揽收才算发出，取号、面单、提交发货都不算；"
            f"盯单会逐包自动记；自己查到的 `todo note {t['id']} --shipped \"凭据\" --parcel <子单或运单号> --shipped-at \"实际时间\"`（只有一包可不写 --parcel）。"
            f"{who}明确说某款不寄（留单、不要了），`--ship-exclude <SKU> --exclude-src \"原话 om_… / 决定 #…\"`；"
            f"缺货、待配货、取号报错的包照样要寄，不能排除。预计赶不上，先告诉{who}卡在哪、预计几时能发。", ""]


# ---- 判急前核实实际出库 ----
# 底座不带任何业务系统的查询：谁能查到「这票实际出库了没有」，在自己系统仓库的工具里登记一个探针。
#   from odo import rush
#   rush.register_out_probe(lambda r, now: True / False / None)   # r 是 todos 的一行
# 探针用提的人自己的身份只读查；查不成返回 None 或抛错，照没有探针的办法判。
OUT_META = "ship_out:"
OUT_KEEP = 24 * 3600     # 查到已出库的，一天内不再查
OUT_RETRY = 3600         # 没查成的隔一小时再试
OUT_MAX = 3              # 一趟最多查几件；没轮到的这趟先不判，下一趟再查
OUT_PROBES = []


def register_out_probe(fn):
    if fn not in OUT_PROBES:
        OUT_PROBES.append(fn)
    return fn


def ship_out(r, now):
    """这票实际出库了没有：挨个问登记的探针，头一个给出 True / False 的算数；没有探针、都查不成返回 None，照原来的办法判"""
    if not OUT_PROBES:
        return None
    key = f"{OUT_META}{r['id']}"
    old = store.get_meta(key) or {}
    sig = [r["title"], r["waiting_on"], r["watch"] if "watch" in r.keys() else None]
    if old.get("sig") == sig and now - (old.get("at") or 0) < (OUT_KEEP if old.get("out") else OUT_RETRY):
        return old.get("out")
    out = None
    for fn in OUT_PROBES:
        try:
            out = fn(r, now)
        except Exception as e:
            print(f"判急前核实出库没查成 #{r['id']}：{str(e)[:160]}", file=sys.stderr)
            out = None
        if out is not None:
            out = bool(out)
            break
    store.set_meta(key, {"sig": sig, "out": out, "at": now})
    return out


def _check_out(rows, now):
    """出没出库会改变判法的那几件，先查清楚（在事务外面查，别占着库）。返回 ({在办 id: out}, 这趟没轮到的 id)"""
    if not OUT_PROBES:
        return {}, set()
    c, outs, later, n = store.db(), {}, set(), 0
    by_id = {r["id"]: r for r in rows}
    for r in rows:
        target = by_id.get(r["parent_id"]) if r["parent_id"] else r
        if not target or load(target) or bool(judge(c, r, now, out=True)) == bool(judge(c, r, now, out=False)):
            continue
        if n >= OUT_MAX:
            later.add(r["id"])
            continue
        t0 = store.get_meta(f"{OUT_META}{r['id']}")
        outs[r["id"]] = ship_out(r, now)
        n += store.get_meta(f"{OUT_META}{r['id']}") != t0
    return outs, later


def scan(now=None, dry_run=False):
    """自动判急：标上的记一笔、马上到点（代回这一轮告诉提的人一句为什么按急的办）。子项的算到主线上。
    dry_run 只返回会标哪些"""
    now = now or store.now()
    out = []
    outs, later = _check_out(store.db().execute("SELECT * FROM todos WHERE status='open'").fetchall(), now)
    with store.tx() as c:
        rows = c.execute("SELECT * FROM todos WHERE status='open'").fetchall()
        by_id = {r["id"]: r for r in rows}
        for r in rows:
            target = by_id.get(r["parent_id"]) if r["parent_id"] else r
            if not target or load(target) or any(x["id"] == target["id"] for x in out):
                continue
            why = None if r["id"] in later else judge(c, r, now, out=outs.get(r["id"]))
            if not why:
                continue
            if target is not r:
                why = f"子项 #{r['id']} {r['title']}：{why}"
            out.append({"id": target["id"], "title": target["title"], "for_name": target["for_name"], "reason": why})
            if dry_run:
                continue
            u = {"by": "auto", "reason": why, "since": now}
            c.execute("UPDATE todos SET urgent=?, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (dump(u), now, now, target["id"]))
            c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)",
                      (target["id"], now, "system", TELL,
                       f"系统判成急件：{why}。这一轮先告诉 {target['for_name']} 一句为什么按急的办，再接着推"))
    return out


def maybe_scan(now):
    """代回认领时顺手跑：上班时间、隔 SCAN_GAP 秒一次；ODO_URGENT_AUTO=off 关掉"""
    if (os.environ.get("ODO_URGENT_AUTO") or "on").lower() in ("0", "off", "no", "false") or not _in_work(now):
        return []
    last = store.get_meta("urgent_scan_at") or 0
    if now - last < SCAN_GAP:
        return []
    store.set_meta("urgent_scan_at", now)
    got = scan(now)
    ship_watch(now)
    return got


def prompt_lines(t, now=None):
    """在办提示里急件这一段（codexreply.build_todo_prompt 用）"""
    u = t.get("urgent_info")
    if not u:
        return []
    now = now or store.now()
    who = t.get("for_name") or "提的人"
    head = ("⚡ **急件**（" + ("系统" if u.get("by") == "auto" else "按提的人的话") + f" {bj(u.get('since'))} 标的：{u.get('reason')}）")
    lines = [head,
             f"- **双边同步**：头一回去问某个人（物流、仓库、审批人……）时写明这件急、为什么急、哪天前要（用{who}给的期限）；"
             "已经问过的人（下面「在等的」里有他）再找他（追问、按他说的试了、报新号），多急、哪天要、为什么急都不再说，"
             "只说新出的和要他做的（不然每条都带一遍「××日前送到」）；"
             f"给{who}只说有结果的（办成、办不成、货齐了要{who}核）和要{who}定的（换不换人）；被问的人的中间话（「稍等」「我看看」、截图）不转告，"
             f"刚找过{who}、{who}还没回的，一小时内系统不让你再找（要{who}定的除外）。{who}改了说法、补了信息，当轮同步给被问的人。"
             f"问完记 `todo note {t['id']} --urgent-ask <那条 om_…>`。同时等好几个人的（物流、仓库、调货、审批……），**每个人那条都记上**"
             f"（`--urgent-ask om_a,om_b`，系统各盯各的）；表格里挂着「待处理」等别人动手的也算在等人，不按平常「两个工作日不催」办。"
             f"他回的只对上一部分（「已调」只对上一款），没对上的当轮接原问话再问一句、照样记上。",
             f"- 下次查看系统最多给隔 {CAP_MIN} 分钟（写得更晚会被压回来）；隔夜的明早一开门先跑。",
             f"- 问出去 {URGE_MIN} 分钟没回就应用内加急一次；加急后 {SWAP_MIN} 分钟还没回，问{who}一句要不要换个人问，"
             "同时说清卡在谁、等了多久，带上这件问过谁、各自怎么答（谁说做不了、谁指了路给谁），说你想换谁；被问的人指过路的，直接去找他指的人，不用问。系统会到点叫醒你。"
             f"{who}点的人已经说过做不了，别搬「{who}说换你」压给他，把他的原话带回给{who}重新定。",
             f"- 追这件就 `--reply-to` 接原问话。他没回这条，别的事也照常找他，跟这条隔开一小时就行，不用等他回。",
             f"- 不急了（{who}说不急、事情办成了一半剩下的不赶）：`todo note {t['id']} --urgent none --text …`。"]
    if u.get("by") == "auto":
        lines.append(f"- 这是系统判的急件：{who}还不知道的话，这一轮先告诉{who}一句「这件卡了××，我按急的办了」，"
                     "再接着推；判错了（其实在正常等、定好了日子）就 `--urgent none` 写清为什么，复盘时会看。")
    t_dt = _dt(now)
    if (t_dt.hour, t_dt.minute) >= EOD:
        lines.append(f"- 现在已过 {EOD[0]}:{EOD[1]:02d}：没办完的，下班前告诉{who}卡在谁、等了多久、明早几点接着；已经说过、之后没新情况的不重复。")
    c = store.db()
    for a in asks(u):
        said = _reply_text(c, a.get("chat"), a.get("at") or 0, a["om"]) if a.get("answered_at") else None
        lines.append(f"- 在等的：{_chat_name(c, a['chat']) if a.get('chat') else ''} {a['om']}（{bj(a.get('at'))} 发出，多急已跟他说过）"
                     + (f"，对方 {bj(a['answered_at'])} 有回应了" + (f"：「{said}」" if said else "") if a.get("answered_at") else "，对方还没回")
                     + (f"；{bj(a['urged_at'])} 到了加急的点" if a.get("urged_at") else "")
                     + (f"；{bj(a['swap_at'])} 到了问要不要换人的点" if a.get("swap_at") else "") + "。")
    if not pending_asks(u):
        lines.append("- 现在没有在等谁回的问话：卡点要是在别人那里（调货、审批、物流），去问、记 `--urgent-ask`，别空等。")
    return lines + [""]


def report(days=7, now=None):
    """复盘用：这几天标过急件的在办，谁标的、为什么、标了多久、结果怎样、有没有被判错撤掉"""
    now = now or store.now()
    c = store.db()
    cut = now - days * 86400
    out = []
    ids = [x["todo_id"] for x in c.execute(
        """SELECT DISTINCT todo_id FROM todo_logs WHERE at>=? AND (kind IN ('urgent', 'urgent_tell') OR text LIKE '%按急件办%' OR text LIKE '%不再按急件办%'
           OR text LIKE '%系统判成急件%')""", (cut,))]
    for tid in ids:
        r = c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
        if not r:
            continue
        marks = [dict(at=bj(x["at"]), by=x["by_owner"], text=x["text"][:300]) for x in c.execute(
            """SELECT * FROM todo_logs WHERE todo_id=? AND at>=? AND (kind IN ('urgent', 'urgent_tell') OR text LIKE '%急件%' OR text LIKE '%下班前必报%'
               OR text LIKE '%没回：%') ORDER BY at""", (tid, cut))]
        out.append({"id": tid, "title": r["title"], "for_name": r["for_name"], "status": r["status"],
                    "urgent_now": load(r), "closed_bj": bj(r["closed_at"]), "result": r["result"], "marks": marks})
    return {"days": days, "count": len(out), "by_auto": sum(1 for x in out if any("系统判成急件" in m["text"] for m in x["marks"])),
            "todos": out}
