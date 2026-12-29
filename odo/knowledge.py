"""以提问人本人的身份找内部资料——仿飞书「相关知识」（主人 11-24）。

飞书原生的「相关知识」没有开放接口，读不到也触发不了，所以自己做：同事问 Odo「新品有什么资料」，
Odo 用**他自己的**令牌搜云文档 / 知识库 / 电子表格和他能看到的消息，读出要紧的几份，再写成「结论 + 要点 + 参考资料」回他。

    python3 -m odo knowledge --user ou_xxx --query 新品 --query K12 --reason … --flow … --identity … [--exclude om_提问那条]
    python3 -m odo knowledge-read --user ou_xxx --url https://…/wiki/xxx [--keyword 新品]
    python3 -m odo knowledge-read --user ou_xxx --url https://…/wiki/xxx?sheet=yyy --title 表名   # 知识库里的表格
    python3 -m odo knowledge-read --user ou_xxx --type sheet --token <obj_token> [--sheet 42E93w] --keyword 新品

规矩：
- 他授权过的，用他自己的令牌：他没权限的文档搜不到，Odo 不会把别人的资料带给他。
- 他没授权的，先用 Odo 的应用身份搜：只回标题和链接、不带内容，打不打得开由飞书按他本人的权限管。
  没有合适的，先问他要不要授权，他说要再加 --ask-auth 发授权卡；不一上来就发卡。
- 表格命中时把表头和命中的那一行一起带出来（搜索结果的链接里带着命中行号），省得再读整张表。
- 每次以谁的身份、搜了什么记在 user_queries（filters.kind = knowledge / knowledge_read），查看页「查询记录」里看得到。
- 读点名的文档（knowledge-read 这些）没授权，或搜资料带了 --ask-auth：给本人发授权卡片，返回 waiting_auth；授权完自动接着跑（不发结果卡片，结果由流程 `query <id>` 取）。
- 消息只在他授过查消息权限时顺带搜；没授过就跳过并在 notes 里写一句，不为它单独要授权。
"""
import base64
import html
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import requests

from . import store, userauth
from .config import BASE, DOC_EXPORT_SCOPES, DOCS_READ_SCOPES, DOCS_SCOPES, DRIVE_FILE_SCOPES, USER_SCOPES
from .feishu import FeishuError, client

KINDS = ("knowledge", "knowledge_read", "knowledge_media", "drive_file", "doc_export")
# 要单独判断权限的几类：令牌没带这件事要的权限就发授权卡（搜文档、读表的人不为它们再点授权）
KIND_SCOPES = {"drive_file": DRIVE_FILE_SCOPES, "doc_export": DOC_EXPORT_SCOPES}
SCOPE_MISSING = {99991679}   # 令牌没带这件事要的权限（例如还没授过下载云盘文件）：要本人再点一次授权
MAX_SHEET_HITS = 4       # 每次搜索最多给几张表读命中行（每张 2 次请求）
HEADER_ROWS = 3          # 表头在前几行里找（新品需求收集这类表头是两三行合并的）
MAX_COLS = 60
MAX_ROWS = 40            # knowledge-read 按关键词取行时最多几行
DEFAULT_CHARS = 20000


# ---------------- 小工具 ----------------
def _clean(s):
    """去掉搜索结果里的 <h>…</h> 高亮和 HTML 实体"""
    s = re.sub(r"</?[a-z]+[^>]*>", "", s or "")
    return " ".join(html.unescape(s).split())


def _date(ts):
    """秒级时间戳 → 北京时间日期"""
    try:
        return datetime.fromtimestamp(int(ts), userauth.CN).strftime("%Y-%m-%d") if ts else ""
    except (TypeError, ValueError):
        return ""


def _col(n):
    """0 → A，26 → AA"""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, list):  # 富文本单元格：[{type, text, link…}]
        return "".join(_cell(x) for x in v)
    if isinstance(v, dict):
        return str(v.get("text") or v.get("link") or v.get("name") or "")
    return str(v).strip()


def _hit_rows(url):
    """搜索结果的链接里 range=base64("141:141") 就是命中的行"""
    q = parse_qs(urlparse(url or "").query)
    sheet = (q.get("sheet") or [None])[0]
    rows = []
    for r in q.get("range") or []:
        try:
            a, _, b = base64.b64decode(r + "=" * (-len(r) % 4)).decode().partition(":")
            a, b = int(a), int(b or a)
            rows = list(range(a, min(b, a + 4) + 1))
        except (ValueError, UnicodeDecodeError):
            pass
    return sheet, rows


def parse_url(url):
    """飞书链接 → {type: doc|sheet|wiki|bitable, token, sheet}"""
    u = urlparse(url or "")
    parts = [p for p in u.path.split("/") if p]
    sheet = (parse_qs(u.query).get("sheet") or [None])[0]
    for i, p in enumerate(parts[:-1]):
        tok = parts[i + 1]
        if p in ("docx", "docs", "doc"):
            return {"type": "doc", "token": tok, "sheet": None}
        if p == "sheets":
            return {"type": "sheet", "token": tok, "sheet": sheet}
        if p == "wiki":
            return {"type": "wiki", "token": tok, "sheet": sheet}
        if p == "base":
            return {"type": "bitable", "token": tok, "sheet": None}
        if p == "file":
            return {"type": "file", "token": tok, "sheet": None}
    raise ValueError(f"认不出这个飞书链接：{url}")


# ---------------- 表格 ----------------
def _sheet_meta(token, obj):
    d = userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "以用户身份读表格分页")
    return [{"sheet_id": s["sheet_id"], "title": s.get("title"), "hidden": s.get("hidden"),
             "rows": (s.get("grid_properties") or {}).get("row_count"),
             "cols": (s.get("grid_properties") or {}).get("column_count"),
             "frozen": (s.get("grid_properties") or {}).get("frozen_row_count") or 0} for s in d.get("sheets") or []]


def _values(token, obj, rng):
    d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{rng}", "以用户身份读表格",
                       params={"valueRenderOption": "FormattedValue"})
    return (d.get("valueRange") or {}).get("values") or []


