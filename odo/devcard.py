"""开发进度卡：同一会话最近刚发过、还在底部的未完成卡就加到原卡，滚上去了或隔久了另发新卡；状态变了自动改原卡（主人 12-06、12-14、12-21）。

以前每次要开发都说一遍「主人已经在修啦，一般一小时内能修好，好了告诉你」，同一个会话碰上几件就说几遍，显得啰嗦。
现在：第一次要开发只发这张卡，不另回文字，
急的话先怎么做写在那一行下面（tip）；刚发过还在底部（当天 30 分钟内且后面不超过 3 条消息）且还有没好的，下一件就加到原卡上，文字只回一句（改卡不提醒对方）；「现在办不了」「急的话怎么做」不写进文字，也只写在卡上：
上线后卡会自动变，发出去的文字不会（主人 12-18：功能都上线了，上一条文字还写着办不了）。
隔天（主人 12-14：新的一件加进了三天前的旧卡）或原卡已经滚上去 / 超过 30 分钟（主人 12-21：改进了隔着好几条消息的旧卡，底部看不到）就另发一张新卡。
领、上线、做好、不做时自动改卡（devreq 里调 refresh）。改卡不提醒对方，做好了照旧由转交发一条结论。
"""
import re
import sys

from . import store
from .botconfig import OWNER_NAME

SINCE = 0                 # 这个时间（秒）之前登记的开发需求不算欠卡：老库里当时已经用文字说过的，填上线进度卡那天
LIVE_DAYS = 13            # 飞书只能改 14 天内的卡片，留一天余量
LIVE_MAX_GAP = 30 * 60    # 距原卡发出超过 30 分钟，再有新需求另发新卡（主人 12-21）
LIVE_MAX_MSGS = 3         # 原卡后面超过 3 条未撤回消息就算滚上去了，另发新卡（主人 12-21）
SHOW = {"pending": ("orange", "开发中"), "claimed": ("orange", "开发中"), "deployed": ("blue", "能用了"),
        "done": ("green", "好了"), "dropped": ("grey", "不用开发")}   # 不写「不做了」：对方会读成他要的事被拒了
OPEN = ("pending", "claimed", "deployed")


