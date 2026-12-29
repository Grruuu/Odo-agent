"""查会议室、订会议、换会议室。

    python3 -m odo meeting rooms --user ou_… --start "2026-12-01 15:00" --end "2026-12-01 15:30" [--floor 17] [--min 3] [--max 5] [--name 想3年]
    python3 -m odo meeting list --user ou_… --start "2026-12-01" --end "2026-12-02" [--query Agent]
    python3 -m odo meeting swap-room --user ou_… --event <event_id> --room omm_… --room-name "17楼-想3年" --why 为什么换 [--old 换掉哪间]
    python3 -m odo meeting add-rooms --user ou_… --file 几场.json --why 为什么      给已有的会加房，原来的房不动，几场一张卡
    python3 -m odo meeting book --user ou_… --title … --start … --end … --attendee ou_… --room omm_… --room-name … --why 为什么
    python3 -m odo meeting book-many --user ou_… --file 几个会.json --why 为什么      一句话要订几个会：一张卡
    python3 -m odo meeting status <id> [--wait 600]

规矩：
- 查空会议室不用授权：本人授权过日历就用他的身份（看得到他能订的全部），没有就用应用身份。看日程、订、换以本人身份，日程还是他自己的；没授权先发授权卡片，授权完接着跑。
- 订和换都先发确认卡片，只认本人点；通不通知参会人由他在卡片上选（两个按钮），Odo 不替他定。
- 换房间先订新的，新房间确认订上了才退旧的。没订上就把新的撤掉，旧的不动。会上订了两间以上的，要写明换哪一间，别的不动。
- 加房只加不退：每场要的几间都读回「接受」才算这场订齐，只成一间就留着、说清缺哪间。
- 加房他点过一次、订齐过，同一个重复日程、同样这几间，以后的场次直接订，不发卡、不通知参会人。
  这一场的房被人退掉过、最近一次他点了「先不加」的，还是先发卡。
- 只换他自己组织的、或允许参与人改的会。重复日程只换他说的那一次。
- 时间不带时区的一律按北京时间。
"""
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime

from . import store
from .config import CALENDAR_ON, CALENDAR_SCOPES
from .feishu import FeishuError, client
from .send import send_card
from .userauth import CN, _ureq, scopes_ok, send_auth_card, valid_token
from . import identity

