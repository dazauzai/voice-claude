"""scripts/download_models.py and install.py without the network: source choice, the Hugging Face file-by-file path
(skipped files, sizes, the .part folder), the GitHub path, the Silero VAD fallback when GitHub is unreachable, and
downloads that break off (a server of our own on 127.0.0.1)."""
import hashlib
import importlib.util
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("download_models", ROOT / "scripts" / "download_models.py")
dm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dm)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.dest = Path(tempfile.mkdtemp())
        self.fetched = []

        def fake_fetch(url, dest, size=None, **kw):
            self.fetched.append(url)
            if "unreachable" in getattr(self, "mode", "") and "github.com" in url:
                raise OSError("connection reset")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * (size or 3))
        trees = {
            dm.MODEL_SOURCES[dm.ASR][1]: [(".gitattributes", 1), ("model.onnx", 900), ("model.int8.onnx", 230), ("tokens.txt", 5)],
            dm.MODEL_SOURCES[dm.TTS][1]: [(".gitattributes", 1), ("model.onnx", 300), ("espeak-ng-data/en_dict", 7)],
            dm.MODEL_SOURCES[dm.VAD][1]: [("silero_vad.onnx", 11), ("Obama.mov", 999)],
        }
        for p in (mock.patch.object(dm, "fetch", fake_fetch),
                  mock.patch.object(dm, "hf_files", lambda host, repo: trees[repo])):
            p.start()
            self.addCleanup(p.stop)

    def test_hugging_face_mirror(self):
        rc = dm.main(["--source", "hf-mirror", "--yes", "--dest", str(self.dest)])
        self.assertEqual(rc, 0)
        asr = self.dest / dm.ASR
        self.assertTrue((asr / "model.int8.onnx").exists())
        self.assertFalse((asr / "model.onnx").exists())  # the 900 MB float model is not needed
        self.assertFalse((asr / ".gitattributes").exists())
        self.assertTrue((self.dest / dm.TTS / "espeak-ng-data" / "en_dict").exists())
        self.assertFalse((self.dest / (dm.TTS + ".part")).exists())  # moved into place when complete
        self.assertTrue(all(u.startswith("https://hf-mirror.com/") or "github.com" in u for u in self.fetched))
        self.assertTrue(any("github.com" in u and dm.VAD in u for u in self.fetched))  # the exact VAD comes from GitHub
        self.assertFalse(any("Obama" in u for u in self.fetched))

    def test_what_another_source_had_got_to_goes_once_the_model_is_here(self):
        """GitHub broke off after hundreds of MB, and the mirror brought the model."""
        rel = Path(dm.MODEL_SOURCES[dm.TTS][0]).name
        (self.dest / f"{rel}.0badf00d.part").write_bytes(b"half")
        (self.dest / f"{rel}").write_bytes(b"a sign-in page")
        (self.dest / (dm.ASR + ".part")).mkdir()
        (self.dest / (dm.ASR + ".part") / "tokens.txt").write_bytes(b"x")
        self.assertEqual(dm.main(["--source", "hf-mirror", "--yes", "--dest", str(self.dest), "--only", dm.TTS, dm.VAD]), 0)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {dm.TTS, dm.VAD, dm.ASR + ".part"})  # the other is still to be finished
        (self.dest / dm.VAD).write_bytes(b"x" * 600_000)  # as long as the real one: a short one is fetched again
        (self.dest / dm.ASR).mkdir()  # it came with the launcher, say
        held = self.dest / f"{rel}.0badf00d.part"
        with held.open("wb"):  # another program has it open: the model is there all the same
            self.assertEqual(dm.main(["--yes", "--dest", str(self.dest), "--only", dm.TTS]), 0)
            self.assertTrue(held.exists())
        self.assertEqual(dm.main(["--yes", "--dest", str(self.dest), "--only", dm.TTS]), 0)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {dm.TTS, dm.VAD, dm.ASR})

    def test_vad_falls_back_when_github_is_unreachable(self):
        self.mode = "unreachable"
        rc = dm.main(["--source", "hf-mirror", "--yes", "--dest", str(self.dest), "--only", dm.VAD])
        self.assertEqual(rc, 0)
        self.assertTrue((self.dest / dm.VAD).exists())
        self.assertTrue(any(u.startswith("https://hf-mirror.com/csukuangfj/vad/resolve/main/silero_vad.onnx") for u in self.fetched))

    def make_archive(self, top: str, bad: bool = False) -> bytes:
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
            for name in ([f"{top}/tokens.txt", f"{top}/model.int8.onnx"] if not bad else ["../escape.txt"]):
                data = b"x" * 5
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def test_github_archive_is_moved_into_place_only_when_complete(self):
        archive = self.make_archive(dm.ASR)
        with mock.patch.object(dm, "fetch", lambda url, dest, size=None, **kw: dest.write_bytes(archive)):
            dm.from_github(dm.ASR, self.dest)
        self.assertTrue((self.dest / dm.ASR / "tokens.txt").exists())
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), [dm.ASR])  # no archive, no .extract folder left

    def test_a_stopped_extraction_does_not_count_as_downloaded(self):
        archive = self.make_archive(dm.ASR)
        boom = mock.patch.object(dm, "safe_extract", side_effect=KeyboardInterrupt)
        with mock.patch.object(dm, "fetch", lambda url, dest, size=None, **kw: dest.write_bytes(archive)), boom:
            with self.assertRaises(KeyboardInterrupt):
                dm.from_github(dm.ASR, self.dest)
        self.assertFalse((self.dest / dm.ASR).exists())  # the next run downloads it again

    def test_a_page_instead_of_the_archive(self):
        """The network's own sign-in page, say: the mirror is asked, and there is no traceback."""
        with mock.patch.object(dm, "fetch", lambda url, dest, size=None, **kw: (dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(
                b"<html>" if "github.com" in url else b"x" * size))):
            self.assertEqual(dm.main(["--source", "github", "--yes", "--dest", str(self.dest)]), 0)
        self.assertTrue((self.dest / dm.ASR / "model.int8.onnx").exists())
        self.assertFalse((self.dest / dm.KWS).exists())

    def test_unsafe_member_paths_are_refused_without_the_tarfile_filter(self):
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(self.make_archive("x", bad=True)), mode="r:bz2") as tar,                 mock.patch.object(dm.tarfile, "data_filter", None, create=True):
            delattr(dm.tarfile, "data_filter")
            with self.assertRaises(OSError):
                dm.safe_extract(tar, self.dest)

    def test_nothing_to_do(self):
        for t in list(dm.MODEL_SOURCES) + [dm.KWS]:
            (self.dest / t).mkdir()
        self.assertEqual(dm.main(["--yes", "--dest", str(self.dest)]), 0)
        self.assertEqual(self.fetched, [])

    def test_the_wake_word_model_keeps_only_what_wake_py_loads(self):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
            for name in list(dm.KWS_FILES) + ["encoder-epoch-13-avg-2-chunk-16-left-64.onnx", "test_wavs/zh_0.wav"]:
                info = tarfile.TarInfo(f"{dm.KWS}/{name}")
                info.size = 3
                tar.addfile(info, io.BytesIO(b"abc"))
        archive = buf.getvalue()
        with mock.patch.object(dm, "fetch", lambda url, dest, size=None, **kw: dest.write_bytes(archive)):
            dm.kws_from_github(self.dest)
        self.assertEqual(sorted(p.name for p in (self.dest / dm.KWS).iterdir()), sorted(dm.KWS_FILES))
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), [dm.KWS])  # no archive, no .extract folder

    def test_no_github_skips_only_the_wake_word(self):
        self.mode = "unreachable"
        for t in dm.MODEL_SOURCES:
            (self.dest / t).mkdir()
        self.assertEqual(dm.main(["--yes", "--dest", str(self.dest)]), 0)  # the rest is installed, so it is fine
        self.assertFalse((self.dest / dm.KWS).exists())

    def test_auto_takes_what_really_comes_quickly(self):
        def picked(github, mirror, hf):
            asked = []

            def speed(url, seconds=5.0):
                asked.append(url.split("/")[2])
                return {"github.com": github, "hf-mirror.com": mirror, "huggingface.co": hf}[asked[-1]] * 1e6
            with mock.patch.object(dm, "speed", speed):
                return dm.pick_source(), len(asked)
        self.assertEqual(picked(9, 9, 9), ("github", 1))
        self.assertEqual(picked(0.02, 4, 9), ("hf-mirror", 2))  # answers, but at a crawl
        self.assertEqual(picked(0, 0, 3), ("hf", 3))
        self.assertEqual(picked(0.4, 0.3, 0.1), ("github", 3))  # a slow line: the best there is
        self.assertEqual(picked(0, 0, 0), ("github", 3))

    def test_through_a_relay_where_github_is_blocked(self):
        self.mode = "unreachable"
        asked = []

        def fetch(url, dest, size=None, sha="", **kw):
            asked.append((url, sha))
            if not url.startswith("https://ghproxy.net/"):
                raise OSError("connection reset")
            dest.write_bytes(b"x")
        with mock.patch.object(dm, "fetch", fetch):
            dm.fetch_github("asr-models/" + dm.VAD, self.dest / dm.VAD, dm.SHA256[dm.VAD], relays_first=False)
        self.assertEqual([u.split("/")[2] for u, _ in asked], ["github.com", "gh-proxy.com", "ghproxy.net"])
        self.assertEqual({s for _, s in asked}, {dm.SHA256[dm.VAD]})  # what a relay sends is checked
        self.assertIn(f"UPDATE_PROXIES = {json.dumps(dm.RELAYS).replace('[', '(').replace(']', ')')}", (ROOT / "voiceclaude" / "config.py").read_text("utf-8"))

    def test_a_voice_detector_cut_short_earlier_is_fetched_again(self):
        for t in (dm.ASR, dm.TTS, dm.KWS):
            (self.dest / t).mkdir()
        (self.dest / dm.VAD).write_bytes(b"x" * 1000)
        self.assertEqual(dm.main(["--source", "github", "--yes", "--dest", str(self.dest)]), 0)
        self.assertEqual(len(self.fetched), 1)


