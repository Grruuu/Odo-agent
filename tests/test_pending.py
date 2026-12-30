"""待回的私聊（pending.py）和本机 Codex 代回的纯函数（codexreply.py）：不发网络请求、不起 Codex。

11-24 主人：代回改由本机 Codex 直接真回。哪些私聊算「在等 Odo 回」由服务端上的 pending 算，算错了要么漏回运营、要么替主人乱回。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

from odo import codexreply, pending, people, store  # noqa: E402

NOW = 1_800_000_000
BJ = datetime.timezone(datetime.timedelta(hours=8))


def put(mid, cid, text, t, sender="user", sid="ou_he", parent=None):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}, "parent_id": parent})


def prof(route="crm", tier="pinned"):
    return {"open_id": "ou_he", "name": "张小雨", "tier": tier, "route": route, "function": "CRM · 社媒运营（北美）"}


class PendingTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        self.prof = mock.patch.object(people, "profile", return_value=prof())
        self.prof.start()

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def test_waits_for_her_to_finish_then_lists_all_new_messages(self):
        put("om_o", "oc_c", "单号是多少？", NOW - 600, sender="app", sid="cli")
        put("om_1", "oc_c", "帮我查下 英国那单", NOW - 60)
        put("om_2", "oc_c", "英国的", NOW - 5)
        self.assertEqual(pending.pending(now=NOW), [], "她 5 秒前还在发，等说完")
        got = pending.pending(now=NOW + 30)
        self.assertEqual(len(got), 1)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_1", "om_2"])
        self.assertEqual(got[0]["reason"], "crm")
        self.assertEqual(got[0]["recent"][0]["who"], "Odo")

    def test_recall_is_not_an_answer(self):
        """撤回旧问话的记录晚于他的反问，被算成回过"""
        put("om_q", "oc_c", "谁让你问的呀？", NOW - 600)
        store.log_send(message_id="om_old", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="recall", content="{}",
                       flow="odo.cleanup.recall", asks=0, sent_at=NOW - 300, error=None, owner="local_x")
        self.assertEqual([p["last_message_id"] for p in pending.pending(now=NOW)], ["om_q"])

    def test_group_talk_comes_along(self):
        """群里刚提的事，半小时后私聊问「什么时候可以弄好」，提示里只有三天前的私聊"""
        store.set_meta("bot", {"open_id": "ou_bot"})
        store.register_chat("oc_g", "group_list", "group")
        put("om_old", "oc_c", "可以", NOW - 3 * 86400)
        put("om_g1", "oc_g", "荷兰邮箱签名也配一下", NOW - 1900)
        store.db().execute("UPDATE messages SET mentions=? WHERE message_id='om_g1'", (json.dumps([{"id": "ou_bot"}]),))
        put("om_g2", "oc_g", "签名配好啦", NOW - 500, sender="app", sid="cli", parent="om_g1")
        put("om_g3", "oc_g", "中午吃啥", NOW - 400)
        put("om_g4", "oc_g", "别人跟 Odo 说的", NOW - 300, sid="ou_x", parent="om_g2")
        put("om_g5", "oc_g", "太久以前的", NOW - 3 * 86400, parent="om_g2")
        put("om_q", "oc_c", "什么时候可以弄好捏", NOW - 60)
        item = pending.pending(now=NOW)[0]
        self.assertEqual([m["message_id"] for m in item["group_recent"]], ["om_g1", "om_g2"], "只带他跟 Odo 说的和 Odo 的答复")
        text = "\n".join(codexreply._history_lines(item))
        self.assertIn("签名配好啦", text)
        self.assertIn("没说清是哪件事", text)
        self.assertEqual(codexreply.group_talk_lines(dict(item, group_recent=[])), [])

    def test_not_pending_after_odo_replied_or_claimed(self):
        put("om_1", "oc_c", "帮我查下", NOW - 120)
        store.log_send(message_id="om_r", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="x", asks=0, sent_at=NOW - 30, error=None, reply_to="om_1")
        self.assertEqual(pending.pending(now=NOW), [], "Odo 已经回过（发送记录还没同步成消息也算）")
        put("om_2", "oc_c", "还有一件事", NOW - 25)
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, owner, attempts)
                              VALUES('om_2','oc_c','x',?,?,'local_claude',0)""", (NOW - 20, NOW + 300))
        self.assertEqual(pending.pending(now=NOW), [], "Claude 会话挂着 Typing 认领了")
        store.db().execute("UPDATE typing SET owner=NULL")
        self.assertEqual(len(pending.pending(now=NOW)), 1, "长连接自动挂的 Typing（owner 空）不算认领")

    def test_skips_owner_and_emotion(self):
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        put("om_l", "oc_owner", "看下这个", NOW - 60, sid="ou_owner")
        put("om_h", "oc_c", "哈哈哈谢谢", NOW - 60)
        self.assertEqual([(p["chat_id"], p["reason"]) for p in pending.pending(now=NOW)], [("oc_owner", "owner")],
                         "主人直接说的话也接，纯情绪的不接")

    def test_two_layers(self):
        with mock.patch.object(people, "profile", return_value=prof(route="", tier="unknown")):
            put("om_q", "oc_c", "你好，问个事", NOW - 50)
            self.assertEqual(pending.pending(now=NOW)[0]["reason"], "general", "不认识的人也是同一个 Odo，按通用手册接")
            store.log_send(message_id="om_ask", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                           content="{}", flow="crm.stock_check", asks=1, sent_at=NOW - 45, error=None)
            put("om_a", "oc_c", "已调", NOW - 40)
            self.assertEqual(pending.pending(now=NOW)[0]["reason"], "answers", "Odo 替 CRM 问过他，他在回答")
        store.set_meta("route:oc_c", {"system": "crm"})
        with mock.patch.object(people, "profile", return_value=prof(route="", tier="guessed")):
            put("om_b", "oc_c", "帮我查个单", NOW - 30)
            self.assertEqual(pending.pending(now=NOW)[0]["reason"], "crm", "前台卡片选了 CRM")

    def test_frontdesk_greeting_then_followup_goes_to_general(self):
        with mock.patch.object(people, "profile", return_value=prof(route="", tier="unknown")):
            put("om_hi", "oc_c", "你好", NOW - 120)
            store.log_send(message_id="om_fd", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                           content="{}", flow="odo.frontdesk", asks=1, sent_at=NOW - 100, error=None)
            put("om_q", "oc_c", "谁是奶龙", NOW - 60)
            got = pending.pending(now=NOW)
            self.assertEqual(got[0]["reason"], "general", "前台招呼之后，他接着说的话照通用手册接")

    def test_owner_reply_to_reflect_goes_to_codex(self):
        """主人 11-24：Odo 每日复盘先报主人，他引用那条回「1 3 去说」交给 Codex 办；他别的话照旧不归 Codex"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_rf", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="odo.reflect", asks=0, sent_at=NOW - 300, error=None)
        put("om_x", "oc_owner", "看下这个", NOW - 60, sid="ou_owner")
        self.assertEqual([p["reason"] for p in pending.pending(now=NOW)], ["owner"], "没引用复盘的话也接，只是不接回复盘那条对话")
        put("om_y", "oc_owner", "1 3 去说", NOW - 40, sid="ou_owner", parent="om_rf")
        got = pending.pending(now=NOW)
        self.assertEqual([(p["chat_id"], p["reason"]) for p in got], [("oc_owner", "reflect")])
        self.assertEqual(got[0]["reflect_job"], "daily-reflect")

    def test_owner_reply_to_codex_send_goes_to_codex(self):
        """Codex 报了某行运单对不上，主人回截图「以这个位置为准，你找她确认」没人接：
        回 Codex 发的那条也归 Codex；回 Claude 会话发的通知照旧不接"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_cx", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content='{"text":"小唐那行运单对不上"}', flow="crm.copy_check", asks=0, sent_at=NOW - 120, error=None, owner="codex")
        put("om_cx", "oc_owner", "小唐那行运单对不上", NOW - 120, sender="app", sid="cli_odo")
        put("om_r", "oc_owner", "以日本那张表为准，你找她确认", NOW - 60, sid="ou_owner")
        got = pending.pending(now=NOW)
        self.assertEqual([(p["reason"], p["system"]) for p in got], [("owner_followup", "crm")])
        self.assertEqual(got[0]["replied"]["message_id"], "om_cx")
        self.assertIn("运单对不上", got[0]["replied"]["text"])
        self.assertEqual(pending.check_overdue(now=NOW + 3600, notify=lambda t: self.fail(t)), [], "他自己的话不拿来提醒他")
        # Claude 会话发的通知，他回了不归 Codex
        store.log_send(message_id="om_cl", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="odo.test", asks=0, sent_at=NOW - 50, error=None, owner="local_abc")
        put("om_cl", "oc_owner", "Claude 的通知", NOW - 50, sender="app", sid="cli_odo")
        put("om_r2", "oc_owner", "好", NOW - 40, sid="ou_owner")
        self.assertEqual(pending.pending(now=NOW), [])

    def test_owner_reply_to_system_alert_goes_to_codex(self):
        """兜底报「项目群 20 分钟没人回」，主人回「不用管，这个群今天接管给claude」没人接：
        系统自己发的提醒（owner 为空）他回了，也归 Codex，并标明是系统提醒"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_ov", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content='{"text":"项目群 20 分钟了还没人回"}', flow="odo.codex_overdue", asks=0, sent_at=NOW - 120, error=None)
        put("om_ov", "oc_owner", "项目群 20 分钟了还没人回", NOW - 120, sender="app", sid="cli_odo")
        put("om_r", "oc_owner", "不用管，这个群今天接管给claude", NOW - 60, sid="ou_owner")
        got = pending.pending(now=NOW)
        self.assertEqual([p["reason"] for p in got], ["owner_followup"])
        self.assertTrue(got[0]["replied"]["system"])
        self.assertEqual(pending.check_overdue(now=NOW + 3600, notify=lambda t: self.fail(t)), [], "他自己的话不拿来提醒他")
        r = codexreply.build_prompt(dict(got[0], name="主人", new=[], recent=[], waiting_sec=5))
        self.assertIn("系统自动发给他的提醒", r)
        self.assertIn("ack", r)

    def test_owner_followup_prompt(self):
        item = {"chat_id": "oc_owner", "last_message_id": "om_r", "name": "主人", "new": [], "recent": [], "waiting_sec": 5,
                "reason": "owner_followup", "replied": {"message_id": "om_cx", "flow": "crm.x", "at": "11-25 18:09:38",
                                                       "sent_at": 1000, "text": "小唐那行运单对不上"}}
        r = codexreply.build_prompt(item)
        self.assertIn("运单对不上", r)
        self.assertNotIn("附在这一轮", r)  # 没发图就不提图
        r = codexreply.build_prompt(dict(item, _images=(["/tmp/a.png"], ["om_y"])))
        self.assertIn("附在这一轮", r)  # 发了图：图已附上，没下成的让它自己 msg-image
        self.assertIn("msg-image", r)
        # 没接回原对话的，告诉它去哪查那一轮；接回去的不用说
        far = dict(item, replied=dict(item["replied"], run_id="r_far"))
        self.assertIn("run show r_far", codexreply.build_prompt(far))
        self.assertNotIn("run show", codexreply.build_prompt(far, resumed=True))
        self.assertNotIn("run show", r, "系统提醒没有运行编号，不提")

    def test_owner_followup_resumes_the_run_that_sent_it(self):
        """主人引用回复时，发那条的是他自己那段对话；同一时间别的定时任务也在跑、晚一点结束，
        按发送时间猜就会接进别人那段。按消息自带的运行编号找"""
        from odo import runs
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        runs.start("r_owner", kind="回复", executor_thread="th_owner")
        runs.start("r_job", kind="定时", executor_thread="th_job")
        store.log_send(message_id="om_q", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content='{"text":"应用归属冲突，先没开考"}', flow="odo.reply", asks=1, sent_at=NOW - 120, error=None, owner="codex", run_id="r_owner")
        runs.end("r_owner", executor_thread="th_owner", ctx_tokens=137000, status="done")
        runs.end("r_job", executor_thread="th_job", ctx_tokens=195000, status="done")
        put("om_q", "oc_owner", "应用归属冲突，先没开考", NOW - 120, sender="app", sid="cli_odo")
        put("om_r", "oc_owner", "可以了，重新开考", NOW - 60, sid="ou_owner", parent="om_q")
        rp = pending.pending(now=NOW)[0]["replied"]
        self.assertEqual((rp["run_id"], rp["thread"], rp["ctx"]), ("r_owner", "th_owner", 137000))
        with mock.patch.object(codexreply, "_inflight_load", return_value={}), mock.patch.object(codexreply, "load_state", return_value={}):
            self.assertEqual(codexreply.owner_thread(rp), ("th_owner", None))
            self.assertIsNone(codexreply.owner_thread(dict(rp, ctx=codexreply.ROTATE_TOKENS + 1))[0], "太长的另开")
            self.assertIsNone(codexreply.owner_thread({"run_id": None, "thread": None})[0], "系统提醒没有对话，不猜")
        long = {"thread_meta": {"th_owner": {"ctx": codexreply.ROTATE_TOKENS + 1}}}
        with mock.patch.object(codexreply, "_inflight_load", return_value={}), mock.patch.object(codexreply, "load_state", return_value=long):
            self.assertIsNone(codexreply.owner_thread(rp)[0], "本机记的长度更新，按它算")

    def test_owner_followup_waits_for_the_run_to_finish(self):
        """他常在发那条的那一轮还没收尾时就回了：等它跑完再接回去；等太久就另开，不插进正在跑的对话"""
        busy = {"r_new": {"thread": "th_new"}}
        rp = {"run_id": "r_new", "thread": None, "ctx": None}  # 新开的对话：服务端还没有对话编号，本机正在跑的那份里有
        with mock.patch.object(codexreply, "load_state", return_value={}), mock.patch.object(codexreply, "log"):
            with mock.patch.object(codexreply, "_inflight_load", side_effect=[busy, busy, {}]):
                self.assertEqual(codexreply.owner_thread(rp, wait_max=30, poll=0), ("th_new", None))
            with mock.patch.object(codexreply, "_inflight_load", return_value=busy):
                self.assertIsNone(codexreply.owner_thread(rp, wait_max=0, poll=0)[0])

    def test_owner_followup_thread_length_is_the_latest(self):
        """同一段对话跑过几轮：看最近一轮的长度（中途压缩过会变短），没跑完的那轮不算"""
        from odo import runs
        for rid, ctx, ago in (("r_1", 200000, 300), ("r_2", 60000, 200), ("r_3", None, 100)):
            runs.start(rid, kind="回复", executor_thread="th_a")
            if ctx:
                runs.end(rid, ctx_tokens=ctx)
            runs.db().execute("UPDATE agent_runs SET started_at=? WHERE id=?", (NOW - ago, rid))
        self.assertEqual(pending._sender_run("r_1"), {"run_id": "r_1", "thread": "th_a", "ctx": 60000})
        self.assertEqual(pending._sender_run("r_gone"), {"run_id": "r_gone", "thread": None, "ctx": None})

    def test_unquoted_owner_reply_right_after_reminder(self):
        """11-25 主人对「要开发 #1」没引用、直接回「派」：上一条 Odo 发的就是提醒、30 分钟内，也算回它"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_dev", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="odo.reflect.dev", asks=0, sent_at=NOW - 120, error=None)
        put("om_dev", "oc_owner", "要开发 #1", NOW - 120, sender="app", sid="cli_odo")
        put("om_p", "oc_owner", "派", NOW - 60, sid="ou_owner")
        self.assertEqual([p["reflect_job"] for p in pending.pending(now=NOW)], ["dev"])
        # 中间夹了别的会话发给他的消息：不算回提醒
        store.log_send(message_id="om_claude", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="odo.test", asks=0, sent_at=NOW - 50, error=None, owner="local_abc")
        put("om_claude", "oc_owner", "Claude 那边的通知", NOW - 50, sender="app", sid="cli_odo")
        put("om_p2", "oc_owner", "好", NOW - 40, sid="ou_owner")
        self.assertEqual(pending.pending(now=NOW), [])

    def _claude_card(self, mid, at, **kw):
        store.log_send(message_id=mid, chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content='{"text":"审批预览卡"}', flow=kw.pop("flow", "crm.approve.preview"), asks=0, sent_at=at, error=None,
                       owner=kw.pop("owner", "local_abc"), **kw)
        put(mid, "oc_owner", "审批预览卡", at, sender="app", sid="cli_odo")

    def test_owner_new_topic_after_claude_card_goes_to_codex(self):
        """主人 12-22：开发会话 6 分钟前刚发过预览卡，他没引用、转来同事的截图问「看看什么情况」，被算成回那张卡，没人接"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        self._claude_card("om_card", NOW - 420)
        put("om_fwd", "oc_owner", "[图片] 这是阿宁找我的，你看看什么情况", NOW - 60, sid="ou_owner")
        got = pending.pending(now=NOW)
        self.assertEqual([(p["reason"], p["after_claude"]["message_id"]) for p in got], [("owner", "om_card")])
        r = codexreply.build_prompt(dict(got[0], new=[], recent=[]))
        self.assertIn("Claude 开发会话借 Odo 发的", r)
        self.assertIn("审批预览卡", r)
        # 引用了那张卡的，照旧归那个会话
        put("om_q", "oc_owner", "这个颜色改成蓝色", NOW - 40, sid="ou_owner", parent="om_card")
        self.assertEqual(pending.pending(now=NOW), [])
        # 之后又跟 Odo 说别的：引用卡片那条不捎给 Codex
        put("om_new", "oc_owner", "帮我查下顺丰单号", NOW - 30, sid="ou_owner")
        c = store.db()
        last = c.execute("SELECT * FROM messages WHERE message_id='om_new'").fetchone()
        self.assertNotIn("om_q", [m["message_id"] for m in pending._missed_before(c, "oc_owner", "ou_owner", last, NOW * 1000)])

    def test_owner_ack_words(self):
        for t in ("好的", "可以的", "好的，可以了", "OK", "1", "好的，感谢odo", "[OK]", "点完了"):
            self.assertTrue(pending._ACK_RX.fullmatch(t), t)
        for t in ("[图片]", "[文件]", "看看这个单", "核实", "可以，你看看", "好的，按照你的来", "这是阿宁找我的"):
            self.assertFalse(pending._ACK_RX.fullmatch(t), t)

    def test_owner_message_not_covered_by_claude_card_or_frontdesk_notice(self):
        """12-22 同一条：16:06 另一个会话发了张密码卡、16:09 前台报有人私聊，都不算回过他；引用着回的才算"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        put("om_fwd", "oc_owner", "你看看什么情况", NOW - 900, sid="ou_owner")
        self._claude_card("om_secret", NOW - 500, flow="odo.secret_card")
        self._claude_card("om_notice", NOW - 300, flow="odo.frontdesk_notify", owner=None)
        self.assertEqual([p["last_message_id"] for p in pending.pending(now=NOW)], ["om_fwd"])
        self._claude_card("om_ans", NOW - 200, flow="odo.test", reply_to="om_fwd")
        self.assertEqual(pending.pending(now=NOW), [])

    def test_owner_plain_message_long_after_odo_still_answered(self):
        """主人 12-08：机器人上一条是 42 分钟前，他没引用、直接说「刚刚那个领用单帮我填一下地址」没人接；「一律都回」"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_o", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.recipient", asks=0, sent_at=NOW - 2520, error=None, owner="codex")
        put("om_o", "oc_owner", "领用单建好了", NOW - 2520, sender="app", sid="cli_odo")
        put("om_a", "oc_owner", "刚刚那个领用单帮我填一下地址", NOW - 60, sid="ou_owner")
        got = pending.pending(now=NOW)
        self.assertEqual([p["reason"] for p in got], ["owner"])
        self.assertEqual(pending.check_overdue(now=NOW + 3600, notify=lambda t: self.fail(t)), [], "他自己的话不拿来提醒他")

    def test_owner_quotes_own_screenshot_right_after_odo_ask(self):
        """主人 12-08：机器人问他要单号，他先发截图、再回在自己截图下「看看这个单」，引用的是自己的话，没人接"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_ask", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content='{"text":"把原申请转我"}', flow="crm.recipient", asks=1, sent_at=NOW - 120, error=None, owner="codex")
        put("om_ask", "oc_owner", "把原申请转我", NOW - 120, sender="app", sid="cli_odo")
        put("om_img", "oc_owner", "[图片]", NOW - 61, sid="ou_owner")
        put("om_t", "oc_owner", "看看这个单", NOW - 60, sid="ou_owner", parent="om_img")
        got = pending.pending(now=NOW)
        self.assertEqual([(p["reason"], p["replied"]["message_id"]) for p in got], [("owner_followup", "om_ask")])

    def test_reflect_reply_routes_to_its_job(self):
        """运营复盘、周报、早报预览也是先报主人：他引用哪条回，就接回哪个任务的对话"""
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        store.log_send(message_id="om_ops", chat_id="oc_owner", receive_id="oc_owner", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="odo.reflect.ops-review", asks=0, sent_at=NOW - 300, error=None)
        put("om_y", "oc_owner", "2 做成定时", NOW - 40, sid="ou_owner", parent="om_ops")
        self.assertEqual([p["reflect_job"] for p in pending.pending(now=NOW)], ["ops-review"])
        self.assertEqual(pending.reflect_job("odo.reflect.weekly-review.reply"), "weekly-review")
        self.assertEqual(pending.reflect_job("odo.reflect_reply"), "daily-reflect")
        self.assertIsNone(pending.reflect_job("crm.reply"))

    def test_overdue_notifies_once(self):
        put("om_1", "oc_c", "在吗，英国那单怎么样了", NOW - 25 * 60)
        sent = []
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            self.assertEqual(pending.check_overdue(now=NOW, notify=sent.append), ["om_1"])
            self.assertEqual(pending.check_overdue(now=NOW + 60, notify=sent.append), [])
        self.assertEqual(len(sent), 1)
        self.assertIn("张小雨", sent[0])
        self.assertIn("还没来拉过活", sent[0])
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": ""}):
            self.assertEqual(pending.check_overdue(now=NOW), [], "没配就不跑（Mac 上不开）")

    def test_overdue_skips_old_and_claimed_and_uses_heartbeat(self):
        sent = []
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            put("om_old", "oc_c", "你好", NOW - 4 * 3600)
            self.assertEqual(pending.check_overdue(now=NOW, notify=sent.append), [], "超出 Codex 的 3 小时窗口不报")
            put("om_2", "oc_c", "在吗", NOW - 30 * 60)
            store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, owner, attempts)
                                  VALUES('om_2','oc_c','codex.reply',?,?,?,'codex',0)""", (NOW - 1700, NOW - 800, NOW - 1600))
            self.assertEqual(pending.check_overdue(now=NOW, notify=sent.append), [], "Codex 认领过、判断不用回的不报")
            put("om_3", "oc_c", "还在吗", NOW - 25 * 60)
            store.set_meta("codex_heartbeat", {"at": NOW - 10})
            self.assertEqual(pending.check_overdue(now=NOW, notify=sent.append), ["om_3"])
        self.assertIn("Codex 代回在跑", sent[-1])


class TalkedElsewhereTest(unittest.TestCase):
    """刚在群里跟机器人说完，转头私聊被「在忙」排到半小时后"""
    T = int(datetime.datetime(2026, 12, 1, 10, 50, 20, tzinfo=BJ).timestamp())

    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "choice_cards"):
            store.db().execute(f"DELETE FROM {t}")
        self.patches = [mock.patch.dict(os.environ, {"ODO_BUSY": "1"}), mock.patch.object(people, "profile", return_value=prof())]
        for p in self.patches:
            p.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        store.register_chat("oc_g", "event", "group")
        put("om_1", "oc_c", "这些都在我俩的对话框里说", self.T)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def why(self):
        return pending.pending(now=self.T + 60)[0]["due_why"]

    def say(self, text, ago, chat="oc_g", **kw):
        store.log_send(**{**dict(message_id="om_s", chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type="text",
                                 content=json.dumps({"text": text}), flow="x", asks=0, sent_at=self.T - ago, error=None), **kw})

    def test_busy_by_default(self):
        self.assertEqual(self.why(), "busy")

    def test_mentioned_in_group(self):
        self.say('<at user_id="ou_he">她</at> 以后直接 @Odo', 360)
        self.assertEqual(self.why(), "talking")

    def test_replied_to_her_in_group(self):
        put("om_q", "oc_g", "@Odo 查下", self.T - 400)
        self.say("查好啦", 360, reply_to="om_q")
        self.assertEqual(self.why(), "talking")

    def test_clicked_card(self):
        store.db().execute("INSERT INTO choice_cards(message_id, chat_id, operator, chosen_at) VALUES('om_k','oc_g','ou_he',?)", (self.T - 100,))
        self.assertEqual(self.why(), "talking")

    def test_others_old_or_failed_do_not_count(self):
        self.say('<at user_id="ou_other">别人</at> 好', 360)
        self.say('<at user_id="ou_he">她</at> 好', 3000, message_id="om_s2")
        self.say('<at user_id="ou_he">她</at> 好', 300, message_id="om_s3", error="拦了")
        self.say('<at user_id="ou_he">她</at> 好', -30, message_id="om_s4")   # 她说完之后才发的不算
        self.assertEqual(self.why(), "busy")


class CodexReplyTest(unittest.TestCase):
    def test_due_at(self):
        now = datetime.datetime(2026, 11, 25, 10, 5, tzinfo=BJ)
        self.assertEqual(codexreply.due_at("daily 10:00", now), now.replace(minute=0))
        self.assertIsNone(codexreply.due_at("daily 11:00", now))
        self.assertIsNone(codexreply.due_at("once 2026-11-30 15:00", now))
        self.assertIsNotNone(codexreply.due_at("once 2026-11-25 09:00", now))
        self.assertIsNone(codexreply.due_at("every hour", now))
        # 11-25 是周三
        self.assertIsNotNone(codexreply.due_at("workdays 09:30", now))
        self.assertIsNone(codexreply.due_at("workdays 09:30", now.replace(day=28)), "周六不跑")
        self.assertIsNotNone(codexreply.due_at("weekly 周一,周三 10:00", now))
        self.assertIsNone(codexreply.due_at("weekly 周五 10:00", now))
        self.assertIsNotNone(codexreply.due_at("weekly wed 10:00", now))
        self.assertIsNone(codexreply.due_at("weekly 礼拜三 10:00", now), "不认识的写法不跑")

    def test_job_jitter(self):
        """定时任务不准点跑（主人 11-24 减少 AI 感）：同一天同一任务固定晚几分钟，exact: true 准点"""
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "a.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: a\nschedule: daily 10:00\nenabled: true\n---\nx")
        with open(os.path.join(d, "e.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: e\nschedule: daily 10:00\nexact: true\nenabled: true\n---\nx")
        at = datetime.datetime(2026, 11, 25, 10, 0, tzinfo=BJ)
        j = codexreply.job_jitter("a", at)
        self.assertEqual(j, codexreply.job_jitter("a", at), "同一天固定")
        self.assertTrue(0 <= j < 1200)
        from odo import systems
        with mock.patch.object(codexreply, "JOBS_DIR", d), mock.patch.object(systems, "job_dirs", return_value=[]), \
                mock.patch.dict(os.environ, {"ODO_JOB_JITTER_MIN": "20"}):  # 本机 OMS 副本里的任务不算进来
            names = lambda now: [m["name"] for m, _, _ in codexreply.due_jobs({"jobs": {}}, now)]
            self.assertEqual(names(at), ["e"] if j else ["a", "e"], "准点时只有 exact 的跑")
            got = codexreply.due_jobs({"jobs": {}}, at + datetime.timedelta(minutes=21))
            self.assertEqual(sorted(m["name"] for m, _, _ in got), ["a", "e"])
            self.assertEqual([t for m, _, t in got if m["name"] == "a"][0], at + datetime.timedelta(seconds=j))

    def test_due_jobs_runs_once_per_slot(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "a.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: a\nschedule: daily 10:00   # 北京时间\nenabled: true\n---\n跟进一下")
        with open(os.path.join(d, "b.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: b\nschedule: daily 09:00\nenabled: false\n---\n停了")
        now = datetime.datetime(2026, 11, 25, 10, 5, tzinfo=BJ)
        with mock.patch.object(codexreply, "JOBS_DIR", d), mock.patch.dict(os.environ, {"ODO_JOB_JITTER_MIN": "0"}), \
             mock.patch("odo.systems.job_dirs", return_value=[]):  # 不读各系统仓库里真的 odo/jobs（OMS 的 oms-group-watch）
            st = {"jobs": {}}
            jobs = codexreply.due_jobs(st, now)
            self.assertEqual([m["name"] for m, _, _ in jobs], ["a"])
            self.assertEqual(jobs[0][1], "跟进一下")
            st["jobs"]["a"] = jobs[0][2].isoformat()
            self.assertEqual(codexreply.due_jobs(st, now), [])
            self.assertEqual(codexreply.due_jobs({"jobs": {}}, now + datetime.timedelta(hours=13)), [], "错过太久等下一次")
            # 上班时间北京时间工作日 9:00–20:00（主人 12-01）：下班、周末不跑，anytime 的除外
            self.assertEqual(codexreply.due_jobs({"jobs": {}}, now.replace(hour=20, minute=10)), [], "20:00 下班了")
            self.assertEqual(codexreply.due_jobs({"jobs": {}}, now.replace(day=29)), [], "周日不跑")
            with open(os.path.join(d, "c.md"), "w", encoding="utf-8") as f:
                f.write("---\nname: c\nschedule: daily 18:00\nanytime: true\n---\n下班也跑")
            self.assertEqual([m["name"] for m, _, _ in codexreply.due_jobs({"jobs": {}}, now.replace(hour=20, minute=10))], ["c"])

    def test_claim_run_reports_unclean_exit(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(codexreply, "DATA", d):
            self.assertIsNone(codexreply.claim_run(), "第一次起来没有旧记录")
            codexreply.release_run()
            self.assertIsNone(codexreply.claim_run(), "上次正常退出删了记录")
            with open(os.path.join(d, "running.json"), "w") as f:
                json.dump({"pid": 999999, "started": "2026-11-24T15:20:12+08:00"}, f)  # 断电：留下记录、进程已经没了
            self.assertEqual(codexreply.claim_run()["started"], "2026-11-24T15:20:12+08:00")
            with open(os.path.join(d, "running.json"), "w") as f:
                json.dump({"pid": os.getppid(), "started": "x"}, f)  # 另一个还活着
            with self.assertRaises(SystemExit):
                codexreply.claim_run()

    def test_thread_name(self):
        self.assertEqual(codexreply.thread_name("回复", "张小雨（Hazel）"), "odo--回复--张小雨（Hazel）")
        self.assertEqual(codexreply.thread_name("定时", "a--b"), "odo--定时--a-b")
        self.assertEqual(codexreply.thread_name("测试", "x", "11-24"), "odo--测试--x--11-24")

    def test_prompt_and_result(self):
        item = {"chat_id": "oc_c", "open_id": "ou_he", "name": "张小雨", "function": "运营", "tier": "pinned", "route": "crm",
                "reason": "crm", "last_message_id": "om_2", "last_at": "11-24 15:08:49", "waiting_sec": 30,
                "new": [{"message_id": "om_1", "at": "11-24 15:08:20", "text": "帮我查下", "parent_id": "om_o"},
                        {"message_id": "om_2", "at": "11-24 15:08:49", "text": "英国的", "parent_id": None}],
                "recent": [{"who": "Odo", "at": "11-24 15:00:00", "text": "单号是多少？", "message_id": "om_o"}]}
        p = codexreply.build_prompt(item)
        self.assertIn("codex/handbook.md", p)
        self.assertIn("om_1，引用 om_o", p)
        self.assertIn("ODO_OWNER=codex", p)
        self.assertIn("被拦（退出码 4）", codexreply.build_prompt(item, dry=True))
        self.assertIn("多想一步", p)
        self.assertEqual(codexreply._result("查过了\n结果：已回复 已告诉她单号"), "已回复")
        r = codexreply.build_prompt(dict(item, reason="reflect", chat_id="oc_owner"))
        self.assertIn("daily-reflect", r)
        self.assertNotIn("多想一步", r)

    def test_background_open_items_and_recent_runs(self):
        """主人 11-24 三步之二：提示里带上这个人的在办和这周办过的事"""
        d = tempfile.mkdtemp()
        md = os.path.join(d, "在办.md")
        with open(md, "w", encoding="utf-8") as f:
            f.write("# 在办\n\n## 星环资料 —— 等阿宁\n\n- 运营：Hazel。\n\n## 支架三单\n\n- 运营：阿澄。\n")
        self.assertEqual(codexreply._name_keys("张小雨（Hazel）"), ["张小雨", "Hazel"])
        got = codexreply.open_items("张小雨（Hazel）", path=md)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].startswith("## 星环资料"))
        # 12-08：巡查、对账整轮记录不带；只给最后记的几段
        with open(md, "a", encoding="utf-8") as f:
            f.write("\n## 12-07 样品对账（周五复盘）\n\n- Hazel 名下 30 单……\n")
            f.write("".join(f"\n## 第 {i} 件\n\n- Hazel 的事\n" for i in range(8)))
        got = codexreply.open_items("张小雨（Hazel）", path=md)
        self.assertEqual(len(got), codexreply.OPEN_ITEMS_MAX)
        self.assertTrue(got[-1].startswith("## 第 7 件"))
        self.assertFalse(any("对账" in x for x in got))
        runs = os.path.join(d, "runs.jsonl")
        now = datetime.datetime.now(BJ)
        with open(runs, "w", encoding="utf-8") as f:
            for days, cid, final in ((1, "oc_c", "…\n结果：已回复 报了单号"), (10, "oc_c", "结果：已回复 太早"), (1, "oc_x", "结果：已回复 别人")):
                f.write(json.dumps({"kind": "reply", "chat_id": cid, "final": final,
                                    "at": (now - datetime.timedelta(days=days)).isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
        rows = codexreply.recent_runs("oc_c", path=runs)
        self.assertEqual(len(rows), 1)
        self.assertIn("报了单号", rows[0])
        self.assertIsNone(codexreply._result("没写"))


if __name__ == "__main__":
    unittest.main()


class CommitNotesTest(unittest.TestCase):
    """Codex 自记的在办 / 学到的自动提交：只交这两份，别的会话暂存的不带进来"""

    def test_commits_only_notes(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            g = lambda *a: subprocess.run(["git", *a], cwd=d, capture_output=True, text=True, check=True).stdout
            g("init", "-q")
            g("config", "user.email", "t@example.com")
            g("config", "user.name", "t")
            os.makedirs(os.path.join(d, "codex", "jobs"))
            for p in ("codex/notes.md", "codex/learned.md", "codex/jobs/a.md", "other.txt"):
                with open(os.path.join(d, p), "w", encoding="utf-8") as f:
                    f.write("v1\n")
            g("add", "-A")
            g("commit", "-qm", "init")
            self.assertFalse(codexreply.commit_notes("没改", root=d))
            with open(os.path.join(d, codexreply.NOTES[0]), "a", encoding="utf-8") as f:
                f.write("新的一项\n")
            with open(os.path.join(d, "other.txt"), "a", encoding="utf-8") as f:
                f.write("别的会话的改动\n")
            g("add", "other.txt")
            with mock.patch.object(codexreply, "log"):
                self.assertTrue(codexreply.commit_notes("回 某人 之后", root=d))
            files = g("show", "--name-only", "--format=", "HEAD").split()
            self.assertEqual(len(files), 1)
            self.assertIn("notes.md", g("-c", "core.quotepath=false", "show", "--name-only", "--format=", "HEAD"))
            self.assertIn("other.txt", g("diff", "--cached", "--name-only"))  # 别人暂存的原样留着
            # Codex 新建的定时任务、SOP 草稿（未跟踪文件）也一起交
            os.makedirs(os.path.join(d, "codex", "sop-drafts"))
            for p in ("codex/jobs/new.md", "codex/sop-drafts/样品.md"):
                with open(os.path.join(d, p), "w", encoding="utf-8") as f:
                    f.write("x\n")
            with mock.patch.object(codexreply, "log"):
                self.assertTrue(codexreply.commit_notes("建任务", root=d))
            files = g("-c", "core.quotepath=false", "show", "--name-only", "--format=", "HEAD").split()
            self.assertEqual(sorted(files), ["codex/jobs/new.md", "codex/sop-drafts/样品.md"])
            self.assertIn("other.txt", g("diff", "--cached", "--name-only"))
            # 新装的还没收录能力，.agents/skills 是空目录：git 不认这个路径，不能连累别的也交不上
            os.makedirs(os.path.join(d, ".agents", "skills"))
            with open(os.path.join(d, "codex/jobs/new.md"), "a", encoding="utf-8") as f:
                f.write("y\n")
            with mock.patch.object(codexreply, "log"):
                self.assertTrue(codexreply.commit_notes("有空目录", root=d))
            self.assertEqual(g("show", "--name-only", "--format=", "HEAD").split(), ["codex/jobs/new.md"])
            # 目录还在、里面的文件都删了：删除也要交上
            os.remove(os.path.join(d, "codex/jobs/a.md"))
            os.remove(os.path.join(d, "codex/jobs/new.md"))
            with mock.patch.object(codexreply, "log"):
                self.assertTrue(codexreply.commit_notes("任务删光了", root=d))
            self.assertEqual(sorted(g("show", "--name-only", "--format=", "HEAD").split()), ["codex/jobs/a.md", "codex/jobs/new.md"])


class ReplyDelayTest(unittest.TestCase):
    """对方说完等一会儿再接，每条不一样"""
    def test_delay_in_range_and_varies(self):
        from odo import codexreply
        ds = {codexreply.reply_delay(f"om_{i}") for i in range(50)}
        self.assertTrue(all(20 <= d <= 75 for d in ds))
        self.assertGreater(len(ds), 10)
        self.assertEqual(codexreply.reply_delay("om_x"), codexreply.reply_delay("om_x"), "同一条固定")


class TakeoverTest(unittest.TestCase):
    """被接管的私聊 Codex 不回，只给接管的会话"""
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        self.prof = mock.patch.object(people, "profile", return_value=prof())
        self.prof.start()
        put("om_1", "oc_c", "在吗", NOW - 120)

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def ids(self, **kw):
        return [p["chat_id"] for p in pending.pending(now=NOW, **kw)]

    def test_takeover(self):
        self.assertEqual(self.ids(), ["oc_c"])
        store.set_meta("takeover:oc_c", {"owner": "claude", "until": NOW + 3600})
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.ids(takeover="claude"), ["oc_c"])
        self.assertEqual([t["chat_id"] for t in pending.takeovers(NOW)], ["oc_c"])

    def test_retired_temporary_takeovers_no_longer_count(self):
        """12-09：Claude 会话直接找人后自动占住私聊、开发暂停回复都删了，发版时库里没到期的旧记录不算接管"""
        for old in ("claude-auto", "dev"):
            store.set_meta("takeover:oc_c", {"owner": old, "until": NOW + 3600, "by": "local_x"})
            self.assertIsNone(pending.takeover_owner("oc_c", NOW))
            self.assertEqual(self.ids(), ["oc_c"], "Codex 照常回他")
            self.assertEqual(pending.takeovers(NOW), [])

    def test_expired_goes_back(self):
        store.set_meta("takeover:oc_c", {"owner": "claude", "until": NOW - 1})
        self.assertEqual(self.ids(), ["oc_c"])
        self.assertEqual(self.ids(takeover="claude"), [])

    def test_overdue_reports_taken_over_chat(self):
        store.set_meta("takeover:oc_c", {"owner": "claude", "until": NOW + 3600})
        store.db().execute("DELETE FROM messages")
        put("om_2", "oc_c", "在吗，原理再讲讲", NOW - 25 * 60)
        put("om_3", "oc_c", "还有图吗", NOW - 24 * 60)
        sent = []
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            pending.check_overdue(now=NOW, notify=sent.append)
        self.assertEqual(len(sent), 1)
        self.assertIn("claude 接管", sent[0])


class AwareTest(unittest.TestCase):
    """小禾 09:31 提了新要求，Claude 09:32 正好发上一个问题的配图，
    图把新要求盖掉，Codex 和接管任务都没接。Odo 之后说的话要看到了那条才算回了它（store.aware_of）"""
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "deferred_sends"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        self.prof = mock.patch.object(people, "profile", return_value=prof())
        self.prof.start()
        put("om_old", "oc_c", "原理讲讲", NOW - 600)
        self.send("om_a", NOW - 540, owner="claude", reply_to="om_old")
        put("om_new", "oc_c", "那帮我写一份 HTML 报告", NOW - 300)

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def send(self, mid, at, owner=None, reply_to=None, flow="odo.reply"):
        store.log_send(message_id=mid, chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow=flow, asks=0, sent_at=at, error=None, owner=owner, reply_to=reply_to)

    def ids(self):
        return [p["last_message_id"] for p in pending.pending(now=NOW)]

    def test_send_right_after_without_seeing_does_not_cover(self):
        self.send("om_img", NOW - 247, owner="claude")  # 53 秒后的配图，没回这条
        got = pending.pending(now=NOW)
        self.assertEqual([p["last_message_id"] for p in got], ["om_new"])
        self.assertEqual([n["message_id"] for n in got[0]["new"]], ["om_new"], "新消息从 Odo 上一次回话之后算")

    def test_backend_notification_does_not_cover(self):
        self.send("om_card", NOW - 100, owner=None, flow="crm.notify")
        self.assertEqual(self.ids(), ["om_new"], "CRM 后台的通知不是在回他")

    def test_reply_to_or_claim_or_late_send_covers(self):
        self.send("om_r", NOW - 290, owner="codex", reply_to="om_new")
        self.assertEqual(self.ids(), [])

    def test_claimed_by_sender_covers(self):
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, owner, attempts)
                              VALUES('om_new','oc_c','x',?,?,?,'codex',0)""", (NOW - 280, NOW + 300, NOW - 250))
        self.send("om_r", NOW - 250, owner="codex")
        self.assertEqual(self.ids(), [])

    def test_send_long_after_covers(self):
        self.send("om_r", NOW - 300 + store.AWARE_GAP, owner="claude")
        self.assertEqual(self.ids(), [])

    def test_frontdesk_greeting_covers(self):
        self.send("om_fd", NOW - 280, owner=None, flow="odo.frontdesk.greet")
        self.assertEqual(self.ids(), [])

    def test_frontdesk_greeting_quoting_earlier_msg_does_not_cover(self):
        """对方连发「hi」「你为什么不秒回」，前台招呼引用「hi」、晚于第二句发出，第二句不算回过"""
        put("om_hi", "oc_c", "hi", NOW - 310)
        self.send("om_fd", NOW - 280, owner=None, flow="odo.frontdesk", reply_to="om_hi")
        self.assertEqual(self.ids(), ["om_new"])

    def test_find_taken_ignores_unaware_send(self):
        from odo import send
        self.send("om_img", NOW - 247, owner="claude")
        self.assertIsNone(send.find_taken("oc_c", me="codex", now=NOW), "别的会话没看到这条就发的不拦")
        self.send("om_r", NOW - 100, owner="claude", reply_to="om_new")
        self.assertEqual(send.find_taken("oc_c", me="codex", now=NOW)["message_id"], "om_r")


