"""前台（主人 11-24，认人与路由第 2 步）：别人主动私聊 Odo 时，按认人档案（people.py）接待。

Odo 对主人以外的人默认是前台：打招呼、认人、导到对应系统，不碰主人的权限和信息。

  owner   主人本人：不接待（他是主人）
  pinned  固定用户：不出卡片，直接记下去向（route:<chat_id>），交给那个系统
  guessed 推测：回一句「在的～还是 OMS 物流那边的事不～」，往哪边转由代回会话看他说了什么再定
          （pending.py 没有 route:<chat_id> 时用档案里推测的去向）
  unknown 不认识：打个招呼，说明自己是谁，问要办什么

以前 2–5 秒内弹一张带〔聊 CRM 的事〕〔别的事〕按钮的卡片，像客服电话的按键菜单。
现在晚 DELAY_MIN–DELAY_MAX 秒、发一句普通的话，不带按钮；等的这段时间里代回会话先回了就不再招呼。
旧卡片被点了照样记（on_choice）。

推测 / 不认识的人来了，告诉主人一声（每人 QUIET 秒内一次），由人接手——各系统还没正式接管私聊之前，回答业务问题的还是人。

什么时候不接待（宁可不打扰）：
  - 他在回答 Odo 的提问（reactions.answers_question），或 Odo 最近 QUIET 秒内在这个会话里说过话（对话正在进行，有人在跟）
  - Odo 7 天内替某个项目找过他、他在那之后第一次开口（在接 Odo 的话，隔一夜才回也算）
  - 纯情绪消息（哈哈、谢谢）
  - 这个人 QUIET 秒内已经接待过
下班后、周末、午休来的正事（off_hours_notice）：不再一声不吭留到上班，
当场回一句「下班啦，明早上班第一件就帮你弄～很急的话跟我说一声，我加班帮你做」（午休说 12 点半回来）。
他接着说要、说急，代回当场办；说不急、回「好的」，照旧到点再办（pending 的 wants_now）。每个下班 / 午休时段对一个人只说一次；
深夜（22:30 后）、在忙、正聊着的、他说了急的不发。
群里直接 @Odo 的也说（on_group_message：下班后在群里 @Odo 排到第二天早上，看着像没人理）：
引用他那条回，一个群一个下班 / 午休时段只说一次（午休主人 12-14 加上）。
模型停了、私聊来的正事等满 10 分钟还接不上（busy_notices，主人 12-18）：先回一句卡住了，恢复后代回照样接。

ODO_FRONTDESK=0 整个关掉。
"""
import datetime
import hashlib
import json
import logging
import os
import re
import threading
import time
import zlib

from . import people, store

QUIET = 12 * 3600
DELAY_MIN, DELAY_MAX = 30, 60   # 秒：人看到消息、回一句，总得这么久
FLOW = "odo.frontdesk"
NOTIFY_FLOW = "odo.frontdesk_notify"
log = logging.getLogger("odo")


def enabled():
    return os.environ.get("ODO_FRONTDESK", "1") != "0"


def identity():
    from .identity import FOOT, foot
    return foot(os.environ.get("ODO_FRONTDESK_IDENTITY")) or FOOT


def on_user_message(item, chat_type, open_id):
    """长连接收到私聊消息后调；认人要查网络，放后台线程。不接待的人也照样认（档案 12 小时内不重认）"""
    if chat_type != "p2p" or not open_id or ((item.get("sender") or {}).get("sender_type") or "user") != "user":
        return
    if not enabled() or open_id == people.owner_open_id():
        people.identify_later(open_id)
        return
    with _waiting_lock:
        if open_id in _waiting:   # 等着招呼的时候他又发了一条：只招呼一次
            return
        _waiting.add(open_id)
    threading.Thread(target=_safe_handle, args=(item, open_id), daemon=True).start()


_waiting, _waiting_lock = set(), threading.Lock()
_group_lock = threading.Lock()


def on_group_message(item, open_id):
    """长连接收到群里 @Odo 的消息后调：下班后、午休来的当场说一声几点办。等一会儿再发，和私聊一样"""
    if enabled() and open_id and open_id != people.owner_open_id():
        threading.Thread(target=_safe_group, args=(item, open_id), daemon=True).start()


