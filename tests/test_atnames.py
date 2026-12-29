"""群里跟智能体说话一律 @、叫了名字的真的 @ 到（atnames.py，主人 12-28）。不发网络请求，人名群名都是编的。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import os
import time
import unittest
from unittest import mock

from odo import agentdir, atnames, runs, send, store  # noqa: E402

GRP, P2P, LINE = "oc_at_grp", "oc_at_p2p", "oc_at_line"
ME, MEAPP = "ou_atodo", "cli_0d0"
VERA, VERAAPP, NOTICE = "ou_atvera", "cli_1a", "ou_atnotice"
ZOE, NICO, NICO2 = "ou_atzoe", "ou_atnico", "ou_atnico2"
_n = itertools.count(1)


class Fake:
    def __init__(self):
        self.sent, self.edited, self.looked = [], [], 0
        self.members = [{"member_id": ZOE, "name": "周小安（Zoe/青鸟）"}, {"member_id": NICO, "name": "林开元（Nico）"}]
        self.bots = [{"bot_id": ME, "bot_name": "Odo"}, {"bot_id": VERA, "bot_name": "Vera · LAB"}, {"bot_id": NOTICE, "bot_name": "仓库通知"}]

    def chat_members(self, cid):
        self.looked += 1
        return self.members

    def chat_bots(self, cid):
        return self.bots

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((msg_type, content))
        return {"message_id": f"om_at_s{next(_n)}", "chat_id": to}

    def reply_message(self, quote, msg_type, content, uuid=None):
        self.sent.append((msg_type, content))
        return {"message_id": f"om_at_s{next(_n)}", "chat_id": GRP}

    def edit_message(self, mid, msg_type, content):
        self.edited.append(content)

    update_card = lambda self, mid, content: self.edited.append(content)  # noqa: E731

    def get_message(self, mid):
        return None


def put(mid, cid, sid, stype="user", text="在吗", mentions=(), parent=None, app=None, at=None):
    t = int(at or time.time() * 1000)
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t, "update_time": t, "parent_id": parent,
                          "sender": {"id": app or sid, "sender_type": "app" if stype == "bot" else stype},
                          "mentions": [{"id": i, "key": "@_user_1"} for i in mentions], "body": {"content": json.dumps({"text": text})}})
    store.db().execute("UPDATE messages SET sender_type=?, sender_id=? WHERE message_id=?", (stype, sid, mid))
    store.db().commit()


class AtNamesTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "users"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        store.set_meta("bot", {"open_id": ME, "app_id": MEAPP, "name": "Odo"})
        store.add_bots({VERA: "Vera · LAB", VERAAPP: "Vera · LAB", NOTICE: "仓库通知"}, {})
        for cid, mode in ((GRP, "group"), (P2P, "p2p"), (LINE, "group")):
            store.register_chat(cid, "event", mode, ZOE if mode == "p2p" else None)
        for oid, name in ((ZOE, "周小安（Zoe/青鸟）"), (NICO, "林开元（Nico）"), ("ou_atout", "钱多多（Dodo）")):
            store.upsert_user(oid, name, source="contact")
        self.fc = Fake()
        for p in (mock.patch.object(send, "client", return_value=self.fc), mock.patch.object(atnames, "client", return_value=self.fc),
                  mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                  mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})):
            p.start()
            self.addCleanup(p.stop)
        put("om_zoe", GRP, ZOE)
        put("om_vera", GRP, VERA, "bot", "这周的数出了吗", mentions=[ME], app=VERAAPP)
        put("om_notice", GRP, NOTICE, "bot", "BX-1024 到仓", app="cli_9f")
        put("om_dm", P2P, ZOE)

    def note(self, text, chat=GRP, reply="om_zoe", **kw):
        send.send_note(chat, text, "t.at", reply_to=reply, mood="", **kw)
        return self.fc.sent[-1][1]

    def test_named_agent_gets_real_at(self):
        """这种样子的消息：引用同事，分块卡片，末尾一句问智能体"""
        got = self.note("周一早上出暂估数啦\n\n**周会更新**\n- 浏览 100\n- 互动 20\n\nVera，周会一般几点开呀？")
        self.assertIn(VERA, got)
        self.assertNotIn("Vera，", got)
        self.assertNotIn(ZOE, got)   # 引用了她那条，飞书会提醒

    def test_reply_to_agent_always_ats(self):
        self.assertIn(f'<at user_id=\\"{VERA}\\"></at> 出了', self.note("Vera，出了", reply="om_vera"))
        self.assertIn(VERA, self.note("都出了", reply="om_vera", at=None))   # --no-at 也 @
        got = self.note(f'<at user_id="{NICO}"></at> 这个要你点头', reply="om_vera")   # 它在叫 Odo，另外 @ 了同事也照样 @ 它
        self.assertIn(VERA, got)
        self.assertEqual(self.note(f'<at user_id="{VERA}"></at> 出了', reply="om_vera").count(VERA), 1)
        put("om_vera_cli", GRP, VERAAPP, "app", "还有吗", app=VERAAPP)   # 补拉回来的发送人是 cli_…
        self.assertIn(VERA, self.note("没有了", reply="om_vera_cli"))

    def test_notice_forwarded_to_colleague_not_at_bot(self):
        got = self.note(f'<at user_id="{NICO}"></at> BX-1024 到仓了', reply="om_notice")
        self.assertNotIn(NOTICE, got)

    def test_line_group(self):
        agentdir.add_room(LINE, [VERAAPP], line=True)
        self.assertIn(VERA, self.note("上周的数发我一下", chat=LINE, reply=None))

    def test_talking_to_an_agent_is_plain_text(self):
        """实测：卡片 @ 智能体好几分钟没回，同一句换成纯文字半分钟就回"""
        agentdir.add_room(LINE, [VERAAPP], line=True)
        body = "<font color='red'>急</font> **上周**花了多少\n\n**要的**\n- 曝光\n- 花费\n\n口径看[这份表](https://x.cn/a)"
        want = "急 上周花了多少\n\n【要的】\n• 曝光\n• 花费\n\n口径看这份表 https://x.cn/a"
        for text, chat, reply in ((body, LINE, None), (body, GRP, "om_vera"), (f"<at id={VERA}></at> {body}", GRP, "om_zoe")):
            self.note(text, chat=chat, reply=reply)
            r = store.db().execute("SELECT msg_type, content FROM sends ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual((r["msg_type"], json.loads(r["content"])["text"]), ("text", f'<at user_id="{VERA}"></at> {want}'))
        self.note(f'<at user_id="{NICO}"></at> **两条**你看下')
        self.assertNotEqual(store.db().execute("SELECT msg_type FROM sends ORDER BY id DESC LIMIT 1").fetchone()[0], "text", "说给同事的照旧")

    def test_agent_text_keeps_layout(self):
        """@ 智能体的那条转成纯文字：小标题的加粗没了、列表露出「- 」"""
        at = f'<at user_id="{VERA}"></at>'
        self.assertEqual(send.agent_text(f"{at} 两项开发我来跟～\n**想问你**\n- 价卡放在哪？\n- 比价做到哪了？\n\n**开发进度：**\n\n- 第 7 项进行中\n  - 账单还没对\n1. 先对价卡"),
                         f"{at} 两项开发我来跟～\n\n【想问你】\n• 价卡放在哪？\n• 比价做到哪了？\n\n【开发进度】\n• 第 7 项进行中\n  • 账单还没对\n1. 先对价卡")
        self.assertEqual(send.agent_text(f"<at id={VERA}></at>\n**要的**\n- 曝光"), f"{at}\n【要的】\n• 曝光")
        self.assertEqual(send.agent_text(f"{at} **要的**\n* 曝光"), f"{at} 【要的】\n• 曝光")
        self.assertEqual(send.agent_text("## 口径\n**花费**：按下单日算\n-5 到 3 度"), "【口径】\n花费：按下单日算\n-5 到 3 度")
        long = "今天下班前要把三个仓的价卡都对完再报日期给大家"
        self.assertEqual(send.agent_text(f"**{long}**"), long, "整句加粗的不当小标题")

    def test_colleague_named(self):
        self.assertIn(NICO, self.note("数对过啦～开元，剩下两条你看下"))
        self.assertIn(NICO, self.note("nico 麻烦看下剩下两条"))
        self.assertNotIn("<at", self.note("Nico，看下剩下两条", at=None))
        self.assertNotIn("<at", self.note("Zoe，看下剩下两条"))   # 就是引用的那位，只去掉称呼

    def test_left_alone(self):
        for text in ("Nico：3 单\nVera：2 单", "- Nico，3 单", "Vera 说已经私聊了", "Dodo，在吗", "另外，还差两条", "已经跟 Nico，Vera 说了"):
            self.assertNotIn("<at", self.note(text), text)
        self.fc.members.append({"member_id": NICO2, "name": "王凯（Nico）"})
        self.assertNotIn("<at", self.note("Nico，看下"))   # 同名两位不猜
        self.assertNotIn("<at", self.note("Nico，看下", chat=P2P, reply="om_dm"))

    def test_no_lookup_without_name(self):
        self.note("好啦，都加上了")
        self.assertEqual(self.fc.looked, 0)

    def test_lookup_failure_still_sends(self):
        self.fc.chat_members = mock.Mock(side_effect=OSError("timeout"))
        self.assertIn("Nico，看下", self.note("Nico，看下"))

    def test_nocontact_not_at(self):
        with mock.patch.dict("odo.nocontact.PEOPLE", {NICO: {"name": "林开元"}}):
            self.assertNotIn(NICO, self.note("Nico，看下"))

    def test_text_card_edit(self):
        send.send_text(GRP, "Vera，出了", "t.at", reply_to="om_vera", mood="")
        self.assertIn(f'<at user_id=\\"{VERA}\\"></at> 出了', self.fc.sent[-1][1])
        send.send_card(GRP, "周报", "出了", "Odo", "t.at", reply_to="om_vera", mood="")
        self.assertIn(f"<at id={VERA}></at>", self.fc.sent[-1][1])
        self.note("出了", reply="om_vera")
        mid = store.db().execute("SELECT message_id FROM sends ORDER BY id DESC LIMIT 1").fetchone()[0]
        send.edit_note(mid, "出了，再加一条\nNico，你看下", "t.at", mood="")
        self.assertIn(VERA, self.fc.edited[-1])
        self.assertIn(NICO, self.fc.edited[-1])

    def test_agent_answered_is_not_same_ask(self):
        """别的轮 @ 过它、它答了，再 @ 它不算重复问；没答的照旧先拦"""
        t = int(time.time())
        store.log_send(receive_id=GRP, receive_id_type="chat_id", msg_type="post", content=f'<at user_id="{VERA}"></at> 几点开会',
                       message_id="om_ask", chat_id=GRP, flow="t", asks=1)
        store.db().execute("UPDATE sends SET run_id='run_a', sent_at=? WHERE message_id='om_ask'", (t - 60,))
        put("om_x", GRP, ZOE)
        store.db().execute("UPDATE messages SET create_time=? WHERE message_id='om_vera'", ((t - 300) * 1000,))
        store.db().commit()
        text = f'<at user_id="{VERA}"></at> 那看板几点拉数'
        self.assertTrue(send.find_same_ask(GRP, text, "run_b", t))
        put("om_ans", GRP, VERAAPP, "app", "十点", app=VERAAPP, at=(t - 30) * 1000)
        self.assertIsNone(send.find_same_ask(GRP, text, "run_b", t))


if __name__ == "__main__":
    unittest.main()
