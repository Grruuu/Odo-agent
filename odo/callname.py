"""怎么叫同事：有英文名叫英文名（周木子 → Hazel）；没有的，三个字的叫后两个字（唐小宁 → 小宁），
两个字的叫全名（阿澄）。主人本人用 odo.config.json 里 owner.name 写的称呼（botconfig.OWNER_NAME）。

- call_name：一个人该怎么叫。`odo who` 每个人带一个 call，Codex 照着写。
- of：同上，按 open_id 查。卡片上「谁点的」那行小字用。
- full_names：一段话里直接写了哪些同事的全名、该换成什么。发送命令（__main__._style_gate）命中就打回。
"""
import os
import re

from .botconfig import OWNER_NAME

_LATIN = re.compile(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .'’\-]*")
_HAN = r"一-鿿"
_COMPOUND = {"欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "令狐", "司徒", "夏侯"}


def _tokens(display):
    return [t.strip() for t in re.split(r"[（）()/、,，]+", (display or "").strip()) if t.strip()]


def _english(s):
    """飞书里填的英文名：全大写、全小写的改成首字母大写"""
    return s.capitalize() if len(s) > 2 and (s.islower() or s.isupper()) else s


def call_name(display, en_name=None):
    """「周木子（Hazel/禾禾）」→ Hazel；「唐小宁」→ 小宁；「阿澄」→ 阿澄；认不出返回原样"""
    toks = _tokens(display)
    if not toks:
        return (display or "").strip()
    for t in toks[1:]:
        if len(t) > 1 and _LATIN.fullmatch(t):
            return _english(t)
    m = re.fullmatch(rf"[{_HAN}]+\s*({_LATIN.pattern})", toks[0])   # 木子Hazel
    if m:
        return _english(m.group(1).strip())
    m = _LATIN.match(toks[0])                                       # 名字是几个拉丁词的，叫第一个
    if m:
        return _english(m.group(0).split()[0])
    en = (en_name or "").strip()   # 名字后面没写、只填在英文名那一栏的；有人那一栏填的还是中文，不用
    if len(en) > 1 and _LATIN.fullmatch(en):
        return _english(en)
    base = toks[0]
    if re.fullmatch(rf"[{_HAN}]{{3,4}}", base) and not (len(base) == 3 and base[:2] in _COMPOUND):
        return base[-2:]
    return base


def of(open_id):
    """按 open_id 出叫法，卡片上「谁点的」那行用；查不到这个人返回原样"""
    from . import directory, store
    if open_id and open_id == os.environ.get("FEISHU_OWNER_OPEN_ID"):
        return OWNER_NAME
    u = (directory.users().get(open_id) or store.user(open_id) or {}) if open_id else {}
    return call_name(u["name"], u.get("en_name")) if u.get("name") else open_id


def colleagues():
    """{全名: [叫法…]}：全公司通讯录加 Odo 名单里本名是 2–4 个汉字、叫法不是全名的。同名的几个人叫法都列上；主人本人不在里面"""
    from . import directory, store
    who = {r["open_id"]: dict(r) for r in store.db().execute("SELECT open_id, name, en_name FROM users WHERE name IS NOT NULL AND name<>''")}
    who.update(directory.users())   # 通讯录的新，名单里只补通讯录没有的
    out = {}
    for oid, u in who.items():
        base = (_tokens(u["name"]) or [""])[0]
        if oid == os.environ.get("FEISHU_OWNER_OPEN_ID") or base == OWNER_NAME or not re.fullmatch(rf"[{_HAN}]{{2,4}}", base):
            continue
        out.setdefault(base, [])
        call = call_name(u["name"], u.get("en_name"))
        if call not in out[base]:
            out[base].append(call)
    return {k: v for k, v in out.items() if k not in v}


# 别人的原话、文件名、链接、@ 里的名字照原样；收件信息要写真名
_SKIP = re.compile(r"<at\b[^>]*>.*?</at>|“[^”\n]*”|「[^」\n]*」|《[^》\n]*》|\"[^\"\n]*\"|`[^`\n]*`|\[[^\]\n]*\]\([^)\n]*\)|https?://\S+"
                   r"|\S*\.(?:xlsx?|docx?|pdf|pptx?|csv|zip|png|jpe?g|mp4|mov)\b|^[ \t]*>.*$|@[^\s，。,]+", re.M | re.I)
_LONGER = "琪远雨涵怡诗宇媛彤颖妍轩萱霞"   # 两个字的名字后面跟着这些字，多半是另一个三个字的人（唐宁 / 唐宁远）
_REAL = re.compile(r"(?:收件人|寄件人|收货人|联系人|户名|姓名|账号|签名|落款)[^\n，。；;]{0,6}$")


def full_names(text, people=None):
    """[(全名, [叫法…])]：正文里直接写的同事全名。「周木子（Hazel）」「Hazel（周木子）」这种全名和英文名一起写的不算：
    同名分不清、对方不认识这个人时才这么写"""
    people = colleagues() if people is None else people
    if not text or not people:
        return []
    t = _SKIP.sub(lambda m: "\0" * len(m.group(0)), text)
    alt = "|".join(sorted(map(re.escape, people), key=len, reverse=True))
    out = {}
    for m in re.finditer(alt, t):
        name, before, after = m.group(0), t[:m.start()], t[m.end():]
        if re.match(r"\s*[（(]", after) or re.search(r"[A-Za-z]\s*[（(]\s*$", before) or _REAL.search(before):
            continue
        if len(name) == 2 and after[:1] and after[0] in _LONGER:
            continue
        out[name] = people[name]
    return list(out.items())


def problem(text):
    """说话检查的一条：没写全名返回 None"""
    hits = full_names(text)
    if not hits:
        return None
    how = "，".join(f"{n} 叫 {'、'.join(c)}" for n, c in hits)
    return (f"直接叫了全名：{how}。换成这个叫法；同名分不清的写成「Hazel（周木子）」；"
            "对方不认识他、要靠名字去找人的，或者收件信息这类要写真名的，加 --style-ok")
