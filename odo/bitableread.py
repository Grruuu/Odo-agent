"""以用户本人身份只读查询飞书多维表格（主人 11-30：把 Codex 频繁 ssh 服务端进容器 import valid_token 读表的做法收口成正式只读命令）。

    python3 -m odo bitable-read --app JN4W… --table tbl… [--user ou_…] [--view vew…]
                                [--record recA --record recB] [--keyword "关键词"]
                                [--fields "姓名,运单号"] [--limit 50] [--schema] [--with-creator]
    python3 -m odo bitable-read --url "https://….feishu.cn/base/JN4W…?table=tbl…&view=vew…" --where "负责人=小禾" --where "单号~BX-"
    python3 -m odo bitable-read --url "https://….feishu.cn/wiki/Ab12…?table=tbl…" --title "表名写全" …   # 知识库里的表

--url 直接贴浏览器里的表链接。
--with-creator 每行多带「创建人」「创建时间」（北京时间）：飞书自己记的谁录的这一行，表里没有这一列也有。
--where 按字段筛：「字段=值」整格相等（人员字段比姓名），「字段~值」包含；几条同时满足。

规矩：
- 只读，不改表。读不了只是因为缺授权（没授权 / 令牌失效，或飞书报 99991679：多半是 11-27 前授权、少了「查询记录」
  base:record:retrieve）时，飞书非要本人授权，就走 send_auth_card 给本人发一张统一授权卡（发过他没点就不再发），
  报错里写明「已发授权卡」，调用方等他点完再读。
- --user 不写默认用 FEISHU_OWNER_OPEN_ID。
"""
import json
import os
import re
from datetime import datetime
from urllib.parse import parse_qs, urlparse

from .config import BITABLE_RW_SCOPES, BITABLE_SCOPES
from .feishu import FeishuError
from .userauth import CN, AuthCardSkipped, _ureq, send_auth_card, valid_token
from .userbitable import _path, batch_get, list_fields, shortcut_fields
from . import identity

SCOPE_MISSING = 99991679
FIELD_NOT_FOUND = 1254045         # FieldNameNotFound：--fields / --where 里的字段名表里没有
READ_SCOPES = " ".join(sorted(set(BITABLE_SCOPES.split()) | set(BITABLE_RW_SCOPES.split())))
CARD_TITLE = "需要你授权我查一下多维表格"
CARD_LINES = ["这件事要用你的身份读多维表格，飞书要你本人点一下授权。"
              "授权后我用你的身份查，你没权限的我也看不到，查到的只给你看。在**电脑上**点下面的按钮，飞书页面里点同意就行"]
# 授权过、只缺「查询记录」：对方会以为「不是授过了吗」，卡片和给 Codex 的报错都要说清为什么又要点
RETRIEVE_CARD_LINES = ["你之前授过权，但那时还没有「查询记录」这一项：按条件把整张表筛一遍（比如找出「需发货」的行）飞书不让读，"
                       "直接读某一行不受影响。点一次补上，以后筛表都不用再点。"
                       "查到的只给你看，在**电脑上**点下面的按钮，飞书页面里点同意就行"]
RETRIEVE_WHY = "的授权缺查表要的权限（base:record:retrieve）"
RETRIEVE_HINT = ("。跟他这样说：之前授权时还没有「查询记录」这一项，按条件筛整张表要补这一项，点一下就好；"
                 "直接读某一行不需要，所以上次能读。别说成「我能直接读」又「要你点」")


class BitableReadError(RuntimeError):
    pass


def _token_for(open_id):
    oid = (open_id or os.environ.get("FEISHU_OWNER_OPEN_ID") or "").strip()
    if not oid:
        raise BitableReadError("缺 --user（也没配 FEISHU_OWNER_OPEN_ID）")
    tok = valid_token(oid)
    if not tok:
        raise ask_auth(oid, "还没授权 Odo 或令牌已失效")
    return oid, tok


