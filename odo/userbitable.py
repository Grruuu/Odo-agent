"""按需授权，以用户本人身份写飞书多维表格。

按他自己对表的权限写，修改记录显示的是本人，不用把 Odo 加进表里。

    from odo.userbitable import user_bitable_update, wait_write
    r = user_bitable_update("ou_xxx", "JN4W…", "tbl2…",
                            [{"record_id": "recA", "fields": {"订单号": "BX-1024"}, "label": "小禾"}],
                            reason="补订单号，方便对账", flow="crm.order_backfill",
                            identity="<签名>",
                            notice="改运单号会触发表里的自动化：发货时间改成当天、需发货改成已发货")
    # 没有令牌 / 缺权限：先发授权卡片，r["status"] == "waiting_auth"，授权后自动接着跑
    # 有：读回这几行当前的值，发确认卡片，r["status"] == "waiting_confirm"
    # 本人点「确认写入」后：用他的令牌 batch_update，等 settle 秒再读回核对，结果卡片发给本人
    r = wait_write(r["id"], timeout=3600)   # status: done / partial / failed / cancelled / denied

    # 加新行（开发 11-30）：本人确认后才加，unique 是查重字段，表里已有同名的不加
    user_bitable_add("ou_xxx", "JN4W…", "tbl2…", [{"fields": {"姓名": "新客户"}}], unique=["姓名", "E-mail"], …同上)

    # 先加普通列再填：updates 写成 {"new_fields": [{"name": "播放数（采集）", "type": "数字"}], "updates": […同上]}
    # 列由 Odo 应用加（本人和 Odo 都要能编辑这份表），值用本人身份填；这些列只填空格，一律发确认卡

    # 一格几个选项拆成几行：原行留第一个，其余每个加一行，其他列照原行
    user_bitable_split("ou_xxx", "JN4W…", "tbl2…", ["recA", "recB"], field="SPU", …同上)

规矩：确认卡片只认本人点；写之前再读一次，确认后被别人改过的行不动；写完读回核对，
其它字段也变了（多半是表里的自动化）写进结果卡片；每次以谁的身份改了什么都记在 user_writes。
"""
import json
import re
import threading
import time
from datetime import datetime

from . import confirmtitle, store
from .config import BITABLE_DELETE_SCOPES, BITABLE_RW_SCOPES, BITABLE_SCOPES
from .feishu import FeishuError, client
from .send import send_card
from .userauth import CN, TOKEN_INVALID, OwnerAuthMissing, _ureq, drop_token, scopes_ok, send_auth_card, token_scopes, valid_token

SCOPE_MISSING = {99991679}            # 用户令牌缺权限：重新授权
NO_PERMISSION = {91403, 1254302}      # 本人对这张表没有权限
READ_CHUNK = 100                      # batch_get 一次最多 100 条
WRITE_CHUNK = 500                     # batch_update 一次最多 1000 条
INLINE_ROWS = 10                      # 不超过这么多行时卡片里逐行列出，否则给摘要
MAX_ADD = 100                         # 一次最多加这么多行（原来 10 行一张）
ASKED_ROWS = 30                       # 她一句话让补的，加起来不超过这么多行才直接写；再多先发一张卡看范围（范围常会改）
MAX_NEW_FIELDS = 20                   # 一次最多加这么多列
# 能替同事加的列：只有普通列。数字的小数位看要填的值，见 _norm_new_fields
NEW_FIELD_TYPES = {"文本": (1, None), "数字": (2, {"formatter": "0"}), "日期": (5, {"date_formatter": "yyyy/MM/dd"}),
                   "日期时间": (5, {"date_formatter": "yyyy-MM-dd HH:mm"}), "链接": (15, None)}
PANEL_ROWS = 300                      # 折叠清单最多列这么多行
READONLY_TYPES = {19: "查找引用", 20: "公式", 1001: "创建时间", 1002: "修改时间", 1003: "创建人",
                  1004: "修改人", 1005: "自动编号"}
SHORTCUT_TYPE = 25                    # 字段捷径本身那一列（接口里 ui_type 是 Object）
BUTTON_TYPE = 3001                    # 按钮列：没有内容
AUTO_CHANGING = {1002, 1004}          # 修改时间 / 修改人：每次写都会变，不算联动
ADD_TYPES = {1, 2, 3, 4, 5, 7, 11, 13, 15}   # 加行时能填的字段：文本、数字、单选、多选、日期、复选框、人员、电话、链接
ADD_SCOPES = " ".join(sorted(set(BITABLE_SCOPES.split()) | set(BITABLE_RW_SCOPES.split())))
DELETE_SCOPES = " ".join(sorted(set(BITABLE_SCOPES.split()) | set(BITABLE_DELETE_SCOPES.split())))
FINAL = ("done", "partial", "failed", "cancelled", "denied")
CONFIRM, CANCEL = "confirm", "cancel"
_run_lock = threading.RLock()


class WriteError(RuntimeError):
    """hint：只给调用方（Codex）看的补充，记进 error，不写进给本人的卡片"""
    def __init__(self, msg, hint=""):
        super().__init__(msg)
        self.hint = hint


# ---------------- 权限 ----------------
def needed_scopes():
    return set(BITABLE_SCOPES.split()) - {"offline_access"}


def has_scopes(open_id):
    granted = token_scopes(open_id)
    if granted is None:          # 飞书没返回 scope：先用着，缺权限时接口会报 99991679
        return True
    return "bitable:app" in granted or needed_scopes() <= granted


# ---------------- 多维表格接口（用户身份） ----------------
def _path(app, table, tail=""):
    return f"/bitable/v1/apps/{app}/tables/{table}{tail}"


def list_fields(token, app, table):
    out, params = [], {"page_size": 100}
    while True:
        d = _ureq(token, "GET", _path(app, table, "/fields"), "以用户身份读字段", params=params)
        out += d.get("items") or []
        if not d.get("has_more") or not d.get("page_token"):
            return out
        params["page_token"] = d["page_token"]


def shortcut_fields(fields):
    """字段捷径（例如「社媒全量数据获取」）带出来的列，is_extend=true。类型看着是普通文本 / 日期，但接口写了回成功、值不落表，
    读记录也不返回（写不进，同一张表有数的行也读不到）。返回 (这些列名, 捷径列名)。"""
    return ([f["field_name"] for f in fields if f.get("is_extend")],
            [f["field_name"] for f in fields if f.get("type") == SHORTCUT_TYPE])


def _check_shortcut(fields, names):
    """要写的列里有字段捷径带出来的就停下：写了也不落表，别让本人白点一张确认卡"""
    ext, src = shortcut_fields(fields.values())
    bad = [f for f in names if f in ext]
    if bad:
        by = f"「{'、'.join(src)}」" if src else ""
        raise WriteError(f"这些列是表里的字段捷径{by}自动带出来的，接口写不进去：{'、'.join(bad)}",
                         hint="重发也写不进。普通列去掉这几列后可以照常写；这几列只能在表里让字段捷径自己更新，"
                              "或者另加普通列来填：bitable-update 的文件里带 new_fields（列名别跟这几列重），他点一次确认卡就行")


def batch_get(token, app, table, record_ids, meta=None):
    """返回 ({record_id: fields}, absent, forbidden)。meta 给个 dict 就连创建人、创建时间一起要，放进 meta[record_id]。"""
    got, absent, forbidden = {}, [], []
    for i in range(0, len(record_ids), READ_CHUNK):
        d = _ureq(token, "POST", _path(app, table, "/records/batch_get"), "以用户身份读记录",
                  json={"record_ids": record_ids[i:i + READ_CHUNK], "user_id_type": "open_id",
                        **({"automatic_fields": True} if meta is not None else {})})
        for r in d.get("records") or []:
            got[r["record_id"]] = r.get("fields") or {}
            if meta is not None:
                meta[r["record_id"]] = r
        absent += d.get("absent_record_ids") or []
        forbidden += d.get("forbidden_record_ids") or []
    return got, absent, forbidden


def batch_update(token, app, table, records):
    done = []
    for i in range(0, len(records), WRITE_CHUNK):
        d = _ureq(token, "POST", _path(app, table, "/records/batch_update"), "以用户身份改记录",
                  params={"user_id_type": "open_id"}, json={"records": records[i:i + WRITE_CHUNK]})
        done += [r["record_id"] for r in d.get("records") or []]
    return done


def batch_delete(token, app, table, record_ids):
    done = []
    for i in range(0, len(record_ids), WRITE_CHUNK):
        d = _ureq(token, "POST", _path(app, table, "/records/batch_delete"), "以用户身份删记录",
                  json={"records": record_ids[i:i + WRITE_CHUNK]})
        done += [r["record_id"] for r in d.get("records") or [] if r.get("deleted") is not False]
    return done


def search_records(token, app, table, field_names=None, filter=None, page_size=500):
    """按条件查记录（要 base:record:retrieve），翻完所有页，返回 [{record_id, fields}]。
    filter 照飞书 records/search 的写法：{"conjunction": "and", "conditions": [{"field_name": …, "operator": "is", "value": […]}]}"""
    body = {"automatic_fields": False}
    if field_names:
        body["field_names"] = list(field_names)
    if filter:
        body["filter"] = filter
    out, params = [], {"page_size": page_size, "user_id_type": "open_id"}
    while True:
        d = _ureq(token, "POST", _path(app, table, "/records/search"), "以用户身份查记录", params=params, json=body, timeout=60)
        out += [{"record_id": r["record_id"], "fields": r.get("fields") or {}} for r in d.get("items") or []]
        if not d.get("has_more") or not d.get("page_token"):
            return out
        params["page_token"] = d["page_token"]


def batch_create(token, app, table, rows):
    """加行（要 base:record:create），rows 是 fields 字典的列表；返回新记录的 record_id。一次最多 500 行。"""
    done = []
    for i in range(0, len(rows), WRITE_CHUNK):
        d = _ureq(token, "POST", _path(app, table, "/records/batch_create"), "以用户身份加记录",
                  params={"user_id_type": "open_id"}, json={"records": [{"fields": f} for f in rows[i:i + WRITE_CHUNK]]},
                  timeout=60)
        done += [r["record_id"] for r in d.get("records") or []]
    return done


def _table_name(token, app, table):
    """尽量拿到表名；读表列表的权限不一定有，拿不到就用 table_id。"""
    try:
        params = {"page_size": 100}
        while True:
            d = _ureq(token, "GET", f"/bitable/v1/apps/{app}/tables", "读数据表列表", params=params)
            for t in d.get("items") or []:
                if t.get("table_id") == table:
                    return t.get("name")
            if not d.get("has_more") or not d.get("page_token"):
                return None
            params["page_token"] = d["page_token"]
    except FeishuError:
        return None


def is_add(updates):
    """这次是加新行（没有 record_id）还是改已有的行"""
    return bool(updates) and not updates[0].get("record_id")


def is_delete(updates):
    """这次是删行（带 delete=True 标记）"""
    return bool(updates) and bool(updates[0].get("delete"))


def is_split(updates):
    """这次是把一格几个选项拆成几行（带 split=列名）"""
    return bool(updates) and bool(updates[0].get("split"))


# ---------------- 值的显示与比较 ----------------
def plain(v, ftype=None):
    """把多维表格的字段值转成一行文字，用来显示和比较。"""
    if v is None or v == "" or v == []:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        if ftype == 5 and v > 10 ** 11:  # 日期：毫秒时间戳
            # 卡片发给同事，按北京时间显示；本机是太平洋时间，用 localtime 会差 16 小时（主人 11-23）
            return datetime.fromtimestamp(v / 1000, CN).strftime("%Y-%m-%d %H:%M").replace(" 00:00", "")
        return str(int(v)) if float(v).is_integer() else str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        if "value" in v and isinstance(v["value"], list):   # 公式 / 查找引用
            return plain(v["value"], ftype)
        if str(v.get("id") or "").startswith("ou_") and not (v.get("name") or v.get("text")):   # 要写的人员只有 open_id
            u = store.user(v["id"])
            return (u and u["name"]) or v["id"]
        return str(v.get("text") or v.get("name") or v.get("full_address") or v.get("link") or
                   json.dumps(v, ensure_ascii=False))
    if isinstance(v, list):
        if all(isinstance(x, dict) and x.get("type") in ("text", "mention", "url") for x in v):  # 富文本片段
            return "".join(str(x.get("text") or x.get("link") or "") for x in v)
        return "、".join(plain(x, ftype) for x in v)
    return str(v)


