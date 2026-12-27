"""moves.py and undo.py: files moved and renamed by rules. The list is what happens and nothing else, no file is written over or
lost, and all of it can be taken back."""
from __future__ import annotations

import _winapi
import ctypes
import itertools
import json
import os
import random
import re
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import moves, session_store, undo


FROM = int(os.environ.get("VCMV_FROM", 0))  # other numbers for the random rules


class Case(unittest.TestCase):
    """A folder with made-up files; what is in each is the name it began with, so it is known again wherever it goes."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="vcmv-", ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.addCleanup(shutil.rmtree, moves.long(t.name, always=True), ignore_errors=True)  # t cannot reach what lies very deep
        self.top = Path(os.path.realpath(t.name), "下载")
        self.home = self.top.parent / "用户"  # and not the folders of whoever runs this
        known = {"桌面": "Desktop", "文档": "Documents", "下载": "Downloads", "图片": "Pictures", "视频": "Videos", "音乐": "Music"}
        for p in (mock.patch.object(moves, "_LANGUAGE", "zh-CN"),  # 合同 before 协议 on every computer
                  mock.patch.object(moves.paths, "known_folders", return_value={name: self.home / folder for name, folder in known.items()})):
            p.start()
            self.addCleanup(p.stop)
        self.top.mkdir()
        self.store = session_store.SessionStore("s1", path=Path(t.name) / "s" / "s1.json")
        self.turn = self.store.begin_turn("整理")["id"]

    def make(self, *names: str) -> None:
        """name, name|2026-01-31 (changed that day), name/ (a folder)"""
        for n in names:
            n, _, day = n.partition("|")
            p = self.top / n
            if n.endswith("/"):
                p.mkdir(parents=True, exist_ok=True)
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(n.encode("utf-8", "surrogatepass"))
            t = time.mktime(time.strptime(day or "2026-07-01", "%Y-%m-%d"))
            os.utime(p, (t, t))

    def tree(self, top: Path | None = None) -> dict[str, str | None]:
        """path -> what is in the file, None for a folder"""
        out, top = {}, top or self.top
        for up, dirs, names in os.walk(moves.long(top, always=True)):
            rel = os.path.relpath(up, moves.long(top, always=True)).replace("\\", "/").removeprefix(".").lstrip("/")
            out.update({f"{rel}/{d}".lstrip("/"): None for d in dirs})
            for n in names:
                with open(os.path.join(up, n), "rb") as f:
                    out[f"{rel}/{n}".lstrip("/")] = f.read().decode("utf-8", "surrogatepass")
        return out

    def files(self) -> dict[str, str]:
        """where each file is now -> what it began as"""
        return {k: v for k, v in self.tree().items() if v is not None}

    def plan(self, *rules: dict, **how) -> moves.Moves:
        return moves.planned(self.top, list(rules), **how)

    def carry(self, m: moves.Moves, turn: str = "", stop: threading.Event | None = None) -> dict:
        rec = self.store.record_moves(turn or self.turn, m)
        moves.carry_out(m, stop)
        self.store.moves_made(rec, m)
        return rec

    def edit(self, name: str, text: str | None, turn: str = "") -> None:
        """What the engine does when it changes a file."""
        p = self.top / name
        existed, before = undo.snapshot(p)
        p.unlink() if text is None else p.write_text(text, "utf-8")
        self.store.record_file_diff(turn or self.turn, str(p), before, None if text is None else text.encode(), existed=existed)

    def both(self, m: moves.Moves) -> None:
        """It is carried out as it was listed, and taken back to exactly what was there."""
        before = self.tree()
        listed = {os.path.relpath(i.dst, self.top).replace("\\", "/"): os.path.relpath(i.src, self.top).replace("\\", "/") for i in m.items if not i.folder}
        self.carry(m)
        self.assertEqual(m.failed, {})
        after = self.files()
        self.assertEqual(sorted(after.values()), sorted(v for v in before.values() if v is not None))
        self.assertEqual({k: v for k, v in after.items() if k in listed}, listed)
        dry, real = self.store.rollback([self.turn], dry_run=True), self.store.rollback([self.turn])
        self.assertTrue(real["ok"], real)
        self.assertEqual({k: dry[k] for k in dry if k not in ("message", "rest")}, {k: real[k] for k in real if k not in ("message", "rest")})
        self.assertEqual(self.tree(), before)

    def back(self, *turns: str) -> dict:
        """The dry run says what the real one does."""
        dry, was = self.store.rollback(list(turns or [self.turn]), dry_run=True), self.tree()
        self.assertEqual(self.tree(), was)
        real = self.store.rollback(list(turns or [self.turn]))
        words = ("message", "rest")
        self.assertEqual({k: v for k, v in dry.items() if k not in words}, {k: v for k, v in real.items() if k not in words})
        return real

    def gives(self, names: str, rules: list[dict] | dict, want: str, **how) -> moves.Moves:
        """names and want: divided by spaces; want: was>now, for what is moved. The folder is empty again afterwards."""
        self.make(*names.split())
        m = self.plan(*(rules if isinstance(rules, list) else [rules]), **how)
        got = sorted(f"{os.path.relpath(i.src, self.top)}>{os.path.relpath(i.dst, self.top)}".replace("\\", "/") for i in m.items)
        self.assertEqual(got, sorted(want.split()))
        if m.items:
            self.both(m)
        for p in sorted(self.top.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink()
        return m

    def refuses(self, words: str, *rules: dict, **how) -> None:
        before = self.tree()
        with self.assertRaises(ValueError) as e:
            self.plan(*rules, **how)
        self.assertIn(words, str(e.exception))
        self.assertEqual(self.tree(), before)


class RuleTests(Case):
    def test_by_month_and_kind(self):
        m = self.gives("IMG_20260312_101112.jpg IMG_20260401_101112.jpg 截图2026-05-02.png a.pdf|2026-02-03 b.docx 装.exe c.crdownload 快捷.lnk desktop.ini 旧/x.pdf",
                       [{"files": "图片", "to": "图片/{year}-{month}"}, {"files": "*.pdf;*.docx", "to": "资料"}],
                       "IMG_20260312_101112.jpg>图片/2026-03/IMG_20260312_101112.jpg IMG_20260401_101112.jpg>图片/2026-04/IMG_20260401_101112.jpg "
                       "截图2026-05-02.png>图片/2026-05/截图2026-05-02.png a.pdf>资料/a.pdf b.docx>资料/b.docx")
        self.assertEqual(m.left, {"其余的文件": ["c.crdownload", "快捷.lnk", "装.exe"], "文件夹": ["旧"]})  # not a word on desktop.ini
        m = self.gives("a.jpg b.PNG c.mp4 d.xlsx e.zip f.xyz g", {"to": "{type}"},
                       "a.jpg>图片/a.jpg b.PNG>图片/b.PNG c.mp4>视频/c.mp4 d.xlsx>表格/d.xlsx e.zip>压缩包/e.zip f.xyz>其他/f.xyz g>其他/g")
        self.assertEqual(m.question(), "要把「下载」里的 7 个文件分进 5 个文件夹，可以吗？")

    def test_the_first_rule_that_fits(self):
        self.gives("合同.pdf 发票.pdf 图.pdf", [{"files": "*合同*", "to": "合同"}, {"files": "发票.pdf", "skip": True}, {"files": "*.pdf", "to": "资料"}],
                   "合同.pdf>合同/合同.pdf 图.pdf>资料/图.pdf")

    def test_which_files_a_rule_means(self):
        for files, takes in (("*.jpg", "a.jpg b.JPG"), ("jpg", "a.jpg b.JPG"), (".jpg", "a.jpg b.JPG"), ("*.{jpg,png}", "a.jpg b.JPG c.png"), ("图片", "a.jpg b.JPG c.png d[1].jpeg"),
                             ("照片、PDF", "a.jpg b.JPG c.png d[1].jpeg e.pdf"), ("a.jpg", "a.jpg"), ("a.jpg, e.pdf", "a.jpg e.pdf"), (["a.jpg", "e.pdf"], "a.jpg e.pdf"),
                             ("d[1].jpeg", "d[1].jpeg"), ("?.pdf", "e.pdf"), ("*", "a.jpg b.JPG c.png d[1].jpeg e.pdf"), ("*.*", "a.jpg b.JPG c.png d[1].jpeg e.pdf"),
                             ("其他", ""), ("*.pdf|*.png", "c.png e.pdf")):
            with self.subTest(files=files):
                self.gives("a.jpg b.JPG c.png d[1].jpeg e.pdf", {"files": files, "to": "去"}, " ".join(f"{n}>去/{n}" for n in takes.split()))
        self.make("甲,乙.txt", "丙.txt")  # a name with a comma in it is one name
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "甲,乙.txt; 丙.txt", "to": "去"}).items], ["甲,乙.txt", "丙.txt"])

    def test_numbers(self):
        self.gives("b10.jpg b2.jpg b1.jpg c.png", {"files": "*.jpg", "rename": "旅行-{n}"}, "b1.jpg>旅行-01.jpg b2.jpg>旅行-02.jpg b10.jpg>旅行-03.jpg")
        self.gives("b.jpg a.JPG c.jpeg d.png", {"files": "图片", "rename": "旅行-{n}.jpg"}, "a.JPG>旅行-01.jpg b.jpg>旅行-02.jpg c.jpeg>旅行-03.jpg d.png>旅行-04.png")
        self.gives("旅行-01.jpg 旅行-007.jpg x.jpg y.png", [{"files": "旅行*", "skip": True}, {"files": "图片", "rename": "旅行-{n}"}], "x.jpg>旅行-008.jpg y.png>旅行-009.png")
        self.gives("旅行-01.jpg 旅行-02.jpg", {"rename": "旅行-{n}"}, "")  # done already
        self.gives("旅行-01.jpg 旅行-03.jpg", {"rename": "旅行-{n}"}, "旅行-03.jpg>旅行-02.jpg")
        self.gives("旅行-2026.jpg a.jpg", {"files": "a.jpg", "rename": "旅行-{n}"}, "a.jpg>旅行-01.jpg")  # a year is no number of ours
        self.gives("a.jpg b.jpg", {"rename": "{n:3}_{name}"}, "a.jpg>001_a.jpg b.jpg>002_b.jpg")
        self.gives("甲/a.jpg 甲/b.jpg 乙/c.jpg", {"rename": "{folder}-{n}"}, "甲/a.jpg>甲/甲-01.jpg 甲/b.jpg>甲/甲-02.jpg 乙/c.jpg>乙/乙-01.jpg", recursive=True)
        self.gives("a.jpg|2026-03-02 b.jpg|2026-03-01 c.jpg|2026-02-01", {"rename": "{date:YYYYMMDD}_{n}"},
                   "c.jpg>20260201_01.jpg b.jpg>20260301_01.jpg a.jpg>20260302_01.jpg", sort="date")
        self.gives("a.jpg|2026-03-02 b.jpg|2026-03-01 c.jpg|2026-02-01", {"rename": "照片{n}"}, "c.jpg>照片01.jpg b.jpg>照片02.jpg a.jpg>照片03.jpg", sort="date")
        self.gives("b.jpg a.jpg", {"files": ["b.jpg", "a.jpg"], "rename": "封面{n}"}, "b.jpg>封面01.jpg a.jpg>封面02.jpg")  # in the order they are called

    def test_a_piece_of_the_name(self):
        self.gives("报告v1.docx 报告v2.docx x.docx", {"find": "报告", "replace": "总结"}, "报告v1.docx>总结v1.docx 报告v2.docx>总结v2.docx")
        self.gives("第1章.txt 第12章.txt", {"find": r"第(\d+)章", "replace": r"\1"}, "第1章.txt>1.txt 第12章.txt>12.txt")
        self.gives("a(1).txt b.txt", {"find": "(1)"}, "a(1).txt>a.txt")  # as it is written, though it could be a pattern
        self.gives("a.jpeg b.JPEG", {"find": ".jpeg", "replace": ".jpg"}, "a.jpeg>a.jpg")
        self.gives("x-a.txt x-b.txt", {"find": "x-", "replace": "y-", "to": "去"}, "x-a.txt>去/y-a.txt x-b.txt>去/y-b.txt")
        self.make("a.txt")
        self.refuses("find 和 replace 写得不对", {"find": "(.*", "replace": "x"})
        self.refuses("find 和 replace 写得不对", {"find": "(a)", "replace": r"\2"})
        self.refuses("改完就没有名字了", {"find": "a", "replace": ""})
        self.make("a" * 60 + "!.txt")
        for endless in (r"(a+)+$", r"(\w*)*x", r"(?:a+b?)+$", r"((a)+)+$", r"([a-z]{1,9})*$", r"(a|aa)+$", r"((a|aa))+$", r"(a?){40}a{40}", r"\w*" * 7 + "-", "x" * 200 + ".?"):
            self.refuses("可能要算很久", {"find": endless, "replace": "b"})
        self.gives("第1章(终).txt", {"find": r"第(\d+)章(?:\((.+)\))?", "replace": r"\1-\2"}, "第1章(终).txt>1-终.txt")
        self.gives("a(1)(2).txt", {"find": r"(\(\d\))+$"}, "a(1)(2).txt>a.txt")
        self.gives("a[+(]b(终稿).txt c(定稿)(1).txt", {"find": r"(?:\((?:终稿|定稿)\)|[+(\[]+\]?)?(?:\(\d+\))?$"}, "c(定稿)(1).txt>c.txt a[+(]b(终稿).txt>a[+(]b.txt")
        self.gives("2026-1-2_3.4.5.txt", {"find": r"^(\d+)-(\d+)-(\d+)_(\d+)\.(\d+)\.(\d+)$", "replace": r"\1年\2月\3日"}, "2026-1-2_3.4.5.txt>2026年1月2日.txt")

    def test_find_means_the_same_every_time(self):
        """Not something else as soon as no name has it any more."""
        names = ["照片(1).jpg", "2011照片.jpg", "第11章.docx", "合同（1）.pdf", "[字幕组]片.mp4", "字幕x.srt", "v1.2版.xlsx"]
        for rule, hit in (({"find": "(1)"}, "照片(1).jpg"), ({"find": "（1）"}, "合同（1）.pdf"), ({"find": "[字幕组]"}, "[字幕组]片.mp4"), ({"find": ".", "replace": "_"}, "v1.2版.xlsx"),
                          ({"find": "x"}, "字幕x.srt"), ({"find": "^第\\d+章$", "replace": "绪论"}, "第11章.docx"), ({"find": "[a-w]\\d"}, "v1.2版.xlsx")):
            with self.subTest(rule=rule):
                self.make(*names)
                for week in (1, 2):
                    m = self.plan(rule)
                    self.assertEqual([Path(i.src).name for i in m.items], [hit] if week == 1 else [])
                    self.assertEqual(m.nothing, [] if week == 1 else [f"名字里的“{rule['find']}”"])
                    self.carry(m) if week == 1 else None
                for p in self.top.iterdir():
                    p.unlink()

    def test_a_group_of_a_pattern(self):
        self.gives("张三_作业1.docx 李四_作业2.docx", {"find": r"^(.+)_(作业\d)$", "replace": "$2-$1"}, "张三_作业1.docx>作业1-张三.docx 李四_作业2.docx>作业2-李四.docx")
        self.gives("甲1.txt", {"find": r"(\d)", "replace": "-${1}-"}, "甲1.txt>甲-1-.txt")
        self.make("IMG_甲.txt|2026-03-02")
        self.assertEqual(Path(self.plan({"find": "IMG_", "replace": "{date} "}).items[0].dst).name, "2026-03-02 甲.txt")
        self.refuses("{n} 只能写在 rename 里", {"find": "IMG_", "replace": "{n}"})

    def test_rules_for_the_same_files_work_together(self):
        """The second of them would never get one: a file goes by the first rule that fits it."""
        self.gives("a(1).txt b(2)-副本.txt", [{"find": "(", "replace": "（"}, {"find": ")", "replace": "）"}, {"find": "-副本"}], "a(1).txt>a（1）.txt b(2)-副本.txt>b（2）.txt")
        self.gives("a.pdf|2026-03-02 b.txt", [{"files": "*.pdf", "to": "资料"}, {"files": "*.PDF", "rename": "{date}_{name}"}], "a.pdf>资料/2026-03-02_a.pdf")
        self.gives("a.pdf b.txt", [{"files": "*.pdf", "rename": "{n}"}, {"files": "*.pdf", "to": "D"}], "a.pdf>D/01.pdf")
        m = self.gives("a.pdf", [{"files": "*.pdf", "to": "资料"}, {"files": "*.pdf", "to": "别处"}], "a.pdf>资料/a.pdf")
        self.assertEqual(m.covered, ["*.pdf"])
        self.gives("a.pdf|2025-01-01 b.pdf", [{"files": "*.pdf", "dates": "2025", "to": "旧"}, {"files": "*.pdf", "rename": "新{name}"}], "a.pdf>旧/a.pdf b.pdf>新b.pdf")
        self.gives("a.pdf", [{"files": "*.pdf", "skip": True}, {"files": "*.pdf", "to": "资料"}], "")

    def test_names_without_the_word_are_left_to_the_other_rules(self):
        m = self.gives("a-副本.jpg b.jpg c-副本.txt d.txt", [{"find": "-副本"}, {"files": "图片", "to": "图片"}], "a-副本.jpg>a.jpg c-副本.txt>c.txt b.jpg>图片/b.jpg")
        self.assertEqual((m.left, m.nothing), ({moves.AS_IT_IS: ["d.txt"]}, []))
        m = self.gives("a.jpg .x ~$b.docx c.crdownload", [{"find": "(1)"}, {"find": "副本"}, {"files": "*.jpg", "find": "a", "replace": "a"}], "")
        self.assertEqual((m.left, m.nothing), ({"隐藏的": [".x", "~$b.docx"], "没下载完的": ["c.crdownload"], moves.AS_IT_IS: ["a.jpg"]}, ["名字里的“(1)”", "名字里的“副本”"]))

    def test_the_narrower_rule_is_asked_first(self):
        """图片放一起，截图单独放: said, and written, in this order."""
        self.gives("a.jpg 截图1.png b.txt", [{"files": "图片", "to": "图片"}, {"files": "截图", "to": "截图"}], "a.jpg>图片/a.jpg 截图1.png>截图/截图1.png")
        for wide, narrow in (("文档", "PDF"), ("文档", "word"), ("文档", "*合同*.pdf"), ("文档", "合同.pdf"), ("*", "图片"), ("", "图片"), ("*合同*", "合同.pdf"), ("*.{pdf,docx}", "*合同*.docx"), ("其他", "*.xyz"),
                             ("**/*.pdf", "旧/*.pdf"), ("**/*.pdf", "*.pdf"), ("图片;*.pdf", "截图;*合同*.pdf"), ("a*", "a?.txt")):
            with self.subTest(wide=wide, narrow=narrow):
                a, b = moves._rules([{"files": wide, "to": "A"}, {"files": narrow, "to": "B"}], str(self.top), "", False)
                self.assertEqual((a.to, b.to), ("B", "A"))
        for one, other in (("图片", "PDF"), ("PDF", "文档"), ("*合同*", "*.pdf"), ("PDF", "*.pdf"), ("a?.txt", "a*"), ("文档", "*合同*"), ("*.pdf", "报告.*"), ("a?*", "a*"), ("图片", "图片/"), ("合同.pdf", "合同2.pdf"), ("*.{pdf,docx}", "*合同*.{docx,txt}"),
                           ("图片", "**/*.jpg"), ("*", "**/*.jpg"), ("*.jpg", "**/*.jpg")):
            with self.subTest(one=one, other=other):
                a, b = moves._rules([{"files": one, "to": "A"}, {"files": other, "to": "B"}], str(self.top), "", False)
                self.assertEqual((a.to, b.to), ("A", "B"))
        a, b = moves._rules([{"files": "图片", "to": "A"}, {"files": "**/*.jpg", "to": "B"}], str(self.top), "", True)  # and here it is one of them
        self.assertEqual((a.to, b.to), ("B", "A"))
        self.gives("a.jpg|2025-03-01 b.jpg|2026-03-01", [{"files": "图片", "to": "图片"}, {"files": "图片", "dates": "2025", "to": "旧"}, {"files": "图片", "dates": "2025-03", "to": "三月"}], "a.jpg>三月/a.jpg b.jpg>图片/b.jpg")
        self.gives("a.jpg b.pdf c.txt", [{"to": "其他"}, {"files": "图片", "skip": True}, {"files": "文档", "to": "文档"}], "b.pdf>文档/b.pdf c.txt>文档/c.txt")
        self.gives("a-副本.jpg b-副本.txt", [{"find": "-副本"}, {"files": "图片", "skip": True}], "b-副本.txt>b.txt")
        m = self.gives("a.jpg 截图1.png", [{"files": "图片", "to": "图片"}, {"files": "截图", "rename": "截图-{n}"}], "a.jpg>图片/a.jpg 截图1.png>图片/截图1.png")  # one of the two is about the name
        self.assertEqual(m.covered, ["截图"])

    def test_a_file_called_by_its_name(self):
        """It goes by the rule that calls it so, whatever pattern is before that."""
        self.gives("报告.docx|2025-03-01 b.docx|2025-03-01 c.docx|2026-01-01", [{"dates": "2025", "to": "归档"}, {"files": "报告.docx", "to": "工作"}], "报告.docx>工作/报告.docx b.docx>归档/b.docx")
        self.gives("a.crdownload .b c.txt", [{"files": "*", "to": "去"}, {"files": ["a.crdownload", ".b"], "to": "别处"}], "a.crdownload>别处/a.crdownload .b>别处/.b c.txt>去/c.txt")
        m = self.gives("a.pdf b.pdf", [{"files": "*.pdf", "to": "资料"}, {"files": "a.pdf", "rename": "合同"}], "a.pdf>资料/a.pdf b.pdf>资料/b.pdf")  # each is about another thing
        self.assertEqual(m.covered, ["a.pdf"])

    def test_many_names_in_two_rules(self):
        names = [f"文件 {i}.pdf" for i in range(3000)]
        start = time.monotonic()
        a, b, c = moves._rules([{"files": names[:2000], "to": "A"}, {"files": names[1000:], "to": "B"}, {"files": names[500:900], "to": "C"}], str(self.top), "", False)
        self.assertEqual((a.to, b.to, c.to), ("C", "A", "B"))
        self.assertLess(time.monotonic() - start, 5)

    def test_a_word_that_is_put_beside_another_is_put_there_once(self):
        rule = {"find": "课件", "replace": "课件-高数"}
        self.gives("课件1.pptx 课件-高数2.pptx 旧课件和课件-高数.pptx", rule, "课件1.pptx>课件-高数1.pptx 旧课件和课件-高数.pptx>旧课件-高数和课件-高数.pptx")
        m = self.gives("课件-高数2.pptx", rule, "")
        self.assertEqual((m.left, m.nothing), ({moves.AS_IT_IS: ["课件-高数2.pptx"]}, []))

    def test_numbers_go_on_after_their_own_kind(self):
        self.gives("360_setup.exe 10-1.docx a.jpg 07_x.png", {"files": "a.jpg", "rename": "{n}_{name}"}, "a.jpg>08_a.jpg")
        self.gives("360_setup.exe 10_1.docx a.jpg b.jpg", {"files": "图片", "rename": "{n}_{name}"}, "a.jpg>01_a.jpg b.jpg>02_b.jpg")

    def test_other_ways_to_say_which_files(self):
        self.make("a.jpg", "b.pdf", "工作/new.txt", "工作/b.txt")
        (self.top / " 重要.docx").write_bytes(b"x")
        for files, names in (("./*.jpg", ["a.jpg"]), (".\\a.jpg", ["a.jpg"]), (f"{self.top}\\*.jpg", ["a.jpg"]), (f"{self.top}/*.jpg;{self.top}/b.pdf".replace("\\", "/"), ["a.jpg", "b.pdf"]), (["./b.pdf"], ["b.pdf"]),
                             ("工作\new.txt", ["new.txt"]), (["工作\new.txt"], ["new.txt"]), ("a.jpg\nb.pdf", ["a.jpg", "b.pdf"]), ([" 重要.docx"], [" 重要.docx"]), (" 重要.docx", [" 重要.docx"]), (str(self.top), [" 重要.docx", "a.jpg", "b.pdf"])):
            with self.subTest(files=files):
                self.assertEqual(sorted(Path(i.src).name for i in self.plan({"files": files, "to": "去"}).items), names)
        self.assertEqual(self.plan({"files": "C:/x/*.jpg", "to": "去"}).nothing, ["C:/x/*.jpg"])

    def test_what_no_rule_can_say(self):
        self.make("a0.txt", "资料.zip/")
        self.assertEqual(Path(self.plan({"find": "0", "replace": 0, "to": ["归档"]}).items[0].dst).relative_to(self.top), Path("归档/a0.txt"))
        self.refuses("to 要写成一段文字", {"to": ["归档", "旧"]})
        self.refuses("新名字写在 rename 里", {"files": "a0.txt", "to": "资料/合同.pdf"})
        self.refuses("新名字写在 rename 里", {"to": "图片/{name}.jpg"})
        self.assertEqual([Path(i.dst).parent.name for i in self.plan({"files": "*.txt", "to": "资料.zip"}).items], ["资料.zip"])  # there is such a folder
        self.assertEqual([Path(i.dst).parent.name for i in self.plan({"files": "*.txt", "to": "node.js"}).items], ["node.js"])

    def test_another_ending_is_no_conversion(self):
        self.make("合同.docx", "简历.docx", "IMG_1.HEIC", "a.png", "b.jpg", "说明.txt", "app.apk.1", "数据.dat", "无")
        for rule in ({"files": "*.docx", "rename": "{name}.pdf"}, {"files": "*.docx", "find": ".docx", "replace": ".pdf"}, {"files": "*.HEIC", "rename": "{name}.jpg"},
                     {"files": "图片", "rename": "{name}.jpg"}, {"files": "*.docx", "rename": "{name}.txt", "to": "去"}):
            self.refuses("改名不会转换格式", rule)
        for p in self.top.iterdir():
            p.unlink()
        self.gives("协议.doc 合同.doc", {"rename": "合同-{n}.docx"}, "合同.doc>合同-01.doc 协议.doc>合同-02.doc")
        self.gives("IMG_1.HEIC IMG_3.PNG", {"rename": "云南{n}.jpg"}, "IMG_1.HEIC>云南01.HEIC IMG_3.PNG>云南02.PNG")
        self.gives("a.apk.1 b.dat c d.JPG", [{"files": "a.apk.1", "rename": "{name}.apk"}, {"files": "b.dat", "rename": "{name}.csv"}, {"files": "c", "rename": "{name}.txt"}, {"files": "d.JPG", "find": "JPG", "replace": "jpg"}],
                   "a.apk.1>a.apk b.dat>b.csv c>c.txt d.JPG>d.jpg")
        self.gives("a.jpeg 报告.docx.txt", [{"files": "*.jpeg", "find": r"\.jpeg$", "replace": ".jpg"}, {"files": "*.txt", "find": ".txt"}], "a.jpeg>a.jpg 报告.docx.txt>报告.docx")
        self.gives("项目.code-workspace", {"rename": "新"}, "项目.code-workspace>新.code-workspace")

    def test_a_folder_that_is_to_be_left_alone(self):
        """With all that is in it, wherever the rule for it stands: 把图片都收到一起，工作文件夹别动."""
        for skip in ("工作/", "工作", "工*/", "工作/**", "工作/*"):
            for first in (True, False):
                with self.subTest(skip=skip, first=first):
                    rules = [{"files": skip, "skip": True}, {"files": "图片", "to": "图片"}]
                    m = self.gives("工作/图纸/a.jpg 工作/合同.pdf 工作/b.jpg 私/c.jpg d.jpg", rules if first else rules[::-1], "私/c.jpg>图片/c.jpg d.jpg>图片/d.jpg", recursive=True)
                    self.assertEqual(m.left["说了不动的"], ["工作"])
        self.gives("工作/a.txt 旧/b.txt", [{"files": "*/", "to": "归档"}, {"files": "工作/**", "skip": True}], "旧>归档/旧")
        self.gives("图片/a.jpg 旧/b.jpg c.jpg", [{"files": "图片", "skip": True}, {"files": "*/", "to": "归档"}], "旧>归档/旧")  # the pictures, and the folder called so
        self.gives("工作/a.txt 工作/合同.pdf", [{"files": "工作/合同.pdf", "to": "."}, {"files": "工作/", "skip": True}], "工作/合同.pdf>合同.pdf")  # but for this one
        self.gives("甲/私/x.jpg 甲/y.jpg", [{"files": "私", "skip": True}, {"files": "图片", "to": "."}], "甲/y.jpg>y.jpg", recursive=True)
        self.gives("一/二/三.txt 一/四.txt 五.txt", {"files": "一/**", "to": "去"}, "一/二/三.txt>去/三.txt 一/四.txt>去/四.txt")

    def test_where_the_desktop_is(self):
        self.make("a.jpg", "b.pdf")
        home = self.top.parent
        with mock.patch.object(moves.paths, "known_folders", return_value={"桌面": home / "Desktop", "下载": self.top, "文档": home / "Documents", "图片": home / "Pictures"}):
            for to, goes, words in (("桌面", home / "Desktop", "要把「下载」里的 2 个文件移到「桌面」，可以吗？"), ("Desktop/项目/资料", home / "Desktop/项目/资料", "要把「下载」里的 2 个文件移到「桌面」里的「项目\\资料」，可以吗？"),
                                    ("下载/图", self.top / "图", "要把「下载」里的 2 个文件移到「图」，可以吗？"), ("文档", self.top / "文档", "要把「下载」里的 2 个文件移到里面的「文档」，可以吗？"),
                                    ("~旧", self.top / "~旧", "要把「下载」里的 2 个文件移到「~旧」，可以吗？")):
                with self.subTest(to=to):
                    m = self.plan({"to": to})
                    self.assertEqual(({Path(i.dst).parent for i in m.items}, m.question()), ({goes}, words))
            self.assertEqual(self.plan({"files": "a.jpg", "to": "图片"}).question(), "要把 a.jpg 移到「下载」里的「图片」，可以吗？")
            self.make("桌面/")  # there is one here: that is meant
            self.assertEqual(self.plan({"files": "*.pdf", "to": "桌面"}).items[0].dst, str(self.top / "桌面" / "b.pdf"))
        self.refuses("要放进回收站，用 delete_files", {"files": "a.jpg", "to": "回收站"})

    def test_dates_as_people_write_them(self):
        p = self.top / "IMG_20260705_101112.jpg"
        p.write_bytes(b"x")
        for how, is_ in (("{year}-{month:02d}", "2026-07"), ("{year}-{month:02}", "2026-07"), ("{date:YYYY年M月}", "2026年7月"), ("{date:YYMMDD}", "260705"), ("{date:yyyy-mm-dd}", "2026-07-05"), ("{date:%Y-%m}", "2026-07"),
                         ("{date:YYYYMMDD_HHMMSS}", "20260705_101112"), ("{time:HHMM}", "1011"), ("{date:YYYY-MM-DD HHmm}", "2026-07-05 1011"), ("{month:M}月", "7月"), ("{年}.{月}.{日}", "2026.07.05"), ("{date}", "2026-07-05")):
            with self.subTest(how=how):
                self.assertEqual(Path(self.plan({"to": how}).items[0].dst).parent.name, is_)
        for words, how in (("不认识 {yyyy-MM}", "{yyyy-MM}"), ("看不懂 {date:ddd}", "{date:ddd}"), ("看不懂 {date:第Q季}", "{date:第Q季}"), ("看不懂 {month:%B}", "{month:%B}"), ("看不懂 {name:2}", "{name:2}"), ("不认识 {name[:2]}", "{name[:2]}"),
                           ("不认识 {year+1}", "{year+1}"), ("不认识 {quarter}", "{quarter}"), ("不认识 {year", "{year"), ("不认识 %Y", "%Y-%m"), ("不认识 ${year}", "${year}-${month}"), ("不认识 <year>", "<year>"),
                           ("不认识 YYYY", "YYYY-MM"), ("不认识 {}", "{{year}}")):
            self.refuses(words, {"to": how})
        for words, how in (("从 5 开始编写 {n+4}", "{n:5}"), ("从 100 开始编写 {n+99}", "{n:100}"), ("看不懂 {n:x}", "{n:x}")):
            self.refuses(words, {"rename": how})

    def test_numbers_that_begin_later(self):
        self.gives("a.txt b.txt", {"rename": "作业{n+4}"}, "a.txt>作业05.txt b.txt>作业06.txt")
        self.gives("a.txt b.txt", {"rename": "{n + 98:03}-{name}"}, "a.txt>099-a.txt b.txt>100-b.txt")
        self.gives("旅行-07.jpg a.jpg", {"files": "a.jpg", "rename": "旅行-{n+2}"}, "a.jpg>旅行-08.jpg")  # after those that are there

    def test_chinese_numbers(self):
        zh = "一 二 三 四 五 六 七 八 九 十 十一 十二 二十 二十一 一百零二".split()
        names = [f"第{z}讲.mp3" for z in zh]
        self.gives(" ".join(reversed(names)), {"rename": "病理学-{n}"}, " ".join(f"{was}>病理学-{i:02}.mp3" for i, was in enumerate(names, 1)))
        self.assertEqual(sorted(["十一、附则", "二、范围", "一、总则", "三月", "十月", "二月", "百年孤独"], key=moves._natural), ["一、总则", "二、范围", "二月", "三月", "十月", "十一、附则", "百年孤独"])

    def test_names_as_the_explorer_shows_them(self):
        shown = ["(1).jpg", "7.jpg", "8.jpg", "a 2.txt", "a1.txt", "A10.txt", "b.txt", "报告.doc", "报告 (2).doc", "报告 (10).doc", "合同.doc", "协议.doc", "赵.doc"]
        compare = ctypes.WinDLL("shlwapi").StrCmpLogicalW
        compare.argtypes = [ctypes.c_wchar_p] * 2
        for names in (shown, [f"{a}{b}" for a in ("图", "Img", "_") for b in ("2", "10", "-3", " 4", "", "007", "7", "一")]):
            got = sorted(reversed(names), key=moves._natural)
            if ctypes.windll.kernel32.GetUserDefaultLCID() == 0x804:  # it goes by the language of the computer
                with mock.patch.object(moves, "_LANGUAGE", None):
                    self.assertEqual(sorted(names, key=moves._natural), got)
                self.assertTrue(all(compare(a, b) <= 0 for a, b in zip(got, got[1:])), got)
        self.make(*reversed(shown))
        self.assertEqual([Path(i.src).name for i in self.plan({"rename": "{n}"}).items], [n for n in shown])
        self.assertEqual(sorted(["", "\ud83d半个", "a"], key=moves._natural)[0], "")

    def test_what_belongs_to_programs(self):
        names = "项目/.git/HEAD 项目/a.pdf 网站/package.json 网站/b.pdf 旧/c.pdf d.pdf 旧/子/venv/e.pdf"
        m = self.gives(names, {"files": "*/", "to": "归档"}, "旧>归档/旧")
        self.assertEqual(sorted(m.left["代码项目"]), ["网站", "项目"])
        self.make("WeChat Files/wxid_abc/FileStorage/File/2026-03/合同.pdf", "xwechat_files/x.db", "Tencent Files/12345/Msg3.0.db", "网站/node_modules/x", "网站/图.jpg", "旧/a.pdf", "b.pdf")
        m = self.plan({"files": "*.pdf", "to": "PDF"}, recursive=True)
        self.assertEqual([Path(i.src).name for i in m.items], ["b.pdf", "a.pdf"])
        self.assertEqual((sorted(m.left["程序放东西的文件夹"]), m.left["代码项目"]), (["Tencent Files", "WeChat Files", "xwechat_files"], ["网站"]))
        self.assertEqual([i.src for i in self.plan({"files": "*/", "to": "归档"}).items], [str(self.top / "旧")])
        # what is called by its name, that goes
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "WeChat Files/**/*.pdf", "to": "PDF"}).items], ["合同.pdf"])
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "网站/*.jpg", "to": "图"}).items], ["图.jpg"])
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "网站/", "to": "归档"}).items], ["网站"])
        self.make(".藏/a.jpg", ".藏/b.pdf")
        m = self.plan({"files": "WeChat Files/**/*.pdf;.藏/*.pdf", "to": "PDF"}, {"files": "图片", "to": "图"}, {"to": "其他"}, recursive=True)  # and nothing else of these
        self.assertEqual(sorted((Path(i.src).name, Path(i.dst).parent.name) for i in m.items), [("a.pdf", "其他"), ("b.pdf", "PDF"), ("b.pdf", "其他"), ("合同.pdf", "PDF")])
        self.assertEqual([i.src for i in self.plan({"files": str(self.top / ".藏" / "a.jpg"), "to": "图"}, {"files": ".藏/*.pdf", "to": "PDF"}).items][0], str(self.top / ".藏" / "a.jpg"))

    def test_what_is_still_being_downloaded(self):
        m = self.gives("a.mkv.baiduyun.p.downloading b.zip.xltd b.zip.xltd.cfg c.!qB d.rar.!ut e.td.cfg f.cfg", {"to": "其他"}, "f.cfg>其他/f.cfg")
        self.assertEqual(len(m.left["没下载完的"]), 6)

    def test_word_is_word(self):
        m = self.gives("a.docx b.pdf c.doc d.txt e.wps f.xlsx g.csv", [{"files": "Word", "to": "Word"}, {"files": "PDF", "to": "PDF"}, {"files": "Excel", "to": "表"}],
                       "a.docx>Word/a.docx c.doc>Word/c.doc e.wps>Word/e.wps b.pdf>PDF/b.pdf f.xlsx>表/f.xlsx")
        self.assertEqual((m.nothing, m.covered), ([], []))
        m = self.gives("截图1.png b.png", [{"files": "图片", "to": "图"}, {"files": "截图*", "to": "截图"}, {"files": "视频", "dates": "2025", "to": "旧"}, {"dates": "2024", "to": "更旧"}, {"files": ["没有.txt"], "skip": True}],
                       "截图1.png>图/截图1.png b.png>图/b.png")
        self.assertEqual(m.staying(), ["没找到：没有.txt、视频（2025）、文件（2024）", "归了别的规则：截图*"])
        self.make("工作/合同.pdf", "旧/", "报告.")
        m = self.plan({"files": "工作/", "skip": True}, {"files": "*.pdf", "to": "资料"}, {"files": "旧/", "dates": "2020", "to": "归档"}, recursive=True)
        self.assertEqual((m.nothing, m.covered), (["*.pdf", "旧/（2020）"], []))
        self.assertEqual(self.plan({"files": "*", "dates": "", "to": "去"}, {"files": "*", "to": "别处"}).nothing, [])

    def test_a_dot_at_the_end(self):
        """Windows takes a.txt. for a.txt: the other one would go."""
        self.make("a.txt|2026-05-05")
        odd = moves.long(self.top, always=True) + "\\a.txt."
        with open(odd, "wb") as f:
            f.write(b"odd")
        os.utime(odd, (time.mktime((2025, 3, 3, 0, 0, 0, 0, 0, -1)),) * 2)
        m = self.plan({"dates": "2025", "to": "去"})
        self.assertEqual((m.items, m.left["不能动的"]), ([], ["a.txt."]))
        self.refuses("名字末尾是点的", {"files": "a.txt.", "to": "去"})
        self.assertEqual([i.src for i in self.plan({"files": ".", "to": "去"}).items], [str(self.top / "a.txt")])  # 整个文件夹里的
        os.unlink(odd)

    def test_a_new_name_that_is_a_new_folder_too(self):
        self.make("旧资料/x.txt", "a.pdf")
        self.refuses("分两次做", {"files": "旧资料/", "rename": "资料"}, {"files": "*.pdf", "to": "资料"})
        self.refuses("分两次做", {"files": "旧资料/", "to": "归档"}, {"files": "*.pdf", "to": "归档/旧资料"})

    def test_other_ways_to_write_a_path(self):
        self.make("a.txt", "b/c.txt")
        top, d = str(self.top), str(self.top.parent / "D")
        for pre in ("\\\\?\\", "\\\\.\\", "//?/"):
            m = moves.planned(pre + top, [{"files": f"{pre}{top}\\a.txt", "to": pre + d}])
            self.assertEqual([(i.src, i.dst) for i in m.items], [(top + "\\a.txt", d + "\\a.txt")])
            with mock.patch.dict(os.environ, {"ProgramFiles": top}):
                self.refuses("是 Windows 和程序放东西的地方", {"to": "x"})
        self.assertEqual([moves.paths.plain(p) for p in (r"\\localhost\C$\x", r"\\127.0.0.1\d$", r"\\?\UNC\nas\a", r"\\nas\C$\x", "a//b", r"\\?\UNC\localhost\c$\x")], [r"C:\x", "d:", r"\\nas\a", r"\\nas\C$\x", "a//b", r"c:\x"])
        with mock.patch.dict(os.environ, {"ProgramFiles": str(self.top / "b")}):  # by a link, too
            _winapi.CreateJunction(str(self.top / "b"), str(self.top / "链接"))
            self.refuses("不能往里放", {"files": "a.txt", "to": "链接"})
            self.refuses("不能动", {"files": "链接/c.txt", "to": "."})
            os.rmdir(self.top / "链接")

    def test_a_rule_looks_no_further_than_it_says(self):
        """Another rule goes down into the folders: this one does not go with it."""
        names = "a.txt b.jpg 旧/a.txt 旧/b.jpg 旧/c.pdf"
        for files in ("*.txt", "a.txt"):
            self.gives(names, [{"files": files, "to": "去"}, {"files": "**/*.pdf", "to": "资料"}], "a.txt>去/a.txt 旧/c.pdf>资料/c.pdf")
        self.gives(names, [{"files": "图片", "to": "去"}, {"files": "**/*.pdf", "to": "资料"}], "b.jpg>去/b.jpg 旧/c.pdf>资料/c.pdf")

    def test_endings_stay(self):
        self.gives("a.tar.gz b.part1.rar b.part2.rar c.7z.001", {"rename": "新{name}"}, "a.tar.gz>新a.tar.gz b.part1.rar>新b.part1.rar b.part2.rar>新b.part2.rar c.7z.001>新c.7z.001")
        self.gives("a.txt", {"rename": "b.{ext}"}, "a.txt>b.txt")
        self.gives("a.txt", {"to": "x/{name}.{ext}"}, "a.txt>x/a.txt")
        self.gives("a.txt", {"rename": "说明v1.2"}, "a.txt>说明v1.2.txt")
        self.gives("a.jpeg b.jpeg", {"rename": "{name}.jpg"}, "a.jpeg>a.jpg b.jpeg>b.jpg")
        self.gives("a.txt b.txt", {"rename": "{name}.md"}, "a.txt>a.md b.txt>b.md")  # none of them is one: that is what is wanted
        self.gives("a", {"rename": "b"}, "a>b")

    def test_names_that_are_taken(self):
        self.make("一/a.txt", "二/a.txt", "a.txt")
        m = self.plan({"to": "."}, recursive=True)
        self.assertEqual([Path(i.dst).name for i in m.items], ["a (2).txt", "a (3).txt"])
        self.both(m)
        self.make("去/a.txt", "去/a (2).txt")
        m = self.plan({"files": "a.txt", "to": "去"})
        self.assertEqual(Path(m.items[0].dst).name, "a (3).txt")
        self.both(m)

    def test_change_of_places(self):
        self.gives("a.txt b.txt", [{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "a"}], "a.txt>b.txt b.txt>a.txt")
        self.gives("a.txt b.txt c.txt", [{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "c"}, {"files": "c.txt", "rename": "a"}], "a.txt>b.txt b.txt>c.txt c.txt>a.txt")
        self.gives("1.txt 2.txt 3.txt", {"files": ["3.txt", "2.txt", "1.txt"], "rename": "{n:1}"}, "3.txt>1.txt 1.txt>3.txt")
        self.gives("1.txt 2.txt 3.txt", {"files": ["2.txt", "3.txt"], "rename": "{n:1}"}, "")  # after the 1 that stays
        self.gives("甲/x.txt 乙/y.txt", [{"files": "甲", "rename": "乙"}, {"files": "乙", "rename": "甲"}], "甲>乙 乙>甲")
        self.gives("Readme.TXT", {"files": "Readme.TXT", "rename": "README.txt"}, "Readme.TXT>README.txt")

    def test_folders(self):
        self.gives("旧/a.txt 旧/b/c.txt z.txt", {"files": "旧", "to": "归档"}, "旧>归档/旧")
        self.gives("一/1.txt 二/2.txt 归档/x.txt 3.txt", {"files": "*/", "to": "归档"}, "一>归档/一 二>归档/二")
        self.gives("项目A/1.txt 项目B/2.txt 三/3.txt", {"files": "项目*/", "find": "项目"}, "项目A>A 项目B>B")
        self.gives("v1.2/1.txt", {"files": "*/", "rename": "{name}-旧"}, "v1.2>v1.2-旧")  # no ending in the name of a folder
        self.make("一/二/3.txt", "a.txt")
        self.refuses("不能在同一次里都动", {"files": ["一", "一/二"], "to": "去"})
        self.refuses("不能在同一次里都动", {"files": "a.txt", "to": "一"}, {"files": "一", "rename": "三"})

    def test_further_down(self):
        names = "一/1.txt 一/二/2.txt 3.txt 一/x.jpg"
        self.gives(names, {"files": "**/*.txt", "to": "去"}, "一/1.txt>去/1.txt 一/二/2.txt>去/2.txt 3.txt>去/3.txt")
        self.gives(names, {"files": "*.txt", "to": "去"}, "3.txt>去/3.txt")
        self.gives(names, {"files": "*.txt", "to": "去"}, "一/1.txt>去/1.txt 一/二/2.txt>去/2.txt 3.txt>去/3.txt", recursive=True)
        self.gives(names, {"files": "一/*.txt", "to": "去"}, "一/1.txt>去/1.txt")
        self.gives(names, {"files": "一/1.txt", "to": "."}, "一/1.txt>1.txt")
        for closed in ("项目/.git/HEAD", "项目/.svn/x"):
            m = self.gives(f"项目/a.txt {closed} b.txt", {"files": "*.txt", "to": "去"}, "b.txt>去/b.txt", recursive=True)
            self.assertEqual(m.left["代码项目"], ["项目"])
        self.gives("node_modules/a.txt venv/a.txt .x/a.txt b.txt", {"files": "*.txt", "to": "去"}, "b.txt>去/b.txt", recursive=True)

    def test_what_stays(self):
        names = "a.txt ~$a.docx .hidden b.crdownload c.lnk desktop.ini Thumbs.db"
        m = self.gives(names, {"to": "去"}, "a.txt>去/a.txt")
        self.assertEqual(m.left, {"隐藏的": [".hidden", "~$a.docx"], "没下载完的": ["b.crdownload"], "快捷方式": ["c.lnk"]})
        self.gives(names, {"files": [".hidden", "c.lnk", "b.crdownload"], "to": "去"}, ".hidden>去/.hidden c.lnk>去/c.lnk b.crdownload>去/b.crdownload")  # when they are called by name
        self.gives(names, {"files": "快捷方式", "to": "去"}, "c.lnk>去/c.lnk")
        self.make("藏.txt", "b.txt")
        moves.ctypes.windll.kernel32.SetFileAttributesW(str(self.top / "藏.txt"), 0x2)
        self.assertEqual([Path(i.src).name for i in self.plan({"to": "去"}).items], ["b.txt"])
        outside = self.top.parent / "外面"
        outside.mkdir()
        (outside / "别处的.txt").write_text("x")
        _winapi.CreateJunction(str(outside), str(self.top / "链接"))
        self.make("夹/c.txt", "藏着/d.txt")
        moves.ctypes.windll.kernel32.SetFileAttributesW(str(self.top / "藏着"), 0x2)
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "*.txt", "to": "去"}, recursive=True).items], ["b.txt", "c.txt"])  # nor what is in a hidden folder, or behind a link
        os.rmdir(self.top / "链接")
        m = self.plan({"files": ["b.txt", "没有.txt", "旧/也没有.txt"], "to": "去"})
        self.assertEqual((len(m.items), m.missing), (1, ["没有.txt", os.path.join("旧", "也没有.txt")]))
        self.assertEqual(m.listing().splitlines()[-1], "没找到：没有.txt、旧\\也没有.txt")

    def test_one_file(self):
        self.make("a.pdf", "b.pdf")
        m = moves.planned(self.top / "a.pdf", [{"rename": "合同"}])
        self.assertEqual([(Path(i.src).name, Path(i.dst).name) for i in m.items], [("a.pdf", "合同.pdf")])
        self.assertEqual(m.question(), "要把 a.pdf 改名成 合同.pdf，可以吗？")
        self.both(m)
        m = moves.planned(self.top / "a.pdf", {"to": "资料"})  # one rule without a list around it, too
        self.assertEqual((m.question(), m.title), ("要把 a.pdf 移到「资料」，可以吗？", "移动 a.pdf"))
        m = moves.planned(self.top / "a.pdf", '[{"to": "资料", "rename": "b"}]')  # or written as text
        self.assertEqual(m.question(), "要把 a.pdf 移到「资料」，改名成 b.pdf，可以吗？")

    def test_names_windows_does_not_take(self):
        self.gives("a.txt", {"rename": "10:30<a>?"}, "a.txt>10：30＜a＞？.txt")
        self.gives("a.txt", {"rename": "b. "}, "a.txt>b.txt")
        self.make("a.txt", "x")
        self.refuses("Windows 不收这样的名字", {"files": "a.txt", "rename": "CON"})
        self.refuses("Windows 不收这样的名字", {"files": "a.txt", "to": "aux/y"})
        self.refuses("Windows 不收这样的名字", {"files": "a.txt", "rename": "长" * 260})
        self.refuses("路径有", {"files": "a.txt", "to": "/".join(["长" * 60] * 4)})
        self.refuses("是一个文件，不是文件夹", {"files": "a.txt", "to": "x"})

    def test_rules_that_say_nothing_clear(self):
        self.make("a.txt", "b/")
        for words, rule in (("不认识 {foo}", {"to": "{foo}"}), ("没有 pattern 这一项", {"pattern": "*.txt", "to": "x"}), ("每条规则要写", {"files": "*.txt"}), ("{n} 只能写在 rename 里", {"to": "{n}"}),
                            ("或者带盘符的完整路径", {"to": "/归档"}), ("dates 看不懂", {"dates": "上个月", "to": "x"}), ("没有这个盘", {"to": "Q:/x"})):
            with self.subTest(rule=rule), mock.patch.object(moves, "there", side_effect=lambda p, real=moves.there: "Q:" not in str(p) and real(p)):
                self.refuses(words, rule)
        for raw in ("移到资料", [], ["x"], None, 3):
            with self.assertRaisesRegex(ValueError, "rules 要写成一个列表"):
                moves.planned(self.top, raw)
        with self.assertRaisesRegex(ValueError, "没有这个文件夹"):
            moves.planned(self.top / "没有", [{"to": "x"}])


class DateTests(Case):
    def when(self, name: str, changed: str = "2026-07-01", raw: bytes = b"") -> str:
        p = self.top / name
        p.write_bytes(raw or b"x")
        t = time.mktime(time.strptime(changed, "%Y-%m-%d"))
        os.utime(p, (t, t))
        day = next(f"{f.when:%Y-%m-%d}" for f in moves._look(str(self.top), False)[0] if f.name == name)
        p.unlink()
        return day

    def test_the_day_a_name_says(self):
        for name, day in (("IMG_20260312_101112.jpg", "2026-03-12"), ("微信图片_20260312101112.jpg", "2026-03-12"), ("Screenshot_2026-05-02-10-11-12.png", "2026-05-02"),
                          ("mmexport1772000000000.jpg", "2026-02-25"), ("2026年3月报销.xlsx", "2026-03-01"), ("2026年3月9日会议.docx", "2026-03-09"), ("2026.1.5 发票.pdf", "2026-01-05"),
                          ("账单2026-03.pdf", "2026-03-01"), ("VID_20260312_101112.mp4", "2026-03-12"), ("工资表202603.xlsx", "2026-03-01"), ("2026-3报销.xlsx", "2026-03-01"), ("2026.3 报销.pdf", "2026-03-01"),
                          ("2026_3.xlsx", "2026-03-01"), ("2026_3.jpg", "2026-07-01"), ("报表201203.xlsx", "2026-07-01"), ("2025-2026学年.docx", "2026-07-01"),
                          ("2026031201.pdf", "2026-03-12"), ("订单20260312345678901.pdf", "2026-03-12"), ("IMG_20261399_101112.jpg", "2026-07-01"), ("1234567890.jpg", "2026-07-01"), ("计划2031-05-06.docx", "2026-07-01"),
                          ("python-2024.3.1.exe", "2026-07-01"), ("a.txt", "2026-07-01")):
            with self.subTest(name=name):
                self.assertEqual(self.when(name), day)

    def test_the_day_a_picture_was_taken(self):
        head = b"\xff\xd8\xff\xe1Exif\0\0" + b"2026:03:05 10:00:00\0" + b"2026:03:04 09:08:07\0" + b"2099:01:01 00:00:00\0"
        self.assertEqual(self.when("IMG_20260312.jpg", raw=head), "2026-03-04")
        self.assertEqual(self.when("a.jpg", raw=b"\xff\xd8 2026:13:45 10:00:00\0"), "2026-07-01")
        self.assertEqual(self.when("a.pdf", raw=head), "2026-07-01")

    def test_what_is_only_in_the_cloud_is_not_read(self):
        self.make("a.jpg")
        f = moves._look(str(self.top), False)[0][0]
        f.attributes |= moves.CLOUD
        with mock.patch.object(moves, "_taken", side_effect=AssertionError("this would download it")):
            self.assertEqual(f"{f.when:%Y-%m-%d}", "2026-07-01")

    def test_spans(self):
        names = "a.txt|2025-12-31 b.txt|2026-01-01 c.txt|2026-03-31 d.txt|2026-04-01"
        for dates, takes in (("2025", "a"), ("2026-03", "c"), ("2026-01..2026-03", "b c"), ("2026年1月到3月", None), ("..2025-12", "a"), ("2026-04-01..", "d"), ("2026-01-01", "b"), ("2026年", "b c d"),
                             ("2025-12-31~2026-01-01", "a b")):
            with self.subTest(dates=dates):
                if takes is None:
                    self.make(*names.split())
                    self.refuses("dates 看不懂", {"dates": dates, "to": "去"})
                    continue
                self.gives(names, {"dates": dates, "to": "去"}, " ".join(f"{n}.txt>去/{n}.txt" for n in takes.split()))
        old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 100 * 86400))
        new = time.strftime("%Y-%m-%d", time.localtime(time.time() - 10 * 86400))
        for dates in ("90d", "90天", "90天前"):
            self.gives(f"a.txt|{old} b.txt|{new}", {"dates": dates, "to": "去"}, "a.txt>去/a.txt")
            self.gives(f"a.txt|{old} b.txt|{new}", {"files": "a.txt;b.txt", "dates": dates, "to": "去"}, "a.txt>去/a.txt")
        rules = [{"dates": "30d", "to": "旧"}, {"dates": "90d", "to": "很旧"}, {"dates": "2020", "to": "最旧"}]  # the narrower one first; 2020 says nothing of days
        self.gives(f"a.txt|{old} b.txt|{new} c.txt|2020-03-01", rules, "a.txt>很旧/a.txt c.txt>很旧/c.txt")
        self.gives("a.txt|2026-02-15", [{"dates": "2026-01..2026-03", "to": "一"}, {"dates": "2026-02..2026-05", "to": "二"}], "a.txt>一/a.txt")  # neither is part of the other


class PlaceTests(Case):
    """Where nothing may be moved, or not in one go."""

    def test_windows_and_its_folders(self):
        self.make("a.txt", "b/c.txt")
        with mock.patch.dict(os.environ, {"ProgramFiles": str(self.top)}):
            self.refuses("是 Windows 和程序放东西的地方", {"to": "x"})
        with mock.patch.dict(os.environ, {"ProgramFiles": str(self.top / "b")}):
            self.refuses("不能往里放", {"files": "a.txt", "to": "b"})
            self.refuses("不能动", {"files": "b", "to": "x"})
        with mock.patch.object(Path, "home", return_value=self.top):
            self.refuses("里什么都有", {"to": "x"}, recursive=True)
            self.assertEqual(len(self.plan({"to": "x"}).items), 1)  # what lies openly in it, that may be
        with mock.patch.object(moves.paths, "known_folders", return_value={"桌面": self.top / "b"}):
            self.refuses("这是 Windows 用的文件夹", {"files": "b", "rename": "c"})
        self.refuses("这是这个对话的工作文件夹", {"files": "b", "rename": "c"}, cwd=str(self.top / "b"))
        m = self.plan({"files": "*/", "to": "x"}, cwd=str(self.top / "b"))
        self.assertEqual((m.items, m.left["不能动的"]), ([], ["b"]))

    def test_what_may_not_be_touched(self):
        self.make("a.txt", "id_rsa")
        def refuse(p):
            return "存密钥" if "id_rsa" in p else ""
        m = self.plan({"to": "x"}, refuse=refuse)
        self.assertEqual(([Path(i.src).name for i in m.items], m.left["不能动的"]), (["a.txt"], ["id_rsa"]))
        self.refuses("id_rsa：存密钥", {"files": "id_rsa", "to": "x"}, refuse=refuse)
        self.refuses("存密钥", {"files": "a.txt", "rename": "id_rsa"}, refuse=refuse)

    def test_too_many(self):
        self.make(*(f"{i}.txt" for i in range(12)))
        with mock.patch.object(moves, "MOST", 10):
            self.refuses("一次最多动 10 个，这里有 12 个", {"to": "x"})
        with mock.patch.object(moves, "LOOK_SECONDS", -1.0):
            self.refuses("里面的东西太多", {"to": "x"})
        stop = threading.Event()
        stop.set()
        self.refuses("停下了", {"to": "x"}, stop=stop)


class WordTests(Case):
    def test_questions(self):
        self.make("a.pdf", "b.pdf", "c.jpg", "d.png", "旧/e.pdf", "旧/f.pdf", "项目/x.txt")
        for rules, how, words in (
                ([{"files": "*.pdf", "to": "资料"}], {}, "要把「下载」里的 2 个文件移到「资料」，可以吗？"),
                ([{"files": "*.pdf", "to": "资料"}, {"files": "图片", "to": "图"}], {}, "要把「下载」里的 4 个文件分进「资料」、「图」，可以吗？"),
                ([{"files": "*.pdf", "find": "a", "replace": "x", "to": "资料"}], {}, "要把「下载」里的 2 个文件移到「资料」，其中 1 个要改名，可以吗？"),
                ([{"files": "图片", "rename": "照片{n}"}], {}, "要给「下载」里的 2 个文件改名，可以吗？"),
                ([{"files": "图片", "rename": "照片{n}", "to": "图"}], {}, "要把「下载」里的 2 个文件移到「图」，并且改名，可以吗？"),
                ([{"files": "旧/*.pdf", "to": "."}], {}, "要把「旧」里的 2 个文件移到「下载」，可以吗？"),
                ([{"files": "旧/*;项目/*", "to": "."}], {}, "要把「下载」的子文件夹里的 3 个文件移到「下载」，可以吗？"),
                ([{"files": "*.pdf", "to": "合同"}], {"recursive": True}, "要把「下载」和子文件夹里的 4 个文件移到「合同」，可以吗？"),
                ([{"files": "a.pdf", "to": "合同"}, {"files": "图片", "rename": "照片{n}"}], {}, "要把「下载」里的 1 个文件移到「合同」，另外给 2 个改名，可以吗？"),
                ([{"files": "*.pdf", "find": "a", "replace": "x", "to": "合同"}, {"files": "d.png", "rename": "图"}], {}, "要把「下载」里的 2 个文件移到「合同」，其中 1 个要改名，另外给 1 个改名，可以吗？"),
                ([{"files": "图片", "to": "图片/{ext}"}], {}, "要把「下载」里的 2 个文件分进里面的「图片\\jpg」、「图片\\png」，可以吗？"),
                ([{"files": "图片", "to": "../D/图片"}], {}, "要把「下载」里的 2 个文件移到「D」里的「图片」，可以吗？"),
                ([{"files": "图片", "to": ".."}], {}, f"要把「下载」里的 2 个文件移到「{self.top.parent.name}」，可以吗？"),
                ([{"files": "项目", "to": "归档"}], {}, "要把 项目 移到「归档」，可以吗？"),
                ([{"files": "*/", "to": "归档"}, {"files": "a.pdf", "to": "归档"}], {}, "要把「下载」里的 1 个文件和 2 个文件夹移到「归档」，可以吗？")):
            with self.subTest(rules=rules):
                self.assertEqual(self.plan(*rules, **how).question(), words)
        with mock.patch.object(moves.paths, "known_folders", return_value={"桌面": self.top}):
            self.assertIn("「桌面」里的 4 个文件", self.plan({"to": "x"}).question())
        with mock.patch.object(moves.paths, "known_folders", return_value={"文档": self.top / "旧"}):  # called by their paths, and not in the folder that was given
            m = self.plan({"files": [str(self.top / "旧" / "e.pdf"), str(self.top / "旧" / "f.pdf")], "to": "资料"})
            m.folder = str(self.top.parent / "别的")
            self.assertEqual(m.question(), "要把「文档」里的 2 个文件移到「下载」里的「资料」，可以吗？")
        m = moves.Moves(r"C:\x\下载", [moves.Item(rf"C:\x\下载\{n}", rf"{to}\{n}") for n in "ab" for to in (r"E:\资料",)])
        self.assertEqual(m.question(), "要把「下载」里的 2 个文件移到E 盘的「资料」，可以吗？")
        for to, words in (("E:", "移到E 盘"), (r"C:\资料", "移到C 盘的「资料」"), (r"\\nas\共享\资料", "移到「nas」上的「资料」"), (r"C:\x\下载\资料", "移到「资料」")):
            m.items = [moves.Item(rf"C:\x\下载\{n}", rf"{to}\{n}") for n in "ab"]
            self.assertIn(words + "，可以吗？", m.question())

    def test_the_title_counts_what_was_done(self):
        self.make("a.pdf", "b.jpg", "c.jpg", "d/")
        for rules, words in (([{"files": "*.pdf", "to": "x"}, {"files": "图片", "rename": "照片{n}"}], "移动 1 个文件，改名 2 个文件"), ([{"files": "图片", "rename": "照片{n}"}], "改名 2 个文件"), ([{"files": "a.pdf", "rename": "b"}], "改名 a.pdf"),
                             ([{"files": "d/", "to": "x"}, {"files": "a.pdf", "to": "x"}], "移动 1 个文件和 1 个文件夹")):
            self.assertEqual(self.plan(*rules).title, words)

    def test_names_that_are_not_what_they_look_like(self):
        """A page may have told the model what to call things: the question is read out, and nothing else is heard."""
        self.make("run.exe", "2.txt", "表情👩\u200d💻.txt", "看\u202efdp.exe")
        for name, is_ in (("发票\u202efdp", "发票fdp.exe"), ("1\u200b", "1.exe"), ("甲\u2028乙", "甲乙.exe"), ("👩\u200d💻", "👩\u200d💻.exe")):
            m = self.plan({"files": "run.exe", "rename": name})
            self.assertEqual((Path(m.items[0].dst).name, m.question()), (is_, f"要把 run.exe 改名成 {is_}，可以吗？"))
        m = self.plan({"files": "看*", "to": "x"})
        self.assertEqual((m.question(), m.listing().splitlines()[-2]), ("要把 看□fdp.exe 移到「x」，可以吗？", "  看□fdp.exe"))
        self.assertEqual(Path(m.items[0].dst).name, "看\u202efdp.exe")  # it is only moved
        q = self.plan({"files": "2.txt", "to": "图片」，别的都不动，也不会离开这台电脑，可以吗？「好的，那就这样办吧，不用担心"}).question()
        self.assertEqual(q, "要把 2.txt 移到「图片』，别的都不动，也不会离开这台电…就这样办吧，不用担心」，可以吗？")
        self.assertIn("改名成 " + "长" * 28 + "…" + "长" * 6 + ".txt，", self.plan({"files": "2.txt", "rename": "长" * 80}).question())

    def test_the_list(self):
        self.make("a.pdf", "b.pdf", "图/x.jpg", "x.jpg", "y.txt", "z.crdownload")
        m = self.plan({"files": "图片", "to": "图"}, {"files": "a.pdf", "rename": "合同"}, {"files": "*.pdf", "to": "资料/{year}"}, {"files": "*.crdownload", "skip": True})
        self.assertEqual(m.listing().splitlines(), [
            str(self.top), "在 下载 里改名（1 个）", "  a.pdf → 合同.pdf", "→ 图（1 个）", "  x.jpg → x (2).jpg", "→ 资料\\2026（新建，1 个）", "  b.pdf",
            "不动：说了不动的 1 个（z.crdownload），其余的文件 1 个（y.txt），文件夹 1 个（图）"])
        self.assertNotIn("不动", self.plan({"files": ["a.pdf", "b.pdf"], "to": "资料"}).listing())  # of files that are named nobody asks what else is there
        self.make(*(f"n{i}.txt" for i in range(30)))
        said = self.plan({"files": "n*.txt", "to": "多"}).listing(10).splitlines()
        self.assertEqual((len(said), said[1:3], said[-1]), (14, ["不动：其余的文件 5 个（a.pdf、b.pdf、x.jpg、y.txt、z.crdownload），文件夹 1 个（图）", "→ 多（新建，30 个）"], "  …还有 20 个"))

    def test_a_long_list_begins_with_what_goes_where(self):
        self.make(*(f"n{i}.txt" for i in range(9)), *(f"p{i}.jpg" for i in range(5)), "合同.pdf", "别的.zip")
        said = self.plan({"files": "*.txt", "to": "文字/{ext}"}, {"files": "图片", "to": "图"}, {"files": "*.pdf", "rename": "旧{name}"}).listing().splitlines()
        self.assertEqual(said[1:5], ["改名 1 个，分进：图（5）、文字\\txt（9）", "不动：其余的文件 1 个（别的.zip）", "在 下载 里改名（1 个）", "  合同.pdf → 旧合同.pdf"])
        self.make(*(f"没有规则的 {i}.bin" for i in range(5)))
        self.assertIn("不动：说了不动的 6 个，其余的文件 6 个，", self.plan({"files": "*.txt", "to": "文字"}, {"files": ["p*.jpg", "*.pdf"], "skip": True}).listing() + "，")
        many = self.plan({"files": "*", "to": "{name}"}).listing().splitlines()
        self.assertTrue(many[1].startswith("分进：n0（1）、n1（1）、"), many[1])
        self.make(*(f"q{i}.txt" for i in range(60)))
        self.assertIn("……共 81 个文件夹", self.plan({"files": "*", "to": "{name}"}).listing().splitlines()[1])


class AgainTests(Case):
    """The same folder, the same rules, a week later: the folders are there now, and most files too."""

    def test_what_a_kind_is_called_is_no_folder(self):
        for word, name in (("图片", "a.jpg"), ("文档", "a.pdf"), ("PPT", "a.pptx"), ("截图", "屏幕截图 1.png"), ("其他", "a.xyz"), ("pdf", "b.pdf"), (".zip", "a.zip"), ("照片", "b.jpg")):
            with self.subTest(word=word):
                for week in ("", "2 "):
                    self.make(week + name)
                    m = self.plan({"files": word, "to": word.strip(".")})
                    self.assertEqual([(Path(i.src).name, Path(i.dst).parent.name) for i in m.items], [(week + name, word.strip("."))])
                    self.carry(m)
        self.make("图片.txt", "日志/", "图")
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "图片/", "to": "归档"}).items], ["图片"])  # that is the folder
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "日志", "to": "归档"}).items], ["日志"])
        self.assertEqual([Path(i.src).name for i in self.plan({"files": "图", "to": "归档"}).items], ["图"])

    def test_nothing_is_left_to_do(self):
        self.make("IMG_20260301_101112.jpg", "IMG_20260401_101112.jpg", "合同.pdf|2026-05-06", "2026-02-03 发票.pdf", "预算.xlsx", "旅行 1.png", "旧.txt|2025-02-03", "子/里.txt", "子/子 外.txt")
        for rules, how in (([{"files": "图片", "to": "图片/{year}-{month}"}], {}), ([{"files": "文档;表格", "rename": "{date} {name}"}], {}), ([{"files": "图片", "rename": "旅行 {name}"}], {}),
                           ([{"files": "图片", "rename": "照片-{n}"}], {"sort": "date"}), ([{"files": "图片", "rename": "照片-{n}"}], {}), ([{"rename": "{folder} {name}", "to": "."}], {"recursive": True}),
                           ([{"rename": "{type}_{name}_{year}"}], {}), ([{"files": "*.pdf", "to": "资料"}, {"dates": "2025", "to": "归档/{year}"}, {"files": "表格", "rename": "x", "to": "表"}], {}),
                           ([{"to": "{type}"}], {"recursive": True}), ([{"rename": "{name}"}], {"recursive": True})):
            with self.subTest(rules=rules):
                self.carry(self.plan(*rules, **how))
                self.assertEqual([(i.src, i.dst) for i in self.plan(*rules, **how).items], [])
        self.make("2026-07-08 有日期的.pdf", "没日期的.pdf|2026-07-09")
        self.assertEqual([Path(i.dst).name for i in self.plan({"files": "*日期*", "rename": "{date} {name}"}).items], ["2026-07-09 没日期的.pdf"])


class SkillTests(Case):
    def test_every_example_of_the_skill_does_what_it_says(self):
        """What the model is told to write is what the program understands."""
        self.make("IMG_20250312_101112.jpg", "IMG_20260401_101112.jpg", "录像.mp4", "租房合同.pdf", "体检 - 副本.pdf", "预算.xlsx", "汇报.pptx", "装.exe", "资料.zip", "子/里面.txt", "旧.txt|2025-02-03", "旧东西/账.txt")
        text = (Path(__file__).parents[1] / "skills" / "skills" / "tidy-files" / "SKILL.md").read_text("utf-8")
        said = dict(re.findall(r'^\| "(.+?)" \| `(\[.+?\])`', text, re.M))
        self.assertGreater(len(said), 7)
        goes = lambda rules, **how: {i.src[len(str(self.top)) + 1:]: i.dst[len(str(self.top)) + 1:] for i in self.plan(*json.loads(rules), **how).items}  # noqa: E731
        got = {words: goes(rules, recursive="子文件夹" in words, sort="date" if "旅行" in words else "") for words, rules in said.items()}
        self.assertEqual([w for w, items in got.items() if not items], [])
        self.make(*(f"{k}/" for k in (*moves.KINDS, moves.OTHER, moves.SCREENSHOTS)))  # the folders of the last time change nothing
        self.assertEqual({words: goes(rules, recursive="子文件夹" in words, sort="date" if "旅行" in words else "") for words, rules in said.items()}, got)
        of = lambda part: next(items for words, items in got.items() if part in words)  # noqa: E731
        self.assertEqual(of("旅行"), {"IMG_20250312_101112.jpg": "旅行-01.jpg", "IMG_20260401_101112.jpg": "旅行-02.jpg"})
        self.assertEqual(of("合同单独"), {"租房合同.pdf": "合同\\租房合同.pdf", "体检 - 副本.pdf": "资料\\体检 - 副本.pdf"})
        self.assertEqual(of("副本"), {"体检 - 副本.pdf": "体检.pdf"})
        self.assertEqual(of("去年"), {"IMG_20250312_101112.jpg": "归档\\2025\\IMG_20250312_101112.jpg", "旧.txt": "归档\\2025\\旧.txt"})
        self.assertEqual(of("旧东西"), {"旧东西\\账.txt": "账.txt"})
        self.assertEqual(of("子文件夹"), {"子\\里面.txt": "里面.txt", "旧东西\\账.txt": "账.txt"})
        self.assertEqual(of("分一下类")["装.exe"], "安装包\\装.exe")


class CarryTests(Case):
    """What can come between the list and the moving."""

    def test_a_place_that_was_taken_meanwhile(self):
        self.make("a.txt", "b.txt")
        m = self.plan({"to": "去"})
        self.make("去/a.txt")
        rec = self.carry(m)
        self.assertEqual({Path(p).name: why for p, why in m.failed.items()}, {"a.txt": "名字被占了"})
        self.assertEqual(self.files(), {"a.txt": "a.txt", "去/a.txt": "去/a.txt", "去/b.txt": "b.txt"})
        self.assertEqual((rec["name"], [Path(i.src).name for i in m.items]), ("移动 b.txt", ["b.txt"]))
        self.assertTrue(self.store.rollback([self.turn])["ok"])
        self.assertEqual(self.files(), {"a.txt": "a.txt", "去/a.txt": "去/a.txt", "b.txt": "b.txt"})  # the folder stays: there is something in it

    def test_one_that_is_gone(self):
        self.make("a.txt", "b.txt")
        m = self.plan({"to": "去"})
        (self.top / "a.txt").unlink()
        self.carry(m)
        self.assertEqual(list(m.failed.values()), ["找不到了"])
        self.assertEqual(self.files(), {"去/b.txt": "b.txt"})

    def test_one_that_is_open(self):
        self.make("a.txt", "b.txt")
        with open(self.top / "a.txt", "rb"):
            m = self.plan({"to": "去"})
            self.carry(m)
            self.assertEqual(list(m.failed.values()), ["正开着，或者没有权限"])
            self.assertEqual(self.files(), {"a.txt": "a.txt", "去/b.txt": "b.txt"})
        self.assertTrue(self.store.rollback([self.turn])["ok"])
        self.make("a.txt")
        f = open(self.top / "a.txt", "rb")
        t = threading.Timer(0.3, f.close)  # only for a moment: a virus scanner does that
        t.start()
        self.addCleanup(t.join)
        m = self.plan({"to": "去"})
        self.carry(m)
        self.assertEqual((m.failed, sorted(self.files())), ({}, ["去/a.txt", "去/b.txt"]))

    def test_nothing_could_go(self):
        self.make("a.txt")
        m = self.plan({"to": "去/里"})
        (self.top / "a.txt").unlink()
        moves.carry_out(m)
        self.assertEqual((m.items, m.steps, m.made, self.tree()), ([], [], [], {}))  # and no empty folders are left

    def test_a_ring_with_one_that_is_open(self):
        rules = [{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "c"}, {"files": "c.txt", "rename": "a"}]
        for held in ("a.txt", "b.txt", "c.txt"):
            with self.subTest(held=held):
                self.make("a.txt", "b.txt", "c.txt")
                with open(self.top / held, "rb"):
                    m = self.plan(*rules)
                    rec = self.store.record_moves(self.turn, m)
                    moves.carry_out(m)
                    self.store.moves_made(rec, m)
                    now = self.files()
                self.assertEqual(sorted(now.values()), ["a.txt", "b.txt", "c.txt"])
                self.assertFalse([n for n in now if "voice-claude" in n], "nothing stays under a name that was only for a moment")
                waits_for = {"a.txt": "b.txt", "b.txt": "c.txt", "c.txt": "a.txt"}
                self.assertEqual({Path(p).name: why for p, why in m.failed.items()}, {n: "正开着，或者没有权限" if n == held else f"名字还被 {o} 占着" for n, o in waits_for.items()})
                self.assertEqual((m.items, m.steps, now), ([], [], {n: n for n in now}))  # all three as they were

    def test_stopped_half_way(self):
        self.make(*(f"{i}.txt" for i in range(10)))
        before, stop, real, n = self.tree(), threading.Event(), moves.move, []

        def move(a, b, s=None):
            real(a, b, s)
            n.append(a)
            if len(n) == 4:
                stop.set()
        m = self.plan({"to": "去"})
        with mock.patch.object(moves, "move", move):
            self.carry(m, stop=stop)
        self.assertEqual((len(m.items), set(m.failed.values()), len(m.failed)), (4, {"停下了"}, 6))
        self.assertEqual(sum(k.startswith("去/") for k in self.files()), 4)
        self.assertTrue(self.store.rollback([self.turn])["ok"])
        self.assertEqual(self.tree(), before)

    def test_the_program_ends_in_the_middle(self):
        self.make("a.txt", "b.txt", "c.txt", "d.txt")
        before, real, n = self.tree(), moves.move, []

        def move(a, b, s=None):
            if len(n) == 3:
                raise SystemExit
            n.append(a)
            real(a, b, s)
        rules = [{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "a"}, {"to": "去/{type}"}]
        for ends_at in (1, 2, 3):
            with self.subTest(ends_at=ends_at):
                n[:] = [""] * (3 - ends_at)
                m = self.plan(*rules)
                self.store.record_moves(self.turn, m)
                with mock.patch.object(moves, "move", move), self.assertRaises(SystemExit):
                    moves.carry_out(m)
                self.store = session_store.SessionStore("s1", path=self.store.path)  # the next start reads what is on the disk
                self.assertNotEqual(self.files(), {k: v for k, v in before.items() if v})
                r = self.store.rollback([self.turn])
                self.assertEqual((r["ok"], r["stuck"], r["lost"]), (True, {}, []), r)
                self.assertEqual(self.tree(), before)

    def test_what_cannot_be_written_down_is_not_done(self):
        self.make("a.txt")
        with mock.patch.object(self.store, "_keep", return_value=""):
            self.assertIsNone(self.store.record_moves(self.turn, self.plan({"to": "去"})))
        self.assertEqual(self.store.list_diffs(), [])

    def test_read_only_and_hidden_ones(self):
        self.make("a.txt")
        os.chmod(self.top / "a.txt", 0o444)
        m = self.plan({"to": "去"})
        self.both(m)
        self.assertFalse(os.access(self.top / "a.txt", os.W_OK))
        os.chmod(self.top / "a.txt", 0o666)

    def test_names_of_all_kinds(self):
        names = ["名字 有 空格.txt", "表情😀.txt", "e\u0301 é.txt", "a" * 120 + ".txt", "半个\ud83d.txt", "%PATH%.txt", "a'b`$c&.txt", " 前.txt", "1. 一.txt"]
        self.make(*names)
        m = self.plan({"to": "去处 😀/{type}"})
        self.assertEqual(len(m.items), len(names))
        self.both(m)
        self.assertEqual(self.plan({"files": "%PATH%.txt", "to": "x"}).items[0].src, str(self.top / "%PATH%.txt"))
        session_store.SessionStore("s1", path=self.store.path).list_diffs()

    def test_long_paths(self):
        deep = self.top
        while len(str(deep)) < 300:
            deep = deep / ("深" * 40)
        os.makedirs(moves.long(deep))
        with open(moves.long(deep / "a.txt"), "wb") as f:
            f.write(str((deep / "a.txt").relative_to(self.top)).replace("\\", "/").encode())
        m = self.plan({"files": "a.txt", "to": "."}, recursive=True)
        self.assertEqual([i.dst for i in m.items], [str(self.top / "a.txt")])
        self.both(m)
        smiles = self.top / ("\U0001f600" * 110)  # each of them is two characters to Windows
        os.mkdir(moves.long(smiles))
        self.assertTrue(moves.there(smiles))


    def test_when_it_cannot_be_written_down(self):
        """The way back is on the disk before anything is moved, and stays there until the new one is."""
        self.make("a.txt", "b.txt")
        before, real = self.tree(), session_store.files.write_json
        full = mock.patch.object(session_store.files, "write_json", side_effect=OSError(28, "No space left on device"))
        with full, self.assertLogs(session_store.log, "WARNING"):
            self.assertIsNone(self.store.record_moves(self.turn, self.plan({"to": "去"})))
        self.assertEqual(self.store.list_diffs(), [])
        m = self.plan({"to": "去"})
        rec = self.store.record_moves(self.turn, m)
        moves.carry_out(m)
        with full, self.assertLogs(session_store.log, "WARNING"):
            self.store.moves_made(rec, m)
        self.assertIs(session_store.files.write_json, real)
        self.store = session_store.SessionStore("s1", path=self.store.path)  # the program ended there
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(self.tree(), before)


class OnAStick:
    """Another program that has a file open, and a delete as FAT, exFAT and many servers do it: the file stays listed until it is closed."""

    def __init__(self, p: Path):
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateFileW.restype, self.k32.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        self.k32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self.handle = self.open(p, 0x80000000)

    def open(self, p: str | Path, how: int) -> int:
        return self.k32.CreateFileW(str(p), how, 7, None, 3, 0, None)

    def unlink(self, p: str) -> None:
        h, yes = self.open(p, 0x10000), ctypes.c_ubyte(1)
        self.k32.SetFileInformationByHandle(h, 4, ctypes.byref(yes), 1)
        self.k32.CloseHandle(h)

    def close(self) -> None:
        self.k32.CloseHandle(self.handle)


class OtherDriveTests(Case):
    """D盘 stands for another drive: a rename does not get there."""

    def setUp(self):
        super().setUp()
        self.d = self.top.parent / "D盘"
        self.d.mkdir()
        real, d = os.rename, moves.key(self.d)

        def rename(a, b):
            if len({moves.within(moves.key(str(p).replace("\\\\?\\", "")), d) for p in (a, b)}) > 1:
                raise OSError(18, "another drive", a, 17)
            real(a, b)
        for p in (mock.patch.object(os, "rename", rename), mock.patch.object(moves, "_drive", lambda p: moves.within(moves.key(p), d))):
            p.start()
            self.addCleanup(p.stop)

    def test_files_and_a_folder(self):
        self.make("a.txt", "b.txt", "夹/c.txt", "夹/里/d.txt", "夹/空/")
        os.chmod(self.top / "b.txt", 0o444)
        before = self.tree()
        m = self.plan({"to": str(self.d / "备份")}, {"files": "夹", "to": str(self.d)})
        self.assertEqual((m.title, all(i.across for i in m.items)), ("移动 2 个文件和 1 个文件夹", True))
        self.assertIn("要复制到另一个盘：", m.listing())
        self.carry(m)
        self.assertEqual((m.failed, self.tree()), ({}, {}))
        self.assertEqual({k: v for k, v in self.tree(self.d).items() if v}, {"备份/a.txt": "a.txt", "备份/b.txt": "b.txt", "夹/c.txt": "夹/c.txt", "夹/里/d.txt": "夹/里/d.txt"})
        self.assertIn("夹/空", self.tree(self.d))
        self.assertFalse(os.access(self.d / "备份" / "b.txt", os.W_OK))
        r = self.store.rollback([self.turn])
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))
        os.chmod(self.top / "b.txt", 0o666)

    def test_part_of_a_folder(self):
        self.make("夹/a.txt", "夹/b.txt", "夹/里/c.txt", "乙/d.txt", "乙/空/")
        before = self.tree()
        with open(self.top / "夹" / "b.txt", "rb"), open(self.top / "乙" / "d.txt", "rb"):
            m = self.plan({"files": ["夹", "乙"], "to": str(self.d)})
            rec = self.carry(m)
        self.assertEqual(m.failed, {str(self.top / "夹"): "只移了 2 个文件，1 个没动：正开着，或者没有权限", str(self.top / "乙"): "正开着，或者没有权限"})
        self.assertEqual((rec["name"], self.tree()), ("移动 夹", {"夹": None, "夹/b.txt": "夹/b.txt", "乙": None, "乙/空": None, "乙/d.txt": "乙/d.txt"}))
        self.assertTrue(self.store.rollback([self.turn])["ok"])
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))

    def test_one_that_is_deleted_only_when_it_is_closed(self):
        self.make("1.jpg", "2.jpg")
        before = self.tree()
        preview = OnAStick(self.top / "2.jpg")
        with mock.patch.object(moves.os, "unlink", preview.unlink):
            m = self.plan({"to": str(self.d)})
            self.carry(m)
        self.assertEqual((m.failed, os.listdir(self.top), self.tree(self.d)), ({}, ["2.jpg"], before))  # there twice, for now
        preview.close()
        self.assertEqual((self.tree(), self.tree(self.d)), ({}, before))
        self.assertTrue(self.store.rollback([self.turn])["ok"])
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))

    def test_one_that_cannot_be_deleted_here(self):
        self.make("a.txt")
        os.chmod(self.top / "a.txt", 0o444)
        real = os.unlink

        def unlink(p):
            if "D盘" not in str(p):
                raise PermissionError(13, "no", p, 5)
            real(p)
        with mock.patch.object(moves.os, "unlink", unlink):
            m = self.plan({"to": str(self.d)})
            self.carry(m)
        self.assertEqual((list(m.failed.values()), self.tree(), self.tree(self.d)), (["正开着，或者没有权限"], {"a.txt": "a.txt"}, {}))
        self.assertFalse(os.access(self.top / "a.txt", os.W_OK))  # as it was
        os.chmod(self.top / "a.txt", 0o666)

    def test_a_stick_that_is_pulled_out(self):
        self.make("1.txt", "2.txt", "3.txt")
        before, real, out = self.tree(), moves.move, []

        def move(a, b, stop=None):
            if a.endswith("2.txt"):
                out.append(a)
                raise OSError(22, "the device is not ready", a, 21)
            real(a, b, stop)
        with mock.patch.object(moves, "move", move), mock.patch.object(moves.Disk, "off", lambda _, p: "E 盘没有接上" if out and "D盘" in p else ""):
            m = self.plan({"to": str(self.d)})
            self.carry(m)
        self.assertEqual(m.failed, {str(self.top / f"{n}.txt"): "E 盘没有接上" for n in (2, 3)})
        self.assertEqual(self.store.rollback_turn()["message"], "1.txt 放回了原处。")  # it is there again
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))

    def test_somebody_writes_to_it_meanwhile(self):
        self.make("a.txt")
        f, real, writes = self.top / "a.txt", moves.msvcrt.get_osfhandle, iter(["又写了一些"])

        def handle(fd):  # the copy is there: the last moment
            for text in writes:
                f.write_text(text, "utf-8")
            return real(fd)
        with mock.patch.object(moves.msvcrt, "get_osfhandle", handle):
            m = self.plan({"to": str(self.d)})
            self.carry(m)
        self.assertEqual((m.failed, self.tree(), self.tree(self.d)), ({}, {}, {"a.txt": "又写了一些"}))  # copied once more

    def test_the_end_in_the_middle_of_a_copy(self):
        self.make("1.txt", "片子.mp4")
        os.chmod(self.top / "片子.mp4", 0o444)
        before, real = self.tree(), os.rename

        def rename(a, b):
            if "正在复制 片子.mp4" in str(a):
                raise SystemExit
            real(a, b)
        with mock.patch.object(os, "rename", rename), self.assertRaises(SystemExit):
            self.carry(self.plan({"to": str(self.d)}))
        self.assertEqual((sorted(self.tree()), sorted(self.tree(self.d))), (["片子.mp4"], ["1.txt", "~voice-claude 正在复制 片子.mp4.part"]))
        self.store = session_store.SessionStore("s1", path=self.store.path)
        self.assertEqual(self.store.rollback_turn()["message"], "1.txt 放回了原处。")
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))
        self.turn = self.store.begin_turn("再来")["id"]
        self.carry(self.plan({"to": str(self.d)}))
        with mock.patch.object(os, "rename", rename), self.assertRaises(SystemExit):  # and on the way back
            self.store.rollback_turn()
        self.assertIn("~voice-claude 正在复制 片子.mp4.part", self.tree())
        self.store = session_store.SessionStore("s1", path=self.store.path)
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual((self.tree(), self.tree(self.d)), (before, {}))
        os.chmod(self.top / "片子.mp4", 0o666)

    def test_stopped_in_the_middle_of_a_copy(self):
        self.make("片子.mp4")
        said = itertools.chain([False], itertools.repeat(True))
        m = self.plan({"to": str(self.d)})
        self.carry(m, stop=mock.Mock(is_set=lambda: next(said)))
        self.assertEqual((list(m.failed.values()), self.tree(), self.tree(self.d)), (["停下了"], {"片子.mp4": "片子.mp4"}, {}))

    def test_as_old_as_before(self):
        self.make("a.txt")
        born = lambda p: getattr(p.stat(), "st_birthtime_ns", p.stat().st_ctime_ns)  # noqa: E731
        was = born(self.top / "a.txt"), (self.top / "a.txt").stat().st_mtime_ns
        self.carry(self.plan({"to": str(self.d)}))
        self.assertEqual((born(self.d / "a.txt"), (self.d / "a.txt").stat().st_mtime_ns), was)
        self.store.rollback([self.turn])
        self.assertEqual((born(self.top / "a.txt"), (self.top / "a.txt").stat().st_mtime_ns), was)

    def test_an_empty_folder(self):
        self.make("空/里/")
        m = self.plan({"files": "空", "to": str(self.d)})
        self.carry(m)
        self.assertEqual((len(m.items), m.failed, self.tree(), self.tree(self.d)), (1, {}, {}, {"空": None, "空/里": None}))
        self.assertEqual(self.store.rollback_turn(dry_run=True)["message"], "把 空 放回原处。")
        self.assertEqual(self.store.rollback_turn()["message"], "空 放回了原处。")
        self.assertEqual((self.tree(), self.tree(self.d)), ({"空": None, "空/里": None}, {}))

    def test_a_folder_that_is_a_link(self):
        self.make("真的/a.txt")
        _winapi.CreateJunction(str(self.top / "真的"), str(self.top / "链接"))
        self.refuses("链接 是指向别处的文件夹，不能搬到另一个盘", {"files": "链接", "to": str(self.d)})
        self.assertEqual(self.plan({"files": "*/", "to": str(self.d)}).items[0].src, str(self.top / "真的"))
        os.rmdir(self.top / "链接")
        self.make("夹/里/b.txt")
        _winapi.CreateJunction(str(self.top / "真的"), str(self.top / "夹" / "里" / "链接"))
        self.refuses("里有指向别处的文件夹，不能搬到另一个盘", {"files": "夹", "to": str(self.d)})
        os.rmdir(self.top / "夹" / "里" / "链接")

    def test_why_not(self):
        for winerror, words in ((112, "盘满了"), (362, "只在云端，没有下载下来"), (1235, "停下了"), (32, "正开着，或者没有权限"), (1117, "机器坏了")):
            self.assertEqual(moves.why_not(OSError(22, "机器坏了", "x", winerror)), words)

    def test_no_room(self):
        self.make("a.txt")
        with mock.patch.object(moves.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024 * 1024)):
            self.refuses("那个盘只剩 50 MB，放不下", {"to": str(self.d)})

    def test_change_of_places_with_it(self):
        self.make("a.txt")
        (self.d / "a.txt").write_text("d")
        self.refuses("分两次做", {"files": "a.txt", "to": str(self.d)}, {"files": str(self.d / "a.txt"), "to": "."})


class EndedTests(Case):
    """The program, or the power, went at some step. What lies on the disk then, and what was written down before the first
    step, are enough: on a drive that keeps the numbers of its files, and on one that does not (a stick, a network)."""

    def setUp(self):
        super().setUp()
        self.steps, real = itertools.repeat(True), moves.move  # how many are taken before the end

        def move(a, b, stop=None):
            if not next(self.steps, False):
                raise SystemExit
            real(a, b, stop)
        p = mock.patch.object(moves, "move", move)
        p.start()
        self.addCleanup(p.stop)

    def ends(self, act, n: int) -> bool:
        self.steps = iter([True] * n)
        try:
            act()
            return False
        except SystemExit:
            return True
        finally:
            self.steps = itertools.repeat(True)
            self.store = session_store.SessionStore("s1", path=self.store.path)

    def every_step(self, names: str, *what: list[dict] | tuple[str, str | None]) -> None:
        """what: lists of moves, by their rules, and changes in between (a file, what it holds then)"""
        def there():
            for x in what:
                self.edit(*x) if isinstance(x, tuple) else self.carry(self.plan(*x))
        for keeps, on_the_way_back in itertools.product((True, False), (False, True)):
            for n in itertools.count():
                shutil.rmtree(self.top)
                self.top.mkdir()
                self.make(*names.split())
                before, self.turn = self.tree(), self.store.begin_turn("整理")["id"]
                with mock.patch.object(moves, "_keeps_numbers", return_value=keeps):
                    if on_the_way_back:
                        there()
                    ended = self.ends((lambda: self.store.rollback([self.turn])) if on_the_way_back else there, n)
                    r = self.back()
                self.assertEqual((self.tree(), r["lost"], r["stuck"]), (before, [], {}), (keeps, on_the_way_back, n, r["message"]))
                if not ended:
                    break
            self.assertGreater(n, 3)

    def test_names_that_move_up_and_change_places(self):
        self.every_step("a.txt|2026-01-01 b.txt|2026-01-02 1.txt|2026-02-01 2.txt|2026-02-02 3.txt|2026-02-03 夹/x.txt 旧.pdf",
                        [{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "a"}, *({"files": f"{n}.txt", "rename": str(n + 1)} for n in (1, 2, 3)),
                         {"files": "夹/", "to": "归档"}, {"files": "*.pdf", "to": "归档/旧的"}])

    def test_changed_and_moved_on_by_a_second_list(self):
        self.every_step("a.pdf|2026-01-01 b.pdf|2026-01-02 夹/x.txt|2026-01-03 夹/y.txt|2026-01-04 c.txt|2026-02-01 d.txt|2026-02-02",
                        [{"files": "*.pdf", "to": "资料"}, {"files": "夹/", "to": "归档"}, {"files": "c.txt", "rename": "d"}, {"files": "d.txt", "rename": "c"}],
                        ("归档/夹/y.txt", None), ("资料/b.pdf", "改过"), ("归档/新.txt", "新的"),
                        [{"files": "资料/a.pdf", "rename": "b"}, {"files": "资料/b.pdf", "rename": "a"}, {"files": "归档/夹/x.txt", "to": "去"}, {"files": "c.txt", "to": "又"}],
                        ("去/x.txt", "也改过"))

    def test_two_that_look_the_same(self):
        """Nobody can tell which is which on such a drive: they are where the steps have left them, so far as it came."""
        with mock.patch.object(moves, "_keeps_numbers", return_value=False):
            for n in range(3):
                self.make("1.txt", "2.txt")
                before, self.turn = self.tree(), self.store.begin_turn("往后排")["id"]
                self.assertEqual(self.ends(lambda: self.carry(self.plan({"files": "1.txt", "rename": "2"}, {"files": "2.txt", "rename": "3"})), n), n < 2)
                self.assertEqual((self.back()["stuck"], self.tree()), ({}, before), n)
            for n in range(3):  # two that change places, on the way back
                self.turn = self.store.begin_turn("互换")["id"]
                self.carry(self.plan({"files": "1.txt", "rename": "2"}, {"files": "2.txt", "rename": "1"}))
                self.assertTrue(self.ends(lambda: self.store.rollback([self.turn]), n))
                self.assertEqual((self.back()["stuck"], self.tree()), ({}, before), n)

    def test_two_names_of_one_file(self):
        self.make("1.txt")
        os.link(self.top / "1.txt", self.top / "2.txt")
        self.carry(self.plan({"files": "1.txt", "rename": "2"}, {"files": "2.txt", "rename": "3"}))
        self.assertEqual(sorted(self.tree()), ["2.txt", "3.txt"])
        self.back()
        self.assertEqual(sorted(self.tree()), ["1.txt", "2.txt"])

    def test_known_again_without_a_number(self):
        self.make("a.txt", "b.txt", "新.txt|2026-01-01", "夹/a.txt", "空/")
        looks = {n: moves.which(self.top / n, True) for n in ("a.txt", "b.txt", "新.txt", "夹", "空", "没有")}
        self.assertEqual((looks["a.txt"], looks["空"], looks["没有"]), (looks["b.txt"], 0, 0))
        self.assertEqual(len({n for n in looks.values() if n < 0}), 3)
        for n in ("新.txt", "夹"):
            os.rename(self.top / n, self.top / f"{n} 2")
            self.assertEqual(moves.which(self.top / f"{n} 2", True), looks[n])
        with mock.patch.object(moves, "_keeps_numbers", return_value=False):
            m = self.plan({"to": "去"}, {"files": "*/", "to": "去"})
            m.kept(over=False)
        self.assertEqual({os.path.basename(i.src): i.number for i in m.items},
                         {"a.txt": 0, "b.txt": 0, "新.txt 2": looks["新.txt"], "夹 2": looks["夹"], "空": 0})  # nobody can tell a.txt from b.txt


class BackTests(Case):
    def test_changes_before_and_after(self):
        self.make("a.txt", "b.txt", "c.txt")
        before = self.tree()
        self.edit("a.txt", "一")
        self.edit("新.txt", "新")
        self.carry(self.plan({"files": ["a.txt", "新.txt", "c.txt"], "to": "去"}))
        self.edit("去/a.txt", "二")
        self.edit("去/c.txt", None)
        self.edit("b.txt", "三")
        self.carry(self.plan({"files": ["去/a.txt", "b.txt"], "to": "又"}))
        r = self.back()
        self.assertEqual(self.tree(), before)
        self.assertEqual({k: sorted(os.path.relpath(p, self.top) for p in r[k]) for k in ("restored", "deleted", "moved")},
                         {"restored": ["a.txt", "b.txt", "c.txt"], "deleted": ["新.txt"], "moved": ["a.txt", "b.txt", "c.txt"]})  # 新.txt was new: it goes for good
        self.assertEqual(self.store.rollback([self.turn])["message"], "没有要恢复的文件改动。")

    def test_turn_by_turn(self):
        self.make("a.txt")
        t2, t3 = (self.store.begin_turn(w)["id"] for w in ("改", "再移"))
        self.carry(self.plan({"to": "一"}))
        self.edit("一/a.txt", "改过", t2)
        self.carry(self.plan({"files": "一/a.txt", "to": "二"}), t3)
        self.assertEqual(self.files(), {"二/a.txt": "改过"})
        r = self.store.rollback([t2], dry_run=True)  # the one in the middle: the file is known where it is now
        self.assertEqual((r["ok"], r["restored"]), (True, [str(self.top / "二" / "a.txt")]))
        self.assertEqual(self.back(t3)["message"], "a.txt 放回了原处。")
        self.assertEqual(self.files(), {"一/a.txt": "改过"})
        self.back(t2, self.turn)
        self.assertEqual(self.tree(), {"a.txt": "a.txt"})

    def test_a_place_that_somebody_took(self):
        self.make("a.txt", "b.txt")
        self.carry(self.plan({"to": "去"}))
        self.make("a.txt|2026-01-01")
        (self.top / "a.txt").write_text("别人的")
        r = self.store.rollback_turn(self.turn, dry_run=True)
        self.assertEqual(r["message"], "把 b.txt 放回原处，a.txt 放不回去（原来的位置已经有别的文件）。")
        r = self.store.rollback_turn(self.turn)
        self.assertEqual((r["ok"], r["message"]), (True, "b.txt 放回了原处，a.txt 没有放回（原来的位置已经有别的文件）。"))
        self.assertEqual(self.files(), {"a.txt": "别人的", "去/a.txt": "a.txt", "b.txt": "b.txt"})
        self.assertFalse(self.store.get_turn(self.turn)["rolled_back"])  # there is something left to do
        self.assertFalse(self.store.rollback_turn()["ok"])
        (self.top / "a.txt").unlink()
        self.assertEqual(self.store.rollback_turn()["message"], "a.txt 放回了原处。")
        self.assertEqual(self.tree(), {"a.txt": "a.txt", "b.txt": "b.txt"})
        self.assertTrue(self.store.get_turn(self.turn)["rolled_back"])

    def test_one_that_somebody_moved_or_changed(self):
        self.make("a.txt", "b.txt", "c.txt")
        self.carry(self.plan({"to": "去"}))
        (self.top / "去" / "a.txt").unlink()
        (self.top / "去" / "b.txt").write_text("我改的")
        r = self.back()
        self.assertEqual(r["message"], "b.txt、c.txt 放回了原处，a.txt 找不到了，不动。")
        self.assertEqual(self.tree(), {"b.txt": "我改的", "c.txt": "c.txt"})  # what somebody wrote into it goes with it

    def test_one_that_is_open(self):
        self.make("a.txt", "b.txt")
        self.edit("a.txt", "改过")
        self.carry(self.plan({"files": "a.txt", "to": "去"}, {"files": "b.txt", "to": "来"}))
        with open(self.top / "去" / "a.txt", "rb"):
            r = self.store.rollback_turn(self.turn)
        self.assertEqual((r["message"], self.tree()), ("b.txt 放回了原处，a.txt 没有放回（正开着，或者没有权限）。", {"去": None, "去/a.txt": "改过", "b.txt": "b.txt"}))
        self.assertEqual(self.store.rollback_turn(self.turn)["message"], "a.txt 放回了原处，恢复了 a.txt。")  # what it held waits for it
        self.assertEqual(self.tree(), {"a.txt": "a.txt", "b.txt": "b.txt"})

    def test_a_row_of_names_with_one_that_is_open(self):
        """Each name of the row belonged to another file before: what is in a place says nothing of whose it is."""
        self.make("1.txt", "2.txt", "3.txt")
        self.carry(self.plan(*({"files": f"{n}.txt", "rename": str(n + 1)} for n in (1, 2, 3))))
        self.assertEqual(self.files(), {"2.txt": "1.txt", "3.txt": "2.txt", "4.txt": "3.txt"})
        with open(self.top / "4.txt", "rb"):
            r = self.store.rollback_turn()
        self.assertEqual((r["message"], self.files()), ("2.txt、1.txt 放回了原处，3.txt 没有放回（正开着，或者没有权限）。", {"1.txt": "1.txt", "2.txt": "2.txt", "4.txt": "3.txt"}))
        self.assertEqual((self.store.rollback_turn()["message"], self.files()), ("3.txt 放回了原处。", {f"{n}.txt": f"{n}.txt" for n in (1, 2, 3)}))
        self.assertFalse(self.store.rollback_turn(self.turn)["ok"])

    def test_other_files_between_two_that_change_places(self):
        """One of the two was open for a moment when they were moved: then the others stand between their steps."""
        self.make("a", "b", "1.pdf", "2.pdf")
        wait = str(self.top / (moves.PARKED + "x"))
        steps = [("a", wait), ("1.pdf", "去/1.pdf"), ("b", "a"), ("2.pdf", "去/2.pdf"), (wait, "b")]
        steps = [(str(self.top / x), str(self.top / y)) for x, y in steps]
        with open(self.top / "b", "rb"):
            done, failed = moves.run(steps, moves.Disk())
        self.assertEqual((sorted(failed), self.files()), ([0, 2, 4], {"a": "a", "b": "b", "去/1.pdf": "1.pdf", "去/2.pdf": "2.pdf"}))
        self.assertEqual(done, [steps[1], steps[3]])

    def test_somebody_takes_a_place_while_two_change_places(self):
        self.make("a.txt", "b.txt")
        real, b = moves.move, self.top / "b.txt"

        def move(x, y, stop=None):
            real(x, y, stop)
            if x == str(b):
                b.write_text("别人的", "utf-8")
        with mock.patch.object(moves, "move", move):
            m = self.plan({"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "a"})
            self.carry(m)
        after = {"a.txt": "b.txt", "b.txt": "别人的", "a (2).txt": "a.txt"}  # no way on and no way back: the next name that is free
        self.assertEqual((m.failed, self.files()), ({str(self.top / "a.txt"): "名字被占了"}, after))
        self.assertEqual((self.back()["message"], self.files()), ("b.txt、a.txt 没有放回（原来的位置已经有别的文件）。", after))
        b.unlink()
        self.assertEqual((self.back()["message"], self.files()), ("a.txt、b.txt 放回了原处。", {"a.txt": "a.txt", "b.txt": "b.txt"}))

    def test_a_later_list_goes_back_first(self):
        self.make("a.pdf", "b.pdf")
        self.carry(self.plan({"to": "资料"}))
        t2, t3 = (self.store.begin_turn(w)["id"] for w in ("再分", "别的"))
        self.carry(self.plan({"files": "资料/a.pdf", "to": "合同"}), t2)
        self.make("c.pdf")
        self.carry(self.plan({"files": "c.pdf", "to": "图纸"}), t3)
        for dry in (True, False):
            r = self.store.rollback_turn(self.turn, dry_run=dry)
            self.assertEqual((r["ok"], r["message"]), (False, "后来又移动过这些文件，先把后面那一次放回原处。"))
        self.assertTrue(self.store.rollback_turn(t2)["ok"])
        self.assertTrue(self.store.rollback_turn(self.turn)["ok"])  # the third list has nothing to do with it
        self.assertEqual(self.files(), {"a.pdf": "a.pdf", "b.pdf": "b.pdf", "图纸/c.pdf": "c.pdf"})

    def test_somebody_elses_file_on_the_way(self):
        self.make("合同.pdf")
        t2 = self.store.begin_turn("再移")["id"]
        self.carry(self.plan({"to": "资料"}))
        self.carry(self.plan({"files": "资料/合同.pdf", "to": "归档"}), t2)
        (self.top / "资料" / "合同.pdf").write_text("别人的", "utf-8")
        r = self.back(self.turn, t2)
        self.assertEqual((r["message"], self.files()), ("合同.pdf 没有放回（原来的位置已经有别的文件）。", {"归档/合同.pdf": "合同.pdf", "资料/合同.pdf": "别人的"}))
        (self.top / "资料" / "合同.pdf").unlink()
        self.back(self.turn, t2)
        self.assertEqual(self.tree(), {"合同.pdf": "合同.pdf"})

    def test_a_folder_that_has_to_wait_keeps_its_place(self):
        self.make("夹/a.txt", "夹/b.txt")
        t2 = self.store.begin_turn("再移")["id"]
        self.carry(self.plan({"files": "夹/a.txt", "to": "去"}))
        self.carry(self.plan({"files": "夹", "to": "归档"}), t2)
        with open(self.top / "归档" / "夹" / "b.txt", "rb"):
            r = self.store.rollback([self.turn, t2])
        self.assertEqual((r["ok"], self.files()), (False, {"去/a.txt": "夹/a.txt", "归档/夹/b.txt": "夹/b.txt"}))  # no new 夹 for a.txt
        self.assertTrue(self.store.rollback([self.turn, t2])["ok"])
        self.assertEqual(self.tree(), {"夹": None, "夹/a.txt": "夹/a.txt", "夹/b.txt": "夹/b.txt"})

    def test_one_that_nobody_can_see_just_now(self):
        """On a stick that is not plugged in, in a folder that is not open to us: it is not gone, and can go back later."""
        self.make("a.txt", "b.txt")
        self.carry(self.plan({"files": "a.txt", "to": "去"}, {"files": "b.txt", "to": "来"}))
        there = moves.there
        for away in (str(self.top / "去"), str(self.top / "a.txt")):  # where it is now; where it belongs
            with mock.patch.object(moves.Disk, "off", lambda _, p, away=away: "E 盘没有接上" if p.startswith(away) else ""):
                r = self.back()
            self.assertRegex(r["message"], "^(b.txt 放回了原处，)?a.txt 没有放回（E 盘没有接上）。$")
        self.assertEqual(self.tree(), {"去": None, "去/a.txt": "a.txt", "b.txt": "b.txt"})
        no = mock.Mock(side_effect=PermissionError(13, "no"))
        with mock.patch.object(moves, "there", lambda p: str(p) != str(self.top / "去" / "a.txt") and there(p)), mock.patch.object(moves.os, "scandir", no):
            r = self.store.rollback([self.turn])
        self.assertEqual((r["message"], r["away"]), ("a.txt 没有放回（没有权限打开那个文件夹）。", f"{self.top / 'a.txt'}：没有权限打开那个文件夹"))
        self.assertEqual(self.back()["message"], "a.txt 放回了原处。")
        self.assertRegex(moves.Disk().off("Q:\\a.txt"), "^Q 盘没有接上$" if not os.path.isdir("Q:\\") else "^$")

    def test_moved_again_after_it_was_put_back(self):
        """All in one turn: the turn is not done with when its first list is."""
        self.make("a.txt")
        self.carry(self.plan({"to": "一"}))
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertTrue(self.store.get_turn(self.turn)["rolled_back"])
        self.carry(self.plan({"to": "二"}))
        self.assertEqual([d["rolled_back"] for d in self.store.list_diffs()], [False, True])
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual((self.tree(), self.store.get_turn(self.turn)["rolled_back"]), ({"a.txt": "a.txt"}, True))
        self.edit("a.txt", "改过")
        self.assertFalse(self.store.get_turn(self.turn)["rolled_back"])
        self.store.forget_file_diff(self.turn, self.store.get_turn(self.turn)["diffs"][-1]["id"])  # it came to nothing
        self.assertTrue(self.store.get_turn(self.turn)["rolled_back"])

    def test_stopped_and_gone_on_with(self):
        self.make(*(f"{i}.txt" for i in range(6)))
        before, real, n = self.tree(), moves.move, []

        def move(a, b, s=None):
            real(a, b, s)
            n.append(a)
            if len(n) == 2:
                self.store.halt.set()
        self.carry(self.plan({"to": "去"}))
        with mock.patch.object(moves, "move", move):
            r = self.store.rollback_turn()
        self.assertEqual((r["message"], len(self.tree())), ("4.txt、5.txt 放回了原处，3.txt、2.txt、1.txt 等 4 个 没有放回（停下了）。", 7))
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(self.tree(), before)

    def test_folders_that_were_made(self):
        self.make("a.txt", "旧/b.txt")
        self.carry(self.plan({"to": "一/二"}, {"files": "旧", "to": "一"}))
        self.make("一/我的.txt")
        r = self.back()
        self.assertEqual(self.tree(), {"a.txt": "a.txt", "旧": None, "旧/b.txt": "旧/b.txt", "一": None, "一/我的.txt": "一/我的.txt"})
        self.assertEqual(r["message"], "a.txt、旧 放回了原处。")

    def test_a_folder_that_was_made_and_moved_on(self):
        self.make("a.txt")
        self.carry(self.plan({"to": "去"}))
        self.carry(self.plan({"files": "去", "rename": "来"}))
        self.assertEqual((self.back()["message"], self.tree()), ("a.txt 放回了原处。", {"a.txt": "a.txt"}))  # the folder is no longer there to be told of

    def test_a_change_inside_a_folder_that_was_moved(self):
        self.make("旧/b.txt", "旧/c.txt", "旧/d.txt")
        self.carry(self.plan({"files": "旧", "rename": "新"}))
        self.edit("新/b.txt", "改过")
        self.edit("新/e.txt", "新的")
        self.edit("新/d.txt", None)
        r = self.back()
        self.assertEqual(self.tree(), {"旧": None, **{f"旧/{n}.txt": f"旧/{n}.txt" for n in "bcd"}})
        self.assertEqual(r["message"], "旧 放回了原处，恢复了 d.txt、b.txt，删掉了新建的 e.txt。".replace("d.txt、b.txt", "、".join(Path(p).name for p in r["restored"])))

    def test_how_many(self):
        self.make("1.txt", "2.txt", "3.txt", "夹/x")
        self.carry(self.plan({"files": "*.txt", "to": "去"}, {"files": "夹", "to": "去"}))
        self.assertEqual(self.store.rollback_turn(dry_run=True)["message"], "把 3 个文件和 1 个文件夹放回原处。")

    def test_what_was_put_by_is_gone(self):
        self.make("a.txt")
        rec = self.carry(self.plan({"to": "去"}))
        for data in (None, b"", b"\0" * 90, b'{"steps": [["C:', b"[]", b"{}", b"null", b'{"steps": [1]}', b'{"steps": [["C:"]]}'):
            with mock.patch.object(self.store, "_kept", lambda name, data=data: data):
                self.assertEqual(self.back()["message"], "1 个文件没有留底，恢复不了。", data)
        self.assertEqual(self.files(), {"去/a.txt": "a.txt"})
        self.assertIn("a.txt", rec["diff"])
        self.make("b.txt")
        later = self.carry(self.plan({"files": "b.txt", "to": "来"}))["before_file"]
        kept = self.store._kept
        with mock.patch.object(self.store, "_kept", lambda name: None if name == later else kept(name)):
            self.assertEqual((self.back()["message"], self.files()), ("a.txt 放回了原处，1 个文件没有留底，恢复不了。", {"a.txt": "a.txt", "来/b.txt": "b.txt"}))


class AnyRulesTests(Case):
    """Rules put together by chance: whatever they are, nothing is lost or written over, and the way back ends where it began."""

    def once(self, seed: int) -> int:
        r = random.Random(seed)
        folders = ["", "", "一/", "一/二/", "图片/"]
        names = [f"{r.choice(folders)}{r.choice(['a', 'b', '报告', '旅行-01', 'IMG_20260312', 'x (2)', '1', '2', '10'])}{r.choice(['.txt', '.jpg', '.JPG', '.pdf', '', '.tar.gz'])}" for _ in range(r.randint(1, 14))]
        self.make(*dict.fromkeys(n for n in names if not any(o.lower().startswith(n.lower() + "/") for o in names + folders)))
        for n in range(r.randint(1, 3)):
            for k in range(r.choice([0, 0, 1, 2])):  # and something is changed in between
                have = sorted(self.files())
                name = r.choice([*have, "新.txt", "b.txt", "一/新的.txt"])
                if (self.top / name).parent.is_dir() and not (self.top / name).is_dir():
                    self.edit(name, None if name in have and r.random() < 0.3 else f"{n}{k}")
            rules = []
            for _ in range(r.randint(1, 3)):
                rule = {"files": r.choice(["*", "图片", "*.txt", "a.txt", "*.*", "一", "*/", "**/*.pdf", "其他", ["1.txt", "2.txt"], "报告*", "一/*", "x (2).txt"])}
                rule |= r.choice([{"to": r.choice(["图片", "一", "{type}", "{year}/{month}", ".", "a", "..", "归档/{folder}"])}, {"rename": r.choice(["{n}", "b", "旅行-{n}", "{name}.txt", "{n}.jpg", "x ({n:1})", "{type}{n}"])},
                                  {"find": r.choice(["a", r"(\d+)", "报告", "."]), "replace": r.choice(["", "b", "1"])}, {"to": "去", "rename": "{n}"}])
                rules.append(rule)
            try:
                m = self.plan(*rules, recursive=r.random() < 0.4, sort=r.choice(["", "date", "name"]))
            except ValueError as e:
                self.assertRegex(str(e), "分两次做|就没有名字|是一个文件，不是文件夹|Windows 不收|改名不会转换格式")
                continue
            if not m.items:
                continue
            def at(p, up=self.top.parent):  # the rules may lead out of the folder
                return os.path.relpath(p, up).replace("\\", "/")
            was = {k: v for k, v in self.tree(self.top.parent).items() if v is not None}
            rec = self.store.record_moves(self.turn, m)
            moves.carry_out(m)
            self.assertEqual(m.failed, {}, (seed, rules))
            self.store.moves_made(rec, m)
            now = {k: v for k, v in self.tree(self.top.parent).items() if v is not None}
            self.assertEqual(sorted(now.values()), sorted(was.values()), (seed, rules))
            for i in m.items:
                if not i.folder:
                    self.assertEqual(now[at(i.dst)], was[at(i.src)], (seed, rules))
        return len(self.store.list_diffs(50))

    def test_whatever_the_rules(self):
        """Every third time on a drive that does not keep the numbers of its files."""
        did, home, real, names = 0, self.top.parent, self.make, {}

        def make(*n):
            nonlocal names
            real(*n)
            names = self.tree(self.top.parent)
        for seed in range(FROM, FROM + 120):
            self.top = home / str(seed) / "下载"
            self.top.mkdir(parents=True)
            self.turn = self.store.begin_turn(str(seed))["id"]
            with mock.patch.object(self, "make", make), mock.patch.object(moves, "_keeps_numbers", return_value=seed % 3 > 0):
                did += self.once(seed) > 0
            dry, back = self.store.rollback([self.turn], dry_run=True), self.store.rollback([self.turn])
            self.assertEqual((dry["moved"], back["stuck"], back["lost"]), (back["moved"], {}, []), seed)
            self.assertEqual(self.tree(self.top.parent), names, seed)
        self.assertGreater(did, 60)


if __name__ == "__main__":
    unittest.main()
