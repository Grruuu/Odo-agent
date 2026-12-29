"""以本人身份下载飞书云盘里的原文件（…/file/<token>），顺手看一眼工作表。

    python3 -m odo drive-file --user ou_xxx --url https://…/file/xxx --reason … --flow … --identity … [--sheet 分页名] [--cols C] [--out 目录]

同事在聊天里贴的是云盘上传的 xlsx / csv / pdf，不是在线表格，knowledge-read 读不了；消息本身是文字，msg-file 也取不到。
令牌留在服务端：服务以本人身份先取 1 个字节确认他打得开、拿到文件名和大小，再边收边传给本机，不落服务端的盘。
表格下到本机后列出每个分页的名字、行列数和表头；给 --cols 就把那几列的值一起列出来。表内容只打印给调用方，不进查询记录和日志。
"""
import os

from . import docmedia, userauth
from .feishu import FeishuError

FIELDS = ("user", "url", "token", "reason", "flow", "identity", "requested_by")
NEED = ("user", "reason", "flow", "identity")
MAX_VALUES = 2000   # --cols 每列最多列多少个值
SHEET_EXT = (".xlsx", ".xlsm", ".csv")


def _argv(body):
    return ["drive-file", "--user", str(body.get("user")), "--url", str(body.get("url") or body.get("token") or "")]


def open_file(body):
    """核对、取流。返回 (查询结果, None) 或 (文件信息, 飞书的响应流)"""
    from . import knowledge
    r = knowledge.drive_file(body["user"], body["reason"], body["flow"], body["identity"], body.get("url"),
                             body.get("token"), body.get("requested_by"))
    if r["status"] != "done":
        return r, None
    item = r["results"]
    token = userauth.valid_token(body["user"])
    if not token:
        raise FeishuError("下载云盘文件", msg="本人的授权失效了，重跑一次会发授权卡片")
    return item, knowledge.open_drive_file(token, item["token"])


def serve(h, body):
    """服务这边（/hub/drive-file）"""
    if not (body.get("url") or body.get("token")):
        return h._error(400, "要给 url 或 token")
    return docmedia.serve(h, body, opener=open_file, argv_of=_argv, need=NEED, fields=FIELDS)


def _letters(cols):
    out = []
    for c in (cols or "").replace("，", ",").split(","):
        c = c.strip().upper()
        if c:
            if not c.isalpha():
                raise ValueError(f"--cols 写列字母，例如 C 或 A,C：{c}")
            out.append(c)
    return out


def _rows_of(path, sheet):
    """[(分页名, 行迭代器)]；csv 当一个分页"""
    if path.lower().endswith(".csv"):
        import csv
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            return [("csv", list(csv.reader(f)))]
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        names = wb.sheetnames
        if sheet and sheet not in names:
            raise ValueError(f"没有「{sheet}」这个分页，有：{'、'.join(names)}")
        out = []
        for n in names:
            if sheet and n != sheet:
                continue
            ws = wb[n]
            ws.reset_dimensions()   # 飞书导出的 xlsx 里记的范围是 A1:A1，照它读只有一格（12-05）
            out.append((n, [list(r) for r in ws.iter_rows(values_only=True)]))
        return out
    finally:
        wb.close()


def _text(v):
    return "" if v is None else str(v).strip()


def inspect(path, sheet=None, cols=None):
    """每个分页：名字、行数、列数、表头（第一行非空）；给了 cols 再带上那几列的值"""
    from openpyxl.utils import column_index_from_string
    letters = _letters(cols)
    out = []
    for name, rows in _rows_of(path, sheet):
        while rows and not any(_text(v) for v in rows[-1]):
            rows.pop()
        width = max((len(r) for r in rows), default=0)
        head_i = next((i for i, r in enumerate(rows) if any(_text(v) for v in r)), None)
        s = {"sheet": name, "rows": len(rows), "cols": width,
             "header_row": None if head_i is None else head_i + 1,
             "header": [] if head_i is None else [_text(v) for v in rows[head_i]]}
        if letters:
            s["columns"] = {}
            for c in letters:
                i = column_index_from_string(c) - 1
                vals = [_text(r[i]) if i < len(r) else "" for r in rows[(head_i or 0) + 1:]]
                filled = [v for v in vals if v]
                s["columns"][c] = {"title": s["header"][i] if i < len(s["header"]) else "", "filled": len(filled),
                                   "values": vals[:MAX_VALUES], "truncated": len(vals) > MAX_VALUES}
        out.append(s)
    return out


def fetch(a):
    from .msgimage import FILE_OUT
    out = os.path.expanduser(a.out) if a.out else FILE_OUT
    body = {k: getattr(a, k, None) for k in FIELDS}
    if os.environ.get("ODO_HUB_URL") and os.environ.get("ODO_HUB_TOKEN") and not os.environ.get("ODO_LOCAL"):
        r = docmedia._fetch_hub(body, out, "/hub/drive-file")
    else:
        item, resp = open_file(body)
        try:
            r = item if resp is None else docmedia._save(item, resp.iter_content(docmedia.CHUNK), out)
        finally:
            if resp is not None:
                resp.close()
    if "path" in r and r["path"].lower().endswith(SHEET_EXT):
        try:
            r["sheets"] = inspect(r["path"], getattr(a, "sheet", None), getattr(a, "cols", None))
        except ValueError as e:   # 分页名 / 列字母写错：文件已经下好了，改参数再跑一次
            r["sheets_error"] = str(e)
        except Exception as e:   # 文件坏了 / 加密：文件照样给，说一句
            r["sheets_error"] = f"表格打不开：{type(e).__name__}"
    return r
