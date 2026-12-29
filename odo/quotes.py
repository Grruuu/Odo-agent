"""对方引用一条消息回话：把被引用那条的原话、它记在哪几件在办里，交给代回当线索。

不带这层，代回只看得到一个 om_ 编号，要靠在办标题里碰巧写着同一个名字才接得上；群聊提示不带在办，引用更对不上。

只当线索，不强绑：引用旧消息顺手说新事很常见，
提示里写「这条在 #N 里记过」，不写「回的就是 #N」。

- 被引用的是Odo 发的：认在办的 asked、急件提问、source_message_id、进展里写到的 om_。
- 被引用的是人发的：只认 source_message_id。进展里也记人说的话，还有「无关 / 另由某单跟 / 已撤回」的反面记录，
  扫进去会挂错。
- 一条最多带 4 件没闭环的（子项排在主线前面）；只命中近 14 天闭环的，只附一句「记在已闭环的 #N」。
"""
import sys
import time

from . import store

MAX_TODOS = 4
MAX_CLOSED = 2
CLOSED_DAYS = 14
TEXT_CHARS = 200


def _quoted(c, om):
    """被引用那条：谁、几点、原话，是不是Odo 发的。库里没有返回 None"""
    from .pending import _bj, _text
    m = c.execute("SELECT * FROM messages WHERE message_id=?", (om,)).fetchone()
    s = c.execute("SELECT msg_type, content, sent_at FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1",
                  (om,)).fetchone()
    if m:
        odo = store.is_odo(m) or bool(s)
        if odo:
            who = "Odo"
        elif m["sender_type"] in ("app", "bot"):
            who = store.bot_label(m["sender_id"])
        else:
            u = store.user(m["sender_id"]) if m["sender_id"] else None
            who = (u and u.get("name")) or "对方"
        text, at = _text(m["msg_type"], m["content"]), _bj(m["create_time"])
        deleted = bool(m["deleted"]) if "deleted" in m.keys() else False
    elif s:
        odo, who, text, at, deleted = True, "Odo", _text(s["msg_type"], s["content"]), _bj((s["sent_at"] or 0) * 1000), False
    else:
        return None
    text = " ".join((text or "").split())
    if len(text) > TEXT_CHARS:
        text = text[:TEXT_CHARS] + "…"
    return {"message_id": om, "who": who, "at": at, "text": text, "odo": odo, "recalled": deleted}


def _todo_ids(c, om, odo, since):
    """记着这条的在办：没闭环的，和近 CLOSED_DAYS 天闭环的"""
    live = "(status='open' OR closed_at>=?)"
    ids = {r[0] for r in c.execute(f"SELECT id FROM todos WHERE source_message_id=? AND {live}", (om, since))}
    if odo:
        like = f"%{om}%"
        ids |= {r[0] for r in c.execute(f"SELECT id FROM todos WHERE (asked LIKE ? OR urgent LIKE ?) AND {live}", (like, like, since))}
        ids |= {r[0] for r in c.execute(f"""SELECT DISTINCT l.todo_id FROM todo_logs l JOIN todos t ON t.id=l.todo_id
                                             WHERE l.text LIKE ? AND (t.status='open' OR t.closed_at>=?)""", (like, since))}
    return ids


def _summary(c, r):
    from .todos import _row
    d = _row(r)
    last = c.execute("SELECT at, text FROM todo_logs WHERE todo_id=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
    keep = ("id", "title", "for_name", "deliver_to", "goal", "parent_id", "waiting_on", "next_bj", "done_when",
            "status", "status_text", "closed_bj")
    out = {k: d.get(k) for k in keep}
    if last:
        from .todos import bj
        out["last"] = {"at_bj": bj(last["at"]), "text": (last["text"] or "")[:160]}
    return out


def lookup(c, om, now=None):
    """一条被引用的消息 → {quoted, todos（没闭环的）, closed（近期闭环的）}；不认识的 om 返回 None"""
    q = _quoted(c, om)
    if not q:
        return None
    since = int(now or time.time()) - CLOSED_DAYS * 86400
    ids = _todo_ids(c, om, q["odo"], since)
    rows = [c.execute("SELECT * FROM todos WHERE id=?", (i,)).fetchone() for i in ids]
    rows = [r for r in rows if r]
    open_rows = sorted((r for r in rows if r["status"] == "open"),
                       key=lambda r: (r["parent_id"] is None, -r["id"]))   # 子项比主线具体，排前面
    closed = sorted((r for r in rows if r["status"] != "open"), key=lambda r: -(r["closed_at"] or 0))
    return {"quoted": q,
            "todos": [_summary(c, r) for r in open_rows[:MAX_TODOS]],
            "closed": [] if open_rows else [_summary(c, r) for r in closed[:MAX_CLOSED]]}


def annotate(items, now=None):
    """给待回条目里带引用的新消息补上 quoted / quoted_todos / quoted_closed，条目上汇总 quote_todos（去重）。
    私聊（pending）、群聊（grouppending）都在服务端算好，代回那边只管排版。出错只少线索，不耽误回人"""
    c = store.db()
    for item in items:
        seen, merged = set(), []
        for m in item.get("new") or []:
            om = m.get("parent_id")
            if not om:
                continue
            try:
                hit = lookup(c, om, now)
            except Exception as e:  # noqa: BLE001 — 线索取不到照样回人
                print(f"quotes: {m.get('message_id')} 引用 {om} 取线索失败：{str(e)[:200]}", file=sys.stderr)
                continue
            if not hit:
                continue
            m["quoted"] = hit["quoted"]
            if hit["todos"]:
                m["quoted_todos"] = [{"id": t["id"], "parent_id": t.get("parent_id")} for t in hit["todos"]]
            if hit["closed"]:
                m["quoted_closed"] = [{"id": t["id"], "title": t["title"], "status_text": t["status_text"],
                                       "closed_bj": t.get("closed_bj")} for t in hit["closed"]]
            for t in hit["todos"]:
                if t["id"] not in seen:
                    seen.add(t["id"])
                    merged.append(t)
        if merged:
            item["quote_todos"] = merged
    return items

