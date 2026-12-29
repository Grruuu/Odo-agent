"""派单前核实这单归他。

防的是：替 A 办事的那一轮，把一张单的进展「顺手」发给了「平时管这类事」的 B，没查这单归谁，B 回「这不是我的单」；
过一会儿另一件在办又拿同一张单去找 B。手册写了「派到具体某一单的活，先核实这单真归他」，这里在发送时把关：

代回给同事私聊发的消息里带了单号（CODE_RX），先看收的人跟这一单有没有关系：
  - 他自己在任何聊天里提过这个单号；
  - 他名下的在办（提的人 / 回报会话是他）里写着这个单号；
  - 这一轮就是为他开的（在回他的话）。
都没有：拦一次（退出码 6），让它先核实；核实过他就是要动手的人（调货、物流、审批……），同样的命令再发一次放行。
他说过「不是我的单」：一直拦，直到他自己再提这个单号。催审批的（flow 带 approval 或写着审批 / 审核）、
谁的单都要动手的岗位（SERVICE_RX，按通讯录部门 / 职务认）不核归属，只看这条。认错、婉拒（--intent correction / decline）不拦。

只管代回（owner = codex）发给同事单聊的 send-note / send-card / send-choice；发给主人的、群里的不管。

另一档「他说过做不了」：找他问事、他回「改不了 / 没权限」之后，24 小时内再带同一件事（同一单号、款号或他话里的那样东西）
请他做事，先拦一次（退出码 6），把他的原话给它看；这回问的是别的（时效、写法合不合规），同样的命令再发一次就放行。
不带单号也管，SERVICE_RX 里的岗位也管（只拦一次，不误伤）。

只看聊天记录和在办，不查任何业务系统。单号长什么样各家不同：默认认「2–6 个大写字母 + 至少 4 位数字」（BX-1024、EX7731），
要换成自己的写法，设环境变量 ODO_ORDER_CODE_RX（一条正则，不要带捕获组）。
"""
import json
import os
import re
import sys

from . import store

# 业务单号的写法：默认「2–6 个大写字母 + 可有的连字符 + 至少 4 位数字」，用 ODO_ORDER_CODE_RX 换成自己的。
# 想把运单号、款号排除在外（运单是去问物流的，本来就不归哪个同事），就把正则写窄到自己那几种单据前缀
CODE_RX = re.compile(os.environ.get("ODO_ORDER_CODE_RX") or r"(?<![A-Za-z0-9])[A-Z]{2,6}-?\d{4,}(?![A-Za-z0-9])")
DENY_RX = re.compile(r"不是我的|不归我|不是我负责|不是我跟|不是我在跟|不关我|跟我没关系|和我没关系|与我无关|发错人|找错人|不是找我")
DENY_WINDOW = 2 * 3600   # 带这个单号找他之后多久内说「不是我的」算在说这一单
SKIP_INTENTS = {"correction", "decline"}
SHOWN_KEY = "owner_check_shown:"
# 催审批放宽：审批人本来就是从审批流里来的，不用先核「这单归不归他」；说过不是他的照样拦
APPROVAL_RX = re.compile(r"审批|审核")
# 谁的单都要动手的岗位也放宽：仓库（打包、出库、上架）、物流（渠道、面单）、计划（调货、分货）、
# 售后（退货入库）、品质（质检）。按飞书通讯录的部门 / 职务认。
# 单子各归各人的岗位（运营、商务、销售、主管、客服……）不放宽；自己公司的岗位叫法不一样就改这条
SERVICE_RX = re.compile(r"仓储|仓库|物流|计划|售后|品质|质检|品控")
# 他说做不了：不是「不归我」，是「这步我动不了」，换个人、换条路才办得成
REFUSE_RX = re.compile(r"(?:修)?改不了|改不动|没有?.{0,4}权限|权限不够|做不了|弄不了|办不了|处理不了|操作不了|我们?(?:这边)?(?:没法|无法|不能)(?:改|修改|操作|处理)")
REFUSE_WINDOW = 24 * 3600   # 他说做不了之后多久内再请他做同一件事要先看一眼
REFUSE_ASKED = 6 * 3600     # 他说做不了之前多久内找过他，才算在回这边
ASK_RX = re.compile(r"[？?]|麻烦|帮忙|能不能|能否|可以[吗嘛]|(?:不|了没)[～~]|协调|请你|辛苦你|帮我")
NOT_ASK_RX = re.compile(r"不用(?:你|再)|不麻烦|不用麻烦|不打扰")
SKU_RX = re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,3}\d{3,4}[A-Z]{0,3}(?![A-Za-z0-9])")
# 从他那句话里取「那样东西」时不算的两字词
_STOP = set("我们 我这 这边 这个 那个 这里 修改 改不 不了 没有 权限 系统 因为 所以 不能 无法 处理 操作 可以 不是 帮忙 "
            "一下 不太 确定 做不 弄不 办不 理不 作不 有权 没权 限不 不够 们修 们改 这改 个我 我改".split())
