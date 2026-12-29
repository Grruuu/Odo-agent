"""默认不说话的群。

群登记表 groups.json 里写了 "speak": "confirm" 的群：
  - 主人本人在当条真的 @了 Odo，或引用了 Odo 在这个群里的消息：照常直接回那条（--reply-to 它）；
  - 别人 @Odo：Codex照常把话写好、照常 send-note，这里压住，私聊主人一张卡（原消息、拟回复、「发」「不发」），
    他点了「发」才发，一张卡只放行那一条；引用卡片回 Odo「改成……」也行（codexreply 里 flow=odo.review 那段）；
  - 普通消息、别人引用 Odo、接着 Odo 的话说、别家机器人 @Odo：都不接（grouppending.trigger）。
群上写了 "free" 的那段时间例外：见 free()，过点自动回到上面这套，已经压着的确认卡照旧等他点。

拦在总出口：发新消息（send._send_message）、改已发的（edit_note / edit_card）、贴表情（reactions）、加急（urgent），
不是回主人叫 Odo 的那条、也没有他对这一条的同意，就抛 send.SilentSend。所以前台下班提示、自动表情、晚点发、转交、
别的项目走 /hub/send，都绕不过去。压着的消息和 review.py 共用 deferred_sends（status=review），但另一个Codex不能代放。
"""
import datetime
import json
import os
import re

from . import groups, store
from .botconfig import NAME, OWNER_NAME

FLOW = "odo.review"          # 和复核问主人用同一个 flow：他引用卡片回话，代回照复核那段办
YES, NO = "发", "不发"
CARD = "silent_card:"        # 确认卡 message_id → {rid, chat_id, reply_to, status}
CARD_OF = "silent_card_of:"  # 压着的编号 → 确认卡 message_id
OK = "silent_ok:"            # 压着的编号 → 主人同意了（by、at）
ASKED = "silent_asked:"      # 群里那条 message_id → 已经拿去问主人了
_NAMED = re.compile(r"(?<![a-z])" + re.escape(NAME) + r"(?![a-z])", re.I)   # 正文里叫了机器人的名字，没真 @
_AT = re.compile(r"<at\s+(?:user_id|id)=[\"']?([^\"'>\s]+)[\"']?\s*>(.*?)</at>")


def on(chat_id):
    return groups.get(chat_id).get("speak") == "confirm"


def chat_for(to):
    """发给 to 是不是发进这种群：是就返回群的 chat_id"""
    return to if to and on(to) else None


def names_odo(row):
    """正文里叫了 Odo 的名字（不看有没有真 @）"""
    from . import grouppending as gp
    return bool(_NAMED.search(groups.plain(gp.said_of(row) or "")))


def _message(message_id):
    return store.db().execute("SELECT * FROM messages WHERE message_id=?", (message_id,)).fetchone() if message_id else None


def owner_called(row):
    """主人本人发的、当条叫了 Odo：返回 mention_odo（真的 @了，看 mentions，不看正文里写没写）、
    reply_odo（引用了 Odo 在这个群里的消息），都不是返回 None"""
    from . import people
    boss, bot = people.owner_open_id(), (store.get_meta("bot") or {}).get("open_id")
    if not row or not boss or not bot or row["sender_type"] != "user" or row["sender_id"] != boss:
        return None
    from . import grouppending as gp
    if bot in gp._mention_ids(row):
        return "mention_odo"
    return "reply_odo" if row["parent_id"] and row["parent_id"] in gp._odo_message_ids(store.db(), row["chat_id"]) else None


def free_window(chat_id):
    """限时放开的 (开始毫秒, 结束毫秒)；没写、或现在不在这段里返回 None"""
    w = groups.get(chat_id).get("free")
    if not w or not on(chat_id):
        return None
    a, b = (int(datetime.datetime.strptime(w[k], "%Y-%m-%d %H:%M:%S").replace(tzinfo=groups.BJ).timestamp() * 1000) for k in ("from", "to"))
    return (a, b) if a <= store.now() * 1000 < b else None


def free(row, odo_ids=None):
    """限时放开：这条现在能不能不经确认直接回。
    要同时满足：现在在窗口里、这条也是窗口里发的、同事发的、没拿去问过主人、跟 Odo 有关。能回返回哪一种（grouppending 的 kind），不能返回 None"""
    w = free_window(row["chat_id"]) if row else None
    if not w or not w[0] <= int(row["create_time"] or 0) < w[1] or row["sender_type"] != "user" or row["deleted"] or asked(row["message_id"]):
        return None
    from . import grouppending as gp
    if gp._bot_id() and gp._bot_id() in gp._mention_ids(row):
        return "mention_odo"
    if odo_ids is None:
        odo_ids = gp._odo_message_ids(store.db(), row["chat_id"])
    if row["parent_id"] and row["parent_id"] in odo_ids:
        return "reply_odo"
    if row["msg_type"] in ("text", "post") and names_odo(row):
        return "named_odo"
    return "follow_odo" if not row["parent_id"] and gp._follows_odo(row, row["chat_id"], odo_ids) else None


