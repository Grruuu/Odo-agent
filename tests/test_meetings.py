"""查会议室、订会议、换会议室：假的飞书，跑通授权 → 确认 → 执行 → 读回。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

os.environ["FEISHU_APP_ID"] = "cli_test"
os.environ["FEISHU_APP_SECRET"] = "secret_test"

from odo import choices, config as onboard, feishu, meetings, policy, store, userauth  # noqa: E402
from odo.config import CALENDAR_SCOPES  # noqa: E402

userauth.AUTH_RELAY = ""
ME, OTHER = "ou_me", "ou_other"
OLD, NEW = "omm_old", "omm_new"
BASE = int(time.time()) + 86400


class Resp:
    status_code, text = 200, ""

    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


class Fake:
    app_id = "cli_test"

    def __init__(self):
        self.session, self.sent, self.calls = self, [], []
        self.rsvp = "accept"
        self.stuck = False      # 退旧会议室不生效
        self.fail = {}          # 路径片段 → 错误码
        self.event = {"event_id": "ev_1", "summary": "AI Agent 交流", "status": "confirmed",
                      "event_organizer": {"user_id": ME, "display_name": "主人"}, "attendee_ability": "none",
                      "start_time": {"timestamp": str(BASE)}, "end_time": {"timestamp": str(BASE + 1800)}}
        self.att = [{"type": "user", "user_id": ME, "display_name": "主人", "rsvp_status": "accept"},
                    {"type": "resource", "room_id": OLD, "display_name": "17楼-松间", "rsvp_status": "accept"}]

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        mid = f"om_{len(self.sent) + 1}"
        self.sent.append({"to": receive_id, "card": json.loads(content), "message_id": mid})
        return {"message_id": mid, "chat_id": "oc_p2p"}

    def update_card(self, message_id, content):
        next(s for s in self.sent if s["message_id"] == message_id)["card"] = json.loads(content)
        return {}

    def post(self, url, json=None, timeout=None, **kw):
        return self.request("POST", url, json=json)

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split("/open-apis", 1)[1]
        self.calls.append((method, path, json))
        for k, code in self.fail.items():
            if k in path:
                return Resp({"code": code, "msg": "injected"})
        if path.endswith("/instance_view"):
            return Resp({"code": 0, "data": {"items": [dict(self.event, attendees=self.att[1:]),
                                                       dict(self.event, event_id="ev_x", status="cancelled")]}})
        if path.endswith("/attendees/batch_delete"):
            gone = {x["room_id"] for x in json["delete_ids"]}
            if not self.stuck:
                self.att = [x for x in self.att if x.get("room_id") not in gone]
            return Resp({"code": 0, "data": {}})
        if path.endswith("/attendees") and method == "POST":
            for x in json["attendees"]:
                self.att.append(dict(x, display_name=x.get("room_id") or x.get("user_id"),
                                     rsvp_status=self.rsvp if x["type"] == "resource" else "needs_action"))
            return Resp({"code": 0, "data": {}})
        if path.endswith("/attendees"):
            return Resp({"code": 0, "data": {"items": list(self.att), "has_more": False}})
        if path.endswith("/events") and method == "POST":
            self.att, self.create_params = [], params
            return Resp({"code": 0, "data": {"event": {"event_id": "ev_new"}}})
        return Resp({"code": 0, "data": {"event": self.event}})

    def rooms(self):
        return [x["room_id"] for x in self.att if x["type"] == "resource"]

    def text(self, i=-1):
        return json.dumps(self.sent[i]["card"], ensure_ascii=False)


def token(scope=CALENDAR_SCOPES):
    store.db().execute("INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
                       "VALUES(?,?,?,?,?,?,?)", (ME, "u", "r", store.now() + 7200, store.now() + 86400, scope, store.now()))
    store.db().commit()


def click(mid, label, who=ME):
    opts = json.loads(store.db().execute("SELECT options FROM choice_cards WHERE message_id=?", (mid,)).fetchone()[0])
    i = [o["label"] for o in opts].index(label)
    return choices.handle_action({"action": {"value": {"odo": "choice", "i": i}}, "operator": {"open_id": who},
                                  "context": {"open_message_id": mid}})


class Base(unittest.TestCase):
    def setUp(self):
        self.f = feishu._client = Fake()
        meetings._db()
        for t in ("meeting_writes", "user_tokens", "choice_cards", "card_actions", "sends", "auth_states", "users"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")
        store.db().execute("INSERT INTO users(open_id, name) VALUES(?, '主人'), (?, '小禾')", (ME, OTHER))
        store.db().commit()
        for k, v in (("ROOM_WAIT", 0), ("ROOM_STEP", 0), ("CALENDAR_ON", True)):
            p = mock.patch.object(meetings, k, v)
            p.start()
            self.addCleanup(p.stop)
        before = set(threading.enumerate())
        self.addCleanup(lambda: [t.join(5) for t in set(threading.enumerate()) - before])   # 后台还在发的等它发完，别串进下一条

    def swap(self):
        return meetings.request_swap(ME, "ev_1", NEW, "17楼-星河", "人少换小间")

    def finish(self, wid):
        end = time.time() + 5
        while time.time() < end and meetings.get(wid)["status"] not in meetings.FINAL:
            time.sleep(0.02)
        return meetings.get(wid)

    def shows(self, words):
        """最后那张卡上有这几个字。状态先写好、卡片后改，机器忙时差几毫秒，所以等一下再看"""
        end = time.time() + 5
        while time.time() < end and words not in self.f.text():
            time.sleep(0.02)
        self.assertIn(words, self.f.text())


class TestRooms(Base):
    ROOMS = [("a", "一号楼 A座-17楼-远山(8)", 8), ("b", "一号楼 A座-17楼-星河(3)", 3), ("c", "一号楼 A座-16楼-近水(3)", 3),
             ("d", "一号楼 A座-17楼-Quiet Pod 1(1)", 1), ("e", "一号楼 A座-17楼-观海(3)", 3), ("f", "一号楼 A座-17楼-云上(12)", 12)]

    def api(self, method, path, step, json=None):
        """像飞书那样：按人数区间筛，一次最多 4 间"""
        self.asked = getattr(self, "asked", []) + [json]
        hit = [r for r in self.ROOMS if json["min_capacity"] <= r[2] <= json["max_capacity"]]
        return {"available_rooms": [{"room_id": i, "room_name": n, "capacity": c} for i, n, c in hit[:4]]}

    @mock.patch("odo.meetings.BUILDING", "一号楼 A座")
    def test_lists_all_despite_cap(self):
        r = meetings.find_rooms("2026-12-01 15:00", "2026-12-01 15:30", floor="17楼", min_capacity=2, api=self.api)
        self.assertEqual([x["room_id"] for x in r["rooms"]], ["b", "e", "a", "f"])
        self.assertNotIn("maybe_more", r)
        self.assertEqual(self.asked[0]["floor"], "F17")
        self.assertEqual(self.asked[0]["building"], "一号楼 A座")
        self.assertEqual(self.asked[0]["event_start_time"], "2026-12-01T15:00:00+08:00")  # 没写时区按北京时间
        self.assertLess(len(self.asked), 20)

    def test_says_when_truncated(self):
        with mock.patch.object(self, "ROOMS", [(str(i), f"17楼-{i}", 3) for i in range(6)]):
            r = meetings.find_rooms("2026-12-01 15:00", "2026-12-01 15:30", api=self.api)
        self.assertIn("3 人间", r["maybe_more"])

    def test_identity(self):
        self.assertIn("应用", meetings.find_rooms("2026-12-01 15:00", "2026-12-01 15:30", user=ME, api=self.api)["seen_as"])
        token()
        self.assertEqual(meetings.find_rooms("2026-12-01 15:00", "2026-12-01 15:30", user=ME, api=self.api)["seen_as"], "本人")

    def test_floor_of(self):
        self.assertEqual([meetings.floor_of(x) for x in ("17楼-星河", "A座-F17-02", "星河")], [17, 17, None])

    def test_bad_time(self):
        with self.assertRaises(meetings.MeetingError):
            meetings.find_rooms("2026-12-01 15:30", "2026-12-01 15:00", api=lambda *a, **k: {})


class TestAuth(Base):
    def test_waits_auth_then_resumes(self):
        r = self.swap()
        self.assertEqual(r["status"], "waiting_auth")
        token()
        meetings.resume(ME)
        self.assertEqual(meetings.get(r["id"])["status"], "waiting_confirm")

    def test_old_token_without_calendar_asks_auth(self):
        token("offline_access search:message")
        self.assertEqual(self.swap()["status"], "waiting_auth")

    def test_not_opened_never_sends_auth_card(self):
        with mock.patch.object(meetings, "CALENDAR_ON", False):
            self.assertEqual(self.swap()["status"], "failed")
        self.assertEqual(self.f.sent, [])


    def test_delete_scope_gated(self):
        """删日程权限单独开关：开通前不进授权链接；开通后才进"""
        code = ("from odo import config; d='calendar:calendar.event:delete'; "
                "print(d in config.FULL_SCOPES, 'calendar:calendar.event:create' in config.FULL_SCOPES)")
        env = {k: v for k, v in os.environ.items() if k not in ("ODO_CALENDAR", "ODO_CALENDAR_DELETE")}
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        run = lambda e: subprocess.run([sys.executable, "-c", code], cwd=root, env=e, capture_output=True, text=True).stdout.strip()
        self.assertEqual(run(dict(env, ODO_CALENDAR="1")), "False True")
        self.assertEqual(run(dict(env, ODO_CALENDAR_DELETE="1")), "False False")
        self.assertEqual(run(dict(env, ODO_CALENDAR="1", ODO_CALENDAR_DELETE="1")), "True True")


class TestSwap(Base):
    def setUp(self):
        super().setUp()
        token()

    def test_swap_quiet(self):
        r = self.swap()
        self.shows("17楼-松间 → **17楼-星河**")
        self.assertEqual(self.f.rooms(), [OLD])   # 没确认不动
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "done")
        self.assertEqual(self.f.rooms(), [NEW])
        self.assertEqual([c[2]["need_notification"] for c in self.f.calls if c[0] == "POST" and c[1].endswith("/attendees")], [False])

    def test_swap_notify(self):
        r = self.swap()
        click(r["confirm_message_id"], "换，通知参会人")
        self.finish(r["id"])
        post = [c[2]["need_notification"] for c in self.f.calls if c[0] == "POST" and "attendees" in c[1]]
        self.assertEqual(post, [True, False])     # 加新的通知一次，退旧的不再通知

    def test_declined_keeps_old(self):
        self.f.rsvp = "decline"
        r = self.swap()
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "failed")
        self.assertEqual(self.f.rooms(), [OLD])

    def test_pending_approval_keeps_both(self):
        self.f.rsvp = "needs_action"
        r = self.swap()
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "partial")
        self.assertEqual(self.f.rooms(), [OLD, NEW])

    def test_old_not_released_is_partial(self):
        self.f.stuck = True
        r = self.swap()
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "partial")

    def test_add_error_keeps_old(self):
        r = self.swap()
        self.f.fail = {"/attendees": 193000}
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "failed")
        self.assertEqual(self.f.rooms(), [OLD])

    def test_changed_after_confirm(self):
        r = self.swap()
        self.f.att[1]["room_id"] = "omm_third"
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "failed")
        self.assertEqual(self.f.rooms(), ["omm_third"])

    def test_cancel_and_other_person(self):
        r = self.swap()
        click(r["confirm_message_id"], "换，不通知", who=OTHER)
        self.assertEqual(meetings.get(r["id"])["status"], "waiting_confirm")
        click(r["confirm_message_id"], "先不换")
        self.assertEqual(self.finish(r["id"])["status"], "cancelled")
        self.assertEqual(self.f.rooms(), [OLD])

    def test_refuse(self):
        for patch in ({"event_organizer": {"user_id": OTHER}}, {"recurrence": "FREQ=WEEKLY"}, {"status": "cancelled"},
                      {"end_time": {"timestamp": "1700000000"}}):
            with mock.patch.dict(self.f.event, patch):
                self.assertEqual(self.swap()["status"], "failed", patch)
        self.assertEqual(self.f.sent, [])

    def test_recover_does_not_redo(self):
        r = self.swap()
        meetings._set(r["id"], status="running")
        n = len(self.f.calls)
        meetings.recover()
        self.assertEqual(meetings.get(r["id"])["status"], "partial")
        self.assertEqual(len(self.f.calls), n)


class TestSwapTwoRooms(Base):
    """会上订了两间的，换房要写明换哪间：以前会把两间都退掉"""
    def setUp(self):
        super().setUp()
        token()
        self.f.att.append({"type": "resource", "room_id": "omm_b", "display_name": "17楼-竹里", "rsvp_status": "accept"})

    def test_must_say_which(self):
        r = self.swap()
        self.assertEqual(r["status"], "failed")
        self.assertIn("--old", r["error"])
        self.assertEqual(self.f.sent, [])

    def test_only_named_one_leaves(self):
        r = meetings.request_swap(ME, "ev_1", NEW, "17楼-星河", "换", old="竹里")
        self.shows("17楼-竹里 → **17楼-星河**")
        click(r["confirm_message_id"], "换，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "done")
        self.assertEqual(self.f.rooms(), [OLD, NEW])

    def test_unknown_old(self):
        self.assertEqual(meetings.request_swap(ME, "ev_1", NEW, "17楼-星河", "换", old="云上")["status"], "failed")

    def test_declined_leftover_does_not_count(self):
        self.f.att[-1]["rsvp_status"] = "decline"
        self.assertEqual(self.swap()["status"], "waiting_confirm")


A, B = {"room_id": "omm_a", "room_name": "17楼 创造价值"}, {"room_id": "omm_b", "room_name": "17楼 竹里"}


class Series(Fake):
    """一个重复日程的几场，各有各的参会人和会议室"""
    def __init__(self):
        super().__init__()
        self.ev = {}
        self.state = {}      # room_id → 订上去的状态
        self.reject = set()  # 一起加时，带这间就整批报错

    def add(self, eid, rooms=(), n=0, **kw):
        self.ev[eid] = {"event": dict(self.event, event_id=eid, summary="周例会", start_time={"timestamp": str(BASE + n * 604800)},
                                      end_time={"timestamp": str(BASE + n * 604800 + 3600)}, **kw),
                        "att": [{"type": "user", "user_id": ME, "display_name": "主人", "rsvp_status": "accept"}]
                        + [{"type": "resource", "room_id": r, "display_name": r, "rsvp_status": "accept"} for r in rooms]}

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        tail = url.split("/events/", 1)[-1].split("/")
        if "/events/" not in url or tail[0] not in self.ev:
            return super().request(method, url, headers, params, json, timeout)
        if method == "POST" and tail[-1] == "attendees" and {x.get("room_id") for x in json["attendees"]} & self.reject:
            self.calls.append((method, "/" + "/".join(tail), json))
            return Resp({"code": 190002, "msg": "这间不开放"})
        one = self.ev[tail[0]]
        self.event, self.att = one["event"], one["att"]
        r = super().request(method, url, headers, params, json, timeout)
        for x in self.att:
            if x.get("room_id") in self.state and method == "POST" and tail[-1] == "attendees":
                x["rsvp_status"] = self.state[x["room_id"]]
        one["att"] = self.att
        return r

    def on(self, eid):
        return [x["room_id"] for x in self.ev[eid]["att"] if x["type"] == "resource"]

    def posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/attendees")]


class TestAddRooms(Base):
    """给已有的会加房，原来的不动；点过一次、订齐过，同系列同几间以后直接订"""
    def setUp(self):
        super().setUp()
        self.f = feishu._client = Series()
        token()
        for i in range(1, 5):
            self.f.add(f"sr_{i}", n=i)

    def ask(self, *ids, rooms=(A, B)):
        return meetings.request_add_rooms(ME, [{"event_id": i, "rooms": list(rooms)} for i in ids], "两间要一起订")

    def yes(self, r, label="加，不通知"):
        click(r["confirm_message_id"], label)
        return self.finish(r["id"])

    def test_one_card_all_rooms(self):
        r = self.ask("sr_1", "sr_2", "sr_3")
        self.assertEqual((r["status"], len(self.f.sent), self.f.posts()), ("waiting_confirm", 1, []))   # 没点不动
        for w in ("给这 3 场会加会议室", "17楼 创造价值、17楼 竹里", "以后这个会还订这几间"):
            self.shows(w)
        r = self.yes(r)
        self.assertEqual((r["status"], [x["status"] for x in r["result"]["items"]]), ("done", ["done"] * 3))
        for i in (1, 2, 3):
            self.assertEqual(self.f.on(f"sr_{i}"), ["omm_a", "omm_b"])
            self.assertEqual([x["user_id"] for x in self.f.ev[f"sr_{i}"]["att"] if x["type"] == "user"], [ME])
        self.assertEqual(self.f.on("sr_4"), [])
        self.assertEqual({c[2]["need_notification"] for c in self.f.posts()}, {False})
        self.assertFalse([c for c in self.f.calls if "batch_delete" in c[1] or c[1].endswith("/events")])   # 不退房、不新建
        self.assertEqual(len(self.f.sent), 1)      # 办成了改原卡，不另发

    def test_keeps_what_is_there(self):
        self.f.add("sr_1", rooms=["omm_a", "omm_other"], n=1)
        r = self.ask("sr_1")
        self.shows("已有 omm_other、17楼 创造价值，不动")
        self.assertEqual(self.yes(r)["status"], "done")
        self.assertEqual(self.f.on("sr_1"), ["omm_a", "omm_other", "omm_b"])
        self.assertEqual([[x["room_id"] for x in c[2]["attendees"]] for c in self.f.posts()], [["omm_b"]])

    def test_one_room_only_is_not_done(self):
        self.f.state = {"omm_b": "decline"}
        r = self.yes(self.ask("sr_1", "sr_2"))
        self.assertEqual((r["status"], [x["status"] for x in r["result"]["items"]]), ("partial", ["partial"] * 2))
        self.shows("17楼 竹里 没订上")
        self.assertEqual(self.f.on("sr_1"), ["omm_a"])      # 订上的那间留着，被拒的清掉

    def test_not_confirmed_yet_is_not_done(self):
        self.f.state = {"omm_b": "needs_action"}
        r = self.yes(self.ask("sr_1"))
        self.assertEqual(r["status"], "partial")
        self.assertIn("还没确认", r["result"]["items"][0]["line"])
        self.assertEqual(self.f.on("sr_1"), ["omm_a", "omm_b"])

    def test_batch_rejected_tries_one_by_one(self):
        self.f.reject = {"omm_b"}
        r = self.yes(self.ask("sr_1"))
        self.assertEqual((r["status"], self.f.on("sr_1")), ("partial", ["omm_a"]))
        self.assertIn("这间不开放", r["result"]["items"][0]["line"])

    def test_moved_after_card_is_skipped(self):
        r = self.ask("sr_1", "sr_2")
        self.f.ev["sr_1"]["event"]["start_time"] = {"timestamp": str(BASE + 604800 + 900)}
        r = self.yes(r)
        self.assertEqual([x["status"] for x in r["result"]["items"]], ["failed", "done"])
        self.assertEqual(self.f.on("sr_1"), [])

    def test_refuse(self):
        self.f.add("sr_9", n=9, recurrence="FREQ=WEEKLY")
        self.f.add("sr_8", n=8, event_organizer={"user_id": OTHER})
        for bad in ("sr_9", "sr_8"):
            r = self.ask("sr_1", bad)
            self.assertEqual(r["status"], "failed")
            self.assertIn("第 2 场", r["error"])
        self.assertEqual(self.f.sent, [])
        for bad in ([], [{"event_id": "sr_1"}], [{"event_id": "sr_1", "rooms": [{"room_id": "x"}]}],
                    [{"event_id": "sr_1", "rooms": [A]}, {"event_id": "sr_1", "rooms": [B]}]):
            with self.assertRaises(meetings.MeetingError):
                meetings.request_add_rooms(ME, bad, "x")

    # ---- 免点 ----
    def test_next_one_direct(self):
        self.yes(self.ask("sr_1"))
        n = len(self.f.sent)
        r = self.ask("sr_2", rooms=(B, A))       # 写的先后不同也算同样两间
        self.assertEqual((r["status"], r["confirm_message_id"], len(self.f.sent)), ("done", None, n))
        self.assertEqual(sorted(self.f.on("sr_2")), ["omm_a", "omm_b"])
        self.assertFalse(self.f.posts()[-1][2]["need_notification"])

    def test_direct_but_incomplete_tells_caller_not_card(self):
        self.yes(self.ask("sr_1"))
        n, self.f.state = len(self.f.sent), {"omm_b": "decline"}
        r = self.ask("sr_2")
        self.assertEqual((r["status"], len(self.f.sent)), ("partial", n))
        self.assertIn("17楼 竹里 没订上", r["result"]["items"][0]["line"])

    def test_still_asks(self):
        self.assertEqual(self.ask("sr_1")["status"], "waiting_confirm")          # 从没点过
        self.yes(self.ask("sr_1"))
        self.f.add("other_1", n=1)
        self.f.add("one_0", n=1)
        for ids, rooms in ((["other_1"], (A, B)), (["sr_2"], (A,)), (["one_0"], (A, B)), (["sr_2", "other_1"], (A, B))):
            self.assertEqual(self.ask(*ids, rooms=rooms)["status"], "waiting_confirm", (ids, rooms))

    def test_asks_again_after_partial_only(self):
        self.f.state = {"omm_b": "decline"}
        self.yes(self.ask("sr_1"))
        self.f.state = {}
        self.assertEqual(self.ask("sr_2")["status"], "waiting_confirm")          # 点过但没订齐过，不算

    def test_asks_when_room_was_taken_off(self):
        self.yes(self.ask("sr_1"))
        self.f.ev["sr_1"]["att"] = self.f.ev["sr_1"]["att"][:1]                  # 订齐过又没了
        self.assertEqual(self.ask("sr_1")["status"], "waiting_confirm")
        self.f.ev["sr_2"]["att"].append({"type": "resource", "room_id": "omm_a", "display_name": "17楼 创造价值", "rsvp_status": "removed"})
        self.assertEqual(self.ask("sr_2")["status"], "waiting_confirm")          # 他自己退掉过

    def test_cancel_stops_direct(self):
        self.yes(self.ask("sr_1"))
        self.f.ev["sr_2"]["att"].append({"type": "resource", "room_id": "omm_a", "display_name": "17楼 创造价值", "rsvp_status": "removed"})
        self.yes(self.ask("sr_2"), "先不加")
        self.assertEqual(self.ask("sr_3")["status"], "waiting_confirm")
        self.assertEqual(self.f.on("sr_3"), [])

    def test_already_complete_no_card(self):
        self.f.add("sr_1", rooms=["omm_a", "omm_b"], n=1)
        r = self.ask("sr_1")
        self.assertEqual((r["status"], self.f.sent, self.f.posts()), ("done", [], []))

    def test_cli(self):
        import contextlib, io, tempfile
        from odo import __main__ as cli
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
            json.dump([{"event_id": "sr_1", "rooms": [A, B]}], f)
            f.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["meeting", "add-rooms", "--user", ME, "--file", f.name, "--why", "两间要一起订"])
        self.assertEqual(json.loads(out.getvalue())["status"], "waiting_confirm")
        self.assertEqual(policy.tool_of(["meeting", "add-rooms", "--user", ME])[1], "business")


class TestBook(Base):
    def setUp(self):
        super().setUp()
        token()

    def book(self, **kw):
        return meetings.request_book(ME, "对一下", "2099-12-02 15:00", "2099-12-02 15:30", [OTHER], NEW, "17楼-星河", "约个会", **kw)

    def test_book(self):
        r = self.book()
        self.shows("小禾")
        self.assertFalse([c for c in self.f.calls if c[0] == "POST"])
        click(r["confirm_message_id"], "订，通知参会人")
        self.assertEqual(self.finish(r["id"])["status"], "done")
        self.assertEqual(self.f.rooms(), [NEW])
        uuid.UUID(self.f.create_params["idempotency_key"])   # 飞书只认 UUID，别的写法会报参数校验失败

    def test_book_alone_no_card(self):  # 主人：只建进他自己的日历，没参会人、没会议室，不再发确认卡
        r = meetings.request_book(ME, "面试 Ann", "2099-12-02 15:00", "2099-12-02 15:30", [], None, None, "帮我建个面试日历")
        self.assertEqual(self.finish(r["id"])["status"], "done")
        self.assertFalse(r.get("confirm_message_id"))
        self.assertEqual(self.f.sent, [])   # 确认卡、结果卡都不发，由回他的那条消息说
        self.assertTrue([c for c in self.f.calls if c[0] == "POST"])

    def many(self, **kw):
        return meetings.request_book_many(ME, [
            {"title": "周会", "start": "2099-12-02 15:00", "end": "2099-12-02 15:30", "attendees": [OTHER], "room_id": NEW, "room_name": "17楼-星河"},
            {"title": "复盘", "start": "2099-12-03 10:00", "end": "2099-12-03 11:00", **kw}], "这两个会帮我订了")

    def test_many_one_card(self):  # 主人：一句话要订几个会，一张卡
        r = self.many()
        self.assertEqual(len(self.f.sent), 1)
        for w in ("周会", "复盘", "小禾", "确认订这 2 个会"):
            self.shows(w)
        click(r["confirm_message_id"], "都订，通知参会人")
        r = self.finish(r["id"])
        self.assertEqual((r["status"], [x["status"] for x in r["result"]["items"]]), ("done", ["done", "done"]))
        self.assertEqual(len([c for c in self.f.calls if c[0] == "POST" and c[1].endswith("/events")]), 2)

    def test_many_one_room_fails_other_still_booked(self):
        self.f.rsvp = "decline"
        r = self.many()
        click(r["confirm_message_id"], "都订，不通知")
        r = self.finish(r["id"])
        self.assertEqual((r["status"], [x["status"] for x in r["result"]["items"]]), ("partial", ["partial", "done"]))
        self.shows("没订上")

    def test_many_alone_no_card(self):
        x = {"title": "面试", "start": "2099-12-02 15:00", "end": "2099-12-02 15:30"}
        r = meetings.request_book_many(ME, [x, dict(x, title="面试 2")], "建两场")
        self.assertEqual(self.finish(r["id"])["status"], "done")
        self.assertEqual(self.f.sent, [])

    def test_room_declined_is_partial(self):
        self.f.rsvp = "decline"
        r = self.book()
        click(r["confirm_message_id"], "订，不通知")
        self.assertEqual(self.finish(r["id"])["status"], "partial")

    def test_past(self):
        with self.assertRaises(meetings.MeetingError):
            meetings.request_book(ME, "x", "2020-01-01 10:00", "2020-01-01 11:00", [], None, None, "y")


class TestList(Base):
    def test_list(self):
        token()
        self.f.att.append({"type": "resource", "room_id": "omm_gone", "display_name": "17楼-远山", "rsvp_status": "removed"})
        r = meetings.list_events(ME, "2026-12-01", "2026-12-02", "agent")
        self.assertEqual([(x["event_id"], x["rooms"]) for x in r], [("ev_1", ["17楼-松间"])])

    def test_need_auth(self):
        with self.assertRaises(meetings.NeedAuth):
            meetings.list_events(ME, "2026-12-01", "2026-12-02")
        self.assertEqual(len(self.f.sent), 1)

    def test_cli_entry(self):  # 入口没导入 meetings，命令行一跑就 NameError
        import contextlib, io
        from odo import __main__ as cli
        token()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["meeting", "list", "--user", ME, "--start", "2026-12-01", "--end", "2026-12-02", "--why", "agent"])
        self.assertEqual([x["event_id"] for x in json.loads(out.getvalue())["events"]], ["ev_1"])

    def test_policy(self):
        self.assertEqual(policy.SUB["meeting"][1:], ("read", "business"))


if __name__ == "__main__":
    unittest.main()