def _people(v):
    return sorted(str(x.get("id")) for x in v if isinstance(x, dict)) if isinstance(v, list) else []


def same(a, b, ftype=None):
    # 人员：写的是 [{"id": ou_…}]，读回来带名字头像，按 open_id 比；多选：读回来的顺序不一定一样。
    # 不然负责人写对了，却因为比的是文字，报成「这次没有改成」
    if ftype == 11 and (_people(a) or _people(b)):
        return _people(a) == _people(b)
    if ftype == 4 and all(isinstance(x, list) and all(isinstance(i, str) for i in x) for x in (a or [], b or [])):
        return sorted(a or []) == sorted(b or [])
    pa, pb = plain(a, ftype).strip(), plain(b, ftype).strip()
    if pa == pb:
        return True
    try:
        return float(pa) == float(pb)
    except ValueError:
        return False


def _clip(s, n=40):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def _show(v, ftype=None):
    s = plain(v, ftype)
    return _clip(s) if s else "<font color='grey'>空</font>"


def _diff_show(before, after, ftype=None):
    """确认卡里展示改动：文本字段在分隔符后追加时直接高亮新增内容，避免长文本前后截断成「… → …」。
    只在文本字段且原值 ≥6 字、新增部分以空白或标点隔开时算追加，防止把 10→100、X20→X20A 误判成追加。"""
    pb, pa = plain(before, ftype).strip(), plain(after, ftype).strip()
    if ftype in (None, 1) and len(pb) >= 6 and pa.startswith(pb) and len(pa) > len(pb):
        rest = pa[len(pb):]
        if rest[0] in " \t\r\n;；,，、/":
            added = rest.lstrip(" \t\r\n;；,，、/")
            if added:
                return f"追加 **{_clip(added, 60)}**"
    if len(pb) > 35 and len(pa) > 35:
        k = 0
        lim = min(len(pb), len(pa))
        while k < lim and pb[k] == pa[k]:
            k += 1
        if k >= 20:
            b_tail = _clip(pb[k:].lstrip(), 24) or "（无）"
            a_tail = _clip(pa[k:].lstrip(), 36) or "（空）"
            return f"…{b_tail} → …{a_tail}"
    return f"{_show(before, ftype)} → {_show(after, ftype)}"


# ---------------- 记录 ----------------
def _row(wid):
    return store.db().execute("SELECT * FROM user_writes WHERE id=?", (wid,)).fetchone()


def _set(wid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    store.db().execute(f"UPDATE user_writes SET {cols} WHERE id=?", (*fields.values(), wid))
    store.db().commit()


def _j(v):
    return json.dumps(v, ensure_ascii=False)


def get_write(wid):
    row = _row(wid)
    if not row:
        return None
    out = {k: row[k] for k in ("id", "open_id", "app_token", "table_id", "table_name", "reason", "flow", "status",
                               "row_count", "ok_count", "confirmed_by", "confirmed_at", "created_at", "finished_at",
                               "auth_message_id", "confirm_message_id", "result_message_id", "error")}
    out["plan"] = json.loads(row["plan"]) if row["plan"] else None
    out["result"] = json.loads(row["result"]) if row["result"] else None
    return out


def wait_write(wid, timeout=3600, interval=3):
    end = time.time() + timeout
    while True:
        r = get_write(wid)
        if r is None or r["status"] in FINAL or time.time() >= end:
            return r
        time.sleep(interval)


def writes(limit=200):
    rows = store.db().execute("SELECT id FROM user_writes ORDER BY id DESC LIMIT ?", (limit,))
    return [get_write(r[0]) for r in rows]


# ---------------- 卡片 ----------------
NOTICE_MAX = 120


def check_notice(notice):
    """「注意」只放这次写表的提示。别的进展和问句塞进确认卡，按钮只管写表，问句会被漏掉。"""
    s = (notice or "").strip()
    if not s:
        return None
    why = ("有换行" if "\n" in s or "\r" in s else f"超过 {NOTICE_MAX} 字" if len(s) > NOTICE_MAX
           else "带问句" if re.search(r"[?？]|(?:[^要]不|了没)[～~]", s) else "")
    if why:
        raise ValueError(f"notice {why}：它只写这次写表要注意的一句话（例如会触发哪条自动化）；"
                         "别的进展和要对方回答的问题，用 send-note 另发一条")
    return s


def _notice_md(notice):
    """一行一对颜色标签：飞书的颜色只到第一段为止，跨段的会剩一个落单的 </font>"""
    lines = [x.strip() for x in notice.splitlines() if x.strip()]
    return "\n\n".join(f"<font color='orange'>{'**注意**：' if i == 0 else ''}{x}</font>" for i, x in enumerate(lines))


def _table_desc(row):
    return f"「{row['table_name']}」" if row["table_name"] else f"数据表 `{row['table_id']}`"


def _field_names(updates):
    names = []
    for u in updates:
        for f in u["fields"]:
            if f not in names:
                names.append(f)
    return names


def _change_line(r, single_field):
    parts = []
    for c in r["changes"]:
        arrow = _diff_show(c["before"], c["after"], c.get("type"))
        parts.append(arrow if single_field else f"{c['field']}：{arrow}")
    return f"**{_clip(r['label'], 30)}**　" + "；".join(parts)


def _field_show(c):
    """确认卡里一个字段怎么写：原来是空的直接写新值；改已有的写「旧（灰、删除线）→ 新」；清空标红"""
    b, a = plain(c["before"], c.get("type")).strip(), plain(c["after"], c.get("type")).strip()
    if not b:
        return _clip(a, 60)
    if not a:
        return f"<font color='grey'>~~{_clip(b, 30)}~~</font> → <font color='red'>清空</font>"
    d = _diff_show(c["before"], c["after"], c.get("type"))
    return d if d.startswith("追加") else f"<font color='grey'>~~{_clip(b, 30)}~~</font> → {_clip(a, 40)}"


def _change_block(r):
    """几个字段挤一行、「空 →」满屏。一条记录一块：名字一行，一个字段一行"""
    return "\n".join([f"**{_clip(r['label'], 30)}**"] + [f"<font color='grey'>{c['field']}</font>　{_field_show(c)}" for c in r["changes"]])


def _panel(title, lines):
    shown = lines[:PANEL_ROWS]
    if len(lines) > PANEL_ROWS:
        shown.append(f"<font color='grey'>还有 {len(lines) - PANEL_ROWS} 行没列出</font>")
    return {"tag": "collapsible_panel", "expanded": False,
            "header": {"title": {"tag": "markdown", "content": title},
                       "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
                       "icon_position": "right", "icon_expanded_angle": -180},
            "border": {"color": "grey", "corner_radius": "5px"}, "vertical_spacing": "4px",
            "padding": "8px 8px 8px 8px",
            "elements": [{"tag": "markdown", "content": "\n".join(shown[i:i + 50])}
                         for i in range(0, len(shown), 50)]}


def _summary(rows):
    """按字段数：空 → 有值几行、改已有值几行、清空几行。"""
    stat = {}
    for r in rows:
        for c in r["changes"]:
            s = stat.setdefault(c["field"], [0, 0, 0])
            b, a = plain(c["before"], c.get("type")), plain(c["after"], c.get("type"))
            s[0 if not b else 2 if not a else 1] += 1
    out = []
    for f, (fill, change, clear) in stat.items():
        bits = [f"{n} 行{t}" for n, t in ((fill, "从空填上"), (change, "改已有的值"), (clear, "清空")) if n]
        out.append(f"「{f}」" + "，".join(bits))
    return "\n".join(out)


def _send_auth(row, updates):
    if is_add(updates):
        return send_auth_card(row["open_id"], "需要你授权我往多维表格里加行", [
            f"**加到哪里**：{_table_desc(row)}，{len(updates)} 行\n**为什么加**：{row['reason']}",
            "授权后我先把要加的内容发给你看，你点了确认才会用你的身份加。在**电脑上**点下面的按钮授权就行",
        ], row["identity"], row["flow"], scope=ADD_SCOPES)
    if is_delete(updates):
        return send_auth_card(row["open_id"], "需要你授权我删除多维表格行", [
            f"**删哪里**：{_table_desc(row)}，{len(updates)} 行\n**为什么删**：{row['reason']}",
            "授权后我先把要删的每一行发给你看，你点了确认才会用你的身份删。在**电脑上**点下面的按钮授权就行",
        ], row["identity"], row["flow"], scope=DELETE_SCOPES)
    if is_split(updates):
        return send_auth_card(row["open_id"], "需要你授权我往多维表格里加行", [
            f"**改哪里**：{_table_desc(row)}，把 {len(updates)} 行按「{updates[0]['split']}」拆开\n**为什么改**：{row['reason']}",
            "授权后我先把每行怎么拆发给你看，你点了确认才会用你的身份改。在**电脑上**点下面的按钮授权就行",
        ], row["identity"], row["flow"], scope=ADD_SCOPES)
    fields = "、".join(_field_names(updates))
    return send_auth_card(row["open_id"], "需要你授权我改一下多维表格", [
        f"**改哪里**：{_table_desc(row)} {len(updates)} 行，改 {fields}\n**为什么改**：{row['reason']}",
        "授权后我先把每行要改成什么发给你看，你点了确认才会用你的身份改。在**电脑上**点下面的按钮授权就行",
    ], row["identity"], row["flow"], scope=BITABLE_SCOPES)


def _send_confirm(row, plan):
    from .choices import send_choice_card
    rows = plan["rows"]
    single = len({c["field"] for r in rows for c in r["changes"]}) == 1
    lines = [_change_line(r, single) for r in rows]
    head = f"<font color='grey'>用你的身份改{_table_desc(row)} · {row['reason']}</font>"
    body = [head]
    cols = [n for n in plan.get("new_fields") or [] if not n["there"]]
    if cols:
        body.append(f"**新加 {len(cols)} 列**\n" + "\n".join(f"{n['name']}　<font color='grey'>{n['type_name']}</font>" for n in cols))
    if len(rows) <= INLINE_ROWS:
        # 一行一个折叠块，标题是名字
        body += [_panel(f"**{_clip(r['label'], 30)}**", _change_block(r).split("\n")[1:]) for r in rows]
    else:
        body.append(_summary(rows))
        body.append(_panel(f"完整清单（{len(rows)} 行）", lines))
    skipped = [f"{len(plan['unchanged'])} 行已经是要改成的值" if plan["unchanged"] else "",
               f"{len(plan['absent'])} 行在表里找不到" if plan["absent"] else "",
               f"{len(plan['forbidden'])} 行你没有权限看" if plan["forbidden"] else ""]
    if plan.get("kept"):
        skipped.append(f"{plan['kept']} 格已经有值")
    skipped = "，".join(s for s in skipped if s)
    if skipped:
        body.append(f"<font color='grey'>另有 {skipped}，不改。</font>")
    if row["notice"]:
        body.append(_notice_md(row["notice"]))
    title = confirmtitle.bitable(rows, [n["name"] for n in cols])
    yes, no = ("确认加列并填写", "先不加") if cols else ("确认写入", "先不写")
    buttons = [{"label": yes, "value": CONFIRM, "type": "primary_filled"}, {"label": no, "value": CANCEL}]
    d = send_choice_card(row["open_id"], title, body, buttons,
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]], tag=("待确认", "blue"))
    return d.get("message_id")