def _answers_free(chat_id, reply_to):
    row = _message(reply_to)
    return bool(row) and row["chat_id"] == chat_id and bool(free(row))


def _answers_owner(chat_id, reply_to):
    row = _message(reply_to)
    return bool(row) and row["chat_id"] == chat_id and bool(owner_called(row))


def approving(chat_id=None):
    """这个进程正在发主人点过「发」的那一条（later.run_one 带着编号起的）：返回编号，不是返回 None"""
    rid = os.environ.get("ODO_DEFERRED_ID") or ""
    if not rid.isdigit():
        return None
    row = store.db().execute("SELECT to_id, status FROM deferred_sends WHERE id=?", (int(rid),)).fetchone()
    if not row or row["status"] != "sending" or (chat_id and row["to_id"] != chat_id) or not store.get_meta(OK + rid):
        return None
    return int(rid)


def allowed(chat_id, reply_to=None):
    return not on(chat_id) or _answers_owner(chat_id, reply_to) or bool(approving(chat_id)) or _answers_free(chat_id, reply_to)


def _deny(what):
    from .send import SilentSend
    raise SilentSend(f"{what}：这个群默认不说话，只有{OWNER_NAME}本人在当条 @{NAME}、或引用 {NAME} 的消息才直接回。别人 @{NAME} 的，"
                     f"用 send-note --reply-to 他那条把拟好的话交上来，系统私聊{OWNER_NAME}确认，他点了才发")


def gate_send(to, reply_to=None):
    if not allowed(to, reply_to):
        _deny("没发")


def gate_edit(message_id):
    """改 Odo 在这种群里已发的：原来就是回主人叫 Odo 的能改，别的要重新给他确认"""
    row = _message(message_id)
    if not row or not on(row["chat_id"]):
        return
    s = store.db().execute("SELECT reply_to FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1", (message_id,)).fetchone()
    if not allowed(row["chat_id"], (s and s["reply_to"]) or row["parent_id"]):
        from .send import SilentSend
        raise SilentSend(f"没改：这个群默认不说话，改已发的也要{OWNER_NAME}确认。用 send-note --update {message_id} 把新版交上来，他点了才改")


def may_react(message_id):
    """这条能不能贴表情：别的群都能；这种群里只有主人 @Odo、引用 Odo 的那条、限时放开的能"""
    row = _message(message_id)
    return not row or not on(row["chat_id"]) or bool(owner_called(row)) or bool(free(row))


def gate_react(message_id):
    if not may_react(message_id):
        _deny("没贴表情")


# ---- 问主人 ----

def needs_ok(to, reply_to=None):
    return bool(chat_for(to)) and not allowed(to, reply_to)


def asked(message_id):
    """群里这条已经拿去问过主人（发、不发、还没点都算）：不再叫 Codex"""
    return bool(store.get_meta(ASKED + message_id))


def _name(open_id):
    u = store.user(open_id) if open_id else None
    return (u and u["name"]) or "群里有人"


def _readable(text):
    """@ 标签换成「@名字」：卡片是给主人看的，不能真去 @ 人"""
    return _AT.sub(lambda m: "@" + (m.group(2).strip() or ("所有人" if m.group(1) == "all" else _name(m.group(1)))), text or "")


def _draft(cmd, params):
    """拟的那条给人看的样子"""
    if cmd == "send-image":
        return "[图片] " + os.path.basename(params.get("name") or params.get("image") or "")
    if cmd == "send-file":
        return "[文件] " + os.path.basename(params.get("name") or params.get("attach") or "")
    parts = [f"**{params['title']}**" if params.get("title") else "", params.get("text") or params.get("body") or "",
             params.get("footnote") or ""]
    if params.get("option"):
        parts.append("按钮：" + " / ".join(str(x) for x in params["option"]))
    return _readable("\n".join(p for p in parts if p))


