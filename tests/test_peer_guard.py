"""同事一条同时 @ 了机器人和别的智能体，那边先办了：机器人看得到另一个是谁，发之前先拦一次、给它看（send.find_peer）。

防的是：同事同时 @ 两个智能体「你和某人说」，两边各私聊那个人说了一遍。不发网络请求，飞书客户端用假的。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import os
import time
import unittest
from unittest import mock

from odo import codexreply, grouppending, people, runs, send, store  # noqa: E402

_ids = itertools.count(1)
G, LAN = "oc_peer_grp", "oc_lan"
BOT, PICO, PICO_APP, MAX, HE = "ou_bot", "ou_pico", "cli_pico", "ou_max", "ou_he"


def put(mid, text, t, sid=HE, sender="user", ats=(), parent=None, cid=G):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000, "update_time": t * 1000,
                          "sender": {"id": sid, "sender_type": sender}, "body": {"content": json.dumps({"text": text})}, "parent_id": parent,
                          "mentions": [{"id": i, "key": f"@_user_{n + 1}", "name": name} for n, (i, name) in enumerate(ats)] or None})


BOTH = ((BOT, "Odo"), (PICO, "Pico"))
ASK = "@_user_1 @_user_2 你和小岚说，周表只填一行就好"
DONE = "已私聊小岚同步：周表只留整号那一行"
TELL = "小禾让我跟你说一声，周表以后只填整号那一行"


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((to, content))
        return {"message_id": f"om_p{next(_ids)}", "chat_id": to}

    def reply_message(self, quote, msg_type, content, uuid=None):
        self.sent.append((quote, content))
        return {"message_id": f"om_p{next(_ids)}", "chat_id": G}


class PeerGuardTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "users"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.now = int(time.time())
        store.set_meta("bot", {"open_id": BOT, "app_id": "cli_odo1"})
        store.add_bots({PICO: "Pico", PICO_APP: "Pico", MAX: "Max"}, {})
        store.register_chat(G, "event", "group", None)
        store.register_chat(LAN, "event", "p2p", "ou_lan")
        self.fake = FakeClient()
        for p in (mock.patch.object(send, "client", return_value=self.fake),
                  mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                  mock.patch.dict(os.environ, {"ODO_RUN": "r_peer", "ODO_OWNER": "codex",
                                               "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                  mock.patch.object(people, "profile", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def run_for(self, mid, started, rid="r_peer"):
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, status) VALUES(?,?,?,?, 'running')", (rid, G, mid, started))
        runs.db().commit()

    def tell(self, ok=True):
        if ok:
            send.send_note(LAN, TELL, "t")
            self.assertEqual(len(self.fake.sent), 1)
            return ""
        with self.assertRaises(send.PeerSend) as e:
            send.send_note(LAN, TELL, "t")
        self.assertEqual(self.fake.sent, [])
        return str(e.exception)

    def test_other_agent_did_it_first_blocks_once(self):
        put("om_ask", ASK, self.now - 120, ats=BOTH)
        self.run_for("om_ask", self.now - 60)
        put("om_n", DONE, self.now - 60, sid=PICO, sender="bot", parent="om_ask")   # 跟开跑同一秒，开场没带上
        said = self.tell(ok=False)
        self.assertIn(DONE, said)
        self.assertIn("Pico（om_n）", said)
        self.assertEqual(runs.unsent(LAN, self.now - 100), [], "看完不发是多半该做的，不当成漏发去补")
        self.tell()   # 真是另一件事：再发一次放行

    def test_matches_same_agent_by_name_without_quote(self):
        put("om_ask", ASK, self.now - 120, ats=BOTH)
        self.run_for("om_ask", self.now - 60)
        put("om_n", DONE, self.now - 20, sid=PICO_APP, sender="app")
        self.tell(ok=False)

    def test_earlier_message_in_the_same_pack_counts(self):
        put("om_ask", ASK, self.now - 120, ats=BOTH)
        put("om_ask2", "@_user_1 周会能改时间吗", self.now - 100, ats=BOTH[:1])
        self.run_for("om_ask2", self.now - 60)
        put("om_n", DONE, self.now - 20, sid=PICO, sender="bot")
        self.tell(ok=False)

    def test_goes_through_when_not_asked_together(self):
        cases = {
            "只 @ 了 Odo": lambda: put("om_ask", "@_user_1 你和小岚说", self.now - 120, ats=BOTH[:1]),
            "另一个是同事": lambda: put("om_ask", ASK, self.now - 120, ats=((BOT, "Odo"), ("ou_wang", "王岚"))),
        }
        for why, ask in cases.items():
            with self.subTest(why):
                self.setUp()
                ask()
                self.run_for("om_ask", self.now - 60)
                put("om_n", DONE, self.now - 20, sid=PICO, sender="bot")
                self.tell()

    def test_ignores_placeholder_other_agents_and_what_was_already_shown(self):
        put("om_ask", ASK, self.now - 300, ats=BOTH)
        put("om_old", "我在的", self.now - 200, sid=PICO, sender="bot")   # 开跑前早就说了，开场带着
        self.run_for("om_ask", self.now - 60)
        put("om_busy", "Completed", self.now - 30, sid=PICO, sender="bot", parent="om_ask")
        put("om_max", "今天的数已更新", self.now - 20, sid=MAX, sender="bot")
        self.tell()

    def test_ignores_what_an_earlier_run_took(self):
        put("om_ask", ASK, self.now - 900, ats=BOTH)
        self.run_for("om_ask", self.now - 880, rid="r_before")
        put("om_next", "@_user_1 再帮我查个单号", self.now - 120, ats=BOTH[:1])
        self.run_for("om_next", self.now - 60)
        put("om_n", "小岚回我了", self.now - 20, sid=PICO, sender="bot")
        self.tell()

    def test_owner_is_never_blocked(self):
        put("om_ask", ASK, self.now - 120, ats=BOTH)
        self.run_for("om_ask", self.now - 60)
        put("om_n", DONE, self.now - 20, sid=PICO, sender="bot")
        send.send_note("oc_owner", "两边都接到了同一件", "t")
        self.assertEqual(len(self.fake.sent), 1)

    def test_prompt_shows_who_else_was_asked(self):
        put("om_ask", ASK.replace("小岚", "@_user_3 "), self.now - 120, ats=BOTH + (("ou_lan", "许小岚"),))
        row = store.db().execute("SELECT * FROM messages WHERE message_id='om_ask'").fetchone()
        want = "@Odo @Pico（机器人） 你和@许小岚 说"
        self.assertIn(want, grouppending.shown_of(row))
        self.assertIn("@_user_2", grouppending.text_of(row), "规则、关键词照旧认原文")
        recent = grouppending._recent(store.db(), G, 5)
        self.assertIn(want, codexreply._group_lines(recent)[0])
        new = grouppending._new(store.db(), [(row, "mention_odo", grouppending.text_of(row), None)])
        p = codexreply.build_group_prompt({"chat_id": G, "group_name": "周表群", "system": None, "waiting_sec": 60, "last_message_id": "om_ask",
                                           "new": new, "recent": recent})
        self.assertEqual(p.count(want), 2)
        self.assertNotIn("@_user_", p)

    def test_ten_or_more_mentions_do_not_mix_up(self):
        put("om_many", "@_user_1 @_user_11", self.now, ats=[(f"ou_{i}", f"同事{i}") for i in range(1, 12)])
        row = store.db().execute("SELECT * FROM messages WHERE message_id='om_many'").fetchone()
        self.assertEqual(grouppending.shown_of(row), "@同事1 @同事11")


if __name__ == "__main__":
    unittest.main()
