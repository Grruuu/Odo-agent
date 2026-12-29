"""卡片里列表项后面紧跟的一行不能被飞书接到上一条末尾（主人 12-24）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import feishu, listener, send  # noqa: E402

BODY = "两单有进展啦\n**韩国**\n- 甲 已发货，单号已回填\n**澳洲**\n- 乙 等备案，生效后接着发"
FIXED = "两单有进展啦\n**韩国**\n- 甲 已发货，单号已回填\n\n**澳洲**\n- 乙 等备案，生效后接着发"


def _md(content):
    return json.loads(content)["body"]["elements"][0]["content"]


class CardListsTest(unittest.TestCase):
    def test_split_lists(self):
        f = feishu.split_lists
        self.assertEqual(f(BODY), FIXED)
        self.assertEqual(f(FIXED), FIXED)   # 已经空行的不再加
        self.assertEqual(f("- 甲 39.99 美元\n合计 39.99 美元\n另外一行"), "- 甲 39.99 美元\n\n合计 39.99 美元\n另外一行")
        self.assertEqual(f("1. 甲\n   补一句\n2. 乙"), "1. 甲\n\n补一句\n2. 乙")
        for same in ("- 甲\n  - 乙\n- 丙", "第一行\n第二行", "**粗体**开头\n下一行", "```\n- a\nb\n```", "3.5 米\n下一行", ""):
            self.assertEqual(f(same), same)

    def test_bullet_plus_number(self):
        """「- 1. 甲」只留编号，避免飞书拆成空圆点下面再套一层编号"""
        f = feishu.plain_numbers
        self.assertEqual(f("**今天**\n- 1. 甲\n- 2. 乙\n**昨天**\n• 3) 丙"), "**今天**\n1. 甲\n2. 乙\n**昨天**\n3) 丙")
        for same in ("- 甲\n  1. 乙", "- 12.5 美元", "- 3 件", "- 1.", "```\n- 1. a\n```", "1. 甲", "- **1. 甲**", ""):
            self.assertEqual(f(same), same)
        body = "八条反馈\n\n**今天最急**\n- 1. 甲\n- 2. 乙\n\n**昨天提的**\n- 3. 丙"
        want = "1. 甲\n2. 乙\n\n**昨天提的**\n3. 丙"
        c = feishu.Client("a", "b")
        with mock.patch.object(c, "request", return_value={}) as rq:
            c.send_message("oc_x", "interactive", send.build_note(body))
            c.send_message("oc_x", "interactive", {"body": {"elements": [{"tag": "markdown", "content": body}]}})
        for call in rq.call_args_list:
            self.assertIn(want, _md(call.kwargs["json"]["content"]))
        post = json.dumps(send.build_post("两样\n- 1. 甲\n- 2. 乙"), ensure_ascii=False)
        self.assertIn("两样\\n1. 甲\\n2. 乙", post)
        self.assertEqual(send.agent_text("**要问的**\n- 1. 甲\n- 乙"), "【要问的】\n1. 甲\n• 乙")

    def test_nested_elements_and_input_untouched(self):
        card = {"body": {"elements": [{"tag": "collapsible_panel", "elements": [{"tag": "markdown", "content": "- 甲\n合计"}]},
                                      {"tag": "plain_text", "content": "- 甲\n合计"}]}}
        out = feishu.fix_card(card)["body"]["elements"]
        self.assertEqual(out[0]["elements"][0]["content"], "- 甲\n\n合计")
        self.assertEqual(out[1]["content"], "- 甲\n合计")
        self.assertEqual(card["body"]["elements"][0]["elements"][0]["content"], "- 甲\n合计")

    def test_every_way_out(self):
        c = feishu.Client("a", "b")
        card = send.build_note(BODY)
        with mock.patch.object(c, "request", return_value={}) as rq:
            c.send_message("oc_x", "interactive", card)
            c.send_message("oc_x", "interactive", json.dumps(card))
            c.reply_message("om_x", "interactive", card)
            c.update_card("om_x", card, mirror=False)
            for call in rq.call_args_list:
                self.assertEqual(_md(call.kwargs["json"]["content"]), FIXED)
            rq.reset_mock()
            c.send_message("oc_x", "text", json.dumps({"text": BODY}))   # 普通消息照原样
            self.assertEqual(json.loads(rq.call_args.kwargs["json"]["content"])["text"], BODY)

    def test_card_after_click(self):
        try:
            import lark_oapi  # noqa: F401
        except ImportError:
            self.skipTest("没装 lark_oapi")
        resp = {"toast": {"type": "success", "content": "好"}, "card": {"type": "raw", "data": send.build_note(BODY)}}
        with mock.patch("odo.choices.handle_action", return_value=resp), mock.patch.object(listener, "_to_dict", return_value={}):
            out = listener.on_card_action(object())
        self.assertEqual(out.card.data["body"]["elements"][0]["content"], FIXED)


if __name__ == "__main__":
    unittest.main()
