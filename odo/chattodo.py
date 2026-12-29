"""本人的飞书聊天待办表：每隔一段时间汇总他的个人和群聊待办，未闭环用红字，次日接着追加。

Codex 的定时任务（codex/jobs/ 下自己建）用 `odo user-scan` 读他的会话、自己归并成事项，再把事项交给这里写表：

    python3 -m odo chat-todo --user ou_… --file rows.json --scanned-until 2026-11-27T14:00:00+08:00 \
        --reason 本人要求整理个人待办 --flow odo.todo_scan --identity "<签名>"
    python3 -m odo chat-todo --user ou_… --status          # 表链接、有哪些日期、上次扫到哪
    python3 -m odo chat-todo --user ou_… --read --day 2026-11-27   # 读回这天的事项（带编号），查询记录只记条数

rows.json：[{"key": "会话+事项的稳定编号", "source": "个人姓名或群名", "summary": "核心内容",
             "replied": "是/否", "done": "是/否/待确认", "follow_up": "待跟进内容"}]

做法（都以她本人身份，表在她自己的云空间里，修改记录显示的是她）：
- 第一次建一张「Odo 聊天待办」，马上关掉链接分享和对外访问，读回确认只有她自己能看——
  公司默认新文档「组织内获得链接可阅读」（11-27 实测），不关就等于把聊天内容放给全公司。
- 一天一个分页（标题 MM-DD），前一天的分页原样留着当快照；新的一天先把前一天没完结的事项接过来，再写当天的。
- 按 key 去重：同一天再来的同一件事改原来那行，新的往下加，重跑不会多出行。
- 没完结（否 / 待确认）的整行红字，完结了改回正常颜色；「已完结」一列另挂条件格式，读回能核对。
- 写完读回核对每一行；核对不过就报 failed，不推进「扫到哪」。
- 审计和日志只记条数，不记聊天内容（需求里写明「不在共享报告、日志、需求中放聊天内容」）。
"""
import datetime
import json
import time

from . import store, userauth
from .feishu import FeishuError  # noqa: F401  给 __main__ 用
from .usersheet import NeedAuth, SheetError, cell_text, col_name  # noqa: F401  NeedAuth 给 __main__ 用
from . import identity

TITLE = "Odo 聊天待办"
HEADER = ["信息来源", "核心内容", "已回复", "已完结", "待跟进", "编号"]   # 表头别带「否」字：条件格式挂整列，带了表头也会变红
NCOL = len(HEADER)           # 编号在最后一列，隐藏
DONE_COL = 4                 # 「已完结」在第 4 列（D）
RED = "#D83931"
NORMAL = "#1F2329"           # 飞书默认正文色
IDENTITY = identity.FOOT
CN = datetime.timezone(datetime.timedelta(hours=8))


def _api(token, method, path, step, **kw):
    return userauth._ureq(token, method, path, step, **kw)


def _state_key(open_id):
    return f"chattodo:{open_id}"


def state(open_id):
    return store.get_meta(_state_key(open_id)) or {}


def _save(open_id, st):
    store.set_meta(_state_key(open_id), st)


def _yes(v, allow_unknown=False):
    s = str(v).strip().lower() if v is not None else ""
    if s in ("是", "true", "yes", "y", "1", "已回复", "已完结"):
        return "是"
    if allow_unknown and s in ("待确认", "unknown", "?", ""):
        return "待确认"
    if s in ("否", "false", "no", "n", "0", "未回复", "未完结", ""):
        return "否"
    raise SheetError(f"是 / 否 这一格只认「是」「否」{'「待确认」' if allow_unknown else ''}，收到「{v}」")


def normalize(rows):
    out, seen = [], set()
    for i, r in enumerate(rows or []):
        key = str(r.get("key") or "").strip()
        src, summary = str(r.get("source") or "").strip(), str(r.get("summary") or "").strip()
        if not key or not src or not summary:
            raise SheetError(f"第 {i + 1} 条缺 key / source / summary")
        if key in seen:
            raise SheetError(f"key 重复：第 {i + 1} 条和前面的同一个编号，先合并成一件事再交")
        seen.add(key)
        out.append([src, summary, _yes(r.get("replied")), _yes(r.get("done"), allow_unknown=True),
                    str(r.get("follow_up") or "").strip(), key])
    return out


