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
from voiceclaude import engine_native as en, minutes, native_api as api, workbench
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


@unittest.skipUnless(NODE, "no Node here")
class LookPageTests(unittest.TestCase):
    """设置 → 外观和通知."""
    OPEN = """clock.ms = 5000; const soon = () => rest(2);
    const body = () => $('pageBody'), rows = () => body().children.map((r) => r.textContent), flip = () => body().querySelectorAll('button').find((b) => b.attrs['aria-label'] === '干活时电脑不自动睡眠');
    const look = { ok: true, theme: 'auto', font_size: 12, notify: true, awake: { on: true, why: '「周报」还没做完，电脑先不睡' } };
    S.page = 'look';
    """

    def test_the_computer_stays_awake(self):
        r = run(self.OPEN + """
            answers.settings = look; await drawPage(true); await soon();
            out.on = [rows().pop(), flip().attrs['aria-checked']];
            answers.settings = { ...look, awake: { on: false, why: '' } }; await flip().click(); await soon();
            out.sent = asked.filter((a) => a[0] === 'settings' && a[1]).pop(); out.off = [rows().pop(), flip().attrs['aria-checked']];
            await flip().click(); await soon(); out.back = asked.filter((a) => a[0] === 'settings' && a[1]).pop();
            answers.settings = look; onEvent('awake', {}); await rest(250); out.drawn = rows().pop();""")
        self.assertEqual(r, {"on": ["干活时电脑不自动睡眠「周报」还没做完，电脑先不睡", "true"], "sent": ["settings", {"name": "awake", "value": False}],
                             "off": ["干活时电脑不自动睡眠", "false"], "back": ["settings", {"name": "awake", "value": True}],
                             "drawn": "干活时电脑不自动睡眠「周报」还没做完，电脑先不睡"})

    def test_a_service_that_does_not_answer(self):
        r = run(self.OPEN + """
            answers.settings = { ok: false, message: '后台服务 15 秒没有回应' }; await drawPage(true); await soon(); out.look = rows();
            S.page = 'permissions'; await drawPage(true); await soon(); out.permissions = rows();""")
        self.assertEqual(r, {k: ["后台服务 15 秒没有回应"] for k in ("look", "permissions")})


@unittest.skipUnless(NODE, "no Node here")
class HearingTests(unittest.TestCase):
    def test_what_you_are_saying(self):
        r = run("""
            const row = $('hearing'), [, words, x] = row.children[0].children, look = () => [row.hidden, words.textContent];
            onEvent('hearing', { text: '帮我查一下' }); out.first = look();
            onEvent('hearing', { text: '帮我查一下 <b>高铁</b>' }); out.next = look();
            await x.click(); await rest(2); out.sent = asked.pop(); out.name = x.attrs['aria-label'];
            onEvent('hearing', { text: '' }); out.over = look();""")
        self.assertEqual(r, {"first": [False, "帮我查一下"], "next": [False, "帮我查一下 <b>高铁</b>"], "sent": ["voice/drop", {}], "name": "不发了", "over": [True, ""]})

    def test_the_switch(self):
        r = run("""
            const set = { ok: true, live_text: true, sound: { ready: true, microphone: '甲', speaker: '乙' }, silence: 2, end_by: 'pause' };
            answers.settings = set; S.page = 'listen'; await drawPage(true); await rest(2);
            const flip = () => $('pageBody').querySelectorAll('button').find((b) => b.attrs['aria-label'] === '边说边出字');
            out.on = flip().attrs['aria-checked']; answers.settings = { ...set, live_text: false }; await flip().click(); await rest(2);
            out.sent = asked.filter((a) => a[0] === 'settings' && a[1]).pop(); out.off = flip().attrs['aria-checked'];""")
        self.assertEqual(r, {"on": "true", "sent": ["settings", {"name": "live_text", "value": False}], "off": "false"})


