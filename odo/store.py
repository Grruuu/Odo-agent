"""本地 SQLite：会话、消息、发送记录（身份 / 来源流程）、人。"""
import contextlib
import html
import json
import os
import re
import sqlite3
import threading
import time

from .config import DATA_DIR, DB_PATH

SCHEMA = """
-- 晚点发（later.py）：--later-min 排着的，一件一件说的下一件、一轮要发给好几个人的
CREATE TABLE IF NOT EXISTS deferred_sends (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cmd         TEXT,        -- send-note / send-card
    to_id       TEXT,
    chat_id     TEXT,
    params      TEXT,        -- 发送参数 JSON（正文已内联，不依赖临时文件）
    owner       TEXT,        -- 排队的会话（到点照这个身份发）
    preview     TEXT,
    due_at      INTEGER,
    created_at  INTEGER,
    status      TEXT,        -- queued / sending / sent / skipped / failed / canceled
    result      TEXT,
    done_at     INTEGER
);
-- 日报周报：Odo 生成的早报 / 待办 / 周报 / 带教，
-- 只存这里给主人看，用来总结后续要加进 Odo 的功能；不发飞书
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job          TEXT,       -- 哪个任务出的：ops-morning / todo-scan / weekly-review / teach …
    kind         TEXT,       -- daily / weekly / other
    title        TEXT,
    for_name     TEXT,       -- 原本是给谁的
    for_open_id  TEXT,
    body         TEXT,       -- markdown（飞书 lark_md 子集）
    by_owner     TEXT,       -- 哪个会话写的（codex / claude:…）
    created_at   INTEGER
);
-- 在办事项（todos.py）：没当场办完的事，一件一条；到点代回进程叫 Codex 回头看
CREATE TABLE IF NOT EXISTS todos (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    title              TEXT,     -- 什么事
    for_name           TEXT,     -- 谁提的（办完要告诉的人）
    for_open_id        TEXT,
    chat_id            TEXT,     -- 回报到哪个会话
    source_message_id  TEXT,
    system             TEXT,     -- crm / oms …（空 = 还没归到哪个系统）
    waiting_on         TEXT,     -- 等谁 / 等什么
    done_when          TEXT,     -- 怎样算办完
    next_at            INTEGER,  -- 下次回头看（unix 秒）
    status             TEXT,     -- open / done / dropped
    result             TEXT,     -- 闭环结果或不办的原因
    by_owner           TEXT,
    created_at         INTEGER,
    updated_at         INTEGER,
    closed_at          INTEGER,
    checking_until     INTEGER,  -- 代回进程认领到几点（正在看）
    checks             INTEGER,  -- 到点看过几次
    goal               TEXT,     -- 最终要办成什么（要资料，其实是为了写策划案）
    deliver_to         TEXT,     -- 结果最终给谁（可能不是提的人）
    parent_id          INTEGER,  -- 拆开的子项挂在哪件下面
    asked              TEXT,     -- 为这件事问过他的消息（JSON 的 om_ 列表，todo note --asked）；改成等别的就清空
    parked_at          INTEGER,  -- 搁着：不再追问，他一回就接着办
    watch              TEXT,     -- 等谁在哪个群说话（JSON，todo --watch）：他一说就把这件提前叫起来
    anytime            INTEGER,  -- 1：下班后、夜里到点也跑，只自查、办单，不找人
    escalated_at       INTEGER,  -- 货 / 钱的事问了几天没回，报给主人的时间
    due_at             INTEGER,  -- 明确日期：对方答应的日子、档期、预计送达日（todo --due）；没有的挂久了自动清掉
    kind               TEXT      -- 事类（triage.KINDS：ship / exec / coord / query / dev / ack，决定自动判急与权限）
);
CREATE INDEX IF NOT EXISTS idx_todos_open ON todos(status, next_at);
CREATE TABLE IF NOT EXISTS todo_logs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    todo_id   INTEGER,
    at        INTEGER,
    by_owner  TEXT,
    kind      TEXT,              -- add / note / done / dropped / auto
    text      TEXT
);
CREATE INDEX IF NOT EXISTS idx_todo_logs ON todo_logs(todo_id, at);
CREATE TABLE IF NOT EXISTS chats (
    chat_id        TEXT PRIMARY KEY,
    chat_mode      TEXT,             -- p2p / group
    name           TEXT,
    avatar         TEXT,
    peer_open_id   TEXT,             -- 单聊对方
    source         TEXT,             -- send / group_list / manual / env
    added_at       INTEGER,
    info_at        INTEGER,          -- 上次刷新会话信息
    synced_at      INTEGER,
    last_error     TEXT,
    dissolved_at   INTEGER           -- 群解散了：不再同步，聊天记录留着
);
CREATE TABLE IF NOT EXISTS messages (
    message_id   TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL,
    msg_type     TEXT,
    create_time  INTEGER,            -- 毫秒
    update_time  INTEGER,
    sender_type  TEXT,               -- app / user / system
    sender_id    TEXT,
    content      TEXT,
    mentions     TEXT,
    parent_id    TEXT,
    root_id      TEXT,
    thread_id    TEXT,               -- 在哪个话题里（omt_…）；不在话题里是空
    deleted      INTEGER DEFAULT 0,
    updated      INTEGER DEFAULT 0,
    raw          TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, create_time);
-- 消息被编辑前的旧内容（主人 11-24：自己的库要留住飞书上已经改掉 / 撤回的东西）。撤回不进这里：撤回时 messages 里的原文原样保留，只标 deleted
CREATE TABLE IF NOT EXISTS message_edits (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id   TEXT NOT NULL,
    content      TEXT,
    raw          TEXT,
    replaced_at  INTEGER,           -- 毫秒，被新内容替换的时间
    saved_at     INTEGER            -- 秒，Odo 看到这次改动的时间（同步有间隔，会比 replaced_at 晚）
);
CREATE INDEX IF NOT EXISTS idx_message_edits ON message_edits(message_id);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender_id, create_time);
CREATE TABLE IF NOT EXISTS sends (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id       TEXT,
    chat_id          TEXT,
    receive_id       TEXT,
    receive_id_type  TEXT,
    msg_type         TEXT,
    content          TEXT,
    identity         TEXT,           -- 这次 Odo 用的身份
    flow             TEXT,           -- 由哪个流程发的
    asks             INTEGER,        -- 1 = 这条在向对方提问，对方回答时 Odo 挂 Typing
    sent_at          INTEGER,
    error            TEXT
);
CREATE INDEX IF NOT EXISTS idx_sends_message ON sends(message_id);
-- 正在发、还不知道结果的：发之前记一行，有了结果就删（sendattempts.py）
CREATE TABLE IF NOT EXISTS send_attempts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    receive_id       TEXT,
    receive_id_type  TEXT,
    msg_type         TEXT,
    content          TEXT,
    identity         TEXT,
    flow             TEXT,
    asks             INTEGER,
    reply_to         TEXT,
    owner            TEXT,
    run_id           TEXT,
    at               INTEGER
);
CREATE TABLE IF NOT EXISTS users (
    open_id     TEXT PRIMARY KEY,
    name        TEXT,
    en_name     TEXT,
    avatar      TEXT,
    source      TEXT,                -- contact / member
    updated_at  INTEGER
);
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
-- 带按钮的选择卡片：发出时登记，点击后记下结果，交给发起的流程
CREATE TABLE IF NOT EXISTS choice_cards (
    message_id    TEXT PRIMARY KEY,
    chat_id       TEXT,
    flow          TEXT,
    question      TEXT,
    options       TEXT,             -- [{label, value}]
    card          TEXT,             -- 发出时的卡片 JSON
    allowed       TEXT,             -- 允许点击的 open_id 列表，空 = 不限
    notify_url    TEXT,
    status        TEXT,             -- open / chosen
    chosen_index  INTEGER,
    chosen_label  TEXT,
    chosen_value  TEXT,
    operator      TEXT,
    chosen_at     INTEGER,
    created_at    INTEGER,
    multi         INTEGER DEFAULT 0 -- 1 = 多人报名/表态卡：每人各记一票，按钮不消失
);
CREATE TABLE IF NOT EXISTS choice_votes (
    message_id    TEXT NOT NULL,
    operator      TEXT NOT NULL,
    chosen_index  INTEGER NOT NULL,
    chosen_label  TEXT NOT NULL,
    chosen_value  TEXT NOT NULL,
    chosen_at     INTEGER NOT NULL,
    PRIMARY KEY (message_id, operator)
);
CREATE TABLE IF NOT EXISTS card_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT,
    operator    TEXT,
    value       TEXT,
    result      TEXT,               -- chosen / already / denied / unknown
    at          INTEGER
);
-- 以用户身份查消息：令牌、授权请求、每次查询的记录
CREATE TABLE IF NOT EXISTS user_tokens (
    open_id             TEXT PRIMARY KEY,
    access_token        TEXT,
    refresh_token       TEXT,
    expires_at          INTEGER,
    refresh_expires_at  INTEGER,
    scope               TEXT,
    updated_at          INTEGER
);
CREATE TABLE IF NOT EXISTS auth_states (
    state         TEXT PRIMARY KEY,
    open_id       TEXT,
    created_at    INTEGER,
    used_at       INTEGER,
    result        TEXT,
    redirect_uri  TEXT,
    scope         TEXT
);
CREATE TABLE IF NOT EXISTS query_results (   -- 每张发出的查询结果卡片（页面上隐藏内容）
    message_id  TEXT PRIMARY KEY,
    query_id    INTEGER
);
-- 处理中挂在对方消息上的 Typing 表情
CREATE TABLE IF NOT EXISTS typing (
    message_id   TEXT PRIMARY KEY,
    chat_id      TEXT,
    reaction_id  TEXT,
    flow         TEXT,
    started_at   INTEGER,
    expires_at   INTEGER,
    stopped_at   INTEGER,
    stop_reason  TEXT,              -- replied / done / error / timeout / manual
    attempts     INTEGER DEFAULT 0,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS idx_typing_open ON typing(stopped_at, chat_id);
-- 对方情绪明显时挂的表情（挂上不撤，一条消息最多一个）
CREATE TABLE IF NOT EXISTS emotions (
    message_id   TEXT PRIMARY KEY,
    emoji_type   TEXT,
    reaction_id  TEXT,
    rule         TEXT,
    pure         INTEGER,          -- 1 = 纯情绪消息，表情就是回复，流程不用再回
    at           INTEGER
);
-- 消息上的表情回应（来自长连接事件和同步），每人每种表情一条
CREATE TABLE IF NOT EXISTS msg_reactions (
    message_id     TEXT,
    emoji_type     TEXT,
    operator_type  TEXT,            -- app / user
    operator_id    TEXT,            -- app_id 或 open_id
    action_time    INTEGER,         -- 毫秒
    deleted        INTEGER DEFAULT 0,
    PRIMARY KEY (message_id, emoji_type, operator_id)
);
-- Odo 发的消息谁读了（只有 7 天内的能查）
CREATE TABLE IF NOT EXISTS msg_reads (
    message_id  TEXT,
    open_id     TEXT,
    read_at     INTEGER,            -- 毫秒
    PRIMARY KEY (message_id, open_id)
);
CREATE TABLE IF NOT EXISTS msg_checks (    -- 上次从飞书补拉表情 / 已读的时间
    message_id    TEXT PRIMARY KEY,
    reactions_at  INTEGER,
    reads_at      INTEGER
);
CREATE TABLE IF NOT EXISTS user_queries (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id            TEXT,        -- 以谁的身份查
    query              TEXT,
    filters            TEXT,
    reason             TEXT,
    flow               TEXT,
    requested_by       TEXT,
    identity           TEXT,
    status             TEXT,        -- waiting_auth / running / done / failed / denied / not_applicable（飞书认不出本人、又不是协作者）
    created_at         INTEGER,
    finished_at        INTEGER,
    result             TEXT,
    result_count       INTEGER,
    auth_message_id    TEXT,
    result_message_id  TEXT,
    error              TEXT
);
-- 以用户身份写多维表格：每次以谁的身份、改了哪张表哪些行、从什么改成什么、核对结果
CREATE TABLE IF NOT EXISTS user_writes (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id             TEXT,       -- 以谁的身份写
    app_token           TEXT,
    table_id            TEXT,
    table_name          TEXT,
    updates             TEXT,       -- 调用方给的 [{record_id, fields, label}]
    plan                TEXT,       -- 读回当前值后要改的：{rows: [{record_id, label, changes: [{field, before, after}]}], unchanged, absent, forbidden}
    result              TEXT,       -- {written, verified, mismatch, conflict, side_effects}
    reason              TEXT,
    notice              TEXT,       -- 写在确认卡片里的联动提示
    flow                TEXT,
    requested_by        TEXT,
    identity            TEXT,
    settle              INTEGER,    -- 写完等几秒再读回核对（让表里的自动化跑完）
    status              TEXT,       -- pending / waiting_auth / waiting_confirm / running / done / partial / failed / denied / cancelled
    row_count           INTEGER,    -- 要改的行数
    ok_count            INTEGER,    -- 读回核对一致的行数
    auth_message_id     TEXT,
    confirm_message_id  TEXT,
    result_message_id   TEXT,
    confirmed_by        TEXT,
    confirmed_at        INTEGER,
    created_at          INTEGER,
    finished_at         INTEGER,
    error               TEXT,
    offer_autofill      INTEGER,    -- 留给「约定列自动填」的接入用，底座不带表登记，写了也照常发确认卡
    asked_message       TEXT,       -- 她明确让补表的那条消息（om_）：值是系统里查来的，只填空格、加新行、往后追加时直接写，不发卡
    said_message        TEXT        -- 她让填的那条消息（om_）：值都是她原话里的、只填空格或往后追加时直接写，不发卡
);
CREATE INDEX IF NOT EXISTS idx_user_writes_confirm ON user_writes(confirm_message_id);
-- 以用户身份在多维表格里建自动化（userworkflow.py）：本人确认后才建，建完读回
CREATE TABLE IF NOT EXISTS user_workflows (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id             TEXT,       -- 以谁的身份建
    app_token           TEXT,
    title               TEXT,       -- 自动化名称（查重按它）
    body                TEXT,       -- 飞书 workflow JSON（steps）
    describe            TEXT,       -- 给本人看的：什么时候触发、做什么
    reason              TEXT,
    flow                TEXT,
    identity            TEXT,
    requested_by        TEXT,
    enable              INTEGER,    -- 建好后要不要马上开启
    status              TEXT,       -- waiting_auth / waiting_confirm / running / done / failed / cancelled
    workflow_id         TEXT,
    result              TEXT,       -- 读回的 workflow（status、steps）
    auth_message_id     TEXT,
    confirm_message_id  TEXT,
    result_message_id   TEXT,
    confirmed_by        TEXT,
    confirmed_at        INTEGER,
    created_at          INTEGER,
    finished_at         INTEGER,
    error               TEXT,
    action              TEXT,       -- create / update / disable（旧行空 = create）
    target_id           TEXT        -- update / disable 改的是哪一条（wkf…）
);
CREATE INDEX IF NOT EXISTS idx_user_workflows_confirm ON user_workflows(confirm_message_id);
-- 通用口子：以本人身份跑 lark-cli 的多维表、电子表格命令（larkrun.py）。写之前的原样存在 data/lark-undo/<id>.json
CREATE TABLE IF NOT EXISTS lark_runs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id             TEXT,       -- 用谁的身份
    message             TEXT,       -- 他让做的那条消息
    key                 TEXT,       -- 防重：人 + 消息 + 步骤
    title               TEXT,
    steps               TEXT,       -- [{say, args, kind, own, confirm}]
    reason              TEXT,
    flow                TEXT,
    identity            TEXT,
    requested_by        TEXT,
    status              TEXT,       -- pending / waiting_auth / waiting_confirm / confirmed / running / done / partial / failed / cancelled
    need                TEXT,       -- 等哪几项授权；不为空说明等过授权
    step                INTEGER,    -- 正在写第几步（比 result 多一步 = 写到一半）
    result              TEXT,       -- 每步 {ok, output, check, after}
    made                TEXT,       -- 新建出来的编号
    told                INTEGER,    -- 结果已经写在发给他的卡片上
    error               TEXT,
    auth_message_id     TEXT,
    confirm_message_id  TEXT,
    confirmed_by        TEXT,
    confirmed_at        INTEGER,
    created_at          INTEGER,
    finished_at         INTEGER
);
CREATE INDEX IF NOT EXISTS idx_lark_runs_confirm ON lark_runs(confirm_message_id);
CREATE INDEX IF NOT EXISTS idx_lark_runs_message ON lark_runs(open_id, message);
-- 表登记：同事自己的表，哪一列是什么、哪几列 Odo 办完自动填（本人点过确认才生效）
CREATE TABLE IF NOT EXISTS sheet_profiles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id             TEXT,       -- 谁的表（以谁的身份读写）
    app_token           TEXT,
    table_id            TEXT,
    table_name          TEXT,
    columns             TEXT,       -- {角色: 列名}，角色见 sheetprofile.ROLES
    autofill            TEXT,       -- [角色]：这几列办完直接填，不发确认卡
    status              TEXT,       -- pending / active / rejected / replaced / dropped
    flow                TEXT,
    identity            TEXT,
    confirm_message_id  TEXT,
    confirmed_at        INTEGER,
    created_at          INTEGER,
    finished_at         INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sheet_profiles_table ON sheet_profiles(open_id, app_token, table_id, status);
"""

