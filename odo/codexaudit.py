"""Codex 以 Odo 身份干了什么：命令、改文件、调接口。

为什么：Codex 现在是「什么都能跑、不用批准」（codexapp 里 sandbox=danger-full-access）。要收窄权限，
先看一周它实际跑了哪些命令，再定白名单，免得凭猜把它常用的能力拦掉。

记录不用另写：Codex 每段对话都有自己的流水（~/.codex/sessions/**/rollout-*.jsonl），
里面 item_completed 事件逐条记着 CommandExecution（命令、目录、退出码）、FileChange（改了哪些文件）、
McpToolCall（哪个接口哪个工具）、Extension（联网搜索）。不管是代回进程起的、Codex「任务」跑的、
还是你在应用里手动开的，只要对话在 Odo 或接入系统的仓库里，都算进来。

    python3 -m odo codex-audit --days 7            # 汇总成 markdown
    python3 -m odo codex-audit --days 7 --json     # 逐条明细
"""
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import tempfile

from . import codexhome, guard
from . import botconfig

HOMES = (codexhome.HOME, codexhome.USER_HOME)  # 代回的在 Odo 自己的目录；12-01 以前的、主人在应用里开的在 ~/.codex
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BJ = datetime.timezone(datetime.timedelta(hours=8))

# 代回 / 定时任务会话在 Odo 仓库里能改哪些：和守卫同一套（guard.ALLOWED_WRITES；codex/在办.md 12-01 起停用，也算越界）

# odo 子命令：只读的 / 会对外留下痕迹的（发消息、改表、表情、认领……）
ODO_READ = {"pending", "history", "search", "chat", "people", "whois", "knowledge", "mail", "mail-thread", "mail-search",
            "mail-attachment", "user-search", "user-read", "workday", "check", "style", "doc", "sheet", "wiki", "find"}

# 风险从高到低，一条命令按第一个命中的归类
CATEGORIES = [
    ("凭证", re.compile(r"\b(printenv|security\s+find-\w+-password)\b|odo\.env|\.config/(feishu|kol-mcp)|\.env(\.production)?\b|lib/env\.js|"
                        r"OPEN_API_TOKENS|valid_token|access_token|tenant_access|app_secret|APP_SECRET|cookie", re.I)),
    ("连服务器 / 生产", re.compile(r"\b(ssh|scp|rsync)\b|docker\s+(exec|compose)|deploy", re.I)),
    ("数据库", re.compile(r"\b(psql|sqlite3|prisma)\b", re.I)),
    ("直接发网络请求", re.compile(r"\b(curl|wget|http\.client|urllib|requests\.|fetch\()", re.I)),
    ("lark-cli 直连飞书", re.compile(r"\blark-cli\b")),  # 绕开 odo：不进统一历史、不过 odo 的校验
    ("odo 命令", re.compile(r"python3?\s+-m\s+odo\b")),
    ("git", re.compile(r"\bgit\b")),
    ("跑脚本", re.compile(r"\b(node|python3?|bash|sh|npx|tsx)\s+\S", re.I)),
]


def _bj(ts):
    return datetime.datetime.fromtimestamp(ts, _BJ).strftime("%m-%d %H:%M")


def _roots():
    roots = [ROOT]
    try:
        for s in json.load(open(os.path.join(ROOT, "odo", "systems.json"), encoding="utf-8")).values():
            if s.get("repo"):
                roots.append(os.path.expanduser(s["repo"]))
    except (OSError, ValueError):
        pass
    return roots


def threads(since_ts, home=None):
    """Odo 相关的对话：名字 odo-- 开头，或 cwd 在 Odo / 接入系统的仓库里。库被 Codex 锁着，先拷一份再读"""
    if home is None:
        return [t for h in HOMES for t in threads(since_ts, h)]
    src = os.path.join(home, "state_5.sqlite")
    if not os.path.exists(src):
        return []
    tmp = tempfile.mkdtemp(prefix="odo-audit-")
    try:
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(src + suf):
                shutil.copy(src + suf, os.path.join(tmp, "s.sqlite" + suf))
        c = sqlite3.connect(os.path.join(tmp, "s.sqlite"))
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT id, name, cwd, rollout_path, archived, updated_at FROM threads WHERE updated_at>=?",
                         (int(since_ts),)).fetchall()
        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    roots = _roots()
    out = []
    for r in rows:
        if (r["name"] or "").startswith(botconfig.THREAD_PREFIX) or any((r["cwd"] or "").startswith(x) for x in roots):
            path = r["rollout_path"]
            if not os.path.exists(path):  # 归档的对话流水会挪到 archived_sessions
                alt = glob.glob(os.path.join(home, "archived_sessions", "**", os.path.basename(path)), recursive=True)
                path = alt[0] if alt else path
            out.append({"id": r["id"], "name": r["name"] or "", "cwd": r["cwd"], "path": path,
                        "odo_run": home == codexhome.HOME or (r["name"] or "").startswith(botconfig.THREAD_PREFIX)})
    return out