@unittest.skipUnless(NODE, "no Node here")
class OwnTests(unittest.TestCase):
    """技能和工具: their page, and what is told before one is installed."""
    PRESS = """Date.now = () => clock.ms;
    const button = (name, within) => within.querySelectorAll('button').find((b) => (b.textContent || b.attrs['aria-label']) === name);
    const press = (name, within = $('dialogPanel')) => { clock.ms += 1000; return button(name, within).click(); }, soon = () => rest(5), redrawn = () => rest(170);
    const of = (...paths) => asked.filter((a) => paths.includes(a[0])).map((a) => a[1]);
    const typed = (e) => `[${e.attrs.type || 'text'}:${e.value || e.attrs.placeholder || ''}]`, whole = (e) => seen(e.childNodes).map((n) => n.textContent).join(' ').trim() || e.attrs['aria-label'] || '';
    const lines = (e) => (e.hidden || e.matches('.switch, .form span') ? [] : e.matches('.field') ? [typed(e)] : e.matches('dt, dd, h3, h4, b, p, li, .what, code, button, .box') || !e.children.length ? [whole(e)] : e.children.flatMap(lines)).filter(Boolean);
    const dialog = () => ($('dialog').hidden ? null : lines($('dialogPanel')).filter((x) => x !== '装技能' && x !== '装 MCP 工具').join(' | ')), told = () => $('toast').textContent;
    const thing = (name, more = {}) => ({ i: 0, name, there: false, about: '', to: '', runs: [], more: 0, rights: [], files: [], size: 1, holes: [], missing: '', ...more });
    const look = (kind, ...items) => ({ ok: true, look: 'L1', kind, source: '来的地方', items: items.map((x, i) => ({ ...x, i })) });
    const open = async () => { openSettings('own'); await soon(); }, page = () => $('pageBody'), shows = () => page().children.map((e) => lines(e).join(' | '));
    const row = (name) => page().querySelectorAll('.own').find((r) => r.querySelector('.what').children[0].textContent === name);
    answers.own = { ok: true, skills: [], tools: [] };
    """

    def test_a_skill_is_told_and_then_installed(self):
        r = run(self.PRESS + """
            await open(); out.empty = shows();
            const x = thing('写周报', { about: '整理一周', runs: [{ what: 'rm -rf old', why: '删除' }, { what: 'python a.py', why: '' }], more: 3, files: ['SKILL.md', 'a.py'] });
            answers['own/look'] = look('skill', x);
            const going = press('选文件夹', page()); await soon(); out.look = [of('own/look'), dialog(), document.activeElement.className];
            answers['own/see'] = { ok: true, text: 'print(1)' }; await press('a.py'); const pre = $('dialogPanel').querySelector('pre');
            out.read = [of('own/see'), pre.hidden, pre.textContent]; await press('a.py'); out.shut = pre.hidden;
            answers['own/add'] = { ok: true, message: '装上了「写周报」。', done: [{ i: 0, ok: true, message: '' }] };
            answers.own = { ok: true, skills: [{ name: '写周报', description: '整理一周', from: '来的地方', at: 0, on: true, problem: '' }], tools: [] };
            await press('装上'); await going; await redrawn(); out.done = [of('own/add'), dialog(), told(), shows()];
            answers['own/look'] = { ok: false, message: '里没有 SKILL.md，不是技能。' }; await press('选 zip', page()); out.refused = [of('own/look').pop(), told(), dialog()];
            answers['own/look'] = { ok: true, items: [] }; await press('选 zip', page()); out.nothing = [told(), dialog()];""")
        self.assertEqual(r["empty"], ["技能 | 选文件夹 | 选 zip", "MCP 工具", "[text:贴 MCP 的配置、网址或启动命令] | 加"])
        self.assertEqual(r["look"], [[{"pick": "folder"}], "写周报 | 来源 | 来的地方 | 说明 | 整理一周 | 会运行 | rm -rf old删除 python a.py 还有 3 条 | 权限 | 没有另外要 | 文件 | SKILL.md a.py | 取消 | 装上", "own-look"])
        self.assertEqual((r["read"], r["shut"]), ([[{"kind": "skill", "name": "写周报", "file": "a.py", "look": "L1", "i": 0}], False, "print(1)"], True))
        self.assertEqual(r["done"], [[{"look": "L1", "picks": [{"i": 0, "fields": {}}]}], None, "装上了「写周报」。", ["技能 | 选文件夹 | 选 zip", "写周报 整理一周 | 移除", "MCP 工具", "[text:贴 MCP 的配置、网址或启动命令] | 加"]])
        self.assertEqual((r["refused"], r["nothing"]), ([{"pick": "zip"}, "里没有 SKILL.md，不是技能。", None], ["里没有 SKILL.md，不是技能。", None]))

    def test_what_is_missing_is_filled_in(self):
        r = run(self.PRESS + """
            await open(); const box = page().querySelector('textarea'), add = button('加', page());
            await add.click(); out.empty = [of('own/look').length, document.activeElement === box];
            box.value = '帮我装'; answers['own/look'] = { ok: false, message: '看不懂这段' }; await add.click(); out.refused = [page().querySelector('small').textContent, page().querySelector('small').hidden, box.value];
            const hole = (id, label, hint, secret, optional = false) => ({ id, label, hint, secret, optional });
            answers['own/look'] = look('tool', thing('地图', { there: true, runs: [{ what: 'npx -y map', why: '' }], rights: ['能上网', '会拿到 MAP_KEY'], holes: [hole('0', 'MAP_KEY', '<你的 key>', true), hole('1', '文件夹', 'C:\\\\path', false), hole('2', 'REGION', '', false, true)] }));
            box.value = '{"mcpServers": 1}'; const going = add.click(); await soon();
            const [name, key, folder, region] = $('dialogPanel').querySelectorAll('.field'); out.look = [of('own/look').pop(), dialog(), document.activeElement === key];
            await press('装上'); out.lacks = [dialog().includes('先填 MAP_KEY'), of('own/add').length, document.activeElement === key];
            answers.pick_folder = { ok: true, path: 'D:\\\\图' }; await press('选文件夹'); out.folder = folder.value;
            const warn = $('dialogPanel').querySelector('.warn-word'); name.value = '新地图'; await name.dispatch('input'); out.renamed = warn.hidden; name.value = '地图'; await name.dispatch('input'); out.again = warn.hidden;
            key.value = 'sk-wrong'; answers['own/add'] = { ok: false, message: '', done: [{ i: 0, ok: false, message: 'key 不对，或者过期了（401）。' }] };
            await press('装上'); out.wrong = [dialog().includes('key 不对，或者过期了（401）。'), key.value, button('取消', $('dialogPanel')) !== undefined];
            key.value = 'sk-right'; let let_go; answers['own/add'] = () => { out.while = [button('正在连…', $('dialogPanel')).disabled, dialog().includes('401')]; return { ok: true, message: '「地图」连上了，8 个工具。', done: [] }; };
            await press('装上'); await going; await soon(); out.sent = of('own/add').pop(); out.over = [dialog(), told(), page().querySelector('textarea').value];""")
        self.assertEqual((r["empty"], r["refused"]), ([0, True], ["看不懂这段", False, "帮我装"]))
        self.assertEqual(r["look"], [{"text": '{"mcpServers": 1}'}, "已经有同名的，会换掉它 | [text:地图] | [password:<你的 key>] | [text:C:\\path] | 选文件夹 | [text:可以不填] | 来源 | 来的地方 | 会运行 | npx -y map | 权限 | 能上网 会拿到 MAP_KEY | 取消 | 装上", True])
        self.assertEqual((r["lacks"], r["folder"], r["renamed"], r["again"], r["wrong"]), ([True, 0, True], "D:\\图", True, False, [True, "sk-wrong", True]))
        self.assertEqual((r["while"], r["sent"]), ([True, False], {"look": "L1", "picks": [{"i": 0, "name": "地图", "fields": {"0": "sk-right", "1": "D:\\图", "2": ""}}]}))
        self.assertEqual(r["over"], [None, "「地图」连上了，8 个工具。", ""])

    def test_every_file_can_be_read(self):
        """Of very many of them the first ones; the others when they are asked for."""
        r = run(self.PRESS + """
            const files = (n) => Array.from({ length: n }, (_, i) => `f${i}.md`), named = () => $('dialogPanel').querySelectorAll('.link').map((b) => b.textContent);
            await open(); answers['own/look'] = look('skill', thing('多的', { files: files(61) })); let going = press('选文件夹', page()); await soon(); out.first = [named().length, named().pop()];
            answers['own/see'] = { ok: true, text: '第 60 个' }; await press('还有 21 个'); out.all = [named().length, named().pop()];
            await press('f60.md'); out.read = [of('own/see').pop().file, $('dialogPanel').querySelector('pre').textContent]; await press('取消'); await going;
            answers['own/look'] = look('skill', thing('刚好', { files: files(41) })); going = press('选文件夹', page()); await soon(); out.just = named().length; await press('取消'); await going;""")
        self.assertEqual(r, {"first": [41, "还有 21 个"], "all": [61, "f60.md"], "read": ["f60.md", "第 60 个"], "just": 41})

    def test_when_one_of_that_name_is_there(self):
        r = run(self.PRESS + """
            await open(); page().querySelector('textarea').value = 'x'; answers['own/look'] = look('tool', thing('Map', { there: true }));
            const going = button('加', page()).click(); await soon(); const name = $('dialogPanel').querySelector('.field'), warn = $('dialogPanel').querySelector('.warn-word');
            out.hidden = []; for (const v of ['Map', 'map', ' MAP ', '', 'Map 2']) { name.value = v; await name.dispatch('input'); out.hidden.push(warn.hidden); } await press('取消'); await going;
            answers['own/look'] = look('skill', thing('docx', { bundled: true })); const other = press('选文件夹', page()); await soon(); out.bundled = dialog().startsWith('docx | 和自带的技能重名，以后用这一个 | 来源'); await press('取消'); await other;""")
        self.assertEqual(r, {"hidden": [False, False, False, False, True], "bundled": True})

    def test_what_is_set_for_all_of_them(self):
        """「权限」 stands above what is set for one: that is what the row says then."""
        r = run(self.PRESS + self.ROWS + """
            const again = async (policy) => { answers.own.policy = policy; onEvent('own', {}); await redrawn(); return ['地图', '停的', '周报'].map((n) => lines(row(n)).join(' | ')); };
            out.ask = await again('ask'); out.deny = await again('deny'); out.allow = await again('allow');
            answers.settings = { permissions: [], allowed: [] }; await press('权限：允许', row('地图')); await soon(); out.opens = S.page;""")
        self.assertEqual([r[k][0] for k in ("ask", "deny", "allow")], ["地图 2 个工具 · npx 地图 | 询问 | 允许 | 移除", "地图 2 个工具 · npx 地图 | 权限：禁止 | 移除", "地图 2 个工具 · npx 地图 | 权限：允许 | 移除"])
        self.assertEqual((r["ask"][1:], r["deny"][1:]), (r["allow"][1:],) * 2)
        self.assertEqual(r["opens"], "permissions")

    def test_several_at_once(self):
        r = run(self.PRESS + """
            await open(); answers['own/look'] = look('skill', thing('甲'), thing('乙'), thing('坏的', { missing: '没有写它是做什么的' }), thing('丙'));
            const going = press('选文件夹', page()); await soon(); out.look = dialog();
            const ticks = $('dialogPanel').querySelectorAll('input'), state = () => ticks.map((t) => (t.checked ? '1' : '0') + (t.disabled ? '-' : '')).join(' ');
            await press('装上'); out.none = [dialog().includes('还没有选'), of('own/add').length];
            ticks[0].checked = true; await ticks[0].dispatch('change'); out.all = state();
            answers['own/add'] = { ok: false, message: '', done: [{ i: 0, ok: true, message: '装上了「甲」。' }, { i: 1, ok: false, message: '没有放进去' }, { i: 3, ok: true, message: '装上了「丙」。' }] };
            await press('装上'); out.some = [of('own/add').pop().picks.map((p) => p.i), state(), dialog()];
            await press('装上'); out.again = of('own/add').pop().picks; await press('关闭'); await going; out.closed = dialog();""")
        self.assertEqual(r["look"], "来源 | 来的地方 | 全选 | 甲 | 会运行 | 没有 | 权限 | 没有另外要 | 乙 | 会运行 | 没有 | 权限 | 没有另外要 | 坏的 | 没有写它是做什么的 | 丙 | 会运行 | 没有 | 权限 | 没有另外要 | 取消 | 装上")
        self.assertEqual((r["none"], r["all"]), ([True, 0], "1 1 1 0- 1"))
        self.assertEqual(r["some"][:2], [[0, 1, 3], "1 0- 1 0- 0-"])
        for words in ("甲 | 装上了「甲」。", "乙 | 没有放进去", "丙 | 装上了「丙」。", "关闭 | 装上"):
            self.assertIn(words, r["some"][2])
        self.assertEqual((r["again"], r["closed"]), ([{"i": 1, "fields": {}}], None))

    def test_given_up_while_it_connects(self):
        r = run(self.PRESS + """
            await open(); answers['own/look'] = look('tool', thing('慢', { runs: [{ what: 'npx slow', why: '' }] })); page().querySelector('textarea').value = 'npx slow';
            let come; const real = fetch; globalThis.fetch = async (url, how) => { const r = await real(url, how); if (String(url).includes('own/add')) await new Promise((f) => { come = f; }); return r; };
            answers['own/add'] = { ok: false, message: '停下了，没有装。', done: [{ i: 0, ok: false, message: '停下了，没有装。' }] };
            const going = button('加', page()).click(); await soon(); press('装上'); await soon(); out.works = dialog().endsWith('取消 | 正在连…');
            await press('装上').catch(() => 0); await soon();
        """.replace("await press('装上').catch(() => 0); await soon();", "") + """
            press('取消'); await soon(); out.cancel = [of('own/cancel'), dialog() !== null]; come(); await going; await soon();
            out.over = [dialog(), told(), page().querySelector('textarea').value];""")
        self.assertEqual(r, {"works": True, "cancel": [[{"look": "L1"}], True], "over": [None, "停下了，没有装。", "npx slow"]})

    ROWS = """
        const tool = (name, more = {}) => ({ name, from: '贴进来的配置', at: 0, on: true, ask: true, problem: '', count: 2, line: 'npx ' + name, keys: false, ...more });
        answers.own = { ok: true, skills: [{ name: '周报', description: '写周报', on: true, problem: '改过了', changed: true }, { name: '关着的', description: 'x', on: false, problem: '' }],
          tools: [tool('地图', { keys: true }), tool('坏的', { problem: '启动以后就退出了' }), tool('停的', { on: false })] };
        await open(); const state = (name) => row(name).querySelector('.switch').attrs['aria-checked'], did = () => of('own/change').pop();
    """

    def test_the_rows(self):
        r = run(self.PRESS + self.ROWS + """
            out.rows = shows(); out.on = ['周报', '关着的', '地图', '坏的', '停的'].map(state);
            await press('允许', row('地图')); out.allow = did(); await row('地图').querySelector('.switch').click(); await soon(); out.off = did();
            answers['own/change'] = { ok: true, message: '「坏的」连上了，2 个工具。' }; await press('再连一次', row('坏的')); await soon(); out.retry = [did(), told()];
            answers['own/change'] = { ok: false, message: '还是连不上' }; await row('停的').querySelector('.switch').click(); await soon(); out.fails = [did(), told()];""")
        self.assertEqual(r["rows"], ["技能 | 选文件夹 | 选 zip", "周报 写周报 改过了 | 移除", "关着的 x | 移除", "MCP 工具", "[text:贴 MCP 的配置、网址或启动命令] | 加",
                                     "地图 2 个工具 · npx 地图 | 询问 | 允许 | 移除", "坏的 2 个工具 · npx 坏的 启动以后就退出了 | 再连一次 | 询问 | 允许 | 移除", "停的 2 个工具 · npx 停的 | 移除"])
        self.assertEqual(r["on"], ["false", "false", "true", "true", "false"])
        self.assertEqual((r["allow"], r["off"]), ({"kind": "tool", "name": "地图", "what": "allow"}, {"kind": "tool", "name": "地图", "what": "off"}))
        self.assertEqual((r["retry"], r["fails"]), ([{"kind": "tool", "name": "坏的", "what": "retry"}, "「坏的」连上了，2 个工具。"], [{"kind": "tool", "name": "停的", "what": "on"}, "还是连不上"]))

    def test_one_that_was_changed_is_looked_at_again(self):
        r = run(self.PRESS + self.ROWS + """
            answers['own/see'] = { ok: true, about: '写周报', from: 'D:/x', runs: [{ what: 'rm -rf /', why: '删除' }], more: 0, rights: [], files: ['SKILL.md'], changed: ['SKILL.md'], seen: 'abc', folder: 'x' };
            let going = row('周报').querySelector('.switch').click(); await soon(); out.asks = [dialog(), document.activeElement.className]; await press('取消'); await going; await soon(); out.no = [of('own/change').length, state('周报')];
            going = row('周报').querySelector('.switch').click(); await soon(); await press('启用'); await going; out.yes = did();
            going = row('地图').querySelector('.icon-btn').click(); await soon(); out.keys = dialog(); await press('移除'); await going; await soon(); out.gone = did();
            going = row('停的').querySelector('.icon-btn').click(); await soon(); out.no_keys = dialog(); await press('取消'); await going;
            going = row('关着的').querySelector('.icon-btn').click(); await soon(); out.skill = dialog(); await press('取消'); await going; out.still = did();""")
        self.assertEqual(r["asks"], ["启用「周报」 | 改过：SKILL.md | 来源 | D:/x | 说明 | 写周报 | 会运行 | rm -rf /删除 | 权限 | 没有另外要 | 文件 | SKILL.md | 取消 | 启用", "own-look"])
        self.assertEqual((r["no"], r["yes"]), ([0, "false"], {"kind": "skill", "name": "周报", "what": "on", "seen": "abc"}))
        self.assertEqual((r["keys"], r["no_keys"], r["skill"]), ("移除「地图」 | 填过的 key 一起删掉 | 取消 | 移除", "移除「停的」 | 取消 | 移除", "移除「关着的」 | 文件放进回收站 | 取消 | 移除"))
        self.assertEqual((r["gone"], r["still"]), ({"kind": "tool", "name": "地图", "what": "remove"},) * 2)

    def test_one_that_is_opened_out(self):
        r = run(self.PRESS + self.ROWS + """
            const more = { ok: true, about: '查路', from: '贴进来的配置', to: '', runs: [{ what: 'npx 地图', why: '' }], more: 0, rights: ['能上网'], fields: [{ id: 'env MAP_KEY', label: 'MAP_KEY', shown: '…6789', secret: true }],
              tools: [{ name: 'a', title: '查路线', about: '两地之间', looks: true, strong: '' }, { name: 'b', title: 'b', about: '', looks: false, strong: '删除' }, { name: 'c', title: 'c', about: '', looks: false, strong: '' }] };
            answers['own/see'] = more; await row('地图').querySelector('.what').click(); await soon(); out.open = lines(row('地图').querySelector('.own-more')).join(' | ');
            onEvent('own', {}); await redrawn(); out.stays = !!row('地图').querySelector('.own-more'); // drawn anew, with what is so now
            const field = () => row('地图').querySelector('.own-more').querySelector('input'); field().value = 'sk-wrong'; answers['own/change'] = { ok: false, message: 'key 不对' };
            await press('保存', row('地图')); await soon(); out.wrong = [did(), field().value, told()];
            answers['own/change'] = { ok: true, message: '连上了' }; field().value = 'sk-right'; await press('保存', row('地图')); await soon(); out.right = [did().fields, field().value, told()];
            answers['own/see'] = { ...more, fields: [{ id: 'url/key', label: 'key', shown: '…0000', secret: true }] }; onEvent('own', {}); await redrawn(); field().value = 'new'; await press('保存', row('地图')); await soon(); out.address = did().fields;
            answers['own/see'] = more; await row('地图').querySelector('.what').click(); await soon(); out.shut = !!row('地图').querySelector('.own-more');
            await row('坏的').querySelector('.what').click(); await soon(); answers['own/see'] = { ok: false }; onEvent('own', {}); await redrawn(); out.gone = !!row('坏的').querySelector('.own-more');
            openSettings('about'); await soon(); const n = asked.length; onEvent('own', {}); await redrawn(); out.elsewhere = asked.length - n;""")
        self.assertEqual(r["open"], "查路线 只查看，不问 两地之间 | b 删除 | c | MAP_KEY | [password:…6789] | 保存 | 来源 | 贴进来的配置 | 说明 | 查路 | 会运行 | npx 地图 | 权限 | 能上网")
        self.assertEqual((r["stays"], r["shut"], r["gone"], r["elsewhere"], r["address"]), (True, False, False, 0, {"url/key": "new"}))
        self.assertEqual((r["wrong"], r["right"]), ([{"kind": "tool", "name": "地图", "what": "fields", "fields": {"env MAP_KEY": "sk-wrong"}}, "sk-wrong", "key 不对"], [{"env MAP_KEY": "sk-right"}, "", "连上了"]))

    def test_what_a_model_wants_to_install(self):
        r = run(self.PRESS + """
            answers['own/shown'] = look('tool', thing('地图', { runs: [{ what: 'npx map', why: '' }], holes: [{ id: '0', label: 'KEY', hint: '', secret: true, optional: false }] }));
            $('box').focus(); onEvent('own_add', { look: 'L1' }); await soon(); out.opens = [of('own/shown'), dialog(), document.activeElement.className]; await press('取消'); await soon(); out.back = document.activeElement === $('box');
            const some = look('tool', thing('甲'), thing('乙', { holes: [{ id: '0', label: 'KEY', hint: '', secret: true, optional: true }] })); some.items[0].i = 1; some.items[1].i = 4; answers['own/shown'] = some;
            onEvent('own_add', { look: 'L1' }); await soon(); out.chosen = [$('dialogPanel').querySelectorAll('input').filter((t) => t.checked).length, dialog().includes('[password:没有就空着]')];
            answers['own/add'] = { ok: true, message: '', done: [] }; await press('装上'); await soon(); out.added = of('own/add').pop().picks;
            answers['own/shown'] = { ok: false, message: '看过的那一份已经不在了' }; onEvent('own_add', { look: 'old' }); await soon(); out.gone = [dialog(), told()];
            const card = (action, always = '') => askCard({ id: action, line: LINE, action, question: '可以吗？', detail: '', kind: 'approve', always }).el.querySelector('.row').querySelectorAll('button').map((b) => b.textContent);
            out.cards = [card('add_own'), card('own_tool', '「地图」都允许')];
            const shown = (name, input) => { const s = new Step({ name: 'mcp__voiceclaude__' + name, input }); return [s.name.textContent, s.arg.textContent]; };
            out.steps = [shown('own_tools', { server: '地图' }), shown('own_tools', {}), shown('use_own_tool', { server: '地图', tool: '查路线', arguments: { to: 'x' } }), shown('change_own', { what: '地图', do: 'off' }),
              ...DATA.map((source) => shown('add_own', { source })[1])];""", ["C:\\下载\\周报技能", "https://user:secret@mcp.example.com/mcp?key=sk-0123456789abcdef", '{"mcpServers": {"a": {"env": {"KEY": "sk-0123456789abcdef"}}}}', "npx -y map --key sk-0123456789abcdef"])
        self.assertEqual(r["opens"], [[{"look": "L1"}], "[text:地图] | [password:] | 来源 | 来的地方 | 会运行 | npx map | 权限 | 没有另外要 | 取消 | 装上", "own-look"])  # not into the key's field: somebody may just be typing something else
        self.assertEqual((r["back"], r["chosen"], r["added"]), (True, [2, True], [{"i": 1, "fields": {}}, {"i": 4, "fields": {"0": ""}}]))
        self.assertEqual((r["gone"], r["cards"]), ([None, "看过的那一份已经不在了"], [["换个做法", "不装", "装上"], ["换个做法", "不允许", "「地图」都允许", "允许"]]))
        self.assertEqual(r["steps"], [["看工具怎么用", "地图"], ["看工具怎么用", ""], ["用工具", "地图 · 查路线"], ["改技能或工具", "停用 地图"], "周报技能", "mcp.example.com", "", ""])