_DATE = re.compile(r"(?:\d{2,4}年)?\d{1,2}月\d{1,2}[日号]|\d{2,4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/]\d{1,2}")


def _data_like(row):
    """像数据行：首列是日期，或非空格子里数字、日期占三成以上（表头一般全是字）"""
    if row and _DATE.fullmatch(_cell(row[0])):
        return True
    vals = [_cell(v) for v in row if _cell(v)]
    if not vals:
        return False
    nums = sum(1 for v in vals if re.fullmatch(r"[-+¥$€%.,\d\s/:]+", v) or _DATE.fullmatch(v))
    return nums / len(vals) >= 0.3


def _full_header(row, width):
    """这一行每列都有字、不重样：列名已经齐了，下面不会再有一层表头（分层的表头上层是合并单元格，有空格）"""
    vals = [_cell(v) for v in row[:width]]
    return width > 1 and len(vals) == width and all(vals) and len(set(vals)) == width


def _header(rows, frozen=0):
    """冻结了几行就是几行表头。没冻结时猜：表头可能占一到三行（两三行合并的）：从第一行非空行起，列名齐了、或遇到像数据的行就停；
    几行竖着拼成列名「首批需求/美国仓」，空列用列号。返回 (列名, 表头占到第几行)"""
    if frozen:
        start, used = 0, rows[:frozen]
    else:
        start = next((i for i, r in enumerate(rows) if any(_cell(v) for v in r)), 0)
        used = [rows[start]] if rows else []
        filled = max((c + 1 for r in rows for c, v in enumerate(r) if _cell(v)), default=0)
        for r in rows[start + 1:]:
            if _full_header(used[-1], filled) or _data_like(r) or not any(_cell(v) for v in r):
                break
            used.append(r)
    width = max((len(r) for r in used), default=0)
    grid = [[" ".join(_cell(r[c]).split()) if c < len(r) else "" for c in range(width)] for r in used]
    # 合并单元格的值只在最左一格：上层表头向右补齐（「首批需求」盖住下面三列），最后一行不补
    for row in grid[:-1]:
        for c in range(1, width):
            if not row[c]:
                row[c] = row[c - 1]
    names, seen = [], set()
    for c in range(width):
        parts = []
        for row in grid:
            v = row[c]
            if v and v not in parts and not _is_image(v):
                parts.append(v)
        name = "/".join(parts) or _col(c)
        if name in seen:
            name = f"{name}（{_col(c)}列）"
        seen.add(name)
        names.append(name)
    return names, start + len(used)


def _is_image(v):
    return "internal-api-drive-stream" in v or "/stream/download/" in v


def _row_dict(names, row):
    out = {}
    for c, v in enumerate(row[:len(names)] if names else row):
        v = _cell(v)
        if v:
            out[names[c] if c < len(names) else _col(c)] = "[图]" if _is_image(v) else " ".join(v.split())[:300]
    return out


def _sheet_rows(token, obj, sheet_id, row_numbers, meta=None):
    """表头 + 指定几行（行号从 1 起）。meta 是 _sheet_meta 里这一页的信息，没给就去查"""
    if meta is None:
        meta = next((s for s in _sheet_meta(token, obj) if s["sheet_id"] == sheet_id), {})
    frozen = min(meta.get("frozen") or 0, 5)
    last = _col(min(meta.get("cols") or MAX_COLS, MAX_COLS) - 1)
    head = _values(token, obj, f"{sheet_id}!A1:{last}{max(frozen, HEADER_ROWS)}")
    names, head_end = _header(head, frozen)
    rows = []
    for n in row_numbers:
        if n <= head_end:
            continue
        vals = _values(token, obj, f"{sheet_id}!A{n}:{last}{n}")
        if vals:
            d = _row_dict(names, vals[0])
            if d:
                rows.append({"row": n, "cells": d})
    return rows


def _find_rows(token, obj, sheet_id, keyword):
    d = userauth._ureq(token, "POST", f"/sheets/v3/spreadsheets/{obj}/sheets/{sheet_id}/find", "以用户身份在表格里找",
                       json={"find_condition": {"range": sheet_id, "match_case": False, "match_entire_cell": False,
                                                "search_by_regex": False, "include_formulas": False},
                             "find": keyword})
    nums = []
    for a in (d.get("find_result") or {}).get("matched_cells") or []:
        m = re.match(r"[A-Z]+(\d+)$", a)
        if m and int(m.group(1)) not in nums:
            nums.append(int(m.group(1)))
    return nums


# ---------------- 搜 ----------------
def _search_docs(token, query, limit):
    d = userauth._ureq(token, "POST", "/search/v2/doc_wiki/search", "以用户身份搜云文档",
                       json={"query": query[:50], "page_size": min(max(limit, 1), 20), "doc_filter": {}, "wiki_filter": {}})
    return _parse_hits(d, query)


def _parse_hits(d, query):
    out = []
    for it in d.get("res_units") or d.get("results") or []:
        m = it.get("result_meta") or {}
        try:
            icon = json.loads(m.get("icon_info") or "{}")
        except ValueError:
            icon = {}
        dtype = (m.get("doc_types") or "").upper()
        obj = icon.get("token") or m.get("token")
        kind = {"DOCX": "doc", "DOC": "doc", "SHEET": "sheet", "BITABLE": "bitable", "MINDNOTE": "mindnote",
                "FILE": "file", "SLIDES": "slides"}.get(dtype, dtype.lower() or "doc")
        url = m.get("url") or ""
        doc = {"type": kind, "title": _clean(it.get("title_highlighted")), "url": url.split("#")[0],
               "summary": _clean(it.get("summary_highlighted"))[:300], "owner": m.get("owner_name"),
               "editor": m.get("edit_user_name"), "updated": _date(m.get("update_time")),
               "in_wiki": it.get("entity_type") == "WIKI", "token": obj, "queries": [query]}
        if kind == "sheet":
            doc["sheet"], doc["hit_rows"] = _hit_rows(url)
        out.append(doc)
    return out


