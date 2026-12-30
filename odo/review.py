"""发之前先过一遍。

某个群 / 私聊开了复核，代回 Codex（ODO_OWNER=codex）往那儿发的消息先压在这里，不发；
复核的会话看过：对的放行，不对的改好再放行，不该发的撤掉。
没人看时由另一个 Codex 对话代看（服务端叫不醒停着的 Claude 会话）：压了 CODEX_AFTER 秒还没人看，
代回进程另起一条「odo--复核--…」对话照 codex/review.md 看，没问题放行，有疑问 escalate 找主人。写这条的那个 Codex 自己不能放行（may_decide）。
30 分钟还没结论，兜底私聊主人（pending.check_overdue）。

    python3 -m odo review set oc_… [--by claude] [--hours 72] [--note …]    开复核
    python3 -m odo review clear oc_…                                        不用复核了
    python3 -m odo review list                                              哪些会话在复核、压着哪些消息（全文）
    python3 -m odo review approve <id> [--text-file 改好的.md]               放行（照 Codex 的身份发）
    python3 -m odo review approve <id> --repeat                             放行时被「别的会话已经回过」拦下的，确认没重复、再放一次
    python3 -m odo review drop <id>                                         不发了
    python3 -m odo review fetch <id>                                        取压着的文件 / 图片（JSON：name、b64）
    python3 -m odo review escalate <id> --reason …                          拿不准，私聊主人

压 send-note / send-card / send-choice / send-text / send-image / send-file（文件另存一份，list 里有路径）；
raw、改已发消息在复核的会话里直接拦下（退出码 3）。
"""
import contextlib
import json
import os
import shutil

from . import later, store
from .botconfig import OWNER_NAME

HELD = {"send-note", "send-card", "send-choice", "send-text"}
FILES = {"send-image": "image", "send-file": "attach"}
BLOCKED = {"send-raw"}
ALERT_AFTER = 30 * 60
CODEX_AFTER = 5 * 60         # 压了这么久还没人看，Codex 代看
_PARAMS = ("to_type", "flow", "reply_to", "uuid", "mood", "footnote", "identity", "title", "template", "option", "allow", "notify_url",
           "drive_token", "drive_size", "drive_type", "drive_count", "with_card", "multi", "recommend",
           "in_thread", "no_at", "update", "dropped")


class ReviewHeld(ValueError):
    """这个会话在复核，这种消息没法压着等，先不发"""


def reviewing(chat_id, now=None):
    r = store.get_meta(f"review:{chat_id}") or {}
    return r if r.get("by") and int(r.get("until") or 0) > int(now or store.now()) else None


def _targets_reviewing(to):
    from .send import _targets
    return next((r for r in (reviewing(t) for t in sorted(_targets(to))) if r), None)


def check_edit(message_id):
    """edit-note 用：Codex 改的是复核会话里的消息就拦"""
    from . import owner
    if owner.current() != "codex":
        return
    row = store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (message_id,)).fetchone()
    if row and reviewing(row["chat_id"]):
        raise ReviewHeld("没改：这个会话 Claude 在复核，已发的别自己改；把要改的内容 send-note 出来，复核过了会发")


def hold(a, text=None, body=None):
    """代回 Codex 往复核的会话发：压下来，返回给它看的结果；不用压返回 None"""
    from . import owner, silentgroup
    if os.environ.get("ODO_DEFERRED"):
        return None
    silent = not owner.is_side() and silentgroup.needs_ok(a.to, getattr(a, "reply_to", None))   # 默认不说话的群：问主人
    r = {"by": OWNER_NAME} if silent else _targets_reviewing(a.to) if owner.current() == "codex" else None
    if not r:
        return None
    if a.cmd in BLOCKED:
        raise ReviewHeld(f"没发：这个会话 {r['by']} 在复核，raw 先不发，把要发什么写进一条 send-note")
    params = {k: getattr(a, k, None) for k in _PARAMS}
    params.update(text=text, body=body)
    opt, name = FILES.get(a.cmd), None
    if getattr(a, "drive_token", None):   # 大文件已在 Odo 云盘，放行时才开权限（bigfile.py）
        opt, name = None, a.name
        params["name"] = name
    if opt:   # 服务这边拿到的是临时文件，跑完就删，另存一份等放行
        src = getattr(a, opt)
        name = os.path.basename(getattr(a, "name", None) or getattr(a, "attach_name", None) or src)
    rid = later.queue(a.cmd, a.to, params, store.now(), "codex", (text or body or name or getattr(a, "title", "") or "").strip())
    if opt:
        from .config import DATA_DIR
        d = os.path.join(DATA_DIR, "review", str(rid))
        os.makedirs(d, exist_ok=True)
        params[opt] = shutil.copy(src, os.path.join(d, name))
        if a.cmd == "send-file":
            params["name"] = name
        store.db().execute("UPDATE deferred_sends SET params=? WHERE id=?", (json.dumps(params, ensure_ascii=False), rid))
    store.db().execute("UPDATE deferred_sends SET status='review' WHERE id=?", (rid,))
    store.db().commit()
    if silent:
        return silentgroup.ask(rid)
    return {"queued": rid, "review": True,
            "note": f"已交 {r['by']} 复核（#{rid}），过了会照你的身份发，可能会改几个字。别重发、别换说法再发，按已回复收尾就行"}


