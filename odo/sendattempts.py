"""发到一半断了的消息（主人 12-01：同一句给同一个人发了两条）。

消息到了飞书、还没记进 sends 进程就没了（强杀、断电）或请求超时，防重复（send.find_repeat）只看 sends，看不到它；
auto_uuid 只认一字不差的重发，改了措辞就拦不住。所以发之前在 send_attempts 记一行，有了结果就删，留下来的就是没下文的。
下次给同一个会话发、或服务启动时，先去飞书核对：发到了的补记进 sends，后面的防重复照常认得它。
只管走发送锁的（命令行发的）：拿着锁还看得到的一定没在发。CRM 后端走 /hub/send 的不记。
"""
import difflib
import json

from . import store

WINDOW = 3000   # 秒：过了就不再管
LOST = 120      # 秒：这么久还没在飞书查到，就当没发到，不用每次都去查
RATIO = 0.95    # 飞书读回来的正文会重新排版，按去掉标点后的文字比
SKEW = 5        # 秒：本机和飞书的钟差
UNSURE = {2200, 230049}   # 飞书报了错、消息却可能已经送到：内部错误（报 2200 其实到了，重发会成两条）、正在发送中


def begin(log):
    from . import owner
    row = {k: log[k] for k in ("receive_id", "receive_id_type", "msg_type", "content", "identity", "flow", "asks", "reply_to")}
    row.update(owner=owner.current(), run_id=store.current_run(), at=store.now())
    return store.db().execute(f"INSERT INTO send_attempts({', '.join(row)}) VALUES({', '.join('?' * len(row))})",
                              tuple(row.values())).lastrowid


def end(attempt_id):
    if attempt_id:
        store.db().execute("DELETE FROM send_attempts WHERE id=?", (attempt_id,))


def unsure(err):
    """这个报错说不准到底发没发到：超时、断连、网关 5xx、飞书内部错误。飞书明确说没发成的返回 False"""
    from .feishu import FeishuError
    return not isinstance(err, FeishuError) or err.code in UNSURE or err.code in range(500, 600)


def failed(attempt_id, err):
    """飞书明确说没发成的才删；说不准的留着，下次发之前先去飞书核对"""
    if not unsure(err):
        end(attempt_id)


def _same(att, item):
    from .send import _NUM_RX, _norm
    from .userauth import _text
    if item.get("msg_type") != att["msg_type"]:
        return False
    content = (item.get("body") or {}).get("content") or ""
    try:
        got, want = json.loads(content), json.loads(att["content"])
    except ValueError:
        return False
    if not isinstance(got, dict) or not isinstance(want, dict):
        return False
    if att["msg_type"] not in ("text", "post", "interactive"):
        keys = {k: v for k, v in want.items() if k.endswith("_key")}
        return bool(keys) and all(got.get(k) == v for k, v in keys.items())
    a = _norm(_text(att["msg_type"], att["content"]))
    texts = [_text(att["msg_type"], content)]
    if got.get("content_v2"):  # 富文本原来的 md 段，content 里会被拆碎
        texts.append(_text("post", {"title": got.get("title") or "", "content": got["content_v2"]}))
    for b in map(_norm, texts):
        if a and b and _NUM_RX.findall(a) == _NUM_RX.findall(b) and difflib.SequenceMatcher(None, a, b).ratio() >= RATIO:
            return True
    return False


def _since(att, chat_id, since):
    """这个群 since 之后的消息；回的那条属于话题的，再加上话题里的（按会话列不返回话题里的回复）"""
    from .send import client
    yield from client().iter_messages(chat_id, since)
    if not att["reply_to"]:
        return
    thread = (client().get_message(att["reply_to"]) or {}).get("thread_id")
    if not thread:
        return
    for item in client().iter_thread(thread):   # 从新到旧
        if int(item.get("create_time") or 0) < since * 1000:
            return
        yield item


def _landed(att):
    """去飞书看到底发到没有；返回那条消息，没查到返回 None"""
    from .send import _targets
    chats = [t for t in _targets(att["receive_id"]) if t.startswith("oc_")]
    if not chats:
        return None
    since = att["at"] - SKEW
    for item in _since(att, chats[0], since):
        if (item.get("sender") or {}).get("sender_type") != "app" or item.get("deleted"):
            continue
        if int(item.get("create_time") or 0) < since * 1000 or not _same(att, item):
            continue
        if not store.db().execute("SELECT 1 FROM sends WHERE message_id=? LIMIT 1", (item["message_id"],)).fetchone():
            return item
    return None


def settle(to=None, msg_type=None, content_str=None):
    """核对没下文的，发到了的补记进 sends（要拿着发送锁）。补上的正是现在要发的这条就返回它，否则 None。
    to 不传就全核对一遍（服务启动时）。"""
    c = store.db()
    c.execute("DELETE FROM send_attempts WHERE at < ?", (store.now() - WINDOW,))
    rows = c.execute("SELECT * FROM send_attempts ORDER BY id").fetchall()
    if rows and to:
        from .send import _targets
        targets = _targets(to)
        rows = [r for r in rows if r["receive_id"] in targets]
    done = None
    for att in rows:
        same = bool(to) and (att["msg_type"], att["content"]) == (msg_type, content_str)
        if not same and to and store.now() - att["at"] > LOST:
            continue
        try:
            item = _landed(att)
        except Exception:
            continue  # 飞书这会儿查不了，原样重发还有 auto_uuid 兜着
        if not item:
            continue
        log = {k: att[k] for k in att.keys() if k not in ("id", "at")}
        data = {"message_id": item["message_id"], "chat_id": item.get("chat_id")}
        store.log_send(**data, sent_at=int(item["create_time"]) // 1000, **log)
        store.upsert_message({**item, "body": {"content": att["content"]}})
        end(att["id"])
        if item.get("thread_id"):
            data["thread_id"] = item["thread_id"]
        from . import reactions
        reactions.after_send(data["chat_id"], att["reply_to"])
        if same:
            done = data
    return done


def recover():
    """服务启动时：上一个容器发到一半断了的补记上"""
    import fcntl
    import os
    from . import drain
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "send.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with drain.hold():
            settle()
