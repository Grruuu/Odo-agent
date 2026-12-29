"""提的人休假时，卡在他手里的急件怎么推。

提的人休假了，发给他等他点的卡只是普通提醒几次、没人加急，他回来才点，事情已经超期。
急件催办（rush.py）只盯机器人去问的别人，等的是提的人自己时不判急、也没有到点加急，这里补上。

休假从哪知道：
- 飞书请假通过后，本人日历里会有一条标题就叫「请假中」的日程，带起止时间。用他本人授权过的日历权限读，不另要授权。
  只留起止时间，标题、说明、假别都不存不打印。
- 飞书没有接口能读「某人现在挂着什么个人状态」，手动挂的看不到；
  请假也常是当天、事后才补。所以他自己说了哪天休假，用 `odo leave set` 记下，一样算。
- 读不到（没授权、接口出错）就是「不知道」，不推定他在休假。

    python3 -m odo leave status --user ou_…
    python3 -m odo leave set --user ou_… --start "2026-12-24" --end "2026-12-25" --source om_…     他说了哪天休假
    python3 -m odo leave clear --user ou_…      他说回来了 / 记错了：这一段休假不算了

只对自己提过「休假时卡住的急件可以替我办、也可以加急我」的人开（FOR）：默认没有人，
在环境变量 ODO_LEAVE_FOR 里登记，JSON 写成 {"ou_xxx": "小禾"}。

替他定到哪一步：
- 他说过的话加上查到的事实已经指向一个答案、改得回来、不多花钱的，直接定（DECIDE），不发选择题。
  没标急的在办、回别人的那一轮也看不到休假提示，所以问他之前的思考卡（think.py）也查一次：ask_gate。
- 懂行的人给了建议，先翻他以往同类建议怎么选（ADVICE），平时会照办的就照办；还要问的，--past 写明翻到了什么。
  替他定了的要交代依据和怎么反悔（REPORT）。
"""
import datetime
import json
import sys

from . import store
from .workhours import BJ, WORK_END, WORK_START, next_work_start



def _for():
    """{open_id: 名字}：环境变量 ODO_LEAVE_FOR（JSON）。写错了当没登记"""
    import os
    try:
        d = json.loads(os.environ.get("ODO_LEAVE_FOR") or "{}")
    except ValueError:
        return {}
    return {k: str(v) for k, v in d.items() if str(k).startswith("ou_")} if isinstance(d, dict) else {}


FOR = _for()
TITLE = "请假中"
SCOPE = "calendar:calendar.event:read"
TTL = 600             # 日历多久重读一次
AHEAD = 14 * 86400    # 往后看几天：连着请的几段要接起来
DAY_DONE = (18, 0)    # 假请到这个点以后的，当天不算回来，算到下个上班日一早
SLACK = 1800          # 两段假之间隔这么久以内算连着（有的从 8:45 起、有的从 9:00 起）
URGE_MIN = 30         # 发给他多久没动静就加急（和急件同一个数）
TALKING = 30 * 60     # 他这么久以内刚跟 Odo 说过话：人在，照常问
DECIDE = "他之前说过的话、定过的规则加上新查到的事实已经指向一个答案，定错了改得回来，花费没超出他以往点过头的价位，直接照着定、接着办，不拿去让他选"
ADVICE = "管这事的人（物流、仓库、产品……）已经给了建议的，先翻他以往碰到同类建议怎么选：平时会照办的，这次就照办；以前没照办过的，看当时为什么，这次不沾那个原因也照办，沾了才算没答案"
REPORT = "替他定了的，办完当轮单独跟他交代清楚：什么情况、谁建议的；照他哪句话、哪次选择定的；办到哪了；不想这样回一句就行，由 Odo 去撤，写明到什么时候之前撤得了（先查实，撤不了的直说）。是告诉他，不是问他"
SELF = "确认卡、对外发信、审批、换款、比他以往点过头的明显贵的花费"
SOON = 2 * 3600       # 再过这么多上班秒数就回来了：只标了急、没有更早期限的，等他回来