FLOW = "assistant.meeting"
IDENTITY = identity.FOOT
FINAL = ("done", "partial", "failed", "cancelled")
NOTIFY, QUIET, CANCEL = "notify", "quiet", "cancel"
ROOM_WAIT, ROOM_STEP = 20, 2     # 会议室是异步确认的：最多等这么多秒、每隔几秒看一次
SCOPE_MISSING = 99991679
MANY_MAX = 10
ROOMS_EACH = 4         # 一场最多加几间
ROOM_CAP, CAPACITY_MAX = 4, 127   # 查空会议室一次最多返回几间；人数区间的上限
BUILDING = os.environ.get("ODO_ROOM_BUILDING") or ""
_lock = threading.RLock()
_ready = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS meeting_writes (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id            TEXT,      -- 以谁的身份
    kind               TEXT,      -- swap / book / book_many / add_rooms
    args               TEXT,
    plan               TEXT,
    result             TEXT,
    reason             TEXT,
    flow               TEXT,
    identity           TEXT,
    status             TEXT,      -- pending / waiting_auth / waiting_confirm / running / done / partial / failed / cancelled
    notify             INTEGER,
    auth_message_id    TEXT,
    confirm_message_id TEXT,
    result_message_id  TEXT,
    error              TEXT,
    created_at         INTEGER,
    finished_at        INTEGER
);
CREATE INDEX IF NOT EXISTS idx_meeting_writes_confirm ON meeting_writes(confirm_message_id);
"""


class MeetingError(RuntimeError):
    pass


class NeedAuth(MeetingError):
    pass


def _db():
    global _ready
    c = store.db()
    if not _ready:
        c.executescript(SCHEMA)
        _ready = True
    return c


# ---------------- 时间 ----------------
def parse_time(s):
    """「2026-12-01」「2026-12-01 15:00」「2026-12-01T15:00:00-08:00」→ 带时区的时间；没写时区按北京时间"""
    try:
        t = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        raise MeetingError(f"时间看不懂：{s}，写成 2026-12-01 15:00")
    return t if t.tzinfo else t.replace(tzinfo=CN)


def _span(start, end):
    a, b = parse_time(start), parse_time(end)
    if b <= a:
        raise MeetingError("结束时间要晚于开始时间")
    return a, b


def _when(a, b):
    a, b = a.astimezone(CN), b.astimezone(CN)
    return f"{a:%m-%d %H:%M}–{b:%H:%M}" if a.date() == b.date() else f"{a:%m-%d %H:%M}–{b:%m-%d %H:%M}"


def _ev_time(v):
    v = v or {}
    if v.get("timestamp"):
        return datetime.fromtimestamp(int(v["timestamp"]), CN)
    return parse_time(v["date"]) if v.get("date") else None


# ---------------- 会议室（应用身份） ----------------
def floor_of(name):
    """从会议室名字认楼层：「17楼-想3年」「A座-F17-02」→ 17"""
    m = re.search(r"(\d+)\s*楼", name or "") or re.search(r"(?<![A-Za-z])F(\d+)", name or "")
    return int(m.group(1)) if m else None


def _floor_num(s):
    m = re.search(r"\d+", str(s or ""))
    if not m:
        raise MeetingError(f"楼层看不懂：{s}")
    return int(m.group())


def find_rooms(start, end, floor=None, min_capacity=None, max_capacity=None, name=None, building=None, user=None, api=None):
    """这段时间空着的会议室，人数少的在前。

    飞书这个接口是「推荐」不是「列出」（12-01 实测）：不带楼宇或名字返回空；一次最多 4 间；只给最多 / 最少人数里的一个不准，
    会混进别的。所以带上楼宇，按人数区间拆开查，满 4 间就把区间对半再查，最后按楼层、人数自己筛一遍。
    应用身份只看得到对全员开放的会议室；本人授权过日历就用他的身份查，看得到他能订的全部。"""
    a, b = _span(start, end)
    token = _token(user) if user else None
    if api is None:
        api = (lambda m, p, step, **kw: _ureq(token, m, p, step, **kw)) if token else client().request
    base = {"event_start_time": a.isoformat(), "event_end_time": b.isoformat(), "timezone": "Asia/Shanghai",
            "building": building or BUILDING}
    fl = _floor_num(floor) if floor else None
    if fl:
        base["floor"] = f"F{fl}"
    if name:
        base["room_name"] = name
    got, full = {}, []

    def scan(lo, hi):
        d = api("POST", "/calendar/v4/freebusy/room_find", "查空会议室", json=dict(base, min_capacity=lo, max_capacity=hi))
        rooms = d.get("available_rooms") or []
        for r in rooms:
            got[r.get("room_id")] = r
        if len(rooms) < ROOM_CAP:
            return
        if lo == hi:
            full.append(lo)
            return
        mid = (lo + hi) // 2
        scan(lo, mid)
        scan(mid + 1, hi)

    lo, hi = min_capacity or 1, max_capacity or CAPACITY_MAX
    if lo > hi:
        raise MeetingError("最少人数比最多人数还大")
    scan(lo, hi)
    out = []
    for r in got.values():
        cap = int(r.get("capacity") or 0)
        at = floor_of(r.get("room_name"))
        if (fl and at is not None and at != fl) or (cap and not lo <= cap <= hi):
            continue
        out.append({"room_id": r.get("room_id"), "name": r.get("room_name"), "capacity": cap, "floor": at})
    return {"rooms": sorted(out, key=lambda r: (r["capacity"], r["name"] or "")),
            "seen_as": "本人" if token else "应用（只有对全员开放的会议室）",
            **({"maybe_more": f"{'、'.join(map(str, full))} 人间可能还有没列出来的"} if full else {})}


# ---------------- 日程（用户身份） ----------------
def _ev_path(event_id="", tail=""):
    return "/calendar/v4/calendars/primary/events" + (f"/{event_id}" if event_id else "") + tail


def _attendees(token, event_id, removed=False):
    """removed=True 连退掉的也给：退掉的会议室飞书还留着记录"""
    out, params = [], {"page_size": 100, "user_id_type": "open_id"}
    while True:
        d = _ureq(token, "GET", _ev_path(event_id, "/attendees"), "读参会人", params=params)
        out += [x for x in d.get("items") or [] if removed or x.get("rsvp_status") != "removed"]
        if not d.get("has_more") or not d.get("page_token"):
            return out
        params["page_token"] = d["page_token"]


def _rooms(att):
    return [x for x in att if x.get("type") == "resource"]


def _token(open_id):
    tok = valid_token(open_id)
    return tok if tok and scopes_ok(open_id, CALENDAR_SCOPES) else None


def _ask_auth(open_id, why, flow, identity):
    if not CALENDAR_ON:   # 开放平台没开通就把这几项放进授权链接，飞书报 20027，连别的授权一起失败
        raise MeetingError("Odo 的日历权限还没开通（开通并发版后在服务端设 ODO_CALENDAR=1），现在看不了、改不了日程")
    return send_auth_card(open_id, "需要你授权我看和改你的日程", [
        f"**为什么要授权**：{why}",
        "授权后订会议、换会议室我都先发给你看，你点了确认才会动。在**电脑上**点下面的按钮授权就行",
    ], identity, flow, scope=CALENDAR_SCOPES)


def list_events(open_id, start, end, query=None, reason="看你的日程", flow=FLOW, identity=IDENTITY):
    a, b = _span(start, end)
    token = _token(open_id)
    if not token:
        _ask_auth(open_id, reason, flow, identity)
        raise NeedAuth("本人还没授权看日程，授权卡片已发，点完再跑一次")
    d = _ureq(token, "GET", _ev_path(tail="/instance_view"), "看日程",
              params={"start_time": str(int(a.timestamp())), "end_time": str(int(b.timestamp())), "user_id_type": "open_id"})
    out = []
    for e in d.get("items") or []:
        if e.get("status") == "cancelled" or (query and query.lower() not in (e.get("summary") or "").lower()):
            continue
        s, t = _ev_time(e.get("start_time")), _ev_time(e.get("end_time"))
        out.append({"event_id": e.get("event_id"), "title": e.get("summary") or "（无主题）",
                    "start": s and s.strftime("%Y-%m-%d %H:%M"), "end": t and t.strftime("%Y-%m-%d %H:%M"),
                    "organizer": (e.get("event_organizer") or {}).get("display_name"),
                    "rooms": [x.get("display_name") for x in _rooms(e.get("attendees") or [])
                              if x.get("rsvp_status") not in ("removed", "decline")]})   # 退掉的会议室飞书还留着记录
    return sorted(out, key=lambda x: x["start"] or "")


# ---------------- 记录 ----------------
def _row(wid):
    return _db().execute("SELECT * FROM meeting_writes WHERE id=?", (wid,)).fetchone()


def _set(wid, **f):
    _db().execute(f"UPDATE meeting_writes SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), wid))
    store.db().commit()


def get(wid):
    r = _row(wid)
    if not r:
        return None
    out = {k: r[k] for k in ("id", "open_id", "kind", "status", "reason", "confirm_message_id", "error")}
    out["plan"] = json.loads(r["plan"]) if r["plan"] else None
    out["result"] = json.loads(r["result"]) if r["result"] else None
    return out


def wait(wid, timeout=600, interval=3):
    end = time.time() + timeout
    while True:
        r = get(wid)
        if r is None or r["status"] in FINAL or time.time() >= end:
            return r
        time.sleep(interval)


def _new(open_id, kind, args, reason, flow, identity):
    cur = _db().execute("""INSERT INTO meeting_writes(open_id, kind, args, reason, flow, identity, status, created_at)
                           VALUES(?,?,?,?,?,?,'pending',?)""",
                        (open_id, kind, json.dumps(args, ensure_ascii=False), reason, flow, identity, store.now()))
    store.db().commit()
    with _lock:
        _prepare(cur.lastrowid)
    return get(cur.lastrowid)


def request_swap(open_id, event_id, room_id, room_name, reason, flow=FLOW, identity=IDENTITY, old=None):
    """old：会上订了两间以上时换掉哪一间，room_id 或名字里的几个字"""
    return _new(open_id, "swap", {"event_id": event_id, "room_id": room_id, "room_name": room_name, "old": old}, reason, flow, identity)


def request_book(open_id, title, start, end, attendees, room_id, room_name, reason, flow=FLOW, identity=IDENTITY):
    a, b = _span(start, end)
    if a.timestamp() <= time.time():
        raise MeetingError("开始时间已经过了")
    return _new(open_id, "book", {"title": title, "start": a.isoformat(), "end": b.isoformat(), "attendees": list(attendees or []),
                                  "room_id": room_id, "room_name": room_name}, reason, flow, identity)


def request_book_many(open_id, items, reason, flow=FLOW, identity=IDENTITY):
    """items = [{title, start, end, attendees?: [ou_…], room_id?, room_name?}]，一张卡全列上"""
    if not isinstance(items, list) or not 2 <= len(items) <= MANY_MAX:
        raise MeetingError(f"一次要给 2 到 {MANY_MAX} 个会；一个会用 meeting book")
    out = []
    for i, x in enumerate(items, 1):
        if not isinstance(x, dict) or not all(str(x.get(k) or "").strip() for k in ("title", "start", "end")):
            raise MeetingError(f"第 {i} 个会要写 title、start、end")
        if bool(x.get("room_id")) != bool(x.get("room_name")):
            raise MeetingError(f"第 {i} 个会的 room_id 和 room_name 要一起给")
        a, b = _span(x["start"], x["end"])
        if a.timestamp() <= time.time():
            raise MeetingError(f"第 {i} 个会（{x['title']}）开始时间已经过了")
        out.append({"title": x["title"], "start": a.isoformat(), "end": b.isoformat(), "attendees": list(x.get("attendees") or []),
                    "room_id": x.get("room_id"), "room_name": x.get("room_name")})
    return _new(open_id, "book_many", {"items": out}, reason, flow, identity)


def request_add_rooms(open_id, items, reason, flow=FLOW, identity=IDENTITY):
    """items = [{event_id, rooms: [{room_id, room_name}]}]，几场一张卡；原来订的房都不动"""
    if not isinstance(items, list) or not 1 <= len(items) <= MANY_MAX:
        raise MeetingError(f"一次要给 1 到 {MANY_MAX} 场")
    out = []
    for i, x in enumerate(items, 1):
        rooms = x.get("rooms") if isinstance(x, dict) else None
        if not rooms or not isinstance(rooms, list) or not str(x.get("event_id") or "").strip() \
                or not all(isinstance(r, dict) and r.get("room_id") and r.get("room_name") for r in rooms):
            raise MeetingError(f"第 {i} 场要写 event_id 和 rooms（每间都要 room_id、room_name）")
        rooms = list({r["room_id"]: {"room_id": r["room_id"], "name": r["room_name"]} for r in rooms}.values())
        if len(rooms) > ROOMS_EACH:
            raise MeetingError(f"第 {i} 场一次最多加 {ROOMS_EACH} 间")
        if any(o["event_id"] == x["event_id"] for o in out):
            raise MeetingError(f"第 {i} 场跟前面的重复了，同一场要的几间写在一起")
        out.append({"event_id": x["event_id"], "rooms": rooms})
    return _new(open_id, "add_rooms", {"items": out}, reason, flow, identity)


# ---------------- 准备：授权 → 读现状 → 确认卡片 ----------------
def _fail(wid, e):
    _set(wid, status="failed", error=str(e)[:300], finished_at=store.now())


def _prepare(wid):
    row = _row(wid)
    try:
        token = _token(row["open_id"])
        if not token:
            mid = _ask_auth(row["open_id"], row["reason"], row["flow"], row["identity"])
            _set(wid, status="waiting_auth", auth_message_id=mid)
            return
        args = json.loads(row["args"])
        if row["kind"] == "add_rooms":
            _prepare_add(row, token, args["items"])
            return
        many = args.get("items")
        plan = {"items": [_plan_book(x) for x in many]} if many else \
            _plan_swap(token, row["open_id"], args) if row["kind"] == "swap" else _plan_book(args)
        _set(wid, plan=json.dumps(plan, ensure_ascii=False))
        if row["kind"] != "swap" and not any(x.get("attendees") or x.get("room_id") for x in many or [args]):
            # 只建进他自己日历、没别人没会议室：他让建的就是这件，不再发「确认订这个会？」
            _set(wid, status="running", notify=0)
            _run(wid)
            return
        mid = _send_confirm(row, plan)
        _set(wid, status="waiting_confirm", confirm_message_id=mid)
    except (MeetingError, FeishuError) as e:
        _fail(wid, e)


def _event(token, open_id, event_id, todo="换会议室"):
    """读这一场，核对他改得了：返回 (日程, 开始, 结束)"""
    e = (_ureq(token, "GET", _ev_path(event_id), "读日程", params={"user_id_type": "open_id"}).get("event")) or {}
    if e.get("status") == "cancelled":
        raise MeetingError("这个会已经取消了")
    if e.get("recurrence"):
        raise MeetingError("这是重复日程的母日程，会把每一次都改掉；用 meeting list 里那一次的 event_id")
    org = (e.get("event_organizer") or {}).get("user_id")
    if org != open_id and e.get("attendee_ability") != "can_modify_event":
        raise MeetingError("这个会不是本人组织的，改不了，要找组织者")
    s, t = _ev_time(e.get("start_time")), _ev_time(e.get("end_time"))
    if not s or not t or (e.get("start_time") or {}).get("date"):
        raise MeetingError(f"全天日程不支持{todo}")
    if t.timestamp() <= time.time():
        raise MeetingError("这个会已经结束了")
    return e, s, t


def _plan_swap(token, open_id, args):
    e, s, t = _event(token, open_id, args["event_id"])
    att = _attendees(token, args["event_id"])
    old = _rooms(att)
    if any(x.get("room_id") == args["room_id"] for x in old):
        raise MeetingError("现在订的就是这一间")
    live = [x for x in old if x.get("rsvp_status") != "decline"]
    names = "、".join(x.get("display_name") or "" for x in live)
    keep = []
    if args.get("old"):
        hit = [x for x in live if args["old"] == x.get("room_id") or args["old"] in (x.get("display_name") or "")]
        if len(hit) != 1:
            raise MeetingError(f"--old 要正好对上一间，现在订的是：{names or '没订'}")
        old, keep = hit, [x for x in old if x is not hit[0]]
    elif len(live) > 1:
        raise MeetingError(f"这个会订了 {len(live)} 间（{names}），用 --old 写明换掉哪一间；只加不退用 meeting add-rooms")
    return {"title": e.get("summary") or "（无主题）", "when": _when(s, t),
            "people": [x.get("display_name") for x in att if x.get("type") == "user"],
            "old": [{"room_id": x.get("room_id"), "name": x.get("display_name")} for x in old],
            "keep": [{"room_id": x.get("room_id"), "name": x.get("display_name")} for x in keep],
            "new": {"room_id": args["room_id"], "name": args["room_name"]}}


def _series(event_id):
    """重复日程里的一场是「系列号_开始时间」；单场日程是「…_0」，返回 None"""
    head, _, tail = str(event_id).rpartition("_")
    return head if head and tail not in ("", "0") else None


def _plan_add(token, open_id, item):
    e, s, t = _event(token, open_id, item["event_id"], "加会议室")
    att = _attendees(token, item["event_id"], removed=True)
    want = {r["room_id"] for r in item["rooms"]}
    live = {x.get("room_id"): x.get("display_name") for x in _rooms(att) if x.get("rsvp_status") not in ("removed", "decline")}
    return {"event_id": item["event_id"], "title": e.get("summary") or "（无主题）", "when": _when(s, t),
            "span": [int(s.timestamp()), int(t.timestamp())],
            "have": [n for r, n in live.items() if r not in want],
            "had": [r["name"] for r in item["rooms"] if r["room_id"] in live],
            "add": [r for r in item["rooms"] if r["room_id"] not in live],
            "gone": [x.get("display_name") for x in _rooms(att) if x.get("room_id") in want and x.get("room_id") not in live]}


def _standing(row, item, plan):
    """这一场能不能不点直接订：同一个重复日程、同样这几间，他点过卡、订齐过，最近一次没点「先不加」；这场的房也没被人退掉过"""
    series, want = _series(item["event_id"]), {r["room_id"] for r in item["rooms"]}
    if not series or plan["gone"]:
        return False
    ok = None
    for r in _db().execute("""SELECT args, result, status, confirm_message_id FROM meeting_writes WHERE open_id=? AND kind='add_rooms' AND id<>?
                              AND status IN ('done','partial','failed','cancelled') ORDER BY id DESC""", (row["open_id"], row["id"])):
        same = [x["event_id"] for x in json.loads(r["args"])["items"]
                if _series(x["event_id"]) == series and {y["room_id"] for y in x["rooms"]} == want]
        got = {x["event_id"] for x in (json.loads(r["result"] or "{}").get("items") or []) if x["status"] == "done"} & set(same)
        if item["event_id"] in got:
            return False          # 这一场订齐过，现在又缺：有人动过，先问他
        if ok is None and same and r["confirm_message_id"]:
            ok = False if r["status"] == "cancelled" else True if got else None
    return bool(ok)


def _prepare_add(row, token, items):
    plans = []
    for i, x in enumerate(items, 1):
        try:
            plans.append(_plan_add(token, row["open_id"], x))
        except MeetingError as e:
            raise MeetingError(f"第 {i} 场：{e}") if len(items) > 1 else e
    wid, todo = row["id"], [(x, p) for x, p in zip(items, plans) if p["add"]]
    auto = all(_standing(row, x, p) for x, p in todo)      # 都订着、没有要加的也走这条：只读回一遍
    _set(wid, plan=json.dumps({"items": plans, "auto": auto}, ensure_ascii=False))
    if auto:
        _set(wid, status="running", notify=0)
        _run(wid)
        return
    _set(wid, status="waiting_confirm", confirm_message_id=_send_confirm_add(row, [p for _, p in todo]))


def _plan_book(args):
    names = [(store.user(o) or {}).get("name") or o for o in args["attendees"]]
    return {"title": args["title"], "when": _when(parse_time(args["start"]), parse_time(args["end"])), "people": names,
            "new": {"room_id": args["room_id"], "name": args["room_name"]} if args["room_id"] else None}


def _send_confirm(row, plan):
    from .choices import send_choice_card
    swap = row["kind"] == "swap"
    many = plan.get("items")
    if many:
        return _send_confirm_many(row, many)
    lines = [f"**会议**：{plan['title']}", f"**时间**：{plan['when']}（北京时间）"]
    if swap:
        lines.append(f"**会议室**：{'、'.join(x['name'] or '' for x in plan['old']) or '没订'} → **{plan['new']['name']}**")
    elif plan["new"]:
        lines.append(f"**会议室**：{plan['new']['name']}")
    if plan["people"]:
        lines.append("**参会人**：" + "、".join(plan["people"]))
    lines.append(f"**为什么**：{row['reason']}")
    verb = "换" if swap else "订"
    d = send_choice_card(row["open_id"], "确认换会议室？" if swap else "确认订这个会？", "\n".join(lines),
                         [{"label": f"{verb}，通知参会人", "value": NOTIFY, "type": "primary_filled"},
                          {"label": f"{verb}，不通知", "value": QUIET},
                          {"label": f"先不{verb}", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]])
    return d.get("message_id")


def _send_confirm_many(row, plans):
    from .choices import send_choice_card
    lines = []
    for i, p in enumerate(plans, 1):
        more = [p["new"]["name"]] if p["new"] else []
        more += ["、".join(p["people"])] if p["people"] else []
        lines.append(f"**{i}. {p['title']}**　{p['when']}" + (f"\n{' · '.join(more)}" if more else ""))
    lines.append(f"**为什么**：{row['reason']}（时间都是北京时间）")
    d = send_choice_card(row["open_id"], f"确认订这 {len(plans)} 个会？", "\n".join(lines),
                         [{"label": "都订，通知参会人", "value": NOTIFY, "type": "primary_filled"},
                          {"label": "都订，不通知", "value": QUIET}, {"label": "先不订", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]])
    return d.get("message_id")


def _send_confirm_add(row, plans):
    from .choices import send_choice_card
    block = {}                      # 同一个会、要加的一样的排一块，名字和房间只写一次
    for p in plans:
        have = p["have"] + p["had"]
        what = "加 " + "、".join(r["name"] for r in p["add"]) + (f"（已有 {'、'.join(have)}，不动）" if have else "")
        block.setdefault((p["title"], what), []).append(p["when"])
    parts = [f"**{title}**\n{'、'.join(when)}\n{what}" for (title, what), when in block.items()]
    if any(_series(p["event_id"]) for p in plans):
        parts.append("以后这个会还订这几间，我直接订，不再发卡、不通知参会人；订不齐再找你")
    parts.append(f"**为什么**：{row['reason']}（时间都是北京时间）")
    n = len(plans)
    d = send_choice_card(row["open_id"], f"给这 {n} 场会加会议室？" if n > 1 else "给这场会加会议室？", parts,
                         [{"label": "加，通知参会人", "value": NOTIFY, "type": "primary_filled"},
                          {"label": "加，不通知", "value": QUIET}, {"label": "先不加", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]])
    return d.get("message_id")


# ---------------- 执行 ----------------
def on_choice(message_id):
    row = _db().execute("SELECT * FROM meeting_writes WHERE confirm_message_id=?", (message_id,)).fetchone()
    if not row:
        return
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != row["open_id"]:
        return
    if c["value"] not in (NOTIFY, QUIET):
        _db().execute("UPDATE meeting_writes SET status='cancelled', finished_at=? WHERE id=? AND status='waiting_confirm'",
                      (store.now(), row["id"]))
        store.db().commit()
        return
    with _lock:
        cur = _db().execute("UPDATE meeting_writes SET status='running', notify=? WHERE id=? AND status='waiting_confirm'",
                            (1 if c["value"] == NOTIFY else 0, row["id"]))
        store.db().commit()
        if cur.rowcount:
            _run(row["id"])


def _run(wid):
    row = _row(wid)
    res = {}
    try:
        token = _token(row["open_id"])
        if not token:
            raise MeetingError("授权过期了，重新授权后再说一次")
        status, title, line = {"swap": _do_swap, "book_many": _do_book_many, "add_rooms": _do_add_rooms}.get(row["kind"], _do_book)(token, row, res)
    except (MeetingError, FeishuError, OSError) as e:
        if isinstance(e, FeishuError):
            why = "你的授权里没有日历权限" if e.code == SCOPE_MISSING else (e.msg or f"飞书返回 {e.code}")
        else:
            why = str(e) if isinstance(e, MeetingError) else "飞书没有响应"
        status, title = ("partial", "只办成了一部分") if res else ("failed", "这次没有办成")
        done = "、".join(res.get("did") or [])
        line = (f"已经做了：{done}。" if done else "") + f"没做成的原因：{why}"
        _set(wid, error=str(e)[:300])
    _set(wid, status=status, result=json.dumps(res, ensure_ascii=False), finished_at=store.now())
    _tell(_row(wid), status, title, line)


def _add(token, event_id, attendees, notify):
    return _ureq(token, "POST", _ev_path(event_id, "/attendees"), "加参会人或会议室", params={"user_id_type": "open_id"},
                 json={"attendees": attendees, "need_notification": bool(notify)})


def _remove_rooms(token, event_id, room_ids, notify=False):
    if room_ids:
        _ureq(token, "POST", _ev_path(event_id, "/attendees/batch_delete"), "退会议室", params={"user_id_type": "open_id"},
              json={"delete_ids": [{"type": "resource", "room_id": r} for r in room_ids], "need_notification": bool(notify)})


def _room_state(token, event_id, room_id):
    """accept / decline / needs_action / missing。会议室是异步确认的，等它定下来"""
    end = time.time() + ROOM_WAIT
    while True:
        hit = next((x for x in _rooms(_attendees(token, event_id)) if x.get("room_id") == room_id), None)
        st = (hit or {}).get("rsvp_status") or "missing"
        if st in ("accept", "decline") or time.time() >= end:
            return st
        time.sleep(ROOM_STEP)


def _do_swap(token, row, res):
    args, plan = json.loads(row["args"]), json.loads(row["plan"])
    ev, new = args["event_id"], args["room_id"]
    now = {x.get("room_id") for x in _rooms(_attendees(token, ev))}   # 确认之后可能又被人改过
    keep = {x["room_id"] for x in plan.get("keep") or []}
    if now != {x["room_id"] for x in plan["old"]} | keep:
        raise MeetingError("确认之后会议室又被改过了，这次没动")
    _add(token, ev, [{"type": "resource", "room_id": new}], row["notify"])
    st = _room_state(token, ev, new)
    if st in ("decline", "missing"):
        _remove_rooms(token, ev, [new])
        return "failed", "没换成", f"{plan['new']['name']} 没订上，原来的会议室没动"
    res["did"] = [f"订了 {plan['new']['name']}"]
    if st != "accept":
        return "partial", "新会议室还在等确认", f"{plan['new']['name']} 还没确认，原来的会议室先留着"
    _remove_rooms(token, ev, [x["room_id"] for x in plan["old"]])
    left = {x.get("room_id") for x in _rooms(_attendees(token, ev))}
    if left != {new} | keep:
        return "partial", "新会议室订上了，旧的还没退掉", f"已经订上 {plan['new']['name']}，原来的要到日历里看一眼"
    if plan["old"]:
        res["did"].append("退了原来的")
    return "done", "会议室换好了", f"**已换到 {plan['new']['name']}**"


def _why(e):
    return (e.msg or f"飞书返回 {e.code}") if isinstance(e, FeishuError) else str(e) if isinstance(e, MeetingError) else "飞书没有响应"


def _room_states(token, event_id, room_ids):
    """几间一起等：{room_id: accept / decline / needs_action / missing}"""
    end = time.time() + ROOM_WAIT
    while True:
        now = {x.get("room_id"): x.get("rsvp_status") for x in _rooms(_attendees(token, event_id))}
        st = {r: now.get(r) or "missing" for r in room_ids}
        if all(v in ("accept", "decline") for v in st.values()) or time.time() >= end:
            return st
        time.sleep(ROOM_STEP)


def _add_one(token, open_id, item, plan, notify):
    """给一场加房，返回 (状态, 一句话)。加没加上只看读回，不看接口报没报错"""
    ev, names = item["event_id"], {r["room_id"]: r["name"] for r in item["rooms"]}
    _, s, t = _event(token, open_id, ev, "加会议室")
    if [int(s.timestamp()), int(t.timestamp())] != plan["span"]:
        raise MeetingError(f"这场改到 {_when(s, t)} 了，没加")
    now = {x.get("room_id"): x.get("rsvp_status") for x in _rooms(_attendees(token, ev))}
    todo, err = [r for r in names if now.get(r) in (None, "decline")], None
    _remove_rooms(token, ev, [r for r in todo if now.get(r)])       # 上次被拒的还挂着，先清掉再订
    if todo:
        room = lambda r: {"type": "resource", "room_id": r}
        try:
            _add(token, ev, [room(r) for r in todo], notify)
        except FeishuError as e:       # 整批被拒：一间一间试，一间不行不连累另一间
            err = _why(e)
            for r in todo if len(todo) > 1 else []:
                try:
                    _add(token, ev, [room(r)], notify)
                except FeishuError as e2:
                    err = _why(e2)
        except OSError as e:           # 没等到回应，可能已经加上了，照读回的说
            err = _why(e)
    st = _room_states(token, ev, list(names))
    bad = [r for r in names if st[r] == "decline"]
    if bad:
        try:
            _remove_rooms(token, ev, bad)
        except (FeishuError, OSError):
            pass
    ok = [names[r] for r in names if st[r] == "accept"]
    if len(ok) == len(names):
        return "done", f"{'、'.join(ok)} 都订上了"
    wait = [names[r] for r in names if st[r] not in ("accept", "decline", "missing")]
    no = [names[r] for r in names if st[r] in ("decline", "missing")]
    line = "，".join(x for x in (f"{'、'.join(ok)} 订上了" if ok else "", f"{'、'.join(wait)} 还没确认" if wait else "",
                                 f"{'、'.join(no)} 没订上" + (f"（{err}）" if err else "") if no else "") if x)
    return ("partial" if ok or wait else "failed"), line


def _do_add_rooms(token, row, res):
    """一场一场加；一场里要的几间都接受才算订齐"""
    plans = json.loads(row["plan"])["items"]
    items = res["items"] = []
    for x, p in zip(json.loads(row["args"])["items"], plans):
        try:
            status, line = _add_one(token, row["open_id"], x, p, row["notify"])
        except (MeetingError, FeishuError, OSError) as e:
            status, line = "failed", _why(e)
        items.append({"event_id": x["event_id"], "title": p["title"], "when": p["when"], "status": status, "line": line})
    bad = [x for x in items if x["status"] != "done"]
    if not bad:
        return "done", f"{len(items)} 场的会议室都订齐了" if len(items) > 1 else "会议室订齐了", "**都订齐了**"
    ok = len(items) - len(bad)
    return ("failed" if all(x["status"] == "failed" for x in items) else "partial"), \
        f"{ok} 场订齐了，{len(bad)} 场没订齐" if ok else "会议室没订齐", \
        "\n".join(f"**{x['title']}**　{x['when']}：{x['line']}" for x in bad)


def _do_book_many(token, row, res):
    """一个一个订，哪个没订成不影响别的；每个的结果单独说"""
    args, plans = json.loads(row["args"])["items"], json.loads(row["plan"])["items"]
    items = res["items"] = []
    for i, (x, p) in enumerate(zip(args, plans)):
        one = {}
        try:
            status, title, line = _book_one(token, x, p, row["notify"], _idem(row, f"-{i}"), one)
        except (MeetingError, FeishuError, OSError) as e:
            status, title = ("partial" if one else "failed"), "只办成了一部分" if one else "没订成"
            line = _why(e)
        items.append({"title": p["title"], "when": p["when"], "status": status, "line": line, **one})
    bad = [x for x in items if x["status"] != "done"]
    if not bad:
        return "done", f"{len(items)} 个会都订好了", "**都订好了**"
    ok = len(items) - len(bad)
    return ("failed" if all(x["status"] == "failed" for x in items) else "partial"), \
        f"{ok} 个订好了，{len(bad)} 个要看一下" if ok else "这几个会要看一下", \
        "\n".join(f"**{x['title']}**　{x['when']}：{x['line']}" for x in bad)


def _idem(row, more=""):
    """飞书只认 UUID 格式的幂等 key，别的写法一律 field validation failed"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"odo-meeting-{row['id']}-{row['created_at']}{more}"))


