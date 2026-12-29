"""替同事搭多维表格：几张数据表 + 跨表公式列 + 原生仪表盘。
例：一张填每月目标、一张填实际数据，仪表盘看差距、进度和按月的柱状图。

    python3 -m odo base-build --user ou_本人 --message om_他让做的那条 --file spec.json --reason … --flow … --trial
    python3 -m odo base-build …同上…                # 真建
    python3 -m odo base-build … --dry-run           # 只看会加什么，不写

spec.json：
    app         已有的多维表 token 或 /base/ 链接。给了就往这份里加，不给就新建
    name        新建时的名字
    tables      [{"name": 表名, "fields": [列…], "rows": [{列名: 值}…]}]，第一列是主列
    dashboards  [{"name": 仪表盘名, "blocks": [{"name": 图名, "type": "column", "data_config": {…}, "position": [x, y, 宽, 高]}]}]
    sample      {表名: [{列名: 值}…]}，只在 --trial 时写进去，用来核对图上的数
改已有的图，只动写出来的：
    blocks 里那张图加 "replace": "现在的图名"，名字、指标、分组、筛选、位置都照这次写的改；图的类型改不了，去掉旧的另建一张
    仪表盘里写 "remove": ["图名", …]，去掉这几张图。底表的列和行不动
进度图：上面达成率、中间进度条、下面当前和目标。
飞书接口收这个类型，官方文档写这份的时候还没有，下面是实测出来的写法，达成率飞书自己算：
    {"name": 图名, "type": "progress", "position": [x, y, 宽, 高], "data_config": {
        "progress": {"type": "value", "current": 来源, "target": 来源},
        "viewModel": {"rules": {"progress": {"shape": "bar", "color": "#3370FF"}, "theme": {"fontColor": "#F5222D"}}}}}
    来源写 {"type": "field", "table_name": 表名, "series": [{"field_name": 列名, "rollup": "SUM"}], "filter": {…}}，或固定数 {"type": "custom", "value": 100}
    shape：bar 横条、semiRing 半环、circle 圆环；color 是条的颜色，fontColor 是字的颜色，都可以不写。分组标题用 text 图
关联列连的那张表被删了，那一列加 "relink": true，重新连到 link_table 写的表；还连着别的表的不动。
公式列用到的列被删了（公式里变成 [无效引用]），也是加 "relink": true，expression 写成接好以后的样子：只能换掉断的那一处，别的地方不一样会停下。
已有的表要照一个视图对齐表头：
    tables      [{"name": 已有的表名, "like_view": "…/base/…?table=tbl…&view=vew…", "views": [要排的视图名…], "fields": [要另外写的列…]}]
参考视图可以在另一份文件里，他得看得了那份。以参考视图页面上的列和顺序为准：缺的列补上，同名的列类型不一样就改成参考那样，多出来的列在 views 写的视图里隐藏、不删，再把列序排成一样。只对列，不带行。
关联、查找引用这类带不过来的列，和想跟参考做得不一样的列，写进 fields。IF、SWITCH 算出来又带数字格式的公式也要写进 fields，外面套 SUM(…)。
要改类型的列里有数据，或者有公式、图在用，就停下，一样都不改。--dry-run 的 align 列出补、改、隐藏哪几列，same_name_other_formula 是名字一样、公式不一样的，这种不改。
列和 data_config 照飞书 base v3 的写法（lark-base 技能的 lark-base-field-schema、lark-base-field-formula、lark-base-dashboard-block-config）：
列写 {"name", "type", …}，公式列写 {"name", "type": "formula", "expression": "…"}，图里写表名和列名，不写编号；仪表盘一共 12 格宽。
关联列写 "link_table": 表名，rows 里填对方表第一列的值；查找引用写 from / select / where，也都用名字。
一张新表要照某个视图复制：
    tables      [{"name": 新表名, "copy_view": "…/base/…?table=tbl…&view=vew…"}]，不写 fields 和 rows
只带视图里看得见的列，列序、行、行序、分组照视图；公式列还是公式，别的列照搬值，链接、日期、空格子原样。视图得在 app 这份文件里。
分组用的列本身隐藏着的，带过去照样隐藏。附件、关联、查找引用、自动编号这类列，和用到了没带过去的列的公式，搬不了，先停下说是哪几列。
试建时人员列留空。--dry-run 列出带哪些列、哪些列不带、多少行、前几行；写完跟读到的视图逐格比，不一样的列在 problems 里。复制的是当时那一份，源表后来改了不会跟着变。
公式列要显示成两位小数或百分比，加 "style": {"type": "number", "precision": 2, "percentage": true}；结果是 IF、SWITCH 算出来的，外面套一层 SUM(…) 飞书才认是数字。

规矩：
- **没写 replace / remove / relink / like_view 的只加，不改不删**：同名的表、列、图已经在了就留着。改和去掉之前的样子存在写表记录的 undo 里。公式或图的来源跟这次写的不一样，停下来列在 conflicts 里，一样都不加。
- 列按 spec 里的顺序建；前面的列用到后面才有的表或列时，那一列排到后面。
- rows 只写进这次新建的表；已有的表一行都不碰，他填的内容不动。
- 用 Odo 应用的身份建，不用他点授权。往已有的表里加，得他自己能编辑这份、应用也能编辑。
- 新建的关掉链接分享，核对完再把所有者转给他，应用留着管理权限，以后还能改图。已有的不动分享和所有者，要转给他加 --handover。
- 建完逐项读回：公式一字不差，图的来源、指标、分组、筛选跟提交的一致，再把每张图现在算出来的数带回来（charts）。
- --trial：在应用自己的空间另建一份试的（已有的表先复制一份空结构），写进 sample、把图上的数读回来，然后删掉，不碰他那份。
- 同一条消息重跑不会再建一份：建到一半断了，原样再跑就接着往下加。
"""
import fcntl
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import requests

from . import store
from . import botconfig
from .config import DATA_DIR, FEISHU_DOMAIN as DOMAIN
from .feishu import FeishuError, client
from .usersheet import cell_text

TYPES = ("column", "bar", "line", "pie", "ring", "area", "combo", "scatter", "funnel", "wordCloud", "radar", "ranking", "statistics", "nps", "text", "progress")
SHAPES = ("bar", "semiRing", "circle")      # 进度图的样子
ENDS = {"current": "当前", "target": "目标"}    # 进度图的两头，各有各的来源
ROLLUPS = ("SUM", "MAX", "MIN", "AVERAGE")
EDIT = ("edit", "full_access")
WAIT = {800004014, 800004046, 800004135, 1254291, 1254607, 99991400}   # 仪表盘刚建好还没就绪、还在复制、读太快被限、写冲突、数据没就绪、太快：等一下再来
BUSY = 800100001     # 飞书内部请求超时：不知道写没写进去，所以只有读的才再来一次；写断了原样重跑会接着往下加
TRIES = 8
PAUSE = 1.5
CHUNK = 200
CHART_ROWS = 80      # 一张图最多带回多少个点
EPS = 1e-6
LOST = "[无效引用]"      # 公式用到的列被删了，飞书把那一处写成这样
RETYPES = ("text", "number", "select", "datetime", "checkbox")      # like_view 能互相改的类型
COPY_TYPES = ("text", "number", "select", "datetime", "user", "checkbox", "formula")      # copy_view 搬得了的列
PAGE = 200           # 按视图读行一页多少
PREVIEW = 5          # dry-run 带回前几行
DIFFS = 20           # 逐格比对不上的最多列多少处


class BuildError(RuntimeError):
    def __init__(self, msg, **extra):
        super().__init__(msg)
        self.extra = extra


ERRORS = (BuildError, FeishuError, ValueError, requests.RequestException)


def _call(method, path, step, **kw):
    kw.setdefault("timeout", 60)
    for i in range(TRIES):
        try:
            return client().request(method, path, step, **kw)
        except FeishuError as e:
            if (e.code not in WAIT and not (e.code == BUSY and method == "GET")) or i == TRIES - 1:
                raise
            time.sleep(PAUSE * (1 + i / 2))


def _all(fn, items):
    """几个只读的一起读；写还是一个一个来，同一份多维表并着写会撞"""
    items = list(items)
    if len(items) < 2:
        return [fn(x) for x in items]
    client()
    with ThreadPoolExecutor(2) as ex:      # 4 个一起跑会被限
        return list(ex.map(fn, items))


