"""在办等系统里的东西变：本机代回进程定时查，变了就把这件在办提到现在。

机器人答应了「单子好了告诉你」，在办却只等对方说话；单子自己办好了、没人说话，就没人叫 Codex。

建在办时写 `--watch`，能盯三类：
- `<系统>|<单号>`：系统在 systems.json 里登记 `watch_cmd`（一条 shell 命令，`{ticket}` 换成单号），命令只读地打印 JSON：
  {"tasks": [{"task_id", "status", "status_label", "current_step", "next_step", "group", "cancelled"}]}。
  任务数、状态、当前步骤有变化就叫。
- `mail|邮件往来 thread_id[|ou_本人]`：本人飞书邮箱里这段往来有新来信就叫（只看最新一封来信的编号，不读正文）。
- `sheet|app|table|record|字段,字段[|ou_本人]`：多维表这一行的这几格变了就叫（用本人给机器人的授权读；读不了不发授权卡）。
  后两类走服务端的只读探针 `watch-probe`（odo/watchprobe.py）。

流水线管的在办（建的时候带 `--pipeline 系统.工具`）：每次查到结果先交给那个系统仓库里登记的工具
（`<工具> tick`，标准输入给查到的结果和它自己记的 ctx），它回 `{"action": …}`：`none` 不用叫（它自己办了，或者还不用办）、
`wake` 把 text 交给 Codex、`default` 照下面的老办法。工具跑不了、回的看不懂，也照老办法，不会因为它坏了就没人管。

变了就 `todo note --next +0m`，Codex 马上接着看。第一次查到只记下来、不叫（建在办时 Codex 刚查过）。
Codex 正在看这件（checking_until 没过）时不叫，下一轮再比。每趟查完把「都查得通」的在办报给 hub（`todo beat`），
`todo show` 里的「盯着呢」靠这个。

要给某个系统单独定规矩，往下面几张表里登记（键是 systems.json 里的系统名），默认都是空的：
EVERY（多久真查一次）、PIPE_EVERY（流水线管的在办多久查一次）、CONFIRM（连着两次查到同一个新状态才算变）、
BLIND（查到的结果里看不看得出「有一段这边看不到」）、SIG / TEXT（怎么算变了、怎么说给 Codex）。
"""
import json
import os
import subprocess
import sys

INTERVAL = 5 * 60   # 多久转一趟
# 每类多久真查一次；没登记的系统每趟都查。每查一次都可能以本人的名义记一条审计，查得太勤审计里全是它
EVERY = {"mail": 10 * 60, "sheet": 15 * 60}
# 流水线管的在办可以比平常查得勤：回填、告诉提的人都靠这一查来推，对方正等着。
# 工具回了 default（之后的事它不管了）就回到平常的间隔
PIPE_EVERY = {}


def every(kind, pipe=None):
    base = EVERY.get(kind, INTERVAL)
    return PIPE_EVERY.get(kind, base) if pipe else base


CONFIRM = set()     # 这类要连着两次查到同一个新状态才算变了（系统偶尔读不全的）；等确认的那次下一趟就查，不等满间隔
LABEL = {"mail": "邮件往来", "sheet": "表格这一行"}
TIMEOUT = 30
PIPELINE_TIMEOUT = 180   # 流水线工具一趟最多跑多久（它可能要回填表、读回、发一条消息）
MAX_TICKETS = 3     # 同一件最多盯几张单
STATUS = {"succeeded": "已完成", "failed": "失败", "cancelled": "已作废"}


def label(kind):
    from . import systems
    return LABEL.get(kind) or (systems.get(kind) or {}).get("label") or kind


def _state_path():
    from .codexreply import DATA
    return os.path.join(DATA, "syswatch.json")


def _load():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"last": 0, "sigs": {}}


def _save(st):
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


def fetch_ticket(kind, ticket):
    """跑这个系统登记的 watch_cmd 查这张单；查不成返回 None，不当成「变了」"""
    import shlex
    from . import systems
    cmd = (systems.get(kind) or {}).get("watch_cmd")
    if not cmd:
        return None
    try:
        r = subprocess.run(cmd.replace("{ticket}", shlex.quote(str(ticket))), shell=True,
                           capture_output=True, text=True, timeout=TIMEOUT)
        return json.loads(r.stdout) if not r.returncode else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _probe(run, *args):
    """服务端的只读探针（watch-probe）：查不成、读不了都返回 None；它自己不会发授权卡"""
    try:
        d = json.loads(run("watch-probe", *args).stdout or "null") or {}
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return None
    return d if d.get("ok") else None


def mail_thread(rule, user, run, seen=None):
    if not user:
        return None
    return _probe(run, "mail", rule["ticket"], "--user", user, *(["--seen", str(seen)] if seen is not None else []))