REFUSE_SHOWN_KEY = "refused_shown:"


class OwnershipBlock(Exception):
    pass


def codes(text):
    return list(dict.fromkeys(CODE_RX.findall(text or "")))


def _person(to):
    """单聊对方：(chat_id 们, open_id 们)；不是同事单聊（群、主人本人、查不到）返回 None"""
    from .send import _is_owner, _targets
    targets = _targets(to)
    if _is_owner(targets):
        return None
    c = store.db()
    marks = ",".join("?" * len(targets))
    rows = c.execute(f"SELECT chat_id, chat_mode, peer_open_id FROM chats WHERE chat_id IN ({marks}) OR peer_open_id IN ({marks})",
                     (*targets, *targets)).fetchall()
    if any(r["chat_mode"] == "group" for r in rows):
        return None
    chats = {r["chat_id"] for r in rows if r["chat_id"]} | {t for t in targets if t.startswith("oc_")}
    opens = {r["peer_open_id"] for r in rows if r["peer_open_id"]} | {t for t in targets if t.startswith("ou_")}
    if not opens:
        return None
    return chats, opens


def _name(opens):
    for o in sorted(opens):
        u = store.user(o)
        if u and u.get("name"):
            return u["name"]
    return "他"


def _mentioned(opens, code, since_ms=0):
    """他自己在任何聊天里提过这个单号（since_ms 之后）"""
    pm = ",".join("?" * len(opens))
    return store.db().execute(f"""SELECT 1 FROM messages WHERE sender_type='user' AND sender_id IN ({pm}) AND COALESCE(deleted,0)=0
                                  AND create_time > ? AND instr(content, ?) > 0 LIMIT 1""",
                              (*sorted(opens), since_ms, code)).fetchone() is not None


def _in_his_todo(chats, opens, code):
    keys = sorted(chats | opens)
    km = ",".join("?" * len(keys))
    c = store.db()
    ids = [r["id"] for r in c.execute(f"SELECT id, title, waiting_on, done_when, goal, deliver_to, result FROM todos "
                                      f"WHERE for_open_id IN ({km}) OR chat_id IN ({km})", (*keys, *keys))
           if any(code in (r[k] or "") for k in ("title", "waiting_on", "done_when", "goal", "deliver_to", "result"))
           or c.execute("SELECT 1 FROM todo_logs WHERE todo_id=? AND instr(text, ?) > 0 LIMIT 1", (r["id"], code)).fetchone()]
    return bool(ids)


def _run_for(chats, opens, run_id):
    """这一轮是为他开的，或这一轮在以他本人身份办事（--user <他>）"""
    r = store._run_row(run_id)
    if r and r["chat_id"] and r["chat_id"] in chats:
        return True
    if not run_id:
        return False
    from . import runs
    return any(runs.db().execute("SELECT 1 FROM agent_events WHERE run_id=? AND instr(args, ?) > 0 LIMIT 1", (run_id, o)).fetchone()
               for o in opens)


def _is_service_role(opens):
    """通讯录里部门或职务是谁的单都要动手的岗位（仓储部、物流组、计划部、售后组、品质……）"""
    pm = ",".join("?" * len(opens))
    try:
        rows = store.db().execute(f"SELECT directory FROM people WHERE open_id IN ({pm})", sorted(opens)).fetchall()
    except Exception:
        return False
    for r in rows:
        try:
            d = json.loads(r["directory"] or "{}")
        except ValueError:
            continue
        if SERVICE_RX.search(" ".join([*(d.get("departments") or []), d.get("job_title") or ""])):
            return True
    return False


def _named_in_todo(opens, code):
    """有在办同时写着这个单号和他的名字（「等老周审批」「问阿澄渠道」）：办这单的计划里本来就有他"""
    from .style import names_of
    names = set()
    for o in opens:
        u = store.user(o)
        names |= names_of((u or {}).get("name") or "")
    if not names:
        return False
    c = store.db()
    for r in c.execute("SELECT id, title, waiting_on, done_when, goal, deliver_to FROM todos"):
        texts = [r[k] or "" for k in ("title", "waiting_on", "done_when", "goal", "deliver_to")]
        texts += [x["text"] or "" for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],))]
        blob = "\n".join(texts)
        if code in blob and any(n in blob for n in names):
            return True
    return False


