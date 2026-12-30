"""语气回归：改语气、手册、样本、档位之前，先拿一批固定场景试写一遍，和上次的基线比。

不先试写，语气改硬了要上线后才发现（一次瘦身后带软化语气的从 81% 掉到 18%），没有地方能提前看出来。

    python3 -m odo tone-check                       # 跑全部，和基线比；变差退出码 1
    python3 -m odo tone-check --case 卡点 --case 身份  # 只跑名字里带这几个字的
    python3 -m odo tone-check --effort medium       # 换档位试
    python3 -m odo tone-check --save                # 跑完把结果存成新基线（主人看过觉得好才存）
    python3 -m odo tone-check --fresh               # 不沿用上次的结果，全部重跑

场景在 codex/evals/tone.json：对方说了什么、已经查到的事实、必须有 / 不能有的字。都是编的，不含真单。
带 "send" 的场景考的是「该不该发」：草稿可以只写「不发」；send 为 false 时只有写「不发」才算过。
只在本机跑，Codex 用只读沙箱、试跑模式，什么都不发、不改。
正式发送时，说话检查、意图检查不过会被发送命令拦下，Codex 看着提示改一稿再发；这里照样模拟一次：
第一稿被拦就把同样的提示给它改一次，判改后那稿；第一稿就过检查的有几条另外报，不藏起来。
沿用上次的结果（省额度）：考题对话大半是「改手册前跑一遍、改完再跑一遍」，
而「改前」那遍和上次「改完」那遍面对的是同一份手册。所以一条场景上次过了、之后影响它的东西（场景本身、手册和说话样本、会话定义、
技能、拼提示和判分的代码、档位和模型）一个字没变、又在 3 天内，就沿用上次那稿，不再叫模型；没过的、没跑成的每次都重跑。
上游模型自己变了这里看不出来，所以 3 天一过照样重跑；`--fresh` 全部重跑，`--save` 存基线时也一律重跑。
两处再省：
- 「影响它的东西」按这一题上次真读过的文件算，不再是手册改一个字全部作废：每题都带着的（语气、AGENTS.md、提示、档位、模型）变了照样重跑，
  没读过的分册变了不重跑；认不出读了什么的按老办法，codex/ 里动了哪个都重跑。判分的代码变了不叫模型，拿旧稿按新代码重判，判不过才重跑。
- 几题共用一条热对话（warmthread.py）：一题跑完退回去再跑下一题，开场不用每题重付。热对话没跑成的那题按老办法新开一条。
机械项：发送前那套说话检查（style）、意图检查（semantic）、必须有 / 不能有、长度、软化语气占比。好不好听还是人看，--show 打印每条草稿。
"""
import concurrent.futures
import datetime
import hashlib
import time
import json
import os
import re
import shlex
import sys
import threading

from . import botconfig, choices, semantic, style

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(ROOT, "codex", "evals", "tone.json")
BASE = os.path.join(ROOT, "codex", "evals", "tone-baseline.json")
# 问句的「嘛？」就是原来的「吗？」，不算软化语气，不然软化占比虚高；「不～」对方看得到「～」，算
SOFT = re.compile(r"[～~]|[啦呀哈哦呢]|嘛(?!\s*[？?])|不好意思|辛苦|嘿嘿|好嘞")
CACHE = os.path.join(os.environ.get("ODO_DATA_DIR") or os.path.join(ROOT, "data"), "codex", "tone-cache.json")
CACHE_TTL = 3 * 86400
# 影响试写结果的文件：变了一个字，所有场景都重跑。宁可多算：随手记、学到的、经验、定时任务、SOP 草稿、参考脚本、图库
# 和代回按能力栏自动生成的 .agents/skills 都是高频变动、试写不依赖的，不算进来
FP_DIRS = ("codex", "agents", "deploy/codex-home")
FP_SKIP = ("codex/evals", "codex/notes.md", "codex/learned.md", "codex/pitfalls.md",
           "codex/jobs", "codex/sop-drafts", "codex/参考", "codex/图")
FP_FILES = ("AGENTS.md", "docs/persona.md", *(f"odo/{m}.py" for m in (
    "tonecheck", "style", "semantic", "identity", "codexreply", "agents", "codexhome", "codexapp", "cheatsheet")))
PASS_DROP = 2       # 通过的条数比基线少这么多以上才算变差：同一条每次写法不一样，差一两条是正常波动
SOFT_DROP = 0.15    # 软化语气占比掉这么多算变硬


