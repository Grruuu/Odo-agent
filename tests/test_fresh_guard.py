"""这一轮开跑后对方又说了话：发之前先拦一次、给它看（send.find_fresh，主人 12-03）。

对方先说一句，一分钟后又补了关键信息；为第一条开的那轮只照第一条回，下一轮才补上，
另一位同事一件事收到两段。不发网络请求，飞书客户端用假的。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import os
import time
import unittest
from unittest import mock

from odo import pending, people, runs, send, store  # noqa: E402

_ids = itertools.count(1)


def put(mid, cid, text, t, sender="user", sid="ou_zhou"):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}})


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((to, content))
        return {"message_id": f"om_f{next(_ids)}", "chat_id": to}


class FreshGuardTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "message_edits", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.now = int(time.time())
        self.zhou, self.he = "oc_zhou", "oc_he"
        store.register_chat(self.zhou, "event", "p2p", "ou_zhou")
        store.register_chat(self.he, "event", "p2p", "ou_he")
        put("om_v1", self.zhou, "这样没有办法预估计费重", self.now - 120)
        self.run = f"r_fresh_{next(_ids)}"
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, status) VALUES(?,?,?,?, 'running')",
                          (self.run, self.zhou, "om_v1", self.now - 60))
        runs.db().commit()
        self.fake = FakeClient()
        patches = [mock.patch.object(send, "client", return_value=self.fake),
                   mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                   mock.patch.dict(os.environ, {"ODO_RUN": self.run, "ODO_OWNER": "codex",
                                                "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                   mock.patch.object(people, "profile", return_value={"open_id": "ou_zhou", "name": "老周", "tier": "pinned",
                                                                      "route": "crm", "function": "物流"})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def test_nothing_new_goes_through(self):
        send.send_note(self.zhou, "明白啦，等仓库量好再算～", "t")
        self.assertEqual(len(self.fake.sent), 1)

    def test_new_message_blocks_once_then_counts_as_answered(self):
        put("om_v2", self.zhou, "如果是4KG的计费重，UPS，616RMB", self.now - 30)
        self.assertTrue([p for p in pending.pending(now=self.now + 60) if p["chat_id"] == self.zhou], "没发之前 om_v2 在待回")
        # 第一次：给小禾的话也拦（参考价该一起带给她）
        with self.assertRaises(send.FreshSend) as e:
            send.send_note(self.he, "他得有整箱毛重才能算，可以找陈姐称一下吗？", "t")
        self.assertIn("616RMB", str(e.exception))
        self.assertIn("om_v2", str(e.exception))
        self.assertEqual(self.fake.sent, [])
        err = store.db().execute("SELECT error FROM sends WHERE error LIKE 'fresh:%'").fetchone()
        self.assertEqual(err["error"], "fresh: om_v2")
        # 看过了：重写后再发放行，发给老周的也不再拦
        send.send_note(self.he, "这票 UPS 参考价：4 公斤 616 元、5 公斤 731 元，实际要装箱称了才准", "t")
        send.send_note(self.zhou, "两档参考价收到啦，等量好再请你核一下～", "t")
        self.assertEqual(len(self.fake.sent), 2)
        # 待回不再为 om_v2 另开一轮
        self.assertEqual([p for p in pending.pending(now=self.now + 60) if p["chat_id"] == self.zhou], [])

    def test_resend_run_not_blocked_by_messages_already_shown(self):
        """被拦后补发那轮接的是同一条消息，前一轮已经看过的新消息不该再拦一次"""
        put("om_v2", self.zhou, "如果是4KG的计费重，UPS，616RMB", self.now - 30)
        with self.assertRaises(send.FreshSend):
            send.send_note(self.zhou, "等仓库量好再算～", "t")
        resend = f"r_fresh_{next(_ids)}"
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, status, trigger) VALUES(?,?,?,?, 'running', 'resend_blocked')",
                          (resend, self.zhou, "om_v1", self.now - 5))
        runs.db().commit()
        with mock.patch.dict(os.environ, {"ODO_RUN": resend}):
            send.send_note(self.zhou, "参考价收到啦，等量好再请你核一下～", "t")
            self.assertEqual(len(self.fake.sent), 1)
            put("om_v3", self.zhou, "对了是两箱", self.now - 1)
            with self.assertRaises(send.FreshSend) as e:
                send.send_note(self.zhou, "好～", "t")
            self.assertIn("om_v3", str(e.exception))
            self.assertNotIn("om_v2", str(e.exception))

    def test_owner_and_other_runs_not_blocked(self):
        put("om_v2", self.zhou, "如果是4KG的计费重，UPS，616RMB", self.now - 30)
        send.send_note("oc_owner", "测试", "t")  # 给主人本人报事不拦
        self.assertEqual(len(self.fake.sent), 1)
        with mock.patch.dict(os.environ, {"ODO_RUN": ""}):
            send.send_note(self.zhou, "手动发的不管", "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_unsent_lists_blocked_until_something_goes_out(self):
        # 拦下后这一轮没再发就收工，codexreply 靠 runs.unsent 发现、续对话补发
        put("om_v2", self.zhou, "如果是4KG的计费重，UPS，616RMB", self.now - 30)
        with self.assertRaises(send.FreshSend):
            send.send_note(self.zhou, "旧款首批报了 1,080 台，实分 720 台", "t")
        left = runs.unsent(self.zhou, self.now - 60)
        self.assertEqual(len(left), 1)
        self.assertIn("720", left[0]["content"])
        self.assertEqual(runs.unsent(self.he, self.now - 60), [], "别的对话不算")
        send.send_note(self.zhou, "参考价收到啦；旧款首批 1,080 台，实分 720 台", "t")
        self.assertEqual(runs.unsent(self.zhou, self.now - 60), [], "拦下之后发出去过，算接住了")

    def test_unsent_counts_blocked_send_to_someone_else(self):
        """替他去问别人的那条被他新来的话拦下；补发不能只看他自己的私聊，不然别人一直没被问"""
        put("om_v2", self.zhou, "TreeRoot Pro 承重是不是也改了", self.now - 30)
        with self.assertRaises(send.FreshSend):
            send.send_note(self.he, "灰款新品仓那批能给北美留多少套呀？", "t")
        send.send_note(self.zhou, "承重我去核一下", "t")
        left = runs.unsent(self.zhou, self.now - 60)
        self.assertEqual([x["target"] for x in left], [self.he], "给他回过话，替他问别人的那条还没发")
        send.send_note(self.he, "灰款新品仓那批能给北美留多少套呀？", "t")
        self.assertEqual(runs.unsent(self.zhou, self.now - 60), [])

    def _edit(self, mid, text, t, updated=True):
        return {"message_id": mid, "chat_id": self.zhou, "msg_type": "text", "create_time": (self.now - 120) * 1000,
                "update_time": t * 1000, "updated": updated, "sender": {"id": "ou_zhou", "sender_type": "user"},
                "body": {"content": json.dumps({"text": text})}}

    def test_edit_during_run_blocks_once(self):
        """开跑后对方把原消息改成了另一个问题，不能照旧内容回"""
        self.fake.get_message = lambda mid: self._edit("om_v1", "为什么跟系统导出来的不一致", self.now - 30)
        with self.assertRaises(send.FreshSend) as e:
            send.send_note(self.zhou, "贴标那句不用回啦", "t")
        self.assertIn("现在「为什么跟系统导出来的不一致」", str(e.exception))
        self.assertIn("原来「这样没有办法预估计费重」", str(e.exception))
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(len(runs.unsent(self.zhou, self.now - 60)), 1, "拦下没再发的，收尾时能补发")
        send.send_note(self.zhou, "标签号没按箱内商品配，所以两边对不上", "t")
        self.assertEqual(len(self.fake.sent), 1)
        # 又改一次，再拦一次
        self.fake.get_message = lambda mid: self._edit("om_v1", "这票现在按哪张贴", self.now - 5)
        with self.assertRaises(send.FreshSend):
            send.send_note(self.zhou, "系统会先核对箱号", "t")

    def test_edit_seen_before_run_or_only_punctuation_goes_through(self):
        store.upsert_message(self._edit("om_v1", "改过的内容", self.now - 100))
        store.db().execute("UPDATE message_edits SET saved_at=?", (self.now - 90,))
        send.send_note(self.zhou, "开跑前就看到的改动不拦", "t")
        self.fake.get_message = lambda mid: self._edit("om_v1", "改过的内容。", self.now - 10)
        send.send_note(self.zhou, "只加了标点也不拦", "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_updated_flag_without_change_and_fetch_failure_go_through(self):
        # 带链接、带 @ 的消息飞书也标「已编辑」，内容没变不拦
        self.fake.get_message = lambda mid: self._edit("om_v1", "这样没有办法预估计费重", self.now - 10)
        send.send_note(self.zhou, "等仓库量好再算", "t")

        def boom(mid):
            raise RuntimeError("网络断了")
        self.fake.get_message = boom
        send.send_note(self.zhou, "K12 今天发出", "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_group_run_not_blocked(self):
        store.register_chat("oc_grp", "event", "group", None)
        put("om_g1", "oc_grp", "@Odo 查一下", self.now - 120)
        put("om_g2", "oc_grp", "别人在聊别的", self.now - 10)
        runs.db().execute("UPDATE agent_runs SET chat_id='oc_grp', message_id='om_g1' WHERE id=?", (self.run,))
        runs.db().commit()
        send.send_note("oc_grp", "查到啦", "t")
        self.assertEqual(len(self.fake.sent), 1)


if __name__ == "__main__":
    unittest.main()
