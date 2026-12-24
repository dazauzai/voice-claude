"""voice-claude 关着的时候也做定时任务 (alarm.py): when the window is opened, and what the alarm's window is like. Nothing real is started, nor
registered with Windows."""
import json
import os
import random
import sys
import tempfile
import types
import unittest
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_schedule import InZone, at  # noqa: E402
from voiceclaude import alarm, files, paths, schedule, standby, testing  # noqa: E402
from voiceclaude.schedule import DAY, HOUR, Task, Timetable  # noqa: E402

MORNING = {"week": list(range(7)), "times": ["09:00"]}
REAL_SHORTCUT = standby._shortcut


def task(when=MORNING, made="2027-03-01 08:00", **more) -> Task:
    made = at(made) if isinstance(made, str) else made
    return Task(**{"id": "1", "title": "天气", "what": "查天气", "when": when, "made": made, "seen": made, **more})


class Case(InZone):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="vct-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "tasks.json"
        for p in (mock.patch.object(paths, "TASKS_FILE", self.path), mock.patch.object(schedule, "ask_zone", lambda: None)):
            p.start()
            self.addCleanup(p.stop)

    def write(self, *tasks: Task, closed: bool | None = True) -> None:
        table = Timetable(self.path)
        table.tasks, table.when_closed = {t.id: t for t in tasks}, closed
        self.assertTrue(table.save())


class WantedTests(Case):
    def test_the_same_as_the_service_would_do(self):
        """wanted() is what Timetable.due() goes by, without its bookkeeping: tried with all kinds of tasks at all kinds of moments."""
        dice, seen_both, table = random.Random(16), set(), Timetable(self.path)
        table.save = lambda: True
        now0 = at("2027-03-03 10:00")
        for i in range(3000):
            now = now0 + dice.uniform(-5, 40) * DAY
            when = dice.choice([lambda: {"week": sorted(dice.sample(range(7), dice.randint(1, 7))), "times": sorted(dice.sample(["00:00", "08:30", "09:00", "15:00", "23:59"], dice.randint(1, 3)))},
                                lambda: {"month": sorted(dice.sample([1, 15, 28, 31], dice.randint(1, 3))), "times": ["09:00"]},
                                lambda: {"date": (datetime.fromtimestamp(now) + timedelta(days=dice.randint(-6, 3))).date().isoformat(), "times": ["09:00"]},
                                lambda: {"at": now + dice.uniform(-9, 2) * DAY, "after": 30}])()
            t = task(when, made=now - dice.uniform(-0.1, 20) * DAY, remind=dice.random() < .4, on=dice.random() < .9)
            t.seen, t.skip = t.made + dice.choice([0, dice.uniform(0, 20) * DAY]), dice.choice([0.0, 0.0, now + dice.uniform(-3, 3) * DAY])
            tasks, table.tasks = [t] if t.on else [], {"1": t}
            before, since = asdict(t), now - dice.uniform(0, 3) * DAY
            mine, later = schedule.wanted(tasks, 0.0, now), schedule.wanted(tasks, since, now)
            self.assertEqual(asdict(t), before)
            due = table.due(now)
            self.assertEqual(mine, bool(due), (t, now))
            self.assertEqual(later, any(d > since for _, d in due), (t, now, since))
            seen_both.add(mine)
        self.assertEqual(seen_both, {True, False})

    def test_a_little_before(self):
        t, nine = task(made="2027-03-03 08:00"), at("2027-03-03 09:00")
        self.assertEqual([schedule.wanted([t], 0.0, nine - s, 20) for s in (60, 21, 20, 1, 0, -3600)], [False, False, True, True, True, True])

    def test_a_clock_years_behind(self):
        self.assertFalse(schedule.wanted([task(made=0.0)], 0.0, at("2015-01-01 10:00")))

    def test_dealt_with_by_a_clock_that_was_days_ahead(self):
        """The service puts such a task right (Timetable.due) and goes on with the next one: so does the alarm, or it would never wake again."""
        now = at("2027-03-03 08:30")
        for extra in ({}, {"skip": at("2027-06-02 09:00")}):
            t = task(made="2027-03-01 08:00", seen=at("2027-06-01 09:00"), **extra)
            self.assertEqual([schedule.wanted([t], now, at("2027-03-03 09:00") - s, 20) for s in (25, 15, -1800)], [False, True, False], extra)
            table = Timetable(self.path)
            table.save, table.tasks = lambda: True, {"1": t}
            self.assertEqual([len(table.due(at(f"2027-03-03 {clock}"))) for clock in ("08:59", "09:00")], [0, 1], extra)

    def test_only_when_it_is_switched_on(self):
        for closed, want in ((True, ["1"]), (False, []), (None, [])):
            self.write(task(), task(id="2", on=False), closed=closed)
            self.assertEqual([t.id for t in schedule.for_the_alarm(self.path)], want, closed)

    def test_the_file(self):
        self.assertEqual(schedule.for_the_alarm(self.path), [])  # there is none
        self.write(task())
        whole = self.path.read_text("utf-8")
        self.path.write_text("\ufeff" + whole, "utf-8")  # an editor's mark
        self.assertEqual(len(schedule.for_the_alarm(self.path)), 1)
        for broken in (whole[:40], "[]", "null", '{"when_closed": true}', '{"when_closed": true, "tasks": 3}', ""):
            self.path.write_text(broken, "utf-8")
            self.assertIsNone(schedule.for_the_alarm(self.path), broken)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["tasks.json"])  # nothing is put aside: the file is the service's
        with mock.patch.object(files, "read_text", side_effect=PermissionError("in use")):
            self.assertIsNone(schedule.for_the_alarm(self.path))

    def test_what_a_task_of_a_newer_version_looks_like(self):
        self.write(task())
        d = json.loads(self.path.read_text("utf-8"))
        d["tasks"].append({"id": "7", "every": "full moon"})
        self.path.write_text(json.dumps(d), "utf-8")
        self.assertEqual([t.id for t in schedule.for_the_alarm(self.path)], ["1"])


