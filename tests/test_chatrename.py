"""改群名命令（chat-rename）：校验参数、改完读回核对。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import chatrename, policy, store  # noqa: E402


class FakeClient:
    def __init__(self):
        self.name = "张三, 李四等8人"
        self.calls = []

    def chat_info(self, chat_id):
        return {"name": self.name}

    def rename_chat(self, chat_id, name):
        self.calls.append((chat_id, name))
        self.name = name
        return {}


class ChatRenameTest(unittest.TestCase):
    def test_rename_reads_back(self):
        fc = FakeClient()
        with mock.patch.object(chatrename, "client", return_value=fc):
            r = chatrename.rename("oc_abc", "  海外社媒管理 ", "test.rename")
        self.assertEqual(fc.calls, [("oc_abc", "海外社媒管理")])
        self.assertEqual((r["old"], r["name"], r["ok"]), ("张三, 李四等8人", "海外社媒管理", True))

    def test_rejects_bad_input(self):
        for cid, name in (("ou_abc", "x"), ("oc_abc", " "), ("oc_abc", "长" * 61)):
            with self.assertRaises(ValueError):
                chatrename.rename(cid, name, "test.rename")

    def test_avatar_uploads_as_avatar_and_reads_back(self):
        fc = mock.Mock()
        fc.chat_info.side_effect = [{"avatar": "https://a/old"}, {"avatar": "https://a/new"}]
        fc.upload_image.return_value = "img_1"
        store.register_chat("oc_abc", "manual", "group")
        with mock.patch.object(chatrename, "client", return_value=fc):
            r = chatrename.set_avatar("oc_abc", "/x.png", "test.avatar")
            with self.assertRaises(ValueError):
                chatrename.set_avatar("ou_abc", "/x.png", "test.avatar")
        fc.upload_image.assert_called_once_with("/x.png", "avatar")
        fc.set_chat_avatar.assert_called_once_with("oc_abc", "img_1")
        self.assertTrue(r["ok"])
        self.assertEqual(store.chat("oc_abc")["avatar"], "https://a/new")
        self.assertEqual(policy.tool_of(["chat-avatar", "oc_abc", "--image", "x"]), ("chat-avatar", "send"))

    def test_tier(self):
        self.assertEqual(policy.tool_of(["chat-rename", "oc_abc", "--name", "x"]), ("chat-rename", "send"))


if __name__ == "__main__":
    unittest.main()
