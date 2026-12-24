"""定时任务: the timetable (~/.voice-claude/tasks.json): when each task is due, whether a missed one is still worth doing, and how
all that is said. The service owns it (task_runs.py does the work); the time always comes in from outside. Due times are worked
out per calendar day in the computer's own time, never "+ 24 hours"."""
from __future__ import annotations

import calendar
import ctypes
import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any, Callable

from . import files

log = logging.getLogger(__name__)

HOUR, DAY = 3600.0, 86400.0
MOST, MOST_A_DAY, MOST_REMINDERS_A_DAY = 20, 12, 24  # tasks that are on; times a day a model is put to work, a reminder told
WEEK = "一二三四五六日"
ZONE: tzinfo | None = None  # the computer's own; a test puts one in whose clocks are changed
WRITTEN = 1798070400.0  # 2026-12-24: a clock that shows an earlier day is wrong (an old computer with an empty battery starts years ago)
FORMS = "每天、工作日、每周末、每周五、每周一三五、每月1号、每月最后一天、今天、明天、后天、三天后、周五、下周三、12月31日、2026-12-31"
KINDS = ({"at", "after"}, {"date", "times"}, {"week", "times"}, {"month", "times"})  # what a `when` consists of


def ask_zone() -> None:
    """After a journey: the C runtime goes on with the time zone that the program began with, until it is told to look again."""
    if os.name == "nt":
        ctypes.cdll.ucrtbase._tzset()


# ---------- when: {"at": time.time(), "after": minutes} once, "半小时以后"
#            {"date": "2026-12-25", "times": ["15:00"]} once; {"week": [0..6], "times": [...]}; {"month": [1..31], "times": [...]} ----------

def _number(s: str) -> str:
    """二十五 -> 25. 二三 (二三号) is no number and stays as it is."""
    m = re.fullmatch("([二两三四五六七八九])?(十)?([一二两三四五六七八九])?", s)
    if not m or m[1] and m[3] and not m[2]:
        return s
    tens, ones = ("零一二三四五六七八九".index((x or "零").replace("两", "二")) for x in m.group(1, 3))
    return str((tens or 1) * 10 + ones if m[2] else tens or ones)


def times(text: str) -> list[str]:
    out = []
    for part in re.split(r"[,，、;；\s]+", text.strip()):
        m = re.fullmatch(r"(\d{1,2})[:：](\d{2})(?:[:：]00)?", part)
        if m and m[1] == "24":
            raise ValueError("没有 24 点：晚上十二点写 00:00，算第二天，day 写第二天（每天的不用改）")
        if not m or int(m[1]) > 23 or int(m[2]) > 59:
            raise ValueError(f"time 写成 24 小时制的 15:00，几个就用逗号隔开（收到的是「{text}」）")
        out.append(f"{int(m[1]):02d}:{m[2]}")
    return sorted(set(out))


def _weekdays(s: str) -> list[int]:
    """一三五 / 1、3、5 / 一到五 / 二和四 -> [0, 2, 4] …; [] when there is anything else in it."""
    s = s.translate(str.maketrans("1234567", WEEK))
    if re.search(rf"[{WEEK}]天", s):  # 每周五天 is five days a week
        return []
    s = re.sub(r"[、,，和及与跟周]", "", s.replace("天", "日"))
    if m := re.fullmatch(rf"([{WEEK}])[到至\-~]([{WEEK}])", s):
        a, b = WEEK.index(m[1]), WEEK.index(m[2])
        return list(range(a, b + 1)) if a < b else []
    return sorted({WEEK.index(c) for c in s}) if s and all(c in WEEK for c in s) else []