def _safe_group(item, open_id):
    try:
        time.sleep(delay_for(item.get("message_id")))
        with _group_lock:   # 两个人前后脚 @Odo：一条发完记下了，另一条再看，不会各回一句
            group_notice(item, open_id)
    except Exception:
        log.exception("群里下班提示失败 %s", item.get("message_id"))


def group_notice(item, open_id, now=None):
    """群里直接 @Odo、要留到上班 / 午休结束才回的，当场说一声；返回做了什么（没发返回 None）"""
    from . import grouppending
    last_odo = grouppending.waiting_mention(item["chat_id"], item["message_id"])
    if last_odo is None:
        return None
    return off_hours_notice(item, open_id, now, group_last_odo_ms=last_odo)


def delay_for(message_id):
    """这条消息等几秒再招呼：按 message_id 定（同一条重算还是同一个数），ODO_FRONTDESK_DELAY 可直接指定（测试给 0）"""
    v = os.environ.get("ODO_FRONTDESK_DELAY")
    if v is not None:
        return max(0, int(v))
    h = int(hashlib.sha1((message_id or "").encode()).hexdigest(), 16)
    return DELAY_MIN + h % (DELAY_MAX - DELAY_MIN + 1)


def _safe_handle(item, open_id):
    try:
        time.sleep(delay_for(item.get("message_id")))
        handle(item, open_id)   # 等完再判一次要不要招呼：这段时间里代回会话回过了就算对话进行中
        people.identify(open_id)  # 没接待（对话进行中等）也认一下；接待过的这里直接返回缓存
    except Exception:
        log.exception("前台接待失败 %s", item.get("message_id"))
    finally:
        with _waiting_lock:
            _waiting.discard(open_id)


def _text(item):
    from .reactions import message_text
    return (message_text(item.get("msg_type"), (item.get("body") or {}).get("content")) or "").strip()


def _odo_spoke_recently(chat_id, before_ms, now=None):
    """Odo 最近 QUIET 秒内在这个会话里说过话（发送记录或同步到的 app 消息）"""
    since = int(now or time.time()) - QUIET
    r = store.db().execute("SELECT 1 FROM sends WHERE chat_id=? AND error IS NULL AND sent_at>=? LIMIT 1", (chat_id, since)).fetchone()
    if r:
        return True
    r = store.db().execute(f"SELECT 1 FROM messages WHERE chat_id=? AND {store.odo_sql()} AND create_time>=? AND create_time<? LIMIT 1",
                           (chat_id, since * 1000, before_ms)).fetchone()
    return bool(r)


REPLY_WINDOW = 7 * 86400


def _replying_to_odo(chat_id, message_id, created_ms, now=None):
    """Odo 7 天内在这个会话里替某个项目说过话（前台招呼不算），对方在那之后这是第一句：他在接 Odo 的话，不是生客。
    11-25 赵磊隔了 14 个半小时回 OMS 的提问，超过 QUIET 12 小时，前台又招呼了一遍「找 Odo 办什么呀」，像 Odo 失忆了。"""
    since = int(now or time.time()) - REPLY_WINDOW
    last = store.db().execute("""SELECT sent_at FROM sends WHERE chat_id=? AND error IS NULL AND message_id IS NOT NULL
                                 AND sent_at>=? AND COALESCE(flow,'') NOT LIKE 'odo.frontdesk%' ORDER BY sent_at DESC LIMIT 1""",
                              (chat_id, since)).fetchone()
    if not last or last[0] * 1000 > created_ms:
        return False
    n = store.db().execute("""SELECT COUNT(*) FROM messages WHERE chat_id=? AND sender_type='user' AND message_id<>?
                              AND create_time>? AND create_time<?""", (chat_id, message_id, last[0] * 1000, created_ms)).fetchone()[0]
    return n == 0


_HELLO = re.compile(r"(hi|hello|hey|哈喽|嗨|你好|您好|在吗|在嘛|在么|在不在|在没|早上好|下午好|晚上好|早安|早|odo|@\S+)", re.I)
_VAGUE = re.compile(r"(想问个事|问个事|想问一下|问一下|请问|打扰一下|打扰了|有个事|有件事|那个|麻烦一下)")
_WHO_Q = re.compile(r"谁|哪位|[叫是](啥|什么)")   # 「你是谁」字少，也是一句要答的话
_PUNCT = re.compile(r"[\s!！~～。.,，、?？…呀啊哈呢吧嘛哦噢\-—]+")