def sheet_row(rule, user, run):
    if not user:
        return None
    return _probe(run, "sheet", "--user", user, "--app", rule["app"], "--table", rule["table"], "--record", rule["ticket"],
                  "--fields", ",".join(rule.get("fields") or []))


PROBES = ("mail", "sheet")   # 走只读探针的两类，不用在 systems.json 登记


class _Fetch(dict):
    """能盯的：邮件、表格两类探针，加上 systems.json 里登记了 watch_cmd 的系统"""
    def __contains__(self, kind):
        from . import systems
        return kind in PROBES or bool((systems.get(kind) or {}).get("watch_cmd"))

    def __getitem__(self, kind):
        return lambda ticket: fetch_ticket(kind, ticket)


FETCH = _Fetch()


def _fetch(rule, todo, run, old=None):
    """old：上次记下的签名（邮件用它告诉探针上次看到哪封，没变化就不记审计）"""
    kind, user = rule["type"], rule.get("user") or todo.get("for_open_id")
    if kind == "mail":
        return mail_thread(rule, user, run, seen=(old or [None])[0])
    if kind == "sheet":
        return sheet_row(rule, user, run)
    return FETCH[kind](rule["ticket"])


def signature(info):
    """看得出「变了」的部分：每个任务的状态和当前步骤；作废的也算"""
    return sorted(f"{t.get('task_id')}|{t.get('status')}|{t.get('current_step')}|{t.get('cancelled') or ''}"
                  for t in info.get("tasks") or [])


def describe(info):
    tasks = info.get("tasks") or []
    if not tasks:
        return "还没有任务"
    return "；".join(f"{t.get('group') or '-'} {STATUS.get(t.get('status'), t.get('status_label') or t.get('status'))}"
                    + (f"，做到「{t['current_step']}」" if t.get("current_step") else "")
                    + (f"，下一步「{t['next_step']}」" if t.get("next_step") else "")
                    for t in tasks)


# 查得通、但有一段这边看不到（例如货已经交给承运商、系统里没有轨迹）：登记 {系统: 函数(info) → bool}。
# 命中的在办报「盯着呢」时带上 blind，空等的间隔不拉长，Codex 照旧到点自己去查
BLIND = {}


def _mail_sig(info):
    return [str(info.get("last_in_id") or 0)]


def _mail_text(info):
    return (f"{info.get('last_in_from') or '对方'} {info.get('last_in_at') or ''} 来信了".replace("  ", " ")
            + (f"（{info['subject'][:40]}）" if info.get("subject") else "")) if info.get("last_in_id") else "还没有来信"


def _sheet_sig(info):
    return sorted(f"{k}={v}" for k, v in (info.get("values") or {}).items())


def _sheet_text(info):
    return "，".join(f"{k}：{(v[:60] + '…') if len(v) > 60 else (v or '空')}" for k, v in (info.get("values") or {}).items())


# 没登记的系统按 watch_cmd 的标准输出算（signature / describe）
SIG = {"mail": _mail_sig, "sheet": _sheet_sig}
TEXT = {"mail": _mail_text, "sheet": _sheet_text}


def pipeline_of(todo):
    try:
        p = (json.loads(todo.get("watch") or "null") or {}).get("pipeline")
    except ValueError:
        return None
    return p if isinstance(p, dict) and p.get("tool") else None


def _work_hours(now):
    from . import workhours
    try:
        import datetime
        return bool(workhours.in_work_hours(datetime.datetime.fromtimestamp(now, workhours.BJ)))
    except Exception:
        return True


def run_pipeline(pipe, todo, rule, info, changed, now):
    """把查到的结果交给流水线工具；工具没登记、跑不了、回的看不懂都返回 None（照老办法办）"""
    from . import systems
    try:
        path = systems.tool(*str(pipe["tool"]).split(".", 1))
        if not path or not os.path.isfile(path):
            return None
        from .codexreply import _env
        payload = {"todo": {k: todo.get(k) for k in ("id", "title", "for_name", "for_open_id", "chat_id", "source_message_id", "created_at")},
                   "rule": rule, "ctx": pipe.get("ctx") or {}, "info": info, "changed": bool(changed), "now": now,
                   "work_hours": _work_hours(now)}   # 现在是不是上班时间：要对人说话的事工具留到上班再说
        r = subprocess.run([sys.executable, path, "tick"], input=json.dumps(payload, ensure_ascii=False), env=_env(),
                           capture_output=True, text=True, timeout=PIPELINE_TIMEOUT)
        out = json.loads(r.stdout or "null") if not r.returncode else None
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None
    return out if isinstance(out, dict) and out.get("action") in ("none", "wake", "default") else None


def rules(todo):
    try:
        w = json.loads(todo.get("watch") or "null") or {}
    except ValueError:
        return []
    return [r for r in w.get("rules") or [] if r.get("type") in FETCH and r.get("ticket")
            and (r["type"] != "sheet" or (r.get("app") and r.get("table") and r.get("fields")))]