def parse(day: str, at: str, in_minutes: int, now: float) -> dict:
    """What the model passed on, as a rule. ValueError: what to tell it."""
    if now < WRITTEN:
        raise ValueError(f"电脑的时间不对（现在是 {stamp(now)}），要用户先调好")
    today = datetime.fromtimestamp(now, ZONE)
    if in_minutes:
        if day.strip() or at.strip():
            raise ValueError("in_minutes 和 day / time 只能给一种")
        if not 1 <= in_minutes <= 7 * 1440:
            raise ValueError("in_minutes 是 1 到 10080；更久的用 day 和 time")
        return {"at": now + in_minutes * 60, "after": in_minutes}
    if not at.strip():
        raise ValueError("缺几点：time 写 24 小时制的 15:00。用户没说几点就先问")
    hours = times(at)
    d = re.sub(r"\s|的", "", day).replace("星期", "周").replace("礼拜", "周").replace("个", "").replace("每逢", "每").replace("周天", "周日")
    if re.search("下午|傍晚|晚", d) and any("04:00" <= h < "12:00" for h in hours) or re.search("早|上午|凌晨", d) and hours[-1] >= "12:00":
        raise ValueError(f"「{day}」和 {at} 对不上：早上九点写 09:00，晚上九点写 21:00")
    small_hours = re.search("晚|夜", d) and hours[0] < "04:00" and d[:2] not in ("每天", "每日", "天天", "每晚")
    if today.hour < 5 and (small_hours or re.match("明|后天|大后天", d)):  # said before going to bed, it is the day that has begun already
        raise ValueError(f"现在是 {stamp(now)}，过了半夜说的「{day}」可能差一天：day 写成日期，拿不准就先问用户")
    if small_hours:
        raise ValueError(f"「{day}」的 {hours[0]} 过了半夜，算第二天：day 写第二天，或者写日期")
    d = re.sub("(早上|早晨|清晨|一早|上午|中午|下午|傍晚|晚上|夜里|半夜|深夜|凌晨)$", "", d)
    d = re.sub("[一二两三四五六七八九十]+(?=[号日月]|[天周][以之]?后)", lambda m: m[0] if d[m.start() - 1:m.start()] == "周" else _number(m[0]), d)
    d = re.sub("^[今明]年", lambda m: f"{today.year + (m[0] == '明年')}年", d)

    def once(on: date) -> dict:
        when = {"date": on.isoformat(), "times": hours}
        if len(hours) > 1:
            raise ValueError("只做一次的只能有一个时间")
        if upcoming(when, now) is None:
            raise ValueError(f"{moment(_stamp(on, hours[0]), now)}已经过了（现在是 {stamp(now)}）")
        return when
    if re.fullmatch("[这本下]?周末", d):
        raise ValueError("周末有两天：写周六还是周日，用户没说就先问；每个周末都要，写每周末")
    week = {"每天": range(7), "每日": range(7), "天天": range(7), "工作日": range(5), "每工作日": range(5), "上班日": range(5), "每周末": (5, 6), "每晚": range(7), "每早": range(7)}.get(d)
    if week is None and (m := re.fullmatch(r"每周(.+)", d) or re.fullmatch(r"周(.[到至].*)", d)):
        week = _weekdays(m[1])
    if week:
        return {"week": list(week), "times": hours}
    if m := re.fullmatch(r"每月(.+)", d):
        rest = re.sub("最后一天|月?[底末]", "31号", m[1])
        some = [int(x) for x in re.findall(r"\d+", rest)]
        if some and not re.sub(r"[\d号日、,，和及与跟]", "", rest) and all(1 <= x <= 31 for x in some):
            return {"month": sorted(set(some)), "times": hours}
    if not d:  # the next time the clock shows it
        when = {"date": today.date().isoformat(), "times": hours[:1]}
        return once(today.date() + timedelta(days=upcoming(when, now) is None))
    if d in ("今天", "今日", "今", "今晚", "今早", "明天", "明日", "明", "明早", "明晚", "后天", "大后天"):
        return once(today.date() + timedelta(days=3 if d[0] == "大" else "今明后".index(d[0])))
    if m := re.fullmatch(r"(\d{1,2})([天周])[以之]?后", d):
        return once(today.date() + timedelta(days=int(m[1]) * (7 if m[2] == "周" else 1)))
    if (m := re.fullmatch(r"([这本]|下+)?周(.)", d)) and len(week := _weekdays(m[2])) == 1:
        on = today.date() + timedelta(days=week[0] - today.weekday() + 7 * (m[1] or "").count("下"))
        return once(on if m[1] or upcoming({"date": on.isoformat(), "times": hours}, now) else on + timedelta(days=7))
    try:
        if m := re.fullmatch(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})[日号]?", d):
            return once(date(int(m[1]), int(m[2]), int(m[3])))
        if m := re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]?", d):
            on = date(today.year, int(m[1]), int(m[2]))
            return once(on if on >= today.date() else on.replace(year=on.year + 1))
        if m := re.fullmatch(r"([这本下]月)?(\d{1,2})[日号]", d):
            first, on = today.date().replace(day=1), int(m[2])
            return once((first + timedelta(days=31) if m[1] == "下月" or not m[1] and on < today.day else first).replace(day=on))
    except ValueError as e:
        if "已经过了" in str(e) or "只能" in str(e):
            raise
        raise ValueError(f"没有「{day}」这一天") from None
    raise ValueError(f"day 只能是：{FORMS}（收到的是「{day}」）。隔几天、隔几周一次的做不了")


