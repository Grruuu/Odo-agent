"""任务卡：一件在办一张卡，写查到了什么、为什么这么走、下一步怎么选，点完接着办，原卡跟着更新。

同事想看到：收到任务之后查到了什么、下一步有哪几条路，做成能点的选项。
卡上只放查实的事实和一句理由，不放推理过程。只给要跟几步的事用，查个数、改个表不发。
要替她去找别人的，带 --contact：点了「同意，去问 X」才发得出去（consent.py）。名单同 consent.PEOPLE，别人照旧。

    python3 -m odo todo card <在办 id> --title "…？" --fact "…" [--fact …] --why "…" \\
        (--contact "<open_id> :: 问什么" | --option "按钮 :: 选了会怎样" …) [--recommend 1]
    python3 -m odo todo card <在办 id> --title "…" --fact "…"          # 只更新进展，没有要选的
    … --done    办好了，标题栏变绿            … --preview    样卡，只发给主人，点了不动在办

还在底部的原卡直接改；滚上去了又有要她选的，另发一张，旧卡收掉按钮。
"""
import json
import logging
import re
import threading
import time

from . import callname, consent, people, store

log = logging.getLogger("odo.taskcard")
FLOW = "codex.task_card"
FACTS, FACT, WHY, ASK = 4, 40, 60, 60   # 事实几条、一条几个字、理由、问什么
LIVE_GAP, LIVE_MSGS, LIVE_DAYS = 30 * 60, 3, 13   # 还算在底部：半小时内、后面不超过 3 条；飞书只让改 14 天内的卡
STATES = {"ask": "orange", "doing": "blue", "done": "green", "dropped": "grey"}
_lock = threading.Lock()


class TaskCardError(ValueError):
    pass


