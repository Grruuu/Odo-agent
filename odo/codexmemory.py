"""机器人办过的对话里值得留的东西，拿给记忆整理任务 memory-distill。

三处来源，任务每天用这条命令一批批取走，挑出值得留的，落进机器人自己的「能力 / 个人能力」（主人、本人在平台审）：
  - talks()：机器人自己办过的对话，从本机的运行记录和对话文件里现拼，不调模型。每条带对方原话、它的步骤和结论、系统报的错。
  - 机器人自己的 Codex 记忆（~/.codex-<slug>/memories）：代回起 codex 时关着 memories（codexhome.OFF_FEATURES），
    以前开着时留下的文件，没整理完的接着整理完。
    关的原因：每条新对话开头被塞上万字、多半还要再翻一遍 MEMORY.md，后台整理也占额度，内容又没人审。
  - 主人自己的 Codex 记忆（~/.codex/memories）：所有项目都拿，
    标 source=dev，有没有用由 memory-distill 判断；只读，他那边照常开着，机器人的东西不会写回去。

Codex 记忆的两种文件：rollout_summaries/*.md 每条对话一份摘要（开头有 cwd、thread_id、updated_at）；
MEMORY.md 按「# Task Group」归好的可复用办法（`applies_to: cwd=…` 标着属于哪个项目）。

    python3 -m odo codex-memory --new           # 还没整理过的，一批最多 1.5 万字
    python3 -m odo codex-memory --new --ack     # 整理完了：把上一次 --new 给的那批记成看过
    python3 -m odo codex-memory --days 2        # 最近两天的（不管看没看过）
"""
import hashlib
import datetime
import json
import os
import re
import tempfile

from . import codexhome
from . import botconfig

MEM_DIR = os.path.expanduser(os.environ.get("ODO_CODEX_MEMORIES") or os.path.join(codexhome.HOME, "memories"))
DEV_DIR = os.path.expanduser(os.environ.get("ODO_DEV_MEMORIES") or os.path.join(codexhome.USER_HOME, "memories"))
ODO_CWD = botconfig.ROOT
_P = re.escape(os.path.expanduser("~/Projects/"))
_END = r"(?=$|[/;,\s])"
# 项目 → 认哪些目录（含 worktree）
PROJECTS = {"odo": re.compile(re.escape(botconfig.ROOT) + _END)}


def _projects(text, dev):
    """这段文字里的目录属于哪些项目。Odo 自己的记忆只认 Odo；主人的全要，没登记的项目标 other"""
    got = [k for k, rx in PROJECTS.items() if (dev or k == "odo") and rx.search(text)]
    return got or (["other"] if dev else [])


def _head(text):
    """摘要开头的 key: value 几行"""
    meta = {}
    for line in text.splitlines()[:12]:
        m = re.match(r"^(thread_id|updated_at|cwd|rollout_path):\s*(.+)$", line.strip())
        if m:
            meta[m.group(1)] = m.group(2).strip()
    return meta


