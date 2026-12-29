"""一句话把一批确认卡都确认了（主人 12-24）。

同事有几十封邮件要发，说了「帮我一一发送」，不该还让她在话题里点几十次。
要点的卡多的时候，告诉她回一句话就行；她回了，用这条命令一次确认：

    python3 -m odo confirm-all --user ou_ --said <她那句 om_> --thread <话题那一句 om_> [--except <om_> …]
    python3 -m odo confirm-all --user ou_ --said <她那句 om_> --card <om_> --card <om_> …
    python3 -m odo confirm-all --user ou_ --said <她那句 om_>          再跑一次看办到第几张
    python3 -m odo confirm-all --user ou_ --stop                       她说停：没轮到的不办了，卡还能点

- 她那句话要是她本人发的、跟卡在同一个会话、**比卡晚**：先看到内容再答应的才算，卡出在后面的得再说一句。
- 每张都走本人点按钮的同一条路（choices.handle_action），权限、防重、结果写回卡片都一样；凭的是哪句话记在 card_actions。
- 命令只登记，常驻服务一张张办。发版重启打断的，起来接着办没轮到的；办到一半的那张由各自的 recover 查清，这里不重办。
"""
import json
import logging
import threading
import time

from . import store

KEY = "confirm_batch:"     # 她那句话的 message_id → 这一批
LIVE = 3600                # 重启后只接着办一小时内的，更早的让她自己点
GAP = 3                    # 服务多久看一次有没有新的一批
YES_LABELS = {"发送"}      # 邮件这类卡的确认按钮；别的都是「确认…」
# 这些 flow 前缀的卡不批量确认，逐条点：收不回的动作（删除、公开发帖……）。自己的业务卡有这类的，把它的 flow 前缀加进来
ONE_BY_ONE = ("odo.takeover_confirm", "odo.mail_signature", "odo.review")
_lock = threading.Lock()


class ConfirmAllError(ValueError):
    pass


def yes_index(row):
    """这张卡的确认按钮是第几个；不是「确认 / 不确认」的卡（几个方案里选一个的）、必须本人逐张点的，返回 None"""
    if row["multi"] or (row["flow"] or "").startswith(ONE_BY_ONE):
        return None
    opts = json.loads(row["options"])
    first = opts[0]
    if len(opts) < 2 or first.get("type") == "danger":     # 删行的卡逐张点
        return None
    if sum(o["label"].startswith("确认") for o in opts) > 1:     # 有两种确认法，得她自己选
        return None
    return 0 if first["label"].startswith("确认") or first["label"] in YES_LABELS else None


def _said(open_id, said):
    m = store.db().execute("SELECT chat_id, sender_type, sender_id, deleted, create_time FROM messages WHERE message_id=?", (said,)).fetchone()
    if not m:
        raise ConfirmAllError(f"没找到 {said} 这条消息")
    if m["sender_type"] != "user" or m["sender_id"] != open_id:
        raise ConfirmAllError(f"{said} 不是他本人发的，不能当他确认了")
    if m["deleted"]:
        raise ConfirmAllError("他那句话已经撤回了，不算确认")
    return m


def _row(card):
    return store.db().execute("SELECT * FROM choice_cards WHERE message_id=?", (card,)).fetchone()


def _in_thread(root):
    return [r[0] for r in store.db().execute(
        """SELECT s.message_id FROM sends s JOIN choice_cards k ON k.message_id=s.message_id
           WHERE s.reply_to=? AND s.error IS NULL AND k.status='open' ORDER BY s.id""", (root,)).fetchall()]


def _why_not(row, open_id, m):
    """这张不能凭这句话确认的原因；能就返回空"""
    if not row:
        return "不是 Odo 的确认卡"
    if row["status"] != "open":
        return "已经点过或作废了"
    if row["chat_id"] != m["chat_id"]:
        return "卡不在他说这句话的会话里"
    if open_id not in (json.loads(row["allowed"]) if row["allowed"] else []):
        return "这张卡没写明由他本人确认，要他自己点"
    if yes_index(row) is None:
        return "这种卡要他自己点"
    if int(m["create_time"] or 0) // 1000 <= row["created_at"]:
        return "卡是在他那句话之后出的，他还没看过：请他看了再说一句"
    return ""


