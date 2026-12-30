"""回晚了交代一句（主人 12-01：有人说 Odo 反应慢；等待是有意留的，那就像人一样说一句刚才在做什么）。

分两半：
- wait_info 在服务端上算（pending.py）：他从哪条开始等、这段时间 Odo 真的在忙哪几类事（agent_runs）、最近交代过没有。
- lines 在本机拼进提示（codexreply.py）：告诉 Codex 等了多久、该不该交代、能说什么。话由 Codex 自己写，不套模板。

能说的只有运行记录里真有的事，只说类别，不说是谁的、什么单（别人的事不外传）；没有记录就只说回晚了，不编开会、吃饭这类理由——
同事知道 Odo 是 AI，运行记录里也看得到那段时间在跑什么，编的一对就穿。
"""
import datetime
import re

TIER1 = 10 * 60
TIER2 = 20 * 60
BURST = 30 * 60            # 他连着发的几条，隔不到这么久算同一阵，从第一条算起
EXPLAINED = 3 * 3600       # 这段时间里交代过一次就不再说
MIN_RUN = 30               # 秒：跟等待重叠不到这么久的不算在忙
STALE_RUN = 2 * 3600       # 没记结束的（进程断过），开跑超过这么久不算
DOING = {"reply": "在回其他同事", "system": "在回其他同事", "group": "在群里处理事情",
         "todo": "在跟进手上的事", "handoff": "在跟进手上的事", "job": "在跑每天要看的那些数据和进度"}
OFF = ("morning", "night", "lunch")   # 下班后、深夜来的：隔夜正常；午休来的前台当场说过 12 点半回来办（主人 12-01），都不用交代
SAID = re.compile(r"久等|等了?会儿|等了?这么久|回晚|回得?慢|刚才?(一直)?在(忙|回|跟|群里|处理|跑|查|看|翻)|刚看到|才看到|刚忙完|漏看|花了点时间|[翻查看]了(好)?一?会儿")
_BJ = datetime.timezone(datetime.timedelta(hours=8))


def wait_from(user_ms, last_ms):
    """从哪一刻开始等（毫秒）：last_ms 往前，挨得近的几条算同一阵"""
    start = last_ms
    for t in sorted((t for t in user_ms if t < last_ms), reverse=True):
        if start - t > BURST * 1000:
            break
        start = t
    return start


def doing(chat_id, start, end):
    """start–end（秒）之间 Odo 真的在忙的几类事，重叠久的在前，最多两类；这段对话自己的不算"""
    from . import runs
    spent = {}
    for r in runs.db().execute("""SELECT agent, chat_id, started_at, ended_at FROM agent_runs
                                  WHERE started_at<? AND (ended_at>? OR ended_at IS NULL)""", (end, start)).fetchall():
        what = DOING.get(r["agent"])
        if not what or (r["chat_id"] and r["chat_id"] == chat_id):
            continue
        if r["ended_at"] is None and end - r["started_at"] > STALE_RUN:
            continue
        sec = min(end, r["ended_at"] or end) - max(start, r["started_at"])
        if sec >= MIN_RUN:
            spent[what] = spent.get(what, 0) + sec
    return sorted(spent, key=lambda k: -spent[k])[:2]


