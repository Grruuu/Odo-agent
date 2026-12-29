"""待回的私聊（主人 11-24：代回改由本机 Codex 来做）。

服务端上的会话库最全，所以「哪些私聊在等 Odo 回」在这里算：本机的 codex-reply 进程每 5 秒
`python3 -m odo pending`（经 /hub/cli 转到服务端执行）拿一次，再挑出来交给 Codex。

算待回的私聊：
  - 单聊里最后一条是对方发的，发出 SETTLE 秒以上（人常常连发几条，等他说完）、不超过 window；
  - 那条之后 Odo 没发过任何东西，也没有别的会话挂着 Typing 认领；
  - 不是纯情绪（「哈哈谢谢」表情就是回复）；主人本人直接说的也接（owner），回 Claude 会话发的那条除外
    （引用了那条，或没引用、只回了「好」「可以」；没引用又说了别的事，照样归 Codex，主人 12-22）；
  - 分两层（reason）：CRM 的人和 Odo 替 CRM 找过的人按 CRM 代回（crm / answers / ongoing）；
    其他人（还没归到哪个系统的）也是同一个 Odo、同样的权限（general，主人 12-02 去掉「助理 / 通用接待」层）。第一句由前台（frontdesk.py）招呼，之后的话才到这里。

兜底（overdue_loop，只在服务端上开，ODO_OVERDUE_MIN 配了才跑）：待回超过 N 分钟还没人认领，
多半是 Mac 睡了或 Codex 挂了，私聊告诉主人一声，每条只说一次。
"""
import datetime
import json
import logging
import os
import re
import time

from . import store

SETTLE = 20
WINDOW = 3 * 3600
CONTEXT = 16
GROUP_TALK = 2 * 24 * 3600   # 他最近在群里跟 Odo 说过的：往回看两天
GROUP_TALK_MAX = 5           # 最多带他的几条（每条带上 Odo 的答复）
UNQUOTED_REPLY_MS = 30 * 60 * 1000  # 主人不引用、直接回复盘类提醒：30 分钟内算回它
# 没引用、只有这几个字：在应 Odo 上一条。多一点别的内容就当他在说新的事
_ACK_RX = re.compile(r"(?:好|可以|行|对|是|嗯|的|了|吧|呀|哦|啦|哈|ok|okay|收到|知道|明白|没问题|不用|先不用|点|点完|已点击|已授权|已确认|确认|同意|通过|放行|派|加|收|"
                     r"谢谢|感谢|辛苦|odo|\[(?!图片|文件|语音|视频|合并转发)[^\]]{1,12}\]|\d{1,2}|[\s，,。.！!～~、/])+", re.I)
log = logging.getLogger("odo")
_BJ = datetime.timezone(datetime.timedelta(hours=8))


def _bj(ms):
    return datetime.datetime.fromtimestamp((ms or 0) / 1000, _BJ).strftime("%m-%d %H:%M:%S")


def _text(msg_type, content):
    from .userauth import _text as t
    if msg_type in ("text", "post", "interactive", "folder", "merge_forward"):
        return (t(msg_type, content) or "").strip() or f"[{msg_type}]"
    return {"image": "[图片]", "file": "[文件]", "audio": "[语音]", "media": "[视频]", "sticker": "[表情包]"}.get(msg_type, f"[{msg_type}]")


def _said(msg_type, content):
    """只要他自己说的话：转来的聊天是别人说的，不拿来判断他用什么语言、急不急，也不让它碰上群里的关键词"""
    return "[合并转发]" if msg_type == "merge_forward" else _text(msg_type, content)


# 前台的下班 / 午休提示不算 Odo 在跟他聊：不然它比对方那条晚发，会被算成「正聊着」半夜就叫代回（主人 12-01）
_NOT_OFFHOURS = "message_id NOT IN (SELECT message_id FROM sends WHERE flow=? AND message_id IS NOT NULL)"


def _offhours_notice(c, chat_id, before_ms, since_ms):
    """对方这条之前、since_ms 之后，前台发过的下班 / 午休提示（最近一条）；之后 Odo 又真说过话就不算在回它"""
    n = c.execute("""SELECT message_id, sent_at, reply_to FROM sends WHERE chat_id=? AND flow=? AND error IS NULL AND message_id IS NOT NULL
                     AND sent_at*1000<? AND sent_at*1000>=? ORDER BY sent_at DESC LIMIT 1""",
                  (chat_id, store.OFFHOURS_FLOW, before_ms, since_ms)).fetchone()
    if not n:
        return None
    later = c.execute("""SELECT 1 FROM sends WHERE chat_id=? AND error IS NULL AND message_id IS NOT NULL AND COALESCE(flow,'')<>?
                         AND sent_at>? AND sent_at*1000<? LIMIT 1""", (chat_id, store.OFFHOURS_FLOW, n["sent_at"], before_ms)).fetchone()
    return None if later else n


def _last_odo_ms(c, chat_id, peer):
    """Odo 在这个会话里最后一次说话的时间（毫秒）：发送记录比同步到的消息及时，两边取大。
    排着晚点发的回复（later.py）算作排队那一刻已经接住了；前台的下班 / 午休提示不算"""
    a = c.execute("""SELECT MAX(sent_at) FROM sends WHERE (chat_id=? OR receive_id=? OR receive_id=?) AND error IS NULL
                     AND message_id IS NOT NULL AND COALESCE(flow,'')<>?""", (chat_id, chat_id, peer or "-", store.OFFHOURS_FLOW)).fetchone()[0]
    b = c.execute(f"SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='app' AND COALESCE(deleted,0)=0 AND {_NOT_OFFHOURS}",
                  (chat_id, store.OFFHOURS_FLOW)).fetchone()[0]
    q = c.execute("SELECT MAX(created_at) FROM deferred_sends WHERE status IN ('queued','sending','review') AND (chat_id=? OR to_id=?)",
                  (chat_id, peer or "-")).fetchone()[0]
    return max(int(a or 0) * 1000, int(b or 0), int(q or 0) * 1000)


def _talked_elsewhere_ms(c, chat_id, peer, t_ms):
    """这条之前半小时（workhours.TALKING）内，Odo 在别的会话（群里）跟他本人说过话的最后一次（毫秒）：@ 了他、回了他的消息，或他刚点过 Odo 的卡片。
    刚在群里点完卡片，转头私聊接着说，不该撞上「在忙」被排到半小时后——在对方那是刚说完就没人理"""
    from . import workhours
    if not peer:
        return 0
    lo, hi = t_ms // 1000 - workhours.TALKING, t_ms // 1000
    a = c.execute("""SELECT MAX(s.sent_at) FROM sends s JOIN chats ch ON ch.chat_id=s.chat_id AND ch.chat_mode='group'
                     LEFT JOIN messages m ON m.message_id=s.reply_to
                     WHERE s.sent_at BETWEEN ? AND ? AND s.chat_id<>? AND s.error IS NULL AND s.message_id IS NOT NULL
                     AND COALESCE(s.msg_type,'')<>'recall' AND COALESCE(s.flow,'')<>? AND (instr(s.content, ?)>0 OR m.sender_id=?)""",
                  (lo, hi, chat_id, store.OFFHOURS_FLOW, peer, peer)).fetchone()[0]
    b = c.execute("SELECT MAX(chosen_at) FROM choice_cards WHERE operator=? AND chosen_at BETWEEN ? AND ?", (peer, lo, hi)).fetchone()[0]
    return max(int(a or 0), int(b or 0)) * 1000


def _group_talk(c, peer, t_ms, limit=GROUP_TALK_MAX):
    """这条私聊之前，他最近在群里跟 Odo 说过的话（@Odo、回 Odo 的、Odo 回过的）和 Odo 的答复，旧的在前。
    在群里提了件事、半小时后私聊问「什么时候可以弄好」：提示里只有私聊记录的话，Odo 会照私聊里三天前那件答。
    只带他自己和 Odo 的话，群里别人说的不带"""
    if not peer:
        return []
    bot = (store.get_meta("bot") or {}).get("open_id")
    rows = c.execute("""SELECT m.*, ch.name AS chat_name FROM messages m JOIN chats ch ON ch.chat_id=m.chat_id AND ch.chat_mode='group'
                        WHERE m.sender_id=? AND m.sender_type='user' AND COALESCE(m.deleted,0)=0 AND m.create_time>=? AND m.create_time<=?
                        ORDER BY m.create_time DESC LIMIT 60""", (peer, t_ms - GROUP_TALK * 1000, t_ms)).fetchall()
    out, seen, n = [], set(), 0
    for m in rows:
        if n >= limit:
            break
        replies = c.execute("""SELECT * FROM messages WHERE chat_id=? AND parent_id=? AND sender_type='app' AND COALESCE(deleted,0)=0
                               AND create_time>=? ORDER BY create_time DESC LIMIT 3""",
                            (m["chat_id"], m["message_id"], m["create_time"])).fetchall()
        to_odo = bool(bot and bot in (m["mentions"] or "")) or bool(m["parent_id"] and c.execute(
            "SELECT 1 FROM messages WHERE message_id=? AND sender_type='app'", (m["parent_id"],)).fetchone())
        if not replies and not to_odo:
            continue
        n += 1
        for r in [m, *replies]:
            if r["message_id"] in seen:
                continue
            seen.add(r["message_id"])
            out.append({"ms": int(r["create_time"] or 0), "at": _bj(r["create_time"]), "chat_id": m["chat_id"], "chat": m["chat_name"] or m["chat_id"],
                        "who": "Odo" if r["sender_type"] == "app" else "对方", "message_id": r["message_id"],
                        "text": _text(r["msg_type"], r["content"])})
    return sorted(out, key=lambda x: x["ms"])


