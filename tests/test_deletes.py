"""deletes.py, recycle.py and the way back: what is deleted lies in the recycle bin, just as Windows would have put it there, and
comes back to where it was. The bin here is a made-up one in the test's own folder; the real one is refused under a test."""
from __future__ import annotations

import _winapi
import ctypes
import itertools
import os
import random
import shutil
import stat
import struct
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import deletes, moves, recycle, session_store

from . import test_moves

FROM, _SETTINGS = test_moves.FROM, recycle._settings


def bin_in(case: unittest.TestCase, top: Path, room: int = 10 << 30) -> Path:
    """A made-up bin for every drive, in this folder."""
    place = Path(top, "$Recycle.Bin", "S-1-5-21-1-2-3-1001")
    place.mkdir(parents=True)

    def held(root):
        return sum(os.path.getsize(os.path.join(up, n)) for up, _, names in os.walk(place) for n in names if not n.startswith("$I"))
    for p in (mock.patch.object(recycle, "_mine", lambda root: str(place)), mock.patch.object(recycle, "_held", held),
              mock.patch.object(recycle, "_settings", lambda root: (room, False))):
        p.start()
        case.addCleanup(p.stop)
    return place


def note(p: Path) -> tuple[int, int, float, str]:
    """(version, size, when, where it was), as Windows reads it"""
    raw = p.read_bytes()
    version, size, when, many = struct.unpack("<qqqi", raw[:28])
    path = raw[28:].decode("utf-16-le", "surrogatepass")
    assert len(raw) == 28 + 2 * many and path.endswith("\0") and "\0" not in path[:-1], raw
    return version, size, (when - 116444736000000000) / 10_000_000, path[:-1]


class Case(test_moves.Case):
    def setUp(self):
        super().setUp()
        self.bin = bin_in(self, self.top.parent)

    def plan(self, files="", **how) -> deletes.Deletes:
        return deletes.planned(str(how.pop("path", self.top)), files, **how)

    def moved(self, *rules: dict, **how) -> moves.Moves:
        return super().plan(*rules, **how)

    def carry(self, m, turn: str = "", stop: threading.Event | None = None) -> dict:
        rec = self.store.record_moves(turn or self.turn, m)
        (deletes if m.deleted else moves).carry_out(m, stop)
        self.store.moves_made(rec, m)
        return rec

    def names(self, m) -> str:
        return " ".join(os.path.relpath(i.src, self.top).replace("\\", "/") + "/" * i.folder for i in m.items)

    def takes(self, want: str, files="", **how) -> deletes.Deletes:
        """These go, in this order, and come back."""
        m, before = self.plan(files, **how), self.tree()
        self.assertEqual(self.names(m), want)
        if m.items:
            self.carry(m)
            self.assertEqual(m.failed, {})
            gone = {n for n in before if any(f"{n}/".startswith(x.rstrip("/") + "/") for x in want.split())}
            self.assertEqual(self.tree(), {n: v for n, v in before.items() if n not in gone})
            self.assertEqual(sorted(self.binned().values()), sorted(str(self.top / x) for x in want.split()))
            self.assertTrue(self.back()["ok"])
            self.assertEqual((self.tree(), self.binned()), (before, {}))
        return m

    def binned(self) -> dict[str, str]:
        """what it is called in the bin -> where it was; every note has its thing, and every thing its note"""
        notes = {f"$R{f.name[2:]}": note(f)[3] for f in self.bin.iterdir() if f.name.startswith("$I")}
        self.assertEqual(sorted(notes), sorted(f.name for f in self.bin.iterdir() if f.name.startswith("$R")))
        return notes

    def refuses(self, words: str, files="", **how) -> None:
        before = self.tree()
        with self.assertRaises(ValueError) as e:
            self.plan(files, **how)
        self.assertIn(words, str(e.exception))
        self.assertEqual((self.tree(), self.binned()), (before, {}))


