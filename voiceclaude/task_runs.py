"""What the service does with the timetable (schedule.py): it tells the reminders, has the model do the other tasks, each in a
conversation of its own, and answers the tools and the page that set them."""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid

from . import alarm, native_tools, schedule, session_store
from .line import CLOSED, DEAD, IDLE, STARTING, STOPPED, WAITING
from .schedule import Task

log = logging.getLogger(__name__)

HOW = {"ok": "做完了", "asks": "问你", "failed": "没做成", "stopped": "停了", "cut": "没做完", "missed": "错过了", "told": "提醒过了"}
NO_NET, NEXT, TALKING = "没有网络，连上就做", "等前一个做完", "等你在它的对话里说完"
BUSY, BEGINS = "它的对话里正在做别的", "定时任务刚开始做，等它做完再说一遍。"
HELD = "定时任务的文件现在读不出来，过一会儿再试。"
NOT_HERE = "这是定时任务自己在做，用户可能不在：不能动桌面和窗口，不能换对话、改设置、记东西，也不能定、改、删定时任务。需要的话写在结果里，让用户说。"
ALONE = {  # what a task at work by itself may have of the service. Not on it: the window, the settings, what is remembered, the timetable
    "ask", "ask_user", "present_plan", "desktop_check", "brake", "point", "frontend_pid", *native_tools.OF_THE_SERVER, "web_search", "web_fetch",
    "transcribe", "minutes", "delivery_note", "session_diffs", "rollback_diffs", "run_in_background", "job_status", "job_cancel", "record", "memories", "search_chats", "read_chat",
    "export_chat", "shortcuts", "own_tools", "use_own_tool", "schedule_list", "board_show", "board_look", "board_clear", "board_focus", "board_pan", "board_zoom",
    "board_page_list", "board_page_new", "board_page_switch", "board_page_delete", "board_status", "usage_status", "check_network", "get_permissions",
    "list_projects", "background_status", "provider_ready", "tts_ready", "persona_list", "self_dev_diff"}
CLOSED_TOO = {"closed_on": True, "closed_off": False}  # do: voice-claude 关着的时候也做
AFTER_LOGIN = "电脑重启以后，要先打开一次 voice-claude 才会做。"
LEAVE_BE = 600.0  # seconds since anything was said in its conversation: until then you may still go on there
LONGEST, RESULT, ALOUD = 2000, 1500, 40  # characters: what is to be done; what the next run is told of this one; what is read out when it is set
_TOLD = re.compile(r"^(?:到点|到时候)?(?:提醒|叫|告诉|通知)(?:一下)?用户(?:一声|一下)?[\s：:，,、]*")  # 提醒用户：交房租 is read out as 交房租


def _briefly(what: str, cwd: str) -> str:
    """What is to be done as it is asked about: in one line, and of a path in the task's folder or in yours what comes after that
    folder. The question is read out, and the card has it all."""
    out = " ".join(what.split())
    for folder in (cwd, os.path.expanduser("~")):
        parts = [re.escape(x) for x in re.split(r"[\\/]+", folder) if x]
        if len(parts) > 1:  # (not a whole drive)
            out = re.sub(r"[\\/]+".join(parts) + r"[\\/]+(?=[^\s\\/])", "", out, flags=re.I)
            if folder == cwd:  # the folder itself: its name
                out = re.sub(r"[\\/]+".join(parts[:-1]) + rf"[\\/]+(?={parts[-1]})", "", out, flags=re.I)
    return out


class NotNow(Exception):
    """It cannot begin yet; it stays due. Its words: why, for the user."""


class Stopped(Exception):
    """全部停下 came before its first words."""