def _val_text(v):
    """字段值压成用于关键词搜索的纯文本"""
    if v is None:
        return ""
    if isinstance(v, (str, int, float, bool)):
        return str(v)
    if isinstance(v, dict):
        if isinstance(v.get("value"), list):   # 公式 / 查找引用：{"type": 2, "value": [54763]}；以前压成空，筛不到、盯格子也看不出变（12-21）
            return _val_text(v["value"])
        return " ".join(str(v.get(k) or "") for k in ("text", "name", "en_name", "link", "id") if v.get(k))
    if isinstance(v, list):
        return " ".join(_val_text(x) for x in v)
    return str(v)


def parse_where(specs):
    """["运营=Ben", "单号~FH-"] → [(字段, "=" 或 "~", 值)]"""
    out = []
    for x in specs or []:
        m = re.fullmatch(r"\s*([^=~]+?)\s*([=~])\s*(.*?)\s*", x or "")
        if not m or not m.group(3):
            raise BitableReadError(f"--where 写成 字段=值 或 字段~值（现在是 {x}）")
        out.append((m.group(1), m.group(2), m.group(3)))
    return out


def _cell_texts(v):
    """一格里能拿来比的字：整格文本，外加每个人员 / 选项 / 链接各自的名字"""
    if isinstance(v, list):
        out = {"".join(_val_text(x) for x in v).strip()}
        for x in v:
            out |= _cell_texts(x)
        return out
    if isinstance(v, dict):
        return {_val_text(v).strip(), *(str(v.get(k)).strip() for k in ("text", "name", "en_name") if v.get(k))}
    return {_val_text(v).strip()}


def matches(fields, where):
    for name, op, want in where:
        texts = {t.lower() for t in _cell_texts(fields.get(name)) if t}
        w = want.lower()
        if op == "=" and w not in texts:
            return False
        if op == "~" and not any(w in t for t in texts):
            return False
    return True


def resolve_url(open_id, url, title=None):
    """表链接 → (app, table, view)。知识库链接要 --title 表名写全：按名字搜、链接对得上才算（不为换令牌多要 wiki 权限）"""
    from . import knowledge
    try:
        p = knowledge.parse_url(url)
    except ValueError as e:
        raise BitableReadError(str(e))
    q = parse_qs(urlparse(url).query)
    table, view = (q.get("table") or [None])[0], (q.get("view") or [None])[0]
    app = p["token"]
    if p["type"] == "wiki":
        if not title:
            raise BitableReadError("知识库里的多维表格要加 --title 表名（写全），我按名字搜到链接对得上的那份再读")
        _, tok = _token_for(open_id)
        kind, app = knowledge._wiki_target(tok, p["token"], title)
        if kind != "bitable":
            raise BitableReadError(f"这个知识库节点是 {kind}，不是多维表格；电子表格用 knowledge-read")
    elif p["type"] != "bitable":
        raise BitableReadError(f"这是 {p['type']} 链接，不是多维表格；电子表格 / 文档用 knowledge-read")
    if not table:
        # 只有一张数据表就直接读；几张就列出来让调用方挑（搜到的链接常不带 table=）
        tables = list_tables(open_id, app)
        if len(tables) == 1:
            return app, tables[0]["table_id"], view
        names = "；".join(f"{t.get('name')}（--table {t.get('table_id')}）" for t in tables)
        raise BitableReadError(f"链接里没有 table=…，这份有 {len(tables)} 张数据表：{names or '读不到表列表'}。用 --app {app} --table … 指定一张")
    return app, table, view


def list_tables(open_id, app):
    _, tok = _token_for(open_id)
    out, params = [], {"page_size": 100}
    while True:
        d = _ureq(tok, "GET", f"/bitable/v1/apps/{app}/tables", "以用户身份读数据表列表", params=params)
        out += [{"table_id": t.get("table_id"), "name": t.get("name")} for t in d.get("items") or []]
        if not d.get("has_more") or not d.get("page_token"):
            return out
        params["page_token"] = d["page_token"]