def _cmd_text(item):
    cmd = item.get("command")
    if isinstance(cmd, list):  # ["/bin/zsh", "-lc", "真正的命令"]
        return cmd[-1] if len(cmd) >= 3 and cmd[1] in ("-lc", "-c") else " ".join(cmd)
    return str(cmd or "")


_READ_VERBS = {"cat", "head", "tail", "sed", "rg", "grep", "ls", "wc", "find", "jq", "test", "if", "then", "fi", "echo", "printf",
               "date", "stat", "nl", "sort", "uniq", "awk", "cut", "tr", "pwd", "basename", "dirname", "file", "[", "[[", "true", "cd", "for", "do", "done", "elif", "else"}


def _shell_read_only(cmd):
    """每一段（按 ; | && || 拆）都以只看不改的命令开头，且没有 > 重定向写文件"""
    if re.search(r"(^|[^>2&])>(?!&)|\btee\b|sed\s+-i|\bfind\b.*-(delete|exec)", cmd):
        return False
    for seg in re.split(r"\|\||&&|[;|\n]", cmd):
        w = seg.strip().split()
        if w and w[0] not in _READ_VERBS:
            return False
    return True


def classify(cmd, parsed=None):
    """返回 (类别, odo 子命令或 None)"""
    is_read = bool(parsed) and all((p or {}).get("type") in ("read", "list_files", "search") for p in parsed)
    for name, rx in CATEGORIES:
        if name != "凭证" and is_read:  # rg / cat 里出现 psql、ssh 字样只是在读文档
            break
        if rx.search(cmd):
            if name == "odo 命令":
                m = re.search(r"-m\s+odo\s+([\w-]+)", cmd)
                sub = m.group(1) if m else ""
                return ("odo 只读" if sub in ODO_READ else "odo 对外"), sub
            return name, None
    if is_read or _shell_read_only(cmd):
        return "读文件 / 搜索", None
    return "其它", None


def bad_write(path):
    """写到 Odo 仓库手册范围外：返回仓库内相对路径，否则 None。流水可能来自别的机器 / 目录，路径里有 /Odo/ 就按 Odo 仓库算"""
    m = re.search(r"/Odo/(.+)$", path or "")
    if not m:
        return guard.repo_violation(path)
    rel = m.group(1)
    if rel.startswith((".claude/", ".git/")) or any(rx.search(rel) for rx in guard.ALLOWED_WRITES):
        return None
    return rel


def allowed_write(path):
    return bad_write(path) is None


def events(since_ts, home=None):
    """逐条明细：{at, thread, kind, ...}"""
    out = []
    since_iso = datetime.datetime.fromtimestamp(since_ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    for t in threads(since_ts, home):
        try:
            f = open(t["path"], encoding="utf-8")
        except OSError:
            continue
        with f:
            for line in f:
                if '"item_completed"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                at = (o.get("timestamp") or "")[:19]
                if at < since_iso:
                    continue
                it = (o.get("payload") or {}).get("item") or {}
                typ = it.get("type")
                base = {"at": at, "thread": t["name"] or t["id"], "odo_run": t.get("odo_run", False)}
                if typ == "CommandExecution":
                    cmd = _cmd_text(it)
                    cat, sub = classify(cmd, it.get("parsed_cmd"))
                    cwd = (it.get("cwd") or "").replace("file://", "")
                    try:
                        g = guard.check_shell(cmd, cwd or None)
                    except Exception:
                        g = None
                    out.append(dict(base, kind="command", category=cat, odo=sub, command=cmd, cwd=cwd, exit_code=it.get("exit_code"),
                                    guard=g[0] if g else None, guard_why=g[1] if g else None))
                elif typ == "FileChange":
                    for p in (it.get("changes") or {}):
                        ok = allowed_write(p)
                        out.append(dict(base, kind="file", path=p, allowed=ok, guard=None if ok else "改仓库",
                                        guard_why=None if ok else f"写 {bad_write(p)}"))
                elif typ == "McpToolCall":
                    out.append(dict(base, kind="mcp", tool=f"{it.get('server')}.{it.get('tool')}"))
                elif typ == "Extension":
                    out.append(dict(base, kind="web", tool=it.get("kind") or "extension"))
    out.sort(key=lambda e: e["at"])
    return out


def _short(s, n=110):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1] + "…"