def held():
    return [dict(r) for r in store.db().execute("SELECT * FROM deferred_sends WHERE status='review' ORDER BY id")]


def _retryable(row):
    """放行时被防重复拦下的（skipped，还没发出去），所在会话还在复核：--repeat 可以再放一次"""
    return row["status"] == "skipped" and _targets_reviewing(row["to_id"])


def approve(rid, text=None, repeat=False):
    c = store.db()
    row = c.execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
    if row and not (row["status"] == "review" or repeat and _retryable(row)):
        row = None
    if not row:
        return {"error": f"#{rid} 不在待复核里（已经发了或撤了）"}
    from . import silentgroup
    no = silentgroup.check_approve(row)
    if no:
        return {"error": no}
    if row["cmd"] in FILES and text is not None:
        return {"error": "文件 / 图片不能改字：不对就 drop 掉"}
    if text is not None:
        p = json.loads(row["params"])
        p["body" if p.get("body") not in (None, "") else "text"] = text
        c.execute("UPDATE deferred_sends SET params=?, preview=? WHERE id=?", (json.dumps(p, ensure_ascii=False), text[:200], rid))
    if repeat:
        p = json.loads(c.execute("SELECT params FROM deferred_sends WHERE id=?", (rid,)).fetchone()[0])
        c.execute("UPDATE deferred_sends SET params=? WHERE id=?", (json.dumps({**p, "repeat": True}, ensure_ascii=False), rid))
    if not c.execute("UPDATE deferred_sends SET status='queued', due_at=? WHERE id=? AND status=?",
                     (store.now() + 600, rid, row["status"])).rowcount:
        c.rollback()
        return {"error": f"#{rid} 刚被别的会话放行或撤了"}
    c.commit()
    row = c.execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
    status, out = later.run_one(row)
    r = {"id": rid, "status": status, "changed": text is not None, "output": out[-500:]}
    if silentgroup.on(row["to_id"]):
        silentgroup.closed(rid, *silentgroup.result(r))
    return r


@contextlib.contextmanager
def _as_owner(who):
    """放行时在本进程里发的，算原来那个会话（Codex）发的，不算放行的会话：记成放行的会话，
    紧接着 Codex 自己回的下一条会被「别的会话已经回过」拦下，发不出去"""
    old = os.environ.get("ODO_OWNER")
    if who:
        os.environ["ODO_OWNER"] = who
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("ODO_OWNER", None)
        else:
            os.environ["ODO_OWNER"] = old


def _params_view(h):
    """list 里给人看的：只留有值的参数"""
    p = json.loads(h["params"])
    return {k: v for k, v in p.items() if v}


def drop(rid):
    c = store.db()
    n = c.execute("UPDATE deferred_sends SET status='canceled', done_at=? WHERE id=? AND status='review'", (store.now(), rid)).rowcount
    c.commit()
    if n:
        from . import silentgroup
        silentgroup.closed(rid, ("不发", "grey"), "没有发到群里")
    return {"dropped": rid} if n else {"error": f"#{rid} 不在待复核里（已经发了或撤了）"}


