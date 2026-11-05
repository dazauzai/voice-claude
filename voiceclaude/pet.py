"""The desktop pet: voice-claude's body on the desktop (docs/pet-design.md). A small
frameless window, always on top, showing the mascot: one body (assets/pet.png) with a face per state
(assets/pet/<face>.png, composed by scripts/mascot/make_pet_faces.py; a missing face is the base picture).

Four things, each with one job: her FACE says what the line is doing (the task and tool layers), her MOTION says
its relation to you (listening leans in, speaking nods), her PLACE says where the work is (home while you use the
computer, by the line's cursor while it drives the desktop, by the card while it waits for you), her BUBBLE says
the words (the sentence being heard right now, the question and how to answer, an error, a receipt), and a small
MARKER says whether it needs you (amber: your words; red: your permission, or something went wrong).

The mind is pet_state (pure, tested); this module is the window: it feeds events in and draws the Look out. Runs
inside the window's process as a Toplevel (no IPC); the window calls on_status / on_tool / on_text / on_ask /
on_done / on_play / on_speech_idle, go / home / show, click_through, say, status_words."""
from __future__ import annotations

import json
import logging
import math
import random
import sys
import time
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageTk

from . import paths, pet_state

log = logging.getLogger(__name__)

PICTURE = Path(__file__).resolve().parent / "assets" / "pet.png"
FACE_DIR = Path(__file__).resolve().parent / "assets" / "pet"
KEY = "#ff00fe"  # the colour Windows makes see-through
KEY_RGB = (255, 0, 254)
HEIGHT = 190  # the girl, in logical pixels
PAD = 40  # room around her for the tilt and the marker
TICK_MS = 80
MARKER_COLOURS = {"amber": "#E9A23B", "red": "#D9433B"}
BUBBLE_BG, BUBBLE_FG, BUBBLE_EDGE = "#FFFFFF", "#2F3F7A", "#3a4a8a"
BUBBLE_AFTER_SPEECH = 3.0  # the last sentence stays this long after it was heard
WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = 0x20, 0x80000, 0x08000000, 0x80


def place_file() -> Path:
    return paths.HOME_DIR / "pet.json"


