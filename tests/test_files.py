"""files.py: our own files are never half written, and a reader in the way is waited for."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import files


class FileTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "sub" / "a.json"
        files.write_json(self.path, {"n": 1, "字": "好"})

    def left(self) -> list[str]:
        return sorted(p.name for p in self.path.parent.iterdir())

    def test_it_waits_for_a_reader(self):
        f = open(self.path, encoding="utf-8")  # as another thread of ours, or a virus scanner, has it
        threading.Timer(0.15, f.close).start()
        files.write_json(self.path, {"n": 2})
        self.assertEqual(json.loads(files.read_text(self.path)), {"n": 2})
        self.assertEqual(self.left(), ["a.json"])

    @unittest.skipUnless(os.name == "nt", "only Windows refuses it")
    def test_a_file_somebody_keeps_open_stays_whole(self):
        with mock.patch.object(files, "WAITS", (0.01,)), open(self.path, encoding="utf-8"):
            with self.assertRaises(PermissionError):
                files.write_json(self.path, {"n": 3})
        self.assertEqual((json.loads(files.read_text(self.path))["n"], self.left()), (1, ["a.json"]))

    def test_readers_and_writers_at_once(self):
        end, wrong, reads = time.monotonic() + 1.0, [], []

        def read():
            while time.monotonic() < end:
                try:
                    reads.append(json.loads(files.read_text(self.path))["n"])
                except Exception as e:
                    wrong.append(repr(e))

        def write(n):
            while time.monotonic() < end:
                try:
                    files.write_json(self.path, {"n": n, "x": "字" * 2000})
                except Exception as e:
                    wrong.append(repr(e))
                time.sleep(0.005)
        threads = [threading.Thread(target=read) for _ in range(2)] + [threading.Thread(target=write, args=(n,)) for n in (1, 2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(wrong, [])
        self.assertGreater(len(reads), 20)
        self.assertEqual(self.left(), ["a.json"])

    def test_a_write_into_somebodys_file_that_fails_half_way(self):
        real, new = Path.write_bytes, self.path.with_name("new.txt")

        def full(path, data):
            if data == b"after":
                real(path, data[:2])
                raise OSError(28, "No space left on device")
            return real(path, data)
        real(self.path, b"before")
        with mock.patch.object(Path, "write_bytes", full):
            for path, old in ((self.path, b"before"), (new, None)):
                with self.assertRaises(OSError):
                    files.overwrite(path, b"after", old)
        self.assertEqual((self.path.read_bytes(), new.exists()), (b"before", False))
        files.overwrite(self.path, b"after", b"before")
        self.assertEqual(self.path.read_bytes(), b"after")

    def test_half_an_emoji(self):
        files.write_json(self.path, {"title": "表 \ud83d"})
        self.assertEqual(json.loads(files.read_text(self.path)), {"title": "表 ?"})

    def test_text_and_bytes(self):
        files.write(self.path, "一\n二\n")
        self.assertEqual(files.read_text(self.path), "一\n二\n")
        files.write(self.path, b"\x00\r\n")
        self.assertEqual(self.path.read_bytes(), b"\x00\r\n")


if __name__ == "__main__":
    unittest.main()
