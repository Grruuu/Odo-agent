"""发之前先想：思考卡（think.py，主人 11-25）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import codexreply, store, think  # noqa: E402

CARD = dict(need="她要 Chris 的电池寄出去", block="一号仓虚拟仓可能是 0", unasked="无", say="电池单批了，正在取号")
LONG = "Chris 的电池单批下来了，我这就去配货取号，取到号马上告诉你，顺便看了下虚拟仓够不够"


class ThinkTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta WHERE key LIKE 'think:%'")
        store.db().commit()

    def test_long_codex_reply_needs_card_everywhere(self):
        for flow in ("crm.reply", "oms.reply", "odo.reply", "crm.ponder"):
            self.assertTrue(think.needed("send-note", flow, LONG, "codex", "oc_x"), flow)

    def test_exempt(self):
        self.assertFalse(think.needed("send-note", "crm.reply", "好嘞，记下了", "codex", "oc_x"), "收尾短句")
        self.assertFalse(think.needed("send-note", "crm.reply", LONG, "claude", "oc_x"), "只管 Codex")
        self.assertFalse(think.needed("send-note", "crm.rita_copy_check", LONG, "codex", "oc_x"), "定时任务的固定提问")
        self.assertFalse(think.needed("send-note", "odo.reflect.weekly.reply", LONG, "codex", "oc_x"), "回主人的复盘")
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_CHAT_ID": "oc_me"}):
            self.assertFalse(think.needed("send-note", "crm.reply", LONG, "codex", "oc_me"), "发给主人")
        with mock.patch.dict(os.environ, {"ODO_DEFERRED": "1"}):
            self.assertFalse(think.needed("send-note", "crm.reply", LONG, "codex", "oc_x"), "排着到点发的")

    def test_gate_blocks_without_card_then_passes(self):
        a = SimpleNamespace(cmd="send-note", flow="crm.reply", to="oc_x")
        with mock.patch("odo.owner.current", return_value="codex"):
            with self.assertRaises(SystemExit) as e:
                think.gate(a, LONG)
            self.assertEqual(e.exception.code, 6)
            think.save("oc_x", "codex", **CARD)
            think.gate(a, LONG)  # 有卡就放行

    def test_card_needs_every_line_and_expires(self):
        with self.assertRaises(ValueError):
            think.save("oc_x", "codex", **{**CARD, "block": ""})
        think.save("oc_x", "codex", **CARD)
        self.assertEqual(think.latest("oc_x")["say"], CARD["say"])
        self.assertIsNone(think.latest("oc_x", now=store.now() + think.FRESH + 5), "45 分钟前的卡不算")

    def test_deep_effort_for_brief_and_research(self):
        self.assertEqual(codexreply.effort_for({"new": [{"text": "帮我写一份 AU05 的 shooting brief"}]}), codexreply.DEEP_EFFORT)
        self.assertEqual(codexreply.effort_for({"new": [{"text": "Chris 那单发了没"}]}), codexreply.EFFORT)


if __name__ == "__main__":
    unittest.main()
