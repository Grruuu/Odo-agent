import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexapp, warmthread


class FakeConn(codexapp._Base):
    """假的 app-server：照真的次序回事件，记下对话里还剩哪几轮"""
    kind = "stdio"

    def __init__(self):
        super().__init__()
        self.turns, self.seen, self.n, self.closed = [], [], 0, 0
        self.mode = {}      # 第几轮 → 怎么坏
        self.revert = True

    def send(self, obj):
        m, p = obj.get("method"), obj.get("params") or {}
        self.seen.append((m, p))
        if "id" not in obj:
            return
        put = lambda method, **params: self.q.put({"method": method, "params": params})
        if m == "thread/start":
            return self.q.put({"id": obj["id"], "result": {"thread": {"id": "T"}}})
        if m == "turn/start":
            self.n += 1
            tid, bad = f"t{self.n}", self.mode.get(self.n)
            self.turns.append(tid)
            self.q.put({"id": obj["id"], "result": {"turn": {"id": tid}}})
            if bad == "retry":
                return put("error", willRetry=True, error={"message": "429 Too Many Requests"})
            if bad == "fail":
                return put("turn/completed", turn={"status": "failed", "error": {"message": "at capacity"}})
            put("item/completed", item={"type": "commandExecution", "command": "cat a.md"})
            put("item/completed", item={"type": "agentMessage", "text": f"答{self.n}"})
            return put("turn/completed", turn={"status": "completed"})
        if m == "thread/revert":
            if self.revert:
                self.turns = self.turns[:self.turns.index(p["beforeTurnId"])]
            return self.q.put({"id": obj["id"], "result": {}})
        if m == "thread/turns/list":
            return self.q.put({"id": obj["id"], "result": {"data": [{"id": t} for t in self.turns]}})
        self.q.put({"id": obj["id"], "result": {}})

    def close(self):
        self.closed += 1


class WarmTest(unittest.TestCase):
    def setUp(self):
        self.conn = FakeConn()
        p = mock.patch.object(codexapp, "connect", return_value=self.conn)
        p.start()
        self.addCleanup(p.stop)

    def warm(self, **kw):
        return warmthread.Warm("codex", {"ODO_DRY_RUN": "1", "ODO_OWNER": "codex", "ODO_AGENT": "test"}, "/x", model="m", effort="medium",
                               developer="语气", **kw)

    def test_跑完一题就退回热身那一步(self):
        w = self.warm()
        self.assertEqual(self.conn.turns, ["t1", "t2"])
        self.assertEqual(w.ask("甲", 5), (0, "答3", [{"type": "commandExecution", "command": "cat a.md"}]))
        self.assertEqual(self.conn.turns, ["t1", "t2"])
        self.assertEqual(w.ask("乙", 5)[1], "答4")
        self.assertEqual(self.conn.turns, ["t1", "t2"])
        self.assertTrue(w.alive)

    def test_只读_试跑_带语气(self):
        self.warm()
        start = next(p for m, p in self.conn.seen if m == "thread/start")
        self.assertEqual((start["sandbox"], start["developerInstructions"], start["model"]), ("read-only", "语气", "m"))
        self.assertEqual(start["config"]["shell_environment_policy"]["set"]["ODO_DRY_RUN"], "1")
        self.assertEqual(start["config"]["model_reasoning_effort"], "medium")

    def test_没退干净的不再用_答案照用(self):
        w = self.warm()
        self.conn.revert = False
        self.assertEqual(w.ask("甲", 5)[:2], (0, "答3"))
        self.assertFalse(w.alive)
        self.assertEqual(self.conn.closed, 1)
        with self.assertRaises(warmthread.WarmError):
            w.ask("乙", 5)

    def test_没跑成的给退出码_不再用(self):
        w = self.warm()
        self.conn.mode[3] = "fail"
        self.assertEqual(w.ask("甲", 5)[0], codexapp.BUSY)
        self.assertFalse(w.alive)

    def test_模型一直忙等够就停(self):
        w = self.warm()
        self.conn.mode[3] = "retry"
        with mock.patch.object(codexapp, "RETRY_GRACE", 0.05):
            self.assertEqual(w.ask("甲", 5)[0], codexapp.BUSY)

    def test_超时(self):
        w = self.warm()
        self.conn.mode[3] = "retry"
        self.assertEqual(w.ask("甲", 0.05)[0], 124)

    def test_热身没成就关掉(self):
        self.conn.mode[1] = "fail"
        with self.assertRaises(warmthread.WarmError) as e:
            self.warm()
        self.assertEqual(e.exception.code, codexapp.BUSY)   # 限流的认得出来，不当成用不了
        self.assertEqual(self.conn.closed, 1)


if __name__ == "__main__":
    unittest.main()