def says_what_to_do(text):
    """第一句就说了要办什么（不只是「你好 / 在吗 / 想问个事」）。
    第一句就说了事的，前台再回「在的～找我什么事呀」，对方只好再说一遍。说了事的不招呼，留给代回直接办。
    第一句就问「你是谁」也留给代回：它会答完附上说明书，前台招呼了它就不再答（主人 12-01）。"""
    t = _PUNCT.sub("", _VAGUE.sub("", _HELLO.sub("", text or "")))
    return len(t) >= 4 or bool(_WHO_Q.search(t))


OFF_NIGHT_MARGIN = 30 * 60   # 23:00 深夜前这么久就不发下班提示了：说了「急的话说一声」，他一说就进深夜，没人接
_WEEKDAYS = "一二三四五六日"


def _day_phrase(t, nxt):
    """下个上班时间怎么说：同一天「9 点」，第二天「明早」，一周内「周一」，再远「12 月 8 号」"""
    days = (nxt.date() - t.date()).days
    if days == 0:
        return "9 点"
    if days == 1:
        return "明早"
    if days <= 6:
        return "周" + _WEEKDAYS[nxt.weekday()]
    return f"{nxt.month} 月 {nxt.day} 号"


_EN_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _day_phrase_en(t, nxt):
    days = (nxt.date() - t.date()).days
    if days == 0:
        return "at 9 am"
    if days == 1:
        return "tomorrow morning"
    if days <= 6:
        return "on " + _EN_DAYS[nxt.weekday()]
    return nxt.strftime("on %b ") + str(nxt.day)


def notice_text(created_ms, message_id, lang="zh"):
    """下班 / 午休提示说什么；按 message_id 在几种说法里挑一种（同一条重算还是同一句；下班那几种主人 12-28 收）。
    lang="en" 给说英文的同事，时间按北京时间说清"""
    from . import workhours
    t = datetime.datetime.fromtimestamp(created_ms / 1000, workhours.BJ)
    seed = zlib.crc32((message_id or "").encode())
    pick = seed % 2
    if lang == "en":
        if workhours.in_lunch(t):
            return "I'm on lunch break — back at 12:30 Beijing time and I'll get right on it. If it's urgent, just say so and I'll do it now."
        when = _day_phrase_en(t, workhours.next_work_start(t))
        return (f"I'm off work now — I'll start on this first thing {when} (Beijing time). "
                "If it's urgent, just say so and I'll do it now.")
    if workhours.in_lunch(t):
        return ("我在午休呀，12 点半回来就帮你弄～很急的话跟我说一声，我先加班帮你做",
                "午休中～不急的话 12 点半回来第一件就办；急的话说一声，我中午加班帮你弄")[pick]
    nxt = workhours.next_work_start(t)
    day = _day_phrase(t, nxt)
    if workhours.is_workday(t):
        opener = "还没到上班点呢" if (t.hour, t.minute) < workhours.WORK_START else "我下班啦"
    else:
        opener = "周末啦" if workhours.day_kind(t) == "周末" else "放假啦"
    texts = [f"{opener}，{day}上班第一件就帮你弄～很急的话跟我说一声，我加班帮你做",
             f"{opener}～不急的话{day}一上班就办；急的话说一声，我现在加班帮你弄"]
    if opener == "我下班啦":
        texts += [f"我先撤啦，这件排在{day}第一个～急的话喊我一声，我现在就弄",
                  f"收工啦，你这条我记着，{day}一来就办～等不了就说一声，我加班"]
    return texts[seed % len(texts)]


def hello_text(chat_id, created_ms, message_id):
    """聊过的人来打招呼怎么回（主人 12-28）；还没聊过的返回 None，照旧自我介绍 / 问是哪边的事"""
    from . import workhours
    if not store.db().execute("SELECT 1 FROM sends WHERE chat_id=? AND error IS NULL AND message_id IS NOT NULL LIMIT 1", (chat_id,)).fetchone():
        return None
    texts = ["在的～找我什么事呀", "在呢～说吧"]
    if datetime.datetime.fromtimestamp(created_ms / 1000, workhours.BJ).hour < 11:
        texts.append("早呀，今天先办哪件？")
    return texts[zlib.crc32((message_id or "").encode()) % len(texts)]