def _load() -> dict:
    try:
        d = json.loads(place_file().read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(**changes) -> None:
    try:
        place_file().parent.mkdir(parents=True, exist_ok=True)
        place_file().write_text(json.dumps({**_load(), **changes}), "utf-8")
    except OSError:
        log.warning("pet.json not saved", exc_info=True)


def load_home() -> tuple[int, int] | None:
    d = _load()
    try:
        return int(d["x"]), int(d["y"])
    except (KeyError, TypeError, ValueError):
        return None


def save_home(x: int, y: int) -> None:
    _save(x=int(x), y=int(y))


def load_on() -> bool:
    """Whether the pet is shown (what you last chose; on at first)."""
    return bool(_load().get("on", True))


def save_on(on: bool) -> None:
    _save(on=bool(on))


def beside_cursor(x: int, y: int, w: int, h: int, sw: int, sh: int) -> tuple[int, int]:
    """Where the window goes to stand by a point at (x, y) without covering it: a body's width to the right and a
    button's height below (web buttons are wide and low: right under the cursor it still covered their lower
    half), flipped to the other side at the screen's edges."""
    px = x + 40
    py = y + 56
    if px + w > sw:
        px = x - w - 24
    if py + h > sh:
        py = y - h - 56
    return max(0, px), max(0, py)


def load_faces(base: Path = PICTURE, face_dir: Path = FACE_DIR) -> tuple[dict[str, Image.Image], tuple | None]:
    """Every face as an RGBA picture at the base's size (the base itself for faces that have no picture), and the
    mouth box (left, top, right, bottom) in the base's pixels, from clips.json; None when there is no sheet."""
    body = Image.open(base).convert("RGBA")
    faces = {name: body for name in pet_state.FACES}
    mouth = None
    try:
        clips = json.loads((face_dir / "clips.json").read_text("utf-8"))
    except (OSError, ValueError):
        return faces, mouth
    for name, spec in (clips.get("faces") or {}).items():
        try:
            im = Image.open(face_dir / spec["file"]).convert("RGBA")
            if im.size == body.size:
                faces[name] = im
        except (OSError, KeyError, TypeError):
            log.warning("pet face %s not loaded", name, exc_info=True)
    box = clips.get("mouth")
    if isinstance(box, list) and len(box) == 4 and "speaking" in (clips.get("faces") or {}):
        mouth = tuple(int(v) for v in box)
    return faces, mouth


def work_area(root: tk.Tk) -> tuple[int, int, int, int]:
    """The screen without the taskbar (left, top, right, bottom); the whole screen where that cannot be asked."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _ex_style(win: tk.Toplevel, add: int = 0, remove: int = 0) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        u = ctypes.windll.user32
        h = u.GetParent(win.winfo_id()) or win.winfo_id()
        style = u.GetWindowLongW(h, -20)
        u.SetWindowLongW(h, -20, (style | add) & ~remove)
    except Exception:
        log.warning("window style not set", exc_info=True)


class Bubble:
    """Her speech bubble: a small white window with navy text, never focused, placed by pet_state.bubble_place."""

    def __init__(self, root: tk.Tk):
        w = self.win = tk.Toplevel(root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.96)
        w.configure(bg=BUBBLE_EDGE)
        w.withdraw()
        self.label = tk.Label(w, text="", font=("Microsoft YaHei UI", 10), fg=BUBBLE_FG, bg=BUBBLE_BG, justify="left",
                              padx=10, pady=6)
        self.label.pack(padx=2, pady=2)
        self.shown = False
        self.kind = ""  # speech / ask / note
        self.until = 0.0  # 0: until replaced or hidden
        self._styled = False
        self._at = (-1, -1)

    def set(self, text: str, kind: str, until: float) -> None:
        self.label.config(text=pet_state.wrap(text))
        self.kind, self.until = kind, until
        if not self.shown:
            self.shown = True
            self.win.deiconify()
            self.win.after(50, self._style)
        self._at = (-1, -1)

    def hide(self) -> None:
        if self.shown:
            self.shown = False
            self.kind = ""
            self.win.withdraw()

    def _style(self) -> None:
        if not self._styled:
            self._styled = True
            _ex_style(self.win, add=WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)

    def size(self) -> tuple[int, int]:
        self.win.update_idletasks()
        return self.win.winfo_reqwidth(), self.win.winfo_reqheight()

    def move(self, x: int, y: int) -> None:
        if (x, y) != self._at:
            self._at = (x, y)
            self.win.geometry(f"+{x}+{y}")


class Pet:
    def __init__(self, root: tk.Tk, on_pat=None, picture: Path = PICTURE, face_dir: Path = FACE_DIR):
        self.root = root
        self.on_pat = on_pat or (lambda: None)
        self.win = tk.Toplevel(root)
        w = self.win
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-transparentcolor", KEY)
        w.configure(bg=KEY)
        w.withdraw()
        self.pack_name = ""  # the pet pack shown ("" = the bundled pet)
        self.frames: dict[tuple, ImageTk.PhotoImage] = {}
        self._load_pictures(picture, face_dir)
        self.canvas = tk.Canvas(w, width=self.W, height=self.H, bg=KEY, highlightthickness=0, cursor="hand2")
        self.canvas.pack()
        self.img = self.canvas.create_image(0, 0, anchor="nw")
        self.L = pet_state.Layers()
        self.look = pet_state.decide(self.L, 0.0)
        self.t = 0.0
        self.particles: list[list] = []
        self.shown = False
        self.away = False  # out on the desktop (by the cursor, by a card); home() brings it back
        self._through = False  # clicks go through it (while a line drives the desktop)
        self.avoid: tuple[int, int] | None = None  # the point the line is about to click: the bubble keeps away
        self.x = self.y = 0  # where it is
        self.tx = self.ty = 0  # where it is going
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        home = load_home()
        self.home_xy = home if home else (sw - self.W - 16, sh - self.H - 60)
        self.x, self.y = self.tx, self.ty = self.home_xy
        self._ox = self._oy = 0
        self._moved = False
        self._drag_dx = 0
        self.bubble = Bubble(root)
        self._speech_over_at = 0.0
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Enter>", lambda e: w.attributes("-alpha", 0.35))
        self.canvas.bind("<Leave>", lambda e: w.attributes("-alpha", 1.0))
        self._after = None

    def _load_pictures(self, picture: Path, face_dir: Path) -> None:
        faces, mouth = load_faces(picture, face_dir)
        body = faces["idle"]
        scale = min(HEIGHT / body.height, HEIGHT * 2 / body.width)
        size = (max(1, round(body.width * scale)), max(1, round(body.height * scale)))
        self.faces: dict[str, Image.Image] = {}
        for name, im in faces.items():
            g = im.resize(size, Image.LANCZOS)
            g.putalpha(g.getchannel("A").point(lambda v: 255 if v > 128 else 0))  # no half pixels on the key
            self.faces[name] = g
        self.girl = self.faces["idle"]
        self.mouth: tuple[Image.Image, tuple[int, int]] | None = None
        if mouth:
            l, t, r, b = (round(v * scale) for v in mouth)
            self.mouth = (self.faces["speaking"].crop((l, t, r, b)), (l, t))
        self.W, self.H = self.girl.width + 2 * PAD, HEIGHT + PAD + 20
        self.frames.clear()

    def load_pack(self, picture: Path, face_dir: Path, name: str = "") -> None:
        """Another pet pack, while shown: new body and faces, the window resized, the place kept."""
        self._load_pictures(picture, face_dir)
        self.pack_name = name
        self.canvas.config(width=self.W, height=self.H)
        self.canvas.delete("fx")

    # ---------- what the window says ----------

    def show(self, on: bool = True) -> None:
        if on and not self.shown:
            self.shown = True
            self.win.deiconify()
            self.win.geometry(f"+{self.x}+{self.y}")
            self._tick()
        elif not on and self.shown:
            self.shown = False
            if self._after:
                self.win.after_cancel(self._after)
                self._after = None
            self.win.withdraw()
            self.bubble.hide()

    def go(self, x: int, y: int, where: str = "target") -> None:
        """Stand beside the screen point (x, y): by the cursor before a click, by a card."""
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.tx, self.ty = beside_cursor(x, y, self.W, self.H, sw, sh)
        self.away = True
        self.L.space = where

    def home(self) -> None:
        self.tx, self.ty = self.home_xy
        self.away = False
        self.avoid = None
        self.L.space = "home"

    def click_through(self, on: bool) -> None:
        """While a line drives the desktop, clicks (its and yours) go through the pet and her bubble, whatever
        they stand on; afterwards she can be patted and dragged again. Windows only; a no-op elsewhere."""
        if sys.platform != "win32" or on == self._through:
            return
        self._through = on
        try:
            if on:
                _ex_style(self.win, add=WS_EX_TRANSPARENT | WS_EX_LAYERED)
                _ex_style(self.bubble.win, add=WS_EX_TRANSPARENT | WS_EX_LAYERED)
            else:
                _ex_style(self.win, remove=WS_EX_TRANSPARENT)
                _ex_style(self.bubble.win, remove=WS_EX_TRANSPARENT)
            self.win.attributes("-alpha", 0.6 if on else 1.0)
        except Exception:
            log.warning("pet click-through not set", exc_info=True)

    # ---------- events (Tk thread) ----------

    def _now(self) -> float:
        return time.monotonic()

    def on_status(self, word: str) -> None:
        self.L.status(word, self._now())
        if word.startswith("后台服务"):
            self.say(word, 4.0)

    def on_tool(self, name: str, x: int | None = None, y: int | None = None) -> None:
        self.L.tool(name, self._now())
        if x is not None and y is not None:
            self.avoid = (int(x), int(y))
            self.click_through(True)
            self.go(int(x), int(y))

    def on_text(self) -> None:
        self.L.text(self._now())

    def on_ask(self, question: str, kind: str) -> None:
        self.L.ask(kind, self._now())
        self.bubble.set(pet_state.ask_words(question, kind), "ask", 0.0)

    def on_done(self, status: str, last: str = "") -> None:
        self.L.done(status, self._now())
        self.click_through(False)
        if self.away:
            self.home()
        if self.bubble.kind == "ask":
            self.bubble.hide()
        if status != "ok":
            self.say(last or "这一轮出错了", 4.0)

    def on_play(self, text: str) -> None:
        """A sentence has just started to be heard."""
        self.L.speak(True)
        if self.bubble.kind != "ask":
            self.bubble.set(text, "speech", 0.0)

    def on_speech_idle(self) -> None:
        self.L.speak(False)
        self._speech_over_at = self._now()

    def say(self, text: str, seconds: float = 4.0) -> None:
        """A note in the bubble (a receipt, an error, a line's reminder) for `seconds`."""
        self.bubble.set(text, "note", self._now() + seconds)

    def status_words(self) -> str:
        words = pet_state.status_words(self.L, self._now(), self.shown)
        return f"桌宠包「{self.pack_name}」；{words}" if self.pack_name and self.shown else words

    def pat(self) -> None:
        self.L.pat(self._now())
        self._puff("♥", "#ff6b8a", 3)

    # ---------- the mouse ----------

    def _press(self, e):
        self._ox, self._oy, self._moved = e.x_root, e.y_root, False

    def _drag(self, e):
        dx, dy = e.x_root - self._ox, e.y_root - self._oy
        if abs(dx) + abs(dy) > 3:
            if not self._moved:
                self._moved = True
                self.L.carry(True)
            self._drag_dx = dx
            self.x, self.y = self.x + dx, self.y + dy
            self.tx, self.ty = self.x, self.y
            self.win.geometry(f"+{self.x}+{self.y}")
            self._ox, self._oy = e.x_root, e.y_root

    def _release(self, e):
        if self._moved:
            self.L.carry(False)
            self.home_xy = (self.x, self.y)  # where you put it is its home
            self.away = False
            self.L.space = "home"
            save_home(*self.home_xy)
        else:
            self.pat()
            self.on_pat()

    # ---------- drawing ----------

    def _frame(self, face: str, mouth_open: bool, sx: float, sy: float, angle: float, glow: float):
        key = (face, mouth_open, round(sx, 2), round(sy, 2), round(angle), round(glow, 1))
        if key not in self.frames:
            if len(self.frames) > 240:
                self.frames.clear()
            frame = Image.new("RGBA", (self.W, self.H), KEY_RGB + (255,))
            cx, feet = self.W / 2, self.H - 20
            if glow > 0:
                from PIL import ImageDraw
                d = ImageDraw.Draw(frame)
                rx, ry = self.girl.width * 0.55 * (1 + 0.05 * glow), 14
                d.ellipse((cx - rx, feet - ry, cx + rx, feet + ry), outline=(110, int(150 + 60 * glow), 140), width=3 + int(3 * glow))
            g = self.faces.get(face, self.girl)
            if mouth_open and self.mouth is not None and face != "speaking":
                g = g.copy()
                g.alpha_composite(self.mouth[0], self.mouth[1])
            g = g.resize((max(1, int(g.width * sx)), max(1, int(g.height * sy))), Image.LANCZOS)
            if angle:
                g = g.rotate(angle, resample=Image.BICUBIC, expand=True)
            g.putalpha(g.getchannel("A").point(lambda v: 255 if v > 128 else 0))
            frame.alpha_composite(g, (int(cx - g.width / 2), int(feet - g.height)))
            self.frames[key] = ImageTk.PhotoImage(frame.convert("RGB"))
        return self.frames[key]

    def _puff(self, text: str, colour: str, n: int = 1):
        for _ in range(n):
            self.particles.append([self.W / 2 + random.randint(-30, 30), self.H - 90 + random.randint(-20, 10), text, colour, 1.0])

    def _tick(self):
        if not self.shown:
            return
        self.t += TICK_MS / 1000
        t = self.t
        now = self._now()
        self.L.settle(now)
        look = self.look = pet_state.decide(self.L, now)
        # moving: ease towards the target
        if (self.x, self.y) != (self.tx, self.ty):
            dx, dy = self.tx - self.x, self.ty - self.y
            if abs(dx) + abs(dy) < 3:
                self.x, self.y = self.tx, self.ty
            else:
                self.x += int(dx * 0.25) or (1 if dx > 0 else -1 if dx < 0 else 0)
                self.y += int(dy * 0.25) or (1 if dy > 0 else -1 if dy < 0 else 0)
            self.win.geometry(f"+{self.x}+{self.y}")
        moving = (self.x, self.y) != (self.tx, self.ty)
        m = look.motion
        sx, sy, angle, glow = 1.0, 1.0, 0.0, 0.0
        mouth_open = False
        if moving and m != "carry":
            sy = 1.0 + 0.03 * math.sin(t * 14)
            angle = -4 if self.tx > self.x else 4
        elif m == "idle":
            sy = 1.0 + 0.012 * math.sin(t * 1.6)
            angle = 1.5 * math.sin(t * 0.6)
            if int(round(t / (TICK_MS / 1000))) % 150 == 0:
                self._puff("z", "#8aa3ff")
        elif m == "listen":
            glow = 0.55 + 0.45 * math.sin(t * 2.5)
            angle = -5 + 1.2 * math.sin(t * 2.5)
        elif m == "think":
            angle = 7 * math.sin(t * 0.9)
        elif m == "work":
            sy = 1.0 + 0.015 * math.sin(t * 6)
        elif m == "speak":
            b = abs(math.sin(t * 5))
            sy = 1.0 + 0.03 * b
            angle = 2.5 * math.sin(t * 2.5)
            mouth_open = int(t * 6) % 2 == 0
        elif m == "wave":
            angle = 6 * math.sin(t * 3)
            sy = 1.0 + 0.02 * abs(math.sin(t * 3))
        elif m == "still":
            sy = 1.0 + 0.008 * math.sin(t * 1.6)
        elif m == "stretch":
            k = min(1.0, (now - self.L.task_since) / 0.4)
            sy, sx = 1.0 + 0.06 * k, 1.0 - 0.02 * k
        elif m == "droop":
            angle, sy = -3.0, 0.97
        elif m == "pat":
            k = max(0.0, (self.L.temp_until - now) / pet_state.PAT_SECONDS)
            angle = 8 * k * math.sin(t * 18)
            sx, sy = 1.0 + 0.04 * k, 1.0 - 0.04 * k
        elif m == "carry":
            angle = -6 if self._drag_dx > 0 else 6 if self._drag_dx < 0 else 0
        self.canvas.itemconfigure(self.img, image=self._frame(look.face, mouth_open, sx, sy, angle, glow))
        self.canvas.delete("fx")
        if m == "think" and not moving and not self.bubble.shown:
            cx, cy = self.W - PAD - 10, 22
            self.canvas.create_oval(cx - 30, cy - 16, cx + 30, cy + 16, fill="white", outline=BUBBLE_EDGE, width=2, tags="fx")
            self.canvas.create_oval(cx - 38, cy + 18, cx - 31, cy + 25, fill="white", outline=BUBBLE_EDGE, width=2, tags="fx")
            self.canvas.create_text(cx, cy, text="·" * (1 + int(t * 2) % 3), font=("Microsoft YaHei", 15, "bold"), fill=BUBBLE_EDGE, tags="fx")
        if look.marker:  # by her head, top right
            r = 7 + 2 * abs(math.sin(t * 3))
            cx, cy = PAD + self.girl.width + 4, self.H - 20 - self.girl.height + 14
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=MARKER_COLOURS[look.marker], outline="white", width=2, tags="fx")
        alive = []
        for p in self.particles:
            p[1] -= 2.0
            p[0] += 0.8 * math.sin(p[1] / 8)
            p[4] -= 0.04
            if p[4] > 0:
                self.canvas.create_text(p[0], p[1], text=p[2], font=("Segoe UI Symbol", 10 + int(8 * p[4]), "bold"), fill=p[3], tags="fx")
                alive.append(p)
        self.particles = alive
        self._tick_bubble(look, now)
        self._after = self.win.after(TICK_MS, self._tick)

    def _tick_bubble(self, look: pet_state.Look, now: float) -> None:
        b = self.bubble
        if look.stale and not self.L.stale_said:
            self.L.stale_said = True
            self.say("等了两分钟没动静", 4.0)
        if b.shown:
            if b.kind == "ask" and self.L.task not in ("question", "approval"):
                b.hide()
            elif b.kind == "speech" and not self.L.speaking and now - self._speech_over_at >= BUBBLE_AFTER_SPEECH:
                b.hide()
            elif b.kind == "note" and b.until and now >= b.until:
                b.hide()
        if b.shown:
            bw, bh = b.size()
            top = self.y + self.H - 20 - self.girl.height  # her head, not the window's padding
            x, y = pet_state.bubble_place((self.x + PAD, top, self.girl.width, self.girl.height), (bw, bh),
                                          work_area(self.root), self.avoid if self.away else None)
            b.move(x, y)