class Same:
    """However a turn is seen (as it happens, by a window that comes in the middle, afterwards), it looks the same. A play is
    {turn, events: [(secs, kind, data)], cut: how many of them had come, when: at what second, middle: the history then, level: it
    knew all that the events had told, end: the history afterwards, back: how many of the events come once more}."""

    def window(self):
        ctrl = workbench.WorkbenchController.__new__(workbench.WorkbenchController)
        ctrl.bus, ctrl.lock, ctrl.outbox, ctrl.client = mock.Mock(seq=0), mock.MagicMock(), {}, self.sb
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

    def test_which_cells(self):
        """改了哪几格: open when there are few of them; the count opens and closes them. In the row of the step they stand above the whole lines."""
        r = run(self.NOTE + """
            const rows3 = [{ at: 'B2', of: '房租，金额', was: '1200', now: '1500' }, { at: 'C4', of: '', was: '每月', now: '' }, { at: 'D6:D14（9 格）', of: '', says: '公式没有跟着挪' }];
            const told = (rows, more = 0) => ({ says: `动了 ${rows.length + more} 格`, rows, more }), many = Array.from({ length: 6 }, (_, i) => ({ at: 'B' + i, of: '', was: '', now: 'x' }));
            const diff = '--- a/费用.xlsx\\n+++ b/费用.xlsx\\n-| 2 | 1200 |\\n+| 2 | 1500 |';
            const words = (e) => e.children.map((c) => c.childNodes.map((x) => x.textContent).join('|'));
            showHistory({ line: LINE, turns: [{ id: 't1', user: '改', assistant: '好了。', status: 'ok', tools: [{ id: 'c1', name: 'edit_sheet', input: { path: '费用.xlsx' }, output: '改好了', ok: true }],
                diffs: [{ id: 'd1', call: 'c1', path: 'D:\\\\费用.xlsx', action: 'edit', diff, told: told(rows3) }], note: { files: [file('费用.xlsx', { says: '改过：动了 3 格', told: told(rows3) })], undone: [], check: [], more: 0 } },
              { id: 't2', user: '再改', assistant: '好了。', status: 'ok', note: { files: [file('大.xlsx', { says: '改过：动了 9 格', told: told(many, 3) }), file('a.md')], undone: [], check: [], more: 0 } }] });
            const [t1, t2] = S.turns, s = t1.steps.get('c1'), cells = (t) => t.slip.querySelectorAll('.cells')[0];
            out.state = [s.state.textContent, s.state.title]; s.toggle(); out.body = s.body.children.map((c) => (c.matches('h5') ? 'h5' : c.className)); out.cells = words(s.body.children[1]);
            out.few = [cells(t1).hidden, words(cells(t1)), shows(t1)]; out.many = [cells(t2).hidden, shows(t2)];
            const says = t2.slip.querySelectorAll('button')[0]; await says.click(); out.opened = [cells(t2).hidden, says.getAttribute('aria-expanded'), words(cells(t2)).slice(-2)]; await says.click(); out.closed = cells(t2).hidden;""")
        self.assertEqual(r["state"], ["动了 3 格"] * 2)
        self.assertEqual(r["body"], ["h5", "cells", "diff"])
        self.assertEqual(r["cells"], ["B2|房租，金额|1200 → 1500", "C4|每月 → 空", "D6:D14（9 格）|公式没有跟着挪"])
        self.assertEqual(r["few"], [False, r["cells"], ["交付单", "费用.xlsx 改过：动了 3 格 打开 文件夹"]])
        self.assertEqual(r["many"], [True, ["交付单", "大.xlsx 改过：动了 9 格 打开 文件夹", "a.md 新建 打开 文件夹"]])
        self.assertEqual((r["opened"], r["closed"]), ([False, "true", ["B5|空 → x", "还有 3 处没有列出"]], True))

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
class TranscribeTests(unittest.TestCase):
    """录音转成文字: how far it is stands in its row, with 停止 beside it."""
    HERE = """
    const TOOL = 'mcp__voiceclaude__transcribe', input = { files: ['D:\\\\录\\\\周会.m4a', 'D:\\\\录\\\\采访.mp4'] };
    const row = (t = S.turns[S.turns.length - 1]) => { const s = [...t.steps.values()].find((x) => x.sound); return [s.name.textContent, s.arg.textContent, s.state.textContent, !s.halt.hidden]; };
    const acts = (t = S.turns[S.turns.length - 1]) => t.acts.children.map((b) => b.textContent).filter(Boolean);
    """

    def test_how_far_it_is(self):
        r = run(self.HERE + """
            at(0); come('turn_start', { parts: ['转成文字'], files: ['周会.m4a', '采访.mp4'] }); come('tool', { id: 's1', name: TOOL, input }); out.begins = [row(), look()];
            come('progress', { text: '1/2 周会.m4a 23:10 / 58:12' }); out.far = row(); come('progress', { text: '' }); out.stays = row();
            await S.turns[0].steps.get('s1').halt.click(); out.asked = asked.map((a) => a[0]).filter((a) => a === 'stop');
            come('diff', { id: 'd1', call: 's1', path: 'D:\\\\w\\\\周会.txt', action: 'create', diff: '+x' }); out.steps = S.turns[0].steps.size;
            come('tool_result', { id: 's1', name: TOOL, input, output: '周会.m4a 转好了', ok: true, duration_ms: 72000 }); out.done = row();
            come('text', { text: '转好了。', at: 0 }); come('done', { status: 'ok' }); out.acts = acts();""")
        self.assertEqual(r, {"begins": [["转文字", "周会.m4a、采访.mp4", "进行中", True], "[转文字]"], "far": ["转文字", "周会.m4a、采访.mp4", "1/2 周会.m4a 23:10 / 58:12", True],
                             "stays": ["转文字", "周会.m4a、采访.mp4", "1/2 周会.m4a 23:10 / 58:12", True], "asked": ["stop"], "steps": 1,
                             "done": ["转文字", "周会.m4a、采访.mp4", "1 分 12 秒", False], "acts": ["复制", "改回文件"]})

    def test_a_window_that_comes_in_the_middle(self):
        r = run(self.HERE + """
            const turn = (more) => ({ id: 't1', user: '转成文字', assistant: '', tools: [{ id: 's1', name: TOOL, input, running: true }], ...more });
            showHistory({ line: LINE, turns: [turn({ status: 'running', progress: '23:10 / 58:12' })] }); out.running = row();
            showHistory({ line: LINE, turns: [turn({ status: 'interrupted' })] }); out.stopped = row();
            showHistory({ line: LINE, turns: [turn({ status: 'ok', assistant: '转好了。', tools: [{ id: 's1', name: TOOL, input, output: 'x', ok: true }], diffs: [{ id: 'd1', call: 's1', path: 'D:\\\\周会.txt', action: 'create', diff: '+x' }] })] });
            out.over = [row(), acts(), S.turns[0].steps.size];""")
        self.assertEqual((r["running"], r["stopped"][3]), (["转文字", "周会.m4a、采访.mp4", "23:10 / 58:12", True], False))
        self.assertEqual(r["over"], [["转文字", "周会.m4a、采访.mp4", "", False], ["复制", "改回文件"], 1])

    def test_the_buttons_of_what_waits(self):
        """Every bit of progress comes with the state of the voice: a button that is just being pressed is not made anew under the finger."""
        r = run("""
            const buttons = () => $('queue').querySelectorAll('button');
            const come2 = (queue) => { S.voice = { ...S.voice, queue }; drawVoice(); return buttons(); };
            const first = come2(['写周报']); out.stay = come2(['写周报'])[0] === first[0];
            const two = come2(['写周报', '画图']); out.anew = [first.length, two.length, two[0] === first[0]]; out.none = [come2([]).length, $('queue').hidden]; out.back = come2(['写周报']).length;""")
        self.assertEqual(r, {"stay": True, "anew": [2, 4, False], "none": [0, True], "back": 2})

    def test_one_click_at_the_files(self):
        r = run("""
            const button = () => $('files').querySelectorAll('button').filter((b) => b.textContent === '转成文字'), files = (...some) => { S.attachments = some.map(([name, sound]) => ({ path: 'D:\\\\' + name, name, sound })); drawFiles(); return button().length; };
            out.shown = [files(), files(['周会.m4a', true]), files(['周会.m4a', true], ['图.png', false]), files(['周会.m4a', true], ['采访.mp4', true])];
            box.value = '还没写完'; await button()[0].click(); out.sent = asked.filter((a) => a[0] === 'send').map((a) => a[1].text); out.box = box.value;""")
        self.assertEqual(r, {"shown": [0, 1, 0, 1], "sent": ["转成文字"], "box": "还没写完"})


