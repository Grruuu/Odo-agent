"""同一件事一次要出 3 张以上确认卡：收进一个话题，主聊天只留一条（主人 12-24）。

一次要发十几封信，十几张确认卡一张张刷在单聊里，太吵。现在先发一条话（「12 封邮件都写好啦，在话题里逐封确认」），
确认卡都回在它的话题里；全部点完，把那一条改成结果。不同的事不收在一起，照旧各发各的。
底座里用在 usermail send（飞书邮箱）；自己的业务也出这种发信确认卡的，登记进 RECS / ROWS，一件事里几种混着也算在一起；
一共几张由调用方说（--total），没出齐之前不算完；其中被拦下、没出成卡的记一笔，不等它。

业务系统的写操作确认卡（建单、提交……）也一样（主人 12-28）：自己的业务模块从一个口子出卡，
在那里调 place()、卡出去调 placed()，记录存在 meta 的 ERP 前缀下；命令行的 --thread / --total / --separate 由 start() 记下，
ERP_CMDS 里登记的命令都带这三个参数。底座不带任何业务，这张表是空的。
"""
import collections
import contextvars
import importlib
import json
import logging
import time

from . import store

MIN = 3               # 几张起进话题
ROOT_CHARS = 80       # 主聊天那条只写一句：全部点完会整条换成结果，写了别的会丢
KEY = "card_thread:"  # 主聊天那条 message_id → {"total", "said", "missed": 没出成卡的那几封}
RECS = {"odo.mail_send": "mail_send:"}   # 确认卡的 flow → 这封信记在 meta 的哪个前缀下。别的发信卡照这个登记
WAITING = {"waiting_confirm", "waiting"}
ROWS = {}   # 记在自己表里的发信卡：flow → odo/ 下的模块名，模块给 card_rec(card) / card_moved(old, new)。底座没有，自己的业务在这里登记
FLOWS = (*RECS, *ROWS)
MARKS = ",".join("?" * len(FLOWS))
ERP = "erp_write:"    # 业务写操作确认卡记在 meta 的这个前缀下；各业务的 flow 不一样，认记录不认 flow
                      # 记录要有：open_id、status（waiting_confirm / running / done / failed / cancelled）、title、action 或 path，可带 chat、flow、at、done_at、tag
IS_ERP = f"EXISTS (SELECT 1 FROM meta x WHERE x.key='{ERP}' || s.message_id)"
BUSY = WAITING | {"sending", "edit", "running"}   # 还没结果的
# 会出业务写操作确认卡的命令（「子命令 动作」），都要带 --thread / --total / --separate（__main__.build_parser）。
# 底座不带业务，默认是空的；自己加了这类命令就登记到这里，例如 ("order create", "order cancel")
ERP_CMDS = ()
# 一张卡在话题里按什么认（没出成卡的记一笔用）：命令上这几个参数的值拼起来。自己的命令用别的参数认单子的，加进来
KEY_ARGS = ("cmd", "name", "code", "item", "title")
_cmd = contextvars.ContextVar("card_thread_cmd", default=None)   # 这条命令要不要收进话题；服务里自动出的卡没有它，照常发


class CardThreadError(ValueError):
    pass


class NeedThread(Exception):
    """这张写操作确认卡先不出：满 3 张了，要先开话题。正常的一步，不是出错（__main__.main 接住，打印 hint）"""
    def __init__(self, hint):
        super().__init__(hint["message"])
        self.hint = hint


def _rec(flow, card):
    if flow in RECS:
        return store.get_meta(RECS[flow] + card)
    if flow in ROWS:
        return importlib.import_module(f".{ROWS[flow]}", __package__).card_rec(card)
    return store.get_meta(ERP + card)


def _erp(rec):
    """是不是业务写操作确认卡的记录：组合动作带 action，单条写接口带 path"""
    return bool(rec.get("action") or rec.get("path"))


def loose(run_id, open_id):
    """这一轮已经给他在主聊天里出了几张发信确认卡（撤回的、在话题里的不算）"""
    if not run_id:
        return 0
    return store.db().execute(
        f"""SELECT COUNT(DISTINCT s.message_id) FROM sends s JOIN choice_cards k ON k.message_id=s.message_id
           LEFT JOIN messages m ON m.message_id=s.message_id
           WHERE s.run_id=? AND s.receive_id=? AND k.flow IN ({MARKS}) AND s.error IS NULL
             AND COALESCE(m.deleted, 0)=0 AND m.thread_id IS NULL""", (run_id, open_id, *FLOWS)).fetchone()[0]


