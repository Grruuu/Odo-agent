"""定时任务的前置检查：先用代码查，能直接办完或确实没事，就不起模型。

任务文件开头写 `precheck: <名字> [参数…]`，名字只认这里 CHECKS 登记的（任务文件 Codex 能改，不许写成任意命令）。
每个检查返回：
    {"skip": True,  "result": "结果行"}        不起模型，这次任务算跑完
    {"skip": False, "note": "给 Codex 的前情"}  照旧交给 Codex，提示里带上查到哪、动过什么
拿不准就交回 Codex；检查自己出错也一样（run 兜底），不会因为这一步漏跑任务。

自带的只有一个，别的照它登记自己的（见 CHECKS）：
    group-quiet <oc_…>      上一个工作日以来群里没人说话就跳过
"""
import datetime
import json
import os

from . import botconfig

BJ = datetime.timezone(datetime.timedelta(hours=8))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = "precheck"      # 代回 state 里的一格：{"seen": 上次 Codex 看过群消息的时间, …各检查自己 save 的}


class Check(RuntimeError):
    """查到一半觉得该交给 Codex：话就是给它看的前情"""


def _json(r, what):
    try:
        d = json.loads(r.stdout or "")
    except ValueError:
        d = None
    if r.returncode or d is None or (isinstance(d, dict) and d.get("status") == "failed"):
        raise Check(f"{what}没成：{((d or {}).get('message') if isinstance(d, dict) else '') or (r.stderr or r.stdout or '').strip()[-300:]}")
    return d


def _said(odo, who, days):
    """别人说的话 [(会话, 时间, 谁, 内容)]，机器人自己的、别的智能体的不算"""
    d = _json(odo("digest", "--days", str(days), "--person", who), "翻聊天记录")
    out = []
    for c in d["conversations"]:
        for m in c.get("messages") or []:
            if m.get("who") not in ("Odo", botconfig.NAME) and not m.get("bot"):
                out.append((c.get("chat_id"), m["at"], m.get("who") or "?", m.get("text") or ""))
    return out


def group_quiet(args, st, odo, now):
    from .workhours import is_workday
    day, n = now.date() - datetime.timedelta(days=1), 1
    while not is_workday(day):
        day, n = day - datetime.timedelta(days=1), n + 1
    said = _said(odo, args[0], n + 1)
    if said:
        return {"skip": False}
    return {"skip": True, "result": "不用回｜不用回 群里没新消息"}


# 名字 → (函数, 要几个参数)。函数签名 f(args, st, odo, now)：
#   args 任务文件里名字后面的参数；st 上次存的状态（返回里带 "save": {…} 会并进去）；
#   odo(*命令行, timeout=…) 跑一条 odo 命令，返回 CompletedProcess；now 北京时间。
# 自己的任务照 group_quiet 写一个函数、在这里登记；只为某个业务系统服务的检查，逻辑放它自己的仓库，这里只调它的工具。
CHECKS = {"group-quiet": (group_quiet, 1)}
READS_GROUP = ()   # 这几个检查交给 Codex 跑完后，算它看过群消息了（检查里用 st["seen"] 判断群里有没有新消息的，登记在这）
WRITES = ()        # 这几个检查自己会动业务后台：查到一半出错，要提醒 Codex 先核对再办


def run(spec, st, odo, now=None):
    """跑一个检查。出什么错都交回 Codex"""
    name, *args = (spec or "").split()
    if name not in CHECKS or len(args) != CHECKS[name][1]:
        return {"skip": False, "error": f"不认识的前置检查：{spec}"}
    now = now or datetime.datetime.now(BJ)
    try:
        return CHECKS[name][0](args, st or {}, odo, now)
    except Check as e:
        return {"skip": False, "note": str(e)}
    except Exception as e:
        return {"skip": False, "error": f"{type(e).__name__}：{str(e)[:300]}",
                "note": "系统查到一半出错，后台动没动过不确定，先核对再办。" if name in WRITES else ""}


def note_lines(res):
    return ["", f"【系统先查过】{res['note']}"] if res.get("note") else []
