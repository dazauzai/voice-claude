"""voice-claude installer (run by install.bat; also: python scripts\\install.py [--mirror | --no-mirror]
[--with-claude] [--with-gpt] [--yes]).

Steps, each skipped when already done, so running it again after a failure picks up where it stopped:
  1. the environment (.venv)   2. the Python packages   3. the speech models (~640 MB)
  4. optional, asked before anything is downloaded: Claude Code (claude-agent-sdk), which only Claude needs
  5. only with --with-gpt: LiteLLM, for [providers.openai] via = "litellm" (an OpenAI key works without it)
Downloads take the source that is quick here: PyPI or the Tsinghua mirror; GitHub or the Hugging Face mirror (hf-mirror.com).
Nothing here asks for or stores an API key; keys are entered in the app's AI 服务商 page."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
VENV_PY = VENV / "Scripts" / "python.exe"
PYPI = "https://pypi.org/simple/"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple/"
GPT_PACKAGE = "litellm[proxy]>=1.106.2"
NEWEST = (3, 14)  # a newer Python only has sherpa-onnx 2, which knows fewer English words (requirements.txt)
MIRROR_HINT = "想一律用国内镜像：在这个文件夹的地址栏输入 cmd 回车，再运行 install.bat --mirror。"


class StepFailed(Exception):
    def __init__(self, what: str, fix: str):
        super().__init__(what)
        self.what, self.fix = what, fix


def say(text: str = "") -> None:
    print(text, flush=True)


def answers_in(url: str, timeout: float = 6.0) -> float | None:
    """Seconds until the whole page is here (a host that answers at once may still send at a crawl); None when it is not
    by then."""
    t = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            while r.read1(1 << 16):
                if time.monotonic() - t > timeout:
                    return None
    except Exception:
        return None
    return time.monotonic() - t


def pick_index(force: str | None) -> str:
    if force == "mirror":
        return MIRROR
    if force == "pypi":
        return PYPI
    pypi = answers_in(PYPI + "numpy/")  # a page of 2 MB
    if pypi is not None and pypi < 4:
        return PYPI
    return MIRROR if answers_in(MIRROR + "pip/") is not None else PYPI


def run(cmd: list[str], what: str, fix: str) -> None:
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        raise StepFailed(f"{what}（退出码 {r.returncode}）", fix)


def pip(args: list[str], index: str, what: str) -> None:
    run([str(VENV_PY), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-i", index] + args,
        what, "检查网络后再双击 install.bat。" + MIRROR_HINT)


def has_module(name: str) -> bool:
    r = subprocess.run([str(VENV_PY), "-c", f"import {name}"], capture_output=True)
    return r.returncode == 0


def ask_yes(question: str, default: bool, assume: bool) -> bool:
    if assume:
        return default
    try:
        a = input(f"{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
    except EOFError:
        return default
    return default if not a else a in ("y", "yes", "是", "要")


# ---------- the steps ----------

def venv_whole() -> bool:
    """pip comes last when an environment is made: without it, the window was closed too early (or its Python is gone)."""
    try:
        return subprocess.run([str(VENV_PY), "-m", "pip", "--version"], capture_output=True).returncode == 0
    except OSError:
        return False


def other_pythons() -> dict[tuple[int, int], str]:
    """The 64-bit Pythons on this computer, as they are registered: {(3, 13): its python.exe}."""
    import winreg
    out: dict[tuple[int, int], str] = {}
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Python\PythonCore") as core:
                names = [winreg.EnumKey(core, i) for i in range(winreg.QueryInfoKey(core)[0])]
        except OSError:
            continue
        for name in names:
            try:
                with winreg.OpenKey(root, rf"Software\Python\PythonCore\{name}") as k, winreg.OpenKey(k, "InstallPath") as path:
                    version, bits = (winreg.QueryValueEx(k, v)[0] for v in ("SysVersion", "SysArchitecture"))
                    exe = winreg.QueryValueEx(path, "ExecutablePath")[0]
                if bits == "64bit" and Path(exe).is_file():
                    out.setdefault(tuple(int(n) for n in version.split(".")[:2]), exe)
            except (OSError, ValueError):
                continue
    return out


def python_to_use() -> str:
    """The one that runs this, unless it is newer than NEWEST and there is an older one that will do."""
    if sys.version_info[:2] <= NEWEST:
        return sys.executable
    fit = {v: exe for v, exe in other_pythons().items() if (3, 11) <= v <= NEWEST}
    return fit[max(fit)] if fit else sys.executable


def step_venv() -> None:
    if VENV_PY.exists():
        if venv_whole():
            say("  已有，跳过。")
            return
        say("  上次没有建完，重新创建…")
    if sys.version_info < (3, 11):
        raise StepFailed(f"Python 版本是 {sys.version.split()[0]}，需要 3.11 以上", "装新版 Python 后再运行 install.bat。")
    run([python_to_use(), "-m", "venv", "--clear", str(VENV)], "无法创建运行环境", "确认 Python 安装完整（安装时勾选了 pip），再运行一次。")


def step_packages(index: str) -> None:
    say("  下载并安装中…")
    pip(["-r", str(ROOT / "requirements.txt")], index, "依赖没有装完")


def claude_there() -> bool:
    """The user's own Claude Code, or the copy an earlier run of this installer added."""
    return bool(shutil.which("claude")) or (Path.home() / ".local" / "bin" / "claude.exe").exists() \
        or (VENV_PY.exists() and has_module("claude_agent_sdk"))


