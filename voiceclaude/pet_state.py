"""The desktop pet's mind (docs/pet-design.md): five layers of state, each moved by
its own events, and a decider that turns them into one Look per frame. Pure: no Tk, no clock of its own (every
call takes `now`), so all of it is table-tested.

Layers: task (what the line is doing), voice (its relation to you: listening / speaking), space (where it stands),
tool (which kind of tool, aggregated into a phase so a burst of Read/Grep/Bash does not flicker), temp (a patted or
carried moment laid over everything)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .ui_theme import is_desktop_tool

TASKS = ("idle", "thinking", "tool_running", "question", "approval", "done", "error")
SPACES = ("home", "target", "card", "hidden")
TOOL_KINDS = ("reading", "writing", "running", "browsing", "desktop", "other")
FACES = ("idle", "listening", "thinking", "reading", "writing", "running", "browsing", "desktop",
         "question", "approval", "done", "error", "patted", "carried")

DONE_SECONDS = 1.5  # the peace sign, then idle
ERROR_SECONDS = 1.5  # the dark face, then idle
PAT_SECONDS = 1.2
STALE_SECONDS = 120.0  # a tool phase with no event for this long: she goes back to "thinking" and says so
HOLD_SECONDS = 1.5  # a tool phase stays at least this long once shown
SWITCH_AFTER = 2  # another kind of tool, this many times in a row, takes over
SWITCH_SECONDS = 2.0  # or when it has been the latest for this long (a long command)

_READ = {"read", "grep", "glob", "ls", "find"}
_WRITE = {"edit", "write", "multiedit", "notebookedit"}
_RUN = {"bash", "powershell", "shell"}
_WEB = {"webfetch", "websearch"}


def tool_kind(name: str) -> str:
    """Which kind of work a tool name is: the phase (and face) it counts towards."""
    low = (name or "").strip().lower()
    if low in _READ:
        return "reading"
    if low in _WRITE:
        return "writing"
    if low in _RUN or "command" in low or low.endswith("_run") or low.startswith("run_"):
        return "running"
    if low in _WEB or "web" in low or "browser" in low or "navigate" in low or "fetch" in low:
        return "browsing"
    if is_desktop_tool(low):
        return "desktop"
    return "other"


class ToolPhase:
    """The tool kind she shows: the first tool of a turn sets it at once; the same kind never changes it; another
    kind takes over after SWITCH_AFTER calls in a row or SWITCH_SECONDS as the latest, and only once the shown
    phase has had its HOLD_SECONDS. A desktop tool always takes over at once (you are looking at the screen)."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.phase = ""
        self.since = 0.0
        self.last_at = 0.0
        self._other = ""
        self._other_n = 0
        self._other_since = 0.0

    def feed(self, name: str, now: float) -> str:
        kind = tool_kind(name)
        self.last_at = now
        if not self.phase or kind == "desktop":
            self._set(kind, now)
        elif kind == self.phase:
            self._other, self._other_n = "", 0
        elif kind == self._other:
            self._other_n += 1
        else:
            self._other, self._other_n, self._other_since = kind, 1, now
        return self.current(now)

    def current(self, now: float) -> str:
        if self._other and now - self.since >= HOLD_SECONDS and (
                self._other_n >= SWITCH_AFTER or now - self._other_since >= SWITCH_SECONDS):
            self._set(self._other, now)
        return self.phase

    def _set(self, kind: str, now: float) -> None:
        self.phase, self.since = kind, now
        self._other, self._other_n = "", 0


@dataclass
class Layers:
    task: str = "idle"
    task_since: float = 0.0
    mic: bool = False  # the window is listening to you
    speaking: bool = False  # a sentence is coming out of the speaker
    space: str = "home"
    temp: str = ""  # patted / carried
    temp_until: float = 0.0
    tools: ToolPhase = field(default_factory=ToolPhase)
    stale_said: bool = False  # the "等了两分钟没动静" bubble went out for this phase

    # ---------- events ----------

    def set_task(self, task: str, now: float) -> None:
        if task != self.task:
            self.task, self.task_since = task, now
            if task != "tool_running":
                self.tools.reset()
                self.stale_said = False

    def status(self, word: str, now: float) -> None:
        """The window's status words. Tool words (正在…) are ignored: tool events drive the tool layer."""
        w = word or ""
        if w.startswith(("在听", "录音中", "听着")):
            self.mic = True
        elif w == "空闲":
            self.mic = False
            self.set_task("idle", now)
        elif w.startswith(("思考中", "识别中", "正在写")):
            self.set_task("thinking", now)
        elif w.startswith("等你回答") and self.task not in ("question", "approval"):
            self.set_task("question", now)
        elif w.startswith("后台服务"):
            self.set_task("error", now)
        elif w.startswith("已紧急停止"):
            self.temp = ""
            self.set_task("idle", now)

    def tool(self, name: str, now: float) -> str:
        self.set_task("tool_running", now)
        return self.tools.feed(name, now)

    def text(self, now: float) -> None:
        """Reply text arriving: the tools are over for now, it is answering."""
        if self.task == "tool_running":
            self.set_task("thinking", now)

    def ask(self, kind: str, now: float) -> None:
        self.set_task("approval" if kind == "approve" else "question", now)

    def done(self, status: str, now: float) -> None:
        self.set_task("done" if status == "ok" else "error", now)

    def speak(self, on: bool) -> None:
        self.speaking = on

    def pat(self, now: float) -> None:
        self.temp, self.temp_until = "patted", now + PAT_SECONDS

    def carry(self, on: bool) -> None:
        self.temp = "carried" if on else ""

    def settle(self, now: float) -> None:
        """Time passing: done and error faces end, a pat ends."""
        if self.task == "done" and now - self.task_since >= DONE_SECONDS:
            self.set_task("idle", now)
        elif self.task == "error" and now - self.task_since >= ERROR_SECONDS:
            self.set_task("idle", now)
        if self.temp == "patted" and now >= self.temp_until:
            self.temp = ""

    @property
    def voice(self) -> str:
        return "speaking" if self.speaking else "listening" if self.mic else "silent"

    def stale(self, now: float) -> bool:
        return self.task == "tool_running" and now - self.tools.last_at >= STALE_SECONDS


