"""他说得短，Odo 也说得短；发给主人的也过说话检查。

为什么在发送前看：说话规矩里写了「对方回四个字，别回四行」，可模型不管人家说多短都回差不多长，对方只发三五个字也回一大段。

  gate        他这次一共没超过 ASKED 个字，回他的超过 REPLY 个字：先不发，提醒删一遍。同一句话只提醒一次，再发就放行
  owner_gate  发给主人本人的，说话检查没过：同样只提醒一次

只提醒不硬拦：真消息里这类长回复，只有四分之一左右有多余的话，一刀切会删掉有用的。
不提醒的：问他要东西、要他动手的，坏消息、改口（看 --intent 或思考卡）；他问为什么、怎么弄、要名单的；
他发了图、文件、链接的；写成分块的（那是卡片）；群里、排着晚点发的、系统提醒和定时任务的汇报。
"""
import os
import re
import sys

from . import botconfig, store

ASKED = 15          # 他这次说的，连着几条合起来算
REPLY = 40          # 回他的
FRESH = 30 * 60     # 秒：他说完超过这么久，Odo 多半是在说新的事
KEEP = 24 * 3600    # 秒：提醒过的记这么久
LONG_OK = {"ask_decision", "ask_info", "delegate", "blocked", "decline", "correction"}
_FULL = re.compile(r"为什么|为啥|为何|怎么(?!样)|咋(?!样)|如何|意思|懂|明白|区别|原理|流程|步骤|介绍|功能|能做(?:什么|啥)|能干(?:嘛|什么|啥)"
                   r"|哪些|哪几|名单|清单|明细|列(?:一)?下|分别|\bwhy\b|\bhow\b|explain|\blist\b", re.I)
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/%+]*")


def size(text):
    """多少字：单号、英文词、数字、链接一个算一个；整段没有中文的按词折算（style._n）；@ 和飞书表情不算"""
    from . import style
    t = re.sub(r"@_user_\d+|@_all", "", text or "")   # 先去掉 @：_plain 会把下划线当斜体记号去掉，就认不出了
    t = style.outside_draft(style._plain(t)).replace("☺", "")
    if not style._CJK_RE.search(t):
        return style._n(t)
    return len(re.sub(r"\s", "", _WORD.sub("w", t)))


def said(to, now=None):
    """他这次说的：单聊里最近连着说的那几条 [{message_id, text}]，旧的在前。群聊、说完很久了、带图带文件的返回 []"""
    from .userauth import _text
    c = store.db()
    chat = c.execute("SELECT chat_id FROM chats WHERE (chat_id=? OR peer_open_id=?) AND chat_mode='p2p'", (to, to)).fetchone()
    if not chat:
        return []
    since = (int(now or store.now()) - FRESH) * 1000
    out = []
    for r in c.execute("""SELECT message_id, msg_type, content, sender_type, create_time FROM messages
                          WHERE chat_id=? AND COALESCE(deleted, 0)=0 ORDER BY create_time DESC LIMIT 30""", (chat["chat_id"],)):
        if r["sender_type"] != "user":
            if out:
                break
            continue      # Odo 先回过一句「我去看下」，还算在答他
        if not out and int(r["create_time"] or 0) < since:
            return []
        text = _text(r["msg_type"], r["content"]) if r["msg_type"] in ("text", "post") else ""
        if not text.strip() or re.search(r"\[(?:图片|视频|附件|文件夹)\]|https?://", text):
            return []
        out.append({"message_id": r["message_id"], "text": text})
    return out[::-1]


def once(key, ident):
    """这件事第一次提醒返回 True，提醒过的返回 False"""
    now = store.now()
    seen = {k: v for k, v in (store.get_meta(key) or {}).items() if now - v < KEEP}
    if ident in seen:
        return False
    store.set_meta(key, {**seen, ident: now})
    return True


def _stop(a, text, msg, why):
    store.log_send(receive_id=a.to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text", content=(text or "")[:2000],
                   flow=getattr(a, "flow", None), asks=0, error=why)
    print(msg, file=sys.stderr)
    sys.exit(5)


def _skip(a):
    from . import owner
    return (owner.current() != "codex" or os.environ.get("ODO_DEFERRED") == "1" or getattr(a, "style_ok", False)
            or bool(getattr(a, "update", None)) or not getattr(a, "to", None))


def gate(a, text):
    """send-note 发之前，别的检查都过了再看"""
    from . import style, think
    if _skip(a) or ".reply" not in (getattr(a, "flow", None) or "") or style.structured(text):
        return
    n = size(text)
    if n <= REPLY:
        return
    his = said(a.to)
    if not his or (getattr(a, "reply_to", None) and a.reply_to not in {x["message_id"] for x in his}):
        return      # 引用的是更早的一条，不是在答他刚说的
    words = "\n".join(x["text"] for x in his)
    k = size(words)
    if not k or k > ASKED or _FULL.search(words):
        return
    if (getattr(a, "intent", None) or (think.latest(a.to) or {}).get("intent")) in LONG_OK:
        return
    if not once(f"short_reply:{a.to}", his[-1]["message_id"]):
        return
    _stop(a, text, f"先没发：他这次只说了 {k} 个字，这条有 {n} 个字。删一遍再发，能一段、{REPLY} 字以内说完就这么说"
                   "（codex/tone.md「他说得短，你也说得短」）——\n"
                   "- 他没问的第二件、你怎么查的、没有新东西的收尾（「好了告诉你」）先去掉\n"
                   "- 要他动手的、坏消息、不说会误事的留着，单号和结果不能丢\n"
                   "删完还是要这么长，就直接再发一次，这句话不会再提醒。", f"short_reply: {k}/{n}")


def _job(run_id):
    """这一轮是不是定时任务、自省"""
    if not run_id:
        return False
    from . import runs
    r = runs.db().execute("SELECT agent FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    return bool(r) and r["agent"] in ("job", "reflect")


def owner_gate(a, text):
    """发给主人本人的：说话检查没过，提醒一次。系统提醒、定时任务的汇报、卡片不看"""
    from . import digest, style
    run = store.current_run()
    if (_skip(a) or getattr(a, "cmd", None) not in ("send-note", "send-text") or style.structured(text)
            or digest.is_notice(getattr(a, "flow", None)) or _job(run)):
        return
    problems = style.check(text, intent=getattr(a, "intent", None))
    if not problems or not once("owner_style", run or f"{store.now() // 600}"):
        return
    _stop(a, text, "先没发：这条发给" + botconfig.OWNER_NAME + "，读起来费劲（codex/tone.md「主动开口、或者换了件事，第一句先说是哪件事」）——\n- "
          + "\n- ".join(problems) + "\n顺手看一眼：只读第一句，他知不知道在说哪件事、要他做什么。改了再发；改不了就直接再发一次，这一轮不会再提醒。",
          "owner_style: " + str(len(problems)))