def read_schema(open_id, app, table):
    _, tok = _token_for(open_id)
    fields = list_fields(tok, app, table)
    out = []
    for f in fields:
        item = {"field_id": f.get("field_id"), "name": f.get("field_name"), "type": f.get("type")}
        opts = ((f.get("property") or {}).get("options") or [])
        if opts:
            item["options"] = [o.get("name") for o in opts if o.get("name")]
        if f.get("is_extend"):
            item["字段捷径带出"] = True
        out.append(item)
    res = {"app": app, "table": table, "count": len(out), "fields": out}
    ext, src = shortcut_fields(fields)
    if ext:
        res["读不到的列"] = _unreadable(ext, src)
    return res


def _unreadable(ext, src):
    by = f"「{'、'.join(src)}」" if src else ""
    return (f"{'、'.join(ext)}：表里的字段捷径{by}带出来的，接口读不到也写不进，返回里没有不代表格子是空的，按它筛也筛不出来；"
            "要数看引用它的公式列，或请本人在表里看")


def unreadable_note(open_id, app, table, names=None):
    """这次读的列里有字段捷径带出来的就说一声（12-21：读不到被当成了没写成）。names 不给就是整行都读。
    只是提醒，字段结构读不了不耽误读表。"""
    try:
        _, tok = _token_for(open_id)
        ext, src = shortcut_fields(list_fields(tok, app, table))
    except (FeishuError, BitableReadError):
        return None
    ext = [f for f in ext if not names or f in names]
    return _unreadable(ext, src) if ext else None


def _creator(rec):
    """飞书自己记的谁在什么时候录的这一行；没返回就是 None，不拿负责人顶替"""
    by, ms = rec.get("created_by") or {}, rec.get("created_time")
    return {"创建人": {"name": by.get("name") or by.get("en_name"), "open_id": by.get("id")} if by.get("id") else None,
            "创建时间": datetime.fromtimestamp(ms / 1000, CN).strftime("%Y-%m-%d %H:%M:%S") if ms else None}


def read_records(open_id, app, table, view_id=None, record_ids=None, keyword=None, field_names=None, limit=50, where=None,
                 with_creator=False):
    _, tok = _token_for(open_id)
    want_fields = [x.strip() for x in (field_names or []) if x.strip()]
    where = where or []
    # 只要部分字段时，筛选用到的字段也得读回来才比得了，比完再去掉
    read_fields = list(dict.fromkeys(want_fields + [w[0] for w in where])) if want_fields else []
    if record_ids:
        meta = {}
        got, absent, forbidden = batch_get(tok, app, table, list(record_ids), **({"meta": meta} if with_creator else {}))
        recs = []
        for rid in record_ids:
            if rid in got:
                f = got[rid]
                if want_fields:
                    f = {k: v for k, v in f.items() if k in want_fields}
                recs.append({"record_id": rid, **(_creator(meta.get(rid) or {}) if with_creator else {}), "fields": f})
        return {"app": app, "table": table, "count": len(recs), "records": recs, "absent": absent, "forbidden": forbidden}

    kw = (keyword or "").strip().lower()
    filtering = bool(kw or where)
    out, page_token = [], None
    scanned = 0
    max_scan = max(limit * 10, 2000) if filtering else limit
    while len(out) < limit and scanned < max_scan:
        body = {"page_size": min(500, max(limit, 100) if filtering else max(limit - len(out), 1))}
        if with_creator:
            body["automatic_fields"] = True
        if view_id:
            body["view_id"] = view_id
        if read_fields:
            body["field_names"] = read_fields
        params = {"user_id_type": "open_id"}
        if page_token:
            params["page_token"] = page_token
        d = _ureq(tok, "POST", _path(app, table, "/records/search"), "以用户身份读多维表格", params=params, json=body)
        items = d.get("items") or []
        scanned += len(items)
        for it in items:
            fields = it.get("fields") or {}
            if kw:
                blob = " ".join(_val_text(v) for v in fields.values()).lower()
                if kw not in blob:
                    continue
            if where and not matches(fields, where):
                continue
            if want_fields:
                fields = {k: v for k, v in fields.items() if k in want_fields}
            out.append({"record_id": it.get("record_id"), **(_creator(it) if with_creator else {}), "fields": fields})
            if len(out) >= limit:
                break
        if not d.get("has_more") or not d.get("page_token"):
            break
        page_token = d["page_token"]
    res = {"app": app, "table": table, "count": len(out), "scanned": scanned, "records": out}
    if filtering and scanned >= max_scan and len(out) < limit:
        res["注意"] = f"只翻了前 {scanned} 行；更多的加 --view 或换更准的条件"
    return res