def should_notice(item, open_id, now=None, group_last_odo_ms=None):
    """要不要发下班 / 午休提示：返回 (要不要, 原因)。
    group_last_odo_ms：群里的才给，这条之前 Odo 在群里最后一次说话（和 grouppending 定几点回用同一个数）"""
    from . import groups, pending, reactions, workhours
    group = group_last_odo_ms is not None
    now = int(now or time.time())
    mid, cid = item["message_id"], item["chat_id"]
    created = int(item.get("create_time") or now * 1000)
    text = groups.plain(_text(item)) if group else _text(item)
    if text and reactions.is_pure_emotion(text):
        return False, "纯情绪"
    if text and workhours.JUST_ACK.match(text.strip()):
        return False, "只是应一声"   # 「好的」「收到」：应的是前面的话，没有要办的事，回「明早帮你弄」就对不上了
    last_odo = group_last_odo_ms if group else pending._last_odo_ms(store.db(), cid, open_id)
    _, why = workhours.reply_due(created, mid, [text], last_odo)   # 正聊着的接着聊，不发
    if why not in ("morning", "lunch"):
        return False, f"不是下班 / 午休（{why}）"
    t = datetime.datetime.fromtimestamp(created / 1000, workhours.BJ)
    night = t.replace(hour=workhours.NIGHT_START[0], minute=workhours.NIGHT_START[1], second=0, microsecond=0)
    if workhours.in_night(t) or (night - t).total_seconds() < OFF_NIGHT_MARGIN:
        return False, "深夜"
    if pending.takeover_owner(cid, now):
        return False, "私聊被接管"
    if store.db().execute("SELECT 1 FROM typing WHERE chat_id=? AND stopped_at IS NULL AND owner IS NOT NULL AND expires_at>? LIMIT 1",
                          (cid, now)).fetchone():
        return False, "代回已经在处理"
    if why == "lunch":
        since = t.replace(hour=workhours.LUNCH_START[0], minute=workhours.LUNCH_START[1], second=0, microsecond=0)
    else:
        since = workhours.last_off_start(t)
    told = store.db().execute("SELECT 1 FROM sends WHERE chat_id=? AND flow=? AND error IS NULL AND sent_at>=? LIMIT 1",
                              (cid, store.OFFHOURS_FLOW, int(since.timestamp()))).fetchone()
    if told:
        return False, "这个时段说过了"
    return True, ""


def off_hours_notice(item, open_id, now=None, group_last_odo_ms=None):
    """下班 / 午休来的正事，当场说一声几点办、急的话可以加班；返回做了什么（没发返回 None）"""
    ok, why = should_notice(item, open_id, now, group_last_odo_ms)
    if not ok:
        return None
    from .send import send_note
    text = notice_text(int(item.get("create_time") or int(now or time.time()) * 1000), item["message_id"],
                       people.lang(open_id, [_text(item)]) if open_id else "zh")
    send_note(item["chat_id"], text, flow=store.OFFHOURS_FLOW, reply_to=item["message_id"], mood="")
    return {"action": "offhours", "text": text}


BUSY_WAIT = 10 * 60        # 他说完等了这么久还没人接得上，才说一声
BUSY_QUIET = 3 * 3600      # 一个人这么久内只说一次（一次故障里模型可能好一下又停）
_ASKS = re.compile(r"[?？吗呢]|怎么|什么|为啥|多少|哪|谁|能不能|能否|可否|可不可以|是不是|有没有|帮|麻烦|请|辛苦|看下|看一下|告诉我|跟我说|给我|需要|查|核|重新|刷新|改|发我|发给|登记|催|"
                   r"(?<!不)急|尽快|马上|赶紧|(?<![a-z])(please|can|could|when|what|why|how|help|check)(?![a-z])", re.I)


def busy_text(lang="zh"):
    if lang == "en":
        return "I'm stuck on my end right now — I'll get back to you as soon as I'm up again. If it's really urgent, please ask a colleague to take a look first."
    return "我这边卡住了，恢复了马上回你～很急的话先找同事帮忙看下"


