"""上班时间与「什么时候回」（人不会 24 小时在线）。

- 上班时间：北京时间工作日 9:00–20:00（主人 12-01 从 18:30 调晚）。
- 正聊着的、说急的、下班提示后他说要办的：对方说完固定等 20 秒就接（CHAT_DELAY，够他连着发完几条），不加读消息的时间
  （主人 12-21：上班时间的私聊七成多是正聊着，原来光这段等待中位就 50 秒，发截图还要再多等半分钟到两分半）。
- 上班时间里新开的话题：也是说完固定等 20 秒，不加读消息的时间（原来 20–75 秒再加读图读文件，中位要等一分钟）。
- 下班后、周末、法定节假日来的：留到下一个上班时段，9:00 之后再晚 0–30 分钟（按 message_id 固定），不一开门全回；
  急的（话里有「急」「马上」「urgent」……）照回；20:00 前后正聊着的（Odo 30 分钟内刚在这个会话说过话，或在群里跟他本人说过话、他刚点过 Odo 的卡片）接着聊完。
- 午休 12:00–12:30 来的：留到 12:30 后再晚 0–10 分钟接（主人 12-01：前台当场说「在午休，12 点半回来弄，急的话说一声」，就得真等到 12 点半；12-02 从 13:30 提前到 12:30；
  以前是晚 5–20 分钟）；急的、正聊着的照常。
- 下班后、午休来的正事，前台（frontdesk.off_hours_notice）当场回一句「下班啦 / 在午休，急的话说一声我加班帮你做」（主人 12-01）；
  他接着说要、说急，就当场办（reply_due 的 wants_now → "overtime"）；说不急、明天弄，照旧留到上班。
- 「在忙」（busy_blocks）：每个工作日随机一两段、每段 15–30 分钟，这期间来的等忙完再接；急的、正聊着的照常（主人 11-25）。
  不想要就在服务端的环境变量里设 ODO_BUSY=0。
- 深夜 23:00–7:30：急的也留到 7:30 后再回，23 点后也不算正聊着（主人 11-25：凌晨三点秒回急事，真人睡着呢）。

工作日看国务院每年 11 月发的《关于 X 年部分节假日安排的通知》：HOLIDAYS 是放假的日子，MAKEUP_WORKDAYS 是调休上班的周末。
表里没有的年份按周一到周五算（is_known_year 返回 False）——每年 11 月通知出来后把下一年补进来。
"""
import datetime
import hashlib
import os
import re
import zlib

BJ = datetime.timezone(datetime.timedelta(hours=8))
WORK_START, WORK_END = (9, 0), (20, 0)
MORNING_SPREAD = 30 * 60   # 早上留下来的，9:00 之后再晚 0–30 分钟
TALKING = 30 * 60          # Odo 30 分钟内在这个会话说过话，算正聊着
CHAT_DELAY = 20            # 秒：对方说完只等这么久，够他连着发完几条（主人 12-21；12-22 起新话题也一样）
URGENT = re.compile(r"急|马上|立刻|立即|尽快|赶紧|救命|今晚|现在就|等着要|来不及|asap|urgent|emergency", re.I)


LUNCH_START, LUNCH_END = (12, 0), (12, 30)   # 主人 12-02 从 13:30 提前
LUNCH_SPREAD = 10 * 60   # 秒：午休来的，12:30 之后再晚 0–10 分钟


def _days(*spans):
    out = set()
    for a, b in spans:
        d, e = datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)
        while d <= e:
            out.add(d)
            d += datetime.timedelta(days=1)
    return out


# 国办发明电〔2026〕10 号（2026-11-05 发布）：2027 年部分节假日安排
HOLIDAYS = _days(
    ("2027-01-01", "2027-01-03"),   # 元旦
    ("2027-02-05", "2027-02-13"),   # 春节
    ("2027-04-03", "2027-04-05"),   # 清明
    ("2027-05-01", "2027-05-05"),   # 劳动节
    ("2027-06-09", "2027-06-09"),   # 端午
    ("2027-09-15", "2027-09-15"),   # 中秋
    ("2027-10-01", "2027-10-07"),   # 国庆
)
MAKEUP_WORKDAYS = {datetime.date.fromisoformat(d) for d in (
    "2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09",
)}
KNOWN_YEARS = {2026, 2027}   # 2026 年剩下的日子（11 月底起）没有假期也没有调休


