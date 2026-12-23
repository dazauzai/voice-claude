"""「都允许」: what one yes may cover for the rest of a conversation: the files of one folder, one command word for word,
one kind of desktop step. Deleting, sending, another Claude and voice-claude itself are asked about every time."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import paths, risk
from .config import PERMISSION_LABELS

FILES = {"native_write", "codex_edit"}
COMMANDS = {"native_shell", "background_job", "codex_shell", "ok_use_command"}
STEPS = {"screenshot", "click", "type", "hotkey", "scroll", "open_app"}
_AGAIN_IS_FINE = ("结束程序", "打开程序或窗口", "安装或卸载程序", risk.OVERWRITES)  # the same command once more does no more harm
_FOLDER_NAMES = {"desktop": "桌面", "documents": "文档", "downloads": "下载"}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(path)))


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _kept_out(folder: str) -> bool:
    """Where Windows, the programs and voice-claude itself live."""
    def under(*places: str) -> bool:
        return any(_inside(folder, _norm(p)) for p in places if p)
    if under(str(paths.SCRATCH_DIR)):
        return False
    if under(str(paths.HOME_DIR), str(paths.REPO_DIR)):
        return True
    return under(*(os.environ.get(v, "") for v in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"))) \
        and not under(tempfile.gettempdir())


def _wide(folder: str) -> bool:
    """A folder that holds everything a person has: a yes for one file in it must not cover what lies deeper."""
    home = _norm("~")
    return os.path.dirname(folder) == folder or folder == home or os.path.dirname(folder) == home and (
        os.path.basename(folder) in _FOLDER_NAMES or os.path.basename(folder).startswith("onedrive")) or _inside(home, folder)


def _changed(facts: dict) -> list[str]:
    """The files of a change that a folder's yes could cover; [] when one of them would be deleted."""
    changes = facts.get("changes") or []
    if any(str(c.get("kind") or "").lower() == "delete" or not c.get("path") for c in changes):
        return []
    return [_norm(str(c["path"])) for c in changes]


def _command(action: str, facts: dict) -> str:
    """The command a yes would cover word for word; "" when it must be asked about every time."""
    cmd, cwd = str(facts.get("command") or "").strip(), str(facts.get("cwd") or "")
    if not cmd or any(kind in (risk.DELETE, risk.CLAUDE) or not why.startswith(_AGAIN_IS_FINE) for kind, why, _ in risk.dangers(cmd, cwd=cwd)):
        return ""
    return f"{action}|{_norm(cwd) if cwd else ''}|{cmd}"


def offer(action: str, facts: dict | None, cwd: str) -> dict | None:
    """What 「都允许」 on this question would cover: {"kind", "what", "name", "button"}. None: there is no such answer."""
    facts = facts or {}
    if action in FILES:
        paths, own = _changed(facts), _norm(cwd or "~")
        if not paths:
            return None
        tree = not _wide(own) and all(_inside(p, own) for p in paths)
        folder = own if tree else os.path.dirname(paths[0])
        if _kept_out(folder) or not tree and any(os.path.dirname(p) != folder for p in paths):
            return None
        shown = Path(cwd or "~").expanduser().name if tree else Path(str((facts.get("changes") or [{}])[0]["path"])).parent.name
        name = _FOLDER_NAMES.get(shown.lower(), shown) or folder
        return {"kind": "tree" if tree else "folder", "what": folder, "name": f"改「{name}」里的文件", "button": f"「{name}」里的都允许"}
    if action in COMMANDS:
        what = _command(action, facts)
        return {"kind": "command", "what": what, "name": f"运行 {' '.join(str(facts['command']).split())[:60]}", "button": "这条命令都允许"} if what else None
    if action in STEPS and not risk.classify(action, "", "", facts)[0]:
        label = PERMISSION_LABELS[action]
        return {"kind": "step", "what": action, "name": label, "button": f"{label}都允许"}
    return None


def covers(given: list[dict], action: str, facts: dict | None) -> bool:
    """Whether an earlier 「都允许」 of this conversation covers this step."""
    facts = facts or {}
    if action in FILES:
        paths = _changed(facts)
        return bool(paths) and all(any(g["kind"] == "tree" and _inside(p, g["what"]) or g["kind"] == "folder" and os.path.dirname(p) == g["what"]
                                       for g in given) for p in paths)
    if action in COMMANDS:
        what = _command(action, facts)
        return bool(what) and any(g["kind"] == "command" and g["what"] == what for g in given)
    return action in STEPS and any(g["kind"] == "step" and g["what"] == action for g in given) and not risk.classify(action, "", "", facts)[0]