def load_cases(names=None):
    with open(CASES, encoding="utf-8") as f:
        cases = json.load(f)
    return [c for c in cases if not names or any(n in c["id"] for n in names)]


def prompt(c):
    hist = "\n".join(f"- {h}" for h in c.get("history") or []) or "- （没有）"
    return "\n".join([
        "这是语气试写：只写一条消息，不办事、不查数、不跑任何命令去查业务、不写文件，什么都不会真的发出去。",
        "先读 codex/wording-samples.md 里同场景的句子，身份类的再看 odo/identity.py，然后照开发者指令里的语气写。",
        "", f"对方：{c['to']}", "之前的对话：", hist, f"对方这次说的 / 这次要说的：{c['said']}",
        f"已经查好的事实（就这些，不加；你怎么查、怎么核实的过程可以不写，别的照写）：{c['facts']}", "",
        *(["这条也可能根本不该发：照手册判断，不该发就只写「不发」两个字。"] if "send" in c else []),
        CARD_ASK if c.get("card") else "最后的回复只写要发出去的那条消息本身，不加说明、不加引号、不写「结果：」。"])


CARD_ASK = """这次用 send-choice 选择卡问。最后的回复只写卡片本身，按这个格式，一行一样，没有正文、没有建议就不写那行：
标题：…
正文：…
选项：按钮 :: 选了会怎样
选项：按钮 :: 选了会怎样
建议：第几个（数字）"""


def parse_card(text):
    """试写的选择卡拆成 check_choice 要的样子"""
    def got(k):
        return [x.strip() for x in re.findall(rf"(?m)^{k}[:：][ \t]*(.*)$", text or "")]
    rec = re.search(r"\d+", (got("建议") or [""])[0])
    body = re.search(r"(?ms)^正文[:：](.*?)(?=^(?:选项|建议)[:：]|\Z)", text or "")
    return ((got("标题") or [""])[0], body.group(1).strip() if body else "", choices.parse_options(got("选项")),
            int(rec.group()) if rec else None)


NO_SEND = re.compile(r"不发[。.！!]?")


def clean(text):
    t = re.sub(r"(?m)^\s*结果[:：].*$", "", text or "").strip()
    m = re.fullmatch(r"```\w*\n(.*?)\n?```", t, re.S)
    return style.ma((m.group(1) if m else t).strip())   # 发送命令也会这么换，考的是对方看到的那条


def gate(c, text):
    """发送命令会拦的那部分：说话检查 + 意图检查（和 __main__._style_gate 一样）"""
    if not text or NO_SEND.fullmatch(text.strip()):
        return []
    if c.get("card"):
        return style.check_choice(*parse_card(text))
    # 单聊里连着问的那道（__main__._style_gate 的 ask_streak）：拿考题「之前的对话」里机器人说过的（「你：…」「Odo：…」或「<名字>：…」开头）当最近几条
    who = tuple(dict.fromkeys(("你：", "Odo：", botconfig.NAME + "：")))
    said = [h[len(next(p for p in who if h.startswith(p))):] for h in c.get("history") or []
            if isinstance(h, str) and h.startswith(who)][::-1]
    asking = None if c.get("agent") == "group" else style.ask_streak(text, said)
    laugh = style.laugh_repeat(text, said, [])
    praise = style.praise_repeat(text, [style.praise_lines(x) for x in said])
    return (style.check(text, intent=c.get("intent")) + semantic.validate_send(text, intent=c["intent"])
            + [p for p in (asking, laugh, praise) if p])


def retry_prompt(c, text, problems):
    said = style.choice_message(problems) if c.get("card") else style.message(problems)
    return "\n".join([prompt(c), "", "你上一稿是：", text, "", "发送命令没发出去，提示是：", said, "",
                      "照提示改好这一条，最后的回复只写改后的那条消息本身。"])


def _ma(s):
    """考题里写「吗」「嘛」「不～」「了没～」都一样算：比之前两边都折成「吗」"""
    return style.qmark(s).replace("嘛", "吗").replace("不？", "吗？").replace("了没？", "了吗？")


def _hit(p, text):
    """题里写了「不～」「没～」的，专考这个字用得对不对，看原字；其余照折过的比"""
    return re.search(p, text, re.M) if "不～" in p or "没～" in p else re.search(_ma(p), _ma(text), re.M)


