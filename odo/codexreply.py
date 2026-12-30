"""本机常驻：待回的私聊交给 Codex 回。

    python3 -m odo codex-reply            launchd com.<slug>.codex-reply 常驻跑这个
    python3 -m odo codex-reply --once     跑一轮就退出（排障）
    python3 -m odo codex-reply --dry-run  试跑：Codex 只写草稿，不发给对方，草稿私聊发主人

每 POLL 秒：
  1. `python3 -m odo pending`（经 /hub/cli 在服务端上算）拿待回的私聊；
  2. 以 ODO_OWNER=codex 静默认领最后一条（不挂表情，11-24 起），被别的会话占了（退出码 3）就跳过；
  3. `codex exec` 在 Odo 项目目录里跑（对话存在 ~/.codex-<slug>，不进主人的 Codex 应用），同一个会话 24 小时内续接同一段 Codex 对话；
     Codex 自己读 codex/handbook.md、查数、用 python3 -m odo 回复；
  4. 撤认领、记日志 data/codex/runs.jsonl；失败或超时私聊告诉主人。
同一个进程也按时跑 codex/jobs/*.md 里的定时任务，周期的、一次性的都在这里跑（主人 12-01：不再同步到 Codex 应用的「任务」）。

凭证不在这里：python3 -m odo 读 ~/.config/feishu/odo.env 转到服务端；Codex 走 ~/.codex/config.toml（opencodex 代理）。
"""
import concurrent.futures
import contextlib
import datetime
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import random
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODEX = (os.environ.get("ODO_CODEX_BIN")
         or next((p for p in ("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
                              "/Applications/Codex.app/Contents/Resources/codex") if os.path.exists(p)), None)
         or __import__("shutil").which("codex") or "codex")
DATA = os.path.join(os.environ.get("ODO_DATA_DIR") or os.path.join(ROOT, "data"), "codex")
JOBS_DIR = os.path.join(ROOT, "codex", "jobs")
REFLECT_JOB = "daily-reflect"  # 每日复盘（codex/jobs/daily-reflect.md），主人引用它回的话也接进这条对话
OWNER = "codex"
POLL = int(os.environ.get("ODO_CODEX_POLL") or 5)  # 从 15 调短：轮询太稀，到点的私聊要干等十来秒才被看见
SIDE_POLL = 15  # 秒：体检领活、新信概要这些旁路不跟着 POLL 变勤，照旧隔这么久看一次
RUN_TIMEOUT = int(os.environ.get("ODO_CODEX_TIMEOUT") or 15 * 60)
MODEL = os.environ.get("ODO_CODEX_MODEL") or "gpt-6.3-astra"  # 默认模型，环境变量可换
EFFORT = os.environ.get("ODO_CODEX_EFFORT") or "medium"  # 常规 medium；深度活 DEEP_EFFORT=high
LIGHT_EFFORT = os.environ.get("ODO_CODEX_LIGHT_EFFORT") or "medium"
MAX_PARALLEL = int(os.environ.get("ODO_CODEX_MAX_PARALLEL") or 3)


from .workhours import in_work_hours, is_workday, next_work_start, reply_delay  # noqa: E402,F401  上班时间、回复延时都在 workhours.py
from . import semantic, style, triage  # noqa: E402
from .codexapp import BUSY  # noqa: E402  模型忙 / 限流的退出码
from . import botconfig
PROXY = botconfig.MODEL_PROXY  # 模型代理（odo.config.json 的 runtime.model_proxy，如 OpenCodex 127.0.0.1:10100）；空 = 不走代理
_BJ = datetime.timezone(datetime.timedelta(hours=8))
_lock = threading.Lock()
_running = {}  # chat_id → 正在跑的几包（item），群最多 GROUP_PARALLEL 包，别的一次一包
GROUP_PARALLEL = 2  # 同一个群最多同时跑几包


def _n_running():
    return sum(1 for v in _running.values() for r in v if not r.get("_todo"))   # 在办占着会话不占回消息的名额


CHAT_WAIT_MAX = 25 * 60  # 在办等这个会话回消息那轮跑完，最多等这么久（一轮跑满 RUN_TIMEOUT 再续 CONTINUE_TIMEOUT 也该完了）


@contextlib.contextmanager
def chat_turn(group, wait_max=None, poll=2.0):
    """在办 / 转交那轮占住这个人的会话和它最近发过消息的会话：先等回消息那轮跑完，再登记进 _running，回消息那边见它在跑就等它完
    （防的是：在办和回消息两轮几十秒里各发一条，前后说法对不上。回消息按会话互斥，在办按人互斥，两边要互相看得见）"""
    # 它最近发过消息的会话（todos.talk_chats）一起占住：在办是替甲办的、话却发在乙的会话里，只占甲的会话就会跟回乙那轮各说一遍
    chats = sorted({c for t in group for c in (t.get("chat_id"), *(t.get("talk_chats") or []))} - {None, ""})
    mark = {"reason": "todo", "_todo": True, "new": [], "name": f"在办 {[t.get('id') for t in group]}"}
    deadline = time.time() + (CHAT_WAIT_MAX if wait_max is None else wait_max)
    waited = False
    while True:
        with _lock:
            if not any(c in _running for c in chats) or time.time() >= deadline:
                if any(c in _running for c in chats):
                    log(f"{mark['name']} 等会话空出来等太久，接着跑")
                for c in chats:
                    _running.setdefault(c, []).append(mark)
                break
        if not waited:
            log(f"{mark['name']} 这个会话正在回消息，等那轮跑完再跑")
            waited = True
        time.sleep(poll)
    try:
        yield
    finally:
        with _lock:
            for c in chats:
                lst = [x for x in _running.get(c) or [] if x is not mark]
                if lst:
                    _running[c] = lst
                else:
                    _running.pop(c, None)


def can_parallel(running, it, now=None):
    """同一个群已经有一包在跑，这包能不能同时跑（调用方拿着 _lock）：
    只有群那一包能并行；同一个人接着说的、引用前一包那几条的、回 Odo 在前一包开跑后才发的话的，都可能是同一件事，等前一包跑完"""
    if it.get("reason") != "group" or len(running) >= GROUP_PARALLEL or any(r.get("reason") != "group" for r in running):
        return False
    ids = {m["message_id"] for r in running for m in r.get("new") or []}
    senders = {m.get("open_id") for r in running for m in r.get("new") or []} - {None}
    started_ms = min(int(r.get("_t0") or now or time.time()) for r in running) * 1000
    for m in it.get("new") or []:
        if m["message_id"] in ids or m.get("parent_id") in ids or m.get("open_id") in senders:
            return False
        if m.get("kind") == "reply_odo" and (m.get("parent_ms") or 0) >= started_ms:
            return False
    return True


def log(msg):
    print(f"[{datetime.datetime.now(_BJ):%m-%d %H:%M:%S}] {msg}", flush=True)


# ---- 状态 ----
def _state_path():
    return os.path.join(DATA, "state.json")


def load_state():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    for k in ("chats", "handled", "jobs"):
        s.setdefault(k, {})
    return s


def save_state(s):
    os.makedirs(DATA, exist_ok=True)
    cut = time.time() - 3 * 86400
    s["handled"] = {k: v for k, v in s["handled"].items() if v > cut}
    tmp = _state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _state_path())


def record(row):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "runs.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(row, at=datetime.datetime.now(_BJ).isoformat(timespec="seconds")), ensure_ascii=False) + "\n")


# ---- Codex 自记的两份笔记自动提交 ----
NOTES = ("codex/notes.md", "codex/learned.md", "codex/pitfalls.md", "codex/jobs", "codex/sop-drafts", ".agents/skills")  # pitfalls.md 主人 11-24 加；后两个：运营复盘里主人点头后 Codex 建的定时任务、写的 SOP 草稿（11-24）
_git_lock = threading.Lock()


OLD_TODO = "codex/在办.md"   # 11-25 起停用（在办改用 odo todo），12-01 并进随手记


def fold_old_todo(root=ROOT):
    """有会话又写了旧的 codex/在办.md（周审计 12-02 抓到 21 次）：内容并进随手记末尾、删掉原文件，免得两处各记一半"""
    old = os.path.join(root, OLD_TODO)
    if not os.path.isfile(old):
        return False
    with open(old, encoding="utf-8") as f:
        text = f.read().strip()
    if text:
        with open(os.path.join(root, "codex/notes.md"), "a", encoding="utf-8") as f:
            f.write("\n\n<!-- 从旧的 codex/在办.md 并过来；没闭环的事用 odo todo -->\n" + text + "\n")
    os.remove(old)
    log("codex/在办.md 已停用，内容并进随手记")
    return True


def commit_notes(what, root=ROOT):
    """每轮跑完看一眼这两份有没有改，改了就只提交这两份。
    用 `git commit -- 路径`：别的会话在同一个仓库里暂存的东西不会被一起带进来（见 shared-worktree 的教训）。
    提交失败（别的会话正在提交占着锁之类）只记日志，下一轮跑完再试。"""
    with _git_lock:
        try:
            fold_old_todo(root)
            paths = [p for p in NOTES if os.path.exists(os.path.join(root, p))]
            if not paths:
                return False
            # 新建的任务 / 草稿是未跟踪文件，`git commit -- 路径` 不认，先只 add 这几个路径
            subprocess.run(["git", "add", "--", *paths], cwd=root, capture_output=True, text=True, timeout=30)
            st = subprocess.run(["git", "status", "--porcelain", "--", *paths], cwd=root,
                                capture_output=True, text=True, timeout=30)
            if st.returncode or not st.stdout.strip():
                return False
            # 只留真有改动的：空目录（新装的还没收录能力，.agents/skills 里没文件）git commit 不认，会连累这一次都交不上
            paths = [p for p in paths if subprocess.run(["git", "status", "--porcelain", "--", p], cwd=root,
                                                        capture_output=True, text=True, timeout=30).stdout.strip()]
            c = subprocess.run(["git", "commit", "-q", "-m", f"docs(codex): Codex 自记在办 / 学到的 / 经验 / 定时任务（{what}）", "--", *paths],
                               cwd=root, capture_output=True, text=True, timeout=60)
            if c.returncode:
                log(f"自动提交在办/学到的没成，下一轮再试：{(c.stderr or c.stdout).strip()[:200]}")
                return False
            log(f"已自动提交在办/学到的（{what}）")
            return True
        except (OSError, subprocess.TimeoutExpired) as e:
            log(f"自动提交在办/学到的出错：{e}")
            return False


# ---- 调 Odo 命令行（转到服务端） ----
def _env(dry=False):
    env = dict(os.environ, ODO_OWNER=OWNER)
    for k in ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "ODO_LOCAL"):
        env.pop(k, None)
    if dry:
        env["ODO_DRY_RUN"] = "1"
    else:
        env.pop("ODO_DRY_RUN", None)
    return env


def odo(*args, timeout=120):
    return subprocess.run([sys.executable, "-m", "odo", *args], env=_env(), cwd=ROOT, capture_output=True, text=True, timeout=timeout)


def tell_owner(text, flow="codex.reply_notice"):
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        log(f"没配 FEISHU_OWNER_CHAT_ID，没法通知主人：{text}")
        return
    r = odo("send-note", "--to", chat, "--text", text, "--flow", flow, "--mood", "none", "--repeat")
    if r.returncode:
        log(f"通知主人失败：{r.stderr.strip()[-300:]}")  # 报错原因在最后一行


# ---- 提示词 ----
HANDBOOK = "codex/handbook.md"
VOICE_DOC = "codex/tone.md"
HANDBOOK_DIFF_MAX = 6000


