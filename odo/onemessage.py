"""替人找同一个人办同一件事，对方那边只留一条写全的消息。

同事让 Odo 找另一位同事办一件事，几分钟里她改了几次，Odo 就追发了几条，每条只写变的那一点，
后几条连替谁、哪件事都没提，对方要自己把几句拼起来。所以要接着改原来那条，
不一条条割裂地发，不然对方没有上下文。

手册早写了「没读就编辑、读了撤回重发」，但发送这一层只认 --reply-to，不知道哪几条说的是同一件事：四条里只有第三条被拦过，
提示还写着「原样再发一次就放行」。回放近 14 天：替人私聊第三个人 439 条，46 条是对方还没回话又追发的（一天三条左右）。

  gate    替同一个人（或带着同一个单号）找同一位同事，WINDOW 内发过、他还没回话：不发，把前面几条和读没读列出来
  update  send-note --update om_… ：给写全的新版。最新那条没读就原地改，读过就发新版；其余几条撤掉，他那边只剩一条
          旧版里的单号、款号、替谁办的，新版漏了先不发（不要了的写 --dropped）
只管 Codex 私聊第三个人；他回过话（文字，或 ❌、DONE 这类当答复的表情）就是在来回聊，不归这里管。带按钮的卡不算。
"""
import datetime
import os
import re
import sys

from . import store

AGENTS = ("reply", "group", "todo")
MANY = re.compile(r"\s*\d+ 件$")   # 几件在办合在一轮办的，运行记录写「小禾 3 件」
WINDOW = 12 * 3600   # 隔天的提醒是另一回事（手册：短催一句），不合进来
# 系统自己发的固定通知（请人点验证这类），不是一句句找他说的话，不拿来合。自己的业务有这种固定通知的，把它的 flow 加进来
NOTICE_FLOWS = ("odo.web_read_verify",)
# 这些表情是答复，不只是「看到了」：办好了、不行、没看懂。贴了就当他回过话
ANSWER_EMOJI = ("DONE", "CheckMark", "CrossMark", "No", "ThumbsDown", "MinusOne", "ERROR", "THINKING", "WHAT", "Shrug")
# 对着旧消息说的话：他手上只剩新版，看不懂「刚才」指什么
_DELTA = re.compile(r"刚才|刚刚(?:说|发|问)|更正|纠正一下|补充一下|更新一下|说错了|(?:上|前)(?:面|一)条|(?:上面|前面|之前)(?:那条|那句|说的|问的|发的|写的)"
                    r"|原单(?:就)?不用|不用(?:再)?加(?:啦|了|进)")


class OneMessageError(ValueError):
    """这条现在不能这样发，没发也没改"""


def _ids(chat_id, open_id=None):
    out = {x for x in (chat_id, open_id) if x}
    if out:
        marks = ",".join("?" * len(out))
        for r in store.db().execute(f"SELECT chat_id, peer_open_id FROM chats WHERE chat_id IN ({marks}) OR peer_open_id IN ({marks})",
                                    (*out, *out)).fetchall():
            out |= {x for x in (r["chat_id"], r["peer_open_id"]) if x}
    return out


