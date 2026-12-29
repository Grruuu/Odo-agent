"""读电子表格现在的样式（字色、底色、加粗、对齐、列宽）：飞书没有读样式的接口，导出成 xlsx 再从里面取。

飞书的脾气（在临时表上试过）：
- styles_batch_update 只改给了的那几样：只给 foreColor / backColor 时，加粗、字号、数字格式、边框、对齐都不动。
- 颜色给空字符串会报错，也就是说底色只能改、不能清空；要「没有底色」只能写白底。
- 合并过的区域再合并一次不报错。列宽接口的列号从 1 起、两头都算。
- 导出的列宽是字符宽：像素 = (宽 × 7.1 + 4.4) / 0.8（73、220 像素各试过一次，两张真表反算出来都是整数）。
"""
import io
import re
import zipfile
import xml.etree.ElementTree as ET

from . import userauth
from .usersheet import SheetError, col_index, col_name

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
MAX_FILE = 40 * 1024 * 1024
REF_RE = re.compile(r"([A-Z]{1,3})([1-9]\d*)")


def tab(token, obj, sheet_id):
    """分页的名字、第几个、冻结几行、合并了哪些：merges 是 [(c1, r1, c2, r2)]，从 1 数"""
    d = userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "以用户身份读表格分页")
    sheets = d.get("sheets") or []
    for i, s in enumerate(sheets):
        if s.get("sheet_id") == sheet_id:
            g = s.get("grid_properties") or {}
            return {"title": s.get("title"), "index": i, "count": len(sheets), "rows": g.get("row_count") or 0,
                    "cols": g.get("column_count") or 0, "frozen": g.get("frozen_row_count") or 0,
                    "merges": [(m["start_column_index"] + 1, m["start_row_index"] + 1, m["end_column_index"] + 1, m["end_row_index"] + 1)
                               for m in s.get("merges") or []]}
    raise SheetError(f"表格里没有分页 {sheet_id}")


def export(token, obj):
    """以本人身份导出整张表，返回 xlsx 的字节"""
    from . import knowledge
    item, _ = knowledge._do_export(token, None, {"type": "sheet", "token": obj})
    if int(item.get("size") or 0) > MAX_FILE:
        raise SheetError("这张表太大，读不了它现在的颜色")
    resp = knowledge.open_export_file(token, item["token"])
    try:
        return resp.content
    finally:
        resp.close()


def _rgb(el):
    """<color rgb="FFF54A45"> → #F54A45；跟主题走的（默认黑字）当没设"""
    v = el.get("rgb") if el is not None else None
    return "#" + v[-6:].upper() if v and len(v) >= 6 else None


def _formats(z):
    """styles.xml → 按 s 序号排的 [{fg, bg, bold, align}]"""
    root = ET.fromstring(z.read("xl/styles.xml"))
    fonts = []
    for f in root.findall(f"{M}fonts/{M}font"):
        b = f.find(f"{M}b")
        fonts.append((_rgb(f.find(f"{M}color")), b is not None and (b.get("val") or "1").lower() not in ("0", "false")))
    fills = []
    for f in root.findall(f"{M}fills/{M}fill"):
        p = f.find(f"{M}patternFill")
        fills.append(_rgb(p.find(f"{M}fgColor")) if p is not None and p.get("patternType") == "solid" else None)
    out = []
    for x in root.findall(f"{M}cellXfs/{M}xf"):
        fo, fi, al = int(x.get("fontId") or 0), int(x.get("fillId") or 0), x.find(f"{M}alignment")
        fg, bold = fonts[fo] if fo < len(fonts) else (None, False)
        out.append({"fg": fg, "bg": fills[fi] if fi < len(fills) else None, "bold": bold,
                    "align": al.get("horizontal") if al is not None else None})
    return out


def _sheet_path(z, title, index, count):
    names = [(s.get("name"), s.get(RID)) for s in ET.fromstring(z.read("xl/workbook.xml")).iter(f"{M}sheet")]
    rid = next((r for n, r in names if n == title), None)
    if not rid and len(names) == count:   # Excel 的分页名最多 31 个字，长的会被截短：个数对得上就按顺序认
        rid = names[index][1]
    if not rid:
        raise SheetError(f"导出的文件里找不到分页「{title}」，读不到现在的颜色")
    for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
        if r.get("Id") == rid:
            t = r.get("Target") or ""
            return t.lstrip("/") if t.startswith("/") else "xl/" + t
    raise SheetError(f"导出的文件里找不到分页「{title}」")


