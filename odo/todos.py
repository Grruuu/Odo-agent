"""在办事项：Odo 没当场办完的事，一件一条，到点代回进程叫 Codex 回头看。

原来没闭环的事记在 codex/在办.md 这份文字笔记里：没有固定栏目，「哪天再看」「怎样算办完」常常不写，
到点也没人提醒，全靠 Codex 下次读到时想起来，办完就删、没有历史。现在每件事必须写清：

  谁提的（--for）、等谁或等什么（--waiting）、下次哪天看（--next）、怎样算办完（--done-when）。

    python3 -m odo todo add --title "小禾的电池单等仓库发出" --for "小禾" --chat oc_… \
        --waiting "仓库交寄" --next "11-26 10:00" --done-when "系统显示已发货、有轨迹，已告诉小禾"
    python3 -m odo todo note 12 --text "仓库还没交寄，问了老周" --next +1d     # 记进展、改下次时间
    python3 -m odo todo done 12 --result "11-26 已出库，轨迹正常，已告诉小禾"  # 闭环
    python3 -m odo todo drop 12 --reason "小禾说不寄了"                       # 不办了
    python3 -m odo todo note 12 --text "问了她选哪条" --asked om_… --next +1d    # 为这件事问了提的人，记下是哪条
    python3 -m odo todo park 12 --reason "问了三天没回"                          # 搁着：不再追问，他一有动静就自动接着办
    python3 -m odo todo reopen 12 --text "误收" --next +1h                       # 收错了放回来
    python3 -m odo todo add … --goal "阿澄写出策划案" --deliver-to 阿澄     # 最终要办成什么、结果最终给谁（提的人常常只是传话的）
    python3 -m odo todo add --parent 3 --title "直接问阿澄缺哪几样" …            # 拆子项：一条路 / 一个人 / 一步一条，子项收了主线马上到点
    python3 -m odo todo note 12 --text "凌晨同步完就提审" --next "12-02 03:15" --anytime yes   # 下班后到点也跑：只自查、办单，不找人
    python3 -m odo todo note 12 --text "她说 12-20 前回" --due 12-20             # 有明确日期就记上；挂满 7 天没日期的自动清掉
    python3 -m odo todo expire --dry-run                                         # 看哪些会被自动清掉
    python3 -m odo todo list [--person 小禾] [--all]                            # JSON
    python3 -m odo todo show 12
    python3 -m odo todo due --claim                                              # 代回进程用：到点的事，认领 30 分钟

存在服务端的会话库里（命令自动转过去），在办列表（odo todo list）能看到所有没闭环的事和每一步进展。
"""
import datetime
import json
import re

from . import owner, store

BJ = datetime.timezone(datetime.timedelta(hours=8))
CLAIM_MIN = 30
STATUS = {"open": "在办", "done": "已闭环", "dropped": "不办了"}


class TodoError(ValueError):
    pass


def parse_when(s, now=None):
    """北京时间：「2026-11-26 10:00」「11-26 10:00」「11-26」（当天 10:00）「+30m」「+2h」「+1d」→ unix 秒"""
    now = now or datetime.datetime.now(BJ)
    s = (s or "").strip()
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", s)
    if m:
        n, u = int(m.group(1)), m.group(2)
        unit = {"m": "minutes", "h": "hours", "d": "days"}[u]
        return int((now + datetime.timedelta(**{unit: n})).timestamp())
    m = re.fullmatch(r"(?:(\d{4})-)?(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?", s)
    if not m:
        raise TodoError(f"看不懂时间「{s}」：写北京时间「11-26 10:00」「2026-11-26 10:00」，或「+2h」「+1d」")
    y = int(m.group(1) or now.year)
    hh, mm = (int(m.group(4)), int(m.group(5))) if m.group(4) else (10, 0)
    t = datetime.datetime(y, int(m.group(2)), int(m.group(3)), hh, mm, tzinfo=BJ)
    if not m.group(1) and t < now - datetime.timedelta(days=180):  # 跨年：12 月写「01-05」是明年
        t = t.replace(year=y + 1)
    return int(t.timestamp())


def bj(ts):
    return datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""


def _log(c, tid, kind, text):
    c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)",
              (tid, store.now(), owner.current(), kind, text))


def message_moved(old, new):
    """Odo 把发给别人的几条合成了一条新的（onemessage.update）：在办里记着旧消息号的，换成新的。
    不换的话，对方在新的那条上贴表情、回话，没有在办认得它；进展里也还写着已经撤掉的那条"""
    if not old or not new:
        return []
    out = []
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open'").fetchall():
            asked, texts = _asked(r), [x["text"] or "" for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],))]
            hit = [m for m in old if m in asked or any(m in t for t in texts)]
            if not hit:
                continue
            if set(asked) & set(old):
                now_asked = list(dict.fromkeys(new if m in old else m for m in asked))
                c.execute("UPDATE todos SET asked=? WHERE id=?", (json.dumps(now_asked), r["id"]))
            _log(c, r["id"], "note", f"发给对方的 {'、'.join(hit)} 已撤，合成一条写全的新版 {new}，以后看这条")
            out.append(r["id"])
    return out


def _need(**kw):
    miss = [k for k, v in kw.items() if not (v or "").strip()]
    if miss:
        raise TodoError("这几项要写清楚：" + "、".join(miss))


def add(title, for_name, waiting, next_at, done_when, for_open_id=None, chat_id=None, message_id=None, system=None, note=None, now=None,
        goal=None, deliver_to=None, parent=None, watch=None, anytime=None, pipeline=None, pipeline_ctx=None, due_at=None, urgent=None, urgent_cost=None,
        address_at=None, address_src=None, kind=None):
    _need(**{"--title 什么事": title, "--for 谁提的": for_name, "--waiting 等谁或等什么": waiting, "--done-when 怎样算办完": done_when})
    from . import triage
    try:
        kind = triage.resolve_todo_kind(kind, title=title, goal=goal)
    except ValueError as e:
        raise TodoError(str(e))
    now = now or store.now()
    if next_at < now - 300:
        raise TodoError(f"下次看的时间 {bj(next_at)} 已经过了")
    if parent:
        p = _open(parent)
        if p["parent_id"]:
            raise TodoError(f"#{parent} 本身是 #{p['parent_id']} 的子项，子项只拆一层：挂到 #{p['parent_id']} 下面")
        goal, deliver_to = goal or p["goal"], deliver_to or p["deliver_to"]  # 子项沿用主线的目标和最终给谁
        chat_id, for_open_id, system = chat_id or p["chat_id"], for_open_id or p["for_open_id"], system or p["system"]
    # 没写就补成提的人、标题，记一笔让之后能改。
    # 不写就建不了的话，每被拒一次 Codex 都得再跑一遍，白费 token
    filled = []
    if not (deliver_to or "").strip():
        deliver_to = for_name
        filled.append(f"最终给{for_name.strip()}")
    if not (goal or "").strip():
        goal = title
        filled.append("要办成的就是标题这件")
    if filled:
        note = ((note or "").strip() + f"（没写的先记成：{'、'.join(filled)}；不对就 todo note --deliver-to / --goal 改）").strip()
    watch_json, auto = _check_sheet_watch(parse_watch(watch, now), for_open_id), []
    if not _watch_off(watch) and not title.strip().startswith(HANDOFF_PREFIX):
        watch_json, auto = with_auto(watch_json, auto_rules(f"{title} {waiting}", for_open_id), now)
    from . import rush
    with store.tx() as c:
        dup = c.execute("SELECT id FROM todos WHERE status='open' AND title=? AND for_name=?", (title.strip(), for_name.strip())).fetchone()
        if dup:
            raise TodoError(f"已经有一条一样的在办 #{dup['id']}：要记进展用 todo note {dup['id']}")
        cur = c.execute("""INSERT INTO todos (title, for_name, for_open_id, chat_id, source_message_id, system, waiting_on, done_when,
                           next_at, status, by_owner, created_at, updated_at, checks, goal, deliver_to, parent_id, watch, anytime, due_at, kind)
                           VALUES (?,?,?,?,?,?,?,?,?,'open',?,?,?,0,?,?,?,?,?,?,?)""",
                        (title.strip(), for_name.strip(), for_open_id, chat_id, message_id, system, waiting.strip(), done_when.strip(),
                         next_at, owner.current(), now, now, (goal or "").strip() or None, (deliver_to or "").strip() or None, parent,
                         with_pipeline(watch_json, pipeline, pipeline_ctx), 1 if anytime else None, due_at, kind))
        tid = cur.lastrowid
        u, sh = None, None
        if urgent:
            try:
                u, uextra = rush.apply_note(c, c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone(), None,
                                            f"{note or ''} {waiting}", now, urgent=urgent, cost=urgent_cost)
            except ValueError as e:
                raise TodoError(str(e))
            if u:
                c.execute("UPDATE todos SET urgent=? WHERE id=?", (rush.dump(u), tid))
                _log(c, tid, "urgent", "；".join(uextra))
        if address_at is not None or address_src:
            try:
                sh, sextra = rush.apply_ship(c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone(), now,
                                             address_at=address_at, address_src=address_src)
            except ValueError as e:
                raise TodoError(str(e))
            c.execute("UPDATE todos SET ship=? WHERE id=?", (json.dumps(sh, ensure_ascii=False), tid))
            _log(c, tid, "note", "；".join(sextra))
        if u:
            row = c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
            capped = rush.cap_next(next_at, now, r=row, u=u, waiting=waiting.strip(), sh=sh)
            if capped < next_at:
                next_at = capped
                c.execute("UPDATE todos SET next_at=? WHERE id=?", (next_at, tid))
        _log(c, tid, "add", ((note or "").strip() or f"建了：等{waiting.strip()}，{bj(next_at)} 再看")
             + (f"（{AUTO_NOTE}{'、'.join(auto)}）" if auto else ""))
        if parent:
            _log(c, parent, "note", f"拆出子项 #{tid}：{title.strip()}（等{waiting.strip()}）")
    return tid