_local = threading.local()
_schema_ready = False
_schema_lock = threading.Lock()


def db():
    """每个线程一个连接，自动提交：每条语句立刻落盘，不会有挂着的隐式事务锁住库。
    要多条语句一起写时用 `with tx():`。"""
    global _schema_ready
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        with _schema_lock:
            if not _schema_ready:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA)
                for table, col, kind in (("emotions", "pure", "INTEGER"), ("sends", "asks", "INTEGER"),
                                         ("messages", "recalled_at", "INTEGER"), ("messages", "thread_id", "TEXT"),
                                         ("sends", "owner", "TEXT"), ("typing", "owner", "TEXT"), ("typing", "emoji", "TEXT"), ("typing", "run_id", "TEXT"),
                                         ("todos", "goal", "TEXT"), ("todos", "deliver_to", "TEXT"), ("todos", "parent_id", "INTEGER"),
                                         ("todos", "asked", "TEXT"), ("todos", "parked_at", "INTEGER"), ("todos", "escalated_at", "INTEGER"), ("todos", "watch", "TEXT"), ("todos", "anytime", "INTEGER"), ("todos", "due_at", "INTEGER"), ("todos", "urgent", "TEXT"), ("todos", "ship", "TEXT"), ("todos", "kind", "TEXT"),
                                         ("sends", "reply_to", "TEXT"), ("sends", "run_id", "TEXT"), ("deferred_sends", "run_id", "TEXT"),
                                         ("auth_states", "redirect_uri", "TEXT"), ("auth_states", "scope", "TEXT"),
                                         ("user_workflows", "action", "TEXT"), ("user_workflows", "target_id", "TEXT"),
                                         ("user_writes", "offer_autofill", "INTEGER"), ("user_writes", "said_message", "TEXT"), ("user_writes", "asked_message", "TEXT"),
                                         ("choice_cards", "multi", "INTEGER"),
                                         ("message_edits", "saved_at", "INTEGER"),
                                         ("chats", "dissolved_at", "INTEGER")):  # 旧库补列
                    try:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
                    except sqlite3.OperationalError:
                        pass
                _schema_ready = True
        _local.conn = conn
    return conn


