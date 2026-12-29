"""飞书长连接：接收消息事件和卡片按钮回调。

- im.message.receive_v1：用户发给 Odo 的消息实时落库；没见过的会话自动登记并补历史。
  别人发来的单聊消息、群里 @Odo 的消息：不自动挂 Typing（代回要亮表情自己调 thinking start）；
  情绪明显的（哈哈、谢谢、急…）回一个表情，挂上不撤（ODO_AUTO_EMOTION=0 关掉）。
- im.message.reaction.created_v1 / deleted_v1：表情回应落库，查看页面显示。
- im.message.recalled_v1：撤回只打标记，库里的原文保留。
- card.action.trigger：选择卡片的按钮点击，交给 choices.handle_action，3 秒内返回更新后的卡片。

同一个应用的多个长连接只有一个会收到事件，所以只在 serve 里起一个。
"""
import json
import logging
import os
import threading

from . import botconfig, store
from .config import env

log = logging.getLogger("odo.listener")
status = {"connected": False, "error": None}


def _to_dict(obj):
    import lark_oapi as lark
    return json.loads(lark.JSON.marshal(obj))


def _ignored(open_id, chat_type="p2p"):
    """试装时只理 runtime.only_from 里的人：别人的、群里的一律不收"""
    return bool(botconfig.ONLY_FROM) and (open_id not in botconfig.ONLY_FROM or chat_type != "p2p")


def on_message(data):
    try:
        _on_message(data)
    except Exception:
        log.exception("处理消息事件失败")


def _on_message(data):
    d = _to_dict(data)
    ev = d.get("event") or {}
    m = ev.get("message") or {}
    sender = ev.get("sender") or {}
    sid = (sender.get("sender_id") or {}).get("open_id")
    if not m.get("message_id") or not m.get("chat_id") or _ignored(sid, m.get("chat_type")):
        return
    mentions = [{"key": x.get("key"), "id": (x.get("id") or {}).get("open_id"), "id_type": "open_id",
                 "name": x.get("name")} for x in m.get("mentions") or []]
    item = {
        "message_id": m["message_id"], "chat_id": m["chat_id"], "msg_type": m.get("message_type"),
        "create_time": m.get("create_time"), "update_time": m.get("update_time") or m.get("create_time"),
        "sender": {"id": sid, "id_type": "open_id", "sender_type": sender.get("sender_type") or "user"},
        "body": {"content": m.get("content")}, "mentions": mentions or None,
        "parent_id": m.get("parent_id"), "root_id": m.get("root_id"), "thread_id": m.get("thread_id"),
    }
    known = store.chat(m["chat_id"])
    store.register_chat(m["chat_id"], "event", m.get("chat_type"),
                        sid if m.get("chat_type") == "p2p" else None)
    store.upsert_message(item)
    if m.get("message_type") == "merge_forward":
        from . import forwards  # 事件里没有转来的聊天，另取一次
        forwards.expand_later(m["message_id"])
    print(f"[事件] {m['chat_id']} {m.get('message_type')} {m['message_id']} 发送人 {sid}", flush=True)
    respond(item, m.get("chat_type"))
    if m.get("chat_type") == "p2p" and (sender.get("sender_type") or "user") == "user":
        from . import frontdesk  # 私聊 Odo 的人先认出是谁，按档位接待（前台卡片 / 直达系统 / 打招呼），里面会认人
        frontdesk.on_user_message(item, m.get("chat_type"), sid)
        from . import manualtab  # 第一次私聊：顶部挂上说明书
        manualtab.ensure_later(m["chat_id"])
    elif _is_to_odo(m.get("chat_type"), sender.get("sender_type") or "user", mentions):
        from . import frontdesk  # 群里下班后、午休 @Odo：当场说一声几点办
        frontdesk.on_group_message(item, sid)
    threading.Thread(target=_after_message, args=(m["chat_id"], sid, not known, sender.get("sender_type")), daemon=True).start()


def respond(item, chat_type):
    """对一条新收到的消息做出反应：情绪明显就挂情绪表情。
    长连接事件和补拉（serve 重启 / 断线期间漏掉的）共用。"""
    from . import reactions
    sender = item.get("sender") or {}
    mentions = item.get("mentions") or []
    if not _is_to_odo(chat_type, sender.get("sender_type"), mentions):
        return
    from . import silentgroup
    if not silentgroup.may_react(item["message_id"]):
        return   # 默认不说话的群：别人 @Odo 也不自动贴
    mid, cid = item["message_id"], item["chat_id"]
    text = reactions.message_text(item.get("msg_type"), (item.get("body") or {}).get("content"))
    if os.environ.get("ODO_AUTO_EMOTION", "1") != "0":
        threading.Thread(target=_emotion, args=(mid, text, cid), daemon=True).start()


