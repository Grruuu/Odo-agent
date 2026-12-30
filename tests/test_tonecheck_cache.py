import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import types
import unittest
from unittest import mock

from odo import tonecheck


def args(**kw):
    base = dict(recheck=None, case=None, resume=None, jobs=1, effort=None, model=None, timeout=None,
                show=False, save=False, out=None, fresh=False)
    base.update(kw)
    return types.SimpleNamespace(**base)


CASES = [{"id": i, "intent": "x", "to": "小林", "said": "到了嘛", "facts": "到了"} for i in ("甲", "乙")]


class ToneCacheTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.p = [mock.patch.object(tonecheck, "CACHE", os.path.join(d, "c.json")),
                  mock.patch.object(tonecheck, "BASE", os.path.join(d, "none.json")),
                  mock.patch.object(tonecheck, "load_cases", lambda names=None: list(CASES)),
                  mock.patch.object(tonecheck, "carried", lambda: self.fp),
                  mock.patch.object(tonecheck, "gate", lambda c, text: []),
                  mock.patch.object(tonecheck, "score", lambda c, text: [])]
        for x in self.p:
            x.start()
        self.fp = "v1"
        self.calls = []
        self.bad = set()
        self.deps = {}
        self.disk = {}      # 文件现在的样子

        def run(c, effort=None, model=None, timeout=None, pool=None):
            self.calls.append(c["id"])
            return {"id": c["id"], "intent": "x", "want_soft": False, "text": "好", "deps": self.deps.get(c["id"], {}),
                    "problems": ["坏"] if c["id"] in self.bad else []}
        self.p.append(mock.patch.object(tonecheck, "deps", lambda reads: {r: self.disk.get(r) for r in reads}))
        self.p[-1].start()
        self.p.append(mock.patch.object(tonecheck, "run_case", run))
        self.p[-1].start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_passed_and_unchanged_are_reused(self):
        self.bad = {"乙"}
        tonecheck.main(args())
        self.assertEqual(sorted(self.calls), ["乙", "甲"])
        self.calls.clear()
        tonecheck.main(args())
        self.assertEqual(self.calls, ["乙"])   # 没过的每次都重跑

    def test_changed_files_or_fresh_or_save_rerun(self):
        tonecheck.main(args())
        self.calls.clear()
        self.fp = "v2"
        tonecheck.main(args())
        self.assertEqual(sorted(self.calls), ["乙", "甲"])
        self.calls.clear()
        tonecheck.main(args(fresh=True))
        self.assertEqual(len(self.calls), 2)
        self.calls.clear()
        tonecheck.main(args(save=True))
        self.assertEqual(len(self.calls), 2)

    def test_只有读过那个文件的才重跑(self):
        self.disk = {"codex/group-chat.md": "1", "codex/handbook.md": "1"}
        self.deps = {"甲": {"codex/group-chat.md": "1"}, "乙": {"codex/handbook.md": "1"}}
        tonecheck.main(args())
        self.calls.clear()
        self.disk["codex/group-chat.md"] = "2"
        tonecheck.main(args())
        self.assertEqual(self.calls, ["甲"])

    def test_跑到一半读的文件变了就不记(self):
        self.deps = {"甲": None}
        tonecheck.main(args())
        self.calls.clear()
        tonecheck.main(args())
        self.assertEqual(self.calls, ["甲"])

    def test_判分变了先拿旧稿重判_判不过才重跑(self):
        tonecheck.main(args())
        self.calls.clear()
        with mock.patch.object(tonecheck, "score", lambda c, text: ["不行"] if c["id"] == "乙" else []):
            tonecheck.main(args())
        self.assertEqual(self.calls, ["乙"])

    def test_effort_is_part_of_key(self):
        tonecheck.main(args())
        self.calls.clear()
        tonecheck.main(args(effort="low"))
        self.assertEqual(len(self.calls), 2)

    def test_expired_rerun(self):
        tonecheck.main(args())
        self.calls.clear()
        with mock.patch.object(tonecheck.time, "time", return_value=tonecheck.time.time() + tonecheck.CACHE_TTL + 5):
            tonecheck.main(args())
        self.assertEqual(len(self.calls), 2)

    def test_fingerprint_ignores_notes_but_sees_handbook(self):
        root = tempfile.mkdtemp()
        for sub in ("codex/evals", "codex/参考", "codex/图", ".agents/skills/odo-foo", "agents"):
            os.makedirs(os.path.join(root, sub), exist_ok=True)
        def w(rel, text):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(text)
        w("codex/handbook.md", "a"); w("codex/tone.md", "a"); w("agents/reply.md", "a")
        w("codex/notes.md", "a"); w("codex/evals/tone.json", "[]")
        w("codex/learned.md", "a"); w("codex/pitfalls.md", "a")
        w("codex/参考/模型额度.py", "a"); w("codex/图/demo.png", "a"); w("codex/.DS_Store", "a")
        w(".agents/skills/odo-foo/SKILL.md", "a")
        if True:
            a = tonecheck.fingerprint(root)
            w("codex/notes.md", "b"); w("codex/evals/tone.json", "[1]")
            w("codex/learned.md", "b"); w("codex/pitfalls.md", "b")
            w("codex/参考/模型额度.py", "b"); w("codex/图/demo.png", "b"); w("codex/.DS_Store", "b")
            w(".agents/skills/odo-foo/SKILL.md", "b")
            self.assertEqual(a, tonecheck.fingerprint(root))
            w("codex/handbook.md", "b")
            self.assertNotEqual(a, tonecheck.fingerprint(root))
            b = tonecheck.fingerprint(root)
            w("codex/tone.md", "b")
            self.assertNotEqual(b, tonecheck.fingerprint(root))


