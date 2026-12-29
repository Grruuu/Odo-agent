"""消息语义层（semantic.py）与新增 style 规则单测：只验证零误伤边界，确认正常场景不被误拦。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import __main__ as cli, semantic, store, style, think  # noqa: E402

CARD = dict(need="问清楚这单卡在哪", block="可能缺库存", unasked="无", say="问清这一件事")


class SemanticLayerTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta WHERE key LIKE 'think:%'")
        store.db().commit()

    def test_related_questions_and_routine_delegate_not_overblocked(self):
        # 同一件事缺 2-3 个关联字段允许一次问清
        two_q = "这两套秒杀用的是哪家店？直播和店铺的模板名称发我一下行吗？"
        self.assertEqual(semantic.validate_send(two_q, intent="ask_info"), [])
        # 常规找熟悉对接人（如找固定的人调货、一周第 3 次找不带「帮 X 问」）不硬拦
        self.assertEqual(semantic.validate_send("一号仓帮忙调 1 个 R001-PJ05 到独立站HWS 哈", intent="delegate"), [])
        # 长一点的多单更正不硬卡 120 字
        long_fix = "更正一下三张单的运单号：" + "BX-1024 对应 EX-7731，" * 5
        self.assertEqual(semantic.validate_send(long_fix, intent="correction"), [])

    def test_blocked_and_correction_disallow_exclamation(self):
        self.assertTrue(any("感叹号" in p for p in semantic.validate_send("取号失败了！我先停着", intent="blocked")))
        self.assertEqual(semantic.validate_send("取号被拒了，先停在这等你确认", intent="blocked"), [])
        self.assertTrue(any("感叹号" in p for p in semantic.validate_send("刚才说错了！", intent="correction")))
        self.assertEqual(semantic.validate_send("那三笔不用找截图啦～有签收记录我会自动补", intent="correction"), [])

    def test_cross_system_group_guard(self):
        # systems.json 中 oc_testgroupq0000000000000000000001 属于 OMS
        sta_group = "oc_testgroupq0000000000000000000001"
        bad = semantic.validate_send("收到，我来核对", flow="crm.reply", to=sta_group)
        self.assertTrue(any("发错群" in p for p in bad), bad)
        self.assertEqual(semantic.validate_send("收到，我来核对", flow="oms.reply", to=sta_group), [])
        self.assertEqual(semantic.validate_send("收到", flow="odo.notice", to=sta_group), [])

    def test_think_card_intent_inherited_by_style_gate(self):
        think.save("oc_vito", "codex", intent="delegate", **CARD)  # 常规 delegate 允许不填 confirmed_by
        think.save("oc_amy", "codex", intent="blocked", **CARD)
        a = SimpleNamespace(style_ok=False, to="oc_amy", flow="crm.reply", cmd="send-note",
                            intent=None, footnote=None, confirmed_by=None)
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex", "FEISHU_OWNER_CHAT_ID": "oc_me"}):
            with self.assertRaises(SystemExit) as e:
                cli._style_gate(a, "取号失败了！我先停在这")
            self.assertEqual(e.exception.code, 5)
            cli._style_gate(a, "取号被拒了，我先停在这等你确认")  # 放稳语气放行


class UpgradedStyleTest(unittest.TestCase):
    def test_para_limit_one_wide_line(self):
        # 12-02 主人：飞书普通消息撑满窗口，一段 80 字铺满一整行读着累；一段 60 字以内，宽屏上一行放得下
        ok = "美西仓那单出面单了，另外两单还在仓库分货，我去问今天能不能出库"
        self.assertFalse(any(p.startswith("第") and "字" in p for p in style.check(ok)))
        long = "刚才查完北美协作表和ERP销售单，在途这几票只有美西仓那单已经出了面单，另外两单都还卡在仓库分货，我已经发消息去问仓库今天能不能出库"
        self.assertTrue(len(long) > 60)
        self.assertTrue(any(p.startswith("第 1 段") for p in style.check(long)))

    def test_internal_plumbing_blocked_but_system_qa_allowed(self):
        for bad in ("这票已经记进在办 #128 啦，明天继续看",
                    "我已把两处差异写进随手记，周五一起给主人",
                    "这条已提交群聊复核"):
            self.assertTrue(any("内部机制词" in p for p in style.check(bad)), bad)
        # 运营主动问 CRM 或需求进度时照实答不被误拦
        self.assertFalse(any("内部机制词" in p for p in style.check("这 5 票都已在 CRM 登记签收啦")))
        self.assertFalse(any("内部机制词" in p for p in style.check("单号邮件自动化的开发需求 #19 已经登记了")))

    def test_only_extreme_question_bombardment_blocked(self):
        four_q = "用的是哪家店？模板叫什么？直播排 4 场还是 5 场？上午几点开始？"
        self.assertFalse(any("问句太多" in p for p in style.check(four_q)))
        five_q = four_q + "明天 14:00 建好了吗？"
        self.assertTrue(any("问句太多" in p for p in style.check(five_q)))


if __name__ == "__main__":
    unittest.main()