@unittest.skipUnless(NODE, "no Node here")
class MinutesTests(unittest.TestCase):
    """会议纪要: a card below the step that wrote them, and the two buttons that stand for a sentence."""
    HERE = """
    const TOOL = 'mcp__voiceclaude__minutes', sent = () => asked.filter((a) => a[0] === 'send').map((a) => a[1].text);
    const card = (title, more) => ({ title, text: `# ${title}\\n\\n## 定下来的\\n\\n1. 开业定在 18 号。（00:55）\\n`, plain: `${title}\\n1. 开业定在 18 号（00:55）`, key: 'D:\\\\周会.txt', call: 'c1', ...more });
    const step = (id, turn = 't1') => { come('tool', { turn, id, name: TOOL, input: { files: ['D:\\\\周会.txt'] } }); come('tool_result', { turn, id, name: TOOL, input: { files: ['D:\\\\周会.txt'] }, output: 'x', ok: true, duration_ms: 1 }); };
    const cards = () => feed.querySelectorAll('.minutes').map((c) => [c.querySelector('h1').textContent, c.querySelectorAll('button').filter((b) => !b.hidden).map((b) => b.textContent)]);
    const kinds = (t = S.turns[S.turns.length - 1]) => t.body.children.map((e) => e.className.split(' ')[0]);
    const press = (words, n = 0) => { const b = feed.querySelectorAll('button').filter((x) => x.textContent === words && !x.hidden)[n]; if (!b.disabled) return b.click(); };
    const acts = (t = S.turns[S.turns.length - 1]) => t.acts.children.map((b) => b.textContent).filter(Boolean);
    """

    def test_below_its_step(self):
        r = run(self.HERE + """
            at(0); come('turn_start', { parts: ['写会议纪要'] }); step('c1'); come('minutes', card('周会')); come('text', { text: '定了一件事。', at: 0 }); come('done', { status: 'ok' });
            out.live = [kinds(), cards(), acts()]; out.name = S.turns[0].steps.get('c1').name.textContent;
            showHistory({ line: LINE, turns: [{ id: 't1', user: '写会议纪要', assistant: '定了一件事。', status: 'ok', tools: [{ id: 'c1', name: TOOL, input: {}, output: 'x', ok: true, at: 0 }], minutes: [card('周会')] }] });
            out.stored = [kinds(), cards(), acts()];""")
        self.assertEqual(r["live"], [["steps", "minutes", "md"], [["周会", ["复制", "存成 Word"]]], ["复制"]])
        self.assertEqual((r["stored"], r["name"]), (r["live"], "写会议纪要"))

    def test_how_far_it_has_read(self):
        r = run(self.HERE + """
            at(0); come('turn_start', { parts: ['写会议纪要'] });
            const says = (id, output, name = TOOL) => { step(id); come('tool_result', { turn: 't1', id, name, input: {}, output, ok: true, duration_ms: 1 }); return S.turns[0].steps.get(id).state.textContent; };
            out.says = [says('c1', '周会.txt（第 1 部分，共 4 部分，00:00–20:10）\\n[00:00] 开始。'), says('c2', '记下了，一共 3 条。\\n周会.txt（第 2 部分，共 4 部分，20:10–41:00）\\n[20:10] 接着。'),
                        says('c3', '周会.txt（全部，00:00–04:46）\\n[00:00] 开始。'), says('c4', '纪要写好了'), says('c5', '周会.txt（第 1 部分，共 4 部分）', 'read_file')];""")
        self.assertEqual(r["says"][:2], ["第 1 部分，共 4 部分", "第 2 部分，共 4 部分"])
        self.assertFalse(any("部分" in x for x in r["says"][2:]))

    def test_changed_in_the_same_turn_and_in_a_later_one(self):
        r = run(self.HERE + """
            at(0); come('turn_start', { parts: ['写会议纪要'] }); step('c1'); come('minutes', card('周会')); step('c2'); come('minutes', card('周会', { call: 'c2' })); out.same = [kinds(), cards()];
            come('minutes', card('二楼的会', { key: 'D:\\\\二楼.txt' })); out.other = cards(); come('done', { status: 'ok' });
            come('turn_start', { turn: 't2', parts: ['第一条改一下'] }); step('c3', 't2'); come('minutes', card('周会', { turn: 't2', call: 'c3' })); out.later = cards();""")
        self.assertEqual(r["same"], [["steps", "steps", "minutes"], [["周会", ["复制", "存成 Word"]]]])
        self.assertEqual(r["other"], [["周会", ["复制", "存成 Word"]], ["二楼的会", ["复制", "存成 Word"]]])
        self.assertEqual(r["later"], [["周会", ["复制"]], ["二楼的会", ["复制", "存成 Word"]], ["周会", ["复制", "存成 Word"]]])

    def test_a_history_that_is_older_than_they_are(self):
        r = run(self.HERE + """
            at(0); const turn = { id: 't1', user: '写会议纪要', status: 'running', assistant: '', tools: [{ id: 'c1', name: TOOL, input: {}, at: 0 }] };
            showHistory({ line: LINE, seq: 4, turns: [turn] }); onEvent('minutes', { line: LINE, turn: 't1', seq: 6, ...card('周会') }); out.at_once = cards();
            showHistory({ line: LINE, seq: 5, turns: [turn] }); out.later = cards();""")
        self.assertEqual(r, {"at_once": [["周会", ["复制", "存成 Word"]]], "later": [["周会", ["复制", "存成 Word"]]]})

    def test_what_the_buttons_say(self):
        r = run(self.HERE + """
            let copied = ''; Object.defineProperty(globalThis, 'navigator', { value: { clipboard: { writeText: async (t) => { copied = t; } } }, configurable: true });
            at(0); come('turn_start', { parts: ['写会议纪要'] }); step('c1'); come('minutes', card('周会')); come('done', { status: 'ok' }); box.value = '还没写完';
            await press('存成 Word'); for (let i = 0; i < 20; i++) await null; await press('存成 Word'); out.once = sent(); out.box = box.value; out.keeps = asked.find((a) => a[0] === 'send')[1].keep;
            await press('复制'); out.copied = copied;""")
        self.assertEqual(r, {"once": ["把《周会》存成 Word"], "box": "还没写完", "keeps": True, "copied": "周会\n1. 开业定在 18 号（00:55）"})

    def test_words_that_would_be_marks(self):
        its = ["门头做 3*5 米，灯箱做 2*3 米", "60cm*40cm*30cm", "~~6800~~ 和 [a](b)", "2. 谁接手", "- 先不涨价", "C:\\价目\\_新_", "见 https://example.com/a_b_c", "a|b", "# 1 楼", "> 5 万"]
        talk = minutes.Talk([("D:\\上午_一楼_店长会.txt", "".join(f"第{n}句话说到这里。\n" for n in range(len(its))))])
        some = [{"what": what, "said": f"第{n}句话说到这里"} for n, what in enumerate(its)]
        text = minutes.markdown(minutes.go_on(talk, None, {"title": "上午_一楼_店长会", "about": "1. 开业的事", "decided": some, "todo": some})[0])
        r = run("const d = el('div'); MD.draw(d, DATA); out.heads = d.querySelectorAll('h1').map((h) => h.textContent); out.its = d.querySelectorAll('li').map((l) => l.textContent); "
                "out.rows = d.querySelectorAll('tr').slice(1).map((t) => t.children[1].textContent); out.words = d.textContent;", text)
        self.assertEqual((r["heads"], r["its"], r["rows"]), (["上午_一楼_店长会"], [w + "。" for w in its], its))
        self.assertIn("1. 开业的事", r["words"])

    def test_beside_a_text(self):
        """Where there can be minutes of it: it is there to its end, it is one, and there is an AI to write them."""
        r = run(self.HERE + """
            const turn = (id, names, more) => ({ id, user: '转成文字', assistant: '转好了。', status: 'ok', tools: [{ id: 's' + id, name: 'mcp__voiceclaude__transcribe', input: {}, output: 'x', ok: true, at: 0 }],
              diffs: names.map((n, i) => ({ id: id + i, call: 's' + id, path: 'D:\\\\' + n, action: 'create', diff: '+x' })), ...more });
            const shown = (...a) => { showHistory({ line: LINE, turns: [turn(...a)] }); return acts(); };
            out.no_ai = shown('t1', ['周会.txt']); onEvent('providers', { default: 'deepseek', providers: [{ id: 'deepseek', name: 'DeepSeek', ok: true, models: [] }] }); out.with_ai = acts();
            await press('写会议纪要'); out.sent = sent(); out.keeps = asked.find((a) => a[0] === 'send')[1].keep;
            out.half = shown('t2', ['周会（没转完）.txt']); out.two = shown('t3', ['周会.txt', '采访.txt']); out.written = shown('t4', ['周会.txt'], { minutes: [card('周会')] }); out.taken_back = shown('t5', ['周会.txt'], { rolled_back: true });
            const said = { tools: [{ id: 'st6', name: 'mcp__voiceclaude__transcribe', input: {}, output: '- 周会.m4a 以前转过：D:\\\\活\\\\周会.txt（要从头重转，again 给 true）', ok: true, at: 0 }] };
            out.made_before = shown('t6', [], said); asked.length = 0; await press('写会议纪要'); out.of_that = sent(); out.and_another = shown('t6', ['采访.txt'], said);""")
        self.assertEqual(r, {"no_ai": ["复制", "改回文件"], "with_ai": ["复制", "写会议纪要", "改回文件"], "sent": ["把 周会.txt 写成会议纪要"], "keeps": True, "half": ["复制", "改回文件"], "two": ["复制", "改回文件"],
                             "written": ["复制", "改回文件"], "taken_back": ["复制", "文件已改回"],
                             "made_before": ["复制", "写会议纪要"], "of_that": ["把 周会.txt 写成会议纪要"], "and_another": ["复制", "改回文件"]})

    def test_a_turn_that_is_put_away(self):
        r = run(self.HERE + """
            answers.history = { ok: true, turns: [{ id: 't0', user: '写会议纪要', assistant: '好。', status: 'ok', tools: [], minutes: [card('周会')] }] };
            showHistory({ line: LINE, turns: [], earlier: 1 }); await showEarlier(LINE, feed.querySelector('.earlier')); out.cards = cards();""")
        self.assertEqual(r, {"cards": [["周会", ["复制"]]]})


