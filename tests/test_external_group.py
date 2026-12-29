"""外部群（供应商、承运商拉的群）：群里别家机器人不能当成 Odo；写了 from_app 的规则才认机器人发的通知；
"mention": "staff" 的群只认公司同事 @Odo，外部公司的人 @ 不接。

这种群里别家的通知机器人一天能发几十条。所有 sender_type='app' 都算 Odo 说的话，同事引用那些通知会被当成在回 Odo，
通知本身也会被当成「Odo 已经回过了」。人名、单号、群都是编的。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import copy
import json
import os
import unittest
from unittest import mock

from odo import grouppending, groups, store  # noqa: E402

NOW = 1_800_000_000
Y = "oc_external_group"
KD_BOT, KD_BOT_OPEN, ODO_APP = "cli_carrier", "ou_carrier_bot", "cli_odo1"
BOT, OWNER = "ou_bot", "ou_owner"
LIN, HUANG = "ou_xiaohe", "ou_carrier_staff"   # 小禾（我们的同事）、阿宁（承运商的人）


def put(mid, text, t, sender="user", sid=LIN, mentions=(), parent=None):
    store.upsert_message({"message_id": mid, "chat_id": Y, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}, "parent_id": parent,
                          "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})


class ExternalGroupTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats", "msg_reactions", "emotions"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": OWNER, "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        self.data = copy.deepcopy(groups.all_groups())
        self.data[Y] = {"name": "承运商对接群", "mention": "staff", "bots": {KD_BOT: "快运通知", KD_BOT_OPEN: "快运通知"}, "rules": [
            {"id": "kd_notice", "type": "fixed", "on": True, "since": "2020-01-01 00:00", "from_app": [KD_BOT, KD_BOT_OPEN], "no_mentions": True,
             "text": r"KD\d{12}", "not_text": r"(?<![\w.])@", "label": "承运商发了异常件通知（没 @ 人）", "duty": "异常件 @ 对应的同事"}]}
        self.reg = mock.patch.object(groups, "all_groups", lambda: self.data)
        self.reg.start()
        store.set_meta("bot", {"open_id": BOT, "app_id": ODO_APP})
        store.register_chat(Y, "group_list", "group")

    def tearDown(self):
        self.reg.stop()
        self.env.stop()

    def kinds(self, now=NOW):
        got = grouppending.group_pending(now=now)
        return [(m["message_id"], m["kind"]) for g in got for m in g["new"]]

    def test_odo_is_told_apart_from_other_bots(self):
        put("om_o", "hi", NOW - 300, sender="app", sid=ODO_APP)
        put("om_y", "KD800714956813 已拦截", NOW - 300, sender="app", sid=KD_BOT)
        self.assertTrue(store.is_odo({"sender_type": "app", "sender_id": ODO_APP}))
        self.assertFalse(store.is_odo({"sender_type": "app", "sender_id": KD_BOT}))
        ids = grouppending._odo_message_ids(store.db(), Y)
        self.assertIn("om_o", ids)
        self.assertNotIn("om_y", ids)

    def test_quoting_other_bot_is_not_replying_to_odo(self):
        put("om_y", "KD800714956813 已拦截", NOW - 600, sender="app", sid=KD_BOT)
        put("om_1", "好的谢谢", NOW - 300, parent="om_y")
        self.assertNotIn("om_1", [m for m, _ in self.kinds()])

    def test_carrier_notice_triggers_fixed_rule_and_shows_bot_name(self):
        put("om_n", "运单号 创单备注\nKD400705381061 街道对应城市邮编与原信息不匹配，需确认城市邮编", NOW - 300, sender="app", sid=KD_BOT)
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([(m["message_id"], m["kind"]) for m in got[0]["new"]], [("om_n", "kd_notice")])
        self.assertEqual(got[0]["new"][0]["from"], "快运通知")
        self.assertEqual([m["who"] for m in got[0]["recent"]], ["快运通知"], "上下文里不显示成 Odo")

    def test_carrier_notice_is_not_taken_by_another_bot_reply(self):
        put("om_n", "KD400705381061 地址错误，搜不到指定街道信息", NOW - 600, sender="app", sid=KD_BOT)
        put("om_x", "补充：请尽快处理", NOW - 500, sender="app", sid=KD_BOT, parent="om_n")
        self.assertIn(("om_n", "kd_notice"), self.kinds())

    def test_odo_quote_reply_takes_it(self):
        put("om_n", "KD400705381061 地址错误，搜不到指定街道信息", NOW - 600, sender="app", sid=KD_BOT)
        put("om_r", "麻烦看下 KD400705381061", NOW - 500, sender="app", sid=ODO_APP, parent="om_n", mentions=[LIN])
        self.assertEqual(self.kinds(), [])

    def test_notice_with_mentions_skipped(self):
        put("om_a", "@_user_1 KD800714956813 已拦截", NOW - 600, sender="app", sid=KD_BOT, mentions=[LIN])
        put("om_b", "@老周 KD100706707476  =KD500704198752   换单收到", NOW - 590, sender="app", sid=KD_BOT)
        put("om_c", "快运小提示：海外最新延误资讯", NOW - 580, sender="app", sid=KD_BOT)
        self.assertEqual(self.kinds(), [], "带 @ 的是在回某个同事；不带单号的不管")

    def test_receipt_without_mention_still_routed(self):
        put("om_a", "KD800714956813   已拦截", NOW - 600, sender="app", sid=KD_BOT)
        self.assertEqual(self.kinds(), [("om_a", "kd_notice")])

    def test_realtime_event_bot_open_id_also_triggers(self):
        """实时推送里同一个机器人是 sender_type=bot、open_id，历史同步里才是 app、cli_…"""
        put("om_e", "标题 运单号 跟踪号 国家名称 超尺寸 KD500713003100 571205312333 日本", NOW - 300,
            sender="bot", sid=KD_BOT_OPEN)
        got = grouppending.group_pending(now=NOW)
        self.assertEqual([(m["message_id"], m["kind"]) for m in got[0]["new"]], [("om_e", "kd_notice")])
        self.assertEqual(got[0]["new"][0]["from"], "快运通知")
        self.assertEqual([m["who"] for m in got[0]["recent"]], ["快运通知"])

    def test_email_in_notice_is_not_a_mention(self):
        """通知里带派送商邮箱，不能被「正文有 @」拦掉"""
        put("om_m", "运单号 跟踪号 联系方式 KD700704116314 TRK01087205951744 派送商联系邮箱：ca@carrier.example.com", NOW - 300,
            sender="bot", sid=KD_BOT_OPEN)
        self.assertEqual(self.kinds(), [("om_m", "kd_notice")])

    def at_odo(self, mid, sid, his, mine="t_us"):
        store.upsert_message({"message_id": mid, "chat_id": Y, "msg_type": "text", "create_time": (NOW - 300) * 1000,
                              "update_time": (NOW - 300) * 1000, "body": {"content": json.dumps({"text": "@_user_1 以后不用提醒我了"})},
                              "sender": {"id": sid, "sender_type": "user", **({"tenant_key": his} if his else {})},
                              "mentions": [{"id": BOT, "id_type": "open_id", "key": "@_user_1", **({"tenant_key": mine} if mine else {})}]})

    def test_colleague_at_odo_is_taken_without_quote(self):
        """同事没引用、直接 @Odo，也要接"""
        self.at_odo("om_s", LIN, "t_us")
        self.assertEqual(self.kinds(), [("om_s", "mention_odo")])

    def test_carrier_people_at_odo_not_taken(self):
        self.at_odo("om_h", HUANG, "t_carrier")
        self.assertEqual(self.kinds(), [])

    def test_no_tenant_in_message_falls_back_to_directory(self):
        store.upsert_user(LIN, "小禾", source="contact")
        store.upsert_user(HUANG, "阿宁", source="member")
        self.at_odo("om_s", LIN, None)
        self.at_odo("om_h", HUANG, None)
        self.assertEqual(self.kinds(), [("om_s", "mention_odo")])

    def test_unknown_sender_not_taken(self):
        self.at_odo("om_u", "ou_nobody", None)
        self.assertEqual(self.kinds(), [])

    def test_other_bots_need_from_app(self):
        put("om_z", "KD400705381061 地址错误", NOW - 300, sender="app", sid="cli_other")
        self.assertEqual(self.kinds(), [], "没登记的机器人不认")

    def test_people_never_trigger_bot_rule(self):
        put("om_h", "KD400705381061 街道对应城市邮编与原信息不匹配", NOW - 600, sid=HUANG)
        put("om_l", "KD400710277206 可以重派吗？", NOW - 500, sid=LIN)
        self.assertEqual(self.kinds(), [], "只认登记的通知机器人")

    def test_only_owner_mention_counts_in_external_group(self):
        put("om_m", "@_user_1 这票怎么办", NOW - 300, sid=HUANG, mentions=[BOT])
        self.assertEqual(self.kinds(), [])

    def test_without_app_id_falls_back_to_all_apps(self):
        store.set_meta("bot", {"open_id": BOT})
        self.assertEqual(store.odo_sql("m."), "m.sender_type='app'")


if __name__ == "__main__":
    unittest.main()
