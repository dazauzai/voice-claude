"""Download the speech models (about 640 MB) into models/, and the optional wake-word model (31 MB download, 8 MB kept).

Sources: the sherpa-onnx GitHub releases (archives), or the same files on Hugging Face, directly or through the
hf-mirror.com mirror that is fast in mainland China. auto takes the one the files really come quickly from. The
Hugging Face copies of the two big models were compared file by file with the GitHub archives (2026-10-23: same 10 +
377 files, same sizes). The Silero VAD file (630 KB) in this exact version and the wake-word model are only on GitHub
(the Hugging Face copy of the latter is a WebAssembly package): where GitHub is slow or blocked they come through a
relay, checked against their sha256. Without either, an older Silero VAD from Hugging Face is used (sherpa-onnx reads
both), the wake word is skipped, and everything else still installs.

    .venv\\Scripts\\python scripts\\download_models.py [--source auto|github|hf|hf-mirror] [--yes] [--dest DIR]
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
GITHUB = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
HOSTS = {"hf": "https://huggingface.co", "hf-mirror": "https://hf-mirror.com"}

ASR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
TTS = "kokoro-multi-lang-v1_1"
VAD = "silero_vad.onnx"
KWS = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"  # the wake word (standby); optional
KWS_ARCHIVE = "kws-models/" + KWS + ".tar.bz2"
KWS_FILES = ("encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx", "decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
             "joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx", "tokens.txt", "en.phone")  # what voiceclaude/wake.py loads
# target in models/ -> (GitHub release path, Hugging Face repo, files to skip there)
MODEL_SOURCES = {
    ASR: ("asr-models/" + ASR + ".tar.bz2", "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
          {".gitattributes", "model.onnx"}),  # model.onnx is the 900 MB float version; we use model.int8.onnx
    TTS: ("tts-models/" + TTS + ".tar.bz2", "csukuangfj/kokoro-multi-lang-v1_1", {".gitattributes"}),
    VAD: ("asr-models/" + VAD, "csukuangfj/vad", None),  # None: only the one file below, from Hugging Face
}
RELAYS = ("https://gh-proxy.com/", "https://ghproxy.net/")  # GitHub for China, as in config.UPDATE_PROXIES: prefixes put before its address
SHA256 = {VAD: "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
          KWS: "68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6"}  # the archive (32885699 bytes)
TIMEOUT = 60
TRIES = 3
GOOD_SPEED = 1.5e6  # bytes a second: seven minutes for all of it
# all but the first: what came is not what was asked for (a sign-in page of the network, say)
FAILED = (OSError, EOFError, ValueError, tarfile.TarError, http.client.HTTPException)

LICENSES = [
    ("SenseVoice-Small（语音识别，FunAudioLLM / FunASR）", "FunASR Model License v1.1：可用、可改、可分享，要求署名并保留模型名；写明“仅供参考学习”",
     "https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE"),
    ("Silero VAD（判断说完了）", "MIT", "https://github.com/snakers4/silero-vad/blob/master/LICENSE"),
    ("Kokoro-82M 多语言 v1.1（朗读，hexgrad；含 espeak-ng 数据和 cppjieba 词典）", "Apache-2.0（espeak-ng-data 为 GPL-3.0，cppjieba 词典为 MIT）",
     "https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh"),
    ("sherpa-onnx 唤醒词模型 kws-zipformer-zh-en-3M（k2-fsa，可选）", "Apache-2.0",
     "https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html"),
]


def show_licenses(ask: bool = True) -> None:
    """These models are not ours: print their licenses and let the user agree before downloading."""
    print("要下载的语音模型不属于 voice-claude，各有自己的许可证：")
    for name, lic, url in LICENSES:
        print(f"  - {name}\n      {lic}\n      {url}")
    print("详见仓库里的 NOTICE.md。")
    if ask:
        try:
            input("按回车继续下载（Ctrl+C 取消）…")
        except EOFError:
            pass


# ---------- plumbing ----------

def speed(url: str, seconds: float = 5.0) -> float:
    """Bytes a second that come from url in the first few seconds, connecting included; 0 when nothing does. It stops
    as soon as the speed is good enough."""
    t, got = time.monotonic(), 0
    try:
        with urllib.request.urlopen(url, timeout=seconds) as r:
            while got < GOOD_SPEED * seconds and time.monotonic() - t < seconds and (chunk := r.read1(1 << 16)):
                got += len(chunk)
    except Exception:
        pass
    return got / max(time.monotonic() - t, 0.001)


def pick_source() -> str:
    """auto: measured on the biggest file of each, since a host that answers at once may still send at a crawl. GitHub
    when it is good enough, then the mirror, then Hugging Face itself; else the fastest of them."""
    archive, repo, _ = MODEL_SOURCES[TTS]
    speeds = {}
    for name, url in (("github", f"{GITHUB}/{archive}"), *((n, f"{HOSTS[n]}/{repo}/resolve/main/model.onnx") for n in ("hf-mirror", "hf"))):
        speeds[name] = speed(url)
        if speeds[name] >= GOOD_SPEED:
            return name
    return max(speeds, key=speeds.get)


def fetch(url: str, dest: Path, size: int | None = None, show: bool = True, sha: str = "", tries: int = TRIES) -> None:
    """Download url to dest, each try going on where the last one broke off (also one of an earlier run); only tries that
    brought next to nothing are counted. dest is there only once everything has come: the size, and the sha256 where one
    is known."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.name}.{zlib.crc32(url.encode()):08x}.part")  # another source's may be another file
    failed = 0
    while True:
        done = before = part.stat().st_size if part.exists() else 0
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={done}-"} if done else {})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                if r.status != 206:
                    done = 0
                length = int(r.headers.get("Content-Length") or 0)
                total = size or (done + length if length else 0)
                with open(part, "ab" if done else "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        if show and total:
                            sys.stdout.write(f"\r  {done * 100 // total:3d}%  {done >> 20} / {total >> 20} MB")
                            sys.stdout.flush()
            if show and total:
                print()
            if total and done < total:
                raise OSError(f"断了：应为 {total} 字节，收到 {done}")
            if total and done != total or sha and sha256(part) != sha:
                part.unlink()
                raise OSError("收到的不是这个文件")
            part.replace(dest)
            for left in dest.parent.iterdir():  # begun from another source
                if left.name.startswith(dest.name + ".") and left.name.endswith(".part") and left.is_file():
                    left.unlink()
            return
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 416:  # what is there does not fit the file any more
                part.unlink(missing_ok=True)
            brought = (part.stat().st_size if part.exists() else 0) - before
            failed = 0 if brought >= 1 << 20 else failed + 1
            if show:
                print(f"\n  没下完（{e}）" + ("，接着下…" if failed < tries else ""))
            if failed >= tries:
                raise OSError(f"下载 {url} 失败：{e}") from e
            time.sleep(2 * failed or 1)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch_github(rel: str, dest: Path, sha: str, relays_first: bool) -> None:
    """A file that only GitHub has: from there, or through a relay. The sha256 says that it is the same one."""
    url = f"{GITHUB}/{rel}"
    urls = [r + url for r in RELAYS]
    last = None
    for u in [*urls, url] if relays_first else [url, *urls]:
        try:
            return fetch(u, dest, sha=sha, tries=1)
        except OSError as e:
            last = e
    raise OSError(last)


def hf_files(host: str, repo: str) -> list[tuple[str, int]]:
    url = f"{host}/api/models/{repo}/tree/main?recursive=true"
    for left in reversed(range(TRIES)):
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
                tree = json.load(r)
            break
        except FAILED:
            if not left:
                raise
            time.sleep(1)
    return [(x["path"], int(x.get("size") or 0)) for x in tree if x.get("type") == "file"]


# ---------- the three models ----------

NAMES = {ASR: "语音识别", VAD: "断句", TTS: "朗读"}


def from_github(target: str, dest_root: Path, relays_first: bool = False) -> None:
    rel = MODEL_SOURCES[target][0]
    print(f"  {NAMES.get(target, target)}")
    tmp = dest_root / Path(rel).name
    if tmp.suffix == ".bz2":
        fetch(f"{GITHUB}/{rel}", tmp)
        part = dest_root / (target + ".extract")  # a stopped extraction must not look like a finished model
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        with tarfile.open(tmp, "r:bz2") as tar:
            safe_extract(tar, part)
        (part / target).replace(dest_root / target)  # the archive's top folder is the model's name
        shutil.rmtree(part, ignore_errors=True)
        tmp.unlink()
    else:
        fetch_github(rel, dest_root / target, SHA256[target], relays_first)


def safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    """extractall without leaving dest; the filter= argument only exists from Python 3.11.4."""
    if hasattr(tarfile, "data_filter"):
        tar.extractall(dest, filter="data")
        return
    root = dest.resolve()
    for m in tar.getmembers():
        if m.issym() or m.islnk() or not (dest / m.name).resolve().is_relative_to(root):
            raise OSError(f"压缩包里有不安全的路径：{m.name}")
    tar.extractall(dest)


def from_hf(target: str, dest_root: Path, host: str) -> None:
    _, repo, skip = MODEL_SOURCES[target]
    if skip is None:  # the VAD: one file
        files = [(p, s) for p, s in hf_files(host, repo) if p == VAD]
        print(f"  {NAMES[VAD]}（备用来源）")
        fetch(f"{host}/{repo}/resolve/main/{VAD}", dest_root / target, files[0][1] if files else None)
        return
    files = [(p, s) for p, s in hf_files(host, repo) if p not in skip]
    total = sum(s for _, s in files)
    print(f"  {NAMES.get(target, target)}")
    tmpdir = dest_root / (target + ".part")
    done = 0
    for i, (path, size) in enumerate(files, 1):
        out = tmpdir / path
        if not (out.exists() and out.stat().st_size == size):
            encoded = urllib.parse.quote(path, safe="/")
            fetch(f"{host}/{repo}/resolve/main/{encoded}", out, size, show=size > (8 << 20))
        done += size
        sys.stdout.write(f"\r  {i}/{len(files)} 个文件，{done >> 20} / {total >> 20} MB")
        sys.stdout.flush()
    print()
    tmpdir.replace(dest_root / target)


def kws_from_github(dest_root: Path, relays_first: bool = False) -> None:
    """The wake-word model: only the five files wake.py loads are kept (the archive also has float32 copies, a
    lower-latency variant and test recordings)."""
    print("  唤醒词")
    tmp = dest_root / Path(KWS_ARCHIVE).name
    fetch_github(KWS_ARCHIVE, tmp, SHA256[KWS], relays_first)
    part = dest_root / (KWS + ".extract")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        with tarfile.open(tmp, "r:bz2") as tar:
            safe_extract(tar, part)
        keep = part / KWS / "keep"
        keep.mkdir()
        for name in KWS_FILES:
            (part / KWS / name).replace(keep / name)
        keep.replace(dest_root / KWS)
    finally:
        shutil.rmtree(part, ignore_errors=True)
        tmp.unlink(missing_ok=True)


def tidy(dest_root: Path) -> None:
    """What a download from another source had got to (hundreds of MB), once the model is here."""
    for target, (rel, _, skip) in MODEL_SOURCES.items():
        if (dest_root / target).exists() and skip is not None:
            for left in dest_root.glob(Path(rel).name + "*"):
                with contextlib.suppress(OSError):  # in use
                    left.unlink()
            for left in (target + ".part", target + ".extract"):
                shutil.rmtree(dest_root / left, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="下载语音模型（约 640 MB）")
    ap.add_argument("--source", choices=["auto", "github", "hf", "hf-mirror"], default="auto")
    ap.add_argument("--yes", action="store_true", help="不显示许可证、不停下来（许可证见 NOTICE.md）")
    ap.add_argument("--dest", default=str(MODELS))
    ap.add_argument("--only", nargs="*", default=None, help=argparse.SUPPRESS)  # tests: some of the three models
    a = ap.parse_args(argv)
    dest_root = Path(a.dest)
    dest_root.mkdir(parents=True, exist_ok=True)
    vad = dest_root / VAD
    if vad.is_file() and vad.stat().st_size < 600_000:  # an earlier version kept one that was cut short
        vad.unlink()
    tidy(dest_root)
    todo = [t for t in MODEL_SOURCES if not (dest_root / t).exists() and (a.only is None or t in a.only)]
    wake = not (dest_root / KWS).exists() and (a.only is None or KWS in a.only)
    if not todo and not wake:
        print("  已有，跳过。")
        return 0
    if not a.yes:  # run by hand: the licenses once (install.bat passes --yes; they are in NOTICE.md)
        show_licenses(ask=True)
    source = a.source
    if source == "auto":
        print("  正在比较下载源…")
        source = pick_source()
    print("  从 " + {"github": "github.com"}.get(source, HOSTS.get(source, "").removeprefix("https://")) + " 下载")
    for target in todo:
        try:
            if source == "github":
                try:
                    from_github(target, dest_root)
                except FAILED:
                    print("  GitHub 连不上，改用国内镜像")
                    from_hf(target, dest_root, HOSTS["hf-mirror"])
            elif target == VAD:  # the exact version lives only on GitHub; try it first, it is small
                try:
                    from_github(target, dest_root, relays_first=True)
                except FAILED:
                    from_hf(target, dest_root, HOSTS[source])
            else:
                from_hf(target, dest_root, HOSTS[source])
        except FAILED as e:
            print(f"没下载成功：{target}\n  原因：{e}\n  网络好一点时再运行一次就行，已下好的不会重下。")
            return 1
    tidy(dest_root)
    if wake:
        try:
            kws_from_github(dest_root, relays_first=source != "github")
        except FAILED as e:  # optional: everything else works without it
            print(f"  唤醒词模型没下载（只有 GitHub 上有）：{e}\n  其他功能不受影响；网络好一点时再运行一次就行。")
    print("  完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
