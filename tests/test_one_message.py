"""替人找同一个人办同一件事，对方那边只留一条写全的（onemessage.py）。人名单号全编。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from odo import __main__ as cli  # noqa: E402
from odo import onemessage, runs, send, store, todos  # noqa: E402

NOW = 1_800_000_000
V1 = "帮 Jia 说一声～越南这票 CG-2031 批下来后，麻烦你安排一下快递"
V2 = "刚才那票还要加 QA002 和 QA081 各 1 件，先别单独发"
FULL = ("帮 Jia 说一声～越南客户 mimi 这次一共寄 4 款，分两张申请：CG-2031 是前两款，CG-2032 是 QA002 和 QA081 各 1 件。"
        "批下来麻烦你安排快递，怎么发你定就好")


class FakeClient:
    def __init__(self):
        self.sent, self.edits, self.recalls, self.read = [], [], [], set()

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        om = f"om_new{len(self.sent) + 1}"
        self.sent.append((to, content))
        return {"message_id": om, "chat_id": "oc_zi", "msg_type": msg_type, "create_time": str(store.now() * 1000), "sender": {"sender_type": "app"}}

    def edit_message(self, om, msg_type, content):
        self.edits.append((om, content))

    def recall_message(self, om):
        self.recalls.append(om)

    def read_users(self, om):
        return [{"user_id": "ou_zi", "timestamp": NOW * 1000}] if om in self.read else []

    def get_message(self, om):
        return None


class OneMessageTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats", "todos", "todo_logs", "users", "msg_reads", "msg_reactions"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        for k, n in (("jia", "季甲（Jia）"), ("zi", "周乙"), ("wu", "吴丙")):
            store.register_chat(f"oc_{k}", "event", "p2p", f"ou_{k}")
            store.upsert_user(f"ou_{k}", n)
        self.c = FakeClient()
        for p in (mock.patch.dict(os.environ, {"ODO_RUN": "r_now", "ODO_OWNER": "codex", "FEISHU_OWNER_OPEN_ID": "ou_owner",
                                               "FEISHU_OWNER_CHAT_ID": "oc_owner", "ODO_TYPING_CPS": "0"}),
                  mock.patch("odo.send.client", return_value=self.c), mock.patch("odo.store.now", return_value=NOW),
                  mock.patch("odo.send.pull_trigger")):
            p.start()
            self.addCleanup(p.stop)
        self.run_as("r_now", "reply", "oc_jia", "季甲（Jia）")
        self.run_as("r_old", "reply", "oc_jia", "季甲（Jia）")

    def run_as(self, rid, agent, chat="", subject=""):
        runs.db().execute("INSERT OR REPLACE INTO agent_runs(id, agent, chat_id, subject, started_at, status) VALUES(?,?,?,?,?,'running')",
                          (rid, agent, chat, subject, NOW))

    def sent(self, om, text, ago=300, run="r_old", chat="oc_zi", msg_type="post"):
        with mock.patch.dict(os.environ, {"ODO_RUN": run}):
            store.log_send(message_id=om, chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type=msg_type,
                           content=json.dumps(send.build_post(text)) if msg_type == "post" else text, flow="x.ship", asks=0, sent_at=NOW - ago)

    def says(self, ago=10):
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, sender_id, create_time) VALUES('om_his','oc_zi','user','ou_zi',?)",
                           ((NOW - ago) * 1000,))

    def face(self, om, emoji, ago=10):
        store.db().execute("INSERT INTO msg_reactions(message_id, emoji_type, operator_type, operator_id, action_time) VALUES(?,?,'user','ou_zi',?)",
                           (om, emoji, (NOW - ago) * 1000))

    def cmd(self, *argv):
        a = cli.build_parser().parse_args(["send-note", "--to", "oc_zi", "--flow", "x.ship", "--style-ok", *argv])
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), mock.patch("odo.forwork.gate"), mock.patch("odo.ownership.gate"), \
                    mock.patch("odo.reactions.after_send"), mock.patch("odo.devcard.gate", return_value=None):
                return cli._send(a), ""
        except SystemExit as e:
            self.assertEqual(e.code, 5)
            return None, err.getvalue()

    # ---- 拦 ----
    def test_second_message_held(self):
        self.sent("om_1", V1)
        self.face("om_1", "Get")   # 收到了不算回话：事情变了还是同一件
        r, err = self.cmd("--text", V2)
        self.assertIsNone(r)
        self.assertIn("--update om_1", err)
        self.assertIn("读过（om_1）", err)
        self.assertIn("Jia", err)
        self.assertEqual(self.c.sent, [])

    def test_same_text_again_still_held(self):
        """被拦过一次，原样再发也不放行"""
        self.sent("om_1", V1)
        for _ in range(3):
            self.assertIsNone(self.cmd("--text", V2)[0])

    def test_todo_run_for_same_person(self):
        self.sent("om_1", V1)
        tid = todos.add("mimi 样品", "季甲（Jia）", "等安排", NOW + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia")
        self.run_as("r_now", "todo", subject=f"#{tid} mimi 样品")
        self.assertIsNone(self.cmd("--text", "加的两款另提了申请，单号 CG-2032")[0])
        self.run_as("r_now", "todo", subject="季甲（Jia） 2 件")
        self.assertIsNone(self.cmd("--text", "加的两款另提了申请，单号 CG-2032")[0])

    def test_group_run_knows_whose_todos(self):
        """几件合在一轮办，在办里的名字写法和通讯录不一样（「季甲」「季甲（Jia）」对「季甲（Jia/小鸡）」），也要认出是替谁办"""
        store.upsert_user("ou_jia", "季甲（Jia/小鸡）", source="contact")
        store.upsert_user("ou_wu", "吴丙 飞扬", source="contact")
        for who, want in (("季甲", "ou_jia"), ("季甲（Jia）", "ou_jia"), ("Jia", "ou_jia"), ("吴丙", "ou_wu"), ("运营", None), ("", None)):
            self.assertEqual(onemessage.named(who), want, who)
        store.upsert_user("ou_jia2", "季甲（Kay）")
        self.assertIsNone(onemessage.named("季甲"))            # 同名不猜
        self.assertIsNone(onemessage.named("季甲（Jia）"))
        self.sent("om_1", V1)
        ids = [todos.add(t, "季甲", "等安排", NOW + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia") for t in ("mimi 样品", "kiki 样品")]
        runs.start("r_now", agent="todo", subject="季甲 2 件", todo_ids=",".join(map(str, ids)))   # 记了是哪几件的，同名也不影响
        self.assertEqual(onemessage.requester("r_now"), {"ou_jia", "oc_jia"})
        self.assertIsNone(self.cmd("--text", "加的两款另提了申请，单号 CG-2032")[0])

    def test_other_requester_only_when_same_ticket(self):
        self.sent("om_1", V1)
        self.run_as("r_now", "reply", "oc_wu", "吴丙")
        self.assertIsNone(self.cmd("--text", "CG-2031 能走特货吗？")[0])
        self.assertTrue(self.cmd("--text", "帮吴丙问下，QX208 的脚垫还有嘛？")[0])

    def test_goes_through(self):
        self.sent("om_1", V1, ago=13 * 3600)            # 隔天的提醒
        self.assertTrue(self.cmd("--text", "mimi 那票安排了嘛？")[0])

    def test_conversation_goes_through(self):
        self.sent("om_1", V1)
        self.says()
        self.assertTrue(self.cmd("--text", "那就走特货，辛苦啦")[0])

    def test_answer_emoji_counts_as_reply(self):
        self.sent("om_1", V1)
        self.face("om_1", "DONE")
        self.assertTrue(self.cmd("--text", "另外还有两款也要寄，单号 CG-2032")[0])

    def test_his_own_business_not_managed(self):
        self.run_as("r_zi", "reply", "oc_zi", "周乙")
        self.sent("om_1", "你的单提审啦", run="r_zi")
        self.assertTrue(self.cmd("--text", V1)[0])          # 前面那条是跟他本人聊的
        self.run_as("r_now", "reply", "oc_zi", "周乙")
        self.assertTrue(self.cmd("--text", "单号出来啦，晚点到")[0])

    def test_button_card_and_recalled_ignored(self):
        self.sent("om_card", json.dumps({"elements": [{"tag": "button"}]}), msg_type="interactive")
        self.sent("om_1", V1)
        store.log_send(message_id="om_1", chat_id="oc_zi", msg_type="recall", flow="x.recall", asks=0, sent_at=NOW)
        self.assertTrue(self.cmd("--text", V1 + "，辛苦")[0])

    def test_system_notice_ignored(self):
        self.sent("om_1", "调拨表新加了一行～QA002 ×1")
        store.db().execute("UPDATE sends SET flow='oms.transfer_notice' WHERE message_id='om_1'")
        with mock.patch.object(onemessage, "NOTICE_FLOWS", (*onemessage.NOTICE_FLOWS, "oms.transfer_notice")):   # 自己业务的固定通知登记在这里
            self.assertTrue(self.cmd("--text", "帮 Jia 问下，QA081 能匀 1 件嘛？")[0])

    def test_separate(self):
        self.sent("om_1", V1)
        self.assertIsNone(self.cmd("--text", V2, "--separate", "加货的事")[0])   # 接着前面说的，不算另一件
        self.assertTrue(self.cmd("--text", "帮 Jia 问下，QX208 的脚垫还有嘛？", "--separate", "脚垫库存，跟样品无关")[0])

    # ---- 换新版 ----
    def test_read_sends_new_then_recalls(self):
        self.sent("om_1", V1, 540)
        self.sent("om_2", V2, 360)
        self.c.read = {"om_1", "om_2"}
        r, err = self.cmd("--text", FULL, "--update", "om_1", "--update", "om_2")
        self.assertEqual(err, "")
        self.assertEqual((r["message_id"], r["how"], r["recalled"]), ("om_new1", "发了新版", ["om_1", "om_2"]))
        self.assertEqual(len(self.c.sent), 1)
        self.assertEqual(self.c.recalls, ["om_1", "om_2"])

    def test_unread_last_edited_in_place(self):
        """前面读过、最新那条没读：改最新那条，旧的撤掉，不多提醒一次"""
        self.sent("om_1", V1, 540)
        self.sent("om_2", V2, 60)
        self.c.read = {"om_1"}
        r, _ = self.cmd("--text", FULL, "--update", "om_2", "--update", "om_1")
        self.assertEqual((r["message_id"], r["how"]), ("om_2", "原地改"))
        self.assertEqual(([e[0] for e in self.c.edits], self.c.recalls, self.c.sent), (["om_2"], ["om_1"], []))

    def test_new_version_not_blocked_as_repeat(self):
        self.sent("om_1", FULL, 60)
        self.c.read = {"om_1"}
        r, _ = self.cmd("--text", FULL.replace("你定就好", "你看着安排"), "--update", "om_1")
        self.assertEqual(r["how"], "发了新版")
        self.assertEqual(send._replacing, set())

    def test_changed_again_by_another_run(self):
        """第一版被别的轮换成新版撤掉了，再变一次照样能换，不算「撤回过又来找他」"""
        self.sent("om_1", FULL, 540)
        self.c.read = {"om_1", "om_new1"}
        self.cmd("--text", FULL.replace("怎么发你定就好", "这周发"), "--update", "om_1")
        self.run_as("r_next", "reply", "oc_jia", "季甲（Jia）")
        with mock.patch.dict(os.environ, {"ODO_RUN": "r_next"}):
            r, err = self.cmd("--text", FULL.replace("怎么发你定就好", "下周一前发"), "--update", "om_new1")
        self.assertEqual((err, r["message_id"], self.c.recalls), ("", "om_new2", ["om_1", "om_new1"]))

    def test_send_failure_keeps_old(self):
        self.sent("om_1", V1)
        self.c.read = {"om_1"}
        with mock.patch.object(self.c, "send_message", side_effect=RuntimeError("断网")), self.assertRaises(RuntimeError):
            self.cmd("--text", FULL, "--update", "om_1")
        self.assertEqual(self.c.recalls, [])

    def test_incomplete_version_refused(self):
        self.sent("om_1", V1, 540)
        self.sent("om_2", V2, 360)
        up = ("--update", "om_1", "--update", "om_2")
        for text, why in (("帮 Jia 说一声～QA002 也寄，单号 CG-2031", "QA081"), (FULL.replace("帮 Jia 说一声～", ""), "替谁"),
                          ("刚才的合一起：" + FULL, "刚才"), (FULL + "，原单不用加啦", "原单不用")):
            r, err = self.cmd("--text", text, *up)
            self.assertIsNone(r)
            self.assertIn(why, err)
        self.assertEqual((self.c.sent, self.c.edits, self.c.recalls), ([], [], []))
        r, _ = self.cmd("--text", "帮 Jia 说一声～越南这票 CG-2031 加了 QA002 一起寄，麻烦安排快递", *up, "--dropped", "QA081 断货，Jia 说不寄了")
        self.assertTrue(r)

    def test_handoff_run_updates_for_original_requester(self):
        """转交叫起来的这一轮对象是收消息的人：替谁办的照原来几条认，不要求写「帮周乙」"""
        self.sent("om_1", V1)
        tid = todos.add("转交：四条合成一条", "周乙", "Codex 来发", NOW + 600, "已经告诉周乙", for_open_id="ou_zi", chat_id="oc_zi")
        self.run_as("r_now", "todo", subject=f"#{tid} 转交：四条合成一条")
        self.assertIn("替谁办的（Jia）", self.cmd("--text", FULL.replace("帮 Jia 说一声～", ""), "--update", "om_1")[1])
        r, err = self.cmd("--text", FULL, "--update", "om_1")
        self.assertEqual((err, r["how"]), ("", "原地改"))

    def test_answered_or_foreign_refused(self):
        self.sent("om_1", V1)
        self.sent("om_x", V1, chat="oc_wu")
        self.assertIn("不是 Odo 发给他的", self.cmd("--text", FULL, "--update", "om_x")[1])
        self.says()
        self.assertIn("--reply-to", self.cmd("--text", FULL, "--update", "om_1")[1])
        self.assertEqual(self.c.recalls, [])

    def test_urgent_kept_and_edited(self):
        self.sent("om_1", V1, 540)
        self.sent("om_2", V2, 60)
        store.log_send(message_id="om_1", chat_id="oc_zi", msg_type="urgent", flow="x.urgent", asks=0, sent_at=NOW - 500)
        self.c.read = {"om_1", "om_2"}
        r, _ = self.cmd("--text", FULL, "--update", "om_1", "--update", "om_2")
        self.assertEqual((r["message_id"], self.c.recalls), ("om_1", ["om_2"]))
        self.assertIn("编辑不提醒", r["note"])

    def test_todo_follows_new_message(self):
        self.sent("om_1", V1)
        self.c.read = {"om_1"}
        tid = todos.add("mimi 样品", "季甲（Jia）", "等安排", NOW + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia")
        todos.note(tid, "已请周乙安排", asked="om_1")
        self.cmd("--text", FULL, "--update", "om_1")
        t = store.db().execute("SELECT asked FROM todos WHERE id=?", (tid,)).fetchone()
        self.assertEqual(json.loads(t["asked"]), ["om_new1"])
        self.assertIn("om_new1", todos.logs(tid)[-1]["text"])


if __name__ == "__main__":
    unittest.main()
