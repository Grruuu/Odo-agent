"""sheet-update 的一种写法：给电子表格的一块区域设单选下拉（数据验证），本人点了确认才设，设完读回核对。

例：把跟进表 01–14 项改成只能选「已完成 / 未完成」。

    python3 -m odo sheet-update --user ou_… --spreadsheet <token 或链接> --sheet <sheet_id> --file dd.json --reason … --flow …

dd.json：{"dropdown": {"range": "I2:V35", "options": ["已完成", "未完成"]}}
     或  {"dropdown": {"from": "01 产品型号", "to": "14 验收", "rows": "2-35", "options": [...]}}
     或  {"dropdown": {"columns": ["状态", "复核"], "options": [...]}}
- 位置三选一：range（A1 写法，可以是一格、一列或一块）；from + to（按表头找头尾两列，中间的列全算）；columns（按表头找这几列）。
  表头名先找一模一样的，没有就找以它开头、后面跟空格的那一列（"01" 找得到「01 产品型号」），对上几列就报错，不猜。
- rows：「2-35」这样，不给就从表头下一行到这几列所在表里最后一行有内容的行。用 range 时不用给。
- options：下拉的选项，只能单选，格子可以留空。选项里不能有逗号（飞书不收）。
- colors：可选，和 options 一样多的 #RRGGBB；不给用浅色底，给 false 不上色。

飞书接口的脾气（在临时表上试过）：
- 设下拉不动格子里已有的字、公式；不在选项里的字留着，只是会被标出来。
- 新设的会直接盖掉这块区域里原来的下拉，区域外的那部分原样留着；同样的设置重复设不会多出一条，所以重设是安全的。
- 查询的区域不能超出表格的实际行列数；查到的规则不带编号，区域按查询范围截过。

规矩：
- 确认卡列：设在哪（区域、表头）、选项、这块原来有哪些下拉会被换掉、已经填了的格子留着（不在选项里的单独标出来）。
- 已经是一模一样的下拉（选项、颜色、单选都一样，整块盖满）就不发卡，直接答「已经是这样了」。
- 点了确认再读一遍表头：哪一列的表头变了（列被挪了、插了列），整批不设。格子里有人新填了字不算冲突（下拉不改字）。
- 设完读回：整块都要是这个下拉、没别的规则混在里面；格子里原来的字、公式、图片一格都没变。
"""
import re

from . import userauth, usersheet
from .usersheet import cell_text, col_index, col_name

MAX_OPTIONS = 50
MAX_OPTION_LEN = 100
MAX_ROWS = 5000                  # 飞书一次最多设 5000 行
MAX_COLS = 100
MAX_CELLS = 20000
PALETTE = ["#D9F5D6", "#FDE2E2", "#DCE9FD", "#FFF1C2", "#EADCFB", "#E5E6EB", "#FFE4CC", "#D5F2F2"]
COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
RANGE_RE = re.compile(r"([A-Z]{1,3})([1-9]\d*)(?::([A-Z]{1,3})([1-9]\d*))?")
COLS_RE = re.compile(r"([A-Z]{1,3}):([A-Z]{1,3})")
ROWS_RE = re.compile(r"([1-9]\d*)\s*[-~–:]\s*([1-9]\d*)")


class DropdownError(RuntimeError):
    pass


def is_dropdown(edits):
    return isinstance(edits, dict) and "dropdown" in edits