def whose(tid, run_id=None):
    """这件在办是谁的事：{"open_id", "name", "open"}，没有这条返回 None。
    转交建的在办没记 open_id，只有会话号：是私聊就认对面那个人，群聊认不出人（open_id 给 None）。
    run_id 这一轮里刚结的也算没结：转交的在办常常一开头就标完成，接着才替他查"""
    c = store.db()
    r = c.execute("SELECT for_open_id, for_name, chat_id, status, closed_at FROM todos WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    oid = r["for_open_id"] or ""
    if not oid.startswith("ou_"):
        p = c.execute("SELECT peer_open_id FROM chats WHERE chat_id=? AND chat_mode='p2p'", (r["chat_id"] or "",)).fetchone()
        oid = p["peer_open_id"] if p else None
    is_open = r["status"] == "open"
    if not is_open and run_id and r["closed_at"]:
        from . import runs
        run = runs.db().execute("SELECT started_at FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        is_open = bool(run and run["started_at"] and r["closed_at"] >= run["started_at"])
    return {"open_id": oid or None, "name": r["for_name"], "open": is_open}


def get(tid):
    r = store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
    if not r:
        raise TodoError(f"没有在办 #{tid}")
    return r


def _open(tid):
    r = get(tid)
    if r["status"] != "open":
        raise TodoError(f"#{tid} 已经{STATUS.get(r['status'], r['status'])}了")
    return r


def note(tid, text, next_at=None, waiting=None, done_when=None, goal=None, deliver_to=None, asked=None, watch=None, anytime=None, due_at=None,
         urgent=None, urgent_cost=None, urgent_ask=None, address_at=None, address_src=None, shipped=None, shipped_at=None,
         parcel=None, ship_exclude=None, exclude_src=None, ship_sync=None, kind=None):
    """address_at / address_src：拿到本次收件地址的时间和凭据；shipped：实际出库或揽收的凭据（rush.py「按拿到地址起算」）。
    due_at：明确日期（unix 秒）；NO_DUE 是去掉。urgent：急件理由 / "none" 去掉；urgent_ask：为这件急事去问别人的那条 om（rush.py）"""
    _need(**{"--text 进展": text})
    from . import triage
    try:
        kind = triage.validate_kind(kind)
    except ValueError as e:
        raise TodoError(str(e))
    r = _open(tid)
    from . import rush
    try:
        u, uextra = rush.apply_note(store.db(), r, rush.load(r), f"{text} {waiting or ''}", store.now(), urgent=urgent, ask=urgent_ask, cost=urgent_cost)
        sh, sextra = rush.apply_ship(r, store.now(), address_at=address_at, address_src=address_src, shipped=shipped, shipped_at=shipped_at,
                                     parcel=parcel, exclude=ship_exclude, exclude_src=exclude_src, sync=ship_sync)
    except ValueError as e:
        raise TodoError(str(e))
    uextra += sextra
    if rush.ship_out_now(rush.load_ship(r), sh) and rush.ship_done_unmark(u):
        u = None
        uextra.append("已发出，系统因为两天没发出判的急件撤掉；签收照常跟")
    if u and next_at is not None:
        capped = rush.cap_next(next_at, store.now(), r=r, u=u,
                               waiting=waiting.strip() if waiting else r["waiting_on"], sh=sh)
        if capped < next_at:
            uextra.append(f"急件，下次查看压到 {bj(capped)}（写的是 {bj(next_at)}）")
            next_at = capped
    sets, args, extra = ["updated_at=?"], [store.now()], []
    if next_at is not None:
        sets += ["next_at=?", "checking_until=NULL", "parked_at=NULL"]
        args.append(next_at)
        extra.append(f"下次 {bj(next_at)}")
    if waiting:
        sets.append("waiting_on=?")
        args.append(waiting.strip())
        extra.append(f"改成等{waiting.strip()}")
        if next_at is None and self_wait(waiting) and (r["next_at"] or 0) > store.now():
            # 改成等自己办、却没给时间：别留着原来等别人时排的时间，马上接着办（不清 checking_until，正在跑的这轮跑完就接上）
            sets.append("next_at=?")
            args.append(store.now())
            extra.append("等的是自己，马上接着办")
    if done_when:
        sets.append("done_when=?")
        args.append(done_when.strip())
    if goal:
        sets.append("goal=?")
        args.append(goal.strip())
        extra.append(f"目标改成「{goal.strip()}」")
    if deliver_to:
        sets.append("deliver_to=?")
        args.append(deliver_to.strip())
        extra.append(f"最终给{deliver_to.strip()}")
    if asked:  # 为这件事问了人：记下是哪条，到点按它数「问了几天没回」
        mid = asked.strip()
        if not store.db().execute("SELECT 1 FROM sends WHERE message_id=? AND error IS NULL LIMIT 1", (mid,)).fetchone():
            raise TodoError(f"--asked {mid} 不是 Odo 发出去的消息")
        sets.append("asked=?")
        args.append(json.dumps(_asked(r) + ([mid] if mid not in _asked(r) else [])))
        extra.append(f"问在 {mid}")
    elif waiting and waiting.strip() != (r["waiting_on"] or ""):  # 改成等别的了，之前的提问不再算
        sets.append("asked=NULL")
    watch_json, watch_set = None, False
    if watch:
        watch_json, watch_set = _keep_pipeline(_check_sheet_watch(parse_watch(watch, store.now()), r["for_open_id"]), _watch(r)), True
        extra.append("不等了" if watch_json is None else "等的人 / 单子换了")
    if waiting and not _watch_off(watch) and not r["title"].startswith(HANDOFF_PREFIX):
        # 只认这次新写进来的单号：原来就写着的，挂不挂之前已经定过（可能是他 --watch none 特意不盯）
        merged, auto = with_auto(watch_json if watch_set else r["watch"],
                                 auto_rules(waiting, r["for_open_id"], skip=f"{r['title']} {r['waiting_on'] or ''}"), store.now())
        if auto:
            watch_json, watch_set = merged, True
            extra.append(AUTO_NOTE + "、".join(auto))
    if watch_set:
        sets.append("watch=?")
        args.append(watch_json)
    if anytime is not None:
        sets.append("anytime=?")
        args.append(1 if anytime else None)
        extra.append("下班后到点也跑，只自查办单不找人" if anytime else "只在上班时间跑")
    if due_at is not None:
        sets.append("due_at=?")
        args.append(None if due_at == NO_DUE else due_at)
        extra.append("去掉明确日期" if due_at == NO_DUE else f"明确日期 {bj(due_at)}")
    if kind is not None:
        sets.append("kind=?")
        args.append(kind)
        extra.append(f"事类改成 {kind}")
    if u != rush.load(r):
        sets.append("urgent=?")
        args.append(rush.dump(u))
    if sh is not None:
        sets.append("ship=?")
        args.append(json.dumps(sh, ensure_ascii=False))
    extra += uextra
    with store.tx() as c:
        c.execute(f"UPDATE todos SET {', '.join(sets)} WHERE id=?", (*args, r["id"]))
        _log(c, r["id"], "note", text.strip() + (f"（{'，'.join(extra)}）" if extra else ""))


def close(tid, text, status="done", close_children=False):
    """闭环 / 不办了。主线还有没收的子项要先收，或者 close_children 一起收（「主线已办完，这条不用了」）。
    子项收了，主线马上到点（next_at=现在），让 Codex 接着看主线：换下一条路，或者整件办完"""
    _need(**{("--result 结果" if status == "done" else "--reason 为什么不办了"): text})
    r = _open(tid)
    now = store.now()
    kids = store.db().execute("SELECT id, title FROM todos WHERE parent_id=? AND status='open'", (r["id"],)).fetchall()
    if kids and not close_children:
        raise TodoError(f"#{tid} 下面还有没收的子项：" + "、".join(f"#{k['id']} {k['title']}" for k in kids)
                        + "。先把它们 done / drop，或者加 --close-children 一起收")
    with store.tx() as c:
        for k in kids:
            c.execute("UPDATE todos SET status='dropped', result=?, closed_at=?, updated_at=?, checking_until=NULL WHERE id=?",
                      (f"主线 #{tid} 已收：{text.strip()}", now, now, k["id"]))
            _log(c, k["id"], "dropped", f"主线 #{tid} 已收，这条不用了")
        c.execute("UPDATE todos SET status=?, result=?, closed_at=?, updated_at=?, checking_until=NULL WHERE id=?",
                  (status, text.strip(), now, now, r["id"]))
        _log(c, r["id"], status, text.strip())
        from . import decisions   # 挂在这件在办上的「本次」跟着作废
        decisions.close_for_todo(r["id"], c)
        for k in kids:
            decisions.close_for_todo(k["id"], c)
        if r["parent_id"]:
            c.execute("UPDATE todos SET next_at=MIN(next_at, ?), parked_at=NULL, updated_at=? WHERE id=? AND status='open'", (now, now, r["parent_id"]))
            _log(c, r["parent_id"], "note", f"子项 #{tid}{STATUS.get(status, status)}：{text.strip()}（主线接着看）")
    from . import taskcard   # 任务卡上没点的按钮收掉
    for x in (r["id"], *(k["id"] for k in kids)):
        taskcard.closed(x, status)


def logs(tid):
    return [dict(x) for x in store.db().execute("SELECT * FROM todo_logs WHERE todo_id=? ORDER BY at, id", (tid,))]


def _row(r, with_logs=False):
    d = dict(r)
    d["status_text"] = "搁着" if d["status"] == "open" and d.get("parked_at") else STATUS.get(d["status"], d["status"])
    d["next_bj"] = bj(d["next_at"])
    d["created_bj"], d["closed_bj"] = bj(d["created_at"]), bj(d["closed_at"])  # 页面统一显示北京时间
    d["due_bj"] = bj(d.get("due_at"))
    from . import rush
    d["urgent_info"] = rush.load(r) if d["status"] == "open" else None
    k = rush.ship_clock(r) if d["status"] == "open" else None
    if k:
        k.update(start_bj=bj(k["start"]), deadline_bj=bj(k["deadline"]), out_bj=bj(k["out_at"]))
    d["ship_info"] = k
    from . import leave
    d["leave_info"] = leave.info(r)
    w = _watch(d) if d["status"] == "open" else None
    if w and any(x.get("type") for x in w.get("rules") or []):   # 挂了等系统里东西变的 --watch：盯上没有说清楚，别让 Codex 以为盯着其实查不通
        d["watch_text"] = ("还没盯上或这会儿查不通：照旧到点自己查，别指望它叫你" if not sys_watched(d, store.now())
                           else f"盯着呢（{bj(w['sys_ok'])} 查过，没变），但承运商那头这边看不到：揽收、到哪了、签收照旧到点自己去承运商查" if watch_blind(d)
                           else f"盯着呢（{bj(w['sys_ok'])} 查过，没变；一变就叫你）")
    if w and isinstance(w.get("pipeline"), dict):   # 流水线管的：别让 Codex 到点又从头查一遍、再回填一次
        d["pipeline_text"] = (f"这件归流水线 {w['pipeline'].get('tool')} 管：单子有进展它自己回填、自己告诉提的人；"
                              "它办不了会写明原因叫你。它没叫你时别重复回填、重复通知，提的人来问就照系统里查到的答")
    if with_logs:
        d["logs"] = [dict(x, at_bj=bj(x["at"])) for x in logs(d["id"])]
        c = store.db()
        d["children"] = [{"id": k["id"], "title": k["title"], "status": k["status"], "status_text": STATUS.get(k["status"], k["status"]),
                          "waiting_on": k["waiting_on"], "next_bj": bj(k["next_at"]), "result": k["result"]}
                         for k in c.execute("SELECT * FROM todos WHERE parent_id=? ORDER BY id", (d["id"],))]
        if d.get("parent_id"):
            p = c.execute("SELECT * FROM todos WHERE id=?", (d["parent_id"],)).fetchone()
            if p:
                d["parent"] = {"id": p["id"], "title": p["title"], "status": p["status"], "goal": p["goal"], "done_when": p["done_when"]}
    return d


def listing(include_closed=False, person=None, limit=200, with_logs=False):
    q, args = "SELECT * FROM todos", []
    conds = [] if include_closed else ["status='open'"]
    if person:
        from . import people
        keys = people.name_keys(person) or [person]   # 别人也叫这个的名字不单拿来搜（两个同名的人互相串在办）
        conds.append("(" + " OR ".join(["for_name LIKE ? OR title LIKE ? OR waiting_on LIKE ? OR deliver_to LIKE ? OR goal LIKE ?"] * len(keys)) + ")")
        for k in keys:
            args += [f"%{k}%"] * 5
    if conds:
        q += " WHERE " + " AND ".join(conds)
    q += " ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, CASE status WHEN 'open' THEN next_at ELSE -closed_at END LIMIT ?"
    return [_row(r, with_logs) for r in store.db().execute(q, (*args, limit))]


def stale(min_checks=5, limit=100):
    """空转预警（主人 11-30）：连续查了 >=min_checks 次还没闭环的活跃在办，按检查次数降序"""
    rows = store.db().execute(
        "SELECT * FROM todos WHERE status='open' AND parked_at IS NULL AND COALESCE(checks,0)>=? ORDER BY checks DESC, id ASC LIMIT ?",
        (int(min_checks), limit),
    ).fetchall()
    return [_row(r, with_logs=False) for r in rows]


def due(claim=False, now=None, minutes=CLAIM_MIN, handoff_only=False, notify=None, no_handoff=False, anytime_only=False,
        clicked_only=False, waiting=()):
    """到点该回头看的（next_at 到了、没人正在看）；claim 时认领 minutes 分钟，别的进程不会重复拿。
    handoff_only：只要 Claude 转交的（对方多半正在线等回话，下班时间也接）；
    anytime_only：只要标了「夜里可跑」的，下班时间用；这时不搁置、不报主人、不叫醒搁着的，那些留到上班（主人 12-01）；
    no_handoff：不要转交的（转交在代回进程里单独一条通道，不跟普通在办排队，主人 12-01）；
    clicked_only：只要刚点了按钮卡的，代回进程每办完一组问一次，拿到的插到最前面办（主人 12-24）；waiting 是它领了还没轮到的几件，
    这几件里被点了的也返回，不算再看一次。返回的每件带 clicked：刚被点、还没人看过

    搁着的事（parked_at）不到点；他一有动静就自动回到在办。问了几天没回的在这里处理，只在 claim 时动数据（_stale）。"""
    now = now or store.now()
    clicked, waiting = set(), {int(x) for x in waiting or ()}
    if clicked_only:
        from . import taskcard
        clicked = {*_wake_clicked(now, waiting), *_adopt_clicked(now), *taskcard.wake(now, waiting)} if claim else set()
        if not clicked:
            return []
    elif claim and not handoff_only and not anytime_only:
        expire(now=now)
        _unpark_replied(now)
        _wake_group_answered(now)
        _wake_p2p_reacted(now)
        _wake_watched(now)
        from . import taskcard
        clicked = {*_wake_clicked(now), *_adopt_clicked(now), *taskcard.wake(now)}
        from . import rush
        rush.maybe_scan(now)
        rush.wake(now)
        from . import leave
        leave.wake(now)
    extra = " AND title LIKE ?" if handoff_only else " AND title NOT LIKE ?" if no_handoff else ""
    night = " AND anytime=1" if anytime_only else ""
    args = (now, now, HANDOFF_PREFIX + "%") if extra else (now, now)
    with store.tx() as c:
        rows = c.execute(f"""SELECT * FROM todos WHERE status='open' AND parked_at IS NULL AND next_at<=?
                            AND (checking_until IS NULL OR checking_until<?{f" OR id IN ({','.join(map(str, sorted(waiting)))})" if waiting else ""}){extra}{night}
                            ORDER BY CASE WHEN urgent IS NULL THEN 1 ELSE 0 END, next_at""", args).fetchall()
        if clicked_only:
            rows = [r for r in rows if r["id"] in clicked]
        stale = {} if anytime_only else {r["id"]: n for r in rows if (n := _unanswered_days(c, r)) >= noreply_max()}
        park_ids = {r["id"] for r in rows if r["id"] in stale and not _critical(r)}
        rows = [r for r in rows if r["id"] not in park_ids]
        if claim and not handoff_only and not anytime_only and precheck_on():
            rows = [r for r in rows if r["id"] in stale or not _defer_quiet(c, r, now)]
        if claim:
            for r in rows:
                w = _watch(r)
                w and w.update(seen=now * 1000)   # 这一轮会自己翻群，到现在为止的都算看过；跑着时来的下一轮再叫
                c.execute("UPDATE todos SET checking_until=?, checks=checks+?, watch=? WHERE id=?",
                          (now + minutes * 60, 0 if r["id"] in waiting else 1, json.dumps(w) if w else r["watch"], r["id"]))
    if claim:
        for tid in park_ids:
            park(tid, f"这件事在 {stale[tid]} 个工作日里都问过、没回，先搁着不再追问；有动静再接着办")
        for r in rows:
            if r["id"] in stale:
                _escalate(r, stale[r["id"]], now, notify)
    out = [_row(get(r["id"]), with_logs=True) for r in rows]
    for t in out:  # 上一个进程领了没轮到、重启放回来的，靠最后一条进展认
        t["clicked"] = t["id"] in clicked or (t.get("logs") or [{}])[-1].get("kind") == "clicked"
    if claim and out:
        talk = talk_chats(rows, now)
        for t in out:
            t["talk_chats"] = talk.get(t["id"], [])
    return out


# ---- 在办发过消息的会话----
# 在办那轮只占住提的人的会话，它去问的第三个人的会话是空的，代回就会同时开跑，同一条消息各回一遍。到点认领时把它最近发过消息的会话一起给代回进程（codexreply.chat_turn），一起占住。
TALK_DAYS = 3
_TODO_IN_THREAD = re.compile(r"#(\d+)(?!\d)")


def talk_chats(rows, now=None, days=TALK_DAYS):
    """{在办 id: [它最近 days 天发过消息的会话 chat_id, …]}：自己那轮（对话名带 #id）发的、跟同一人别的在办合跑那轮
    （对话名是「<名字> N 件」，哪几件看 todo_ids；12-28 前的没记，按名字对）发的、加急时去问别人的那几条所在的会话，加上提的人的私聊。不含它自己的会话和主人本人的单聊。
    提的人的私聊一直算：在办挂在群里时，会跟私聊回他的那一轮同时办同一件事（一轮发确认卡、一轮直接写）"""
    import os
    from . import rush, runs
    now = now or store.now()
    owner = {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}
    c = runs.db()
    if owner:
        owner |= {ch for (ch,) in c.execute(f"SELECT chat_id FROM chats WHERE peer_open_id IN ({','.join('?' * len(owner))})",
                                            sorted(owner)).fetchall()}
    sent = c.execute("""
        SELECT r.thread_name, r.subject, r.todo_ids, COALESCE(s.chat_id, ch.chat_id, s.receive_id) AS chat
        FROM sends s JOIN agent_runs r ON r.id = s.run_id
        LEFT JOIN chats ch ON ch.peer_open_id = s.receive_id
        WHERE s.sent_at >= ? AND s.error IS NULL AND s.message_id IS NOT NULL
          AND (r.thread_name LIKE '%--在办--%' OR r.thread_name LIKE '%--转交--%')""", (now - days * 86400,)).fetchall()
    out = {}
    for r in rows:
        tid, mine = r["id"], set()
        person = (r["for_name"] or "").strip()
        for x in sent:
            name = x["thread_name"] or ""
            ids = {int(m) for m in _TODO_IN_THREAD.findall(name) + re.findall(r"\d+", x["todo_ids"] or "")}
            group = bool(person) and (x["subject"] or "").startswith(person + " ") and (x["subject"] or "").endswith("件")
            if tid in ids or (not ids and group):
                mine.add(x["chat"])
        mine.update(a.get("chat") for a in rush.asks(rush.load(r)))
        if r["for_open_id"]:
            mine.add(_p2p_chat(r["for_open_id"]))
        out[tid] = sorted(ch for ch in mine if ch and ch.startswith("oc_") and ch != r["chat_id"] and ch not in owner)
    return out


# ---- 过期自动清掉----
# 12-10 在办 87 条，建了一周以上的 36 条：多数是「等某人自行答复」「等他点卡」，Codex 每次到点看一眼、再往后推三五天，
# 一条看了 40 多次也没收。规则：挂满 EXPIRE_DAYS 天、又没有明确日期（--due：对方答应的日子、档期、出榜日、预计送达日）的，
# 或者约定的日子过了 EXPIRE_GRACE 还没收的，直接收成「不办了」，子项一起收。真有日子的记 --due 就留着；收错了 todo reopen。
EXPIRE_GRACE = 86400
NO_DUE = -1
EXPIRE_TAG = "自动清掉："


def expire_days():
    import os
    try:
        return max(1, int(os.environ.get("ODO_TODO_EXPIRE_DAYS") or 7))
    except ValueError:
        return 7


def expirable(now=None):
    """会被自动清掉的主线在办（子项跟着主线收，不单独算）"""
    now = now or store.now()
    days = expire_days()
    rows = store.db().execute(
        """SELECT * FROM todos WHERE status='open' AND parent_id IS NULL AND created_at<=?
           AND (due_at IS NULL OR due_at<?) AND (checking_until IS NULL OR checking_until<?)
           AND urgent IS NULL ORDER BY created_at""",
        (now - days * 86400, now - EXPIRE_GRACE, now)).fetchall()
    # 流水线管的单子由流水线自己收；急件不清（货还没寄出就因为「约定日子已过」被清掉的话，要靠人 reopen）
    return [r for r in rows if not pipeline_of(r)]


def _expire_reason(r, now):
    days = (now - r["created_at"]) // 86400
    if r["due_at"]:
        return f"{EXPIRE_TAG}约定的 {bj(r['due_at'])} 已过、挂了 {days} 天还没收；还要办就 todo reopen 并记新的 --due"
    return f"{EXPIRE_TAG}挂了 {days} 天，没有明确日期；还要办就 todo reopen 并记 --due"


def expire(now=None, dry_run=False):
    now = now or store.now()
    out = []
    for r in expirable(now):
        reason = _expire_reason(r, now)
        out.append({"id": r["id"], "title": r["title"], "for_name": r["for_name"], "created_bj": bj(r["created_at"]),
                    "due_bj": bj(r["due_at"]), "checks": r["checks"], "reason": reason})
        if not dry_run:
            try:
                close(r["id"], reason, "dropped", close_children=True)
            except TodoError:
                pass   # 同时被别人收了
    return out


# ---- 预检----
# 12-08 看 7 天记录：在办复查占了近一半 token，六成多的轮次结果是「还在等」。不少是 Codex 自己定了一两小时后再看，
# 中间等的人没说话、单子也没人动，起一整轮会话只是把下次时间往后挪。这里在起会话之前先看一眼：上一轮 Codex 查完以后
# 有没有新动静；没有、离上一轮又还不到最短间隔，就直接顺延到间隔满，不起会话。间隔满了照常跑（等系统的当天两三小时看一次，
# 主人 11-30），所以不会一直不看；有动静的（他说话、点卡片、群里等的人回了、有人补了进展）照旧马上叫起来。
PRECHECK_GAP_SYS = 2 * 3600       # 等系统里的单子动（出库、审批、备案……）：最短隔这么久再看
PRECHECK_GAP_PERSON = 3 * 3600    # 等人回话：他一说话就会叫起来，空等时隔这么久再看
PRECHECK_GAP_WATCHED = 8 * 3600   # 单子挂了 --watch 而且代回进程正盯着（sys_watched）：一变就会叫起来，空等时一天看一两次就够；监控看不全的（watch_blind）不算
SYS_OK_FRESH = 20 * 60            # 代回进程每 5 分钟报一次「盯着呢」；超过这么久没报（Mac 睡了、查不通）就当没盯，回到平常的间隔
PRECHECK_TAG = "预检："
_SYS_WAIT = re.compile(r"出库|发货|发出|揽收|签收|妥投|入库|上架|轨迹|物流|审批|审核|备案|配货|下推|建单|状态|生效|到账|到货|运单")
# 这些进展是系统替人记的「有动静了」，不是 Codex 查完写的，后面要马上接着办
_WAKE_TEXT = re.compile(r"有动静了|在群里有回应|等的人在群里说话了|在系统里变了|交回来：|拆出子项|又一条转交|已报给主人|子项 #|自动顺延|限流|被重启")
# 进展里写的消息 / 卡片编号。Codex 常紧跟着汉字写（「已发确认卡om_x100…」），不能用 \b：汉字也算单词字符，中间没有边界，
# 认不出来，点了卡就没人接
_OM = re.compile(r"(?<![0-9A-Za-z_])om_[0-9a-z]+")
# 等的是 Odo 自己（核对、整理、筛……）：没人会来「有动静」，到点就得接着办，不能空等（说了「接着办」却排在一小时后）
_SELF_WAIT = re.compile(r"^\s*(等\s*)?(Odo|我自己|自己)", re.I)


def self_wait(waiting):
    return bool(_SELF_WAIT.match(waiting or ""))


def precheck_on():
    """到点前要不要先预检、没新动静就顺延。默认关：
    试下来顺延得极少，却会把「几点后给他发确认卡」这种到点有事要办的推到下班后。
    模型定的下次时间就是它的判断，系统看不出它是随手定的还是到时有事要办；当天补的「写了钟点不顺延」只认写出来的钟点，
    「一小时后」「下班前」认不出。省得极少、会拖慢同事在等的事，所以到点一律照常叫。监控「一变就叫」不受影响。
    要重新打开：环境变量 ODO_TODO_PRECHECK=on（写在服务端的环境变量文件里）。"""
    import os
    return (os.environ.get("ODO_TODO_PRECHECK") or "off").lower() in ("on", "1", "yes", "true")


def _last_check(c, r):
    """上一轮 Codex 查完写的进展（unix 秒），之后没别人记过东西才算；不是就返回 None（要马上看）"""
    for lg in c.execute("SELECT * FROM todo_logs WHERE todo_id=? ORDER BY at DESC, id DESC LIMIT 20", (r["id"],)).fetchall():
        if lg["kind"] == "auto" and (lg["text"] or "").startswith(PRECHECK_TAG):
            continue
        text = lg["text"] or ""
        if lg["kind"] != "note" or lg["by_owner"] != "codex" or "【" in text or "以这条为准" in text or _WAKE_TEXT.search(text):
            return None
        return lg["at"]
    return None


def _related_chats(c, r):
    """这件事牵涉的会话：提的人的单聊、问过话的那几条（--asked、进展里写的 om_）所在的会话、--watch 的群"""
    chats = {r["chat_id"]} if r["chat_id"] else set()
    oms = set(_asked(r))
    for lg in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],)).fetchall():
        oms.update(_OM.findall(lg["text"] or ""))
    oms = list(oms)
    for i in range(0, len(oms), 200):
        part = oms[i:i + 200]
        q = ",".join("?" * len(part))
        chats.update(x[0] for x in c.execute(f"SELECT chat_id FROM sends WHERE message_id IN ({q}) AND chat_id IS NOT NULL", part))
        chats.update(x[0] for x in c.execute(f"SELECT chat_id FROM messages WHERE message_id IN ({q})", part))
    w = _watch(r) or {}
    from_ids = set()
    for rule in w.get("rules") or []:
        if rule.get("chat"):
            chats.add(rule["chat"])
            from_ids.update(rule.get("from") or [])
    return {x for x in chats if x}, from_ids


