"""The desktop pet's faces (docs/pet-design.md, "素材一致性"): one body, many faces.

Step 1, `--generate`: for each expression, ask the image generator (Codex ImageGen, scripts/mascot/generate_codex.py)
for the whole character in exactly the reference's pose with only the face changed; the raw pictures land in
RAW_DIR (not in the repo). Step 2, `--compose`: cut each raw picture out, scale it to the base body (pet.png),
find where its face sits by matching the base's face region, and paste only the face oval onto the base body,
feathered at the edge, so the body, hair and clothes are the same pixels in every face. Output:
voiceclaude/assets/pet/<face>.png at pet.png's size, plus clips.json (which file each face uses, and the mouth box
cut from speaking.png that is laid over any face while she talks).

    python scripts/mascot/make_pet_faces.py --generate [--only done,error] [--raw-dir DIR]
    python scripts/mascot/make_pet_faces.py --compose [--raw-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
ASSETS = ROOT / "voiceclaude" / "assets"
BASE = ASSETS / "pet.png"
REF = ASSETS / "mascot_chibi.png"
DESIGN = ROOT / "docs" / "mascot" / "design.md"
OUT_DIR = ASSETS / "pet"
RAW_DIR = Path(os.environ.get("PET_FACES_RAW", str(HERE / "pet_faces_raw")))

# Only the face changes. Hands, hair, head angle and framing stay as in the reference.
FACES = {
    "listening": "eyes bright, wide open and attentive, eyebrows slightly raised, a small open-mouthed smile: she is "
                 "listening closely to someone talking to her",
    "thinking": "eyes looking up and off to one side, one eyebrow raised, lips pressed together and pulled a little to "
                "the side: a thoughtful, puzzling-it-out face",
    "speaking": "mouth clearly open mid-word as if talking, showing a little of the upper teeth, eyes normal and "
                "friendly, eyebrows relaxed",
    "question": "eyes wide and curious looking straight at the viewer, eyebrows raised, mouth a small round 'o': she "
                "has just asked a question and is waiting for the answer",
    "approval": "an earnest, hopeful face: eyes wide and sincere looking straight at the viewer, eyebrows raised and "
                "drawn slightly together, a small closed-mouth smile: she is asking for permission and waiting",
    "done": "delighted: both eyes closed in happy upward arcs, a big open smile, cheeks extra pink: she just finished "
            "something and is pleased",
    "error": "dismayed: eyebrows drawn down and together, eyes looking down, a small wobbly frown, one sweat drop by "
             "her temple: something went wrong",
}
# The face oval, as a fraction of the base body's width and height (pet.png is the girl cut out, feet at the bottom,
# hair at the top): the centre and half-axes. Tuned by looking at pet.png; --compose prints the pixel box.
FACE_CX, FACE_CY, FACE_RX, FACE_RY = 0.50, 0.25, 0.13, 0.08  # brows to chin, cheek to cheek; hair and headphones outside
MOUTH = (0.505, 0.283, 0.045, 0.02)  # the mouth box, same convention, cut from speaking.png
SEARCH = 0.06  # how far (fraction of height) the generated face may sit from the base's, when matching


def prompt_block() -> str:
    doc = DESIGN.read_text("utf-8")
    block = re.search(r"```\n(Full-body illustration.*?)```", doc, re.S).group(1).strip()
    return block.replace("plain cream background, standing pose, three-quarter or front view, character and fish fully in frame.",
                         "plain solid warm ivory-beige background (#F5EADD).")


def request_for(name: str, ref: Path = REF, head: str | None = None) -> dict:
    """`head` describes the character (the bundled pet's design-book prompt by default; a pack's generic "the same
    character as the reference"); `ref` is the picture copied except for the face."""
    prompt = (
        f"{head if head is not None else prompt_block()}\n\nThis picture is an EXPRESSION VARIANT of the reference image. Reproduce the reference "
        f"EXACTLY: the same pose, the same hands and arms, the same head angle (no tilt), the same hair, the same "
        f"framing, size and position in the picture, any companion or prop sitting in the same place, the same "
        f"background colour. Change ONLY the facial expression: {FACES[name]}. Semi-chibi, about 2.8 heads tall, "
        f"as in the reference. Frosted, matte, slightly grainy colour-pencil finish as in the reference. 1:1 square. "
        f"No text, no letters, no logos, no watermark, no signature."
    )
    return {
        "prompt": prompt,
        "references": [{"id": "locked-design", "path": str(ref), "roles": ["identity", "style", "costume", "pose_action", "composition"],
                        "instruction": "copy this picture exactly except for the facial expression"}],
        "aspect_ratio": "1:1",
        "resolution": {"mode": "provider-native", "width": None, "height": None},
        "output": {"format": "png", "alpha": False},
    }


def generate(only: list[str], raw_dir: Path, ref: Path = REF, head: str | None = None) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    for name in FACES:
        if only and name not in only:
            continue
        out = raw_dir / f"{name}.png"
        if out.exists():
            print(name, "exists, skipped")
            continue
        req = raw_dir / f"req_{name}.json"
        req.write_text(json.dumps(request_for(name, ref, head), ensure_ascii=False, indent=1), "utf-8")
        print(name, "generating…", flush=True)
        r = subprocess.run([sys.executable, str(HERE / "generate_codex.py"), "--request", str(req), "--output", str(out), "--timeout", "420"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(r.stdout[-600:], r.stderr[-600:], flush=True)
        print(name, "ok" if out.exists() else "FAILED", flush=True)


# ---------- compose ----------

def cut_out(im: Image.Image, tolerance: int = 30) -> Image.Image:
    sys.path.insert(0, str(HERE))
    from make_pet import cut_out as _cut, largest_piece
    return largest_piece(_cut(im))


def fit_to_base(gen: Image.Image, base: Image.Image) -> Image.Image:
    """The generated girl, cut out, scaled to the base's height, feet at the bottom, centred: a picture the base's
    size."""
    g = cut_out(gen)
    g = g.crop(g.getbbox())
    g = g.resize((max(1, round(g.width * base.height / g.height)), base.height), Image.LANCZOS)
    canvas = Image.new("RGBA", base.size, (0, 0, 0, 0))
    canvas.alpha_composite(g, ((base.width - g.width) // 2, 0))
    return canvas


def face_box(size: tuple[int, int], spec=(FACE_CX, FACE_CY, FACE_RX, FACE_RY)) -> tuple[int, int, int, int]:
    w, h = size
    cx, cy, rx, ry = spec
    return int((cx - rx) * w), int((cy - ry) * h), int((cx + rx) * w), int((cy + ry) * h)


def best_offset(base: Image.Image, cand: Image.Image, box: tuple[int, int, int, int], search: int) -> tuple[int, int]:
    """Where the candidate's face sits relative to the base's: the shift (dx, dy) within ±search that makes the
    candidate's region best match the base's face region, by luminance correlation of the surroundings (skin, hair
    line, headphones) — the expression itself differs, the frame around it does not."""
    def lum(im: Image.Image) -> np.ndarray:
        a = np.asarray(im.convert("L"), dtype=np.float32)
        return a - a.mean()
    x0, y0, x1, y1 = box
    pad = (x1 - x0) // 2
    ref = lum(base.crop((x0 - pad, y0 - pad, x1 + pad, y1 + pad)))
    best, best_d = -1e18, (0, 0)
    for dy in range(-search, search + 1, 2):
        for dx in range(-search, search + 1, 2):
            c = lum(cand.crop((x0 - pad + dx, y0 - pad + dy, x1 + pad + dx, y1 + pad + dy)))
            if c.shape != ref.shape:
                continue
            score = float((ref * c).sum() / (np.sqrt((ref * ref).sum() * (c * c).sum()) + 1e-6))
            if score > best:
                best, best_d = score, (dx, dy)
    return best_d


def oval_mask(size: tuple[int, int], box: tuple[int, int, int, int], feather: int) -> Image.Image:
    from PIL import ImageDraw
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).ellipse(box, fill=255)
    return m.filter(ImageFilter.GaussianBlur(feather))


def compose(raw_dir: Path, base: Path = BASE, out_dir: Path = OUT_DIR) -> None:
    base = Image.open(base).convert("RGBA")
    OUT_DIR = out_dir  # noqa: N806  (the bundled pet's folder by default; a pack's pet/ folder)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    box = face_box(base.size)
    search = int(SEARCH * base.height)
    print("face box", box, "search ±", search)
    clips = {"faces": {}, "mouth": face_box(base.size, MOUTH)}
    for name in FACES:
        raw = raw_dir / f"{name}.png"
        if not raw.exists():
            print(name, "no raw picture, skipped")
            continue
        cand = fit_to_base(Image.open(raw), base)
        dx, dy = best_offset(base, cand, box, search)
        # move the candidate so its face lands on the base's face box
        shifted = cand.transform(base.size, Image.AFFINE, (1, 0, dx, 0, 1, dy), resample=Image.BICUBIC)
        mask = oval_mask(base.size, box, feather=6)
        # only where the base is opaque, so no new silhouette appears
        mask = Image.fromarray(np.minimum(np.asarray(mask), np.asarray(base.getchannel("A"))))
        out = Image.composite(shifted, base, mask)
        out.putalpha(base.getchannel("A"))
        out.save(OUT_DIR / f"{name}.png", optimize=True)
        clips["faces"][name] = {"file": f"{name}.png", "shift": [dx, dy]}
        print(name, "shift", (dx, dy))
    (OUT_DIR / "clips.json").write_text(json.dumps(clips, ensure_ascii=False, indent=1), "utf-8")
    print("wrote", OUT_DIR / "clips.json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--generate", action="store_true")
    ap.add_argument("--compose", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--raw-dir", default=str(RAW_DIR))
    a = ap.parse_args()
    raw_dir = Path(a.raw_dir)
    if a.generate:
        generate([s for s in a.only.split(",") if s], raw_dir)
    if a.compose:
        compose(raw_dir)
    if not (a.generate or a.compose):
        ap.print_help()


if __name__ == "__main__":
    main()