def is_known_year(year):
    return year in KNOWN_YEARS


def is_workday(d):
    """d 是 date 或 datetime（北京时间）：法定节假日不上班，调休的周末上班，其余周一到周五上班"""
    d = d.date() if isinstance(d, datetime.datetime) else d
    if d in HOLIDAYS:
        return False
    if d in MAKEUP_WORKDAYS:
        return True
    return d.weekday() < 5


def day_kind(d):
    """给人看的：工作日 / 周末 / 法定节假日 / 调休上班"""
    d = d.date() if isinstance(d, datetime.datetime) else d
    if d in HOLIDAYS:
        return "法定节假日"
    if d in MAKEUP_WORKDAYS:
        return "调休上班"
    return "工作日" if d.weekday() < 5 else "周末"


def in_work_hours(now):
    return is_workday(now) and WORK_START <= (now.hour, now.minute) < WORK_END


def in_lunch(now):
    return is_workday(now) and LUNCH_START <= (now.hour, now.minute) < LUNCH_END


def next_work_start(t):
    """t（含）之后最近的上班开始时间；t 在上班时间里就返回 t"""
    t = t.astimezone(BJ)
    if in_work_hours(t):
        return t
    d = t.replace(hour=WORK_START[0], minute=WORK_START[1], second=0, microsecond=0)
    if (t.hour, t.minute) >= WORK_START:
        d += datetime.timedelta(days=1)
    while not is_workday(d):
        d += datetime.timedelta(days=1)
    return d


def last_off_start(now):
    """now 之前（含）最近一次下班的时刻：用来把「留到早上」的消息也算进待回窗口"""
    now = now.astimezone(BJ)
    d = now.replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0)
    while d > now or not is_workday(d):
        d -= datetime.timedelta(days=1)
    return d


def reply_delay(message_id):
    """「在忙」结束后再过多久接（秒）：每条固定落在 ODO_REPLY_DELAY（默认 20-75）里的某一秒，不一起回"""
    lo, _, hi = (os.environ.get("ODO_REPLY_DELAY") or "20-75").partition("-")
    try:
        lo, hi = int(lo), int(hi or lo)
    except ValueError:
        lo, hi = 20, 75
    if hi <= lo:
        return lo
    return lo + zlib.crc32((message_id or "").encode()) % (hi - lo + 1)


NOT_URGENT = re.compile(r"不(太|是很|用|着|怎么)?(着)?急|不赶|没那么急|慢慢来|不用加班|别加班|明天(再|弄|做|办|也行|就行|都行|也可以)|"
                        r"等你上班|上班(了)?(再|后)(弄|做|办|说|看)|下午(再|弄|做|办)|不用现在")


JUST_ACK = re.compile(r"^(好的?|好嘞|好滴|好哒|ok|okay|嗯+|嗯嗯|收到|行|可以|没问题|谢谢|多谢|辛苦了?|麻烦了|那就这样)[\s啦呀哈哦噢吧~～!！。.,，]*$", re.I)


def says_not_urgent(texts):
    """「不急」「明天弄就行」「等你上班」，或只回了句「好的」「收到」：他看了 Odo 的下班提示后不用加班"""
    texts = [t for t in texts if (t or "").strip()]
    return any(NOT_URGENT.search(t) for t in texts) or all(JUST_ACK.match(t.strip()) for t in texts)


def is_urgent(texts):
    """话里说急（「不急」「不着急」不算）"""
    return any(URGENT.search(NOT_URGENT.sub("", t or "")) for t in texts)


NIGHT_START, NIGHT_END = (23, 0), (7, 30)   # 深夜：急的也不回，23 点后也不算正聊着（主人 11-25）
BUSY_LEN = (15 * 60, 30 * 60)                # 每天一两段「在忙」，每段 15–30 分钟


