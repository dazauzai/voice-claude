// As much of a browser as workbench_ui/app.js needs to run in Node (test_page.py): elements without a size, a clock and answers that the test sets.
class TextNode {
  constructor(text) { this.text = String(text); this.parent = null; }
  get textContent() { return this.text; }
  remove() { if (this.parent) this.parent.childNodes.splice(this.parent.childNodes.indexOf(this), 1); this.parent = null; }
}
class Element {
  constructor(tag) {
    Object.assign(this, { tag, childNodes: [], parent: null, attrs: {}, on: {}, dataset: {}, className: '', hidden: false, disabled: false, selected: false, checked: false, value: '', scrollTop: 0, scrollHeight: 0, clientHeight: 0, offsetHeight: 0 });
    this.style = { setProperty() {} };
    const names = () => this.className.split(/\s+/).filter(Boolean), set = (some) => { this.className = [...new Set(some)].join(' '); };
    this.classList = { contains: (c) => names().includes(c), add: (...c) => set([...names(), ...c]), remove: (...c) => set(names().filter((n) => !c.includes(n))),
      toggle: (c, on = !names().includes(c)) => { set(on ? [...names(), c] : names().filter((n) => n !== c)); return on; } };
  }
  get children() { return this.childNodes.filter((n) => n instanceof Element); }
  get firstElementChild() { return this.children[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get parentElement() { return this.parent; }
  get isConnected() { return this === document.documentElement || (!!this.parent && this.parent.isConnected); }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(text) { this.replaceChildren(...(text === '' ? [] : [text])); }
  _in(at, nodes) {
    const some = nodes.map((n) => (n instanceof Element || n instanceof TextNode ? n : new TextNode(n)));
    for (const n of some) { const was = this.childNodes.indexOf(n); n.remove(); if (was >= 0 && was < at) at--; }
    for (const n of some) n.parent = this;
    this.childNodes.splice(at, 0, ...some);
  }
  append(...nodes) { this._in(this.childNodes.length, nodes); }
  prepend(...nodes) { this._in(0, nodes); }
  before(...nodes) { this.parent._in(this.parent.childNodes.indexOf(this), nodes); }
  after(...nodes) { this.parent._in(this.parent.childNodes.indexOf(this) + 1, nodes); }
  replaceWith(...nodes) { this.after(...nodes); this.remove(); }
  replaceChildren(...nodes) { [...this.childNodes].forEach((n) => n.remove()); this.append(...nodes); }
  remove() {
    if (this.parent && this.contains(document.activeElement)) document.activeElement = document.body; // also when it only goes to another place
    TextNode.prototype.remove.call(this);
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(kind, fn) { (this.on[kind] = this.on[kind] || []).push(fn); }
  dispatch(kind) { const e = { target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }; return Promise.all([...(this.on[kind] || []), this['on' + kind]].filter(Boolean).map((fn) => fn(e))); }
  click() { return this.dispatch('click'); }
  focus() { document.activeElement = this; }
  blur() { if (document.activeElement === this) { document.activeElement = document.body; this.dispatch('blur'); } }
  matches(selector) {
    return selector.split(',').some((one) => {
      const [last, ...up] = one.trim().split(/\s+/).reverse();
      const is = (e, s) => s.match(/[.#:]?[\w-]+/g).every((p) => (p[0] === '.' ? e.classList.contains(p.slice(1)) : p[0] === '#' ? e.id === p.slice(1) : p === ':last-child' ? e.parent && e.parent.children.pop() === e : e.tag === p));
      let at = this;
      return is(this, last) && up.every((s) => { do at = at.parent; while (at && !is(at, s)); return !!at; });
    });
  }
  querySelectorAll(selector) { return this.children.flatMap((e) => [...(e.matches(selector) ? [e] : []), ...e.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) { return this.matches(selector) ? this : this.parent && this.parent.closest(selector); }
  contains(e) { return e === this || (!!e && this.contains(e.parent)); }
  getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  scrollIntoView() {}
  setSelectionRange() {}
}
const clock = { ms: 0, every: [] }; // every: what the page does again and again
const asked = [], answers = {}; // what the page asked its server for, and what it gets: {path: answer}
const byId = {}, root = new Element('html');
Object.defineProperty(globalThis, 'performance', { value: { now: () => clock.ms } });
globalThis.document = { documentElement: root, body: new Element('body'), activeElement: null, title: '', addEventListener() {}, createElement: (t) => new Element(t), createElementNS: (_, t) => new Element(t),
  getElementById: (id) => { if (!byId[id]) { byId[id] = new Element('div'); byId[id].id = id; document.body.append(byId[id]); } return byId[id]; },
  querySelector: (s) => root.querySelector(s) || document.body, querySelectorAll: (s) => root.querySelectorAll(s) };
root.append(document.body);
document.activeElement = document.body;
globalThis.window = globalThis;
globalThis.innerHeight = 800;
globalThis.innerWidth = 1200;
globalThis.getComputedStyle = () => ({ fontSize: '16px' });
globalThis.location = { search: '?token=t', hash: '' };
globalThis.history = { replaceState() {} };
globalThis.addEventListener = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
globalThis.ResizeObserver = class { observe() {} };
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);
globalThis.setInterval = (fn) => clock.every.push(fn); // (the test says when a second has gone by)
globalThis.fetch = async (url, how = {}) => {
  const path = String(url).replace(/^\/api\//, '').replace(/\?.*/, '');
  asked.push([path, how.body ? JSON.parse(how.body) : null]);
  const r = answers[path] || { ok: true };
  return { ok: true, status: 200, json: async () => (typeof r === 'function' ? r() : r) };
};