def _update_confirm_done(row, title, status_line, extra_elements, tag=("已写入", "green"), template="green"):
    """写完把结果原地写回确认卡（去按钮、标题栏状态标签、附结果与自动化变化），不另刷一张结果卡。
    卡片能说清的就不再多发一条——有联动、有不一致、没写成也都写回原卡，只是标签和颜色不同。
    更新失败（比如原卡超过 14 天）返回 None，调用方回退到另发结果卡。"""
    mid = row["confirm_message_id"]
    if not mid:
        return None
    rec = store.db().execute("SELECT card FROM choice_cards WHERE message_id=?", (mid,)).fetchone()
    if not rec or not rec["card"]:
        return None
    try:
        import copy
        from .choices import _strip_buttons
        from .feishu import client as _feishu_client
        card = copy.deepcopy(json.loads(rec["card"]))
        els = _strip_buttons(card.get("body", {}).get("elements", []))
        tail = []
        if len(els) >= 2 and els[-2].get("tag") == "hr":
            els, tail = els[:-2], els[-2:]
        els.append({"tag": "hr"})   # 原卡正文和结果之间一条分隔线
        els.append({"tag": "markdown", "content": status_line})
        for e in extra_elements:
            els.append(e if isinstance(e, dict) else {"tag": "markdown", "content": e})
        card["body"]["elements"] = els + tail
        if isinstance(card.get("header"), dict):
            from .choices import header_tag
            card["header"]["title"] = {"tag": "plain_text", "content": title}
            card["header"]["template"] = template
            if tag:
                card["header"]["text_tag_list"] = header_tag(*tag)
        content_str = json.dumps(card, ensure_ascii=False)
        _feishu_client().update_card(mid, content_str)
        store.log_send(message_id=mid, chat_id=None, receive_id=row["open_id"], receive_id_type="open_id",
                       msg_type="interactive", content=content_str, identity=row["identity"],
                       flow=f"{row['flow']}.edit", asks=0)
        store.db().execute("UPDATE messages SET content=?, updated=1 WHERE message_id=?", (content_str, mid))
        store.db().commit()
        return mid
    except Exception:
        return None


def _send_result(row, plan, result):
    """结果卡片说人话：全部成功时原地更新确认卡，不另刷消息；
    有不一致或冲突时另发提醒卡。自动化顺手改了别的字段直说改了哪个。"""
    labels = {r["record_id"]: r["label"] for r in plan["rows"]}
    types = plan.get("field_types") or {}
    ok, bad, conflict = result["verified"], result["mismatch"], result["conflict"]
    total = len(plan["rows"])
    where = f"「{row['table_name']}」" if row["table_name"] else "表里"
    side = result["side_effects"]
    cols = f"加了 {len(result['columns'])} 列，" if result.get("columns") else ""
    side_els = []
    if side:
        cnt = {}
        for s in side:
            cnt[s["field"]] = cnt.get(s["field"], 0) + 1
        one_row = total == 1
        desc = "、".join(f"「{f}」" if one_row else f"「{f}」{n} 行" for f, n in cnt.items())
        side_els.append(f"<font color='orange'>另外表里的自动化顺手把 {desc} 也改了，下面是改成了什么</font>")
        side_els.append(_panel(f"跟着变了的（{len(side)} 处）", [
            f"**{_clip(labels.get(s['record_id'], s['record_id']), 30)}**　{s['field']}：{_show(s['before'], types.get(s['field']))} → "
            f"{_show(s['after'], types.get(s['field']))}" for s in side]))
    # 点确认之前格子就已经是要写的值：办好了，只是不用再写
    already = result.get("already") or []
    had = {(m["record_id"], m["field"]) for m in already}
    noop = [r["record_id"] for r in plan["rows"] if r["record_id"] in ok and all((r["record_id"], c["field"]) in had for c in r["changes"])]
    if not bad and not conflict and len(noop) == total:
        what = f"已经是 {_show(already[0]['now'], types.get(already[0]['field']))}" if len(already) == 1 else "已经是要改的值"
        title, head = f"{where}不用再改", "你点确认之前就填好了，不用再改"
        updated = _update_confirm_done(row, title, f"**{what}** · {head}", side_els, tag=("已填好", "green"))
        if updated:
            return updated
        d = send_card(row["open_id"], title, [f"{what}，{head}", *side_els], row["identity"], flow=row["flow"], to_type="open_id")
        return d.get("message_id")
    if not bad and not conflict:
        title = f"{where}已改好" if total == 1 else f"{where}{len(ok)} 行已改好"
        head = cols + ("改完又看了一遍，都对得上" if total > 1 else "改完又看了一遍，对得上")
        if noop:
            side_els.insert(0, f"<font color='grey'>其中 {len(noop)} 行你点确认之前就填好了，没再写</font>")
        extra = ([f"<font color='grey'>{result['note']}</font>"] if result.get("note") else []) + side_els
        # 有表内自动化联动也写回原卡（橙色一行 + 折叠明细），他刚点完确认正看着这张卡
        updated = _update_confirm_done(row, title, f"**已写入** · {head}", extra)
        if updated:
            return updated
        d = send_card(row["open_id"], title, [head, *extra], row["identity"], flow=row["flow"], to_type="open_id")
        return d.get("message_id")
    fixed, left = len(ok) - len(noop), len(bad) + len(conflict)
    title, mood = ((f"改好 {fixed} 行，{left} 行要看一下" if fixed else f"{left} 行要看一下", "mixed") if ok else
                   ("这次没有改成", "problem"))
    bits = [f"{fixed} 行改好了" if fixed else "", f"{len(noop)} 行之前就填好了" if noop else ""]
    if bad:
        bits.append(f"{len(bad)} 行改完再看跟要写的不一样")
    if conflict:
        bits.append(f"{len(conflict)} 行在你确认之后被别人改过，我就没动")
    head = f"{cols}你确认了 {total} 行，" + "，".join(b for b in bits if b) + "，明细在下面"
    body = [head]
    if result.get("note"):
        body.append(f"<font color='grey'>{result['note']}</font>")
    if bad:
        body.append(_panel(f"跟要写的不一样（{len(bad)} 处）", [
            f"**{_clip(labels.get(m['record_id'], m['record_id']), 30)}**　{m['field']}：要写 {_show(m['expected'], types.get(m['field']))}，"
            f"现在是 {_show(m['actual'], types.get(m['field']))}" for m in bad]))
    if conflict:
        body.append(_panel(f"被别人改过、我没动（{len(conflict)} 处）", [
            f"**{_clip(labels.get(m['record_id'], m['record_id']), 30)}**　{m['field']}：你确认时是 {_show(m['before'], types.get(m['field']))}，"
            f"我去写的时候已经是 {_show(m['now'], types.get(m['field']))}" for m in conflict]))
    body += side_els
    tag = ("要看一下", "orange") if ok else ("没改成", "red")
    updated = _update_confirm_done(row, title, body[0], body[1:], tag=tag, template=tag[1])
    if updated:
        return updated
    d = send_card(row["open_id"], title, body, row["identity"], flow=row["flow"], to_type="open_id", mood=mood)
    return d.get("message_id")


def _send_failure(row, err):
    ups = json.loads(row["updates"] or "[]")
    adding = is_add(ups)
    title = "多维表格没有加成" if adding else "多维表格没有拆完" if is_split(ups) else "多维表格没有改成"
    if row["confirm_message_id"] and row["confirmed_at"]:   # 点了确认才写的：原因写回那张确认卡
        updated = _update_confirm_done(row, title,
                                       f"<font color='red'>{err}</font>", [], tag=("没写成", "red"), template="red")
        if updated:
            return updated
    d = send_card(row["open_id"], title,
                  [f"**{'加到哪里' if adding else '改哪里'}**：{_table_desc(row)}\n**原因**：{err}"],
                  row["identity"], flow=row["flow"], to_type="open_id", mood="problem")
    return d.get("message_id")


# ---------------- 加新行（表里还没有这一行时，Odo 也要能替同事建） ----------------
def _key(v, ftype=None):
    """查重用：不分大小写、空白、弯直引号（Tom’s / Tom's）"""
    return re.sub(r"\s+", "", plain(v, ftype).replace("’", "'").replace("‘", "'")).casefold()


def _same_added(now, want, ftype):
    if ftype == 15:   # 链接：只看地址
        return (now or {}).get("link") == (want or {}).get("link")
    return same(now, want, ftype)


def _show_added(v, ftype):
    return _clip(plain(v, ftype), 200)


def _check_fields(fields, rows):
    """加行之前把值查一遍：字段在不在、能不能填、格式对不对。单选 / 多选的值必须是表里已有的选项——
    飞书遇到没有的选项会直接给表新建一个，等于替运营改了表结构。"""
    for r in rows:
        for f, v in r["fields"].items():
            m = fields.get(f)
            if not m:
                raise WriteError(f"表里没有这个字段：{f}")
            t = m.get("type")
            if t in READONLY_TYPES:
                raise WriteError(f"{f}（{READONLY_TYPES[t]}）不能直接填")
            if t not in ADD_TYPES:
                raise WriteError(f"{f} 这种字段加行时还不能填，先空着")
            if t in (3, 4):
                if t == 4 and not (isinstance(v, list) and v and all(isinstance(x, str) for x in v)):
                    raise WriteError(f"{f} 是多选，要给文字列表")
                if t == 3 and not isinstance(v, str):
                    raise WriteError(f"{f} 是单选，要给一个文字")
                opts = {o.get("name") for o in (m.get("property") or {}).get("options") or []}
                miss = [x for x in (v if t == 4 else [v]) if x not in opts]
                if miss:
                    raise WriteError(f"{f} 没有这个选项：{'、'.join(miss)}")
            ok = {1: isinstance(v, str), 13: isinstance(v, str), 7: isinstance(v, bool),
                  2: isinstance(v, (int, float)) and not isinstance(v, bool),
                  5: isinstance(v, int) and not isinstance(v, bool) and v > 10 ** 11,
                  11: isinstance(v, list) and bool(v) and all(isinstance(x, dict) and str(x.get("id", "")).startswith("ou_") for x in v),
                  15: isinstance(v, dict) and bool(v.get("link"))}.get(t, True)
            if not ok:
                raise WriteError(f"{f} 的值格式不对：" + {
                    1: "要文字", 13: "要文字", 7: "要 true / false", 2: "要数字", 5: "要毫秒时间戳",
                    11: '要 [{"id": "ou_…"}]', 15: '要 {"link": "…", "text": "…"}'}[t])
    _check_shortcut(fields, list(dict.fromkeys(f for r in rows for f in r["fields"])))


def _duplicates(token, row, rows, unique, fields):
    """表里已经有同样的行（任一查重字段相同）就列出来。整列取回来自己比：飞书的「等于」认不出大小写和弯引号。"""
    want = {}
    for r in rows:
        for f in unique:
            k = _key(r["fields"].get(f), (fields.get(f) or {}).get("type"))
            if k:
                want.setdefault((f, k), r["label"])
    if not want:
        return []
    out = []
    for rec in search_records(token, row["app_token"], row["table_id"], field_names=unique):
        for f in unique:
            k = _key(rec["fields"].get(f), (fields.get(f) or {}).get("type"))
            if (f, k) in want:
                out.append({"record_id": rec["record_id"], "field": f, "label": want[(f, k)]})
                break
    return out


def _raise_dup(dups):
    if dups:
        raise WriteError("表里已经有了，这次没加：" + "、".join(f"{d['label']}（「{d['field']}」相同）" for d in dups[:5]),
                         hint="改用 bitable-update 往原行追加：" + "、".join(d["record_id"] for d in dups[:5]))


def _plan_add(token, row, updates):
    fields = {f["field_name"]: f for f in list_fields(token, row["app_token"], row["table_id"])}
    unique = updates[0]["unique"]
    unknown = [f for f in unique if f not in fields]
    if unknown:
        raise WriteError("表里没有这些查重字段：" + "、".join(unknown))
    primary = next((f["field_name"] for f in fields.values() if f.get("is_primary")), None)
    rows = []
    for i, u in enumerate(updates):
        label = u.get("label") or plain(u["fields"].get(primary)) or f"第 {i + 1} 行"
        rows.append({"record_id": None, "label": label, "fields": u["fields"], "changes": []})
    _check_fields(fields, rows)
    for r in rows:
        if not any(_key(r["fields"].get(f), fields[f].get("type")) for f in unique):
            raise WriteError(f"{r['label']} 没填查重字段（{'、'.join(unique)}），查不了表里有没有")
    for f in unique:   # 这一批自己里面也不能重
        ks = [k for k in (_key(r["fields"].get(f), fields[f].get("type")) for r in rows) if k]
        if len(ks) != len(set(ks)):
            raise WriteError(f"这一批里「{f}」有重复")
    _raise_dup(_duplicates(token, row, rows, unique, fields))
    return {"add": True, "unique": unique, "rows": rows, "unchanged": [], "absent": [], "forbidden": [],
            "field_types": {f: v.get("type") for f, v in fields.items()}}


