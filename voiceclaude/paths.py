"""Where voice-claude keeps its own data: ~/.voice-claude/ (never inside the repo)."""
from __future__ import annotations

import ctypes
import functools
import os
import re
import tempfile
import uuid
from pathlib import Path

from . import testing


def _default_home() -> Path:
    if testing.under_test_runner():  # a unit test must never read or write the user's ~/.voice-claude
        return Path(tempfile.gettempdir()) / f"voice-claude-tests-{os.getpid()}"
    return Path.home() / ".voice-claude"


HOME_DIR = Path(os.environ.get("VOICECLAUDE_HOME") or _default_home())
MANAGER_DIR = HOME_DIR / "manager"  # the manager line's working directory (its own Claude Code memory)
MANAGER_LOG_DIR = MANAGER_DIR / "log"  # plain-text log of every exchange with the manager
SCRATCH_DIR = HOME_DIR / "scratch"  # the "杂项" line's working directory
JOBS_DIR = HOME_DIR / "jobs"  # one log file per detached background job
LINES_DIR = HOME_DIR / "lines"  # per-line mcp-config.json
DAEMON_INFO = HOME_DIR / "daemon.json"
DAEMON_LOG = HOME_DIR / "daemon.log"
LINES_FILE = HOME_DIR / "lines.json"  # project cwd -> the session id the voice app used last
PROJECTS_FILE = HOME_DIR / "projects.toml"  # user-editable aliases
JOBS_FILE = HOME_DIR / "jobs.json"
TASKS_FILE = HOME_DIR / "tasks.json"  # 定时任务 (schedule.py)
CONFIG_FILE = HOME_DIR / "config.toml"  # the user's settings (first run: a config.toml next to the program, if any)
AUTH_FILE = HOME_DIR / "auth.json"  # API keys; never inside the repo, readable by this user only
BOARDS_DIR = HOME_DIR / "boards"  # the shared whiteboard: one <key>.json scene per project, and its snapshots (board.py)
RECORDS_DIR = HOME_DIR / "records"  # voice-claude's long-term memory: one <project>.md per project (records.py)
USAGE_FILE = HOME_DIR / "usage.json"  # tokens per day and provider, and the latest quota snapshot
MANAGER_PROMPT_FILE = HOME_DIR / "manager-prompt.md"  # your own manager prompt, replacing the built-in one
LAUNCH_ENV_FILE = HOME_DIR / "launch-env.json"  # VOICECLAUDE_* for the Task Scheduler route (no secrets)
TASK_XML_FILE = HOME_DIR / "daemon-task.xml"  # the scheduled task's definition (no time limit, no battery rules)
GATEWAY_CONFIG = HOME_DIR / "gateway.yaml"  # the LiteLLM translation gateway's config (names no key)
GATEWAY_LOG = HOME_DIR / "gateway.log"
OUTPUTS_DIR = HOME_DIR / "outputs"  # the whole of a long command's output, the last ones (native_tools.py)
OWN_SKILLS_DIR = HOME_DIR / "skills"  # what the user has added: one folder per skill (own_skills.py) ...
OWN_SKILLS_FILE = HOME_DIR / "skills.json"  # ... and where each came from, whether it is on
OWN_TOOLS_FILE = HOME_DIR / "mcp.json"  # the user's own MCP servers, with their keys (own_tools.py); readable by this user only
CLIPS_DIR = HOME_DIR / "clips"  # pictures pasted from the clipboard, one PNG each, so they have a path to Read (attachments.py)
REPO_DIR = Path(__file__).resolve().parent.parent
REPO_CONFIG = REPO_DIR / "config.toml"
EXAMPLE_CONFIG = REPO_DIR / "config.example.toml"
LAUNCHER_PYTHON = REPO_DIR / "python" / "pythonw.exe"  # present only in a copy the launcher (voice-claude.exe) installed
CLAUDE_PROJECTS_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "projects"