# ---------- due times ----------

def _stamp(on: date, hhmm: str) -> float:
    return datetime.combine(on, time.fromisoformat(hhmm), ZONE).timestamp()


def _on(when: dict, day: date) -> bool:
    if "date" in when:
        return day.isoformat() == when["date"]
    if "week" in when:
        return day.weekday() in when["week"]
    last = calendar.monthrange(day.year, day.month)[1]
    return day.day in when["month"] or day.day == last and max(when["month"]) > last


def _due_on(when: dict, day: date) -> list[float]:
    return [_stamp(day, t) for t in when["times"]] if _on(when, day) else []


def upcoming(when: dict, now: float) -> float | None:
    """The next due time after now."""
    if "at" in when:
        return when["at"] if when["at"] > now else None
    start = date.fromisoformat(when["date"]) if "date" in when else datetime.fromtimestamp(now, ZONE).date()
    return next((t for i in range(1 if "date" in when else 63) for t in _due_on(when, start + timedelta(days=i)) if t > now), None)


def latest(when: dict, since: float, now: float) -> float | None:
    """The latest due time in (since, now]: however many were missed, one is made up for."""
    if "at" in when:
        return when["at"] if since < when["at"] <= now else None
    start = date.fromisoformat(when["date"]) if "date" in when else datetime.fromtimestamp(now, ZONE).date()
    t = next((t for i in range(1 if "date" in when else 63) for t in reversed(_due_on(when, start - timedelta(days=i))) if t <= now), None)
    return t if t is not None and t > since else None


def of_use_until(when: dict, due: float) -> float:
    """Yesterday's news are of no use today; last Friday's weekly report is on Monday. (A reminder is told however late it is.)"""
    if len(when.get("week", ())) >= 4:
        tomorrow = datetime.fromtimestamp(due, ZONE).date() + timedelta(days=1)
        return max(due + 2 * HOUR, _stamp(tomorrow, "00:00"))
    return due + 3 * DAY


# ---------- in words ----------

def clock(hhmm: str) -> str:
    """15:30 -> 下午3点半: as it is said, so that a 3:00 meant for the afternoon is noticed."""
    h, m = int(hhmm[:2]), int(hhmm[3:])
    part = next(p for until, p in ((6, "凌晨"), (9, "早上"), (12, "上午"), (13, "中午"), (18, "下午"), (24, "晚上")) if h < until)
    return f"{part}{h - 12 if h > 12 else h}点" + ("" if not m else "半" if m == 30 else f"{m}分")


def stamp(t: float) -> str:
    """2026-12-25 09:00 周五: for the model."""
    d = datetime.fromtimestamp(t, ZONE)
    return f"{d:%Y-%m-%d %H:%M} 周{WEEK[d.weekday()]}"


def moment(t: float, now: float) -> str:
    """今天下午3点 / 明天（12月25日 周五）上午9点 / 12月31日（周四）上午9点."""
    d, today = datetime.fromtimestamp(t, ZONE), datetime.fromtimestamp(now, ZONE).date()
    days, day = (d.date() - today).days, f"{d.month}月{d.day}日"
    if d.year != today.year and abs(days) > 180:
        day = f"{d.year}年{day}"
    name = {-1: "昨天", 0: "今天", 1: "明天", 2: "后天"}.get(days)
    where = name if days in (0, -1) else f"{name}（{day} 周{WEEK[d.weekday()]}）" if name else f"{day}（周{WEEK[d.weekday()]}）"
    return where + clock(f"{d:%H:%M}")


def dated(t: float) -> str:
    """12月24日下午3点: for what stays on the screen, where 今天 is wrong tomorrow."""
    d = datetime.fromtimestamp(t, ZONE)
    return f"{d.month}月{d.day}日{clock(f'{d:%H:%M}')}"