class ChoosingTests(Case):
    def test_which_ones(self):
        self.make("a.txt", "b.tmp", "c.TMP", "图.jpg", "表.xlsx", "旧资料/x.docx", "旧资料/深/y.tmp", "空/")
        for files, want in (("*.tmp", "b.tmp c.TMP"), ("*.{tmp,xlsx}", "b.tmp c.TMP 表.xlsx"), ("图片;a.txt", "a.txt 图.jpg"), (["a.txt", "图.jpg"], "a.txt 图.jpg"), ("*", "a.txt 表.xlsx 图.jpg"),
                            ("旧资料/", "旧资料/"), ("旧资料", "旧资料/"), ("旧资料\\", "旧资料/"), ("旧资料/*", "旧资料/x.docx"), ("旧资料/x.docx", "旧资料/x.docx"),
                            ("*/", "旧资料/ 空/"), ("空/;a.txt", "a.txt 空/"), (str(self.top / "a.txt"), "a.txt")):
            with self.subTest(files=files):
                self.takes(want, files)
        self.takes("b.tmp c.TMP 旧资料/深/y.tmp", "*.tmp", recursive=True)
        self.takes("a.txt", path=self.top / "a.txt")
        self.takes("b.tmp", path=self.top / "b.tmp")
        self.takes("旧资料/深/y.tmp", "*", path=self.top / "旧资料" / "深" / "y.tmp")
        self.assertEqual(self.takes("a.txt", "a.txt;没有.txt").missing, ["没有.txt"])
        self.assertEqual((m := self.takes("", "没有.txt")).staying(), ["没找到：没有.txt"], m)

    def test_from_which_days(self):
        self.make("一.txt|2025-03-01", "二.txt|2026-02-03", "截图2026-02-05.png|2026-03-01", "新.txt|2026-06-30")
        self.assertEqual({os.path.basename(p): about for p, about in self.takes("二.txt 截图2026-02-05.png", dates="2026-02").about.items()},
                         {"截图2026-02-05.png": "20 字节，2026-02-05", "二.txt": "7 字节，2026-02-03"})
        with mock.patch.object(moves.time, "time", return_value=time.mktime((2026, 7, 1, 12, 0, 0, 0, 0, -1))):
            m = self.takes("二.txt 截图2026-02-05.png 一.txt", "*", dates="90d")
        self.assertIn("2026-03-01", m.about[str(self.top / "截图2026-02-05.png")])  # not touched since: this is the day that counts
        self.takes("二.txt", "*.txt", dates="2026-01..2026-03")

    def test_a_space_is_part_of_a_name(self):
        """屏幕截图 *.png was read as 屏幕截图 and *.png: every picture there."""
        self.make("屏幕截图 1.png", "结婚照.png", "a.jpg", "b.gif", "报告 - 副本 (2).docx", "报告.docx", "合同 1.pdf", "工资单.pdf", "合同/甲.pdf", "新建文件夹 (2)/x.txt", "照片/y.txt")
        for files, want in (("屏幕截图 *.png", "屏幕截图 1.png"), ("屏幕截图 *", "屏幕截图 1.png"), ("* - 副本 *", "报告 - 副本 (2).docx"), ("合同 *.pdf", "合同 1.pdf"), ("图片 *.jpg", ""),
                            ("照片 *.gif", ""), ("新建文件夹 */", "新建文件夹 (2)/"), ("*.jpg *.gif", "a.jpg b.gif"), ("*.{jpg,pdf} *.gif", "a.jpg b.gif 工资单.pdf 合同 1.pdf"), ("*.jpg, *.gif", "a.jpg b.gif")):
            with self.subTest(files=files):
                self.assertEqual(self.names(self.plan(files)), want)

    def test_nothing_is_not_everything(self):
        self.make("a.txt", "旧/b.txt")
        for files in ("", " ", [], [""], [" ", ""], '""', ";", "\n", ".", "./", "、", ",", "..", "旧/..", str(self.top), str(self.top) + "\\", "/"):
            with self.subTest(files=files), self.assertRaises(ValueError) as e:
                self.plan(files)
            self.assertRegex(str(e.exception), "写清楚删哪些|files 写 path 里面的东西")
        self.refuses("写清楚删哪些", ";", dates="2026")
        self.assertEqual(self.names(self.plan(" ", dates="2026")), "a.txt")  # not given, and the days are
        self.refuses("dates 没有写从哪天到哪天", dates="..")
        self.refuses("dates 看不懂 0d", dates="0d")
        self.refuses("不认 ! 这样的写法。要留下的写在 skip 里", "*;!a.txt")
        self.refuses("不认 - 这样的写法。要留下的写在 skip 里", "*;-*.txt")
        self.refuses("旧 就是 path 写的这个文件夹。要删它，path 写它外面的那个，files 写 旧/", "旧/", path=self.top / "旧")
        self.assertEqual(self.names(self.plan("*", skip=" ")), "a.txt")

    def test_exact_names(self):
        self.make("a{b,c}.txt", "ab.txt", "ac.txt", "a.txt", "b.txt", "!x.txt")
        for files, want in (("a{b,c}.txt", "a{b,c}.txt"), ("a.txt ; b.txt", "a.txt b.txt"), ("a.txt\r\nb.txt\r\n", "a.txt b.txt"), (["a.txt\n", " b.txt "], "a.txt b.txt"), ("!x.txt", "!x.txt"),
                            ("ab.{txt,md}", "ab.txt")):
            with self.subTest(files=files):
                self.assertEqual(self.names(self.plan(files)), want)

    def test_empty_folders(self):
        self.make("空/", "空的/里面也空/", "旧/a.txt", "半/空/", "半/深/b.txt", "a.txt")
        _winapi.CreateJunction(str(self.top / "旧"), str(self.top / "链"))
        self.assertEqual(self.names(m := self.plan("空文件夹")), "空/ 空的/")
        self.assertEqual(m.question(), "要把「下载」里的 2 个文件夹（空的）放进回收站，可以吗？")
        self.assertEqual(self.names(self.plan("a.txt;空文件夹", recursive=True)), "a.txt 空/ 空的/ 半/空/ 旧/a.txt")
        os.rmdir(self.top / "链")
        for d in ("空", "空的/里面也空", "空的", "半/空"):
            os.rmdir(self.top / d)
        self.assertEqual(self.plan("空文件夹").staying()[-1], "没找到：空文件夹")

    def test_how_old_a_folder_is(self):
        """旧 was made long ago, and what is in it yesterday: it has been touched."""
        self.make("旧/深/稿.txt|2026-06-29", "旧/b.txt|2025-01-01", "老/c.txt|2025-01-02", "空/")
        for d, day in (("旧", (2025, 1, 1)), ("老", (2026, 6, 30)), ("空", (2025, 1, 1))):
            os.utime(self.top / d, (time.mktime((*day, 12, 0, 0, 0, 0, -1)),) * 2)
        with mock.patch.object(moves.time, "time", return_value=time.mktime((2026, 7, 1, 12, 0, 0, 0, 0, -1))):
            m = self.plan("*/", dates="180d")
            self.assertEqual(self.names(m), "空/ 老/")
            self.assertEqual(m.about[str(self.top / "老")], "1 个文件，9 字节，2025-01-02")
            self.assertEqual(self.names(self.plan("旧/", dates="180d")), "")
        self.assertEqual(self.names(self.plan("*/", dates="2026-06")), "旧/")

    def test_changed_in_a_folder_meanwhile(self):
        """As many files and as large as before, and still not what was shown."""
        def another(old):
            os.remove(old / "深" / "a.txt")
            self.make("旧/深/b.txt|2026-01-01")
        for change in (lambda old: (old / "深" / "a.txt").write_text("旧/深/A.TXT", "utf-8"), another, lambda old: (old / "空").rmdir(), lambda old: (old / "新").mkdir()):
            self.make("旧/深/a.txt|2026-01-01", "旧/n.txt|2026-02-01", "旧/空/", "b.txt")
            m = self.plan("旧/;b.txt")
            change(self.top / "旧")
            self.carry(m)
            self.assertEqual((m.failed, self.names(m)), ({str(self.top / "旧"): "给用户看过以后又变了"}, "b.txt"))
            self.back()
            shutil.rmtree(self.top / "旧")

    def test_more_than_a_heap_of_files(self):
        """A project, or where a program has its data: not with all folders, and when it is named the list says what it is."""
        self.make("项目/.git/x", "备份/我的项目/package.json", "备份/a.txt", "聊天/WeChat Files/db", "WeChat Files/db", "旧/a.txt")
        m = self.plan("*/")
        self.assertEqual((self.names(m), m.left), ("旧/", {"程序放东西的文件夹": ["WeChat Files"], "代码项目": ["项目"], "里面有代码项目的": ["备份"], "里面有程序的数据的": ["聊天"]}))
        m = self.plan("项目/;备份/;聊天/;WeChat Files/;旧/")
        self.assertEqual({os.path.basename(p): a.partition("2026-07-01")[2] for p, a in m.about.items()},
                         {"项目": "，代码项目", "备份": "，里面有代码项目", "聊天": "，里面有程序的数据", "WeChat Files": "，程序放东西的文件夹", "旧": ""})

    def test_a_name_in_the_folders_too(self):
        """.DS_Store is written out: all of them, though else such a file is left where it is and not even named."""
        self.make(".DS_Store", "甲/.DS_Store", "甲/乙/Thumbs.db", "甲/a.jpg", "a.jpg", "甲/.env", "甲/b.tmp", "旧/c.txt", "甲/旧/d.txt")
        for files, want in ((".DS_Store;Thumbs.db", ".DS_Store 甲/.DS_Store 甲/乙/Thumbs.db"), ("*", "a.jpg 甲/a.jpg 甲/旧/d.txt 旧/c.txt"), (".env;b.tmp", "甲/.env 甲/b.tmp")):
            with self.subTest(files=files):
                self.assertEqual(self.names(self.plan(files, recursive=True)), want)
        self.assertEqual(self.plan("a.jpg;草稿.docx", recursive=True).missing, ["草稿.docx"])
        m = self.plan("草稿.docx;稿子/", recursive=True)
        self.assertEqual((m.items, m.missing + m.nothing), ([], ["草稿.docx", "稿子/"]))

    def test_a_name_with_a_dot_at_its_end(self):
        """Windows opens a.txt. as a.txt. It stays, and it goes with its folder; then the list does not say that it stays."""
        self.make("旧/x.txt", "b.tmp")
        with open("\\\\?\\" + str(self.top / "旧" / "怪.txt."), "w"), open("\\\\?\\" + str(self.top / "怪.tmp."), "w"):
            pass
        self.addCleanup(lambda: [os.remove("\\\\?\\" + str(p)) for p in (self.top / "旧" / "怪.txt.", self.top / "怪.tmp.") if moves.there(str(p))])
        self.assertEqual(self.plan("*", recursive=True).left[moves.ODD], ["怪.tmp.", "旧\\怪.txt."])
        m = self.plan("旧/;*.tmp", recursive=True)
        self.assertEqual((self.names(m), m.left[moves.ODD], m.about[str(self.top / "旧")][:4]), ("b.tmp 旧/", ["怪.tmp."], "2 个文"))

    def test_folders_of_one_name(self):
        self.make("缓存/a.txt", "甲/缓存/b.txt", "甲/c.txt")
        self.assertEqual((self.names(self.plan("缓存/")), self.names(self.plan("缓存/", recursive=True))), ("缓存/", "缓存/ 甲/缓存/"))

    def test_a_folder_alone_says_nothing(self):
        self.make("旧/a.txt")
        for path in (self.top, self.top / "旧"):
            self.refuses("写清楚删哪些", path=path)
        self.refuses("没有这个文件或文件夹", "*", path=self.top / "没有")

    def test_a_kind_that_is_a_folder_too(self):
        self.make("图片/a.jpg", "b.jpg")
        self.refuses("要删文件夹写 图片/，要删这一类文件写扩展名", "图片")
        self.takes("图片/", "图片/")
        self.takes("b.jpg", "*.jpg")

    def test_what_nobody_named(self):
        """It belongs to a program, or somebody is at work on it."""
        self.make("a.txt", "~$a.docx", "快捷.lnk", "b.crdownload", "c.tmp", "藏.txt", "项目/.git/HEAD", "项目/x.py", "空/")
        hide(self.top / "藏.txt")
        self.assertEqual(self.takes("a.txt", "*").left, {"隐藏的": ["~$a.docx", "藏.txt"], "快捷方式": ["快捷.lnk"], "没下载完的": ["b.crdownload", "c.tmp"], "文件夹": ["空", "项目"]})
        self.takes("空/", "*/")
        self.takes("藏.txt", "藏.txt")
        self.takes("快捷.lnk", "*.lnk")
        self.takes("b.crdownload c.tmp", "*.crdownload;*.tmp")
        self.takes("b.crdownload c.tmp", "*.{log,tmp,crdownload}")
        self.takes("项目/", "项目/")
        self.takes("~$a.docx", "~$a.docx")

    def test_what_is_to_stay(self):
        self.make("a.pdf", "发票.pdf", "旧/x.txt", "旧/深/发票2.pdf", "空/", "新/y.txt")
        self.assertEqual(self.takes("a.pdf", "*.pdf", skip="*发票*").left["说了不动的"], ["发票.pdf"])
        self.assertEqual(self.takes("空/ 新/", "*/", skip="*发票*").left, {"其余的文件": ["a.pdf", "发票.pdf"], "里面有说了不动的": ["旧"]})
        self.assertEqual(self.takes("旧/ 空/", "*/", skip="新/").left["说了不动的"], ["新"])
        self.takes("空/", "*/", skip=["新/y.txt", "旧/深/"])
        self.takes("a.pdf 发票.pdf 旧/x.txt 新/y.txt", "*", skip="旧/深/", recursive=True)
        self.takes("a.pdf 发票.pdf 新/y.txt", "*", skip="旧*/", recursive=True)
        self.assertEqual(self.takes("空/ 新/", "*/", skip="发票2.pdf").left["里面有说了不动的"], ["旧"])  # called so, however deep it lies

    def test_what_goes_with_its_folder(self):
        self.make("旧/a.txt", "旧/~$b.docx", "旧/深/c.txt", "d.txt", "项目/.git/HEAD", "项目/旧/x.txt")
        m = self.takes("d.txt 旧/", "旧/;*.txt", recursive=True)
        self.assertEqual((m.left.get("说了不动的"), m.inside), (None, {str(self.top / "旧"): 3}))
        self.assertNotIn("~$b.docx", "".join(m.staying()))
        self.takes("旧/a.txt", "旧/a.txt")

    def test_only_in_the_cloud(self):
        self.make("a.txt", "云.txt", "夹/深/云2.txt", "夹2/b.txt")
        real = moves._entry

        def entry(path, inside, st, guard=""):
            f = real(path, inside, st, guard)
            if f.name.startswith("云"):
                object.__setattr__(f, "attributes", f.attributes | 0x400000)
            return f
        with mock.patch.object(moves, "_entry", entry):
            m = self.plan("*;*/")
        self.assertEqual((self.names(m), m.left), ("a.txt 夹2/", {"只在云端的": ["云.txt"], "里面有只在云端的": ["夹"]}))

    def test_places_that_are_off_limits(self):
        self.make("工作/a.txt", "b.txt")
        self.assertEqual(self.names(self.plan("*", path=self.top / "工作", cwd=str(self.top / "工作"))), "工作/a.txt")
        self.refuses("这是这个对话的工作文件夹，不能删", "工作/", cwd=str(self.top / "工作"))
        self.refuses("这是这个对话的工作文件夹，不能删", "工作/", cwd=str(self.top / "工作" / "深"))
        self.refuses("Windows 和程序放东西的地方", "*.dll", path=Path(os.environ["SystemRoot"], "System32"))
        old = self.bin / "$RABCDEF.txt"
        old.write_text("别人的")
        for path, files in ((old, ""), (self.bin, "*"), (self.bin.parent, "*/")):
            with self.assertRaises(ValueError) as e:
                self.plan(files, path=path)
            self.assertIn("回收站里的不动", str(e.exception))
        with self.assertRaises(ValueError) as e:  # and nothing is taken out of it by the other tool
            moves.planned(self.bin, [{"files": "*", "to": str(self.top)}])
        self.assertIn("Windows 和程序放东西的地方", str(e.exception))
        self.assertTrue(old.exists())
        old.unlink()
        with mock.patch.object(deletes.paths, "known_folders", return_value={"下载": self.top}):
            self.refuses("这是 Windows 用的文件夹，不能删", "下载/", path=self.top.parent)
        with self.assertRaises(ValueError) as e:
            self.plan("b.txt", refuse=lambda p: "这是 voice-claude 自己的文件")
        self.assertIn("自己的文件", str(e.exception))

    def test_too_many_and_too_deep(self):
        self.make(*(f"{n}.txt" for n in range(6)))
        with mock.patch.object(moves, "MOST", 5):
            self.refuses("一次最多删 5 个，这里有 6 个", "*")
            self.takes("1.txt 2.txt", "1.txt;2.txt")
        with mock.patch.object(moves, "LONGEST", len(str(self.top / "1.txt")) - 1):
            m = self.plan("*")
        self.assertEqual((m.items, m.left["路径太长的"]), ([], [f"{n}.txt" for n in range(6)]))

    def test_a_link_goes_and_not_what_it_leads_to(self):
        self.make("真的/a.txt")
        _winapi.CreateJunction(str(self.top / "真的"), str(self.top / "链接"))
        m = self.plan("链接/")
        self.assertEqual((self.names(m), m.about, m.inside, m.items[0].size), ("链接/", {str(self.top / "链接"): "只是一个链接，它指向的不动"}, {}, 0))
        self.assertEqual(m.question(), "要把「下载」里的 链接 文件夹 放进回收站，可以吗？")
        self.carry(m)
        self.assertEqual((m.failed, self.tree()), ({}, {"真的": None, "真的/a.txt": "真的/a.txt"}))
        self.back()
        self.assertEqual(os.lstat(self.top / "链接").st_reparse_tag, stat.IO_REPARSE_TAG_MOUNT_POINT)
        self.assertEqual((self.top / "链接" / "a.txt").read_text("utf-8"), "真的/a.txt")
        os.rmdir(self.top / "链接")

    def test_a_folder_with_one_in_it_that_cannot_be_opened(self):
        self.make("旧/a.txt", "旧/锁着/b.txt", "空/")
        look = os.scandir

        def scandir(p):
            if str(p).endswith("锁着"):
                raise PermissionError(13, "Zugriff verweigert")
            return look(p)
        with mock.patch.object(os, "scandir", scandir):
            m = self.plan("*/")
        self.assertEqual((self.names(m), m.left), ("空/", {"打不开的文件夹": ["旧"]}))

    def test_a_folder_with_links_in_it(self):
        """What they lead to is not in it: not counted, not looked through, and it stays."""
        self.make("旧/a.txt", "别处/b.txt", "别处/合同.txt")
        for name, to in (("链", "别处"), ("圈", "旧")):  # (one leads back into itself)
            _winapi.CreateJunction(str(self.top / to), str(self.top / "旧" / name))
        m = self.plan("旧/", skip="合同.txt")
        self.assertEqual((self.names(m), m.inside, m.items[0].size), ("旧/", {str(self.top / "旧"): 3}, len("旧/a.txt".encode())))
        os.rmdir(self.top / "旧" / "圈")
        self.carry(m := self.plan("旧/"))
        self.assertEqual((m.failed, self.tree()), ({}, {"别处": None, "别处/b.txt": "别处/b.txt", "别处/合同.txt": "别处/合同.txt"}))
        self.back()
        self.assertEqual(sorted(os.listdir(self.top / "旧" / "链")), ["b.txt", "合同.txt"])
        os.rmdir(self.top / "旧" / "链")


