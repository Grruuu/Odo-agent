"""阶段复盘第一、二批（主人 12-01）：试跑兜底、失败原因、结果状态、意图、在办档位、语气回归"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from unittest import mock

from odo import __main__ as cli, codexreply, hubclient, policy, runs, semantic, tonecheck  # noqa: E402


class DryRunTest(unittest.TestCase):
    def test_only_read_passes(self):
        for argv in (["digest", "--days", "1"], ["todo", "show", "3"], ["user-search", "x"], ["think", "--help"]):
            self.assertTrue(policy.dry_ok(argv), argv)
        for argv in (["sheet-write", "x"], ["todo", "done", "3"],
                     ["think", "--to", "oc"], ["handoff", "--to", "x"], ["dev", "add"], ["recall", "om"], ["bitable-add", "x"]):
            self.assertFalse(policy.dry_ok(argv), argv)

    def test_blocked_before_forward(self):
        with mock.patch.dict(os.environ, {"ODO_DRY_RUN": "1"}), mock.patch("odo.hubclient.forward") as fwd, self.assertRaises(SystemExit) as e:
            cli.main(["crm-as", "POST", "/api/x", "--user", "ou_x", "--reason", "试跑不该执行"])
        self.assertEqual(e.exception.code, 4)
        fwd.assert_not_called()


class FailureDetailTest(unittest.TestCase):
    def test_stdout_kept_when_stderr_empty(self):
        p = mock.Mock(returncode=1, stdout='{"ok": false, "message": "单子已作废"}', stderr="")
        with mock.patch("odo.hubclient.subprocess.run", return_value=p):
            hubclient.run_cli({"argv": ["crm-as", "GET", "/x"], "run": "r_detail_aaaa", "agent": "reply"})
        ev = runs.db().execute("SELECT detail FROM agent_events WHERE run_id='r_detail_aaaa'").fetchone()
        self.assertIn("单子已作废", ev[0])


class StateTest(unittest.TestCase):
    def test_explicit_state_wins(self):
        for line, want in (("已回复｜等对方 小唐调货", "waiting"), ("已回复|等确认 她点卡片", "needs_confirm"), ("还在等｜办完", "done"),
                           ("已办 发卡片 0 封｜办完", "done"), ("已回复｜交给主人要花钱", "escalated"), ("今天没有值得说的｜不用回", "no_reply"),
                           ("都还在等 12-02 10:00", "waiting"), ("已回复 讲清楚了", "done"), ("", "unknown")):
            self.assertEqual(runs.outcome_of(line), want, line)

    def test_run_codex_nudges_and_requires_action(self):
        rec, seen = [], []

        def fake(prompt, *a, **k):
            seen.append(prompt)
            return 0, "th", "发好了\n结果：已回复｜等对方 小唐调货"
        with mock.patch.object(codexreply, "_run_codex", side_effect=fake), mock.patch.object(codexreply, "_note_thread"), \
                mock.patch.object(codexreply, "_note_passive_health"), mock.patch.object(codexreply, "_run_record", side_effect=lambda *a: rec.append(a)):
            codexreply.run_codex("p", name="odo--回复--小林")
        self.assertIn("｜状态", seen[0])
        end = list(rec[-1])
        self.assertEqual(end[end.index("--stop-reason") + 1], "requires_action")
        self.assertEqual(end[end.index("--outcome") + 1], "waiting")


class IntentTest(unittest.TestCase):
    def test_new_intents_known_and_listed(self):
        for i in ("progress", "chat", "decline"):
            self.assertEqual(semantic.validate_send("在等仓库揽收，我盯着～", intent=i), [])
            self.assertIn(i, codexreply.THINK_NUDGE)


class TodoEffortTest(unittest.TestCase):
    def t(self, **k):
        return dict({"title": "跟阿宁的 BX-1024 揽收", "checks": 4, "logs": [{"text": "还没揽收"}]}, **k)

    def test_routine_is_medium(self):
        self.assertEqual(codexreply.todo_effort([self.t()]), "medium")
        self.assertEqual(codexreply.todo_model([self.t()]), "gpt-6.2-sol")

    def test_simple_handoff_uses_sol_but_deployed_keeps_default(self):
        simple = self.t(checks=1, title="转交：开发需求 #34「加翻译按钮」改好了")
        deployed = self.t(checks=1, title="转交：开发需求 #45 能办了，接着替他办")
        self.assertEqual(codexreply.todo_model([simple]), "gpt-6.2-sol")
        self.assertIsNone(codexreply.todo_model([deployed]))

    def test_others_keep_default(self):
        for t in (self.t(checks=2), self.t(title="转交：告诉她"), self.t(goal="写一份推广方案"), self.t(escalated_at=1),
                  self.t(children=[{"id": 1}]), self.t(logs=[{"text": "【以这条为准】他已经授权了"}])):
            self.assertIsNone(codexreply.todo_effort([t]), t)
        for t in (self.t(checks=2), self.t(goal="写一份推广方案"), self.t(escalated_at=1),
                  self.t(children=[{"id": 1}]), self.t(logs=[{"text": "【以这条为准】他已经授权了"}])):
            self.assertIsNone(codexreply.todo_model([t]), t)
        self.assertIsNone(codexreply.todo_effort([self.t()], night=True))
        self.assertIsNone(codexreply.todo_model([self.t()], night=True))
        self.assertIsNone(codexreply.todo_effort([self.t(), self.t(checks=1)]))
        self.assertIsNone(codexreply.todo_model([self.t(), self.t(checks=1)]))

    def test_closed_children_still_downgrade_and_active_urgent_keeps_default(self):
        """12-18 额度优化：子项全已 done/dropped 的例行在办降回 gpt-6.2-sol；有未结子项或真急件（有未回问话/刚判急）留主力模型"""
        closed_kids = self.t(children=[{"id": 1, "status": "done"}, {"id": 2, "status": "dropped"}])
        self.assertEqual(codexreply.todo_model([closed_kids]), "gpt-6.2-sol")
        self.assertEqual(codexreply.todo_effort([closed_kids]), "medium")

        mixed_kids = self.t(children=[{"id": 1, "status": "done"}, {"id": 2, "status": "open"}])
        self.assertIsNone(codexreply.todo_model([mixed_kids]))

        urgent_pending = self.t(urgent_info={"by": "ops", "asks": [{"om": "om_1", "chat": "oc_x"}]})
        self.assertIsNone(codexreply.todo_model([urgent_pending]))

        urgent_tell = self.t(urgent_info={"by": "auto", "asks": []}, logs=[{"kind": "urgent_tell", "text": "系统判成急件"}])
        self.assertIsNone(codexreply.todo_model([urgent_tell]))

        urgent_idle = self.t(urgent_info={"by": "ops", "asks": [{"om": "om_1", "answered_at": 100}]})
        self.assertEqual(codexreply.todo_model([urgent_idle]), "gpt-6.2-sol")


class ToneCheckTest(unittest.TestCase):
    C = {"id": "x", "intent": "blocked", "must": ["脚架"], "must_not": ["接口"], "max": 30}

    def test_score(self):
        self.assertEqual(tonecheck.score(self.C, "还差 2 支脚架，我 11 点再查一次"), [])
        bad = " ".join(tonecheck.score(self.C, "接口坏了！" + "很长" * 20))
        for k in ("感叹号", "少了", "不该有", "字以内"):
            self.assertIn(k, bad)
        self.assertTrue(tonecheck.score(self.C, ""))

    def test_send_or_not(self):
        no = dict(self.C, send=False)
        self.assertEqual(tonecheck.score(no, "不发"), [])
        self.assertIn("不该发", "".join(tonecheck.score(no, "还差 2 支脚架")))
        yes = dict(self.C, send=True)
        self.assertEqual(tonecheck.score(yes, "还差 2 支脚架，我 11 点再查一次"), [])
        self.assertIn("该发", "".join(tonecheck.score(yes, "不发。")))
        self.assertIn("不发", tonecheck.prompt(dict(no, to="a", said="b", facts="c")))
        self.assertNotIn("不发", tonecheck.prompt(dict(self.C, to="a", said="b", facts="c")))

    def test_clean(self):
        self.assertEqual(tonecheck.clean("好啦～\n\n结果：已回复"), "好啦～")

    def test_compare_catches_hardening(self):
        row = lambda i, text, bad=False: {"id": str(i), "want_soft": True, "text": text, "problems": ["x"] if bad else []}
        base = [row(i, "到啦～") for i in range(10)]
        self.assertEqual(tonecheck.compare(base, base), [])
        self.assertEqual(tonecheck.compare([row(i, "到啦～", i < 2) for i in range(10)], base), [])  # 差一两条是波动
        self.assertIn("变硬", "".join(tonecheck.compare([row(i, "已到达。") for i in range(10)], base)))
        self.assertIn("通过", "".join(tonecheck.compare([row(i, "到啦～", i < 3) for i in range(10)], base)))

    def test_read_only_and_dry(self):
        with mock.patch.object(codexreply, "_run_codex", return_value=(0, "t", "还差 2 支脚架，我再查")) as run:
            tonecheck.run_case(dict(self.C, to="小林", said="能发吗", facts="差 2 支脚架"))
        self.assertTrue(run.call_args[0][2])
        self.assertEqual(run.call_args[1]["sandbox"], "read-only")

    def test_被拦就照提示改一稿_判改后那稿(self):
        c = dict(self.C, to="小林", said="能发吗", facts="差 2 支脚架")
        drafts = iter([(0, "t", "接口坏了！还差 2 支脚架"), (0, "t", "还差 2 支脚架，我 11 点再查一次")])
        with mock.patch.object(codexreply, "_run_codex", side_effect=lambda *a, **k: next(drafts)) as run:
            r = tonecheck.run_case(c)
        self.assertEqual(run.call_count, 2)
        self.assertIn("接口坏了！", run.call_args[0][0])  # 改稿时看得到上一稿和拦下的提示
        self.assertIn("没发", run.call_args[0][0])
        self.assertTrue(r["rewrote"])
        self.assertEqual(r["problems"], [])
        self.assertEqual(tonecheck.summarize([r])["first_ok"], 0)

    def test_没被拦就不改稿(self):
        with mock.patch.object(codexreply, "_run_codex", return_value=(0, "t", "还差 2 支脚架，我 11 点再查一次")) as run:
            r = tonecheck.run_case(dict(self.C, to="小林", said="能发吗", facts="差 2 支脚架"))
        self.assertEqual(run.call_count, 1)
        self.assertFalse(r.get("rewrote"))

    @unittest.skipUnless(_os.path.exists(tonecheck.CASES), "发版包里没有 codex/")
    def test_cases_are_valid(self):
        import re
        cases = tonecheck.load_cases()
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        for c in cases:
            self.assertIn(c["intent"], semantic.INTENTS, c["id"])
            for p in c["must"] + c["must_not"]:
                re.compile(p)


if __name__ == "__main__":
    unittest.main()