def _p(app, tail=""):
    return f"/base/v3/bases/{app}{tail}"


# ---------------- 看 spec 写得对不对 ----------------
def _app(value):
    v = (value or "").strip()
    m = re.search(r"/base/(\w+)", v)
    if m:
        return m.group(1)
    if v and not re.fullmatch(r"\w+", v):
        raise BuildError("app 要写多维表的 /base/ 链接或 token；知识库链接先打开，把 /base/ 开头的地址发过来")
    return v or None


def _norm(expression):
    """公式只比意思：引号外的空白不算"""
    return "".join(x if x.startswith('"') else re.sub(r"\s+", "", x) for x in re.split(r'("[^"]*")', expression or ""))


def _refs(expression):
    return set(re.findall(r"\[([^\[\]]+)\]", re.sub(r'"[^"]*"', "", expression or "")))


def _needs(table, f, cols):
    """建这一列之前要先有的 (表, 列)；列是 None 指只要那张表。cols：{表名: [列名]}，建完以后会有的全部"""
    if f["type"] == "link":
        return {(f.get("link_table"), None)}
    if f["type"] == "lookup":
        src, conds = f.get("from"), (f.get("where") or {}).get("conditions") or []
        mine = {(table, c[2]["field"]) for c in conds if len(c) > 2 and isinstance(c[2], dict) and c[2].get("type") == "field_ref"}
        return {(src, None), (src, f.get("select"))} | {(src, c[0]) for c in conds} | mine
    if f["type"] != "formula":
        return set()
    refs = _refs(f.get("expression"))
    used = {t for t in refs if t in cols}
    return ({(t, None) for t in used} | {(t, r) for t in used | {table} for r in refs if r in cols.get(t, [])}) - {(table, f["name"])}


def _sources(cfg):
    """一张图用到的列名"""
    out = [x.get("field_name") for x in (cfg.get("series") or []) + (cfg.get("group_by") or [])]
    return out + [x.get("field_name") for x in (cfg.get("filter") or {}).get("conditions") or []]


def _dup(names):
    return sorted({n for n in names if names.count(n) > 1})


def check(spec, have):
    """have：{表名: [已有的列名]}。返回写错的地方，一处都没有才动手"""
    bad = []
    tables, boards = spec.get("tables") or [], spec.get("dashboards") or []
    if not tables and not boards:
        return ["tables 和 dashboards 都是空的"]
    if not spec.get("app") and not str(spec.get("name") or "").strip():
        bad.append("新建要写 name")
    cols = {t: list(f) for t, f in have.items()}
    names = [str(t.get("name") or "").strip() for t in tables]
    if "" in names or _dup(names):
        bad.append(f"表名空着或重复：{_dup(names) or '有一张没写名字'}")
    for t, name in zip(tables, names):
        fields = t.get("fields") or []
        fn = [str(f.get("name") or "").strip() for f in fields]
        if "" in fn or _dup(fn) or any(not f.get("type") for f in fields):
            bad.append(f"「{name}」有列没写 name / type，或者重名：{_dup(fn)}")
        if name not in have and (not fields or fields[0].get("type") == "formula"):
            bad.append(f"「{name}」是新表，第一列（主列）要写普通列，不能是公式")
        cols[name] = list(dict.fromkeys(cols.get(name, []) + fn))
    for t, name in zip(tables, names):
        for f in t.get("fields") or []:
            if f.get("type") in ("link", "lookup"):
                miss = sorted(f"{t}.{c}" if c else str(t) for t, c in _needs(name, f, cols) if t not in cols or (c and c not in cols[t]))
                if miss:
                    bad.append(f"「{name}」的列「{f.get('name')}」用了没有的表或列：{'、'.join(miss)}")
            if f.get("type") != "formula":
                continue
            clash = sorted(r for r in _refs(f.get("expression")) if r in cols and r in cols[name])
            if clash:
                bad.append(f"「{name}」的公式列「{f.get('name')}」里的 [{'、'.join(clash)}] 既是表名又是这张表的列名，飞书会当成表、算出来是空的：把那张表换个名字")
            miss = [r for r in _refs(f.get("expression")) if r not in cols and not any(r in c for c in cols.values())]
            if not f.get("expression") or miss:
                bad.append(f"「{name}」的公式列「{f.get('name')}」{'没写 expression' if not f.get('expression') else '用了没有的表或列：' + '、'.join(sorted(miss))}")
        unknown = {k for r in t.get("rows") or [] for k in r} - set(cols[name])
        if unknown:
            bad.append(f"「{name}」的 rows 里有没有的列：{'、'.join(sorted(unknown))}")
    for name, rows in (spec.get("sample") or {}).items():
        unknown = {k for r in rows for k in r} - set(cols.get(name, []))
        if name not in cols or unknown:
            bad.append(f"sample 里「{name}」{'这张表没有' if name not in cols else '有没有的列：' + '、'.join(sorted(unknown))}")
    if _dup([str(d.get("name") or "") for d in boards]):
        bad.append("仪表盘重名")
    for d in boards:
        blocks = d.get("blocks") or []
        if not str(d.get("name") or "").strip() or _dup([str(b.get("name") or "") for b in blocks]):
            bad.append("仪表盘没写名字，或者里面有重名的图")
        for b in blocks:
            bad += [f"图「{b.get('name')}」{x}" for x in _check_block(b, cols)]
        gone, used = d.get("remove") or [], [b.get("replace") for b in blocks if b.get("replace")]
        if not isinstance(gone, list) or any(not isinstance(n, str) or not n.strip() for n in gone):
            bad.append("remove 要写图名的列表")
            continue
        twice = sorted(set(gone) & {n for b in blocks for n in (b.get("name"), b.get("replace"))}) + _dup(gone) + _dup(used)
        if twice:
            bad.append(f"这几张图写了两遍（又去掉又要留，或者两处都改它）：{'、'.join(dict.fromkeys(twice))}")
        if (gone or used) and not spec.get("app"):
            bad.append("改图、去掉图要写 app：是哪一份多维表")
    return bad


def _check_block(b, cols):
    cfg, typ = b.get("data_config") or {}, b.get("type")
    pos = b.get("position")
    out = []
    if not str(b.get("name") or "").strip():
        out.append("没写名字")
    if typ not in TYPES:
        return out + [f"类型「{typ}」不认识，能用的：{'、'.join(TYPES)}"]
    if pos is not None and not (isinstance(pos, list) and len(pos) == 4 and all(isinstance(v, int) for v in pos)
                                and pos[0] >= 0 and pos[1] >= 0 and 1 <= pos[2] <= 12 - pos[0] and pos[3] >= 1):
        out.append("position 要写 [x, y, 宽, 高]，一行 12 格")
    if typ == "text":
        return out + ([] if cfg.get("text") else ["要写 data_config.text"])
    if typ == "progress":
        return out + _check_progress(cfg, cols)
    return out + _check_source(cfg, cols, typ)


def _check_source(cfg, cols, typ=None):
    out, t = [], cfg.get("table_name")
    if t not in cols:
        return [f"的来源表「{t}」没有"]
    if typ != "nps" and bool(cfg.get("series")) == bool(cfg.get("count_all")):
        out.append("series 和 count_all 要写一个，也只能写一个")
    if any(s.get("rollup") not in ROLLUPS for s in cfg.get("series") or []):
        out.append(f"的 rollup 只能是 {'、'.join(ROLLUPS)}")
    if len(cfg.get("group_by") or []) > 2:
        out.append("最多按两列分组")
    miss = [f for f in _sources(cfg) if f not in cols[t]]
    return out + ([f"用了「{t}」里没有的列：{'、'.join(map(str, miss))}"] if miss else [])


def _check_progress(cfg, cols):
    p, out = cfg.get("progress") or {}, []
    if p.get("type") != "value":
        out.append("的 data_config.progress.type 要写 value")
    for k, word in ENDS.items():
        x = p.get(k) or {}
        if x.get("type") == "custom":
            bad = [] if isinstance(x.get("value"), (int, float)) and not isinstance(x["value"], bool) else ["固定数要写 value，是个数字"]
        elif x.get("type") == "field":
            bad = _check_source(x, cols) + (["series 只能写一个"] if len(x.get("series") or []) > 1 else [])
        else:
            bad = ["要写来源：type 是 field（取表里的列）或 custom（固定数）"]
        out += [f"的{word}（{k}）{b}" for b in bad]
    style = _style(cfg)
    if style["样子"] not in (None, *SHAPES):
        out.append(f"的 shape 只能是 {'、'.join(SHAPES)}")
    if any(v and not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(v)) for k, v in style.items() if k != "样子"):
        out.append("的颜色要写成 #3370FF 这样")
    return out