class WordTests(Case):
    def test_questions(self):
        self.make("a.txt", "b.txt", "旧/x.txt", "旧/深/y.txt", "空/", "空2/")
        for files, question, title in (("a.txt", "要把「下载」里的 a.txt 放进回收站，可以吗？", "删除 a.txt"),
                                       ("*", "要把「下载」里的 2 个文件放进回收站，可以吗？", "删除 2 个文件"),
                                       ("旧/", "要把「下载」里的 旧 文件夹（里面有 2 个文件）放进回收站，可以吗？", "删除 旧"),
                                       ("空/", "要把「下载」里的 空 文件夹（空的）放进回收站，可以吗？", "删除 空"),
                                       ("空/;空2/", "要把「下载」里的 2 个文件夹（空的）放进回收站，可以吗？", "删除 2 个文件夹"),
                                       ("空/;旧/;a.txt", "要把「下载」里的 1 个文件和 2 个文件夹（里面有 2 个文件）放进回收站，可以吗？", "删除 1 个文件和 2 个文件夹"),
                                       ("空/;a.txt", "要把「下载」里的 1 个文件和 1 个文件夹（空的）放进回收站，可以吗？", "删除 1 个文件和 1 个文件夹")):
            m = self.plan(files)
            self.assertEqual((m.question(), m.title), (question, title))
        self.assertEqual(self.plan("*.txt", recursive=True).question(), "要把「下载」和子文件夹里的 4 个文件放进回收站，可以吗？")

    def test_the_list(self):
        self.make("a.txt", "b.pdf|2026-02-03", "旧/x.txt", "空/", ".藏/x")
        self.assertEqual(self.plan("a.txt").listing(), f"{self.top}\n  a.txt（5 字节，2026-07-01）")
        self.assertEqual(self.plan("*;*/", skip="a.txt").listing(),
                         f"{self.top}\n一共 3 个，14 字节\n  b.pdf（5 字节，2026-02-03）\n  旧\\（1 个文件，9 字节，2026-07-01）\n  空\\（空的）\n不动：隐藏的 1 个（.藏），说了不动的 1 个（a.txt）")
        self.make(*(f"{n}.{'jpg' if n % 3 else 'pdf'}" for n in range(20)))
        long = self.plan("*;旧/", skip="a.txt").listing(most=3).split("\n")
        self.assertEqual(long[1:], ["一共 22 个，124 字节：图片 13 个，文档 8 个，文件夹 1 个", "不动：文件夹 1 个（空），说了不动的 1 个（a.txt）",
                                    "  0.pdf（5 字节，2026-07-01）", "  1.jpg（5 字节，2026-07-01）", "  2.jpg（5 字节，2026-07-01）", "  …还有 19 个"])
        self.assertIn("一共 13 个，72 字节\n", self.plan("*.jpg").listing())  # of one kind: the question says so already

    def test_what_is_in_onedrive(self):
        self.make("a.txt", "网盘/b.txt")
        with mock.patch.dict(os.environ, {"OneDrive": str(self.top / "网盘")}):
            self.assertNotIn("OneDrive", self.plan("a.txt").listing())
            self.assertIn("在 OneDrive 里：云端的那一份也会删掉", self.plan("*", path=self.top / "网盘").listing())

    def test_names_that_are_not_what_they_look_like(self):
        self.make("发票\u202efdp.exe")
        m = self.plan("*.exe")
        self.assertNotIn("\u202e", m.listing() + m.question())


