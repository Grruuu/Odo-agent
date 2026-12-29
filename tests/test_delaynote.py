"""delaynote.py：回晚了交代一句，只说真的在忙的事（主人 12-01）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from unittest import mock

from odo import codexreply, delaynote, pending, people, runs, store  # noqa: E402

NOW = 1_800_000_000


def run(rid, agent, chat, start, end):
    runs.db().execute("INSERT INTO agent_runs(id, agent, chat_id, started_at, ended_at) VALUES(?,?,?,?,?)", (rid, agent, chat, start, end))


class WaitTest(unittest.TestCase):
    def setUp(self):
        runs.db().execute("DELETE FROM agent_runs")

    def test_wait_counts_from_first_of_the_burst(self):
        m = 60_000
        self.assertEqual(delaynote.wait_from([0, 100 * m, 120 * m], 125 * m), 100 * m, "「在吗」之前 20 分钟问的也算，隔了一个多小时的不算")
        self.assertEqual(delaynote.wait_from([], 5 * m), 5 * m)

    def test_doing_only_real_other_work(self):
        s = NOW - 1200
        run("r1", "group", "oc_g", s + 60, s + 400)
        run("r2", "reply", "oc_other", s - 500, s + 200)
        run("r3", "reply", "oc_c", s, s + 900)           # 这段对话自己的
        run("r4", "review", "", s, s + 900)              # 内部的不说
        run("r5", "todo", "", s + 10, s + 25)            # 太短
        run("r6", "job", "", NOW - 9 * 3600, None)       # 进程断过，没记结束
        run("r7", "todo", "", s - 900, s - 10)           # 等之前就跑完了
        self.assertEqual(delaynote.doing("oc_c", s, NOW), ["在群里处理事情", "在回其他同事"])

    def test_nothing_recorded(self):
        self.assertEqual(delaynote.doing("oc_c", NOW - 1200, NOW), [])


class LinesTest(unittest.TestCase):
    def item(self, why="busy", doing=(), explained=False, **kw):
        return dict({"due_why": why, "reason": "crm", "wait": {"from_ms": (NOW - 900) * 1000, "doing": list(doing), "explained": explained}}, **kw)

    def test_real_work(self):
        p = "\n".join(delaynote.lines(self.item(doing=["在群里处理事情"])))
        self.assertIn("在群里处理事情", p)
        self.assertIn("满 10 分钟", p)
        self.assertIn("满 20 分钟", p)

    def test_no_record_means_no_excuse(self):
        self.assertIn("别编在忙什么", "\n".join(delaynote.lines(self.item())))
        self.assertNotIn("真的在", "\n".join(delaynote.lines(self.item())))

    def test_silent_cases(self):
        self.assertEqual(delaynote.lines(self.item(why="morning")), [], "隔夜不解释")
        self.assertEqual(delaynote.lines(self.item(why="night")), [])
        self.assertEqual(delaynote.lines(self.item(why="lunch")), [], "午休前台当场说过 12 点半回来")
        self.assertEqual(delaynote.lines(self.item(explained=True)), [], "三小时内说过")
        self.assertEqual(delaynote.lines(self.item(), overlap=True), [], "漏看的另有说法")
        self.assertEqual(delaynote.lines(self.item(reason="owner_followup")), [])
        self.assertEqual(delaynote.lines({"reason": "crm", "due_why": "busy"}), [], "服务端还是旧版、没有 wait")

    def test_explained_window(self):
        f = lambda ago, x: delaynote.wait_info("oc_c", [], NOW * 1000, [((NOW - ago) * 1000, x)], NOW)["explained"]
        self.assertTrue(f(3600, "让你久等啦，这单发了"))
        self.assertFalse(f(4 * 3600, "让你久等啦，这单发了"))
        self.assertFalse(f(3600, "这单还在等审批"))


class PendingWaitTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        store.register_chat("oc_c", "event", "p2p", "ou_amy")
        self.ps = [mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                   mock.patch.object(people, "profile", return_value={"open_id": "ou_amy", "name": "张小雨", "tier": "pinned", "route": "crm"})]
        [p.start() for p in self.ps]

    def tearDown(self):
        [p.stop() for p in self.ps]

    def put(self, mid, text, t):
        store.upsert_message({"message_id": mid, "chat_id": "oc_c", "msg_type": "text", "create_time": t * 1000, "update_time": t * 1000,
                              "sender": {"id": "ou_amy", "sender_type": "user"}, "body": {"content": json.dumps({"text": text})}})

    def test_pending_carries_wait_into_prompt(self):
        self.put("om_0", "哈哈哈谢谢", NOW - 1400)
        self.put("om_1", "帮我查下 Chris 那单", NOW - 1200)
        self.put("om_2", "在吗", NOW - 120)
        run("r1", "group", "oc_g", NOW - 1000, NOW - 500)
        it = pending.pending(now=NOW)[0]
        self.assertEqual(it["wait"], {"from_ms": (NOW - 1200) * 1000, "doing": ["在群里处理事情"], "explained": False})
        it["due_why"] = "busy"
        self.assertIn("【等了多久】", "\n".join(codexreply._history_lines(it)))
        for reason in ("crm", "general"):
            with mock.patch.object(codexreply, "background_lines", return_value=[]):
                self.assertEqual(codexreply.build_prompt(dict(it, reason=reason)).count("【等了多久】"), 1)


if __name__ == "__main__":
    unittest.main()


class ShiftTest(unittest.TestCase):
    """上班啦 / 下班啦（主人 12-01）"""
    import datetime as _dt
    BJ = _dt.timezone(_dt.timedelta(hours=8))

    def at(self, s):
        import datetime
        return int(datetime.datetime.fromisoformat(s).replace(tzinfo=self.BJ).timestamp())

    def test_clock_in_after_overnight(self):
        now = self.at("2026-12-02T09:12:00")   # 周三
        out = "\n".join(delaynote.shift_lines({"due_why": "morning", "recent": []}, now))
        self.assertIn("【上班啦】", out)
        said = {"due_why": "morning", "recent": [{"who": "Odo", "at": "12-02 09:05:00", "text": "早呀，Odo 上班啦～"}]}
        self.assertEqual(delaynote.shift_lines(said, now), [], "当天说过就不再说")
        self.assertEqual(delaynote.shift_lines({"due_why": "now", "recent": []}, now), [], "上班时间来的不说")

    def test_clock_out_late_or_soon(self):
        out = "\n".join(delaynote.shift_lines({"due_why": "urgent", "recent": []}, self.at("2026-12-02T21:30:00")))
        self.assertIn("【下班啦】", out)
        self.assertIn("明早", out)
        self.assertIn("【下班啦】", "\n".join(delaynote.shift_lines({"due_why": "now", "recent": []}, self.at("2026-12-02T19:50:00"))))
        self.assertEqual(delaynote.shift_lines({"due_why": "now", "recent": []}, self.at("2026-12-02T16:00:00")), [])
        fri = "\n".join(delaynote.shift_lines({"due_why": "talking", "recent": []}, self.at("2026-12-04T20:10:00")))
        self.assertIn("12 月 7 日早上", fri, "周五下班说下个上班日")
        said = {"due_why": "talking", "recent": [{"who": "Odo", "at": "12-02 20:01:00", "text": "Odo 要下班啦，明早接着看"}]}
        self.assertEqual(delaynote.shift_lines(said, self.at("2026-12-02T20:20:00")), [])