def wait_info(chat_id, user_ms, last_ms, odo_said, now):
    """odo_said：[(毫秒, 文字)] 这段对话里 Odo 最近说的。now 秒"""
    start = wait_from(user_ms, last_ms)
    said = any(now * 1000 - t <= EXPLAINED * 1000 and SAID.search(x or "") for t, x in odo_said)
    return {"from_ms": start, "doing": doing(chat_id, start // 1000, now), "explained": said}


def _hm(sec):
    return datetime.datetime.fromtimestamp(sec, _BJ).strftime("%H:%M")


def lines(item, overlap=False):
    """提示里那几行。每次都给两个时刻：接手时没到 10 分钟，查完才到的也要交代"""
    w = item.get("wait")
    if not w or item.get("due_why") == "immediate" or item.get("reason") in ("reflect", "owner_followup", "owner"):
        return []
    if overlap or w.get("explained") or item.get("due_why") in OFF:
        return []   # 漏看的有自己的说法；刚交代过的、隔夜的不说
    start = w["from_ms"] // 1000
    out = ["", f"【等了多久】他从北京时间 {_hm(start)} 开始等，{_hm(start + TIER1)} 满 10 分钟，{_hm(start + TIER2)} 满 20 分钟。发之前看一眼现在几点，"
               "没满 10 分钟就当没这回事，直接答；满了照 codex/wording.md「回晚了」交代半句。"]
    if w.get("doing"):
        out.append(f"等的这段时间你真的{'、'.join(w['doing'])}，只能说这几类，不带人名、单号。")
    else:
        out.append("接手前没有别的事的记录，只说回晚了，别编在忙什么。要是时间花在查他这件事上，可以说查这个花了点时间。")
    return out


# 上班啦 / 下班啦
CLOCK_IN = re.compile(r"上班啦|上班了|开工|早呀|早上好|早安")
CLOCK_OUT = re.compile(r"下班啦|下班了|收工|明早|明天上班|周一上班|下周一")
OFF_SOON = 15 * 60   # 20:00 前这么久里回的，也算快下班


def _said_today(item, pat, now):
    today = datetime.datetime.fromtimestamp(now, _BJ).strftime("%m-%d")
    return any(m.get("who") == "Odo" and (m.get("at") or "").startswith(today) and pat.search(m.get("text") or "")
               for m in item.get("recent") or [])


def shift_lines(item, now=None):
    """下班后、周末来的，上班后第一句带「上班啦」；下班后还在回（急的、正聊着的）或快下班时回的，结尾带「下班啦」。同一个人一天各一次"""
    from . import workhours
    if item.get("reason") in ("reflect", "owner_followup", "owner"):
        return []
    import time
    now = int(now or time.time())
    t = datetime.datetime.fromtimestamp(now, _BJ)
    why = item.get("due_why")
    if why == "morning" and workhours.in_work_hours(t) and not _said_today(item, CLOCK_IN, now):
        return ["", "【上班啦】他是下班后、周末给你发的，你现在刚上班。开头先半句带过「Odo 上班啦～」（每次换个说法：「早呀，Odo 上班啦」「开工啦」），"
                    "紧跟着答他的事；不道歉、不解释昨晚为什么没回。他说的是急事、坏消息，就只说「早上才看到」，马上接结果。"]
    if why == "overtime":
        return ["", "【加班】他是下班后 / 午休时来的，前台跟他说过「急的话说一声，我加班帮你做」，他接着回了话（没说不急）。"
                    "现在就把他的事办完，开头不用再说下班、午休，也别问「真的急吗」；办不完说清楚卡在哪、几点接着办。"
                    "他回的要是「那明天吧」这类意思，回一句好、到点再办就行。"]
    if why == "lunch" and workhours.in_work_hours(t) and not workhours.in_lunch(t):
        return ["", "【午休回来】他是午休时来的，前台当场跟他说过「12 点半回来就弄」。开头半句「回来啦～」之类带过（每次换个说法），紧跟着答他的事；不道歉、不说回晚了。"]
    end = t.replace(hour=workhours.WORK_END[0], minute=workhours.WORK_END[1], second=0, microsecond=0)
    late = not workhours.in_work_hours(t) or (workhours.is_workday(t.date()) and 0 <= (end - t).total_seconds() <= OFF_SOON)
    if late and why in ("urgent", "talking", "now", "busy") and not _said_today(item, CLOCK_OUT, now):
        nxt = workhours.next_work_start(t + datetime.timedelta(seconds=OFF_SOON + 60))
        day = "明早" if (nxt.date() - t.date()).days == 1 else f"{nxt.month} 月 {nxt.day} 日早上"
        return ["", f"【下班啦】现在是下班时间或快下班了（下个上班是 {day} 9:00）。这件事答完、或者话还没聊完，结尾补半句「Odo 要下班啦，{day}上班接着看～」之类（每次换个说法）；"
                    "他还在等你办的事，说清楚上班后第一件就办。他说急、还在等结果的，别用下班推掉：能办完的办完再说，办不完的说清楚卡在哪、什么时候接着办。"
                    "不说「晚上也可以随时找我」。只是道谢、说好的，就回一句「下班啦，明天见～」。"]
    return []