def _claude_took(c, r, mid):
    """Claude 会话这次发送是不是冲着主人那条来的：引用着回，或认领过（挂过 Typing）"""
    return r["reply_to"] == mid or bool(c.execute("SELECT 1 FROM typing WHERE message_id=? AND owner=? LIMIT 1", (mid, r["owner"])).fetchone())


def _answered(c, chat_id, peer, last, until=None):
    """对方最后一条（last）之后 Odo 说过的话里，有没有看到了这条再说的（store.aware_of）；排着晚点发的也算接住了。
    主人的单聊里，开发会话常发预览卡、密码卡给他，发的时候没看他说了什么：只有引用着回、认领过的才算
    （他转来一个问题，几分钟后另一个会话发了张卡，按时间差就算回过了）。
    until（秒）：只看这之前说的（回放用）"""
    from . import people
    is_owner = bool(peer and peer == people.owner_open_id())
    t_ms = int(last["create_time"] or 0)
    t = t_ms // 1000
    end = int(until) if until else 2 ** 40
    mid = last["message_id"]
    seen = set()
    for r in c.execute("""SELECT message_id, sent_at, owner, reply_to, flow, run_id FROM sends
                          WHERE (chat_id=? OR receive_id=? OR receive_id=?) AND error IS NULL AND message_id IS NOT NULL
                          AND COALESCE(msg_type,'')<>'recall' AND sent_at*1000 > ? AND sent_at <= ?""",
                       (chat_id, chat_id, peer or "-", t_ms, end)).fetchall():   # 撤回不是说话（对方反问一句，之后撤了原问话，不能算回过，不然他这句就没人接了）
        seen.add(r["message_id"])
        if is_owner and r["owner"] and r["owner"] != "codex" and not _claude_took(c, r, mid):
            continue
        if store.aware_of(r["sent_at"], r["owner"], r["reply_to"], r["flow"], mid, t, r["run_id"], chat_id):
            return True
    # 会话库里有、发送记录里没有的 Odo 消息（本机直发等）：只按时间差算
    for r in c.execute("""SELECT message_id, create_time FROM messages WHERE chat_id=? AND sender_type='app'
                          AND COALESCE(deleted,0)=0 AND create_time > ? AND create_time <= ?""", (chat_id, t_ms, end * 1000)).fetchall():
        if r["message_id"] not in seen and int(r["create_time"] or 0) // 1000 - t >= store.AWARE_GAP:
            return True
    q = c.execute("""SELECT run_id FROM deferred_sends WHERE status IN ('queued','sending','review','sent') AND (chat_id=? OR to_id=?)
                     AND created_at > ? AND created_at <= ?""" if until else
                  "SELECT run_id FROM deferred_sends WHERE status IN ('queued','sending','review') AND (chat_id=? OR to_id=?) AND created_at > ? AND created_at <= ?",
                  (chat_id, peer or "-", t, end)).fetchall()
    return any(not store.run_unaware(r["run_id"], t, chat_id) for r in q)  # 那条来之前就开跑的、为别人开的那轮排的，也不算接住了


def _blind_covered(c, chat_id, peer, m):
    """Odo 在这条之后说过话，但都是这条来之前就开跑的、或为别人开的那几轮说的"""
    t = int(m["create_time"] or 0)
    return any(store.run_unaware(r["run_id"], t // 1000, chat_id) for r in c.execute(
        """SELECT run_id FROM sends WHERE (chat_id=? OR receive_id=?) AND error IS NULL AND message_id IS NOT NULL AND sent_at*1000>?""",
        (chat_id, peer or "-", t)).fetchall())


