"""A recording whose text was not finished goes on where it ended (heard.py): what comes out is what comes out in one go, whatever ended it, and nothing is
heard twice. Sound and speech model are imitated here; one test really kills a process, one really reads a recording."""
import contextlib
import gc
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tests.test_recordings import CLIPS, Case, Detector, FakeSound, blocks, quiet, read, tone, windows_reads
from voiceclaude import files, heard, media, moves, paths, recordings

PIECES = 9


def words(x):
    """What the recognizer makes of a piece: a matter of its sound alone."""
    return f"第{round(float(np.abs(x).max()) * 100)}句"


class Talk(FakeSound):
    """Nine sentences, one louder than the other, with a pause after each."""
    seconds = end = 24.0
    talk = blocks(*(part for k in range(PIECES) for part in (tone(1.2 + k % 3 / 2, (10 + k) / 100), quiet(1.2))))

    def __iter__(self):
        for at, x in self.talk:
            self.end = at + len(x) / 16000
            yield at, x


class Ears:
    """Counts what it is given; at the piece `stop` something happens instead."""

    def __init__(self, stop=None, what=KeyboardInterrupt):
        self.n, self.stop, self.what = 0, stop, what

    def __call__(self, x):
        if self.n == self.stop:
            if isinstance(self.what, type):
                raise self.what
            self.what()
        self.n += 1
        return words(x)


class HeardCase(Case):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(media, "Sound", Talk)
        p.start()
        self.addCleanup(p.stop)
        self.path = self.home / "周会.m4a"  # (not in the folder of the texts: its names are looked at)
        self.path.write_bytes(b"a recording")
        self.kept = self.home / "recordings"
        in_one_go = self.home / "x"
        in_one_go.mkdir()
        with mock.patch.object(paths, "HOME_DIR", in_one_go):
            self.whole = self.make(Ears(), in_one_go)[0].read_bytes()
        self.lines = self.whole.split(b"\r\n\r\n", 1)[1]
        self.assertEqual((self.lines.count(b"\r\n"), len(set(self.lines.split(b"\r\n")))), (PIECES, PIECES + 1))

    def make(self, read=None, folder=None, right=str, **more):
        return recordings.to_text(self.path, folder or self.folder, Detector(), read or Ears(), right, **more)

    def halfway(self, n, folder=None, what=KeyboardInterrupt, **more):
        """Until n pieces are done."""
        with self.assertRaises(recordings.Halfway) as e:
            self.make(Ears(n, what), folder, **more)
        return e.exception

    def before(self, recording, where):
        """What the next run would find."""
        with heard.Heard(recording) as h:
            return h.made_before(where)

    def names(self, folder=None):
        return sorted(p.name for p in (folder or self.folder).iterdir())

    def unfinished(self, folder=None):
        return (folder or self.folder) / "周会（没转完）.txt"

    def check(self, heard_now, *, beside=(), notes=(), folder=None, **more):
        """The next time it is done, and it is the same as in one go. beside: what else stays there."""
        ears = Ears()
        made, said = self.make(ears, folder, **more)
        self.assertEqual((made.name, made.read_bytes()), ("周会.txt", self.whole))
        self.assertEqual((ears.n, said), (heard_now, list(notes)))
        self.assertEqual(self.names(folder), sorted(["周会.txt", *beside]))
        self.assertEqual([p.suffix for p in self.kept.iterdir()], [".json"])


