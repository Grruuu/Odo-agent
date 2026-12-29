"""加接管要主人本人点确认卡。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import itertools
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from odo import choices, feishu, pending, policy, send, store  # noqa: E402
from odo.__main__ import main  # noqa: E402

BOSS, BOSS_CHAT = "ou_gru", "oc_gru"
CLAUDE = "local_11111111-2222-3333-4444-555555555555"
_ids = itertools.count(1)


class TakeoverConfirmTest(unittest.TestCase):
    def setUp(self):
        db = store.db()
        for table in ("sends", "messages", "choice_cards", "card_actions"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM meta WHERE key LIKE 'takeover%'")
        db.commit()
        store.register_chat("oc_xiaohe", "test", chat_mode="p2p", peer_open_id="ou_xiaohe")
        store.upsert_user("ou_xiaohe", "周小禾（Nina）")
        self.client = mock.create_autospec(feishu.Client, instance=True)
        self.client.send_message.side_effect = lambda to, *a, **k: {"message_id": f"om_tk{next(_ids)}", "chat_id": to}
        self.client.get_message.return_value = None
        self.results = []
        patches = [mock.patch.object(feishu, "_client", self.client),
                   mock.patch.object(choices.threading, "Thread"),   # 点完不另起线程，测试里自己调 on_choice
                   mock.patch.object(choices, "card_result", lambda mid, flow, tag, lines, **k: self.results.append((tag[0], lines)) or True),
                   mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                   mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": BOSS, "FEISHU_OWNER_CHAT_ID": BOSS_CHAT, "ODO_OWNER": CLAUDE})]
        for field in ("_guard_repeats", "_pace"):
            patches.append(mock.patch.object(send, field, False))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def ask(self, chat="oc_xiaohe", note="主人让这个会话接着跟她对账", hours=72, owner_name="claude"):
        return pending.takeover_ask(chat, owner_name, hours, note)

    def click(self, mid, who=BOSS, i=0):
        r = choices.handle_action({"context": {"open_message_id": mid}, "operator": {"open_id": who},
                                   "action": {"value": {"odo": "choice", "i": i}}})
        pending.on_choice(mid)
        return r

    def cards(self):
        return [c for c in self.client.send_message.call_args_list]

    def test_set_only_asks_owner_and_changes_nothing(self):
        r = self.ask()
        self.assertEqual(r["status"], "waiting")
        self.assertIn("还没接管", r["note"])
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))
        self.assertEqual(pending.takeovers(), [])
        sent = self.cards()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].args[0], BOSS_CHAT)   # 卡只发给主人
        card = json.dumps(json.loads(sent[0].args[2]), ensure_ascii=False)
        for want in ("周小禾（Nina） 的私聊", "claude，3 天", "主人让这个会话接着跟她对账", "Claude 会话", "同意", "不加"):
            self.assertIn(want, card)
        row = store.db().execute("SELECT allowed, flow FROM choice_cards WHERE message_id=?", (r["message_id"],)).fetchone()
        self.assertEqual((json.loads(row["allowed"]), row["flow"]), ([BOSS], pending.TAKEOVER_FLOW))

    def test_owner_agrees_then_it_takes_effect(self):
        mid = self.ask(hours=48)["message_id"]
        before = store.now()
        self.assertEqual(self.click(mid)["toast"]["type"], "success")
        t = store.get_meta("takeover:oc_xiaohe")
        self.assertEqual((t["owner"], t["approved_by"], t["card"]), ("claude", BOSS, mid))
        self.assertTrue(before + 48 * 3600 <= t["until"] <= store.now() + 48 * 3600)   # 从他点的那一刻算
        self.assertEqual(pending.takeover_owner("oc_xiaohe"), "claude")
        self.assertEqual(self.results[-1][0], "已接管")
        self.assertTrue(send._claude_keeps({"oc_xiaohe"}))   # 这之后 Claude 会话才能直接给她发
        pending.on_choice(mid)   # 再来一次回调不重复办
        self.assertEqual(len(self.results), 1)

    def test_someone_else_clicking_does_not_count(self):
        mid = self.ask()["message_id"]
        self.assertEqual(self.click(mid, who="ou_xiaohe")["toast"]["type"], "warning")
        self.assertEqual(choices.get_choice(mid)["status"], "open")
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))
        self.assertEqual(self.results, [])

    def test_click_recorded_under_another_operator_is_ignored(self):
        """卡片的 allowed 之外再对一次点的人：库里记的不是主人就不办"""
        mid = self.ask()["message_id"]
        store.db().execute("""UPDATE choice_cards SET status='chosen', chosen_index=0, chosen_label=?, chosen_value='"x"',
                              operator='ou_xiaohe', chosen_at=? WHERE message_id=?""", (pending.TAKEOVER_YES, store.now(), mid))
        store.db().commit()
        pending.on_choice(mid)
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))

    def test_owner_declines(self):
        mid = self.ask()["message_id"]
        self.click(mid, i=1)
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))
        self.assertEqual(store.get_meta(pending.TAKEOVER_REQ + mid)["status"], "declined")
        self.assertEqual(self.results[-1][0], "没加")

    def test_stale_card_expires(self):
        mid = self.ask()["message_id"]
        rec = store.get_meta(pending.TAKEOVER_REQ + mid)
        store.set_meta(pending.TAKEOVER_REQ + mid, {**rec, "at": store.now() - pending.TAKEOVER_REQ_TTL - 1})
        self.click(mid)
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))
        self.assertEqual(self.results[-1][0], "已过期")

    def test_no_second_card_while_first_is_waiting(self):
        a = self.ask()
        b = self.ask(note="再提一次")
        self.assertEqual(b["message_id"], a["message_id"])
        self.assertEqual(len(self.cards()), 1)
        self.ask(owner_name="someone-else")   # 换了接管人是另一件事
        self.assertEqual(len(self.cards()), 2)

    def test_needs_reason_and_owner_configured(self):
        with self.assertRaises(pending.TakeoverError):
            self.ask(note="  ")
        with self.assertRaises(pending.TakeoverError):
            self.ask(hours=0)
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": ""}):
            with self.assertRaises(pending.TakeoverError):
                self.ask()
        self.assertEqual(self.cards(), [])
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))

    def _cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_cli_set_waits_for_owner_and_existing_ones_untouched(self):
        store.set_meta("takeover:oc_aning", {"owner": "claude", "until": store.now() + 10 ** 9, "note": "主人 11-27", "at": 1})
        code, out, _ = self._cli("takeover", "set", "oc_xiaohe", "--note", "主人让接着跟她对账")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "waiting")
        code, out, _ = self._cli("takeover", "list")
        self.assertEqual([t["chat_id"] for t in json.loads(out)], ["oc_aning"])   # 新的没生效，原来那条原样
        self.assertEqual(store.get_meta("takeover:oc_aning")["at"], 1)
        code, _, _ = self._cli("takeover", "set", "oc_xiaohe")
        self.assertNotEqual(code, 0)   # 没写原因不发卡
        self.assertEqual(len(self.cards()), 1)

    def test_tier_and_dry_run(self):
        self.assertEqual(policy.tool_of(["takeover", "set", "oc_xiaohe", "--note", "x"]), ("takeover set", "send"))
        self.assertEqual(policy.tool_of(["takeover", "list"]), ("takeover list", "read"))
        self.assertFalse(policy.dry_ok(["takeover", "set", "oc_xiaohe", "--note", "x"]))   # 试跑不真发卡


    # ---- 撤接管也要主人点----
    def held(self, chat="oc_xiaohe"):
        store.set_meta(f"takeover:{chat}", {"owner": "claude", "until": store.now() + 10 ** 9, "note": "主人 11-27", "at": 1})

    def test_clear_only_asks_owner_and_keeps_takeover(self):
        self.held()
        r = pending.takeover_clear_ask("oc_xiaohe", "这个会话不跟她了")
        self.assertEqual(r["status"], "waiting")
        self.assertIn("还没撤", r["note"])
        self.assertEqual(pending.takeover_owner("oc_xiaohe"), "claude")
        sent = self.cards()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].args[0], BOSS_CHAT)
        card = json.dumps(json.loads(sent[0].args[2]), ensure_ascii=False)
        for want in ("周小禾（Nina） 的私聊", "这个会话不跟她了", "Claude 会话", "同意", "不撤"):
            self.assertIn(want, card)
        self.assertEqual(pending.takeover_clear_ask("oc_xiaohe", "再提")["message_id"], r["message_id"])   # 卡没点不发第二张
        self.assertEqual(len(self.cards()), 1)

    def test_clear_owner_agrees(self):
        self.held()
        mid = pending.takeover_clear_ask("oc_xiaohe", "不跟了")["message_id"]
        self.click(mid)
        self.assertIsNone(pending.takeover_owner("oc_xiaohe"))
        self.assertEqual(self.results[-1][0], "已撤")
        self.assertFalse(send._claude_keeps({"oc_xiaohe"}))

    def test_clear_others_click_or_decline_keeps_it(self):
        self.held()
        mid = pending.takeover_clear_ask("oc_xiaohe", "不跟了")["message_id"]
        self.click(mid, who="ou_xiaohe")
        self.assertEqual(pending.takeover_owner("oc_xiaohe"), "claude")
        self.click(mid, i=1)
        self.assertEqual(pending.takeover_owner("oc_xiaohe"), "claude")
        self.assertEqual(self.results[-1][0], "没撤")

    def test_clear_nothing_held_sends_nothing(self):
        r = pending.takeover_clear_ask("oc_xiaohe", "不跟了")
        self.assertFalse(r["cleared"])
        self.assertEqual(self.cards(), [])
        with self.assertRaises(pending.TakeoverError):
            pending.takeover_clear_ask("oc_xiaohe", " ")

    def test_cli_clear_does_not_clear_directly(self):
        self.held("oc_aning")
        code, out, _ = self._cli("takeover", "clear", "oc_aning", "--note", "试")
        self.assertEqual((code, json.loads(out)["status"]), (0, "waiting"))
        self.assertEqual(pending.takeover_owner("oc_aning"), "claude")
        code, _, _ = self._cli("takeover", "clear", "oc_aning")
        self.assertNotEqual(code, 0)
        self.assertEqual(policy.tool_of(["takeover", "clear", "oc_aning", "--note", "x"]), ("takeover clear", "send"))
        self.assertFalse(policy.dry_ok(["takeover", "clear", "oc_aning", "--note", "x"]))


if __name__ == "__main__":
    unittest.main()