def _missed_before(c, chat_id, peer, last, now_ms, window=WINDOW, limit=8):
    """last 之前紧挨着、上一轮跑着时进来没人看到的几条（11-30）：中间隔了 Odo 说别的事，光按「Odo 上次说话之后」会漏掉它们。
    往回看到第一条有人认领过、或 Odo 看到了再回过的为止；纯情绪的跳过。新的在前"""
    from . import people, reactions
    is_owner = bool(peer and peer == people.owner_open_id())
    out = []
    for m in c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type='user' AND create_time<? AND create_time>=?
                          ORDER BY create_time DESC LIMIT ?""", (chat_id, last["create_time"], now_ms - window * 1000, limit)).fetchall():
        if reactions.is_pure_emotion(_text(m["msg_type"], m["content"])):
            continue
        if is_owner and _replied_claude(c, m):  # 回 Claude 会话的，不当漏接的捎给 Codex
            continue
        if _claimed_ever(m["message_id"]) or reactions.answered_by_emoji(m["message_id"]) or _answered(c, chat_id, peer, m):
            break
        out.append(m)
    return out


def _odo_before_ms(c, chat_id, peer, t_ms):
    """对方这条之前 Odo 最后一次说话（毫秒）：从那之后对方发的都算「新消息」交给代回"""
    a = c.execute("""SELECT MAX(sent_at) FROM sends WHERE (chat_id=? OR receive_id=? OR receive_id=?) AND error IS NULL
                     AND message_id IS NOT NULL AND sent_at*1000 < ? AND COALESCE(flow,'')<>?""",
                  (chat_id, chat_id, peer or "-", t_ms, store.OFFHOURS_FLOW)).fetchone()[0]
    b = c.execute(f"""SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='app' AND COALESCE(deleted,0)=0
                     AND create_time < ? AND {_NOT_OFFHOURS}""", (chat_id, t_ms, store.OFFHOURS_FLOW)).fetchone()[0]
    return max(int(a or 0) * 1000, int(b or 0))


def _claimed(c, chat_id, now):
    r = c.execute("""SELECT owner FROM typing WHERE chat_id=? AND stopped_at IS NULL AND owner IS NOT NULL AND expires_at>?
                     LIMIT 1""", (chat_id, now)).fetchone()
    return r[0] if r else None


def _real_odo_sends(c, chat_id, since):
    """Odo 真在跟他办事的发送：前台的招呼和给主人的通知不算（不然前台招呼了不认识的人，
    他接着随口问一句，会被当成对话进行中交给 Codex）"""
    return c.execute("""SELECT message_id, asks, sent_at, flow FROM sends WHERE chat_id=? AND error IS NULL AND message_id IS NOT NULL
                        AND sent_at>=? AND COALESCE(flow,'') NOT LIKE 'odo.frontdesk%' ORDER BY sent_at DESC""",
                     (chat_id, since)).fetchall()


def reflect_job(flow):
    """复盘类发送的 flow → 定时任务名：odo.reflect.<任务>（回话 odo.reflect.<任务>.reply）；
    老的 odo.reflect / odo.reflect_reply 归 daily-reflect"""
    if not flow or not flow.startswith("odo.reflect"):
        return None
    rest = flow[len("odo.reflect"):]
    if rest.startswith("."):
        job = rest[1:].split(".")[0]
        if job and job != "reply":
            return job
    return "daily-reflect"


def _replied_odo_msg(c, last):
    """主人这条在回 Odo 的哪一条：引用了就是引用的那条；没引用、直接回的，看他这条之前 Odo 发的上一条，30 分钟内才算
    （11-25 主人对「要开发 #1」直接回「派」没接上）。中间夹了别的会话发给他的消息，上一条就是那条，按那条的发送者算。
    引用的是他自己的话（先发截图、再回在截图下「看看这个单」）不算引用 Odo，照没引用算（主人 12-08：发单据截图没人接）"""
    pid = last["parent_id"]
    if pid:
        own = c.execute("SELECT 1 FROM messages WHERE message_id=? AND sender_type='user' LIMIT 1", (pid,)).fetchone()
        if not own:
            return pid
    prev = c.execute("""SELECT message_id, create_time FROM messages WHERE chat_id=? AND sender_type='app' AND COALESCE(deleted,0)=0
                        AND create_time<? ORDER BY create_time DESC LIMIT 1""", (last["chat_id"], last["create_time"])).fetchone()
    if not prev or int(last["create_time"] or 0) - int(prev["create_time"] or 0) > UNQUOTED_REPLY_MS:
        return None
    return prev["message_id"]


def _reflect_reply(c, last):
    """主人引用了 Odo 复盘类定时任务（每日复盘、运营复盘、周报、早报预览……）发的那条回的话：「1 3 去说」「2 不用」——
    这种归 Codex 办，接回那个任务的对话（主人 11-24：Odo 要有自己的发散思考；先发主人，他点头的再由 Odo 去说）。
    返回任务名；不是回复盘的返回 None"""
    pid = _replied_odo_msg(c, last)
    if not pid:
        return None
    r = c.execute("SELECT flow FROM sends WHERE message_id=? AND flow LIKE 'odo.reflect%' LIMIT 1", (pid,)).fetchone()
    return reflect_job(r["flow"]) if r else None


def _replied_claude(c, last):
    """主人这条在回 Claude 会话以 Odo 发的那条（sends.owner 是 Claude 会话）：归那个会话，Codex 不接。
    没引用的只认「好」「可以」、表情包这种应一声的；说了别的事就是新的一件，归 Codex——
    开发会话刚发完预览卡，几分钟后他转来一张截图问「看看什么情况」，不能算成回那张卡，不然没人接。"""
    pid = _replied_odo_msg(c, last)
    if not pid:
        return False
    if pid != last["parent_id"] and last["msg_type"] != "sticker" and not _ACK_RX.fullmatch(_text(last["msg_type"], last["content"]).strip()):
        return False
    r = c.execute("SELECT owner FROM sends WHERE message_id=? LIMIT 1", (pid,)).fetchone()
    return bool(r and r["owner"] and r["owner"] != "codex")


def _after_claude(c, last):
    """主人没引用、说了别的事，但上一条是 Claude 会话发的：告诉 Codex 那条不是它发的，免得把话接错"""
    pid = None if last["parent_id"] else _replied_odo_msg(c, last)
    r = pid and c.execute("SELECT sent_at, flow, msg_type, content, owner FROM sends WHERE message_id=? LIMIT 1", (pid,)).fetchone()
    if not r or not r["owner"] or r["owner"] == "codex":
        return None
    return {"message_id": pid, "flow": r["flow"], "at": _bj(int(r["sent_at"] or 0) * 1000), "text": _text(r["msg_type"], r["content"])[:300]}


def _sender_run(run_id):
    """这条是哪一轮发的、那一轮在哪段对话里（agent_runs）、那段对话现在多长：主人回它时按这个接回去（codexreply.owner_thread）。
    按发送时间猜是哪段对话的话，几轮同时在跑就会猜错，接进别人的那段。
    系统提醒没有运行编号；新开的对话那轮没跑完，还没有对话编号：都给空的，另开一条"""
    if not run_id:
        return {"run_id": None, "thread": None, "ctx": None}
    from . import runs
    r = runs.db().execute("SELECT executor_thread FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    thread = (r and r["executor_thread"]) or None
    n = thread and runs.db().execute("""SELECT ctx_tokens FROM agent_runs WHERE executor_thread=? AND ctx_tokens>0
                                        ORDER BY started_at DESC LIMIT 1""", (thread,)).fetchone()
    return {"run_id": run_id, "thread": thread, "ctx": n["ctx_tokens"] if n else None}


def _owner_followup(c, last):
    """主人在回 Codex 发给他的那条（汇报、请示、转告……，不是复盘）：也归 Codex 接着办。
    Codex 报了一件对不上的事，主人回「以那张表为准，你找她确认」：他本人的单聊只接回复盘的话，这条就没人接。
    认 Codex 发的（sends.owner='codex'），也认系统自己发的提醒（owner 为空：服务端上的兜底、复核提醒，CRM 后端的通知）——
    兜底报「某群 20 分钟没人回」，主人回「不用管，这个群今天接管给 claude」，也要有会话接。
    回 Claude 会话发的通知、测试，还是那个 Claude 会话自己看。
    返回被回的那条 {message_id, flow, sent_at, text, system, run_id, thread, ctx}，不是就 None"""
    pid = _replied_odo_msg(c, last)
    if not pid:
        return None
    r = c.execute("""SELECT message_id, flow, sent_at, msg_type, content, owner, run_id FROM sends WHERE message_id=?
                     AND (owner='codex' OR COALESCE(owner,'')='') LIMIT 1""", (pid,)).fetchone()
    if not r:
        return None
    return {"message_id": r["message_id"], "flow": r["flow"], "sent_at": int(r["sent_at"] or 0),
            "at": _bj(int(r["sent_at"] or 0) * 1000), "text": _text(r["msg_type"], r["content"])[:1500],
            "system": not r["owner"], **_sender_run(r["run_id"])}


TALKING_SYSTEM_S = 2 * 3600  # Odo 替另一个系统找过他之后，这么久以内他说的话都当在接那件事


def _talking_system(chat_id, last, now, route, quote_only=False):
    """他平时归 route，但这会儿在跟 Odo 聊另一个系统的事：返回 (answers / ongoing, 那个系统)，不是就 None。

    例：小禾的档案归 OMS，Odo 替 CRM 找她办一件事，她一回不能被当成 OMS 的事——
    那样读的是 OMS 手册、没读 CRM 的，会连着问错（主人 12-01）。
    - 引用了 Odo 替某个系统发的那条：按那条；
    - 没引用：看 Odo 最近一条带系统的话是替谁说的（<前缀>.reply 也算，Odo 换回 route 说话就跟着换回去），
      12 小时内得真替那个系统主动找过他，而且他在答那条提问、或离那条不到 2 小时；
    - quote_only：他自己在前台卡片上选过去向，只有引用才换。"""
    from . import frontdesk, reactions, systems
    if last["chat_id"] != chat_id:  # 群里的话（grouppending 拿他的私聊来认系统）：不看私聊正聊什么
        return None
    c = store.db()
    if last["parent_id"]:
        r = c.execute("SELECT flow FROM sends WHERE message_id=? AND error IS NULL LIMIT 1", (last["parent_id"],)).fetchone()
        k = systems.by_flow(r["flow"]) if r else None
        if k:
            return ("ongoing", k) if k != route else None
    if quote_only:
        return None
    rows = _real_odo_sends(c, chat_id, now - frontdesk.QUIET)
    cur = next((r for r in rows if systems.by_flow(r["flow"])), None)
    k = systems.by_flow(cur["flow"]) if cur else None
    if not k or k == route or not any(systems.by_flow(r["flow"]) == k and systems.is_business_flow(r["flow"]) for r in rows):
        return None
    if cur is rows[0] and reactions.answers_question(chat_id, last["message_id"], int(last["create_time"] or 0), last["parent_id"]):
        return "answers", k
    t = int(last["create_time"] or 0) // 1000 or now
    return ("ongoing", k) if t - int(cur["sent_at"] or 0) <= TALKING_SYSTEM_S else None


def _scope(chat_id, peer, last, now):
    """返回 (该接的理由, 档案, 系统)。

    crm / oms / …（系统 key）：去向是这个系统的人，按那个系统的手册办；
      但他正在接 Odo 替另一个系统找他的事时，按另一个系统（_talking_system）；
    answers / ongoing：Odo 最近替某个系统主动找过他（在答 Odo 的提问 / 还在聊），系统按 flow 前缀认（odo/systems.json）；
    general：去向不是任何系统、Odo 也没替哪个系统找过他的人。还是同一个 Odo、同样的权限，按通用手册办，
      事情牵涉哪个系统就读哪个系统的手册（主人 12-02 去掉「助理 / 通用接待」层：
      接待层发不了确认卡，只能转给在办会话，对方要多等十几分钟）。
    11-25 起不止 CRM。"""
    from . import frontdesk, people, reactions, systems
    pf = people.profile(peer) or {}
    picked = store.get_meta(f"route:{chat_id}") or {}
    route = picked.get("system") or pf.get("route")
    if route and systems.get(route):
        other = _talking_system(chat_id, last, now, route, picked.get("by") == "choice")
        if other:
            return other[0], pf, other[1]
        return route, pf, route
    # Odo 替哪个系统主动找过他（催审批、问进度……；<前缀>.reply 只是回话，不算主动找）
    business = [r for r in _real_odo_sends(store.db(), chat_id, now - frontdesk.QUIET) if systems.is_business_flow(r["flow"])]
    if business:
        sysk = systems.by_flow(business[0]["flow"])  # 最近一次替哪个系统找的
        if reactions.answers_question(chat_id, last["message_id"], int(last["create_time"] or 0), last["parent_id"]):
            return "answers", pf, sysk
        return "ongoing", pf, sysk
    return "general", pf, None


# 12-09 删掉的两种临时接管：Claude 会话直接找人后自动占住私聊（claude-auto）、开发需求暂停回复（dev）。
# 发版那一刻库里还没到期的旧记录不再算接管，Codex 照常回。
RETIRED_TAKEOVERS = ("claude-auto", "dev")


def takeover_owner(chat_id, now=None):
    """这个私聊现在归谁接管：odo takeover set 记在 meta，过期自动还给 Codex"""
    t = store.get_meta(f"takeover:{chat_id}") or {}
    if t.get("owner") in RETIRED_TAKEOVERS:
        return None
    if t.get("owner") and int(t.get("until") or 0) > int(now or time.time()):
        return t["owner"]
    return None


def takeovers(now=None):
    now = int(now or time.time())
    out = []
    for (k,) in store.db().execute("SELECT key FROM meta WHERE key LIKE 'takeover:%'").fetchall():
        cid = k.split(":", 1)[1]
        t = store.get_meta(k) or {}
        if takeover_owner(cid, now):
            out.append(dict(t, chat_id=cid))
    return out


def pending(now=None, window=WINDOW, settle=SETTLE, context=CONTEXT, include_owner=False, takeover=None):
    """takeover：不给就是 Codex 的待回（被接管的私聊不算）；给了会话名（claude）就只列它接管的私聊"""
    from . import agentroster, delaynote, later, people, reactions
    from . import workhours
    now = int(now or time.time())
    now_ms = now * 1000
    owner = people.owner_open_id()
    # 下班后来的留到早上回（主人 11-24）：这类消息窗口往回看到上一次下班，周一早上也看得到周五下班之后的；
    # 上班时间来的照旧只看 window 内
    off_floor_ms = int(workhours.last_off_start(datetime.datetime.fromtimestamp(now, _BJ)).timestamp() * 1000)
    c = store.db()
    out = []
    for ch in c.execute("SELECT chat_id, peer_open_id FROM chats WHERE chat_mode='p2p'").fetchall():
        cid, peer = ch["chat_id"], ch["peer_open_id"]
        if takeover_owner(cid, now) != takeover:
            continue
        # 对方最后一条（不是整个会话最后一条：Odo 之后说的话要看到了它才算回了，见 _answered）
        last = c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type='user'
                            ORDER BY create_time DESC LIMIT 1""", (cid,)).fetchone()
        if not last:
            continue
        t = int(last["create_time"] or 0)
        if t > now_ms - settle * 1000:
            continue
        if t < now_ms - window * 1000 and (t < off_floor_ms or workhours.in_work_hours(datetime.datetime.fromtimestamp(t / 1000, _BJ))):
            continue
        peer = peer or last["sender_id"]
        is_owner = bool(owner and peer == owner)
        reflect = _reflect_reply(c, last) if is_owner else None
        followup = _owner_followup(c, last) if is_owner and not reflect else None
        if is_owner and not reflect and not followup and _replied_claude(c, last):
            continue  # 他在回 Claude 会话发的通知、测试：那个会话自己看
        answered = _answered(c, cid, peer, last)
        text = _text(last["msg_type"], last["content"])
        if answered or reactions.is_pure_emotion(text) or reactions.answered_by_emoji(last["message_id"]):
            if answered or is_owner:
                continue
            # 最后一条是「谢谢」这种不用回的，但它前面可能有一条上一轮没看到的正事
            missed = [m for m in _missed_before(c, cid, peer, last, now_ms, window) if _blind_covered(c, cid, peer, m)]
            if not missed:
                # 下班提示后他回了句「好的」：提示前那件正事还没办，到点照样接（主人 12-01）
                n = _offhours_notice(c, cid, t, min(off_floor_ms, t - window * 1000))
                req = n and n["reply_to"] and c.execute("SELECT * FROM messages WHERE message_id=? AND COALESCE(deleted,0)=0",
                                                        (n["reply_to"],)).fetchone()
                if not req or _answered(c, cid, peer, req):
                    continue
                missed = [req]
            last = missed[0]
            t = int(last["create_time"] or 0)
            text = _text(last["msg_type"], last["content"])
        missed_ids = {m["message_id"] for m in _missed_before(c, cid, peer, last, now_ms, window)}
        last_odo_ms = _last_odo_ms(c, cid, peer)   # Odo 最后一次说话（判断是不是正聊着）
        odo_ms = _odo_before_ms(c, cid, peer, t)   # 对方这条之前 Odo 最后一次说话：之后对方发的都是新消息
        if _blind_covered(c, cid, peer, last):     # 上一轮跑着时进来的：上一轮已经答了的那几条不再当新消息给
            prev = next((m for m in c.execute("""SELECT * FROM messages WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type='user'
                                                 AND create_time<? ORDER BY create_time DESC LIMIT 8""", (cid, t)).fetchall()
                         if m["message_id"] not in missed_ids and _answered(c, cid, peer, m)), None)
            if prev:
                odo_ms = max(odo_ms, int(prev["create_time"] or 0))
        who = _claimed(c, cid, now)
        if who:
            continue
        if reflect:
            reason, pf, sysk = "reflect", people.profile(peer) or {}, None
        elif followup:
            from . import systems
            reason, pf, sysk = "owner_followup", people.profile(peer) or {}, systems.by_flow(followup["flow"] or "")
        elif is_owner:  # 主人直接跟 Odo 说的话一律接（隔了一阵再说一件事也要有人接）
            reason, pf, sysk = "owner", people.profile(peer) or {}, None
        else:
            reason, pf, sysk = _scope(cid, peer, last, now)
        if not reason and not (include_owner and peer == owner):
            continue
        rows = c.execute("""SELECT message_id, create_time, sender_type, msg_type, content, parent_id, root_id, thread_id FROM messages
                            WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type IN ('user','app')
                            ORDER BY create_time DESC LIMIT ?""", (cid, context)).fetchall()[::-1]
        u = store.user(peer) if peer else None
        new_texts = [_said(r["msg_type"], r["content"]) for r in rows
                     if r["sender_type"] == "user" and (int(r["create_time"] or 0) > odo_ms or r["message_id"] in missed_ids)]
        new_msgs = [(r["message_id"], r["msg_type"], _text(r["msg_type"], r["content"])) for r in rows
                    if r["sender_type"] == "user" and (int(r["create_time"] or 0) > odo_ms or r["message_id"] in missed_ids)]
        new_ids = {m[0] for m in new_msgs if not reactions.is_pure_emotion(m[2])}
        # 他在回前台的下班 / 午休提示（「急的话说一声，我加班帮你做」）：没说不急、明天弄，就当场办（主人 12-01）
        notice = _offhours_notice(c, cid, t + 1, min(off_floor_ms, t - window * 1000))
        replied = [_said(r["msg_type"], r["content"]) for r in rows
                   if r["sender_type"] == "user" and notice and int(r["create_time"] or 0) > notice["sent_at"] * 1000]
        replied = [x for x in replied if not reactions.is_pure_emotion(x)]   # 「好的」「谢谢」是等上班的意思
        wants_now = bool(replied) and not workhours.says_not_urgent(replied)
        due_ms, due_why = workhours.reply_due(t, last["message_id"], new_texts, max(last_odo_ms, _talked_elsewhere_ms(c, cid, peer, t)),
                                              immediate=bool(owner and peer == owner),
                                              wants_now=wants_now)
        out.append({
            "chat_id": cid, "open_id": peer, "name": (u and u["name"]) or pf.get("name") or peer,
            "tier": pf.get("tier"), "reflect_job": reflect, "replied": followup,
            "after_claude": _after_claude(c, last) if reason == "owner" else None, "route": pf.get("route"), "system": sysk, "function": pf.get("function"), "reason": reason or "owner",
            "lang": people.lang(peer, new_texts, pf), "roster_asking": agentroster.is_asking(peer),
            "last_message_id": last["message_id"], "last_at": _bj(t), "waiting_sec": now - t // 1000,
            "due_ms": due_ms, "due_why": due_why, "due_at": _bj(due_ms),
            "wait": delaynote.wait_info(cid, [int(r["create_time"] or 0) for r in rows if r["sender_type"] == "user" and r["message_id"] in new_ids], t,
                                        [(int(r["create_time"] or 0), _text(r["msg_type"], r["content"])) for r in rows if r["sender_type"] == "app"], now),
            "queued": [{"id": q["id"], "due_at": _bj(q["due_at"] * 1000), "preview": q["preview"]} for q in later.queued_for(cid, peer)],
            "new": [{"message_id": r["message_id"], "at": _bj(r["create_time"]), "text": _text(r["msg_type"], r["content"]),
                     "msg_type": r["msg_type"], "parent_id": r["parent_id"], "in_thread": bool(r["thread_id"] and r["root_id"])}
                    for r in rows if r["sender_type"] == "user" and (int(r["create_time"] or 0) > odo_ms or r["message_id"] in missed_ids)],
            "recent": [{"who": "Odo" if r["sender_type"] == "app" else "对方", "at": _bj(r["create_time"]), "message_id": r["message_id"],
                        "text": _text(r["msg_type"], r["content"])} for r in rows],
            "group_recent": _group_talk(c, peer, t),
        })
    _add_reactions(c, out, now, window, settle, owner, takeover, off_floor_ms, context)
    from . import quotes
    quotes.annotate(out, now)   # 引用了哪条、那条记在哪件在办里（只当线索，quotes.py）
    out.sort(key=lambda x: -x["waiting_sec"])
    return out


