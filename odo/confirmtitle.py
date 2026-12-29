"""写表确认卡的标题：直接说要改成什么，不只报改几格。

原来是「确认以你的身份改 79 格？」，不点开正文看不出改什么。多维表从改动本身取（给谁、填哪一列、改成什么）；
电子表格的格子没有列名，取 --reason 开头那句。「用你的身份」挪到正文第一行灰字，不占标题。
"""
import re

NAME, FIELD, VALUE, TABLE = 24, 18, 16, 22   # 标题里名字 / 列名 / 新值 / 表名最多几个字
SAID_EN = 60
SAID = 26                                    # reason 开头那句超过这么长就不拿来当标题
_LEAD = re.compile(r"^(按你|按菲|点|回晚|这次|早上|昨天|测试加列)")
_CJK, _ASCII = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]"), re.compile(r"[A-Za-z0-9@_)]")
_VERBS = ("改", "填", "补", "加", "换", "写", "删", "更新", "汇总", "除以", "定价", "折", "取", "清空", "恢复", "登记", "整理")


def clip(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _join(*parts):
    """拼成一句，接缝处中文挨着英文数字的空一格；名字、列名本身照表里的写法不动"""
    out = ""
    for p in (str(p) for p in parts if p):
        a, b = out[-1:], p[:1]
        if a and (_CJK.match(a) and _ASCII.match(b) or _ASCII.match(a) and _CJK.match(b)):
            out += " "
        out += p
    return out


def _names(labels, n):
    """一两个就点名，多了返回空，由标题报数"""
    labels = [clip(x, NAME) for x in labels if str(x or "").strip()]
    text = "、".join(labels)
    return text if len(labels) == n and n <= 2 and len(text) <= NAME + 6 else ""


def _fields(names):
    names = [re.sub(r"^[^\w#]+", "", f) or f for f in names]   # 列名前面的 🔴 🟡 不带进标题
    if len(names) > 1 and len("、".join(names)) > FIELD + 6:
        return _join(clip(names[0], FIELD), f"等 {len(names)} 列")
    return "、".join(clip(f, FIELD) for f in names)


def bitable(rows, new_cols=()):
    """改多维表：「把 Ross Jukes 的发货状态改成「已发货」？」「给 10 行填上物流单号？」。new_cols：这次要新加的列名"""
    from .userbitable import plain
    changes = [c for r in rows for c in r["changes"]]
    names = list(dict.fromkeys(c["field"] for c in changes))
    who, what = _names([r["label"] for r in rows], len(rows)) or f"{len(rows)} 行", _fields(names)
    if new_cols:
        cols = _fields(list(new_cols))
        return _join("加", cols, "" if cols.endswith(" 列") else "列", f"，填 {len(rows)} 行？")
    before = [plain(c["before"], c.get("type")).strip() for c in changes]
    after = [plain(c["after"], c.get("type")).strip() for c in changes]
    if not any(after):
        return _join("把", who, "的", what, "清空？")
    value = after[0] if len(names) == 1 and len(set(after)) == 1 and len(after[0]) <= VALUE and "\n" not in after[0] else ""
    if not any(before):
        return _join("给", who, "填上", what, f"「{value}」？" if value else "？")
    return _join("把", who, "的", what, f"改成「{value}」？") if value else _join("更新", who, "的", what, "？")


def add(rows, table):
    who = _names([r["label"] for r in rows], len(rows))
    return f"往「{clip(table, TABLE)}」加 {len(rows)} 行{'：' + who if who else ''}？"


def delete(rows, table):
    who = _names([r["label"] for r in rows], len(rows))
    return f"从「{clip(table, TABLE)}」删掉 {len(rows)} 行{'：' + who if who else ''}？"


def split(labels, field, total):
    return _join("把", _names(labels, len(labels)) or f"{len(labels)} 行", f"按「{clip(field, FIELD)}」拆成 {total} 行？")


def said(reason):
    """reason 开头那句能不能直接当标题：不长、说的是改什么。返回 (那句, 是不是整条 reason)；不行返回 (None, False)"""
    text = " ".join(str(reason or "").split()).rstrip("。！!～~？?. ")
    if not re.search(r"[\u4e00-\u9fff]", text):     # 写给英语同事的
        first = re.split(r"[.;!?] ", text)[0]
        return (first, first == text) if 6 <= len(first) <= SAID_EN else (None, False)
    first = re.split(r"[。；;！!～~]", text)[0].strip()
    for s in (text, first, re.split(r"[，,]|（(?!第? ?\d+ ?[/批])", first)[0].strip()):
        if 6 <= len(s) <= SAID and len(re.findall(r"[\u4e00-\u9fff]", s)) >= 4 and not _LEAD.match(s) and any(v in s for v in _VERBS):
            batch = re.search(r"第 ?\d+ ?批|\d+/\d+", text)      # 分几张卡发的，标题要分得开
            return (f"{s}（{batch[0]}）" if batch and batch[0] not in s else s), s == text
    return None, False


def cells(plan, reason, tab):
    """改电子表格格子：「老品月销量按现值九折四舍五入到十位（7/7），共 79 格？」。返回 (标题, reason 是不是已经全写进标题)"""
    todo = plan["cells"]
    n = len(todo)
    s, whole = said(reason)
    if s:
        return (f"{s}?" if not re.search(r"[\u4e00-\u9fff]", s) else f"{s}，共 {n} 格？"), whole
    heads = [c["label"].rsplit(" · ", 1)[-1] for c in todo if " · " in (c.get("label") or "")]
    if len(heads) == n:
        return _join(f"更新「{clip(tab, TABLE)}」的", _fields(list(dict.fromkeys(heads))), f"，共 {n} 格？"), False
    return f"改「{clip(tab, TABLE)}」的 {todo[0]['ref']}{f' 等 {n} 格' if n > 1 else ''}？", False
