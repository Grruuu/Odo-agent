import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  本地临时库，不连飞书
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from odo import choices, feishu, send, store
from odo.__main__ import main


class ChoiceReceiptTest(unittest.TestCase):
    def setUp(self):
        self.db = store.db()
        for table in ("sends", "messages", "choice_cards", "card_actions"):
            self.db.execute(f"DELETE FROM {table}")
        self.client = mock.create_autospec(feishu.Client, instance=True)
        self.client.send_message.return_value = {"message_id": "om_card", "chat_id": "oc_receipt"}
        self.client.user.return_value = {"open_id": "ou_click", "union_id": "on_directory"}
        patches = [mock.patch.object(feishu, "_client", self.client),
                   mock.patch.object(choices.threading, "Thread")]
        for field in ("_guard_repeats", "_guard_claude", "_pace"):
            patches.append(mock.patch.object(send, field, False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            main(list(args))
        return json.loads(out.getvalue())

    def send_card(self, **kwargs):
        choices.send_choice_card("oc_receipt", "问题", "原文",
                                 [{"label": "确认", "value": {"rows": [1, 2]}}, {"label": "取消", "value": False}],
                                 "身份", "test.receipt", **kwargs)

    def click(self, operator="ou_click", index=0):
        return choices.handle_action({"context": {"open_message_id": "om_card"},
                                      "operator": {"open_id": operator, "union_id": "on_untrusted"},
                                      "action": {"value": {"odo": "choice", "i": index, "label": "伪造"}}})

    def assert_rejected(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as ex:
                main(["choice", "om_card", "--receipt"])
        self.assertNotEqual(ex.exception.code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("回执", err.getvalue())

    def test_cli_body_parts_and_open_choice(self):
        grey = "<font color='grey'>这是正文</font>"
        self.cli("send-choice", "--to", "oc_receipt", "--flow", "test.receipt", "--identity", "身份",
                 "--title", "问题", "--option", "确认", "--option", "取消", "--allow", "ou_click",
                 "--body", "前段 **原样**  \n第二行\n---\n" + grey)
        self.click("ou_other")
        r = self.cli("choice", "om_card", "--receipt")
        self.assertEqual(r, {"message_id": "om_card", "chat_id": "oc_receipt", "question": "问题",
                             "flow": "test.receipt", "status": "open", "body_text": "前段 **原样**  \n第二行\n" + grey,
                             "allowed": ["ou_click"], "option_labels": ["确认", "取消"], "option_values": ["确认", "取消"],
                             "operator_union_id": None})
        self.assertIsNone(self.cli("choice", "om_missing", "--receipt"))
        self.client.user.assert_not_called()

    def test_chosen_receipt_with_wait_and_directory_lookup(self):
        self.send_card(allowed=["ou_click", "ou_other"])
        self.click()
        self.click("ou_other", 1)  # 迟到的点击不能改掉第一次的选择
        normal = self.cli("choice", "om_card")
        self.assertEqual(set(normal), {"message_id", "chat_id", "question", "flow", "status", "operator",
                                       "operator_name", "index", "label", "value", "chosen_at"})
        self.client.user.assert_not_called()
        self.assertEqual(self.cli("choice", "om_card", "--wait", "1", "--receipt"),
                         dict(normal, operator_union_id="on_directory", allowed=["ou_click", "ou_other"],
                              body_text="原文", option_labels=["确认", "取消"], option_values=[{"rows": [1, 2]}, False]))
        self.assertEqual((normal["status"], normal["operator"], normal["label"], normal["value"]),
                         ("chosen", "ou_click", "确认", {"rows": [1, 2]}))
        self.client.user.assert_called_once_with("ou_click")

    def test_vertical_buttons_no_footer_or_body(self):
        opts = ["甲", "乙", "丙", "丁"]
        with mock.patch.object(choices, "first_contact", return_value=False):
            choices.send_choice_card("oc_receipt", "标题", [], opts, "身份", "test")
        r = self.cli("choice", "om_card", "--receipt")
        self.assertEqual((r["allowed"], r["body_text"], r["option_labels"]), ([], "", opts))

    def test_missing_or_mismatched_callback_evidence(self):
        self.send_card()
        self.click()
        for field, value in [("result", "already"), ("operator", "ou_other"), ("value", '{"odo":"choice","i":1}'),
                             ("value", '{"odo":"other","i":0}'), ("message_id", "om_other")]:
            with self.subTest(field=field), store.tx():
                original = self.db.execute(f"SELECT {field} FROM card_actions").fetchone()[0]
                self.db.execute(f"UPDATE card_actions SET {field}=?", (value,))
                self.assert_rejected()
                self.db.execute(f"UPDATE card_actions SET {field}=?", (original,))
        self.db.execute("DELETE FROM card_actions")
        self.assert_rejected()
        self.client.user.assert_not_called()

    def test_mismatched_question_buttons_and_selected_value(self):
        self.send_card()
        self.click()
        for field, value in [("question", "其他标题"), ("options", '[{"label":"替换","value":"x"}]'),
                             ("allowed", '["ou_other"]'), ("chosen_label", "取消"), ("chosen_value", "false")]:
            with self.subTest(field=field), store.tx():
                original = self.db.execute(f"SELECT {field} FROM choice_cards").fetchone()[0]
                self.db.execute(f"UPDATE choice_cards SET {field}=?", (value,))
                self.assert_rejected()
                self.db.execute(f"UPDATE choice_cards SET {field}=?", (original,))
        self.client.user.assert_not_called()

    def test_mismatched_original_send(self):
        self.send_card()
        card = json.loads(self.db.execute("SELECT card FROM choice_cards").fetchone()[0])
        card["body"]["elements"][0]["content"] = "替换后的正文"
        self.db.execute("UPDATE choice_cards SET card=?", (json.dumps(card),))
        self.assert_rejected()

    def test_unavailable_or_mismatched_directory(self):
        self.send_card()
        self.click()
        for user in ({}, {"open_id": "ou_other", "union_id": "on_other"}):
            with self.subTest(user=user):
                self.client.user.return_value = user
                self.assert_rejected()
        self.client.user.side_effect = feishu.FeishuError("查询用户", 403)
        self.assert_rejected()

    def test_send_retry_preserves_original_receipt(self):
        self.send_card(allowed=["ou_click"], uuid="retry")
        self.click()
        choices.send_choice_card("oc_receipt", "另一个标题", "重试时的正文", ["新选项"], "身份", "other", uuid="retry")
        r = self.cli("choice", "om_card", "--receipt")
        self.assertEqual((r["status"], r["question"], r["body_text"], r["label"], r["allowed"]),
                         ("chosen", "问题", "原文", "确认", ["ou_click"]))





    def test_interrupted_callback_does_not_record_a_choice(self):
        self.send_card()
        self.db.execute("""CREATE TEMP TRIGGER fail_receipt BEFORE INSERT ON card_actions
                           BEGIN SELECT RAISE(ABORT, 'test'); END""")
        self.addCleanup(self.db.execute, "DROP TRIGGER fail_receipt")
        with self.assertRaises(sqlite3.IntegrityError):
            self.click()
        self.assertEqual(self.cli("choice", "om_card", "--receipt")["status"], "open")
        self.client.user.assert_not_called()


class TidyLinesTest(unittest.TestCase):
    """按钮卡的回执和写表确认卡同一个样子"""

    def test_tidy(self):
        from odo.choices import tidy_lines
        got = tidy_lines("**改哪里**：「表」，2 行\n**为什么改**：补资料\n**会议**：周会\n普通一句")
        self.assertEqual(got.split("\n"), ["「表」，2 行", "<font color='grey'>补资料</font>",
                                            "<font color='grey'>会议</font>　周会", "普通一句"])
        self.assertEqual(tidy_lines("**C2**　新配件"), "**C2**　新配件", "没有冒号的加粗不动")