def _send_confirm_add(row, plan):
    from .choices import send_choice_card
    types = plan["field_types"]
    def lines(r):
        return [f"<font color='grey'>{f}</font>　{_show_added(v, types.get(f))}" for f, v in r["fields"].items()]
    # 一行一个折叠块，标题是名字
    n = len(plan["rows"])
    if n <= INLINE_ROWS:
        blocks = [_panel(f"**{_clip(r['label'], 40)}**", lines(r)) for r in plan["rows"]]
    else:   # 行多：一行一条放进同一个折叠清单，太长就把每格截短，一张卡装得下（飞书上限 30 KB）
        for w in (40, 24, 14, 8):
            rows = [f"**{_clip(r['label'], 30)}**　" + "；".join(f"{f} {_clip(_show_added(v, types.get(f)), w)}" for f, v in r["fields"].items())
                    for r in plan["rows"]]
            if sum(len(x.encode()) for x in rows) < 20000:
                break
        else:   # 还是太长：只列名字和查重的那几格
            rows = [f"**{_clip(r['label'], 30)}**　" + "；".join(f"{f} {_clip(_show_added(r['fields'][f], types.get(f)), 24)}"
                                                              for f in plan["unique"] if f in r["fields"]) for r in plan["rows"]]
        blocks = [_panel(f"完整清单（{n} 行）", rows)]
    body = [f"<font color='grey'>用你的身份加到{_table_desc(row)} · {row['reason']}</font>", *blocks]
    if row["notice"]:
        body.append(_notice_md(row["notice"]))
    d = send_choice_card(row["open_id"], confirmtitle.add(plan["rows"], row["table_name"] or "这张表"), body,
                         [{"label": "确认加行", "value": CONFIRM, "type": "primary_filled"},
                          {"label": "先不加", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]], tag=("待确认", "blue"))
    return d.get("message_id")


def _verify_add(token, row, plan):
    after, _, _ = batch_get(token, row["app_token"], row["table_id"], [r["record_id"] for r in plan["rows"]])
    types = plan["field_types"]
    verified, mismatch, side = [], [], []
    for r in plan["rows"]:
        now = after.get(r["record_id"]) or {}
        bad = [{"record_id": r["record_id"], "field": f, "expected": v, "actual": now.get(f)}
               for f, v in r["fields"].items() if not _same_added(now.get(f), v, types.get(f))]
        mismatch += bad
        if not bad:
            verified.append(r["record_id"])
        for f in sorted(now):
            if f not in r["fields"] and types.get(f) in ADD_TYPES and plain(now[f], types.get(f)):
                side.append({"record_id": r["record_id"], "field": f, "before": None, "after": now[f]})
    return verified, mismatch, side


def _write_add(wid, token, row, plan):
    """确认之后：再查一次重（等她点的这段时间别人可能已经加了），加行，记下 record_id，读回核对。"""
    if all(r["record_id"] for r in plan["rows"]):   # 已经加过，是核对那步断了又重来：只核对，不再加
        verified, mismatch, side = _verify_add(token, row, plan)
        return {"written": None, "verified": verified, "mismatch": mismatch, "conflict": [], "side_effects": side}
    fields = {f["field_name"]: f for f in list_fields(token, row["app_token"], row["table_id"])}
    _check_fields(fields, plan["rows"])
    _raise_dup(_duplicates(token, row, plan["rows"], plan["unique"], fields))
    ids = batch_create(token, row["app_token"], row["table_id"], [r["fields"] for r in plan["rows"]])
    if len(ids) != len(plan["rows"]):
        raise WriteError(f"要加 {len(plan['rows'])} 行，飞书回了 {len(ids)} 行，得到表里看一眼")
    for r, rid in zip(plan["rows"], ids):
        r["record_id"] = rid
    _set(wid, plan=_j(plan))   # 先记下再核对：核对时断了也知道加的是哪几行
    if row["settle"]:
        time.sleep(row["settle"])
    verified, mismatch, side = _verify_add(token, row, plan)
    return {"written": ids, "verified": verified, "mismatch": mismatch, "conflict": [], "side_effects": side}


def _send_result_add(row, plan, result):
    types = plan["field_types"]
    labels = {r["record_id"]: r["label"] for r in plan["rows"]}
    where, total, bad, side = row["table_name"] and f"「{row['table_name']}」" or "表里", len(plan["rows"]), result["mismatch"], result["side_effects"]
    names = "、".join(_clip(r["label"], 30) for r in plan["rows"][:5]) + (f" 等 {total} 行" if total > 5 else "")
    side_els = [_panel(f"表里自己带上的（{len(side)} 处）", [
        f"**{_clip(labels[x['record_id']], 30)}**　{x['field']}：{_show_added(x['after'], types.get(x['field']))}" for x in side])] if side else []
    if not bad:
        title = f"{where}已加好"
        head = f"{names} 加上了，加完又看了一遍，对得上"
        extra = ([f"<font color='grey'>{result['note']}</font>"] if result.get("note") else []) + side_els
        updated = _update_confirm_done(row, title, f"**已加好** · {head}", extra, tag=("已加好", "green"))
        if updated:
            return updated
        d = send_card(row["open_id"], title, [head, *extra], row["identity"], flow=row["flow"], to_type="open_id")
        return d.get("message_id")
    title, mood, head = f"{where}加了 {total} 行，有几格要看一下", "mixed", f"{names} 加上了，有 {len(bad)} 格跟要写的不一样"
    body = [head]
    if result.get("note"):
        body.append(f"<font color='grey'>{result['note']}</font>")
    body.append(_panel(f"跟要写的不一样（{len(bad)} 处）", [
        f"**{_clip(labels[m['record_id']], 30)}**　{m['field']}：要写 {_show_added(m['expected'], types.get(m['field']))}，"
        f"现在是 {_show_added(m['actual'], types.get(m['field'])) or '空'}" for m in bad]))
    body += side_els
    updated = _update_confirm_done(row, title, body[0], body[1:], tag=("要看一下", "orange"), template="orange")
    if updated:
        return updated
    d = send_card(row["open_id"], title, body, row["identity"], flow=row["flow"], to_type="open_id", mood=mood)
    return d.get("message_id")


# ---------------- 一格几个选项拆成几行（如一格里选了两个型号） ----------------
def _copy_value(v, ftype, field):
    """读回来的值 → 能原样写进新行的值。换行、链接都留着；文字里夹着 @人、改过显示名的链接，写回去会变成普通文字，直接停下"""
    if ftype in (1, 13):
        for x in v if ftype == 1 and isinstance(v, list) else []:
            kind, text, link = x.get("type"), str(x.get("text") or ""), str(x.get("link") or "")
            bare = re.sub(r"^(mailto:|https?://)", "", link).rstrip("/")
            if kind != "text" and not (kind == "url" and bare == re.sub(r"^https?://", "", text).rstrip("/")):
                raise WriteError(f"「{field}」的文字里带着 @人 或链接，复制过去会变成普通文字，这几行要在表里手动复制")
        return plain(v, ftype)
    if ftype == 4:
        return list(v)
    if ftype == 11:
        return [{"id": x["id"]} for x in v]
    if ftype == 15:
        return {"link": v.get("link"), "text": v.get("text") or v.get("link")}
    return v


def _split_norm(v, ftype):
    """比两格是不是同一个值；空的都算 None。文字只忽略头尾的空白，中间的换行要一样"""
    if v is None or v is False or plain(v, ftype).strip() == "":
        return None
    if ftype in (1, 13):
        return plain(v, ftype).strip()
    if ftype == 4:
        return sorted(v)
    if ftype == 11:
        return _people(v)
    if ftype == 15:
        return [v.get("link"), v.get("text") or v.get("link")]
    return v


def _split_table(token, row, fields, split):
    """读整张表：{record_id: 能写的列的值}，和每一行除了拆的那一列之外的样子（用来认已经拆好的行）"""
    cols = [n for n, f in fields.items() if f.get("type") not in READONLY_TYPES and f.get("type") not in (SHORTCUT_TYPE, BUTTON_TYPE) and not f.get("is_extend")]
    table = {r["record_id"]: {f: v for f, v in r["fields"].items() if f in cols}
             for r in search_records(token, row["app_token"], row["table_id"], field_names=cols)}
    sigs = {}
    for rid, vals in table.items():
        sigs[rid] = _j([[f, _split_norm(vals.get(f), fields[f].get("type"))] for f in cols if f != split and fields[f].get("type") in ADD_TYPES
                        and _split_norm(vals.get(f), fields[f].get("type")) is not None])
    return table, sigs


def _split_twins(table, sigs, rid, split):
    """其他列都和这行一样的行：只有一款的 {款: record_id}；还是几款放一起、跟这行有重叠的 [record_id]"""
    mine, single, whole = set(table[rid].get(split) or []), {}, []
    for other, vals in table.items():
        got = vals.get(split) or []
        if other == rid or sigs[other] != sigs[rid] or not got:
            continue
        if len(got) == 1:
            single.setdefault(got[0], other)
        elif mine & set(got):
            whole.append(other)
    return single, whole


def _split_copy(vals, fields, split, value):
    """新行要写的格子：其他列照原行，拆的那一列只放这一款"""
    stuck = [f for f, v in vals.items() if fields[f].get("type") not in ADD_TYPES and plain(v, fields[f].get("type"))]
    if stuck:
        raise WriteError(f"这几列有内容、我复制不过去：{'、'.join(stuck)}。这几行要在表里手动复制")
    out = {f: _copy_value(v, fields[f].get("type"), f) for f, v in vals.items()
           if f != split and _split_norm(v, fields[f].get("type")) is not None}
    out[split] = [value]
    return out


def _plan_split(token, row, updates):
    fields = {f["field_name"]: f for f in list_fields(token, row["app_token"], row["table_id"])}
    split = updates[0]["split"]
    if split not in fields:
        raise WriteError(f"表里没有这个字段：{split}")
    if fields[split].get("type") != 4:
        raise WriteError(f"「{split}」不是多选列，拆不了")
    _check_shortcut(fields, [split])
    table, sigs = _split_table(token, row, fields, split)
    name = next((f["field_name"] for f in fields.values() if f.get("is_primary") and f["field_name"] != split), None) \
        or next((f["field_name"] for f in fields.values() if f.get("type") == 1), None)
    rows, unchanged, absent, held = [], [], [], []
    for u in updates:
        rid = u["record_id"]
        vals = table.get(rid)
        if vals is None:
            absent.append(rid)
            continue
        values = list(vals.get(split) or [])
        if len(values) < 2:
            unchanged.append(rid)
            continue
        label = " ".join((u.get("label") or (plain(vals.get(name)) if name else "") or rid).split())
        single, whole = _split_twins(table, sigs, rid, split)
        left = [v for v in values if v not in single]
        if whole or not left:
            held.append({"record_id": rid, "label": label, "values": values, "why": "表里还有一行一模一样的" if whole else "每一款表里都已经有单独一行了"})
            continue
        rows.append({"record_id": rid, "label": label,
                     "changes": [{"field": split, "type": 4, "before": values, "after": [left[0]]}],
                     "adds": [{"value": v, "record_id": None, "fields": _split_copy(vals, fields, split, v)} for v in left[1:]],
                     "there": [v for v in values if v in single]})
    _check_fields(fields, [a for r in rows for a in r["adds"]])
    n = sum(len(r["adds"]) for r in rows)
    if n > MAX_ADD:
        raise WriteError(f"要新加 {n} 行，一次最多 {MAX_ADD} 行，分两次拆")
    return {"split": split, "rows": rows, "unchanged": unchanged, "absent": absent, "forbidden": [], "held": held,
            "field_types": {f: v.get("type") for f, v in fields.items()}}


def _split_total(r):
    """这一行拆完是几行：原行 + 新加的 + 表里本来就拆好的"""
    return 1 + len(r["adds"]) + len(r["there"])


def _split_lines(r):
    out = [f"<font color='grey'>原行</font>　留 {r['changes'][0]['after'][0]}"]
    out += [f"<font color='grey'>新加一行</font>　{a['value']}，其他 {len(a['fields']) - 1} 列照原行" for a in r["adds"]]
    return out + [f"<font color='grey'>已经有了</font>　{v}，不再加" for v in r["there"]]