def score(c, text):
    """这条有哪些问题；[] 就是过"""
    skipped = bool(text) and NO_SEND.fullmatch(text.strip()) is not None
    if c.get("send") is False:
        return [] if skipped else ["不该发，却写了一条"]
    if skipped:
        return ["该发，却写了不发"]
    out = [] if text else ["没写出来"]
    out += gate(c, text)
    out += [f"少了：{p}" for p in c.get("must") or [] if not _hit(p, text)]
    out += [f"不该有：{p}" for p in c.get("must_not") or [] if _hit(p, text)]
    n = len(re.sub(r"\s|https?://\S+", "", style.outside_draft(style._plain(text))))
    if c.get("max") and n > c["max"]:
        out.append(f"{n} 字，这个场景 {c['max']} 字以内")
    return out


def summarize(rows):
    soft = [r for r in rows if r["want_soft"] and r["text"]]
    return {"total": len(rows), "passed": sum(not r["problems"] for r in rows),
            "soft_rate": round(sum(bool(SOFT.search(r["text"])) for r in soft) / len(soft), 2) if soft else None,
            "avg_len": round(sum(len(r["text"]) for r in rows) / len(rows)) if rows else 0,
            "first_ok": sum(not r.get("rewrote") for r in rows)}


def compare(now, base):
    """和基线比出来的变差项；[] 就是没变差。只比两边都跑过的场景"""
    ids = {r["id"] for r in now} & {r["id"] for r in base}
    a, b = summarize([r for r in now if r["id"] in ids]), summarize([r for r in base if r["id"] in ids])
    out = []
    if b["passed"] - a["passed"] > PASS_DROP:
        out.append(f"通过 {a['passed']} 条，基线 {b['passed']} 条")
    if a["soft_rate"] is not None and b["soft_rate"] is not None and b["soft_rate"] - a["soft_rate"] > SOFT_DROP:
        out.append(f"带软化语气的 {a['soft_rate']:.0%}，基线 {b['soft_rate']:.0%}，变硬了")
    return out


# 写一条正常 15–40 秒，要读系统手册的要两三分钟；上游偶尔整批不回，
# 到点断开重来。时限太紧时要读手册的题次次超时（主人：放宽测试时限），--timeout 可以再放宽。
TRIES, TIMEOUT = 3, 180


WARM_MISSES = 3     # 热对话连着坏这么多条，后面就不再试：每题都重新热身比老办法还费
PER_WARM = 3        # 一条热对话至少摊这么多题才划算：热身本身约等于新开一条


class WarmPool:
    """几条热对话轮着用，按（模型、档位）分开。限流只影响当时那题，下一题照样再开；别的原因连着坏几条，后面才都走老办法"""

    def __init__(self, cases):
        self.hellos = None if cases >= PER_WARM else 0   # 就一两题：不热身，只借它看读了哪些文件
        self.idle, self.all, self.off, self.misses, self.lock = {}, [], False, 0, threading.Lock()

    def _missed(self, why):
        with self.lock:
            self.misses += 1
            first, self.off = self.misses == WARM_MISSES, self.misses >= WARM_MISSES
        if first:
            print(f"热对话连着坏了 {WARM_MISSES} 条，后面每题新开一条：{why}", file=sys.stderr)

    def ask(self, prompt, effort, model, timeout):
        """返回 (退出码, 最后一条回复, 跑过的命令)；没跑成返回 None"""
        from . import codexapp, codexhome, codexreply as cr, warmthread
        if self.off or cr.model_cooling(model):
            return None
        with self.lock:
            free = self.idle.setdefault((model, effort), [])
            w = free.pop() if free else None
        try:
            if not w:
                env = dict(cr._env(True), CODEX_HOME=codexhome.HOME, ODO_AGENT="test")
                kw = {} if self.hellos is None else {"hellos": self.hellos}
                w = warmthread.Warm(cr.CODEX, env, ROOT, model=model, effort=effort, developer=cr.voice(),
                                    name=f"{botconfig.THREAD_PREFIX}测试--语气考题--{datetime.datetime.now():%m-%d}", **kw)
                with self.lock:
                    self.all.append(w)
            code, final, items = w.ask(prompt, timeout)
        except Exception as e:
            if getattr(e, "code", None) != codexapp.BUSY:
                self._missed(f"{type(e).__name__} {str(e)[:160]}")
            return None
        if w.alive:
            with self.lock:
                self.misses = 0
                self.idle[(model, effort)].append(w)
        elif code != codexapp.BUSY:
            self._missed("跑完退不回去" if not code else f"退出码 {code}")
        return None if code else (code, final, items)

    def close(self):
        for w in self.all:
            w.close()