# ---- 私聊里给 Odo 的消息贴表情 ----
# 表情不是消息，上面按消息算的待回看不到。挂在办上的提问
# 由 todos._wake_p2p_reacted 叫醒那件在办；这里接剩下的：Odo 问了他、他只回了个表情，Codex 照样接着办。
REACT_NEG = {"CrossMark", "No", "ThumbsDown", "MinusOne", "ERROR", "THINKING", "WHAT", "Shrug"}  # 不是提问也算回答：「不对 / 没看懂」
# Odo 请他现在做件事、没带问号的（「帮我点一下～点完我接着查」「麻烦你建个群…回我一声」）：他点 OK 也是回答。
# 只认请他「现在」做的：引号里转述的、「下次 / 以后」怎么做的说明、「我跟你说一声」「他还没回我」「辛苦你帮忙」都不算
_REQUEST = re.compile(r"麻烦(你|您|[按把帮给拆])|帮我(点|看|填|确认|转|发|拉|查|问)|回我一声|(?<!辛苦)(?<!谢谢)你(帮忙|点一下|确认一下|看一下|填一下)|请你|劳烦")
_NOT_NOW = re.compile(r"下次|以后|往后")


def is_request(text):
    t = re.sub(r"“[^”]*”|「[^」]*」|\"[^\"]*\"", "", text or "")
    return any(_REQUEST.search(x) for x in re.split(r"[。！？!?\n～~]+", t) if not _NOT_NOW.search(x))