def hold(open_id, n=1):
    """这一轮在主聊天里出过的加上这次要出的 n 张满 3 张了：先停下，返回给 Codex 看的提示；不用停返回 None"""
    had = loose(store.current_run(), open_id)
    if had + n < MIN:
        return None
    return {"status": "need_thread", "message": f"没出卡：连这次一共要给他出 {had + n} 张发信确认卡。同一件事的，先 send-note 发一句"
            "（几封什么邮件写好了，在话题里逐封点，或者回一句「都发」我一次发完），再带 --thread <那条 om_> --total <话题里一共几封> 来"
            + (f"；已经出的 {had} 张用 usermail to-thread 挪进去" if had else "") + "。确实是另一件事，带 --separate 再来"}


# ---------------- 业务写操作确认卡 ----------------
def start(a):
    """命令行进来先记下：这条命令带没带 --thread / --total / --separate"""
    _cmd.set({"thread": a.thread, "total": a.total, "separate": a.separate, "to": getattr(a, "to", None) or getattr(a, "user", None),
              "key": " ".join(str(v) for k in KEY_ARGS for v in [getattr(a, k, None)] if v), "out": False})


def hold_erp(to, who, what):
    """这一轮在主聊天里给他出的写操作确认卡，加上这一张满 3 张了：返回给 Codex 看的提示；不用停返回 None。
    what 是这张卡的动作：同一个动作的，点没点都算（他点得可能比出卡快）；别的动作只算还没点的，一张单一步步往下办的不拦"""
    from .send import _targets
    run, same = store.current_run(), sorted(_targets(to))   # 按人发、按会话号发都是同一个私聊
    if not run:
        return None
    rows = store.db().execute(
        f"""SELECT DISTINCT s.message_id FROM sends s JOIN choice_cards k ON k.message_id=s.message_id
            LEFT JOIN messages m ON m.message_id=s.message_id
            WHERE s.run_id=? AND s.receive_id IN ({",".join("?" * len(same))}) AND s.error IS NULL AND COALESCE(m.deleted, 0)=0
              AND m.thread_id IS NULL AND {IS_ERP} ORDER BY s.id""", (run, *same)).fetchall()
    had, left = 0, []
    for (mid,) in rows:
        rec = store.get_meta(ERP + mid) or {}
        if rec.get("open_id") != who:
            continue
        if rec.get("status") == "waiting_confirm":
            left.append(mid)
            had += 1
        elif rec.get("status") in ("running", "done") and what in (rec.get("action"), rec.get("path")):
            had += 1
    if had + 1 < MIN:
        return None
    return {"status": "need_thread", "open_cards": left, "message": f"没出卡：连这次一共给他出 {had + 1} 张确认卡了。同一件事的，先 send-note 发一句"
            "（几张什么单写好了，在话题里逐张点，或者看过回一句「都确认」我一次办完），再带 --thread <那条 om_> --total <话题里一共几张> 来"
            + (f"；还没点的 {len(left)} 张（open_cards）挪进话题里（cardthread.move），点过的不动" if left else "")
            + "。确实是另一件事，或者只剩这一张了，带 --separate 再来"}


def place(to, who, what):
    """业务模块出确认卡前问一声：要收进哪条的话题。返回 {"thread", "total"} 或 None（照常发）；满 3 张没开话题的抛 NeedThread"""
    o = _cmd.get()
    if not o:
        return None
    if o["thread"]:
        check(to, o["thread"], o["total"])
        return {"thread": o["thread"], "total": o["total"]}
    held = None if o["separate"] else hold_erp(to, who, what)
    if held:
        raise NeedThread(held)
    return None


def placed(at=None):
    """卡出去了。at 是 place() 给的话题"""
    o = _cmd.get()
    if o:
        o["out"] = True
    if at:
        opened(at["thread"], at["total"])


def finish():
    """命令跑完：带了 --thread 却没出成卡的（缺货、信息不全）记一笔，算完的时候不等它；改好重提出成了再划掉"""
    o = _cmd.get()
    _cmd.set(None)
    if not o or not o["thread"]:
        return
    try:
        check(o["to"], o["thread"], o["total"])
        note(o["thread"], o["total"], o["key"], o["out"])
        if not o["out"]:
            settle_root(o["thread"], "odo.erp_write")
    except ValueError:   # 话题本身不能用，命令已经报过了
        pass
    except Exception:
        logging.getLogger("odo").exception("话题里少一张没记上 %s", o["thread"])


