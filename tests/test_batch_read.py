"""一次看几件：和一件一件看内容一样"""
import argparse
import json
import unittest
from unittest import mock

import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
from odo import cheatsheet, digest, store, todos
from odo.__main__ import build_parser


class TodoShow(unittest.TestCase):
    def setUp(self):
        n = store.now()
        self.ids = [todos.add(f"批量看{i}-{self.id()}", "甲", "等乙", n + 3600, "办完", goal="g", deliver_to="甲") for i in range(2)]

    def test_one_is_unchanged(self):
        self.assertEqual(todos.show([self.ids[0]]), todos._row(todos.get(self.ids[0]), with_logs=True))

    def test_many_equal_each(self):
        r = todos.show(self.ids)
        self.assertEqual(r["todos"], [todos.show([i]) for i in self.ids])

    def test_missing_one_does_not_hide_others(self):
        r = todos.show([self.ids[0], 999999])["todos"]
        self.assertEqual(r[0]["id"], self.ids[0])
        self.assertIn("999999", r[1]["error"])

    def test_all_missing_still_errors(self):
        for ids in ([999999], [999998, 999999]):
            with self.assertRaises(todos.TodoError):
                todos.show(ids)

    def test_cli(self):
        a = build_parser().parse_args(["todo", "show", *map(str, self.ids)])
        self.assertEqual(len(json.loads(todos.main(a))["todos"]), 2)
        a = build_parser().parse_args(["todo", "show", str(self.ids[0])])
        self.assertEqual(json.loads(todos.main(a))["id"], self.ids[0])

    def test_long_logs_trimmed_by_default_and_all_returns_full(self):
        """12-18：todo show 默认首条 + 最近 15 条，--all / --logs 0 看全部；底层 _row 仍给全量"""
        tid = self.ids[0]
        for i in range(1, 25):
            todos.note(tid, f"进展第 {i} 条")
        raw = todos._row(todos.get(tid), with_logs=True)
        self.assertEqual(len(raw["logs"]), 25)

        trimmed = todos.show([tid])
        self.assertEqual(len(trimmed["logs"]), 16)
        self.assertEqual(trimmed["logs"][0]["id"], raw["logs"][0]["id"])
        self.assertEqual(trimmed["logs"][-1]["id"], raw["logs"][-1]["id"])
        self.assertEqual(trimmed["logs_total"], 25)
        self.assertEqual(trimmed["logs_omitted"], 9)
        self.assertIn("--all", trimmed["logs_hint"])

        full = json.loads(todos.main(build_parser().parse_args(["todo", "show", str(tid), "--all"])))
        self.assertEqual(len(full["logs"]), 25)
        self.assertNotIn("logs_omitted", full)

        custom = json.loads(todos.main(build_parser().parse_args(["todo", "show", str(tid), "--logs", "5"])))
        self.assertEqual(len(custom["logs"]), 6)
        self.assertEqual(custom["logs_omitted"], 19)


class DigestMany(unittest.TestCase):
    def test_merge(self):
        def one(date, days, p, *a):
            table = {"A": [("c1", "短")], "c1": [("c1", "长")], "B": [("c2", "短")], None: [("c0", "全")]}
            return {"from": "", "to": "", "conversations": [{"chat_id": c, "t": t} for c, t in table[p]]}
        with mock.patch.object(digest, "digest", one):
            self.assertEqual([c["chat_id"] for c in digest.digest_many(None)["conversations"]], ["c0"])
            self.assertEqual(digest.digest_many(["A", "c1", "B"])["conversations"], [{"chat_id": "c1", "t": "长"}, {"chat_id": "c2", "t": "短"}])
            self.assertEqual(digest.digest_many(["c1", "A"])["conversations"], [{"chat_id": "c1", "t": "长"}])

    def test_cli(self):
        self.assertEqual(build_parser().parse_args(["digest", "--person", "A", "--person", "B"]).person, ["A", "B"])
        self.assertIsNone(build_parser().parse_args(["history"]).person)


class Sheet(unittest.TestCase):
    def test_hint(self):
        self.assertIn("todo show 12 15 18", "\n".join(cheatsheet.lines()))


if __name__ == "__main__":
    unittest.main()
