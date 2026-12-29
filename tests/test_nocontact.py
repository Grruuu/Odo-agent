"""不主动去找的人（nocontact.py）：名单上的人不找，改找指定的另一位。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import time
import types
import unittest
from unittest import mock

from odo import nocontact, runs, store, todos  # noqa: E402

RULE = {"ou_boss": {"name": "秦立峰（Evan）", "at": r"@\s*(?:秦立峰|Evan)", "instead": "江云舟（Clay）", "instead_id": "ou_clay"}}


def put(mid, cid, sid, t):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000, "update_time": t * 1000,
                          "sender": {"id": sid, "sender_type": "user"}, "body": {"content": json.dumps({"text": "帮我查下"})}})


class NoContactTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats", "users", "todos", "todo_logs"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.now = int(time.time())
        store.upsert_user("ou_boss", "秦立峰（Evan）")
        store.upsert_user("ou_clay", "江云舟（Clay）")
        store.register_chat("oc_boss", "event", "p2p", "ou_boss")
        store.register_chat("oc_clay", "event", "p2p", "ou_clay")
        store.register_chat("oc_grp", "event", "group")
        for rid, chat in (("r_other", "oc_peter"), ("r_boss", "oc_boss")):
            runs.db().execute("INSERT INTO agent_runs(id, chat_id, started_at, status) VALUES(?,?,?, 'running')", (rid, chat, self.now))
        for p in (mock.patch.dict(nocontact.PEOPLE, RULE, clear=True),
                  mock.patch.dict(os.environ, {"ODO_RUN": "r_other", "ODO_OWNER": "codex", "FEISHU_OWNER_OPEN_ID": "ou_owner",
                                               "FEISHU_OWNER_CHAT_ID": "oc_owner"})):
            p.start()
            self.addCleanup(p.stop)

    def gate(self, to, text=None, reply_to=None):
        try:
            nocontact.gate(types.SimpleNamespace(to=to, to_type="chat_id", flow="t", reply_to=reply_to), text)
        except SystemExit as e:
            return e.code
        return 0

    def test_reaching_out_blocked_every_time(self):
        for to in ("oc_boss", "ou_boss", "oc_boss"):
            self.assertEqual(self.gate(to, "能帮忙确认下吗？"), 6)
        self.assertEqual(store.db().execute("SELECT error FROM sends ORDER BY rowid DESC LIMIT 1").fetchone()["error"], "no_contact")
        self.assertEqual(self.gate("oc_clay", "能帮忙确认下吗？"), 0)
        self.assertEqual(self.gate("oc_owner", "@秦立峰 那条撤了"), 0, "跟主人说话不拦")
        self.assertEqual(self.gate("oc_clay", "@秦立峰 之前提过"), 0, "私聊里提到他的名字不是在找他")

    def test_group_mention_blocked(self):
        self.assertEqual(self.gate("oc_grp", '<at user_id="ou_boss"></at> 看下'), 6)
        self.assertEqual(self.gate("oc_grp", "@Evan 看下"), 6)
        self.assertEqual(self.gate("oc_grp", "秦立峰那边的表查到了"), 0)
        put("om_g", "oc_grp", "ou_boss", self.now)
        self.assertEqual(self.gate("oc_grp", '<at user_id="ou_boss"></at> 查到了', reply_to="om_g"), 0)

    def test_he_comes_to_odo_first(self):
        with mock.patch.dict(os.environ, {"ODO_RUN": "r_boss"}):
            self.assertEqual(self.gate("oc_boss", "查到了"), 6, "他没来找过，在办挂在他名下也不算")
            put("om_b", "oc_boss", "ou_boss", self.now - 60)
            self.assertEqual(self.gate("oc_boss", "查到了"), 0)
        self.assertEqual(self.gate("oc_boss", "能帮忙确认下吗？"), 6, "替别人办事的那轮照样不能顺手找他")
        self.assertEqual(self.gate("oc_boss", "查到了", reply_to="om_b"), 0)

    def test_who_says_whom_to_ask(self):
        hit = todos.find_people("秦立峰")[0]
        self.assertTrue(hit["no_contact"])
        self.assertIn("江云舟", hit["note"])
        self.assertNotIn("no_contact", todos.find_people("江云舟")[0])

    def test_handoff_refused(self):
        def a(name):
            return types.SimpleNamespace(to_name=name, title="t", text="x", to=None, message=None, system=None, now=False)
        with self.assertRaises(todos.TodoError) as e:
            todos.handoff_main(a("秦立峰"))
        self.assertIn("江云舟", str(e.exception))
        self.assertIn("已转交", todos.handoff_main(a("江云舟")))

    def test_send_command_goes_through_gate(self):
        from odo import __main__ as m
        for cmd in ("send-note", "send-card", "send-text", "send-image", "send-file", "send-choice", "send-raw"):
            with self.assertRaises(SystemExit) as e:
                m._send(types.SimpleNamespace(cmd=cmd, to="oc_boss", to_type="chat_id", flow="t", reply_to=None))
            self.assertEqual(e.exception.code, 6, cmd)


if __name__ == "__main__":
    unittest.main()
