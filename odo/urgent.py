"""应用内加急 Odo 自己发的一条消息（手册和 SOP 都写了急单要加急，Codex 却没有命令做）。

    python3 -m odo urgent --message om_… --reason "急单 30 分钟没回" [--user ou_…]

规矩（手册「催人最多应用内加急」，主人 11-22 / 11-23 / 11-26）：
- 只加急 Odo 自己发出的消息（飞书只允许加急机器人自己发的）；--user 不填就是那条消息的收件人（单聊对方）。
- 只用应用内加急，不用短信、电话加急。
- 只在上班时间（北京时间工作日 9:00–20:00）加急；下班后、周末拒绝，告诉你下个工作日几点再来。
- 同一条消息对同一个人只加急一次。加急后 30 分钟还没回，回去问运营要不要换人，不再加急。
"""
import datetime
import json

from . import store, workhours
from .botconfig import OWNER_NAME
from .feishu import client


class UrgentError(RuntimeError):
    pass


def _key(message_id, user):
    return f"urgent:{message_id}:{user}"


def _recipient(message_id):
    """这条消息是 Odo 发的吗；是的话返回 (chat_id, 默认加急对象 open_id 或 None)"""
    c = store.db()
    row = c.execute("""SELECT chat_id, receive_id, receive_id_type FROM sends WHERE message_id=? AND error IS NULL
                       ORDER BY id LIMIT 1""", (message_id,)).fetchone()
    if not row:
        return None
    if row["receive_id_type"] == "open_id":
        return row["chat_id"], row["receive_id"]
    chat = row["chat_id"] or row["receive_id"]
    peer = c.execute("SELECT peer_open_id FROM chats WHERE chat_id=? AND chat_mode='p2p'", (chat,)).fetchone()
    return chat, (peer["peer_open_id"] if peer else None)


def urgent(message_id, reason, user=None, flow="odo.urgent", now=None):
    if not reason or len(reason.strip()) < 4:
        raise UrgentError("--reason 要写清楚为什么加急（至少 4 个字）")
    from . import triage
    try:
        triage.check_app_urgent(reason)
    except ValueError as e:
        raise UrgentError(str(e))
    now = (now or datetime.datetime.now(workhours.BJ)).astimezone(workhours.BJ)
    if not workhours.in_work_hours(now):
        nxt = workhours.next_work_start(now)
        raise UrgentError(f"现在是北京时间 {now:%m-%d %H:%M}，不在上班时间（工作日 9:00–20:00），不加急；"
                          f"建在办，{nxt:%m-%d %H:%M} 之后还没回再加急")
    who = _recipient(message_id)
    if not who:
        raise UrgentError("这条不是 Odo 发出的消息（发送记录里没有），飞书只能加急 Odo 自己发的")
    chat_id, default_user = who
    user = user or default_user
    if not user or not user.startswith("ou_"):
        raise UrgentError("认不出加急给谁：群消息要用 --user 指定 open_id（ou_ 开头）")
    from . import silentgroup
    if silentgroup.on(chat_id):
        raise UrgentError(f"没加急：这个群默认不说话，要催谁先跟{OWNER_NAME}说")
    if store.get_meta(_key(message_id, user)):
        raise UrgentError("这条已经对他加急过一次了；30 分钟还没回就回去问运营要不要换个人问，不再加急")
    log = dict(message_id=message_id, chat_id=chat_id, receive_id=user, receive_id_type="open_id", msg_type="urgent",
               content=json.dumps({"reason": reason.strip()}, ensure_ascii=False), flow=f"{flow}.urgent", asks=0)
    try:
        client().request("PATCH", f"/im/v1/messages/{message_id}/urgent_app", "应用内加急",
                         params={"user_id_type": "open_id"}, json={"user_id_list": [user]})
    except Exception as e:
        store.log_send(error=str(e), **log)
        store.db().commit()
        raise UrgentError(f"飞书没加急成功：{e}")
    store.log_send(**log)
    store.set_meta(_key(message_id, user), {"at": int(now.timestamp()), "reason": reason.strip()})
    return {"message_id": message_id, "user": user, "urgent": True, "at": f"{now:%m-%d %H:%M}"}