def _do_book(token, row, res):
    return _book_one(token, json.loads(row["args"]), json.loads(row["plan"]), row["notify"], _idem(row), res)


def _book_one(token, args, plan, notify, idem, res):
    a, b = parse_time(args["start"]), parse_time(args["end"])
    e = _ureq(token, "POST", _ev_path(), "新建日程", params={"user_id_type": "open_id", "idempotency_key": idem},
              json={"summary": args["title"], "need_notification": bool(notify),
                    "start_time": {"timestamp": str(int(a.timestamp())), "timezone": "Asia/Shanghai"},
                    "end_time": {"timestamp": str(int(b.timestamp())), "timezone": "Asia/Shanghai"},
                    "vchat": {"vc_type": "vc"}, "attendee_ability": "can_invite_others"}).get("event") or {}
    ev = e.get("event_id")
    res.update(event_id=ev, did=["日程建好了"])
    people = [{"type": "user", "user_id": o} for o in args["attendees"]]
    if people:
        _add(token, ev, people, notify)
        res["did"].append("参会人加好了")
    if args["room_id"]:
        _add(token, ev, [{"type": "resource", "room_id": args["room_id"]}], False)
        st = _room_state(token, ev, args["room_id"])
        if st in ("decline", "missing"):
            return "partial", "会建好了，会议室没订上", f"{plan['new']['name']} 没订上，要换一间"
        if st != "accept":
            return "partial", "会建好了，会议室还在等确认", f"{plan['new']['name']} 还没确认"
        res["did"].append(f"订了 {plan['new']['name']}")
    return "done", "会订好了", "**已订好**" + (f" · {plan['new']['name']}" if plan["new"] else "")