def parse(data, title, index, count, rows):
    """从 xlsx 里取这几行的样式和整页列宽：{"cells": {(列, 行): {fg, bg, bold, align}}, "widths": {列: 像素}}。没写样式的格子不在里面"""
    rows, cells, widths = set(rows), {}, {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            fm = _formats(z)
            with z.open(_sheet_path(z, title, index, count)) as f:
                for _, el in ET.iterparse(f):
                    if el.tag == f"{M}col":
                        if el.get("width"):
                            px = round((float(el.get("width")) * 7.1 + 4.4) / 0.8)
                            for c in range(int(el.get("min")), min(int(el.get("max")), 200) + 1):
                                widths[c] = px
                    elif el.tag == f"{M}row":
                        if int(el.get("r") or 0) in rows:
                            for c in el.iter(f"{M}c"):
                                m, s = REF_RE.fullmatch(c.get("r") or ""), int(c.get("s") or 0)
                                if m and c.get("s") and s < len(fm):
                                    cells[(col_index(m.group(1)), int(m.group(2)))] = fm[s]
                        el.clear()
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as e:
        raise SheetError(f"导出的文件读不了，看不到现在的颜色：{e}")
    return {"cells": cells, "widths": widths}


def read(token, obj, info, rows):
    """info 是 tab() 的结果"""
    return parse(export(token, obj), info["title"], info["index"], info["count"], rows)


def ranges(refs):
    """{(列, 行)} → 横着连起来的 A1 区域"""
    out = []
    for r, c in sorted((r, c) for c, r in refs):
        if out and out[-1][0] == r and out[-1][2] == c - 1:
            out[-1][2] = c
        else:
            out.append([r, c, c])
    return [f"{col_name(a)}{r}:{col_name(b)}{r}" for r, a, b in out]


def paint(token, obj, sheet_id, styles):
    """styles: {(列, 行): 样式字典}，一样的样式合着发"""
    groups = {}
    for ref, st in styles.items():
        groups.setdefault(repr(sorted(st.items())), (st, []))[1].append(ref)
    data = []
    for st, refs in groups.values():
        rg = [f"{sheet_id}!{x}" for x in ranges(refs)]
        data += [{"ranges": rg[i:i + 50], "style": st} for i in range(0, len(rg), 50)]
    for i in range(0, len(data), 10):
        userauth._ureq(token, "PUT", f"/sheets/v2/spreadsheets/{obj}/styles_batch_update", "以用户身份改颜色",
                       json={"data": data[i:i + 10]})


# ---------------- 照某一页的表头（sheet-write 的 header_from） ----------------
def header(token, spec):
    """spec: {"spreadsheet", "sheet", "rows"} → 那一页前几行的文字、合并、列宽、样式"""
    from . import usersheet
    obj, sid, n = spec["spreadsheet"], spec["sheet"], spec["rows"]
    info = tab(token, obj, sid)
    text = usersheet._get(token, obj, f"{sid}!A1:{col_name(max(min(info['cols'], 100), 1))}{n}")
    text = [[usersheet.cell_text(v) for v in (r or [])] for r in text]
    width = max((i for r in text for i, v in enumerate(r, 1) if v), default=0)
    merges = [m for m in info["merges"] if m[1] <= n]
    if any(m[3] > n for m in merges):
        raise SheetError(f"那一页的表头合并到了第 {max(m[3] for m in merges)} 行，header_from 的 rows 给少了")
    st = read(token, obj, info, range(1, n + 1))
    width = max([width] + [m[2] for m in merges])
    return {"rows": n, "cols": width, "merges": merges, "widths": {c: w for c, w in st["widths"].items() if c <= width},
            "text": [(r + [""] * width)[:width] for r in text],
            "cells": {k: v for k, v in st["cells"].items() if k[0] <= width}}


def check_header(h, rows, title):
    """要写的前几行和那一页的表头得是同样的字，不然合并、列宽都会套错列"""
    for i in range(h["rows"]):
        mine = [str(v if v is not None else "").strip() for v in (rows[i] if i < len(rows) else [])]
        mine += [""] * (h["cols"] - len(mine))
        for c, (a, b) in enumerate(zip(h["text"][i], mine), 1):
            if a != b:
                raise SheetError(f"「{title}」的 {col_name(c)}{i + 1} 是「{b}」，照着的那一页是「{a}」：表头要一样才能照搬")


ALIGN = {"left": 0, "center": 1, "right": 2}


def apply_header(token, obj, sheet_id, h):
    """把合并、列宽、冻结、表头颜色照搬到新分页，读回合并和冻结。返回没对上的地方（空列表就是都好了）"""
    for c1, r1, c2, r2 in h["merges"]:
        userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/merge_cells", "合并表头",
                       json={"range": f"{sheet_id}!{col_name(c1)}{r1}:{col_name(c2)}{r2}", "mergeType": "MERGE_ALL"})
    for c, px in sorted(h["widths"].items()):
        userauth._ureq(token, "PUT", f"/sheets/v2/spreadsheets/{obj}/dimension_range", "设列宽",
                       json={"dimension": {"sheetId": sheet_id, "majorDimension": "COLUMNS", "startIndex": c, "endIndex": c},
                             "dimensionProperties": {"fixedSize": px}})
    styles = {}
    for ref, s in h["cells"].items():
        st = {"font": {"bold": bool(s["bold"])}, "foreColor": s["fg"] or "#000000", "backColor": s["bg"] or "#FFFFFF"}
        if s["align"] in ALIGN:
            st["hAlign"] = ALIGN[s["align"]]
        styles[ref] = st
    if styles:
        paint(token, obj, sheet_id, styles)
    userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/sheets_batch_update", "冻结表头",
                   json={"requests": [{"updateSheet": {"properties": {"sheetId": sheet_id, "frozenRowCount": h["rows"]}}}]})
    info = tab(token, obj, sheet_id)
    bad = [f"{col_name(m[0])}{m[1]}:{col_name(m[2])}{m[3]} 没合并上" for m in h["merges"] if m not in info["merges"]]
    if info["frozen"] != h["rows"]:
        bad.append(f"冻结的是 {info['frozen']} 行，要 {h['rows']} 行")
    return bad
