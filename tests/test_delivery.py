"""交付单 (delivery.py): what a piece of work has come to, out of what was really done. The model here only says what the test tells it
to; its files are real ones, in the test's own folder."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import test_changed as cells, test_conversations as tc, test_deletes, test_pdf
from tests.test_conversations import Scripted, until
from voiceclaude import attachments, changed, delivery, documents, jobs, native_files, opening, pdf, session_store, text as textmod, watch
from voiceclaude.line import WORKING
from voiceclaude.switchboard import MANAGER


class Case(tc.Case):
    """With the real DeepSeek engine; only the vendor is scripted."""
    llm, call, write, turn = tc.NativeTests.llm, tc.NativeTests.call, tc.NativeTests.write, tc.NativeTests.turn
    setUp_native = tc.NativeTests.setUp
    engine = "native"

    def setUp(self):
        self.script, self.payloads, self.notes = [], [], []
        self.patch(mock.patch.object(tc.native_api, "stream", self.llm))
        self.factory = lambda line, resume: Scripted(line, resume) if line.kind == MANAGER or self.engine != "native" else self.sb._claude_session(line, resume)
        super().setUp()
        made_out = delivery.made_out

        def told(*args, **more):
            self.notes.append(made_out(*args, **more))
            return self.notes[-1]
        self.patch(mock.patch.object(delivery, "made_out", told))
        self.line = self.sb.create_chat()["line"]
        self.store = self.sb.lines[self.line].store
        self.asked = self.answered()

    def noted(self, text: str, *script, n: int = 1) -> dict:
        """The note of a turn in which the model does this. n: how many are worked out."""
        before = len(self.notes)
        self.turn(text, *script)
        self.assertTrue(until(lambda: len(self.notes) >= before + n), "no note was worked out")
        return self.notes[-1]

    def files(self, note: dict) -> list[tuple[str, str]]:
        return [(r["name"], r["says"]) for r in note.get("files") or []]

    @staticmethod
    def lines(note: dict, k: str) -> list[str]:
        return [x["text"] for x in note.get(k) or []]


class FileTests(Case):
    def test_what_it_made_and_changed(self):
        (self.work / "旧的.md").write_text("第一行\n", "utf-8")
        (self.work / "一样.md").write_text("不变\n", "utf-8")
        note = self.noted("整理一下", self.write("周报.md", "# 周报\n"), self.write("周报.md", "# 周报\n第二稿\n"), self.write("make.py", "print(1)\n"),
                          self.call("edit_file", path="旧的.md", old_text="第一行", new_text="改过的一行"),
                          self.call("edit_file", path="一样.md", old_text="不变", new_text="变了"), self.call("edit_file", path="一样.md", old_text="变了", new_text="不变"), "好了。")
        self.assertEqual(self.files(note), [("周报.md", "新建"), ("旧的.md", "改过"), ("make.py", "新建")])  # documents first; what is as it was is not in it
        self.assertEqual([(r["there"], r["code"], r["list"]) for r in note["files"]], [(True, False, False)] * 2 + [(True, True, False)])
        self.assertEqual((note["undone"], note["check"]), ([], []))
        self.assertEqual(Path(note["files"][0]["path"]), self.work / "周报.md")
        call = note["files"][0]["call"]
        self.assertEqual(next(c["input"]["content"] for c in self.store.turns[-1]["tools"] if c["id"] == call), "# 周报\n第二稿\n")  # the last call that wrote it

    def test_nothing_to_say(self):
        self.assertEqual(self.noted("你好", "你好。"), {})
        self.assertNotIn("note", self.store.turns[-1])
        self.assertEqual(self.of("delivery"), [])
        self.assertEqual(self.noted("看看这里有什么", self.call("list_dir"), self.call("run_shell", command="findstr zzz nothing.txt", shell="cmd"), "什么也没有。"), {})

    def test_kept_with_the_turn_and_shown(self):
        note = self.noted("写个周报", self.write("周报.md", "# 周报\n"), "写好了。")
        turn = self.store.turns[-1]
        self.assertTrue(until(lambda: self.of("delivery")))
        self.assertEqual(self.of("delivery"), [{"line": self.line, "turn": turn["id"], "note": note}])
        self.assertEqual({k: v for k, v in turn["note"].items() if k != "at"}, note)
        self.store.flush()
        kept = session_store.SessionStore(self.line).turns[-1]["note"]
        self.assertEqual(kept["files"], note["files"])

    def test_files_that_commands_made(self):
        (self.work / "老图.png").write_bytes(b"x" * 9)
        old = time.time() - 900
        os.utime(self.work / "老图.png", (old, old))
        time.sleep(1.2)  # what is made before a command is not of the command
        make = ("mkdir 图 & echo a>图\\一.png & echo b>表.csv & echo c>~$表.csv & echo d>.x & echo e>半个.tmp & echo 0>空.txt & type nul>空.txt "
                "& mkdir node_modules & echo f>node_modules\\a.js & attrib +h 表.csv & attrib -h 表.csv & echo h>藏.txt & attrib +h 藏.txt")
        note = self.noted("画图", self.call("run_shell", command=make, shell="cmd"), "画好了。")
        self.assertEqual(sorted(self.files(note)), [("一.png", "命令做的"), ("空.txt", "命令做的，是空的"), ("表.csv", "命令做的")])
        self.assertTrue(all(r["call"] == self.store.turns[-1]["tools"][0]["id"] for r in note["files"]))

    def test_a_file_that_it_made_and_a_command_changed(self):
        """Its own files are not told of twice, and a command that changes one that was there says so."""
        (self.work / "名单.txt").write_text("a\n", "utf-8")
        old = time.time() - 900
        os.utime(self.work / "名单.txt", (old, old))
        with mock.patch.object(native_files, "held_now", lambda *a: []):  # (else it is known, and can be taken back)
            note = self.noted("加一行", self.write("新.md", "x\n"), self.call("run_shell", command="echo b>>新.md & echo b>>名单.txt", shell="cmd"), "加了。")
        self.assertIn(("新.md", "新建"), self.files(note))
        self.assertIn(self.files(note)[-1], [("名单.txt", "命令改的"), ("名单.txt", "命令做的")])  # (a file only just made by this test)
        self.assertEqual(len(note["files"]), 2)

    def test_what_others_write_meanwhile(self):
        """A command that only looks makes nothing; and what another conversation has written is known."""
        def meanwhile(name):
            return lambda *a: ((self.work / name).write_text("x", "utf-8"), (0, "", ""))[1]
        with mock.patch.object(native_files, "run_command", meanwhile("别人的.txt")):
            self.assertEqual(self.noted("看看", self.call("run_shell", command="Get-ChildItem -Recurse"), "好。"), {})
        time.sleep(0.5)  # (nothing of the next command)
        other = self.sb.create_chat()["line"]
        turn = self.sb.lines[other].store.begin_turn("写")
        self.sb.lines[other].store.record_file_diff(turn["id"], str(self.work / "别的对话.md"), None, "x")
        with mock.patch.object(native_files, "run_command", meanwhile("别的对话.md")):
            self.assertEqual(self.noted("跑", self.call("run_shell", command="python x.py"), "好。"), {})
        with mock.patch.object(native_files, "run_command", meanwhile("自己的.md")):
            self.assertEqual(self.files(self.noted("跑", self.call("run_shell", command="python x.py"), "好。")), [("自己的.md", "命令做的")])

    def test_a_file_of_a_command_that_was_moved_then(self):
        (self.work / "早.png").write_bytes(b"x")
        time.sleep(0.5)
        note = self.noted("画图", self.call("run_shell", command="echo a>图.png", shell="cmd"), self.call("move_files", path=".", rules=[{"files": "图.png", "to": "图片"}]), "好了。")
        self.assertEqual((self.files(note), Path(note["files"][0]["path"])), ([("图.png", "命令做的")], self.work / "图片" / "图.png"))
        time.sleep(0.5)
        note = self.noted("再画", self.call("run_shell", command="echo a>二.png & echo b>>早.png", shell="cmd"), self.call("move_files", path=".", rules=[{"files": "*.png", "to": "图片"}]), "好了。")
        self.assertEqual([(r["name"], r["says"], r["list"]) for r in note["files"]], [("早.png", "改过", False), ("二.png", "命令做的", False), ("移动 2 个文件", "", True)])
        old = time.time() - 900
        os.utime(self.work / "图片" / "早.png", (old, old))
        time.sleep(0.5)
        self.assertEqual(self.files(self.noted("复制一份", self.call("run_shell", command="copy 图片\\早.png 副本.png", shell="cmd"), "好了。")), [("副本.png", "命令做的")])  # (as old as the one it is of)

    def test_links_that_go_round(self):
        import _winapi
        (self.work / "子").mkdir()
        _winapi.CreateJunction(str(self.work), str(self.work / "子" / "回来"))
        note = self.noted("画图", self.call("run_shell", command="echo a>子\\图.png", shell="cmd"), "好了。")
        self.assertEqual([Path(r["path"]) for r in note["files"]], [self.work / "子" / "图.png"])
        os.rmdir(self.work / "子" / "回来")

    def test_an_old_record(self):
        """Written before calls had the time of their end."""
        self.noted("写", self.write("a.md", "x\n"), self.call("run_shell", command="echo a>b.md", shell="cmd"), "好了。")
        for c in self.store.turns[-1]["tools"]:
            c.pop("done_at"), c.pop("output")
        self.assertEqual(self.files(self.sb._note_of(self.sb.lines[self.line], self.store.turns[-1]["id"])[1]), [("a.md", "新建")])

    def test_made_and_gone_again(self):
        note = self.noted("算一下", self.write("tmp.csv", "a,b\n"), self.call("run_shell", command="del tmp.csv", shell="cmd"), "3。")
        self.assertEqual(note, {})

    def test_how_they_are_now(self):
        def then(name, how):
            real = documents.text
            return mock.patch.object(documents, "text", lambda p: how(p) if p.name == name else real(p))
        def broken(p):
            raise documents.Unreadable("已损坏，打不开")
        note = self.noted("做一份 PDF", self.call("run_shell", command="echo a>坏.pdf & echo FROM a>Dockerfile", shell="cmd"), "好了。")
        self.assertEqual([(r["name"], r["says"], r["code"]) for r in note["files"]], [("坏.pdf", "命令做的，打不开", False), ("Dockerfile", "命令做的", True)])
        time.sleep(0.5)
        with then("合同.docx", broken):
            note = self.noted("写合同", self.write("合同.docx", "# 合同\n甲方"), self.write("附件.docx", "附件"), "好了。")
        self.assertEqual(self.files(note), [("合同.docx", "新建，打不开"), ("附件.docx", "新建")])
        os.unlink(self.work / "附件.docx")
        before = len(self.notes)
        self.sb._note_soon(self.sb.lines[self.line], self.store.turns[-1]["id"])
        self.assertTrue(until(lambda: len(self.notes) > before))
        self.assertEqual(self.files(self.notes[-1]), [("合同.docx", "新建"), ("附件.docx", "新建，不在了")])
        self.assertEqual([r["there"] for r in self.notes[-1]["files"]], [True, False])

    def test_lists_of_files(self):
        """Moved or deleted: one row for the list; a file that was made and then moved is shown where it is."""
        test_deletes.bin_in(self, self.tmp)
        for n in "ab":
            (self.work / f"{n}.jpg").write_bytes(b"jpg" + n.encode())
        (self.work / "没用.tmp").write_text("x")
        note = self.noted("收拾一下", self.write("说明.md", "说明\n"), self.call("move_files", path=".", rules=[{"files": "*.jpg", "to": "图片"}]),
                          self.call("move_files", path=".", rules=[{"files": "说明.md", "to": "文档"}]), self.call("delete_files", path=".", files="没用.tmp"), "收拾好了。")
        rows = [(r["name"], r["says"], r["list"]) for r in note["files"]]
        self.assertEqual(rows[0], ("说明.md", "新建", False))
        self.assertEqual(Path(note["files"][0]["path"]), self.work / "文档" / "说明.md")
        self.assertEqual([r[1:] for r in rows[1:]], [("", True)] * 2)  # (that it moved its own file is no news)
        self.assertEqual([r["name"] for r in note["files"][1:]], ["移动 2 个文件", "删除 没用.tmp"])

    def test_its_own_files_deleted_again(self):
        test_deletes.bin_in(self, self.tmp)
        (self.work / "旧.md").write_text("旧\n", "utf-8")
        note = self.noted("画图", self.write("draw.py", "x\n"), self.call("delete_files", path="draw.py"), "好了。")
        self.assertEqual(note, {})
        note = self.noted("再画", self.write("draw.py", "x\n"), self.call("delete_files", path=".", files=["draw.py", "旧.md"]), "好了。")
        self.assertEqual([(r["name"], r["list"]) for r in note["files"]], [("删除 2 个文件", True)])
        for n in ("旧二.md", "旧三.md"):
            (self.work / n).write_text("旧\n", "utf-8")
        note = self.noted("改完又不要了", self.call("edit_file", path="旧二.md", old_text="旧", new_text="新"), self.call("delete_files", path=".", files=["旧二.md", "旧三.md"]), "好了。")
        self.assertEqual([(r["name"], r["list"]) for r in note["files"]], [("删除 2 个文件", True)])  # (its row says it)

    def test_a_copy_that_was_changed_then(self):
        """It was not there before; and what is still empty in it is said, although the form that it was made after has it too."""
        (self.work / "模板.docx").write_bytes(documents.made(Path("模板.docx"), "# 合同\n\n出租方：[姓名]\n\n日期：[日期]\n\n金额待确认\n"))
        time.sleep(0.5)
        do = (self.call("read_file", path="模板.docx"), self.call("run_shell", command="copy 模板.docx 合同.docx", shell="cmd"),
              self.call("edit_file", path="合同.docx", old_text="[姓名]", new_text="陈一"), "写好了。")
        note = self.noted("照着 模板.docx 写一份合同，陈一出租", *do)
        self.assertEqual((self.files(note), self.lines(note, "check")), ([("合同.docx", "新建，和 模板.docx 比：改了 1 段")], ["合同.docx 里还有 “[日期]”"]))  # (待确认 is what your own file says)
        os.unlink(self.work / "合同.docx")
        self.assertEqual(self.lines(self.noted("再做一份模板，名字先填陈一", *do), "check"), [])

    def test_opened_where_it_is_by_now(self):
        note = self.noted("写个说明", self.write("说明.md", "说明\n"), "写好了。")
        turn = self.store.turns[-1]["id"]
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        self.assertEqual(self.sb.delivered(self.line, turn, 0), {"ok": True, "message": "", "path": note["files"][0]["path"]})
        self.noted("放好", self.call("move_files", path=".", rules=[{"files": "说明.md", "to": "归档"}]), "放好了。")
        self.assertEqual(Path(self.sb.delivered(self.line, turn, 0)["path"]), self.work / "归档" / "说明.md")
        os.unlink(self.work / "归档" / "说明.md")
        self.assertEqual(self.sb.delivered(self.line, turn, 0), {"ok": False, "message": "说明.md 不在了。"})
        for at in ((self.line, turn, 7), (self.line, turn, -1), (self.line, "x", 0), ("chat-gone", turn, 0)):
            self.assertFalse(self.sb.delivered(*at)["ok"], at)

    def sh(self, command: str, shell: str = "cmd"):
        return self.call("run_shell", command=command, shell=shell)

    def test_renamed_and_moved_by_commands(self):
        """Nothing was deleted: the file has another name, or lies somewhere else."""
        for command, shell, says, at in (("ren 说明.md 手册.md", "cmd", "原来叫 说明.md", "手册.md"), ("mkdir 归档 & move 说明.md 归档", "cmd", "移到了 归档", "归档/说明.md"),
                                         ("Rename-Item 说明.md 手册2.md", "powershell", "原来叫 说明.md", "手册2.md"), ("move 说明.md 归档\\新.md", "cmd", "移到了 归档，原来叫 说明.md", "归档/新.md")):
            (self.work / "说明.md").write_text("内容\n", "utf-8")
            time.sleep(0.5)  # it is not of the command
            note = self.noted("放好", self.sh(command, shell), "好了。")
            self.assertEqual([(Path(r["path"]), r["says"], r["there"]) for r in note["files"]], [(self.work / at, says, True)], command)
        self.assertEqual(delivery.spoken(note), "1 个文件：新.md。")
        (self.work / "草稿.md").write_text("内容\n", "utf-8")
        time.sleep(0.5)
        note = self.noted("改好再改个名", self.call("edit_file", path="草稿.md", old_text="内容", new_text="新的"), self.sh("ren 草稿.md 一稿.md"), self.sh("ren 一稿.md 二稿.md"), "好了。")
        self.assertEqual(self.files(note), [("二稿.md", "改过，原来叫 草稿.md")])
        note = self.noted("写一份放进归档", self.write("周报.md", "x\n"), self.sh("move 周报.md 归档"), "好了。")
        self.assertEqual([(Path(r["path"]), r["says"]) for r in note["files"]], [(self.work / "归档" / "周报.md", "新建")])  # its own: that it moved it is no news
        turn = self.store.turns[-1]["id"]
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        os.rename(self.work / "归档" / "周报.md", self.work / "归档" / "第一周.md")
        self.assertEqual(Path(self.sb.delivered(self.line, turn, 0)["path"]), self.work / "归档" / "第一周.md")  # a click on it opens it still

    def test_deleted_and_made_again(self):
        for n in ("结果.csv", "旧.csv"):
            (self.work / n).write_text("a\n", "utf-8")
        time.sleep(0.5)
        note = self.noted("重算一遍", self.sh("del 结果.csv"), self.sh("echo b>结果.csv"), self.sh("echo c>行数.txt"), self.sh("type 行数.txt"), self.sh("del 行数.txt"), self.sh("del 旧.csv"), "好了。")
        self.assertEqual(sorted(self.files(note)), [("旧.csv", "删掉了"), ("结果.csv", "命令改的：动了 1 格")])  # what it only had for a while is no news
        self.assertEqual(delivery.spoken(note), "1 个文件：结果.csv 动了 1 格。删掉了 旧.csv。")
        test_deletes.bin_in(self, self.tmp)
        (self.work / "甲.md").write_text("a\n", "utf-8")
        time.sleep(0.5)
        note = self.noted("重写", self.call("delete_files", path="甲.md"), self.write("甲.md", "b\n"), "好了。")
        self.assertEqual([r["name"] for r in note["files"]], ["甲.md", "删除 甲.md"])

    def test_copied_over_files_that_were_there(self):
        """The command names no file of yours; what they held can be put back too."""
        for p, words in (("新/名单.csv", "新"), ("新/报告.md", "新"), ("新/另外.md", "新"), ("名单.csv", "旧"), ("报告.md", "旧"), ("别的.md", "旧"), ("备份/报告.md", "更旧")):
            (self.work / p).parent.mkdir(exist_ok=True)
            (self.work / p).write_text(words + "\n", "utf-8")
        time.sleep(0.5)
        note = self.noted("用新的盖掉旧的", self.sh("copy /y 新\\*.* ."), self.sh("copy /y 报告.md 备份"), "好了。")
        self.assertEqual(sorted(self.files(note)), [("另外.md", "命令做的"), ("名单.csv", "改过：动了 1 格"), ("报告.md", "改过"), ("报告.md", "改过")])
        self.assertTrue(self.sb.roll_back_files(self.line, self.store.turns[-1]["id"])["ok"])
        self.assertEqual([(self.work / p).read_text("utf-8") for p in ("名单.csv", "报告.md", "备份/报告.md")], ["旧\n", "旧\n", "更旧\n"])

    def test_written_somewhere_else(self):
        """A script puts it on the desktop, or into a folder that it names; only what is spoken of is taken from there."""
        desk, far = self.tmp / "桌面", self.tmp / "报告" / "三季度"
        for p in (desk / "表格", far):
            p.mkdir(parents=True)
        self.patch(mock.patch.object(delivery, "known", lambda: [str(desk)]))
        time.sleep(0.5)

        def run(cmd, *a):
            for p in (desk / "报表.csv", desk / "别人的.csv", desk / "表格" / "明细.csv", desk / "表格" / "别的.csv", far / "季报.docx", far / "别的.docx"):
                p.write_bytes(b"x")
            return 0, "已保存 明细.csv", ""
        with mock.patch.object(native_files, "run_command", run):
            note = self.noted("出个报表", self.write("make.py", f"desk + '/报表.csv'\nopen(r'{far}\\季报.docx', 'wb')\n"), self.sh("python make.py"), "报表.csv 在桌面上，明细放进了 表格 文件夹。")
        self.assertEqual(sorted(r["name"] for r in note["files"]), sorted(["make.py", "报表.csv", "明细.csv", "季报.docx"]))

    def test_a_program_of_its_own_and_the_folder_above(self):
        """.venv is for the work, not of it; and what others write in the folder above, or in one beside, is theirs."""
        self.work = self.tmp / "work"
        at = self.work / "数据"
        for p in (at, self.work / ".venv" / "Scripts"):
            p.mkdir(parents=True)
        looked = {Path(f).name: deep for f, deep, _ in delivery._where([('".venv\\Scripts\\python.exe" -c 1', str(self.work)), ("cd .. & python a.py", str(at))], str(at))}
        self.assertEqual(([n for n, deep in looked.items() if deep], looked["work"], "Scripts" in looked), (["数据"], False, False))
        self.assertEqual(next(iter(looked)), "work")  # what a command names comes first: the folder of the work may be a very large one
        self.assertTrue(delivery._closed(str(self.work / ".venv" / "x.py"), str(self.work)))
        self.assertFalse(delivery._closed(str(self.work / ".venv" / "x.py"), str(self.work / ".venv")))

    def test_only_the_second_is_known(self):
        """tar cuts the rest off."""
        self.assertEqual([delivery._born(SimpleNamespace(st_birthtime_ns=ns, st_ctime_ns=ns)) for ns in (5_000_000_000, 5_250_000_000)], [(5.0, True), (5.25, False)])
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            Path(t, "a.txt").write_text("x")
            os.utime(Path(t, "a.txt"), (1e9, 1e9))
            span = [delivery.Span(107.7, 109.0, "c", "")]
            for born, found in (((107.0, True), 1), ((107.0, False), 0), ((106.0, True), 0), ((108.5, False), 1)):
                with mock.patch.object(delivery, "_born", lambda st: born):
                    self.assertEqual(len(delivery.appeared(span, [("x", t)], t)), found, born)

    def test_put_back(self):
        """改回文件: the note is worked out once more."""
        self.noted("写两个", self.write("一.md", "1\n"), "好了。")
        turn, before = self.store.turns[-1]["id"], len(self.notes)
        self.assertTrue(until(lambda: self.of("delivery")))
        self.assertTrue(self.sb.roll_back_files(self.line, turn)["ok"])
        self.assertTrue(until(lambda: len(self.of("delivery")) == 2))
        self.assertEqual((self.notes[before:], self.of("delivery")[-1]["note"]), ([{}], {}))
        self.assertNotIn("note", self.store.turns[-1])
        self.noted("写份周报，存成 周报.md", self.write("周报.md", "1\n"), "好了。")
        turn, before = self.store.turns[-1]["id"], len(self.notes)
        self.assertTrue(self.sb.roll_back_files(self.line, turn)["ok"])
        self.assertTrue(until(lambda: len(self.notes) > before))
        self.assertEqual(self.notes[-1], {})  # (not: 没有做 — it had been, and you took it back)


class CellTests(Case):
    """改了哪几格: of a table, a Word file or slides the note says which places are other ones than before the work."""
    maxDiff = None

    def there(self, name: str, data: bytes) -> Path:
        p = self.work / name
        p.write_bytes(data)
        old = time.time() - 900
        os.utime(p, (old, old))
        return p

    def by_script(self, text: str, name: str = "fix.py"):
        return self.write(name, cells.CHANGE + text), self.call("run_shell", command=f'& "{sys.executable}" {name}', shell="powershell")

    def told(self, note: dict, n: int = 0) -> str:
        return changed.text(note["files"][n]["told"])

    def test_all_of_the_work_in_one(self):
        """Against what it was before the first change of this work; what is as it was again is not told."""
        self.there("费用.xlsx", cells.book(cells.FEES))
        note = self.noted("改一下", self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1300", "B3": "85"}), self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1500", "B3": "80"}), "改好了。")
        self.assertEqual(self.files(note), [("费用.xlsx", "改过：动了 1 格")])
        self.assertEqual(self.told(note), "动了 1 格：\n- B2（房租，金额）：1200 → 1500")
        self.assertIn("费用.xlsx（改过：动了 1 格）\n  - B2（房租，金额）：1200 → 1500", delivery.told(note))
        self.assertEqual(delivery.spoken(note), "1 个文件：费用.xlsx 动了 1 格。")
        note = self.noted("算了，还是 1200", self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1200"}), "改回来了。")
        self.assertEqual(self.told(note), "动了 1 格：\n- B2（房租，金额）：1500 → 1200")

    def test_a_chart_put_in(self):
        self.there("费用.xlsx", documents.made(Path("费用.xlsx"), "| 项目 | 金额 |\n|---|---|\n| 房租 | 1200 |\n| 水电 | 80 |\n"))
        note = self.noted("加个柱状图", self.call("edit_sheet", path="费用.xlsx", charts="图表：柱形图，标题：各项费用"), "加好了。")
        self.assertEqual((self.files(note), note["check"]), ([("费用.xlsx", "改过：加了 1 个图表")], []))
        self.assertEqual(self.told(note), "加了 1 个图表：\n- 图表：在表「Sheet1」里加了柱形图「各项费用」")
        self.assertEqual(delivery.spoken(note), "1 个文件：费用.xlsx 加了 1 个图表。")

    def test_the_words_of_the_only_change_are_not_worked_out_again(self):
        self.there("费用.xlsx", cells.book(cells.FEES))
        seen, real = [], changed.compared
        with mock.patch.object(changed, "compared", lambda *a: (seen.append(a[0]), real(*a))[1]):
            note = self.noted("改一下", self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1500"}), "改好了。")
        self.assertEqual(self.files(note), [("费用.xlsx", "改过：动了 1 格")])
        self.assertLessEqual(len(seen), 2)  # for the question, and when it is kept

    def test_changed_by_a_script(self):
        f = self.there("合同.docx", cells.letter("# 二、付款", "月租金为人民币 3000 元，每月五日前付清。"))
        was = f.read_bytes()
        note = self.noted("租金改成 3500", *self.by_script("change('合同.docx', '3000', '3500')"), "改好了。")
        self.assertEqual(self.files(note), [("合同.docx", "改过：改了 1 段"), ("fix.py", "新建")])
        self.assertEqual(self.told(note), "改了 1 段：\n- 第 2 段（二、付款）：月租金为人民币 3000 元 → 月租金为人民币 3500 元")
        self.assertTrue(self.sb.roll_back_files(self.line)["ok"])
        self.assertEqual(f.read_bytes(), was)

    def test_a_new_file_and_the_one_it_was_made_of(self):
        self.there("费用.xlsx", cells.book(cells.FEES))
        time.sleep(1.2)  # what is made before a command is not of the command
        note = self.noted("房租按 1500 另存一份", *self.by_script("import shutil\nshutil.copy('费用.xlsx', '费用_新.xlsx')\nchange('费用_新.xlsx', '<v>1200</v>', '<v>1500</v>')"), "存好了。")
        self.assertEqual(self.files(note), [("费用_新.xlsx", "命令做的，和 费用.xlsx 比：动了 1 格"), ("fix.py", "新建")])
        self.assertEqual((note["files"][0]["of"], self.told(note)), ("费用.xlsx", "动了 1 格：\n- B2（房租，金额）：1200 → 1500"))
        self.assertEqual(delivery.spoken(note), "1 个文件：费用_新.xlsx，代码和脚本 1 个。")
        self.assertEqual(delivery.cells_spoken(note), "费用_新.xlsx 和 费用.xlsx 比，动了 1 格。B2，房租，金额，从 1200 改成 1500。")

    def test_a_copy_put_aside_first(self):
        """It is as the table was before, and nothing in it has become something else."""
        self.there("费用.xlsx", cells.book(cells.FEES))
        time.sleep(1.2)
        note = self.noted("房租改成 1500", *self.by_script("import shutil\nshutil.copy('费用.xlsx', '费用_备份.xlsx')\nshutil.copy('费用.xlsx', '费用_新.xlsx')\nchange('费用.xlsx', '<v>1200</v>', '<v>1500</v>')\n"
                                                         "change('费用_新.xlsx', '<v>80</v>', '<v>88</v>')\nshutil.copy('费用.xlsx', '费用_给老板.xlsx')"), "改好了。")
        self.assertEqual(dict(self.files(note)), {"费用.xlsx": "改过：动了 1 格", "费用_备份.xlsx": "命令做的，是 费用.xlsx 改之前的样子", "费用_给老板.xlsx": "命令做的，和 费用.xlsx 一样",
                                                  "费用_新.xlsx": "命令做的，和改之前的 费用.xlsx 比：动了 1 格", "fix.py": "新建"})
        self.assertEqual(delivery.cells_spoken(note), "费用.xlsx，动了 1 格。B2，房租，金额，从 1200 改成 1500。费用_新.xlsx 和改之前的 费用.xlsx 比，动了 1 格。B3，水费，金额，从 80 改成 88。")

    def test_what_you_saved_meanwhile(self):
        """You have the table open in Excel and save it while a script reads it: that is not the script's work."""
        fees, now, real = self.there("费用.xlsx", cells.book(cells.FEES)), cells.book(cells.with_(cells.FEES, B3=88)), native_files.run_command
        time.sleep(1.2)
        with mock.patch.object(native_files, "open_in_office", lambda p: p.name == "费用.xlsx"), mock.patch.object(native_files, "run_command", lambda *a: (fees.write_bytes(now), real(*a))[1]):
            note = self.noted("合计多少", *self.by_script("print(len(open('费用.xlsx', 'rb').read()))\nopen('结果.csv', 'w').write('1')"), "1807。")
        self.assertEqual(self.files(note), [("结果.csv", "命令做的"), ("fix.py", "新建")])
        self.assertIn("费用.xlsx 被别的程序或别的对话改过，不是这条命令改的", self.store.turns[-1]["tools"][-1]["output"])

    def test_whose_change_it_was(self):
        """You had the table open too while the script ran. Where it cannot be told apart the note says so; what you saved after it is not its work."""
        first, its, now = cells.book(cells.FEES), cells.book(cells.with_(cells.FEES, B2=1500)), cells.book(cells.with_(cells.FEES, B2=1500, B3=88))
        run = lambda *a: (fees.write_bytes(now), (0, "", ""))[1]  # noqa: E731
        for whose, check, cell in (((watch.PERHAPS, first, now, now), ["费用.xlsx 分不清是谁改的，里面可能有你自己存的"], ["B2", "B3"]), ((watch.ITS, first, its, now), [], ["B2"])):
            with self.subTest(whose[0]), mock.patch.object(watch.Watch, "whose", lambda w, p: whose), mock.patch.object(native_files, "run_command", run):
                fees = self.there("费用.xlsx", first)
                note = self.noted("房租改成 1500", self.call("run_shell", command="python 改.py 费用.xlsx", shell="cmd"), "改好了。")
                row = next(r for r in note["files"] if r["name"] == "费用.xlsx")
                self.assertEqual(([c["text"] for c in note["check"]], [r["at"] for r in row["told"]["rows"]]), (check, cell))
                call = self.store.turns[-1]["tools"][-1]["id"]
                self.assertEqual({c["call"] for c in note["check"]} | {row["call"]}, {call})

    def test_last_months_table_beside_it(self):
        """Nobody looked at it: a new table with a like name has lost nothing."""
        self.there("费用1月.xlsx", cells.book(cells.FEES, {"xl/charts/chart1.xml": "<c/>"}))
        table = "| 项目 | 金额 | 说明 |\n| --- | --- | --- |\n" + "".join(f"| {a} | {b} | {c} |\n" for a, b, c in (("房租", 1200, "每月"), ("水费", 95, "每月"), ("电费", 130, "每月"), ("网费", 99, "每月"), ("保洁", 300, "两周一次"), ("合计", 1824, "")))
        note = self.noted("做二月的费用表", self.write("费用2月.xlsx", table), "做好了。")
        self.assertEqual((self.files(note), self.lines(note, "check")), ([("费用2月.xlsx", "新建")], []))
        note = self.noted("照一月的再做一份三月的", self.call("read_file", path="费用1月.xlsx"), self.write("费用3月.xlsx", table), "做好了。")
        self.assertRegex(self.files(note)[0][1], r"^新建，和 费用1月\.xlsx 比：动了 \d 格")
        self.assertEqual(self.lines(note, "check"), ["费用3月.xlsx 和 费用1月.xlsx 比，1 格公式没了（B7）", "费用3月.xlsx 和 费用1月.xlsx 比，少了 1 个图表"])

    def test_more_files_than_are_looked_into(self):
        """What is known of them from the change itself is told all the same; what is not known is not called lost."""
        (self.work / "账本").mkdir()
        for i in range(30):
            self.there(f"账本/{i:02}.xlsx", cells.book(cells.with_(cells.FEES, B3=80 + i)))
        with mock.patch.object(delivery, "OPENED", 4):
            note = self.noted("都改成 125", *self.by_script("for f in sorted(Path('账本').glob('*.xlsx')): change(f, '<v>120</v>', '<v>125</v>')"), "改好了。")
        self.assertEqual({r["says"] for r in note["files"] if not r["code"]}, {"改过：动了 1 格"})
        self.assertNotIn("没有", delivery.cells_spoken(note))
        with mock.patch.object(delivery, "OPENED", 4), mock.patch.object(changed, "told", lambda *a: {}):  # too large, say, or out of time
            note = self.noted("再改成 126", *self.by_script("for f in sorted(Path('账本').glob('*.xlsx')): change(f, '<v>125</v>', '<v>126</v>')", "fix2.py"), "改好了。")
        self.assertEqual(delivery.cells_spoken(note), "00.xlsx、01.xlsx、02.xlsx、03.xlsx 等 30 个 没有逐格对比。")

    def test_out_of_time(self):
        for n in "甲乙丙":
            self.there(f"{n}.xlsx", cells.book(cells.FEES))
        with mock.patch.object(delivery, "COMPARING", -1):
            note = self.noted("都改一下", *(self.call("edit_sheet", path=f"{n}.xlsx", cells={"B2": "1500"}) for n in "甲乙丙"), "好了。")
        self.assertEqual({r["says"] for r in note["files"]}, {"改过"})

    def test_a_new_file_that_was_made_of_nothing(self):
        """Another table lies there, but it is not like it."""
        self.there("费用.xlsx", cells.book(cells.FEES))
        note = self.noted("照 费用.xlsx 的样子做一份人口表", self.call("read_file", path="费用.xlsx"), self.write("人口.xlsx", "| 城市 | 人口 |\n| --- | --- |\n| 北京 | 2189 |\n| 上海 | 2487 |\n"), "做好了。")
        self.assertEqual(self.files(note), [("人口.xlsx", "新建")])
        self.assertNotIn("told", note["files"][0])

    def test_what_is_to_be_checked(self):
        """Formulas that stayed behind; what a program has lost. Not what was asked for."""
        rows = cells.RowTests.paid
        self.there("提成.xlsx", cells.book(rows))
        self.there("新.bin", cells.book(cells.RowTests().put_in(5, False)))
        copy = "import shutil\nshutil.copy({!r}, {!r})"
        note = self.noted("在第 5 行前面加一个人", *self.by_script(copy.format("新.bin", "提成.xlsx")), "加好了。")
        self.assertEqual(self.lines(note, "check"), ["提成.xlsx 里有 9 格公式没有跟着挪，算的不是原来那几格了（D6、D7、D8 等）"])
        self.assertEqual(note["check"][0]["call"], self.store.turns[-1]["tools"][-1]["id"])
        chart, less = cells.book(cells.FEES, {"xl/charts/chart1.xml": "<c/>"}), cells.book(cells.with_(cells.FEES, B7=1799))
        for wish, want in (("水费改一下", ["费用.xlsx 里有 1 格公式没了（B7）", "费用.xlsx 里少了 1 个图表"]), ("图表不要动，只把合计改一下", ["费用.xlsx 里有 1 格公式没了（B7）", "费用.xlsx 里少了 1 个图表"]),
                           ("公式都换成数值，图表删掉", [])):
            self.there("费用.xlsx", chart)
            self.there("新二.bin", less)
            time.sleep(0.5)
            note = self.noted(wish, *self.by_script(copy.format("新二.bin", "费用.xlsx"), f"fix{len(wish)}.py"), "好了。")
            self.assertEqual(self.lines(note, "check"), want, wish)

    def test_what_it_was_is_not_known(self):
        self.there("费用.xlsx", cells.book(cells.FEES))
        time.sleep(1.2)
        with mock.patch.object(native_files, "held_now", lambda *a: []):
            note = self.noted("改一下", *self.by_script("change('费用.xlsx', '<v>1200</v>', '<v>1500</v>')"), "改好了。")
        self.assertEqual(self.files(note)[0], ("费用.xlsx", "命令改的"))
        self.assertEqual(delivery.cells_spoken(note), "费用.xlsx 改之前的样子没有留下，说不出是哪几处。")

    def test_the_phrase(self):
        self.assertEqual({textmod.fixed_phrase(x) for x in ("改了哪几格？", "刚才动了哪几格", "一共改了几格", "你改了哪几段啊", "改了哪几个字")}, {"changes"})
        self.assertEqual([textmod.fixed_phrase(x) for x in ("改了什么", "把改了的格子标黄", "改了哪几个文件")], [None] * 3)
        self.assertEqual(self.sb.phrase("changes")["spoken"], "没有改过的表格和文档。")
        self.there("费用.xlsx", cells.book(cells.FEES))
        self.noted("改一下", self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1500", "B7": "=SUM(B2:B6)*2"}), "改好了。")
        said = "费用.xlsx，动了 2 格。B2，房租，金额，从 1200 改成 1500；B7，合计，金额，公式改了。"
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        self.assertEqual(self.sb.phrase("changes")["spoken"], said)
        self.noted("写句话", self.write("a.md", "a\n"), "写好了。")
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        self.assertEqual(self.sb.phrase("changes")["spoken"], said)  # the last work in which a table became another one
        self.assertEqual(self.sb.phrase("delivery")["spoken"], "1 个文件：a.md。")
        self.noted("看看有几行", *self.by_script("change('费用.xlsx', '没有的', '也没有')"), "七行。")  # it was only saved again
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        self.assertEqual(self.sb.phrase("changes")["spoken"], said)

    def test_many_places_and_many_files(self):
        rows = [["名", "数"]] + [[f"第{i}个", i * 7 % 50] for i in range(60)]
        for n in "甲乙丙丁":
            self.there(f"{n}.xlsx", cells.book(rows))
        some = [self.call("edit_sheet", path=f"{n}.xlsx", cells={f"B{r}": f"x{r}" for r in range(2, 60, 2)}) for n in "甲乙丙丁"]
        note = self.noted("都改一下", *some, "好了。")
        self.assertTrue(all(len(r["told"]["rows"]) <= delivery.CELLS and r["says"] == "改过：动了 29 格" for r in note["files"]))
        self.assertRegex(delivery.cells_spoken(note), r"^甲\.xlsx，动了 29 格。.*乙\.xlsx，.*丙\.xlsx，.*还有 丁\.xlsx。$")
        self.assertLessEqual(max(len(x) for x in delivery.told(note).split("\n")), 200)

    def test_what_the_model_reads_of_the_changes(self):
        self.there("费用.xlsx", cells.book(cells.FEES))
        self.noted("改一下", self.call("edit_sheet", path="费用.xlsx", cells={"B2": "1500"}), "改好了。")
        said = self.sb.control_request(self.line, "session_diffs", {})["message"]
        self.assertRegex(said, r"费用\.xlsx \(edit\)\n动了 1 格：\n- B2（房租，金额）：1200 → 1500\n---? ")


class OtherEngineTests(Case):
    """Claude Code and Codex write with tools of their own."""
    engine = "claude"

    def did(self, name: str, ok: bool = True, output: str = "", do=lambda: None, **given) -> None:
        line, self.n = self.sb.lines[self.line], getattr(self, "n", 0) + 1
        line.on_session("tool", {"id": f"t{self.n}", "name": name, "input": given})
        do()
        line.on_session("tool_result", {"id": f"t{self.n}", "name": name, "ok": ok, "output": output, "duration_ms": 5})

    def test_its_own_tools(self):
        (self.work / "旧.md").write_text("待补充\n", "utf-8")
        self.sb.say(self.line, "写两个文件，存成 名单.xlsx")
        self.did("Write", file_path=str(self.work / "新.md"), content="x", do=lambda: (self.work / "新.md").write_text("日期：[请填写日期]", "utf-8"))
        self.did("Edit", file_path=str(self.work / "旧.md"), do=lambda: (self.work / "旧.md").write_text("待补充，待核实\n", "utf-8"))
        self.did("Edit", ok=False, output="<tool_use_error>String to replace not found in file.</tool_use_error>", file_path=str(self.work / "别的.md"))
        self.did("Read", ok=False, output="<tool_use_error>File does not exist.</tool_use_error>", file_path=str(self.work / "想象的.md"))
        self.sb.lines[self.line].session.answers("写好了，参考 https://nowhere.example/a/b 。")
        self.assertTrue(until(lambda: self.notes))
        note = self.notes[-1]
        self.assertEqual(self.files(note), [("新.md", "新建"), ("旧.md", "改过")])
        self.assertEqual(self.lines(note, "undone"), ["没改成：别的.md（要改的那一段没有找到）", "没有做：名单.xlsx"])
        self.assertEqual(self.lines(note, "check"), ["新.md 里还有 “[请填写日期]”"])  # what stood in a file before is not known; nor all that its tools brought

    def test_a_file_of_its_own_that_a_command_moved(self):
        new, there = self.work / "周报.md", self.work / "归档" / "周报.md"
        there.parent.mkdir()
        self.sb.say(self.line, "写份周报，放进归档")
        self.did("Write", file_path=str(new), content="x", do=lambda: new.write_text("x", "utf-8"))
        self.did("Write", file_path=str(self.work / "gen.py"), content="x", do=lambda: (self.work / "gen.py").write_text("x", "utf-8"))
        self.did("Bash", command="mv 周报.md 归档/ && rm gen.py", do=lambda: (os.rename(new, there), os.unlink(self.work / "gen.py")))
        self.did("Bash", ok=False, output="退出码 1", command="\"C:\\Program Files\\PowerShell\\7\\pwsh.exe\" -Command 'rg -n 青禾 .'")
        self.sb.lines[self.line].session.answers("写好了。")
        self.assertTrue(until(lambda: self.notes))
        self.assertEqual([(Path(r["path"]), r["says"]) for r in self.notes[-1]["files"]], [(there, "新建")])
        self.assertEqual(self.lines(self.notes[-1], "undone"), [])  # a search that finds nothing is no failure

    def test_a_patch_that_renames(self):
        """Codex writes the file anew under its new name and deletes the old one."""
        old, new, gone, mine, mine2 = (self.work / n for n in ("名单.md", "通讯录.md", "旧稿.md", "草稿.md", "定稿.md"))
        for p in (old, gone):
            p.write_text("待补充\n", "utf-8")

        def patched(was, now):
            now.write_text("x\n", "utf-8")
            os.unlink(was)
        self.sb.say(self.line, "旧稿删掉，名单改名叫通讯录，再写一份")
        self.did("Edit", file_path="名单.md、旧稿.md", files=[str(old), str(gone), str(new)], renamed={str(new): str(old)}, do=lambda: (patched(old, new), os.unlink(gone)))
        self.did("Edit", file_path="草稿.md", files=[str(mine)], do=lambda: mine.write_text("x\n", "utf-8"))
        self.did("Edit", file_path="草稿.md", files=[str(mine), str(mine2)], renamed={str(mine2): str(mine)}, do=lambda: patched(mine, mine2))
        self.sb.lines[self.line].session.answers("好了。")
        self.assertTrue(until(lambda: self.notes))
        self.assertEqual(sorted(self.files(self.notes[-1])), [("定稿.md", "新建"), ("旧稿.md", "删掉了"), ("通讯录.md", "改过，原来叫 名单.md")])

    def test_looked_up_before_the_engine_changed(self):
        """What another engine's tools have brought is not all known: nothing is said of addresses then."""
        self.sb.say(self.line, "查一下")
        self.did("WebFetch", url="https://qinghe.example", output="…")
        self.sb.lines[self.line].session.answers("见 https://qinghe.example/2026/about 。")
        self.assertTrue(until(lambda: self.notes))
        turn = {"id": "t", "timestamp": time.time(), "user": "写下来", "assistant": "见 https://qinghe.example/2026/about 。", "status": "ok",
                "tools": [{"id": "c", "name": "web_search", "input": {"query": "x"}, "ok": True, "output": "1"}]}
        every = [*self.sb.lines[self.line].store.turns, turn]
        self.assertEqual(self.lines(delivery.made_out([turn], every, [], str(self.work), lambda n: None), "check"), [])
        self.assertEqual(len(self.lines(delivery.made_out([turn], [turn], [], str(self.work), lambda n: None), "check")), 1)


class UndoneTests(Case):
    def undone(self, text: str, *script) -> list[str]:
        return self.lines(self.noted(text, *script), "undone")

    def test_files_it_could_not_read(self):
        (self.work / "坏.docx").write_bytes(documents.made(self.work / "坏.docx", "# 合同\n甲方")[:700])
        self.assertEqual(self.undone("看看 坏.docx 和 走了.xlsx", self.call("read_file", path="坏.docx"), self.call("read_file", path="走了.xlsx"),
                                     self.call("read_file", path="猜的.md"), "看不了。"), ["没读成：坏.docx（读不成文字：不是文本文件）", "没找到：走了.xlsx"])
        (self.work / "走了.xlsx").write_text("a", "utf-8")
        self.assertEqual(self.undone("再看 走了.xlsx", self.call("read_file", path="走了.xls"), self.call("read_file", path="走了.xlsx"), "看了。"), [])

    def test_found_in_another_place(self):
        """The first way did not lead there; the second did."""
        (self.work / "资料").mkdir()
        (self.work / "资料" / "报价.md").write_text("甲\n", "utf-8")
        (self.work / "合同.docx").write_bytes(documents.made(Path("合同.docx"), "# 合同\n甲方：陈一\n"))
        wrong, right = self.call("read_file", path="报价.md"), self.call("read_file", path="资料/报价.md")
        self.assertEqual(self.undone("报价.md 里写了什么", wrong, right, "一个字。"), [])
        self.assertEqual(self.undone("报价.md 里写了什么", wrong, self.call("search_files", pattern="甲"), "一个字。"), [])
        self.assertEqual(self.undone("报价.md 里写了什么", wrong, self.call("run_shell", command="type 资料\\报价.md", shell="cmd"), "一个字。"), [])
        self.assertEqual(self.undone("把 合同.md 里的甲方改成李四", self.call("edit_file", path="合同.md", old_text="陈一", new_text="李四"),
                                     self.call("edit_file", path="合同.docx", old_text="陈一", new_text="李四"), "改好了。"), ["没找到：合同.md"])  # it took another one: that is to be known
        self.assertEqual(self.undone("改一下", self.call("edit_file", path="猜的.md", old_text="a", new_text="b"), self.write("改.md", "x\n"), "好了。"), [])  # a name that it only thought of
        desk = self.tmp / "桌面"
        (desk / "表格").mkdir(parents=True)
        (desk / "表格" / "明细.xlsx").write_bytes(b"x")
        with mock.patch.object(delivery, "known", lambda: [str(desk)]):
            for said, told in (("看看 表格 里的 明细.xlsx，写个说明", []), ("看看 明细.xlsx，写个说明", ["没找到：明细.xlsx"])):  # one that nobody has spoken of is not looked into
                self.assertEqual(self.undone(said, self.write("说明.md", f"{said}\n"), "写好了。"), told)
        for said in ("把所有的.docx 合成一份", "只看 合同.docx 的开头，1.jpg-9.jpg 不管", "每人一份，命名为 姓名.docx", "写份通知，不要存成 通知.pdf"):
            self.assertEqual(self.undone(said, self.call("list_dir"), self.write("新.docx", f"{said}\n"), "好了。"), [], said)

    def test_made_good_in_another_way(self):
        pdf_ = self.write("方案.pdf", "# 方案\n")
        self.assertEqual(self.undone("写份方案，存成 方案.pdf", pdf_, self.write("方案.docx", "# 方案\n"), "只能先给 Word。"), ["没写成：方案.pdf（PDF 不能直接做）"])
        (self.work / "src.bin").write_bytes(test_pdf.made([(10, 10, "plan")]))
        self.assertEqual(self.undone("写份方案，存成 方案.pdf", pdf_, self.call("run_shell", command="echo x>方案.pdf", shell="cmd"), "好了。"), ["没写成：方案.pdf（PDF 不能直接做）"])  # that is none
        self.assertEqual(self.undone("写份方案，存成 方案.pdf", pdf_, self.call("run_shell", command="copy /y src.bin 方案.pdf", shell="cmd"), "好了。"), [])
        (self.work / "表.md").write_text("a\n", "utf-8")
        time.sleep(0.5)
        self.assertEqual(self.undone("a 换成 b", self.call("edit_file", path="表.md", old_text="没有", new_text="b"), self.call("run_shell", command="echo b>表.md", shell="cmd"), "换好了。"), [])
        (self.work / "旧通知.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\0" * 600)
        old = self.call("read_file", path="旧通知.doc")
        self.assertEqual(self.undone("看看 旧通知.doc", old, "读不了。"), ["没读成：旧通知.doc（是旧格式，读不了）"])
        self.assertEqual(self.undone("看看 旧通知.doc", old, self.call("run_shell", command="copy 方案.docx 旧通知转换.docx", shell="cmd"), self.call("read_file", path="旧通知转换.docx"), "放假。"), [])
        self.assertEqual(self.undone("把 表.md 改名叫 表二.md", self.call("move_files", path=".", rules=[{"files": "没有.md", "to": "x"}]), self.call("run_shell", command="ren 表.md 表二.md", shell="cmd"), "好了。"), [])
        run = self.call("run_shell", command="ffmpeg -i 一.mov 一.mp4")
        with mock.patch.object(native_files, "run_command", lambda cmd, *a: (0, "", "") if "二" in cmd else (1, "Error", "")):
            self.assertEqual(self.undone("转成 mp4", run, self.call("run_shell", command="ffmpeg -i 二.mov 二.mp4"), "转好了。"), ["命令没跑成：ffmpeg -i 一.mov 一.mp4"])  # one of the two

    def test_it_had_asked_back(self):
        self.noted("写一份入职登记表模板", "要哪几栏？")
        self.assertEqual(self.lines(self.noted("姓名和电话", self.write("入职.docx", "姓名：[姓名]\n\n电话：[电话]\n"), "做好了。"), "check"), [])  # it is the form that you wanted then

    def test_questions_that_nobody_answered(self):
        self.sb.emit = lambda k, d: self.events.append((k, d))
        self.sb.patience = 0.05
        ask = {"question": "发给张三还是李四？", "options": ["张三", "李四"]}
        with mock.patch.object(native_files, "run_command", lambda *a: (self.sb.control_request(self.line, "ask_user", ask), (0, "", ""))[1]):
            note = self.noted("写封邮件", self.call("run_shell", command="echo 1"), self.write("邮件.md", "张三：\n"), "写好了。")
            self.assertEqual((self.lines(note, "undone"), self.lines(note, "check")), ([], ["没等到你回答，它自己定的：发给张三还是李四？"]))
            self.assertEqual(note["check"][0]["call"], self.store.turns[-1]["tools"][0]["id"])
            self.sb.emit = lambda k, d: (self.events.append((k, d)), k == "ask" and self.sb.answer(d["request"], True, picked=[1]))
            self.sb.patience = 5
            self.assertEqual(self.lines(self.noted("写封邮件", self.call("run_shell", command="echo 1"), self.write("邮件二.md", "李四：\n"), "写好了。"), "check"), [])

    def test_the_picture_of_the_whiteboard(self):
        """Its words stand in the message already."""
        board = Path(delivery.paths.BOARDS_DIR) / "x-1.txt"
        board.parent.mkdir(parents=True, exist_ok=True)
        board.write_text("先写提纲\n", "utf-8")
        self.assertEqual(self.undone(attachments.with_attachments("看看白板", [str(board)]), self.write("提纲.md", "x\n"), "写好了。"), [])

    def test_attachments_that_it_never_opened(self):
        for n in ("一.txt", "二.txt", "三.txt"):
            (self.work / n).write_text("x\n", "utf-8")
        said = attachments.with_attachments("总结这三个文件", [str(self.work / n) for n in ("一.txt", "二.txt", "三.txt")])
        self.assertEqual(self.undone(said, self.call("read_file", path=str(self.work / "一.txt")), "总结好了。"), ["没看：二.txt、三.txt"])
        self.assertEqual(self.undone(said, "你想要多长的？"), [])  # it asks first
        self.assertEqual(self.undone(said, self.write("小结.md", "x\n"), "写了开头。你要我用哪一种格式？"), [])
        self.assertEqual(self.undone(said, self.write("小结二.md", "x\n"), "总结好了。\n\n要不要我再转成 PDF？"), ["没看：二.txt、三.txt"])  # it only offers more
        self.assertEqual(self.undone(said, self.call("run_shell", command="type *.txt", shell="cmd"), "总结好了。"), [])  # a command may have read them all

    def test_files_that_you_named(self):
        (self.work / "会议纪要.docx").write_bytes(documents.made(Path("会议纪要.docx"), "# 纪要\n"))
        (self.work / "资料").mkdir()
        (self.work / "资料" / "深.md").write_text("x\n", "utf-8")
        look, both = self.call("list_dir"), "把会议纪要.docx 和附录.docx 合成一份 全部.docx，参考资料里的深.md"
        self.assertEqual(self.undone(both, look, self.call("read_file", path="资料/深.md"), self.write("全部.docx", "# 全部\n"), "只有一份。"), ["没找到：附录.docx"])
        self.assertEqual(self.undone(both, look, "没有附录.docx，它在哪？"), [])  # it asks: the work is not over
        (self.work / "a.txt").write_text("x\n", "utf-8")
        def move(**how):
            return self.call("move_files", path=".", rules=[{"files": "a.txt", **how}])
        self.assertEqual(self.undone("把 a.txt 改名叫 b.txt", move(name="b"), "改好了。"), ["没成：整理文件", "没有做：b.txt"])
        self.assertEqual(self.undone("把 a.txt 改名叫 b.txt", move(name="b"), move(rename="b"), "改好了。"), [])
        self.assertEqual(self.undone("附录.docx 这个名字好不好", "好。"), [])  # only talk
        make = self.write("新的.md", "x\n")
        self.assertEqual(self.undone("看看 https://a.cn/附录.docx 和 *.pdf", look, make, "写了。"), [])
        self.assertEqual(self.undone("深.md 不用动，另外写一份", make, "写了。"), [])  # further down, where it did not go
        self.assertEqual(self.undone(f"照着 {self.work / '资料' / '深.md'} 写", make, "写了。"), [])
        self.assertEqual(self.undone("把附录.docx 整理一下", make, self.write("a.py", "open('D:/x/附录.docx')\n"), "写了。"), [])  # it went through a program
        self.assertEqual(self.undone("docx 和 doc 有什么不同，比如 a.docx", look, "都是 Word 的。"), [])
        self.assertEqual(self.undone("新建一个 小结.docx", make, "写了。"), ["没有做：小结.docx"])

    def test_what_you_said_no_to(self):
        for n in ("旧.md", "老.md"):
            (self.work / n).write_text("x", "utf-8")
        time.sleep(0.5)  # they are not of the command
        old, older = (self.call("run_shell", command=f"Remove-Item {n}") for n in ("旧.md", "老.md"))
        self.answered(False)
        (one,) = self.undone("删掉旧的", old, "没有删。")
        self.assertTrue(one.startswith("你没同意：运行：Remove-Item 旧.md（") and one.endswith("）"), one)

        def yes_then(kind, data):
            self.events.append((kind, data))
            if kind == "ask":
                self.sb.answer(data["request"], self.n > 0, text="" if self.n else "只删老的")
                self.n += 1
        self.n, self.sb.emit = 0, yes_then
        note = self.noted("删掉", old, older, "删好了。")
        self.assertEqual((self.lines(note, "undone"), self.files(note)), ([], [("老.md", "删掉了")]))  # it asked again, as you wanted it
        self.assertFalse(note["files"][0]["there"])
        self.n = 0
        self.assertEqual(len(self.undone("再删", old, "没有删。")), 1)
        self.answered(False)
        (one,) = self.undone("改一下", self.call("edit_file", path="旧.md", old_text="x", new_text="y"), "没有改。")  # told once, not as a write that failed too
        self.assertTrue(one.startswith("你没同意："), one)

    def test_forbidden_and_unanswered(self):
        self.sb.cfg.permissions["background_job"] = "deny"
        line = self.sb.lines[self.line]
        self.store.begin_turn("跑起来")
        line.turn_log.append({"turn": self.store.turns[-1]["id"], "text": "", "files": set()})
        self.assertFalse(self.sb.gate(self.line, "background_job", "我想在后台运行：npm run dev，输出记到日志。可以吗？", "npm run dev")[0])
        self.sb.emit = lambda k, d: None
        self.sb.patience = 0.05
        self.assertFalse(self.sb.gate(self.line, "native_shell", "要运行：del x（删除），可以吗？", "del x")[0])
        self.store.finish_turn(self.store.turns[-1]["id"], "没有做。")
        self.assertEqual(self.lines(self.sb._note_of(line, self.store.turns[-1]["id"])[1], "undone"), ["权限里禁止：在后台运行：npm run dev，输出记到日志", "没等到你答复：运行：del x（删除）"])

    def test_writes_that_failed(self):
        (self.work / "表.md").write_text("a\n", "utf-8")
        self.assertEqual(self.undone("改一下", self.call("edit_file", path="表.md", old_text="没有的", new_text="b"), "没找到。"), ["没改成：表.md（要改的那一段没有找到）"])
        bad = self.call("edit_file", path="表.md", old_text="没有的", new_text="b")
        self.assertEqual(len(self.undone("改一下", bad, bad, "没找到。")), 1)
        self.assertEqual(self.undone("再改", self.call("edit_file", path="表.md", old_text="没有的", new_text="b"), self.call("edit_file", path="表.md", old_text="a", new_text="b"), "好了。"), [])

    def test_commands_that_failed(self):
        bad, good = self.call("run_shell", command="python gone.py", shell="cmd"), self.call("run_shell", command='python -c "print(1)"', shell="cmd")
        with mock.patch.object(native_files, "run_command", lambda cmd, *a: (0, "1", "") if "print" in cmd else (1, "没有这个命令", "")):
            self.assertEqual(self.undone("跑一下", bad, "没跑成。"), ["命令没跑成：python gone.py"])
            self.assertEqual(self.undone("跑一下", self.write("a.md", "x\n"), bad, "没跑成。"), ["命令没跑成：python gone.py"])
            self.assertEqual(self.undone("跑一下", self.write("b.md", "x\n"), bad, good, "好了。"), ["命令没跑成：python gone.py"])  # that was another program
            self.assertEqual(self.undone("跑一下", bad, self.write("b2.md", "x\n"), "好了。"), ["命令没跑成：python gone.py"])  # and that no file of it
            for then, told in (((self.call("read_file", path="b.md"),), 0), ((self.write("图/a.md", "x\n"),), 0), ((), 1), ((self.call("todo_write", todos=[{"content": "画", "status": "completed"}]),), 1)):
                self.assertEqual(len(self.undone("画图", self.call("run_shell", command="attrib +r 图"), *then, "好了。")), told, then)  # no program of any weight, and the work went on
            for one, next_, told in (("python 画图.py", "python 画图2.py print", 0), ("node 转换.js", "node 转换_new.js print", 0), ("python 画图.py", "python 统计.py print", 1), ("ffmpeg 一.x", "ffmpeg 一2.x print", 1)):
                self.assertEqual(len(self.undone("跑一下", self.call("run_shell", command=one), self.call("run_shell", command=next_), "好了。")), told, next_)  # the next version of a script
            self.assertEqual(self.undone("跑一下", self.call("run_shell", command='python -c "import x"', shell="cmd"), good, "好了。"), [])  # the next try
            self.assertEqual(self.undone("转成 PDF", self.call("run_shell", command="soffice --convert-to pdf 周报.pdf", shell="cmd"), "没转成。"), ["命令没跑成：soffice --convert-to pdf 周报.pdf"])
        with mock.patch.object(native_files, "run_command", lambda cmd, *a: (1, "'pandoc' 不是内部或外部命令，也不是可运行的程序", "")):
            other = self.call("run_shell", command="pandoc 周报.md", shell="cmd")
            self.assertEqual(self.undone("写一份", other, self.write("周报.docx", "x\n"), "写好了。"), ["命令没跑成：pandoc 周报.md"])  # what it names is not there
            (self.work / "周报.md").write_text("x\n", "utf-8")
            self.assertEqual(self.undone("写一份", other, self.write("周报二.docx", "x\n"), "写好了。"), [])  # it went another way
            self.assertEqual(self.undone("写一份", self.write("周报三.docx", "x\n"), other, "没转成。"), ["命令没跑成：pandoc 周报.md"])
        with mock.patch.object(native_files, "run_command", lambda cmd, *a: (0, "1", "") if "conv2" in cmd else (1, "没有这个命令", "")):
            time.sleep(0.5)
            self.assertEqual(self.undone("转一下", self.call("run_shell", command="python conv.py https://a.cn/a.pdf *.pdf"), self.call("run_shell", command="python conv2.py"), "好了。"), [])  # no name of a file of yours
            self.assertEqual(self.undone("转一下", self.call("run_shell", command="python conv.py 甲.pdf"), self.call("run_shell", command="python conv2.py"), "好了。"), ["命令没跑成：python conv.py 甲.pdf"])
        with mock.patch.object(native_files, "run_command", lambda cmd, *a: (1, "", "timeout")):
            self.assertEqual(self.undone("跑一下", self.write("c.md", "x\n"), bad, "没跑完。"), ["命令没跑完：python gone.py"])
        for code, told in ((3, []), (16, ["命令没跑成：robocopy a b"])):
            with mock.patch.object(native_files, "run_command", lambda cmd, *a: (code, "copied", "")):
                self.assertEqual(self.undone("拷一下", self.write("d.md", f"{code}\n"), self.call("run_shell", command="robocopy a b", shell="cmd"), "好了。"), told)

    def test_steps_and_names(self):
        steps = [{"content": "写周报", "status": "completed"}, {"content": "做图表", "status": "pending"}]
        self.assertEqual(self.undone("做周报，存成 周报.md 和图表", self.call("todo_write", todos=steps), self.write("周报.md", "x\n"), "周报好了。"), ["步骤单上没勾：做图表"])
        self.assertEqual(self.undone("再做一份，命名为“季报.docx”", self.write("季报初稿.md", "x\n"), "写了初稿。"), ["没有做：季报.docx"])
        self.assertEqual(self.undone("再做一份，命名为“季报.docx”", "用哪个月的数据？"), [])
        self.assertEqual(self.undone("把结果存成 年报.md", self.write("2026年报.md", "x\n"), "好了。"), [])
        self.assertEqual(self.undone("把结果存成 我们部门的年报二.md", self.write("年报二.md", "x\n"), "好了。"), [])

    def test_jobs(self):
        with mock.patch.object(jobs.Jobs, "list", lambda s: self.ran):
            j = jobs.Job("ab12", "python render.py", str(self.work), self.line, "渲染视频", 1, "", time.time() + 60)
            self.ran = [j]
            self.assertEqual(self.undone("渲染", self.write("render.py", "open('片子.mp4', 'w')\n"), "在后台跑了。"), ["还在后台跑：渲染视频"])
            j.started = float(self.store.turns[-1]["timestamp"]) + 0.01
            (self.work / "片子.mp4").write_bytes(b"mp4")
            j.state, j.ended = "done", time.time()
            before = len(self.notes)
            self.sb.on_job_change(j)
            self.assertTrue(until(lambda: len(self.notes) > before))
            self.assertEqual((self.files(self.notes[-1]), self.lines(self.notes[-1], "undone")), ([("片子.mp4", "命令做的"), ("render.py", "新建")], []))
            before = len(self.notes)
            self.assertEqual(self.undone("谢谢", "不客气。"), [])  # the job is of the turn before

    def test_a_job_and_what_you_ask_for_meanwhile(self):
        """What a later turn writes while it runs is of that turn; and no key stands in the note."""
        with mock.patch.object(jobs.Jobs, "list", lambda s: self.ran):
            self.ran = []
            self.noted("开个预览", self.write("看.html", "<p>x</p>"), "开了。")
            turn = self.store.turns[-1]
            j = jobs.Job("ab13", "set K=sk-0123456789abcdef0123456789& serve", str(self.work), self.line, "", 1, "", time.time(), turn=turn["id"])
            self.ran = [j]
            time.sleep(0.5)
            note = self.noted("写份周报", self.write("周报.md", "x\n"), "写好了。")
            self.assertEqual((self.files(note), self.lines(note, "undone")), ([("周报.md", "新建")], []))
            before = len(self.notes)
            self.sb.on_job_change(j)
            self.sb._note_soon(self.sb.lines[self.line], turn["id"])
            self.assertTrue(until(lambda: len(self.notes) > before))
            note = self.notes[-1]
            self.assertEqual(self.files(note), [("看.html", "新建")])
            self.assertEqual(len(self.lines(note, "undone")), 1)
            self.assertNotIn("0123456789", self.lines(note, "undone")[0])

    def test_whose_job_it_is(self):
        """Of the turn that started it; when that was taken back, the turn before gets no note of it."""
        start = {"command": "echo x", "note": "渲染视频"}
        self.turn("你好", "你好。")
        with mock.patch.object(native_files, "run_command", lambda *a: (self.sb.control_request(self.line, "run_in_background", start), (0, "", ""))[1]):
            self.noted("后台跑一下", self.write("a.md", "1\n"), self.call("run_shell", command="echo 1"), "在后台跑了。")
        (j,) = self.sb.jobs.list()
        self.assertEqual(j.turn, self.store.turns[-1]["id"])
        self.assertTrue(until(lambda: j.state == "done"))
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        self.assertTrue(self.sb.rewind(self.line, steps=1)["ok"])
        before, j.state = len(self.notes), "failed"
        self.sb.on_job_change(j)
        time.sleep(0.3)
        self.assertEqual((len(self.notes), self.store.turns[-1]["user"], self.store.turns[-1].get("note")), (before, "你好", None))

    def test_a_job_that_is_known_no_more(self):
        """The service was started again: what stood there as still running is worked out anew when you open the conversation."""
        with mock.patch.object(jobs.Jobs, "list", lambda s: self.ran):
            self.ran = [jobs.Job("ab14", "render", str(self.work), self.line, "渲染视频", 1, "", time.time() + 60)]
            self.noted("渲染", self.write("render.py", "x\n"), "在后台跑了。")
            self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
            self.assertEqual(self.lines(self.store.turns[-1]["note"], "undone"), ["还在后台跑：渲染视频"])
            before, self.ran = len(self.notes), []
            self.assertTrue(self.sb.select_chat(self.line)["ok"])
            self.assertTrue(until(lambda: len(self.notes) > before))
            self.assertTrue(until(lambda: not self.store.turns[-1]["note"]["undone"]))


class CheckTests(Case):
    def check(self, text: str, *script) -> list[str]:
        return self.lines(self.noted(text, *script), "check")

    def test_blanks(self):
        words = "# 合同\n甲方：[公司名称]\n金额：待补充\n税号：待补充\n【项目背景】见[公司官网](https://a.example)\n"
        self.assertEqual(self.check("写份合同", self.write("合同.md", words), "写好了。"), ["合同.md 里还有 “待补充” 2 处、“[公司名称]”"])
        self.assertEqual(self.check("写份合同模板", self.write("合同二.md", words), "写好了。"), [])  # a form has blanks
        (self.work / "稿.md").write_text("日期：待确认\n", "utf-8")
        self.assertEqual(self.check("改一下稿子", self.call("edit_file", path="稿.md", old_text="日期", new_text="交稿日期"), "改好了。"), [])  # it was there before
        self.assertEqual(self.check("补一段", self.call("edit_file", path="稿.md", old_text="交稿日期", new_text="地点：待确认\n交稿日期"), "改好了。"), ["稿.md 里还有 “待确认”"])
        with mock.patch.object(delivery, "LOOKED_INTO", 3):
            self.assertEqual(self.check("写份合同", self.write("合同三.md", words), "写好了。"), [])
        self.assertEqual(self.check("照稿子写一份", self.call("read_file", path="稿.md"), self.write("新稿.md", "日期：待确认\n"), "写好了。"), [])
        for n in ("记录.md", "通知.md"):
            (self.work / n).write_text("开头\n" * 900 + "地点：待核实\n" + "结尾\n" * 900, "utf-8")
        self.assertEqual(self.check("照 记录.md 写个摘要", self.call("read_file", path="记录.md"), self.write("摘要.md", "地点：待核实\n"), "写好了。"), [])
        self.assertEqual(self.check("把 通知.md 放进归档", self.call("run_shell", command="mkdir 归档 & move 通知.md 归档", shell="cmd"), "放好了。"), [])  # only moved

    def test_what_only_looks_like_a_blank(self):
        for name, words in (("公告.md", "[时间] 周三下午\n[地点] 三楼\n单价 [元]\n```\nTODO: x\n【请填写】\n```\n用 `[姓名]` 表示\n"), ("抽奖.html", "<script>const 奖品 = {数量: 3}; // TODO: x\n</script><p>待确认</p>"),
                            ("进度.csv", "事项,状态\n合同,待确认\n发票,待定\n"), ("教程.docx", "# VLOOKUP\n\n找不到时显示 #N/A，用 IFERROR 包起来。\n"), ("报价.md", "长 XX 厘米待定的\n")):
            self.assertEqual(self.check("写一份", self.write(name, words), "写好了。"), [], name)
        self.assertEqual([list(delivery._blanks("甲方：<名称>\n[姓名]\n[时间] 周三\n[地点]：三楼\n", ext)) for ext in (".md", ".html")], [["<名称>", "[姓名]"], ["[姓名]"]])
        for name, words in (("联系表.csv", "姓名,电话\n陈一,待补充\n"), ("主页.html", "<p>待补充</p>")):
            self.assertEqual(self.check("写一份", self.write(name, words), "写好了。"), [f"{name} 里还有 “待补充”"])
        (self.work / "租房.docx").write_bytes(documents.made(Path("租房.docx"), "# 合同\n\n姓名：【请填写】\n"))
        time.sleep(0.5)
        self.assertEqual(self.check("备份一下 租房.docx", self.call("run_shell", command="copy 租房.docx 备份.docx", shell="cmd"), "备份好了。"), [])  # it is your own form
        time.sleep(0.5)
        self.assertEqual(self.check("写份合同", self.write("make.py", "'姓名：【请填写】'\n"), self.call("run_shell", command="copy 租房.docx 新合同.docx", shell="cmd"), "写好了。"), ["新合同.docx 里还有 “【请填写】”"])

    def test_cells_that_came_out_wrong(self):
        self.assertEqual(self.check("做个表", self.write("表.csv", "a,b\n#DIV/0!,#DIV/0!\n#REF!,1\n"), "做好了。"), ["表.csv 里有 3 格算错了（#DIV/0!、#REF!）"])
        self.assertEqual(delivery._wrong('| 1 | #N/A |\n公式：C2 =IFNA(VLOOKUP(A2,B:C,2,0),"#N/A")；C3 =SUM(#REF!)\n'), ["#N/A", "#REF!"])  # not the words that a formula shows

    def test_words_that_were_recognized(self):
        (self.work / "发票.jpg").write_bytes(b"\xff\xd8\xff")
        self.sb.lines[self.line].session.toolbox.eyes = lambda: False
        with mock.patch.object(pdf, "recognised", lambda p: "金额 1,280.50"):
            self.assertEqual(self.check("多少钱", self.call("read_file", path="发票.jpg"), "1280.50 元。"), ["发票.jpg 的字是电脑认出来的，数字可能有错"])

    def test_read_in_part(self):
        (self.work / "长.txt").write_text("\n".join(f"第 {i} 条" for i in range(1, 1001)), "utf-8")
        part = self.call("read_file", path="长.txt", start_line=1, end_line=100)
        self.assertEqual(self.check("总结 长.txt", part, "总结好了。"), ["长.txt 只读了第 1–100 行，共 1000 行"])
        self.assertEqual(self.check("接着看完", self.call("read_file", path="长.txt", start_line=101), "看完了。"), [])  # with what it has read before
        for n, (text, told, *more) in enumerate((("看前 100 行", 0), ("看看", 1), ("看看", 0, self.call("run_shell", command="python -c 1 长.txt", shell="cmd")), ("找找有没有合同", 0, self.call("search_files", pattern="合同")))):
            (self.work / f"长{n}.txt").write_text("\n".join(f"第 {i} 条" for i in range(1, 1001)), "utf-8")
            with mock.patch.object(native_files, "run_command", lambda *a: (0, "", "")):
                self.assertEqual(len(self.check(text, self.call("read_file", path=f"长{n}.txt", start_line=1, end_line=100), *more, "好了。")), told, text)

    def test_addresses_that_nobody_brought(self):
        found = {"ok": True, "message": "1. 新闻 https://news.example/2026/a\n" + "x" * 9000 + "\nhttps://deep.example/in/the/middle\n" + "y" * 9000}
        with mock.patch("voiceclaude.web_search.search", lambda *a, **k: found):
            self.assertEqual(self.check("查一下 https://mine.example/page", self.call("web_search", query="新闻"),
                                        "见 https://news.example/2026/a 、https://news.example/2026/a?from=share 、https://deep.example/in/the/middle/ 、https://mine.example/page#x 、https://news.example ，还有 https://made.example/up/1。"),
                             ["这个网址不是查到的：made.example/up/1"])
        self.assertEqual(self.check("DeepSeek 的文档在哪", "在 https://docs.example/zh/ 。"), [])  # only talk
        for words, told in (("见 https://made.example/up/2 。", 1), ("本机 http://localhost:80/a 、http://127.0.0.1:8080/b 、https://api.example.com/v1 。", 0)):
            self.assertEqual(len(self.check("写份报告", self.write("报告.docx", f"# 报告\n\n{words}\n"), "写好了。")), told, words)  # nothing was looked up at all
        self.assertEqual(self.check("说明怎么装", self.write("draw.py", "x\n"), self.write("说明.md", "pip install -i https://mirror.test/simple\n"), "写好了。"), [])  # that belongs to the program
        page = {"ok": True, "message": "见 https://a.test/item/%E4%BA%BA/9 和 https://a.test/c?x=1&amp;id=2 ，https://go.test/jump?to=https://b.test/page/3 。"}
        with mock.patch("voiceclaude.web_search.search", lambda *a, **k: page):
            self.assertEqual(self.check("查一下", self.call("web_search", query="人"), self.write("来源.md", "https://a.test/item/人/9\nhttps://a.test/c?x=1&id=2\nhttps://b.test/page/3\n"), "写好了。"), [])
            self.assertEqual(len(self.check("再查", self.call("web_search", query="人"), self.write("来源二.md", "https://a.test/made/up\n"), "写好了。")), 1)  # that it wrote it down itself is no source

    def test_files_it_only_speaks_of(self):
        self.assertEqual(self.check("写个周报", "周报已保存到 `周报.docx`。"), ["回答里说的 周报.docx 没有找到"])
        self.assertEqual(self.check("写个周报", "可以保存成 周报二.docx，要吗？"), [])
        (self.work / "周报三.docx").write_bytes(b"x")
        self.assertEqual(self.check("写个周报", "已保存到 周报三.docx。"), [])
        self.assertEqual(self.check("写个周报", "周报四.docx 里有三部分。"), [])
        (self.work / "旧").mkdir()
        (self.work / "旧" / "周报五.docx").write_bytes(b"x")
        self.assertEqual(self.check("去年的周报在哪", self.call("list_dir", path="旧"), "去年的存在 周报五.docx 里。"), [])
        for said in ("新建文本文档，保存为 网页.html 就行。", "在记事本里写好，保存成 a.bat，双击它。", "系统会生成 日志.txt 文件。"):
            self.assertEqual(self.check("怎么做", said), [], said)


class OneWorkTests(Case):
    def test_what_you_say_meanwhile_does_not_end_it(self):
        """The turns that it takes are one piece of work, with one note."""
        a = self.store.begin_turn("先做一")
        self.store.finish_turn(a, "好，", goes_on=True) if isinstance(a, str) else self.store.finish_turn(a["id"], "好，", goes_on=True)
        first = self.store.turns[-1]["id"]
        self.store.begin_turn("再做二")
        second = self.store.turns[-1]["id"]
        self.assertEqual([t["id"] for t in self.store.work_of(first)], [first, second])
        self.assertEqual([t["id"] for t in self.store.work_of(second)], [first, second])
        self.assertEqual(self.store.work_of("x"), [])


class ToolTests(Case):
    def test_the_tool_the_phrase_and_the_words(self):
        self.assertEqual(self.sb.delivery_note(self.line)["message"], delivery.NOTHING)
        self.noted("写", self.write("周报.md", "待补充\n"), "写好了。")
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        told = self.sb.control_request(self.line, "delivery_note", {})["message"]
        self.assertEqual(told, f"上一件活：\n文件：\n- {self.work / '周报.md'}（新建）\n\n要用户核对：\n- 周报.md 里还有 “待补充”")
        self.assertEqual(textmod.fixed_phrase("做了哪些文件？"), "delivery")
        self.sb.active_id = self.line
        self.assertEqual(self.sb.phrase("delivery")["spoken"], "1 个文件：周报.md。要核对 1 处：周报.md 里还有 “待补充”。")
        self.assertEqual(delivery.spoken({}), delivery.NOTHING)
        row = {"path": "", "says": "", "there": True, "code": False, "list": True, "call": ""}
        self.assertEqual(delivery.told({"files": [{**row, "name": "a", "path": "D:\\a", "says": "新建", "list": False}] * 3, "undone": [], "check": [], "more": 4}, most=2), "文件：\n- D:\\a（新建）\n- D:\\a（新建）\n- …还有 5 个")
        self.assertEqual(delivery.spoken({"files": [{**row, "name": "移动 2 个文件"}, {**row, "name": "删除 3 个文件"}], "undone": [{"text": str(i), "call": ""} for i in range(4)], "check": [], "more": 0}),
                         "移动 2 个文件，删除 3 个文件。没做成 4 件：0；1；2，等等。")
        for docs, code, more, said in ((0, 1, 0, "1 个文件：0.py。"), (1, 8, 0, "1 个文件：0.md，代码和脚本 8 个。"), (6, 0, 0, "6 个文件：0.md、1.md、2.md、3.md 等。"), (0, 8, 50, "8 个文件：0.py、1.py、2.py、3.py 等，另外 50 个。")):
            files = [{**row, "name": f"{i}.{ext}", "says": "新建", "code": ext == "py", "list": False} for n, ext in ((docs, "md"), (code, "py")) for i in range(n)]
            self.assertEqual(delivery.spoken({"files": files, "undone": [], "check": [], "more": more}), said)

    def test_what_was_left_the_time_before(self):
        """"把没做成的补上": the model asks for the note when it has only looked around in this work."""
        (self.work / "单.md").write_text("a\n", "utf-8")
        self.noted("把甲方换掉", self.call("edit_file", path="单.md", old_text="没有的", new_text="b"), "没换成。")
        got = []
        with mock.patch.object(native_files, "run_command", lambda *a: (got.append(self.sb.control_request(self.line, "delivery_note", {})["message"]), (0, "", ""))[1]):
            self.noted("把没做成的补上", self.call("run_shell", command="echo 1"), self.call("edit_file", path="单.md", old_text="a", new_text="b"), self.call("run_shell", command="echo 2"), "补上了。")
        self.assertEqual(got, [f"这件活到现在：\n{delivery.NOTHING}\n\n上一件活：\n没做成：\n- 没改成：单.md（要改的那一段没有找到）", f"这件活到现在：\n文件：\n- {self.work / '单.md'}（改过）"])

    def test_written_down_at_once(self):
        """What the window has shown is there after a restart too."""
        self.noted("写", self.write("周报.md", "x\n"), "写好了。")
        self.assertTrue(until(lambda: self.of("delivery")))
        self.assertEqual(self.files(session_store.SessionStore(self.line).turns[-1].get("note") or {}), [("周报.md", "新建")])

    def test_opened_again_meanwhile(self):
        """It was closed for being idle, a job of it ends, and while the note is being worked out you go on: nothing you said may be written over."""
        self.noted("写个周报", self.write("周报.md", "1\n"), "写好了。")
        old, turn, go, begun, real = self.sb.lines[self.line], self.store.turns[-1]["id"], threading.Event(), threading.Event(), delivery.made_out
        self.sb._close_line(old, "闲置太久")

        def slow(*a, **k):
            begun.set()
            go.wait(20)
            return real(*a, **k)
        with mock.patch.object(delivery, "made_out", slow):
            self.sb._note_soon(old, turn)
            self.assertTrue(begun.wait(5))
        self.assertTrue(self.sb.select_chat(self.line)["ok"])
        self.store = self.sb.lines[self.line].store
        self.assertIsNot(self.store, old.store)
        self.noted("再写一个", self.write("第二.md", "2\n"), "好了。")
        self.assertTrue(until(lambda: self.store.turns[-1].get("note")))
        before = len(self.notes)
        go.set()
        self.assertTrue(until(lambda: len(self.notes) > before))
        time.sleep(0.3)
        kept = json.loads(Path(session_store.session_file(self.line)).read_text("utf-8"))["turns"]
        self.assertEqual([(t["user"], [r["name"] for r in t["note"]["files"]]) for t in kept], [("写个周报", ["周报.md"]), ("再写一个", ["第二.md"])])

    def test_while_it_is_at_work(self):
        self.noted("写一", self.write("一.md", "1\n"), "写好了。")
        with mock.patch.object(self.sb.lines[self.line].session.toolbox, "run_for_server", None, create=True):
            seen = []
            real = tc.native_files.run_command
            with mock.patch.object(native_files, "run_command", lambda *a: (seen.append(self.sb.delivery_note(self.line)["message"]), (0, "", ""))[1]):
                self.noted("写二", self.write("二.md", "2\n"), self.call("run_shell", command="echo 1"), "写好了。")
        self.assertIn("二.md（新建）", seen[0])
        self.assertNotIn("一.md", seen[0])


class HelperTests(unittest.TestCase):
    def test_a_shell_around_it(self):
        for whole, inside in (("\"C:\\Program Files\\PowerShell\\7\\pwsh.exe\" -Command 'rg -n x .'", "rg -n x ."), ("bash -lc 'ls -la'", "ls -la"), ('cmd /c "dir /b"', "dir /b"), ("python a.py", "python a.py")):
            self.assertEqual(delivery._bare(whole), inside)
        for c in ("soffice --version", "git status", "git diff --stat", "reg query HKCU\\X", "cmd /c dir", "Get-ChildItem | Out-Null"):
            self.assertTrue(delivery._looks(delivery._bare(c)), c)
        for c in ("git commit -m x", "git push", "reg add HKCU\\X", "cmd /c del x"):
            self.assertFalse(delivery._looks(delivery._bare(c)), c)

    def test_shortened(self):
        self.assertEqual([delivery._brief("字" * n) for n in (48, 49)], ["字" * 48, "字" * 47 + "…"])
        names = [f"{i}.md" for i in range(delivery.NAMED + 1)]
        self.assertEqual([delivery._some(names[:-1]), delivery._some(names)], ["、".join(names[:-1]), "、".join(names[:-1]) + f" 等 {len(names)} 个"])

    def test_what_a_later_turn_is_writing(self):
        """Its own note is not there yet. And the code of a script need not have been kept."""
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            now = time.time()
            for n in ("做出来.txt", "周报.md", "gen.py"):
                Path(t, n).write_text("x", "utf-8")
            one, two = ({"id": i, "timestamp": now - 9, "user": "x", "assistant": "好了。", "status": s, "tools": [], "diffs": d}
                        for i, s, d in (("a", "ok", []), ("b", "running", [{"action": "create", "path": str(Path(t, "周报.md"))}])))
            job, script = jobs.Job("ab15", "x", t, "chat-1", "", 1, "done", now - 8, ended=now + 1), {"action": "create", "path": str(Path(t, "gen.py")), "call": "c"}
            for every, there in (([one, two], ["做出来.txt", "gen.py"]), ([one], ["周报.md", "做出来.txt", "gen.py"])):
                note = delivery.made_out([one], every, [script], t, lambda n: None, [job])
                self.assertEqual(sorted(r["name"] for r in note["files"]), sorted(there))

    def test_a_long_command(self):
        """What has changed meanwhile, others may have written: of a background job only what is new or spoken of."""
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            now, born = time.time(), delivery._born
            for n in ("新的.txt", "旧的.txt", "说到的.txt"):
                Path(t, n).write_text("新" if n == "新的.txt" else "以前的", "utf-8")
            with mock.patch.object(delivery, "_born", lambda st: (now - 900, False) if st.st_size > 4 else born(st)):
                for took, call, there in ((90, "", ["新的.txt", "说到的.txt"]), (90, "c", ["新的.txt", "旧的.txt", "说到的.txt"]), (9, "", ["新的.txt", "旧的.txt", "说到的.txt"])):
                    found = delivery.appeared([delivery.Span(now - took, now + 5, call, "写进 说到的.txt")], [("x", t)], t)
                    self.assertEqual(sorted(Path(p).name for p, _, _ in found), sorted(there), (took, call))

    def test_only_an_offer(self):
        for said, offer in (("写好了。要不要我再做一份 PDF？", True), ("写好了，还需要改什么吗？", False), ("还需要我做别的吗？", True), ("发给谁？", False), ("要我用 Word 还是 PDF？", False), ("写好了。", False)):
            self.assertEqual(delivery._offers(said), offer, said)

    def test_commands_that_only_look(self):
        for c in ("dir", 'dir C:\\x | findstr "a|b"', "Get-ChildItem | Where-Object {$_.Length -gt 3} | Select-Object Name", "$f = Get-Content a.txt; $f.Count", "dir x 2>&1", "type a 2>nul",
                  "echo 1\n\n" * 40 + "dir", "Get-ChildItem | Where-Object { $_.Length -gt 0 } | ForEach-Object { $_.Name }", "if (Test-Path 'a.txt') { 'yes' } else { 'no' }"):
            self.assertTrue(delivery._looks(c), c)
        for c in ("python a.py", "$r = python a.py", "echo hi > a.txt", "dir | python x.py", "", "cd x; make", "echo 1\n\n" * 40 + "make"):
            self.assertFalse(delivery._looks(c), c)
        self.assertEqual([delivery._program(c) for c in ("cd x; python3.11 a.py", "py -X utf8 A.py", "D:\\t\\conv.exe a", '& "C:\\Program Files\\x\\soffice.exe" -h', "python -m pytest tests", 'python -u -c "import x"',
                                                         "npm run build", "npx vitest run", "uv run a.py", "")],
                         [("python", "a.py"), ("python", "a.py"), ("conv", "a"), ("soffice", ""), ("pytest", "tests"), ("python", "-c"), ("npm", "build"), ("vitest", ""), ("a.py", ""), ("", "")])

    def test_forms(self):
        """Blanks are meant to be there in a form that you wanted, not in what was written after one."""
        def form(said):
            return bool(delivery._A_FORM.search(delivery._AFTER.sub(" ", said)))
        for said in ("写一份请假条模板", "用 Word 做一个请假条模板", "照着 a.docx 做一份空白的", "按这个格式出一份范本"):
            self.assertTrue(form(said), said)
        for said in ("照着 租房模板.docx 写一份合同", "按模板写一份", "根据去年的范本写合同", "用公司那个模板写份通知", "写一份合同"):
            self.assertFalse(form(said), said)

    def test_no_test_looks_into_your_folders(self):
        self.assertEqual(delivery.known(), [])

    def test_only_while_it_ran(self):
        """Between two commands others may write; and the search has an end."""
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            Path(t, "a.txt").write_text("x")
            now = time.time()

            def found(*at):
                return [Path(p).name for p, _, _ in delivery.appeared([delivery.Span(now + a, now + b, "c", "") for a, b in at], [("x", t)], t)]
            self.assertEqual((found((-9, -8), (5, 6)), found((-9, -8), (-1, 1))), ([], ["a.txt"]))
            for limit in ("SECONDS", "ENTRIES"):
                with mock.patch.object(delivery, limit, 0):
                    self.assertEqual(found((-1, 1)), [], limit)

    def test_where_many_programs_write(self):
        """In the home folder only what lies in it directly, and after a long command only what somebody has named."""
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            home, desk = Path(t, "home"), Path(t, "home", "桌面")
            (home / "项目").mkdir(parents=True)
            desk.mkdir()
            now = time.time()
            for p in (home / "a.txt", desk / "报告.docx", desk / "别的.docx", home / "项目" / "深.txt"):
                p.write_text("x")
            with mock.patch.object(Path, "home", lambda: home), mock.patch.object(delivery, "known", lambda: [str(desk)]):
                def found(took, words="", command="x"):
                    return sorted(Path(p).name for p, _, _ in delivery.appeared([delivery.Span(now - took, now + 5, "c", words)], [(command, str(home))], str(home)))
                self.assertEqual(found(10), ["a.txt", "别的.docx", "报告.docx", "深.txt"])  # (in a folder that has only just come to be)
                born = delivery._born
                with mock.patch.object(delivery, "_born", lambda st: (now - 900, False) if stat.S_ISDIR(st.st_mode) else born(st)):
                    self.assertEqual(found(10), ["a.txt", "别的.docx", "报告.docx"])
                    self.assertEqual(found(90, "写到 报告.docx"), ["报告.docx"])
                    self.assertEqual(found(10, "放进 项目 了"), ["a.txt", "别的.docx", "报告.docx"])  # the folder is spoken of, the file is not
                    self.assertEqual(found(10, "放进 项目 了：深.txt"), ["a.txt", "别的.docx", "报告.docx", "深.txt"])
                    self.assertEqual(found(10, command=f'python x.py "{home / "项目" / "深.txt"}"'), ["a.txt", "别的.docx", "报告.docx", "深.txt"])
                    self.assertEqual(found(-8), [])


class OpeningTests(unittest.TestCase):
    def test_opened_or_only_shown(self):
        did = []
        with mock.patch.object(os, "startfile", lambda p: did.append(("open", Path(p).name)), create=True), \
                mock.patch.object(subprocess, "Popen", lambda c, **k: did.append(("show", c))):
            for name, folder in (("a.docx", False), ("a.docx", True), ("run.bat", False), ("x.py", False)):
                self.assertEqual(opening.open_file(f"D:\\一 二\\{name}", folder), "")
        self.assertEqual(did, [("open", "a.docx")] + [("show", f'explorer.exe /select,"D:\\一 二\\{n}"') for n in ("a.docx", "run.bat", "x.py")])

        def gone(p):
            raise OSError(2, "系统找不到指定的文件。")
        with mock.patch.object(os, "startfile", gone, create=True):
            self.assertEqual(opening.open_file("D:\\a.docx"), "a.docx 没有打开：系统找不到指定的文件。")


if __name__ == "__main__":
    unittest.main()