def _denial(chats, opens, code):
    """带这个单号找过他、他随后说「不是我的」，之后他自己没再提这个单号：返回那条话 dict，否则 None"""
    c = store.db()
    cm = ",".join("?" * len(chats))
    pm = ",".join("?" * len(opens))
    sent = c.execute(f"""SELECT sent_at FROM sends WHERE (chat_id IN ({cm}) OR receive_id IN ({cm}) OR receive_id IN ({pm}))
                         AND error IS NULL AND message_id IS NOT NULL AND instr(content, ?) > 0 ORDER BY sent_at""",
                     (*sorted(chats), *sorted(chats), *sorted(opens), code)).fetchall()
    for s in sent:
        t0 = int(s["sent_at"]) * 1000
        for m in c.execute(f"""SELECT message_id, content, create_time FROM messages WHERE chat_id IN ({cm}) AND sender_type='user'
                               AND sender_id IN ({pm}) AND COALESCE(deleted,0)=0 AND create_time > ? AND create_time <= ?
                               ORDER BY create_time""", (*sorted(chats), *sorted(opens), t0, t0 + DENY_WINDOW * 1000)):
            from .userauth import _text
            text = _text("text", m["content"]) or m["content"] or ""
            if DENY_RX.search(text) and not _mentioned(opens, code, m["create_time"]):
                return {"message_id": m["message_id"], "text": text, "at": int(m["create_time"] / 1000)}
    return None


def _topic(*texts):
    """单号、款号、他话里的两字词：判断这回是不是还在请他做同一件事"""
    toks = set()
    for t in texts:
        toks |= set(codes(t))   # 带后缀的子单（BX-1024_1_2）认出来也是 BX-1024，算同一单
        toks |= set(SKU_RX.findall(t or ""))
    return toks


def _cjk_words(text):
    cjk = re.sub(r"[^\u4e00-\u9fff]+", " ", text or "")
    words = set()
    for seg in cjk.split():
        words |= {seg[i:i + 2] for i in range(len(seg) - 1)}
    return words - _STOP


def _refusal(chats, opens, now=None):
    """REFUSE_WINDOW 内他回这边说做不了的那条（最近的），带上找他的那条；没有返回 None"""
    from .userauth import _text
    c = store.db()
    cm = ",".join("?" * len(chats))
    pm = ",".join("?" * len(opens))
    now = int(now or store.now())
    since = now - REFUSE_WINDOW
    for m in c.execute(f"""SELECT message_id, content, create_time FROM messages WHERE chat_id IN ({cm}) AND sender_type='user'
                           AND sender_id IN ({pm}) AND COALESCE(deleted,0)=0 AND create_time >= ? AND create_time <= ?
                           ORDER BY create_time DESC""",
                       (*sorted(chats), *sorted(opens), since * 1000, now * 1000)):
        text = _text("text", m["content"]) or m["content"] or ""
        if not REFUSE_RX.search(text):
            continue
        t = int(m["create_time"] / 1000)
        asked = c.execute(f"""SELECT content, msg_type FROM sends WHERE (chat_id IN ({cm}) OR receive_id IN ({cm}) OR receive_id IN ({pm}))
                              AND error IS NULL AND message_id IS NOT NULL AND sent_at < ? AND sent_at >= ?
                              ORDER BY sent_at DESC LIMIT 1""",   # 只看他回的那条：再往前是别的事
                          (*sorted(chats), *sorted(chats), *sorted(opens), t, t - REFUSE_ASKED)).fetchall()
        if not asked:
            continue
        odo = "\n".join(_text(a["msg_type"], a["content"]) or "" for a in asked)
        return {"message_id": m["message_id"], "text": text, "at": t, "asked": odo}
    return None


def refused(to, text, intent=None, run_id=None, now=None):
    """他说过做不了、这回又请他做同一件事：拦一次（同一轮再发放行）；不拦返回 None"""
    if intent in SKIP_INTENTS or not ASK_RX.search(text or "") or NOT_ASK_RX.search(text or ""):
        return None
    who = _person(to)
    if not who:
        return None
    chats, opens = who
    r = _refusal(chats, opens, now)
    if not r:
        return None
    run_id = run_id if run_id is not None else store.current_run()
    key = f"{to}|{r['message_id']}"
    if key in set(store.get_meta(REFUSE_SHOWN_KEY + (run_id or "-")) or []):
        return None
    topic = _topic(r["text"], r["asked"])
    words = _cjk_words(r["text"])
    if topic or words:
        mine = _topic(text)
        if not (topic & mine) and not any(w in (text or "") for w in words):
            return None
    return {"kind": "refused", "code": "", "name": _name(opens), "key": key, **r}