def _split_title(r):
    return f"**{_clip(r['label'], 30)}**　" + " ｜ ".join(r["changes"][0]["before"])


def _send_confirm_split(row, plan):
    from .choices import send_choice_card
    rows = plan["rows"]
    body = [f"<font color='grey'>用你的身份改{_table_desc(row)} · {row['reason']}</font>"]
    if len(rows) <= INLINE_ROWS:
        body += [_panel(_split_title(r), _split_lines(r)) for r in rows]
    else:
        body.append(_panel(f"完整清单（{len(rows)} 行）", [_split_title(r) for r in rows]))
    if plan["held"]:
        body.append("<font color='orange'>这几行先不拆</font>\n" + "\n".join(f"**{_clip(h['label'], 30)}**　{h['why']}" for h in plan["held"]))
    skipped = "，".join(s for s in (f"{len(plan['unchanged'])} 行只有一款" if plan["unchanged"] else "",
                                   f"{len(plan['absent'])} 行在表里找不到" if plan["absent"] else "") if s)
    if skipped:
        body.append(f"<font color='grey'>另有 {skipped}，不改。</font>")
    if row["notice"]:
        body.append(_notice_md(row["notice"]))
    d = send_choice_card(row["open_id"], confirmtitle.split([r["label"] for r in rows], plan["split"], sum(map(_split_total, rows))), body,
                         [{"label": "确认拆行", "value": CONFIRM, "type": "primary_filled"}, {"label": "先不拆", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]], tag=("待确认", "blue"))
    return d.get("message_id")


def _write_split(wid, token, row, plan):
    """确认之后：重读整张表 → 加新行 → 读回对得上 → 才把原行改成只留第一款 → 再读回。
    断在哪一步都能从头再跑：已经加上的新行按内容认得出来，不会加第二遍。"""
    added = lambda: [a["record_id"] for r in plan["rows"] for a in r["adds"] if a["record_id"]]
    try:
        return _do_split(wid, token, row, plan)
    except WriteError:
        raise
    except Exception as e:
        if isinstance(e, FeishuError) and (e.code in TOKEN_INVALID or e.code in SCOPE_MISSING):
            raise   # 重新授权之后接着跑
        done = f"新行已经加了 {len(added())} 行，原来那几行还没改完" if added() else "表还没动"
        raise WriteError(f"拆到一半断了，{done}：{e}", hint="重发同一条命令会接着做，加好的行不会再加一遍") from e


def _do_split(wid, token, row, plan):
    app, tid, split, settle = row["app_token"], row["table_id"], plan["split"], row["settle"] or 0
    fields = {f["field_name"]: f for f in list_fields(token, app, tid)}
    if (fields.get(split) or {}).get("type") != 4:
        raise WriteError(f"「{split}」这一列改过了，不是多选了，没拆")
    types = {f: v.get("type") for f, v in fields.items()}
    table, sigs = _split_table(token, row, fields, split)
    go, new, conflict, mismatch, side = [], [], [], [], []
    for r in plan["rows"]:
        rid, c = r["record_id"], r["changes"][0]
        now, keep = list((table.get(rid) or {}).get(split) or []), c["after"][0]
        single, whole = _split_twins(table, sigs, rid, split) if rid in table else ({}, [])
        for a in r["adds"]:
            a["record_id"] = a["record_id"] or single.get(a["value"])
        todo = [a for a in r["adds"] if not a["record_id"]]
        fresh = sorted(now) == sorted(c["before"])
        why = ("这一行已经不在了" if rid not in table else "表里多了一行一模一样的" if whole else
               "原来拆好的那行变了" if fresh and (keep in single or not all(v in single for v in r["there"])) else
               "" if fresh or now == [keep] and not todo else f"你确认时是 {_show(c['before'])}，我去拆的时候是 {_show(now)}")
        if why:
            conflict.append({"record_id": rid, "field": split, "before": c["before"], "now": now, "why": why})
            continue
        for a in todo:   # 按现在的原行复制：发卡之后她在别的列补了字，新行也带上
            a["fields"] = _split_copy(table[rid], fields, split, a["value"])
        go.append(r)
        new += todo
    _check_fields(fields, new)
    if new:
        ids = batch_create(token, app, tid, [a["fields"] for a in new])
        for a, i in zip(new, ids):
            a["record_id"] = i
        _set(wid, plan=_j(plan))   # 先记下再核对
        if len(ids) != len(new):
            raise WriteError(f"要加 {len(new)} 行，飞书回了 {len(ids)} 行，原来那几行没动", hint="重发同一条命令会接着做，加好的行不会再加一遍")
        time.sleep(settle)
    got, _, _ = batch_get(token, app, tid, [r["record_id"] for r in go] + [a["record_id"] for r in go for a in r["adds"]]) if go else ({}, [], [])
    good, ups = [], []
    for r in go:
        rid, c, cur = r["record_id"], r["changes"][0], table[r["record_id"]]
        bad = []
        for a in r["adds"]:
            want, back = _split_copy(cur, fields, split, a["value"]), got.get(a["record_id"]) or {}
            for f in want:
                if _split_norm(back.get(f), types[f]) != _split_norm(want[f], types[f]):
                    bad.append({"record_id": a["record_id"], "field": f, "expected": want[f], "actual": back.get(f)})
            side += [{"record_id": a["record_id"], "field": f, "before": None, "after": back[f]} for f in sorted(back)
                     if f not in want and types.get(f) in ADD_TYPES and plain(back[f], types[f])]
        if bad:   # 新行跟原行对不上：原行一个字都不动，两款都还在
            mismatch += bad
            continue
        now = list((got.get(rid) or {}).get(split) or [])
        if now == c["after"]:
            good.append(r)
        elif sorted(now) == sorted(c["before"]):
            good.append(r)
            ups.append({"record_id": rid, "fields": {split: c["after"]}})
        else:
            conflict.append({"record_id": rid, "field": split, "before": c["before"], "now": now,
                             "why": f"新行加好了，但原行这时候变成了 {_show(now)}"})
    if ups:
        batch_update(token, app, tid, ups)
        time.sleep(settle)
    last, _, _ = batch_get(token, app, tid, [r["record_id"] for r in good]) if good else ({}, [], [])
    verified = []
    for r in good:
        rid, c = r["record_id"], r["changes"][0]
        back = last.get(rid) or {}
        if (back.get(split) or []) != c["after"]:
            mismatch.append({"record_id": rid, "field": split, "expected": c["after"], "actual": back.get(split)})
        else:
            verified.append(rid)
        side += [{"record_id": rid, "field": f, "before": table[rid].get(f), "after": back.get(f)} for f in sorted(set(table[rid]) | set(back))
                 if f != split and types.get(f) in ADD_TYPES and _split_norm(table[rid].get(f), types[f]) != _split_norm(back.get(f), types[f])]
    return {"written": [a["record_id"] for a in new] + [u["record_id"] for u in ups], "added": [a["record_id"] for a in new],
            "verified": verified, "mismatch": mismatch, "conflict": conflict, "side_effects": side}


def _send_result_split(row, plan, result):
    types, ok = plan["field_types"], set(result["verified"])
    labels = {r["record_id"]: r["label"] for r in plan["rows"]}
    labels.update({a["record_id"]: f"{r['label']} {a['value']}" for r in plan["rows"] for a in r["adds"] if a["record_id"]})
    bad, conflict, side = result["mismatch"], result["conflict"], result["side_effects"]
    where = f"「{row['table_name']}」" if row["table_name"] else "表里"
    done = [r for r in plan["rows"] if r["record_id"] in ok]
    total = sum(map(_split_total, done))
    show = lambda f, v: _show(v, types.get(f))
    extra = [f"<font color='grey'>{result['note']}</font>"] if result.get("note") else []
    if side:
        extra.append(_panel(f"表里自己带上或跟着变的（{len(side)} 处）", [
            f"**{_clip(labels.get(s['record_id'], s['record_id']), 40)}**　{s['field']}：{show(s['field'], s['before'])} → {show(s['field'], s['after'])}" for s in side]))
    if not bad and not conflict:
        title, head = f"{where}{len(done)} 行拆成 {total} 行了", "拆完又看了一遍，都对得上"
        updated = _update_confirm_done(row, title, f"**已拆好** · {head}", extra, tag=("已拆好", "green"))
        if updated:
            return updated
        return send_card(row["open_id"], title, [head, *extra], row["identity"], flow=row["flow"], to_type="open_id").get("message_id")
    left = len(plan["rows"]) - len(done)
    title = f"{where}拆好 {len(done)} 行，{left} 行要看一下" if done else f"{where}{left} 行要看一下"
    body = [f"你确认了 {len(plan['rows'])} 行，{f'{len(done)} 行拆好了，' if done else ''}{left} 行没拆完，明细在下面"]
    if bad:
        body.append(_panel(f"跟要写的不一样（{len(bad)} 处）", [
            f"**{_clip(labels.get(m['record_id'], m['record_id']), 40)}**　{m['field']}：要写 {show(m['field'], m['expected'])}，现在是 {show(m['field'], m['actual'])}"
            for m in bad]))
    if conflict:
        body.append(_panel(f"你确认之后变过、原行我没动（{len(conflict)} 行）", [
            f"**{_clip(labels.get(m['record_id'], m['record_id']), 40)}**　{m['why']}" for m in conflict]))
    body += extra
    tag = ("要看一下", "orange") if done or result["written"] else ("没拆", "red")
    updated = _update_confirm_done(row, title, body[0], body[1:], tag=tag, template=tag[1])
    if updated:
        return updated
    return send_card(row["open_id"], title, body, row["identity"], flow=row["flow"], to_type="open_id",
                     mood="mixed" if done else "problem").get("message_id")


def _norm_splits(records, field):
    field = str(field or "").strip()
    if not field:
        raise ValueError("要说清拆哪一列（field），例如 SPU")
    out, seen = [], set()
    for x in records or []:
        rid, label = (x.strip(), None) if isinstance(x, str) else (str((x or {}).get("record_id") or "").strip(), (x or {}).get("label"))
        if not rid.startswith("rec"):
            raise ValueError(f"record_id 不对：{x!r}")
        if rid in seen:
            raise ValueError(f"{rid} 重复了")
        seen.add(rid)
        out.append({"record_id": rid, "split": field, **({"label": str(label)} if label else {})})
    if not out:
        raise ValueError("没有要拆的 record_id")
    return out


def user_bitable_split(open_id, app_token, table_id, records, field, reason, flow, identity, requested_by=None,
                       table_name=None, notice=None, settle=3):
    """以 open_id 这个人的身份，把多选列 field 里放了几个选项的行拆成几行：原行留第一个，其余每个加一行、其他列照原行复制。
    一张确认卡。先加新行、读回对得上才改原行；她自己已经拆好的（其他列一样、只有这一款的行）不再加。"""
    return _start(open_id, app_token, table_id, _norm_splits(records, field), reason, flow, identity, requested_by,
                  table_name, notice, settle)


def preview_split(open_id, app_token, table_id, records, field):
    """只看会怎么拆：不发卡、不写表、不留记录"""
    ups = _norm_splits(records, field)
    token = valid_token(open_id)
    if not token or not scopes_ok(open_id, ADD_SCOPES):
        raise ValueError("他还没授权加行、改行，先不带 --dry-run 跑一次，会给他发授权卡")
    return dict(_plan_split(token, {"app_token": app_token, "table_id": table_id}, ups), dry_run=True)


# ---------------- 先加普通列再填（字段捷径带出来的列写不进） ----------------
def _can_edit(request, app, action):
    d = request("GET", f"/drive/v1/permissions/{app}/members/auth", "查文档权限", params={"type": "bitable", "action": action})
    return bool(d.get("auth_result"))


