"""群里有哪些智能体（机器人）、各自的头像。

    python3 -m odo chat-bots <oc_群>          # at 是在这个群里 @ 它用的 ou_…

只读，用 Odo 自己的身份，不用谁授权。群里的机器人列表只给 ou_… 和名字，头像要拿 cli_… 去查应用信息：
对应关系先用库里现成的（store.chat_bot_ids），没有就把它在群里发过的一条消息重新取一次，返回里的发送人是 cli_…；
在群里没说过话的，按名字对上已经认识的应用（同名的不止一个就不猜）。"""
import json

from . import store
from .feishu import FeishuError, client


def _app_of(c, chat_id, ou):
    """它在这个群发过的一条消息，重新取一次看是哪个应用"""
    r = store.db().execute("SELECT message_id FROM messages WHERE chat_id=? AND sender_id=? AND COALESCE(deleted,0)=0 ORDER BY create_time DESC LIMIT 1",
                           (chat_id, ou)).fetchone()
    if not r:
        return None
    try:
        app = ((c.get_message(r["message_id"]) or {}).get("sender") or {}).get("id") or ""
    except (FeishuError, OSError):
        return None
    return app if app.startswith("cli_") else None


def listing(chat_id):
    c = client()
    _, pairs = store.chat_bot_ids(chat_id)
    names, saved, me = store.bot_names(), store.bot_avatars(), store.get_meta("bot") or {}
    out = []
    for b in c.chat_bots(chat_id):
        ou, name = b.get("bot_id"), b.get("bot_name")
        if ou == me.get("open_id"):
            out.append({"name": name, "avatar": me.get("avatar") or saved.get(store.odo_app_id()), "self": True})
            continue
        app = pairs.get(ou) or _app_of(c, chat_id, ou)
        if not app:
            same = [k for k, v in names.items() if v == name and k.startswith("cli_")]
            app = same[0] if len(same) == 1 else None
        avatar = saved.get(app) or saved.get(ou)
        if app and not avatar:
            try:
                avatar = c.app_info(app).get("avatar_url")
            except (FeishuError, OSError):
                avatar = None
        if avatar:
            store.add_bots({}, {k: avatar for k in (app, ou) if k})
        out.append({"name": name, "at": ou, "avatar": avatar or None})
    return {"chat_id": chat_id, "count": len(out), "bots": out, "no_avatar": [x["name"] for x in out if not x["avatar"]]}


def main(a):
    print(json.dumps(listing(a.chat_id), ensure_ascii=False, indent=1))
