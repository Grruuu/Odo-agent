"""digest.py：复盘用的按天 / 按人会话整理（主人 11-24 运营复盘）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import os
import unittest
from unittest import mock

from odo import digest, people, store  # noqa: E402
from test_pending import put  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))
DAY = datetime.datetime(2026, 11, 24, 0, 0, tzinfo=BJ)
T = int(DAY.timestamp())


class DigestTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        self.prof = mock.patch.object(people, "profile", return_value={"route": "crm", "function": "社媒运营（北美）"})
        self.prof.start()
        store.upsert_user("ou_he", name="张小雨")
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.register_chat("oc_g1", "group_list", "group")
        store.register_chat("oc_g2", "group_list", "group")
        now = DAY.replace(hour=20)
        self.now = now
        put("om_1", "oc_c", "帮我看下这单", T + 10 * 3600)
        put("om_2", "oc_c", "单号是多少呀？", T + 10 * 3600 + 60, sender="app", sid="cli_odo")
        store.log_send(message_id="om_2", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.reply", asks=1, sent_at=T + 10 * 3600 + 60, error=None)
        put("om_old", "oc_c", "昨天的", T - 3600)
        put("om_o", "oc_owner", "测试", T + 11 * 3600, sid="ou_owner")
        put("om_g1", "oc_g1", "群里 Odo 没说话", T + 12 * 3600, sid="ou_x")
        put("om_g2a", "oc_g2", "@Odo 看下", T + 12 * 3600, sid="ou_x")
        put("om_g2b", "oc_g2", "来啦", T + 12 * 3600 + 30, sender="app", sid="cli_odo")

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def test_day(self):
        got = digest.digest(now=self.now)["conversations"]
        self.assertEqual(sorted(c["chat_id"] for c in got), ["oc_c", "oc_g2"], "主人单聊、Odo 没说话的群不算；昨天的不算")
        c = next(x for x in got if x["chat_id"] == "oc_c")
        self.assertEqual(c["name"], "张小雨")
        self.assertEqual(c["count"], {"them": 1, "odo": 1})
        self.assertEqual(c["flows"], ["crm.reply"])
        self.assertEqual([u["message_id"] for u in c["unanswered_asks"]], ["om_2"])
        self.assertEqual([m["who"] for m in c["messages"]], ["张小雨", "Odo"])

    def test_watch_group_by_chat_id(self):
        got = digest.digest(person="oc_g1", now=self.now)["conversations"]
        self.assertEqual([c["chat_id"] for c in got], ["oc_g1"], "直接给群的 chat_id：Odo 没说话也算")
        self.assertEqual([m["text"] for m in got[0]["messages"]], ["群里 Odo 没说话"])
        self.assertEqual(digest.digest(person="g1", now=self.now)["conversations"], [], "只给片段不放开")
        put("om_g1long", "oc_g1", "报" * 1200, T + 13 * 3600, sid="ou_x")
        long = digest.digest(person="oc_g1", now=self.now)["conversations"][0]["messages"][-1]["text"]
        self.assertEqual(len(long), 1200, "盯群时长消息不截断")

    def test_person_summary_and_days(self):
        got = digest.digest(person="张小", summary=True, now=self.now)["conversations"]
        self.assertEqual([c["chat_id"] for c in got], ["oc_c"])
        self.assertNotIn("messages", got[0])
        week = digest.digest(days=2, person="oc_c", now=self.now)["conversations"]
        self.assertEqual(week[0]["count"]["them"], 2, "两天里含昨天那条")
        self.assertEqual(len(digest.digest(include_owner=True, now=self.now)["conversations"]), 3)

    def test_person_names_owner(self):
        """主人问为什么发给他时，digest --person 主人要查得到自己刚发的，不然会猜成发错了"""
        for who in ("主人", "oc_owner", "ou_owner"):
            got = digest.digest(person=who, now=self.now)["conversations"]
            self.assertEqual([c["chat_id"] for c in got], ["oc_owner"], who)
        self.assertEqual(digest.digest(person="张小", now=self.now)["conversations"][0]["chat_id"], "oc_c")

    def test_owner_reminders_are_marked(self):
        """主人 12-28：点验证、查手机这类系统提醒不占他的一小时间隔；借这些 flow 真问他的、正经找他说事的照旧算"""
        def sent(mid, chat, flow, asks=0):
            put(mid, chat, "弹了验证", T + 13 * 3600, sender="app", sid="cli_odo")
            store.log_send(message_id=mid, chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type="text",
                           content="{}", flow=flow, asks=asks, sent_at=T + 13 * 3600, error=None)
        sent("om_v", "oc_owner", "odo.web_read_verify")
        sent("om_a", "oc_owner", "social_collector.alert")
        sent("om_q", "oc_owner", "codex.reply_error", asks=1)
        sent("om_n", "oc_owner", "odo.owner_notify")
        sent("om_c", "oc_c", "odo.web_read_verify")
        got = {m["message_id"]: m.get("notice") for c in digest.digest(include_owner=True, now=self.now)["conversations"] for m in c["messages"]}
        self.assertEqual({k for k, v in got.items() if v}, {"om_v", "om_a"})
        self.assertLessEqual({"om_q", "om_n", "om_c"}, set(got))


if __name__ == "__main__":
    unittest.main()
