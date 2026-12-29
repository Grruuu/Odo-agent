"""一件事只归一个会话回（send.py「一件事只归一个会话回」、reactions.start 认领）：不发网络请求，飞书客户端用假的。

防的是：同一段对话分成两个会话、都在盯同一个人，前后脚各回了一遍（措辞不同，相似度拦不住）。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import os
import unittest
from unittest import mock

from odo import reactions, send, store

_ids = itertools.count(1)
A, B = "local_aaaa", "local_bbbb"
REPLY_A = "撤回的那条是重复发的通知，内容和上一条一样，不用管～进度：电池单 EX-7731 还在老周那儿审批。"
REPLY_B = "撤回的那条和 12:02 那条是同一件事，重复发了，就撤了一条。电池单 EX-7731 还在等审批，我刚催了她一句。"


class FakeClient:
    app_id = "cli_test"

    def __init__(self, chat_id):
        self.chat_id, self.sent = chat_id, []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(content)
        return {"message_id": f"om_c{next(_ids)}", "chat_id": self.chat_id}

    def add_reaction(self, message_id, emoji):
        return f"r{next(_ids)}"

    def remove_reaction(self, message_id, rid):
        return None


def as_owner(name):
    return mock.patch.dict(os.environ, {"ODO_OWNER": name} if name else {}, clear=False)


class ReplyClaimTest(unittest.TestCase):
    def setUp(self):
        self.chat = f"oc_claim{next(_ids)}"
        self.fake = FakeClient(self.chat)
        for p in (mock.patch.object(send, "client", return_value=self.fake),
                  mock.patch.object(reactions, "client", return_value=self.fake),
                  mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        for k in ("ODO_OWNER", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(k, None)
        send.guard_repeats(True)
        send.guard_claude(False)  # 这里测的是会话之间互相拦，用的是 Claude 样式的会话 ID；Claude 不直接发同事另有 test_handoff
        self.addCleanup(send.guard_repeats, False)
        self.user_msg = self.user_says("咋还撤回了，啥进度了")

    def user_says(self, text):
        mid = f"om_u{next(_ids)}"
        store.upsert_message({"message_id": mid, "chat_id": self.chat, "msg_type": "text", "create_time": str(store.now() * 1000),
                              "sender": {"sender_type": "user", "id": "ou_amy"}, "body": {"content": '{"text": "%s"}' % text}})
        return mid

    def test_second_session_reply_is_blocked(self):
        with as_owner(A):
            send.send_note(self.chat, REPLY_A, "t", reply_to=self.user_msg, mood="")
        with as_owner(B), self.assertRaises(send.TakenSend) as e:
            send.send_note(self.chat, REPLY_B, "t", mood="")
        self.assertIn(A, str(e.exception))
        self.assertIn("--repeat", str(e.exception))
        self.assertEqual(len(self.fake.sent), 1)
        row = store.db().execute("SELECT error FROM sends WHERE error LIKE 'taken:%' ORDER BY id DESC").fetchone()
        self.assertTrue(row["error"].startswith(f"taken: {A}"))

    def test_same_session_can_send_several(self):
        with as_owner(A):
            send.send_note(self.chat, REPLY_A, "t", mood="")
            send.send_note(self.chat, "西班牙 James Trew 那单还要等 IT 加英文字段，没给时间，我每天会再问一次。", "t", mood="")
        self.assertEqual(len(self.fake.sent), 2)

    def test_new_user_message_reopens(self):
        with as_owner(A):
            send.send_note(self.chat, REPLY_A, "t", mood="")
        self.user_says("那你帮我给 阿宁 发一下电池试试可以不？")
        store.db().execute("UPDATE messages SET create_time=create_time+1000 WHERE chat_id=? AND sender_type='user' "
                           "AND message_id=(SELECT message_id FROM messages WHERE chat_id=? AND sender_type='user' "
                           "ORDER BY rowid DESC LIMIT 1)", (self.chat, self.chat))
        with as_owner(B):
            send.send_note(self.chat, REPLY_B, "t", mood="")
        self.assertEqual(len(self.fake.sent), 2)

    def test_unknown_owner_and_backend_not_counted(self):
        send.send_note(self.chat, REPLY_A, "t", mood="")          # 分不清是谁（终端手动 / 后端）
        with as_owner(B):
            send.send_note(self.chat, REPLY_B, "t", mood="")
        with as_owner(None):
            send.send_note(self.chat, "另外一件事：小唐的借用单 EX-7739 也提审了，在等审批。", "t2", mood="")
        self.assertEqual(len(self.fake.sent), 3)

    def test_recalled_reply_or_repeat_flag_goes_through(self):
        with as_owner(A):
            d = send.send_note(self.chat, REPLY_A, "t", mood="")
        store.mark_recalled(d["message_id"])
        with as_owner(B):
            send.send_note(self.chat, REPLY_B, "t", mood="")       # A 那条已撤回
        with as_owner(A):
            send.guard_repeats(False)                               # --repeat
            send.send_note(self.chat, "补一句：审批人是老周。", "t", mood="")
        self.assertEqual(len(self.fake.sent), 3)

    def test_typing_claims_the_message(self):
        with as_owner(A):
            self.assertTrue(reactions.start(self.user_msg, chat_id=self.chat))
        with as_owner(B):
            with self.assertRaises(reactions.Claimed):
                reactions.start(self.user_msg, chat_id=self.chat)
            with self.assertRaises(send.TakenSend) as e:
                send.send_note(self.chat, REPLY_B, "t", mood="")
            self.assertIn("Typing", str(e.exception))
        with as_owner(A):
            self.assertIsNone(reactions.start(self.user_msg, chat_id=self.chat))   # 自己再挂：照旧返回 None
            send.send_note(self.chat, REPLY_A, "t", reply_to=self.user_msg, mood="")
        self.assertEqual(len(self.fake.sent), 1)


if __name__ == "__main__":
    unittest.main()
