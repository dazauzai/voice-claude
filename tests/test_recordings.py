"""Recordings and videos as text with times (recordings.py, media.py). The clips in data/recordings are two short sentences of our own reading voice, one
at 0.2 and one at 2.3 seconds: Windows really reads them, the speech model is imitated. No sound is played, no microphone opened."""
import argparse
import contextlib
import ctypes
import errno
import io
import itertools
import os
import re
import runpy
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
import warnings
import wave
from ctypes import wintypes
from pathlib import Path
from unittest import mock

import numpy as np

from voiceclaude import asr, audio, awake, config, files, heard, media, paths, recordings, words
from voiceclaude.audio import BLOCK, SAMPLE_RATE

CLIPS = Path(__file__).parent / "data" / "recordings"


def windows_reads() -> bool:
    try:
        ctypes.WinDLL("mfplat"), ctypes.WinDLL("mfreadwrite")
        return True
    except (OSError, AttributeError):
        return False


class Detector:
    """Stands in for the model that hears whether somebody speaks: whoever is loud enough does. Like it, it says so late, and says the end later."""

    def __init__(self, level=0.01):
        self.level, self.loud, self.quiet, self.resets, self.heard = level, 0, 99, 0, []

    def accept_waveform(self, block):
        self.heard.append(float(np.abs(block).max()))
        voice = block.std() > self.level  # (it does not hear a constant)
        self.loud, self.quiet = (self.loud + 1, 0) if voice else (self.loud, self.quiet + 1)
        if self.quiet >= round(recordings.QUIET * SAMPLE_RATE / BLOCK):
            self.loud = 0

    def is_speech_detected(self):
        return self.loud >= 4

    def empty(self):
        return True

    def reset(self):
        self.loud, self.quiet, self.resets = 0, 99, self.resets + 1


def read(path):
    """The sound of a file, and what is known of it."""
    try:
        with media.Sound(path) as s:
            x = np.concatenate([b for _, b in s])
        return s, x
    except media.Unreadable as e:
        if re.search("解不开|打不开", str(e)) and sys.getwindowsversion().product_type != 1:
            raise unittest.SkipTest(f"a Windows Server without this decoder: {path.name}")
        raise


def own_memory():
    """Bytes that this process has for itself."""
    class Counters(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD), *((k, ctypes.c_size_t) for k in "abcdefgh"), ("private", ctypes.c_size_t)]
    c = Counters()
    c.size = ctypes.sizeof(c)
    ctypes.WinDLL("psapi").GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(c), c.size)
    return c.private


def tone(seconds, level=0.3):
    return (level * np.sin(np.arange(round(seconds * SAMPLE_RATE)) * 0.3)).astype(np.float32)


def quiet(seconds):
    return np.zeros(round(seconds * SAMPLE_RATE), np.float32)


def blocks(*parts, at=0.0, size=0.5):
    """As media.Sound gives it."""
    x = np.concatenate(parts)
    step = round(size * SAMPLE_RATE)
    return [(at + i / SAMPLE_RATE, x[i:i + step]) for i in range(0, len(x), step)]


def cut(*sound, detector=None):
    cutter = recordings.Cutter(detector or Detector())
    return [p for at, x in sound for p in cutter.add(at, x)] + list(cutter.end())


def loudness(x, rate):
    n = rate // 20
    return np.array([np.sqrt(np.mean(x[i:i + n] ** 2)) for i in range(0, len(x) - n, n)])


class Case(unittest.TestCase):
    """With a folder for the texts, and a data folder of its own."""

    def setUp(self):
        self.folder, self.home = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for f in (self.folder, self.home):
            self.addCleanup(shutil.rmtree, "\\\\?\\" + str(f), True)  # (names of 200 characters)
        p = mock.patch.object(paths, "HOME_DIR", self.home)
        p.start()
        self.addCleanup(p.stop)


@unittest.skipUnless(windows_reads(), "a Windows without media functions")
class FormatTests(Case):
    """What people have: from recording apps, phones, cameras, meetings, the browser."""

    def setUp(self):
        super().setUp()
        with wave.open(str(CLIPS / "talk.wav")) as f:
            self.original = np.frombuffer(f.readframes(f.getnframes()), "<i2").astype(np.float32) / 32768

    def check(self, path, late=0.2):
        s, x = read(path)
        want = loudness(self.original, SAMPLE_RATE)
        got = loudness(np.concatenate((x, np.zeros(SAMPLE_RATE, np.float32))), SAMPLE_RATE)
        alike = max(np.corrcoef(want[:60], got[k:k + 60])[0, 1] for k in range(4))  # a codec begins up to 0.1 s late
        self.assertGreater(alike, 0.9, path.name)
        self.assertAlmostEqual(len(x) / SAMPLE_RATE, len(self.original) / SAMPLE_RATE, delta=0.25)
        self.assertEqual((s.tracks, s.holes, s.short), (1, [], False), path.name)
        with media.Sound(path) as s:
            first, second = (at for at, _ in recordings.lines(s, Detector(), lambda x: "话"))
        self.assertAlmostEqual(first, 0.2, delta=late, msg=path.name)
        self.assertAlmostEqual(second - first, 2.1, delta=0.2, msg=path.name)
        made, notes = recordings.to_text(path, self.folder, Detector(), lambda x: "话")
        self.assertRegex(made.read_text("utf-8"), rf"\A{re.escape(path.name)}（00:0[34]）\n\n\[00:0[01]\] 话\n\[00:0[23]\] 话\n\Z")
        self.assertEqual(notes, [])

    def test_the_sounds_of_recorders_and_phones(self):
        for name in ("talk.wav", "talk.mp3", "talk.m4a", "talk.aac", "talk.flac", "talk.wma", "talk.amr", "talk_amr.3gp"):
            with self.subTest(name):
                self.check(CLIPS / name)

    def test_videos(self):
        for name in ("talk.mp4", "talk.mov", "talk.mkv", "talk.webm", "talk.avi", "talk.wmv", "talk.ts", "talk.3gp"):
            with self.subTest(name):
                self.check(CLIPS / name, late=1.0 if name == "talk.ts" else 0.2)  # Windows counts from a moment before the first picture

    def test_the_videos_of_cameras(self):
        ts = (CLIPS / "talk.ts").read_bytes()
        for name, data in (("talk.mts", ts), ("talk.m2ts", b"".join(b"\0\0\0\0" + ts[i:i + 188] for i in range(0, len(ts), 188))), ("talk.m4v", (CLIPS / "talk.mp4").read_bytes())):
            with self.subTest(name):
                (self.folder / name).write_bytes(data)
                self.check(self.folder / name, late=1.0)

    def test_the_ending_of_the_name_does_not_matter(self):
        for name, like in (("没有后缀", "talk.m4a"), ("改错了.mp3", "talk.mp4"), ("改错了.txt", "talk.mp3"), ("周会 #3 100%25 & 预算.m4a", "talk.m4a"), ("a%20b.mp3", "talk.mp3")):
            with self.subTest(name):
                shutil.copyfile(CLIPS / like, self.folder / name)
                self.check(self.folder / name)

    def test_a_very_long_path(self):
        deep = self.folder / ("很长的文件夹名字" * 9) / ("第二层" * 25) / ("第三层" * 25)
        os.makedirs("\\\\?\\" + str(deep))
        shutil.copyfile(CLIPS / "talk.m4a", "\\\\?\\" + str(deep / "录音.m4a"))
        self.assertGreater(len(str(deep)), 260)
        s, x = read(deep / "录音.m4a")
        self.assertGreater(len(x), 3 * SAMPLE_RATE)
        made, _ = recordings.to_text(deep / "录音.m4a", deep, Detector(), lambda x: "话")
        self.assertEqual(made, deep / "录音.txt")
        self.assertTrue(os.path.exists("\\\\?\\" + str(made)))

    def test_the_recording_is_only_read(self):
        read(CLIPS / "talk.m4a")
        path = self.folder / "周会.m4a"
        shutil.copyfile(CLIPS / "talk.m4a", path)
        os.utime(path, (1_700_000_000, 1_700_000_000))
        before = path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino
        recordings.to_text(path, self.folder, Detector(), lambda x: "话")
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino), before)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["周会.m4a", "周会.txt"])

    def test_one_that_may_not_be_written_and_is_open_elsewhere(self):
        path = self.folder / "周会.mp3"
        shutil.copyfile(CLIPS / "talk.mp3", path)
        path.chmod(0o444)
        self.addCleanup(path.chmod, 0o666)
        with open(path, "rb"):
            self.check(path)

    def test_a_recording_called_txt_is_not_written_over(self):
        path = self.folder / "周会.txt"
        shutil.copyfile(CLIPS / "talk.mp3", path)
        made, _ = recordings.to_text(path, self.folder, Detector(), lambda x: "话")
        self.assertEqual((made.name, path.read_bytes()), ("周会 (2).txt", (CLIPS / "talk.mp3").read_bytes()))

    def test_two_sounds_in_one_video(self):
        read(CLIPS / "talk.mp4")
        made, notes = recordings.to_text(CLIPS / "talk_two.mp4", self.folder, Detector(), lambda x: "话")
        self.assertEqual(notes, ["文件里有 2 条声音，转的是第 1 条。"])
        self.assertEqual(made.read_text("utf-8"), f"talk_two.mp4（00:03）\n{notes[0]}\n\n[00:00] 话\n[00:02] 话\n")

    def test_a_sound_that_begins_two_seconds_after_the_picture(self):
        read(CLIPS / "talk.mp4")
        made, notes = recordings.to_text(CLIPS / "talk_late.mp4", self.folder, Detector(), lambda x: "话")
        self.assertEqual((made.read_text("utf-8"), notes), ("talk_late.mp4（00:05）\n\n[00:02] 话\n[00:04] 话\n", []))

    def test_two_channels_that_are_opposite_to_each_other(self):
        path = self.folder / "x.wav"
        with wave.open(str(path), "wb") as f:
            f.setnchannels(2), f.setsampwidth(2), f.setframerate(SAMPLE_RATE)
            f.writeframes((np.stack((self.original, -self.original), 1) * 32767).astype("<i2").tobytes())
        self.check(path)

    def test_only_the_sound_is_read(self):
        read(CLIPS / "talk.mp4")
        on = wintypes.BOOL()
        with media.Sound(CLIPS / "talk_two.mp4") as s:
            n = 0
            for i in range(3):
                s._com.call(s._reader, 3, i, ctypes.byref(on), types=(wintypes.DWORD, ctypes.c_void_p))  # GetStreamSelection
                n += bool(on.value)
        self.assertEqual(n, 1)

    def test_ten_minutes_take_no_more_memory_than_one(self):
        path = self.folder / "长.wav"
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1), f.setsampwidth(2), f.setframerate(8000), f.writeframes(bytes(16000 * 600))
        with media.Sound(path) as s:
            sound = iter(s)
            for _ in range(100):
                next(sound)
            before = own_memory()
            self.assertGreater(sum(len(x) for _, x in sound), 500 * SAMPLE_RATE)
            self.assertLess(own_memory() - before, 8_000_000)

    def test_in_a_thread_and_twice_at_once(self):
        names, got = ("talk.mp3", "talk.m4a", "talk.webm"), []
        for name in names:
            read(CLIPS / name)

        def one(name):
            got.append(len(read(CLIPS / name)[1]) > 3 * SAMPLE_RATE)
        threads = [threading.Thread(target=one, args=(n,)) for n in names]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(got, [True] * 3)


