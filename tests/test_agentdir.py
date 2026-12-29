"""找智能体、拉小群跟它对话。

飞书不让机器人私聊机器人（实测 230001），所以按名字找到它、建个小群 @ 它；它回话多半只引用不 @，小群里也要接得到。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import time
import unittest
from unittest import mock

from odo import agentdir, botline, chatcreate, codexreply, grouppending, policy, runs, store  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402
from test_other_agents import BOT, TANG, G, PICO, NOW, ODO_APP, OtherAgentsTest as Base, claimed, put  # noqa: E402

AT, HEAR = "im:message.group_at_msg:readonly", "im:message.group_at_msg.include_bot:readonly"


def app(i, name, scopes=(AT, HEAR), status=1, typ=2, src="developer_console", desc="", owner="ou_tang"):
    return {"app_id": f"cli_{i}", "app_name": name, "description": desc, "status": status, "create_source": src,
            "owner": {"type": typ, "owner_id": owner}, "scopes": [{"scope": s} for s in scopes]}


class Fake:
    """两页应用；建群后群里有 Odo 和拉进来的那几个"""
    pages = {None: [app("milo", "Milo · LAB", desc="LAB 推广数据"), app("pico1", "Pico", desc="欧中非社媒"), app("pico2", "Pico", desc="商业增长"),
                    app("table", "仓库收集表", src="base"), app("off", "停用的", status=0)],
             "50": [app("deaf", "阿宁的个人助理", scopes=(AT,)), app("api", "数据接口", scopes=("im:message:send_as_bot",)), app("jira", "Jira 大师", typ=1),
                    app("odo1", "Odo")]}

    def __init__(self, drop=()):
        self.asked, self.made, self.drop = [], [], drop

    def get(self, path, step, **p):
        self.asked.append(p.get("page_token"))
        more = p.get("page_token") is None
        return {"app_list": self.pages[p.get("page_token")], "has_more": more, "page_token": "50" if more else ""}

    def create_chat(self, name, open_ids, uuid, app_ids=()):
        self.made.append((open_ids, list(app_ids), uuid))
        return {"chat_id": "oc_room"}

    def chat_members(self, chat_id):
        return [{"member_id": m, "name": m} for m in self.made[-1][0]]

    def chat_bots(self, chat_id):
        names = {a["app_id"]: a["app_name"] for p in self.pages.values() for a in p}
        return [{"bot_id": BOT, "bot_name": "Odo"}] + [{"bot_id": "ou_" + a[4:], "bot_name": names[a]} for a in self.made[-1][1] if a not in self.drop]


class DirBase(unittest.TestCase):
    def setUp(self):
        for t in ("messages", "meta", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        store.set_meta("bot", {"open_id": BOT, "app_id": ODO_APP})
        store.set_meta("directory", {"users": {"ou_tang": {"name": "小唐（Tango）", "depts": []}}, "depts": {}, "at": time.time()})
        self.fc = Fake()
        for m in (agentdir, botline, chatcreate):
            p = mock.patch.object(m, "client", side_effect=lambda: self.fc)
            p.start()
            self.addCleanup(p.stop)

    def names(self, q):
        return [b["app_id"] for b in agentdir.search(q)["bots"]]


class SearchTest(DirBase):
    def test_reads_every_page_and_drops_what_is_not_an_agent(self):
        self.assertTrue(agentdir.refresh())
        self.assertEqual(self.fc.asked, [None, "50"])
        self.assertEqual({a["app_id"] for a in agentdir.entries()}, {"cli_milo", "cli_pico1", "cli_pico2", "cli_deaf"}, "多维表自动化、停用的、不收群消息的、服务商的、Odo 自己都不算")

    def test_only_refetches_after_it_expires_and_keeps_old_on_failure(self):
        agentdir.refresh()
        self.assertFalse(agentdir.refresh())
        self.assertEqual(len(self.fc.asked), 2)
        with mock.patch.object(Fake, "get", side_effect=OSError("断网")):
            self.assertFalse(agentdir.refresh(force=True))
        self.assertEqual(self.names("milo"), ["cli_milo"])

    def test_finds_by_name_part_purpose_and_owner(self):
        agentdir.refresh()
        r = agentdir.search("milo")
        self.assertEqual((r["count"], r["bots"][0]["owner"], r["bots"][0]["hears_bots"]), (1, "小唐（Tango）", True))
        self.assertTrue(r["list_at"])
        self.assertEqual(self.names("推广数据"), ["cli_milo"])
        self.assertEqual(self.names("仓库"), [])
        self.assertEqual(len(self.names("Tango")), 4)
        self.assertEqual(self.names("  "), [])

    def test_known_from_groups_but_not_listed_is_kept(self):
        agentdir.refresh()
        store.add_bots({"cli_out": "快递客服", "cli_table": "仓库收集表", "ou_x": "只有 ou 的"}, {})
        self.assertEqual([(b["app_id"], b["hears_bots"], b["met"]) for b in agentdir.search("快递")["bots"]], [("cli_out", None, True)])
        self.assertEqual(self.names("仓库"), [], "名单里判过不是智能体的，不因为同过群又冒出来")

    def test_says_so_when_the_list_is_not_ready(self):
        self.assertIn("没搜到不等于没有", agentdir.search("milo")["note"])
        with self.assertRaisesRegex(agentdir.PickError, "还没拉好"):
            agentdir.pick("milo")

    def test_pick_never_guesses(self):
        agentdir.refresh()
        self.assertEqual(agentdir.pick("MILO")["app_id"], "cli_milo")
        self.assertEqual(agentdir.pick("cli_pico2")["app_id"], "cli_pico2")
        with self.assertRaisesRegex(agentdir.PickError, "(?s)有 2 个.*cli_pico1.*cli_pico2"):
            agentdir.pick("pico")
        with self.assertRaisesRegex(agentdir.PickError, "(?s)没找到.*沾边的.*Milo"):
            agentdir.pick("推广")
        for bad in ("cli_off", "cli_none", ""):
            with self.assertRaises(agentdir.PickError):
                agentdir.pick(bad)

    def test_tier(self):
        self.assertEqual(policy.tool_of(["bot-search", "Pico"]), ("bot-search", "read"))


class CreateTest(DirBase):
    def setUp(self):
        super().setUp()
        agentdir.refresh()

    def make(self, bots, members=("ou_a",)):
        return chatcreate.create("问推广数据", list(members), "test.create", bots)

    def test_one_colleague_and_an_agent(self):
        r = self.make(["milo", "cli_milo"])
        self.assertEqual(self.fc.made[0][:2], (["ou_a"], ["cli_milo"]))
        self.assertEqual((r["ok"], r["bots"], r["missing_bots"]), (True, [{"name": "Milo · LAB", "app_id": "cli_milo", "open_id": "ou_milo", "hears_bots": True}], []))
        self.assertNotIn("note", r)
        self.assertTrue(agentdir.is_room("oc_room"))
        self.assertEqual(store.bot_names()["ou_milo"], "Milo · LAB")

    def test_same_name_agents_both_get_their_own_id(self):
        r = self.make(["cli_pico1", "cli_pico2"])
        self.assertEqual(sorted(b["open_id"] for b in r["bots"]), ["ou_pico1", "ou_pico2"])

    def test_says_when_it_cannot_hear_odo(self):
        self.assertIn("Odo @ 它收不到", self.make(["阿宁的个人助理"])["note"])

    def test_agent_that_did_not_get_in_is_reported(self):
        self.fc = Fake(drop=("cli_milo",))
        r = self.make(["milo"])
        self.assertEqual((r["ok"], r["missing_bots"], r["bots"]), (False, ["Milo · LAB"], []))

    def test_needs_a_colleague_and_no_group_is_made_on_bad_input(self):
        for bots, members in ((["milo"], ()), (["pico"], ("ou_a",)), ([], ("ou_a",)), (["milo"], ("张三",))):
            with self.assertRaises(ValueError):
                self.make(bots, members)
        self.assertEqual(self.fc.made, [])

    def test_different_agents_are_different_groups(self):
        self.make(["milo"]), self.make(["cli_pico1"])
        self.assertNotEqual(self.fc.made[0][2], self.fc.made[1][2])


class RoomReplyTest(unittest.TestCase):
    setUp, tearDown, new = Base.setUp, Base.tearDown, Base.new

    def ask(self, n, t):
        put(f"om_odo{n}", "@_user_1 上周推广花了多少", t, sender="app", sid=ODO_APP, mentions=[PICO])

    def test_quoting_what_odo_asked_it_counts_in_any_group(self):
        self.ask(1, NOW - 300)
        put("om_n", "上周 3200 美元", NOW - 200, sender="bot", sid=PICO, parent="om_odo1")
        self.assertEqual(self.new(), [("om_n", "bot_reply")])
        p = codexreply.build_group_prompt(grouppending.group_pending(now=NOW)[0])
        self.assertIn("是别的智能体，引用回复了 Odo 的消息（om_n", p)
        self.assertIn("这是第 1 次。", p)

    def test_quoting_what_odo_told_others_counts_only_in_a_room(self):
        put("om_odo1", "库存表发啦", NOW - 300, sender="app", sid=ODO_APP)
        put("om_n", "收到云朵信号", NOW - 200, sender="bot", sid=PICO, parent="om_odo1")
        self.assertEqual(self.new(), [], "Odo 没 @ 它，它顺手引用的不算")
        agentdir.add_room(G, ["cli_pico"])
        self.assertEqual(self.new(), [("om_n", "bot_reply")])

    def test_same_agent_under_its_other_id(self):
        store.add_bots({PICO: "Pico", "cli_pico": "Pico", "cli_vera": "Vera"}, {})
        self.ask(1, NOW - 300)
        put("om_v", "我也说两句", NOW - 250, sender="app", sid="cli_vera", parent="om_odo1")
        put("om_n", "上周 3200 美元", NOW - 200, sender="app", sid="cli_pico", parent="om_odo1")
        self.assertEqual(self.new(), [("om_n", "bot_reply")], "补拉回来的是 cli_…，问的是 Pico 不是 Vera")

    def test_placeholders_are_not_an_answer(self):
        self.ask(1, NOW - 300)
        for i, text in enumerate(("Completed", "收到，我先帮你看一下，马上回复你。", "@_user_1 还在帮你核服务器和查数据，稍等我一下，马上回你", "⏳ 收到，Kiki 正在处理中...")):
            put(f"om_p{i}", text, NOW - 280 + i, sender="bot", sid=PICO, parent="om_odo1", mentions=[BOT])
        self.assertEqual(self.new(), [])
        put("om_n", "上周 3200 美元", NOW - 200, sender="bot", sid=PICO, parent="om_odo1")
        self.assertEqual(self.new(), [("om_n", "bot_reply")])

    def test_quoting_someone_else_or_just_talking_is_not_taken(self):
        agentdir.add_room(G, ["cli_pico"])
        put("om_d", "pico 你看下", NOW - 300)
        put("om_1", "好的", NOW - 250, sender="bot", sid=PICO, parent="om_d")
        put("om_2", "我在查", NOW - 200, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [])

    def test_still_stops_after_three_rounds(self):
        agentdir.add_room(G, ["cli_pico"])
        put("om_d", "帮我问下 pico", NOW - 3000)
        for i in range(1, 4):
            self.ask(i, NOW - 2900 + i * 300)
            put(f"om_n{i}", "答", NOW - 2800 + i * 300, sender="bot", sid=PICO, parent=f"om_odo{i}")
            claimed(f"om_n{i}", NOW - 2700 + i * 300)
        self.ask(4, NOW - 1500)
        put("om_n4", "再答", NOW - 1400, sender="bot", sid=PICO, parent="om_odo4")
        self.assertEqual(self.new(), [])
        put("om_d2", "接着问", NOW - 1300, sid=TANG)
        put("om_n5", "又答", NOW - 1200, sender="bot", sid=PICO, parent="om_odo4")
        self.assertEqual(self.new(), [("om_n5", "bot_reply")], "同事说过话，重新算")


class BusyTest(unittest.TestCase):
    def test_only_placeholders(self):
        for x in ("Working", "Completed", "收到，我先结合前面上下文核对一下，很快回复你", "收到，我先帮你核对下细节，很快答复你"):
            self.assertTrue(agentdir.busy(x), x)
        for x in ("", "收到", "在途 300 件，正在清关，很快就到", "我先核 TK122，马上回你，你那边是哪几个 SKU？",
                  "收到，我先把这周的数拉出来：曝光 3.2 万、花费 410 美元，剩下两个号的数据正在补，马上同步"):
            self.assertFalse(agentdir.busy(x), x)


class OpenLineTest(DirBase):
    """只有 Odo 和它的群：没有就建，有就接着用"""
    def setUp(self):
        super().setUp()
        agentdir.refresh()

    def test_makes_one_without_people_and_reuses_it(self):
        r = botline.open_line("milo", "t")
        self.assertEqual((r["chat_id"], r["at"], r["people"], r["new"], r["owner"]), ("oc_room", "ou_milo", [], True, "小唐（Tango）"))
        self.assertEqual(self.fc.made[0][:2], ([], ["cli_milo"]))
        self.assertEqual(store.chat("oc_room")["name"], "Odo × Milo · LAB")
        again = botline.open_line("cli_milo", "t")
        self.assertEqual((again["chat_id"], again["at"], again["new"]), ("oc_room", "ou_milo", False))
        self.assertEqual(len(self.fc.made), 1)

    def test_makes_a_new_one_when_the_old_is_gone_but_not_when_feishu_hiccups(self):
        agentdir.add_room("oc_old", ["cli_milo"], line=True)
        real = self.fc.chat_bots
        for code, made in ((99991400, 0), (232009, 1)):
            def bots(cid, code=code):
                if cid == "oc_old":
                    raise FeishuError("查询群里的机器人", code, "x")
                return real(cid)
            self.fc.chat_bots = bots
            try:
                botline.open_line("milo", "t")
            except FeishuError:
                pass
            self.assertEqual(len(self.fc.made), made, code)
        self.assertEqual(agentdir.lines("cli_milo"), ["oc_room"])

    def test_uses_the_group_he_made_himself(self):
        store.register_chat("oc_pair", "event", "group")
        put("om_1", "以后在这个群对接", NOW, sender="bot", sid="ou_pico1", cid="oc_pair")
        store.add_bots({"ou_pico1": "Pico"}, {})
        self.fc.chat_bots = lambda cid: [{"bot_id": BOT, "bot_name": "Odo"}, {"bot_id": "ou_pico1", "bot_name": "Pico"}]
        self.fc.chat_members = lambda cid: [{"member_id": "ou_tang"}]
        r = botline.open_line("cli_pico1", "t", asker="ou_tang")
        self.assertEqual((r["chat_id"], r["people"], r["new"]), ("oc_pair", ["ou_tang"], False))
        self.assertTrue(agentdir.is_room("oc_pair"))
        self.assertFalse(agentdir.is_line("oc_pair"), "Tango 也在里面，Pico 跟她说的话不算在叫 Odo")
        self.fc.made.append(([], ["cli_pico1"], ""))
        self.assertTrue(botline.open_line("cli_pico1", "t", asker="ou_else")["new"], "别人来问，不拿 Tango 的群去说")

    def _groups(self, bots, people):
        """{群号: 群里的机器人 [(ou, 名字)]}、{群号: 同事}；Odo 都在"""
        self.fc.chat_bots = lambda cid: [{"bot_id": BOT, "bot_name": "Odo"}] + [{"bot_id": o, "bot_name": n} for o, n in bots.get(cid, [])]
        self.fc.chat_members = lambda cid: [{"member_id": m, "name": m[3:]} for m in people.get(cid, [])]
        for cid in bots:
            store.register_chat(cid, "event", "group")
            store.update_chat(cid, name=cid[3:])

    def test_finds_the_group_he_just_made_before_it_speaks(self):
        """同事刚建好群，智能体在里面还没开口，只看聊天记录找不到，又会请她建一次"""
        self._groups({"oc_pair": [("ou_milo", "Milo · LAB")]}, {"oc_pair": ["ou_tang"]})
        r = botline.open_line("milo", "t", asker="ou_tang")
        self.assertEqual((r["chat_id"], r["at"], r["people"], r["new"]), ("oc_pair", "ou_milo", ["ou_tang"], False))
        self.assertEqual(self.fc.made, [])
        self.assertFalse(agentdir.is_line("oc_pair"))

    def test_a_namesake_in_a_quiet_group_is_not_taken_for_it(self):
        self._groups({"oc_pair": [("ou_who", "Pico")]}, {"oc_pair": ["ou_tang"]})
        with mock.patch.object(self.fc, "create_chat", side_effect=FeishuError("建群", agentdir.NOT_INVITABLE, "x")):
            with self.assertRaises(botline.Shut) as e:
                botline.open_line("cli_pico1", "t", asker="ou_tang")
        self.assertEqual(e.exception.shared, [], "叫 Pico 的有两个，没说过话分不清是哪个")

    def test_lists_known_groups_first_and_asks_for_a_new_one_last(self):
        """查到了三个群，提示却只说建群"""
        milo = [("ou_milo", "Milo · LAB")]
        self._groups({"oc_big": milo, "oc_his": milo, "oc_quiet": milo},
                     {"oc_big": ["ou_a", "ou_b", "ou_c"], "oc_his": ["ou_tang", "ou_a"], "oc_quiet": ["ou_a"]})
        store.db().execute("UPDATE chats SET added_at=0 WHERE chat_id!='oc_quiet'")
        for i, cid in enumerate(("oc_his", "oc_big")):
            put(f"om_{i}", "我是 Milo", NOW + i, sender="bot", sid="ou_milo", cid=cid)
        store.add_bots({"ou_milo": "Milo · LAB"}, {})
        with mock.patch.object(self.fc, "create_chat", side_effect=FeishuError("建群", agentdir.NOT_INVITABLE, "x")):
            with self.assertRaises(botline.Shut) as e:
                botline.open_line("milo", "t", asker="ou_tang")
        self.assertEqual([(g["chat_id"], g["asker_in"], g["people"], g["members"]) for g in e.exception.shared],
                         [("oc_his", True, 2, ["tang", "a"]), ("oc_quiet", False, 1, ["a"]), ("oc_big", False, 3, ["a", "b", "c"])])
        why = str(e.exception)
        self.assertLess(why.index("已经同在 3 个群"), why.index("请小唐（Tango）建个群"))

    def test_not_finding_out_is_not_the_same_as_none(self):
        self._groups({"oc_x": []}, {})
        for code, want, word in ((99991400, None, "先别请人建群"), (232009, [], "也没有已经同在的群")):
            self.fc.chat_bots = mock.Mock(side_effect=FeishuError("查询群里的机器人", code, "x"))
            with mock.patch.object(self.fc, "create_chat", side_effect=FeishuError("建群", agentdir.NOT_INVITABLE, "x")):
                with self.assertRaises(botline.Shut) as e:
                    botline.open_line("milo", "t", asker="ou_tang")
            self.assertEqual(e.exception.shared, want)
            self.assertIn(word, str(e.exception))

    def test_does_not_make_a_group_it_cannot_hear_in(self):
        a = mock.Mock(who="阿宁的个人助理", flow="t", asker=None)
        with mock.patch("builtins.print") as p, mock.patch.object(botline.runs, "not_applicable") as na:
            botline.main(a)
        self.assertIn("请小唐（Tango）去问它", p.call_args[0][0])
        self.assertTrue(na.called)
        self.assertEqual(self.fc.made, [])

    def test_one_that_only_people_can_invite(self):
        """飞书回 230003，不建群，给出已经同在的群；别的错照旧抛"""
        store.register_chat("oc_work", "event", "group")
        store.update_chat("oc_work", name="北区对接")
        put("om_1", "我是 Milo", NOW, sender="bot", sid="ou_milo", cid="oc_work")
        store.add_bots({"ou_milo": "Milo · LAB"}, {})
        self.fc.chat_bots = lambda cid: [{"bot_id": BOT, "bot_name": "Odo"}, {"bot_id": "ou_milo", "bot_name": "Milo · LAB"}]
        self.fc.chat_members = lambda cid: [{"member_id": "ou_tang", "name": "小唐"}]
        a = mock.Mock(who="milo", flow="t", asker=None)
        for code in (agentdir.NOT_INVITABLE, 99991400):
            with mock.patch.object(self.fc, "create_chat", side_effect=FeishuError("建群", code, "x")), \
                 mock.patch("builtins.print") as p, mock.patch.object(botline.runs, "not_applicable") as na:
                if code != agentdir.NOT_INVITABLE:
                    self.assertRaises(FeishuError, botline.main, a)
                    continue
                botline.main(a)
                r = json.loads(p.call_args[0][0])
                self.assertIsNone(r["chat_id"])
                self.assertIn("你们已经同在 1 个群：北区对接", r["why"])
                self.assertEqual([(g["chat_id"], g["name"], g["at"]) for g in r["shared"]], [("oc_work", "北区对接", "ou_milo")])
                self.assertTrue(na.called)
                self.assertRaisesRegex(ValueError, "群没建：Milo · LAB不让别的应用拉进群的，请小唐（Tango）", chatcreate.create, "一起看", ["ou_a"], "t", ["milo"])
        self.assertEqual(agentdir.lines("cli_milo"), [])

    def test_tier_and_dry_run(self):
        from odo import __main__ as cli
        self.assertEqual(policy.tool_of(["bot-line", "Pico"]), ("bot-line", "send"))
        self.assertIn("bot-line", cli.DRY_BLOCKED)


class LineReplyTest(unittest.TestCase):
    """只有 Odo 和它的群里，它说什么都是在跟 Odo 说"""
    tearDown, new = Base.tearDown, Base.new

    def setUp(self):
        Base.setUp(self)
        agentdir.add_room(G, ["cli_pico"], line=True)
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().executemany("INSERT INTO agent_runs(id, chat_id, started_at) VALUES(?,?,0)", [("r_dm", "oc_tang"), ("r_line", G)])

    def say(self, mid, text, t, run):
        put(mid, text, t, sender="app", sid=ODO_APP, mentions=[PICO])
        store.db().execute("INSERT INTO sends(message_id, chat_id, msg_type, content, sent_at, run_id) VALUES(?,?,'text',?,?,?)", (mid, G, text, t, run))

    def test_needs_neither_at_nor_quote_and_is_tied_to_what_odo_asked(self):
        self.say("om_ask", "上周推广花了多少", NOW - 300, "r_dm")
        put("om_n", "上周 3200 美元", NOW - 200, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [("om_n", "bot_line")])
        item = grouppending.group_pending(now=NOW)[0]
        self.assertEqual(item["new"][0]["parent_id"], "om_ask")
        p = codexreply.build_group_prompt(item)
        self.assertIn("这个群只有你和它，没有同事", p)
        self.assertNotIn("点名请同事定", p)

    def test_three_rounds_per_question_and_its_own_replies_do_not_reset(self):
        self.say("om_ask", "上周推广花了多少", NOW - 3000, "r_dm")
        for i in range(1, 4):
            put(f"om_n{i}", "答", NOW - 2900 + i * 300, sender="bot", sid=PICO)
            claimed(f"om_n{i}", NOW - 2800 + i * 300)
            self.say(f"om_r{i}", "再问", NOW - 2700 + i * 300, "r_line")
        put("om_n4", "再答", NOW - 1400, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [], "这个群自己那轮接着回的，不重新算")
        self.say("om_ask2", "换个事：有没有 TK122", NOW - 1300, "r_dm")
        put("om_n5", "有", NOW - 1200, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [("om_n5", "bot_line")], "私聊那边又带着事来问，重新算")

    def test_a_colleague_joined(self):
        put("om_d", "Pico 你先弄这个", NOW - 300)
        put("om_n", "好，我弄", NOW - 200, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [], "有同事在里面说话，就不再什么都算")

    def test_lunch_does_not_hold_it(self):
        noon = NOW - 2 * 3600 - 900   # 12:45
        self.say("om_ask", "上周推广花了多少", noon - 100, "r_dm")
        put("om_n", "上周 3200 美元", noon, sender="bot", sid=PICO)
        self.assertLess(grouppending.group_pending(now=noon + 90)[0]["due_ms"], (noon + 120) * 1000)


if __name__ == "__main__":
    unittest.main()