def _is_to_odo(chat_type, sender_type, mentions):  # 对 Odo 说的话（单聊 / 群里 @Odo）
    if sender_type != "user":
        return False
    if chat_type == "p2p":
        return True
    bot = (store.get_meta("bot") or {}).get("open_id")
    return bool(bot) and any((x or {}).get("id") == bot for x in mentions)


def _after_message(chat_id, sender_id, new_chat, sender_type=None):
    from . import sync
    try:
        if new_chat:
            sync.sync_chat(chat_id, full=True)  # 新会话：补会话信息和历史
        elif sender_type in ("app", "bot"):  # 刚拉进群的智能体：名字一天才刷一次，这里当场取，不然代回看到的是一串 ID
            if sender_id and not store.bot_names().get(sender_id):
                sync.refresh_bots(chat_id)
        elif sender_id and not store.user(sender_id):
            sync.refresh_user(sender_id)
    except Exception as e:
        log.warning("补充会话信息失败 %s: %s", chat_id, e)


def _emotion(message_id, text, chat_id=None):
    import datetime
    from . import reactions, workhours
    if workhours.in_night(datetime.datetime.now(workhours.BJ)):   # 深夜不贴表情：真人睡着呢（主人 11-25）
        return
    try:
        e = reactions.react_emotion(message_id, text, delay=reactions.react_delay(message_id), chat_id=chat_id)
        if e:
            print(f"[表情] {message_id} {e}", flush=True)
    except Exception as ex:
        log.warning("挂情绪表情失败 %s: %s", message_id, ex)


def on_card_action(data):
    from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
    from . import choices, feishu
    try:
        resp = feishu.fix_card(choices.handle_action(_to_dict(data).get("event") or {}))
    except Exception as e:
        log.exception("处理卡片按钮失败")
        resp = {"toast": {"type": "error", "content": f"处理失败：{e}"}}
    return P2CardActionTriggerResponse(resp)


def _reaction(data, deleted):
    try:
        ev = _to_dict(data).get("event") or {}
        emoji = (ev.get("reaction_type") or {}).get("emoji_type")
        if ev.get("operator_type") == "app":
            op = ev.get("app_id")
        else:
            op = (ev.get("user_id") or {}).get("open_id")
        if ev.get("operator_type") != "app" and _ignored(op):
            return
        if ev.get("message_id") and emoji and op:
            store.set_reaction(ev["message_id"], emoji, ev.get("operator_type") or "user", op,
                               ev.get("action_time"), deleted)
    except Exception:
        log.exception("处理表情事件失败")


def on_reaction_created(data):
    _reaction(data, False)


def on_reaction_deleted(data):
    _reaction(data, True)


def on_message_recalled(data):
    """有人撤回消息：库里的原文留着，只打撤回标记（飞书接口之后再也拿不到原文）。
    要在开放平台「事件与回调 → 事件配置」加上「消息被撤回 im.message.recalled_v1」才会推过来；
    没加也不要紧，同步回看 1 天时拉到 deleted=true 一样会打标记，只是晚一点。"""
    try:
        ev = _to_dict(data).get("event") or {}
        if ev.get("message_id"):
            at = ev.get("recall_time")
            store.mark_recalled(ev["message_id"], int(at) if at else None)
    except Exception:
        log.exception("处理撤回事件失败")


def run():
    """阻塞运行长连接（需在主线程调用，lark-oapi 的 ws 客户端用模块级事件循环）。"""
    import lark_oapi as lark
    handler = (lark.EventDispatcherHandler.builder("", "")
               .register_p2_im_message_receive_v1(on_message)
               .register_p2_card_action_trigger(on_card_action)
               .register_p2_im_message_reaction_created_v1(on_reaction_created)
               .register_p2_im_message_reaction_deleted_v1(on_reaction_deleted)
               .register_p2_im_message_recalled_v1(on_message_recalled)
               .build())
    cli = lark.ws.Client(env("FEISHU_APP_ID"), env("FEISHU_APP_SECRET"), event_handler=handler,
                         log_level=lark.LogLevel.WARNING)
    status.update(connected=True, error=None)
    try:
        cli.start()
    except Exception as e:
        status.update(connected=False, error=str(e))
        raise