@dataclass(frozen=True)
class Look:
    face: str
    motion: str  # idle / listen / think / speak / wave / still / stretch / droop / pat / carry / work
    marker: str  # "" / amber (waiting for your words) / red (waiting for your permission, or something went wrong)
    stale: bool = False


def decide(L: Layers, now: float) -> Look:
    """The one Look for this frame, by priority: a moment laid over everything; error; waiting for you; done; the
    tool phase; thinking; listening; idle. The voice layer never picks the face, only the motion."""
    speak = L.speaking
    if L.temp == "carried":
        return Look("carried", "carry", "")
    if L.temp == "patted":
        return Look("patted", "pat", "")
    if L.task == "error":
        return Look("error", "droop", "red")
    if L.task == "approval":
        return Look("approval", "speak" if speak else "still", "red")
    if L.task == "question":
        return Look("question", "speak" if speak else "wave", "amber")
    if L.task == "done":
        return Look("done", "stretch", "")
    if L.task == "tool_running":
        if L.stale(now):
            return Look("thinking", "speak" if speak else "think", "", stale=True)
        kind = L.tools.current(now)
        face = "thinking" if kind in ("other", "") else kind
        return Look(face, "speak" if speak else "work", "")
    if L.task == "thinking":
        return Look("thinking", "speak" if speak else "think", "")
    if speak:
        return Look("idle", "speak", "")
    if L.mic:
        return Look("listening", "listen", "")
    return Look("idle", "idle", "")


# ---------- words ----------

TASK_WORDS = {"idle": "闲着", "thinking": "在想", "question": "等你回答", "approval": "等你授权", "done": "刚做完", "error": "出错了"}
TOOL_WORDS = {"reading": "在看文件", "writing": "在改文件", "running": "在跑命令", "browsing": "在查网页", "desktop": "在操作桌面", "other": "在干活"}
SPACE_WORDS = {"home": "在家", "target": "在它的光标旁", "card": "在卡片旁", "hidden": "收起了"}


def status_words(L: Layers, now: float, shown: bool = True) -> str:
    """One line for pet("status"): where she is, what the line is doing, whether it is talking or listening."""
    if not shown:
        return "桌宠收起了"
    parts = ["桌宠" + SPACE_WORDS.get(L.space, "在家")]
    if L.task == "tool_running":
        parts.append(TOOL_WORDS.get(L.tools.current(now) or "other", "在干活"))
    else:
        parts.append(TASK_WORDS.get(L.task, "闲着"))
    if L.speaking:
        parts.append("在说话")
    elif L.mic:
        parts.append("在听你说")
    return " · ".join(parts)


def ask_words(question: str, kind: str) -> str:
    """What the bubble says while a question or an approval waits: the question, and how to answer."""
    q = " ".join((question or "").split())
    return f"{q}　{'说「可以」或「不行」' if kind == 'approve' else '直接说答案'}"


# ---------- the bubble's geometry ----------

LINE_CHARS = 36
MAX_LINES = 2


def wrap(text: str, per_line: int = LINE_CHARS, lines: int = MAX_LINES) -> str:
    """At most `lines` lines of `per_line` characters; the rest cut with …"""
    t = " ".join(str(text or "").split())
    out = [t[i:i + per_line] for i in range(0, len(t), per_line)]
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: per_line - 1] + "…"
    return "\n".join(out)


def bubble_place(pet: tuple[int, int, int, int], bubble: tuple[int, int], work: tuple[int, int, int, int],
                 avoid: tuple[int, int] | None = None, gap: int = 4) -> tuple[int, int]:
    """Where the bubble goes: above her head, centred; below her feet when the head touches the top of the work
    area; on the side away from `avoid` (the point the line is about to click) when she stands by one; always
    inside the work area (never over the taskbar)."""
    x, y, w, h = pet
    bw, bh = bubble
    left, top, right, bottom = work
    cx = x + w // 2
    bx = cx - bw // 2
    if avoid is not None:
        bx = cx if avoid[0] < cx else cx - bw
    by = y - bh - gap
    if by < top:
        by = y + h + gap
    bx = max(left, min(bx, right - bw))
    by = max(top, min(by, bottom - bh))
    return bx, by