class LoopTests(Case):
    """The alarm's own loop, with a clock that runs as fast as it is asked."""

    def setUp(self):
        super().setUp()
        self.t, self.steady, self.launched, self.events = at("2027-03-03 08:00"), 500.0, [], []
        self.opens = True  # the window that is launched comes up
        self.window: list[tuple[float, float]] = []  # from, until
        read = mock.patch.object(files, "read_text", lambda path: self.content)  # days of looking every five seconds: not from the disk
        read.start()
        self.addCleanup(read.stop)

    def write(self, *tasks: Task, closed: bool | None = True) -> None:
        self.content = json.dumps({"last_id": 9, "when_closed": closed, "tasks": [asdict(t) for t in tasks]})

    def at(self, when: str, do) -> None:
        self.events.append((at(when), do))

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        self.steady += seconds
        for e in sorted(self.events, key=lambda e: e[0]):
            if e[0] <= self.t:
                self.events.remove(e)
                e[1]()
        if self.steady > 500 + 40 * DAY:
            raise TimeoutError

    def launch(self) -> None:
        self.launched.append(datetime.fromtimestamp(self.t, schedule.ZONE).strftime("%d. %H:%M:%S"))
        if self.opens:
            self.window.append((self.t + 4, self.t + 600))

    def run_it(self, since: float | None = None) -> str:
        return alarm.loop(self.path, self.launch, lambda: any(a <= self.t < b for a, b in self.window), self.t if since is None else since,
                          lambda: self.t, lambda: self.steady, self.sleep)

    def test_it_opens_the_window_a_little_before_and_ends(self):
        self.write(task())
        self.assertEqual((self.run_it(), self.launched), ("a window is open", ["03. 08:59:40"]))

    def test_gone_as_soon_as_its_window_is_there(self):
        """A window that cannot start goes at once, and leaves another alarm behind: this one must not be in its way."""
        self.write(task())
        self.run_it()
        self.assertEqual((round(self.window[0][0] - at("2027-03-03 08:59:40"), 2), self.t - self.window[0][0] < 0.5), (4.0, True))

    def test_the_window_that_has_started_it_is_still_closing(self):
        self.write(task())
        self.window = [(self.t - 100, self.t + 40)]
        self.assertEqual((self.run_it(), self.launched), ("a window is open", ["03. 08:59:40"]))

    def test_another_window_is_there(self):
        self.write(task())
        self.window = [(self.t - 100, self.t + 9 * HOUR)]
        self.assertEqual((self.run_it(), self.launched), ("a window is open", []))
        self.assertLess(self.t, at("2027-03-03 08:02"))

    def test_you_open_one_yourself(self):
        self.write(task())
        self.window = [(at("2027-03-03 08:30"), at("2027-03-03 11:00"))]
        self.assertEqual((self.run_it(), self.launched, self.t < at("2027-03-03 08:31")), ("a window is open", [], True))

    def test_no_window_comes_up(self):
        self.write(task())
        self.opens = False
        self.at("2027-03-05 10:00", lambda: self.write(task(), closed=False))
        with self.assertLogs(alarm.log, "INFO"):
            self.assertEqual(self.run_it(), "nothing to wait for")
        self.assertEqual(self.launched, ["03. 08:59:40", "04. 08:59:40", "05. 08:59:40"])  # once for each time, not again and again

    def test_the_program_does_not_start(self):
        self.write(task())
        self.at("2027-03-04 10:00", lambda: self.write(task(), closed=False))
        with mock.patch.object(self, "launch", side_effect=OSError("no such file")) as launch, self.assertLogs(alarm.log, "ERROR"):
            self.assertEqual(self.run_it(), "nothing to wait for")
        self.assertEqual(launch.call_count, 2)

    def test_nothing_left_to_wait_for(self):
        self.write(task(), closed=False)
        self.assertEqual(self.run_it(), "nothing to wait for")
        self.write(task())
        self.at("2027-03-03 08:10", lambda: self.write(task(on=False)))
        self.assertEqual((self.run_it(), self.launched), ("nothing to wait for", []))
        self.assertLess(self.t, at("2027-03-03 08:11"))

    def test_changed_while_it_waits(self):
        """(by a service that is still there after its window has crashed)"""
        self.write(task())
        self.at("2027-03-03 08:10", lambda: self.write(task({"week": [2], "times": ["08:20"]})))
        self.run_it()
        self.assertEqual(self.launched, ["03. 08:19:40"])

    def test_what_the_service_has_had_is_not_done_again(self):
        self.write(task())
        self.t = at("2027-03-03 09:00") + 3
        self.run_it(since=at("2027-03-03 09:00") + 1)  # it looked then
        self.assertEqual(self.launched, ["04. 08:59:43"])

    def test_due_as_the_window_was_closing(self):
        self.write(task())
        self.t = at("2027-03-03 09:00") + 3
        self.window = [(self.t - 100, self.t + 12)]
        self.run_it(since=at("2027-03-03 09:00") - 2)
        self.assertEqual(self.launched, ["03. 09:00:18"])

    def test_closed_while_one_waited_for_the_network(self):
        """You have just closed it: it does not come back at once, but later on, or for the next one."""
        nine = at("2027-03-03 09:00")
        for closed, also, want in (("10:00:00", (), "03. 10:10:00"), ("10:00:00", ("10:05",), "03. 10:04:40"), ("09:00:40", (), "03. 09:00:40")):
            self.t, self.launched, self.window = at(f"2027-03-03 {closed[:5]}") + int(closed[6:]), [], []
            self.write(task(), *(task({"week": [2], "times": [x]}, id="2") for x in also))
            with self.subTest(closed=closed, also=also):
                self.run_it(since=nine - 1)
                self.assertEqual(self.launched, [want])

    def test_after_a_login(self):
        """What was missed while the computer was off is made up for, as when you open voice-claude; yesterday's news are not."""
        self.t = at("2027-03-03 10:15")
        self.write(task())
        self.run_it(since=0.0)
        self.assertEqual(self.launched, ["03. 10:15:00"])
        self.t = at("2027-03-04 07:00")
        self.launched.clear()
        self.run_it(since=0.0)
        self.assertEqual(self.launched, ["04. 08:59:40"])

    def test_the_computer_slept(self):
        self.write(task())
        self.at("2027-03-03 08:30", lambda: (setattr(self, "t", self.t + 2 * HOUR), setattr(self, "steady", self.steady + 2 * HOUR)))
        self.run_it()
        self.assertEqual(self.launched, ["03. 10:30:00"])

    def test_the_clock_is_moved(self):
        for name, jump, back, want in (("put back an hour", -HOUR, 0, ["03. 08:59:40"]), ("three days ahead for a minute", 3 * DAY, 60, ["03. 08:59:40"]),
                                       ("three days ahead for good", 3 * DAY, 0, ["06. 08:59:40"])):
            self.t, self.launched, self.window = at("2027-03-03 08:00"), [], []
            self.write(task())

            def move(by):
                self.t += by
            self.at("2027-03-03 08:30", lambda: move(jump))
            if back:
                self.events.append((at("2027-03-03 08:30") + jump + back, lambda: move(-jump)))
            with self.subTest(name):
                self.run_it()
                self.assertEqual(self.launched, want)

    def test_a_file_that_cannot_be_read_just_now(self):
        self.write(task())
        whole = self.content
        self.at("2027-03-03 08:10", lambda: setattr(self, "content", whole[:50]))
        self.at("2027-03-03 08:20", lambda: setattr(self, "content", whole))
        self.run_it()
        self.assertEqual(self.launched, ["03. 08:59:40"])

    def test_put_back_to_before_the_window_closed(self):
        """Closed at ten by a clock two hours fast, which is put right at once: nine o'clock is still to come."""
        self.t = at("2027-03-03 10:00")
        self.write(task({"week": [2], "times": ["09:00"]}, made="2027-03-02 12:00", seen=at("2027-03-03 07:00")))
        self.events.append((self.t + 20, lambda: setattr(self, "t", self.t - 2 * HOUR)))
        self.run_it()
        self.assertEqual(self.launched, ["03. 08:59:40"])

    def test_three_days_ahead_for_a_minute_with_a_reminder(self):
        """It is told however late, unlike the daily weather: the window must not open by a clock that is wrong."""
        self.write(task({"date": "2027-03-04", "times": ["09:00"]}, remind=True))
        self.at("2027-03-03 08:30", lambda: setattr(self, "t", self.t + 3 * DAY))
        self.events.append((at("2027-03-06 08:31"), lambda: setattr(self, "t", self.t - 3 * DAY)))
        self.run_it()
        self.assertEqual(self.launched, ["04. 08:59:40"])

    def test_the_time_zone_is_asked_for_at_every_look(self):
        self.write(task())
        with mock.patch.object(schedule, "ask_zone") as ask:
            self.run_it()
        self.assertGreater(ask.call_count, 700)  # an hour of looks


