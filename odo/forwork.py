"""替人去找第三个人之前，写明为哪件工作（与 triage.py 事类权限矩阵收口）。

防的是：同事闲聊问一句「某某今天找过谁吗」「他们各自做了几个」，机器人就去私聊问了好几个人。
回放真实的第三人私聊也看得到：相当一部分没有任何单号，里面有认错、撤消打扰、致谢、单向赞赏转达，这些不能误伤。

规则：
  - 发给主人、发到群里、接着原消息说（--reply-to）、排着晚点发、定时/复核/转交、非 Codex 会话：一律不拦；
  - 本轮思考卡（think --kind non_work）已定性为非工作：只放行一句都没在问的道谢、认错、转达夸奖，其余硬拦
    （话里碰巧有编号、前面加了客气话、标了 --intent correction 都不算）；
  - 认错/撤消/致谢/纯单向赞赏（--intent correction|decline 或无任何提问/派活的撤消致谢）：放行，避免误伤；
  - 本轮思考卡（think --work "…"）已写明工作事由：自动继承，不用每条消息重复传 --work；
  - 话里带着真实单号、运单号的，本身已写明是哪件工作，照发（排除 GPT520 / 202612 这类伪编号）；
  - 话里有真实单号的，--work 写短了也照发；正在办的在办（或 --work 里写的在办号）本身是发货、付款这类业务的，
    拿它的标题当事由，不用再写一遍（只因为 --work 写了个在办号就拦下正事，是误拦）；
  - 其余向第三人发消息要写 --work「哪张单、哪个项目、哪件事（或转达哪项功能反馈）」，没写或写的是闲聊/好奇，退出码 6 不发。
"""
import os
import re
import sys

from . import store, triage
from .ownership import CODE_RX, SKU_RX, _person

AGENTS = ("reply", "group", "todo")
MIN = 6
CHATTER = triage.CHATTER_RX
TYPE = "forwork.note"
NON_WORK = "本轮已定性为非工作（non_work），不替人去问第三个人"
# 话里写没写具体的业务编号：单号、货号（ownership.py 的 CODE_RX / SKU_RX）、真实 8+ 位运单号（EX77310024CN）
_TECH_NOISE = re.compile(r"^(?:GPT|LLM|API|IOS|SDK|URL|SQL|HTTP|HTTPS|JSON|HTML|CSS|UTF|MAC|WIN|APP|Q|FY|V)\d+$", re.I)
_PART_OR_TRACK = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:YT|SF|UL|TBA|DA|1Z|JD|JJD|EV|RM|DPD|UPS|USPS|DHL|FEDEX)[A-Z0-9]{6,}"
    r"|[A-Z]{2}\d{8,}[A-Z]{0,2}"                    # EX77310024CN
    r"|\d{8,}[A-Z]{2}"                              # 77310024CN
    r"|\d{10,}"                                     # 10 位以上纯数字运单号（排除 202612 这类 6 位日期）
    r")(?![A-Za-z0-9])"
)


def named(text):
    t = re.sub(r"https?://\S+|\bo[mucn]_\w+", " ", text or "")
    if CODE_RX.search(t):
        return True
    if any(not _TECH_NOISE.fullmatch(m.group(0)) for m in SKU_RX.finditer(t)):
        return True
    return bool(_PART_OR_TRACK.search(t))


def bad(work):
    """写的这句算不算写明了哪件工作：算返回 None，不算返回原因"""
    w = re.sub(r"\s+", "", work or "")
    if not w:
        return "没写为哪件工作问"
    if triage.is_chatter(w):
        return f"写的是「{work.strip()[:40]}」，这不是工作"
    if len(w) < MIN or re.fullmatch(r"(?:在办)?#?\d{1,7}", w):
        return f"「{work.strip()}」太短，看不出是哪件工作"
    return None


