"""替人去找第三个人之前写明为哪件工作（forwork.gate）。人名单号全编。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import contextlib
import io
import os
import time
import types
import unittest
from unittest import mock

from odo import forwork, runs, store, todos  # noqa: E402


class ForWorkTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats", "todos", "todo_logs", "users"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("DELETE FROM agent_events")
        for k, n in (("jia", "季甲（Jia）"), ("zi", "周乙"), ("wu", "吴丙")):
            store.register_chat(f"oc_{k}", "event", "p2p", f"ou_{k}")
            store.upsert_user(f"ou_{k}", n)
        store.register_chat("oc_grp", "event", "group")
        self.env({"ODO_RUN": "r_1", "ODO_OWNER": "codex", "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.run_as("reply", chat="oc_jia", subject="季甲（Jia）")

    def env(self, d):
        p = mock.patch.dict(os.environ, d)
        p.start()
        self.addCleanup(p.stop)

    def run_as(self, agent, chat="", subject="", message=""):
        runs.db().execute("INSERT OR REPLACE INTO agent_runs(id, agent, chat_id, subject, message_id, started_at, status) "
                          "VALUES('r_1',?,?,?,?,?,'running')", (agent, chat, subject, message, int(time.time())))

    def blocked(self, to, text, work=None, reply_to=None, flow="odo.contact_check"):
        a = types.SimpleNamespace(cmd="send-note", to=to, work=work, reply_to=reply_to, flow=flow, to_type="chat_id")
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                forwork.gate(a, text)
        except SystemExit as e:
            self.assertEqual(e.code, 6)
            self.assertIn("--work", err.getvalue())
            return True
        return False

    def test_chat_questions_blocked(self):
        """四条都不满 40 字、flow 不带 .reply，思考卡管不到"""
        for text in ("想问下，老周 今天有找过你吗？方便的话回我一句就好～", "你自己到现在开发了几个智能体呀？",
                     "木子，想问下你目前自己开发了几个 AI 智能体呀？", "你平时各个平台加起来在用几个 AI 助手呀？"):
            self.assertTrue(self.blocked("oc_zi", text, flow="odo.agent-count"), text)
        self.assertTrue(self.blocked("ou_zi", "老周 今天找过你吗", work="Jia 好奇，随便问问"))
        self.assertTrue(self.blocked("oc_zi", "老周 今天找过你吗", work="工作"))
        row = store.db().execute("SELECT error FROM sends WHERE error LIKE 'forwork:%' LIMIT 1").fetchone()
        self.assertTrue(row)

    def test_todo_run_blocked_too(self):
        tid = todos.add("周乙、吴丙各自开发的智能体总数", "季甲（Jia）", "等回", int(time.time()) + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia")
        self.run_as("todo", subject=f"#{tid} 周乙、吴丙各自开发的智能体总数")
        self.assertTrue(self.blocked("oc_zi", "你开发了几个智能体呀？"))
        self.assertFalse(self.blocked("oc_jia", "还没问到，晚点告诉你～"))
        self.run_as("todo", subject="季甲（Jia） 2 件")
        self.assertTrue(self.blocked("oc_zi", "你开发了几个智能体呀？"))
        self.assertFalse(self.blocked("oc_jia", "两件都办好啦"))
        self.run_as("todo", subject="季甲 2 件")
        self.assertFalse(self.blocked("oc_jia", "你要的两份都好了，看看哪份合适呀？"))
        self.assertTrue(self.blocked("oc_zi", "你开发了几个智能体呀？"))

    def test_group_run_by_todo_ids(self):
        """几件合办的按编号认人：名字对不上通讯录（只写「运营」）也知道是跟谁说"""
        ids = [todos.add(t, "运营", "等回", int(time.time()) + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia") for t in ("智能体总数", "工具名单")]
        runs.start("r_1", agent="todo", subject="运营 2 件", todo_ids=",".join(map(str, ids)))
        self.assertFalse(self.blocked("oc_jia", "你要的两份都好了，看看哪份合适呀？"))
        self.assertTrue(self.blocked("oc_zi", "你开发了几个智能体呀？"))

    def test_work_named_goes_out_and_is_recorded(self):
        self.assertFalse(self.blocked("oc_zi", "第 50 周的曝光是从哪儿取的呀？", work="北美周报第 50 周曝光口径"))
        e = runs.db().execute("SELECT detail FROM agent_events WHERE type=?", (forwork.TYPE,)).fetchone()
        self.assertEqual(e["detail"], "北美周报第 50 周曝光口径")
        self.assertFalse(self.blocked("oc_zi", "有时区的话一起截上就好"))   # 同一轮同一个人，不用再写
        self.assertTrue(self.blocked("oc_wu", "方便看下吗？"))            # 换个人要写

    def test_codes_in_text_pass(self):
        for text in ("CG-20310015 从东莞仓寄澳洲，走哪条渠道呀？", "BX1024 这周预计哪天能到仓呀？QZ208 呢", "EX26111100042 还差一步审批，辛苦看下",
                     "还差 BX2031 7 件，能帮忙分一下吗？", "这袋标着 77310024CN，是装在哪的呀？", "快递 EX77310024CN 二派了吗？"):
            self.assertFalse(self.blocked("oc_wu", text), text)

    def test_real_work_not_blocked_for_short_reason(self):
        """话里带着单号的正事，不能只因为 --work 写了在办号、事类名就被拦"""
        for text, work in (("快递 EX85000072CN 昨晚投递失败，帮忙查下有没有安排重派呀？", "559"),
                           ("物流 311400001213 昨天提示要重新安排递送，能帮忙查下吗？", "coord"),
                           ("EX26120000024 这票麻烦装同一箱，出库前加固一下", "1177")):
            self.assertFalse(self.blocked("oc_zi", text, work=work), text)
        for text in ("想给选线路的加个提醒，运单是 91540000DV，还要放哪几项呀？", "BX1024 能帮忙补一下英文材质吗？"):
            self.assertFalse(self.blocked("oc_zi", text), text)
        self.assertTrue(self.blocked("oc_zi", "EX26120000024 那单是谁找你的呀", work="随便问问"))   # 写明是闲聊的，带单号也拦

    def test_business_todo_is_the_reason(self):
        """在办本身是发货、付款的，标题就是事由；打听人的在办不算，--work 写它的编号也不算"""
        ship = todos.add("核实中东非 SEND 发货条件", "季甲（Jia）", "等回", int(time.time()) + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia")
        chat = todos.add("周乙、吴丙各自开发的智能体总数", "季甲（Jia）", "等回", int(time.time()) + 600, "告诉季甲", for_open_id="ou_jia", chat_id="oc_jia")
        self.run_as("todo", subject=f"#{ship} 核实中东非 SEND 发货条件")
        self.assertFalse(self.blocked("oc_zi", "你平时有联系这家物流的对接人或群吗？"))
        self.assertTrue(self.blocked("oc_wu", "随口问下，你平时有联系他们吗？"))
        self.run_as("reply", chat="oc_jia", subject="季甲（Jia）")
        runs.db().execute("DELETE FROM agent_events")
        self.assertFalse(self.blocked("oc_zi", "这家还接不接呀？", work=f"#{ship}"))
        self.assertTrue(self.blocked("oc_wu", "你开发了几个智能体呀？", work=f"#{chat}"))
        self.assertTrue(self.blocked("oc_wu", "你开发了几个智能体呀？", work="999999"))

    def test_links_and_dates_are_not_codes(self):
        for text in ("帮忙看下[这个表](https://x.feishu.cn/base/BRJ3b3hQZ08EXAB261111)", "2026 年 12-18 你在忙什么呀？", "你 iPhone 16 用得怎样？"):
            self.assertTrue(self.blocked("oc_wu", text), text)

    def test_not_in_scope(self):
        q = "今天方便看下吗？"
        self.assertFalse(self.blocked("oc_jia", q))                       # 回他本人
        self.assertFalse(self.blocked("oc_owner", q))
        self.assertFalse(self.blocked("oc_grp", q))
        self.assertFalse(self.blocked("oc_zi", q, reply_to="om_x"))       # 接着原话说
        for agent in ("job", "review", "system"):
            self.run_as(agent)
            self.assertFalse(self.blocked("oc_zi", q), agent)
        t, _, _ = todos.handoff("周乙", "表格好了", "表格能用了", to="oc_zi")
        self.run_as("todo", subject=f"#{t} 转交：表格好了")
        self.assertFalse(self.blocked("oc_zi", "表格能用啦～"))
        self.run_as("reply", chat="oc_jia")
        with mock.patch.dict(os.environ, {"ODO_DEFERRED": "1"}):
            self.assertFalse(self.blocked("oc_zi", q))
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_x"}):
            self.assertFalse(self.blocked("oc_zi", q))

    def test_group_asker_is_not_a_third_person(self):
        store.upsert_message({"message_id": "om_g", "chat_id": "oc_grp", "msg_type": "text", "create_time": 1000, "update_time": 1000,
                              "sender": {"id": "ou_zi", "sender_type": "user"}, "body": {"content": '{"text": "帮我查下"}'}})
        self.run_as("group", chat="oc_grp", message="om_g")
        self.assertFalse(self.blocked("oc_zi", "查到啦，私发你～"))
        self.assertTrue(self.blocked("oc_wu", "在忙吗？"))


if __name__ == "__main__":
    unittest.main()