def _style(cfg):
    """进度图的样式"""
    rules = (cfg.get("viewModel") or {}).get("rules") or {}
    p = rules.get("progress") or {}
    return {"样子": p.get("shape"), "条的颜色": p.get("color"), "字的颜色": (rules.get("theme") or {}).get("fontColor")}


# ---------------- 看现在有什么 ----------------
def _tables(app):
    d = _call("GET", _p(app, "/tables"), "读数据表", params={"limit": 100, "offset": 0})
    return {t["name"]: t["id"] for t in d.get("tables") or d.get("items") or []}


def _fields(app, table):
    out, offset = [], 0
    while True:
        d = _call("GET", _p(app, f"/tables/{table}/fields"), "读列", params={"limit": 100, "offset": offset})
        got = d.get("fields") or d.get("items") or []
        out += got
        offset += len(got)
        if not got or len(got) < 100:
            return {f["name"]: f for f in out}


def _paged(path, step):
    out, token = [], None
    while True:
        d = _call("GET", path, step, params={"page_size": 100, **({"page_token": token} if token else {})})
        out += d.get("items") or []
        token = d.get("page_token")
        if not d.get("has_more") or not token:
            return out


def _boards(app):
    return {d["name"]: d["dashboard_id"] for d in _paged(_p(app, "/dashboards"), "读仪表盘")}


def _on_board(app, board):
    return {b["name"]: b for b in _paged(_p(app, f"/dashboards/{board}/blocks"), "读图表")}


def _blocks(app, board):
    return {n: b["block_id"] for n, b in _on_board(app, board).items()}


def _place(b):
    return [(b.get("position") or {}).get(k) for k in "xywh"]


def _config(app, board, block):
    d = _call("GET", _p(app, f"/dashboards/{board}/blocks/{block}"), "读图表设置")
    return d.get("block") or d


def _source_view(cfg):
    """图的来源：只留表、指标、分组、筛选，飞书自己补的显示设置和默认排序不比"""
    f = cfg.get("filter") or {}
    many = lambda v: v if isinstance(v, list) else [] if v is None else [v]      # 交上去写一个值，读回来是一个值的列表
    conds = [(c.get("field_name"), c.get("operator"), json.dumps(many(c.get("value")), ensure_ascii=False)) for c in f.get("conditions") or []]
    return {"来源表": cfg.get("table_name"), "指标": [(s.get("field_name"), s.get("rollup")) for s in cfg.get("series") or []],
            "数行数": bool(cfg.get("count_all")), "分组": [g.get("field_name") for g in cfg.get("group_by") or []],
            "筛选": conds, "筛选关系": (f.get("conjunction") or "and") if len(conds) > 1 else None, "文字": cfg.get("text")}


def _block_diff(want, got):
    if want["type"] != got.get("type"):
        return ["图的类型"]
    a, b = want.get("data_config") or {}, got.get("data_config") or {}
    if want["type"] == "progress":
        return _progress_diff(a, b)
    a, b = _source_view(a), _source_view(b)
    return [k for k in a if a[k] != b[k]]


def _progress_diff(want, got):
    """两头分开比；样式只比这次写了的"""
    a, b, out = want.get("progress") or {}, got.get("progress") or {}, []
    for k, word in ENDS.items():
        x, y = a.get(k) or {}, b.get(k) or {}
        if x.get("type") != y.get("type") or x.get("value") != y.get("value"):
            out.append(word)
            continue
        x, y = _source_view(x), _source_view(y)
        out += [f"{word}的{i}" for i in x if x[i] != y[i]]
    a, b = _style(want), _style(got)
    return out + [k for k, v in a.items() if v and str(v).lower() != str(b[k]).lower()]


def _change_diff(b, cur, cfg):
    """写了 replace 的图：跟现在的差在哪"""
    got = (cfg.get("data_config") or {}).get("number_format") or {}
    style = any(got.get(k) != v for k, v in (b["data_config"].get("number_format") or {}).items())
    return _block_diff(b, cfg) + (["数字格式"] if style else []) + (["名字"] if cur["name"] != b["name"] else []) + (
        ["位置"] if b.get("position") and list(b["position"]) != _place(cur) else [])


def look(app):
    tables = _tables(app)
    return {"tables": tables, "fields": dict(zip(tables, _all(lambda t: _fields(app, t), tables.values()))), "boards": _boards(app)}


def _dead(f, now):
    """关联列连的那张表已经删了"""
    return f.get("type") == "link" and f.get("link_table") not in {*now["tables"], *now["tables"].values()}


def _broken(want, old):
    """公式里有断掉的一处，而且这次写的只换了那一处"""
    if want["type"] != "formula" or LOST not in (old.get("expression") or ""):
        return False
    return bool(re.fullmatch(r"\[[^\[\]]+\]".join(re.escape(x) for x in _norm(old["expression"]).split(LOST)), _norm(want.get("expression"))))


def _field_diff(want, old, now):
    """同名的列跟这次写的是不是一回事；飞书读回来的表和列是编号，换成名字再比"""
    if old.get("type") != want["type"]:
        return f"是 {old.get('type')} 列，这次写的是 {want['type']}"
    if want["type"] == "formula" and _norm(old.get("expression")) != _norm(want["expression"]):
        if _broken(want, old):
            return "用到的列已经没有了（公式里是「无效引用」）；要重新接上，这一列加 \"relink\": true"
        return f"是别的公式：{old.get('expression')}"
    if want["type"] == "link" and _dead(old, now):
        return "连的那张表已经没有了；要重新连上，这一列加 \"relink\": true"
    key = {"link": "link_table", "lookup": "from"}.get(want["type"])
    if key and old.get(key) not in (want[key], now["tables"].get(want[key])):
        return "连的是别的表"
    if want["type"] == "lookup" and old.get("select") not in (want["select"], (now["fields"].get(want["from"], {}).get(want["select"]) or {}).get("id")):
        return "取的是别的列"


def plan(spec, now, app, gone=(), undo=None):
    """这次要加什么、改什么；同名但不一样又没写 replace 的放 conflicts。gone：这条消息已经去掉过的图；undo：给个列表就把改之前的样子放进去"""
    add = {"tables": [], "fields": [], "relinked": [], "retyped": [], "ordered": [], "dashboards": [], "charts": [], "changed": [], "removed": []}
    conflicts, keep, retype = [], [], []
    undo = [] if undo is None else undo
    for t in spec.get("tables") or []:
        cur = now["fields"].get(t["name"])
        if cur is None:
            add["tables"].append(t["name"])
        for f in t.get("fields") or []:
            old = (cur or {}).get(f["name"])
            label = f"{t['name']}.{f['name']}"
            if old is None:
                add["fields"].append(label)
            elif f.get("relink") and f["type"] == "link" and _dead(old, now):
                add["relinked"].append(label)
                undo.append({"field": label, "link_table": old.get("link_table")})
            elif f.get("relink") and _broken(f, old):
                add["relinked"].append(label)
                undo.append({"field": label, "expression": old["expression"]})
            elif t.get("align") and f["type"] != old["type"]:
                add["retyped"].append(label)
                retype.append((t["name"], f["name"]))
                undo.append({"field": label, "type": old["type"], "style": old.get("style")})
            elif _field_diff(f, old, now):
                conflicts.append(f"「{label}」已经有了，{_field_diff(f, old, now)}")
            else:
                keep.append(label)
        for view, vid, seen in _off_order(app, now, t):
            add["ordered"].append(f"{t['name']}.{view}")
            undo.append({"view": f"{t['name']}.{view}", "visible": seen})
    conflicts += _in_use(app, now, retype)
    for d in spec.get("dashboards") or []:
        board = now["boards"].get(d["name"])
        if board is None:
            add["dashboards"].append(d["name"])
        have = _on_board(app, board) if board else {}
        cur = {b["name"]: next((n for n in (b["name"], b.get("replace")) if n in have), None) for b in d.get("blocks") or []}
        drop = [n for n in d.get("remove") or [] if n in have]
        read = [n for n in dict.fromkeys([*cur.values(), *drop]) if n]
        cfgs = dict(zip(read, _all(lambda n: _config(app, board, have[n]["block_id"]), read)))

        def before(name):
            undo.append({"dashboard": d["name"], "name": name, "type": cfgs[name].get("type"), "position": _place(have[name]), "data_config": cfgs[name].get("data_config")})
        for b in d.get("blocks") or []:
            label, name, old = f"{d['name']}.{b['name']}", cur[b["name"]], b.get("replace")
            if name is None:
                if old:
                    conflicts.append(f"要改的图「{old}」没有，仪表盘「{d['name']}」里现在是：{'、'.join(have) or '空的'}")
                else:
                    add["charts"].append(label)
                continue
            if old and old != b["name"] and old in have and b["name"] in have:
                conflicts.append(f"图「{old}」要改名叫「{b['name']}」，这个名字已经有一张了")
                continue
            diff = _change_diff(b, have[name], cfgs[name]) if old else _block_diff(b, cfgs[name])
            if not diff:
                keep.append(label)
            elif not old:
                conflicts.append(f"图「{label}」已经有了，{'、'.join(diff)}跟这次写的不一样；是要改它就加 \"replace\": \"{b['name']}\"")
            elif "图的类型" in diff:
                conflicts.append(f"图「{old}」的类型改不了：把它写进 remove，另外换个名字建一张")
            else:
                add["changed"].append(label)
                before(name)
        for n in d.get("remove") or []:
            if n in drop:
                add["removed"].append(f"{d['name']}.{n}")
                before(n)
            elif f"{d['name']}.{n}" not in gone:
                conflicts.append(f"要去掉的图「{n}」没有，仪表盘「{d['name']}」里现在是：{'、'.join(have) or '空的'}")
    return add, conflicts, keep


