"""Updating voice-claude in place: only the program files change (a few MB from the public repository); the Python
environment, the models and the user's configuration stay. check() asks GitHub what the newest version is;
download() stages it under ~/.voice-claude/update/; apply() backs the current program files up and copies the
staged ones over them (undo() puts the backup back); from_zip() stages a zip someone brought on a stick, for a
machine that cannot reach GitHub. The running program keeps its modules in memory: a restart makes the update
take effect, and the words say so."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import shutil
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

from . import __version__, paths
from .config import ROOT, UPDATE_PROXIES

log = logging.getLogger(__name__)

REPO = "dazauzai/voice-claude"
API = "https://api.github.com/repos/{repo}/releases/latest"
RAW_VERSION = "https://raw.githubusercontent.com/{repo}/main/voiceclaude/__init__.py"
MAIN_ZIP = "https://github.com/{repo}/archive/refs/heads/main.zip"
# China: GitHub is often out of reach. The version is also on jsDelivr's CDN; the zip can come through a GitHub
# relay (prefix + the GitHub url) or from a Gitee mirror of the repository, when the user has one ([update]).
JSDELIVR_VERSION = "https://cdn.jsdelivr.net/gh/{repo}@main/voiceclaude/__init__.py"
GITEE_VERSION = "https://gitee.com/{mirror}/raw/main/voiceclaude/__init__.py"
GITEE_ZIP = "https://gitee.com/{mirror}/repository/archive/main.zip"
TIMEOUT = 15.0
PROBE_TIMEOUT = 8.0  # per fallback source: a blocked host usually just hangs
# What an update replaces, relative to the root; everything else (.venv, models, config.toml, logs) is left alone.
PROGRAM = ("voiceclaude", "skills", "scripts", "tests", "docs", "README.md", "README.en.md", "CONTRIBUTING.md", "NOTICE.md",
           "LICENSE", "pyproject.toml", "requirements.txt", "config.example.toml", "install.bat", "run.bat", "standby.bat")
_VERSION = re.compile(r'__version__\s*=\s*"([^"]+)"')


def update_dir() -> Path:
    return paths.HOME_DIR / "update"


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def _get(url: str, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"voice-claude/{__version__}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _reason(e: Exception) -> str:
    return str(getattr(e, "reason", None) or e)


def _host(prefix: str) -> str:
    return re.sub(r"^https?://", "", prefix).strip("/").split("/")[0]


def version_sources(repo: str, mirror: str) -> list[tuple[str, str]]:
    """Where the main branch's version number is read, in order: (name, url)."""
    out = [("GitHub", RAW_VERSION.format(repo=repo)), ("jsDelivr", JSDELIVR_VERSION.format(repo=repo))]
    if mirror:
        out.append(("Gitee 镜像", GITEE_VERSION.format(mirror=mirror)))
    return out


def zip_sources(url: str, proxies, mirror: str, main: bool) -> list[tuple[str, str]]:
    """Where a program zip is fetched from, in order: GitHub itself, then each relay (prefix + the GitHub url),
    then the Gitee mirror (only for the main branch: a mirror has no release assets)."""
    out = [("GitHub", url)]
    for p in proxies or ():
        out.append((_host(p), p.rstrip("/") + "/" + url))
    if mirror and main:
        out.append(("Gitee 镜像", GITEE_ZIP.format(mirror=mirror)))
    return out