def _in_window(t_ms, now_ms, window, off_floor_ms):
    from . import workhours
    if t_ms >= now_ms - window * 1000:
        return True
    return t_ms >= off_floor_ms and not workhours.in_work_hours(datetime.datetime.fromtimestamp(t_ms / 1000, _BJ))


def _reply_round_after(c, chat_id, ms):
    """这个私聊在 ms 之后开过代回的一轮（认领过消息）：那一轮的提示里带着当时的表情，看过了"""
    return bool(c.execute("""SELECT 1 FROM typing WHERE chat_id=? AND flow='codex.reply' AND owner IS NOT NULL AND started_at*1000>=?
                             AND COALESCE(stop_reason,'') NOT IN ('orphan','busy') LIMIT 1""", (chat_id, ms)).fetchone())


def _reactions(c, chat_id, peer, now_ms, window, settle, off_floor_ms):
    """对方在 Odo 这个私聊里的消息上贴的、还没人接的表情，旧的在前。
    算数的：Odo 那条是提问（sends.asks）、请他现在做件事（is_request），或者表情本身是「不对 / 没看懂」；Codex 或系统发的（Claude 会话发的归它自己看）；
    没挂在办（挂了的在办自己叫醒）；之后没开过代回的一轮、Odo 也没看到它再说过话。"""
    from . import todos
    out = []
    for r in c.execute("""SELECT r.message_id, r.emoji_type, r.action_time FROM msg_reactions r
                          WHERE r.operator_type='user' AND r.operator_id=? AND COALESCE(r.deleted,0)=0 AND r.action_time<=?
                          AND r.message_id IN (SELECT message_id FROM sends WHERE chat_id=?
                                               UNION SELECT message_id FROM messages WHERE chat_id=? AND sender_type='app')
                          AND r.message_id NOT IN (SELECT message_id FROM messages WHERE COALESCE(deleted,0)=1)
                          ORDER BY r.action_time""", (peer, now_ms - settle * 1000, chat_id, chat_id)).fetchall():
        mid, emoji, ms = r["message_id"], r["emoji_type"], int(r["action_time"] or 0)
        if not _in_window(ms, now_ms, window, off_floor_ms):
            continue
        s = c.execute("""SELECT asks, flow, owner, msg_type, content FROM sends WHERE message_id=? AND error IS NULL
                         ORDER BY id LIMIT 1""", (mid,)).fetchone()
        if not s or (s["owner"] and s["owner"] != "codex"):
            continue
        flow = s["flow"] or ""
        if flow.startswith("odo.frontdesk") or flow == store.OFFHOURS_FLOW or reflect_job(flow):
            continue
        m = c.execute("SELECT msg_type, content FROM messages WHERE message_id=?", (mid,)).fetchone()
        text = _text(m["msg_type"], m["content"]) if m else _text(s["msg_type"], s["content"])
        request = not s["asks"] and is_request(text)
        if not s["asks"] and not request and emoji not in REACT_NEG:
            continue   # 「已经办好了」上点个赞：不用接
        if todos.tracks_p2p_reaction(c, mid, emoji):
            continue
        if _claimed_ever(mid) or _reply_round_after(c, chat_id, ms) or _answered(c, chat_id, peer, {"message_id": mid, "create_time": ms}):
            continue
        out.append({"message_id": mid, "emoji": emoji, "ms": ms, "at": _bj(ms), "asks": bool(s["asks"]), "request": request, "flow": flow,
                    "meaning": todos.REACT_MEANING.get(emoji, "看这件事判断他的意思"), "text": text[:600]})
    return out


