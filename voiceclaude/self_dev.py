"""voice-claude changing its own program: a copy to work in, a check that must pass, your yes, and a way back.

- `start()` makes a git worktree on its own branch under ~/.voice-claude/self-dev/worktree; the running copy is not
  touched. Changes an earlier, unfinished run left there are committed to that run's branch first.
- `verify()` compiles and imports the changed program and runs the core tests, and remembers a fingerprint of the
  exact tree it saw. Everything is compared with the commit the work started from, so what was committed inside the
  worktree counts too.
- PROTECTED_PATHS (the permission rules, the key store, this file, the watchdog and the tests that guard them) are
  never applied from here: such a branch waits for a person to merge it. SENSITIVE_PATHS may change, and the question
  before applying names them.
- `apply()` (after your yes, see switchboard) takes only the verified tree, only as a fast-forward and only onto a
  live copy without uncommitted changes; then scripts/watchdog.py restarts the program and puts the old commit back
  when the new one does not come up."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import paths, testing
from .files import read_text, write_json

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BOOT_ENV = "VOICECLAUDE_BOOT_ID"  # set by the watchdog for the program it starts; the heartbeat repeats it
BOOT_SECONDS = 60  # a cold start loads the speech models before it reports

# never applied from here
PROTECTED_PATHS = frozenset({
    "scripts/watchdog.py",
    "voiceclaude/risk.py",
    "voiceclaude/wipes.py",
    "voiceclaude/allowed.py",
    "voiceclaude/ok_use_mcp.py",
    "voiceclaude/access.py",
    "voiceclaude/self_dev.py",
    "voiceclaude/native_files.py",
    "tests/test_self_dev.py",
    "tests/test_risk.py",
    "tests/test_wipes.py",
    "tests/data/wipes.txt",
    "tests/test_asking.py",
    "tests/data/commands.txt",
    "tests/test_ok_use.py",
    "tests/test_native_files.py",
    "tests/test_engine_native.py",
    "tests/test_native_calls.py",
    "tests/test_tool_gate.py",
})
# may change, but the question names them: the permission table, the gate and the engines that ask it live here
SENSITIVE_PATHS = frozenset({
    "voiceclaude/switchboard.py", "voiceclaude/config.py", "voiceclaude/engine_native.py", "voiceclaude/engine_codex.py",
    "voiceclaude/claude.py", "voiceclaude/desktop.py", "voiceclaude/daemon.py", "voiceclaude/testing.py",
    "voiceclaude/paths.py", "voiceclaude/__main__.py", "voiceclaude/native_tools.py", "voiceclaude/native_calls.py",
    "voiceclaude/voice_asks.py", "voiceclaude/mcp_server.py", "voiceclaude/task_runs.py", "voiceclaude/alarm.py", "voiceclaude/standby.py",
    "voiceclaude/moves.py", "voiceclaude/undo.py",
})

# run by every verify, each group in a process of its own (no sound card, no window)
VERIFY_TEST_GROUPS = (
    ("tests.test_self_dev",),
    ("tests.test_risk", "tests.test_wipes", "tests.test_ok_use", "tests.test_native_files", "tests.test_files", "tests.test_moves", "tests.test_tool_gate", "tests.test_config",
     "tests.test_text", "tests.test_phrase_tools"),
    ("tests.test_engine_native", "tests.test_native_api", "tests.test_native_context", "tests.test_native_calls", "tests.test_session_store", "tests.test_conversations", "tests.test_web_search", "tests.test_access",
     "tests.test_usage", "tests.test_documents", "tests.test_pdf"),
    ("tests.test_switchboard", "tests.test_asking", "tests.test_line", "tests.test_daemon", "tests.test_daemon_forward",
     "tests.test_schedule", "tests.test_task_runs", "tests.test_alarm"),
    ("tests.test_claude_args", "tests.test_engine_codex", "tests.test_prompts", "tests.test_tool_servers",
     "tests.test_desktop", "tests.test_voice_asks", "tests.test_workbench"),
)
VERIFY_TEST_MODULES = tuple(m for g in VERIFY_TEST_GROUPS for m in g)
# the service, both windows, the entry point and the tool servers; everything else is loaded by these
COMPILE = """import pathlib, sys, traceback
bad = 0
for f in sorted(f for d in sys.argv[1:] for f in pathlib.Path(d).rglob('*.py')):
    try:
        compile(f.read_bytes(), str(f), 'exec')
    except (SyntaxError, ValueError):
        print(f)
        traceback.print_exc(limit=0, file=sys.stdout)
        bad = 1
