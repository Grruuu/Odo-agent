"""sheet-update 的一种写法：把指定的几行整行标红（红字 + 浅红底），只改颜色、不动内容，标完读回核对。

例：预估表里不合理的几行，他说「整行帮我标红」。

    python3 -m odo sheet-update --user ou_… --spreadsheet <token 或链接> --sheet <sheet_id> --file mark.json --reason … --flow … [--asked om_…]

mark.json：{"mark": {"rows": [{"row": 23, "has": "BX-1024"}, {"row": 26, "has": "CG-2031"}]}}
     还原：{"mark": {"undo": <当时那次的 id>}}
- row 是行号；has 是这一行里某一格的完整内容（单号、名称），用来认准是这一行：对不上就整批不标。
- columns：可选，「A:AH」这样；不给就从 A 列到表头和这几行里最靠右有字的那一列。

规矩：
- 原来有底色的格子（白底不算）底色留着，只改字色：表里的黄底、粉底多半另有意思。
- 合并格跨到没点名的行的（分类那一列），那一格不标。
- 写之前再认一遍行，挪了的整批不标；原来的颜色记在这次的 plan 里，还原用。原来没有底色的还原成白底（飞书清不掉底色）。
- 还原只动现在还是当时标的颜色的格子，后来有人改过颜色的不碰。
- 本人那条消息明确让标红的带 --asked，直接标（一句话累计 30 行以内）；其他情况、还原，都先发确认卡。
- 标完导出一份，逐格核对颜色，这几行的值和公式也跟标之前比一遍。
"""
import json
import re
import time

from . import sheetstyle, store, usersheet
from .confirmtitle import clip
from .feishu import FeishuError
from .msginfo import BIE
from .usersheet import cell_text, col_index, col_name

RED, PINK = "#F54A45", "#FDE2E2"
MAX_ROWS = 100
MAX_COLS = 100
ASKED_ROWS = 30
ASK = re.compile(r"标\s*(成|为)?\s*(红|出|色|记|注)|涂红|highlight|\bmark\b", re.I)
NOT_ASK = re.compile(rf"(先别|{BIE}|不要|不用|先不|不必|暂时不)[^，。,.\s]{{0,6}}(标|涂)|\b(don'?t|do not)\b|为啥|为什么", re.I)


class MarkError(RuntimeError):
    pass


def is_mark(edits):
    return isinstance(edits, dict) and "mark" in edits


def norm(edits):
    d = edits.get("mark")
    if not isinstance(d, dict):
        raise ValueError('mark 要是对象：{"rows": [{"row": 23, "has": "这一行的单号或名称"}]}')
    if "undo" in d:
        if isinstance(d["undo"], bool) or not str(d["undo"]).isdigit() or len(d) > 1:
            raise ValueError("还原写成 {\"mark\": {\"undo\": 当时那次的 id}}，不用给别的")
        return {"mark": {"undo": int(d["undo"])}}
    rows = d.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("mark 要给 rows：要标哪几行")
    if len(rows) > MAX_ROWS:
        raise ValueError(f"一次最多标 {MAX_ROWS} 行")
    out = {}
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or isinstance(r.get("row"), bool) or not str(r.get("row") or "").isdigit() or int(r["row"]) < 1:
            raise ValueError(f"第 {i} 条要给 row（行号）")
        has = cell_text(r.get("has"))
        if not has:
            raise ValueError(f"第 {i} 条要给 has：这一行里某一格的完整内容（单号或名称），用来认准是这一行")
        if int(r["row"]) in out:
            raise ValueError(f"第 {r['row']} 行给了两次")
        out[int(r["row"])] = has
    spec = {"rows": [{"row": n, "has": out[n]} for n in sorted(out)]}
    if d.get("columns"):
        m = re.fullmatch(r"([A-Z]{1,3}):([A-Z]{1,3})", str(d["columns"]).strip().upper())
        if not m or col_index(m.group(1)) > col_index(m.group(2)):
            raise ValueError(f"columns 写成「A:AH」这样：{d['columns']}")
        spec["columns"] = [col_index(m.group(1)), col_index(m.group(2))]
    return {"mark": spec}


# ---------------- 读 ----------------
def _row_texts(token, obj, sheet_id, rows, cols):
    """{行号: [这一行每格的字]}，挨着的行一起读"""
    out, span = {}, []
    for n in rows + [None]:
        if span and (n is None or n > span[-1] + 20):
            got = usersheet._get(token, obj, f"{sheet_id}!A{span[0]}:{col_name(cols)}{span[-1]}")
            for i, line in enumerate(got):
                if span[0] + i in span:
                    out[span[0] + i] = [cell_text(v) for v in line or []]
            span = []
        if n:
            span.append(n)
    return out


def _moved(mark, texts):
    return [{"row": r["row"], "has": r["has"], "why": f"第 {r['row']} 行现在没有「{r['has']}」这一格了"}
            for r in mark["rows"] if r["has"] not in texts.get(r["row"], [])]


def _bg(v):
    return None if v in (None, "#FFFFFF") else v


def _fg(v):
    return None if v in (None, "#000000") else v


