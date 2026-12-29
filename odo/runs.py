"""每一轮 Agent 运行和它调过的工具，记在服务端上（主人 11-27，参考 Managed Agents 的 Session / Event 优化架构，
 P0）。

为什么记在服务端、经 odo 命令记，而不是只在 Codex 那边记：跟执行器无关。今天是本机 Codex，以后换别的执行器，
调度层照样 `odo run start/end`，Agent 照样调 odo 命令，记录一条不少。

- agent_runs：一轮一行（Codex 一个 turn）。同一个执行器对话（executor_thread）的多轮，合起来就是一个「会话」。
- agent_events：这一轮里经服务端执行的每条 odo 命令（tool.call），按权限策略本该拦下的（tool.denied），以及本机守卫拦下 / 记下的 shell 命令（guard.denied / guard.observed，odo/guard.py）。
  代回进程把 ODO_RUN（这一轮的 id）、ODO_AGENT（会话类型）放进 Codex 的环境，hubclient 转发命令时带上，
  hubclient.run_cli 在服务端上执行前后记一笔、按 policy 判一次。

    python3 -m odo run list --days 1             # 最近的运行（JSON）
    python3 -m odo run show <run_id>             # 一轮的详情和它调过的命令
    python3 -m odo run sessions --days 3         # 按执行器对话归成会话
    python3 -m odo run stats --days 7            # 每类会话的轮数、耗时、用量；每条命令的次数和出错率
"""
import json
import re
import sys
import time

from . import store

# 「不适用」的回答（这位没开这项、这张单不归这里办、没查到）：命令照样算成功，但在运行记录里留一笔。
# 不留的话它们在记录里没有任何痕迹：谁一直被挡在名单外面，从此数不出来。
# 命令往 stderr 打一行「不适用：原因」，hubclient._record 把它记进这次调用的 detail；`run stats` 的 not_applicable 按人列出来。
NA_TAG = "不适用："


def not_applicable(why):
    print(NA_TAG + str(why).replace("\n", " ")[:200], file=sys.stderr)


