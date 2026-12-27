"""A table that you save in Excel or WPS while a command runs: what you have saved is not the command's, and 改回文件 does not quietly take it away.
Excel is made up here: a lock on the file, a small file beside it, and a save that goes through another name, as Excel does it."""
from __future__ import annotations

import ctypes
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import moves, native_api, native_files, session_store, switchboard, watch

from . import test_changed as cells, test_conversations as talk, test_engine_native as engine

book, with_, FEES = cells.book, cells.with_, cells.FEES
OLD, RENT, WATER, BOTH = (book(with_(FEES, **some)) for some in ({}, {"B2": 1500}, {"B3": 88}, {"B2": 1500, "B3": 88}))
SCRIPT = """import shutil, time
from pathlib import Path
def ready(): Path('ready').touch()
def wait():
    until = time.time() + 20
    while not Path('go').exists() and time.time() < until: time.sleep(.01)
def write(name): shutil.copyfile(name + '.bin', '费用.xlsx')
"""
NOT_ITS, TOO, NOT_SURE = "费用.xlsx 被别的程序或别的对话改过，不是这条命令改的", "用户自己也存过 费用.xlsx，上面只写了命令改的", "上面的改动里可能有用户自己存的，分不清是谁改的"


class Excel:
    """It has a file open: others may read it and cannot write to it."""

    def __init__(self, path: Path, small: str = "~$费用.xlsx"):
        self.path, self.small, self.k = path, path.with_name(small) if small else None, ctypes.WinDLL("kernel32")
        self.k.CreateFileW.restype, self.k.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        self._hold()
        if self.small:
            self.small.write_bytes(b"me")

    def _hold(self) -> None:
        self.h = self.k.CreateFileW(str(self.path), 0xC0000000, 1, None, 3, 0, None)
        assert self.h != ctypes.c_void_p(-1).value, "somebody else has it"

    def save(self, data: bytes) -> None:
        new = self.path.with_name("5D3F9A00")
        new.write_bytes(data)
        self.k.CloseHandle(self.h)
        os.replace(new, self.path)
        self._hold()

    def close(self) -> None:
        self.k.CloseHandle(self.h)
        if self.small:
            self.small.unlink()


