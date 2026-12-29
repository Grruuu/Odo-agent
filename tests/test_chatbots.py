"""chat-bots：列出群里的智能体和头像"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import chatbots, policy, store  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402

G = "oc_bots"


class Fake:
    bots = [("ou_odo", "Odo"), ("ou_max", "Max"), ("ou_talk", "说过话的"), ("ou_quiet", "没说过话的"), ("ou_twin", "重名"), ("ou_gone", "查不到的")]

    def __init__(self):
        self.asked = []

    def chat_bots(self, chat_id):
        return [{"bot_id": i, "bot_name": n} for i, n in self.bots]

    def get_message(self, mid):
        return {"sender": {"id": {"om_talk": "cli_talk", "om_gone": "cli_gone"}[mid], "sender_type": "app"}}

    def app_info(self, app):
        self.asked.append(app)
        if app == "cli_gone":
            raise FeishuError("no such app")
        return {"app_name": app, "avatar_url": f"https://img/{app}"}


class ChatBotsTest(unittest.TestCase):
    def setUp(self):
        for t in ("messages", "meta"):
            store.db().execute(f"DELETE FROM {t}")
        store.set_meta("bot", {"open_id": "ou_odo", "avatar": "https://img/odo"})
        store.add_bots({"cli_quiet": "没说过话的", "cli_t1": "重名", "cli_t2": "重名"},
                       {"ou_max": "https://img/max", "cli_quiet": "https://img/quiet", "cli_t1": "https://img/t1"})
        for ou, mid in (("ou_talk", "om_talk"), ("ou_gone", "om_gone")):
            store.upsert_message({"message_id": mid, "chat_id": G, "msg_type": "text", "create_time": 1_800_000_000_000,
                                  "sender": {"id": ou, "sender_type": "bot"}, "body": {"content": '{"text": "在"}'}})
        self.fake = Fake()
        p = mock.patch.object(chatbots, "client", lambda: self.fake)
        p.start()
        self.addCleanup(p.stop)

    def test_each_bot_gets_its_own_avatar(self):
        r = chatbots.listing(G)
        self.assertEqual({b["name"]: b["avatar"] for b in r["bots"]},
                         {"Odo": "https://img/odo", "Max": "https://img/max", "说过话的": "https://img/cli_talk",
                          "没说过话的": "https://img/quiet", "重名": None, "查不到的": None})
        self.assertEqual((r["count"], r["no_avatar"]), (6, ["重名", "查不到的"]), "同名的不猜，查不到的照实列出来")

    def test_found_avatar_is_remembered(self):
        chatbots.listing(G)
        self.fake.asked.clear()
        chatbots.listing(G)
        self.assertNotIn("cli_talk", self.fake.asked)

    def test_read_only_tier(self):
        self.assertEqual(policy.tool_of(["chat-bots", G]), ("chat-bots", "read"))


if __name__ == "__main__":
    unittest.main()
