// The whiteboard page: Excalidraw (vendored under ./vendor/) joined to voice-claude's control server.
//   GET  /board/api/scene?project=…          the project's scene (elements, appState, files), its version
//   POST /board/api/scene                     the whole scene after you changed it (debounced)
//   GET  /board/api/events?project&since&wait what a line added ("added"), a clear ("cleared"), a look ("snapshot")
//   POST /board/api/snapshot                  the current view as PNG plus every visible text, for the line
//   GET  /board/api/pages, POST /board/api/page  the board's pages (like slides) and switching / adding / deleting one
// Events a line sends about the view: "focus" (scroll to an element, to all, to the latest), "pan", "zoom"; "page"
// when the pages or the current page changed (the tools and the window share the current page).
// The project id and the run's token come in the URL (…/board/?project=p-xxx&token=…); the window process puts
// them there from daemon.json.
import * as Ex from "./vendor/esm/@excalidraw/excalidraw@0.18.1/index.mjs";

const params = new URLSearchParams(location.search);
const PROJECT = params.get("project") || "";
const TOKEN = params.get("token") || "";
const NAME = params.get("name") || "";
const headers = { "Content-Type": "application/json", "X-Board-Token": TOKEN };

let api = null;           // Excalidraw's imperative API
let version = 0;          // the scene version the server last gave us
let seq = 0;              // the last event we saw
let signature = "";       // what we last saved: elements' ids + versions, view position
let saveTimer = null;
let known = new Set();    // element ids we have (so an "added" event is applied once)
let page = "";            // the page shown (the board's current page)
let pages = [];           // [{id, title}]
let latest = "";          // the element a line added last (for "focus latest")

const stateEl = document.getElementById("state");
let stateTimer = null;
function say(text, ms = 2500) {
  stateEl.textContent = text;
  stateEl.classList.add("show");
  clearTimeout(stateTimer);
  if (ms) stateTimer = setTimeout(() => stateEl.classList.remove("show"), ms);
}

async function call(method, path, body) {
  const q = "project=" + encodeURIComponent(PROJECT) + (page ? "&page=" + encodeURIComponent(page) : "");
  const r = await fetch(path + (path.includes("?") ? "&" : "?") + q,
                        { method, headers, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({ ok: false, message: r.statusText }));
  if (!r.ok || data.ok === false) throw new Error(data.message || ("HTTP " + r.status));
  return data;
}

function sceneSignature(elements, appState) {
  let s = elements.length + ":";
  for (const e of elements) s += e.id + "." + e.version + ";";
  const z = appState.zoom ? appState.zoom.value : 1;
  return s + "|" + Math.round(appState.scrollX) + "," + Math.round(appState.scrollY) + "," + z.toFixed(3);
}

function viewAppState(appState) {
  // only what the next opening needs: where you were, the background
  return { scrollX: appState.scrollX, scrollY: appState.scrollY, zoom: appState.zoom,
           viewBackgroundColor: appState.viewBackgroundColor };
}

async function save() {
  if (!api) return;
  const elements = api.getSceneElements();
  const appState = api.getAppState();
  const sig = sceneSignature(elements, appState);
  if (sig === signature) return;
  try {
    const r = await call("POST", "/board/api/scene", { scene: { elements, appState: viewAppState(appState), files: api.getFiles() }, version, page });
    version = r.version;
    signature = sig;
    known = new Set(elements.map(e => e.id));
  } catch (e) {
    say("没存上：" + e.message, 4000);
  }
}

function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 800);
}

function visible(elements, appState) {
  // the elements in the current view (scene coordinates); all of them when the view holds none
  const z = appState.zoom ? appState.zoom.value : 1;
  const left = -appState.scrollX, top = -appState.scrollY;
  const right = left + window.innerWidth / z, bottom = top + window.innerHeight / z;
  const inView = elements.filter(e => !e.isDeleted && e.x < right && e.x + e.width > left && e.y < bottom && e.y + e.height > top);
  return inView.length ? inView : elements.filter(e => !e.isDeleted);
}