def _add_reactions(c, out, now, window, settle, owner, takeover, off_floor_ms, context=CONTEXT):
    """把没人接的表情交给代回：这个私聊已经有待回的，表情并进那一条（reacted）；没有的，单起一条（by_reaction），
    认领的是 Odo 被贴表情的那条。他贴完表情又打了字的，等那句话走上面的路子，不单起"""
    from . import later, people, systems, workhours
    now_ms = now * 1000
    has = {it["chat_id"]: it for it in out}
    chats = c.execute("""SELECT DISTINCT ch.chat_id, ch.peer_open_id, r.operator_id FROM msg_reactions r
                         JOIN (SELECT message_id, chat_id FROM sends WHERE error IS NULL AND message_id IS NOT NULL
                               UNION SELECT message_id, chat_id FROM messages WHERE sender_type='app') o ON o.message_id=r.message_id
                         JOIN chats ch ON ch.chat_id=o.chat_id AND ch.chat_mode='p2p'
                         WHERE r.operator_type='user' AND COALESCE(r.deleted,0)=0 AND r.action_time>=? AND r.action_time<=?""",
                      (min(now_ms - window * 1000, off_floor_ms), now_ms - settle * 1000)).fetchall()
    for ch in chats:
        cid = ch["chat_id"]
        peer = ch["peer_open_id"] or ch["operator_id"]
        if ch["peer_open_id"] and ch["operator_id"] != ch["peer_open_id"]:
            continue
        if takeover_owner(cid, now) != takeover:
            continue
        got = _reactions(c, cid, peer, now_ms, window, settle, off_floor_ms)
        if not got:
            continue
        if cid in has:
            has[cid]["reacted"] = got
            continue
        if _claimed(c, cid, now):
            continue
        last_user = c.execute("""SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0""",
                              (cid,)).fetchone()[0]
        if last_user and int(last_user) > got[-1]["ms"]:
            continue   # 贴完又说了话：那句话自己会进待回（或已经回了）
        top = got[-1]
        is_owner = bool(owner and peer == owner)
        pf = people.profile(peer) or {}
        if is_owner:
            s = c.execute("SELECT owner, run_id FROM sends WHERE message_id=? AND error IS NULL LIMIT 1", (top["message_id"],)).fetchone()
            reason, sysk = "owner_followup", systems.by_flow(top["flow"])
            replied = {"message_id": top["message_id"], "flow": top["flow"] or None, "at": top["at"], "text": top["text"],
                       "system": not (s and s["owner"]), "sent_at": top["ms"] // 1000, **_sender_run(s and s["run_id"])}
        else:
            replied = None
            reason, pf, sysk = _scope(cid, peer, {"chat_id": cid, "message_id": top["message_id"], "create_time": top["ms"],
                                                  "parent_id": top["message_id"]}, now)
        rows = c.execute("""SELECT message_id, create_time, sender_type, msg_type, content, parent_id FROM messages
                            WHERE chat_id=? AND COALESCE(deleted,0)=0 AND sender_type IN ('user','app')
                            ORDER BY create_time DESC LIMIT ?""", (cid, context)).fetchall()[::-1]
        u = store.user(peer) if peer else None
        due_ms, due_why = workhours.reply_due(top["ms"], top["message_id"], [], _last_odo_ms(c, cid, peer), immediate=is_owner)
        out.append({
            "chat_id": cid, "open_id": peer, "name": (u and u["name"]) or pf.get("name") or peer,
            "tier": pf.get("tier"), "reflect_job": None, "replied": replied, "route": pf.get("route"), "system": sysk,
            "function": pf.get("function"), "reason": reason or "general", "lang": people.lang(peer, None, pf),
            "by_reaction": True, "reacted": got,
            "last_message_id": top["message_id"], "last_at": top["at"], "waiting_sec": now - top["ms"] // 1000,
            "due_ms": due_ms, "due_why": due_why, "due_at": _bj(due_ms), "wait": None,
            "queued": [{"id": q["id"], "due_at": _bj(q["due_at"] * 1000), "preview": q["preview"]} for q in later.queued_for(cid, peer)],
            "new": [{"message_id": g["message_id"], "at": g["at"], "msg_type": "reaction", "parent_id": g["message_id"],
                     "text": f"（没打字）给 Odo 这条贴了表情 {g['emoji']}（{g['meaning']}）"} for g in got],
            "recent": [{"who": "Odo" if r["sender_type"] == "app" else "对方", "at": _bj(r["create_time"]), "message_id": r["message_id"],
                        "text": _text(r["msg_type"], r["content"])} for r in rows],
            "group_recent": _group_talk(c, peer, top["ms"]),
        })


# ---- 兜底：太久没人回，告诉主人 ----
def overdue_minutes():
    try:
        return int(os.environ.get("ODO_OVERDUE_MIN") or 0)
    except ValueError:
        return 0


HEARTBEAT_STALE = 120  # 秒：codex-reply 每 5 秒来拉一次，两分钟没来就算没在跑


def heartbeat_age(now=None):
    """codex-reply 上次来拉待回是多少秒前；从没来过返回 None"""
    hb = store.get_meta("codex_heartbeat") or {}
    return int(now or time.time()) - int(hb["at"]) if hb.get("at") else None


def _claimed_ever(message_id):
    """有会话认领过这条（挂过 Typing，撤了也算）：Codex 看过了，回不回是它判断的，不算没人管。
    私聊里一轮跑到一半顺手认领的（不是为这条开的轮）不算：不然一句话只被静默认领、没人回，补接和兜底都不触发"""
    r = store.db().execute("""SELECT t.run_id, c.chat_mode FROM typing t LEFT JOIN chats c ON c.chat_id=t.chat_id
                              WHERE t.message_id=? AND t.owner IS NOT NULL AND COALESCE(t.stop_reason,'') NOT IN ('orphan','busy')""",
                           (message_id,)).fetchone()
    if not r:
        return False
    if not r["run_id"] or r["chat_mode"] != "p2p":
        return True
    run = store._run_row(r["run_id"])
    return not run or run["message_id"] == message_id


def _said_replied(message_id):
    """为这条开的最后一轮跑完自称「已回复」，可这条上没有表情。这条还在待回里，就是没发成（12-01）"""
    from . import runs
    r = runs.db().execute("SELECT started_at, ended_at, result FROM agent_runs WHERE message_id=? ORDER BY started_at DESC LIMIT 1", (message_id,)).fetchone()
    if not (r and r["ended_at"] and (r["result"] or "").startswith("已回复")):
        return False
    c = store.db()
    if (c.execute("SELECT 1 FROM emotions WHERE message_id=?", (message_id,)).fetchone()
            or c.execute("SELECT 1 FROM msg_reactions WHERE message_id=? AND operator_type='app' AND COALESCE(deleted,0)=0", (message_id,)).fetchone()):
        return False
    # 这一轮跑着的时候，别的轮往这个会话发过话（引用的是别的消息也算）：它看到了才说「已回复」，不是没发成。
    # 例：她这轮开跑 20 秒后，替别人办的那轮在她私聊里追问了还差的（引用更早那条），她这轮就没再发，不该报成没人回。
    # 开跑之前别的轮发的不算（别人那轮往她私聊发的是另一件事，跟她这句无关）
    m = c.execute("SELECT chat_id FROM messages WHERE message_id=?", (message_id,)).fetchone()
    if m and r["started_at"] and c.execute("""SELECT 1 FROM sends WHERE (chat_id=? OR receive_id=?) AND error IS NULL AND message_id IS NOT NULL
                          AND sent_at >= ? AND sent_at <= ? AND COALESCE(flow,'')<>? AND COALESCE(flow,'') NOT LIKE 'odo.frontdesk%'
                          LIMIT 1""", (m["chat_id"], m["chat_id"], int(r["started_at"]), int(r["ended_at"]), store.OFFHOURS_FLOW)).fetchone():
        return False
    return True


def check_overdue(now=None, notify=None):
    """只报 Codex 本该接、却超过 N 分钟没人认领的（和 Codex 用同一个 3 小时窗口，上线前的旧消息不报）。
    11-24 16:00 误报过一次：兜底刚上线把 4 个半小时前的「你好」也扫进来，还说 Mac 没在跑，其实进程正常。"""
    mins = overdue_minutes()
    if mins <= 0:
        return []
    now = int(now or time.time())
    age = heartbeat_age(now)
    done = []
    from . import grouppending
    groups = []
    for g in (grouppending.group_pending(now=now) if grouppending.enabled() else []):
        # 按「进待回列表多久」算，不按消息多老：新加的筛人规则会让一两小时前的旧消息突然算该接，
        # Codex 同一刻就接了，兜底却马上报（加规则后一分钟就报一小时前的消息）
        seen = store.get_meta(f"group_seen:{g['last_message_id']}") or {}
        if not seen.get("at"):
            store.set_meta(f"group_seen:{g['last_message_id']}", {"at": now})
        elif g["waiting_sec"] >= mins * 60 and now - int(seen["at"]) >= mins * 60:
            groups.append(g)
    # 被接管的私聊（长期留给 Claude 的那种）也要兜底：接管的会话没接，同样提醒主人
    taken = []
    for owner_name in sorted({t["owner"] for t in takeovers(now)}):
        for p in pending(now=now, window=WINDOW, settle=mins * 60, takeover=owner_name):
            taken.append(dict(p, takeover=owner_name))
        for g in (grouppending.group_pending(now=now, takeover=owner_name) if grouppending.enabled() else []):
            if g["waiting_sec"] >= mins * 60:
                taken.append(dict(g, takeover=owner_name))
    from . import review
    for h in review.held():   # Codex 写好、等复核的（review.py）：没人看就告诉主人
        key = f"review_notified:{h['id']}"
        if now - int(h["created_at"]) < review.ALERT_AFTER or store.get_meta(key):
            continue
        try:
            (notify or _notify)(f"Odo 有一条回复等复核 {review.ALERT_AFTER // 60} 分钟了还没结论（#{h['id']}）：「{(h['preview'] or '')[:80]}」\n"
                                f"要发还是不发，在 Claude 里说「放行 #{h['id']}」或「#{h['id']} 不发」就行")
        except Exception:
            log.exception("复核提醒失败")
            continue
        store.set_meta(key, {"at": now})
        done.append(f"review:{h['id']}")
    for p in pending(now=now, window=WINDOW, settle=mins * 60) + groups + taken:
        if p.get("reason") in ("reflect", "owner_followup", "owner"):
            continue  # 主人自己回的话，不拿来提醒他本人
        if p.get("reason") == "group" and p["new"] and all(m["kind"] == "open_talk" for m in p["new"]):
            continue  # 不用 @ 也看的群里同事没 @ 谁的话，多半不是跟 Odo 说的，没接不算漏
        if now * 1000 < p["due_ms"] + mins * 60 * 1000:
            continue  # 还没到该回的时候（下班后来的留到早上），到点后 N 分钟还没人接才报
        key = f"overdue_notified:{p['last_message_id']}"
        unsent = p.get("reason") != "group" and not p.get("takeover") and _said_replied(p["last_message_id"])
        if store.get_meta(key) or (_claimed_ever(p["last_message_id"]) and not unsent):
            continue
        quote = p["new"][-1]["text"] if p["new"] else ""
        quote = quote if len(quote) <= 60 else quote[:59] + "…"
        if p.get("takeover"):
            why = f"这个{'群' if p.get('reason') == 'group' else '私聊'}由 {p['takeover']} 接管（odo takeover list），它没接这条，可能那边的定时任务没跑。"
        elif unsent:
            why = "Codex 那一轮记的是「已回复」，但没查到回这条的消息或表情。"
        elif age is None or age > HEARTBEAT_STALE:
            why = ("Mac 上的 Codex 代回" + (f" {age // 60} 分钟没来拉活了" if age is not None else "还没来拉过活")
                   + "，可能睡眠、断网或进程挂了。")
        else:
            why = "Codex 代回在跑（刚刚还来拉过活），但没接这条，可能是筛人规则漏了，或者处理出错。"
        where = "群里" if p.get("reason") == "group" else "的私聊"
        text = f"**{p['name']}** 北京时间 {p['last_at'][6:11]} {where}，{mins} 分钟了还没人回：「{quote}」\n{why}"
        try:
            (notify or _notify)(text)
        except Exception:
            log.exception("兜底通知失败")
            continue
        store.set_meta(key, {"at": now})
        done.append(p["last_message_id"])
    return done


def picked_up(chat_id, message_id, since):
    """Codex 那一轮超时被掐断之后，这条有没有人接着办（主人 11-30：超时就报他，十分钟后在办其实已经自己接上了）。
    算接上：超时之后 Codex 又在这个私聊说过话（群里要引用这条才算），或者有一条在办是从这条来的。返回 send / todo / None"""
    c = store.db()
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
    group = bool(ch and ch["chat_mode"] == "group")
    sql = """SELECT 1 FROM sends WHERE chat_id=? AND owner='codex' AND error IS NULL AND message_id IS NOT NULL AND sent_at>=?
             AND COALESCE(msg_type,'')<>'recall'"""
    if c.execute(sql + (" AND reply_to=?" if group else "") + " LIMIT 1",
                 (chat_id, int(since)) + ((message_id,) if group else ())).fetchone():
        return "send"
    from . import todos  # noqa: F401 —— 保证 todos 表在
    if c.execute("SELECT 1 FROM todos WHERE source_message_id=? AND COALESCE(status,'')<>'dropped' LIMIT 1", (message_id,)).fetchone():
        return "todo"
    return None


def reply_closed(chat_id, message_id, until=None):
    """私聊里对方这条，Odo 到底接住了没有：返回怎么接住的（send / emoji / react / todo），没接住返回 None。
    代回一轮跑完自己写「不用回」「已收尾」，进程就当回完了，之后谁都不再看这条
    （数都查到了，替对方去问第三个人时被拦下，写「不用回｜…尚未回复」就收工的，对方一直等不到答复）。
    这里不听它怎么说，只看做了什么：
      - 看到这条之后跟他说过话（和待回列表同一个口径，_answered）；
      - 纯情绪的已经用表情回了，或这条本来就是纯情绪的；
      - Odo 在这条或他之后的消息上贴过表情（done / ack / react，处理中的 Typing 不算）；
      - 从这条建了在办（等别人回话的事记下了，到点会接着办）。
    until（秒）：只看这之前的，回放用"""
    from . import reactions
    c = store.db()
    m = c.execute("SELECT * FROM messages WHERE message_id=?", (message_id,)).fetchone()
    if not m:
        return "missing"  # 库里没有这条，核不了：不拦
    ch = c.execute("SELECT peer_open_id FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
    peer = (ch and ch["peer_open_id"]) or m["sender_id"]
    if _answered(c, chat_id, peer, m, until):
        return "send"
    # 这条之后跟他说过话、又不算「看到这条再说」的两种，这里也算接住（这一轮看过，确认答到了才写「不用回」）：
    #   - 上一轮跑着时他又来了这条，为这段对话开的那一轮发的几句其实一起答了；
    #   - 这条来了以后才开跑的别的轮回了他：他回了在办里问的话，在办那一轮接着办；
    #     替别人办的那一轮顺手回了他（他说「已调」，是替别人问这件事的那一轮回的「辛苦啦，还差…」）。
    # 这条来之前就开跑的在办、定时、别人的那几轮发的别的事不算。
    t_ms, end = int(m["create_time"] or 0), int(until) if until else 2 ** 40
    # 引用着更早的另一件事的也不算（转交轮在她这句之后才开跑、说的是更早那件事，不能当成回过她）
    for r in c.execute("""SELECT run_id, reply_to FROM sends WHERE (chat_id=? OR receive_id=?) AND error IS NULL AND message_id IS NOT NULL
                          AND COALESCE(msg_type,'')<>'recall' AND sent_at*1000 > ? AND sent_at <= ? AND run_id IS NOT NULL""",
                       (chat_id, chat_id, t_ms, end)).fetchall():   # 撤回不是说话（同一轮还撤了 4 条旧快捷方式）
        run = store._run_row(r["run_id"])
        if not run or store.quotes_elsewhere(chat_id, r["reply_to"], message_id):
            continue
        if not store.run_blind(r["run_id"], t_ms // 1000) or (run["agent"] not in store.TASK_AGENTS and run["chat_id"] == chat_id):
            return "send"
    if reactions.answered_by_emoji(message_id) or reactions.is_pure_emotion(_text(m["msg_type"], m["content"])):
        return "emoji"
    # 这条之后 Odo 在他的消息上贴过表情（done / ack / 道谢；贴在他前一条上也算，处理中的 Typing 不算）
    if c.execute("""SELECT 1 FROM msg_reactions r JOIN messages x ON x.message_id=r.message_id
                    WHERE x.chat_id=? AND x.sender_type='user' AND r.operator_type='app' AND r.emoji_type<>'Typing'
                    AND COALESCE(r.deleted,0)=0 AND r.action_time>=? AND r.action_time<=? LIMIT 1""",
                 (chat_id, t_ms, end * 1000)).fetchone():
        return "react"
    from . import todos  # noqa: F401 —— 保证 todos 表在
    if c.execute("SELECT 1 FROM todos WHERE source_message_id=? AND COALESCE(status,'')<>'dropped'"
                 + (" AND created_at<=?" if until else "") + " LIMIT 1",
                 (message_id,) + ((int(until),) if until else ())).fetchone():
        return "todo"
    return None


def last_said(chat_id, message_id, since):
    """从 since 起 Codex 在这里说的最后一句（群里要引用这条才算）；没说过返回 None。超时那轮中途回过一部分的，提醒里要写出来"""
    c = store.db()
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
    group = bool(ch and ch["chat_mode"] == "group")
    r = c.execute("""SELECT msg_type, content FROM sends WHERE chat_id=? AND owner='codex' AND error IS NULL AND message_id IS NOT NULL
                     AND sent_at>=? AND COALESCE(msg_type,'')<>'recall'""" + (" AND reply_to=?" if group else "") + " ORDER BY id DESC LIMIT 1",
                  (chat_id, int(since)) + ((message_id,) if group else ())).fetchone()
    return _text(r["msg_type"], r["content"]) if r else None


def _notify(text):
    chat = os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not chat:
        return
    from .send import send_note
    send_note(chat, text, flow="odo.codex_overdue", mood="")


def overdue_loop(interval=60):
    while True:
        try:
            check_overdue()
        except Exception:
            log.exception("兜底检查失败")
        try:
            from . import frontdesk
            frontdesk.busy_notices()   # 模型停了：私聊里等着的人先回一句（主人 12-18）
        except Exception:
            log.exception("模型停了的提示检查失败")
        time.sleep(interval)


def main_json(args):
    from . import owner
    tk = getattr(args, "takeover", None)
    from . import grouppending
    if isinstance(tk, str) and tk:  # 接管的会话自己来拉：只给它接管的私聊和群，不记 Codex 心跳
        mine = pending(window=args.window_min * 60, settle=args.settle, takeover=tk)
        if grouppending.enabled():
            mine += grouppending.group_pending(takeover=tk)
        return json.dumps(mine, ensure_ascii=False, indent=1)
    if owner.current() == "codex":  # codex-reply 来拉活：记心跳，兜底提醒据此判断 Mac 上的进程在不在
        store.set_meta("codex_heartbeat", {"at": int(time.time())})
    items = pending(window=args.window_min * 60, settle=args.settle, include_owner=args.include_owner)
    if grouppending.enabled():  # 群里该 Odo 接的，一个群一条，reason=group
        items += grouppending.group_pending() + grouppending.discover_pending()
    return json.dumps(items, ensure_ascii=False, indent=1)


# ---- 加接管要主人本人点----
# 接管给 claude 的私聊，Claude 会话能直接给那个人发消息（send._claude_keeps）。takeover set 以前谁跑都直接生效，
# 等于会话自己就能给自己开口子。现在 set 只给主人私发一张确认卡，他本人点了「同意」才写进接管（on_choice）；
# 别人点不算（卡片 allowed + 这里再对一次 operator），没点、点了「不加」都不生效。
TAKEOVER_FLOW = "odo.takeover_confirm"
TAKEOVER_YES, TAKEOVER_NO = "同意", "不加"
TAKEOVER_REQ = "takeover_req:"
TAKEOVER_REQ_TTL = 7 * 86400   # 卡发出去这么久没点就作废：隔太久他多半不记得当时为什么要加


class TakeoverError(ValueError):
    pass


def _takeover_target(chat_id):
    ch = store.chat(chat_id) or {}
    if ch.get("chat_mode") == "group":
        return f"群「{ch.get('name') or chat_id}」"
    u = store.user(ch["peer_open_id"]) if ch.get("peer_open_id") else None
    name = (u or {}).get("name") or ch.get("name")
    return f"{name} 的私聊" if name else chat_id


def _takeover_span(hours):
    if hours >= 365 * 24:
        return "长期"
    return f"{hours / 24:g} 天" if hours >= 48 else f"{hours:g} 小时"


def _takeover_asker(v):
    from . import owner
    if not v:
        return "终端里手动跑的"
    return "Claude 会话" if owner.is_claude(v) else "Codex 代回" if v == "codex" else "Codex 应用里的对话"


def takeover_ask(chat_id, owner_name, hours, note, now=None):
    """给主人私发确认卡，返回 {message_id, status: waiting}。同一个会话、同一个接管人还有没点的卡就不再发"""
    from . import botconfig, choices, owner
    now = int(now or time.time())
    if not (note or "").strip():
        raise TakeoverError("要写 --note：为什么要接管。主人要看了原因才点")
    if hours <= 0:
        raise TakeoverError("--hours 要大于 0")
    boss, boss_chat = os.environ.get("FEISHU_OWNER_OPEN_ID"), os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not (boss and boss_chat):
        raise TakeoverError("没配 FEISHU_OWNER_OPEN_ID / FEISHU_OWNER_CHAT_ID，发不了确认卡，没加")
    for (k,) in store.db().execute("SELECT key FROM meta WHERE key LIKE ?", (TAKEOVER_REQ + "%",)).fetchall():
        r = store.get_meta(k) or {}
        if (r.get("status") == "waiting" and r.get("chat_id") == chat_id and r.get("owner") == owner_name
                and now - int(r.get("at") or 0) < TAKEOVER_REQ_TTL):
            return {"message_id": k[len(TAKEOVER_REQ):], "status": "waiting", "chat_id": chat_id,
                    "note": "还没接管：之前那张确认卡主人还没点，没再发新的。他点了「同意」自动生效"}
    target = _takeover_target(chat_id)
    body = [f"**会话**：{target}",
            f"**接管给**：{owner_name}，{_takeover_span(hours)}",
            f"**原因**：{note.strip()}",
            f"**谁提的**：{_takeover_asker(owner.current())}",
            "同意后 Codex 不再回这个会话" + ("，Claude 会话可以直接在里面发消息。" if owner_name == "claude" else "。")]
    d = choices.send_choice_card(boss_chat, f"把{target}接管给 {owner_name}，同意不～", "\n".join(body),
                                 [TAKEOVER_YES, TAKEOVER_NO], botconfig.NAME, TAKEOVER_FLOW, allowed=[boss])
    mid = d["message_id"]
    store.set_meta(TAKEOVER_REQ + mid, {"status": "waiting", "chat_id": chat_id, "owner": owner_name, "hours": hours,
                                        "note": note.strip(), "by": owner.current() or "", "at": now})
    return {"message_id": mid, "status": "waiting", "chat_id": chat_id,
            "note": "还没接管：已给主人发确认卡，他本人点了「同意」才生效（python3 -m odo takeover list 看结果）"}


TAKEOVER_KEEP = "不撤"


def takeover_clear_ask(chat_id, note, now=None):
    """撤接管也要主人本人点：清掉后 Codex 就开始回那个人，
    会话自己能清等于能把长期留给 Claude 的私聊交出去。没在接管的直接说不用撤，不发卡"""
    from . import botconfig, choices, owner
    now = int(now or time.time())
    if not (note or "").strip():
        raise TakeoverError("要写 --note：为什么要撤接管。主人要看了原因才点")
    held = takeover_owner(chat_id, now)
    if not held:
        return {"chat_id": chat_id, "cleared": False, "note": "这个会话现在没被接管，不用撤"}
    boss, boss_chat = os.environ.get("FEISHU_OWNER_OPEN_ID"), os.environ.get("FEISHU_OWNER_CHAT_ID")
    if not (boss and boss_chat):
        raise TakeoverError("没配 FEISHU_OWNER_OPEN_ID / FEISHU_OWNER_CHAT_ID，发不了确认卡，没撤")
    for (k,) in store.db().execute("SELECT key FROM meta WHERE key LIKE ?", (TAKEOVER_REQ + "%",)).fetchall():
        r = store.get_meta(k) or {}
        if (r.get("status") == "waiting" and r.get("action") == "clear" and r.get("chat_id") == chat_id
                and now - int(r.get("at") or 0) < TAKEOVER_REQ_TTL):
            return {"message_id": k[len(TAKEOVER_REQ):], "status": "waiting", "chat_id": chat_id,
                    "note": "还没撤：之前那张确认卡主人还没点，没再发新的。他点了「同意」自动生效"}
    target = _takeover_target(chat_id)
    body = [f"**会话**：{target}",
            f"**现在归**：{held}",
            f"**原因**：{note.strip()}",
            f"**谁提的**：{_takeover_asker(owner.current())}",
            "同意后这个会话还给 Codex 回" + ("，Claude 会话不能再直接在里面发消息。" if held == "claude" else "。")]
    d = choices.send_choice_card(boss_chat, f"撤掉{target}的接管（{held}），同意不～", "\n".join(body),
                                 [TAKEOVER_YES, TAKEOVER_KEEP], botconfig.NAME, TAKEOVER_FLOW, allowed=[boss])
    mid = d["message_id"]
    store.set_meta(TAKEOVER_REQ + mid, {"status": "waiting", "action": "clear", "chat_id": chat_id, "owner": held,
                                        "note": note.strip(), "by": owner.current() or "", "at": now})
    return {"message_id": mid, "status": "waiting", "chat_id": chat_id,
            "note": "还没撤：已给主人发确认卡，他本人点了「同意」才生效（python3 -m odo takeover list 看结果）"}


def on_choice(message_id):
    """确认卡被点了（choices._after_chosen 调）。只认主人本人点的「同意」"""
    key = TAKEOVER_REQ + message_id
    rec = store.get_meta(key)
    if not rec or rec.get("status") != "waiting":
        return
    from .choices import card_result, get_choice
    c = get_choice(message_id)
    boss = os.environ.get("FEISHU_OWNER_OPEN_ID")
    if not c or c["status"] != "chosen" or c.get("flow") != TAKEOVER_FLOW or not boss or c.get("operator") != boss:
        return
    now = int(time.time())
    clearing = rec.get("action") == "clear"
    if c["label"] != TAKEOVER_YES:
        store.set_meta(key, {**rec, "status": "declined", "done_at": now})
        card_result(message_id, TAKEOVER_FLOW, ("没撤", "grey") if clearing else ("没加", "grey"),
                    [f"接管照旧，还归 {rec.get('owner')}"] if clearing else ["没有接管，Codex 照常回"])
        return
    if now - int(rec.get("at") or 0) >= TAKEOVER_REQ_TTL:
        store.set_meta(key, {**rec, "status": "expired", "done_at": now})
        card_result(message_id, TAKEOVER_FLOW, ("已过期", "grey"),
                    [f"这张卡发出去超过 7 天，{'接管没撤' if clearing else '没有接管'}。还要的话重新提一次"])
        return
    if clearing:
        store.set_meta(f"takeover:{rec['chat_id']}", {})
        store.set_meta(key, {**rec, "status": "approved", "done_at": now, "approved_by": boss})
        card_result(message_id, TAKEOVER_FLOW, ("已撤", "green"), ["已撤掉接管，Codex 接着回"])
        return
    until = now + int(float(rec["hours"]) * 3600)
    store.set_meta(f"takeover:{rec['chat_id']}", {"owner": rec["owner"], "until": until, "note": rec.get("note") or "", "at": now,
                                                  "approved_by": boss, "card": message_id})
    store.set_meta(key, {**rec, "status": "approved", "done_at": now})
    card_result(message_id, TAKEOVER_FLOW, ("已接管", "green"), [f"已接管，{_takeover_span(float(rec['hours']))}"])


def takeover_json(args):
    now = int(time.time())
    if args.action == "set":
        return json.dumps(takeover_ask(args.chat_id, args.owner, args.hours, args.note, now), ensure_ascii=False)
    if args.action == "clear":
        return json.dumps(takeover_clear_ask(args.chat_id, args.note, now), ensure_ascii=False)
    return json.dumps(takeovers(now), ensure_ascii=False, indent=1)
