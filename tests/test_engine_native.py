"""engine_native.py: the turn loop with a scripted model. The rule that matters most: no existing file changes and no
risky command runs without the user's yes."""
from __future__ import annotations

import _winapi
import json
import os
import re
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, documents, engine_native as en, native_api as api, native_context, network, session_store, todos

from . import test_deletes

USAGE = {"input": 5, "output": 2, "cache_read": 1, "cache_write": 0}


def call(name, _id="c1", **args):
    return {"id": _id, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def tools(*calls, content="", **more):
    return {"content": content, "tool_calls": list(calls), "usage": USAGE, "finish": "tool_calls", **more}


def says(text, **more):
    return {"content": text, "tool_calls": [], "usage": USAGE, "finish": "stop", **more}


class Case(unittest.TestCase):
    provider = "deepseek"
    model = None

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name) / "work"
        self.tmp.mkdir()
        self.cfg = config.Config()
        self.cfg.working_directory = str(self.tmp)
        self.store = session_store.SessionStore("n1", path=Path(t.name) / "n1.json")
        self.events, self.asked, self.payloads = [], [], []
        self.answer = True  # what the user says to every question
        self.script = []
        p = mock.patch.object(en, "RETRY_WAITS", (0.01, 0.01, 0.01))
        p.start()
        self.addCleanup(p.stop)
        self.s = self.session()

    def session(self, **kw):
        s = en.NativeSession(self.cfg, "系统提示", lambda k, d: self.events.append((k, d)), cwd=str(self.tmp), line_id="n1",
                             provider=self.provider, model=self.model, store=self.store, ask=self.ask, llm_call=self.llm, **kw)
        s.start()
        self.addCleanup(s.close)
        return s

    def ask(self, action, question, detail="", facts=None):
        self.asked.append((action, question, detail, facts))
        return (True, "") if self.answer else (False, "用户没有同意")

    def llm(self, url, key, payload, on_delta, stop):
        self.payloads.append(json.loads(json.dumps(payload)))
        step = self.script.pop(0)
        if callable(step):
            step = step(on_delta, stop)
        if isinstance(step, Exception):
            raise step
        if step.get("content"):
            on_delta(step["content"])
        return step

    def turn(self, text, *script, **kw):
        self.script, n, end = list(script), len(self.of("done")), time.monotonic() + 20
        self.s.send(text, **kw)
        while len(self.of("done")) == n and time.monotonic() < end:
            time.sleep(0.005)
        self.assertGreater(len(self.of("done")), n, "the turn did not end")
        return self.of("done")[-1]

    def of(self, kind):
        return [d for k, d in self.events if k == kind]

    def result(self, n=-1):
        return self.of("tool_result")[n]


class FileTests(Case):
    def test_an_edit_is_asked_about_with_what_changes(self):
        f = self.tmp / "a.txt"
        f.write_bytes("你好\r\n世界\r\n".encode("gb18030"))
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="世界", new_text="大家")), says("好了"))
        action, question, detail, facts = self.asked[0]
        self.assertEqual((action, facts["changes"][0]["kind"]), ("native_write", "update"))
        self.assertIn("a.txt", question)
        self.assertIn("-世界", detail)
        self.assertIn("+大家", detail)
        self.assertEqual(f.read_bytes(), "你好\r\n大家\r\n".encode("gb18030"))
        self.assertEqual(self.of("diff")[0]["action"], "edit")

    def test_a_no_leaves_the_file_alone(self):
        f = self.tmp / "a.txt"
        f.write_text("old", "utf-8")
        self.answer = False
        for c in (call("edit_file", path="a.txt", old_text="old", new_text="new"), call("write_file", path="a.txt", content="new")):
            self.turn("改", tools(c), says("没有改"))
            self.assertFalse(self.result()["ok"])
            self.assertEqual(f.read_text("utf-8"), "old")
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.of("diff"), [])

    def test_a_write_that_fails_changes_nothing(self):
        f = self.tmp / "a.txt"
        f.write_text("old", "utf-8")
        with mock.patch.object(en.native_tools.files, "overwrite", side_effect=OSError(28, "No space left on device")):
            self.turn("改", tools(call("edit_file", path="a.txt", old_text="old", new_text="new")), says("没有改成"))
        self.assertFalse(self.result()["ok"])
        self.assertIn("No space left", self.result()["output"])
        self.assertEqual((self.of("diff"), self.store.turns[-1]["diffs"]), ([], []))

    def test_the_old_content_is_kept_before_the_file_is_touched(self):
        f = self.tmp / "a.txt"
        f.write_text("old", "utf-8")
        kept = []

        def write(path, data, old):
            kept.extend(p.read_bytes() for p in self.store.files_dir.iterdir())
            path.write_bytes(data)
        with mock.patch.object(en.native_tools.files, "overwrite", write):
            self.turn("改", tools(call("edit_file", path="a.txt", old_text="old", new_text="new")), says("好了"))
        self.assertEqual((sorted(kept), f.read_text("utf-8")), ([b"new", b"old"], "new"))

    def test_a_gbk_file_stays_gbk(self):
        f = self.tmp / "a.txt"
        f.write_bytes("你好".encode("gbk"))
        for c in (call("edit_file", path="a.txt", old_text="你好", new_text="你好😀"), call("write_file", path="a.txt", content="😀")):
            self.turn("改", tools(c), says("没有改成"))
            self.assertFalse(self.result()["ok"])
            self.assertIn("a.txt 改不了：它是 GBK 编码，写不了 😀", self.result()["output"])
        self.assertEqual((f.read_bytes(), self.asked), ("你好".encode("gbk"), []))

    def test_the_time_a_step_took_leaves_out_the_waiting_for_your_answer(self):
        f = self.tmp / "a.txt"
        f.write_text("old", "utf-8")
        self.s._gate = lambda *a: (time.sleep(0.4), (True, ""))[1]
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="old", new_text="new")), says("好了"))
        self.assertEqual(f.read_text("utf-8"), "new")
        self.assertLess(self.result()["duration_ms"], 350)
        self.assertEqual(self.store.turns[-1]["tools"][0]["duration_ms"], self.result()["duration_ms"])

    def test_one_yes_covers_one_file_for_one_turn(self):
        (self.tmp / "a.txt").write_text("1 2", "utf-8")
        (self.tmp / "b.txt").write_text("1", "utf-8")
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="1", new_text="x")), tools(call("edit_file", path="a.txt", old_text="2", new_text="y")),
                  tools(call("edit_file", path="b.txt", old_text="1", new_text="x")), says("好"))
        self.assertEqual(len(self.asked), 2)
        self.turn("再改", tools(call("edit_file", path="a.txt", old_text="x", new_text="z")), says("好"))
        self.assertEqual(len(self.asked), 3)

    def test_new_files_in_the_folder_are_not_asked_about_but_outside_are(self):
        self.turn("建", tools(call("write_file", path="sub/new.txt", content="hi")), says("好"))
        self.assertEqual((self.asked, (self.tmp / "sub/new.txt").read_text("utf-8")), ([], "hi"))
        self.answer = False
        with mock.patch.object(en.native_files, "outside", return_value=True):
            self.turn("建", tools(call("write_file", path=str(self.tmp.parent / "x.txt"), content="hi")), says("好"))
        self.assertEqual(len(self.asked), 1)
        self.assertFalse((self.tmp.parent / "x.txt").exists())

    @unittest.skipUnless(os.name == "nt", "a rule of Windows")
    def test_a_colon_in_the_name(self):
        """Windows would make 会议 15, empty, and hide in it what was written."""
        for name in ("write_file", "read_file"):
            self.turn("写", tools(call(name, path="会议 15:00.txt", **({"content": "x"} if name == "write_file" else {}))), says("换个名字"))
            self.assertEqual((self.result()["ok"], "文件名里不能有冒号：会议 15:00.txt" in self.result()["output"]), (False, True), self.result()["output"])
        self.assertEqual([p.name for p in self.tmp.iterdir() if "15" in p.name], [])

    def test_a_file_somebody_wrote_while_the_question_was_up_is_left_alone(self):
        f, there = self.tmp / "a.txt", self.tmp.parent / "x.txt"
        f.write_text("old", "utf-8")
        for p, path in ((f, "a.txt"), (there, str(there))):
            def gate(*a, p=p):
                p.write_text("别人写的", "utf-8")
                return True, ""
            self.s._gate = gate
            with mock.patch.object(en.native_files, "outside", return_value=True):
                self.turn("写", tools(call("write_file", path=path, content="我写的")), says("没有写"))
            self.assertFalse(self.result()["ok"])
            self.assertIn("问用户的这段时间里", self.result()["output"])
            self.assertEqual(p.read_text("utf-8"), "别人写的")
        self.assertEqual(self.of("diff"), [])

    def test_an_edit_that_does_not_fit_asks_nothing(self):
        (self.tmp / "a.txt").write_text("a a", "utf-8")
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="a", new_text="b")), says("不行"))
        self.assertFalse(self.result()["ok"])
        self.assertEqual(self.asked, [])

    def test_key_files_are_never_shown(self):
        self.turn("看", tools(call("read_file", path=str(Path.home() / ".ssh" / "id_rsa"))), says("看不了"))
        self.assertFalse(self.result()["ok"])

    def test_reading_and_searching(self):
        (self.tmp / "a.py").write_text("x = 1\ny = 2\n", "utf-8")
        (self.tmp / "node_modules").mkdir()
        (self.tmp / "node_modules" / "b.py").write_text("x = 1\n", "utf-8")
        self.turn("看", tools(call("read_file", path="a.py", start_line=2), call("search_files", "c2", pattern="X ="),
                            call("search_files", "c3", glob="*.py"), call("search_files", "c4", pattern="x = (")), says("好"))
        outs = [d["output"] for d in self.of("tool_result")]
        self.assertIn("2: y = 2", outs[0])
        self.assertEqual(outs[1], "a.py:1: x = 1")
        self.assertEqual(outs[2], "a.py")
        self.assertEqual(outs[3], "没有找到。")


