"""agentroster.py：智能体名单卡。确认一位改一次原卡；默认不说话的群先让主人点一次「发」，卡片和 @ 那条一起发（主人 12-28）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from unittest import mock

from odo import __main__ as cli, agentroster, codexreply, feishu, groups, policy, review, send, silentgroup, store  # noqa: E402

LAB, OPEN = "oc_silent_group", "oc_plain_group"   # 前一个在 setUp 里登记成默认不说话的群
BOSS, BOSS_CHAT = "ou_boss", "oc_boss"


class Fake:
    app_id = "cli_odo"

    def __init__(self):
        self.sent, self.edited, self.fail = [], [], False

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((to, msg_type, json.loads(content), None))
        return {"message_id": f"om_{len(self.sent)}", "chat_id": to, "msg_type": msg_type, "create_time": str(store.now() * 1000),
                "sender": {"id": "cli_odo", "sender_type": "app"}}

    def reply_message(self, mid, msg_type, content, uuid=None, in_thread=False):
        chat = store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (mid,)).fetchone()[0]
        d = self.send_message(chat, msg_type, content)
        self.sent[-1] = (*self.sent[-1][:3], mid)
        return d

    def update_card(self, mid, content, mirror=True):
        if self.fail:
            raise RuntimeError("230011 消息已撤回")
        self.edited.append((mid, json.loads(content)))

    def get_message(self, mid):
        return {}

    def chat_bots(self, chat_id):
        return [{"bot_id": "ou_odo", "bot_name": "Odo"}, {"bot_id": "ou_max", "bot_name": "Max"}, {"bot_id": "ou_malt", "bot_name": "Malt"}]


class RosterTest(unittest.TestCase):
    def setUp(self):
        c = agentroster._db()
        for t in ("agent_roster", "agent_roster_cards", "deferred_sends", "sends", "messages", "choice_cards"):
            try:
                c.execute(f"DELETE FROM {t}")
            except Exception:  # noqa: BLE001  表还没建
                pass
        for ou, name in (("ou_p", "季永安（Perry/豆角）"), ("ou_x", "阿宁"), ("ou_c", "高云帆（Cody/云朵）")):
            c.execute("INSERT OR REPLACE INTO users (open_id, name) VALUES (?,?)", (ou, name))
        for g in (LAB, OPEN):
            store.register_chat(g, "send")
            c.execute("UPDATE chats SET chat_mode='group' WHERE chat_id=?", (g,))
        c.commit()
        store.set_meta("bot", {"open_id": "ou_odo", "app_id": "cli_odo"})
        self.fs = Fake()
        env = {k: v for k, v in os.environ.items() if k not in ("ODO_DEFERRED", "ODO_DEFERRED_ID")}
        for p in (mock.patch("odo.send.client", return_value=self.fs), mock.patch.object(feishu, "client", return_value=self.fs),
                  mock.patch.dict(os.environ, {**env, "ODO_OWNER": "codex", "FEISHU_OWNER_OPEN_ID": BOSS, "FEISHU_OWNER_CHAT_ID": BOSS_CHAT}, clear=True),
                  mock.patch.dict(groups.all_groups(), {LAB: {"name": "项目群", "mention": "anyone", "speak": "confirm", "rules": []}}),
                  mock.patch.object(send, "_pace", False), mock.patch.object(send, "_guard_repeats", False)):
            p.start()
            self.addCleanup(p.stop)
        agentroster.save("ou_p", "ok", "Max", "财务", "经营驾驶舱")
        agentroster.save("ou_c", "asking")

    def _post(self, chat):
        return cli._send(self._args(chat))

    def _args(self, chat, **k):
        from types import SimpleNamespace
        return SimpleNamespace(**{**dict(cmd="roster-post", to=chat, to_type="chat_id", flow=agentroster.FLOW, reply_to=None, text=None, title=None), **k})

    def test_render_counts_and_call_names(self):
        card = json.dumps(agentroster.render(), ensure_ascii=False)
        self.assertIn("智能体名单：已确认 1 / 2", card)
        self.assertIn("**Perry → Max**", card)
        self.assertIn("◌</font> Cody", card)
        self.assertNotIn("季永安", card)      # 主人 12-28：不直呼大名

    def test_post_then_at_everyone_and_update_same_card(self):
        self.assertEqual(self._post(OPEN)["message_id"], "om_1")
        (_, t1, _, _), (_, t2, words, quote) = self.fs.sent
        self.assertEqual((t1, t2, quote), ("interactive", "text", "om_1"))   # 智能体读不到卡片，@ 用普通文字、引用卡片
        self.assertIn('<at user_id="ou_max">', words["text"])
        self.assertIn('<at user_id="ou_malt">', words["text"])
        self.assertNotIn("ou_odo", words["text"])
        self.assertIn("Perry → Max：经营驾驶舱", words["text"])
        r = agentroster.save("ou_c", "ok", "小云-cloud", "数据平台", "有没有某张表")
        self.assertEqual(r["cards"], ["om_1"])
        self.assertEqual(len(self.fs.sent), 2)      # 只改原卡，不另发
        card = json.dumps(self.fs.edited[-1][1], ensure_ascii=False)
        self.assertIn("2 位都确认了", card)
        self.assertNotIn("还在问", card)

    def test_same_again_does_not_touch_card_and_drop_removes(self):
        self._post(OPEN)
        self.assertFalse(agentroster.save("ou_p", "ok", "Max", "财务", "经营驾驶舱")["changed"])
        self.assertEqual(self.fs.edited, [])
        agentroster.save("ou_c", "none")
        self.assertNotIn("Cody", json.dumps(self.fs.edited[-1][1], ensure_ascii=False))

    def test_edit_failure_keeps_roster(self):
        self._post(OPEN)
        self.fs.fail = True
        r = agentroster.save("ou_c", "ok", "小云-cloud", "数据平台", "有没有某张表")
        self.assertIn("已撤回", r["failed"][0])
        self.assertEqual(len(agentroster.rows("ok")), 2)

    def test_ok_needs_all_fields_and_known_person(self):
        with self.assertRaises(ValueError):
            agentroster.save("ou_c", "ok", "小云-cloud")
        with self.assertRaises(ValueError):
            agentroster.save("查无此人", "asking")

    def test_silent_group_asks_boss_once_then_updates_freely(self):
        self.assertTrue(silentgroup.on(LAB))
        r = self._post(LAB)
        self.assertEqual(r["confirm"], "waiting")
        self.assertEqual({s[0] for s in self.fs.sent}, {BOSS_CHAT})     # 群里一条都没有
        self.assertIn("@Max", json.dumps(self.fs.sent[0][2], ensure_ascii=False))
        row = store.db().execute("SELECT * FROM deferred_sends WHERE id=?", (r["queued"],)).fetchone()
        self.assertEqual(row["cmd"], "roster-post")
        self.assertIn("error", review.approve(r["queued"]))             # 主人没点，谁都放不了
        # 他点了：later.run_one 带着编号起同一条命令，两条都放行
        store.set_meta(silentgroup.OK + str(r["queued"]), {"by": "card"})
        store.db().execute("UPDATE deferred_sends SET status='sending' WHERE id=?", (r["queued"],))
        from odo import later
        argv = later._argv(row)
        self.assertEqual(argv[0], "roster-post")
        with mock.patch.dict(os.environ, {"ODO_DEFERRED": "1", "ODO_DEFERRED_ID": str(r["queued"])}):
            cli._send(self._args(LAB, text=json.loads(row["params"])["text"]))
        self.assertEqual([s[0] for s in self.fs.sent[1:]], [LAB, LAB])
        mid = store.db().execute("SELECT message_id FROM agent_roster_cards").fetchone()[0]
        store.db().execute("UPDATE deferred_sends SET status='sent'")
        # 之后名单变了直接改这张；别的办法改它照旧拦
        self.assertEqual(agentroster.save("ou_c", "none")["cards"], [mid])
        with self.assertRaises(send.SilentSend):
            silentgroup.gate_edit(mid)

    def test_dev_session_cannot_post(self):
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_123e4567-e89b-12d3-a456-426614174000"}), mock.patch.object(send, "_guard_claude", True), \
                self.assertRaises(send.RepeatSend):
            self._post(OPEN)
        self.assertEqual(self.fs.sent, [])

    def test_asking_shows_up_in_reply_prompt(self):
        self.assertTrue(agentroster.is_asking("ou_c"))
        self.assertFalse(agentroster.is_asking("ou_p"))
        self.assertFalse(agentroster.is_asking(None))

    def test_policy(self):
        self.assertEqual(policy.tool_of(["roster", "list"]), ("roster list", "read"))
        self.assertEqual(policy.tool_of(["roster", "set", "Cody"])[1], "write")
        self.assertEqual(policy.tool_of(["roster-post", "--to", LAB])[1], "send")


if __name__ == "__main__":
    unittest.main()