def _stirred(c, r, since):
    """since（unix 秒）之后这件事有没有新动静。单聊里对方说话、点卡片、贴表情都算；
    群里只算 --watch 等的人说话、引用 Odo 的消息、@ Odo（别人在群里聊别的不算，不然热闹的群永远省不下来）"""
    if c.execute("SELECT 1 FROM todos WHERE parent_id=? AND updated_at>? LIMIT 1", (r["id"], since)).fetchone():
        return True
    chats, from_ids = _related_chats(c, r)
    from . import grouppending
    try:
        bot = grouppending._bot_id()
    except Exception:
        bot = None
    ms = since * 1000
    for chat in chats:
        mode = (c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (chat,)).fetchone() or [None])[0]
        if mode != "group":   # 单聊（查不到类型的也按单聊算，宁可多跑）
            if _last_response(c, chat) > since:
                return True
            continue
        for m in c.execute("""SELECT sender_id, parent_id, mentions FROM messages WHERE chat_id=? AND sender_type='user'
                              AND COALESCE(deleted,0)=0 AND create_time>?""", (chat, ms)).fetchall():
            if m["sender_id"] in from_ids or (bot and bot in (m["mentions"] or "")):
                return True
            if m["parent_id"] and c.execute(f"SELECT 1 FROM sends WHERE message_id=? UNION SELECT 1 FROM messages WHERE message_id=? AND {store.odo_sql()}",
                                            (m["parent_id"], m["parent_id"])).fetchone():
                return True
        mine = "message_id IN (SELECT message_id FROM sends WHERE chat_id=?)"
        if c.execute(f"SELECT 1 FROM card_actions WHERE {mine} AND at>? LIMIT 1", (chat, since)).fetchone():
            return True
    return False


