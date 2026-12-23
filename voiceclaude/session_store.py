"""Unified cross-model session history, expandable tool-call records, and file diff / rollback snapshots.

Every line (whether powered by NativeSession [DeepSeek / Kimi / OpenAI Key], ClaudeSession, or CodexSession)
records turns into ~/.voice-claude/sessions/<line_id>.json so:
1. Switching providers/models never loses conversation continuity (export_handoff_context builds a clean summary
   or message history for the incoming engine).
2. Every tool call keeps its full arguments, output, status, and duration so the UI can expand details on click.
3. Every file edit/create/delete stores before/after snapshots and a unified diff so the user can inspect exact
   changes and roll back any turn or file across ANY provider (not just Claude Code).
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from . import paths

log = logging.getLogger(__name__)

MAX_SNAPSHOT_BYTES = 512 * 1024  # 512 KB cap per file snapshot to keep session JSON fast
MAX_TOOL_OUTPUT_CHARS = 8000
MAX_STORED_TURNS = 120


def sessions_dir() -> Path:
    d = paths.HOME_DIR / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_file(line_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (line_id or "default"))
    return sessions_dir() / f"{safe}.json"


def make_unified_diff(path: str, before: str | None, after: str | None, max_lines: int = 200) -> str:
    """Produce a readable unified diff between before and after file text."""
    b_lines = [] if before is None else before.splitlines(keepends=True)
    a_lines = [] if after is None else after.splitlines(keepends=True)
    from_name = "/dev/null" if before is None else f"a/{Path(path).name}"
    to_name = "/dev/null" if after is None else f"b/{Path(path).name}"
    diff = list(difflib.unified_diff(b_lines, a_lines, fromfile=from_name, tofile=to_name, n=3))
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"\n...（共省略 {len(diff) - max_lines} 行 diff）\n"]
    return "".join(diff)


def read_text_snapshot(path: str | Path) -> tuple[bool, str | None]:
    """Return (exists, text_or_None). Binary or oversized files return (True, None)."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return False, None
    try:
        if p.stat().st_size > MAX_SNAPSHOT_BYTES:
            return True, None
        raw = p.read_bytes()
        if b"\x00" in raw[:4096]:
            return True, None
        return True, raw.decode("utf-8", errors="replace")
    except OSError:
        return True, None