def check(to, root, total):
    """能不能把卡收进 root 这条的话题：得是 Odo 自己在这个会话里发的一句话"""
    from . import send
    from .userauth import _text
    if not total or total < 1:
        raise CardThreadError("没出卡：--thread 要带 --total，写明这件事一共几封（张）")
    send.thread_target(to, root)
    r = store.db().execute("SELECT sender_type, msg_type, content FROM messages WHERE message_id=?", (root,)).fetchone()
    if r["sender_type"] != "app" or r["msg_type"] not in ("post", "text"):
        raise CardThreadError(f"没出卡：{root} 不是 Odo 发的一句话。先 send-note 发一句（几封什么邮件、几张什么单写好了），用它的 message_id")
    if len(_text(r["msg_type"], r["content"]).strip()) > ROOT_CHARS:
        raise CardThreadError(f"没出卡：{root} 写得太长。全部点完它会整条换成结果，另发一句短的当话题，要说明的事另说")


def opened(root, total):
    store.set_meta(KEY + root, {**(store.get_meta(KEY + root) or {}), "total": int(total)})


def note(root, total, key, out):
    """话题里的一封有没有出成卡：被拦下、不用发的记一笔，算完的时候不等它；改好重提出成了再划掉"""
    rec = store.get_meta(KEY + root) or {}
    missed = [k for k in rec.get("missed") or [] if k != key] + ([] if out else [key])
    store.set_meta(KEY + root, {**rec, "total": int(total), "missed": missed})


def gate(items, thread, total, separate):
    """一次提一批的命令（kol-mail、kol-invite）出卡前先看：items 是 [(open_id, 这封要不要他点)]。
    带了 --thread 的先核对话题能不能用（一批只能是同一个人的）；没带的，返回 {open_id: need_thread 提示}，这几位的一张都不出"""
    if thread:
        people = {u for u, _ in items}
        if len(people) != 1:
            raise CardThreadError("没出卡：一个话题只放一个人的，按人分开提")
        check(people.pop(), thread, total)
        return {}
    if separate:
        return {}
    counts = {}
    for u, click in items:
        if u and click:
            counts[u] = counts.get(u, 0) + 1
    return {u: h for u, n in counts.items() for h in [hold(u, n=n)] if h}


def _cards(root):
    """话题里每张卡的记录，同一个收件人同一个主题只算最后一张（没发出去又重出的不重复数）。
    回在同一封原邮件上的几封主题都一样，靠 once（哪个包裹、哪一步）分开。
    写操作的卡：同一个动作同一个标题、前一张没办成或没让办之后又出的，算同一张"""
    out = {}
    for mid, flow in store.db().execute(f"""SELECT message_id, flow FROM sends s WHERE reply_to=? AND (flow IN ({MARKS}) OR {IS_ERP})
                                            AND msg_type='interactive' AND error IS NULL AND message_id IS NOT NULL ORDER BY id""",
                                        (root, *FLOWS)).fetchall():
        rec = _rec(flow, mid)
        if not rec or rec.get("status") == "moved":
            continue
        if _erp(rec):
            same = [rec.get("action") or rec.get("path"), rec.get("title")]
            for k, old in list(out.items()):
                if _erp(old) and [old.get("action") or old.get("path"), old.get("title")] == same and old["status"] in ("failed", "cancelled") \
                        and (rec.get("at") or 0) > (old.get("done_at") or 0):   # 一起出的两张同名单子各算各的
                    del out[k]
            out[mid] = rec
            continue
        to = sorted((x.get("mail_address") or x.get("email") or "").lower() for x in rec.get("to") or [])
        out[json.dumps([to, rec.get("subject"), rec.get("once")] if to else mid)] = rec
    return list(out.values())