# 模型定这个时间是有事要办，不是随手定的：上一轮进展或在等的事里写到了这个钟点（主人 12-09）。
# 例：写了「18:49 或之后复查，给他发确认卡」，到点被预检推到下班后，第二天早上都没办。
# 预检只看得出「有没有人说话、单子变没变」，看不出这种；挂了监控 8 小时那一档同理（监控看不见库存、调拨表、模型自己定的钟点）。
_CLOCK = re.compile(r"(?<![\d:：])(?:(?P<md>\d{1,2}[-/]\d{1,2})\s*|(?P<tom>明天|明早|明日|明晚|次日)\D{0,4})?(?P<pm>下午|傍晚|晚上)?\s*"
                    r"(?P<h>\d{1,2})(?:[:：](?P<m>\d{2})|\s*[点时](?:(?P<half>半)|(?P<m2>\d{1,2})分?)?)(?!\d)")
TIMED_SLACK = 3600    # 写的钟点和定的再看时间差在这以内，算同一个
_NEXT_STAMP = re.compile(r"下次 \d{2}-\d{2} \d{2}:\d{2}")   # todo note 带 --next 时系统自己在进展末尾记的「下次 12-10 09:30」：每条都有，不是模型写的钟点


def timed(text, written_at, next_at):
    """text（written_at 时写的）里有没有写到 next_at 这个钟点。只认写的时候还没到的钟点：进展里满是「16:41 确认」这种已经过去的"""
    w = datetime.datetime.fromtimestamp(written_at, BJ)
    for m in _CLOCK.finditer(_NEXT_STAMP.sub("", text or "")):
        h, mi = int(m["h"]), int(m["m"] or m["m2"] or (30 if m["half"] else 0))
        if m["pm"] and h < 12:
            h += 12
        if h > 23 or mi > 59:
            continue
        day = w.date() + datetime.timedelta(days=1 if m["tom"] else 0)
        if m["md"]:
            mo, d = (int(x) for x in re.split(r"[-/]", m["md"]))
            try:
                day = datetime.date(w.year + (1 if mo < w.month - 6 else 0), mo, d)
            except ValueError:
                continue
        t = datetime.datetime.combine(day, datetime.time(h, mi), BJ).timestamp()
        if t > written_at and abs(t - next_at) <= TIMED_SLACK:
            return True
    return False


def precheck(c, r, now):
    """不用起会话、该顺延到哪（unix 秒）；要照常跑返回 None"""
    if (r["title"] or "").startswith(HANDOFF_PREFIX) or r["escalated_at"] or (r["checks"] or 0) < 2 or self_wait(r["waiting_on"]):
        return None
    last = _last_check(c, r)
    if not last:
        return None
    said = c.execute("SELECT text FROM todo_logs WHERE todo_id=? AND at=? AND kind='note' AND by_owner='codex' ORDER BY id DESC LIMIT 1",
                     (r["id"], last)).fetchone()
    if r["next_at"] and timed(f"{said['text'] if said else ''} {r['waiting_on'] or ''}", last, r["next_at"]):
        return None
    gap = (PRECHECK_GAP_WATCHED if sys_watched(r, now) and not watch_blind(r)
           else PRECHECK_GAP_SYS if _SYS_WAIT.search(r["waiting_on"] or "") else PRECHECK_GAP_PERSON)
    target = last + gap
    if now >= target or _stirred(c, r, last):
        return None
    return target


def sys_watched(r, now):
    """这件挂着等系统里单子变的 --watch，而且代回进程刚报过「都查得通、盯着呢」（watch_beat）"""
    w = _watch(r) or {}
    return any(x.get("type") for x in w.get("rules") or []) and now - (w.get("sys_ok") or 0) <= SYS_OK_FRESH


# 盯着也看不全的情况：
# 1) 货已经交给承运商、系统里又没有这票的轨迹（代回进程报上来的 blind）：揽收、到哪了、签收这边都看不到；
# 2) 只挂了任务 / 邮件 / 表格的监控，等的却是承运商那头的事：监控管不到那一头。
# 这两种不拉长到 8 小时，回到平常的间隔（等系统 2 小时、等人 3 小时），照旧自己去承运商看。
_CARRIER_WAIT = re.compile(r"揽收|首扫|轨迹|妥投|派送|清关|签收|送达|取件|承运商|快递|物流|包裹|运单|到货|派件|投递|配送|在途|海关|顺丰|邮政|17TRACK|Track123|DHL|UPS|USPS|FedEx|Royal Mail|Evri|DPD|GLS", re.I)


# 看得到承运商那头的监控类型（systems.json 里登记的系统名）：自己接了查轨迹的系统就加进来，默认没有
CARRIER_KINDS = set()


def watch_blind(r):
    """挂着监控、也盯上了，但等的东西监控看不全"""
    w = _watch(r) or {}
    if w.get("blind"):
        return True
    kinds = {x.get("type") for x in w.get("rules") or [] if x.get("type")}
    return bool(kinds) and not kinds & CARRIER_KINDS and bool(_CARRIER_WAIT.search(r["waiting_on"] or ""))


def watch_beat(ids, now=None, blind=()):
    """代回进程每趟查完报一次：这几件等的单子都查得通、没变。只记个时间（不算进展、不动下次时间），预检靠它把空等的间隔拉长。
    blind：其中哪几件的货已经在承运商手里、这边看不到轨迹"""
    now = now or store.now()
    blind = set(blind or ())
    done = []
    with store.tx() as c:
        for tid in dict.fromkeys(ids):
            r = c.execute("SELECT * FROM todos WHERE id=? AND status='open'", (tid,)).fetchone()
            w = _watch(r) if r else None
            if not w or not any(x.get("type") for x in w.get("rules") or []):
                continue
            w["sys_ok"] = now
            w.pop("blind", None)
            if tid in blind:
                w["blind"] = True
            c.execute("UPDATE todos SET watch=? WHERE id=?", (json.dumps(w, ensure_ascii=False), tid))
            done.append(tid)
    return done


def _defer_quiet(c, r, now):
    """预检命中就顺延、记一笔（不算检查次数），返回 True"""
    try:
        target = precheck(c, r, now)
    except Exception:
        return False   # 预检自己出错不能耽误办事：照常跑
    if not target:
        return False
    c.execute("UPDATE todos SET next_at=? WHERE id=?", (target, r["id"]))   # 不动 updated_at：主线靠子项的 updated_at 认动静
    c.execute("INSERT INTO todo_logs (todo_id, at, by_owner, kind, text) VALUES (?,?,?,?,?)",
              (r["id"], now, "precheck", "auto", f"{PRECHECK_TAG}{bj(_last_check(c, r))} 查过之后没有新动静，这次不起会话，顺延到 {bj(target)}"))
    return True


def noreply_max():
    """同一件事分在几个工作日问过都没回，才算没回（主人 11-30）"""
    import os
    try:
        return int(os.environ.get("ODO_TODO_NOREPLY_MAX") or 3)
    except ValueError:
        return 3


# 货没发、钱没付的事不能因为没人回就搁下：报给主人定（主人 11-30）。宁可多报，误判只是多问主人一句
_CRITICAL = re.compile(r"寄|发货|发出|补发|揽收|运单|物流|包裹|签收|到货|入库|配货|备货|要货|样品|付款|打款|结算|报价|费用|金额|计费|退款|赔")


def _critical(r):
    from . import people
    if r["for_open_id"] and r["for_open_id"] == people.owner_open_id():
        return False  # 主人自己的事没有再往上报的人
    import os
    if r["chat_id"] and r["chat_id"] == os.environ.get("FEISHU_OWNER_CHAT_ID"):
        return False
    return bool(_CRITICAL.search(" ".join(r[k] or "" for k in ("title", "goal", "done_when"))))


def _last_response(c, chat_id):
    """他在这个单聊里最后一次有动静（unix 秒）：说话、点卡片、给 Odo 的消息贴表情都算。
    刚点了卡片按钮的，只看消息的话还算没回"""
    if not chat_id:
        return 0
    said = c.execute("SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0",
                     (chat_id,)).fetchone()[0]
    mine = "message_id IN (SELECT message_id FROM sends WHERE chat_id=?)"
    clicked = c.execute(f"SELECT MAX(at) FROM card_actions WHERE {mine}", (chat_id,)).fetchone()[0]
    reacted = c.execute(f"""SELECT MAX(action_time) FROM msg_reactions WHERE operator_type='user' AND COALESCE(deleted,0)=0
                            AND {mine}""", (chat_id,)).fetchone()[0]
    return max(int(said or 0) // 1000, int(clicked or 0), int(reacted or 0) // 1000)


def _asked(r):
    try:
        return json.loads(r["asked"] or "[]")
    except ValueError:
        return []


def _unanswered_days(c, r):
    """这件事问了提的人几个工作日都没回：只数 todo note --asked 记下的提问（问过别人的、别的事、交付结果、报错通知都不算），
    要在他最后一次有动静之后、没撤回，同一天问几次算一天。

    11-27 那版数的是「这个单聊里 Odo 连发了几条」，把等物流的（Chris 电池）、答应要给的（May 前五）、一次没问过的（锐闻低消）都收掉了。"""
    if not r["chat_id"] or (r["title"] or "").startswith(HANDOFF_PREFIX):
        return 0
    from . import workhours
    last, days = _last_response(c, r["chat_id"]), set()
    for mid in _asked(r):
        x = c.execute("SELECT MIN(sent_at) FROM sends WHERE message_id=? AND chat_id=? AND error IS NULL", (mid, r["chat_id"])).fetchone()[0]
        if not x or x <= last:
            continue
        if c.execute("SELECT 1 FROM messages WHERE message_id=? AND COALESCE(deleted,0)=1", (mid,)).fetchone():
            continue
        d = datetime.datetime.fromtimestamp(x, BJ).date()
        if workhours.is_workday(d):
            days.add(d)
    return len(days)


def park(tid, reason):
    """搁着：不收尾、不再追问；他一有动静（_unpark_replied）或有人 note --next / 子项收了，就回到在办。子项各看各的，不跟着动"""
    _need(**{"--reason 为什么搁着": reason})
    r = _open(tid)
    now = store.now()
    with store.tx() as c:
        c.execute("UPDATE todos SET parked_at=?, updated_at=?, checking_until=NULL WHERE id=?", (now, now, r["id"]))
        _log(c, r["id"], "parked", reason.strip())


WOKE = "有动静了，接着办"


def _woke_for_nothing(c, r):
    """上次被他一句话叫醒，看完没进展又原样搁下了：最近两条进展就是「叫醒、又搁着」（系统的急件提示不算进展）"""
    rows = c.execute("SELECT kind, text FROM todo_logs WHERE todo_id=? AND kind<>'urgent' ORDER BY id DESC LIMIT 2", (r["id"],)).fetchall()
    return len(rows) == 2 and rows[0]["kind"] == "parked" and (rows[1]["text"] or "").endswith(WOKE)


def _quoted_since(c, r):
    """搁下之后，他有没有引用这件事的消息说话（建它的那条、问他的、进展里记着的）"""
    texts = [x["text"] or "" for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],))]
    mids = {r["source_message_id"]} | set(_asked(r)) | {m for t in texts for m in _OM.findall(t)}
    return any(x["parent_id"] in mids for x in c.execute(
        """SELECT parent_id FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
           AND COALESCE(parent_id,'')<>'' AND create_time>?""", (r["chat_id"], r["parked_at"] * 1000)))


