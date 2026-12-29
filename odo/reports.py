"""日报周报：Odo 生成的早报、待办、周报、带教小结，只存进管理命令给主人看，不发给任何人。

为什么：真人同事不会每天定点给人发报告，发了显得生硬。存在管理命令里，写明是给谁的，主人自己翻，
也好从里面看出后续该加什么功能。

    python3 -m odo report --job ops-morning --kind daily --title "11-25 早报" --for "小禾" --body-file 早报.md
"""
import json
import sys

from . import owner, store


def save(job, title, for_name, body, kind="daily", for_open_id=None):
    body = (body or "").strip()
    if not body:
        raise ValueError("正文是空的")
    with store.tx() as c:
        cur = c.execute("""INSERT INTO reports (job, kind, title, for_name, for_open_id, body, by_owner, created_at)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (job, kind, title.strip(), for_name.strip(), for_open_id, body, owner.current(), store.now()))
        return cur.lastrowid


def listing(limit=200, job=None):
    q, args = "SELECT * FROM reports", []
    if job:
        q, args = q + " WHERE job=?", [job]
    rows = store.db().execute(q + " ORDER BY created_at DESC, id DESC LIMIT ?", (*args, limit)).fetchall()
    return [dict(r) for r in rows]


def main(a):
    if a.cmd == "reports":
        return json.dumps(listing(a.limit, a.job), ensure_ascii=False, indent=1)
    if a.text is not None:
        body = a.text.replace("\\n", "\n")
    elif a.body_file == "-":
        body = sys.stdin.read()
    else:
        with open(a.body_file, encoding="utf-8") as f:
            body = f.read()
    rid = save(a.job, a.title, a.for_name, body, kind=a.kind, for_open_id=a.for_open_id)
    return f"已存进日报周报（odo reports）#{rid}（没有发给任何人）"
