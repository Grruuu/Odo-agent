"""发到一半断了：先记后发、去飞书核对补记（sendattempts.py）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import unittest
from unittest import mock

from odo import feishu, send, sendattempts, store

TEXT = "阿澄 的三款已经提审啦，不用等凌晨了。申请单 BX-1024 正在审核，寄出后我把快递单号发你"
REWORDED = "阿澄 的三款已经提审啦，不用等到凌晨。申请单 BX-1024 正在审核，寄出后把快递单号发你～"
_ids = itertools.count(1)


class Killed(BaseException):
    """进程被杀：连 except Exception 都不会跑"""


class FakeFeishu:
    """按飞书真实读回的样子：post 拆成几段 text，原文在 content_v2"""
    def __init__(self, chat):
        self.chat, self.items, self.err, self.after, self.lists = chat, [], None, None, 0

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        if self.err:
            raise self.err
        md = json.loads(content)["zh_cn"]["content"][0][0]["text"]
        body = {"title": "", "content": [[{"tag": "text", "text": md[:7]}, {"tag": "text", "text": md[7:]}]],
                "content_v2": [[{"tag": "md", "text": md}]]}
        item = {"message_id": f"om_a{next(_ids)}", "chat_id": self.chat, "msg_type": msg_type, "deleted": False, "uuid": uuid,
                "create_time": str(store.now() * 1000), "sender": {"sender_type": "app", "id": "cli"},
                "body": {"content": json.dumps(body, ensure_ascii=False)}}
        self.items.append(item)
        if self.after:
            raise self.after
        return {"message_id": item["message_id"], "chat_id": self.chat}

    def iter_messages(self, chat, start=None):
        self.lists += 1
        return iter(self.items)

    def recall_message(self, mid):
        for i in self.items:
            if i["message_id"] == mid:
                i["deleted"] = True


class AttemptTest(unittest.TestCase):
    def setUp(self):
        self.chat = f"oc_att{next(_ids)}"
        store.register_chat(self.chat, "test")
        store.db().execute("DELETE FROM send_attempts")
        self.fs = FakeFeishu(self.chat)
        for p in (mock.patch.object(send, "client", return_value=self.fs),
                  mock.patch("odo.reactions.after_send", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def open_attempts(self):
        return store.db().execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0]

    def cut(self, exc=None):
        self.fs.after = exc or Killed()
        with self.assertRaises(type(self.fs.after)):
            send.send_note(self.chat, TEXT, "crm.sample_ship")
        self.fs.after = None

    def recorded(self):
        return store.db().execute("SELECT * FROM sends WHERE chat_id=? AND error IS NULL", (self.chat,)).fetchall()

    def test_normal_send_leaves_nothing(self):
        send.send_note(self.chat, TEXT, "t")
        self.assertEqual((self.open_attempts(), self.fs.lists), (0, 0))

    def test_killed_then_same_text(self):
        self.cut()
        d = send.send_note(self.chat, TEXT, "crm.sample_ship")
        self.assertEqual(len(self.fs.items), 1)
        self.assertEqual(d["message_id"], self.fs.items[0]["message_id"])
        row, = self.recorded()
        self.assertEqual((row["flow"], row["message_id"]), ("crm.sample_ship", d["message_id"]))
        self.assertEqual(self.open_attempts(), 0)

    def test_killed_then_reworded_is_blocked(self):
        self.cut()
        with self.assertRaises(send.RepeatSend):
            send.send_note(self.chat, REWORDED, "crm.sample_ship")
        self.assertEqual((len(self.fs.items), len(self.recorded())), (1, 1))

    def test_timeout_after_landing(self):
        self.cut(ConnectionError("read timed out"))
        send.send_note(self.chat, TEXT, "t")
        self.assertEqual(len(self.fs.items), 1)

    def test_internal_error_after_landing(self):
        """飞书回 code=2200 internal error，其实已经送到，原样重发成了两条"""
        for code in (2200, 230049):
            with self.subTest(code=code):
                self.fs.items.clear()
                store.db().execute("DELETE FROM sends WHERE chat_id=?", (self.chat,))
                self.cut(feishu.FeishuError("发送消息", code, "internal error"))
                d = send.send_note(self.chat, TEXT, "t")
                self.assertEqual([i["message_id"] for i in self.fs.items], [d["message_id"]])
                self.assertEqual((len(self.recorded()), self.open_attempts()), (1, 0))

    def test_quoted_reply_unsure_is_not_sent_again_as_new(self):
        """引用回复报内部错误时可能已经到了，不能当场再补发一条新消息；明确被拒（原消息撤回了）才退回发新消息"""
        def reply(quote, msg_type, content, uuid=None):
            self.fs.send_message(self.chat, msg_type, content, uuid=uuid)
            raise feishu.FeishuError("引用回复", 2200, "internal error")
        self.fs.reply_message = reply
        with mock.patch.object(send, "quote_target", return_value="om_q"):
            with self.assertRaises(feishu.FeishuError):
                send.send_note(self.chat, TEXT, "t")
            self.assertEqual((len(self.fs.items), self.open_attempts()), (1, 1))
            self.fs.items.clear()
            store.db().execute("DELETE FROM send_attempts")
            self.fs.reply_message = mock.Mock(side_effect=feishu.FeishuError("引用回复", 230011, "withdrawn"))
            send.send_note(self.chat, TEXT, "t")
            self.assertEqual(len(self.fs.items), 1)

    def test_not_landed_is_sent(self):
        self.fs.err = ConnectionError("x")
        with self.assertRaises(ConnectionError):
            send.send_note(self.chat, TEXT, "t")
        self.fs.err = None
        send.send_note(self.chat, TEXT, "t")
        self.assertEqual(len(self.fs.items), 1)

    def test_feishu_refused_is_closed(self):
        self.fs.err = feishu.FeishuError("发送消息", 230002, "不在群里")
        with self.assertRaises(feishu.FeishuError):
            send.send_note(self.chat, TEXT, "t")
        self.assertEqual(self.open_attempts(), 0)

    def test_other_news_goes_through_and_lookup_failure_does_not_block(self):
        self.cut()
        with mock.patch.object(self.fs, "iter_messages", side_effect=RuntimeError):
            send.send_note(self.chat, "阿澄的申请单 BX-1025 已经取到号了，运单 EX-7731", "t")
        self.assertEqual(len(self.fs.items), 2)
        self.assertEqual(self.open_attempts(), 1)

    def test_recover_on_start(self):
        self.cut()
        sendattempts.recover()
        self.assertEqual((len(self.recorded()), self.open_attempts()), (1, 0))

    def test_resend_after_recalling_unrecorded_gets_new_uuid(self):
        """没记账那条被撤了，再发不能被飞书当成撤掉的那条"""
        self.cut()
        it = self.fs.items[0]
        store.upsert_message(it)
        send.recall(it["message_id"], "t")
        send.send_note(self.chat, TEXT, "t")
        self.assertEqual(len(self.fs.items), 2)
        self.assertNotEqual(self.fs.items[0]["uuid"], self.fs.items[1]["uuid"])


if __name__ == "__main__":
    unittest.main()