def _unpark_replied(now):
    """搁着的，他一有动静就叫醒。叫醒过一次、看完没进展又搁下的，他说别的话不再叫（不然
    他每聊一句就叫醒一轮，轮轮白跑）；引用这件事的消息才叫，点卡片、贴表情另有 _wake_clicked、_wake_p2p_reacted。
    不引用、但说到了这件的，回他的那一轮看得到这件搁着（codexreply._todo_line），由它 note --next 接上。"""
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open' AND parked_at IS NOT NULL").fetchall():
            if _last_response(c, r["chat_id"]) <= r["parked_at"] or (_woke_for_nothing(c, r) and not _quoted_since(c, r)):
                continue
            c.execute("UPDATE todos SET parked_at=NULL, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (now, now, r["id"]))
            _log(c, r["id"], "note", f"{r['for_name'] or '他'}{WOKE}")


# 在群里点名请人办的事，对方接着回、但没引用也没 @Odo，群聊规则（只认主人 @Odo 和引用 Odo）不叫 Codex，在办就干等到原定时间
# （例：Odo 在群里 @ 人报了一个编号，她 20 分钟后回「[OK]」，在办还排在几小时后）。
# 这里只提前在办，不放宽群聊规则：认「在办里记着的那条群消息」@ 到的人。
ASK_WINDOW = 7 * 86400   # 群里那条请求发出多久内算数
ANSWER_SETTLE = 60       # 对方停多少秒再看
ANSWER_MAX = 3           # 一条请求最多叫醒几次，免得他在群里说别的事也一直叫
ANSWERED = "在群里有回应"


def _group_asks(c, r, now):
    """这件在办在群里发过、@ 了人的 Odo 消息：[(message_id, chat_id, 群名, 发出毫秒, {被 @ 的 open_id})]"""
    texts = [x["text"] or "" for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],))]
    mids = set(_asked(r)) | {m for t in texts for m in _OM.findall(t)}
    out = []
    for mid in mids:
        x = c.execute("""SELECT m.create_time, m.chat_id, m.mentions, ch.name FROM messages m JOIN chats ch ON ch.chat_id=m.chat_id
                         WHERE m.message_id=? AND m.sender_type='app' AND COALESCE(m.deleted,0)=0
                         AND COALESCE(ch.chat_mode,'group')!='p2p'""", (mid,)).fetchone()
        if not x or int(x["create_time"] or 0) < (now - ASK_WINDOW) * 1000:
            continue
        # 这条得是 Odo 发的，不是在办里顺手记下的别的机器人的消息
        if not c.execute("SELECT 1 FROM sends WHERE message_id=? AND error IS NULL LIMIT 1", (mid,)).fetchone():
            continue
        try:
            who = {(m or {}).get("id") for m in json.loads(x["mentions"] or "[]")} - {None}
        except ValueError:
            continue
        if who:
            out.append((mid, x["chat_id"], x["name"] or x["chat_id"], int(x["create_time"] or 0), who))
    return out


def _group_answers(c, ask, since_ms, now):
    """被 @ 的人之后在群里的回应（毫秒, open_id, 怎么回的）：没 @ 别人、没引用别人的话，或给那条贴了表情"""
    mid, chat, _, at, who = ask
    floor, out = max(at, since_ms), []
    q = ",".join("?" * len(who))
    for m in c.execute(f"""SELECT * FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0 AND create_time>?
                           AND sender_id IN ({q}) ORDER BY create_time""", (chat, floor, *who)).fetchall():
        if m["parent_id"] and m["parent_id"] != mid:
            continue
        try:
            others = {(x or {}).get("id") for x in json.loads(m["mentions"] or "[]")} - {None, (store.get_meta("bot") or {}).get("open_id")}
        except ValueError:
            others = set()
        if others:
            continue
        from .pending import _text
        text = _text(m["msg_type"], m["content"])
        out.append((int(m["create_time"]), m["sender_id"], f"说「{text if len(text) <= 80 else text[:79] + '…'}」（{m['message_id']}）"))
    for x in c.execute(f"""SELECT * FROM msg_reactions WHERE message_id=? AND operator_type='user' AND COALESCE(deleted,0)=0
                           AND action_time>? AND operator_id IN ({q})""", (mid, floor, *who)).fetchall():
        out.append((int(x["action_time"]), x["operator_id"], f"给那条贴了表情 {x['emoji_type']}"))
    out.sort()
    return out if out and out[-1][0] <= (now - ANSWER_SETTLE) * 1000 else []


def _wake_group_answered(now):
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open'").fetchall():
            if r["checking_until"] and r["checking_until"] >= now:
                continue  # 正在看
            if r["next_at"] <= now and not r["parked_at"]:
                continue  # 本来就到点了
            # 最近一次记进展之后的才算：之前的回应写进展的人已经看过
            since = c.execute("SELECT MAX(at) FROM todo_logs WHERE todo_id=?", (r["id"],)).fetchone()[0] or 0
            for ask in _group_asks(c, r, now):
                got = _group_answers(c, ask, since * 1000, now)
                if not got:
                    continue
                n = c.execute("SELECT COUNT(*) FROM todo_logs WHERE todo_id=? AND text LIKE ?", (r["id"], f"{ask[0]} {ANSWERED}%")).fetchone()[0]
                if n >= ANSWER_MAX:
                    continue
                name = lambda o: (store.user(o) or {"name": None})["name"] or o  # noqa: E731
                said = "；".join(f"{name(o)} {what}" for _, o, what in got)
                c.execute("UPDATE todos SET parked_at=NULL, next_at=?, updated_at=? WHERE id=?", (now, now, r["id"]))
                _log(c, r["id"], "note", f"{ask[0]} {ANSWERED}：「{ask[2]}」里 {said}。先分清是接下了还是办好了："
                     "只是接下了，去系统里查一次，没好就按这个群平时几天办好定下次，不追问；在问你就引用他那条回；不回「收到」")
                break


# 私聊里给 Odo 的提问贴表情：表情不是消息，私聊待回（pending）看不到，Codex 也不知道他点了什么
# （例：Odo 替人问能给几件，对方回了个 ❌，在办还一直写着等她回数）。
# 在办里记着的私聊提问（--asked、进展里的 om_），对方贴了表情就叫醒，告诉 Codex 贴的是什么；一个表情只叫一次。
REACT_WINDOW = 2 * 86400    # 多久以内贴的算数（刚上线时不把老表情全翻出来）
REACTED = "私聊贴了表情"
REACT_MEANING = {
    "CrossMark": "❌，多半是「不是 / 没有 / 不归我管」", "No": "NO，多半是「不行 / 没有」",
    "ThumbsDown": "👎，多半是「不行」", "MinusOne": "-1，多半是「不同意」", "ERROR": "ERROR，多半是「不对」",
    "OK": "OK，多半是「好 / 收到」", "THUMBSUP": "👍，多半是「好 / 收到」", "CheckMark": "✅，多半是「对 / 好了」",
    "Yes": "YES，多半是「可以」", "DONE": "DONE，多半是「办好了」", "Get": "Get，多半是「收到」",
    "OnIt": "处理中，多半是「在办了」", "OneSecond": "稍等，多半是「等我一下」", "LGTM": "LGTM，多半是「可以」",
    "THINKING": "🤔，多半是「没看懂 / 在想」", "WHAT": "疑问，多半是「没看懂」", "Shrug": "🤷，多半是「不知道」",
}


def tracks_p2p_reaction(c, message_id, emoji):
    """这个表情归在办管：有没闭环的在办记着这条提问（由 _wake_p2p_reacted 叫醒它），或者已经告诉过某件在办。
    pending 里没挂在办的表情另走代回，两边不重复叫"""
    if c.execute("SELECT 1 FROM todo_logs WHERE text LIKE ? LIMIT 1", (f"%{message_id} {REACTED} {emoji}%",)).fetchone():
        return True
    like = f"%{message_id}%"
    return bool(c.execute("""SELECT 1 FROM todos WHERE status='open' AND (asked LIKE ?
                             OR id IN (SELECT todo_id FROM todo_logs WHERE text LIKE ?)) LIMIT 1""", (like, like)).fetchone())


def _p2p_reactions(c, r, now):
    """这件在办在私聊里问过人的 Odo 消息上，对方新贴、还没告诉过 Codex 的表情：[(毫秒, message_id, open_id, emoji)]"""
    texts = [x["text"] or "" for x in c.execute("SELECT text FROM todo_logs WHERE todo_id=?", (r["id"],))]
    mids = set(_asked(r)) | {m for t in texts for m in _OM.findall(t)}
    out = []
    for mid in mids:
        if not c.execute("""SELECT 1 FROM messages m JOIN chats ch ON ch.chat_id=m.chat_id WHERE m.message_id=? AND m.sender_type='app'
                            AND COALESCE(m.deleted,0)=0 AND (ch.chat_mode='p2p' OR ch.peer_open_id IS NOT NULL)""", (mid,)).fetchone():
            continue
        if not c.execute("SELECT 1 FROM sends WHERE message_id=? AND error IS NULL LIMIT 1", (mid,)).fetchone():
            continue
        for x in c.execute("""SELECT * FROM msg_reactions WHERE message_id=? AND operator_type='user' AND COALESCE(deleted,0)=0
                              AND action_time>?""", (mid, (now - REACT_WINDOW) * 1000)):
            if any(f"{mid} {REACTED} {x['emoji_type']}" in t for t in texts):
                continue
            out.append((int(x["action_time"]), mid, x["operator_id"], x["emoji_type"]))
    out.sort()
    return out if out and out[-1][0] <= (now - ANSWER_SETTLE) * 1000 else []


