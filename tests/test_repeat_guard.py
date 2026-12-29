"""防重复发送（send.py「防重复发送」）：不发网络请求，飞书客户端用假的。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import unittest
from unittest import mock

from odo import send, store

# 同一张单的两条通知，措辞不同
FIRST = ("阿宁 的电池单建好了，在审批：**EX-7731**，BX-1024（18650 电池一对）×1，一号仓走 **美国邮政挂号**（纯电池线路）。\n\n"
         "批下来会自动配货、取号，取到号或报错我马上告诉你。")
SECOND = ("阿宁 的电池单建好提审了：**EX-7731**，寄 **BX-1024**（18650 电池一对）×1，一号仓仓走 **美国邮政挂号**（纯电池线路）。\n\n"
          "审批通过后会自动配货取号，取到号或报错我再告诉你。")
OTHER_ORDER = FIRST.replace("阿宁", "小唐").replace("EX-7731", "EX-7739")
FOLLOW_UP = "阿宁 的电池单取到号了：**EX-7731**，运单 **YD00012345678**，美国邮政挂号，预计 7–12 天到。"

_ids = itertools.count(1)


class FakeClient:
    def __init__(self, chat_id):
        self.chat_id, self.sent = chat_id, []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(content)
        return {"message_id": f"om_t{next(_ids)}", "chat_id": self.chat_id}


class RepeatGuardTest(unittest.TestCase):
    def setUp(self):
        self.chat = f"oc_rep{next(_ids)}"
        self.fake = FakeClient(self.chat)
        patches = [mock.patch.object(send, "client", return_value=self.fake),
                   mock.patch("odo.reactions.after_send", lambda *a, **k: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def test_same_news_reworded_is_blocked(self):
        send.send_note(self.chat, FIRST, "t", mood="waiting")
        with self.assertRaises(send.RepeatSend) as e:
            send.send_note(self.chat, SECOND, "t", mood="waiting")
        self.assertIn("--repeat", str(e.exception))
        self.assertEqual(len(self.fake.sent), 1)
        blocked = store.db().execute("SELECT error FROM sends WHERE chat_id IS NULL AND receive_id=? ORDER BY id DESC",
                                     (self.chat,)).fetchone()
        self.assertTrue(blocked["error"].startswith("repeat: om_t"))

    def test_different_order_or_new_news_goes_through(self):
        send.send_note(self.chat, FIRST, "t")
        send.send_note(self.chat, OTHER_ORDER, "t")   # 单号不同：另一张单的同款通知
        send.send_note(self.chat, FOLLOW_UP, "t")     # 同一张单的新进展：多了运单号
        self.assertEqual(len(self.fake.sent), 3)

    def test_recalled_or_old_or_repeat_flag_goes_through(self):
        d = send.send_note(self.chat, FIRST, "t")
        store.mark_recalled(d["message_id"])
        send.send_note(self.chat, SECOND, "t")        # 前一条已撤回
        store.db().execute("UPDATE sends SET sent_at=sent_at-? WHERE chat_id=?", (send.REPEAT_WINDOW + 5, self.chat))
        send.send_note(self.chat, SECOND, "t")        # 超过窗口
        send.guard_repeats(False)
        send.send_note(self.chat, SECOND, "t")        # --repeat
        self.assertEqual(len(self.fake.sent), 4)      # 第一条 + 三次放行

    def test_short_replies_not_checked(self):
        send.send_text(self.chat, "收到～我去办", "t")
        send.send_text(self.chat, "收到～我去办", "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_open_id_and_chat_id_count_as_same_chat(self):
        store.register_chat(self.chat, "send", "p2p", "ou_rep_peer")
        send.send_note(self.chat, FIRST, "t")
        with self.assertRaises(send.RepeatSend):
            send.send_note("ou_rep_peer", SECOND, "t", to_type="open_id")

    # 两轮各问了同一个人一遍，又各自撤了自己那条
    ASK_A = ("顺达英国海运的经济线和限时达，这周按卡派的 4.6、5.3 元/kg 更新对吗？OMS 里这两条写的是卡派，上周用的是 DPD 价，"
             "这周 DPD 是 5.6、6.3 元/kg，想跟你对一下～")
    ASK_B = ("顺达英国海运的经济线和限时达，OMS 里写的是卡派，上周填的是 DPD 价。这周两条线该填卡派的 4.6、5.3 元/kg，"
             "还是 DPD 的 5.6、6.3 元/kg 呀？")

    def as_run(self, run):
        return mock.patch.object(store, "current_run", return_value=run)

    def ask_twice(self):
        with self.as_run("r_a"):
            a = send.send_note(self.chat, self.ASK_A, "t")["message_id"]
        send.guard_repeats(False)
        with self.as_run("r_b"):
            b = send.send_note(self.chat, self.ASK_B, "t")["message_id"]
        self.fake.recall_message = mock.Mock()
        return a, b

    def test_other_run_same_question_is_blocked(self):
        with self.as_run("r_a"):
            send.send_note(self.chat, self.ASK_A, "t")
        with self.as_run("r_b"), self.assertRaises(send.RepeatSend):
            send.send_note(self.chat, self.ASK_B, "t")
        self.assertEqual(len(self.fake.sent), 1)

    def test_other_run_new_numbers_goes_through(self):
        with self.as_run("r_a"):
            send.send_note(self.chat, self.ASK_A, "t")
        with self.as_run("r_b"):
            send.send_note(self.chat, self.ASK_B.replace("4.6", "4.9"), "t")
        self.assertEqual(len(self.fake.sent), 2)

    def user_says(self, text, at):
        store.upsert_message({"message_id": f"om_u{next(_ids)}", "chat_id": self.chat, "msg_type": "text",
                              "create_time": str(at * 1000), "sender": {"sender_type": "user", "id": "ou_rep"},
                              "body": {"content": '{"text": "%s"}' % text}})

    # 在办那轮问了渠道，他答了，代回这轮接着追问被当成重复拦下
    ASK_CH = "寄海岛，CG-2031 是单独的相机电池，要和内置电池灯 BX-2048、灯架 BX-2050 同箱。一号仓哪条渠道能收呀？"
    ASK_NEXT = "明白啦，如果只寄内置电池灯 BX-2048 和灯架 BX-2050，一号仓哪条渠道能到海岛呀？"

    def test_follow_up_after_their_reply_goes_through(self):
        with self.as_run("r_a"):
            send.send_note(self.chat, self.ASK_CH, "t")
        store.db().execute("UPDATE sends SET sent_at=sent_at-60 WHERE chat_id=?", (self.chat,))
        self.user_says("印尼的纯电发不了", store.now() - 30)
        with self.as_run("r_b"):
            send.send_note(self.chat, self.ASK_NEXT, "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_no_reply_in_between_still_blocked(self):
        self.user_says("寄巴厘岛的样品走哪条", store.now() - 120)
        with self.as_run("r_a"):
            send.send_note(self.chat, self.ASK_CH, "t")
        with self.as_run("r_b"), self.assertRaises(send.RepeatSend):
            send.send_note(self.chat, self.ASK_NEXT, "t")

    def test_same_run_keeps_old_threshold(self):
        with self.as_run("r_a"):
            send.send_note(self.chat, self.ASK_A, "t")
            send.send_note(self.chat, self.ASK_B, "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_second_run_cannot_recall_the_last_one(self):
        a, b = self.ask_twice()
        with self.as_run("r_b"):
            send.recall(b, "t")
        with self.as_run("r_a"):
            with self.assertRaises(send.RecallHeld):
                send.recall(a, "t")
            self.assertEqual(self.fake.recall_message.call_count, 1)
            send.recall(a, "t", force=True)
        self.assertEqual(self.fake.recall_message.call_count, 2)

    def test_run_cannot_recall_auth_card(self):
        # 命令自动发的授权卡，代回又撤，对方会连着看到几条「已撤回」
        body = ["这件事要用你的身份读多维表格，飞书要你本人点一下授权。",
                {"tag": "button", "element_id": "odo_auth", "type": "primary_filled",
                 "text": {"tag": "plain_text", "content": "授权"},
                 "behaviors": [{"type": "open_url", "default_url": "https://example.test/a"}]}]
        with self.as_run("r_a"):
            card = send.send_card(self.chat, "需要你授权我查一下多维表格", body, "Odo 是测试", "odo.bitable-read")["message_id"]
            note = send.send_note(self.chat, self.ASK_A, "t")["message_id"]
        self.assertTrue(send.is_auth_card(card))
        self.assertFalse(send.is_auth_card(note))
        self.fake.recall_message = mock.Mock()
        with self.as_run("r_a"):
            with self.assertRaises(send.RecallHeld):
                send.recall(card, "t")
            with self.assertRaises(send.RecallHeld):
                send.recall(card, "t", force=True)
            send.recall(note, "t")          # 普通消息照撤
        with self.as_run(None):
            send.recall(card, "t")          # 主人 / 开发会话手动撤不拦
        self.assertEqual(self.fake.recall_message.call_count, 2)

    def test_recall_allowed_when_a_copy_stays_or_by_hand(self):
        a, b = self.ask_twice()
        with self.as_run("r_c"):
            c = send.send_note(self.chat, self.ASK_A, "t")["message_id"]
        with self.as_run("r_b"):
            send.recall(b, "t")
        with self.as_run("r_a"):
            send.recall(a, "t")      # 第三条还留着
        with self.as_run(None):
            send.recall(c, "t")      # 主人 / 开发会话手动撤
        self.assertEqual(self.fake.recall_message.call_count, 3)

    def test_hub_path_not_guarded(self):
        send.guard_repeats(False)  # /hub/send（CRM 后端）不开：被拦会绕过机器人直连飞书
        send.send_message(self.chat, "interactive", send.build_note(FIRST))
        send.send_message(self.chat, "interactive", json.dumps(send.build_note(SECOND)))
        self.assertEqual(len(self.fake.sent), 2)


if __name__ == "__main__":
    unittest.main()