def _same(a, b):
    return _fg(a[0]) == _fg(b[0]) and _bg(a[1]) == _bg(b[1])


def _colors(style, ref):
    s = style["cells"].get(ref) or {}
    return [s.get("fg"), s.get("bg")]


def _key(ref):
    return f"{col_name(ref[0])}{ref[1]}"


def _ref(key):
    m = sheetstyle.REF_RE.fullmatch(key)
    return col_index(m.group(1)), int(m.group(2))


def _plan_cells(token, obj, mark, info):
    """现在的颜色 → 要改成的：({格: [原字色, 原底色]}, {格: [新字色, 新底色]}, 保留底色的格数)，已经是那样的不列"""
    rows = [r["row"] for r in mark["rows"]]
    style = sheetstyle.read(token, obj, info, rows)
    before, after, kept = {}, {}, 0
    if mark.get("undo"):
        for k, was in mark["old"].items():
            now = _colors(style, _ref(k))
            if _same(now, mark["set"][k]) and not _same(now, was):
                before[k], after[k] = now, [was[0] or "#000000", was[1] or "#FFFFFF"]
        return before, after, 0
    skip = set(mark["skipped"])
    for r in rows:
        for c in range(mark["columns"][0], mark["columns"][1] + 1):
            k = _key((c, r))
            if k in skip:
                continue
            now = _colors(style, (c, r))
            keep = _bg(now[1]) if _bg(now[1]) != PINK else None
            kept += bool(keep)
            want = [RED, keep or PINK]
            if not _same(now, want):
                before[k], after[k] = now, want
    return before, after, kept


# ---------------- 计划 ----------------
def build_plan(token, obj, sheet_id, edits):
    d = edits["mark"]
    info = sheetstyle.tab(token, obj, sheet_id)
    if d.get("undo"):
        mark = _undo_mark(obj, sheet_id, d["undo"])
    else:
        mark = {"rows": d["rows"], "columns": d.get("columns")}
    rows = [r["row"] for r in mark["rows"]]
    width = min(max(info["cols"], 1), MAX_COLS)
    if rows[-1] > info["rows"]:
        raise MarkError(f"第 {rows[-1]} 行超出了表格（一共 {info['rows']} 行）")
    texts = _row_texts(token, obj, sheet_id, rows, width)
    moved = _moved(mark, texts)
    if moved:
        raise MarkError("；".join(m["why"] for m in moved[:5]) + "。行号可能变了，重新对一遍再标")
    if not mark.get("undo"):
        if not mark["columns"]:
            head = usersheet._get(token, obj, f"{sheet_id}!A1:{col_name(width)}{max(info['frozen'], 1)}")
            lines = [[cell_text(v) for v in r or []] for r in head] + list(texts.values())
            mark["columns"] = [1, max(i for line in lines for i, v in enumerate(line, 1) if v)]
        if mark["columns"][1] > info["cols"] or mark["columns"][1] > MAX_COLS:
            raise MarkError(f"{col_name(mark['columns'][1])} 列超出了表格（一共 {info['cols']} 列，一次最多标 {MAX_COLS} 列）")
        mark["skipped"] = sorted({_key((c, r)) for c1, r1, c2, r2 in info["merges"]
                                  if not set(range(r1, r2 + 1)) <= set(rows)
                                  for c in range(c1, c2 + 1) for r in rows if r1 <= r <= r2}, key=lambda k: (_ref(k)[1], _ref(k)[0]))
    before, _, kept = _plan_cells(token, obj, mark, info)
    mark.update(count=len(before), kept=kept, same=not before)
    return {"sheet_title": info["title"], "cells": [], "unchanged": [], "missing": [], "mark": mark}


def _undo_mark(obj, sheet_id, uid):
    from . import sheetupdate
    r = sheetupdate._row(uid)
    m = (json.loads(r["plan"] or "{}").get("mark") if r else None) or {}
    if not m.get("before") or m.get("undo"):
        raise MarkError(f"{uid} 不是一次标红，或者那次没标成，没有能还原的")
    if r["spreadsheet"] != obj or r["sheet_id"] != sheet_id:
        raise MarkError(f"{uid} 标的不是这一页")
    return {"rows": m["rows"], "columns": m["columns"], "undo": uid, "old": m["before"], "set": m["after"], "skipped": []}


# ---------------- 写 ----------------
def _values(token, obj, sheet_id, mark):
    from .sheetupdate import _rect, sig
    a, b, out = col_name(mark["columns"][0]), col_name(mark["columns"][1]), {}
    for r in mark["rows"]:
        line = _rect(token, obj, sheet_id, f"{a}{r['row']}:{b}{r['row']}", "Formula")
        out[r["row"]] = [sig(v) for v in (line[0] if line else None) or []]
    return out


