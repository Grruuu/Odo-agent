"""他说得短，Odo 也说得短；发给主人的也过说话检查，都只提醒一次（shortreply.py）。人名单号全编。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import argparse
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from odo import __main__ as cli  # noqa: E402
from odo import runs, shortreply, store  # noqa: E402

NOW = 1_800_000_000
LONG = "到啦～三箱昨天下午进的二号仓，今天上午已经上架，我拿签收记录和入库单两边都对过了，支架那批预计下周二到，到了告诉你"
SHORT = "到啦～今天上午已经上架，可以用了"


def args(**kw):
    base = dict(cmd="send-note", to="oc_xia", to_type="chat_id", flow="odo.reply", reply_to=None, intent=None, style_ok=False, update=None)
    return argparse.Namespace(**{**base, **kw})


class ShortReplyTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        store.register_chat("oc_xia", "event", "p2p", "ou_xia")
        store.register_chat("oc_group", "event", "group")
        for p in (mock.patch.dict(os.environ, {"ODO_OWNER": "codex", "ODO_RUN": "r1", "FEISHU_OWNER_OPEN_ID": "ou_owner",
                                               "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                  mock.patch("odo.store.now", return_value=NOW)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("ODO_DEFERRED", None)
        self.n = 0

    def says(self, text, chat="oc_xia", ago=60, who="user", kind="text"):
        self.n += 1
        om = f"om_{self.n}"
        content = {"text": text} if kind == "text" else {"image_key": "img_x"}
        store.db().execute("INSERT INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content) VALUES(?,?,?,?,?,?,?)",
                           (om, chat, kind, (NOW - ago) * 1000 + self.n, who, "ou_xia", json.dumps(content, ensure_ascii=False)))
        return om

    def run_as(self, agent):
        runs.db().execute("INSERT OR REPLACE INTO agent_runs(id, status, started_at, agent) VALUES('r1', 'running', ?, ?)", (NOW, agent))

    def held(self, f, *a):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                f(*a)
        except SystemExit as e:
            self.assertEqual(e.code, 5)
            return err.getvalue()
        return ""

    def test_long_reply_to_short_question_reminded_once(self):
        self.says("补光灯那批到了没")
        got = self.held(shortreply.gate, args(), LONG)
        self.assertIn("只说了 8 个字", got)
        self.assertIn("直接再发一次", got)
        self.assertEqual(self.held(shortreply.gate, args(), LONG), "")       # 第二次放行，多长都行
        self.says("那支架呢", ago=10)
        self.assertTrue(self.held(shortreply.gate, args(), LONG))            # 他又说了新的，再提醒一次

    def test_short_reply_passes(self):
        self.says("补光灯那批到了没")
        self.assertEqual(self.held(shortreply.gate, args(), SHORT), "")

    def test_consecutive_messages_count_together(self):
        self.says("补光灯那批到了没")
        self.says("客户说周四要用，要是来不及我就换别的款先顶上")
        self.assertEqual(self.held(shortreply.gate, args(), LONG), "")

    def test_odo_ack_in_between_still_counts(self):
        self.says("补光灯那批到了没")
        self.says("我去看下", who="app", ago=30)
        self.assertTrue(self.held(shortreply.gate, args(), LONG))

    def test_not_reminded(self):
        cases = {"问为什么": dict(said="为啥还没到"), "问怎么弄": dict(said="这个怎么填"), "没看懂": dict(said="没看懂"),
                 "要名单": dict(said="还差哪些"), "发了图": dict(said="", kind="image"), "发了链接": dict(said="https://a.cn/x"),
                 "说完很久": dict(said="到了没", ago=3600)}
        for name, c in cases.items():
            with self.subTest(name):
                store.db().execute("DELETE FROM messages")
                self.says(c["said"], ago=c.get("ago", 60), kind=c.get("kind", "text"))
                self.assertEqual(self.held(shortreply.gate, args(), LONG), "")

    def test_how_is_it_going_is_a_status_question(self):
        self.says("那单怎么样了")
        self.assertTrue(self.held(shortreply.gate, args(), LONG))

    def test_asks_and_bad_news_may_be_long(self):
        self.says("寄了没")
        for intent in ("ask_info", "ask_decision", "delegate", "blocked", "decline", "correction"):
            with self.subTest(intent):
                self.assertEqual(self.held(shortreply.gate, args(intent=intent), LONG), "")
        self.assertTrue(self.held(shortreply.gate, args(intent="progress"), LONG))

    def test_intent_from_think_card(self):
        self.says("寄了没")
        with mock.patch("odo.think.latest", return_value={"intent": "blocked"}):
            self.assertEqual(self.held(shortreply.gate, args(), LONG), "")

    def test_out_of_scope(self):
        self.says("到了没")
        self.says("到了没", chat="oc_group")
        for name, kw in {"群里": dict(to="oc_group"), "不是回话": dict(flow="odo.followup"), "加了 --style-ok": dict(style_ok=True),
                         "合成一条": dict(update=["om_9"]), "回的是更早那条": dict(reply_to="om_old")}.items():
            with self.subTest(name):
                self.assertEqual(self.held(shortreply.gate, args(**kw), LONG), "")
        with mock.patch.dict(os.environ, {"ODO_OWNER": "claude:x"}):
            self.assertEqual(self.held(shortreply.gate, args(), LONG), "")
        with mock.patch.dict(os.environ, {"ODO_DEFERRED": "1"}):
            self.assertEqual(self.held(shortreply.gate, args(), LONG), "")

    def test_blocks_are_cards(self):
        self.says("到了没")
        self.assertEqual(self.held(shortreply.gate, args(), "**已理好**\n- 补光灯三箱：昨天下午进二号仓，今天上午上架\n- 支架两箱：预计下周二到二号仓，到了补上架"), "")

    def test_size_counts_codes_as_one(self):
        self.assertEqual(shortreply.size("**XSDS99120500008** 发了"), 3)
        self.assertEqual(shortreply.size("@_user_1 到了没"), 3)

    def test_reminder_is_logged_as_not_sent(self):
        self.says("到了没")
        self.held(shortreply.gate, args(), LONG)
        r = store.db().execute("SELECT error, message_id FROM sends").fetchone()
        self.assertTrue(r["error"].startswith("short_reply: 3/"))
        self.assertIsNone(r["message_id"])

    # ---- 发给主人本人的 ----
    BAD = "开发需求提交复核了，悉尼仓（之前那几个老仓的空运和海运报价都在里面还没有录）这次要不要补"

    def test_owner_reminded_once_per_run(self):
        self.run_as("reply")
        a = args(to="oc_owner", flow="odo.owner_notify")
        got = self.held(cli._style_gate, a, self.BAD)
        self.assertIn("第一句", got)
        self.assertIn("括号里塞了", got)
        self.assertEqual(self.held(cli._style_gate, a, self.BAD), "")

    def test_owner_good_message_passes(self):
        self.run_as("reply")
        self.assertEqual(self.held(cli._style_gate, args(to="oc_owner", flow="odo.reply"), "去年借出去的样机有 5 台没填归还日期，按 90 天催还，行不～"), "")

    def test_owner_notices_jobs_and_cards_untouched(self):
        self.run_as("reply")
        for name, kw in {"系统提醒": dict(flow="odo.web_read_verify"), "采集报警": dict(flow="social_collector.alert"),
                         "卡片": dict(cmd="send-card", flow="odo.reply")}.items():
            with self.subTest(name):
                self.assertEqual(self.held(cli._style_gate, args(to="oc_owner", **kw), self.BAD), "")
        self.run_as("job")
        self.assertEqual(self.held(cli._style_gate, args(to="oc_owner", flow="odo.stock"), self.BAD), "")

    def test_owner_from_claude_session_untouched(self):
        with mock.patch.dict(os.environ, {"ODO_OWNER": "claude:x"}):
            self.assertEqual(self.held(cli._style_gate, args(to="oc_owner", flow="odo.reply"), self.BAD), "")

    def test_colleague_still_hard_blocked(self):
        self.run_as("reply")
        a = args(flow="odo.reply")
        self.assertTrue(self.held(cli._style_gate, a, self.BAD))
        self.assertTrue(self.held(cli._style_gate, a, self.BAD))


if __name__ == "__main__":
    unittest.main()