class Runs:
    def __init__(self, sb, path, clock=time.time):
        self.sb, self.clock = sb, clock
        self.table = schedule.Timetable(path)
        self.starting: set[str] = set()  # between the due time and the first words: a line that opens takes seconds
        self.opening: set[str] = set()  # the conversations whose line is being closed and opened again for that
        self.tried: dict[str, float] = {}  # those that could not begin, and when: the others go first
        self.spent: dict[str, float] = {}  # what its conversation had cost before this run
        self.told = (0, False)  # what _look() was when the window was told last
        self.looked = clock()  # when tick() did so last
        self.ending = False  # the service is closing

    # ---------- the clock ----------

    def begin(self) -> None:
        """The service starts: a run that was going on when it ended has been cut off."""
        with self.table.lock:
            cut = [t for t in self.table.tasks.values() if t.running]
            for t in cut:
                t.last, t.running, t.unseen = {"due": t.running, "how": "cut", "why": "voice-claude 关掉了"}, 0.0, True
                t.on = t.goes_on
            if cut:
                self.table.save()

    def wait(self) -> float:
        """How long the ticker may sleep: to the second for the next task, and never longer than half a minute (the computer sleeps too,
        and its clock is put right)."""
        n = self.table.soonest(self.clock())
        return 30.0 if n is None else min(30.0, max(0.5, n - self.clock()))

    def tick(self) -> None:
        if self.ending:
            return
        schedule.ask_zone()
        if self.table.held:
            self.table.load()
            if self.table.held:
                return
            self.begin()
            self._changed()
        self.check()
        at_work, begun, self.looked = any(t.running and not self._waits(t) for t in self.table.all()), False, self.clock()
        due = self.table.due(self.looked)
        for t, at in sorted(due, key=lambda x: (not x[0].remind, self.tried.get(x[0].id, 0.0), x[1])):
            if t.remind:
                self._remind(t, at)
            elif t.running:
                if at > t.running and not t.waiting:
                    (self._after if self._waits(t) else self._skip)(t, at)
            elif at_work or begun:  # one after the other
                self._hold(t, NEXT if at_work else t.waiting or NEXT)
            else:
                begun = True
                self._begin(t, at)
        if self._look() != self.told:  # a time has been missed for good
            self._changed()

    def end(self) -> float:
        """The service ends: nothing begins any more. From the time this returns on it is the alarm's (alarm.py): what was still waiting,
        for the network, for its turn or for an answer of yours to its last run, has not been done."""
        with self.table.lock:
            self.ending = True
            return min([self.looked, *(at - 1 for _, at in self.table.due(self.looked))])

    def check(self, stopped: bool = False) -> None:
        """A run is over although nothing was said of it: stopped, its program gone, its conversation deleted. stopped: 全部停下, it does not
        wait for words of yours either."""
        for t in self.table.all():
            if t.running and t.id not in self.starting and not self._at_it(t, stopped):
                line = self.sb.lines.get(t.chat)
                self._over(t, *(("failed", "程序退出了") if line is not None and line.state == DEAD else ("stopped",)))

    def brake(self) -> None:
        """全部停下: what is due just now does not begin either."""
        with self.table.lock:
            due = [(t, at) for t, at in self.table.due(self.clock()) if not t.remind and not t.running]
            for t, at in due:
                t.seen, t.last, t.waiting = at, {"due": at, "how": "stopped"}, ""
                t.on = t.goes_on
            if due:
                self.table.save()
        if due:
            self._changed()

    def _line(self, t: Task):
        line = self.sb.lines.get(t.chat)
        return line if line is not None and line.state not in (DEAD, CLOSED) else None

    def about_to(self) -> bool:
        """Does one begin in a moment, by itself? It is being started (and not only tried again, for the network), or waits until you have done talking in its conversation (and not for
        your answer to a question there)."""
        return bool(self.starting - self.tried.keys()) or any(t.waiting == TALKING and not ((line := self._line(t)) and line.in_turn) for t in self.table.all())

    def _at_it(self, t: Task, stopped: bool) -> bool:
        """Also when it has stopped at a step for what you have said meanwhile, which is on its way (behind your answer to a card, say)."""
        line = self._line(t)
        return line is not None and (line.at_it or not stopped and line.store.unfinished()
                                     and self.clock() - line.store.meta()["updated_at"] < LEAVE_BE)

    def _waits(self, t: Task) -> bool:
        line = self._line(t)
        return line is not None and line.state == WAITING

    def _hold(self, t: Task, why: str) -> None:
        """It stays due."""
        with self.table.lock:
            changed, t.running, t.waiting = t.waiting != why, 0.0, why
        if changed:
            self._changed()

    def _after(self, t: Task, due: float) -> None:
        """Its last run has a question for you: this time comes when that is over."""
        with self.table.lock:
            t.waiting = NEXT

    def _skip(self, t: Task, due: float) -> None:
        """It is still at its last run: this time is left out."""
        with self.table.lock:
            t.seen = due
            self.table.save()

    # ---------- a reminder: no model ----------

    def _remind(self, t: Task, due: float) -> None:
        with self.table.lock:
            t.seen, t.last, t.unseen, t.on = due, {"due": due, "how": "told"}, True, not t.once
            self.table.save()
        self.sb.emit("remind", self.card(t))
        self._changed()

    def card(self, t: Task) -> dict:
        return {"task": t.id, "text": t.what, "time": schedule.dated(t.last["due"])}

    def cards(self) -> list[dict]:
        """The reminders not acknowledged yet, for a window that has just connected."""
        return [self.card(t) for t in self.table.all() if t.remind and t.unseen]

    # ---------- a task for the model ----------

    def _begin(self, t: Task, due: float, asked: bool = False) -> None:
        with self.table.lock:
            if t.running or t.id in self.starting:  # 现在做 and the clock in the same moment
                return
            self.starting.add(t.id)
            t.running = due
        threading.Thread(target=self._go, args=(t, due, asked), daemon=True, name=f"task-{t.id}").start()

    def _go(self, t: Task, due: float, asked: bool) -> None:
        how, why = "", ""
        try:
            try:
                self._start(t, due, asked)
            except NotNow as e:
                self.tried[t.id] = self.clock()
                return self._hold(t, str(e))
            except Stopped:
                how = "stopped"
            except Exception as e:
                (log.warning if isinstance(e, RuntimeError) else log.exception)("task %s did not start: %s", t.id, e)
                how, why = "failed", str(e) or type(e).__name__
            self.tried.pop(t.id, None)
            if how:
                self._over(t, how, why, extra=asked and how == "failed")
        finally:
            self.starting.discard(t.id)  # last: until then the clock leaves it alone
        if not how:
            self._changed()

    def _at_rest(self, t: Task, asked: bool) -> tuple:
        """Its line and its record, if nobody is at it there: you may be talking, or have been a moment ago."""
        line = self._line(t)
        store = line.store if line else session_store.SessionStore(t.chat) if t.chat and session_store.session_file(t.chat).exists() else None
        yours = store is not None and bool(store.turns) and store.turns[-1]["id"] != t.turn
        if line is not None and (line.in_turn or line.rewinding) or yours and not asked and self.clock() - store.meta()["updated_at"] < LEAVE_BE:
            raise RuntimeError(BUSY) if asked else NotNow(TALKING)
        return line, store

    def _start(self, t: Task, due: float, asked: bool) -> None:
        """asked: 现在做. A no is told at once then, instead of being tried again."""
        sb, brakes, late = self.sb, self.sb.brake_gen, time.monotonic() + 30
        while (line := self._line(t)) is not None and line.state == STARTING and time.monotonic() < late:
            time.sleep(0.05)  # you have just clicked on its conversation, which is still being opened
        line, store = self._at_rest(t, asked)
        if not asked and sb._nudge_record(line):  # what you said there is recorded first
            raise NotNow(TALKING)
        meta = store.meta() if store else {}
        provider, cwd = meta.get("provider") or t.provider, meta.get("cwd") or t.cwd
        if not os.path.isdir(cwd):
            raise RuntimeError(f"文件夹不在了：{cwd}")
        st = sb.provider_status(provider)
        if not st.ok:
            raise RuntimeError(st.message)
        there, why = (True, "") if sb._own_route(st) else sb.reach(provider, sb.cfg)
        if not there:
            raise RuntimeError(why or "没有网络") if asked else NotNow(f"{why.split('：')[0].rstrip('。')}，连上就做" if why else NO_NET)
        if store is None:
            t.chat = "chat-" + uuid.uuid4().hex[:8]
        try:
            with sb.lock:
                line, _ = self._at_rest(t, asked)  # once more: the network may have taken a while
                self.opening.add(t.chat)
                if line is not None:
                    sb._close_line(line, "its task begins again")
                store = session_store.SessionStore(t.chat)  # as the line has left it
                title = store.meta()["title"] or t.title
                store.set_meta(title=title, cwd=cwd, provider=provider)
                store.set_session(None)
                store.set_plan("")
                store.start_over()  # the model begins with an empty head: what was said stays to read
                sb._make_room(keep=sb.active_id)
            line = sb.open_line(t.chat, title, cwd, "project", provider=provider)
            if line.state == DEAD:
                raise RuntimeError(line.start_error or "对话打不开")
            sb.emit("todos", {"line": t.chat, "turn": "", **line.store.steps()})  # the last run's list is gone from above the box
            if sb.brake_gen != brakes:
                raise Stopped
            self.spent[t.id] = line.store.spent_cny
            with self.table.lock:
                if self.ending:
                    raise NotNow(t.waiting)
                t.seen, t.waiting, t.turn = max(t.seen, due), "", "t" + uuid.uuid4().hex[:10]
                self.table.save()  # before it does anything: a crash does not make it do it twice
            r = sb.say(t.chat, t.what, t.turn, by_task=self._note(t, due, asked))
            if not r["ok"]:
                raise Stopped if r["message"] == STOPPED else RuntimeError(r["message"])
        finally:
            self.opening.discard(t.chat)

    def _note(self, t: Task, due: float, asked: bool) -> str:
        now = self.clock()
        out = (f"（定时任务 {t.id}，" + ("用户要现在做一次" if asked else f"{schedule.stamp(due)}到点，自己开始的，用户可能不在电脑前")
               + "。能自己定的自己定，做完直接给完整的结果，第一句就是结论。不能动桌面，不能定、改、删定时任务，不用写记录。"
               f"以后用户说要改这个任务：schedule_change，id 是 {t.id}。")
        if now - due > 600:
            out += f"现在才做，已经是 {schedule.stamp(now)}。"
        if t.result:
            out += f"\n上次（{schedule.stamp(t.result['due'])}）的结果：{t.result['text']}"
        return out + "）"

    def on_done(self, line, data: dict) -> None:
        """A turn of a conversation is over; with goes_on it is not the end of the work."""
        t = self.table.of_chat(line.id)
        if t is None or data.get("goes_on") or self.sb.stopping:  # cut off as the service ends: begin() says so
            return
        how = "asks" if data.get("kind") == "needs_you" else {"ok": "ok", "error": "failed"}.get(str(data.get("status")), "stopped")
        self._over(t, how, str(data.get("why") or data.get("last") or "") if how == "failed" else "", line.reply, self.sb._turn_now(line))

    def _over(self, t: Task, how: str, why: str = "", text: str = "", turn: str = "", extra: bool = False) -> None:
        """turn: the one that has just ended it ("" = none did): with words of yours in between it is not the one it began with.
        extra: 现在做 could not begin. A time that was due before stays due."""
        sb, line = self.sb, self.sb.lines.get(t.chat)
        with self.table.lock:
            due, before = t.running, self.spent.pop(t.id, None)
            if not due:  # told already
                return
            begun = line is not None and before is not None and line.store.get_turn(t.turn) is not None
            t.last = {"due": due, "how": how, "why": why[:200], "cny": line.store.spent_cny - before if begun else 0.0, "new": how == "failed" and not begun}
            if how in ("ok", "asks") and text.strip():
                t.result = {"due": due, "text": session_store.both_ends(text.strip(), RESULT)}
            if not extra:  # one that could not even begin is not tried again every half a minute
                t.seen, t.waiting = max(t.seen, due), ""
            t.running, t.on = 0.0, t.goes_on
            t.unseen = begun and how != "stopped" and t.chat != sb.active_id
            self._tidy(t)
            self.table.save()
        if line is not None:
            with sb.lock:  # an answer that ends with a question is no reason to keep the line: only one that is still open
                if line.state == WAITING and all(s["line"] != line.id or s["event"].is_set() for s in sb.pending.values()):
                    line.state = IDLE
            line.mark_read()  # kept in the timetable instead: the line may close
            sb._emit_line(line)
        sb.emit("task_over", {"task": t.id, "line": t.chat, "line_name": line.name if line else t.title, "turn": turn, "how": how,
                              "why": why, "text": text})
        self._changed()

    def _tidy(self, t: Task) -> None:
        """Lock held: a task for one time is gone from the list once it is done and you have seen it."""
        if t.once and not t.on and not t.unseen and not t.running and t.last.get("how") in ("ok", "asks", "told"):
            self.table.tasks.pop(t.id, None)

    def alone(self, line_id: str) -> bool:
        """A task is at work there by itself: what goes on now is not what you have just asked for."""
        t, line = self.table.of_chat(line_id), self.sb.lines.get(line_id)
        return t is not None and bool(t.running) and line is not None and (line_id in self.opening or t.turn == self.sb._turn_now(line))

    def running_in(self, line_id: str) -> str:
        t = self.table.of_chat(line_id)
        return t.id if t is not None and t.running else ""

    def looked_at(self, t: Task | None) -> None:
        """Its conversation was opened, or 知道了."""
        if t is None or not t.unseen:
            return
        with self.table.lock:
            t.unseen = False
            self._tidy(t)
            self.table.save()
        if t.remind:
            self.sb.emit("remind_over", {"task": t.id})
        self._changed()

    # ---------- set, changed, deleted: by the tools and by the page ----------

    def tool(self, line_id: str, path: str, d: dict) -> dict:
        if self.table.held:
            return {"ok": False, "message": HELD}
        try:
            if path == "schedule_list":
                return {"ok": True, "message": self.words() + (f"\nvoice-claude 关着的时候{'也做' if self.table.when_closed else '不做'}。" if self.table.tasks else "")}
            if self.sb.cfg.permissions.get("schedule") == "deny":
                return {"ok": False, "message": self.sb.gate(line_id, "schedule", "")[1]}
            if path == "schedule_create":
                return self.create(line_id, d)
            if (do := str(d.get("do") or "").strip().lower()) in CLOSED_TOO:
                return self.when_closed(CLOSED_TOO[do], line_id)
            which = str(d.get("id") or "").strip()
            t = self.table.find(which) if which else self.table.of_chat(line_id)
            if t is None:
                some = not which.isdigit() and sum(which in x.title for x in self.table.all()) > 1
                return {"ok": False, "message": ("要给 id：编号或名字。" if not which else "叫这个的不止一个，用编号。" if some else "没有这个定时任务。") + self.words()}
            return self.change(line_id, t, d)
        except ValueError as e:
            return {"ok": False, "message": f"{e}。没有改动。"}

    def _allowed(self, line_id: str, what: str, when: dict, cwd: str, remind: bool, old: Task | None = None) -> tuple[bool, str]:
        """Asked with the very words of the task, not with a name the model gave it. Reminders are not asked about."""
        if remind:
            return True, ""
        now, first = self.clock(), _briefly(what, cwd).rstrip("。.！!；;，,")
        said, n = schedule.words(when, now), schedule.upcoming(when, now)
        short = first if len(first) <= ALOUD else f"{first[:ALOUD]}……（一共 {len(what)} 字）"
        then = f"下一次是{schedule.moment(n, now)}。" if n and schedule.moment(n, now) != said else ""
        q = f"{said}：{short}"
        if old is not None:
            q = f"把「{old.title}」" + (f"改成{said}" if when != old.when else "要做的事改成") + (f"：{short}" if what != old.what else "")
        return self.sb.gate(line_id, "schedule", f"{q}。{then}可以吗？", f"要做的事：{' '.join(what.split())}\n文件夹：{cwd}")  # one line: nothing in it looks like ours

    def _check(self, when: dict, remind: bool, but: Task | None = None) -> None:
        most = schedule.MOST_REMINDERS_A_DAY if remind else schedule.MOST_A_DAY
        if len(when.get("times", ())) > most:
            raise ValueError(f"一天最多 {most} 次")
        if schedule.upcoming(when, self.clock()) is None:
            raise ValueError("时间已经过了")
        if (but is None or not but.on) and sum(x.on for x in self.table.all()) >= schedule.MOST:
            raise ValueError(f"已经有 {schedule.MOST} 个定时任务，先删掉几个")

    @staticmethod
    def _what(d: dict, remind: bool) -> str:
        what = re.sub(r"\n(?:[^\S\n]*\n)+", "\n\n", str(d.get("what") or "").strip())  # nothing stands below a screen of empty lines
        if len(what) > LONGEST:
            raise ValueError(f"what 最多 {LONGEST} 字，再长就写进文件，what 里写文件的全路径")
        return (_TOLD.sub("", what) or "时间到了") if remind and what else what

    def create(self, line_id: str, d: dict) -> dict:
        remind = bool(d.get("remind_only"))
        what = self._what(d, remind)
        if not what:
            raise ValueError("缺 what：到时候要做的事")
        when = schedule.parse(str(d.get("day") or ""), str(d.get("time") or ""), int(d.get("in_minutes") or 0), self.clock())
        self._check(when, remind)
        line = self.sb.lines.get(line_id)
        cwd = line.cwd if line and line.kind != "manager" else os.path.abspath(os.path.expanduser(self.sb.cfg.working_directory or "~"))
        title = " ".join(str(d.get("title") or _briefly(what, cwd)).split())[:20]
        same = next((t for t in self.table.all() if t.on and t.remind == remind and (t.what, t.when) == (what, when) and (remind or t.cwd == cwd)), None)
        if same:
            return {"ok": True, "message": f"已经有一样的了（编号 {same.id}）。"}
        ok, why = self._allowed(line_id, what, when, cwd, remind)
        if not ok:
            return {"ok": False, "message": why}
        self._check(when, remind)  # the answer may have taken a while
        now = self.clock()
        with self.table.lock:
            tid = str(max([int(x) for x in self.table.tasks] + [self.table.last_id]) + 1)
            self.table.last_id = int(tid)
            t = self.table.tasks[tid] = Task(tid, title, what, when, now, now, remind, cwd=cwd, provider=line.provider if line else self.sb.provider)
            kept = self.table.save()
        self._changed()
        return {"ok": True, "message": f"定好了（编号 {tid}）：{self._when(t)}。告诉用户下一次是什么时候"
                                       + ("。" if self.table.when_closed else f"，还有 voice-claude 要开着才会{'提醒' if remind else '做'}。")
                                       + ("" if kept else "没有写进文件，磁盘可能满了：关掉 voice-claude 就没了，也告诉用户。")}

    def _when(self, t: Task) -> str:
        now = self.clock()
        words, n = schedule.words(t.when, now), self.table.next(t, now)
        return words if n is None or t.once else f"{words}，下一次是{schedule.moment(n, now)}"

    def change(self, line_id: str, t: Task, d: dict) -> dict:
        do = str(d.get("do") or "").strip().lower()
        if do not in ("", "on", "off", "now", "skip", "delete"):
            raise ValueError("do 只有 on、off、now、skip、delete、closed_on、closed_off")
        now = self.clock()
        if do == "delete":
            ok, why = (True, "") if t.remind or not line_id else self.sb.gate(line_id, "schedule", f"要删掉定时任务「{t.title}」（{schedule.words(t.when, now)}），可以吗？")
            return self.delete(t) if ok else {"ok": False, "message": why}
        if do == "skip":
            return self.leave_out(t)
        day, at, mins = str(d.get("day") or "").strip(), str(d.get("time") or "").strip(), int(d.get("in_minutes") or 0)
        when = t.when
        if day or at or mins:
            if not mins and not at and "at" in t.when:
                raise ValueError("缺几点：time")
            when = schedule.parse(day or ("" if mins or "at" in t.when else schedule.days(t.when)), at or ("" if mins else ",".join(t.when["times"])), mins, now)
            if not t.once and ("at" in when or "date" in when):
                raise ValueError(f"「{t.title}」是{schedule.days(t.when)}的，这样改以后就没有了。只是这一次换个时间：用 schedule_create 另定一个一次的，"
                                 "原来的那次不要了就 do=skip。以后真的都不要了，先删掉它")
        what, title = self._what(d, t.remind) or t.what, " ".join(str(d.get("title") or "").split())[:20] or t.title
        on = {"on": True, "off": False}.get(do, t.on or when != t.when)
        timed = on and (when != t.when or not t.on)
        if timed:
            self._check(when, t.remind, t)
        elif t.once and what != t.what and not t.on and do != "now":
            raise ValueError("它只做一次，时间已经过了：给新的 day 和 time，或者 do=now")
        if what != t.what or when != t.when:
            ok, why = self._allowed(line_id, what, when, t.cwd, t.remind, t)
            if not ok:
                return {"ok": False, "message": why}
            if timed:
                self._check(when, t.remind, t)  # the answer may have taken a while
            if self.table.tasks.get(t.id) is not t:
                raise ValueError("它已经删掉了")
        elif do == "now":
            return self.run_now(t, line_id)
        renamed = title != t.title
        with self.table.lock:
            if when != t.when or on and not t.on:  # a time that went by while it was off, or before the change, is not made up for
                t.when, t.seen, t.waiting = when, self.clock(), ""
            if when != t.when or do == "on":
                t.skip = 0.0
            if not on:
                t.waiting = ""
            t.what, t.title, t.on = what, title, on
            self.table.save()
        if renamed and t.chat:
            self.sb.rename_chat(t.chat, title)
        self._changed()
        done = f"{t.title}：" + (self._when(t) if t.on else "关掉了") + "。"
        return {"ok": True, "message": done + (self.run_now(t, line_id)["message"] if do == "now" else "")}

    def leave_out(self, t: Task) -> dict:
        """明天那次不用了: the next one is left out (the one that waits just now, when there is one)."""
        now = self.clock()
        n = schedule.latest(t.when, max(t.seen, t.skip), now) or self.table.next(t, now)
        if not t.on or n is None or t.once:
            raise ValueError("它停着，没有下一次" if not t.on else "它只做一次：不要了就用 delete")
        with self.table.lock:
            t.skip, t.waiting = n, ""
            self.table.save()
        self._changed()
        return {"ok": True, "message": f"{t.title}：跳过{schedule.moment(n, now)}那次，再下一次是{schedule.moment(self.table.next(t, now), now)}。"}

    def run_now(self, t: Task, line_id: str = "") -> dict:
        if t.remind:
            return {"ok": False, "message": "这是提醒，到点才说。"}
        if t.running or t.id in self.starting:
            return {"ok": False, "message": "正在做。"}
        if line_id and line_id == t.chat:
            return {"ok": False, "message": "这就是它的对话，直接在这里做一遍。"}
        self._begin(t, self.clock(), asked=True)
        return {"ok": True, "message": f"{t.title}开始做了，在它自己的对话里，做完会告诉用户。"}

    def delete(self, t: Task) -> dict:
        """Its conversation stays; what it is doing just now goes on there as an ordinary turn."""
        with self.table.lock:
            self.table.tasks.pop(t.id, None)
            self.table.save()
        if t.remind and t.unseen:
            self.sb.emit("remind_over", {"task": t.id})
        self._changed()
        return {"ok": True, "message": f"删掉了：{t.title}。"}

    def when_closed(self, on: bool, line_id: str = "") -> dict:
        """voice-claude 关着的时候也做, for all of them. The entry in the Startup folder comes and goes with it, and only here. line_id: a
        conversation asks for it; that is put to the user whatever 权限 says about 定时任务. "" = your own click: told only what went wrong."""
        if self.table.held:
            return {"ok": False, "message": HELD}
        if on and line_id and not (self.table.when_closed and not alarm.not_registered()):
            answer = self.sb.ask_frontend(line_id, "schedule", "voice-claude 关着的时候，定时任务到点也自己打开来做，要加一个开机启动项，可以吗？", wait=True)
            if not answer:
                return {"ok": False, "message": self.sb._refused(answer)}
        with self.table.lock:
            before, self.table.when_closed = self.table.when_closed, on
            if not self.table.save():  # the alarm goes by the file
                self.table.when_closed = before
                return {"ok": False, "message": "没有改成：写不进文件，磁盘可能满了。"}
        try:
            alarm.register(on)
            why = alarm.not_registered() if on else ""
        except Exception as e:
            log.warning("the entry in the Startup folder: %s", e)
            why = f"开机启动项没有{'加上' if on else '去掉'}（{e}）"
        self._changed()
        said = "好了：voice-claude 关着的时候，定时任务" + ("到点前自己打开窗口来做，窗口最小化着，做完留着等用户看。电脑要开着、登录着，睡着时不做。" if on else "不做。")
        return {"ok": True, "problem": bool(why), "message": (said if line_id else "") + (f"{why}。" + (AFTER_LOGIN if on else "") if why else "")}

    def page(self, d: dict) -> dict:
        """A button or a switch of the page, or 知道了."""
        t, do = self.table.tasks.get(str(d.get("task") or "")), str(d.get("do") or "")
        if do in CLOSED_TOO:
            return self.when_closed(CLOSED_TOO[do])
        if t is None:
            return {"ok": False, "message": HELD if self.table.held else "这个任务已经不在了"}
        if do == "seen":
            self.looked_at(t)
            return {"ok": True, "message": ""}
        try:
            return self.change("", t, {"do": do})
        except ValueError as e:
            return {"ok": False, "message": str(e)}

    # ---------- shown and said ----------

    def _changed(self) -> None:
        self.told = self._look()
        self.sb.emit("tasks_changed", self.state())

    def _look(self) -> tuple[int, bool]:
        return self.bad(), any(t.running or t.waiting for t in self.table.all())

    def bad(self) -> int:
        """How many could not be done at all, or were missed, since you looked at the list: their conversations say nothing of it."""
        return sum(bool(t.last.get("new")) for t in self.table.all())

    def state(self) -> dict:
        """For the window: how many there are, how many are on, how many have gone wrong unseen, whether they are done with voice-claude
        closed as well and whether that has yet to be asked, and when there is something to do next (now, while one is at it or waits)."""
        now, tasks, closed = self.clock(), self.table.all(), self.table.when_closed
        return {"all": len(tasks) + len(self.table.others), "on": sum(t.on for t in tasks), "bad": self.bad(), "closed": bool(closed),
                "ask_closed": closed is None and not self.table.held and any(t.on for t in tasks),
                "next": now if any(t.running or t.waiting for t in tasks) else self.table.soonest(now) or 0}

    def startup(self) -> str:
        """What is wrong with the entry in the Startup folder, for the page; "" = nothing, or none is wanted."""
        why = alarm.not_registered() if self.table.when_closed else ""
        return why and f"{why}。{AFTER_LOGIN}"

    def look(self) -> list[dict]:
        """The rows, for the page: you see there what has gone wrong."""
        rows = self.rows()
        with self.table.lock:
            new = [t for t in self.table.tasks.values() if t.last.pop("new", False)]
            if new:
                self.table.save()
        if new:
            self._changed()
        return rows

    def rows(self) -> list[dict]:
        now, out = self.clock(), []
        for t in self.table.all():
            n = self.table.next(t, now)
            state = "等你回答" if t.running and self._waits(t) else "正在做" if t.running else t.waiting
            how, why = HOW.get(t.last.get("how"), ""), t.last.get("why")
            last = f"{schedule.moment(t.last['due'], now)}{how}" + (f"：{why}" if why else "") if how else ""
            out.append({"task": t.id, "title": t.title, "what": t.what, "when": schedule.words(t.when, now), "next": schedule.moment(n, now) if n else "",
                        "at": n or 0, "state": state, "last": last, "bad": t.last.get("how") in ("failed", "cut", "missed"), "cny": t.last.get("cny") or 0,
                        "on": t.on, "running": bool(t.running), "remind": t.remind, "once": t.once, "line": t.chat, "unseen": t.unseen})
        return sorted(out, key=lambda r: (not r["at"], r["at"]))

    def words(self) -> str:
        if self.table.held:
            return HELD
        rows, more = self.rows(), self.unreadable()
        if not rows:
            return "没有定时任务。" + more
        return f"有 {len(rows)} 个定时任务。" + "".join(
            f"\n{r['task']}. {'提醒：' if r['remind'] else ''}{r['title']}，{r['when']}" + ("" if r["on"] else "，停着")
            + (f"，下一次{r['next']}" if r["next"] and not r["once"] else "") + (f"，{r['state']}" if r["state"] else f"，{r['last']}" if r["last"] else "") + "。"
            for r in rows) + (more and "\n" + more)

    def unreadable(self) -> str:
        return f"还有 {len(self.table.others)} 个这一版读不懂，不会做，也没有动。" if self.table.others else ""