def verify(token, obj, sheet_id, plan, before=None):
    mark = plan["mark"]
    info = sheetstyle.tab(token, obj, sheet_id)
    style = sheetstyle.read(token, obj, info, [r["row"] for r in mark["rows"]])
    if mark.get("after") is None:   # 断在动手之前：一格都还没改
        return [], [{"ref": f"第 {r['row']} 行", "actual": "还没改"} for r in mark["rows"]]
    bad = {}
    for k, want in mark["after"].items():
        if not _same(_colors(style, _ref(k)), want):
            bad.setdefault(_ref(k)[1], []).append(k)
    now = _values(token, obj, sheet_id, mark) if before is not None else {}
    verified, mismatch = [], []
    for r in mark["rows"]:
        n, why = r["row"], []
        if n in bad:
            why.append(f"{'、'.join(bad[n][:5])}{' 等' if len(bad[n]) > 5 else ''} {len(bad[n])} 格的颜色没变过来")
        if before is not None and before.get(n) != now.get(n):
            why.append("标的这会儿有人改了这一行的内容")
        if why:
            mismatch.append({"ref": f"第 {n} 行", "actual": "，".join(why)})
        else:
            verified.append(f"第 {n} 行")
    return verified, mismatch


def write(token, row, plan, settle=0):
    from . import sheetupdate
    obj, sid, mark = row["spreadsheet"], row["sheet_id"], plan["mark"]
    info = sheetstyle.tab(token, obj, sid)
    moved = _moved(mark, _row_texts(token, obj, sid, [r["row"] for r in mark["rows"]], min(max(info["cols"], 1), MAX_COLS)))
    if moved:
        return {"written": [], "verified": [], "mismatch": [], "conflict": moved}
    mark["before"], mark["after"], mark["kept"] = _plan_cells(token, obj, mark, info)
    sheetupdate._set(row["id"], plan=json.dumps(plan, ensure_ascii=False))   # 先记下原来的颜色再动手，断在半路也还原得了
    values = _values(token, obj, sid, mark)
    sheetstyle.paint(token, obj, sid, {_ref(k): {"foreColor": v[0] or "#000000", "backColor": v[1] or "#FFFFFF"}
                                       for k, v in mark["after"].items()})
    written = [f"第 {r['row']} 行" for r in mark["rows"]]
    for i in range(2):
        if settle:
            time.sleep(settle)
        try:
            verified, mismatch = verify(token, obj, sid, plan, values)
        except (FeishuError, usersheet.SheetError) as e:
            verified, mismatch = [], [{"ref": w, "actual": f"颜色改了，回头核对时没读到（{str(e)[:80]}）"} for w in written]
        if not mismatch:
            break
    return {"written": written, "verified": verified, "mismatch": mismatch, "conflict": []}


def asked_ok(row, plan):
    """--asked 那条是本人 7 天内明确让标红的，同一句话累计不超过 30 行：不发确认卡，直接标"""
    from . import msginfo
    from .sheetupdate import _db
    mid, mark = row["asked_message"], plan["mark"]
    if not mid or mark.get("undo"):
        return False
    try:
        where = {(row["spreadsheet"], row["sheet_id"], r["row"]) for r in mark["rows"]}
        for w in _db().execute("SELECT spreadsheet, sheet_id, plan FROM sheet_updates WHERE asked_message=? AND id<>? "
                               "AND confirmed_at IS NOT NULL AND confirm_message_id IS NULL", (mid, row["id"])).fetchall():
            where |= {(w["spreadsheet"], w["sheet_id"], r["row"])
                      for r in (json.loads(w["plan"] or "{}").get("mark") or {}).get("rows") or []}
        return len(where) <= ASKED_ROWS and msginfo.asked(mid, row["open_id"], ASK, NOT_ASK)
    except Exception:   # 核对不了就照旧发卡
        return False


# ---------------- 卡片 ----------------
def lines(mark):
    return [f"第 {r['row']} 行　**{r['has']}**" for r in mark["rows"]]


def what(mark):
    return "还原颜色" if mark.get("undo") else "标红"


def confirm_title(plan):
    m = plan["mark"]
    n = len(m["rows"])
    who = "、".join(f"「{clip(r['has'], 16)}」" for r in m["rows"]) if n <= 2 else ""
    return f"把{who}这 {n} 行{'的颜色还原' if m.get('undo') else '标红'}？"


def confirm_body(row, plan, where):
    from .userbitable import INLINE_ROWS, _panel
    m = plan["mark"]
    rows = lines(m)
    body = [f"**哪张表**：用你的身份改{where}\n**为什么**：{row['reason']}",
            "\n".join(rows) if len(rows) <= INLINE_ROWS else _panel(f"逐行看（{len(rows)} 行）", rows)]
    note = ["只改颜色，内容和公式不动"] + ([f"原来有底色的 {m['kept']} 格底色留着"] if m.get("kept") else [])
    body.append(f"<font color='grey'>{'，'.join(note)}。</font>")
    return body


def result_text(plan, result):
    """(标题, 正文)"""
    m = plan["mark"]
    done = "颜色已还原" if m.get("undo") else "已标红"
    if not result["mismatch"]:
        return f"{len(m['rows'])} 行{done}", "改完又看了一遍，颜色都对，内容没动"
    return f"{what(m)}做了，有 {len(result['mismatch'])} 行要看一下", \
        "\n".join(f"**{x['ref']}**　{x['actual']}" for x in result["mismatch"][:30])