@unittest.skipUnless(windows_reads(), "a Windows without media functions")
class BrokenTests(Case):
    """Every kind of file that gives no text says why in its own words, or what is missing in it."""

    def file(self, name, data):
        (self.folder / name).write_bytes(data)
        return self.folder / name

    def refused(self, path):
        with self.assertRaises(media.Unreadable) as e:
            recordings.to_text(path, self.folder, Detector(), lambda x: "话")
        self.assertFalse(list(self.folder.glob("*没转完*")))
        return str(e.exception)

    def talk(self, ending):
        return (CLIPS / f"talk.{ending}").read_bytes()

    def test_there_is_no_file(self):
        self.assertEqual(self.refused(self.folder / "没有.m4a"), "没有这个文件。")
        (self.folder / "夹子.m4a").mkdir()
        self.assertEqual(self.refused(self.folder / "夹子.m4a"), "这是文件夹，不是录音。")
        self.assertEqual(self.refused(self.file("空.mp3", b"")), "这个文件是空的。")
        for name in ("a?.mp3", "https://example.com/a.mp3", 'a".mp3'):
            with self.subTest(name):
                self.assertEqual(self.refused(Path(name)), "没有这个文件。")

    def test_it_is_something_else(self):
        for name, data in (("其实是文字.mp3", "这是文字\n".encode() * 500), ("表.xlsx", b"PK\x03\x04" + bytes(3000)), ("网页.mp4", b"<!DOCTYPE html><html>" * 200)):
            with self.subTest(name):
                self.assertEqual(self.refused(self.file(name, data)), "不是录音，也不是视频，或者已经损坏。")

    def test_a_format_that_windows_does_not_know(self):
        self.assertEqual(self.refused(self.file("a.flv", self.talk("flv"))), "Windows 读不了这种格式。先转成 mp3 或 mp4 再试。")
        self.assertEqual(self.refused(self.file("大.wav", b"RF64\xff\xff\xff\xffWAVEds64" + bytes(300))), "Windows 读不了这种格式。先转成 mp3 或 mp4 再试。")
        self.assertEqual(self.refused(self.file("微信.amr", b"\x02#!SILK_V3" + bytes(300))), "这是微信里的语音，Windows 读不了。")
        self.assertEqual(self.refused(self.file("微信2.silk", b"#!SILK_V3" + bytes(300))), "这是微信里的语音，Windows 读不了。")
        read(CLIPS / "talk.mkv")
        with mock.patch.object(media._Windows, "as_wanted", side_effect=OSError(None, "", None, 0xC00D5212 - 2**32)):  # Dolby in a film
            self.assertEqual(self.refused(CLIPS / "talk.mkv"), "Windows 解不开里面的声音。先转成 mp3 或 mp4 再试。")

    def test_half_of_a_video(self):
        whole = self.talk("mp4")
        self.assertEqual(self.refused(self.file("没录完.mp4", whole[:len(whole) // 2])), "这个文件没有录完整，或者没有下载完，打不开。")

    def test_a_video_without_sound(self):
        with mock.patch.object(media, "FIRST_SOUND", 7):  # there is no such track
            self.assertEqual(self.refused(CLIPS / "talk.mp4"), "这个视频没有声音。")

    def test_nobody_says_anything(self):
        path = self.folder / "静.wav"
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1), f.setsampwidth(2), f.setframerate(8000), f.writeframes(bytes(16000 * 5))
        self.assertEqual(self.refused(path), "没有听到有人说话。")
        with self.assertRaisesRegex(media.Unreadable, "没有听到有人说话。"):  # a cough, and what the recognizer makes of it
            recordings.to_text(CLIPS / "talk.mp3", self.folder, Detector(), lambda x: "嗯。")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["静.wav"])
        whole = path.read_bytes()
        self.assertRegex(self.refused(self.file("静.wav", whole[:len(whole) // 5])), "^没有听到有人说话。只读到 00:0[01]，文件标着 00:0[45]：可能没有下载完，或者坏了。$")

    def test_the_end_is_missing(self):
        for name in ("talk.flac", "talk.wav", "talk.avi"):
            with self.subTest(name), mock.patch.object(media, "HOLE", 0.5):  # the clip is a short one
                read(CLIPS / name)
                whole = (CLIPS / name).read_bytes()
                made, notes = recordings.to_text(self.file(name, whole[:len(whole) * 11 // 20]), self.folder, Detector(), lambda x: "话")
                self.assertRegex(" ".join(notes), "^只读到 00:0[0-2]，文件标着 00:0[34]：可能没有下载完，或者坏了。$")
                self.assertIn(notes[0], made.read_text("utf-8"))

    def test_a_wav_whose_length_nobody_filled_in(self):
        whole = self.talk("wav")
        for told in (0xFFFFFFFF, 0x7FFFFF24):  # as programs write it that do not know it yet
            with self.subTest(hex(told)):
                path = self.file("a.wav", whole[:4] + told.to_bytes(4, "little") + whole[8:40] + b"\xff" * 4 + whole[44:])
                self.assertEqual(recordings.to_text(path, self.folder, Detector(), lambda x: "话")[1], [])
        self.assertEqual(self.refused(self.file("a.wav", whole[:4] + bytes(4) + whole[8:40] + bytes(4) + whole[44:])), "里面没有声音：可能没有录完整，或者坏了。")

    def test_what_is_told_about_a_song_is_no_sound(self):
        """Tags with pictures that are bigger than the song: Windows takes them for seconds without a sound."""
        one, picture = self.talk("mp3"), b"Z" * 90000
        id3 = lambda b: b"ID3\4\0\0" + bytes(len(b) >> n & 127 for n in (21, 14, 7, 0)) + b
        ape = b"APETAGEX" + (2000).to_bytes(4, "little") + (len(picture) + 32).to_bytes(4, "little") + bytes(16) + picture + b"APETAGEX" + bytes(24)
        path = self.file("歌.mp3", id3(b"Z" * 100) + id3(picture) + one + id3(picture) + one + ape)
        made, notes = recordings.to_text(path, self.folder, Detector(), lambda x: "话")
        self.assertEqual((made.read_text("utf-8"), notes), ("歌.mp3（00:07）\n\n[00:00] 话\n[00:02] 话\n[00:06] 话\n", []))  # (the second song begins without a pause)

    def test_a_length_that_is_only_guessed_is_not_believed(self):
        """Windows guesses it for mp3 and aac from how they begin: one of 7 minutes with a quiet beginning is told as 65."""
        read(CLIPS / "talk.flac")
        for name in ("talk.mp3", "talk.aac"):
            with self.subTest(name), mock.patch.object(media._Windows, "length", return_value=3900.0), media.Sound(CLIPS / name) as s:
                self.assertAlmostEqual(s.seconds, 3.8, delta=0.15)
                self.assertGreater(sum(len(x) for _, x in s), 3.5 * SAMPLE_RATE)
                self.assertFalse(s.short)
        with mock.patch.object(media._Windows, "length", return_value=99.0):  # what cannot be counted
            for name, data in (("a.flac", self.talk("flac")), ("a.wav", self.talk("wav")), ("mit bild.mp3", b"ID3\4\0\0\0\0\7\x68" + b"\xff" * 1000 + self.talk("mp3"))):
                with self.subTest(name), media.Sound(self.file(name, data)) as s:
                    self.assertAlmostEqual(s.seconds, 3.9 if name.endswith("mp3") else 99, delta=0.15)

    def test_the_frames_of_an_mp3_and_an_aac(self):
        """Bytes and seconds as every table of the format has them."""
        for head, size, seconds in (("fffb9064", 417, 1152 / 44100), ("fffb9264", 418, 1152 / 44100), ("fffbe444", 960, 1152 / 48000), ("fffba844", 720, 1152 / 32000), ("fff34064", 104, 576 / 22050), ("fff3a8c4", 432, 576 / 16000),
                                    ("ffe318c4", 72, 576 / 8000), ("fff1504002bffc", 21, 1024 / 44100), ("fff96c8040fffd", 519, 2048 / 8000), ("fff1740002bffc", 0, 0), ("fffb0064", 0, 0), ("fffbf064", 0, 0), ("fffb9c64", 0, 0), ("ffeb9064", 0, 0), ("fffd9064", 0, 0)):
            with self.subTest(head):
                self.assertEqual(media._frame(bytes.fromhex(head) + bytes(9), 0), (size, seconds))
        for kind, sizes in ((0xFB, [104, 130, 156, 182, 208, 261, 313, 365, 417, 522, 626, 731, 835, 1044]), (0xF3, [26, 52, 78, 104, 130, 156, 182, 208, 261, 313, 365, 417, 470, 522])):
            self.assertEqual([media._frame(bytes((255, kind, n << 4, 0, 0, 0, 0)), 0)[0] for n in range(1, 15)], sizes)

    def test_where_the_table_of_an_mp4_is(self):
        box = lambda kind, n, size=None: (n + 8 if size is None else size).to_bytes(4, "big") + kind + bytes(n)
        for name, data, has in (("in front", box(b"ftyp", 16) + box(b"moov", 40) + box(b"mdat", 500), True), ("at the end", box(b"ftyp", 16) + box(b"mdat", 500) + box(b"moov", 0), True), ("cut off", box(b"ftyp", 16) + box(b"mdat", 50, 5000), False),
                                ("more than 4 GB", box(b"ftyp", 16) + (1).to_bytes(4, "big") + b"mdat" + (516).to_bytes(8, "big") + bytes(500) + box(b"moov", 40), True), ("up to the end", box(b"ftyp", 16) + box(b"mdat", 50, 0), False)):
            with self.subTest(name):
                self.assertEqual(media._index(self.file("x.mp4", data)) is not None, has)

    def test_when_an_mp4_begins(self):
        read(CLIPS / "talk.mp4")
        box = lambda kind, data: (len(data) + 8).to_bytes(4, "big") + kind + data

        def track(kind, late, n):
            edits = ([(late, -1)] if late else []) + [(9000, 0)]
            table = bytes([n // 8]) + bytes(3) + len(edits).to_bytes(4, "big") + b"".join(a.to_bytes(n, "big") + b.to_bytes(n, "big", signed=True) + b"\0\1\0\0" for a, b in edits)
            return box(b"trak", box(b"tkhd", bytes(84)) + box(b"edts", box(b"elst", table)) + box(b"mdia", box(b"hdlr", bytes(8) + kind + bytes(12))))
        for n, head in ((4, bytes(12)), (8, b"\1" + bytes(19))):  # with small and with big numbers
            head = box(b"mvhd", head + (600).to_bytes(4, "big") + bytes(80))
            for tracks, begins in (([(b"vide", 0), (b"soun", 3000), (b"soun", 0)], (0, 5)), ([(b"soun", 600 * 3602), (b"vide", 600 * 3600)], (3600, 3602)), ([(b"vide", 0)], (0, 0)), ([], (0, 0))):
                with self.subTest(n=n, tracks=tracks):
                    self.assertEqual(media._begin(head + b"".join(track(*t, n) for t in tracks)), begins)
        with mock.patch.object(media, "_begin", return_value=(0.0, 1e9)), media.Sound(CLIPS / "talk.mp4") as s:  # damaged
            self.assertEqual(s.end, 0.0)

    def test_an_mp3_that_goes_on_in_another_way(self):
        """Two files put together: Windows reads up to there and says that this was all."""
        rest = (b"\xff\xfb\x90\x00" + bytes(413)) * 400  # 10 seconds of nothing, with 44100 samples in one
        made, notes = recordings.to_text(self.file("接起来的.mp3", self.talk("mp3") + rest), self.folder, Detector(), lambda x: "话")
        self.assertRegex(" ".join(notes), "^只读到 00:0[34]，文件标着 00:14：可能没有下载完，或者坏了。$")

    def test_a_piece_in_the_middle_is_damaged(self):
        one = self.talk("mp3")
        made, notes = recordings.to_text(self.file("坏.mp3", one * 3 + bytes(len(one) * 3) + one * 2), self.folder, Detector(), lambda x: "话")
        self.assertRegex(" ".join(notes), "^00:1[0-2] 到 00:2[1-5] 没有声音，文件这里可能坏了。$")
        self.assertRegex(made.read_text("utf-8"), r"\[00:2\d\] 话")  # what follows has its own time still
        one = self.talk("aac")  # that has no times
        self.assertRegex(" ".join(recordings.to_text(self.file("坏.aac", one * 3 + bytes(len(one) * 3) + one * 2), self.folder, Detector(), lambda x: "话")[1]), "^文件里约有 1[0-2] 秒坏了，那以后的时间会偏早。$")

    def test_a_damaged_one_of_a_kind_that_windows_reads(self):
        with mock.patch.object(media._Windows, "reader", side_effect=OSError(None, "", None, 0xC00D3E8C - 2**32)):
            self.assertEqual(self.refused(CLIPS / "talk.m4a"), "Windows 打不开这个文件，可能已经损坏（0xC00D3E8C）。能播放的话，先转成 mp3 或 mp4 再试。")

    def test_another_program_has_it(self):
        read(CLIPS / "talk.m4a")
        path = self.file("开着.m4a", self.talk("m4a"))
        k = ctypes.WinDLL("kernel32")
        k.CreateFileW.restype = ctypes.c_void_p
        held = k.CreateFileW(ctypes.c_wchar_p(str(path)), 0x80000000, 0, None, 3, 0, None)  # for itself alone
        try:
            self.assertEqual(self.refused(path), "别的程序正占着这个文件。")
        finally:
            k.CloseHandle(ctypes.c_void_p(held))
        with open(path, "ab"):  # a recorder that has not finished
            self.assertEqual(self.refused(path), "别的程序正占着这个文件。")
        with mock.patch.object(media._Windows, "reader", side_effect=OSError(None, "", None, 0x80070005 - 2**32)):
            self.assertEqual(self.refused(path), "没有权限读这个文件。")

    def test_a_windows_without_media_functions(self):
        real = ctypes.WinDLL
        for name, load in (("they are not there", mock.Mock(side_effect=OSError("mfplat"))), ("they do not start", lambda name: mock.Mock(MFStartup=lambda *_: -1) if name == "mfplat" else real(name))):
            with self.subTest(name), mock.patch.object(media.ctypes, "WinDLL", load):
                self.assertIn("媒体功能包", self.refused(CLIPS / "talk.mp3"))

    def test_whatever_is_in_it(self):
        """Bytes changed, cut out, put in: sound or a sentence, nothing else."""
        rng = np.random.default_rng(4)
        for n in range(80):
            clip = sorted(CLIPS.iterdir())[n % len(list(CLIPS.iterdir()))]
            b = bytearray(clip.read_bytes())
            i, j = sorted(rng.integers(0, len(b), 2))
            if n % 3 == 0:
                b[i:j] = bytes(j - i)
            elif n % 3 == 1:
                del b[i:j]
            else:
                for k in rng.integers(0, 600, 9):
                    b[k] = rng.integers(256)
            with contextlib.suppress(media.Unreadable), media.Sound(self.file("x" + clip.suffix, bytes(b))) as s:
                for _ in s:
                    pass
                self.assertLess(s.end, 60)


class TimeTests(unittest.TestCase):
    """What is made of the times and the channels that Windows gives. It is imitated."""

    def given(self, *parts, seconds=0.0):
        s = media.Sound("x")
        s.seconds, s._reader, s._com = seconds, None, mock.Mock(read=mock.Mock(side_effect=[*parts, None]))
        return s, list(s)

    def test_every_sample_is_handed_on_at_the_time_it_has(self):
        x = np.ones(SAMPLE_RATE // 10, np.float32)
        s, got = self.given((0.0, x), (0.1, x), (10.0, x), (0.0, x), (0.1, x))  # a hole; then another file, put behind it, that begins at 0 again
        self.assertEqual(([round(at, 2) for at, _ in got], sum(len(p) for _, p in got)), ([0.0, 10.0], 5 * len(x)))
        self.assertEqual([(round(a, 2), b) for a, b in s.holes], [(0.2, 10.0)])

    def test_one_wrong_time_does_not_move_all_the_rest(self):
        x = np.ones(SAMPLE_RATE, np.float32)
        s, got = self.given((0.0, x), (100_662.0, x), (2.0, x), seconds=3.0)
        self.assertEqual(([at for at, _ in got], s.end, s.holes, s.short), ([0.0, 1.0, 2.0], 3.0, [], False))

    def test_a_read_that_fails_is_told(self):
        s, got = self.given((0.0, np.ones(SAMPLE_RATE, np.float32)), OSError("damaged"))
        self.assertEqual((len(got), recordings.about(s)), (1, ["只读到 00:01：可能没有下载完，或者坏了。"]))

    def test_windows_says_that_it_goes_no_further(self):
        com = media._Windows.__new__(media._Windows)
        for flag in (media.FAILED, media.OVER):
            com.call = lambda reader, n, *args, types: setattr(args[3]._obj, "value", flag)
            with self.subTest(flag), self.assertRaises(OSError) if flag == media.FAILED else contextlib.nullcontext():
                self.assertIsNone(com.read(None))

    def test_two_channels_become_one(self):
        x = tone(0.1)
        for left, right, loud in ((x, x, 1), (x, 0 * x, 0.5), (x, -x, 1), (0.9 * x, -x, 1)):
            self.assertAlmostEqual(float(np.abs(media._together(np.stack((left, right), 1))).max() / np.abs(x).max()), loud, places=3)


class CutTests(unittest.TestCase):
    def test_the_detector_gets_its_numbers(self):
        with mock.patch.object(audio.sherpa_onnx, "VoiceActivityDetector") as made:
            audio.detector(0.3, 20)
            audio.Endpointer(1.0)
        got = [(round(v.threshold, 3), round(v.min_silence_duration, 3), v.max_speech_duration, v.window_size) for v in (c.args[0].silero_vad for c in made.call_args_list)]
        self.assertEqual(got, [(0.5, 0.3, 20, BLOCK), (0.5, 0.2, 60, BLOCK)])

    def test_a_line_for_what_is_said_between_two_pauses(self):
        got = cut(*blocks(quiet(1), tone(2), quiet(1.5), tone(1), quiet(2)))
        self.assertEqual(len(got), 2)
        for (at, x), begins, seconds in zip(got, (1.0, 4.5), (2.0, 1.0)):
            self.assertAlmostEqual(at, begins, delta=0.15)
            self.assertAlmostEqual(len(x) / SAMPLE_RATE, seconds, delta=0.7)  # and the moments before and after it
            self.assertAlmostEqual(np.count_nonzero(x) / SAMPLE_RATE, seconds, delta=0.01)  # all of it

    def test_a_short_pause_does_not_make_a_new_line(self):
        self.assertEqual(len(cut(*blocks(tone(2), quiet(0.5), tone(2)))), 1)

    def test_a_long_talk_is_cut_in_its_longest_pause(self):
        got = cut(*blocks(tone(7), quiet(0.36), tone(2), quiet(0.5), tone(2), quiet(0.36), tone(6)))  # the middle of the longest is at 9.6
        self.assertAlmostEqual(got[1][0], 9.8, delta=0.15)
        self.assertEqual([round(np.count_nonzero(x) / SAMPLE_RATE, 1) for _, x in got], [9, 8])  # nothing is lost, nothing twice

    def test_without_any_pause_it_is_cut_where_it_is_quietest(self):
        det = Detector()
        got = cut(*blocks(tone(16), tone(0.3, 0.02), tone(20)), detector=det)
        self.assertAlmostEqual(len(got[0][1]) / SAMPLE_RATE, 16.15, delta=0.3)
        self.assertTrue(all(len(x) <= (recordings.NO_PAUSE + 1) * SAMPLE_RATE for _, x in got))
        self.assertAlmostEqual(sum(len(x) for _, x in got) / SAMPLE_RATE, 36.3, delta=0.6)
        self.assertGreaterEqual(det.resets, 2)

    def test_what_is_said_in_the_moment_after_such_a_cut(self):
        class Slow(Detector):
            def is_speech_detected(self):
                return self.loud >= 14  # as the real one, when it begins anew
        at, x = cut(*blocks(tone(20.3), quiet(2)), detector=Slow())[-1]
        self.assertGreater(at + len(x) / SAMPLE_RATE, 20.29)

    def test_the_times_are_those_of_the_file(self):
        got = cut(*blocks(tone(2), quiet(0.2)), *blocks(tone(2), at=100.0))  # there is nothing between 2.2 and 100
        self.assertEqual([round(at) for at, _ in got], [0, 100])

    def test_a_voice_far_away_is_heard_like_a_near_one(self):
        near, far = tone(3, 0.4), tone(3, 0.004)
        got = cut(*blocks(near, quiet(1.5), far, quiet(1.5), near), detector=Detector(0.05))
        self.assertEqual(len(got), 3)
        self.assertAlmostEqual(got[1][0], 4.5, delta=0.1)  # from the first word
        self.assertAlmostEqual(np.count_nonzero(got[1][1]) / SAMPLE_RATE, 3, delta=0.01)
        self.assertLess(np.abs(got[1][1]).max(), 0.005)  # the recognizer gets it as it is

    def test_what_is_too_loud_or_not_around_zero_is_made_right_for_the_detector(self):
        det = Detector()
        cut(*blocks(tone(2, 1.0)), detector=det)
        self.assertLess(max(det.heard), 0.15)
        (at, x), = cut(*((at, x + 0.1) for at, x in blocks(quiet(1), tone(3, 0.004), quiet(2))), detector=Detector(0.05))
        self.assertAlmostEqual(at, 1, delta=0.1)
        self.assertAlmostEqual(len(x) / SAMPLE_RATE, 3.6, delta=0.2)

    def test_an_hour_of_silence(self):
        cutter = recordings.Cutter(Detector())
        for at, x in blocks(quiet(3600), size=60):
            self.assertEqual(list(cutter.add(at, x)), [])
            self.assertLess(len(cutter.blocks), 2 * recordings.LEAD * SAMPLE_RATE / BLOCK)

    def test_hours_take_no_memory(self):
        cutter, most, n = recordings.Cutter(Detector()), 0, 0
        for k in range(300):
            for at, x in blocks(tone(9), quiet(1), at=k * 10.0, size=2):
                n += len(list(cutter.add(at, x)))
                most = max(most, len(cutter.blocks))
        self.assertLess(most, (recordings.NO_PAUSE + 1) * SAMPLE_RATE / BLOCK)
        self.assertAlmostEqual(n, 300, delta=1)


class FakeSound:
    """Stands in for a file that is long, or has holes."""
    seconds, tracks, holes, lost, short, end, talk = 7200.0, 1, (), 0.0, False, 7200.0, None

    def __init__(self, path):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def __iter__(self):
        return iter(self.talk)


class Full:
    """A file on a disk that takes no more."""

    def __init__(self, f):
        self.f, self.name, self.close = f, f.name, f.close

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def read(self):
        return self.f.read()

    def truncate(self, size):
        self.f.truncate(size)

    def write(self, b):
        raise OSError(errno.ENOSPC, "No space left on device")


class TextTests(Case):
    def setUp(self):
        super().setUp()
        self.sound = type("S", (FakeSound,), {"talk": blocks(tone(1), quiet(2), tone(1), quiet(1), at=3599.0)})
        p = mock.patch.object(media, "Sound", self.sound)
        p.start()
        self.addCleanup(p.stop)

    def make(self, read=lambda x: "话", name="周会.m4a", **more):
        return recordings.to_text(Path(name), self.folder, Detector(), read, **more)

    def names(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_the_times_of_more_than_an_hour(self):
        made, _ = self.make()
        self.assertEqual(made.read_text("utf-8"), "周会.m4a（2:00:00）\n\n[59:59] 话\n[1:00:01] 话\n")

    def test_nothing_is_written_over(self):
        for name in ("周会.txt", "周会 (2).txt", "周会（没转完）.txt"):
            (self.folder / name).write_text("别人的", "utf-8")
        (self.folder / "周会 (3).txt").mkdir()
        made, _ = self.make()
        self.assertEqual(made.name, "周会 (4).txt")
        self.assertEqual([(self.folder / n).read_text("utf-8") for n in ("周会.txt", "周会 (2).txt", "周会（没转完）.txt")], ["别人的"] * 3)
        self.assertEqual(len(self.names()), 5)

    def test_somebody_agrees(self):
        said = iter(["Okay.", "嗯。"])  # the second is what the recognizer makes of a cough
        self.assertEqual(self.make(lambda x: next(said))[0].read_text("utf-8"), "周会.m4a（2:00:00）\n\n[59:59] Okay.\n")

    def test_the_unfinished_one_is_open_in_another_program(self):
        def read(x):
            f = open(self.folder / "周会（没转完）.txt", encoding="utf-8")
            self.addCleanup(f.close)
            return "话"
        with mock.patch.object(files, "WAITS", ()):
            made, notes = self.make(read)
        self.assertEqual((made.name, notes), ("周会.txt", [f"{self.folder / '周会（没转完）.txt'} 没能删掉，可能正被别的程序打开。"]))

    def test_what_is_done_is_on_the_disk_at_once(self):
        seen = []

        def read(x):
            seen.append((self.folder / "周会（没转完）.txt").read_text("utf-8"))
            return "话"
        self.make(read)
        self.assertEqual(seen, ["", "[59:59] 话\n"])
        self.assertEqual(self.names(), ["周会.txt"])

    def test_stopped(self):
        said = iter(["第一句"])

        def read(x):
            if (s := next(said, None)) is None:
                raise KeyboardInterrupt
            return s
        with self.assertRaises(recordings.Halfway) as e:
            self.make(read)
        self.assertEqual((str(e.exception), e.exception.path), ("停下了", self.folder / "周会（没转完）.txt"))
        self.assertEqual(e.exception.path.read_text("utf-8"), "[59:59] 第一句\n")
        with self.assertRaises(recordings.Halfway) as e:  # before there was anything
            self.make(mock.Mock(side_effect=KeyboardInterrupt))
        self.assertIsNone(e.exception.path)
        self.assertEqual(self.names(), ["周会（没转完）.txt"])

    def test_the_recognizer_fails(self):
        said = iter(["第一句"])
        with self.assertRaises(recordings.Halfway) as e:
            self.make(lambda x: next(said))  # StopIteration, then: whatever it is
        self.assertIn("出错了", str(e.exception))
        self.assertEqual(self.names(), ["周会（没转完）.txt"])

    def test_the_disk_is_full(self):
        real, read = recordings._new, mock.Mock(return_value="话")
        with mock.patch.object(recordings, "_new", lambda *a: Full(real(*a))), self.assertRaisesRegex(recordings.Halfway, "^文字存不进去：磁盘满了$"):
            self.make(read)
        self.assertEqual((self.names(), read.call_count), ([], 1))  # nobody goes on listening then
        with mock.patch.object(recordings, "_new", lambda folder, name: real(folder, name) if "没转完" in name else Full(real(folder, name))), self.assertRaises(recordings.Halfway) as e:
            self.make()
        self.assertEqual(e.exception.path.read_text("utf-8"), "[59:59] 话\n[1:00:01] 话\n")  # all of it is there
        self.assertEqual((e.exception.over, self.names()), (True, ["周会（没转完）.txt"]))  # and no half of the whole one

    def test_the_folder_does_not_take_it(self):
        with self.assertRaisesRegex(media.Unreadable, "文字存不进 .*没有：没有这个文件夹。$") as e:
            recordings.to_text(Path("周会.m4a"), self.folder / "没有", Detector(), lambda x: "话")
        self.assertEqual(e.exception.so, "用 --out 换一个文件夹。")  # (at the command)
        with mock.patch("builtins.open", side_effect=PermissionError(13, "x")), self.assertRaisesRegex(media.Unreadable, "没有权限"):
            self.make()

    def test_the_words_that_were_taught(self):
        made, _ = self.make(lambda x: "裴听兰来了", right=lambda s: s.replace("裴听兰", "裴听澜"))
        self.assertIn("] 裴听澜来了\n", made.read_text("utf-8"))

    def test_names_that_are_long_or_have_half_an_emoji(self):
        self.assertEqual(self.make(name="长" * 240 + ".m4a")[0].name, "长" * 200 + ".txt")
        self.assertEqual(self.make(name="\U0001f600" * 150 + ".m4a")[0].stem, "\U0001f600" * 100)  # (Windows counts them twice)
        self.assertIn("会?", self.make(name="会\ud83d.m4a")[0].read_text("utf-8").split("\n")[0])

    def test_what_is_told_of_the_file(self):
        self.sound.holes, self.sound.short, self.sound.seconds, self.sound.end = [(65.0, 90.0)] * 7, True, 7200.0, 3700.0
        self.assertEqual(self.make()[1], ["01:05 到 01:30 没有声音，文件这里可能坏了。"] * 5 + ["这样的地方还有 2 处。", "只读到 1:01:40，文件标着 2:00:00：可能没有下载完，或者坏了。"])
        self.sound.seconds, self.sound.holes = 0.0, []
        self.assertEqual(self.make()[1], ["只读到 1:01:40：可能没有下载完，或者坏了。"])
        self.sound.short, self.sound.lost = False, 21.7
        self.assertEqual(self.make()[1], ["文件里约有 22 秒坏了，那以后的时间会偏早。"])
        self.sound.lost = 2.9
        self.assertEqual(self.make()[1], [])

    def test_how_far_it_is(self):
        told = []
        self.make(tell=lambda at, whole, before: told.append((round(at), round(whole))))
        self.assertEqual((told[0], told[-1]), ((3599, 7200), (7200, 7200)))
        self.sound.seconds = 0.0
        told.clear()
        self.make(tell=lambda at, whole, before: told.append((round(at), round(whole))))
        self.assertEqual(told[0], (3599, 3599))


class CommandTests(Case):
    def setUp(self):
        super().setUp()
        there = self.home / "model"
        there.write_text("x")
        self.sound = type("S", (FakeSound,), {"talk": blocks(tone(1), quiet(1)), "seconds": 2.0, "end": 2.0})
        self.ears = mock.Mock(transcribe=lambda x: "裴听兰来了")
        for p in (mock.patch.object(media, "Sound", self.sound), mock.patch.object(asr, "ASR_DIR", there), mock.patch.object(audio, "VAD_MODEL", there), mock.patch.object(audio, "detector", lambda *_: Detector()),
                  mock.patch.object(asr, "Recognizer", lambda: self.ears), mock.patch.object(config, "load", lambda: mock.Mock(replacements={"裴听兰": "裴听澜"}, keep_awake=False)), mock.patch.object(words, "load", list)):
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, *argv, console=False, folder=None):
        return self.say(*argv, "--out", str(folder or self.folder), console=console)

    def say(self, *argv, console=False, main=recordings.main):
        out, err = io.StringIO(), io.StringIO()
        out.isatty = lambda: console
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_recording(self):
        old = self.home / "recordings" / f"{'0a' * 12}.jsonl"
        old.parent.mkdir()
        old.write_text("{}")
        os.utime(old, (1_700_000_000, 1_700_000_000))
        code, out, err = self.run_it("周会.m4a")
        self.assertFalse(old.exists())
        self.assertEqual((code, out, err), (0, f"周会.m4a\n转好了：{self.folder / '周会.txt'}\n", ""))
        self.assertEqual((self.folder / "周会.txt").read_text("utf-8"), "周会.m4a（00:02）\n\n[00:00] 裴听澜来了\n")

    def test_one_that_cannot_be_read_does_not_keep_the_others_waiting(self):
        real = self.sound

        def sound(path):
            if path.name == "坏.mp3":
                raise media.Unreadable("这个文件是空的。")
            return real(path)
        with mock.patch.object(media, "Sound", sound):
            code, out, err = self.run_it("坏.mp3", "周会.m4a")
        self.assertEqual((code, err), (1, "没有转成：这个文件是空的。\n"))
        self.assertTrue((self.folder / "周会.txt").exists())
        self.assertEqual(out, f"1/2 坏.mp3\n2/2 周会.m4a\n转好了：{self.folder / '周会.txt'}\n\n转好了 1 个：周会.m4a\n没有转成：坏.mp3。这个文件是空的。\n")

    def test_all_of_a_kind(self):
        for name in ("b.m4a", "a.m4a", "c.mp3"):
            (self.folder / name).write_bytes(b"x")
        code, out, err = self.run_it(str(self.folder / "*.m4a"), str(self.folder / "?.wav"))
        self.assertEqual(re.findall(r"^\d/3 (.*)$", out, re.M), ["a.m4a", "b.m4a", "?.wav"])  # (the last one: there is none, and media.Sound says so)
        self.assertEqual([p.name for p in recordings._meant(self.folder / "?.m4a")], ["a.m4a", "b.m4a"])
        for name in ("会议[1]a.m4a", "会议1b.m4a"):
            (self.folder / name).write_bytes(b"x")
        self.assertEqual([p.name for p in recordings._meant(self.folder / "会议[1]*")], ["会议[1]a.m4a"])

    def test_in_a_console(self):
        """The line that says how far it is has ended before anything else is said."""
        with mock.patch.object(recordings, "time", mock.Mock(monotonic=itertools.count(0.0, 10.0).__next__)):
            code, out, err = self.run_it("周会.m4a", console=True)
        name, progress, made, end = out.split("\n")
        self.assertRegex(progress, "^\r正在转文字 00:0")
        self.assertEqual((name, made, end), ("周会.m4a", f"转好了：{self.folder / '周会.txt'}", ""))

    def test_stopped_by_hand(self):
        said = iter(["第一句"])
        self.sound.talk, self.sound.end = blocks(tone(1), quiet(1), tone(1), quiet(1)), 65.0

        def transcribe(x):
            if (s := next(said, None)) is None:
                raise KeyboardInterrupt
            return s
        self.ears.transcribe = transcribe
        code, out, err = self.run_it("周会.m4a", "后面的.m4a")
        self.assertEqual((code, err), (1, f"没转完：停下了，转到 01:05。\n已经转好的在：{self.folder / '周会（没转完）.txt'}\n"))  # (there is no such file here: nothing to go on from)
        self.assertEqual(out, "1/2 周会.m4a\n\n没转完：周会.m4a。停下了，转到 01:05。\n没开始 1 个：后面的.m4a\n")

    def test_one_at_which_something_goes_wrong_does_not_keep_the_others_waiting(self):
        said = iter([RuntimeError("bad allocation"), "来了"])

        def transcribe(x):
            if isinstance(s := next(said), Exception):
                raise s
            return s
        self.ears.transcribe = transcribe
        code, out, err = self.run_it("一.m4a", "二.m4a")
        self.assertEqual((code, err), (1, "没转完：出错了（bad allocation），转到 00:00。\n"))
        self.assertTrue((self.folder / "二.txt").exists())

    def test_nobody_reads_what_it_says(self):
        there, here = os.pipe()  # recordings … | head -1
        os.close(there)
        with os.fdopen(here, "w", encoding="utf-8") as out, contextlib.redirect_stdout(out):
            self.assertEqual(recordings.main(["一.m4a", "二.m4a", "--out", str(self.folder)]), 0)
        self.assertEqual(sorted(p.name for p in self.folder.glob("*.txt")), ["一.txt", "二.txt"])

    def test_there_is_no_console(self):
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            self.assertEqual(recordings.main(["一.m4a", "--out", str(self.folder)]), 0)
        self.assertTrue((self.folder / "一.txt").exists())

    def test_the_settings_cannot_be_read(self):
        with mock.patch.object(config, "load", side_effect=ValueError("Invalid value (at line 3, column 7)")), mock.patch.object(config, "user_config_path", lambda: "C:\\x\\config.toml"):
            code, out, err = self.run_it("周会.m4a")
        self.assertEqual((code, out, err), (1, "", "配置文件有错误：Invalid value (at line 3, column 7)\n文件：C:\\x\\config.toml\n"))

    def test_a_console_with_an_old_code_page(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="gbk")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(recordings.main(["周会\U0001f600.m4a", "--out", str(self.folder)]), 0)
        out.flush()
        self.assertIn("转好了", out.buffer.getvalue().decode("gbk"))

    def test_what_the_user_does_meanwhile_goes_first(self):
        with mock.patch.object(recordings.testing, "under_test_runner", lambda: False), mock.patch.object(recordings.ctypes, "WinDLL") as dll:
            self.assertEqual(self.run_it("周会.m4a")[0], 0)
        (process, priority), _ = dll.return_value.SetPriorityClass.call_args
        self.assertEqual((process.value, priority), (ctypes.c_void_p(-1).value, 0x4000))

    def test_the_models_are_not_there(self):
        with mock.patch.object(asr, "ASR_DIR", self.folder / "sense-voice"):
            code, out, err = self.run_it("周会.m4a")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("缺少语音模型：sense-voice。", err)

    def test_a_damaged_model(self):
        """Half a download: said once, and not of every file."""
        why = f"语音模型坏了（Protobuf parsing failed.）。删掉 {self.home / 'model'}，再双击 install.bat 修复安装，下载模型。"
        for model in (mock.patch.object(audio, "detector", side_effect=RuntimeError("Protobuf parsing failed.")), mock.patch.object(self.ears, "get", side_effect=RuntimeError("Protobuf parsing failed."))):
            with self.subTest(model), model:
                code, out, err = self.run_it("一.m4a", "二.m4a")
                self.assertEqual((code, err, out), (1, f"没有转成：{why}\n", f"1/2 一.m4a\n\n没有转成：一.m4a。{why}\n没开始 1 个：二.m4a\n"))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_the_numbers_of_the_detector(self):
        got = []
        with mock.patch.object(audio, "detector", side_effect=lambda *a: got.append(a) or Detector()):
            self.run_it("周会.m4a")
        self.assertEqual(got, [(recordings.QUIET, recordings.NO_PAUSE)])

    def test_on_the_eighth_day(self):
        """What is asked for again is used, and what else is as old goes; no less with a clock that is wrong by a month."""
        one, two = self.recordings("一.m4a", "二.m4a")
        self.sound.talk = blocks(*(part for k in range(5) for part in (tone(1, (k + 1) / 20), quiet(1))))
        n = [0]

        def transcribe(x):
            if n[0] in (3, 7):
                n[0] += 1
                raise KeyboardInterrupt
            n[0] += 1
            return "来了"
        self.ears.transcribe = transcribe
        self.assertEqual((self.run_it(two)[0], self.run_it(one)[0], n[0]), (1, 1, 8))
        now, kept = time.time(), self.home / "recordings"
        self.assertEqual(len(list(kept.iterdir())), 2)
        with mock.patch.object(heard.time, "time", lambda: now + 8 * 86400):
            self.assertIn("接着转。", self.run_it(one)[1])
        self.assertEqual((n[0], [p.suffix for p in kept.iterdir()]), (8 + 2, [".json"]))

    def test_what_is_written_after_the_command(self):
        one, two = self.recordings("一.m4a", "二.m4a")
        self.assertEqual(self.say(one, "--out", str(self.folder), two)[0], 0)  # one more, at the end of the line
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["一.txt", "二.txt"])
        self.assertEqual(self.say("--out", str(self.folder)), (2, "", "没有写要转哪个文件。例如：python -m voiceclaude.recordings 周会.m4a\n"))
        for argv in ((one, "--out", '.\\文字 稿"'), ("--out", '.\\文字 稿" ' + one, two)):  # '.\文字 稿\' as Windows hands it on
            self.assertEqual(self.say(*argv), (2, "", "引号没有配上：文件夹名最后的 \\ 去掉再试。\n"))

    def test_ctrl_c_while_it_starts(self):
        """Without fifty lines about the import it was in; and between two files, where nobody else looks for it."""
        then, err = [], io.StringIO()
        with (mock.patch.object(signal, "signal", lambda *to: then.append(to)), mock.patch.object(argparse.ArgumentParser, "parse_intermixed_args", side_effect=KeyboardInterrupt),
              mock.patch("logging.Logger.addHandler"), warnings.catch_warnings(), contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e):
            warnings.simplefilter("ignore", RuntimeWarning)  # (it is imported already)
            runpy.run_module("voiceclaude.recordings", run_name="__main__")
        self.assertEqual((e.exception.code, err.getvalue()), (1, "停下了。\n"))
        self.assertEqual(then, [(signal.SIGINT, signal.SIG_DFL), (signal.SIGINT, signal.default_int_handler)])

    def recordings(self, *names):
        """Real files, for what is remembered of them."""
        there = self.home / "录音"
        there.mkdir(exist_ok=True)
        for name in names:
            (there / name).write_bytes(name.encode())
        return [str(there / name) for name in names]

    def test_a_queue_that_was_stopped(self):
        """The same command once more does what is left of it, and only that."""
        four, broken = self.recordings("一.m4a", "二.m4a", "坏.mp3", "四.m4a"), self.sound
        self.sound.talk = blocks(tone(1, 0.1), quiet(1), tone(1, 0.2), quiet(1), tone(1, 0.3), quiet(1))
        n, stop = [0], 5

        def transcribe(x):
            if n[0] == stop:
                raise KeyboardInterrupt
            n[0] += 1
            return f"第{round(float(np.abs(x).max()) * 10)}句"

        def sound(path):
            if path.name == "坏.mp3":
                raise media.Unreadable("这个文件是空的。")
            return broken(path)
        self.ears.transcribe = transcribe
        with mock.patch.object(media, "Sound", sound):
            code, out, err = self.run_it(*four)
            self.assertEqual((code, err), (1, f"没转完：停下了，转到 00:02。再运行一次，从这里接着转。\n已经转好的在：{self.folder / '二（没转完）.txt'}\n"))
            self.assertEqual(out.split("\n\n")[1], "转好了 1 个：一.m4a\n没转完：二.m4a。停下了，转到 00:02。再运行一次，从这里接着转。\n没开始 2 个：坏.mp3、四.m4a\n")
            one, stop = (self.folder / "一.txt").stat().st_mtime_ns, None
            code, out, err = self.run_it(*four)
        self.assertEqual((code, err, n[0]), (1, "没有转成：这个文件是空的。\n", 9))  # three times three pieces, each of them once
        self.assertIn(f"1/4 一.m4a\n以前转过：{self.folder / '一.txt'}\n2/4 二.m4a\n上次转到 00:02，接着转。\n转好了：", out)
        self.assertEqual(out.split("\n\n")[1], "转好了 2 个：二.m4a、四.m4a\n以前转过 1 个：一.m4a\n没有转成：坏.mp3。这个文件是空的。\n")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["一.txt", "二.txt", "四.txt"])
        self.assertEqual((self.folder / "一.txt").stat().st_mtime_ns, one)
        self.assertEqual({(self.folder / f"{x}.txt").read_text("utf-8").split("\n\n")[1] for x in "一二四"}, {"[00:00] 第1句\n[00:01] 第2句\n[00:03] 第3句\n"})

    def test_all_of_them_were_done_before(self):
        two = self.recordings("一.m4a", "二.m4a")
        self.assertEqual(self.run_it(*two)[0], 0)
        self.ears.transcribe = None
        code, out, err = self.run_it(*two)
        self.assertEqual((code, err, out.split("\n\n")[1]), (0, "", "以前转过 2 个：一.m4a、二.m4a\n"))
        self.ears.transcribe = lambda x: "又一遍"
        self.assertEqual(self.run_it(two[0], "--again")[:2], (0, f"一.m4a\n转好了：{self.folder / '一 (2).txt'}\n"))
        self.assertIn("又一遍", (self.folder / "一 (2).txt").read_text("utf-8"))

    def test_once_more_and_stopped(self):
        """--again is said once: what is done by then is not done a third time, and what had not begun is not taken for done."""
        four = self.recordings("一.m4a", "二.m4a", "三.m4a", "四.m4a")
        self.sound.talk = blocks(tone(1, 0.1), quiet(1), tone(1, 0.2), quiet(1))
        self.assertEqual(self.run_it(*four)[0], 0)
        n = [0]

        def transcribe(x):
            n[0] += 1
            if n[0] == 6:
                raise KeyboardInterrupt
            return f"第{round(float(np.abs(x).max()) * 10)}句"
        self.ears.transcribe = transcribe
        code, out, err = self.run_it(*four, "--again")
        self.assertEqual((code, err.split("\n")[0]), (1, "没转完：停下了，转到 00:02。去掉 --again 再运行一次，从这里接着转。"))
        code, out, err = self.run_it(*four)
        self.assertEqual((code, err, out.split("\n\n")[1]), (0, "", "转好了 2 个：三.m4a、四.m4a\n以前转过 2 个：一.m4a、二.m4a\n"))
        self.assertEqual(n[0], 6 + 3)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), sorted(f"{x}{again}.txt" for x in "一二三四" for again in ("", " (2)")))

    def test_what_is_missing_of_one_is_in_the_list_too(self):
        """Half a download among sixty: what was said of it then has long gone from the screen."""
        real = self.sound

        def sound(path):
            s = real(path)
            if path.name == "二.m4a":
                s.short, s.seconds, s.tracks = True, 60.0, 2
            return s
        with mock.patch.object(media, "Sound", sound):
            code, out, err = self.run_it("一.m4a", "二.m4a")
        notes = ["文件里有 2 条声音，转的是第 1 条。", "只读到 00:02，文件标着 01:00：可能没有下载完，或者坏了。"]
        self.assertEqual((code, err, out.split("\n\n")[1]), (0, "", "转好了 2 个：一.m4a、二.m4a\n" + "".join(f"注意：二.m4a。{note}\n" for note in notes)))

    def test_two_of_the_same_name(self):
        """As recorders have them: a folder for each day."""
        one, two = self.recordings("001.wav", "x.wav")
        there = self.home / "录音" / "周二"
        there.mkdir()
        two = Path(two).rename(there / "001.wav")
        code, out, err = self.run_it(one, str(two))
        self.assertEqual((code, err, out.split("\n\n")[1]), (0, "", f"转好了 2 个：{one}、{two}\n"))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["001 (2).txt", "001.txt"])

    def test_one_that_was_given_twice(self):
        one, two = self.recordings("一.m4a", "二.m4a")
        code, out, err = self.run_it(one, two, one.upper(), str(Path(one).parent / "*.m4a"))
        self.assertEqual((code, err, out.split("\n\n")[1]), (0, "", "转好了 2 个：一.m4a、二.m4a\n"))

    def test_a_folder_that_takes_no_text(self):
        """It would take none of the others either."""
        code, out, err = self.run_it("一.m4a", "二.m4a", folder=self.folder / "没有")
        self.assertEqual((code, err), (1, f"没有转成：文字存不进 {self.folder / '没有'}：没有这个文件夹。用 --out 换一个文件夹。\n"))
        self.assertEqual(out.split("\n\n")[1], f"没有转成：一.m4a。文字存不进 {self.folder / '没有'}：没有这个文件夹。用 --out 换一个文件夹。\n没开始 1 个：二.m4a\n")

    def test_stopped_before_it_had_begun(self):
        with mock.patch.object(heard, "Heard", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_it("周会.m4a"), (1, "周会.m4a\n", "没转完：停下了。\n"))
            self.assertEqual(self.run_it("周会.m4a", "二.m4a"), (1, "1/2 周会.m4a\n\n没转完：周会.m4a。停下了。\n没开始 1 个：二.m4a\n", "没转完：停下了。\n"))

    def test_the_computer_stays_awake(self):
        asked = []

        class Request:
            def on(self):
                asked.append("on")
                return True

            def off(self):
                asked.append("off")

            def touched(self):
                return 0
        waited = threading.Event()

        def transcribe(x):
            waited.wait(0.5)
            return "话"
        self.ears.transcribe = transcribe
        real = awake.Awake
        for wanted, want in ((True, ["on", "off"]), (False, [])):
            with (mock.patch.object(config, "load", lambda: mock.Mock(replacements={}, keep_awake=wanted)), mock.patch.object(awake, "LOOK", 0.02),
                  mock.patch.object(awake, "Awake", lambda work, on: real(work, on, Request()))):
                self.assertEqual(self.run_it("周会.m4a")[0], 0)
                for _ in range(100):
                    if asked[-1:] == want[-1:]:
                        break
                    waited.wait(0.05)
            self.assertEqual(asked, want)
            asked.clear()

    def progress(self, *times, console, before=0.0):
        """(seconds of the clock, seconds that are done) of an hour."""
        out, now = io.StringIO(), [0.0]
        out.isatty = lambda: console
        with mock.patch.object(recordings.time, "monotonic", lambda: now[0]), contextlib.redirect_stdout(out):
            p = recordings._Progress()
            for now[0], at in times:
                p(at, 3600.0, before)
            p.over()
        return out.getvalue()

    def test_how_far_it_is_in_a_console(self):
        got = self.progress((1.0, 60.0), (1.1, 66.0), (10.0, 600.0), (55.0, 3300.0), console=True)
        self.assertEqual([t.strip() for t in got.split("\r")], ["", "正在转文字 01:00 / 1:00:00", "正在转文字 10:00 / 1:00:00，还要约 50 秒", "正在转文字 55:00 / 1:00:00，还要约 10 秒"])
        self.assertTrue(got.endswith("\n"))
        self.assertIn("还要约 5 分钟", self.progress((60.0, 600.0), console=True))
        wide = lambda t: sum(1 + (c > "\u2e80") for c in t)
        _, one, two, three = self.progress((60.0, 600.0), (120.0, 3500.0), (121.0, 3599.0), console=True).rstrip("\n").split("\r")
        self.assertEqual((wide(one), wide(two), wide(three)), (len("1234567890 10:00 / 1:00:00") + 2 + 6 + 3 + 4, wide(one), wide(two.rstrip())))  # as far as the last one, so that nothing of it stays; and no further

    def test_how_far_it_is_when_it_goes_on(self):
        """What was done the last time says nothing about how long the rest takes."""
        got = self.progress((1.0, 900.0), (2.0, 1799.0), (3.0, 1800.0), (13.0, 2700.0), console=True, before=1800.0)
        self.assertEqual([t.strip() for t in got.split("\r")], ["上次转到 30:00，接着转。", "正在接上 15:00 / 30:00", "正在接上 29:59 / 30:00", "正在转文字 30:00 / 1:00:00", "正在转文字 45:00 / 1:00:00，还要约 10 秒"])

    def test_the_time_that_is_left_when_it_goes_on(self):
        """Only what is new counts, and the time since then."""
        got = self.progress((1.0, 900.0), (40.0, 1799.0), (40.5, 1800.0), (50.5, 1900.0), console=True, before=1800.0)
        self.assertEqual(got.rstrip().split("\r")[-1], "正在转文字 31:40 / 1:00:00，还要约 3 分钟")

    def test_how_far_it_is_elsewhere(self):
        got = self.progress(*((t / 10, t * 6.0) for t in range(1, 600)), console=False)  # a minute of work
        self.assertEqual(got, "正在转文字 30:00 / 1:00:00，还要约 30 秒\n")


if __name__ == "__main__":
    unittest.main()