class PlaceTests(Case):
    """Where there is no bin, nothing is deleted."""

    def test_no_bin(self):
        self.make("a.txt")
        for why in ("U 盘和存储卡没有回收站", "网络上的文件夹没有回收站", "这个盘没有回收站", "C 盘的回收站是关着的"):
            with mock.patch.object(recycle, "of", side_effect=ValueError(why)):
                self.refuses(f"{why}，删掉就找不回来，所以没有动。真要删，请用户自己删", "a.txt")

    def test_which_bin(self):
        """What Windows says of the drive decides."""
        self.make("a.txt")
        there = str(self.top)
        with mock.patch.object(recycle, "_settings", lambda root: (1 << 30, True)), self.assertRaisesRegex(ValueError, "^. 盘的回收站是关着的$"):
            recycle.of(there)
        with self.assertRaisesRegex(ValueError, "^网络上的文件夹没有回收站$"):
            recycle.of("\\\\localhost\\C$\\x")
        for kind, why in ((2, "U 盘和存储卡没有回收站"), (4, "网络上的文件夹没有回收站"), (5, "这个盘没有回收站"), (6, "这个盘没有回收站"), (0, "这个盘没有回收站")):
            with mock.patch.object(recycle.paths, "drive_kind", lambda root, kind=kind: kind), self.assertRaisesRegex(ValueError, f"^{why}$"):
                recycle.of(there)
        for held in (None, 5):
            with mock.patch.object(recycle, "_held", lambda root: held):
                if held is None:
                    self.assertRaisesRegex(ValueError, "^. 盘的回收站现在用不了$", recycle.of, there)
                else:
                    b = recycle.of(there)
                    self.assertEqual((b.drive, b.folder, b.most, b.held), (f"{there[0].upper()} 盘", str(self.bin), 10 << 30, 5))

    def test_a_drive_from_which_nothing_was_deleted_yet(self):
        """Windows makes the folder there; when it does not, nothing is deleted."""
        self.make("a.txt")
        shutil.rmtree(self.bin)
        asked = []
        with mock.patch.object(recycle, "_made_by_windows", lambda folder, place: asked.append((folder, place))):
            self.assertRaisesRegex(ValueError, "回收站现在用不了", recycle.of, str(self.top))
        self.assertEqual(asked, [(str(self.top), str(self.bin))])
        with mock.patch.object(recycle, "_made_by_windows", lambda folder, place: os.makedirs(place)):
            self.takes("a.txt", "a.txt")

    def test_how_windows_is_made_to_make_it(self):
        """An empty file of ours goes there in Windows' own way, and is taken out again. Never in a test: here somebody else plays Windows."""
        self.make("a.txt")
        self.assertRaises(RuntimeError, recycle._made_by_windows, str(self.top), str(self.bin))
        shutil.rmtree(self.bin)
        dll, went = ctypes.WinDLL, []

        def windows(order):
            p = ctypes.wstring_at(order._obj.which)
            went.append((os.path.dirname(p), os.path.getsize(p), order._obj.what, bool(order._obj.how & 0x40)))
            if len(went) == 2:  # it does nothing this time
                return 1
            self.bin.mkdir()
            for name, was in (("$RABCDEF.tmp", p), ("$RSTRANG.txt", "C:\\x\\别人的.txt")):
                recycle.write_note(str(self.bin / name), was, 0)
            os.rename(p, self.bin / "$RABCDEF.tmp")
            return 0
        with mock.patch.object(recycle.testing, "under_test_runner", return_value=False), \
                mock.patch.object(ctypes, "WinDLL", lambda name, **k: mock.Mock(SHFileOperationW=windows) if name == "shell32" else dll(name, **k)):
            for _ in range(2):
                recycle._made_by_windows(str(self.top), str(self.bin))
                self.assertEqual(([p.name for p in self.bin.iterdir()], self.tree()), (["$ISTRANG.txt"], {"a.txt": "a.txt"}))
        self.assertEqual(went, [(str(self.top), 0, 3, True)] * 2)

    def test_how_much_it_takes(self):
        self.assertRegex(recycle._who(), r"^S-1(-\d+){2,}$")
        root, said = os.path.splitdrive(str(self.top))[0] + os.sep, {}
        total, GB = shutil.disk_usage(root).total, 1 << 30
        with mock.patch.object(recycle, "_value", lambda hive, key, name: said.get(name)):
            most, off = _SETTINGS(root)  # Windows has written nothing down yet: this much it takes then
            self.assertAlmostEqual(most, min(total, 40 * GB) / 10 + max(0, total - 40 * GB) / 20, delta=1 << 20)
            self.assertFalse(off)
            for said, comes in (({"MaxCapacity": 500, "NukeOnDelete": 0}, (500 << 20, False)), ({"MaxCapacity": 500, "NukeOnDelete": 1}, (500 << 20, True)),
                                ({"MaxCapacity": 0, "NoRecycleFiles": 1}, (0, True))):
                self.assertEqual(_SETTINGS(root), comes)

    def test_no_room_in_it(self):
        """Windows would throw out for good what has lain there longest."""
        self.make("a.txt", "b.txt", "夹/c.txt")
        with mock.patch.object(recycle, "_settings", lambda root: (10, False)):
            self.takes("a.txt b.txt", "*.txt")
        for room, words in ((16, "^. 盘的回收站放不下：要放 14 字节，还剩 11 字节，没有动。请用户自己清空回收站，或者自己删$"),
                            (12, "^. 盘的回收站最多放得下 12 字节，这些有 14 字节，清空了也放不下，没有动。请用户自己删$")):
            with mock.patch.object(recycle, "_settings", lambda root: (room, False)):
                self.carry(self.plan("a.txt"))
                with self.assertRaises(ValueError) as e:
                    self.plan("b.txt;夹/")
                self.assertRegex(str(e.exception), words)
            self.back()

    def test_the_real_one_is_not_for_tests(self):
        mock.patch.stopall()
        self.make("a.txt")
        self.assertRaises(RuntimeError, recycle.of, str(self.top))
        self.assertTrue((self.top / "a.txt").exists())


