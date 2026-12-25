"""「都允许」: what one yes may cover for the rest of a conversation: the files of one folder, moving files about within it, one
command word for word, one kind of desktop step, one MCP server of the user's own. Deleting, sending, another Claude and voice-claude itself are asked about every time."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import paths, risk
from .config import PERMISSION_LABELS

FILES = {"native_write", "codex_edit"}
COMMANDS = {"native_shell", "background_job", "codex_shell", "ok_use_command"}
STEPS = {"screenshot", "click", "type", "hotkey", "scroll", "open_app"}
_AGAIN_IS_FINE = ("结束程序", "打开程序或窗口", "安装或卸载程序", risk.OVERWRITES, risk.CONNECTS_WHY)  # the same command once more does no more harm
_FOLDER_NAMES = {"desktop": "桌面", "documents": "文档", "downloads": "下载"}


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _kept_out(folder: str) -> bool:
    """Where Windows, the programs and voice-claude itself live."""
    def under(*places: str) -> bool:
        return any(_inside(folder, paths.real(p)) for p in places if p)
    if under(str(paths.SCRATCH_DIR)):
        return False
    if under(str(paths.HOME_DIR), str(paths.REPO_DIR)):
        return True
    return under(*(os.environ.get(v, "") for v in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"))) \
        and not under(tempfile.gettempdir())


def _wide(folder: str) -> bool:
    """A folder that holds everything a person has: a yes for one file in it must not cover what lies deeper."""
    home = paths.real("~")
    return os.path.dirname(folder) == folder or os.path.dirname(folder) == home and (
        os.path.basename(folder) in _FOLDER_NAMES or os.path.basename(folder).startswith("onedrive")) or \
        _inside(home, folder) or folder in map(paths.real, paths.known_folders().values())


def _changed(facts: dict) -> list[str]:
    """The files of a change that a folder's yes could cover; [] when one of them would be deleted."""
    changes = facts.get("changes") or []
    if any(str(c.get("kind") or "").lower() == "delete" or not c.get("path") for c in changes):
        return []
    return [paths.real(c["path"]) for c in changes]


def _tidied(facts: dict) -> str:
    """The folder a yes to this list of moves could cover: nothing leaves it, nothing in it starts with Windows, and of a
    folder that holds everything a person has only what lies openly in it is moved. "" when there is none."""
    real = paths.Real()
    folder, ends = real.at(facts.get("folder") or "~"), [(real.of(c.get("path") or "~"), real.of(c.get("to") or "~")) for c in facts.get("changes") or []]
    if not ends or _kept_out(folder) or _inside(real.at("~"), folder) or os.path.dirname(folder) == folder or risk.classify("", "", "", facts)[0]:
        return ""
    if not all(_inside(p, folder) and p != folder for pair in ends for p in pair) or _wide(folder) and any(os.path.dirname(was) != folder for was, _ in ends):
        return ""
    return folder


def _command(action: str, facts: dict) -> str:
    """The command a yes would cover word for word; "" when it must be asked about every time."""
    cmd, cwd = str(facts.get("command") or "").strip(), str(facts.get("cwd") or "")
    if not cmd or any(kind in (risk.DELETE, risk.CLAUDE) or not why.startswith(_AGAIN_IS_FINE) for kind, why, _ in risk.dangers(cmd, cwd=cwd)):
        return ""
    return f"{action}|{paths.real(cwd) if cwd else ''}|{cmd}"


def offer(action: str, facts: dict | None, cwd: str) -> dict | None:
    """What 「都允许」 on this question would cover: {"kind", "what", "name", "button"}. None: there is no such answer."""
    facts = facts or {}
    if facts.get("kind") == "move_files":
        folder = _tidied(facts)
        shown = os.path.basename(os.path.normpath(str(facts.get("folder"))))
        name = f"整理「{_FOLDER_NAMES.get(shown.lower(), shown)}」"
        return {"kind": "moves", "what": folder, "name": name, "button": f"{name}都允许"} if folder else None
    if action in FILES:
        changed, own = _changed(facts), paths.real(cwd or "~")
        if not changed:
            return None
        tree = not _wide(own) and all(_inside(p, own) for p in changed)
        folder = own if tree else os.path.dirname(changed[0])
        if _kept_out(folder) or not tree and any(os.path.dirname(p) != folder for p in changed):
            return None
        shown = Path(cwd or "~").expanduser().name if tree else Path(str((facts.get("changes") or [{}])[0]["path"])).parent.name
        name = _FOLDER_NAMES.get(shown.lower(), shown) or folder
        return {"kind": "tree" if tree else "folder", "what": folder, "name": f"改「{name}」里的文件", "button": f"「{name}」里的都允许"}
    if action in COMMANDS:
        what = _command(action, facts)
        return {"kind": "command", "what": what, "name": f"运行 {' '.join(str(facts['command']).split())[:60]}", "button": "这条命令都允许"} if what else None
    if action == "own_tool" and facts.get("server") and not facts.get("strong"):
        name = str(facts["server"])
        return {"kind": "own", "what": _own(facts), "name": f"用「{name}」", "button": f"「{name}」都允许"}
    if action in STEPS and not risk.classify(action, "", "", facts)[0]:
        label = PERMISSION_LABELS[action]
        return {"kind": "step", "what": action, "name": label, "button": f"{label}都允许"}
    return None


def _own(facts: dict) -> str:
    """What you said yes to is the one that was there then, not another that was put in its place under the same name."""
    return f"{facts.get('server')} {facts.get('since') or ''}"


def covers(given: list[dict], action: str, facts: dict | None) -> bool:
    """Whether an earlier 「都允许」 of this conversation covers this step."""
    facts = facts or {}
    if facts.get("kind") == "move_files":  # a yes to change what is in the files is none to put them elsewhere, and the other way round
        folder = _tidied(facts)
        return bool(folder) and any(g["kind"] == "moves" and (g["what"] == folder or _inside(folder, g["what"]) and not _wide(g["what"])) for g in given)
    if action in FILES:
        changed = _changed(facts)
        return bool(changed) and all(any(g["kind"] == "tree" and _inside(p, g["what"]) or g["kind"] == "folder" and os.path.dirname(p) == g["what"]
                                         for g in given) for p in changed)
    if action in COMMANDS:
        what = _command(action, facts)
        return bool(what) and any(g["kind"] == "command" and g["what"] == what for g in given)
    if action == "own_tool":
        return not facts.get("strong") and any(g["kind"] == "own" and g["what"] == _own(facts) for g in given)
    return action in STEPS and any(g["kind"] == "step" and g["what"] == action for g in given) and not risk.classify(action, "", "", facts)[0]