def move(open_id, reason, root, cards):
    """把已经发在主聊天里、他还没点的确认卡（发信的、写操作的）挪进 root 那条的话题，原卡撤回（主人 12-24）。内容一字不动；点过的不碰"""
    from . import usermail
    from .choices import move_to_thread
    from .send import FeishuError, recall
    cards = list(dict.fromkeys(cards or []))
    if not cards:
        raise CardThreadError("要写挪哪几张（--card，可多个）")
    chats = {r["chat"] for c in cards for r in [store.get_meta(ERP + c)] if r and r.get("chat")}   # 写操作的卡可以发在群里
    if len(chats) > 1:
        raise CardThreadError("这几张卡不在同一个会话，分开挪")
    check(next(iter(chats), open_id), root, len(cards))
    moved, kept = {}, {}
    for old in cards:
        flow, rec = next(((f, r) for f in FLOWS for r in [_rec(f, old)] if r), (None, None))
        if not rec:
            rec = store.get_meta(ERP + old)
            flow = (rec or {}).get("flow")
        if not rec or rec.get("open_id") != open_id:
            kept[old] = "不是他的确认卡"
            continue
        if rec.get("status") not in WAITING:
            kept[old] = f"已经处理过（{rec.get('status')}）"
            continue
        try:
            new = move_to_thread(old, root)
        except (FeishuError, OSError, ValueError) as e:
            kept[old] = f"没挪成，原卡照样能点：{e}"
            continue
        if not new:
            kept[old] = "他刚点了"
            continue
        if flow in ROWS:
            importlib.import_module(f".{ROWS[flow]}", __package__).card_moved(old, new)
        elif flow not in RECS:
            store.set_meta(ERP + new, rec)
            # 旧的不留动作和内容：各业务按动作找确认卡，留着会当成两张
            store.set_meta(ERP + old, {"status": "moved", "moved_to": new, "open_id": open_id, "title": rec.get("title"), "done_at": int(time.time())})
        else:
            store.set_meta(RECS[flow] + new, rec)
            # 信的内容和附件都归新卡了，旧的只留一笔去向
            store.set_meta(RECS[flow] + old, {**{k: v for k, v in rec.items() if k not in ("payload", "body", "files")},
                                              "status": "moved", "moved_to": new, "done_at": int(time.time())})
        if flow == usermail.SEND_FLOW:
            usermail.card_moved(open_id, rec, new)
        moved[old] = new
        try:
            recall(old, flow, reason, force=True)
        except Exception as e:
            kept[old] = f"新卡进了话题，原卡没撤掉（点了不算）：{e}"
    if moved:
        opened(root, max(len(moved), (store.get_meta(KEY + root) or {}).get("total") or 0))
    return {"status": "ok" if moved else "nothing", "moved": moved, "kept": kept}


def card_tag(rec):
    """办完的写操作确认卡标题栏上写的那个标签：记录里带了 tag 就用它，没带按状态给。业务模块有自己的说法，出结果时把 tag 写进记录"""
    return rec.get("tag") or {"done": "已办", "cancelled": "没办", "failed": "没办成"}[rec["status"]]


def erp_summary(recs):
    """几张写操作确认卡的结果，用卡片标题栏上那个标签说，跟卡上对得上（已建单 / 待提交 / 没办完）"""
    tags = [card_tag(r) for r in sorted(recs, key=lambda r: ("done", "cancelled", "failed").index(r["status"]))]
    tags = ["办好了" if t == "已办" else t for t in tags]   # 没登记动作名的单条写接口
    count = collections.Counter(tags)
    if len(count) == 1:
        return f"{len(tags)} 张都{tags[0]}"
    return f"{len(tags)} 张都处理完啦：" + "，".join(f"{n} 张{t}" for t, n in count.items())


def result(recs):
    erp = [r for r in recs if _erp(r)]
    mail = [r["status"] for r in recs if not _erp(r)]
    return "；".join([summary(mail)] * bool(mail) + [erp_summary(erp)] * bool(erp))


def summary(statuses):
    n = len(statuses)
    sent = statuses.count("sent")
    if sent == n:
        return f"{n} 封都发出去啦"
    off = statuses.count("cancelled") + statuses.count("superseded")
    if off == n:
        return f"{n} 封都先不发"
    parts = [f"发了 {sent} 封" if sent else "", f"{off} 封先不发" if off else "",
             f"{statuses.count('failed')} 封没发出去" if "failed" in statuses else "",
             f"{statuses.count('uncertain')} 封不确定发没发出去" if "uncertain" in statuses else ""]
    return f"{n} 封都处理完啦：" + "，".join(p for p in parts if p)


def settle(card, flow):
    """话题里一张卡有结果了，看看这个话题是不是都完了"""
    r = store.db().execute("SELECT reply_to FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1", (card,)).fetchone()
    return settle_root(r["reply_to"], flow) if r and r["reply_to"] else None


def settle_root(root, flow):
    """一共几张都出了、都有结果，就把主聊天那条改成结果。改不成（超过 24 小时）就留着原话，每张卡上都有结果"""
    rec = store.get_meta(KEY + root)
    if not rec:
        return None
    got = _cards(root)
    if not got or len(got) < rec["total"] - len(rec.get("missed") or []) or BUSY & {r["status"] for r in got}:
        return None
    text = result(got)
    if text == rec.get("said"):
        return None
    from .send import edit_note
    try:
        edit_note(root, text, flow)
    except Exception:
        logging.getLogger("odo").exception("话题主消息没改成结果 %s", root)
        return None
    store.set_meta(KEY + root, {**rec, "said": text})
    return text