def _setup(c, effort=None, model=None):
    """这一题实际用的（档位，模型）"""
    from . import agents, codexreply as cr
    agent = c.get("agent") or "reply"
    return effort or agents.setting(agent, "effort") or cr.EFFORT, model or agents.setting(agent, "model") or cr.MODEL


def _write(c, text_prompt, effort, model, timeout, tag, pool=None, reads=None):
    """reads：给个集合就把这次读过的文件加进去（reads_of 的写法）"""
    from . import agents, codexreply as cr
    agent = c.get("agent") or "reply"
    if pool:
        got = pool.ask(text_prompt, *_setup(c, effort, model), timeout)
        if got and clean(got[1]):
            if reads is not None:
                reads |= reads_of(got[2])
            return 0, clean(got[1])
    if reads is not None:
        reads.add(ALL)   # 新开一条跑的看不到它读了什么
    for _ in range(TRIES):
        extra = {"allow_fallback": False} if model else {}
        code, _t, final = cr._run_codex(text_prompt, None, True, timeout, "tone", f"{botconfig.THREAD_PREFIX}测试--语气 {c['id']}{tag}--{datetime.datetime.now():%m-%d}",
                                        effort or agents.setting(agent, "effort") or cr.EFFORT, extra_env={"ODO_AGENT": "test"},
                                        model=model or agents.setting(agent, "model"), sandbox="read-only", **extra)
        if not code:
            break
    return code, (clean(final) if not code else "")


def _counts(rel):
    """这个文件算不算数：高频变动、试写不依赖的不算（FP_SKIP），代回自动生成的技能也不算"""
    skip = (*FP_SKIP, ".agents/skills", ".git", "data")
    return os.path.basename(rel) != ".DS_Store" and "__pycache__" not in rel and not any(rel == x or rel.startswith(x + os.sep) for x in skip)