class MidRunTest(unittest.TestCase):
    """对方 14:50 问折扣：机器人那一轮 14:48 开跑，14:53 发的是上一件事，晚了 162 秒被算成看过了，
    她 15:43 来催才发现。代回的那一轮开跑之后才来的消息，这一轮发什么都不算在回它（store.run_blind）"""
    def setUp(self):
        from odo import runs
        for t in ("sends", "messages", "meta", "typing", "chats", "deferred_sends"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        self.prof = mock.patch.object(people, "profile", return_value=prof())
        self.prof.start()
        put("om_1", "oc_c", "头图没发我位置", NOW - 600)
        self.claim("om_1", NOW - 560)
        self.run_("r_1", NOW - 560)
        put("om_2", "oc_c", "TreeRoot Pro 独立站打几折", NOW - 400)

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def run_(self, rid, at):
        from odo import runs
        runs.db().execute("INSERT INTO agent_runs(id, started_at) VALUES(?,?)", (rid, at))

    def claim(self, mid, at):
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, owner, attempts)
                              VALUES(?,?,?,?,?,?,?,0)""", (mid, "oc_c", "codex.reply", at, at + 900, at + 300, "codex"))

    def send(self, mid, at, run=None, reply_to=None):
        store.log_send(message_id=mid, chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.reply", asks=0, sent_at=at, error=None, owner="codex", reply_to=reply_to, run_id=run)

    def got(self):
        return [(p["last_message_id"], [n["message_id"] for n in p["new"]]) for p in pending.pending(now=NOW)]

    def test_late_send_of_earlier_run_does_not_cover(self):
        self.send("om_a", NOW - 230, run="r_1")
        self.assertEqual(self.got(), [("om_2", ["om_2"])])

    def test_without_run_keeps_old_rule(self):
        self.send("om_a", NOW - 230)
        self.assertEqual(self.got(), [], "旧的发送记录没有 run_id，照 120 秒算")

    def test_reply_to_or_later_run_covers(self):
        self.send("om_a", NOW - 230, run="r_1", reply_to="om_2")
        self.assertEqual(self.got(), [], "那一轮自己翻到了，引用着回的")
        store.db().execute("DELETE FROM sends")
        self.run_("r_2", NOW - 200)
        self.send("om_b", NOW - 150, run="r_2")
        self.assertEqual(self.got(), [], "后来开跑的那轮看得到它")

    def test_todo_run_send_does_not_cover(self):
        """对方 14:34 问承重，14:37 某件在办那轮往她私聊发了回填卡，被算成看过了"""
        from odo import runs
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, agent) VALUES('r_t','oc_c','',?, 'todo')", (NOW - 350,))
        self.send("om_card", NOW - 200, run="r_t")
        self.assertEqual([m for m, _ in self.got()], ["om_2"], "在办那轮开场不给她新来的话")
        self.send("om_r", NOW - 150, run="r_t", reply_to="om_2")
        self.assertEqual(self.got(), [], "它引用着回了，算接住")

    def test_two_messages_around_a_send_are_both_new(self):
        self.send("om_a", NOW - 230, run="r_1")
        put("om_3", "oc_c", "再问下持续多久", NOW - 200)
        self.assertEqual(self.got(), [("om_3", ["om_2", "om_3"])])

    def test_thanks_after_does_not_hide_it(self):
        self.send("om_a", NOW - 230, run="r_1")
        put("om_3", "oc_c", "谢谢", NOW - 200)
        self.assertEqual(self.got(), [("om_2", ["om_2", "om_3"])])

    def test_thanks_alone_stays_quiet(self):
        store.db().execute("DELETE FROM messages WHERE message_id='om_2'")
        self.send("om_a", NOW - 230, run="r_1", reply_to="om_1")
        put("om_3", "oc_c", "谢谢", NOW - 200)
        self.assertEqual(self.got(), [])

    def test_claimed_then_done_is_not_picked_again(self):
        self.send("om_a", NOW - 230, run="r_1")
        self.claim("om_2", NOW - 220)
        put("om_3", "oc_c", "谢谢", NOW - 200)
        self.assertEqual(self.got(), [], "已经认领看过（不用回），不因为后面一句谢谢再翻出来")

    def test_queued_reply_of_earlier_run_does_not_cover(self):
        store.db().execute("INSERT INTO deferred_sends(cmd, to_id, chat_id, created_at, due_at, run_id, status) VALUES('send-note','oc_c','oc_c',?,?,'r_1','queued')", (NOW - 230, NOW + 60))
        self.assertEqual([x[0] for x in self.got()], ["om_2"])

    def test_send_records_the_run(self):
        with mock.patch.dict(os.environ, {"ODO_HUB_RUN": "r_9"}):
            store.log_send(message_id="om_z", chat_id="oc_c", sent_at=NOW)
        self.assertEqual(store.db().execute("SELECT run_id FROM sends WHERE message_id='om_z'").fetchone()[0], "r_9")

    def test_prompt_says_what_odo_said_after(self):
        self.send("om_a", NOW - 230, run="r_1")
        put("om_a", "oc_c", "找到素材盘位置啦", NOW - 230, sender="app", sid="cli")
        item = pending.pending(now=NOW)[0]
        self.assertIn("已经答到的别再说", "\n".join(codexreply.overlap_lines(item)))
        self.assertEqual(codexreply.overlap_lines({"new": [{"message_id": "x"}], "recent": [{"message_id": "x", "who": "对方"}]}), [])

class OtherRunTest(unittest.TestCase):
    """对方 17:08:42「这是老款，先问他，再寄」：她那轮 17:05 开跑、17:13 看到并暂停了整票，只静默认领没回话；
    处理另一位同事消息的两轮 17:08:55、17:11:09 往她私聊发了别的事。这两条都不算回她，待回要补接，兜底要提醒"""
    T = NOW - 1500   # 17:08:42

    def setUp(self):
        from odo import runs
        for t in ("sends", "messages", "meta", "typing", "chats", "deferred_sends", "emotions", "msg_reactions"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner", "ODO_OVERDUE_MIN": "20"})
        self.env.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        self.prof = mock.patch.object(people, "profile", return_value=prof())
        self.prof.start()
        put("om_1704", "oc_c", "Richi的，一起寄哦", self.T - 274)
        self.run_("r_he", "oc_c", "om_1704", self.T - 203)
        self.run_("r_w1", "oc_w", "om_w1", self.T - 220)
        self.run_("r_w2", "oc_w", "om_w2", self.T + 87)
        self.send("om_card", self.T - 44, "r_he", reply_to="om_1704")
        put("om_1708", "oc_c", "哦等下，MT-44是老款，我先邮件问他，他回复了我告诉你再寄", self.T)
        self.send("om_dunna", self.T + 13, "r_w1", reply_to="om_0")
        self.send("om_hws", self.T + 147, "r_w2", reply_to="om_00")

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def run_(self, rid, chat, mid, at):
        from odo import runs
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at) VALUES(?,?,?,?)", (rid, chat, mid, at))

    def send(self, mid, at, run, reply_to=None):
        store.log_send(message_id=mid, chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.reply", asks=0, sent_at=at, error=None, owner="codex", reply_to=reply_to, run_id=run)

    def claim(self, mid, at, run=None):
        store.db().execute("""INSERT OR REPLACE INTO typing(message_id, chat_id, flow, started_at, expires_at, owner, attempts, run_id)
                              VALUES(?,?,?,?,?,?,0,?)""", (mid, "oc_c", "crm.reply", at, at + 300, "codex", run))

    def end(self, rid, result="已回复"):
        from odo import runs
        runs.end(rid, code=0, result=result)

    def ids(self):
        return [p["last_message_id"] for p in pending.pending(now=NOW)]

    def test_sends_of_other_peoples_runs_do_not_cover(self):
        self.assertEqual(self.ids(), ["om_1708"])

    def test_silent_claim_of_one_run_does_not_cover_for_others(self):
        self.claim("om_1708", self.T + 341, "r_he")
        self.end("r_he")
        self.assertEqual(self.ids(), ["om_1708"])

    def test_run_end_releases_silent_claim_only(self):
        self.claim("om_1708", NOW - 60, "r_he")
        self.assertEqual(self.ids(), [], "这一轮还在跑，先不补接")
        self.end("r_he")
        self.assertEqual(self.ids(), ["om_1708"])
        self.claim("om_1708", NOW - 60, "r_he")
        store.db().execute("UPDATE typing SET emoji='Typing'")
        self.end("r_he")
        self.assertEqual(self.ids(), [], "亮着处理中表情的不动")

    def test_reply_or_send_after_own_claim_covers(self):
        self.send("om_r", self.T + 350, "r_he", reply_to="om_1708")
        self.assertEqual(self.ids(), [])
        store.db().execute("DELETE FROM sends WHERE message_id='om_r'")
        self.claim("om_1708", self.T + 341, "r_he")
        self.send("om_r", self.T + 350, "r_he")
        self.end("r_he")
        self.assertEqual(self.ids(), [], "认领之后同一轮发的，算回了它")

    def test_emoji_ack_covers(self):
        store.db().execute("INSERT INTO emotions(message_id, pure) VALUES('om_1708', 1)")
        self.assertEqual(self.ids(), [])

    def test_run_for_this_message_covers_right_away(self):
        self.run_("r_next", "oc_c", "om_1708", self.T + 400)
        self.send("om_r", self.T + 410, "r_next")
        self.assertEqual(self.ids(), [])

    def test_overdue_reports_claim_without_reply(self):
        self.claim("om_1708", self.T + 341, "r_he")
        self.end("r_he")
        self.assertFalse(pending._claimed_ever("om_1708"))
        self.assertEqual(pending.check_overdue(now=NOW, notify=lambda t: None), ["om_1708"])

    def overdue_after(self, result):
        self.run_("r_next", "oc_c", "om_1708", self.T + 400)
        self.claim("om_1708", self.T + 400)
        store.db().execute("UPDATE typing SET stopped_at=?, stop_reason='manual'", (self.T + 500,))
        self.end("r_next", result)
        sent = []
        return pending.check_overdue(now=NOW, notify=sent.append), sent

    def test_overdue_reports_false_replied(self):
        ids, sent = self.overdue_after("已回复 张小雨")
        self.assertEqual(ids, ["om_1708"])
        self.assertIn("没查到回这条的消息", sent[0])

    def test_overdue_quiet_when_other_run_replied_during_this_run(self):
        """她说「已调」：她那轮开跑后，别人那轮往她私聊追问了还差的（引用的是更早那条），她这轮记「已回复」没再发，不该报"""
        self.run_("r_next", "oc_c", "om_1708", self.T + 400)
        self.claim("om_1708", self.T + 400)
        self.send("om_ask", self.T + 420, "r_w2", reply_to="om_00")
        store.db().execute("UPDATE typing SET stopped_at=?, stop_reason='manual'", (self.T + 500,))
        self.end("r_next", "已回复 张小雨")
        from odo import runs
        runs.db().execute("UPDATE agent_runs SET ended_at=? WHERE id='r_next'", (self.T + 500,))
        self.assertEqual(pending.check_overdue(now=NOW, notify=lambda t: None), [])
        runs.db().execute("UPDATE agent_runs SET ended_at=? WHERE id='r_next'", (self.T + 410,))
        store.db().execute("DELETE FROM meta")
        self.assertEqual(pending.check_overdue(now=NOW, notify=lambda t: None), ["om_1708"], "这一轮跑完之后才发的不算")

    def test_overdue_quiet_when_judged_no_reply(self):
        self.assertEqual(self.overdue_after("不用回")[0], [])

    def test_start_records_the_run(self):
        from odo import reactions
        with mock.patch.dict(os.environ, {"ODO_HUB_RUN": "r_9", "ODO_OWNER": "codex"}):
            reactions.start("om_1708", "oc_c", silent=True)
        self.assertEqual(store.db().execute("SELECT run_id FROM typing WHERE message_id='om_1708'").fetchone()[0], "r_9")


class AbilityIndexTest(unittest.TestCase):
    def test_lists_exported_skills(self):
        """11-26 Codex 先说做不到、后来又做到：每次回话把已收录能力清单摆进提示"""
        import tempfile as _t
        from odo import codexreply
        root = _t.mkdtemp()
        d = os.path.join(root, ".agents", "skills", "odo-order-ship")
        os.makedirs(d)
        open(os.path.join(d, "SKILL.md"), "w").write('---\nname: odo-order-ship\ndescription: "建单、配货、取号（Odo 能力 · CRM）"\n---\n正文')
        self.assertEqual(codexreply.ability_index(root), ["- odo-order-ship：建单、配货、取号（Odo 能力 · CRM）"])
        self.assertEqual(codexreply.ability_index(os.path.join(root, "nope")), [])


class HandbookDeltaTest(unittest.TestCase):
    def test_unchanged_changed_and_unknown(self):
        """续接时不再每轮重读整本手册：没改说不用读，改了只贴改动"""
        import tempfile as _t
        from odo import codexreply
        root = _t.mkdtemp()
        os.makedirs(os.path.join(root, "codex"))
        hb = os.path.join(root, "codex", "handbook.md")
        open(hb, "w").write("第一条\n第二条\n")
        r1 = codexreply.handbook_rev(root)
        self.assertIn("不用重读", codexreply.handbook_delta(r1, root)[0])
        open(hb, "w").write("第一条\n第二条改了\n")
        d = codexreply.handbook_delta(r1, root)
        self.assertIn("只改了", d[0])
        self.assertIn("+第二条改了", d[1])
        self.assertIn("先重读", codexreply.handbook_delta(None, root)[0])
        open(hb, "w").write("x\n" * 5000)
        self.assertIn("改了不少", codexreply.handbook_delta(r1, root)[0])


class OffHoursNoticeTest(unittest.TestCase):
    """主人 12-01：下班后来的正事，前台当场说「下班啦，明早第一件就帮你弄～很急的话说一声，我加班帮你做」。
    提示本身不算回了他（上班照样接）、不算正聊着（不然半夜就叫代回）；他回要 / 急就当场办，回「好的」「不急」就到点办"""
    T = int(datetime.datetime(2026, 12, 1, 20, 26, tzinfo=BJ).timestamp())   # 周二 20:26，下班后

    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "deferred_sends"):
            store.db().execute(f"DELETE FROM {t}")
        self.patches = [mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                        mock.patch.object(people, "profile", return_value=prof())]
        for p in self.patches:
            p.start()
        store.register_chat("oc_c", "event", "p2p", "ou_he")
        put("om_req", "oc_c", "两款样品申请领用，复制以前到办公室的领用单就行", self.T)
        store.log_send(message_id="om_note", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow=store.OFFHOURS_FLOW, asks=0, sent_at=self.T + 40, error=None, reply_to="om_req")
        put("om_note", "oc_c", "我下班啦，明早上班第一件就帮你弄～很急的话跟我说一声，我加班帮你做", self.T + 40, sender="app", sid="cli")

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def got(self, now):
        return pending.pending(now=now)

    def test_notice_alone_waits_till_morning(self):
        g = self.got(self.T + 120)
        self.assertEqual(len(g), 1, "提示不算回了他")
        self.assertEqual(g[0]["last_message_id"], "om_req")
        self.assertEqual(g[0]["due_why"], "morning", "提示不算正聊着")

    def test_says_urgent_or_yes_is_overtime(self):
        put("om_yes", "oc_c", "要的，帮我弄下吧", self.T + 300)
        g = self.got(self.T + 400)
        self.assertEqual((g[0]["last_message_id"], g[0]["due_why"]), ("om_yes", "overtime"))
        self.assertIn("om_req", [m["message_id"] for m in g[0]["new"]], "提示前那件事也在新消息里")

    def test_not_urgent_waits(self):
        put("om_no", "oc_c", "不急，明天弄就行", self.T + 300)
        self.assertEqual(self.got(self.T + 400)[0]["due_why"], "morning")

    def test_ok_after_notice_keeps_request(self):
        put("om_ok", "oc_c", "好的", self.T + 300)
        g = self.got(self.T + 400)
        self.assertEqual([x["due_why"] for x in g], ["morning"], "回了「好的」，那件事到点照样办")
        self.assertIn("om_req", [m["message_id"] for m in g[0]["new"]])


class ReactionTest(unittest.TestCase):
    """机器人私聊问了他、他只贴了个表情，按消息算的待回看不到。
    挂在办的提问由 todos._wake_p2p_reacted 叫醒，这里管没挂的"""

    setUp_base, tearDown = PendingTest.setUp, PendingTest.tearDown

    def setUp(self):
        self.setUp_base()
        for t in ("msg_reactions", "todos", "todo_logs"):
            store.db().execute(f"DELETE FROM {t}")
        # 上班时间（北京 12-15 周二 15:00）
        self.now = int(datetime.datetime(2026, 12, 15, 15, 0, tzinfo=BJ).timestamp())

    def ask(self, mid="om_q", text="刷新后右侧能看到订单详情了吗？", asks=1, owner="codex", cid="oc_c", ago=300):
        store.log_send(message_id=mid, chat_id=cid, receive_id=cid, receive_id_type="chat_id", msg_type="text",
                       content=json.dumps({"text": text}), flow="crm.x", asks=asks, sent_at=self.now - ago, error=None, owner=owner)
        put(mid, cid, text, self.now - ago, sender="app", sid="cli_odo")

    def react(self, emoji="Yes", mid="om_q", ago=120, who="ou_he"):
        store.set_reaction(mid, emoji, "user", who, action_time=(self.now - ago) * 1000)

    def test_reaction_on_question_becomes_pending(self):
        self.ask()
        self.react(ago=5)
        self.assertEqual(pending.pending(now=self.now), [], "刚点，等他停一下")
        got = pending.pending(now=self.now + 60)
        self.assertEqual(len(got), 1)
        it = got[0]
        self.assertTrue(it["by_reaction"])
        self.assertEqual(it["last_message_id"], "om_q")
        self.assertEqual(it["reacted"][0]["emoji"], "Yes")
        self.assertIn("可以", it["new"][0]["text"])
        r = codexreply.build_prompt(dict(it, name="张小雨"))
        self.assertIn("没打字", r)
        self.assertIn("订单详情", r)
        self.assertIn("不为一个表情回「收到」", r)

    def test_statement_needs_negative_emoji(self):
        self.ask(text="已经帮你提交了", asks=0)
        self.react("THUMBSUP")
        self.assertEqual(pending.pending(now=self.now), [], "「办好了」上点个赞：不用接")
        self.react("CrossMark", ago=100)
        self.assertEqual([g["emoji"] for g in pending.pending(now=self.now)[0]["reacted"]], ["CrossMark"])

    def test_request_without_question_mark_counts(self):
        """「帮我点一下～点完我接着查」上点 OK，也是在回答"""
        self.ask(text="17track 弹了验证，帮我点一下～点完我接着查", asks=0)
        self.react("OK")
        it = pending.pending(now=self.now)[0]
        self.assertTrue(it["reacted"][0]["request"])
        self.assertIn("你请他做件事", "\n".join(codexreply._history_lines(it)))
        for t in ("发完我跟你说一声", "以后直接说“帮我发货”就行", "辛苦你帮忙拿过去啦", "他还没回我，我再问问"):
            self.assertFalse(pending.is_request(t), t)
        for t in ("麻烦你建个群，把她拉进去", "调好了直接回我一声就行", "麻烦按这张单上架哈"):
            self.assertTrue(pending.is_request(t), t)

    def test_handled_or_tracked_reactions_are_skipped(self):
        self.ask()
        self.react()
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, owner, attempts, stopped_at)
                              VALUES('om_q','oc_c','codex.reply',?,?,'codex',0,?)""", (self.now - 100, self.now + 900, self.now - 50))
        self.assertEqual(pending.pending(now=self.now), [], "代回认领过这条")
        store.db().execute("DELETE FROM typing")
        store.db().execute("INSERT INTO todos(title, status, asked, created_at) VALUES('问刷新', 'open', '[\"om_q\"]', ?)", (self.now - 400,))
        self.assertEqual(pending.pending(now=self.now), [], "挂在办的由在办叫醒")
        store.db().execute("UPDATE todos SET status='done', asked=NULL")
        store.db().execute("INSERT INTO todo_logs(todo_id, at, text) VALUES(1, ?, 'x 给 om_q 私聊贴了表情 Yes（YES）')", (self.now - 60,))
        self.assertEqual(pending.pending(now=self.now), [], "在办已经知道这个表情，收尾了也不再叫")
        store.db().execute("DELETE FROM todos")
        store.db().execute("DELETE FROM todo_logs")
        self.assertEqual(len(pending.pending(now=self.now)), 1)
        store.log_send(message_id="om_r", chat_id="oc_c", receive_id="oc_c", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="crm.x", asks=0, sent_at=self.now - 30, error=None, owner="codex", reply_to="om_q")
        self.assertEqual(pending.pending(now=self.now), [], "Odo 引用那条接着说了")

    def test_claude_session_send_not_ours(self):
        self.ask(owner="local_abc")
        self.react()
        self.assertEqual(pending.pending(now=self.now), [])

    def test_typed_after_reacting_goes_with_message(self):
        self.ask()
        self.react(ago=200)
        put("om_m", "oc_c", "另外帮我查下 英国那单", self.now - 100)
        got = pending.pending(now=self.now)
        self.assertEqual([it["last_message_id"] for it in got], ["om_m"], "不单起一条")
        self.assertFalse(got[0].get("by_reaction"))
        self.assertEqual(got[0]["reacted"][0]["message_id"], "om_q")
        self.assertIn("贴了 Yes", "\n".join(codexreply._history_lines(got[0])))

    def test_owner_reaction_goes_to_owner_followup(self):
        store.register_chat("oc_owner", "env", "p2p", "ou_owner")
        self.ask(mid="om_o", text="要不要发给小唐？", cid="oc_owner")
        self.react(mid="om_o", who="ou_owner")
        got = pending.pending(now=self.now)
        self.assertEqual([(it["reason"], it["replied"]["message_id"]) for it in got], [("owner_followup", "om_o")])
        self.assertIn("贴了表情", codexreply.build_prompt(dict(got[0], name="主人")))
