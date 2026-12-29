"""tasks.py：以 Odo 身份建飞书任务（主人 11-25）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from odo import __main__ as cli, hubclient, tasks  # noqa: E402


class FakeClient:
    def __init__(self):
        self.calls = []

    def request(self, method, path, step, **kw):
        self.calls.append((method, path, kw["json"]))
        guid = f"g{len(self.calls)}"
        key = "subtask" if path.endswith("/subtasks") else "task"
        return {key: {"guid": guid, "summary": kw["json"]["summary"]}}


class TasksTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_when(self):
        self.assertEqual(tasks.when("2026-12-01"), {"timestamp": "1796083200000", "is_all_day": True})
        self.assertEqual(tasks.when("2026-12-01 18:00"), {"timestamp": "1796119200000", "is_all_day": False})
        self.assertIsNone(tasks.when(""))

    def test_body_defaults_to_owner_and_is_idempotent(self):
        b = tasks.task_body("广告托管正式切换", "odo.dev_plan", due="2026-12-01", followers=["ou_f"])
        self.assertEqual(b["members"], [{"id": "ou_owner", "type": "user", "role": "assignee"},
                                        {"id": "ou_f", "type": "user", "role": "follower"}])
        self.assertEqual(json.loads(b["extra"])["flow"], "odo.dev_plan")
        self.assertEqual(b["client_token"], tasks.task_body("广告托管正式切换", "odo.dev_plan", due="2026-12-01")["client_token"])
        self.assertNotEqual(b["client_token"], tasks.task_body("广告托管正式切换", "odo.dev_plan", due="2026-12-02")["client_token"])

    def test_body_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            tasks.task_body("  ", "f")
        with self.assertRaises(ValueError):
            tasks.task_body("t", "f", start="2026-12-02", due="2026-12-01")

    def test_create_with_subtasks(self):
        c = FakeClient()
        out = tasks.create(c, {"summary": "NOON 补齐", "due": "2026-12-04", "assignees": ["ou_a"],
                               "subtasks": ["退货详情", {"summary": "自动采集", "due": "2026-12-03"}]}, "odo.dev_plan")
        self.assertEqual([p for _, p, _ in c.calls], ["/task/v2/tasks", "/task/v2/tasks/g1/subtasks", "/task/v2/tasks/g1/subtasks"])
        self.assertEqual(c.calls[1][2]["due"], tasks.when("2026-12-04"))  # 子任务截止跟主任务
        self.assertEqual(c.calls[2][2]["due"], tasks.when("2026-12-03"))
        self.assertEqual(c.calls[1][2]["members"][0]["id"], "ou_a")  # 负责人也跟主任务
        self.assertEqual(out["url"], tasks.APPLINK + "g1")
        self.assertEqual([s["summary"] for s in out["subtasks"]], ["退货详情", "自动采集"])

    def test_cli_batch_validates_before_creating(self):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump([{"summary": "好的"}, {"summary": "坏的", "start": "2026-12-05", "due": "2026-12-01"}], f, ensure_ascii=False)
        f.close()
        c = FakeClient()
        with mock.patch("odo.feishu.Client", return_value=c), self.assertRaises(SystemExit):
            with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                cli.main(["task-create", "--file", f.name, "--flow", "t"])
        self.assertEqual(c.calls, [])

    def test_cli_single(self):
        c = FakeClient()
        out = io.StringIO()
        with mock.patch("odo.feishu.Client", return_value=c), redirect_stdout(out):
            cli.main(["task-create", "--summary", "T", "--due", "2026-12-01", "--subtask", "a", "--subtask", "b", "--flow", "t"])
        self.assertEqual(len(json.loads(out.getvalue())[0]["subtasks"]), 2)

    def test_dry_run_blocks_and_file_forwarded(self):
        self.assertIn("task-create", cli.DRY_BLOCKED)
        p = hubclient.build_payload(["task-create", "--summary", "T", "--description-file", "d.md", "--flow", "t"],
                                    read_file=lambda _: "描述")
        self.assertEqual(list(p["files"].values()), ["描述"])


if __name__ == "__main__":
    unittest.main()
