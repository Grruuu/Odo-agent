"""前台（frontdesk.py）：什么时候接待、按档位怎么接、选完记档案并改主人收到的通知；主人视角（来源 3）。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import frontdesk, people, store  # noqa: E402

NOW = 1_800_000_000


def msg(mid, text, cid="oc_fd", t=NOW):
    return {"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
            "body": {"content": json.dumps({"text": text})}, "sender": {"sender_type": "user", "id": "ou_x"}}


def profile(tier, route="", systems=(), contacted=(), function=None, open_id="ou_x"):
    return {"open_id": open_id, "name": "小王", "tier": tier, "route": route, "systems": list(systems),
            "contacted": list(contacted), "function": function, "manual": {}, "directory": {}, "groups": {}}


CRM_OPS = {"system": "crm", "label": "CRM", "known": True, "role_label": "社媒运营", "regions": ["北美"]}


class FrontdeskTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "choice_cards"):
            store.db().execute(f"DELETE FROM {t}")
        people._db().execute("DELETE FROM people")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        self.hours = mock.patch("odo.workhours.reply_due", return_value=(0, "now"))  # 测试时间横跨昼夜，几点接单独测
        self.hours.start()

    def tearDown(self):
        self.env.stop()
        self.hours.stop()

    def test_no_greeting_at_night_or_busy(self):
        # 主人 11-25：凌晨三点、在忙的时候，前台不秒招呼，到点交给代回
        self.hours.stop()
        try:
            night = NOW + 11 * 3600   # 2027-01-16 03:00 北京时间
            ok, why = frontdesk.should_greet(msg("om_night", "在吗", t=night), "ou_x", night)
            self.assertFalse(ok)
            self.assertIn("morning", why)
        finally:
            self.hours.start()

    def test_skip_rules(self):
        self.assertEqual(frontdesk.should_greet(msg("om_1", "哈哈哈谢谢"), "ou_x", NOW), (False, "纯情绪"))
        store.log_send(message_id="om_a", chat_id="oc_fd", receive_id="oc_fd", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.sample_stock", asks=0, sent_at=NOW - 3600, error=None)
        self.assertEqual(frontdesk.should_greet(msg("om_2", "在吗"), "ou_x", NOW), (False, "对话进行中"))
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES(?,?,?,?)",
                           ("om_2", "oc_fd", "user", NOW * 1000))  # 他接过话了，过了 QUIET 再来算新的一轮
        self.assertTrue(frontdesk.should_greet(msg("om_3", "在吗", t=NOW + frontdesk.QUIET), "ou_x", NOW + frontdesk.QUIET)[0])
        store.set_meta("frontdesk:ou_x", {"at": NOW + frontdesk.QUIET - 10})
        self.assertEqual(frontdesk.should_greet(msg("om_4", "在吗", t=NOW + frontdesk.QUIET), "ou_x", NOW + frontdesk.QUIET), (False, "刚接待过"))

    def test_late_reply_to_odo_not_greeted(self):
        """问完她隔 14 个半小时才回「改回」，不能当生客招呼"""
        store.log_send(message_id="om_sta", chat_id="oc_fd", receive_id="ou_x", receive_id_type="open_id", msg_type="interactive",
                       content="{}", flow="oms.物流报价", asks=0, sent_at=NOW, error=None)
        later = NOW + 14 * 3600
        self.assertEqual(frontdesk.should_greet(msg("om_r", "改回", t=later), "ou_x", later), (False, "在接 Odo 上一条的话"))
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES(?,?,?,?)",
                           ("om_r", "oc_fd", "user", later * 1000))
        t2 = later + 3 * 86400
        self.assertTrue(frontdesk.should_greet(msg("om_s", "在吗", t=t2), "ou_x", t2)[0])  # 他已经接过话了，隔几天再来算新的一轮
        t3 = NOW + 8 * 86400
        store.db().execute("DELETE FROM messages")
        self.assertTrue(frontdesk.should_greet(msg("om_t", "在吗", t=t3), "ou_x", t3)[0])  # 超过 7 天

    def test_pinned_routes_without_message(self):
        with mock.patch.object(people, "identify", return_value=profile("pinned", "crm", [CRM_OPS])), \
                mock.patch("odo.send.send_message") as sm:
            r = frontdesk.handle(msg("om_p", "帮我查下单号"), "ou_x", NOW)
        self.assertEqual(r, {"action": "route", "system": "crm"})
        sm.assert_not_called()
        self.assertEqual(store.get_meta("route:oc_fd")["system"], "crm")

    def test_unknown_greets_and_tells_owner(self):
        sent = []
        with mock.patch.object(people, "identify", return_value=profile("unknown")), \
                mock.patch("odo.send.send_message", side_effect=lambda to, *a, **k: sent.append((to, k.get("flow"))) or {"message_id": f"om_s{len(sent)}"}):
            r = frontdesk.handle(msg("om_u", "你好"), "ou_x", NOW)
        self.assertEqual(r, {"action": "greet"})
        self.assertEqual(sent, [("oc_fd", frontdesk.FLOW), ("oc_owner", frontdesk.NOTIFY_FLOW)])

    def test_guessed_greets_plainly_without_buttons(self):
        # 主人 11-25：以前 2–5 秒弹一张带按钮的「找 Odo 办什么呀？」卡片，像客服按键菜单
        pf = profile("guessed", "crm", [CRM_OPS], function="CRM · 社媒运营（北美）")
        notes = []
        with mock.patch.object(people, "identify", return_value=pf), \
                mock.patch("odo.choices.send_choice_card") as card, \
                mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append((to, text, k)) or {"message_id": "om_n"}):
            r = frontdesk.handle(msg("om_g", "想问个事"), "ou_x", NOW)
        card.assert_not_called()
        self.assertEqual(r, {"action": "greet", "system": "crm"})
        self.assertEqual(notes[0][0], "oc_fd")
        self.assertEqual(notes[0][1], "在的～找我什么事呀")
        self.assertNotIn("您", notes[0][1])
        self.assertEqual(notes[1][0], "oc_owner")

    def test_聊过的人打招呼不再自我介绍(self):
        import datetime
        from odo import workhours
        at = lambda h: int(datetime.datetime(2026, 12, 2, h, 5, tzinfo=workhours.BJ).timestamp()) * 1000
        store.db().execute("DELETE FROM sends")
        store.db().commit()
        self.assertIsNone(frontdesk.hello_text("oc_fd", at(15), "om_1"), "第一次找来的照旧自我介绍")
        store.log_send(message_id="om_old", chat_id="oc_fd", receive_id="oc_fd", receive_id_type="chat_id", msg_type="post",
                       content="签收啦", flow="t", sent_at=NOW - 9 * 86400)
        noon, early = ({frontdesk.hello_text("oc_fd", at(h), f"om_{i}") for i in range(60)} for h in (15, 9))
        self.assertEqual(noon, {"在的～找我什么事呀", "在呢～说吧"})
        self.assertEqual(early - noon, {"早呀，今天先办哪件？"})
        notes = []
        with mock.patch.object(people, "identify", return_value=profile("unknown")), \
                mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append(text) or {"message_id": "om_n"}):
            frontdesk.handle(msg("om_u", "你好"), "ou_x", NOW)
        self.assertNotIn("我是 Odo", notes[0])

    def test_contacted_before_asks_about_that_project(self):
        pf = profile("guessed", "oms", [], contacted=[{"project": "oms", "label": "OMS 物流"}])
        notes = []
        with mock.patch.object(people, "identify", return_value=pf), \
                mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append((to, text)) or {"message_id": "om_n"}):
            frontdesk.handle(msg("om_c", "那个"), "ou_x", NOW)
        self.assertEqual(notes[0][1], "在的～还是 OMS 物流 那边的事不～直接说就好")

    def test_first_message_with_a_task_is_not_greeted(self):
        """头一句就说了事的（「帮我接通我的飞书邮箱」「你可以做什么？」）：不招呼，代回直接办，主人照样收到通知"""
        for text in ("帮我接通我的飞书邮箱", "你可以做什么？", "Odo 你好，帮我查下 CG-20310011 到哪了"):
            self.assertTrue(frontdesk.says_what_to_do(text), text)
        for text in ("你好", "在吗？", "Hi Odo", "想问个事", "那个", "@Odo 在不在呀", "早～"):
            self.assertFalse(frontdesk.says_what_to_do(text), text)
        notes = []
        with mock.patch.object(people, "identify", return_value=profile("unknown")), \
                mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append((to, k.get("flow"))) or {"message_id": "om_n"}):
            r = frontdesk.handle(msg("om_task", "帮我接通我的飞书邮箱"), "ou_x", NOW)
        self.assertEqual(r["action"], "pass")
        self.assertEqual(notes, [("oc_owner", frontdesk.NOTIFY_FLOW)])

    def test_asking_who_odo_is_is_not_greeted(self):
        """「你是谁」字少，被当成打招呼，前台抢答了代回就不附说明书"""
        for text in ("你是谁", "你是谁呀", "odo你是谁？", "你好，你谁啊", "您哪位", "你叫啥", "你是啥", "你叫什么"):
            self.assertTrue(frontdesk.says_what_to_do(text), text)
        for text in ("你好呀", "odo", "在么", "有个事"):
            self.assertFalse(frontdesk.says_what_to_do(text), text)
        for tier in ("unknown", "guessed"):
            notes = []
            with mock.patch.object(people, "identify", return_value=profile(tier)), \
                    mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append((to, k.get("flow"))) or {"message_id": "om_n"}):
                r = frontdesk.handle(msg("om_who_" + tier, "你是谁呀"), "ou_who_" + tier, NOW)
            self.assertEqual(r["action"], "pass", tier)
            self.assertEqual(notes, [("oc_owner", frontdesk.NOTIFY_FLOW)], tier)

    def test_claimed_by_reply_session_not_greeted(self):
        store.db().execute("INSERT INTO typing(message_id, chat_id, started_at, expires_at, owner) VALUES(?,?,?,?,?)",
                           ("om_cl", "oc_fd", NOW, NOW + 600, "codex"))
        self.assertEqual(frontdesk.should_greet(msg("om_cl", "在吗"), "ou_x", NOW), (False, "代回已经在处理"))
        store.db().execute("DELETE FROM typing")

    def test_waits_then_skips_if_someone_replied(self):
        sent = []
        with mock.patch.dict("os.environ", {"ODO_FRONTDESK_DELAY": "0"}), \
                mock.patch.object(people, "identify", return_value=profile("unknown")), \
                mock.patch.object(frontdesk, "_odo_spoke_recently", return_value=True), \
                mock.patch("odo.send.send_message", side_effect=lambda to, *a, **k: sent.append(to) or {"message_id": "om_s"}):
            frontdesk._safe_handle(msg("om_w", "你好"), "ou_x")
        self.assertEqual(sent, [])

    def test_delay_is_half_a_minute_to_a_minute(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("ODO_FRONTDESK_DELAY", None)
            ds = {frontdesk.delay_for(f"om_{i}") for i in range(50)}
            os.environ["ODO_FRONTDESK_DELAY"] = "0"
        self.assertTrue(all(30 <= d <= 60 for d in ds))
        self.assertGreater(len(ds), 5)

    def test_old_card_choice_still_pins_after_three(self):
        people._db().execute("INSERT INTO people(open_id, name, directory, systems, contacted, manual, groups) VALUES('ou_x','小王','{}',?, '[]', '{}', '{}')",
                             (json.dumps([dict(CRM_OPS, role="OPS", assistant=False, actions_30d=2)]),))
        opt = {"label": "聊 CRM 的事", "value": {"route": "crm"}}
        store.db().execute("INSERT INTO choice_cards(message_id, chat_id, flow, question, options, card, status, created_at) VALUES('om_card1','oc_fd',?,?,?,'{}','open',?)",
                           (frontdesk.FLOW, "q", json.dumps([opt], ensure_ascii=False), NOW))
        for _ in range(people.AUTO_PIN):
            store.db().execute("UPDATE choice_cards SET status='chosen', chosen_index=0, chosen_label=?, chosen_value=?, operator='ou_x' WHERE message_id='om_card1'",
                               (opt["label"], json.dumps(opt["value"])))
            got = frontdesk.on_choice("om_card1")
        self.assertEqual((got["tier"], got["route"]), ("pinned", "crm"))
        self.assertEqual(store.get_meta("route:oc_fd")["by"], "choice")

    def test_owner_and_disabled_only_identify(self):
        with mock.patch.object(people, "identify_later") as later, mock.patch.object(frontdesk.threading, "Thread") as th:
            frontdesk.on_user_message(msg("om_o", "hi"), "p2p", "ou_owner")
            later.assert_called_once_with("ou_owner")
            with mock.patch.dict(os.environ, {"ODO_FRONTDESK": "0"}):
                frontdesk.on_user_message(msg("om_d", "hi"), "p2p", "ou_x")
            self.assertEqual(later.call_count, 2)
            th.assert_not_called()

    def test_choice_from_other_flow_ignored(self):
        store.db().execute("INSERT INTO choice_cards(message_id, chat_id, flow, question, options, card, status, chosen_value, created_at) VALUES('om_z','oc','crm.x','q','[]','{}','chosen','\"x\"',1)")
        self.assertIsNone(frontdesk.on_choice("om_z"))


class OwnerViewTest(unittest.TestCase):
    def test_counts_groups_without_content(self):
        hits = [{"meta_data": {"chat_id": "oc_a"}}, {"meta_data": {"chat_id": "oc_a"}}, {"meta_data": {"chat_id": "oc_b"}},
                {"meta_data": {"chat_id": "oc_p", "is_p2p_chat": True}}]
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner"}):
            g = people.from_owner_view("ou_x", search=lambda oid, start: hits, chat_name=lambda cid, tok: {"oc_a": "北美发货群", "oc_b": "PMC 群"}[cid])
        self.assertEqual(g["groups"], [{"chat_id": "oc_a", "name": "北美发货群", "count": 2}, {"chat_id": "oc_b", "name": "PMC 群", "count": 1}])
        self.assertEqual(g["dm"], 1)
        self.assertNotIn("text", json.dumps(g))
        tier, _, func, ev = people.decide("ou_x", {}, [], [], {}, g)
        self.assertEqual((tier, func), ("unknown", "常在：北美发货群、PMC 群"))
        self.assertIn("北美发货群（2）", ev[0]["text"])


if __name__ == "__main__":
    unittest.main()


class OffHoursNoticeTest(unittest.TestCase):
    """下班 / 午休来的正事当场回一句几点办、急的话可以加班"""

    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "choice_cards"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        self.sent = []
        self.send = mock.patch("odo.send.send_note", side_effect=lambda cid, text, **kw: self.sent.append((cid, text, kw)) or {"message_id": "om_s"})
        self.send.start()

    def tearDown(self):
        self.send.stop()
        self.env.stop()

    @staticmethod
    def at(*a):
        import datetime
        from odo import workhours
        return int(datetime.datetime(*a, tzinfo=workhours.BJ).timestamp())

    def test_evening_lunch_weekend_texts(self):
        t = self.at(2026, 12, 1, 20, 26)   # 周二晚上
        self.assertIn("明早", frontdesk.notice_text(t * 1000, "om_a"))
        texts = {frontdesk.notice_text(t * 1000, f"om_{i}") for i in range(80)}
        self.assertEqual(len(texts), 4, "下班有四种说法")
        for x in texts:   # 哪种都得说清几点办、急的话怎么办
            self.assertIn("明早", x)
            self.assertRegex(x, "急的话|等不了")
        self.assertEqual(frontdesk.notice_text(t * 1000, "om_7"), frontdesk.notice_text(t * 1000, "om_7"), "同一条重算还是同一句")
        self.assertTrue(any("周一第一个" in frontdesk.notice_text(self.at(2026, 12, 4, 20, 0) * 1000, f"om_{i}") for i in range(80)), "周五说周一")
        self.assertIn("12 点半", frontdesk.notice_text(self.at(2026, 12, 1, 12, 10) * 1000, "om_b"))
        sat = frontdesk.notice_text(self.at(2026, 12, 5, 15, 0) * 1000, "om_c")
        self.assertTrue(sat.startswith("周末啦") and "周一" in sat, sat)
        from odo import style
        for mid in [f"om_{i}" for i in range(80)]:
            self.assertEqual(style.check(frontdesk.notice_text(t * 1000, mid)), [])

    def test_sends_once_per_off_period(self):
        t = self.at(2026, 12, 1, 20, 26)
        r = frontdesk.handle(msg("om_1", "BX1024 申请领用，复制以前的领用单就行", t=t), "ou_x", t + 40)
        self.assertEqual(r["action"], "offhours")
        self.assertEqual(self.sent[0][2]["flow"], store.OFFHOURS_FLOW)
        self.assertEqual(self.sent[0][2]["reply_to"], "om_1")
        store.log_send(message_id="om_s", chat_id="oc_fd", receive_id="oc_fd", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow=store.OFFHOURS_FLOW, asks=0, sent_at=t + 40, error=None, reply_to="om_1")
        ok, why = frontdesk.should_notice(msg("om_2", "还有 CG2031 也要", t=t + 3000), "ou_x", t + 3040)
        self.assertEqual((ok, why), (False, "这个时段说过了"))

    def test_not_for_urgent_night_emotion_or_work_hours(self):
        cases = [("急，今晚要", self.at(2026, 12, 1, 20, 30)),
                 ("帮我查下单号", self.at(2026, 12, 1, 22, 45)),   # 快到深夜
                 ("帮我查下单号", self.at(2026, 12, 2, 2, 0)),
                 ("谢谢", self.at(2026, 12, 1, 20, 30)),
                 ("好的", self.at(2026, 12, 1, 20, 30)),   # 说完「表收到了」他回「好的」，不能又回一句「明早帮你弄」
                 ("收到～", self.at(2026, 12, 1, 20, 30)),
                 ("帮我查下单号", self.at(2026, 12, 1, 10, 20))]
        for text, t in cases:
            self.assertFalse(frontdesk.should_notice(msg("om_" + str(t), text, t=t), "ou_x", t + 40)[0], (text, t))


class BusyNoticeTest(unittest.TestCase):
    """模型停了，私聊来的正事等满 10 分钟先回一句；恢复后代回照样接"""

    def setUp(self):
        from odo import runs
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.sent = []
        for p in (mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                  mock.patch.object(people, "profile", return_value=profile("pinned", "crm")),
                  mock.patch("odo.workhours.reply_due", return_value=(0, "now")),
                  mock.patch("odo.send.send_note", side_effect=self._send)):
            p.start()
            self.addCleanup(p.stop)
        store.register_chat("oc_fd", "event", "p2p", "ou_x")

    def _send(self, cid, text, **kw):
        self.sent.append((cid, text, kw))
        store.log_send(message_id=f"om_n{len(self.sent)}", chat_id=cid, receive_id=cid, receive_id_type="chat_id", msg_type="text",
                       content="{}", flow=kw["flow"], asks=0, sent_at=NOW, error=None, reply_to=kw["reply_to"])

    def _ask(self, mid, text, ago, status="busy"):
        from odo import runs
        store.upsert_message({"message_id": mid, "chat_id": "oc_fd", "msg_type": "text", "create_time": (NOW - ago) * 1000,
                              "update_time": (NOW - ago) * 1000, "sender": {"id": "ou_x", "sender_type": "user"},
                              "body": {"content": json.dumps({"text": text})}})
        if status:
            runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, status, started_at) VALUES(?,?,?,?,?)",
                              ("r_" + mid, "oc_fd", mid, status, NOW - ago + 30))

    def test_tells_once_and_message_still_pending(self):
        from odo import pending, style
        self._ask("om_1", "这个不是说了退款金额吗 为什么没有登记", 700)
        self.assertEqual(frontdesk.busy_notices(NOW), ["om_1"])
        self.assertEqual((self.sent[0][2]["flow"], self.sent[0][2]["reply_to"]), (store.OFFHOURS_FLOW, "om_1"))
        self.assertEqual(style.check(self.sent[0][1]), [])
        self.assertEqual([p["last_message_id"] for p in pending.pending(now=NOW + 60)], ["om_1"], "说了一声不算回过，恢复了照样接")
        self.assertEqual(frontdesk.busy_notices(NOW + 60), [])
        self._ask("om_2", "请问怎么样了", 30)
        self.assertEqual(frontdesk.busy_notices(NOW + 1200), [], "同一次故障只说一次")

    def test_waits_ten_minutes_from_first_ask(self):
        self._ask("om_1", "帮忙看下这 2 票", 500)
        self.assertEqual(frontdesk.busy_notices(NOW), [])
        self._ask("om_2", "仓库在问", 40, status=None)   # 又追了一句：从第一句算起
        self.assertEqual(frontdesk.busy_notices(NOW + 120), ["om_1"])

    def test_tell_me_counts_as_asking(self):
        self._ask("om_1", "这几个库存和 sku 告诉我", 700)
        self.assertEqual(frontdesk.busy_notices(NOW), ["om_1"])

    def test_silent_when_model_fine_or_nothing_asked(self):
        for mid, text, status in (("om_a", "帮我查下单号", "failed"), ("om_b", "帮我查下单号", None), ("om_c", "这个我补好了哈", "busy"), ("om_d", "好的", "busy")):
            store.db().execute("DELETE FROM messages")
            self._ask(mid, text, 900, status)
            self.assertEqual(frontdesk.busy_notices(NOW), [], text)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