class BinTests(Case):
    def test_as_windows_puts_it_there(self):
        self.make("a b.tar.gz", "没有扩展名", "旧资料.2025/x.txt", "旧资料.2025/y/z.txt")
        before = time.time()
        self.carry(m := self.plan("*;*/"))
        self.assertEqual(m.failed, {})
        by_name = {os.path.basename(was): name for name, was in self.binned().items()}
        self.assertRegex(by_name["a b.tar.gz"], r"^\$R[A-Z0-9]{6}\.gz$")
        self.assertRegex(by_name["没有扩展名"], r"^\$R[A-Z0-9]{6}$")
        self.assertRegex(by_name["旧资料.2025"], r"^\$R[A-Z0-9]{6}\.2025$")
        for name, size in (("a b.tar.gz", 10), ("旧资料.2025", len("旧资料.2025/x.txt".encode()) + len("旧资料.2025/y/z.txt".encode()))):
            thing = str(self.bin / by_name[name])
            self.assertEqual((recycle.thing_of(recycle.note_of(thing)), recycle.holds(thing), recycle.inside(thing)), (thing, True, True))
            version, was, when, path = note(Path(recycle.note_of(thing)))
            self.assertEqual((version, was, path), (2, size, str(self.top / name)))
            self.assertTrue(before - 2 < when < time.time() + 2, when)

    def test_what_is_in_a_bin(self):
        for p, holds, inside in ((r"C:\$Recycle.Bin\S-1\$RABCDEF.txt", True, True), (r"C:\$RECYCLE.BIN\$R123456", True, True), (r"C:\$Recycle.Bin\S-1\$RABCDEF\x.txt", False, True),
                                 (r"C:\$Recycle.Bin\S-1\$IABCDEF.txt", False, True), (r"C:\x\$RABCDEF.txt", False, False), (r"C:\$Recycle.Bin", False, True)):
            self.assertEqual((recycle.holds(p), recycle.inside(p)), (holds, inside), p)

    def test_no_two_get_one_place(self):
        with mock.patch.object(recycle.secrets, "choice", side_effect=iter("AAAAAA" "AAAAAA" "BBBBBB" "CCCCCC")):
            (self.bin / "$IBBBBBB.txt").write_text("别人的")
            given: set[str] = set()
            self.assertEqual([os.path.basename(recycle.place_for(str(self.bin), "x.txt", given)) for _ in range(2)], ["$RAAAAAA.txt", "$RCCCCCC.txt"])

    def test_a_note_is_never_written_over(self):
        thing = str(self.bin / "$RAAAAAA.txt")
        recycle.write_note(thing, "C:\\a.txt", 1)
        was = Path(recycle.note_of(thing)).read_bytes()
        self.assertRaises(FileExistsError, recycle.write_note, thing, "C:\\b.txt", 2)
        self.assertEqual(Path(recycle.note_of(thing)).read_bytes(), was)
        recycle.drop_note(str(self.top / "$RAAAAAA.txt"))  # only what lies in a bin has one
        self.assertTrue(Path(recycle.note_of(thing)).exists())


class GoingTests(Case):
    def test_the_note_is_there_before_the_file(self):
        """Else it would lie in the bin and nobody would see it."""
        self.make("a.txt")
        seen, real = [], moves.move

        def move(a, b, stop=None):
            seen.append(note(Path(recycle.note_of(b)))[3])
            real(a, b, stop)
        m = self.plan("a.txt")
        with mock.patch.object(moves, "move", move):
            self.carry(m)
        self.assertEqual((seen, m.failed), ([str(self.top / "a.txt")], {}))

    def test_one_that_does_not_go_leaves_no_note(self):
        self.make("a.txt", "b.txt")
        m = self.plan("*")
        with open(self.top / "a.txt"):
            self.carry(m)
        self.assertEqual({os.path.basename(p): why for p, why in m.failed.items()}, {"a.txt": "正开着，或者没有权限"})
        self.assertEqual((self.names(m), sorted(self.files()), list(self.binned().values())), ("b.txt", ["a.txt"], [str(self.top / "b.txt")]))
        self.back()
        self.assertEqual((sorted(self.files()), self.binned()), (["a.txt", "b.txt"], {}))

    def test_what_changed_after_it_was_shown(self):
        """The yes was to what was in the list."""
        self.make("a.txt", "b.txt", "c.txt", "夹/x.txt", "夹2/y.txt")
        m = self.plan("*;*/")
        (self.top / "a.txt").write_text("又写了新的", "utf-8")
        (self.top / "夹" / "刚放进来的.txt").write_text("x", "utf-8")
        (self.top / "c.txt").unlink()
        self.carry(m)
        self.assertEqual({os.path.basename(p): why for p, why in m.failed.items()}, {"a.txt": "给用户看过以后又变了", "夹": "给用户看过以后又变了", "c.txt": "找不到了"})
        self.assertEqual(sorted(self.tree()), ["a.txt", "夹", "夹/x.txt", "夹/刚放进来的.txt"])
        self.assertEqual(sorted(self.binned().values()), [str(self.top / "b.txt"), str(self.top / "夹2")])

    def test_stopped_half_way(self):
        self.make(*(f"{n}.txt" for n in range(5)))
        before, stop, real = self.tree(), threading.Event(), moves.move

        def move(a, b, s=None):
            real(a, b, s)
            if a.endswith("2.txt"):
                stop.set()
        m = self.plan("*")
        with mock.patch.object(moves, "move", move):
            self.carry(m, stop=stop)
        self.assertEqual((self.names(m), set(m.failed.values()), len(self.binned())), ("0.txt 1.txt 2.txt", {"停下了"}, 3))
        self.back()
        self.assertEqual((self.tree(), self.binned()), (before, {}))

    def test_no_room_for_the_note(self):
        self.make("a.txt")
        with mock.patch.object(recycle.struct, "pack", side_effect=OSError(28, "No space left on device")):
            self.carry(m := self.plan("a.txt"))
        self.assertEqual((len(m.failed), self.tree(), os.listdir(self.bin)), (1, {"a.txt": "a.txt"}, []))

    def test_as_it_was(self):
        """Its dates, that it is read-only or hidden, what else is stuck to it."""
        self.make("只读.txt|2025-03-04", "藏.txt|2025-03-05", "夹/x.txt|2025-03-06")
        os.chmod(self.top / "只读.txt", 0o444)
        hide(self.top / "藏.txt")
        with open(f"{self.top / '夹' / 'x.txt'}:Zone.Identifier", "w") as f:
            f.write("[ZoneTransfer]")

        def looks():
            return {n: (st.st_size, st.st_mtime_ns, getattr(st, "st_birthtime_ns", st.st_ctime_ns), st.st_file_attributes) for n in ("只读.txt", "藏.txt", "夹", "夹/x.txt") for st in [os.stat(self.top / n)]}
        was = looks()
        self.carry(m := self.plan("只读.txt;藏.txt;夹/"))
        self.assertEqual((m.failed, self.tree()), ({}, {}))
        self.back()
        self.assertEqual(looks(), was)
        with open(f"{self.top / '夹' / 'x.txt'}:Zone.Identifier") as f:
            self.assertEqual(f.read(), "[ZoneTransfer]")
        os.chmod(self.top / "只读.txt", 0o666)