def _db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS dev_cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, message_id TEXT, sent_at INTEGER, updated_at INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS dev_card_items (
        card_id INTEGER, rid INTEGER, label TEXT, added_at INTEGER, PRIMARY KEY (card_id, rid))""")
    if "eta" not in {r[1] for r in c.execute("PRAGMA table_info(dev_card_items)").fetchall()}:
        c.execute("ALTER TABLE dev_card_items ADD COLUMN eta TEXT")   # 「一小时内」；不说多久的为空
    if "tip" not in {r[1] for r in c.execute("PRAGMA table_info(dev_card_items)").fetchall()}:
        c.execute("ALTER TABLE dev_card_items ADD COLUMN tip TEXT")   # 急的话先怎么做；还在开发时显示在那一行下面
    if "instead" not in {r[1] for r in c.execute("PRAGMA table_info(dev_card_items)").fetchall()}:
        c.execute("ALTER TABLE dev_card_items ADD COLUMN instead TEXT")   # 不用开发了，他这件事接下来怎么办；显示在那一行下面
    if "hold" not in {r[1] for r in c.execute("PRAGMA table_info(dev_card_items)").fetchall()}:
        c.execute("ALTER TABLE dev_card_items ADD COLUMN hold INTEGER")   # 他要的已经能用，后来是别人又要开发：这一行不跟着退回「开发中」
    return c


def _items(card_id):
    return _db().execute("""SELECT i.rid, i.label, i.eta, i.tip, i.instead,
                            d.doer, CASE WHEN i.hold=1 AND d.status<>'done' THEN 'deployed' ELSE d.status END AS status FROM dev_card_items i JOIN dev_requests d ON d.id = i.rid
                            WHERE i.card_id=? ORDER BY i.added_at, i.rid""", (card_id,)).fetchall()


def _card_time_ms(card):
    mid = card["message_id"]
    m = _db().execute("SELECT create_time FROM messages WHERE message_id=?", (mid,)).fetchone() if mid else None
    return m["create_time"] if m and m["create_time"] else (card["sent_at"] or 0) * 1000


def _msgs_after(card, skip_id=None):
    since_ms = _card_time_ms(card)
    skip = [x for x in (card["message_id"], skip_id) if x]
    if skip:
        ph = ",".join("?" for _ in skip)
        return _db().execute(
            f"SELECT COUNT(*) FROM messages WHERE chat_id=? AND deleted=0 AND create_time>? AND message_id NOT IN ({ph})",
            (card["chat_id"], since_ms, *skip)).fetchone()[0]
    return _db().execute(
        "SELECT COUNT(*) FROM messages WHERE chat_id=? AND deleted=0 AND create_time>?",
        (card["chat_id"], since_ms)).fetchone()[0]


def _just_announced(card, now):
    """刚发过「…也记给主人啦」再紧接着跑 dev card：不让这一条消息自己把计数/时间推过阈值，
    免得先说了「也记给主人啦」又另发一张新卡。只看这张卡上次更新之后、5 分钟内 Odo 发出的最后一条"""
    from .userauth import _text
    row = _db().execute(
        """SELECT message_id, sender_type, msg_type, content, create_time FROM messages
           WHERE chat_id=? AND deleted=0 AND message_id<>?
           ORDER BY create_time DESC LIMIT 1""",
        (card["chat_id"], card["message_id"] or "")).fetchone()
    if not row or row["sender_type"] != "app":
        return None, now
    ct_ms = row["create_time"] or 0
    if ct_ms < (card["updated_at"] or card["sent_at"] or 0) * 1000 or ct_ms < (now - 300) * 1000:
        return None, now
    if not DEV_TALK.search(_text(row["msg_type"], row["content"]) or ""):
        return None, now
    return row["message_id"], min(now, ct_ms // 1000)


def live(chat_id, now=None, *, for_attach=False):
    """这个会话还能接着加行的卡：今天（北京时间）发、还在 30 分钟内、后面不超过 3 条消息、还有没好的。
    原卡滚上去或隔久了返回 None，下一件另发新卡（主人 12-14、12-21）"""
    if not chat_id:
        return None
    now = now or store.now()
    today = (now + 8 * 3600) // 86400 * 86400 - 8 * 3600   # 北京时间今天 0 点
    for card in _db().execute(
            "SELECT * FROM dev_cards WHERE chat_id=? AND message_id IS NOT NULL AND sent_at>=? ORDER BY id DESC LIMIT 1",
            (chat_id, today)).fetchall():
        if not any(r["status"] in OPEN for r in _items(card["id"])):
            continue
        skip_id, check_now = _just_announced(card, now) if for_attach else (None, now)
        if (card["sent_at"] or 0) < check_now - LIVE_MAX_GAP:
            continue
        if _msgs_after(card, skip_id) > LIVE_MAX_MSGS:
            continue
        return card
    return None


def holding(rid, chat_id, now=None):
    """这件已经在这个会话的哪张卡上（还改得动的）：再改这一行就改那张，不因为隔天又发一张重复的"""
    return _db().execute("""SELECT c.* FROM dev_cards c JOIN dev_card_items i ON i.card_id = c.id
                            WHERE i.rid=? AND c.chat_id=? AND c.sent_at>=? ORDER BY c.id DESC LIMIT 1""",
                         (rid, chat_id, (now or store.now()) - LIVE_DAYS * 86400)).fetchone()


def _who(r):
    return r["doer"] or OWNER_NAME


def _pad(name):
    """「交给 Hazel 开发了」「交给主人开发了」：英文结尾的名字后面空一格"""
    return name + (" " if name[-1:].isascii() else "")


def render(card_id):
    rows = _items(card_id)
    n = sum(1 for r in rows if r["status"] in OPEN)
    # 谁在做（主人 12-28）：看还在做的那几件；都能用了、都有结果了就看全部。几件不是同一个人做的，各写在自己那一行
    who = list(dict.fromkeys(_who(r) for r in [r for r in rows if r["status"] in ("pending", "claimed")] or rows))
    mixed = len(who) > 1
    # 交给谁、多快、好了告诉你都写在卡上，回话里就不用再说
    etas = {r["eta"] for r in rows if r["status"] in ("pending", "claimed")}
    same = len(etas) == 1   # 几件快慢不一样，就各写在自己那一行，不因为别的件没有时间就都不说
    eta = f"，一般{e}能好" if same and (e := next(iter(etas))) else ""
    if mixed:
        head = f"都在开发了{eta}，好了告诉你" if n else "这几件都有结果了"
    else:
        name = _pad(who[0] if who else "")
        head = f"交给 {name}开发了{eta}，好了告诉你" if n else f"交给 {name}开发的都有结果了"
    lines = "\n".join(_line(r, not same, mixed) for r in rows if r["status"] in SHOW)
    return {"schema": "2.0", "config": {"enable_forward_interaction": False, "update_multi": True, "summary": {"content": head}},
            "body": {"elements": [{"tag": "markdown", "content": f"<font color='grey'>{head}</font>"},
                                  {"tag": "markdown", "content": lines}]}}


def _line(r, with_eta=False, with_who=False):
    color, word = SHOW[r["status"]]
    out = f"<text_tag color='{color}'>{word}</text_tag> {r['label']}"
    if r["status"] in ("pending", "claimed"):
        more = [f"{_pad(_who(r))}在做"] if with_who else []
        if with_eta and r["eta"]:
            more.append(f"一般{r['eta']}能好")
        if more:
            out += f"（{'，'.join(more)}）"
    if r["tip"] and r["status"] in ("pending", "claimed"):   # 能用了、好了就不用再看临时办法
        out += f"\n<font color='grey'>{r['tip']}</font>"
    if r["instead"] and r["status"] == "dropped":   # 只写「不用开发」会读成被拒，下面写这件事接下来怎么办
        out += f"\n<font color='grey'>{r['instead']}</font>"
    return out


def default_eta(now=None):
    """卡上说的多快：按最近真实需求算（devreq.speed），不是上班时间、样本不够就不说"""
    import datetime
    from . import devreq, workhours
    now = now or store.now()
    s = devreq.speed(now)
    if not s or not workhours.in_work_hours(datetime.datetime.fromtimestamp(now, devreq.BJ)):
        return None
    return s["label"]


def attach(rid, chat_id, label, reply_to=None, flow="odo.devcard", eta="auto", tip=None):
    """把开发需求 rid 放进 chat_id 的进度卡：已经在卡上的改那一行，今天有没好的卡就加一行，没有就发一张新的。返回 (卡片 message_id, 是不是新发的)。
    eta：卡上说多快，"auto" 按最近的开发速度，None 不说（等外部平台、等授权、等别人定规则的）。
    tip：急的话先怎么做，写在这一行下面"""
    from . import devreq, send
    if devreq.get(rid)["doer"]:   # 多快是按我们这边的速度算的，别人做的不说
        eta = None
    elif eta == "auto":
        eta = default_eta()
    label = " ".join((label or "").split())
    tip = " ".join((tip or "").split()) or None
    if not label:
        raise ValueError("缺 --label：对方看得懂的一句话，例如「报价表直接导入」")
    now = store.now()
    c = _db()
    card = holding(rid, chat_id, now) or live(chat_id, now, for_attach=True)
    if card:
        c.execute("INSERT OR REPLACE INTO dev_card_items (card_id, rid, label, added_at, eta, tip) VALUES (?,?,?,?,?,?)",
                  (card["id"], rid, label, now, eta, tip))
        c.execute("UPDATE dev_cards SET updated_at=? WHERE id=?", (now, card["id"]))
        c.commit()
        send.edit_card(card["message_id"], render(card["id"]), flow)
        return card["message_id"], False
    cur = c.execute("INSERT INTO dev_cards (chat_id, sent_at, updated_at) VALUES (?,?,?)", (chat_id, now, now))
    cid = cur.lastrowid
    c.execute("INSERT INTO dev_card_items (card_id, rid, label, added_at, eta, tip) VALUES (?,?,?,?,?,?)",
              (cid, rid, label, now, eta, tip))
    c.commit()
    try:
        res = send.send_message(chat_id, "interactive", render(cid), flow=flow, reply_to=reply_to)
    except Exception:
        c.execute("DELETE FROM dev_card_items WHERE card_id=?", (cid,))
        c.execute("DELETE FROM dev_cards WHERE id=?", (cid,))
        c.commit()
        raise
    c.execute("UPDATE dev_cards SET message_id=? WHERE id=?", (res["message_id"], cid))
    c.commit()
    return res["message_id"], True


def refresh(rid, flow="odo.devcard", chat_id=None):
    """开发需求 rid 状态变了：把放着它的卡都改一遍（给了 chat_id 只改这个会话的）。改不了（过了 14 天、被删）就算了，不影响开发需求本身"""
    from . import send
    out = []
    for card in _db().execute("""SELECT c.* FROM dev_cards c JOIN dev_card_items i ON i.card_id = c.id
                                 WHERE i.rid=? AND c.message_id IS NOT NULL AND (? IS NULL OR c.chat_id=?)""",
                              (rid, chat_id, chat_id)).fetchall():
        try:
            send.edit_card(card["message_id"], render(card["id"]), flow)
            out.append(card["message_id"])
        except Exception:  # noqa: BLE001  edit_card 已经把失败记进 sends
            pass
    return out


def reopen(rid, chat_id, flow="odo.devcard"):
    """上线后又要开发（主人 12-20）：这次提的人（chat_id）卡上退回「开发中」，上一轮的临时办法、多快都不作数；
    别人的卡留在「能用了」，他们要的已经有了。chat_id 为空就是没人在等，谁的卡都不退"""
    c = _db()
    c.execute("UPDATE dev_card_items SET hold=1 WHERE rid=?", (rid,))
    if chat_id:
        c.execute("""UPDATE dev_card_items SET hold=NULL, tip=NULL, eta=NULL
                     WHERE rid=? AND card_id IN (SELECT id FROM dev_cards WHERE chat_id=?)""", (rid, chat_id))
    c.commit()
    return refresh(rid, flow)


def new_doer(rid, flow="odo.devcard"):
    """换人开发了（devreq.set_doer）：原来说的多快不作数，几个人的卡都跟着改（不提醒对方）"""
    c = _db()
    c.execute("UPDATE dev_card_items SET eta=NULL WHERE rid=?", (rid,))
    c.commit()
    return refresh(rid, flow)


def set_tip(rid, tip, chat_id, flow="odo.devcard"):
    """补改某一件的「急的话先怎么做」，只改 chat_id 这个会话的原卡（不提醒对方）。
    同一件几个人都要时各有各的卡，这句是跟其中一个人说的，不写到别人卡上"""
    c = _db()
    c.execute("UPDATE dev_card_items SET tip=? WHERE rid=? AND card_id IN (SELECT id FROM dev_cards WHERE chat_id=?)",
              (" ".join((tip or "").split()) or None, rid, chat_id))
    c.commit()
    return refresh(rid, flow, chat_id)


def labels():
    """每件开发需求在进度卡上的那句话 {rid: label}，几张卡都有的取最近一张。平台「开发」栏拿它对上卡片（主人 12-20）"""
    return {r["rid"]: r["label"] for r in _db().execute("SELECT rid, label FROM dev_card_items ORDER BY added_at, card_id").fetchall()}


def held(rid):
    """这件在哪几个会话的卡上 {chat_id: 那张卡上的说法}，先发的在前"""
    return {r["chat_id"]: r["label"] for r in _db().execute(
        """SELECT c.chat_id, i.label FROM dev_card_items i JOIN dev_cards c ON c.id = i.card_id
           WHERE i.rid=? ORDER BY c.id""", (rid,)).fetchall()}


def on_card(rid, chat_id=None):
    """在不在卡上；给了 chat_id 只看这个会话的"""
    got = held(rid)
    return chat_id in got if chat_id else bool(got)


def set_instead(rid, text, flow="odo.devcard", refresh_now=True, chat_id=None):
    """不用开发的这件：卡上那一行下面写他这件事接下来怎么办（对方看得懂的一句），改原卡（不提醒对方）。
    不给 chat_id 就是几个人的卡都写（整件不做了），给了只写这个会话的"""
    c = _db()
    c.execute("""UPDATE dev_card_items SET instead=? WHERE rid=?
                 AND (? IS NULL OR card_id IN (SELECT id FROM dev_cards WHERE chat_id=?))""",
              (" ".join((text or "").split()) or None, rid, chat_id, chat_id))
    c.commit()
    return refresh(rid, flow, chat_id) if refresh_now else []


def missing(r):
    """这件还欠一张进度卡：还没好、记了会话、从没上过卡。登记的会话没发卡就结束，或者登记和回人的不是同一个会话，
    后面回他的会话只看得到 dev show / list，所以在那儿提醒（主人 12-08：同事收到的还是「已经交给主人开发了」那段字）。
    提的人是主人自己的不算"""
    import os
    if r["status"] not in ("pending", "claimed") or not r["chat_id"] or (r["created_at"] or 0) < SINCE:
        return False
    if r["chat_id"] in {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}:
        return False
    return not _db().execute("SELECT 1 FROM dev_card_items WHERE rid=?", (r["id"],)).fetchone()


def hint(chat_id, rid=None):
    """dev add / plus 返回里提醒 Codex 这次怎么说（试写时只看得到这段，不一定翻手册，所以说全）。
    临时办法两种情况都只写在卡上（--tip）：能用了卡上自动不显示，写在文字里会一直挂着过时的话（主人 12-18）"""
    tail = f"交给{OWNER_NAME}、多快、好了告诉你都写在卡上，不再说，也不提卡片；要等外部平台、等授权、等别人定规则的 dev card 加 --no-eta"
    if live(chat_id) or (rid and holding(rid, chat_id)):
        return (f"这个会话已经有交给{OWNER_NAME}的事还没好：这件只回一句。他新提了一件事，回「…这个也记给{OWNER_NAME}啦」，几个字点出是哪件；"
                f"他是在交代做法、定分工、补条件，都写进 --label，文字里一条都不念回去，也不说记给{OWNER_NAME}了，"
                "只回「好～」加他想不到的那句（改好后你给他什么、手上哪几件先不动），没有就只回「好～」。"
                "现在办不了、为什么办不了、急的话怎么先自己做，都不写进文字：做好以后这些话就过时了，发出去的文字不会跟着变。"
                "回完跑 dev card <id> --label …（对方看得懂的一句话）--tip …（急的话先自己怎么做，一句，没有就不带）--reply-to <你那条>，"
                "会加进原来那张卡（改卡不提醒对方），能用了 tip 自动不显示。同一轮还有别的事要回他的，别的事照常回。" + tail)
    return ("这次不单独回话，只发开发进度卡：dev card <id> --label …（对方看得懂的一句话）--tip …（急的话先自己怎么做，一句，"
            "例如「急着看可以先在邮箱里搜客户名」）。卡片默认引用他起因那条，他看得到。"
            f"同一轮还有别的事要回他的，别的事照常发文字，开发这件不写进去（不说交给{OWNER_NAME}、多久能好），回完再发卡。" + tail)


# 回话里在说「交给主人开发了」（同一条还要回别的事时，Codex 容易把开发这件也写成文字、不发卡）
_OWNER = re.escape(OWNER_NAME)
DEV_TALK = re.compile(rf"交给.{{0,8}}{_OWNER}|{_OWNER}.{{0,6}}(开发|在做|在修)|(在|去|交给.{{0,8}})开发|开发(中|了|好|老大)")


def owed(chat_id):
    """这个会话里还欠进度卡的开发需求（missing），老的在前"""
    if not chat_id:
        return []
    rows = _db().execute("SELECT * FROM dev_requests WHERE chat_id=? AND status IN ('pending','claimed') ORDER BY id",
                         (chat_id,)).fetchall()
    return [r for r in rows if missing(r)]


def gate(a, text):
    """Codex 给同事发文字前：这个会话还欠进度卡的，开发这件不写进文字，回完发卡。
    今天的卡还开着（live）的照常能说「这个也记给主人啦」，不拦。返回欠卡的那几件的提醒，发完附在结果里；没欠的返回 None"""
    from . import owner
    to = getattr(a, "to", None)
    if owner.current() != "codex" or not to:
        return None
    rows = owed(to)
    if not rows:
        return None
    ids = "、".join(f"#{r['id']}" for r in rows)
    cmd = f"python3 -m odo dev card {rows[0]['id']} --label …（对方看得懂的一句话）--tip …（急的话先自己怎么做，没有就不带）"
    if not live(to) and not getattr(a, "style_ok", False) and DEV_TALK.search(text or ""):
        store.log_send(receive_id=to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text",
                       content="", flow=getattr(a, "flow", None), asks=0, error="dev_card_owed")
        print(f"没发：开发需求 {ids} 还没给他发过进度卡。交给{OWNER_NAME}、多久能好、好了告诉你都写在卡上，文字里不说："
              f"把开发这件从这条删掉，别的事照常发；发完跑 `{cmd}`（几件就各跑一次，第二件起自动加进同一张卡）。"
              "这条确实不是在说开发进度（例如「开发信」），加 --style-ok 再发。", file=sys.stderr)
        sys.exit(5)
    return f"开发需求 {ids} 还没给他发过进度卡：发完这条接着跑 `{cmd}`" + (
        "；刚才发的进度卡还在底部，会加进原卡、不提醒他" if live(to) else "")