class DocumentTests(Case):
    def made(self, name, content):
        f = self.tmp / name
        f.write_bytes(documents.made(f, content))
        return f

    def test_a_word_file_is_read_changed_and_put_back(self):
        f = self.made("合同.docx", "# 合同\n\n租金每月 3000 元。\n\n租期一年。\n")
        was = f.read_bytes()
        self.turn("看", tools(call("read_file", path="合同.docx")), says("好"))
        self.assertIn("Word 文件，共 3 行）\n# 合同\n租金每月 3000 元。\n租期一年。", self.result()["output"])
        self.answer = False
        c = tools(call("edit_file", path="合同.docx", old_text="3000 元", new_text="3500 元"))
        self.turn("改", c, says("没有改"))
        self.assertEqual(f.read_bytes(), was)
        self.answer = True
        self.turn("改", c, says("改好了"))
        self.assertIn("-租金每月 3000 元。\n+租金每月 3500 元。", self.asked[-1][2])  # the question shows words, not bytes
        self.assertIn("+租金每月 3500 元。", self.of("diff")[-1]["diff"])
        self.assertIn("3500", documents.text(f))
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(f.read_bytes(), was)

    def test_new_ones_are_made_and_cells_set(self):
        self.turn("做", tools(call("write_file", path="通知.docx", content="# 通知\n\n明天放假。")),
                  tools(call("write_file", path="表.xlsx", content="| 名 | 数 |\n|---|---|\n| 甲 | 3 |\n| 合计 | =SUM(B2:B2) |")),
                  tools(call("edit_sheet", path="表.xlsx", cells={"B2": "5"})), says("好了"))
        self.assertEqual((self.asked, self.result(0)["ok"]), ([], True))  # new ones, and its own afterwards
        self.assertIn("+明天放假。", self.of("diff")[0]["diff"])
        self.assertIn("| 甲 | 5 |", documents.text(self.tmp / "表.xlsx"))
        self.turn("做", tools(call("write_file", path="a.docs", content="x")), says("行"))
        self.assertTrue(self.result()["ok"])  # any other name is a text file, as before
        for path, c, why in (("a.pdf", "write_file", "先做成 Word"), ("旧.doc", "write_file", "做不了 .doc"), ("表.xlsx", "edit_file", "edit_sheet"), ("通知.docx", "edit_sheet", "docx")):
            self.turn("做", tools(call(c, path=path, content="x", old_text="甲", new_text="乙", cells={"A1": "1"})), says("不行"))
            self.assertFalse(self.result()["ok"])
            self.assertIn(why, self.result()["output"])

    def test_the_same_words_once_more(self):
        """In a document the time stands at which it was made: that alone is nothing to ask about."""
        words = "# 通知\n\n明天放假。"
        with mock.patch("voiceclaude.office_make.datetime", mock.Mock(now=lambda tz: datetime(2026, 1, 1))):
            f = self.made("通知.docx", words)
        was = f.read_bytes()
        self.turn("做", tools(call("write_file", path="通知.docx", content=words)), says("好了"))
        self.assertEqual((self.asked, self.result()["output"], f.read_bytes()), ([], "内容和原来一样，没有动。", was))
        self.turn("改", tools(call("write_file", path="通知.docx", content=words.replace("明", "后"))), says("好了"))
        self.assertEqual((len(self.asked), documents.text(f)), (1, "# 通知\n后天放假。\n"))

    SHOPS = "| 店 | 销售额（万元） | 占比 |\n|---|---|---|\n| 甲 | 30 | 60% |\n| 乙 | 20 | 40% |\n"

    def test_a_chart_goes_with_its_table(self):
        self.turn("画", tools(call("write_file", path="各店.xlsx", content=self.SHOPS + "\n图表：柱形图，标题：各店")),
                  tools(call("write_file", path="各店.pptx", content=f"# 各店\n\n## 三月\n{self.SHOPS}\n图表：饼图")), says("好了"))
        self.assertEqual(self.asked, [])
        self.assertIn("（Excel 文件）。\n表「Sheet1」，表格右边，从 E2 起：柱形图「各店」，横轴是店：甲、乙；画的是销售额（万元）。没有画：占比（百分比，和别的不是一个刻度）", self.result(0)["output"])
        self.assertIn("\n第 2 页：饼图「销售额（万元）」，一个店一块：甲、乙", self.result(1)["output"])
        self.assertIn("图表：柱形图，标题：各店，数据：销售额（万元）", documents.text(self.tmp / "各店.xlsx"))
        was = documents.text(self.tmp / "各店.pptx")
        self.turn("改", tools(call("write_file", path="各店.pptx", content=f"# 各店\n\n## 三月\n{self.SHOPS.replace('30', '35')}\n图表：饼图")), says("好了"))
        self.assertIn("-| 甲 | 30 |\n+| 甲 | 35 |", self.asked[-1][2])  # its numbers are in the question
        self.assertIn("第 2 页：饼图", self.result()["output"])
        self.assertEqual(documents.text(self.tmp / "各店.pptx"), was.replace("30", "35"))

    def test_a_chart_that_cannot_be_drawn_writes_nothing(self):
        f = self.made("各店.xlsx", self.SHOPS)
        was = f.read_bytes()
        for path, line, why in (("各店.xlsx", "图表：圆环图", "没有写：「图表：圆环图」：圆环图还画不了。能画的有柱形图、"), ("新.pptx", "图表：柱形图，数据：利润", "表里没有叫「利润」的列或行"),
                                ("新.docx", "图表：雷达图", "没有写：「各店」下面的「图表：雷达图」：雷达图还画不了")):
            self.turn("画", tools(call("write_file", path=path, content=f"## 各店\n\n{self.SHOPS}\n{line}\n")), says("画不了"))
            self.assertFalse(self.result()["ok"])
            self.assertIn(why, self.result()["output"])
        self.assertEqual((self.asked, f.read_bytes(), sorted(p.name for p in self.tmp.iterdir()), self.store.turns[-1]["diffs"]), ([], was, ["各店.xlsx"], []))
        self.turn("写", tools(call("write_file", path="说明.docx", content="# 说明\n\n- 图表：柱形图放在第 3 页\n\n图表：柱形图\n")), says("不行"))
        self.assertIn("「说明」下面的「图表：柱形图」：这一节里没有表格", self.result()["output"])
        self.turn("写", tools(call("write_file", path="说明.docx", content="# 说明\n\n- 图表：柱形图放在第 3 页\n")), says("好了"))  # words, with no table by them
        self.assertTrue(self.result()["ok"])

    def test_a_chart_in_a_word_file(self):
        self.turn("写", tools(call("write_file", path="报告.docx", content=f"# 三月\n\n## 各店\n\n{self.SHOPS}\n图表：柱形图，标题：各店\n\n## 占比\n\n{self.SHOPS}\n饼图：各店占比\n")), says("好了"))
        self.assertIn("（Word 文件）。\n图 1（「各店」下面）：柱形图「各店」，横轴是店：甲、乙；画的是销售额（万元）。没有画：占比（百分比，和别的不是一个刻度）", self.result()["output"])
        self.assertIn("「饼图：各店占比」当成文字写进去了", self.result()["output"])
        text = documents.text(self.tmp / "报告.docx")
        self.assertIn("| 乙 | 20 | 40% |\n\n图表：柱形图，标题：各店\n", text)
        self.turn("改", tools(call("edit_file", path="报告.docx", old_text="| 甲 | 30 | 60% |", new_text="| 甲 | 35 | 60% |", replace_all=True)), says("好了"))
        self.assertIn("「各店」这张图画的还是原来的数：图不跟着表格变。", self.result()["output"])
        self.turn("重写", tools(call("write_file", path="报告.docx", content=text.replace("30", "35"))), says("好了"))
        self.assertIn("柱形图「各店」里的数改了", self.result()["output"])
        self.assertEqual(documents.text(self.tmp / "报告.docx"), text.replace("30", "35"))

    def test_a_kind_that_is_not_known_is_told(self):
        self.turn("画", tools(call("write_file", path="各店.xlsx", content=self.SHOPS + "\n图表：好看一点的")), says("好了"))
        self.assertIn("「图表：好看一点的」没看出要画哪种图，当成文字写进去了", self.result()["output"])

    def test_the_kinds_are_the_same_for_all(self):
        """What the tools say, for all three engines, and the skill."""
        from voiceclaude import mcp_server, office_wish
        skill = (Path(en.__file__).parent.parent / "skills/skills/office-files/SKILL.md").read_text("utf-8")
        own = next(t["function"]["description"] for t in en.native_tools.schemas() if t["function"]["name"] == "write_file")
        for text in (own, mcp_server.write_document.__doc__ or "", skill):
            for words in (office_wish.KINDS, "图表：柱形图，标题：各店销售额", "，数据：一月、二月", "，横轴：城市", "，单位：万元", "，按行", "，按列", "，全画", "，带表格",
                          "，不带表格", "图表：柱形图，文件：费用.xlsx，表：六月", "，区域：A3:D8"):
                self.assertIn(words, re.sub(r"\s*\n\s*", "", text))

    def test_a_pdf_page_by_page_and_the_words_in_a_picture(self):
        from tests.test_pdf import lines, made
        (self.tmp / "说明书.pdf").write_bytes(made(lines("Press the red button"), lines("Never open the lid")))
        self.turn("看", tools(call("read_file", path="说明书.pdf", pages="2")), says("好"))
        out = self.result()["output"]
        self.assertIn("说明书.pdf（PDF 文件，共 2 页）\n## 第 2 页\nNever open the lid", out)
        self.assertNotIn("red button", out)
        self.turn("找", tools(call("search_files", pattern="red but+on")), says("好"))
        self.assertEqual(self.result()["output"], "说明书.pdf 第 1 页: Press the red button")
        from PIL import Image
        Image.new("RGB", (20, 20), "white").save(self.tmp / "小票.png")
        with mock.patch.object(en.native_tools.pdf, "recognised", return_value="合计    36.50"), mock.patch.object(self.s.toolbox, "eyes", lambda: False):
            self.turn("看", tools(call("read_file", path="小票.png")), says("好"))
        self.assertTrue(self.result()["ok"])
        self.assertIn("合计    36.50", self.result()["output"])
        self.assertIn("可能有错", self.result()["output"])

    def test_one_that_is_open_in_word_says_so(self):
        import ctypes
        f = self.made("合同.docx", "租期一年。")
        k = ctypes.windll.kernel32
        k.CreateFileW.restype = ctypes.c_void_p
        h = ctypes.c_void_p(k.CreateFileW(str(f), 0xC0000000, 1, None, 3, 0, None))  # others may read it, as Word does it
        try:
            self.turn("改", tools(call("edit_file", path="合同.docx", old_text="一年", new_text="两年")), says("开着"))
        finally:
            k.CloseHandle(h)
        self.assertIn("合同.docx 正开着", self.result()["output"])
        self.assertEqual(self.store.turns[-1]["diffs"], [])
        self.assertIn("一年", documents.text(f))

    def test_words_in_documents_are_found(self):
        self.made("合同.docx", "# 合同\n\n押金三千元。")
        self.turn("找", tools(call("search_files", pattern="押金")), says("找到了"))
        self.assertEqual(self.result()["output"], "合同.docx:2: 押金三千元。")


