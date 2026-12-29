"""群里回某人默认 @ 他（send.reply_mention / send_note 的 at）：不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import json
import unittest
from unittest import mock

from odo import send

GROUP, P2P, OID = "oc_rm_group", "oc_rm_p2p", "ou_rm_fan"


class ReplyMentionTest(unittest.TestCase):
    def setUp(self):
        db = send.store.db()
        for t in ("messages", "chats", "users"):
            db.execute(f"DELETE FROM {t}")
        db.commit()
        send.store.register_chat(GROUP, "test", "group")
        send.store.register_chat(P2P, "test", "p2p")
        send.store.upsert_user(OID, name="周木子", en_name="Hong", source="contact")
        send.store.upsert_user("ou_rm_nina", name="张小雨（Nina）")
        for mid, chat, st, sid in (("om_g", GROUP, "user", OID), ("om_p", P2P, "user", OID),
                                   ("om_bot", GROUP, "app", "cli_x"), ("om_c", GROUP, "user", "ou_rm_nina")):
            db.execute("INSERT INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content) "
                       "VALUES(?,?,?,?,?,?,?)", (mid, chat, "text", 0, st, sid, "{}"))
        db.commit()

    def test_group_reply_mentions_and_drops_leading_name(self):
        self.assertEqual(send.reply_mention(GROUP, "om_g", "周木子，这两类标签加好了"), (OID, "这两类标签加好了"))
        self.assertEqual(send.reply_mention(GROUP, "om_g", "Hong: done"), (OID, "done"))
        self.assertEqual(send.reply_mention(GROUP, "om_c", "Nina，好啦"), ("ou_rm_nina", "好啦"))
        self.assertEqual(send.reply_mention(GROUP, "om_g", "周木子这边已经好了"), (OID, "周木子这边已经好了"))

    def test_no_mention_cases(self):
        txt = "好的"
        self.assertEqual(send.reply_mention(P2P, "om_p", txt), (None, txt))          # 私聊
        self.assertEqual(send.reply_mention(GROUP, "om_bot", txt), (None, txt))      # 回的是机器人
        self.assertEqual(send.reply_mention(GROUP, None, txt), (None, txt))          # 没引用
        self.assertEqual(send.reply_mention(GROUP, "om_p", txt), (None, txt))        # 那条不在这个群
        self.assertEqual(send.reply_mention(GROUP, "om_g", "<at id=ou_x></at> 好"), (None, "<at id=ou_x></at> 好"))

    def test_build_post_puts_at_first(self):
        c = send.build_post("这两类加好了\n\n以后自动打", OID)
        self.assertEqual(c["zh_cn"]["content"][0][0]["text"], f'<at user_id="{OID}"></at> 这两类加好了')

    def test_send_note_default_and_opt_out(self):
        with mock.patch.object(send, "send_message", return_value={}) as sm:
            send.send_note(GROUP, "周木子，加好了", "t", reply_to="om_g", mood="")
            kind, content = sm.call_args[0][1], sm.call_args[0][2]
            self.assertEqual(kind, "post")
            # 群里引用了他那条（quote_target），飞书会提醒，不再 @；开头的称呼照样去掉
            self.assertEqual(content["zh_cn"]["content"][0][0]["text"], "加好了")
            send.send_note(GROUP, "周木子，加好了", "t", reply_to="om_g", mood="", at=None)
            self.assertNotIn("<at", json.dumps(sm.call_args[0][2], ensure_ascii=False))
            send.send_note(GROUP, "加好了", "t", reply_to="om_g", mood="", at=OID)   # 点名给了就照 @
            self.assertIn(OID, json.dumps(sm.call_args[0][2], ensure_ascii=False))
            with mock.patch.object(send, "quote_target", return_value=None):   # 引用不了时退回 @
                send.send_note(GROUP, "周木子，加好了", "t", reply_to="om_g", mood="")
                self.assertIn(OID, json.dumps(sm.call_args[0][2], ensure_ascii=False))


class QuoteReplyTest(ReplyMentionTest.__base__):
    """带 --reply-to 的：群里一律引用回复；单聊只在回的不是对方最后一条时引用（主人 12-01）"""
    setUp = ReplyMentionTest.setUp

    def test_quote_target(self):
        self.assertEqual(send.quote_target(GROUP, "om_g"), "om_g")
        self.assertIsNone(send.quote_target(P2P, "om_p"))            # 单聊回的就是最后一条
        self.assertIsNone(send.quote_target(GROUP, "om_p"))          # 那条不在这个会话
        self.assertIsNone(send.quote_target(GROUP, "om_nope"))       # 库里查不到
        self.assertIsNone(send.quote_target(GROUP, None))
        db = send.store.db()
        db.execute("INSERT INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content) "
                   "VALUES('om_p2', ?, 'text', 5, 'user', ?, '{}')", (P2P, OID))
        db.commit()
        self.assertEqual(send.quote_target(P2P, "om_p"), "om_p")     # 他后面又说了别的，回前面那条要引用
        self.assertIsNone(send.quote_target(P2P, "om_p2"))

    def test_send_uses_reply_api_and_falls_back(self):
        class Fake:
            def __init__(self, fail=False):
                self.calls, self.fail = [], fail

            def reply_message(self, mid, msg_type, content, uuid=None):
                self.calls.append(("reply", mid))
                if self.fail:
                    raise send.FeishuError("引用回复", 230011, "message recalled")
                return {"message_id": "om_new", "chat_id": GROUP}

            def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
                self.calls.append(("send", to))
                return {"message_id": "om_new2", "chat_id": to}

        for fail, want in ((False, [("reply", "om_g")]), (True, [("reply", "om_g"), ("send", GROUP)])):
            f = Fake(fail)
            with mock.patch.object(send, "client", return_value=f):
                send._send_message(GROUP, "text", {"text": "好"}, reply_to="om_g")
            self.assertEqual(f.calls, want)
        f = Fake()
        with mock.patch.object(send, "client", return_value=f):
            send._send_message(P2P, "text", {"text": "好"}, reply_to="om_p")
        self.assertEqual(f.calls, [("send", P2P)])


if __name__ == "__main__":
    unittest.main()