def tick(run, now, fetch=None, log=print, force=False, pipeline=None):
    """run：跑 odo 命令的函数（codexreply.odo）；fetch(类型, 单号) 默认查真系统；pipeline 默认 run_pipeline。返回这轮叫起来的在办编号"""
    st = _load()
    if not force and now - (st.get("last") or 0) < INTERVAL:
        return []
    st["last"] = now
    r = run("todo", "list")
    if r.returncode:
        _save(st)
        log(f"系统盯单：取在办失败 {(r.stderr or r.stdout).strip()[:200]}")
        return []
    try:
        open_todos = json.loads(r.stdout or "[]")
    except ValueError:
        _save(st)
        return []
    sigs, at, pend, blind = st.get("sigs") or {}, st.get("at") or {}, st.get("pend") or {}, st.get("blind") or {}
    idle = st.get("pipe_idle") or {}   # 流水线工具上一趟回了 default（这张单它不管了）：不再按它的短间隔查
    keep, woke, healthy, dark = set(), [], [], []
    for t in open_todos:
        rs = rules(t)[:MAX_TICKETS]
        if not rs:
            continue
        busy = (t.get("checking_until") or 0) >= now
        pipe = pipeline_of(t)
        changed, handed = [], []
        for rule in rs:
            kind = rule["type"]
            key = f"{t['id']}:{kind}:{rule['ticket']}"
            keep.add(key)
            if busy:
                continue   # Codex 正在看这件：它会自己查，下一轮再比
            if not force and key not in pend and now - (at.get(key) or 0) < every(kind, None if idle.get(key) else pipe):
                continue
            info = fetch(kind, rule["ticket"]) if fetch else _fetch(rule, t, run, sigs.get(key))
            if info is None:
                continue
            at[key] = now
            blind[key] = bool(kind in BLIND and BLIND[kind](info))
            sig = SIG.get(kind, signature)(info)
            moved = None
            if key not in sigs:
                sigs[key] = sig
                pend.pop(key, None)
            elif sigs[key] == sig:
                pend.pop(key, None)
            elif kind in CONFIRM and pend.get(key) != sig:
                pend[key] = sig     # 先记着，下一趟再查到同一个才算
                continue
            else:
                sigs[key] = sig
                pend.pop(key, None)
                moved = f"{label(kind)} {rule['ticket']}：{TEXT.get(kind, describe)(info)}"
            # 流水线管的：没变也交给它（审批等太久这类按时间算的事只有它知道），它说怎么办就怎么办
            got = (pipeline or run_pipeline)(pipe, t, rule, info, bool(moved), now) if pipe else None
            act = (got or {}).get("action")
            if pipe and act == "default":
                idle[key] = 1
            else:
                idle.pop(key, None)
            if act == "wake" and (got.get("text") or "").strip():
                handed.append(got["text"].strip())
            elif act == "none":
                if moved:
                    log(f"系统盯单：#{t['id']} {moved}（流水线 {pipe['tool']} 接了，不叫 Codex）")
            elif moved:
                changed.append(moved)
        if changed or handed:
            text = "；".join(
                ([f"流水线 {pipe['tool']} 交回来：" + "；".join(handed)] if handed else [])
                + (["等的单子在系统里变了：" + "；".join(changed) + "。先自己查现在到哪了（单子查状态、邮件看那段往来、表格读那一行），"
                    "到了答应过的那一步就回提的人原消息、办完 todo done；没到就改下次时间，什么都不发"] if changed else []))
            w = run("todo", "note", str(t["id"]), "--text", text, "--next", "+0m")
            if w.returncode:
                log(f"系统盯单：叫 #{t['id']} 失败 {(w.stderr or w.stdout).strip()[:200]}")
            else:
                woke.append(t["id"])
                log(f"系统盯单：#{t['id']} {'；'.join(handed + changed)}")
        elif all(now - (at.get(f"{t['id']}:{x['type']}:{x['ticket']}") or 0) < 2 * every(x["type"]) + INTERVAL for x in rs):
            healthy.append(t["id"])   # 每张单最近都查通过、没变
            if any(blind.get(f"{t['id']}:{x['type']}:{x['ticket']}") for x in rs):
                dark.append(t["id"])  # 盯着，但有一段这边看不到
    if healthy:
        b = run("todo", "beat", *[str(i) for i in healthy], *(["--blind", *[str(i) for i in dark]] if dark else []))
        if b.returncode:
            log(f"系统盯单：报在盯失败 {(b.stderr or b.stdout).strip()[:200]}")
    st["sigs"] = {k: v for k, v in sigs.items() if k in keep}
    st["at"] = {k: v for k, v in at.items() if k in keep}
    st["pend"] = {k: v for k, v in pend.items() if k in keep}
    st["blind"] = {k: v for k, v in blind.items() if k in keep and v}
    st["pipe_idle"] = {k: v for k, v in idle.items() if k in keep}
    _save(st)
    return woke