sys.exit(bad)"""  # in memory: what compileall writes gets a path twice as long, which Windows may refuse
IMPORTS = ("import voiceclaude.daemon, voiceclaude.workbench, voiceclaude.app, voiceclaude.__main__, voiceclaude.mcp_server, "
           "voiceclaude.manager_server, voiceclaude.desktop, voiceclaude.ok_use_mcp")
TEST_SECONDS = 200


def self_dev_dir() -> Path:
    d = paths.HOME_DIR / "self-dev"
    d.mkdir(parents=True, exist_ok=True)
    return d


def in_copy(files: list[str]) -> bool:
    """Are these all in the copy start() made? Changing it changes nothing that runs: applying it is what is asked about."""
    def real(f) -> str:  # a link in the copy that leads out of it is not in it
        return os.path.normcase(os.path.realpath(f))
    root = real(self_dev_dir() / "worktree") + os.sep
    return bool(files) and all(real(f).startswith(root) and not real(f).startswith(root + ".git") for f in files)


def state_file() -> Path:
    return self_dev_dir() / "state.json"


def history_file() -> Path:
    return self_dev_dir() / "history.json"


def health_file() -> Path:
    return self_dev_dir() / "health.json"


def rollback_notice_file() -> Path:
    return self_dev_dir() / "rollback-notice.json"


def write_health_heartbeat(version: str = "", commit: str = "") -> Path:
    """The window calls this once it is up and connected: the watchdog that started it is waiting for exactly this."""
    p = health_file()
    write_json(p, {"ok": True, "ts": time.time(), "pid": os.getpid(), "boot": os.environ.get(BOOT_ENV, ""),
                   "version": version, "commit": commit})
    return p


def consume_rollback_notice() -> str:
    """What the watchdog had to do, once; "" when nothing."""
    p = rollback_notice_file()
    if not p.exists():
        return ""
    try:
        d = json.loads(read_text(p))
        p.unlink(missing_ok=True)
        return str(d.get("message") or "")
    except Exception:
        return ""


# ---------- git ----------

def _git(repo: Path, args: list[str], timeout: float = 60.0) -> subprocess.CompletedProcess:
    cmd = ["git", "-C", str(repo)] + args
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", "这台电脑没有装 git")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "git 没有回应")


def _commit(worktree: Path, message: str) -> subprocess.CompletedProcess:
    r = _git(worktree, ["add", "-A"])
    if r.returncode != 0:
        return r
    who = [] if _git(worktree, ["config", "user.email"]).stdout.strip() else ["-c", "user.name=voice-claude", "-c", "user.email=voice-claude@localhost"]
    return _git(worktree, who + ["commit", "-m", message])


def _dirty(repo: Path) -> str:
    return (_git(repo, ["status", "--porcelain"]).stdout or "").strip()


def _head(repo: Path) -> str:
    return _git(repo, ["rev-parse", "HEAD"]).stdout.strip()


def _slug(goal: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (goal or "update").strip()).strip("-").lower()
    return s[:28] or "update"


def _load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(read_text(path))
        except (OSError, json.JSONDecodeError):
            pass
    return default


def _untracked(worktree: Path) -> list[str]:
    out = _git(worktree, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout or ""
    return sorted(p for p in out.split("\0") if p)


def _changed_files(worktree: Path, base: str) -> list[str]:
    """Everything that differs from `base`, committed or not. A renamed file counts under both names."""
    out = _git(worktree, ["diff", "--name-only", "--no-renames", "-z", base]).stdout or ""
    return sorted({p for p in out.split("\0") if p} | set(_untracked(worktree)))


def _tree_fingerprint(worktree: Path, base: str) -> str:
    h = hashlib.sha256()
    r = subprocess.run(["git", "-C", str(worktree), "diff", "--binary", "--no-renames", base], capture_output=True,
                       timeout=60, creationflags=CREATE_NO_WINDOW)
    h.update(r.stdout or b"")
    for name in _untracked(worktree):
        h.update(b"\0" + name.encode("utf-8") + b"\0")
        p = worktree / name
        try:
            h.update(hashlib.sha256(p.read_bytes()).digest())
        except OSError:
            h.update(b"unreadable")
    return h.hexdigest()


def protected_touched(files: list[str]) -> list[str]:
    """The files among these that are never applied from here. Also what would load in place of one: a package with a
    protected module's name, or a new module in the program's root folder, which Python finds before its own."""
    names = {p.lower() for p in PROTECTED_PATHS}
    packages = tuple(p[:-3].lower() + "/" for p in PROTECTED_PATHS if p.endswith(".py"))
    out = []
    for f in files:
        n = f.replace("\\", "/").lower()
        if n in names or n.startswith(packages) or ("/" not in n and n.endswith((".py", ".pth"))):
            out.append(f)
    return out


# ---------- the four steps ----------

def start(goal: str, *, repo: Path | None = None, worktree_root: Path | None = None) -> dict[str, Any]:
    repo = Path(repo or paths.REPO_DIR).resolve()
    if not (repo / ".git").exists():
        return {"ok": False, "message": f"这份 voice-claude 不是用 git 装的（{repo}），不能自己改自己。"}
    head = _git(repo, ["rev-parse", "HEAD"])
    if head.returncode != 0:
        return {"ok": False, "message": f"读不到当前版本：{head.stderr.strip()}"}
    safe_commit = head.stdout.strip()

    wt = Path(worktree_root or (self_dev_dir() / "worktree")).resolve()
    kept = ""
    if wt.exists():
        if (wt / ".git").exists() and _dirty(wt):  # an earlier run that was never applied: nothing of it is thrown away
            r = _commit(wt, "self-dev: 没有应用的改动")
            if r.returncode != 0:
                return {"ok": False, "message": f"上一次没应用的改动存不下来：{r.stderr.strip()}（在 {wt}）"}
            kept = _git(wt, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        _git(repo, ["worktree", "remove", "--force", str(wt)])
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    _git(repo, ["worktree", "prune"])

    branch = f"self-edit/{time.strftime('%Y%m%d-%H%M%S')}-{_slug(goal)}"
    add = _git(repo, ["worktree", "add", "-b", branch, str(wt), safe_commit])
    if add.returncode != 0:
        return {"ok": False, "message": f"建不了工作区：{add.stderr.strip()}"}
    write_json(state_file(), {"repo": str(repo), "worktree": str(wt), "branch": branch, "safe_commit": safe_commit,
                              "goal": goal, "started_at": time.time(), "verified_hash": "", "verified_ok": False})
    return {
        "ok": True, "worktree": str(wt), "branch": branch, "safe_commit": safe_commit,
        "message": f"工作区建好了：{wt}（分支 {branch}，起点 {safe_commit[:7]}）。只改这里面的文件；"
                   "改完直接调用 self_dev_verify，它会检查语法、跑核心测试和你改过的测试，不用自己跑。"
                   + (f"\n上一次没应用的改动存在分支 {kept}。" if kept else ""),
    }


def _session() -> tuple[dict[str, Any], Path, str]:
    """(state, worktree, why not)."""
    st = _load_json(state_file(), {})
    wt = Path(st.get("worktree") or "")
    if not st or not wt.is_dir():
        return {}, wt, "现在没有正在做的自我修改，先调用 self_dev_start。"
    return st, wt, ""


def diff(*, max_chars: int = 6000) -> dict[str, Any]:
    st, wt, why = _session()
    if why:
        return {"ok": False, "message": why}
    base = st["safe_commit"]
    files = _changed_files(wt, base)
    protected = protected_touched(files)
    stat = _git(wt, ["diff", "--stat", "--no-renames", base]).stdout.strip()
    body = _git(wt, ["diff", "--no-renames", base]).stdout or ""
    new = [f for f in _untracked(wt)]
    if len(body) > max_chars:
        body = body[:max_chars] + "\n…（太长，后面省略）"
    msg = f"分支 {st.get('branch')}，改了 {len(files)} 个文件：{'、'.join(files) or '无'}"
    if new:
        msg += f"\n新文件：{'、'.join(new)}"
    if protected:
        msg += f"\n受保护、不能在这里应用：{'、'.join(protected)}"
    return {"ok": True, "files": files, "protected": protected, "sensitive": sorted(set(files) & SENSITIVE_PATHS),
            "diff": body, "message": f"{msg}\n\n{stat}\n\n{body}".strip()}


def _python(python_exe: str | None) -> str:
    py = Path(python_exe or sys.executable)
    console = py.with_name("python.exe")
    return str(console) if py.name.lower() == "pythonw.exe" and console.exists() else str(py)


def _run(py: str, args: list[str], cwd: Path, home: str, timeout: float) -> tuple[bool, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("VOICECLAUDE_")}
    env.update(VOICECLAUDE_TESTING="1", VOICECLAUDE_HOME=home, PYTHONPATH=str(cwd),  # never the user's own ~/.voice-claude
               PYTHONPYCACHEPREFIX=str(Path(home) / "pyc"))  # and nothing new in the tree that is being checked
    try:
        r = subprocess.run([py, "-X", "utf8", *args], cwd=str(cwd), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, f"{timeout:.0f} 秒没有跑完"
    return r.returncode == 0, ((r.stderr or "") + "\n" + (r.stdout or "")).strip()


def verify(*, python_exe: str | None = None, run_tests: bool = True) -> dict[str, Any]:
    st, wt, why = _session()
    if why:
        return {"ok": False, "message": why}
    base = st["safe_commit"]
    st.update(verified_ok=False, verified_hash="")
    write_json(state_file(), st)
    files = _changed_files(wt, base)
    if not files:
        return {"ok": False, "message": "工作区里还没有改动。"}
    before = _tree_fingerprint(wt, base)
    py = _python(python_exe)
    with tempfile.TemporaryDirectory(prefix="voice-claude-verify-", ignore_cleanup_errors=True) as tmp:
        folders = [f for f in ("voiceclaude", "scripts", "tests") if (wt / f).is_dir()]
        ok, out = _run(py, ["-c", COMPILE, *folders], wt, tmp, 90)
        if not ok:
            return {"ok": False, "stage": "py_compile", "message": f"有语法错误：\n{out[-1500:]}"}
        summary = "没有跑测试"
        if run_tests:
            # the changed tests run too; a core test that is gone is a failure, not one test fewer
            own = tuple(f[:-3].replace("/", ".") for f in files if re.fullmatch(r"tests/test_\w+\.py", f) and (wt / f).is_file())
            gone = [m for m in VERIFY_TEST_MODULES if not (wt / (m.replace(".", "/") + ".py")).is_file()]
            if gone:
                return {"ok": False, "stage": "unittest", "message": f"少了这些测试文件：{'、'.join(gone)}"}
            extra = tuple(m for m in own if m not in VERIFY_TEST_MODULES)
            jobs = [["-c", IMPORTS]] + [["-m", "unittest", *g] for g in VERIFY_TEST_GROUPS + ((extra,) if extra else ())]
            homes = [str(Path(tmp) / f"home{i}") for i in range(len(jobs))]
            with ThreadPoolExecutor(len(jobs)) as pool:
                results = list(pool.map(lambda j: _run(py, j[0], wt, j[1], TEST_SECONDS), zip(jobs, homes)))
            bad = [out for ok, out in results if not ok]
            if bad:
                return {"ok": False, "stage": "unittest", "message": "测试没有通过：\n" + "\n……\n".join(b[-1500:] for b in bad)}
            count = sum(int(m) for _, out in results for m in re.findall(r"^Ran (\d+) test", out, re.M))
            summary = f"{count} 个测试通过"
    if _tree_fingerprint(wt, base) != before:
        return {"ok": False, "stage": "changed", "message": "检查的时候文件又变了，再验收一次。"}

    protected = protected_touched(files)
    if protected:
        return {"ok": False, "stage": "protected", "protected": protected,
                "message": f"{summary}。但是改到了受保护的文件：{'、'.join(protected)}。这些不能在这里应用；改动在分支 {st['branch']}，要人来看过再合并。"}
    st.update(verified_ok=True, verified_hash=before)
    write_json(state_file(), st)
    return {"ok": True, "files": files, "fingerprint": before,
            "message": f"验收通过：{summary}，改了 {len(files)} 个文件。可以调用 self_dev_apply。"}


def ready() -> dict[str, Any]:
    """May apply() go ahead? {"ok", "message", "files", "sensitive", "fingerprint"}; asked before the question to you."""
    st, wt, why = _session()
    if why:
        return {"ok": False, "message": why}
    repo, base = Path(st["repo"]), st["safe_commit"]
    files = _changed_files(wt, base)
    protected = protected_touched(files)
    if protected:
        return {"ok": False, "message": f"改到了受保护的文件：{'、'.join(protected)}。改动在分支 {st['branch']}，要人来看过再合并。"}
    fp = _tree_fingerprint(wt, base)
    if not st.get("verified_ok") or fp != st.get("verified_hash"):
        return {"ok": False, "message": "还没有验收，或者验收以后又改过。先调用 self_dev_verify。"}
    if _dirty(repo):
        return {"ok": False, "message": f"程序目录里有没提交的改动（{repo}），先处理好它们再应用。"}
    if _head(repo) != base:
        return {"ok": False, "message": f"程序目录在这期间有了新提交，这次的改动要在新版本上重做：再调用 self_dev_start，旧改动会存在分支 {st['branch']}。"}
    return {"ok": True, "message": "", "files": files, "sensitive": sorted(set(files) & SENSITIVE_PATHS), "fingerprint": fp}


def apply(*, commit_message: str = "", launch_watchdog: bool = True, python_exe: str | None = None,
          expect: str = "") -> dict[str, Any]:
    """expect: the fingerprint the user was asked about."""
    r = ready()
    if not r["ok"]:
        return r
    if expect and r["fingerprint"] != expect:
        return {"ok": False, "message": "问你的时候和现在的改动不一样了，再来一次。"}
    st, wt, _ = _session()
    repo, safe_commit = Path(st["repo"]), st["safe_commit"]
    if _dirty(wt):
        c = _commit(wt, commit_message.strip() or f"self-dev: {st.get('goal') or 'change'}")
        if c.returncode != 0:
            return {"ok": False, "message": f"提交不了：{(c.stderr or c.stdout).strip()}"}
    new_commit = _head(wt)
    m = _git(repo, ["merge", "--ff-only", new_commit])
    if m.returncode != 0:
        return {"ok": False, "message": f"合不进程序目录，什么都没变：{m.stderr.strip()}"}

    hist = _load_json(history_file(), [])
    hist.append({"ts": time.time(), "goal": st.get("goal", ""), "branch": st.get("branch", ""),
                 "safe_commit": safe_commit, "new_commit": new_commit, "files": r["files"]})
    write_json(history_file(), hist[-30:])
    _git(repo, ["worktree", "remove", "--force", str(wt)])
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    write_json(state_file(), {})
    restarting = launch_watchdog and _launch_watchdog(repo, safe_commit, new_commit, python_exe)
    return {"ok": True, "safe_commit": safe_commit, "new_commit": new_commit, "files": r["files"], "restarting": restarting,
            "message": f"改好了（{new_commit[:7]}，之前是 {safe_commit[:7]}）。"
                       + ("现在重启；起不来会自动退回之前的版本。" if restarting else "重启 voice-claude 后生效。")}


def _launch_watchdog(repo: Path, safe_commit: str, new_commit: str, python_exe: str | None = None) -> bool:
    script = repo / "scripts" / "watchdog.py"
    if testing.under_test_runner() or not script.is_file():
        return False
    copy = self_dev_dir() / "watchdog.py"  # git may change the file in the program folder while it runs
    shutil.copyfile(script, copy)
    subprocess.Popen(
        [python_exe or sys.executable, "-X", "utf8", str(copy), "--repo", str(repo), "--safe-commit", safe_commit,
         "--new-commit", new_commit, "--health-file", str(health_file()), "--notice-file", str(rollback_notice_file()),
         "--daemon-file", str(paths.DAEMON_INFO), "--wait-pid", str(os.getpid()), "--boot-id", secrets.token_hex(8),
         "--timeout", str(BOOT_SECONDS)],
        cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0), close_fds=True)
    return True


def can_rollback(*, repo: Path | None = None) -> dict[str, Any]:
    """{"ok", "message", "goal", "commit"}: may the last applied change be taken back without losing anything?"""
    hist = _load_json(history_file(), [])
    repo = Path(repo or paths.REPO_DIR).resolve()
    if not hist or not hist[-1].get("safe_commit"):
        return {"ok": False, "message": "没有可以退回的自我修改。"}
    last = hist[-1]
    if _head(repo) != last.get("new_commit"):
        return {"ok": False, "message": "上次自我修改以后程序又有了新的提交，退回去会丢掉它们，所以没有退。"}
    if _dirty(repo):
        return {"ok": False, "message": f"程序目录里有没提交的改动（{repo}），退回去会丢掉它们，所以没有退。"}
    return {"ok": True, "message": "", "goal": str(last.get("goal") or ""), "commit": str(last["safe_commit"])}


def rollback(*, repo: Path | None = None, restart: bool = False) -> dict[str, Any]:
    """The program as it was before the last applied change. That change stays on its self-edit/ branch."""
    r = can_rollback(repo=repo)
    if not r["ok"]:
        return r
    repo = Path(repo or paths.REPO_DIR).resolve()
    target = r["commit"]
    g = _git(repo, ["reset", "--hard", target])
    if g.returncode != 0:
        return {"ok": False, "message": f"没有退成：{g.stderr.strip()}"}
    write_json(history_file(), _load_json(history_file(), [])[:-1])
    restarting = restart and _launch_watchdog(repo, target, target)
    return {"ok": True, "commit": target, "restarting": restarting,
            "message": f"退回到 {target[:7]} 了（撤掉了「{r['goal']}」），" + ("现在重启。" if restarting else "重启 voice-claude 后生效。")}