def days(when: dict) -> str:
    """每天 / 每周一、三、五 / 每月1号: parse() takes it back, so that the hour can be changed alone."""
    if "date" in when:
        return when["date"]
    if "month" in when:
        return "每月" + "、".join("最后一天" if d == 31 else f"{d}号" for d in when["month"])
    week = when["week"]
    return {(0, 1, 2, 3, 4, 5, 6): "每天", (0, 1, 2, 3, 4): "工作日", (5, 6): "每周末"}.get(tuple(week)) or "每周" + "、".join(WEEK[d] for d in week)


def words(when: dict, now: float) -> str:
    if "at" in when or "date" in when:
        return moment(when["at"] if "at" in when else _stamp(date.fromisoformat(when["date"]), when["times"][0]), now)
    return days(when) + "、".join(clock(t) for t in when["times"])


# ---------- the tasks ----------

@dataclass
class Task:
    id: str
    title: str
    what: str
    when: dict
    made: float
    seen: float  # every due time up to here has been dealt with
    remind: bool = False
    on: bool = True
    cwd: str = ""  # where it was set, and with whom: for its conversation's first run
    provider: str = ""
    chat: str = ""  # its conversation; "" until it has run
    turn: str = ""  # its latest run there
    waiting: str = ""  # it is due, and why it cannot begin yet
    running: float = 0.0  # the due time it is at
    skip: float = 0.0  # 明天那次不用了: nothing is done up to and with this time
    last: dict = field(default_factory=dict)  # {"due", "how": see task_runs.HOW, "why", "cny", "new": gone wrong, and nothing of it is in its conversation}
    result: dict = field(default_factory=dict)  # {"due", "text"}: what it came to last time, for the next one
    unseen: bool = False  # a reminder not acknowledged, a result not looked at

    @property
    def once(self) -> bool:
        return "at" in self.when or "date" in self.when

    @property
    def goes_on(self) -> bool:
        """There is another time after the last one dealt with (a task for one time that you ran ahead of it still has it)."""
        return self.on and upcoming(self.when, self.seen) is not None


_IS = {"str": str, "bool": bool, "dict": dict, "float": (int, float)}


def _task(row: Any) -> Task | None:
    """A row of the file. None: this version can do nothing with it (a newer one has written it, or it is damaged)."""
    try:
        t = Task(**{k: v for k, v in row.items() if k in Task.__dataclass_fields__})
        if all(isinstance(getattr(t, k), _IS[f.type]) for k, f in Task.__dataclass_fields__.items()) and int(t.id) > 0 and set(t.when) in KINDS \
                and all(not d or isinstance(d.get("due"), (int, float)) for d in (t.last, t.result)) and (t.last or not t.unseen):
            words(t.when, t.made), latest(t.when, t.seen, t.made), upcoming(t.when, t.made), t.when.get("at", 0.0) + t.when.get("after", 0)
            return t
    except (TypeError, ValueError, AttributeError, LookupError, ArithmeticError, OSError):
        pass
    return None


class Steady:
    """The computer's clock moved by more than a day (somebody tries something, a battery is empty) is believed when it has stayed so
    for ten minutes: until then no task is due by it."""

    def __init__(self, now: Callable[[], float], ago: Callable[[], float]):
        self.now, self.ago = now, ago  # time.time, time.monotonic
        self.right, self.wrong_since = now() - ago(), 0.0

    def believed(self) -> bool:
        ago = self.ago()
        off = self.now() - ago
        if abs(off - self.right) < DAY or self.wrong_since and ago - self.wrong_since > 600:
            self.right, self.wrong_since = off, 0.0
        else:
            self.wrong_since = self.wrong_since or ago
        return not self.wrong_since


def for_the_alarm(path: Path) -> list[Task] | None:
    """The tasks that are on, when they are done with voice-claude closed as well; [] = nobody has to wait for anything. Only read
    here: the file is the service's. None: it cannot be read just now."""
    try:
        d = json.loads(files.read_text(path).lstrip("\ufeff"))
        return [t for row in d["tasks"] if (t := _task(row)) and t.on] if d.get("when_closed") is True else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def wanted(tasks: list[Task], since: float, now: float, ahead: float = 0.0) -> bool:
    """Is one of them to be done now, or within `ahead` seconds, by what Timetable.due() goes by? What was due up to `since` is not
    asked about: the service has had it."""
    for t in tasks if now >= WRITTEN else ():
        made, seen = (now, now) if t.seen > now + DAY else (t.made, max(t.seen, t.skip))  # (as due() puts it right)
        at = latest(t.when, max(seen, since), now + ahead) if now >= made else None
        if at is not None and (t.remind or now <= of_use_until(t.when, at)):
            return True
    return False


