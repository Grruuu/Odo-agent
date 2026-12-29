"""以本人身份改飞书电子表格：补空格子、写私有表、跨表抄一列。

    python3 -m odo sheet-fill --user ou_… --spreadsheet <表格 token> --sheet <分页 id> --key-column 单号 --column 状态 --file rows.json

规矩（和改多维表一样以本人身份，修改记录显示的是他本人）：
- **只填空格子**，格子里已经有值且不一样的不动，列成 conflicts 交给人看；写完读回核对。
- 不发确认卡片：只往他让机器人填的空格里补查到的事实，补完把补了哪几行告诉他。
- 每次以谁的身份改了哪些格子记在 user_writes（app_token=表格 token，table_id=分页 id）。
- 权限不够（老授权没有 sheets:spreadsheet）就发授权卡片，返回 status=waiting_auth，授权完再跑一次。
"""
import json
import re
import time

from . import store, userauth
from .config import DOCS_SCOPES, AUTH_RELAY
from . import identity

SHEET_SCOPE = "sheets:spreadsheet"
IDENTITY = identity.FOOT
# TikTok Shop 订单状态里表示包裹已经到了的
DELIVERED = {"DELIVERED", "COMPLETED"}
AUTH_CARD_EVERY = 24 * 3600   # 缺权限时授权卡片一天最多发一次
EVENT_DAYS = 45   # 只对这么多天内的单发「到货了」提醒：老单的送达时间常年空着，别一上来翻旧账
FRESH_DELIVERED_DAYS = 3   # 承运商签收超过这么多天的，补送达时间时只填不提醒（历史回填）


class SheetError(RuntimeError):
    pass


class NeedAuth(SheetError):
    pass


# ---------------- 权限 ----------------
def _token(open_id, reason, flow, identity=IDENTITY, write=True):
    """write=False（只看不写，--dry-run）有读表格的令牌就行，不发授权卡片"""
    tok = userauth.valid_token(open_id)
    granted = userauth.token_scopes(open_id) if tok else None
    if tok and (not write or granted is None or SHEET_SCOPE in granted):
        return tok
    if not write:
        raise SheetError("她还没授权 Odo 读她的表格")
    key = f"sheet_auth_card:{open_id}"
    last = store.get_meta(key) or {}
    if store.now() - int(last.get("at") or 0) < AUTH_CARD_EVERY:   # 定时任务一天跑几次，卡片别一次次重发
        raise NeedAuth("她的授权里还没有改表格的权限，授权卡片之前发过了，还没点")
    lines = [f"**为什么要授权**：{reason}",
             "授权后 Odo 用你自己的身份改你让它填的表格（修改记录显示的是你），只往空格子里补，已经有的不动。"]
    userauth.send_auth_card(open_id, "授权 Odo 帮你填表", lines, identity, flow, scope=DOCS_SCOPES)
    store.set_meta(key, {"at": store.now()})
    raise NeedAuth("她的授权里还没有改表格的权限，已经发了授权卡片，她点完再跑一次")


# ---------------- 电子表格接口（用户身份） ----------------
def col_name(n):
    """1 → A，27 → AA"""
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(name):
    """A → 1，AA → 27"""
    n = 0
    for ch in name.upper():
        n = n * 26 + ord(ch) - 64
    return n


def cell_text(v):
    if v is None:
        return ""
    if isinstance(v, list):   # 富文本 / 链接片段
        return "".join(cell_text(x.get("text") if isinstance(x, dict) else x) for x in v).strip()
    if isinstance(v, dict):
        return str(v.get("text") or v.get("link") or "").strip()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _meta(token, obj, sheet_id):
    d = userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "以用户身份读表格分页")
    for s in d.get("sheets") or []:
        if s.get("sheet_id") == sheet_id:
            g = s.get("grid_properties") or {}
            return {"title": s.get("title"), "rows": g.get("row_count") or 0, "cols": g.get("column_count") or 0,
                    "frozen": g.get("frozen_row_count") or 0}
    raise SheetError(f"表格里没有分页 {sheet_id}")


def _get(token, obj, rng):
    # ToString：长订单号按原文给，别变成科学计数法
    d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{rng}", "以用户身份读表格",
                       params={"valueRenderOption": "ToString"})
    return (d.get("valueRange") or {}).get("values") or []


def _put(token, obj, ranges):
    if ranges:
        userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/values_batch_update", "以用户身份改表格",
                       json={"valueRanges": ranges})


