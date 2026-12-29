"""记忆整理任务的素材（codexmemory.py，主人 11-27 记忆层）：Odo 办过的对话 + 以前的 Codex 记忆。只读临时目录。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest
from unittest import mock

from odo import codexmemory  # noqa: E402

ODO = codexmemory.ODO_CWD


class CodexMemoryTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "rollout_summaries"))
        for n, cwd in (("a.md", ODO), ("b.md", "/Users/x/Projects/CRM")):
            with open(os.path.join(self.d, "rollout_summaries", n), "w", encoding="utf-8") as f:
                f.write(f"thread_id: t-{n}\nupdated_at: 2026-11-26T03:00:00+00:00\ncwd: {cwd}\n\n# 标题 {n}\n正文\n")
        with open(os.path.join(self.d, "MEMORY.md"), "w", encoding="utf-8") as f:
            f.write(f"# Task Group: Odo 在办\n\napplies_to: cwd={ODO}; reuse_rule=x\n\n### rollout_summary_files\n- a.md\n\n- 办法一\n\n"
                    "# Task Group: CRM 前端\n\napplies_to: cwd=/Users/x/Projects/CRM\n\n- 别的\n")
        self.seen = os.path.join(self.d, "seen.json")

    def test_only_odo(self):
        sums, groups = codexmemory.new_items(self.d, self.seen, self.d + '/none')
        self.assertEqual([s["file"] for s in sums], ["a.md"])
        self.assertEqual([g["title"] for g in groups], ["Odo 在办"])
        self.assertNotIn("rollout_summary_files", groups[0]["text"])

    def test_ack_hides_until_changed(self):
        sums, groups = codexmemory.new_items(self.d, self.seen, self.d + '/none')
        codexmemory.ack(sums, groups, self.seen)
        self.assertEqual(codexmemory.new_items(self.d, self.seen, self.d + '/none'), ([], []))
        with open(os.path.join(self.d, "MEMORY.md"), "a", encoding="utf-8") as f:
            f.write("")
        p = os.path.join(self.d, "MEMORY.md")
        text = open(p, encoding="utf-8").read().replace("- 办法一", "- 办法一\n- 办法二")
        open(p, "w", encoding="utf-8").write(text)
        self.assertEqual(len(codexmemory.new_items(self.d, self.seen, self.d + '/none')[1]), 1)


    def test_batch_and_ack_only_what_was_shown(self):
        mk = lambda n, src: {"file": n, "source": src, "text": "字" * 8}  # noqa: E731
        items = [mk("d1", "dev"), mk("o1", "odo"), mk("d2", "dev")]
        sums, groups, left = codexmemory.batch(items, [{"title": "g", "source": "dev", "text": "字" * 8}], limit=17)
        self.assertEqual(([x["file"] for x in sums], groups, left), (["o1", "d1"], [], 2))
        self.assertEqual(len(codexmemory.batch(items, [], limit=1)[0]), 1)
        b = os.path.join(self.d, "batch.json")
        with open(b, "w") as f:
            f.write('["o1", "d1"]')
        self.assertEqual(codexmemory.ack_batch(b, self.seen), 2)
        self.assertEqual(codexmemory._load_seen(self.seen), {"o1", "d1"})
        self.assertEqual(codexmemory.ack_batch(b, self.seen), 0)

    def _ack_cycle(self, mem, batch_path, names):
        """往记忆里加一批摘要，走一遍 --new（写批次）再 --ack"""
        for n in names:
            with open(os.path.join(mem, "rollout_summaries", n), "w", encoding="utf-8") as f:
                f.write(f"thread_id: t-{n}\nupdated_at: 2026-11-26T03:00:00+00:00\ncwd: {ODO}\n\n# {n}\n")
        sums, groups = codexmemory.new_items(mem, self.seen, self.d + "/none")
        with open(batch_path, "w") as f:
            json.dump([codexmemory._key(x) for x in sums + groups], f)
        return codexmemory.ack_batch(batch_path, self.seen)

    def test_consecutive_batches_keep_history(self):
        """连续确认两批，历史已读、前一批都要留着，--new 不再给"""
        b = os.path.join(self.d, "batch.json")
        hist = {"A-history.md", "group:old"}
        with open(self.seen, "w") as f:
            json.dump(sorted(hist), f)
        self._ack_cycle(self.d, b, ["b1.md", "b2.md"])
        self.assertTrue(hist <= codexmemory._load_seen(self.seen))
        self._ack_cycle(self.d, b, ["c1.md"])
        seen = codexmemory._load_seen(self.seen)
        self.assertTrue(hist | {"a.md", "b1.md", "b2.md", "c1.md"} <= seen)
        self.assertEqual(codexmemory.new_items(self.d, self.seen, self.d + "/none"), ([], []))
        self.assertFalse(os.path.exists(b))
        self.assertEqual(codexmemory.ack_batch(b, self.seen), 0)  # 重复确认：不动
        self.assertEqual(codexmemory._load_seen(self.seen), seen)

    def test_write_failure_keeps_seen_and_batch(self):
        b = os.path.join(self.d, "batch.json")
        with open(self.seen, "w") as f:
            json.dump(["A"], f)
        with open(b, "w") as f:
            json.dump(["B"], f)
        with mock.patch.object(codexmemory.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                codexmemory.ack_batch(b, self.seen)
        self.assertEqual(codexmemory._load_seen(self.seen), {"A"})
        self.assertEqual(codexmemory._load_seen(b), {"B"})
        self.assertEqual([n for n in os.listdir(self.d) if n.startswith(".tmp-")], [])
        self.assertEqual(codexmemory.ack_batch(b, self.seen), 1)
        self.assertEqual(codexmemory._load_seen(self.seen), {"A", "B"})

    def test_corrupt_seen_refuses(self):
        b = os.path.join(self.d, "batch.json")
        with open(self.seen, "w") as f:
            f.write('["A", "B"')  # 半截
        with open(b, "w") as f:
            json.dump(["C"], f)
        with self.assertRaises(codexmemory.SeenError):
            codexmemory.ack_batch(b, self.seen)
        with self.assertRaises(codexmemory.SeenError):
            codexmemory.new_items(self.d, self.seen, self.d + "/none")
        with open(self.seen) as f:
            self.assertEqual(f.read(), '["A", "B"')
        self.assertTrue(os.path.exists(b))


A, B, C = ("01a2accd-f81c-7c13-9f61-ebd7d918c3a%d" % i for i in range(3))


class TalksTest(unittest.TestCase):
    """关掉 Codex 自带记忆后，素材从运行记录和对话流水里拼"""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.runs = os.path.join(self.d, "runs.jsonl")
        self.rows = [
            dict(kind="reply", session=A, name="林一一", at="2026-12-29T10:05:00+08:00", secs=60, said="以后都按箱报数", final="结果：已回复｜办完 改成按箱"),
            dict(kind="todo", session=B, todo_id=7, title="等备案", at="2026-12-29T10:10:00+08:00", secs=30, final="结果：还在等 15:00｜等对方 备案"),
            dict(kind="todo", session=C, todo_id=8, title="配货", at="2026-12-29T10:20:00+08:00", secs=60, final="已请周二二改仓\n结果：已办｜等对方 周二二改仓"),
            dict(kind="reply", session=A, name="林一一", dry=True, at="2026-12-29T10:21:00+08:00", final="结果：已回复 试跑"),
            dict(kind="job", session=C, name="memory-distill", at="2026-12-29T10:22:00+08:00", final="结果：已整理"),
            dict(kind="discover", session=A, name="林一一", at="2026-12-29T10:23:00+08:00", final="复查：不用"),
            dict(kind="todo", session=C, todo_id=8, title="配货", at="2026-12-20T10:00:00+08:00", final="结果：已办 太早"),
        ]
        self.write()
        d = os.path.join(self.d, "2026", "12", "29")
        os.makedirs(d)
        say = lambda at, t: {"timestamp": at, "payload": {"item": {"type": "AgentMessage", "content": [{"type": "Text", "text": t}]}}}  # noqa: E731
        run = lambda at, code, t: {"timestamp": at, "payload": {"item": {"type": "CommandExecution", "exit_code": code, "aggregated_output": t}}}  # noqa: E731
        with open(os.path.join(d, f"rollout-2026-12-29T10-04-00-{A}.jsonl"), "w", encoding="utf-8") as f:
            for o in (say("2026-12-29T02:04:10.000Z", "我先看上次怎么报的"), say("2026-12-29T02:05:00.000Z", "结果：已回复｜办完 改成按箱"),
                      say("2026-12-29T03:00:00.000Z", "后来的一轮，还没记进运行记录")):
                o["payload"]["type"] = "item_completed"
                f.write(json.dumps(o, ensure_ascii=False) + "\n")
        with open(os.path.join(d, f"rollout-2026-12-29T10-19-00-{C}_{A}.jsonl"), "w", encoding="utf-8") as f:
            f.write("半截坏行 \"item_completed\" \"AgentMessage\"\n")
            for o in (run("2026-12-29T02:19:30.000Z", 1, '{"status": "failed", "message": "美西仓选不到 X1"}'),
                      run("2026-12-29T02:19:40.000Z", 5, "没发：这条读起来不像同事在飞书里打的字"),
                      run("2026-12-29T02:19:50.000Z", 0, '{"status": "failed", "message": "退出码是 0 的不算"}')):
                o["payload"]["type"] = "item_completed"
                f.write(json.dumps(o, ensure_ascii=False) + "\n")
        self.now = codexmemory.datetime.datetime(2026, 12, 29, 18, 0, tzinfo=codexmemory.BJ)

    def write(self):
        with open(self.runs, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in self.rows)

    def talks(self, seen=(), **kw):
        return codexmemory.talks(seen=seen, runs_path=self.runs, sessions=self.d, now=self.now, **kw)

    def test_said_steps_errors(self):
        a, c = self.talks()  # B 只是还在等，不给
        self.assertEqual((a["title"], c["title"]), ("林一一", "配货"))
        self.assertEqual(a["text"], "## 12-29 10:05 回话\n对方说：以后都按箱报数\n步骤：我先看上次怎么报的\n结论：结果：已回复｜办完 改成按箱")
        self.assertIn("在办 #8 配货\n系统报错：美西仓选不到 X1\n结论：已请周二二改仓", c["text"])
        self.assertNotIn("太早", c["text"])

    def test_waiting_turn_with_words_is_kept(self):
        self.rows[1]["said"] = "备案那边说要三天"
        self.write()
        self.assertEqual(len(self.talks()), 3)

    def test_only_new_turns_after_ack(self):
        got = self.talks()
        seen = [codexmemory._key(x) for x in got]
        self.assertEqual(self.talks(seen), [])
        self.rows.append(dict(kind="reply", session=A, name="林一一", at="2026-12-29T14:00:00+08:00", secs=30, said="再加一列箱数", final="结果：已回复 加好了"))
        self.write()
        more = self.talks(seen)
        self.assertEqual(len(more), 1)
        self.assertIn("再加一列箱数", more[0]["text"])
        self.assertNotIn("按箱报数", more[0]["text"])

    def test_prune_only_old_talk_keys(self):
        keys = {"a.md", "group:x", f"talk:{A}@2026-12-01T10:00:00+08:00", f"talk:{B}@2026-12-29T10:00:00+08:00"}
        self.assertEqual(codexmemory._prune(keys, self.now), {"a.md", "group:x", f"talk:{B}@2026-12-29T10:00:00+08:00"})

    def test_command_output(self):
        """--new 给出对话、旧摘要、办法组，--ack 之后不再给"""
        import argparse
        p = lambda n: os.path.join(self.d, n)  # noqa: E731
        with mock.patch.multiple(codexmemory, RUNS=self.runs, SESSIONS=self.d, SEEN=p("seen.json"), BATCH=p("batch.json"), MEM_DIR=p("none"), DEV_DIR=p("none")), \
                mock.patch.object(codexmemory, "TALK_DAYS", 3650):
            new = lambda **k: json.loads(codexmemory.main_json(argparse.Namespace(**dict(dict(new=True, ack=False, days=1), **k))))  # noqa: E731
            got = new()
            self.assertEqual(([t["title"] for t in got["talks"]], got["summaries"], got["task_groups"], got["left"]), (["林一一", "配货"], [], [], 0))
            self.assertEqual(new(ack=True), {"acked": 2})
            self.assertEqual(new()["talks"], [])


class MemoryOffTest(unittest.TestCase):
    def test_odo_codex_runs_without_memories(self):
        from odo import codexhome
        for a in (codexhome.args(home="/x", skills_src="/none", user_config="/none"), codexhome.agent_args(home="/x", user_config="/none", skills_src="/none")):
            self.assertEqual(a.count("features.memories=false"), 1)

    def test_reply_records_what_was_asked(self):
        from odo import codexreply
        self.assertEqual(codexreply._said_now({"new": [{"text": "a"}, {"shown": "b", "text": "x"}, {"text": ""}], "recent": [{"text": "旧的"}]}), "a\nb")
        self.assertEqual(codexreply._said_now({}), "")


if __name__ == "__main__":
    unittest.main()