class EndedTests(test_moves.EndedTests):
    """The program ended at some step, on the way there or on the way back."""

    def setUp(self):
        super().setUp()
        self.bin = bin_in(self, self.top.parent)

    def every(self, *what) -> None:
        for keeps, on_the_way_back in itertools.product((True, False), (False, True)):
            for n in itertools.count():
                shutil.rmtree(self.top)
                self.top.mkdir()
                self.make("a.txt|2026-01-01", "b.txt|2026-01-02", "夹/x.txt|2026-01-03", "夹/深/y.txt|2026-01-04", "c.pdf|2026-01-05")
                before, self.turn = self.tree(), self.store.begin_turn("删")["id"]

                def there():
                    for x in what:
                        self.edit(*x) if isinstance(x, tuple) else self.carry(x())
                with mock.patch.object(moves, "_keeps_numbers", return_value=keeps):
                    if on_the_way_back:
                        there()
                    ended = self.ends((lambda: self.store.rollback([self.turn])) if on_the_way_back else there, n)
                    r = self.back()
                self.assertEqual((self.tree(), r["lost"], r["thrown_out"], r["stuck"]), (before, [], [], {}), (keeps, on_the_way_back, n, r["message"]))
                left = sorted(f.name for f in self.bin.iterdir())
                self.assertEqual([f for f in left if f.startswith("$R")], [])
                for f in left:  # the note of the step at which it ended
                    (self.bin / f).unlink()
                self.assertLess(len(left), 2)
                if not ended:
                    break
            self.assertGreater(n, 2)

    def carry(self, m, turn="", stop=None):
        rec = self.store.record_moves(turn or self.turn, m)
        (deletes if m.deleted else moves).carry_out(m, stop)
        self.store.moves_made(rec, m)
        return rec

    def test_deleted(self):
        self.every(lambda: deletes.planned(str(self.top), "a.txt;夹/;*.pdf"))

    def test_with_other_things(self):
        self.every(("a.txt", "改过"), lambda: moves.planned(self.top, [{"files": "*.txt", "to": "归档"}, {"files": "夹/", "to": "归档"}]), lambda: deletes.planned(str(self.top / "归档"), "a.txt;夹/"),
                   ("归档/a.txt", "同名的新文件"), lambda: deletes.planned(str(self.top), "归档/;c.pdf"))

    def test_one_that_had_not_gone_yet_and_was_moved_since(self):
        """It is not in the bin, and never was: nothing is said of it."""
        self.make("a.txt", "b.txt", "c.txt")
        self.assertTrue(self.ends(lambda: self.carry(deletes.planned(str(self.top), "a.txt;b.txt")), 1))
        self.carry(moves.planned(self.top, [{"files": "b.txt", "to": "资料"}]), self.store.begin_turn("移")["id"])
        dry, r = self.store.rollback_turn(dry_run=True, what="deleted"), self.store.rollback_turn(what="deleted")
        self.assertEqual((dry["message"], r["message"], r["thrown_out"]), ("把 a.txt 放回原处。", "a.txt 放回了原处。", []))
        self.assertEqual(self.files(), {"a.txt": "a.txt", "资料/b.txt": "b.txt", "c.txt": "c.txt"})

    test_names_that_move_up_and_change_places = test_changed_and_moved_on_by_a_second_list = test_two_that_look_the_same = None
    test_two_names_of_one_file = test_known_again_without_a_number = None


