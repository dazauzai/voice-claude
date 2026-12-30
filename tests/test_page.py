"""The page's conversation (workbench_ui/app.js), run in Node with a stand-in for the browser (page_stand_in.js): what it draws
from the service's events, from a history that comes in the middle of them, and from the finished one. Skipped where there is no Node."""
from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests import test_conversations as tcv, test_switchboard as tsb
from tests.test_plan import only_fixture
from voiceclaude import engine_native as en, native_api as api, workbench
from voiceclaude.switchboard import IDLE, MANAGER

NODE = shutil.which("node")
SEED, MANY = 19, 150
HERE = Path(__file__).resolve().parent
PAGE = (HERE / "page_stand_in.js").read_text("utf-8") + (HERE.parent / "voiceclaude" / "workbench_ui" / "app.js").read_text("utf-8")
HELPERS = r"""
const LINE = 'l1', out = {};
S.active = S.shown = LINE;
S.ready = S.loaded = true;
const at = (secs) => { clock.ms = secs * 1000; clock.every.forEach((f) => f()); }; // so long after the beginning
const come = (kind, d = {}) => { ON[kind]({ line: LINE, turn: 't1', ...d }); S.turns.forEach((t) => t.dirty && t.flush()); };
const step = (s) => s.querySelector('.step-name').textContent + (S.turns.flatMap((t) => [...t.steps.values()]).find((x) => x.el === s).rec.thought ? '*' : '');
const seen = (some) => some.filter((e) => !e.hidden);
const kind = (e) => (e.matches('.steps') ? '[' + e.querySelectorAll('.step').map(step).join(' ') + ']' : e.matches('.thought') ? `{${seen(e.querySelector('.thought-head').children).map((x) => x.textContent).join('')}}`
  : e.matches('.wait') ? `<${e.textContent}>` : e.textContent);
/** The turn in one line: words, [steps] (* = with a thought in it), {a thought's line}, <what stands at its end while it works>. */
const look = (t = S.turns[S.turns.length - 1]) => seen([...t.body.children, ...t.tail.children]).map(kind).join(' ');
const texts = (t = S.turns[S.turns.length - 1]) => [...t.parts.filter((p) => p.thought).map((p) => p.thought.text), ...[...t.steps.values()].filter((s) => s.rec.thought).map((s) => s.rec.thought.text)].map((s) => s.trim());
const rest = (ms = 0) => new Promise((f) => setTimeout(f, ms));
const think = (text, from = 0, id = 0, secs = 1) => come('thought', { id, text, from, secs, done: false });
const names = (sel) => sel.children.map((o) => o.textContent + (o.selected ? '*' : ''));
"""