def na_line(stderr):
    """stderr 里的「不适用：…」那一行；没有返回 None"""
    for line in reversed((stderr or "").splitlines()):
        if line.startswith(NA_TAG):
            return line[:300]
    return None

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id               TEXT PRIMARY KEY,   -- r_<时间>_<随机>，代回进程起的
    kind             TEXT,               -- 回复 / 助理 / 群聊 / 在办 / 定时 / 派活 / 测试 / OMS …（对话名里的类型）
    agent            TEXT,               -- 权限策略用的会话类型：reply / assistant / todo / job / system / test（policy.agent_for）
    subject          TEXT,               -- 对象：人名、在办标题、任务名
    todo_ids         TEXT,               -- 几件在办合在一轮办的，是哪几件（逗号隔开）；单件的编号在 subject 里
    chat_id          TEXT,
    message_id       TEXT,               -- 回复类：这轮接的那条消息
    executor         TEXT,               -- codex（以后可能是别的）
    executor_thread  TEXT,               -- 执行器那边的对话 id：同一个就是同一个会话
    thread_name      TEXT,
    agent_rev        TEXT,               -- 这轮用的 Odo 仓库版本（git 提交号）：说得清是哪版 Odo 回的
    model            TEXT,
    effort           TEXT,
    resumed          INTEGER,            -- 续接已有对话 1 / 新开 0
    trigger          TEXT,               -- 谁叫起来的：message:<crm|assistant|group|reflect|owner…> / job / todo / discover
    outcome          TEXT,               -- 这轮停在哪：done 办完 / needs_confirm 等确认 / waiting 等对方 / escalated 交给主人 / no_reply 不用回 / unknown
    status           TEXT,               -- running / done / failed / timeout / busy
    stop_reason      TEXT,               -- end_turn 停下没事等 / requires_action 停下等人 / failed / timeout / busy / resume_failed …
    code             INTEGER,
    result           TEXT,               -- 最后一行「结果：…」
    final            TEXT,               -- 最后一条回复（截断）
    ctx_tokens       INTEGER,            -- 最后一次请求的输入 token（上下文多大）
    usage_in         INTEGER,
    usage_cached     INTEGER,
    usage_out        INTEGER,
    usage_reasoning  INTEGER,
    ttft_ms          INTEGER,
    stream_chunks    INTEGER,
    served_model     TEXT,
    requests         INTEGER,            -- 这轮发了几次模型请求
    shell_calls      INTEGER,            -- 这轮跑了几条 shell 命令（含不经服务端的）
    shell_failed     INTEGER,
    started_at       INTEGER,
    ended_at         INTEGER
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_started ON agent_runs(started_at);
CREATE INDEX IF NOT EXISTS idx_agent_runs_thread ON agent_runs(executor_thread);
CREATE TABLE IF NOT EXISTS agent_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT,
    agent      TEXT,
    at         INTEGER,
    type       TEXT,      -- tool.call / tool.denied（观察期只记不拦：detail 里写 observe）
    tool       TEXT,      -- 命令名，带子命令的写成「todo add」
    tier       TEXT,      -- read / write / send / business / confirm（policy.TIERS）
    args       TEXT,      -- 参数（截断）
    code       INTEGER,
    ms         INTEGER,
    detail     TEXT       -- 出错时 stderr 末尾；被拦时原因
);
CREATE INDEX IF NOT EXISTS idx_agent_events_run ON agent_events(run_id);
CREATE INDEX IF NOT EXISTS idx_agent_events_at ON agent_events(at);
"""

_ready = False


def db():
    global _ready
    c = store.db()
    if not _ready:
        c.executescript(SCHEMA)
        for col, typ in (("trigger", "TEXT"), ("outcome", "TEXT"),
                         ("usage_reasoning", "INTEGER"), ("ttft_ms", "INTEGER"),
                         ("stream_chunks", "INTEGER"), ("served_model", "TEXT"), ("todo_ids", "TEXT")):
            try:
                c.execute(f"ALTER TABLE agent_runs ADD COLUMN {col} {typ}")
            except Exception:
                pass
        _ready = True
    return c


START_FIELDS = ("kind", "agent", "subject", "chat_id", "message_id", "executor", "thread_name", "agent_rev", "model", "effort", "resumed",
                "executor_thread", "trigger", "todo_ids")
END_FIELDS = ("executor_thread", "model", "status", "stop_reason", "code", "result", "final", "ctx_tokens", "usage_in", "usage_cached",
              "usage_out", "usage_reasoning", "ttft_ms", "stream_chunks", "served_model", "requests", "shell_calls", "shell_failed", "outcome")

# 最后一行「结果：…」→ 这轮停在哪（参考 Managed Agents 的 stop_reason：办完 / 等人 / 交出去）
OUTCOMES = (
    ("escalated", ("交给主人", "问了主人", "报给主人", "交给主人", "问了主人")),
    ("waiting", ("还在等", "在等", "等他", "等她", "等对方", "待确认")),
    ("no_reply", ("不用回", "不用发")),
    ("done", ("已回复", "已收尾", "已转告", "已整理", "已办完", "已发", "已改", "已建",
              "已查完", "已合成", "已办", "已处理", "已核对", "已更新", "已归档", "改后放行", "放行")),
)


# 明写的状态（等谁要是明确状态，不再靠猜）：结果词后面跟「｜状态」
STATES = {"办完": "done", "等确认": "needs_confirm", "等对方": "waiting", "交给主人": "escalated", "不用回": "no_reply"}
_STATE_RE = re.compile(r"[｜|]\s*(" + "|".join(STATES) + ")")
STATE_NUDGE = ("最后那行「结果：」在结果词后面加上「｜状态」，从这五个里选一个：办完（没有要跟的了）/ 等确认（等人点卡片、点头、拍板）/ "
               "等对方（等人回话、等货、等系统）/ 交给主人 / 不用回，再写等谁、等什么。例：结果：已回复｜等对方 小禾调货。"
               "前面没写结果格式的，也以「结果：已办｜状态 一句说明」收尾。")


def outcome_of(result):
    """先认明写的「｜状态」，没写的按关键词判断（11-27：「都还在等 11-28 10:00」这种前面多个字的也要认出来；11-30 补齐复核/在办常用结尾）"""
    r = (result or "").strip()
    if not r:
        return "unknown"
    m = _STATE_RE.search(r)
    if m:
        return STATES[m.group(1)]
    if r.startswith("不发"):
        return "no_reply"
    for name, keys in OUTCOMES:
        if any(k in r for k in keys):
            return name
    return "unknown"


def todos_of(run):
    """在办那一轮办的是哪几件，返回 todos 的行。单件的编号写在 subject（「#12 …」），几件合办的在 todo_ids。
    早先合办的只记了「某人 2 件」，没有编号，返回空"""
    if not run or run["agent"] != "todo":
        return []
    m = re.match(r"#(\d+)", run["subject"] or "")
    ids = [int(m[1])] if m else [int(x) for x in re.findall(r"\d+", run["todo_ids"] or "")]
    if not ids:
        return []
    from . import store
    return store.db().execute(f"SELECT id, parent_id, title, for_open_id, chat_id FROM todos WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()


def start(run_id, **kw):
    vals = {k: kw.get(k) for k in START_FIELDS}
    db().execute(f"""INSERT OR REPLACE INTO agent_runs(id, status, started_at, {", ".join(START_FIELDS)})
                     VALUES(?, 'running', ?, {", ".join("?" for _ in START_FIELDS)})""",
                 (run_id, int(time.time()), *[vals[k] for k in START_FIELDS]))


def end(run_id, **kw):
    sets = {k: kw[k] for k in END_FIELDS if kw.get(k) is not None}
    if isinstance(sets.get("final"), str):
        sets["final"] = sets["final"][-2000:]
    cols = ", ".join(f"{k}=?" for k in sets)
    db().execute(f"UPDATE agent_runs SET {cols + ', ' if cols else ''}ended_at=? WHERE id=?", (*sets.values(), int(time.time()), run_id))
    # 这一轮静默认领、到完也没回应的放掉，待回马上能补接（12-01）；亮着表情的照旧等它自己到期
    from . import store
    store.db().execute("UPDATE typing SET stopped_at=?, stop_reason='run_end' WHERE run_id=? AND stopped_at IS NULL AND emoji IS NULL AND reaction_id IS NULL",
                       (int(time.time()), run_id))


def event(run_id, type_, tool=None, tier=None, args=None, code=None, ms=None, detail=None, agent=None):
    db().execute("""INSERT INTO agent_events(run_id, agent, at, type, tool, tier, args, code, ms, detail)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                 (run_id, agent, int(time.time()), type_, tool, tier, (args or "")[:500], code, ms, (detail or "")[:500] or None))


