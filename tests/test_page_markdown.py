"""The page's Markdown (workbench_ui/app.js), run in Node with a stand-in for the elements: a model may write any
characters in any number, and none of them may stop the page. Skipped where there is no Node."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
SCRIPT = (Path(__file__).resolve().parent.parent / "voiceclaude" / "workbench_ui" / "app.js").read_text("utf-8")
STAND_IN = """
const el = (tag, props, ...kids) => { const e = { tag: tag.split('.')[0], kids: [], style: {}, append(...k) { this.kids.push(...k.flat(9)); } }; e.append(...kids); return e; };
const copyText = () => {};
const words = (n) => (typeof n === 'string' ? n : !n ? '' : n.tag === 'br' ? '\\n' : (n.kids || []).map(words).join(''));
const shape = (n) => (typeof n === 'string' ? n : !n ? '' : n.tag + '(' + (n.kids || []).map(shape).join('') + ')');
"""


@unittest.skipUnless(NODE, "no Node here")
class MarkdownTests(unittest.TestCase):
    def run_js(self, code: str, timeout: float = 60):
        start = SCRIPT.index("const MD = {")
        md = SCRIPT[start:SCRIPT.index("\n};\n", start) + 4]
        r = subprocess.run([NODE, "-"], input=STAND_IN + md + code, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout)

    def shapes(self, *texts: str) -> list[str]:
        return self.run_js(f"console.log(JSON.stringify({json.dumps(texts)}.map((t) => MD.nodes(t).map(shape).join(''))));")

    def test_switching_drafts_and_a_delayed_send_failure(self):
        js = SCRIPT[SCRIPT.index("const REPLY_LIMIT"):SCRIPT.index("function drawReply(")]
        js += SCRIPT[SCRIPT.index("const drafts = new Map()"):SCRIPT.index("function drawSend()")]
        result = self.run_js("""
let hadText = true, anew = false, blank = null, reply = null;
function hideReplyButton(){} function drawReply(ref){ reply = ref || null; }
const S = {active: 'A', attachments: [1], asks: [{id: 'q'}], answering: 'q'};
const box = {value: '甲', selectionStart: 1, selectionEnd: 1, setSelectionRange(){}, focus(){}};
function leaveQuick(){} function drawSend(){} function fitBox(){} function drawFiles(){}
""" + js + """
switchDraft('B');
const empty = [box.value, S.attachments.length, S.answering, anew];
box.value = '乙';
switchDraft('A');
const first = [box.value, S.answering, anew];
restoreDraft('B', '发送失败');
const current = box.value;
switchDraft('B');
console.log(JSON.stringify([empty, first, current, box.value]));
""")
        self.assertEqual(result, [["", 0, "", True], ["甲", "q", False], "甲", "发送失败\n乙"])

    def test_what_it_makes_of_things(self):
        want = {
            "# 标题": "h1(标题)", "## 标题 ##  ": "h2(标题)", "## 学 C# 和 F#": "h2(学 C# 和 F#)", "# C# #": "h1(C#)", "## ##": "h2()", "### a # b": "h3(a # b)", "####### x": "p(####### x)", "#标签": "p(#标签)",
            "一\n二": "p(一br()二)", "- a\n- b": "ul(li(a)li(b))", "3. x\n4. y": "ol(li(x)li(y))", "> 引\n> 用": "blockquote(p(引br()用))",
            "**粗** 和 `code` 和 *斜*": "p(strong(粗) 和 code(code) 和 em(斜))", "---": "hr()", "2 * 3 * 4": "p(2 * 3 * 4)",
            "| a | b |\n|---|:-:|\n| 1 | 2 |": "div(table(thead(tr(th(a)th(b)))tbody(tr(td(1)td(2)))))",
            "a | b\n还有": "p(a | bbr()还有)", "a | b\n---": "p(a | b)hr()", "- a\n---\nb": "ul(li(a))hr()p(b)",
            "``a`b`` `c": "p(code(a`b) `c)", "~~~ js\nx\n~~~": "div(div(span(js)button(复制))pre(code(x)))", "~~删~~": "p(del(删))", "[官网](https://a.b/c)": "p(a(官网))", "看 https://a.b/c。": "p(看 a(https://a.b/c)。)",
            "![电泳图](C:/a/gel.png)": "p(span(img()span(电泳图)))", "![](<C:/My Folder/a b.webp>)": "p(span(img()))",
            "[看图](file:///C:/a/fig.jpg)": "p(button(看图))", "![外链](https://a.b/x.png)": "p(a(外链))",
        }
        self.assertEqual(dict(zip(want, self.shapes(*want))), want)

    def test_any_characters_in_any_number(self):
        """Each of them many times over, alone and as a line's beginning, middle and end. What takes a time that grows with
        the square of the length takes seconds here, everything else a few milliseconds."""
        units = ["#", " ", "\t", "*", "**", "_", "__", "`", "```", "~", "~~", ">", "> ", "|", "| ", "-", "- ", ":-", "1. ", "[", "](", "[a](", "(", ")", "!", "\\", "https://", ".",
                 "**a ", "*a ", "_a ", "`a ", "~~a ", "<", "a", "字", "| - ", "|:-", "+ ", "\n", "\n> ", "\n- ", "\n  - ", "\n#", "# a", "\u3000"]
        code = """
