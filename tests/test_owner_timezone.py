"""主人不在北京时间（owner.timezone）：提示里带上他那边现在几点、差几小时；没填、填错、同一时区都不加。

    python3 -m unittest tests.test_owner_timezone -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import unittest
from unittest import mock

from odo import botconfig, codexreply  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


class OwnerTimezoneTest(unittest.TestCase):
    def lines(self, tz, now):
        with mock.patch.object(botconfig, "OWNER_TZ", tz):
            return "\n".join(codexreply.owner_time_lines(now))

    def test_shows_local_time_and_gap(self):
        t = self.lines("America/Los_Angeles", datetime.datetime(2026, 1, 15, 9, 0, tzinfo=BJ))
        self.assertIn("01-14 17:00", t)
        self.assertIn("北京时间 01-15 09:00", t)
        self.assertIn("晚 16 小时", t)
        self.assertIn("晚 15 小时", self.lines("America/Los_Angeles", datetime.datetime(2026, 7, 15, 9, 0, tzinfo=BJ)), "夏令时跟着变")
        self.assertIn("早 1 小时", self.lines("Asia/Tokyo", datetime.datetime(2026, 1, 15, 9, 0, tzinfo=BJ)))
        self.assertIn("晚 2.5 小时", self.lines("Asia/Kolkata", datetime.datetime(2026, 1, 15, 9, 0, tzinfo=BJ)))

    def test_nothing_when_beijing_empty_or_wrong(self):
        now = datetime.datetime(2026, 1, 15, 9, 0, tzinfo=BJ)
        for tz in ("", "Asia/Shanghai", "洛杉矶"):
            self.assertEqual(self.lines(tz, now), "", tz)

    def test_only_owner_prompt_has_it(self):   # 主人的消息走 build_owner_prompt，别人走 build_person_prompt
        item = {"name": "甲", "chat_id": "oc_1", "waiting_sec": 5, "last_message_id": "om_1", "new": [], "recent": []}
        with mock.patch.object(botconfig, "OWNER_TZ", "America/Los_Angeles"), \
                mock.patch.object(codexreply, "hint_lines", return_value=[]), mock.patch.object(codexreply, "_history_lines", return_value=[]), \
                mock.patch.object(codexreply, "background_lines", return_value=[]), mock.patch.object(codexreply, "image_lines", return_value=[]):
            for resumed in (True, False):
                self.assertIn("America/Los_Angeles", codexreply.build_owner_prompt(dict(item, open_id="ou_owner"), resumed=resumed))
            self.assertNotIn("America/Los_Angeles", codexreply.build_person_prompt(dict(item, open_id="ou_other"), resumed=True))


if __name__ == "__main__":
    unittest.main()
