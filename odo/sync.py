"""把已知会话的消息拉到本地 SQLite。

会话来源：统一发送时登记、im/v1/chats 群列表、FEISHU_OWNER_CHAT_ID、手动添加的 chat_id。
"""
import os
import threading
import time

from . import botconfig, store
from .feishu import FeishuError, client

INFO_TTL = 3600          # 会话名称 / 成员刷新间隔
USER_TTL = 86400         # 通讯录信息刷新间隔
GROUP_LIST_TTL = 600     # 群列表刷新间隔
OVERLAP = 86400          # 增量同步回看 1 天，捕捉编辑和撤回
FIRST_SYNC_DAYS = int(os.environ.get("ODO_FIRST_SYNC_DAYS") or 7)  # 新会话 / --full 只补这么多天的历史
MARKS_BUDGET = 30        # 每轮最多补拉多少次表情 / 已读（serve 后台每 60 秒一轮）
READ_WINDOW = 7 * 86400  # 已读只能查 7 天内 Odo 发的消息
CATCHUP_WINDOW = 300     # 补拉到的漏掉的消息：5 分钟内的照常回应（表情 / Typing），更早的只入库

_lock = threading.Lock()


def discover():
    owner_chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if owner_chat:
        store.register_chat(owner_chat, "env", "p2p", os.environ.get("FEISHU_OWNER_OPEN_ID"))
    last = store.get_meta("group_list_at") or 0
    if time.time() - last > GROUP_LIST_TTL and not botconfig.ONLY_FROM:   # 试装只理几个人时不进群
        gs = client().group_chats()
        for g in gs:
            store.register_chat(g["chat_id"], "group_list", g.get("chat_mode") or "group")
        store.set_meta("group_list_at", int(time.time()))
        tell_new_groups(gs)
        pull_bots()
    bot = store.get_meta("bot")
    if not bot or not bot.get("open_id") or time.time() - bot.get("at", 0) > USER_TTL:
        info = client().bot_info()
        store.set_meta("bot", {"name": info.get("app_name") or "Odo", "avatar": info.get("avatar_url"),
                               "app_id": client().app_id, "open_id": info.get("open_id"), "at": int(time.time())})


def tell_new_groups(gs):
    """Odo 被拉进没登记的群：谁 @ 都接（groups.mention 默认 anyone），私聊主人群名和 chat_id 记一下，每个群只说一次"""
    if not RESPOND:  # 本机镜像也跑同步，自己另记一份「说过了」，服务端也发就成了一个群说两遍
        return
    from . import groups
    told = set(store.get_meta("unlisted_groups_told") or [])
    new = [g for g in gs if g["chat_id"] not in groups.all_groups() and g["chat_id"] not in told]
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not new or not chat:
        return
    from .send import send_note
    try:
        send_note(chat, new_groups_text(new), flow="odo.group_new", mood="")
    except Exception:
        return  # 下一轮再说
    store.set_meta("unlisted_groups_told", sorted(told | {g["chat_id"] for g in new}))


def new_groups_text(gs):
    """群名做成点开就进群的链接，不贴 oc_ 开头的群 ID；知道群主就带上"""
    lines = []
    for g in gs:
        name = (g.get("name") or "没名字的群").replace("[", "【").replace("]", "】")
        line = f"- [{name}](https://applink.feishu.cn/client/chat/open?openChatId={g['chat_id']})"
        owner = store.user(g["owner_id"]) if g.get("owner_id") else None
        if owner and owner.get("name"):
            line += f"　群主 {owner['name']}"
        lines.append(line)
    head = "Odo 被拉进了新群" if len(gs) == 1 else f"Odo 被拉进了 {len(gs)} 个新群"
    return f"{head}，先按谁 @ 都接：\n" + "\n".join(lines)


def refresh_user(open_id, force=False):
    u = store.user(open_id)
    if u and u["source"] == "contact" and not force and time.time() - (u["updated_at"] or 0) < USER_TTL:
        return
    try:
        d = client().user(open_id)
    except FeishuError:
        return  # 不在通讯录可用范围内时，用成员列表里的名字
    if d.get("name"):
        store.upsert_user(open_id, d.get("name"), d.get("en_name"),
                          (d.get("avatar") or {}).get("avatar_240"), source="contact")


def refresh_chat_info(c, force=False):
    if not force and c.get("info_at") and time.time() - c["info_at"] < INFO_TTL:
        return
    cid = c["chat_id"]
    info = client().chat_info(cid)
    fields = {"chat_mode": info.get("chat_mode") or c.get("chat_mode"), "info_at": store.now()}
    if info.get("name"):
        fields["name"] = info["name"]
    if info.get("avatar"):
        fields["avatar"] = info["avatar"]
    members = client().chat_members(cid)
    for m in members:
        store.upsert_user(m["member_id"], m.get("name"))
    if fields["chat_mode"] == "p2p" and members:
        fields["peer_open_id"] = members[0]["member_id"]
    store.update_chat(cid, **fields)
    if fields["chat_mode"] != "p2p":
        refresh_bots(cid)
    for m in members:
        refresh_user(m["member_id"])