function textsOf(elements) {
  return elements.filter(e => e.type === "text" && e.text && e.text.trim())
                 .sort((a, b) => (a.y - b.y) || (a.x - b.x)).map(e => e.text.trim());
}

async function snapshot(request) {
  if (!api) return;
  const elements = visible(api.getSceneElements(), api.getAppState());
  let png = "";
  if (elements.length) {
    const blob = await Ex.exportToBlob({ elements, appState: { ...api.getAppState(), exportBackground: true },
                                         files: api.getFiles(), mimeType: "image/png", maxWidthOrHeight: 1600 });
    png = await new Promise(res => { const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(blob); });
  }
  await call("POST", "/board/api/snapshot", { request, png, texts: textsOf(elements) });
}

async function look() {
  const b = document.getElementById("look");
  b.disabled = true;
  try {
    await snapshot("user");
    say("已经交给它看了");
  } catch (e) {
    say("没发出去：" + e.message, 4000);
  } finally {
    b.disabled = false;
  }
}

function applyAdded(ev) {
  if (ev.page && ev.page !== page) { say("它放到了另一页"); return; }
  const fresh = (ev.elements || []).filter(e => !known.has(e.id));
  if (!fresh.length) return;
  const files = Object.values(ev.files || {});
  if (files.length) api.addFiles(files);
  const elements = [...api.getSceneElements(), ...fresh];
  api.updateScene({ elements });
  for (const e of fresh) known.add(e.id);
  signature = "";  // ours now too: the next save includes them
  if (ev.version) version = ev.version;
  const first = fresh[0];
  latest = first ? first.id : latest;
  if (ev.focus !== false) api.scrollToContent(fresh, { fitToContent: false, animate: true });
  say(first && first.type === "image" ? "它放了一张图" : "它放了一张卡片");
}

function applyFocus(ev) {
  const all = api.getSceneElements().filter(e => !e.isDeleted);
  if (!all.length) return;
  let target = ev.target || "all";
  if (target === "latest") target = latest;
  const el = all.find(e => e.id === target);
  if (target === "all" || !el) api.scrollToContent(all, { fitToContent: true, animate: true });
  else api.scrollToContent([el], { fitToContent: false, animate: true });
}

function applyPan(ev) {
  const s = api.getAppState();
  const z = s.zoom ? s.zoom.value : 1;
  api.updateScene({ appState: { scrollX: s.scrollX - (ev.dx || 0) / z, scrollY: s.scrollY - (ev.dy || 0) / z } });
}

function applyZoom(ev) {
  const s = api.getAppState();
  const now = s.zoom ? s.zoom.value : 1;
  let value = ev.level ? Number(ev.level) : (ev.step === "out" ? now / 1.25 : now * 1.25);
  value = Math.max(0.2, Math.min(5, value));
  api.updateScene({ appState: { zoom: { value } } });
}

function paintTabs() {
  const bar = document.getElementById("pages");
  bar.textContent = "";
  for (const p of pages) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = p.title;
    b.className = "tab" + (p.id === page ? " current" : "");
    b.title = p.id === page ? "当前页（双击删除这一页）" : "翻到这一页";
    b.addEventListener("click", () => { if (p.id !== page) switchPage(p.id); });
    b.addEventListener("dblclick", () => deletePage(p.id));
    bar.appendChild(b);
  }
  const plus = document.createElement("button");
  plus.type = "button";
  plus.textContent = "＋";
  plus.className = "tab plus";
  plus.title = "开新的一页";
  plus.addEventListener("click", newPage);
  bar.appendChild(plus);
}

async function switchPage(id) {
  try {
    clearTimeout(saveTimer);
    await save();
    const r = await call("POST", "/board/api/page", { page: id });
    await showPage(r.page, r.pages);
  } catch (e) { say("没翻过去：" + e.message, 4000); }
}

async function newPage() {
  try {
    clearTimeout(saveTimer);
    await save();
    const r = await call("POST", "/board/api/page", { new: "" });
    await showPage(r.page, r.pages);
    say("新的一页");
  } catch (e) { say("没开成新页：" + e.message, 4000); }
}

