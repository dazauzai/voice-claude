"""Immutable restart & auto-rollback watchdog for voice-claude self-modification.

NEVER auto-modified by self_dev (listed in voiceclaude.self_dev.PROTECTED_PATHS).
Workflow:
1. Clears any old health heartbeat file and waits briefly for the old app/daemon to exit.
2. Launches the newly applied voice-claude build.
3. Waits up to --timeout seconds for the new process to write a fresh heartbeat into --health-file.
4. If healthy -> exits 0 cleanly.
5. If missing / crashed -> runs `git reset --hard <safe_commit>`, writes a rollback notice to --notice-file,
   and relaunches the known-good previous build so voice-claude never bricks itself.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _pythonw(exe: str) -> str:
    p = Path(exe)
    w = p.with_name("pythonw.exe")
    return str(w) if w.is_file() else exe


def _launch_app(repo: Path, python_exe: str) -> subprocess.Popen:
    return subprocess.Popen(
        [_pythonw(python_exe), "-X", "utf8", "-m", "voiceclaude"],
        cwd=str(repo),
        creationflags=CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0),
        close_fds=True,
    )


def _healthy_since(health_path: Path, since_ts: float) -> bool:
    if not health_path.is_file():
        return False
    try:
        data = json.loads(health_path.read_text("utf-8"))
        return bool(data.get("ok")) and float(data.get("ts") or 0) >= since_ts
    except Exception:
        return False


def run_watchdog(repo: Path, safe_commit: str, health_path: Path, notice_path: Path,
                 timeout: float = 15.0, python_exe: str | None = None,
                 launch_fn=None) -> int:
    py = python_exe or sys.executable
    launcher = launch_fn or (lambda: _launch_app(repo, py))
    health_path.parent.mkdir(parents=True, exist_ok=True)
    health_path.unlink(missing_ok=True)

    started = time.time()
    proc = launcher()
    deadline = time.monotonic() + max(3.0, timeout)

    while time.monotonic() < deadline:
        if _healthy_since(health_path, started):
            return 0
        if proc is not None and proc.poll() is not None:
            break
        time.sleep(0.3)

    # New build failed to report healthy -> roll back to safe_commit and relaunch known-good version
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    reason = (f"新版本启动后退出（退出码 {proc.returncode}）" if proc is not None and proc.poll() is not None
              else f"新版本在 {int(timeout)} 秒内未报告健康心跳")
    subprocess.run(["git", "-C", str(repo), "reset", "--hard", safe_commit],
                   capture_output=True, text=True, creationflags=CREATE_NO_WINDOW, timeout=30)
    notice_path.parent.mkdir(parents=True, exist_ok=True)
    notice_path.write_text(json.dumps({
        "ts": time.time(),
        "safe_commit": safe_commit,
        "message": f"上次自我修改启动失败（{reason}），看门狗已自动回滚到安全版本 {safe_commit[:7]}。",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    launcher()
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="voice-claude self-modification watchdog")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--safe-commit", required=True)
    ap.add_argument("--health-file", required=True)
    ap.add_argument("--notice-file", required=True)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    time.sleep(1.5)  # allow the outgoing app/daemon moment to release files/ports
    return run_watchdog(
        Path(args.repo), args.safe_commit, Path(args.health_file), Path(args.notice_file),
        timeout=args.timeout, python_exe=args.python,
    )


if __name__ == "__main__":
    raise SystemExit(main())