def step_engine(index: str) -> None:
    if claude_there():
        say("  已有，跳过。")
        version_hint()
        return
    say("  下载并安装中（约 130 MB）…")
    pip(["claude-agent-sdk"], index, "Claude Code 引擎没有装上")
    version_hint()


def version_hint() -> None:
    """The bundled skill set needs Claude Code at or above access.MIN_CLAUDE_VERSION (--plugin-dir); an older one
    installs and runs all the same, only without the skills. Said here once, not enforced."""
    try:
        sys.path.insert(0, str(ROOT))
        from voiceclaude import access
        binary = access.find_claude_binary()
        v = access.claude_version(binary) if binary else None
    except Exception:
        return  # the check is a courtesy; the install goes on
    if v is not None and v < access.MIN_CLAUDE_VERSION:
        floor = ".".join(str(n) for n in access.MIN_CLAUDE_VERSION)
        say(f"  Claude Code {'.'.join(str(n) for n in v)} 低于 {floor}，自带技能集不可用；运行 claude update 升级（不影响安装）")


def step_models(source: str) -> None:
    args = [str(ROOT / "scripts" / "download_models.py"), "--source", source, "--yes"]
    run([str(VENV_PY), "-X", "utf8"] + args, "语音模型没有下载完",
        "网络好一点时再双击 install.bat，从断掉的地方接着下。" + MIRROR_HINT)


def gateway_ready() -> bool:
    """LiteLLM new enough and with its proxy extras: the gateway's own check (access.gateway_problem)."""
    check = "from voiceclaude.access import gateway_problem; raise SystemExit(1 if gateway_problem() else 0)"
    return subprocess.run([str(VENV_PY), "-c", check], cwd=str(ROOT), capture_output=True).returncode == 0


def step_gpt(index: str) -> None:
    if gateway_ready():
        say("  已有，跳过。")
        return
    pip(["-U", GPT_PACKAGE], index, "LiteLLM 没有装上")  # -U: one too old or without the proxy extras is brought up to date


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="安装 voice-claude")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--mirror", action="store_true", help="一律用国内镜像（清华 PyPI、hf-mirror.com）")
    g.add_argument("--no-mirror", action="store_true", help="一律用 PyPI 和 GitHub")
    ap.add_argument("--with-claude", action="store_true", help="同时安装 Claude Code（只有用 Claude 时需要）")
    ap.add_argument("--with-gpt", action="store_true", help="同时安装 LiteLLM（配置里写了 via = \"litellm\" 时才需要）")
    ap.add_argument("--yes", action="store_true", help="不停下来提问（用默认答案）")
    a = ap.parse_args(argv)
    force = "mirror" if a.mirror else "pypi" if a.no_mirror else None
    say("安装 voice-claude")
    claude = a.with_claude or claude_there() or ask_yes(
        "要用 Claude 来回答吗？（多下约 130 MB；DeepSeek、Kimi、GPT 不需要）", False, a.yes)
    index = pick_index(force)
    models_source = "hf-mirror" if a.mirror else "github" if a.no_mirror else "auto"  # auto: download_models.py measures
    steps = [("创建运行环境", step_venv),
             ("安装依赖", lambda: step_packages(index)),
             ("下载语音模型（约 640 MB）", lambda: step_models(models_source))]
    if claude:
        steps.append(("安装 Claude Code", lambda: step_engine(index)))
    if a.with_gpt:
        steps.append(("安装 LiteLLM", lambda: step_gpt(index)))
    for i, (name, fn) in enumerate(steps, 1):
        say()
        say(f"[{i}/{len(steps)}] {name}")
        try:
            fn()
        except StepFailed as e:
            say()
            say(f"第 {i} 步「{name}」没有完成：{e.what}")
            say(f"怎么办：{e.fix}")
            say("修好后再双击 install.bat，已完成的步骤会跳过。")
            return 1
        except KeyboardInterrupt:
            say()
            say("已取消。再双击 install.bat 会从这一步接着装。")
            return 1
    say()
    say("装好了。双击 run.bat 启动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