def pull_bots():
    """本机镜像不收长连接事件，库里的机器人都是 cli_…，自己对不上名字：从服务端取现成的名字和头像"""
    url, token = os.environ.get("ODO_HUB_URL"), os.environ.get("ODO_HUB_TOKEN")
    if RESPOND or not url or not token:
        return
    import json
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/hub/bots", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 服务端在内网，不走本机代理
        with opener.open(req, timeout=15) as r:
            d = json.loads(r.read())
    except (OSError, ValueError):
        return  # 下一轮再取
    store.add_bots(d.get("names") or {}, d.get("avatars") or {})


def refresh_bots(chat_id):
    """记下群里各家机器人的名字和头像，会话页显示用。
    群里的机器人列表只有名字；头像、已经退群的名字查应用信息，每个应用一天查一次，查不到的也一样"""
    try:
        names = {b["bot_id"]: b["bot_name"] for b in client().chat_bots(chat_id) if b.get("bot_id") and b.get("bot_name")}
    except (FeishuError, OSError):
        names = {}  # 取不到就用上次记的
    apps, pairs = store.chat_bot_ids(chat_id)
    got, avatars = _app_infos(apps)
    names.update(got)
    known = {**store.bot_avatars(), **avatars}
    for ou, app_id in pairs.items():  # 名字以群里现在的为准，头像只有应用信息里有
        if ou in names:
            names[app_id] = names[ou]
        elif app_id in names:
            names[ou] = names[app_id]
        if app_id in known:
            avatars[ou] = known[app_id]
    store.add_bots(names, avatars)


def learn_apps(app_ids):
    """记下这几个应用（cli_…）的名字和头像。「应用」栏的群里有 Odo 不认识的机器人时用"""
    names, avatars = _app_infos(app_ids)
    store.add_bots(names, avatars)


def _app_infos(apps):
    """查应用信息：({cli_…: 名字}, {cli_…: 头像})，每个应用一天查一次，查不到的也一样"""
    names, avatars, apps_at = {}, {}, store.get_meta("bot_apps_at") or {}
    todo = [a for a in sorted(apps) if time.time() - apps_at.get(a, 0) > USER_TTL]
    for app_id in todo:
        try:
            info = client().app_info(app_id)
        except FeishuError:
            info = {}
        except OSError:
            continue  # 网络问题，下一轮再查
        apps_at[app_id] = int(time.time())
        if info.get("app_name"):
            names[app_id] = info["app_name"]
        if info.get("avatar_url"):
            avatars[app_id] = info["avatar_url"]
    if todo:
        store.set_meta("bot_apps_at", apps_at)
    return names, avatars


def sync_chat(chat_id, full=False):
    c = store.chat(chat_id) or {"chat_id": chat_id}
    refresh_chat_info(c)
    last = store.last_create_time(chat_id)
    if full or not last:  # 头一次同步只补最近几天（主人 11-27：拉一个新群把 29745 条全历史都拉下来了，用不着）
        start = int(time.time()) - FIRST_SYNC_DAYS * 86400
    else:
        start = last // 1000 - OVERLAP
    items = list(client().iter_messages(chat_id, start))  # 先把网络请求做完，再一次性写库
    if c.get("chat_mode") == "p2p":
        items += _thread_items(chat_id, start, {i["message_id"] for i in items})
    ids = [i["message_id"] for i in items]
    seen = set()
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        seen |= {r[0] for r in store.db().execute(
            f"SELECT message_id FROM messages WHERE message_id IN ({','.join('?' * len(chunk))})", chunk)}
    with store.tx():
        for item in items:
            store.upsert_message(item)
    if last:  # 不是第一次同步：长连接漏掉的新消息补一次回应
        _catch_up([i for i in items if i["message_id"] not in seen], c.get("chat_mode"))
    n = len(items)
    senders = {(i.get("sender") or {}).get("id") for i in items
               if (i.get("sender") or {}).get("sender_type") == "user" and (i.get("sender") or {}).get("id")}
    for oid in senders:
        if not store.user(oid):
            refresh_user(oid)
    store.update_chat(chat_id, synced_at=store.now(), last_error=None)
    return n


THREAD_DAYS = 3  # 单聊里这几天有人说过话的话题，同步时一起看


def _thread_items(chat_id, start, have):
    """单聊话题里 start 之后的消息：按会话列不返回话题里的回复，长连接漏掉的只有这里补得回来"""
    out = []
    for (tid,) in store.db().execute("""SELECT DISTINCT thread_id FROM messages WHERE chat_id=? AND create_time>=?
                                        AND thread_id IS NOT NULL""", (chat_id, (store.now() - THREAD_DAYS * 86400) * 1000)).fetchall():
        try:
            for item in client().iter_thread(tid):  # 从新到旧
                if int(item.get("create_time") or 0) < start * 1000:
                    break
                if item["message_id"] not in have:
                    have.add(item["message_id"])
                    out.append(item)
        except FeishuError as e:
            print(f"话题 {tid} 没拉到：{e}", flush=True)  # 不耽误主聊天，下一轮再拉
    return out


