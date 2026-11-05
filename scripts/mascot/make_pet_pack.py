"""Make a pet pack (桌宠包) for voice-claude: a body and seven faces in ~/.voice-claude/pets/<name>/, from a
reference picture of the character (a standing, front-facing picture on a plain background works best; semi-chibi
proportions like the bundled pet give the best faces) or from a description of the character (then the reference
is generated first). The faces are generated through the local Codex CLI's ImageGen on the user's own login (about
30–90 s each, eight pictures for a pack from a description, seven from a picture), then only the face oval is
pasted onto the cut-out body, so the body never changes between faces. Runs as a background job started by the
pet_pack_create tool; its output is the job's log.

    python scripts/mascot/make_pet_pack.py --name 小鲸 --image C:\\path\\to\\reference.png
    python scripts/mascot/make_pet_pack.py --name 小鲸 --prompt "a small round blue whale girl with headphones"
    options: --out DIR (default ~/.voice-claude/pets/<name>), --raw-dir DIR (the generated pictures, kept for a rerun)"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
import make_pet  # noqa: E402
import make_pet_faces as faces  # noqa: E402

from voiceclaude import paths  # noqa: E402

STYLE_REF = ROOT / "voiceclaude" / "assets" / "mascot_chibi.png"  # framing and proportions only, for a described character


def say(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def generate_reference(prompt: str, out: Path) -> None:
    """A standing, front-facing picture of the described character, framed like the bundled pet."""
    req = {
        "prompt": (f"Full-body illustration of {prompt}. A semi-chibi character about 2.8 heads tall, standing straight, "
                   f"front view, arms slightly away from the body, feet together, a neutral friendly expression with a small "
                   f"smile, even lighting, clean line art with soft flat colours, plain solid warm ivory-beige background "
                   f"(#F5EADD), the character fully in frame with generous margins, nothing else in the picture. 1:1 square. "
                   f"No text, no letters, no logos, no watermark, no signature."),
        "references": [{"id": "framing", "path": str(STYLE_REF), "roles": ["composition", "proportion"],
                        "instruction": "only the framing, the pose and the head-to-body proportions; this is a DIFFERENT character"}],
        "aspect_ratio": "1:1",
        "resolution": {"mode": "provider-native", "width": None, "height": None},
        "output": {"format": "png", "alpha": False},
    }
    req_path = out.with_suffix(".json")
    req_path.write_text(json.dumps(req, ensure_ascii=False, indent=1), "utf-8")
    r = subprocess.run([sys.executable, str(HERE / "generate_codex.py"), "--request", str(req_path), "--output", str(out), "--timeout", "420"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not out.exists():
        sys.exit(f"参考图没生成出来：{(r.stdout + r.stderr)[-800:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--image", default="")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--raw-dir", default="")
    a = ap.parse_args()
    name = " ".join(a.name.split())
    if not name or any(c in name for c in '\\/:*?"<>|'):
        sys.exit("名字不能当文件夹名")
    if not a.image and not a.prompt:
        sys.exit("要给一张参考图（--image）或一段形象描述（--prompt）")
    out = Path(a.out) if a.out else paths.HOME_DIR / "pets" / name
    raw = Path(a.raw_dir) if a.raw_dir else paths.HOME_DIR / "pets" / f".raw-{name}"
    out.mkdir(parents=True, exist_ok=True)
    raw.mkdir(parents=True, exist_ok=True)
    say(f"桌宠包「{name}」→ {out}")

    ref = raw / "reference.png"
    if a.image:
        src = Path(a.image).expanduser()
        if not src.is_file():
            sys.exit(f"参考图不存在：{src}")
        shutil.copyfile(src, ref)
        say(f"参考图：{src}")
    elif not ref.exists():
        say("第 1 步：按描述生成参考图（约 1 分钟）…")
        generate_reference(a.prompt, ref)
    say("抠出身体…")
    body = make_pet.largest_piece(make_pet.cut_out(Image.open(ref)))
    bbox = body.getbbox()
    if bbox is None:
        sys.exit("参考图抠不出来：背景要是纯色的")
    body = body.crop(bbox)
    body = body.resize((round(body.width * make_pet.PET_HEIGHT / body.height), make_pet.PET_HEIGHT), Image.LANCZOS)
    body.save(out / "pet.png", optimize=True)
    say(f"身体 {body.size}")

    head = ("Full-body illustration of EXACTLY the same character as the reference image, in exactly the same art style, "
            "colours and line quality. Plain solid warm ivory-beige background (#F5EADD).")
    say("生成七张表情（每张约 1 分钟，已有的跳过）…")
    faces.generate([], raw, ref=ref, head=head)
    missing = [f for f in faces.FACES if not (raw / f"{f}.png").exists()]
    if missing:
        say(f"这些表情没生成出来，先用身体的脸：{', '.join(missing)}")
    say("把脸贴回身体…")
    faces.compose(raw, base=out / "pet.png", out_dir=out / "pet")
    got = [f for f in faces.FACES if (out / "pet" / f"{f}.png").exists()]
    say(f"做好了：{out}（{len(got)} 张脸）。说「换成{name}的桌宠」或用 pet_switch 换上。")


if __name__ == "__main__":
    main()
