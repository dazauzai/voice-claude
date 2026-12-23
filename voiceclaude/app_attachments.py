"""The window's attachments: files you drop on it, paste into it or take from the clipboard by voice wait in a
row above the text box and go out with the next thing you say, as paths (attachments.py). Mixed into App."""
from __future__ import annotations

import logging
import os
import tkinter as tk

from . import attachments, testing
from .ui_theme import COLORS

log = logging.getLogger("voiceclaude.app")


class AttachmentsMixin:
    """Needs: self.root, self.lock, self.ui_q, self.typebox, self.theme, self.speaker, self._note, self.pages."""

    def _init_attachments(self) -> None:
        self.attachments: list[str] = []  # waiting for the next turn; guarded by self.lock
        self._attach_row: tk.Frame | None = None
        self._drop_target = None

    # ---------- the row above the text box ----------

    def _build_attach_row(self, page: tk.Frame) -> None:
        """Packed after the type box (both side=bottom), so it sits above it; shown only while something waits."""
        self._attach_row = tk.Frame(page, bg=COLORS["bg_card"])
        self._init_attachments() if not hasattr(self, "attachments") else None
        box = self.typebox.text
        box.bind("<Control-v>", self._on_paste)
        box.bind("<Control-V>", self._on_paste)
        box.bind("<Shift-Insert>", self._on_paste)
        self.root.bind("<Control-v>", lambda e: None if e.widget is box else self._on_paste(e), add="+")
        self.root.bind("<Control-V>", lambda e: None if e.widget is box else self._on_paste(e), add="+")

    def _refresh_attach_row(self) -> None:
        row = self._attach_row
        if row is None:
            return
        for w in row.winfo_children():
            w.destroy()
        with self.lock:
            files = list(self.attachments)
        if not files:
            row.pack_forget()
            return
        t, px = self.theme, self.theme.px
        for f in files:
            chip = tk.Frame(row, bg=COLORS["bg_base"], padx=px(8), pady=px(3))
            chip.pack(side="left", padx=(px(12), 0), pady=(px(6), 0))
            name = os.path.basename(f)
            tk.Label(chip, text=name if len(name) <= 28 else name[:13] + "…" + name[-12:], font=t.font("cap"),
                     bg=COLORS["bg_base"], fg=COLORS["text_primary"]).pack(side="left")
            x = tk.Label(chip, text="×", font=t.font("cap_bold"), bg=COLORS["bg_base"], fg=COLORS["text_secondary"], cursor="hand2")
            x.pack(side="left", padx=(px(6), 0))
            x.bind("<Button-1>", lambda e, path=f: self._remove_attachment(path))
        if not row.winfo_manager():
            row.pack(side="bottom", fill="x", before=self.typebox)

    # ---------- adding and removing ----------

    def _attach(self, files: list[str], via: str = "drop") -> list[str]:
        """Add existing files (deduplicated, at most MAX_FILES) to what goes out next; the ones added."""
        files = attachments.clean(files)
        added = []
        with self.lock:
            for f in files:
                if f not in self.attachments and len(self.attachments) < attachments.MAX_FILES:
                    self.attachments.append(f)
                    added.append(f)
        if added:
            log.info("attached (%s): %s", via, "; ".join(added))
        self.ui_q.put(("call", self._refresh_attach_row))
        return added

    def _remove_attachment(self, path: str) -> None:
        with self.lock:
            if path in self.attachments:
                self.attachments.remove(path)
        self._refresh_attach_row()

    def _take_attachments(self) -> list[str]:
        """Lock held or not: the waiting files, and the row emptied (from the Tk thread, later)."""
        with self.lock:
            files, self.attachments = self.attachments, []
        if files:
            self.ui_q.put(("call", self._refresh_attach_row))
        return files

    def _attach_from_clipboard(self, spoken: bool = False) -> None:
        """看我剪贴板 / Ctrl+V: files or a picture from the clipboard join the next turn; said back when spoken."""
        files, text = attachments.read_clipboard()
        if not files:
            why = "剪贴板里是文字，直接粘贴进输入框就行" if text else "剪贴板里没有文件或图片"
            self._note(f"（{why}）")
            if spoken:
                self.speaker.say(why)
            return
        added = self._attach(files, via="clipboard")
        said = attachments.spoken_summary(added) if added else "这几个已经附上了"
        self._note(f"（{said}）")
        if spoken:
            self.speaker.say(said)

    def _on_paste(self, event):
        """Files or a picture in the clipboard become attachments; text pastes as usual (None lets Tk go on)."""
        try:
            files, _text = attachments.read_clipboard()
        except Exception as e:  # pragma: no cover
            log.warning("paste: %s", e)
            return None
        if not files:
            return None
        added = self._attach(files, via="paste")
        self._note("（" + (attachments.spoken_summary(added) if added else "这几个已经附上了") + "）")
        return "break"

    def _on_drop(self, files: list[str]) -> None:
        """From the window procedure (the Tk thread, inside a message): attach and say so in the transcript."""
        added = self._attach(files, via="drop")
        if added:
            self._note("（" + attachments.spoken_summary(added) + "）")
        elif files:
            self._note("（只能附文件，不能附文件夹）" if any(os.path.isdir(f) for f in files) else "（这几个已经附上了）")

    # ---------- drag and drop ----------

    def _install_drop_target(self) -> None:
        """Accept files dragged from Explorer onto the main window. Not under the test runner: the hook outlives a
        withdrawn test window badly."""
        if os.name != "nt" or testing.under_test_runner() or self._drop_target is not None:
            return
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            self._drop_target = attachments.DropTarget(hwnd, lambda files: self.root.after(0, self._on_drop, files))
        except Exception as e:
            log.warning("drop target not installed: %s", e)

    def _close_drop_target(self) -> None:
        if self._drop_target is not None:
            try:
                self._drop_target.close()
            except Exception:  # pragma: no cover
                pass
            self._drop_target = None

    # ---------- the line's `clipboard` tool ----------

    def _req_clipboard(self, args: dict) -> dict:
        """What the clipboard holds, for the model: files or a saved picture as paths to Read, text as text."""
        files, text = attachments.read_clipboard()
        if files:
            pics = [f for f in files if os.path.splitext(f)[1].lower() in attachments.IMAGE_SUFFIXES]
            what = "一张图，存成了" if len(files) == 1 and pics and files[0].startswith(str(attachments.clips_dir())) \
                else f"{len(files)} 个文件："
            return {"ok": True, "message": f"剪贴板里是{what}\n" + "\n".join(files) + "\n用读文件的工具打开。", "files": files}
        if text:
            shown = text if len(text) <= 4000 else text[:4000] + f"…（共 {len(text)} 字）"
            return {"ok": True, "message": "剪贴板里是文字：\n" + shown, "text": text}
        return {"ok": True, "message": "剪贴板是空的（没有文件、图片或文字）。", "files": []}
