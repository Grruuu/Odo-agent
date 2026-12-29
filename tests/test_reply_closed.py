"""代回一轮跑完，私聊里他这条到底接住没有（pending.reply_closed + codexreply._close_check）。

防的是：数都查到了，替他去问别人被拦下，写「不用回｜…尚未回复」收工，进程照样记成处理过，
之后补发、兜底都不再看这条。所以不听它怎么说，看做了什么。不发网络请求、不起 Codex。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import codexreply, pending, runs, store  # noqa: E402

T = 1_800_000_000


def put(mid, text, t, sender="user", sid="ou_he"):
    store.upsert_message({"message_id": mid, "chat_id": "oc_c", "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}})


def sent(at, run_id=None, reply_to=None, to="oc_c"):
    store.log_send(message_id=f"om_s{at}", chat_id=to, receive_id=to, receive_id_type="chat_id", msg_type="text",
                   content="{}", flow="crm.reply", asks=0, sent_at=at, error=None, reply_to=reply_to, run_id=run_id)


def run(rid, at, chat="oc_c", mid="", agent="reply"):
    runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, agent) VALUES(?,?,?,?,?)", (rid, chat, mid, at, agent))


class ReplyClosedTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "typing", "chats", "deferred_sends", "emotions", "msg_reactions", "todos"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        put("om_q", "BX-1024 缺的那批货是啥情况？啥时候到货？", T)

    def test_nothing_done_is_open(self):
        """这一轮查完、问别人被拦，什么都没跟她说"""
        run("r_this", T + 5, mid="om_q")
        sent(T + 200, run_id="r_this", to="oc_wei")  # 发给别人的，不是她
        self.assertIsNone(pending.reply_closed("oc_c", "om_q"))

    def test_reply_to_her_closes(self):
        run("r_this", T + 5, mid="om_q")
        sent(T + 200, run_id="r_this", reply_to="om_q")
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "send")

    def test_unrelated_task_run_started_before_does_not_close(self):
        """她问之前就开跑的在办，发的是别的事，不算回了她"""
        run("r_todo", T - 60, agent="todo")
        sent(T + 100, run_id="r_todo")
        self.assertIsNone(pending.reply_closed("oc_c", "om_q"))

    def test_task_run_started_after_her_message_closes(self):
        """她回了在办里问的话，在办那一轮接着办、回了她"""
        run("r_todo", T + 30, agent="todo")
        sent(T + 100, run_id="r_todo")
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "send")

    def test_previous_round_for_her_chat_closes(self):
        """上一轮跑着时她又来了这条，上一轮发的那几句一起答了"""
        run("r_prev", T - 60)
        sent(T + 20, run_id="r_prev")
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "send")

    def test_emoji_after_her_message_closes(self):
        put("om_ok", "好的", T + 10)
        store.set_reaction("om_ok", "DONE", "app", "cli", action_time=(T + 20) * 1000)
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "react")

    def test_typing_or_old_emoji_does_not_close(self):
        put("om_old", "之前那条", T - 100)
        store.set_reaction("om_old", "THUMBSUP", "app", "cli", action_time=(T - 50) * 1000)
        store.set_reaction("om_q", "Typing", "app", "cli", action_time=(T + 5) * 1000)
        self.assertIsNone(pending.reply_closed("oc_c", "om_q"))

    def test_todo_from_this_message_closes(self):
        store.db().execute("INSERT INTO todos(title, status, source_message_id, created_at) VALUES('问阿澄到仓日', 'open', 'om_q', ?)", (T + 100,))
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "todo")

    def test_later_run_quoting_older_business_does_not_close(self):
        """她问完才开跑的转交轮，引用着更早那条换视频链接，不算回了她"""
        put("om_old", "视频素材在哪", T - 3600)
        put("om_odo", "重挑了 8 张横图", T - 60, sender="app", sid="cli")
        run("r_handoff", T + 40, chat="", agent="handoff")
        sent(T + 100, run_id="r_handoff", reply_to="om_old")
        self.assertIsNone(pending.reply_closed("oc_c", "om_q"))
        sent(T + 200, run_id="r_handoff", reply_to="om_odo")   # 接着机器人刚说的那句：照旧算
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "send")

    def test_recall_does_not_close(self):
        """她问完之后别的轮撤了几条旧消息，撤回不是说话；从这条建了在办就是 todo，会续一轮跟她说"""
        run("r_handoff", T + 40, chat="", agent="handoff")
        store.log_send(message_id="om_old_zip", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="recall",
                       content="{}", flow="odo.reply.recall", asks=0, sent_at=T + 100, error=None, run_id="r_handoff")
        self.assertIsNone(pending.reply_closed("oc_c", "om_q"))
        store.db().execute("INSERT INTO todos(title, status, source_message_id, created_at) VALUES('补横图', 'open', 'om_q', ?)", (T + 120,))
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "todo")

    def test_until_ignores_later_answers(self):
        """回放：那一轮收工时还没回，后来她再问才回的不算"""
        run("r_later", T + 2400, mid="om_q2")
        sent(T + 2700, run_id="r_later", reply_to="om_q")
        self.assertIsNone(pending.reply_closed("oc_c", "om_q", until=T + 340))
        self.assertEqual(pending.reply_closed("oc_c", "om_q"), "send")


ITEM = {"name": "小禾", "last_message_id": "om_q", "open_id": "ou_c", "reason": "crm", "last_at": "12-16 14:20:04",
        "new": [{"message_id": "om_q", "at": "12-16 14:20:04", "text": "BX-1024 缺的那批货是啥情况？啥时候到货？"}]}
BLOCKED = "结果：不用回｜等对方 仓里有 13 台未分配，可用 0 台。下一批 150 台计划 19 日交货，等阿澄回完急件再确认到仓日，尚未回复小禾"


class CloseCheckTest(unittest.TestCase):
    def go(self, final, closed, again=(0, "th", "结果：已回复｜等对方 阿澄确认到仓日")):
        tells = []
        with mock.patch.object(codexreply, "_closed", side_effect=list(closed)), \
                mock.patch.object(codexreply, "effort_for", return_value="high"), \
                mock.patch.object(codexreply, "log"), \
                mock.patch.object(codexreply, "tell_owner", side_effect=lambda t, **k: tells.append(t)), \
                mock.patch.object(codexreply, "run_codex", return_value=again) as rc:
            got = codexreply._close_check(ITEM, "oc_c", "om_q", "th", "n", final)
        return got, rc, tells

    def test_answered_no_extra_turn(self):
        got, rc, tells = self.go("结果：已回复｜办完", ["send"])
        rc.assert_not_called()
        self.assertEqual(got, (0, "结果：已回复｜办完"))

    def test_blocked_resumes_same_thread_and_forbids_no_reply(self):
        got, rc, tells = self.go(BLOCKED, [None, "send"])
        prompt, thread = rc.call_args.args[:2]
        self.assertEqual(thread, "th")
        self.assertIn("BX-1024 缺的那批货", prompt)
        self.assertIn("被拦下不等于不用回", prompt)
        self.assertIn("todo add", prompt)
        self.assertIn("不能写「不用回」", prompt)
        self.assertEqual(got[1], "结果：已回复｜等对方 阿澄确认到仓日")
        self.assertEqual(tells, [])

    def test_todo_only_is_nudged_to_speak(self):
        """建了在办、一句没说就收工，要续一轮跟她说"""
        final = "结果：已收尾｜等对方 找到 4 张原图，另 5 张等许可，原图未发出"
        got, rc, tells = self.go(final, ["todo", "send"], again=(0, "th", "结果：已回复｜等对方 另 5 张等许可"))
        prompt = rc.call_args.args[0]
        self.assertIn("只建了在办", prompt)
        self.assertIn("别再建一条", prompt)
        self.assertEqual(got[1], "结果：已回复｜等对方 另 5 张等许可")
        self.assertEqual(tells, [])

    def test_todo_only_twice_tells_owner(self):
        got, rc, tells = self.go("结果：已收尾｜等对方 许可", ["todo", "todo"], again=(0, "th", "结果：已收尾｜等对方 许可"))
        self.assertEqual(len(tells), 1)

    def test_still_unanswered_tells_owner(self):
        got, rc, tells = self.go(BLOCKED, [None, None], again=(0, "th", "结果：不用回｜等对方 阿澄"))
        self.assertEqual(len(tells), 1)
        self.assertIn("小禾", tells[0])

    def test_admitted_unanswered_even_if_something_was_sent(self):
        """回了前面那几句，另一句写着「尚未答复」"""
        final = "结果：不用回｜等对方 另一轮已接手回复，按要求停手。利润及同比受权限限制，尚未答复小禾"
        got, rc, tells = self.go(final, ["send", "send"])
        prompt = rc.call_args.args[0]
        self.assertIn("你自己说还没回他", prompt)
        self.assertIn("查不了", prompt)

    def test_replied_line_mentioning_someone_else_not_replying_is_fine(self):
        """「已回复」里的「老周还没回复」说的是别人"""
        got, rc, tells = self.go("结果：已回复｜等对方 三条借样原话也发给 小禾 了，老周还没回复", ["send"])
        rc.assert_not_called()

    def test_handed_to_owner_skips(self):
        got, rc, tells = self.go("结果：交给主人｜交给主人 退款", [])
        rc.assert_not_called()

    def test_lookup_failure_does_not_block(self):
        with mock.patch.object(codexreply, "odo", return_value=mock.Mock(returncode=1, stdout="", stderr="")):
            self.assertEqual(codexreply._closed("oc_c", "om_q"), "unknown")


if __name__ == "__main__":
    unittest.main()