def _db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS task_cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        todo_id INTEGER,             -- 样卡为空
        open_id TEXT NOT NULL,       -- 只认这个人点
        chat_id TEXT, message_id TEXT,
        round INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL,         -- ask 等选 / doing 在办 / done 办好 / dropped 不办了 / moved 换了新卡
        rec TEXT NOT NULL,           -- {title, facts, why, contact, options, picks}
        consent_id INTEGER,
        picked_at INTEGER,           -- 点了、还没叫醒在办
        sent_at INTEGER, updated_at INTEGER)""")
    return c


def _tx():
    _db()
    return store.tx()


# ---------------- 卡片 ----------------
def _md(text):
    """外面来的字（人名、邮件标题）里会被当成格式的符号照原样显示"""
    return re.sub(r"[*_~`\[\]<>]", lambda m: f"&#{ord(m.group(0))};", str(text or ""))


def _bubble(head, lines):
    return {"tag": "column_set", "flex_mode": "none", "background_style": "grey", "margin": "0px 0px 8px 0px", "columns": [
        {"tag": "column", "width": "weighted", "weight": 1, "padding": "10px 12px 10px 12px", "vertical_spacing": "4px", "elements": [
            {"tag": "markdown", "content": f"<font color='grey'>{head}</font>"},
            *({"tag": "markdown", "content": x} for x in lines)]}]}


def _row(i, o, rid, rnd):
    tag = " <text_tag color='blue'>建议</text_tag>" if o.get("recommended") else ""
    note = f"\n<font color='grey'>{_md(o['note'])}</font>" if o.get("note") else ""
    button = {"tag": "button", "text": {"tag": "plain_text", "content": "选这个"}, "width": "fill", "size": "medium",
              "type": "primary_filled" if o.get("recommended") else "default",
              "behaviors": [{"type": "callback", "value": {"odo": "task_card", "id": rid, "round": rnd, "i": i}}]}
    return [{"tag": "hr"}, {"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "12px", "columns": [
        {"tag": "column", "width": "weighted", "weight": 4, "vertical_align": "center", "elements": [{"tag": "markdown", "content": f"**{_md(o['label'])}**{tag}{note}"}]},
        {"tag": "column", "width": "weighted", "weight": 1, "vertical_align": "center", "elements": [button]}]}]


def build(card):
    from .send import build_card
    rec, state = json.loads(card["rec"]), card["state"]
    els = []
    if rec.get("facts"):
        els.append(_bubble("查到的", [_md(x) for x in rec["facts"]]))
    step = []
    if rec.get("contact"):
        step.append(f"**问 {_md(rec['contact']['name'])}**：{_md(rec['contact']['ask'])}")
    if rec.get("why"):
        step.append(_md(rec["why"]))
    if step:
        els.append(_bubble("下一步", step))
    if state == "ask":
        for i, o in enumerate(rec["options"]):
            els += _row(i, o, card["id"], card["round"])
    picks = rec.get("picks") or []
    if picks and state != "ask":
        els.append({"tag": "markdown", "content": f"<font color='green'>✓ 你选了：{_md(picks[-1])}</font>"})
        picks = picks[:-1]
    if picks:
        els.append({"tag": "markdown", "content": "<font color='grey'>前面选过：" + "、".join(_md(x) for x in picks[-3:]) + "</font>"})
    if state == "moved":
        els.append({"tag": "markdown", "content": "<font color='grey'>看下面新的那张</font>"})
    return build_card(("样卡 · " if card["todo_id"] is None else "") + rec["title"], els, None, STATES.get(state, "grey"), header=True)


# ---------------- 发、改 ----------------
def _check(title, facts, why, contact, options, recommend):
    from . import style
    n = style._n
    out = []
    if options:
        out += style.check_choice(title, "", options, recommend)
    elif n(title) > style.CHOICE_TITLE:
        out.append(f"标题 {n(title)} 字（{style.CHOICE_TITLE} 字以内）")
    if not facts:
        out.append("没写 --fact：至少一条查实的事实，她才知道凭什么这么走")
    if len(facts) > FACTS:
        out.append(f"--fact {len(facts)} 条（最多 {FACTS} 条）：只留影响这一步怎么选的")
    out += [f"「{x[:20]}…」{n(x)} 字（一条 {FACT} 字以内）" for x in facts if n(x) > FACT]
    if options and not why:
        out.append("没写 --why：一句话说为什么要走这一步")
    if n(why or "") > WHY:
        out.append(f"--why {n(why)} 字（{WHY} 字以内）：只留一句")
    if contact and n(contact["ask"]) > ASK:
        out.append(f"--contact 问的话 {n(contact['ask'])} 字（{ASK} 字以内）")
    words = "\n".join([*facts, why or "", contact["ask"] if contact else "", *([] if options else [title])])
    for name, rx in style._RULES:
        hits = sorted({m.group(0) for m in rx.finditer(words)})
        if hits:
            out.append(f"{name}：{'、'.join(hits)}")
    named = callname.problem(words + "\n" + title)
    return out + ([named] if named else [])


def _person(who):
    """--contact 写的人：open_id，或只对得上一个人的名字"""
    who = who.strip()
    if who.startswith("ou_"):
        return who
    from . import style
    hit = {r["open_id"] for r in store.db().execute("SELECT open_id, name, en_name FROM users").fetchall()
           if who.lower() in {x.lower() for n in (r["name"], r["en_name"]) for x in style.names_of(n)}}
    if len(hit) != 1:
        raise TaskCardError(f"「{who}」对不上唯一一个人，先 odo who {who} 查 open_id 再写")
    return hit.pop()


def _contact(raw):
    who, _, ask = raw.partition("::")
    if not ask.strip():
        raise TaskCardError("--contact 写成「<open_id> :: 问什么」")
    ou = _person(who)
    name = callname.of(ou)
    if name == ou:
        raise TaskCardError(f"查不到 {ou} 是谁，先 odo who 核对")
    from . import style
    return {"open_id": ou, "name": name, "ask": style.ma(ask.strip())}


def _bottom(card, now):
    """原卡还在她眼前：刚发、刚点过，后面没几条消息"""
    n = store.db().execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND create_time>? AND message_id<>?",
                           (card["chat_id"], card["sent_at"] * 1000, card["message_id"])).fetchone()[0]
    return now - card["updated_at"] <= LIVE_GAP and n <= LIVE_MSGS


def _get(cid):
    return dict(_db().execute("SELECT * FROM task_cards WHERE id=?", (cid,)).fetchone())


def current(todo_id):
    """这件在办现在用的那张"""
    r = _db().execute("""SELECT * FROM task_cards WHERE todo_id=? AND message_id IS NOT NULL AND state<>'moved' AND sent_at>? ORDER BY id DESC LIMIT 1""",
                      (todo_id, store.now() - LIVE_DAYS * 86400)).fetchone()
    return dict(r) if r else None


def _push(cid):
    """照最新的记录重画；改不成不影响记录"""
    from .send import edit_card
    with _lock:
        card = _get(cid)
        try:
            edit_card(card["message_id"], build(card), FLOW, clicked=True)
            return True
        except Exception:  # noqa: BLE001  edit_card 已把失败记进 sends
            log.exception("改任务卡失败 %s", card["message_id"])
            return False


def _options(contact, option, recommend):
    from . import choices
    rows = choices.parse_options([*([f"同意，去问 {contact['name']} :: 问完把结果告诉你", f"先不联系 :: 先放着，不找 {contact['name']}"] if contact else []),
                                  *(option or [])], recommend)
    for i, o in enumerate(rows[:2] if contact else []):
        o["consent"] = "no" if i else "yes"
    return rows


def post(todo_id, title, facts, why=None, contact=None, option=None, recommend=None, done=False, preview=False):
    """发一张，或把原卡更新成这一轮"""
    from . import send, style, todos
    contact = _contact(contact) if contact else None
    if done and (contact or option):
        raise TaskCardError("--done 是办好了，不带选项")
    try:
        options = _options(contact, option, recommend)
    except ValueError as e:
        raise TaskCardError(str(e))
    title, facts, why = style.ma(title.strip()), [style.ma(x.strip()) for x in facts or [] if x.strip()], style.ma((why or "").strip())
    bad = _check(title, facts, why, contact, options, recommend)
    if bad:
        raise TaskCardError("没发：任务卡要一眼看懂——\n- " + "\n- ".join(bad))
    if preview:
        me, chat, todo_id = people.owner_open_id(), None, None
    else:
        t = todos._open(todo_id)
        me, chat = t["for_open_id"], t["chat_id"]
        if not consent.enabled(me):
            raise TaskCardError("任务卡还没给这位开：照旧用一句话或选择卡")
        if (store.chat(chat) or {}).get("chat_mode") != "p2p":   # 群里提的，卡也发到本人私聊
            chat = next((x for x in send._targets(me) if x.startswith("oc_")), None)
        if contact and contact["open_id"] == me:
            raise TaskCardError("--contact 写要去找的那个人，不是她自己")
    state, now = "done" if done else "ask" if options else "doing", store.now()
    old = None if preview else current(todo_id)
    if old and old["state"] in ("done", "dropped"):
        old = None
    was = json.loads(old["rec"]) if old else {}
    picks = was.get("picks") or []
    if old and old["picked_at"]:   # 点了还没人看到：先给这一轮看，别盖掉
        with _tx() as c:
            c.execute("UPDATE task_cards SET picked_at=NULL WHERE id=?", (old["id"],))
            todos._log(c, todo_id, "clicked", f"任务卡点了：在「{was['title']}」选了「{picks[-1]}」（{old['message_id']}），更新卡片的这一轮看到了")
        raise TaskCardError(f"没更新：刚在这张卡上选了「{picks[-1]}」，先照这个办，办完再更新卡")
    rec = {"title": title, "facts": facts, "why": why, "contact": contact, "options": options, "picks": picks}
    blob = json.dumps(rec, ensure_ascii=False)

    def agree_on(mid, who=contact):   # 先登记再让她点得到，不然点得快的那一下没处记
        consent.withdraw(todo_id)
        return consent.ask(me, who["open_id"], todo_id, who["ask"], mid) if who else None

    if old and (state != "ask" or _bottom(old, now)):
        cid, mid, fresh = old["id"], old["message_id"], False
        k = agree_on(mid)
        with _tx() as c:
            c.execute("UPDATE task_cards SET rec=?, state=?, round=round+1, consent_id=?, updated_at=? WHERE id=?", (blob, state, k, now, cid))
        if not _push(cid):   # 飞书上还是上一轮的样子：退回去，免得点了对不上
            k = agree_on(mid, was.get("contact") if old["state"] == "ask" else None)
            with _tx() as c:
                c.execute("UPDATE task_cards SET rec=?, state=?, round=?, consent_id=?, updated_at=? WHERE id=?",
                          (old["rec"], old["state"], old["round"], k, old["updated_at"], cid))
            raise TaskCardError("原卡没改成，过一会儿再试")
    else:
        with _tx() as c:
            cid = c.execute("INSERT INTO task_cards(todo_id, open_id, chat_id, state, rec, sent_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                            (todo_id, me, chat, state, blob, now, now)).lastrowid
        try:
            d = send.send_message(chat or me, "interactive", build(_get(cid)), flow=FLOW + (".preview" if preview else ""),
                                  to_type="chat_id" if chat else "open_id", asks=state == "ask")
        except BaseException:
            with _tx() as c:
                c.execute("DELETE FROM task_cards WHERE id=?", (cid,))
            raise
        mid, fresh = d["message_id"], True
        k = None if preview else agree_on(mid)
        with _tx() as c:
            c.execute("UPDATE task_cards SET message_id=?, chat_id=COALESCE(?, chat_id), consent_id=? WHERE id=?", (mid, d.get("chat_id"), k, cid))
            if old:
                c.execute("UPDATE task_cards SET state='moved', updated_at=? WHERE id=?", (now, old["id"]))
        if old:
            _push(old["id"])
    if not preview:
        with store.tx() as c:
            todos._log(c, todo_id, "note", f"任务卡{'发了' if fresh else '更新了'}：{title}（{mid}）" + ("，等她选，点了会自动叫醒这件" if state == "ask" else ""))
    return {"status": "sent" if fresh else "updated", "message_id": mid, "state": state}


# ---------------- 点了 ----------------
def handle_action(value, mid, operator):
    """卡片回调（choices.handle_action 转来），3 秒内返回；在办由代回进程下一次看的时候叫醒（wake）"""
    def toast(kind, text, card=None):
        return {"toast": {"type": kind, "content": text}, **({"card": {"type": "raw", "data": build(card)}} if card else {})}
    row = _db().execute("SELECT * FROM task_cards WHERE message_id=?", (mid,)).fetchone()
    if not row:
        return toast("warning", "这张卡片已失效")
    card = dict(row)
    if operator != card["open_id"]:
        return toast("warning", f"要 {callname.of(card['open_id'])} 本人来选")
    rec, i = json.loads(card["rec"]), value.get("i")
    if card["state"] != "ask" or value.get("round") != card["round"] or not isinstance(i, int) or not 0 <= i < len(rec["options"]):
        return toast("info", "这一步已经选过或换了，看卡上最新的", card)
    o = rec["options"][i]
    rec["picks"] = [*(rec.get("picks") or []), o["label"]]
    with _tx() as c:
        n = c.execute("UPDATE task_cards SET state='doing', rec=?, picked_at=?, updated_at=? WHERE id=? AND round=? AND state='ask'",
                      (json.dumps(rec, ensure_ascii=False), store.now(), store.now(), card["id"], card["round"])).rowcount
    card = _get(card["id"])
    if not n:
        return toast("info", "这一步已经选过了", card)
    if card["consent_id"]:
        consent.decide(card["consent_id"], o.get("consent") == "yes")
    threading.Thread(target=_later_push, args=(card["id"],), daemon=True).start()
    return toast("success", "样卡，没有真的去办" if card["todo_id"] is None else "好，照这个办", card)


def _later_push(cid):
    """回调那张先贴上，再把同样的内容改进原卡，平台上和换设备看到的才一致"""
    from .choices import CALLBACK_GAP
    time.sleep(CALLBACK_GAP)
    _push(cid)


def wake(now, waiting=()):
    """她点过的在办提到现在，返回它们的 id（todos.due）；正在看的等看完再叫"""
    from . import todos
    woke = []
    with _tx() as c:
        for k in c.execute("""SELECT k.*, t.checking_until FROM task_cards k JOIN todos t ON t.id=k.todo_id
                              WHERE k.picked_at IS NOT NULL AND t.status='open'""").fetchall():
            if k["checking_until"] and k["checking_until"] >= now and k["todo_id"] not in waiting:
                continue
            rec = json.loads(k["rec"])
            c.execute("UPDATE task_cards SET picked_at=NULL WHERE id=?", (k["id"],))
            c.execute("UPDATE todos SET parked_at=NULL, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (now, now, k["todo_id"]))
            who = callname.of(k["open_id"])
            todos._log(c, k["todo_id"], "clicked", f"任务卡点了：{who} {todos.bj(k['picked_at'])} 在「{rec['title']}」选了「{rec['picks'][-1]}」（{k['message_id']}）。"
                       "照选的接着办，有进展、有下一步要选就再跑 todo card 更新这张卡，不另发一句「收到」")
            woke.append(k["todo_id"])
    return woke


def closed(todo_id, status):
    """在办收了：没点的按钮收掉，标题栏变色"""
    consent.withdraw(todo_id)
    card = current(todo_id)
    if card and card["state"] in ("ask", "doing"):
        with _tx() as c:
            c.execute("UPDATE task_cards SET state=?, picked_at=NULL, updated_at=? WHERE id=?", ("done" if status == "done" else "dropped", store.now(), card["id"]))
        _push(card["id"])


def main(a):
    return json.dumps(post(a.id, a.title, a.fact, a.why, a.contact, a.option, a.recommend, a.done, a.preview), ensure_ascii=False, indent=1)