class BackTests(Case):
    def test_only_what_was_deleted(self):
        """What the same turn did besides stays done: the files that it tidied are not strewn about again."""
        self.make("a.txt", "b.pdf", "c.txt", "x.tmp", "夹/y.tmp")
        self.edit("c.txt", "改过")
        self.carry(self.moved({"files": "*.txt", "to": "文字"}))
        self.carry(self.plan("*.tmp", recursive=True))
        self.edit("b.pdf", "也改过")
        dry = self.store.rollback_turn(dry_run=True, what="deleted")
        r = self.store.rollback_turn(what="deleted")
        self.assertEqual((dry["message"], r["message"], r["latest"]), ("把 x.tmp、y.tmp 放回原处。", "x.tmp、y.tmp 放回了原处。", True))
        self.assertEqual((self.files(), self.binned()), ({"文字/a.txt": "a.txt", "文字/c.txt": "改过", "b.pdf": "也改过", "x.tmp": "x.tmp", "夹/y.tmp": "夹/y.tmp"}, {}))
        turn = self.store.get_turn(self.turn)
        self.assertEqual(([bool(d.get("undone")) for d in turn["diffs"]], bool(turn.get("rolled_back"))), ([False, False, True, False], False))
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "已经放回去了。")
        r = self.store.rollback_turn(self.turn)  # and the rest when that is asked for
        self.assertEqual((self.files(), r["ok"], turn["rolled_back"]), ({"a.txt": "a.txt", "b.pdf": "b.pdf", "c.txt": "c.txt", "x.tmp": "x.tmp", "夹/y.tmp": "夹/y.tmp"}, True, True))

    def test_nothing_but_a_deletion(self):
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "这个对话里没有能拿回来的文件。更早删的、在别处删的，在 Windows 的回收站里选中，点还原。")
        self.make("a.txt", "b.txt")
        self.carry(self.moved({"files": "a.txt", "to": "去"}))
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "这个对话里没有能拿回来的文件。更早删的、在别处删的，在 Windows 的回收站里选中，点还原。")
        turn = self.store.begin_turn("删")["id"]
        self.carry(self.plan("b.txt"), turn)
        self.store.begin_turn("别的")
        self.assertEqual((self.store.rollback_turn(what="deleted")["turn_id"], self.store.get_turn(turn)["rolled_back"]), (turn, True))
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "已经放回去了。")
        self.assertEqual(self.files(), {"去/a.txt": "a.txt", "b.txt": "b.txt"})

    def test_a_place_that_is_taken(self):
        self.make("a.txt", "b.txt")
        self.carry(self.plan("*"))
        (self.top / "a.txt").write_text("别人的新文件", "utf-8")
        r = self.store.rollback_turn(what="deleted")
        self.assertEqual((r["message"], r["stuck"]), ("b.txt 放回了原处，a.txt 没有放回（原来的位置已经有别的文件）。", {str(self.top / "a.txt"): "原来的位置已经有别的文件"}))
        self.assertEqual((self.files(), list(self.binned().values())), ({"a.txt": "别人的新文件", "b.txt": "b.txt"}, [str(self.top / "a.txt")]))
        (self.top / "a.txt").unlink()
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "a.txt 放回了原处。")
        self.assertEqual((self.files(), self.binned()), ({"a.txt": "a.txt", "b.txt": "b.txt"}, {}))

    def test_a_bin_that_was_emptied(self):
        self.make("a.txt", "b.txt", "c.txt")
        self.carry(self.plan("*"))
        name = next(n for n, was in self.binned().items() if was.endswith("a.txt"))
        for n in (name, "$I" + name[2:]):
            (self.bin / n).unlink()
        r = self.back()
        self.assertEqual((r["message"], r["thrown_out"]), ("b.txt、c.txt 放回了原处，a.txt 已经不在回收站里了，拿不回来。", [str(self.top / "a.txt")]))
        self.make("d.txt")
        turn = self.store.begin_turn("删")["id"]
        self.carry(self.plan("d.txt"), turn)
        shutil.rmtree(self.bin)
        r = self.store.rollback_turn(what="deleted")
        self.assertEqual((r["ok"], r["message"]), (False, "d.txt 已经不在回收站里了，拿不回来。"))

    def test_taken_out_by_windows(self):
        """Its own 还原 brings a file back to its place."""
        self.make("a.txt", "b.txt")
        self.carry(self.plan("*"))
        name = next(n for n, was in self.binned().items() if was.endswith("a.txt"))
        os.rename(self.bin / name, self.top / "a.txt")
        r = self.back()
        self.assertEqual((r["message"], r["stuck"], self.files()), ("b.txt 放回了原处。", {}, {"a.txt": "a.txt", "b.txt": "b.txt"}))

    def test_thrown_out_and_another_one_in_its_place(self):
        self.make("a.txt", "b.txt")
        self.carry(self.plan("*"))
        shutil.rmtree(self.bin)
        (self.top / "a.txt").write_text("别人的", "utf-8")
        r = self.back()
        self.assertEqual((r["ok"], r["message"]), (False, "b.txt 已经不在回收站里了，拿不回来，a.txt 已经不在回收站里了，原来的位置有同名的文件。"))
        self.assertEqual(self.files(), {"a.txt": "别人的"})

    def test_what_is_not_in_the_bin_any_more_is_in_nobodys_way(self):
        """The turn that had moved it goes back all the same; and one whose file Windows has restored."""
        self.make("a.jpg", "装.exe", "改.txt")
        self.carry(self.moved({"files": "*.jpg", "to": "图片夹"}, {"files": "*.exe", "to": "安装包"}))
        self.edit("改.txt", "改过")
        self.carry(self.plan("安装包/;改.txt"), self.store.begin_turn("删")["id"])
        self.assertEqual(self.store.rollback_turn(self.turn)["message"], "这些文件后来删掉了，先把删掉的拿回来。")
        for n, was in self.binned().items():
            if was.endswith("改.txt"):
                os.rename(self.bin / n, self.top / "改.txt")
            else:
                shutil.rmtree(self.bin / n)
            (self.bin / f"$I{n[2:]}").unlink()
        r = self.store.rollback_turn(self.turn)
        self.assertEqual((r["ok"], self.files()), (True, {"a.jpg": "a.jpg", "改.txt": "改.txt"}), r["message"])
        self.assertIn("装.exe 找不到了，不动。", r["message"])

    def test_a_new_folder_has_its_name(self):
        """输出 was deleted, or put aside, and made again: what was written there goes, and the old one is there as it was."""
        for what in (lambda: self.plan("输出/"), lambda: self.moved({"files": "输出/", "to": "旧的"})):
            self.make("输出/旧报告.md", "输出/图/旧.png", "a.txt")
            before, turn = self.tree(), self.store.begin_turn("重做")["id"]
            self.carry(what(), turn)
            (self.top / "输出" / "表" / "深").mkdir(parents=True)
            self.edit("输出/报告.md", "新的", turn)
            self.edit("输出/表/深/1.csv", "新的", turn)
            r = self.back(turn)
            self.assertEqual((r["stuck"], self.tree(), self.binned()), ({}, before, {}))

    def test_a_folder_of_somebody_else_has_its_name(self):
        """With a file in it, or a link to another folder: that stays."""
        self.make("输出/旧.md", "别处/x.txt")
        before = self.tree()
        self.carry(self.plan("输出/"))
        (self.top / "输出" / "空").mkdir(parents=True)
        (self.top / "输出" / "空" / "别人的.txt").write_text("别人的", "utf-8")
        self.assertEqual(self.back()["message"], "输出 没有放回（原来的位置已经有别的文件）。")
        self.assertEqual(self.files(), {"输出/空/别人的.txt": "别人的", "别处/x.txt": "别处/x.txt"})
        shutil.rmtree(self.top / "输出")
        _winapi.CreateJunction(str(self.top / "别处"), str(self.top / "输出"))
        self.assertEqual(self.back()["message"], "输出 没有放回（原来的位置已经有别的文件）。")
        os.rmdir(self.top / "输出")
        (self.top / "输出" / "空").mkdir(parents=True)
        self.assertEqual((self.back()["message"], self.tree()), ("输出 放回了原处。", before))

    def test_a_file_has_the_name_of_its_folder(self):
        self.make("数据/a.csv")
        self.carry(self.plan("数据/a.csv"))
        (self.top / "数据").rmdir()
        (self.top / "数据").write_text("别人的", "utf-8")
        r = self.back()
        self.assertEqual((r["message"], r["thrown_out"], len(self.binned())), ("a.csv 没有放回（原来的位置已经有别的文件）。", [], 1))
        (self.top / "数据").unlink()
        self.assertEqual((self.back()["message"], self.files()), ("a.csv 放回了原处。", {"数据/a.csv": "数据/a.csv"}))

    def test_words_to_keep_with_spaces_between(self):
        """A name may have a space in it, or marks around it. When there is none like the whole of it, it is several, and without the marks."""
        self.make("a.txt", "合同.docx", "发票.pdf", "工资 表.xlsx", "“重要”.txt", "旧/三月 合同/x.txt")
        for skip, stays, unmet in (("合同.docx 发票.pdf", ["发票.pdf", "合同.docx"], []), ("工资 表.xlsx", ["工资 表.xlsx"], []), ("工资 表", ["工资 表.xlsx"], []),
                                   ("合同 没有的 发票", ["发票.pdf", "合同.docx"], ["没有的"]), ("都 没有", [], ["都", "没有"]),
                                   ("“合同.docx”", ["合同.docx"], []), ('[["合同.docx", "发票.pdf"]]', ["发票.pdf", "合同.docx"], []), ("“重要”.txt", ["“重要”.txt"], []), ("“”", [], [])):
            m = self.plan("*;*/", skip=skip)
            self.assertEqual((sorted(m.left.get("说了不动的", [])), sorted(m.unmet)), (sorted(stays), sorted(unmet)), skip)
        self.assertEqual(self.plan("*/", skip="三月 合同").left["里面有说了不动的"], ["旧"])

    def test_a_name_that_windows_keeps_for_itself(self):
        """nul, that some program has made: neither it nor NUL is touched, and it goes along with its folder."""
        self.make("a.txt", "夹/b.txt")
        for p in (self.top / "nul", self.top / "夹" / "nul"):
            with open("\\\\?\\" + str(p), "w") as f:
                f.write("x")
        m = self.plan("*;*/")
        self.assertEqual((self.names(m), m.left), ("a.txt 夹/", {"不能动的": ["nul"]}))
        self.carry(m)
        self.assertEqual((m.failed, self.back()["message"]), ({}, "a.txt、夹 放回了原处。"))
        for act in (lambda: self.plan("nul"), lambda: self.plan("夹/nul"), lambda: moves.sound(f"{self.top}\\nul")):
            with self.assertRaisesRegex(ValueError, "这个名字 Windows 留着自己用，动不了"):
                act()
        os.unlink("\\\\?\\" + str(self.top / "nul"))
        os.unlink("\\\\?\\" + str(self.top / "夹" / "nul"))

    def test_a_folder_that_is_gone_is_there_again(self):
        self.make("一/二/a.txt", "一/b.txt")
        self.carry(self.plan("a.txt", path=self.top / "一" / "二"))
        shutil.rmtree(self.top / "一")
        self.assertEqual((self.back()["message"], self.files()), ("a.txt 放回了原处。", {"一/二/a.txt": "一/二/a.txt"}))

    def test_its_folder_is_somewhere_else_by_now(self):
        self.make("夹/深/a.txt", "夹/b.txt", "c.txt")
        before = self.tree()
        self.carry(self.plan("夹/深/a.txt;c.txt"))
        self.carry(self.moved({"files": "夹/", "to": "归档"}))
        second = self.store.begin_turn("又移")["id"]
        self.carry(self.moved({"files": "归档/", "to": "去"}), second)
        dry, r = self.store.rollback_turn(dry_run=True, what="deleted"), self.store.rollback_turn(what="deleted")
        self.assertEqual((r["message"], dry["moved"]), ("c.txt、a.txt 放回了原处。", r["moved"]))
        self.assertEqual(self.files(), {"去/归档/夹/深/a.txt": "夹/深/a.txt", "去/归档/夹/b.txt": "夹/b.txt", "c.txt": "c.txt"})
        self.back(second)
        self.back(self.turn)
        self.assertEqual((self.tree(), self.binned()), (before, {}))

    def test_its_folder_was_moved_and_is_back(self):
        """Somebody has undone the later move: a new 归档/资料 with nothing but this file in it helps nobody."""
        self.make("资料/a.txt", "资料/b.txt")
        before = self.tree()
        self.carry(self.plan("资料/a.txt"))
        self.carry(self.moved({"files": "资料/", "to": "归档"}), self.store.begin_turn("移")["id"])
        os.rename(self.top / "归档" / "资料", self.top / "资料")
        r = self.store.rollback_turn(what="deleted")
        self.assertEqual((r["message"], self.tree()), ("a.txt 放回了原处。", {**before, "归档": None}))

    def test_its_folder_was_deleted_later(self):
        self.make("夹/a.txt", "夹/b.txt")
        before = self.tree()
        self.carry(self.plan("夹/a.txt"))
        second = self.store.begin_turn("又删")["id"]
        self.carry(self.plan("夹/"), second)
        r = self.store.rollback_turn(self.turn)
        self.assertEqual((r["ok"], r["message"], self.tree()), (False, "a.txt 没有放回（它的文件夹也在回收站里，要先拿回来）。", {}))
        self.back(second)
        self.back(self.turn)
        self.assertEqual((self.tree(), self.binned()), (before, {}))

    def test_what_is_left_of_it_goes_to_the_old_place(self):
        """One that could not go back is still to go where it was, and not to where its folder was meanwhile."""
        self.make("夹/a.txt", "夹/b.txt")
        before = self.tree()
        self.carry(self.plan("夹/a.txt"))
        second = self.store.begin_turn("移")["id"]
        self.carry(self.moved({"files": "夹/", "to": "归档"}), second)
        (self.top / "归档" / "夹" / "a.txt").write_text("别人的", "utf-8")
        r = self.store.rollback_turn(what="deleted")
        self.assertEqual((r["ok"], r["message"]), (False, "a.txt 没有放回（原来的位置已经有别的文件）。"))
        (self.top / "归档" / "夹" / "a.txt").unlink()
        self.back(second)
        self.back(self.turn)
        self.assertEqual((self.tree(), self.binned()), (before, {}))

    def test_a_change_of_a_file_that_was_deleted_since(self):
        self.make("a.txt", "夹/b.txt", "c.txt")
        for n in ("a.txt", "夹/b.txt", "c.txt"):
            self.edit(n, "改过")
        second = self.store.begin_turn("删")["id"]
        self.carry(self.plan("a.txt;夹/"), second)
        r = self.store.rollback_turn(self.turn)
        self.assertEqual((r["message"], self.files()), ("恢复了 c.txt，a.txt、b.txt 在回收站里，要先拿回来。", {"c.txt": "c.txt"}))
        self.assertEqual(sorted(p.read_text("utf-8") for p in self.bin.rglob("*.txt") if not p.name.startswith("$I")), ["改过", "改过"])
        self.assertTrue(self.store.rollback_turn(what="deleted")["ok"])
        self.assertEqual(self.files(), {"a.txt": "改过", "夹/b.txt": "改过", "c.txt": "c.txt"})
        self.assertTrue(self.store.rollback_turn(self.turn)["ok"])
        self.assertEqual(self.files(), {"a.txt": "a.txt", "夹/b.txt": "夹/b.txt", "c.txt": "c.txt"})

    def test_all_of_a_conversation_at_once(self):
        self.make("a.txt", "夹/b.txt", "c.txt")
        before = self.tree()
        self.edit("a.txt", "改过")
        second = self.store.begin_turn("删")["id"]
        self.carry(self.moved({"files": "夹/", "to": "归档"}), second)
        self.edit("归档/夹/b.txt", "也改过", second)
        self.carry(self.plan("a.txt;归档/"), second)
        self.edit("a.txt", "同名的新文件", second)
        self.assertEqual(self.files(), {"a.txt": "同名的新文件", "c.txt": "c.txt"})
        r = self.back(self.turn, second)
        self.assertEqual((self.tree(), self.binned(), r["stuck"]), (before, {}, {}))

    def test_moved_first_and_then_deleted(self):
        self.make("a.txt", "夹/b.txt")
        self.carry(self.moved({"files": "a.txt", "to": "归档"}))
        second = self.store.begin_turn("删")["id"]
        self.carry(self.plan("归档/"), second)
        self.assertEqual(self.store.rollback_turn(self.turn)["message"], "这些文件后来删掉了，先把删掉的拿回来。")
        self.store.rollback_turn(what="deleted")
        self.assertTrue(self.store.rollback_turn(self.turn)["ok"])
        self.assertEqual(self.files(), {"a.txt": "a.txt", "夹/b.txt": "夹/b.txt"})