@contextlib.contextmanager
def tx():
    """短事务：BEGIN IMMEDIATE … COMMIT。里面不要做网络请求。"""
    c = db()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.execute("ROLLBACK")
        raise
    c.execute("COMMIT")


def now():
    return int(time.time())


# ---- 会话 ----
def register_chat(chat_id, source, chat_mode=None, peer_open_id=None):
    c = db()
    c.execute("""INSERT INTO chats(chat_id, source, chat_mode, peer_open_id, added_at)
                 VALUES(?,?,?,?,?)
                 ON CONFLICT(chat_id) DO UPDATE SET
                   chat_mode=COALESCE(chats.chat_mode, excluded.chat_mode),
                   peer_open_id=COALESCE(chats.peer_open_id, excluded.peer_open_id)""",
              (chat_id, source, chat_mode, peer_open_id, now()))
    c.commit()


def update_chat(chat_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    db().execute(f"UPDATE chats SET {cols} WHERE chat_id=?", (*fields.values(), chat_id))
    db().commit()


def chats():
    return [dict(r) for r in db().execute("SELECT * FROM chats")]


def chat(chat_id):
    r = db().execute("SELECT * FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
    return dict(r) if r else None


# ---- 消息 ----
RECALLED_TEXT = "This message was recalled"


# 飞书降级版里的那句话；带表格的卡片是另一句
CARD_FALLBACK_TEXTS = ("请升级至最新版本客户端", "请将客户端升级至最新版本")


def _card_fallback(content):
    """飞书给的卡片降级版：不是返回 False；带原卡（user_dsl）返回原卡 JSON 字符串，不带返回 True"""
    said = lambda s: any(t in s for t in CARD_FALLBACK_TEXTS)
    if not content or not said(content):
        return False
    try:
        d = json.loads(content)
    except ValueError:
        return False
    if not isinstance(d, dict) or "body" in d or not isinstance(d.get("elements"), list):
        return False
    if not any(isinstance(e, dict) and said(str(e.get("text") or ""))
               for row in d["elements"] if isinstance(row, list) for e in row):
        return False
    return d.get("user_dsl") or True


_P_WRAPPED = re.compile(r"^\s*<p>.*</p>\s*$", re.S)


def _unwrap_p(content):
    """飞书对编辑过的（以及部分客户端发的）文字消息，text 会写成 `<p>第一行</p><p>第二行</p>`，
    平台和代回看到的都是标签。整段都是 <p> 段落的才拆成换行。"""
    if not content or "<p>" not in content:
        return content
    try:
        d = json.loads(content)
    except ValueError:
        return content
    text = d.get("text") if isinstance(d, dict) else None
    if not isinstance(text, str) or not _P_WRAPPED.match(text):
        return content
    lines = re.findall(r"<p>(.*?)</p>", text, re.S)
    plain = html.unescape("\n".join(re.sub(r"<br\s*/?>", "\n", x) for x in lines)).strip("\n")
    return json.dumps({**d, "text": plain}, ensure_ascii=False)


def unwrap_p_existing():
    """把库里已经存成 <p> 的文字消息（含编辑前的旧版本）洗一遍。只跑一次"""
    if get_meta("unwrap_p_v1"):
        return 0
    n = 0
    with tx() as c:
        for table, key in (("messages", "message_id"), ("message_edits", "rowid")):
            sel = (f"SELECT {key} AS k, content FROM {table} WHERE content LIKE '%<p>%'"
                   + (" AND msg_type='text'" if table == "messages" else ""))
            for r in c.execute(sel).fetchall():
                plain = _unwrap_p(r["content"])
                if plain != r["content"]:
                    c.execute(f"UPDATE {table} SET content=? WHERE {key}=?", (plain, r["k"]))
                    n += 1
    set_meta("unwrap_p_v1", str(n))
    return n


def upsert_message(item):
    """写入或更新一条消息。飞书对撤回的消息只回「This message was recalled」、拿不到原文，
    所以库里已有原文时撤回只打标记、不覆盖；被编辑时先把旧内容存进 message_edits 再更新。"""
    if item.get("msg_type") == "text":
        plain = _unwrap_p((item.get("body") or {}).get("content"))
        if plain != (item.get("body") or {}).get("content"):
            item = {**item, "body": {**item["body"], "content": plain}}
    sender = item.get("sender") or {}
    body = item.get("body") or {}
    old = db().execute("SELECT content, raw, deleted FROM messages WHERE message_id=?", (item["message_id"],)).fetchone()
    # 卡片刚改过时，飞书拉消息偶尔只回「请升级至最新版本客户端」的降级版：
    # 带了原卡（user_dsl）就用原卡；没带就留着库里原来的
    real = _card_fallback(body.get("content"))
    if real is True and old is not None and old["content"] is not None and not _card_fallback(old["content"]):
        return
    if isinstance(real, str):
        body = {**body, "content": real}
        item = {**item, "body": body}
    if old is not None and _card_fallback(old["content"]):
        old = {**dict(old), "content": None}   # 降级版不当旧版本存
    if item.get("msg_type") == "merge_forward" and old is not None and (old["content"] or "").startswith("{"):
        body = {**body, "content": old["content"]}   # 里面的聊天已经取回来了（forwards.py），同步拉到的只有一句占位的话
    if old is not None:
        if item.get("deleted"):
            mark_recalled(item["message_id"], int(item.get("update_time") or 0) or None)
            return
        if old["deleted"]:
            return  # 已撤回的消息不会再变回来；保留撤回前的原文
        # 只认飞书标了「已编辑」的：Odo 自己发的卡片，发出时存的原文和同步拉回的写法略有不同，不算编辑
        if item.get("updated") and old["content"] is not None and old["content"] != body.get("content"):
            db().execute("INSERT INTO message_edits(message_id, content, raw, replaced_at, saved_at) VALUES(?,?,?,?,?)",
                         (item["message_id"], old["content"], old["raw"], int(item.get("update_time") or 0) or now(), now()))
    db().execute("""INSERT INTO messages(message_id, chat_id, msg_type, create_time, update_time,
                      sender_type, sender_id, content, mentions, parent_id, root_id, thread_id, deleted, updated, raw)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(message_id) DO UPDATE SET
                      msg_type=excluded.msg_type, update_time=excluded.update_time,
                      content=excluded.content, mentions=excluded.mentions,
                      thread_id=COALESCE(excluded.thread_id, thread_id),
                      deleted=excluded.deleted, updated=excluded.updated, raw=excluded.raw""",
                 (item["message_id"], item["chat_id"], item.get("msg_type"),
                  int(item.get("create_time") or 0), int(item.get("update_time") or 0),
                  sender.get("sender_type"), sender.get("id"), body.get("content"),
                  json.dumps(item.get("mentions"), ensure_ascii=False) if item.get("mentions") else None,
                  item.get("parent_id"), item.get("root_id"), item.get("thread_id"),
                  1 if item.get("deleted") else 0, 1 if item.get("updated") else 0,
                  json.dumps(item, ensure_ascii=False)))


def record_own_edit(item):
    """Odo 自己改了一条已发的卡片（edit_note）：旧内容存进 message_edits，再写入飞书返回的新版本、标「已编辑」。
    之后同步拉回同一份内容时不会再多记一次编辑。"""
    old = db().execute("SELECT content, raw FROM messages WHERE message_id=?", (item["message_id"],)).fetchone()
    new_content = (item.get("body") or {}).get("content")
    if old is not None and old["content"] is not None and old["content"] != new_content:
        db().execute("INSERT INTO message_edits(message_id, content, raw, replaced_at) VALUES(?,?,?,?)",
                     (item["message_id"], old["content"], old["raw"], int(item.get("update_time") or 0) or now()))
    upsert_message({**item, "updated": False})  # 旧内容已存，这里不再走编辑判断
    db().execute("UPDATE messages SET updated=1 WHERE message_id=?", (item["message_id"],))
    db().commit()


def mark_recalled(message_id, at_ms=None):
    """标记撤回（同步拉到 deleted=true，或长连接收到 im.message.recalled_v1）。原文不动；库里没有这条就什么也不做，等同步拉回来"""
    at_ms = at_ms or now() * 1000
    db().execute("""UPDATE messages SET deleted=1, recalled_at=COALESCE(recalled_at, ?),
                      update_time=MAX(COALESCE(update_time, 0), ?) WHERE message_id=?""", (at_ms, at_ms, message_id))


def restore_recalled_from_sends():
    """补救 11-24 之前被「This message was recalled」盖掉的原文：Odo 自己发的那些，sends 里还留着发出时的内容。只跑一次"""
    if get_meta("restored_recalled_v1"):
        return 0
    n = db().execute("""UPDATE messages SET content=(SELECT s.content FROM sends s WHERE s.message_id=messages.message_id
                                                      AND s.content IS NOT NULL ORDER BY s.id DESC LIMIT 1)
                        WHERE deleted=1 AND content=? AND EXISTS(SELECT 1 FROM sends s WHERE s.message_id=messages.message_id
                                                                  AND s.content IS NOT NULL)""", (RECALLED_TEXT,)).rowcount
    set_meta("restored_recalled_v1", str(n))
    return n


def backfill_card_edits():
    """补救早先 edit_note 改过的卡片：飞书拉回只给降级版，库里一直是改之前的文字。
    只补最后一次就是 edit_note 改的、库里那版比这次修改早一分钟以上的（改完马上同步回来的只是写法不同，不算）；
    之后按钮点了改过卡、同步拉到过新版本的不动。只跑一次"""
    if get_meta("card_edit_backfill_v1"):
        return 0
    rows = db().execute("""SELECT m.message_id, m.content, m.raw, m.update_time, s.content AS new, s.sent_at
                           FROM messages m JOIN sends s ON s.id = (SELECT MAX(id) FROM sends WHERE message_id=m.message_id
                                                                   AND error IS NULL)
                           WHERE m.msg_type='interactive' AND m.deleted=0 AND s.flow LIKE '%.edit'
                             AND COALESCE(s.msg_type, 'interactive')='interactive' AND s.content IS NOT NULL
                             AND COALESCE(m.update_time, 0) < s.sent_at * 1000 - 60000
                             AND COALESCE(m.content, '') != s.content""").fetchall()
    with tx() as c:
        for r in rows:
            if r["content"] is not None and not _card_fallback(r["content"]):
                c.execute("INSERT INTO message_edits(message_id, content, raw, replaced_at) VALUES(?,?,?,?)",
                          (r["message_id"], r["content"], r["raw"], r["sent_at"] * 1000))
            c.execute("UPDATE messages SET content=?, updated=1, update_time=? WHERE message_id=?",
                      (r["new"], r["sent_at"] * 1000, r["message_id"]))
    set_meta("card_edit_backfill_v1", str(len(rows)))
    return len(rows)


def last_create_time(chat_id):
    r = db().execute("SELECT MAX(create_time) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()
    return r[0] or 0


# ---- 发送记录 ----
AWARE_GAP = 120  # 秒


def run_blind(run_id, msg_at):
    """这一轮（agent_runs）开跑时对方那条还没来：开场给的内容里没有它，这一轮发的东西不算在回它。
    例：她 14:50 来问，那一轮 14:48 就开跑了，14:53 发的是上一件事的结果——晚了 162 秒，
    按 AWARE_GAP 会被算成看过了。早 RUN_LEAD 秒以内的也算没看到：取完待回到真正开跑有一小段。"""
    if not run_id:
        return False
    from . import runs
    r = runs.db().execute("SELECT started_at FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    return bool(r and r["started_at"] and int(msg_at or 0) > int(r["started_at"]) - RUN_LEAD)


RUN_LEAD = 30  # 秒


def _run_row(run_id):
    if not run_id:
        return None
    from . import runs
    return runs.db().execute("SELECT chat_id, message_id, started_at, agent FROM agent_runs WHERE id=?", (run_id,)).fetchone()


# 在办、定时这几类轮次是为一件事 / 一个任务开的，开场只给那件事，不给这段私聊新来的话：
# 她刚问了一句，三分钟后某条在办那轮往她私聊发了别的事的卡，晚了 3 分钟、同一段对话，
# 按 AWARE_GAP 会被算成看过了，她这条就没人接。它们引用着回（--reply-to）、认领过（Typing）照样算。
TASK_AGENTS = ("todo", "job")


def run_unaware(run_id, msg_at, chat_id=None):
    """这一轮发的东西不算在回对方那条：开跑时那条还没来（run_blind），是在办 / 定时那几类（TASK_AGENTS），或者它是为别的会话开的
    （处理另一个人消息的那轮往她私聊发了别的事的结果，不能当成回过她了）。"""
    if run_blind(run_id, msg_at):
        return True
    r = _run_row(run_id)
    if r and r["agent"] in TASK_AGENTS:
        return True
    return bool(r and chat_id and r["chat_id"] and r["chat_id"] != chat_id)


def quotes_elsewhere(chat_id, reply_to, msg_id):
    """Odo 发的一条引用着 reply_to：它说的是不是更早的另一件事，而不是在回 msg_id 这条。
    她问了一句，随后在办、转交各自引用着更早的消息回了别的事，不能都算成回过她这句。
    引用的比「msg_id 之前 Odo 说的最后一句」还早，就是别的事；她连发的几条（中间 Odo 没说过话）、引用 Odo 刚说的那句不算。
    没引用、库里查不到的一律返回 False，照原来的判。"""
    if not reply_to or reply_to == msg_id:
        return False
    c = db()
    q, m = (c.execute("SELECT chat_id, create_time FROM messages WHERE message_id=?", (x,)).fetchone() for x in (reply_to, msg_id))
    if not q or not m or q["chat_id"] != chat_id:
        return False
    prev = c.execute("""SELECT MAX(create_time) FROM messages WHERE chat_id=? AND sender_type='app' AND COALESCE(deleted,0)=0
                        AND create_time < ?""", (chat_id, m["create_time"])).fetchone()[0]
    return bool(prev and int(q["create_time"] or 0) < int(prev))


OFFHOURS_FLOW = "odo.frontdesk.offhours"   # 前台的下班 / 午休提示（frontdesk.off_hours_notice）、模型停了的提示（busy_notices）：都不算回过


def aware_of(sent_at, owner, reply_to, flow, msg_id, msg_at, run_id=None, chat_id=None):
    """Odo 在对方某条消息（msg_id，msg_at 秒）之后的一次发送，算不算「看到了那条再说的」（主人 11-27 修漏接）。

    以前只要那条之后 Odo 说过话就算回了：11-27 小禾 09:31 新提了要求，Claude 09:32 正好在发上一个问题的配图，
    这张图把他的新要求「盖」掉了，Codex 和接管的定时任务都没接。现在只有这几种算回了它：
      - 发送时 --reply-to 就是这条；
      - 发的会话认领过这条（挂过 Typing，撤了也算）；代回起的那几轮要是为这条开的、或者这一轮自己认领之后才发的（12-01：
        各轮的 owner 都是 codex，一轮认领了，别的轮发的别的事也被算成回过）；
      - 前台的招呼（它就是冲着这条来的）；
      - 有会话身份、且在这条之后 AWARE_GAP 秒以上才发（会话发之前多半读过新消息；几十秒内发的多半是没看到就发了）；
        代回起的那几轮知道几时开跑、为谁开的，开跑之后才来的、为别的会话开的一律不算（run_unaware）。
    没有会话身份的（CRM 后台的通知卡片等）不算：通知不是在回他的话。
    前台的下班 / 午休提示（OFFHOURS_FLOW）不算：只说了几点办，事还没办，上班后照样要接（主人 12-01）。"""
    if flow == OFFHOURS_FLOW:
        return False
    if reply_to and reply_to == msg_id:
        return True
    if flow == "odo.frontdesk_notify":  # 前台报给主人「谁私聊了 Odo」：是通知，不是在回他
        return False
    if (flow or "").startswith("odo.frontdesk"):
        # 前台只招呼它引用的那一条：连发「hi」「你为什么不秒回」，招呼引用「hi」晚到，第二句不能算成回过
        return not reply_to
    if not owner:
        return False
    r = _run_row(run_id)
    if r:
        if r["message_id"] == msg_id:
            return True
        if db().execute("SELECT 1 FROM typing WHERE message_id=? AND run_id=? AND started_at<=? LIMIT 1", (msg_id, run_id, int(sent_at or 0))).fetchone():
            return True
    elif db().execute("SELECT 1 FROM typing WHERE message_id=? AND owner=? LIMIT 1", (msg_id, owner)).fetchone():
        return True
    if run_unaware(run_id, msg_at, chat_id):
        return False
    return int(sent_at or 0) - int(msg_at or 0) >= AWARE_GAP


def current_run():
    """现在这条命令是代回的哪一轮起的：服务端上 ODO_HUB_RUN（hubclient.run_cli 放的），本机直跑是 ODO_RUN"""
    return (os.environ.get("ODO_HUB_RUN") or os.environ.get("ODO_RUN") or "").strip() or None


def log_send(**row):
    from . import owner
    row.setdefault("sent_at", now())
    row.setdefault("owner", owner.current())  # 哪个会话发的（owner.py）；CRM 后端走 /hub/send 时是 None
    row.setdefault("run_id", current_run())
    cols = ", ".join(row)
    db().execute(f"INSERT INTO sends({cols}) VALUES({', '.join('?' * len(row))})", tuple(row.values()))
    db().commit()


# ---- 人 ----
def upsert_user(open_id, name=None, en_name=None, avatar=None, source="member"):
    c = db()
    if source == "contact":
        c.execute("""INSERT INTO users(open_id, name, en_name, avatar, source, updated_at) VALUES(?,?,?,?,?,?)
                     ON CONFLICT(open_id) DO UPDATE SET name=excluded.name, en_name=excluded.en_name,
                       avatar=excluded.avatar, source=excluded.source, updated_at=excluded.updated_at""",
                  (open_id, name, en_name, avatar, source, now()))
    else:  # 成员列表只补名字，不覆盖通讯录信息
        c.execute("""INSERT INTO users(open_id, name, source, updated_at) VALUES(?,?,?,?)
                     ON CONFLICT(open_id) DO UPDATE SET name=COALESCE(users.name, excluded.name)""",
                  (open_id, name, source, now()))
    c.commit()


def user(open_id):
    r = db().execute("SELECT * FROM users WHERE open_id=?", (open_id,)).fetchone()
    return dict(r) if r else None


def get_meta(key):
    r = db().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else None


def set_meta(key, value):
    db().execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))
    db().commit()


def bot_names():
    """别家机器人的名字：{ou_… 或 cli_…: 名字}"""
    return get_meta("bot_names") or {}


def bot_label(sender_id):
    """给 Codex 看的发言人：「小云（机器人）」。带上「机器人」，跟同名的同事分得开；名字还没取到的只写「机器人」"""
    name = bot_names().get(sender_id)
    return f"{name}（机器人）" if name else "机器人"


def bot_avatars():
    """别家机器人的头像：{ou_… 或 cli_…: 图片地址}"""
    return get_meta("bot_avatars") or {}


def add_bots(names, avatars):
    for key, old, new in (("bot_names", bot_names(), names), ("bot_avatars", bot_avatars(), avatars)):
        if {**old, **new} != old:
            set_meta(key, {**old, **new})


def chat_bot_ids(chat_id):
    """群里发过言的别家机器人：(应用 ID 的集合, {ou_…: cli_…})。同一个机器人，长连接事件里是 ou_…，补拉回来的是 cli_…：
    先收到事件、后来又补拉到的消息，sender_id 留着 ou_…，raw 里是 cli_…，靠它把两个 ID 对上"""
    apps, pairs = set(), {}
    for r in db().execute("""SELECT DISTINCT sender_type, sender_id, json_extract(raw, '$.sender.id') AS app_id FROM messages
                             WHERE chat_id=? AND sender_type IN ('bot', 'app') AND raw IS NOT NULL""", (chat_id,)):
        app_id = r["app_id"] or ""
        if not app_id.startswith("cli_") or app_id == odo_app_id():
            continue
        apps.add(app_id)
        if r["sender_type"] == "bot":
            pairs[r["sender_id"]] = app_id
    return apps, pairs


def odo_app_id():
    """Odo 自己的 app_id（机器人消息的 sender_id）。群里还有别家机器人，
    sender_type='app' 不等于是 Odo 说的。拿不到时返回 None，调用方退回老办法：机器人消息都算 Odo"""
    import re as _re
    aid = (get_meta("bot") or {}).get("app_id")   # sync.discover 记的；不读环境变量，单测里别的文件会设假的
    return aid if aid and _re.fullmatch(r"cli_[0-9a-z]+", aid) else None


def odo_sql(prefix=""):
    """SQL 条件：这条是 Odo 自己发的。prefix 是表别名加点，如 'm.'"""
    aid = odo_app_id()
    return f"({prefix}sender_type='app' AND {prefix}sender_id='{aid}')" if aid else f"{prefix}sender_type='app'"


def is_odo(row):
    aid = odo_app_id()
    return row["sender_type"] == "app" and (not aid or row["sender_id"] == aid)


# ---- 表情回应 / 已读 ----
def set_reaction(message_id, emoji_type, operator_type, operator_id, action_time=None, deleted=False):
    db().execute("""INSERT INTO msg_reactions(message_id, emoji_type, operator_type, operator_id, action_time, deleted)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(message_id, emoji_type, operator_id) DO UPDATE SET
                      operator_type=excluded.operator_type, deleted=excluded.deleted,
                      action_time=COALESCE(excluded.action_time, msg_reactions.action_time)""",
                 (message_id, emoji_type, operator_type, operator_id,
                  int(action_time) if action_time else int(time.time() * 1000), 1 if deleted else 0))


def replace_reactions(message_id, items):
    """用飞书返回的完整列表覆盖这条消息的表情：items = [(emoji, op_type, op_id, action_time)]"""
    with tx() as c:
        c.execute("UPDATE msg_reactions SET deleted=1 WHERE message_id=?", (message_id,))
        for emoji, op_type, op_id, at in items:
            set_reaction(message_id, emoji, op_type, op_id, at)
        c.execute("""INSERT INTO msg_checks(message_id, reactions_at) VALUES(?,?)
                     ON CONFLICT(message_id) DO UPDATE SET reactions_at=excluded.reactions_at""", (message_id, now()))


def replace_reads(message_id, items):
    """items = [(open_id, read_at_ms)]"""
    with tx() as c:
        for oid, at in items:
            c.execute("INSERT OR REPLACE INTO msg_reads(message_id, open_id, read_at) VALUES(?,?,?)",
                      (message_id, oid, int(at or 0)))
        c.execute("""INSERT INTO msg_checks(message_id, reads_at) VALUES(?,?)
                     ON CONFLICT(message_id) DO UPDATE SET reads_at=excluded.reads_at""", (message_id, now()))