class MoveTests(Case):
    """move_files: the whole list is shown, nothing moves without a yes, and all of it comes back."""
    SORT = [{"files": "图片", "to": "图片/{year}-{month}"}, {"files": "*.pdf", "to": "资料"}]

    def made(self, *names):
        for n in names:
            p = self.tmp / n
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(n, "utf-8")

    def there(self):
        return sorted(str(p.relative_to(self.tmp)).replace("\\", "/") for p in self.tmp.rglob("*") if p.is_file())

    def move(self, *rules, path=".", **more):
        self.turn("整理", tools(call("move_files", path=path, rules=list(rules), **more)), says("好了"))
        return self.result()

    def test_the_whole_list_is_asked_about(self):
        self.made("IMG_20260312.jpg", "合同.pdf", "a.txt")
        r = self.move(*self.SORT)
        action, question, detail, facts = self.asked[0]
        self.assertEqual((action, question), ("native_write", "要把「work」里的 2 个文件分进 2 个文件夹，可以吗？"))
        for x in ("→ 图片\\2026-03（新建，1 个）", "  IMG_20260312.jpg", "→ 资料（新建，1 个）", "不动：其余的文件 1 个"):
            self.assertIn(x, detail)
        self.assertEqual((facts["kind"], facts["folder"], [(Path(c["path"]).name, Path(c["to"]).parent.name) for c in facts["changes"]]),
                         ("move_files", str(self.tmp), [("IMG_20260312.jpg", "2026-03"), ("合同.pdf", "资料")]))
        self.assertTrue(r["ok"], r["output"])
        self.assertTrue(r["output"].startswith("好了：移动 2 个文件。\n"))
        self.assertEqual(self.there(), ["a.txt", "图片/2026-03/IMG_20260312.jpg", "资料/合同.pdf"])
        d = self.of("diff")[0]
        self.assertEqual((d["action"], d["name"], d["path"], d["diff"]), ("move", "移动 2 个文件", str(self.tmp), detail))
        self.assertEqual(self.store.rollback_turn()["message"], "IMG_20260312.jpg、合同.pdf 放回了原处。")
        self.assertEqual(self.there(), ["IMG_20260312.jpg", "a.txt", "合同.pdf"])

    def test_a_no_moves_nothing(self):
        self.made("a.jpg")
        self.answer = False
        r = self.move(*self.SORT)
        self.assertEqual((r["ok"], r["output"], self.there(), self.of("diff"), self.store.turns[-1]["diffs"]), (False, "用户没有同意", ["a.jpg"], [], []))

    def test_only_the_list(self):
        self.made("a.jpg", "b.pdf")
        for dry in (True, "true", "yes"):
            r = self.move(*self.SORT, dry_run=dry)
            self.assertTrue(r["ok"])
            self.assertTrue(r["output"].startswith("还没有动，清单是这样（移动 2 个文件）：\n"), r["output"])
        self.assertEqual((self.asked, self.there()), ([], ["a.jpg", "b.pdf"]))
        self.assertIn("移动 2 个文件", self.move(*self.SORT, dry_run="false")["output"])
        self.assertEqual(len(self.asked), 1)

    def test_a_yes_to_change_a_file_is_none_to_move_it(self):
        self.made("a.txt")
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="a", new_text="b")), tools(call("move_files", path="a.txt", rules=[{"rename": "c"}])),
                  tools(call("edit_file", path="c.txt", old_text="b", new_text="d")), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要修改 a.txt，可以吗？", "要把 a.txt 改名成 c.txt，可以吗？"])  # the yes to change it went along
        self.assertEqual((self.tmp / "c.txt").read_text("utf-8"), "d.txt")
        self.assertEqual(self.store.rollback_turn()["message"], "a.txt 放回了原处，恢复了 a.txt。")
        self.assertEqual((self.there(), (self.tmp / "a.txt").read_text("utf-8")), (["a.txt"], "a.txt"))

    def test_the_yes_does_not_stay_behind(self):
        """What lies there now is another file: it is asked about, whatever was said about the one before it."""
        self.made("a.txt", "b.txt")
        edit = lambda name, old: tools(call("edit_file", path=name, old_text=old, new_text="x"))  # noqa: E731
        swap = tools(call("move_files", path=".", rules=[{"files": "a.txt", "rename": "b"}, {"files": "b.txt", "rename": "a"}]))
        self.turn("改", edit("a.txt", "a"), swap, edit("b.txt", "."), edit("a.txt", "b"), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要修改 a.txt，可以吗？", "要给「work」里的 2 个文件改名，可以吗？", "要修改 a.txt，可以吗？"])
        self.assertEqual([(self.tmp / n).read_text("utf-8") for n in ("a.txt", "b.txt")], ["x.txt", "xxtxt"])
        # one that it made itself, moved away; and a file of yours that gets its name
        self.asked.clear()
        self.turn("做", tools(call("write_file", path="稿.txt", content="x")), tools(call("move_files", path="稿.txt", rules=[{"to": "旧"}])),
                  tools(call("move_files", path="a.txt", rules=[{"rename": "稿"}])), tools(call("move_files", path="稿.txt", rules=[{"to": "去"}])), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要把 a.txt 改名成 稿.txt，可以吗？", "要把 稿.txt 移到「去」，可以吗？"])
        # only in capitals: it is the same file
        self.asked.clear()
        self.turn("改", edit("b.txt", "xxt"), tools(call("move_files", path="b.txt", rules=[{"rename": "B"}])), edit("B.txt", "xxt"), says("好"))
        self.assertEqual((self.tmp / "B.txt").read_text("utf-8"), "x")
        self.assertEqual([a[1] for a in self.asked], ["要修改 b.txt，可以吗？", "要把 b.txt 改名成 B.txt，可以吗？"])

    def test_what_the_turn_made_itself(self):
        self.turn("做", tools(call("write_file", path="a.txt", content="x")), tools(call("move_files", path="a.txt", rules=[{"to": "稿"}])), says("好"))
        self.assertEqual((self.asked, self.there()), ([], ["稿/a.txt"]))
        r = self.store.rollback_turn()
        self.assertEqual((r["message"], self.there(), (self.tmp / "稿").exists()), ("删掉了新建的 a.txt。", [], False))
        with mock.patch.object(en.native_files, "outside", lambda p, cwd: "稿" in str(p)):
            self.turn("做", tools(call("write_file", path="a.txt", content="x")), tools(call("move_files", path="a.txt", rules=[{"to": "稿"}])), says("好"))
        self.assertEqual(len(self.asked), 1)  # not out of the folder of this work

    def test_into_the_folder_whose_programs_start_with_windows(self):
        up = self.tmp / "Microsoft/Windows/Start Menu/Programs/Startup"
        up.mkdir(parents=True)
        with mock.patch.dict("os.environ", {"APPDATA": str(self.tmp)}):
            self.turn("放", tools(call("write_file", path="a.bat", content="x")), tools(call("move_files", path="a.bat", rules=[{"to": str(up)}])), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要把 a.bat 移到「…\\Start Menu\\Programs\\Startup」，可以吗？"])  # though it made it itself; the gate says why (test_asking)

    def test_what_did_not_go(self):
        self.made("a.jpg", "b.jpg")
        with open(self.tmp / "a.jpg", "rb"):
            r = self.move(*self.SORT)
        self.assertFalse(r["ok"])
        self.assertTrue(r["output"].startswith("做了一部分：移动 b.jpg，原来要动 2 个。\n"), r["output"])
        self.assertTrue(r["output"].endswith("没动成：\na.jpg：正开着，或者没有权限\n请用户把正开着的关掉，再调一次，files 只写这几个文件"), r["output"])
        self.assertEqual(self.of("diff")[-1]["name"], "移动 b.jpg")
        with open(self.tmp / "a.jpg", "rb"):
            r = self.move({"files": "a.jpg", "to": "别处"})
        self.assertEqual((r["ok"], r["output"]), (False, "一个也没有动。没动成：\na.jpg：正开着，或者没有权限\n请用户把正开着的关掉，再调一次，files 只写这几个文件"))
        self.assertEqual((self.store.turns[-1]["diffs"], len(self.of("diff"))), ([], 1))

    def test_nothing_to_do(self):
        self.made("旅行-01.jpg", "图/b.jpg")
        r = self.move({"files": "图片", "rename": "旅行-{n}"})
        self.assertEqual((r["ok"], r["output"].split("\n")[0]), (True, "没有要动的文件。"))
        r = self.move({"files": "没有的.txt", "to": "去"})
        self.assertEqual((r["ok"], r["output"].split("\n")[-1]), (False, "没找到：没有的.txt"))
        for rules, why in (([], "rules 要写成一个列表"), ([{"files": "*"}], "每条规则要写 to"), ([{"to": "x", "dest": "y"}], "没有 dest 这一项")):
            r = self.move(*rules)
            self.assertFalse(r["ok"])
            self.assertIn(why, r["output"])
        self.assertEqual(self.asked, [])

    def test_stopped_while_the_question_is_up(self):
        self.made("a.jpg")
        self.s._gate = lambda *a: (self.s.interrupt(), (True, ""))[1]
        self.turn("整理", tools(call("move_files", path=".", rules=self.SORT)), says("好了"))
        self.assertEqual((self.there(), self.store.turns[-1]["diffs"]), (["a.jpg"], []))

    def test_not_written_down_not_moved(self):
        self.made("a.jpg")
        with mock.patch.object(self.store, "_keep", return_value=""):
            r = self.move(*self.SORT)
        self.assertFalse(r["ok"])
        self.assertIn("没能记下", r["output"])
        self.assertEqual(self.there(), ["a.jpg"])

    def test_keys_and_our_own_files_stay(self):
        self.made("a.txt", ".voice-claude/auth.json", ".ssh/id_rsa", "x/.ssh/id_rsa")
        home = self.tmp / ".voice-claude"
        with mock.patch.object(en.native_files.paths, "HOME_DIR", home), mock.patch.object(en.native_files.Path, "home", return_value=self.tmp):
            for path, rule in ((str(home / "auth.json"), {"rename": "b"}), (str(self.tmp), {"files": ".voice-claude", "rename": "b"}), (str(self.tmp / ".ssh"), {"files": "id_rsa", "to": ".."}),
                               (str(self.tmp / "a.txt"), {"to": ".ssh"}), (str(self.tmp / "a.txt"), {"to": str(home)}), (str(self.tmp), {"files": ".ssh", "to": "x"})):
                r = self.move(rule, path=path)
                self.assertFalse(r["ok"], (path, rule, r["output"]))
        self.assertEqual((self.asked, len(self.there())), ([], 4))

    def test_the_folders_people_name(self):
        known = {"桌面": self.tmp / "Desktop", "文档": self.tmp / "Documents", "下载": self.tmp / "Downloads", "图片": self.tmp / "Pictures"}
        self.made("Downloads/a.jpg", "Downloads/旧/b.jpg", "Desktop/c.jpg", "Pictures/IMG_20260203_101112.jpg")
        with mock.patch.object(en.native_tools.paths, "known_folders", return_value=known):
            self.assertTrue(self.move({"files": "图片", "to": "图片"}, path="下载")["ok"])
            self.assertTrue(self.move({"files": "图片", "to": "."}, path="下载/旧", recursive="false")["ok"])  # all there already
            self.made("桌面/d.jpg")  # one of this name in the folder of the work comes first
            self.assertTrue(self.move({"files": "图片", "to": "图"}, path="桌面")["ok"])
            self.assertTrue(self.move({"files": "图片", "to": "{year}-{month}"}, path="图片")["ok"])
            self.assertEqual(self.asked[-1][1], "要把 IMG_20260203_101112.jpg 移到「2026-02」，可以吗？")
            self.turn("画", tools(call("write_file", path="图片/画.svg", content="<svg/>")), says("好"))  # a new folder here, that is
            self.assertIn("要动的是这个名字的文件夹，就写 Pictures/", self.move({"files": "Pictures", "to": "旧"}, path=str(self.tmp))["output"])
            self.assertIn("这是 Windows 用的文件夹", self.move({"files": "Pictures/", "to": "旧"}, path=str(self.tmp))["output"])
        self.assertEqual(self.asked[0][1], "要把 a.jpg 移到「下载」里的「图片」，可以吗？")  # and not to the one that Windows has
        self.assertEqual(self.there(), ["Desktop/c.jpg", "Downloads/图片/a.jpg", "Downloads/旧/b.jpg", "Pictures/2026-02/IMG_20260203_101112.jpg", "图片/画.svg", "桌面/图/d.jpg"])

    def test_called_another_way(self):
        self.made("a.jpg")
        self.turn("改名", tools({"id": "c1", "type": "function", "function": {"name": "rename_file", "arguments": '{"file": "a.jpg", "rules": "[{\\"rename\\": \\"b\\"}]"}'}}), says("好"))
        self.assertEqual((self.result()["ok"], self.there()), (True, ["b.jpg"]))


class DeleteTests(MoveTests):
    """delete_files: into the recycle bin, never without a yes to the whole list."""

    def setUp(self):
        super().setUp()
        self.bin = test_deletes.bin_in(self, self.tmp.parent)

    def delete(self, files="", path=".", **more):
        self.turn("删", tools(call("delete_files", path=path, **({"files": files} if files else {}), **more)), says("好了"))
        return self.result()

    def test_the_whole_list_is_asked_about(self):
        self.made("a.tmp", "b.tmp", "c.txt", "旧/d.txt")
        r = self.delete("*.tmp;旧/")
        action, question, detail, facts = self.asked[0]
        self.assertEqual((action, question), ("native_write", "要把「work」里的 2 个文件和 1 个文件夹（里面有 1 个文件）放进回收站，可以吗？"))
        self.assertRegex(detail, r"\n  旧\\（1 个文件，9 字节，20\d\d-\d\d-\d\d）\n")
        self.assertEqual((facts["kind"], facts["folder"], [(Path(c["path"]).name, c["kind"], "to" in c) for c in facts["changes"]]),
                         ("delete_files", str(self.tmp), [("a.tmp", "delete", False), ("b.tmp", "delete", False), ("旧", "delete", False)]))
        self.assertTrue(r["ok"], r["output"])
        self.assertTrue(r["output"].startswith("好了：删除 2 个文件和 1 个文件夹。\n"), r["output"])
        self.assertNotIn("$R", r["output"] + json.dumps(self.store.turns[-1]["diffs"][0], ensure_ascii=False))  # where it lies is nobody's business
        self.assertEqual((self.there(), len(list(self.bin.iterdir()))), (["c.txt"], 6))
        d = self.of("diff")[0]
        self.assertEqual((d["action"], d["name"], d["path"], d["diff"]), ("move", "删除 2 个文件和 1 个文件夹", str(self.tmp), detail))
        self.assertEqual(self.store.rollback_turn(what="deleted")["message"], "2 个文件和 1 个文件夹放回了原处。")
        self.assertEqual((self.there(), list(self.bin.iterdir())), (["a.tmp", "b.tmp", "c.txt", "旧/d.txt"], []))

    def test_a_no_moves_nothing(self):
        self.made("a.jpg")
        self.answer = False
        r = self.delete("*")
        self.assertEqual((r["ok"], r["output"], self.there(), self.of("diff"), self.store.turns[-1]["diffs"]), (False, "用户没有同意", ["a.jpg"], [], []))

    def test_a_second_list_waits_for_the_answer_to_the_first(self):
        """合同留着 is said to the first, and may be meant for the second too: that one is not on the screen before the model has heard it."""
        self.made("a.tmp", "b.log", "c.txt", "d.txt")
        self.answer = False
        self.turn("清", tools(call("delete_files", path=".", files="*.tmp"), call("delete_files", _id="c2", path=".", files="*.log"), call("move_files", _id="c3", path=".", rules=[{"files": "*.log", "to": "去"}]),
                             call("read_file", _id="c4", path="c.txt")), says("好，不删"))
        self.assertEqual([(r["ok"], r["output"].split("\n")[0]) for r in self.of("tool_result")[-4:-1]], [(False, "用户没有同意"), (False, en.LIST_WAITS), (False, en.LIST_WAITS)])
        self.assertEqual((self.of("tool_result")[-1]["ok"], len(self.asked), len(self.there())), (True, 1, 4))
        self.answer = True  # after a yes the next one is asked about at once, and after a no in the next round
        self.turn("清", tools(call("delete_files", path=".", files="*.tmp"), call("delete_files", _id="c2", path=".", files="*.log")), says("好了"))
        self.assertEqual((len(self.asked), self.there()), (3, ["c.txt", "d.txt"]))
        self.answer = False
        self.turn("清", tools(call("delete_files", path=".", files="c.txt")), tools(call("delete_files", _id="c2", path=".", files="d.txt")), says("好"))
        self.assertEqual((len(self.asked), self.there()), (5, ["c.txt", "d.txt"]))

    def test_numbers_that_another_call_beside_it_has_moved(self):
        """Of the minutes of a meeting: 5 was the number before 2 was dropped."""
        self.s._execute = mock.Mock(side_effect=lambda turn, name, args: (True, "纪要写好了", []))
        its = lambda *many: tools(*(call(en.MINUTES_TOOL, _id=f"c{n}", **args) for n, args in enumerate(many)))
        self.turn("去掉第二条和第五条", its({"drop": [2]}, {"drop": [5]}, {"change": [{"n": 6, "who": "小林"}]}, {"files": ["a.txt"]}), its({"drop": [4]}), says("好了"))
        self.assertEqual([c.args[2] for c in self.s._execute.call_args_list], [{"drop": [2]}, {"files": ["a.txt"]}, {"drop": [4]}])
        self.assertEqual([r["output"] for r in self.of("tool_result") if not r["ok"]], [en.NUMBERS_WAIT] * 2)
        self.s._execute.reset_mock()
        some = [{"change": [{"n": 2, "who": "小林"}]}, {"change": [{"n": 5, "who": "小王"}]}, {"change": [{"n": 1, "kind": "todo"}]}, {"drop": [3]}]  # who does it moves none
        self.turn("改两条", its(*some), says("好了"))
        self.assertEqual([c.args[2] for c in self.s._execute.call_args_list], some[:3])

    def test_what_it_cannot_do_it_says(self):
        self.made("a.jpg", "合同.pdf", "报告.docx")
        for more, words in (({"min_size": "5MB"}, "没有 min_size 这一项，没有执行。能写的有 path、files、dates、skip、recursive、dry_run"), ({"path": "报告.docx."}, "名字末尾是点的，动不了"),
                            ({"path": "报告.docx.\\"}, "名字末尾是点的，动不了")):
            r = self.delete("*", **more)
            self.assertEqual((r["ok"], words in r["output"]), (False, True), r["output"])
        self.assertEqual((self.asked, self.there()), ([], ["a.jpg", "合同.pdf", "报告.docx"]))
        self.assertTrue(self.delete("*", exclude="合同")["ok"])
        self.assertEqual(self.there(), ["合同.pdf"])
        self.assertIs(self.of("diff")[-1]["deleted"], True)

    def test_only_the_list(self):
        self.made("a.jpg")
        for dry in (True, "true", "yes"):
            r = self.delete("*", dry_run=dry)
            self.assertTrue(r["ok"] and r["output"].startswith("还没有动，清单是这样（删除 a.jpg）：\n"), r["output"])
        self.assertEqual((self.asked, self.there()), ([], ["a.jpg"]))

    def test_what_the_turn_made_itself(self):
        """That is asked about like any other: the user may want it."""
        self.turn("做", tools(call("write_file", path="a.txt", content="x")), tools(call("delete_files", path="a.txt")), says("好"))
        self.assertEqual(([a[1] for a in self.asked], self.there()), (["要把「work」里的 a.txt 放进回收站，可以吗？"], []))
        self.turn("再做", tools(call("write_file", path="a.txt", content="y")), says("好"))
        self.assertEqual(self.there(), ["a.txt"])  # a new one: nobody asks
        self.store.rollback_turn()
        self.store.rollback_turn()
        self.assertEqual((self.there(), list(self.bin.iterdir())), ([], []))

    def test_a_yes_to_change_a_file_is_none_to_move_it(self):
        self.made("a.txt")
        self.turn("改", tools(call("edit_file", path="a.txt", old_text="a", new_text="b")), tools(call("delete_files", path="a.txt")), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要修改 a.txt，可以吗？", "要把「work」里的 a.txt 放进回收站，可以吗？"])
        self.assertEqual(self.store.rollback_turn()["message"], "a.txt 放回了原处，恢复了 a.txt。")
        self.assertEqual((self.there(), (self.tmp / "a.txt").read_text("utf-8")), (["a.txt"], "a.txt"))

    def test_the_yes_does_not_stay_behind(self):
        """Another file is there now: the yes to change the one before it went with that."""
        self.made("a.txt", "b.txt")
        edit = lambda name, old: tools(call("edit_file", path=name, old_text=old, new_text="x"))  # noqa: E731
        self.turn("改", edit("a.txt", "a"), tools(call("delete_files", path="a.txt")), tools(call("move_files", path="b.txt", rules=[{"rename": "a"}])), edit("a.txt", "b"), says("好"))
        self.assertEqual([a[1] for a in self.asked], ["要修改 a.txt，可以吗？", "要把「work」里的 a.txt 放进回收站，可以吗？", "要把 b.txt 改名成 a.txt，可以吗？", "要修改 a.txt，可以吗？"])

    def test_what_did_not_go(self):
        self.made("a.jpg", "b.jpg")
        with open(self.tmp / "a.jpg", "rb"):
            r = self.delete("*.jpg")
        self.assertFalse(r["ok"])
        self.assertTrue(r["output"].startswith("做了一部分：删除 b.jpg，原来要动 2 个。\n"), r["output"])
        self.assertTrue(r["output"].endswith("没动成：\na.jpg：正开着，或者没有权限\n请用户把正开着的关掉，再调一次，files 只写这几个文件"), r["output"])

    def test_nothing_to_do(self):
        self.made("a.txt", "图片/b.jpg")
        r = self.delete("没有的.txt")
        self.assertEqual((r["ok"], r["output"]), (False, "没有要删的文件。\n没找到：没有的.txt"))
        for args, why in (({}, "写清楚删哪些"), ({"files": "图片"}, "要删文件夹写 图片/"), ({"files": "*", "path": "没有"}, "没有这个文件或文件夹")):
            r = self.delete(**args)
            self.assertFalse(r["ok"])
            self.assertIn(why, r["output"])
        with mock.patch.object(en.native_tools.deletes.recycle, "of", side_effect=ValueError("U 盘和存储卡没有回收站")):
            self.assertIn("U 盘和存储卡没有回收站，删掉就找不回来，所以没有动", self.delete("a.txt")["output"])
        self.assertEqual((self.asked, len(self.there())), ([], 2))

    def test_stopped_while_the_question_is_up(self):
        self.made("a.jpg")
        self.s._gate = lambda *a: (self.s.interrupt(), (True, ""))[1]
        self.turn("删", tools(call("delete_files", path=".", files="*")), says("好了"))
        self.assertEqual((self.there(), self.store.turns[-1]["diffs"]), (["a.jpg"], []))

    def test_not_written_down_not_moved(self):
        self.made("a.jpg")
        with mock.patch.object(self.store, "_keep", return_value=""):
            r = self.delete("*")
        self.assertEqual((r["ok"], self.there(), list(self.bin.iterdir())), (False, ["a.jpg"], []))
        self.assertIn("没能记下", r["output"])

    def test_keys_and_our_own_files_stay(self):
        self.made("a.txt", ".voice-claude/auth.json", ".ssh/id_rsa", "x/.ssh/id_rsa")
        home = self.tmp / ".voice-claude"
        with mock.patch.object(en.native_files.paths, "HOME_DIR", home), mock.patch.object(en.native_files.Path, "home", return_value=self.tmp):
            for path, files in ((str(home / "auth.json"), ""), (".", ".voice-claude/"), (".ssh", "id_rsa"), (".", ".ssh/"), ("..", "work/")):
                r = self.delete(files, path=path)
                self.assertFalse(r["ok"], (path, files, r["output"]))
        self.assertEqual((self.asked, len(self.there())), ([], 4))

    def test_the_folders_people_name(self):
        known = {"桌面": self.tmp / "Desktop", "下载": self.tmp / "Downloads", "图片": self.tmp / "Pictures"}
        self.made("Downloads/a.tmp", "Downloads/旧/b.tmp", "Desktop/c.tmp", "Pictures/d.jpg")
        with mock.patch.object(en.native_tools.paths, "known_folders", return_value=known):
            self.assertTrue(self.delete("*.tmp", path="下载")["ok"])
            self.assertTrue(self.delete("旧/", path="下载")["ok"])
            self.assertTrue(self.delete(path="桌面/c.tmp")["ok"])
            self.assertIn("这是 Windows 用的文件夹，不能删", self.delete("Pictures/", path=str(self.tmp))["output"])
        self.assertEqual([a[1] for a in self.asked], ["要把「下载」里的 a.tmp 放进回收站，可以吗？", "要把「下载」里的 旧 文件夹（里面有 1 个文件）放进回收站，可以吗？", "要把「桌面」里的 c.tmp 放进回收站，可以吗？"])
        self.assertEqual(self.there(), ["Pictures/d.jpg"])

    def test_called_another_way(self):
        self.made("a.jpg", "b.jpg", "c.jpg", "d [1], 2.txt", "e.txt")
        self.turn("删", tools({"id": "c1", "type": "function", "function": {"name": "delete_file", "arguments": '{"file_path": "a.jpg"}'}}), says("好"))
        self.assertEqual((self.result()["ok"], self.there()), (True, ["b.jpg", "c.jpg", "d [1], 2.txt", "e.txt"]))
        self.assertTrue(self.delete(["b.jpg", "d [1], 2.txt"], skip=["c.jpg"])["ok"])  # a list where a text was asked for
        self.assertEqual(self.there(), ["c.jpg", "e.txt"])
        self.assertTrue(self.delete("*.jpg", recursive="false", dry_run="false", skip="", dates="")["ok"])
        self.assertEqual(self.there(), ["e.txt"])

    def test_a_link_and_not_what_it_leads_to(self):
        self.made("真的/a.txt")
        _winapi.CreateJunction(str(self.tmp / "真的"), str(self.tmp / "链接"))
        self.assertTrue(self.delete(path="链接/a.txt")["ok"])  # a file in there is one
        self.assertTrue(self.delete("链接/")["ok"])
        self.assertEqual((self.there(), (self.tmp / "真的").is_dir(), os.path.lexists(self.tmp / "链接")), ([], True, False))
        self.assertEqual(self.asked[1][1], "要把「work」里的 链接 文件夹 放进回收站，可以吗？")

    test_into_the_folder_whose_programs_start_with_windows = None


class LookingTests(Case):
    def test_the_end_of_a_long_output_is_kept_and_all_of_it_is_in_a_file(self):
        cmd = "1..6000 | % { \"line $_ of the build\" }; Write-Output 'error: the last line says why'; exit 3"
        self.turn("跑", tools(call("run_shell", command=cmd)), says("看到了"))
        out = self.result()["output"]
        sent = self.payloads[-1]["messages"][-1]["content"]
        self.assertTrue(sent.startswith("退出码 3\nline 1 of the build"))
        self.assertTrue(sent.endswith("error: the last line says why"))
        self.assertLess(len(sent), en.native_tools.MAX_COMMAND_CHARS + 500)
        self.assertIn("中间省略", out)
        whole = Path(re.search(r"全文在 (.+?\.txt)", sent)[1])
        self.assertIn("line 3000 of the build", whole.read_text("utf-8"))
        self.assertIsNone(en.native_files.refuse_read(whole) or None)  # it may look there

    def test_only_the_latest_outputs_are_kept(self):
        d = en.native_files.paths.OUTPUTS_DIR
        with mock.patch.object(en.native_tools, "KEEP_OUTPUTS", 2):
            for _ in range(4):
                en.native_tools.shorten("x" * 100, 50)
        self.assertEqual(len(list(d.glob("*.txt"))), 2)

    def test_searching_the_whole_user_folder_begins_with_the_users_own_places(self):
        home = self.tmp / "home"
        for f in ("AppData/Local/x/note.txt", "Documents/note.txt", "Desktop/note.txt", ".cache/note.txt", "work/note.txt", "Downloads/build/note.txt"):
            (home / f).parent.mkdir(parents=True, exist_ok=True)
            (home / f).write_text("要找的字", "utf-8")
        folders = {"桌面": home / "Desktop", "文档": home / "Documents", "下载": home / "Downloads"}
        with mock.patch.object(Path, "home", return_value=home), mock.patch.object(en.native_files.paths, "known_folders", return_value=folders):
            self.turn("找", tools(call("search_files", pattern="要找的", path=str(home))), says("好"))
            self.assertEqual([x.split(":")[0] for x in self.result()["output"].splitlines()], [r"Desktop\note.txt", r"Documents\note.txt", r"work\note.txt"])
            self.turn("找", tools(call("search_files", pattern="要找的", path=str(home / "AppData"))), says("好"))
            self.assertIn("note.txt", self.result()["output"])  # named, it is searched


class ShellTests(Case):
    def test_everyday_commands_run_and_risky_ones_ask(self):
        self.answer = False
        (self.tmp / "keep.txt").write_text("x", "utf-8")
        self.turn("跑", tools(call("run_shell", command="Write-Output hi")), tools(call("run_shell", command="Remove-Item keep.txt")), says("好"))
        self.assertEqual(self.of("tool_result")[0]["output"], "hi")
        self.assertEqual([a[0] for a in self.asked], ["native_shell"])
        self.assertTrue((self.tmp / "keep.txt").exists())

    def test_a_file_written_past_the_file_tools_is_asked_about(self):
        f = self.tmp / "a.txt"
        f.write_text("old", "utf-8")
        self.answer = False
        self.turn("改", tools(call("run_shell", command=f"$p = '{f}'; [System.IO.File]::WriteAllText($p, 'new')")), says("没有改"))
        self.assertEqual((self.asked[0][0], f.read_text("utf-8")), ("native_shell", "old"))
        self.assertIn("a.txt", self.asked[0][1])

    def test_what_a_command_did_to_a_file_is_shown_and_taken_back(self):
        a, b = self.tmp / "a.txt", self.tmp / "b.txt"
        a.write_bytes("一\r\n".encode("gbk"))
        b.write_text("keep me", "utf-8")
        self.turn("改", tools(call("run_shell", command="[IO.File]::WriteAllText((Join-Path $pwd 'a.txt'), 'new'); Remove-Item b.txt")), says("好了"))
        self.assertEqual((a.read_text("utf-8"), b.exists(), len(self.asked)), ("new", False, 1))
        self.assertEqual(sorted((Path(d["path"]).name, d["action"]) for d in self.of("diff")), [("a.txt", "edit"), ("b.txt", "delete")])
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual((a.read_bytes(), b.read_text("utf-8")), ("一\r\n".encode("gbk"), "keep me"))
        self.turn("看", tools(call("run_shell", command="Get-Content b.txt")), says("看了"))
        self.assertEqual(len(self.of("diff")), 2)  # nothing changed, nothing shown

    def test_voice_claudes_own_data_is_not_changed_by_a_command(self):
        f = en.native_files.paths.HOME_DIR / "config.toml"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x = 1", "utf-8")
        self.addCleanup(f.unlink)
        for c in (f"Add-Content '{f}' 'y = 2'", f"'y' > \"{f}\"", f"Remove-Item '{f}'", f"$p = '{f}'; [IO.File]::WriteAllText($p, 'y')"):
            self.turn("改", tools(call("run_shell", command=c)), says("不行"))
            self.assertIn("自己的数据", self.result()["output"], c)
        self.turn("看", tools(call("run_shell", command=f"Get-Content '{f}'")), says("好"))
        self.assertEqual((f.read_text("utf-8"), self.result()["output"], self.asked), ("x = 1", "x = 1", []))

    def test_stop_ends_a_running_command(self):
        self.script = [tools(call("run_shell", command="Start-Sleep 60"), call("read_file", "c2", path="a.txt"))]
        self.s.send("等")
        end = time.time() + 10
        while not self.of("tool") and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.5)
        t0 = time.time()
        self.s.interrupt()
        self.assertTrue(self.s.turn_done.wait(15))
        self.assertLess(time.time() - t0, 8)
        self.assertEqual(self.of("done")[-1]["status"], "interrupted")
        self.assertEqual(self.store.turns[-1]["status"], "interrupted")
        # the next sentence is one the vendor accepts: every call has its result
        self.turn("继续", says("好"))
        msgs = self.payloads[-1]["messages"]
        want = [tc["id"] for m in msgs for tc in m.get("tool_calls") or []]
        self.assertEqual(want, [m["tool_call_id"] for m in msgs if m["role"] == "tool"])


class TalkTests(Case):
    def test_a_plain_answer(self):
        done = self.turn("你好", says("你好呀"), turn_id="t-1")
        self.assertEqual((done["status"], done["message"], done["turn_id"]), ("ok", "你好呀", "t-1"))
        self.assertEqual([t["id"] for t in self.store.turns], ["t-1"])
        u = self.of("usage")[0]
        self.assertEqual((u["tokens"], u["cost_usd"]), (USAGE, None))
        self.assertIn(round(u["cost_cny"] * 1e6, 3), (5 + 0.02 + 8, 2 * (5 + 0.02 + 8)))  # twice in DeepSeek's dear hours
        self.assertIn("系统提示", self.payloads[0]["messages"][0]["content"])

    def test_the_end_of_a_turn_always_arrives(self):
        """The window waits for it: trouble with the disk must not keep it back."""
        with mock.patch.object(self.store, "finish_turn", side_effect=RuntimeError("no room")):
            self.assertEqual(self.turn("你好", says("你好。"))["status"], "ok")

    def test_the_reason_of_a_failed_turn_stays_with_the_conversation(self):
        broke, refused = OSError("disk full"), "DeepSeek 余额不足，充值后再说。"
        for step, said, why in ((lambda say, stop: (say("先看一下。"), broke)[1], "先看一下。", "disk full"), (broke, "", "disk full"),
                                (api.ApiError(402, "Insufficient Balance"), refused, refused)):
            done, t = self.turn("看", step), self.store.turns[-1]
            self.assertEqual((done["message"], t["assistant"], t["status"], t["why"]), (why, said, "error", why))

    def test_a_quiet_turn_is_not_the_users(self):
        self.turn("你好", says("好"))
        self.turn("记一条", tools(call("list_dir")), says("记了"), quiet=True)
        self.assertEqual([t["user"] for t in self.store.turns], ["你好"])
        self.assertEqual(self.store.turns[0]["tools"], [])

    def test_an_answer_that_was_given_needs_no_last_word(self):
        note = lambda **kw: tools(call(en.RECORD_TOOL, what="x"), **kw)
        self.turn("问", note(content="答案是四。"), says(""), says("下一句"))
        self.assertEqual((self.s._turn.text, len(self.script)), ("答案是四。", 1))
        self.turn("记一条", note(), says(""), says("多余"), quiet=True)
        self.assertEqual((self.s._turn.text, len(self.script)), ("", 1))
        self.turn("看看", tools(call("list_dir"), content="我来看看。"), says(""), says("里面有两个文件。"))
        self.assertEqual(self.s._turn.text, "我来看看。\n里面有两个文件。")
        self.assertTrue(all(m.get("content") or m.get("tool_calls") for m in self.s.messages))  # Kimi refuses an empty message

    def test_thinking_goes_back_with_its_message(self):
        self.turn("看", tools(call("list_dir"), reasoning="想一想"), says("好"))
        self.assertEqual(self.payloads[1]["messages"][2]["reasoning_content"], "想一想")

    def test_a_busy_vendor_is_tried_again(self):
        self.turn("你好", api.ApiError(503, "busy"), api.ApiError(429, "slow"), says("好"))
        self.assertEqual(self.of("done")[-1]["status"], "ok")
        self.assertEqual([e["final"] for e in self.of("api_error")], [False])

    def test_a_refusal_is_said_in_the_windows_words(self):
        for status, word in ((402, "余额"), (401, "key")):
            done = self.turn("你好", api.ApiError(status, "nope"))
            self.assertEqual((done["status"], done["api_status"]), ("error", status))
            self.assertIn(word, self.of("api_error")[-1]["text"])
        self.turn("你好", api.ApiError(429, *api.error_text('{"error": {"message": "please top up", "type": "exceeded_current_quota_error"}}')))
        self.assertIn("余额不足", self.of("api_error")[-1]["text"])
        self.assertEqual(len(self.payloads), 3)  # not tried again

    def test_an_answer_goes_on_where_the_connection_went(self):
        def half(on_delta, stop):
            on_delta("一共两步，先")
            return api.ApiError(0, "断了")
        self.assertEqual(self.turn("怎么办", half, says("一共两步，先关机，再开机。"))["status"], "ok")
        self.assertEqual((self.store.turns[-1]["assistant"], self.of("api_error")), ("一共两步，先关机，再开机。", []))
        self.turn("然后呢", says("没了"))
        self.assertEqual([m["content"].split("\n")[-1] for m in self.payloads[-1]["messages"][1:]], ["怎么办", "一共两步，先关机，再开机。", "然后呢"])

    def test_what_was_said_stays_when_the_connection_does_not_come_back(self):
        def half(on_delta, stop):
            on_delta("说了一半")
            return api.ApiError(0, "断了")
        done = self.turn("你好", half, *[api.ApiError(0, "断了")] * 3)
        self.assertEqual((done["status"], self.store.turns[-1]["assistant"]), ("error", "说了一半"))
        self.assertIn("连不上 DeepSeek", self.of("api_error")[-1]["text"])
        self.assertEqual(self.s.messages[-1]["content"], "说了一半")

    def test_a_dead_proxy_is_named_and_the_turn_goes_on_when_it_is_back(self):
        looked, off = [], network.Found(network.Stop("proxy", "refused"), network.Way("127.0.0.1", 7890), level=3)
        with mock.patch.object(network, "look", lambda *a: looked.append(a) or off):
            self.assertEqual(self.turn("你好", *[api.ApiError(0, "10061")] * 3, says("好"))["status"], "ok")
            (told,), why = self.of("api_error"), "代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件，或者到 Windows 设置 → 网络和 Internet → 代理，关掉「使用代理服务器」。"
            self.assertEqual((told["text"], told["final"], len(looked)), (why + "正在重试。", False, 1))  # looked at once, and said once
            self.assertEqual((looked[0][0], self.store.turns[-1]["assistant"]), ("https://api.deepseek.com/v1/chat/completions", "好"))
            done = self.turn("还在吗", *[api.ApiError(0, "10061")] * 4)
        end = self.of("api_error")[-1]
        self.assertEqual((done["status"], done["message"], end["why"], end["text"], end["final"]), ("error", why, why, "试了几次，还是连不上。", True))  # (it has just been said)
        words = "API key 里有不该有的字符：设置 → AI 服务商，重新粘贴一次。"
        self.turn("你好", api.ApiError(-1, words))  # it has not left the computer: told as it is
        self.assertEqual(self.of("api_error")[-1]["text"], words)

    def test_it_breaks_in_the_middle_of_an_answer_and_again_later(self):
        """Whoever knows can open the proxy program in time."""
        off = lambda name: network.Found(network.Stop("proxy", "refused"), network.Way("127.0.0.1", name), level=3)
        broke, found = lambda raw="10061": api.ApiError(0, raw), []

        def half(on_delta, stop):
            on_delta("一共两步，先")
            return broke()
        with mock.patch.object(network, "look", lambda *a: found.pop(0)):
            found += [off(7890), off(7890), off(7891), off(7891)]
            self.assertEqual(self.turn("怎么办", half, broke(), broke(), says("一共两步，先看看。"))["status"], "ok")
            self.assertEqual([e["text"].split("（")[1][:14] for e in self.of("api_error")], ["127.0.0.1:7890"])
            # a hiccup, then a step, then it breaks again: told again. A busy vendor in every step is told once
            self.events.clear()
            self.turn("再看看", broke(), broke(), tools(call("list_dir")), broke(), broke(), broke("timed out"), says("好"))
            self.assertEqual([e["text"].split("（")[1][:14] for e in self.of("api_error")], ["127.0.0.1:7890", "127.0.0.1:7891"])
            self.assertEqual(found, [])
        self.events.clear()
        busy = lambda: api.ApiError(503, "busy")
        self.turn("再来", busy(), busy(), tools(call("list_dir")), busy(), busy(), says("好"))
        self.assertEqual([e["text"] for e in self.of("api_error")], ["DeepSeek 服务器忙，正在重试。"])

    def test_stopped_while_it_is_looked_at(self):
        """It takes seconds to find out what is in the way: 停 counts in the meantime, and nothing is told after it."""
        def look(url, windows, stop):
            self.s.interrupt()
            return network.Found(network.Stop("there", "silent"))
        with mock.patch.object(network, "look", look):
            for n in (4, 2):  # after the last try, and before another one
                done = self.turn("你好", *[api.ApiError(0, "[WinError 10060] A connection attempt failed")] * n, says("好"))
                self.assertEqual((done["status"], self.of("api_error"), self.store.turns[-1]["status"]), ("interrupted", [], "interrupted"))
                self.script.clear()

    def test_a_long_answer_is_brought_to_its_end(self):
        self.assertEqual(self.turn("写", says("上半，", finish="length"), says("下半。"))["message"], "上半，下半。")
        self.assertIn("没有说完", self.turn("写", *[says(f"第{i}段。", finish="length") for i in range(9)])["message"])
        self.assertIn("想得太久", self.turn("想", says("", finish="length"))["message"])

    def test_a_file_too_long_for_one_piece_is_not_half_written(self):
        cut = tools({"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "a.txt", "content": "写到一'}}, finish="length")
        self.turn("写", cut, says("好"))
        self.assertIn("分几次做", self.payloads[1]["messages"][-1]["content"])
        self.assertFalse((self.tmp / "a.txt").exists())

    def test_calls_that_are_almost_right_run_and_still_ask(self):
        (self.tmp / "a.txt").write_text("旧", "utf-8")
        call_ = {"id": "c1", "type": "function", "function": {"name": "Edit_File", "arguments": '```json\n{"file_path": "a.txt", "old_string": "旧", "new_string": "新",}\n```'}}
        self.turn("改", tools(call_), says("好了"))
        self.assertEqual(((self.tmp / "a.txt").read_text("utf-8"), [a[0] for a in self.asked]), ("新", ["native_write"]))
        sent = self.payloads[1]["messages"][2]["tool_calls"][0]["function"]  # and the model sees how it is done
        self.assertEqual((sent["name"], json.loads(sent["arguments"])), ("edit_file", {"path": "a.txt", "old_text": "旧", "new_text": "新"}))

    def test_bad_arguments_and_unknown_tools_are_told_to_the_model(self):
        bad = {"id": "", "type": "function", "function": {"name": "read_file", "arguments": "{oops"}}
        self.turn("x", tools(bad, call("nope", "c2")), says("好"))
        self.assertEqual([d["ok"] for d in self.of("tool_result")], [False, False])
        msgs = self.payloads[1]["messages"]
        self.assertTrue(msgs[2]["tool_calls"][0]["id"])
        self.assertEqual(json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"]), {"没有读懂的原文": "{oops"})
        self.assertIn("重写一遍", msgs[3]["content"])

    def test_a_call_written_into_the_answer(self):
        text = '看一下。<｜DSML｜tool_calls><｜DSML｜invoke name="list_dir"></｜DSML｜invoke></｜DSML｜tool_calls>'
        self.turn("看", says(text), says("空的。"))
        self.assertEqual((self.s._turn.text, [t["name"] for t in self.of("tool")]), ("看一下。\n空的。", ["list_dir"]))
        self.turn("看", says(text[:-60]), says("空的。"))
        self.assertEqual((self.payloads[-1]["messages"][-1]["content"], self.s._turn.text), (en.GARBLED, "看一下。\n空的。"))

    def test_going_round_in_circles_ends(self):
        again = lambda i: tools(call("read_file", f"c{i}", path="没有.txt"))  # noqa: E731
        done = self.turn("读", *[again(i) for i in range(6)], says("文件不在，给我路径。"))
        self.assertEqual((done["message"], done["status"]), ("文件不在，给我路径。", "ok"))
        results = [m["content"] for m in self.payloads[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual(["不要再重复" in r for r in results], [False, False, True, True, True, True])
        self.assertEqual(self.payloads[-1]["messages"][-1]["content"], en.STUCK)
        self.turn("读", *[again(i) for i in range(9)])  # it does not listen: what it calls is not run any more
        self.assertIn("没有进展", self.s._turn.text)
        self.assertEqual(len(self.script), 2)

    def test_the_list_beside_other_steps_is_no_circle(self):
        for i in range(8):
            (self.tmp / f"{i}.txt").write_text(str(i), "utf-8")
        same = lambda i: self.steps("in_progress", "pending", _id=f"p{i}")  # noqa: E731
        d = self.turn("读八个", *[tools(same(i), call("read_file", f"c{i}", path=f"{i}.txt")) for i in range(8)],
                      tools(self.steps("completed", "completed", _id="p9")), says("读完了。"))
        self.assertEqual(d["message"], "读完了。")
        self.turn("只会写清单", *[tools(same(i)) for i in range(9)])  # and nothing else: that is one
        self.assertIn("没有进展", self.s._turn.text)
        n = len(self.payloads)  # a list that changes each time hides no failures
        self.turn("一直失败", *[tools(call("todo_write", f"p{i}", todos=[{"content": f"第 {i} 次", "status": "in_progress"}]),
                                 call("read_file", f"c{i}", path=f"没有{i}.txt")) for i in range(30)])
        self.assertLess(len(self.payloads) - n, 20)

    def test_closing_mid_turn_keeps_what_was_said(self):
        go = threading.Event()

        def slow(on_delta, stop):
            on_delta("说到一半")
            go.set()
            stop.wait(10)
            return says("")
        self.script = [slow]
        self.s.send("讲")
        self.assertTrue(go.wait(15))
        self.s.close()
        n = len(self.events)
        time.sleep(0.4)
        self.assertEqual(len(self.events), n)  # nothing after the end
        self.assertEqual((self.store.turns[-1]["assistant"], self.store.turns[-1]["status"]), ("说到一半", "interrupted"))
        self.assertEqual(self.of("usage"), [])  # nobody has told what it cost

    def test_what_a_turn_has_cost_counts_when_it_is_cut_off(self):
        go = threading.Event()

        def slow(on_delta, stop):
            go.set()
            stop.wait(10)
            return says("")
        self.script = [tools(call("list_dir")), tools(call("list_dir", "c2")), slow]
        self.s.send("看", turn_id="t1")
        self.assertTrue(go.wait(15))
        self.s.close()
        self.assertEqual([(u["tokens"]["input"], u["turn"]) for u in self.of("usage")], [(10, "t1")])
        self.assertIsNotNone(self.of("usage")[0]["cost_cny"])
        time.sleep(0.3)
        self.assertEqual(len(self.of("usage")), 1)  # once
        self.s = self.session()
        self.turn("记一条", says("记了"), quiet=True)
        self.assertIsNone(self.of("usage")[-1]["turn"])  # counted, but no part of an answer of yours

    def test_words_said_while_the_last_turn_is_stopping_come_after_it(self):
        def slow(on_delta, stop):
            stop.wait(10)
            time.sleep(0.3)
            return {}
        self.script = [slow, says("第二句的回答")]
        self.s.send("一")
        time.sleep(0.2)
        self.s.interrupt()
        self.s.send("二")
        self.assertTrue(self.s.turn_done.wait(15))
        self.assertEqual([d["status"] for d in self.of("done")], ["interrupted", "ok"])

    def test_what_you_say_while_it_works_goes_in_after_the_step(self):
        (self.tmp / "a.txt").write_text("甲", "utf-8")

        def two_steps(on_delta, stop):
            self.s.words_for = "t1"  # you say something while it writes this
            return tools(call("read_file", "c1", path="a.txt"), call("list_dir", "c2", path="."), content="先看看。")
        d = self.turn("整理一下", two_steps, turn_id="t1")
        self.assertEqual((d["status"], d["goes_on"], len(self.payloads)), ("ok", True, 1))  # both steps done, nothing asked after them
        self.assertEqual([r["ok"] for r in self.of("tool_result")], [True, True])
        self.assertEqual((self.store.turns[-1]["assistant"], self.store.turns[-1]["status"]), ("先看看。", "ok"))
        d = self.turn("对了，标题用红色", says("好，接着做。"), turn_id="t2")
        self.assertNotIn("goes_on", d)
        sent = self.payloads[-1]["messages"]
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "tool", "tool", "user"])
        self.assertIn("前面没做完的接着做完", sent[-1]["content"])
        self.assertTrue(sent[-1]["content"].endswith("对了，标题用红色"))
        self.assertEqual(self.store.in_words()[1][1]["content"], "先看看。\n（做到这里用户说了下一句，剩下的还没做）")  # for another engine
        self.turn("谢谢", says("不客气"))
        self.assertNotIn("前面没做完的", self.payloads[-1]["messages"][-1]["content"])  # said once
        self.assertEqual(self.store.turns[-2]["user"], "对了，标题用红色")  # not in your own words

    @staticmethod
    def steps(*states, _id="p1"):
        return call("todo_write", _id, todos=[{"content": c, "status": s} for c, s in zip("甲乙丙", states)])

    def test_the_list_of_steps_is_kept_and_what_is_left_undone_is_asked_about_once(self):
        (self.tmp / "a.txt").write_text("甲", "utf-8")
        d = self.turn("做三件事", tools(self.steps("in_progress", "pending", "pending"), call("read_file", "c2", path="a.txt")),
                      tools(self.steps("completed", "in_progress", "pending", _id="p2")), says("第一件做完了，接下来做第二件。"),
                      tools(self.steps("completed", "completed", "in_progress", _id="p3")), says("都做完了。"))
        self.assertEqual([r["output"] for r in self.of("tool_result") if r["name"] == "todo_write"], ["记下了。现在做：甲", "记下了。现在做：乙", "记下了。现在做：丙"])
        self.assertEqual([t["input"]["now"] for t in self.of("tool") if t["name"] == "todo_write"], ["第 1 步，共 3 步：甲", "第 2 步，共 3 步：乙", "第 3 步，共 3 步：丙"])
        self.assertEqual(self.payloads[3]["messages"][-1], {"role": "user", "content": en.UNDONE.format("丙", "")})
        self.assertIn("就把清单改对", en.UNDONE)
        self.assertEqual((d["message"], todos.at(self.store.turns)), ("第一件做完了，接下来做第二件。\n都做完了。", {}))

    def test_no_pushing_when_it_asks_or_when_you_have_changed_your_mind(self):
        self.turn("做三件事", tools(self.steps("in_progress", "pending", "pending")), says("第一件要用哪个文件？"))
        self.assertEqual(len(self.payloads), 2)
        self.turn("先不做了，几点了", says("八点。"))  # another matter: the old list is not held against it
        self.assertEqual((len(self.payloads), todos.at(self.store.turns)), (3, {}))
        self.turn("再来", tools(self.steps("in_progress", "pending", "pending")), says("没办法做。"), says("真的没办法。"))
        self.assertEqual((len(self.payloads), todos.at(self.store.turns)["now"]), (6, "第 1 步，共 3 步：甲"))  # asked once
        self.turn("又来", tools(self.steps("in_progress", "pending", "pending")), says("**先画哪一张？**\n1. 柱状图\n2. 折线图"))
        self.assertEqual(len(self.payloads), 8)

    def test_after_your_words_it_goes_on_with_the_list(self):
        def writes(on_delta, stop):
            self.s.words_for = "t1"
            return tools(self.steps("in_progress", "pending", "pending"))
        self.assertTrue(self.turn("做三件事", writes, turn_id="t1")["goes_on"])
        self.turn("用红色", says("好，用红色。"), says("都好了。"), turn_id="t2")
        self.assertEqual(self.payloads[-1]["messages"][-1]["content"], en.UNDONE.format("乙、丙", en.HALT))

    def test_told_to_halt_it_may_say_nothing_more(self):
        def writes(on_delta, stop):
            self.s.words_for = "t1"
            return tools(self.steps("in_progress", "pending", "pending"))
        self.turn("做三件事", writes, turn_id="t1")
        d = self.turn("停一下", says("好，先停在这里。"), says(""), turn_id="t2")
        self.assertEqual((d["message"], len(self.payloads)), ("好，先停在这里。", 3))
        self.assertEqual(todos.at(self.store.turns)["now"], "第 1 步，共 3 步：甲")  # still to be seen

    def test_two_remarks_a_failure_and_an_early_end_lose_nothing(self):
        def writes(turn, *calls):
            def f(on_delta, stop):
                self.s.words_for = turn
                return tools(*calls)
            return f
        self.turn("做三件事", writes("t1", self.steps("in_progress", "pending", "pending")), turn_id="t1")
        self.turn("标题用红色", writes("t2", call("list_dir")), turn_id="t2")
        self.assertEqual(todos.at(self.store.turns)["now"], "第 1 步，共 3 步：甲")
        self.turn("字大一点", api.ApiError(402, "no money", "x"), turn_id="t3")  # it did not go through
        self.assertTrue(self.store.unfinished())

        def ends_early(on_delta, stop):
            self.s.words_for = "t4"
            return says("第一件做完了。")
        d = self.turn("字大一点", ends_early, turn_id="t4")
        self.assertIn("前面没做完的接着做完", self.payloads[-1]["messages"][-1]["content"])
        self.assertTrue(d["goes_on"])  # two steps are left, and your next words wait: they go first
        self.turn("谢谢", says("好。"), says("都好了。"), turn_id="t5")
        self.assertIn("前面没做完的接着做完", self.payloads[-2]["messages"][-1]["content"])
        self.assertEqual(self.payloads[-1]["messages"][-1]["content"], en.UNDONE.format("乙、丙", en.HALT))

    def test_a_yes_holds_for_all_of_the_work(self):
        (self.tmp / "报告.txt").write_text("一\n二\n", "utf-8")
        edit = lambda a, b, i: call("edit_file", i, path="报告.txt", old_string=a, new_string=b)  # noqa: E731

        def first(on_delta, stop):
            self.s.words_for = "t1"
            return tools(edit("一", "壹", "c1"))
        self.turn("改报告", first, turn_id="t1")
        self.turn("标题用红色", tools(edit("二", "贰", "c2")), says("好了。"), turn_id="t2")
        self.assertEqual((len(self.asked), (self.tmp / "报告.txt").read_text("utf-8")), (1, "壹\n贰\n"))
        self.turn("再改", tools(edit("贰", "2", "c3")), says("好了。"), turn_id="t3")
        self.assertEqual(len(self.asked), 2)  # another work: asked again

    def test_a_list_alone_needs_no_more_words(self):
        d = self.turn("做一件事", tools(self.steps("completed"), content="做好了。"), says(""))
        self.assertEqual((d["message"], len(self.payloads)), ("做好了。", 2))
        d = self.turn("做三件事", tools(self.steps("pending", "pending", "pending"), content="好，我分三步做。"), says(""), says("第一步要用哪个文件？"))
        self.assertEqual(d["message"], "好，我分三步做。\n第一步要用哪个文件？")  # nothing was done yet: asked once more
        self.turn("写坏的", tools(call("todo_write", todos="甲、乙")), says("好。"))
        self.assertEqual((self.result()["ok"], self.result()["output"][:14]), (False, "todos 要写成一个列表，"))

    def test_words_taken_back_in_time_change_nothing(self):
        (self.tmp / "a.txt").write_text("甲", "utf-8")
        self.s.words_for = "another-turn"
        d = self.turn("读", tools(call("read_file", path="a.txt")), says("是甲"), turn_id="t1")
        self.assertNotIn("goes_on", d)
        self.assertEqual(self.store.turns[-1]["assistant"], "是甲")

    def test_a_key_in_a_tools_output_is_hidden(self):
        with mock.patch.object(access, "load_auth", return_value={"deepseek_api_key": "sk-0123456789abcdef"}):
            (self.tmp / "log.txt").write_text("key sk-0123456789abcdef", "utf-8")
            self.turn("看", tools(call("read_file", path="log.txt")), says("好"))
        self.assertNotIn("0123456789abcdef", json.dumps(self.payloads, ensure_ascii=False))


class ConversationTests(Case):
    def test_a_new_process_goes_on_with_what_was_said(self):
        self.turn("我叫小明", says("记住了"))
        self.s.close()
        self.s = self.session()
        self.turn("我叫什么", says("小明"))
        said = [m["content"] for m in self.payloads[-1]["messages"][1:]]
        self.assertEqual([x.split("\n")[-1] for x in said], ["我叫小明", "记住了", "我叫什么"])
        self.assertRegex(said[0], r"^（现在是 \d{4}-\d\d-\d\d 星期. \d\d:\d\d）\n")

    def test_a_restart_on_the_same_vendor_keeps_the_details_another_gets_the_words(self):
        self.turn("看", tools(call("list_dir")), says("好"))
        self.s.restart("deepseek-v4-pro")
        self.assertIn("tool", [m["role"] for m in self.s.messages])
        self.s.restart(provider="kimi")
        self.assertEqual([m["role"] for m in self.s.messages], ["user", "assistant"])
        self.assertEqual(self.s.provider, "kimi")

    def test_a_fresh_start_deletes_nothing(self):
        self.turn("以前", says("好"))
        self.s.restart(fresh=True)
        self.assertEqual((self.s.messages, len(self.store.turns)), ([], 1))

    def test_rewinding_files_and_words(self):
        f = self.tmp / "a.txt"
        f.write_text("1", "utf-8")
        self.turn("一", says("好"), turn_id="t1")
        self.turn("二", tools(call("edit_file", path="a.txt", old_text="1", new_text="2")), says("好"), turn_id="t2")
        self.turn("三", tools(call("edit_file", path="a.txt", old_text="2", new_text="3")), says("好"), turn_id="t3")
        dry = self.s.rewind_files(["t2", "t3"], dry_run=True)
        self.assertEqual((dry["ok"], dry["files"], f.read_text("utf-8")), (True, [str(f.resolve())], "3"))
        self.assertTrue(self.s.rewind_files(["t2", "t3"])["ok"])
        self.s.rewind_to(None, {"turn": "t2"})
        self.assertEqual(f.read_text("utf-8"), "1")
        self.assertEqual([m["content"].split("\n")[-1] for m in self.s.messages], ["一", "好"])


    def test_the_details_are_there_after_a_restart_of_the_program(self):
        (self.tmp / "a.txt").write_text("里面写着四十二", "utf-8")
        self.turn("看 a", tools(call("read_file", path="a.txt"), reasoning="先看文件"), says("看了"))
        before = self.payloads[-1]["messages"] + [{"role": "assistant", "content": "看了"}]
        self.s.close()
        self.s = self.session()
        self.turn("写着什么", says("四十二"))
        self.assertEqual(self.payloads[-1]["messages"][:-1], before)  # exactly as it was: the vendor's cache goes on too

    def test_an_emergency_stop_keeps_the_details(self):
        self.turn("看", tools(call("list_dir")), says("好"))
        self.s.kill()
        self.s.restart()
        self.assertEqual([m["role"] for m in self.s.messages], ["user", "assistant", "tool", "assistant"])

    def test_what_was_said_to_another_engine_meanwhile(self):
        self.turn("看", tools(call("list_dir")), says("好"), turn_id="t1")
        self.s.close()
        self.store.begin_turn("问了别人", provider="claude", turn_id="t2")
        self.store.finish_turn("t2", "别人答了")
        self.s = self.session()
        self.assertEqual([m["content"].split("\n")[-1] for m in self.s.messages][-3:], ["好", "问了别人", "别人答了"])
        self.s.close()
        self.s = self.session()  # known now: not told twice
        self.assertEqual(len(self.s.messages), 6)

    def test_what_was_taken_back_on_another_engine(self):
        self.turn("一", says("好"), turn_id="t1")
        self.turn("记一条", says("记了"), quiet=True)
        self.turn("二", says("好"), turn_id="t2")
        self.s.close()
        self.store.truncate_before("t2")
        self.s = self.session()
        self.assertEqual(self.s.context.turns[:2], ["t1", "t1"])
        self.assertNotIn("t2", self.s.context.turns)
        self.assertEqual(len(self.s.messages), 4)  # the quiet turn is not the user's to take back

    def test_a_conversation_that_is_over(self):
        self.turn("一", says("好"))
        self.s.close()
        self.assertTrue(self.store.context_file.exists())
        self.assertTrue(self.store.delete_file())
        self.assertEqual(list(self.store.path.parent.glob("n1*")), [])

    def test_the_time_is_told_once_in_a_while(self):
        self.turn("一", says("好"))
        self.turn("二", says("好"))
        self.s._told -= timedelta(minutes=11)
        self.turn("三", says("好"))
        self.assertEqual(["现在是" in m["content"] for m in self.s.messages if m["role"] == "user"], [True, False, True])
        self.assertNotIn("现在是", self.payloads[-1]["messages"][0]["content"])  # the vendor's cache begins with this one
        self.assertEqual([t["user"] for t in self.store.turns], ["一", "二", "三"])


class RefusedTests(Case):
    """DeepSeek and Kimi do not take some contents; one such page must not be the end of the conversation."""
    NO = api.ApiError(400, "Content Exists Risk", "invalid_request_error")

    def test_a_page_that_is_not_taken_gives_way(self):
        (self.tmp / "a.txt").write_text("不收的内容", "utf-8")
        done = self.turn("读 a", tools(call("read_file", path="a.txt")), self.NO, says("这里看不了。"))
        self.assertEqual((done["status"], done["message"]), ("ok", "这里看不了。"))
        self.assertIn("不收这段内容", self.payloads[-1]["messages"][-1]["content"])
        self.assertNotIn("不收的内容", json.dumps(self.s.messages, ensure_ascii=False))

    def test_a_sentence_that_is_not_taken_leaves(self):
        self.turn("一", says("好的"))
        done = self.turn("不收的话", self.NO, self.NO)
        self.assertEqual((done["status"], done["message"]), ("error", "DeepSeek 不收这段内容（内容审查），换个说法再试。"))
        self.turn("二", says("好"))
        self.assertEqual([m["content"].split("\n")[-1] for m in self.payloads[-1]["messages"][1:]], ["一", "好的", "二"])  # the last answer is back
        self.s.close()
        self.store.context_file.unlink()
        self.s = self.session()
        self.assertNotIn("不收的话", json.dumps(self.s.messages, ensure_ascii=False))

    def test_words_put_in_that_are_not_taken_leave_the_steps_before_them(self):
        (self.tmp / "a.txt").write_text("四十二", "utf-8")

        def reads(on_delta, stop):
            self.s.words_for = "t1"
            return tools(call("read_file", path="a.txt"))
        self.turn("读 a", reads, turn_id="t1")
        self.assertEqual(self.turn("不收的话", self.NO, self.NO, turn_id="t2")["status"], "error")
        self.turn("写着什么", says("四十二"), turn_id="t3")
        sent = self.payloads[-1]["messages"]
        self.assertIn("四十二", sent[-2]["content"])
        self.assertIn("前面没做完的接着做完", sent[-1]["content"])

    def test_an_answer_of_its_own_that_it_does_not_take_back(self):
        self.turn("一", says("自己说的，自己又不收"))
        self.assertEqual(self.turn("二", self.NO, says("好"))["status"], "ok")
        self.assertNotIn("自己又不收", json.dumps(self.s.messages, ensure_ascii=False))

    def test_an_answer_that_is_filtered_away(self):
        (self.tmp / "a.txt").write_text("x", "utf-8")
        self.turn("读", tools(call("read_file", path="a.txt")), says("", finish="content_filter"), says("换一个。"))
        self.assertEqual(self.s._turn.text, "换一个。")
        self.assertIn("不肯回答", self.turn("说", says("", finish="content_filter"), says("", finish="content_filter"))["message"])
        self.assertIn("换一个。", [m["content"] for m in self.s.messages])  # the answer before it was not to blame


class LongTests(Case):
    """A conversation that no longer fits: its older part becomes a summary, with what the user said word for word."""

    def setUp(self):
        super().setUp()
        for name, value in (("LIMIT", 6000), ("KEEP", 1500)):
            p = mock.patch.object(native_context, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(native_context.Context.seam, "__defaults__", (1500,))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(native_context.Context.trim, "__defaults__", (6000,))
        p.start()
        self.addCleanup(p.stop)
        (self.tmp / "a.txt").write_text(("字" * 60 + "\n") * 45, "utf-8")

    def fill(self, n=3):
        for i in range(n):
            self.turn(f"第 {i} 件事，不许动 {i} 号文件", tools(call("read_file", f"c{i}", path="a.txt")), says(f"第 {i} 件办好了"))

    def test_what_it_thinks_over_it_is_not_told(self):
        def sums(say, stop):
            api.heard(say, "thought")("他们说过的……")
            return says("一、用户要……")
        self.fill()
        self.events.clear()
        self.turn("下一件", tools(call("read_file", "c9", path="a.txt")), sums, says("好了"))
        self.assertEqual((self.payloads[-2]["messages"][-1]["content"], self.of("thought")), (en.SUM_UP, []))

    def test_the_older_part_becomes_a_summary(self):
        self.fill()
        self.turn("下一件", tools(call("read_file", "c9", path="a.txt")), says("一、用户要……路径 D:\\x\\y.xlsx"), says("好了"))
        ask, after = self.payloads[-2], self.payloads[-1]
        self.assertEqual((ask["messages"][-1]["content"], bool(ask["tools"])), (en.SUM_UP, True))  # the tools stay: the cache begins with them
        first = after["messages"][1]
        self.assertTrue(first["content"].startswith(en.SUMMED))
        self.assertIn("D:\\x\\y.xlsx", first["content"])
        self.assertIn("第 0 件事，不许动 0 号文件", first["content"])
        self.assertLess(self.s.context.size(), 6000)
        self.assertEqual(self.s._turn.text, "好了")  # the summary is not said aloud
        step = [t for t in self.store.turns[-1]["tools"] if t["name"] == en.SUM_TOOL]
        self.assertEqual((len(step), step[0]["ok"]), (1, True))
        self.assertEqual(sum(self.of("usage")[-1]["tokens"].values()), 3 * sum(USAGE.values()))
        self.s.close()
        self.s = self.session()  # it stays summed up
        self.assertEqual(self.s.messages[0], first)

    def test_without_a_summary_it_goes_on_too(self):
        self.fill()
        self.turn("下一件", tools(call("read_file", "c9", path="a.txt")), api.ApiError(400, "no"), says("好了"))
        self.assertEqual(self.s._turn.text, "好了")
        self.assertLess(self.s.context.size(), 6000)
        self.assertFalse([t for t in self.store.turns[-1]["tools"] if t["name"] == en.SUM_TOOL][0]["ok"])

    def test_taking_back_what_the_summary_tells_of(self):
        self.fill()
        self.turn("下一件", tools(call("read_file", "c9", path="a.txt")), says("摘要"), says("好了"))
        self.s.rewind_to(None, {"turn": self.store.turns[1]["id"]})
        self.assertEqual([m["content"].split("\n")[-1] for m in self.s.messages if m["role"] == "user"], ["第 0 件事，不许动 0 号文件"])
        self.assertNotIn("摘要", json.dumps(self.s.messages, ensure_ascii=False))

    def test_a_vendor_that_says_it_is_too_long(self):
        self.fill(1)
        n = self.s.context.size()
        self.turn("再来", api.ApiError(400, "maximum context length exceeded"), says("好"))
        self.assertEqual(self.of("done")[-1]["status"], "ok")
        self.assertLess(self.s.context.size(), n)


class PictureTests(Case):
    def picture(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "a.png")
        self.turn("看图", tools(call("read_file", path="a.png")), says("红的"))
        return self.payloads[1]["messages"][3:]

    def test_deepseek_flash_gets_it_in_the_result(self):
        (m,) = self.picture()
        self.assertEqual((m["role"], [p["type"] for p in m["content"]]), ("tool", ["text", "image_url"]))

    def test_a_model_without_eyes_is_told_so(self):
        self.s.restart("deepseek-v4-pro")
        (m,) = self.picture()
        self.assertIn("看不了图", m["content"])
        self.assertFalse(self.result()["ok"])  # not "here is the picture": it would go on to describe it

    def test_not_more_of_them_than_a_question_can_carry(self):
        from PIL import Image
        for i in range(14):
            Image.new("RGB", (8, 8), "red").save(self.tmp / f"{i}.png")
        self.turn("看", *[tools(call("read_file", f"c{i}", path=f"{i}.png")) for i in range(14)], says("看完了"))
        n = [json.dumps(p).count("data:image") for p in self.payloads]
        self.assertEqual((max(n), n[-1]), (native_context.PICTURES, native_context.LATEST_PICTURES + 1))

    def test_kimi_gets_it_from_the_user(self):
        self.s.restart(provider="kimi")
        tool, user = self.picture()
        self.assertEqual((tool["role"], user["role"], user["content"][1]["type"]), ("tool", "user", "image_url"))


class ServerToolTests(Case):
    class Fake:
        name = "voiceclaude"

        def __init__(self):
            self.calls = []

        def list_tools(self):
            return [{"name": "record", "description": "记一条", "inputSchema": {"type": "object", "properties": {}}}, {"name": "web_search"}]

        def call_tool(self, name, args, stop=None):
            self.calls.append((name, args))
            return {"content": [{"type": "text", "text": "记好了"}]}

        def close(self):
            pass

    def test_voice_claudes_own_tools_are_offered_and_called(self):
        fake = self.s.clients["voiceclaude"] = self.Fake()
        self.turn("记一条", tools(call("mcp__voiceclaude__record", what="x")), says("好"))
        names = [t["function"]["name"] for t in self.payloads[0]["tools"]]
        self.assertIn("mcp__voiceclaude__record", names)
        self.assertEqual(names.count("web_search"), 1)  # the built-in one; not twice
        self.assertNotIn("mcp__voiceclaude__web_search", names)
        self.assertEqual(fake.calls, [("record", {"what": "x"})])
        self.assertEqual(self.result()["output"], "记好了")

    def test_a_search_is_of_its_conversation_and_ends_with_its_turn(self):
        got, job = {}, en.native_tools.Job("1")
        with mock.patch("voiceclaude.web_search.search", lambda query, **k: got.update(k) or {"ok": True, "message": "有"}), \
                mock.patch("voiceclaude.web_search.fetch_url", lambda url, **k: got.update(fetch=k["stop"]) or {"ok": True, "message": "有"}):
            self.s.toolbox.run(job, "web_search", {"query": "天气"})
            self.s.toolbox.run(job, "web_fetch", {"url": "https://a.example/"})
        self.assertEqual((got["who"], got["stop"], got["fetch"]), (self.s.store.line_id, job.stop, job.stop))


if __name__ == "__main__":
    unittest.main()