def _rows(sql, params=()):
    return [dict(r) for r in db().execute(sql, params).fetchall()]


def list_runs(days=1, kind=None, limit=200, agent=None):
    cut = int(time.time() - days * 86400)
    q, p = "SELECT * FROM agent_runs WHERE started_at>=?", [cut]
    if kind:
        q += " AND kind=?"
        p.append(kind)
    if agent:
        q += " AND agent=?"
        p.append(agent)
    rows = _rows(q + " ORDER BY started_at DESC LIMIT ?", (*p, limit))
    for r in rows:
        r.pop("final", None)
        r["tools"] = db().execute("SELECT COUNT(*) FROM agent_events WHERE run_id=? AND type='tool.call'", (r["id"],)).fetchone()[0]
    return rows


def show(run_id):
    rows = _rows("SELECT * FROM agent_runs WHERE id=?", (run_id,))
    if not rows:
        return None
    r = rows[0]
    r["events"] = _rows("SELECT at, type, tool, tier, args, code, ms, detail FROM agent_events WHERE run_id=? ORDER BY id", (run_id,))
    return r


def sent_to(chat, days=1, limit=30):
    """最近哪几轮给这段对话发过消息、当时为什么发（同一轮里发给它的 think --need）。
    对方问「为什么发给我」时先查这个，别猜「发错了」（主人 12-03：主人托开发会话让 Odo 报提审结果，Odo 照办后自己说是收件人写错）。"""
    cut = int(time.time() - days * 86400)
    like = f"%--to {chat}%"
    rows = _rows("""SELECT e.run_id, e.at, e.tool, e.args, r.kind, r.subject, r.thread_name
                    FROM agent_events e JOIN agent_runs r ON r.id=e.run_id
                    WHERE e.at>=? AND e.type='tool.call' AND e.tool LIKE 'send-%' AND e.args LIKE ?
                    ORDER BY e.at DESC LIMIT ?""", (cut, like, limit))
    for r in rows:
        why = db().execute("""SELECT args FROM agent_events WHERE run_id=? AND type='tool.call' AND tool='think'
                              AND args LIKE ? AND at<=? ORDER BY at DESC LIMIT 1""", (r["run_id"], like, r["at"])).fetchone()
        r["why"] = why[0] if why else None
        m = re.search(r"#(\d+)", r.get("thread_name") or "")
        r["todo"] = int(m.group(1)) if m else None
    return rows


