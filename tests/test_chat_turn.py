"""同一个单聊里在办 / 转交那轮和回消息那轮不同时跑（主人 12-08：两轮几十秒里各发一条，说法对不上）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import threading
import time
import unittest

from odo import codexreply  # noqa: E402


class ChatTurnTest(unittest.TestCase):
    def setUp(self):
        codexreply._running.clear()
        self.addCleanup(codexreply._running.clear)

    def test_todo_waits_for_reply_then_blocks_reply(self):
        reply = {"reason": "new", "new": [{"message_id": "om_1"}]}
        codexreply._running["oc_p"] = [reply]
        entered = threading.Event()

        def todo():
            with codexreply.chat_turn([{"id": 432, "chat_id": "oc_p"}], poll=0.01):
                entered.set()
                time.sleep(0.2)
        th = threading.Thread(target=todo)
        th.start()
        self.assertFalse(entered.wait(0.1))          # 回消息那轮还在跑，在办等着
        with codexreply._lock:
            codexreply._running.pop("oc_p")
        self.assertTrue(entered.wait(1))
        # 在办跑着：回消息那边见会话被占，不接（主循环里 cur 非空、can_parallel 为假）
        cur = codexreply._running.get("oc_p")
        self.assertTrue(cur)
        self.assertFalse(codexreply.can_parallel(cur, {"reason": "group", "new": []}))
        self.assertEqual(codexreply._n_running(), 0)   # 不占回消息的并发名额
        th.join(2)
        self.assertNotIn("oc_p", codexreply._running)

    def test_other_chat_not_blocked_and_gives_up_after_max(self):
        codexreply._running["oc_other"] = [{"reason": "new", "new": []}]
        with codexreply.chat_turn([{"id": 1, "chat_id": "oc_p"}], poll=0.01):
            self.assertIn("oc_p", codexreply._running)
        codexreply._running["oc_p"] = [{"reason": "new", "new": []}]
        t0 = time.time()
        with codexreply.chat_turn([{"id": 2, "chat_id": "oc_p"}], wait_max=0.05, poll=0.01):
            self.assertLess(time.time() - t0, 1)
        self.assertEqual(len(codexreply._running["oc_p"]), 1)   # 只移走自己那个


if __name__ == "__main__":
    unittest.main()