def _check_can_add_fields(token, app):
    """列是 Odo 应用加的：本人自己改不了结构的表，不能借 Odo 的权限改。开了高级权限的表，能编辑不等于能改列，要本人能管理这份表。"""
    try:
        ok = _can_edit(client().request, app, "edit")
        advanced = ok and (client().request("GET", f"/bitable/v1/apps/{app}", "读多维表格信息").get("app") or {}).get("is_advanced")
    except FeishuError:   # 没加进表里时，飞书直接报错
        ok = advanced = False
    if not ok:
        raise WriteError("我还不能编辑这份表，加不了列",
                         hint="请他在表右上角「…」→「更多」→「添加文档应用」里加 Odo，给可编辑，再重发这条命令；不用重新授权")
    if not _can_edit(lambda *x, **kw: _ureq(token, *x, **kw), app, "manage_public" if advanced else "edit"):
        raise WriteError("这份表你没有改列的权限，要请表的管理员来加列")


def _new_field_there(n, fields):
    """要加的列表里是不是已经有了：普通列、类型一样就接着用（上次加到一半的、重发的都走这里），重名但用不了就停下"""
    cur = fields.get(n["name"])
    if not cur:
        return False
    if cur.get("is_extend"):
        raise WriteError(f"「{n['name']}」跟表里字段捷径带出来的列重名，换个列名")
    if cur.get("type") != n["type"]:
        raise WriteError(f"表里已经有「{n['name']}」这一列，类型不一样，换个列名")
    return True


def _create_fields(token, row, plan):
    """确认之后加列：再看一遍表里有没有，缺的才加。返回这次真加了的列名。"""
    app, table = row["app_token"], row["table_id"]
    _check_can_add_fields(token, app)
    have = {f["field_name"]: f for f in list_fields(token, app, table)}
    todo = [n for n in plan["new_fields"] if not _new_field_there(n, have)]
    created = []
    for n in todo:
        body = {"field_name": n["name"], "type": n["type"], **({"property": n["property"]} if n["property"] else {})}
        try:
            client().request("POST", _path(app, table, "/fields"), "加列", json=body)
        except Exception as e:
            raise WriteError((f"加了「{'、'.join(created)}」，" if created else "") + f"「{n['name']}」没加上，值都还没填：{e}",
                             hint="已经加上的列不用删，重发同一条命令会接着用") from e
        created.append(n["name"])
    for _ in range(5):   # 刚加的列偶尔要等一下才读得到，没读到就写会报字段不存在
        if not {n["name"] for n in todo} - {f["field_name"] for f in list_fields(token, app, table)}:
            break
        time.sleep(1)
    return created


# ---------------- 流程 ----------------
def _plan(token, row, updates):
    fields = {f["field_name"]: f for f in list_fields(token, row["app_token"], row["table_id"])}
    new = updates[0].get("new_fields") or []
    if new:
        _check_can_add_fields(token, row["app_token"])
        new = [dict(n, there=_new_field_there(n, fields)) for n in new]
        fields.update({n["name"]: {"field_name": n["name"], "type": n["type"]} for n in new if not n["there"]})
    new_names = {n["name"] for n in new}
    unknown = [f for f in _field_names(updates) if f not in fields]
    if unknown:
        raise WriteError("表里没有这些字段：" + "、".join(unknown))
    ro = [f"{f}（{READONLY_TYPES[fields[f]['type']]}）" for f in _field_names(updates)
          if fields[f].get("type") in READONLY_TYPES]
    if ro:
        raise WriteError("这些字段不能直接改：" + "、".join(ro))
    _check_shortcut(fields, _field_names(updates))
    if new:
        _check_fields(fields, [{"fields": {f: v for f, v in u["fields"].items() if f in new_names}} for u in updates])
    primary = next((f["field_name"] for f in fields.values() if f.get("is_primary")), None)
    got, absent, forbidden = batch_get(token, row["app_token"], row["table_id"], [u["record_id"] for u in updates])
    rows, unchanged, kept = [], [], 0
    for u in updates:
        cur = got.get(u["record_id"])
        if cur is None:
            continue
        changes = []
        for f, v in u["fields"].items():
            ftype = fields[f].get("type")
            if f in new_names and plain(cur.get(f), ftype):   # 接着用的列里已经有值：只填空格，不盖
                kept += not same(cur.get(f), v, ftype)
                continue
            if not same(cur.get(f), v, ftype):
                changes.append({"field": f, "type": ftype, "before": cur.get(f), "after": v})
        label = u.get("label") or (plain(cur.get(primary), fields[primary].get("type")) if primary else "") \
            or u["record_id"]
        if changes:
            rows.append({"record_id": u["record_id"], "label": label, "changes": changes, "snapshot": cur})
        else:
            unchanged.append(u["record_id"])
    plan = {"rows": rows, "unchanged": unchanged, "absent": absent, "forbidden": forbidden,
            "field_types": {f: v.get("type") for f, v in fields.items()}}
    used = {c["field"] for r in rows for c in r["changes"]}   # 要填的行都找不到、没权限的列不加，免得留一列空的
    return dict(plan, new_fields=[n for n in new if n["name"] in used], kept=kept) if new else plan


def _verify(token, row, plan, before):
    """读回核对：写的字段对不对上，其它字段有没有跟着变。before 是写之前那一刻的值。"""
    ids = [r["record_id"] for r in plan["rows"]]
    after, _, _ = batch_get(token, row["app_token"], row["table_id"], ids)
    types = plan.get("field_types") or {}
    verified, mismatch, side = [], [], []
    for r in plan["rows"]:
        rid = r["record_id"]
        now = after.get(rid) or {}
        written = {c["field"] for c in r["changes"]}
        ok = True
        for c in r["changes"]:
            if not same(now.get(c["field"]), c["after"], c.get("type")):
                ok = False
                mismatch.append({"record_id": rid, "field": c["field"], "expected": c["after"],
                                 "actual": now.get(c["field"])})
        if ok:
            verified.append(rid)
        prev = before.get(rid) or {}
        for f in sorted(set(prev) | set(now)):
            if f not in written and types.get(f) not in AUTO_CHANGING and not same(prev.get(f), now.get(f), types.get(f)):
                side.append({"record_id": rid, "field": f, "before": prev.get(f), "after": now.get(f)})
    return verified, mismatch, side


def _write(token, row, plan):
    """确认之后：写之前再读一次（确认后被别人改过的行不动），写入，等 settle 秒，读回核对。
    格子已经是要写的值不算被别人改过，记进 already、不再写（两轮补同一格，后点的那张卡不该报「没改成」）。"""
    columns = _create_fields(token, row, plan) if plan.get("new_fields") else []
    ids = [r["record_id"] for r in plan["rows"]]
    now, _, _ = batch_get(token, row["app_token"], row["table_id"], ids)
    records, conflict, keep, already = [], [], [], []
    for r in plan["rows"]:
        cur = now.get(r["record_id"]) or {}
        # 整行已经被删掉的不算「已经是要写的值」（要清空的格子读出来也是空）
        there = [c for c in r["changes"] if same(cur.get(c["field"]), c["after"], c.get("type"))] if cur else []
        moved = [{"record_id": r["record_id"], "field": c["field"], "before": c["before"], "now": cur.get(c["field"])}
                 for c in r["changes"] if c not in there and not same(cur.get(c["field"]), c["before"], c.get("type"))]
        if moved:
            conflict += moved
            continue
        keep.append(r)
        already += [{"record_id": r["record_id"], "field": c["field"], "now": cur.get(c["field"])} for c in there]
        todo = {c["field"]: c["after"] for c in r["changes"] if c not in there}
        if todo:
            records.append({"record_id": r["record_id"], "fields": todo})
    written = batch_update(token, row["app_token"], row["table_id"], records) if records else []
    if records and row["settle"]:
        time.sleep(row["settle"])
    verified, mismatch, side = _verify(token, row, dict(plan, rows=keep), now) if keep else ([], [], [])
    return {"written": written, "verified": verified, "mismatch": mismatch, "conflict": conflict,
            "side_effects": side, "already": already, **({"columns": columns} if plan.get("new_fields") else {})}


def _fail(wid, err, notify):
    row = _row(wid)
    mid = None
    if notify:
        try:
            mid = _send_failure(row, err)
        except Exception:
            pass
    hint = getattr(err, "hint", "")
    _set(wid, status="failed", error=f"{err}。{hint}" if hint else str(err), result_message_id=mid, finished_at=store.now())


def _scope_for(updates):
    return ADD_SCOPES if is_add(updates) or is_split(updates) else DELETE_SCOPES if is_delete(updates) else BITABLE_SCOPES


def _granted_key(granted):
    return " ".join(sorted(granted)) if granted is not None else None


def _need_auth(wid, row, updates, err=None):
    """缺授权就发卡。发卡时记下他当时令牌里的权限；之后他授权了（权限变了）还是缺，说明授权卡申请的权限里
    就没有这件事要的（如删行的 base:record:delete 没进 FULL_SCOPES，点一次来一张新卡），
    不再发卡，记成失败、告诉主人。"""
    key = f"user_write_auth:{wid}"
    granted = token_scopes(row["open_id"])
    snap = store.get_meta(key)
    if row["auth_message_id"] and snap is not None and granted is not None and _granted_key(granted) != snap.get("scope"):
        need = set(_scope_for(updates).split()) - {"offline_access"}
        if "bitable:app" not in granted and not need <= granted:
            lack = "、".join(sorted(need - granted))
            _fail(wid, f"他已经点过授权，令牌里还是没有 {lack}：授权卡申请的权限里缺这一项，要先在开放平台开通并加进 FULL_SCOPES", False)
            _tell_owner(f"多维表写入 #{wid}（{row['requested_by'] or row['open_id']}，{_table_desc(row)}）停了："
                        f"他点完授权还是缺 {lack}，再发卡也没用，没再发。要在开放平台开通并加进 FULL_SCOPES 后重新发起。")
            return
    mid = _send_auth(row, updates)
    store.set_meta(key, {"scope": _granted_key(granted)})
    _set(wid, status="waiting_auth", auth_message_id=mid, error=str(err) if err else None)


def _tell_owner(text):
    import os
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        return
    try:
        from .send import send_note
        send_note(chat, text, flow="odo.bitable_write", mood="")
    except Exception:
        pass