@functools.lru_cache(maxsize=1)
def known_folders() -> dict[str, Path]:
    """桌面, 文档, 下载, 图片, 视频, 音乐, where Windows has them: OneDrive or the user may have moved them."""
    out = {}
    for name, guid, plain in (("桌面", "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Desktop"), ("文档", "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Documents"),
                              ("下载", "374DE290-123F-4565-9164-39C4925E467B", "Downloads"), ("图片", "33E28130-4E1E-4676-835A-98395C3BC3BB", "Pictures"),
                              ("视频", "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Videos"), ("音乐", "4BD8D571-6D19-48D3-BE97-422220080E43", "Music")):
        found = ""
        if os.name == "nt":
            got = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(uuid.UUID(guid).bytes_le, 0, None, ctypes.byref(got)) == 0:
                found = got.value or ""
            ctypes.windll.ole32.CoTaskMemFree(got)
        out[name] = Path(found) if found else Path.home() / plain
    return out


def plain(path: str | Path) -> str:
    """One spelling for one place: \\\\?\\C:\\x, //?/C:/x and \\\\localhost\\C$\\x are C:\\x."""
    s = str(path)
    if not re.match(r"[\\/]{2}", s):
        return s
    s = re.sub(r"^\\\\[?.]\\(UNC\\)?", lambda m: "\\\\" if m[1] else "", s.replace("/", "\\"), flags=re.I)
    here = "|".join(re.escape(n) for n in ("localhost", "127.0.0.1", "--1.ipv6-literal.net", os.environ.get("COMPUTERNAME")) if n)
    return re.sub(rf"^\\\\(?:{here})\\([a-z])\$(?=\\|$)", r"\1:", s, flags=re.I)


def drive_kind(root: str) -> int:
    """2: a stick or a card, 3: a drive of this computer, 4: one that stands for another computer's folder, 1: there is none"""
    return ctypes.WinDLL("kernel32").GetDriveTypeW(root) if os.name == "nt" else 3


class Real:
    """One key for one place: a junction, a short name (PROGRA~1), a drive that stands for a folder and the spellings of plain()
    lead elsewhere than they say. Every folder is looked up once."""

    def __init__(self) -> None:
        self._keys: dict[str, str] = {}

    def at(self, place: str | Path) -> str:
        """Of a folder, or of a file: of what a link leads to."""
        p = str(place)
        if p not in self._keys:
            self._keys[p] = os.path.normcase(plain(os.path.realpath(plain(os.path.expanduser(p)))))
        return self._keys[p]

    def of(self, path: str | Path) -> str:
        """Of something in a folder: of a link itself, and not of what it leads to."""
        p = os.path.abspath(plain(os.path.expanduser(path)))
        up = os.path.dirname(p)
        return os.path.normcase(p) if up == p else os.path.join(self.at(up), os.path.normcase(os.path.basename(p)))


def real(path: str | Path) -> str:
    return Real().at(path)


def startup_folders() -> list[str]:
    """What lies in these runs after every login."""
    return [os.path.join(os.environ[v], "Microsoft", "Windows", "Start Menu", "Programs", "Startup") for v in ("APPDATA", "ProgramData") if os.environ.get(v)]


def repair_hint() -> str:
    """The sentence that tells the user how to repair this install: a launcher copy has no working install.bat
    (it exits as soon as it sees the python folder), so there the fix is the launcher itself."""
    if LAUNCHER_PYTHON.exists():
        return "再双击 voice-claude.exe 修复安装"
    return "再双击 install.bat 修复安装"


def engine_hint() -> str:
    """How to get the Claude Code that comes with this install; only Claude needs it."""
    return repair_hint() if LAUNCHER_PYTHON.exists() else "再双击 install.bat，问到 Claude 时选 y"


def ensure() -> Path:
    for d in (HOME_DIR, MANAGER_DIR, MANAGER_LOG_DIR, SCRATCH_DIR, JOBS_DIR, LINES_DIR):
        d.mkdir(parents=True, exist_ok=True)
    return HOME_DIR
