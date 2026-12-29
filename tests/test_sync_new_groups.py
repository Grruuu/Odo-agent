import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from odo import store, sync


class NewGroupsTextTest(unittest.TestCase):
    def test_link_not_raw_id(self):
        store.upsert_user("ou_owner_x", "王小明")
        t = sync.new_groups_text([{"chat_id": "oc_abc123", "name": "供应商-测试群", "owner_id": "ou_owner_x"}])
        self.assertIn("[供应商-测试群](https://applink.feishu.cn/client/chat/open?openChatId=oc_abc123)", t)
        self.assertIn("群主 王小明", t)
        self.assertNotIn("」oc_", t)
        self.assertTrue(t.startswith("Odo 被拉进了新群"))

    def test_many_groups_count(self):
        t = sync.new_groups_text([{"chat_id": "oc_1", "name": "甲"}, {"chat_id": "oc_2"}])
        self.assertTrue(t.startswith("Odo 被拉进了 2 个新群"))
        self.assertIn("[没名字的群]", t)


class MirrorSilentTest(unittest.TestCase):
    def test_mirror_does_not_tell(self):
        from unittest import mock
        sent = []
        with mock.patch.object(sync, "RESPOND", False), \
                mock.patch.dict("os.environ", {"FEISHU_OWNER_CHAT_ID": "oc_owner"}), \
                mock.patch("odo.send.send_note", lambda *a, **k: sent.append(a)):
            sync.tell_new_groups([{"chat_id": "oc_mirror_new", "name": "新群"}])
        self.assertEqual(sent, [])
        self.assertNotIn("oc_mirror_new", store.get_meta("unlisted_groups_told") or [])


if __name__ == "__main__":
    unittest.main()
