"""Files that a click opens, and those that opening would run: these are only shown in their folder."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
from ctypes import wintypes
from pathlib import Path

EXECUTABLE_EXTS = {".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".ps1xml", ".psc1", ".vb", ".vbs", ".vbe",
                   ".js", ".jse", ".ws", ".wsf", ".wsh", ".wsc", ".sct", ".msi", ".msp", ".mst", ".lnk", ".scr", ".pif",
                   ".reg", ".inf", ".hta", ".chm", ".cpl", ".msc", ".url", ".scf", ".appx", ".appxbundle", ".msix",
                   ".msixbundle", ".appinstaller", ".application", ".appref-ms", ".gadget", ".settingcontent-ms",
                   ".jar", ".py", ".pyw", ".pyz", ".pyzw", ".pyc", ".pyo", ".xll", ".diagcab", ".sh", ".bash", ".zsh",
                   ".ahk", ".au3", ".pl", ".pm", ".rb", ".rbw", ".tcl", ".php", ".lua", ".vsto", ".xbap", ".rdp", ".mjs",
                   ".cjs", ".ps2", ".psc2", ".workflow", ".action", ".command", ".jnlp", ".msu"}
# Programs a file's open handler may be that run its content: shells, interpreters, script hosts, installers.
RUNNER_PROGRAMS = {"bash", "sh", "zsh", "wsl", "git-bash", "mintty", "cmd", "powershell", "pwsh", "wscript", "cscript", "mshta",
                   "python", "pythonw", "py", "pyw", "perl", "wperl", "ruby", "rubyw", "tclsh", "wish", "php", "php-win",
                   "lua", "node", "deno", "bun", "java", "javaw", "autohotkey", "autohotkey32", "autohotkey64",
                   "autohotkeyu32", "autohotkeyu64", "autoit3", "autoit3_x64", "msiexec", "regedit", "mmc", "hh",
                   "presentationhost", "mstsc", "wt", "conhost", "appinstaller", "javaws", "wusa"}


def handler(suffix: str) -> str:
    """The program the extension's open verb runs (AssocQueryStringW, ASSOCSTR_EXECUTABLE), '' when unknown."""
    try:
        f = ctypes.WinDLL("shlwapi").AssocQueryStringW
        f.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if f(0, 2, suffix, "open", buf, ctypes.byref(n)) == 0 else ""
    except Exception:
        return ""


def is_program(p: Path) -> bool:
    """Would opening this file run it? Its extension is a known runnable type or in PATHEXT, or its open handler is a
    shell, interpreter or installer (Windows ignores trailing dots and spaces in a name)."""
    suffix = Path(p.name.rstrip(". ")).suffix.lower()
    if not suffix:
        return False
    pathext = {e.strip().lower() for e in os.environ.get("PATHEXT", "").split(";") if e.strip()}
    if suffix in (EXECUTABLE_EXTS | pathext):
        return True
    runner = Path(handler(suffix)).stem.lower()
    base = re.sub(r"[\d.]+[a-z]?$", "", runner)  # python3.12 -> python, tclsh86t -> tclsh, lua54 -> lua
    return bool(runner) and (runner in RUNNER_PROGRAMS or base in RUNNER_PROGRAMS or "install" in runner or "setup" in runner)


def open_file(path: str, folder: bool = False) -> str:
    """In the program that Windows has for it; folder: marked in its folder instead, as a program or a script always is. "" or why not."""
    p = Path(path)
    try:
        if p.is_dir():
            os.startfile(p)
        elif folder or is_program(p):
            subprocess.Popen(f'explorer.exe /select,"{os.path.normpath(path)}"')
        else:
            os.startfile(p)
    except OSError as e:
        return f"{p.name} 没有打开：{e.strerror or e}"
    return ""