class ReadsTest(unittest.TestCase):
    """跑过的命令 → 读过的文件"""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        for rel in ("codex/wording-samples.md", "codex/handbook.md", "codex/handbook/找谁.md", "codex/notes.md", "odo/identity.py"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            self.write(rel, "a")

    def write(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def reads(self, *cmds):
        return tonecheck.reads_of([{"command": c, "cwd": self.root} for c in cmds], self.root)

    def test_认得出的(self):
        self.assertEqual(self.reads("/bin/zsh -lc \"grep -nE '你是谁|自我介绍' codex/wording-samples.md; head -70 odo/identity.py\""),
                         {"codex/wording-samples.md", "odo/identity.py"})
        self.assertEqual(self.reads("rg -n '签收' codex/wording-samples.md | head -12"), {"codex/wording-samples.md"})
        self.assertEqual(self.reads("cd codex && cat handbook.md"), {"codex/handbook.md"})
        self.assertEqual(self.reads("grep -rn 找谁 codex/handbook"), {"codex/handbook"})
        self.assertEqual(self.reads("date"), set())
        self.assertEqual(self.reads(), set())

    def test_认不出的算全部(self):
        for cmd in ("grep -n x codex/handbook/*.md", "cat codex/{handbook,wording-samples}.md", "rg 签收", "cat 'codex/handbook.md", "grep -rn x ."):
            self.assertIn(tonecheck.ALL, self.reads(cmd), cmd)

    def test_目录里动了哪个都算变(self):
        a = tonecheck.deps({"codex/handbook"}, self.root)
        self.write("codex/handbook/找谁.md", "b")
        self.assertNotEqual(a, tonecheck.deps({"codex/handbook"}, self.root))

    def test_随手记不算(self):
        self.assertEqual(tonecheck.deps({"codex/notes.md"}, self.root), {})

    def test_跑的时候改过(self):
        t = os.path.getmtime(os.path.join(self.root, "codex/handbook.md"))
        self.assertTrue(tonecheck._touched({"codex/handbook.md"}, t - 1, self.root))
        self.assertTrue(tonecheck._touched({tonecheck.ALL}, t - 1, self.root))
        self.assertFalse(tonecheck._touched({"codex/handbook.md"}, t + 5, self.root))


class PoolTest(unittest.TestCase):
    """热对话轮着用；没跑成的那题按老办法新开一条"""
    C = {"id": "x", "intent": "blocked", "to": "小林", "said": "能发吗", "facts": "差 2 支脚架"}

    def setUp(self):
        from odo import codexreply, warmthread
        self.made, self.answers = [], []
        test = self

        class Fake:
            def __init__(self, codex, env, cwd, **kw):
                self.alive, self.kw, self.env, self.closed = True, kw, env, 0
                test.made.append(self)

            def ask(self, prompt, timeout):
                got = test.answers.pop(0)
                if isinstance(got, Exception):
                    raise got
                if got[0]:
                    self.alive = False
                return got

            def close(self):
                self.closed += 1
        self.Fake, self.warmthread = Fake, warmthread
        self.p = [mock.patch.object(warmthread, "Warm", Fake), mock.patch.object(codexreply, "model_cooling", return_value=False),
                  mock.patch.object(codexreply, "_run_codex", return_value=(0, "t", "还差 2 支脚架，我再查"))]
        self.old = [x.start() for x in self.p][2]
        self.addCleanup(lambda: [x.stop() for x in self.p])
        self.pool = tonecheck.WarmPool(9)

    def run1(self):
        return tonecheck.run_case(self.C, pool=self.pool)

    def test_一条接着用_试跑只读(self):
        cmd = {"command": "head -3 odo/identity.py", "cwd": tonecheck.ROOT}   # 发版包里没有 codex/，读个两边都有的
        self.answers = [(0, "还差 2 支脚架", [cmd]), (0, "还差 2 支脚架哦", [])]
        a, b = self.run1(), self.run1()
        self.assertEqual((a["text"], b["text"]), ("还差 2 支脚架", "还差 2 支脚架哦"))
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.made[0].env["ODO_DRY_RUN"], "1")
        self.assertEqual(self.made[0].env["ODO_AGENT"], "test")
        self.assertNotIn("sandbox", self.made[0].kw)    # 用 Warm 的默认：只读
        self.assertFalse(self.old.called)
        self.assertNotIn(tonecheck.ALL, a["deps"])

    def test_没跑成就新开一条补上_这条不再用(self):
        self.answers = [(75, "", []), (0, "还差 2 支脚架", [])]
        self.assertEqual(self.run1()["text"], "还差 2 支脚架，我再查")
        self.assertEqual(self.old.call_count, 1)
        self.run1()
        self.assertEqual(len(self.made), 2)

    def test_连着坏几条就都走老办法(self):
        self.answers = [RuntimeError("不认 revert")] * 9
        with mock.patch("sys.stderr"):
            for _ in range(5):
                self.run1()
        self.assertEqual((len(self.made), self.old.call_count), (tonecheck.WARM_MISSES, 5))

    def test_每次都退不回去的也算坏(self):
        class Stuck(self.Fake):
            def ask(self, prompt, timeout):
                self.alive = False
                return 0, "还差 2 支脚架", []
        with mock.patch.object(self.warmthread, "Warm", Stuck), mock.patch("sys.stderr"):
            for _ in range(5):
                self.run1()
        self.assertEqual((len(self.made), self.old.call_count), (tonecheck.WARM_MISSES, 5 - tonecheck.WARM_MISSES))

    def test_热身碰上限流_只有那题走老办法(self):
        busy = self.warmthread.WarmError("429", 75)
        self.answers = [busy] * 4 + [(0, "还差 2 支脚架", [])] * 2
        for _ in range(6):
            self.run1()
        self.assertEqual(self.old.call_count, 4)
        self.assertEqual(len(self.made), 5)     # 恢复以后又接着共用一条

    def test_就一两题不热身(self):
        self.pool = tonecheck.WarmPool(2)
        self.answers = [(0, "还差 2 支脚架", [])]
        self.run1()
        self.assertEqual(self.made[0].kw["hellos"], 0)


if __name__ == "__main__":
    unittest.main()