# ---------------- 照视图对齐已有的表 ----------------
def _grids(app, table):
    d = _call("GET", _p(app, f"/tables/{table}/views"), "读视图列表", params={"limit": 100, "offset": 0})
    return {v["name"]: v["id"] for v in d.get("views") or [] if v.get("type") == "grid"}


def _seen(app, table, view):
    return list(_call("GET", _p(app, f"/tables/{table}/views/{view}/visible_fields"), "读视图的列序") or [])


def _off_order(app, now, t):
    """要排的视图里，列或列序还跟参考不一样的：[(视图名, 编号, 现在的列序)]"""
    if not t.get("align"):
        return []
    table = now["tables"][t["name"]]
    ids = _grids(app, table)
    got = [(v, ids[v], _seen(app, table, ids[v])) for v in t["align"]["views"]]
    return [x for x in got if x[2] != t["align"]["order"]]


def _in_use(app, now, retype):
    """要改类型的列 [(表名, 列名)]：有数据，或者有公式、查找引用、图在用，就不能改"""
    out, cfgs = [], None
    for name in dict.fromkeys(t for t, _ in retype):
        cols = [c for t, c in retype if t == name]
        full = _filled(app, now["tables"][name], cols)
        for c in cols:
            fid = now["fields"][name][c].get("id")
            by = [f"{t}.{g['name']}" for t, fs in now["fields"].items() for g in fs.values()
                  if (g["type"] == "formula" and c in _refs(g.get("expression")) and (t == name or name in _refs(g.get("expression"))))
                  or (g["type"] == "lookup" and fid and fid in json.dumps(g, ensure_ascii=False))]
            if cfgs is None:
                cfgs = [x for b in now["boards"].values() for x in _all(lambda i: _config(app, b, i), _blocks(app, b).values())]
            by += [f"图「{x.get('name')}」" for x in cfgs if any(s.get("table_name") == name and c in _sources(s) for s in _all_sources(x.get("data_config") or {}))]
            if c in full:
                out.append(f"「{name}.{c}」的类型跟参考不一样，里面已经有数据了，没有改：先问清这些数据怎么处理")
            elif by:
                out.append(f"「{name}.{c}」的类型跟参考不一样，{'、'.join(by)}在用它，改了会算错，没有改")
    return out


def _all_sources(cfg):
    """一张图的来源：进度图两头各一个，别的图一个"""
    return [x for x in (cfg, *((cfg.get("progress") or {}).get(k) for k in ENDS)) if isinstance(x, dict)]


def _filled(app, table, cols):
    """这几列里哪些已经有数据"""
    out, token = set(), None
    while True:
        d = _call("GET", f"/bitable/v1/apps/{app}/tables/{table}/records", "看列里有没有数据", params={"page_size": 500, **({"page_token": token} if token else {})})
        out |= {c for r in d.get("items") or [] for c in cols if _cell(r["fields"].get(c)) is not None}
        token = d.get("page_token")
        if not d.get("has_more") or not token:
            return out


def _check_can_see(open_id, src, table):
    """参考在另一份文件里：他自己看得了才照着做，不能借 Odo 应用的权限替他看"""
    try:
        members = _call("GET", f"/drive/v1/permissions/{src}/members", "看参考那份的协作者", params={"type": "bitable"}).get("items") or []
    except FeishuError:      # 只能看的应用列不了协作者，下面改用他本人的授权核
        members = []
    try:
        _check_manager(src, open_id, members, "参考那份")
    except FeishuError as e:
        raise BuildError(f"{botconfig.NAME} 应用打不开参考那份多维表（{e.code}）：请他在那份右上角「…」→「更多」→「添加文档应用」里加上 {botconfig.NAME}")
    if any(m.get("member_id") == open_id for m in members):
        return
    from . import userauth, userbitable
    try:
        token = userauth.valid_token(open_id)
        if token and userbitable.list_fields(token, src, table):
            return
    except (FeishuError, requests.RequestException):
        pass
    raise BuildError("没核实到他看得了参考那份多维表，没有照着做：请他确认能打开，或者让能看的人来提")


def _align(open_id, app, now, members, t):
    """like_view → 要补的、要改类型的列，和排好的列序。后面照普通的加列走，同名同类型的不写进 fields"""
    name, url = str(t.get("name") or "").strip(), str(t["like_view"])
    if not app or name not in now["tables"]:
        raise BuildError(f"like_view 只对齐已有的表，没有叫「{name}」的：新表照同一份文件的视图搬用 copy_view，照别的文件的把列写进 fields")
    if t.get("rows") or t.get("copy_view"):
        raise BuildError(f"「{name}」写了 like_view 就不写 rows 和 copy_view")
    q, src = parse_qs(urlparse(url).query), _app(url)
    table, view = (q.get("table") or [""])[0], (q.get("view") or [""])[0]
    if not src or not table.startswith("tbl") or not view.startswith("vew"):
        raise BuildError(f"「{name}」的 like_view 要写带 table= 和 view= 的 /base/ 链接")
    _check_manager(app, open_id, members, "这份多维表")
    mine, views = _grids(app, now["tables"][name]), t.get("views")
    if not isinstance(views, list) or not views or set(views) - set(mine):
        raise BuildError(f"「{name}」要在 views 里写明排哪几个视图，现在的表格视图有：{'、'.join(mine)}")
    if src != app:
        _check_can_see(open_id, src, table)
    info = _call("GET", _p(src, f"/tables/{table}/views/{view}"), "读参考视图")
    if info.get("type") != "grid":
        raise BuildError(f"参考的「{info.get('name')}」不是表格视图，没有列序可以照")
    order, defs, cur = _seen(src, table, view), _fields(src, table), now["fields"][name]
    wrote = {str(f.get("name") or "").strip(): f for f in t.get("fields") or []}
    fields, bad, other = [], [], []
    if set(wrote) - set(order):
        bad.append(f"fields 里的「{'、'.join(c for c in wrote if c not in order)}」参考视图里没有")
    first = next(iter(_fields_in_order(app, now["tables"][name])))
    if order[:1] != [first]:
        bad.append(f"参考视图第一列是「{(order or ['空的'])[0]}」，这张表的第一列（主列）是「{first}」，飞书不让主列挪位置")
    for c in order:
        s, old = defs.get(c) or {}, cur.get(c)
        f = wrote.get(c) or {k: v for k, v in s.items() if k not in ("id", "default_value")}
        if c not in wrote and old and old["type"] == s.get("type"):
            if s["type"] == "formula" and _norm(s.get("expression")) != _norm(old.get("expression")):
                other.append(c)
            continue
        fields.append(f)
        if old and old["type"] != f.get("type") and not {old["type"], f.get("type")} <= set(RETYPES):
            bad.append(f"「{c}」现在是 {old['type']} 列，参考是 {f.get('type')} 列，这两种改不过去：要留着现在的，就照现在的样子写进 fields")
        elif c in wrote or old:
            continue
        elif s.get("type") not in COPY_TYPES or s.get("dynamic_options_source"):
            bad.append(f"「{c}」是 {s.get('type')} 列，用到了参考那份里别的表，带不过来：这一列怎么建，写进 fields")
        elif s["type"] == "formula" and _refs(s.get("expression")) - set(order) - set(cur):
            bad.append(f"公式列「{c}」用到了这张表里没有的「{'、'.join(sorted(_refs(s['expression']) - set(order) - set(cur)))}」：改好的写进 fields")
    if bad:
        raise BuildError(f"「{name}」有对不齐的列，什么都没动", problems=bad)
    return {"name": name, "fields": fields, "align": {"from": info.get("name"), "url": url, "views": list(views), "order": order,
                                                     "hidden": [c for c in cur if c not in order], "other": other}}