def _dissolved(chat_id):
    """同步出错时查一下是不是群解散了（成员、消息都取不到，会话信息还查得到）"""
    try:
        return client().chat_info(chat_id).get("chat_status") == "dissolved"
    except Exception:
        return False  # 查不出来就照常报错，下一轮再查


def marks_loop(interval=60):
    """serve 后台：同步一轮（补上长连接漏掉的消息），再补拉表情回应和已读。单聊优先。"""
    while True:
        try:
            sync_all()
        except Exception as e:
            print(f"同步失败：{e}", flush=True)
        try:
            from . import forwards
            forwards.fill()
        except Exception as e:
            print(f"补取合并转发失败：{e}", flush=True)
        try:
            budget = MARKS_BUDGET
            cs = sorted((c for c in store.chats() if not c.get("dissolved_at")), key=lambda c: c.get("chat_mode") != "p2p")
            for c in cs:
                if budget <= 0:
                    break
                budget = refresh_marks(c["chat_id"], c.get("chat_mode") == "p2p", budget)
        except Exception as e:
            print(f"补拉表情 / 已读失败：{e}", flush=True)
        time.sleep(interval)


def refresh_marks(chat_id, p2p=False, budget=MARKS_BUDGET):
    """补拉表情回应和已读。表情：没拉过的拉一次，1 天内的消息 30 分钟再拉；之后靠长连接事件。
    已读：7 天内 Odo 发的消息，单聊对方读过就不再查，群聊 30 分钟查一次。"""
    t = store.now()
    db = store.db()
    app_id = client().app_id
    rows = db.execute("""SELECT m.message_id, m.sender_type, m.sender_id, m.create_time, k.reactions_at, k.reads_at,
                           EXISTS(SELECT 1 FROM msg_reads r WHERE r.message_id=m.message_id) AS has_read
                         FROM messages m LEFT JOIN msg_checks k ON k.message_id=m.message_id
                         WHERE m.chat_id=? AND m.deleted=0 ORDER BY m.create_time DESC LIMIT 300""",
                      (chat_id,)).fetchall()
    for r in rows:
        if budget <= 0:
            break
        age = t - (r["create_time"] or 0) // 1000
        if r["reactions_at"] is None or (age < 86400 and t - r["reactions_at"] > 1800):
            budget -= 1
            try:
                items = client().reactions(r["message_id"])
            except FeishuError:
                items = []
            store.replace_reactions(r["message_id"], [
                ((i.get("reaction_type") or {}).get("emoji_type"), (i.get("operator") or {}).get("operator_type"),
                 (i.get("operator") or {}).get("operator_id"), i.get("action_time")) for i in items])
        if r["sender_id"] == app_id and age < READ_WINDOW and not (p2p and r["has_read"]) \
                and (r["reads_at"] is None or t - r["reads_at"] > (60 if p2p else 1800)):
            budget -= 1
            try:
                items = client().read_users(r["message_id"])
            except FeishuError:
                items = []
            store.replace_reads(r["message_id"], [(i.get("user_id"), i.get("timestamp")) for i in items])
    return budget


# 镜像模式（web.serve(mirror=True)）关掉：补拉到的新消息只入库，不挂表情 / Typing
RESPOND = True


def _catch_up(new_items, chat_mode):
    if not RESPOND:
        return
    from . import listener
    cutoff = (time.time() - CATCHUP_WINDOW) * 1000
    for item in new_items:
        if (item.get("sender") or {}).get("sender_type") != "user" or int(item.get("create_time") or 0) < cutoff:
            continue
        print(f"[补拉] {item['chat_id']} {item.get('msg_type')} {item['message_id']}", flush=True)
        listener.respond(item, chat_mode)


def sync_all(full=False):
    """同步所有已知会话。并发调用时，后来的直接返回。"""
    if not _lock.acquire(blocking=False):
        return {"skipped": True}
    try:
        errors = {}
        try:
            discover()
        except Exception as e:  # 网络问题不影响已知会话
            errors["discover"] = str(e)
        counts = {}
        for c in store.chats():
            if c.get("dissolved_at"):
                continue
            try:
                counts[c["chat_id"]] = sync_chat(c["chat_id"], full)
            except Exception as e:
                if isinstance(e, FeishuError) and _dissolved(c["chat_id"]):
                    store.update_chat(c["chat_id"], dissolved_at=store.now(), last_error=None)
                    continue
                errors[c["chat_id"]] = str(e)
                store.update_chat(c["chat_id"], last_error=str(e))
        return {"counts": counts, "errors": errors, "at": store.now()}
    finally:
        _lock.release()


def add_chat(chat_id):
    store.register_chat(chat_id, "manual")
    try:
        n = sync_chat(chat_id, full=True)
    except Exception:
        store.db().execute("DELETE FROM chats WHERE chat_id=? AND source='manual'", (chat_id,))
        store.db().commit()
        raise
    return n