def _open(row):
    return row[DONE_COL - 1] != "是"


# ---------------- 表格和权限 ----------------
def _access(token, obj, open_id):
    pub = (_api(token, "GET", f"/drive/v2/permissions/{obj}/public", "读表格分享设置", params={"type": "sheet"})
           .get("permission_public") or {})
    members = _api(token, "GET", f"/drive/v1/permissions/{obj}/members", "读表格协作者", params={"type": "sheet"}).get("items") or []
    others = [m for m in members if m.get("member_id") != open_id]
    return {"link_share": pub.get("link_share_entity"), "external": pub.get("external_access_entity"),
            "others": len(others), "private": pub.get("link_share_entity") == "closed" and not others}


def _create(token, open_id):
    d = _api(token, "POST", "/sheets/v3/spreadsheets", "以本人身份建表格", json={"title": TITLE}).get("spreadsheet") or {}
    obj = d.get("spreadsheet_token")
    if not obj:
        raise SheetError("飞书没返回新表格的 token")
    _api(token, "PATCH", f"/drive/v2/permissions/{obj}/public", "关掉表格链接分享", params={"type": "sheet"},
         json={"link_share_entity": "closed", "external_access_entity": "closed"})
    acc = _access(token, obj, open_id)
    if not acc["private"]:
        raise SheetError(f"新表格没能设成只有本人可见（链接分享 {acc['link_share']}、其他协作者 {acc['others']} 个），"
                         f"表格 {obj} 先别用，要人看一下")
    first = [s.get("sheet_id") for s in _sheets(token, obj)]
    return {"obj": obj, "url": d.get("url") or f"https://feishu.cn/sheets/{obj}", "created_at": store.now(),
            "days": {}, "placeholder": first[0] if first else None}


def _sheets(token, obj):
    return _api(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "读表格分页").get("sheets") or []


