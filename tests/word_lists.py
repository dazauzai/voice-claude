"""The lists that sounds.py reads come with the local voice, which is not there when the tests run. data/word_lists.json has as much of
them as the sentences of the tests need. After writing new sentences: python -m tests.word_lists FOLDER, the voice's."""
import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest import mock

from voiceclaude import config, sounds

DATA = Path(__file__).parent / "data" / "word_lists.json"
USED_BY = ("test_words.py", "test_sounds.py")  # (others use words that are in these)


def use(case) -> None:
    """For one test: these lists, and none read before."""
    folder, d = Path(tempfile.mkdtemp()), json.loads(DATA.read_text("utf-8"))
    (folder / "dict").mkdir()
    write = lambda name, rows: (folder / name).write_text("\n".join(rows) + "\n", "utf-8")
    write("dict/jieba.dict.utf8", [f"{w} {n} {d['kinds'].get(w, 'x')}" for w, n in d["often"].items()])
    write("dict/hmm_model.utf8", ["#a remark", *d["names"][:5], *(",".join(f"{c}:{p}" for c, p in row.items()) for row in d["names"][5:])])
    write("lexicon-zh.txt", [f"{c} {s}" for c, s in d["said"].items()])
    write("lexicon-us-en.txt", [f"{w} {s}" for w, s in d["english"].items()])
    for what, name, value in ((config, "TTS_DIR", folder), (sounds, "_lists", None), (sounds, "_missing", False)):
        p = mock.patch.object(what, name, value)
        p.start()
        case.addCleanup(p.stop)


def none(case) -> None:
    """For one test: a computer without the local voice."""
    for what, name, value in ((config, "TTS_DIR", Path(tempfile.mkdtemp())), (sounds, "_lists", None), (sounds, "_missing", False)):
        p = mock.patch.object(what, name, value)
        p.start()
        case.addCleanup(p.stop)


def _collect(folder: Path) -> None:
    text = "\n".join((Path(__file__).parent / name).read_text("utf-8") for name in USED_BY)
    runs = set(re.findall(f"[{sounds.HAN}]+", text))
    latin = {w.lower() for w in re.findall("[A-Za-z]+", text)} | {p.lower() for p in re.findall("[A-Z][a-z]+", text)}
    pieces = {r[i:j] for r in runs for i in range(len(r)) for j in range(i + 1, min(len(r), i + 8) + 1)}
    with mock.patch.object(sounds, "_NEW", ""):
        whole = sounds._Lists(folder)
    chars = sorted({c for r in runs for c in r})
    often = {w: n for w, n in whole.often.items() if w in pieces}
    ends = Counter()
    for w, n in whole.often.items():
        if len(w) > 1 and w not in pieces and w[-1] in chars:
            ends["㐀" + w[-1]] += n  # all the others that end in it
    often |= ends
    often["〇"] = 0
    others = sum(max(n - sounds._NOW, 0) for w, n in whole.often.items() if w in sounds._NEW.split() and w not in often)  # (sounds.py brings these itself)
    often["㐀"] = sum(n for w, n in whole.often.items() if w not in sounds._NEW.split()) + others - sum(n for w, n in often.items() if w not in sounds._NEW.split())  # and the rest
    kinds = {r[0]: r.split(" ")[2] for r in (folder / "dict/jieba.dict.utf8").read_text("utf-8").splitlines() if r[1:2] == " " and r[0] in chars}
    rows = [r for r in (folder / "dict/hmm_model.utf8").read_text("utf-8").splitlines() if r and not r.startswith("#")]
    names = rows[:5] + [{c: round(p[c], 1) for c in chars if c in p} for p in whole.is_a]
    english = dict(r.split(" ", 1) for r in whole.english.splitlines() if r.split(" ", 1)[0] in latin)
    DATA.write_text(json.dumps({"from": "jieba's dictionary and name model (MIT); Kokoro's lexicons (Apache 2.0)", "often": often, "kinds": kinds, "names": names,
                                "said": {c: f"{whole.said[c]} {whole.tone[c]}" for c in chars if c in whole.said}, "english": english},
                               ensure_ascii=False, indent=0), "utf-8")
    print(f"{len(often)} words, {len(chars)} characters, {len(english)} English words")


if __name__ == "__main__":
    _collect(Path(sys.argv[1]))
