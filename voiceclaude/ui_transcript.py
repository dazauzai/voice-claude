"""The transcript side of the window (docs/architecture.md, "The window"): inserting lines, notes and cards,
scrolling and following, the rewind menu on your own sentences, the card of the question that waits for you, and the
font change. Mixed into App; separate because it is pure presentation: of the voice state machine it only calls
_settle, for a click on the card."""
from __future__ import annotations

import json
import logging
import threading
import time
import tkinter as tk
from pathlib import Path

from . import changed, opening, overlay as overlaymod, text as textmod
from .ui_theme import JOB_WORDS, ask_title, heard_suffix, is_ascii, key_name, parse_job_note, truncate_to_width, wrap_mode
from .ui_widgets import AnsweredCard, DockedCard, style_button
from .risk import LISTS
from .voice_asks import Ask, Given

log = logging.getLogger("voiceclaude.app")  # the window's logger: tests watch voiceclaude.app's log

class TranscriptMixin:
    """Everything that draws into self.textbox or the docked card; Tk thread only (the voice side reaches it through
    self.ui_q, see App._drain_ui)."""

    # ----- rewind: right-click one of your sentences → 从这里重来 -----
    def _mark_turn(self, line: str, turn: str, parts: list[str]) -> None:
        """Tie the transcript lines of a sent message (one, or the queued ones sent together) to its turn id. Lines
        still waiting in the queue are not part of it."""
        tb = self.textbox
        wanted = [t for t in parts if t.strip()]
        tag = f"turn:{line}:{turn}"
        self._turns[tag] = (line, turn, "\n".join(parts))
        tb.mark_set("from" + tag, "begins" if "begins" in tb.mark_names() else "end-1c")  # what the turn before it has still to say goes in front of this
        tb.mark_gravity("from" + tag, "left")
        r = tb.tag_ranges("you")
        ranges = [(str(r[i]), str(r[i + 1])) for i in range(0, len(r), 2)]
        for start, end in reversed(ranges):
            if not wanted:
                break
            body = tb.get(start, end)
            if body in wanted and not any(t.startswith("turn:") for t in tb.tag_names(start)):
                tb.tag_add(tag, start, end)
                wanted.remove(body)

    def _on_transcript_menu(self, event):
        idx = self.textbox.index(f"@{event.x},{event.y}")
        tag = next((t for t in self.textbox.tag_names(idx) if t in self._turns), None)
        if tag is None:
            return
        menu = tk.Menu(self.root, tearoff=0, font=self.theme.font("ctrl"))
        menu.add_command(label="从这里重来", command=lambda: self._rewind_to(tag))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _rewind_to(self, tag: str) -> None:
        """Back to just before that sentence; the sentence goes into the text box to change and send again."""
        line, turn, text = self._turns[tag]
        self._start_rewind(line, text, turn=turn)

    def _rewound_here(self, r: dict, text: str, here: bool = True) -> None:
        self._rewinding = False
        said = str(r.get("message") or "")
        if said and self.speaker is not None:
            self.speaker.say(said)
        back = str(r.get("text") or text)
        if not r.get("ok"):
            self._note(f"（{said or '没能撤回'}）")
        elif not here:
            self._note(f"（撤回的那句在另一条线上，没放进输入框：{back}）")
        elif back and not self.queued:  # nothing said meanwhile: the sentence comes back to be changed
            if self.typebox.put(back):
                self.typebox.text.focus_set()
            else:
                self._note(f"（输入框里有字，撤回的那句没放进去：{back}）")
        self._send_queued()

    # ----- scrolling -----
    def _on_scroll(self, first, last):
        self.scrollbar.set(first, last)
        if float(last) >= 0.999:
            self.follow = True
        self._show_back(not self.follow)

    def _user_yview(self, *args):
        """The scrollbar or the wheel moved the view: stop following until the bottom is reached again."""
        self.follow = False
        self.textbox.yview(*args)
        if self._at_bottom():
            self.follow = True
        self._show_back(not self.follow)

    def _at_bottom(self) -> bool:
        return self.textbox.yview()[1] >= 0.999

    def _show_back(self, show: bool):
        if show == self.back_shown:
            return
        self.back_shown = show
        if show:
            self.back_btn.place(in_=self.textbox, relx=1.0, rely=1.0, x=-self.theme.px(8), y=-self.theme.px(12), anchor="se")
            tk.Misc.tkraise(self.back_btn)  # Canvas.lift is tag_raise; this raises the widget itself
        else:
            self.back_btn.place_forget()

    def _to_latest(self):
        self.follow = True
        self.textbox.see("end")
        self._show_back(False)

    def _wheel(self, event):
        self._touched()  # the wheel is use too (this binding replaces the one in _bind_keys)
        w = self.root.winfo_containing(event.x_root, event.y_root)
        if w is not None and w.winfo_toplevel() is not self.root:
            return None  # a Combobox popdown: let it scroll its own list
        target = (self.settings_canvas if self.page == "settings" else self.access_page.canvas if self.page == "access"
                  else self.textbox)
        while w is not None:
            if self.card is not None and w is self.card:
                target = self.card.text
                break
            if w is self.panel and self.panel is not None:
                return "break"
            w = getattr(w, "master", None)
        if target is self.textbox:
            self._user_yview("scroll", int(-event.delta / 120) * 3, "units")
        else:
            target.yview_scroll(int(-event.delta / 120) * 3, "units")
        return "break"

    # ----- transcript insertion -----
    def _begin_insert(self, paragraph: bool = True) -> bool:
        self.textbox.configure(state="normal")
        if paragraph and self.textbox.compare("end-1c", "!=", "1.0"):
            self.textbox.insert("end", "\n")  # a new paragraph; the very first entry needs no blank line above
        return self.follow

    def _end_insert(self, follow: bool, entry: str = "other"):
        self._last_entry = entry
        self._trim_transcript()
        self.textbox.configure(state="disabled")
        if follow:
            self.textbox.see("end")

    def _insert_labelled(self, tag: str, label: str, body: str):
        follow = self._begin_insert()
        tb = self.textbox
        tb.insert("end", label + " ", tag + "_label")
        tb.insert("end", body, tag)
        self._set_wrap(body)
        self._end_insert(follow)

    def _column_px(self) -> int:
        """Width of the text column in pixels (the capped column until the Text has been laid out)."""
        w = self.textbox.winfo_width() - 2 * int(self.textbox.cget("padx"))
        return w if w > 50 else self.theme.col_max

    def _set_wrap(self, text: str):
        """Word wrap for the current (last) paragraph unless one of its tokens is too wide (see ui_theme.wrap_mode)."""
        tb = self.textbox
        start, end = tb.index("end-1c linestart"), tb.index("end-1c")
        tb.tag_remove("latin", start, end)
        if wrap_mode(text, self.theme.font("body").measure, self._column_px()) == "word":
            tb.tag_add("latin", start, end)

    def _insert_small(self, s: str, tag: str = "note"):
        follow = self._begin_insert()
        self.textbox.insert("end", s, tag)
        self._end_insert(follow)

    def _record_tool_event(self, data: dict) -> None:
        """Keep full tool call arguments so clicking a tool row in the transcript opens its details."""
        items = getattr(self, "_tool_records", None)
        if items is None:
            items = self._tool_records = {}
        order = getattr(self, "_tool_order", None)
        if order is None:
            order = self._tool_order = []
        tid = str(data.get("id") or f"tool_{len(order) + 1}")
        rec = {
            "id": tid,
            "name": str(data.get("name") or ""),
            "detail": str(data.get("detail") or ""),
            "input": data.get("input"),
            "output": "",
            "ok": None,
            "duration_ms": 0,
        }
        items[tid] = rec
        order.append(tid)
        self._last_tool_id = tid

    def _record_tool_result(self, data: dict) -> None:
        items = getattr(self, "_tool_records", None)
        if items is None:
            items = self._tool_records = {}
        tid = str(data.get("id") or getattr(self, "_last_tool_id", "") or "")
        rec = items.get(tid)
        if rec is None:
            rec = {"id": tid or "tool", "name": str(data.get("name") or ""), "detail": "", "input": data.get("input")}
            items[rec["id"]] = rec
        rec["output"] = str(data.get("output") or "")
        rec["ok"] = bool(data.get("ok", True))
        rec["duration_ms"] = int(data.get("duration_ms") or 0)

    def _show_tool_detail(self, tid: str) -> None:
        rec = (getattr(self, "_tool_records", None) or {}).get(tid)
        if not rec:
            return
        win = tk.Toplevel(self.root)
        win.title(f"工具详情 · {rec.get('name', '')}")
        win.geometry("620x460")
        txt = tk.Text(win, wrap="word", font=self.theme.font("code"), padx=10, pady=10)
        txt.pack(fill="both", expand=True)
        status = "执行中…" if rec.get("ok") is None else ("成功" if rec.get("ok") else "失败")
        dur = f" ({rec.get('duration_ms')} ms)" if rec.get("duration_ms") else ""
        inp_str = json.dumps(rec.get("input"), ensure_ascii=False, indent=2) if rec.get("input") is not None else rec.get("detail", "")
        txt.insert("end", f"工具: {rec.get('name')}\n状态: {status}{dur}\n\n=== 输入参数 ===\n{inp_str}\n\n=== 返回输出 ===\n{rec.get('output') or '（尚无输出或由内置引擎直接处理）'}\n")
        txt.configure(state="disabled")

    def _insert_diff_notice(self, data: dict) -> None:
        """Insert a clickable file-diff row in the transcript; clicking opens unified diff + rollback."""
        diffs = getattr(self, "_diff_records", None)
        if diffs is None:
            diffs = self._diff_records = {}
        did = f"diff_{len(diffs) + 1}"
        diffs[did] = dict(data)
        fname = Path(str(data.get("path") or "")).name or str(data.get("path") or "")
        action_word = {"create": "新建", "edit": "修改", "delete": "删除"}.get(str(data.get("action") or "edit"), "修改")
        moved = data.get("action") == "move"  # a whole list of files
        tag = f"diff_item:{did}"
        follow = self._begin_insert()
        cells = (data.get("told") or {}).get("says")
        self.textbox.insert("end", f"± {data.get('name')}  [清单 / 放回原处]" if moved else f"± {action_word} {fname}{f'：{cells}' if cells else ''}  [查看 Diff / 回滚]", ("tool", tag))
        self.textbox.tag_config(tag, underline=True)
        self.textbox.tag_bind(tag, "<Button-1>", lambda e, k=did: self._show_diff_viewer(k))
        self._end_insert(follow)

    def _insert_minutes(self, data: dict) -> None:
        self._insert_labelled("claude", "会议纪要", str(data.get("plain") or ""))

    def _insert_delivery(self, data: dict) -> None:
        """交付单, under the answer it belongs to: a click on a file opens it. A later one of the same work takes its place."""
        note, line, turn = data["note"], str(data.get("line") or ""), str(data.get("turn") or "")
        code = [r for r in note["files"] if r["code"]]
        rows = [(n, r["name"] if r["list"] else f"{r['name']}（{r['says']}）") for n, r in enumerate(note["files"]) if not r["code"] or len(code) == 1]
        more = len(rows) - 6 + note["more"]
        cells = {n: r["told"]["rows"] for n, r in enumerate(note["files"]) if r.get("told")}
        few = sum(map(len, cells.values())) <= 3  # (more of them stand with the row of the change)
        rows = [x for n, words in rows[:6] for x in ((n, words), *((None, changed.line(c)) for c in cells.get(n, ()) if few))] + ([(None, f"还有 {more} 个")] if more > 0 else []) + ([(None, f"代码和脚本 {len(code)} 个")] if len(code) > 1 else [])
        for before, k, left in (("", "undone", "没做成的还有 {} 件"), ("要核对：", "check", "要核对的还有 {} 处")):
            rows += [(None, before + x["text"]) for x in note[k][:6]] + ([(None, left.format(len(note[k]) - 6))] if len(note[k]) > 6 else [])
        tb, whole, entry, inner = self.textbox, f"delivery:{line}:{turn}", self._last_entry, True
        if old := tb.tag_ranges(whole):
            follow, at = self._begin_insert(paragraph=False), tb.index(old[0])
            tb.delete(old[0], old[-1])
        elif at := self._end_of(line, turn):
            follow = self._begin_insert(paragraph=False)
            tb.insert(at, "\n")
            at = tb.index(f"{at} +1c")
        else:
            follow, at, inner = self._begin_insert(), tb.index("end-1c"), False
        tb.mark_set("delivery", at)  # (moves along with what is written there)
        tb.insert("delivery", "交付单", ("tool", whole))
        for n, words in rows:
            tag = f"delivered:{line}:{turn}:{n}"
            tb.insert("delivery", "\n", ("tool", whole), words, ("tool", "slip", whole, tag) if n is not None else ("tool", "slip", whole))
            if n is not None:
                tb.tag_config(tag, underline=True)
                tb.tag_bind(tag, "<Button-1>", lambda e, n=n: threading.Thread(target=self._open_delivered, args=(line, turn, n), daemon=True).start())
        self._end_insert(follow, entry if inner else "other")

    def _end_of(self, line: str, turn: str) -> str:
        """Where in the transcript that which came of a turn ends: before the next sentence of its conversation; "" = at the end."""
        tb, tags = self.textbox, [t for t, (of, *_) in self._turns.items() if of == line]
        if (later := next(iter(tags[tags.index(f"turn:{line}:{turn}") + 1:]), None) if f"turn:{line}:{turn}" in tags else None) is None:
            return ""
        at, r = tb.index("from" + later), tb.tag_ranges(later)
        for start, end in reversed(list(zip(r[::2], r[1::2]))):
            if tb.compare(end, "==", at):  # (what was said while the turn ran may stand in the middle of its answer)
                at = tb.index(f"{start} linestart -1c")
        return at

    def _open_delivered(self, line: str, turn: str, n: int) -> None:
        try:
            r = self.client.delivered(line, turn, n)
            why = str(r.get("message") or "") or opening.open_file(str(r["path"]))
        except Exception as e:
            why = str(e)
        if why:
            self._note(f"（{why}）")

    def _show_diff_viewer(self, did: str) -> None:
        rec = (getattr(self, "_diff_records", None) or {}).get(did)
        if not rec:
            return
        win = tk.Toplevel(self.root)
        fname, moved = Path(str(rec.get("path") or "")).name, rec.get("action") == "move"
        win.title(str(rec.get("name")) if moved else f"文件改动 Diff · {fname}")
        win.geometry("700x520")
        top = tk.Frame(win, padx=10, pady=6)
        top.pack(fill="x")
        tk.Label(top, text=str(rec.get("path") or ""), anchor="w").pack(side="left", fill="x", expand=True)
        turn_id = str(rec.get("turn_id") or "")

        def _do_rollback():
            fn = getattr(self.client, "rollback_diffs", None)
            if fn is None:
                return
            btn.configure(state="disabled", text="正在放回…" if moved else "正在回滚…")

            def _go():
                try:
                    r = fn(line=self.client.active, turn_id=turn_id)
                except Exception as exc:
                    r = {"ok": False, "message": f"{'没有放回' if moved else '回滚失败'}：{exc}"}
                self.ui_q.put(("call", lambda: self._note(f"（{r.get('message', '')}）" if moved else f"（回滚：{r.get('message', '')}）")))
                words = ("已放回", "没有放回") if moved else ("已回滚", "回滚失败")
                self.ui_q.put(("call", lambda: btn.configure(state="normal", text=words[not r.get("ok")])))

            threading.Thread(target=_go, daemon=True, name="rollback-diff").start()

        btn = tk.Button(top, text="放回原处" if moved else "回滚此轮文件改动", command=_do_rollback)
        btn.pack(side="right")

        txt = tk.Text(win, wrap="none", font=self.theme.font("code"), padx=10, pady=8)
        txt.tag_config("add", foreground="#157347", background="#e9f7ef")
        txt.tag_config("del", foreground="#b02a37", background="#fdedec")
        txt.tag_config("hunk", foreground="#0a58ca")
        txt.pack(fill="both", expand=True)
        txt.insert("end", "分不清是谁改的，里面可能有你自己存的\n\n" if rec.get("yours") == "perhaps" else "")
        txt.insert("end", f"{words}\n\n" if (words := changed.text(rec.get("told") or {}, changed.MOST)) else "")
        for line in (str(rec.get("diff") or "（无文本差异）")).splitlines(keepends=True):
            t = None if moved else "hunk" if line.startswith("@@") else ("add" if line.startswith("+") and not line.startswith("+++") else ("del" if line.startswith("-") and not line.startswith("---") else None))
            txt.insert("end", line, t if t else ())
        txt.configure(state="disabled")

    def _insert_tool(self, s: str):
        """'· Bash  ls -F …' on one line, cut to the width; clicking opens full arguments and output."""
        rest = s[2:]
        name, _, arg = rest.partition(" ")
        arg = arg.strip().replace("\n", " ")
        if not is_ascii(name) or not arg:
            self._insert_small(s)
            return
        t = self.theme
        width = self.textbox.winfo_width() - 2 * int(self.textbox.cget("padx")) - t.px(2.2 * self.font_size) - t.px(8)
        if width < 80:
            width = t.px(300)
        head = f"· {name}  "
        font = t.font("code") if is_ascii(arg) else t.font("cap")
        arg = truncate_to_width(arg, font.measure, width - t.font("cap").measure(head))
        tid = getattr(self, "_last_tool_id", "")
        click_tag = f"tool_item:{tid}" if tid else ""
        follow = self._begin_insert()
        head_tags = ("tool", click_tag) if click_tag else "tool"
        arg_tags = ("tool", "tool_arg", click_tag) if (is_ascii(arg) and click_tag) else (("tool", "tool_arg") if is_ascii(arg) else head_tags)
        self.textbox.insert("end", head, head_tags)
        self.textbox.insert("end", arg, arg_tags)
        if click_tag:
            self.textbox.tag_bind(click_tag, "<Button-1>", lambda e, k=tid: self._show_tool_detail(k))
        self._end_insert(follow)

    def _insert_card(self, card: AnsweredCard):
        follow = self._begin_insert()
        tb = self.textbox
        tb.tag_add("card_line", "end-1c linestart")
        tb.window_create("end", window=card, padx=0, pady=0, stretch=0)
        self.answered.append(card)
        wrap = self.textbox.winfo_width() - 2 * int(self.textbox.cget("padx")) - self.theme.px(4)
        card.set_width(max(wrap, self.theme.px(200)))
        self._end_insert(follow)
        if len(self.answered) > 50:
            self._freeze_card(self.answered.pop(0))

    def _freeze_card(self, card: AnsweredCard):
        """An old answered card becomes plain text (embedded windows are the expensive part of a long transcript)."""
        try:
            idx = self.textbox.index(card)
        except tk.TclError:
            return
        self.textbox.delete(idx)
        self.textbox.insert(idx, card.as_text().replace("\n", " · "), "frozen")
        card.destroy()

    def _trim_transcript(self):
        tb = self.textbox
        if int(tb.index("end-1c").split(".")[0]) > 3000:
            doomed = [c for c in self.answered if tb.compare(tb.index(c), "<", "500.0")] if self.answered else []
            tb.delete("1.0", "500.0")
            for c in doomed:
                self.answered.remove(c)
                c.destroy()

    def _retag_queued(self, dropped: bool):
        tb = self.textbox
        for old, new in (("queued_label", "queued_dropped" if dropped else "you_label"),
                         ("queued", "queued_dropped" if dropped else "you")):
            ranges = tb.tag_ranges(old)
            for i in range(0, len(ranges), 2):
                tb.tag_remove(old, ranges[i], ranges[i + 1])
                tb.tag_add(new, ranges[i], ranges[i + 1])

    def _drop_pending(self):
        r = self.textbox.tag_ranges("pending")
        if r:
            self.textbox.delete(r[0], r[1])

    # ----- items from the voice side -----
    def _recent_add(self, who: str, s: str, extend: bool = False) -> None:
        """The overlay's few lines: a new entry, or (extend) more text on the last Claude entry."""
        if extend and self._recent and self._recent[-1][0] == "Claude":
            self._recent[-1][1] += s
        else:
            self._recent.append([who, s])
            del self._recent[:-overlaymod.MAX_LINES]
        if self.overlay is not None and self.overlay.shown:
            self.overlay.set_lines([tuple(e) for e in self._recent])

    def _handle_line(self, who: str, s: str):
        self._recent_add(who, s)
        if who == "你":
            if s.startswith("（排队）"):
                self._insert_labelled("queued", "你 · 排队", s[len("（排队）"):])
            else:
                self._insert_labelled("you", "你", s)
                if textmod.fixed_phrase(s) == "open_access":  # "打开接入页" is a window action, not a daemon one
                    self._open_access()
                    return True
            return
        self.textbox.configure(state="normal")
        self._retag_queued(False)
        self.textbox.configure(state="disabled")
        self._cont = False
        who = self._speaker()
        if s == "":
            self.textbox.mark_set("begins", "end-1c")  # the turn that _mark_turn names next
            self.textbox.mark_gravity("begins", "left")
            follow = self._begin_insert()
            self.textbox.insert("end", who + " ", "claude_label")
            self.textbox.insert("end", "…", "pending")
            self._end_insert(follow, "claude")
        else:
            self._insert_labelled("claude", who, s)
            self._last_entry = "claude"

    def _handle_append(self, s: str):
        self._recent_add("Claude", s, extend=True)
        cont = self._last_entry != "claude"  # a tool line came in between: continue on a new indented line
        follow = self._begin_insert(paragraph=cont)
        self._drop_pending()
        self.textbox.insert("end", s, "claude_cont" if cont or self._cont else "claude")
        self._cont = cont or self._cont
        self._set_wrap(self.textbox.get("end-1c linestart", "end-1c"))
        self._end_insert(follow, "claude")

    def _handle_note(self, s: str):
        now = time.monotonic()
        if s.startswith("后台服务断开了：") and s == self._last_note[0] and now - self._last_note[1] < 2.0:
            return  # _gone() repeats the same line on every tap after a disconnect; other repeats are real
        self._last_note = (s, now)
        self._recent_add("", s)
        if s == "不认识的短语 open_access":
            return  # the daemon does not know the phrase; the window opened the access page from the 你 line
        if s.startswith("（撤销了排队"):
            self.textbox.configure(state="normal")
            self._retag_queued(True)
            self.textbox.configure(state="disabled")
            self._insert_small(s)
        elif s.startswith("（紧急停止）"):
            self._estop_until = now + 3.0
            self._insert_small(s)
        elif s.startswith("——"):
            self._insert_small(s, "section")
        elif s.startswith("· "):
            self._insert_tool(s)
        elif parse_job_note(s):
            self._handle_job(*parse_job_note(s))
        elif s.startswith("出错："):
            self._insert_card(AnsweredCard(self.textbox, self.theme, "error", "出错了", "这一轮出错了，看一下屏幕。", s[3:].strip()))
        elif s.startswith("后台服务断开了："):
            reason = s[len("后台服务断开了："):].split("。")[0]
            if "已关闭" in reason:
                self._insert_labelled("notice", "通知", "后台服务已经关掉了。要再用，关掉这个窗口再打开。")
            else:
                self._insert_card(AnsweredCard(self.textbox, self.theme, "error", "出错了", "后台服务断开了，请关掉程序再打开。", reason))
        elif s.startswith("启动失败："):
            self._insert_card(AnsweredCard(self.textbox, self.theme, "error", "出错了", "启动失败", s[5:].strip()))
        elif s.startswith("（") or s.startswith("麦克风已切换到") or s.startswith("扬声器已切换到"):
            self._insert_small(s)
        else:
            self._insert_labelled("notice", "通知", s)

    def _handle_job(self, jid: str, state: str, note: str):
        job = self.jobs.setdefault(jid, {"id": jid, "started": time.time(), "note": ""})
        job["state"] = state
        if note:
            job["note"] = note
        if state != "running":
            job["ended"] = time.time()
        what = job.get("note") or jid
        self._insert_small(f"· 后台任务开始了：{what}" if state == "running"
                           else f"· 后台任务 {jid}（{what}）{JOB_WORDS.get(state, state)}")
        lines, active, name = self._lines_snapshot
        self._update_lines(lines, active, name)

    # ----- the questions that wait for you (voice_asks.py): one of them docked, the answered ones in the transcript -----
    def _asked(self, a: Ask) -> None:
        self.ui_q.put(("call", lambda: self._recent_add("", f"（{'申请' if a.kind == 'approve' else '问你'}）{a.question}")))

    def _ask_heard(self, a: Ask, text: str) -> None:
        said = f"听到「{text}」— {'就这么做' if a.action == 'plan' else '可以'}，还是改哪里？" if a.action in ("plan", *LISTS) else f"没听清「{text}」— 可以，还是不行？"
        self.ui_q.put(("call", lambda: self._card_says(a, said)))

    def _ask_over(self, a: Ask, given: Given | None) -> None:
        self.ui_q.put(("call", lambda: self._ask_done(a, given)))

    def _card_says(self, a: Ask, text: str) -> None:
        if self.card_info.get("ask") is a:
            self.card_info["override"] = text
            self._hint_shown = ()

    def _ask_done(self, a: Ask, given: Given | None) -> None:
        if given is None and not a.heard:
            return  # taken back before you knew of it
        words, severity = self._given_words(a, given)
        self._insert_card(AnsweredCard(self.textbox, self.theme, "question" if a.kind != "approve" else severity,
                                       ask_title(a.question, a.kind, "" if a.front else a.line_name), a.question, a.detail, words))

    def _given_words(self, a: Ask, given: Given | None) -> tuple[str, str]:
        """(the answered card's last line, its colour)"""
        if given is None:
            return ("后台服务断开了，算不行" if self.daemon_gone else "没有回答，算不行" if a.seconds else "不用回答了"), "no"
        if given.via == "stop":
            return "停下了，算不行", "no"
        if a.kind != "approve":
            how = {"typed": "你输入", "voice": "你说"}.get(given.via, "你答")
            picked = "、".join(a.options[i] for i in given.picked)
            return (f"你选了：{picked}" if picked else f"{how}：{given.text}") if given.yes else "你跳过了", "question"
        word, severity = ("可以", "ok") if given.yes else ("不行", "no")
        if given.via == "typed":
            return f"你输入：{given.said}", severity
        if given.via == "key":
            return f"你按了{key_name(self.cfg.send_key if given.yes else self.cfg.hotkey)}，算{word}", severity
        if given.via == "button":
            return f"你点了：{a.always}" if given.always else f"你点了「{word}」", severity
        return f"你说：{word}" + heard_suffix(given.said, word), severity

    def _card_buttons(self, a: Ask) -> list[tuple]:
        came = time.monotonic()

        def give(yes: bool, **how):
            if yes and time.monotonic() - came < self.TOO_SOON:
                return
            with self.lock:
                if a.id in self.asks:
                    self._focus_back()  # the click moved the focus here; typing must go back into the window you heard
                    self._settle(a, yes, via="button", **how)
        if a.kind == "approve":
            always = [(a.always, lambda: give(True, always=True), "secondary")] if a.always else []
            return [("可以", lambda: give(True), "primary"), *always, ("不行", lambda: give(False), "secondary")]
        if a.action == "plan":
            return [("就这么做", lambda: give(True, text="就这么做"), "primary"), ("算了", lambda: give(True, text="算了"), "secondary")]
        picked: list[int] = []

        def toggle(i: int):
            (picked.remove if i in picked else picked.append)(i)
            style_button(self.card.buttons[i], self.theme, "primary" if i in picked else "secondary")
        numbers = [(str(i + 1), (lambda i=i: toggle(i)) if a.many else (lambda i=i: give(True, picked=[i])), "secondary") for i in range(len(a.options))]
        done = [("确定", lambda: give(True, picked=sorted(picked)) if picked else None, "primary")] if a.many else []
        return [*numbers, *done, ("跳过", lambda: give(False), "secondary")]

    def _dock(self, a: Ask | None) -> None:
        """This question's card on the dock, instead of the one that is there."""
        if self.card is not None:
            self.card.destroy()
            self.dock.pack_forget()
        self.card, self.card_info, self._hint_shown = None, {}, ()
        if a is None:
            return
        self._remember_front()
        detail = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(a.options)) or a.detail
        self.card = DockedCard(self.dock, self.theme, a.kind, ask_title(a.question, a.kind, "" if a.front else a.line_name), a.question, detail,
                               self._card_buttons(a), a.seconds)
        self.card_info = {"ask": a, "front": a.front, "override": "", "started": time.monotonic(), "box_text": self.typebox.value().strip(),
                          "composing": self.typebox.composing()}
        self.card.pack(fill="x")
        self.dock.pack(side="bottom", fill="x", padx=self._col_extra, pady=(self.theme.px(8), 0), before=self.card_frame)
        self.card.fit_height(int(self.root.winfo_height() * 0.45))
        self.card.set_remaining(a.seconds)
        if self.page != "transcript" and a.listening:
            self._show_page("transcript")

    def _tick_card(self):
        with self.lock:  # the one that has the voice; else what the conversation in front waits with; else the oldest
            waiting = list(self.asks.values())
            a = self.approval or next((x for x in waiting if self._in_front(x)), None) or next(iter(waiting), None)
        if a is not self.card_info.get("ask") or a is not None and a.front != self.card_info["front"]:
            self._dock(a)
        if self.card is None:
            return
        self.typebox.poll()
        self.card.set_foot(self._hint_shown[0] if self._hint_shown and (a is self.approval or self.card_info["override"]) else "")
        self.card.set_remaining(max(0.0, a.expires - time.time()))
        if not self.card_info.get("fitted") and self.card.text.winfo_width() > 1:
            self.card_info["fitted"] = True
            self.card.fit_height(int(self.root.winfo_height() * 0.45))
            if self.follow:
                self.textbox.see("end")

    # ----- fonts -----
    def _apply_font(self):
        t = self.theme
        t.set_size(self.font_size)
        t.apply_ttk_style()
        self._configure_tags()
        if not self._aside:  # shrunk to the corner: the normal minimum comes back with _come_back
            self.root.minsize(t.min_w, t.min_h)
        self.band.configure(height=t.bar_h)
        self.orb.resize()
        self.chip.set(self.chip.name, self.chip.badge, self.chip.badge_kind, dark=self.chip.dark)
        self.hint_row.configure(height=t.hint_h)
        for b in (self.btn_tap, self.btn_conv, self.btn_mute, self.btn_settings):
            b.configure(highlightthickness=t.px(2))
        if self._area_ready:
            self._rebuild_settings_area()
        lines, active, name = self._lines_snapshot
        self.left.update_rows(lines, active, self.jobs)
        self._band_shown = ()
        self._hint_shown = ()
        self.textbox.configure(padx=t.px(12))
        if self.textbox.winfo_width() > 1:
            self._fit_columns(self.textbox.winfo_width())
