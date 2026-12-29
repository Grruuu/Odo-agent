"""在办到点认领时带上它最近发过消息的会话，代回进程一起占住（主人 12-16：在办记在甲名下，
跟回乙的那轮十几秒里各回了乙一遍）。人名、单号都是编的。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import threading
import time
import unittest
from unittest import mock

from odo import codexreply, runs, store, todos  # noqa: E402


class TalkChatsTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        for t in ("todos", "todo_logs", "sends", "messages", "chats"):
            c.execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        env = mock.patch.dict("os.environ", {"ODO_TODO_EXPIRE_DAYS": "3650", "FEISHU_OWNER_CHAT_ID": "oc_owner",
                                             "FEISHU_OWNER_OPEN_ID": "ou_owner"})
        env.start()
        self.addCleanup(env.stop)
        self.now = store.now()

    def _todo(self, title="客户 A 灯光样品", for_name="王小明（Ming）", chat="oc_ming"):
        return todos.add(title=title, for_name=for_name, waiting="等物流", next_at=self.now - 60,
                         done_when="寄出", chat_id=chat)

    def _run(self, rid, thread, subject):
        runs.start(rid, kind="在办", subject=subject, thread_name=thread)

    def _send(self, rid, chat=None, receive=None, at=None, error=None):
        store.db().execute("INSERT INTO sends (message_id, chat_id, receive_id, sent_at, run_id, error) VALUES (?,?,?,?,?,?)",
                           (f"om_{rid}_{chat or receive}", chat, receive, at or self.now - 600, rid, error))

    def test_due_carries_chats_it_sent_to(self):
        t = self._todo()
        other = self._todo(title="另一件", chat="oc_x")
        store.register_chat("oc_logi", "event", "p2p", "ou_logi")
        store.register_chat("oc_owner", "event", "p2p", "ou_owner")
        self._run("r1", f"odo--在办--#{t} 客户 A 灯光样品--续 12-16 17:04", f"#{t} 客户 A 灯光样品")
        self._send("r1", chat="oc_ming")                       # 它自己的会话：本来就占
        self._send("r1", receive="ou_logi")                    # 用 open_id 发给物流：换成会话
        self._send("r1", chat="oc_owner")                      # 给主人本人报的不占
        self._send("r1", chat="oc_fail", error="taken: x")     # 没发出去的不算
        self._run("r2", "odo--在办--王小明（Ming） 2 件", "王小明（Ming） 2 件")
        self._send("r2", chat="oc_wh")                         # 同一人合跑那轮发的也算
        self._run("r3", f"odo--在办--#{t}0 别的事", f"#{t}0 别的事")
        self._send("r3", chat="oc_not_me")                     # #id 后面多一位数字是别的在办
        self._run("r4", f"odo--在办--#{t} 客户 A 灯光样品", f"#{t} 客户 A 灯光样品")
        self._send("r4", chat="oc_old", at=self.now - 4 * 86400)   # 太久以前的不算
        store.db().execute("UPDATE todos SET urgent=? WHERE id=?",
                           (json.dumps({"by": "ops", "asks": [{"om": "om_q", "chat": "oc_qc", "at": self.now}]}), t))
        got = {x["id"]: x for x in todos.due(claim=True)}
        self.assertEqual(got[t]["talk_chats"], ["oc_logi", "oc_qc", "oc_wh"])
        self.assertEqual(got[other]["talk_chats"], ["oc_wh"])  # 同一人合跑的那轮分不清是哪件，两件都算

    def test_group_run_matched_by_ids(self):
        """12-28：合跑那轮记了是哪几件，就按编号对：名字写法不同也算上，没在里面的那件不算"""
        t, other = self._todo(for_name="王小明"), self._todo(title="另一件", for_name="王小明（Ming）")
        runs.start("r5", kind="在办", agent="todo", subject="王小明（Ming） 2 件", thread_name="odo--在办--王小明（Ming） 2 件", todo_ids=f"{t},{t + 900}")
        self._send("r5", chat="oc_wh")
        got = {x["id"]: x["talk_chats"] for x in todos.due(claim=True)}
        self.assertEqual(got, {t: ["oc_wh"], other: []})

    def test_due_carries_private_chat_of_requester(self):
        """在办挂在群里、没给她私聊发过，她私聊里一问，两轮同时补了表里同一格"""
        store.register_chat("oc_dm", "event", "p2p", "ou_ming")
        store.register_chat("oc_owner", "event", "p2p", "ou_owner")
        a = todos.add(title="群里的事", for_name="王小明（Ming）", waiting="等数据", next_at=self.now - 60, done_when="填好",
                      chat_id="oc_group", for_open_id="ou_ming")
        b = todos.add(title="私聊里的事", for_name="王小明（Ming）", waiting="等数据", next_at=self.now - 60, done_when="填好",
                      chat_id="oc_dm", for_open_id="ou_ming")
        c = todos.add(title="主人的事", for_name="主人", waiting="等数据", next_at=self.now - 60, done_when="填好",
                      chat_id="oc_group", for_open_id="ou_owner")
        got = {x["id"]: x["talk_chats"] for x in todos.due(claim=True)}
        self.assertEqual(got, {a: ["oc_dm"], b: [], c: []})

    def test_chat_turn_holds_talk_chats(self):
        codexreply._running.clear()
        self.addCleanup(codexreply._running.clear)
        codexreply._running["oc_logi"] = [{"reason": "new", "new": []}]   # 回物流那轮正在跑：在办等它
        entered = threading.Event()

        def todo():
            with codexreply.chat_turn([{"id": 171, "chat_id": "oc_ming", "talk_chats": ["oc_logi"]}], poll=0.01):
                entered.set()
                time.sleep(0.2)
        th = threading.Thread(target=todo)
        th.start()
        self.assertFalse(entered.wait(0.1))
        with codexreply._lock:
            codexreply._running.pop("oc_logi")
        self.assertTrue(entered.wait(1))
        cur = codexreply._running.get("oc_logi")           # 在办跑着：物流来消息，回消息那边等它
        self.assertTrue(cur and cur[0].get("_todo"))
        self.assertIn("oc_ming", codexreply._running)
        th.join(2)
        self.assertNotIn("oc_logi", codexreply._running)


if __name__ == "__main__":
    unittest.main()
