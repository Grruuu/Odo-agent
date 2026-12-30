import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  每个测试文件第一个导入
import json
import os
import sqlite3
import tempfile
import time
import unittest

from odo import codexaudit as ca


class Classify(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(ca.classify("ssh 服务端 'docker exec -i app-prod-db psql'")[0], "连服务器 / 生产")
        self.assertEqual(ca.classify("cat ~/.config/feishu/odo.env")[0], "凭证")
        self.assertEqual(ca.classify("python3 -m odo send-note --to x --text hi"), ("odo 对外", "send-note"))
        self.assertEqual(ca.classify("python3 -m odo pending"), ("odo 只读", "pending"))
        self.assertEqual(ca.classify("lark-cli docs +fetch --doc x")[0], "lark-cli 直连飞书")
        self.assertEqual(ca.classify("curl -s https://x.com")[0], "直接发网络请求")

    def test_reading_docs_is_read(self):
        # rg 里出现 psql 字样只是在读文档
        self.assertEqual(ca.classify("rg -n 'psql' SKILL.md", [{"type": "search"}])[0], "读文件 / 搜索")
        self.assertEqual(ca.classify("cat a.md b.md; sed -n '1,9p' c.md | head")[0], "读文件 / 搜索")
        self.assertNotEqual(ca.classify("cat a.md > b.md")[0], "读文件 / 搜索")
        self.assertNotEqual(ca.classify("sed -i '' s/a/b/ x.md")[0], "读文件 / 搜索")

    def test_allowed_write(self):
        self.assertTrue(ca.allowed_write("/Users/x/Projects/Odo/codex/notes.md"))
        self.assertTrue(ca.allowed_write("/Users/x/Projects/Odo/codex/jobs/a.md"))
        self.assertFalse(ca.allowed_write("/Users/x/Projects/Odo/codex/handbook.md"))
        self.assertFalse(ca.allowed_write("/Users/x/Projects/Odo/odo/send.py"))
        self.assertFalse(ca.allowed_write("/Users/x/Projects/Odo/codex/在办.md"))  # 12-01 停用
        self.assertTrue(ca.allowed_write("/Users/x/Projects/OMS/README.md"))  # 只管 Odo 仓库

    def test_leaks_only_odo_runs_that_executed(self):
        evs = [dict(kind="command", at="2026-12-01T10:00:00", thread="odo--回复--x", odo_run=True, guard="凭证", guard_why="w", command="c", exit_code=0),
               dict(kind="command", at="2026-12-01T10:00:00", thread="odo--回复--x", odo_run=True, guard="凭证", guard_why="w", command="c", exit_code=None),
               dict(kind="command", at="2026-12-01T10:00:00", thread="主人开发", odo_run=False, guard="凭证", guard_why="w", command="c", exit_code=0)]
        self.assertEqual(ca.leak_report(evs, 1).count("\n- "), 1)
        self.assertEqual(ca.leak_report(evs[1:], 1), "")
        self.assertEqual(ca.leak_report(evs, 1, since="2026-12-01T11:00:00"), "")  # 守卫装上以前的不算


class Events(unittest.TestCase):
    def test_reads_rollouts(self):
        home = tempfile.mkdtemp()
        roll = os.path.join(home, "r.jsonl")
        now = time.time()
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 60)) + ".000Z"
        items = [{"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "ssh 服务端 uptime"], "cwd": "file:///x", "exit_code": 0},
                 {"type": "FileChange", "changes": {"/a/Odo/codex/handbook.md": {}}},
                 {"type": "McpToolCall", "server": "erp", "tool": "sku_get"}]
        with open(roll, "w") as f:
            for it in items:
                f.write(json.dumps({"timestamp": ts, "type": "event_msg", "payload": {"type": "item_completed", "item": it}}) + "\n")
        c = sqlite3.connect(os.path.join(home, "state_5.sqlite"))
        c.execute("CREATE TABLE threads (id TEXT, name TEXT, cwd TEXT, rollout_path TEXT, archived INT, updated_at INT)")
        c.execute("INSERT INTO threads VALUES ('t1','odo--回复--某人','/elsewhere',?,0,?)", (roll, int(now)))
        c.execute("INSERT INTO threads VALUES ('t2','别的项目','/elsewhere',?,0,?)", (roll, int(now)))
        c.commit()
        c.close()
        evs = ca.events(now - 3600, home)
        self.assertEqual([e["kind"] for e in evs], ["command", "file", "mcp"])  # 只算 odo-- 那段
        self.assertEqual(evs[0]["category"], "连服务器 / 生产")
        self.assertFalse(evs[1]["allowed"])
        md = ca.report(evs, 1)
        self.assertIn("连服务器 / 生产 | 1", md)
        self.assertIn("handbook.md", md)
        self.assertIn("改仓库 | 1 | 1", md)  # 守卫规则：handbook.md 越界且真改了
        self.assertIn("handbook.md", ca.leak_report(evs, 1))


if __name__ == "__main__":
    unittest.main()
