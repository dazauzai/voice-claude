"""Topmost desktop approvals and progress. Keep all Tk objects on one UI thread."""
import ctypes
import logging
import os
import queue
import threading
import time

from . import testing


class DesktopNotice:
    def __init__(self, answer):
        self.answer = answer
        self.events = queue.SimpleQueue()
        self.thread = None
        self.lock = threading.Lock()

    def post(self, kind, data):
        if os.name != "nt" or testing.under_test_runner():
            return
        self.events.put((kind, data))
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True, name="desktop-notices")
                self.thread.start()

    def _run(self):
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            requests, progress = {}, {}
            panel, showing = None, None

            def decide(request, yes):
                nonlocal panel
                if requests.pop(request, None) is not None:
                    panel.destroy()
                    panel = None
                    self.answer(request, yes)

            def render(key, title, text, detail):
                nonlocal panel
                panel = tk.Toplevel(root)
                panel.withdraw()
                panel.title("voice-claude · 后台桌面")
                panel.attributes("-topmost", True)
                panel.configure(bg="#172535", padx=16, pady=12)
                tk.Label(panel, text=title, font=("Microsoft YaHei UI", 10, "bold"), anchor="w",
                         fg="#8de2cf", bg="#172535", wraplength=340).pack(fill="x")
                tk.Label(panel, text=text, justify="left", wraplength=340, anchor="w", fg="white",
                         bg="#172535", font=("Microsoft YaHei UI", 10)).pack(fill="x", pady=6)
                if key[0] == "ask":
                    request = key[1]
                    if detail:
                        box = tk.Text(panel, width=46, height=5, wrap="char", relief="flat")
                        box.insert("1.0", detail)
                        box.configure(state="disabled")
                        box.pack(fill="x", pady=6)
                    panel.protocol("WM_DELETE_WINDOW", lambda: decide(request, False))
                    tk.Button(panel, text="拒绝", width=12, command=lambda: decide(request, False)).pack(side="left")
                    tk.Button(panel, text="仅允许这次", width=14, command=lambda: decide(request, True)).pack(side="right")
                else:
                    panel.overrideredirect(True)
                    panel.attributes("-alpha", 0.94)
                panel.update_idletasks()
                panel.geometry(f"-18+{max(12, panel.winfo_screenheight() - panel.winfo_reqheight() - 88)}")
                if key[0] != "ask":
                    # The progress panel must neither steal keyboard focus nor intercept a click.
                    u = ctypes.windll.user32
                    hwnd = u.GetParent(panel.winfo_id()) or panel.winfo_id()
                    u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x20 | 0x80000)
                    u.SetWindowDisplayAffinity(hwnd, 0x11)  # omit from captures when supported
                panel.deiconify()

            def poll():
                nonlocal showing, panel
                now = time.monotonic()
                while not self.events.empty():
                    kind, d = self.events.get()
                    if kind == "ask":
                        requests[d.id] = d
                    elif kind == "close":
                        requests.pop(d, None)
                    else:
                        progress[d["line"]] = (d, now + (1.2 if d.get("done") else 12))
                for line, (_, until) in list(progress.items()):
                    if until <= now:
                        del progress[line]
                item = None
                if requests:
                    a = next(iter(requests.values()))
                    item = (("ask", a.id), "后台桌面申请 · " + a.line_name, a.question, a.detail)
                elif progress:
                    d, _ = max(progress.values(), key=lambda v: v[0]["at"])
                    label = "已结束" if d.get("done") else "执行中"
                    item = (("step", d["line"], d["at"]), f'{d["name"]} · {label} {d["step"]}/{d["total"]}', d["text"], "")
                key = item[0] if item else None
                if showing != key:
                    if panel:
                        panel.destroy()
                        panel = None
                    if item:
                        render(*item)
                    showing = key
                root.after(60, poll)

            poll()
            root.mainloop()
        except Exception:
            logging.getLogger(__name__).exception("desktop popup unavailable; approval card remains available")
