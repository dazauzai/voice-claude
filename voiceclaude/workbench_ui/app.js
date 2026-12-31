/* The workbench's page: draws what the controller (workbench.py) says and sends back what you do. Text from a model or a
   web page is only ever put in as text (textContent), never as HTML. */
'use strict';

const TOKEN = document.querySelector('meta[name="vc-token"]').content;
const $ = (id) => document.getElementById(id);

const ICONS = {
  plus: 'M12 5v14M5 12h14', folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  gear: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 4.5v5M8 14.5v5', sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 3v1.5M12 19.5V21M3 12h1.5M19.5 12H21M5.6 5.6l1.1 1.1M17.3 17.3l1.1 1.1M5.6 18.4l1.1-1.1M17.3 6.7l1.1-1.1',
  moon: 'M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z', side: 'M4 5h16v14H4zM9.5 5v14', board: 'M4 5h16v11H4zM9 20l3-4 3 4',
  mic: 'M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM6 11a6 6 0 0 0 12 0M12 17v4', talk: 'M5 9v6M9 6v12M13 9v6M17 4v16M21 10v4',
  mute: 'M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM6 11a6 6 0 0 0 12 0M12 17v4M4 4l16 16', aloud: 'M4 9.5v5h3.5L12 18.5v-13L7.5 9.5zM15.5 9a4 4 0 0 1 0 6M18 6.5a8 8 0 0 1 0 11',
  quiet: 'M4 9.5v5h3.5L12 18.5v-13L7.5 9.5zM16 9.5l5 5M21 9.5l-5 5', clip: 'M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L10 17a1.7 1.7 0 0 1-2.4-2.4l7.4-7.3',
  send: 'M12 19V5M6 11l6-6 6 6', stop: 'M7 7h10v10H7z', x: 'M6 6l12 12M18 6L6 18', pen: 'M4 20h4L19 9l-4-4L4 16z', trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1', back: 'M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3', down: 'M12 5v14M6 13l6 6 6-6', file: 'M6 3h8l4 4v14H6zM14 3v4h4',
  run: 'M5 7l5 5-5 5M12 17h7', look: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l4.5 4.5', globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18',
  list: 'M10 6h11M10 12h11M10 18h11M3 6l1.5 1.5L7 5M3 12l1.5 1.5L7 11M3 18l1.5 1.5L7 17', ok: 'M5 12.5l4.5 4.5L19 7.5', open: 'M6 9l6 6 6-6',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3.5 2', quick: 'M13.5 3L5 13.5h6L10 21l8.5-10.5h-6z', keep: 'M7 4h10v16l-5-4-5 4z', save: 'M12 4v11M7 10l5 5 5-5M4 20h16', screen: 'M3 5h18v11H3zM8 20h8M12 16v4', tool: 'M14.5 6a4 4 0 0 0-5 5L4 16.5 7.5 20 13 14.5a4 4 0 0 0 5-5L15.5 12 12 8.5z',
  image: 'M4 5h16v14H4zM8.5 10a1.5 1.5 0 1 0 0-.01M4 16l4.5-4.5L13 16l3-3 4 4', minus: 'M5 12h14', rotate: 'M20 12a8 8 0 1 1-2.3-5.6L20 9M20 4v5h-5', prev: 'M15 6l-6 6 6 6', next: 'M9 6l6 6-6 6', ext: 'M14 5h5v5M10 14L19 5M19 13v6H5V5h6',
  fork: 'M12 3a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM6 19a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM18 19a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM12 7c-3 0-4 6-6 12M12 7c3 0 4 6 6 12',
};
const svg = (name) => {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', fill: name === 'stop' ? 'currentColor' : 'none', stroke: 'currentColor', 'stroke-width': '1.7',
    'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) s.setAttribute(k, v);
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', ICONS[name] || ICONS.tool);
  s.append(p);
  return s;
};
/** el('button.btn.primary', {onclick, title}, child, 'text', …) */
function el(spec, props = {}, ...kids) {
  const [tag, ...cls] = spec.split('.');
  const e = document.createElement(tag || 'div');
  if (cls.length) e.className = cls.join(' ');
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== 'list') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return e;
}
const iconBtn = (icon, title, onclick) => el('button.icon-btn', { title, 'aria-label': title, onclick }, svg(icon));

// ---------- the controller ----------
const S = { loaded: false, ready: false, active: '', chats: [], providers: { providers: [] }, voice: {}, keys: {}, asks: [], attachments: [], jobs: [],
  background: { running_chats: [], subagents: [], active_subagents: 0, total_subagents: 0, jobs: [] }, bgOpen: false, ctxOpen: false, context: null, compactions: [], reminders: [], tasks: { all: 0, on: 0, bad: 0 },
  turns: [], remembered: [], shortcuts: [], wordNotes: new Map(), forms: new Map(), historySeq: 0, theme: 'auto', page: null, answering: '', query: '', found: null, looking: false, goto: null, folded: false };
let early = []; // events that came while the state was being loaded

