"""试装时只理指定的人（runtime.only_from）：应用已经有同事在用时，机器人不能去回他们。

    python3 -m unittest tests.test_only_from -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import botconfig, listener, store, sync  # noqa: E402


def event(sid, chat, mid, chat_type="p2p"):
    return {"event": {"sender": {"sender_id": {"open_id": sid}, "sender_type": "user"},
                      "message": {"message_id": mid, "chat_id": chat, "chat_type": chat_type, "message_type": "text",
                                  "create_time": "1700000000000", "content": '{"text": "在吗"}'}}}


class OnlyFromTest(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(listener, "_to_dict", lambda d: d), mock.patch.object(listener, "respond"),
                  mock.patch.object(listener, "_after_message"), mock.patch("odo.frontdesk.on_user_message"),
                  mock.patch("odo.frontdesk.on_group_message"), mock.patch("odo.manualtab.ensure_later")):
            p.start()
            self.addCleanup(p.stop)
        for t in ("messages", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()

    def ids(self):
        return sorted(r[0] for r in store.db().execute("SELECT message_id FROM messages"))

    def test_only_listed_people_in_private(self):
        with mock.patch.object(botconfig, "ONLY_FROM", ("ou_owner",)):
            listener._on_message(event("ou_owner", "oc_1", "om_1"))
            listener._on_message(event("ou_aaa", "oc_2", "om_2"))
            listener._on_message(event("ou_owner", "oc_g", "om_3", "group"))
        self.assertEqual(self.ids(), ["om_1"])
        self.assertIsNone(store.chat("oc_2"), "别人的会话也不登记")

    def test_empty_means_everyone(self):
        with mock.patch.object(botconfig, "ONLY_FROM", ()):
            listener._on_message(event("ou_aaa", "oc_2", "om_2"))
        self.assertEqual(self.ids(), ["om_2"])

    def test_reactions_and_groups_skipped(self):
        ev = {"event": {"message_id": "om_1", "reaction_type": {"emoji_type": "OK"}, "operator_type": "user", "user_id": {"open_id": "ou_aaa"}}}
        with mock.patch.object(botconfig, "ONLY_FROM", ("ou_owner",)), mock.patch.object(store, "set_reaction") as put, \
                mock.patch.object(sync, "client") as cli:
            cli.return_value.bot_info.return_value, cli.return_value.app_id = {}, "cli_test"
            listener.on_reaction_created(ev)
            store.set_meta("group_list_at", 0)
            sync.discover()
        put.assert_not_called()
        cli.return_value.group_chats.assert_not_called()


if __name__ == "__main__":
    unittest.main()