def summaries(days=1, now=None, mem_dir=None, dev=False):
    """最近 days 天更新过的对话摘要：默认 cwd 是 Odo 的；dev=True 是主人自己的记忆，所有项目都要"""
    root = os.path.join(mem_dir or MEM_DIR, "rollout_summaries")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cut = now - datetime.timedelta(days=days)
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for n in names:
        if not n.endswith(".md"):
            continue
        try:
            with open(os.path.join(root, n), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        meta = _head(text)
        projects = _projects(meta.get("cwd", ""), dev)
        if not projects:
            continue
        try:
            at = datetime.datetime.fromisoformat(meta.get("updated_at", "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if at < cut:
            continue
        body = text.split("\n\n", 1)[1] if "\n\n" in text else text
        out.append({"file": n, "thread_id": meta.get("thread_id"), "updated_at": meta.get("updated_at"),
                    "source": "dev" if dev else "odo", "projects": projects, "cwd": meta.get("cwd"), "text": body.strip()})
    return out


def task_groups(mem_dir=None, dev=False):
    """MEMORY.md 里 applies_to 是 Odo 的办法组（整段原文）；dev=True 同 summaries"""
    try:
        with open(os.path.join(mem_dir or MEM_DIR, "MEMORY.md"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for block in re.split(r"\n(?=# Task Group:)", text):
        if not block.startswith("# Task Group:"):
            continue
        m = re.search(r"^applies_to: cwd=(.*)$", block, re.M)
        projects = _projects(m.group(1).split("; reuse_rule")[0] if m else "", dev)
        if not projects:
            continue
        title = block.splitlines()[0][len("# Task Group:"):].strip()
        # 摘要文件清单对整理没用，去掉省篇幅
        block = re.sub(r"### rollout_summary_files\n(?:- .*\n?)+", "", block)
        out.append({"title": title, "source": "dev" if dev else "odo", "projects": projects, "text": block.strip()})
    return out


BJ = datetime.timezone(datetime.timedelta(hours=8))
SEEN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "codex", "memory-seen.json")


def _key(x):
    return x.get("key") or x.get("file") or "group:" + hashlib.sha1(x["text"].encode()).hexdigest()


class SeenError(RuntimeError):
    """已读 / 待确认文件在但读不了：宁可报错，也不拿空集合去覆盖"""


def _load_seen(path=None):
    """没有文件算空；文件在却读不了、不是列表就报错，不当成空"""
    path = path or SEEN
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as e:
        raise SeenError(f"{path} 读不了（{e}），没动任何文件；先修好这个文件再确认") from e
    if not isinstance(data, list):
        raise SeenError(f"{path} 不是列表，没动任何文件；先修好这个文件再确认")
    return set(data)


def _write_json(path, data):
    """写同目录临时文件再整体替换：中途失败原文件不变（以前先 w 打开再读，历史已读被截断）"""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---- Odo 自己办过的对话 ----
RUNS = os.path.join(os.path.dirname(SEEN), "runs.jsonl")
SESSIONS = os.path.join(codexhome.HOME, "sessions")
TALK_FROM = "2026-12-28T00:00:00+08:00"  # 从这天起的对话才整理（Codex 后台记忆关掉的那天；更早的它已经整理过）
TALK_DAYS = 14  # 只往前看这么多天，看过的记号也只留这么久
_KIND = {"reply": "回话", "todo": "在办", "todo_group": "几件在办一起", "job": "定时任务"}
# 只是看了一眼还没动静的轮次：对方没说话、也没办成什么，没有东西可学。只看结果词，不看后面的「｜等对方」：
# 办了一步再等人的也这么写，连它一起滤会漏掉真办成了事的轮次
_IDLE = re.compile(r"结果：\s*(?:都?还在等|已查完|不用发|不用回|没有|不用催)")
# 业务系统报的错。Odo 自己的守卫（说话检查、重复发送……）拦下来的不算，那些手册里都有
_FAILED = re.compile(r'"status":\s*"failed",\s*"message":\s*"((?:[^"\\]|\\.)+)"')
_ROLLOUT = re.compile(r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:_[0-9a-f-]{36})?\.jsonl$")


def _clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _runs(since, path=None):
    """since（ISO，北京时间）之后办事的轮次，按对话归好：{session: [row, …]}"""
    out = {}
    try:
        f = open(path or RUNS, encoding="utf-8")
    except OSError:
        return out
    with f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") in _KIND and r.get("session") and r.get("at", "") > since and not r.get("dry") and r.get("name") != "memory-distill":
                out.setdefault(r["session"], []).append(r)
    return out


def _rollouts(ids, root=None):
    """对话 id → 它的流水文件。一条对话可能分几份"""
    out = {}
    for d, _, names in os.walk(root or SESSIONS):
        for n in names:
            m = _ROLLOUT.search(n)
            if m and m.group(1) in ids:
                out.setdefault(m.group(1), []).append(os.path.join(d, n))
    return {k: sorted(v) for k, v in out.items()}


def _steps(paths):
    """流水里 Odo 说的每一句、业务系统报的每个错：[(北京时间 ISO, "say"/"err", 文字)]"""
    out = []
    for p in paths:
        try:
            f = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for line in f:
                if '"item_completed"' not in line or not ('"AgentMessage"' in line or '"CommandExecution"' in line):
                    continue
                try:
                    o = json.loads(line)
                    at = datetime.datetime.fromisoformat(o["timestamp"].replace("Z", "+00:00")).astimezone(BJ).isoformat(timespec="seconds")
                    it = o["payload"]["item"]
                except (ValueError, KeyError, TypeError):
                    continue
                if it.get("type") == "AgentMessage":
                    out.append((at, "say", "".join(c.get("text") or "" for c in it.get("content") or [] if isinstance(c, dict))))
                elif it.get("type") == "CommandExecution" and it.get("exit_code"):
                    out += [(at, "err", e) for e in _FAILED.findall(str(it.get("aggregated_output") or ""))]
    return out


def talks(since=None, seen=(), runs_path=None, sessions=None, now=None):
    """Odo 办过、还没整理过的对话，一条对话一份。接着聊的只给新的那几轮；光是「还在等」的轮次不给，也不去读它的流水"""
    now = now or datetime.datetime.now(BJ)
    since = max(since or "", TALK_FROM, (now - datetime.timedelta(days=TALK_DAYS)).isoformat(timespec="seconds"))
    last = {}
    for k in seen:
        if k.startswith("talk:"):
            sid, at = k[5:].split("@", 1)
            last[sid] = max(last.get(sid, ""), at)
    todo = {s: [r for r in rows if r["at"] > last.get(s, "")] for s, rows in _runs(since, runs_path).items()}
    todo = {s: rows for s, rows in todo.items() if any(not _idle(r) for r in rows)}
    files = _rollouts(set(todo), sessions)
    out = []
    for sid, rows in todo.items():
        steps, parts, lo = _steps(files.get(sid, [])), [], None
        for r in rows:
            if _idle(r):
                continue
            start = (datetime.datetime.fromisoformat(r["at"]) - datetime.timedelta(seconds=(r.get("secs") or 0) + 5)).isoformat(timespec="seconds")
            mine = [x for x in steps if max(start, lo or "") <= x[0] <= r["at"]]
            lo, final = r["at"], (r.get("final") or "").strip()
            errs = list(dict.fromkeys(_clip(t, 200) for _, k, t in mine if k == "err"))
            says = [_clip(t, 200) for _, k, t in mine if k == "say" and t.strip() and t.strip() != final]
            L = [f"## {r['at'][5:16].replace('T', ' ')} {_KIND[r['kind']]}{_what(r)}"]
            L += [f"对方说：{_clip(r['said'], 400)}"] if r.get("said") else []
            L += [f"步骤：{' / '.join(says[:8])}"] if says else []
            L += [f"系统报错：{'；'.join(errs[:4])}"] if errs else []
            L += [f"结论：{_clip(final, 600)}"] if final else []
            parts.append("\n".join(L))
        who = next(filter(None, (r.get("name") or r.get("for") or r.get("title") for r in rows)), "")
        out.append({"key": f"talk:{sid}@{rows[-1]['at']}", "title": who, "updated_at": rows[-1]["at"], "source": "odo", "text": "\n\n".join(parts)})
    return sorted(out, key=lambda x: x["updated_at"])


def _idle(r):
    return not r.get("said") and bool(_IDLE.search(r.get("final") or ""))


def _what(r):
    """这一轮是哪件事"""
    if r["kind"] == "todo":
        return f" #{r.get('todo_id')} {r.get('title') or ''}".rstrip()
    if r["kind"] == "todo_group":
        return " " + "、".join(f"#{i}" for i in r.get("todo_ids") or [])
    return f" {r['name']}" if r["kind"] == "job" and r.get("name") else ""


def _prune(keys, now=None):
    """过了 TALK_DAYS 的对话不会再给，记号也不用留"""
    cut = ((now or datetime.datetime.now(BJ)) - datetime.timedelta(days=TALK_DAYS)).isoformat(timespec="seconds")
    return {k for k in keys if not k.startswith("talk:") or k.split("@", 1)[1] > cut}


def _merge(*lists):
    """两边同一份（12-01 复制过去的）只留前面那条"""
    out, had = [], set()
    for x in (x for lst in lists for x in lst):
        if _key(x) not in had:
            had.add(_key(x))
            out.append(x)
    return out


def collect(days, mem_dir=None, dev_dir=None):
    dev_dir = dev_dir or DEV_DIR
    return (_merge(summaries(days, mem_dir=mem_dir), summaries(days, mem_dir=dev_dir, dev=True)),
            _merge(task_groups(mem_dir), task_groups(dev_dir, dev=True)))


def new_items(mem_dir=None, seen_path=None, dev_dir=None):
    seen = _load_seen(seen_path)
    sums, groups = collect(3650, mem_dir, dev_dir)
    return [x for x in sums if _key(x) not in seen], [x for x in groups if _key(x) not in seen]


def ack(sums, groups, seen_path=None):
    path = seen_path or SEEN
    _write_json(path, sorted(_load_seen(path) | {_key(x) for x in sums + groups}))


BATCH = os.path.join(os.path.dirname(SEEN), "memory-batch.json")
BATCH_CHARS = 15000  # 一批最多这么多字：再多会话里显示不全，会把没看到的也记成看过


def batch(sums, groups, limit=BATCH_CHARS):
    """(这一批的对话和摘要, 这一批的办法组, 还剩几条)。Odo 自己的排前面；至少给一条"""
    items = sorted(sums + groups, key=lambda x: x["source"] != "odo")
    n, size = 0, 0
    for x in items:
        size += len(x["text"])
        if n and size > limit:
            break
        n += 1
    take = items[:n]
    one = lambda x: "file" in x or "key" in x  # noqa: E731
    return [x for x in take if one(x)], [x for x in take if not one(x)], len(items) - n


def ack_batch(batch_path=None, seen_path=None):
    """只把上次 --new 给出去的那一批并进已读（先读全历史再整体替换）；写成了才删待确认批次，失败两样都不动"""
    path, seen_path = batch_path or BATCH, seen_path or SEEN
    keys = _load_seen(path)
    if keys:
        _write_json(seen_path, sorted(_prune(_load_seen(seen_path) | keys)))
        os.remove(path)
    return len(keys)


def main_json(args):
    try:
        return _main_json(args)
    except SeenError as e:
        raise SystemExit(str(e))


def _main_json(args):
    if args.new and args.ack:
        return json.dumps({"acked": ack_batch()}, ensure_ascii=False)
    left = 0
    if args.new:
        sums, groups = new_items()
        sums, groups, left = batch(talks(seen=_load_seen()) + sums, groups)
        _write_json(BATCH, [_key(x) for x in sums + groups])
    else:
        sums, groups = collect(args.days)
        sums = talks((datetime.datetime.now(BJ) - datetime.timedelta(days=args.days)).isoformat(timespec="seconds")) + sums
    return json.dumps({"talks": [{k: x[k] for k in ("title", "updated_at", "text")} for x in sums if "key" in x],
                       "summaries": [x for x in sums if "key" not in x], "task_groups": groups, "left": left}, ensure_ascii=False, indent=1)
