"""native_calls.py: calls that are almost right are read, the rest is explained, going round in circles is noticed."""
from __future__ import annotations

import json
import unittest

from voiceclaude import native_calls as nc, native_tools

SCHEMAS = {t["function"]["name"]: t["function"]["parameters"] for t in native_tools.schemas()}
WRITE = {"properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}


class ArgumentTests(unittest.TestCase):
    def read(self, raw, schema=None):
        args, wrong = nc.arguments(raw, schema)
        self.assertEqual(wrong, "", raw)
        return args

    def test_what_is_right_stays_as_it_is(self):
        for args in ({}, {"path": "C:\\新建\\a.txt", "content": "一\n二\t\"三\" \\n"}, {"n": 1, "x": [1, {"a": None}], "y": True}):
            self.assertEqual(self.read(json.dumps(args, ensure_ascii=False)), args)
        self.assertEqual(self.read(""), {})

    def test_small_slips_are_read(self):
        a = {"path": "a.txt", "content": "x"}
        for raw in ('```json\n{"path": "a.txt", "content": "x"}\n```', '{"path": "a.txt", "content": "x",}', '{"path": "a.txt", "content": "x"}}',
                    json.dumps(json.dumps(a)), json.dumps({"arguments": a}), json.dumps({"input": json.dumps(a)}), '{"file_path": "a.txt", "text": "x"}'):
            self.assertEqual(self.read(raw, WRITE), a, raw)
        self.assertEqual(self.read('{"path": "a.txt", "content": "一\n二"}')["content"], "一\n二")  # a real line break in a string

    def test_a_path_with_single_backslashes(self):
        self.assertEqual(self.read(r'{"path": "C:\Users\demo\新建\notes.txt"}')["path"], r"C:\Users\demo\新建\notes.txt")
        self.assertEqual(self.read(r'{"path": "D:\temp\report"}')["path"], r"D:\temp\report")

    def test_values_in_the_type_the_tool_wants(self):
        schema = {"properties": {"n": {"type": "integer"}, "all": {"type": "boolean"}, "text": {"type": "string"}, "rows": {"type": "array"}}}
        self.assertEqual(self.read('{"n": "12", "all": "True", "text": 5, "rows": "[1, 2]"}', schema), {"n": 12, "all": True, "text": "5", "rows": [1, 2]})
        self.assertEqual(self.read('{"n": 3.0, "text": {"a": 1}}', schema), {"n": 3, "text": '{"a": 1}'})
        self.assertEqual(self.read('{"n": "many"}', schema), {"n": "many"})  # not a number: the tool will say so

    def test_a_null_is_nothing(self):
        schema = {"properties": {"path": {"type": "string"}, "new_text": {"type": "string"}, "charts": {}}, "required": ["path"]}
        self.assertEqual(self.read('{"path": "a", "new_text": null, "charts": null, "x": null}', schema), {"path": "a", "charts": None, "x": None})  # not the word "null", nor an empty text

    def test_what_cannot_be_read_is_explained(self):
        for raw, word in (('{"path": "a.txt", "content": "写到一', "不是完整的 JSON"), ("{oops", "不是完整的 JSON"), ("[1, 2]", "参数要写成"),
                          ('{"path": "a"} 然后 {"path": "b"}', "多出来一段"), ('{"path": "a.txt"}', "少了 content"), ('{"content": null, "path": "a"}', "少了 content")):
            args, wrong = nc.arguments(raw, WRITE)
            self.assertIsNone(args, raw)
            self.assertIn(word, wrong)
            self.assertIn("没有执行", wrong)

    def test_what_would_do_more_when_it_is_dropped(self):
        """exclude="*合同*" for skip: without it the contracts would be deleted too."""
        schema = {"properties": {n: {"type": "string"} for n in ("path", "files", "skip", "dates")}, "required": ["path"]}
        read = lambda **args: nc.arguments(json.dumps(args), schema, strict=True)  # noqa: E731
        self.assertEqual(read(folder="下载", pattern="*.tmp", exclude="*合同*", date="2026"), ({"path": "下载", "files": "*.tmp", "skip": "*合同*", "dates": "2026"}, ""))
        for args in ({"files": "*", "pattern": "*.tmp"}, {"files": "*", "min_size": 5}, {"files": "*", "keep": "a", "exclude": "b"}, {"files": "*", "skip": "a", "keep": "b"}):
            got, wrong = read(path=".", **args)
            self.assertEqual((got, wrong.endswith(" 这一项，没有执行。能写的有 path、files、skip、dates"), wrong[:3]), (None, True, "没有 "), args)
        self.assertEqual(nc.arguments('{"path": ".", "why": "x"}', schema)[0], {"path": ".", "why": "x"})  # else it does no harm

    def test_nothing_is_cut_or_guessed_in_the_middle_of_a_file(self):
        """A write that was cut off must never be run with half of its text."""
        whole = json.dumps({"path": "a.txt", "content": "第一行\n" * 200}, ensure_ascii=False)
        for k in range(1, len(whole), 37):
            self.assertIsNone(nc.arguments(whole[:k], WRITE)[0], k)


class NameTests(unittest.TestCase):
    NAMES = [*SCHEMAS, "mcp__voiceclaude__record", "mcp__desktop__click"]

    def test_the_tool_that_is_meant(self):
        for name, meant in (("read_file", "read_file"), ("Read_File", "read_file"), ("bash", "run_shell"), ("functions.run_shell", "run_shell"),
                            ("record", "mcp__voiceclaude__record"), ("mcp__voice_claude__record", "mcp__voiceclaude__record"),
                            ("str_replace", "edit_file"), ("make_coffee", "make_coffee")):
            self.assertEqual(nc.tool_name(name, self.NAMES), meant)

    def test_two_that_could_be_meant_are_not_guessed(self):
        self.assertEqual(nc.tool_name("click", ["mcp__a__click", "mcp__b__click"]), "click")

    def test_a_tool_that_is_not_there(self):
        self.assertIn("read_file", nc.no_such_tool("read_fil", self.NAMES))
        self.assertEqual(nc.no_such_tool("make_coffee", self.NAMES), "没有叫 make_coffee 的工具。")


class WrittenTests(unittest.TestCase):
    CALL = ('<｜DSML｜tool_calls>\n<｜DSML｜invoke name="write_file">\n<｜DSML｜parameter name="path" string="true">a.txt</｜DSML｜parameter>\n'
            '<｜DSML｜parameter name="content" string="true">x < 1 && "y"</｜DSML｜parameter>\n<｜DSML｜parameter name="n" string="false">3</｜DSML｜parameter>\n'
            '</｜DSML｜invoke>\n</｜DSML｜tool_calls>')

    def test_a_call_as_text(self):
        words, calls, wrong = nc.written_out("好的。\n" + self.CALL, ["write_file"])
        self.assertEqual((words, wrong, len(calls)), ("好的。", False, 1))
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "a.txt", "content": 'x < 1 && "y"', "n": 3})
        self.assertEqual(nc.written_out("没有调用", ["write_file"]), ("没有调用", [], False))
        self.assertEqual(nc.written_out(self.CALL, ["read_file"])[1:], ([], True))  # no such tool: nothing is run
        self.assertEqual(nc.written_out(self.CALL[:80], ["write_file"])[1:], ([], True))

    def test_the_user_does_not_see_it(self):
        for size in (1, 3, 7, 500):
            out = []
            v = nc.Visible(out.append)
            text = "看 a < b 和 <｜x｜>。" + self.CALL
            for i in range(0, len(text), size):
                v(text[i:i + size])
            v.end()
            self.assertEqual("".join(out), "看 a < b 和 <｜x｜>。", size)
        out = []
        v = nc.Visible(out.append)
        v("到此为止<｜")
        v.end()
        self.assertEqual("".join(out), "到此为止<｜")