async function api(path, body) {
  let r;
  try {
    const res = await fetch('/api/' + path, body === undefined ? { headers: { 'X-VC-Token': TOKEN } }
      : { method: 'POST', headers: { 'X-VC-Token': TOKEN, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    r = await res.json();
  } catch (e) {
    r = { ok: false, message: '连不上 voice-claude' };
  }
  return r;
}
/** For a button: does it, and says why when it did not work. */
async function act(path, body = {}) {
  const r = await api(path, body);
  if (r.ok === false && r.message) toast(r.message);
  return r;
}
let plainNote = null, notesMoved = 0;
/** word, go: a button on it. Those with one stand one above the other, and stay while the mouse is on them. */
function toast(text, word, go) {
  const t = $('toast');
  let timer = 0;
  const off = () => { clearTimeout(timer); n.remove(); if (plainNote === n) plainNote = null; t.hidden = !t.children.length; notesMoved = Date.now(); };
  const wait = () => { clearTimeout(timer); timer = setTimeout(off, Math.min(word ? 16000 : 10000, (word ? 8000 : 3000) + text.length * 50)); };
  const press = () => { if (Date.now() - notesMoved > TOO_SOON) { off(); go(); } };
  const close = el('button.tell-x', { title: '关闭', 'aria-label': '关闭', onmousedown: (e) => e.preventDefault(), onclick: off }, svg('x'));
  const n = el('div.tell', { onmouseenter: () => clearTimeout(timer), onmouseleave: wait }, el('span', {}, text),
    word && el('button.tell-act', { onmousedown: (e) => e.preventDefault(), onclick: press }, word), close);
  n.off = off;
  if (!word) { if (plainNote) plainNote.off(); plainNote = n; }
  t.append(n);
  t.hidden = false;
  notesMoved = Date.now();
  wait();
  return n;
}
/** 不要 takes back what one correction did. A newer one for the same word stands in the place of the older. */
function wordNote(d) {
  const key = d.heard.toLowerCase(), old = S.wordNotes.get(key), before = old && old.isConnected ? old.before : d.before;
  if (old) old.off();
  const drop = async () => { const r = await act('words/drop', { heard: d.heard, means: d.means, before }); if (r.ok && before.length) toast(r.message); };
  const n = d.kept ? toast(d.message, '不要', drop) : toast(d.message + '？', d.heard === d.means ? '不改' : '都改', () => act('words/save', { heard: d.heard, means: d.means }));
  n.before = before || [];
  S.wordNotes.set(key, n);
}

// ---------- markdown ----------
const MD = {
  /** Top-level blocks: [{src, make}] — a block whose src has not changed keeps its element while the answer grows. */
  blocks(text) {
    const lines = text.replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0;
    const add = (from, make) => out.push({ src: lines.slice(from, i).join('\n'), make });
    while (i < lines.length) {
      const from = i, l = lines[i];
      if (!l.trim()) { i++; continue; }
      let m = l.match(/^ {0,3}(`{3,}|~{3,})(?!~)([^`]*)$/);
      if (m) {
        const close = new RegExp('^\\s{0,3}' + m[1][0] + '{' + m[1].length + ',}\\s*$');
        i++;
        const body = [];
        while (i < lines.length && !close.test(lines[i])) body.push(lines[i++]);
        i++;
        const lang = m[2].trim().split(/\s+/)[0];
        add(from, () => MD.code(body.join('\n'), lang));
        continue;
      }
      m = l.match(/^ {0,3}(#{1,6})\s+(.*)$/s);
      if (m) {
        i++;
        let words = m[2].trimEnd(), end = words.length;
        while (end && words[end - 1] === '#') end--;
        if (!end || /\s/.test(words[end - 1])) words = words.slice(0, end).trimEnd(); // the closing #s, not those of C#
        add(from, () => el('h' + Math.min(4, m[1].length), {}, MD.inline(words)));
        continue;
      }
      if (MD.RULE.test(l)) { i++; add(from, () => el('hr')); continue; }
      if (/^ {0,3}>/.test(l)) {
        const body = [];
        while (i < lines.length && lines[i].trim() && (/^ {0,3}>/.test(lines[i]) || !MD.starts(lines[i]))) body.push(lines[i++].replace(/^ {0,3}> ?/, ''));
        add(from, () => el('blockquote', {}, MD.nodes(body.join('\n'))));
        continue;
      }
      if (MD.ITEM.test(l)) {
        while (i < lines.length && (lines[i].trim() ? MD.ITEM.test(lines[i]) || /^\s{2,}/.test(lines[i]) || !MD.starts(lines[i])
          : i + 1 < lines.length && (MD.ITEM.test(lines[i + 1]) || /^\s{2,}\S/.test(lines[i + 1])))) i++;
        const body = lines.slice(from, i);
        add(from, () => MD.list(body));
        continue;
      }
      if (l.includes('|') && i + 1 < lines.length && MD.isTable(l, lines[i + 1])) {
        const head = MD.cells(l), align = MD.cells(lines[i + 1]).map((c) => (/^:.*:$/.test(c) ? 'center' : /:$/.test(c) ? 'right' : ''));
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(MD.cells(lines[i++]));
        while (head.length < Math.max(...rows.map((r) => r.length), 0)) head.push('');
        const cell = (tag, c, n) => { const e = el(tag, {}, MD.inline(c || '')); if (align[n]) e.style.textAlign = align[n]; return e; };
        add(from, () => el('div.table', {}, el('table', {}, el('thead', {}, el('tr', {}, head.map((c, n) => cell('th', c, n)))),
          el('tbody', {}, rows.map((r) => el('tr', {}, head.map((_, n) => cell('td', r[n], n))))))));
        continue;
      }
      i++;
      while (i < lines.length && lines[i].trim() && !MD.starts(lines[i])) i++;
      const body = lines.slice(from, i);
      add(from, () => el('p', {}, body.flatMap((s, n) => (n ? [el('br')] : []).concat(MD.inline(s.trim())))));
    }
    return out;
  },
  ITEM: /^(\s*)([-*+]|\d{1,9}[.)、])\s+(?=\S)/,
  RULE: /^ {0,3}([-*_])( *\1){2,}\s*$/,
  starts: (l) => /^ {0,3}(#{1,6}\s|>|`{3,}|~{3,})/.test(l) || MD.ITEM.test(l) || MD.RULE.test(l),
  deep: 0, // what is nested deeper than anybody reads is shown as it is written
  within(text, make) {
    if (MD.deep > 24) return [text];
    MD.deep++;
    try { return make(); } finally { MD.deep--; }
  },
  nodes: (text) => MD.within(text, () => MD.blocks(text).map((b) => b.make())),
  /** The line under a table's head may have a column too many or too few: models miscount. */
  isTable(head, under) {
    const h = MD.cells(head).length, u = under.includes('-') ? MD.cells(under) : [];
    return u.length > 0 && u.every((c) => /^:?-+:?$/.test(c)) && (h === u.length || h > 1 && u.length > 1);
  },
  cells(l) {
    return l.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
  },
  list(lines) {
    const first = lines[0].match(MD.ITEM);
    const base = first[1].length, ordered = /\d/.test(first[2]);
    const items = [];
    for (const l of lines) {
      const m = l.match(MD.ITEM);
      if (m && m[1].length < base + 2 && (/\d/.test(m[2]) === ordered || m[1].length < base)) items.push([l.slice(m[0].length)]);
      else if (m && m[1].length < base + 2) items.push([l.slice(m[0].length)]);
      else items[items.length - 1].push(l);
    }
    const box = el(ordered ? 'ol' : 'ul');
    if (ordered) box.start = parseInt(first[2], 10) || 1;
    for (const [head, ...rest] of items) {
      const li = el('li');
      const task = head.match(/^\[([ xX])\]\s+(.*)$/s);
      if (task) { li.className = 'task'; li.append(el('input', { type: 'checkbox', disabled: true, checked: task[1] !== ' ' }), ' '); }
      li.append(...MD.inline(task ? task[2] : head));
      const pad = Math.min(...rest.filter((r) => r.trim()).map((r) => r.match(/^\s*/)[0].length), 99);
      const inner = rest.map((r) => r.slice(pad));
      while (inner.length && inner[0].trim() && !MD.starts(inner[0])) li.append(el('br'), ...MD.inline(inner.shift().trim()));
      if (inner.some((r) => r.trim())) li.append(...MD.nodes(inner.join('\n')));
      box.append(li);
    }
    return box;
  },
  code(text, lang) {
    const copy = el('button.act', { onclick: () => copyText(text, copy) }, '复制');
    return el('div.block', {}, el('div.block-head', {}, el('span', {}, lang || '代码'), copy), el('pre', {}, el('code', {}, text)));
  },
  INLINE: new RegExp([
    '(?<esc>\\\\[\\\\`*_~\\[\\]()#+\\-.!|>])', '(?<!`)(?<tick>`+)(?!`)(?<code>.+?)(?<!`)\\k<tick>(?!`)', '\\*\\*(?<bold>(?=\\S).+?\\S?)\\*\\*(?!\\*)', '(?<![\\w])__(?<bold2>(?=\\S).+?)__(?![\\w])',
    '~~(?<del>(?=\\S).+?)~~', '\\*(?<it>[^\\s*](?:[^*]*[^\\s*])?)\\*', '(?<![\\w])_(?<it2>[^\\s_](?:[^_]*[^\\s_])?)_(?![\\w])',
    '(?<bang>!)?\\[(?<label>[^\\[\\]]*)\\]\\((?:<(?<href2>[^<>\\n]+)>|(?<href>[^\\s()]*(?:\\([^\\s()]*\\)[^\\s()]*)*))(?:\\s+"[^"]*")?\\)', '(?<url>https?://[^\\s<>"\'`，。；：、！？（）【】「」《》]+)'].join('|'), 'u'),
  IMG_EXT: /\.(?:png|jpe?g|webp|gif|bmp|ico|avif|svg)(?:[?#].*)?$/i,
  isLocalImage: (href) => !!href && !/^(?:https?:|mailto:|javascript:|data:)/i.test(href) && MD.IMG_EXT.test(href),
  inline: (text) => MD.within(text, () => MD.spans(text)),
  spans(text) {
    const out = [];
    while (text) {
      const m = text.match(MD.INLINE);
      if (!m) { out.push(text); break; }
      if (m.index) out.push(text.slice(0, m.index));
      let used = m[0].length;
      const g = m.groups;
      if (g.esc) out.push(g.esc[1]);
      else if (g.code !== undefined) out.push(el('code', {}, g.code.replace(/^ (.+) $/, '$1')));
      else if (g.bold ?? g.bold2) out.push(el('strong', {}, MD.inline(g.bold ?? g.bold2)));
      else if (g.del) out.push(el('del', {}, MD.inline(g.del)));
      else if (g.it ?? g.it2) out.push(el('em', {}, MD.inline(g.it ?? g.it2)));
      else if (g.url) {
        const url = g.url.replace(/[.,;:!?)\]*]+$/, (t) => (t[0] === ')' && g.url.includes('(') ? t[0] : ''));
        used = url.length;
        out.push(MD.link(url, [url]));
      } else {
        const href = g.href2 ?? g.href;
        if (g.bang && MD.isLocalImage(href)) out.push(MD.image(href, g.label || ''));
        else out.push(MD.link(href, g.label ? MD.inline(g.label) : [href]));
      }
      text = text.slice(m.index + used);
    }
    return out;
  },
  image(href, alt) {
    const src = typeof imageUrl === 'function' ? imageUrl(href) : href;
    const rawName = href.split(/[\\/]/).filter(Boolean).pop() || href;
    const name = alt || rawName.replace(/[?#].*$/, '');
    const wrap = el('span.md-img.img-item', { 'data-img-path': href, 'data-img-name': name });
    const img = el('img', { src, alt: name, loading: 'lazy', title: '点击放大查看：' + name,
      onclick: () => typeof openImage === 'function' && openImage(href, name, wrap),
      onerror: () => { wrap.className = 'md-img-miss'; wrap.replaceChildren(el('span', { title: href }, `${name}（图片无法加载）`)); } });
    wrap.append(img);
    if (alt) wrap.append(el('span.md-img-cap', {}, alt));
    return wrap;
  },
  link(href, kids) {
    if (/^(https?:\/\/|mailto:)/i.test(href)) return el('a', { href, target: '_blank', rel: 'noopener noreferrer', title: href }, kids);
    if (MD.isLocalImage(href)) {
      const name = (href.split(/[\\/]/).filter(Boolean).pop() || href).replace(/[?#].*$/, '');
      const btn = el('button.md-img-link.img-item', { type: 'button', title: '点击查看图片：' + href, 'data-img-path': href, 'data-img-name': name,
        onclick: () => typeof openImage === 'function' && openImage(href, name, btn) }, typeof svg === 'function' ? svg('image') : null, kids);
      return btn;
    }
    return el('span', { title: href }, kids);
  },
  /** Bring box up to date with text, touching only the blocks that changed. */
  draw(box, text) {
    const old = box._src || [], now = MD.blocks(text);
    let same = 0;
    while (same < old.length && same < now.length && old[same] === now[same].src) same++;
    while (box.childNodes.length > same) box.lastChild.remove();
    box.append(...now.slice(same).map((b) => b.make()));
    box._src = now.map((b) => b.src);
  },
};
const planBox = (text) => { const m = el('div.md.plan'); MD.draw(m, text); return m; };
async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const t = el('textarea', { value: text });
    document.body.append(t);
    t.select();
    document.execCommand('copy');
    t.remove();
  }
  const was = [...btn.childNodes];
  btn.replaceChildren('已复制');
  setTimeout(() => btn.replaceChildren(...was), 1200);
}

// ---------- what a tool does, in words ----------
const LISTS = ['move_files', 'delete_files']; // a whole list of files at once: what you say to it may be what is to be changed in it
const FILE_TOOLS = /^(edit_file|write_file|edit_sheet|write_document|edit_document|edit|write|multiedit|notebookedit|file_change|apply_patch)$/i;
const TOOLS = [
  [/^(run_shell|bash|powershell|shell|command_execution)$/i, '运行命令', 'run'], [/^(read_file|read|notebookread)$/i, '读文件', 'file'],
  [/^(edit_file|edit_sheet|edit|multiedit|notebookedit|file_change|apply_patch)$/i, '改文件', 'pen'], [/^(write_file|write)$/i, '写文件', 'pen'],
  [/^move_files$/, '整理文件', 'folder'], [/^delete_files$/, '删除文件', 'trash'],
  [/^(search_files|grep|glob)$/i, '找文件', 'look'], [/^(list_dir|ls)$/i, '看文件夹', 'folder'], [/^(web_search|websearch)$/i, '上网搜索', 'globe'],
  [/^(web_fetch|webfetch)$/i, '读网页', 'globe'], [/^(agent|task|invoke_subagent|spawn_subagent)$/i, '派出子智能体', 'tool'], [/^(todo_?write|update_plan)$/i, '列步骤', 'list'], [/^skill$/i, '看技能说明', 'file'],
  [/^summarize$/, '整理前文', 'file'],
  [/ok.?use/i, '操作桌面', 'screen'], [/self_dev/i, '改 voice-claude 自己', 'tool'],
];
const OURS = [ // voice-claude's own tools (mcp_server.py, manager_server.py)
  [/^board_show$/, '放上白板', 'screen'], [/^board_look$/, '看白板', 'screen'], [/^board_(clear|page_delete)$/, '清白板', 'screen'],
  [/^open_board$/, '打开白板', 'screen'], [/^board_/, '白板', 'screen'], [/^record$/, '记下来', 'file'],
  [/^remember$/, '记一条', 'keep'], [/^forget$/, '不记了', 'keep'], [/^memories$/, '看记忆', 'keep'],
  [/^search_chats$/, '找以前的对话', 'look'], [/^read_chat$/, '看以前的对话', 'look'], [/^export_chat$/, '导出对话', 'save'],
  [/^save_shortcut$/, '存常用语', 'quick'], [/^shortcuts$/, '看常用语', 'quick'], [/^fix_word$/, '记一个词', 'keep'],
  [/^web_search$/, '上网搜索', 'globe'], [/^web_fetch$/, '读网页', 'globe'],
  [/^read_document$/, '读文件', 'file'], [/^write_document$/, '写文件', 'pen'], [/^edit_(document|sheet)$/, '改文件', 'pen'], [/^move_files$/, '整理文件', 'folder'],
  [/^delete_files$/, '删除文件', 'trash'], [/^run_in_background$/, '放到后台跑', 'run'], [/^job_cancel$/, '停后台任务', 'run'], [/^(job_|background)/, '后台任务', 'run'],
  [/^schedule_/, '定时任务', 'clock'], [/^delivery_note$/, '看交付单', 'list'], [/^session_diffs$/, '看改动', 'pen'], [/^rollback_diffs$/, '改回文件', 'pen'], [/^self_dev/, '改 voice-claude 自己', 'tool'],
  [/^usage_/, '看用量', 'tool'], [/^compact_chat$/, '整理上下文', 'file'], [/^clipboard$/, '看剪贴板', 'file'], [/^persona_/, '人设', 'tool'], [/^(check_update|update)$/, '更新', 'tool'],
  [/^(switch_model|switch_provider)$/, '换模型', 'tool'], [/^(switch_line|switch_to|new_chat|open_chat|new_project|list_projects)$/, '换对话', 'tool'],
  [/^sub_chat_start$/, '开子会话', 'tool'], [/^sub_chat_status$/, '看子会话进度', 'look'], [/^sub_chat_send$/, '给子会话发消息', 'send'], [/^sub_chat_stop$/, '停子会话', 'stop'],
  [/^sub_chat_report$/, '向父会话汇报', 'send'], [/^parent_context$/, '看父会话上下文', 'look'], [/^fork_chat$/, '分叉对话', 'tool'],
  [/^ask_user$/, '问你', 'tool'], [/^present_plan$/, '交方案', 'list'], [/^open_settings$/, '打开设置', 'tool'], [/^(get_|list_|tts_ready|provider_ready)/, '看设置', 'tool'], [/./, '改设置', 'tool'],
];
function toolWords(name) {
  const short = name.replace(/^mcp__.+?__/, '');
  const ours = /^mcp__(voiceclaude|manager)__/.test(name) && OURS.find(([re]) => re.test(short));
  if (ours) return { name: ours[1], icon: ours[2], extra: '' };
  const hit = TOOLS.find(([re]) => re.test(short)) || (short !== name && TOOLS.find(([re]) => re.test(name)));
  return hit ? { name: hit[1], icon: hit[2], extra: /^mcp__/.test(name) && !/web_|self_dev/.test(short) ? short : '' } : { name: short || '工具', icon: 'tool', extra: '' };
}
const DO = { on: '打开', off: '停着', now: '现在做', skip: '跳过一次', delete: '删除', closed_on: '关着的时候也做', closed_off: '关着的时候不做' }; // schedule_change
const baseName = (p) => String(p).split(/[\\/]/).filter(Boolean).pop() || String(p);
function toolArg(input) {
  if (input === null || typeof input !== 'object') return String(input ?? '');
  let path = input.file_path || input.path || input.notebook_path;
  if (path === '.' && S.chat && S.chat.cwd) path = S.chat.cwd;
  if (path) return baseName(path);
  if (DO[input.do]) return DO[input.do];
  if (Array.isArray(input.files)) return input.files.map(baseName).join('、');
  if (Array.isArray(input.rules)) return '';
  if (input.chat) return (S.chats.find((c) => c.line === input.chat) || {}).title || '';
  const v = input.command || input.query || input.pattern || input.url || input.title || input.content || input.description || input.name || input.target || input.text
    || Object.values(input).find((x) => typeof x === 'string');
  return Array.isArray(v) ? v.join(' ') : String(v ?? '');
}
function took(ms) {
  const s = Math.round(ms / 1000), m = Math.round(s / 60);
  return ms < 1000 ? '' : s < 60 ? (ms / 1000).toFixed(1) + ' 秒' : s < 3600 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}
/** How long it thought, or has been at it. */
const lasted = (s) => (s < 60 ? `${Math.max(1, Math.floor(s))} 秒` : took(Math.floor(s) * 1000));
const atIt = (s) => '思考中…' + (s < 3 ? '' : ' ' + lasted(s));
/** A line of its Markdown in one line of words: without the marks, a table's row as its cells; '' where it has no words. */
const inWords = (s) => {
  const w = (/^\s*\|/.test(s) ? s.split('|').map((c) => c.trim()).filter((c) => /[^:-]/.test(c)).join(' · ')
    : s.replace(/^\s*(?:(?:#+|[-*>]|\d+[.)])\s+)+/, '')).replaceAll('**', '').trim();
  return /\p{L}/u.test(w) && !w.startsWith('```') ? w : '';
};
/** Where a sentence ends, its closing marks with it. */
const SENTENCES = /(?<=[。！？；][。！？；!?”’」』）)\]"]*)(?![。！？；!?”’」』）)\]"])|(?<=[!?;])(?=[^\x00-\x7f”’」』）。！？；])|(?<=[^\d\s][.!?;])\s|\n/;
/** Your answer to its question or its plan, out of what the model was told (switchboard.ask_user, present_plan). */
function answerOf(told = '') {
  const [, picks = '', words = ''] = told.match(/^(?:用户选了：(.*?)。)?(?:用户说：「([^]*)」(?:\n（.*）)?)?$/) || [];
  return [...[...picks.matchAll(/「(.*?)」/g)].map((m) => m[1].split(/[：:]/)[0]), words].filter(Boolean).join('、') || '没有回答';
}
/** The lines of a change, coloured; without the names of the file above them. */
const diffLines = (diff) => el('div.diff', {}, el('pre', {}, diff.replace(/\n$/, '').split('\n').filter((l) => !/^(--- |\+\+\+ )/.test(l)).map((l) =>
  el('span' + (l[0] === '+' ? '.add' : l[0] === '-' ? '.del' : l.startsWith('@@') ? '.hunk' : ''), {}, l || ' '))));
const inputText = (input) => (input && typeof input === 'object'
  ? Object.entries(input).map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v, null, 2)}`).join('\n') : String(input ?? ''));

/** One thing it did: a tool call, its result, and for a file the change. */
/** The steps of a work, as the service reads them out of the model's list (todos.py). */
const stepList = (todos) => el('ol.todo-list', {}, todos.map((t) => el('li.' + t.state, { title: { done: '做完了', doing: '正在做', dropped: '不做了' }[t.state] || '还没做' },
  el('i', {}, t.state === 'done' ? svg('ok') : t.state === 'dropped' ? svg('x') : null), el('span', {}, t.text))));
/** What it did to its memory of you, out of what the model was told (memory.py). */
const MEMORY_SAID = /^(记住了|已经记着了|不记了|没有记)：([^]*)$/;
class Step {
  constructor(rec) {
    this.rec = { input: {}, ...rec };
    this.state = el('span.step-state');
    this.name = el('span.step-name');
    this.arg = el('span.step-arg');
    this.icon = el('span');
    this.body = el('div.step-body');
    this.head = el('button.step-head', { onclick: () => this.toggle(), 'aria-expanded': 'false' }, this.icon, this.name, this.arg, this.state);
    this.undo = el('button.act', { hidden: true, onclick: async () => { await act('settings', { name: 'forget', value: this.kept }); this.draw(); } }, '去掉');
    this.el = el('div.step', {}, el('div.step-row', {}, this.head, this.undo), this.body);
    this.draw();
  }
  toggle() {
    const open = this.el.classList.toggle('open');
    this.head.setAttribute('aria-expanded', String(open));
    if (open) this.fill();
  }
  show() {
    this.el.hidden = false; // (it may be among those that are folded away)
    if (!this.el.classList.contains('open')) this.toggle();
    this.el.scrollIntoView({ block: 'center' });
    this.head.focus({ preventScroll: true });
  }
  update(rec) {
    Object.assign(this.rec, rec, { input: rec.input && Object.keys(rec.input).length ? rec.input : this.rec.input });
    this.draw();
  }
  get over() { return 'ok' in this.rec || !!this.stopped; }
  get plan() { return /__present_plan$/.test(this.rec.name) && this.rec.input.plan; }
  get moved() { return this.rec.action === 'move' && !!this.rec.diff; }
  get held() { return this.rec.ok === false && /^先出方案：/.test(this.rec.output || ''); } // not let through (plan.py)
  get todos() { const i = this.rec.input; return i && i.now && Array.isArray(i.todos) ? i.todos : null; }
  end() { if (!this.over) { this.stopped = true; this.draw(); } }
  draw() {
    const r = this.rec, w = toolWords(r.name || '');
    this.icon.replaceChildren(svg(w.icon));
    this.name.textContent = this.moved ? r.what : r.input.dry_run ? '列清单' : r.diff && r.action === 'create' ? '新建文件' : r.diff && r.action === 'delete' ? '删除文件' : w.name;
    this.arg.textContent = (w.extra ? w.extra + ' ' : '') + (r.path ? baseName(r.path) : toolArg(r.input)).split('\n')[0].slice(0, 200);
    if (this.todos) { this.name.textContent = r.input.now; this.arg.textContent = ''; }
    this.arg.title = r.path || '';
    const [, did = '', about = ''] = (/__(remember|forget)$/.test(r.name || '') && r.output && r.output.match(MEMORY_SAID)) || [];
    if (did) { this.name.textContent = did; this.arg.textContent = about; }
    this.arg.classList.toggle('words', !!did);
    this.kept = did === '记住了' ? about : '';
    this.undo.hidden = !S.remembered.includes(this.kept);
    const s = this.state;
    s.className = 'step-state' + (r.ok === false && !did && !this.held ? ' bad-word' : !this.over ? ' run' : '');
    const n = r.diff && !this.moved ? r.diff.split('\n').filter((l) => /^[+-](?!\+\+ |-- )/.test(l)) : [];
    const plus = n.filter((l) => l[0] === '+').length;
    s.textContent = did ? (this.kept && this.undo.hidden ? '去掉了' : '') : this.moved && r.undone ? '放回去了' : r.ok === false ? (this.held ? '没有做' : this.moved ? '有的没动' : '没做成') : this.todos || this.moved ? '' : r.diff ? `+${plus} −${n.length - plus}` : !this.over ? '进行中' : /__(ask_user|present_plan)$/.test(r.name) && r.ok ? answerOf(r.output) : took(r.duration_ms || 0);
    if (this.el.classList.contains('open')) this.fill();
  }
  fill() {
    const r = this.rec, kids = [];
    if (r.thought) kids.push(el('h5', {}, `想法 · ${lasted(r.thought.secs)}`), el('div.thought-text', {}, r.thought.text));
    if (this.todos) kids.push(stepList(this.todos));
    else if (this.moved) {
      kids.push(el('pre', {}, r.diff));
      if (r.ok === false && r.output) kids.push(el('h5', {}, '结果'), el('pre', {}, r.output));
    } else if (r.diff) {
      if (r.path) kids.push(el('h5', {}, r.path));
      kids.push(diffLines(r.diff));
      if (r.ok === false && r.output) kids.push(el('h5', {}, '结果'), el('pre', {}, r.output));
    } else {
      const inp = inputText(r.input);
      if (this.plan) kids.push(planBox(String(this.plan)));
      else if (inp) kids.push(el('h5', {}, '参数'), el('pre', {}, inp));
      if (this.over) kids.push(el('h5', {}, '结果'), el('pre', {}, r.output || (this.stopped ? '停了' : '（没有输出）')));
    }
    this.body.replaceChildren(...kids);
  }
}

// ---------- one turn: what you said and the answer ----------
const chars = (s) => Array.from(s);
/** What it thinks before a step or before its words: one line, and all of it with a click. */
class Thought {
  constructor(id) {
    this.id = id;
    this.text = '';
    this.size = 0; // characters, as the service counts them
    this.secs = 0;
    this.words = el('span', {}, atIt(0));
    this.last = el('span.thought-last');
    this.box = el('div.thought-text', { hidden: true });
    this.head = el('button.thought-head', { onclick: () => this.toggle(), 'aria-expanded': 'false' }, el('i'), this.words, this.last, svg('open'));
    this.el = el('div.thought.now', { 'aria-live': 'off' }, this.head, this.box);
  }
  get open() { return !this.box.hidden; }
  toggle() {
    const now = this.el.classList.contains('now'), stick = now && following();
    this.box.hidden = this.open;
    this.head.setAttribute('aria-expanded', String(this.open));
    this.last.hidden = this.open;
    if (this.open) this.box.textContent = this.text;
    if (now) this.box.scrollTop = this.box.scrollHeight; // what it is at
    if (stick) toEnd();
  }
  /** False: something before it is missing. */
  add(from, piece) {
    if (from > this.size) return false;
    const fresh = chars(piece).slice(this.size - from), words = fresh.join('');
    this.text += words;
    this.size += fresh.length;
    if (words && this.open) {
      const b = this.box, stick = b.scrollHeight - b.scrollTop - b.clientHeight < 40;
      b.append(words);
      if (stick) b.scrollTop = b.scrollHeight;
    }
    return true;
  }
  tick(secs) {
    this.words.textContent = atIt(secs);
    if (secs < 3) return;
    const some = this.text.slice(-800).split(SENTENCES).map(inWords).filter(Boolean); // the last one is still being thought
    this.last.textContent = some[some.length - 2] || '';
  }
  over() {
    this.el.classList.remove('now');
    this.words.textContent = `想了 ${lasted(this.secs)}`;
    this.last.textContent = '';
  }
}
const LONG_THOUGHT = 10; // seconds: a line of its own, also before a step
const STEPS_SHOWN = 4;
class Turn {
  constructor(rec, running) {
    this.id = rec.id || '';
    this.said = rec.user || '';
    this.text = [];
    this.steps = new Map();
    this.parts = [];
    this.thinking = null; // what it is thinking, until something comes of it
    this.thought = -1; // the latest one known here
    this.since = performance.now(); // when it was its turn last
    this.wait = el('span');
    this.waiting = el('div.wait', { 'aria-live': 'off' }, el('i'), this.wait);
    this.running = running;
    this.rolledBack = !!rec.rolled_back;
    this.old = !!rec.old; // put away because the conversation got long: read only
    this.heard = !!rec.heard; // spoken: some of it may have been misheard
    this.body = el('div.body');
    this.tail = el('div');
    this.slip = el('div');
    this.used = el('span.used', {}, rec.used || '');
    this.saidActs = el('div.acts');
    this.acts = el('div.acts');
    const quoted = splitReply(this.said);
    const body = quoted ? quoted.body : this.said;
    const long = body.length > 600 || body.split('\n').length > 10;
    const words = el('div' + (long ? '.cut' : ''), {}, quoted ? [
      el('div.reply-sent', {}, el('span', {}, '引用' + quoted.ref.from), el('div.reply-excerpt', {}, quoted.ref.text)), body
    ] : this.said);
    const more = long && el('button.act.more-said', { onclick: () => { more.textContent = words.classList.toggle('cut') ? '展开' : '收起'; } }, '展开');
    this.words = words;
    const imgs = (rec.images || []).filter((i) => i && i.path);
    const thumbOf = (i) => {
      const b = el('button.said-thumb.img-item', { type: 'button', title: '点击放大查看：' + (i.name || i.path), 'data-img-path': i.path, 'data-img-name': i.name || baseName(i.path),
        onclick: () => openImage(i.path, i.name || baseName(i.path), b) },
        el('img', { src: imageUrl(i.path), alt: i.name || '', loading: 'lazy', onerror: () => { b.hidden = true; } }));
      return b;
    };
    this.el = el('section.turn', {}, this.said || (rec.files || []).length ? el('div.said', {}, this.said && el('div.bubble', {}, words), more,
      imgs.length > 0 && el('div.said-imgs', {}, imgs.map(thumbOf)),
      (rec.files || []).length > 0 && el('div.with', {}, svg('clip'), rec.files.join('、')), this.saidActs) : null, this.body, this.tail, this.slip, this.acts);
    this.el.dataset.turn = this.id;
    this.status = rec.status || 'running';
    this.message = '';
    this.drawTail();
  }
  static stored(rec) {
    const t = new Turn(rec, rec.status === 'running');
    const text = chars(rec.assistant || ''), diffs = rec.diffs || [], placed = new Set();
    const changes = (of) => diffs.forEach((d) => { if (!placed.has(d) && of(d)) { placed.add(d); t.diff(d); } });
    let at = 0;
    const things = [...(rec.tools || []).map((c, i) => ({ ...c, i })), ...(rec.thoughts || []).map((c) => ({ ...c, i: c.after - 0.5, thinks: true, whole: true }))];
    const now = (t.running && rec.thinking) || {};
    if (now.text) things.push({ ...now, i: now.after - 0.5, thinks: true });
    for (const c of things.sort((a, b) => (a.at || 0) - (b.at || 0) || a.i - b.i)) {
      const to = Math.min(c.at || 0, text.length);
      if (to > at) { t.write(at, text.slice(at, to).join(''), true); at = to; }
      if (c.thinks) { t.think({ id: c.id, text: c.text, from: 0, secs: c.secs, whole: c.whole }); continue; }
      const r = { ...c };
      if (c.running) delete r.ok; // no result yet, or stopped before there was one
      else r.ok = c.ok !== false;
      t.step(r);
      changes((d) => d.call && d.call === c.id);
    }
    if (at < text.length) t.write(at, text.slice(at).join(''), true);
    changes(() => true);  // kept before calls were noted with them
    if (!t.running) t.finished(rec.status, rec.why, rec.message);
    t.delivered(rec.note);
    t.since = performance.now() - (now.secs || 0) * 1000;
    t.flush();
    if (t.running) t.tick();
    return t;
  }
  /** at: where this piece belongs in the answer; what is already there is not put in twice. False: something is missing. */
  write(at, piece, bulk = false) {
    const p = chars(piece), have = this.text.length;
    if (at === undefined || at === null) at = have;
    if (at > have) return false;
    const fresh = p.slice(have - at);
    if (!fresh.length) return true;
    this.since = performance.now();
    this.ledTo();
    let last = this.parts[this.parts.length - 1];
    if (!last || !last.md) {
      last = { md: el('div.md'), from: have };
      this.parts.push(last);
      this.body.append(last.md);
    }
    this.text.push(...fresh);
    this.dirty = true;
    if (!bulk) redraw(this);
    return true;
  }
  /** A piece of what it thinks. False: something before it is missing. */
  think(d) {
    const fresh = !this.thinking || this.thinking.id !== d.id;
    if (fresh) {
      if (d.id <= this.thought) return true; // its step or its words are here already
      if (d.from) return false;
      this.ledTo();
      this.thinking = new Thought(d.id);
      this.thinking.whole = d.whole; // as it is kept: nothing more comes (it may be shorter than it was)
      this.thought = d.id;
      this.body.append(this.thinking.el);
    } else if (this.thinking.whole) return true;
    this.thinking.secs = d.secs;
    const all = this.thinking.add(d.from, d.text || '');
    if (fresh || this.writing) { this.writing = ''; this.tick(); this.drawTail(); } // (not with every piece: a button is no use that is a new one ten times a second)
    return all;
  }
  /** Something came of what it thought: a step, which keeps it, or words, and it stands above them. So does a long one, and one you are reading. */
  ledTo(step) {
    const t = this.thinking;
    if (!t) return;
    if (this.dirty) this.flush();
    this.thinking = null;
    t.over();
    t.el.hidden = false;
    if (step && !t.open && t.secs < LONG_THOUGHT) {
      step.rec.thought = { text: t.text, secs: t.secs };
      step.focus = t.el.contains(document.activeElement);
      t.el.remove();
    } else this.parts.push({ thought: t });
  }
  tick() { // once a second
    const secs = (performance.now() - this.since) / 1000;
    this.wait.textContent = atIt(secs);
    if (this.thinking && !this.writing) this.thinking.tick(secs);
    if (this.still !== this.waits(secs)) this.drawTail();
  }
  /** It says nothing just now: before its first words and after a step at once, behind words when they do not go on. */
  waits(secs = (performance.now() - this.since) / 1000) {
    const last = this.parts[this.parts.length - 1];
    return !this.writing && !this.thinking && ![...this.steps.values()].some((s) => !s.over) && (!(last && last.md) || secs >= 3);
  }
  flush() {
    const last = this.parts[this.parts.length - 1];
    if (this.dirty && last && last.md) MD.draw(last.md, this.text.slice(last.from).join(''));
    this.dirty = false;
    this.drawTail();
  }
  step(rec) {
    const id = rec.id || 'x' + this.steps.size;
    const had = this.steps.get(id);
    this.since = performance.now();
    if (had) { had.update(rec); return had; }
    this.flush();
    const s = new Step({ ...rec, id });
    this.ledTo(s);
    this.steps.set(id, s);
    let last = this.parts[this.parts.length - 1];
    if (!last || !last.steps) {
      last = { steps: [], el: el('div.steps') };
      last.more = el('button.more', { hidden: true, onclick: () => { last.all = true; this.fold(last); } });
      last.el.append(last.more);
      this.parts.push(last);
      this.body.append(last.el);
    }
    last.steps.push(s);
    last.el.append(s.el);
    this.fold(last);
    if (s.focus) s.head.focus({ preventScroll: true });
    return s;
  }
  fold(p) { // a long run of steps shows its latest ones
    const hide = p.all ? 0 : Math.max(0, p.steps.length - STEPS_SHOWN);
    p.steps.forEach((s, i) => { s.el.hidden = i < hide && !s.el.classList.contains('open') && s.rec.ok !== false && !s.todos && !s.kept && !s.plan; });
    const n = p.steps.filter((s) => s.el.hidden).length;
    p.more.hidden = n < 2;
    if (n === 1) p.steps.forEach((s) => { s.el.hidden = false; });
    p.more.textContent = `收起了 ${n} 条`;
  }
  diff(d) {
    if (d.id && [...this.steps.values()].some((s) => s.rec.diff_id === d.id)) return;
    const moved = d.action === 'move';
    const same = (s) => { const i = s.rec.input || {}, name = (s.rec.name || '').replace(/^mcp__.+?__/, ''); return !s.rec.diff && (moved ? LISTS.includes(name) && (s.rec.id === d.call || !s.over)
      : FILE_TOOLS.test(name) && baseName(i.path || i.file_path || i.notebook_path || '') === baseName(d.path) && s.rec.ok !== false); };
    const s = [...this.steps.values()].find(same) || this.step({ id: 'd-' + (d.id || this.steps.size), name: moved ? LISTS[+!!d.deleted] : 'edit_file', ok: true });
    s.update({ diff: d.diff || '', diff_id: d.id, path: d.path, action: d.action, what: d.name, undone: !!d.undone });
    this.drawTail();
  }
  /** why: the reason it failed. A vendor's refusal is the answer itself; any other stands in a box. */
  finished(status, why, message) {
    if (status === 'error' && why && this.text.join('').trimEnd().endsWith(why)) this.end('ok');
    else this.end(status, status === 'error' && why ? `${this.text.length ? '没有答完' : '出错了'}：${why}` : message);
  }
  end(status, message) {
    this.running = false;
    this.status = status || 'ok';
    this.message = message || '';
    this.ledTo();
    this.steps.forEach((s) => s.end());
    this.flush();
  }
  get hasDiffs() { return [...this.steps.values()].some((s) => s.rec.diff); }
  get onlyMoved() { return [...this.steps.values()].every((s) => !s.rec.diff || s.moved); }
  drawTail() {
    const kids = [];
    if (this.running) {
      if (this.thinking && this.writing && (this.thinking.open || this.thinking.secs >= LONG_THOUGHT)) this.ledTo();
      if (this.thinking) this.thinking.el.hidden = !!this.writing;
      this.still = this.waits();
      if (this.writing) kids.push(el('div.wait', { 'aria-live': 'off' }, el('i'), this.writing));
      else if (this.still) { this.wait.textContent = atIt((performance.now() - this.since) / 1000); kids.push(this.waiting); }
    } else if (this.status === 'failed') kids.push(el('div.bad', {}, this.message || '没发出去', ' ', el('button.act', { onclick: () => this.again() }, '改了再发'),
      el('button.act', { onclick: () => { api('unsent/take', { line: S.active, turn: this.id, drop: true }); this.drop(); } }, '去掉')));
    else if (this.status === 'interrupted') kids.push(el('div.cutoff', {}, '停了'));
    else if (this.status === 'error') kids.push(el('div.bad', {}, this.message || '出错了，没有答完'));
    else if (!this.text.length && !this.steps.size) kids.push(el('div.cutoff', {}, '没有回答'));
    if (kids.length !== this.tail.childNodes.length || kids.some((k, i) => k !== this.tail.childNodes[i])) this.tail.replaceChildren(...kids); // (what you have scrolled in stays there)
    const acts = [];
    if (!this.running && this.text.length) {
      const b = el('button.act', { onclick: () => copyText(this.text.join(''), b) }, svg('copy'), '复制');
      acts.push(b);
    }
    const curChat = S.chats.find((c) => c.line === S.active);
    if (!this.running && this.id && !this.old && this.status !== 'failed' && !(curChat && curChat.parent)) {
      acts.push(el('button.act', { title: '从这一轮之后分叉出新分支对话', onclick: () => this.forkHere() }, svg('fork'), '分叉'));
    }
    if (!this.running && this.hasDiffs && !this.old) {
      const [did, will] = this.onlyMoved ? ['已放回原处', '放回原处'] : ['文件已改回', '改回文件'];
      acts.push(this.asked && this.onlyMoved ? el('span.used', {}, '正在放回…') : this.rolledBack ? el('span.used', {}, did) : el('button.act.put-back', { onclick: () => this.rollBack() }, svg('back'), will));
    }
    this.acts.replaceChildren(...acts, this.used);
    const mine = [this.heard && this.said.trim() && this.status !== 'failed' && !this.old && '改错字', this.said.trim() && !S.shortcuts.some((s) => s.text === this.said.trim()) && '存成常用语',
      !this.running && this.status !== 'failed' && this.id && !this.old && '撤回重说'].filter(Boolean);
    if (mine.join() === this.mine) return; // (one that is being pressed must stay)
    this.mine = mine.join();
    const how = { 改错字: ['pen', () => this.putRight()], 存成常用语: ['quick', () => editShortcut({ name: '', text: this.said })], 撤回重说: ['back', () => this.rewind(), '从这一句起撤回，文字回到输入框'] };
    this.saidActs.replaceChildren(...mine.map((w) => el('button.act', { title: how[w][2] || null, onclick: how[w][1] }, svg(how[w][0]), w)));
  }
  /** 交付单 (delivery.py): the files that the work made, what was not done, what is for you to check. */
  delivered(note) {
    const all = ((note && note.files) || []).map((f, n) => ({ ...f, n })), code = all.filter((f) => f.code), many = code.length > 1;
    const stepOf = (call) => call && [this, ...S.turns].map((t) => t.steps.get(call)).find(Boolean); // (of an earlier turn, when the work took several)
    const open = (n, folder) => act('delivered', { line: S.active, turn: this.id, n, folder });
    const file = (f) => {
      const preview = f.there && !this.old && !f.list && f.path && MD.isLocalImage(f.path);
      const pvBtn = preview && el('button.act.img-item', { type: 'button', 'data-img-path': f.path, 'data-img-name': f.name,
        onclick: () => openImage(f.path, f.name, pvBtn) }, '预览');
      return el('div.slip-row', {}, svg(f.list ? 'folder' : preview ? 'image' : 'file'),
        f.list && stepOf(f.call) ? el('button.slip-name', { onclick: () => stepOf(f.call).show() }, f.name) : el('span.slip-name', { title: f.path }, f.name), el('span.slip-says', { title: f.says.length > 8 ? f.says : null }, f.says),
        pvBtn, f.there && !this.old && !f.code && !f.list && el('button.act', { onclick: () => open(f.n, false) }, '打开'), f.there && !this.old && el('button.act', { onclick: () => open(f.n, true) }, '文件夹'));
    };
    const folded = (rows, shown, words) => {
      if (rows.length <= shown + (shown ? 1 : 0)) return rows; // (a button for one more row takes as much room as the row)
      const rest = el('div', { hidden: true }, rows.slice(shown)), b = el('button.slip-more', { 'aria-expanded': 'false', onclick: () => { rest.hidden = !rest.hidden; b.setAttribute('aria-expanded', String(!rest.hidden)); } }, words, svg('open'));
      return [...rows.slice(0, shown), b, rest];
    };
    const line = (word, kind) => (x) => el(stepOf(x.call) ? 'button.slip-row' : 'div.slip-row', stepOf(x.call) ? { onclick: () => stepOf(x.call).show() } : {}, el('b.' + kind, {}, word), el('span', {}, x.text));
    const docs = all.filter((f) => !f.code || !many), more = (note && note.more) || 0, undone = ((note && note.undone) || []).map(line('没做成', 'bad-word')), check = ((note && note.check) || []).map(line('要核对', 'look-word'));
    const rows = [...folded(docs.map(file), 6, `还有 ${docs.length - 6} 个`), ...(many ? folded(code.map(file), 0, `代码和脚本 ${code.length} 个`) : []), more > 0 && el('div.slip-row', {}, `另外 ${more} 个没有列出`),
      ...folded(undone, 6, `没做成的还有 ${undone.length - 6} 件`), ...folded(check, 6, `要核对的还有 ${check.length - 6} 处`)].filter(Boolean);
    this.slip.className = rows.length ? 'slip' : '';
    this.slip.replaceChildren(...(rows.length ? [el('h5', {}, '交付单'), ...rows] : []));
  }
  drop() { S.turns = S.turns.filter((t) => t !== this); this.el.remove(); drawHello(); }
  /** 改了再发: the words go back into the box, their files above it. */
  async again() {
    const line = S.active, r = await api('unsent/take', { line, turn: this.id });
    restoreDraft(line, r.ok ? r.text : this.said);
    this.drop();
  }
  /** 改错字: the sentence as it was meant. What was misheard is remembered. */
  async putRight() {
    const line = S.active, save = () => $('dialogPanel').querySelector('.row button:last-child').click();
    const f = el('textarea.field', { value: this.said, rows: Math.min(12, 2 + Math.floor(this.said.length / 32)), 'aria-label': '改错字',
      onkeydown: (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); save(); } } });
    await ask({ title: '改错字', body: el('div.form', {}, f), first: f, buttons: [['no', '取消'], ['yes', '保存']], before: async (b) => {
      const r = b === 'yes' ? await act('words/fix', { line, turn: this.id, text: f.value }) : {};
      const t = S.turns.find((o) => o.id === this.id) || this; // (drawn anew meanwhile)
      if (r.text) { t.said = t.words.textContent = r.text; t.drawTail(); }
      return r.ok !== false;
    } });
  }
  async rewind() {
    const after = S.turns.slice(S.turns.indexOf(this) + 1).filter((t) => t.status !== 'failed').length;
    const a = await ask({ title: '撤回重说', text: after > 0 ? `这一句和后面 ${after} 轮都会撤回。` : '这一句和它的回答会撤回。', buttons: [['no', '取消'], ['yes', '撤回']] });
    if (a && a.button === 'yes') act('rewind', { line: S.active, turn: this.id, text: this.said });
  }
  async forkHere() {
    const after = S.turns.slice(S.turns.indexOf(this) + 1).filter((t) => t.status !== 'failed').length;
    const text = after > 0
      ? `从这一轮之后分叉出一条新分支对话（后面的 ${after} 轮不会带过去），原来的对话不动。`
      : '复制截至这一轮的内容，开一条新的分支对话，原来的对话不动。';
    const a = await ask({ title: '从这里分叉', text, buttons: [['no', '取消'], ['yes', '分叉']] });
    if (!a || a.button !== 'yes') return;
    const r = await act('chats/fork', { line: S.active, turn: this.id });
    if (r.ok) { toast(`已分叉：${r.title}`); reloadAll(); }
  }
  /** The service asks, on the card above the box, and names the files; not about files that only go back to their places. */
  async rollBack() {
    if (this.asked) return;
    this.asked = true; // films that went to another drive take a while
    this.drawTail();
    const r = await act('rollback', { line: S.active, turn: this.id });
    this.asked = false;
    this.drawTail();
    if (r.ok) toast(r.message || '改回了');
  }
}
const waiting = new Set();
let frame = 0;
function redraw(turn) { // text arrives in small pieces: drawn at most every few frames
  waiting.add(turn);
  if (frame) return;
  frame = setTimeout(() => {
    frame = 0;
    const stick = following();
    waiting.forEach((t) => t.flush());
    waiting.clear();
    if (stick) toEnd();
  }, 60);
}

// ---------- the conversation ----------
const wrap = $('feedWrap'), feed = $('feed');
const atEnd = () => wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 90;
let stuck = true, tall = 0; // at the end when you last scrolled, and how tall the page was then
/** At the end, or only pushed from it: a request card or a taller box has just taken its room (the observer below comes after the scroll event). */
const following = () => atEnd() || (stuck && wrap.clientHeight !== tall);
function toEnd() { wrap.scrollTop = wrap.scrollHeight; stuck = true; }
new ResizeObserver(() => { tall = wrap.clientHeight; if (stuck) toEnd(); }).observe(wrap);
new ResizeObserver(() => document.documentElement.style.setProperty('--below', $('below').offsetHeight + 'px')).observe($('below')); // toasts stay clear of it
/** Change the conversation, staying at its end if you were there. */
function grow(fn) {
  const stick = following();
  fn();
  if (stick) toEnd();
  $('toEnd').hidden = atEnd();
}
const STARTS = ['查一下今天国内 AI 有什么新消息', '看看我桌面上开着哪些窗口', '这个文件夹里有什么', '帮我写一个待办清单文件'];
const MANAGER_STARTS = ['有哪些项目', '后台怎么样了'];
const isManager = (c) => !!c && c.kind === 'manager'; // after 回到总机: on the page while you are on it, never in the list
function drawHello() {
  const had = feed.querySelector('.hello');
  if (had) had.remove();
  if (S.turns.length || !S.loaded || feed.querySelector('.turn')) return;
  const works = S.providers.providers.some((p) => p.ok), manager = isManager(S.chat);
  const kids = !S.ready ? [el('h2', {}, S.problem ? '后台服务没有启动' : '正在启动…'), S.problem && el('div.bad', {}, S.problem)]
    : !works ? [el('h2', {}, '先接入一家 AI'), el('button.btn.primary', { onclick: () => openSettings('access') }, '登录或填 API key')]
      : [el('h2', {}, manager ? '要去哪个项目？' : '说吧'),
        el('div.starts', {}, ...(manager ? [] : S.shortcuts.slice(0, 6).map((s) => el('button.start', { title: s.text, onclick: () => useShortcut(s) }, el('b', {}, s.name), el('small', {}, s.text)))),
          (manager ? MANAGER_STARTS : STARTS.slice(0, Math.max(0, 4 - S.shortcuts.length))).map((s) => el('button.start', { onclick: () => send(s) }, s)))];
  feed.prepend(el('div.hello', {}, kids));
}
// Keep small bookmarks, never the old DOM or conversation text.
const bookmarks = new Map();
let navigation = 0;
function savePlace() {
  if (!S.shown || !wrap.clientHeight) return;
  const pos = { top: wrap.scrollTop, end: wrap.scrollHeight - wrap.clientHeight - wrap.scrollTop <= 2 };
  if (!pos.end && wrap.getBoundingClientRect) {
    const y = wrap.getBoundingClientRect().top, rows = feed.children;
    let lo = 0, hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (rows[mid].getBoundingClientRect().bottom <= y) lo = mid + 1;
      else hi = mid;
    }
    const row = rows[lo];
    if (row && row.dataset.turn) Object.assign(pos, { id: row.dataset.turn, offset: row.getBoundingClientRect().top - y });
  }
  bookmarks.delete(S.shown);
  bookmarks.set(S.shown, pos);
  if (bookmarks.size > 200) bookmarks.delete(bookmarks.keys().next().value);
}
async function restorePlace(line, version) {
  const pos = bookmarks.get(line);
  if (!pos || pos.end || (S.goto && S.goto.line === line)) { toEnd(); return; }
  stuck = false;
  const anchor = () => pos.id && Array.prototype.find.call(feed.children, (e) => e.dataset.turn === pos.id);
  const earlier = feed.querySelector('.earlier');
  if (pos.id && !anchor() && earlier) {
    await showEarlier(line, earlier);
    if (navigation !== version || S.shown !== line) return;
  }
  const row = anchor();
  wrap.scrollTop = row ? wrap.scrollTop + row.getBoundingClientRect().top - wrap.getBoundingClientRect().top - pos.offset : pos.top;
  stuck = wrap.scrollHeight - wrap.clientHeight - wrap.scrollTop <= 2;
  $('toEnd').hidden = atEnd();
}
function showHistory(h) {
  hideReplyButton();
  savePlace();
  const version = ++navigation;
  if (!h || h.line !== S.shown) closeFind(false);
  else if (findRoot === feed) resetFind();
  if (window.CSS && CSS.highlights) CSS.highlights.delete('found');
  const line = h ? h.line : '', were = [...feed.children];
  // what the window itself said since the last answer stays: it is in no history
  const said = line && line === S.shown ? were.slice(were.findLastIndex((e) => e.matches('.turn, .hello')) + 1) : [];
  if (line !== S.shown) {
    // The answer target belongs to the draft restored below.
    $('todos').replaceChildren(); // nor its list opened for the steps of this one
  }
  S.shown = line;
  S.turns = [];
  waiting.clear();
  S.historySeq = h ? h.seq || 0 : 0;
  S.remembered = (h && h.remembered) || [];
  if (h) {
    switchDraft(h.line);
    if (h.attachments) { S.attachments = h.attachments; drawFiles(); }
  }
  const nodes = [];
  if (h && h.earlier) nodes.push(el('button.earlier', { onclick: (e) => showEarlier(h.line, e.currentTarget) }, `前面还有 ${h.earlier} 轮`));
  const cmps = [...((h && h.compactions) || [])].sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0));
  S.compactions = cmps;
  let ci = 0;
  for (const rec of (h && h.turns) || []) {
    const ts = Number(rec.timestamp || 0);
    while (ci < cmps.length && (cmps[ci].timestamp || 0) <= ts) nodes.push(compactionNode(cmps[ci++]));
    const t = Turn.stored(rec);
    S.turns.push(t);
    nodes.push(t.el);
  }
  while (ci < cmps.length) nodes.push(compactionNode(cmps[ci++]));
  feed.replaceChildren(...nodes);
  drawTodos((h && h.todos) || {});
  drawSpent(h && h.spent);
  S.context = (h && h.context) || null;
  for (const [name, d] of h ? recent : []) if (d.line === h.line && d.seq > S.historySeq) ON[name](d); // came while it was on its way
  feed.append(...said);
  S.chat = (h && h.chat) || null;
  drawHello();
  drawTop();
  drawContext();
  drawChats();
  drawAsks();
  drawBackground();
  drawJobs();
  $('toEnd').hidden = true;
  restorePlace(line, version);
  arrive();
}
/** At the sentence you looked for, its words marked. */
async function arrive() {
  const want = S.goto, there = () => [...feed.querySelectorAll('.turn')].find((t) => t.dataset.turn === want.turn);
  if (!want || want.line !== S.shown) return;
  S.goto = null;
  const earlier = feed.querySelector('.earlier');
  if (!there() && earlier) await showEarlier(want.line, earlier);
  const turn = there();
  if (!turn) return;
  stuck = false;
  if (turn.querySelector('.cut')) turn.querySelector('.more-said').click();
  const place = markWords(turn, wordsOf(want.words || '')).map((r) => r.startContainer.parentElement).find((e) => e.offsetParent);
  (place || turn).scrollIntoView({ block: place ? 'center' : 'start' });
  $('toEnd').hidden = atEnd();
}
/** 第 3 步，共 6 步：画图: above the box, as long as there is a list; a click opens it. */
function drawTodos(d) {
  const box = $('todos'), had = box.querySelector('.todo-head'), open = !!d.now && !!had && had.getAttribute('aria-expanded') === 'true';
  const at = open ? box.querySelector('.todo-list').scrollTop : 0, on = !!had && document.activeElement === had;
  box.hidden = !d.now;
  if (!d.now) { box.replaceChildren(); return; }
  const live = d.todos.filter((t) => t.state !== 'dropped'), done = live.filter((t) => t.state === 'done').length;
  const all = stepList(d.todos), bar = el('div.todo-bar'), head = el('button.todo-head', { title: '看全部步骤', onclick: () => {
    const on = head.getAttribute('aria-expanded') !== 'true';
    head.setAttribute('aria-expanded', String(on));
    all.hidden = !on;
  } }, svg('list'), el('span', {}, d.now), svg('open'));
  head.setAttribute('aria-expanded', String(open));
  all.hidden = !open;
  bar.style.width = (100 * done) / (live.length || 1) + '%';
  box.replaceChildren(head, all, bar);
  all.scrollTop = at;
  if (on) head.focus({ preventScroll: true });
}
/** The turns of a long conversation that are kept apart. */
async function showEarlier(line, button) {
  const h = await api(`history?line=${encodeURIComponent(line)}&earlier=1`);
  if (!h.ok) toast(h.message || '没有读到');
  if (!h.ok || !button.isConnected) return;
  const tallBefore = wrap.scrollHeight;
  button.replaceWith(...h.turns.map((rec) => Turn.stored({ ...rec, old: true }).el));
  wrap.scrollTop += wrap.scrollHeight - tallBefore; // what you were looking at stays where it was
}
/** What the window says itself: after the last answer, and over the page too when that is out of sight. */
function aside(node, words) {
  const seen = atEnd() && $('settings').hidden;
  feed.append(node);
  if (!seen) toast(words);
}
let reloading = 0;
function reloadHistory(line) { // several reasons at once: one request
  if (line && line !== S.active) return;
  clearTimeout(reloading);
  reloading = setTimeout(async () => {
    const want = S.active;
    const h = await api('history?line=' + encodeURIComponent(want));
    if (h.ok && want === S.active) {
      showHistory(h);
    }
  }, 80);
}
/** The turn an event belongs to; a turn this page has not seen begin is fetched. */
function turnFor(d) {
  const t = d.turn ? S.turns.find((x) => x.id === d.turn) : S.turns[S.turns.length - 1];
  if (!t) reloadHistory(d.line);
  return t;
}

const ON = {
  turn_start(d) {
    if (S.turns.some((x) => x.id === d.turn)) return;
    S.turns.filter((x) => x.running).forEach((x) => x.end('interrupted')); // stopped, and you said the next thing before its end came
    const t = new Turn({ id: d.turn, user: d.parts.join('\n'), files: d.files, images: d.images, heard: d.heard }, true);
    S.turns.push(t);
    feed.append(t.el);
    drawHello();
    toEnd();
  },
  turn_failed(d) { const t = turnFor(d); if (t) t.end('failed', d.message); },
  thought(d) { const t = turnFor(d); if (t && t.running && !t.think(d)) reloadHistory(d.line); },
  text(d) { const t = turnFor(d); if (t) { t.writing = ''; if (!t.write(d.at, d.text || '')) reloadHistory(d.line); } },
  tool(d) { if (d.action !== undefined) return; const t = turnFor(d); if (t) { t.writing = ''; t.step({ id: d.id, name: d.name, input: d.input }); t.drawTail(); } },
  tool_result(d) { const t = turnFor(d); if (t) { t.step({ id: d.id, name: d.name, input: d.input, output: d.output, ok: d.ok !== false, duration_ms: d.duration_ms }); t.drawTail(); } },
  todos(d) { drawTodos(d); },
  diff(d) { const t = turnFor(d); if (t) t.diff(d); },
  writing(d) {
    const t = S.turns.find((x) => x.id === d.turn);
    if (!t || !t.running) return;
    t.writing = d.done ? '' : (d.label || `正在写：${toolWords(d.tool || '').name}，${d.chars || 0} 字`);
    t.drawTail();
  },
  context(d) {
    S.context = d;
    const chat = S.chats.find((x) => x.line === (d.line || S.active));
    if (chat) chat.context = d;
    drawContext();
  },
  compacted(d) {
    if (d.id && S.compactions.some((x) => x.id === d.id)) return;
    S.compactions.push(d);
    feed.append(compactionNode(d));
    if (atEnd()) toEnd();
  },
  done(d) {
    const t = turnFor(d);
    if (!t) return;
    t.finished(d.status, d.why, d.status === 'error' && !t.text.length ? d.last : '');
  },
  delivery(d) { const t = S.turns.find((x) => x.id === d.turn); if (t) t.delivered(d.note); },
  usage(d) { const t = S.turns.find((x) => x.id === d.turn); if (t) t.used.textContent = d.text; drawSpent(d.spent); },
  spent(d) { drawSpent(d.spent); },
  note(d) { aside(el('div.note', {}, d.text), d.text); },
  order(d) { feed.append(el('div.order', {}, d.text)); },
  relay(d) { const m = el('div.md'); MD.draw(m, d.text || ''); feed.append(el('div.relay', {}, el('b', {}, d.who), m)); },
};

// ---------- the list of conversations ----------
const vendorName = (id) => { const p = S.providers.providers.find((x) => x.id === id); return (p ? p.name : id || '').split('（')[0]; };
function dayOf(ts) {
  const d = new Date(ts * 1000), now = new Date(), days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 864e5);
  return days <= 0 ? '今天' : days === 1 ? '昨天' : days < 7 ? '7 天内' : '更早';
}
function timeOf(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  return dayOf(ts) === '今天' || dayOf(ts) === '昨天' ? d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) : `${d.getMonth() + 1}月${d.getDate()}日`;
}
// ---------- looking for what was said: the service finds it, the list shows it under each conversation ----------
const wordsOf = (q) => [...new Set(q.toLowerCase().split(/[\s，,、；;]+/).filter(Boolean))].slice(0, 8);
const WHO = { you: '你：', answer: '回答：', file: '文件：' };
let looking = 0;
function lookUp() {
  const q = S.query.trim();
  clearTimeout(looking);
  S.looking = q.length > 1 || /[^\x00-\x7f]/.test(q); // not for a single letter
  if (!S.looking) { S.found = null; markWords(null, []); return; }
  looking = setTimeout(async () => {
    const r = await api('chats/search', { words: q });
    if (S.query.trim() !== q) return;
    S.looking = false;
    S.found = { by: new Map((r.chats || []).map((c) => [c.line, c])), cut: r.cut };
    drawChats();
  }, 250);
}
function marked(text, words) {
  if (!words.length) return [text];
  const re = new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi');
  return text.split(re).map((s, i) => (i % 2 ? el('mark', {}, s) : s));
}
/** The words marked in what is already drawn; where they are, from the top. */
function markWords(node, words) {
  if (!window.Highlight || !CSS.highlights) return [];
  CSS.highlights.delete('found');
  if (!node || !words.length) return [];
  const ranges = [], walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const text = walk.currentNode, low = text.data.toLowerCase(), here = [];
    for (const w of words) for (let i = low.indexOf(w); i >= 0; i = low.indexOf(w, i + w.length)) here.push([i, i + w.length]);
    for (const [a, b] of here.sort((x, y) => x[0] - y[0])) { const r = new Range(); r.setStart(text, a); r.setEnd(text, b); ranges.push(r); }
  }
  if (ranges.length) CSS.highlights.set('found', new Highlight(...ranges));
  return ranges;
}
function openHit(line, turn) {
  S.goto = { line, turn, words: S.query };
  if (line === S.active) { $('app').classList.remove('peek'); arrive(); } else openChat(line);
}
const hitsOf = (c, words) => {
  const f = S.query.trim() && S.found && S.found.by.get(c.line);
  return f && f.hits.length ? el('div.hits', {}, f.hits.map((h) => el('button.hit', { onclick: () => openHit(c.line, h.turn) }, WHO[h.who], marked(h.text, words))),
    f.more > 0 && el('div.hit-more', {}, `还有 ${f.more} 处`)) : null;
};
let renaming = '';
function chatRow(c, current, words, { sub = false, orphan = false, parentTitle = '' } = {}) {
  const tip = sub && parentTitle
    ? `${c.title}\n子会话 · 属于「${parentTitle}」\n${c.cwd}`
    : `${c.title}\n${c.cwd}`;
  const subParts = [vendorName(c.provider), c.subagents > 0 ? `${c.subagents} 子智能体` : '', timeOf(c.updated_at)].filter(Boolean);
  return c.line === renaming ? renameRow(c) : el('div.chat' + (c.line === current ? '.now' : '') + (sub ? '.is-sub' : ''), { onclick: () => openChat(c.line), title: tip },
    el('button.chat-main', { 'aria-current': c.line === current ? 'true' : undefined },
      el('span.chat-name', {}, c.state === 'working' && el('i.dot.work', { title: '在做' }), c.state === 'waiting' && el('i.dot.asks-you', { title: '等你回答' }), c.task && el('i.by-clock', { title: '定时任务' }, svg('clock')),
        c.parent && el('span.sub-tag' + (orphan ? '.orphan-tag' : ''), { title: orphan ? '原父会话已删除' : (parentTitle ? `属于「${parentTitle}」` : '子会话') }, orphan ? '子·独立' : '子'),
        !c.parent && c.forked_from && el('span.sub-tag.fork-tag', { title: '分支对话' }, '分支'), el('b', {}, c.title), c.unread > 0 && el('span.count', { title: '没看的' }, String(c.unread))),
      c.state === 'working' && c.activity && el('div.chat-act', { title: c.activity }, c.activity),
      el('div.chat-sub', {}, subParts.join(' · '))),
    el('div.ops', { onclick: (e) => e.stopPropagation() }, iconBtn('pen', '改名', () => { renaming = c.line; $('chats').replaceChildren(); drawChats(); $('chats').querySelector('input').select(); }),
      c.turn_count > 0 && iconBtn('save', '导出', () => exportChat(c)),
      c.turn_count > 0 && !c.parent && iconBtn('fork', '分叉', () => forkChat(c)), iconBtn('trash', '删除', () => removeChat(c))));
}
function drawChats() {
  const box = $('chats');
  if (renaming && box.querySelector('input')) return;
  const q = S.query.trim().toLowerCase(), words = wordsOf(q);
  const all = S.chats.filter((c) => !isManager(c));
  const byId = new Map(all.map((c) => [c.line, c]));
  const matches = (c) => !q || `${c.title} ${c.cwd}`.toLowerCase().includes(q) || (S.found && S.found.by.has(c.line));
  // Group child sub-sessions strictly under their parent in stable creation order so background updates never shuffle ownership.
  const childrenOf = new Map();
  const roots = [];
  for (const c of all) {
    if (c.parent && byId.has(c.parent)) {
      if (!childrenOf.has(c.parent)) childrenOf.set(c.parent, []);
      childrenOf.get(c.parent).push(c);
    } else {
      roots.push(c);
    }
  }
  for (const kidsList of childrenOf.values()) {
    kidsList.sort((a, b) => (a.created_at || 0) - (b.created_at || 0) || String(a.line).localeCompare(String(b.line)));
  }
  const kids = [];
  let day = '';
  const current = S.opening || S.active;
  for (const c of roots) {
    const subs = childrenOf.get(c.line) || [];
    const shownSubs = q ? subs.filter((s) => matches(s) || matches(c)) : subs;
    if (q && !matches(c) && !shownSubs.length) continue;
    const d = dayOf(c.updated_at || Date.now() / 1000);
    if (d !== day) kids.push(el('div.day', {}, (day = d)));
    const isOrphan = !!c.parent && !byId.has(c.parent);
    kids.push(chatRow(c, current, words, { sub: false, orphan: isOrphan }), hitsOf(c, words));
    if (shownSubs.length) {
      kids.push(el('div.chat-children', {}, ...shownSubs.flatMap((s) => [chatRow(s, current, words, { sub: true, parentTitle: c.title }), hitsOf(s, words)])));
    }
  }
  if (q && S.looking) kids.push(el('div.none', {}, '正在找…'));
  else if (!kids.length) kids.push(el('div.none', {}, q ? '没有找到' : '还没有对话'));
  else if (q && S.found && S.found.cut) kids.push(el('div.none', {}, '更早的没有列出'));
  const top = box.scrollTop;
  box.replaceChildren(...kids.filter(Boolean));
  box.scrollTop = top;
}
async function exportChat(c) {
  const r = await act('chats/export', { line: c.line, title: c.title, cwd: c.cwd });
  if (r.ok && r.path) toast(`存好了：${r.path}`);
}
async function forkChat(c) {
  const a = await ask({ title: `分叉「${c.title}」`, text: '复制这个对话的全部内容，开一条新的分支对话，原来的对话不动。', buttons: [['no', '取消'], ['yes', '分叉']] });
  if (!a || a.button !== 'yes') return;
  const r = await act('chats/fork', { line: c.line });
  if (r.ok) { toast(`已分叉：${r.title}`); reloadAll(); }
}
function renameRow(c) {
  let over = false;
  const done = async (save) => {
    if (over) return;
    over = true;
    renaming = '';
    const title = input.value.trim();
    if (save && title && title !== c.title) { const r = await act('chats/rename', { line: c.line, title }); if (r.ok) c.title = title; }
    $('chats').replaceChildren();
    drawChats();
    drawTop();
  };
  const input = el('input.field', { value: c.title, 'aria-label': '对话名字', onblur: () => done(true), onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing) done(true); if (e.key === 'Escape') { e.stopPropagation(); done(false); } } });
  return el('div.chat', {}, input);
}
async function openChat(line) {
  $('app').classList.remove('peek');
  if (line === S.active && !S.opening) { $('box').focus(); return; }
  S.opening = line;
  drawChats();
  const r = await act('chats/select', { line });
  if (S.opening !== line) return; // another one was clicked meanwhile
  S.opening = '';
  if (r.ok) opened(r);
  else drawChats();
}
function opened(r) {
  $('app').classList.remove('peek');
  if (r.history && r.history.ok) { showHistory(r.history); }
  else reloadAll();
  $('box').focus();
}
async function newChat(extra = {}) {
  const r = await act('chats/new', { ...extra, hasDraft: !!box.value });
  if (r.ok) opened(r);
}
async function newInFolder() {
  const r = await act('pick_folder');
  if (r.ok && r.path) newChat({ cwd: r.path });
}
async function removeChat(c) {
  const busy = c.state === 'working' || c.state === 'waiting';
  let a = await ask({ title: `删除「${c.title}」`, text: (busy ? '它还在做事，会一起停下。' : '') + '对话记录找不回来。', buttons: [['no', '取消'], ['yes', busy ? '停下并删除' : '删除']] });
  if (!a || a.button !== 'yes') return;
  let r = await api('chats/delete', { line: c.line, force: busy });
  if (r.busy) { // it began meanwhile
    a = await ask({ title: `「${c.title}」还在做事`, text: '停下它并删除？', buttons: [['no', '取消'], ['yes', '停下并删除']] });
    if (!a || a.button !== 'yes') return;
    r = await api('chats/delete', { line: c.line, force: true });
  }
  if (!r.ok) toast(r.message || '没有删掉');
  else {
    bookmarks.delete(c.line);
    drafts.delete(c.line);
    if (c.line === S.active) { box.value = ''; drawReply(null); S.shown = ''; }
    reloadAll();
  }
  box.focus();
}
/** What this conversation has cost, where the price is known. */
function drawSpent(yuan) { $('spent').textContent = yuan || ''; $('spent').hidden = !yuan; }
function fmtTokens(n) {
  const v = Math.max(0, Number(n || 0));
  if (v >= 1e6) return (v / 1e6).toFixed(2).replace(/\.?0+$/, '') + 'M';
  if (v >= 1e5) return Math.round(v / 1e3) + 'K';
  if (v >= 1e3) return (v / 1e3).toFixed(1).replace(/\.0$/, '') + 'K';
  return String(v);
}
function compactionNode(c) {
  const mode = c.mode === 'auto' ? '自动' : '手动';
  const before = c.before > 0 ? fmtTokens(c.before) : '';
  const after = c.after > 0 ? `约 ${fmtTokens(c.after)}` : '已压缩';
  const span = before ? `${before} → ${after}` : after;
  const box = el('div.compact-sep');
  let detail = null;
  const toggle = c.summary ? el('button', { type: 'button', onclick: () => {
    if (!detail) { detail = el('div.compact-summary', {}, c.summary); box.append(detail); toggle.textContent = '收起摘要'; }
    else { detail.hidden = !detail.hidden; toggle.textContent = detail.hidden ? '查看摘要' : '收起摘要'; }
  } }, '查看摘要') : null;
  box.append(el('div.compact-pill', {}, `已整理上下文（${mode}）· ${span}`, toggle));
  return box;
}
const ENGINE_COMPACT_NAME = { native: 'Native 原生摘要', claude: 'Claude Code 原生 /compact', codex: 'Codex 原生压缩', acp: 'Antigravity 摘要交接' };
let compactFocusInput = '';
async function runCompact(focus) {
  const line = S.active;
  if (!line) return;
  const r = await act('chats/compact', { line, focus: String(focus || '').trim() });
  if (r.ok && S.active === line) {
    compactFocusInput = '';
    if (r.context) { S.context = r.context; drawContext(); }
    if (r.message) toast(r.message);
  }
}
function drawContext() {
  const btn = $('ctxBtn'), panel = $('ctxPanel'), c = chatHere();
  if (!c || isManager(c)) { btn.hidden = true; panel.hidden = true; S.ctxOpen = false; return; }
  const ctx = (S.context && (!S.context.line || S.context.line === c.line) ? S.context : null) || c.context || {};
  const limit = Number(ctx.limit || 0);
  if (!limit) { btn.hidden = true; panel.hidden = true; return; }
  const used = Number(ctx.used || 0), pct = Math.min(100, Number(ctx.percent || 0));
  const level = ctx.level || 'ok', busy = !!ctx.compacting;
  btn.hidden = false;
  btn.className = 'btn quiet ctx-pill' + (busy ? ' busy' : level === 'high' ? ' high' : level === 'warn' ? ' warn' : '');
  btn.setAttribute('aria-expanded', String(!!S.ctxOpen));
  const label = busy ? '整理上下文中…' : (used > 0 ? `${ctx.estimated ? '~' : ''}${fmtTokens(used)} / ${fmtTokens(limit)}` : `上下文 · ${fmtTokens(limit)}`);
  btn.title = busy ? '正在整理上下文…' : `上下文：${used.toLocaleString()} / ${limit.toLocaleString()} tokens（${pct}%）\n点击查看详情或整理上下文`;
  btn.replaceChildren(el('span', {}, label), el('span.ctx-mini', {}, el('i', { style: `width:${Math.max(used > 0 ? 3 : 0, pct)}%` })));
  panel.hidden = !S.ctxOpen;
  if (panel.hidden) return;
  const eng = ENGINE_COMPACT_NAME[ctx.engine || c.engine] || '上下文整理';
  const warnAt = Number(ctx.warn_at || 0), autoAt = Number(ctx.auto_at || 0);
  let hint = '输入 /compact [重点] 或点击下方按钮可随时整理前文，保留核心结论并释放上下文。', hintCls = '';
  if (level === 'high') {
    hint = `上下文已达高水位${autoAt ? `（≥${fmtTokens(autoAt)}）` : ''}，建议立即整理以降低延迟与断流风险。`;
    hintCls = '.high';
  } else if (level === 'warn') {
    hint = `上下文已达建议整理水位${warnAt ? `（≥${fmtTokens(warnAt)}）` : ''}，可按需整理以保持响应速度。`;
    hintCls = '.warn';
  }
  const focusEl = el('input.field', { type: 'text', value: compactFocusInput, placeholder: '保留重点（可选，例如：保留脚本路径与报错）',
    oninput: (e) => { compactFocusInput = e.target.value; },
    onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing && !busy) { e.preventDefault(); runCompact(focusEl.value); } } });
  const goBtn = el('button.btn.primary', { type: 'button', disabled: busy || c.state === 'working',
    onclick: () => runCompact(focusEl.value) }, busy ? '正在整理…' : '立即整理上下文');
  const autoCapable = (ctx.engine || c.engine) === 'acp' || (ctx.engine || c.engine) === 'native';
  const autoRow = autoCapable ? el('div.ctx-opt', {},
    el('label', {},
      el('input', { type: 'checkbox', checked: !!ctx.auto_on, onchange: async (e) => {
        const on = !!e.target.checked;
        const r = await act('chats/auto_compact', { line: c.line, on });
        if (r.ok && r.context) { S.context = r.context; drawContext(); }
      } }),
      el('span', {}, autoAt ? `超过 ${fmtTokens(autoAt)} 时空闲自动整理` : '高水位自动整理')),
    ctx.compacted > 0 && el('span', {}, `本对话已整理 ${ctx.compacted} 次`))
    : (ctx.compacted > 0 ? el('div.ctx-opt', {}, el('span', {}, `本对话已整理 ${ctx.compacted} 次`)) : null);
  panel.replaceChildren(
    el('div.bg-head', {},
      el('strong', {}, '上下文窗口'),
      el('span.bg-summary', {}, `${eng}${ctx.estimated ? ' · 估算' : ''}`),
      iconBtn('x', '收起', () => { S.ctxOpen = false; drawContext(); })),
    el('div.ctx-meter', {},
      el('div.ctx-meter-top', {},
        el('b', {}, `${ctx.estimated && used > 0 ? '约 ' : ''}${used.toLocaleString()} / ${limit.toLocaleString()} tokens`),
        el('span', {}, `${pct}%`)),
      el('div.ctx-track' + (level === 'high' ? '.high' : level === 'warn' ? '.warn' : ''), {},
        el('i', { style: `width:${pct}%` })),
      el('div.ctx-hint' + hintCls, {}, hint)),
    el('div.ctx-actions', {}, focusEl, goBtn),
    autoRow);
}
const chatHere = () => S.chats.find((x) => x.line === S.active) || S.chat;
function drawTop() {
  const c = chatHere(), plan = !!(c && c.planning);
  button('plan', 'list', '先出方案', plan ? 'on' : '', plan ? '先出方案：开' : '先出方案：关', plan);
  $('plan').hidden = !c || isManager(c);
  $('chatTitle').textContent = c ? c.title + (c.bypass ? ' · Bypass' : '') : '';
  $('boardBtn').hidden = $('model').hidden = isManager(c);
  const cwd = $('cwd');
  cwd.hidden = isManager(c) || !(c && c.cwd);
  if (c && c.cwd) { cwd.textContent = baseName(c.cwd); cwd.title = `打开文件夹：${c.cwd}`; }
  drawModels(c);
  drawDepth(c);
  drawContext();
  document.title = c && c.title ? `${c.title} · voice-claude` : 'voice-claude';
}
const picking = {}; // 'model' or 'depth' -> {line, value}: picked, and on its way
const pickedIn = (id) => (picking[id] && picking[id].line === S.active ? picking[id].value : '');
function drawModels(c) {
  const sel = $('model'), picked = pickedIn('model');
  if (document.activeElement === sel) return;
  sel.replaceChildren();
  sel.disabled = !S.ready;
  let found = false;
  for (const p of byVendor()) {
    const g = el('optgroup', { label: p.name.split('（')[0] });
    if (!p.ok) { g.append(el('option', { value: 'access|' + p.id }, '接入…')); sel.append(g); continue; }
    const now = c && c.provider === p.id ? c.model || p.model : '';
    const ids = [...new Set([...Object.values(p.model_ids || {}), now].filter(Boolean))];
    if (!ids.length) ids.push('');
    for (const id of ids) {
      const on = picked ? picked === `${p.id}|${id}` : !!c && c.provider === p.id && (id === now || ids.length === 1);
      found = found || on;
      g.append(el('option', { value: `${p.id}|${id}`, selected: on }, id || p.name));
    }
    sel.append(g);
  }
  if (!found) sel.prepend(el('option', { value: '', selected: true, disabled: true }, '选模型'));
}
/** How deep it thinks here; nothing to pick where the model takes no such thing. */
function drawDepth(c) {
  const sel = $('depth'), some = (c && c.efforts) || [], now = pickedIn('depth') || (c && c.effort);
  if (document.activeElement === sel) return; // it may be open; when you leave it, it is drawn again
  sel.hidden = !some.length;
  sel.disabled = !S.ready;
  sel.replaceChildren(...some.map(([k, name]) => el('option', { value: k, selected: k === now }, k === 'off' ? name : `思考：${name}`)));
  if (some.length && !some.some(([k]) => k === now)) sel.prepend(el('option', { value: '', selected: true, disabled: true }, '思考深浅'));
}
const byVendor = () => { const order = ['deepseek', 'kimi', 'claude', 'openai', 'gemini', 'antigravity']; return [...S.providers.providers].sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id)); };

// ---------- the text box ----------
const box = $('box');
function fitBox() { box.style.height = 'auto'; box.style.height = Math.min(box.scrollHeight, innerHeight * 0.4) + 'px'; }
let hadText = false; // before the last change of the box
let anew = true; // nothing is in it that you had said before: that would be corrected now
// Keep only plain text with the draft. Never retain the Range or a previous page's DOM.
const replyButton = $('replySelection'), replyPreview = $('replyPreview');
let reply = null;
const REPLY_LIMIT = 8192;
function replyMessage(ref, body) {
  return '引用' + ref.from + '\n> ' + ref.text.replaceAll('\n', '\n> ') + '\n\n' + (body.trim() || '看附件。');
}
function splitReply(message) {
  const head = /^引用(助手的回答|我的消息)\n> /.exec(message);
  if (!head) return null;
  const end = message.indexOf('\n\n', head[0].length);
  if (end < 0 || end > 3 * REPLY_LIMIT + head[0].length) return null;
  const lines = message.slice(head[0].length, end).split('\n');
  if (lines.slice(1).some((s) => !s.startsWith('> '))) return null;
  const text = lines.map((s, i) => i ? s.slice(2) : s).join('\n');
  if (!text || text.length > REPLY_LIMIT) return null;
  return { ref: { from: head[1], text }, body: message.slice(end + 2) };
}
function drawReply(ref) {
  reply = ref || null;
  replyPreview.hidden = !reply;
  replyPreview.replaceChildren();
  if (reply) {
    const remove = iconBtn('x', '取消引用', () => { drawReply(null); box.focus(); });
    replyPreview.append(el('div.reply-content', {}, el('strong', {}, '回复 · ' + ref.from),
      el('div.reply-excerpt', {}, ref.text)), remove);
  }
}
function hideReplyButton() { replyButton.hidden = true; }
function replySource(selection) {
  if (!selection || selection.rangeCount !== 1 || selection.isCollapsed || question || S.page ||
      !S.shown || S.shown !== S.active || S.opening || selection.getRangeAt(0) === selectionRange) return null;
  const area = (node) => {
    const e = node.closest ? node : node.parentElement;
    if (!e || !feed.contains(e) || e.closest('button, input, textarea, .block-head')) return null;
    const part = e.closest('.md, .bubble');
    return part && part.closest('.turn') && (part.matches('.bubble') || part.parentElement.matches('.body')) ? part : null;
  };
  const first = area(selection.anchorNode);
  if (!first || first !== area(selection.focusNode)) return null;
  return first.matches('.bubble') ? '我的消息' : '助手的回答';
}
function offerReply(event) {
  hideReplyButton();
  const selection = window.getSelection();
  if (!replySource(selection)) return;
  let x = event.clientX, y = event.clientY;
  if (x === undefined) {
    const edge = selection.getRangeAt(0).cloneRange();
    edge.collapse(false);
    const rect = edge.getBoundingClientRect();
    x = rect.right; y = rect.top;
  }
  replyButton.hidden = false;
  const w = replyButton.offsetWidth, h = replyButton.offsetHeight;
  replyButton.style.left = Math.max(6, Math.min(innerWidth - w - 6, x - w / 2)) + 'px';
  replyButton.style.top = Math.max(6, Math.min(innerHeight - h - 6, y > h + 18 ? y - h - 16 : y + 18)) + 'px';
}
replyButton.prepend(svg('back'));
replyButton.addEventListener('mousedown', (e) => e.preventDefault()); // keep the selection until click
replyButton.onclick = () => {
  hideReplyButton();
  const selection = window.getSelection(), from = replySource(selection);
  if (!from) return;
  const range = selection.getRangeAt(0);
  if (range.startContainer === range.endContainer && range.endOffset - range.startOffset > REPLY_LIMIT) {
    toast('选中的文字太长，请分段引用。'); return;
  }
  const text = selection.toString().replace(/\r\n?/g, '\n');
  if (text.length > REPLY_LIMIT) { toast('选中的文字太长，请分段引用。'); return; }
  if (!text.trim()) return;
  selection.removeAllRanges();
  drawReply({ from, text });
  box.focus({ preventScroll: true });
};
document.addEventListener('mousedown', (e) => { if (!replyButton.contains(e.target)) hideReplyButton(); });
document.addEventListener('mouseup', (e) => {
  if (e.button === 0 && !replyButton.contains(e.target) && feed.contains(e.target)) offerReply(e);
});
document.addEventListener('keyup', (e) => {
  if (e.shiftKey && /^(Arrow|Home|End|Page)/.test(e.key)) offerReply(e);
});
document.addEventListener('selectionchange', () => {
  if (!replyButton.hidden && !replySource(window.getSelection())) hideReplyButton();
});
document.addEventListener('scroll', hideReplyButton, true);
addEventListener('resize', hideReplyButton);

const drafts = new Map();
function switchDraft(line) {
  if (line === S.active) return;
  hideReplyButton();
  if (box.value || reply) drafts.set(S.active, { text: box.value, reply, answering: S.answering, anew, blank,
    start: box.selectionStart, end: box.selectionEnd });
  else drafts.delete(S.active);
  const d = drafts.get(line) || {};
  drafts.delete(line);
  S.active = line;
  S.attachments = [];
  drawReply(d.reply);
  box.value = d.text || '';
  S.answering = S.asks.some((a) => a.id === d.answering) ? d.answering : '';
  hadText = !!box.value;
  anew = d.anew !== false;
  blank = d.blank || null;
  box.setSelectionRange(d.start ?? box.value.length, d.end ?? box.value.length);
  leaveQuick(); fitBox(); drawFiles(); drawSend();
}
function restoreDraft(line, text, back = true) {
  const old = drafts.get(line) || {};
  const quoted = splitReply(text);
  if (line === S.active) {
    if (quoted && !reply) { drawReply(quoted.ref); text = quoted.body; }
    return setBox(text, back);
  }
  if (quoted && !old.reply) { old.reply = quoted.ref; text = quoted.body; }
  drafts.set(line, { ...old, text: old.text ? text + '\n' + old.text : text, anew: !back && old.anew !== false });
}
function setBox(text, back = false) { box.value = box.value.trim() ? `${text}\n${box.value}` : text; hadText = !!box.value; if (back) anew = false; fitBox(); drawSend(); box.focus(); }
function drawSend() {
  const b = $('send'), empty = !box.value.trim() && !S.attachments.length, stop = empty && S.voice.busy;
  b.className = 'send' + (stop ? ' stop' : '');
  b.title = stop ? '停下（Esc）' : S.voice.busy ? '排队（Enter）' : '发送（Enter）';
  b.setAttribute('aria-label', b.title);
  b.disabled = !stop && (empty || !S.ready);
  b.replaceChildren(svg(stop ? 'stop' : 'send'));
}
let sending = false;
async function send(text) {
  const mine = text === undefined;
  if (sending || (mine && !box.value.trim() && !S.attachments.length)) return;
  const ctx = S.context && (!S.context.line || S.context.line === S.active) ? S.context : chatHere()?.context;
  if (mine && ctx?.compacting && !S.answering) {
    toast('正在整理上下文，草稿已保留。整理完成后可发送。');
    return;
  }
  const kept = mine && S.shortcuts.find((s) => s.name === box.value.trim() && unfinished(s.text));
  if (kept) { box.value = ''; useShortcut(kept); return; }
  const compactMatch = mine && !S.attachments.length && !reply && box.value.trim().match(/^\/compact(?:\s+(.*))?$/i);
  if (compactMatch) {
    box.value = ''; S.answering = ''; hadText = false; anew = true; fitBox(); drawSend();
    runCompact(compactMatch[1] || '');
    return;
  }
  sending = true;
  if (mine) fillSame();
  const ref = mine && reply;
  const said = ref ? replyMessage(ref, box.value) : mine ? box.value : text;
  // A quoted follow-up belongs to the chat, never to a pending approval or a speech correction.
  const answering = mine && !ref ? S.answering : '', fresh = !mine || !!ref || anew;
  if (ref) drawReply(null);
  if (mine) { box.value = ''; S.answering = ''; hadText = false; anew = true; fitBox(); drawSend(); } // what you type meanwhile is the next message
  const line = S.active;
  const r = await act('send', { text: said, line, answering, anew: fresh });
  sending = false;
  if (r.ok && line === S.active) toEnd();
  else if (!r.ok && mine) restoreDraft(line, said, !fresh);
}
box.addEventListener('input', () => {
  if (!box.value) { S.answering = ''; anew = true; } else if (!hadText) S.answering = (frontAsk() || {}).id || ''; // begun while the question was on the page
  if (!hadText && slashed() !== null) openQuick(true);
  hadText = !!box.value;
  fitBox();
  drawSend();
  drawQuick();
});
box.addEventListener('keydown', (e) => {
  if (e.isComposing || e.keyCode === 229) return;
  if (quickKey(e)) e.preventDefault();
  else if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  else if (e.key === 'Tab' && !e.shiftKey && nextBlank(box.selectionEnd)) e.preventDefault();
});
box.addEventListener('paste', (e) => {
  const d = e.clipboardData;
  if (d && !d.types.includes('text/plain') && [...d.items].some((i) => i.kind === 'file')) { e.preventDefault(); act('attach/clipboard'); }
});
$('send').onclick = () => { $('send').classList.contains('stop') ? act('stop') : send(); box.focus(); };

function drawFiles() {
  const f = $('files');
  f.hidden = !S.attachments.length;
  f.replaceChildren(...S.attachments.map((a) => {
    const isImg = MD.isLocalImage(a.path || a.name);
    const chip = el('span.file' + (isImg ? '.is-img.img-item' : ''), { title: a.path, ...(isImg ? { 'data-img-path': a.path, 'data-img-name': a.name } : {}) },
      isImg && el('button.file-pv', { type: 'button', title: '点击预览：' + a.name, onclick: () => openImage(a.path, a.name, chip) },
        el('img.file-thumb', { src: imageUrl(a.path), alt: a.name, loading: 'lazy' })),
      el('span', { onclick: isImg ? () => openImage(a.path, a.name, chip) : null }, a.name),
      iconBtn('x', '去掉', () => act('attach/remove', { path: a.path })));
    return chip;
  }));
  drawSend();
}
let dragging = 0;
const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
addEventListener('dragenter', (e) => { if (hasFiles(e)) { dragging++; $('drop').hidden = false; } });
addEventListener('dragleave', (e) => { if (hasFiles(e) && --dragging <= 0) { dragging = 0; $('drop').hidden = true; } });
addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
addEventListener('drop', (e) => { dragging = 0; $('drop').hidden = true; if (hasFiles(e)) e.preventDefault(); }); // their paths come through pywebview (workbench.py)

// ---------- 常用语: what you ask for again and again, kept whole under a name (shortcuts.py) ----------
const BLANK = /【[^【】\n]*】/;
let blank = null; // the one you are filling in: what stands before and after it
/** What you put in for 【哪个月】 also goes where it comes up again. */
function fillSame() {
  const b = blank, v = box.value;
  blank = null;
  if (!b || v.length <= b.before.length + b.after.length || !v.startsWith(b.before) || !v.endsWith(b.after)) return;
  const end = v.length - b.after.length, put = v.slice(b.before.length, end);
  if (put === b.is || !b.after.includes(b.is)) return;
  box.value = b.before + put + b.after.replaceAll(b.is, () => put);
  box.setSelectionRange(end, end);
}
/** The next 【…】 of what is in the box, selected: what you type takes its place. */
function nextBlank(from) {
  fillSame();
  const m = box.value.slice(from).match(BLANK);
  if (!m) return false;
  const at = from + m.index, end = at + m[0].length;
  blank = { is: m[0], before: box.value.slice(0, at), after: box.value.slice(end) };
  box.setSelectionRange(at, end);
  return true;
}
const unfinished = (text) => BLANK.test(text) || /[：:]$/.test(text);
/** Goes out at once; one with something to fill in goes into the box first. */
function useShortcut(s) {
  closeQuick();
  if (!unfinished(s.text)) { send(s.text); box.focus(); return; }
  setBox(s.text);
  if (!nextBlank(0)) box.setSelectionRange(s.text.length, s.text.length);
}
const pinyin = new Intl.Collator('zh-CN-u-co-pinyin'), LETTERS = 'abcdefghjklmnopqrstwxyz', FIRST_OF = [...'阿八嚓哒婀发旮哈丌咔垃妈拿噢趴七然仨他挖夕丫匝'];
/** 周报 -> zb, by where the browser sorts each character. */
const initials = (s) => [...s.toLowerCase()].map((c) => (/[\u4e00-\u9fff]/.test(c) ? LETTERS[Math.max(0, FIRST_OF.findLastIndex((f) => pinyin.compare(f, c) <= 0))] : c)).join('');
const quick = { box: $('quick'), typed: false, at: 0, rows: [] }; // typed: it follows the / in the box
/** What is typed after a / (、 on a Chinese keyboard) at the beginning of the box, else null. */
const slashed = () => (/^[/／、][^\n]{0,20}$/.test(box.value) ? box.value.slice(1).trim().toLowerCase() : null);
function openQuick(typed) { Object.assign(quick, { typed, at: 0, open: true }); drawQuick(); }
function closeQuick() {
  if (quick.typed && slashed() !== null) { box.value = ''; hadText = false; S.answering = ''; fitBox(); drawSend(); }
  leaveQuick();
}
function leaveQuick() { quick.open = false; quick.box.hidden = true; $('quickBtn').setAttribute('aria-expanded', 'false'); }
function drawQuick() {
  if (!quick.open) return;
  const words = quick.typed ? slashed() : '';
  if (words === null) { leaveQuick(); return; }
  const by = words.replace(/['’\s]/g, ''); // a pinyin that is still being typed: z'b
  const found = S.shortcuts.filter((s) => !words || s.name.toLowerCase().includes(words) || initials(s.name).includes(by) || (words.length > 1 && s.text.toLowerCase().includes(words)));
  quick.rows = [...found.map((s) => ({ s, go: () => useShortcut(s) })), ...(words ? [] : [{ go: () => { closeQuick(); editShortcut({ name: '', text: '' }); } }])];
  quick.at = Math.min(quick.at, Math.max(0, quick.rows.length - 1));
  quick.box.replaceChildren(...quick.rows.map(({ s, go }, i) => el('div.quick-row' + (i === quick.at ? '.now' : ''), { role: 'option', 'aria-selected': String(i === quick.at) },
    el('button.quick-main', { tabIndex: -1, title: s && s.text, onclick: go }, ...(s ? [el('b', {}, s.name), el('span', {}, s.text.slice(0, 300))] : [svg('plus'), '新的常用语'])),
    s && el('button.icon-btn', { tabIndex: -1, title: '改', 'aria-label': `改「${s.name}」`, onclick: () => { closeQuick(); editShortcut(s, s.name); } }, svg('pen')))));
  quick.box.hidden = !quick.rows.length; // /mnt/c is no name of one
  $('quickBtn').setAttribute('aria-expanded', String(!quick.box.hidden));
  const now = quick.box.children[quick.at];
  if (now) now.scrollIntoView({ block: 'nearest' });
}
/** True: the key was for the menu. */
function quickKey(e) {
  if (!quick.open || quick.box.hidden || e.ctrlKey || e.altKey || e.shiftKey) return false;
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (step) { quick.at = (quick.at + step + quick.rows.length) % quick.rows.length; drawQuick(); return true; }
  if (e.key !== 'Enter' && e.key !== 'Tab') return false;
  quick.rows[quick.at].go();
  return true;
}
quick.box.addEventListener('mousedown', (e) => e.preventDefault()); // the box keeps the keys
addEventListener('mousedown', (e) => { if (quick.open && !e.target.closest('#quick, #quickBtn, #box')) leaveQuick(); });
/** was: the name of the one that is changed; without it, a new one. */
async function editShortcut(s, was) {
  const save = () => $('dialogPanel').querySelector('.row button:last-child').click();
  const name = el('input.field', { value: s.name, maxLength: 20, onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); if (text.value.trim()) save(); else text.focus(); } } });
  const text = el('textarea.field', { value: s.text, rows: 8, maxLength: 4000, placeholder: '每次不同的写成【哪个月】', onkeydown: (e) => { if (e.key === 'Enter' && e.ctrlKey) save(); } });
  const a = await ask({ title: was ? '改常用语' : '新的常用语', body: el('div.form', {}, el('label', {}, '名字', name), el('label', {}, '内容', text)), first: name,
    buttons: [was && ['drop', '删除'], ['no', '取消'], ['yes', '保存']].filter(Boolean),
    before: async (b) => b !== 'yes' || (await act('shortcuts/save', { name: name.value, text: text.value, was: was || '' })).ok !== false });
  if (!a || a.button !== 'drop') return;
  const sure = await ask({ title: `删除「${was}」`, buttons: [['no', '取消'], ['yes', '删除']] });
  if (sure && sure.button === 'yes') act('shortcuts/drop', { name: was });
}

// ---------- voice, queue, request ----------
const button = (id, icon, word, cls, title, pressed) => {
  const b = $(id);
  b.className = 'btn quiet' + (cls ? ' ' + cls : '');
  b.title = title || word;
  b.setAttribute('aria-label', word);
  if (pressed !== undefined) b.setAttribute('aria-pressed', String(pressed));
  b.replaceChildren(svg(icon), el('span.word', {}, word));
};
function drawVoice() {
  const v = S.voice, off = v.loading ? '正在加载语音模型' : v.ready ? '' : `语音没有加载${v.problem ? '：' + v.problem : ''}`;
  const rec = v.key === 'recording';
  button('talk', 'mic', rec ? '说完了' : '说话', rec ? 'rec' : '', off || (rec ? '发出去' : `说话（按 ${S.keys.talk || ''}）`));
  button('conv', 'talk', '连续对话', v.conversation ? 'live' : '', off || `连续对话（双击 ${S.keys.talk || ''}）`, !!v.conversation);
  button('mute', v.muted ? 'mute' : 'mic', v.muted ? '已静音' : '静音', v.muted ? 'off' : '', off || (v.muted ? '打开麦克风' : '关掉麦克风'), !!v.muted);
  $('mute').hidden = !v.conversation && !v.muted;
  button('aloud', v.read_aloud ? 'aloud' : 'quiet', v.read_aloud ? '朗读' : '不朗读', v.read_aloud ? 'on' : '', v.read_aloud ? '回答念出来：开' : '回答念出来：关', !!v.read_aloud);
  for (const id of ['talk', 'conv', 'mute']) $(id).disabled = !v.ready;
  const s = $('status');
  s.textContent = v.gone ? '后台服务断开' : v.loading && v.key === 'idle' ? '正在加载语音模型' : !v.ready && !v.loading && v.problem && v.key === 'idle' ? '语音没有加载' : v.text || '';
  s.title = off || v.text || '';
  s.className = 'status' + (/^(disconnected|failed|estopped)$/.test(v.key) || v.gone ? ' bad-word' : '');
  const lit = v.ready && ['recording', 'listening', 'you_talking', 'you_stopped'].includes(v.key);
  $('level').hidden = !lit;
  const q = $('queue');
  q.hidden = !(v.queue || []).length;
  q.replaceChildren(...(v.queue || []).map((t) => el('div.queued', {}, el('em', {}, '排队'), el('span', { title: t }, t),
    el('button.icon-btn.send-now', { title: '立刻发送', 'aria-label': '立刻发送', onclick: () => act('queue/send', { line: S.active, text: t }) }, svg('send')),
    iconBtn('pen', '拿回来改', async () => { const line = S.active, r = await act('queue/drop', { line, text: t, back: true }); if (r.ok) restoreDraft(line, r.text); }),
    iconBtn('x', '不发了', () => act('queue/drop', { text: t })))));
  gone(v.gone ? `后台服务断开了：${v.gone}` : '');
  drawSend();
  drawAsks();
}

// ---------- what waits for your answer ----------
const ANSWERS = { rewind_files: ['不改', '改回去'], stop_jobs: ['不停', '停掉'], shutdown: ['不关', '关掉'], switch_to: ['不接', '接过去'], delete_files: ['不删', '删除'], fix_word: ['不改', '都改'] };
const askCards = new Map(); // a question's id -> its card
const TOO_SOON = 600; // ms: a click on a yes that comes so soon after the cards have moved was meant for what was there before, as the second of two
let cardsMoved = 0, cardsShown = '';
const isHere = (a) => !a.line || a.line === S.active;
const frontAsk = () => S.asks.find((a) => isHere(a) && a.id === S.voice.hears) || S.asks.find(isHere);
/** The card of a question: {el, from, hears, heard, bar}. What you write into it stays while others come and go. */
function askCard(a) {
  const give = (d) => act('answer', { id: a.id, ...d }), detail = (a.detail || '').trim();
  const yes = (d) => { if (Date.now() - cardsMoved > TOO_SOON) give({ yes: true, ...d }); };
  const field = (words, send) => el('input.field', { placeholder: words, 'aria-label': words, onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing) send(); } });
  const btn = (word, onclick, cls = '') => el('button.btn' + cls, { onclick }, word);
  const c = { from: el('button.from', { onclick: () => openChat(a.line) }), hears: el('span.hears', {}, '在听'), heard: el('div.heard', { hidden: true }), bar: el('i.bar') };
  const kids = [];
  const rows = (word, hint, yes, ...buttons) => { // the buttons; the first one puts a field for words in their place
    const send = () => give({ yes, text: other.value }), other = field(hint, send);
    const first = el('div.row', {}, word && btn(word, () => { first.hidden = true; second.hidden = false; other.focus(); }, '.quiet'), el('span.grow'), ...buttons);
    const second = el('div.row', { hidden: true }, other, btn('返回', () => { first.hidden = false; second.hidden = true; }), btn('发送', send, '.primary'));
    return [first, second];
  };
  if (a.action === 'plan') {
    kids.push(planBox(detail), ...rows('改一改', '改哪里', true, btn('算了', () => give({ yes: true, text: '算了' })), btn('就这么做', () => yes({ text: '就这么做' }), '.primary')));
  } else if (a.kind === 'approve') {
    const words = a.action === 'rewind_files' && !a.question.includes('改回') ? ['不动', '放回去'] : ANSWERS[a.action] || ['不允许', '允许'];
    const [other, hint] = LISTS.includes(a.action) ? ['改一改', '改哪里'] : [!ANSWERS[a.action] && '换个做法', '换成怎么做'];
    kids.push(...rows(other, hint, false, btn(words[0], () => give({ yes: false })),
      a.always && btn(a.always, () => yes({ always: true })), btn(words[1], () => yes(), '.primary')));
  } else {
    const picked = new Set(), send = () => give({ yes: true, text: own.value, picked: [...picked] });
    const own = field(a.options.length ? '别的回答' : '回答', send);
    kids.push(...a.options.map((o, i) => {
      const [, name, more] = o.match(/^([^：:]{1,60})[：:]\s*(.+)$/s) || [o, o, ''];
      const b = el('button.option', { onclick: () => {
        if (!a.many) { yes({ picked: [i] }); return; }
        if (!picked.delete(i)) picked.add(i);
        b.setAttribute('aria-pressed', String(picked.has(i)));
      } }, el('i', {}, String(i + 1)), el('span', {}, el('b', {}, name), more && el('small', {}, more)));
      if (a.many) b.setAttribute('aria-pressed', 'false');
      return b;
    }), el('div.row', {}, own, btn('跳过', () => give({ yes: false })), btn('回答', send, '.primary')));
  }
  const [, above, change] = a.action === 'plan' ? [] : detail.match(/^([^]*?)\n?(--- .*\n\+\+\+ [^]*)$/) || [0, detail, ''];
  c.el = el('section.ask', {}, el('div.top', {}, c.from, c.hears), el('b', {}, a.question), above && !a.question.includes(above) && el('pre', {}, above),
    change && diffLines(change), ...kids, c.heard, a.seconds > 0 && c.bar);
  return c;
}
let askTimer = 0;
function drawAsks() {
  const box2 = $('asks'), typing = box2.contains(document.activeElement) && document.activeElement;
  const list = [...S.asks].sort((a, b) => isHere(b) - isHere(a)); // the ones of the conversation in front first
  const shown = list.map((a) => a.id).join();
  if (shown !== cardsShown) { cardsShown = shown; cardsMoved = Date.now(); }
  for (const id of askCards.keys()) if (!list.some((a) => a.id === id)) askCards.delete(id);
  const cards = list.map((a) => {
    if (!askCards.has(a.id)) askCards.set(a.id, askCard(a));
    const c = askCards.get(a.id), chat = !isHere(a) && S.chats.find((x) => x.line === a.line);
    c.from.hidden = isHere(a);
    c.from.textContent = chat ? chat.title : '别的对话';
    c.hears.hidden = S.voice.hears !== a.id;
    c.el.firstElementChild.hidden = c.from.hidden && c.hears.hidden;
    return c.el;
  });
  if (cards.length !== box2.children.length || cards.some((e, i) => box2.children[i] !== e)) {
    box2.replaceChildren(...cards);
    if (typing) (typing.isConnected ? typing : box).focus(); // it went away with its card: type on in the box
  }
  box2.hidden = !list.length;
  const limited = list.filter((a) => a.seconds > 0), a = frontAsk();
  box2.classList.toggle('limited', limited.length > 0);
  box.placeholder = !a ? '发消息' : a.action === 'plan' ? '就这么做，还是改哪里？' : LISTS.includes(a.action) ? '可以，还是改哪里？' : a.kind === 'approve' ? '可以，还是不行？' : '回答';
  clearInterval(askTimer);
  const tick = () => limited.forEach((x) => { askCards.get(x.id).bar.style.width = Math.max(0, Math.min(100, (x.until - Date.now() / 1000) / x.seconds * 100)) + '%'; });
  tick();
  if (limited.length) askTimer = setInterval(tick, 500);
}
let bgAt = Date.now();
function bgElapsed(sec, busy = true) {
  const base = Number(sec) || 0;
  if (!busy) return base;
  return base + Math.max(0, Math.floor((Date.now() - bgAt) / 1000));
}
function bgMetaNode(parts, elapsedSec, busy) {
  const sep = parts.filter(Boolean).length ? ' · ' : '';
  const span = el('span.bg-meta', {}, parts.filter(Boolean).join(' · '));
  if (busy || elapsedSec > 0) {
    const sec = bgElapsed(elapsedSec, busy);
    const t = el('span.bg-elapsed' + (busy ? '.is-busy' : ''), { 'data-base': String(Number(elapsedSec) || 0), 'data-sep': sep },
      sec > 0 ? sep + lasted(sec) : '');
    span.append(t);
  }
  return span;
}
function tickBackground() {
  if (!S.bgOpen) return;
  const panel = $('bgPanel');
  if (!panel || panel.hidden) return;
  panel.querySelectorAll('.bg-elapsed.is-busy').forEach((node) => {
    const sec = bgElapsed(Number(node.getAttribute('data-base') || 0), true);
    const sep = node.getAttribute('data-sep') || '';
    node.textContent = sec > 0 ? sep + lasted(sec) : '';
  });
}
function syncChatsFromBg(bg) {
  if (!bg || !Array.isArray(S.chats) || !S.chats.length) return;
  const byLine = new Map((bg.running_chats || []).map((c) => [c.line, c]));
  const subCounts = new Map();
  for (const s of bg.subagents || []) {
    if (s.parent) subCounts.set(s.parent, (subCounts.get(s.parent) || 0) + 1);
  }
  let changed = false;
  for (const c of S.chats) {
    const live = byLine.get(c.line);
    const act = live ? (live.activity || '') : '';
    const subs = Math.max(live ? (live.subagents || 0) : 0, subCounts.get(c.line) || 0);
    if ((c.activity || '') !== act || (c.subagents || 0) !== subs) {
      c.activity = act;
      c.subagents = subs;
      changed = true;
    }
  }
  if (changed) drawChats();
}
function bgState() {
  const bg = S.background || {};
  const runningChats = (bg.running_chats || []).filter((c) => c.line !== S.active && !c.is_sub);
  const subagents = bg.subagents || [];
  const activeSubs = bg.active_subagents ?? subagents.filter((s) => s.busy || s.state === 'working' || s.state === 'waiting' || s.state === 'starting').length;
  const totalSubs = bg.total_subagents ?? subagents.length;
  const jobs = Array.isArray(bg.jobs) ? bg.jobs : (S.jobs || []);
  const runningTotal = runningChats.length + jobs.length + activeSubs;
  return { runningChats, subagents, activeSubs, totalSubs, jobs, runningTotal, any: runningTotal > 0 || totalSubs > 0 };
}
function drawBackground() {
  const { runningChats, subagents, activeSubs, totalSubs, jobs, runningTotal, any } = bgState();
  const pill = $('bgPill'), panel = $('bgPanel');
  pill.hidden = !any;
  pill.classList.toggle('live', runningTotal > 0);
  if (!any) { S.bgOpen = false; }
  pill.setAttribute('aria-expanded', String(!!S.bgOpen));
  if (any) {
    const bgWork = runningChats.length + jobs.length;
    const label = bgWork && totalSubs
      ? `后台 ${bgWork} · 子智能体 ${activeSubs}/${totalSubs}`
      : totalSubs
        ? (activeSubs > 0 ? `子智能体 ${activeSubs}/${totalSubs} 运行中` : `子智能体 ${totalSubs} 待命`)
        : `后台在跑 ${bgWork}`;
    pill.replaceChildren(el('i.dot' + (runningTotal > 0 ? '.work' : '.idle')), el('span', {}, label));
  }
  panel.hidden = !S.bgOpen || !any;
  if (panel.hidden) return;
  const head = el('div.bg-head', {},
    el('strong', {}, '后台运行与子智能体'),
    el('span.bg-summary', {}, `运行中 ${runningTotal} · 已部署子智能体 ${totalSubs}（活跃 ${activeSubs}）`),
    iconBtn('x', '收起', () => { S.bgOpen = false; drawBackground(); drawJobs(); }));
  const sections = [head];
  if (subagents.length) {
    const groups = new Map();
    for (const s of subagents) {
      const pk = s.parent || '__none__';
      if (!groups.has(pk)) groups.set(pk, { title: s.parent_title || s.parent || '其他', items: [] });
      groups.get(pk).items.push(s);
    }
    const showGroupHead = groups.size > 1 || [...groups.keys()][0] !== '__none__';
    const subNodes = [];
    for (const [, g] of groups) {
      if (showGroupHead) subNodes.push(el('div.bg-group-head', {}, `所属：${g.title}`));
      for (const s of g.items) {
        const dotCls = s.waiting_parent || s.state === 'waiting' ? '.asks-you' : (s.busy || s.state === 'working' ? '.work' : '.idle');
        const kindTag = s.kind === 'native' ? '内置子智能体' : '子会话';
        const meta = bgMetaNode([kindTag, s.queued > 0 ? `排队 ${s.queued}` : '', vendorName(s.provider), s.model || ''], s.elapsed, !!(s.busy || s.state === 'working'));
        const jump = () => { S.bgOpen = false; drawBackground(); drawJobs(); openChat(s.line); };
        subNodes.push(el('div.bg-row', {},
          el('button.bg-main', { type: 'button', onclick: jump },
            el('div.bg-row-top', {}, el('i.dot' + dotCls), el('b', {}, s.title || s.id), meta),
            el('div.bg-act', { title: s.activity || '' }, s.waiting_parent ? '等待父会话回复…' : (s.activity || (s.busy ? '运行中…' : '空闲待命')))),
          el('div.bg-ops', {},
            s.kind === 'sub_chat' && s.busy && el('button.act', { type: 'button', onclick: (e) => { (e.currentTarget || e.target).disabled = true; act('chats/stop', { line: s.line }); } }, '停止'),
            s.kind === 'sub_chat' && s.line !== S.active && el('button.act', { type: 'button', title: '关闭进程释放内存（保留记录）', onclick: (e) => { (e.currentTarget || e.target).disabled = true; act('chats/stop', { line: s.line, close: true }); } }, '释放'))));
      }
    }
    sections.push(el('div.bg-sec', {},
      el('div.bg-sec-title', {}, `子智能体（活跃 ${activeSubs} / 共 ${totalSubs}）`),
      ...subNodes));
  }
  if (runningChats.length) {
    sections.push(el('div.bg-sec', {},
      el('div.bg-sec-title', {}, `后台对话（${runningChats.length}）`),
      ...runningChats.map((c) => {
        const dotCls = c.state === 'waiting' ? '.asks-you' : '.work';
        const meta = bgMetaNode([vendorName(c.provider), c.model || ''], c.elapsed, true);
        const jump = () => { S.bgOpen = false; drawBackground(); drawJobs(); openChat(c.line); };
        return el('div.bg-row', {},
          el('button.bg-main', { type: 'button', onclick: jump },
            el('div.bg-row-top', {}, el('i.dot' + dotCls), el('b', {}, c.title || c.line), meta),
            el('div.bg-act', { title: c.activity || '' }, c.activity || '运行中…')),
          el('div.bg-ops', {},
            el('button.act', { type: 'button', onclick: (e) => { (e.currentTarget || e.target).disabled = true; act('chats/stop', { line: c.line }); } }, '停止')));
      })));
  }
  if (jobs.length) {
    sections.push(el('div.bg-sec', {},
      el('div.bg-sec-title', {}, `后台命令（${jobs.length}）`),
      ...jobs.map((x) => el('div.bg-row', {},
        el('div.bg-main', {},
          el('div.bg-row-top', {}, el('i.dot.work'), el('b', {}, x.note || x.id),
            bgMetaNode([x.line_name || ''], x.elapsed, true))),
        el('div.bg-ops', {},
          el('button.act', { type: 'button', onclick: (e) => { (e.currentTarget || e.target).disabled = true; act('stop_job', { id: x.id }); } }, '停掉'))))));
  }
  panel.replaceChildren(...sections);
}
function drawJobs() {
  const j = $('jobs');
  const { runningChats, subagents, activeSubs, totalSubs, jobs, runningTotal, any } = bgState();
  j.hidden = !any;
  if (!any) { j.replaceChildren(); return; }
  const headText = totalSubs
    ? `后台在跑 ${runningTotal} · 子智能体 ${activeSubs}/${totalSubs}`
    : `后台在跑 ${jobs.length + runningChats.length} 件`;
  const rows = [el('button.jobs-head', { type: 'button', onclick: () => { S.bgOpen = !S.bgOpen; drawBackground(); drawJobs(); } },
    el('b', {}, headText), el('span.jobs-more', {}, S.bgOpen ? '收起' : '详情'))];
  for (const s of subagents.slice(0, 4)) {
    const label = `${s.title || s.id}${s.activity ? ' · ' + s.activity : ''}`;
    rows.push(el('div.job.is-sub', { title: label },
      el('i.dot' + (s.busy || s.state === 'working' ? '.work' : '.idle')),
      el('button.job-link', { type: 'button', onclick: () => openChat(s.line) }, label)));
  }
  for (const c of runningChats.slice(0, 3)) {
    const label = `${c.title || c.line}${c.activity ? ' · ' + c.activity : ''}`;
    rows.push(el('div.job', { title: label },
      el('i.dot' + (c.state === 'waiting' ? '.asks-you' : '.work')),
      el('button.job-link', { type: 'button', onclick: () => openChat(c.line) }, label)));
  }
  for (const x of jobs) {
    rows.push(el('div.job', { title: x.note }, el('span', {}, x.note || x.id),
      iconBtn('x', '停掉', (e) => { (e.currentTarget || e.target).disabled = true; act('stop_job', { id: x.id }); })));
  }
  j.replaceChildren(...rows);
}
function drawTasks() {
  const t = $('tasks');
  t.hidden = !S.tasks.all;
  t.replaceChildren(svg('clock'), el('b', {}, `定时任务 ${S.tasks.on}`), ...(S.tasks.bad ? [el('span.count', { title: '没做成的' }, String(S.tasks.bad))] : []));
}
function drawReminders() {
  const r = $('reminders');
  r.hidden = !S.reminders.length;
  r.replaceChildren(...S.reminders.map((x) => el('section.ask.remind', {}, el('div', {}, el('span.from', {}, `提醒 · ${x.time}`), el('b', {}, x.text)),
    el('button.btn.primary', { onclick: (e) => { e.currentTarget.disabled = true; act('tasks', { task: x.task, do: 'seen' }); } }, '知道了'))));
}
function gone(text) { const g = $('gone'); g.hidden = !text; g.textContent = text; }

// ---------- questions ----------
/** {title, text, buttons: [[id, word], …], check} -> {button, checked}, or null when closed. The last button goes on.
    body: a form in place of the text; first: where the keys go; before(button): false = it stays open. */
const questions = [];
let question = null;
function ask(q) {
  return new Promise((done) => { questions.push({ ...q, done }); nextQuestion(); });
}
function nextQuestion() {
  if (question || !questions.length) return;
  hideReplyButton();
  question = questions.shift();
  const q = question, back = document.activeElement;
  const tick = q.check ? el('input', { type: 'checkbox' }) : null;
  const end = async (button) => {
    if (question !== q || q.asked) return;
    q.asked = !!button && !!q.before; // a second click meanwhile does nothing
    const stays = q.asked && !(await q.before(button));
    q.asked = false;
    if (stays || question !== q) return;
    question = null;
    $('dialog').hidden = true;
    if (back && back.focus) back.focus();
    q.done(button ? { button, checked: !!(tick && tick.checked) } : null);
    nextQuestion();
  };
  q.end = end;
  $('dialogPanel').replaceChildren(el('h3', {}, q.title), q.body || el('p', {}, q.text || ''), tick ? el('label.box', {}, tick, q.check) : '',
    el('div.row', {}, q.buttons.map(([id, word], i) => el('button.btn' + (i === q.buttons.length - 1 ? '.primary' : ''), { onclick: () => end(id) }, word))));
  $('dialog').hidden = false;
  (q.first || $('dialogPanel').querySelector('.row button:last-child')).focus();
}
$('dialog').addEventListener('mousedown', (e) => { if (e.target === $('dialog') && question && !question.body) question.end(null); });
async function serverQuestion(d) {
  if ((question && question.id === d.id) || questions.some((q) => q.id === d.id)) return;
  const r = await ask({ id: d.id, title: d.title, text: d.text, check: d.check, buttons: d.buttons.map((b) => [b.id, b.label]) });
  if (r !== undefined) api('dialog', r ? { id: d.id, button: r.button, checked: r.checked } : { id: d.id });
}

// ---------- settings ----------
const PAGES = { access: 'AI 服务商', look: '外观和通知', listen: '麦克风和断句', aloud: '朗读', wake: '唤醒和值守', persona: '人设', tasks: '定时任务', memory: '记忆', words: '认错的词', permissions: '权限', search: '搜索', usage: '用量', about: '更新和文件' };
let set = {}; // the last GET /api/settings
const tabPositions = new Map();
function saveTab() {
  if (S.page) tabPositions.set(S.page, $('pageBody').scrollTop);
  closeFind(false);
}
async function openSettings(page) {
  hideReplyButton();
  saveTab();
  S.page = page && PAGES[page] ? page : S.page || 'access';
  $('settings').hidden = false;
  $('tabs').replaceChildren(...Object.entries(PAGES).map(([id, name]) => el('button.tab' + (id === S.page ? '.now' : ''), { onclick: () => openSettings(id) }, name)));
  $('tabs').querySelector('.now').scrollIntoView({ block: 'nearest', inline: 'nearest' });
  $('pageTitle').textContent = PAGES[S.page];
  $('saved').textContent = '';
  $('pageBody').replaceChildren();
  S.forms.clear();
  await drawPage(true);
}
function closeSettings() { saveTab(); $('settings').hidden = true; S.page = null; box.focus(); }
async function drawPage(fresh) {
  const page = S.page;
  if (!page) return;
  if (page === 'access') { if (fresh) api('providers/refresh', {}); } // what is known already is shown at once; the rest comes as an event
  else if (page !== 'tasks' && (page !== 'usage' || fresh)) set = await api('settings');
  if (S.page !== page) return;
  const body = $('pageBody'), typing = body.contains(document.activeElement) && document.activeElement.matches('input:not([type=checkbox]),textarea');
  if (typing && !fresh) return; // not under your fingers
  const kids = await DRAW[page]();
  if (S.page !== page) return;
  const top = fresh ? tabPositions.get(page) || 0 : body.scrollTop;
  if (findRoot === body) resetFind();
  body.replaceChildren(...kids.filter(Boolean));
  body.scrollTop = top;
  rowsMoved = Date.now();
}
let redrawPage = 0, rowsMoved = 0;
/** The bin of a row. The row below it moves up in its place: the second click of two is not for that one. */
const bin = (go) => {
  const b = iconBtn('trash', '删除', () => { if (!b.disabled && Date.now() - rowsMoved > TOO_SOON) { b.disabled = true; return go(); } });
  return b;
};
function pageChanged() { if (S.page && S.page !== 'usage') { clearTimeout(redrawPage); redrawPage = setTimeout(() => drawPage(false), 150); } }
const change = async (name, value, field) => changed(await api('settings', { name, value }), field);
/** field: the box it was typed in; what is refused stays there to be put right. */
async function changed(r, field) {
  const s = $('saved');
  s.textContent = r.ok === false ? '' : r.message || '已保存';
  if (r.ok === false) toast(r.message || '没有保存');
  if (r.ok === false && field) { field.focus(); return r; }
  setTimeout(() => { s.textContent = ''; }, 4000);
  if (field) S.forms.forEach((e, k) => { if (e.contains(field)) S.forms.delete(k); });
  document.activeElement && document.activeElement.blur && $('pageBody').contains(document.activeElement) && document.activeElement.matches('input') && document.activeElement.blur();
  await drawPage(false);
  return r;
}
const row = (what, how, small, bad) => el('div.set', {}, el('div.what', {}, what, small ? el('small' + (bad ? '.bad-word' : ''), {}, small) : null), el('div.how', {}, how));
const flip = (on, label, go) => el('button.switch', { role: 'switch', 'aria-checked': String(!!on), 'aria-label': label, onclick: (e) => { e.currentTarget.setAttribute('aria-checked', String(!on)); go(); } });
const toggle = (on, name, label) => flip(on, label, () => change(name, !on));
const seg = (now, options, go) => el('div.seg', {}, options.map(([v, w]) => el('button', { 'aria-pressed': String(v === now), onclick: () => go(v) }, w)));
const pick = (now, options, go, label) => el('select.field', { 'aria-label': label, onchange: (e) => go(e.target.value) },
  options.some((o) => o.id === now) ? null : el('option', { value: '', selected: true, disabled: true }, now || '选一个'), options.map((o) => el('option', { value: o.id, selected: o.id === now }, o.name)));
const stepper = (now, step, low, high, go, unit = '') => el('div.how', {}, el('button.btn', { disabled: now <= low, 'aria-label': '减', onclick: () => go(Math.max(low, +(now - step).toFixed(2))) }, '−'),
  el('span', {}, `${now}${unit}`), el('button.btn', { disabled: now >= high, 'aria-label': '加', onclick: () => go(Math.min(high, +(now + step).toFixed(2))) }, '+'));
function keyRow(title, shown, save, clear, more) {
  const f = el('input.field', { type: 'password', placeholder: shown || 'API key', 'aria-label': `${title} API key`, autocomplete: 'off', spellcheck: false });
  const go = async (e) => { if (!f.value.trim()) return f.focus(); e.currentTarget.disabled = true; await save(f.value.trim()); };
  f.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) btn.click(); });
  const btn = el('button.btn', { onclick: go }, '保存');
  return el('div.set.stack', {}, el('h4', {}, title, shown ? el('span.badge.good', {}, '已填') : null), el('div.how', {}, f, more, btn, shown ? el('button.btn.quiet', { onclick: clear }, '清除') : null));
}
/** A box of the page that keeps what is typed in it while the rest is drawn anew. */
const typedIn = (key, make) => { if (!S.forms.has(key)) S.forms.set(key, make()); return S.forms.get(key); };
/** One thing it remembers: its words, where it counts and since when; 改 puts it into a box in its place. */
function memoryRow(m) {
  const line = row(m.text, [iconBtn('pen', '改', () => {
    const f = el('input.field', { value: m.text, maxlength: 200, 'aria-label': '记着的' });
    const back = () => { S.forms.delete(m.text); edit.replaceWith(line); };
    const save = () => (f.value.trim() && f.value.trim() !== m.text ? change('remember', { text: f.value.trim(), instead_of: m.text }, f) : back());
    f.addEventListener('keydown', (e) => { if (e.isComposing) return; if (e.key === 'Enter') save(); if (e.key === 'Escape') { e.stopPropagation(); back(); } });
    const edit = el('div.set.stack', {}, el('div.how', {}, f, el('button.btn', { onclick: save }, '保存'), el('button.btn.quiet', { onclick: back }, '取消')));
    S.forms.set(m.text, edit);
    line.replaceWith(edit);
    f.focus();
  }), bin(() => change('forget', m.text))], [m.folder && `只在「${baseName(m.folder)}」`, m.at && new Date(m.at * 1000).toLocaleDateString('zh-CN')].filter(Boolean).join(' · '));
  return line;
}
/** What it is heard as, and what that means. */
function wordBoxes(w, word, done, ...more) {
  const one = (value, name) => el('input.field', { value, maxlength: 40, placeholder: name, 'aria-label': name, onkeydown: (e) => {
    if (e.key === 'Enter' && !e.isComposing) save();
    if (e.key === 'Escape' && !e.isComposing && done) { e.stopPropagation(); done(); }
  } });
  const heard = one(w.heard, '听成'), means = one(w.means, '写成');
  const save = async () => {
    const empty = [heard, means].find((f) => !f.value.trim());
    if (empty) return empty.focus();
    return changed(await api('words/save', { heard: heard.value, means: means.value, was: w.heard }), heard);
  };
  const box = el('div.set.stack', {}, el('div.how', {}, heard, '→', means, el('button.btn', { onclick: save }, word), ...more));
  box.first = means;
  return box;
}
function wordRow(w) {
  const same = w.heard === w.means;
  const line = row(same ? w.heard : `${w.heard} → ${w.means}`, [iconBtn('pen', '改', () => {
    const back = () => { S.forms.delete(w.heard); edit.replaceWith(line); };
    const edit = wordBoxes(w, '保存', back, el('button.btn.quiet', { onclick: back }, '取消'));
    S.forms.set(w.heard, edit);
    line.replaceWith(edit);
    edit.first.focus();
  }), bin(async () => changed(await api('words/drop', { heard: w.heard })))],
  [same && '不改', w.given ? '配置文件里的' : w.at && new Date(w.at * 1000).toLocaleDateString('zh-CN')].filter(Boolean).join(' · '));
  return line;
}
const taskDo = async (task, what) => { const r = await act('tasks', { task, do: what }); if (r.problem) toast(r.message); drawPage(false); };
function taskRow(t) {
  const go = (what) => taskDo(t.task, what);
  const drop = async () => { const a = await ask({ title: `删除「${t.title}」`, text: '', buttons: [['no', '取消'], ['yes', '删除']] }); if (a && a.button === 'yes') go('delete'); };
  const words = (...w) => w.filter(Boolean).join(' · ');
  return el('div.set', {}, el('div.what', { title: t.what }, t.title, el('small', {}, words(t.remind && '提醒', t.when, !t.once && t.next && `下次${t.next}`)),
    t.state ? el('small', {}, t.state) : t.last && el('small' + (t.bad ? '.bad-word' : ''), {}, words(`上次${t.last}`, t.cny >= 0.005 && `约 ¥${t.cny.toFixed(2)}`))),
  el('div.how', {}, S.chats.some((c) => c.line === t.line) && el('button.btn', { onclick: () => { closeSettings(); openChat(t.line); } }, '看结果'),
    !t.remind && el('button.btn', { disabled: t.running, onclick: (e) => { e.currentTarget.disabled = true; go('now'); } }, '现在做'),
    flip(t.on, t.title, () => go(t.on ? 'off' : 'on')),
    iconBtn('trash', '删除', drop)));
}
const action = async (name, more = {}) => { const r = await act('action', { name, ...more }); return r; };

let loginRefresh = 0;
function watchGoogle(tries = 60) {
  clearTimeout(loginRefresh);
  if (!tries || S.page !== 'access') return;
  loginRefresh = setTimeout(async () => {
    if (S.page !== 'access') return;
    const r = await api('providers/refresh', {});
    if (!(r.providers || []).some((p) => p.id === 'antigravity' && p.ok)) watchGoogle(tries - 1);
  }, 3000);
}

const DRAW = {
  access() {
    const any = () => S.providers.providers.some((x) => x.ok);
    return byVendor().map((p) => {
      const said = el('small'), say = (r) => { said.textContent = r.message || (r.ok ? '好了' : '没成'); said.className = r.ok ? '' : 'bad-word'; };
      const run = (word, fn) => async (e) => { const b = e.currentTarget, was = b.textContent; b.disabled = true; b.textContent = word; const r = await fn(); if (b.isConnected) { b.disabled = false; b.textContent = was; } if (r) say(r); };
      if (p.id === 'antigravity') {
        said.textContent = p.message;
        const login = async () => {
          const r = await api('providers/login', { provider: p.id });
          if (r.ok && r.pending) watchGoogle();
          return r;
        };
        return el('div.set.stack', {}, el('h4', {}, p.name, p.ok && p.is_default && el('span.badge', {}, '新对话用它'),
          p.ok && el('span.badge.good', {}, '已登录')), el('div.what', {}, said),
          el('div.how', {},
            p.login_state === 'not_installed' && el('a.btn', { href: p.url, target: '_blank', rel: 'noopener noreferrer' }, '安装 Antigravity CLI'),
            p.login_state === 'not_logged_in' && el('button.btn.primary', { onclick: run('等你登录…', login) }, '用 Google 登录'),
            p.ok && !p.is_default && el('button.btn', { onclick: run('切换中…', () => api('providers/switch', { provider: p.id })) }, '新对话用它'),
            p.ok && el('button.btn', { onclick: run('测试中…', () => api('providers/test', { provider: p.id })) }, '测试'),
            el('button.btn.quiet', { onclick: run('刷新中…', () => api('providers/refresh', {})) }, '刷新')));
      }
      const f = el('input.field', { type: 'password', placeholder: p.configured ? p.account || '已填' : `API key（${p.key_prefix}…）`, 'aria-label': `${p.name} API key`, autocomplete: 'off', spellcheck: false });
      const save = el('button.btn' + (p.configured ? '' : '.primary'), { onclick: run('保存中…', async () => { if (!f.value.trim()) { f.focus(); return null; } const r = await api('providers/key', { provider: p.id, key: f.value.trim(), switch: !any() }); if (r.ok) { f.value = ''; f.blur(); pageChanged(); } return r; }) }, '保存');
      f.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) save.click(); });
      said.textContent = p.ok || p.configured || p.login_state === 'not_installed' ? p.message || '' : ''; // nothing filled in yet: the box says it
      if (!p.ok && p.configured) said.className = 'bad-word';
      const login = p.methods.includes('login');
      return el('div.set.stack', {}, el('h4', {}, p.name, any() && p.is_default && el('span.badge', {}, '新对话用它'), p.ok && el('span.badge.good', {}, '已接入')), el('div.what', {}, said),
        el('div.how', {}, f, save, p.configured && el('button.btn.quiet', { onclick: run('清除中…', () => api('providers/clear', { provider: p.id })) }, '清除')),
        el('div.how', {}, p.ok && !p.is_default && el('button.btn', { onclick: run('切换中…', () => api('providers/switch', { provider: p.id })) }, '新对话用它'),
          p.ok && el('button.btn', { onclick: run('测试中…', () => api('providers/test', { provider: p.id })) }, '测试'),
          login && !['logged_in', 'not_installed'].includes(p.login_state) && el('button.btn', { onclick: run('等你登录…', () => api('providers/login', { provider: p.id })) }, p.id === 'openai' ? '用 ChatGPT 登录' : '用 Claude 账号登录'),
          login && p.login_state === 'logged_in' && p.id === 'openai' && el('button.btn.quiet', { onclick: run('退出中…', () => api('providers/logout', { provider: p.id })) }, '退出登录'),
          p.url && el('a.btn.quiet', { href: p.url, target: '_blank', rel: 'noopener noreferrer' }, '申请 key')));
    });
  },
  look: () => [
    row('颜色', seg(set.theme, [['auto', '跟随系统'], ['light', '浅色'], ['dark', '深色']], (v) => { setTheme(v); change('theme', v); })),
    row('字号', stepper(set.font_size, 1, 8, 24, (v) => change('font_size', v))),
    row('看不到窗口时弹通知', toggle(set.notify, 'notify', '看不到窗口时弹通知')),
  ],
  async listen() {
    const s = set.sound, off = s.loading ? '正在加载语音模型' : s.ready ? '' : `语音没有加载${s.problem ? '：' + s.problem : ''}`;
    const names = (list) => (list || []).map((d) => ({ id: d, name: d }));
    const out = [];
    if (off) out.push(row(el('span', {}, '语音'), null, off, !s.loading));
    const mic = el('span', {}, s.microphone || '…'), spk = el('span', {}, s.speaker || '…');
    out.push(row('麦克风', mic), row('扬声器', spk),
      row('什么时候算说完', seg(set.end_by, [['pause', '停顿'], ['phrase', '说「说完了」']], (v) => change('end_by', v))));
    if (set.end_by === 'pause') out.push(row('停顿多久', stepper(set.silence, 0.5, 0.5, 10, (v) => change('silence', v), ' 秒')));
    if (s.ready) api('devices').then((d) => { // half a second: the page does not wait for it
      if (!d.ok) return;
      mic.replaceWith(pick(s.microphone, names(d.microphones), (v) => change('microphone', v), '麦克风'));
      spk.replaceWith(pick(s.speaker, names(d.speakers), (v) => change('speaker', v), '扬声器'));
    });
    return out;
  },
  aloud() {
    const k = set.keys, group = el('input.field.short', { placeholder: 'GroupId', value: k.group || '', 'aria-label': 'MiniMax GroupId' });
    const find = el('input.field', { placeholder: '名字或 ID', 'aria-label': 'Fish Audio 声音' });
    const out = [row('朗读回答', toggle(set.read_aloud, 'read_aloud', '朗读回答')),
      row('用谁念', pick(set.engine, set.engines, (v) => change('engine', v), '用谁念'), set.engine_price),
      row('声音', pick(set.voice, set.voices, (v) => change('voice', v), '声音'))];
    if (set.engine === 'fish') out.push(row('找别的声音', [find, el('button.btn', { onclick: () => find.value.trim() && change('voice', find.value.trim()) }, '找')]));
    out.push(row('语速', stepper(set.speed, 0.1, 0.6, 1.6, (v) => change('speed', v))),
      keyRow('MiniMax', k.minimax, (key) => change('minimax_key', { key, group: group.value.trim() }), () => change('minimax_key', ''), group),
      keyRow('Fish Audio', k.fish, (key) => change('fish_key', key), () => change('fish_key', '')));
    return out;
  },
  wake() {
    const w = set.wake, f = el('input.field', { value: w.keyword, 'aria-label': '唤醒词' });
    f.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) change('wake_word', f.value.trim(), f); });
    return [row('唤醒词', [f, el('button.btn', { onclick: () => change('wake_word', f.value.trim(), f) }, '保存')], w.problem, true),
      row('守卫', w.running ? el('button.btn', { onclick: () => action('stop_standby') }, '关掉') : el('button.btn', { onclick: () => action('enter_standby') }, '退到守卫'), w.running ? '在听唤醒词' : '没有运行'),
      row('退出 voice-claude 时', pick(w.on_quit, w.quit_words, (v) => change('standby_on_quit', v), '退出 voice-claude 时')),
      row('开机自动运行守卫', toggle(w.autostart, 'autostart', '开机自动运行守卫'))];
  },
  persona: () => [!set.personas.length ? row('人设', null, '还没有') : row('人设', pick(set.persona, set.personas.map((n) => ({ id: n, name: n })), (v) => change('persona', v), '人设'))],
  async tasks() {
    const r = await api('tasks'), add = () => { closeSettings(); setBox('每天早上9点，'); }, too = 'voice-claude 关着的时候也做';
    return [r.ok === false && row(r.message, null, '', true), ...(r.tasks || []).map(taskRow), r.more && row(r.more, null, '', true),
      (r.closed || (r.tasks || []).length > 0) && row(too, flip(r.closed, too, () => taskDo('', r.closed ? 'closed_off' : 'closed_on')), r.closed ? r.startup : '会加一个开机启动项', r.closed),
      el('div.set.stack', {}, el('div.how', {}, el('button.btn', { onclick: add }, '加一个')))];
  },
  memory() {
    const m = set.memory, box = () => {
      const f = el('input.field', { maxlength: 200, placeholder: '比如：报告用宋体小四', 'aria-label': '要记住的' });
      const add = () => (f.value.trim() ? change('remember', { text: f.value.trim() }, f) : f.focus());
      f.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) add(); });
      return el('div.set.stack', {}, el('div.how', {}, f, el('button.btn', { onclick: add }, '记住')));
    };
    return [row('记住我的习惯和情况', toggle(m.on, 'memory', '记住我的习惯和情况')), m.on && typedIn('', box), ...m.list.map((o) => S.forms.get(o.text) || memoryRow(o))];
  },
  words: () => [typedIn('', () => wordBoxes({ heard: '', means: '' }, '记住')), ...set.words.map((w) => S.forms.get(w.heard) || wordRow(w))],
  permissions: () => [row('Bypass', toggle(set.bypass, 'bypass', 'Bypass'), '仅当前对话，切换即关闭。后台桌面仍需同意'),
    row('通透模式', toggle(set.transparent, 'transparent', '通透模式'), '只问删除、修改或覆盖已有文件'),
    ...set.allowed.map((a) => row(a.name, el('button.btn', { onclick: () => change('forget_allowed', a.what) }, '收回'), '这个对话里都允许')),
    ...set.permissions.map((p) => row(p.name, seg(p.value, [['ask', '询问'], ['allow', '允许'], ['deny', '禁止']], (v) => change('permission', { id: p.id, value: v }))))],
  search: () => [row('搜索引擎', pick(set.search, set.searches, (v) => change('search', v), '搜索引擎')),
    keyRow('博查', set.keys.search, (key) => change('search_key', key), () => change('search_key', ''))],
  async usage() {
    const u = await api('usage');
    return (u.rows || []).map((r) => row(r.name, r.pay && el('a.btn', { href: r.pay, target: '_blank', rel: 'noopener noreferrer' }, '充值'), r.value, r.warn));
  },
  about() {
    const said = el('span', {}, `版本 ${set.version}`), go = el('button.btn.primary', { hidden: true, onclick: () => { go.disabled = true; go.textContent = '更新中…'; action('update'); } }, '更新');
    const check = el('button.btn', { onclick: async () => { check.disabled = true; check.textContent = '检查中…'; const r = await api('action', { name: 'check_update' }); check.disabled = false; check.textContent = '检查更新'; said.textContent = r.message || '没有查到'; go.hidden = !r.newer; } }, '检查更新');
    return [row(said, [go, check]), set.backup && row('上一个版本', el('button.btn', { onclick: () => action('undo_update') }, '退回')),
      row('白板', el('button.btn', { onclick: () => action('board', { line: S.active }) }, '打开')), row('记录', el('button.btn', { onclick: () => action('records') }, '打开')),
      row('配置文件', el('button.btn', { onclick: () => action('config') }, '打开')), row('voice-claude', el('button.btn', { onclick: () => action('quit') }, '退出'))];
  },
};

// ---------- colours and size ----------
const dark = matchMedia('(prefers-color-scheme: dark)');
function setTheme(t) {
  S.theme = t;
  const on = t === 'dark' || (t === 'auto' && dark.matches);
  document.documentElement.dataset.theme = on ? 'dark' : 'light';
  $('themeBtn').replaceChildren(svg(on ? 'sun' : 'moon'));
}
dark.addEventListener('change', () => setTheme(S.theme));
const setSize = (n) => { document.documentElement.style.setProperty('--zoom', Math.max(0.8, Math.min(2, n / 11))); fit(); fitBox(); };
/** How many letters fit side by side: a large font leaves as little room as a small window. */
function fit() {
  const root = document.documentElement, wide = innerWidth / parseFloat(getComputedStyle(root).fontSize);
  root.classList.toggle('narrow', wide < 64);
  root.classList.toggle('tight', wide < 44);
}
addEventListener('resize', fit);
const tight = () => document.documentElement.classList.contains('tight'); // the conversations slide over then
const showList = (on) => $('app').classList.toggle(tight() ? 'peek' : 'folded', on === undefined ? undefined : tight() ? on : !on);

// ---------- events ----------
const OF_TURNS = new Set(['turn_start', 'turn_failed', 'thought', 'text', 'writing', 'tool', 'tool_result', 'todos', 'diff', 'done', 'delivery', 'usage', 'spent', 'context', 'compacted']);
let recent = []; // the latest of these: a history that is just on its way may be older than they are
function onEvent(name, d) {
  if (!S.loaded) { early.push([name, d]); return; }
  if (name in ON) {
    if (OF_TURNS.has(name)) recent.push([name, d]);
    if (recent.length > 6000) recent = recent.slice(-3000);
    if (d.line && d.line !== S.active) { // it is in that conversation's history when you open it
      if (name === 'context') {
        const chat = S.chats.find((x) => x.line === d.line);
        if (chat) chat.context = d;
      }
      const c = name === 'turn_failed' && S.chats.find((x) => x.line === d.line);
      if (c) toast(`「${c.title}」有一句没发出去：${d.message}`);
      return;
    }
    if (d.seq <= S.historySeq && name !== 'note') return;
    grow(() => ON[name](d));
    return;
  }
  switch (name) {
    case 'voice': S.voice = d; drawVoice(); break;
    case 'level': $('level').firstElementChild.style.width = Math.min(100, Math.sqrt(d.level) * 160) + '%'; break;
    case 'chats':
      if (d.seq <= S.historySeq) break;
      S.chats = d.chats;
      drawChats();
      drawAsks();
      if (d.active && d.active !== S.active && !S.opening) { switchDraft(d.active); reloadHistory(); }
      drawTop();
      break;
    case 'providers': S.providers = d; drawTop(); drawHello(); if (S.page === 'access') pageAccess(); break;
    case 'ask': S.asks = [...S.asks.filter((a) => a.id !== d.id), d]; drawAsks(); break;
    case 'ask_heard': {
      const c = askCards.get(d.id), a = S.asks.find((x) => x.id === d.id);
      if (c) { c.heard.textContent = `${a && ['plan', ...LISTS].includes(a.action) ? '听到' : '没听清'}「${d.text}」`; c.heard.hidden = false; }
      break;
    }
    case 'ask_over': $('saved').textContent = ''; S.asks = S.asks.filter((a) => a.id !== d.id); if (S.answering === d.id) S.answering = ''; drawAsks(); break;
    case 'dialog': serverQuestion(d); break;
    case 'dialog_over':
      if (question && question.id === d.id) question.end(null);
      for (let i = questions.length - 1; i >= 0; i--) if (questions[i].id === d.id) questions.splice(i, 1);
      break;
    case 'attachments': if (!d.line || d.line === S.active) { S.attachments = d.files; drawFiles(); } break;
    case 'jobs': S.jobs = d.jobs || []; S.background = { ...(S.background || {}), jobs: S.jobs }; bgAt = Date.now(); drawBackground(); drawJobs(); break;
    case 'background': S.background = d; bgAt = Date.now(); syncChatsFromBg(d); drawBackground(); drawJobs(); break;
    case 'tasks': S.tasks = d; drawTasks(); if (S.page === 'tasks') pageChanged(); break;
    case 'reminders': S.reminders = d.reminders; drawReminders(); break;
    case 'draft': restoreDraft(d.line || S.active, d.text); break;
    case 'font': setSize(d.size); pageChanged(); break;
    case 'theme': setTheme(d.theme); pageChanged(); break;
    case 'saved': pageChanged(); break;
    case 'show_page': openSettings(d.page === 'settings' ? '' : d.page); break;
    case 'memory':
      if (d.seq <= S.historySeq) break;
      S.remembered = d.texts;
      S.turns.forEach((t) => t.steps.forEach((s) => s.kept && s.draw()));
      if (S.page === 'memory') pageChanged();
      break;
    case 'word':
      wordNote(d);
      break;
    case 'words': if (S.page === 'words') pageChanged(); break;
    case 'shortcuts': S.shortcuts = d.list; drawQuick(); drawHello(); S.turns.forEach((t) => t.drawTail()); break;
    case 'goto': S.goto = d; arrive(); break;
    case 'usage_changed': if (S.page === 'usage') drawPage(true); break;
    case 'reload': if (d.line) reloadHistory(d.line); else reloadAll(); break;
    case 'closing': gone('正在退出…'); if (events) events.close(); break;
  }
}
function pageAccess() { // from the event itself: asking again here would never end
  const body = $('pageBody'), a = document.activeElement;
  if (body.contains(a) && a.matches('input') && a.value) return;
  const top = body.scrollTop;
  if (findRoot === body) resetFind();
  body.replaceChildren(...DRAW.access());
  body.scrollTop = top;
}
let loading = null;
function reloadAll() { return loading || (loading = load().finally(() => { loading = null; })); }
async function load() {
  S.loaded = false;
  const r = await api('state');
  if (r.ok === false) { gone(r.message || '连不上 voice-claude'); setTimeout(reloadAll, 1500); return; }
  gone('');
  switchDraft(r.active || '');
  Object.assign(S, { ready: r.ready, problem: r.problem, chats: r.chats, providers: r.providers.providers ? r.providers : { providers: [] }, voice: r.voice, keys: r.keys, asks: r.asks,
    attachments: r.attachments, jobs: r.jobs, background: r.background || { ...S.background, jobs: r.jobs || [] }, reminders: r.reminders, tasks: r.tasks, shortcuts: r.shortcuts, active: r.active || '', loaded: true });
  bgAt = Date.now();
  setTheme(r.theme);
  setSize(r.font_size);
  showHistory(r.history);
  drawVoice(); drawFiles(); drawBackground(); drawJobs(); drawTasks(); drawReminders();
  r.dialogs.forEach(serverQuestion);
  const late = early;
  early = [];
  late.forEach(([n, d]) => onEvent(n, d));
}
let events = null, lost = 0;
function connect() {
  events = new EventSource('/api/events?token=' + encodeURIComponent(TOKEN));
  events.addEventListener('hello', () => { clearTimeout(lost); lost = 0; reloadAll(); });
  for (const n of [...Object.keys(ON), 'voice', 'level', 'chats', 'providers', 'ask', 'ask_heard', 'ask_over', 'dialog', 'dialog_over', 'attachments', 'jobs', 'background', 'tasks', 'reminders', 'draft', 'font', 'theme', 'saved', 'show_page',
    'usage_changed', 'memory', 'shortcuts', 'word', 'words', 'goto', 'reload', 'closing']) events.addEventListener(n, (e) => onEvent(n, JSON.parse(e.data)));
  events.onerror = () => { if (!lost) lost = setTimeout(() => gone('连不上 voice-claude'), 2500); };
}

// ---------- buttons and keys ----------
$('themeBtn').onclick = () => { const v = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; setTheme(v); api('settings', { name: 'theme', value: v }); };
$('settingsBtn').append(svg('gear'));
$('settingsBtn').onclick = () => openSettings();
$('tasks').onclick = () => openSettings('tasks');
$('bgPill').onclick = () => { S.bgOpen = !S.bgOpen; if (S.bgOpen) { S.ctxOpen = false; drawContext(); } drawBackground(); drawJobs(); };
$('ctxBtn').onclick = () => { S.ctxOpen = !S.ctxOpen; if (S.ctxOpen) { S.bgOpen = false; drawBackground(); drawJobs(); } drawContext(); };
$('closeSettings').append(svg('x'));
$('closeSettings').onclick = closeSettings;
$('settings').addEventListener('mousedown', (e) => { if (e.target === $('settings')) closeSettings(); });
$('newChat').append(svg('plus'), '新对话');
$('newChat').onclick = () => newChat();
$('newInFolder').append(svg('folder'));
$('newInFolder').onclick = newInFolder;
$('sideBtn').append(svg('side'));
$('sideBtn').onclick = () => showList();
document.querySelector('.main').addEventListener('mousedown', (e) => { if (!e.target.closest('#sideBtn')) $('app').classList.remove('peek'); });
$('boardBtn').append(svg('board'), el('span.word', {}, '白板'));
$('boardBtn').title = '白板';
$('spent').onclick = () => openSettings('usage');
$('boardBtn').onclick = () => action('board', { line: S.active });
$('cwd').onclick = () => action('folder', { line: S.active });
$('attach').append(svg('clip'));
$('attach').onclick = async () => { await act('attach/pick'); box.focus(); };
$('plan').onclick = async () => {
  const r = await act('plan', { line: S.active, on: !(chatHere() || {}).planning });
  if (r.ok && r.message) toast(r.message);
  box.focus();
};
$('quickBtn').append(svg('quick'));
$('quickBtn').onclick = () => { if (quick.box.hidden) openQuick(false); else closeQuick(); box.focus(); };
$('toEnd').append(svg('down'));
$('toEnd').title = '到最新';
$('toEnd').setAttribute('aria-label', '到最新');
$('toEnd').onclick = toEnd;
$('talk').onclick = () => act('voice/tap');
$('conv').onclick = () => act('voice/talk');
$('mute').onclick = () => act('voice/mute');
$('aloud').onclick = () => act('settings', { name: 'read_aloud', value: !S.voice.read_aloud });
$('search').addEventListener('input', (e) => { S.query = e.target.value; lookUp(); drawChats(); });
$('search').addEventListener('keydown', (e) => {
  if (e.isComposing) return;
  const first = $('chats').querySelector('.hit') || $('chats').querySelector('.chat-main');
  if (e.key === 'Enter' && S.query.trim() && first) first.click();
  if (e.key === 'Escape') { e.stopPropagation(); if (!S.query) $('box').focus(); } // it does not stop the work
});
for (const id of ['model', 'depth']) $(id).addEventListener('blur', drawTop);
/** Something was picked at the top: shown from now on; `send` asks for it. */
async function picks(sel, send) {
  const mine = picking[sel.id] = { line: S.active, value: sel.value };
  sel.blur();
  const r = await send();
  if (picking[sel.id] === mine) delete picking[sel.id];
  if (r.ok && r.message) toast(r.message);
  drawTop();
}
$('model').addEventListener('change', (e) => {
  const sel = e.target, [provider, model] = sel.value.split('|');
  if (provider !== 'access') return picks(sel, () => act('providers/switch', { line: S.active, provider, model }));
  sel.blur();
  return openSettings('access');
});
$('depth').addEventListener('change', (e) => {
  const sel = e.target, level = sel.value, c = chatHere();
  return picks(sel, async () => {
    const r = await act('depth', { line: S.active, level });
    if (r.ok && c) c.effort = level; // the list comes in a moment
    return r;
  });
});
setInterval(() => {
  S.turns.forEach((t) => t.running && t.tick());
  tickBackground();
}, 1000);
// Incremental literal search: a single cursor, one highlight and bounded slices even for a huge code block.
let selectionRange = null, findRoot = null, match = null, findTimer = 0, findEpoch = 0, priorFocus = null;
const findText = $('findText'), findState = $('findState');
function resetFind() {
  ++findEpoch;
  clearTimeout(findTimer);
  match = null;
  findState.textContent = '';
  if (selectionRange) {
    const sel = getSelection();
    if (sel.rangeCount && sel.getRangeAt(0) === selectionRange) sel.removeAllRanges();
    selectionRange = null;
  }
  if (window.CSS && CSS.highlights) CSS.highlights.delete('page-match');
}
function closeFind(refocus = true) {
  if (!findRoot) return;
  resetFind();
  findRoot = null;
  $('pageFind').hidden = true;
  findText.value = '';
  if (refocus && priorFocus && priorFocus.isConnected) priorFocus.focus({preventScroll: true});
  priorFocus = null;
}
function openFind() {
  hideReplyButton();
  if (!findRoot) {
    priorFocus = document.activeElement;
    findRoot = $('settings').hidden ? feed : $('pageBody');
    $('pageFind').hidden = false;
  }
  findText.focus(); findText.select();
}
function* searchChunks(root, cursor, backwards) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  if (cursor) walker.currentNode = cursor.node;
  else if (backwards) walker.lastChild();
  let n = cursor || backwards ? walker.currentNode : walker.nextNode();
  while (n && n !== root) {
    const size = n.length;
    let lo = !backwards && cursor && n === cursor.node ? cursor.end : 0;
    let hi = backwards && cursor && n === cursor.node ? cursor.start : size;
    if (size && n.parentElement && !n.parentElement.closest('[hidden],script,style,textarea') && n.parentElement.getClientRects().length) {
      const limit = hi;
      while (lo < hi) {
        const a = backwards ? Math.max(lo, hi - 8192) : lo, b = backwards ? hi : Math.min(hi, lo + 8192);
        yield { n, a, b, hi: limit };
        if (backwards) hi = a;
        else lo = b;
      }
    } else yield null;
    n = backwards ? walker.previousNode() : walker.nextNode();
  }
}
function findPage(backwards = false) {
  const root = findRoot, q = findText.value.slice(0, 256);
  const cursor = match && root && root.contains(match.node) && match.q === q ? match : null;
  resetFind();
  if (!root || !q) return;
  const epoch = findEpoch;
  const pattern = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'ig');
  let chunks = searchChunks(root, cursor, backwards), wrapped = false;
  findState.textContent = '查找中';
  function scan() {
    if (epoch !== findEpoch) return;
    const until = performance.now() + 5;
    for (let i = 0; i < 80 && performance.now() < until; i++) {
      const part = chunks.next();
      if (part.done) {
        if (cursor && !wrapped) { wrapped = true; chunks = searchChunks(root, null, backwards); continue; }
        findState.textContent = '未找到';
        return;
      }
      if (!part.value) continue;
      const { n, a, b, hi } = part.value;
      if (!root.contains(n)) { resetFind(); return; }
      if (a >= n.length) continue;
      const str = n.substringData(a, Math.min(hi, b + q.length - 1) - a);
      pattern.lastIndex = 0;
      let hit, index = -1;
      while ((hit = pattern.exec(str)) && a + hit.index < b) {
        index = hit.index;
        if (!backwards) break;
        pattern.lastIndex = index + 1; // include overlapping suffixes in reverse
      }
      if (index < 0) continue;
      const start = a + index, end = start + q.length;
      match = { node: n, start, end, q };
      const range = document.createRange();
      range.setStart(n, start); range.setEnd(n, end);
      if (window.Highlight && window.CSS && CSS.highlights) CSS.highlights.set('page-match', new Highlight(range));
      else { const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range); selectionRange = range; }
      const pane = root === feed ? wrap : root;
      if (root === feed) stuck = false;
      pane.scrollTop += range.getBoundingClientRect().top - pane.getBoundingClientRect().top - pane.clientHeight / 2;
      findState.textContent = wrapped ? '已循环' : '已找到';
      return;
    }
    findTimer = setTimeout(scan, 0);
  }
  scan();
}
findText.addEventListener('input', () => {
  resetFind();
  findTimer = setTimeout(() => findPage(), 160);
});
findText.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); findPage(e.shiftKey); }
});
$('findNext').onclick = () => findPage();
$('findPrev').onclick = () => findPage(true);
$('findClose').onclick = () => closeFind();
// ---------- built-in image viewer (lightbox) ----------
function imageUrl(path, line = S.active) {
  return `/api/image?path=${encodeURIComponent(path || '')}&line=${encodeURIComponent(line || '')}&token=${encodeURIComponent(TOKEN)}`;
}
const IV = { open: false, list: [], idx: 0, zoom: 1, native: false, rot: 0, tx: 0, ty: 0, drag: null, moved: false, focusBack: null };
const ivViewer = $('imgViewer'), ivStage = $('ivStage'), ivImg = $('ivImg'), ivErr = $('ivErr'), ivName = $('ivName'), ivInfo = $('ivInfo'), ivFit = $('ivFit'), ivPrev = $('ivPrev'), ivNext = $('ivNext');
$('ivOut').replaceChildren(svg('minus'));
$('ivIn').replaceChildren(svg('plus'));
$('ivRot').replaceChildren(svg('rotate'));
$('ivOpen').replaceChildren(svg('ext'));
$('ivDir').replaceChildren(svg('folder'));
$('ivClose').replaceChildren(svg('x'));
ivPrev.replaceChildren(svg('prev'));
ivNext.replaceChildren(svg('next'));

function ivApply() {
  ivImg.classList.toggle('iv-native', IV.native);
  ivImg.style.transform = `translate(${IV.tx}px, ${IV.ty}px) scale(${IV.zoom}) rotate(${IV.rot}deg)`;
  ivStage.classList.toggle('can-pan', IV.native || IV.zoom > 1.01);
  ivFit.textContent = IV.native ? `1:1 · ${Math.round(IV.zoom * 100)}%` : `${Math.round(IV.zoom * 100)}%`;
}
function ivInfoText() {
  const parts = [];
  if (ivImg.naturalWidth && ivImg.naturalHeight) parts.push(`${ivImg.naturalWidth} × ${ivImg.naturalHeight}`);
  if (IV.list.length > 1) parts.push(`${IV.idx + 1} / ${IV.list.length}`);
  ivInfo.textContent = parts.join('  ·  ');
}
function ivShow(index) {
  if (!IV.list.length) return;
  IV.idx = (index + IV.list.length) % IV.list.length;
  IV.zoom = 1; IV.native = false; IV.rot = 0; IV.tx = 0; IV.ty = 0;
  const item = IV.list[IV.idx];
  ivName.textContent = item.name || baseName(item.path);
  ivName.title = item.path;
  ivErr.hidden = true;
  ivImg.hidden = false;
  ivImg.alt = ivName.textContent;
  ivImg.src = imageUrl(item.path, item.line ?? S.active);
  ivPrev.hidden = ivNext.hidden = IV.list.length <= 1;
  ivInfoText();
  ivApply();
}
function ivZoomBy(factor) {
  IV.zoom = Math.max(0.25, Math.min(8, IV.zoom * factor));
  if (IV.zoom <= 1 && !IV.native) { IV.tx = 0; IV.ty = 0; }
  ivApply();
}
function ivToggleFit() {
  if (IV.zoom !== 1 || IV.tx || IV.ty || IV.rot) { IV.zoom = 1; IV.tx = 0; IV.ty = 0; IV.rot = 0; IV.native = false; }
  else IV.native = !IV.native;
  ivApply();
}
function openImage(path, name = '', origin = null, list = null) {
  if (!path) return;
  hideReplyButton();
  let items = list;
  if (!items) {
    const scope = origin && $('files').contains(origin) ? $('files') : feed;
    const seen = new Set();
    items = [];
    for (const node of scope.querySelectorAll('.img-item')) {
      const p = node.getAttribute('data-img-path');
      if (!p || seen.has(p)) continue;
      seen.add(p);
      items.push({ path: p, name: node.getAttribute('data-img-name') || baseName(p), line: S.active });
    }
    if (!seen.has(path)) items.push({ path, name: name || baseName(path), line: S.active });
  }
  const at = Math.max(0, items.findIndex((i) => i.path === path));
  IV.list = items;
  IV.open = true;
  IV.focusBack = document.activeElement;
  ivViewer.hidden = false;
  ivShow(at);
  $('ivClose').focus();
}
function closeImage() {
  if (!IV.open) return;
  IV.open = false;
  IV.drag = null;
  ivViewer.hidden = true;
  ivImg.src = '';
  if (IV.focusBack && IV.focusBack.isConnected) IV.focusBack.focus({ preventScroll: true });
  IV.focusBack = null;
}
ivImg.addEventListener('load', ivInfoText);
ivImg.addEventListener('error', () => { if (!IV.open) return; ivImg.hidden = true; ivErr.hidden = false; ivInfoText(); });
ivImg.addEventListener('dblclick', (e) => { e.stopPropagation(); ivToggleFit(); });
$('ivIn').onclick = () => ivZoomBy(1.25);
$('ivOut').onclick = () => ivZoomBy(0.8);
ivFit.onclick = ivToggleFit;
$('ivRot').onclick = () => { IV.rot = (IV.rot + 90) % 360; ivApply(); };
$('ivOpen').onclick = () => { const cur = IV.list[IV.idx]; if (cur) act('image/open', { path: cur.path, line: cur.line ?? S.active, folder: false }); };
$('ivDir').onclick = () => { const cur = IV.list[IV.idx]; if (cur) act('image/open', { path: cur.path, line: cur.line ?? S.active, folder: true }); };
$('ivClose').onclick = closeImage;
ivPrev.onclick = (e) => { e.stopPropagation(); ivShow(IV.idx - 1); };
ivNext.onclick = (e) => { e.stopPropagation(); ivShow(IV.idx + 1); };
ivStage.addEventListener('wheel', (e) => {
  if (!IV.open) return;
  e.preventDefault();
  ivZoomBy(e.deltaY < 0 ? 1.15 : 1 / 1.15);
}, { passive: false });
ivStage.addEventListener('mousedown', (e) => {
  if (e.button !== 0 || e.target !== ivImg) return;
  e.preventDefault();
  IV.drag = { x: e.clientX, y: e.clientY, tx: IV.tx, ty: IV.ty };
  IV.moved = false;
  ivStage.classList.add('dragging');
});
document.addEventListener('mousemove', (e) => {
  if (!IV.drag) return;
  const dx = e.clientX - IV.drag.x, dy = e.clientY - IV.drag.y;
  if (Math.abs(dx) > 3 || Math.abs(dy) > 3) IV.moved = true;
  IV.tx = IV.drag.tx + dx;
  IV.ty = IV.drag.ty + dy;
  ivApply();
});
document.addEventListener('mouseup', () => {
  if (!IV.drag) return;
  IV.drag = null;
  ivStage.classList.remove('dragging');
});
ivStage.addEventListener('click', (e) => {
  if (IV.moved) { IV.moved = false; return; }
  if (e.target === ivStage) closeImage();
});

wrap.addEventListener('scroll', () => { stuck = following(); $('toEnd').hidden = stuck; });
addEventListener('keydown', (e) => {
  if (e.isComposing) return;
  const mod = e.ctrlKey && !e.altKey && !e.shiftKey, key = e.key.toLowerCase();
  if (IV.open) {
    if (e.key === 'Escape') { e.preventDefault(); closeImage(); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); ivShow(IV.idx - 1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); ivShow(IV.idx + 1); }
    else if (e.key === '+' || e.key === '=') { e.preventDefault(); ivZoomBy(1.25); }
    else if (e.key === '-') { e.preventDefault(); ivZoomBy(0.8); }
    else if (e.key === '0') { e.preventDefault(); ivToggleFit(); }
    else if (key === 'r') { e.preventDefault(); IV.rot = (IV.rot + 90) % 360; ivApply(); }
    return;
  }
  if (mod && key === 'f' && !question) { e.preventDefault(); openFind(); return; }
  if (e.key === 'Escape') {
    if (!replyButton.hidden) { hideReplyButton(); e.preventDefault(); return; }
    if (S.bgOpen) { S.bgOpen = false; drawBackground(); drawJobs(); e.preventDefault(); return; }
    if (S.ctxOpen) { S.ctxOpen = false; drawContext(); e.preventDefault(); return; }
    if (findRoot) { e.preventDefault(); closeFind(); return; }
    if (question) question.end(null);
    else if (!$('settings').hidden) closeSettings();
    else if (!quick.box.hidden) closeQuick();
    else if ($('app').classList.contains('peek')) $('app').classList.remove('peek');
    else if (S.voice.busy && !box.value.trim()) act('stop');
  } else if (mod && key === 'n') { e.preventDefault(); newChat(); }
  else if (mod && key === 'k') { e.preventDefault(); showList(true); $('search').focus(); }
  else if (mod && key === ',') { e.preventDefault(); openSettings(); }
});
drawVoice();
drawSend();
connect();