class Files(BaseHTTPRequestHandler):
    """/name is server.files[name]; server.cuts: how many bytes each answer still sends before the line goes dead."""

    def do_GET(self):
        s, data = self.server, self.server.files[self.path[1:]]
        start = int(self.headers["Range"][6:-1]) if self.headers["Range"] and s.ranges else 0
        s.asked.append(start)
        if start >= len(data):
            self.send_error(416)
            return
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:][:s.cuts.pop(0) if s.cuts else None])

    def log_message(self, *a):
        pass


class BrokenDownloadTests(unittest.TestCase):
    DATA = bytes(range(256)) * 4000

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.server = HTTPServer(("127.0.0.1", 0), Files)
        self.server.files, self.server.cuts, self.server.asked, self.server.ranges = {"a": self.DATA}, [], [], True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        p = mock.patch.object(dm.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def fetch(self, name="a", **kw):
        with redirect_stdout(io.StringIO()):
            dm.fetch(f"http://127.0.0.1:{self.server.server_port}/{name}", self.dir / "m.onnx", **kw)
        return (self.dir / "m.onnx").read_bytes()

    def left(self):
        return sorted(p.name.count(".part") for p in self.dir.iterdir())

    def test_it_goes_on_where_it_broke_off(self):
        self.server.cuts = [1000, 5000]
        self.assertEqual(self.fetch(), self.DATA)
        self.assertEqual((self.server.asked, self.left()), ([0, 1000, 6000], [0]))

    def test_also_in_the_next_run(self):
        self.server.cuts = [1000, 0, 0]
        with self.assertRaisesRegex(OSError, "断了：应为 1024000 字节，收到 1000"):
            self.fetch()
        self.assertFalse((self.dir / "m.onnx").exists())  # one that is there counts as complete
        self.assertEqual(self.fetch(), self.DATA)
        self.assertEqual(self.server.asked[-1], 1000)

    def test_a_line_that_keeps_breaking_gets_there(self):
        """Every try brings something: none of them counts as failed."""
        self.server.files["a"] = big = self.DATA * 8
        self.server.cuts = [3 << 19] * 5
        self.assertEqual(self.fetch(tries=1), big)
        self.assertEqual(len(self.server.asked), 6)

    def test_a_server_that_cannot_go_on_starts_over(self):
        self.server.cuts, self.server.ranges = [1000], False
        self.assertEqual(self.fetch(), self.DATA)

    def test_another_source_does_not_go_on_with_it(self):
        """The voice detector on Hugging Face is another file than the one on GitHub."""
        self.server.files["b"] = b"b" * 2000
        self.server.cuts = [1000]
        with self.assertRaises(OSError):
            self.fetch(tries=1)
        self.assertEqual(self.fetch("b", size=2000), b"b" * 2000)
        self.assertEqual(self.left(), [0])

    def test_what_is_not_the_file_is_not_kept(self):
        good = hashlib.sha256(self.DATA).hexdigest()
        self.assertEqual(self.fetch(sha=good), self.DATA)
        (self.dir / "m.onnx").unlink()
        for kw in ({"sha": "0" * 64}, {"size": 999}, {"size": len(self.DATA) + 1}):
            with self.assertRaises(OSError):
                self.fetch(**kw)
            self.assertFalse((self.dir / "m.onnx").exists(), kw)
        self.assertEqual(self.fetch(sha=good), self.DATA)

    def test_speed(self):
        url = f"http://127.0.0.1:{self.server.server_port}/a"
        self.assertGreater(dm.speed(url), 1e5)
        self.assertEqual(dm.speed(url.replace("/a", "/none")), 0)


class ListingTests(unittest.TestCase):
    """The list of a repository's files is asked for more than once."""

    def ask(self, *answers):
        answers = list(answers)

        def urlopen(url, timeout=0):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return io.BytesIO(a)
        with mock.patch.object(dm.urllib.request, "urlopen", urlopen), mock.patch.object(dm.time, "sleep", lambda s: None):
            return dm.hf_files("https://hf-mirror.com", "a/b"), len(answers)

    def test_again_after_a_failure(self):
        page = json.dumps([{"path": "x.onnx", "size": 5, "type": "file"}, {"path": "d", "type": "directory"}]).encode()
        self.assertEqual(self.ask(OSError("reset"), b"<html>sign in</html>", page), ([("x.onnx", 5)], 0))
        with self.assertRaises(ValueError):
            self.ask(b"<html>", b"<html>", b"<html>", page)

    def test_a_page_instead_of_the_list_is_told_without_a_traceback(self):
        out = io.StringIO()
        with mock.patch.object(dm, "hf_files", mock.Mock(side_effect=ValueError("not JSON"))), mock.patch.object(dm, "pick_source", lambda: "hf-mirror"), \
                redirect_stdout(out):
            self.assertEqual(dm.main(["--yes", "--dest", tempfile.mkdtemp(), "--only", dm.ASR]), 1)
        self.assertIn("没下载成功", out.getvalue())


class InstallerTests(unittest.TestCase):
    @staticmethod
    def installer():
        spec = importlib.util.spec_from_file_location("install", ROOT / "scripts" / "install.py")
        inst = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inst)
        return inst

    def test_only_claude_needs_claude_code(self):
        """One question, before anything is downloaded, and none when Claude Code is there; LiteLLM only on request."""
        def steps(args, there=False, answer=""):
            inst, done, asked = self.installer(), [], []
            say = lambda q: asked.append((q, list(done))) or answer  # noqa: E731
            with mock.patch.multiple(inst, say=lambda text="": None, pick_index=lambda force: inst.PYPI, claude_there=lambda: there,
                                     step_venv=lambda: done.append("venv"), step_packages=lambda i: done.append("packages"),
                                     step_models=lambda s: done.append("models"), step_engine=lambda i: done.append("claude"),
                                     step_gpt=lambda i: done.append("litellm")), mock.patch("builtins.input", say):
                self.assertEqual(inst.main(args), 0)
            self.assertTrue(all(before == [] for _, before in asked))
            return done, len(asked)
        base = ["venv", "packages", "models"]
        self.assertEqual(steps([]), (base, 1))
        self.assertEqual(steps([], answer="y"), (base + ["claude"], 1))
        self.assertEqual(steps(["--yes"]), (base, 0))
        self.assertEqual(steps(["--with-claude", "--with-gpt"]), (base + ["claude", "litellm"], 0))
        self.assertEqual(steps([], there=True), (base + ["claude"], 0))

    def test_the_models_come_from_what_is_quick_here(self):
        def source(*args):
            inst, got = self.installer(), []
            nothing = lambda *a: None  # noqa: E731
            with mock.patch.multiple(inst, say=nothing, pick_index=lambda force: inst.PYPI, claude_there=lambda: False, step_venv=nothing,
                                     step_packages=nothing, step_models=got.append):
                inst.main(["--yes", *args])
            return got[0]
        self.assertEqual([source(), source("--mirror"), source("--no-mirror")], ["auto", "hf-mirror", "github"])

    def test_an_environment_that_was_not_finished_is_made_again(self):
        inst, ran = self.installer(), []
        venv = Path(tempfile.mkdtemp())
        (venv / "python.exe").write_bytes(b"")

        def step(pip_answers):
            ran.clear()

            def run(cmd, **kw):
                ran.append(cmd[1:4])
                if cmd[0] == str(venv / "python.exe") and isinstance(pip_answers, OSError):
                    raise pip_answers
                return SimpleNamespace(returncode=pip_answers if "pip" in cmd else 0)
            with mock.patch.multiple(inst, VENV=venv, VENV_PY=venv / "python.exe", say=lambda t="": None), mock.patch.object(inst.subprocess, "run", run):
                inst.step_venv()
            return ran[1:]
        self.assertEqual(step(0), [])
        self.assertEqual(step(1), [["-m", "venv", "--clear"]])
        self.assertEqual(step(OSError("not a valid Win32 application")), [["-m", "venv", "--clear"]])

    def test_an_older_python_when_this_one_is_too_new(self):
        inst = self.installer()

        def used(this, *others):
            with mock.patch.object(inst.sys, "version_info", (*this, 1)), mock.patch.object(inst.sys, "executable", "this"), \
                    mock.patch.object(inst, "other_pythons", lambda: {v: f"{v[0]}.{v[1]}" for v in (this, *others)}):
                return inst.python_to_use()
        self.assertEqual(used((3, 13), (3, 14)), "this")
        self.assertEqual(used((3, 15), (3, 9), (3, 12), (3, 13)), "3.13")
        self.assertEqual(used((3, 15), (3, 10)), "this")  # the only one that will do

    def test_the_pythons_of_this_computer(self):
        for version, exe in self.installer().other_pythons().items():
            self.assertTrue(version > (3, 0) and Path(exe).is_file(), (version, exe))

    def test_index_choice(self):
        inst = self.installer()
        self.assertEqual(inst.pick_index("mirror"), inst.MIRROR)
        self.assertEqual(inst.pick_index("pypi"), inst.PYPI)
        with mock.patch.object(inst, "answers_in", lambda url, timeout=6.0: 0.4):
            self.assertEqual(inst.pick_index(None), inst.PYPI)
        with mock.patch.object(inst, "answers_in", lambda url, timeout=6.0: None if "pypi.org" in url else 0.4):
            self.assertEqual(inst.pick_index(None), inst.MIRROR)
        with mock.patch.object(inst, "answers_in", lambda url, timeout=6.0: 4.0 if "pypi.org" in url else 0.4):
            self.assertEqual(inst.pick_index(None), inst.MIRROR)  # PyPI answers, but too slowly


if __name__ == "__main__":
    unittest.main()