class GoesOnTests(HeardCase):
    def test_wherever_it_was_stopped(self):
        for n in range(PIECES):
            with self.subTest(n):
                e = self.halfway(n)
                self.assertEqual((str(e), e.again, e.over), ("停下了", n > 0, True))
                at = e.at
                self.assertEqual(e.path, self.unfinished() if n else None)
                self.assertEqual(self.unfinished().read_bytes() if n else b"", b"".join(self.lines.splitlines(True)[:n]))
                self.assertEqual((len(self.names()), len(list(self.kept.glob("*.jsonl")))), (bool(n), bool(n)))  # nothing stays of one that had not begun
                told = set()
                self.check(PIECES - n, tell=lambda *t: told.add(t[2]))
                self.assertEqual(told, {at})  # one says where it stopped, the other where it goes on: the same
                (self.folder / "周会.txt").unlink()

    def test_again_and_again(self):
        """Each time two more, until there are none."""
        for n in range(2, PIECES, 2):
            self.halfway(2)
            self.assertEqual(self.unfinished().read_bytes(), b"".join(self.lines.splitlines(True)[:n]))
        self.check(PIECES - n)

    def test_after_an_error(self):
        e = self.halfway(4, what=RuntimeError)
        self.assertEqual((e.again, e.over), (True, False))
        self.check(PIECES - 4)

    def test_everything_was_heard_but_the_disk_took_no_more(self):
        real = recordings._new
        with mock.patch.object(recordings, "_new", lambda folder, name: real(folder, name) if "没转完" in name else self.fail_with(OSError(28, "No space left on device"))):
            e = self.halfway(None)
        self.assertEqual((str(e), e.again), ("文字存不进去：磁盘满了", True))
        self.check(0)

    def fail_with(self, e):
        raise e

    def test_the_process_is_killed(self):
        """For real: nothing is put away then, nothing closed."""
        code = ("import os, sys; from pathlib import Path; from unittest import mock; from tests import test_heard as t; from voiceclaude import media, recordings\n"
                "with mock.patch.object(media, 'Sound', t.Talk):\n"
                "    recordings.to_text(Path(sys.argv[1]), Path(sys.argv[2]), t.Detector(), t.Ears(int(sys.argv[3]), lambda: os._exit(7)))")
        env = {**os.environ, "VOICECLAUDE_HOME": str(self.home), "VOICECLAUDE_TESTING": "1"}
        for n in (3, 3):
            p = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(self.path), str(self.folder), str(n)], cwd=Path(__file__).parent.parent, env=env, capture_output=True, timeout=100)
            self.assertEqual((p.returncode, p.stderr), (7, b""))
        self.assertEqual(self.unfinished().read_bytes(), b"".join(self.lines.splitlines(True)[:6]))
        self.check(PIECES - 6)

    def test_the_power_went(self):
        """Then any end of what was written last may be missing, or be zeros, in the one file or the other."""
        dice, seen = random.Random(1), set()
        for _ in range(60):
            n = dice.randrange(1, PIECES)
            self.halfway(n)
            for p in (next(self.kept.glob("*.jsonl")), self.unfinished()):
                b = p.read_bytes()
                cut = dice.choice((len(b), dice.randrange(len(b)), len(b) - dice.randrange(1, min(len(b), 60))))
                p.write_bytes(b[:cut] + bytes(dice.choice((0, 0, len(b) - cut, 4096))))
            ears = Ears()
            made, notes = self.make(ears)
            self.assertEqual((made.read_bytes(), notes, self.names()), (self.whole, [], ["周会.txt"]))
            seen.add(ears.n - (PIECES - n))
            made.unlink()
            files.remove(next(self.kept.glob("*.json")))
        self.assertGreater(len(seen), 3)  # sometimes nothing was lost, sometimes a lot
        self.assertIn(0, seen)

    def test_a_row_was_cut_in_two(self):
        """What comes then does not go down with it."""
        self.halfway(4)
        kept = next(self.kept.iterdir())
        kept.write_bytes(kept.read_bytes()[:-9])
        self.halfway(2)  # the fourth once more, and the fifth
        self.check(PIECES - 5)

    def test_a_row_in_the_middle_is_damaged(self):
        """That piece is heard once more, and kept."""
        self.halfway(5)
        kept = next(self.kept.iterdir())
        rows = kept.read_bytes().splitlines(True)
        kept.write_bytes(b"".join([*rows[:3], bytes(40) + b"\n", *rows[4:]]))
        self.halfway(1)
        self.check(PIECES - 5)

    def test_there_is_no_data_folder_yet(self):
        self.kept = self.home / "new" / "too" / "recordings"
        with mock.patch.object(paths, "HOME_DIR", self.kept.parent):
            self.halfway(4)
            self.check(PIECES - 4)

    def test_killed_before_its_text_was_noted(self):
        with mock.patch.object(heard.Heard, "through", side_effect=KeyboardInterrupt), self.assertRaises(recordings.Halfway):
            self.make()
        self.assertEqual(self.names(), ["周会.txt"])
        self.check(0)  # there is no second one
        (self.folder / "周会.txt").unlink()
        with mock.patch.object(recordings._Paper, "left", side_effect=KeyboardInterrupt), self.assertRaises(recordings.Halfway) as e:
            self.make()
        self.assertEqual((self.names(), e.exception.path.name), (["周会.txt", "周会（没转完）.txt"], "周会.txt"))
        self.check(0)

    def test_stopped_while_the_whole_one_is_written(self):
        with mock.patch.object(recordings.os, "fsync", side_effect=KeyboardInterrupt), self.assertRaises(recordings.Halfway) as e:
            self.make()
        self.assertEqual((str(e.exception), self.names()), ("停下了", ["周会（没转完）.txt"]))  # no half of it stays
        self.check(0)

    def test_the_whole_one_is_on_the_disk_before_the_others_go(self):
        seen = []
        with mock.patch.object(recordings.os, "fsync", lambda _: seen.append((self.names(), len(list(self.kept.glob("*.jsonl")))))):
            self.make()
        self.assertEqual(seen[0], (["周会.txt", "周会（没转完）.txt"], 1))

    def test_killed_before_there_was_a_line(self):
        """What was begun is taken up again, though there is nothing in it."""
        with mock.patch.object(recordings._Paper, "close"), mock.patch.object(heard.Heard, "close"):
            self.halfway(0)
        self.assertEqual((self.unfinished().read_bytes(), len(list(self.kept.iterdir()))), (b"", 1))
        gc.collect()  # (the process would have let go of them)
        self.halfway(1)
        self.assertEqual(self.names(), ["周会（没转完）.txt"])
        self.check(PIECES - 1)

    def test_it_breaks_off(self):
        """The stick was pulled out, or the network was away for a moment: that is not taken for half a recording, of which nothing more is to be had."""
        def sound(*ends):
            """How far it can be read the first time, the second ...; 0: it cannot be opened."""
            ends = list(ends)

            class Off(Talk):
                short = True

                def __enter__(self):
                    if not ends[0]:
                        raise media.Unreadable("没有这个文件。")
                    return self

                def __iter__(self):
                    upto = ends.pop(0)
                    yield from itertools.takewhile(lambda b: b[0] < upto, super().__iter__())
            return mock.patch.object(media, "Sound", Off)
        for ends in ((10, 0), (10, 99), (10, 12), (10, 5)):
            with self.subTest(ends):
                with sound(*ends):
                    e = self.halfway(None)
                self.assertEqual((str(e), e.path, e.again, e.over), ("读不到这个文件了", self.unfinished(), True, False))
                self.check(PIECES - 3)  # the fourth was being said
                (self.folder / "周会.txt").unlink()
        with sound(10, 10):
            made, notes = self.make()
        self.assertEqual((made.name, made.read_bytes().count(b"\n"), notes), ("周会.txt", 3 + 4, ["只读到 00:10，文件标着 00:24：可能没有下载完，或者坏了。"]))

    def test_a_good_one_is_read_once(self):
        """Only one that breaks off is worth a second look: that takes as long again."""
        read = []

        class Counted(Talk):
            def __enter__(self):
                read.append(self)
                return self
        with mock.patch.object(media, "Sound", Counted):
            self.make()
        self.assertEqual(len(read), 1)

    def test_stopped_again_before_there_was_anything_new(self):
        self.halfway(6)
        there, known = self.unfinished().read_bytes(), next(self.kept.iterdir()).read_bytes()

        def stop(at, whole, before):
            self.assertGreater(before, 12)
            if at > 5:
                raise KeyboardInterrupt
        e = self.halfway(None, tell=stop)
        self.assertEqual((e.at, e.path, e.again), (json.loads(known.splitlines()[-1])["at"], self.unfinished(), True))
        self.assertEqual((self.unfinished().read_bytes(), next(self.kept.iterdir()).read_bytes(), self.names()), (there, known, ["周会（没转完）.txt"]))
        self.check(PIECES - 6)

    def test_a_loop(self):
        """What comes after the place of the last time is new, though the sound of it is known."""
        with mock.patch.object(Talk, "talk", blocks(*(part for k in range(12) for part in (tone(1.536, (10 + k % 3) / 100), quiet(1.28))))):
            whole = self.make(folder=self.home)[0].read_text("utf-8").split("\n\n")[1]
            for p in self.kept.iterdir():
                p.unlink()

            def stop(at, whole, before):
                if at > 25:
                    raise KeyboardInterrupt
            first, then = self.halfway(4), self.halfway(None, tell=stop)
            self.assertEqual(whole.count("第10句"), 4)
            self.assertGreater(then.at, first.at + 10)
            there, told = then.path.read_text("utf-8"), set()
            self.assertTrue(whole.startswith(there) and there.count("\n") > 7, there)
            made, _ = self.make(tell=lambda *t: told.add(t[2]))
            self.assertEqual((made.read_text("utf-8").split("\n\n")[1], told, self.names()), (whole, {then.at}, ["周会.txt"]))

    def test_a_piece_without_words(self):
        """Music, a cough: that is known too."""
        said = iter(["", " ", "", "第四句"])

        def hear(x):
            if (s := next(said, None)) is None:
                raise KeyboardInterrupt
            return s
        with self.assertRaises(recordings.Halfway) as e:
            self.make(hear)
        self.assertEqual(e.exception.path.read_bytes().count(b"\n"), 1)
        ears = Ears()
        made, _ = self.make(ears)
        self.assertEqual((ears.n, made.read_bytes().count(b"\n")), (PIECES - 4, 2 + 1 + PIECES - 4))

    def test_far_down_in_folders(self):
        """Longer than 259 characters: as Windows comes, only a path with \\\\?\\ in front of it is opened then."""
        deep, real = Path(self.home, "很长的文件夹名字" * 9, "第二层" * 25, "第三层" * 25), open
        os.makedirs(moves.long(deep))
        shutil.copy2(self.path, moves.long(deep / "周会.m4a"))
        self.path = deep / "周会.m4a"

        def as_it_comes(path, *a, **k):
            if len(str(path)) > 259 and not str(path).startswith("\\\\?\\"):
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return real(path, *a, **k)
        there = lambda path: str(path).startswith("\\\\?\\") or len(str(path)) < 260
        isfile = os.path.isfile
        with mock.patch("builtins.open", as_it_comes), mock.patch.object(os.path, "isfile", lambda p: there(p) and isfile(p)):
            self.assertTrue(self.halfway(4, folder=deep).again)
            ears = Ears()
            made, notes = self.make(ears, deep)
            self.assertEqual((ears.n, notes, self.before(self.path, deep)), (PIECES - 4, [], made))
        self.assertEqual(sorted(os.listdir(moves.long(deep))), ["周会.m4a", "周会.txt"])
        shutil.rmtree(moves.long(self.home / ("很长的文件夹名字" * 9), always=True))

    def test_how_far_it_was(self):
        self.halfway(4)
        told = []
        self.make(tell=lambda *t: told.append(t))
        self.assertEqual({before for *_, before in told}, {told[0][2]})
        self.assertAlmostEqual(told[0][2], 10.5, delta=0.6)

    def test_words_that_were_taught_meanwhile(self):
        """They are right from the first line on, though nothing is heard again."""
        self.halfway(4)
        ears = Ears()
        made, notes = self.make(ears, right=lambda s: s.replace("第12句", "第十二句"))
        self.assertEqual(ears.n, PIECES - 4)
        self.assertEqual(made.read_bytes(), self.whole.replace("第12句".encode(), "第十二句".encode()))
        self.assertEqual((self.names(), notes), (["周会.txt", "周会（没转完）.txt"], [f"{self.unfinished()} 和这次的不一样，没有删掉。"]))

    def test_the_recording_is_another_one_now(self):
        """Nothing of the old one is taken for it, and its text stays."""
        self.halfway(4)
        old, s = self.unfinished().read_bytes(), self.path.stat()
        with mock.patch.object(Talk, "talk", blocks(tone(2, 0.3), quiet(1), tone(3, 0.4), quiet(1))):
            for change in (lambda: self.path.write_bytes(b"another one"), lambda: os.utime(self.path, ns=(s.st_atime_ns, s.st_mtime_ns + 10 ** 9))):
                change()
                ears, told = Ears(), []
                made, notes = self.make(ears, tell=lambda *t: told.append(t[2]))
                self.assertEqual((ears.n, made.read_text("utf-8").split("\n\n")[1], notes, set(told)), (2, "[00:00] 第30句\n[00:02] 第40句\n", [], {0.0}))
                self.assertEqual(self.unfinished().read_bytes(), old)
                made.unlink()

    def test_the_recording_has_another_name_and_place(self):
        self.halfway(4)
        self.path = self.path.rename(self.home / "周会 12-27.m4a")
        ears = Ears()
        made, notes = self.make(ears)
        self.assertEqual((made.name, ears.n, notes, self.names()), ("周会 12-27.txt", PIECES - 4, [], ["周会 12-27.txt"]))
        self.assertTrue(made.read_bytes().endswith(self.lines))

    def test_nobody_speaks_in_it(self):
        for _ in range(2):
            with self.assertRaisesRegex(media.Unreadable, "^没有听到有人说话。$"):
                self.make(lambda x: "")
            self.assertEqual((list(self.kept.iterdir()), self.names()), ([], []))

    @unittest.skipUnless(windows_reads(), "a Windows without media functions")
    def test_a_real_recording_is_only_read(self):
        mock.patch.stopall()
        read(CLIPS / "talk.mp4")
        path = self.folder / "周会.mp4"
        shutil.copyfile(CLIPS / "talk.mp4", path)
        os.utime(path, (1_700_000_000, 1_700_000_000))
        before = path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino
        with mock.patch.object(paths, "HOME_DIR", self.home):
            whole = recordings.to_text(path, self.home, Detector(), words)[0].read_bytes()
            for p in self.kept.iterdir():
                p.unlink()
            with self.assertRaises(recordings.Halfway) as e:
                recordings.to_text(path, self.folder, Detector(), Ears(1))
            self.assertEqual(e.exception.path.read_bytes().count(b"\n"), 1)
            ears = Ears()
            made, _ = recordings.to_text(path, self.folder, Detector(), ears)
        self.assertEqual((ears.n, made.read_bytes()), (1, whole))
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino), before)
        self.assertEqual(self.names(), ["周会.mp4", "周会.txt"])