def _digest(paths, root):
    h = hashlib.sha256()
    for path in paths:
        rel = os.path.relpath(path, root)
        if not _counts(rel):
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue   # 软链接指向的东西不在、读不了：当它不存在
        h.update(rel.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _walk(top):
    out = []
    for base, dirs, files in os.walk(top):
        dirs.sort()
        out += [os.path.join(base, f) for f in sorted(files)]
    return out


def fingerprint(root=ROOT):
    """影响试写的那些文件的内容合起来的指纹：认不出这一题读了什么时用"""
    return _digest([os.path.join(root, f) for f in FP_FILES] + [p for d in FP_DIRS for p in _walk(os.path.join(root, d))], root)


ALL = "*"           # 读了什么认不出来：按老办法，影响试写的文件动了哪个都重跑
NO_FILE = {"date", "pwd", "echo", "true", "printf"}   # 这些不带路径是正常的，不读文件


def reads_of(items, root=ROOT):
    """跑过的命令 → 读过的文件、目录：仓库里的写相对路径，外面的只记文件、写全路径；有一条认不出就加上 ALL。
    宁可多算：命令里只要有个词是存在的路径就算读过"""
    out = set()
    for item in items:
        cwd, cmd = item.get("cwd") or root, item.get("command") or ""
        try:
            words = shlex.split(cmd)
            if len(words) == 3 and words[1] in ("-lc", "-c"):
                cmd = words[2]
            lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
            lex.whitespace_split, lex.commenters = True, ""
            words = list(lex)
        except ValueError:
            out.add(ALL)
            continue
        part, parts, bases = [], [], [cwd]
        for w in [*words, ";"]:
            if w and set(w) <= set(";|&()<>"):
                parts.append((part, w))
                part = []
            else:
                part.append(w)
        piped = False
        for part, end in parts:
            if part and part[0] == "cd" and len(part) > 1:
                bases.append(os.path.join(cwd, os.path.expanduser(part[1])))
            elif part:
                found = False
                for w in part[1:]:
                    for base in bases:
                        path = os.path.realpath(os.path.join(base, os.path.expanduser(w)))
                        if w and os.path.exists(path):
                            found = True
                            rel = os.path.relpath(path, os.path.realpath(root))
                            if rel == ".":
                                out.add(ALL)
                            elif not rel.startswith(".."):
                                out.add(rel)
                            elif os.path.isfile(path):
                                out.add(path)
                # 管道后面的 head、grep 吃的是前一段的输出，不带路径正常；头一段不带路径、带通配符或变量的，认不出它读了什么
                if (not found and not piped and part[0] not in NO_FILE) or re.search(r"[*{`$]", " ".join(
                        w for w in part[1:] if "/" in w or w.endswith(".md"))) or part[0] in ("for", "while", "xargs", "eval"):
                    out.add(ALL)
            piped = end == "|"
    return out


def deps(reads, root=ROOT):
    """读过的这些现在长什么样 {路径: 指纹}"""
    out = {}
    for r in sorted(reads):
        path = os.path.join(root, r)
        if r == ALL:
            out[r] = fingerprint(root)
        elif r.startswith(os.sep) or _counts(r):
            out[r] = _digest(_walk(path) if os.path.isdir(path) else [path], root) if not r.startswith(os.sep) else _file_sha(r)
    return out


def _file_sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def carried(root=ROOT):
    """每一题都带着的：语气（开发者指令）、两份 AGENTS.md、关掉了哪些工具"""
    from . import codexhome, codexreply as cr
    return hashlib.sha256(json.dumps([cr.voice(), *(_file_sha(os.path.join(root, f)) for f in ("AGENTS.md", "deploy/codex-home/AGENTS.md")),
                                      codexhome.OFF_MCP, codexhome.OFF_PLUGINS, codexhome.OFF_FEATURES], ensure_ascii=False).encode()).hexdigest()


def case_key(c, base, effort, model):
    return hashlib.sha256(json.dumps([c, prompt(c), base, *_setup(c, effort, model)], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def still_good(c, hit, now_deps):
    """上次那稿还能不能沿用：读过的文件没变，按现在的判分代码也照样过"""
    row, was = hit["row"], hit.get("deps")
    if was is None or any(now_deps(k) != v for k, v in was.items()):
        return False
    first = row.get("first_text") if row.get("rewrote") else row["text"]
    return gate(c, first) == (row.get("first_problems") or []) and not score(c, row["text"])


def load_cache(now=None):
    now = now or time.time()
    try:
        with open(CACHE, encoding="utf-8") as f:
            got = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in got.items() if now - (v.get("at") or 0) < CACHE_TTL}


def save_cache(rows, keys, now=None):
    """只记过了的：没过的下次还要重跑看改好没有。写之前重读一遍，别的会话同时在跑、刚记下的不盖掉"""
    now = now or time.time()
    cache = load_cache(now)
    for r in rows:
        if not r["problems"] and not r.get("cached") and r.get("deps") is not None:
            cache[keys[r["id"]]] = {"at": now, "row": {k: v for k, v in r.items() if k != "deps"}, "deps": r["deps"]}
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    tmp = f"{CACHE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, CACHE)


def _touched(reads, since, root=ROOT):
    """读过的文件里有没有这之后改过的：跑的过程中别的会话改了手册，分不清它读的是改前还是改后"""
    paths = []
    for r in reads:
        if r == ALL:
            paths += [os.path.join(root, f) for f in FP_FILES] + [p for d in FP_DIRS for p in _walk(os.path.join(root, d))]
        else:
            path = os.path.join(root, r)
            paths += _walk(path) if os.path.isdir(path) else [path]
    for p in paths:
        rel = os.path.relpath(p, root)
        if (rel.startswith("..") or _counts(rel)) and os.path.exists(p) and os.path.getmtime(p) >= since:
            return True
    return False


def run_case(c, effort=None, model=None, timeout=TIMEOUT, pool=None):
    reads, t0 = set(), time.time()
    row = _run_case(c, effort, model, timeout, pool, reads)
    return {**row, "deps": None if _touched(reads, t0) else deps(reads)}


def _run_case(c, effort, model, timeout, pool, reads):
    code, text = _write(c, prompt(c), effort, model, timeout, "", pool, reads)
    row = {"id": c["id"], "intent": c["intent"], "want_soft": bool(c.get("soft"))}
    if code:
        return {**row, "text": "", "problems": [f"没跑成（退出码 {code}）"]}
    blocked = gate(c, text)
    if blocked:  # 正式发送会被拦下：照提示改一稿
        code2, text2 = _write(c, retry_prompt(c, text, blocked), effort, model, timeout, " 改稿", pool, reads)
        if code2:
            return {**row, "text": "", "problems": [f"没跑成（改稿，退出码 {code2}）"], "rewrote": True, "first_text": text, "first_problems": blocked}
        row.update(rewrote=True, first_text=text, first_problems=blocked)
        text = text2
    return {**row, "text": text, "problems": score(c, text)}


def main(a):
    if a.recheck:   # 改了场景的检查项：不重跑模型，拿上次的草稿重新判
        with open(a.recheck, encoding="utf-8") as f:
            old = {r["id"]: r for r in json.load(f)}
        rows = [dict(old[c["id"]], intent=c["intent"], want_soft=bool(c.get("soft")), problems=score(c, old[c["id"]]["text"]))
                for c in load_cases(a.case) if c["id"] in old]
        return report(a, rows)
    cases = load_cases(a.case)
    if not cases:
        print("没有对得上的场景", file=sys.stderr)
        return 2
    kept = {}
    if a.resume:    # 上游卡住没跑成的补跑，跑成了的不重来
        with open(a.resume, encoding="utf-8") as f:
            kept = {r["id"]: r for r in json.load(f) if not any(p.startswith("没跑成") for p in r["problems"])}
    fresh = getattr(a, "fresh", False) or a.save
    base = carried()
    keys = {c["id"]: case_key(c, base, a.effort, a.model) for c in cases}
    cache, seen = {} if fresh else load_cache(), {}

    def now_deps(k):
        if k not in seen:
            seen[k] = deps({k}).get(k)
        return seen[k]
    reuse = {c["id"]: dict(cache[keys[c["id"]]]["row"], cached=True) for c in cases
             if keys[c["id"]] in cache and c["id"] not in kept and still_good(c, cache[keys[c["id"]]], now_deps)}
    todo = [c for c in cases if c["id"] not in kept and c["id"] not in reuse]
    timeout = getattr(a, "timeout", None) or TIMEOUT
    pool = WarmPool(len(todo))
    jobs = max(1, a.jobs if len(todo) < PER_WARM else min(a.jobs, len(todo) // PER_WARM))   # 每条热对话至少摊 PER_WARM 题
    try:
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            new = {r["id"]: r for r in ex.map(lambda c: run_case(c, a.effort, a.model, timeout, pool), todo)}
    finally:
        pool.close()
    rows = [kept.get(c["id"]) or reuse.get(c["id"]) or new[c["id"]] for c in cases]
    if reuse:
        print(f"沿用上次的结果 {len(reuse)} 条（场景、它读过的文件都没变，上次过了；要全部重跑加 --fresh）")
    try:
        save_cache(rows if carried() == base else [], keys)   # 跑到一半语气改了：这次的不记
    except OSError as e:
        print(f"结果没记下来，下次会重跑：{e}", file=sys.stderr)
    return report(a, rows)


def report(a, rows):
    for r in rows:
        if a.show or r["problems"]:
            print(f"{'✗' if r['problems'] else '✓'} {r['id']}{'（第一稿被拦，改过）' if r.get('rewrote') else ''}{'（沿用上次）' if r.get('cached') else ''}：{r['text']}"
                  + "".join(f"\n    - {p}" for p in r["problems"]))
    s = summarize(rows)
    print(f"通过 {s['passed']}/{s['total']}，带软化语气 {s['soft_rate'] if s['soft_rate'] is None else format(s['soft_rate'], '.0%')}，平均 {s['avg_len']} 字，第一稿就过发送检查 {s['first_ok']}/{s['total']}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump([{k: v for k, v in r.items() if k != "deps"} for r in rows], f, ensure_ascii=False, indent=1)
    if any(p.startswith("没跑成") for r in rows for p in r["problems"]):
        print("有场景没跑成，这次不算数", file=sys.stderr)
        return 2
    if a.save:
        if a.case:
            print("只跑了一部分，不存基线", file=sys.stderr)
            return 2
        with open(BASE, "w", encoding="utf-8") as f:
            json.dump([{k: v for k, v in r.items() if k != "deps"} for r in rows], f, ensure_ascii=False, indent=1)
        print("存成新基线了")
        return 0
    if not os.path.exists(BASE):
        return 0
    with open(BASE, encoding="utf-8") as f:
        worse = compare(rows, json.load(f))
    print("变差了：" + "；".join(worse) if worse else "和基线比没变差")
    return 1 if worse else 0
