"""撤回过的话又当新事发一遍：先拦一次、给它看（send.find_recalled_same）；加急过的不撤。

防的是：在办问产品经理改材质、加急，另一轮因为改找物流把那条撤了，一个多小时后又一轮照原话从头问了他一遍。
不发网络请求，飞书客户端用假的。人名、型号、单号都是编的。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import os
import time
import unittest
from unittest import mock

from odo import people, runs, send, store  # noqa: E402

_ids = itertools.count(1)
P2P, PEER = "oc_p2p_pm", "ou_pm"

ASK = ("阿南，越南这票急着月底前送到，物流卡在 BX-1024 的主要材质，麻烦帮忙在系统里按实改到 20 字以内～\n\n"
       "原文是“塑胶,铝合金,PCB,锂电池,钕磁铁6*3mm*4颗”，锂电池和磁铁都要保留")
ASK_AGAIN = ("帮同事问下，BX-1024 在系统里的主要材质能帮忙核对下是谁填的吗？这票急着月底前送到越南，物流限 20 字\n\n"
             "现在写的是“塑胶,铝合金,PCB,锂电池,钕磁铁6*3mm*4颗”，得请原填写人按实际成分改短，辛苦啦")
FOLLOW_UP = "刚才撤回的那条，查下来 BX-1024 的材质还是你这边维护的，麻烦按实改到 20 字以内，取到号我就提醒你改回～"
OTHER = "阿南，另外 BX-2031 的包装尺寸仓库量出来是 22*12*6，跟系统里对不上，能帮忙核下吗？"


class FakeClient:
    def __init__(self):
        self.sent = []
        self.recall_message = mock.Mock()
        self.urgent_app = mock.Mock()

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((to, content))
        return {"message_id": f"om_r{next(_ids)}", "chat_id": P2P}

    def reply_message(self, quote, msg_type, content, uuid=None):
        self.sent.append((quote, content))
        return {"message_id": f"om_r{next(_ids)}", "chat_id": P2P}


class RecalledSameTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        store.register_chat(P2P, "event", "p2p", PEER)
        self.fake = FakeClient()
        patches = [mock.patch.object(send, "client", return_value=self.fake),
                   mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                   mock.patch.dict(os.environ, {"ODO_OWNER": "codex",
                                                "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                   mock.patch.object(people, "profile", return_value=None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def as_run(self, run):
        return mock.patch.object(store, "current_run", return_value=run)

    def urged(self, om):
        store.log_send(message_id=om, chat_id=P2P, receive_id=PEER, receive_id_type="open_id", msg_type="urgent",
                       content=json.dumps({"reason": "急件"}), flow="t.urgent", asks=0)

    def asked_then_recalled(self, urgent=False):
        with self.as_run("r_todo"):
            om = send.send_note(P2P, ASK, "t")["message_id"]
        if urgent:
            with self.as_run("r_todo"):
                self.urged(om)
        with self.as_run("r_reply"):
            send.recall(om, "t", reason="改找物流协调", force=urgent)
        # 一个多小时以后（出了「刚发过」那几道拦截的时间窗）
        store.db().execute("UPDATE sends SET sent_at=sent_at-4500")
        return om

    def test_other_run_resends_recalled_ask_blocked_once(self):
        om = self.asked_then_recalled()
        with self.as_run("r_todo2"):
            with self.assertRaises(send.RecalledSameSend) as e:
                send.send_note(P2P, ASK_AGAIN, "t")
            msg = str(e.exception)
            self.assertIn(om, msg)
            self.assertIn("改找物流协调", msg)
            self.assertIn("刚才撤回的那条", msg)
            self.assertEqual(len(self.fake.sent), 1)
            send.send_note(P2P, FOLLOW_UP, "t")      # 看过了、改成接着撤回那条说：放行
        self.assertEqual(len(self.fake.sent), 2)

    def test_open_id_target_also_blocked(self):
        self.asked_then_recalled()
        with self.as_run("r_todo2"), self.assertRaises(send.RecalledSameSend):
            send.send_note(PEER, ASK_AGAIN, "t", to_type="open_id")

    def test_mentions_urgent(self):
        self.asked_then_recalled(urgent=True)
        with self.as_run("r_todo2"), self.assertRaises(send.RecalledSameSend) as e:
            send.send_note(P2P, ASK_AGAIN, "t")
        self.assertIn("加急", str(e.exception))

    def test_same_run_or_other_matter_not_blocked(self):
        with self.as_run("r_todo"):
            om = send.send_note(P2P, ASK, "t")["message_id"]
            send.recall(om, "t")
            store.db().execute("UPDATE sends SET sent_at=sent_at-4500")
            send.send_note(P2P, ASK_AGAIN, "t")      # 自己撤、自己改了重发：不拦
        with self.as_run("r_other"):
            send.send_note(P2P, OTHER, "t")          # 另一件事：不拦
        self.assertEqual(len(self.fake.sent), 3)

    def test_old_recall_or_owner_not_blocked(self):
        self.asked_then_recalled()
        store.db().execute("UPDATE sends SET sent_at=sent_at-2*86400")
        with self.as_run("r_todo2"):
            send.send_note(P2P, ASK_AGAIN, "t")
        store.register_chat("oc_owner", "event", "p2p", "ou_owner")
        with self.as_run("r_a"):
            om = send.send_note("oc_owner", ASK, "t")["message_id"]
        with self.as_run("r_b"):
            send.recall(om, "t")
        store.db().execute("UPDATE sends SET sent_at=sent_at-4500 WHERE chat_id='oc_owner' OR receive_id='oc_owner'")
        with self.as_run("r_c"):
            send.send_note("oc_owner", ASK_AGAIN, "t")
        self.assertEqual(len(self.fake.sent), 4)

    def test_run_cannot_recall_urgent_message(self):
        with self.as_run("r_todo"):
            om = send.send_note(P2P, ASK, "t")["message_id"]
            self.urged(om)
        with self.as_run("r_reply"):
            with self.assertRaises(send.RecallHeld) as e:
                send.recall(om, "t")
            self.assertIn("edit-note", str(e.exception))
            self.assertEqual(self.fake.recall_message.call_count, 0)
            send.recall(om, "t", force=True)          # 发错人、内容错：--force 照撤
        self.assertEqual(self.fake.recall_message.call_count, 1)

    def test_manual_recall_of_urgent_message_allowed(self):
        with self.as_run("r_todo"):
            om = send.send_note(P2P, ASK, "t")["message_id"]
            self.urged(om)
        with self.as_run(None):
            send.recall(om, "t")
        self.assertEqual(self.fake.recall_message.call_count, 1)


if __name__ == "__main__":
    unittest.main()