class StartTests(Case):
    def test_left_behind_by_a_window_only_when_it_has_something_to_wait_for(self):
        with mock.patch.object(standby, "_spawn") as spawn:
            alarm.start(5.0)
            self.write(task(), closed=False)
            alarm.start(5.0)
            spawn.assert_not_called()
            self.write(task())
            alarm.start(1234.5)
        self.assertEqual([c.args[0][1:] for c in spawn.call_args_list], [["-X", "utf8", "-m", "voiceclaude.alarm", "--since", "1234.500"]])

    def test_the_file_cannot_be_read_just_now(self):
        self.write(task())
        with mock.patch.object(files, "read_text", side_effect=PermissionError("in use")), mock.patch.object(standby, "_spawn") as spawn:
            alarm.start(1.0)
        spawn.assert_called_once()  # (it looks again itself)

    def test_it_never_disturbs_the_end_of_the_window(self):
        self.write(task())
        with mock.patch.object(standby, "_spawn", side_effect=OSError("no")), self.assertLogs(alarm.log, "ERROR"):
            alarm.start(1.0)

    def test_nothing_real_under_tests(self):
        with mock.patch.object(standby, "hold_mutex") as mutex, self.assertRaises(RuntimeError):
            alarm.main([])
        mutex.assert_not_called()
        with mock.patch.object(standby, "_shortcut") as shortcut, self.assertRaises(RuntimeError):
            alarm.register(True)
        shortcut.assert_not_called()

    def run_main(self, *args: str, mutex=(77,), **kw):
        """mutex: what each try to be the only one brings."""
        said = {}
        with mock.patch.object(testing, "under_test_runner", return_value=False), mock.patch.object(standby, "hold_mutex", side_effect=mutex) as self.hold, \
                mock.patch.object(standby, "let_go") as self.let_go, \
                mock.patch.object(paths, "ensure"), mock.patch.object(alarm.logging, "FileHandler"), mock.patch.object(alarm.logging, "basicConfig"), \
                mock.patch.object(alarm.time, "sleep") as sleep, mock.patch.object(standby, "_spawn") as spawn, \
                mock.patch.object(alarm, "loop", **{"side_effect": lambda path, launch, since: said.update(path=path, since=since) or launch(), **kw}) as loop:
            alarm.main(list(args))
        return loop.called, said, sleep.call_args_list, [c.args[0][-3:] for c in spawn.call_args_list]

    def test_its_process(self):
        opened = [["-m", "voiceclaude", "--alarm"]]
        self.assertEqual(self.run_main("--since", "12.5"), (True, {"path": self.path, "since": 12.5}, [], opened))
        self.assertEqual((self.hold.call_args_list, self.let_go.call_args_list), ([mock.call(alarm.MUTEX, exclusive=True)], [mock.call(77)]))
        self.assertNotIn(alarm.MUTEX, (standby.WINDOW_MUTEX, standby.STANDBY_MUTEX))
        self.assertEqual(self.run_main(), (True, {"path": self.path, "since": 0.0}, [mock.call(alarm.LOGIN)], opened))  # after a login: not at once

    def test_there_is_one_already(self):
        self.assertEqual(self.run_main(mutex=[None])[::2], (False, []))  # after a login: the other one will do
        self.assertEqual(self.run_main("--since", "12.5", mutex=[None, None, 78])[::2], (True, [mock.call(0.5)] * 2))  # it had opened our window and is ending
        self.let_go.assert_called_once_with(78)
        looped, _, waited, _ = self.run_main("--since", "12.5", mutex=[None] * 99)
        self.assertEqual((looped, sum(c.args[0] for c in waited)), (False, alarm.OTHER))  # it stays

    def test_an_error_leaves_nothing_held(self):
        with self.assertLogs(alarm.log, "ERROR"):
            self.run_main("--since", "12.5", side_effect=RuntimeError("?"))
        self.let_go.assert_called_once_with(77)