def _run(run_id):
    if not run_id:
        return None
    from . import runs
    r = runs.db().execute("SELECT agent, subject, chat_id, message_id, todo_ids FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    return dict(r) if r else None


def _own(run, chats, opens):
    """这一轮本来就是跟他说的：回他的话、他在群里说的那条、他提的在办、转交给他的"""
    if run["chat_id"] and run["chat_id"] in chats:
        return True
    c = store.db()
    if run["message_id"]:
        m = c.execute("SELECT sender_id FROM messages WHERE message_id=?", (run["message_id"],)).fetchone()
        if m and m["sender_id"] in opens:
            return True
    if run["agent"] != "todo":
        return False
    from . import onemessage, runs
    from .todos import HANDOFF_PREFIX
    todos = runs.todos_of(run)
    if todos:
        return all(t["title"].startswith(HANDOFF_PREFIX) for t in todos) or any(t["for_open_id"] in opens or t["chat_id"] in chats for t in todos)
    return onemessage.named(onemessage.MANY.sub("", run["subject"] or "")) in opens   # 没记编号的几件合办，按名字认


def _noted(run_id, key):
    from . import runs
    return bool(runs.db().execute("SELECT 1 FROM agent_events WHERE run_id=? AND type=? AND tool=?", (run_id, TYPE, key)).fetchone())


def _todo_work(run, work):
    """正在办的那件（或 --work 写的在办号）是有实物、有单号的业务，标题就是事由；打听人的那种在办不算"""
    from .rush import BUSINESS
    hit = re.fullmatch(r"(?:在办)?\s*#?(\d{1,6})", (work or "").strip()) or (run["agent"] == "todo" and re.match(r"#(\d+)", run["subject"] or ""))
    t = hit and store.db().execute("SELECT title, kind FROM todos WHERE id=?", (int(hit[1]),)).fetchone()
    if not t or t["kind"] in ("non_work", "ack") or not (BUSINESS.search(t["title"] or "") or named(t["title"])):
        return None
    return f"#{hit[1]} {t['title']}"


def check(to, text, work, reply_to=None, run_id=None, intent=None):
    """该拦返回原因；照发返回 None（写了 --work 或从思考卡继承的顺手记下）"""
    run = _run(run_id)
    if not run or run["agent"] not in AGENTS or reply_to:
        return None
    who = _person(to)
    if not who or _own(run, *who):
        return None
    rt = triage.current(run_id)
    if rt.get("kind") == "non_work":
        # 道谢、认错、转达夸奖照发；话里有一句在问就拦，标了 --intent correction 也一样
        return None if triage.is_courtesy_or_closure(text) else NON_WORK
    if triage.is_courtesy_or_closure(text, intent=intent):
        return None
    key = sorted(who[1])[0]
    work, card = (work or "").strip(), (rt.get("work") or "").strip()
    eff_work = card if work and card and bad(work) and not triage.is_chatter(work) else work or card
    if bad(eff_work) and not triage.is_chatter(eff_work):
        if named(text) or (not eff_work and _noted(run_id, key)):
            return None
        if not triage.is_chatter(text):
            eff_work = _todo_work(run, eff_work) or eff_work
    why = bad(eff_work)
    if not why:
        from . import runs
        runs.event(run_id, TYPE, key, detail=eff_work, agent=run["agent"])
    return why


def gate(a, text):
    from . import owner, think
    to = getattr(a, "to", None)
    if not to or owner.current() != "codex" or os.environ.get("ODO_DEFERRED") == "1":
        return
    intent = getattr(a, "intent", None) or (think.latest(to) or {}).get("intent")
    why = check(to, text, getattr(a, "work", None), getattr(a, "reply_to", None), store.current_run(), intent=intent)
    if not why:
        return
    store.log_send(receive_id=to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text",
                   content=(text or "")[:2000], flow=getattr(a, "flow", None), asks=0, error=f"forwork: {why}")
    if why == NON_WORK:
        print(f"没发：{why}。\n- 回提的人一句「这个你直接问他就好～」，在办也不用建。\n"
              "- 只是道谢、认错、转达夸奖：去掉问对方的话再发。\n"
              "- 其实是工作：重写思考卡，--kind 写对，--work 写清是哪个项目、哪件事。", file=sys.stderr)
        sys.exit(6)
    print(f"没发：这是替别人去找第三个人，{why}。\n"
          "- 是工作（或转达同事对某项功能/协作的正向赞赏与同步）：同一条命令加 --work \"哪张单、哪个项目、哪件事\"（或在 think 里写 --work）再发，话里也让对方看得出是为了什么事。\n"
          "- 认错 / 撤消打扰 / 致谢：加 --intent correction 或 --intent decline 即可放行。\n"
          "- 跟工作没关系（打听谁找过谁、谁做了几个、评价谁、开玩笑）：不代问，也不编一个用途；"
          "回提的人一句「这个你直接问他就好～」，在办也不用建。", file=sys.stderr)
    sys.exit(6)
