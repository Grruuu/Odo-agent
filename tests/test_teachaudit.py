"""每日带教确定性审计（teachaudit.py）：核对健康、7 类「人做不到的」、隐私会话脱敏、空转队列。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import unittest
from unittest import mock

from odo import runs, store, teachaudit, todos  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


class TeachAuditTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        for t in ("sends", "messages", "chats", "todos", "todo_logs"):
            c.execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("DELETE FROM agent_events")

    @mock.patch("odo.botconfig.PRIVATE_CHATS", ("张小雨",))
    def test_detects_unhuman_and_redacts_amy(self):
        c = store.db()
        c.execute("INSERT INTO chats(chat_id, name) VALUES ('oc_a', '小唐')")
        c.execute("INSERT INTO chats(chat_id, name) VALUES ('oc_private_chat', '张小雨（Nina）')")
        # 2026-11-30 23:30 北京时间（深夜 + 系统日志腔）
        night = int(datetime.datetime(2026, 11, 30, 23, 30, tzinfo=BJ).timestamp())
        c.execute(
            "INSERT INTO sends(message_id, chat_id, flow, owner, content, sent_at) VALUES (?,?,?,?,?,?)",
            ("om_1", "oc_a", "crm.reply", "codex", "已经写好，读回一致，下一步：等确认", night),
        )
        c.execute(
            "INSERT INTO sends(message_id, chat_id, flow, owner, content, sent_at) VALUES (?,?,?,?,?,?)",
            ("om_2", "oc_private_chat", "crm.reply", "codex", "机密正文不该出现", night),
        )
        res = teachaudit.audit(since_ts=night - 3600, now=night + 60)
        self.assertEqual(len(res["unhuman"]["night_send"]), 1)
        self.assertGreaterEqual(len(res["unhuman"]["style_leaks"]), 1)
        # 隐私会话：只计数，正文不出现在输出报告里
        self.assertEqual(res["private_unhuman_counts"].get("night_send"), 1)
        txt = teachaudit.format_report(res)
        self.assertNotIn("机密正文不该出现", txt)
        self.assertIn("隐私会话", txt)

    def test_stale_todos_and_health(self):
        runs.start("r_a1_1111", kind="回复", agent="reply", subject="A", executor="codex", model="m", effort="high", resumed=0)
        runs.end("r_a1_1111", status="timeout", stop_reason="timeout", code=124, outcome="unknown")
        now = store.now()
        tid = todos.add("长期卡着", "小唐", "等回话", now + 3600, "拿到答复", goal="拿答复", deliver_to="小唐")
        store.db().execute("UPDATE todos SET checks=6 WHERE id=?", (tid,))
        res = teachaudit.audit(since_ts=now - 3600, now=now + 60)
        self.assertEqual(res["health"]["timeout"], 1)
        self.assertEqual(len(res["stale_todos"]), 1)
        self.assertEqual(res["stale_todos"][0]["id"], tid)


if __name__ == "__main__":
    unittest.main()
