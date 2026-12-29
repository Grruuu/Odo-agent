import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from odo import choices, later, review, store, style, tonecheck
from odo.__main__ import main

GOOD = dict(title="老品表剩下的 33 行，还要打九折吗？", body="你说的第 7 行起打九折，前面的都改过了，第 20、21 行和 33–63 行还是原来的数",
            options=["剩下的也打九折 :: 全年 131,420 件，比现在少 1,919 件", "不打了，就用现在的 :: 全年 133,339 件"], recommend=1)


def check(title=GOOD["title"], body=GOOD["body"], options=GOOD["options"], recommend=GOOD["recommend"]):
    return style.check_choice(title, body, choices.parse_options(options, recommend), recommend)


class CheckTest(unittest.TestCase):
    def hit(self, word, **k):
        out = check(**k)
        self.assertTrue(any(word in x for x in out), (word, out))

    def test_good_card_passes(self):
        self.assertEqual(check(), [])
        self.assertEqual(check("Nigel 的两盏灯寄什么颜色呀？", "", ["黑白各一盏", "两盏黑色", "两盏白色"], None), [])

    def test_real_card_from_1223_is_stopped(self):
        out = check("老品新版只补没调过的月份吗？",
                    "老品表少了 3 行，昨天剩下的卡别点啦～新版有 20 行另外调过，全年合计 133,339 件\n\n"
                    "保留新调整，只把剩下 365 格按原值打九折、四舍五入到十位，全年预计 131,420 件，约 2,620.31 万元",
                    ["只补这 365 格", "保留新版，不再改"], None)
        self.assertTrue(any("正文" in x and "60 字以内" in x for x in out), out)

    def test_each_rule(self):
        self.hit("标题不是问句", title="越南样品进度")
        self.hit("字以内）：只留对象", title="这票" + "很长" * 20 + "吗？")
        self.hit("又问了一句", body="这票按这条线寄吗？")
        self.hit("办事过程", body="问阿澄已经 5 个半小时了，还没回")
        self.hit("办事过程", body="漏读了两段，已记到开发 #12")
        self.hit("--recommend", body="我建议只撤这 7 个仓", recommend=None)
        self.hit("只有一个选项", options=["用这个地址"], recommend=None)
        self.hit("最多 4 个", options=[f"方案 {i}" for i in range(5)], recommend=None)
        self.hit("单看不知道", options=["确认", "先不寄"], recommend=None)
        self.hit("太长", options=["把澳洲旧仓和欧英旧档还有新列的仓也都补上", "先不补"], recommend=None)
        self.hit("有的选项写了后果", options=["补上 :: 多 3 个仓", "先不补"])
        self.hit("直角引号", body="改「老品」表")

    def test_list_to_check_is_not_counted(self):
        body = "**加拿大**\n" + "\n".join(f"- 某某型号的三脚架和快装板套装 ×{i}" for i in range(1, 7))
        self.assertEqual(check("这两单按清单提审吗？", body, ["按清单提审", "清单要改"], None), [])


class SendTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM choice_cards")
        self.cards = []

        def send(to, msg_type, card, **k):
            self.cards.append(card)
            return {"message_id": "om_c", "chat_id": "oc_c"}
        for p in (mock.patch.object(choices, "send_message", side_effect=send),
                  mock.patch.object(choices, "first_contact", return_value=False),
                  *(mock.patch(f"odo.send.{f}", False) for f in ("_guard_repeats", "_guard_claude", "_pace"))):  # 命令行会打开这几个全局开关，跑完要还原，不然后面的测试文件会被拦
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, env=None, *extra, **k):
        k = {**GOOD, **k}
        argv = ["send-choice", "--to", "oc_c", "--flow", k.get("flow", "odo.t"), "--identity", "身份", "--title", k["title"], "--body", k["body"]]
        for o in k["options"]:
            argv += ["--option", o]
        if k["recommend"]:
            argv += ["--recommend", str(k["recommend"])]
        with mock.patch.dict(os.environ, env or {}), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            try:
                main([*argv, *extra])
                return 0, ""
            except SystemExit as e:
                return e.code, err.getvalue()

    def test_layout_one_row_per_option_with_divider(self):
        self.assertEqual(self.run_cli()[0], 0)
        els = self.cards[0]["body"]["elements"]
        self.assertEqual([e["tag"] for e in els], ["markdown", "hr", "column_set", "hr", "column_set"])
        first, second = json.dumps(els[2], ensure_ascii=False), json.dumps(els[4], ensure_ascii=False)
        for x in ("剩下的也打九折", "建议", "131,420", "primary_filled", '"i": 0'):
            self.assertIn(x, first)
        self.assertNotIn("建议", second)
        self.assertIn('"i": 1', second)
        self.assertIn("header", self.cards[0])
        self.assertTrue(choices._has_buttons(self.cards[0]))

    def test_choice_is_label_only_and_notes_go_away(self):
        self.run_cli()
        with mock.patch.object(choices.threading, "Thread"):
            r = choices.handle_action({"context": {"open_message_id": "om_c"}, "operator": {"open_id": "ou_x"},
                                       "action": {"value": {"odo": "choice", "i": 0}}})
        text = json.dumps(r["card"], ensure_ascii=False)
        self.assertIn("已选：剩下的也打九折", text)
        self.assertNotIn(choices.ROW_ID, text)
        self.assertNotIn("选这个", text)
        self.assertEqual(choices.get_choice("om_c")["label"], "剩下的也打九折")

    def test_who_clicked_is_call_name(self):
        """谁点的不写全名；给业务系统的回执照旧给通讯录里的名字"""
        store.upsert_user("ou_cf1", "方致远（Wendy/小熊）", source="contact")
        store.upsert_user("ou_cf2", "钟灵毓", source="contact")
        self.addCleanup(lambda: (store.db().execute("DELETE FROM users WHERE open_id LIKE 'ou_cf%'"), store.db().commit()))
        for who, call in (("ou_cf1", "Wendy"), ("ou_cf2", "灵毓")):
            store.db().execute("DELETE FROM choice_cards WHERE message_id='om_c'")
            self.run_cli(None, "--allow", who)
            click = {"context": {"open_message_id": "om_c"}, "operator": {"open_id": who}, "action": {"value": {"odo": "choice", "i": 0}}}
            with mock.patch.object(choices.threading, "Thread"):
                no = choices.handle_action({**click, "operator": {"open_id": "ou_x"}})
                self.assertEqual(no["toast"]["content"], f"这个选择需要 {call} 来点")
                first, again = choices.handle_action(click), choices.handle_action(click)
            self.assertIn(f"<font color='grey'>{call} · ", json.dumps(first["card"], ensure_ascii=False))
            self.assertIn(f"<font color='grey'>{call}</font>", json.dumps(again["card"], ensure_ascii=False))
            self.assertTrue(choices.chooser("om_c").startswith(f"{call} · "))
            self.assertEqual(choices.get_choice("om_c")["operator_name"], store.user(who)["name"])

    def test_receipt_accepts_notes(self):
        self.run_cli()
        row = store.db().execute("SELECT * FROM choice_cards WHERE message_id='om_c'").fetchone()
        self.assertEqual(choices._receipt_body(row, json.loads(row["options"]), []), GOOD["body"])

    def test_plain_options_keep_old_layout(self):
        self.run_cli(options=["发", "先不发"], recommend=None)
        self.assertEqual(self.cards[0]["body"]["elements"][-1]["tag"], "column_set")

    def test_gate_for_codex_and_claude_only(self):
        bad = dict(title="越南样品进度")
        for env in ({"ODO_OWNER": "codex"}, {"CLAUDE_CODE_SESSION_ID": "0f0e0d0c-0000-4000-8000-000000000000"}):
            code, err = self.run_cli(env, **bad)
            self.assertEqual(code, 5)
            self.assertIn("要读半天", err)
        self.assertEqual(self.cards, [])
        self.assertEqual(self.run_cli(None, **bad)[0], 0)   # 分不清是谁的（后端、终端）照旧

    def test_owner_card_is_checked_too(self):
        self.assertEqual(self.run_cli({"ODO_OWNER": "codex", "FEISHU_OWNER_CHAT_ID": "oc_c"}, title="众包海派")[0], 5)

    def test_fixed_templates_multi_and_style_ok_pass(self):
        env = {"ODO_OWNER": "codex", "FEISHU_OWNER_CHAT_ID": "oc_c"}
        with mock.patch.object(style, "CHOICE_FIXED", ("crm.order_delete.", "oms.resubmit")):   # 系统仓库自己登记的固定模板
            for flow in ("crm.order_delete.a.b", "oms.resubmit"):
                self.assertEqual(self.run_cli(env, title="固定标题", flow=flow)[0], 0, flow)
        self.assertEqual(self.run_cli(env, title="固定标题", flow="crm.order_delete.a.b")[0], 5)   # 没登记的照查
        self.assertEqual(self.run_cli(env, "--multi", title="第一批报名")[0], 0)
        self.assertEqual(self.run_cli(env, "--style-ok", title="第一批报名")[0], 0)

    def test_recommend_out_of_range(self):
        self.assertEqual(self.run_cli(recommend=3)[0], 5)

    def test_recommend_survives_review(self):
        self.assertIn("recommend", review._PARAMS)
        row = {"cmd": "send-choice", "to_id": "oc_c", "params": json.dumps(
            {"title": "问？", "option": ["甲 :: 一", "乙 :: 二"], "recommend": 2, "body": "", "flow": "odo.t", "identity": "身份"})}
        argv = later._argv(row)
        self.assertEqual(argv[argv.index("--recommend") + 1], "2")


class ToneCardTest(unittest.TestCase):
    def test_parse(self):
        t, b, o, r = tonecheck.parse_card("标题：还要打九折吗？\n正文：改过的不动\n- 甲 1 件\n选项：打九折 :: 少 10 件\n选项：不打了 :: 不变\n建议：1")
        self.assertEqual((t, b, r), ("还要打九折吗？", "改过的不动\n- 甲 1 件", 1))
        self.assertEqual([(x["label"], x["note"]) for x in o], [("打九折", "少 10 件"), ("不打了", "不变")])


if __name__ == "__main__":
    unittest.main()
