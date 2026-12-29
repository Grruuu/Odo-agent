"""默认不说话的群：只有主人本人当条 @Odo、或引用 Odo 才直接回，别人 @ 的先私聊他确认，点了才发"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from odo.botconfig import OWNER_NAME  # noqa: E402
from odo import __main__ as cli, choices, codexreply, devreq, feishu, frontdesk, grouppending, groups, later, listener, reactions, review, runs, send, silentgroup, store, urgent  # noqa: E402

G = "oc_silent_group"   # setUp 里登记成 "speak": "confirm" 的群
OTHER = "oc_other_group"
BOT, OWNER, MATE, BOSS_CHAT = "ou_bot", "ou_owner", "ou_xiaohe", "oc_owner"
NOW = 1_800_000_000


class FakeFeishu:
    app_id = "cli_odo"

    def __init__(self):
        self.sent, self.reacted, self.edited = [], [], []

    def _msg(self, chat, msg_type, content):
        mid = f"om_odo_{len(self.sent) + 1}"
        self.sent.append((chat, msg_type, content))
        return {"message_id": mid, "chat_id": chat, "msg_type": msg_type, "create_time": str(store.now() * 1000),
                "sender": {"id": "cli_odo", "sender_type": "app"}}

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        return self._msg(to, msg_type, content)

    def reply_message(self, mid, msg_type, content, uuid=None, in_thread=False):
        return {**self._msg(store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (mid,)).fetchone()[0], msg_type, content), "parent_id": mid}

    def add_reaction(self, mid, emoji):
        self.reacted.append(mid)
        return "r1"

    def update_card(self, mid, content, mirror=True):
        self.edited.append(mid)

    def edit_message(self, mid, msg_type, content):
        self.edited.append(mid)

    def get_message(self, mid):
        return {}


def put(mid, text, sid=MATE, mentions=(), parent=None, chat=G, t=NOW - 300, sender="user"):
    store.upsert_message({"message_id": mid, "chat_id": chat, "msg_type": "text", "create_time": t * 1000, "update_time": t * 1000,
                          "sender": {"id": sid, "sender_type": sender}, "body": {"content": json.dumps({"text": text})}, "parent_id": parent,
                          "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})


def args(cmd="send-note", **k):
    base = dict(cmd=cmd, to=G, to_type="chat_id", flow="odo.group_reply", reply_to="om_p", uuid=None, mood=None, footnote=None, identity=None,
                title=None, template=None, option=None, allow=None, notify_url=None)
    return SimpleNamespace(**{**base, **k})


class SilentGroupTest(unittest.TestCase):
    def setUp(self):
        for t in ("deferred_sends", "meta", "messages", "chats", "sends", "typing", "msg_reactions", "emotions", "choice_cards"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()
        devreq._db()
        self.fake = FakeFeishu()
        for p in (mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": OWNER, "FEISHU_OWNER_CHAT_ID": BOSS_CHAT, "FEISHU_APP_ID": "cli_odo", "ODO_OWNER": "codex"}),
                  mock.patch.object(send, "client", lambda: self.fake), mock.patch.object(reactions, "client", lambda: self.fake),
                  mock.patch.object(feishu, "client", lambda: self.fake),
                  mock.patch.dict(groups.all_groups(), {G: {"name": "项目群", "mention": "anyone", "speak": "confirm", "rules": []}}),
                  mock.patch.object(store, "now", lambda: NOW)):   # 固定在限时放开的窗口外，不跟真实时钟走
            p.start()
            self.addCleanup(p.stop)
        store.set_meta("bot", {"open_id": BOT})
        for cid in (G, OTHER):
            store.register_chat(cid, "group_list", "group")
        store.register_chat(BOSS_CHAT, "event", "p2p", OWNER)
        put("om_p", "@_user_1 你怎么提前戴了圣诞帽", mentions=[BOT])
        put("om_o", "@_user_1 评估一下", OWNER, [BOT])

    def in_group(self):
        return [x for x in self.fake.sent if x[0] == G]

    # ---- 接不接 ----
    def test_registered(self):
        self.assertTrue(silentgroup.on(G))
        self.assertEqual([c for c, g in groups.all_groups().items() if g.get("speak")], [G], "只有这一个群")

    def test_only_mentions_and_owner_quotes_are_picked_up(self):
        store.upsert_message({"message_id": "om_odo_x", "chat_id": G, "msg_type": "text", "create_time": (NOW - 280) * 1000,
                              "sender": {"id": "cli_odo", "sender_type": "app"}, "body": {"content": json.dumps({"text": "在"})}, "parent_id": "om_p"})
        put("om_quote", "哈哈哈真的吗说说看", parent="om_odo_x", t=NOW - 270)
        put("om_follow", "那库存查一下", t=NOW - 260)
        put("om_boss_quote", "这个再查查", OWNER, parent="om_odo_x", t=NOW - 250)
        put("om_boss_quote_mate", "说得好，记一下", OWNER, parent="om_p", t=NOW - 245)
        put("om_said", "主人说让 @Odo 回一下", t=NOW - 240)
        put("om_bot", "@_user_1 报到", "ou_max", [BOT], t=NOW - 230, sender="bot")
        store.db().execute("DELETE FROM messages WHERE message_id='om_none'")
        rows = store.db().execute("SELECT * FROM messages WHERE chat_id=?", (G,)).fetchall()
        got = {r["message_id"]: grouppending.trigger_kind(r, G, BOT, OWNER, {"om_odo_x"}) for r in rows}
        self.assertEqual({k: v for k, v in got.items() if v}, {"om_p": "mention_confirm", "om_o": "mention_odo", "om_boss_quote": "reply_odo"})

    def test_prompt_tells_codex_to_draft(self):
        with mock.patch.object(grouppending, "_taken", return_value=False), mock.patch.object(grouppending, "_due", return_value=0):
            item = next(g for g in grouppending.group_pending(now=NOW) if g["chat_id"] == G)
        self.assertEqual(item["speak"], "confirm")
        with mock.patch.object(codexreply, "decision_lines", return_value=[]), mock.patch.object(codexreply, "overlap_lines", return_value=[]):
            text = codexreply.build_group_prompt(item)
        self.assertIn("默认不说话", text)
        self.assertIn(f"要{OWNER_NAME}确认才能回", text)

    def test_asked_message_is_not_listed_again(self):
        review.hold(args(), text="先戴着飘两圈")
        row = store.db().execute("SELECT * FROM messages WHERE message_id='om_p'").fetchone()
        self.assertTrue(grouppending._taken(store.db(), G, row, set(), OWNER, []))

    # ---- 总出口 ----
    def test_exit_blocks_everything_but_owner_call(self):
        for kw in ({}, {"reply_to": "om_p"}):
            with self.assertRaises(send.SilentSend):
                send.send_note(G, "大家好", "x", **kw)
        put("om_boss_plain", "你说呢", OWNER)
        with self.assertRaises(send.SilentSend):
            send.send_note(G, "在", "x", reply_to="om_boss_plain")
        put("om_elsewhere", "@_user_1 在吗", OWNER, [BOT], chat=OTHER)
        with self.assertRaises(send.SilentSend):
            send.send_note(G, "在", "x", reply_to="om_elsewhere")
        self.assertEqual(self.fake.sent, [])
        send.send_note(G, "可以试", "x", reply_to="om_o")
        send.send_note(OTHER, "别的群照常", "x")
        self.assertEqual([x[0] for x in self.fake.sent], [G, OTHER])

    def test_owner_quoting_odo_is_answered_directly(self):
        """他引用机器人的图说重做，没 @，也要接"""
        put("om_pic", "[图片]", "cli_odo", sender="app", t=NOW - 280)
        put("om_boss_quote", "重新设计一张", OWNER, parent="om_pic", t=NOW - 270)
        put("om_mate_quote", "也给我一张", parent="om_pic", t=NOW - 260)
        put("om_boss_quote_mate", "你说呢", OWNER, parent="om_p", t=NOW - 250)
        with mock.patch.object(grouppending, "_due", return_value=0):
            item = next(g for g in grouppending.group_pending(now=NOW) if g["chat_id"] == G)
        self.assertIn("om_boss_quote", [m["message_id"] for m in item["new"]])
        self.assertNotIn("om_mate_quote", [m["message_id"] for m in item["new"]])
        self.assertFalse(silentgroup.needs_ok(G, "om_boss_quote"))
        send.send_note(G, "重做好了", "x", reply_to="om_boss_quote")
        reactions.react("om_boss_quote", "LOL")
        self.assertEqual((len(self.in_group()), self.fake.reacted), (1, ["om_boss_quote"]))
        for mid in ("om_mate_quote", "om_boss_quote_mate"):
            self.assertFalse(silentgroup.may_react(mid))
            with self.assertRaises(send.SilentSend):
                send.send_note(G, "在", "x", reply_to=mid)

    def test_deferred_flag_alone_does_not_open_the_exit(self):
        rid = later.queue("send-note", G, {"text": "x"}, store.now(), "codex")
        store.db().execute("UPDATE deferred_sends SET status='sending' WHERE id=?", (rid,))
        with mock.patch.dict(os.environ, {"ODO_DEFERRED": "1", "ODO_DEFERRED_ID": str(rid)}), self.assertRaises(send.SilentSend):
            send.send_note(G, "x", "x")

    def test_reactions_edit_urgent(self):
        for f in (lambda: reactions.react("om_p", "LOL"), lambda: reactions.ack("om_p"), lambda: reactions.done("om_p")):
            with self.assertRaises(send.SilentSend):
                f()
        reactions.start("om_p", chat_id=G)
        self.assertEqual(self.fake.reacted, [], "别人的消息只认领，不亮表情")
        self.assertIsNotNone(store.db().execute("SELECT 1 FROM typing WHERE message_id='om_p'").fetchone())
        reactions.react("om_o", "LOL")
        self.assertEqual(self.fake.reacted, ["om_o"])
        mid = send.send_note(G, "可以试", "x", reply_to="om_o")["message_id"]
        send.edit_note(mid, "可以试试", "x")
        store.log_send(message_id="om_old", chat_id=G, receive_id=G, msg_type="post", content="{}", flow="x", reply_to="om_p")
        put("om_old", "旧的", "cli_odo", sender="app", parent="om_p")
        with self.assertRaises(send.SilentSend):
            send.edit_note("om_old", "新的", "x")
        with self.assertRaises(send.SilentSend):
            send.edit_card("om_old", {}, "x")
        import datetime
        from odo import workhours
        with self.assertRaises(urgent.UrgentError):
            urgent.urgent(mid, "客户今天就要，急着确认", user=MATE, now=datetime.datetime(2026, 12, 24, 10, 0, tzinfo=workhours.BJ))

    def test_auto_emotion_and_lunch_notice(self):
        item = {"message_id": "om_p", "chat_id": G, "msg_type": "text", "sender": {"id": MATE, "sender_type": "user"},
                "body": {"content": json.dumps({"text": "@_user_1 哈哈哈哈"})}, "mentions": [{"id": BOT}], "create_time": NOW * 1000}
        with mock.patch.object(listener.threading, "Thread") as th:
            listener.respond(item, "group")
            self.assertFalse(th.called)
            listener.respond({**item, "message_id": "om_o"}, "group")
            self.assertTrue(th.called)
        with mock.patch.object(frontdesk, "off_hours_notice") as n:
            self.assertIsNone(frontdesk.group_notice(item, MATE))
            self.assertFalse(n.called)

    # ---- 确认 ----
    def hold(self, text="先戴着飘两圈", **k):
        r = review.hold(args(**k), text=text)
        mid = store.get_meta(silentgroup.CARD_OF + str(r["queued"]))["message_id"]
        return r["queued"], mid

    def click(self, mid, label, who=OWNER):
        store.db().execute("UPDATE choice_cards SET status='chosen', chosen_label=?, chosen_value=?, operator=?, chosen_at=? WHERE message_id=?",
                           (label, json.dumps(label), who, store.now(), mid))
        with mock.patch.object(later.subprocess, "run", side_effect=self.real_send) as run:
            silentgroup.on_choice(mid)
        return run

    def real_send(self, argv, env=None, **k):
        """子进程照样走命令行那一套：在本进程里跑，看总出口放不放"""
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(out):
            try:
                cli.main(argv[3:])
            except SystemExit as e:
                return SimpleNamespace(returncode=e.code or 0, stdout=out.getvalue(), stderr="")
        return SimpleNamespace(returncode=0, stdout=out.getvalue(), stderr="")

    def status(self, rid):
        return store.db().execute("SELECT status FROM deferred_sends WHERE id=?", (rid,)).fetchone()[0]

    def test_others_mention_goes_to_owner_first(self):
        rid, mid = self.hold('<at user_id="ou_xiaohe"></at> 先戴着飘两圈')
        self.assertEqual(self.in_group(), [])
        chat, _, content = self.fake.sent[0]
        self.assertEqual(chat, BOSS_CHAT)
        for x in ("你怎么提前戴了圣诞帽", "先戴着飘两圈", f"#{rid}", "项目群"):
            self.assertIn(x, content)
        self.assertNotIn("<at", content, "私聊卡里不真 @ 人")
        self.assertEqual(json.loads(store.db().execute("SELECT allowed FROM choice_cards WHERE message_id=?", (mid,)).fetchone()[0]), [OWNER])
        self.assertEqual(review.codex_due(now=store.now() + 9999), [], "另一个 Codex 不代看")
        self.assertIn("error", review.approve(rid), "没经主人，谁都放不了")
        self.assertEqual(self.status(rid), "review")

    def test_yes_sends_once_no_sends_nothing(self):
        rid, mid = self.hold()
        self.click(mid, silentgroup.YES)
        self.assertEqual((self.status(rid), len(self.in_group())), ("sent", 1))
        self.assertIn("先戴着飘两圈", self.in_group()[0][2])
        silentgroup.on_choice(mid)
        self.assertEqual(len(self.in_group()), 1)
        with self.assertRaises(send.SilentSend):
            send.send_note(G, "再来一句", "x", reply_to="om_p")   # 同意只管那一条
        put("om_p2", "@_user_1 还有呢", mentions=[BOT])
        rid2, mid2 = self.hold("没有啦", reply_to="om_p2")
        self.click(mid2, silentgroup.NO)
        self.assertEqual((self.status(rid2), len(self.in_group())), ("canceled", 1))

    def test_someone_else_clicking_does_nothing(self):
        rid, mid = self.hold()
        self.click(mid, silentgroup.YES, who=MATE)
        self.assertEqual((self.status(rid), self.in_group()), ("review", []))

    def test_recalled_question_is_not_answered(self):
        rid, mid = self.hold()
        store.db().execute("UPDATE messages SET deleted=1 WHERE message_id='om_p'")
        self.click(mid, silentgroup.YES)
        self.assertEqual(self.in_group(), [])

    def test_owner_quoting_the_card_can_change_words(self):
        rid, mid = self.hold()
        rid2, mid2 = self.hold("另一句")
        put("om_yes", "改成：晚上再戴", OWNER, chat=BOSS_CHAT, parent=mid)
        runs.start("r_silent_1", kind="回复", agent="reply", trigger="message:owner_followup", message_id="om_yes")
        with mock.patch.dict(os.environ, {"ODO_HUB_RUN": "r_silent_1"}), mock.patch.object(later.subprocess, "run", side_effect=self.real_send):
            self.assertIn("error", review.approve(rid2), "他引用的是另一张卡")
            self.assertEqual(review.approve(rid, "晚上再戴")["status"], "sent")
        self.assertIn("晚上再戴", self.in_group()[0][2])
        self.assertEqual(store.db().execute("SELECT status FROM choice_cards WHERE message_id=?", (mid,)).fetchone()[0], "chosen")

    def test_unprompted_message_also_asks_and_owner_call_does_not(self):
        rid, _ = self.hold("圣诞快乐", reply_to=None)
        self.assertEqual(self.status(rid), "review")
        self.assertIsNone(review.hold(args(reply_to="om_o"), text="可以试"))
        self.assertIsNone(review.hold(args(to=OTHER, reply_to=None), text="x"))
        with self.assertRaises(review.ReviewHeld):
            review.hold(args("send-raw"))

    # ---- 限时放开----
    AT = 1798162002   # 北京时间 2026-12-25 09:26:42
    END = AT + 3600

    def clock(self, t):
        p = mock.patch.object(store, "now", lambda: t)
        p.start()
        self.addCleanup(p.stop)

    def open_window(self):
        """登记表里平时不写 free，测试自己放一段进去"""
        p = mock.patch.dict(groups.all_groups()[G], {"free": {"from": "2026-12-25 09:26:42", "to": "2026-12-25 10:26:42"}})
        p.start()
        self.addCleanup(p.stop)

    def window_messages(self):
        self.open_window()
        t = self.AT + 60
        put("om_before", "@_user_1 转人工", mentions=[BOT], t=self.AT - 1)
        put("om_first", "@_user_1 在吗", mentions=[BOT], t=self.AT)
        put("om_named", "odo 会不会唱歌", "ou_a", t=t)
        put("om_word", "这个 todo 谁跟", "ou_b", t=t + 1)
        put("om_chat", "中午吃什么", "ou_c", t=t + 2)
        store.upsert_message({"message_id": "om_odo_y", "chat_id": G, "msg_type": "text", "create_time": (t + 3) * 1000,
                              "sender": {"id": "cli_odo", "sender_type": "app"}, "body": {"content": json.dumps({"text": "会"})}, "parent_id": "om_named"})
        put("om_follow", "唱一个", "ou_a", t=t + 4)
        put("om_quote", "厉害", "ou_c", parent="om_odo_y", t=t + 5)
        put("om_maxbot", "@_user_1 报到", "ou_max", [BOT], t=t + 6, sender="bot")
        put("om_other", "odo 在吗", chat=OTHER, t=t)
        put("om_late", "@_user_1 还在吗", mentions=[BOT], t=self.END)

    def kinds(self):
        rows = store.db().execute("SELECT * FROM messages WHERE chat_id=? AND create_time<?", (G, (self.END + 1) * 1000)).fetchall()
        got = {r["message_id"]: grouppending.trigger_kind(r, G, BOT, OWNER, {"om_odo_y"}) for r in rows}
        return {k: v for k, v in got.items() if v}

    def test_no_group_is_open_now(self):
        self.assertEqual([c for c, g in groups.all_groups().items() if g.get("free")], [], "登记表里平时没有放开的群")

    def test_free_window_edges(self):
        self.open_window()
        for t, ok in ((self.AT - 1, False), (self.AT, True), (self.END - 1, True), (self.END, False)):
            with mock.patch.object(store, "now", lambda: t):
                self.assertEqual(bool(silentgroup.free_window(G)), ok, t)
                self.assertIsNone(silentgroup.free_window(OTHER))

    def test_free_window_picks_up_odo_talk_and_ends_by_itself(self):
        self.window_messages()
        with mock.patch.object(store, "now", lambda: self.AT + 600):
            self.assertEqual(self.kinds(), {"om_before": "mention_confirm", "om_first": "mention_odo", "om_named": "named_odo",
                                            "om_follow": "follow_odo", "om_quote": "reply_odo", "om_late": "mention_confirm"})
        with mock.patch.object(store, "now", lambda: self.END):
            self.assertEqual(self.kinds(), {"om_before": "mention_confirm", "om_first": "mention_confirm", "om_late": "mention_confirm"})

    def test_free_window_exit_checks_message_and_clock(self):
        self.window_messages()
        self.clock(self.AT + 600)
        self.assertIsNone(review.hold(args(reply_to="om_first"), text="在"))
        send.send_note(G, "在", "x", reply_to="om_first")
        reactions.react("om_named", "LOL")
        self.assertEqual(self.fake.reacted, ["om_named"])
        for mid in (None, "om_before", "om_word", "om_chat", "om_maxbot", "om_other", "om_late"):
            with self.assertRaises(send.SilentSend, msg=mid):
                send.send_note(G, "插一句", "x", reply_to=mid)
        self.assertEqual(len(self.in_group()), 1)
        self.clock(self.END)
        with self.assertRaises(send.SilentSend):
            send.send_note(G, "会呀", "x", reply_to="om_named")
        with self.assertRaises(send.SilentSend):
            reactions.react("om_quote", "LOL")
        self.assertEqual(review.hold(args(reply_to="om_first"), text="还在")["confirm"], "waiting", "到点又要问主人")

    def test_free_window_leaves_waiting_cards_alone(self):
        self.window_messages()
        rid, _ = self.hold("好的", reply_to="om_before")
        store.set_meta(silentgroup.ASKED + "om_first", {"rid": rid, "at": 1})
        self.clock(self.AT + 600)
        self.assertIn("error", review.approve(rid), "压着的卡还是要主人点")
        self.assertEqual(review.codex_due(now=self.AT + 99999), [])
        with self.assertRaises(send.SilentSend):
            send.send_note(G, "在", "x", reply_to="om_first")   # 已经拿去问他的，等他点，不另外直接回
        self.assertEqual(self.in_group(), [])

    def test_free_window_prompt(self):
        self.window_messages()
        store.db().execute("DELETE FROM messages WHERE message_id IN ('om_late', 'om_p', 'om_o')")   # 不然算「他还在连发」，先不列
        for t, has, no in ((self.AT + 600, "临时放开，到北京时间 12-25 10:26", "默认不说话，以这段为准"), (self.END, "默认不说话，以这段为准", "临时放开")):
            with mock.patch.object(store, "now", lambda: t), mock.patch.object(grouppending, "_due", return_value=0), \
                    mock.patch.object(codexreply, "decision_lines", return_value=[]), mock.patch.object(codexreply, "overlap_lines", return_value=[]):
                text = codexreply.build_group_prompt(next(g for g in grouppending.group_pending(now=t + 120) if g["chat_id"] == G))
            self.assertIn(has, text)
            self.assertNotIn(no, text)

    def test_card_failure_drops_the_draft(self):
        with mock.patch.object(choices, "send_choice_card", side_effect=RuntimeError("飞书超时")), self.assertRaises(review.ReviewHeld):
            review.hold(args(), text="x")
        self.assertEqual(review.held(), [])
        self.assertFalse(silentgroup.asked("om_p"))


if __name__ == "__main__":
    unittest.main()
