"""一句话把一批确认卡都确认了（主人 12-24）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import unittest
from unittest import mock

from odo import choices, confirmall, drain, feishu, policy, send, store, userauth, usermail

_ids = itertools.count(1)


class Fake:
    """假的飞书：主对话、话题里各发了什么，改了、撤了哪条"""

    def __init__(self, chat):
        self.chat, self.main, self.thread, self.recalled, self.edits = chat, [], [], [], []

    def _item(self, msg_type, content, **kw):
        return {"message_id": f"om_ca{next(_ids)}", "chat_id": self.chat, "msg_type": msg_type, "create_time": str(store.now() * 1000),
                "sender": {"sender_type": "app", "id": "cli"}, "body": {"content": content}, **kw}

    def get_message(self, mid):
        said = [c for m, c in self.edits if m == mid] or [i["body"]["content"] for i in self.main if i["message_id"] == mid] or ["{}"]
        return {"message_id": mid, "chat_id": self.chat, "msg_type": "post", "deleted": False, "body": {"content": said[-1]},
                "thread_id": "omt_a" if self.thread else None}

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.main.append(self._item(msg_type, content))
        return dict(self.main[-1])

    def reply_message(self, mid, msg_type, content, uuid=None, in_thread=False):
        self.thread.append({**self._item(msg_type, content, parent_id=mid, root_id=mid, thread_id="omt_a"), "asked": in_thread})
        return dict(self.thread[-1])

    def recall_message(self, mid):
        self.recalled.append(mid)

    def edit_message(self, mid, msg_type, content):
        self.edits.append((mid, content))


class ConfirmAllTest(unittest.TestCase):
    def setUp(self):
        n = next(_ids)
        self.user, self.chat = f"ou_ca{n}", f"oc_ca{n}"
        store.register_chat(self.chat, "test", "p2p", self.user)
        self.fs = Fake(self.chat)
        for p in (mock.patch.object(send, "client", return_value=self.fs), mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                  mock.patch.object(usermail, "_token", return_value="tok"), mock.patch.object(userauth, "scopes_ok", return_value=True),
                  mock.patch.object(choices, "card_result", return_value=True), mock.patch.object(usermail, "_audit"),
                  mock.patch.object(usermail, "_signature", return_value=("", [], "")), mock.patch.object(usermail, "_primary", return_value="a@x.com")):
            p.start()
            self.addCleanup(p.stop)
        store.db().execute("DELETE FROM meta WHERE key LIKE 'confirm_batch:%'")
        store.db().commit()
        self.sent = []
        for p in (mock.patch.object(usermail, "_automation_off"), mock.patch.object(feishu, "_client", mock.MagicMock()),
                  mock.patch.object(usermail, "_call", side_effect=self._post)):
            p.start()
            self.addCleanup(p.stop)

    def note(self, text="邮件都写好啦，在话题里逐封确认"):
        return send.send_message(self.user, "post", send.build_post(text), flow="t", to_type="open_id")["message_id"]

    def card(self, who, **kw):
        return usermail.send(self.user, "她让发的", [who], f"Hi {who}", "hello", once=[f"invite:{who}"], **kw)["card_message_id"]

    def _post(self, method, token, path, body=None, **kw):
        self.sent.append(body["to"][0]["mail_address"])
        return {"message_id": f"m{len(self.sent)}"}

    def says(self, text="都发吧", who=None, after=5, chat=None):
        mid = f"om_said{next(_ids)}"
        store.upsert_message({"message_id": mid, "chat_id": chat or self.chat, "msg_type": "text", "create_time": str((store.now() + after) * 1000),
                              "sender": {"id": who or self.user, "sender_type": "user"}, "body": {"content": '{"text":"%s"}' % text}})
        store.db().commit()
        return mid

    def batch(self, n=3):
        root = self.note()
        return root, [self.card(f"b{i}@x.com", thread=root, total=n) for i in range(n)]

    def test_one_sentence_sends_all_and_root_becomes_the_result(self):
        root, cards = self.batch()
        said = self.says()
        r = confirmall.start(self.user, said, thread=root)
        self.assertEqual((r["status"], r["count"], self.sent), ("started", 3, []))   # 命令只登记
        confirmall.tick()
        self.assertEqual(self.sent, ["b0@x.com", "b1@x.com", "b2@x.com"])
        self.assertIn("3 封都发出去啦", self.fs.edits[-1][1])
        self.assertEqual({choices.get_choice(c)["operator"] for c in cards}, {self.user})
        self.assertIn(said, store.db().execute("SELECT value FROM card_actions WHERE message_id=? AND result='chosen'", (cards[0],)).fetchone()[0])
        self.assertEqual(confirmall.start(self.user, said, thread=root)["confirmed"], 3)   # 同一句再跑只看进度
        confirmall.tick()
        self.assertEqual(len(self.sent), 3)

    def test_cards_made_after_the_sentence_are_not_covered(self):
        """先说「帮我一一发送」、之后才出的卡：内容她还没看过"""
        said = self.says(after=-5)
        root, cards = self.batch()
        r = confirmall.start(self.user, said, thread=root)
        self.assertEqual((r["status"], set(r["kept"])), ("nothing", set(cards)))
        confirmall.tick()
        self.assertEqual(self.sent, [])

    def test_only_her_own_message_in_the_same_chat(self):
        root, cards = self.batch()
        with self.assertRaises(confirmall.ConfirmAllError):
            confirmall.start(self.user, self.says(who="ou_other"), thread=root)
        with self.assertRaises(confirmall.ConfirmAllError):
            confirmall.start(self.user, root, thread=root)          # Odo 自己的话
        with self.assertRaises(confirmall.ConfirmAllError):
            confirmall.start(self.user, "om_none", thread=root)
        self.assertEqual(confirmall.start(self.user, self.says(chat="oc_elsewhere"), cards=cards)["status"], "nothing")

    def test_except_and_already_clicked_are_left_alone(self):
        root, (a, b, c) = self.batch()
        store.db().execute("UPDATE choice_cards SET status='chosen' WHERE message_id=?", (a,))
        store.db().commit()
        r = confirmall.start(self.user, self.says("除了第二封都发"), thread=root, skip=[b])
        self.assertEqual(r["count"], 1)
        confirmall.tick()
        self.assertEqual(self.sent, ["b2@x.com"])
        self.assertEqual(choices.get_choice(b)["status"], "open")

    def test_stop_midway_leaves_the_rest_clickable(self):
        root, cards = self.batch()
        said = self.says()
        confirmall.start(self.user, said, thread=root)
        real = choices.confirm_said

        def once(*a):
            real(*a)
            confirmall.stop(self.user)
        with mock.patch.object(choices, "confirm_said", side_effect=once):
            confirmall.tick()
        self.assertEqual(self.sent, ["b0@x.com"])
        self.assertEqual(confirmall.progress(store.get_meta(confirmall.KEY + said))["left"], cards[1:])

    def test_recalled_sentence_stops_it(self):
        root, _ = self.batch()
        said = self.says()
        confirmall.start(self.user, said, thread=root)
        store.db().execute("UPDATE messages SET deleted=1 WHERE message_id=?", (said,))
        store.db().commit()
        confirmall.tick()
        self.assertEqual(self.sent, [])

    def test_restart_goes_on_with_the_rest_and_never_repeats(self):
        root, _ = self.batch()
        confirmall.start(self.user, self.says(), thread=root)
        with mock.patch.object(drain, "draining", side_effect=[False, True]):
            confirmall.tick()
        self.assertEqual(self.sent, ["b0@x.com"])
        confirmall.tick()
        self.assertEqual(self.sent, ["b0@x.com", "b1@x.com", "b2@x.com"])

    def test_which_cards_can_be_confirmed_by_a_sentence(self):
        def idx(options, flow="x", multi=0):
            import json
            return confirmall.yes_index({"multi": multi, "flow": flow, "options": json.dumps(options)})
        o = lambda label, **k: {"label": label, "value": label, "type": None, **k}
        self.assertEqual(idx([o("确认执行"), o("取消")]), 0)
        self.assertEqual(idx([o("发送"), o("我来改"), o("这封不发")]), 0)
        self.assertIsNone(idx([o("走 UPS"), o("走顺丰")]))                       # 几个方案里选一个
        self.assertIsNone(idx([o("确认删除", type="danger"), o("先不删")]))
        self.assertIsNone(idx([o("确认写入"), o("确认，以后都自动填"), o("先不写")]))
        self.assertIsNone(idx([o("确认删除"), o("取消")], flow="odo.review"))
        self.assertIsNone(idx([o("确认"), o("不")], multi=1))

    def test_policy(self):
        self.assertEqual(policy.tool_of(["confirm-all", "--user", "ou_a"])[1], "business")
        self.assertFalse(policy.person_check(["confirm-all", "--user", "ou_a"], "ou_b")[2])


if __name__ == "__main__":
    unittest.main()
