#!/usr/bin/env python3
"""代回实际多久回一条（调了等待时间、换了模型之后看效果）。

    python3 scripts/reply-latency.py --since 2026-11-26T11:00                 # 单机：读本机 data/odo.db
    python3 scripts/reply-latency.py --since 2026-11-26T11:00 --ssh myserver  # 双机：到服务器的 odo-hub 容器里读

读本机 data/codex/runs.jsonl 里代回真跑过的私聊，到会话库对上每条消息的发出时间、
Codex 挂 Typing 认领的时间、第一条回出的时间，按「已回复」的算中位 / P75 / P90 / 最长。
时间一律北京时间（runs.jsonl 的 at 带 +08:00）。只读，不改任何东西。
"""
import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REMOTE = r'''
import json, sqlite3, sys
runs = DATA
c = sqlite3.connect("file:" + DB + "?mode=ro", uri=True)
out = []
for mid, chat in runs:
    m = c.execute("SELECT create_time FROM messages WHERE message_id=?", (mid,)).fetchone()
    if not m:
        continue
    t = int(m[0]) / 1000
    ty = c.execute("SELECT started_at FROM typing WHERE message_id=? AND owner='codex' ORDER BY rowid LIMIT 1", (mid,)).fetchone()
    s = c.execute("""SELECT MIN(sent_at) FROM sends WHERE chat_id=? AND sent_at>=? AND error IS NULL AND message_id IS NOT NULL
                     AND COALESCE(flow,'') NOT LIKE 'odo.frontdesk%'""", (chat, int(t))).fetchone()[0]
    out.append({"mid": mid, "msg_at": t, "claim": (float(ty[0]) - t) if ty and ty[0] else None, "first_send": (s - t) if s else None})
print(json.dumps(out))
'''


def stats(xs):
    xs = sorted(x for x in xs if x is not None and x >= 0)
    if not xs:
        return "没有数据"
    p = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    fmt = lambda s: f"{int(s // 60)}分{int(s % 60):02d}秒" if s >= 60 else f"{int(s)}秒"
    return f"{len(xs)} 条，中位 {fmt(statistics.median(xs))}，P75 {fmt(p(.75))}，P90 {fmt(p(.9))}，最长 {fmt(xs[-1])}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="北京时间，如 2026-11-26T11:00")
    ap.add_argument("--until", default="9999")
    ap.add_argument("--ssh", default=os.environ.get("ODO_HUB_SSH"), help="双机模式：服务器的 ssh 名字（也可设 ODO_HUB_SSH）；不给就读本机的库")
    ap.add_argument("--container", default="odo-hub", help="服务器上的容器名")
    a = ap.parse_args()
    runs = [json.loads(l) for l in open(os.path.join(ROOT, "data/codex/runs.jsonl")) if l.strip()]
    runs = [r for r in runs if r.get("kind") == "reply" and not r.get("dry") and r.get("message_id")
            and a.since <= r.get("at", "") < a.until]
    if not runs:
        print("这段时间没有代回记录")
        return
    # 脚本和数据一起从 stdin 喂进去，免得经 ssh 转义引号
    boot = "import json,sys; d=json.load(sys.stdin); DATA=d['data']; DB=d['db']; exec(d['code'])"
    if a.ssh:
        cmd, db = ["ssh", a.ssh, f"docker exec -i {shlex.quote(a.container)} python3 -c " + shlex.quote(boot)], "/data/odo.db"
    else:
        cmd, db = [sys.executable, "-c", boot], os.path.join(os.environ.get("ODO_DATA_DIR") or os.path.join(ROOT, "data"), "odo.db")
    p = subprocess.run(cmd, input=json.dumps({"code": REMOTE, "db": db, "data": [[r["message_id"], r["chat_id"]] for r in runs]}),
                       capture_output=True, text=True, timeout=120)
    if p.returncode:
        sys.exit("查会话库失败：" + p.stderr.strip()[-300:])
    lat = {x["mid"]: x for x in json.loads(p.stdout)}
    res = {}
    for r in runs:
        res.setdefault(r.get("result") or "?", []).append(r)
    print("时间段：", a.since, "起" + ("" if a.until == "9999" else f"，到 {a.until}"))
    print("结果分布：", "，".join(f"{k} {len(v)}" for k, v in res.items()))
    done = [lat[r["message_id"]] for r in res.get("已回复", []) if r["message_id"] in lat]
    print("已回复 · 对方发完 → 第一条回出：", stats([x["first_send"] for x in done]))
    print("已回复 · 对方发完 → Codex 认领：", stats([x["claim"] for x in done]))
    print("全部 · Codex 跑一轮：", stats([r.get("secs") for r in runs]))
    slow = sorted((x for x in done if (x["first_send"] or 0) > 300), key=lambda x: -x["first_send"])
    names = {r["message_id"]: r.get("name") for r in runs}
    for x in slow[:8]:
        print(f"  超过 5 分钟：{names.get(x['mid'])} {x['mid']} {int(x['first_send'] // 60)} 分钟")


if __name__ == "__main__":
    main()