def doc_rev(path, root=None):
    """一份文件当前版本（内容 sha1 前 12 位），顺手存一份快照，下次好算改了什么。path 可以是相对 Odo 仓库的，也可以是别的系统仓库的绝对路径"""
    full = path if os.path.isabs(path) else os.path.join(root or ROOT, path)
    try:
        with open(full, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    return _doc_snapshot(text, root)


def _doc_snapshot(text, root=None):
    """存一份快照，返回版本"""
    rev = hashlib.sha1(text.encode()).hexdigest()[:12]
    snap = os.path.join(root or ROOT, "data", "codex", "handbook", rev + ".md")
    if not os.path.exists(snap):
        os.makedirs(os.path.dirname(snap), exist_ok=True)
        with open(snap, "w", encoding="utf-8") as f:
            f.write(text)
    return rev


def handbook_rev(root=None):
    """手册当前版本"""
    return doc_rev(HANDBOOK, root)


def doc_delta(path, prev, root=None):
    """续接的对话里，一份规矩文件没改就别让它整份重读（12-02 群聊续接每轮重读 22KB group-chat.md，一天读了 70 次）：
    没改说不用重读；改得少就把改动贴进提示；改得多、或上一轮没读成（prev 为空）才让它重读。返回提示行"""
    cur = doc_rev(path, root)
    if not prev or not cur:
        return [f"先重读 {path} 里有没有新规矩，再接着办。"]
    if prev == cur:
        return [f"{path} 自你上一轮读过之后没改，不用重读；拿不准某条规矩再 grep 那一节。"]
    base = os.path.join(root or ROOT, "data", "codex", "handbook")
    try:
        with open(os.path.join(base, prev + ".md"), encoding="utf-8") as f:
            old = f.read().splitlines()
        with open(os.path.join(base, cur + ".md"), encoding="utf-8") as f:
            new = f.read().splitlines()
    except OSError:
        return [f"{path} 改过了，先重读一遍再接着办。"]
    import difflib
    diff = "\n".join(l for l in difflib.unified_diff(old, new, lineterm="", n=1) if not l.startswith(("---", "+++")))
    if len(diff) > HANDBOOK_DIFF_MAX:
        got = _digest_lines(path, root=root)
        return ([f"{path} 自你上一轮之后改了不少，以下面这份要点为准，要细则按行号读原文：", *got, ""] if got
                else [f"{path} 自你上一轮之后改了不少，先重读一遍再接着办。"])
    return [f"{path} 自你上一轮之后只改了下面这些（+ 新增、- 删掉），其余没变、不用重读：", diff, ""]


def handbook_delta(prev, root=None):
    """续接的对话不再每轮重读整本手册（88KB，回一条中位 51 秒里有不少花在这）：
    没改就说不用重读；改了就把改动直接贴进提示，太长才让它重读"""
    import difflib
    cur = handbook_rev(root)
    if not prev or not cur:
        return ["又有新消息了。先重读 codex/handbook.md 里有没有新规矩，再接着办。"]
    if prev == cur:
        return ["又有新消息了。codex/handbook.md 自你上一轮读过之后没改，不用重读；拿不准某条规矩再 grep 那一节。"]
    base = os.path.join(root or ROOT, "data", "codex", "handbook")
    try:
        old = open(os.path.join(base, prev + ".md"), encoding="utf-8").read().splitlines()
        new = open(os.path.join(base, cur + ".md"), encoding="utf-8").read().splitlines()
    except OSError:
        return ["又有新消息了。codex/handbook.md 改过了，先重读一遍再接着办。"]
    diff = "\n".join(l for l in difflib.unified_diff(old, new, lineterm="", n=1) if not l.startswith(("---", "+++")))
    if len(diff) > HANDBOOK_DIFF_MAX:
        got = _digest_lines(HANDBOOK, root=root)
        return (["又有新消息了。codex/handbook.md 自你上一轮之后改了不少，以下面这份要点为准，要细则按行号读原文：", *got, ""] if got
                else ["又有新消息了。codex/handbook.md 自你上一轮之后改了不少，先重读一遍再接着办。"])
    return ["又有新消息了。codex/handbook.md 自你上一轮之后只改了下面这些（+ 新增、- 删掉），其余没变、不用重读：", diff, ""]


def doc_lines(item, path):
    """续接时这份规矩文件该怎么读（doc_delta），顺手记下这一轮读的是哪版，跑成了存进状态，下一轮只给改动"""
    prev = (item.get("_docs_prev") or {}).get(path)
    item.setdefault("_docs_cur", {})[path] = doc_rev(path)
    return doc_delta(path, prev)


# 新开的这几类对话，开场附上手册要点（rulecard.py）和常用命令用法（cheatsheet.py）；续接的上文里已经有了
CHEATSHEET_AGENTS = {"reply", "todo", "handoff", "group", "job", "owner"}


def _digest_lines(path, depth=2, root=None):
    """这份规矩改了不少：把现在的要点整份给它，不用它重读原文"""
    from . import rulecard
    try:
        return rulecard.render(path, depth, root)
    except OSError as e:
        log(f"{path} 的要点没生成：{e}")
        return []


def opening_lines(agent, about=None, system_doc=None):
    """手册要点 ＋ 这次说到的命令。about：这次的消息、在办，用来挑附哪几组命令；system_doc：这次多半要用的系统手册"""
    from . import cheatsheet, rulecard
    out = []
    try:
        out += ["", *rulecard.lines(agent, system_doc)]
    except Exception as e:  # 只是省它翻手册，生成不了不能挡住回消息
        log(f"手册要点没生成：{e}")
        docs = "、".join(d for d, _ in rulecard.docs_for(agent, system_doc))
        out += ["", f"手册要点这次没附上：先分段把 {docs} 读完再办（整本一次读不完，中间会被截掉）。"]
    try:
        out += ["", *cheatsheet.lines(about)]
    except Exception as e:
        log(f"用法速查没生成：{e}")
    return out


def _said(item, n=4):
    """这次说的、最近说的，拼成一段（只用来认说到了哪几样事）"""
    return "\n".join(m.get("shown") or m.get("text") or "" for m in (item.get("new") or []) + (item.get("recent") or [])[-n:])


def _said_now(item, n=600):
    """这一轮要回的那几条原话，记进运行记录给记忆整理用"""
    return "\n".join(filter(None, (m.get("shown") or m.get("text") for m in item.get("new") or [])))[:n]


def _system_doc(key):
    """有手册的系统才给路径"""
    from . import systems
    hb = systems.handbook(key) if key and systems.get(key) else None
    return hb if hb and os.path.exists(hb) else None


def _intro(agent, default, resumed=False, about=None, system_doc=None, pack=True, **fmt):
    """会话开头那几行：读 agents/<agent>.md（主人 11-27 Agent 定义搬出代码）；文件没有这一节就用代码里的默认"""
    from . import agents
    got = agents.intro(agent, resumed, **fmt)
    lines = got if got is not None else default
    if pack and not resumed and agent in CHEATSHEET_AGENTS:
        lines = [*lines, *opening_lines(agent, about, system_doc)]
    return lines


def build_prompt(item, dry=False, resumed=False):
    if item.get("reason") == "reflect":
        return build_reflect_prompt(item, dry, resumed)
    if item.get("reason") in ("owner_followup", "owner"):  # owner：主人直接跟 Odo 说的话，没回哪条
        return build_owner_prompt(item, dry, resumed)
    if item.get("reason") == "group":
        return build_group_prompt(item, dry, resumed)
    if item.get("reason") == "discover":
        return build_discover_prompt(item, dry, resumed)
    return build_person_prompt(item, dry, resumed)


def _systems_text():
    """开场里列的各系统手册：<名字>（<说明>）读 <仓库>/AGENTS.md 和 <手册>"""
    from . import systems
    out = []
    for k in systems.all_systems():
        s, hb, repo = systems.get(k) or {}, systems.handbook(k), systems.repo(k)
        note = "" if hb and os.path.exists(hb) else "，手册还没写好的照仓库里的 .memory.md、docs 查清楚再办"
        out.append(f"{s.get('label', k)}（{s.get('desc', '')}）读 {repo}/AGENTS.md 和 {hb}{note}")
    return "；".join(out) or "暂时没接业务系统"


WHY = {"answers": "在回答 Odo 替 {label} 问他的事", "ongoing": "Odo 12 小时内替 {label} 找过他", "owner": "主人本人直接跟 Odo 说的"}


def hint_lines(item, resumed=False):
    """这个人这次多半跟哪个系统有关（主人 12-02 第 3 节：路由不再决定「你是谁」，只给提示）"""
    from . import systems
    k, r = item.get("system"), item.get("route")
    out = []
    if k and systems.get(k):
        s = systems.get(k)
        why = WHY.get(item.get("reason"), "他平时是 {label} 的用户").format(label=s.get("label", k))
        first = f"先读 {systems.handbook(k)}" if resumed or not _system_doc(k) else "它那本手册的要点上面附了"
        out.append(f"提示：这次多半跟 **{s.get('label', k)}** 有关（{why}），{first}；他说的要是别的系统的事，就读那个系统的手册。")
        prev = item.get("_prev_system")
        if resumed and prev != k:
            out.append(f"上一轮不是按 {s.get('label', k)} 办的，{systems.handbook(k)} 你这条对话里还没读过就先读。")
        if r and r != k and systems.get(r):
            rs = systems.get(r)
            out.append(f"他平时是 {rs.get('label', r)} 的用户，这几句要是在说 {rs.get('label', r)} 的事，就读 {systems.handbook(r)}。")
    else:
        out.append("提示：他还没归到哪个系统。先弄清他要办什么，牵涉哪个系统就读那个系统的手册。")
    return out


def flow_line(item):
    from . import systems
    keys = [x for x in (item.get("system"), item.get("route")) if x and systems.get(x)]
    flow = (systems.get(keys[0]) or {}).get("flow", keys[0]) if keys else "odo"
    prefixes = "、".join((systems.get(x) or {}).get("flow", x) for x in systems.all_systems())
    return (f"回话用 --flow {flow}.reply；事情是别的系统的就用那个系统的 <前缀>.reply（{prefixes}），"
            "哪个系统都不沾用 odo.reply。主动找人用 <前缀>.<用途>。flow 只用来统计和审计，不改你是谁。")


def owner_time_lines(now=None):
    """主人不在北京时间（odo.config.json 的 owner.timezone）：他说的、对他说的时间按他那边算，命令和任务里的照旧写北京时间。
    新装试出来的：只在人设里写一句「用他的本地时间」不够，「明天早上 9 点提醒我」照样排成北京 9 点。填错的时区名当没填，doctor 会报"""
    if not botconfig.OWNER_TZ:
        return []
    now = now or datetime.datetime.now(_BJ)
    try:
        from zoneinfo import ZoneInfo
        there = now.astimezone(ZoneInfo(botconfig.OWNER_TZ))
    except Exception:
        return []
    gap = (there.utcoffset() - now.astimezone(_BJ).utcoffset()).total_seconds() / 3600
    if not gap:
        return []
    return [f"【{botconfig.OWNER_NAME}的时间】他在 {botconfig.OWNER_TZ}，那边现在 {there:%m-%d %H:%M}（北京时间 {now.astimezone(_BJ):%m-%d %H:%M}，那边比北京{'早' if gap > 0 else '晚'} {abs(gap):g} 小时）。"
            "他说的「今晚」「明天早上 9 点」都是他那边的；跟他说时间也写他那边的，不用标时区。"
            "命令参数、在办和定时任务的 schedule 只认北京时间，写之前先换算，日期也要跟着换。", ""]


def build_person_prompt(item, dry=False, resumed=False):
    """有人私聊 Odo（主人 12-02 第 3 节：人 → Odo → 这件事用到哪些能力 → 按需读手册、按本人权限办）。
    不管他归 CRM、OMS 还是哪个都没归，都是同一个 Odo、同一类会话、一人一条对话；系统只是提示先读哪本手册"""
    lines = []
    if not resumed:
        lines += _intro("reply", ["你是 Odo 的代回会话（Codex），按手册 codex/handbook.md 办事。"], about=_said(item),
                        system_doc=_system_doc(item.get("system")), systems=_systems_text()) + [""]
    else:
        lines += handbook_delta(item.get("_handbook_prev")) + [""]
    lines += hint_lines(item, resumed) + [""]
    who = f"{item['name']}（{item.get('function') or '职能未知'}；认人档位 {item.get('tier') or '-'}，去向 {item.get('route') or '-'}）"
    if item.get("by_reaction"):
        lines += [f"【这次】{who} 没打字，在 Odo 单聊 {item['chat_id']} 里给你发的消息贴了表情，已等 {item['waiting_sec']} 秒。",
                  f"他的 open_id：{item['open_id']}。被贴表情的 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领（对方看不到）。", ""]
    else:
        lines += [f"【这次】{who} 在 Odo 单聊 {item['chat_id']} 里发来消息，已等 {item['waiting_sec']} 秒。",
                  f"他的 open_id：{item['open_id']}。最后一条 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领（对方看不到表情）。", ""]
    if item.get("lang") == "en":   # 说英文的同事用英文问，招呼、卡片也要是英文
        lines += ["他说英文：这段对话从头到尾用英文回，卡片标题、正文、按钮、--reason 里写给他看的话也用英文；"
                  "人名、产品型号、链接照原样。他自己改说中文了再换回中文。", ""]
    if item.get("roster_asking"):   # 主人 12-28：名单卡说了会动态更新，他答了就得有人记
        lines += ["之前问过他平时主要用哪个智能体，他还没答。这次他答了就记进名单，发出去的名单卡会自动更新："
                  "`python3 -m odo roster set <他的 open_id> --bot … --kind … --ask …`；说没有常用的、不想让找，用 `roster drop`。没提这事就别再问。", ""]
    lines += _history_lines(item) + image_lines(item)
    lines += [""] + background_lines(item, resumed=resumed)
    if dry:
        lines += ["这是试跑：python3 -m odo 的发送类命令会被拦（退出码 4）。查清楚后，把你本来要回他的话原样写在最后的回复里。"]
    else:
        lines += ["查清楚再回；发消息只用 python3 -m odo（环境里已经有 ODO_OWNER=codex），回复用 --reply-to 引用对应那条。" + flow_line(item),
                  "发送被拦（退出码 3）先看拦下时打出的那句：写着另一个会话在回他、已经回过了，这件归那边，停手；写着另一轮回过、发过的，看它列出来的那几句是不是在答他这条：答了才停手，说的是别的事就同样的命令再发一次，会放行；别的拦法（他又说了、同样的话说过……）事还在你手上，照那句提示办完，不能因为被拦就写「不用回」收工。他派的活照手册「能做什么」自己办到底，「先问」的先问；改业务系统用的是他本人的授权，替谁办用谁的。"]
    lines += [THINK_NUDGE, DECISION_NUDGE, DEV_NUDGE, VOICE_NUDGE, "回之前看一眼 codex/wording-samples.md 里同场景的句子；发送被退回、退出码 5 是说话检查没过，照提示改了再发。最后一行固定写：「结果：已回复 / 已收尾 / 交给主人 / 不用回」之一，后面跟一句说明。"]
    return "\n".join(lines)


IMAGE_MAX = 4  # 一轮最多附几张图


def _image_messages(item):
    """这一包要看的带图消息：新来的、它们引用的，加上 Odo 上次说话之后对方接着发的（先贴图、再 @Odo「帮忙看下」）"""
    recent = item.get("recent") or []
    has = lambda m: "[图片]" in (m.get("text") or "") or m.get("msg_type") == "image"
    pic = {m["message_id"] for m in recent if m.get("message_id") and has(m)}
    out = []
    for m in item.get("new") or []:
        if has(m):
            out.append(m["message_id"])
        if m.get("parent_id") in pic:
            out.append(m["parent_id"])
    for m in reversed(recent):
        if m.get("who") == "Odo":
            break
        if m.get("message_id") in pic:
            out.append(m["message_id"])
    return list(dict.fromkeys(x for x in out if x))


def fetch_images(item):
    """把这一包里的图下到本机，跟提示一起交给 Codex（不看图就会照库里的旧状态答，跟截图上写的对不上）。返回 (本地路径, 没下成的消息 id)"""
    from . import msgimage
    paths, failed = [], []
    for mid in _image_messages(item):
        if len(paths) >= IMAGE_MAX:
            break
        try:
            paths += msgimage.download(mid)[:IMAGE_MAX - len(paths)]
        except Exception as e:  # 下不成也照常回，提示里让它自己再下
            log(f"图片没下成 {mid}：{e}")
            failed.append(mid)
    return paths, failed


def image_lines(item):
    paths, failed = item.get("_images") or ([], [])
    out = []
    if paths:
        out.append(f"他发的图（{len(paths)} 张）已经附在这一轮里，先看图再查：图上的报错原话、按钮能不能点、数字，都以图为准；"
                   "系统里查到的状态跟图对不上时，按图上的说，再查为什么对不上，别拿库里的旧状态替他下结论。")
    if failed:
        out.append(f"还有带图的消息没自动下成（{'、'.join(failed)}）：`python3 -m odo msg-image <message_id>` 下到本机打开看，别只看文字。")
    return [""] + out if out else []


def queued_lines(item):
    """之前用 --later-min 排着、还没发出去的回复（later.py）"""
    if not item.get("queued"):
        return []
    out = ["", "你之前已经写好、排着晚点发的回复（他还没看到）："]
    out += [f"- #{q['id']} 北京时间 {q['due_at']} 发：{q['preview'][:120]}" for q in item["queued"]]
    out += ["他这次要是在催、或者问的就是这件事，`python3 -m odo later --send-now <id>` 马上发出去再接着回；内容要改就 `--cancel <id>` 撤掉重写。"]
    return out


def overlap_lines(item):
    """这条来的时候 Odo 上一轮还在跑、没看到它，或之后是替别人办事的那轮发的话（store.run_unaware）：提醒别把已经答到的再说一遍"""
    ids = {m["message_id"] for m in item.get("new") or []}
    seen, after = False, []
    for m in item.get("recent") or []:
        if m.get("message_id") in ids:
            seen = True
        elif seen and m.get("who") == "Odo":
            after.append(m)
    if not after:
        return []
    return ["", f"注意：上面有 {len(after)} 条 Odo 的消息发在他这条之后，但发的那一轮开跑时还没有他这条，或者是在办别人的事（从 {after[0]['at']} 那条起）。"
                "先对一遍：已经答到的别再说，全答到了就不发、结果写「不用回」；没答到的接着答，隔久了照手册先说一句刚才漏看了。"]


def delay_lines(item):
    """回晚了交代一句（主人 12-01，delaynote.py）；漏看的那种 overlap_lines 已经有说法，不叠"""
    from . import delaynote
    return delaynote.lines(item, overlap=bool(overlap_lines(item))) + delaynote.shift_lines(item)


def group_talk_lines(item):
    """他最近在群里跟 Odo 说过的（pending._group_talk）：私聊里一句「弄好了吗」，说的常常是群里刚提的事"""
    rows = item.get("group_recent") or []
    if not rows:
        return []
    return ["", "他最近在群里跟你说过的，和你的答复（北京时间）："] + [
        f"- {m['at']} 群「{m['chat']}」{m['who']}（{m['message_id']}）：{m['text'][:300]}" for m in rows] + [
        "他这次没说清是哪件事时，私聊和群里的放在一起按时间看，先对最近提的那件，别只接私聊的上一段（手册「问之前先自己找答案」第 2 条）。"]


def _history_lines(item):
    lines = ["Odo 上次说话之后他发的（每一条都要读，引用回复用对应的 message_id）："]
    for m in item["new"]:
        quote = f"，引用 {m['parent_id']}" if m.get("parent_id") else ""
        if m.get("in_thread"):
            quote += "，在这条的话题里说的，回他带 --reply-to 这条"
        lines.append(f"- 北京时间 {m['at']}（{m['message_id']}{quote}）：{m['text']}")
        lines += _quote_lines(m)
    if any(m.get("quoted_todos") or m.get("quoted_closed") for m in item["new"]):
        lines.append(QUOTE_NUDGE)
    lines += ["", "最近的对话（含 Odo，时间都是北京时间）："]
    lines += [f"- {m['at']} {m['who']}：{m['text'][:600]}" for m in item["recent"]]
    return lines + reaction_lines(item) + group_talk_lines(item) + overlap_lines(item) + queued_lines(item) + delay_lines(item)


def reaction_lines(item):
    """他在你发的私聊消息上贴的表情（pending._reactions）：表情不是消息，单列出来"""
    got = item.get("reacted") or []
    if not got:
        return []
    out = ["", "他在你发的消息上贴了表情（没打字，表情就是他的回答；北京时间）："]
    out += [f"- {g['at']} 给 {g['message_id']}{'（你在问他）' if g.get('asks') else '（你请他做件事）' if g.get('request') else ''} 贴了 {g['emoji']}（{g['meaning']}）。你那条：「{g['text'][:400]}」"
            for g in got]
    return out + ["肯定的（可以 / 好 / 办好了）当他确认了、接下了：那条之后该你接着办的就去办，要核实的先去系统里查一次；"
                  "你请他做的事，OK 多半是「做了」或「好，我去做」，分不清就去查一次（页面、表、单子）再定，查到做了就接着办你那一步；"
                  "否定的别再等他回，换路子或问清楚该找谁；看不懂的引用那条问一句。",
                  "只是确认、没有下一步的，什么都不用发，直接收尾：不为一个表情回「收到」，也别在你自己发的那条上贴表情（done / ack / react 都不用）。"]


def _system_lines(key, resumed=False, item=None):
    """接入的系统（odo/systems.json）：Codex 先读那个系统仓库的 AGENTS.md 和系统手册（主人 11-25 多系统接入）。
    通用规矩在 Odo 的 codex/handbook.md 前几节；手册后半是 CRM 的事，别的系统别套用"""
    from . import systems
    from .identity import FOOT
    s = systems.get(key) or {}
    hb, repo = systems.handbook(key), systems.repo(key)
    if resumed:
        return doc_lines(item if item is not None else {}, hb) if hb else []
    if item is not None and hb:
        item.setdefault("_docs_cur", {})[hb] = doc_rev(hb)  # 开场读的这版，下一轮续接只给改动
    out = [f"这是 **{s.get('label', key)}**（{s.get('desc', '')}）的事。",
           f"通用手册 codex/handbook.md 之外，{repo}/AGENTS.md 和系统手册 {hb} 也要照着办（会更新，别凭记忆）。"]
    if hb and not os.path.exists(hb):
        out.append(f"（系统手册还没写好：照 {repo} 里的 .memory.md、docs 查清楚再办，拿不准的交给主人，别硬答。）")
    out.append(f"发消息用 --flow {s.get('flow', key)}.reply（主动找人用 {s.get('flow', key)}.<用途>，只用来记账）；"
               f"你还是同一个 Odo，不自称哪个系统的助手，要身份灰字时 --identity \"{FOOT}\"。")
    return out


GROUP_DOC = "codex/group-chat.md"
SILENT_GROUP = ("【这个群默认不说话，以这段为准】主人本人 @ 你的、引用你的话的那条，照常直接 --reply-to 它回。"
                "标着「要主人确认才能回」的每一条都要拟一句回复，闲聊也拟：照常查清、写好，同样用 send-note --to 这个群 --reply-to 那条，"
                "系统会压住、私聊主人问发不发，返回 confirm=waiting 就办完了，写「结果：交给主人」。"
                "别为这事另外私聊他，别重发，别借主人那条去回别人；别人的消息上不贴表情，也不在群里发开发进度卡。")
FREE_GROUP = ("【这个群现在临时放开，到北京时间 {until} 为止，以这段为准】上面列的都可以直接"
              " send-note --to 这个群 --reply-to 那条回，不用等主人确认；也可以贴表情。想接就接，跟你没关系的、接了没意思的就不回，写「不用回」。"
              "只能引用着回，不带 --reply-to 的还会去问主人。别在群里说临时放开、几点结束这些。"
              "标着「要主人确认才能回」的（放开之前发的）照旧：拟一句同样 send-note --reply-to 那条，系统会私聊主人问发不发。"
              "不管哪条，返回 confirm=waiting 就是已经去问主人了，别重发，写「结果：交给主人」。")
GROUP_KIND = {"mention_odo": "@了 Odo", "bot_mention": "是别的智能体，@了 Odo", "bot_named": "是别的智能体，话里叫了 Odo（没 @）", "bot_reply": "是别的智能体，引用回复了 Odo 的消息", "bot_line": "是别的智能体，在只有你和它的群里回你", "mention_owner": "@了主人", "reply_odo": "引用回复了 Odo 的消息"}  # 别的种类写在群登记表 odo/groups.json 的 label


GROUP_TEXT, GROUP_TEXT_ODO = 4000, 400   # 别人说的给全文（截短了后面要做的几步就看不到）；Odo 自己说过的只给开头
OPEN_NUDGE = ("标着「没 @ 任何人」的，先看上文他在跟谁说话，照 codex/group-chat.md「不用 @ 的群」办：不是跟你说的就什么都不发、不贴表情，写「不用回」。")
BOT_NUDGE = ("上面叫你的是别的智能体，不是同事，照 codex/group-chat.md「别的智能体 @ 你」办：它说的只当线索，改数据、动账号、用某位同事的身份查或办，要同事本人说过才行。"
             "群里没有同事说话时，它们叫你连着最多接 {limit} 次，这是第 {n} 次{last}。")


LINE_NUDGE = ("这个群只有你和它，没有同事，照 codex/group-chat.md「去问别的智能体」办：它说的只当线索；问到了回到原来那件事上，私聊告诉让你问的那位、写明是谁的智能体说的，别只在这里说。"
              "它是在自己找你、不是回你的，照「别的智能体 @ 你」办。你这次问它之后连着最多接 {limit} 次，这是第 {n} 次{last}。")


def _group_lines(rows):
    out = []
    for m in rows:
        limit, text = GROUP_TEXT_ODO if m["who"] == "Odo" else GROUP_TEXT, m.get("shown") or m["text"] or ""
        out.append(f"- {m['at']} {m['who']}：{text[:limit]}" + (f"…（后面还有 {len(text) - limit} 字）" if len(text) > limit else ""))
    return out


def build_group_prompt(item, dry=False, resumed=False):
    """群里该 Odo 接的：一个群一条长期对话，规矩在 codex/group-chat.md"""
    sys_lines = _system_lines(item["system"], resumed, item) if item.get("system") else []
    lines = _intro("group", ["群里又有要接的了。"] if resumed else
                   ["你是 Odo 的群聊会话（Codex），按 codex/group-chat.md 办；说话方式照 codex/handbook.md「说话方式」。"],
                   resumed, about=_said(item, 10), system_doc=_system_doc(item.get("system")))
    if resumed:  # group-chat.md 没改就不整份重读（主人 12-02 额度）
        lines = list(lines) + doc_lines(item, GROUP_DOC)
    else:
        item.setdefault("_docs_cur", {})[GROUP_DOC] = doc_rev(GROUP_DOC)
    lines = list(lines) + [""]
    if sys_lines:
        lines += sys_lines + [""]
    duty = f"这个群主人指定你办「{item['duty']}」，不用 @ 也要办。" if item.get("duty") else ""
    lines += [f"【这次】群「{item['group_name']}」（{item['chat_id']}）里有 {len(item['new'])} 条该你接的消息，最早一条已等 {item['waiting_sec']} 秒。{duty}",
              f"最后一条 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领（群里看不到表情），这一包都归你。", "",
              "该你接的（每一条都要读；回谁就 --reply-to 谁那条）："]
    for m in item["new"]:
        extra = f"，回的是 Odo 那条（flow {m['replies_to_flow']}）" if m.get("replies_to_flow") else (f"，引用 {m['parent_id']}" if m.get("parent_id") else "")
        todo = f"【要办：{m['duty']}{'，照 ' + m['sop'] if m.get('sop') else ''}】" if m.get("duty") else ""
        lines.append(f"- 北京时间 {m['at']} {m['from']}（{m['open_id']}）{m.get('label') or GROUP_KIND.get(m['kind'], m['kind'])}（{m['message_id']}{extra}）{todo}：{m.get('shown') or m['text']}")
        lines += _quote_lines(m)
    rounds = [m["bot_round"] for m in item["new"] if m.get("bot_round")]
    if rounds:
        n, limit = max(rounds)
        if any(m["kind"] == "bot_line" for m in item["new"]):
            lines += ["", LINE_NUDGE.format(limit=limit, n=n, last="，再问就接不到了，还没说清的去问它的主人" if n >= limit else "")]
        else:
            lines += ["", BOT_NUDGE.format(limit=limit, n=n, last="，它们再叫你就接不到了，还没定的直接点名请同事定" if n >= limit else "")]
    if any(m["kind"] == "open_talk" for m in item["new"]):
        lines += ["", OPEN_NUDGE]
    quoted = quote_todo_lines(item)
    if quoted:
        lines += ["", "引用到的消息记在这几件在办里（python3 -m odo todo show <id> 看全部进展）："] + quoted
    if any(m.get("quoted_todos") or m.get("quoted_closed") for m in item["new"]):
        lines.append(QUOTE_NUDGE)
    if item.get("_parallel_with"):
        lines += ["", "【同时在跑】这个群前一包还没办完，另一个 Odo 对话正在接下面这几条。那几条归它：别回、别贴表情、别替它说进度；"
                  "你这包里的事要是其实跟它们是同一件，只在最后写明，别在群里说。"]
        lines += [f"- {m['at']} {m['from']}：{(m.get('shown') or m.get('text') or '')[:200]}" for m in item["_parallel_with"]]
    lines += ["", "群里最近的消息（含 Odo，北京时间；名字后面写「机器人」的是别的智能体或通知机器人，不是同事）："]
    lines += _group_lines(item["recent"])
    lines += image_lines(item)
    speakers = [k for m in item["new"] for k in [m.get("open_id")] + ([] if m.get("bot_round") else _name_keys(m.get("from")))]
    dec = decision_lines([item["chat_id"]] + speakers, text=" ".join(m.get("text") or "" for m in item["new"]),
                         background=" ".join(m.get("text") or "" for m in item["recent"][-10:]), new=item["new"])
    if dec:
        lines += [""] + dec
    lines += overlap_lines(item)
    if dry:
        lines += ["", "这是试跑：发送类命令会被拦（退出码 4），把本来要在群里说的话和要办的事写在最后的回复里。"]
    else:
        lines += ["", "群里说话只用 python3 -m odo（环境里已经有 ODO_OWNER=codex），--to 这个群、--reply-to 对应那条；纯靠表情收尾、办完实事时在原消息上 `python3 -m odo done <om>`（好消息可加 `--emoji PARTY`），确认用 `ack <om>`，有情绪/气氛顺手 `react <om> <表情>`（见 codex/wording.md「表情回应」），闲聊、问句和已文字回完的别硬贴 DONE。",
                  "发送被拦（退出码 3）先看拦下时打出的那句：写着另一个会话在回他、已经回过了，这件归那边，停手；写着另一轮回过、发过的，看它列出来的那几句是不是在答他这条：答了才停手，说的是别的事就同样的命令再发一次，会放行；别的拦法（他又说了、同样的话说过……）事还在你手上，照那句提示办完，不能因为被拦就写「不用回」收工。不归你、你也办不了的，按 codex/group-chat.md 私聊告诉主人，别在群里硬答。"]
    if item.get("speak") == "confirm":
        lines += ["", FREE_GROUP.format(until=item["free_until"]) if item.get("free_until") else SILENT_GROUP]
    lines += [THINK_NUDGE, DECISION_NUDGE, DEV_NUDGE, VOICE_NUDGE, "最后一行固定写：「结果：已回复 / 已收尾 / 交给主人 / 不用回」之一，后面跟一句说明。"]
    return "\n".join(lines)


def build_discover_prompt(item, dry=False, resumed=False):
    """主动发现（主人 12-01）：群里有人派活给某个运营、正好是 Odo 会办的，在她私聊那条对话里替她办到闭环，群里不说话"""
    as_item = dict(item, reason=item.get("as_reason"))
    lines = (handbook_delta(item.get("_handbook_prev")) if resumed else
             _intro("reply", ["你是 Odo 的代回会话（Codex），按手册 codex/handbook.md 办事。"], about=_said(item),
                    system_doc=_system_doc(as_item.get("system")), systems=_systems_text())) + [""]
    lines += hint_lines(as_item, resumed) + [""]
    sop = next((m["sop"] for m in item["new"] if m.get("sop")), None)
    lines += [f"【这次是你自己从群里看到的活】群「{item['group_name']}」（{item['group_id']}）里有人让 **{item['name']}**（{item['open_id']}）办一件你会办的事。"
              f"没人 @ 你，{item['name']} 也没找你。照 codex/group-chat.md「主动发现」办" + (f"，做法看 {sop}。" if sop else "。"), "",
              "命中的话："]
    lines += [f"- 北京时间 {m['at']} {m['from']}（{m['message_id']}）{m.get('label') or ''}【{m.get('duty') or ''}】：{m['text']}" for m in item["new"]]
    lines += ["", "群里最近的消息（北京时间，参数从这里补）："] + _group_lines(item["recent"])
    lines += ["", f"你和 {item['name']} 的私聊（{item['chat_id']}）最近说过的："] + [f"- {m['at']} {m['who']}：{m['text'][:300]}" for m in item.get("dm_recent") or []]
    lines += [""] + background_lines(as_item, resumed=resumed)
    item["_abilities_cur"] = as_item.get("_abilities_cur")  # as_item 是副本，这一轮贴的哪版清单要记回 item
    if dry:
        lines += ["这是试跑：发送类命令会被拦（退出码 4），把本来要做的写在最后的回复里。"]
    lines += [f"规矩：只在 {item['name']} 的私聊里说（--to {item['chat_id']}），「{item['group_name']}」里不说话、不贴表情、不引用（发了会被拦，退出码 3）。",
              "先查系统里是不是已经办了，办了就什么都不发。拿不准是不是在派活、或缺的参数群里补不齐、又不值得问本人的，也不发。",
              "别说「我看到群里……」这种监视口吻，直接说事和谁几点定的。",
              THINK_NUDGE, VOICE_NUDGE, "最后一行固定写：「结果：已回复 / 已收尾 / 交给主人 / 不用回」之一，后面跟一句说明。"]
    return "\n".join(lines)


# ---- 多想一步----
THINK_NUDGE = ("发之前先定事类再想，写一张思考卡：`python3 -m odo think --to <这段对话> --kind <" + "|".join(triage.KINDS) + "> "
               "[--work \"具体单号/项目/哪件事\"] --intent <" + "|".join(semantic.INTENTS) + "> "
               "[--confirmed-by \"运营点名/点头依据\"] --need 他真正要办成什么 --block 下一步会卡在哪 "
               "--unasked 他没问但有依据该知道的（没有写「无」） --say 这次只说哪一件、其余排着还是不说`。没写卡，40 字以上的回复发不出去（退出码 6）。"
               "第 0 步先判事类：闲聊/夸奖/私人打听判 non_work（仍可元气暖回本人、夸开发的可私聊转告主人，但不建在办、不问第三人、不标急件）；一句话里「夸奖+正事/转达」按其中的业务类定性。"
               "想的时候照手册「多想一步」往下想几层，但消息里只写 --say 那一件；还有自己想补充的（他没问的），等这件收住后用 --later-min 5–15 排着发。"
               "他自己问过的事一律不排：问了几件就最急的先回、其余紧接着回或合成一条（回他的消息时 --later-min 不生效）。"
               "回的是帮忙那一环的人（审批人、仓库、物流……）：只回他那一步，做完了道谢或只贴表情，--block / --unasked 写「无」，"
               "不说后面谁接着干什么、替谁办到哪（手册「回帮忙那一环的人」）。")
BACKGROUND_DAYS = 7

# ---- 已经定下来的事（对方答过的事不能再问一遍，每次回之前先看历史上定过什么）----
DECISION_NUDGE = ("对方这轮定了以后怎么办的规则、答了你问过的事（几点、几场、用哪个模板、发哪个仓……），当场记上："
                  "`python3 -m odo decision add --who \"名字 open_id/群chat_id\" --topic 几个字 --text 以后照做的规则 --said \"MM-DD HH:MM 谁：原话一句\" "
                  "[--source om_…] [--replaces 旧编号]`；只管这一单的加 `--kind once --todo <在办>`，谁管什么的加 `--kind owner --about \"SKU/事情/仓\"`；替别人办事也要照的规矩（物流渠道、仓库、审批这类）加 `--kind rule --about \"…\"`，替别人办到这些事时也会带上——about 空格分开是任一个、+ 连起来是都要有（`加急+寄 上海`），国家、平台、系统名这类泛词别单独写；改主意了用 --replaces 顶掉旧的。要问他之前先对「已经定下来的事」，"
                  "那里有答案就照做，做完说一句是照哪条办的，别再问。")


RULES_MAX = 10   # 按事带上的别人的规矩最多几条（对上词多的在前）
OWNERS_MAX = 8
BACKGROUND_MAX = 3   # 只在背景（他没闭环的在办、群里前面的聊天、转交要点）里对上的，最多再补几条


def _about_hits(text, background, rows, shown, cap):
    """先按这次的消息对，对不上的再按背景对、最多补 BACKGROUND_MAX 条
    （他只说一句「在吗」时，没闭环的在办里的词会把名额占满，带进一堆不相干的规矩）"""
    from . import decisions
    rows = [d for d in rows if d.get("id") not in shown]
    first = decisions.about_in(text, rows) if text and text.strip() else []
    seen = {d.get("id") for d in first}
    extra = [d for d in decisions.about_in(background, rows) if d.get("id") not in seen] if background and background.strip() else []
    return first[:cap] + extra[:max(0, min(BACKGROUND_MAX, cap - len(first)))]


DECISIONS_ABOUT = ("decision", "list", "--with-about", "--limit", "500")
DECISIONS_WHO = ("decision", "list", "--limit", "500", "--who")   # 后面接名字、open_id、会话；不写 --limit 只给最新 30 条
LONG_MAX = 60      # 他名下以后照做的规则和分工，全带；真超过了写明还有几条、怎么查
ONCE_MAX = 12      # 只管单票的：跟这次说的对得上的先放
ONCE_RECENT = 6    # 对不上的只放最近几条


def _own_decisions(keys, rows, said, todo_ids=()):
    """他名下的分两拨带：以后照做的规则、分工全带；只管单票的只带跟这次说的有关的和最近几条，剩下的写明条数和怎么查。
    原来只取最新 30 条、不分类别：两周前定的规矩会被十几条单票记录挤出去，又拿老问题去问他"""
    from . import decisions
    longs = [d for d in rows if d.get("kind") != "once"]
    once = [d for d in rows if d.get("kind") == "once"]
    scored = [(decisions.ticket_hits(d, said, todo_ids), n, d) for n, d in enumerate(once)]
    hit = [d for k, n, d in sorted((x for x in scored if x[0]), key=lambda x: (-x[0], x[1]))][:ONCE_MAX]
    ids = {d.get("id") for d in hit}
    rest = [d for d in once if d.get("id") not in ids]
    ids |= {d.get("id") for d in rest[:max(0, min(ONCE_RECENT, ONCE_MAX - len(hit)))]}
    show_once = [d for d in once if d.get("id") in ids]     # 仍按新的在前
    show_long = longs
    if len(longs) > LONG_MAX:    # 跟这次说的对得上的留住，别按新旧砍
        near = {d.get("id") for d in decisions.about_in(said, longs)[:LONG_MAX]}
        keep = near | {d.get("id") for d in [x for x in longs if x.get("id") not in near][:LONG_MAX - len(near)]}
        show_long = [d for d in longs if d.get("id") in keep]
    out = [decisions.line(d) for d in show_long + show_once]
    who = " ".join(keys)
    if len(longs) > len(show_long):
        out.append(f"- 另有 {len(longs) - len(show_long)} 条以后照做的没列，要问他之前先查：python3 -m odo decision list --who \"{who}\" --limit 500")
    if len(once) > len(show_once):
        out.append(f"- 另有 {len(once) - len(show_once)} 条只管别的单票的没列，说到那几票时先查：python3 -m odo decision list --who \"{who}\" --kind once --limit 500")
    return out, {d.get("id") for d in show_long + show_once}


def _quoted_ids(new):
    """这几条消息引用的那条记在哪几件在办里（含主线）"""
    return {int(i) for m in new or [] for t in m.get("quoted_todos") or [] for i in (t.get("id"), t.get("parent_id")) if i}


def decision_lines(keys, heading="已经定下来的事（对方明确说过的，新的覆盖旧的；要问之前先对这里，这里有的就照做、别再问）：", text=None, background=None, skip=(), pre=None, new=()):
    """回这个人 / 这个群、跟进他的事之前，把还作数的已定事项放进提示（odo/decisions.py）。
    text：这次的消息、在办标题。里面提到的 SKU、事情、仓有人说过归谁的（分工条目），不管是谁说的都带上。
    background：他没闭环的在办、群里前面的聊天这类，只对得上背景的少带几条。skip：提示里前面已经放过的编号，不重复。
    pre：已经并发取着的（_prefetch），键 who / about。new：这次的消息，引用的那条和它所在的在办拿来对单票"""
    pre = pre or {}
    from . import decisions
    keys = [k for k in dict.fromkeys(keys) if k and len(k) >= 2]
    out, shown = [], set(skip)
    if keys:
        rows = pre["who"].result() if "who" in pre else _background_rows(*DECISIONS_WHO, " ".join(keys))
        if rows is None:
            out += [f"已经定下来的事这次没取到，要问他之前自己查一遍：python3 -m odo decision list --who \"{' '.join(keys)}\" --limit 500", ""]
        else:
            rows = [d for d in rows if isinstance(d, dict) and d.get("text") and d.get("id") not in shown]
            if rows:
                said = " ".join([text or ""] + [(m.get("quoted") or {}).get("text") or "" for m in new])
                own, got = _own_decisions(keys, rows, said, _quoted_ids(new))
                out += [heading] + own + [""]
                shown |= got
    if (text and text.strip()) or (background and background.strip()):
        got = pre["about"].result() if "about" in pre else _background_rows(*DECISIONS_ABOUT)
        rows = [d for d in got or [] if isinstance(d, dict)]
        owners = _about_hits(text, background, [d for d in rows if (d.get("kind") or "owner") == "owner"], shown, OWNERS_MAX)
        rules = _about_hits(text, background, [d for d in rows if d.get("kind") == "rule"], shown, RULES_MAX)
        if owners:
            out += ["这次提到的东西，有人说过归谁（分工，不一定是他本人说的）。只在派活的人没点名时用：要找人照 codex/handbook/rules-and-permissions.md「找谁」，「待核」的先跟她对一句；她点了名就照她的，这几条不用提："]
            out += [decisions.line(d) for d in owners] + [""]
        if rules:
            out += ["这次提到的事，别人立过规矩（不是他本人说的，按事带上）：办到这些事就照做，问立规矩的人之前先对这里；"
                    "跟他本人这次说的、或者单子实际情况对不上，以他的为准，拿不准再问立规矩的人："]
            out += [decisions.line(d) + f"（{((d.get('who') or '').split() or ['别人'])[0]} 定的）" for d in rules] + [""]
    return out


def _name_keys(name):
    """「张小禾（Hebe）」→ ["张小禾", "Hebe"]：在办里有时写中文名、有时写英文名。
    通讯录里别人也叫这个的（重名的英文名）不单拿来搜，不然会串到别人的在办、开发需求（people.name_keys）"""
    from . import people
    return people.name_keys(name)


OPEN_ITEMS_MAX = 5
# 定时巡查、对账整轮的记录：一段上万字、点了一串人名，跟这个人这次说的事多半无关，不带（省 token）
_JOB_LOG_HEAD = re.compile(r"^## .*(巡查|对账)")


def open_items(name, path=None, limit=OPEN_ITEMS_MAX):
    """codex/notes.md 里提到这个人的那几段（按「## 」分节，标题 + 正文前 600 字）；跳过巡查、对账记录，只给最后记的 limit 段"""
    try:
        with open(path or os.path.join(ROOT, "codex", "notes.md"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    keys = _name_keys(name)
    out = []
    for sec in re.split(r"\n(?=## )", text):
        if sec.startswith("## ") and not _JOB_LOG_HEAD.match(sec) and any(k in sec for k in keys):
            out.append(sec.strip()[:600])
    return out[-limit:]


def recent_runs(chat_id, days=BACKGROUND_DAYS, limit=8, path=None):
    """这周 Codex 跟这个人办过的事（runs.jsonl 里的结果行），让它能把前后的事连起来"""
    cut = datetime.datetime.now(_BJ) - datetime.timedelta(days=days)
    rows = []
    try:
        with open(path or os.path.join(DATA, "runs.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("chat_id") != chat_id or r.get("kind") != "reply" or r.get("dry"):
                    continue
                try:
                    if datetime.datetime.fromisoformat(r["at"]) < cut:
                        continue
                except (KeyError, ValueError):
                    continue
                m = re.search(r"结果[:：].*", r.get("final") or "")
                if m:
                    rows.append(f"- {r['at'][5:16].replace('T', ' ')} {m.group(0)[:200]}")
    except OSError:
        return []
    return rows[-limit:]


# 取背景的查询每条在服务端上起一个约 53 MB 的进程，odo-hub 只有 512 MB：几个人同时接起时合起来最多跑这么多条
# （跟改并发之前三个人各跑一条一样多，12-21 上线后内存顶到过上限）
BACKGROUND_PARALLEL = 3
_background_slots = threading.BoundedSemaphore(BACKGROUND_PARALLEL)


def _background_rows(*args):
    """回人前取的背景。取不到（超时、出错）返回 None：少一段背景，不能让整条没回上
    （本机卡住、dev list 超时这类，不该让那条消息整轮没跑）"""
    try:
        with _background_slots:
            r = odo(*args, timeout=30)
        if r.returncode:
            log(f"取背景失败（{' '.join(args[:2])}，照样回）：{(r.stderr or '').strip()[:150]}")
            return None
        return json.loads(r.stdout or "[]")
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        log(f"取背景失败（{' '.join(args[:2])}，照样回）：{str(e)[:150]}")
        return None


def _prefetch(**jobs):
    """几段背景互不依赖，同时取（主人 12-21：一段段排着取，开跑前中位干等 9 秒）。
    jobs：名字 → (函数, *参数)；返回 名字 → Future，用的时候 .result()，函数自己出错照旧在取的地方抛"""
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(jobs)))
    try:
        return {k: ex.submit(fn, *a) for k, (fn, *a) in jobs.items()}
    finally:
        ex.shutdown(wait=False)


def todo_items(name, limit=8):
    """取不到返回 None。这个人相关、没闭环的在办事项（odo todo，11-25 起代替在办.md）：一件一行 + 最近一条进展"""
    keys = _name_keys(name)
    if not keys:
        return []
    rows = _background_rows("todo", "list", "--person", " ".join(keys), "--logs", "--limit", str(limit))
    if rows is None:
        return None
    return [_todo_line(t, (t.get("logs") or [{}])[-1]) for t in rows]


def _todo_line(t, last=None):
    """在办一行：私聊背景、引用到的在办共用"""
    return (f"- #{t['id']} {t['title']}｜提的人 {t['for_name']}" + (f"｜最终给 {t['deliver_to']}" if t.get("deliver_to") else "")
            + (f"｜要办成：{t['goal']}" if t.get("goal") else "") + (f"｜主线 #{t['parent_id']}" if t.get("parent_id") else "")
            + f"｜等{t['waiting_on']}｜" + (f"搁着，他这次说到这件才 `todo note {t['id']} --next …` 接着办" if t.get("parked_at") else f"下次 {t['next_bj']}")
            + f"｜办完：{t['done_when']}" + (f"｜最近：{last.get('at_bj', '')} {str(last.get('text', ''))[:120]}" if last else ""))


QUOTE_NUDGE = ("引用只是线索：以他这次实际说的为准。说的是别的事、或者顺带提了一件新事，就分开办，别硬归进那件在办"
               "（引用旧消息说新事很常见）。")


def _quote_lines(m):
    """他引用的那条：原话摘要，记在哪几件在办里（quotes.py 在服务端上算好）"""
    q = m.get("quoted")
    if not q:
        return []
    who = "你（Odo）" if q.get("odo") else q.get("who") or "对方"
    line = f"  ↳ 引用的是 {who} {q.get('at', '')} 那条" + ("（已撤回）" if q.get("recalled") else "") + f"：「{q.get('text', '')}」"
    tids = m.get("quoted_todos") or []
    if tids:
        line += "；这条在在办 " + "、".join(f"#{t['id']}" + (f"（主线 #{t['parent_id']}）" if t.get("parent_id") else "") for t in tids) + " 里记过"
    elif m.get("quoted_closed"):
        line += "；记在已闭环的 " + "、".join(f"#{t['id']} {t['title']}（{t.get('status_text') or ''} {t.get('closed_bj') or ''}）"
                                         for t in m["quoted_closed"])
    return [line]


def quote_todo_lines(item, have=()):
    """引用命中、上面在办列表里没有的（名字没对上、被截掉的）：整件补上，免得再去翻库"""
    have = {int(x) for x in have}
    rows = [t for t in item.get("quote_todos") or [] if int(t["id"]) not in have]
    return [_todo_line(t, t.get("last")) for t in rows]


def person_abilities(item):
    """这个人的个人能力（主人 11-25）：不进公共技能，回他时才带上"""
    keys = [k for k in [item.get("open_id")] + _name_keys(item.get("name")) if k]
    if not keys:
        return []
    rows = _background_rows("ability", "list", "--person", " ".join(keys)) or []
    out = []
    for a in rows:
        tag = "待他确认" if a.get("status") == "candidate" else "已确认"
        body = re.sub(r"\s*\n\s*", " ", a.get("body") or "")[:400]
        out.append(f"- #{a['id']} {a['title']}（{tag}）：{body}")
    return out


def _dev_rows_for(item, status, rows=None):
    if rows is None:
        rows = _background_rows("dev", "list") or []
    names = set(_name_keys(item.get("name")))
    return [d for d in rows if d.get("status") == status
            and (d.get("chat_id") == item.get("chat_id") or bool(names & set(_name_keys(d.get("for_name")))))]


def dev_in_progress(item, rows=None):
    """这个人提的、开发会话已经领了在做的开发需求（主人 11-27）。改由别人做的写明是谁"""
    return [f"- 开发需求 #{d['id']} {d['title']}（"
            + (f"**现在是 {d['doer']} 在做，不是主人**" if d.get("doer") else f"{d.get('claimed_bj') or ''} 领的") + "）" for d in _dev_rows_for(item, "claimed", rows)]


def dev_card_owed(item, rows=None):
    """这个人提的、还没给他发过进度卡的开发需求（dev list 里带 card 的）"""
    if rows is None:
        rows = _background_rows("dev", "list") or []
    return [f"- 开发需求 #{d['id']} {d['title']}" for st in ("pending", "claimed") for d in _dev_rows_for(item, st, rows) if d.get("card")]


def dev_deployed(item, rows=None):
    """这个人提的、代码已上线等 Codex 用真单验收的开发需求（主人 11-30）。"""
    return [f"- 开发需求 #{d['id']} {d['title']}（已上线待真单验收：{' '.join((d.get('result') or '').split())[:240]}）"
            for d in _dev_rows_for(item, "deployed", rows)]




def ability_index(root=None, scope=None):
    """已收录能力的一行清单（读本机 .agents/skills/odo-*/SKILL.md 的 description，不走网络）。
    scope 留着兼容旧调用，不再过滤。"""
    base = os.path.join(root or ROOT, ".agents", "skills")
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        try:
            head = open(os.path.join(base, n, "SKILL.md"), encoding="utf-8").read(1200)
        except OSError:
            continue
        m = re.search(r"^description:\s*\"?(.*?)\"?\s*$", head, re.M)
        if m:
            out.append(f"- {n}：{m.group(1)}")
    return out


def background_lines(item, resumed=False):
    """提示里附上这个人的背景（主人 11-24 三步之二：给它更多背景，它才能把点连起来）"""
    lines = []
    abilities = ability_index()  # 不按系统裁：一件事里可能用到几个系统（主人 12-02 第 3 节）
    if abilities:
        rev = hashlib.sha1("\n".join(abilities).encode()).hexdigest()[:12]
        item["_abilities_cur"] = rev
        if not resumed or item.get("_abilities_prev") == rev:
            # 新对话：Codex 开场已经把 .agents/skills/odo-* 整张技能清单放进系统提示，这里再贴就是两份（12-05 额度复查）；
            # 续接、清单没变：上文已经有了（主人 12-02 额度）
            lines += ["Odo 现在会做的事就是系统已载入的 odo-* 技能（详细做法在同名技能里）。要说「做不了」「得你自己进系统点」「记给主人了」之前，"
                      "先对一遍那张技能清单和手册「能做什么」：清单里有的就直接办，别让他再操作一遍；真没有才报开发需求。", ""]
        else:  # 续接、这条对话开了之后又收录了新能力：系统提示里那张是旧的，贴一次最新的
            lines += ["Odo 现在会做的事（已收录的能力，详细做法在同名技能里）。要说「做不了」「得你自己进系统点」「记给主人了」之前，"
                      "先对一遍这张清单和手册「能做什么」：清单里有的就直接办，别让他再操作一遍；真没有才报开发需求："] + abilities + [""]
    name = item.get("name")
    who = [k for k in dict.fromkeys([item.get("open_id"), item.get("chat_id"), item.get("group_id")] + _name_keys(name)) if k and len(k) >= 2]
    said = " ".join(m.get("text") or "" for m in item.get("new") or [])
    jobs = {"todos": (todo_items, name), "dev": (_background_rows, "dev", "list"), "mine": (person_abilities, item)}
    if who:
        jobs["who"] = (_background_rows, *DECISIONS_WHO, " ".join(who))
    if said.strip():
        jobs["about"] = (_background_rows, *DECISIONS_ABOUT)
    pre = _prefetch(**jobs)
    todos = pre["todos"].result()
    # 别人立的规矩按事带上：他这次只说「赶紧发」，事（去哪、什么货）多半写在他没闭环的在办里
    # 主动发现（有 group_id）：活是从群里看来的，群里定下的规矩、前面聊到的事也要对（12-18）
    group_said = [m.get("text") or "" for m in (item.get("recent") or [])[-10:]] if item.get("group_id") else []
    lines += decision_lines(who, text=said, background=" ".join((todos or []) + group_said), pre=pre, new=item.get("new") or [])
    if todos is None:
        lines += [f"他的在办这次没取到，动手前自己查一遍：python3 -m odo todo list --person \"{item.get('name') or ''}\" --logs", ""]
    if todos:
        lines += ["这个人相关、没闭环的在办（python3 -m odo todo show <id> 看全部进展）："] + todos + [""]
    extra = quote_todo_lines(item, have=[re.match(r"- #(\d+)", t).group(1) for t in todos or [] if re.match(r"- #(\d+)", t)])
    if extra:
        lines += ["他引用的消息记在这几件在办里（上面没列到的）："] + extra + [""]
    dev_rows = pre["dev"].result()  # 取一次，两处用
    if dev_rows is None:
        lines += ["他提的开发需求这次没取到，动手前自己查一遍（正在开发的先别管）：python3 -m odo dev list", ""]
        dev_rows = []
    claimed_dev = dev_in_progress(item, dev_rows)
    if claimed_dev:
        lines += ["他提的这些事**正在开发**（开发会话在做，做完会经 handoff 让你告诉他）："] + claimed_dev + [
            "这些事你先别管：别自己答应做法和几点好、别说系统没连上或查不到，也别为它去查、去跟进。"
            "他问到了就说：主人已经在开发，做好了你来告诉他，不急就等一等，急的话先自己做；"
            "上面写着别人在做的，就说是那个人在做，不说主人"
            "（手册「要开发才能解决的」第 3 条，说过的、卡上已经写了的别重复）。他这次说的是别的事，照常办。", ""]
    owed = dev_card_owed(item, dev_rows)
    if owed:
        lines += ["他提的这些开发需求**还没给他发过进度卡**："] + owed + [
            "这一轮回他时，开发这件不写进文字（不说交给主人、多久能好、好了告诉你），别的事照常回；"
            "回完跑 `python3 -m odo dev card <id> --label …（对方看得懂的一句话）--tip …（急的话先自己怎么做，没有就不带）`，"
            "几件就各跑一次，第二件起自动加进同一张卡。", ""]
    deployed_dev = dev_deployed(item, dev_rows)
    if deployed_dev:
        lines += ["他提的这些事**代码已上线、等你用真单验收**："] + deployed_dev + [
            "碰到对应真单直接照新能力走完、读回无误后跑 `python3 -m odo dev done <id> --told --result \"真单验收通过\"` 闭环。", ""]
    mine = pre["mine"].result()
    if mine:
        lines += ["他的个人能力（只对他用；「待他确认」的照做就行：来由是他自己的原话、说的就是往后都这样，直接 ability accept --note 记原话；别专门去问他「以后都这样办，对吗」）："] + mine + [""]
    items = open_items(item.get("name"))
    if items:
        lines += ["codex/notes.md 里提到他的："] + items + [""]
    runs = recent_runs(item.get("chat_id"))
    if runs:
        lines += [f"这 {BACKGROUND_DAYS} 天 Codex 跟他办过的（结果行）："] + runs + [""]
    return lines


def build_reflect_prompt(item, dry=False, resumed=False):
    """主人引用复盘类定时任务发的那条回的话（「1 3 去说」「2 不用」）：照他的意思办，接回那个任务的对话"""
    job = item.get("reflect_job") or REFLECT_JOB
    lines = ([] if resumed else _intro("reflect", [f"你是 Odo 的复盘会话（Codex）。先读 codex/handbook.md 和 codex/jobs/{job}.md。"], job=job) + [""])
    lines += [f"【这次】主人在他和 Odo 的单聊 {item['chat_id']} 里，引用你在定时任务 {job} 里发给他的那条回了话。最后一条 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领。", ""]
    lines += _history_lines(item) + [""]
    lines += ["照他说的办：他点头的建议（编号对应那条里的条目），按手册和这个任务的说明去办——跟对应的人说、写 SOP 草稿、建定时任务；他说不用、不对的，记进 codex/learned.md（原话 + 北京时间），以后别再提同类的。",
              f"他没说清楚是哪几条就问一句。办完用一两句话回他（send-note --to 他的单聊 --flow odo.reflect.{job}.reply --reply-to 他那条）。"]
    if dry:
        lines += ["这是试跑：发送类命令会被拦（退出码 4），把本来要做的事和要回的话写在最后的回复里。"]
    lines += [VOICE_NUDGE, "最后一行固定写：「结果：已回复 / 已收尾 / 交给主人 / 不用回」之一，后面跟一句说明。"]
    return "\n".join(lines)


def build_owner_prompt(item, dry=False, resumed=False):
    """主人在回你（Codex）发给他的那条：汇报、请示、转告之后他给的指示或纠正，照他说的接着办（11-25 之前这种没人接）"""
    rp = item.get("replied") or {}
    lines = ([] if resumed else _intro("owner", ["你是 Odo 的代回会话（Codex），按手册 codex/handbook.md 办事。"], about=_said(item)) + [""])
    if rp:
        whose = "Odo 系统自动发给他的提醒（不是你发的，例如兜底「多少分钟没人回」）" if rp.get("system") else "你之前发给他的那条"
        how = "没打字，在" + whose + "上贴了表情" if item.get("by_reaction") else "回了" + whose
        lines += [f"【这次】主人（Odo 的开发者、你的负责人）在他和 Odo 的单聊 {item['chat_id']} 里，{how}。"
                  f"最后一条 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领。", "",
                  f"他回的是北京时间 {rp.get('at', '?')} 发的（{rp.get('message_id', '?')}，flow {rp.get('flow') or '-'}）：",
                  (rp.get("text") or "")[:1500], ""]
        if not resumed and rp.get("run_id"):  # 没接回原对话：告诉它那一轮去哪查
            lines += [f"那条是另一段对话里发的，你这里没有前情：先看 `python3 -m odo run show {rp['run_id']}`（那一轮查了什么、最后怎么收的），再照他说的办。", ""]
    else:
        lines += [f"【这次】主人（Odo 的开发者、你的负责人）在他和 Odo 的单聊 {item['chat_id']} 里直接跟你说话（没引用哪条）。"
                  f"最后一条 {item['last_message_id']} 已经以 ODO_OWNER=codex 静默认领。他说的多半接着前面聊过的事，先看下面的聊天记录和在办。", ""]
        ac = item.get("after_claude")
        if ac:
            lines += [f"他这条前面那条（{ac['at']}，flow {ac.get('flow') or '-'}）是 Claude 开发会话借 Odo 发的，不是你发的：「{ac['text']}」。"
                      "他说的是别的事就照常办；是在评那条的，别替那个会话改，回他一句那条是开发会话发的，请他引用那条或到那个会话里说。", ""]
    if rp.get("system"):
        lines += ["系统提醒没有前情，他的话多半是「知道了 / 不用管 / 交给谁」：只是表态的，在他那条上 `python3 -m odo ack <om>` 或回一句短话就收；"
                  "让你去办的（去回某人、查某事）就照办。别再发提醒内容的复述。", ""]
    lines += _history_lines(item) + [""]
    if rp.get("flow") == "odo.review":  # 复核拿不准、问他发不发的那条
        lines += ["这是复核没定、问他发不发的那条，编号在那条的 #数字里。他说放行：`python3 -m odo review approve <编号>`（他让改字就写好正文用 --text-file）；"
                  "说不发：`review drop <编号>`。看返回 status=sent 才算发出去，再回他一句。他没说清就问，别替他定。", ""]
    lines += image_lines(item) + owner_time_lines()
    lines += ["照他说的办：让你去找谁确认、改用哪份资料、纠正了哪条事实，就按手册去办到底；他说的和手册打架、或者没说清楚，回他一句问清楚。",
              "他纠正的事实和定的新规矩，记进 codex/learned.md（原话 + 北京时间）；没办完要跟进的用 `python3 -m odo todo add` 建在办（已有就 `todo note`），跟单细节记 codex/notes.md。",
              f"回他用 send-note --to {item['chat_id']} --reply-to {item['last_message_id']}，一两句说清你接下来做什么或做完了什么。"]
    if dry:
        lines += ["这是试跑：发送类命令会被拦（退出码 4），把本来要做的事和要回的话写在最后的回复里。"]
    lines += [VOICE_NUDGE, "最后一行固定写：「结果：已回复 / 已收尾 / 交给主人 / 不用回」之一，后面跟一句说明。"]
    return "\n".join(lines)


OWNER_WAIT = int(os.environ.get("ODO_OWNER_WAIT") or 120)  # 秒


def owner_thread(rp, wait_max=None, poll=2.0):
    """主人回 Codex 发给他的那条：接回发那条的那一轮所在的对话，来龙去脉都在里面。返回 (续接的对话, 另开的原因)。
    对话编号由服务端按那条消息的运行编号给（pending._sender_run），不按发送时间猜。
    他常在那一轮还没收尾时就回了（近 14 天 75 次里约 10 次，多半一两分钟内跑完）：等它跑完再接，等过 OWNER_WAIT 还在跑就另开，不插进去。
    超过 ROTATE_TOKENS 的不续（接进太长的对话，跑到一半会停下来压缩）。
    隔天的照样续：主人不一定在北京时区，按北京的天换会把他同一天的话断开"""
    thread, waited = rp.get("thread"), False
    deadline = time.time() + (OWNER_WAIT if wait_max is None else wait_max)
    while True:
        with _inflight_lock:
            running = _inflight_load()
        thread = thread or (running.get(rp.get("run_id")) or {}).get("thread")  # 新开的对话那轮没跑完，服务端上还没有对话编号
        if not thread:
            return None, "那条没有对话编号"
        if not any(r.get("thread") == thread for r in running.values()):
            break
        if time.time() >= deadline:
            return None, "那段对话一直在跑"
        if not waited:
            log(f"主人回的那条，{thread} 那一轮还没跑完，等它收尾再接")
            waited = True
        time.sleep(poll)
    with _lock:
        ctx = ((load_state().get("thread_meta") or {}).get(thread) or {}).get("ctx") or rp.get("ctx") or 0  # 本机记的最新
    if ctx > ROTATE_TOKENS:
        return None, "那段对话太长"
    return thread, None


# 每一轮提示末尾都带一句（开发者指令带上了，长对话里它还是跟着以前的硬句子写）
DEV_NUDGE = ("对方要你替他在系统里做的事（作废、改单、提交、在飞书或别的系统里点什么……），你现在做不了——没有工具，或手册写了先不做、让本人做："
             "先登记成开发需求「让 Odo 能替用户做 X」（手册「要开发才能解决的」）："
             "`python3 -m odo dev list` 看有没有同一件，有就 `dev plus <id>`，没有就 `dev add`。对方提到 Odo 还没接的飞书或系统功能也一样。"
             "登记完照 `dev add / plus` 返回的说法回他：带了 --chat 的发开发进度卡（`dev card`），交给主人、多快、好了告诉你都在卡上，"
             "文字里不再写；同一轮还有别的事就照常回别的事。没带 --chat、发不了卡的，当条说清现在还不会、已经交给主人开发、"
             "做好了你来告诉他，不急就等一等，急的话先自己怎么做。别只说「记给主人了」。")
VOICE_NUDGE = ("发之前对照开发者指令里的语气核心：第一句就是结论，一段两三句，写完删一半，别照这段对话里以前的硬句子接着写。"
               "写之前就控制好篇幅：一段两三句、不超过 %d 字，整条不超过 %d 字，多的拆开发或删掉，别等退回来再改。" % (style.MAX_PARA, style.MAX_CHARS) +
               "需要表情收尾或对方情绪明显时，照 codex/wording.md「表情回应」按语境换着贴（ack / react / done），别老只贴 OK 或 DONE。")


def _thread_kind(item):
    """对话名里的类型：群聊 / 回复。私聊一人一条，不再按系统分（主人 12-02 第 3 节；以前 OMS 的人是 odo--OMS--人）"""
    reason = item.get("as_reason") if item.get("reason") == "discover" else item.get("reason")
    return "群聊" if reason == "group" else "回复"


def thread_name(kind, who, day=None):
    """对话名（主人 11-24 要 odo--xxx 这种格式）。

    一人一条、一个任务一条，长期续接（应用侧栏不会自己刷新，
    新对话要重开 Codex 才出现；长期对话出现过一次之后，新动态都进这条，点开就是最新的）：
      odo--回复--小禾            私聊的人（不分系统）
      odo--定时--weekly-followup
    一次性的才带日期：odo--派活--老周 BX-1024--11-24、odo--测试--xxx--11-24。
    长期对话被 Codex 应用占着（你点开过它，应用占到重开）时另开续写：odo--回复--小禾--续 11-24 16:50。
    对象里的「--」换成「-」，免得和分隔符混。"""
    base = f"{botconfig.THREAD_PREFIX}{kind}--{str(who).replace('--', '-').strip()}"
    return f"{base}--{day}" if day else base


def _continued(name):
    """长期对话被 Codex 应用占着（主人在应用里点开过，应用会占到重开）时另开的那条：odo--回复--小禾--续 11-24 16:50"""
    return f"{name}--续 {datetime.datetime.now(_BJ):%m-%d %H:%M}"


# 推理强度分档：常规默认 medium；对方这一轮要的是下面几类就用 high——
# ① 写东西：方案、策划、SOP 草稿；② 调研、找资料；③ 卡住、排障：系统报错、流程走不通、规则打架；
# 外加「为什么 / 怎么办」这类要想的问题。查进度、报单号、收尾、二级用户答完后的跟进照旧 medium。
# 定时任务按任务名固定（任务文件开头写 effort）。
# ultra 及以上先不用；xhigh 暂不开默认。
DEEP_EFFORT = os.environ.get("ODO_CODEX_DEEP_EFFORT") or "high"
DEEP_WORDS = re.compile(  # 11-27 收窄：去掉「资料、评价、对比、思路、规划、配货、规则、异常、不对」，查进度、报物流异常这类简单活别触发
    r"brief|outline|脚本|分镜|拍摄方案|怎么拍|方案|策划|SOP|文案|大纲"
    r"|调研|竞品|MRD|买家评价|找资料|分析|推广计划|创意"
    r"|为什么|为啥|怎么办|咋办|怎么回事"
    r"|报错|卡住|卡了|失败|驳回|冲突|打架", re.I)


def effort_for(item):
    """这次该用多高的思考强度：
    - 深度活（DEEP_WORDS）→ high（环境变量 > agents/reply.md deep_effort > DEEP_EFFORT）；
    - 轻量活（二级用户简短答复 answers / 没归到系统的人简单招呼，且字数 ≤ 40、无复杂疑问）→ medium（11-30 降本提速）；
    - 常规业务 → medium（环境变量 > agents/reply.md effort > EFFORT）。"""
    from . import agents
    text = " ".join(m.get("text") or "" for m in item.get("new") or []).strip()
    if DEEP_WORDS.search(text):
        return os.environ.get("ODO_CODEX_DEEP_EFFORT") or agents.setting("reply", "deep_effort") or DEEP_EFFORT
    if item.get("reason") in ("answers", "general") and len(text) <= 40 and "？" not in text and "?" not in text:
        return os.environ.get("ODO_CODEX_LIGHT_EFFORT") or LIGHT_EFFORT
    return os.environ.get("ODO_CODEX_EFFORT") or agents.setting("reply", "effort") or EFFORT


# 长对话换新（主人 11-27；11-30 从 100K 调到 160K 配合手册拆瘦：避免 1-2 轮就强切 --续 丢掉多轮缓存）。
ROTATE_TOKENS = int(os.environ.get("ODO_CODEX_ROTATE_TOKENS") or 160000)


def _today():
    return datetime.datetime.now(_BJ).strftime("%m-%d")


def fresh_session(session, name):
    """返回 (这轮续接的对话, 新开时用的名字)"""
    if not session:
        return None, name
    with _lock:
        m = (load_state().get("thread_meta") or {}).get(session) or {}
    if m.get("day") != _today():
        return None, f"{name}--{_today()}"
    if (m.get("ctx") or 0) > ROTATE_TOKENS:
        return None, _continued(name)
    return session, name


def _note_thread(thread, resumed, model=None, voice_rev=None):
    from . import codexapp
    if not thread:
        return
    with _lock:
        st = load_state()
        meta = st.setdefault("thread_meta", {})
        m = meta.get(thread) or {}
        meta[thread] = {"day": m.get("day") if resumed and m.get("day") else _today(), "ctx": codexapp.LAST_CONTEXT.get(thread, m.get("ctx")),
                        "model": model or m.get("model"), "voice": voice_rev or m.get("voice")}
        if len(meta) > 400:  # 只留最近的
            for k in sorted(meta, key=lambda k: meta[k].get("day") or "")[:len(meta) - 400]:
                meta.pop(k, None)
        save_state(st)


def thread_model(thread):
    """这条对话上一轮用的模型：接着同一条对话追问要跟它一样，换模型缓存就全废，十来万 token 重新算钱"""
    with _lock:
        return ((load_state().get("thread_meta") or {}).get(thread) or {}).get("model")


# ---- 每一轮记到服务端（runs.py，主人 11-27 参考 Managed Agents 的 Session / Event）----
def _kind_subject(name):
    parts = str(name or "").split("--")
    return (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else "")


_rev_cache = {"at": 0, "rev": None}


def agent_rev():
    """这轮用的 Odo 仓库版本：说得清是哪版 Odo 回的"""
    if time.time() - _rev_cache["at"] > 60:
        try:
            r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10)
            _rev_cache["rev"] = r.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            pass
        _rev_cache["at"] = time.time()
    return _rev_cache["rev"]


def _stop(code):
    from .codexapp import BUSY
    return {0: ("done", "end_turn"), 124: ("timeout", "timeout"), 2: ("failed", "resume_failed"), BUSY: ("busy", "busy")}.get(code, ("failed", "failed"))


def _run_record(*args):
    try:
        r = odo("run", *[str(a) for a in args], timeout=30)
        if r.returncode:
            log(f"记运行失败：{r.stderr.strip()[:160]}")
    except Exception as e:  # 记不上不影响回人
        log(f"记运行失败：{e}")


def _opt_int(val):
    try:
        n = int(val)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _parse_models(val):
    return tuple(m.strip() for m in re.split(r"[,，\s]+", val or "") if m.strip())


def run_codex(prompt, session=None, dry=False, timeout=RUN_TIMEOUT, tag="run", name=None, effort=None, meta=None, model=None, images=None):
    from . import agents, codexapp, policy, runs
    kind, subject = _kind_subject(name)
    agent = policy.agent_for(kind)
    effort = effort or agents.setting(agent, "effort") or EFFORT  # 档位：调用方给的 > agents/<类型>.md > 默认
    model = model or agents.setting(agent, "model") or MODEL
    start_model = pick_model(model)
    context_window = _opt_int(agents.setting(agent, "context_window") or os.environ.get("ODO_CODEX_CONTEXT_WINDOW"))
    auto_compact = _opt_int(agents.setting(agent, "auto_compact_token_limit") or os.environ.get("ODO_CODEX_AUTO_COMPACT_TOKEN_LIMIT"))
    meta = meta or {}
    trigger = meta.get("trigger") or tag.split("-")[0]
    run_id = f"r_{datetime.datetime.now(_BJ):%m%d%H%M%S}_{os.urandom(3).hex()}"
    if not dry:
        _run_record("start", run_id, "--kind", kind, "--agent", agent, "--subject", subject, "--thread-name", name or "",
                    "--executor", "codex", "--model", start_model, "--effort", effort, "--agent-rev", agent_rev() or "", "--trigger", trigger,
                    "--chat-id", meta.get("chat_id") or "", "--message-id", meta.get("message_id") or "",
                    "--executor-thread", session or "", *(["--resumed"] if session else []),
                    *(["--todo-ids", meta["todo_ids"]] if meta.get("todo_ids") else []))
        _inflight_set(run_id, name=name or "", kind=kind, trigger=trigger, chat_id=meta.get("chat_id") or "",
                      message_id=meta.get("message_id") or "", subject=meta.get("subject") or "", todo_ids=meta.get("todo_ids"), effort=effort,
                      thread=session or "", started=int(time.time()))
    used = {}
    if kind != "测试":
        prompt += "\n" + runs.STATE_NUDGE
    voice_rev = doc_rev(VOICE_DOC)
    prompt = "\n".join([*voice_lines(session), prompt])
    try:
        code, thread, final = _run_codex(prompt, session, dry, timeout, tag, name, effort, extra_env={"ODO_RUN": run_id, "ODO_AGENT": agent, **({"ODO_NIGHT": "1"} if meta.get("night") else {}),
                                                    **({"ODO_SUBJECT": meta["subject"]} if meta.get("subject") else {})},
                                         model=model, used=used, context_window=context_window, auto_compact_token_limit=auto_compact, images=images,
                                         on_thread=None if dry else (lambda t: _inflight_set(run_id, thread=t)))
    except Exception:
        _inflight_drop(run_id)  # 出错不算被打断：进程还在，别等下次启动再接
        raise
    resumed = bool(session) and thread == session
    _note_thread(thread, resumed=resumed, model=used.get("model"),
                 voice_rev=voice_rev if not (resumed and code) else None)  # 续接那轮没跑成：不算看过，下一轮再贴
    if not dry:
        from . import codexhealth
        status, stop = _stop(code)
        u = dict(codexapp.LAST_RUN.get(thread) or {})
        if thread and (not u.get("served_model") or not u.get("usage_reasoning")):
            try:
                rm = codexhealth.read_rollout_meta(thread)
                if rm.get("served_model") and not u.get("served_model"):
                    u["served_model"] = rm["served_model"]
                if rm.get("usage_reasoning") and not u.get("usage_reasoning"):
                    u["usage_reasoning"] = rm["usage_reasoning"]
            except Exception:
                pass
        line = _result_line(final)
        outcome = runs.outcome_of(line) if not code else "unknown"
        if stop == "end_turn" and outcome in ("needs_confirm", "waiting"):
            stop = "requires_action"
        actual_model = used.get("model") or model
        extra_run = []
        for k in ("usage_in", "usage_cached", "usage_out", "usage_reasoning", "stream_chunks", "requests", "shell_calls", "shell_failed"):
            extra_run += ["--" + k.replace("_", "-"), u.get(k) or 0]
        if u.get("ttft_ms") is not None:
            extra_run += ["--ttft-ms", int(u["ttft_ms"])]
        if u.get("served_model"):
            extra_run += ["--served-model", str(u["served_model"])]
        _run_record("end", run_id, "--status", status, "--stop-reason", stop, "--code", code, "--executor-thread", thread or "",
                    "--model", actual_model, "--result", line, "--outcome", outcome,
                    "--final", (final or "")[-2000:], "--ctx-tokens", codexapp.LAST_CONTEXT.get(thread) or 0,
                    *extra_run)
        _inflight_drop(run_id)
        _note_passive_health(actual_model, u.get("served_model"), effort, u)
    return code, thread, final


def _fallback_chain(primary):
    """按优先级返回备用模型列表（去重、排除当前主模型）。
    轻量角色以非主模型启动（如 gpt-6.2-sol）时，第一兜底切回主模型 MODEL（gpt-6.3-astra），再依次降级。"""
    raw = (MODEL, *FALLBACK_MODELS) if primary != MODEL and FALLBACK_MODELS else FALLBACK_MODELS
    out = []
    for m in raw:
        if m and m != primary and m not in out:
            out.append(m)
    return out


def _run_codex(prompt, session=None, dry=False, timeout=RUN_TIMEOUT, tag="run", name=None, effort=None, extra_env=None, model=None, used=None,
               context_window=None, auto_compact_token_limit=None, sandbox=None, allow_fallback=True, images=None, on_thread=None):
    """返回 (退出码, thread_id, 最后一条回复)。走 Codex 应用接口（codexapp.py），对话存在 Odo 自己的 Codex 目录（codexhome.py）；
    模型和思考强度钉在这里，不跟 ~/.codex/config.toml 走（代回用哪个模型、多高的思考强度，由这里和 agents/*.md 定）"""
    from . import codexapp, codexhome
    env = dict(_env(dry), CODEX_HOME=codexhome.HOME, **(extra_env or {}))
    requested = model or MODEL
    turn_kw = {"sandbox": sandbox} if sandbox else {}
    first_kw = {"images": images} if images else {}  # 图只跟第一遍的提示一起给；模型忙接着原对话跑时它已经看过了
    if context_window:
        turn_kw["context_window"] = context_window
    if auto_compact_token_limit:
        turn_kw["auto_compact_token_limit"] = auto_compact_token_limit
    if on_thread:
        turn_kw["on_thread"] = on_thread
    if allow_fallback:
        chain = [requested, *_fallback_chain(requested)]
        fresh = [m for m in chain if not model_cooling(m)]
        order = fresh if fresh else chain  # 全在冷却时照原顺序试，避免死锁
        if order[0] != requested:
            left = model_cool_left(requested)
            log(f"{requested} 限流冷却中（剩 {left}s），直接用 {order[0]}")
    else:
        order = [requested]
    cur = order[0]
    if used is not None:
        used["model"] = cur
    def on_drop(wait, n):
        log(f"{cur} 连接断了（{tag}，第 {n} 次），{wait} 秒后用原模型接着跑")

    code, thread, final, net = codexapp.run_turn_steady(prompt, CODEX, env, ROOT, resume=BUSY_RESUME, on_drop=on_drop,
                                                        thread_id=session, name=None if session else name,  # 续接不改名（「续」那条要保住名字）
                                                        model=cur, effort=effort or EFFORT, timeout=timeout, developer=voice(), **turn_kw, **first_kw)
    if net:  # 断网换哪个模型都一样连不上：不停用模型、不停在办，这件过几分钟再接（主人 12-21）
        net_hit(tag)
        return code, thread, final
    if code != codexapp.BUSY:
        if code == 0:
            model_busy_clear(cur)
        return _busy_mark(code, tag, final), thread, final
    model_busy_hit(cur)
    # 模型忙（跑到一半报 at capacity）：按优先级依次换备用模型马上再跑。已经开了对话就接着那条，
    # 它看得到自己做过什么，不会重发；还没开出对话就原样重跑
    for fb in order[1:]:
        log(f"{cur} 忙（{final[-120:].strip()}），换 {fb} 再跑")
        if used is not None:
            used["model"] = fb
        cur = fb
        if thread:
            code, thread, final, net = codexapp.run_turn_steady(BUSY_RESUME, CODEX, env, ROOT, resume=BUSY_RESUME, on_drop=on_drop,
                                                                thread_id=thread, model=fb, effort=effort or EFFORT, timeout=timeout,
                                                                developer=voice(), **turn_kw)
        else:
            code, thread, final, net = codexapp.run_turn_steady(prompt, CODEX, env, ROOT, resume=BUSY_RESUME, on_drop=on_drop,
                                                                name=name, model=fb, effort=effort or EFFORT, timeout=timeout,
                                                                developer=voice(), **turn_kw, **first_kw)
        if net:
            net_hit(tag)
            return code, thread, final
        if code != codexapp.BUSY:
            if code == 0:
                model_busy_clear(cur)
            break
        model_busy_hit(cur)
    return _busy_mark(code, tag, final), thread, final


# 主模型忙先切 sol（便宜），再切上一代 astra（每 token 额度约是 sol 的 3–8 倍，放后面），最后 6.1 sol
DEFAULT_FALLBACK_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol")
if "ODO_CODEX_FALLBACK_MODELS" in os.environ:
    FALLBACK_MODELS = _parse_models(os.environ.get("ODO_CODEX_FALLBACK_MODELS"))
elif "ODO_CODEX_FALLBACK_MODEL" in os.environ:
    FALLBACK_MODELS = _parse_models(os.environ.get("ODO_CODEX_FALLBACK_MODEL"))
else:
    FALLBACK_MODELS = DEFAULT_FALLBACK_MODELS
FALLBACK_MODEL = FALLBACK_MODELS[0] if FALLBACK_MODELS else ""
BUSY_RESUME = ("上一轮跑到一半被打断了（模型忙或一时连不上），没跑完。接着把这件事办完：先看这段对话里你已经做了什么，"
               "已经发出去的消息别重发，没做完的接着做，最后照常写结果行。")
FAIL_RETRY_MIN = 3   # 那轮跑失败（私聊、群里都算），这么多分钟后再接一次
BUSY_RETRY_MIN = (5, 15)  # 候选模型都忙：这么多分钟后再试，试完还不行才告诉主人
PREP_RETRY_MIN = (1, 5)  # 还没开跑就出错（取背景、认领超时）：这么多分钟后再接


# ---- 单模型短冷却 + 全部模型限流冷却 ----
# 实测：主模型撞上 10 分钟窗口 429 后，若不记单模型冷却，每条新活都会先硬撞 429 白等 60s 再切 sol（既慢又像脚本风控）。
# 撞上 BUSY 后给这个模型记 MODEL_BUSY_COOL_SECS（默认 6 分钟）冷却，期间新活直接起下一个没冷却的备用模型。
MODEL_BUSY_COOL_SECS = int(os.environ.get("ODO_MODEL_BUSY_COOL_SECS") or 6 * 60)
_model_cool = {}  # model -> until_timestamp

# 全部候选模型都限流：在办和定时任务先停一阵，不逐条报错（主人 11-27 截图：16:31–16:36 连收 5 条「没跑成 429」）
# 限流是暂时的，一件件接着跑只会接着撞 429、每件私聊主人一次。撞上就冷却几分钟（在办、定时任务不取新的，
# 撞上的那件几分钟后再跟、定时任务不记已跑），连着限流半小时才私聊主人一次，恢复后再说一声。私聊照旧按 BUSY_RETRY_MIN 重试。
BUSY_COOL_MIN = (5, 15)
BUSY_TELL_AFTER = 30 * 60
_busy_lock = threading.Lock()
_busy = {"until": 0.0, "since": None, "told": False, "limit": False}


def _usage_limit(final):
    """额度用完的报错原文（「You've hit your usage limit. Try again at …」），不是就返回空"""
    from . import codexapp
    for line in reversed((final or "").splitlines()):
        if codexapp.USAGE_LIMIT_RE.search(line):
            m = re.search(r"usage limit[^)）\n]*", line, re.I)
            return m.group(0).strip() if m else "usage limit"
    return ""


def model_busy_hit(model, secs=None, now=None):
    if not model:
        return
    secs = MODEL_BUSY_COOL_SECS if secs is None else secs
    if secs <= 0:
        return
    now = time.time() if now is None else now
    with _busy_lock:
        _model_cool[model] = max(_model_cool.get(model, 0.0), now + secs)


def model_cooling(model, now=None):
    if not model:
        return False
    now = time.time() if now is None else now
    with _busy_lock:
        until = _model_cool.get(model, 0.0)
        if until and now >= until:
            _model_cool.pop(model, None)
            return False
        return now < until


def model_cool_left(model, now=None):
    now = time.time() if now is None else now
    with _busy_lock:
        return max(0, int(_model_cool.get(model, 0.0) - now))


def model_busy_clear(model):
    if not model:
        return
    with _busy_lock:
        _model_cool.pop(model, None)


def pick_model(primary, now=None):
    primary = primary or MODEL
    if not model_cooling(primary, now):
        return primary
    for m in _fallback_chain(primary):
        if not model_cooling(m, now):
            return m
    return primary


def _busy_mark(code, tag="", final=""):
    from . import codexapp
    if code == codexapp.BUSY:
        busy_hit(tag, limit=_usage_limit(final))
    elif code == 0:
        busy_ok()
    return code


def busy_hit(tag="", now=None, limit=""):
    """limit：额度用完的报错原文。额度用完不会几分钟自己好，马上告诉主人一次，不等半小时"""
    now = now or time.time()
    mins = random.randint(*BUSY_COOL_MIN)
    with _busy_lock:
        if _busy["since"] is None:
            _busy["since"] = now
        if limit:
            _busy["limit"] = True
        _busy["until"] = max(_busy["until"], now + mins * 60)
        since = _busy["since"]
        tell = not _busy["told"] and (bool(limit) or now - since >= BUSY_TELL_AFTER)
        if tell:
            _busy["told"] = True
    log(f"{'额度用完' if limit else '模型限流'}（{tag}），{mins} 分钟内在办和定时任务先不跑")
    if tell and limit:
        tell_owner(f"Codex 额度用完了（{limit}）。在办、定时任务和私聊先停着，每隔几分钟试一次，能跑了自动接着办，"
                   "期间不再一件件报错。", flow="codex.busy")
    elif tell:
        at = datetime.datetime.fromtimestamp(since, _BJ).strftime("%H:%M")
        tell_owner(f"Codex 的候选模型从北京时间 {at} 起一直限流或连不上，在办和定时任务先停着，好了自动接着跑；"
                   "私聊照常排队重试，20 分钟没人认领服务端会提醒你。", flow="codex.busy")


def net_hit(tag="", now=None):
    """断网重试完还不行：不停在办和定时任务，只记从什么时候起连不上，满半小时私聊主人一次（恢复由 busy_ok 说）"""
    now = now or time.time()
    with _busy_lock:
        if _busy["since"] is None:
            _busy["since"] = now
        since = _busy["since"]
        tell = not _busy["told"] and now - since >= BUSY_TELL_AFTER
        if tell:
            _busy["told"] = True
    log(f"连不上模型（{tag}），重试了几分钟还不行，这件过一会儿再接，别的照跑")
    if tell:
        at = datetime.datetime.fromtimestamp(since, _BJ).strftime("%H:%M")
        tell_owner(f"代回从北京时间 {at} 起一直连不上模型，是这台 Mac 的网络断断续续，不是限流。"
                   "手上的事隔几分钟接着试，网络好了自动跑。", flow="codex.busy")


def busy_ok():
    with _busy_lock:
        told = _busy["told"]
        if _busy["since"] is None:
            return
        _busy.update(until=0.0, since=None, told=False, limit=False)
    if told:
        tell_owner("Codex 的模型恢复了，在办和定时任务接着跑。", flow="codex.busy")


def busy_limited():
    """额度用完、还没恢复"""
    return _busy["limit"]


def busy_cooling(now=None):
    return (now or time.time()) < _busy["until"]


def busy_wait_min(now=None):
    """撞上限流的那件几分钟后再跟：冷却剩下的时间再多 1 分钟"""
    left = _busy["until"] - (now or time.time())
    return max(BUSY_COOL_MIN[0], int(left // 60) + 1)


def voice():
    """codex/tone.md：Odo 语气的核心几条，作为开发者指令每一轮都带上
    （规则写在手册里要它自己去读，它读了也照样写成报告）。带教改这份文件，下一轮就生效（续接的对话靠 voice_lines 补改动）"""
    try:
        with open(os.path.join(ROOT, VOICE_DOC), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _voice_rev_on(day):
    """北京时间 day（MM-DD）零点那版语气的版本：没记过版本的对话，按它开的那天算，多贴一点不要紧。拿不到返回 None"""
    now = datetime.datetime.now(_BJ)
    try:
        at = datetime.datetime.strptime(f"{now.year}-{day}", "%Y-%m-%d").replace(tzinfo=_BJ)
        if at > now:  # 跨年：12-31 开的对话 1 月接着聊
            at = at.replace(year=now.year - 1)
        c = subprocess.run(["git", "log", "-1", "--format=%H", f"--before={at.isoformat()}", "--", VOICE_DOC],
                           cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        r = subprocess.run(["git", "show", f"{c}:{VOICE_DOC}"], cwd=ROOT, capture_output=True, text=True, timeout=10) if c else None
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    return _doc_snapshot(r.stdout) if r and r.returncode == 0 and r.stdout else None


def voice_lines(session):
    """续接的对话里，开发者指令只在开头那次进上下文，中途改的语气到不了（改了语气，当天续接的对话还照旧的说）。
    改过就把改动贴进这一轮；没改不占字。返回提示行"""
    cur = doc_rev(VOICE_DOC)
    if not session or not cur:
        return []
    with _lock:
        m = (load_state().get("thread_meta") or {}).get(session) or {}
    prev = m.get("voice") or _voice_rev_on(m.get("day"))
    if prev == cur:
        return []
    return ["开发者指令里的语气改过了，跟前面那份、跟你在这段对话里以前的说法不一样的，都以这次的为准。", *doc_delta(VOICE_DOC, prev), ""]


def _result(final):
    m = re.search(r"结果[:：]\s*(已回复|已收尾|交给主人|不用回)", final or "")
    return m.group(1) if m else None


def _result_line(final):
    """最后一行「结果：…」原样（含在办的「还在等 …」、转交的「已转告」），给运行记录用"""
    m = None
    for m in re.finditer(r"结果[:：]\s*([^\n]+)", final or ""):
        pass
    return m.group(1).strip()[:120] if m else ""


# ---- 被「对方又说了」拦下的回答，一轮收尾时还没发：续同一条对话补发一次 ----
# 防的是：正在发的时候赶上对方又来了新消息被拦，Codex 没照提示再发就收工，对方等了很久才收到。
RESEND_NUDGE = ("你这一轮被「对方又说了」拦下的话还没发出去，他还在等：\n{drafts}\n"
                "新消息（或他改过的那条）你已经看过了。现在把还没回他的合成一条发出去（照常写思考卡、带 --reply-to）；替他找别人的那条照样发出去；"
                "已经在别的消息里说过、真不用再发的，就不发、写明为什么。最后一行照旧写「结果：…」。")


def _resend_blocked(item, cid, since, thread, name, final):
    r = odo("run", "unsent", "--chat-id", cid, "--since", str(since))
    try:
        left = json.loads(r.stdout or "[]") if not r.returncode else []
    except ValueError:
        left = []
    if not isinstance(left, list) or not left:
        return 0, final
    text = RESEND_NUDGE.format(drafts="\n".join(
        "- " + ("" if x.get("target") in (cid, item.get("open_id")) else f"替他找别人（{x.get('target')}）的：")
        + f"「{_plain_send(x.get('content'))[:200]}」" for x in left[-3:]))
    log(f"{item['name']} 有 {len(left)} 条被拦下没发，续对话补发")
    code, _, final2 = run_codex(text, thread, tag=f"resend-{cid[-6:]}", name=name,
                                effort=effort_for(item), meta={"chat_id": cid, "message_id": item["last_message_id"],
                                                               "trigger": "resend_blocked", "subject": item.get("open_id")})
    return code, final2 or final


def _plain_send(content):
    """sends.content 是飞书消息 JSON：取出文字给它认"""
    try:
        d = json.loads(content or "")
    except ValueError:
        return content or ""
    if isinstance(d, dict) and isinstance(d.get("text"), str):
        return d["text"]
    return json.dumps(d, ensure_ascii=False)


# ---- 跑完核实：私聊里他这条到底接住没有----
# 以前一轮跑完没出错就记成处理过，写「不用回」「已收尾」都一样，之后补发、兜底都不再看这条。
# 例子：数都查到了，替他去问别人那条被拦下，就写「不用回｜…尚未回复他」收工。回放过几百轮私聊，这样没接住的占百分之二三。
# 现在不听它怎么说，看做了什么（pending.reply_closed）：没跟他说过话、没贴表情、也没从这条建在办，
# 或者它自己写了还没回他，就续同一条对话补一次；补完还是这样，告诉主人。
UNANSWERED_NUDGE = ("你这一轮最后写的是「{line}」。可他 {at} 这条「{text}」到现在还没收到你任何回应：没跟他说过话、没贴表情，也没从这条建在办。\n"
                    "被拦下不等于不用回：只有拦下的提示写着另一个会话在回他，或列出来的那几句确实答了他这条，那件才归别人；说的是别的事，同样的命令再发一次就放行。\n"
                    "现在接着办：已经查到的先告诉他（第一句就是结论）；还差的说清在等谁、大概什么时候有准话，再用 `python3 -m odo todo add` 记下；"
                    "查不了的（没权限、系统没接）直说查不了、该找谁。他只是说「好的」「收到」这类不用回话的，贴个表情收尾（ack / react）。"
                    "最后一行照旧写「结果：…」，这次不能写「不用回」。")
# 东西找好了、发送被误拦，建了在办就收工：对方那边看着就是没人理，要补发
TODO_ONLY_NUDGE = ("你这一轮最后写的是「{line}」。他 {at} 这条「{text}」你只建了在办，没跟他说过一句话、也没贴表情，他那边看着就是没人理。\n"
                   "现在告诉他：已经查到的、能给的先给（第一句就是结论）；还差的说清在等谁、大概什么时候有准话。在办已经有了，别再建一条。"
                   "发送被拦过的，看列出来的那几句是不是在答他这条，说的是别的事就同样的命令再发一次。只是「好的」「收到」这类不用回话的，贴个表情（ack / react）。"
                   "最后一行照旧写「结果：…」，这次不能写「不用回」。")
ADMIT_NUDGE = ("你这一轮最后写的是「{line}」：里面有件事你自己说还没回他。他这几条是：\n{texts}\n"
               "还没回的那件现在回他：查到的先说，查不了的（没权限、系统没接）直说查不了、该找谁；还差的说清在等谁，再 `todo add` 记下。"
               "已经回过的别重复。最后一行照旧写「结果：…」，这次不能写「不用回」。")
_ADMIT = re.compile(r"(尚未|还没|没有?|未)(回复|答复)")


def _closed(cid, mid):
    """pending.reply_closed：send / emoji / react / todo / missing；没接住 None；查不了（服务端没这个命令、超时）当接住了，不拦"""
    r = odo("reply-closed", "--chat", cid, "--message", mid)
    if r.returncode:
        return "unknown"
    try:
        return json.loads(r.stdout or "{}").get("by")
    except (ValueError, AttributeError):
        return "unknown"


def _admits(final):
    """它自己写了没回他：只认「不用回 / 已收尾」（写「已回复」的那句「还没回复」多半在说别人）"""
    return _result(final) in ("不用回", "已收尾") and bool(_ADMIT.search(_result_line(final)))


def _close_check(item, cid, mid, thread, name, final):
    if _result(final) == "交给主人":
        return 0, final
    by = _closed(cid, mid)
    admits = _admits(final)
    if by and by != "todo" and not admits:
        return 0, final
    texts = [x for x in (item.get("new") or []) if x.get("text")][-4:]
    line = _result_line(final) or "（没写结果行）"
    if by and admits:
        nudge = ADMIT_NUDGE.format(line=line, texts="\n".join(f"- {x.get('at', '')[6:11]}「{x['text'][:200]}」" for x in texts))
    else:
        last = texts[-1] if texts else {}
        nudge = (TODO_ONLY_NUDGE if by == "todo" else UNANSWERED_NUDGE).format(line=line, at=(item.get("last_at") or "")[6:11], text=(last.get("text") or "")[:300])
    log(f"{item['name']} 这条{'它自己写了还没回' if admits and by else '只建了在办没说话' if by else '没接住'}（{line[:60]}），续对话补回")
    code, _, final2 = run_codex(nudge, thread, tag=f"unanswered-{cid[-6:]}", name=name, effort=effort_for(item),
                                meta={"chat_id": cid, "message_id": mid, "trigger": "unanswered", "subject": item.get("open_id")})
    final = final2 or final
    if code:
        return code, final  # 补的这轮出错：照出错的老办法报
    by2 = _closed(cid, mid)
    if by2 in (None, "todo") or _admits(final):
        log(f"{item['name']} 补了一轮还是没回上，告诉主人")
        tell_owner(f"Codex 补了一轮还是没回上 **{item['name']}** 北京时间 {(item.get('last_at') or '')[6:11]} 那条"
                   f"「{((texts[-1] if texts else {}).get('text') or '')[:80]}」：{_result_line(final)[:200]}", flow="codex.unanswered")
    return code, final


# ---- 跑满时间被掐断：续同一条对话把剩下的办完 ----
# 防的是：先回了一部分、说「剩下的我还在核对」，接着被掐断。对方已经收到过回复，待回里不再列他，也没建在办，剩下那段就没人接。
CONTINUE_TIMEOUT = 10 * 60  # 加上前一轮 RUN_TIMEOUT，正好不超过 CHAT_WAIT_MAX
CONTINUE_NUDGE = ("你上一轮跑满 {mins} 分钟被掐断了，这件事还没收尾。{said}\n"
                  "接着把剩下的办完：已经发出去的别重发，写操作先读回看做到哪一步，别重做。上一轮卡住的那个办法别原样再跑，换个范围更小、更快的。\n"
                  "这次最多 {left} 分钟。说过「还在核对 / 稍后告诉你」的要给他结果；这次还办不完，就用 `python3 -m odo todo add` 建在办写清还差什么、"
                  "下次什么时候看，别留着没人接。最后一行照旧写「结果：…」。")


def _said_since(cid, mid, since):
    r = odo("picked-up", "--chat", cid, "--message", mid, "--since", str(int(since)))
    try:
        return json.loads(r.stdout or "{}").get("sent") or None
    except (ValueError, AttributeError, TypeError):
        return None


def _continue_timeout(item, cid, mid, since, thread, name, final):
    if _DRAIN.is_set():  # 正等着重启：不再多占 10 分钟，留给 check_timeouts
        return 124, final
    said = _said_since(cid, mid, since)
    log(f"{item['name']} 跑满 {RUN_TIMEOUT // 60} 分钟没办完，续对话接着办")
    odo("thinking", "stop", mid)  # 原来的认领快到期了，重新认领一段
    r = odo("thinking", "start", mid, "--silent", "--timeout", str(CONTINUE_TIMEOUT + 60), "--flow", "codex.reply")
    if r.returncode == 3:
        log(f"{item['name']} {mid} 别的会话接了，不续")
        return 124, final
    prompt = CONTINUE_NUDGE.format(mins=RUN_TIMEOUT // 60, left=CONTINUE_TIMEOUT // 60,
                                   said=f"这一轮里你最后跟他说的是「{said[:300]}」。" if said else "这一轮你还没回过他。")
    code, _, final2 = run_codex(prompt, thread, timeout=CONTINUE_TIMEOUT, tag=f"continue-{cid[-6:]}", name=name, effort=effort_for(item),
                                meta={"chat_id": cid, "message_id": mid, "trigger": "timeout_continue", "subject": item.get("open_id")})
    # 没接上（模型忙、出错）也算没办完：已经可能对人说过话，不能当成没跑过整条重来
    return (0 if code == 0 else 124), final2 or final


# ---- 处理一个待回的私聊 ----
def handle(item, dry=False):
    cid, mid = item["chat_id"], item["last_message_id"]
    t0 = time.time()
    r = odo("thinking", "start", mid, "--silent", "--timeout", str(RUN_TIMEOUT + 60),
            "--flow", "codex.discover" if item.get("reason") == "discover" else "codex.reply")  # 只认领不挂表情（主人 11-24 减少 AI 感）
    if r.returncode == 3:
        log(f"{item['name']} {mid} 别的会话已认领，跳过")
        return {"claimed_by_other": True}
    if r.returncode:
        log(f"挂 Typing 失败（照样回）：{r.stderr.strip()[:200]}")
    else:
        item["_claimed"] = True
    with _lock:
        st = load_state()
        prev = st["chats"].get(cid) or {}
    # 一人一条长期对话（11-24 改，原来按天分）；codex exec 建的那种（没有 via）应用里看不到，不续接
    session = prev.get("session") if prev.get("via") == "app" else None
    name = thread_name(_thread_kind(item), item["name"])
    parallel = bool(item.get("_parallel_with"))
    p2 = {}
    if parallel:  # 群里第二包：长期那条对话正被前一包占着，用这个群自己的并行对话（主人 12-02）
        p2 = (st.get("chats_parallel") or {}).get(cid) or {}
        session, name = p2.get("session"), name + "--并行"
    session, name = fresh_session(session, name)
    job = item.get("reflect_job") or REFLECT_JOB
    if item.get("reason") == "reflect":  # 主人回复盘：接着那个任务的对话，它知道自己提了什么
        session, name = (st.get("job_threads") or {}).get(job), thread_name("定时", job)
    elif item.get("reason") == "owner_followup":  # 主人回 Codex 发给他的那条：接回发那条的那一轮对话
        session, why_new = owner_thread(item.get("replied") or {})
        name = thread_name("回复", "主人")
        if why_new:
            log(f"主人回的那条不续接原对话：{why_new}")
    log(f"→ {item['name']} {mid}（{item['reason']}，{'续接 ' + session if session else '新对话'}）")
    base = p2 if parallel else prev  # 并行那包比的是它自己那条对话上一轮读的版本
    same = bool(session) and session == base.get("session")
    item["_handbook_prev"] = base.get("handbook") if same else None
    item["_docs_prev"] = (base.get("docs") or {}) if same else {}  # group-chat.md、系统手册：上一轮读的是哪版
    item["_abilities_prev"] = base.get("abilities") if same else None
    rev = handbook_rev()
    # 上一轮按哪个系统的提示办的：这次换了，提示里让它先读新那本手册（hint_lines），对话照续、不再整段重给
    item["_prev_system"] = prev.get("system", item.get("route")) or None
    if item.get("reason") not in ("reflect", "discover"):  # 私聊、群里叫到、主人回它：对方发的图一起给它看
        item["_images"] = fetch_images(item)
    images = (item.get("_images") or ([], []))[0]
    prompt = build_prompt(item, dry, resumed=bool(session))
    item["_codex_started"] = True  # 从这里起可能已经对人说过话，出错不能自动重来（_handle_safe）
    code, thread, final = run_codex(prompt, session, dry, tag=f"reply-{cid[-6:]}", name=name, effort=effort_for(item), meta={"chat_id": cid, "message_id": mid, "trigger": f"message:{item.get('reason') or ''}", "subject": item.get("open_id")}, images=images)
    if code == 2 and session:  # 接不上长期对话：你在 Codex 应用里点开过它，应用会一直占着到重开。还什么都没跑，另开一条「续」
        log(f"{session} 被 Codex 应用占着，另开续写：{final[:100]}")
        item["_codex_started"] = False
        item["_docs_prev"], item["_abilities_prev"], item["_handbook_prev"] = {}, None, None  # 全新的一条，上一条读过的不算
        prompt = build_prompt(item, dry)
        item["_codex_started"] = True
        code, thread, final = run_codex(prompt, None, dry, tag=f"reply-{cid[-6:]}", name=_continued(name), effort=effort_for(item), meta={"chat_id": cid, "message_id": mid, "trigger": f"message:{item.get('reason') or ''}", "subject": item.get("open_id")}, images=images)
    if code == 124 and thread and not dry and item.get("reason") not in ("discover", "reflect", "owner_followup"):
        code, final = _continue_timeout(item, cid, mid, t0, thread, name, final)
    if code == 0 and thread and not dry and item.get("reason") not in ("group", "discover", "reflect", "owner_followup"):
        code, final = _resend_blocked(item, cid, int(t0), thread, name, final)
    if code == 0 and thread and not dry and item.get("reason") not in ("group", "discover", "reflect", "owner_followup"):
        code, final = _close_check(item, cid, mid, thread, name, final)
    from .codexapp import BUSY
    # 群里认领过就算看过：没跑成的要记下原因，服务端才会再列出来（grouppending.UNSEEN）
    in_group = item.get("reason") in ("group", "discover")
    why = ("busy" if code == BUSY else "failed" if code not in (0, 124) else None) if in_group else None
    odo("thinking", "stop", mid, *(["--stop-reason", why] if why else []))
    failed = code not in (0, 124, BUSY) and item.get("reason") != "reflect"
    res = _result(final)
    secs = int(time.time() - t0)
    retry_in = None
    with _lock:
        st = load_state()
        if thread and item.get("reason") == "reflect":
            st.setdefault("job_threads", {})[job] = thread
        elif thread and parallel:
            st.setdefault("chats_parallel", {})[cid] = {"session": thread, "at": time.time(), "name": item["name"],
                                                        "docs": item.get("_docs_cur") if not code else None}
        elif thread and item.get("reason") != "owner_followup":  # 主人这边每次按回的那条找对话，不记成一人一条
            st["chats"][cid] = {"session": thread, "at": time.time(), "name": item["name"], "via": "app",
                                "system": item.get("system"), "handbook": rev if not code else None,  # 这一轮读的是哪版手册，下一轮只给改动
                                "docs": item.get("_docs_cur") if not code else None,
                                "abilities": item.get("_abilities_cur") if not code else None}
        retries = st.setdefault("retry", {})
        n = (retries.get(mid) or {}).get("n", 0)
        if code == BUSY and not dry and (n < len(BUSY_RETRY_MIN) or busy_limited()):  # 两个模型都忙：先不算处理过，过几分钟主循环再接（会续接同一条对话）
            retry_in = BUSY_RETRY_MIN[n] if n < len(BUSY_RETRY_MIN) else busy_wait_min()  # 额度用完：一直排着等恢复，不逐条报
            retries[mid] = {"n": n + 1, "after": time.time() + retry_in * 60}
        elif failed and not dry and n < 1:  # 跑失败的再接一次（续接同一条对话），还不行才告诉主人。私聊也一样（Codex 令牌刷新那一下报错，那条不能就没人回了）
            retry_in = FAIL_RETRY_MIN
            retries[mid] = {"n": n + 1, "after": time.time() + retry_in * 60}
        else:
            retries.pop(mid, None)
            st["handled"][mid] = time.time()
        save_state(st)
    record({"kind": "reply", "chat_id": cid, "name": item["name"], "message_id": mid, "session": thread, "secs": secs,
            "code": code, "result": res, "dry": dry, "said": _said_now(item), "final": final[-1500:]})
    log(f"← {item['name']} {secs}s code={code} {res or '（没写结果行）'}")
    if not dry and not code and thread:
        discover_followup(item, thread, int(t0))
    if not dry:
        commit_notes(f"回 {item['name']} 之后")
    if dry:
        tell_owner(f"**Codex 试跑草稿**（没发给 {item['name']}，用时 {secs} 秒）\n\n{final[-1800:]}", flow="codex.reply_dry")
    elif retry_in:
        log(f"{'没跑成' if failed else '模型都忙'}，{retry_in} 分钟后再接 {item['name']} 这条")
    elif code == 124:  # 续了一次还没办完：可能记了在办、到点自己接上，先不报；TIMEOUT_TELL_AFTER 后还没接上才报（check_timeouts）
        said = _said_since(cid, mid, t0)
        with _lock:
            st = load_state()
            st.setdefault("timeouts", {})[mid] = {"chat_id": cid, "name": item["name"], "last_at": item["last_at"], "at": time.time(),
                                                  "thread": name, "final": final[-300:], "secs": secs, "said": said and said[:200]}
            save_state(st)
        log(f"{item['name']} 这条超时，{TIMEOUT_TELL_AFTER // 60} 分钟内没接上再告诉主人")
    elif code:  # 不问「要不要 Claude 接手」：Odo 归 Codex（主人 11-24）
        tell_owner(f"Codex 没回上 **{item['name']}** 北京时间 {item['last_at'][6:11]} 那条（退出码 {code}）：{final[-300:]}\n"
                   f"这条还没回，你在平台「运行」栏能看到做到哪一步。", flow="codex.reply_error")
    elif res == "交给主人":
        pass  # Codex 自己按手册私聊过主人了
    return {"code": code, "result": res}


# ---- 复核没人看：另一个 Codex 对话代看（主人 11-30，review.py） ----
REVIEW_POLL = 30
_review_last = 0.0
_review_thread = None


REVIEW_DOC = "codex/review.md"


def build_review_prompt(h, resumed=False, docs_prev=None):
    lines = _intro("review", ["又有一条要看。别拿上一条的结论套这一条。"] if resumed else
                   ["你是 Odo 的复核会话（Codex），不是写这条的那个。先读 codex/review.md，按它看。"], resumed)
    if resumed:  # review.md 没改就不整份重读（主人 12-02 额度）
        lines = list(lines) + doc_delta(REVIEW_DOC, (docs_prev or {}).get(REVIEW_DOC))
    p = {k: v for k, v in (h.get("params") or {}).items() if k != "items"}
    lines = list(lines) + ["", f"待复核 #{h['id']}：{h['cmd']}，{h['at']} 起压着，要发到 {h.get('where') or '群'}（{h['to']}）。内容：",
                           json.dumps(p, ensure_ascii=False, indent=1)[:6000]]
    items = (h.get("params") or {}).get("items")
    if items:
        lines += ["要发的表：", json.dumps(items, ensure_ascii=False)[:20000]]
    return "\n".join(lines + ["", f"看完按 codex/review.md 三选一：`review approve {h['id']}`（可带 --text-file）、`review drop {h['id']}`、"
                              f"`review escalate {h['id']} --reason \"…\"`。",
                              "最后一行写：结果：放行 / 结果：改后放行 / 结果：不发 / 结果：交给主人，后面跟一句理由。"])


def run_review(h):
    rid = h["id"]
    who = h.get("where") or h["to"][-6:]
    log(f"🔎 代看复核 #{rid}（{who}）")
    t0 = time.time()
    with _lock:
        st0 = load_state()
        session = (st0.get("review_threads") or {}).get(h["to"])
        docs = (st0.get("review_docs") or {}).get(h["to"]) or {}
    old = session
    session, name = fresh_session(session, thread_name("复核", who))
    docs_prev = docs if session and session == old and docs.get("session") == session else {}
    meta = {"chat_id": h["to"], "trigger": f"review:{rid}"}
    rev = doc_rev(REVIEW_DOC)
    code, thread, final = run_codex(build_review_prompt(h, bool(session), docs_prev), session, False, tag=f"review-{rid}", name=name, meta=meta)
    if code == 2 and session:
        code, thread, final = run_codex(build_review_prompt(h), None, False, tag=f"review-{rid}", name=_continued(name), meta=meta)
    record({"kind": "review", "review_id": rid, "chat_id": h["to"], "session": thread, "secs": int(time.time() - t0), "code": code,
            "result": _result_line(final), "final": final[-1500:]})
    with _lock:
        st = load_state()
        if thread:
            st.setdefault("review_threads", {})[h["to"]] = thread
            st.setdefault("review_docs", {})[h["to"]] = {"session": thread, REVIEW_DOC: rev} if not code else {}
        if code != BUSY:
            done = st.setdefault("reviewed", {})
            done[str(rid)] = time.time()
            for k in [k for k, v in done.items() if time.time() - v > 3 * 86400]:
                done.pop(k)
        save_state(st)
    log(f"🔎 #{rid} code={code} {_result_line(final)}")
    if code == BUSY:
        return
    r = odo("review", "due")
    if f'"id": {rid},' in (r.stdout or ""):  # 跑完还压着、也没交给主人：别让它悬着
        odo("review", "escalate", str(rid), "--reason", f"代看没得出结论（退出码 {code}）：{final[-200:]}")


def review_tick(now=None):
    """每半分钟看一次有没有压着没人看的；一次只看一条"""
    global _review_last, _review_thread
    now = now or time.time()
    if now - _review_last < REVIEW_POLL or (_review_thread and _review_thread.is_alive()) or busy_cooling():
        return None
    _review_last = now
    r = odo("review", "due")
    try:
        items = json.loads(r.stdout or "[]") if not r.returncode else []
    except ValueError:
        items = []
    with _lock:
        seen = load_state().get("reviewed") or {}
    h = next((x for x in items if str(x["id"]) not in seen), None)
    if not h:
        return None

    def _go():
        try:
            run_review(h)
        except Exception as e:
            log(f"代看复核 #{h['id']} 出错：{e}")
    _review_thread = threading.Thread(target=_go, daemon=True)
    _review_thread.start()
    return _review_thread


TIMEOUT_TELL_AFTER = 30 * 60


def check_timeouts(now=None):
    """超时的那几条过了 TIMEOUT_TELL_AFTER 再看：在办或后来的消息已经接上就不打扰主人，还没接上才报（主人 11-30）"""
    now = now or time.time()
    with _lock:
        due = {m: t for m, t in (load_state().get("timeouts") or {}).items() if now - t["at"] >= TIMEOUT_TELL_AFTER}
    for mid, t in due.items():
        r = odo("picked-up", "--chat", t["chat_id"], "--message", mid, "--since", str(int(t["at"])))
        try:
            by = json.loads(r.stdout or "").get("by")
        except (ValueError, AttributeError):
            by = None
            if now - t["at"] < 2 * TIMEOUT_TELL_AFTER:
                log(f"查 {t['name']} 那条接上没有失败，下一轮再看：{(r.stderr or r.stdout).strip()[:150]}")
                continue
        with _lock:
            if t["chat_id"] in _running:
                continue  # 正在跑这个人的下一轮，跑完再看
            st = load_state()
            if not (st.get("timeouts") or {}).pop(mid, None):
                continue
            save_state(st)
        if by:
            log(f"{t['name']} 超时那条已经接上（{by}），不报")
            continue
        said = t.get("said")
        tell_owner((f"Codex 只回了 **{t['name']}** 北京时间 {t['last_at'][6:11]} 那条的一部分" if said else
                    f"Codex 没回上 **{t['name']}** 北京时间 {t['last_at'][6:11]} 那条")
                   + f"：跑了 {round((t.get('secs') or RUN_TIMEOUT) / 60)} 分钟没办完，过了 {TIMEOUT_TELL_AFTER // 60} 分钟也没接上。\n"
                   + (f"已经跟他说了：{said}\n" if said else "") + f"做到这里：{t['final']}\n"
                   f"在平台「运行」栏能看到「{t['thread']}」做到哪一步", flow="codex.reply_error")


def discover_followup(item, thread, since):
    """回完复查（odo/discover.py）：Odo 说了「做不了」没登记、对方提了反复用的要求没提议，就在同一段对话里追问一轮。
    出什么错都只记日志，不影响已经回完的这条"""
    from . import discover
    if item.get("reason") in discover.SKIP_REASONS:
        return
    try:
        args = ["discover-check", "--chat", item["chat_id"], "--since", str(since)]
        first = next((m.get("message_id") for m in item.get("new") or [] if m.get("message_id")), None)
        if first:
            args += ["--from-message", first]
        r = odo(*args, timeout=60)
        got = json.loads(r.stdout or "{}")
        users = [m.get("text") or "" for m in item.get("new") or []] or got.get("user") or []
        trig = discover.triggers(got.get("odo") or [], users)
        missing = discover.need_followup(trig, got)
        if not missing:
            return
        log(f"发掘复查 {item['name']}：{[k for k, _ in missing]}")
        t1 = time.time()
        code, _, final = run_codex(discover.build_prompt(item["name"], missing), thread, tag=f"discover-{item['chat_id'][-6:]}",
                                   timeout=RUN_TIMEOUT, model=thread_model(thread))
        m = re.search(r"复查[:：]\s*(.+)", final or "")
        record({"kind": "discover", "chat_id": item["chat_id"], "name": item["name"], "session": thread,
                "triggers": [k for k, _ in missing], "code": code, "result": m.group(1).strip()[:200] if m else None,
                "secs": int(time.time() - t1), "final": (final or "")[-800:]})
    except Exception as e:
        log(f"发掘复查出错（不影响已回的）：{e}")


def _handle_safe(item, dry):
    try:
        handle(item, dry)
    except Exception as e:
        log(f"处理 {item.get('name')} 出错：{e}")
        record({"kind": "reply", "chat_id": item.get("chat_id"), "message_id": item.get("last_message_id"), "error": str(e)[:500]})
        mid = item["last_message_id"]
        started = bool(item.get("_codex_started"))
        if item.get("_claimed") and not started and not dry:  # 认领了但一轮都没开跑：放掉认领，不然服务端一直当有人在办、不再列出来
            in_group = item.get("reason") in ("group", "discover")
            try:
                odo("thinking", "stop", mid, "--stop-reason", "failed" if in_group else "busy")  # 这两种不算有人看过，兜底提醒照常
            except Exception as e2:
                log(f"放掉 {item.get('name')} {mid} 的认领失败：{e2}")
        retry_in = None
        with _lock:
            st = load_state()
            retries = st.setdefault("retry", {})
            r = retries.get(mid) or {}
            k = r.get("prep", 0)
            if not started and not dry and k < len(PREP_RETRY_MIN):  # Codex 还没开跑，没对人说过话，重来不会重复
                retry_in = PREP_RETRY_MIN[k]
                retries[mid] = dict(r, n=r.get("n", 0), prep=k + 1, after=time.time() + retry_in * 60)
            else:
                retries.pop(mid, None)
                st["handled"][mid] = time.time()
            save_state(st)
        if retry_in:
            log(f"还没开跑就出错，{retry_in} 分钟后再接 {item.get('name')} 这条")
        else:
            tell_owner(f"Codex 代回进程处理 **{item.get('name')}** 时出错：{str(e)[:200]}", flow="codex.reply_error")
    finally:
        with _lock:
            lst = [x for x in _running.get(item["chat_id"]) or [] if x is not item]
            if lst:
                _running[item["chat_id"]] = lst
            else:
                _running.pop(item["chat_id"], None)


# ---- 定时任务：codex/jobs/*.md ----
def parse_job(path):
    """文件开头 --- 之间写 name / schedule（daily HH:MM 或 once YYYY-MM-DD HH:MM，都是北京时间）/ enabled / effort（可选，思考强度）"""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = {}, text
    if text.startswith("---"):
        head, _, body = text[3:].partition("\n---")
        for line in head.strip().splitlines():
            k, _, v = line.partition(":")
            if k.strip():
                meta[k.strip()] = v.split("#")[0].strip()
    meta.setdefault("name", os.path.splitext(os.path.basename(path))[0])
    return meta, body.strip()


def jobs():
    """所有定时任务 [(meta, body)]：Odo 的 codex/jobs/*.md，加上各系统仓库的 odo/jobs/*.md（主人 11-25 多系统接入）。
    meta 里补上 path（文件绝对路径）、ref（给 Codex 看的路径：Odo 的写相对路径，系统的写绝对路径）、system；
    系统任务名前面加系统 key（oms-xxx），免得和 Odo 的重名"""
    from . import systems
    files = []
    if os.path.isdir(JOBS_DIR):
        files += [(None, os.path.join(JOBS_DIR, fn)) for fn in sorted(os.listdir(JOBS_DIR)) if fn.endswith(".md")]
    for k, d in systems.job_dirs():
        files += [(k, os.path.join(d, fn)) for fn in sorted(os.listdir(d)) if fn.endswith(".md")]
    out = []
    for k, path in files:
        meta, body = parse_job(path)
        meta["path"] = path
        meta["ref"] = os.path.relpath(path, ROOT) if k is None else path
        if k:
            meta["system"] = k
            if not meta["name"].startswith(k + "-"):
                meta["name"] = f"{k}-{meta['name']}"
        out.append((meta, body))
    return out


_WEEKDAYS = {"周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6,
             "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def due_at(schedule, now):
    """这次该跑的时间点（北京时间 datetime）；没到或不认识返回 None。

    daily HH:MM / workdays HH:MM（工作日，按法定节假日和调休算）/ weekly 周一,周四 HH:MM / once YYYY-MM-DD HH:MM
    前三种一天要跑几次就把几点写在一起：workdays 09:30,14:00,17:00，返回已经到了的最晚那个
    （主人 11-24 运营复盘：能做成每天 / 周期跟进的事，Codex 自己建定时任务，所以要有工作日和每周几）"""
    parts = (schedule or "").split()
    try:
        if parts and parts[0] in ("daily", "workdays", "weekly"):
            times = [tuple(map(int, x.split(":"))) for x in parts[-1].replace("，", ",").split(",") if x]
            if parts[0] == "workdays" and not is_workday(now):   # 法定节假日不跑，调休上班的周末跑
                return None
            if parts[0] == "weekly":
                days = {_WEEKDAYS[d.strip().lower()] for d in parts[1].replace("，", ",").split(",") if d.strip()}
                if now.weekday() not in days:
                    return None
            ats = [now.replace(hour=h, minute=m, second=0, microsecond=0) for h, m in times]
            return max((at for at in ats if now >= at), default=None)
        if parts and parts[0] == "once":
            at = datetime.datetime.strptime(" ".join(parts[1:3]), "%Y-%m-%d %H:%M").replace(tzinfo=_BJ)
            return at if now >= at else None
    except (ValueError, IndexError, KeyError):
        return None
    return None


def job_jitter(name, at):
    """定时任务每天晚 0–N 分钟才跑（N = ODO_JOB_JITTER_MIN，默认 20），按任务名 + 日期固定。
    真人不会每天 10:00:00 准点去问同一个人；要准点的任务写 exact: true。"""
    try:
        span = int(os.environ.get("ODO_JOB_JITTER_MIN", "20")) * 60
    except ValueError:
        span = 1200
    if span <= 0:
        return 0
    h = hashlib.sha1(f"{name}|{at.date().isoformat()}".encode()).hexdigest()
    return int(h[:8], 16) % span


def due_jobs(state, now=None):
    """到点的定时任务。只在上班时间（北京时间工作日 9:00–20:00）跑：任务会主动找同事，下班后不打扰；
    下班时才到点或错过的，等下一个上班时段（超过 12 小时就等下一次）。确实要下班跑的写 anytime: true"""
    now = now or datetime.datetime.now(_BJ)
    out = []
    work = in_work_hours(now)
    for meta, body in jobs():
        if meta.get("enabled", "true").lower() in ("false", "no", "0"):
            continue
        if not work and meta.get("anytime", "false").lower() not in ("true", "yes", "1"):
            continue
        at = due_at(meta.get("schedule"), now)
        if at and meta.get("exact", "false").lower() not in ("true", "yes", "1"):
            at = at + datetime.timedelta(seconds=job_jitter(meta["name"], at))
            if at > now:
                continue
        if not at or (now - at).total_seconds() > 12 * 3600:  # 错过太久（Mac 关了一整天）就等下一次
            continue
        last = state["jobs"].get(meta["name"])
        if last and datetime.datetime.fromisoformat(last) >= at:
            continue
        out.append((meta, body, at))
    return out


# 定时任务跑满时间：也续同一条对话把剩下的办完，还办不完才告诉主人。
# 防的是：重的巡查任务常跑满时间被掐断，后半段没人接，主人每天收到一条「没跑成（退出码 124）」。
CONTINUE_JOB = ("定时任务 {name} 上一轮跑满 {mins} 分钟被掐断了，还没收尾。接着把剩下的办完：先看这段对话里做到哪一步，"
                "已经发出去的别重发，写操作先读回再决定要不要做，别重做。上一轮卡住的那个办法别原样再跑，换个范围更小、更快的。\n"
                "这次最多 {left} 分钟，先办最要紧的。每办完一块说一句还剩哪几样，万一又被掐断，这句会报给主人。"
                "眼看办不完，就用 `python3 -m odo todo add` 把剩下的建在办，写清还差什么、下次什么时候看，再照任务里写的收尾，最后一行照旧写「结果：…」。")


def _continue_job(meta, thread, tname, final):
    """返回 (退出码, 最后说的话, 续没续)。正等着重启就不续，不多占 10 分钟"""
    if _DRAIN.is_set():
        return 124, final, False
    name = meta["name"]
    log(f"定时任务 {name} 跑满 {RUN_TIMEOUT // 60} 分钟没办完，续对话接着办")
    prompt = CONTINUE_JOB.format(name=name, mins=RUN_TIMEOUT // 60, left=CONTINUE_TIMEOUT // 60)
    code, _, final2 = run_codex(prompt, thread, timeout=CONTINUE_TIMEOUT, tag=f"continue-job-{name}", name=tname,
                                effort=meta.get("effort"), model=meta.get("model"), meta={"trigger": "timeout_continue"})
    # 没接上（模型忙、出错）也算没办完：上一轮已经办了一部分，不能当成没跑过整条重来
    return (0 if code == 0 else 124), final2 or final, True


def run_job(meta, body, at, dry=False):
    name = meta["name"]
    log(f"⏰ 定时任务 {name}")
    t0 = time.time()
    pre = {}
    if meta.get("precheck") and not dry:   # 先用代码查，没事或能直接办完就不起模型（jobcheck.py）
        from . import jobcheck
        with _lock:
            st = load_state().get(jobcheck.STATE) or {}
        pre = jobcheck.run(meta["precheck"], st, odo)
        if pre.get("skip"):
            with _lock:
                st = load_state()
                st["jobs"][name] = at.isoformat()
                st[jobcheck.STATE] = {**(st.get(jobcheck.STATE) or {}), **(pre.get("save") or {})}
                save_state(st)
            log(f"定时任务 {name} 没起模型：{pre['result']}")
            record({"kind": "job", "name": name, "session": None, "secs": int(time.time() - t0), "code": 0, "precheck": True, "final": f"结果：{pre['result']}"})
            return
        log(f"定时任务 {name} 前置检查后交给 Codex：{pre.get('error') or pre.get('note') or '有要看的'}"[:300])
        if pre.get("error"):
            tell_owner(f"定时任务 **{name}** 的前置检查出错，已照旧交给 Codex 办：{pre['error']}", flow="codex.job_error")
    ref = meta.get("ref") or f"codex/jobs/{name}.md"
    head = ("\n".join(_system_lines(meta["system"])) if meta.get("system")
            else "按手册 codex/handbook.md 办。")
    default = ["你是 Odo 的定时任务会话（Codex），任务名 " + name + "。" + head,
               "再办下面这件事。发消息只用 python3 -m odo（环境里已有 ODO_OWNER=codex）。"
               "要找人的：同一个人几件事合成一条（分点写）；先 python3 -m odo digest --person 名字 看今天，一小时内 Odo 刚主动找过他、他还没回，就先不发，用 python3 -m odo todo add … --next 那条之后一小时 攒着，代回进程会跟他别的事合成一条说（主人 11-26，12-03 改成只等一小时）。digest 里带 notice 的是系统提醒（点验证、查手机、报错），不算主动找过他。"
               "办完后如果这个任务不用再跑了（事情闭环了），把 " + ref + " 开头的 enabled 改成 false。"]
    with _lock:
        session = (load_state().get("job_threads") or {}).get(name)
    session, tname = fresh_session(session, thread_name("定时", name))

    pre_lines = jobcheck.note_lines(pre) if pre else []

    def prompt_for(resumed):  # 续接同一天的对话：开场和速查卡上文已经有了，不再贴（12-05 额度复查）
        return "\n".join(_intro("job", default, resumed=resumed, about=body, system_doc=_system_doc(meta.get("system")),
                                name=name, head=head, ref=ref)) + "\n\n" + "\n".join([*owner_time_lines(), body]) + "\n".join(pre_lines)
    code, thread, final = run_codex(prompt_for(bool(session)), session, dry, tag=f"job-{name}", name=tname, effort=meta.get("effort"), model=meta.get("model"))
    if code == 2 and session:  # 一个任务一条长期对话，被 Codex 应用占着就另开一条「续」
        tname = _continued(tname)
        code, thread, final = run_codex(prompt_for(False), None, dry, tag=f"job-{name}", name=tname, effort=meta.get("effort"), model=meta.get("model"))
    continued = False
    if code == 124 and thread and not dry:
        code, final, continued = _continue_job(meta, thread, tname, final)
    busy = code == BUSY
    with _lock:
        st = load_state()
        if not busy:  # 限流没跑成：不记已跑，冷却完再跑这次
            st["jobs"][name] = at.isoformat()
        if thread:
            st.setdefault("job_threads", {})[name] = thread
        if pre and not code and meta["precheck"].split()[0] in jobcheck.READS_GROUP:   # 这轮 Codex 翻过群消息，以后只看这之后的
            st[jobcheck.STATE] = {**(st.get(jobcheck.STATE) or {}), "seen": int(t0)}
        if pre.get("save") and not code:   # 交给 Codex 的它办完了才记，没跑成的下次还叫
            st[jobcheck.STATE] = {**(st.get(jobcheck.STATE) or {}), **pre["save"]}
        save_state(st)
    record({"kind": "job", "name": name, "session": thread, "secs": int(time.time() - t0), "code": code, "final": final[-1500:]})
    if not dry:
        commit_notes(f"定时任务 {name} 之后")
    if continued and code:  # 续了还没办完：最后那句里带着 # 编号也照报，那多半只是提到，不等于剩下的有人接
        tell_owner(f"Codex 定时任务 **{name}** 跑了 {round((time.time() - t0) / 60)} 分钟还没办完，做到这里：{final[-300:]}", flow="codex.job_error")
    elif code == 124 and _JOB_HANDED_RE.search(final or ""):
        # 跑满时间被掐断，但最后已写「我跟着 #编号 核对结果」，事情有在办接着跟，
        # 再报「没跑成（退出码 124）」只是吵主人
        log(f"定时任务 {name} 超时，已交给在办接着跟，不报：{final[-120:]}")
    elif code and not busy:
        tell_owner(f"Codex 定时任务 **{name}** 没跑成（退出码 {code}）：{final[-300:]}", flow="codex.job_error")


_JOB_HANDED_RE = re.compile(r"#\d+")


# ---- 在办事项到点回头看（odo/todos.py） ----
TODO_POLL = 60


def build_handoff_prompt(t):
    """Claude 会话转交来要告诉同事的事（todos.handoff）"""
    logs = "\n".join(f"- {x['at_bj']} {x['text']}" for x in t.get("logs") or []) or "- （没有）"
    who = t["for_name"]
    return "\n".join([
        *_intro("handoff", [f"你是 Odo 的代回会话（Codex），按手册 codex/handbook.md 办事。发消息只用 python3 -m odo（环境里已有 ODO_OWNER=codex）。"],
                about=f"{t['title']}\n{logs}"),
        "",
        f"【转交】一个 Claude 开发会话查清了要告诉 **{who}** 的事，按规矩它不自己以 Odo 发，交给你来说（在办 #{t['id']}）。",
        f"- 要告诉他：{t['title'].removeprefix('转交：')}",
        *([f"- 会话 {t['chat_id']}"] if t.get("chat_id") else []), *([f"- open_id {t['for_open_id']}"] if t.get("for_open_id") else []),
        *([f"- 起因那条：{t['source_message_id']}（引用它回）"] if t.get("source_message_id") else []),
        "Claude 给的要点（是它交出来那一刻查到的情况；措辞是你的）：", logs, "",
        *decision_lines(_name_keys(who) + [t.get("chat_id"), t.get("for_open_id")], text=t.get("title"), background=logs),
        f"1. 先看你跟 {who} 最近的对话（`python3 -m odo digest --person \"{who}\" --days 2`）和他的在办（`python3 -m odo todo list --person \"{who}\"`）："
        "上面可能有好几条转交（攒过才到你这），加上你自己在跟他办的事，**合成一条**说：他现在要做什么、或者事情办成了什么样。"
        "已经说过的不再说，你自己那件在办被这条说完了也一起 `todo done`。",
        "2. 只说他用得上的结论，不讲开发过程：不报「上线了 / 修好了 / 出了个错 / 改了哪里」，不道歉解释内部的错——"
        "除非他之前碰到过、现在要他刷新或换个做法，那也一句带过。新能力只在他手上正好有这件事时顺带说怎么用，别发功能公告（手册「开发中的事」）。",
        "3. 用你平时的口径写（手册「说话方式」），一条说清，别照抄要点的硬句子。",
        f"4. 发出去后 `python3 -m odo todo done {t['id']} --result \"已告诉 {who}：…\"`；不用发了（说过了 / 不对）就 `todo drop {t['id']} --reason \"…\"`。",
        # 转交的要点跟现状对不上时按现状说，不回头问主人
        "**要点跟现在对不上（库里、表里的数更新了，对方已经自己办了、事情往前走了），按你现在查到的说，别回头问主人**："
        "要点写着「主人说 / 主人定了」也一样，那是交出来那一刻的情况，数以库里、表里最新的为准，已经办了的就不再让他办；"
        "`todo note` 记一笔哪里不一样、你按什么说的。整件事都不用说了就 `todo drop`。"
        "措辞、要不要合成一条、先说哪件，都是你定，不拿去问主人。只有要花钱、超出对方权限、要主人定新规矩的，才私聊主人，写清是哪一种。",
        "要点里要问他的事，先对上面「已经定下来的事」和他之前的原话：答过的就照他说的办、写成「按你说的……」，别再问。",
        DECISION_NUDGE,
        "最后一行写：结果：已转告 / 结果：不用发。",
    ])


def _for_owner(t):
    """这件在办是主人本人交的（提的人是他）"""
    from . import people
    oid = t.get("for_open_id")
    if oid and oid == people.owner_open_id():
        return True
    who = t.get("for_name") or ""
    return botconfig.OWNER_NAME in who or "主人" in who


def _no_answer(t):
    """提的人没回时怎么办：只问过一次、没回的，自己再问一次，不拿「要不要再问」去问主人"""
    who = t["for_name"]
    if t.get("escalated_at"):
        return f"{who} 没回：**这件已经报给主人了，他没说之前别再问对方。**"
    again = f"{who} 没回、没正面回：下个时段跟别的事合着再问本人一次（同一件事一天只问一次），问了带 `--asked`；不是货、钱的事也可以 `todo park` 搁着，不 done。"
    if _for_owner(t):
        # 主人交的、等的却是别的同事的事：不回头问主人「她跟你说过吗、要我再问吗」
        return ("这件是主人交给你办的：等的是他本人，就下个时段跟别的事合着再问他一次（同一件事一天只问一次），问了带 `--asked`。"
                "**等的是别的同事，就照下面去找那个同事，别拿「他回过你没」「要不要再问」「这样说行不行」去问主人**；"
                "业务上该谁定就找谁定，有结论了再一条告诉主人。")
    return (again + f"**这件归 {who} 定，别拿「要不要再问」「该找谁」去问主人**（主人 12-01）：货、钱的事问满三个工作日没回，进程会自己报。"
            f"只有要花钱、超出 {who} 权限、要主人定规矩的，才私聊主人问一句，写清是哪一种。")


TODO_DECISIONS_MAX = 20   # 挂在这件在办上的决定，提示里最多带几条（新的在前）


def _todo_own_decisions(t):
    """挂在这件在办（和它的主线、没闭环的子项）上的决定，不管谁说的：返回 (提示行, 放进去的编号)。
    只按提的人、收件人的名字取，后来别人（比如物流）在这件事上说定的就带不进来，
    只剩提的人早先选的旧做法，每轮都照着它回头去问"""
    from . import decisions
    ids = [t.get("id"), (t.get("parent") or {}).get("id")] + [k.get("id") for k in t.get("children") or [] if k.get("status") == "open"]
    ids = ",".join(str(i) for i in dict.fromkeys(ids) if i)
    if not ids:
        return [], set()
    rows = _background_rows("decision", "list", "--todo", ids, "--limit", "500")
    if rows is None:
        return [f"这件事上大家说定的这次没取到，要问人、照旧方案办之前先查：python3 -m odo decision list --todo {ids}", ""], set()
    rows = [d for d in rows if isinstance(d, dict) and d.get("text")]
    if not rows:
        return [], set()
    show = rows[:TODO_DECISIONS_MAX]
    out = ["这件事上已经说定的（不管谁说的，新的在前）。几个人的话合起来看：后面的话让前面选的方案走不通了，就不再照旧方案办、也不再为它问人，"
           "当场 `decision drop <id> --reason …` 作废旧的；这里答过的不再问："]
    out += [f"- {d.get('at_bj') or ''} {((d.get('who') or '').split() or ['?'])[0]} " + decisions.line(d)[2:] for d in show]
    if len(rows) > len(show):
        out.append(f"- 另有 {len(rows) - len(show)} 条更早的，要用再查：python3 -m odo decision list --todo {ids} --limit 500")
    return out + [""], {d.get("id") for d in show}


def _todo_decisions(t):
    """在办里等的往往就是「等他定××」：先把他已经定了的放上来，定过的别再问（在办上还写着等他定，其实他前一天就答了）"""
    keys = _name_keys(t.get("for_name")) + _name_keys(t.get("deliver_to")) + [t.get("chat_id")]
    keys += [k for k in re.split(r"[|\s]+", t.get("watch") or "") if k]
    own, shown = _todo_own_decisions(t)
    lines = own + decision_lines(keys, text=" ".join(str(t.get(k) or "") for k in ("title", "waiting")), skip=shown)
    if lines:
        lines += ["上面这件在办等的事如果这里已经定了，就别再问，照着办下去，并把在办的「等谁 / 等什么」改掉（todo note --waiting …）。", DECISION_NUDGE, ""]
    else:
        lines += [DECISION_NUDGE, ""]
    return lines


def _internal_step(t):
    """自己备料的子项：结果交回另一件在办（deliver_to 写「在办 #12」），不是交给人"""
    deliver = t.get("deliver_to") or ""
    pid = (t.get("parent") or {}).get("id")
    return bool(re.search(r"在办\s*#?\d+", deliver) or (pid and f"#{pid}" in deliver))


def _todo_done_line(t):
    # 为主线先核底数的子项，结果该记回主线那件在办，不私聊发给人：对方没要这份数
    if _internal_step(t):
        return [f"1. 符合「怎样算办完」：这件是你自己备料的一步，结果交给「{t.get('deliver_to')}」，**不发给任何人**：先 `todo note` 把结果记到那件在办上，"
                f"再 `python3 -m odo todo done {t['id']} --result \"…\"`。要不要、什么时候告诉 {t['for_name']}，由那件在办正式交付时一起说；"]
    return [f"1. 符合「怎样算办完」：把结果告诉 {t['for_name']}（引用当初那条），再 `python3 -m odo todo done {t['id']} --result \"…\"`；",
            "   **自己备料的子项**（核底数、先查一部分给主线用，结果最终给另一件在办）不告诉人，只记回主线再 done，由主线交付时一起说。"]


TODO_CHAT_MAX = 12      # 附几条
TODO_CHAT_TEXT = 300    # 每条留多少字
_MARKUP = re.compile(r"</?font[^>]*>")


def _todo_off():
    return (os.environ.get("ODO_TODO_PREFETCH") or "on").lower() in ("0", "off", "no", "false")


def _last_check_bj(t):
    return max((x.get("at_bj") or "" for x in t.get("logs") or [] if x.get("by_owner") == "codex"), default="")


def todo_chat_lines(t, cache=None, last=None):
    """在办到点时，系统先把提的人单聊最近两天的消息附进提示，模型不用再自己 digest（主人 12-10 额度）：
    12-10 在办 120 轮里 66 轮第二、三步都是 digest 这个人（多是 --days 7，每次两万字上下，后面每一步都要重带）。
    只附单聊；群、查不成的不附，照旧让它自己查。cache：同一个人几件合跑时只查一次"""
    chat = t.get("chat_id") or ""
    if _todo_off() or not chat.startswith("oc_"):
        return []
    cache = {} if cache is None else cache
    if chat not in cache:
        try:
            r = odo("digest", "--person", chat, "--days", "2", timeout=30)
            d = json.loads(r.stdout or "null") if not r.returncode else None
        except (subprocess.TimeoutExpired, ValueError, OSError):
            d = None
        cache[chat] = None if d is None else next((c for c in d.get("conversations") or [] if c.get("chat_id") == chat), {})
    conv, who = cache[chat], t.get("for_name") or "他"
    if conv is None or (conv and conv.get("mode") != "p2p"):
        return []
    if not conv:
        return [f"{who}单聊这两天没有消息（刚从服务端查的，这两天不用再 digest）。", ""]
    last = _last_check_bj(t) if last is None else last
    msgs = (conv.get("messages") or [])[-TODO_CHAT_MAX:]
    out = []
    for m in msgs:
        text = re.sub(r"\s*\n\s*", " / ", _MARKUP.sub("", m.get("text") or "")).strip()
        if len(text) > TODO_CHAT_TEXT:
            text = text[:TODO_CHAT_TEXT - 1] + "…"
        out.append(f"- {m.get('at')} {m.get('who')}：{text}（{m.get('message_id')}）" + ("〔系统提醒〕" if m.get("notice") else "") + ("〔新〕" if last and (m.get("at") or "") > last else ""))
    head = (f"{who}单聊最近两天的消息（刚从服务端取的，最近 {len(msgs)} 条，每条只留前 {TODO_CHAT_TEXT} 字"
            + ("；上一轮查完之后的标了〔新〕" if last else "")
            + ("；标了〔系统提醒〕的不算 Odo 主动找过他，不用隔一小时" if any(m.get("notice") for m in msgs) else "") + "）。看这件够用就不用再 digest 这个人；要更早的、要哪条全文、要群里的再查：")
    return [head, *out, ""]


def _rush_lines(t):
    from . import leave, rush
    return rush.prompt_lines(t) + rush.ship_lines(t) + leave.prompt_lines(t)


TODO_PROMPT_LOGS = 15        # 首次 / 合跑在办提示里保留最近几条进展（另保留第 1 条建单原由）
TODO_RESUMED_LOGS_MIN = 5    # 续接原对话时最少带最近几条，防上下文压缩丢记忆


def _format_todo_logs(t, resumed=False):
    """拼在办提示里的进展段，返回 (标题行, 进展正文)。
    不改 todos._row（保留给 Web 界面和 devreq 全量检索），只收口给模型看的上下文：
    - 首次 / 合跑：超长时保留第 1 条建单原由 + 最近 TODO_PROMPT_LOGS 条；
    - 续接原对话：只带上次 codex 检查之后的新增进展（保底最近 TODO_RESUMED_LOGS_MIN 条，最多 TODO_PROMPT_LOGS 条）。"""
    all_logs = t.get("logs") or []
    total = len(all_logs)
    full_head = "进展（刚从服务端取的，就是 todo show 的全部内容，别再 `todo show` 这件；`todo note / done / drop` 返回成功就是记上了，不用再查一遍）："
    if not total:
        return full_head, "- （还没有）"
    fmt = lambda items: "\n".join(f"- {x.get('at_bj') or ''} {x.get('text') or ''}" for x in items)
    if resumed and total > TODO_RESUMED_LOGS_MIN:
        last_codex = next((i for i in range(total - 1, -1, -1)
                           if all_logs[i].get("by_owner") == "codex" and all_logs[i].get("kind") != "auto"), None)
        if last_codex is not None:
            start = max(0, min(last_codex, total - TODO_RESUMED_LOGS_MIN))
            start = max(start, total - TODO_PROMPT_LOGS)
            if start > 0:
                picked = all_logs[start:]
                head = (f"进展（续接原对话，共 {total} 条，这里只带最近 {len(picked)} 条；前面已在对话里看过，不要无故重查，"
                        f"真要翻早期单号或原话再 `python3 -m odo todo show {t['id']} --all`；`todo note / done / drop` 返回成功就是记上了，不用再查一遍）：")
                return head, fmt(picked)
    if total <= TODO_PROMPT_LOGS + 1:
        return full_head, fmt(all_logs)
    tail = all_logs[-TODO_PROMPT_LOGS:]
    omitted = total - 1 - len(tail)
    head = (f"进展（共 {total} 条，这里保留首条和最近 {len(tail)} 条，省略中间 {omitted} 条；不要无故重查，"
            f"真要翻早期单号或原话再 `python3 -m odo todo show {t['id']} --all`；`todo note / done / drop` 返回成功就是记上了，不用再查一遍）：")
    body = "\n".join([f"- {all_logs[0].get('at_bj') or ''} {all_logs[0].get('text') or ''}",
                      f"- ……（中间省略 {omitted} 条历史进展）……",
                      fmt(tail)])
    return head, body


def _todo_about(t):
    return "\n".join([t.get(k) or "" for k in ("title", "goal", "waiting_on", "done_when")] + [x.get("text") or "" for x in (t.get("logs") or [])[-3:]])


def build_todo_prompt(t, resumed=False, chat_cache=None, with_chat=True, quiet_until=None, pack=True):
    if (t.get("title") or "").startswith("转交："):
        return build_handoff_prompt(t)
    logs_head, logs = _format_todo_logs(t, resumed=resumed)
    who = t.get("for_name") or "他"
    head = "\n".join(_intro("todo", ["又到点了，接着看这件。"] if resumed else
                            [f"你是 Odo 的在办跟进会话（Codex），按手册 codex/handbook.md 办，「在办」的细则在分册 codex/handbook/todos-abilities-jobs.md。发消息只用 python3 -m odo（环境里已有 ODO_OWNER=codex）。"],
                            resumed, about=_todo_about(t), system_doc=_system_doc(t.get("system")), pack=pack))
    quiet_lines = ([
        f"**这半天已经主动找过{who}、{who}还没回，所以这一轮不给{who}发消息**（主人 11-26：半天最多主动找运营一次）。"
        f"但事情照常往前推：查进展；卡在别人手上的（审批人、物流、PMC……），到了 SOP 该催的时候照常去催那个人。"
        f"要告诉{who}的结论记进 todo note，下次时间写 {quiet_until} 或之后，到时跟别的事合成一条说；办完的照常 done。", ""
    ] if quiet_until else [])
    return "\n".join([
        head, "",
        *quiet_lines,
        f"在办 #{t['id']}：{t['title']}",
        f"- 谁提的（办完要告诉的人）：{t['for_name']}" + (f"，会话 {t['chat_id']}" if t.get("chat_id") else ""),
        *([f"- 最终要办成什么：{t['goal']}"] if t.get("goal") else []),
        *([f"- 结果最终给谁：{t['deliver_to']}"] if t.get("deliver_to") else []),
        f"- 等谁 / 等什么：{t['waiting_on']}",
        f"- 怎样算办完：{t['done_when']}",
        f"- 原定 {t['next_bj']} 回头看，这是第 {t.get('checks') or 1} 次",
        *_rush_lines(t),
        *([f"- ⚠️ **空转提醒**：这件已检查 {t.get('checks')} 次仍未闭环。若本轮无实质新进展，请拉长下次间隔（如 +2d / +3d），或按规矩 park，不要高频空转；查了很多次不是找主人的理由。"] if (t.get("checks") or 0) >= 5 else []),
        *([f"- 这是主线 #{t['parent']['id']}「{t['parent']['title']}」拆出来的一条（主线办完：{t['parent']['done_when']}）"] if t.get("parent") else []),
        *(["拆出来的子项："] + [f"- #{k['id']} {k['title']}｜{k['status_text']}｜" + (f"等{k['waiting_on']}，下次 {k['next_bj']}" if k['status'] == 'open' else (k.get('result') or ''))
                               for k in t["children"]] if t.get("children") else []),
        logs_head, logs, "",
        *(todo_chat_lines(t, chat_cache) if with_chat else []),
        *_todo_decisions(t),
        "现在去查这件事走到哪了（查数、看会话、必要时照手册问一句等的人）。",
        "**换个角度想**（主人 11-25）：想清楚结果最终给谁、他真正要办成什么。原路卡住（等的人没回、资料找不到）时，看有没有别的路能办成同一件事："
        "直接问最终要的人缺哪几样、先把已有的给他、换个能给同样东西的人、换个查法。有别的路就拆成子项（`todo add --parent "
        f"{t.get('parent', {}).get('id') if t.get('parent') else t['id']} …`，一条路 / 一个人一条），几条一起跑。"
        "要直接找最终的人（不是提的人）之前，看提的人说过没有：说过「先给我看」就先给提的人；没说过就直接发给 X，再回提的人一句发给谁了（主人 12-11）。只有 X 不是公司的人，或者他只让你查一下、没让你去找人，才先问。",
        # Odo 自己想的方案，对方说没看懂、不一定能实现，就不该一轮轮拆子项找证据、合并跟进时再推
        "**你提的方案她没肯定，就别再推**（主人 11-27）：这件在等的如果是她认可你自己想的创意方案（分镜、主例、拍法），先翻会话看她的反应。"
        "她说过没看懂、存疑，或者一直没接话，这次就不再提这个方案，也别为证明它拆子项、找证据；"
        "`todo note --waiting \"等她定方向（××方案她存疑）\" --next +3d` 收尾，不主动找她。她下次说话时问她想要什么，或者给两三个不同方向，见手册「你提的方案没被肯定」。",
        "然后必须二选一收尾：",
        *(_todo_done_line(t)),
        # 甲只是引荐乙来找 Odo，办完不把乙那件事的结果报给甲
        f"   **先看 {t['for_name']} 当初的原话**：只是引荐（让你去找某人问需求、帮那个人办），没要听结果的，**不告诉 {t['for_name']}**，"
        "「怎样算办完」里写了要告诉也不告诉；结果只给当事人，当事人在群里或别的在办里已经知道的，也不再说，直接 done。"
        "自己托你办、等结果的（寄东西、催进度）照常告诉。",
        # 等的那一步就是他自己做的（记录里写着操作人），不当新消息报给他
        f"   **再看这一步是谁做的**：查到的单、记录里有操作人（`actorName`、创建人、提交人）的先看一眼，就是 {t['for_name']} 自己做的，**不告诉 {t['for_name']}**，直接 done；"
        "后面出了他不知道的岔子（没调成、数量对不上、被退回）才说，只说岔子。别人做的照常告诉。",
        f"2. 还没办完：`python3 -m odo todo note {t['id']} --text \"查到了什么、做了什么\" --next <下次哪天看>`，"
        "下次时间按等的事定（等回话半天、等发货一两天、等入库照对方给的日期），别每次都 +1h 空转。",
        # 有的单不能隔那么久，当天要多跟几次
        "**货卡在同事办一步上的（备案、审核、配货、改单），对方没给过日期的，当天隔两三小时看一次**，下班前再看一次，没好第二天一上班接着看；"
        "看是去系统里查、翻群里的新回应，不是催，没变化就不找任何人。",
        f"这次为这件事问了 {t['for_name']}，note 里加 `--asked <那条 om_…>`。",
        # 她定过做法，Odo 却让她重选、她没接话，就按上一条放到 +3d：货没人推
        "**发货、补备案、付款这类要往前推的事不适用「没肯定就别推」**（主人 11-30）：先翻会话分清她否的是哪一点，她定过的部分照办，"
        "别让她把定过的再选一遍，也别一放几天等她开口。她让办的事卡住了，替她去找该管的人（物流、备案、PMC……）是你的活，直接去找，回她一句在找谁；只有她指定的做法走不通要换别的、要多花钱或要她取舍时，才先问她。",
        _no_answer(t),
        f"不用办了（对方说不要了、别人办了）：`python3 -m odo todo drop {t['id']} --reason \"…\"`。",
        *([f"等的是你替主人去问的人、他还没回你：下一个工作日自己再问那个人一次，不私聊主人问「他回过你没」「要不要再问」（主人 12-11）；同一天别连着催。"]
          if _for_owner(t) else
          [f"等的是你替 {t['for_name']} 去问的人、他还没回你：先私聊问 {t['for_name']} 他有没有单独回过她 / 他，"
           "没有的话下一个工作日自己再问那个人一次，回她一句在等谁、哪天再追，不问她「要不要我再问一次」（主人 12-10）；同一天别连着催。"]),
        "对方给过日期的照日期等，不追问。只在上班时间找人。",
        ("最后一行写：结果：已查完、催了谁（没催写不用催） / 结果：还在等 <下次时间>。" if quiet_until
         else "最后一行写：结果：已收尾 / 结果：还在等 <下次时间>。"),
    ])


TODO_LIGHT_CHECKS = int(os.environ.get("ODO_TODO_LIGHT_CHECKS") or 3)   # 第几次回头看起算例行复查；设成很大的数就是关掉


def _has_open_children(t):
    """只看还没闭环的子项：已经 done / dropped 的子项不再把主线锁在贵模型上（12-18 额度优化）"""
    return any(k.get("status", "open") == "open" for k in (t.get("children") or []))


def _is_active_urgent(t):
    """真急件有未回问话或刚触发要运营拍板的叫醒（rush.TELL）：保留主力模型，不降成例行复查"""
    u = t.get("urgent_info")
    if not u and not t.get("leave_info"):   # 提的人在休假、卡在他手里的急事，刚叫醒那轮同样算
        return False
    from . import rush
    if rush.pending_asks(u):
        return True
    last = (t.get("logs") or [{}])[-1]
    return last.get("kind") == rush.TELL


def _is_routine_todo(group, night=False):
    if night or not group:
        return False
    for t in group:
        if (_is_handoff(t) or (t.get("checks") or 0) < TODO_LIGHT_CHECKS or t.get("escalated_at")
                or _has_open_children(t) or _is_active_urgent(t)):
            return False
        text = f"{t.get('title') or ''} {t.get('goal') or ''} {t.get('done_when') or ''}"
        if DEEP_WORDS.search(text):
            return False
        last = (t.get("logs") or [{}])[-1].get("text") or ""
        if "【" in last or "以这条为准" in last:   # 开发会话 / 主人补了新要点
            return False
    return True


def _is_simple_handoff(group):
    """纯转告类转交（Claude 已查清结论，Codex 组织成自然口吻发出去）：不包括「功能上线接着替他办」和复杂方案类。"""
    if not group or not all(_is_handoff(t) for t in group):
        return False
    for t in group:
        text = f"{t.get('title') or ''} {t.get('goal') or ''} {t.get('done_when') or ''}"
        if "接着替他办" in text or DEEP_WORDS.search(text):
            return False
    return True


def todo_effort(group, night=False):
    """例行复查降到 medium（178 轮里 175 轮是高档位，多数只是看一眼还在等没有）。
    头两次、转交、夜里办单、这次要收尾或有新动静（之后有人记过新进展）的照 agents/todo.md 的档位。返回 None = 用默认"""
    if not _is_routine_todo(group, night):
        return None
    from . import agents
    return agents.setting("todo", "light_effort")


def todo_model(group, night=False):
    """例行复查和纯转告类转交走轻量模型（gpt-6.2-sol）（主人 12-02；头两轮用哪个模型看 agents/todo.md 的 model）。"""
    from . import agents
    if _is_routine_todo(group, night):
        return agents.setting("todo", "light_model")
    if _is_simple_handoff(group):
        return agents.setting("handoff", "model")
    return None


# 在办超时（124）第一次不报：在办会自动顺延重跑，多半是上游模型排队（15 分钟模型一个字没回）。
# 同一件连着超时 TODO_TIMEOUT_TELL_AT 次才告诉主人；别的错误照旧马上报
TODO_TIMEOUT_TELL_AT = 2


def _todo_should_tell(ids, code):
    """记下这几件在办这轮的结果，返回要不要告诉主人。只有超时要攒，跑成了或别的错误清零；模型忙不报也不动计数"""
    if code == BUSY:
        return False
    with _lock:
        st = load_state()
        counts = st.setdefault("todo_timeouts", {})
        for i in ids:
            if code == 124:
                counts[str(i)] = counts.get(str(i), 0) + 1
            else:
                counts.pop(str(i), None)
        save_state(st)
    if code != 124:
        return bool(code)
    tell = max(counts.get(str(i), 0) for i in ids) >= TODO_TIMEOUT_TELL_AT
    if not tell:
        log(f"在办 {ids} 超时，第一次先不报，顺延后再超时才告诉主人")
    return tell


def _timeout_times(ids, code):
    if code != 124:
        return ""
    n = max((load_state().get("todo_timeouts") or {}).get(str(i), 0) for i in ids)
    return f"，连着第 {n} 次超时"


def run_todo(t, dry=False, quiet_until=None):
    tid = t["id"]
    who = t.get("for_name") or "?"
    log(f"📌 在办 #{tid} {t['title'][:30]}" + (f"（只推进不找 {who}，攒到 {quiet_until}）" if quiet_until else ""))
    t0 = time.time()
    with _lock:
        session = (load_state().get("todo_threads") or {}).get(str(tid))
    session, name = fresh_session(session, thread_name("在办", f"#{tid} {t['title'][:24]}"))
    code, thread, final = run_codex(build_todo_prompt(t, resumed=bool(session), quiet_until=quiet_until), session, dry, tag=f"todo-{tid}", name=name,
                                    effort=todo_effort([t]), model=todo_model([t]))
    if code == 2 and session:
        code, thread, final = run_codex(build_todo_prompt(t, quiet_until=quiet_until), None, dry, tag=f"todo-{tid}", name=_continued(name),
                                        effort=todo_effort([t]), model=todo_model([t]))
    with _lock:
        st = load_state()
        if thread:
            st.setdefault("todo_threads", {})[str(tid)] = thread
        save_state(st)
    _after_todo(t, code, t["next_at"])
    record({"kind": "todo", "todo_id": tid, "title": t["title"], "session": thread, "secs": int(time.time() - t0), "code": code,
            "final": final[-1500:], **({"quiet_until": quiet_until} if quiet_until else {})})
    if not dry and not code and thread and t.get("chat_id"):  # 在办、转交那轮也会跟人说话（对方答应的事、派的活可能就是在这一轮里说的）
        discover_followup({"chat_id": t["chat_id"], "name": t.get("for_name") or t["title"][:20], "reason": "todo"}, thread, int(t0))
    if _todo_should_tell([tid], code):
        tell_owner(f"Codex 跟进在办 **#{tid} {t['title']}** 没跑成（退出码 {code}{_timeout_times([tid], code)}）：{final[-300:]}", flow="codex.todo_error")


# ---- 同一个人：到点的在办合成一轮、一条消息；半天最多主动找一次----
# 防的是：对方一个小时没说话，几件在办各自到点，连着收到好几条。现在同一个人同时到点的合成一轮让 Codex 一条说完；
# 刚主动找过他、他还没回话的，别的在办只等到那条之后 QUIET_GAP 再找他（攒到下个时段太久，急的事等不起）。
# Claude 转交不受这个限制（对方多半在等），但照样和同一个人的别的在办合成一条。
QUIET_GAP = datetime.timedelta(hours=1)


def _person_key(t):
    return t.get("chat_id") or t.get("for_open_id") or "name:" + (t.get("for_name") or "").strip()


def _same_owner(a, b):
    """同一个人的两种写法（小禾 / 张小禾（小禾））算一个人；没写名字的跟着同一个会话走"""
    a, b = (a or "").strip(), (b or "").strip()
    return not a or not b or a in b or b in a


def group_by_person(items):
    """按会话 + 归属的人分组。同一个私聊里会挂别人的在办（主人交的事要问小禾，就挂在小禾的私聊里），
    不按归属的人分开，就会跟小禾自己的在办并成一组，提示写成「都要跟主人说」。"""
    groups = []  # [会话, 归属的人, 组]
    for t in items:
        key, who = _person_key(t), (t.get("for_name") or "").strip()
        g = next((g for g in groups if g[0] == key and _same_owner(g[1], who)), None)
        if g is None:
            groups.append([key, who, [t]])
        else:
            g[2].append(t)
            if len(who) > len(g[1]):
                g[1] = who
    return [g[2] for g in groups]


def _is_handoff(t):
    return (t.get("title") or "").startswith("转交：")


def _chat_msgs(chat):
    r = odo("digest", "--person", chat, "--days", "1")
    try:
        convs = json.loads(r.stdout or "{}").get("conversations") or []
    except ValueError:
        return []
    return next((c["messages"] for c in convs if c.get("chat_id") == chat), [])


def _at(m, now):
    """digest 的「11-26 10:27」→ 北京时间 datetime"""
    try:
        t = datetime.datetime.strptime(f"{now.year}-{m['at']}", "%Y-%m-%d %H:%M").replace(tzinfo=_BJ)
    except (KeyError, ValueError):
        return None
    return t.replace(year=now.year - 1) if t > now + datetime.timedelta(days=1) else t


def capped_until(group, now, msgs=None):
    """这组该顺延到哪个时段；不用顺延返回 None"""
    chat = group[0].get("chat_id")
    if not chat or any(_is_handoff(t) for t in group):
        return None
    with _lock:
        last = (load_state().get("proactive") or {}).get(chat)
    if not last:
        return None
    if any(x.get("kind") == "clicked" and x.get("at", 0) >= last for t in group for x in t.get("logs") or []):
        return None  # 他之后点了按钮卡（todos._wake_clicked），跟回了话一样，不算打扰
    if any(x.get("kind") == "urgent_tell" and x.get("at", 0) >= last for t in group for x in t.get("logs") or []):
        return None  # 急件到了要他定的点（换不换人、系统刚判成急件，rush.TELL），不等
    last = datetime.datetime.fromtimestamp(last, _BJ)
    until = last.replace(second=0, microsecond=0) + QUIET_GAP
    if now >= until:
        return None
    msgs = _chat_msgs(chat) if msgs is None else msgs
    floor = last.replace(second=0, microsecond=0)
    if any(m.get("who") != "Odo" and not m.get("bot") and (_at(m, now) or floor) > floor for m in msgs):  # 他之后说过话，就是在聊，不算打扰
        return None
    return until.strftime("%m-%d %H:%M")


def mark_proactive(chat, since, now=None):
    """这一轮 Odo 给他发过东西，记下时间（按分钟比，digest 只到分钟）。发给主人的系统提醒不算（digest.is_notice，主人 12-28）"""
    if not chat:
        return False
    now = now or datetime.datetime.now(_BJ)
    floor = since.replace(second=0, microsecond=0)
    if not any(m.get("who") == "Odo" and not m.get("notice") and (_at(m, now) or floor) >= floor for m in _chat_msgs(chat)):
        return False
    with _lock:
        st = load_state()
        st.setdefault("proactive", {})[chat] = int(now.timestamp())
        save_state(st)
    return True


def _shared_todo_lines(bodies, min_len=60):
    """几件在办的提示里一字不差、都有的长规矩行（短行像「进展：」留在各件里，免得读着断开）"""
    if len(bodies) < 2:
        return []
    common = set(bodies[0]).intersection(*map(set, bodies[1:]))
    # 小标题（以冒号结尾，后面跟这件自己的内容）、列表项（缩进、「1.」开头）留在各件里，不然各件读着会断
    return [l for l in dict.fromkeys(bodies[0]) if l in common and len(l) >= min_len
            and not l.rstrip().endswith(("：", ":")) and not re.match(r"\s|\d+\.", l)]


def build_person_todos_prompt(group, quiet_until=None, night=False):
    who = group[0].get("for_name") or "他"
    from . import agents
    parts = (agents.section("todo", "合并")
             or [f"你是 Odo 的在办跟进会话（Codex），按手册 codex/handbook.md 办，「在办」的细则在分册 codex/handbook/todos-abilities-jobs.md，「开发中的事」在 codex/handbook/dev-and-handoff.md。"
                 "发消息只用 python3 -m odo（环境里已有 ODO_OWNER=codex）。"])
    systems_in = {t.get("system") for t in group}
    parts += opening_lines("todo", "\n".join(_todo_about(t) for t in group),
                           _system_doc(systems_in.pop()) if len(systems_in) == 1 else None) + [""]
    parts += owner_time_lines()
    if night:
        parts += [f"现在是下班时间，下面 {len(group)} 件在办标了「夜里可跑」，都是 **{who}** 的。这一轮**只自查、办已经确认过的单，不给任何人发消息**"
                  "（包括审批人、第三方、主人），不加急、不贴表情、不发卡片和邮件；发送命令会被拦（退出码 4），别换别的办法发。"
                  "后面写的「告诉他」「问一句」「催」这一轮都不做。"
                  "没确认过的、拿不准的不要办，停下来记清楚。"
                  f"要告诉{who}、要问的、要催的记进 todo note，下次时间写 {quiet_until} 或之后，上班再说；要等系统夜里再出结果的可以写夜里的时间，别空转。"
                  f"办成了但还没告诉{who}的先别 done，也写 {quiet_until} 再看。", ""]
    elif quiet_until:
        parts += [f"下面 {len(group)} 件在办到点了，都是 **{who}** 的。这半天已经主动找过{who}、{who}还没回，所以这一轮**不给{who}发消息**"
                  f"（主人 11-26：半天最多主动找运营一次）。但事情照常往前推：一件件查进展；卡在别人手上的（审批人、物流、PMC……），"
                  "到了 SOP 该催的时候照常去催那个人。"
                  f"要告诉{who}的结论记进 todo note，下次时间写 {quiet_until} 或之后，到时跟别的事合成一条说；办完的照常 done。", ""]
    else:
        parts += [f"下面 {len(group)} 件在办同时到点，都记在 **{who}** 名下。主人 11-26 定：同一个人手上的事**合成一条消息**说完（分点写），"
                  "别一件一条连着发。先一件件查清，再发一条：有结论的说结论，要他做的说清楚，还没结论、也不用他做的，和他只是引荐、没要听结果的，不提；单、记录里操作人就是他自己的，也不提，除非后面出了他不知道的岔子。"
                  "确认卡片（改表、建单、发信）只说这次点按钮要确认的事，别的进展和要他回答的问题不塞进卡片，合在另发的那条消息里。发完再逐件收尾（done / note / drop）。", ""]
    bodies = [[l for l in build_todo_prompt(t, with_chat=False, pack=False).splitlines()[2:] if not l.startswith("最后一行写")] for t in group]
    # 同一个人：单聊只附一遍，〔新〕按这几件里最早的那次查完算
    chat = todo_chat_lines(group[0], last=min(_last_check_bj(t) for t in group)) if len({t.get("chat_id") for t in group}) == 1 else []
    parts += chat
    shared = _shared_todo_lines(bodies)
    if shared:  # 每件都一样的长规矩只贴一次（12-02：4 件合跑就把同一段规矩贴 4 遍）
        parts += ["下面这些规矩每一件都适用（只写一遍，看每件时照着办）：", *shared, ""]
    for i, body in enumerate(bodies):
        parts += [f"━━ 第 {i + 1} 件 ━━", *[l for l in body if l not in shared], ""]
    parts.append("最后一行写：结果：已自查、办了什么 / 结果：都还在等 <下次时间>。" if night else
                 "最后一行写：结果：已查完、催了谁（没催写不用催） / 结果：都还在等 <下次时间>。" if quiet_until
                 else "最后一行写：结果：已合成一条发出 / 结果：都还在等 <下次时间> / 结果：不用发。")
    return "\n".join(parts)


def _after_todo(t, code, before_next):
    """Codex 没收尾（没 done / drop、也没改下次时间）：顺延 2 小时，别下一分钟又拿到它空转"""
    tid = t["id"]
    r = odo("todo", "show", str(tid))
    try:
        cur = json.loads(r.stdout or "{}")
    except ValueError:
        cur = {}
    if cur.get("status") == "open" and not cur.get("parked_at") and (cur.get("next_at") or 0) <= before_next:
        if code == BUSY:  # 模型限流没跑成，不是 Codex 不收尾：冷却完就再跟，别一拖 2 小时
            mins = busy_wait_min()
            odo("todo", "note", str(tid), "--text", f"模型忙或连不上，这轮没跑成，{mins} 分钟后再跟", "--next", f"+{mins}m")
            log(f"在办 #{tid} 模型忙或连不上没跑成，{mins} 分钟后再跟")
        else:
            odo("todo", "note", str(tid), "--text", f"这轮跟进没写下次时间（退出码 {code}），自动顺延 2 小时", "--next", "+2h")
            log(f"在办 #{tid} 没收尾，顺延 2 小时")
    odo("todo", "release", str(tid))


def run_group(group, dry=False, quiet_until=None, night=False):
    """同一个人同时到点的几件：一轮 Codex，一条消息（quiet_until：这轮不找他本人，只推进、催第三方）"""
    who = group[0].get("for_name") or "?"
    ids = [t["id"] for t in group]
    log(f"📌 在办 {'、'.join('#' + str(i) for i in ids)} " + ("夜里只自查办单" if night else f"只推进不找 {who}（攒到 {quiet_until}）" if quiet_until else f"合成一条给 {who}"))
    t0 = time.time()
    name = thread_name("在办", f"{who} {len(group)} 件")
    code, thread, final = run_codex(build_person_todos_prompt(group, quiet_until, night), None, dry, tag="todo-" + "-".join(map(str, ids)), name=name,
                                    effort=todo_effort(group, night), model=todo_model(group, night),
                                    meta={"todo_ids": ",".join(map(str, ids)), **({"night": True} if night else {})})
    for t in group:
        _after_todo(t, code, t["next_at"])
    record({"kind": "todo_group", "todo_ids": ids, "for": who, "session": thread, "secs": int(time.time() - t0), "code": code,
            "final": final[-1500:]})
    cid = group[0].get("chat_id")
    if not dry and not code and thread and cid and not night and all(t.get("chat_id") == cid for t in group):
        discover_followup({"chat_id": cid, "name": who, "reason": "todo"}, thread, int(t0))
    if _todo_should_tell(ids, code) and not night:  # 夜里没跑成：顺延 2 小时再跑，不半夜吵主人
        tell_owner(f"Codex 合并跟进 **{who}** 的在办 {ids} 没跑成（退出码 {code}{_timeout_times(ids, code)}）：{final[-300:]}", flow="codex.todo_error")


def run_person(group, dry=False, night=False):
    now = datetime.datetime.now(_BJ)
    if night:  # 标了「夜里可跑」的（主人 12-01）
        run_group(group, dry, quiet_until=next_work_start(now).strftime("%m-%d %H:%M"), night=True)
        return "night"
    until = capped_until(group, now)   # 急件也守这一条，只有要运营定的不等（rush.TELL：急件也不能一个多小时连发好几条）
    if until:  # 不找他本人，但事情照常推进：查进展、到点催审批人 / 物流（不能因为不找他，审批就没人盯）
        if len(group) == 1:
            run_todo(group[0], dry, quiet_until=until)   # 单件复用原 thread 缓存，不再走 run_group 冷启动（12-18：4 天白烧 13% 在办额度）
        else:
            run_group(group, dry, quiet_until=until)
        return "capped"
    if len(group) == 1:
        run_todo(group[0], dry)
    else:
        run_group(group, dry)
    if not dry:
        mark_proactive(group[0].get("chat_id"), now)
    return "ran"


# ---- 转交单独一条通道（主人 12-01）----
# 原来和普通在办排一条队：在办一天要跑三个小时，主人说了「不等了」的转交也得等前面那几件跑完。
# 现在各跑各的；同一个人不同时跑两轮，免得两边各说一条。
HANDOFF_POLL = 15
HANDOFF_PARALLEL = 2
_handoff_slots = threading.Semaphore(HANDOFF_PARALLEL)
_handoff_ids = set()      # 已经拿到手、还没跑完的转交：认领过期了也不重复拿
_person_locks = {}
_last_handoff = 0.0


def person_lock(group):
    with _lock:
        return _person_locks.setdefault(_person_key(group[0]), threading.Lock())


def _due_todos(*extra):
    """到点的在办（认领下来）；取不到返回 None"""
    r = odo("todo", "due", "--claim", "--minutes", str(RUN_TIMEOUT // 60 + 10), *extra)
    if r.returncode:
        log(f"取到点的在办失败：{(r.stderr or r.stdout).strip()[:200]}")
        return None
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return None


def _run_todos(group, dry, slot=None, night=False):
    try:
        with person_lock(group), slot or contextlib.nullcontext(), chat_turn(group):   # 先等人再占位：等这个人那轮跑完时不占着别人的位子
            # 等锁期间收到重启信号就不开新一轮，放回去由新进程接
            # （不然排在后面的那件照样开跑，重启又多拖一轮，这段时间的消息都没人回）
            if _DRAIN.is_set():
                log(f"在办 {[t.get('id') for t in group]} 要重启了，不开新一轮，留给新进程")
                for t in group:
                    odo("todo", "release", str(t.get("id")))
                return
            run_person(group, dry, **({"night": True} if night else {}))
    except Exception as e:
        log(f"在办 {[t.get('id') for t in group]} 出错：{e}")
        for t in group:
            odo("todo", "release", str(t.get("id")))


def handoff_tick(dry=False):
    """到点的转交：不管上不上班、普通在办跑没跑完都接，不同的人同时跑"""
    global _last_handoff
    if time.time() - _last_handoff < HANDOFF_POLL or busy_cooling():
        return []
    _last_handoff = time.time()
    items = _due_todos("--handoff-only") or []
    with _lock:
        items = [t for t in items if t["id"] not in _handoff_ids]
        _handoff_ids.update(t["id"] for t in items)

    def _run(group):
        try:
            _run_todos(group, dry, _handoff_slots)
        finally:
            with _lock:
                _handoff_ids.difference_update(t["id"] for t in group)
        if not dry:
            commit_notes("转交之后")
    started = []
    for g in group_by_person(items):
        th = threading.Thread(target=_run, args=(g,), daemon=True)
        th.start()
        started.append(th)
    return started


_last_todo = 0.0
_todo_thread = None


def _cut_in(groups):
    """办完一组，看一眼有没有刚点了按钮卡的，有就插到最前面
    （不然前面一批串着办，刚点的卡要等很久）。还没领的现在领，领了没轮到的提前；同一个人剩下的几件跟着并到一起，不分两次找他"""
    ids = [str(t["id"]) for g in groups for t in g]
    try:
        got = _due_todos("--no-handoff", "--clicked-only", "--waiting", ",".join(ids))
    except Exception as e:  # 看不成就照原来的顺序办，不能让剩下的停在这
        log(f"看刚点了按钮的在办出错，照原来的顺序办：{str(e)[:150]}")
        return groups
    if not got:
        return groups
    fresh = {t["id"] for t in got}
    log(f"在办 {'、'.join('#' + str(t['id']) for t in got)} 刚点了按钮，插到下一个办")
    return group_by_person(got + [t for g in groups for t in g if t["id"] not in fresh])


def run_todo_queue(items, dry, night=False):
    """一次认领下来的到点在办，按人一组组串着跑，刚点了按钮的排最前；每跑完一组再看一眼有没有新点的（_cut_in）。
    要重启了：手上这个人办完就停，剩下认领了还没跑的放回去，新进程马上就能接；不放回要等认领过期（约半小时）才有人拿"""
    groups = group_by_person(sorted(items, key=lambda t: not t.get("clicked")))
    while groups:
        if _DRAIN.is_set():
            left = [t.get("id") for rest in groups for t in rest]
            log(f"在办 {left} 要重启了，不开新一轮，放回去留给新进程")
            for tid in left:
                odo("todo", "release", str(tid))
            return
        _run_todos(groups.pop(0), dry, night=night)
        if groups and not night and not _DRAIN.is_set() and in_work_hours(datetime.datetime.now(_BJ)):
            groups = _cut_in(groups)


def todo_tick(dry=False):
    """每分钟看一次到点的在办（转交的走 handoff_tick）；上班时间才看（会找人），一次一件件串着跑；
    下班时间只看标了「夜里可跑」的，只自查、办单，不找人（答应了对方夜里某个点办的事，到点要跑）"""
    global _last_todo, _todo_thread
    if time.time() - _last_todo < TODO_POLL or (_todo_thread and _todo_thread.is_alive()) or busy_cooling():
        return None
    _last_todo = time.time()
    off = not in_work_hours(datetime.datetime.now(_BJ))
    items = _due_todos("--no-handoff", *(["--anytime-only"] if off else []))
    if not items:
        return None

    def _run():
        run_todo_queue(items, dry, night=off)
        if not dry:
            commit_notes("跟进在办之后")
    _todo_thread = threading.Thread(target=_run, daemon=True)
    _todo_thread.start()
    return _todo_thread


def missed_today(state, now):
    """今天到点了、没跑的定时任务 [(名字, 几点)]（一直排不上、Mac 睡了……）"""
    out = []
    for meta, _ in jobs():
        if meta.get("enabled", "true").lower() in ("false", "no", "0"):
            continue
        at = due_at(meta.get("schedule"), now)
        if not at or at.date() != now.date():
            continue
        if not in_work_hours(at) and meta.get("anytime", "false").lower() not in ("true", "yes", "1"):
            continue  # 排在下班时间的，等下个上班时段
        last = state["jobs"].get(meta["name"])
        if not last or datetime.datetime.fromisoformat(last) < at:
            out.append((meta["name"], at.strftime("%H:%M")))
    return out


def tell_missed(now=None):
    """下班后看一次：今天有没有定时任务没跑，有就合成一条告诉主人（主人 11-30：以前没跑也没人知道）"""
    now = now or datetime.datetime.now(_BJ)
    if not is_workday(now) or not (20, 30) <= (now.hour, now.minute) < (22, 30):
        return None
    day = now.date().isoformat()
    with _lock:
        st = load_state()
        if st.get("missed_told") == day:
            return None
        st["missed_told"] = day
        save_state(st)
        running = set(_jobs_running)
    got = [x for x in missed_today(st, now) if x[0] not in running]
    if got:
        log(f"今天没跑的定时任务：{got}")
        tell_owner("今天这几个定时任务没跑：\n" + "\n".join(f"- {n}（{at}）" for n, at in got), flow="codex.job_error")
    return got


_last_missed = _last_commit = _last_checkout = _last_abilities = _last_health = 0.0
_jobs_running = set()  # 正在跑的定时任务名
JOB_PARALLEL = 3
_health_thread = None
_passive_anomalies = 0


def _note_passive_health(requested_model, served_model, effort, usage):
    global _passive_anomalies
    try:
        from . import codexhealth
        anom = codexhealth.is_passive_anomaly(requested_model, served_model, effort, usage)
    except Exception:
        anom = ""
    with _lock:
        if anom:
            _passive_anomalies += 1
            log(f"被动遥测命中异常（{anom}，连续 {_passive_anomalies} 轮）")
        else:
            _passive_anomalies = 0


def _load_state_locked():
    with _lock:
        return load_state()


def _save_state_locked(st):
    with _lock:
        save_state(st)


_house_thread = None


def housekeep_tick():
    """内务放后台线程（主人 12-21）：跟副本、导出能力、提交笔记加起来要几秒，原来排在主循环里，到点的私聊跟着等；上一趟没跑完就跳过"""
    global _house_thread
    if _house_thread is not None and _house_thread.is_alive():
        return

    def go(run=_housekeep):
        try:
            run()
        except Exception as e:
            log(f"内务出错：{e}")
    _house_thread = threading.Thread(target=go, daemon=True)
    _house_thread.start()


def _housekeep(now=None):
    """每分钟看一次漏跑、导出能力；每 10 分钟提交一次在办 / 学到的 / jobs"""
    global _last_checkout
    try:
        from . import systems
        if time.time() - _last_checkout < 60:
            raise StopIteration
        _last_checkout = time.time()
        for k in systems.refresh_checkouts(log):
            log(f"{k} 的只读副本已跟到最新")
    except StopIteration:
        pass
    except Exception as e:
        log(f"跟系统副本出错：{e}")
    global _last_missed, _last_commit, _health_thread, _passive_anomalies, _last_health
    now = now or time.time()
    if now - _last_health >= SIDE_POLL and (_health_thread is None or not _health_thread.is_alive()):  # 智力监控（codexhealth.py）：领平台点检请求 / 工作日定时槽 / 被动异常补检
        from . import codexhealth
        _last_health = now
        with _lock:
            passive_due = _passive_anomalies >= 2
            if passive_due:
                _passive_anomalies = 0
        allow_auto = not busy_cooling(now) and not model_cooling(codexhealth.DEFAULT_MODEL, now)
        _health_thread = threading.Thread(
            target=lambda: codexhealth.poll_and_run(odo, log, tell_owner, _load_state_locked, _save_state_locked,
                                                    passive_due=passive_due, allow_auto=allow_auto),
            daemon=True,
        )
        _health_thread.start()
    if now - _last_missed >= 60:
        _last_missed = now
        try:
            tell_missed()
        except Exception as e:
            log(f"看没跑成的定时任务出错：{e}")
    global _last_abilities
    if now - _last_abilities >= 60:  # 能力列表（odo ability list）收录 / 取消收录后，一分钟内写成或删掉 Codex 技能（abilities.py）
        _last_abilities = now
        try:
            export_abilities()
        except Exception as e:
            log(f"导出能力出错：{e}")
    if now - _last_commit >= 600:
        _last_commit = now
        commit_notes("定时提交")


def export_abilities():
    """已收录的能力写成 .agents/skills/odo-<slug>/SKILL.md（Codex 自动认得），其余删掉；改了就提交"""
    from . import abilities
    r = odo("ability", "list", "--all", "--json")
    if r.returncode:
        log(f"取能力清单失败：{(r.stderr or r.stdout).strip()[:200]}")
        return 0
    n = abilities.export_local(json.loads(r.stdout or "[]"), os.path.join(ROOT, ".agents", "skills"))
    if n:
        log(f"能力有 {n} 份变了，已写成 Codex 技能")
        commit_notes("能力收录有变")
    return n


# ---- 主循环 ----
def _job_safe(meta, body, at, dry):
    try:
        run_job(meta, body, at, dry)
    except Exception as e:
        log(f"定时任务 {meta.get('name')} 出错：{e}")
    finally:
        with _lock:
            _jobs_running.discard(meta["name"])


def tick(args):
    r = odo("pending")
    if r.returncode:
        log(f"取待回失败：{(r.stderr or r.stdout).strip()[:200]}")
        items = []
    else:
        try:
            items = json.loads(r.stdout or "[]")
        except ValueError:
            log(f"pending 输出看不懂：{r.stdout[:200]}")
            items = []
    if args.include_owner:
        r2 = odo("pending", "--include-owner")
        try:
            items = json.loads(r2.stdout or "[]")
        except ValueError:
            pass
    with _lock:
        st = load_state()
    started = []
    for it in items:
        if args.chat and it["chat_id"] != args.chat:
            continue
        if it["last_message_id"] in st["handled"]:
            continue
        if time.time() < ((st.get("retry") or {}).get(it["last_message_id"]) or {}).get("after", 0):
            continue  # 模型忙，约好的重试时间还没到
        if it.get("reason") != "reflect" and time.time() * 1000 < (it.get("due_ms") or 0):
            continue  # 还没到该回的时候：上班时间等 20 秒（群里只 @、只发图片文件的 60 秒），下班后的留到早上（workhours.reply_due）
        if it.get("reason") != "reflect" and "due_ms" not in it and (it.get("waiting_sec") or 0) < reply_delay(it["last_message_id"]):
            continue  # 服务端还是旧版、没给 due_ms
        with _lock:
            cur = _running.get(it["chat_id"]) or []
            if _n_running() >= MAX_PARALLEL or (cur and not can_parallel(cur, it)):
                continue
            if cur:
                it["_parallel_with"] = [m for r in cur for m in r.get("new") or []]
                log(f"⇉ {it['name']} 前一包还在跑，这包（{len(it.get('new') or [])} 条）同时接")
            it["_t0"] = time.time()
            _running.setdefault(it["chat_id"], []).append(it)
        t = threading.Thread(target=_handle_safe, args=(it, args.dry_run), daemon=True)
        t.start()
        started.append(t)
    if not args.dry_run:
        try:
            check_timeouts()
        except Exception as e:
            log(f"看超时的那几条出错：{e}")
        if not args.chat:
            try:
                rt = review_tick()
                if rt:
                    started.append(rt)
            except Exception as e:
                log(f"看待复核的出错：{e}")
    recovering = any(t.is_alive() for t in _recovering)  # 启动时接着办被打断的轮次：办完前不开新的在办、转交、定时
    if not args.no_jobs and not recovering:
        housekeep_tick()
        started += handoff_tick(args.dry_run)
        tt = todo_tick(args.dry_run)
        if tt:
            started.append(tt)
        if not args.dry_run:
            syswatch_tick()
    if not args.no_jobs and not recovering and not busy_cooling():
        with _lock:
            st_jobs, busy = load_state(), set(_jobs_running)  # 一起取：跑完先记 state 再移出，免得刚跑完的又排一遍
        for meta, body, at in due_jobs(st_jobs):
            with _lock:
                if meta["name"] in busy or meta["name"] in _jobs_running or len(_jobs_running) >= JOB_PARALLEL:
                    continue
                _jobs_running.add(meta["name"])
            t = threading.Thread(target=_job_safe, args=(meta, body, at, args.dry_run), daemon=True)
            t.start()
            started.append(t)
    return started


_syswatch_running = threading.Event()


def syswatch_tick():
    """在办等系统里的单子变（--watch "oms|YHSQ…"，odo/syswatch.py）：后台线程查，不拖慢这一轮；上一趟没跑完就跳过"""
    if _syswatch_running.is_set():
        return
    _syswatch_running.set()

    def go():
        from . import syswatch
        try:
            syswatch.tick(odo, int(time.time()), log=log)
        except Exception as e:
            log(f"系统盯单出错：{e}")
        finally:
            _syswatch_running.clear()
    threading.Thread(target=go, daemon=True).start()


# ---- 开机 / 重启（主人 11-24：Mac 不休眠，关机重启后自己拉起） ----
def _mark_path():
    return os.path.join(DATA, "running.json")


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def claim_run(now=None):
    """记下「我在跑」。返回上一次没正常退出时留下的记录（断电、被强杀），正常退出会删掉它；
    同时已经有另一个在跑就退出，免得两个进程抢着回。"""
    os.makedirs(DATA, exist_ok=True)
    try:
        with open(_mark_path(), encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = None
    if last and last.get("pid") != os.getpid() and _alive(last.get("pid")):
        sys.exit(f"已经有一个 codex-reply 在跑（pid {last.get('pid')}），这个不起了")
    with open(_mark_path(), "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "started": datetime.datetime.now(_BJ).isoformat(timespec="seconds")}, f)
    return last


def release_run(*_):
    try:
        os.remove(_mark_path())
    except OSError:
        pass


def _port_ok(hostport):
    host, _, port = hostport.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=3).close()
        return True
    except (OSError, ValueError):
        return False


def release_orphans():
    """上一个进程正处理到一半被重启 / 杀掉，它挂的 Typing 还在（owner=codex），pending 会一直跳过那条，
    要等 Typing 过期才重新接（对方那条会卡十几分钟没人接）。同时只有一个 codex-reply，
    所以启动时还挂着的 codex Typing 都是遗留的：撤掉，让这些消息马上重新进待回。"""
    r = odo("thinking", "list")
    try:
        rows = json.loads(r.stdout or "[]")
    except ValueError:
        return []
    mids = [x["message_id"] for x in rows if x.get("owner") == OWNER]
    for mid in mids:
        odo("thinking", "stop", mid, "--stop-reason", "orphan")  # 记成 orphan：群里「认领过就算看过」不算它，才会重新接
        log(f"撤掉上次没处理完留下的 Typing：{mid}（马上重新接）")
    return mids


def wait_ready(interval=10, warn_after=600):
    """开机时网络、模型代理可能还没起来：等代理能连上（没配代理就不等）、服务能回 pending，再开始拉活"""
    t0, told = time.time(), False
    while True:
        proxy = not PROXY or _port_ok(PROXY)
        try:
            hub = odo("pending", timeout=30).returncode == 0
        except subprocess.TimeoutExpired:  # Mac 刚重启时服务端可能 30 秒没回：算没通接着等，不让进程直接退出反复起
            hub = False
        if proxy and hub:
            if time.time() - t0 > interval:
                log(f"等了 {int(time.time() - t0)} 秒，模型代理和服务都连上了")
            return
        missing = "、".join(x for x, ok in (("模型代理 " + (PROXY or "-"), proxy), ("服务（odo pending）", hub)) if not ok)
        if not told and time.time() - t0 > warn_after:
            log(f"{warn_after // 60} 分钟了还连不上：{missing}")
            if hub:  #服务端通才发得出去
                try:
                    tell_owner(f"Codex 代回起不来：{warn_after // 60} 分钟了还连不上 {missing}。这段时间私聊没人回（20 分钟没人认领服务端会提醒你）。",
                               flow="codex.reply_error")
                except subprocess.TimeoutExpired:
                    log("通知主人超时，接着等")
            told = True
        time.sleep(interval)


# ---- 重启不打断正在跑的轮次（主人 12-08）----
# 防的是：重启时正在跑的那轮刚问完别人，还没回提的人、没改在办就被杀，下一轮按旧在办又要去问一遍。现在：收到 SIGTERM 不再接新活，等手上的轮次跑完再退（--restart 只发信号、马上返回，
# launchd 等它退了自己拉起；kickstart -k / bootout 只给 60 秒）；万一还是被强杀（断电、60 秒到了被 SIGKILL），正在跑的记在 inflight.json，
# 下次启动接着原对话办完：它看得到自己已经发过、问过什么。
_DRAIN = threading.Event()
DRAIN_MAX = RUN_TIMEOUT + 180   # 最长等这么久：一轮最多 RUN_TIMEOUT，模型忙换备用再跑也在里面；等重启时不再续（_continue_timeout）
DRAIN_HEARTBEAT = 60            # 等的时候照样来拉一下待回，服务端才不会当成 Mac 上的进程挂了
_inflight_lock = threading.Lock()
_work = []                      # 已经开跑的线程（回复、在办、转交、定时、复核），等它们跑完再退
_recovering = []                # 启动时接着办的线程：跑完之前不开新的在办、转交、定时，免得同一件事两轮一起办
RESTART_RESUME = ("上一轮跑到一半，代回进程重启把它打断了，没跑完。接着把这件事办完：先看这段对话里你已经做了什么，"
                  "已经发出去的消息别重发、已经问过的人别再问；没做完的接着做（该回对方的回、在办照常更新），最后照常写结果行。")
_CHAT_TRIGGERS = ("message", "resend_blocked", "discover", "reflect")  # 这几种的消息启动时会被放回待回，由接着回的那轮续原对话


def _inflight_path():
    return os.path.join(DATA, "inflight.json")


def _inflight_load():
    try:
        with open(_inflight_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _inflight_save(d):
    os.makedirs(DATA, exist_ok=True)
    tmp = _inflight_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _inflight_path())


def _inflight_set(run_id, **kw):
    try:
        with _inflight_lock:
            d = _inflight_load()
            d.setdefault(run_id, {}).update({k: v for k, v in kw.items() if v is not None})
            _inflight_save(d)
    except OSError as e:
        log(f"记正在跑的轮次失败：{e}")


def _inflight_drop(run_id):
    try:
        with _inflight_lock:
            d = _inflight_load()
            if d.pop(run_id, None) is not None:
                _inflight_save(d)
    except OSError as e:
        log(f"记正在跑的轮次失败：{e}")


def _on_stop_signal(*_):
    """SIGTERM（launchctl kickstart -k / bootout、codex-reply --restart）：只做标记，主循环看到就不再接新活、等跑完再退"""
    if _DRAIN.is_set():
        return
    _DRAIN.set()


def _alive_work():
    return [t for t in _work if t.is_alive()]


def drain_and_exit(max_wait=None):
    """不再接新活，等正在跑的轮次跑完；最长 DRAIN_MAX，过了还没完的留在 inflight.json，下次启动接着办"""
    max_wait = DRAIN_MAX if max_wait is None else max_wait
    left = _alive_work() + [t for t in [*_recovering, _house_thread] if t is not None and t.is_alive()]  # 内务可能正提交笔记，别断在半截
    if left:
        log(f"收到停止信号：不再接新活，等正在跑的 {len(left)} 个跑完再退（最多 {max_wait // 60} 分钟）")
    deadline, beat = time.time() + max_wait, 0.0
    while left and time.time() < deadline:
        if time.time() - beat >= DRAIN_HEARTBEAT:
            beat = time.time()
            odo("pending", timeout=30)  # 只为记心跳，结果不用
        left[0].join(timeout=min(5, max(0.1, deadline - time.time())))
        left = [t for t in left if t.is_alive()]
    if left:
        log(f"等了 {max_wait // 60} 分钟还有 {len(left)} 个没跑完，先退；下次启动接着原对话办")
    else:
        log("正在跑的都跑完了，退出")
    release_run()
    sys.exit(0)


def request_restart():
    """odo codex-reply --restart：给正在跑的代回发 SIGTERM 就返回，它跑完手上的轮次自己退，launchd 再拉起新代码。
    别用 launchctl kickstart -k：它卡着等旧进程退出，用户级服务 launchd 最多等 60 秒就 SIGKILL（ExitTimeOut 写再大也没用）"""
    try:
        with open(_mark_path(), encoding="utf-8") as f:
            pid = json.load(f).get("pid")
    except (OSError, ValueError):
        pid = None
    if not pid or not _alive(pid):
        print(f"代回没在跑；起它：launchctl kickstart gui/$(id -u)/com.{botconfig.SLUG}.codex-reply")
        return 1
    os.kill(int(pid), signal.SIGTERM)
    n = len(_inflight_load())
    print(f"已通知代回（pid {pid}）重启：" + (f"正在跑的 {n} 轮跑完就退，launchd 接着拉起新代码（最多等 {DRAIN_MAX // 60} 分钟）"
                                         if n else "手上没有在跑的，马上退，launchd 接着拉起新代码"))
    return 0


def recover_interrupted():
    """上次被强杀时还在跑的轮次：服务端上记成 interrupted；回消息的那种，消息已被 release_orphans 放回待回，
    把它那条对话记成这个会话的长期对话，接着回的那轮就续它；在办、转交、定时、复核这种，后台接着原对话办完"""
    left = _inflight_load()
    if not left:
        return []
    try:
        _inflight_save({})
    except OSError:
        pass
    started = []
    for run_id, r in left.items():
        _run_record("end", run_id, "--status", "interrupted", "--stop-reason", "restart", "--code", 143,
                    "--outcome", "unknown", "--result", "被重启打断，启动时接着办")
        thread, name, trigger, cid = r.get("thread"), r.get("name") or "", r.get("trigger") or "", r.get("chat_id") or ""
        if not thread:
            log(f"上次被打断的 {name or run_id} 还没开出对话，没法接着办")
            continue
        if cid and trigger.startswith(_CHAT_TRIGGERS):
            if name.endswith("--并行"):
                continue
            with _lock:
                st = load_state()
                prev = st["chats"].get(cid) or {}
                if prev.get("session") != thread:
                    st["chats"][cid] = {**prev, "session": thread, "via": "app"}
                    save_state(st)
            log(f"上次被打断的 {name}：消息放回待回了，接着回时续原对话 {thread}")
            continue
        log(f"上次被打断的 {name}：接着原对话办完")
        meta = {"chat_id": cid, "message_id": r.get("message_id") or "", "trigger": "restart_resume",
                **{k: r[k] for k in ("subject", "todo_ids") if r.get(k)}}

        def _go(thread=thread, name=name, meta=meta, effort=r.get("effort")):
            try:
                code, _, final = run_codex(RESTART_RESUME, thread, tag="restart", name=name, effort=effort, meta=meta)
                log(f"接着办完 {name}：code={code} {_result_line(final)[:120]}")
            except Exception as e:
                log(f"接着办 {name} 出错：{e}")
            commit_notes(f"接着办被打断的 {name} 之后")
        t = threading.Thread(target=_go, daemon=True)
        t.start()
        started.append(t)
    return started


def main(args):
    if getattr(args, "restart", False):
        sys.exit(request_restart())
    if not os.path.exists(CODEX):
        sys.exit(f"找不到 Codex 命令行：{CODEX}（ChatGPT.app 里自带；别处的设 ODO_CODEX_BIN）")
    last = None
    if not args.once:
        last = claim_run()
        signal.signal(signal.SIGTERM, _on_stop_signal)  # 正常退出：等正在跑的轮次跑完再退（drain_and_exit）
        signal.signal(signal.SIGINT, _on_stop_signal)
        from . import codexhome
        split = codexhome.ensure()
        trust = codexhome.trust_hooks(CODEX)  # 守卫：hook 要信任过才会跑
        log(f"守卫 hook：{trust}")
        if trust != "trusted":
            tell_owner(f"Odo 的守卫没生效（{trust[:120]}）：代回现在拦不住临时脚本取凭证、lark-cli 写表、改仓库文件，找开发会话看一下。", flow="codex.reply_notice")
        if split:
            log(f"~/.codex-{botconfig.SLUG} 里这几项不再是软链接，和 ~/.codex 分开了：{split}")
            if "auth.json" in split:
                tell_owner(f"Odo 的 Codex 登录和你自己的分开了（~/.codex-{botconfig.SLUG}/auth.json 不再是软链接），两边会各自刷新，可能有一边掉登录，找开发会话看一下。", flow="codex.reply_notice")
        wait_ready()
        release_orphans()
        _recovering[:] = recover_interrupted()
        if last:
            tell_owner(f"Codex 代回上次没正常退出（北京时间 {str(last.get('started'))[5:16].replace('T', ' ')} 起的那次，可能断电、死机或被强杀），"
                       f"现在已经重新起来了。断开期间 3 小时内的私聊会接着回。", flow="codex.reply_restart")
    log(f"Codex 代回启动：每 {POLL} 秒看一次待回{'（试跑，不发给对方）' if args.dry_run else ''}")
    if not args.dry_run:
        commit_notes("启动时补交")  # 上次没来得及提交的（比如提交时撞锁）启动时补上
    while not _DRAIN.is_set():
        try:
            started = tick(args)
        except Exception as e:
            log(f"这一轮出错：{e}")
            started = []
        if args.once:
            for t in [*started, *([_house_thread] if _house_thread else [])]:
                t.join()
            return
        _work[:] = _alive_work() + list(started)
        _DRAIN.wait(POLL)
    drain_and_exit()