def _attach_sheet_rows(token, docs, notes):
    n = 0
    for doc in docs:
        if doc["type"] != "sheet" or not doc.get("sheet") or not doc.get("hit_rows") or n >= MAX_SHEET_HITS:
            continue
        n += 1
        try:
            doc["rows"] = _sheet_rows(token, doc["token"], doc["sheet"], doc["hit_rows"])
        except FeishuError as e:
            notes.append(f"《{doc['title']}》命中行没读出来：{e.msg or e}")


def _messages(token, open_id, queries, exclude, limit, notes):
    if not userauth.scopes_ok(open_id, USER_SCOPES):
        notes.append("没有查消息的授权，这次只搜了文档")
        return []
    seen, out = set(exclude or []), []
    for q in queries:
        try:
            hits = userauth._search(token, q, {}, limit + len(seen))
        except FeishuError as e:
            notes.append(f"搜消息「{q}」失败：{e.msg or e}")
            continue
        for h in hits:
            mid = (h.get("meta_data") or {}).get("message_id") or h.get("id")
            if mid in seen or len(out) >= limit:
                continue
            seen.add(mid)
            try:
                r = userauth._read(token, h, open_id)
            except FeishuError:
                continue
            out.append({k: r[k] for k in ("message_id", "chat_name", "sender_name", "create_time", "text", "link")})
    return out


def _do_search(token, row, f):
    queries = f.get("queries") or [row["query"]]
    limit = int(f.get("limit") or 8)
    notes, docs, by_token = [], [], {}
    for q in queries:
        for d in _search_docs(token, q, limit):
            if d["token"] in by_token:
                hit = by_token[d["token"]]
                hit["queries"].append(q)
                if not hit.get("hit_rows") and d.get("hit_rows"):
                    hit["sheet"], hit["hit_rows"] = d.get("sheet"), d["hit_rows"]
                continue
            by_token[d["token"]] = d
            docs.append(d)
    # 飞书的文档搜索是模糊的（搜 K12 会出来 Q12、纯数字 12）：标题 / 摘要 / 命中行里真有关键词原文的排前面，
    # 几个关键词都命中的再往前，其余保持飞书的相关度顺序
    docs = docs[:max(limit, 1) * 2]
    _attach_sheet_rows(token, docs, notes)
    for d in docs:
        text = (d["title"] + " " + d["summary"] + " " + json.dumps(d.get("rows") or [], ensure_ascii=False)).lower()
        d["exact"] = [q for q in d["queries"] if q.lower() in text]
    docs.sort(key=lambda d: (-len(d["exact"]), -len(d["queries"])))
    msgs = _messages(token, row["open_id"], queries, f.get("exclude"), int(f.get("message_limit") or 5), notes) \
        if f.get("messages", True) else []
    return {"docs": docs, "messages": msgs, "notes": notes}, len(docs) + len(msgs)


# ---------------- 他没授权时：先用 Odo 自己的应用身份搜，只给标题和链接 ----------------
# 应用身份搜得到的，除了全公司公开的，还有单独分享给 Odo、分享给 Odo 所在群的，飞书多半不让查公开范围，分不出来。
# 所以只回标题和链接，摘要、命中行一律不带，打不打得开由飞书按他本人的权限管。
TEMPLATE_OWNERS = {"云文档助手", "飞书多维表格"}   # 飞书自带的模板，搜「绩效」一半以上是它们
APP_WORKERS = 4
NO_PERMISSION = 1063002   # 文档不归 Odo 管，飞书不让查分享范围
APP_PAGES = 3            # 模板占位，一页不够就往后翻，最多翻几页
APP_FIELDS = ("type", "title", "url", "owner", "updated", "in_wiki", "queries", "exact")
APP_FOUND = ("他没授权，这是用 Odo 自己的应用身份搜到的，只有标题和链接。挑跟他问的真对得上的，给标题和链接，"
             "说一句打不开就找文档所有者开权限；没看过内容，别说里面写了什么。都对不上就当没找到。")
APP_NONE = ("他没授权，用 Odo 自己的应用身份没搜到。跟他说「我能看到的资料里没有」（不是公司没有），"
            "再问要不要授权、用他的飞书权限搜；他说要，原命令加 --ask-auth 再跑，这时才发授权卡。")


def _is_colleague(open_id):
    """通讯录里确实查到这个人才算公司同事。没查成（网络等）不算：内部文档的标题不能给到外部的人"""
    if userauth.unknown_person(open_id):
        return False
    return open_id == userauth._owner() or (store.get_meta(f"unknown_person:{open_id}") or {}).get("unknown") is False


def _app_docs(query, limit):
    """应用身份搜一个词，去掉飞书模板；不够就往后翻页"""
    out, page = [], None
    for _ in range(APP_PAGES):
        body = {"query": query[:50], "page_size": 20, "doc_filter": {}, "wiki_filter": {}}
        if page:
            body["page_token"] = page
        d = client().request("POST", "/search/v2/doc_wiki/search", "以应用身份搜云文档", json=body)
        out += [x for x in _parse_hits(d, query) if x["owner"] not in TEMPLATE_OWNERS and x["url"]]
        page = d.get("page_token")
        if len(out) >= limit or not d.get("has_more") or not page:
            break
    return out


def _link_closed(doc):
    """查得到分享范围、而且只给点名的人看的（Odo 替某个人建的私有表、报告）：标题也不给别人。
    飞书不让查的（文档不归 Odo 管）回 False；网络、限流没查成的回 None"""
    ptype = PERM_TYPES.get(doc["type"])
    if not ptype:
        return False
    try:
        d = client().get(f"/drive/v2/permissions/{doc['token']}/public", "看文档分享范围", type=ptype)
    except FeishuError as e:
        return False if e.code == NO_PERMISSION else None
    except requests.RequestException:
        return None
    return (d.get("permission_public") or {}).get("link_share_entity") == "closed"