def _get(token, obj, rng):
    d = _api(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{rng}", "读表格", params={"valueRenderOption": "ToString"})
    return (d.get("valueRange") or {}).get("values") or []


def _write(token, obj, ranges):
    if ranges:
        _api(token, "POST", f"/sheets/v2/spreadsheets/{obj}/values_batch_update", "写表格", json={"valueRanges": ranges})


def _rows(token, obj, sid):
    """分页里的事项行（不含表头），每行补齐 NCOL 格；编号空的行（人手加的）跳过但保留行号"""
    vals = _get(token, obj, f"{sid}!A2:{col_name(NCOL)}2000")
    out = []
    for i, r in enumerate(vals):
        row = [cell_text(x) for x in (r or [])] + [""] * NCOL
        out.append((i + 2, row[:NCOL]))
    return [(n, r) for n, r in out if any(r)]


def _ensure_rows(token, obj, sid, need):
    for s in _sheets(token, obj):
        if s.get("sheet_id") == sid:
            have = (s.get("grid_properties") or {}).get("row_count") or 0
            if have < need:
                _api(token, "POST", f"/sheets/v2/spreadsheets/{obj}/dimension_range", "加行",
                     json={"dimension": {"sheetId": sid, "majorDimension": "ROWS", "length": need - have + 50}})
            return


def _new_day(token, obj, st, day):
    """建当天分页：表头、隐藏编号列、「已完结」条件格式，再把上一天没完结的接过来。返回 (sheet_id, 接过来几条)"""
    d = _api(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update", "加分页",
             json={"requests": [{"addSheet": {"properties": {"title": day[5:], "index": 0}}}]})
    sid = d["replies"][0]["addSheet"]["properties"]["sheetId"]
    _write(token, obj, [{"range": f"{sid}!A1:{col_name(NCOL)}1", "values": [HEADER]}])
    _api(token, "PUT", f"/sheets/v2/spreadsheets/{obj}/dimension_range", "隐藏编号列",
         json={"dimension": {"sheetId": sid, "majorDimension": "COLUMNS", "startIndex": NCOL, "endIndex": NCOL},
               "dimensionProperties": {"visible": False}})
    col = col_name(DONE_COL)
    for text in ("否", "待确认"):
        # 挂整列：区间写到超过分页现有行数飞书会拒（90202 row exceed max row，11-27 实测），而以后行数还会加
        d = _api(token, "POST", f"/sheets/v2/spreadsheets/{obj}/condition_formats/batch_create", "未完结标红",
                 json={"sheet_condition_formats": [{"sheet_id": sid, "condition_format": {
                     "ranges": [f"{sid}!{col}:{col}"], "rule_type": "containsText",
                     "attrs": [{"operator": "containsText", "text": text}], "style": {"fore_color": RED}}}]})
        bad = [x for x in d.get("responses") or [] if x.get("res_code")]
        if bad:
            raise SheetError(f"标红规则没加上：{bad[0].get('res_msg')}")
    carried = []
    prev = max((k for k in st["days"] if k < day), default=None)
    if prev:
        carried = [r for _, r in _rows(token, obj, st["days"][prev]) if r[NCOL - 1] and _open(r)]
        if carried:
            _ensure_rows(token, obj, sid, len(carried) + 2)
            _write(token, obj, [{"range": f"{sid}!A2:{col_name(NCOL)}{len(carried) + 1}", "values": carried}])
    if st.get("placeholder"):   # 建表时自带的空白 Sheet1，第一个日期分页有了就删掉
        try:
            _api(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update", "删空白分页",
                 json={"requests": [{"deleteSheet": {"sheetId": st["placeholder"]}}]})
        except Exception:
            pass
        st["placeholder"] = None
    return sid, len(carried)


def _ranges(nums, sid):
    """行号连成段：[2,3,4,7] → A2:E4、A7:E7"""
    out, start, last = [], None, None
    for n in sorted(nums) + [None]:
        if start is not None and n == last + 1:
            last = n
            continue
        if start is not None:
            out.append(f"{sid}!A{start}:{col_name(NCOL - 1)}{last}")
        start = last = n
    return out


def _paint(token, obj, sid, rows):
    red = _ranges([n for n, r in rows if _open(r)], sid)
    normal = _ranges([n for n, r in rows if not _open(r)], sid)
    data = [{"ranges": rg, "style": {"foreColor": c}} for rg, c in ((red, RED), (normal, NORMAL)) if rg]
    if not data:
        return 0
    d = _api(token, "PUT", f"/sheets/v2/spreadsheets/{obj}/styles_batch_update", "未完结整行标红", json={"data": data})
    return int(d.get("totalUpdatedRows") or 0)


def _formats_ok(token, obj, sid):
    d = _api(token, "GET", f"/sheets/v2/spreadsheets/{obj}/condition_formats", "读条件格式", params={"sheet_ids": sid})
    texts = {a.get("text") for f in d.get("sheet_condition_formats") or [] if f.get("sheet_id") == sid
             for a in (f.get("condition_format") or {}).get("attrs") or []
             if (f.get("condition_format") or {}).get("style", {}).get("fore_color", "").upper() == RED}
    return {"否", "待确认"} <= texts


# ---------------- 入口 ----------------
def _token(open_id, reason, flow, identity, write=True):
    from . import usersheet
    return usersheet._token(open_id, reason, flow, identity, write=write)


def today():
    return datetime.datetime.now(CN).strftime("%Y-%m-%d")


def status(open_id):
    st = state(open_id)
    if not st.get("obj"):
        return {"status": "none", "message": "还没建表"}
    return {"status": "ok", "url": st["url"], "days": sorted(st.get("days") or {}), "scanned_until": st.get("scanned_until"),
            "link_sent": bool(st.get("link_sent")), **_hold_info(open_id)}


def _hold_info(open_id):
    from . import userscan
    hold = userscan.hold_until(open_id, since=_ts(state(open_id).get("scanned_until")))
    if hold is None:
        return {}
    return {"hold_from": datetime.datetime.fromtimestamp(hold, CN).isoformat(timespec="seconds"),
            "hold_note": "user-scan 从这个时间起有消息没核实，先用 user-scan --chat 续查；--scanned-until 不会越过它"}


def sync(open_id, items, reason, flow, identity=IDENTITY, day=None, scanned_until=None, dry_run=False, settle=2):
    if not open_id.startswith("ou_"):
        raise SheetError("--user 要填 open_id（ou_ 开头）")
    rows = normalize(items)
    day = day or today()
    datetime.date.fromisoformat(day)
    st = state(open_id)
    if dry_run:
        return {"status": "dry_run", "day": day, "rows": len(rows), "open": sum(1 for r in rows if _open(r)),
                "has_sheet": bool(st.get("obj")), "has_day": day in (st.get("days") or {})}
    token = _token(open_id, reason, flow, identity)
    new_sheet = False
    if not st.get("obj"):
        st = _create(token, open_id)
        new_sheet = True
        _save(open_id, st)
    obj = st["obj"]
    carried = 0
    sid = st["days"].get(day)
    if sid and sid not in {s.get("sheet_id") for s in _sheets(token, obj)}:   # 她自己删了这一页：重建
        sid = None
    if not sid:
        sid, carried = _new_day(token, obj, st, day)
        st["days"][day] = sid
        _save(open_id, st)

    existing = _rows(token, obj, sid)
    by_key = {r[NCOL - 1]: n for n, r in existing if r[NCOL - 1]}
    next_row = max([n for n, _ in existing] + [1]) + 1
    writes, added, updated, same = [], 0, 0, 0
    old = {r[NCOL - 1]: r for _, r in existing if r[NCOL - 1]}
    for r in rows:
        n = by_key.get(r[NCOL - 1])
        if n is None:
            n, next_row = next_row, next_row + 1
            added += 1
        elif old[r[NCOL - 1]] == r:
            same += 1
            continue
        else:
            updated += 1
        writes.append({"range": f"{sid}!A{n}:{col_name(NCOL)}{n}", "values": [r]})
    if writes:
        _ensure_rows(token, obj, sid, next_row + 1)
        _write(token, obj, writes)
    time.sleep(settle)

    final = _rows(token, obj, sid)
    got = {r[NCOL - 1]: r for _, r in final if r[NCOL - 1]}
    wrong = [r[NCOL - 1] for r in rows if got.get(r[NCOL - 1]) != r]
    dup = len([1 for _, r in final if r[NCOL - 1]]) - len(got)
    painted = _paint(token, obj, sid, [(n, r) for n, r in final if r[NCOL - 1]])
    fmt = _formats_ok(token, obj, sid)
    acc = _access(token, obj, open_id)
    ok = not wrong and not dup and fmt and painted == len(got) and (acc["private"] or not new_sheet)
    report = {"status": "done" if ok else "failed", "url": st["url"], "new_spreadsheet": new_sheet, "day": day,
              "added": added, "updated": updated, "unchanged": same, "carried": carried,
              "rows_today": len(got), "open_today": sum(1 for r in got.values() if _open(r)),
              "verified": {"values": not wrong, "no_duplicates": not dup, "red_rows": painted == len(got), "red_rule": fmt},
              "access": acc}
    if wrong:
        report["mismatched_keys"] = wrong[:20]
    if ok and scanned_until:
        st["scanned_until"], held = _cap_scanned_until(open_id, scanned_until, st.get("scanned_until"))
        if held:
            report["scanned_until"] = st["scanned_until"]
            report["held"] = ("user-scan 还有没核实的消息，「扫到哪」只推进到这里：照 user-scan 的「未核实」"
                              "用 --chat 续查，核实全了再写")
    if ok and new_sheet:
        report["message"] = "新建了表格：只把 url 私聊发给她本人这一次，之后不用再发"
    if not acc["private"] and not new_sheet:
        report["note"] = "她自己打开了链接分享或加了协作者，按她的设置不动"
    _save(open_id, st)
    _audit(open_id, obj, sid, day, report, reason, flow)
    return report


def _ts(v):
    """ISO 时间 → 秒；看不懂返回 None"""
    try:
        t = datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=CN)).timestamp()