def in_night(t):
    return (t.hour, t.minute) >= NIGHT_START or (t.hour, t.minute) < NIGHT_END


def busy_blocks(day):
    """这一天的「在忙」时段（开会、走开、手上有事）：工作日上午、下午各可能一段，按日期固定，每段 BUSY_LEN。
    主人 11-25：上班时间条条两分钟内回、从来不忙，本身就不像人。ODO_BUSY=0 关掉"""
    if os.environ.get("ODO_BUSY", "1") == "0" or not is_workday(day):
        return []
    d = day.date() if isinstance(day, datetime.datetime) else day
    h = int(hashlib.sha1(f"busy|{d.isoformat()}".encode()).hexdigest(), 16)
    windows = [((9, 40), (11, 0)), ((14, 0), (17, 0))]   # 开始时间落在这两个区间里，避开刚上班、午休和快下班
    pick = [windows[(h >> 3) & 1]] if h % 2 == 0 else windows
    out = []
    for i, ((sh, sm), (eh, em)) in enumerate(pick):
        span = (eh * 60 + em) - (sh * 60 + sm)
        start_min = sh * 60 + sm + (h >> (8 + i * 12)) % span
        length = BUSY_LEN[0] + (h >> (40 + i * 12)) % (BUSY_LEN[1] - BUSY_LEN[0] + 1)
        start = datetime.datetime.combine(d, datetime.time(start_min // 60, start_min % 60), BJ)
        out.append((start, start + datetime.timedelta(seconds=length)))
    return out


def _busy_until(t):
    for a, b in busy_blocks(t):
        if a <= t < b:
            return b
    return None


def _next_morning(t, start=NIGHT_END):
    """t 之后最近的 start 钟点（深夜急事留到 7:30 再回）"""
    d = t.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
    if d <= t:
        d += datetime.timedelta(days=1)
    return d


def reply_due(msg_ms, message_id, texts=(), last_odo_ms=0, immediate=False, wants_now=False):
    """返回 (几点接（毫秒）, 为什么)。为什么：now 上班时间 / lunch 留到午休结束 / busy 正在忙 / urgent 急的照回 / talking 正聊着 /
    overtime 下班提示后他说要加班办 / night 深夜急事留到早上 / morning 留到上班 / immediate。
    wants_now：他在回 Odo 的下班 / 午休提示，而且没说不急（pending 判断）——当场办，深夜照样留到早上"""
    if immediate:
        return msg_ms, "immediate"
    quick = CHAT_DELAY * 1000
    t = datetime.datetime.fromtimestamp(msg_ms / 1000, BJ)
    night = in_night(t)
    talking = bool(last_odo_ms and msg_ms - last_odo_ms <= TALKING * 1000) and not night
    urgent = is_urgent(texts)
    if wants_now and not night:
        return msg_ms + quick, "overtime"
    if in_work_hours(t):
        if talking or urgent:
            return msg_ms + quick, "talking" if talking else "now"
        if in_lunch(t):
            end = t.replace(hour=LUNCH_END[0], minute=LUNCH_END[1], second=0, microsecond=0)
            return int(end.timestamp() * 1000) + zlib.crc32(("l" + (message_id or "")).encode()) % LUNCH_SPREAD * 1000, "lunch"
        due = datetime.datetime.fromtimestamp((msg_ms + quick) / 1000, BJ)
        end = _busy_until(t) or _busy_until(due)
        if end:
            return int(end.timestamp() * 1000) + reply_delay(message_id) * 1000, "busy"
        return msg_ms + quick, "now"
    spread = zlib.crc32(("m" + (message_id or "")).encode()) % MORNING_SPREAD
    if urgent and not night:
        return msg_ms + quick, "urgent"
    if talking:
        return msg_ms + quick, "talking"
    if urgent:   # 深夜的急事：真人睡了，早上 7:30 起来看到再回
        return int(_next_morning(t).timestamp() * 1000) + spread * 1000, "night"
    start = next_work_start(t)
    return int(start.timestamp() * 1000) + spread * 1000, "morning"