def may_decide(rid):
    """代回 Codex（ODO_OWNER=codex）能不能对这条放行 / 撤掉：只有代回进程为这条起的复核对话（run 的 trigger 是 review:<id>），
    或者主人自己引用 escalate 那条回了话的那一轮。写这条的那轮对话放行不了自己的"""
    from . import runs
    run = os.environ.get("ODO_HUB_RUN")
    if not run:
        return False
    r = runs.db().execute("SELECT agent, trigger, status FROM agent_runs WHERE id=?", (run,)).fetchone()
    if not r or r["status"] != "running":
        return False
    if r["agent"] == "review":
        return r["trigger"] == f"review:{rid}"
    return r["trigger"] == "message:owner_followup" and bool(store.get_meta(f"review_notified:{rid}"))


def _chat_name(cid):
    r = store.db().execute("SELECT name FROM chats WHERE chat_id=?", (cid,)).fetchone()
    return (r["name"] if r else None) or ""


def fetch(rid):
    """压着的文件 / 图片在服务那边，代看的 Codex 在 Mac 上：原样取回去看"""
    import base64
    row = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
    opt = FILES.get(row["cmd"]) if row else None
    if not opt:
        return {"error": f"#{rid} 不是文件 / 图片"}
    path = json.loads(row["params"]).get(opt)
    if not path or not os.path.exists(path):
        return {"error": f"#{rid} 的文件找不到了"}
    if os.path.getsize(path) > 8 * 1024 * 1024:
        return {"error": f"#{rid} 的文件太大，没法取"}
    with open(path, "rb") as f:
        return {"name": os.path.basename(path), "b64": base64.b64encode(f.read()).decode()}


def escalate(rid, reason, notify=None):
    """拿不准的交给主人：一条只说一次。记成 Codex 发的，主人引用它回「放行 / 不发 / 改成……」就有 Codex 接着办"""
    row = next((h for h in held() if h["id"] == rid), None)
    if not row:
        return {"error": f"#{rid} 不在待复核里（已经发了或撤了）"}
    if store.get_meta(f"review_notified:{rid}"):
        return {"already": rid}
    where = f"「{_chat_name(row['to_id'])}」" if _chat_name(row["to_id"]) else "群里"
    text = (f"Odo 有一条要发到{where}的，复核拿不准，先没发（#{rid}）：\n「{(row['preview'] or '')[:300]}」\n"
            f"**拿不准的**：{(reason or '').strip()[:500]}\n引用这条回我「放行」「不发」，或者告诉我怎么改")
    if notify:
        notify(text)
    else:
        chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
        if not chat:
            return {"error": "没配 FEISHU_OWNER_CHAT_ID"}
        from .send import send_note
        with _as_owner("codex"):
            send_note(chat, text, flow="odo.review", mood="")
    store.set_meta(f"review_notified:{rid}", {"at": store.now()})
    return {"escalated": rid}


def codex_due(now=None):
    """该由 Codex 代看的：压够时间、还没交给主人"""
    from . import silentgroup
    now = int(now or store.now())
    return [h for h in held() if not silentgroup.on(h["to_id"]) and now - int(h["created_at"]) >= CODEX_AFTER
            and not store.get_meta(f"review_notified:{h['id']}")]


def main(a):
    if a.action == "set":
        store.set_meta(f"review:{a.target}", {"by": a.by, "until": store.now() + int(a.hours * 3600), "note": a.note or "", "at": store.now()})
    elif a.action == "clear":
        store.set_meta(f"review:{a.target}", {})
    elif a.action == "approve":
        return approve(int(a.target), open(a.text_file, encoding="utf-8").read() if a.text_file else None,
                       getattr(a, "repeat", False))
    elif a.action == "drop":
        return drop(int(a.target))
    elif a.action == "fetch":
        return fetch(int(a.target))
    elif a.action == "escalate":
        return escalate(int(a.target), getattr(a, "reason", None) or "")
    elif a.action == "due":
        return [{"id": h["id"], "cmd": h["cmd"], "to": h["to_id"], "at": later._bj(h["created_at"]),
                 "waiting_sec": store.now() - h["created_at"], "params": _params_view(h), "where": _chat_name(h["to_id"])} for h in codex_due()]
    chats = [k[0][len("review:"):] for k in store.db().execute("SELECT key FROM meta WHERE key LIKE 'review:%'").fetchall()]
    return {"reviewing": [dict(reviewing(c), chat_id=c) for c in chats if reviewing(c)],
            "held": [{"id": h["id"], "cmd": h["cmd"], "to": h["to_id"], "at": later._bj(h["created_at"]),
                      "waiting_sec": store.now() - h["created_at"], "preview": h["preview"], "params": _params_view(h)}
                     for h in held()]}