def _wake_p2p_reacted(now):
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open'").fetchall():
            if r["checking_until"] and r["checking_until"] >= now:
                continue  # 正在看，看完下一轮再叫
            got = _p2p_reactions(c, r, now)
            if not got:
                continue
            name = lambda o: (store.user(o) or {"name": None})["name"] or o  # noqa: E731
            said = "；".join(f"{name(o)} 给 {mid} {REACTED} {e}（{REACT_MEANING.get(e, '看这件事判断他的意思')}）" for _, mid, o, e in got)
            c.execute("UPDATE todos SET parked_at=NULL, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (now, now, r["id"]))
            _log(c, r["id"], "note", f"{said}。表情就是他的回答：否定的别再等他回数，换路子或问清楚该找谁；"
                 "肯定的当他接下了，去系统里查一次再定下次；看不懂的引用那条问一句。不为一个表情回「收到」")


# 等谁在哪个群说话：流程里的人推进下一步时常常不 @Odo（把定好的数发成 Excel、只 @ 下一个人），
# 建在办时写明等谁、在哪个群，他一说就叫起来。已经按群消息叫 Codex 的（@Odo、引用 Odo、登记表里的规则）这里不再叫一遍。
WATCH_GAP = 10 * 60   # 同一件两次叫起来至少隔这么久，他连着说几句合成一次
WATCH_DAY = 8         # 一件一天最多叫几次


# 系统里的单子状态变了也叫起来：答应了「好了告诉你」，单子自己办好、群里没人说话就没人叫。
# 由本机代回进程定时查（odo/syswatch.py），这里只登记。能盯三类：
#   <系统>|<单号>：systems.json 里登记了 watch_cmd 的系统；
#   mail|邮件往来 thread_id[|ou_本人]：本人飞书邮箱里这段往来有新来信；
#   sheet|app|table|record|字段,字段[|ou_本人]：多维表这一行的这几格变了（后两类走只读探针 odo/watchprobe.py）。
TICKET = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
MAIL_THREAD = re.compile(r"[A-Za-z0-9_=+/.-]{6,200}")
SHEET_RECORD = re.compile(r"rec[0-9A-Za-z]{6,}")
SHEET_FIELDS = 5
WATCH_HINT = {"mail": "后面写邮件往来的 thread_id（usermail search / thread 结果里的）；不是提的人自己的邮箱再加「|ou_本人」",
              "sheet": "写成「sheet|app|table|record|字段,字段」（bitable-read 结果里的 app、table、record_id，字段最多 5 个）；"
                       "不是提的人授权的表再加「|ou_本人」"}


def _watchable(kind):
    from . import syswatch
    return kind in syswatch.FETCH


def parse_watch(specs, now):
    """["oc_群|ou_a,ou_b|正则", "<系统>|<单号>"] → JSON；none / 空返回 None"""
    out = []
    for s in specs or []:
        if s.strip() in ("", "none", "无"):
            continue
        p = s.strip().split("|", 2)
        if not p[0].startswith("oc_") and _watchable(p[0].strip()):
            kind = p[0].strip()
            q = [x.strip() for x in s.strip().split("|")][1:]
            bad = TodoError(f"--watch {s} 看不懂：{kind} {WATCH_HINT.get(kind, '后面写单号')}")
            if kind == "sheet":   # sheet|app|table|record|字段,字段[|ou_本人]
                if len(q) not in (4, 5):
                    raise bad
                fields = [x.strip() for x in q[3].split(",") if x.strip()]
                if not (re.fullmatch(r"[0-9A-Za-z]{10,}", q[0]) and re.fullmatch(r"tbl[0-9A-Za-z]{6,}", q[1])
                        and SHEET_RECORD.fullmatch(q[2]) and 0 < len(fields) <= SHEET_FIELDS):
                    raise bad
                rule, user = {"type": kind, "ticket": q[2], "app": q[0], "table": q[1], "fields": fields}, (q[4] if len(q) > 4 else "")
            else:
                ticket = q[0] if q else ""
                if not (MAIL_THREAD if kind == "mail" else TICKET).fullmatch(ticket) or len(q) > (2 if kind == "mail" else 1):
                    raise bad
                rule, user = {"type": kind, "ticket": ticket}, (q[1] if len(q) > 1 else "")
            if user:
                if not user.startswith("ou_"):
                    raise TodoError(f"--watch {s} 看不懂：最后一段写本人的 open_id（ou_ 开头），是提的人自己的就不用写")
                rule["user"] = user
            out.append(rule)
            continue
        who = [x.strip() for x in (p[1] if len(p) > 1 else "").split(",") if x.strip()]
        if not p[0].startswith("oc_") or not who or not all(x.startswith("ou_") for x in who):
            raise TodoError(f"--watch {s} 看不懂，写成「oc_群|ou_谁,ou_谁|正则」，或等系统里的东西变「<系统>|<单号>」（系统要在 systems.json 登记 watch_cmd）「mail|邮件往来 thread_id」「sheet|app|table|record|字段」")
        try:
            re.compile(p[2] if len(p) > 2 else "")
        except re.error as e:
            raise TodoError(f"--watch 的正则不对：{e}")
        out.append({"chat": p[0].strip(), "from": who, "text": p[2] if len(p) > 2 else ""})
    return json.dumps({"rules": out, "seen": now * 1000, "woke": []}, ensure_ascii=False) if out else None


def _check_sheet_watch(watch_json, open_id):
    """盯的格子是字段捷径带出来的列：接口读不到，会显示盯着呢、其实永远不会叫。挂的时候就退回，说清改盯哪列"""
    from . import watchprobe
    for x in json.loads(watch_json or "{}").get("rules") or []:
        if x.get("type") == "sheet":
            why = watchprobe.sheet_watch_problem(x.get("user") or open_id, x["app"], x["table"], x["fields"])
            if why:
                raise TodoError(f"--watch 盯不了 {x['ticket']} 这几格。{why}")
    return watch_json


def _watch(r):
    try:
        return json.loads(r["watch"] or "null")
    except ValueError:
        return None


# ---- 写着单号就自动挂监控----
# 手册里写了要挂监控，但生不生效全看代回记不记得。在办的标题、在等的事里写着认得出的单号，建的时候、改在等的事的时候就由这里挂上。
# 哪种单号归哪个系统：在 systems.json 那个系统里登记 watch_pattern（正则，匹配到的整段就是单号），它同时要有 watch_cmd。
# 邮件往来、表格的行从文字里认不出来，仍照手册由代回自己 --watch。不想盯就 --watch none。
AUTO_WATCH_MAX = 3     # 和 syswatch.MAX_TICKETS 一样：一件最多盯 3 张单
AUTO_NOTE = "写着单号，自动挂了监控："


def auto_watch():
    """[(系统, 认单号的正则)]：systems.json 里同时登记了 watch_cmd 和 watch_pattern 的系统"""
    from . import systems
    out = []
    for k, sysd in (systems.all_systems() or {}).items():
        if not (isinstance(sysd, dict) and sysd.get("watch_cmd") and sysd.get("watch_pattern")):
            continue
        try:
            out.append((k, re.compile(sysd["watch_pattern"])))
        except re.error:
            continue
    return out


def _watch_off(specs):
    """--watch none：特意不盯"""
    return bool(specs) and all((x or "").strip() in ("", "none", "无") for x in specs)


def auto_rules(text, for_open_id, skip=""):
    """text 里写着的单号 → 该挂的监控规则。skip 里已经出现过的单号不算"""
    out = []
    for kind, pat in auto_watch():
        for m in dict.fromkeys(x.group(0) for x in pat.finditer(text or "")):
            if m in (skip or ""):
                continue
            out.append({"type": kind, "ticket": m})
    return out


def with_auto(watch_json, rules, now):
    """把自动认出来的规则并进现有的 watch（已经有的、超过上限的不加）→ (新的 watch JSON, ["<系统>|<单号>", …] 这次加上的)"""
    if not rules:
        return watch_json, []
    w = json.loads(watch_json or "null") or {"rules": [], "seen": now * 1000, "woke": []}
    have = {(x.get("type"), x.get("ticket")) for x in w.get("rules") or []}
    n, added = sum(1 for x in w.get("rules") or [] if x.get("type")), []
    for x in rules:
        if (x["type"], x["ticket"]) in have or n >= AUTO_WATCH_MAX:
            continue
        w.setdefault("rules", []).append(x)
        have.add((x["type"], x["ticket"]))
        n += 1
        added.append(f"{x['type']}|{x['ticket']}")
    return (json.dumps(w, ensure_ascii=False) if added else watch_json), added


# ---- 流水线管的在办----
# 有些单子提交之后，审批、出库、取号都是系统自己在走，每隔几小时起一轮会话只是看一眼。
# 这类在办建的时候写明归哪条流水线管（--pipeline 系统.工具，工具在那个系统自己的仓库里，systems.json 登记）：
# 盯的单子每次查到，代回进程先把结果交给这个工具（odo/syswatch.py），它能自己办的自己办（回填、告诉提的人），
# 办不了才写明原因把 Codex 叫起来。ctx 是工具自己记的东西（哪张表哪一行、提醒过没有），Odo 不看内容。
PIPELINE_NAME = re.compile(r"[a-z][a-z0-9]*\.[a-z][a-z0-9-]*")
PIPELINE_CTX_MAX = 6000


def _ctx_of(raw):
    if raw is None or raw == "":
        return {}
    try:
        ctx = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise TodoError("--pipeline-ctx 要是一段 JSON 对象")
    if not isinstance(ctx, dict) or len(json.dumps(ctx, ensure_ascii=False)) > PIPELINE_CTX_MAX:
        raise TodoError(f"--pipeline-ctx 要是 JSON 对象，不超过 {PIPELINE_CTX_MAX} 字")
    return ctx


def with_pipeline(watch_json, pipeline, ctx=None):
    """把流水线登记进 watch：必须同时挂着等系统里单子变的 --watch，不然没人把结果交给它"""
    if not pipeline:
        return watch_json
    from . import systems
    if not PIPELINE_NAME.fullmatch(pipeline) or not systems.tool(*pipeline.split(".", 1)):
        raise TodoError(f"--pipeline {pipeline} 没登记：写成「系统.工具」，工具要在 systems.json 那个系统的 tools 里")
    w = json.loads(watch_json or "null") or {}
    if not any(x.get("type") for x in w.get("rules") or []):
        raise TodoError("--pipeline 要同时带一条等系统里单子变的 --watch（<系统>|<单号>）")
    w["pipeline"] = {"tool": pipeline, "ctx": _ctx_of(ctx)}
    return json.dumps(w, ensure_ascii=False)


def _keep_pipeline(watch_json, old):
    """换了等的单子，流水线的登记照旧带着；watch 整个不要了就一起去掉"""
    pipe = (old or {}).get("pipeline")
    if not pipe or not watch_json:
        return watch_json
    w = json.loads(watch_json)
    w["pipeline"] = pipe
    return json.dumps(w, ensure_ascii=False)


def pipeline_of(r):
    w = _watch(r) or {}
    return w.get("pipeline") if isinstance(w.get("pipeline"), dict) else None


def pipeline_ctx(tid, patch):
    """流水线工具记自己的状态：并进 ctx，值是 null 的键删掉。不算进展、不动下次时间"""
    patch = _ctx_of(patch)
    with store.tx() as c:
        r = c.execute("SELECT * FROM todos WHERE id=? AND status='open'", (tid,)).fetchone()
        w = _watch(r) if r else None
        if not w or not isinstance(w.get("pipeline"), dict):
            raise TodoError(f"#{tid} 不是流水线管的在办")
        ctx = dict(w["pipeline"].get("ctx") or {})
        for k, v in patch.items():
            if v is None:
                ctx.pop(k, None)
            else:
                ctx[k] = v
        w["pipeline"]["ctx"] = _ctx_of(ctx)
        c.execute("UPDATE todos SET watch=? WHERE id=?", (json.dumps(w, ensure_ascii=False), tid))
    return ctx


def _replies_elsewhere(c, m, waited, keep=()):
    """他这条是引用回别人的另一件事（引用的不是 Odo、不是等的人、也不是提的人）：不算回这件。
    不然等的人在群里引用回别人问的另一件事「可以」，也会把这件叫起来跑一整轮"""
    if not m["parent_id"]:
        return False
    p = c.execute("SELECT sender_type, sender_id FROM messages WHERE message_id=?", (m["parent_id"],)).fetchone()
    if not p or p["sender_type"] != "user":
        return False
    return p["sender_id"] not in set(waited) | {k for k in keep if k}


def _watched(c, w, keep=()):
    """等的人在等的群里新说的：[(毫秒, open_id, 群, message_id, 正文)]；keep：引用这些人的话也算（提的人）"""
    from . import grouppending, groups, people
    bot, boss, out = grouppending._bot_id(), people.owner_open_id(), []
    for rule in w["rules"]:
        if rule.get("type"):   # 等系统里的单子变的，本机代回进程查（syswatch）
            continue
        odo_ids = grouppending._odo_message_ids(c, rule["chat"])
        for m in c.execute(f"""SELECT * FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0 AND create_time>?
                               AND sender_id IN ({','.join('?' * len(rule['from']))}) ORDER BY create_time""",
                           (rule["chat"], w.get("seen") or 0, *rule["from"])).fetchall():
            text = grouppending.text_of(m) or ""
            if rule.get("text") and not re.search(rule["text"], groups.plain(grouppending.said_of(m) or "")):
                continue
            if grouppending.trigger_kind(m, rule["chat"], bot, boss, odo_ids):
                continue
            if _replies_elsewhere(c, m, rule["from"], (*keep, boss)):
                continue
            out.append((int(m["create_time"]), m["sender_id"], rule["chat"], m["message_id"], text))
    return sorted(set(out))


def _wake_watched(now):
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open' AND watch IS NOT NULL").fetchall():
            w = _watch(r)
            if not w or (r["checking_until"] and r["checking_until"] >= now) or (r["next_at"] <= now and not r["parked_at"]):
                continue
            woke = [t for t in w.get("woke") or [] if t > now - 86400]
            if len(woke) >= WATCH_DAY or (woke and now - woke[-1] < WATCH_GAP):
                continue
            got = _watched(c, w, keep=(r["for_open_id"],))
            if not got or got[-1][0] > (now - ANSWER_SETTLE) * 1000:
                continue
            w.update(seen=got[-1][0], woke=woke + [now])
            said = "；".join(f"「{(store.chat(chat) or {}).get('name') or chat}」{(store.user(o) or {'name': None})['name'] or o} 说"
                            f"「{t if len(t) <= 80 else t[:79] + '…'}」（{mid}）" for _, o, chat, mid, t in got[-5:])
            c.execute("UPDATE todos SET parked_at=NULL, next_at=?, updated_at=?, watch=? WHERE id=?",
                      (now, now, json.dumps(w, ensure_ascii=False), r["id"]))
            _log(c, r["id"], "note", f"等的人在群里说话了：{said}。先翻这个群最近的消息，到了这件事的下一步就接着办；"
                 "没到下一步、在跟别人讨论的，什么都不发，改下次时间")


# 点按钮不算发消息，没有进程会因此叫 Codex（点了选项卡，当轮已收尾、在办排在第二天，就没人接）。
# 在办里记着这张卡（--asked，或进展里写了卡的 om_），点了就把在办提到现在。点击当时不直接动在办：
# 发卡那一轮可能还在用 choice --wait 等，它读到了就自己接着办（choices.mark_seen），停一分钟还没人读才叫。
CLICK_WINDOW = 7 * 86400
CLICK_SETTLE = 60
CLICK_SINCE = "todo_click_since"   # 这功能上线前点的不补叫


def _clicked_cards(c, r, now, since):
    """这件在办记着的、有人点了、Codex 还没读到结果的卡片"""
    from . import choices
    asked, logs_ = set(_asked(r)), c.execute("SELECT at, kind, text FROM todo_logs WHERE todo_id=?", (r["id"],)).fetchall()
    done = {m for x in logs_ if x["kind"] == "clicked" for m in _OM.findall(x["text"] or "")}
    first = {}  # 卡片第一次写进进展的时间
    for x in logs_:
        for m in _OM.findall(x["text"] or ""):
            first[m] = min(first.get(m, x["at"]), x["at"])
    out = []
    for mid in (asked | set(first)) - done:
        k = c.execute("""SELECT * FROM choice_cards WHERE message_id=? AND status='chosen' AND chosen_at>=? AND chosen_at<=?""",
                      (mid, max(since, now - CLICK_WINDOW), now - CLICK_SETTLE)).fetchone()
        # 进展里顺手提到的卡，点完才写的，写的人已经知道结果；--asked 的不管先后，写的时候未必知道刚被点了
        if k and (mid in asked or k["chosen_at"] >= first[mid]) and not choices.seen(mid):
            out.append(k)
    return sorted(out, key=lambda k: k["chosen_at"])


def _wake_clicked(now, waiting=()):
    """点了按钮的在办提到现在，返回它们的 id。正在看的先不动；waiting：领了、还没轮到办的，照样算"""
    since, woke = store.get_meta(CLICK_SINCE), []
    if not since:
        store.set_meta(CLICK_SINCE, now)
        return woke
    with store.tx() as c:
        for r in c.execute("SELECT * FROM todos WHERE status='open'").fetchall():
            if r["checking_until"] and r["checking_until"] >= now and r["id"] not in waiting:
                continue  # 正在看
            got = _clicked_cards(c, r, now, since)
            if not got:
                continue
            c.execute("UPDATE todos SET parked_at=NULL, next_at=MIN(next_at, ?), updated_at=? WHERE id=?", (now, now, r["id"]))
            said = "；".join(f"{(store.user(k['operator']) or {'name': None})['name'] or k['operator']} {bj(k['chosen_at'])} 在「{k['question']}」"
                            f"选了「{k['chosen_label']}」（{k['message_id']}）" for k in got)
            _log(c, r["id"], "clicked", f"按钮卡点了：{said}。照他选的接着办；这一步已经办过的不重复办，改下次时间")
            woke.append(r["id"])
    return woke


# 没记进在办的按钮卡：Codex 发了卡、当轮没等到、也没 --asked 记进哪件在办，
# 点了照样没人接。只认 Codex 用 send-choice 发的（choices.from_codex），停一分钟还没人读，就替它补建一件马上到点的在办。
def _referenced(c, mid):
    like = f"%{mid}%"
    return bool(c.execute("SELECT 1 FROM todos WHERE source_message_id=? OR asked LIKE ? LIMIT 1", (mid, like)).fetchone()
                or c.execute("SELECT 1 FROM todo_logs WHERE text LIKE ? LIMIT 1", (like,)).fetchone())


def _adopt_clicked(now):
    from . import choices, systems
    since, woke = store.get_meta(CLICK_SINCE), []
    if not since:
        return woke  # _wake_clicked 刚记下上线时间，这之前点的不补
    c = store.db()
    cards = [k for k in c.execute("""SELECT * FROM choice_cards WHERE status='chosen' AND chosen_at>=? AND chosen_at<=?
                                     ORDER BY chosen_at""", (max(since, now - CLICK_WINDOW), now - CLICK_SETTLE)).fetchall()
             if choices.from_codex(k["message_id"]) and not choices.seen(k["message_id"]) and not _referenced(c, k["message_id"])]
    for k in cards:
        name = (store.user(k["operator"]) or {"name": None})["name"] or k["operator"] or "他"
        q, label, mid = (k["question"] or "").strip(), k["chosen_label"], k["message_id"]
        try:
            tid = add(f"按钮卡点了：{q[:40]}", name, "Codex 照他选的接着办", now, f"照{name}选的「{label}」办完，结果告诉他",
                      for_open_id=k["operator"], chat_id=k["chat_id"], message_id=mid, system=systems.by_flow(k["flow"] or ""),
                      goal=f"照{name}选的「{label}」把「{q}」这件事办完", deliver_to=name, now=now,
                      note=f"补建：{name} {bj(k['chosen_at'])} 在「{q}」选了「{label}」（{mid}）。这张卡没记进在办，发卡那轮也没读到结果。")
        except TodoError:
            continue
        with store.tx() as tx:
            _log(tx, tid, "clicked", f"按钮卡点了：{name} 选了「{label}」（{mid}）。先翻这个会话前后文看这张卡是为哪件事问的，"
                 "照他选的接着办；已经办过的不重复办。办完 todo done，还要等别人就 note 改下次时间")
        woke.append(tid)
    return woke


def _escalate(r, n, now, notify=None):
    """货 / 钱的事：问了 n 个工作日没回，报给主人一次；他回过动静之后又没回，才会再报"""
    if r["escalated_at"] and r["escalated_at"] > _last_response(store.db(), r["chat_id"]):
        return
    text = (f"**{r['for_name']}** 的事问了 {n} 个工作日没回，货或钱还悬着，没收也没搁，等你定：\n"
            f"#{r['id']} {r['title']}\n在等：{r['waiting_on']}")
    try:
        (notify or _notify_owner)(text)
    except Exception:
        return  # 没发成就不记，下次到点再报
    with store.tx() as c:
        c.execute("UPDATE todos SET escalated_at=? WHERE id=?", (now, r["id"]))
        _log(c, r["id"], "note", f"问了 {n} 个工作日没回，已报给主人定；他没说之前别再问 {r['for_name']}")


def _notify_owner(text):
    import os
    from .send import send_note
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        raise TodoError("没配 FEISHU_OWNER_CHAT_ID")
    send_note(chat, text, flow="odo.todo_stuck", mood="")


def reopen(tid, text, next_at, due_at=None):
    """收错了的放回在办：编号、历史都接着用。没给明确日期就拿下次看的时间当日期，不然建得早的一放回来又被自动清掉"""
    _need(**{"--text 为什么放回来": text})
    r = get(tid)
    if r["status"] == "open":
        raise TodoError(f"#{tid} 本来就开着")
    alone = r["parent_id"] and get(r["parent_id"])["status"] != "open"  # 主线收了、这条被连带收掉的：单独办，主线不动
    with store.tx() as c:
        c.execute("""UPDATE todos SET status='open', result=NULL, closed_at=NULL, checking_until=NULL, parked_at=NULL, asked=NULL,
                     escalated_at=NULL, next_at=?, due_at=?, updated_at=? WHERE id=?""",
                  (next_at, due_at if due_at and due_at != NO_DUE else max(next_at, r["due_at"] or 0), store.now(), r["id"]))
        if alone:
            c.execute("UPDATE todos SET parent_id=NULL WHERE id=?", (r["id"],))
        _log(c, r["id"], "reopen", f"{text.strip()}（{'主线 #%s 已收，这条单独办；' % r['parent_id'] if alone else ''}下次 {bj(next_at)}）")


# ---- Claude 转交给 Codex 发----
# Claude 会话（开发、排障）查清了要告诉同事的事，不自己以 Odo 发（send.py 会拦），建一件马上到点的在办，
# 代回进程一分钟内交给 Codex：它读到要点后按自己的口径、接着跟这个人的对话发出去，发完 todo done。
HANDOFF_PREFIX = "转交："
MERGED_PREFIX = "又一条转交（并进这件，一起说）："   # devreq._handed_over 按它拆开并进来的每一条


def _name_keys(name):
    """「周木子（Muzi）」→ {周木子, muzi}；「唐宁（Ning/阿宁）」→ {唐宁, ning, 阿宁}"""
    s = (name or "").replace("(", "（").replace(")", "）").strip()
    main, _, rest = s.partition("（")
    keys = {main.strip()} | {k.strip() for k in rest.rstrip("）").split("/")}
    return {k.lower() for k in keys if k}


def _p2p_chat(open_id):
    r = store.db().execute("SELECT chat_id FROM chats WHERE chat_mode='p2p' AND peer_open_id=? LIMIT 1", (open_id,)).fetchone()
    return r["chat_id"] if r else None


def find_people(query, limit=10, asker=None):
    """按名字找同事（Odo 的名单 + 全公司通讯录），给代回「替人传话、找人」用（主人 12-09）。

    只查 Odo 的名单会漏人，也会认错同名的人（名单里只有一个叫这个名字的，就去问了他，其实说的是另一个部门的同名同事）。
    所以也查全公司通讯录（directory.py），同名的都列出来、带部门和上级。
    asker：指路的人（open_id），跟他同一个上级或同部门的标 same_team、排前面。
    先全名 / 英文名 / 花名对上；对不上再按包含找（「木子」→ 周木子）。
    返回 [{open_id, name, call, chat_id, dept, title, leader, same_team}]；call 是消息里怎么叫他（callname.py，主人 12-28）。"""
    from . import callname
    q = (query or "").strip().lower()
    if not q:
        return []
    want = _name_keys(query) or {q}
    try:
        from . import directory
        dir_users = directory.users()
    except Exception:
        dir_users = {}
    rows = {r["open_id"]: dict(r) for r in store.db().execute("SELECT open_id, name, en_name FROM users WHERE name IS NOT NULL AND name<>''")}
    for oid, u in dir_users.items():
        rows.setdefault(oid, {"open_id": oid, "name": u["name"], "en_name": u.get("en_name")})

    def keys(r):
        return _name_keys(r["name"]) | ({r["en_name"].lower()} if r.get("en_name") else set())
    hits = [r for r in rows.values() if want & keys(r)]
    if not hits and len(q) >= 2:
        hits = [r for r in rows.values() if any(q in k for k in keys(r))]
    me = dir_users.get(asker) or {}
    out = []
    for r in hits:
        d = dir_users.get(r["open_id"])
        if d:
            dept, title, leader = d.get("dept"), d.get("title"), d.get("leader_name")
        else:
            pf = {}
            try:
                from . import people
                pf = (people.profile(r["open_id"]) or {}).get("directory") or {}
            except Exception:
                pass
            deps = pf.get("departments") or []
            dept = "、".join(x if isinstance(x, str) else (x.get("name") or "") for x in deps) or None
            title, leader = pf.get("job_title") or None, None
        h = {"open_id": r["open_id"], "name": r["name"], "call": callname.call_name(r["name"], (d or {}).get("en_name") or r.get("en_name")),
             "chat_id": _p2p_chat(r["open_id"]),
             "dept": dept, "title": title, "leader": leader}
        if not d:   # 不在通讯录名单里：可能离职了，问一次飞书
            from . import employment
            if employment.resigned(r["open_id"]) is True:
                h["resigned"] = True
                h["note"] = "已离职（飞书通讯录），别找他"
        from . import nocontact
        if nocontact.who_note(r["open_id"]):   # 不主动找的人（主人 12-22），带上改找谁
            h["no_contact"] = True
            h["note"] = nocontact.who_note(r["open_id"])
        if me and d:
            h["same_team"] = bool((me.get("leader") and me["leader"] == d.get("leader")) or (me.get("dept") and me["dept"] == d.get("dept"))
                                  or me.get("leader") == r["open_id"] or d.get("leader") == asker)
        out.append(h)
    out.sort(key=lambda h: (bool(h.get("resigned")), not h.get("same_team"), h["chat_id"] is None, h["name"]))
    return out[:limit]


def resolve_person(to_name, to=None):
    """转交的收件人对上 Odo 里的人（主人 11-26）。

    open_id 是按飞书应用分的：同一个人在 OMS、CRM 应用里的 open_id 和在 Odo 里的不一样
    （11-26 OMS 会话转交给 Max 用了 OMS 应用里的 …e674，Odo 认的是 …5a90，Codex 对不上只好停下来问）。
    所以给的 ou_/oc_ 不是 Odo 认得的，就按人名找 Odo 里的人，换成他在 Odo 的 open_id 和单聊。
    返回 (open_id, chat_id, 说明)；说明非空时记进在办，让 Codex 知道换过或没对上。"""
    to = (to or "").strip()
    if to.startswith("oc_") and store.db().execute("SELECT 1 FROM chats WHERE chat_id=?", (to,)).fetchone():
        return None, to, ""
    if to.startswith("ou_") and store.user(to):
        return to, _p2p_chat(to), ""
    keys = _name_keys(to_name)
    hits = [dict(r) for r in store.db().execute("SELECT open_id, name, en_name FROM users")
            if keys & (_name_keys(r["name"]) | ({r["en_name"].lower()} if r["en_name"] else set()))]
    if len(hits) > 1:  # 同名多个：优先 Odo 跟他有单聊的
        with_chat = [h for h in hits if _p2p_chat(h["open_id"])]
        hits = with_chat if len(with_chat) == 1 else hits
    given = f"给的 {to}" if to else "没给 ID"
    if len(hits) == 1:
        h = hits[0]
        chat = _p2p_chat(h["open_id"])
        why = "（多半是别的飞书应用里的 ID，同一个人在不同应用 ID 不一样）" if to else ""
        return h["open_id"], chat, (f"收件人按人名对上 Odo 里的 {h['name']}（{h['open_id']}"
                                    + (f"，单聊 {chat}" if chat else "，Odo 还没跟他单聊过") + f"）；{given}不是 Odo 认得的{why}，按 Odo 里的发")
    if hits:
        return (to if to.startswith("ou_") else None), (to if to.startswith("oc_") else None), (
            f"Odo 里叫这个名字的有 {len(hits)} 个：" + "、".join(f"{h['name']}（{h['open_id']}）" for h in hits) + f"；{given}，发之前先确认是哪个")
    return (to if to.startswith("ou_") else None), (to if to.startswith("oc_") else None), (
        f"Odo 里没找到「{to_name.strip()}」；{given}，发之前先确认收件人")


# 转交默认马上发，刚跟他说过才攒（主人 11-26：Max 半小时收到六条、前后还打架，「感觉他很不聪明」，于是每件都先攒 10 分钟；
# 12-01 复盘：现在只转交办完的结论，35 件里只并过 4 件，却件件白等十几分钟，主人得一次次说「不等了」）。
# 攒的只有两种：SETTLE_MAX 分钟内刚给他发过转交、他还没回；或者 Codex 正在给他发一件。攒 SETTLE 分钟，最多到上一条之后 SETTLE_MAX 分钟。
# 还没发出去的又来一件，并进去一起说，已经排好的时间不往后推。
def _settle_min(key, default):
    import os
    try:
        return max(0, int(os.environ.get(key) or default))
    except ValueError:
        return default


def _same_receiver(r, open_id, chat, keys):
    return bool((open_id and r["for_open_id"] == open_id) or (chat and r["chat_id"] == chat) or (keys & _name_keys(r["for_name"])))


def _open_handoff(c, open_id, chat, to_name, now, title, settle):
    """同一个人还没发出去的转交（没人正在处理）。特意排到后面的（等发版、等明早）不并：新的这件不用陪它等"""
    keys = _name_keys(to_name)
    for r in c.execute("""SELECT * FROM todos WHERE status='open' AND parked_at IS NULL AND title LIKE ? AND (checking_until IS NULL OR checking_until<?)
                          ORDER BY created_at""", (HANDOFF_PREFIX + "%", now)).fetchall():
        if _same_receiver(r, open_id, chat, keys) and (r["next_at"] <= now + settle or r["title"] == HANDOFF_PREFIX + title.strip()):
            return r
    return None


def _handoff_due(c, open_id, chat, to_name, now, settle, cap):
    """新转交几点到点：马上；Codex 正在给他发一件、或 cap 内刚发过他还没回，才攒一会儿"""
    keys, due_at = _name_keys(to_name), now
    for r in c.execute("""SELECT * FROM todos WHERE title LIKE ? AND ((status='open' AND checking_until>=?) OR (status='done' AND closed_at>?))""",
                       (HANDOFF_PREFIX + "%", now, now - cap)).fetchall():
        if not _same_receiver(r, open_id, chat, keys):
            continue
        if r["status"] == "open":
            due_at = max(due_at, now + settle)
        elif _last_response(c, chat or r["chat_id"]) < r["closed_at"]:
            due_at = max(due_at, min(now + settle, r["closed_at"] + cap))
    return due_at


def _is_group_chat(c, chat):
    row = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (chat,)).fetchone()
    return bool(row and row["chat_mode"] == "group")


