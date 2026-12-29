"""建群命令（chat-create）：只拉点名的人、参数校验、读回成员核对。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import chatcreate, policy, store  # noqa: E402


class FakeClient:
    def __init__(self, drop=()):
        self.calls, self.drop = [], drop

    def create_chat(self, name, open_ids, uuid):
        self.calls.append((name, open_ids, uuid))
        return {"chat_id": "oc_new"}

    def chat_members(self, chat_id):
        return [{"member_id": m, "name": m[3:]} for m in self.calls[-1][1] if m not in self.drop]


class ChatCreateTest(unittest.TestCase):
    def make(self, fc, name="周会", members=("ou_a", "ou_b")):
        with mock.patch.object(chatcreate, "client", return_value=fc):
            return chatcreate.create(name, list(members), "test.create")

    def test_only_named_members(self):
        fc = FakeClient()
        r = self.make(fc, " 周会 ", ("ou_a", "ou_b", "ou_a"))
        self.assertEqual(fc.calls[0][:2], ("周会", ["ou_a", "ou_b"]))
        self.assertEqual((r["chat_id"], r["ok"], r["members"]), ("oc_new", True, {"ou_a": "a", "ou_b": "b"}))
        self.assertEqual(store.chat("oc_new")["name"], "周会")

    def test_rerun_same_uuid(self):
        fc = FakeClient()
        self.make(fc), self.make(fc, members=("ou_b", "ou_a"))
        self.assertEqual(fc.calls[0][2], fc.calls[1][2])

    def test_missing_member_reported(self):
        r = self.make(FakeClient(drop=("ou_b",)))
        self.assertEqual((r["ok"], r["missing"]), (False, ["ou_b"]))

    def test_rejects_bad_input(self):
        for name, members in (("", ("ou_a", "ou_b")), ("长" * 61, ("ou_a", "ou_b")), ("x", ("ou_a", "ou_a")), ("x", ("ou_a", "张三"))):
            with self.assertRaises(ValueError):
                self.make(FakeClient(), name, members)

    def test_tier(self):
        self.assertEqual(policy.tool_of(["chat-create", "--name", "x"]), ("chat-create", "send"))


if __name__ == "__main__":
    unittest.main()
