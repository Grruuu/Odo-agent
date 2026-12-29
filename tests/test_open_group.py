"""不用 @ 的群。

防的是：别的智能体话里叫了 Odo、@ 的却是别人，Odo 没接；同事也得一遍遍 @。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexreply, grouppending, groups, pending, store  # noqa: E402
from test_other_agents import BOT, TANG, G, PICO, NOW, ODO_APP, OWNER, VERA, OtherAgentsTest as Base, claimed, put  # noqa: E402

SINCE = "2026-12-25 10:00"


class OpenGroupTest(unittest.TestCase):
    tearDown, new = Base.tearDown, Base.new

    def setUp(self):
        Base.setUp(self)
        self.data[G]["open"] = {"since": SINCE}

    def prompt(self, now=NOW):
        return codexreply.build_group_prompt(grouppending.group_pending(now=now)[0])

    def test_colleague_without_any_mention_is_seen(self):
        put("om_1", "后台里面可以增加一个项目看板吗？", NOW - 300)
        self.assertEqual(self.new(), [("om_1", "open_talk")])
        p = self.prompt()
        self.assertIn("没 @ 任何人（这个群不用 @ 也给你看，不一定是跟你说的）（om_1", p)
        self.assertIn(codexreply.OPEN_NUDGE, p)

    def test_talking_to_someone_else_is_not_seen(self):
        put("om_pico", "@_user_1 Odo 接了这件事", NOW - 400, mentions=[PICO])
        put("om_both", "@_user_1 哈哈哈哈", NOW - 390, mentions=[VERA])
        put("om_boss", "这个我晚点看", NOW - 380, sid=OWNER)
        put("om_emo", "哈哈哈哈", NOW - 370)
        self.assertEqual(self.new(), [])
        put("om_at", "@_user_1 @_user_2 你俩对一下", NOW - 300, mentions=[PICO, BOT])
        self.assertEqual(self.new(), [("om_at", "mention_odo")], "一起 @ 到 Odo 的照旧接")

    def test_closed_groups_stay_as_before(self):
        del self.data[G]["open"]
        put("om_1", "后台能不能加个看板？", NOW - 300)
        put("om_2", "Odo，老周想问下看板", NOW - 290, sender="bot", sid=PICO)
        self.assertEqual(self.new(), [])

    def test_only_messages_after_opening(self):
        self.data[G]["open"] = {"since": "2026-12-25 14:56"}   # NOW 是 15:00
        put("om_old", "看板的事谁接", NOW - 300)
        put("om_old_bot", "Odo，看板的事", NOW - 290, sender="bot", sid=PICO)
        put("om_new", "看板先放首页", NOW - 200)
        self.assertEqual(self.new(), [("om_new", "open_talk")])

    def test_only_for_groups_anyone_can_call(self):
        put("om_1", "看板的事谁接", NOW - 300)
        put("om_2", "Odo，看板的事", NOW - 290, sender="bot", sid=PICO)
        for who in ("staff", "owner"):
            self.data[G]["mention"] = who
            self.assertEqual(self.new(), [], who)
        self.data[G].update(mention="anyone", speak="confirm")
        self.assertEqual(self.new(), [], "默认不说话的群以那边的规矩为准")

    def test_agent_naming_odo_is_taken_even_if_it_mentions_someone_else(self):
        put("om_d", "@_user_1 你跟进", NOW - 400, mentions=[PICO])
        put("om_n", "@_user_1 Odo，老周想问下，能不能加个看板？", NOW - 300, sender="bot", sid=PICO, mentions=[TANG])
        put("om_n2", "这件事该联系哪位同事？", NOW - 299, sender="bot", sid=PICO)
        put("om_other", "odometer 的数我核过了", NOW - 298, sender="bot", sid=VERA)
        self.assertEqual(self.new(), [("om_n", "bot_named")])
        p = self.prompt()
        self.assertIn("是别的智能体，话里叫了 Odo（没 @）（om_n", p)
        self.assertIn("这是第 1 次。", p)
        self.assertIn("这件事该联系哪位同事？", p, "它接着说的在上下文里")
        self.assertNotIn(codexreply.OPEN_NUDGE, p)

    def test_odo_itself_is_never_an_agent_calling(self):
        put("om_o", "Pico 直接在群里 @Odo 就好", NOW - 300, sender="app", sid=ODO_APP)
        self.assertEqual(self.new(), [])

    def test_naming_and_mentioning_share_the_three_rounds(self):
        put("om_d", "@_user_1 你跟 odo 对一下", NOW - 4000, mentions=[PICO])
        for i, (text, at, kind) in enumerate([("Odo 再看下", (), "bot_named"), ("@_user_1 再看下", [BOT], "bot_mention"), ("odo 这个呢", (), "bot_named")]):
            t = NOW - 3600 + i * 600
            put(f"om_{i}", text, t, sender="bot", sid=PICO if i % 2 else VERA, mentions=at)
            self.assertEqual(self.new(t + 120), [(f"om_{i}", kind)])
            claimed(f"om_{i}", t + 120)
        put("om_3", "Odo 还有一点", NOW - 1500, sender="bot", sid=PICO)
        self.assertEqual(self.new(NOW - 1300), [], "第 4 次不接")
        put("om_d2", "@_user_1 接着对", NOW - 1000, mentions=[PICO])
        put("om_4", "Odo 那这个呢", NOW - 600, sender="bot", sid=PICO)
        self.assertEqual(self.new(NOW - 400), [("om_4", "bot_named")], "同事说过话，重新算")

    def test_lunch_waits_until_work_resumes(self):
        from odo import workhours
        day = NOW - 15 * 3600   # NOW 是当天 15:00
        t = day + workhours.LUNCH_START[0] * 3600 + workhours.LUNCH_START[1] * 60 + 600   # 午休开始后 10 分钟
        put("om_1", "看板的事谁接", t)
        due = grouppending.group_pending(now=t + 120)[0]["due_ms"] / 1000
        self.assertGreaterEqual(due, day + workhours.LUNCH_END[0] * 3600 + workhours.LUNCH_END[1] * 60, "留到午休结束后")

    def test_unclaimed_chatter_does_not_alert_the_owner(self):
        def alerts():
            sent = []
            with mock.patch.object(pending, "overdue_minutes", return_value=10):
                for t in (NOW, NOW + 1200):
                    pending.check_overdue(now=t, notify=sent.append)
            return sent
        put("om_1", "周末去哪玩", NOW - 3000)
        self.assertEqual(alerts(), [])
        put("om_2", "@_user_1 看板好了嘛", NOW - 2900, mentions=[BOT])
        self.assertEqual(len(alerts()), 1, "真 @ 了 Odo 没人接的照旧报")


if __name__ == "__main__":
    unittest.main()