def unsent(chat, since):
    """从 since 起给这段对话的发送里，被「对方又说了」拦下（send.FreshSend）、之后再没发出去过的那几次。
    拦下后没再发、写一句「已收尾」就收工的，codexreply 看到这里有东西，就续同一条对话让它补发（handle）。
    为这段对话开的那几轮替他找别人的也算（去问第三个人的那条被他新来的话拦下，只看他自己的私聊的话补发不会触发，
    那个人就一直没被问）。按收件方各算各的：拦下后给同一个人发出去过才算接住了。"""
    rows = _rows("""SELECT id, sent_at, error, COALESCE(receive_id, chat_id) AS target, substr(content, 1, 300) AS content FROM sends
                    WHERE sent_at>=? AND (receive_id=? OR chat_id=?
                          OR run_id IN (SELECT id FROM agent_runs WHERE chat_id=? AND started_at>=?))
                    ORDER BY id""", (int(since), chat, chat, chat, int(since) - 60))
    left = {}
    for r in rows:
        err = r["error"] or ""
        if err.startswith("fresh:"):
            left.setdefault(r["target"], []).append(r)
        elif not err:
            left.pop(r["target"], None)  # 拦下之后给他发出去过（多半合成了一条），前面的算接住了
    out = sorted((r for v in left.values() for r in v), key=lambda r: r["id"])
    return out


def sessions(days=3, limit=100):
    """按执行器对话归成会话：一个对话一行，最近一轮的状态 + 累计"""
    cut = int(time.time() - days * 86400)
    return _rows("""SELECT executor_thread, MAX(thread_name) AS thread_name, MAX(kind) AS kind, MAX(subject) AS subject,
                           MAX(chat_id) AS chat_id,
                           COUNT(*) AS turns, MIN(started_at) AS first_at, MAX(started_at) AS last_at,
                           SUM(COALESCE(usage_in,0)) AS usage_in, SUM(COALESCE(usage_cached,0)) AS usage_cached,
                           SUM(COALESCE(usage_out,0)) AS usage_out,
                           SUM(CASE WHEN (status IS NOT NULL AND status NOT IN ('done','running')) OR (code IS NOT NULL AND code<>0) THEN 1 ELSE 0 END) AS failed,
                           (SELECT id FROM agent_runs b WHERE b.executor_thread=a.executor_thread ORDER BY started_at DESC LIMIT 1) AS last_run_id,
                           (SELECT ctx_tokens FROM agent_runs b WHERE b.executor_thread=a.executor_thread ORDER BY started_at DESC LIMIT 1) AS ctx_tokens,
                           (SELECT status FROM agent_runs b WHERE b.executor_thread=a.executor_thread ORDER BY started_at DESC LIMIT 1) AS status
                    FROM agent_runs a WHERE started_at>=? AND executor_thread IS NOT NULL AND executor_thread<>''
                    GROUP BY executor_thread ORDER BY last_at DESC LIMIT ?""", (cut, limit))


