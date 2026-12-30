"""群里该 Odo 接的消息（grouppending.py）。

算多了 Codex 会在群里乱插话，算少了运营 @主人 / @Odo 没人理、报价原表没人更新。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import copy
import json
import os
import unittest
from unittest import mock

from odo import codexreply, frontdesk, grouppending, groups, pending, send, store  # noqa: E402

NOW = 1_800_000_000
G = "oc_grp"
Q = "oc_testgroupq0000000000000000000001"
W = "oc_testgroupw0000000000000000000004"
A, P, T0, T, F, OWNER_ONLY = "oc_codes", "oc_approve", "oc_weekly_base", "oc_weekly", "oc_post", "oc_owner_only"
BOT, OWNER = "ou_bot", "ou_owner"
QUOTER, APPROVER, OPERATOR = "ou_quoter", "ou_approver", "ou_operator"


def registry():
    """测试用的群登记表：四类规则各有例子，不读仓库里的 groups.json（那是各家自己的）"""
    manual = {"id": "manual_order", "type": "discover", "on": True, "max_age_min": 120,
              "mentions": [OPERATOR], "called": "小唐", "not_from": [OPERATOR], "dm": OPERATOR,
              "text": "手工建?单|手动建?单|建单吧|建(一|个|张|下|一下|一张)*单|(下|补)(一|个|张|一张)单|(单|发|走).{0,6}快递|走快递",
              "not_text": "建好|已建|建完|建过|不用|不建|先别|先不|怎么建|建了[吗嘛没]|[?？]\\s*$",
              "label": "让小唐手工建单", "duty": "临时单（手工建单、走快递）", "sop": "codex/sop-drafts/每周发货.md「临时单」"}
    return {
        Q: {"name": "项目群", "mention": "anyone", "rules": [
            {"id": "quote_file", "type": "fixed", "on": True, "from": [QUOTER], "msg_type": ["file"],
             "label": "发了文件（指定办的固定任务）", "duty": "物流报价原表、船期表更新进 OMS"},
            {"id": "quote_text", "type": "fixed", "on": True, "from": [QUOTER], "not_type": ["file"],
             "text": "报价更新|报价表|渠道.{0,12}(取消|恢复|停|删|新增|改)|(取消|恢复|暂停|停用|删除|新增).{0,12}渠道",
             "label": "说了报价或渠道变动（指定办的固定任务）", "duty": "报价、渠道变动更新进 OMS"}]},
        W: {"name": "OMS 发货群", "mention": "anyone", "rules": [
            {"id": "unanswered", "type": "fixed", "on": False, "wait_min": 30, "max_age_min": 180, "not_type": ["file"],
             "text": "(?is)^(?=.*(追踪|跟踪|单号|运单|柜号|提单|箱))(?=.*([吗嘛呢?？]|有没有|有了没|多少|哪里|到哪|什么时候|啥时候|几时|怎么|麻烦(给|发|提供|看)|求))",
             "not_text": "发货申请|追踪编号[:：]",
             "label": "问单子，运营一直没回", "duty": "物流专员问单子（追踪号、单号、到哪了），运营没回才帮着回"}]},
        A: {"name": "库存群", "mention": "anyone", "rules": [
            {"id": "code_check", "type": "fixed", "on": False,
             "text": "(?is)(\\bBX-\\d{4}\\b.*){3}|^(?=.*缺货提醒).*\\bBX-\\d{4}\\b",
             "label": "贴了一串货号 / 缺货提醒", "duty": "货号库存排查"}]},
        P: {"name": "仓库发货沟通群", "mention": "anyone", "rules": [
            {"id": "approve_ok", "type": "flow", "on": True, "from": [APPROVER], "text": "^可以放行了?[～~。.!！]*$",
             "parent_from": [OPERATOR], "parent_text": "CG-\\d+",
             "label": "说小唐的申请可以放行了", "duty": "发放行确认卡，放行后回「已放行」"}]},
        T0: {"name": "每周发货需求", "mention": "anyone", "rules": [manual]},
        T: {"name": "每周发货计划沟通", "mention": "anyone", "rules": [manual]},   # 登记表里写 same_as 的，读出来就是同一条
        F: {"name": "发货帖群", "mention": "anyone", "rules": [
            {"id": "ref_missing", "type": "fixed", "on": True, "wait_min": 15, "max_age_min": 720, "not_type": ["file"],
             "fill": {"key": "EX-[0-9]{6,}",
                      "empty": "追踪编[号码][ \\t]*[:：][ \\t]*(未知|暂?无|待[^\\s]{0,4}|[-—]+)?[ \\t]*(?=\\n|$)",
                      "value": "(?<![0-9A-Z])(?=[0-9]*[A-Z])[0-9][0-9A-Z]{7}(?![0-9A-Z])"},
             "label": "群发帖里追踪编号还空着，没人补", "duty": "把群发帖里缺的追踪编号查出来，补在原帖下面",
             "sop": "codex/group-chat.md「群发帖缺追踪编号」"}]},
        OWNER_ONLY: {"name": "测试群", "mention": "owner", "rules": []},
    }


def put(mid, cid, text, t, sender="user", sid="ou_xiaohe", mentions=(), parent=None, msg_type="text", content=None):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": msg_type, "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": content or json.dumps({"text": text})}, "parent_id": parent,
                          "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})


class GroupPendingTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "msg_reactions", "emotions"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": OWNER, "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        # 测试用登记表：关着的规则也打开，外加一个谁 @Odo / @主人都接的群
        self.real = registry()
        self.data = copy.deepcopy(self.real)
        for g in self.data.values():
            for r in g["rules"]:
                r["on"] = True
        self.data[G] = {"name": "办公室群", "mention": "anyone",
                        "rules": [{"id": "mention_owner", "type": "fixed", "on": True, "mentions": ["owner"], "label": "@了主人"}]}
        self.reg = mock.patch.object(groups, "all_groups", lambda: self.data)
        self.reg.start()
        store.set_meta("bot", {"open_id": BOT})
        for cid, name in ((G, "办公室群"), (Q, "项目群")):
            store.register_chat(cid, "group_list", "group")
            store.db().execute("UPDATE chats SET name=? WHERE chat_id=?", (name, cid))

    def tearDown(self):
        self.reg.stop()
        self.env.stop()

    def test_mentions_of_odo_or_owner_are_picked_up_after_settle(self):
        put("om_chat", G, "今天午饭吃啥", NOW - 300)
        put("om_1", G, "@_user_1 CG-20310033 拉不到装箱", NOW - 200, mentions=[OWNER])
        put("om_2", G, "@_user_1 帮看下", NOW - 10, mentions=[BOT])
        self.assertEqual(grouppending.group_pending(now=NOW), [], "10 秒前还在发，等说完")
        got = grouppending.group_pending(now=NOW + 60)
        self.assertEqual(len(got), 1)
        g = got[0]
        self.assertEqual((g["reason"], g["name"], g["last_message_id"]), ("group", "办公室群", "om_2"))
        self.assertEqual([(m["message_id"], m["kind"]) for m in g["new"]], [("om_1", "mention_owner"), ("om_2", "mention_odo")])
        self.assertIn("今天午饭吃啥", [m["text"] for m in g["recent"]], "群里上下文带上")

    def test_registered_groups_take_anyones_mention_test_group_only_owner(self):
        self.data = self.real
        with mock.patch.object(groups, "all_groups", lambda: self.real):
            for i, (cid, g) in enumerate(sorted(self.real.items())):
                store.register_chat(cid, "group_list", "group")
                put(f"om_a{i}", cid, "@_user_1 可以导成一个excel先给我看看嘛", NOW - 200, mentions=[BOT])
            store.register_chat("oc_new", "group_list", "group")
            put("om_new", "oc_new", "@_user_1 在吗", NOW - 200, mentions=[BOT])
            got = {g["chat_id"] for g in grouppending.group_pending(now=NOW)}
        self.assertEqual(got, {c for c, g in self.real.items() if g["mention"] == "anyone"} | {"oc_new"})
        self.assertNotIn(OWNER_ONLY, got, "测试群只认主人")
        self.assertIn("oc_new", got, "没登记的群自动按谁 @ 都接（主人 12-01）")

    def test_new_unlisted_group_told_to_owner_once(self):
        from odo import sync
        gs = [{"chat_id": G, "name": "OMS"}, {"chat_id": "oc_new", "name": "新群"}]
        with mock.patch("odo.send.send_note") as sn:
            sync.tell_new_groups(gs)
            sync.tell_new_groups(gs)
        self.assertEqual(sn.call_count, 1)
        text = sn.call_args[0][1]
        self.assertIn("[新群](https://applink.feishu.cn/client/chat/open?openChatId=oc_new)", text)
        self.assertNotIn(G, text, "登记过的不说")

    def test_flow_rule_on_operators_own_request(self):
        pg = P
        g = {"approver": APPROVER, "operator": OPERATOR}
        store.register_chat(pg, "group_list", "group")
        put("om_req", pg, "麻烦过一下以下申请：\nCG-20310001，这单安排快递", NOW - 1500, sid=g["operator"])
        put("om_other", pg, "CG-20310009 麻烦过一下", NOW - 1400, sid="ou_x")
        put("om_chat", pg, "今天装箱吗", NOW - 1300, sid=g["operator"])
        put("om_a", pg, "@_user_1 已审核", NOW - 900, sid="ou_he", mentions=[g["operator"]], parent="om_req")
        put("om_no", pg, "@_user_1 还不可以放行", NOW - 800, sid=g["approver"], mentions=[g["operator"]], parent="om_req")
        put("om_later", pg, "@_user_1 明天可以放行了", NOW - 790, sid=g["approver"], mentions=[g["operator"]], parent="om_req")
        put("om_x", pg, "@_user_1 可以放行了", NOW - 780, sid=g["approver"], mentions=["ou_x"], parent="om_other")
        put("om_y", pg, "@_user_1 可以放行了", NOW - 770, sid=g["approver"], mentions=[g["operator"]], parent="om_chat")
        put("om_z", pg, "@_user_1 可以放行了", NOW - 760, sid="ou_he", mentions=[g["operator"]], parent="om_req")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "不是审核人对经办人的单说可以放行")
        put("om_ok", pg, "@_user_1 可以放行了", NOW - 300, sid=g["approver"], mentions=[g["operator"]], parent="om_req")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([(m["message_id"], m["kind"], m["parent_id"]) for x in got for m in x["new"]], [("om_ok", "approve_ok", "om_req")])
        store.db().execute("INSERT INTO sends(message_id, chat_id, reply_to, sent_at) VALUES('om_done',?,'om_ok',?)", (pg, NOW - 100))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "已经回过已放行")

    def test_taken_over_group_is_left_to_its_owner(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 200, mentions=[BOT])
        store.set_meta(f"takeover:{G}", {"owner": "claude", "until": NOW + 3600, "at": NOW})
        self.assertEqual(grouppending.group_pending(now=NOW), [], "群归 Claude，Codex 不接")
        self.assertEqual([g["last_message_id"] for g in grouppending.group_pending(now=NOW, takeover="claude")], ["om_1"])
        self.assertEqual(len(grouppending.group_pending(now=NOW + 7200)), 1, "到点自动还给 Codex")

    def test_plain_chatter_owner_own_messages_and_pure_emoji_are_ignored(self):
        put("om_1", G, "大家下午好", NOW - 300)
        put("om_2", G, "@_user_1 你看下这个", NOW - 290, sid=OWNER, mentions=["ou_xiaohe"])
        put("om_3", G, "@_user_1 [赞]", NOW - 280, mentions=[BOT])
        self.assertEqual(grouppending.group_pending(now=NOW), [])

    def test_taken_when_odo_replied_reacted_claimed_or_owner_spoke(self):
        put("om_1", G, "@_user_1 怎么选时段", NOW - 400, mentions=[OWNER])
        put("om_r", G, "刷新一下就好", NOW - 380, sender="app", sid="cli", parent="om_1")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Odo 引用回过")
        put("om_2", G, "@_user_1 还有个问题", NOW - 300, mentions=[BOT])
        store.set_reaction("om_2", "DONE", "app", "cli")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Odo 回过 DONE")
        put("om_3", G, "@_user_1 再问一个", NOW - 250, mentions=[BOT])
        put("om_4", G, "@_user_1 还有这个", NOW - 240, mentions=[BOT])
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, owner, attempts)
                              VALUES('om_4', ?, 'codex.reply', ?, ?, ?, 'codex', 1)""", (G, NOW - 200, NOW + 500, NOW - 100))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Codex 认领过最后一条，整包都看过了")
        put("om_7", G, "@_user_1 拉单报错", NOW - 230, sid="ou_liu", mentions=[OWNER])
        put("om_8", G, "@_user_1 原因找到了", NOW - 220, sender="app", sid="cli", mentions=["ou_liu"])
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Odo 没引用、直接 @ 他回的也算")
        put("om_5", G, "@_user_1 帮忙看下", NOW - 200, mentions=[OWNER])
        put("om_6", G, "我来看", NOW - 150, sid=OWNER, parent="om_5")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "主人自己引用回了")

    def test_auto_mood_reaction_does_not_count_as_taken(self):
        """带情绪但在说事的（「这这...对接小唐哈，我也看着头大」）：自动贴的抱抱不能当成回过了"""
        put("om_1", G, "@_user_1 这这...对接小唐哈，我也看着头大", NOW - 300, sid=OWNER, mentions=[BOT])
        store.db().execute("INSERT INTO emotions(message_id, emoji_type, rule, pure, at) VALUES('om_1','HUG','安慰',0,?)", (NOW - 290,))
        store.set_reaction("om_1", "HUG", "app", "cli")
        self.assertEqual([g["last_message_id"] for g in grouppending.group_pending(now=NOW)], ["om_1"], "带情绪但在说事，照样要接")
        put("om_2", G, "@_user_1 辛苦啦", NOW - 200, mentions=[BOT])
        store.db().execute("INSERT INTO emotions(message_id, emoji_type, rule, pure, at) VALUES('om_2','HUG','感谢',1,?)", (NOW - 190,))
        store.set_reaction("om_2", "HUG", "app", "cli")
        put("om_3", G, "@_user_1 收到", NOW - 150, mentions=[BOT])
        store.db().execute("INSERT INTO emotions(message_id, emoji_type, rule, pure, at) VALUES('om_3','OK','manual',0,?)", (NOW - 140,))
        store.set_reaction("om_3", "OK", "app", "cli")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_1"], "纯情绪的、Codex 自己挂的表情照旧算接了")

    def test_follow_up_right_after_odo_answered_him(self):
        """刚回完她「要我代确认你说一声」，她一分钟后回「要你待确认」，没 @ 没引用，也要接"""
        put("om_1", G, "@_user_1 第2组还是等我确认", NOW - 600, sid="ou_mu", mentions=[BOT])
        put("om_r", G, "再点一下确认；还灰着就说一声要我代确认", NOW - 500, sender="app", sid="cli")
        store.log_send(message_id="om_r", chat_id=G, receive_id=G, receive_id_type="chat_id", msg_type="post", content="{}",
                       flow="oms.reply", reply_to="om_1")
        put("om_2", G, "[图片]", NOW - 480, sid="ou_mu")
        put("om_3", G, "要你待确认", NOW - 470, sid="ou_mu")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([(m["message_id"], m["kind"]) for m in got[0]["new"]], [("om_2", "follow_odo"), ("om_3", "follow_odo")])
        self.assertTrue(got[0]["new"][1]["label"])

    def test_follow_up_not_counted_for_others_late_or_after_chatter(self):
        put("om_1", G, "@_user_1 第2组怎么确认", NOW - 2000, sid="ou_mu", mentions=[BOT])
        put("om_r", G, "点右下角确认", NOW - 1900, sender="app", sid="cli", parent="om_1")
        put("om_2", G, "我也遇到过", NOW - 1890, sid="ou_other")
        put("om_3", G, "好的那我试试", NOW - 1880, sid="ou_mu")
        put("om_4", G, "今天几点发车", NOW - 300, sid="ou_mu")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "别人接的话、中间有人插话、隔太久的都不算")

    def test_reply_to_in_send_log_counts_unless_recalled(self):
        put("om_1", G, "@_user_1 把 BX-1024 补充进这单发货计划", NOW - 1500, mentions=[BOT])
        put("om_r", G, "BX-1024 在单里的", NOW - 1470, sender="app", sid="cli")
        self.assertEqual(len(grouppending.group_pending(now=NOW)), 1, "没带 reply-to，不知道回的是哪条")
        store.log_send(message_id="om_r", chat_id=G, receive_id=G, receive_id_type="chat_id", msg_type="post", content="{}",
                       flow="oms.ship", reply_to="om_1")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "带了 reply-to 就算回过，不能 20 分钟后还报没人回")
        store.db().execute("UPDATE messages SET deleted=1 WHERE message_id='om_r'")
        self.assertEqual(len(grouppending.group_pending(now=NOW)), 1, "回复撤回了，还是没人回")

    def test_source_recalled_lists_odo_reply_for_recall_or_edit(self):
        """对方撤回重发了带追踪编号的帖子，Odo 回的那条还引用着「此消息已撤回」"""
        store.register_chat(F, "group_list", "group")
        put("om_s", F, "东仓 EX-771003 6箱", NOW - 4000, sid="ou_ning")
        put("om_r", F, "EX-771003 追踪编码 7N7GKFLV", NOW - 3900, sender="app", sid="cli", parent="om_s")
        store.log_send(message_id="om_r", chat_id=F, receive_id=F, receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="oms.group", sent_at=NOW - 3900)
        self.assertEqual(grouppending.group_pending(now=NOW), [], "原消息还在，不用管")
        store.mark_recalled("om_s", (NOW - 60) * 1000)
        self.assertEqual(grouppending.group_pending(now=NOW), [], "刚撤回，等他重发完")
        put("om_s2", F, "东仓 EX-771003 6箱 追踪编号：7N7GKFLV", NOW - 50, sid="ou_ning")
        got = grouppending.group_pending(now=NOW + 120)
        self.assertEqual([(m["message_id"], m["kind"], m["parent_id"], m["open_id"]) for m in got[0]["new"]],
                         [("om_r", "source_recalled", "om_s", "ou_ning")])
        self.assertIn("7N7GKFLV", got[0]["new"][0]["text"])
        self.assertTrue(any("追踪编号：7N7GKFLV" in m["text"] for m in got[0]["recent"]), "重发的那条在上下文里，好判断")
        self.assertIn("撤回", codexreply.build_group_prompt(got[0]))
        store.log_send(message_id="om_r", chat_id=F, msg_type="text", content="{}", flow="oms.group.edit", sent_at=NOW + 130)
        self.assertEqual(grouppending.group_pending(now=NOW + 200), [], "撤回之后改过了")

    def test_source_recalled_skips_seen_old_or_recalled_reply(self):
        put("om_s", G, "@_user_1 帮看下", NOW - 4000, mentions=[BOT])
        put("om_r", G, "好了", NOW - 3900, sender="app", sid="cli", parent="om_s")
        store.log_send(message_id="om_r", chat_id=G, msg_type="text", content="{}", flow="x", sent_at=NOW - 3900)
        store.mark_recalled("om_s", (NOW - 600) * 1000)
        self.assertEqual(len(grouppending.group_pending(now=NOW)), 1)
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, owner, attempts)
                              VALUES('om_r', ?, 'codex.reply', ?, ?, ?, 'codex', 1)""", (G, NOW - 100, NOW + 500, NOW - 50))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "撤回之后开跑的一包看过了")
        store.db().execute("DELETE FROM typing")
        store.mark_recalled("om_r")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Odo 那条已经撤了")
        store.db().execute("UPDATE messages SET deleted=0 WHERE message_id='om_r'")
        self.assertEqual(grouppending.group_pending(now=NOW + 25 * 3600), [], "超过 24 小时改不了，也就不列")

    def test_mention_from_a_run_started_before_does_not_count(self):
        """Odo 正在办他上一条时他又 @ 了一条，那一轮办完 @ 他是在回上一条，不算接了后一条"""
        from odo import runs
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("INSERT INTO agent_runs(id, started_at) VALUES('r_1', ?), ('r_2', ?)", (NOW - 400, NOW - 150))
        put("om_2", G, "@_user_1 还有一件", NOW - 300, mentions=[BOT])
        put("om_a", G, "上一件好了", NOW - 200, sender="app", sid="cli", mentions=["ou_xiaohe"])
        store.log_send(message_id="om_a", chat_id=G, sent_at=NOW - 200, owner="codex", run_id="r_1")
        self.assertEqual([g["last_message_id"] for g in grouppending.group_pending(now=NOW)], ["om_2"])
        put("om_b", G, "这件也好了", NOW - 100, sender="app", sid="cli", mentions=["ou_xiaohe"])
        store.log_send(message_id="om_b", chat_id=G, sent_at=NOW - 100, owner="codex", run_id="r_2")
        self.assertEqual(grouppending.group_pending(now=NOW), [])

    def test_orphan_claim_from_restart_does_not_count(self):
        """Codex 接到一半代回进程重启，撤掉的遗留 Typing 不能算「看过了」，否则再没人接"""
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, attempts)
                              VALUES('om_1', ?, 'codex.reply', ?, ?, ?, 'orphan', 'codex', 1)""", (G, NOW - 200, NOW + 500, NOW - 100))
        self.assertEqual([g["last_message_id"] for g in grouppending.group_pending(now=NOW)], ["om_1"])
        self.assertFalse(pending._claimed_ever("om_1"), "兜底提醒也不当它有人管")

    def test_overdue_counts_from_when_group_message_became_pending(self):
        """新规则让一小时前的旧消息突然算该接：从进待回列表算 N 分钟，不按消息多老马上报"""
        put("om_1", G, "@_user_1 帮看下", NOW - 3600, mentions=[BOT])
        sent = []
        with mock.patch.dict(os.environ, {"ODO_OVERDUE_MIN": "20"}):
            self.assertEqual(pending.check_overdue(now=NOW, notify=sent.append), [])
            self.assertEqual(pending.check_overdue(now=NOW + 600, notify=sent.append), [])
            self.assertEqual(pending.check_overdue(now=NOW + 1200, notify=sent.append), ["om_1"])
        self.assertEqual(len(sent), 1)

    def test_busy_group_does_not_block_settle(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        put("om_2", G, "别的事别的事", NOW - 5, sid="ou_other")
        self.assertEqual(len(grouppending.group_pending(now=NOW)), 1, "别人一直在说话不耽误")
        put("om_3", G, "补一张图", NOW - 4)
        self.assertEqual(grouppending.group_pending(now=NOW), [], "找 Odo 的人自己还在发，等他")

    def _waits(self, sec):
        """最后一条发出 sec 秒后接不接"""
        return len(grouppending.group_pending(now=NOW + sec)) == 1

    def test_said_something_waits_20s(self):
        """主人 12-28：群里改 20 秒"""
        put("om_1", G, "@_user_1 BX-1024 这单到哪了", NOW, mentions=[BOT])
        self.assertFalse(self._waits(19))
        self.assertTrue(self._waits(20))
        self.assertEqual(grouppending.group_pending(now=NOW + 20)[0]["due_ms"], (NOW + 20) * 1000)

    def test_only_mention_or_attachment_still_waits_60s(self):
        """主人 12-28：只 @ 或只发图片文件的仍等 60 秒——要说的多半在下一条，群里没有「他又说了」那道拦截"""
        img = json.dumps({"content": [[{"tag": "at", "user_name": "@_user_1"}, {"tag": "text", "text": " "}, {"tag": "img", "image_key": "k"}]]})
        for i, (text, kind, content) in enumerate([("@_user_1", "text", None), ("@_user_1 Odo，", "text", None), ("", "post", img)]):
            store.db().execute("DELETE FROM messages")
            put(f"om_{i}", G, text, NOW, mentions=[BOT], msg_type=kind, content=content)
            self.assertFalse(self._waits(59), text or kind)
            self.assertTrue(self._waits(60), text or kind)
            self.assertEqual(grouppending.group_pending(now=NOW + 60)[0]["due_ms"], (NOW + 60) * 1000)

    def test_file_quoting_odo_waits_60s(self):
        put("om_odo", G, "把表发我", NOW - 100, sender="app", sid=BOT)
        with mock.patch.object(grouppending, "_odo_message_ids", return_value={"om_odo"}):
            put("om_f", G, "", NOW, parent="om_odo", msg_type="file", content=json.dumps({"file_name": "12 月发货表.xlsx", "file_key": "f"}))
            self.assertFalse(self._waits(59), "文件名不算他说的话")
            self.assertTrue(self._waits(60))

    def test_words_after_bare_mention_drop_to_20s(self):
        """先只 @ 了一下、25 秒后才说要什么：两条合在一包里，从后一条起等 20 秒"""
        put("om_1", G, "@_user_1", NOW - 25, mentions=[BOT])
        self.assertFalse(self._waits(-1), "只 @ 了，还在等他说")
        put("om_2", G, "昵称那一栏没必要，删掉", NOW)
        self.assertFalse(self._waits(19))
        self.assertTrue(self._waits(20))

    def test_words_and_picture_together_wait_20s(self):
        post = json.dumps({"content": [[{"tag": "text", "text": "@_user_1 这个报错帮看下"}, {"tag": "img", "image_key": "k"}]]})
        put("om_1", G, "", NOW, mentions=[BOT], msg_type="post", content=post)
        self.assertTrue(self._waits(20))

    def test_other_agents_still_wait_60s(self):
        row = {"message_id": "om_b", "sender_id": "cli_x", "sender_type": "app", "create_time": NOW * 1000, "msg_type": "text",
               "content": json.dumps({"text": "@_user_1 已经接上"})}
        self.assertEqual(grouppending._waits([row], [(row, "bot_mention", "已经接上", None)]), {"cli_x": (NOW * 1000, 60)})

    def test_two_people_each_by_own_wait(self):
        put("om_1", G, "@_user_1 BX-1024 到哪了", NOW - 30, mentions=[BOT])
        put("om_2", G, "@_user_1", NOW - 5, sid="ou_other", mentions=[BOT])
        self.assertFalse(self._waits(20), "另一位只 @ 了，等他说完一起办")
        self.assertTrue(self._waits(55))

    def test_owner_pings_odo_then_talks_about_something_else(self):
        put("om_1", G, "@@_user_1", NOW - 300, sid=OWNER, mentions=[BOT])
        put("om_2", G, "@_user_1 下午好", NOW - 200, sid=OWNER, mentions=["ou_james"])
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_1"], "他之后 @ 别人说别的，不算他自己接了 @Odo 那条")

    def test_owner_quoting_another_message_did_not_take_this_one(self):
        """同事 @Odo 要办一件事，主人随后引用她更早的另一条、@ 她说别的事：不能当成主人接了这条"""
        put("om_0", G, "预回复加载不出来", NOW - 900, sid="ou_kefu")
        put("om_1", G, "@_user_1 帮我把刚关掉的单找回来", NOW - 300, sid="ou_kefu", mentions=[BOT])
        put("om_2", G, "@_user_1 今天模型慢", NOW - 255, sid=OWNER, mentions=["ou_kefu"], parent="om_0")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_1"], "引用的是别的消息，这条照样要接")
        put("om_3", G, "@_user_1 我帮你找", NOW - 200, sid=OWNER, mentions=["ou_kefu"])
        self.assertEqual(grouppending.group_pending(now=NOW), [], "没引用、直接 @ 她：他接了")

    def test_owner_quoting_this_one_or_speaking_in_same_thread_took_it(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        put("om_2", G, "我来看", NOW - 250, sid=OWNER, parent="om_1")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "引用了这条：他接了")
        put("om_t", G, "话题首条", NOW - 240, sid="ou_liu")
        put("om_3", G, "@_user_1 这个怎么弄", NOW - 230, sid="ou_liu", mentions=[BOT], parent="om_t")
        put("om_4", G, "@_user_1 我来弄", NOW - 200, sid=OWNER, mentions=["ou_liu"], parent="om_t")
        store.db().execute("UPDATE messages SET root_id='om_t', thread_id='omt_1' WHERE message_id IN ('om_3','om_4')")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "同一个话题里直接 @ 他：飞书把首条填成 parent_id，照旧算他接了")
        store.db().execute("UPDATE messages SET thread_id=NULL WHERE message_id='om_3'")
        self.assertEqual([m["message_id"] for m in grouppending.group_pending(now=NOW)[0]["new"]], ["om_3"], "话题外的那条，不算")

    def test_active_claim_blocks_whole_group(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, owner, attempts)
                              VALUES('om_x', ?, 'x', ?, ?, 'local_abc', 1)""", (G, NOW - 10, NOW + 500))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "别的会话正在这个群里办")

    def _claim(self, mid, started, stopped=None, reason=None, owner="codex", expires=None):
        store.db().execute("""INSERT OR REPLACE INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, attempts)
                              VALUES(?, ?, 'codex.reply', ?, ?, ?, ?, ?, 0)""", (mid, G, started, expires or NOW + 900, stopped, reason, owner))

    def test_second_pack_while_first_runs(self):
        """主人 12-02：同一个群最多两包并行。一包在跑时，它认领之后来的另打一包；两包都在跑就不再列"""
        put("om_1", G, "@_user_1 提开发单", NOW - 300, sid=OWNER, mentions=[BOT])
        put("om_2", G, "@_user_1 总结高频问题", NOW - 290, sid="ou_he", mentions=[BOT])
        self._claim("om_2", NOW - 200)
        put("om_3", G, "@_user_1 出来干活", NOW - 120, sid="ou_zhou", mentions=[BOT])
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_3"], "第一包那两条不再算进来")
        self.assertEqual(got[0]["running"], 1)
        self._claim("om_3", NOW - 10)
        put("om_4", G, "@_user_1 还有一件", NOW - 100, sid="ou_li", mentions=[BOT])
        self.assertEqual(grouppending.group_pending(now=NOW), [], "已经两包在跑")

    def test_claim_adopted_mid_run_without_response_is_relisted(self):
        """一包跑到一半顺手静默认领了新来的 @Odo，结束时没回应，要再列出来；回应过的不列"""
        from odo import runs
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("INSERT INTO agent_runs(id, started_at, chat_id, message_id) VALUES('r_1', ?, ?, 'om_1')", (NOW - 400, G))
        put("om_1", G, "@_user_1 还没齐全", NOW - 420, mentions=[BOT])
        put("om_2", G, "@_user_1 有的", NOW - 200, sid="ou_ning2", mentions=[BOT])
        for mid, started in (("om_1", NOW - 400), ("om_2", NOW - 150)):
            self._claim(mid, started)
            store.db().execute("UPDATE typing SET run_id='r_1' WHERE message_id=?", (mid,))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "那一包还在跑，不另开一包抢")
        store.db().execute("UPDATE typing SET stopped_at=?, stop_reason='run_end'", (NOW - 60,))
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_2"], "为 om_1 开的那包看过 om_1，顺手认领的 om_2 没回应")
        store.db().execute("""INSERT INTO msg_reactions(message_id, emoji_type, operator_type, operator_id, action_time)
                              VALUES('om_2', 'OK', 'app', ?, ?)""", (BOT, (NOW - 30) * 1000))
        self.assertEqual(grouppending.group_pending(now=NOW), [], "贴过确认表情就算接了")

    def test_other_session_claim_still_blocks(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        self._claim("om_x", NOW - 10, owner="local_abc")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "Claude 会话在这个群办，Codex 不插")

    def test_first_pack_busy_is_relisted_after_second_pack_done(self):
        """第一包模型忙没跑成、并行的第二包跑完了：第一包那几条要再列出来，不能被第二包的认领盖掉"""
        put("om_1", G, "@_user_1 总结高频问题", NOW - 300, sid="ou_he", mentions=[BOT])
        put("om_3", G, "@_user_1 出来干活", NOW - 200, sid="ou_zhou", mentions=[BOT])
        self._claim("om_1", NOW - 250, stopped=NOW - 30, reason="busy")
        self._claim("om_3", NOW - 150, stopped=NOW - 60, reason="replied")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_1"])

    def test_sequential_retry_after_busy_counts_as_seen(self):
        """没并行：上一包没跑成停了以后，下一包开跑认领了更晚的一条，就算把前面的也看过了（老规矩）"""
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        put("om_3", G, "@_user_1 补一句", NOW - 200, mentions=[BOT])
        self._claim("om_1", NOW - 250, stopped=NOW - 220, reason="busy")
        self._claim("om_3", NOW - 150, stopped=NOW - 60, reason="replied")
        self.assertEqual(grouppending.group_pending(now=NOW), [])

    def test_send_keeps_other_packs_silent_claim(self):
        from odo import reactions
        self._claim("om_a", NOW - 100)
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, owner, attempts, emoji)
                              VALUES('om_b', ?, 'x', ?, ?, 'codex', 0, 'Typing')""", (G, NOW - 100, NOW + 900))
        with mock.patch.object(reactions, "_remove"):
            reactions.after_send(G)
        rows = dict(store.db().execute("SELECT message_id, stopped_at IS NULL FROM typing").fetchall())
        self.assertEqual(rows, {"om_a": 1, "om_b": 0}, "代回进程的静默认领留给它自己撤；挂着表情的照撤")

    def test_can_parallel_rules(self):
        a = {"reason": "group", "_t0": NOW - 100, "new": [{"message_id": "om_1", "open_id": "ou_owner"}, {"message_id": "om_2", "open_id": "ou_he"}]}
        ok = {"reason": "group", "new": [{"message_id": "om_3", "open_id": "ou_zhou"}]}
        self.assertTrue(codexreply.can_parallel([a], ok, now=NOW))
        self.assertFalse(codexreply.can_parallel([a], {"reason": "group", "new": [{"message_id": "om_3", "open_id": "ou_he"}]}), "同一个人接着说")
        self.assertFalse(codexreply.can_parallel([a], {"reason": "group", "new": [{"message_id": "om_3", "open_id": "ou_x", "parent_id": "om_2"}]}), "引用前一包那条")
        self.assertFalse(codexreply.can_parallel([a], {"reason": "group", "new": [{"message_id": "om_3", "open_id": "ou_x", "kind": "reply_odo", "parent_ms": (NOW - 50) * 1000}]}), "回前一包刚发的话")
        self.assertTrue(codexreply.can_parallel([a], {"reason": "group", "new": [{"message_id": "om_3", "open_id": "ou_x", "kind": "reply_odo", "parent_ms": (NOW - 900) * 1000}]}))
        self.assertFalse(codexreply.can_parallel([a, ok], {"reason": "group", "new": [{"message_id": "om_9", "open_id": "ou_y"}]}), "最多两包")
        self.assertFalse(codexreply.can_parallel([{"reason": "crm", "new": []}], ok), "私聊一次一包")

    def test_reply_to_odo_message_carries_its_flow(self):
        store.log_send(message_id="om_odo", chat_id=G, receive_id=G, receive_id_type="chat_id", msg_type="interactive",
                       content="{}", flow="listing.param_confirm.remind", asks=0, sent_at=NOW - 900, error=None)
        put("om_1", G, "我那 23 条明天补", NOW - 300, parent="om_odo")
        g = grouppending.group_pending(now=NOW)[0]
        self.assertEqual((g["new"][0]["kind"], g["new"][0]["replies_to_flow"]), ("reply_odo", "listing.param_confirm.remind"))

    def test_quote_group_files_without_mention(self):
        content = json.dumps({"file_key": "f1", "file_name": "海运报价2026-11-24.xlsx"})
        put("om_f", Q, "", NOW - 300, sid=QUOTER, msg_type="file", content=content)
        put("om_f2", G, "", NOW - 300, sid=QUOTER, msg_type="file", content=content)
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([g["chat_id"] for g in got], [Q], "只有项目群的文件不用 @")
        self.assertIn("物流报价原表", got[0]["duty"])
        self.assertEqual(got[0]["new"][0]["text"], "[文件] 海运报价2026-11-24.xlsx")

    def test_code_list_in_registered_group_without_mention(self):
        """有人贴一串货号让大家查：不 @ 也由 Odo 先接；只带一两个货号的闲聊、别的群不算"""
        store.register_chat(A, "group_list", "group")
        put("om_a1", A, "大家检查下这些还有没有货：\nBX-1024\nBX-2031\nBX-3301", NOW - 300, sid="ou_cheng")
        put("om_a2", A, "BX-4410 正在处理", NOW - 280, sid="ou_ning")
        put("om_a3", G, "BX-1024 BX-2031 BX-3301", NOW - 300, sid="ou_cheng")
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([g["chat_id"] for g in got], [A])
        self.assertEqual([m["message_id"] for m in got[0]["new"]], ["om_a1"])
        self.assertEqual(got[0]["duty"], "货号库存排查")
        put("om_a4", A, "【库存通知】缺货提醒：您关注的货号：BX-5512（东仓）库存不足", NOW - 200, sid="ou_li")
        self.assertEqual(grouppending.trigger_kind(store.db().execute("SELECT * FROM messages WHERE message_id='om_a4'").fetchone(), A, BOT, OWNER, set()), "code_check")

    def test_wait_group_question_only_after_ops_stay_silent(self):
        store.register_chat(W, "group_list", "group")
        store.db().execute("UPDATE chats SET name=? WHERE chat_id=?", ("OMS 发货群", W))
        put("om_post", W, "东仓 发货申请 CG-20310001 单号 EX-771009", NOW - 40 * 60, sid="ou_ops")
        put("om_q", W, "@_user_1 EX-771009 的追踪号有了吗", NOW - 20 * 60, sid="ou_wuliu", mentions=["ou_ops"], parent="om_post")
        put("om_x", W, "收到", NOW - 25 * 60, sid="ou_wuliu")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "才 20 分钟，先等运营")
        got = grouppending.group_pending(now=NOW + 11 * 60)
        self.assertEqual([(m["message_id"], m["kind"]) for m in got[0]["new"]], [("om_q", "unanswered")], "「收到」不像在问单子")
        self.assertIn("运营没回", got[0]["duty"])
        put("om_post2", W, "发货申请：CG-20310003 单号：EX-771010 追踪编号：7KCW", NOW - 35 * 60, sid="ou_ops3")
        put("om_pdf", W, "", NOW - 35 * 60, sid="ou_ops3", msg_type="file", content=json.dumps({"file_name": "001_EX-771010.pdf"}))
        self.assertEqual([m["message_id"] for m in grouppending.group_pending(now=NOW + 11 * 60)[0]["new"]], ["om_q"], "贴单子、贴文件不算在问")
        put("om_other", W, "西仓 发货申请 CG-20310002 ...", NOW - 15 * 60, sid="ou_ops2")
        self.assertEqual(len(grouppending.group_pending(now=NOW + 11 * 60)), 1, "别的运营贴新单不算有人在回他")
        put("om_ops", W, "我看下", NOW - 10 * 60, sid="ou_ops")
        self.assertEqual(grouppending.group_pending(now=NOW + 11 * 60), [], "被问的运营说话了，交给她")

    def test_group_post_without_references_is_filled_once(self):
        """发群时追踪编号都写着「未知」：等一阵没人补，Odo 自己查了补上，不用等人 @"""
        W = F
        store.register_chat(W, "group_list", "group")
        post = ("发货申请：CG-20310008\n\n1. 东仓，9箱\n单号：EX-771001\n追踪编号：{}\n收货地址：一号仓\n\n"
                "第1票发货单号：BX-10240027\n\n2. 西仓，6箱\n单号：EX-771002\n追踪编号：{}\n收货地址：二号仓")
        put("om_full", W, post.format("4T8KEO3W", "2Q94OMAN"), NOW - 3600, sid="ou_ops")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "编号齐的帖子不叫 Codex")
        put("om_post", W, post.format("未知", "未知"), NOW - 14 * 60, sid="ou_ops")
        self.assertEqual(grouppending.group_pending(now=NOW), [], "先等 15 分钟")
        late = NOW + 2 * 60
        put("om_push", W, "@_user_1 下推发货单谢谢", NOW - 60, sid="ou_wl", mentions=["ou_ops"], parent="om_post")
        self.claim(W, "om_push", NOW - 50)
        got = grouppending.group_pending(now=late)
        self.assertEqual([(m["message_id"], m["kind"]) for m in got[0]["new"]], [("om_post", "ref_missing")],
                         "引用帖子说别的事、等待时别的包认领过更晚的，都不算补过")
        self.assertIn("群发帖缺追踪编号", codexreply.build_group_prompt(got[0]))
        put("om_a", W, "EX-771001 追踪编码 4T8KEO3W", NOW + 10, sender="app", sid="cli", parent="om_push")
        self.assertEqual(len(grouppending.group_pending(now=late)), 1, "只补了一票，还缺一票")
        put("om_b", W, "EX-771002 追踪编码 2Q94OMAN", NOW + 20, sid="ou_ops")
        self.assertEqual(grouppending.group_pending(now=late), [], "谁补上的都算")
        store.db().execute("DELETE FROM messages WHERE message_id IN ('om_a','om_b')")
        self.claim(W, "om_post", late)
        self.assertEqual(grouppending.group_pending(now=late + 600), [], "Codex 看过、还没出号的归它那条在办，不反复叫")

    def claim(self, cid, mid, at):
        store.db().execute("""INSERT OR REPLACE INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, attempts)
                              VALUES(?, ?, 'codex.reply', ?, ?, ?, 'done', 'codex', 1)""", (mid, cid, at, at + 900, at + 5))

    def test_reference_gaps_in_real_post_shapes(self):
        f = next(r["fill"] for r in self.real[F]["rules"] if r["id"] == "ref_missing")
        hand = "南仓14\n- 112箱--海运--单号：EX-771005\n追踪编号: {}\n收货地址：三号仓 - 0000"
        for v, gap in (("--", True), ("", True), ("未知", True), ("待更新", True), ("12C9C2KX", False)):
            self.assertEqual(bool(groups.unfilled(f, hand.format(v))), gap, v)
        self.assertEqual(groups.unfilled(f, "EX-771006 追踪编码有了吗"), [], "问的不是帖子")
        self.assertEqual(groups.filled(f, "EX-771005 追踪编码 12C9C2KX"), {"EX-771005"})
        self.assertEqual(groups.filled(f, "EX-771005 已发 20261218，单 BX-10240027"), set(), "日期、发货单号不是追踪编号")

    def test_fixed_task_only_named_people_and_after_since(self):
        wang = QUOTER
        f = json.dumps({"file_name": "快递报价.xlsx"})
        put("om_other", Q, "", NOW - 300, sid="ou_x", msg_type="file", content=f)
        put("om_owner", Q, "", NOW - 300, sid=OWNER, msg_type="file", content=f)
        put("om_hi", Q, "好的收到", NOW - 290, sid=wang)
        self.assertEqual(grouppending.group_pending(now=NOW), [])
        put("om_t", Q, "@_user_1 美线渠道已取消，麻烦在系统删除下该渠道哈", NOW - 200, sid=wang)
        got = grouppending.group_pending(now=NOW)[0]
        self.assertEqual([(m["message_id"], m["kind"]) for m in got["new"]], [("om_t", "quote_text")])
        self.assertIn("渠道", codexreply.build_prompt(got))
        for r in self.data[Q]["rules"]:
            r["since"] = "2027-01-15 16:00"   # NOW 是北京时间 16:00
        self.assertEqual(grouppending.group_pending(now=NOW), [], "新开的规则不捞旧消息")

    def test_failed_or_busy_run_is_listed_again(self):
        """那一轮跑失败了：不能因为认领过就当看过，要再列出来"""
        put("om_1", G, "@_user_1 去系统建单吧", NOW - 300, mentions=[BOT])
        for why, n in (("busy", 1), ("failed", 1), ("manual", 0)):
            store.db().execute("""INSERT OR REPLACE INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, attempts)
                                  VALUES('om_1', ?, 'codex.reply', ?, ?, ?, ?, 'codex', 1)""", (G, NOW - 200, NOW + 500, NOW - 100, why))
            self.assertEqual(len(grouppending.group_pending(now=NOW)), n, why)

    def test_handle_retries_failed_group_once_then_tells_owner(self):
        item = {"chat_id": G, "last_message_id": "om_1", "reason": "group", "name": "群", "group_name": "群", "new": [], "recent": [],
                "waiting_sec": 60, "last_at": "12-01 10:00"}
        st, calls, told = {"chats": {}, "handled": {}, "retry": {}}, [], []
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.multiple(codexreply, load_state=lambda: st, save_state=lambda s: None, run_codex=lambda *a, **k: (1, "t", "断了"),
                                 odo=lambda *a: calls.append(a) or ok, record=lambda d: None, commit_notes=lambda *a: None,
                                 tell_owner=lambda *a, **k: told.append(a), fresh_session=lambda s, n: (s, n), handbook_rev=lambda: None,
                                 build_prompt=lambda *a, **k: "", effort_for=lambda i: "high"):
            codexreply.handle(dict(item))
            self.assertIn(("thinking", "stop", "om_1", "--stop-reason", "failed"), calls)
            self.assertNotIn("om_1", st["handled"])
            self.assertEqual((st["retry"]["om_1"]["n"], told), (1, []))
            codexreply.handle(dict(item))
            self.assertIn("om_1", st["handled"])
            self.assertEqual(len(told), 1)

    def test_parallel_pack_uses_its_own_thread(self):
        """并行的第二包不续群里那条长期对话（前一包正占着），也不把它记成群的长期对话"""
        m = {"message_id": "om_3", "at": "12-02 18:20", "from": "周", "open_id": "ou_zhou", "kind": "mention_odo", "text": "出来干活"}
        item = {"chat_id": G, "last_message_id": "om_3", "reason": "group", "name": "群", "group_name": "群", "new": [m], "recent": [],
                "waiting_sec": 60, "last_at": "12-02 18:20", "_parallel_with": [{"at": "12-02 18:19", "from": "小禾", "text": "总结高频问题"}]}
        st = {"chats": {G: {"session": "main", "via": "app"}}, "chats_parallel": {G: {"session": "side"}}, "handled": {}, "retry": {}}
        seen, prompts = [], []
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.multiple(codexreply, load_state=lambda: st, save_state=lambda s: None,
                                 run_codex=lambda p, s, *a, **k: seen.append((s, k.get("name"))) or prompts.append(p) or (0, "side2", "结果：已回复｜办完"),
                                 odo=lambda *a, **k: ok, record=lambda d: None, commit_notes=lambda *a: None, discover_followup=lambda *a: None,
                                 tell_owner=lambda *a, **k: None, fresh_session=lambda s, n: (s, n), handbook_rev=lambda: None,
                                 effort_for=lambda i: "high"):
            codexreply.handle(item)
        self.assertEqual(seen[0][0], "side")
        self.assertTrue(seen[0][1].endswith("--并行"))
        self.assertIn("同时在跑", prompts[0])
        self.assertIn("总结高频问题", prompts[0])
        self.assertEqual((st["chats"][G]["session"], st["chats_parallel"][G]["session"]), ("main", "side2"))

    def test_off_hours_wait_for_morning_but_owner_and_window(self):
        night = NOW + 6 * 3600   # 北京时间 22:00
        put("om_1", G, "@_user_1 帮看下单子", night - 300, mentions=[BOT])
        g = grouppending.group_pending(now=night)[0]
        self.assertGreater(g["due_ms"], (night + 8 * 3600) * 1000, "下班后来的留到下个工作日早上")
        put("om_2", G, "@_user_1 看一下", night - 200, sid=OWNER, mentions=[BOT])
        self.assertLessEqual(grouppending.group_pending(now=night)[0]["due_ms"], night * 1000, "主人叫的照办")
        monday = NOW + 3 * 86400 - 6 * 3600   # 周一 10:00
        self.assertEqual(len(grouppending.group_pending(now=monday)), 1, "周五晚上的周一早上还看得到，不受 3 小时限制")

    # ---- 下班提示（晚上在群里 @Odo 的排到早上，不说一声看着像没人理）----
    EVE = NOW + 4 * 3600 + 600   # 周五北京时间 20:10

    def _notice(self, mid, sid="ou_xiaohe", after=40):
        """走一遍前台：真发了就照 send_note 的样子落库，返回发出去的字"""
        sent = []

        def note(cid, text, **kw):
            t = self._at(mid) + after
            om = f"om_notice_{mid}"
            store.log_send(message_id=om, chat_id=cid, receive_id=cid, receive_id_type="chat_id", msg_type="post", content="{}",
                           flow=kw["flow"], asks=0, sent_at=t, error=None, reply_to=kw["reply_to"], owner=None)
            put(om, cid, text, t, sender="app", sid="cli_odo", parent=kw["reply_to"])
            sent.append(text)
            return {"message_id": om}
        r = store.db().execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone()
        item = {"message_id": mid, "chat_id": r["chat_id"], "msg_type": r["msg_type"], "create_time": r["create_time"],
                "body": {"content": r["content"]}}
        with mock.patch.object(send, "send_note", side_effect=note):
            frontdesk.group_notice(item, sid, now=self._at(mid) + after)
        return sent

    @staticmethod
    def _at(mid):
        return int(store.db().execute("SELECT create_time FROM messages WHERE message_id=?", (mid,)).fetchone()[0]) // 1000

    def test_off_hours_notice_in_group_once_and_still_pending_for_morning(self):
        put("om_1", G, "@_user_1 你能在群里看到老周吗", self.EVE, mentions=[BOT])
        sent = self._notice("om_1")
        self.assertEqual(len(sent), 1)
        self.assertIn("周一", sent[0])
        g = grouppending.group_pending(now=self.EVE + 300)[0]
        self.assertEqual([m["message_id"] for m in g["new"]], ["om_1"], "提示不算接了")
        self.assertGreater(g["due_ms"], (self.EVE + 86400) * 1000, "事情照旧留到上班")
        put("om_2", G, "@_user_1 帮看下这张单", self.EVE + 600, sid="ou_li", mentions=[BOT])
        self.assertEqual(self._notice("om_2", "ou_li"), [], "一个群一晚只说一次")
        g = grouppending.group_pending(now=self.EVE + 900)[0]
        self.assertEqual(len(g["new"]), 2)
        self.assertGreater(g["due_ms"], (self.EVE + 86400) * 1000, "刚发过提示不算正聊着，别人的也不叫醒代回")

    def test_off_hours_notice_then_wants_now(self):
        for said, now in (("那现在帮我弄下吧", True), ("好的", False), ("不急，明天弄就行", False)):
            store.db().execute("DELETE FROM messages")
            store.db().execute("DELETE FROM sends")
            put("om_1", G, "@_user_1 帮看下这张单", self.EVE, mentions=[BOT])
            self.assertEqual(len(self._notice("om_1")), 1)
            put("om_2", G, said, self.EVE + 120)
            g = grouppending.group_pending(now=self.EVE + 400)[0]
            self.assertIn("om_1", [m["message_id"] for m in g["new"]])
            self.assertEqual(g["due_ms"] <= (self.EVE + 400) * 1000, now, said)

    def test_off_hours_notice_not_sent(self):
        put("om_chat", G, "今天午饭吃啥", self.EVE)
        put("om_day", G, "@_user_1 帮看下单子", NOW, mentions=[BOT])
        put("om_urgent", G, "@_user_1 急，帮看下单子", self.EVE, mentions=[BOT])
        put("om_ok", G, "@_user_1 好的", self.EVE, mentions=[BOT])
        put("om_owner", G, "@_user_1 帮看下单子", self.EVE, sid=OWNER, mentions=[BOT])
        put("om_late", G, "@_user_1 帮看下单子", self.EVE + 9000, mentions=[BOT])
        for mid in ("om_chat", "om_day", "om_urgent", "om_ok", "om_late"):
            self.assertEqual(self._notice(mid), [], mid)
        self.data[G]["mention"] = "owner"
        put("om_1", G, "@_user_1 帮看下单子", self.EVE + 60, mentions=[BOT])
        self.assertEqual(self._notice("om_1"), [], "只认主人的群，别人 @ 不接也不说")
        self.data[G]["mention"] = "anyone"
        put("om_r", G, "看了", self.EVE + 70, sender="app", sid="cli_odo", parent="om_1")
        self.assertEqual(self._notice("om_1"), [], "已经回过他了")

    def test_lunch_notice_and_hold(self):
        noon = NOW - 4 * 3600 + 600   # 周五北京时间 12:10
        back = (noon + 20 * 60) * 1000   # 12:30
        put("om_1", G, "@_user_1 帮看下这张单", noon, mentions=[BOT])
        sent = self._notice("om_1")
        self.assertEqual(len(sent), 1)
        self.assertIn("12 点半", sent[0])
        self.assertGreaterEqual(grouppending.group_pending(now=noon + 300)[0]["due_ms"], back, "说了 12 点半回来，就真等到 12 点半")
        put("om_2", G, "@_user_1 这张也看下", noon + 120, sid="ou_li", mentions=[BOT])
        self.assertEqual(self._notice("om_2", "ou_li"), [], "一个午休只说一次")
        put("om_3", G, "那现在帮我弄下吧", noon + 200, parent="om_notice_om_1")
        self.assertLess(grouppending.group_pending(now=noon + 400)[0]["due_ms"], back, "说要就当场办")

    def test_lunch_urgent_reply_and_fixed_tasks_not_held(self):
        noon = NOW - 4 * 3600 + 600
        put("om_1", G, "@_user_1 急，帮看下单子", noon, mentions=[BOT])
        self.assertEqual(self._notice("om_1"), [])
        self.assertEqual(grouppending.group_pending(now=noon + 100)[0]["due_ms"], (noon + 20) * 1000)
        store.db().execute("DELETE FROM messages")
        put("om_2", G, "@_user_1 单子拉不到", noon, mentions=[OWNER])   # 登记表里的规则
        put("om_3", G, "@_user_1 帮看下", noon + 5, mentions=[BOT])
        self.assertEqual(grouppending.group_pending(now=noon + 100)[0]["due_ms"], (noon + 25) * 1000)

    def test_group_notice_does_not_wake_private_chat(self):
        put("om_1", G, "@_user_1 帮看下这张单", self.EVE, mentions=[BOT])
        self._notice("om_1")
        self.assertEqual(pending._talked_elsewhere_ms(store.db(), "oc_p2p", "ou_xiaohe", (self.EVE + 300) * 1000), 0)

    # ---- 主动发现 ----
    T, SI, CAT = T, OPERATOR, "ou_laozhou"

    def _weekly(self):
        store.register_chat(self.T, "group_list", "group")
        store.register_chat("oc_si", "event", "p2p", self.SI)
        put("om_qty", self.T, "@_user_1 今天可以发600", NOW - 900, sid="ou_he", mentions=[self.CAT])

    def test_discover_goes_to_private_chat(self):
        """有人在群里 @ 经办人「手工建单吧，走快递」，没 @Odo：去经办人的私聊里办"""
        self._weekly()
        put("om_d", self.T, "@_user_1 手工建单吧，走快递", NOW - 120, sid=self.CAT, mentions=[self.SI])
        put("om_more", self.T, "@_user_1 剩下的啥时候到哇", NOW - 20, sid=self.CAT, mentions=["ou_he"])
        self.assertEqual(grouppending.group_pending(now=NOW), [], "不进群里那一包")
        got = grouppending.discover_pending(now=NOW)
        self.assertEqual([(g["chat_id"], g["open_id"], g["last_message_id"], g["group_id"]) for g in got], [("oc_si", self.SI, "om_d", self.T)])
        prompt = codexreply.build_prompt(got[0])
        for x in ("主动发现", "om_d", "今天可以发600", "oc_si", "临时单"):
            self.assertIn(x, prompt)
        self.assertNotEqual(codexreply._thread_kind(got[0]), "群聊", "接她私聊那条对话")
        # 这一轮认领过：不再列；也不让群里那一包以为看过了
        put("om_at", self.T, "@_user_1 要 Excel", NOW - 200, sid=self.CAT, mentions=[BOT])
        store.db().execute("""INSERT INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, attempts)
                              VALUES('om_d', ?, 'codex.discover', ?, ?, ?, 'manual', 'codex', 1)""", (self.T, NOW - 60, NOW + 500, NOW - 10))
        self.assertEqual(grouppending.discover_pending(now=NOW), [])
        self.assertEqual([g["last_message_id"] for g in grouppending.group_pending(now=NOW + 60)], ["om_at"])

    def test_discover_ignores_questions_done_and_takeover(self):
        self._weekly()
        for i, t in enumerate(("这单建好了吗", "@_user_1 先别建单", "@_user_1 今天怎么建单？", "@_user_1 单已建，走快递", "@_user_1 看一下本周需求")):
            put(f"om_n{i}", self.T, t, NOW - 300 + i, sid=self.CAT, mentions=[self.SI])
        put("om_self", self.T, "@_user_1 我手工建单，走快递", NOW - 200, sid=self.SI, mentions=[self.CAT])
        put("om_odo", self.T, "@_user_1 @_user_2 手工建单吧", NOW - 190, sid=self.CAT, mentions=[BOT, self.SI])
        self.assertEqual(grouppending.discover_pending(now=NOW), [])
        put("om_d", self.T, "小唐建单发海运哈", NOW - 120, sid=self.CAT)
        self.assertEqual(len(grouppending.discover_pending(now=NOW)), 1, "写了名字没 @")
        store.set_meta("takeover:oc_si", {"owner": "claude", "until": NOW + 600, "at": NOW})
        self.assertEqual(grouppending.discover_pending(now=NOW), [], "她的私聊被别的会话接管着")
        self.assertEqual(grouppending.discover_pending(now=NOW + 3 * 3600), [], "隔太久她自己建了")

    def test_discover_run_cannot_speak_in_source_group(self):
        from odo import runs
        self._weekly()
        put("om_d", self.T, "@_user_1 手工建单吧", NOW - 120, sid=self.CAT, mentions=[self.SI])
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("INSERT INTO agent_runs(id, started_at, trigger, message_id) VALUES('r_d',?,'message:discover','om_d'), ('r_g',?,'message:group','om_d')", (NOW, NOW))
        with mock.patch.object(send, "_send_message", return_value={"message_id": "om_x"}), mock.patch.object(send, "_guard_repeats", False), \
                mock.patch.object(send, "_guard_claude", False), mock.patch.object(send, "_pace", False):
            with mock.patch.dict(os.environ, {"ODO_HUB_RUN": "r_d"}):
                with self.assertRaises(send.TakenSend):
                    send.send_message(self.T, "text", {"text": "我来建"})
                self.assertTrue(send.send_message("oc_si", "text", {"text": "x"}))
                self.assertTrue(send.send_message(P, "text", {"text": "麻烦过一下"}), "别的群照常请审核")
            with mock.patch.dict(os.environ, {"ODO_HUB_RUN": "r_g"}):
                self.assertTrue(send.send_message(self.T, "text", {"text": "x"}))

    def test_pending_json_includes_groups_and_prompt_and_thread_name(self):
        put("om_1", G, "@_user_1 帮看下", NOW - 300, mentions=[BOT])
        with mock.patch("time.time", return_value=NOW):
            items = json.loads(pending.main_json(mock.Mock(window_min=180, settle=20, include_owner=False)))
        self.assertEqual([i["reason"] for i in items], ["group"])
        prompt = codexreply.build_prompt(items[0])
        self.assertIn("codex/group-chat.md", prompt)
        self.assertIn("om_1", prompt)
        self.assertEqual(codexreply.thread_name("群聊", items[0]["name"]), "odo--群聊--办公室群")


if __name__ == "__main__":
    unittest.main()