def _order_views(app, spec, now):
    for t in spec.get("tables") or []:
        for view, vid, _ in _off_order(app, now, t):
            _call("PUT", _p(app, f"/tables/{now['tables'][t['name']]}/views/{vid}/visible_fields"), f"排视图「{view}」的列", json={"visible_fields": t["align"]["order"]})


def _align_report(app, spec, now, add):
    """对齐了什么；add 是这次要动的"""
    out = []
    for t in spec.get("tables") or []:
        if not t.get("align"):
            continue
        a, name = t["align"], t["name"]
        mine = lambda k: [x[len(name) + 1:] for x in add[k] if x.startswith(name + ".")]
        ids = _grids(app, now["tables"][name])
        out.append({"name": name, "like": a["from"], "views": {v: f"{DOMAIN}/base/{app}?table={now['tables'][name]}&view={ids[v]}" for v in a["views"]},
                    "columns": a["order"], "add": mine("fields"), "retype": mine("retyped"), "hidden": a["hidden"], "same_name_other_formula": a["other"]})
    return out


# ---------------- 照视图复制 ----------------
def _view_rows(app, table, view):
    """按视图读：只有看得见的列（分组用到的隐藏列排在后面），行序跟页面上一样。返回 (列名, [[值…]…])"""
    cols, rows = None, []
    while True:
        d = _call("GET", _p(app, f"/tables/{table}/records"), "按视图读行", params={"view_id": view, "limit": PAGE, "offset": len(rows)})
        if cols is not None and d.get("fields") != cols:
            raise BuildError("读到一半，视图的列被改了，过一会儿原样再跑一次")
        cols, got = d.get("fields") or [], d.get("data") or []
        rows += got
        if not d.get("has_more") or not got:
            return cols, rows


def _view_setting(app, table, view):
    base = _p(app, f"/tables/{table}/views/{view}")
    get = lambda x: _call("GET", f"{base}/{x}", "读视图设置")
    return {"visible": list(get("visible_fields") or []), "group": list(get("group") or [])}


def _from_view(app, t):
    """copy_view → 列、行和视图设置，后面照普通的新表建"""
    name, url = str(t.get("name") or "").strip(), t["copy_view"]
    if not name:
        raise BuildError("copy_view 那张新表没写 name")
    if t.get("fields") or t.get("rows"):
        raise BuildError(f"「{name}」写了 copy_view 就不写 fields 和 rows")
    q = parse_qs(urlparse(str(url)).query)
    table, view = (q.get("table") or [""])[0], (q.get("view") or [""])[0]
    if not app or _app(url) != app:
        raise BuildError(f"「{name}」要复制的视图得在 app 这份文件里")
    if not table.startswith("tbl") or not view.startswith("vew"):
        raise BuildError(f"「{name}」的 copy_view 要写带 table= 和 view= 的链接")
    info = _call("GET", _p(app, f"/tables/{table}/views/{view}"), "读视图")
    if info.get("type") != "grid":
        raise BuildError(f"「{info.get('name')}」不是表格视图，搬不了")
    setting, defs = _view_setting(app, table, view), _fields(app, table)
    seen = setting["visible"]
    cols = list(dict.fromkeys(seen + [g["field"] for g in setting["group"]]))
    bad = [f"「{c}」是 {(defs.get(c) or {}).get('type')} 列" for c in cols if (defs.get(c) or {}).get("type") not in COPY_TYPES]
    bad += [f"「{c}」的选项是从别的表带过来的" for c in cols if (defs.get(c) or {}).get("dynamic_options_source")]
    for c in cols:
        lost = sorted(_refs(defs[c].get("expression")) - set(cols)) if c in defs and defs[c]["type"] == "formula" else []
        if lost:
            bad.append(f"公式列「{c}」用到了没带过去的「{'、'.join(lost)}」")
    if bad:
        raise BuildError(f"「{info.get('name')}」里有搬不了的列，什么都没建", problems=bad)
    head, data = _view_rows(app, table, view)
    if set(cols) - set(head):
        raise BuildError(f"按视图读行少了列：{'、'.join(c for c in cols if c not in head)}")
    rows = [{c: r[head.index(c)] for c in cols} for r in data]
    # 默认值不带：空着的格子要照样空着；默认是某个人的，飞书建新表时也不收
    fields = [{k: v for k, v in defs[c].items() if k not in ("id", "default_value")} for c in cols]
    plain = [c for c in cols if defs[c]["type"] != "formula"]
    return {"name": name, "fields": fields, "rows": [{c: r[c] for c in plain} for r in rows],
            "copy": {"view": info.get("name"), "url": url, "visible": seen, "group": setting["group"], "cols": cols, "rows": rows,
                     "left": [c for c in defs if c not in cols]}}


def _copies(spec):
    return [t for t in spec.get("tables") or [] if t.get("copy")]


def _no_people(spec):
    """试建的那份不填人：免得飞书通知到他们，点进来又打不开"""
    for t in _copies(spec):
        who = [f["name"] for f in t["fields"] if f["type"] == "user"]
        for r in t["rows"] + t["copy"]["rows"]:
            r.update({k: None for k in who})
    return spec


def _expand(spec, app):
    if not any(t.get("copy_view") for t in spec.get("tables") or []):
        return spec
    return {**spec, "tables": [_from_view(app, t) if t.get("copy_view") else t for t in spec["tables"]]}


def _look_like_view(app, now, t):
    """新表自带的那个视图：看得见的列、列序、分组照源视图"""
    path = _p(app, f"/tables/{now['tables'][t['name']]}/views")
    view = (_call("GET", path, "读视图列表", params={"limit": 100, "offset": 0}).get("views") or [{}])[0].get("id")
    if not view:
        raise BuildError(f"新表「{t['name']}」没读到视图")
    c = t["copy"]
    _call("PUT", f"{path}/{view}/visible_fields", "设可见列", json={"visible_fields": c["visible"]})
    if c["group"]:
        _call("PUT", f"{path}/{view}/group", "设分组", json={"group_config": c["group"]})
    return view


def _cell(v):
    """比的时候：人员只比编号，空的都算一样"""
    v = [x.get("id") if isinstance(x, dict) else x for x in v] if isinstance(v, list) else v
    return None if v in (None, "", []) else v


def _copy_diff(app, table, view, c):
    """新表从它自己的视图读回来，跟当时读到的源视图比：列序、行数、每一格"""
    setting = _view_setting(app, table, view)
    out = []
    if setting["visible"] != c["visible"]:
        out.append(f"看得见的列或列序不一样：{'、'.join(setting['visible'])}")
    if setting["group"] != c["group"]:
        out.append("分组不一样")
    head, data = _view_rows(app, table, view)
    if len(data) != len(c["rows"]):
        return out + [f"源视图 {len(c['rows'])} 行，新表 {len(data)} 行"]
    for i, (want, got) in enumerate(zip(c["rows"], data), 1):
        for k in c["cols"]:
            v = got[head.index(k)] if k in head else None
            if _cell(want[k]) != _cell(v):
                out.append(f"第 {i} 行「{k}」：源 {str(want[k])[:80]}，新表 {str(v)[:80]}")
    return out