def _cap_scanned_until(open_id, scanned_until, prev=None):
    """不越过 user-scan 留下的卡点：返回 (实际记下的时间, 是否被拦)。
    只看上次提交的断点 prev 之后的卡点，且不退到 prev 之前（别的任务扫 8 月历史留的卡点，
    把已经推进到 12 月的断点拦回了 8 月）"""
    from . import userscan
    floor, want = _ts(prev), _ts(scanned_until)
    if floor is not None and want is not None and want < floor:   # 已提交的断点不往回退
        return prev, False
    hold = userscan.hold_until(open_id, since=floor)
    if hold is None or (want is not None and want < hold):
        return scanned_until, False
    if floor is not None and hold - 1 <= floor:   # 卡点就在上次断点上：原地不动
        return prev, True
    return datetime.datetime.fromtimestamp(hold - 1, CN).isoformat(timespec="seconds"), True


KEYS = ("source", "summary", "replied", "done", "follow_up", "key")


def read(open_id, reason, flow, identity=IDENTITY, day=None):
    """读回某天分页的事项，交给这次调用归并。行内容只在返回值里，
    user_queries 只记读了哪天、几行——别用通用读表（knowledge-read）读这张表，它会把整页正文存进查询记录。"""
    if not open_id.startswith("ou_"):
        raise SheetError("--user 要填 open_id（ou_ 开头）")
    day = day or today()
    datetime.date.fromisoformat(day)
    st = state(open_id)
    if not st.get("obj"):
        return {"status": "none", "message": "还没建表"}
    token = _token(open_id, reason, flow, identity, write=False)
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, identity, status, created_at)
           VALUES(?, '', ?, ?, ?, ?, 'running', ?)""",
        (open_id, json.dumps({"kind": "chat_todo_read", "day": day}), reason, flow, identity, store.now()))
    store.db().commit()
    qid = cur.lastrowid
    try:
        sid = (st.get("days") or {}).get(day)
        if sid and sid not in {s.get("sheet_id") for s in _sheets(token, st["obj"])}:
            sid = None
        rows = _rows(token, st["obj"], sid) if sid else []
    except Exception as e:
        userauth._finish(qid, status="failed", error=str(e)[:300])
        raise
    out = [{"row": n, **dict(zip(KEYS, r))} for n, r in rows]
    userauth._finish(qid, status="done", result_count=len(out), result=json.dumps({"rows": len(out)}), error=None)
    if not sid:
        return {"status": "no_day", "day": day, "days": sorted(st.get("days") or {}), "rows": [],
                "message": "这天还没有分页：第一次写这天时会自动接上前一天没完结的事项"}
    return {"status": "done", "day": day, "url": st["url"], "count": len(out),
            "open": sum(1 for x in out if x["done"] != "是"), "rows": out,
            **({"note": "key 为空的行是本人手动加的，chat-todo 写表改不到它们"} if any(not x["key"] for x in out) else {})}


def mark_link_sent(open_id):
    st = state(open_id)
    if st.get("obj"):
        st["link_sent"] = store.now()
        _save(open_id, st)
    return status(open_id)


def sheet_owner(token):
    """这个表格 token 是谁的聊天待办表；不是就返回 None。通用读表靠它拒读。"""
    if not token:
        return None
    for r in store.db().execute("SELECT key, value FROM meta WHERE key LIKE 'chattodo:%'"):
        try:
            if (json.loads(r[1]) or {}).get("obj") == token:
                return r[0].split(":", 1)[1]
        except ValueError:
            continue
    return None


def _audit(open_id, obj, sid, day, report, reason, flow):
    """只记条数和核对结果，不记任何一格的内容"""
    counts = {k: report[k] for k in ("added", "updated", "unchanged", "carried", "rows_today", "open_today")}
    now = store.now()
    store.db().execute(
        """INSERT INTO user_writes(open_id, app_token, table_id, table_name, updates, result, reason, flow, status,
           row_count, ok_count, created_at, finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (open_id, obj, sid, f"[电子表格] {TITLE} {day}", json.dumps(counts, ensure_ascii=False),
         json.dumps({"verified": report["verified"], "private": report["access"]["private"]}, ensure_ascii=False),
         reason, flow, report["status"], report["added"] + report["updated"],
         report["added"] + report["updated"] if report["status"] == "done" else 0, now, now))
    store.db().commit()
