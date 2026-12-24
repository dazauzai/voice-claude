"""The alarm clock for 定时任务 while voice-claude is closed: a small process without microphone, model or window. A little before
something is due it opens the window, minimised (`--alarm`), whose service then does it at its time. It is there only when the user has
switched 关着的时候也做 on: the window starts it as it closes, and one entry in the Startup folder does after a login. It ends as soon
as a window is open, so it never does a task itself, nor goes on with old code after an update.

    pythonw -m voiceclaude.alarm [--since SECONDS]"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path
from typing import Callable

from . import paths, schedule, standby, testing

log = logging.getLogger(__name__)

MUTEX = "Local\\voice-claude-alarm"
LINK = "voice-claude 定时任务.lnk"
LOOK = 5.0  # seconds between two looks; a computer that wakes up is late by no more than this
QUICK = 0.25  # ... while the window comes up: a window that goes at once leaves another alarm behind, and this one has to be gone by then
AHEAD = 20.0  # seconds the window and its service need to be there in time
CLOSING = 60.0  # the window that has started us may take this long to go
AGAIN = 600.0  # what had been waiting as you closed the window (no network) does not open it again before this
LOGIN = 30.0  # after a login the computer is busy, and perhaps you open the window yourself
OTHER = 20.0  # seconds that one left behind by a window waits for another to end


def command(*how: str) -> list[str]:
    return [standby._pythonw(), "-X", "utf8", "-m", "voiceclaude.alarm", *how]


def start(since: float) -> None:
    """Nobody does the tasks from now on. since: what was due up to then has been dealt with."""
    try:
        if schedule.for_the_alarm(paths.TASKS_FILE) != []:
            standby._spawn(command("--since", f"{since:.3f}"))
    except Exception:
        log.exception("the alarm was not started")


def register(on: bool) -> None:
    """The entry that starts it after a login; written when the user switches it on, and at no other time."""
    standby.set_autostart(on, LINK, command(), "voice-claude：定时任务到点前打开窗口")


def not_registered() -> str:
    """Why Windows would not start it after the next login, for the user; "" when it does (that of another copy does as well)."""
    if not standby.autostart_enabled(LINK, any_copy=True):
        return "开机启动项不在了"
    return "开机启动项在 Windows 的「启动应用」里被关掉了" if standby.switched_off(LINK) else ""


def loop(path: Path, launch: Callable[[], None], window_open: Callable[[], bool] = standby.window_open, since: float = 0.0,
         now: Callable[[], float] = time.time, ago: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep) -> str:
    """since: what was due up to then has been dealt with; 0: after a login, when what was missed while the computer was off counts as well.
    Returns why there is nothing left to do."""
    closing, clock, begun, quick = CLOSING / LOOK, schedule.Steady(now, ago), now() if since else 0.0, 0.0
    while True:
        if window_open():
            closing -= 1
            if closing < 0:
                return "a window is open"
        else:
            closing = 0
            tasks = schedule.for_the_alarm(path)
            if tasks == []:
                return "nothing to wait for"
            schedule.ask_zone()
            if clock.believed():
                since, begun = min(since, now() + AHEAD), min(begun, now())  # it was put back
            had = since if now() - begun >= AGAIN else max(since, begun - CLOSING)  # (due as the window was closing: at once)
            if tasks and not clock.wrong_since and schedule.wanted(tasks, had, now(), AHEAD):
                since = now() + AHEAD  # once: when no window comes up, it is made up for as you open one
                log.info("something is due: opening the window")
                try:
                    launch()
                    quick = ago() + LOGIN
                except OSError:
                    log.exception("the window did not start")
        sleep(QUICK if ago() < quick else LOOK)


def main(argv: list[str] | None = None) -> None:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    parser = argparse.ArgumentParser(prog="voiceclaude.alarm")
    parser.add_argument("--since", type=float, default=0.0)
    args = parser.parse_args(argv)
    paths.ensure()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(paths.HOME_DIR / "alarm.log", encoding="utf-8")])
    me = standby.hold_mutex(MUTEX, exclusive=True)
    for _ in range(int(OTHER / 0.5) if args.since else 0):
        if me is not None:
            break
        time.sleep(0.5)
        me = standby.hold_mutex(MUTEX, exclusive=True)
    if me is None:
        return  # one is there already
    log.info("waiting for the next one")
    if not args.since:
        time.sleep(LOGIN)
    try:
        log.info("done: %s", loop(paths.TASKS_FILE, lambda: standby._spawn(standby.window_command("--alarm")), since=args.since))
    except Exception:
        log.exception("stopped on an error")
    finally:
        standby.let_go(me)


if __name__ == "__main__":
    main()