def _run(wid):
    """按当前状态往下走一步：缺授权 → 授权卡片；没确认 → 读当前值发确认卡片；已确认 → 写入并核对。"""
    row = _row(wid)
    if not row or row["status"] in FINAL or row["status"] == "running":
        return
    updates = json.loads(row["updates"])
    notify = bool(row["auth_message_id"] or row["confirm_message_id"])  # 本人已经参与过，失败要告诉他
    try:
        token = valid_token(row["open_id"])
    except Exception as e:  # 取令牌本身出错（如中转缺主人令牌）：记成失败带原因，不卡在 pending（12-02）
        _fail(wid, e, notify and not isinstance(e, OwnerAuthMissing))   # 主人的问题不去打扰他
        return
    adding = is_add(updates)
    deleting = is_delete(updates)
    splitting = is_split(updates)
    need_ok = has_scopes(row["open_id"]) if not (adding or deleting or splitting) else scopes_ok(row["open_id"], _scope_for(updates))
    if not token or not need_ok:
        _need_auth(wid, row, updates)
        return
    try:
        if not row["table_name"]:
            name = _table_name(token, row["app_token"], row["table_id"])
            if name:
                _set(wid, table_name=name)
                row = _row(wid)
        if not row["confirmed_at"]:
            plan = (_plan_add(token, row, updates) if adding else
                    _plan_delete(token, row, updates) if deleting else
                    _plan_split(token, row, updates) if splitting else _plan(token, row, updates))
            if not plan["rows"]:
                left = []
                if plan["unchanged"]:
                    left.append(f"{len(plan['unchanged'])} 行已经是要改成的值")
                if plan["absent"]:
                    left.append(f"{len(plan['absent'])} 行找不到")
                if plan["forbidden"]:
                    left.append(f"{len(plan['forbidden'])} 行没有权限看")
                left += [f"{h['label']}（{h['record_id']}）没拆，{h['why']}" for h in plan.get("held") or []]
                _set(wid, status="done", plan=_j(plan), row_count=0, ok_count=0,
                     error="没有要处理的：" + "，".join(left), finished_at=store.now())
                return
            _set(wid, plan=_j(plan), row_count=len(plan["rows"]))
            if plan.get("new_fields"):   # 加列是改同事的表结构：一律他点头，不走下面几种不发卡的
                _set(wid, status="waiting_confirm", confirm_message_id=_send_confirm(_row(wid), plan), error=None)
                return
            if splitting:   # 要改掉原来那一格，一律他点头
                _set(wid, status="waiting_confirm", confirm_message_id=_send_confirm_split(_row(wid), plan), error=None)
                return
            undo = None if adding or deleting else _restore_ok(row, plan)
            if undo:   # 只是把 Odo 自己上一次写表时表里自动化顺手改掉的格子改回原值（如补填单号后发货时间被自动化改成当天）
                _set(wid, confirmed_by=f"restore:user_writes#{undo}", confirmed_at=store.now(), status="running")
                _finish_write(wid, plan, _write(token, _row(wid), plan))
                return
            said = None if deleting else _said_ok(row, plan)
            if said:   # 值都是她自己那条消息里说的、只填空格或往后追加：她说了就是确认
                _set(wid, confirmed_by=f"msg:{said}", confirmed_at=store.now(), status="running")
                _finish_write(wid, plan, _write_add(wid, token, _row(wid), plan) if adding else _write(token, _row(wid), plan))
                return
            asked = None if deleting else _asked_ok(row, plan)
            if asked:   # 她明确让补的，值是系统里查来的，只填空格、加新行、往后追加
                _set(wid, confirmed_by=f"asked:{asked}", confirmed_at=store.now(), status="running")
                _finish_write(wid, plan, _write_add(wid, token, _row(wid), plan) if adding else _write(token, _row(wid), plan))
                return
            prof = None if adding or deleting else _auto_profile(row, plan)
            if prof:  # 接了「约定列自动填」的才会走到这里（底座的 _auto_profile 一律返回 None）：不发确认卡
                _set(wid, confirmed_by=f"auto:sheet_profile#{prof['id']}", confirmed_at=store.now(), status="running")
                _finish_write(wid, plan, _write(token, _row(wid), plan))
                return
            send_fn = _send_confirm_add if adding else (_send_confirm_delete if deleting else _send_confirm)
            mid = send_fn(_row(wid), plan)
            _set(wid, status="waiting_confirm", confirm_message_id=mid, error=None)
            return
        plan = json.loads(row["plan"])
        _set(wid, status="running", error=None)
        result = (_write_add(wid, token, row, plan) if adding else
                  _write_delete(token, row, plan) if deleting else
                  _write_split(wid, token, row, plan) if splitting else _write(token, row, plan))
    except FeishuError as e:
        if e.code in TOKEN_INVALID:
            drop_token(row["open_id"])
            _need_auth(wid, _row(wid), updates, e)
        elif e.code in SCOPE_MISSING:
            _need_auth(wid, _row(wid), updates, e)
        elif e.code in NO_PERMISSION:
            _fail(wid, f"你对这张表没有编辑权限（{e}）", notify)
        else:
            _fail(wid, e, notify)
        return
    except WriteError as e:
        _fail(wid, e, notify)
        return
    _finish_write(wid, plan, result)


def _restore_ok(row, plan, days=7):
    """每一处改动都是把 Odo 近几天在同一张表上写完后、表里自动化顺手改掉的格子（result.side_effects）原样改回：
    格子现在还是自动化改成的值，要写的正是改之前的值。是就返回那次写的 id，否则 None。
    改回自己写表带出来的副作用，不用再请她点卡。"""
    try:
        since = store.now() - days * 86400
        rows = store.db().execute(
            """SELECT id, result FROM user_writes WHERE open_id=? AND app_token=? AND table_id=? AND id<>?
                 AND status IN ('done','partial') AND created_at>=? AND result LIKE '%side_effects%' ORDER BY id DESC""",
            (row["open_id"], row["app_token"], row["table_id"], row["id"], since)).fetchall()
        side = {}
        for w in rows:
            for x in (json.loads(w["result"] or "{}").get("side_effects") or []):
                side.setdefault((x.get("record_id"), x.get("field")), (w["id"], x))
        if not plan.get("rows"):
            return None
        hit = None
        for r in plan["rows"]:
            for c in r["changes"]:
                got = side.get((r["record_id"], c["field"]))
                if not got:
                    return None
                wid, x = got
                t = c.get("type")
                if plain(x.get("after"), t) != plain(c["before"], t) or plain(x.get("before"), t) != plain(c["after"], t):
                    return None
                hit = hit or wid
        return hit
    except Exception:
        return None


def _said_ok(row, plan):
    """--said 给的那条是本人发的，每一处改动都只填空格子或往后追加，新写进去的字都在她那条消息里：返回消息号，否则 None。
    没有报错就照她说的办，不反复确认：她说「C30 填 61200」，就直接填。"""
    mid = row["said_message"] if "said_message" in row.keys() else None
    if not mid or not plan.get("rows"):
        return None
    try:
        from . import msginfo
        m = msginfo.info(mid)
        if not m.get("found") or m.get("deleted") or m.get("sender_open_id") != row["open_id"]:
            return None
        added = []
        for r in plan["rows"]:
            if plan.get("add"):   # 加行：每一格都要在她那条消息里；查重在 _plan_add 已经过了
                cells = [(plain(v, plan["field_types"].get(f)) or "").strip() for f, v in r["fields"].items()]
                if not all(cells):
                    return None
                added += cells
                continue
            for c in r["changes"]:
                before, after = (plain(c["before"], c.get("type")) or "").strip(), (plain(c["after"], c.get("type")) or "").strip()
                if before and not after.startswith(before):
                    return None   # 要盖掉表里已有的字：照旧发卡
                if after[len(before):].strip():
                    added.append(after[len(before):])
        if not added or not msginfo.info(mid, " ".join(added)).get("contains"):
            return None
        return mid
    except Exception:
        return None


def _asked_ok(row, plan):
    """--asked 给的那条是本人明确让补表的（「把 11 月到现在的补了就行」），这次只加新行、填空格、往后追加单号，
    同一句话累计不超过 ASKED_ROWS 行：返回消息号，否则 None（照旧发卡）。
    不然她说了两遍让补，卡挂着没点，表就一直没补。"""
    mid = row["asked_message"] if "asked_message" in row.keys() else None
    if not mid or not plan.get("rows"):
        return None
    try:
        from . import msginfo
        if not msginfo.asked(mid, row["open_id"]):
            return None
        for r in plan["rows"] if not plan.get("add") else []:
            for c in r["changes"]:
                before, after = (plain(c["before"], c.get("type")) or "").strip(), (plain(c["after"], c.get("type")) or "").strip()
                if not after or before and not (after.startswith(before) and not (after[len(before):][:1] or "x").isalnum()):
                    return None   # 盖掉、清空已有的字，或只是把原来的号接长了：照旧发卡
        used = store.db().execute("SELECT COALESCE(SUM(row_count), 0) FROM user_writes WHERE asked_message=? AND id<>? "
                                  "AND confirmed_by=?", (mid, row["id"], f"asked:{mid}")).fetchone()[0]
        return mid if used + len(plan["rows"]) <= ASKED_ROWS else None
    except Exception:
        return None


def _auto_profile(row, plan):
    return None   # 底座不带表登记（约定列自动填）：一律发确认卡


def _finish_write(wid, plan, result):
    row = _row(wid)
    status = "done" if not result["mismatch"] and not result["conflict"] else "partial"
    if not result["verified"] and (result["mismatch"] or result["conflict"]) and not plan.get("add"):
        status = "partial" if plan.get("split") and result["written"] else "failed"   # 加行不算失败：行已经在表里了，只是有几格不对，写成没加成会让人再加一遍
    if status == "done" and str(row["confirmed_by"] or "").startswith(("auto:", "msg:", "asked:", "restore:")):
        # 约定列自动填、全部对上：不另发卡打扰她，Codex 回她时一句带过
        _set(wid, status=status, result=_j(result), ok_count=len(result["verified"]), finished_at=store.now())
        return
    try:
        fn = (_send_result_add if plan.get("add") else _send_result_delete if plan.get("delete") else
              _send_result_split if plan.get("split") else _send_result)
        mid = fn(row, plan, result)
    except Exception as e:  # 卡片没发出去不影响写入结果的记录
        mid, result["card_error"] = None, str(e)
    _set(wid, status=status, result=_j(result), ok_count=len(result["verified"]), result_message_id=mid,
         finished_at=store.now())


def _plan_delete(token, row, updates):
    fields = {f["field_name"]: f for f in list_fields(token, row["app_token"], row["table_id"])}
    primary = next((f["field_name"] for f in fields.values() if f.get("is_primary")), None)
    ids = [u["record_id"] for u in updates]
    got, absent, forbidden = batch_get(token, row["app_token"], row["table_id"], ids)
    rows = []
    for u in updates:
        cur = got.get(u["record_id"])
        if cur is None:
            continue
        label = u.get("label") or (plain(cur.get(primary), fields[primary].get("type")) if primary else "") or u["record_id"]
        preview = {f: cur[f] for f in list(cur.keys())[:8] if plain(cur.get(f), (fields.get(f) or {}).get("type"))}
        rows.append({"record_id": u["record_id"], "label": label, "preview": preview, "changes": []})
    return {"delete": True, "rows": rows, "unchanged": [], "absent": absent, "forbidden": forbidden,
            "field_types": {f: v.get("type") for f, v in fields.items()}}


def _send_confirm_delete(row, plan):
    from .choices import send_choice_card
    types = plan["field_types"]
    def lines(r):
        return [f"<font color='grey'>{f}</font>　{_clip(plain(v, types.get(f)), 80)}" for f, v in (r.get("preview") or {}).items()]
    # 一行一个折叠块，标题是名字
    blocks = [_panel(f"**{_clip(r['label'], 40)}**（{r['record_id']}）", lines(r)) for r in plan["rows"]]
    body = [f"<font color='grey'>用你的身份从{_table_desc(row)}删除 · {row['reason']}</font>", *blocks]
    if row["notice"]:
        body.append(_notice_md(row["notice"]))
    d = send_choice_card(row["open_id"], confirmtitle.delete(plan["rows"], row["table_name"] or "这张表"), body,
                         [{"label": "确认删除", "value": CONFIRM, "type": "danger"},
                          {"label": "先不删", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]], tag=("待确认", "blue"))
    return d.get("message_id")


def _write_delete(token, row, plan):
    ids = [r["record_id"] for r in plan["rows"]]
    deleted = batch_delete(token, row["app_token"], row["table_id"], ids)
    if row["settle"]:
        time.sleep(row["settle"])
    still_there, absent, _ = batch_get(token, row["app_token"], row["table_id"], ids)
    verified = [rid for rid in ids if rid in absent or rid not in still_there]
    mismatch = [{"record_id": rid, "reason": "删除后仍能读回"} for rid in ids if rid in still_there]
    return {"written": deleted, "verified": verified, "mismatch": mismatch, "conflict": [], "side_effects": []}


def _send_result_delete(row, plan, result):
    if not result["mismatch"]:
        title = f"已删好 {_table_desc(row)} {len(result['verified'])} 行"
        updated = _update_confirm_done(row, title, f"**已删除** · {len(result['verified'])} 行已清空并核对", [], tag=("已删除", "green"))
        if updated:
            return updated
        lines = [f"**{_table_desc(row)}** 已删除 {len(result['verified'])} 行并核对清空"]
        d = send_card(row["open_id"], title, lines, row["identity"], row["flow"], template="green", to_type="open_id")
    else:
        lines = [f"删了 {len(result['verified'])} 行，仍有 {len(result['mismatch'])} 行未清空，请进表核对"]
        updated = _update_confirm_done(row, f"{_table_desc(row)} 删除未全部生效", lines[0], [], tag=("要看一下", "orange"), template="orange")
        if updated:
            return updated
        d = send_card(row["open_id"], f"{_table_desc(row)} 删除未全部生效", lines,
                      row["identity"], row["flow"], template="orange", to_type="open_id")
    return d.get("message_id")


def _norm_deletes(items):
    if isinstance(items, dict):
        items = items.get("records") or items.get("rows") or []
    out, seen = [], set()
    for x in items:
        if isinstance(x, str):
            rid, label = x.strip(), None
        else:
            rid = str((x or {}).get("record_id") or "").strip()
            label = (x or {}).get("label")
        if not rid or not rid.startswith("rec"):
            raise ValueError(f"record_id 不对：{x!r}")
        if rid in seen:
            raise ValueError(f"{rid} 重复了")
        seen.add(rid)
        item = {"record_id": rid, "delete": True}
        if label:
            item["label"] = str(label)
        out.append(item)
    if not out:
        raise ValueError("没有要删的 record_id")
    if len(out) > INLINE_ROWS:
        raise ValueError(f"一次最多删 {INLINE_ROWS} 行，卡片里才列得全")
    return out