def _tell(row, status, title, line):
    """全部办成就把原来的确认卡改成绿的，不另刷消息；没办成另发一张"""
    from .userbitable import _update_confirm_done
    if status == "done" and not row["confirm_message_id"]:
        return   # 没发确认卡、直接建好的：由回他的那条消息说，不另发结果卡
    if row["kind"] == "add_rooms" and not row["confirm_message_id"]:
        return   # 直接订的没订齐：叫它的会话手上有结果，查好别的房再一次跟他说，不先甩一张报错卡
    mid = _update_confirm_done(row, title, line, []) if status == "done" else None
    if not mid:
        mid = send_card(row["open_id"], title, line, row["identity"], flow=row["flow"], to_type="open_id",
                        mood=None if status == "done" else "problem").get("message_id")
    _set(row["id"], result_message_id=mid)


def resume(open_id=None):
    """授权完接着跑：等着授权的、现在权限够了的，发确认卡片"""
    q = "SELECT id, open_id FROM meeting_writes WHERE status='waiting_auth'"
    rows = _db().execute(q + (" AND open_id=?" if open_id else ""), (open_id,) if open_id else ()).fetchall()
    with _lock:
        for r in rows:
            if _token(r["open_id"]):
                _prepare(r["id"])


def recover():
    """serve 启动时：写到一半断了的不重来（重来可能多建一个会），告诉本人去日历里看一眼"""
    for r in _db().execute("SELECT id FROM meeting_writes WHERE status='running'").fetchall():
        _set(r["id"], status="partial", error="serve 重启时停在 running", finished_at=store.now())
        _tell(_row(r["id"]), "partial", "办到一半我这边断了一下", "办没办成要到日历里看一眼")