class Timetable:
    """The tasks and their file. Everything here is quick and without side effects but the file."""

    def __init__(self, path: Path):
        self.path, self.lock = path, threading.RLock()
        self.tasks: dict[str, Task] = {}
        self.others: list = []  # rows that make no sense to this version: not done, and not lost (退回上一版)
        self.last_id = 0
        self.when_closed: bool | None = None  # voice-claude 关着的时候也做 (alarm.py); None: the user was not asked yet
        self.held = False  # the file is there and cannot be read just now: nothing is written over it, and it is tried again
        self.load()

    def load(self) -> None:
        self.held = False
        try:
            d = json.loads(files.read_text(self.path).lstrip("\ufeff"))
            tasks, others, last, closed = {}, [], d.get("last_id"), d.get("when_closed")
            for row in list(d["tasks"]):
                t = _task(row)
                if t is None or t.id in tasks:
                    others.append(row)
                else:
                    tasks[t.id] = t
            if others:
                log.warning("tasks.json: %d of the tasks cannot be read by this version, they are left alone", len(others))
            self.tasks, self.others, self.last_id = tasks, others, max([last if isinstance(last, int) else 0, *map(int, tasks)])
            self.when_closed = closed if isinstance(closed, bool) else None
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("tasks.json cannot be read: %s", e)
            self.held = True
        except (ValueError, TypeError, KeyError, AttributeError):
            log.exception("tasks.json is damaged; kept aside")
            try:
                Path(self.path).replace(Path(self.path).with_suffix(".broken"))
            except OSError:
                self.held = True

    def save(self) -> bool:
        """False: it is not in the file (a full disk). It goes on from memory."""
        with self.lock:
            if self.held:
                return False
            try:
                files.write_json(self.path, {"last_id": self.last_id, "when_closed": self.when_closed,
                                             "tasks": [asdict(t) for t in self.tasks.values()] + self.others})
            except OSError:
                log.exception("tasks.json was not written")
                return False
        return True

    def all(self) -> list[Task]:
        with self.lock:
            return list(self.tasks.values())

    def find(self, which: str) -> Task | None:
        """By its number, or by its title when only one is called so, or has it in its name (2 is never 12点吃药)."""
        which = which.strip()
        if which in self.tasks:
            return self.tasks[which]
        some = [t for t in self.all() if t.title == which] or [t for t in self.all() if which and which in t.title and not which.isdigit()]
        return some[0] if len(some) == 1 else None

    def of_chat(self, line_id: str) -> Task | None:
        return next((t for t in self.all() if line_id and t.chat == line_id), None)

    def due(self, now: float) -> list[tuple[Task, float]]:
        """What should be done now, the oldest first; what has been missed for too long is written off here."""
        out, changed = [], False
        if now < WRITTEN:
            return []
        with self.lock:
            for t in self.tasks.values():
                if t.seen > now + DAY:  # the computer's clock was ahead and has been put right
                    t.made, t.seen, t.skip = now, now, 0.0
                    if "at" in t.when:
                        t.when["at"] = now + t.when["after"] * 60
                    changed = True
                at = latest(t.when, max(t.seen, t.skip), now) if t.on and now >= t.made else None
                if at is None:
                    if t.waiting:
                        t.waiting, changed = "", True
                elif not t.remind and now > of_use_until(t.when, at):
                    t.seen, t.last, t.on, t.waiting, changed = now, {"due": at, "how": "missed", "why": t.waiting, "new": True}, not t.once, "", True
                else:
                    out.append((t, at))
            if changed:
                self.save()
        return sorted(out, key=lambda x: x[1])

    def next(self, t: Task, now: float) -> float | None:
        return upcoming(t.when, max(now, t.seen, t.skip)) if t.on else None

    def soonest(self, now: float) -> float | None:
        return min((n for t in self.all() if (n := self.next(t, now))), default=None)