def read_columns(token, obj, sheet_id, names, optional=()):
    """按表头名读几列（optional 里的找不到就不读）。返回 (meta, header_row, {名字: 列号}, {名字: [第 header_row+1 行起的值]})"""
    meta = _meta(token, obj, sheet_id)
    head_rows = _get(token, obj, f"{sheet_id}!A1:{col_name(max(meta['cols'], 1))}{max(meta['frozen'], 3)}")
    header_row, cols = None, {}
    for i, row in enumerate(head_rows, start=1):
        found = {cell_text(v).replace("\n", ""): j for j, v in enumerate(row or [], start=1) if cell_text(v)}
        if all(n in found for n in names):
            header_row, cols = i, {n: found[n] for n in list(names) + [o for o in optional if o in found]}
            break
    if not header_row:
        raise SheetError(f"表头里找不到这些列：{'、'.join(names)}")
    last = meta["rows"]
    data = {}
    for n, c in cols.items():
        col = col_name(c)
        vals = _get(token, obj, f"{sheet_id}!{col}{header_row + 1}:{col}{last}") if last > header_row else []
        data[n] = [cell_text(r[0]) if r else "" for r in vals] + [""] * max(0, last - header_row - len(vals))
    return meta, header_row, cols, data


def _audit(open_id, obj, sheet_id, title, updates, result, reason, flow, status, ok):
    now = store.now()
    store.db().execute(
        """INSERT INTO user_writes(open_id, app_token, table_id, table_name, updates, result, reason, flow, status,
           row_count, ok_count, created_at, finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (open_id, obj, sheet_id, f"[电子表格] {title or sheet_id}", json.dumps(updates, ensure_ascii=False),
         json.dumps(result, ensure_ascii=False), reason, flow, status, len(updates), ok, now, now))
    store.db().commit()


def fill(open_id, obj, sheet_id, key_column, column, items, reason, flow, dry_run=False, settle=2):
    """items: [{"key": 订单号, "value": 要填的值}]。key 在 key_column 里精确匹配（同一个 key 出现在几行就填几行）。
    只填空格子；已有值一样的算 same，不一样的算 conflict 不动。"""
    token = _token(open_id, reason, flow, write=not dry_run)
    meta, header_row, cols, data = read_columns(token, obj, sheet_id, [key_column, column])
    keys, targets = data[key_column], data[column]
    plan, same, conflicts, missing = [], [], [], []
    for it in items:
        key, value = str(it["key"]).strip(), str(it["value"]).strip()
        rows = [i for i, k in enumerate(keys) if key and key in _split(k)]
        if not rows:
            missing.append(key)
            continue
        for i in rows:
            row_no = header_row + 1 + i
            old = targets[i]
            if not old:
                plan.append({"row": row_no, "key": key, "value": value})
            elif old.replace(" ", "") == value.replace(" ", ""):
                same.append({"row": row_no, "key": key, "value": old})
            else:
                conflicts.append({"row": row_no, "key": key, "old": old, "new": value})
    out = {"sheet": meta["title"], "column": column, "planned": plan, "same": same, "conflicts": conflicts,
           "missing_keys": missing[:30], "missing_count": len(missing), "dry_run": dry_run}   # TikTok 导出常带几百个表里没有的单，只列前 30
    if dry_run or not plan:
        out["written"] = []
        return out
    col = col_name(cols[column])
    # 写之前再读一次要写的格子：读表到现在这几秒里她自己填了的不覆盖
    fresh = {}
    for p in plan:
        v = _get(token, obj, f"{sheet_id}!{col}{p['row']}:{col}{p['row']}")
        fresh[p["row"]] = cell_text(v[0][0]) if v and v[0] else ""
    todo = [p for p in plan if not fresh[p["row"]]]
    out["skipped_filled_meanwhile"] = [p for p in plan if fresh[p["row"]]]
    _put(token, obj, [{"range": f"{sheet_id}!{col}{p['row']}:{col}{p['row']}", "values": [[p["value"]]]} for p in todo])
    time.sleep(settle)
    ok, bad = [], []
    for p in todo:
        v = _get(token, obj, f"{sheet_id}!{col}{p['row']}:{col}{p['row']}")
        got = cell_text(v[0][0]) if v and v[0] else ""
        (ok if got == p["value"] else bad).append(dict(p, read_back=got))
    out["written"], out["mismatch"] = ok, bad
    _audit(open_id, obj, sheet_id, meta["title"], todo, {"written": ok, "mismatch": bad, "conflicts": conflicts},
           reason, flow, "done" if not bad else "partial", len(ok))
    return out


def _split(cell):
    """一个格子里可能写了几个订单号（换行、逗号、空格隔开）"""
    return [s for s in re.split(r"[\s,，;；/、]+", cell or "") if s]


# ---------------- 通用私有飞书电子表格创建与写入 ----------------
def _sheet_access(token, obj, open_id):
    pub = (userauth._ureq(token, "GET", f"/drive/v2/permissions/{obj}/public", "读表格分享设置",
                          params={"type": "sheet"}).get("permission_public") or {})
    members = (userauth._ureq(token, "GET", f"/drive/v1/permissions/{obj}/members", "读表格协作者",
                              params={"type": "sheet"}).get("items") or [])
    others = [m for m in members if m.get("member_id") != open_id]
    return {"link_share": pub.get("link_share_entity"), "external": pub.get("external_access_entity"),
            "others": len(others), "private": pub.get("link_share_entity") == "closed" and not others}


def write_private_spreadsheet(open_id, title, sheets, reason, flow, spreadsheet_token=None, identity=IDENTITY):
    """以本人身份新建（或更新）私有飞书电子表格，锁死仅本人可见、写入多分页并读回核对。
    sheets: [{"title": "汇总", "rows": [["列1", "列2"], ["v1", "v2"]]}]
    分页可以带 "header_from": {"spreadsheet": token, "sheet": sheet_id, "rows": 2}：前几行和那一页的表头同字，
    合并、列宽、冻结、表头颜色都照搬（sheetstyle.py）"""
    if not sheets or not isinstance(sheets, list):
        raise SheetError("sheets 不能为空，每个分页要给 title 和 rows")
    for i, s in enumerate(sheets):
        if not isinstance(s, dict) or not str(s.get("title") or "").strip() or not isinstance(s.get("rows"), list):
            raise SheetError(f"第 {i + 1} 个分页缺少 title 或 rows")
        h = s.get("header_from")
        if h is not None and not (isinstance(h, dict) and h.get("spreadsheet") and h.get("sheet")
                                  and isinstance(h.get("rows"), int) and 1 <= h["rows"] <= 10):
            raise SheetError(f"「{s['title']}」的 header_from 要给 spreadsheet、sheet 和 rows（表头几行，1–10）")
    token = _token(open_id, reason, flow, identity=identity, write=True)
    from . import sheetstyle
    heads = {}
    for i, s in enumerate(sheets):   # 表头先读好、对好字再建表，对不上就什么都不建
        if s.get("header_from"):
            heads[i] = sheetstyle.header(token, s["header_from"])
            sheetstyle.check_header(heads[i], s["rows"], s["title"])
    created = False
    if spreadsheet_token:
        obj = spreadsheet_token.strip()
        url = f"https://feishu.cn/sheets/{obj}"
    else:
        if not (title or "").strip():
            raise SheetError("新建表格要给 title")
        d = userauth._ureq(token, "POST", "/sheets/v3/spreadsheets", "以本人身份新建表格",
                           json={"title": title.strip()}).get("spreadsheet") or {}
        obj = d.get("spreadsheet_token")
        if not obj:
            raise SheetError("飞书未返回新表格的 spreadsheet_token")
        userauth._ureq(token, "PATCH", f"/drive/v2/permissions/{obj}/public", "关闭新表格链接分享",
                       params={"type": "sheet"}, json={"link_share_entity": "closed", "external_access_entity": "closed"})
        acc = _sheet_access(token, obj, open_id)
        if not acc["private"]:
            raise SheetError(f"新表格未能设为仅本人可见（link_share={acc['link_share']}、协作者 {acc['others']}），表格 {obj} 已停用")
        url = d.get("url") or f"https://feishu.cn/sheets/{obj}"
        created = True
    existing = {s.get("title"): s.get("sheet_id")
                for s in (userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query",
                                         "读表格分页").get("sheets") or []) if s.get("sheet_id")}
    placeholder = next(iter(existing.values()), None) if created else None
    written_tabs = []
    for idx, tab in enumerate(sheets):
        tab_title = str(tab["title"]).strip()
        rows = tab["rows"] or [[]]
        ncols = max((len(r) for r in rows), default=1)
        nrows = len(rows)
        norm_rows = [list(r) + [""] * (ncols - len(r)) for r in rows]
        sid = existing.get(tab_title)
        if not sid:
            res = userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update",
                                 "新建工作表分页", json={"requests": [{"addSheet": {"properties": {"title": tab_title, "index": idx}}}]})
            replies = res.get("replies") or []
            sid = (((replies[0] if replies else {}).get("addSheet") or {}).get("properties") or {}).get("sheetId")
            if not sid:
                raise SheetError(f"未能新建分页「{tab_title}」")
            existing[tab_title] = sid
        # 分批写入（每批 500 行）
        for start in range(0, nrows, 500):
            chunk = norm_rows[start:start + 500]
            rng = f"{sid}!A{start + 1}:{col_name(ncols)}{start + len(chunk)}"
            _put(token, obj, [{"range": rng, "values": chunk}])
        head_bad = []
        if idx in heads:   # 照搬别页的表头：没搬好的记下来，内容已经写进去了，不当整张失败
            try:
                head_bad = sheetstyle.apply_header(token, obj, sid, heads[idx])
            except Exception as e:
                head_bad = [f"表头样式没搬完：{str(e)[:200]}"]
        else:
            # 冻结首行 + 表头加粗（尽力，不阻断主流程）
            try:
                userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update", "冻结表头",
                               json={"requests": [{"updateSheet": {"properties": {"sheetId": sid, "frozenRowCount": 1}}}]})
                userauth._ureq(token, "PUT", f"/sheets/v2/spreadsheets/{obj}/style", "表头加粗",
                               json={"appendStyle": {"range": f"{sid}!A1:{col_name(ncols)}1",
                                                     "style": {"font": {"bold": True}, "backColor": "#F2F3F5"}}})
            except Exception:
                pass
        # 读回核对首行和末行
        check_first = _get(token, obj, f"{sid}!A1:{col_name(ncols)}1")
        check_last = _get(token, obj, f"{sid}!A{nrows}:{col_name(ncols)}{nrows}")
        ok = bool(check_first) and bool(check_last) and len(check_first[0]) >= 1
        written_tabs.append({"title": tab_title, "sheet_id": sid, "rows": nrows, "cols": ncols, "verified": ok and not head_bad,
                             **({"header": head_bad or "已照搬"} if idx in heads else {})})
    # 新建表格删除飞书自带的空默认页
    if created and placeholder and placeholder not in {t["sheet_id"] for t in written_tabs}:
        try:
            userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update", "删默认空分页",
                           json={"requests": [{"deleteSheet": {"sheetId": placeholder}}]})
        except Exception:
            pass
    now = store.now()
    store.db().execute(
        """INSERT INTO user_writes(open_id, app_token, table_id, table_name, updates, result, reason, flow, identity,
             status, row_count, ok_count, created_at, finished_at) VALUES(?,?,?,?,?,?,?,?,?, ?,?,?,?,?)""",
        (open_id, obj, ",".join(t["sheet_id"] for t in written_tabs), title or obj,
         json.dumps({"tabs": [t["title"] for t in written_tabs]}, ensure_ascii=False),
         json.dumps(written_tabs, ensure_ascii=False), reason, flow, identity,
         "done" if all(t["verified"] for t in written_tabs) else "partial",
         sum(t["rows"] for t in written_tabs), sum(t["rows"] for t in written_tabs if t["verified"]), now, now))
    store.db().commit()
    return {"status": "ok", "created": created, "spreadsheet_token": obj, "url": url,
            "private": True, "sheets": written_tabs}


# ---------------- 两张电子表格按主键补空列（如主表 → 填写表） ----------------
def copy_column(open_id, src_obj, src_sheet, dst_obj, dst_sheet, key_column, value_column, reason, flow,
                dst_key_column=None, dst_value_column=None, dry_run=False):
    """把源表里已有值、目标表里空着的单元格按 key_column 对齐补过去（只填空格、不覆盖已有值、读回核对）"""
    token = _token(open_id, reason, flow, write=not dry_run)
    _, _, _, src_data = read_columns(token, src_obj, src_sheet, [key_column, value_column])
    pairs = {}
    for k, v in zip(src_data[key_column], src_data[value_column]):
        ks, vs = str(k or "").strip(), str(v or "").strip()
        if ks and vs:
            pairs[ks] = vs
    if not pairs:
        return {"status": "empty", "source_pairs": 0, "message": "源表里没有可同步的非空记录"}
    rows = [{"key": k, "value": v} for k, v in pairs.items()]
    res = fill(open_id, dst_obj, dst_sheet, dst_key_column or key_column, dst_value_column or value_column,
               rows, reason, flow, dry_run=dry_run)
    res["source_pairs"] = len(pairs)
    return res
