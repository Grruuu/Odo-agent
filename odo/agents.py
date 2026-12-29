"""每类会话的定义（agents/*.md，主人 11-27 参考 Managed Agents 的 Agent 定义，见 agents/README.md）。

    agents.intro("reply")            # 开场那几行（list）
    agents.intro("todo", resumed=True)           # 续接；没有这一节返回 None，由调用方自己给
    agents.section("todo", "合并")
    agents.setting("reply", "deep_effort", "xhigh")
    agents.tiers("reply")  /  agents.agent_for_kind("回复")
"""
import os
import re

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents")
_cache = {}


def _load(name):
    path = os.path.join(DIR, name + ".md")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    hit = _cache.get(name)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = {}, text
    if text.startswith("---"):
        head, _, body = text[3:].partition("\n---")
        for line in head.strip().splitlines():
            k, _, v = line.partition(":")
            if k.strip():
                meta[k.strip()] = v.split("#")[0].strip()
    sections, cur = {}, None
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1)
            sections[cur] = []
        elif cur is not None:
            sections[cur].append(line)
    for k, v in sections.items():
        while v and not v[-1].strip():
            v.pop()
        while v and not v[0].strip():
            v.pop(0)
    d = {"meta": meta, "sections": sections}
    _cache[name] = (mtime, d)
    return d


def names():
    try:
        return sorted(f[:-3] for f in os.listdir(DIR) if f.endswith(".md") and f != "README.md")
    except OSError:
        return []


class _Fmt(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def section(agent, title, **fmt):
    d = _load(agent)
    lines = (d or {}).get("sections", {}).get(title)
    if lines is None:
        return None
    from . import botconfig
    if botconfig.NAME != "Odo":   # agents/*.md 里的「Odo」是框架代号，开场白里换成机器人自己的名字
        lines = [ln.replace("Odo", botconfig.NAME) for ln in lines]
    if fmt:
        vals = _Fmt(fmt)
        return [ln.format_map(vals) for ln in lines]
    return list(lines)


def intro(agent, resumed=False, **fmt):
    return section(agent, "续接" if resumed else "开场", **fmt)


def setting(name, key, default=None):
    d = _load(name)
    v = ((d or {}).get("meta") or {}).get(key)
    return v if v else default


def _list(v):
    return [x.strip() for x in re.split(r"[,，、\s]+", v or "") if x.strip()]


def tiers(name):
    d = _load(name)
    if not d or "tiers" not in d["meta"]:
        return None
    return set(_list(d["meta"]["tiers"]))


def kind_map():
    out = {}
    for n in names():
        for k in _list(setting(n, "kinds", "")):
            out[k] = n
    return out


def agent_for_kind(kind):
    return kind_map().get(kind or "", "reply")
