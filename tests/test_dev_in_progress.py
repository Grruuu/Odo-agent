"""回人时带上他提的、正在开发的需求（主人 11-27：开发时让 Codex 先别管这件事）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import types
import unittest

from odo import codexreply  # noqa: E402


class DevInProgressTest(unittest.TestCase):
    def setUp(self):
        self.orig = codexreply.odo
        rows = [
            {"id": 9, "title": "补跟踪号", "status": "claimed", "chat_id": "oc_xh", "for_name": "小禾", "claimed_bj": "11-27 10:10"},
            {"id": 8, "title": "别人的", "status": "claimed", "chat_id": "oc_x", "for_name": "阿澄"},
            {"id": 7, "title": "还没领", "status": "pending", "chat_id": "oc_xh", "for_name": "小禾", "card": "还没给提的人发进度卡"},
        ]
        codexreply.odo = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=json.dumps(rows))

    def tearDown(self):
        codexreply.odo = self.orig

    def test_only_claimed_for_this_person(self):
        out = codexreply.dev_in_progress({"chat_id": "oc_xh", "name": "小禾"})
        self.assertEqual(len(out), 1)
        self.assertIn("#9 补跟踪号", out[0])
        self.assertEqual(codexreply.dev_in_progress({"chat_id": "oc_other", "name": "小禾"})[0][:12], out[0][:12])
        self.assertEqual(codexreply.dev_in_progress({"chat_id": "oc_none", "name": "某人"}), [])

    def test_someone_else_is_doing_it(self):
        """主人 12-28：开发需求改由别的同事在做，Odo 还跟提的人说主人正在做"""
        rows = [{"id": 9, "title": "导入原表", "status": "claimed", "chat_id": "oc_a", "for_name": "小艾", "claimed_bj": "12-28 18:15", "doer": "老周"}]
        self.assertIn("现在是 老周 在做，不是主人", codexreply.dev_in_progress({"chat_id": "oc_a", "name": "小艾"}, rows)[0])

    def test_prompt_tells_codex_to_hold(self):
        orig = (codexreply.todo_items, codexreply.person_abilities, codexreply.open_items, codexreply.recent_runs)
        codexreply.todo_items = codexreply.person_abilities = codexreply.open_items = codexreply.recent_runs = lambda *a, **k: []
        try:
            text = "\n".join(codexreply.background_lines({"chat_id": "oc_xh", "name": "小禾"}))
        finally:
            codexreply.todo_items, codexreply.person_abilities, codexreply.open_items, codexreply.recent_runs = orig
        self.assertIn("正在开发", text)
        self.assertIn("主人已经在开发，做好了你来告诉他", text)
        # 还欠进度卡的：列出来，叫它回完发卡、文字里不写
        self.assertIn("还没给他发过进度卡", text)
        self.assertIn("#7 还没领", text)
        self.assertIn("dev card", text)
        self.assertNotIn("#8 别人的", text)


if __name__ == "__main__":
    unittest.main()