def _app_search(row, f):
    queries = f.get("queries") or [row["query"]]
    limit = max(int(f.get("limit") or 8), 1)
    notes, by_token, failed = [], {}, None

    def one(q):
        try:
            return q, _app_docs(q, limit), None
        except FeishuError as e:
            return q, [], e
        except requests.RequestException as e:
            return q, [], FeishuError("以应用身份搜云文档", None, f"网络没通：{type(e).__name__}")
    with ThreadPoolExecutor(APP_WORKERS) as pool:
        found = list(pool.map(one, queries))
    for q, hits, err in found:
        if err:
            failed = err
            notes.append(f"搜「{q}」失败：{err.msg or err}")
        for d in hits:
            if d["token"] in by_token:
                by_token[d["token"]]["queries"].append(q)
            else:
                by_token[d["token"]] = d
    if failed and not by_token:
        raise failed   # 没搜成不能说成没有
    docs = list(by_token.values())
    for d in docs:
        d["exact"] = [q for q in d["queries"] if q.lower() in d["title"].lower()]
    docs.sort(key=lambda d: (-len(d["exact"]), -len(d["queries"])))
    docs = docs[:limit * 2]
    with ThreadPoolExecutor(APP_WORKERS) as pool:
        closed = list(pool.map(_link_closed, docs))
    kept = [{k: d[k] for k in APP_FIELDS} for d, shut in zip(docs, closed) if shut is False][:limit]
    if None in closed:
        notes.append(f"有 {closed.count(None)} 份没核成分享范围，没列出来，别说成没有")
    return {"docs": kept, "messages": [], "notes": notes, "read_as": "app", "note": APP_FOUND if kept else APP_NONE}, len(kept)


# ---------------- 读 ----------------
def _doc_markdown(token, doc_token):
    d = userauth._ureq(token, "POST", f"/docs_ai/v1/documents/{doc_token}/fetch", "以用户身份读文档",
                       json={"format": "markdown"}, timeout=60)
    return ((d.get("document") or {}).get("content") or d.get("content") or "")