class JoinTests(unittest.TestCase):
    def test_what_is_said_again_is_left_out(self):
        for said, more, new in (("数到 10 11 1", "10 11 12 13 14", "2 13 14"), ("今天天气", "很好。", "很好。"), ("今天天气很好", "今天天气很好，出去走走。", "，出去走走。"),
                                ("电池容量建议500", "0mAh 以上", "0mAh 以上"), ("which cools it down into", "a mist", " a mist"), ("air and con", "air and condenses", "denses"),
                                ("```python\nx = 1\ny =", "```python\ny = 2\n```", " 2\n```"), ("写完一段。\n", "写完一段。\n第二段", "第二段"),
                                ("表格如下：\n| a | b |\n", "| a | b |\n| 1 | 2 |", "| 1 | 2 |"), ("第一段。", "第二段。", "第二段。"),
                                ("一天", "天都这样", "天都这样"), ("标题\n", "\n正文", "\n正文")):
            for size in (1, 4, 100):
                out = []
                j = nc.Joined(said, out.append)
                for i in range(0, len(more), size):
                    j(more[i:i + size])
                j.end()
                self.assertEqual("".join(out), new, (said, size))


class RepeatTests(unittest.TestCase):
    def test_the_same_failure_again(self):
        r = nc.Repeats()
        told = [r.heed("run_shell", {"command": "x"}, False, f"错 {i}", True) for i in range(6)]
        self.assertEqual([bool(t) for t, _ in told], [False, False, True, True, True, True])
        self.assertEqual([stop for _, stop in told], [False] * 5 + [True])

    def test_turn_about_is_noticed_too(self):
        r = nc.Repeats()
        for _ in range(5):
            r.heed("read_file", {"path": "a"}, True, "甲", True)
            r.heed("read_file", {"path": "b"}, True, "乙", True)
        self.assertTrue(r.heed("read_file", {"path": "a"}, True, "甲", True)[1])

    def test_what_changes_is_no_repeat(self):
        r = nc.Repeats()
        self.assertFalse(any(r.heed("read_file", {"path": "log"}, True, f"第 {i} 行", True)[0] for i in range(20)))
        self.assertFalse(any(r.heed("press", {"key": "PageDown"}, True, "好了", False)[0] for _ in range(20)))  # each one does something

    def test_one_failure_after_the_other(self):
        r = nc.Repeats()
        told = [r.heed("read_file", {"path": str(i)}, False, "没有", True) for i in range(16)]
        self.assertEqual([i for i, (t, _) in enumerate(told, 1) if t], [8, 16])
        self.assertEqual([i for i, (_, stop) in enumerate(told, 1) if stop], [16])
        r.heed("read_file", {"path": "ok"}, True, "有了", True)
        self.assertEqual(r.heed("read_file", {"path": "17"}, False, "没有", True), ("", False))


if __name__ == "__main__":
    unittest.main()