def run(code: str, data=None, timeout: float = 60):
    """What the code left in `out`."""
    r = subprocess.run([NODE, "-"], input=PAGE + HELPERS + f"const DATA = {json.dumps(data)};\n(async () => {{\n{code}\n}})().then(() => {{ console.log('\\n' + JSON.stringify(out)); process.exit(0); }}, "
                       "(e) => { console.error(e); process.exit(1); });", capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if r.returncode:
        raise AssertionError(r.stderr[-3000:])
    return json.loads(r.stdout.strip().splitlines()[-1])


@unittest.skipUnless(NODE, "no Node here")
class ThoughtTests(unittest.TestCase):
    BEGIN = "at(0); come('turn_start', { parts: ['看看'] });\n"

    def test_while_it_thinks(self):
        r = run(self.BEGIN + """
            out.begins = look();
            at(5); out.silent = look();
            come('thought', { id: 0, text: '先看目录。里面有', from: 0, secs: 5, done: false }); out.first = look();
            at(6); out.said = look();
            come('thought', { id: 0, text: '表格。再看', from: 8, secs: 6, done: false }); at(7); out.next = look();
            const line = S.turns[0].body.children[0]; line.children[0].click();
            come('thought', { id: 0, text: '图片', from: 13, secs: 7, done: false });
            out.open = [look(), line.children[1].hidden, line.children[1].textContent, S.turns[0].body.children[0] === line];
            at(75); out.long = look(); line.children[0].click(); out.shut = look();""")
        self.assertEqual(r, {"begins": "<思考中…>", "silent": "<思考中… 5 秒>", "first": "{思考中… 5 秒先看目录。}", "said": "{思考中… 6 秒先看目录。}", "next": "{思考中… 7 秒里面有表格。}",
                             "open": ["{思考中… 7 秒}", False, "先看目录。里面有表格。再看图片", True], "long": "{思考中… 1 分 15 秒}", "shut": "{思考中… 1 分 15 秒里面有表格。}"})

    def test_an_opened_one_goes_along(self):
        r = run(self.BEGIN + """
            think('一'); const t = S.turns[0].thinking, b = t.box; t.toggle();
            Object.assign(b, { scrollHeight: 500, clientHeight: 100, scrollTop: 390 }); think('二', 1); out.along = b.scrollTop;
            b.scrollTop = 100; think('三', 2); out.where_you_read = b.scrollTop;""")
        self.assertEqual(r, {"along": 500, "where_you_read": 100})

    def test_nothing_is_taken_away_from_under_you(self):
        r = run(self.BEGIN + """
            const on = () => (document.activeElement === document.body ? 'nothing' : document.activeElement.className);
            const step = (id) => come('tool', { id, name: 'list_dir', input: {} }), over = (id) => come('tool_result', { id, name: 'list_dir', input: {}, output: '空的', ok: true });
            think('一'); const first = S.turns[0].thinking; first.head.focus();
            come('writing', { tool: 'write_file', chars: 4000, seconds: 4, done: false }); out.hidden = look();
            think('还有', 1); out.back = [look(), on()];
            step('c0'); out.step = [look(), on()]; over('c0'); // its line went into the step
            think('二', 0, 1); S.turns[0].thinking.head.focus(); come('text', { text: '好', at: 0 }); out.words = [look(), on()];
            think('三', 0, 2); const read = S.turns[0].thinking; read.toggle(); read.head.focus(); step('c1'); out.open = [look(), on(), read.el.isConnected];""")
        self.assertEqual(r, {"hidden": "<正在写：写文件，4000 字>", "back": ["{思考中…}", "thought-head"], "step": ["[看文件夹*]", "step-head"], "words": ["[看文件夹*] {想了 1 秒} 好", "thought-head"],
                             "open": ["[看文件夹*] {想了 1 秒} 好 {想了 1 秒} [看文件夹]", "thought-head", True]})

    def test_words_that_do_not_go_on(self):
        r = run(self.BEGIN + """
            come('text', { text: '好的。', at: 0 }); at(2); out.goes_on = look(); at(3); out.silent = look(); at(64); out.long = look();
            come('text', { text: '一共', at: 3 }); out.again = look(); at(68); come('tool', { id: 'c0', name: 'list_dir', input: {} }); at(90); out.works = look();
            come('done', { status: 'ok' }); at(200); out.over = look();""")
        self.assertEqual(r, {"goes_on": "好的。", "silent": "好的。 <思考中… 3 秒>", "long": "好的。 <思考中… 1 分 4 秒>", "again": "好的。一共", "works": "好的。一共 [看文件夹]", "over": "好的。一共 [看文件夹]"})

    def test_its_marks_are_no_words(self):
        r = run(self.BEGIN + """
            let from = 0;
            out.said = DATA.map((line, i) => {
              const text = '\\n' + line + '\\n想';
              come('thought', { id: 0, text, from, secs: 4 + i, done: false }); from += text.length; at(4 + i);
              return S.turns[0].thinking.last.textContent;
            });""", ["## 分析", "- **二月**亏 200", "> - 先 a-b", "| 搬家（一次性） | 600 | 不是每月都有。 |", "|---|:-:|", "-5 度", "if (a || b)", "**", "2. 再读", "```js", "600 + 200 = 800"])
        self.assertEqual(r["said"], ["分析", "二月亏 200", "先 a-b", "搬家（一次性） · 600 · 不是每月都有。", "想", "-5 度", "if (a || b)", "想", "再读", "想", "想"])

    def test_where_a_sentence_ends(self):
        some = {"他说「好。」然后走了。再": "然后走了。", "（先看目录。）再": "（先看目录。）", "真的吗？！我看看……再": "真的吗？！", "是这样吗?那就看。再": "那就看。", "Look here. Then go. Now": "Then go.",
                "它是 3.13 版。再": "它是 3.13 版。", "\"done!\" 他说完了；再": "\"done!\" 他说完了；", "只有一句": ""}
        r = run(self.BEGIN + "out.last = DATA.map((text, i) => { S.turns[0].thinking = null; think(text, 0, i); at(9); return S.turns[0].thinking.last.textContent; });", list(some))
        self.assertEqual(dict(zip(some, r["last"])), some)

    def test_a_window_that_comes_in_the_middle(self):
        r = run("""
            const now = { id: 't1', user: '看看', status: 'running', assistant: '', thinking: { id: 0, text: '先看目录。里面有', secs: 5, at: 0, after: 0 } };
            clock.ms = 9000; showHistory({ line: LINE, seq: 4, turns: [now] }); out.at_once = look();
            const pass = (seq, text, from) => onEvent('thought', { line: LINE, turn: 't1', seq, id: 0, text, from, secs: 6, done: false });
            pass(5, '表格。', 8); pass(6, '再看', 11); // and the history that was on its way knows only the first
            showHistory({ line: LINE, seq: 5, turns: [{ ...now, thinking: { ...now.thinking, text: '先看目录。里面有表格。' } }] }); out.goes_on = [S.turns[0].thinking.text, look()];""")
        self.assertEqual(r, {"at_once": "{思考中… 5 秒先看目录。}", "goes_on": ["先看目录。里面有表格。再看", "{思考中… 5 秒先看目录。}"]})

    def test_what_comes_of_it(self):
        r = run(self.BEGIN + """
            const think = (id, secs, text = '想' + id) => come('thought', { id, text, from: 0, secs, done: true });
            think(0, 3); come('tool', { id: 'c0', name: 'list_dir', input: { path: '.' } }); out.kept = look();
            come('tool_result', { id: 'c0', name: 'list_dir', input: { path: '.' }, output: '空的', ok: true });
            think(1, 14); come('tool', { id: 'c1', name: 'read_file', input: { path: 'a.txt' } }); out.long = look();
            come('tool_result', { id: 'c1', name: 'read_file', input: { path: 'a.txt' }, output: 'x', ok: true });
            think(2, 1); come('text', { text: '好了', at: 0 }); out.words = look();
            think(3, 2); S.turns[0].thinking.toggle(); come('tool', { id: 'c2', name: 'read_file', input: { path: 'b.txt' } }); out.read = look();
            come('tool_result', { id: 'c2', name: 'read_file', input: { path: 'b.txt' }, output: 'x', ok: true });
            think(4, 2); come('done', { status: 'interrupted' }); out.stopped = look();
            const s = [...S.turns[0].steps.values()][0]; s.toggle(); out.inside = s.body.textContent;""")
        self.assertEqual(r, {"kept": "[看文件夹*]", "long": "[看文件夹*] {想了 14 秒} [读文件]", "words": "[看文件夹*] {想了 14 秒} [读文件] {想了 1 秒} 好了",
                             "read": "[看文件夹*] {想了 14 秒} [读文件] {想了 1 秒} 好了 {想了 2 秒} [读文件]",
                             "stopped": "[看文件夹*] {想了 14 秒} [读文件] {想了 1 秒} 好了 {想了 2 秒} [读文件] {想了 2 秒} 停了",
                             "inside": "想法 · 3 秒想0参数path: .结果空的"})

    def test_a_long_call_being_written(self):
        write = "come('writing', { tool: 'write_file', chars: 4000, seconds: 4, done: false });"
        r = run(self.BEGIN + "come('thought', { id: 0, text: '写吧', from: 0, secs: 2, done: true });" + write + """
            out.short = look();
            come('thought', { id: 1, text: '重新想', from: 0, secs: 12, done: false }); out.again = look();""" + write + " out.long = look();")
        self.assertEqual(r, {"short": "<正在写：写文件，4000 字>", "again": "{想了 2 秒} {思考中…}", "long": "{想了 2 秒} {想了 12 秒} <正在写：写文件，4000 字>"})

    def test_twice_or_with_a_gap(self):
        r = run(self.BEGIN + """
            const piece = (text, from, id = 0) => come('thought', { id, text, from, secs: 1, done: false });
            piece('一二', 0); piece('二三', 1); piece('一', 0); out.twice = S.turns[0].thinking.text;
            await rest(100); out.asked = asked.filter((a) => a[0] === 'history').length;
            answers.history = { ok: true, line: LINE, turns: [{ id: 't1', user: '看看', status: 'running', assistant: '', thinking: { id: 0, text: '一二三四五', secs: 3, at: 0, after: 0 } }] };
            piece('五六', 4); await rest(120); piece('六', 5); out.gap = S.turns[0].thinking.text;
            come('tool', { id: 'c0', name: 'list_dir', input: {} }); piece('五', 4); out.late = look();
            showHistory({ line: LINE, turns: [{ id: 't1', user: '看看', status: 'running', assistant: '', thinking: { secs: 1 }, thoughts: [{ id: 0, text: '很长的一段', secs: 3, at: 0, after: 0 }] }] });
            const n = asked.length; piece('', 9000); await rest(120); out.kept = [asked.length - n, look()];""")
        self.assertEqual(r, {"twice": "一二三", "asked": 0, "gap": "一二三四五六", "late": "[看文件夹*]", "kept": [0, "{思考中…}"]})

    def test_buttons_stay_while_it_thinks(self):
        r = run(self.BEGIN + """
            come('thought', { id: 0, text: '一', from: 0, secs: 1, done: false });
            const b = S.turns[0].saidActs.children[0];
            come('thought', { id: 0, text: '二', from: 1, secs: 2, done: false });
            out.same = !!b && S.turns[0].saidActs.children[0] === b;""")
        self.assertEqual(r, {"same": True})

    def test_how_deep_is_picked(self):
        r = run("""
            const c = { line: LINE, title: 'x', effort: 'low', efforts: [['off', '不思考'], ['low', '浅'], ['max', '最深']] }, sel = $('depth');
            S.chats = [c]; drawTop(); out.some = [names(sel), sel.hidden];
            sel.focus(); const were = sel.children; c.effort = 'off'; drawTop(); out.open = were.every((o, i) => o === sel.children[i]); // it may be open: left alone
            sel.blur(); out.left = names(sel); c.effort = 'low';
            const pick = async (level) => { sel.focus(); sel.value = level; await sel.dispatch('change'); return document.activeElement === sel; };
            answers.depth = () => { drawTop(); out.meanwhile = names(sel); return { ok: true, message: '思考改成「最深」。' }; }; // (a list of the chats comes with the old one)
            out.kept = await pick('max'); out.picked = [names(sel), asked.filter((a) => a[0] === 'depth'), $('toast').textContent];
            answers.depth = { ok: false, message: '那条线不在了' }; await pick('low'); out.not = [names(sel), $('toast').textContent];
            c.effort = ''; drawTop(); out.unknown = names(sel);
            c.efforts = []; drawTop(); out.none = sel.hidden;""")
        self.assertEqual(r, {"some": [["不思考", "思考：浅*", "思考：最深"], False], "open": True, "left": ["不思考*", "思考：浅", "思考：最深"], "kept": False, "meanwhile": ["不思考", "思考：浅", "思考：最深*"],
                             "picked": [["不思考", "思考：浅", "思考：最深*"], [["depth", {"line": "l1", "level": "max"}]], "思考改成「最深」。"],
                             "not": [["不思考", "思考：浅", "思考：最深*"], "那条线不在了"], "unknown": ["思考深浅*", "不思考", "思考：浅", "思考：最深"], "none": True})

    def test_a_model_is_picked(self):
        r = run("""
            const c = { line: LINE, title: 'x', provider: 'deepseek', model: 'flash' }, sel = $('model'), shown = () => sel.querySelectorAll('option').filter((o) => o.selected).map((o) => o.value);
            S.providers = { providers: [{ id: 'deepseek', name: 'DeepSeek', ok: true, model: 'flash', model_ids: { flash: 'flash', pro: 'pro' } }, { id: 'kimi', name: 'Kimi', ok: true, model: 'k3', model_ids: { k3: 'k3' } }] };
            S.chats = [c]; drawTop(); out.before = shown();
            const meanwhile = () => { drawTop(); const here = shown(); S.active = 'other'; drawTop(); out.elsewhere = shown(); S.active = LINE; return here; };
            const pick = async (v, r) => { answers['providers/switch'] = () => { out[v] = meanwhile(); return r; }; sel.focus(); sel.value = v; await sel.dispatch('change'); return shown(); };
            out.no = await pick('kimi|k3', { ok: false, message: '连不上' });
            out.yes = await pick('deepseek|pro', (c.model = 'flash', { ok: true })); c.model = 'pro'; drawTop(); out.told = shown();""")
        self.assertEqual(r, {"before": ["deepseek|flash"], "kimi|k3": ["kimi|k3"], "no": ["deepseek|flash"], "deepseek|pro": ["deepseek|pro"], "yes": ["deepseek|flash"], "told": ["deepseek|pro"], "elsewhere": [""]})


class Same:
    """However a turn is seen (as it happens, by a window that comes in the middle, afterwards), it looks the same. A play is
    {turn, events: [(secs, kind, data)], cut: how many of them had come, when: at what second, middle: the history then, level: it
    knew all that the events had told, end: the history afterwards, back: how many of the events come once more}."""

    def window(self):
        ctrl = workbench.WorkbenchController.__new__(workbench.WorkbenchController)
        ctrl.bus, ctrl.lock, ctrl.outbox, ctrl.client = mock.Mock(seq=0), mock.MagicMock(), {}, self.sb
        ctrl._draft_parts, ctrl.attachments, ctrl.turn_line = {}, [], self.sb.active_id
        return ctrl

    def history(self, line) -> dict:
        """With its last turn only."""
        h = json.loads(json.dumps(self.window().history(line.id)))
        return {**h, "line": "l1", "turns": h["turns"][-1:]}

    def alike(self, one: str, other: str, level: bool, p: dict) -> None:
        """Two looks at a turn that goes on. level: they know the same words of its thought. The seconds may differ by one: the service tells tenths."""
        if ("<思考中" in one) != ("<思考中" in other):  # behind words it is said after three seconds: only one of them has got there
            one, other = (re.sub(r"(?<=[^\]}]) <思考中… 3 秒>$", "", s) for s in (one, other))
        secs, rest = [], []
        level = level and "思考中… " in one and "思考中… " in other  # (nor is a sentence shown in the first seconds)
        for s in (one, other):
            m = re.search(r"思考中…(?: (?:(\d+) 分)? ?(?:(\d+) 秒)?)?" + ("" if level else "[^{}<>]*(?=[}>]$)"), s)
            secs.append(int(m[1] or 0) * 60 + int(m[2] or (0 if m[1] else 2)) if m else 0)  # (nothing is said of the first two)
            rest.append(s[:m.start()] + s[m.end():] if m else s)
        self.assertEqual(rest[0], rest[1], p)
        self.assertLessEqual(abs(secs[0] - secs[1]), 1, (one, other, p))

    def compare(self, plays: list[dict]) -> str:
        """All that was to be seen of them."""
        seen = run("""
            const go = (p, some) => { for (const [secs, kind, d] of some) { at(secs); come(kind, d); } };
            let gaps = 0;
            reloadHistory = () => { gaps++; };
            out.all = DATA.map((p) => {
              gaps = 0;
              const begin = () => { showHistory({ line: LINE, turns: [] }); at(0); come('turn_start', { turn: p.turn, parts: ['x'] }); };
              begin(); go(p, p.events.slice(0, p.cut)); at(p.when); const live = look(); go(p, p.events.slice(p.cut)); const all = [look(), texts()];
              clock.ms = p.when * 1000; showHistory(p.middle); const middle = look();
              go(p, p.events.slice(Math.max(0, p.cut - p.back)).map(([s, k, d]) => [Math.max(s, p.when), k, d])); const on = [look(), texts()]; // some that it had already
              showHistory(p.end); const end = [look(), texts()];
              return { live, middle, all, on, end, gaps };
            });""", plays)["all"]
        letters = lambda s: [re.sub(r"\]\[|[^\w\[\]{}*]", "", re.sub(r"(DeepSeek 服务器忙|连不上 DeepSeek)，正在重试。|没有答完|代码|复制|py| |\*\*", "", s[0])), s[1]]
        for p, s in zip(plays, seen):
            self.alike(s["middle"], s["live"], p["level"], p)
            self.assertEqual((s["on"], s["gaps"]), (s["all"], 0), p)
            how = letters if "正在重试" in s["all"][0] else list  # (that is not kept; it stood between two steps, or in one line with what came next)
            self.assertEqual(how(s["end"]), how(s["all"]), p)
        return [s["live"] + s["all"][0] for s in seen]


@unittest.skipUnless(NODE, "no Node here")
class DeliveryTests(unittest.TestCase):
    """交付单, under the answer."""
    NOTE = """
    const file = (name, more = {}) => ({ path: 'D:\\\\' + name, name, says: '新建', there: true, code: false, list: false, call: '', ...more }), rows = (text, call = '') => ({ text, call });
    const shows = (t = S.turns[S.turns.length - 1]) => { const at = (e) => (e.hidden ? [] : e.matches('.slip-row, .slip-more, h5') ? [e.childNodes.map((c) => c.textContent).filter(Boolean).join(' ')] : e.children.flatMap(at)); return at(t.slip); };
    const name = (text, t = S.turns[S.turns.length - 1]) => t.slip.querySelectorAll('button').find((b) => b.textContent.includes(text));
    """

    def test_what_it_shows(self):
        r = run(self.NOTE + """
            const files = [...'一二三四五六七八'].map((n) => file(n + '.md')).concat(file('a.py', { code: true }), file('b.py', { code: true }), file('移动 3 个文件', { says: '', list: true, call: 'c2' }));
            const turn = (id, note, more = {}) => ({ id, user: '做', assistant: '好了。', status: 'ok', note, ...more });
            showHistory({ line: LINE, turns: [turn('t0', { files: files.slice(0, 2), undone: [], check: [], more: 0 }, { old: true }),
              turn('t1', { files, undone: [rows('命令没跑成：make', 'c1')], check: [rows('一.md 里还有 “待补充”')], more: 3 }, { tools: [{ id: 'c1', name: 'run_shell', input: { command: 'make' }, output: '退出码 2', ok: false }] }), turn('t2')] });
            const [t0, t1, t2] = S.turns;
            out.old = shows(t0); out.none = [shows(t2), t2.slip.className]; out.some = shows(t1);
            await name('还有 3 个', t1).click(); await name('代码和脚本', t1).click(); out.all = shows(t1).length; out.more = shows(t1).slice(7, 12);
            await name('打开', t1).click(); const last = t1.slip.querySelectorAll('button').filter((b) => b.textContent === '文件夹'); await last[last.length - 1].click();
            out.asked = asked.filter((a) => a[0] === 'delivered').map((a) => a[1]);
            await name('命令没跑成', t1).click(); out.step = [t1.steps.get('c1').el.classList.contains('open'), document.activeElement === t1.steps.get('c1').head];
            ON.delivery({ line: LINE, turn: 't1', note: {} }); out.gone = shows(t1); ON.delivery({ line: LINE, turn: 't2', note: { files: files.slice(8, 9), undone: [], check: [], more: 0 } }); out.came = shows(t2);""")
        self.assertEqual(r["old"], ["交付单", "一.md 新建", "二.md 新建"])  # put away: nothing to press
        self.assertEqual((r["none"], r["gone"]), ([[], ""], []))
        head = ["交付单", *(f"{n}.md 新建 打开 文件夹" for n in "一二三四五六")]
        self.assertEqual(r["some"], [*head, "还有 3 个", "代码和脚本 2 个", "另外 3 个没有列出", "没做成 命令没跑成：make", "要核对 一.md 里还有 “待补充”"])
        self.assertEqual((r["all"], r["more"]), (len(r["some"]) + 5, ["还有 3 个", "七.md 新建 打开 文件夹", "八.md 新建 打开 文件夹", "移动 3 个文件 文件夹", "代码和脚本 2 个"]))
        self.assertEqual(r["asked"], [{"line": "l1", "turn": "t1", "n": 0, "folder": False}, {"line": "l1", "turn": "t1", "n": 9, "folder": True}])
        self.assertEqual((r["step"], r["came"]), ([True, True], ["交付单", "a.py 新建 文件夹"]))

    def test_it_comes_after_the_end(self):
        """Of a work of several turns under the last of them; its lines lead to the steps of the others."""
        r = run(self.NOTE + """
            at(0); come('turn_start', { parts: ['做'] }); come('tool', { id: 'c1', name: 'run_shell', input: { command: 'make' } });
            come('tool_result', { id: 'c1', name: 'run_shell', input: { command: 'make' }, output: '退出码 2', ok: false }); come('text', { text: '还差一点。', at: 0 }); come('done', { status: 'ok' });
            come('turn_start', { turn: 't2', parts: ['接着做'] }); come('text', { turn: 't2', text: '好了。', at: 0 }); come('done', { turn: 't2', status: 'ok' });
            out.before = shows(); come('delivery', { turn: 't2', note: { files: [], undone: [rows('命令没跑成：make', 'c1')], check: [], more: 0 } }); out.after = shows();
            await name('命令没跑成').click(); out.step = S.turns[0].steps.get('c1').el.classList.contains('open');
            come('delivery', { turn: 'gone', note: { files: [], undone: [], check: [rows('x')], more: 0 } }); out.still = shows();""")
        self.assertEqual(r, {"before": [], "after": ["交付单", "没做成 命令没跑成：make"], "step": True, "still": ["交付单", "没做成 命令没跑成：make"]})


@unittest.skipUnless(NODE, "no Node here")
class WordTests(unittest.TestCase):
    """认错的词: 改错字 under what you have said, the notes about words, and their page in the settings."""
    PRESS = """Date.now = () => clock.ms;
    const button = (name, within, n = 0) => within.querySelectorAll('button').filter((b) => (b.textContent || b.attrs['aria-label'] || b.title) === name)[n];
    const press = (name, within, n) => { clock.ms += 1000; return button(name, within, n).click(); }, of = (...paths) => asked.filter((a) => paths.includes(a[0]));
    const word = (heard, means, kept, before = []) => onEvent('word', { heard, means, kept, before, message: heard === means ? `以后「${heard}」不改` : `以后「${heard}」都写成「${means}」` });
    const notes = () => $('toast').children.map((n) => n.children.map((e) => e.textContent).filter(Boolean).join(' | '));
    """

    def test_a_sentence_you_spoke_is_put_right(self):
        r = run(self.PRESS + """
            showHistory({ line: LINE, turns: [['找裴听兰', 'ok', false], ['找裴听兰', 'ok', true], ['找裴听兰', 'failed', true]].map(([user, status, heard], i) => ({ id: 't' + i, user, status, heard, assistant: '好' })) });
            out.acts = S.turns.map((t) => t.saidActs.children.map((b) => b.textContent).includes('改错字'));
            const t = S.turns[1], panel = $('dialogPanel'), over = press('改错字', t.saidActs), field = panel.querySelector('textarea');
            out.box = [field.value, document.activeElement === field];
            field.value = ' '; answers['words/fix'] = { ok: false, message: '写上那句话' }; await press('保存', panel);
            out.refused = [panel.contains(field), $('toast').textContent, t.said];
            field.value = '找裴听澜'; answers['words/fix'] = { ok: true, message: '', text: '找裴听澜' }; await press('保存', panel); await over;
            out.right = [t.said, t.el.querySelector('.bubble').textContent, of('words/fix').pop()[1]];""")
        self.assertEqual(r, {"acts": [False, True, False], "box": ["找裴听兰", True], "refused": [True, "写上那句话", "找裴听兰"],
                             "right": ["找裴听澜", "找裴听澜", {"line": "l1", "turn": "t1", "text": "找裴听澜"}]})

    SELECT = r"""
        const historyA = {line:LINE,turns:[{id:'t1',user:'上一个问题',assistant:'前半句 **重点**\n\n下半句',status:'ok'}]};
        showHistory(historyA);
        window.innerWidth = 600; replyButton.offsetWidth=82; replyButton.offsetHeight=32;
        const md = feed.querySelector('.md'), bubble = feed.querySelector('.bubble');
        const pick = (from, to, text) => {
          const range = {startContainer:from, endContainer:to, startOffset:0, endOffset:text.length};
          const selection = {anchorNode:from, focusNode:to, rangeCount:1, isCollapsed:false, getRangeAt:()=>range,
            toString:()=>text, removeAllRanges(){this.isCollapsed=true;}};
          window.getSelection=()=>selection;
          offerReply({clientX:599, clientY:7});
          return !replyButton.hidden;
        };
    """

    def test_selection_reply_is_explicit_and_quotes_only_rendered_selection(self):
        r = run(self.PRESS + self.SELECT + r"""
            box.value = '这里的意思？'; S.answering = 'approval'; anew = false;
            const text = '重点\n\n下半句 <img> $&';
            out.offered = pick(md.querySelector('strong'), md.lastChild, text);
            out.position = [replyButton.style.left,replyButton.style.top];
            await replyButton.click();
            out.draft = [replyPreview.querySelector('.reply-excerpt').textContent,box.value,document.activeElement===box,of('send').length];
            await send();
            const payload=of('send')[0][1];
            out.sent = [payload.text,payload.answering,payload.anew,replyPreview.hidden];
            showHistory({line:LINE,turns:[{id:'t2',user:payload.text,assistant:'好',status:'ok'}]});
            out.history = [feed.querySelector('.reply-sent').textContent,feed.querySelectorAll('img').length];
        """)
        self.assertTrue(r["offered"])
        self.assertEqual(r["position"], ["512px", "25px"])
        self.assertEqual(r["draft"], ["重点\n\n下半句 <img> $&", "这里的意思？", True, 0])
        self.assertEqual(r["sent"], ["引用助手的回答\n> 重点\n> \n> 下半句 <img> $&\n\n这里的意思？", "", True, True])
        self.assertEqual(r["history"], ["引用助手的回答重点\n\n下半句 <img> $&", 0])

    def test_selection_reply_follows_empty_draft_and_cancel_preserves_words(self):
        r = run(self.PRESS + self.SELECT + """
            pick(bubble,bubble,'上一个问题'); await replyButton.click();
            await send(); out.empty=of('send').length;
            showHistory({line:'l2',turns:[]}); out.other=[replyPreview.hidden,box.value];
            box.value='乙'; showHistory(historyA); out.back=[reply.from,reply.text,box.value];
            box.value='甲'; await replyPreview.querySelector('button').click();
            out.cancel=[replyPreview.hidden,box.value];
            await send(); out.sent=of('send')[0][1].text;
            showHistory({line:'l2',turns:[]}); out.second=box.value;
        """)
        self.assertEqual(r, {"empty": 0, "other": [True, ""], "back": ["我的消息", "上一个问题", ""],
                             "cancel": [True, "甲"], "sent": "甲", "second": "乙"})

    def test_failed_quote_returns_to_its_original_chat(self):
        r = run(self.PRESS + self.SELECT + """
            pick(md,md,'重点'); await replyButton.click(); box.value='展开说说';
            let finish; answers.send=()=>new Promise((resolve)=>{finish=resolve});
            const pending=send(); await rest();
            showHistory({line:'l2',turns:[]}); box.value='另一条';
            finish({ok:false}); await pending;
            out.other=[box.value,replyPreview.hidden];
            showHistory(historyA); out.restored=[reply.text,box.value];
            answers.send={ok:true}; await send(); out.again=of('send')[1][1].text;
        """)
        self.assertEqual(r, {"other": ["另一条", True], "restored": ["重点", "展开说说"],
                             "again": "引用助手的回答\n> 重点\n\n展开说说"})

    def test_quote_rejects_controls_cross_messages_stale_and_oversize_selection(self):
        r = run(self.PRESS + self.SELECT + """
            out.invalid=[pick(bubble,md,'跨消息'),pick(box,box,'草稿'),pick(md,replyButton,'按钮')];
            pick(md,md,'x'.repeat(9000)); await replyButton.click(); out.big=reply;
            pick(md,md,'重点'); showHistory({line:'l2',turns:[]}); await replyButton.click();
            out.stale=[replyButton.hidden,reply];
        """)
        self.assertEqual(r, {"invalid": [False, False, False], "big": None, "stale": [True, None]})

    def test_reading_position_is_per_chat_and_follows_the_same_turn(self):
        r = run("""
            const a = {line:LINE, turns:[{id:'t1',user:'第一页',assistant:'正文',status:'ok'}]};
            const b = {line:'l2', turns:[]};
            showHistory(a);
            wrap.clientHeight = 200; wrap.scrollHeight = 2100; wrap.scrollTop = 430;
            const rect = Element.prototype.getBoundingClientRect;
            let y = 400;
            Element.prototype.getBoundingClientRect = function () {
              const top = y - wrap.scrollTop;
              return this.dataset.turn ? {top, bottom:top+180} : rect.call(this);
            };
            showHistory(b); wrap.scrollTop = 750; y = 550;
            showHistory(a); out.first = wrap.scrollTop;
            showHistory(b); out.second = wrap.scrollTop;
            wrap.scrollTop = 1900; showHistory(a); wrap.scrollHeight = 2500;
            showHistory(b); out.end = stuck;
            for (let i=0;i<250;i++) { S.shown = 'saved'+i; savePlace(); }
            out.size = bookmarks.size;
        """)
        self.assertEqual(r, {"first": 580, "second": 750, "end": True, "size": 200})

    def test_find_literal_across_chunks_and_cancel_in_a_large_page(self):
        r = run("""
            window.NodeFilter = {SHOW_TEXT:4}; window.CSS = {highlights:new Map()};
            window.Highlight = class {};
            const str = 'x'.repeat(8191) + '[A]' + 'x'.repeat(10) + '[a]' + 'x'.repeat(2000000);
            let count = 0, longest = 0;
            const node = {length:str.length, parent:feed, parentElement:{closest:()=>null, getClientRects:()=>[1]},
              substringData(i,k){count++; longest=Math.max(longest,k);return str.slice(i,i+k)}};
            document.createTreeWalker = root => ({currentNode:root, nextNode(){
              if (this.currentNode===root) return this.currentNode=node; return null; },
              lastChild(){this.currentNode=node}, previousNode(){return null}});
            document.createRange = () => ({setStart(){},setEnd(){},getBoundingClientRect:()=>({top:10})});
            $('settings').hidden = true; findText.select = () => {}; openFind();
            findText.value = '[a]'; findPage(); out.first=match.start;
            findPage(); out.second=match.start; findPage(true); out.back=match.start;
            out.one = CSS.highlights.size;
            findText.value='absent'; count=0; findPage();
            out.busy = [findState.textContent, count, longest];
            showHistory({line:'l2',turns:[]}); await rest(20);
            out.closed = [findRoot,match,CSS.highlights.size,count];
        """)
        self.assertEqual(r, {"first": 8191, "second": 8204, "back": 8191, "one": 1,
                             "busy": ["查找中", 80, 8197], "closed": [None, None, 0, 80]})

    def test_settings_tab_position_survives_switch_and_close(self):
        r = run("""
            answers.settings = {ok:true, words:[]};
            await openSettings('words'); $('pageBody').scrollTop = 103;
            await openSettings('access'); out.access = $('pageBody').scrollTop;
            $('pageBody').scrollTop = 227;
            await openSettings('words'); out.words = $('pageBody').scrollTop;
            closeSettings(); await openSettings('access'); out.back = $('pageBody').scrollTop;
        """)
        self.assertEqual(r, {"access": 0, "words": 103, "back": 227})

    def test_subscription_has_its_own_login_without_key_input(self):
        r = run("""
            S.providers = {providers:[{name:'Gemini 订阅',id:'antigravity',login_state:'not_logged_in'}]};
            const row = DRAW.access()[0]; out.login = row.textContent.includes('用 Google 登录');
            out.keys = row.querySelectorAll('input').length;
        """)
        self.assertEqual(r, {"login": True, "keys": 0})

    def test_draft_follows_history_and_background_returns(self):
        r = run("""
            showHistory({line: LINE, turns: []});
            box.value = '甲';
            showHistory({line: 'l2', turns: []});
            out.empty = box.value;
            box.value = '乙';
            onEvent('draft', {line: LINE, text: '退回'});
            out.second = box.value;
            showHistory({line: LINE, turns: []});
            out.first = box.value;
            showHistory({line: 'l2', turns: []});
            out.back = box.value;
        """)
        self.assertEqual(r, {"empty": "", "second": "乙", "first": "退回\n甲", "back": "乙"})

    def test_open_chat_highlights_immediately_and_preserves_drafts(self):
        r = run("""
            S.chats = [{line: LINE, title: '对话一', cwd: '/a', updated_at: 2}, {line: 'l2', title: '对话二', cwd: '/b', updated_at: 1}];
            showHistory({line: LINE, turns: []});
            box.value = '甲草稿';
            answers['chats/select'] = {ok: true, line: 'l2', history: {ok: true, line: 'l2', turns: []}};
            const p = openChat('l2');
            const nowTitle = () => ($('chats').querySelector('.chat.now b') || {}).textContent;
            out.optimistic = [nowTitle(), S.active];
            await p;
            out.afterL2 = [S.active, box.value, nowTitle()];
            box.value = '乙草稿';
            answers['chats/select'] = {ok: true, line: LINE, history: {ok: true, line: LINE, turns: []}};
            await openChat(LINE);
            out.backL1 = [S.active, box.value, nowTitle()];
            answers['chats/select'] = {ok: false, message: '失败'};
            await openChat('l2');
            out.failed = [S.active, box.value, nowTitle()];
        """)
        self.assertEqual(r, {
            "optimistic": ["对话二", "l1"],
            "afterL2": ["l2", "", "对话二"],
            "backL1": ["l1", "甲草稿", "对话一"],
            "failed": ["l1", "甲草稿", "对话一"],
        })

    def test_image_viewer_inline_markdown_attachments_and_lightbox(self):
        r = run(self.PRESS + """
            showHistory({ line: LINE, turns: [{
              id: 't1', user: '看这张', files: ['u.png'], images: [{ path: 'C:/a/u.png', name: 'u.png' }],
              assistant: '图一：![结果图](C:/a/plot.png)\\n\\n链接：[详情](file:///C:/a/detail.jpg)', status: 'ok',
              note: { files: [{ name: 'out.png', path: 'C:/a/out.png', says: '新建', there: true }] }
            }] });
            out.counts = [
              feed.querySelectorAll('.said-thumb').length,
              feed.querySelectorAll('.md-img img').length,
              feed.querySelectorAll('.md-img-link').length,
              feed.querySelectorAll('.slip .img-item').length,
            ];
            await feed.querySelector('.md-img img').click();
            out.opened = [!$('imgViewer').hidden, $('ivName').textContent, $('ivInfo').textContent, $('ivImg').src.includes('/api/image?path=C%3A%2Fa%2Fplot.png')];
            await $('ivNext').click();
            out.next = [$('ivName').textContent, $('ivInfo').textContent];
            await $('ivIn').click();
            await $('ivRot').click();
            out.transformed = [$('ivFit').textContent, $('ivImg').style.transform];
            await $('ivOpen').click();
            out.openReq = of('image/open').pop()[1];
            await $('ivClose').click();
            out.closed = $('imgViewer').hidden;
            S.attachments = [{ path: 'C:/a/clip.png', name: 'clip.png' }, { path: 'C:/a/doc.txt', name: 'doc.txt' }];
            drawFiles();
            out.fileThumbs = $('files').querySelectorAll('.file-thumb').length;
            await $('files').querySelector('.file-pv').click();
            out.fromFiles = [!$('imgViewer').hidden, $('ivName').textContent, $('ivPrev').hidden];
            await $('ivClose').click();
        """)
        self.assertEqual(r, {
            "counts": [1, 1, 1, 1],
            "opened": [True, "结果图", "2 / 4", True],
            "next": ["detail.jpg", "3 / 4"],
            "transformed": ["125%", "translate(0px, 0px) scale(1.25) rotate(90deg)"],
            "openReq": {"path": "file:///C:/a/detail.jpg", "line": "l1", "folder": False},
            "closed": True,
            "fileThumbs": 1,
            "fromFiles": [True, "clip.png", True],
        })

    def test_background_pill_panel_and_subagent_counts(self):
        r = run(self.PRESS + """
            showHistory({ line: LINE, turns: [] });
            onEvent('background', {
              running_chats: [
                { line: 'c-bg', title: '论文分析', state: 'working', active: false, is_sub: false, provider: 'deepseek', model: 'deepseek-flash', activity: 'read_file · draft.docx', elapsed: 15 },
              ],
              subagents: [
                { kind: 'sub_chat', id: 'c-sub1', line: 'c-sub1', title: '调研A', parent: LINE, parent_title: '主对话', state: 'working', busy: true, activity: 'web_search · TP53', provider: 'antigravity', model: 'gemini-4-neon', elapsed: 8 },
                { kind: 'native', id: 'nat-1', line: LINE, title: '代码审查员', parent: LINE, parent_title: '主对话', state: 'working', busy: true, activity: '代码审查员', provider: 'antigravity', model: 'gemini-4-neon', elapsed: 4 },
              ],
              active_subagents: 2,
              total_subagents: 2,
              jobs: [{ id: 'j1', line: LINE, line_name: '主对话', note: '跑回归测试', elapsed: 20 }],
            });
            out.pill = [!$('bgPill').hidden, $('bgPill').textContent];
            out.sidebar = [!$('jobs').hidden, $('jobs').textContent.includes('子智能体 2/2')];
            await $('bgPill').click();
            out.panelOpen = [!$('bgPanel').hidden, $('bgPanel').textContent.includes('已部署子智能体 2（活跃 2）'), $('bgPanel').textContent.includes('web_search · TP53'), $('bgPanel').textContent.includes('read_file · draft.docx')];
            await button('释放', $('bgPanel')).click();
            out.released = of('chats/stop').pop()[1];
            await button('停掉', $('bgPanel')).click();
            out.stoppedJob = of('stop_job').pop()[1];
            await $('bgPill').click();
            out.panelClosed = $('bgPanel').hidden;
        """)
        self.assertEqual(r, {
            "pill": [True, "后台 2 · 子智能体 2/2"],
            "sidebar": [True, True],
            "panelOpen": [True, True, True, True],
            "released": {"line": "c-sub1", "close": True},
            "stoppedJob": {"id": "j1"},
            "panelClosed": True,
        })

    def test_what_came_back_into_the_box(self):
        """Changed there it is a correction; typed anew after the box was empty, or sent with a button, it is not."""
        r = run(self.PRESS + """
            showHistory({ line: LINE, turns: [] });
            const type = (text) => { box.value = text; box.on.input.forEach((f) => f({})); }, sent = async (text) => { await send(text); return of('send').pop()[1].anew; };
            type('你好'); out.typed = await sent();
            onEvent('draft', { text: '找裴听兰' }); type('找裴听澜'); out.corrected = await sent();
            type('谢谢'); out.next = await sent();
            onEvent('draft', { text: '找裴听兰' }); type(''); type('找裴听澜'); out.emptied = await sent();
            onEvent('draft', { text: '找裴听兰' }); out.button = await sent('继续'); type('');
            answers['queue/drop'] = answers['unsent/take'] = { ok: true, text: '找裴听兰' };
            answers['queue/send'] = { ok: true };
            S.voice = { queue: ['找裴听兰'] }; drawVoice();
            await button('立刻发送', $('queue')).click(); out.sendNow = of('queue/send').pop()[1];
            await button('拿回来改', $('queue')).click(); out.queued = await sent();
            showHistory({ line: LINE, turns: [{ id: 't1', user: '找裴听兰', assistant: '', status: 'failed' }] }); await S.turns[0].again(); out.unsent = await sent();
            onEvent('draft', { text: '找裴听兰' });
            answers.send = { ok: false, message: '正在录音' }; out.refused = await sent(); out.there = box.value; out.again = await sent();""")
        self.assertEqual(r, {"typed": True, "corrected": False, "next": True, "emptied": True, "button": True, "sendNow": {"line": "l1", "text": "找裴听兰"}, "queued": False, "unsent": False, "refused": False, "there": "找裴听兰", "again": False})

    def test_what_was_learned_can_be_taken_back(self):
        r = run(self.PRESS + """
            word('裴听兰', '裴听澜', true); word('公式', '公示', false); word('苹果', '苹果', false);
            out.notes = notes();
            toast('已保存'); toast('已复制'); out.plain = notes().length; // the last of those without a button
            for (const b of ['不要', '都改', '不改']) await press(b, $('toast'));
            out.asked = of('words/drop', 'words/save'); out.left = notes();
            await press('关闭', $('toast')); out.closed = [notes().length, $('toast').hidden];""")
        self.assertEqual(r, {"notes": ["以后「裴听兰」都写成「裴听澜」 | 不要", "以后「公式」都写成「公示」？ | 都改", "以后「苹果」不改？ | 不改"], "plain": 4, "left": ["已复制"],
                             "closed": [0, True],
                             "asked": [["words/drop", {"heard": "裴听兰", "means": "裴听澜", "before": []}], ["words/save", {"heard": "公式", "means": "公示"}], ["words/save", {"heard": "苹果", "means": "苹果"}]]})

    def test_a_second_note_for_the_same_word(self):
        """What was there before the first of them is what comes back; and the service says what that is."""
        r = run(self.PRESS + """
            const was = [{ heard: '裴听兰', means: '裴听岚', at: 1 }], second = [{ heard: '裴听兰', means: '裴听蓝', at: 2 }];
            word('裴听兰', '裴听蓝', true, was); word('裴听兰', '裴听澜', true, second); out.one = notes();
            answers['words/drop'] = { ok: true, message: '以后「裴听兰」都写成「裴听岚」' }; await press('不要', $('toast')); await rest();
            out.back = [of('words/drop').pop()[1], notes()];
            word('裴听兰', '裴听澜', true, second); await press('不要', $('toast')); out.alone = of('words/drop').pop()[1].before;""")
        was, second = [{"heard": "裴听兰", "means": "裴听岚", "at": 1}], [{"heard": "裴听兰", "means": "裴听蓝", "at": 2}]
        self.assertEqual(r, {"one": ["以后「裴听兰」都写成「裴听澜」 | 不要"], "back": [{"heard": "裴听兰", "means": "裴听澜", "before": was}, ["以后「裴听兰」都写成「裴听岚」"]], "alone": second})

    def test_the_second_click_of_two(self):
        """A note goes, and the one above it takes its place under the mouse."""
        r = run(self.PRESS + """
            clock.ms += 5000; word('裴听兰', '裴听澜', true); clock.ms += 200; await button('不要', $('toast')).click(); out.early = asked.length; // (it was meant for what stood there)
            word('公式', '公示', false);
            await press('都改', $('toast')); clock.ms += 200; await button('不要', $('toast')).click();
            out.asked = of('words/save', 'words/drop').length; out.left = notes();
            let kept = true; button('不要', $('toast')).on.mousedown[0]({ preventDefault() { kept = false; } }); out.focus = kept; // (what you type goes on into the box)
            await press('不要', $('toast')); out.then = of('words/drop').length;
            answers.settings = { ok: true, words: ['飞叔', '派森', '裴听兰'].map((heard) => ({ heard, means: 'x' })) };
            await openSettings('words'); const first = button('删除', $('pageBody')); clock.ms += 1000; await Promise.all([first.click(), first.click()]);
            clock.ms += 200; await button('删除', $('pageBody')).click(); out.bin = of('words/drop').length - out.then;
            await press('删除', $('pageBody')); out.later = of('words/drop').length - out.then;""")
        self.assertEqual(r, {"early": 0, "asked": 1, "left": ["以后「裴听兰」都写成「裴听澜」 | 不要"], "focus": False, "then": 1, "bin": 1, "later": 2})

    def test_the_buttons_stay_while_the_answer_is_written(self):
        r = run(self.PRESS + """
            at(0); come('turn_start', { parts: ['找裴听兰'], heard: true });
            const t = S.turns[0], names = () => t.saidActs.children.map((b) => b.textContent), b = button('改错字', t.saidActs), quick = button('存成常用语', t.saidActs);
            for (let i = 0; i < 5; i++) come('text', { text: '好的。', at: 0 });
            out.same = [b.isConnected, quick.isConnected, names()];
            const over = b.click(), field = $('dialogPanel').querySelector('textarea'); field.value = '找裴听澜'; answers['words/fix'] = { ok: true, message: '', text: '找裴听澜' };
            showHistory({ line: LINE, turns: [{ id: 't1', user: '找裴听兰', status: 'running', heard: true, assistant: '好的。' }] }); // (the connection came back)
            await press('保存', $('dialogPanel')); await over;
            const now = S.turns[S.turns.length - 1]; out.new = [now !== t, now.said, now.el.querySelector('.bubble').textContent];
            come('done', { status: 'ok' }); out.done = now.saidActs.children.map((x) => x.textContent);""")
        self.assertEqual(r, {"same": [True, True, ["改错字", "存成常用语"]], "new": [True, "找裴听澜", "找裴听澜"], "done": ["改错字", "存成常用语", "撤回重说"]})

    def test_what_is_typed_on_the_settings_page_stays(self):
        r = run(self.PRESS + """
            const words = [{ heard: '飞叔', means: '飞书' }, { heard: '派森', means: 'Python' }, { heard: '裴听兰', means: '裴听澜' }], list = ['一', '二'].map((text) => ({ text }));
            answers.settings = () => ({ ok: true, words, memory: { on: true, list } });
            const body = $('pageBody'), fields = () => body.querySelectorAll('input').map((e) => e.value), type = (i, text) => { body.querySelectorAll('input')[i].value = text; };
            await openSettings('words'); type(0, '沉知微'); type(1, '沈知微'); await press('改', body); type(2, '飞数');
            words.splice(1, 1); await press('删除', body); out.words = fields();
            await press('保存', body); out.saved = fields(); // that one is done, the other is still being typed
            await press('记住', body); out.kept = fields();
            await openSettings('memory'); type(0, '三'); await press('改', body); type(1, '一一'); await press('删除', body); out.memory = fields().slice(0, 2);
            await press('取消', body); await press('删除', body); out.left = fields();
            await openSettings('memory'); out.again = fields();""")
        self.assertEqual(r, {"words": ["沉知微", "沈知微", "飞数", "飞书"], "saved": ["沉知微", "沈知微"], "kept": ["", ""], "memory": ["三", "一一"], "left": ["三"], "again": [""]})

    def test_the_words_on_their_page(self):
        r = run(self.PRESS + """
            const words = [{ heard: '飞叔', means: '飞书', at: 1766600000 }, { heard: '苹果', means: '苹果' }, { heard: 'Cloud', means: 'Claude', given: true }];
            answers.settings = () => ({ ok: true, words });
            await openSettings('words');
            const body = $('pageBody'), rows = () => body.querySelectorAll('.what').map((e) => e.textContent), fields = () => body.querySelectorAll('input').map((e) => e.value);
            out.rows = rows().map((t) => t.replace(/[0-9].*/, 'D')); out.empty = fields();
            await press('改', body); out.edit = [fields(), rows().length];
            await press('取消', body); out.back = [fields(), rows().length];
            await press('改', body); body.querySelectorAll('input')[2].value = '飞书云'; answers['words/save'] = { ok: false, message: '不行' };
            await press('保存', body); out.refused = [fields(), $('toast').textContent];
            answers['words/save'] = { ok: true, message: '记住了' }; await press('保存', body); out.saved = [fields(), of('words/save').pop()[1], $('saved').textContent];
            await press('删除', body); out.dropped = of('words/drop').pop()[1];
            const n = asked.length; await press('记住', body); out.nothing = [asked.length - n, document.activeElement === body.querySelectorAll('input')[0]];""")
        self.assertEqual(r, {"rows": ["飞叔 → 飞书D", "苹果不改", "Cloud → Claude配置文件里的"], "empty": ["", ""], "edit": [["", "", "飞叔", "飞书"], 2], "back": [["", ""], 3],
                             "refused": [["", "", "飞书云", "飞书"], "不行"], "saved": [["", ""], {"heard": "飞书云", "means": "飞书", "was": "飞叔"}, "记住了"], "dropped": {"heard": "飞叔"},
                             "nothing": [0, True]})


class SameTests(Same, only_fixture(tsb.SwitchboardTests)):
    def play(self, r: random.Random, n: int) -> dict:
        """A turn as an engine tells it, at random."""
        line = self.sb.active()
        self.clock[0] = 1000.0
        self.sb.say(line.id, f"第 {n} 句")
        turn, events = line.turn_log[-1]["turn"], []
        self.sb.emit = lambda k, d: events.append((round(self.clock[0] - 1000, 3), k, json.loads(json.dumps(d)))) if k in workbench.LINE_EVENTS else None
        steps = []
        for i in range(r.randint(1, 7)):
            if r.random() < .75:
                for _ in range(r.randint(1, 5)):
                    steps.append((r.choice((.01, .1, .4, 3, 9)), "thought", {"text": r.choice(("想", "先看看。", "\n\n", " ", "里面有什么？再", "a. b")), "done": False}))
                if r.random() < .6:
                    steps.append((.01, "thought", {"text": "", "done": True}))
            what = r.random()
            if what < .55:
                c = {"id": f"c{n}-{i}", "name": r.choice(("list_dir", "read_file", "run_shell")), "input": {"path": f"{i}.txt"}}
                steps.append((.1, "tool", c))
                if r.random() < .93:
                    steps.append((r.choice((.1, 4)), "tool_result", {**c, "output": "x", "ok": r.random() < .8, "duration_ms": 5}))
            elif what < .9:
                steps += [(.05, "text", w) for w in r.sample(("好的。", "一共", "三个文件，\n", "\n", "- 甲\n- 乙\n", "再看看"), r.randint(1, 3))]
        cut = r.randint(0, len(steps))
        for k, (dt, kind, data) in enumerate((*steps, (.1, "done", {"status": r.choice(("ok", "ok", "interrupted")), "message": ""}))):
            if k == cut:
                self.clock[0] += r.choice((0, .5, 5))
                had, when, middle, t = len(events), self.clock[0] - 1000, self.history(line), line.thinking
                level = t is None or t["told"] == len(t["text"])  # else the history knows a few words that were not passed on yet
            self.clock[0] += dt
            line.on_session(kind, data)
        for _, _, d in events:
            d["line"] = "l1"
        return {"turn": turn, "events": events, "cut": had, "when": when, "middle": middle, "level": level, "end": self.history(line), "back": r.randint(0, 6)}

    def test_the_same_from_everywhere(self):
        r = random.Random(SEED)
        self.sb.switch_to_project("Atlas")
        seen = self.compare([self.play(r, n) for n in range(MANY)])
        kinds = {k: sum(k in s for s in seen) for k in ("{想了", "*", "停了", "{思考中", "<思考中")}
        self.assertTrue(all(v > 5 for v in kinds.values()), kinds)  # and all of it was there to see


@unittest.skipUnless(NODE, "no Node here")
class OwnEngineTests(Same, only_fixture(tcv.Case)):
    """What a vendor sends, line by line, through our own engine: thoughts, words, calls, a refusal, a connection that breaks, an answer cut for its length."""
    WORDS = ("这个文件夹里", "一共有三个文件，", "两张表格。\n", "\n\n", "| 名 | 数 |\n|---|---|\n", "| 甲 | 1 |\n", "- 一\n- 二\n", "```py\nx = 1\n", "y = 2\n```\n", "**好**")
    THOUGHTS = ("先看看目录。", "里面有", "什么？", "\n\n", " ", "1. 列出\n2. 再读", "好，")

    def setUp(self):
        self.now, self.script, self.calls, self.told, self.play = [1000.0], [], 0, [], {}
        for where, name, value in ((api, "stream", self.vendor), (en, "RETRY_WAITS", (0.001,) * 3), (en._Aloud, "WRITING_AFTER", 0), (en._Aloud, "WRITING_EVERY", 0)):
            self.patch(mock.patch.object(where, name, value))
        self.factory = lambda line, resume: tcv.Scripted(line, resume) if line.kind == MANAGER else self.sb._claude_session(line, resume)
        super().setUp()
        self.line = self.sb.lines[self.sb.create_chat()["line"]]
        self.line.now = lambda: self.now[0]
        self.sb.emit = lambda k, d: self.told.append((round(self.now[0] - 1000, 3), k, {**json.loads(json.dumps(d)), "line": "l1"})) if k in workbench.LINE_EVENTS else None

    def answer(self, r: random.Random) -> list:
        """What it sends for one request, and before that what goes wrong."""
        some = lambda words, *n: [r.choice(words) for _ in range(r.choice(n))]
        think, say = some(self.THOUGHTS, 0, 1, 3, 6), some(self.WORDS, 0, 0, 1, 2)
        whole, how = {"think": think, "say": say, "calls": r.choice((1, 1, 2))}, r.random()
        return ["busy"] * r.choice((0,) * 7 + (1, 2, 3)) + ([{**whole, "cut": r.randint(0, len(think) + len(say))}] if how < .15 else [{**whole, "calls": 0, "finish": "length"}] if say and how < .22 else []) + [whole]

    def vendor(self, url, key, payload, on_delta, stop):
        step = self.script.pop(0)
        if step == "busy":
            raise api.ApiError(503, "", "busy")
        deltas = [{"reasoning_content": w} for w in step["think"]] + [{"content": w} for w in step["say"]]
        for i in range(step["calls"]):
            self.calls += 1
            args = json.dumps({"path": "." + "/" * self.r.randint(0, 40)})
            deltas += [{"tool_calls": [{"index": i, "id": f"c{self.calls}", "function": {"name": "list_dir", "arguments": ""}}]},
                       *({"tool_calls": [{"index": i, "function": {"arguments": args[j:j + 7]}}]} for j in range(0, len(args), 7))]
        line = lambda **choice: b"data: " + json.dumps({"choices": [choice]}).encode()
        lines = [line(delta=d) for d in deltas][:step.get("cut")] + ([None] if "cut" in step else [line(delta={}, finish_reason=step.get("finish") or ("tool_calls" if step["calls"] else "stop")), b"data: [DONE]"])

        def get(timeout=0):
            self.now[0] += self.r.choice((.01, .05, .3, 1.5, 4))
            writes = self.told and self.told[-1][1] == "writing"  # (that is told again in a moment, and no history knows it)
            if not self.play and not writes and self.r.random() < .15:  # a window comes
                t = self.line.thinking
                self.play = {"cut": len(self.told), "when": self.now[0] - 1000, "middle": self.history(self.line), "level": t is None or t["told"] == len(t["text"])}
            return lines.pop(0)
        return api.parse_stream(mock.Mock(get=get), on_delta, stop)

    def test_the_same_from_everywhere(self, seed=SEED, many=60):
        r, plays = random.Random(seed), []
        self.r = random.Random(seed)
        for n in range(many):
            self.script = [s for _ in range(r.randint(1, 5)) for s in self.answer(r)] + [{"think": [r.choice(self.THOUGHTS)] * r.choice((0, 2)), "say": [r.choice(self.WORDS), "完了。"], "calls": 0}]
            self.told, self.play, self.now[0] = [], {}, 1000.0
            self.assertTrue(self.sb.say(self.line.id, f"第 {n} 句")["ok"])
            self.assertTrue(tcv.until(lambda: self.told and self.told[-1][1] in ("done", "spent") and self.line.state == IDLE), self.told[-3:])
            if self.play:
                end, just_before = self.history(self.line), [t for t, *_ in self.told[:self.play["cut"]][-6:] if self.play["when"] - t < 1]
                plays.append({"turn": end["turns"][0]["id"], "events": self.told, "end": end, "back": r.randint(0, len(just_before)), **self.play})
        seen = self.compare(plays)
        kinds = {k: sum(k in s for s in seen) for k in ("{想了", "*", "{思考中", "<思考中", "正在重试")}
        self.assertTrue(len(plays) > many * .8 and all(v > 1 for v in kinds.values()), kinds)


if __name__ == "__main__":
    unittest.main()
