"""todos.find_people：按名字找同事（主人 12-09：传话先在名单里找，别先要名片）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from odo import store, todos  # noqa: E402


class FindPeopleTest(unittest.TestCase):
    def setUp(self):
        db = store.db()
        db.execute("DELETE FROM users")
        db.execute("DELETE FROM chats WHERE chat_id LIKE 'oc_fp%'")
        store.upsert_user("ou_fp1", "柯晓帆（Rory/阿帆）", "Rory", source="contact")
        store.upsert_user("ou_fp2", "柯晓帆", source="member")
        store.upsert_user("ou_fp3", "洪一鸣（Jet）", source="member")
        db.execute("INSERT INTO chats(chat_id, chat_mode, peer_open_id) VALUES('oc_fp1','p2p','ou_fp1')")
        db.commit()

    def test_given_name_only(self):
        hits = todos.find_people("一鸣")
        self.assertEqual([h["open_id"] for h in hits], ["ou_fp3"])
        self.assertIsNone(hits[0]["chat_id"])

    def test_alias_and_en_name(self):
        self.assertEqual([h["open_id"] for h in todos.find_people("阿帆")], ["ou_fp1"])
        self.assertEqual([h["open_id"] for h in todos.find_people("rory")], ["ou_fp1"])

    def test_same_name_with_chat_first(self):
        hits = todos.find_people("柯晓帆")
        self.assertEqual([h["open_id"] for h in hits], ["ou_fp1", "ou_fp2"])
        self.assertEqual(hits[0]["chat_id"], "oc_fp1")

    def test_directory_same_name_and_team(self):
        """12-09：Odo 名单里只有一个，通讯录里还有同名的另一个；跟指路的人同上级的排前面"""
        store.upsert_user("ou_fp4", "唐小雅（Coco）", source="contact")
        store.set_meta("directory", {"at": 0, "depts": {"d1": "市场推广组", "d2": "采购交付组", "d3": "计划部"}, "users": {
            "ou_fp4": {"name": "唐小雅（Coco）", "title": "采购主管", "depts": ["d1"], "leader": "ou_boss1"},
            "ou_fp5": {"name": "唐小雅（Mimi/豆包）", "en_name": "唐小雅（Mimi/ 豆包）", "title": "采购主管", "depts": ["d2"], "leader": "ou_boss2"},
            "ou_fp6": {"name": "周可欣（Jenny）", "title": "商品计划", "depts": ["d3"], "leader": "ou_boss2"},
            "ou_boss2": {"name": "老板二", "depts": ["d3"]}}})
        try:
            hits = todos.find_people("唐小雅", asker="ou_fp6")
            self.assertEqual([h["open_id"] for h in hits], ["ou_fp5", "ou_fp4"])
            self.assertTrue(hits[0]["same_team"])
            self.assertFalse(hits[1]["same_team"])
            self.assertEqual(hits[0]["dept"], "采购交付组")
            self.assertEqual(hits[0]["leader"], "老板二")
            self.assertEqual(hits[1]["dept"], "市场推广组")
            self.assertEqual(len(todos.find_people("唐小雅")), 2)
        finally:
            store.set_meta("directory", {})

    def test_not_found(self):
        self.assertEqual(todos.find_people("不存在的人"), [])
        self.assertEqual(todos.find_people(""), [])


if __name__ == "__main__":
    unittest.main()
