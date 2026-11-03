"""The desktop pet's picture: the girl cut out of mascot_chibi.png (beige background made transparent by flood fill
from the corners; the fish beside her dropped, she is the largest piece), scaled to PET_HEIGHT and saved as
voiceclaude/assets/pet.png (RGBA). Run after the mascot picture changes."""
from pathlib import Path

from PIL import Image

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
ASSETS = ROOT / "voiceclaude" / "assets"
SRC = ASSETS / "mascot_chibi.png"
OUT = ASSETS / "pet.png"
PET_HEIGHT = 440  # the window scales it down; this keeps it crisp on a high-DPI screen
TOLERANCE = 30


def cut_out(im: Image.Image) -> Image.Image:
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()
    bg = px[2, 2][:3]
    seen = bytearray(w * h)
    stack = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
    while stack:
        x, y = stack.pop()
        if x < 0 or y < 0 or x >= w or y >= h or seen[y * w + x]:
            continue
        r, g, b, a = px[x, y]
        if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > TOLERANCE:
            continue
        seen[y * w + x] = 1
        px[x, y] = (r, g, b, 0)
        stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return im


def largest_piece(im: Image.Image) -> Image.Image:
    """Keep only the biggest connected opaque region (the girl), drop the rest (the fish, specks)."""
    w, h = im.size
    a = im.getchannel("A").load()
    label = [0] * (w * h)
    sizes = {}
    n = 0
    for sy in range(h):
        for sx in range(w):
            if a[sx, sy] == 0 or label[sy * w + sx]:
                continue
            n += 1
            stack = [(sx, sy)]
            label[sy * w + sx] = n
            count = 0
            while stack:
                x, y = stack.pop()
                count += 1
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if 0 <= nx < w and 0 <= ny < h and a[nx, ny] and not label[ny * w + nx]:
                        label[ny * w + nx] = n
                        stack.append((nx, ny))
            sizes[n] = count
    keep = max(sizes, key=sizes.get)
    px = im.load()
    for y in range(h):
        for x in range(w):
            if a[x, y] and label[y * w + x] != keep:
                r, g, b, _ = px[x, y]
                px[x, y] = (r, g, b, 0)
    return im


def main() -> None:
    im = largest_piece(cut_out(Image.open(SRC)))
    im = im.crop(im.getbbox())
    im = im.resize((round(im.width * PET_HEIGHT / im.height), PET_HEIGHT), Image.LANCZOS)
    im.save(OUT, optimize=True)
    print(OUT, im.size)


if __name__ == "__main__":
    main()
