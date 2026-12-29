import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from odo import choices, feishu, send, store
from odo.__main__ import main


class MultiChoiceCardTest(unittest.TestCase):
    """多人报名 / 表态卡片（--multi）：群里每人各点各的，按钮不消失、实时更新名单"""

    def setUp(self):
        self.db = store.db()
        for table in ("sends", "messages", "choice_cards", "choice_votes", "card_actions", "users"):
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("DELETE FROM meta WHERE key LIKE 'card_cop%' OR key LIKE 'choice_%'")
        self.db.commit()
        store.upsert_user("ou_a", name="小禾", source="contact")
        store.upsert_user("ou_b", name="阿澄", source="contact")
        self.client = mock.create_autospec(feishu.Client, instance=True)
        self.client.send_message.return_value = {"message_id": "om_multi_1", "chat_id": "oc_proj"}
        self.client.user.side_effect = lambda oid: {"open_id": oid, "name": "老周"} if oid == "ou_c" else {}
        self.clock = iter(range(1797400000, 1797400100))
        patches = [mock.patch.object(feishu, "_client", self.client),
                   mock.patch.object(choices.threading, "Thread"),
                   mock.patch.object(store, "now", side_effect=lambda: next(self.clock))]
        for flag in ("_guard_repeats", "_guard_claude", "_pace"):
            patches.append(mock.patch.object(send, flag, False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def click(self, operator, i, mid="om_multi_1"):
        return choices.handle_action({
            "context": {"open_message_id": mid},
            "operator": {"open_id": operator},
            "action": {"value": {"odo": "choice", "i": i}},
        })

    def test_cli_multi_signup_votes_switch_and_lookup(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            main([
                "send-choice", "--to", "oc_proj", "--flow", "oms.signup",
                "--title", "报销入口切到飞书 Odo · 第一批报名",
                "--identity", "Odo 是办公室的 AI 助手",
                "--body", "后续统一从网页切到飞书 Odo，先开放第一批报名。",
                "--option", "我先报名切到 Odo",
                "--option", "先等等，后面统一切",
                "--multi",
            ])
        sent = json.loads(out.getvalue())
        self.assertEqual(sent["message_id"], "om_multi_1")
        self.assertFalse(choices.from_codex("om_multi_1"))

        # 第 1 位报名：保留按钮、状态仍为 open、显示名单
        r1 = self.click("ou_a", 0)
        self.assertEqual(r1["toast"]["type"], "success")
        self.assertIn("已登记", r1["toast"]["content"])
        card1 = r1["card"]["data"]
        self.assertTrue(choices._has_buttons(card1))
        self.assertIn("**我先报名切到 Odo（1）**：小禾", json.dumps(card1, ensure_ascii=False))

        # 同一人重复点同一选项：info 提示，不重复计票
        r1_dup = self.click("ou_a", 0)
        self.assertEqual(r1_dup["toast"]["type"], "info")
        self.assertIn("已经选过", r1_dup["toast"]["content"])

        # 第 2 位选另一项，第 3 位不在本地 users 表里时通过通讯录补出中文名
        r2 = self.click("ou_b", 1)
        self.assertEqual(r2["toast"]["type"], "success")
        r3 = self.click("ou_c", 0)
        self.assertEqual(r3["toast"]["type"], "success")
        card3_text = json.dumps(r3["card"]["data"], ensure_ascii=False)
        self.assertTrue(choices._has_buttons(r3["card"]["data"]))
        self.assertIn("**我先报名切到 Odo（2）**：小禾、老周", card3_text)
        self.assertIn("**先等等，后面统一切（1）**：阿澄", card3_text)

        # 第 2 位改选成报名：自动从原选项移到新选项
        r2_switch = self.click("ou_b", 0)
        self.assertEqual(r2_switch["toast"]["type"], "success")
        self.assertIn("已改为", r2_switch["toast"]["content"])
        card4_text = json.dumps(r2_switch["card"]["data"], ensure_ascii=False)
        self.assertIn("**我先报名切到 Odo（3）**：小禾、老周、阿澄", card4_text)
        self.assertNotIn("先等等，后面统一切（", card4_text)

        # get_choice 汇总正确，status 仍为 open
        summary = choices.get_choice("om_multi_1")
        self.assertTrue(summary["multi"])
        self.assertEqual(summary["status"], "open")
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["counts"], {"我先报名切到 Odo": 3, "先等等，后面统一切": 0})
        self.assertEqual(summary["by_option"]["我先报名切到 Odo"], ["小禾", "老周", "阿澄"])

    def test_multi_respects_allowed_list(self):
        choices.send_choice_card(
            "oc_proj", "限量报名", "测试", ["报名", "暂不"], "身份", "oms.signup",
            allowed=["ou_a"], multi=True,
        )
        r = self.click("ou_b", 0)
        self.assertEqual(r["toast"]["type"], "warning")
        self.assertEqual(choices.get_choice("om_multi_1")["total"], 0)


if __name__ == "__main__":
    unittest.main()
