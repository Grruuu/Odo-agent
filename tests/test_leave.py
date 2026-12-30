"""leave.py：提的人休假时卡在他手里的急件"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import json
import time
import unittest
from unittest import mock

from odo import codexreply, leave, policy, rush, store, think, todos, userauth  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))
OID = "ou_he"   # 名单默认是空的（ODO_LEAVE_FOR），测试里自己登记一位


def om(n):
    """编的消息号：够长，rush.OM 才认得出"""
    return "om_" + f"{n:020d}"


def ts(*a):
    return int(datetime.datetime(*a, tzinfo=BJ).timestamp())


def ev(a, b, title="请假中", **kw):
    return dict({"summary": title, "status": "confirmed", "start_time": {"timestamp": str(a)}, "end_time": {"timestamp": str(b)},
                 "description": "年假，回老家"}, **kw)


FRI = (ts(2026, 12, 18, 9), ts(2026, 12, 18, 18, 30))


class LeaveTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        for t in ("todos", "todo_logs", "sends", "messages", "card_actions", "msg_reactions", "chats"):
            c.execute(f"DELETE FROM {t}")
        c.execute("DELETE FROM meta WHERE key LIKE 'leave%' OR key LIKE 'urgent%'")
        c.execute("INSERT INTO chats(chat_id, chat_mode, peer_open_id) VALUES('oc_he','p2p',?)", (OID,))
        self.items, self.scopes = [ev(*FRI)], {leave.SCOPE}
        self.calls = 0

        def ureq(token, method, path, step, **kw):
            self.calls += 1
            if isinstance(self.items, Exception):
                raise self.items
            return {"items": self.items, "has_more": False}
        for p in (mock.patch.dict(leave.FOR, {OID: "小禾"}), mock.patch.object(userauth, "token_scopes", lambda o: self.scopes), mock.patch.object(userauth, "valid_token", lambda o: "t"),
                  mock.patch.object(userauth, "_ureq", ureq)):
            p.start()
            self.addCleanup(p.stop)

    def _todo(self, **kw):
        args = dict(title="六款灯具样品寄出", for_name="小禾", waiting="等小禾点提审卡",
                    next_at=ts(2026, 12, 30, 9), done_when="寄出", chat_id="oc_he", for_open_id=OID)
        args.update(kw)
        due, nxt = args.pop("due_at", ts(2026, 12, 18, 20)), args["next_at"]
        args["next_at"] = int(time.time()) + 86400   # add 不收已经过去的时间：先给个以后的，再改成场景里的，测试才不会到了那天就坏
        tid = todos.add(**args)
        store.db().execute("UPDATE todos SET created_at=?, due_at=?, next_at=? WHERE id=?", (ts(2026, 12, 17, 10), due, nxt, tid))
        store.db().execute("DELETE FROM todo_logs WHERE todo_id=?", (tid,))
        return tid

    def _ask(self, tid, om, at, msg_type="interactive", asks=0):
        c = store.db()
        c.execute("INSERT INTO sends(message_id, chat_id, sent_at, flow, asks, msg_type) VALUES(?,'oc_he',?,'x',?,?)", (om, at, asks, msg_type))
        c.execute("INSERT INTO todo_logs(todo_id, at, by_owner, kind, text) VALUES(?,?,'codex','note',?)", (tid, at, f"已发 {om}"))

    def _logs(self, tid):
        return [(x["kind"], x["text"]) for x in store.db().execute("SELECT kind, text FROM todo_logs WHERE todo_id=? AND by_owner='system' ORDER BY id", (tid,))]

    def _state(self, *a):
        leave.refresh(ts(*a), force=True)
        return leave.status(OID, ts(*a))

    def test_on_and_back(self):
        """休假、恢复：18:30 请完的，算到下个上班日一早；周末不算回来"""
        self.assertEqual(self._state(2026, 12, 18, 8, 50)["state"], "off")
        st = self._state(2026, 12, 18, 11)
        self.assertEqual((st["state"], st["back_bj"]), ("on", "12-21 09:00"))
        self.assertEqual(self._state(2026, 12, 18, 19)["state"], "on")
        self.assertEqual(self._state(2026, 12, 21, 9, 1)["state"], "off")

    def test_half_day_and_joined(self):
        self.items = [ev(ts(2026, 12, 16, 9), ts(2026, 12, 16, 12, 30))]
        self.assertEqual(self._state(2026, 12, 16, 10)["back_bj"], "12-16 12:30")
        self.assertEqual(self._state(2026, 12, 16, 13)["state"], "off")
        # 上午一段、下午一段，第二天又一段：接成一段
        self.items = [ev(ts(2026, 12, 16, 14, 30), ts(2026, 12, 16, 18, 30)), ev(ts(2026, 12, 16, 9), ts(2026, 12, 16, 14, 30)),
                      ev(ts(2026, 12, 17, 9), ts(2026, 12, 17, 12))]
        self.assertEqual(self._state(2026, 12, 16, 10)["back_bj"], "12-17 12:00")

    def test_only_leave_title_no_reason_kept(self):
        """别的日程、撤销了的不算；标题、说明一个字都不存"""
        self.items = [ev(*FRI, title="休假安排讨论会"), ev(*FRI, status="cancelled")]
        self.assertEqual(self._state(2026, 12, 18, 11)["state"], "off")
        self.items = [ev(*FRI)]
        self._state(2026, 12, 18, 11)
        kept = "".join(r[0] for r in store.db().execute("SELECT value FROM meta WHERE key LIKE 'leave%'"))
        self.assertNotIn("年假", kept)
        self.assertNotIn("请假", kept)

    def test_unknown_is_not_leave(self):
        """读不到就是不知道：不沿用上次的，不叫醒"""
        tid = self._todo()
        self._state(2026, 12, 18, 10)
        self.items = RuntimeError("超时")
        self.assertEqual(self._state(2026, 12, 18, 11)["state"], "unknown")
        self.assertEqual(leave.wake(ts(2026, 12, 18, 11, 1)), [])
        self.scopes = set()
        self.assertEqual(self._state(2026, 12, 18, 12)["state"], "unknown")
        self.assertEqual(self._logs(tid), [])
        self.assertIsNone(leave.info(store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone(), ts(2026, 12, 18, 12)))

    def test_wake_once_then_urge_once(self):
        """先叫去办能办的，30 分钟没动静叫加急一次；反复扫不重复"""
        tid = self._todo()
        self._ask(tid, om(1), ts(2026, 12, 18, 11, 10))
        leave.wake(ts(2026, 12, 18, 11, 12))
        logs = self._logs(tid)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0][0], rush.TELL)
        self.assertIn("已有授权", logs[0][1])
        self.assertNotIn("加急一次", logs[0][1])
        self.assertEqual(todos.get(tid)["next_at"], ts(2026, 12, 18, 11, 12))
        for m in (20, 30, 39):
            self.assertEqual(leave.wake(ts(2026, 12, 18, 11, m)), [])
        got = leave.wake(ts(2026, 12, 18, 11, 41))
        self.assertIn(om(1), got[0][1])
        for h in (12, 14, 16, 19):
            self.assertEqual(leave.wake(ts(2026, 12, 18, h, 45)), [])
        # 又发了一条普通提醒，这段休假里也不再叫
        self._ask(tid, om(2), ts(2026, 12, 18, 14, 31), msg_type="post", asks=1)
        self.assertEqual(leave.wake(ts(2026, 12, 18, 15, 30)), [])
        self.assertEqual(len(self._logs(tid)), 2)

    def test_asked_before_leave_counts_from_leave(self):
        """头天傍晚发的，从休假开始那刻起算 30 分钟"""
        tid = self._todo()
        self._ask(tid, om(1), ts(2026, 12, 17, 18))
        self.assertNotIn("加急一次", leave.wake(ts(2026, 12, 18, 9, 5))[0][1])
        self.assertIn("加急一次", leave.wake(ts(2026, 12, 18, 9, 31))[0][1])

    def test_newest_ask_waits_its_own_half_hour(self):
        """刚又问了一条，15:43 不能马上加急它"""
        tid = self._todo()
        self._ask(tid, om(3), ts(2026, 12, 18, 11, 13), msg_type="post", asks=1)
        self._ask(tid, om(4), ts(2026, 12, 18, 15, 42))
        self.assertNotIn("加急一次", leave.wake(ts(2026, 12, 18, 15, 43))[0][1])
        self.assertIn(om(4), leave.wake(ts(2026, 12, 18, 16, 13))[0][1])

    def test_he_responded_no_urge(self):
        tid = self._todo()
        self._ask(tid, om(1), ts(2026, 12, 18, 11, 10))
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES('om_r','oc_he','user',?)", (ts(2026, 12, 18, 11, 20) * 1000,))
        self.assertNotIn("加急一次", leave.wake(ts(2026, 12, 18, 12))[0][1])

    def test_already_urged_or_progress_only(self):
        """那条已经加急过的不再叫；报进展的不算问他"""
        tid = self._todo()
        self._ask(tid, om(5), ts(2026, 12, 18, 10), msg_type="post")
        self.assertNotIn("加急一次", leave.wake(ts(2026, 12, 18, 11))[0][1])
        self._ask(tid, om(1), ts(2026, 12, 18, 11, 10))
        store.set_meta(f"urgent:{om(1)}:{OID}", {"at": 1})
        self.assertEqual(leave.wake(ts(2026, 12, 18, 12)), [])

    def test_digest_message_does_not_count(self):
        """几件事合着说的那条不拿来加急，等为这件单独发的那条"""
        tid, other = self._todo(), self._todo(title="西班牙包裹", waiting="等客人回信", due_at=None)
        for t in (tid, other):
            store.db().execute("INSERT INTO todo_logs(todo_id, at, by_owner, kind, text) VALUES(?,?,'codex','note',?)", (t, ts(2026, 12, 18, 9, 10), f"问在 {om(6)}"))
        store.db().execute("INSERT INTO sends(message_id, chat_id, sent_at, asks, msg_type) VALUES(?,'oc_he',?,1,'interactive')", (om(6), ts(2026, 12, 18, 9, 9)))
        self.assertNotIn("加急一次", leave.wake(ts(2026, 12, 18, 10))[0][1])
        self._ask(tid, om(1), ts(2026, 12, 18, 11, 10))
        self.assertIn(om(1), leave.wake(ts(2026, 12, 18, 11, 41))[0][1])

    def test_what_is_left_alone(self):
        """不急的、期限在他回来以后的、等别人的、说了先不急的、别人的在办：都不叫"""
        for kw in ({"due_at": None, "title": "视频复查", "done_when": "有链接"}, {"due_at": ts(2026, 12, 25, 18), "title": "审初稿", "done_when": "审完"},
                   {"waiting": "等阿澄调拨"}, {"waiting": "等小禾定，她说先不急"},
                   {"for_name": "木子", "for_open_id": "ou_other", "waiting": "等木子定", "chat_id": "oc_x"}):
            self._todo(**{"title": f"样品寄出 {len(kw)} {kw.get('waiting')}", **kw})
        self.assertEqual(store.db().execute("SELECT COUNT(*) FROM todos").fetchone()[0], 5)
        self.assertEqual(leave.wake(ts(2026, 12, 18, 11)), [])

    def test_urgent_item_and_soon_back(self):
        """标了急件的照叫；半天假再过一会就回来的等他回来"""
        tid = self._todo(due_at=None, title="审合同", done_when="审完", urgent="客人今天要", urgent_cost="合同今天截止")
        self.assertEqual([x[0] for x in leave.wake(ts(2026, 12, 18, 11))], [tid])
        store.db().execute("DELETE FROM meta WHERE key LIKE 'leave%'")
        self.items = [ev(ts(2026, 12, 16, 9), ts(2026, 12, 16, 12, 30))]
        self.assertEqual(leave.wake(ts(2026, 12, 16, 11)), [])

    def test_todo_without_open_id(self):
        """只记了会话，从单聊认出是他"""
        tid = self._todo(for_open_id=None)
        self.assertEqual([x[0] for x in leave.wake(ts(2026, 12, 18, 11))], [tid])

    def test_off_hours_no_network(self):
        self._todo()
        self.assertEqual(leave.wake(ts(2026, 12, 18, 20, 30)), [])
        self.assertEqual(leave.wake(ts(2026, 12, 19, 11)), [])
        self.assertEqual(self.calls, 0)
        leave.wake(ts(2026, 12, 18, 11))
        leave.wake(ts(2026, 12, 18, 11, 5))
        self.assertEqual(self.calls, 1)

    def test_said_by_himself(self):
        """他自己说哪天休假：日历读不到也算；说回来了就不算，日历上那段也不算"""
        self.items = RuntimeError("超时")
        now = ts(2026, 12, 17, 15)
        self.assertEqual(leave.say(OID, "2026-12-18", "2026-12-18", "om_a", now), {"start_bj": "12-18 09:00", "end_bj": "12-18 20:00"})
        self.assertEqual(self._state(2026, 12, 18, 11)["state"], "on")
        self.items = [ev(*FRI)]
        self._state(2026, 12, 18, 11)
        leave.clear(OID, ts(2026, 12, 18, 11, 1))
        self.assertEqual(leave.status(OID, ts(2026, 12, 18, 11, 2))["state"], "off")
        self.items = [ev(ts(2026, 12, 24, 9), ts(2026, 12, 25, 18, 30))]
        self.assertEqual(self._state(2026, 12, 24, 10)["state"], "on")   # 以后的假照旧认
        for a in (("ou_other", "2026-12-18", "2026-12-18"), (OID, "2026-12-18", "2026-12-17"), (OID, "2026-12-01", "2026-12-02"), (OID, "周五", "周五")):
            with self.assertRaises(leave.LeaveError):
                leave.say(*a, now=now)

    def test_prompt(self):
        tid = self._todo()
        self._ask(tid, om(1), ts(2026, 12, 18, 11, 10))
        leave.wake(ts(2026, 12, 18, 11, 41))
        with mock.patch.object(store, "now", lambda: ts(2026, 12, 18, 11, 42)):

            t = todos._row(store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())
        json.dumps(t)
        text = "\n".join(codexreply._rush_lines(t))
        self.assertIn("休假中**，12-21 09:00 回来", text)
        self.assertIn("不替小禾点", text)
        self.assertIn(leave.REPORT, text)
        self.assertIn("不再加急", text)
        self.assertEqual(leave.prompt_lines({"leave_info": None}), [])

    def _row_at(self, tid, now):
        with mock.patch.object(store, "now", lambda: now):
            return todos._row(store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())

    def test_not_urgent_but_waiting_for_him(self):
        """没期限没标急，正在等她选，提示里也要有休假和「能定的直接定」；不叫醒、不加急"""
        now = ts(2026, 12, 18, 11)
        kw = dict(title="美国站建折扣码", done_when="两站建好", due_at=None)
        tid = self._todo(waiting="等小禾定两站起日", **kw)
        other = self._todo(waiting="等老周报价", **dict(kw, title="运费试算"))
        off = self._todo(waiting="等小禾定，她说先不急", **dict(kw, title="选题"))
        self.assertEqual(leave.wake(now), [])
        t = self._row_at(tid, now)
        self.assertIsNone(t["leave_info"]["why"])
        text = "\n".join(leave.prompt_lines(t))
        self.assertIn(leave.DECIDE, text)
        self.assertIn(leave.ADVICE, text)
        self.assertIn(leave.REPORT, text)
        self.assertIn("不加急", text)
        self.assertIsNone(self._row_at(other, now)["leave_info"])
        self.assertIsNone(self._row_at(off, now)["leave_info"])
        self.assertIsNone(self._row_at(tid, ts(2026, 12, 21, 10))["leave_info"])

    def _think(self, now, to="oc_he", intent="ask_decision", **kw):
        with mock.patch.object(store, "now", lambda: now):
            return think.save(to, "codex", intent=intent, checked="查过决定和两周对话", need="a", block="b", unasked="无", say="c", **kw)

    def test_ask_gate(self):
        """从回别人的那轮发出去的，也要先被拦一次；写明非她不可才放"""
        now = ts(2026, 12, 18, 11)
        self._state(2026, 12, 18, 11)
        for intent in ("ask_decision", "ask_info"):
            with self.assertRaises(ValueError) as e:
                self._think(now, intent=intent)
            self.assertIn("--must-self", str(e.exception))
        self.assertIsNone(think.latest("oc_he", now))   # 拦下的不留卡，不会被当成想过了
        # 只写了「要她同意换线和费用」，没翻她上午刚点过同样的，照样拦
        with self.assertRaises(ValueError) as e:
            self._think(now, must_self="新渠道收费未定，需本人同意换线和费用")
        self.assertIn(leave.ADVICE, str(e.exception))
        self.assertIn(leave.REPORT, str(e.exception))
        self.assertIn("--past", str(e.exception))
        self.assertIsNone(think.latest("oc_he", now))
        card = self._think(now, must_self="发货确认卡只能她本人点", past="12-18 提审卡也是她自己点的")["card"]
        self.assertEqual((card["must_self"], card["past"]), ("发货确认卡只能她本人点", "12-18 提审卡也是她自己点的"))
        self._think(now, intent="result")                  # 告诉她结果不拦

    def test_ask_gate_left_alone(self):
        """没休假、读不到、别人、群里、她刚说过话：照常问"""
        self._state(2026, 12, 21, 10)
        self._think(ts(2026, 12, 21, 10))
        now = ts(2026, 12, 18, 11)
        self._state(2026, 12, 18, 11)
        c = store.db()
        c.execute("INSERT INTO chats(chat_id, chat_mode, peer_open_id) VALUES('oc_other','p2p','ou_other'),('oc_group','group',NULL)")
        self._think(now, to="oc_other")
        self._think(now, to="oc_group")
        c.execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES('om_t','oc_he','user',?)", ((now - 600) * 1000,))
        self._think(now)
        with self.assertRaises(ValueError):
            self._think(now + 3600)
        self.items = RuntimeError("超时")
        leave.refresh(now, force=True)
        self._think(now + 60)

    def test_policy(self):
        self.assertEqual(policy.tool_of(["leave", "status", "--user", OID])[1], "read")
        self.assertEqual(policy.tool_of(["leave", "set", "--user", OID])[1], "write")


if __name__ == "__main__":
    unittest.main()