const units = %s, slow = [];
let n = 0;
for (const u of units) for (const [a, z] of [['', ''], ['# a', 'b'], ['a', 'b'], ['a | b\\n', 'x'], ['- ', 'x'], ['**', '** x'], ['> ', '`']]) {
  const text = a + u.repeat(Math.ceil(60000 / u.length)) + z, t = performance.now();
  try { MD.nodes(text); } catch (e) { slow.push([a + u + z, String(e).slice(0, 80)]); }
  const ms = performance.now() - t;
  if (ms > 1000) slow.push([a + u + z, Math.round(ms)]);
  n++;
}
console.log(JSON.stringify([n, slow]));""" % json.dumps(units)
        n, slow = self.run_js(code)
        self.assertEqual((n, slow), (len(units) * 7, []))

    def test_nothing_is_lost_however_deep(self):
        self.assertEqual(self.run_js("console.log(JSON.stringify(MD.nodes('> '.repeat(5000) + '底').map(words).join('').endsWith('底')));"), True)

    def test_every_event_it_handles_is_sent(self):
        """The names on both sides of the event stream (workbench.py publishes, the page listens)."""
        root = Path(__file__).resolve().parent.parent / "voiceclaude"
        sent = set(re.findall(r'bus\.publish\("(\w+)"', "".join((root / f"{n}.py").read_text("utf-8") for n in ("workbench", "workbench_server", "settings_ops"))))
        on = SCRIPT[SCRIPT.index("const ON = {"):]
        listens = set(re.findall(r"^  (\w+)\(d\)", on[:on.index("\n};\n")], re.M))
        listens |= set(re.findall(r"^    case '(\w+)':", SCRIPT[SCRIPT.index("function onEvent"):], re.M))
        from voiceclaude import workbench
        self.assertEqual(sorted((sent | workbench.LINE_EVENTS) - listens), [])
        self.assertEqual(sorted(listens - sent - workbench.LINE_EVENTS), [])


@unittest.skipUnless(NODE, "no Node here")
class StepTests(unittest.TestCase):
    """What the line of a tool says at its end."""

    def test_how_long_it_took_and_what_you_answered(self):
        start = SCRIPT.index("function took(ms)")
        code = SCRIPT[start:SCRIPT.index("const inputText", start)]
        times = [0, 999, 1000, 12345, 59400, 59600, 119600, 3599400, 3600000, 3 * 3600000 + 59.6 * 60000]
        told = ["用户选了：「照片做底：好看，要你挑一张」。", "用户选了：「本周做完的」、「风险」。用户说：「风险放最后」", "用户说：「给张三，10:30 前。\n要正式一点」",
                "用户选了：「先改名。再删」。", "用户没有回答这个问题。按你自己的判断做下去，说一句你是怎么定的；不要再问同一件事。", ""]
        r = subprocess.run([NODE, "-"], input=f"{code}\nconsole.log(JSON.stringify([{json.dumps(times)}.map(took), {json.dumps(told)}.map(answerOf)]));",
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        got_times, got_told = json.loads(r.stdout)
        self.assertEqual(got_times, ["", "", "1.0 秒", "12.3 秒", "59.4 秒", "1 分 0 秒", "2 分 0 秒", "59 分 59 秒", "1 小时 0 分", "4 小时 0 分"])
        self.assertEqual(got_told, ["照片做底", "本周做完的、风险、风险放最后", "给张三，10:30 前。\n要正式一点", "先改名。再删", "没有回答", "没有回答"])


if __name__ == "__main__":
    unittest.main()
