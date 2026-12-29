"""晚点再发。

send-note / send-card 加 --later-min N：内容照常写好、照常过说话检查，但不马上发，排到 N 分钟后。
只管 Odo 自己想补充、想问的，和一轮要发给好几个人的；对方问过的事不往后排（主人 12-08）。
原来还有 --research（查资料的回复压到对方提问后 10–20 分钟再发，主人 11-24），12-08 之后没人用过，和上面这条也冲突，主人 12-28 定了删掉。

排着的时候：
  - 待回（pending.py）把这段对话当作 Odo 已经接住了，不会再叫一次 Codex；
  - 对方又发了新消息，照常叫 Codex，提示里带上排着的那条，它可以 `odo later --send-now <id>` 马上发、
    或 `--cancel <id>` 撤掉重写；
  - 到点由服务端上的 loop（web.serve 起的线程）照原来的会话身份（ODO_OWNER）发；别的会话已经回过就不发（退出码 3）。

    python3 -m odo later                 列出排着的
    python3 -m odo later --send-now 12   马上发
    python3 -m odo later --cancel 12     撤掉
"""
import hashlib
import json
import logging
import os
import subprocess
import sys
import time

from . import store

log = logging.getLogger("odo")


def due_after(seconds, now=None):
    """--later-min：从现在起过这么久再发；到点已经下班就挪到下个上班时段"""
    now = int(now or store.now())
    return _within_work(now, now + max(60, int(seconds)), int(hashlib.sha1(str(now).encode()).hexdigest(), 16))


def _within_work(asked, due, h):
    """上班时间问的、到点却已经下班（18:20 问、18:35 才发）：挪到下个上班时段 9:00 后 0–30 分钟，和下班后的消息一样。
    下班后本来就在回的（急的、正聊着的）不挪（主人 11-25）"""
    import datetime
    from . import workhours
    bj = workhours.BJ
    a, d = datetime.datetime.fromtimestamp(asked, bj), datetime.datetime.fromtimestamp(due, bj)
    if not workhours.in_work_hours(a) or workhours.in_work_hours(d):
        return due
    start = workhours.next_work_start(d)
    return int(start.timestamp()) + (h >> 16) % workhours.MORNING_SPREAD


def _chat_of(to):
    from .send import _targets
    ts = _targets(to)
    return next((t for t in sorted(ts) if t.startswith("oc_")), to)


def queue(cmd, to, params, due_at, owner=None, preview=""):
    c = store.db()
    cur = c.execute("""INSERT INTO deferred_sends(cmd, to_id, chat_id, params, owner, preview, due_at, created_at, run_id, status)
                       VALUES(?,?,?,?,?,?,?,?,?, 'queued')""",
                    (cmd, to, _chat_of(to), json.dumps(params, ensure_ascii=False), owner, preview[:200], int(due_at), store.now(), store.current_run()))
    c.commit()
    return cur.lastrowid


def queued_for(*ids):
    """这段对话里还排着的（chat_id / open_id 都行）"""
    ids = [i for i in ids if i]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [dict(r) for r in store.db().execute(
        f"""SELECT id, cmd, preview, due_at, created_at, owner FROM deferred_sends WHERE status='queued'
            AND (chat_id IN ({marks}) OR to_id IN ({marks})) ORDER BY due_at""", (*ids, *ids)).fetchall()]


def _argv(row):
    p = json.loads(row["params"])
    argv = [row["cmd"], "--to", row["to_id"], "--style-ok"]
    for k in ("option", "allow", "update"):   # 选项卡片、换成新版的（review.py 压着的）
        for v in p.get(k) or []:
            argv += [f"--{k}", str(v)]
    for k in ("notify_url", "to_type", "flow", "reply_to", "uuid", "mood", "footnote", "identity", "title", "template", "text", "body", "image", "attach", "name",
              "drive_token", "drive_size", "drive_type", "drive_count", "with_card", "dropped"):
        if p.get(k) not in (None, ""):
            argv += [f"--{k.replace('_', '-')}", str(p[k])]
    if p.get("recommend"):
        argv += ["--recommend", str(p["recommend"])]
    for k in ("multi", "in_thread", "no_at"):
        if p.get(k):
            argv.append(f"--{k.replace('_', '-')}")
    if p.get("repeat"):   # 复核的人确认过不重复（review approve --repeat）
        argv.append("--repeat")
    return argv


def run_one(row):
    c = store.db()
    c.execute("UPDATE deferred_sends SET status='sending' WHERE id=? AND status='queued'", (row["id"],))
    c.commit()
    env = {k: v for k, v in os.environ.items() if k not in ("ODO_OWNER", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID")}
    env["ODO_LOCAL"] = "1"
    env["ODO_DEFERRED_ID"] = str(row["id"])   # 默认不说话的群：总出口按它核对主人同意的是不是这一条（silentgroup.approving）
    env["ODO_DEFERRED"] = "1"  # 排的时候已经过了思考卡（odo/think.py），到点发不再拦
    if row["owner"]:
        env["ODO_OWNER"] = row["owner"]
    try:
        p = subprocess.run([sys.executable, "-m", "odo", *_argv(row)], capture_output=True, text=True, timeout=300, env=env,
                           cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        code, out = p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        code, out = 124, "超时"
    status = {0: "sent", 3: "skipped"}.get(code, "failed")
    c.execute("UPDATE deferred_sends SET status=?, result=?, done_at=? WHERE id=?", (status, out[-2000:], store.now(), row["id"]))
    c.commit()
    if status == "failed":
        log.warning("晚点发 #%s 没发出去：%s", row["id"], out[-300:])
    return status, out


def run_due(now=None):
    now = int(now or store.now())
    rows = store.db().execute("SELECT * FROM deferred_sends WHERE status='queued' AND due_at<=? ORDER BY due_at", (now,)).fetchall()
    return [(r["id"], *run_one(r)) for r in rows]


def loop(every=15):
    while True:
        try:
            run_due()
        except Exception:  # noqa: BLE001 —— 别让一条坏数据把线程弄死
            log.exception("晚点发 loop 出错")
        time.sleep(every)


def _bj(sec):
    import datetime
    return datetime.datetime.fromtimestamp(sec, datetime.timezone(datetime.timedelta(hours=8))).strftime("%m-%d %H:%M")


def main(a):
    c = store.db()
    if a.cancel:
        n = c.execute("UPDATE deferred_sends SET status='canceled', done_at=? WHERE id=? AND status='queued'",
                      (store.now(), a.cancel)).rowcount
        c.commit()
        return {"canceled": a.cancel} if n else {"error": f"#{a.cancel} 不在排队里（已经发了或撤了）"}
    if a.send_now:
        row = c.execute("SELECT * FROM deferred_sends WHERE id=? AND status='queued'", (a.send_now,)).fetchone()
        if not row:
            return {"error": f"#{a.send_now} 不在排队里（已经发了或撤了）"}
        status, out = run_one(row)
        return {"id": a.send_now, "status": status, "output": out[-500:]}
    return [dict(r, due_at=_bj(r["due_at"]), created_at=_bj(r["created_at"])) for r in queued_for(*(a.chat or []))] if a.chat else \
        [dict(r, due_at=_bj(r["due_at"]), created_at=_bj(r["created_at"])) for r in map(dict, c.execute(
            "SELECT id, cmd, to_id, preview, due_at, created_at, owner FROM deferred_sends WHERE status='queued' ORDER BY due_at"))]