class UnfinishedTextTests(HeardCase):
    """It is the user's to look at and to write in."""

    def changed(self, how):
        self.unfinished().write_bytes(how(self.unfinished().read_bytes()))
        return self.unfinished().read_bytes()

    def test_somebody_has_put_something_right_in_it(self):
        self.halfway(4)
        mine = self.changed(lambda b: b.replace("第11句".encode(), "十一，老王说的".encode()))
        self.check(PIECES - 4, beside=["周会（没转完）.txt"], notes=[f"{self.unfinished()} 和这次的不一样，没有删掉。"])
        self.assertEqual(self.unfinished().read_bytes(), mine)

    def test_somebody_has_written_something_below(self):
        for n in (4, PIECES - 1):
            self.halfway(n)
            mine = self.changed(lambda b: b + "问一下老王".encode())
            self.check(PIECES - n, beside=["周会（没转完）.txt"], notes=[f"{self.unfinished()} 和这次的不一样，没有删掉。"])
            self.assertEqual(self.unfinished().read_bytes(), mine)
            self.unfinished().unlink(), (self.folder / "周会.txt").unlink(), next(self.kept.iterdir()).unlink()

    def test_somebody_saves_it_while_the_work_is_on(self):
        """As an editor does. The lines that follow are added to it."""
        mine = []

        def save():
            mine.append(self.changed(lambda b: b.replace("第11句".encode(), "十一，这句是老王说的，要去问一下".encode())))
        ears = Ears(4, save)
        made, notes = self.make(ears)
        self.assertEqual((ears.n, made.read_bytes()), (PIECES, self.whole))
        self.assertEqual(self.unfinished().read_bytes(), mine[0] + b"".join(self.lines.splitlines(True)[4:]))
        self.assertEqual(notes, [f"{self.unfinished()} 和这次的不一样，没有删掉。"])

    def test_somebody_saves_it_at_the_very_end(self):
        """It is open in another program: it cannot be deleted just then. While we wait, that one saves what was written, and closes it."""
        tries, real = [], Path.unlink

        def unlink(path, *a, **k):
            if path.name == "周会（没转完）.txt" and not tries:
                tries.append(self.changed(lambda b: "问一下老王\r\n".encode() + b))
                raise PermissionError(13, "in use", str(path))
            return real(path, *a, **k)
        with mock.patch.object(Path, "unlink", unlink):
            self.check(PIECES, beside=["周会（没转完）.txt"], notes=[f"{self.unfinished()} 和这次的不一样，没有删掉。"])
        self.assertEqual([self.unfinished().read_bytes()], tries)

    def test_somebody_saves_it_just_when_it_is_stopped(self):
        """An editor empties it first, and then writes."""
        def size(path, real=os.path.getsize):
            n = real(path)
            if path.endswith("周会（没转完）.txt"):
                self.unfinished().write_text("问一下老王", "utf-8")
            return n
        with mock.patch.object(recordings.os.path, "getsize", size):
            self.assertEqual(self.halfway(0).path, self.unfinished())
        self.assertEqual(self.unfinished().read_text("utf-8"), "问一下老王")

    def test_it_was_deleted(self):
        self.halfway(4)
        self.unfinished().unlink()
        self.check(PIECES - 4)

    def test_it_was_deleted_and_is_wanted_elsewhere(self):
        there = self.home / "那边"
        there.mkdir()
        self.halfway(4)
        self.unfinished().unlink()
        self.check(PIECES - 4, folder=there)

    def test_it_was_deleted_and_begun_again_and_changed(self):
        """Said once, though it was begun twice."""
        self.halfway(2)
        self.unfinished().unlink()
        self.halfway(2)
        self.changed(lambda b: b + b"!")
        self.check(PIECES - 4, beside=["周会（没转完）.txt"], notes=[f"{self.unfinished()} 和这次的不一样，没有删掉。"])

    @mock.patch.object(files, "WAITS", (0.01,))
    def test_it_is_a_folder_now(self):
        self.halfway(4)
        self.unfinished().unlink()
        self.unfinished().mkdir()
        self.check(PIECES - 4, beside=["周会（没转完）.txt"], notes=[f"{self.unfinished()} 没能删掉，可能正被别的程序打开。"])

    def test_another_program_does_not_let_go_of_it(self):
        """Word: nobody else may open it. What comes then is in another one."""
        self.halfway(4)
        there, real = self.unfinished().read_bytes(), open

        def held(path, *a, **k):
            if str(path) == str(self.unfinished()) and a[:1] == ("r+b",):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *a, **k)
        with mock.patch("builtins.open", held):
            e = self.halfway(2)
        self.assertEqual((e.path.name, self.unfinished().read_bytes()), ("周会（没转完） (2).txt", there))
        self.assertEqual(e.path.read_bytes(), b"".join(self.lines.splitlines(True)[:6]))
        ears = Ears()
        self.assertEqual((self.make(ears)[0].read_bytes(), ears.n), (self.whole, PIECES - 6))

    def test_the_text_goes_into_another_folder_now(self):
        there = self.home / "那边"
        there.mkdir()
        self.halfway(4)
        self.check(PIECES - 4, folder=there)
        self.assertEqual(self.names(), [])  # all that was in it is in the whole one

    def test_another_folder_and_somebody_has_written_in_the_old_one(self):
        there = self.home / "那边"
        there.mkdir()
        self.halfway(4)
        mine = self.changed(lambda b: b + b"!")
        self.check(PIECES - 4, folder=there, notes=[f"{self.unfinished()} 和这次的不一样，没有删掉。"])
        self.assertEqual((self.names(), self.unfinished().read_bytes()), (["周会（没转完）.txt"], mine))

    def test_another_folder_and_stopped_once_more(self):
        """What is new goes where the text is wanted now, with all that was before it."""
        there = self.home / "那边"
        there.mkdir()
        self.halfway(4)
        old = self.unfinished().read_bytes()
        self.assertEqual(self.halfway(2, folder=there).path, self.unfinished(there))
        self.assertEqual((self.unfinished(there).read_bytes(), self.unfinished().read_bytes()), (b"".join(self.lines.splitlines(True)[:6]), old))
        self.check(PIECES - 6, folder=there)
        self.assertEqual(self.names(), [])

    def test_another_folder_and_stopped_before_there_was_anything_new(self):
        """The old one is still the best there is."""
        there = self.home / "那边"
        there.mkdir()
        self.halfway(4)
        e = self.halfway(0, folder=there)
        self.assertEqual((e.path, self.names(there)), (self.unfinished(), []))
        self.check(PIECES - 4, folder=there)

    def test_what_was_heard_is_forgotten(self):
        """After a week. Then it begins anew, and the unfinished one of that time goes as well."""
        self.halfway(4)
        next(self.kept.iterdir()).unlink()
        (self.folder / "周会（没转完） (2).txt").write_bytes(self.lines[:40])
        others = {"周会（没转完） (3).txt": b"", "周会（没转完） (4).txt": b"!" + self.lines, "周会（没转完） - 副本.txt": self.lines[:40], "周会2（没转完）.txt": self.lines[:40]}
        for name, there in others.items():
            (self.folder / name).write_bytes(there)
        self.check(PIECES, beside=others)
        self.assertEqual({name: (self.folder / name).read_bytes() for name in others}, others)

    def test_what_was_there_is_not_written_over(self):
        for name in ("周会.txt", "周会（没转完）.txt"):
            (self.folder / name).write_text("别人的", "utf-8")
        e = self.halfway(4)
        self.assertEqual(e.path.name, "周会（没转完） (2).txt")
        made, notes = self.make()
        self.assertEqual((made.name, made.read_bytes(), notes), ("周会 (2).txt", self.whole, []))
        self.assertEqual(self.names(), ["周会 (2).txt", "周会.txt", "周会（没转完）.txt"])
        self.assertEqual([(self.folder / name).read_text("utf-8") for name in ("周会.txt", "周会（没转完）.txt")], ["别人的"] * 2)