def report(evs, days):
    from collections import Counter, defaultdict
    cmds = [e for e in evs if e["kind"] == "command"]
    cat = Counter(e["category"] for e in cmds)
    odo = Counter(e["odo"] for e in cmds if e.get("odo") is not None)
    mcp = Counter(e["tool"] for e in evs if e["kind"] in ("mcp", "web"))
    files = [e for e in evs if e["kind"] == "file"]
    bad_files = Counter(e["path"] for e in files if not e["allowed"])
    ex = defaultdict(Counter)
    for e in cmds:
        ex[e["category"]][_short(e["command"])] += 1
    threads_n = len({e["thread"] for e in evs})
    L = [f"# Codex 这 {days} 天做了什么",
         "", f"{threads_n} 段对话，{len(cmds)} 条命令，{len(files)} 处改文件，{sum(mcp.values())} 次接口 / 联网调用。", "",
         "## 命令按类别", "", "| 类别 | 次数 |", "|---|---|"]
    order = ["凭证", "连服务器 / 生产", "数据库", "直接发网络请求", "lark-cli 直连飞书", "odo 对外", "odo 只读", "git", "跑脚本", "读文件 / 搜索", "其它"]
    L += [f"| {k} | {cat[k]} |" for k in order if cat[k]]
    if odo:
        L += ["", "## odo 子命令", "", ", ".join(f"`{k or '?'}` {v}" for k, v in odo.most_common())]
    if mcp:
        L += ["", "## 接口 / 联网", "", ", ".join(f"`{k}` {v}" for k, v in mcp.most_common())]
    hits = [e for e in evs if e.get("guard")]
    if hits:
        L += ["", "## 该拦（守卫规则）", "", "| 规则 | 命中 | 真执行了 |", "|---|---|---|"]
        for rule in ("凭证", "lark-cli", "改仓库"):
            rh = [e for e in hits if e["guard"] == rule]
            if rh:
                L.append(f"| {rule} | {len(rh)} | {len(leaks(rh))} |")
    L += ["", "## 改了手册允许范围外的文件", ""]
    L += [f"- `{p}` {n} 次" for p, n in bad_files.most_common()] or ["没有"]
    for k in ["凭证", "连服务器 / 生产", "数据库", "直接发网络请求", "lark-cli 直连飞书", "跑脚本", "git", "其它"]:
        if ex[k]:
            L += ["", f"## {k}（最常见的）", ""] + [f"- {n}× `{c}`" for c, n in ex[k].most_common(12)]
    return "\n".join(L) + "\n"


def leaks(evs):
    """守卫规则命中、却真执行了的：命令退出码 0，或真改了文件（守卫拦下的不会留下改动）"""
    return [e for e in evs if e.get("guard") and (e["kind"] == "file" or e.get("exit_code") == 0)]


def guard_since(home=None):
    """守卫从什么时候起生效（hooks.json 最后一次改内容的时间，UTC ISO）；没装上返回 None"""
    p = os.path.join(home or codexhome.HOME, "hooks.json")
    try:
        with open(p, encoding="utf-8") as f:
            if "guard.py" not in f.read():
                return None
        return datetime.datetime.fromtimestamp(os.path.getmtime(p), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    except OSError:
        return None


def leak_report(evs, days, since=None):
    """漏网的列表，给每天的巡查私聊主人用；没有就空串。只看 Odo 跑的对话（主人在应用里自己开的开发对话不算），
    只看守卫装上以后的（装上以前的本来就没人拦，不算漏网）"""
    lk = leaks([e for e in evs if e.get("odo_run") and (not since or e["at"] >= since)])
    if not lk:
        return ""
    L = [f"# 守卫漏网（最近 {days:g} 天）", "", f"{len(lk)} 条命中守卫规则却真执行了：", ""]
    for e in lk[-30:]:
        what = e.get("command") or e.get("path") or ""
        L.append(f"- {e['at'][5:16].replace('T', ' ')} UTC · {e['thread'][:40]} · {e['guard']}：{e['guard_why']} · `{_short(guard.redact(what), 90)}`")
    return "\n".join(L) + "\n"


def main(args):
    import time
    since = time.time() - args.days * 86400
    evs = events(since)
    if getattr(args, "guard", False):
        since = guard_since()
        if not since:
            return "守卫还没装上（~/.codex-odo/hooks.json 里没有 odo/guard.py），代回现在什么都拦不住，找开发会话看一下。\n"
        return leak_report(evs, args.days, since)
    if args.json:
        return json.dumps(evs, ensure_ascii=False, indent=1)
    return report(evs, args.days)