def ask_auth(open_id, why=RETRIEVE_WHY):
    """读不了只是因为缺授权：给本人发统一授权卡，返回给调用方看的报错"""
    retrieve = why == RETRIEVE_WHY
    lines = RETRIEVE_CARD_LINES if retrieve else CARD_LINES
    oid = (open_id or os.environ.get("FEISHU_OWNER_OPEN_ID") or "").strip()
    if os.environ.get("ODO_DRY_RUN"):
        return BitableReadError(f"用户 {oid} {why}（试跑，没发授权卡）")
    try:
        mid = send_auth_card(oid, CARD_TITLE, lines, identity.FOOT, "odo.bitable-read", scope=READ_SCOPES)
    except AuthCardSkipped:
        return BitableReadError(f"用户 {oid} {why}；定时任务不发授权卡，这张表跳过，别为这个找他")
    except Exception as e:
        return BitableReadError(f"用户 {oid} {why}，发授权卡也失败了：{str(e)[:200]}")
    if mid is None:
        return BitableReadError(f"用户 {oid} 刚授权过、权限已够，稍等一分钟再读一次")
    return BitableReadError(f"用户 {oid} {why}，已给他发了授权卡；"
                            "跟他说点一下授权卡，点完再读，别让他绕路（要单条链接、截图、自己去查）"
                            + (RETRIEVE_HINT if retrieve else ""))


def main(args):
    try:
        return _main(args)
    except FeishuError as e:
        if e.code == SCOPE_MISSING:
            raise ask_auth(getattr(args, "user", None)) from e
        if e.code == FIELD_NOT_FOUND:
            raise _field_hint(args) from e
        raise


def _field_hint(args):
    """字段名对不上：把这张表有的字段名列出来，下一次就能写对"""
    asked = [x.strip() for x in (getattr(args, "fields", None) or "").split(",") if x.strip()]
    try:
        asked += [f.strip() for f, _, _ in parse_where(getattr(args, "where", None))]
        names = [f["name"] for f in read_schema(args.user, args.app, args.table)["fields"] if f.get("name")]
    except Exception:
        return BitableReadError("表里没有你写的字段名（要一字不差）：先加 --schema 看这张表有哪些字段")
    bad = [x for x in dict.fromkeys(asked) if x not in names]
    return BitableReadError((f"表里没有这个字段：{'、'.join(bad)}。" if bad else "有字段名对不上。")
                            + f"字段名要一字不差，这张表有：{'、'.join(names[:120])}")


def _main(args):
    app, table, view = getattr(args, "app", None), getattr(args, "table", None), getattr(args, "view", None)
    if getattr(args, "url", None):
        app2, table2, view2 = resolve_url(args.user, args.url, getattr(args, "title", None))
        app, table, view = app or app2, table or table2, view or view2
    if not app or not table:
        raise BitableReadError("要给 --url 表链接，或者 --app 和 --table")
    args.app, args.table, args.view = app, table, view
    where = parse_where(getattr(args, "where", None))
    if getattr(args, "record", None) and where:
        raise BitableReadError("--record 已经是精确读了，别再加 --where")
    if getattr(args, "schema", False):
        res = read_schema(args.user, args.app, args.table)
    else:
        fields = [x.strip() for x in (args.fields or "").split(",") if x.strip()] if getattr(args, "fields", None) else None
        res = read_records(
            args.user, args.app, args.table,
            view_id=getattr(args, "view", None),
            record_ids=getattr(args, "record", None) or None,
            keyword=getattr(args, "keyword", None),
            field_names=fields,
            limit=int(getattr(args, "limit", 50) or 50),
            where=where,
            with_creator=getattr(args, "with_creator", False),
        )
        note = unreadable_note(args.user, args.app, args.table, fields and fields + [w[0] for w in where])
        if note:
            res["读不到的列"] = note
    return json.dumps(res, ensure_ascii=False, indent=1)