def _finish_copies(app, now, copies):
    """设好视图再逐格比；公式要几秒才算完，没对上就等一下再比"""
    problems, done = [], []
    for t in copies:
        view, c, table = _look_like_view(app, now, t), t["copy"], now["tables"][t["name"]]
        for i in range(TRIES):
            diff = _copy_diff(app, table, view, c)
            if not diff or i == TRIES - 1:
                break
            time.sleep(PAUSE)
        problems += [f"「{t['name']}」{x}" for x in diff[:DIFFS]] + ([f"「{t['name']}」还有 {len(diff) - DIFFS} 处不一样"] if len(diff) > DIFFS else [])
        done.append({"name": t["name"], "rows": len(c["rows"]), "columns": c["visible"], "cells_checked": len(c["rows"]) * len(c["cols"]), "same": not diff,
                     "url": f"{DOMAIN}/base/{app}?table={table}&view={view}"})
    return problems, done


def _copy_preview(copies):
    return [{"name": t["name"], "from_view": t["copy"]["view"], "columns": t["copy"]["visible"], "group_by": [g["field"] for g in t["copy"]["group"]],
             "hidden_for_group": [c for c in t["copy"]["cols"] if c not in t["copy"]["visible"]], "not_copied": t["copy"]["left"],
             "rows": len(t["copy"]["rows"]), "first_rows": [[r[c] for c in t["copy"]["visible"]] for r in t["copy"]["rows"][:PREVIEW]]} for t in copies]


def _check_room(app, open_id, members, copies, now, made):
    """照视图复制只往这次新建的表里写；开了高级权限的，应用看得到的他不一定看得到"""
    taken = [t["name"] for t in copies if t.get("name") in now["tables"] and t["name"] not in made]
    if taken:
        raise BuildError(f"已经有叫「{'、'.join(taken)}」的表了，不往里写：换个名字，或者先问清那张还要不要")
    _check_manager(app, open_id, members, "这份多维表")


def _check_manager(app, open_id, members, what):
    info = _call("GET", f"/bitable/v1/apps/{app}", "看有没有开高级权限").get("app") or {}
    if info.get("is_advanced") and not any(m.get("member_id") == open_id and m.get("perm") == "full_access" for m in members):
        raise BuildError(f"{what}开了高级权限，他不是管理者，说不准哪些行列他能看，没有动：请管理者来提")


# ---------------- 往里加 ----------------
def _new_base(name):
    d = _call("POST", _p("").rstrip("/"), "新建多维表", json={"name": name, "time_zone": "Asia/Shanghai"})
    app = d.get("base_token") or (d.get("base") or {}).get("base_token")
    if not app:
        raise BuildError("飞书没返回新多维表的编号")
    return app, d.get("url") or f"{DOMAIN}/base/{app}"


def _linked(app, table):
    """关联的那张表：第一列的值 → 行编号"""
    first = next(iter(_fields_in_order(app, table)))
    out, token = {}, None
    while True:
        d = _call("GET", f"/bitable/v1/apps/{app}/tables/{table}/records", "读关联的表",
                  params={"page_size": 500, **({"page_token": token} if token else {})})
        out.update({cell_text(r["fields"].get(first)): r["record_id"] for r in d.get("items") or []})
        token = d.get("page_token")
        if not d.get("has_more") or not token:
            return out


def _fields_in_order(app, table):
    d = _call("GET", f"/bitable/v1/apps/{app}/tables/{table}/fields", "读列", params={"page_size": 100})
    return [f["field_name"] for f in sorted(d.get("items") or [], key=lambda f: not f.get("is_primary"))]


def _write_rows(app, now, name, rows):
    cols = list(dict.fromkeys(k for r in rows for k in r))
    rows = [dict(r) for r in rows]
    for c in cols:
        f = now["fields"][name].get(c) or {}
        if f.get("type") != "link":
            continue
        if _dead(f, now):
            raise BuildError(f"「{name}」的「{c}」连的那张表已经没有了，写不了行。先在 tables 里把那张表建上，这一列加 \"relink\": true")
        ids = _linked(app, now["tables"].get(f["link_table"], f["link_table"]))
        lost = sorted({str(r[c]) for r in rows if r.get(c) is not None and r[c] not in ids})
        if lost:
            raise BuildError(f"「{name}」的「{c}」要关联的行没找到：{'、'.join(lost)}。先在关联的那张表里写上")
        for r in rows:
            r[c] = [{"id": ids[r[c]]}] if r.get(c) is not None else None
    for i in range(0, len(rows), CHUNK):
        _call("POST", _p(app, f"/tables/{now['tables'][name]}/records/batch_create"), "写行",
              json={"fields": cols, "rows": [[r.get(c) for c in cols] for r in rows[i:i + CHUNK]]})


def _send_field(path, step, body, method="POST"):
    bare = lambda f: {k: v for k, v in f.items() if k != "relink"}
    body = {**body, "fields": [bare(f) for f in body["fields"]]} if "fields" in body else bare(body)
    try:
        return _call(method, path, step, json=body)
    except FeishuError as e:
        if "numeric formula result" not in str(e):
            raise
        raise BuildError(f"{step}：有公式列带了数字格式，飞书没认出结果是数字。IF、SWITCH 这类外面套一层 SUM(…) 再试")


def _add(app, spec, now, progress):
    """新表把前面能建的列一次带上，剩下的按顺序一列一列加；用到的表或列还没有就先建别的"""
    for t in spec.get("tables") or []:
        for f in t.get("fields") or [] if t.get("align") else []:
            old = now["fields"][t["name"]].get(f["name"])
            if old and old["type"] != f["type"]:      # 能不能改，plan 里看过了
                _send_field(_p(app, f"/tables/{now['tables'][t['name']]}/fields/{old['id']}"), f"改类型「{t['name']}.{f['name']}」", f, method="PUT")
                now["fields"][t["name"]][f["name"]] = {**f, "id": old["id"]}
    todo = [(t["name"], f) for t in spec.get("tables") or [] for f in t.get("fields") or []
            if f["name"] not in (now["fields"].get(t["name"]) or {})]
    cols = {t: list(f) for t, f in now["fields"].items()}
    for t, f in todo:
        cols.setdefault(t, []).append(f["name"])

    def ready(table, f, extra=()):
        return all((table, c) in extra or (c is None and t == table) or
                   (t in now["tables"] and (c is None or c in now["fields"][t])) for t, c in _needs(table, f, cols))
    for t in spec.get("tables") or []:
        name = t["name"]
        if name in now["tables"]:
            continue
        first = []
        for f in t["fields"]:
            if first and not ready(name, f, {(name, x["name"]) for x in first}):
                break
            first.append(f)
        d = _send_field(_p(app, "/tables"), f"建数据表「{name}」", {"name": name, "fields": first})
        now["tables"][name] = d.get("id") or d.get("table_id") or (d.get("table") or {}).get("id")
        now["fields"][name] = {f["name"]: f for f in first}
        todo = [x for x in todo if x[0] != name or x[1]["name"] not in now["fields"][name]]
        progress("rows_todo", name)
    while todo:
        heads = [x for i, x in enumerate(todo) if x[0] not in [y[0] for y in todo[:i]]]      # 每张表排在最前面的那一列
        pick = next((x for x in heads + todo if ready(*x)), None)
        if not pick:
            raise BuildError("这几列互相引用，绕成圈了：" + "、".join(f"{t}.{f['name']}" for t, f in todo))
        name, f = pick
        _send_field(_p(app, f"/tables/{now['tables'][name]}/fields"), f"加列「{name}.{f['name']}」", f)
        now["fields"][name][f["name"]] = f
        todo.remove(pick)
    for t in spec.get("tables") or []:
        for f in t.get("fields") or []:
            old = now["fields"][t["name"]][f["name"]]
            if f.get("relink") and _dead(old, now):
                to = now["tables"].get(f["link_table"])
                _send_field(_p(app, f"/tables/{now['tables'][t['name']]}/fields/{old['id']}"), f"重新连「{t['name']}.{f['name']}」",
                            {"multiple": bool(old.get("multiple")), "bidirectional": False, **f}, method="PUT")
                old["link_table"] = to
            elif f.get("relink") and _broken(f, old):
                _send_field(_p(app, f"/tables/{now['tables'][t['name']]}/fields/{old['id']}"), f"重新接「{t['name']}.{f['name']}」的公式",
                            {**({"style": old["style"]} if old.get("style") else {}), **f}, method="PUT")
                old["expression"] = f["expression"]
    _order_views(app, spec, now)
    return now["tables"]