class KeptTests(HeardCase):
    """What lies in the data folder."""

    def test_two_at_once(self):
        """In two windows: the second says so, and the first goes on."""
        def other():
            with self.assertRaisesRegex(media.Unreadable, "^另一个窗口正在转这个文件。$"):
                self.make()
            self.assertEqual(self.names(), ["周会（没转完）.txt"])
        ears = Ears(3, other)
        with mock.patch.object(files, "WAITS", (0.01,)):
            self.assertEqual((self.make(ears)[0].read_bytes(), ears.n), (self.whole, PIECES))
        self.assertEqual(self.names(), ["周会.txt"])

    def test_the_other_window_was_done_just_then(self):
        """The second waited for the lock, and got it: by then the text is there."""
        real, others = files.lock, []

        def lock(f):
            with mock.patch.object(files, "lock", real):
                others.append(self.make()[0])
            return real(f)
        ears = Ears(0)
        with mock.patch.object(files, "WAITS", (0.01,)), mock.patch.object(files, "lock", lock):
            self.assertEqual(self.make(ears), (others[0], None))
        self.assertEqual((self.names(), self.before(self.path, self.folder)), (["周会.txt"], others[0]))

    def test_once_more(self):
        """Forgotten: made anew, beside the old one."""
        first, _ = self.make()
        heard.forget(self.path, self.home)  # that is another folder
        self.assertEqual(self.make(Ears(0)), (first, None))
        heard.forget(self.path, self.folder)
        ears = Ears()
        self.assertEqual((self.make(ears), ears.n), ((self.folder / "周会 (2).txt", []), PIECES))
        heard.forget(self.home / "没有.m4a", self.folder)

    def test_there_is_no_place_for_it(self):
        self.kept.write_text("a file")
        e = self.halfway(4)
        self.assertEqual((e.again, e.path), (False, self.unfinished()))
        self.unfinished().unlink()
        ears = Ears()
        self.assertEqual((self.make(ears)[0].read_bytes(), ears.n), (self.whole, PIECES))
        self.assertIsNone(self.before(self.path, self.folder))
        heard.clear()
        self.assertEqual(self.kept.read_text(), "a file")

    def test_its_note_cannot_be_written(self):
        """What was said goes all the same."""
        with mock.patch.object(files, "write_json", side_effect=OSError(28, "No space left on device")):
            self.make()
        self.assertEqual(self.names(self.kept), [])

    def test_a_drive_that_knows_no_locks(self):
        with mock.patch.object(files.msvcrt, "locking", side_effect=OSError(22, "Invalid argument")):
            self.halfway(4)
            self.check(PIECES - 4)

    def test_its_disk_is_full(self):
        """The text is on another one: that goes on."""
        real, n = json.dumps, [0]

        class Full:
            def __init__(self, f):
                self.f = f

            def __getattr__(self, name):
                return getattr(self.f, name)

            def write(self, b):
                n[0] += 1
                if n[0] > 6:
                    raise OSError(28, "No space left on device")
                return self.f.write(b)
        opened = open
        with mock.patch.object(heard, "open", lambda *a, **k: Full(opened(*a, **k)) if str(a[0]).endswith(".jsonl") else opened(*a, **k), create=True):
            e = self.halfway(8)
        self.assertEqual((e.again, e.path.read_bytes()), (False, b"".join(self.lines.splitlines(True)[:8])))
        self.assertIs(json.dumps, real)
        ears = Ears()
        made, notes = self.make(ears)  # what it did take is still good
        self.assertEqual((made.read_bytes(), notes, self.names()), (self.whole, [], ["周会.txt"]))
        self.assertLess(ears.n, PIECES)

    def test_what_is_kept(self):
        self.halfway(2)
        rows = [json.loads(row) for row in next(self.kept.iterdir()).read_text("utf-8").splitlines()]
        self.assertEqual([sorted(row) for row in rows], [["text"], ["at", "said", "sound"], ["at", "said", "sound"]])
        self.assertEqual(rows[0]["text"], str(self.unfinished()))
        self.make()
        self.assertEqual([json.loads(p.read_text("utf-8")) for p in self.kept.iterdir()], [{"text": str(self.folder / "周会.txt")}])  # nothing of what was said

    def test_what_nobody_came_back_to_goes(self):
        self.kept.mkdir()
        a, b, c = "0a" * 12, "1b" * 12, "2c" * 12
        ages = {f"{a}.jsonl": 8, f"{b}.jsonl": 6, f"{a}-{c}.json": 300, f"{b}-{c}.json": 366, f"{c}-{c}.json.1.2.tmp": 8, f"{c}.txt": 999, "对话.jsonl": 999, "设置.json": 999, "稿.tmp": 999}
        for name, days in ages.items():
            (self.kept / name).write_text("x")
            os.utime(self.kept / name, (time.time() - days * 86400,) * 2)
        heard.clear()
        self.assertEqual(self.names(self.kept), sorted([f"{b}.jsonl", f"{a}-{c}.json", f"{c}.txt", "对话.jsonl", "设置.json", "稿.tmp"]))  # nothing that is not ours

    def test_the_row_of_a_text_names_something_else(self):
        """Damaged, or put there by somebody: only what is called like an unfinished text is ever deleted."""
        self.halfway(4)
        others = {name: self.home / name for name in ("空.txt", "零.img")}
        others["空.txt"].write_bytes(b"")
        others["零.img"].write_bytes(bytes(50))
        with open(next(self.kept.iterdir()), "ab") as f:
            f.writelines(json.dumps({"text": str(p)}).encode() + b"\n" for p in others.values())
        self.check(PIECES - 4)
        self.assertEqual([p.exists() for p in others.values()], [True, True])

    def test_done_before(self):
        self.assertIsNone(self.before(self.path, self.folder))
        made, _ = self.make()
        self.assertEqual(self.before(self.path, self.folder), made)
        with contextlib.chdir(self.folder):
            self.assertEqual(self.before(self.path, Path(".")), made)
        self.assertIsNone(self.before(self.path, self.home))  # the text is wanted there, and there is none
        self.assertIsNone(self.before(self.home / "没有.m4a", self.folder))
        copy = self.home / "副本.m4a"
        shutil.copy2(self.path, copy)
        self.assertIsNone(self.before(copy, self.folder))
        note, _ = next(self.kept.glob("*.json")), recordings.to_text(copy, self.folder, Detector(), Ears())
        there = self.home / "另一处"
        there.mkdir()
        elsewhere, _ = recordings.to_text(self.path, there, Detector(), Ears())
        self.assertEqual([self.before(*of) for of in ((self.path, self.folder), (copy, self.folder), (self.path, there), (copy, there))],
                         [made, self.folder / "副本.txt", elsewhere, None])  # each has its own
        for damaged in ("", "{", "[]", "{}", '{"text": 2}', "\0" * 50):
            old = note.read_bytes()
            note.write_text(damaged)
            self.assertIsNone(self.before(self.path, self.folder), damaged)
            note.write_bytes(old)
        made.write_text("老王改过的", "utf-8")
        self.assertEqual(self.before(self.path, self.folder), made)  # it is still its text
        s = self.path.stat()
        os.utime(self.path, ns=(s.st_atime_ns, s.st_mtime_ns + 1000))
        self.assertIsNone(self.before(self.path, self.folder))
        os.utime(self.path, ns=(s.st_atime_ns, s.st_mtime_ns))
        made.unlink()
        away = self.folder.rename(self.home / "不在")  # the drive is not there just now
        self.assertIsNone(self.before(self.path, self.folder))
        away.rename(self.folder)
        made.write_text("回来了", "utf-8")
        self.assertEqual(self.before(self.path, self.folder), made)
        made.unlink()
        self.assertIsNone(self.before(self.path, self.folder))
        made.write_text("别的", "utf-8")
        self.assertIsNone(self.before(self.path, self.folder))

    def test_another_one_has_the_name_of_its_text_now(self):
        """The user calls the text 第一周.txt; that of another 周会.m4a is 周会.txt then."""
        first, _ = self.make()
        first.rename(self.folder / "第一周.txt")
        (self.home / "二").mkdir()
        other = self.home / "二" / "周会.m4a"
        other.write_bytes(b"of the next week")
        not_ours = self.kept / "对话.json"
        not_ours.write_text(json.dumps({"text": str(first)}))
        second, _ = recordings.to_text(other, self.folder, Detector(), Ears())
        self.assertEqual(second, first)
        self.assertEqual((self.before(self.path, self.folder), self.before(other, self.folder)), (None, second))
        self.assertTrue(not_ours.exists())


if __name__ == "__main__":
    unittest.main()
