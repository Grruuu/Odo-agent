"""群里别的智能体：说的话给全文、写明是谁（不然只看到开头、发言人是一串 ou_…）；它们 @Odo 时 Odo 会接，连着最多 3 次。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import copy
import datetime
import json
import os
import unittest
from unittest import mock

from odo import codexreply, digest, grouppending, groups, listener, store, sync  # noqa: E402

NOW = int(datetime.datetime(2026, 12, 25, 15, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8))).timestamp())   # 周五下午，上班时间
G = "oc_proj"
PICO, VERA, TANG = "ou_pico", "ou_vera", "ou_tang"
BOT, OWNER, ODO_APP = "ou_bot", "ou_owner", "cli_odo1"


def put(mid, text, t, sender="user", sid=TANG, mentions=(), parent=None, cid=G):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000, "update_time": t * 1000,
                          "sender": {"id": sid, "sender_type": sender}, "body": {"content": json.dumps({"text": text})}, "parent_id": parent,
                          "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})


def claimed(mid, t, reason="done", cid=G):
    """Codex 接过这条、跑完了"""
    store.db().execute("INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner) VALUES(?,?,?,?,?,?,?,'codex')",
                       (mid, cid, "codex.group", t, t + 600, t + 60, reason))


class OtherAgentsTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "msg_reactions", "emotions", "users"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": OWNER, "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        self.data = copy.deepcopy(groups.all_groups())
        self.data[G] = {"name": "项目群", "mention": "anyone", "rules": []}
        self.reg = mock.patch.object(groups, "all_groups", lambda: self.data)
        self.reg.start()
        self.bg = mock.patch.object(codexreply, "_background_rows", return_value=[])
        self.bg.start()
        store.set_meta("bot", {"open_id": BOT, "app_id": ODO_APP})
        store.add_bots({PICO: "Pico"}, {})
        store.upsert_user(TANG, name="小唐（Tango）")
        store.register_chat(G, "group_list", "group")

    def tearDown(self):
        self.bg.stop()
        self.reg.stop()
        self.env.stop()

    def new(self, now=NOW):
        return [(m["message_id"], m["kind"]) for g in grouppending.group_pending(now=now) for m in g["new"]]

    def test_prompt_shows_name_and_whole_message(self):
        long = "历史群消息已读完。" + "核对" * 300 + "接下来我按 3 步盯死闭环"
        put("om_n", long, NOW - 300, sender="bot", sid=PICO)
        put("om_v", "在的", NOW - 290, sender="bot", sid=VERA)
        put("om_odo", "好" * 500, NOW - 280, sender="app", sid=ODO_APP)
        put("om_d", "@_user_1 现在怎么样啦", NOW - 200, mentions=[BOT])
        g = grouppending.group_pending(now=NOW)[0]
        self.assertEqual([m["who"] for m in g["recent"]], ["Pico（机器人）", "机器人", "Odo", "小唐（Tango）"])
        p = codexreply.build_group_prompt(g)
        self.assertIn("Pico（机器人）：" + long, p)
        self.assertNotIn(PICO, p)
        self.assertIn("好" * 400 + "…（后面还有 100 字）", p, "Odo 自己说过的只给开头")
        self.assertNotIn("上面叫你的是别的智能体", p, "这次是同事叫的")

    def test_agent_mention_is_taken_and_marked(self):
        put("om_d", "pico 你跟进", NOW - 400)
        put("om_plain", "我先去看后台", NOW - 300, sender="bot", sid=PICO)
        put("om_at", "@_user_1 资产清单发我核一下", NOW - 200, sender="bot", sid=PICO, mentions=[BOT])
        self.assertEqual(self.new(), [("om_at", "bot_mention")], "没 @Odo 的不接")
        p = codexreply.build_group_prompt(grouppending.group_pending(now=NOW)[0])
        self.assertIn("Pico（机器人）（ou_pico）是别的智能体，@了 Odo（om_at", p)
        self.assertIn("这是第 1 次。", p)

    def test_only_groups_open_to_anyone(self):
        put("om_at", "@_user_1 在吗", NOW - 200, sender="bot", sid=PICO, mentions=[BOT])
        for who in ("staff", "owner"):
            self.data[G]["mention"] = who
            self.assertEqual(self.new(), [], who)
        self.data[G].update(mention="anyone", speak="confirm")
        self.assertEqual(self.new(), [], "默认不说话的群照旧不接")

    def test_stops_after_three_rounds_until_a_colleague_speaks(self):
        put("om_d", "pico 你跟 odo 对一下", NOW - 4000)
        for i in range(3):
            t = NOW - 3600 + i * 600
            put(f"om_{i}", "@_user_1 再看下", t, sender="bot", sid=PICO if i % 2 else VERA, mentions=[BOT])
            self.assertEqual(self.new(t + 120), [(f"om_{i}", "bot_mention")])
            if i == 2:
                self.assertIn("这是第 3 次，它们再叫你就接不到了", codexreply.build_group_prompt(grouppending.group_pending(now=t + 120)[0]))
            claimed(f"om_{i}", t + 120)
        put("om_3", "@_user_1 还有一点", NOW - 1500, sender="bot", sid=PICO, mentions=[BOT])
        self.assertEqual(self.new(NOW - 1300), [], "换一个智能体也一起算，第 4 次不接")
        put("om_d2", "你们接着对", NOW - 1000)
        self.assertEqual(self.new(NOW - 800), [], "没接的那条，同事说话了也不翻出来")
        put("om_4", "@_user_1 那这个呢", NOW - 600, sender="bot", sid=PICO, mentions=[BOT])
        self.assertEqual(self.new(NOW - 400), [("om_4", "bot_mention")], "同事说过话，重新算")

    def test_failed_rounds_and_old_rounds_do_not_count(self):
        for i in range(3):
            put(f"om_old{i}", "@_user_1 日报", NOW - (4 - i) * 86400, sender="bot", sid=PICO, mentions=[BOT])
            claimed(f"om_old{i}", NOW - (4 - i) * 86400 + 60)
            put(f"om_f{i}", "@_user_1 看下", NOW - 3000 + i, sender="bot", sid=PICO, mentions=[BOT])
            claimed(f"om_f{i}", NOW - 2900, "failed")
        put("om_new", "@_user_1 今天的", NOW - 200, sender="bot", sid=PICO, mentions=[BOT])
        self.assertIn(("om_new", "bot_mention"), self.new())

    def test_recalled_source_still_names_the_colleague(self):
        put("om_src", "单号 1", NOW - 900)
        put("om_ans", "编码 A1", NOW - 800, sender="app", sid=ODO_APP, parent="om_src")
        store.log_send(message_id="om_ans", chat_id=G, receive_id=G, receive_id_type="chat_id", msg_type="text", content="{}", flow="odo.group_reply",
                       reply_to="om_src", sent_at=NOW - 800, error=None)
        store.db().execute("UPDATE messages SET deleted=1, recalled_at=? WHERE message_id='om_src'", ((NOW - 400) * 1000,))
        self.assertEqual([m["from"] for g in grouppending.group_pending(now=NOW) for m in g["new"]], ["小唐（Tango）"])

    def test_digest_lists_agents_by_name(self):
        put("om_n", "查完了，还没变成完全控制", NOW - 300, sender="bot", sid=PICO)
        d = digest.digest(date="2026-12-25", person=G)["conversations"][0]
        self.assertEqual([(m["who"], m["text"], m["bot"]) for m in d["messages"]], [("Pico（机器人）", "查完了，还没变成完全控制", True)])

    def test_agents_talking_does_not_lift_the_quiet_gap(self):
        """Odo 刚主动说过话，要等对方开口或隔够时间；别的智能体说话不算对方开口"""
        now = datetime.datetime.fromtimestamp(NOW, codexreply._BJ)
        with mock.patch.object(codexreply, "load_state", return_value={"proactive": {G: NOW - 600}}):
            say = lambda **kw: codexreply.capped_until([{"chat_id": G}], now, [{"at": "12-25 14:58", "text": "在", **kw}])  # noqa: E731
            self.assertIsNotNone(say(who="Pico（机器人）", bot=True))
            self.assertIsNone(say(who="小唐（Tango）"))

    def test_unknown_agent_name_is_fetched_on_first_message(self):
        with mock.patch.object(sync, "refresh_bots") as bots, mock.patch.object(sync, "refresh_user") as user:
            listener._after_message(G, PICO, False, "bot")
            listener._after_message(G, VERA, False, "bot")
        bots.assert_called_once_with(G)
        user.assert_not_called()


if __name__ == "__main__":
    unittest.main()