def _busy_ask(p, now):
    """这个人在等的那条：他在请 Odo 办事或问话、Codex 为它跑过但模型忙没跑成（75）、等满 BUSY_WAIT 秒。没有返回 None"""
    from . import reactions, runs, workhours
    c = store.db()
    for m in p.get("new") or []:
        text = (m.get("text") or "").strip()
        if not _ASKS.search(text) or reactions.is_pure_emotion(text) or workhours.JUST_ACK.match(text):
            continue
        row = c.execute("SELECT create_time FROM messages WHERE message_id=?", (m["message_id"],)).fetchone()
        if row and now - int(row["create_time"] or 0) // 1000 >= BUSY_WAIT:
            ids = [x["message_id"] for x in p["new"]]
            last = runs.db().execute(f"SELECT status FROM agent_runs WHERE message_id IN ({','.join('?' * len(ids))}) ORDER BY started_at DESC, id DESC LIMIT 1",
                                     ids).fetchone()
            return m["message_id"] if last and last["status"] == "busy" else None
    return None


def busy_notices(now=None):
    """模型停了（额度用完、一直满载），私聊来的正事接不上：前台替 Odo 回一句，不让人干等
    （模型停一小时，来问事的人就干等一小时、追问也没人吭声）。
    用的是下班提示那个 flow，所以不算回过，恢复了代回照样接这条。服务端每分钟看一次（pending.overdue_loop）。返回发给了哪几条"""
    from . import pending
    from .send import send_note
    if not enabled():
        return []
    now, done = int(now or time.time()), []
    for p in pending.pending(now=now):
        if p.get("reason") in ("reflect", "owner_followup", "owner") or p["due_ms"] > now * 1000:
            continue   # 主人本人另有「额度用完」的通知；下班、午休来的还没到该回的时候
        key = f"busy_notice:{p['chat_id']}"
        if now - int((store.get_meta(key) or {}).get("at") or 0) < BUSY_QUIET:
            continue
        mid = _busy_ask(p, now)
        if not mid:
            continue
        store.set_meta(key, {"at": now, "message_id": mid})   # 先记再发：发失败也不一分钟一次地重试
        try:
            send_note(p["chat_id"], busy_text(p.get("lang")), flow=store.OFFHOURS_FLOW, reply_to=mid, mood="")
        except Exception:
            log.exception("模型停了的提示没发出去 %s", mid)
            continue
        done.append(mid)
    return done


def should_greet(item, open_id, now=None):
    """返回 (要不要接待, 不接待的原因)"""
    from . import reactions
    now = int(now or time.time())
    mid, cid = item["message_id"], item["chat_id"]
    created = int(item.get("create_time") or now * 1000)
    text = _text(item)
    if text and reactions.is_pure_emotion(text):
        return False, "纯情绪"
    if store.db().execute("SELECT 1 FROM typing WHERE chat_id=? AND stopped_at IS NULL AND owner IS NOT NULL AND expires_at>? LIMIT 1",
                          (cid, now)).fetchone():
        return False, "代回已经在处理"   # 挂了 Typing 认领了，再招呼就成了两头回
    if reactions.answers_question(cid, mid, created, item.get("parent_id")):
        return False, "在回答 Odo 的提问"
    if _odo_spoke_recently(cid, created, now):
        return False, "对话进行中"
    from . import workhours
    _, why = workhours.reply_due(created, mid, [text])
    if why in ("morning", "night", "busy", "lunch"):   # 下班、深夜、在忙、午休：不招呼，到点由代回会话接；下班、午休的另有 off_hours_notice
        return False, f"现在不接（{why}），留给代回"
    if _replying_to_odo(cid, mid, created, now):
        return False, "在接 Odo 上一条的话"
    last = (store.get_meta(f"frontdesk:{open_id}") or {}).get("at") or 0
    if now - last < QUIET:
        return False, "刚接待过"
    return True, ""