@unittest.skipUnless(os.name == "nt", "Windows")
class CommandTests(engine.Case):
    maxDiff = None
    made = cells.ToolTests.made

    def setUp(self):
        super().setUp()
        self.fees = self.made("费用.xlsx", OLD)
        for name, data in (("old", OLD), ("rent", RENT), ("both", BOTH)):
            self.made(f"{name}.bin", data)

    def run_script(self, text: str, you=None) -> str:
        """you: what you do when the script is ready; it waits for you, if it says so."""
        self.made("fix.py", (SCRIPT + text).encode())

        def meanwhile():
            until = time.time() + 20
            while not (self.tmp / "ready").exists() and time.time() < until:
                time.sleep(0.005)
            try:
                you()
            finally:
                (self.tmp / "go").touch()
        t = threading.Thread(target=meanwhile if you else str, daemon=True)
        t.start()
        self.turn("跑一下", engine.tools(engine.call("run_shell", command=f'& "{sys.executable}" fix.py')), engine.says("好了"))
        self.assertTrue(self.result()["ok"], self.result())
        t.join(20)
        return self.result()["output"]

    def diffs(self) -> list[dict]:
        return [d for d in self.store.turns[-1]["diffs"] if d["path"].endswith("费用.xlsx")]

    def not_its(self, out: str, now: bytes) -> None:
        self.assertIn(NOT_ITS, out)
        self.assertEqual(self.diffs(), [])
        self.assertFalse(self.store.rollback_turn()["ok"])
        self.assertEqual(self.fees.read_bytes(), now)

    def not_sure(self, out: str, now: bytes) -> None:
        self.assertIn(NOT_SURE, out)
        self.assertEqual([d["yours"] for d in self.diffs()], ["perhaps"])
        r = self.store.rollback_turn()
        self.assertEqual((r["ok"], r["message"], r["yours"], self.fees.read_bytes()), (False, "费用.xlsx 分不清是谁改的，不动。", {str(self.fees): False}, now))
        r = self.store.rollback_turn(yours=True)
        self.assertEqual((r["ok"], r["message"], self.fees.read_bytes()), (True, "恢复了 费用.xlsx。", OLD))

    def test_saved_and_closed_at_once(self):
        """You close it, and it asks whether to save: the most common way."""
        excel = Excel(self.fees)
        self.not_its(self.run_script("ready()\nwait()\nPath('结果.txt').write_text('1')\nprint('费用.xlsx')", lambda: (excel.save(WATER), excel.close())), WATER)

    def test_saved_first_and_closed_later(self):
        excel = Excel(self.fees)
        self.not_its(self.run_script("ready()\nwait()\nprint('费用.xlsx')", lambda: (excel.save(RENT), time.sleep(0.3), excel.save(WATER), time.sleep(0.3), excel.close())), WATER)

    def test_opened_saved_and_closed_in_between(self):
        def you():
            excel = Excel(self.fees)
            time.sleep(0.3)
            excel.save(WATER)
            excel.close()
        self.not_its(self.run_script("ready()\nwait()\nprint('费用.xlsx')", you), WATER)

    def test_still_open_at_the_end(self):
        excel = Excel(self.fees)
        self.addCleanup(excel.close)
        out = self.run_script("ready()\nwait()\nprint('费用.xlsx')", lambda: excel.save(WATER))
        self.assertIn(NOT_ITS, out)
        self.assertEqual(self.diffs(), [])

    def test_you_first_and_then_the_script(self):
        """Only what the script did is told, and it goes back to what you had saved."""
        excel = Excel(self.fees)
        out = self.run_script("ready()\nwait()\nwrite('both')", lambda: (excel.save(WATER), excel.close(), time.sleep(watch.AFTER + 0.3)))
        self.assertIn("费用.xlsx：动了 1 格：\n- B2（房租，金额）：1200 → 1500", out)
        self.assertIn(TOO, out)
        self.assertNotIn("yours", self.diffs()[0])
        r = self.store.rollback_turn()
        self.assertEqual((r["ok"], r["message"], self.fees.read_bytes()), (True, "恢复了 费用.xlsx。", WATER))

    def test_the_script_writes_over_what_you_have_saved(self):
        """It had read the table before: with what it writes your 88 is gone. It is told, and comes back."""
        excel = Excel(self.fees)
        out = self.run_script("ready()\nwait()\nwrite('old')", lambda: (excel.save(WATER), excel.close(), time.sleep(watch.AFTER + 0.3)))
        self.assertIn("费用.xlsx：动了 1 格：\n- B3（水费，金额）：88 → 80", out)
        self.assertEqual((self.store.rollback_turn()["message"], self.fees.read_bytes()), ("恢复了 费用.xlsx。", WATER))

    def test_saved_while_it_is_being_read(self):
        """In the moment before the command starts."""
        excel, real = Excel(self.fees), native_files.held_now

        def held(*a):
            some = real(*a)
            excel.save(WATER)
            return some
        with mock.patch.object(native_files, "held_now", held):
            self.not_sure(self.run_script("ready()\nwait()\nwrite('both')", lambda: (excel.close(), time.sleep(watch.AFTER + 0.3))), BOTH)

    def test_the_script_first_and_then_you(self):
        def you():
            excel = Excel(self.fees)
            time.sleep(0.3)
            excel.save(BOTH)
            excel.close()
        out = self.run_script("write('rent')\nready()\nwait()", you)
        self.assertIn("费用.xlsx：动了 1 格：\n- B2（房租，金额）：1200 → 1500", out)
        self.assertIn(TOO, out)
        self.assertEqual(self.diffs()[0]["yours"], "after")
        r = self.store.rollback_turn()
        self.assertEqual((r["ok"], r["message"], self.fees.read_bytes()), (False, "费用.xlsx 后来又被改过，不动。", BOTH))

    def test_one_right_after_the_other(self):
        excel = Excel(self.fees)
        self.not_sure(self.run_script("ready()\nwait()\nwrite('both')", lambda: (excel.save(WATER), excel.close())), BOTH)

    def test_first_the_script_then_you_and_the_script_again(self):
        def you():
            excel = Excel(self.fees)
            time.sleep(0.3)
            excel.save(WATER)
            excel.close()
            time.sleep(watch.AFTER + 0.3)
        self.not_sure(self.run_script("write('rent')\nready()\nwait()\nwrite('both')", you), BOTH)

    def test_not_all_of_it_was_seen(self):
        """Too much at once, or a drive that does not tell: then it is known only whether it was open before and after."""
        for how in (mock.patch.object(watch._Drive, "take", side_effect=OSError("too much at once")), mock.patch.object(watch, "_Drive", side_effect=OSError("not here"))):
            with how:
                self.fees.write_bytes(OLD)
                excel = Excel(self.fees)
                self.not_sure(self.run_script("ready()\nwait()\nprint('费用.xlsx')", lambda: (excel.save(WATER), excel.close())), WATER)
                for name in ("ready", "go"):
                    (self.tmp / name).unlink()
                out = self.run_script("write('rent')")  # nobody had it open: as it always was
                self.assertEqual((self.diffs()[0].get("yours"), "用户自己" in out), (None, False))

    def test_not_all_and_open_at_the_end(self):
        excel = []
        with mock.patch.object(watch, "_Drive", side_effect=OSError("not here")):
            out = self.run_script("write('both')\nready()\nwait()", lambda: excel.append(Excel(self.fees)))
        self.assertIn(NOT_SURE, out)
        excel[0].close()
        self.assertEqual([d["yours"] for d in self.diffs()], ["perhaps"])

    def test_opened_and_closed_and_nothing_saved(self):
        def you():
            excel = Excel(self.fees)
            time.sleep(0.3)
            excel.close()
            time.sleep(watch.AFTER + 0.3)
        out = self.run_script("ready()\nwait()\nwrite('rent')", you)
        self.assertEqual(("用户自己" in out, "yours" in self.diffs()[0]), (False, False))
        self.store.rollback_turn()
        self.assertEqual(self.fees.read_bytes(), OLD)

    def test_a_small_file_that_was_left_behind(self):
        """Excel has crashed some day: nobody has the table open."""
        self.made("~$费用.xlsx", b"me")
        out = self.run_script("write('rent')")
        self.assertEqual(("用户自己" in out, "yours" in self.diffs()[0]), (False, False))

    def test_word_calls_it_otherwise(self):
        """~$用.xlsx, as Word does it with a longer name."""
        def you():
            excel = Excel(self.fees, "~$用.xlsx")
            time.sleep(0.3)
            excel.save(WATER)
            excel.close()
        self.not_its(self.run_script("ready()\nwait()\nprint('费用.xlsx')", you), WATER)

    def test_a_command_that_works_through_excel(self):
        """It saves what the command wants: that is the command's."""
        with mock.patch.object(native_files, "drives_office", lambda *a: True):
            excel = Excel(self.fees)
            out = self.run_script("ready()\nwait()\nprint('费用.xlsx')", lambda: (excel.save(RENT), excel.close()))
        self.assertIn("B2（房租，金额）：1200 → 1500", out)
        self.assertNotIn("yours", self.diffs()[0])

    def test_a_folder_that_is_cleared_away_and_made_anew(self):
        """Somebody watches, and it goes all the same."""
        self.made("出/费用.xlsx", OLD)
        self.run_script("shutil.rmtree('出')\nPath('出').mkdir()\nshutil.copyfile('rent.bin', '出/费用.xlsx')")
        self.assertEqual([d["path"] for d in self.diffs()], [str(self.tmp / "出" / "费用.xlsx")])
        self.store.rollback_turn()
        self.assertEqual((self.tmp / "出" / "费用.xlsx").read_bytes(), OLD)

    def test_a_table_without_a_small_file(self):
        """Excel puts none beside a .csv: Windows is asked who has it open."""
        f, has = self.made("费用.csv", b"a,1\n"), []
        excel = Excel(f, "")
        self.assertEqual(watch.used_by(f), {os.path.basename(sys._base_executable if sys.platform == "win32" else sys.executable).lower()})
        with mock.patch.object(watch, "_office", lambda p: not has):
            out = self.run_script("ready()\nwait()\nprint('费用.csv')", lambda: (excel.save(b"a,2\n"), time.sleep(0.3), excel.close(), has.append(1)))
        self.assertIn("费用.csv 被别的程序或别的对话改过，不是这条命令改的", out)
        self.assertEqual(self.store.turns[-1]["diffs"], [])
        self.assertEqual(watch.used_by(f), set())
        self.assertEqual(watch.used_by(self.tmp / "没有.csv"), set())