class SessionStore:
    """Persistent unified session ledger for one line (project / scratch / manager)."""

    def __init__(self, line_id: str, path: Path | None = None):
        self.line_id = line_id
        self.path = path or session_file(line_id)
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                d = json.loads(self.path.read_text("utf-8"))
                if isinstance(d, dict) and isinstance(d.get("turns"), list):
                    return d
            except (OSError, json.JSONDecodeError):
                log.warning("session store unreadable (%s); starting fresh", self.path)
        now = time.time()
        return {
            "line_id": self.line_id, "version": 1, "title": "", "cwd": "", "provider": "",
            "created_at": now, "updated_at": now, "turns": [],
        }

    def set_meta(self, *, title: str | None = None, cwd: str | None = None, provider: str | None = None) -> None:
        changed = False
        if title is not None and self.data.get("title") != title:
            self.data["title"] = title
            changed = True
        if cwd is not None and self.data.get("cwd") != cwd:
            self.data["cwd"] = cwd
            changed = True
        if provider is not None and self.data.get("provider") != provider:
            self.data["provider"] = provider
            changed = True
        if changed:
            self.save()

    def meta(self) -> dict[str, Any]:
        return {
            "line_id": str(self.data.get("line_id") or self.line_id),
            "title": str(self.data.get("title") or ""),
            "cwd": str(self.data.get("cwd") or ""),
            "provider": str(self.data.get("provider") or ""),
            "created_at": float(self.data.get("created_at") or self.data.get("updated_at") or 0),
            "updated_at": float(self.data.get("updated_at") or 0),
            "turn_count": len(self.turns),
        }

    def save(self) -> None:
        self.data["updated_at"] = time.time()
        if len(self.data["turns"]) > MAX_STORED_TURNS:
            self.data["turns"] = self.data["turns"][-MAX_STORED_TURNS:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)

    @property
    def turns(self) -> list[dict[str, Any]]:
        return self.data["turns"]

    def begin_turn(self, user_text: str, *, provider: str = "", model: str = "", turn_id: str = "") -> dict[str, Any]:
        tid = turn_id or ("t" + uuid.uuid4().hex[:10])
        if user_text.strip() and (not self.data.get("title") or self.data.get("title") == "新对话"):
            first_line = " ".join(user_text.strip().splitlines()[0].split())
            self.data["title"] = first_line[:28] + ("…" if len(first_line) > 28 else "")
        if provider:
            self.data["provider"] = provider
        entry = {
            "id": tid,
            "timestamp": time.time(),
            "provider": provider,
            "model": model,
            "user": user_text,
            "assistant": "",
            "status": "running",
            "tools": [],
            "diffs": [],
        }
        self.turns.append(entry)
        self.save()
        return entry

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        for t in reversed(self.turns):
            if t.get("id") == turn_id:
                return t
        return None

    def latest_turn(self) -> dict[str, Any] | None:
        return self.turns[-1] if self.turns else None

    def record_tool_call(self, turn_id: str, *, tool_id: str = "", name: str, arguments: Any,
                         output: str = "", ok: bool = True, duration_ms: int = 0) -> dict[str, Any]:
        turn = self.get_turn(turn_id) or self.latest_turn()
        if turn is None:
            turn = self.begin_turn("")
        cid = tool_id or ("c" + uuid.uuid4().hex[:8])
        out_str = str(output or "")
        if len(out_str) > MAX_TOOL_OUTPUT_CHARS:
            out_str = out_str[:MAX_TOOL_OUTPUT_CHARS] + "\n…（输出已截断）"
        for existing in turn["tools"]:
            if existing.get("id") == cid:
                existing["output"] = out_str
                existing["ok"] = bool(ok)
                if duration_ms:
                    existing["duration_ms"] = int(duration_ms)
                self.save()
                return existing
        rec = {
            "id": cid,
            "name": name,
            "input": arguments,
            "output": out_str,
            "ok": bool(ok),
            "duration_ms": int(duration_ms),
            "timestamp": time.time(),
        }
        turn["tools"].append(rec)
        self.save()
        return rec

    def record_file_diff(self, turn_id: str, path: str, before: str | None, after: str | None) -> dict[str, Any]:
        turn = self.get_turn(turn_id) or self.latest_turn()
        if turn is None:
            turn = self.begin_turn("")
        action = "create" if before is None else ("delete" if after is None else "edit")
        diff_text = make_unified_diff(path, before, after)
        rec = {
            "id": "d" + uuid.uuid4().hex[:8],
            "path": os.path.abspath(path),
            "action": action,
            "before": before,
            "after": after,
            "diff": diff_text,
            "timestamp": time.time(),
        }
        turn["diffs"].append(rec)
        self.save()
        return rec

    def finish_turn(self, turn_id: str, assistant_text: str, status: str = "ok") -> None:
        turn = self.get_turn(turn_id) or self.latest_turn()
        if turn is None:
            return
        turn["assistant"] = assistant_text
        turn["status"] = status
        self.save()

    def truncate_before(self, turn_id: str) -> list[dict[str, Any]]:
        """Drop `turn_id` and every turn after it; return the dropped turns."""
        idx = next((i for i, t in enumerate(self.turns) if t.get("id") == turn_id), None)
        if idx is None:
            return []
        dropped = self.turns[idx:]
        del self.turns[idx:]
        self.save()
        return dropped

    def rollback_turn(self, turn_id: str | None = None, *, dry_run: bool = False) -> dict[str, Any]:
        """Restore files modified in `turn_id` (or the latest turn with diffs) to their `before` snapshots."""
        turn = self.get_turn(turn_id) if turn_id else next((t for t in reversed(self.turns) if t.get("diffs")), None)
        if turn is None or not turn.get("diffs"):
            return {"ok": False, "restored": [], "deleted": [], "skipped": [], "message": "这一轮没有可回滚的文件改动。"}
        restored: list[str] = []
        deleted: list[str] = []
        skipped: list[str] = []
        # Apply in reverse chronological order so multiple edits to the same file restore to the earliest `before`
        for d in reversed(turn["diffs"]):
            p = Path(d["path"])
            before = d.get("before")
            action = d.get("action")
            if dry_run:
                if action == "create":
                    deleted.append(str(p))
                elif before is not None:
                    restored.append(str(p))
                else:
                    skipped.append(str(p))
                continue
            try:
                if action == "create":
                    if p.exists():
                        p.unlink()
                    deleted.append(str(p))
                elif before is not None:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(before, encoding="utf-8")
                    restored.append(str(p))
                else:
                    skipped.append(str(p))
            except OSError as e:
                log.warning("rollback failed for %s: %s", p, e)
                skipped.append(str(p))
        parts = []
        if restored:
            parts.append(f"恢复 {len(restored)} 个文件")
        if deleted:
            parts.append(f"删除新建的 {len(deleted)} 个文件")
        if skipped:
            parts.append(f"跳过 {len(skipped)} 个文件")
        return {
            "ok": bool(restored or deleted),
            "turn_id": turn["id"],
            "restored": restored,
            "deleted": deleted,
            "skipped": skipped,
            "message": "，".join(parts) + "。" if parts else "没有改动需要回滚。",
        }

    def list_diffs(self, limit: int = 10) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for t in reversed(self.turns):
            for d in reversed(t.get("diffs") or []):
                out.append({
                    "turn_id": t["id"],
                    "diff_id": d["id"],
                    "path": d["path"],
                    "action": d["action"],
                    "diff": d["diff"],
                    "timestamp": d.get("timestamp", t.get("timestamp", 0)),
                })
                if len(out) >= limit:
                    return out
        return out

    def export_chat_messages(self, max_turns: int = 20, max_chars: int = 24000) -> list[dict[str, str]]:
        """Return OpenAI-style [{role, content}] messages for NativeSession resume or cross-model handoff."""
        msgs: list[dict[str, str]] = []
        total = 0
        for t in reversed(self.turns[-max_turns:]):
            if t.get("status") == "running":
                continue
            u = str(t.get("user") or "").strip()
            a = str(t.get("assistant") or "").strip()
            if not u and not a:
                continue
            chunk = len(u) + len(a)
            if total + chunk > max_chars and msgs:
                break
            if a:
                msgs.append({"role": "assistant", "content": a})
            if u:
                msgs.append({"role": "user", "content": u})
            total += chunk
        msgs.reverse()
        return msgs

    def export_handoff_context(self, max_turns: int = 8, max_chars: int = 8000) -> str:
        """Compact readable summary injected when switching providers (e.g. DeepSeek -> Codex -> Claude)."""
        msgs = self.export_chat_messages(max_turns=max_turns, max_chars=max_chars)
        if not msgs:
            return ""
        lines = ["以下是这条线路切换模型前的最近对话摘要（请无缝接着往下做，不要重复已完成的步骤）："]
        for m in msgs:
            who = "用户" if m["role"] == "user" else "助手"
            body = " ".join(m["content"].split())
            if len(body) > 600:
                body = body[:600] + "…"
            lines.append(f"- {who}：{body}")
        diffs = self.list_diffs(limit=5)
        if diffs:
            lines.append("最近改动的文件：" + "、".join(f"{Path(d['path']).name}({d['action']})" for d in diffs))
        return "\n".join(lines)

    def clear(self) -> None:
        self.data["turns"] = []
        self.save()

    def delete_file(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def list_all_sessions() -> list[dict[str, Any]]:
    """Return metadata for every persisted session JSON under ~/.voice-claude/sessions/."""
    d = sessions_dir()
    items: list[dict[str, Any]] = []
    for fp in d.glob("*.json"):
        try:
            raw = json.loads(fp.read_text("utf-8"))
            if not isinstance(raw, dict):
                continue
            lid = str(raw.get("line_id") or fp.stem)
            turns = raw.get("turns") if isinstance(raw.get("turns"), list) else []
            title = str(raw.get("title") or "")
            if not title and turns:
                first_u = str(turns[0].get("user") or "").strip()
                title = (" ".join(first_u.split())[:28]) if first_u else lid
            items.append({
                "line_id": lid,
                "title": title or lid,
                "cwd": str(raw.get("cwd") or ""),
                "provider": str(raw.get("provider") or ""),
                "created_at": float(raw.get("created_at") or raw.get("updated_at") or fp.stat().st_mtime),
                "updated_at": float(raw.get("updated_at") or fp.stat().st_mtime),
                "turn_count": len(turns),
            })
        except Exception:
            continue
    items.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
    return items