def requester(run_id):
    """这一轮在替谁办事：他的 chat_id / open_id；群里叫的是那个群；看不出来返回空"""
    if not run_id:
        return set()
    from . import runs
    r = runs.db().execute("SELECT agent, subject, chat_id, todo_ids FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    if not r or r["agent"] not in AGENTS:
        return set()
    if r["agent"] != "todo":
        return _ids(r["chat_id"])
    todos = runs.todos_of(r)
    if todos:
        return set().union(*(_ids(t["chat_id"], t["for_open_id"]) for t in todos))
    ou = named(MANY.sub("", r["subject"] or ""))   # 没记编号的几件合办，只剩名字
    return _ids(None, ou) if ou else set()


def named(who):
    """在办里写的名字是谁（open_id）：「小禾」「老周（Zhou）」对得上「小禾（Hazel/禾禾）」「老周（Zhou/周周）」。
    先比本名，再比各种叫法；对不上唯一一个人（同名、只写「运营」）返回 None，不猜"""
    from . import style
    who = (who or "").strip()
    if not who or who.startswith("#"):
        return None
    first = lambda s: re.split(r"[（(/、,，\s]", (s or "").strip())[0].lower()   # noqa: E731
    users = store.db().execute("SELECT open_id, name, en_name FROM users WHERE COALESCE(name, '')<>''").fetchall()
    want = {x.lower() for x in style.names_of(who)}
    for same in (lambda u: u["name"] == who, lambda u: first(u["name"]) == first(who),
                 lambda u: want & {x.lower() for n in (u["name"], u["en_name"]) for x in style.names_of(n)}):
        hit = {u["open_id"] for u in users if same(u)}
        if hit:
            return hit.pop() if len(hit) == 1 else None
    return None


def _names(ids):
    """替谁办的，各种叫法；群和主人本人不算（转告的话里不写主人说）"""
    from . import send, style
    if send._is_owner(ids):
        return set()
    out = set()
    for i in ids:
        u = store.user(i) if i.startswith("ou_") else None
        if u and u.get("name"):
            out |= style.names_of(u["name"])
    return out


def _behalf(olds, run_id):
    """这几条是替谁找他的。先看原来几条是哪轮替谁发的：转交、在办叫起来的这一轮，对象写的常是收消息的人自己"""
    him = set().union(*(_ids(o["chat_id"]) for o in olds))
    who = [r for r in (requester(o["run_id"]) for o in olds) if r and not r & him]
    if not who:
        mine = requester(run_id)
        who = [mine] if mine and not mine & him else []
    return set().union(*(_names(r) for r in who))


def _codes(text):
    """单号、款号；网址里的不算"""
    from .ownership import CODE_RX, SKU_RX
    t = re.sub(r"https?://\S+", " ", text or "")
    return list(dict.fromkeys(CODE_RX.findall(t) + SKU_RX.findall(t)))


def _answered_at(chats, opens):
    """他最近一次回话（秒）：文字，或当答复的表情"""
    c = store.db()
    cm, om, em = (",".join("?" * len(x)) for x in (chats, opens, ANSWER_EMOJI))
    said = c.execute(f"SELECT MAX(create_time) FROM messages WHERE chat_id IN ({cm}) AND sender_type='user' AND COALESCE(deleted,0)=0",
                     sorted(chats)).fetchone()[0]
    faced = c.execute(f"""SELECT MAX(x.action_time) FROM msg_reactions x JOIN sends s ON s.message_id=x.message_id
                          WHERE s.chat_id IN ({cm}) AND x.operator_id IN ({om}) AND x.emoji_type IN ({em}) AND COALESCE(x.deleted,0)=0""",
                      (*sorted(chats), *sorted(opens), *ANSWER_EMOJI)).fetchone()[0]
    return max(int(said or 0), int(faced or 0)) // 1000


def find_open(to, text, run_id, now=None):
    """替同一个人（或同一个单号）找他、他还没回话的那几条，旧的在前；不归这里管返回 []。
    每条 {message_id, sent_at, kind, text（改过的取最新一版）}"""
    from . import runs
    from .ownership import CODE_RX, _person
    from .userauth import _text
    who = _person(to)
    mine = requester(run_id)
    if not who or not who[0] or not mine or mine & (who[0] | who[1]):
        return []
    chats, opens = who
    since = max(int(now or store.now()) - WINDOW, _answered_at(chats, opens))
    runs.db()
    marks = ",".join("?" * len(chats))
    rows = store.db().execute(f"""
        SELECT s.message_id, s.msg_type, s.content, s.sent_at, s.run_id FROM sends s LEFT JOIN messages m ON m.message_id=s.message_id
        WHERE s.chat_id IN ({marks}) AND s.sent_at >= ? AND s.error IS NULL AND s.message_id IS NOT NULL AND s.run_id IS NOT NULL
          AND s.msg_type IN ('text', 'post', 'interactive') AND COALESCE(s.flow, '') NOT LIKE '%.edit' AND COALESCE(m.deleted, 0)=0
          AND COALESCE(s.flow, '') NOT IN ({','.join('?' * len(NOTICE_FLOWS))})
          AND NOT EXISTS (SELECT 1 FROM sends x WHERE x.message_id=s.message_id AND x.msg_type='recall' AND x.error IS NULL)
        ORDER BY s.id""", (*sorted(chats), since, *NOTICE_FLOWS)).fetchall()
    codes, out, by_run = set(CODE_RX.findall(text or "")), [], {}
    for r in rows:
        if '"button"' in (r["content"] or ""):
            continue
        if r["run_id"] not in by_run:
            by_run[r["run_id"]] = requester(r["run_id"])
        theirs = by_run[r["run_id"]]
        if not theirs or theirs & (chats | opens):   # 跟他本人聊的，不是替人找他
            continue
        last = store.db().execute("""SELECT msg_type, content FROM sends WHERE message_id=? AND error IS NULL
                                     AND msg_type IN ('text', 'post', 'interactive') ORDER BY id DESC LIMIT 1""", (r["message_id"],)).fetchone()
        old = _text(last["msg_type"], last["content"])
        if theirs & mine or codes & set(CODE_RX.findall(old)):
            out.append({"message_id": r["message_id"], "sent_at": r["sent_at"], "kind": r["msg_type"], "text": old})
    return out


def _seen(om):
    """读过没有：贴了表情就是读过"""
    from . import send
    return bool(store.db().execute("SELECT 1 FROM msg_reactions WHERE message_id=? AND operator_type='user' LIMIT 1", (om,)).fetchone()) \
        or send.read_by_anyone(om)


def _hm(sec):
    return datetime.datetime.fromtimestamp(sec, datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M")


def _who_label(names):
    return min((n for n in names), key=lambda n: (not re.fullmatch(r"[A-Za-z]+", n), len(n)), default="")


def _held(hits, names):
    from . import send
    lines = []
    for h in hits[-5:]:
        body = re.sub(r"\s+", " ", send._plain(h["text"])).strip()
        lines.append(f"- {_hm(h['sent_at'])} {'读过' if _seen(h['message_id']) else '没读'}（{h['message_id']}）「{body[:300]}」")
    label = _who_label(names)
    return (f"没发：{'替 ' + label + ' ' if label else ''}找他的事，前面已经发过 {len(hits)} 条，他还没回话（北京时间）：\n" + "\n".join(lines) + "\n"
            "一件事在他那边只留一条写全的，别一句一句往上加，他看不出前后是一回事。\n"
            "- 同一件事（加了东西、改了要求、换了单号都算）：把现在的全貌重写成一条，替谁、什么事、各是哪张单哪几款、要他办什么，"
            "已经作废的要求直接不写，也不提「刚才」「不用了」。同一条命令换上新文字，再加 "
            + " ".join(f"--update {h['message_id']}" for h in hits)
            + "；没读的系统原地改，读过的发新版、撤旧的，不用自己 edit-note / recall。还有几步马上要办（提审、拿单号），先办完再一起写进去\n"
            "- 整件事不用他了：recall 掉，不另发\n"
            "- 真的是另一件事：加 --separate \"哪件事\"，话里也写清是哪件")


def gate(a, text):
    """send-note / send-text / send-card 发之前"""
    from . import owner
    to = getattr(a, "to", None)
    if not to or owner.current() != "codex" or os.environ.get("ODO_DEFERRED") == "1" or getattr(a, "update", None):
        return
    hits = find_open(to, text, store.current_run())
    if not hits:
        return
    why, delta = (getattr(a, "separate", None) or "").strip(), _DELTA.search(text or "")
    if len(why) >= 4 and not delta:
        return
    store.log_send(receive_id=to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text", content=(text or "")[:2000],
                   flow=getattr(a, "flow", None), asks=0, error="one_message: " + ",".join(h["message_id"] for h in hits))
    msg = _held(hits, _names(requester(store.current_run())))
    if why and delta:
        msg += f"\n写了 --separate，话里却有「{delta.group(0)}」，是接着前面说的，用 --update"
    print(msg, file=sys.stderr)
    sys.exit(5)


def _check_text(text, olds, names, dropped):
    """新版写全了没有"""
    delta = _DELTA.search(text)
    if delta:
        raise OneMessageError(f"没发：新版里有「{delta.group(0)}」。旧的几条会撤掉或改掉，他只看得到这一条，直接写现在的事")
    lost = [x for x in dict.fromkeys(c for o in olds for c in _codes(o["text"])) if x not in text and x not in (dropped or "")]
    if lost:
        raise OneMessageError(f"没发：前面几条写过 {'、'.join(lost)}，新版里没有。漏了就补上；确实不要了的加 --dropped \"{lost[0]} 为什么不要了\"")
    if names and not any(n in text for n in names):
        raise OneMessageError(f"没发：新版没写替谁办的（{_who_label(names)}）。他只看得到这一条，开头带一句「帮 {_who_label(names)} …」")


def update(a, text):
    """把 a.update 那几条换成一条写全的新版，返回 {message_id, chat_id, updated, recalled…}"""
    from . import owner, send, todos
    if getattr(a, "later_min", None) or getattr(a, "in_thread", False):
        raise OneMessageError("没发：--update 是马上改，不和 --later-min、--in-thread 一起用")
    run_id, want = store.current_run(), list(dict.fromkeys(a.update))
    olds = _load(a.to, want)
    if owner.current() == "codex" and run_id:
        chats = {o["chat_id"] for o in olds}
        opens = {i for c in chats for i in _ids(c) if i.startswith("ou_")}
        if opens and _answered_at(chats, opens) >= olds[0]["sent_at"]:
            raise OneMessageError("没发：他已经回过话了，回的是原来那几条，再改再撤就对不上了。在他那条下面 --reply-to 回一条，点明是哪件事、现在要他办什么")
    names = _behalf(olds, run_id)
    _check_text(send._plain(text) + "\n" + (a.footnote or ""), olds, names, a.dropped)
    c = store.db()
    urgent = [o for o in olds if c.execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='urgent' AND error IS NULL LIMIT 1",
                                           (o["message_id"],)).fetchone()]   # 加急过的不撤，只改（主人 12-16）
    keep = (urgent or olds)[-1]
    seen = _seen(keep["message_id"])
    out = {}
    if urgent or (not seen and _editable(keep)):
        send.check_fresh(run_id, a.to)
        d = send.edit_note(keep["message_id"], text, a.flow, a.footnote, a.identity, "")
        out["how"] = "原地改"
        if urgent and seen:
            out["note"] = "这条加急过，不撤，改的是原消息；他读过旧版，编辑不提醒"
    else:
        keep = None
        with send.replacing(want):   # 先发新的再撤旧的：新的没发成，旧的还在
            d = send.send_note(a.to, text, a.flow, a.footnote, a.identity, a.to_type, a.uuid, None, None)
        out["how"] = "发了新版"
    new, gone, failed = d.get("message_id"), [], []
    for o in olds:
        om = o["message_id"]
        if keep and om == keep["message_id"]:
            continue
        if o in urgent:
            failed.append(f"{om}：加急过的不撤")
            continue
        try:
            send.recall(om, a.flow, reason=f"{send.MERGED_REASON} {new}", force=True)
            gone.append(om)
        except Exception as e:  # noqa: BLE001 —— 新版已经在他那边了，撤不掉只报出来
            failed.append(f"{om}：{e}")
    todos.message_moved(gone, new)
    return {"message_id": new, "chat_id": d.get("chat_id"), **out, **({"recalled": gone} if gone else {}),
            **({"recall_failed": failed, "warning": "新版已经发出去了，别重发"} if failed else {})}


def _load(to, want):
    from . import send
    from .userauth import _text
    c, out, targets = store.db(), [], send._targets(to)
    for om in want:
        r = c.execute("""SELECT message_id, chat_id, msg_type, content, sent_at, run_id FROM sends WHERE message_id=? AND error IS NULL
                         AND msg_type<>'recall' ORDER BY id LIMIT 1""", (om,)).fetchone()
        if not r or r["chat_id"] not in targets:
            raise OneMessageError(f"没发：{om} 不是 Odo 发给他的")
        if r["msg_type"] not in ("text", "post", "interactive") or '"button"' in (r["content"] or ""):
            raise OneMessageError(f"没发：{om} 是文件、图片或带按钮的卡，不能换成文字")
        if c.execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='recall' AND error IS NULL", (om,)).fetchone() \
                or c.execute("SELECT 1 FROM messages WHERE message_id=? AND deleted=1", (om,)).fetchone():
            raise OneMessageError(f"没发：{om} 已经撤回了，--update 里去掉它")
        last = c.execute("""SELECT msg_type, content FROM sends WHERE message_id=? AND error IS NULL
                            AND msg_type IN ('text', 'post', 'interactive') ORDER BY id DESC LIMIT 1""", (om,)).fetchone()
        out.append({"message_id": om, "chat_id": r["chat_id"], "kind": r["msg_type"], "sent_at": r["sent_at"], "run_id": r["run_id"],
                    "text": _text(last["msg_type"], last["content"])})
    return sorted(out, key=lambda o: o["sent_at"])


def _editable(o):
    from . import send
    if store.now() - o["sent_at"] > send.EDIT_WINDOW[o["kind"]] - 600:
        return False
    n = store.db().execute("SELECT COUNT(*) FROM sends WHERE message_id=? AND flow LIKE '%.edit' AND error IS NULL", (o["message_id"],)).fetchone()[0]
    return o["kind"] == "interactive" or n < send.EDIT_MAX