def ask(rid):
    """压下来的这条私聊主人问发不发。卡没发出去就撤掉压着的，抛出去让 Codex 重来"""
    from . import choices, grouppending, review, send
    row = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone()
    boss, boss_chat = os.environ.get("FEISHU_OWNER_OPEN_ID"), os.environ.get("FEISHU_OWNER_CHAT_ID")
    params, chat_id = json.loads(row["params"]), row["to_id"]
    src = _message(params.get("reply_to"))
    where = groups.get(chat_id).get("name") or "群里"
    lines = []
    if src:
        title = f"{_name(src['sender_id'])} 在「{where}」找 {NAME}，这样回可以不～"
        said = _readable(groups.plain(grouppending.text_of(src) or ""))
        lines += [choices.label_line("他说", f"北京时间 {grouppending._bj_at(src['create_time'])}"), said or "[没有文字]", "---"]
    else:
        title = f"{NAME} 想在「{where}」说这句，可以不～"
    if params.get("update"):
        lines.append(choices.label_line("改的是", f"{NAME} 之前在群里发的那条"))
    lines += [choices.label_line("拟回复", f"#{rid}"), _draft(row["cmd"], params)]
    guard = send._guard_repeats
    try:
        if not (boss and boss_chat):
            raise ValueError("没配 FEISHU_OWNER_OPEN_ID / FEISHU_OWNER_CHAT_ID")
        send._guard_repeats = False   # 两个人问差不多的，两张卡会很像：各问各的，别当成重复拦掉
        with review._as_owner("codex"):
            mid = choices.send_choice_card(boss_chat, title, [x for x in lines if x], [{"label": YES, "type": "primary"}, NO],
                                           NAME, FLOW, template="orange", allowed=[boss])["message_id"]
    except Exception as e:
        review.drop(rid)
        raise review.ReviewHeld(f"没发：这个群要{OWNER_NAME}确认，确认卡没发出去（{e}）。过一会儿同样的命令再跑一次") from e
    finally:
        send._guard_repeats = guard
    store.set_meta(CARD + mid, {"rid": rid, "chat_id": chat_id, "reply_to": params.get("reply_to"), "status": "waiting", "at": store.now()})
    store.set_meta(CARD_OF + str(rid), {"message_id": mid})
    store.set_meta(f"review_notified:{rid}", {"at": store.now()})   # 已经在问他了：不叫另一个 Codex 代看，也不再兜底提醒
    if params.get("reply_to"):
        store.set_meta(ASKED + params["reply_to"], {"rid": rid, "at": store.now()})
    return {"queued": rid, "review": True, "confirm": "waiting",
            "note": f"没发到群里：已私聊{OWNER_NAME}确认（#{rid}），他点了「发」系统自动发。别重发、别另外私聊他、别在群里贴表情，按「交给{OWNER_NAME}」收尾"}


def owner_said(rid):
    """现在这一轮是不是主人引用这张确认卡回的话（他说「发」「改成……」，Codex 照办）"""
    from . import people, runs
    card = (store.get_meta(CARD_OF + str(rid)) or {}).get("message_id")
    run = os.environ.get("ODO_HUB_RUN")
    if not card or not run:
        return False
    r = runs.db().execute("SELECT message_id, trigger, status FROM agent_runs WHERE id=?", (run,)).fetchone()
    if not r or r["status"] != "running" or r["trigger"] != "message:owner_followup":
        return False
    m = _message(r["message_id"])
    return bool(m) and m["parent_id"] == card and m["sender_id"] == people.owner_open_id()


def check_approve(row):
    """review.approve 放行前：这种群的只认主人本人对这一条的同意。能放返回 None，不能返回原因"""
    rid = str(row["id"])
    if not on(row["to_id"]):
        return None
    if not store.get_meta(OK + rid):
        if not owner_said(row["id"]):
            return f"#{rid} 要{OWNER_NAME}本人点确认卡上的「发」，或引用那张卡说了才能放行"
        store.set_meta(OK + rid, {"by": "reply", "at": store.now()})
    src = _message(json.loads(row["params"]).get("reply_to"))
    if src and src["deleted"]:
        return f"#{rid} 要回的那条已经撤回了，没发"
    return None


def closed(rid, tag, line):
    """主人引用卡片定的：把那张卡也收掉，免得还挂着两个按钮"""
    from . import choices
    mid = (store.get_meta(CARD_OF + str(rid)) or {}).get("message_id")
    rec = mid and store.get_meta(CARD + mid)
    if not rec or rec.get("status") != "waiting":
        return
    store.set_meta(CARD + mid, {**rec, "status": tag[0], "done_at": store.now()})
    store.db().execute("""UPDATE choice_cards SET status='chosen', chosen_label=?, chosen_value=?, operator=?, chosen_at=?
                          WHERE message_id=? AND status='open'""",
                       (tag[0], json.dumps(tag[0], ensure_ascii=False), os.environ.get("FEISHU_OWNER_OPEN_ID"), store.now(), mid))
    store.db().commit()
    choices.card_result(mid, FLOW, tag, [line], gap=False)


def result(r):
    """放行的结果 → 卡片上的标签和一句话"""
    if r.get("status") == "sent":
        return ("已发", "green"), "已发到群里"
    return ("没发出去", "red"), f"没发出去：{(r.get('error') or r.get('output') or '原因不明')[:200]}"


def on_choice(message_id):
    """确认卡被点了（choices._after_chosen 调）。只认主人本人"""
    from . import choices, review
    rec = store.get_meta(CARD + message_id)
    if not rec or rec.get("status") != "waiting":
        return
    c, boss = choices.get_choice(message_id), os.environ.get("FEISHU_OWNER_OPEN_ID")
    if not c or c["status"] != "chosen" or c.get("flow") != FLOW or not boss or c.get("operator") != boss:
        return
    rid = rec["rid"]
    store.set_meta(CARD + message_id, {**rec, "status": "done", "label": c["label"], "done_at": store.now()})
    if c["label"] != YES:
        review.drop(rid)
        choices.card_result(message_id, FLOW, ("不发", "grey"), ["没有发到群里"])
        return
    store.set_meta(OK + str(rid), {"by": "card", "at": store.now()})
    tag, line = result(review.approve(rid, repeat=True))
    choices.card_result(message_id, FLOW, tag, [line])