def start(open_id, said, thread=None, cards=None, skip=None):
    from .choices import original
    if not said:
        raise ConfirmAllError("要写 --said：他说都确认的那条消息")
    m = _said(open_id, said)
    old = store.get_meta(KEY + said)
    if old:
        if old["open_id"] != open_id:
            raise ConfirmAllError("这句话不是他的")
        return progress(old)
    if bool(thread) == bool(cards):
        raise ConfirmAllError("写 --thread（话题里的全部）或 --card（可多个），二选一")
    skip = {original(x) for x in skip or []}
    want = [c for c in dict.fromkeys(_in_thread(thread) if thread else [original(x) for x in cards]) if c not in skip]
    kept = {c: why for c in want for why in [_why_not(_row(c), open_id, m)] if why}
    todo = [c for c in want if c not in kept]
    if not todo:
        return {"status": "nothing", "kept": kept, "message": "一张都没确认"}
    store.set_meta(KEY + said, {"open_id": open_id, "said": said, "cards": todo, "status": "running", "at": store.now()})
    return {"status": "started", "count": len(todo), "kept": kept,
            "message": f"这 {len(todo)} 张开始一张张办了，结果写回每张卡，话题里的全部办完那一句自己变成结果。别再请他点，也别说已经都办完了"}


def progress(job):
    rows = [_row(c) for c in job["cards"]]
    return {"status": job["status"], "count": len(rows), "confirmed": sum(bool(r) and r["status"] == "chosen" for r in rows),
            "left": [r["message_id"] for r in rows if r and r["status"] == "open"]}


def _jobs():
    rows = store.db().execute("SELECT key FROM meta WHERE key LIKE ?", (KEY + "%",)).fetchall()
    return [j for (k,) in rows for j in [store.get_meta(k)] if j and j["status"] == "running"]


def _end(said, status):
    with _lock:
        job = store.get_meta(KEY + said)
        if job and job["status"] == "running":
            store.set_meta(KEY + said, {**job, "status": status, "done_at": store.now()})


def stop(open_id):
    """他说停：没轮到的不办了。正在办的那一张拦不住"""
    jobs = [j for j in _jobs() if j["open_id"] == open_id]
    for j in jobs:
        _end(j["said"], "stopped")
    left = [c for j in jobs for c in progress(j)["left"]]
    return {"status": "stopped" if jobs else "nothing", "left": left}


def run(job):
    """一张张办。每张之前都再看一眼：他说停了、撤回了那句话、自己点过了的不办"""
    from . import choices, drain
    for card in job["cards"]:
        now = store.get_meta(KEY + job["said"])
        if drain.draining() or not now or now["status"] != "running":
            return
        try:
            m = _said(job["open_id"], job["said"])
        except ConfirmAllError:
            _end(job["said"], "stopped")
            return
        row = _row(card)
        if _why_not(row, job["open_id"], m):
            continue
        try:
            with drain.hold():
                choices.confirm_said(card, job["open_id"], yes_index(row), job["said"])
        except Exception:
            logging.getLogger("odo").exception("整批确认：这张没办成 %s", card)
    _end(job["said"], "done")


def tick():
    for job in _jobs():
        if store.now() - job["at"] > LIVE:
            _end(job["said"], "expired")
        else:
            run(job)


def loop():
    while True:
        try:
            tick()
        except Exception:
            logging.getLogger("odo").exception("整批确认出错")
        time.sleep(GAP)


def main(a):
    try:
        r = stop(a.user) if a.stop else start(a.user, a.said, a.thread, a.card, a.skip)
    except ConfirmAllError as e:
        return 2, f"错误：{e}"
    return 0, json.dumps(r, ensure_ascii=False, indent=1)