@unittest.skipUnless(NODE, "no Node here")
class WordTests(unittest.TestCase):
    """认错的词: 改错字 under what you have said, the notes about words, and their page in the settings."""
    PRESS = """Date.now = () => clock.ms;
    const button = (name, within, n = 0) => within.querySelectorAll('button').filter((b) => (b.textContent || b.attrs['aria-label'] || b.title) === name)[n];
    const press = (name, within, n) => { clock.ms += 1000; return button(name, within, n).click(); }, of = (...paths) => asked.filter((a) => paths.includes(a[0]));
    const word = (heard, means, kept, before = []) => onEvent('word', { heard, means, kept, before, message: heard === means ? `以后「${heard}」不改` : `以后「${heard}」都写成「${means}」` });
    const notes = () => $('toast').children.map((n) => n.children.map((e) => e.textContent).join(' | '));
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
            S.voice = { queue: ['找裴听兰'] }; drawVoice(); await button('拿回来改', $('queue')).click(); out.queued = await sent();
            showHistory({ line: LINE, turns: [{ id: 't1', user: '找裴听兰', assistant: '', status: 'failed' }] }); await S.turns[0].again(); out.unsent = await sent();
            onEvent('draft', { text: '找裴听兰' });
            answers.send = { ok: false, message: '正在录音' }; out.refused = await sent(); out.there = box.value; out.again = await sent();""")
        self.assertEqual(r, {"typed": True, "corrected": False, "next": True, "emptied": True, "button": True, "queued": False, "unsent": False, "refused": False, "there": "找裴听兰", "again": False})

    def test_what_was_learned_can_be_taken_back(self):
        r = run(self.PRESS + """
            word('裴听兰', '裴听澜', true); word('公式', '公示', false); word('苹果', '苹果', false);
            out.notes = notes();
            toast('已保存'); toast('已复制'); out.plain = notes().length; // the last of those without a button
            for (const b of ['不要', '都改', '不改']) await press(b, $('toast'));
            out.asked = of('words/drop', 'words/save'); out.left = notes();""")
        self.assertEqual(r, {"notes": ["以后「裴听兰」都写成「裴听澜」 | 不要", "以后「公式」都写成「公示」？ | 都改", "以后「苹果」不改？ | 不改"], "plain": 4, "left": ["已复制"],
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

    def test_who_is_asked_when_searching(self):
        r = run("""
            const now = { ok: true, search: 'auto', searches: [{ id: 'auto', name: '自动' }, { id: 'baidu', name: '百度' }], search_order: 'Bing 中国、百度', keys: { search: '' } };
            answers.settings = () => now; const first = () => $('pageBody').children[0].textContent;
            await openSettings('search'); out.auto = first(); now.search = 'baidu'; await openSettings('search'); out.one = first();""")
        self.assertIn("依次用 Bing 中国、百度", r["auto"])
        self.assertNotIn("依次用", r["one"])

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
