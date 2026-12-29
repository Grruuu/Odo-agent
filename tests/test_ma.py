"""机器人自己说的话，提问的「吗？」「嘛？」一律写「不～」（主人 12-28），其余的「吗」写「嘛」（12-22）；引用、回传数据、替本人发的内容不动。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from odo import __main__ as cli, ownership, semantic, send, style, tonecheck, userbitable  # noqa: E402


class MaTest(unittest.TestCase):
    def test_text(self):
        self.assertEqual(style.ma("在吗？这票今天能发吗～"), "在不～这票今天能发不～")
        self.assertEqual(style.ma(None), None)

    def test_ask_becomes_bu(self):
        for a, b in [("两处都能点“添加”嘛？俄罗斯两个号先别解绑哈", "两处都能点“添加”不～俄罗斯两个号先别解绑哈"),
                     ("谷仓接单了嘛？？", "谷仓接单了没～"), ("能看就够了吗～", "能看就够了没～"), ("有消息了 嘛？", "有消息了 没～"), ("今天还没到的话，能补发嘛?", "今天还没到的话，能补发不～"),
                     ("先不加固可以嘛？", "先不加固可以不～"), ("分别寄两票嘛？", "分别寄两票不～")]:
            self.assertEqual(style.ma(a), b)

    def test_kept_when_bu_does_not_fit(self):
        for s in ("还没到嘛？", "不用寄了嘛？", "能不能寄嘛？", "含不含税嘛？", "能否借 1 盏嘛？", "先别寄嘛？", "这样不行嘛？", "干嘛？", "真的嘛？",
                  "开完会了嘛～", "推仓前标缺也提醒嘛", "这样排可以嘛，哪里要改"):
            self.assertEqual(style.ma(s), s)
        self.assertEqual(style.ma("还没到吗？"), "还没到嘛？")

    def test_two_tildes_at_most(self):
        """主人 11-26：一条里「～」最多两个，后几问写「不？」"""
        self.assertEqual(style.ma("好嘞～能发嘛？急嘛？含税嘛？"), "好嘞～能发不～急不？含税不？")
        self.assertEqual(style.ma("好嘞～记下啦～交给顺丰了嘛？"), "好嘞～记下啦～交给顺丰了没？")
        self.assertEqual(style.ma("好嘞～记下啦～能发吗～"), "好嘞～记下啦～能发不？")

    def test_bu_still_counts_as_asking(self):
        """问号没了，照样认得出是在问：对方回了要挂 Typing、连着追问要拦、卡片标题算问句"""
        self.assertTrue(send.is_question("post", json.dumps(send.build_post("两处都能点不～先别解绑哈\n这票今天能发不～"))))
        self.assertTrue(send.is_question("post", json.dumps(send.build_post("是有意改的不～回我改回就行"))))
        for t in ("要不～我先发一版", "好嘞～", "不～"):
            self.assertFalse(send.is_question("post", json.dumps(send.build_post(t))), t)
        self.assertTrue(send.is_question("post", json.dumps(send.build_post("香港那边有回复了没～"))))
        self.assertEqual(style.qmark("到 Joe 的 4126 了 没～"), "到 Joe 的 4126 了 没？")
        self.assertEqual(semantic.count_questions("能发不～急不？到了没～"), 3)
        self.assertIsNone(style.edit_relative("这票改成分箱了没～"))
        self.assertTrue(style.ask_streak("急不～", ["能发不～", "到了没～"]))
        self.assertFalse([x for x in style.check_choice("今天发不～", "", [{"label": "发"}, {"label": "先等等"}]) if "不是问句" in x])
        for t in ("能改不～", "改了没～"):
            self.assertTrue(ownership.ASK_RX.search(t))
            with self.assertRaises(ValueError):
                userbitable.check_notice(t)

    def test_quotes_and_names_kept(self):
        for s in ("他问“能发吗”", "《能发吗》", "https://a.cn/吗?x=1", "> 能发吗", "吗啡", "`吗`"):
            self.assertEqual(style.ma(s), s)
        self.assertEqual(style.ma("他问“能发吗”，你看行吗？"), "他问“能发吗”，你看行不～")

    def test_card_keeps_button_value(self):
        card = {"body": {"elements": [{"tag": "markdown", "content": "要发吗？"},
                                      {"tag": "button", "text": {"tag": "plain_text", "content": "发吗"},
                                       "value": {"text": "发吗"}}]}}
        els = style.ma_card(card)["body"]["elements"]
        self.assertEqual(els[0]["content"], "要发不～")
        self.assertEqual(els[1]["text"]["content"], "发嘛")
        self.assertEqual(els[1]["value"], {"text": "发吗"})

    def _parse(self, *argv):
        return cli._spoken(cli.build_parser().parse_args(list(argv)))

    def test_send_commands(self):
        a = self._parse("send-note", "--to", "oc_x", "--flow", "t", "--text", "能发吗？", "--footnote", "急吗")
        self.assertEqual((a.text, a.footnote), ("能发不～", "急嘛"))
        a = self._parse("send-choice", "--to", "oc_x", "--flow", "t", "--identity", "Odo", "--title", "发吗？",
                        "--body", "够吗", "--option", "发 :: 今天能到吗")
        self.assertEqual((a.title, a.body, a.option), ("发不～", "够嘛", ["发 :: 今天能到嘛"]))
        a = self._parse("edit-note", "om_x", "--flow", "t", "--text", "能发吗？")
        self.assertEqual(a.text, "能发不～")

    def test_from_file_and_stdin(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.md")
            with open(p, "w", encoding="utf-8") as f:
                f.write("能发吗？")
            a = self._parse("send-note", "--to", "oc_x", "--flow", "t", "--text-file", p)
            self.assertEqual((a.text, a.text_file), ("能发不～", None))
        with mock.patch("sys.stdin", io.StringIO("能发吗？")):
            a = self._parse("send-card", "--to", "oc_x", "--flow", "t", "--identity", "Odo", "--title", "发吗", "--body-file", "-")
        self.assertEqual((a.title, cli._raw_body(a)), ("发嘛", "能发不～"))

    def test_raw(self):
        self.assertEqual(json.loads(cli._spoken_raw('{"text": "能发吗？"}')), {"text": "能发不～"})

    def test_other_commands_untouched(self):
        a = self._parse("todo", "note", "1", "--text", "他问能发吗")
        self.assertEqual(a.text, "他问能发吗")

    def test_tone_cases_match_both(self):
        c = {"intent": "chat", "must_not": ["要我.{0,4}吗"], "must": ["吗"]}
        with mock.patch.object(tonecheck, "gate", return_value=[]):
            self.assertEqual(tonecheck.score(c, "能发嘛？"), [])
            self.assertEqual(len(tonecheck.score(c, "要我去问嘛？")), 1)
            self.assertEqual(tonecheck.score(c, "能发不～"), [])
            self.assertEqual(len(tonecheck.score(c, "要我去问不～")), 1)
            bad = {"intent": "chat", "must_not": ["没[^，。]*不～"]}   # 专考「不～」的看原字
            self.assertEqual(len(tonecheck.score(bad, "还没到不～")), 1)
            self.assertEqual(tonecheck.score(bad, "还没到嘛？"), [])
            asked = {"intent": "chat", "must_not": ["发出去?了(?!吗|嘛|么)"]}   # 问「发出了不～」不算说已经发了
            self.assertEqual(tonecheck.score(asked, "那票发出了没～"), [])
            self.assertEqual(len(tonecheck.score(asked, "那票发出了～")), 1)
        self.assertFalse(tonecheck.SOFT.search("能发嘛？"))
        self.assertTrue(tonecheck.SOFT.search("能发不～"))
        self.assertEqual(tonecheck.clean("能发嘛？"), "能发不～")


if __name__ == "__main__":
    unittest.main()