# ---------------- 命令行 ----------------
def add_parser(sub):
    s = sub.add_parser("meeting", help="查空会议室、看本人日程、订会议、换会议室（订和换要本人点确认卡片）")
    m = s.add_subparsers(dest="meeting_cmd", required=True)
    q = m.add_parser("rooms", help="这段时间空着的会议室（不用授权；不写时区按北京时间）")
    q.add_argument("--user", help="替谁查（open_id）：他授权过日历就用他的身份，看得到他能订的全部")
    q.add_argument("--start", required=True); q.add_argument("--end", required=True)
    q.add_argument("--floor", help="楼层，如 17"); q.add_argument("--min", type=int); q.add_argument("--max", type=int)
    q.add_argument("--name", help="会议室名字，多个用英文逗号"); q.add_argument("--building", help=f"楼宇，默认 {BUILDING}")
    q = m.add_parser("list", help="看本人这段时间的日程和订的会议室")
    q.add_argument("--user", required=True); q.add_argument("--start", required=True); q.add_argument("--end", required=True)
    q.add_argument("--query"); q.add_argument("--why", default="看你的日程，找到要改的会")
    q = m.add_parser("swap-room", help="给本人的会换会议室（发本人确认卡）")
    q.add_argument("--user", required=True); q.add_argument("--event", required=True)
    q.add_argument("--room", required=True, help="omm_…，来自 meeting rooms"); q.add_argument("--room-name", required=True)
    q.add_argument("--old", help="会上订了两间以上时换掉哪一间：room_id 或名字里的几个字，别的不动")
    q.add_argument("--why", required=True); q.add_argument("--flow", default=FLOW)
    q = m.add_parser("add-rooms", help="给已有的会加会议室，原来订的不动；几场一张确认卡。同一个重复日程、同样几间他点过并订齐过的直接订")
    q.add_argument("--user", required=True); q.add_argument("--why", required=True); q.add_argument("--flow", default=FLOW)
    q.add_argument("--file", required=True, help='JSON：[{"event_id":"meeting list 里那一场的","rooms":[{"room_id":"omm_…","room_name":"…"}]}]，要的几间都写上，已经订着的会跳过；- 表示 stdin')
    q = m.add_parser("book", help="以本人身份新建会议、订会议室（发本人确认卡）")
    q.add_argument("--user", required=True); q.add_argument("--title", required=True)
    q.add_argument("--start", required=True); q.add_argument("--end", required=True)
    q.add_argument("--attendee", action="append", default=[], help="参会人 open_id，可重复")
    q.add_argument("--room"); q.add_argument("--room-name"); q.add_argument("--why", required=True)
    q.add_argument("--flow", default=FLOW)
    q = m.add_parser("book-many", help="一句话要订几个会：一张确认卡全列上（都没参会人、没会议室就直接建）")
    q.add_argument("--user", required=True); q.add_argument("--why", required=True); q.add_argument("--flow", default=FLOW)
    q.add_argument("--file", required=True, help='JSON：[{"title","start","end","attendees":["ou_…"],"room_id","room_name"}]，后三个可不填；- 表示 stdin')
    q = m.add_parser("status", help="看一次订 / 换办到哪了")
    q.add_argument("id", type=int); q.add_argument("--wait", type=int, default=0)


