"""Safe self-modification engine (isolated git worktree -> mandatory verify gate -> approval -> watchdog auto-rollback).

Design guarantees:
1. Never edits the live running repository directly: `start()` creates an isolated `git worktree` and branch under
   `~/.voice-claude/self-dev/worktree`.
2. Immutable protected core (`PROTECTED_PATHS`): security gates (`risk.py`, `ok_use_mcp.py`, `access.py`,
   `self_dev.py`, `scripts/watchdog.py`) cannot be auto-applied — edits stay on the staging branch for manual review.
3. Hard verification gate: `verify()` runs `py_compile` across all Python files plus unit tests, recording a tree
   fingerprint. `apply()` refuses unless the current worktree state matches a passing verification.
4. Watchdog auto-rollback: `apply()` records the pre-apply `safe_commit` and hands restart to `scripts/watchdog.py`,
   which reverts to `safe_commit` and restarts the known-good version if the new version fails to emit a health
   heartbeat within 15 seconds.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import paths, testing

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Files that self-modification may NOT auto-apply (protects rollback guardian, risk gate, and credential handling).
PROTECTED_PATHS = frozenset({
    "scripts/watchdog.py",
    "voiceclaude/risk.py",
    "voiceclaude/ok_use_mcp.py",
    "voiceclaude/access.py",
    "voiceclaude/self_dev.py",
})

# Core fast test modules verified on every self-modification (independent of optional audio/GUI hardware).
VERIFY_TEST_MODULES = (
    "tests.test_harness_v2",
    "tests.test_self_dev",
    "tests.test_access",
    "tests.test_config",
    "tests.test_claude_args",
    "tests.test_engine_codex",
    "tests.test_line",
    "tests.test_prompts",
    "tests.test_risk",
    "tests.test_text",
    "tests.test_usage",
)


def self_dev_dir() -> Path:
    d = paths.HOME_DIR / "self-dev"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_file() -> Path:
    return self_dev_dir() / "state.json"


def history_file() -> Path:
    return self_dev_dir() / "history.json"


def health_file() -> Path:
    return self_dev_dir() / "health.json"


def rollback_notice_file() -> Path:
    return self_dev_dir() / "rollback-notice.json"


def write_health_heartbeat(version: str = "", commit: str = "") -> Path:
    """Called by the running app once window + daemon are up so watchdog knows the new build booted cleanly."""
    p = health_file()
    p.write_text(json.dumps({"ok": True, "ts": time.time(), "pid": os.getpid(),
                             "version": version, "commit": commit}, ensure_ascii=False), encoding="utf-8")
    return p


def consume_rollback_notice() -> str:
    """Read and clear any auto-rollback notice left by scripts/watchdog.py."""
    p = rollback_notice_file()
    if not p.exists():
        return ""
    try:
        d = json.loads(p.read_text("utf-8"))
        p.unlink(missing_ok=True)
        return str(d.get("message") or "")
    except Exception:
        return ""


def _git(repo: Path, args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo)] + args,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=CREATE_NO_WINDOW,
    )


def _slug(goal: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (goal or "update").strip()).strip("-").lower()
    return s[:28] or "update"


def _load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _changed_files(worktree: Path) -> list[str]:
    """Return normalized forward-slash repo-relative paths of modified/untracked files in worktree."""
    r1 = _git(worktree, ["diff", "--name-only", "HEAD"])
    r2 = _git(worktree, ["ls-files", "--others", "--exclude-standard"])
    names = set()
    for out in (r1.stdout, r2.stdout):
        for ln in (out or "").splitlines():
            p = ln.strip().replace("\\", "/")
            if p:
                names.add(p)
    return sorted(names)


def _tree_fingerprint(worktree: Path) -> str:
    """Hash all tracked diffs + untracked file contents so post-verify edits invalidate the verification stamp."""
    h = hashlib.sha256()
    r = _git(worktree, ["diff", "HEAD"])
    h.update((r.stdout or "").encode("utf-8", errors="replace"))
    untracked = _git(worktree, ["ls-files", "--others", "--exclude-standard"])
    for ln in sorted((untracked.stdout or "").splitlines()):
        p = worktree / ln.strip()
        h.update(ln.strip().encode("utf-8"))
        if p.is_file():
            try:
                h.update(p.read_bytes()[:256 * 1024])
            except OSError:
                pass
    return h.hexdigest()


def protected_touched(files: list[str]) -> list[str]:
    return [f for f in files if f.replace("\\", "/") in PROTECTED_PATHS]


def start(goal: str, *, repo: Path | None = None, worktree_root: Path | None = None) -> dict[str, Any]:
    """Create an isolated git worktree & branch for self-modification."""
    repo = Path(repo or paths.REPO_DIR).resolve()
    if not (repo / ".git").exists():
        return {"ok": False, "message": f"当前目录不是 Git 仓库（{repo}），无法启动安全自我修改。"}

    head_r = _git(repo, ["rev-parse", "HEAD"])
    branch_r = _git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if head_r.returncode != 0:
        return {"ok": False, "message": f"无法读取当前 Git 提交：{head_r.stderr.strip()}"}
    safe_commit = head_r.stdout.strip()
    base_branch = branch_r.stdout.strip()

    wt = Path(worktree_root or (self_dev_dir() / "worktree")).resolve()
    # Clean any stale worktree first
    if wt.exists():
        _git(repo, ["worktree", "remove", "--force", str(wt)])
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    _git(repo, ["worktree", "prune"])

    branch = f"self-edit/{time.strftime('%Y%m%d-%H%M%S')}-{_slug(goal)}"
    add_r = _git(repo, ["worktree", "add", "-b", branch, str(wt), safe_commit])
    if add_r.returncode != 0:
        return {"ok": False, "message": f"创建隔离工作区失败：{add_r.stderr.strip()}"}

    st = {
        "repo": str(repo),
        "worktree": str(wt),
        "branch": branch,
        "base_branch": base_branch,
        "safe_commit": safe_commit,
        "goal": goal,
        "started_at": time.time(),
        "verified_hash": "",
        "verified_ok": False,
    }
    _save_json(state_file(), st)
    return {
        "ok": True,
        "worktree": str(wt),
        "branch": branch,
        "safe_commit": safe_commit,
        "message": (
            f"已创建自我修改隔离工作区：{wt}（分支 {branch}，安全回滚点 {safe_commit[:7]}）。\n"
            "请只在工作区路径内修改代码与测试，改完后调用 self_dev_verify 验收。"
        ),
    }


def diff(*, max_chars: int = 6000) -> dict[str, Any]:
    """Show changed files, protected-core warnings, and unified diff in the staging worktree."""
    st = _load_json(state_file(), {})
    wt = Path(st.get("worktree") or "")
    if not st or not wt.is_dir():
        return {"ok": False, "message": "当前没有进行中的自我修改会话，请先调用 self_dev_start。"}
    files = _changed_files(wt)
    touched_prot = protected_touched(files)
    stat_r = _git(wt, ["diff", "--stat", "HEAD"])
    diff_r = _git(wt, ["diff", "HEAD"])
    body = (diff_r.stdout or "")
    if len(body) > max_chars:
        body = body[:max_chars] + "\n…（diff 过长已截断）"
    warn = f"\n[警告] 触及受保护内核文件（禁止自动热更新）：{', '.join(touched_prot)}" if touched_prot else ""
    msg = f"分支：{st.get('branch')}\n改动文件（{len(files)}）：{', '.join(files) or '无'}{warn}\n\n{stat_r.stdout.strip()}\n\n{body}"
    return {"ok": True, "files": files, "protected": touched_prot, "diff": body, "message": msg.strip()}


def verify(*, python_exe: str | None = None, run_tests: bool = True) -> dict[str, Any]:
    """Run mandatory verification gate in the staging worktree: py_compile + unit tests + protected-path check."""
    st = _load_json(state_file(), {})
    wt = Path(st.get("worktree") or "")
    if not st or not wt.is_dir():
        return {"ok": False, "message": "当前没有进行中的自我修改会话。"}

    files = _changed_files(wt)
    if not files:
        return {"ok": False, "message": "隔离工作区里还没有任何改动。"}

    touched_prot = protected_touched(files)
    py = python_exe or sys.executable
    if Path(py).name.lower() == "pythonw.exe" and Path(py).with_name("python.exe").exists():
        py = str(Path(py).with_name("python.exe"))

    # 1. Syntax check all .py files in worktree
    py_files = [str(p) for folder in ("voiceclaude", "tests") if (wt / folder).is_dir()
                for p in (wt / folder).rglob("*.py")]
    comp = subprocess.run([py, "-X", "utf8", "-m", "py_compile"] + py_files, cwd=str(wt),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=60, creationflags=CREATE_NO_WINDOW)
    if comp.returncode != 0:
        st["verified_ok"] = False
        _save_json(state_file(), st)
        return {"ok": False, "stage": "py_compile", "message": f"语法检查失败：\n{(comp.stderr or comp.stdout)[:1200]}"}

    # 2. Core unit tests inside isolated worktree (VOICECLAUDE_TESTING=1)
    test_summary = "skipped"
    if run_tests:
        avail_mods = [m for m in VERIFY_TEST_MODULES if (wt / (m.replace(".", "/") + ".py")).is_file()]
        env = {**os.environ, "VOICECLAUDE_TESTING": "1", "PYTHONPATH": str(wt)}
        tr = subprocess.run([py, "-X", "utf8", "-m", "unittest"] + avail_mods, cwd=str(wt), env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=180, creationflags=CREATE_NO_WINDOW)
        out = (tr.stderr or "") + "\n" + (tr.stdout or "")
        if tr.returncode != 0:
            st["verified_ok"] = False
            _save_json(state_file(), st)
            return {"ok": False, "stage": "unittest", "message": f"单元测试未通过：\n{out[-1500:]}"}
        test_summary = out.strip().splitlines()[-1] if out.strip() else "OK"

    fp = _tree_fingerprint(wt)
    st["verified_hash"] = fp
    st["verified_ok"] = True
    st["protected_touched"] = touched_prot
    _save_json(state_file(), st)

    if touched_prot:
        return {
            "ok": False,
            "stage": "protected",
            "protected": touched_prot,
            "message": (
                f"语法与单测通过（{test_summary}），但修改触及了受保护内核文件：{', '.join(touched_prot)}。\n"
                f"出于安全限制禁止自动热更新，改动已保留在分支 {st['branch']}，请人工审查合并。"
            ),
        }
    return {
        "ok": True,
        "files": files,
        "fingerprint": fp,
        "message": f"验收通过！共检查 {len(py_files)} 个 Python 文件，单元测试 {test_summary}，改动 {len(files)} 个文件。可以调用 self_dev_apply 应用。",
    }


def apply(*, commit_message: str = "", launch_watchdog: bool = True, python_exe: str | None = None) -> dict[str, Any]:
    """Commit verified worktree changes, fast-forward/merge into the live repo, and optionally launch watchdog restart."""
    st = _load_json(state_file(), {})
    wt = Path(st.get("worktree") or "")
    repo = Path(st.get("repo") or paths.REPO_DIR)
    if not st or not wt.is_dir():
        return {"ok": False, "message": "当前没有进行中的自我修改会话。"}

    files = _changed_files(wt)
    touched_prot = protected_touched(files)
    if touched_prot:
        return {"ok": False, "message": f"拒绝自动应用：触及受保护内核文件 {', '.join(touched_prot)}。请人工合并分支 {st.get('branch')}。"}

    if not st.get("verified_ok") or _tree_fingerprint(wt) != st.get("verified_hash"):
        return {"ok": False, "message": "代码在验收后又有变动（或尚未验收），请先重新运行 self_dev_verify。"}

    # Ensure live repo has no uncommitted changes that could be clobbered
    live_dirty = _git(repo, ["status", "--porcelain"])
    if (live_dirty.stdout or "").strip():
        return {"ok": False, "message": "主仓库当前有未提交的本地改动，为避免覆盖你的工作，已停止自动合并。"}

    # Commit inside worktree
    add_r = _git(wt, ["add", "-A"])
    if add_r.returncode != 0:
        return {"ok": False, "message": f"git add 失败：{add_r.stderr.strip()}"}
    msg = commit_message.strip() or f"self-dev: {st.get('goal') or 'self modification'}"
    com_r = _git(wt, ["commit", "-m", msg])
    if com_r.returncode != 0:
        return {"ok": False, "message": f"git commit 失败：{com_r.stderr.strip()}"}
    new_commit = _git(wt, ["rev-parse", "HEAD"]).stdout.strip()

    # Merge staging branch into live repo
    safe_commit = _git(repo, ["rev-parse", "HEAD"]).stdout.strip()
    merge_r = _git(repo, ["merge", "--ff-only", st["branch"]])
    if merge_r.returncode != 0:
        merge_r = _git(repo, ["merge", "--no-edit", st["branch"]])
    if merge_r.returncode != 0:
        _git(repo, ["merge", "--abort"])
        return {"ok": False, "message": f"合并到主分支失败，已保持原状：{merge_r.stderr.strip()}"}

    # Record history for rollback
    hist = _load_json(history_file(), [])
    hist.append({
        "ts": time.time(),
        "goal": st.get("goal", ""),
        "branch": st.get("branch", ""),
        "safe_commit": safe_commit,
        "new_commit": new_commit,
        "files": files,
    })
    _save_json(history_file(), hist[-30:])

    # Clean up staging worktree
    _git(repo, ["worktree", "remove", "--force", str(wt)])
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    _save_json(state_file(), {})

    watchdog_note = ""
    if launch_watchdog and not testing.under_test_runner():
        wd = repo / "scripts" / "watchdog.py"
        if wd.is_file():
            py = python_exe or sys.executable
            subprocess.Popen(
                [py, "-X", "utf8", str(wd), "--repo", str(repo), "--safe-commit", safe_commit,
                 "--health-file", str(health_file()), "--notice-file", str(rollback_notice_file()),
                 "--timeout", "15"],
                cwd=str(repo),
                creationflags=CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0),
                close_fds=True,
            )
            watchdog_note = " 看门狗已接管重启，15 秒内启动失败将自动回滚到上一版。"

    return {
        "ok": True,
        "safe_commit": safe_commit,
        "new_commit": new_commit,
        "files": files,
        "message": f"自我修改已应用（提交 {new_commit[:7]}，安全回滚点 {safe_commit[:7]}）。{watchdog_note}",
    }


def rollback(*, repo: Path | None = None) -> dict[str, Any]:
    """Roll back the live repository to the previous recorded safe_commit."""
    hist = _load_json(history_file(), [])
    if not hist:
        return {"ok": False, "message": "没有可退回的自我修改历史记录。"}
    last = hist[-1]
    target = str(last.get("safe_commit") or "")
    repo = Path(repo or paths.REPO_DIR).resolve()
    if not target:
        return {"ok": False, "message": "历史记录缺少安全回滚点。"}
    r = _git(repo, ["reset", "--hard", target])
    if r.returncode != 0:
        return {"ok": False, "message": f"回滚失败：{r.stderr.strip()}"}
    hist.pop()
    _save_json(history_file(), hist)
    return {"ok": True, "commit": target, "message": f"已退回到安全版本 {target[:7]}（撤销了「{last.get('goal', '')}」），重启后生效。"}