async function deletePage(id) {
  const p = pages.find(x => x.id === id);
  if (!window.confirm(`删掉「${p ? p.title : id}」这一页？内容会留一份备份。`)) return;
  try {
    const r = await call("POST", "/board/api/page", { delete: id });
    await showPage(r.page, r.pages);
    say("删了");
  } catch (e) { say("没删成：" + e.message, 4000); }
}

async function showPage(id, list) {
  pages = list || pages;
  if (id && id !== page) {
    page = id;
    await reload();
  }
  paintTabs();
}

/** A page you have not moved around on yet (a line put things on it): show what is there. */
function firstLook(appState) {
  if (appState && (appState.scrollX || appState.scrollY)) return;  // where you were
  const all = api.getSceneElements().filter(e => !e.isDeleted);
  if (all.length) api.scrollToContent(all, { fitToContent: true });
}

async function reload() {
  const r = await call("GET", "/board/api/scene");
  version = r.version;
  if (r.pages) { pages = r.pages; }
  if (r.current) { page = r.current; }
  const elements = r.scene.elements || [];
  known = new Set(elements.map(e => e.id));
  api.updateScene({ elements, appState: r.scene.appState || {} });
  if (r.scene.files) api.addFiles(Object.values(r.scene.files));
  signature = sceneSignature(elements, api.getAppState());
  firstLook(r.scene.appState);
}

let lost = false;  // the last poll failed and the state line says so
async function poll() {
  for (;;) {
    try {
      const r = await call("GET", `/board/api/events?since=${seq}&wait=25`);
      if (lost) { lost = false; say("连上了"); }
      seq = r.seq;
      for (const ev of r.events || []) {
        if (ev.kind === "added") applyAdded(ev);
        else if (ev.kind === "cleared") { if (!ev.page || ev.page === page) { await reload(); say("这页清空了"); } }
        else if (ev.kind === "page") { await showPage(ev.current, ev.pages); }
        else if (ev.kind === "focus") { if (!ev.page || ev.page === page) applyFocus(ev); }
        else if (ev.kind === "pan") applyPan(ev);
        else if (ev.kind === "zoom") applyZoom(ev);
        else if (ev.kind === "snapshot") { try { await snapshot(ev.request); say("它看了一眼白板"); } catch (e) { say("截图没成：" + e.message, 4000); } }
      }
    } catch (e) {
      lost = true;
      say("连不上后台服务：" + e.message, 0);  // stays until a poll gets through (the service quit, or is restarting)
      await new Promise(res => setTimeout(res, 3000));
    }
  }
}

async function main() {
  if (!PROJECT || !TOKEN) { say("这页要由 voice-claude 打开（缺 project 或 token）", 0); return; }
  if (NAME) document.title = `${NAME} 白板 — voice-claude`;
  let initial = { elements: [], appState: {}, files: {} };
  try {
    const r = await call("GET", "/board/api/scene");
    version = r.version;
    seq = r.seq || 0;
    page = r.current || r.page || "";
    pages = r.pages || [];
    initial = { elements: r.scene.elements || [], appState: r.scene.appState || {}, files: r.scene.files || {} };
  } catch (e) {
    say("读不到白板：" + e.message, 0);
  }
  known = new Set(initial.elements.map(e => e.id));
  const root = ReactDOM.createRoot(document.getElementById("app"));
  root.render(React.createElement(Ex.Excalidraw, {
    langCode: "zh-CN",
    initialData: { ...initial, appState: { ...initial.appState, collaborators: new Map() } },
    excalidrawAPI: (a) => {
      api = a;
      signature = sceneSignature(api.getSceneElements(), api.getAppState());
      setTimeout(() => firstLook(initial.appState), 0);
      poll();
    },
    onChange: () => { if (api) scheduleSave(); },
    UIOptions: { canvasActions: { loadScene: false, saveToActiveFile: false, export: false, saveAsImage: true } },
  }));
  document.getElementById("look").addEventListener("click", look);
  paintTabs();
  window.addEventListener("beforeunload", () => { clearTimeout(saveTimer); save(); });
}

main();
