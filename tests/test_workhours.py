"""workhours.py：下班后来的私聊留到早上回，急的照回（主人 11-24）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import unittest

from odo import workhours as w  # noqa: E402

BJ = w.BJ


def ms(*a):
    return int(datetime.datetime(*a, tzinfo=BJ).timestamp() * 1000)


class WorkHoursTest(unittest.TestCase):
    # 2026-11-25 周三，11-27 周五，11-28 周六，11-30 周一
    def test_work_hours_message_waits_a_bit(self):
        due, why = w.reply_due(ms(2026, 11, 25, 10, 0), "om_a", ["在吗"])
        self.assertEqual(why, "now")
        self.assertTrue(20_000 <= due - ms(2026, 11, 25, 10, 0) <= 75_000)

    def test_night_message_waits_till_morning(self):
        due, why = w.reply_due(ms(2026, 11, 25, 23, 10), "om_b", ["明天帮我查下这单"])
        self.assertEqual(why, "morning")
        self.assertTrue(ms(2026, 11, 26, 9, 0) <= due < ms(2026, 11, 26, 9, 30))
        self.assertEqual(due, w.reply_due(ms(2026, 11, 25, 23, 10), "om_b", ["x"])[0], "同一条固定")

    def test_early_morning_same_day(self):
        due, _ = w.reply_due(ms(2026, 11, 26, 7, 0), "om_c", ["早"])
        self.assertTrue(ms(2026, 11, 26, 9, 0) <= due < ms(2026, 11, 26, 9, 30))

    def test_weekend_waits_till_monday(self):
        due, why = w.reply_due(ms(2026, 11, 27, 20, 30), "om_d", ["下周看"])
        self.assertEqual(why, "morning")
        self.assertTrue(ms(2026, 11, 30, 9, 0) <= due < ms(2026, 11, 30, 9, 30))

    def test_urgent_and_talking_reply_now(self):
        t = ms(2026, 11, 25, 22, 0)
        self.assertEqual(w.reply_due(t, "om_e", ["这单很急，客户明天要拍"])[1], "urgent")
        self.assertEqual(w.reply_due(t, "om_e", ["ASAP please"])[1], "urgent")
        self.assertEqual(w.reply_due(t, "om_f", ["好的那就这样"], last_odo_ms=t - 10 * 60_000)[1], "talking")
        self.assertEqual(w.reply_due(t, "om_f", ["好的"], last_odo_ms=t - 3 * 3600_000)[1], "morning")
        self.assertEqual(w.reply_due(t, "om_g", ["x"], immediate=True), (t, "immediate"))

    def test_last_off_start(self):
        now = datetime.datetime(2026, 11, 30, 9, 5, tzinfo=BJ)  # 周一早上 → 上周五 20:00
        self.assertEqual(w.last_off_start(now), datetime.datetime(2026, 11, 27, 20, 0, tzinfo=BJ))
        now = datetime.datetime(2026, 11, 25, 20, 30, tzinfo=BJ)
        self.assertEqual(w.last_off_start(now), datetime.datetime(2026, 11, 25, 20, 0, tzinfo=BJ))



class HolidayLunchTest(unittest.TestCase):
    """主人 11-25：节假日照常上班、午饭时间照常秒回，都不像人"""
    def test_holidays_and_makeup_days(self):
        self.assertFalse(w.is_workday(datetime.date(2027, 2, 8)))     # 春节，周一
        self.assertTrue(w.is_workday(datetime.date(2027, 2, 14)))     # 调休上班，周日
        self.assertFalse(w.is_workday(datetime.date(2027, 1, 1)))     # 元旦，周五
        self.assertEqual(w.day_kind(datetime.date(2027, 5, 8)), "调休上班")

    def test_spring_festival_waits_till_makeup_sunday(self):
        due, why = w.reply_due(ms(2027, 2, 4, 20, 30), "om_cny")     # 除夕前一天晚上
        self.assertEqual(why, "morning")
        d = datetime.datetime.fromtimestamp(due / 1000, BJ)
        self.assertEqual((d.date(), d.hour), (datetime.date(2027, 2, 14), 9))

    def test_last_off_start_skips_holiday(self):
        now = datetime.datetime(2027, 1, 4, 9, 5, tzinfo=BJ)  # 元旦后周一 → 上一个工作日是 2026-12-31
        self.assertEqual(w.last_off_start(now), datetime.datetime(2026, 12, 31, 20, 0, tzinfo=BJ))

    def test_lunch_waits_till_1230(self):
        # 主人 12-01：前台说了「12 点半回来就弄」，就留到 12:30 后（12-02 从 13:30 提前）（再晚 0–10 分钟）
        t = ms(2026, 11, 26, 12, 15)
        due, why = w.reply_due(t, "om_lunch")
        self.assertEqual(why, "lunch")
        self.assertTrue(ms(2026, 11, 26, 12, 30) <= due < ms(2026, 11, 26, 12, 40))
        self.assertEqual(w.reply_due(t, "om_lunch", ["急，马上要"])[1], "now")
        self.assertEqual(w.reply_due(t, "om_lunch", (), last_odo_ms=t - 60_000)[1], "talking")   # 正聊着
        self.assertEqual(w.reply_due(ms(2026, 11, 26, 12, 40), "om_after")[1], "now")



class NightReadBusyTest(unittest.TestCase):
    """主人 11-25：凌晨急事秒回、读消息不花时间、一整天从不忙，都不像人"""
    def test_urgent_at_3am_waits_till_730(self):
        due, why = w.reply_due(ms(2026, 11, 26, 3, 0), "om_n", ["急！马上要"])
        self.assertEqual(why, "night")
        d = datetime.datetime.fromtimestamp(due / 1000, BJ)
        self.assertEqual(d.date(), datetime.date(2026, 11, 26))
        self.assertTrue(datetime.time(7, 30) <= d.time() < datetime.time(8, 0))
        self.assertEqual(w.reply_due(ms(2026, 11, 26, 21, 0), "om_n", ["急"])[1], "urgent")   # 晚上九点的急事照回

    def test_no_talking_after_23(self):
        t = ms(2026, 11, 26, 23, 20)
        self.assertEqual(w.reply_due(t, "om_t", (), last_odo_ms=t - 60_000)[1], "morning")
        t = ms(2026, 11, 26, 20, 20)
        self.assertEqual(w.reply_due(t, "om_t", (), last_odo_ms=t - 60_000)[1], "talking")

    def test_talking_and_urgent_wait_20s(self):
        """说完只等 20 秒，不加读图读文件的时间：正聊着的、急的、下班提示后他要办的（主人 12-21），新话题也一样（主人 12-22）"""
        t = ms(2026, 11, 26, 10, 0)
        for kw in ({"last_odo_ms": t - 60_000}, {"texts": ["急，马上要"]}, {"wants_now": True}, {}, {"texts": ["不急，帮我看下"]}):
            self.assertEqual(w.reply_due(t, "om_q", **kw)[0] - t, 20_000, kw)
        night = ms(2026, 11, 26, 21, 0)
        self.assertEqual(w.reply_due(night, "om_q", ["急"])[0] - night, 20_000)
        self.assertEqual(w.reply_due(night, "om_q", last_odo_ms=night - 60_000)[0] - night, 20_000)

    def test_busy_blocks(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"ODO_BUSY": "1"}):
            days = [datetime.date(2026, 11, 23) + datetime.timedelta(days=i) for i in range(30)]
            blocks = {d: w.busy_blocks(d) for d in days}
            self.assertEqual(blocks[datetime.date(2026, 11, 28)], [])        # 周六
            work = [b for d, b in blocks.items() if w.is_workday(d)]
            self.assertTrue(all(1 <= len(b) <= 2 for b in work))
            self.assertTrue(any(len(b) == 2 for b in work) and any(len(b) == 1 for b in work))
            for b in work:
                for s, e in b:
                    self.assertTrue(900 <= (e - s).total_seconds() <= 1800)
                    self.assertFalse(w.in_lunch(s) or w.in_lunch(e - datetime.timedelta(seconds=1)))
                    self.assertTrue(e.time() <= datetime.time(18, 0))
            d = next(d for d in days if blocks[d])
            s, e = blocks[d][0]
            inside = int((s + datetime.timedelta(minutes=5)).timestamp() * 1000)
            due, why = w.reply_due(inside, "om_b")
            self.assertEqual(why, "busy")
            self.assertGreaterEqual(due, int(e.timestamp() * 1000))
            self.assertEqual(w.reply_due(inside, "om_b", ["急"])[1], "now")


if __name__ == "__main__":
    unittest.main()


class OffHoursReplyTest(unittest.TestCase):
    """主人 12-01：下班 / 午休提示后他说要、说急，当场办；说不急照旧到点"""

    def test_not_urgent_is_not_urgent(self):
        self.assertFalse(w.is_urgent(["不急，明天弄就行"]))
        self.assertFalse(w.is_urgent(["不着急"]))
        self.assertTrue(w.is_urgent(["有点急"]))
        self.assertTrue(w.says_not_urgent(["不急的，等你上班再弄"]))
        self.assertTrue(w.says_not_urgent(["那明天再说吧"]))
        self.assertFalse(w.says_not_urgent(["要的，帮我弄下"]))
        self.assertTrue(w.says_not_urgent(["好的～"]))
        self.assertFalse(w.says_not_urgent(["好的", "麻烦现在弄下"]))

    def test_wants_now_is_overtime(self):
        t = ms(2026, 12, 1, 20, 40)
        self.assertEqual(w.reply_due(t, "om_x", ["帮我弄下"], wants_now=True)[1], "overtime")
        self.assertEqual(w.reply_due(ms(2026, 12, 1, 12, 20), "om_x", ["好 帮我弄"], wants_now=True)[1], "overtime")
        self.assertEqual(w.reply_due(ms(2026, 12, 1, 23, 40), "om_x", ["帮我弄下"], wants_now=True)[1], "morning", "深夜照样留到上班")

