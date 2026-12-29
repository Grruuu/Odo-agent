"""只回在指定话题里：回不进去就不发，绝不改发到群里。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import contextlib
import io
import itertools
import json
import unittest
from unittest import mock

from odo import __main__ as cli
from odo import feishu, later, review, send, store

_ids = itertools.count(1)
TEXT = "我是 Odo，遇到飞书里要查要办的事就可以找我"


class FakeFeishu:
    def __init__(self, chat, root, thread="omt_1"):
        self.chat, self.root, self.thread = chat, root, thread
        self.sent, self.replies, self.thread_items = [], [], []
        self.err = None            # 回复接口报的错
        self.after = None          # 已经送到、再报错
        self.lands = "same"        # 回复落在哪个话题
        self.root_deleted = False

    def get_message(self, mid):
        if mid == self.root:
            return {"message_id": mid, "chat_id": self.chat, "deleted": self.root_deleted, "thread_id": self.thread}
        return next((i for i in self.thread_items if i["message_id"] == mid), {})

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(content)
        return {"message_id": f"om_new{next(_ids)}", "chat_id": self.chat}

    def reply_message(self, mid, msg_type, content, uuid=None, in_thread=False):
        self.replies.append({"to": mid, "in_thread": in_thread, "content": content})
        if self.err:
            raise self.err
        t = (self.thread or "omt_new") if self.lands == "same" else self.lands
        item = {"message_id": f"om_th{next(_ids)}", "chat_id": self.chat, "msg_type": msg_type, "deleted": False,
                "create_time": str(store.now() * 1000), "sender": {"sender_type": "app", "id": "cli"},
                "parent_id": mid, "root_id": mid, "thread_id": t, "body": {"content": content}}
        self.thread_items.insert(0, item)
        if self.after:
            raise self.after
        return dict(item)

    def iter_messages(self, chat, start=None):
        return iter([])            # 按会话列不返回话题里的回复

    def iter_thread(self, thread):
        return iter(self.thread_items)


class InThreadTest(unittest.TestCase):
    def setUp(self):
        n = next(_ids)
        self.chat, self.root = f"oc_thr{n}", f"om_root{n}"
        store.register_chat(self.chat, "test", "group")
        store.upsert_message({"message_id": self.root, "chat_id": self.chat, "msg_type": "text", "create_time": str(store.now() * 1000),
                              "sender": {"id": "ou_bot", "sender_type": "bot"}, "body": {"content": '{"text":"大家打个招呼"}'}})
        store.db().execute("DELETE FROM send_attempts")
        self.fs = FakeFeishu(self.chat, self.root)
        for p in (mock.patch.object(send, "client", return_value=self.fs),
                  mock.patch("odo.reactions.after_send", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def note(self, **kw):
        return send.send_note(self.chat, TEXT, "t", **{"reply_to": self.root, "in_thread": True, **kw})

    def refused(self, **kw):
        with self.assertRaises(send.ThreadSend) as e:
            self.note(**kw)
        self.assertEqual(self.fs.sent, [])
        return str(e.exception)

    def test_goes_into_the_thread_without_at(self):
        d = self.note()
        self.assertEqual((d["thread_id"], d.get("thread_warning")), ("omt_1", None))
        self.assertEqual([(r["to"], r["in_thread"]) for r in self.fs.replies], [(self.root, True)])
        self.assertNotIn('"tag": "at"', self.fs.replies[0]["content"])
        self.assertEqual(self.fs.sent, [])

    def test_opens_a_thread_when_there_is_none(self):
        self.fs.thread = None
        d = self.note()
        self.assertEqual((d["thread_id"], d.get("thread_warning")), ("omt_new", None))

    def test_feishu_refusal_is_not_sent_to_the_group(self):
        for code in (230071, 230011):
            with self.subTest(code=code):
                self.fs.err = feishu.FeishuError("引用回复", code, "no")
                self.assertIn("也没有改发到群里", self.refused())
                self.assertEqual(store.db().execute("SELECT COUNT(*) FROM send_attempts").fetchone()[0], 0)

    def test_bad_target_is_refused_before_calling_feishu(self):
        self.refused(reply_to=None)
        self.refused(reply_to="om_nowhere")
        store.db().execute("UPDATE messages SET deleted=1 WHERE message_id=?", (self.root,))
        self.refused()
        self.assertEqual(self.fs.replies, [])

    def test_message_from_another_chat_is_refused(self):
        other = f"oc_other{next(_ids)}"
        store.register_chat(other, "test", "group")
        with self.assertRaises(send.ThreadSend):
            send.send_note(other, TEXT, "t", reply_to=self.root, in_thread=True)
        self.assertEqual(self.fs.replies, [])

    def test_p2p_works_too(self):
        """单聊也能开话题（实测过）"""
        store.db().execute("UPDATE chats SET chat_mode='p2p' WHERE chat_id=?", (self.chat,))
        self.assertEqual(self.note()["thread_id"], "omt_1")

    def test_recalled_on_feishu_but_not_in_db_yet(self):
        self.fs.root_deleted = True
        self.refused()
        self.assertEqual(self.fs.replies, [])

    def test_wrong_place_is_reported_not_resent(self):
        for lands in (None, "omt_other"):
            with self.subTest(lands=lands):
                store.db().execute("DELETE FROM sends WHERE chat_id=?", (self.chat,))
                self.fs.lands, self.fs.replies = lands, []
                self.assertIn("别重发", self.note()["thread_warning"])
                self.assertEqual((len(self.fs.replies), self.fs.sent), (1, []))

    def test_unsure_send_is_found_in_the_thread(self):
        """报内部错误但已经送到：按会话列看不到话题里的，去话题里找，别再发一条"""
        self.fs.after = feishu.FeishuError("引用回复", 2200, "internal error")
        with self.assertRaises(feishu.FeishuError):
            self.note()
        self.fs.after = None
        d = self.note()
        self.assertEqual((len(self.fs.replies), self.fs.sent), (1, []))
        self.assertEqual((d["message_id"], d["thread_id"]), (self.fs.thread_items[0]["message_id"], "omt_1"))

    def test_plain_reply_is_unchanged(self):
        self.fs.err = feishu.FeishuError("引用回复", 230011, "withdrawn")
        d = send.send_note(self.chat, TEXT, "t", reply_to=self.root)
        self.assertEqual((self.fs.replies[0]["in_thread"], len(self.fs.sent)), (False, 1))
        self.assertNotIn("thread_warning", d)

    def test_queue_and_review_keep_the_flags(self):
        self.assertTrue({"in_thread", "no_at"} <= set(review._PARAMS))
        rid = later.queue("send-note", self.chat, {"reply_to": self.root, "text": TEXT, "in_thread": True, "no_at": True}, store.now())
        argv = later._argv(store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone())
        self.assertIn("--in-thread", argv)
        self.assertIn("--no-at", argv)
        rid = later.queue("send-note", self.chat, {"text": TEXT, "in_thread": False}, store.now())
        argv = later._argv(store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (rid,)).fetchone())
        self.assertNotIn("--in-thread", argv)

    def test_request_body(self):
        c = feishu.Client.__new__(feishu.Client)
        with mock.patch.object(c, "request", return_value={}, create=True) as r:
            c.reply_message("om_x", "text", "{}", in_thread=True)
            c.reply_message("om_x", "text", "{}")
        self.assertEqual([k.kwargs["json"].get("reply_in_thread") for k in r.call_args_list], [True, None])

    def run_cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        argv = ["odo", "send-note", "--to", self.chat, "--flow", "t", "--text", TEXT, "--in-thread", "--style-ok", *extra]
        with mock.patch.dict(_os.environ, {"ODO_LOCAL": "1", "ODO_OWNER": "codex", "ODO_DEFERRED": "1"}), \
                mock.patch("sys.argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                cli.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_cli(self):
        from odo import devreq
        devreq._db()   # 发之前会查这个会话有没有欠的开发卡
        code, _, err = self.run_cli()
        self.assertEqual((code, self.fs.replies), (5, []), err)
        self.assertIn("--reply-to", err)
        code, out, err = self.run_cli("--reply-to", self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["thread_id"], "omt_1")


if __name__ == "__main__":
    unittest.main()
