"""飞书表格的通用口子：用提的人本人的身份跑 lark-cli 的多维表（base）、电子表格（sheets）命令。

为什么有它：表格的操作种类多，每多一种就开发一条命令，开发不过来；而 lark-cli（飞书官方开源的命令行）大多本来就能做。
所以多维表、电子表格都放开，用同事本人身份，改和删先确认。
要先装好 lark-cli（见 SETUP_FOR_AI.md「表格的通用口子」）；命令名单是照 1.0.100 核的，换版本先重核 _LIST、HIGH、SCOPES。

    python3 -m odo lark commands                       # 放开了哪些命令，各算哪一类
    python3 -m odo lark read --user ou_本人 --message om_他让做的那条 -- base +view-list --base-token … --table-id tbl…
    python3 -m odo lark run  --user ou_本人 --message om_他让做的那条 --file steps.json --reason … --flow … --identity … [--dry-run] [--wait 600]
    python3 -m odo lark status <id> [--wait 600] [--before]        # --before 连写之前存的原样一起给
    python3 -m odo lark list [--days 14]

steps.json（一件事的几步放一个文件，只能动同一份表）：
    {"title": "项目跟进删掉「备注」列",
     "steps": [{"say": "删掉「备注」这一列", "args": ["base", "+field-delete", "--base-token", "…", "--table-id", "tbl…", "--field-id", "备注"]}]}
say 写给他看的一句话；args 是 lark-cli 后面那一串，一个参数一项，不带 --as / --yes / --format。
每条命令怎么写：`lark-cli base +field-create --help`、`lark-cli skills read lark-base`、`lark-cli skills read lark-sheets`。

规矩：
- **身份**：只用 --user 本人的授权，--message 得是他自己 14 天内发的那条；没授权、缺权限先发授权卡，他点完自动接着办。
- **新增的直接做**（加列、加视图、加图、加子表、设格式）；**改和删先发一张确认卡**，他点了才动。一个文件里有一步要确认，就整份一起确认。
  同一条消息里 Odo 刚替他新建的表、视图、仪表盘、子表，接着往里填、调样子不用再确认；删还是要。
- **改行、加行、删行**：多维表用 bitable-update / bitable-add / bitable-delete（带查重、逐格对照），这里只许往刚新建的表里写行。
- **写前存原样**：要改、要删的先读一份存在服务端（data/lark-undo/<id>.json），存不下来就不动。点确认时再读一遍，发卡之后被人改过就停下。
- **写后读回**：每一步的 check 是 changed（变了）、unchanged（没变化，要看是不是没写进去）、gone（删掉了）、still_there（没删掉）、error（读不回来）。
- 一步没成就停，后面的不做；做到第几步都在 steps 里。同一条消息、同样的步骤不会做第二遍。
- 发消息、邮件、审批、分享和权限设置、传文件都没放开。
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from . import store
from . import identity as _identity
from .config import DATA_DIR, FEISHU_DOMAIN as DOMAIN, FULL_SCOPES, L2_OFF_MSG, L2_ON, env as _env
from .feishu import FeishuError
from .userauth import TOKEN_INVALID, drop_token, scopes_ok, send_auth_card, token_scopes, valid_token
from .usersheet import SHEET_SCOPE

log = logging.getLogger("odo")
CONFIRM, CANCEL = "confirm", "cancel"
FINAL = ("done", "partial", "failed", "cancelled")
ASKED_DAYS = 14
UNDO_DAYS = 90
OWN_TTL = 86400          # 自己刚建的东西，一天内接着调不用再确认
MAX_STEPS = 40
ROW_CAP = 4000           # 存原样时一列 / 一张表最多读这么多行，再多不替他删
TIMEOUT = 180
SETTLE = 2
RETRY = (1, 3, 8)
MORE = ("--max-chars", "5000000")     # 存原样时一次读全，默认 50 万字就截
CARD_STEPS = 10          # 确认卡上直接列几步，再多折起来
OUT_MAX = 6000           # 每一步的返回、读回最多给 Codex 看这么多字，全文在库里
READING, ADD, CHANGE, DELETE = "read", "add", "change", "delete"

_LIST = {
    "base": {
        READING: "base-get table-list table-get table-copy-status field-list field-get field-search-options field-extension-get "
                 "record-list record-get record-search data-query url-resolve "
                 "view-list view-get view-get-card view-get-filter view-get-group view-get-sort view-get-timebar view-get-visible-fields "
                 "dashboard-list dashboard-get dashboard-block-list dashboard-block-get dashboard-block-get-data "
                 "form-list form-get form-questions-list",
        ADD: "base-create base-copy table-create table-copy field-create view-create dashboard-create dashboard-block-create "
             "form-create form-questions-create",
        CHANGE: "table-update field-update field-extension-update-cells record-batch-create record-batch-update "
                "view-rename view-set-card view-set-filter view-set-group view-set-sort view-set-timebar view-set-visible-fields "
                "dashboard-update dashboard-arrange dashboard-block-update form-update form-questions-update",
        DELETE: "table-delete field-delete view-delete dashboard-delete dashboard-block-delete form-delete form-questions-delete",
    },
    "sheets": {
        READING: "workbook-info sheet-info cells-get cells-search csv-get table-get dropdown-get chart-list cond-format-list "
                 "cond-format-result-get filter-list filter-view-list float-image-list pivot-list sparkline-list formula-verify "
                 "history-list revision-get",
        ADD: "workbook-create sheet-create sheet-copy cells-set-style cells-batch-set-style rows-resize cols-resize dim-freeze "
             "dim-insert dim-group dim-ungroup sheet-set-tab-color sheet-show-gridline sheet-hide-gridline "
             "chart-create chart-create-basic batch-chart-create cond-format-create filter-view-create sparkline-create",
        CHANGE: "cells-set csv-put table-put cells-replace cells-merge cells-unmerge styles-put range-copy range-fill range-move "
                "range-sort dim-move dim-hide dim-unhide dropdown-set dropdown-update chart-update chart-data-update "
                "chart-config-update batch-chart-update cond-format-update filter-create filter-update filter-view-update "
                "float-image-update pivot-create pivot-update sparkline-update sheet-rename sheet-move sheet-hide sheet-unhide",
        DELETE: "sheet-delete dim-delete cells-clear cells-batch-clear dropdown-delete chart-delete cond-format-delete "
                "filter-delete filter-view-delete float-image-delete pivot-delete sparkline-delete",
    },
}
KINDS = {(d, "+" + c): k for d, ks in _LIST.items() for k, cs in ks.items() for c in cs.split()}
# lark-cli 标了 high-risk-write、不带 --yes 不执行的（1.0.100 逐条查的）
HIGH = {(d, c) for (d, c), k in KINDS.items() if k == DELETE} | {("base", "+field-update"), ("base", "+field-extension-update-cells")}
ROWS = {"+record-batch-create": "往已有的表加行用 bitable-add（带查重）", "+record-batch-update": "改已有的行用 bitable-update（逐格对照）"}
INSTEAD = {"+record-delete": "删行用 bitable-delete", "+record-upsert": "加行用 bitable-add，改行用 bitable-update",
           "+workflow-create": "建自动化用 bitable-workflow-create", "+workflow-update": "改自动化用 bitable-workflow-update",
           "+workflow-disable": "关自动化用 bitable-workflow-disable", "+batch-update": "把里面的每一步拆开写进 steps",
           "+cells-set-image": "往格子里贴图用 sheet-update --image"}
# 身份、确认、读写本机文件都由这里管；jq 能读环境变量（令牌在里面），不放
DENY_FLAGS = {"--as", "--profile", "--yes", "--dry-run", "--format", "--jq", "--output", "--output-path", "--overwrite", "--file",
              "--image", "--user", "--print-schema", "--print-example", "--flag-name"}
CREATED = {"+field-create": r"fld\w+", "+base-create": r"\w{20,}", "+base-copy": r"\w{20,}", "+workbook-create": r"\w{20,}", "+table-create": r"tbl\w+",
           "+table-copy": r"tbl\w+", "+view-create": r"vew\w+", "+form-create": r"vew\w+", "+dashboard-create": r"blk\w+",
           "+dashboard-block-create": r"cht\w+", "+sheet-create": r"\w+", "+sheet-copy": r"\w+"}
_CREATED_KEYS = {"+base-create": {"base_token"}, "+base-copy": {"base_token"}, "+workbook-create": {"spreadsheet_token"},
                 "+sheet-create": {"sheet_id"}, "+sheet-copy": {"sheet_id"}}
OWN_FLAGS = ("--table-id", "--field-id", "--view-id", "--dashboard-id", "--block-id", "--form-id", "--sheet-id")
# 一条命令里还会写到别的子表：只有整份文件都是刚建的才算自己的
NEVER_OWN = {"+range-move", "+range-copy", "+batch-chart-update", "+table-put", "+dropdown-update", "+styles-put", "+pivot-create"}
# 要的权限跟「base:<名词>:<动词>」对不上的（拿 lark-cli 1.0.100 逐条核的）
SCOPES = {"base-get": "base:app:read", "base-copy": "base:app:copy", "base-create": "base:app:create base:table:create base:table:update base:table:delete",
          "table-get": "base:table:read base:field:read base:view:read", "table-copy-status": "base:table:create",
          "table-create": "base:table:create base:field:create base:field:update base:view:write_only",
          "form-questions-create": "base:form:update", "form-questions-delete": "base:form:update",
          "url-resolve": "", "data-query": "", "field-extension-get": "", "field-extension-update-cells": ""}
NO_PERMISSION = {91403, 1254302, 800004135, 131006, 1310213, 40403}      # 40403：电子表格只能看的，存原样读历史版本时就报，还没发卡
SCOPE_MISSING = {99991679}
EMPTY = (None, "", [], False)
BUSY = {99991400, 1254290, 1254291, 1254607}     # 限流、写冲突：没执行，等一下再来
VOLATILE = {"rev", "revision", "modified_time", "has_more", "timezone", "warning_message", "approx_char_count", "query_context", "log_id"}


class LarkError(RuntimeError):
    def __init__(self, message, code=None, kind=None, scopes=()):
        super().__init__(message)
        self.code, self.kind, self.scopes = code, kind, list(scopes or ())


def _j(v):
    return json.dumps(v, ensure_ascii=False)


# ---------------- 认命令 ----------------
def flags_of(args):
    """args 里的 --参数 → 值的列表；不合规矩的直接报错"""
    out, i = {}, 2
    while i < len(args):
        a = args[i]
        if not a.startswith("--"):
            raise ValueError(f"「{a[:40]}」前面缺参数名，args 要写成 [\"--table-id\", \"tbl…\"] 这样一对一对的")
        name, eq, val = a.partition("=")
        if name in DENY_FLAGS or name == "--help":
            raise ValueError(f"{name} 不用写，也不能写：身份、确认、输出格式由 Odo 管，本机文件不能带")
        if not eq and i + 1 < len(args) and not args[i + 1].startswith("--"):
            i += 1
            val, eq = args[i], "="
        if eq and (val == "-" or val.startswith("@")):
            raise ValueError(f"{name} 要直接写内容，不能写 @文件 或 -")
        out.setdefault(name, []).append(val if eq else True)
        i += 1
    return out


def canon(args):
    """一律写成 --参数=值 再交给 lark-cli：两边认得一样，值里夹带不了别的参数（-q 能读环境变量里的令牌）"""
    return [*args[:2], *(k if v is True else f"{k}={v}" for k, vs in flags_of(args).items() for v in vs)]


def kind_of(args):
    """这条是读、新增、改还是删；没放开的报错"""
    if not isinstance(args, list) or len(args) < 2 or not all(isinstance(a, str) for a in args):
        raise ValueError("args 要是一串文字，开头是 base 或 sheets，接着是 +命令")
    k = KINDS.get((args[0], args[1]))
    if not k:
        tip = INSTEAD.get(args[1])
        raise ValueError(f"没放开 {args[0]} {args[1]}" + (f"：{tip}" if tip else "，能用的看 `python3 -m odo lark commands`"))
    flags_of(args)
    return k


def _one(flags, *names):
    for n in names:
        v = (flags.get(n) or [None])[0]
        if isinstance(v, str) and v:
            return v
    return None


def doc_of(args):
    """这条动的是哪份表：("base", token) / ("sheets", token 或链接)；新建文件的返回 None"""
    f = flags_of(args)
    if args[0] == "base":
        t = _one(f, "--base-token")
        return ("base", t) if t else None
    t = _one(f, "--spreadsheet-token")
    if t:
        return "sheets", t
    url = _one(f, "--url")
    m = re.search(r"/sheets/(\w+)", url or "")
    return ("sheets", m.group(1) if m else url) if url else None


def _is_own(args, made):
    """动的是不是同一条消息里刚新建的东西"""
    d, f = doc_of(args), flags_of(args)
    if not d:
        return False
    if d[1] in made:
        return True
    if args[1] in NEVER_OWN or "--writes" in f or \
            any("!" in str(v) for k in ("--range", "--ranges", "--start-cell", "--copy-to-range") for v in f.get(k, [])):
        return False
    keys = ("--table-id",) if args[1] in ROWS else OWN_FLAGS
    return any(f"{d[1]}/{_one(f, k)}" in made for k in keys if _one(f, k))


def need_scopes(args):
    """这条要的用户权限；空的是说不准，等飞书报缺哪项再要"""
    if args[0] != "base":
        w = "sheets:spreadsheet:write_only"
        return SHEET_SCOPE if KINDS[(args[0], args[1])] == READING else f"{w} sheets:spreadsheet:create" if args[1] == "+workbook-create" else w
    cmd, k = args[1][1:], KINDS[(args[0], args[1])]
    if cmd in SCOPES:
        return SCOPES[cmd]
    noun = cmd.split("-")[0]
    if noun == "view":
        return "base:view:read" if k == READING else "base:view:write_only"
    if noun == "record":
        return {"record-list": "base:record:read", "record-get": "base:record:read", "record-search": "base:record:read",
                "record-batch-create": "base:record:create", "record-batch-update": "base:record:update"}.get(cmd, "")
    verb = "read" if k == READING else "delete" if k == DELETE else "create" if re.search(r"create|copy", cmd) else "update"
    return f"base:{noun}:{verb}"


# ---------------- 跑 lark-cli ----------------
def _bin():
    p = os.environ.get("ODO_LARK_CLI") or shutil.which("lark-cli")
    if not p:
        raise LarkError("跑命令的这台机器没装 lark-cli：照 SETUP_FOR_AI.md「表格的通用口子」装")
    return p


def _parse(text):
    i = (text or "").find("{")
    if i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[i:])[0]
    except ValueError:
        return None


def _exec(argv, token):
    """起 lark-cli：令牌只放在这一次的环境里，配置目录是临时空的，不带应用密钥"""
    with tempfile.TemporaryDirectory(prefix="odo-lark-") as d:
        e = {"PATH": os.environ.get("PATH", ""), "HOME": d, "LARKSUITE_CLI_CONFIG_DIR": d, "LARKSUITE_CLI_BRAND": "feishu",
             "LARKSUITE_CLI_APP_ID": _env("FEISHU_APP_ID"), "LARKSUITE_CLI_USER_ACCESS_TOKEN": token,
             "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1", "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1"}
        try:
            p = subprocess.run(argv, cwd=d, env=e, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise LarkError("飞书太久没回，不确定这一步做没做成", kind="timeout")
    return p.returncode, p.stdout.replace(token, "***"), p.stderr.replace(token, "***")


def call(token, args, dry=False):
    """跑一条，返回 data；飞书没收下就抛 LarkError"""
    argv = [_bin(), *canon(args), "--as", "user"]
    if args[1] in ("+record-list", "+record-get", "+record-search"):
        argv += ["--format", "json"]      # 默认会把结果写成文件
    if dry:
        argv.append("--dry-run")
    elif (args[0], args[1]) in HIGH:
        argv.append("--yes")
    for wait in (*RETRY, None):
        code, out, err = _exec(argv, token)
        d = _parse(out) or _parse(err)
        if d and d.get("ok"):
            return d.get("data") or {}
        e = (d or {}).get("error") or {}
        net = e.get("type") == "network"
        if (e.get("code") in BUSY or net and (dry or KINDS[(args[0], args[1])] == READING)) and wait is not None:
            time.sleep(wait)
            continue
        msg = e.get("message") or (err or out).strip()[:400] or f"lark-cli 退出码 {code}"
        if net:
            raise LarkError(f"飞书那边断了一下，不确定这一步做没做成（{msg[:200]}）", kind="timeout")
        kind = "auth" if e.get("type") == "authentication" or e.get("code") in TOKEN_INVALID else \
            "scope" if e.get("subtype") == "missing_scope" or e.get("code") in SCOPE_MISSING else \
            "permission" if e.get("code") in NO_PERMISSION or e.get("type") == "permission" else None
        if e.get("hint") and kind not in ("auth", "scope"):      # 缺授权时它教人跑 lark-cli auth login，照做就成了别的身份；授权只走 Odo 的卡
            msg += f"（{str(e['hint'])[:400]}）"
        raise LarkError(msg, e.get("code"), kind, e.get("missing_scopes"))


# ---------------- 写前存原样 ----------------
def _base_loc(f, *names):
    out = []
    for n in ("--base-token", *names):
        v = _one(f, n)
        if v:
            out += [n, v]
    return out


def _sheet_loc(f, sheet=True):
    out = []
    for n in ("--spreadsheet-token", "--url", *(("--sheet-id", "--sheet-name") if sheet else ())):
        v = _one(f, n)
        if v:
            out += [n, v]
    return out


def reads_of(args):
    """动之前要存哪几份：[(名字, 读的命令, 点确认时要不要比)]；名字以 rows 开头的按页读全"""
    dom, cmd = args[0], args[1]
    f, c = flags_of(args), cmd[1:]
    if dom == "base":
        T = _base_loc(f, "--table-id")
        if c in ("field-update", "field-delete"):
            F = _one(f, "--field-id")
            return [("field", ["base", "+field-get", *T, "--field-id", F or ""], True),
                    ("rows", ["base", "+record-list", *T, "--field-id", F or ""], c == "field-delete")]
        if c == "field-extension-update-cells":
            return [("rows", ["base", "+record-list", *T, "--field-id", _one(f, "--field-id") or ""], False)]
        if c == "table-update":
            return [("table", ["base", "+table-get", *T], True)]
        if c == "table-delete":
            return [("table", ["base", "+table-get", *T], True), ("rows", ["base", "+record-list", *T], True)]
        if c == "record-batch-update":
            return []     # 只会写进自己刚建的表
        if c.startswith("view-"):
            V = [*T, "--view-id", _one(f, "--view-id") or ""]
            more = {"view-set-card": ["card"], "view-set-timebar": ["timebar"], "view-set-visible-fields": ["visible-fields"],
                    "view-delete": ["visible-fields"]}.get(c, [])
            return [("view", ["base", "+view-get", *V], True),
                    *[(x if c != "view-delete" else x + "?", ["base", "+view-get-" + x, *V], True) for x in more]]
        if c.startswith("dashboard-block"):
            return [("block", ["base", "+dashboard-block-get", *_base_loc(f, "--dashboard-id", "--block-id")], True)]
        if c.startswith("dashboard"):
            D = _base_loc(f, "--dashboard-id")
            return [("dashboard", ["base", "+dashboard-get", *D], True), ("blocks", ["base", "+dashboard-block-list", *D], True)]
        if c.startswith("form"):
            Q = _base_loc(f, "--table-id", "--form-id")
            return [("form", ["base", "+form-get", *Q], True), ("questions", ["base", "+form-questions-list", *Q], True)]
        return []
    S, W = _sheet_loc(f), _sheet_loc(f, False)
    out = [("history", ["sheets", "+history-list", *W], False)]     # 飞书自己的历史版本：整份表能退回到这一刻
    obj = next((x for x in ("chart", "cond-format", "filter-view", "filter", "float-image", "pivot", "sparkline")
                if c.startswith(x + "-") or c.startswith("batch-" + x)), None)
    if obj:
        if c not in ("pivot-create", "filter-create"):
            out.append((obj, ["sheets", f"+{obj}-list", *S], True))
        return out
    if re.match(r"sheet-(rename|move|hide|unhide)$", c):
        return out + [("workbook", ["sheets", "+workbook-info", *W], False)]
    if c == "sheet-delete":
        return out + [("sheet", ["sheets", "+csv-get", *S, *MORE], True)]
    r = _one(f, "--range")
    if len(S) > len(W):
        if r and re.fullmatch(r"[A-Za-z]+\d+(:[A-Za-z]+\d+)?", r):
            out.append(("cells", ["sheets", "+cells-get", *S, "--range", r, *MORE], True))
        else:
            out.append(("sheet", ["sheets", "+csv-get", *S, *MORE], c in ("dim-delete", "cells-clear")))
    return out


def _pages(token, args):
    """record-list 按页读全"""
    out, off = None, 0
    while True:
        d = call(token, [*args, "--limit", "200", "--offset", str(off)])
        if out is None:
            out = {k: d.get(k) for k in ("fields", "field_id_list", "field_type_list")}
            out.update(data=[], record_id_list=[])
        out["data"] += d.get("data") or []
        out["record_id_list"] += d.get("record_id_list") or []
        n = len(d.get("record_id_list") or [])
        off += n
        if not d.get("has_more") or not n:
            return out
        if off >= ROW_CAP:
            raise LarkError(f"超过 {ROW_CAP} 行，原样存不全，没敢动：请他在表里自己删（飞书页面能撤销）", kind="too_big")


def snapshot(token, args):
    """这一步要动的东西现在的样子；名字带 ? 的读不到就算了，别的读不到就抛"""
    def one(t):
        name, a, _ = t
        try:
            return name.rstrip("?"), _pages(token, a) if name == "rows" else call(token, a)
        except LarkError:
            if name.endswith("?"):
                return name.rstrip("?"), None
            raise
    todo = reads_of(args)
    with ThreadPoolExecutor(2) as ex:      # 并行多了飞书限流
        return dict(ex.map(one, todo))


def _clean(v):
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items() if k not in VOLATILE}
    return [_clean(x) for x in v] if isinstance(v, list) else v


def _same(args, a, b):
    def val(d, k):
        v = (d or {}).get(k)
        if k == "rows" and args[1] == "+field-delete":      # 只看这一列有内容的格子：期间别人加了空行不算动过
            return {i: x[0] for i, x in zip((v or {}).get("record_id_list") or [], (v or {}).get("data") or []) if x and x[0] not in EMPTY}
        return _clean(v)
    return all(val(a, k) == val(b, k) for k in (n.rstrip("?") for n, _, cmp in reads_of(args) if cmp))


# ---------------- 确认卡上的事实（由 Odo 从表里读，不靠 say） ----------------
def _filled(rows):
    return sum(1 for r in (rows or {}).get("data") or [] if r and r[0] not in EMPTY)


def _cells_now(cells):
    """这几格现在的内容：少的直接写出来，多的只报个数"""
    got = [str(c.get("value") if c.get("value") not in (None, "") else c["formula"]) for r in (cells or {}).get("ranges") or []
           for row in r.get("cells") or [] for c in row if isinstance(c, dict) and (c.get("value") not in (None, "") or c.get("formula"))]
    if not got:
        return "现在是空的"
    return f"现在是「{'、'.join(got)}」" if len(got) <= 3 and len("".join(got)) <= 60 else f"其中 {len(got)} 格现在有内容"


def _csv_rows(sheet):
    """有内容的行：{行号: 内容}"""
    out = {}
    for x in re.split(r"\n(?=\[row=\d+\])", (sheet or {}).get("annotated_csv") or ""):
        m = re.match(r"\[row=(\d+)\]\s*(.*)", x, re.S)
        if m and m.group(2).strip(", \n"):
            out[int(m.group(1))] = m.group(2).strip(", \n")
    return out


def _rows_now(sheet, ranges):
    """要删的这几行里现在有什么（按列删的说不出来，返回空）"""
    want = set()
    for a, b in re.findall(r"(?<![A-Za-z\d])(\d+)(?::(\d+))?", ranges):
        want |= set(range(int(a), min(int(b or a), int(a) + 100000) + 1))
    if not want:
        return ""
    got = [v for k, v in _csv_rows(sheet).items() if k in want]
    if not got:
        return "都是空行"
    first = " ".join(got[0].split())
    return f"{len(got)} 行有内容，第一行是「{first[:60] + ('…' if len(first) > 60 else '')}」"


def _field_diff(old, new, rows=None):
    """整列定义是整份换掉的，不是只改写到的那几项：少写了选项就真没了，卡上要说清"""
    try:
        new = json.loads(new or "{}")
    except ValueError:
        return ""
    out = []
    if new.get("name") and new["name"] != old.get("name"):
        out.append(f"改名「{new['name']}」")
    if new.get("type") and new["type"] != old.get("type"):
        out.append(f"类型从 {old.get('type')} 换成 {new['type']}")
    names = [[o.get("name") for o in d.get("options") or [] if isinstance(o, dict)] for d in (old, new)]
    gone, more = [x for x in names[0] if x not in names[1]], [x for x in names[1] if x not in names[0]]
    if gone:
        used = sum(1 for r in (rows or {}).get("data") or [] if r and set(gone) & set(r[0] if isinstance(r[0], list) else [r[0]]))
        out.append(f"去掉选项「{'、'.join(map(str, gone[:8]))}」" + (f"等 {len(gone)} 个" if len(gone) > 8 else "") + (f"，{used} 行正在用" if used else ""))
    if more:
        out.append(f"加选项「{'、'.join(map(str, more[:8]))}」" + (f"等 {len(more)} 个" if len(more) > 8 else ""))
    return "；".join(out)


def _wording(args):
    """要写进电子表格的新内容，照命令里的原样截一段"""
    f = flags_of(args)
    if args[1] == "+cells-replace":
        return f"「{_one(f, '--find')}」换成「{_one(f, '--replacement') or '空'}」"
    text = _one(f, "--csv")
    if not text and _one(f, "--cells"):
        try:
            text = "，".join(str(c.get("value", c.get("formula", ""))) for row in json.loads(_one(f, "--cells")) for c in row
                            if isinstance(c, dict) and ("value" in c or "formula" in c))
        except (ValueError, TypeError):
            text = None
    text = " ".join((text or "").replace("\n", "；").split())
    return "新内容：" + (text[:120] + "…" if len(text) > 120 else text) if text else ""


def _fact(args, before, names):
    f, c = flags_of(args), args[1][1:]
    if args[0] == "base":
        t = _one(f, "--table-id")
        table = f"「{names.get(t, t)}」" if t else ""
        if before.get("field"):
            old = before["field"].get("field") or {}
            diff = _field_diff(old, _one(f, "--json"), before.get("rows")) if c == "field-update" else ""
            return f"{table}的「{old.get('name') or _one(f, '--field-id')}」列，现在 {_filled(before.get('rows'))} 行有内容" + (f"；{diff}" if diff else "")
        if c == "field-extension-update-cells":
            n = len(f.get("--record-id") or []) or len((before.get("rows") or {}).get("data") or [])
            return f"{table}的「{_one(f, '--field-id')}」列，重跑 {n} 行"
        if c == "table-delete":
            return f"整张{table}表，{len((before.get('rows') or {}).get('data') or [])} 行、{len((before.get('table') or {}).get('fields') or [])} 列一起删掉"
        if before.get("view"):
            return f"{table}的视图「{(before['view'].get('view') or {}).get('name') or _one(f, '--view-id')}」"
        if before.get("block"):
            b = before["block"].get("block") or before["block"]
            return f"图「{b.get('name') or _one(f, '--block-id')}」"
        if before.get("dashboard"):
            d = before["dashboard"].get("dashboard") or before["dashboard"]
            return f"仪表盘「{d.get('name') or _one(f, '--dashboard-id')}」，{len((before.get('blocks') or {}).get('items') or d.get('blocks') or [])} 张图"
        if before.get("form"):
            d = before["form"].get("form") or before["form"]
            return f"表单「{d.get('name') or _one(f, '--form-id')}」"
        return table
    sid = _one(f, "--sheet-id", "--sheet-name")
    sheet = f"子表「{names.get(sid, sid)}」" if sid else ""
    where = _one(f, "--range", "--source-range", "--start-cell") or ""
    if not where and f.get("--ranges"):
        where = re.sub(r'[\[\]"\s]', "", str(f["--ranges"][0])).replace(",", "、")[:120]
    if before.get("cells") is not None:
        new = _wording(args)
        return f"{sheet} {where}，{_cells_now(before['cells'])}" + (f"；{new}" if new else "")
    if c == "sheet-delete":
        return f"{sheet}，{len(_csv_rows(before.get('sheet')))} 行有内容"
    if c == "dim-delete":
        now = _rows_now(before.get("sheet"), " ".join(map(str, f.get("--range", []) + f.get("--ranges", []))))
        return f"{sheet} {where}" + (f"，{now}" if now else "")
    new = _wording(args)
    return f"{sheet} {where}".strip() + (f"；{new}" if new else "")


def _names(token, doc):
    """文件名、链接，和里面各张表的名字；读不到就用编号"""
    out = {"": {"title": "这份表", "url": f"{DOMAIN}/{'base' if doc[0] == 'base' else 'sheets'}/{doc[1]}" if doc and "/" not in doc[1] else (doc[1] if doc else "")}}
    if not doc:
        return out
    if doc[0] == "base":
        b = call(token, ["base", "+base-get", "--base-token", doc[1]]).get("base") or {}
        out[""] = {"title": b.get("name") or "这份表", "url": b.get("url") or out[""]["url"]}
        for t in call(token, ["base", "+table-list", "--base-token", doc[1]]).get("tables") or []:
            out[t.get("id")] = t.get("name")
    else:
        w = call(token, ["sheets", "+workbook-info", "--url" if "/" in doc[1] else "--spreadsheet-token", doc[1]])
        out[""]["title"] = w.get("title") or "这份表"
        for s in w.get("sheets") or []:
            out[s.get("sheet_id")] = s.get("sheet_name")
    return out


# ---------------- 记录 ----------------
def _row(rid):
    return store.db().execute("SELECT * FROM lark_runs WHERE id=?", (rid,)).fetchone()


def _set(rid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    store.db().execute(f"UPDATE lark_runs SET {cols} WHERE id=?", (*fields.values(), rid))
    store.db().commit()


def _undo_path(rid):
    return os.path.join(DATA_DIR, "lark-undo", f"{rid}.json")


def _save_before(rid, before):
    p = _undo_path(rid)
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    tmp = p + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(before, f, ensure_ascii=False)
    os.replace(tmp, p)


def _load_before(rid):
    try:
        with open(_undo_path(rid), encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return None


def _short(v):
    s = _j(v)
    return v if len(s) <= OUT_MAX else s[:OUT_MAX] + "…（太长截断了，要看全用 lark read）"


def get(rid, before=False):
    row = _row(rid)
    if not row:
        return None
    out = {k: row[k] for k in ("id", "open_id", "message", "title", "reason", "flow", "status", "error", "confirmed_at", "created_at",
                               "finished_at", "auth_message_id", "confirm_message_id")}
    steps, res = json.loads(row["steps"]), json.loads(row["result"] or "[]")
    out["steps"] = []
    for i, s in enumerate(steps):
        r = res[i] if i < len(res) else {}
        out["steps"].append({"say": s["say"], "kind": s["kind"], "command": " ".join(s["args"][:2]),
                             **{k: _short(v) if k in ("output", "after") else v for k, v in r.items()}})
    if row["told"]:
        out["next"] = "结果已经写在发给他的卡片上了，不用再发一遍"
    elif row["status"] == "waiting_confirm":
        out["next"] = "确认卡已经发给他，他点了才动；不用再发文字让他确认，结果会写回那张卡"
    elif row["status"] == "waiting_auth":
        out["next"] = "授权卡已经发给他，他点完自动接着办"
    if before:
        out["before"] = _load_before(rid)
    return out


def listing(days=14):
    rows = store.db().execute("SELECT id, open_id, title, status, error, steps, confirm_message_id, created_at FROM lark_runs "
                              "WHERE created_at>=? ORDER BY id DESC", (store.now() - days * 86400,)).fetchall()
    return [{"id": r["id"], "open_id": r["open_id"], "title": r["title"], "status": r["status"], "error": r["error"],
             "commands": [" ".join(s["args"][:2]) for s in json.loads(r["steps"])], "card": bool(r["confirm_message_id"]),
             "created_at": r["created_at"]} for r in rows]


def wait(rid, timeout=600, interval=2):
    end = time.time() + timeout
    while True:
        r = get(rid)
        if r is None or r["status"] in FINAL or time.time() >= end:
            return r
        time.sleep(interval)


# ---------------- 谁让做的 ----------------
def check_said(message, open_id, days=ASKED_DAYS):
    """--message 得是他本人发的、没撤回、两周内的（只读的不限多久）；返回那句话"""
    from .userauth import _text
    if not (open_id or "").startswith("ou_"):
        raise ValueError("--user 要给本人 open_id（ou_ 开头）")
    m = store.db().execute("SELECT msg_type, content, sender_type, sender_id, create_time, deleted FROM messages WHERE message_id=?",
                           ((message or "").strip(),)).fetchone()
    if not m:
        raise ValueError(f"没找到 {message} 这条消息：--message 给他让做这件事的那条（om_…）")
    if m["sender_type"] != "user" or m["sender_id"] != open_id:
        raise ValueError("--message 那条不是 --user 本人发的：谁让做的就用谁的身份，不能借别人的")
    if m["deleted"]:
        raise ValueError("他那条已经撤回了，不能凭它动他的表")
    if days and store.now() - (m["create_time"] or 0) // 1000 > days * 86400:
        raise ValueError(f"那条是 {days} 天前的了，先跟他确认一句现在还要不要，用他新回的那条")
    return _text(m["msg_type"], m["content"]) or "" if m["msg_type"] in ("text", "post") else ""


def _made(open_id, message):
    """同一条消息里 Odo 一天内替他新建的：整份文件记 token，里面的表、视图、列、图记「token/编号」（复制出来的表编号会一样）"""
    out = set()
    for r in store.db().execute("SELECT made FROM lark_runs WHERE open_id=? AND message=? AND created_at>=? AND made IS NOT NULL",
                                (open_id, message, store.now() - OWN_TTL)):
        out |= set(json.loads(r["made"]))
    return out


def _created_ids(args, out):
    """新建的那一条返回的编号；认不准（一个都没有、或不止一个）就不算"""
    pat, keys, got = CREATED.get(args[1]), _CREATED_KEYS.get(args[1]), set()
    if not pat:
        return []

    def walk(v, k=None):
        if isinstance(v, dict):
            for kk, x in v.items():
                walk(x, kk)
        elif isinstance(v, list):
            for x in v:
                walk(x, k)
        elif isinstance(v, str) and re.fullmatch(pat, v) and (k in keys if keys else str(k).endswith("id")):
            got.add(v)
    walk(out)
    got -= {v for vs in flags_of(args).values() for v in vs}
    if len(got) != 1:
        return []
    whole = args[1] in ("+base-create", "+base-copy", "+workbook-create")
    return [x if whole else f"{doc_of(args)[1]}/{x}" for x in got]


def _plan_steps(steps, made):
    """逐步认命令、定要不要确认；返回 (步骤, 哪份表, 要不要确认)"""
    if not isinstance(steps, list) or not steps:
        raise ValueError('steps 要是列表，一步写 {"say": "…", "args": ["base", "+…", …]}')
    if len(steps) > MAX_STEPS:
        raise ValueError(f"一次最多 {MAX_STEPS} 步，分开办")
    out, docs = [], set()
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict) or not str(s.get("say") or "").strip():
            raise ValueError(f"第 {i} 步要写 say：给他看的一句话，说清改什么")
        args = [str(a) if isinstance(a, (int, float)) else a for a in s.get("args") or []]
        try:
            k = kind_of(args)
        except ValueError as e:
            raise ValueError(f"第 {i} 步：{e}")
        if k == READING:
            raise ValueError(f"第 {i} 步是读，用 lark read")
        own = _is_own(args, made)
        if args[1] in ROWS and not own:
            raise ValueError(f"第 {i} 步：{ROWS[args[1]]}；这里只许往这次刚新建的表里写行")
        d = doc_of(args)
        if d:
            docs.add(d)
        elif args[1] not in ("+base-create", "+workbook-create"):
            raise ValueError(f"第 {i} 步没写是哪份表（{'--base-token' if args[0] == 'base' else '--spreadsheet-token 或 --url'}）")
        out.append({"say": " ".join(str(s["say"]).split())[:300], "args": args, "kind": k, "own": own,
                    "confirm": k == DELETE or k == CHANGE and not own})
    if len(docs) > 1:
        raise ValueError("一次只动一份表，另一份另开一个文件")
    return out, next(iter(docs), None), any(s["confirm"] for s in out)


# ---------------- 卡片 ----------------
def _verbs(steps):
    ks = {s["kind"] for s in steps if s["confirm"]}
    return ("确认改和删" if CHANGE in ks else "确认删除") if DELETE in ks else "确认修改", DELETE in ks


def _send_confirm(row, steps, names, before):
    from .choices import send_choice_card
    from .confirmtitle import clip
    from .userbitable import _panel
    yes, danger = _verbs(steps)
    doc = names[""]
    blocks = []
    for i, s in enumerate(steps):
        fact = _fact(s["args"], before[i] or {}, names)
        word, color = {ADD: ("新增", "green"), CHANGE: ("改", "orange"), DELETE: ("删", "red")}[s["kind"]]
        blocks.append(f"**{s['say']}**　<text_tag color='{color}'>{word}</text_tag>" + (f"\n{fact}" if fact else ""))
    body = [f"<font color='grey'>用你的身份改</font> [{doc['title']}]({doc['url']})<font color='grey'> · {row['reason']}</font>", *blocks[:CARD_STEPS]]
    if len(blocks) > CARD_STEPS:
        body.append(_panel(f"另外 {len(blocks) - CARD_STEPS} 步", blocks[CARD_STEPS:]))
    d = send_choice_card(row["open_id"], clip(re.sub(r"[？?～~]+$", "", row["title"]), 30) + "？", body,
                         [{"label": yes, "value": CONFIRM, "type": "danger" if danger else "primary_filled"}, {"label": "先不动", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]], tag=("待确认", "blue"))
    return d.get("message_id")


def _tell(row, ok, lines):
    """结果写回确认卡。等过授权才办完的没有确认卡，另发一张：叫它的那轮早结束了，没人会跟他说；一口气办完的由那轮自己说"""
    clicked = row["confirm_message_id"] and row["confirmed_at"]
    if not clicked and row["need"] is None:
        return
    from .choices import card_result, done_title
    if clicked and card_result(row["confirm_message_id"], row["flow"], ("已办好", "green") if ok else ("要看一下", "orange"), lines):
        return _set(row["id"], told=1)
    from .send import send_card
    say = [f"- {s['say']}" for s in json.loads(row["steps"])[:CARD_STEPS]]
    try:
        send_card(row["open_id"], done_title(row["title"]) + ("：办好了" if ok else "：没办完"), "\n".join(lines or say), row["identity"], row["flow"],
                  template="green" if ok else "orange", to_type="open_id")
        _set(row["id"], told=1)
    except Exception:
        log.exception("lark run #%s 的结果卡没发成", row["id"])


def _plain(err):
    """给同事看的话：飞书原始报错不给他看，留在 error 里"""
    if getattr(err, "kind", None) == "permission":
        return "你对这份表没有编辑权限，飞书没让改"
    if getattr(err, "kind", None) in ("changed", "too_big", "timeout"):
        return str(err)
    return "飞书没收下，这一步没办成"


# ---------------- 流程 ----------------
def _fail(rid, err, result=None):
    row = _row(rid)
    done = sum(1 for r in result or [] if r.get("ok"))
    _set(rid, status="partial" if done else "failed", error=str(err)[:1500], finished_at=store.now(),
         **({"result": _j(result)} if result is not None else {}))
    say = json.loads(row["steps"])
    lines = [f"第 {done + 1} 步「{say[done]['say']}」没办成：{_plain(err)}" if done < len(say) and len(say) > 1 else _plain(err)]
    if done:
        lines.append(f"前面 {done} 步已经改好了，后面的没动")
    _tell(row, False, lines)


def _askable(open_id, scopes, err=None):
    """飞书说缺的里，发授权卡能补上的那几项；补不上的（他授过了、授权卡不申请）直接报错，别让他白点"""
    want = set(scopes or []) - {"offline_access"}
    ask = (want & set(FULL_SCOPES.split())) - (token_scopes(open_id) or set())
    if want and not ask and not L2_ON:
        raise LarkError(L2_OFF_MSG)
    if want and not ask:
        raise LarkError(f"飞书说缺 {'、'.join(sorted(want))}，重新授权也补不上" + (f"：{err}" if err else ""))
    return " ".join(sorted(ask))


def _need_auth(rid, row, scopes, err=None):
    try:
        ask = _askable(row["open_id"], scopes, err)
    except LarkError as e:
        return _fail(rid, e)
    mid = send_auth_card(row["open_id"], "需要你授权我改飞书表格", [
        f"**要做什么**：{row['title']}\n**为什么**：{row['reason']}",
        "在**电脑上**点下面的按钮授权，点完我接着办；要改、要删已有内容的，动之前还会给你确认",
    ], row["identity"], row["flow"], scope=ask or None)
    _set(rid, status="waiting_auth", need=ask, auth_message_id=mid, error=str(err) if err else None)


def _claim(rid, *froms):
    """占住这一条再动手：发版重启、点卡、授权同时来，只有一处真跑"""
    n = store.db().execute(f"UPDATE lark_runs SET status='running', error=NULL WHERE id=? AND status IN ({','.join('?' * len(froms))})",
                           (rid, *froms)).rowcount
    store.db().commit()
    return bool(n)


def _snapshots(token, steps):
    out = []
    for i, s in enumerate(steps, 1):
        try:
            out.append(snapshot(token, s["args"]) if s["kind"] in (CHANGE, DELETE) else {})
        except LarkError as e:
            if e.kind:
                raise
            raise LarkError(f"第 {i} 步要动的东西没读到，一步都没做：{e}", e.code)
    return out


def _prepare(rid, row, token, steps):
    """动手之前：参数写错的先挑出来、存原样；要确认的发卡。返回能不能接着写"""
    def dry(x):
        try:
            call(token, x[1]["args"], dry=True)
        except LarkError as e:
            if e.kind:
                raise
            raise LarkError(f"第 {x[0]} 步写得不对，一步都没做：{e}", e.code)
    with ThreadPoolExecutor(4) as ex:      # 只在本机拼请求，不占飞书的频率
        list(ex.map(dry, enumerate(steps, 1)))
    before = _snapshots(token, steps)
    _save_before(rid, before)
    if not any(s["confirm"] for s in steps):
        return before
    doc = next((doc_of(s["args"]) for s in steps if doc_of(s["args"])), None)
    mid = _send_confirm(row, steps, _names(token, doc), before)
    _set(rid, status="waiting_confirm", confirm_message_id=mid)


def _recheck(rid, token, steps):
    """点了确认之后：再读一遍，跟发卡时不一样就不动"""
    before = _load_before(rid)
    if before is None:
        raise LarkError("之前存的原样找不到了，没敢动，要改的话再跟我说一声", kind="changed")
    now = _snapshots(token, steps)
    for s, a, b in zip(steps, before, now):
        if not _same(s["args"], a, b):
            raise LarkError(f"发卡之后有人动过「{s['say']}」要改的地方，我先没动，要接着改再跟我说一声", kind="changed")
    _save_before(rid, now)
    return now


def _run(rid):
    if not _claim(rid, "pending", "waiting_auth", "confirmed"):
        return
    from . import drain
    row = _row(rid)
    steps, result = json.loads(row["steps"]), json.loads(row["result"] or "[]")     # 有 result 的是停机时做到一半、接着做
    cards = [["base", "+base-get"], ["base", "+table-list"]] if steps[0]["args"][0] == "base" and any(s["confirm"] for s in steps) else []   # 卡上写文件名、表名要读
    want = {x for s in steps for a in [s["args"], *(r[1] for r in reads_of(s["args"])), *cards] for x in need_scopes(a).split()}
    token = valid_token(row["open_id"])
    if not token or not scopes_ok(row["open_id"], " ".join(want) or "offline_access"):
        return _need_auth(rid, row, want)
    try:
        before = _load_before(rid) or [{}] * len(steps) if result else \
            _recheck(rid, token, steps) if row["confirmed_at"] else _prepare(rid, row, token, steps)
        if before is None:
            return
        made = set(json.loads(row["made"] or "[]"))
        for i, s in enumerate(steps[len(result):], len(result) + 1):
            if drain.draining():
                return _set(rid, status="confirmed")     # 要停机了：这一步还没做，起来接着做（recover）
            _set(rid, step=i)
            out = call(token, s["args"])
            result.append({"ok": True, "output": out})
            made |= set(_created_ids(s["args"], out))
            _set(rid, result=_j(result), made=_j(sorted(made)))
        for s, b, r in zip(steps, before, result):
            _verify(token, s, b, r)
    except LarkError as e:
        if e.kind == "auth":
            drop_token(row["open_id"])
        if e.kind in ("auth", "scope") and not result:
            return _need_auth(rid, row, e.scopes or ([] if e.kind == "auth" else want), e)
        return _fail(rid, e, result)
    except FeishuError as e:
        return _fail(rid, e, result)
    bad = [s["say"] for s, r in zip(steps, result) if r.get("check") in ("unchanged", "still_there", "error")]
    _set(rid, status="done", result=_j(result), finished_at=store.now())
    _tell(_row(rid), not bad, [f"读回来没看到变化，进表看一眼：{'；'.join(bad)}"] if bad else [])


def _verify(token, s, before, r):
    """写完再读一遍（飞书偶尔慢半拍，没看到变化就等一下再读）。读不回来不算没做成，照实标出来"""
    if s["kind"] == ADD or not reads_of(s["args"]):
        return
    if s["args"][1] == "+field-extension-update-cells":
        r["check"] = "started"      # 飞书在后台一行行跑，过一会儿再读
        return
    for left in (2, 1, 0):
        try:
            after = snapshot(token, s["args"])
        except LarkError as e:
            gone = s["kind"] == DELETE and not e.kind and e.code and e.code not in BUSY     # 删成了，再读飞书说没有这个
            r["check"] = "gone" if gone else "error"
            if not gone:
                r["after_error"] = str(e)[:300]
            return
        keys = [k for k in after if k != "history"]
        same = _clean({k: after[k] for k in keys}) == _clean({k: before.get(k) for k in keys})
        if not (keys and same and left):
            break
        time.sleep(SETTLE)
    r["check"] = ("still_there" if s["kind"] == DELETE else "unchanged") if keys and same else "changed"
    r["after"] = {k: after[k] for k in keys if k not in ("rows", "sheet")}


def run(open_id, message, spec, reason, flow, identity, requested_by=None, dry_run=False):
    said = check_said(message, open_id)
    if not isinstance(spec, dict) or not str(spec.get("title") or "").strip():
        raise ValueError('--file 要是一个对象：{"title": "改什么，一句话", "steps": […]}')
    if not reason or not flow or not identity:
        raise ValueError("要写 --reason、--flow、--identity")
    made = _made(open_id, message)
    steps, _, _ = _plan_steps(spec.get("steps"), made)
    from .msginfo import NOT_ASK
    if NOT_ASK.search(said):       # 他那句里有「先别动」这类：新增的也先确认
        steps = [dict(s, confirm=True) for s in steps]
    if dry_run:
        token = valid_token(open_id)
        out = []
        for s in steps:
            r = {"say": s["say"], "kind": s["kind"], "confirm": s["confirm"], "command": " ".join(s["args"][:2])}
            if token:
                try:
                    r["request"] = _short(call(token, s["args"], dry=True).get("api"))
                except LarkError as e:
                    r["error"] = str(e)
            out.append(r)
        want = {x for s in steps for x in need_scopes(s["args"]).split()}
        return {"status": "dry_run", "confirm": any(s["confirm"] for s in steps), "authorized": bool(token) and scopes_ok(open_id, " ".join(want)),
                "steps": out}
    key = hashlib.sha256(_j([open_id, message, [s["args"] for s in steps]]).encode()).hexdigest()
    with store.tx() as c:
        old = c.execute("SELECT id FROM lark_runs WHERE key=? AND status NOT IN ('failed','cancelled') ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        rid = old["id"] if old else c.execute(
            """INSERT INTO lark_runs(open_id, message, key, title, steps, reason, flow, identity, requested_by, status, created_at)
               VALUES(?,?,?,?,?,?,?,?,?, 'pending', ?)""",
            (open_id, message, key, " ".join(str(spec["title"]).split())[:80], _j(steps), reason, flow, identity, requested_by, store.now())).lastrowid
    if old:
        return dict(get(rid), again="同一条消息、同样的步骤已经发起过，这次没再做")
    _guarded(rid)
    return get(rid)


def _guarded(rid):
    """没想到的错也要收尾，别一直停在 running"""
    try:
        _run(rid)
    except Exception as e:
        log.exception("lark run #%s 出错", rid)
        row = _row(rid)
        if row and row["status"] == "running":
            _fail(rid, e, json.loads(row["result"] or "[]"))


def read(open_id, message, args):
    """只读：用他的身份读一条，返回 data；没授权、缺权限的发授权卡"""
    check_said(message, open_id, days=None)
    args = args[1:] if args[:1] == ["--"] else args
    if kind_of(args) != READING:
        raise ValueError(f"{args[1]} 会改表，放进文件里用 lark run")

    def auth(scopes, err=None):
        send_auth_card(open_id, "需要你授权我看这份飞书表格", ["在**电脑上**点下面的按钮授权，点完我接着看"], _identity.FOOT, "odo.lark",
                       scope=_askable(open_id, scopes, err) or None)
        return {"status": "waiting_auth", "message": "授权卡已经发给他，他点完再读一次"}
    need, token = need_scopes(args).split(), valid_token(open_id)
    if not token or need and not scopes_ok(open_id, " ".join(need)):
        return auth(need)
    try:
        return {"status": "ok", "data": call(token, args)}
    except LarkError as e:
        if e.kind == "auth":
            drop_token(open_id)
            return auth([], e)
        if e.kind == "scope":
            return auth(e.scopes or need, e)
        raise


def on_choice(message_id):
    row = store.db().execute("SELECT * FROM lark_runs WHERE confirm_message_id=?", (message_id,)).fetchone()
    if not row:
        return
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != row["open_id"]:
        return
    if c["value"] != CONFIRM:
        store.db().execute("UPDATE lark_runs SET status='cancelled', finished_at=? WHERE id=? AND status='waiting_confirm'", (store.now(), row["id"]))
        store.db().commit()
        return
    n = store.db().execute("UPDATE lark_runs SET status='confirmed', confirmed_by=?, confirmed_at=? WHERE id=? AND status='waiting_confirm'",
                           (c["operator"], c.get("chosen_at") or store.now(), row["id"])).rowcount
    store.db().commit()
    if n:
        _guarded(row["id"])


def ready(open_id):
    """这个人等着授权的里，现在权限够了、能接着跑的"""
    rows = store.db().execute("SELECT id, need FROM lark_runs WHERE open_id=? AND status='waiting_auth' ORDER BY id", (open_id,)).fetchall()
    return [r["id"] for r in rows if scopes_ok(open_id, r["need"] or "offline_access")]


def resume(open_id):
    """授权完成后，把这个人等着授权的接着跑；还缺的留着等"""
    for rid in ready(open_id):
        _guarded(rid)


def _prune():
    d, old = os.path.join(DATA_DIR, "lark-undo"), time.time() - UNDO_DAYS * 86400
    for n in os.listdir(d) if os.path.isdir(d) else []:
        p = os.path.join(d, n)
        if re.fullmatch(r"\d+\.json(\.tmp)?", n) and os.path.getmtime(p) < old:
            os.remove(p)


def recover(boot=None):
    """serve 启动时：还没开始写的从头接着来；两步之间断的从下一步接着做；写到一半断的不重做（可能加出两列），说清停在第几步"""
    since = boot or store.now()
    for r in store.db().execute("SELECT * FROM lark_runs WHERE status IN ('pending','running')").fetchall():
        if max(r["created_at"] or 0, r["confirmed_at"] or 0) >= since:
            continue
        done = json.loads(r["result"] or "[]")
        if (r["step"] or 0) > len(done):
            _fail(r["id"], LarkError("做到一半我这边断了一下，没敢再做一遍，这一步做没做成进表看一眼", kind="timeout"), done)
        elif done or r["confirmed_at"] or r["need"] is not None:
            _set(r["id"], status="confirmed")
        else:      # 那一轮已经跟着断了，它自己会看到没做成
            _set(r["id"], status="failed", error="Odo 重启时打断了，一步都没做；要做的话重新发起", finished_at=store.now())
    for r in store.db().execute("SELECT id FROM lark_runs WHERE status='confirmed'").fetchall():
        _guarded(r["id"])
    for r in store.db().execute("SELECT confirm_message_id FROM lark_runs WHERE status='waiting_confirm' AND confirm_message_id IS NOT NULL").fetchall():
        try:
            on_choice(r[0])
        except Exception:
            log.exception("lark run 的确认卡没接着办成 %s", r[0])
    _prune()


def commands():
    names = {READING: "读", ADD: "新增，直接做", CHANGE: "改，先确认", DELETE: "删，先确认"}
    return {d: {names[k]: ["+" + c for c in cs.split()] for k, cs in ks.items()} for d, ks in _LIST.items()}


def main(a):
    try:
        if a.action == "commands":
            r = commands()
        elif a.action == "list":
            r = listing(a.days)
        elif a.action == "status":
            if a.wait:
                wait(a.id, a.wait)
            r = get(a.id, a.before) or {"status": "not_found", "message": f"没有 #{a.id}"}
        elif a.action == "read":
            r = read(a.user, a.message, a.args)
        else:
            spec = json.loads(sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read())
            r = run(a.user, a.message, spec, a.reason, a.flow, a.identity, a.requested_by, a.dry_run)
            if a.wait and r.get("id") and r["status"] not in FINAL:
                r = wait(r["id"], a.wait)
    except (ValueError, LarkError, FeishuError) as e:
        print(json.dumps({"status": "refused" if isinstance(e, ValueError) else "failed", "message": str(e)[:900]}, ensure_ascii=False, indent=1))
        return 1
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 1 if isinstance(r, dict) and r.get("status") in ("failed", "partial", "not_found") else 0