class LeaveError(RuntimeError):
    pass


def _dt(ts):
    return datetime.datetime.fromtimestamp(ts, BJ)


def bj(ts):
    return _dt(ts).strftime("%m-%d %H:%M") if ts else ""


# ---- 读日历 ----
def _edge(v):
    """日程的起 / 止 → unix 秒；全天的按那天 0 点"""
    v = v or {}
    if v.get("timestamp"):
        return int(v["timestamp"])
    if v.get("date"):
        return int(datetime.datetime.combine(datetime.date.fromisoformat(v["date"]), datetime.time(0), BJ).timestamp())
    return None


def _spans(items):
    out = []
    for e in items:
        if (e.get("summary") or "").strip() != TITLE or e.get("status") == "cancelled":
            continue
        a, b = _edge(e.get("start_time")), _edge(e.get("end_time"))
        if a and b and b <= a and (e.get("end_time") or {}).get("date"):
            b = a + 86400   # 全天、起止同一天
        if a and b and b > a:
            out.append([a, b])
    return sorted(out)


def fetch(open_id, now):
    """本人日历里今天起的「请假中」：[[起, 止], …]。读不了抛 LeaveError"""
    from . import userauth
    if SCOPE not in (userauth.token_scopes(open_id) or set()):
        raise LeaveError("他没授权读日历")
    token = userauth.valid_token(open_id)
    if not token:
        raise LeaveError("授权过期了")
    day = int(_dt(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    items, page = [], None
    for _ in range(10):
        q = {"start_time": str(day), "end_time": str(day + AHEAD), "page_size": 500}
        if page:
            q["page_token"] = page
        d = userauth._ureq(token, "GET", "/calendar/v4/calendars/primary/events", "读请假日程", params=q, timeout=8)
        items += d.get("items") or []
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            break
    return [s for s in _spans(items) if s[1] > day]


def refresh(now=None, force=False):
    """过了 TTL 才重读；读不了记成不知道，不沿用上一次的。要发网络请求，别放进数据库事务里"""
    now = now or store.now()
    for oid in FOR:
        old = store.get_meta(f"leave:{oid}") or {}
        if not force and 0 <= now - (old.get("at") or 0) < TTL:
            continue
        try:
            store.set_meta(f"leave:{oid}", {"at": now, "ok": True, "spans": fetch(oid, now)})
        except Exception as e:
            store.set_meta(f"leave:{oid}", {"at": now, "ok": False, "why": str(e)[:120]})


# ---- 这会儿在不在休假 ----
def _resume(end):
    """假请到 end，人几时回来上班"""
    t = _dt(end)
    if (t.hour, t.minute) >= DAY_DONE:
        t = t.replace(hour=WORK_END[0], minute=WORK_END[1], second=0, microsecond=0)
    return int(next_work_start(t).timestamp())


def _period(spans, now):
    """now 所在的那段休假 (起, 回来上班的时间)，连着的几段接起来；不在休假返回 None"""
    cur = None
    for a, b in sorted(spans):
        back = _resume(b)
        if cur and a <= cur[1] + SLACK:
            cur = (cur[0], max(cur[1], back))
        elif cur and cur[0] <= now < cur[1]:
            break
        else:
            cur = (a, back)
    return cur if cur and cur[0] <= now < cur[1] else None


def status(open_id, now=None):
    """{"state": on / off / unknown, start, back, src}；只看存下来的，不发请求"""
    now = now or store.now()
    if open_id not in FOR:
        return {"state": "unknown", "why": "没给他开"}
    cal = store.get_meta(f"leave:{open_id}") or {}
    fresh = bool(cal.get("ok")) and now - (cal.get("at") or 0) < 3 * TTL
    said = [[x["start"], x["end"]] for x in store.get_meta(f"leave_said:{open_id}") or []]
    p = _period((cal.get("spans") or [] if fresh else []) + said, now)
    if p and now >= (store.get_meta(f"leave_back:{open_id}") or {}).get("until", 0):
        return {"state": "on", "start": p[0], "back": p[1], "start_bj": bj(p[0]), "back_bj": bj(p[1])}
    if p or fresh:
        return {"state": "off"}
    return {"state": "unknown", "why": cal.get("why") or "还没读过日历"}


# ---- 他自己说的 ----
def _parse(s, end=False):
    s = str(s).strip()
    try:
        t = datetime.datetime.fromisoformat(s)
    except ValueError:
        raise LeaveError(f"时间看不懂：{s}，写成 2026-12-24 或 2026-12-24 14:00")
    if len(s) <= 10:
        t = t.replace(hour=(WORK_END if end else WORK_START)[0], minute=(WORK_END if end else WORK_START)[1])
    return int((t if t.tzinfo else t.replace(tzinfo=BJ)).timestamp())


def say(open_id, start, end, source=None, now=None):
    now = now or store.now()
    if open_id not in FOR:
        raise LeaveError("没给他开休假识别，只有自己提过的人才开")
    a, b = _parse(start), _parse(end, end=True)
    if b <= a:
        raise LeaveError("结束时间要晚于开始时间")
    if b <= now:
        raise LeaveError("这段已经过去了，不用记")
    if b - a > 60 * 86400:
        raise LeaveError("超过 60 天了，看看年份写错没有")
    keep = [x for x in store.get_meta(f"leave_said:{open_id}") or [] if x["end"] > now and [x["start"], x["end"]] != [a, b]]
    store.set_meta(f"leave_said:{open_id}", keep + [{"start": a, "end": b, "source": source, "at": now}])
    if a <= now:   # 说过回来了、又说在休假：以这次为准
        store.set_meta(f"leave_back:{open_id}", {"until": 0})
    return {"start_bj": bj(a), "end_bj": bj(b)}


def clear(open_id, now=None):
    """他说回来了：现在这一段（日历上的也算）不再当休假；记着的以后几段也撤掉，日历上以后的假照旧认"""
    now = now or store.now()
    if open_id not in FOR:
        raise LeaveError("没给他开休假识别，只有自己提过的人才开")
    st = status(open_id, now)
    store.set_meta(f"leave_said:{open_id}", [])
    if st["state"] == "on":
        store.set_meta(f"leave_back:{open_id}", {"until": st["back"]})
    return {"was": st["state"]}


# ---- 卡在他手里的急件 ----
def _who(c, r):
    """这件是谁提的（open_id）：有的在办只记了会话（#6），从单聊认"""
    if r["for_open_id"]:
        return r["for_open_id"]
    row = c.execute("SELECT peer_open_id FROM chats WHERE chat_id=?", (r["chat_id"],)).fetchone() if r["chat_id"] else None
    return row["peer_open_id"] if row else None


def _pressing(r, back, now):
    """等不到他回来的：已经标了急件，或者期限在他回来之前。返回为什么，不急返回 None"""
    from . import rush
    if rush.HOLD_OFF.search(r["waiting_on"] or ""):
        return None
    if r["due_at"] and r["due_at"] <= back:
        return f"期限 {bj(r['due_at'])}"
    clock = rush.ship_clock(r)
    if clock and not clock["out_at"] and clock["deadline"] <= back:
        return f"要在 {bj(clock['deadline'])} 前发出"
    u = rush.load(r)
    if u and rush.work_secs(now, back) > SOON:
        return f"急件：{u.get('reason')}"
    return None


def _asked(c, r, oid, since):
    """为这件事发给他、他还没动静的那几条 (om, 发出时间)，早的在前。只认提问和卡片，不认报进展的；
    几件事合着说的那条（别的在办里也记着它）不算：加急它就把这件唯一一次加急用掉了，
    真要他点的那张卡反而轮不上"""
    from . import rush
    oms = dict.fromkeys(om for text in [*rush._texts(c, r["id"]), r["waiting_on"] or ""] for om in rush.OM.findall(text or ""))
    out = []
    for om in oms:
        s = c.execute("""SELECT s.chat_id, MIN(s.sent_at) AS at, MAX(s.asks) AS asks, MAX(s.msg_type='interactive') AS card
                         FROM sends s JOIN chats ch ON ch.chat_id=s.chat_id
                         WHERE s.message_id=? AND s.error IS NULL AND ch.peer_open_id=? AND COALESCE(s.msg_type,'')!='urgent'""", (om, oid)).fetchone()
        if s and s["chat_id"] and (s["asks"] or s["card"]) and s["at"] >= since - 7 * 86400 \
                and not rush._heard_since(c, s["chat_id"], s["at"], om) \
                and not c.execute("SELECT 1 FROM todo_logs WHERE todo_id!=? AND text LIKE ? LIMIT 1", (r["id"], f"%{om}%")).fetchone():
            out.append((om, s["at"]))
    return sorted(out, key=lambda x: x[1])


def wake(now=None):
    """到点认领前调用（todos.due）：他在休假、事情在等他、又等不到他回来的，叫醒 Codex。
    一段休假里每件最多两次：先叫去办能替他办的；发给他的 URGE_MIN 分钟没动静，再叫去加急一次。返回 [(id, 为什么)]"""
    from . import rush
    from .urgent import _key
    now = now or store.now()
    if not rush._in_work(now):
        return []
    refresh(now)
    on = {oid: st for oid in FOR if (st := status(oid, now))["state"] == "on"}
    out = []
    if not on:
        return out
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open' AND parked_at IS NULL").fetchall():
            oid = _who(c, r)
            st = on.get(oid)
            if not st or not rush._waits_requester(r, r["waiting_on"] or ""):
                continue
            why = _pressing(r, st["back"], now)
            if not why:
                continue
            row = c.execute("SELECT value FROM meta WHERE key=?", (f"leave_todo:{r['id']}",)).fetchone()
            seen = json.loads(row[0]) if row else {}
            if seen.get("back", 0) <= now:
                seen = {"back": st["back"]}   # 新的一段休假
            name, whys = r["for_name"], []
            if not seen.get("told"):
                seen["told"] = now
                whys.append(f"{name} 休假中，{st['back_bj']} 回来，这件等不到那时候（{why}）：先把已有授权里能办的办掉，"
                            f"{name} 说过的话里已经有答案的直接照着定；{ADVICE}；{REPORT}；只有非得 {name} 本人的（{SELF}，或者真没答案的）才找 {name}，没单独发过就单独发一条说清要点什么、几点前要（合报里带过的不算），单独发过的不再普通提醒")
            asked = _asked(c, r, oid, st["start"])
            if asked and not seen.get("urged") and rush.work_secs(max(asked[-1][1], st["start"]), now) >= URGE_MIN * 60:
                seen["urged"] = now
                om = asked[-1][0]
                if not any(c.execute("SELECT 1 FROM meta WHERE key=?", (_key(x, oid),)).fetchone() for x, _ in asked):
                    whys.append(f"发给 {name} 的 {om} 过了 {URGE_MIN} 分钟没动静：还是非 {name} 不可的，对要 {name} 动手的那条应用内加急一次"
                                f"（`odo urgent --message {om} --reason \"休假中，{why}\"`，不是这条就换成对的那条）；这段休假里这件只加急这一次")
            if not whys:
                continue
            text = "；".join(whys)
            out.append((r["id"], text))
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (f"leave_todo:{r['id']}", json.dumps(seen)))
            c.execute("UPDATE todos SET next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (now, now, r["id"]))
            c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)", (r["id"], now, "system", rush.TELL, text))
    return out


def info(r, now=None):
    """在办提示要用的（todos._row）：他在休假、这件等不到他回来的（why 有值），或者不急但正在等他的（why 是 None）"""
    now = now or store.now()
    if r["status"] != "open":
        return None
    oid = _who(store.db(), r)
    st = status(oid, now) if oid in FOR else {}
    why = _pressing(r, st["back"], now) if st.get("state") == "on" else None
    if not why:
        from . import rush
        w = r["waiting_on"] or ""
        if st.get("state") != "on" or not rush._waits_requester(r, w) or rush.HOLD_OFF.search(w):
            return None
    seen = store.get_meta(f"leave_todo:{r['id']}") or {}
    return {"back": st["back"], "back_bj": st["back_bj"], "why": why, "urged_bj": bj(seen.get("urged")) if seen.get("back", 0) > now else ""}


def ask_gate(chat, must_self, past=None, now=None):
    """思考卡写了要问他（ask_decision / ask_info）、他在休假：先让 Codex 自己定，非他不可的写明为什么、以往同类他怎么选的。
    返回要说的话，不用拦返回 None。任何会话问他都走这里，在办之外的也看得到"""
    now = now or store.now()
    c = store.db()
    row = c.execute("SELECT peer_open_id FROM chats WHERE chat_id=? AND chat_mode='p2p'", (chat,)).fetchone()
    oid = row["peer_open_id"] if row else None
    if oid not in FOR or (len((must_self or "").strip()) >= 6 and len((past or "").strip()) >= 6):
        return None
    refresh(now)   # 下班后没人定时重读，这里按 TTL 补读一次
    st = status(oid, now)
    if st["state"] != "on":
        return None
    if c.execute("SELECT 1 FROM messages WHERE chat_id=? AND sender_type='user' AND create_time>=? LIMIT 1", (chat, (now - TALKING) * 1000)).fetchone():
        return None
    return (f"{FOR[oid]}休假中，{st['back_bj']} 回来，这会儿先别让他选。{DECIDE}。{ADVICE}。{REPORT}。"
            f"不急又定不了的，等他回来再问。非他本人不可的（{SELF}，或者真没答案又等不到他回来）才问，"
            "加 --must-self \"为什么非他不可、等不到他回来会怎样\" --past \"翻了他哪几次同类的、几号怎么选的、为什么这次推不出来（真没碰到过就写没碰到过、查了哪儿）\" 再写一次，两样都要")


def prompt_lines(t):
    """在办提示里休假这一段（codexreply.build_todo_prompt 用）；只看 t，不查库（在本机拼）"""
    k = t.get("leave_info")
    if not k:
        return []
    who = t.get("for_name") or "提的人"
    if not k.get("why"):
        return [f"🌴 **{who}休假中**，{k['back_bj']} 回来；这件在等{who}，不算急：",
                f"- {DECIDE}。",
                f"- {ADVICE}。",
                f"- {REPORT}。",
                f"- 定不了的等{who}回来再问，不加急、不催；{SELF}不替{who}做。",
                "- 不问、不提假别和请假原因；别的同事问起，只说哪天回来。", ""]
    return [f"🌴 **{who}休假中**，{k['back_bj']} 回来；这件等不到那时候（{k['why']}）。{who}说过休假时卡住的急件可以替{who}办、也可以加急{who}：",
            f"- 已有授权里能办的直接办掉，办完记进展，不用等{who}回。",
            f"- {DECIDE}。",
            f"- {ADVICE}。",
            f"- {REPORT}。",
            f"- 授权没有变大：{SELF}不替{who}点、不替{who}定。",
            f"- 非{who}不可的，单独发一条（不跟别的事合报），写清要点什么、几点前要、不点会怎样，"
            + (f"{k['urged_bj']} 已经到过加急的点，这段休假里这件不再加急、不再提醒。" if k.get("urged_bj")
               else f"{URGE_MIN} 分钟没动静系统会叫你应用内加急一次，之前不重复提醒。"),
            "- 不问、不提假别和请假原因；别的同事问起，只说哪天回来。", ""]


def main(a):
    from . import runs
    try:
        if a.leave_cmd == "set":
            print(json.dumps(say(a.user, a.start, a.end, a.source), ensure_ascii=False))
        elif a.leave_cmd == "clear":
            print(json.dumps(clear(a.user), ensure_ascii=False))
        else:
            if a.user in FOR:
                refresh()
            st = status(a.user)
            if st["state"] == "unknown":
                runs.not_applicable(st["why"])
            print(json.dumps(st, ensure_ascii=False))
    except LeaveError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    return 0
