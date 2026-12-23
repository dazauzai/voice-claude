"""Restarts voice-claude after it changed itself, and puts the old version back when the new one does not come up.

Started by voiceclaude/self_dev.py from a copy outside the program folder. It imports nothing of voice-claude: the new
version may not even load. self_dev never applies a change to this file.

1. Waits until the old service (--wait-pid) and window have gone.
2. Starts the program with VOICECLAUDE_BOOT_ID set and waits for a heartbeat that repeats it.
3. None within --timeout, or the program ended: stops what it started, puts --safe-commit back (only when the folder
   is still exactly at --new-commit with nothing uncommitted), leaves a note for the window, and starts it again."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WINDOW_MUTEX = "Local\\voice-claude-window"


def _pythonw(exe: str) -> str:
    p = Path(exe)
    w = p.with_name("pythonw.exe")
    return str(w) if w.is_file() else exe


def _launch_app(repo: Path, python_exe: str, boot_id: str = "") -> subprocess.Popen:
    return subprocess.Popen(
        [_pythonw(python_exe), "-X", "utf8", "-m", "voiceclaude"], cwd=str(repo),
        env={**os.environ, "VOICECLAUDE_BOOT_ID": boot_id}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0), close_fds=True)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=CREATE_NO_WINDOW, timeout=60)


def _json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _healthy(health_path: Path, boot_id: str, since_ts: float) -> bool:
    d = _json(health_path)
    if not d.get("ok"):
        return False
    return d.get("boot") == boot_id if boot_id else float(d.get("ts") or 0) >= since_ts


def _pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102  # WAIT_TIMEOUT
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


def _window_open() -> bool:
    if os.name != "nt":
        return False
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenMutexW.restype = ctypes.c_void_p
    h = k.OpenMutexW(0x00100000, False, WINDOW_MUTEX)
    if h:
        k.CloseHandle(ctypes.c_void_p(h))
    return bool(h)


def wait_for_exit(pid: int, seconds: float = 90.0, window_open=_window_open, running=_pid_running) -> None:
    """The old service and window: two of them would share the hotkeys and the microphone, and the new window would
    connect to the old service. The service may take 30 s for the conversations' records and some more to close them; one
    that is still there after `seconds` hangs and is stopped."""
    end = time.monotonic() + seconds
    while (there := running(pid)) or window_open():
        if time.monotonic() >= end:
            break
        time.sleep(0.3)
    if there and pid > 0:
        _kill(pid)


def _kill(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/F"] if os.name == "nt" else ["kill", str(pid)],
                   capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=20)


def _stop(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _stop_service(daemon_file: Path | None, since: float) -> None:
    """The service the failed version started runs on its own, and the old window would connect to it. Only one whose
    file was written after we started that version."""
    if daemon_file is None:
        return
    try:
        if daemon_file.stat().st_mtime < since:
            return
    except OSError:
        return
    pid = int(_json(daemon_file).get("pid") or 0)
    if pid > 0 and _pid_running(pid):
        _kill(pid)


def _put_back(repo: Path, safe_commit: str, new_commit: str) -> str:
    """"" when the old version is back, else why it was left alone."""
    if new_commit == safe_commit:
        return "没有更早的版本可退"
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    if new_commit and head != new_commit:
        return "程序目录里又有了别的提交"
    if _git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        return "程序目录里有没提交的改动"
    r = _git(repo, "reset", "--hard", safe_commit)
    return "" if r.returncode == 0 else r.stderr.strip()


def run_watchdog(repo: Path, safe_commit: str, health_path: Path, notice_path: Path, timeout: float = 60.0,
                 python_exe: str | None = None, launch_fn=None, new_commit: str = "", boot_id: str = "",
                 daemon_file: Path | None = None) -> int:
    py = python_exe or sys.executable
    launcher = launch_fn or (lambda: _launch_app(repo, py, boot_id))
    health_path.parent.mkdir(parents=True, exist_ok=True)
    health_path.unlink(missing_ok=True)

    started = time.time()
    proc = launcher()
    deadline = time.monotonic() + max(3.0, timeout)
    while time.monotonic() < deadline:
        if _healthy(health_path, boot_id, started):
            return 0
        if proc is not None and proc.poll() is not None:
            break
        time.sleep(0.3)

    ended = proc is not None and proc.poll() is not None
    reason = f"新版本一启动就退出了（退出码 {proc.returncode}）" if ended else f"新版本 {timeout:g} 秒没有起来"
    _stop(proc)
    _stop_service(daemon_file, started)
    why_not = _put_back(repo, safe_commit, new_commit)
    message = (f"自我修改没有成功：{reason}。已经退回到之前的版本 {safe_commit[:7]}。" if not why_not
               else f"自我修改没有成功：{reason}。没有自动退回：{why_not}。之前的版本是 {safe_commit[:7]}。")
    notice_path.parent.mkdir(parents=True, exist_ok=True)
    notice_path.write_text(json.dumps({"ts": time.time(), "safe_commit": safe_commit, "message": message},
                                      ensure_ascii=False, indent=2), encoding="utf-8")
    launcher()
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="restart voice-claude after it changed itself")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--safe-commit", required=True)
    ap.add_argument("--new-commit", default="")
    ap.add_argument("--health-file", required=True)
    ap.add_argument("--notice-file", required=True)
    ap.add_argument("--daemon-file", default="")
    ap.add_argument("--wait-pid", type=int, default=0)
    ap.add_argument("--boot-id", default="")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--python", default=sys.executable)
    a = ap.parse_args()
    time.sleep(1.0)
    wait_for_exit(a.wait_pid)
    return run_watchdog(Path(a.repo), a.safe_commit, Path(a.health_file), Path(a.notice_file), timeout=a.timeout,
                        python_exe=a.python, new_commit=a.new_commit, boot_id=a.boot_id,
                        daemon_file=Path(a.daemon_file) if a.daemon_file else None)


if __name__ == "__main__":
    raise SystemExit(main())