def user_bitable_delete(open_id, app_token, table_id, records, reason, flow, identity, requested_by=None,
                        table_name=None, notice=None, settle=3):
    """以 open_id 这个人的身份删除多维表格行：先读回原行发确认卡片，本人确认后删除并读回核对已清空"""
    return _start(open_id, app_token, table_id, _norm_deletes(records), reason, flow, identity, requested_by,
                  table_name, notice, settle)


def _norm_updates(updates):
    if isinstance(updates, dict):
        updates = updates.get("updates") or updates.get("records") or []
    out, seen = [], set()
    for u in updates:
        rid = (u or {}).get("record_id")
        if not rid or not str(rid).startswith("rec"):
            raise ValueError(f"record_id 不对：{u!r}")
        if not isinstance(u.get("fields"), dict) or not u["fields"]:
            raise ValueError(f"{rid} 没有要改的字段")
        if rid in seen:
            raise ValueError(f"{rid} 重复了")
        seen.add(rid)
        item = {"record_id": rid, "fields": u["fields"]}
        if u.get("label"):
            item["label"] = str(u["label"])
        out.append(item)
    if not out:
        raise ValueError("updates 是空的")
    return out


def _norm_new_fields(new, ups):
    """[{"name": "播放数（采集）", "type": "数字"}] → 建列要的样子；每一列都要有值要填，免得给同事的表留一列空的"""
    out, seen = [], set()
    for n in new:
        name, kind = str((n or {}).get("name") or "").strip(), str((n or {}).get("type") or "").strip()
        if not name:
            raise ValueError(f"new_fields 里有一列没写 name：{n!r}")
        if kind not in NEW_FIELD_TYPES:
            raise ValueError(f"「{name}」的 type 只能是：{'、'.join(NEW_FIELD_TYPES)}")
        if name in seen:
            raise ValueError(f"「{name}」重复了")
        seen.add(name)
        vals = [u["fields"][name] for u in ups if u["fields"].get(name) not in (None, "")]
        if not vals:
            raise ValueError(f"「{name}」没有要填的值，先别加这一列")
        ftype, prop = NEW_FIELD_TYPES[kind]
        if ftype == 2 and any(isinstance(v, float) and not v.is_integer() for v in vals):
            prop = {"formatter": "0.00"}
        out.append({"name": name, "type": ftype, "type_name": kind, "property": prop})
    if len(out) > MAX_NEW_FIELDS:
        raise ValueError(f"一次最多加 {MAX_NEW_FIELDS} 列")
    for u in ups:   # 查不到的留空：新列本来就是空的，不用写
        u["fields"] = {f: v for f, v in u["fields"].items() if f not in seen or v not in (None, "")}
    ups = [u for u in ups if u["fields"]]
    return [dict(ups[0], new_fields=out), *ups[1:]]


def user_bitable_update(open_id, app_token, table_id, updates, reason, flow, identity, requested_by=None,
                        table_name=None, notice=None, settle=5, offer_autofill=False, said_message=None, asked_message=None):
    """以 open_id 这个人的身份改多维表格。updates = [{record_id, fields, label?}]，返回 get_write 的结果。

    label：这一行在卡片里怎么称呼（不给就用主字段的值）。notice：写在确认卡片里的联动提示，只许一句（check_notice）。
    settle：写完等几秒再读回核对，让表里的自动化跑完，联动变化才看得到。
    offer_autofill：留给「约定列自动填」的接入用；底座不带表登记，传了也照常发确认卡。
    said_message：她让填的那条消息。要写的字都在那条里、只填空格或往后追加，直接写、读回，不发卡。
    updates 写成 {"new_fields": [{name, type}], "updates": […]}：先加这些普通列再填，一律发确认卡。
    """
    ups = _norm_updates(updates)
    if isinstance(updates, dict) and updates.get("new_fields"):
        ups = _norm_new_fields(updates["new_fields"], ups)
    return _start(open_id, app_token, table_id, ups, reason, flow, identity, requested_by,
                  table_name, notice, settle, offer_autofill, said_message, asked_message)


def _norm_adds(rows, unique):
    if isinstance(rows, dict):
        rows = rows.get("rows") or rows.get("records") or []
    unique = [f.strip() for f in unique or [] if f and f.strip()]
    if not unique:
        raise ValueError("要给查重字段（unique），例如 姓名、E-mail")
    out = []
    for r in rows:
        if (r or {}).get("record_id"):
            raise ValueError("加行不带 record_id；改已有的行用 bitable-update")
        if not isinstance((r or {}).get("fields"), dict) or not r["fields"]:
            raise ValueError("有一行没有要填的字段")
        item = {"fields": {f: v for f, v in r["fields"].items() if v not in (None, "", [])}, "unique": unique}
        if not item["fields"]:
            raise ValueError("有一行没有要填的字段")
        if r.get("label"):
            item["label"] = str(r["label"])
        out.append(item)
    if not out:
        raise ValueError("rows 是空的")
    if len(out) > MAX_ADD:
        raise ValueError(f"一次最多加 {MAX_ADD} 行，卡片里才列得全")
    return out


def user_bitable_add(open_id, app_token, table_id, rows, unique, reason, flow, identity, requested_by=None,
                     table_name=None, notice=None, settle=5, said_message=None, asked_message=None):
    """以 open_id 这个人的身份往多维表格加新行：rows = [{fields, label?}]，unique 是查重字段名。返回 get_write 的结果。
    said_message：她让加的那条消息。每一格都在那条里、查重也没撞上，直接加、读回，不发卡。
    asked_message：她明确让补表的那条，值是系统里查来的，见 _asked_ok。"""
    return _start(open_id, app_token, table_id, _norm_adds(rows, unique), reason, flow, identity, requested_by,
                  table_name, notice, settle, said_message=said_message, asked_message=asked_message)


def _start(open_id, app_token, table_id, ups, reason, flow, identity, requested_by, table_name, notice, settle, offer_autofill=False,
           said_message=None, asked_message=None):
    if not open_id or not open_id.startswith("ou_"):
        raise ValueError("open_id 应以 ou_ 开头")
    if not reason:
        raise ValueError("要写清楚为什么改（reason），会写在确认卡片里")
    if not identity:
        raise ValueError("要写明这次 Odo 的身份（identity）")
    if not app_token or not table_id:
        raise ValueError("要给 app_token 和 table_id")
    notice = check_notice(notice)
    cur = store.db().execute(
        """INSERT INTO user_writes(open_id, app_token, table_id, table_name, updates, reason, notice, flow,
             requested_by, identity, settle, status, created_at, offer_autofill, said_message, asked_message)
           VALUES(?,?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?, ?, ?)""",
        (open_id, app_token, table_id, table_name, _j(ups), reason, notice, flow, requested_by, identity,
         int(settle or 0), store.now(), 1 if offer_autofill else None, (said_message or "").strip() or None,
         (asked_message or "").strip() or None))
    store.db().commit()
    wid = cur.lastrowid
    with _run_lock:
        _run(wid)
    return get_write(wid)


def _writing(message_id, row):
    """点了确认、正在写：标题栏标「写入中」（待确认 → 写入中 → 已写入）"""
    from .choices import CALLBACK_GAP, chooser, update_progress
    time.sleep(CALLBACK_GAP)
    who = chooser(message_id)
    update_progress(message_id, [f"<font color='grey'>{who + ' ' if who else ''}确认了，正在写…</font>"], row["flow"], tag=("写入中", "orange"))


def on_choice(message_id):
    """确认卡片被点了（choices 收到 card.action.trigger 后调用）。"""
    row = store.db().execute("SELECT * FROM user_writes WHERE confirm_message_id=?", (message_id,)).fetchone()
    if not row:
        return
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != row["open_id"]:
        return
    with _run_lock:
        if c["value"] == CONFIRM:
            cur = store.db().execute(
                "UPDATE user_writes SET confirmed_by=?, confirmed_at=? WHERE id=? AND status='waiting_confirm' "
                "AND confirmed_at IS NULL", (c["operator"], c.get("chosen_at") or store.now(), row["id"]))
            store.db().commit()
            if cur.rowcount:
                _writing(message_id, row)
                _run(row["id"])
        else:
            store.db().execute("UPDATE user_writes SET status='cancelled', finished_at=? WHERE id=? "
                               "AND status='waiting_confirm'", (store.now(), row["id"]))
            store.db().commit()


def resume(open_id):
    """授权完成后，把这个人等着授权的写入接着跑。"""
    ids = [r[0] for r in store.db().execute(
        "SELECT id FROM user_writes WHERE open_id=? AND status='waiting_auth' ORDER BY id", (open_id,))]
    with _run_lock:
        for wid in ids:
            try:
                _run(wid)
            except Exception as e:
                _fail(wid, e, True)


LOST_START = "Odo 重启时打断了，这次没写；要写的话重新发起"


def recover(boot=None):
    """serve 启动时：停在 running 的只读回核对、不重写（重写可能再触发表里的自动化）；
    serve 停着时被点了确认的接着写。这次启动（boot）之前登记、还没开始写也没发卡的收成失败：发起的那轮当场看得到报错、
    会自己重来，这里再写就重复了。"""
    if boot:
        store.db().execute("UPDATE user_writes SET status='failed', error=?, finished_at=? WHERE status='pending' AND created_at<?",
                           (LOST_START, store.now(), boot))
        store.db().commit()
    with _run_lock:
        for row in store.db().execute("SELECT * FROM user_writes WHERE status='running' ORDER BY id").fetchall():
            try:
                token = valid_token(row["open_id"])
                if not token:
                    raise WriteError("写到一半我这边断了一下，授权也过期了，写没写进去得到表里看一眼")
                plan = json.loads(row["plan"])
                if plan.get("delete"):
                    ids = [r["record_id"] for r in plan["rows"]]
                    still, absent, _ = batch_get(token, row["app_token"], row["table_id"], ids)
                    verified = [rid for rid in ids if rid in absent or rid not in still]
                    mismatch = [{"record_id": rid, "reason": "删除后仍能读回"} for rid in ids if rid in still]
                    _finish_write(row["id"], plan, {"written": None, "verified": verified, "mismatch": mismatch,
                                                    "conflict": [], "side_effects": [],
                                                    "note": "删到一半我这边断了一下，没敢再删一遍，回头核对了现在的状态"})
                    continue
                if plan.get("split"):   # 能接着做：已经加上的新行按内容认得出来，不会加第二遍
                    _finish_write(row["id"], plan, dict(_write_split(row["id"], token, row, plan), note="拆到一半我这边断了一下，接着拆完的"))
                    continue
                if plan.get("add"):   # 加行绝不重来，重来就是两行
                    if not all(r["record_id"] for r in plan["rows"]):
                        raise WriteError("加到一半我这边断了一下，加没加进去得到表里看一眼")
                    verified, mismatch, side = _verify_add(token, row, plan)
                    _finish_write(row["id"], plan, {"written": None, "verified": verified, "mismatch": mismatch,
                                                    "conflict": [], "side_effects": side,
                                                    "note": "加到一半我这边断了一下，没再加一遍，回头看了下表里现在的值"})
                    continue
                verified, mismatch, side = _verify(token, row, plan, {r["record_id"]: r.get("snapshot") or {}
                                                                     for r in plan["rows"]})
                _finish_write(row["id"], plan, {"written": None, "verified": verified, "mismatch": mismatch,
                                                "conflict": [], "side_effects": side,
                                                "note": "写到一半我这边断了一下，没敢再写一遍，回头看了下表里现在的值"})
            except Exception as e:
                _fail(row["id"], e, True)
        rows = store.db().execute("SELECT confirm_message_id FROM user_writes WHERE status='waiting_confirm' "
                                  "AND confirm_message_id IS NOT NULL").fetchall()
    for r in rows:
        try:
            on_choice(r[0])
        except Exception:
            pass