def main(a):
    """返回 (退出码, 要打印的结果)"""
    try:
        if a.meeting_cmd == "rooms":
            return 0, find_rooms(a.start, a.end, a.floor, a.min, a.max, a.name, a.building, a.user)
        if a.meeting_cmd == "list":
            return 0, {"events": list_events(a.user, a.start, a.end, a.query, a.why)}
        if a.meeting_cmd == "status":
            r = wait(a.id, a.wait) if a.wait else get(a.id)
            return (0, r) if r else (1, {"status": "failed", "message": f"没有 {a.id} 这条"})
        if a.meeting_cmd == "swap-room":
            r = request_swap(a.user, a.event, a.room, a.room_name, a.why, a.flow, old=a.old)
        elif a.meeting_cmd in ("book-many", "add-rooms"):
            import sys
            if a.file == "-":
                raw = sys.stdin.read()
            else:
                with open(a.file, encoding="utf-8") as f:
                    raw = f.read()
            try:
                items = json.loads(raw)
            except ValueError as e:
                raise MeetingError(f"--file 不是 JSON：{e}")
            r = (request_add_rooms if a.meeting_cmd == "add-rooms" else request_book_many)(a.user, items, a.why, a.flow)
        else:
            if bool(a.room) != bool(a.room_name):
                raise MeetingError("--room 和 --room-name 要一起给")
            r = request_book(a.user, a.title, a.start, a.end, a.attendee, a.room, a.room_name, a.why, a.flow)
        return (1 if r["status"] == "failed" else 0), r
    except NeedAuth as e:
        return 0, {"status": "waiting_auth", "message": str(e)}
    except (MeetingError, FeishuError) as e:
        return 1, {"status": "failed", "message": str(e)[:400]}