class StartupEntryTests(Case):
    """The Startup folder is a temp folder here, and the shortcut a stand-in."""

    def setUp(self):
        super().setUp()
        self.folder, self.home, self.off = Path(self.path.parent) / "appdata", types.SimpleNamespace(HOME_DIR=Path("C:/Users/x/.voice-claude")), set()
        self.links: dict[str, types.SimpleNamespace] = {}

        def shortcut(link: Path):
            return self.links.setdefault(link.name, types.SimpleNamespace(TargetPath="", Arguments="", WorkingDirectory="", Description="", Save=lambda: link.write_text("")))
        for p in (mock.patch.dict(os.environ, {"APPDATA": str(self.folder)}), mock.patch.object(testing, "under_test_runner", return_value=False),
                  mock.patch.object(standby, "_shortcut", shortcut), mock.patch.object(standby, "paths", self.home),
                  mock.patch.object(standby, "switched_off", lambda name: name in self.off)):
            p.start()
            self.addCleanup(p.stop)

    def there(self) -> list[str]:
        return sorted(p.name for p in self.folder.rglob("*.lnk"))

    def test_written_and_taken_out(self):
        self.assertEqual(alarm.not_registered(), "开机启动项不在了")
        alarm.register(True)
        self.assertEqual((self.there(), alarm.not_registered(), standby.autostart_enabled()), (["voice-claude 定时任务.lnk"], "", False))
        entry = self.links["voice-claude 定时任务.lnk"]
        self.assertEqual((entry.Arguments, Path(entry.WorkingDirectory)), ("-X utf8 -m voiceclaude.alarm", standby.config.ROOT))
        standby.set_autostart(True)  # standby's own beside it
        self.assertEqual(self.links[standby.STARTUP_LINK].Arguments, "-X utf8 -m voiceclaude.standby")
        alarm.register(False)
        alarm.register(False)
        self.assertEqual((self.there(), standby.autostart_enabled()), ([standby.STARTUP_LINK], True))

    def test_switched_off_in_windows(self):
        alarm.register(True)
        self.off.add(alarm.LINK)
        self.assertIn("启动应用", alarm.not_registered())

    def test_the_folder_was_moved(self):
        alarm.register(True)
        self.links[alarm.LINK].WorkingDirectory = r"C:\gone"
        self.assertEqual(alarm.not_registered(), "开机启动项不在了")

    def test_of_another_copy(self):
        """You have two of them and one data folder: the other one's entry opens a window as well. Standby's switch is about this copy."""
        alarm.register(True)
        standby.set_autostart(True)
        for link in self.links.values():
            link.WorkingDirectory = str(self.folder)
        self.assertEqual((alarm.not_registered(), standby.autostart_enabled()), ("", False))
        self.links[alarm.LINK].WorkingDirectory = ""
        self.assertEqual(alarm.not_registered(), "开机启动项不在了")
        self.links[alarm.LINK].WorkingDirectory, self.links[alarm.LINK].TargetPath = str(self.folder), r"C:\gone\pythonw.exe"
        self.assertEqual(alarm.not_registered(), "开机启动项不在了")

    def test_what_windows_says(self):
        """The errors of its COM objects are no OSError, and a row of numbers with the reason somewhere in it."""
        class ComError(Exception):
            def __init__(self, info):
                super().__init__(-2147352567, "发生意外。", info, None)
                self.excepinfo = info
        for info, want in (((0, None, "无法保存快捷方式。\r\n", None, 0, -2147024891), "^无法保存快捷方式。$"), (None, "发生意外")):
            def save(info=info):
                raise ComError(info)
            self.links[alarm.LINK] = types.SimpleNamespace(TargetPath="", Arguments="", WorkingDirectory="", Description="", Save=save)
            with self.assertRaisesRegex(OSError, want):
                alarm.register(True)

    def test_a_shortcut_from_any_thread(self):
        """The service writes it from a thread of its own, where Windows wants COM to be started first."""
        order = []
        com = types.SimpleNamespace(com_error=OSError, CoInitialize=lambda: order.append("init"))
        shell = types.SimpleNamespace(CreateShortcut=lambda p: order.append(p))
        client = types.SimpleNamespace(Dispatch=lambda name: order.append(name) or shell)
        with mock.patch.dict(sys.modules, {"pythoncom": com, "win32com": types.SimpleNamespace(client=client), "win32com.client": client}):
            REAL_SHORTCUT(Path("x.lnk"))
        self.assertEqual(order, ["init", "WScript.Shell", "x.lnk"])

    def test_not_for_a_trial(self):
        self.home.HOME_DIR = Path(tempfile.gettempdir()) / "vc-trial" / "home"
        with self.assertRaises(OSError):
            alarm.register(True)
        self.assertEqual(self.there(), [])
        link = standby.startup_link(alarm.LINK)
        link.parent.mkdir(parents=True)
        link.write_text("")  # of the program that is really used
        alarm.register(False)
        self.assertEqual(self.there(), [alarm.LINK])


class SwitchedOffTests(unittest.TestCase):
    def test_as_windows_notes_it(self):
        """The first byte: even = on, odd = switched off; an entry that nobody ever touched is not listed."""
        for value, want in ((b"\x02" + bytes(11), False), (b"\x03" + bytes(11), True), (b"\x07" + bytes(11), True), (b"\x06" + bytes(11), False), (b"", False), (None, False)):
            key = mock.MagicMock()
            query = mock.Mock(side_effect=FileNotFoundError if value is None else None, return_value=(value, 3))
            fake = types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(return_value=key), QueryValueEx=query)
            with self.subTest(value=value), mock.patch.dict(sys.modules, {"winreg": fake}):
                self.assertEqual(standby.switched_off("x.lnk"), want)
        with mock.patch.dict(sys.modules, {"winreg": types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(side_effect=FileNotFoundError))}):
            self.assertFalse(standby.switched_off("x.lnk"))


if __name__ == "__main__":
    unittest.main()
