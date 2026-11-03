"""The bundled skill set: skills/ in the repository is a Claude Code plugin (skills/.claude-plugin/plugin.json +
skills/skills/<name>/SKILL.md), loaded by every line with --plugin-dir; skills/README.md is the intro every line
reads at the start. This module reads the intro, checks the skills (so a skill out of step with the program is a
failed test, not a surprise for a user) and lists them for engines without a skill mechanism (Codex)."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from .config import ROOT

log = logging.getLogger(__name__)

SKILLS_ROOT = ROOT / "skills"  # the plugin root (--plugin-dir)
SKILLS_DIR = SKILLS_ROOT / "skills"  # one folder per skill
INTRO_FILE = SKILLS_ROOT / "README.md"  # the intro: for people, and the first thing every line reads
REQUIRED_HEADINGS = ("## 摊牌", "## 选择", "## 验证")  # the three a skill cannot do without
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _frontmatter(text: str) -> dict[str, str] | None:
    """The key: value block between the opening and closing --- lines; None when there is no such block."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return out
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return None


def _problems(folder: Path) -> list[str]:
    f = folder / "SKILL.md"
    if not f.is_file():
        return ["没有 SKILL.md"]
    try:
        text = f.read_text("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return [f"SKILL.md 读不出：{e}"]
    out = []
    fm = _frontmatter(text)
    if fm is None:
        out.append("开头缺 --- 包起来的 frontmatter")
        fm = {}
    if not fm.get("name"):
        out.append("frontmatter 缺 name")
    elif fm["name"] != folder.name:
        out.append(f"name「{fm['name']}」和文件夹名不一致")
    if not fm.get("description"):
        out.append("frontmatter 缺 description")
    if not _NAME.match(folder.name):
        out.append("文件夹名要用小写英文、数字和连字符")
    heads = {line.strip() for line in text.splitlines() if line.startswith("## ")}
    missing = [h for h in REQUIRED_HEADINGS if h not in heads]
    if missing:
        out.append("缺小标题 " + "、".join(missing))
    return out


def check(root: Path = SKILLS_DIR) -> list[str]:
    """One line per problem, "<folder>: <problem>"; [] when every skill is in order. A missing root is one problem."""
    if not root.is_dir():
        return [f"{root.name}: 技能文件夹不在（{root}）"]
    out = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        out += [f"{folder.name}: {p}" for p in _problems(folder)]
    return out


def listing(root: Path = SKILLS_DIR) -> list[tuple[str, str, Path]]:
    """(name, description, SKILL.md path) of every skill in order, skipping the ones with problems."""
    if not root.is_dir():
        return []
    out = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if _problems(folder):
            continue
        fm = _frontmatter((folder / "SKILL.md").read_text("utf-8")) or {}
        out.append((folder.name, fm.get("description", ""), folder / "SKILL.md"))
    return out


def intro() -> str:
    """The intro (skills/README.md) as one text; "" when it cannot be read (said in the log, never raised: a line
    starts without it)."""
    try:
        return INTRO_FILE.read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError) as e:
        log.warning("skills intro not read (%s): %s", INTRO_FILE, e)
        return ""


def codex_listing_text(root: Path = SKILLS_DIR) -> str:
    """For an engine without a skill mechanism: where the skills are and what each is, one line per skill; "" when
    there are none."""
    items = listing(root)
    if not items:
        return ""
    return f"技能文件夹：{root}\n" + "\n".join(f"- {name}：{desc}（{path}）" for name, desc, path in items)