def handoff(to_name, title, text, to=None, message_id=None, system=None, now=None, urgent=False):
    """返回 (在办 id, 是否并进了已有的那件, 到点时间)。urgent：主人说了不等，不管刚说没说过都马上发"""
    _need(**{"--to-name 发给谁": to_name, "--title 要告诉他什么": title, "--text 事实或草稿": text})
    now = now or store.now()
    settle, cap = _settle_min("ODO_HANDOFF_SETTLE_MIN", 10) * 60, _settle_min("ODO_HANDOFF_SETTLE_MAX_MIN", 30) * 60
    by = owner.current() or "某个会话"
    note = f"{by} 转交，要告诉 {to_name.strip()}：\n{text.strip()}"
    open_id, chat, how = resolve_person(to_name, to)
    if how:
        note += f"\n\n【收件人】{how}"
    with store.tx() as c:
        # 群里「马上发」也先合并：10 分钟内刚转交过、群里还没人接话，就跟上一条合成一条
        # （开发会话每条都 --now 的话，群里没人说话也会被连着刷屏）
        if urgent and chat and _is_group_chat(c, chat):
            urgent, cap = False, settle
        r = _open_handoff(c, open_id, chat, to_name, now, title, settle)
        if r:
            due_at = min(r["next_at"], now) if urgent else r["next_at"]
            c.execute("UPDATE todos SET next_at=?, updated_at=? WHERE id=?", (due_at, now, r["id"]))
            _log(c, r["id"], "note", f"{MERGED_PREFIX}{title.strip()}\n{note}"
                 + (f"\n起因那条：{message_id}" if message_id else ""))
            return r["id"], True, due_at
        due_at = now if urgent else _handoff_due(c, open_id, chat, to_name, now, settle, cap)
    tid = add(HANDOFF_PREFIX + title.strip(), to_name, "Codex 来发", due_at, f"已经告诉 {to_name.strip()}（Codex 发出）",
              for_open_id=open_id, chat_id=chat, message_id=message_id, system=system, note=note, now=now,
              goal=f"{to_name.strip()} 知道：{title.strip()}", deliver_to=to_name)
    return tid, False, due_at