def _config_patch(new, old):
    """改图时没提到的设置飞书会留着旧的，这次没写的筛选、分组要明着清掉"""
    return {**{k: None for k in ("filter", "group_by", "series", "count_all") if old.get(k) and not new.get(k)}, **new}


def _add_boards(app, spec, now, removed=lambda label: None):
    for d in spec.get("dashboards") or []:
        if d["name"] not in now["boards"]:
            r = _call("POST", _p(app, "/dashboards"), "建仪表盘", json={"name": d["name"]})
            now["boards"][d["name"]] = r.get("dashboard_id") or (r.get("dashboard") or {}).get("dashboard_id")
        path = _p(app, f"/dashboards/{now['boards'][d['name']]}/blocks")
        have = _on_board(app, now["boards"][d["name"]])
        for n in d.get("remove") or []:
            if n in have:
                _call("DELETE", f"{path}/{have.pop(n)['block_id']}", f"去掉图「{n}」")
                removed(f"{d['name']}.{n}")
        new = []
        old = [b for b in d.get("blocks") or [] if b.get("replace") and (b["name"] in have or b["replace"] in have)]
        for b in sorted(old, key=lambda b: -(b.get("position") or [0, 0])[1]):      # 从下往上改，挪位置才不会互相顶开
            cur = have[b["name"] if b["name"] in have else b["replace"]]
            got = _config(app, now["boards"][d["name"]], cur["block_id"])
            diff = set(_change_diff(b, cur, got))
            body = {**({"name": b["name"]} if "名字" in diff else {}), **({"position": dict(zip("xywh", b["position"]))} if "位置" in diff else {}),
                    **({"data_config": _config_patch(b["data_config"], got.get("data_config") or {})} if diff - {"名字", "位置"} else {})}
            if body:
                _call("PATCH", f"{path}/{cur['block_id']}", f"改图「{b['name']}」", json=body)
        for b in d.get("blocks") or []:
            if b["name"] in have or b in old:
                continue
            body = {"name": b["name"], "type": b["type"], "data_config": b["data_config"]}
            if b.get("position"):
                body["position"] = dict(zip("xywh", b["position"]))
            _call("POST", path, f"建图「{b['name']}」", json=body)
            new.append(b)
        for _ in range(2 if old else 0):      # 有被顶开的再摆一次；还摆不到位，读回核对会报
            have = _on_board(app, now["boards"][d["name"]])
            off = [b for b in old + new if b.get("position") and b["name"] in have and list(b["position"]) != _place(have[b["name"]])]
            for b in sorted(off, key=lambda b: -b["position"][1]):
                _call("PATCH", f"{path}/{have[b['name']]['block_id']}", f"摆图「{b['name']}」", json={"position": dict(zip("xywh", b["position"]))})


# ---------------- 读回 ----------------
def _points(d):
    """飞书的图表数据 → [{列名: 值}]"""
    names = {"cur": ENDS["current"], "target": ENDS["target"], **{x["alias"]: x["field_name"] for x in d.get("dimensions") or []}}      # 前两个是进度图的，它没有 measures
    measures = d.get("measures") or []
    names.update({x["alias"]: x.get("field_name") or "行数" for x in measures})
    return [{names.get(k, k): (v or {}).get("value") for k, v in row.items()} for row in d.get("main_data") or []]


def read_charts(app, spec, now):
    out = []
    for d in spec.get("dashboards") or []:
        have = _blocks(app, now["boards"][d["name"]])
        want = [b for b in d.get("blocks") or [] if b["type"] not in ("text", "nps") and b["name"] in have]
        got = _all(lambda b: _points(_call("GET", _p(app, f"/dashboards/blocks/{have[b['name']]}/data"), "读图上的数")), want)
        for b, pts in zip(want, got):
            values = list(ENDS.values()) if b["type"] == "progress" else [x["field_name"] for x in b["data_config"].get("series") or []]
            out.append({"name": b["name"], "values": values, "points": pts[:CHART_ROWS], **({"more": len(pts) - CHART_ROWS} if len(pts) > CHART_ROWS else {})})
    return out


def _empty(charts):
    """试建时一个数都没有的指标：多半是公式没算出来，或者 sample 没覆盖到"""
    out = []
    for c in charts:
        for k in c["values"]:
            if all(p.get(k) is None for p in c["points"]):
                out.append(f"图「{c['name']}」的「{k}」一个数都没有")
    return out


def _settled(app, spec, now):
    """刚写完行，公式要几秒才算完：连着两次读到一样的数才算"""
    last = None
    for _ in range(TRIES):
        cur = read_charts(app, spec, now)
        if cur == last:
            return cur
        last = cur
        time.sleep(PAUSE)
    raise BuildError("图上的数一直在变，没等到算完，过一会儿原样再跑一次")


def verify(app, spec, gone=()):
    """整份读回来再比一遍：还列在要加、要改里的就是没办成，来源变了的列在 conflicts 里"""
    now = look(app)
    add, conflicts, _ = plan(spec, now, app, gone)
    word = {"changed": "没改成", "removed": "没去掉", "relinked": "没重新连上", "retyped": "的类型没改成", "ordered": "的列序没排对"}
    return now, conflicts + [f"「{x}」{word.get(k, '没建上')}" for k, v in add.items() for x in v]


# ---------------- 谁能动、交给谁 ----------------
def _check_can_edit(open_id, app):
    try:
        members = _call("GET", f"/drive/v1/permissions/{app}/members", "看协作者", params={"type": "bitable"}).get("items") or []
        mine = _call("GET", f"/drive/v1/permissions/{app}/members/auth", "看应用能不能编辑",
                     params={"type": "bitable", "action": "edit"}).get("auth_result")
    except FeishuError as e:
        raise BuildError(f"{botconfig.NAME} 应用打不开这份多维表（{e.code}）：请他在右上角「…」→「更多」→「添加文档应用」里加上 {botconfig.NAME}，给可编辑")
    if not any(m.get("member_id") == open_id and m.get("perm") in EDIT for m in members):
        raise BuildError("协作者里没看到他能编辑这份多维表，没有加。让能编辑的人来提，或者新建一份")
    if not mine:
        raise BuildError(f"{botconfig.NAME} 应用在这份多维表里只能看，没有加：请他把 {botconfig.NAME} 应用改成可编辑")
    return members


def _hand_over(open_id, app, fresh):
    if fresh:
        _call("PATCH", f"/drive/v2/permissions/{app}/public", "关掉链接分享", params={"type": "bitable"},
              json={"link_share_entity": "closed", "external_access_entity": "closed"})
    _call("POST", f"/drive/v1/permissions/{app}/members/transfer_owner", "把多维表转给本人",
          params={"type": "bitable", "need_notification": "false", "remove_old_owner": "false", "stay_put": "false", "old_owner_perm": "full_access"},
          json={"member_type": "openid", "member_id": open_id})


def _owner(app):
    d = _call("POST", "/drive/v1/metas/batch_query", "看所有者",
              json={"request_docs": [{"doc_token": app, "doc_type": "bitable"}], "with_url": True})
    m = (d.get("metas") or [{}])[0]
    return m.get("owner_id"), m.get("url"), m.get("title")


def _access(open_id, app):
    """转完过几秒才生效：读到所有者是他才算转好"""
    for i in range(TRIES):
        owner, url, _ = _owner(app)
        if owner == open_id:
            break
        time.sleep(PAUSE)
    pub = _call("GET", f"/drive/v2/permissions/{app}/public", "读分享设置", params={"type": "bitable"}).get("permission_public") or {}
    return {"owner_is_user": owner == open_id, "link_share": pub.get("link_share_entity"), "url": url}