@unittest.skipUnless(os.name == "nt", "Windows")
class WatchTests(unittest.TestCase):
    """Without a command: what is seen from one look to the next."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.f = Path(t.name) / "费用.xlsx"

    def watch(self, name: str = "费用.xlsx", data: bytes = OLD) -> watch.Watch:
        self.f = self.f.with_name(name)
        self.f.write_bytes(data)
        w = watch.Watch([(self.f, data)], time.time() + 1)
        self.addCleanup(w.__exit__)
        self.file = next(iter(w.files.values()))
        return w

    def later(self, w: watch.Watch, seconds: float = 0.15) -> None:
        time.sleep(seconds)
        w.look()

    def test_seen_in_part_and_then_no_more(self):
        """It was open only in between; what was seen is enough to know that it is not sure."""
        w = self.watch()
        excel = Excel(self.f)
        self.later(w)
        excel.save(WATER)
        self.later(w)
        self.assertEqual(self.file.steps, [[watch.YOURS, WATER]])
        with mock.patch.object(watch._Drive, "take", side_effect=OSError("too much at once")):
            self.later(w)
        excel.close()
        self.assertEqual(w.whose(self.f), (watch.PERHAPS, OLD, WATER, WATER))

    def test_all_of_it_between_two_looks(self):
        w = self.watch()
        excel = Excel(self.f)
        excel.save(WATER)
        self.later(w)
        self.assertEqual(self.file.steps, [[watch.YOURS, WATER]])
        excel.close()
        w = self.watch()
        excel = Excel(self.f)
        excel.save(WATER)
        excel.close()
        self.assertEqual(w.whose(self.f), (watch.PERHAPS, OLD, WATER, WATER))

    def test_first_the_command_and_then_you_between_two_looks(self):
        """What the command had made of it was not seen."""
        w = self.watch()
        self.f.write_bytes(RENT)
        excel = Excel(self.f)
        excel.save(BOTH)
        self.later(w)
        excel.close()
        self.assertEqual(w.whose(self.f), (watch.PERHAPS, OLD, BOTH, BOTH))

    def test_a_small_file_and_nobody_who_has_it_open(self):
        """That of another file with a like name, or one that somebody has copied here: the change is not yours."""
        w = self.watch()
        self.f.with_name("~$费用.xlsx").write_bytes(b"me")
        self.later(w)
        self.f.write_bytes(RENT)
        self.assertEqual(w.whose(self.f), (watch.ITS, OLD, RENT, RENT))
        w = self.watch()  # it lay there before
        self.f.write_bytes(RENT)
        self.assertEqual(w.whose(self.f), (watch.ITS, OLD, RENT, RENT))
        w = self.watch()  # and now it is opened after all: it was there a moment before the file was taken
        excel = Excel(self.f)
        self.later(w)
        excel.save(WATER)
        excel.close()
        self.assertEqual(w.whose(self.f), (watch.YOURS, OLD, WATER, WATER))

    def test_a_program_that_lets_others_write(self):
        """It has the table open, or only the small file, and does not keep the command from writing: it may be either of them."""
        for name in ("费用.xlsx", ".~费用.xlsx"):
            with self.subTest(name), mock.patch.object(watch, "used_by", lambda p: {"et.exe"} if p.name == name else {"python.exe"}):
                self.f.with_name(".~费用.xlsx").write_bytes(b"me")
                w = self.watch()
                self.f.write_bytes(RENT)
                self.assertEqual(w.whose(self.f), (watch.PERHAPS, OLD, RENT, RENT))
                with mock.patch.object(watch, "_Drive", side_effect=OSError("not here")):
                    w = self.watch()
                self.f.write_bytes(RENT)
                self.assertEqual(w.whose(self.f), (watch.PERHAPS, OLD, RENT, RENT))

    def test_a_program_that_puts_no_small_file(self):
        self.f.write_bytes(OLD)
        excel = Excel(self.f, "")
        with mock.patch.object(watch, "OFFICE", {"python.exe"}):  # (that is who has it open here)
            with mock.patch.object(Path, "write_bytes"):
                w = self.watch()
            excel.save(WATER)
            self.later(w)
            excel.close()
            self.later(w)
            self.assertEqual(w.whose(self.f), (watch.YOURS, OLD, WATER, WATER))

    def test_opened_right_after_the_command_wrote_it(self):
        with mock.patch.object(watch, "OFFICE", {"python.exe"}), mock.patch.object(watch, "EVERY", 0):
            w = self.watch("费用.csv", b"a,1")
            self.f.write_bytes(b"a,2")
            excel = Excel(self.f, "")
            self.later(w)
            self.assertEqual((self.file.steps, self.file.taken), ([[watch.ITS, b"a,2"]], True))
            excel.save(b"a,3")
            self.later(w)
            excel.close()
            self.assertEqual(w.whose(self.f), (watch.ITS, b"a,1", b"a,2", b"a,3"))

    def test_let_go_of_as_it_is_asked(self):
        """No small file tells of it; saved and closed since the last look, and this time it is asked first who has the table."""
        self.f.with_name("费用.csv").write_bytes(b"a,1")
        excel = Excel(self.f.with_name("费用.csv"), "")
        with mock.patch.object(watch, "OFFICE", {"python.exe"}), mock.patch.object(watch, "EVERY", 0):
            with mock.patch.object(Path, "write_bytes"):
                w = self.watch("费用.csv", b"a,1")
            self.assertTrue(self.file.taken)
            excel.save(b"a,2")
            excel.close()
            self.later(w)
            self.assertFalse(self.file.taken)
            self.assertEqual(w.whose(self.f), (watch.PERHAPS, b"a,1", b"a,2", b"a,2"))

    def test_locked(self):
        self.f.write_bytes(OLD)
        self.assertFalse(watch._locked(self.f))
        excel = Excel(self.f, "")
        self.assertTrue(watch._locked(self.f))
        excel.close()
        self.f.chmod(stat.S_IREAD)
        self.addCleanup(self.f.chmod, stat.S_IWRITE)
        self.assertFalse(watch._locked(self.f))  # read-only: nobody has it, so nobody is looked for
        self.assertFalse(watch._locked(self.f.with_name("nothing.xlsx")))

    def test_the_small_file_comes_first(self):
        """And the file is taken a moment later."""
        w = self.watch()
        small = self.f.with_name("~$费用.xlsx")
        small.write_bytes(b"me")
        self.later(w, 0.05)
        self.assertEqual((self.file.small, self.file.taken), (True, False))
        excel = Excel(self.f, "")
        self.later(w, 0.4)
        self.assertTrue(self.file.taken)
        excel.close()
        small.unlink()
        self.later(w)
        self.assertEqual((self.file.small, self.file.taken), (False, False))

    def test_a_table_that_another_program_holds(self):
        """It is not Excel that has this .csv: whoever changes it, it is not you."""
        self.f.with_name("费用.csv").write_bytes(b"a,1")
        excel = Excel(self.f.with_name("费用.csv"), "")
        with mock.patch.object(Path, "write_bytes"):
            w = self.watch("费用.csv", b"a,1")
        self.assertFalse(self.file.taken)
        excel.save(b"a,2")
        excel.close()
        self.later(w)
        self.assertEqual(w.whose(self.f), (watch.ITS, b"a,1", b"a,2", b"a,2"))

    def test_excel_is_found_with_a_table_of_its_own_accord(self):
        """Nothing tells that a .csv was opened: it is asked now and then, and what it held is read."""
        w, open_ = self.watch("费用.csv", b"a,1"), []
        with mock.patch.object(watch, "_office", lambda p: bool(open_)), mock.patch.object(watch, "EVERY", 0.1):
            self.f.write_bytes(b"a,2")
            self.later(w)
            open_.append(1)
            self.later(w)
            self.assertTrue(self.file.taken)
            self.assertEqual(self.file.steps, [[watch.ITS, b"a,2"]])
            self.f.write_bytes(b"a,3")
            self.later(w)
            open_.clear()
            self.assertEqual(w.whose(self.f), (watch.ITS, b"a,1", b"a,2", b"a,3"))
        w = self.watch("费用.csv", b"a,1")
        with mock.patch.object(watch, "_office", lambda p: bool(open_)), mock.patch.object(watch, "EVERY", 99):
            open_.append(1)
            time.sleep(0.35)
            self.f.write_bytes(b"a,2")
            self.assertEqual(w.whose(self.f), (watch.PERHAPS, b"a,1", b"a,2", b"a,2"))  # asked as it was written: open by now, but was it then?
            with mock.patch.object(watch, "_Drive", side_effect=OSError("not here")):
                open_.clear()
                w = self.watch("费用.csv", b"a,1")
                open_.append(1)
                self.f.write_bytes(b"a,2")
                self.assertEqual(w.whose(self.f), (watch.PERHAPS, b"a,1", b"a,2", b"a,2"))


class PutBackTests(unittest.TestCase):
    """What somebody has written between two changes of one file."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.store = session_store.SessionStore("s", path=self.tmp / "s.json")
        self.store.begin_turn("改")

    def change(self, name: str, after: str, **more) -> Path:
        """It is changed, from what is there now."""
        f = self.tmp / name
        before = f.read_bytes() if f.exists() else None
        f.write_bytes(after.encode())
        self.store.record_file_diff(self.store.turns[-1]["id"], str(f), before, after.encode(), **more)
        return f

    def test_saved_in_between(self):
        f = self.tmp / "a.txt"
        f.write_text("原来")
        self.change("a.txt", "一")
        f.write_bytes("你存的".encode())
        self.change("a.txt", "二")
        r = self.store.rollback_turn()
        self.assertEqual((r["ok"], r["yours"], r["message"], f.read_text("utf-8")), (False, {str(f): False}, "a.txt 分不清是谁改的，不动。", "二"))
        self.assertFalse(self.store.turns[-1].get("rolled_back"))
        self.assertTrue(self.store.rollback_turn(dry_run=True, yours=True)["ok"])
        r = self.store.rollback_turn(yours=True)
        self.assertEqual((r["ok"], r["yours"], self.store.turns[-1]["rolled_back"]), (True, {}, True))

    def test_the_others_go_back(self):
        """And it can be asked for once more, for the one that is left."""
        a, b = self.change("a.txt", "一"), self.tmp / "b.txt"
        b.write_text("b")
        self.change("b.txt", "bb", yours="perhaps")
        r = self.store.rollback_turn()
        self.assertEqual((r["ok"], r["message"], a.exists(), b.read_text()), (True, "删掉了新建的 a.txt，b.txt 分不清是谁改的，不动。", False, "bb"))
        self.assertFalse(self.store.turns[-1]["rolled_back"])
        self.assertEqual([d["path"] for d in session_store.standing(self.store.turns[-1])], [str(b)])
        self.assertEqual(self.store.rollback_turn(yours=True)["message"], "恢复了 b.txt。")
        self.assertEqual((b.read_text(), self.store.turns[-1]["rolled_back"]), ("b", True))

    def test_nothing_of_yours_in_between(self):
        """One change after the other; or you had only put it back by hand, as it was before."""
        f = self.tmp / "a.txt"
        f.write_text("0")
        for between in ("1", "0"):
            with self.subTest(between):
                self.change("a.txt", "1")
                f.write_text(between)
                self.change("a.txt", "2")
                self.change("a.txt", "3")
                self.assertEqual(self.store.rollback_turn()["message"], "恢复了 a.txt。")
                self.assertEqual(f.read_text(), "0")
                self.store.begin_turn("再改")
        self.change("a.txt", "1")
        f.unlink()  # gone in between: there is nothing in it that could be lost
        self.change("a.txt", "2")
        self.assertEqual((self.store.rollback_turn()["message"], f.read_text()), ("恢复了 a.txt。", "0"))

    def test_one_that_was_new(self):
        f = self.change("新.txt", "一")
        f.write_text("你存的")
        self.change("新.txt", "二")
        self.assertEqual(self.store.rollback_turn()["yours"], {str(f): True})
        self.assertEqual((self.store.rollback_turn(yours=True)["message"], f.exists()), ("删掉了新建的 新.txt。", False))

    def test_over_several_turns(self):
        """A rewind takes them back together."""
        f = self.tmp / "a.txt"
        f.write_text("原来")
        self.change("a.txt", "一")
        f.write_bytes("你存的".encode())
        self.store.begin_turn("再改")
        self.change("a.txt", "二")
        ids = [t["id"] for t in self.store.turns]
        self.assertEqual(self.store.rollback(ids, dry_run=True)["yours"], {str(f): False})
        self.assertEqual(self.store.rollback_turn()["message"], "恢复了 a.txt。")  # the last turn alone: back to what you saved
        self.assertEqual(f.read_text("utf-8"), "你存的")

    def test_one_that_was_also_moved(self):
        """It goes home, with what is in it."""
        for name in ("a.txt", "b.txt"):
            (self.tmp / name).write_text("原来")
        steps = moves.planned(self.tmp, [{"files": ["a.txt", "b.txt"], "to": "去"}])
        rec = self.store.record_moves(self.store.turns[-1]["id"], steps)
        moves.carry_out(steps)
        self.store.moves_made(rec, steps)
        self.change("去/a.txt", "二", yours="perhaps")
        r = self.store.rollback_turn()
        self.assertEqual((r["message"], r["yours"]), ("a.txt、b.txt 放回了原处，a.txt 分不清是谁改的内容留着。", {str(self.tmp / "a.txt"): False}))
        self.assertEqual((self.tmp / "a.txt").read_text("utf-8"), "二")
        self.store.rollback_turn(yours=True)
        self.assertEqual((self.tmp / "a.txt").read_text(), "原来")


    def test_put_back_by_hand_already(self):
        """It is as it was: nothing to ask about, nothing to do."""
        f = self.tmp / "a.txt"
        f.write_text("0")
        self.store.begin_turn("改")
        self.change("a.txt", "1", yours="perhaps")
        f.write_text("0")
        r = self.store.rollback_turn()
        self.assertEqual((r["message"], r["yours"], r["restored"], f.read_text()), ("没有要恢复的文件改动。", {}, [], "0"))
        self.assertEqual([d["rolled_back"] for d in self.store.list_diffs()], [True])


