"""todos.py：在办事项结构化"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import json
import subprocess
import unittest
from unittest import mock

from odo import codexreply, store, todos  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


class TodosTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM todos")
        store.db().execute("DELETE FROM todo_logs")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'choice_codex:%'")
        env = mock.patch.dict("os.environ", {"ODO_TODO_EXPIRE_DAYS": "3650"})   # 这里的用例日子是写死的 11 月，别被过期清理收掉
        env.start()
        self.addCleanup(env.stop)

    def _add(self, **kw):
        args = dict(title="Pat 电池单等仓库发出", for_name="张小雨（Nina）", waiting="一号仓交寄",
                    next_at=store.now() + 3600, done_when="已发货有轨迹，已告诉 Nina",
                    goal="Pat 收到电池能用上", deliver_to="Pat Moore（英国客户）")
        args.update(kw)
        return todos.add(**args)

    def test_parse_when(self):
        now = datetime.datetime(2026, 11, 25, 15, 0, tzinfo=BJ)
        self.assertEqual(todos.parse_when("+2h", now), int(now.timestamp()) + 7200)
        self.assertEqual(todos.parse_when("+1d", now), int(now.timestamp()) + 86400)
        self.assertEqual(todos.bj(todos.parse_when("11-26 10:30", now)), "11-26 10:30")
        self.assertEqual(todos.bj(todos.parse_when("11-27", now)), "11-27 10:00")
        self.assertEqual(datetime.datetime.fromtimestamp(todos.parse_when("01-05 09:00", now), BJ).year, 2027)
        with self.assertRaises(todos.TodoError):
            todos.parse_when("明天", now)

    def test_waiting_on_self_runs_now(self):
        """改成等 Odo 自己办、没给时间：马上接着办，不留原来的时间；给了时间照给的（主人 12-08）"""
        tid = self._add(waiting="开发 #87 可按标签读信", next_at=store.now() + 4000)
        todos.note(tid, "能读了，接着筛", waiting="Odo 核对简历、去重并整理面试建议")
        self.assertLessEqual(todos.get(tid)["next_at"], store.now())
        later = store.now() + 7200
        todos.note(tid, "她说明天再给", waiting="Odo 明早汇总", next_at=later)
        self.assertEqual(todos.get(tid)["next_at"], later)
        other = self._add(title="另一件等仓库", next_at=store.now() + 4000)
        todos.note(other, "问了仓库", waiting="一号仓回复")
        self.assertGreater(todos.get(other)["next_at"], store.now())
        r = store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
        self.assertIsNone(todos.precheck(store.db(), {**dict(r), "checks": 5}, store.now() + 60))

    def test_anytime_only(self):
        """夜里只拿标了「夜里可跑」的；可以取消（主人 12-01）"""
        a, b = self._add(title="普通"), self._add(title="等凌晨同步", anytime=True)
        later = store.now() + 7200
        self.assertEqual([t["id"] for t in todos.due(now=later, anytime_only=True)], [b])
        self.assertEqual({t["id"] for t in todos.due(now=later)}, {a, b})
        todos.note(b, "不用了", anytime=False)
        self.assertEqual(todos.due(now=later, anytime_only=True), [])
        todos.note(a, "改成夜里跑", anytime=True)
        todos.note(a, "只记进展")
        self.assertEqual([t["id"] for t in todos.due(now=later, anytime_only=True)], [a], "没提 anytime 的 note 不动它")

    def test_required_fields_and_past_time(self):
        with self.assertRaises(todos.TodoError) as e:
            self._add(waiting="  ", done_when="")
        self.assertIn("等谁或等什么", str(e.exception))
        self.assertIn("怎样算办完", str(e.exception))
        with self.assertRaises(todos.TodoError):
            self._add(next_at=store.now() - 3600)

    def test_goal_and_deliver_filled(self):
        """主人 11-25：建在办自动补最终给谁——主线没写就补成提的人、标题（12-08 不再拒），子项沿用主线"""
        tid = self._add(title="补寄阿宁一台", goal=None, deliver_to="")
        t = todos.get(tid)
        self.assertEqual((t["deliver_to"], t["goal"]), ("张小雨（Nina）", "补寄阿宁一台"))
        self.assertIn("没写的先记成", todos.show([tid])["logs"][0]["text"])
        main = self._add()
        kid = self._add(title="问小唐调货", goal=None, deliver_to=None, parent=main)
        self.assertEqual(todos.get(kid)["deliver_to"], "Pat Moore（英国客户）")

    def _send(self, mid, at, chat="oc_aning", **kw):
        store.db().execute("INSERT INTO sends (chat_id, sent_at, flow, message_id, error) VALUES (?,?,'crm.x',?,?)", (chat, at, mid, kw.get("error")))

    def _clean(self):
        for q in ("DELETE FROM sends", "DELETE FROM card_actions", "DELETE FROM msg_reactions", "DELETE FROM messages WHERE chat_id='oc_aning'"):
            store.db().execute(q)

    # 11-25 周三 ～ 11-27 周五、11-30 周一
    DAY = [int(datetime.datetime(2026, 11, d, 11, 0, tzinfo=BJ).timestamp()) for d in (25, 26, 27, 28, 30)]

    def _asked3(self, **kw):
        self._clean()
        tid = self._add(**dict(dict(title="IG 官号谁在管", goal="知道官号负责人", done_when="拿到负责人", chat_id="oc_aning",
                                    next_at=self.DAY[4], now=self.DAY[0] - 60), **kw))
        for i, d in enumerate(self.DAY[:3]):
            self._send(f"om_{i}", d)
            todos.note(tid, "问了", asked=f"om_{i}")
        return tid

    def test_only_this_todos_questions_count(self):
        """主人 11-30：11-27 那版数单聊里 Odo 连发几条，把等物流的、答应要给的、一次没问过的都收掉了"""
        self._clean()
        tid = self._add(chat_id="oc_aning", next_at=self.DAY[4], now=self.DAY[0])
        for i in range(6):
            self._send(f"om_x{i}", self.DAY[1] + i)
        got = todos.due(claim=True, now=self.DAY[4] + 60)
        self.assertEqual([r["id"] for r in got], [tid])
        self.assertEqual(todos.get(tid)["status"], "open")

    def test_same_day_weekend_failed_recalled_dont_add_up(self):
        self._clean()
        tid = self._add(title="IG 官号谁在管", goal="x", done_when="y", chat_id="oc_aning", next_at=self.DAY[4], now=self.DAY[0])
        self._send("om_a", self.DAY[1]); self._send("om_b", self.DAY[1] + 600); self._send("om_c", self.DAY[3]); self._send("om_d", self.DAY[2])
        self._send("om_e", self.DAY[2], chat="oc_vito")  # 问的是别人
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time, deleted) VALUES('om_d','oc_aning','app',?,1)", (self.DAY[2] * 1000,))
        for m in "abcde":
            todos.note(tid, "问了", asked=f"om_{m}")
        self.assertEqual(todos._unanswered_days(store.db(), todos.get(tid)), 1)
        with self.assertRaises(todos.TodoError):
            todos.note(tid, "问了", asked="om_没发过")

    def test_park_not_close_and_children_stay(self):
        tid = self._asked3()
        kid = self._add(title="问阿宁", chat_id="oc_aning", parent=tid, next_at=self.DAY[4], now=self.DAY[0])
        todos.due(now=self.DAY[4] + 60)
        self.assertIsNone(todos.get(tid)["parked_at"], "不认领只看不动")
        self.assertEqual([r["id"] for r in todos.due(claim=True, now=self.DAY[4] + 60)], [kid])
        r = todos.get(tid)
        self.assertEqual((r["status"], bool(r["parked_at"])), ("open", True))
        self.assertEqual(todos.get(kid)["status"], "open")
        self.assertEqual([x["status_text"] for x in todos.listing() if x["id"] == tid], ["搁着"])
        # 他一说话就接着办
        later = r["parked_at"] + 60
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES('om_u','oc_aning','user',?)", (later * 1000,))
        self.assertIn(tid, [x["id"] for x in todos.due(claim=True, now=max(later, self.DAY[4]) + 60)])
        self.assertIsNone(todos.get(tid)["parked_at"])

    def _says(self, mid, at, parent=None):
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time, parent_id) VALUES(?,'oc_aning','user',?,?)", (mid, at * 1000, parent))

    def _repark(self, tid, at):
        todos.park(tid, "说的是别的事")
        store.db().execute("UPDATE todos SET parked_at=? WHERE id=?", (at, tid))

    def test_chat_wakes_parked_once_then_only_quotes(self):
        """搁着的在办，提的人每聊一句别的就叫醒一轮，十几轮都白跑"""
        self._clean()
        t0 = self.DAY[0]
        tid = self._add(chat_id="oc_aning", next_at=t0 + 60, now=t0)
        todos.note(tid, "问了具体哪件 om_ask1")
        self._repark(tid, t0 + 100)
        self._says("om_c1", t0 + 200)
        todos._unpark_replied(t0 + 210)
        self.assertIsNone(todos.get(tid)["parked_at"], "第一次照旧叫醒")
        self._repark(tid, t0 + 300)
        self._says("om_c2", t0 + 400)
        self._says("om_c3", t0 + 410, parent="om_other")
        todos._unpark_replied(t0 + 420)
        self.assertTrue(todos.get(tid)["parked_at"], "白叫过一次，说别的不再叫")
        self._says("om_c4", t0 + 500, parent="om_ask1")
        todos._unpark_replied(t0 + 510)
        self.assertIsNone(todos.get(tid)["parked_at"], "引用问他的那条，照样叫")

    def test_progress_after_wake_keeps_waking(self):
        self._clean()
        t0 = self.DAY[0]
        tid = self._add(chat_id="oc_aning", next_at=t0 + 60, now=t0)
        self._repark(tid, t0 + 100)
        self._says("om_p1", t0 + 200)
        todos._unpark_replied(t0 + 210)
        todos.note(tid, "他补了尺寸，接着等颜色")
        self._repark(tid, t0 + 300)
        self._says("om_p2", t0 + 400)
        todos._unpark_replied(t0 + 410)
        self.assertIsNone(todos.get(tid)["parked_at"])

    def test_card_click_and_reaction_count_as_reply(self):
        for sql in ("INSERT INTO card_actions (message_id, operator, at) VALUES ('om_2','ou_d',{0})",
                    "INSERT INTO msg_reactions (message_id, emoji_type, operator_type, operator_id, action_time) VALUES ('om_2','OK','user','ou_d',{0}000)"):
            tid = self._asked3(title=sql[:30])
            store.db().execute(sql.format(self.DAY[2] + 60))
            self.assertEqual([r["id"] for r in todos.due(claim=True, now=self.DAY[4] + 60)], [tid])
            todos.close(tid, "x")

    def test_waiting_for_others_resets(self):
        tid = self._asked3()
        todos.note(tid, "改等物流", waiting="老周 补备案")
        self.assertEqual(todos._unanswered_days(store.db(), todos.get(tid)), 0)

    def _group_ask(self, at):
        for tb in ("messages", "sends", "chats", "msg_reactions"):
            store.db().execute(f"DELETE FROM {tb}")
        store.register_chat("oc_g", "group_list", "group")
        store.db().execute("UPDATE chats SET name='老周备案' WHERE chat_id='oc_g'")
        self._msg("om_ask1", at, sender="app", sid="cli", mentions=["ou_riona"])
        store.db().execute("INSERT INTO sends (message_id, chat_id, flow, sent_at) VALUES ('om_ask1','oc_g','oms.sku_filing',?)", (at,))

    def _msg(self, mid, at, sender="user", sid="ou_riona", mentions=(), parent=None, text="[OK]"):
        import json
        store.upsert_message({"message_id": mid, "chat_id": "oc_g", "msg_type": "text", "create_time": at * 1000, "update_time": at * 1000,
                              "sender": {"id": sid, "sender_type": sender}, "body": {"content": json.dumps({"text": text})}, "parent_id": parent,
                              "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})

    def test_group_answer_wakes_the_todo(self):
        # 群里等的人直接回「[OK]」，没引用没 @，不能干等到原定时间
        now = store.now()
        self._group_ask(now - 1200)
        tid = self._add(note="群里报了 L271B（om_ask1）", next_at=now + 9000)
        store.db().execute("UPDATE todo_logs SET at=? WHERE todo_id=?", (now - 1100, tid))
        self._msg("om_x", now - 1000, mentions=["ou_vito"], text="@_user_1 那个你看下")      # 她在跟别人说
        self._msg("om_y", now - 990, parent="om_other", text="好")                            # 她在回别人
        self._msg("om_z", now - 980, sid="ou_lin", text="K-63 需要备案")                      # 别人说的
        self.assertEqual(todos.due(claim=True), [])
        self._msg("om_ok", now - 30)
        self.assertEqual(todos.due(claim=True), [], "刚说完，等她停一下")
        got = todos.due(claim=True, now=now + 60)
        self.assertEqual([t["id"] for t in got], [tid])
        self.assertIn("om_ok", got[0]["logs"][-1]["text"])
        self.assertEqual(todos.get(tid)["parked_at"], None)
        # Codex 看过、改了下次时间：同一条不再叫醒
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, tid))
        self.assertEqual(todos.due(claim=True, now=now + 120), [])

    def test_group_reaction_wakes_and_old_answers_do_not(self):
        now = store.now()
        self._group_ask(now - 1200)
        tid = self._add(note="群里报了（om_ask1）", next_at=now + 9000)   # 现在才记进展，之前的回应已经看过
        self._msg("om_ok", now - 600)
        self.assertEqual(todos.due(claim=True, now=now + 120), [])
        store.db().execute("INSERT INTO msg_reactions (message_id, emoji_type, operator_type, operator_id, action_time) VALUES ('om_ask1','OK','user','ou_riona',?)",
                           ((now + 60) * 1000,))
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=now + 180)], [tid])

    def test_p2p_reaction_wakes_once_with_meaning(self):
        """替提的人私聊问第三个人能给几件，她回了个 ❌，在办不能一直写着等她回数"""
        now = store.now()
        for tb in ("messages", "sends", "chats", "msg_reactions"):
            store.db().execute(f"DELETE FROM {tb}")
        store.register_chat("oc_p", "p2p_list", "p2p", "ou_star")
        store.upsert_message({"message_id": "om_q", "chat_id": "oc_p", "msg_type": "text", "create_time": (now - 1200) * 1000,
                              "update_time": (now - 1200) * 1000, "sender": {"id": "cli", "sender_type": "app"},
                              "body": {"content": json.dumps({"text": "四款各能给几件呀？"})}})
        store.db().execute("INSERT INTO sends (message_id, chat_id, flow, sent_at) VALUES ('om_q','oc_p','crm.ask',?)", (now - 1200,))
        tid = self._add(note="已私聊问老周（om_q）", next_at=now + 9000)
        other = self._add(title="别的事", note="跟这条无关", next_at=now + 9000)
        self.assertEqual(todos.due(claim=True, now=now), [])
        react = "INSERT INTO msg_reactions (message_id, emoji_type, operator_type, operator_id, action_time) VALUES ('om_q',?,?,?,?)"
        store.db().execute(react, ("Typing", "app", "cli", (now + 5) * 1000))   # Odo 自己贴的不算
        store.db().execute(react, ("CrossMark", "user", "ou_star", (now + 10) * 1000))
        self.assertEqual(todos.due(claim=True, now=now + 30), [], "刚点，等她停一下")
        got = todos.due(claim=True, now=now + 80)
        self.assertEqual([t["id"] for t in got], [tid])
        self.assertNotIn(other, [t["id"] for t in got])
        self.assertIn("om_q 私聊贴了表情 CrossMark", got[0]["logs"][-1]["text"])
        self.assertIn("不归我管", got[0]["logs"][-1]["text"])
        # Codex 看过、改了下次时间：同一个表情不再叫醒，换了个表情再叫
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, tid))
        self.assertEqual(todos.due(claim=True, now=now + 200), [])
        store.db().execute(react, ("OK", "user", "ou_star", (now + 210) * 1000))
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=now + 300)], [tid])

    def test_p2p_old_reaction_ignored(self):
        now = store.now()
        for tb in ("messages", "sends", "chats", "msg_reactions"):
            store.db().execute(f"DELETE FROM {tb}")
        store.register_chat("oc_p", "p2p_list", "p2p", "ou_star")
        store.upsert_message({"message_id": "om_q", "chat_id": "oc_p", "msg_type": "text", "create_time": (now - 9 * 86400) * 1000,
                              "update_time": (now - 9 * 86400) * 1000, "sender": {"id": "cli", "sender_type": "app"},
                              "body": {"content": json.dumps({"text": "在吗"})}})
        store.db().execute("INSERT INTO sends (message_id, chat_id, flow, sent_at) VALUES ('om_q','oc_p','x',?)", (now - 9 * 86400,))
        self._add(note="问过（om_q）", next_at=now + 9000)
        store.db().execute("INSERT INTO msg_reactions VALUES ('om_q','OK','user','ou_star',?,0)", ((now - 3 * 86400) * 1000,))
        self.assertEqual(todos.due(claim=True, now=now), [])

    def _card(self, mid="om_card1", chosen_at=None):
        store.db().execute("DELETE FROM choice_cards")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'choice_seen:%' OR key=?", (todos.CLICK_SINCE,))
        store.db().execute("""INSERT INTO choice_cards (message_id, chat_id, flow, question, options, status, chosen_label, chosen_value, operator, chosen_at)
                              VALUES (?, 'oc_r', 'oms.物流报价', '用哪组价呀？', '[]', ?, '卡派 4.6', '"卡派 4.6"', 'ou_rachel', ?)""",
                           (mid, "chosen" if chosen_at else "open", chosen_at))

    def _click(self, at, mid="om_card1"):
        store.db().execute("UPDATE choice_cards SET status='chosen', chosen_label='卡派 4.6', chosen_value='\"卡派 4.6\"', operator='ou_rachel', chosen_at=? WHERE message_id=?", (at, mid))

    def _asked_card(self, now, logged):
        tid = self._add(title="报价待阿宁定", next_at=now + 50000)
        store.db().execute("UPDATE todos SET asked='[\"om_card1\"]' WHERE id=?", (tid,))
        store.db().execute("UPDATE todo_logs SET at=? WHERE todo_id=?", (logged, tid))
        return tid

    def test_click_wakes_the_todo_once(self):
        """他晚上点了卡，在办排在次日早上，不能一个多小时没人接"""
        now = store.now()
        self._card()
        tid = self._asked_card(now, now)
        self.assertEqual(todos.due(claim=True, now=now), [])
        self._click(now + 100)
        self.assertEqual(todos.due(claim=True, now=now + 120), [], "刚点，等当轮的 choice --wait 先读")
        got = todos.due(claim=True, now=now + 170)
        self.assertEqual([t["id"] for t in got], [tid])
        self.assertIn("卡派 4.6", got[0]["logs"][-1]["text"])
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, tid))
        self.assertEqual(todos.due(claim=True, now=now + 400), [], "同一张卡只叫一次")

    def test_click_wakes_when_card_id_follows_chinese(self):
        """进展里写「已发确认卡om_…，」，编号紧跟汉字也要认出来，不然他点了按钮没人接"""
        now = store.now()
        for text in ("已发确认卡om_card1，待本人点", "已发确认卡 om_card1", "确认卡（om_card1）"):
            with self.subTest(text):
                self._card()
                tid = self._add(title=f"等点：{text}", note=text, next_at=now + 50000)
                store.db().execute("UPDATE todo_logs SET at=? WHERE todo_id=?", (now, tid))
                todos.due(claim=True, now=now)   # 第一次只记下上线时间
                self._click(now + 100)
                got = [t for t in todos.due(claim=True, now=now + 170) if t["id"] == tid]
                self.assertEqual(len(got), 1)
                self.assertIn("按钮卡点了", got[0]["logs"][-1]["text"])
                store.db().execute("UPDATE todos SET status='done' WHERE id=?", (tid,))

    def test_due_clicked_only(self):
        """办完一组问一次：只给刚点了的；领了没轮到的也给、不多算一次查看；正在办的不动"""
        now = store.now()
        self._card()
        tid = self._asked_card(now, now)
        other = self._add(title="别的到点的", next_at=now - 5)
        self.assertEqual([(t["id"], t["clicked"]) for t in todos.due(claim=True, now=now)], [(other, False)])
        self._click(now + 100)
        self.assertEqual(todos.due(clicked_only=True, now=now + 170), [], "不认领就不动")
        got = todos.due(claim=True, clicked_only=True, no_handoff=True, waiting=[str(other)], now=now + 170)
        self.assertEqual([(t["id"], t["clicked"], t["checks"]) for t in got], [(tid, True, 1)])
        self.assertEqual(todos.due(claim=True, clicked_only=True, waiting=[other], now=now + 180), [], "同一次点击只给一次")
        # 领了、还没轮到的时候被点
        self._card()
        store.set_meta(todos.CLICK_SINCE, now)
        store.db().execute("DELETE FROM todo_logs WHERE todo_id=? AND kind='clicked'", (tid,))
        self._click(now + 200)
        self.assertEqual(todos.due(claim=True, clicked_only=True, now=now + 300), [], "正在办的不动")
        got = todos.due(claim=True, clicked_only=True, waiting=[tid, other], now=now + 300)
        self.assertEqual([(t["id"], t["clicked"], t["checks"]) for t in got], [(tid, True, 1)])
        # 领了没办就重启、放回来的：新进程照样认得是刚点的
        todos.release(tid)
        self.assertEqual([(t["id"], t["clicked"]) for t in todos.due(claim=True, now=now + 310)], [(tid, True)])

    def test_due_clicked_only_inproc(self):
        from odo import hubclient
        r = hubclient.run_inproc(["todo", "due", "--claim", "--minutes", "30", "--no-handoff", "--clicked-only", "--waiting", "1,2"])
        self.assertEqual((r["code"], json.loads(r["stdout"])), (0, []))

    def test_message_ids_in_notes(self):
        ids = todos._OM.findall("卡om_a1、om_b2 引用om_c3出新卡（om_d4）room_e5 xom_f6")
        self.assertEqual(ids, ["om_a1", "om_b2", "om_c3", "om_d4"])


    def test_click_on_card_not_in_any_todo_adopts_one(self):
        """12-02：Codex 发的卡没记进在办、当轮也没读到，点了补建一件马上到点的在办；开发会话发的、已读的、记过的都不补"""
        from odo import choices
        now = store.now()
        self._card()
        todos.due(claim=True, now=now)              # 记下上线时间
        self._click(now + 10)
        self.assertEqual(todos.due(claim=True, now=now + 100), [], "开发会话发的卡不补")
        with mock.patch("odo.owner.current", return_value="codex"):
            choices.mark_codex({"message_id": "om_card1"})
        self.assertEqual(todos.due(claim=True, now=now + 40), [], "刚点，等当轮先读")
        got = todos.due(claim=True, now=now + 100)
        self.assertEqual(len(got), 1)
        t = got[0]
        self.assertEqual((t["chat_id"], t["for_open_id"], t["source_message_id"]), ("oc_r", "ou_rachel", "om_card1"))
        self.assertIn("卡派 4.6", t["logs"][-1]["text"])
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, t["id"]))
        self.assertEqual(todos.due(claim=True, now=now + 400), [], "同一张卡只补一次")
        todos.close(t["id"], "办完了")
        self.assertEqual(todos.due(claim=True, now=now + 500), [], "办完了也不再补")

    def test_click_codex_read_or_todo_has_it_not_adopted(self):
        from odo import choices
        now = store.now()
        self._card()
        todos.due(claim=True, now=now)
        with mock.patch("odo.owner.current", return_value="codex"):
            choices.mark_codex({"message_id": "om_card1"})
        self._click(now + 10)
        with mock.patch("odo.owner.current", return_value="codex"):
            choices.mark_seen(choices.get_choice("om_card1"))
        self.assertEqual(todos.due(claim=True, now=now + 100), [], "当轮读到了")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'choice_seen:%'")
        tid = self._add(title="另一件", next_at=now + 50000)
        todos.note(tid, "问了 om_card1 等她选")
        got = todos.due(claim=True, now=now + 100)
        self.assertEqual([x["title"] for x in got if x["title"].startswith("按钮卡点了")], [], "进展里写过这张卡，归那件在办管")

    def test_click_before_the_note_still_wakes(self):
        """写进展时她刚好点了：--asked 的不看先后"""
        now = store.now()
        self._card()
        todos.due(claim=True, now=now)
        tid = self._asked_card(now, now + 20)
        self._click(now + 10)
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=now + 100)], [tid])

    def test_click_codex_has_read_does_not_wake(self):
        from odo import choices
        now = store.now()
        self._card()
        todos.due(claim=True, now=now)
        self._asked_card(now, now)
        self._click(now + 10)
        with mock.patch("odo.owner.current", return_value="local_dev"):
            choices.mark_seen(choices.get_choice("om_card1"))
        self.assertFalse(choices.seen("om_card1"), "开发会话查的不算")
        with mock.patch("odo.owner.current", return_value="codex"):
            choices.mark_seen(choices.get_choice("om_card1"))
        self.assertEqual(todos.due(claim=True, now=now + 100), [])

    def test_click_not_while_checking_nor_old_ones_nor_already_logged(self):
        now = store.now()
        self._card(chosen_at=now - 500)      # 上线前点的
        tid = self._asked_card(now, now - 600)
        todos.due(claim=True, now=now)
        self.assertEqual(todos.due(claim=True, now=now + 100), [])
        self._click(now + 200)
        store.db().execute("UPDATE todos SET checking_until=? WHERE id=?", (now + 900, tid))
        self.assertEqual(todos.due(claim=True, now=now + 300), [], "正在看")
        store.db().execute("UPDATE todos SET checking_until=NULL, asked=NULL WHERE id=?", (tid,))
        store.db().execute("UPDATE todo_logs SET text='她点了 om_card1', at=? WHERE todo_id=?", (now + 250, tid))
        self.assertEqual(todos.due(claim=True, now=now + 300), [], "点完才写的进展，已经知道结果")
        store.db().execute("UPDATE todo_logs SET text='发了卡 om_card1，等她选', at=? WHERE todo_id=?", (now + 150, tid))
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=now + 300)], [tid], "没写 --asked，进展里记着卡也行")

    def test_watch_wakes_when_the_person_speaks(self):
        """等的人把定好的数发在群里只 @ 了别人；建在办时写明等谁在哪个群，她一说就叫起来"""
        now = store.now()
        self._group_ask(now - 1200)
        with self.assertRaises(todos.TodoError):
            self._add(title="看不懂的 watch", watch=["oc_g"])
        tid = self._add(title="等小唐定数", next_at=now + 90000, watch=["oc_g|ou_ws|发|数量"])
        at = now + 100
        self._msg("om_w0", at, sid="ou_lin", text="T122可以发1000")                       # 别人
        self._msg("om_w1", at + 1, sid="ou_ws", text="早上好")                             # 不是要等的话
        self.assertEqual(todos.due(claim=True, now=at + 200), [])
        self._msg("om_w2", at + 210, sid="ou_ws", mentions=["ou_lin"], text="@_user_1 T122可以发1000")
        self.assertEqual(todos.due(claim=True, now=at + 230), [], "等她说完")
        got = todos.due(claim=True, now=at + 300)
        self.assertEqual([t["id"] for t in got], [tid])
        self.assertIn("om_w2", got[0]["logs"][-1]["text"])
        # 跑着的时候她又说了一句：这一轮收尾之后还会再叫，不因为写了进展就漏掉
        self._msg("om_w3", at + 400, sid="ou_ws", text="K-02 也发")
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, tid))
        self.assertEqual(todos.due(claim=True, now=at + 500), [], "十分钟内不重复叫")
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=at + 1000)], [tid])
        store.db().execute("UPDATE todos SET checking_until=NULL, next_at=? WHERE id=?", (now + 90000, tid))
        todos.note(tid, "数齐了", watch=["none"])
        self._msg("om_w4", at + 5000, sid="ou_ws", text="再发一个")
        self.assertEqual(todos.due(claim=True, now=at + 5200), [])

    def test_goods_or_money_escalate_once_not_parked(self):
        tid = self._asked3(title="跟到阿澄的 K-60 实际揽收")
        said = []
        for _ in range(2):
            got = todos.due(claim=True, now=self.DAY[4] + 60, notify=said.append)
            self.assertEqual([r["id"] for r in got], [tid])
            todos.release(tid)
        self.assertEqual(len(said), 1)
        self.assertIsNone(todos.get(tid)["parked_at"])
        self.assertIn("已经报给主人", codexreply.build_todo_prompt(got[0]))

    def test_reopen(self):
        main = self._add(); kid = self._add(title="问小唐", parent=main)
        todos.close(main, "误收", close_children=True)
        todos.reopen(kid, "误收", store.now() + 60)  # 主线没放回来：这条单独办
        self.assertEqual((todos.get(main)["status"], todos.get(kid)["status"], todos.get(kid)["parent_id"]), ("done", "open", None))
        todos.reopen(main, "误收", store.now() + 60)
        self.assertEqual((todos.get(main)["status"], todos.get(main)["result"]), ("open", None))
        with self.assertRaises(todos.TodoError):
            todos.reopen(main, "误收", store.now() + 60)

    def test_duplicate_open(self):
        tid = self._add()
        with self.assertRaises(todos.TodoError) as e:
            self._add()
        self.assertIn(f"#{tid}", str(e.exception))
        todos.close(tid, "已发货")
        self._add()  # 闭环之后同一件可以再建

    def test_due_claim_note_close(self):
        tid = self._add(next_at=store.now() + 60)
        self.assertEqual(todos.due(now=store.now()), [])
        later = store.now() + 120
        got = todos.due(claim=True, now=later)
        self.assertEqual([t["id"] for t in got], [tid])
        self.assertEqual(got[0]["logs"][0]["kind"], "add")
        self.assertEqual(todos.due(claim=True, now=later + 10), [])  # 认领中不重复拿
        todos.note(tid, "仓库还没交寄，问了小唐", next_at=later + 86400, waiting="小唐回调货")
        r = todos.get(tid)
        self.assertEqual(r["waiting_on"], "小唐回调货")
        self.assertIsNone(r["checking_until"])
        self.assertEqual(r["checks"], 1)
        todos.close(tid, "11-26 已出库，已告诉 Nina")
        r = todos.get(tid)
        self.assertEqual((r["status"], r["result"]), ("done", "11-26 已出库，已告诉 Nina"))
        with self.assertRaises(todos.TodoError):
            todos.note(tid, "再记一笔")
        kinds = [x["kind"] for x in todos.logs(tid)]
        self.assertEqual(kinds, ["add", "note", "done"])


    def test_goal_deliver_and_children(self):
        """主人 11-25：提的人要资料其实是给另一个同事——记下最终给谁，拆成几条路一起跑"""
        main = self._add(title="星环资料", waiting="老周回立项原文", goal="木子写出 US Marketing 策划案", deliver_to="木子",
                         chat_id="oc_c", done_when="木子拿到资料")
        kid = self._add(title="直接问木子缺哪几样", waiting="Nina 同意直接找木子", parent=main, goal=None, deliver_to=None)
        k = todos.get(kid)
        self.assertEqual((k["goal"], k["deliver_to"], k["chat_id"], k["parent_id"]), ("木子写出 US Marketing 策划案", "木子", "oc_c", main))
        with self.assertRaises(todos.TodoError):
            self._add(title="孙子项", parent=kid)  # 只拆一层
        self.assertEqual([t["id"] for t in todos.listing(person="木子")], [main, kid])
        with self.assertRaises(todos.TodoError) as e:
            todos.close(main, "办完了")
        self.assertIn(f"#{kid}", str(e.exception))
        # 子项收了，主线马上到点
        todos.close(kid, "Nina 说她来转")
        self.assertLessEqual(todos.get(main)["next_at"], store.now())
        self.assertIn(f"子项 #{kid}", todos.logs(main)[-1]["text"])
        row = todos.due(now=store.now() + 1)[0]
        self.assertEqual(row["children"][0]["status"], "done")
        p = codexreply.build_todo_prompt(row)
        self.assertIn("结果最终给谁：木子", p)
        self.assertIn("换个角度", p)
        self.assertIn(f"--parent {main}", p)
        # 主线一起收子项
        kid2 = self._add(title="另一条路", waiting="x", parent=main, goal=None, deliver_to=None)
        todos.close(main, "木子拿到了", close_children=True)
        self.assertEqual(todos.get(kid2)["status"], "dropped")

    def test_todo_prompt(self):
        tid = self._add()
        t = todos.due(now=store.now() + 7200)[0]
        p = codexreply.build_todo_prompt(t)
        self.assertIn(f"todo done {tid}", p)
        self.assertIn(f"todo note {tid}", p)
        self.assertIn("一号仓交寄", p)
        self.assertIn("已发货有轨迹", p)
        self.assertIn("你提的方案她没肯定，就别再推", p)  # 11-27 AU05：被质疑的提议别一轮轮再推
        self.assertTrue(codexreply.build_todo_prompt(t, resumed=True).startswith("又到点了"))

    def test_todo_prompt_trims_long_logs_and_resumed_delta(self):
        """12-18 额度优化：首次/合跑超长日志只带首条 + 最近 15 条；续接只带最近增量；不改底层 logs"""
        logs = [{"at_bj": f"12-18 10:{i:02d}", "by_owner": "codex" if i % 2 == 0 else "system", "kind": "note",
                 "text": f"记录编号-{i:02d}"} for i in range(25)]
        t = dict(id=171, title="阿宁 样品寄出", for_name="Tess", waiting_on="等签收", done_when="签收",
                 next_bj="12-18 17:00", checks=20, logs=logs)
        fresh = codexreply.build_todo_prompt(t, resumed=False, with_chat=False)
        self.assertIn("记录编号-00", fresh)
        self.assertNotIn("记录编号-05", fresh)
        self.assertIn("记录编号-10", fresh)
        self.assertIn("记录编号-24", fresh)
        self.assertIn("省略中间 9 条", fresh)
        self.assertIn("todo show 171 --all", fresh)
        self.assertNotIn("就是 todo show 的全部内容", fresh)

        # 续接且上次 codex 检查是倒数第 2 条（index 23）：保底带最近 5 条（20..24），不再全量复贴
        logs2 = [dict(x, by_owner="system") for x in logs]
        logs2[23]["by_owner"] = "codex"
        resumed = codexreply.build_todo_prompt(dict(t, logs=logs2), resumed=True, with_chat=False)
        self.assertIn("续接原对话", resumed)
        self.assertNotIn("记录编号-00", resumed)
        self.assertNotIn("记录编号-19", resumed)
        self.assertIn("记录编号-20", resumed)
        self.assertIn("记录编号-24", resumed)

        # 续接期间系统/开发记了 10 条新日志（上次 codex 在 index 14）：从 14 到 24 全带齐
        logs3 = [dict(x, by_owner="system") for x in logs]
        logs3[14]["by_owner"] = "codex"
        resumed_many = codexreply.build_todo_prompt(dict(t, logs=logs3), resumed=True, with_chat=False)
        self.assertIn("记录编号-14", resumed_many)
        self.assertIn("记录编号-24", resumed_many)
        self.assertNotIn("记录编号-13", resumed_many)

    def test_internal_step_not_sent(self):
        """子项办完的结果交回主线，不私聊发给提的人"""
        main = self._add(title="周一销量首报", goal="专项群收到周报", deliver_to="各专项群")
        kid = self._add(title="核对半年趋势底数", parent=main, deliver_to=f"在办 #{main}，随首报发群")
        row = [t for t in todos.due(now=store.now() + 7200) if t["id"] == kid][0]
        p = codexreply.build_todo_prompt(row)
        self.assertIn("不发给任何人", p)
        self.assertNotIn("把结果告诉", p)
        normal = [t for t in todos.due(now=store.now() + 7200) if t["id"] == main][0]
        self.assertIn("把结果告诉", codexreply.build_todo_prompt(normal))

    def test_referrer_is_not_told(self):
        """提的人只是引荐：办完别把被引荐人的结果报给他"""
        self._add()
        t = todos.due(now=store.now() + 7200)[0]
        p = codexreply.build_todo_prompt(t)
        self.assertIn("只是引荐", p)
        self.assertIn(f"**不告诉 {t['for_name']}**", p)
        self.assertIn("照常告诉", p)
        self.assertIn("只是引荐、没要听结果的，不提", codexreply.build_person_todos_prompt([t]))

    def test_own_action_is_not_reported_back(self):
        """查到的那一步是提的人自己做的，不当新消息再报给他"""
        self._add()
        t = todos.due(now=store.now() + 7200)[0]
        p = codexreply.build_todo_prompt(t)
        self.assertIn("再看这一步是谁做的", p)
        self.assertIn(f"就是 {t['for_name']} 自己做的，**不告诉 {t['for_name']}**", p)
        self.assertIn("别人做的照常告诉", p)
        self.assertIn("操作人就是他自己的，也不提", codexreply.build_person_todos_prompt([t]))

    def test_no_answer_goes_back_to_the_asker_not_owner(self):
        """提的人的事没答案，回去问提的人，不跑去问主人"""
        t = dict(id=132, title="跟进意大利退件", for_name="周阿宁（Iris）", waiting_on="Iris 回话", done_when="查清",
                 next_bj="12-01 10:00", checks=8, logs=[])
        p = codexreply.build_todo_prompt(t)
        self.assertIn("再问本人一次", p)
        self.assertIn("别拿「要不要再问」", p)
        self.assertNotIn("货、钱的事不搁，私聊主人", p)
        self.assertNotIn("报给主人拍板", p)
        p = codexreply.build_todo_prompt(dict(t, escalated_at=1))  # 满三天已经报过的：不再问对方
        self.assertIn("已经报给主人", p)
        self.assertNotIn("再问本人一次", p)
        self.assertNotIn("「该找谁」去问主人", codexreply.build_todo_prompt(dict(t, for_name="主人")))  # 他自己的事照常问他

    def test_owner_task_waiting_on_colleague_does_not_ask_owner(self):
        """记在主人名下、等的是别的同事的事：不回头问他「她跟你说过吗？要我再问她吗？」"""
        t = dict(id=412, title="核对小禾的成本栏", for_name="主人", waiting_on="小禾回话", done_when="查清",
                 next_bj="12-11 10:00", checks=3, logs=[])
        p = codexreply.build_todo_prompt(t)
        self.assertIn("别拿「他回过你没」「要不要再问」", p)
        self.assertNotIn("先私聊问 主人 他有没有单独回过", p)
        p = codexreply.build_todo_prompt(dict(t, for_name="周小禾（Nina）"))  # 同事提的照旧先问提的人
        self.assertIn("先私聊问 周小禾（Nina） 他有没有单独回过", p)

    def test_handoff_mismatch_goes_by_current_facts_not_owner(self):
        """转交写的数跟表里最新的对不上：按现在查到的说，不私聊主人问「按这个数说，对吗？」"""
        t = dict(id=580, title="转交：补两点", for_name="周木子（Mina）", chat_id="oc_x", for_open_id="ou_x",
                 logs=[dict(at_bj="12-11 21:09", text="主人看了……阿宁约 611 万")])
        p = codexreply.build_handoff_prompt(t)
        self.assertIn("别回头问主人", p)
        self.assertIn("数以库里、表里最新的为准", p)
        self.assertNotIn("私聊主人问一句", p)
        self.assertNotIn("结果：问了主人", p)
        self.assertNotIn("不加不减", p)

    def test_run_todo_bumps_when_codex_leaves_it(self):
        """Codex 跑完既没收尾也没改下次时间：顺延 2 小时，别下一分钟又拿到"""
        tid = self._add(next_at=store.now() + 60)
        t = todos.due(claim=True, now=store.now() + 120)[0]
        calls = []

        def fake_odo(*args, timeout=120):
            calls.append(args)
            from odo import __main__ as cli
            import io
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                try:
                    cli.main(list(args))
                except SystemExit:
                    pass
            return subprocess.CompletedProcess(args, 0, buf.getvalue(), "")

        with mock.patch.object(codexreply, "odo", fake_odo), \
             mock.patch.object(codexreply, "run_codex", return_value=(0, "th_1", "结果：还在等")), \
             mock.patch.object(codexreply, "record"), mock.patch.object(codexreply, "save_state"), \
             mock.patch.object(codexreply, "load_state", return_value={"chats": {}, "handled": {}, "jobs": {}}):
            codexreply.run_todo(t)
        r = todos.get(tid)
        self.assertGreater(r["next_at"], t["next_at"] + 3600)
        self.assertIsNone(r["checking_until"])
        self.assertIn("自动顺延", todos.logs(tid)[-1]["text"])

    # ---- 写着单号就自动挂监控（主人 12-09）：systems.json 里登记了 watch_cmd + watch_pattern 的系统 ----
    def _systems(self):
        p = mock.patch("odo.systems.all_systems", return_value={
            "crm": {"label": "CRM", "watch_cmd": "echo '{}'", "watch_pattern": r"BX-\d{4}"},
            "oms": {"label": "OMS", "watch_cmd": "echo '{}'", "watch_pattern": r"CG-\d{4}"},
            "wiki": {"label": "没登记怎么查的系统", "watch_pattern": r"WK-\d{4}"}})
        p.start()
        self.addCleanup(p.stop)

    def _rules(self, tid):
        return [(x.get("type"), x.get("ticket")) for x in (json.loads(todos.get(tid)["watch"] or "null") or {}).get("rules") or []]

    def test_auto_watch_on_add(self):
        """标题、在等的事里写着单号，建的时候就挂上，不靠代回记得"""
        self._systems()
        tid = self._add(title="小禾 BX-1024 等出库", for_open_id="ou_xiaohe", waiting="等仓库出库和快递揽收")
        self.assertEqual(self._rules(tid), [("crm", "BX-1024")])
        self.assertIn("自动挂了监控：crm|BX-1024", todos.logs(tid)[0]["text"])
        # 两个系统的单号都认；没登记 watch_cmd 的系统、认不出的单号不认
        tid = self._add(title="阿澄 CG-2031 等选仓", waiting="等 BX-1025 签收，WK-0001 和 PO2612090001 不管")
        self.assertEqual(self._rules(tid), [("crm", "BX-1025"), ("oms", "CG-2031")])

    def test_auto_watch_respects_what_was_given(self):
        self._systems()
        # 特意不盯
        tid = self._add(title="BX-1026 等出库", for_open_id="ou_xiaohe", watch=["none"])
        self.assertIsNone(todos.get(tid)["watch"])
        # 自己已经挂了同一张：不重复；另外写的规则留着
        tid = self._add(title="BX-1027 等出库", for_open_id="ou_xiaohe", watch=["crm|BX-1027", "oc_g|ou_a|到了"])
        self.assertEqual(self._rules(tid), [("crm", "BX-1027"), (None, None)])
        self.assertNotIn("自动挂了监控", todos.logs(tid)[0]["text"])
        # 一件最多盯 3 张
        tid = self._add(title="四张单 BX-1031 BX-1032 BX-1033 BX-1034", for_open_id="ou_xiaohe")
        self.assertEqual(len(self._rules(tid)), todos.AUTO_WATCH_MAX)
        # 转交是交给 Codex 发的话，不是等单子
        tid = self._add(title=todos.HANDOFF_PREFIX + "BX-1035 已发出", for_open_id="ou_xiaohe", waiting="Codex 来发")
        self.assertIsNone(todos.get(tid)["watch"])

    def test_carrier_wait_is_not_a_list_of_names(self):
        """只挂了邮件监控、等的却是包裹：名单外的承运商也要认得出，不能当成监控看得全"""
        for waiting, blind in (("等某某速运的快递送到客户手里", True), ("等包裹到货", True), ("等 Canada Post 过海关", True),
                               ("等 Hana 在原邮件回复链接", False)):
            tid = self._add(title=f"客户跟进 {waiting}", waiting=waiting, watch=["mail|th4039"])
            self.assertEqual(todos.watch_blind(todos.get(tid)), blind, waiting)

    def test_auto_watch_on_note_only_for_new_numbers(self):
        self._systems()
        tid = self._add(title="小禾 给客户寄东西", for_open_id="ou_xiaohe", waiting="等小禾确认地址")
        self.assertIsNone(todos.get(tid)["watch"])
        todos.note(tid, "已提审", waiting="等 BX-1027 审批通过、仓库出库")
        self.assertEqual(self._rules(tid), [("crm", "BX-1027")])
        self.assertIn("自动挂了监控：crm|BX-1027", todos.logs(tid)[-1]["text"])
        # 他特意不盯之后，在等的事里还是这张单：不再挂回去
        todos.note(tid, "先不盯", watch=["none"])
        self.assertIsNone(todos.get(tid)["watch"])
        todos.note(tid, "还在等", waiting="等 BX-1027 出库")
        self.assertIsNone(todos.get(tid)["watch"])
        # 已有的监控（连同代回进程报的在盯）留着，只把新单号并进去
        tid = self._add(title="阿澄 CG-2031 等选仓", waiting="等系统建成任务")
        todos.watch_beat([tid])
        todos.note(tid, "又多一张", waiting="等 CG-2031 和 CG-2032 都建成")
        self.assertEqual(self._rules(tid), [("oms", "CG-2031"), ("oms", "CG-2032")])
        self.assertTrue(json.loads(todos.get(tid)["watch"]).get("sys_ok"))


if __name__ == "__main__":
    unittest.main()