# ---------------- 输入 ----------------
def norm(edits):
    d = edits.get("dropdown")
    if not isinstance(d, dict):
        raise ValueError('dropdown 要是对象：{"range": "I2:V35", "options": ["已完成", "未完成"]}')
    out = {}
    where = [k for k in ("range", "from", "columns") if d.get(k)]
    if len(where) != 1:
        raise ValueError("dropdown 的位置要给 range、from + to、columns 其中一种（只给一种）")
    if d.get("range"):
        rng = str(d["range"]).strip().upper().split("!")[-1]
        if not RANGE_RE.fullmatch(rng) and not COLS_RE.fullmatch(rng):
            raise ValueError(f"dropdown 的 range 不对：{d['range']}（写成 I2:V35 这样）")
        if d.get("rows") and not COLS_RE.fullmatch(rng):
            raise ValueError("range 已经带了行号，不用再给 rows")
        out["range"] = rng
    elif d.get("from"):
        if not str(d.get("to") or "").strip():
            raise ValueError("给了 from 也要给 to（尾巴那一列的表头）")
        out["from"], out["to"] = str(d["from"]).strip(), str(d["to"]).strip()
    else:
        cols = d["columns"]
        if not isinstance(cols, list) or not all(str(c).strip() for c in cols):
            raise ValueError("columns 要是表头名的列表")
        out["columns"] = list(dict.fromkeys(str(c).strip() for c in cols))
    if d.get("rows"):
        m = ROWS_RE.fullmatch(str(d["rows"]).strip())
        if not m or int(m.group(1)) > int(m.group(2)):
            raise ValueError(f"rows 写成「2-35」这样：{d['rows']}")
        out["rows"] = [int(m.group(1)), int(m.group(2))]
    opts = d.get("options")
    if not isinstance(opts, list) or not opts:
        raise ValueError("dropdown 要给 options（下拉的选项）")
    if len(opts) > MAX_OPTIONS:
        raise ValueError(f"选项最多 {MAX_OPTIONS} 个")
    options = []
    for o in opts:
        if isinstance(o, bool) or not isinstance(o, (str, int, float)):
            raise ValueError("选项只能是文字或数字")
        o = cell_text(o)
        if not o:
            raise ValueError("选项里有空的（留空不用写成选项，格子本来就能空着）")
        if "," in o or "，" in o:
            raise ValueError(f"选项里不能有逗号，飞书不收：{o}")
        if len(o) > MAX_OPTION_LEN:
            raise ValueError(f"选项太长（最多 {MAX_OPTION_LEN} 个字）：{o[:20]}…")
        if o in options:
            raise ValueError(f"选项重复了：{o}")
        options.append(o)
    out["options"] = options
    colors = d.get("colors", True)
    if colors is False:
        out["colors"] = []
    elif colors is True or colors is None:
        out["colors"] = [PALETTE[i % len(PALETTE)] for i in range(len(options))]
    else:
        if not isinstance(colors, list) or len(colors) != len(options) or not all(COLOR_RE.fullmatch(str(c)) for c in colors):
            raise ValueError("colors 要和 options 一样多，每个写成 #RRGGBB；不要颜色写 false")
        out["colors"] = [str(c).upper() for c in colors]
    return {"dropdown": out}


# ---------------- 表格接口（用户身份） ----------------
def _dv_get(token, obj, sheet_id, rng):
    """这块区域里的下拉规则：[{options, multiple, colors: {选项: 颜色}, ranges: ["I2:I35", …]}]（区域按查询范围截过）"""
    d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/dataValidation", "以用户身份读下拉",
                       params={"range": f"{sheet_id}!{rng}", "dataValidationType": "list"})
    out = []
    for v in d.get("dataValidations") or []:
        o = v.get("options") or {}
        out.append({"options": [cell_text(x) for x in v.get("conditionValues") or []],
                    "multiple": bool(o.get("multipleValues")),
                    "colors": {k: str(c).upper() for k, c in (o.get("colorValueMap") or {}).items()} if o.get("highlightValidData") else {},
                    "ranges": [str(r).split("!")[-1] for r in v.get("ranges") or []]})
    return out


def _dv_set(token, obj, sheet_id, rng, options, colors):
    opts = {"multipleValues": False, "highlightValidData": bool(colors)}
    if colors:
        opts["colors"] = colors
    userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/dataValidation", "以用户身份设下拉",
                   json={"range": f"{sheet_id}!{rng}", "dataValidationType": "list",
                         "dataValidation": {"conditionValues": options, "options": opts}})


def _values(token, obj, sheet_id, box):
    """整块读一遍（公式读公式本身），用来比设下拉前后格子有没有被动"""
    from .sheetupdate import _rect, sig
    c1, r1, c2, r2 = box
    rows = _rect(token, obj, sheet_id, f"{col_name(c1)}{r1}:{col_name(c2)}{r2}", "Formula")
    out = {}
    for i, line in enumerate(rows):
        for j, v in enumerate(line or []):
            s = sig(v)
            if s:
                out[f"{col_name(c1 + j)}{r1 + i}"] = s
    return out


