"""Pet packs (桌宠包): one body and seven faces as a folder, the same shape as the bundled one in assets/ (pet.png,
pet/<face>.png, pet/clips.json). The user's packs live in ~/.voice-claude/pets/<name>/ and never in the repository
(a character someone else drew is theirs; the program ships the mechanism and its own default). [ui] pet_pack
names the one in use ("" = the bundled default). scripts/mascot/make_pet_pack.py makes a pack from a reference
picture or a description, on the user's own image-model credit.

Pure: folders and words only; the service's control paths, the window and the settings page call it."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from . import paths

log = logging.getLogger(__name__)

NAME_MAX = 20
DEFAULT = ""  # the bundled pet
ASSETS = Path(__file__).resolve().parent / "assets"
FACES = ("listening", "thinking", "speaking", "question", "approval", "done", "error")


def packs_dir() -> Path:
    return paths.HOME_DIR / "pets"


def clean_name(name: str) -> str:
    """A pack name as a folder name: trimmed, no path characters, at most NAME_MAX; "" when unusable."""
    n = " ".join(str(name or "").split())
    if n in ("默认", "default"):
        return DEFAULT
    if not n or len(n) > NAME_MAX or any(c in n for c in '\\/:*?"<>|') or n.startswith("."):
        return ""
    return n


def pack_dir(name: str) -> Path:
    return packs_dir() / name


def is_pack(d: Path) -> bool:
    """A folder with a body and at least one face sheet with its clips.json."""
    return (d / "pet.png").is_file() and (d / "pet" / "clips.json").is_file()


def faces_in(d: Path) -> list[str]:
    return [f for f in FACES if (d / "pet" / f"{f}.png").is_file()]


def names() -> list[str]:
    base = packs_dir()
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and is_pack(p))


def resolve(name: str) -> tuple[Path, Path, str]:
    """(picture, face_dir, name) for the pack to show: the user's when it exists, else the bundled default."""
    n = clean_name(name)
    if n and is_pack(pack_dir(n)):
        return pack_dir(n) / "pet.png", pack_dir(n) / "pet", n
    if n:
        log.warning("pet pack %r is not there; the default pet", n)
    return ASSETS / "pet.png", ASSETS / "pet", DEFAULT


def describe(name: str) -> str:
    d = pack_dir(name)
    faces = faces_in(d)
    return f"「{name}」（{len(faces)} 张脸）" if len(faces) < len(FACES) else f"「{name}」"


def listing(current: str = "") -> str:
    """What pet_pack_list says: the packs on this machine and the one in use."""
    ns = names()
    now = clean_name(current)
    if not ns:
        return "还没有自己的桌宠包，用的是自带的。做一个：pet_pack_create（名字 + 参考图或一段形象描述）。"
    rows = [describe(n) + ("（现在）" if n == now else "") for n in ns]
    return "桌宠包：" + "；".join(rows) + "；自带的默认" + ("（现在）" if not now else "") + "。"


def delete(name: str) -> tuple[bool, str]:
    n = clean_name(name)
    if not n or not is_pack(pack_dir(n)):
        return False, f"没有叫「{name}」的桌宠包。"
    shutil.rmtree(pack_dir(n), ignore_errors=True)
    log.info("pet pack %s deleted", n)
    return True, f"桌宠包「{n}」删掉了。"


def make_command(python: str, script: Path, name: str, prompt: str = "", image: str = "") -> str:
    """The background job that makes a pack (scripts/mascot/make_pet_pack.py), as one command line."""
    parts = [f'"{python}"', "-X", "utf8", f'"{script}"', "--name", f'"{name}"']
    if image:
        parts += ["--image", f'"{image}"']
    elif prompt:
        parts += ["--prompt", '"' + prompt.replace('"', "'") + '"']
    return " ".join(parts)
