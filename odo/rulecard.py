"""手册要点：新开对话时，把手册每条规矩的一句话要点连行号放进开场。

手册长了以后，回复、在办对话里没有一条读全过：它 cat 整本时自己限了输出长度，中间全被截掉，
每条对话只看到两成左右的行，中间那些章节几乎没有对话看到过。放进开场的这份一条不少，要细则时按行号读原文。
要点从手册现生成，手册改了这里跟着变，不用另外维护：有粗体的取粗体那句，没有的取第一句。
"""
import os
import re

from . import botconfig

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = "codex/handbook.md"
GROUP = "codex/group-chat.md"
TODO = "codex/handbook/todos-abilities-jobs.md"
# 这几类对话开场附哪几份的要点；没列的只附主手册
# 后面的数是列到第几层，更深的只标「＋几条」
DOCS = {"group": ((GROUP, 1), (MAIN, 0)), "todo": ((MAIN, 1), (TODO, 0))}
MAIN_DEPTH, SYSTEM_DEPTH = 1, 0

MAX_ITEM = (64, 60, 44)     # 一条要点最长多少字，按层级；超了在标点处截
# 出处：「（主人 12-09）」「（12-01 带教）」「（小禾 12-09）」这类括号，要点里不带
SOURCE = re.compile(r"（[^（）]*(?:主人|" + re.escape(botconfig.OWNER_NAME) + r"|带教|\d{1,2}-\d{1,2}|D-\d+)[^（）]*）")
ITEM = re.compile(r"(\s*)(?:[-*]|\d+\.)\s+(.*)")
TABLE = re.compile(r"\| (.+?) \| `([^`]+\.md)`")
EXAMPLE = re.compile(r"(?:反?例[：:]|例$|\d{1,2}-\d{1,2})")     # 例子、教训的经过不进要点
STOP = "。；！？"


def _cut(s, n):
    s = re.sub(r"\s+", " ", s).strip(" ：:。；，、→")
    if len(s) <= n:
        return s
    at = max(s.rfind(c, n // 2, n) for c in STOP + "，、：")
    s = s[:at if at > 0 else n]
    return s + ("`" if s.count("`") % 2 else "") + "…"


def headline(body, depth=0):
    """一条规矩的那一句；例子、经过返回空"""
    t, n = SOURCE.sub("", body).strip(), MAX_ITEM[min(depth, 2)]
    if EXAMPLE.match(t.lstrip("*")):
        return ""
    m = re.match(r"\*\*(.+?)\*\*(.*)", t)
    if m:
        head, rest = m.group(1).strip(" ：:。"), m.group(2).lstrip("。，：: ")
        # 粗体只是个小标题（「闭环」「查数」「他做完了」）时，把后面第一句也带上
        if len(head) < 14 and rest and not re.search(r"[？?]$", head):
            head += "：" + re.split(rf"(?<=[{STOP}])", rest.replace("**", ""))[0]
        return _cut(head, n)
    return _cut(re.split(rf"(?<=[{STOP}])", t.replace("**", ""))[0], n)


def digest(text):
    """[(行号, 层级, 要点)]，标题的层级是 -1"""
    out, code, example = [], False, None
    for i, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("```"):
            code = not code
            continue
        if code or not line.strip():
            continue
        if line.startswith("#"):
            if i > 1:
                out.append((i, -1, SOURCE.sub("", line.lstrip("# ")).strip()))
            example = None
            continue
        row = TABLE.match(line)     # 分册索引：什么场景开哪本
        if row:
            out.append((i, 0, f"{_cut(row.group(1).replace('*', ''), 90)} → {row.group(2)}"))
            continue
        m = ITEM.match(line)
        if m:
            depth = len(m.group(1)) // 2
        elif line.startswith("**"):
            depth, m = 0, re.match(r"()(.*)", line)
        else:
            continue
        if example is not None and depth > example:      # 例子底下的分点跟着例子走
            continue
        example, head = None, headline(m.group(2), depth)
        if not head:
            example = depth
            continue
        out.append((i, min(depth, 2), head))
    # 底下什么都没有的标题不列
    return [x for n, x in enumerate(out) if x[1] >= 0 or (n + 1 < len(out) and out[n + 1][1] >= 0)]


def _read(path, root=None):
    with open(path if os.path.isabs(path) else os.path.join(root or ROOT, path), encoding="utf-8") as f:
        return f.read()


def render(path, depth=2, root=None):
    """depth：列到第几层；没列出来的在上一条后面标「＋几条」，不让人以为没有了"""
    out, more = [f"〔{path}〕"], 0

    def close():
        if more:
            out[-1] += f"（＋{more} 条）"
    for i, d, head in digest(_read(path, root)):
        if d > depth:
            more += 1
            continue
        close()
        more = 0
        out.append(f"【{head}】" if d < 0 else f"{i} {'·' * d}{head}")
    close()
    return out


def docs_for(agent, system_doc=None):
    """[(哪份, 列到第几层)]；system_doc 是这次多半要用的系统手册"""
    return [*DOCS.get(agent, ((MAIN, MAIN_DEPTH),)), *([(system_doc, SYSTEM_DEPTH)] if system_doc else [])]


def lines(agent, system_doc=None, root=None):
    """开场那一段"""
    docs = docs_for(agent, system_doc)
    out = ["手册每条规矩的要点都在下面，前面的数字是行号，（＋N 条）是底下还有 N 条细则。前面和 AGENTS.md 里说的「先读手册」，读这份就算读过。",
           f"照要点办、照要点说；要办的事跟哪几条有关、要点不够用，就 `sed -n '起,止p' {docs[0][0]}` 只读那几行全文再动手，几处一次读全。"
           "别 cat 整本：一次读不完，中间会被截掉。"]
    for d, depth in docs:
        out += render(d, depth, root)
    return out