def check(to, text, intent=None, run_id=None, flow=None):
    """这条要不要拦；不拦返回 None，拦返回 {"kind": "denied"|"unlinked", "code", "name", ...}"""
    if intent in SKIP_INTENTS:
        return None
    found = codes(text)
    if not found:
        return None
    who = _person(to)
    if not who:
        return None
    chats, opens = who
    run_id = run_id if run_id is not None else store.current_run()
    shown = set(store.get_meta(SHOWN_KEY + (run_id or "-")) or [])
    for code in found:
        d = _denial(chats, opens, code)
        if d:
            return {"kind": "denied", "code": code, "name": _name(opens), **d}
    if _run_for(chats, opens, run_id):
        return None
    if "approval" in (flow or "") or APPROVAL_RX.search(text or "") or _is_service_role(opens):
        return None
    for code in found:
        if f"{to}|{code}" in shown:
            continue
        if _mentioned(opens, code) or _in_his_todo(chats, opens, code) or _named_in_todo(opens, code):
            continue
        return {"kind": "unlinked", "code": code, "name": _name(opens), "key": f"{to}|{code}"}
    return None


def mark_shown(run_id, hit):
    k = SHOWN_KEY + (run_id or "-")
    store.set_meta(k, sorted(set(store.get_meta(k) or []) | {hit["key"]}))


def message(hit):
    import datetime
    if hit["kind"] == "refused":
        at = datetime.datetime.fromtimestamp(hit["at"], datetime.timezone(datetime.timedelta(hours=8))).strftime("%m-%d %H:%M")
        said = re.sub(r"\s+", " ", hit["text"]).strip()[:80]
        return (f"没发：{hit['name']} 北京时间 {at} 说过「{said}」（{hit['message_id']}），这步他做不了。"
                f"别再请他做同一件事，也别搬派活人的名字（「X 说换你」）压给他：他指了路就去找他指的人；"
                f"没指路就回派活的人，带上他的原话和问过谁、各自怎么答，请他重新定人。"
                f"这回问的是别的事（时效、写法合不合规……），同样的命令再发一次就放行；给他认错用 --intent correction。")
    if hit["kind"] == "denied":
        at = datetime.datetime.fromtimestamp(hit["at"], datetime.timezone(datetime.timedelta(hours=8))).strftime("%m-%d %H:%M")
        said = re.sub(r"\s+", " ", hit["text"]).strip()[:80]
        return (f"没发：{hit['name']} 北京时间 {at} 说过「{said}」（{hit['message_id']}），{hit['code']} 不归他，别再找他。"
                f"没记的话 decision add 记上，在办里写着等他的那条也改掉；这单该谁办，按单据上的申请人、负责人去找真正负责的人。"
                f"他之后自己提到这个单号才会放行；给他认错用 --intent correction。")
    return (f"没发：这条提到 {hit['code']}，但查不到 {hit['name']} 跟这单有关——他没在聊天里提过这个单号，他名下的在办里也没有。"
            f"派到具体某一单的活，先核实这单真归他：看单据上的申请人、负责人是不是他，或在办、聊天里他自己碰过这单；"
            f"只凭「他平时管这类事」不算。不归他就别发、找真正负责的人；替 A 办的事也别顺手抄送没参与的人。"
            f"核实过他就是要动手的人（调货、物流、审批……），同样的命令再发一次就放行。")


def gate(a, text):
    """send-note / send-card / send-choice 发之前：代回给同事单聊带单号的，核实归属"""
    from . import owner
    if owner.current() != "codex" or os.environ.get("ODO_DEFERRED") == "1":
        return
    to = getattr(a, "to", None)
    if not to:
        return
    from . import think
    intent = getattr(a, "intent", None) or (think.latest(to) or {}).get("intent")  # 没写 --intent 的继承思考卡
    hit = check(to, text, intent, flow=getattr(a, "flow", None))
    if not hit or hit["kind"] == "unlinked":   # 「不是我的单」最硬；「他说过做不了」比「查不到他跟这单有关」说得准
        hit = refused(to, text, intent) or hit
    if not hit:
        return
    run_id = store.current_run()
    if hit["kind"] == "unlinked":
        mark_shown(run_id, hit)
    elif hit["kind"] == "refused":
        k = REFUSE_SHOWN_KEY + (run_id or "-")
        store.set_meta(k, sorted(set(store.get_meta(k) or []) | {hit["key"]}))
    store.log_send(receive_id=to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text",
                   content=(text or "")[:2000], flow=getattr(a, "flow", None), asks=0,
                   error=f"ownership: {hit['kind']} {hit['code'] or hit.get('message_id', '')}")
    print(message(hit), file=sys.stderr)
    sys.exit(6)