class AnythingTests(Case):
    """Files deleted, moved and changed by chance, turn after turn. Taken back in one go, or first the deletions and then the rest."""

    def once(self, seed: int) -> int:
        r = random.Random(seed)
        folders = ["", "", "一/", "一/二/", "图片/", "三/"]
        names = [f"{r.choice(folders)}{r.choice(['a', 'b', '报告', 'x (2)', '1', '2'])}{r.choice(['.txt', '.jpg', '.pdf', '', '.tmp'])}" for _ in range(r.randint(2, 14))]
        self.make(*dict.fromkeys(n for n in names if not any(o.lower().startswith(n.lower() + "/") for o in names + folders)), *r.sample(["空/", "一/空/"], r.randint(0, 2)))
        before, turns, deleted = self.tree(), [], 0
        for _ in range(r.randint(1, 4)):
            turns.append(self.store.begin_turn("做")["id"])
            for _ in range(r.randint(1, 3)):
                have, act = self.tree(), r.random()
                if act < 0.5:
                    files, skip = r.choice(["*", "*.txt", "一/", "*/", "图片/;a.txt", "*.{jpg,tmp}", "一/*", "**/*.pdf", "x (2).txt"]), r.choice(["", "", "a*", "二/", "一/二/", "b.txt"])
                    try:
                        m = self.plan(files, skip=skip, recursive=r.random() < 0.4)
                    except ValueError as e:
                        self.assertRegex(str(e), "是一类文件")
                        continue
                    if not m.items:
                        continue
                    self.carry(m, turns[-1])
                    self.assertEqual(m.failed, {}, seed)
                    deleted += 1
                    gone = [os.path.relpath(i.src, self.top).replace("\\", "/") for i in m.items]
                    self.assertEqual(self.tree(), {n: v for n, v in have.items() if not any(f"{n}/".startswith(f"{g}/") for g in gone)}, seed)
                elif act < 0.75:
                    try:
                        m = self.moved({"files": r.choice(["*", "*.txt", "一/", "*/"]), "to": r.choice(["归档", "一", "三"])}, recursive=r.random() < 0.3)
                    except ValueError as e:
                        self.assertRegex(str(e), "分两次做")
                        continue
                    if m.items:
                        self.carry(m, turns[-1])
                        self.assertEqual(m.failed, {}, seed)
                else:
                    name = r.choice([n for n, v in have.items() if v is not None] + ["新.txt", "a.txt", "一/a.txt", "三/新.txt"])
                    if not (self.top / name).is_dir():
                        (self.top / name).parent.mkdir(exist_ok=True)
                        self.edit(name, None if have.get(name) is not None and r.random() < 0.3 else f"改{r.random()}", turns[-1])
        self.binned()
        if r.random() < 0.5:
            self.back(*turns)
        else:
            for t in reversed(turns):
                now = self.tree()
                if any(d.get("deleted") for d in self.store.get_turn(t).get("diffs") or []):
                    got = self.store.rollback([t], what="deleted")
                    self.assertTrue(all(v == self.tree()[n] for n, v in now.items()), seed)  # what is there is left alone
                    if got["stuck"]:  # a name was used again since: the whole turn has to go back
                        self.assertEqual(set(got["stuck"].values()), {"原来的位置已经有别的文件"}, seed)
                self.store.rollback([t])
        self.assertEqual(({n: v for n, v in self.tree().items() if n in before or v is not None}, self.binned()), (before, {}), seed)  # a folder made for a new file stays
        return deleted

    def test_whatever_is_done(self):
        did, home = 0, self.top.parent
        for seed in range(FROM, FROM + 100):
            self.top = home / str(seed) / "下载"
            self.top.mkdir(parents=True)
            with mock.patch.object(moves, "_keeps_numbers", return_value=seed % 3 > 0):
                did += self.once(seed) > 0
        self.assertGreater(did, 60)


def hide(p: Path) -> None:
    ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x22)


if __name__ == "__main__":
    unittest.main()
