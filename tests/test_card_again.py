import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  本地临时库，不连飞书
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from odo import choices, feishu, send, store
from odo.__main__ import main


class CardAgainTest(unittest.TestCase):
    """说「点一下原卡」时把原卡再发一张，点副本等于点原卡（主人 12-08）"""

    def setUp(self):
        self.db = store.db()
        for table in ("sends", "messages", "choice_cards", "card_actions"):
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("DELETE FROM meta WHERE key LIKE 'card_cop%'")
        self.db.commit()
        self.client = mock.create_autospec(feishu.Client, instance=True)
        ids = iter(["om_orig", "om_note", "om_copy", "om_more"])
        self.client.send_message.side_effect = lambda *a, **k: {"message_id": next(ids), "chat_id": "oc_r"}
        self.client.get_message.return_value = None
        patches = [mock.patch.object(feishu, "_client", self.client),
                   mock.patch.object(choices.threading, "Thread")]
        for field in ("_guard_repeats", "_guard_claude", "_pace"):
            patches.append(mock.patch.object(send, field, False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        choices.send_choice_card("oc_r", "走 UPS 吗", "脚架、球台 UPS 暂估 180–220 元", ["走 UPS", "先不寄"],
                                 "身份", "crm.ship_quote")
        self.chat("om_u1", "om_u2")   # 原卡之后她又说了两句，卡已经被顶上去了

    def chat(self, *mids):
        for m in mids:
            store.upsert_message({"message_id": m, "chat_id": "oc_r", "msg_type": "text", "create_time": "1",
                                "sender": {"sender_type": "user", "id": "ou_r"}, "body": {"content": "{}"}}); self.db.commit()

    def note(self, *extra):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            try:
                main(["send-note", "--to", "oc_r", "--flow", "crm.reply", "--style-ok",
                      "--text", "脚架和球台点下面这张卡我就去取号", *extra])
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def click(self, mid, i=0):
        return choices.handle_action({"context": {"open_message_id": mid}, "operator": {"open_id": "ou_r"},
                                      "action": {"value": {"odo": "choice", "i": i}}})

    def test_copy_follows_note_and_click_counts_on_original(self):
        code, out, _ = self.note("--with-card", "om_orig")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["card_again"], "om_copy")
        sent = [c.args[2] for c in self.client.send_message.call_args_list]
        self.assertEqual(json.loads(sent[2]), json.loads(sent[0]))   # 副本和原卡一样
        r = self.click("om_copy")
        self.assertEqual(r["toast"]["type"], "success")
        got = choices.get_choice("om_orig")
        self.assertEqual((got["status"], got["label"]), ("chosen", "走 UPS"))
        self.assertEqual(choices.linked("om_copy"), ["om_orig"])
        self.assertEqual(choices.linked("om_orig"), ["om_copy"])
        # 再点原卡：已经选过
        self.assertEqual(self.click("om_orig", 1)["toast"]["type"], "info")

    def test_synced_content_without_callbacks_not_used(self):
        # 同步把原卡从飞书拉回来，按钮只剩 element_id、没有 behaviors；拿它发副本，点了没反应
        card = json.loads(self.db.execute("SELECT card FROM choice_cards WHERE message_id='om_orig'").fetchone()["card"])
        synced = json.loads(json.dumps(card).replace('"behaviors"', '"x_behaviors"'))
        self.db.execute("UPDATE messages SET content=? WHERE message_id='om_orig'", (json.dumps(synced),))
        self.db.commit()
        self.note("--with-card", "om_orig")
        copy = json.loads(self.client.send_message.call_args_list[2].args[2])
        self.assertTrue(choices._has_buttons(copy))
        self.assertFalse(choices._has_buttons(synced))
        self.assertEqual(self.click("om_copy")["toast"]["type"], "success")

    def test_edit_original_also_edits_copy(self):
        self.note("--with-card", "om_orig")
        self.client.request = mock.Mock()
        feishu.Client.update_card(self.client, "om_orig", {"x": 1})
        paths = [c.args[1] for c in self.client.request.call_args_list]
        self.assertEqual(paths, ["/im/v1/messages/om_orig", "/im/v1/messages/om_copy"])

    def test_chosen_card_refused_and_note_not_sent(self):
        self.click("om_orig")
        code, _, err = self.note("--with-card", "om_orig")
        self.assertEqual(code, 6)
        self.assertIn("已经点过", err)
        self.assertEqual(self.client.send_message.call_count, 1)   # 那句话也没发

    def test_card_just_above_not_copied(self):  # 原卡就在正上方，又附了一张一样的
        self.db.execute("DELETE FROM messages WHERE message_id IN ('om_u1','om_u2')"); self.db.commit()
        code, out, _ = self.note("--with-card", "om_orig")
        self.assertEqual(code, 0)
        self.assertNotIn("card_again", json.loads(out))
        self.assertEqual(self.client.send_message.call_count, 2)   # 原卡 + 那句话，没有副本

    def test_other_chat_and_unknown_refused(self):
        with self.assertRaises(choices.CardAgainError):
            choices.check_again("om_orig", "oc_other")
        with self.assertRaises(choices.CardAgainError):
            choices.check_again("om_nope", "oc_r")


if __name__ == "__main__":
    unittest.main()