def handoff_main(a):
    from . import nocontact
    open_id, chat, _ = resolve_person(a.to_name, a.to)
    blocked = nocontact.handoff_block(open_id, chat)
    if blocked:
        raise TodoError(blocked)
    tid, merged, due_at = handoff(a.to_name, a.title, a.text, to=a.to, message_id=a.message, system=a.system,
                                  urgent=bool(getattr(a, "now", False)))
    head = f"已并进还没发的转交 #{tid}" if merged else f"已转交 Codex：在办 #{tid}"
    when = ("马上发" if due_at <= store.now() else
            f"{bj(due_at)} 发（刚跟他说过、他还没回，攒一下；主人说不等就 todo note {tid} --text \"马上发\" --next +0m）")
    if getattr(a, "now", False) and due_at > store.now():
        when = (f"{bj(due_at)} 发：这是群，10 分钟内刚转交过、群里还没人接话，--now 也先攒着跟上一条合成一条（免得刷屏）；"
                f"真等不了就 todo note {tid} --text \"马上发\" --next +0m")
    return (f"{head}，{when}（在办列表（odo todo list）看进展）。"
            "别再自己发这件事；只转交办完、正式环境验证过的结论，中间进度不转")


def release(tid):
    store.db().execute("UPDATE todos SET checking_until=NULL WHERE id=?", (tid,))


SHOW_LOGS_DEFAULT = 15   # todo show 默认只给首条 + 最近几条进展（12-18 额度优化：#6 已有 272 条 / 79KB）；--all 或 log_limit=0 看全部


def _trim_logs(d, limit):
    if not limit or limit <= 0:
        return d
    all_logs = d.get("logs") or []
    total = len(all_logs)
    if total <= limit + 1:
        return d
    tail = all_logs[-limit:]
    omitted = total - 1 - len(tail)
    out = dict(d)
    out["logs"] = [all_logs[0], *tail]
    out["logs_total"] = total
    out["logs_omitted"] = omitted
    out["logs_hint"] = f"共 {total} 条进展，这里保留首条和最近 {len(tail)} 条（省略中间 {omitted} 条）；要看全部跑 `python3 -m odo todo show {d['id']} --all`"
    return out


def show(ids, log_limit=SHOW_LOGS_DEFAULT):
    """一件原样返回（一个对象）；几件一起看给 {"todos": […]}，没有的那件写明原因、不影响别的。
    默认进展只保留首条 + 最近 SHOW_LOGS_DEFAULT 条（log_limit=0 返回全部）；不改动内部 _row。"""
    ids = list(dict.fromkeys(ids))
    if len(ids) == 1:
        return _trim_logs(_row(get(ids[0]), with_logs=True), log_limit)
    out = []
    for i in ids:
        try:
            out.append(_trim_logs(_row(get(i), with_logs=True), log_limit))
        except TodoError as e:
            out.append({"id": i, "error": str(e)})
    if all("error" in x for x in out):
        raise TodoError("；".join(x["error"] for x in out))
    return {"todos": out}


def _sync_arg(raw):
    """--ship-sync：盯单交来的子单和已发出的包（JSON）"""
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        raise TodoError("--ship-sync 要是 JSON")
    if not isinstance(d, dict):
        raise TodoError("--ship-sync 要是 JSON 对象")
    return d


def _due_arg(a):
    s = (getattr(a, "due", None) or "").strip()
    if not s:
        return None
    if s.lower() in ("none", "no", "无"):
        return NO_DUE
    return parse_when(s)


def main(a):
    act = a.todo_cmd
    when = (lambda s: parse_when(s) if s else None)
    if act == "add":
        tid = add(a.title, a.for_name, a.waiting, parse_when(a.next), a.done_when, due_at=_due_arg(a), for_open_id=a.for_open_id, chat_id=a.chat,
                  message_id=a.message, system=a.system, note=a.note, goal=a.goal, deliver_to=a.deliver_to, parent=a.parent,
                  watch=getattr(a, "watch", None), anytime=getattr(a, "anytime", None) == "yes",
                  pipeline=getattr(a, "pipeline", None), pipeline_ctx=getattr(a, "pipeline_ctx", None), urgent=getattr(a, "urgent", None), urgent_cost=getattr(a, "urgent_cost", None),
                  address_at=when(getattr(a, "address_at", None)), address_src=getattr(a, "address_src", None),
                  kind=getattr(a, "kind", None))
        return f"已建在办 #{tid}，{bj(get(tid)['next_at'])} 回头看" + ("（急件）" if get(tid)["urgent"] else "")
    if act == "note":
        note(a.id, a.text, next_at=when(a.next), waiting=a.waiting, done_when=a.done_when, goal=a.goal, deliver_to=a.deliver_to,
             asked=getattr(a, "asked", None), watch=getattr(a, "watch", None),
             anytime={"yes": True, "no": False}.get(getattr(a, "anytime", None)), due_at=_due_arg(a),
             urgent=getattr(a, "urgent", None), urgent_cost=getattr(a, "urgent_cost", None), urgent_ask=getattr(a, "urgent_ask", None),
             address_at=when(getattr(a, "address_at", None)), address_src=getattr(a, "address_src", None),
             shipped=getattr(a, "shipped", None), shipped_at=when(getattr(a, "shipped_at", None)),
             parcel=getattr(a, "parcel", None), ship_exclude=getattr(a, "ship_exclude", None), exclude_src=getattr(a, "exclude_src", None),
             ship_sync=_sync_arg(getattr(a, "ship_sync", None)), kind=getattr(a, "kind", None))
        r = get(a.id)
        return f"#{a.id} 记下了，下次 {bj(r['next_at'])} 再看" + ("（急件）" if r["urgent"] else "")
    if act == "done":
        close(a.id, a.result, "done", close_children=a.close_children)
        return f"#{a.id} 已闭环"
    if act == "drop":
        close(a.id, a.reason, "dropped", close_children=a.close_children)
        return f"#{a.id} 不办了"
    if act == "park":
        park(a.id, a.reason)
        return f"#{a.id} 搁着了，他有动静会自动接着办"
    if act == "reopen":
        reopen(a.id, a.text, parse_when(a.next), due_at=_due_arg(a))
        return f"#{a.id} 放回在办"
    if act == "show":
        lim = 0 if getattr(a, "all", False) else (a.logs if getattr(a, "logs", None) is not None else SHOW_LOGS_DEFAULT)
        return json.dumps(show(a.id, log_limit=lim), ensure_ascii=False, indent=1)
    if act == "card":
        from . import taskcard
        try:
            return taskcard.main(a)
        except taskcard.TaskCardError as e:
            raise TodoError(str(e))
    if act == "ctx":
        return json.dumps(pipeline_ctx(a.id, a.json), ensure_ascii=False)
    if act == "beat":
        return json.dumps(watch_beat(a.id, blind=getattr(a, "blind", None) or ()), ensure_ascii=False)
    if act == "stale":
        return json.dumps(stale(min_checks=getattr(a, "min_checks", 5) or 5, limit=getattr(a, "limit", 100) or 100), ensure_ascii=False, indent=1)
    if act == "list":
        return json.dumps(listing(a.all, a.person, a.limit, with_logs=a.logs), ensure_ascii=False, indent=1)
    if act == "due":
        return json.dumps(due(claim=a.claim, minutes=a.minutes, handoff_only=getattr(a, "handoff_only", False),
                              no_handoff=getattr(a, "no_handoff", False), anytime_only=getattr(a, "anytime_only", False),
                              clicked_only=getattr(a, "clicked_only", False),
                              waiting=[x for x in (getattr(a, "waiting", None) or "").split(",") if x.strip().isdigit()]), ensure_ascii=False, indent=1)
    if act == "expire":
        return json.dumps(expire(dry_run=a.dry_run), ensure_ascii=False, indent=1)
    if act == "urgent-scan":
        from . import rush
        return json.dumps(rush.scan(dry_run=not a.apply), ensure_ascii=False, indent=1)
    if act == "urgent-report":
        from . import rush
        return json.dumps(rush.report(days=a.days), ensure_ascii=False, indent=1)
    if act == "release":
        release(a.id)
        return f"#{a.id} 放开了"
    raise TodoError(f"不认识的动作 {act}")