def check(repo: str = REPO, timeout: float = TIMEOUT, proxies=UPDATE_PROXIES, mirror: str = "") -> dict:
    """{"current", "latest", "newer", "summary", "url", "urls", "source", "via", "sha256"}; or {"error": why} when
    no source can be reached. GitHub's releases first; a repository without releases, or GitHub out of reach, is
    read at its main branch, from the first source that answers (GitHub raw, jsDelivr, the Gitee mirror). `urls`
    are the places the zip is then tried from, in order; `via` is the source that answered; `sha256` is the
    release's checksum when it publishes one (a zip from any source must match it)."""
    out = {"current": __version__, "latest": "", "newer": False, "summary": "", "url": "", "urls": [], "source": "",
           "via": "", "sha256": ""}
    tried: list[str] = []
    try:
        rel = json.loads(_get(API.format(repo=repo), timeout).decode("utf-8"))
        out["latest"] = str(rel.get("tag_name") or "").lstrip("vV")
        out["summary"] = " ".join(str(rel.get("body") or "").split())[:200]
        assets = [a for a in (rel.get("assets") or []) if isinstance(a, dict)]
        zips = [a for a in assets if str(a.get("name", "")).endswith(".zip")]
        shas = [a for a in assets if str(a.get("name", "")).endswith(".sha256")]
        out["url"] = str((zips[0].get("browser_download_url") if zips else rel.get("zipball_url")) or "")
        out["urls"] = zip_sources(out["url"], proxies, mirror, main=False)
        if zips and shas:
            for name, url in zip_sources(str(shas[0].get("browser_download_url") or ""), proxies, "", main=False):
                try:
                    out["sha256"] = _get(url, PROBE_TIMEOUT).decode("utf-8").split()[0].lower()
                    break
                except (urllib.error.URLError, OSError, TimeoutError, IndexError, UnicodeDecodeError):
                    continue
        out["source"], out["via"] = "release", "GitHub"
    except urllib.error.HTTPError as e:
        if e.code != 404:
            tried.append(f"GitHub：HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        tried.append(f"GitHub：{_reason(e)}")
    if not out["latest"]:  # no releases, or GitHub out of reach: the main branch, from whoever answers
        for name, url in version_sources(repo, mirror):
            try:
                m = _VERSION.search(_get(url, PROBE_TIMEOUT).decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError, TimeoutError, UnicodeDecodeError) as e:
                tried.append(f"{name}：{_reason(e)}")
                continue
            if m:
                out["latest"], out["via"] = m.group(1), name
                break
            tried.append(f"{name}：没找到版本号")
        if not out["latest"]:
            return {**out, "error": "连不上更新源（" + "；".join(tried) + "）"}
        out["url"] = MAIN_ZIP.format(repo=repo)
        out["urls"] = zip_sources(out["url"], proxies, mirror, main=True)
        out["source"], out["summary"] = "main", "main 分支最新"
    out["newer"] = parse_version(out["latest"]) > parse_version(__version__)
    return out


def _root_in(folder: Path) -> Path | None:
    """The folder holding voiceclaude/ (GitHub's zips have one top folder around it)."""
    return min((p.parent.parent for p in folder.rglob("voiceclaude/__init__.py")), key=lambda p: len(p.parts), default=None)


def _stage(data: bytes, latest: str = "") -> Path:
    """Unpack a program zip into a folder of its own under update/staged; the program's root in it. What was staged
    before is dropped: apply takes the one asked for last, also when that is an older version. latest: it must be this
    version."""
    base = update_dir() / "staged"
    dest = base / uuid.uuid4().hex[:8]
    dest.mkdir(parents=True)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for m in z.infolist():
                name = m.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise ValueError(f"压缩包里有不正常的路径：{name}")
            z.extractall(dest)
        root = _root_in(dest)
        if root is None:
            raise ValueError("压缩包里没有 voiceclaude/__init__.py：不是 voice-claude 的程序包")
        got = staged_version(root)
        if latest and parse_version(got) != parse_version(latest):
            raise ValueError(f"包里是 {got or '没有版本号'}，不是 {latest}")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    for old in base.iterdir():
        if old != dest:
            shutil.rmtree(old, ignore_errors=True)
    return root


def staged_version(root: Path) -> str:
    m = _VERSION.search((root / "voiceclaude" / "__init__.py").read_text("utf-8"))
    return m.group(1) if m else ""


def download(info: dict, timeout: float = 120.0) -> Path:
    """Fetch the program zip from the first of info["urls"] that works and stage it; the staged root. A zip is
    only accepted when it matches the release's sha256 (when there is one) and holds the version check() found
    (a stale or wrong mirror is refused). info["via"] becomes the source it came from. Raises with every source's
    reason in words."""
    urls = list(info.get("urls") or ([("GitHub", info["url"])] if info.get("url") else []))
    if not urls:
        raise ValueError("没有下载地址：先 check_update")
    latest = str(info.get("latest") or "")
    want = str(info.get("sha256") or "").lower()
    errors: list[str] = []
    for name, url in urls:
        try:
            data = _get(url, timeout)
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            errors.append(f"{name}：{_reason(e)}")
            continue
        if want and hashlib.sha256(data).hexdigest() != want:
            errors.append(f"{name}：包的校验和对不上")
            continue
        try:
            root = _stage(data, latest)
        except (ValueError, zipfile.BadZipFile) as e:
            errors.append(f"{name}：{e}")
            continue
        info["via"] = name
        log.info("update %s staged at %s (%d bytes, via %s)", staged_version(root), root, len(data), name)
        return root
    raise RuntimeError("下载失败：" + "；".join(errors))


def from_zip(path: Path) -> Path:
    """A program zip brought by hand (GitHub out of reach, or an older version): staged the same way."""
    return _stage(Path(path).read_bytes())


def latest_staged() -> Path | None:
    """The program staged last."""
    base = update_dir() / "staged"
    for d in sorted(base.iterdir(), key=lambda d: d.stat().st_mtime, reverse=True) if base.is_dir() else []:
        if root := _root_in(d):
            return root
    return None


def apply(staged: Path, root: Path = ROOT) -> dict:
    """Copy the staged program files over the installed ones, after backing those up (update/backup-<version>).
    {"version", "backup", "requirements_changed"}. Files of PROGRAM that the new version no longer has are
    removed (a stale module must not shadow a new one)."""
    version = staged_version(staged)
    backup = update_dir() / f"backup-{__version__}"
    if backup.exists():
        shutil.rmtree(backup)
    backup.mkdir(parents=True)
    before_req = (root / "requirements.txt").read_text("utf-8") if (root / "requirements.txt").exists() else ""
    for name in PROGRAM:
        src, dst, bak = staged / name, root / name, backup / name
        if dst.exists():
            if dst.is_dir():
                shutil.copytree(dst, bak, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(dst, bak)
        if not src.exists():
            continue
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dst)
    after_req = (root / "requirements.txt").read_text("utf-8") if (root / "requirements.txt").exists() else ""
    log.info("update applied: %s -> %s (backup %s)", __version__, version, backup)
    return {"version": version, "backup": backup, "requirements_changed": before_req != after_req}


def latest_backup() -> Path | None:
    """The backup apply() made last (update/backup-<version>), None before the first update."""
    base = update_dir()
    if not base.is_dir():
        return None
    backups = [p for p in base.glob("backup-*") if (p / "voiceclaude" / "__init__.py").is_file()]
    if not backups:
        return None
    return max(backups, key=lambda p: (parse_version(p.name[len("backup-"):]), p.stat().st_mtime))


def undo_latest(root: Path = ROOT) -> str:
    """Put the last backup back; the version it holds. Raises when there is nothing to go back to."""
    backup = latest_backup()
    if backup is None:
        raise FileNotFoundError("没有可以退回的版本：还没更新过，或备份已删除")
    undo(backup, root)
    return backup.name[len("backup-"):]


def undo(backup: Path, root: Path = ROOT) -> None:
    """Put the backup back (the version from before apply)."""
    for name in PROGRAM:
        src, dst = backup / name, root / name
        if not src.exists():
            continue
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def words(info: dict) -> str:
    """check()'s result as one line for the window."""
    if info.get("error"):
        return f"检查更新没成：{info['error']}"
    via = f"；更新源：{info['via']}" if info.get("via") and info["via"] != "GitHub" else ""
    if info["newer"]:
        return f"有新版 {info['latest']}（现在 {info['current']}）：{info['summary'] or '无说明'}{via}"
    return f"已是最新（{info['current']}）{via}"