def _media_items(md):
    """文档 markdown 里嵌的视频 / 附件：[{token, name, size, mime}]"""
    out = []
    for fig in re.findall(r"<figure.*?</figure>", md, flags=re.S):
        src = re.search(r"<source\b([^>]*)>", fig)
        at = {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', src.group(1))} if src else {}
        if re.fullmatch(r"[A-Za-z0-9_-]+", at.get("token") or ""):
            size = at.get("size") or ""
            out.append({"token": at["token"], "name": at.get("name") or at["token"], "size": int(size) if size.isdigit() else None,
                        "mime": at.get("mime") or ""})
    return out


def _media_label(fig):
    items = _media_items(fig)
    if not items:
        return "[视频]"
    m = items[0]
    kind = "视频" if not m["mime"] or m["mime"].startswith("video/") else "附件"
    size = f" · {m['size'] / 1024 / 1024:.1f}MB" if m["size"] else ""
    # 名字里的方括号、尖括号会搅乱后面的去标签
    return f"[{kind}：{re.sub(r'[<>]', '', m['name'])}{size} · {m['token']}]"


def tidy_markdown(md):
    """文档 markdown 里图片换成「[图：AI 写的图片说明]」（SKU 表这类信息常在图里），去掉排版标签"""
    md = re.sub(r"!\[([^\]]*)\]\([^)]*\)", lambda m: f"[图：{m.group(1)[:300]}]" if m.group(1) else "[图]", md)
    md = re.sub(r"<img\b[^>]*?\balt=\"([^\"]*)\"[^>]*>", lambda m: f"[图：{html.unescape(m.group(1))[:300]}]", md)  # 表格里的图是 HTML
    md = re.sub(r"<figure.*?</figure>", lambda m: _media_label(m.group(0)), md, flags=re.S)
    md = re.sub(r"<title>(.*?)</title>", r"# \1", md)
    md = re.sub(r"</t[dh]>", " | ", md)
    md = re.sub(r"</tr>", "\n", md)
    md = re.sub(r"<br\s*/?>", "；", md)
    md = re.sub(r"</?[a-zA-Z][^>]*>", "", md)
    md = html.unescape(md)
    md = re.sub(r"[ \t]+", " ", md)
    md = re.sub(r"\n\s*\n(\s*\n)+", "\n\n", md)
    return md.strip()


def _keep_keyword(md, keyword):
    """只留含关键词的段落和它前后各一段，开头的标题行保留"""
    if not keyword:
        return md
    paras = md.split("\n\n")
    keep = {0}
    kws = [k.lower() for k in keyword.split("|") if k]
    for i, p in enumerate(paras):
        if any(k in p.lower() for k in kws):
            keep |= {i - 1, i, i + 1}
    return "\n\n".join(paras[i] for i in sorted(keep) if 0 <= i < len(paras))


def _wiki_target(token, wiki_token, title):
    """知识库链接 → (类型, 对象令牌)：用本人身份按表名搜，链接对得上的那份才算。
    飞书按链接直接换对象令牌的接口要 wiki:node:read，授权过的人都没有；为它要全员重新授权，不值（主人 11-26）。"""
    for d in _search_docs(token, title, 20):
        try:
            p = parse_url(d["url"])
        except ValueError:
            continue
        if p["type"] == "wiki" and p["token"] == wiki_token and d["token"]:
            return d["type"], d["token"]
    raise FeishuError("读资料", msg=f"按表名「{title}」没搜到链接对得上的：表名要写全，或者本人没有这份的权限")


def _do_read(token, row, f):
    kind, tok, sheet, keyword = f.get("type"), f.get("token"), f.get("sheet"), f.get("keyword")
    max_chars = int(f.get("max_chars") or DEFAULT_CHARS)
    if kind == "wiki" and f.get("title"):
        found, obj = _wiki_target(token, tok, f["title"])
        if found not in ("doc", "sheet", "bitable"):
            raise FeishuError("读资料", msg=f"这个知识库节点是 {found}，这里读不了")
        if found != "doc":      # 文档照旧用知识库链接里的令牌读
            kind, tok = found, obj
    if kind == "bitable":
        raise FeishuError("读资料", msg="多维表格还不支持在这里读，用 bitable 相关命令")
    if kind in ("doc", "wiki") and not sheet:
        try:
            md = tidy_markdown(_doc_markdown(token, tok))
        except FeishuError:
            if kind == "wiki":
                raise FeishuError("读资料", msg="这个知识库节点不是文档（可能是表格）：加 --title 表名再读")
            raise
        md = _keep_keyword(md, keyword)
        out = {"type": "doc", "token": tok, "truncated": len(md) > max_chars, "content": md[:max_chars]}
        return out, 1
    if kind == "wiki":
        raise FeishuError("读资料", msg="知识库里的表格光有链接读不了：加 --title 表名再读")
    sheets = [s for s in _sheet_meta(token, tok) if not s.get("hidden")]
    if sheet:
        sheets = [s for s in sheets if s["sheet_id"] == sheet] or [{"sheet_id": sheet, "title": None, "cols": MAX_COLS, "rows": None, "frozen": 0}]
    out = {"type": "sheet", "token": tok, "sheets": []}
    total = 0
    for s in sheets[:10]:
        if keyword:
            nums = []
            for k in [k for k in keyword.split("|") if k]:
                nums += [n for n in _find_rows(token, tok, s["sheet_id"], k) if n not in nums]
            if not nums:
                continue
            rows = _sheet_rows(token, tok, s["sheet_id"], sorted(nums)[:MAX_ROWS], s)
        else:
            n = min(s.get("rows") or 30, 30)
            rows = _sheet_rows(token, tok, s["sheet_id"], list(range(1, n + 1)), s)
        total += len(rows)
        out["sheets"].append({"sheet_id": s["sheet_id"], "title": s.get("title"), "row_count": s.get("rows"), "rows": rows})
    if not keyword:
        out["note"] = "没给 --keyword，只读了每个分页的前 30 行"
    return out, total


def _do_media(token, row, f):
    """点名的附件在不在这份文档里：只认本人读得到的文档里真有的那个"""
    items = _media_items(_doc_markdown(token, f["token"]))
    hit = {m["token"]: m for m in items if f["media"] in (m["token"], m["name"])}
    if len(hit) != 1:
        have = "；".join(f"{m['name']}（{m['token']}）" for m in items) or "没有视频或附件"
        why = "有几个同名的，改用附件 token" if hit else "这份文档里没有这个附件"
        raise FeishuError("找文档附件", msg=f"{why}。文档里有：{have}")
    return next(iter(hit.values())), 1


def _disposition_name(v):
    """Content-Disposition 里的文件名：优先 filename*=UTF-8''…"""
    from urllib.parse import unquote
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", v or "")
    if m:
        return unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', v or "")
    return unquote(m.group(1).strip()) if m else ""


def open_drive_file(token, file_token, rng=None, path=None, step="下载云盘文件"):
    """以本人令牌取云盘原文件（或导出好的文件，path 给导出下载地址）的流；飞书回 JSON 就是没给下载，
    抛 FeishuError（带错误码，好判断要不要重新授权）"""
    headers = {"Authorization": f"Bearer {token}"}
    if rng:
        headers["Range"] = rng
    resp = client().session.get(f"{BASE}{path or f'/drive/v1/files/{file_token}/download'}", stream=True,
                                timeout=(20, 120), headers=headers)
    if resp.status_code not in (200, 206) or "application/json" in resp.headers.get("Content-Type", ""):
        try:
            d = resp.json()
        except ValueError:
            d = {}
        resp.close()
        raise FeishuError(step, d.get("code") or resp.status_code, d.get("msg") or "飞书没给下载（可能没权限或关了下载）")
    return resp


def open_export_file(token, file_token):
    """导出任务做好的文件（飞书只留 10 分钟）"""
    return open_drive_file(token, file_token, path=f"/drive/v1/export_tasks/file/{file_token}/download", step="下载导出的文件")


# ---------------- 导出在线文档（docexport.py，主人 12-05） ----------------
EXPORT_FORMATS = {"docx": ("docx", "pdf"), "sheet": ("xlsx", "csv"), "bitable": ("xlsx", "csv")}
EXPORT_WAIT = 90          # 最多等飞书导出多少秒
EXPORT_POLL = 2
_EXPORT_FAIL = {3: "飞书导出出错了，稍后再试", 107: "文档太大，飞书导不出", 108: "飞书导出超时了，稍后再试",
                109: "文档里有他没权限看的内容块，导不出", 110: "他没有这份文档的导出权限（可能文档关了下载 / 导出，要文档所有者打开）",
                111: "文档已经删了", 122: "这份文档正在创建副本，暂时不能导出", 123: "文档不存在", 6000: "文档里图片太多，飞书导不出"}


def _export_target(token, f):
    """(导出用的类型, 对象令牌, 标题)。知识库节点先用应用身份换对象令牌（只是元数据；导出本身用本人令牌，他打不开照样导不出），
    应用看不到这个节点时按 --title 用本人身份搜。"""
    kind, tok, title = f.get("type"), f.get("token"), f.get("title")
    if kind == "wiki":
        node = None
        try:
            node = client().get("/wiki/v2/spaces/get_node", "知识库节点换文档", token=tok).get("node") or {}
        except FeishuError:
            node = None
        if node and node.get("obj_token"):
            kind, tok, title = node.get("obj_type"), node["obj_token"], title or node.get("title")
        elif title:
            kind, tok = _wiki_target(token, tok, title)
        else:
            raise FeishuError("导出文档", msg="这个知识库节点换不出文档：加 --title 文档标题再导")
    kind = {"doc": "docx"}.get(kind, kind)
    if kind not in EXPORT_FORMATS:
        raise FeishuError("导出文档", msg=f"{kind} 导不出：只能导在线文档、电子表格和多维表格")
    return kind, tok, title


def _do_export(token, row, f):
    """以本人身份建导出任务、等飞书做好，拿到导出文件的令牌（文件内容不进查询记录）"""
    import time
    kind, tok, title = _export_target(token, f)
    fmt = (f.get("format") or EXPORT_FORMATS[kind][0]).lower()
    if fmt not in EXPORT_FORMATS[kind]:
        raise FeishuError("导出文档", msg=f"{kind} 只能导成 {' / '.join(EXPORT_FORMATS[kind])}，不能导成 {fmt}")
    body = {"file_extension": fmt, "token": tok, "type": kind}
    if fmt == "csv":
        sub = f.get("sheet")
        if not sub and kind == "sheet":
            sub = next((s["sheet_id"] for s in _sheet_meta(token, tok) if not s.get("hidden")), None)
        if not sub:
            raise FeishuError("导出文档", msg="导成 csv 要指定分页：加 --sheet 分页 id（多维表给数据表 id）")
        body["sub_id"] = sub
    ticket = userauth._ureq(token, "POST", "/drive/v1/export_tasks", "建导出任务", json=body)["ticket"]
    deadline = time.time() + EXPORT_WAIT
    while True:
        res = userauth._ureq(token, "GET", f"/drive/v1/export_tasks/{ticket}", "查导出进度", params={"token": tok}).get("result") or {}
        st = res.get("job_status")
        if st == 0 and res.get("file_token"):
            name = (res.get("file_name") or title or tok).strip()
            if not name.lower().endswith("." + fmt):
                name = f"{name}.{fmt}"
            return {"token": res["file_token"], "name": name, "size": res.get("file_size"), "format": fmt,
                    "type": kind, "doc_token": tok}, 1
        if st not in (1, 2, None):
            raise FeishuError("导出文档", st, _EXPORT_FAIL.get(st) or res.get("job_error_msg") or f"飞书导出失败（{st}）")
        if time.time() > deadline:
            raise FeishuError("导出文档", msg=f"飞书 {EXPORT_WAIT} 秒还没导好，稍后重跑一次")
        time.sleep(EXPORT_POLL)


def _do_drive_file(token, row, f):
    """先以本人身份取 1 个字节：确认他打得开、拿到文件名和大小，不读内容"""
    resp = open_drive_file(token, f["token"], "bytes=0-0")
    try:
        h = resp.headers
        size = None
        m = re.search(r"/(\d+)\s*$", h.get("Content-Range") or "")
        if m:
            size = int(m.group(1))
        elif resp.status_code == 200 and str(h.get("Content-Length") or "").isdigit():
            size = int(h["Content-Length"])
        name = _disposition_name(h.get("Content-Disposition")) or f["token"]
    finally:
        resp.close()
    return {"token": f["token"], "name": name, "size": size}, 1


# ---------------- 执行（和 userauth 的查询共用 user_queries） ----------------
_TOKEN_ONLY = re.compile(r"^[A-Za-z0-9_-]{18,}$")
_TYPE_LABEL = {"sheet": "指定的飞书表格", "sheets": "指定的飞书表格", "bitable": "指定的多维表格", "base": "指定的多维表格",
               "wiki": "指定的飞书知识库文档", "docx": "指定的飞书云文档", "doc": "指定的飞书云文档", "file": "指定的飞书文件"}


def _human_what(row, f):
    """授权卡里给同事看「要找什么」：不要把 shtcnN4R... / KGumsO... 这种原始 token 或冗长网址直接甩给同事。"""
    if row and f.get("kind") == "knowledge":
        return "、".join(f.get("queries") or [row["query"]])
    raw = (f.get("url") or f.get("token") or "").strip()
    kind = (f.get("type") or "").lower()
    if not kind and raw:
        m = re.search(r"/(sheets|base|bitable|wiki|docx|doc|file)/", raw)
        if m:
            kind = m.group(1)
    if not raw or _TOKEN_ONLY.match(raw) or raw.startswith(("http://", "https://")):
        return _TYPE_LABEL.get(kind, "指定的飞书文档")
    return raw


def _auth_card(row, f):
    if os.environ.get("ODO_DRY_RUN"):
        return None   # 试跑不对外发任何东西
    what = _human_what(row, f)
    if f.get("kind") == "doc_export":
        return userauth.send_auth_card(row["open_id"], "需要你授权我导出飞书文档", [
            f"**要导出什么**：{what}\n**为什么导出**：{row['reason']}",
            "授权后我用你的身份把这份导出成文件，你没权限的我也导不出，文件只发给你。"
            "在**电脑上**点下面的按钮，飞书页面里点同意就行",
        ], row["identity"], row["flow"], scope=DOCS_SCOPES)
    return userauth.send_auth_card(row["open_id"], "需要你授权我查一下飞书文档", [
        f"**要找什么**：{what}\n**为什么找**：{row['reason']}",
        "授权后我用你的身份搜云文档、知识库和表格，你没权限的我也看不到，结果只发给你。"
        "在**电脑上**点下面的按钮，飞书页面里点同意就行",
    ], row["identity"], row["flow"], scope=DOCS_SCOPES)


# ---------------- 本人授权不可能时：协作者核对后用应用身份只读 ----------------
# 外部群里的人（别的企业）飞书上认不出，Odo 用不了他的身份、授权卡他也点不成。只读一份点名的文档时，
# 他本人或他所在的群本来就是这份文档的协作者，Odo 用应用身份读出来给他，不多给他任何东西；不是协作者就不读，说清怎么办。
# 搜索（knowledge）、下载云盘原文件、附件不走这条路；公司里没授权的同事搜资料另走 _app_search，外部的人连标题也不给。
APP_READ_KINDS = ("knowledge_read", "doc_export")
PERM_TYPES = {"doc": "docx", "docx": "docx", "sheet": "sheet", "bitable": "bitable", "file": "file"}
MAX_COLLAB_CHATS = 5


class NotCollaborator(Exception):
    """认不出的人、也不是这份文档的协作者：不读，msg 写清可行的路"""


def _app_doc(f):
    """(类型, 对象令牌, 标题)：知识库节点用应用身份换成底下的文档"""
    kind, tok, title = f.get("type"), f.get("token"), f.get("title")
    if kind == "wiki":
        try:
            node = client().get("/wiki/v2/spaces/get_node", "知识库节点换文档", token=tok).get("node") or {}
        except FeishuError:
            node = {}
        if not node.get("obj_token"):
            raise NotCollaborator("Odo 打不开这个知识库节点")
        kind, tok, title = node.get("obj_type"), node["obj_token"], title or node.get("title")
    return {"docx": "doc"}.get(kind, kind), tok, title


def _in_chat(chat_id, open_id):
    page = None
    for _ in range(10):
        d = client().get(f"/im/v1/chats/{chat_id}/members", "看群成员", member_id_type="open_id", page_size=100,
                         **({"page_token": page} if page else {}))
        if any(m.get("member_id") == open_id for m in d.get("items") or []):
            return True
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            return False
    return False


def _collaborator(open_id, kind, tok):
    """他本人，或他所在的群，是不是这份文档的协作者。返回说明（如「本人是协作者」「群「…」是协作者」）；不是抛 NotCollaborator"""
    ptype = PERM_TYPES.get(kind)
    if not ptype:
        raise NotCollaborator(f"{kind} 这类文档核对不了协作者")
    try:
        items = client().get(f"/drive/v1/permissions/{tok}/members", "看文档协作者", type=ptype, fields="*").get("items") or []
    except FeishuError:
        raise NotCollaborator("Odo 看不到这份文档的协作者（文档没分享给 Odo，也没分享给 Odo 在的群）")
    owner = next((m.get("name") for m in items if m.get("type") == "user" and m.get("perm") == "full_access" and m.get("name")), None)
    if any(m.get("type") == "user" and m.get("member_id") == open_id for m in items):
        return "本人是这份文档的协作者", owner
    for m in [m for m in items if m.get("type") == "chat" and (m.get("member_id") or "").startswith("oc_")][:MAX_COLLAB_CHATS]:
        try:
            if _in_chat(m["member_id"], open_id):
                return f"他在的群「{m.get('name') or m['member_id']}」是这份文档的协作者", owner
        except FeishuError:
            continue
    tail = f"请文档所有者（{owner}）" if owner else "请文档所有者"
    raise NotCollaborator(f"他本人和他在的群都不是这份文档的协作者：{tail}把他或这个群加为协作者（阅读即可），"
                          "或请他把要看的内容导出后发过来")


def _app_read(row, f):
    """认不出的人点名读一份文档：核对协作者，过了就返回 (应用令牌, 改成直接指向文档的 f, 说明)"""
    kind, tok, title = _app_doc(f)
    why, _ = _collaborator(row["open_id"], kind, tok)
    g = dict(f, type=kind, token=tok, title=title)
    return client().token(), g, (f"飞书上认不出提问人（外部企业的人或不在 Odo 通讯录范围），用不了他的身份；{why}，"
                                 "改用 Odo 应用身份只读，没有写任何东西")


def _finish_app(qid, row, f):
    userauth._finish(qid, status="running", finished_at=None)
    try:
        result, count = _app_search(row, f)
    except FeishuError as e:
        userauth._finish(qid, status="failed", error=e.msg or str(e))
        return
    userauth._finish(qid, status="done", result=json.dumps(result, ensure_ascii=False), result_count=count, error=None)


def run(qid):
    row = userauth._row(qid)
    f = json.loads(row["filters"] or "{}")
    token = userauth.valid_token(row["open_id"])
    need = KIND_SCOPES.get(f.get("kind"), DOCS_READ_SCOPES)
    if token and not userauth.scopes_ok(row["open_id"], need):
        token = None   # 只授过查消息 / 写表：文档权限要重新授权（飞书的授权是累积的，之前的不会丢）
    as_app = None
    if not token and userauth.unknown_person(row["open_id"]):
        if f.get("kind") not in APP_READ_KINDS:
            userauth._finish(qid, status="not_applicable", error=userauth.AUTH_IMPOSSIBLE_MSG)
            return
        try:
            token, f, as_app = _app_read(row, f)
        except NotCollaborator as e:
            userauth._finish(qid, status="not_applicable",
                             error=f"飞书上认不出提问人（外部企业的人或不在 Odo 通讯录范围），Odo 用不了他的身份、"
                                   f"授权卡他也点不成，别让他点授权、也别借别人的权限：{e}")
            return
    # 没授权的搜资料：先用应用身份搜。问过他、他要授权的（ask_auth），或早先已经给他发过卡的，照旧等授权
    app_ok = f.get("kind") == "knowledge" and not f.get("ask_auth") and not row["auth_message_id"]
    if not token and app_ok and _is_colleague(row["open_id"]):
        return _finish_app(qid, row, f)
    if not token:
        try:
            mid = _auth_card(row, f)
        except userauth.AuthImpossible as e:
            userauth._finish(qid, status="not_applicable", error=e.msg or str(e))
            return
        userauth._finish(qid, status="waiting_auth", auth_message_id=mid, finished_at=None)
        return
    userauth._finish(qid, status="running", finished_at=None)
    try:
        do = {"knowledge": _do_search, "knowledge_media": _do_media, "drive_file": _do_drive_file,
              "doc_export": _do_export}.get(f.get("kind"), _do_read)
        result, count = do(token, row, f)
        if as_app:
            result = dict(result, read_as="app", note=as_app if not result.get("note") else f"{as_app}；{result['note']}")
    except FeishuError as e:
        if not as_app and (e.code in userauth.TOKEN_INVALID or (e.code in SCOPE_MISSING and f.get("kind") in KIND_SCOPES)):
            if e.code in userauth.TOKEN_INVALID:
                userauth.drop_token(row["open_id"])
                if app_ok and _is_colleague(row["open_id"]):
                    return _finish_app(qid, row, f)   # 令牌失效等于没授权：先用应用身份搜，不直接发卡
            mid = _auth_card(row, f)
            userauth._finish(qid, status="waiting_auth", auth_message_id=mid, finished_at=None, error=str(e))
            return
        userauth._finish(qid, status="failed", error=e.msg or str(e))
        return
    userauth._finish(qid, status="done", result=json.dumps(result, ensure_ascii=False), result_count=count, error=None)


def _create(open_id, query, filters, reason, flow, identity, requested_by):
    if not (open_id or "").startswith("ou_"):
        raise ValueError("open_id 应以 ou_ 开头")
    if not reason:
        raise ValueError("要写清楚为什么找（reason），会写在授权卡片里")
    if not identity:
        raise ValueError("要写明这次 Odo 的身份（identity）")
    filters["auto_send"] = False   # 结果由流程写成回答，不发「查到 N 条」卡片
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, requested_by, identity, status, created_at)
           VALUES(?,?,?,?,?,?,?, 'pending', ?)""",
        (open_id, query or "", json.dumps(filters, ensure_ascii=False), reason, flow, requested_by, identity, store.now()))
    store.db().commit()
    qid = cur.lastrowid
    with userauth._run_lock:
        run(qid)
    return userauth.get_query(qid)


def search(open_id, queries, reason, flow, identity, requested_by=None, limit=8, messages=True, exclude=None,
           message_limit=5, ask_auth=False):
    """以 open_id 本人的身份搜资料；他没授权就用 Odo 应用身份搜、只给标题和链接，ask_auth 才发授权卡。queries 可以是一个词或几个词（产品名、SKU、型号分开搜再合并）。"""
    queries = [q.strip() for q in ([queries] if isinstance(queries, str) else queries) if q and q.strip()]
    if not queries:
        raise ValueError("要给至少一个关键词（--query）")
    f = {"kind": "knowledge", "queries": queries, "limit": limit, "messages": messages,
         "exclude": list(exclude or []), "message_limit": message_limit}
    if ask_auth:
        f["ask_auth"] = True
    return _create(open_id, " / ".join(queries), f, reason, flow, identity, requested_by)


def read(open_id, reason, flow, identity, url=None, type=None, token=None, sheet=None, keyword=None,
         requested_by=None, max_chars=DEFAULT_CHARS, title=None):
    """以 open_id 本人的身份读一份文档 / 表格。url 和 (type, token) 二选一；表格给 keyword 只取命中的行；
    知识库里的表格给 url 和 title（表名）。"""
    if url:
        p = parse_url(url)
        type, token, sheet = type or p["type"], token or p["token"], sheet or p["sheet"]
    if type == "file":
        raise ValueError("这是云盘里上传的原文件（xlsx / pdf…），不是在线表格：改用 "
                         "python3 -m odo drive-file --user … --url 这个链接 --reason … --flow … --identity …")
    if not token or type not in ("doc", "wiki", "sheet", "bitable"):
        raise ValueError("要给 --url，或者 --type doc|sheet 加 --token")
    from . import chattodo
    who = chattodo.sheet_owner(token)
    if who:   # 通用读表会把整页正文存进查询记录，私有聊天待办表不能这么读
        raise ValueError(f"这是 {who} 的私有聊天待办表，通用读表会把正文存进查询记录：改用 "
                         f"python3 -m odo chat-todo --user {who} --read --day YYYY-MM-DD")
    f = {"kind": "knowledge_read", "url": url, "type": type, "token": token, "sheet": sheet, "keyword": keyword,
         "max_chars": max_chars, "title": (title or "").strip() or None}
    return _create(open_id, keyword or url or token, f, reason, flow, identity, requested_by)


def media(open_id, media, reason, flow, identity, url=None, type=None, token=None, requested_by=None):
    """以 open_id 本人的身份在一份文档里找点名的视频 / 附件（docmedia.py 下载前核对）。media 是附件 token 或文件名。"""
    if url:
        p = parse_url(url)
        type, token = type or p["type"], token or p["token"]
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token) or type not in ("doc", "wiki"):
        raise ValueError("要给文档的 --url，或者 --type doc|wiki 加 --token")
    if not media:
        raise ValueError("要写下载哪个附件（--media）")
    f = {"kind": "knowledge_media", "url": url, "type": type, "token": token, "media": media}
    return _create(open_id, media, f, reason, flow, identity, requested_by)


def drive_file(open_id, reason, flow, identity, url=None, token=None, requested_by=None):
    """以 open_id 本人的身份核对一个云盘原文件（…/file/<token>，drivefile.py 下载前用）。"""
    if url:
        p = parse_url(url)
        if p["type"] != "file":
            raise ValueError("这不是云盘文件链接（…/file/…）：在线文档、表格用 knowledge-read")
        token = token or p["token"]
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise ValueError("要给云盘文件的 --url（…/file/…），或者 --token")
    f = {"kind": "drive_file", "url": url, "type": "file", "token": token}
    return _create(open_id, url or token, f, reason, flow, identity, requested_by)


def doc_export(open_id, reason, flow, identity, url=None, type=None, token=None, fmt=None, sheet=None, title=None,
               requested_by=None):
    """以 open_id 本人的身份把一份在线文档 / 表格 / 多维表导出成文件（docexport.py 下载前用）。"""
    if url:
        p = parse_url(url)
        type, token, sheet = type or p["type"], token or p["token"], sheet or (p["sheet"] if (fmt or "").lower() == "csv" else None)
    if type == "file":
        raise ValueError("这是云盘里上传的原文件，不用导出：改用 python3 -m odo drive-file --user … --url 这个链接 …")
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token) or type not in ("doc", "docx", "sheet", "bitable", "wiki"):
        raise ValueError("要给在线文档 / 表格 / 多维表 / 知识库的 --url，或者 --type 加 --token")
    f = {"kind": "doc_export", "url": url, "type": type, "token": token, "format": (fmt or "").lower() or None,
         "sheet": sheet, "title": (title or "").strip() or None}
    return _create(open_id, url or token, f, reason, flow, identity, requested_by)


def resume(open_id):
    """授权完成后，把这个人等着授权的找资料接着跑完。"""
    rows = store.db().execute(
        "SELECT id, filters FROM user_queries WHERE open_id=? AND status='waiting_auth' ORDER BY id", (open_id,)).fetchall()
    ids = [r["id"] for r in rows if is_knowledge(r["filters"])]
    with userauth._run_lock:
        for qid in ids:
            try:
                run(qid)
            except Exception as e:
                userauth._finish(qid, status="failed", error=str(e))


def is_knowledge(filters_json):
    try:
        return (json.loads(filters_json or "{}") or {}).get("kind") in KINDS
    except ValueError:
        return False