def _audit(open_id, app, title, add, result, reason, flow, status):
    now, n = store.now(), sum(len(v) for v in add.values())
    store.db().execute(
        """INSERT INTO user_writes(open_id, app_token, table_id, table_name, updates, result, reason, flow, status,
           row_count, ok_count, created_at, finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (open_id, app, "base-build", f"[多维表格] {title or app}", json.dumps(add, ensure_ascii=False),
         json.dumps(result, ensure_ascii=False), reason, flow, status, n, n if status == "done" else 0, now, now))
    store.db().commit()


# ---------------- 试建 ----------------
def trial(spec):
    """另建一份试的，写进 sample，读回图上的数，再删掉。有 app 的先复制一份空结构"""
    src = spec.get("app")
    title = f"试建-{spec.get('name') or '仪表盘'}"
    if src:
        d = _call("POST", _p(src, "/copy"), "复制空结构", json={"name": title, "without_content": True})
        app = d.get("base_token") or (d.get("base") or {}).get("base_token")
        if not app:
            raise BuildError("飞书没返回副本的编号，没有试成")
    else:
        app, _ = _new_base(title)
    try:
        now = look(app)
        default = dict(now["tables"]) if not src else {}
        _, conflicts, _ = plan(spec, now, app)
        if conflicts:
            raise BuildError("跟表里已有的对不上，没有试", conflicts=conflicts)
        fresh = []
        tables = _add(app, spec, now, lambda _, name: fresh.append(name))
        _drop_default(app, default, tables)
        sample = spec.get("sample") or {}
        rows = {t["name"]: t.get("rows") for t in spec.get("tables") or [] if t["name"] in fresh}
        for name, got in {**rows, **sample}.items():
            if got:
                _write_rows(app, now, name, got)
        gone = []
        _add_boards(app, spec, now, gone.append)
        now, problems = verify(app, spec, gone)
        off, copied = _finish_copies(app, now, _copies(spec))
        problems += off
        charts = _settled(app, spec, now)
    finally:
        try:
            _call("DELETE", f"/drive/v1/files/{app}", "删掉试建的那份", params={"type": "bitable"})
            left = None
        except (FeishuError, requests.RequestException) as e:
            left = f"试建的那份没删掉（{str(e)[:120]}），在 {botconfig.NAME} 应用自己的空间里，别人看不到：{DOMAIN}/base/{app}"
    return {"status": "trial" if not problems else "failed", "problems": problems, "empty": _empty(charts), "charts": charts,
            **({"copied": [{k: v for k, v in x.items() if k != "url"} for x in copied]} if copied else {}), **({"note": left} if left else {})}


def _drop_default(app, default, tables):
    """新建的多维表自带一张空表，自己的表建好后删掉"""
    for name, tid in default.items():
        if tables.get(name) == tid and len(tables) > 1:
            _call("DELETE", _p(app, f"/tables/{tid}"), "删自带的空表")
            tables.pop(name)


# ---------------- 真建 ----------------
def build(open_id, message, spec, reason, flow, dry_run=False, try_only=False, handover=False):
    if not (open_id or "").startswith("ou_"):
        raise BuildError("--user 要给本人 open_id（ou_ 开头）")
    if not (message or "").startswith("om_"):
        raise BuildError("--message 要给他让做这件事的那条消息（om_ 开头），防重靠它")
    if not isinstance(spec, dict):
        raise BuildError("--file 要给一个 JSON 对象，写法见 base-build --help")
    spec = {**spec, "app": _app(spec.get("app"))}
    given = spec["app"]
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "base_build.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        key = f"base_build:{message}:{open_id}:{given or spec.get('name')}"
        rec = store.get_meta(key) or {}
        app = given or rec.get("app")
        members = _check_can_edit(open_id, app) if given else []
        now = look(app) if app else {"tables": {}, "fields": {}, "boards": {}}
        if any(t.get("copy_view") for t in spec.get("tables") or []):
            # 复制好以后他会在新表里接着改，同一条消息再跑就不碰它了
            old = [t["name"] for t in spec["tables"] if t.get("copy_view") and t.get("name") in now["tables"] and t["name"] in (rec.get("copied") or [])]
            spec["tables"] = [t for t in spec["tables"] if t.get("name") not in old]
            if old and not spec["tables"] and not spec.get("dashboards"):
                return {"status": "done", "app": app, "url": f"{DOMAIN}/base/{app}?table={now['tables'][old[0]]}", "added": {}, "already": old,
                        "note": "这条消息已经复制过了，没有再动"}
            if given:
                _check_room(app, open_id, members, [t for t in spec["tables"] if t.get("copy_view")], now, rec.get("made") or [])
            spec = _expand(spec, given)
        if spec.get("tables"):      # align 只能由 _align 算出来，spec 里自己写的不认
            spec["tables"] = [_align(open_id, given, now, members, t) if t.get("like_view") else {k: v for k, v in t.items() if k != "align"} for t in spec["tables"]]
        bad = check(spec, now["fields"])
        if bad:
            raise BuildError("spec 写得不对，什么都没建", problems=bad)
        undo, gone = [], list(rec.get("removed") or [])
        add, conflicts, keep = plan(spec, now, app, gone, undo)
        if conflicts:
            raise BuildError("跟表里已有的对不上，什么都没加", conflicts=conflicts)
        if dry_run:
            return {"status": "dry_run", "app": app, "add": add, "already": keep, **({"now": undo} if undo else {}),
                    **({"copy": _copy_preview(_copies(spec))} if _copies(spec) else {}),
                    **({"align": _align_report(app, spec, now, add)} if any(t.get("align") for t in spec.get("tables") or []) else {})}
        if try_only:
            return trial(_no_people(spec))
        if not app:
            app, rec["url"] = _new_base(spec["name"].strip())
            rec.update(app=app, at=store.now(), state="building", rows_todo=[])
            store.set_meta(key, rec)
            now = look(app)
            rec["default"] = dict(now["tables"])
            store.set_meta(key, rec)
        if undo:      # 改之前先存下原来的样子，断了重跑也不丢
            rec["undo"] = (rec.get("undo") or []) + undo
            store.set_meta(key, rec)
        default = rec.get("default") or {}

        def progress(kind, name):   # 建一张记一张：断在写行之前，重跑也知道这张还没写。kind 是 removed 的记的是去掉的图
            rec.setdefault(kind, []).append(name)
            if kind == "rows_todo":
                rec.setdefault("made", []).append(name)
            store.set_meta(key, rec)
        tables = _add(app, spec, now, progress)
        _drop_default(app, default, tables)
        rec["default"] = {}
        store.set_meta(key, rec)
        rows = {t["name"]: t.get("rows") for t in spec.get("tables") or []}
        for name in list(rec.get("rows_todo") or []):
            if rows.get(name) and not _has_rows(app, tables[name]):
                _write_rows(app, now, name, rows[name])
            rec["rows_todo"].remove(name)
            store.set_meta(key, rec)
        _add_boards(app, spec, now, lambda label: progress("removed", label))
        now, problems = verify(app, spec, rec.get("removed") or ())
        off, copied = _finish_copies(app, now, _copies(spec))
        problems += off
        rec["copied"] = (rec.get("copied") or []) + [x["name"] for x in copied if x["same"]]
        if (handover or not given) and not problems and not rec.get("handed"):
            _hand_over(open_id, app, fresh=not given)
            rec["handed"] = True
        rec["state"] = "failed" if problems else "done"
        store.set_meta(key, rec)
        access = _access(open_id, app) if rec.get("handed") else {}
        if rec.get("handed") and not access["owner_is_user"]:
            problems.append("转给他了，但还没读到所有者是他")
        out = {"status": "failed" if problems else "done", "app": app, "url": access.pop("url", None) or rec.get("url") or f"{DOMAIN}/base/{app}",
               "added": add, "already": keep, "problems": problems, **access, **({"copied": copied} if copied else {}),
               **({"aligned": _align_report(app, spec, now, add)} if any(t.get("align") for t in spec.get("tables") or []) else {}),
               "dashboards": {n: f"{DOMAIN}/base/{app}?table={i}" for n, i in now["boards"].items() if n in [d["name"] for d in spec.get("dashboards") or []]},
               "charts": read_charts(app, spec, now) if not problems else []}
        _audit(open_id, app, spec.get("name"), add, {"problems": problems, **({"undo": rec["undo"]} if undo else {})}, reason, flow, out["status"])
        return out


def _has_rows(app, table):
    d = _call("GET", f"/bitable/v1/apps/{app}/tables/{table}/records", "看有没有行", params={"page_size": 1})
    return bool(d.get("items"))


def run(a):
    spec = json.load(sys.stdin if a.file == "-" else open(a.file, encoding="utf-8"))
    return build(a.user, a.message, spec, a.reason, a.flow, dry_run=a.dry_run, try_only=a.trial, handover=a.handover)