# ---------------- 区域 ----------------
def parse_range(rng, max_rows=None):
    """「I2:V35」「I5」「I:V」→ (c1, r1, c2, r2)"""
    m = COLS_RE.fullmatch(rng)
    if m:
        if not max_rows:
            raise DropdownError("整列写法要知道表格有几行")
        return col_index(m.group(1)), 1, col_index(m.group(2)), max_rows
    m = RANGE_RE.fullmatch(rng)
    if not m:
        raise DropdownError(f"认不出这个区域：{rng}")
    c1, r1 = col_index(m.group(1)), int(m.group(2))
    c2, r2 = (col_index(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
    return min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2)


def a1(box):
    c1, r1, c2, r2 = box
    return f"{col_name(c1)}{r1}" if (c1, r1) == (c2, r2) else f"{col_name(c1)}{r1}:{col_name(c2)}{r2}"


def _cells(boxes):
    return {(c, r) for c1, r1, c2, r2 in boxes for c in range(c1, c2 + 1) for r in range(r1, r2 + 1)}


def _runs(cols):
    """列号 → 连着的几段 [(c1, c2)]"""
    out = []
    for c in sorted(set(cols)):
        if out and c == out[-1][1] + 1:
            out[-1] = (out[-1][0], c)
        else:
            out.append((c, c))
    return out


def _find_col(found, name):
    """表头名 → 列号：一模一样的优先，没有就找「名字 + 空格」开头的；对上几列就报错"""
    exact = [j for t, j in found if t == name]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise DropdownError(f"表头「{name}」有 {len(exact)} 列，改用 range 指明是哪一块")
    pre = [(t, j) for t, j in found if t.startswith(name + " ") or t.startswith(name + "　")]
    if len(pre) == 1:
        return pre[0][1]
    if len(pre) > 1:
        raise DropdownError(f"以「{name}」开头的表头有 {len(pre)} 列（{'、'.join(t for t, _ in pre[:4])}），写全名")
    return None


def locate(token, obj, sheet_id, spec, meta):
    """返回 (几块区域 [(c1, r1, c2, r2)], 表头行号或 None, {列号: 表头})"""
    if spec.get("range"):
        box = parse_range(spec["range"], meta["rows"])
        if spec.get("rows"):
            box = (box[0], spec["rows"][0], box[2], spec["rows"][1])
        return [box], None, {}
    width = max(meta["cols"], 1)
    head = usersheet._get(token, obj, f"{sheet_id}!A1:{col_name(width)}{max(meta['frozen'], 3)}")
    names = [spec["from"], spec["to"]] if spec.get("from") else spec["columns"]
    header_row, cols, miss = None, {}, names
    for i, row in enumerate(head, start=1):
        found = [(cell_text(v).replace("\n", ""), j) for j, v in enumerate(row or [], start=1) if cell_text(v)]
        got = {n: _find_col(found, n) for n in names}
        miss = [n for n, j in got.items() if not j]
        if not miss:
            header_row, cols = i, got
            break
    if not header_row:
        raise DropdownError(f"表头里找不到：{'、'.join(miss)}")
    if spec.get("from"):
        a, b = cols[spec["from"]], cols[spec["to"]]
        if a > b:
            raise DropdownError(f"「{spec['from']}」在「{spec['to']}」右边，from 和 to 写反了")
        picked = list(range(a, b + 1))
    else:
        picked = sorted(set(cols.values()))
    if spec.get("rows"):
        r1, r2 = spec["rows"]
        if r1 <= header_row:
            raise DropdownError(f"rows 从第 {r1} 行起，把表头（第 {header_row} 行）也算进去了")
    else:
        body = usersheet._get(token, obj, f"{sheet_id}!A{header_row + 1}:{col_name(width)}{meta['rows']}")
        last = header_row
        for i, r in enumerate(body, start=header_row + 1):
            if any(cell_text(v) for v in r or []):
                last = i
        if last == header_row:
            raise DropdownError("表头下面一行内容都没有，不知道设到第几行，给 rows（例如 2-35）")
        r1, r2 = header_row + 1, last
    row = head[header_row - 1] or []
    headers = {c: cell_text(row[c - 1]).replace("\n", "") if len(row) >= c else "" for c in picked}
    return [(c1, r1, c2, r2) for c1, c2 in _runs(picked)], header_row, headers


# ---------------- 计划 ----------------
def _bbox(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _same_rule(rule, d):
    want = dict(zip(d["options"], d["colors"])) if d["colors"] else {}
    return rule["options"] == d["options"] and not rule["multiple"] and rule["colors"] == want


def _rules_in(rules, target):
    """规则 → 它在这块区域里占了哪些格子"""
    out = []
    for rule in rules:
        cells = _cells([parse_range(r) for r in rule["ranges"]]) & target
        if cells:
            out.append((rule, cells))
    return out


def _box_text(cells):
    """一堆格子 → 「I2:I10、J5」这样按列连起来写，太长截断"""
    by_col = {}
    for c, r in sorted(cells):
        runs = by_col.setdefault(c, [])
        if runs and r == runs[-1][1] + 1:
            runs[-1][1] = r
        else:
            runs.append([r, r])
    parts = [a1((c, r1, c, r2)) for c, runs in sorted(by_col.items()) for r1, r2 in runs]
    return "、".join(parts[:6]) + (f" 等 {len(parts)} 段" if len(parts) > 6 else "")


def build_plan(token, obj, sheet_id, edits):
    d = edits["dropdown"]
    meta = usersheet._meta(token, obj, sheet_id)
    boxes, header_row, headers = locate(token, obj, sheet_id, d, meta)
    for c1, r1, c2, r2 in boxes:
        if meta.get("rows") and r2 > meta["rows"] or meta.get("cols") and c2 > meta["cols"]:
            raise DropdownError(f"{a1((c1, r1, c2, r2))} 超出了表格（{meta['rows']} 行 × {meta['cols']} 列）")
        if r2 - r1 + 1 > MAX_ROWS or c2 - c1 + 1 > MAX_COLS:
            raise DropdownError(f"{a1((c1, r1, c2, r2))} 太大：飞书一次最多设 {MAX_ROWS} 行、{MAX_COLS} 列")
    target = _cells(boxes)
    if len(target) > MAX_CELLS:
        raise DropdownError(f"一次最多设 {MAX_CELLS} 格，这次 {len(target)} 格，分几次设")
    bbox = _bbox(boxes)
    rules = _rules_in(_dv_get(token, obj, sheet_id, a1(bbox)), target)
    covered = set().union(*[cells for rule, cells in rules if _same_rule(rule, d)]) if rules else set()
    replaced = [{"options": rule["options"], "multiple": rule["multiple"], "where": _box_text(cells), "count": len(cells)}
                for rule, cells in rules if not _same_rule(rule, d)]
    filled = {ref: v for ref, v in _values(token, obj, sheet_id, bbox).items()
              if (col_index(re.match(r"[A-Z]+", ref).group()), int(re.search(r"\d+", ref).group())) in target}
    outside = [{"ref": ref, "value": v} for ref, v in filled.items() if v not in d["options"]]
    rows = sorted({r for _, r in target})
    plan = {"sheet_title": meta.get("title"), "cells": [], "unchanged": [], "missing": [],
            "dropdown": {"ranges": [a1(b) for b in boxes], "options": d["options"], "colors": d["colors"],
                         "header_row": header_row, "headers": {col_name(c): h for c, h in headers.items()},
                         "rows": len(rows), "cols": len({c for c, _ in target}), "count": len(target),
                         "replaced": replaced, "filled": len(filled), "outside": outside[:200], "outside_count": len(outside),
                         "same": covered >= target and not replaced}}
    return plan


# ---------------- 写 ----------------
def check_fresh(token, obj, sheet_id, plan):
    """点了确认之后：按表头找的列，表头还是原来那几个字（列没挪、没插列）"""
    d = plan["dropdown"]
    if not d.get("header_row") or not d.get("headers"):
        return []
    cols = sorted(col_index(c) for c in d["headers"])
    row = (usersheet._get(token, obj, f"{sheet_id}!{col_name(cols[0])}{d['header_row']}:{col_name(cols[-1])}{d['header_row']}") or [[]])[0] or []
    moved = []
    for c in cols:
        now = cell_text(row[c - cols[0]]).replace("\n", "") if len(row) > c - cols[0] else ""
        was = d["headers"][col_name(c)]
        if now != was:
            moved.append({"ref": f"{col_name(c)}{d['header_row']}", "before": was, "now": now})
    return moved


def verify(token, obj, sheet_id, plan, before=None):
    """整块都是这个下拉、没混别的规则；before 给了就再比格子里的字有没有被动"""
    d = plan["dropdown"]
    boxes = [parse_range(r) for r in d["ranges"]]
    target = _cells(boxes)
    bbox = _bbox(boxes)
    mine, other = set(), []
    for rule, cells in _rules_in(_dv_get(token, obj, sheet_id, a1(bbox)), target):
        if _same_rule(rule, d):
            mine |= cells
        else:
            other.append(f"{_box_text(cells)} 是另一个下拉（{' / '.join(rule['options'][:5])}）")
    verified, mismatch = [], []
    for b in boxes:
        lack = _cells([b]) - mine
        if lack:
            mismatch.append({"ref": a1(b), "actual": f"{_box_text(lack)} 没有这个下拉"})
        else:
            verified.append(a1(b))
    mismatch += [{"ref": "", "actual": x} for x in other]
    if before is not None:
        after = _values(token, obj, sheet_id, bbox)
        for ref in sorted(set(before) | set(after)):
            if before.get(ref) != after.get(ref):
                mismatch.append({"ref": ref, "actual": f"设之前是 {before.get(ref) or '空'}，现在是 {after.get(ref) or '空'}"})
    return verified, mismatch


def write(token, row, plan, settle=0):
    import time
    obj, sid = row["spreadsheet"], row["sheet_id"]
    d = plan["dropdown"]
    moved = check_fresh(token, obj, sid, plan)
    if moved:
        return {"written": [], "verified": [], "mismatch": [], "conflict": moved}
    boxes = [parse_range(r) for r in d["ranges"]]
    before = _values(token, obj, sid, _bbox(boxes))
    for r in d["ranges"]:
        _dv_set(token, obj, sid, r, d["options"], d["colors"])
    if settle:
        time.sleep(settle)
    verified, mismatch = verify(token, obj, sid, plan, before)
    return {"written": list(d["ranges"]), "verified": verified, "mismatch": mismatch, "conflict": []}


# ---------------- 卡片 ----------------
def _clip(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def where_text(plan):
    d = plan["dropdown"]
    size = f"{d['rows']} 行 × {d['cols']} 列" if d["rows"] > 1 and d["cols"] > 1 else f"{d['count']} 格"
    out = f"{'、'.join(d['ranges'])}（{size}）"
    hs = [h for _, h in sorted(d.get("headers", {}).items(), key=lambda x: col_index(x[0])) if h]
    if hs:
        out += "\n**表头**：" + (" ～ ".join([_clip(hs[0], 16), _clip(hs[-1], 16)]) if len(hs) > 4 else "、".join(_clip(h, 16) for h in hs))
    return out


def options_text(d):
    return " / ".join(d["options"]) + "（只能选一个，可以空着）"


def confirm_body(row, plan, where):
    d = plan["dropdown"]
    body = [f"**设在哪里**：用你的身份设在{where} {where_text(plan)}\n**选项**：{options_text(d)}\n**为什么设**：{row['reason']}"]
    for x in d["replaced"]:
        body.append(f"<font color='orange'>{x['where']} 原来是另一个下拉（{_clip(' / '.join(x['options']), 40)}），会换成上面的选项</font>")
    if d["outside_count"]:
        eg = "、".join(f"{o['ref']}「{_clip(o['value'], 12)}」" for o in d["outside"][:3])
        body.append(f"<font color='orange'>{eg}{' 等' if d['outside_count'] > 3 else ''} {d['outside_count']} 格填的不在选项里，"
                    "原样留着，设好后会标出来</font>")
    elif d["filled"]:
        body.append(f"<font color='grey'>已经填了的 {d['filled']} 格原样留着。</font>")
    return body


def confirm_title(plan):
    d = plan["dropdown"]
    size = f"{d['rows']} 行 × {d['cols']} 列" if d["rows"] > 1 and d["cols"] > 1 else f"{d['count']} 格"
    opts = " / ".join(d["options"])
    what = f"：{opts}" if len(opts) <= 20 else f"，{len(d['options'])} 个选项"
    return f"给 {size}设下拉{what}？"


def result_lines(plan, result):
    """(标题, 正文) 给结果卡；全对上返回的正文是确认卡上更新那一行"""
    d = plan["dropdown"]
    if not result["mismatch"]:
        return "下拉已设好", f"**已设好** · {'、'.join(d['ranges'])} 都是「{' / '.join(d['options'])}」下拉，原来填的没动"
    lines = [f"**{m['ref']}**　{m['actual']}" if m["ref"] else m["actual"] for m in result["mismatch"]]
    return "下拉设了，有地方要看一下", "\n".join(lines[:30])
