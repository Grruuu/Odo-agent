"""定时任务都由代回进程跑（主人 12-01：不再同步到 Codex 应用的「任务」）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import argparse
import datetime
import threading
import unittest
from unittest import mock

from odo import codexreply as r  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


def at(h, m):
    return datetime.datetime(2026, 12, 1, h, m, tzinfo=BJ)  # 周二


class JobsTest(unittest.TestCase):
    META = {"name": "ops", "schedule": "workdays 09:30", "exact": "true"}

    def test_periodic_job_is_run_here(self):
        with mock.patch.object(r, "jobs", return_value=[(self.META, "正文")]):
            self.assertEqual([m["name"] for m, _, _ in r.due_jobs({"jobs": {}}, at(9, 31))], ["ops"])

    def test_missed_today(self):
        late = {"name": "late", "schedule": "workdays 20:30"}
        with mock.patch.object(r, "jobs", return_value=[(self.META, ""), (late, ""), (dict(self.META, name="off", enabled="false"), "")]):
            self.assertEqual(r.missed_today({"jobs": {}}, at(20, 35)), [("ops", "09:30")])
            self.assertEqual(r.missed_today({"jobs": {"ops": at(9, 30).isoformat()}}, at(20, 35)), [])

    def test_parallel_and_not_twice(self):
        """一个跑得久的不挡住别的；同一个不会同时跑两遍；最多 JOB_PARALLEL 个"""
        due = [({"name": f"j{i}"}, "", at(9, 30)) for i in range(5)]
        gate, ran = threading.Event(), []

        def run(meta, *a):
            ran.append(meta["name"])
            gate.wait(5)
        args = argparse.Namespace(include_owner=False, chat=None, dry_run=False, no_jobs=False)
        ok = mock.Mock(returncode=0, stdout="[]")
        with mock.patch.object(r, "odo", return_value=ok), mock.patch.object(r, "due_jobs", return_value=due), \
                mock.patch.object(r, "run_job", side_effect=run), mock.patch.object(r, "_housekeep"), \
                mock.patch.object(r, "handoff_tick", return_value=[]), mock.patch.object(r, "todo_tick", return_value=None), \
                mock.patch.object(r, "check_timeouts"), mock.patch.object(r, "review_tick", return_value=None), \
                mock.patch.object(r, "busy_cooling", return_value=False):
            started = r.tick(args)
            self.assertEqual(r.tick(args), [])
            gate.set()
            for t in started:
                t.join(5)
        self.assertEqual(sorted(ran), ["j0", "j1", "j2"])
        self.assertEqual(r._jobs_running, set())

    def test_job_default_model_is_sol_and_frontmatter_overrides(self):
        from odo import agents
        self.assertEqual(agents.setting("job", "model"), "gpt-6.2-sol")
        seen = []

        def fake(prompt, *a, **kw):
            seen.append(kw.get("model"))
            return 0, "th", "结果：已办"

        with mock.patch.object(r, "run_codex", side_effect=fake), mock.patch.object(r, "load_state", return_value={"jobs": {}}), \
                mock.patch.object(r, "save_state"), mock.patch.object(r, "record"), mock.patch.object(r, "commit_notes"), \
                mock.patch.object(r, "log"):
            r.run_job({"name": "ops"}, "正文", at(9, 30), dry=True)
            r.run_job({"name": "ponder", "model": "gpt-6.3-astra"}, "正文", at(14, 30), dry=True)
        self.assertEqual(seen, [None, "gpt-6.3-astra"])

    def test_resumed_job_skips_intro_and_cheatsheet(self):
        """同一天续接的定时任务：开场和速查卡上文已经有了，不再贴；被占着另开新对话时要给全（12-05 额度复查）"""
        seen = []

        def fake(prompt, session, *a, **kw):
            seen.append((session, prompt))
            return (2, None, "") if session and len(seen) == 1 else (0, "th", "结果：已办")

        def run(threads):
            seen.clear()
            with mock.patch.object(r, "run_codex", side_effect=fake), \
                    mock.patch.object(r, "load_state", return_value={"jobs": {}, "job_threads": threads}), \
                    mock.patch.object(r, "fresh_session", side_effect=lambda s, n: (s, n)), \
                    mock.patch.object(r, "save_state"), mock.patch.object(r, "record"), mock.patch.object(r, "commit_notes"), \
                    mock.patch.object(r, "log"), mock.patch.object(r, "tell_owner"):
                r.run_job({"name": "ops"}, "正文", at(9, 30), dry=True)
            return seen

        new = run({})[0][1]
        self.assertIn("你是 Odo 的定时任务会话", new)
        self.assertIn("常用命令用法", new)
        busy_then_new = run({"ops": "th_old"})
        resumed, fallback = busy_then_new[0][1], busy_then_new[1][1]
        self.assertNotIn("你是 Odo 的定时任务会话", resumed)
        self.assertNotIn("常用命令用法", resumed)
        self.assertIn("正文", resumed)
        self.assertIn("你是 Odo 的定时任务会话", fallback)
        self.assertIn("常用命令用法", fallback)


if __name__ == "__main__":
    unittest.main()
