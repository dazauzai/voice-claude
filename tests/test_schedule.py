"""定时任务's timetable (schedule.py): how a time is said, when it is due, what is made up for, and its file."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from voiceclaude import files, schedule  # noqa: E402
from voiceclaude.schedule import DAY, HOUR, Task, Timetable  # noqa: E402

SHANGHAI = timezone(timedelta(hours=8))


class Berlin(tzinfo):
    """Its clocks are changed on the last Sundays of March and October. (Of our own: Windows has no zoneinfo without a package.)"""
    WINTER, SUMMER = timedelta(hours=1), timedelta(hours=2)

    @staticmethod
    def changed(year: int, month: int, hour: int) -> datetime:
        last = date(year, month, 31)
        return datetime.combine(last - timedelta(days=(last.weekday() + 1) % 7), time(hour))

    def utcoffset(self, dt):
        t, start, end, hour = dt.replace(tzinfo=None, fold=0), self.changed(dt.year, 3, 2), self.changed(dt.year, 10, 2), timedelta(hours=1)
        if start <= t < start + hour:  # there is no such hour
            return self.SUMMER if dt.fold else self.WINTER
        if end <= t < end + hour:  # it comes twice
            return self.WINTER if dt.fold else self.SUMMER
        return self.SUMMER if start < t < end else self.WINTER

    def dst(self, dt):
        return self.utcoffset(dt) - self.WINTER

    def fromutc(self, dt):
        t, start, end = dt.replace(tzinfo=None), self.changed(dt.year, 3, 1), self.changed(dt.year, 10, 1)
        return (t + (self.SUMMER if start <= t < end else self.WINTER)).replace(tzinfo=self, fold=int(end <= t < end + timedelta(hours=1)))


BERLIN = Berlin()


def at(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=schedule.ZONE).timestamp()


def said(t: float | None) -> str:
    return "" if t is None else datetime.fromtimestamp(t, schedule.ZONE).strftime("%Y-%m-%d %H:%M")


class InZone(unittest.TestCase):
    ZONE = SHANGHAI

    def setUp(self):
        zone = mock.patch.object(schedule, "ZONE", self.ZONE)
        zone.start()
        self.addCleanup(zone.stop)


class SaidTests(InZone):
    NOW = "2027-03-03 10:00"  # a Wednesday

    def parse(self, day="", time="09:00", minutes=0, now=NOW):
        return schedule.parse(day, time, minutes, at(now))

    def test_days_that_come_again(self):
        week = {"每天": range(7), "每日": range(7), "天天": range(7), "工作日": range(5), "每个工作日": range(5), "上班日": range(5),
                "每周末": (5, 6), "每个周末": (5, 6), "每周五": [4], "每星期五": [4], "每个星期五": [4], "每礼拜天": [6], "每周日": [6], "每周天": [6],
                "每周一三五": [0, 2, 4], "每周一、三、五": [0, 2, 4], "每周二和周四": [1, 3], "每周二跟四": [1, 3], "每周一到周五": range(5), "每周一到五": range(5),
                "每周三至周六": [2, 3, 4, 5], "周一到周五": range(5), "周一至五": range(5), "每逢周一": [0], "每天早上": range(7), "每早": range(7),
                "每周1、3、5": [0, 2, 4], "每周7": [6]}
        for day, want in week.items():
            with self.subTest(day):
                self.assertEqual(self.parse(day), {"week": list(want), "times": ["09:00"]})
        for day, want in {"每月1号": [1], "每个月1日": [1], "每月十五号": [15], "每月1号和15号": [1, 15], "每月1、15号": [1, 15], "每月最后一天": [31],
                          "每月月底": [31], "每月底": [31], "每月二十八号": [28], "每月1号和最后一天": [1, 31], "每月五号、二十号": [5, 20]}.items():
            with self.subTest(day):
                self.assertEqual(self.parse(day), {"month": want, "times": ["09:00"]})

    def test_one_day(self):
        for (day, time), want in {("", "15:00"): "2027-03-03", ("", "09:00"): "2027-03-04", ("今天", "15:00"): "2027-03-03", ("今晚", "20:00"): "2027-03-03",
                                  ("明天", "09:00"): "2027-03-04", ("明天下午", "15:00"): "2027-03-04", ("明早", "08:00"): "2027-03-04", ("后天", "09:00"): "2027-03-05",
                                  ("大后天", "09:00"): "2027-03-06", ("周五", "09:00"): "2027-03-05", ("星期五", "09:00"): "2027-03-05", ("本周五", "09:00"): "2027-03-05",
                                  ("这周五", "09:00"): "2027-03-05", ("周三", "15:00"): "2027-03-03", ("周三", "09:00"): "2027-03-10", ("周一", "09:00"): "2027-03-08",
                                  ("下周三", "09:00"): "2027-03-10", ("下周一", "09:00"): "2027-03-08", ("下个星期天", "09:00"): "2027-03-14", ("周日", "09:00"): "2027-03-07",
                                  ("12月31日", "09:00"): "2027-12-31", ("十二月三十一号", "09:00"): "2027-12-31", ("3月1日", "09:00"): "2028-03-01",
                                  ("2027-12-31", "09:00"): "2027-12-31", ("2027年12月31日", "09:00"): "2027-12-31", ("28号", "09:00"): "2027-03-28",
                                  ("1号", "09:00"): "2027-04-01", ("下月5号", "09:00"): "2027-04-05", ("下个月5号", "09:00"): "2027-04-05",
                                  ("三天后", "09:00"): "2027-03-06", ("2天之后", "09:00"): "2027-03-05", ("十天以后", "09:00"): "2027-03-13", ("两周后", "09:00"): "2027-03-17",
                                  ("一个星期后", "09:00"): "2027-03-10", ("下下周一", "09:00"): "2027-03-15", ("明年1月1日", "09:00"): "2028-01-01", ("今年十月一号", "09:00"): "2027-10-01",
                                  ("2027/12/31", "09:00"): "2027-12-31", ("明天清晨", "06:00"): "2027-03-04", ("明天凌晨", "00:30"): "2027-03-04",
                                  ("今晚", "23:59"): "2027-03-03"}.items():
            with self.subTest(day=day, time=time):
                self.assertEqual(self.parse(day, time), {"date": want, "times": [time]})

    def test_minutes_from_now(self):
        when = self.parse("", "", 30)
        self.assertEqual((said(schedule.upcoming(when, at(self.NOW))), schedule.words(when, at(self.NOW))), ("2027-03-03 10:30", "今天上午10点半"))

    def test_several_times_a_day(self):
        self.assertEqual(self.parse("每天", "18:00, 9:00")["times"], ["09:00", "18:00"])
        self.assertEqual(self.parse("工作日", "9：30、14:00")["times"], ["09:30", "14:00"])
        self.assertEqual(self.parse("每天", "09:00:00")["times"], ["09:00"])
        for day, time, week in (("每周五的下午", "16:00", [4]), ("工作日晚上", "21:30", range(5)), ("每天晚上", "00:30", range(7))):
            self.assertEqual(self.parse(day, time), {"week": list(week), "times": [time]})

    def test_what_cannot_be_done_is_said(self):
        for (day, time, minutes), words in {("每天", "", 0): "缺几点", ("每天", "25:00", 0): "24 小时制", ("每天", "下午三点", 0): "24 小时制", ("每天", "3pm", 0): "24 小时制",
                                            ("明天", "", 0): "缺几点", ("今天", "09:00", 0): "已经过了", ("本周一", "09:00", 0): "已经过了", ("2026-12-31", "09:00", 0): "已经过了",
                                            ("明天", "09:00,18:00", 0): "只能有一个时间", ("明晚", "09:00", 0): "晚上九点写 21:00", ("每周五下午", "04:00", 0): "对不上", ("明早", "20:00", 0): "早上九点写 09:00",
                                            ("明晚", "00:30", 0): "算第二天", ("今晚", "24:00", 0): "写 00:00", ("每天", "24:00", 0): "每天的不用改", ("周六晚上", "00:00", 0): "算第二天", ("每周六晚上", "01:00", 0): "算第二天",
                                            ("每周五天", "09:00", 0): "只能是", ("每月二三号", "09:00", 0): "只能是", ("每月一三号", "09:00", 0): "只能是", ("2月30日", "09:00", 0): "没有「2月30日」", ("31号", "09:00", 0): "",
                                            ("每隔三天", "09:00", 0): "只能是", ("每两周", "09:00", 0): "只能是", ("隔天", "09:00", 0): "只能是", ("月底前", "09:00", 0): "只能是",
                                            ("周末", "09:00", 0): "周六还是周日", ("这个周末", "09:00", 0): "周六还是周日", ("下周末", "09:00", 0): "周六还是周日",
                                            ("每月32号", "09:00", 0): "只能是", ("每周八", "09:00", 0): "只能是", ("每周", "09:00", 0): "只能是", ("每月", "09:00", 0): "只能是",
                                            ("明天", "09:00", 30): "只能给一种", ("", "", 20000): "1 到 10080", ("", "", -5): "1 到 10080"}.items():
            with self.subTest(day=day, time=time, minutes=minutes):
                if not words:
                    self.parse(day, time, minutes)  # (31 March there is)
                    continue
                with self.assertRaises(ValueError) as e:
                    self.parse(day, time, minutes)
                self.assertIn(words, str(e.exception))
        with self.assertRaisesRegex(ValueError, "没有「31号」"):
            self.parse("31号", now="2027-04-03 10:00")

    def test_said_after_midnight(self):
        for day, time in (("明天", "08:00"), ("明早", "08:00"), ("今晚", "00:30"), ("今天晚上", "01:00")):  # the day that has begun, or the next?
            with self.subTest(day), self.assertRaisesRegex(ValueError, "现在是 2027-03-04 00:10 周四.*day 写成日期"):
                self.parse(day, time, now="2027-03-04 00:10")
        self.assertEqual(self.parse("2027-03-04", "00:30", now="2027-03-04 00:10"), {"date": "2027-03-04", "times": ["00:30"]})
        self.assertEqual(self.parse("今晚", "20:00", now="2027-03-04 00:10")["date"], "2027-03-04")

    def test_tomorrow_said_after_midnight(self):
        for day in ("明天", "明早", "后天"):
            with self.subTest(day), self.assertRaisesRegex(ValueError, "2027-03-04 01:30 周四，过了半夜说的"):
                self.parse(day, now="2027-03-04 01:30")
        self.assertEqual([self.parse(day, now="2027-03-04 01:30")["date"] for day in ("今天", "", "3月5日", "周五")],
                         ["2027-03-04", "2027-03-04", "2027-03-05", "2027-03-05"])
        self.assertEqual(self.parse("明天", now="2027-03-04 05:00")["date"], "2027-03-05")

    def test_a_clock_years_behind_is_not_trusted(self):
        with self.assertRaisesRegex(ValueError, "电脑的时间不对（现在是 2009-01-01"):
            self.parse("明天", now="2009-01-01 00:05")

    def test_the_words_come_back_as_the_same_rule(self):
        for day in ("每天", "工作日", "每周末", "每周五", "每周一三五", "每月1号", "每月1号和15号", "每月最后一天", "每月1号和最后一天"):
            with self.subTest(day):
                when = self.parse(day)
                self.assertEqual(self.parse(schedule.days(when)), when)
        when = self.parse("12月31日")
        self.assertEqual(self.parse(schedule.days(when)), when)

    def test_as_it_is_said(self):
        now = at(self.NOW)
        self.assertEqual([schedule.clock(t) for t in ("00:00", "05:30", "08:05", "09:00", "12:00", "15:00", "18:00", "23:59")],
                         ["凌晨0点", "凌晨5点半", "早上8点5分", "上午9点", "中午12点", "下午3点", "晚上6点", "晚上11点59分"])
        self.assertEqual([schedule.moment(at(t), now) for t in ("2027-03-02 09:00", "2027-03-03 15:00", "2027-03-04 09:00", "2027-03-05 09:00", "2027-12-31 09:00",
                                                                "2028-03-01 09:00", "2026-12-31 09:00")],
                         ["昨天上午9点", "今天下午3点", "明天（3月4日 周四）上午9点", "后天（3月5日 周五）上午9点", "12月31日（周五）上午9点", "2028年3月1日（周三）上午9点",
                          "12月31日（周四）上午9点"])
        self.assertEqual(schedule.words(self.parse("每周一三五", "09:00,18:00"), now), "每周一、三、五上午9点、晚上6点")
        self.assertEqual(schedule.stamp(now), "2027-03-03 10:00 周三")


class DueTests(InZone):
    def test_the_last_day_of_a_short_month(self):
        when = {"month": [31], "times": ["09:00"]}
        t, days = at("2027-01-31 08:00"), []
        for _ in range(5):
            t = schedule.upcoming(when, t)
            days.append(said(t)[:10])
        self.assertEqual(days, ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30", "2027-05-31"])
        self.assertEqual(said(schedule.upcoming({"month": [29], "times": ["09:00"]}, at("2028-02-01 00:00")))[:10], "2028-02-29")
        # 30 and the last day: in February one and the same, in the others two
        both = {"month": [30, 31], "times": ["09:00"]}
        self.assertEqual([said(schedule.upcoming(both, at(x)))[:10] for x in ("2027-02-01 00:00", "2027-03-01 00:00", "2027-03-30 12:00")],
                         ["2027-02-28", "2027-03-30", "2027-03-31"])

    def test_however_many_were_missed_one_is_made_up_for(self):
        when = {"week": list(range(7)), "times": ["09:00", "18:00"]}
        self.assertEqual(said(schedule.latest(when, at("2027-03-01 08:00"), at("2027-03-05 08:00"))), "2027-03-04 18:00")
        self.assertIsNone(schedule.latest(when, at("2027-03-04 18:00"), at("2027-03-05 08:00")))

    def test_news_of_yesterday_are_no_use_and_a_weekly_report_still_is(self):
        daily, weekly, once = {"week": list(range(7)), "times": ["09:00"]}, {"week": [4], "times": ["17:00"]}, {"date": "2027-03-05", "times": ["23:30"]}
        self.assertEqual(said(schedule.of_use_until(daily, at("2027-03-05 09:00"))), "2027-03-06 00:00")
        self.assertEqual(said(schedule.of_use_until(daily, at("2027-03-05 23:30"))), "2027-03-06 01:30")
        self.assertEqual(said(schedule.of_use_until(weekly, at("2027-03-05 17:00"))), "2027-03-08 17:00")
        self.assertEqual(said(schedule.of_use_until(once, at("2027-03-05 23:30"))), "2027-03-08 23:30")


class ChangedClocksTests(InZone):
    """9 o'clock stays 9 o'clock where the clocks are changed, and in another country."""
    ZONE = BERLIN

    def test_nine_stays_nine(self):
        when, t, days = {"week": list(range(7)), "times": ["09:00"]}, at("2027-03-26 12:00"), []
        for _ in range(4):
            t = schedule.upcoming(when, t)
            days.append(said(t))
        self.assertEqual(days, ["2027-03-27 09:00", "2027-03-28 09:00", "2027-03-29 09:00", "2027-03-30 09:00"])

    def test_an_hour_that_does_not_exist_or_comes_twice(self):
        when = {"week": list(range(7)), "times": ["02:30"]}
        spring, autumn = [], []
        for start, days in (("2027-03-27 12:00", spring), ("2027-10-30 12:00", autumn)):
            t = at(start)
            for _ in range(2):
                t = schedule.upcoming(when, t)
                days.append(said(t)[:10])
        self.assertEqual((spring, autumn), (["2027-03-28", "2027-03-29"], ["2027-10-31", "2027-11-01"]))  # once a day either way

    def test_taken_to_another_country(self):
        when, now = {"week": list(range(7)), "times": ["09:00"]}, at("2027-06-01 12:00")
        with mock.patch.object(schedule, "ZONE", SHANGHAI):
            self.assertEqual(said(schedule.upcoming(when, now)), "2027-06-02 09:00")


class TimetableTests(InZone):
    def setUp(self):
        super().setUp()
        d = tempfile.TemporaryDirectory(prefix="vct-")
        self.addCleanup(d.cleanup)
        self.file = Path(d.name) / "tasks.json"
        self.table = Timetable(self.file)

    def add(self, when, made="2027-03-01 08:00", id="1", **more):
        t = self.table.tasks[id] = Task(id, more.pop("title", "报表"), "看一下", when, at(made), at(made), **more)
        return t

    def due(self, now, table=None):
        return [(t.id, said(d)) for t, d in (table or self.table).due(at(now))]

    DAILY = {"week": list(range(7)), "times": ["09:00"]}

    def test_due_once_and_again_the_next_day(self):
        t = self.add(self.DAILY)
        self.assertEqual(self.due("2027-03-01 08:59"), [])
        self.assertEqual(self.due("2027-03-01 09:00"), [("1", "2027-03-01 09:00")])
        self.assertEqual(self.due("2027-03-01 09:01"), [("1", "2027-03-01 09:00")])  # until it is dealt with
        t.seen = at("2027-03-01 09:00")
        self.assertEqual(self.due("2027-03-01 23:00"), [])
        self.assertEqual(self.due("2027-03-02 09:00"), [("1", "2027-03-02 09:00")])

    def test_one_that_is_off_and_one_set_after_its_hour(self):
        self.add(self.DAILY, on=False)
        self.add(self.DAILY, made="2027-03-01 09:30", id="2")
        self.assertEqual(self.due("2027-03-01 10:00"), [])

    def test_too_late_is_written_off(self):
        t = self.add(self.DAILY)
        t.waiting = "没有网络，连上就做"
        self.assertEqual(self.due("2027-03-03 08:00"), [])  # yesterday's
        self.assertEqual((said(t.last["due"]), t.last["how"], t.last["why"], t.on, t.waiting), ("2027-03-02 09:00", "missed", "没有网络，连上就做", True, ""))
        self.assertEqual(self.due("2027-03-03 09:00"), [("1", "2027-03-03 09:00")])  # and today's comes
        once = self.add({"date": "2027-03-02", "times": ["09:00"]}, id="2")
        self.assertEqual(self.due("2027-03-05 08:00")[-1], ("2", "2027-03-02 09:00"))
        self.due("2027-03-05 10:00")
        self.assertEqual((once.on, once.last["how"]), (False, "missed"))

    def test_a_reminder_is_told_however_late_it_is(self):
        self.add({"date": "2027-03-02", "times": ["15:00"]}, remind=True)
        self.add(self.DAILY, id="2", remind=True)
        self.assertEqual(self.due("2027-03-20 08:00"), [("1", "2027-03-02 15:00"), ("2", "2027-03-19 09:00")])

    def test_a_clock_years_behind_does_nothing_and_one_put_right_goes_on(self):
        t = self.add(self.DAILY)
        self.assertEqual(self.due("2009-01-01 12:00"), [])
        self.assertEqual((t.on, t.last), (True, {}))
        self.assertEqual(self.due("2027-03-01 09:00"), [("1", "2027-03-01 09:00")])

    def test_set_while_the_clock_was_ahead(self):
        t = self.add(self.DAILY, made="2031-05-01 12:00")
        soon = self.add({"at": at("2031-05-01 12:30"), "after": 30}, made="2031-05-01 12:00", id="2", remind=True)
        self.assertEqual(self.due("2027-03-01 08:00"), [])
        self.assertEqual((said(t.seen), said(soon.when["at"])), ("2027-03-01 08:00", "2027-03-01 08:30"))
        self.assertEqual(self.due("2027-03-01 09:00"), [("2", "2027-03-01 08:30"), ("1", "2027-03-01 09:00")])

    def test_the_next_one(self):
        t = self.add(self.DAILY)
        self.assertEqual(said(self.table.next(t, at("2027-03-01 08:00"))), "2027-03-01 09:00")
        t.seen = at("2027-03-01 09:00")  # done ahead of its time
        self.assertEqual(said(self.table.next(t, at("2027-03-01 08:30"))), "2027-03-02 09:00")
        self.add({"date": "2027-03-01", "times": ["10:00"]}, id="2")
        self.assertEqual(said(self.table.soonest(at("2027-03-01 09:30"))), "2027-03-01 10:00")
        t.on = False
        self.assertIsNone(self.table.next(t, at("2027-03-01 08:00")))

    def test_one_time_left_out(self):
        t = self.add(self.DAILY, skip=at("2027-03-01 09:00"))
        self.assertEqual(said(self.table.next(t, at("2027-03-01 08:00"))), "2027-03-02 09:00")
        self.assertEqual((self.due("2027-03-01 09:00"), self.due("2027-03-01 23:00")), ([], []))
        self.assertEqual(self.due("2027-03-02 09:00"), [("1", "2027-03-02 09:00")])

    def test_found_by_number_or_name(self):
        self.add(self.DAILY, title="销售表")
        self.add(self.DAILY, id="2", title="库存表")
        self.assertEqual([getattr(self.table.find(x), "id", None) for x in ("1", "库存表", "销售", "表", "", " 2 ")], ["1", "2", "1", None, None, "2"])
        self.add(self.DAILY, id="4", title="12点吃药")
        self.assertEqual([getattr(self.table.find(x), "id", None) for x in ("3", "12", "吃药", "12点吃药")], [None, None, "4", "4"])  # no number of its own
        self.add(self.DAILY, id="5", title="吃药")
        self.assertEqual([getattr(self.table.find(x), "id", None) for x in ("吃药", "药")], ["5", None])
        self.add(self.DAILY, id="6", title="吃药")
        self.assertEqual([getattr(self.table.find(x), "id", None) for x in ("吃药", "6")], [None, "6"])

    # ---------- the file ----------

    def test_kept_over_a_restart(self):
        t = self.add(self.DAILY, title="销售表", chat="chat-1", result={"due": at("2027-03-01 09:00"), "text": "三单"})
        self.table.last_id = 4
        self.assertTrue(self.table.save())
        again = Timetable(self.file)
        self.assertEqual((again.tasks["1"], again.last_id), (t, 4))

    def test_a_file_of_a_newer_version(self):
        self.add(self.DAILY)
        self.table.save()
        d = json.loads(self.file.read_text("utf-8"))
        d["tasks"][0]["colour"], d["later"] = "blue", 1
        for id, when in (("2", {"every": 3, "times": ["09:00"]}), ("3", {"week": [4], "times": ["09:00"], "weeks": 2})):
            d["tasks"].append({**d["tasks"][0], "id": id, "when": when})
        self.file.write_text(json.dumps(d), "utf-8")
        with self.assertLogs("voiceclaude.schedule"):
            table = Timetable(self.file)
        self.assertEqual((list(table.tasks), self.due("2027-03-05 09:00", table), said(table.soonest(at("2027-03-05 08:00")))),
                         (["1"], [("1", "2027-03-05 09:00")], "2027-03-05 09:00"))
        table.save()  # what this version cannot do is not lost for the newer one
        self.assertEqual(json.loads(self.file.read_text("utf-8"))["tasks"][1:], d["tasks"][1:])

    def test_a_damaged_file_is_put_aside(self):
        for text in ("{", "[]", '{"tasks": 3}', "null"):
            with self.subTest(text), self.assertLogs("voiceclaude.schedule"):
                self.file.write_text(text, "utf-8")
                table = Timetable(self.file)
                self.assertEqual((table.tasks, table.held, self.file.exists()), ({}, False, False))
                self.assertEqual(self.file.with_suffix(".broken").read_text("utf-8"), text)

    def test_one_damaged_task_does_not_stop_the_others(self):
        self.add(self.DAILY, title="天气")
        self.table.save()
        good = json.loads(self.file.read_text("utf-8"))["tasks"][0]
        for wrong in ({"when": {"week": [0], "times": ["9:00"]}}, {"when": {}}, {"when": None}, {"when": {"date": "2027-13-01", "times": ["09:00"]}}, {"seen": None}, {"made": "早上"},
                      {"last": None}, {"last": {"how": "ok"}}, {"unseen": True}, {"id": "x"}, {"id": "1"}, {"on": "no"}, {"when": {"at": "x", "after": 1}},
                      {"result": {"text": "三单"}}, {"when": {"week": [9], "times": ["09:00"]}}, "text"):
            with self.subTest(wrong), self.assertLogs("voiceclaude.schedule"):
                bad = {**good, "id": "2", **wrong} if isinstance(wrong, dict) else wrong
                self.file.write_text(json.dumps({"last_id": 2, "tasks": [good, bad]}), "utf-8")
                table = Timetable(self.file)
                self.assertEqual((list(table.tasks), table.others, table.last_id), (["1"], [bad], 2))
                self.assertEqual(self.due("2027-03-01 09:00", table), [("1", "2027-03-01 09:00")])
                self.assertTrue(table.save())
                self.assertEqual(json.loads(self.file.read_text("utf-8"))["tasks"], [good, bad])  # not lost

    def test_a_file_written_by_hand(self):
        self.add(self.DAILY, id="7")
        self.table.save()
        d = json.loads(self.file.read_text("utf-8"))
        self.file.write_text(json.dumps({"tasks": d["tasks"]}), "utf-8-sig")  # an old Notepad puts a mark before it
        table = Timetable(self.file)
        self.assertEqual((list(table.tasks), table.last_id), (["7"], 7))

    def test_a_file_that_cannot_be_read_now_is_not_written_over(self):
        self.add(self.DAILY)
        self.table.save()
        before = self.file.read_bytes()
        with mock.patch.object(files, "read_text", side_effect=PermissionError("in use")), self.assertLogs("voiceclaude.schedule"):
            table = Timetable(self.file)
        self.assertTrue(table.held)
        self.assertFalse(table.save())
        self.assertEqual((self.due("2027-03-01 09:00", table), self.file.read_bytes()), ([], before))
        table.load()
        self.assertEqual((table.held, list(table.tasks)), (False, ["1"]))

    def test_a_full_disk(self):
        self.add(self.DAILY)
        with mock.patch.object(files, "write_json", side_effect=OSError(28, "No space left on device")), self.assertLogs("voiceclaude.schedule"):
            self.assertFalse(self.table.save())
        self.assertEqual(self.due("2027-03-01 09:00"), [("1", "2027-03-01 09:00")])  # from memory


class ZoneTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_after_a_journey(self):
        """The computer is in another time zone now: what the program began with does not stay."""
        def back():
            os.environ.pop("TZ", None)
            schedule.ask_zone()
        self.addCleanup(back)
        os.environ["TZ"] = "AAA-3"
        schedule.ask_zone()
        self.assertEqual(schedule.parse("2027-03-04", "09:00", 0, at("2027-03-03 10:00")), {"date": "2027-03-04", "times": ["09:00"]})
        nine = schedule.upcoming({"date": "2027-03-04", "times": ["09:00"]}, 0.0)
        self.assertEqual(datetime.fromtimestamp(nine, timezone.utc).hour, 6)
        os.environ["TZ"] = "BBB+5"
        schedule.ask_zone()
        nine = schedule.upcoming({"date": "2027-03-04", "times": ["09:00"]}, 0.0)
        self.assertEqual(datetime.fromtimestamp(nine, timezone.utc).hour, 14)


class LimitsTests(InZone):
    def test_the_day_this_was_written(self):
        self.assertEqual(date.fromtimestamp(schedule.WRITTEN).year, 2026)
        self.assertGreater(datetime.now().timestamp(), schedule.WRITTEN - DAY)

    def test_every_minute_of_a_day_is_named_once(self):
        start = at("2027-03-03 00:00")
        names = [schedule.moment(start + 60 * i, start) for i in range(1440)]
        self.assertEqual(len(set(names)), 1440)
        self.assertEqual((names[0], names[-1]), ("今天凌晨0点", "今天晚上11点59分"))
        self.assertEqual(schedule.moment(start + 24 * HOUR, start)[:2], "明天")
        self.assertEqual(datetime.fromtimestamp(start, SHANGHAI) + timedelta(days=1), datetime.fromtimestamp(start + DAY, SHANGHAI))


if __name__ == "__main__":
    unittest.main()
