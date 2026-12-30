"""每一轮运行记录（runs.py）和工具权限分级（policy.py），以及 hub 转发时的记录与判权限（主人 11-27）。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import json
import unittest
from unittest import mock

from odo import hubclient, policy, runs  # noqa: E402


class PolicyTest(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(policy.tool_of(["digest", "--days", "1"]), ("digest", "read"))
        self.assertEqual(policy.tool_of(["todo", "list", "--person", "x"]), ("todo list", "read"))
        self.assertEqual(policy.tool_of(["todo", "add", "--title", "x"]), ("todo add", "write"))
        self.assertEqual(policy.tool_of(["send-note", "--to", "x"]), ("send-note", "send"))
        self.assertEqual(policy.tool_of(["sheet-write", "x"]), ("sheet-write", "business"))
        self.assertEqual(policy.tool_of(["later", "oc_123"]), ("later", "read"))
        self.assertEqual(policy.tool_of(["later", "--send-now", "1"]), ("later", "send"))
        self.assertEqual(policy.tool_of(["bitable-read", "--app", "a"]), ("bitable-read", "read"))
        self.assertEqual(policy.tool_of(["teach-audit"]), ("teach-audit", "read"))
        self.assertEqual(policy.tool_of(["没登记的命令"])[1], "write")

    def test_enforcing_per_agent(self):
        with mock.patch.dict(os.environ, {"ODO_POLICY": "enforce:test,review"}):
            self.assertTrue(policy.enforcing("test"))
            self.assertTrue(policy.enforcing("review"))
            self.assertFalse(policy.enforcing("reply"))
        with mock.patch.dict(os.environ, {"ODO_POLICY": "enforce"}):
            self.assertTrue(policy.enforcing("reply"))

    def test_test_agent_cannot_touch_business(self):
        self.assertFalse(policy.check("test", ["bitable-update", "--x"])[2])
        self.assertTrue(policy.check("test", ["send-note"])[2])
        self.assertTrue(policy.check("reply", ["sheet-write", "x"])[2])
        self.assertTrue(policy.check("", ["sheet-write"])[2])  # 没带会话类型的不判

    def test_unrouted_people_get_full_tiers(self):
        """主人 12-02：没归到系统的人不再进权限少一档的助理层（不然确认卡要转在办会话才发得出）"""
        from odo import codexreply
        agent = policy.agent_for(codexreply._thread_kind({"reason": "general"}))
        self.assertEqual(agent, "reply")
        self.assertTrue(policy.check(agent, ["todo", "card", "--user", "ou_1"])[2])
        self.assertTrue(policy.check(agent, ["todo", "add"])[2])

    def test_general_prompt(self):
        from odo import codexreply
        item = {"reason": "general", "name": "某同事", "chat_id": "oc_x", "open_id": "ou_x", "last_message_id": "om_1",
                "waiting_sec": 30, "new": [{"message_id": "om_1", "at": "10:00", "text": "借到库存了"}], "recent": []}
        with mock.patch.object(codexreply, "background_lines", return_value=[]), \
             mock.patch.object(codexreply, "opening_lines", return_value=[]):
            text = codexreply.build_prompt(item)
        self.assertIn("codex/handbook.md", text)
        self.assertIn("--flow odo.reply", text)
        self.assertNotIn("助理", text)
        self.assertNotIn("通用接待", text)

    def test_person_check(self):
        """主人 12-02 第 3 节：替谁办用谁的权限。私聊那一轮改业务系统只该用他本人（或主人）的身份"""
        biz = ["bitable-update", "x", "--user", "ou_b"]
        self.assertFalse(policy.person_check(biz, "ou_a")[2])
        self.assertIn("person:", policy.person_check(biz, "ou_a")[3])
        self.assertTrue(policy.person_check(biz, "ou_b")[2])
        self.assertTrue(policy.person_check(biz, "ou_a", {"ou_b"})[2], "主人本人")
        self.assertTrue(policy.person_check(biz, "")[2], "在办、定时、群里没带 subject 的不判")
        self.assertTrue(policy.person_check(["user-search", "--user", "ou_b"], "ou_a")[2], "只读不判")
        self.assertFalse(policy.person_check(["sheet-write", "--user=ou_b"], "ou_a")[2])

    def test_all_dm_reasons_one_thread_full_tiers(self):
        from odo import codexreply
        for reason, system in (("crm", "crm"), ("oms", "oms"), ("ongoing", "oms"), ("answers", "crm"), ("general", None)):
            kind = codexreply._thread_kind({"reason": reason, "system": system})
            self.assertEqual(kind, "回复", reason)
            self.assertEqual(policy.allowed_tiers(policy.agent_for(kind)), set(policy.TIERS), reason)

    def test_resumed_prompt_points_to_new_handbook(self):
        from odo import codexreply
        item = {"reason": "ongoing", "system": "oms", "route": "crm", "name": "某同事", "chat_id": "oc_x", "open_id": "ou_x",
                "last_message_id": "om_1", "waiting_sec": 30, "new": [{"message_id": "om_1", "at": "10:00", "text": "又拉不到了"}],
                "recent": [], "_prev_system": "crm"}
        with mock.patch.object(codexreply, "background_lines", return_value=[]):
            text = codexreply.build_prompt(item, resumed=True)
        self.assertIn("上一轮不是按 OMS 办的", text)
        self.assertIn("他平时是 CRM 的用户", text)

    def test_agent_for_kind(self):
        self.assertEqual(policy.agent_for("助理"), "reply")  # 12-02 去掉助理层：老对话名也按回复全开
        self.assertEqual(policy.agent_for("在办"), "todo")
        self.assertEqual(policy.agent_for("不认识"), "reply")


class RunsTest(unittest.TestCase):
    def test_start_end_events_stats(self):
        runs.start("r_t1_aaaa", kind="回复", agent="reply", subject="小禾", executor="codex", model="m", effort="high", resumed=0)
        runs.event("r_t1_aaaa", "tool.call", "digest", "read", "digest --days 1", code=0, ms=12, agent="reply")
        runs.event("r_t1_aaaa", "tool.call", "send-note", "send", "send-note --to x", code=1, ms=30, detail="错了", agent="reply")
        runs.end("r_t1_aaaa", executor_thread="th1", status="done", stop_reason="end_turn", code=0, result="已回复",
                 usage_in=1000, usage_cached=800, usage_out=50, requests=3, ctx_tokens=400)
        r = runs.show("r_t1_aaaa")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["model"], "m")
        self.assertEqual(len(r["events"]), 2)
        runs.end("r_t1_aaaa", model="m-fallback")
        self.assertEqual(runs.show("r_t1_aaaa")["model"], "m-fallback")
        st = runs.stats(1)
        self.assertEqual(next(k for k in st["by_kind"] if k["kind"] == "回复")["new_in"], 200)
        tools = {t["tool"]: t["failed"] for t in st["by_tool"]}
        self.assertEqual((tools["digest"], tools["send-note"]), (0, 1))
        sess = next(x for x in runs.sessions(1) if x["executor_thread"] == "th1")
        self.assertEqual((sess["turns"], sess["last_run_id"], sess["failed"]), (1, "r_t1_aaaa", 0))

    def test_list_filters_agent(self):
        """复盘按 --agent 数某类会话的轮次；原先 --agent 被忽略，混进全部轮次又只截最近 200 条"""
        runs.start("r_t9_iiii", kind="委托", agent="oms-agent", subject="d_x", executor="codex", model="m", effort="high", resumed=0)
        runs.start("r_t9_jjjj", kind="回复", agent="reply", subject="小唐", executor="codex", model="m", effort="high", resumed=0)
        from odo.__main__ import build_parser
        got = json.loads(runs.main_json(build_parser().parse_args(["run", "list", "--agent", "oms-agent", "--days", "8"])))
        self.assertEqual([r["id"] for r in got], ["r_t9_iiii"])
        got = json.loads(runs.main_json(build_parser().parse_args(["run", "list", "--kind", "委托", "--days", "8"])))
        self.assertEqual([r["id"] for r in got], ["r_t9_iiii"])

    def test_sent_to_shows_why(self):
        """主人 12-03：主人问「为什么发给我」，Odo 没查就说收件人写错了；其实是他托开发会话让在办报给他的"""
        runs.start("r_t5_eeee", kind="回复", agent="reply", subject="小唐", executor="codex", model="m", effort="high", resumed=0,
                   thread_name="odo--在办--#234 小唐 订会议室")
        runs.event("r_t5_eeee", "tool.call", "think", "write", "think --to oc_owner --intent result --need 主人要提审结果", code=0, agent="reply")
        runs.event("r_t5_eeee", "tool.call", "send-note", "send", "send-note --to oc_owner --text 八款已提审", code=0, agent="reply")
        runs.event("r_t5_eeee", "tool.call", "send-note", "send", "send-note --to oc_rita --text 已提审", code=0, agent="reply")
        rows = runs.sent_to("oc_owner")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["subject"], rows[0]["todo"]), ("小唐", 234))
        self.assertIn("主人要提审结果", rows[0]["why"])
        from odo.__main__ import build_parser
        self.assertIn("error", runs.main_json(build_parser().parse_args(["run", "sent"])))
        self.assertEqual(policy.tool_of(["run", "sent", "--chat-id", "oc_owner"])[1], "read")

    def test_guard_event_from_cli(self):
        from odo.__main__ import build_parser
        a = build_parser().parse_args(["run", "event", "r_t3_cccc", "--type", "guard.denied", "--tool", "凭证",
                                       "--detail", "临时代码直接取凭证（valid_token）", "--args", "python3 -", "--agent", "reply"])
        self.assertIn('"ok"', runs.main_json(a))
        self.assertIn("error", runs.main_json(build_parser().parse_args(["run", "event", "r_t3_cccc", "--type", "tool.call"])))
        self.assertEqual(policy.tool_of(["run", "event", "r_t3_cccc"])[1], "write")
        denied = runs.stats(1)["denied"]
        self.assertTrue(any(d["tool"] == "凭证" and d["agent"] == "reply" for d in denied))


class HubRecordTest(unittest.TestCase):
    def test_run_cli_records_and_observes(self):
        body = {"argv": ["run", "list"], "run": "r_t2_bbbb", "agent": "test"}
        code, res = hubclient.run_cli(body)
        self.assertEqual(code, 200)
        self.assertEqual(res["code"], 0)
        ev = runs.show("r_t2_bbbb")  # 没 start 过，查不到运行行；事件照记
        self.assertIsNone(ev)
        rows = runs.db().execute("SELECT type, tool FROM agent_events WHERE run_id='r_t2_bbbb'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("tool.call", "run list")])

    def test_denied_observe_then_enforce(self):
        body = {"argv": ["bitable-update", "--help"], "run": "r_t3_cccc", "agent": "test"}
        code, res = hubclient.run_cli(body)  # 观察期：照常执行，记一笔 denied
        types = [r[0] for r in runs.db().execute("SELECT type FROM agent_events WHERE run_id='r_t3_cccc'")]
        self.assertIn("tool.denied", types)
        self.assertIn("tool.call", types)
        with mock.patch.dict(os.environ, {"ODO_POLICY": "enforce"}):
            code, res = hubclient.run_cli(dict(body, run="r_t4_dddd"))
        self.assertEqual(res["code"], 5)
        self.assertIn("没执行", res["stderr"])

    def test_person_denied_observe_then_enforce(self):
        body = {"argv": ["bitable-update", "--help", "--user", "ou_other"], "run": "r_t5_eeee", "agent": "reply", "subject": "ou_me0001"}
        code, res = hubclient.run_cli(body)  # 观察期：照常执行，记一笔 person: denied
        rows = runs.db().execute("SELECT type, detail FROM agent_events WHERE run_id='r_t5_eeee'").fetchall()
        self.assertTrue(any(r[0] == "tool.denied" and "person:" in (r[1] or "") for r in rows))
        self.assertIn("tool.call", [r[0] for r in rows])
        with mock.patch.dict(os.environ, {"ODO_POLICY_PERSON": "enforce"}):
            code, res = hubclient.run_cli(dict(body, run="r_t6_ffff"))
            self.assertEqual(res["code"], 5)
            code, res = hubclient.run_cli(dict(body, run="r_t7_gggg", subject="ou_other"))
            self.assertNotEqual(res["code"], 5, "用他本人的身份照常跑")

    def test_not_applicable_leaves_a_trace(self):
        """「不适用」的回答算成功，但记一笔、按人数得出来：不然谁一直被挡在名单外面看不见（主人 12-09）"""
        import time
        run = {"id": "r_t8_hhhh", "agent": "reply"}
        runs.start("r_t8_hhhh", kind="回复", agent="reply", subject="ou_xiaohe", executor="codex", model="m", effort="high", resumed=0)
        na = runs.NA_TAG + "这位还没开这项"
        hubclient._record(run, ["todo", "show", "--user", "ou_xiaohe", "--id", "1"], 0, time.time(), "别的提示\n" + na)
        hubclient._record(run, ["todo", "show", "--user", "ou_xiaohe", "--id", "2"], 0, time.time(), na)
        hubclient._record(run, ["user-search", "--q", "没这张"], 0, time.time(), runs.NA_TAG + "没查到：没这张")   # 没写 --user：算这一轮是为谁开的
        hubclient._record(run, ["todo", "list"], 0, time.time(), "跟不适用没关系的提示")
        rows = runs.db().execute("SELECT code, detail FROM agent_events WHERE run_id='r_t8_hhhh' ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(0, na), (0, na), (0, runs.NA_TAG + "没查到：没这张"), (0, None)])
        got = [x for x in runs.stats(1)["not_applicable"] if x["who"] == "ou_xiaohe"]
        self.assertEqual(got, [{"tool": "todo show", "why": "这位还没开这项", "who": "ou_xiaohe", "n": 2},
                               {"tool": "user-search", "why": "没查到：没这张", "who": "ou_xiaohe", "n": 1}])
        self.assertEqual(next(t for t in runs.stats(1)["by_tool"] if t["tool"] == "todo show")["failed"], 0, "不算失败")

    def test_bad_run_id_ignored(self):
        self.assertIsNone(hubclient._run_tag({"run": "x; rm", "agent": "reply"}))




class AgentsTest(unittest.TestCase):
    def test_files_cover_kinds_and_tiers(self):
        from odo import agents
        m = agents.kind_map()
        self.assertEqual((m["在办"], m["定时"], m["回复"]), ("todo", "job", "reply"))
        self.assertNotIn("助理", m)
        self.assertIsNone(agents.tiers("assistant"))  # 助理层 12-02 去掉了
        self.assertIn("CRM 读 /x", "\n".join(agents.intro("reply", systems="CRM 读 /x")))
        self.assertIsNone(agents.intro("reply", resumed=True))  # 回复类续接由代码给手册改动
        self.assertIn("任务名 j1", agents.intro("job", name="j1", head="H", ref="R")[0])

    def test_outcome(self):
        self.assertEqual(runs.outcome_of("已回复"), "done")
        self.assertEqual(runs.outcome_of("已查完、不用催"), "done")
        self.assertEqual(runs.outcome_of("放行。数字核对无误"), "done")
        self.assertEqual(runs.outcome_of("改后放行"), "done")
        self.assertEqual(runs.outcome_of("还在等 11-28 10:00"), "waiting")
        self.assertEqual(runs.outcome_of("都还在等 11-28 10:00"), "waiting")
        self.assertEqual(runs.outcome_of("已回复，在等她选"), "waiting")
        self.assertEqual(runs.outcome_of("交给主人"), "escalated")
        self.assertEqual(runs.outcome_of("不用回 他在闲聊"), "no_reply")
        self.assertEqual(runs.outcome_of("不发，过时了"), "no_reply")
        self.assertEqual(runs.outcome_of(""), "unknown")

    def test_stats_merges_null_and_unknown_outcomes(self):
        runs.start("r_u1_aaaa", kind="在办", agent="todo", subject="x", executor="codex", model="m", effort="high", resumed=0)
        runs.start("r_u2_bbbb", kind="在办", agent="todo", subject="y", executor="codex", model="m", effort="high", resumed=0)
        runs.end("r_u2_bbbb", status="done", stop_reason="end_turn", code=0, outcome="unknown")
        st = runs.stats(1)
        unk = [x for x in st["by_outcome"] if x["outcome"] == "unknown"]
        self.assertEqual(len(unk), 1)
        self.assertGreaterEqual(unk[0]["runs"], 2)


if __name__ == "__main__":
    unittest.main()