class AskedTests(talk.Case):
    """What you are asked before it goes back, and what the model can do of it."""
    Q = "要把 费用.xlsx 改回去吗？里面可能有你自己存的内容，也会没了。"
    llm, call, write, turn = (getattr(talk.NativeTests, name) for name in ("llm", "call", "write", "turn"))

    def setUp(self):  # (as NativeTests has it)
        self.script, self.payloads = [], []
        self.patch(mock.patch.object(native_api, "stream", self.llm))
        self.factory = lambda line, resume: talk.Scripted(line, resume) if line.kind == talk.MANAGER else self.sb._claude_session(line, resume)
        super().setUp()
        self.line = self.sb.create_chat()["line"]

    def answers(self, *yes: bool) -> list[dict]:
        """One after the other; the list of what was asked."""
        asked, left = [], [*yes]

        def emit(kind, data):
            self.events.append((kind, data))
            if kind == "ask":
                asked.append(data)
                threading.Thread(target=self.sb.answer, args=(data["request"], left.pop(0)), daemon=True).start()
        self.sb.emit = emit
        return asked

    def mixed(self, *more) -> tuple[str, Path]:
        """A turn after which it is not known who has changed 费用.xlsx. more: what else it did."""
        f = self.work / "费用.xlsx"
        f.write_bytes(BOTH)
        t = self.turn("改", *more, "好了。")
        self.sb.lines[self.line].store.record_file_diff(t["id"], str(f), OLD, BOTH, yours="perhaps")
        return t["id"], f

    def test_a_click_is_asked_about(self):
        turn, f = self.mixed()
        asked = self.answers(False)
        r = self.sb.roll_back_files(self.line, turn)
        self.assertEqual((r["ok"], r["message"], f.read_bytes()), (False, "文件没有改。", BOTH))
        self.assertEqual([(a["action"], a["question"], a["detail"]) for a in asked], [("rewind_files", self.Q, f"{f}（改回原来的内容）")])
        self.assertFalse(self.sb.chat_history(self.line)["turns"][-1].get("rolled_back"))
        self.answers(True)
        r = self.sb.roll_back_files(self.line, what="edits")  # 把文件改回去
        self.assertEqual((r["ok"], r["message"], f.read_bytes()), (True, "恢复了 费用.xlsx。", OLD))
        self.assertTrue(self.sb.chat_history(self.line)["turns"][-1]["rolled_back"])

    def test_apart_from_the_others(self):
        self.answers()
        turn, f = self.mixed(self.write("a.txt", "新的"))
        asked = self.answers(False)
        self.assertEqual(self.sb.roll_back_files(self.line, turn)["message"], "文件没有改。")  # nothing at all: nothing more is asked
        self.assertEqual(asked[0]["question"], "要把文件改回去吗？删除新建的 a.txt，费用.xlsx 分不清是谁改的，不动。")
        self.assertIn(f"{f}（分不清是谁改的，不动）", asked[0]["detail"])
        asked = self.answers(True, False)
        r = self.sb.roll_back_files(self.line, turn)
        self.assertEqual((r["ok"], r["message"]), (True, "删掉了新建的 a.txt，费用.xlsx 分不清是谁改的，不动。"))
        self.assertEqual(([a["question"] for a in asked][1:], (self.work / "a.txt").exists(), f.read_bytes()), ([self.Q], False, BOTH))

    def test_one_that_was_new(self):
        self.answers()
        t = self.turn("写", self.write("稿.txt", "一"), "好了。")
        f = self.work / "稿.txt"
        f.write_text("你存的", "utf-8")
        self.sb.lines[self.line].store.record_file_diff(t["id"], str(f), "你存的", "二")
        f.write_bytes("二".encode())
        asked = self.answers(True)
        self.assertTrue(self.sb.roll_back_files(self.line, t["id"])["ok"])
        self.assertEqual((asked[0]["question"], asked[0]["detail"]), ("要把 稿.txt 改回去吗？稿.txt 是新建的，会被删掉。里面可能有你自己存的内容，也会没了。", f"{f}（会被删掉）"))
        self.assertFalse(f.exists())

    def test_the_model_cannot(self):
        """Not even in 通透模式; it hears why, and that it is not to find another way."""
        self.sb.cfg.transparent = True
        (self.work / "a.txt").write_text("原来", "utf-8")
        asked = self.answers(True, True)  # a file is written over: that is asked there too
        turn, f = self.mixed(self.write("a.txt", "新的"))
        r = self.sb.control_request(self.line, "rollback_diffs", {"turn_id": turn})
        self.assertEqual((r["ok"], r["message"]), (True, f"恢复了 a.txt，费用.xlsx 分不清是谁改的，不动。\n{switchboard.ONLY_THE_USER}"))
        r = self.sb.control_request(self.line, "rollback_diffs", {"turn_id": turn})
        self.assertEqual((r["ok"], r["message"]), (False, f"费用.xlsx 分不清是谁改的，不动。\n{switchboard.ONLY_THE_USER}"))
        self.assertEqual(([Path(a["detail"].splitlines()[0]).name for a in asked], f.read_bytes()), (["a.txt", "a.txt"], BOTH))
        self.assertIn("分不清是谁改的，里面可能有用户自己存的", self.sb.control_request(self.line, "session_diffs", {})["message"])

    def test_a_sentence_is_taken_back(self):
        """Its files are asked about while there is still something that knows how they were."""
        for yes, says, now in (((True, True), "撤回到「改」之前。2 个文件已改回去。", OLD),
                               ((True, False), "撤回到「改」之前。a.txt已改回去。费用.xlsx分不清是谁改的，保持现在的样子。", BOTH),
                               ((False,), "撤回到「改」之前。文件保持现在的样子。", BOTH)):
            with self.subTest(yes=yes):
                self.answers()
                (self.work / "a.txt").write_text("原来", "utf-8")
                self.answers(True)
                turn, f = self.mixed(self.write("a.txt", "新的"))
                asked = self.answers(*yes)
                r = self.sb.rewind(self.line, turn=turn)
                self.assertEqual((r["ok"], r["message"].replace("a.txt、费用.xlsx", "2 个文件").replace("费用.xlsx、a.txt", "2 个文件"), f.read_bytes(), len(asked)), (True, says, now, len(yes)))
        turn, f = self.mixed()
        self.answers(False)
        self.assertEqual((self.sb.rewind(self.line, turn=turn)["message"], f.read_bytes()), ("撤回到「改」之前。文件保持现在的样子。", BOTH))
        turn, f = self.mixed()
        self.answers(True)
        self.assertEqual((self.sb.rewind(self.line, turn=turn)["message"], f.read_bytes()), ("撤回到「改」之前。费用.xlsx已改回去。", OLD))


if __name__ == "__main__":
    unittest.main()