def who_phrase(pf):
    """给本人看的一句「您是谁」：系统里的角色优先，其次 Odo 替哪个项目找过他"""
    known = [s for s in pf.get("systems") or [] if s.get("known")]
    route = pf.get("route")
    s = next((x for x in known if x["system"] == route), known[0] if known else None)
    if s:
        region = f"（{'、'.join(s['regions'])}）" if s.get("regions") else ""
        return f"{s['label']} 的{s.get('role_label') or '用户'}{region}", s["system"], s["label"]
    c = next((x for x in pf.get("contacted") or [] if x["project"] == route), None)
    if c:
        return f"之前替 {c['label']} 找过你", c["project"], c["label"]
    return None, route, route


def handle(item, open_id, now=None):
    """接待一条私聊；返回做了什么（测试用）"""
    told = off_hours_notice(item, open_id, now)
    if told:
        return told
    ok, why = should_greet(item, open_id, now)
    if not ok:
        return {"action": "skip", "reason": why}
    pf = people.identify(open_id)
    tier, cid = pf["tier"], item["chat_id"]
    now = int(now or time.time())
    if tier == "owner":
        return {"action": "skip", "reason": "主人"}
    store.set_meta(f"frontdesk:{open_id}", {"at": now, "tier": tier})
    if tier == "pinned":
        store.set_meta(f"route:{cid}", {"system": pf["route"], "by": "pinned", "at": now, "open_id": open_id})
        return {"action": "route", "system": pf["route"]}
    from .identity import HELLO, HELLO_EN
    from .send import send_note
    en = people.lang(open_id, [_text(item)], pf) == "en"
    phrase, system, label = who_phrase(pf) if tier == "guessed" else (None, None, None)
    if says_what_to_do(_text(item)):   # 说了要办的事：不招呼，代回直接接（还是告诉主人来了谁）
        notify_owner(pf, _text(item), ("推测：" + (pf.get("function") or phrase or "")) if phrase else "不认识")
        return {"action": "pass", "system": system}
    known = None if en else hello_text(cid, int(item.get("create_time") or now * 1000), item["message_id"])
    if phrase:
        if en:
            text = "Hi! What can I help you with?"
        else:
            text = f"在的～还是 {label} 那边的事不～直接说就好" if phrase.startswith("之前") else known or "在的～找我什么事呀"
        send_note(cid, text, flow=FLOW, footnote=identity(), identity=identity(), reply_to=item["message_id"], mood="")
        notify_owner(pf, _text(item), "推测：" + (pf.get("function") or phrase))
        return {"action": "greet", "system": system}
    send_note(cid, HELLO_EN if en else known or HELLO, flow=FLOW,
              identity=identity(), reply_to=item["message_id"], mood="")
    notify_owner(pf, _text(item), "不认识")
    return {"action": "greet"}


def _owner_text(pf, text, what, picked=None):
    quote = f"\n> {text[:200]}" if text else ""
    tail = f"\n选了「**{picked}**」" if picked else ""
    return f"**{pf.get('name') or pf['open_id']}**（{what}）私聊了 Odo：{quote}{tail}"


def notify_owner(pf, text, what):
    """推测 / 不认识的人私聊了 Odo，告诉主人一声（他或 Claude Code 接手回业务问题）；返回这条通知的 message_id"""
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        return None
    from .send import send_note
    try:
        return send_note(chat, _owner_text(pf, text, what), flow=NOTIFY_FLOW, mood="").get("message_id")
    except Exception:
        log.exception("前台通知主人失败")
        return None


def on_choice(message_id):
    """choices._after_chosen 调：前台卡片选完了，记进档案；选了某个系统就记下这个会话的去向，并告诉主人"""
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c.get("flow") != FLOW or c.get("status") != "chosen":
        return None
    ctx = store.get_meta(f"frontdesk_card:{message_id}") or {}
    open_id = c.get("operator") or ctx.get("open_id")
    value = c.get("value") or {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {}
    route = value.get("route") or "other"
    pf = people.record_choice(open_id, route)
    if route != "other":
        store.set_meta(f"route:{c['chat_id']}", {"system": route, "by": "choice", "at": int(time.time()), "open_id": open_id})
    if ctx.get("note"):  # 改主人收到的那条通知，不再多发一条
        from .send import edit_note
        try:
            edit_note(ctx["note"], _owner_text(pf, ctx.get("text") or "", ctx.get("what") or "推测", c.get("label")), flow=NOTIFY_FLOW, mood="")
        except Exception:
            log.exception("前台更新主人通知失败")
    return pf