def stats(days=7):
    cut = int(time.time() - days * 86400)
    by_outcome = _rows("""SELECT COALESCE(NULLIF(outcome,''), 'unknown') AS outcome, COUNT(*) AS runs
                          FROM agent_runs WHERE started_at>=?
                          GROUP BY COALESCE(NULLIF(outcome,''), 'unknown') ORDER BY runs DESC""", (cut,))
    by_trigger = _rows("""SELECT COALESCE(trigger,'') AS trigger, COUNT(*) AS runs, CAST(AVG(ended_at-started_at) AS INT) AS avg_secs
                          FROM agent_runs WHERE started_at>=? GROUP BY trigger ORDER BY runs DESC""", (cut,))
    by_kind = _rows("""SELECT kind, COUNT(*) AS runs, SUM(code<>0) AS failed, CAST(AVG(ended_at-started_at) AS INT) AS avg_secs,
                              SUM(COALESCE(usage_in,0)-COALESCE(usage_cached,0)) AS new_in, SUM(COALESCE(usage_out,0)) AS out
                       FROM agent_runs WHERE started_at>=? GROUP BY kind ORDER BY runs DESC""", (cut,))
    by_tool = _rows("""SELECT tool, tier, COUNT(*) AS calls, SUM(code<>0) AS failed, CAST(AVG(ms) AS INT) AS avg_ms
                       FROM agent_events WHERE at>=? AND type='tool.call' GROUP BY tool ORDER BY calls DESC""", (cut,))
    denied = _rows("""SELECT agent, tool, COUNT(*) AS n, MAX(detail) AS detail FROM agent_events
                      WHERE at>=? AND type IN ('tool.denied', 'guard.denied', 'guard.observed') GROUP BY agent, tool ORDER BY n DESC""", (cut,))
    return {"days": days, "by_kind": by_kind, "by_trigger": by_trigger, "by_outcome": by_outcome, "by_tool": by_tool, "denied": denied,
            "not_applicable": not_applicable_by_person(cut)}


def not_applicable_by_person(cut):
    """哪条命令、因为什么、对谁答了「不适用」、几次。人取命令里的 --user，没有就取这一轮是为谁开的"""
    rows = _rows("""SELECT e.tool, e.detail, e.args, r.subject FROM agent_events e LEFT JOIN agent_runs r ON r.id = e.run_id
                    WHERE e.at>=? AND e.type='tool.call' AND e.code=0 AND e.detail LIKE ?""", (cut, NA_TAG + "%"))
    n = {}
    for r in rows:
        m = re.search(r"--user[ =](ou_\w+)", r["args"] or "")
        key = (r["tool"], (r["detail"] or "")[len(NA_TAG):][:60], m.group(1) if m else (r["subject"] or ""))
        n[key] = n.get(key, 0) + 1
    names = {}
    for who in {k[2] for k in n if k[2]}:
        try:
            r = store.db().execute("SELECT name FROM users WHERE open_id=?", (who,)).fetchone()
            names[who] = r["name"] if r else ""
        except Exception:      # 通讯录表不在（单测、本机临时库）：照编号列
            break
    return [{"tool": t, "why": why, "who": names.get(who) or who, "n": c}
            for (t, why, who), c in sorted(n.items(), key=lambda kv: -kv[1])]


def main_json(a):
    if a.action == "start":
        fields = {k: getattr(a, k, None) for k in START_FIELDS}
        fields["resumed"] = 1 if a.resumed else 0
        start(a.id, **fields)
        return json.dumps({"ok": True})
    if a.action == "end":
        end(a.id, **{k: getattr(a, k, None) for k in END_FIELDS})
        return json.dumps({"ok": True})
    if a.action == "event":  # 本机守卫（guard.py）拦下 / 记下的，记进这一轮
        if (a.type or "") not in ("guard.denied", "guard.observed"):
            return json.dumps({"error": "event 只收 guard.denied / guard.observed"}, ensure_ascii=False)
        event(a.id, a.type, a.tool, None, a.args, detail=a.detail, agent=a.agent)
        return json.dumps({"ok": True})
    if a.action == "show":
        return json.dumps(show(a.id) or {"error": f"没有这一轮：{a.id}"}, ensure_ascii=False, indent=1)
    if a.action == "sent":
        if not a.chat_id:
            return json.dumps({"error": "run sent 要带 --chat-id <oc_…|ou_…>"}, ensure_ascii=False)
        return json.dumps(sent_to(a.chat_id, a.days), ensure_ascii=False, indent=1)
    if a.action == "unsent":
        if not a.chat_id or a.since is None:
            return json.dumps({"error": "run unsent 要带 --chat-id 和 --since"}, ensure_ascii=False)
        return json.dumps(unsent(a.chat_id, a.since), ensure_ascii=False, indent=1)
    if a.action == "sessions":
        return json.dumps(sessions(a.days), ensure_ascii=False, indent=1)
    if a.action == "stats":
        return json.dumps(stats(a.days), ensure_ascii=False, indent=1)
    return json.dumps(list_runs(a.days, a.kind, agent=a.agent), ensure_ascii=False, indent=1)
