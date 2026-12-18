// waterrise's comment client for a running app (p-waaxaw).
//
// Served by the service at /app/<slug>/<a-id>/client.js and, through the app's
// dev server, at /__waterrise/client.js: the page loads it with
//
//     <script src="/__waterrise/client.js"></script>
//
// and talks only to its own origin, under the folder the script came from. The
// dev server forwards that folder to the service with the app's token.
//
// Alt+Shift+C (or the pill at the bottom right) starts picking: hover outlines
// an element with its component and source line, a click freezes it and opens
// a box; Ctrl+Enter saves the comment with where the element comes from:
// `data-ui-src` / `data-ui-call` (the Babel pass of the Vite plugin), the React
// components around it, its size and styles, the page, and what the app's
// `window.__waterriseContext()` returns.
//
// Plain DOM in a closed shadow root: nothing of the app's styles or scripts
// reaches in, and the overlay's events never reach the app (yeet's lessons: a
// dialog closes on a pointerdown outside it, and its focus trap would pull
// focus out of the box).
(() => {
  'use strict';
  if (window.__waterriseComments) return;
  const script = document.currentScript;
  const BASE = new URL('.', (script && script.src) || (location.origin + '/__waterrise/client.js')).pathname;
  const TEST = !!(script && script.hasAttribute('data-test'));
  const HOST_TAG = 'waterrise-comments';

  // ---------------------------------------------------------------- the service

  async function api(path, method = 'GET', body, headers) {
    const init = { method, credentials: 'same-origin', headers: Object.assign({}, headers || {}) };
    if (body instanceof Blob) init.body = body;
    else if (body !== undefined) { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
    const res = await fetch(BASE + path, init);
    const type = res.headers.get('Content-Type') || '';
    const out = type.includes('json') ? await res.json() : null;
    if (!res.ok) throw new Error((out && out.error) || res.statusText || String(res.status));
    return out;
  }

  // ---------------------------------------------------------------- an element

  const STYLE_KEYS = ['display', 'position', 'width', 'height', 'margin', 'padding', 'gap',
    'font-family', 'font-size', 'font-weight', 'line-height', 'letter-spacing',
    'color', 'background-color', 'border', 'border-radius', 'opacity', 'overflow', 'z-index'];

  const textOf = (el) => String((el && (el.innerText !== undefined ? el.innerText : el.textContent)) || '')
    .trim().replace(/\s+/g, ' ');
  const stamped = (el, attr) => { const at = el && el.closest && el.closest(`[${attr}]`); return at ? at.getAttribute(attr) : null; };

  function chainOf(el) {
    const out = [];
    for (let e = el; e && e !== document.documentElement && out.length < 12; e = e.parentElement) {
      const src = e.getAttribute && e.getAttribute('data-ui-src');
      if (src && out[out.length - 1] !== src) out.push(src);
    }
    return out;
  }

  function fiberOf(el) {
    for (let e = el; e; e = e.parentElement) {
      const key = Object.keys(e).find(k => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
      if (key) return e[key];
    }
    return null;
  }
  function nameOfType(type) {
    if (!type || typeof type === 'string') return null;
    if (typeof type === 'function') return type.displayName || type.name || null;
    if (type.displayName) return type.displayName;
    if (type.render) return nameOfType(type.render);
    if (type.type) return nameOfType(type.type);
    return null;
  }
  /** Where the nearest component around it was used: its data-ui-call prop,
   *  read from React's fiber when the component does not pass it on to the DOM. */
  function callOf(el) {
    for (let f = fiberOf(el); f; f = f.return) {
      if (typeof f.type === 'string' || !f.type) continue;
      const v = f.memoizedProps && f.memoizedProps['data-ui-call'];
      if (typeof v === 'string' && v) return v;
    }
    return null;
  }
  function componentsOf(el) {
    const out = [];
    for (let f = fiberOf(el); f && out.length < 12; f = f.return) {
      const n = nameOfType(f.type);
      if (n && /^[\w$.:-]{1,80}$/.test(n) && n !== out[out.length - 1]) out.push(n);
    }
    return out;
  }

  function selectorOf(el) {
    const parts = [];
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      if (e.id && !/^(radix-|:r|«r)/.test(e.id) && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) {
        parts.unshift('#' + CSS.escape(e.id));
        break;
      }
      const tag = e.tagName.toLowerCase();
      const parent = e.parentElement;
      const same = parent ? Array.from(parent.children).filter(c => c.tagName === e.tagName) : [];
      parts.unshift(same.length > 1 ? `${tag}:nth-of-type(${same.indexOf(e) + 1})` : tag);
    }
    return parts.join(' > ');
  }

  function themeOf() {
    const root = document.documentElement;
    if (root.classList.contains('dark') || root.dataset.theme === 'dark') return 'dark';
    if (root.classList.contains('light') || root.dataset.theme === 'light') return 'light';
    return matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }

  function appContext() {
    try {
      const fn = window.__waterriseContext;
      if (typeof fn !== 'function') return undefined;
      const v = fn();
      return v === undefined ? undefined : JSON.parse(JSON.stringify(v));
    } catch (e) {
      return { _error: String(e && e.message || e) };
    }
  }

  function pageInfo() {
    const out = { url: location.href, title: document.title,
      viewport: { width: innerWidth, height: innerHeight }, theme: themeOf() };
    const app = appContext();
    if (app !== undefined) out.app = app;
    return out;
  }

  /** What the comment is on, taken at the click. */
  function describe(el) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const styles = {};
    for (const k of STYLE_KEYS) { const v = cs.getPropertyValue(k); if (v) styles[k] = v; }
    const out = {
      selector: selectorOf(el), text: textOf(el).slice(0, 200), tag: el.tagName.toLowerCase(),
      chain: chainOf(el), components: componentsOf(el),
      rect: { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width), height: Math.round(r.height) },
      styles, page: pageInfo(),
    };
    const src = el.getAttribute('data-ui-src') || stamped(el, 'data-ui-src');
    const call = callOf(el) || stamped(el, 'data-ui-call');
    if (src) out.src = src;
    if (call) out.call = call;
    return out;
  }

  /** The element an anchor names, if the page shows it now. */
  function findAnchor(a) {
    if (!a) return null;
    try {
      const el = document.querySelector(a.selector);
      if (el && (!a.src || el.getAttribute('data-ui-src') === a.src || stamped(el, 'data-ui-src') === a.src)) return el;
    } catch (e) { /* a selector the page no longer parses */ }
    if (!a.src) return null;
    const all = Array.from(document.querySelectorAll(`[data-ui-src="${CSS.escape(a.src)}"]`));
    return all.find(e => textOf(e).slice(0, 200) === a.text) || (all.length === 1 ? all[0] : null);
  }

  // ---------------------------------------------------------------- a picture

  // A webview cannot take a screenshot from a script: the picture is rendered
  // from the DOM (p-waaxaw d-picture). The element, cloned with its computed
  // styles inlined, padded 24 px on its background, in an SVG foreignObject,
  // drawn to a canvas. Right for most UI; fonts the page loaded, pseudo-
  // elements and cross-origin images may come out otherwise, which is why the
  // anchor's styles and text always go with it.
  const PAD = 24;
  const MAX_NODES = 2500;
  const MAX_PIXELS = 4e6;

  function backgroundOf(el) {
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const bg = getComputedStyle(e).backgroundColor;
      if (bg && bg !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(bg)) return bg;
    }
    return '#ffffff';
  }

  function styled(node, count) {
    if (node.nodeType === 3) return node.cloneNode(false);
    if (node.nodeType !== 1 || ++count.n > MAX_NODES) return null;
    const tag = node.tagName.toLowerCase();
    if (tag === 'script' || tag === 'noscript' || tag === HOST_TAG || tag === 'template') return null;
    let out;
    if (tag === 'canvas') {
      out = document.createElement('img');
      try { out.src = node.toDataURL(); } catch (e) { /* tainted: left blank */ }
    } else if (tag === 'img') {
      out = document.createElement('img');
      try {
        if (node.complete && node.naturalWidth) {
          const c = document.createElement('canvas');
          c.width = node.naturalWidth; c.height = node.naturalHeight;
          c.getContext('2d').drawImage(node, 0, 0);
          out.src = c.toDataURL();
        }
      } catch (e) { /* another origin's image: left out */ }
    } else if (tag === 'iframe' || tag === 'video') {
      out = document.createElement('div');
    } else {
      out = node.cloneNode(false);
      for (const a of Array.from(out.attributes)) if (/^on/i.test(a.name)) out.removeAttribute(a.name);
    }
    const cs = getComputedStyle(node);
    let css = '';
    for (let i = 0; i < cs.length; i++) { const k = cs[i]; css += `${k}:${cs.getPropertyValue(k)};`; }
    out.setAttribute('style', css);
    if (tag === 'input' || tag === 'textarea') out.setAttribute('value', node.value);
    if (tag === 'textarea') out.textContent = node.value;
    if (tag === 'select') {
      const o = node.options[node.selectedIndex];
      return Object.assign(document.createElement('span'), { textContent: o ? o.text : '' });
    }
    if (tag !== 'img' && tag !== 'canvas' && tag !== 'iframe' && tag !== 'video') {
      for (const c of (node.shadowRoot ? node.shadowRoot.childNodes : node.childNodes)) {
        const k = styled(c, count);
        if (k) out.append(k);
      }
    }
    return out;
  }

  /** A picture of `el` (and 24 px around it), as a Blob: PNG, or the SVG it
   *  was drawn from where the canvas may not be read. Null if it cannot be made. */
  async function picture(el) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const w = Math.ceil(r.width + 2 * PAD), hgt = Math.ceil(r.height + 2 * PAD);
    if (w * hgt > MAX_PIXELS) return null;
    const count = { n: 0 };
    const clone = styled(el, count);
    if (!clone || count.n > MAX_NODES) return null;
    for (const k of ['margin', 'position', 'left', 'top', 'right', 'bottom', 'transform', 'inset'])
      clone.style.removeProperty(k);
    clone.style.margin = '0';
    clone.style.width = `${r.width}px`;
    clone.style.height = `${r.height}px`;
    clone.style.boxSizing = 'border-box';
    const wrap = document.createElement('div');
    wrap.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml');
    wrap.setAttribute('style', `box-sizing:border-box;padding:${PAD}px;width:${w}px;height:${hgt}px;background:${backgroundOf(el)};overflow:hidden;`);
    wrap.append(clone);
    const xml = new XMLSerializer().serializeToString(wrap);
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${hgt}"><foreignObject x="0" y="0" width="100%" height="100%">${xml}</foreignObject></svg>`;
    const svgBlob = new Blob([svg], { type: 'image/svg+xml' });
    try {
      const img = new Image();
      img.decoding = 'sync';
      await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg); });
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const c = document.createElement('canvas');
      c.width = Math.round(w * dpr); c.height = Math.round(hgt * dpr);
      const ctx = c.getContext('2d');
      ctx.scale(dpr, dpr);
      ctx.drawImage(img, 0, 0);
      const png = await new Promise(ok => { try { c.toBlob(ok, 'image/png'); } catch (e) { ok(null); } });
      return png || svgBlob;
    } catch (e) {
      return svgBlob;
    }
  }

  async function upload(blob, name) {
    const ext = blob.type === 'image/svg+xml' ? 'svg' : 'png';
    const res = await api('upload', 'POST', blob, { 'X-Filename': encodeURIComponent(`${name}.${ext}`) });
    return res.file;
  }

  // ---------------------------------------------------------------- the overlay

  const CSS_TEXT = `
:host { all: initial; }
* { box-sizing: border-box; font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
.layer { position: fixed; inset: 0; pointer-events: none; z-index: 2147483646; }
.outline { position: fixed; border: 2px solid #7c3aed; background: rgba(124,58,237,.10); border-radius: 3px; pointer-events: none; display: none; }
.outline.frozen { background: rgba(124,58,237,.18); }
.tip { position: fixed; max-width: min(520px, 90vw); background: #15171c; color: #ececea; font: 11px/1.35 ui-monospace, monospace; padding: 4px 7px; border-radius: 4px; pointer-events: none; display: none; white-space: pre-wrap; word-break: break-all; }
.pill { position: fixed; right: 12px; bottom: 12px; display: flex; align-items: center; gap: 2px; pointer-events: auto; background: #15171c; color: #ececea; border-radius: 999px; padding: 3px; font-size: 12px; opacity: .88; }
.pill:hover, .pill:focus-within { opacity: 1; }
.pill button { all: unset; cursor: pointer; padding: 4px 10px; border-radius: 999px; font: 600 12px ui-sans-serif, system-ui; }
.pill button:hover, .pill button.on, .pill button:focus-visible { background: #7c3aed; color: #fff; }
.dot { width: 8px; height: 8px; border-radius: 50%; margin: 0 6px 0 4px; background: #545a66; }
.dot.on { background: #34c759; box-shadow: 0 0 0 3px rgba(52,199,89,.25); }
.card { position: fixed; width: min(400px, calc(100vw - 24px)); background: #fff; color: #15171c; border: 1px solid #d9dad6; border-radius: 8px; padding: 10px; pointer-events: auto; font-size: 13px; box-shadow: 0 8px 28px rgba(0,0,0,.25); }
.where { font: 11px/1.4 ui-monospace, monospace; color: #545a66; margin-bottom: 6px; white-space: pre-wrap; word-break: break-all; max-height: 7em; overflow: auto; }
textarea { width: 100%; min-height: 78px; resize: vertical; font: 13px/1.4 ui-sans-serif, system-ui; padding: 6px; border: 1px solid #d9dad6; border-radius: 5px; color: #15171c; background: #fff; }
textarea:focus { outline: 2px solid #7c3aed; outline-offset: -1px; }
.row { display: flex; gap: 6px; margin-top: 8px; align-items: center; flex-wrap: wrap; }
.grow { flex: 1; }
.btn { all: unset; cursor: pointer; padding: 4px 9px; border-radius: 5px; border: 1px solid #d9dad6; font: 500 12px ui-sans-serif, system-ui; color: #15171c; background: #fff; }
.btn:hover, .btn:focus-visible { background: #e6e6e1; }
.btn.primary { background: #15171c; color: #f5f5f2; border-color: #15171c; }
.btn.primary:hover, .btn.primary:focus-visible { background: #7c3aed; border-color: #7c3aed; }
.hint { font-size: 11px; color: #545a66; margin-top: 4px; }
.error { color: #c4291c; font-size: 12px; }
.count { min-width: 1.2em; text-align: center; }
.panel { position: fixed; right: 12px; bottom: 52px; width: min(440px, calc(100vw - 24px)); max-height: min(72vh, 680px); overflow: auto; background: #fff; color: #15171c; border: 1px solid #d9dad6; border-radius: 8px; pointer-events: auto; box-shadow: 0 8px 28px rgba(0,0,0,.25); font-size: 13px; }
.panel > header { position: sticky; top: 0; z-index: 1; background: #fff; display: flex; gap: 6px; align-items: center; padding: 8px 10px; border-bottom: 1px solid #d9dad6; }
.panel > header b { flex: 1; }
.thread { padding: 8px 10px; border-bottom: 1px solid #ecece8; }
.thread.resolved { opacity: .7; }
.meta { display: flex; gap: 6px; align-items: center; font-size: 11px; color: #545a66; flex-wrap: wrap; }
.src { font: 11px ui-monospace, monospace; color: #545a66; word-break: break-all; }
.msg { margin: 4px 0 0 0; padding-left: 8px; border-left: 2px solid #d9dad6; white-space: pre-wrap; overflow-wrap: anywhere; }
.msg.agent { border-color: #7c3aed; }
.msg .who { font-size: 11px; color: #545a66; }
.chip { display: inline-block; padding: 0 6px; border-radius: 999px; font: 600 10px/16px ui-sans-serif, system-ui; letter-spacing: .03em; color: #fff; background: #545a66; }
.chip.agent { background: #c4291c; } .chip.user { background: #1d5fb8; } .chip.claimed { background: #9a5b00; } .chip.resolved { background: #1f7a3a; }
.reply textarea { min-height: 44px; margin-top: 6px; }
.empty { padding: 14px 10px; color: #545a66; }
.more { padding: 6px 10px; text-align: center; }
.detached { font-size: 12px; color: #9a5b00; margin-bottom: 6px; }
.pin { position: fixed; min-width: 20px; height: 20px; margin: -10px 0 0 -10px; padding: 0 5px; border-radius: 10px; background: #7c3aed; color: #fff; font: 700 11px/20px ui-sans-serif, system-ui; text-align: center; pointer-events: auto; cursor: pointer; box-shadow: 0 0 0 2px #fff; }
.pin.user { background: #1d5fb8; } .pin.claimed { background: #9a5b00; }
.leases { flex-basis: 100%; font: 11px ui-monospace, monospace; color: #9a5b00; overflow-wrap: anywhere; }
.flash { position: fixed; border: 3px solid #f2a33a; border-radius: 4px; pointer-events: none; animation: wr-flash 1.6s ease-out forwards; }
@keyframes wr-flash { 0%, 60% { opacity: 1; } 100% { opacity: 0; } }
.thread.flashed { background: #fff6e0; }
.ask { margin-top: 6px; display: grid; gap: 4px; }
.ask label { display: flex; gap: 6px; align-items: center; cursor: pointer; }
.answered li.picked { font-weight: 600; }
.answered { margin: 4px 0 0 18px; padding: 0; font-size: 12px; color: #545a66; }
.restart { position: fixed; left: 50%; top: 18px; transform: translateX(-50%); width: min(420px, calc(100vw - 24px)); background: #15171c; color: #ececea; border-radius: 10px; padding: 14px 16px; pointer-events: auto; box-shadow: 0 10px 34px rgba(0,0,0,.35); font-size: 13px; }
.restart h2 { all: unset; display: block; font: 600 14px ui-sans-serif, system-ui; margin-bottom: 6px; }
.restart ul { margin: 0 0 10px 18px; padding: 0; color: #c9cbd1; }
.restart .secs { font: 600 22px ui-monospace, monospace; color: #f2a33a; }
.restart .btn { color: #ececea; background: transparent; border-color: #545a66; }
.restart .btn:hover, .restart .btn:focus-visible { background: #2a2d35; }
.restart .btn.primary { background: #7c3aed; border-color: #7c3aed; color: #fff; }
.pill button.pending { background: #9a5b00; color: #fff; }
.pill button[hidden] { display: none; }
`;

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) el.append(c);
    return el;
  }

  // ---------------------------------------------------------------- drafts

  /** What the user is typing: the open box (its text and anchor) and the
   *  replies being written, by thread. Kept in localStorage on every keystroke
   *  and by the service, throttled; read back from the newer of the two. */
  class Drafts {
    constructor() {
      this.key = 'waterrise:draft:' + BASE;
      this.d = { box: null, replies: {} };
      this.timer = null;
    }

    async load() {
      let local = null, remote = null;
      try { local = JSON.parse(localStorage.getItem(this.key) || 'null'); } catch (e) { /* storage off */ }
      try { remote = await api('draft'); } catch (e) { /* the service is away */ }
      const pick = [local, remote && remote.draft ? { ...remote.draft, at: remote.at } : null]
        .filter(x => x && typeof x === 'object')
        .sort((a, b) => String(b.at || '').localeCompare(String(a.at || '')))[0];
      if (pick) this.d = { box: pick.box || null, replies: pick.replies || {} };
      return pick ? this.d : null;
    }

    reply(id) { return (this.d.replies || {})[id] || ''; }
    setReply(id, text) {
      if (text) this.d.replies[id] = text; else delete this.d.replies[id];
      this.save();
    }
    setBox(box) {
      this.d.box = box && (box.text || '').trim() ? box : null;
      this.save();
    }

    empty() { return !this.d.box && !Object.keys(this.d.replies || {}).length; }

    save() {
      const at = new Date().toISOString();
      try {
        if (this.empty()) localStorage.removeItem(this.key);
        else localStorage.setItem(this.key, JSON.stringify({ ...this.d, at }));
      } catch (e) { /* storage off: the service still has it */ }
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.flush(), 400);
    }

    /** Now: before a restart, and on leaving the page. */
    flush() {
      clearTimeout(this.timer);
      this.timer = null;
      const req = this.empty() ? api('draft', 'DELETE') : api('draft', 'PUT', { draft: this.d });
      return req.catch(() => {});
    }
  }

  class Overlay {
    constructor() {
      this.host = document.createElement(HOST_TAG);
      this.root = this.host.attachShadow({ mode: 'closed' });
      this.layer = h('div', { class: 'layer' });
      this.outline = h('div', { class: 'outline' });
      this.tip = h('div', { class: 'tip' });
      this.dot = h('span', { class: 'dot', title: 'No agent is waiting on these comments' });
      this.pickBtn = h('button', { title: 'Pick an element to comment on (Alt+Shift+C)' }, '✎ Comment');
      this.listBtn = h('button', { class: 'count', title: 'The comments on this app, and the agents\' answers' }, '0');
      this.pendingBtn = h('button', { class: 'pending', hidden: true, title: 'The agent asked to restart the app' }, 'Restart pending · Restart now');
      this.pendingBtn.addEventListener('click', () => this.answerRestart('now'));
      this.pill = h('div', { class: 'pill' }, this.dot, this.pendingBtn, this.pickBtn, this.listBtn);
      this.pins = h('div');
      const style = h('style');
      style.textContent = CSS_TEXT;
      this.root.append(style, this.layer);
      this.layer.append(this.pins, this.outline, this.tip, this.pill);
      this.picking = false;
      this.hovered = null;
      this.frozen = null;
      this.card = null;
      this.threads = [];
      this.panel = null;
      this.rows = new Map();       // thread id -> its element in the panel, kept across refreshes
      this.alsoShow = new Set();   // resolved threads shown all the same: opened by a link
      this.showResolved = false;   // "N resolved · show" at the end of the panel
      this.drafts = new Drafts();
      this.pickBtn.addEventListener('click', () => this.setPicking(!this.picking));
      this.listBtn.addEventListener('click', () => (this.panel ? this.closePanel() : this.openPanel()));
      document.documentElement.append(this.host);
      this.fence();
      addEventListener('keydown', (e) => this.onKey(e), true);
      addEventListener('pointermove', (e) => this.onMove(e), true);
      addEventListener('scroll', () => this.redraw(), true);
      addEventListener('resize', () => this.redraw());
      setInterval(() => this.keepHost(), 1000);
      setInterval(() => this.drawPins(), 700);       // the app moves things on its own
      addEventListener('hashchange', () => this.fromHash());
      this.restore().then(() => this.fromHash());
      this.listen();
    }

    /** `#waterrise=c3` (Open in app, from the planning page): that thread, and its element. */
    async fromHash() {
      const m = /[#&]waterrise=(c\d+)/.exec(location.hash);
      if (!m) return;
      if (!this.threads.length) await this.refresh();
      this.openPanel(m[1]);
      const t = this.threads.find(x => x.id === m[1]);
      if (t) this.show(t);
    }

    // ---- pins, and showing a thread's element

    drawPins() {
      const open = this.threads.filter(t => !t.resolved && t.anchor);
      const pins = [];
      for (const t of open) {
        const el = findAnchor(t.anchor);
        if (!el) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) continue;
        if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
        const kind = t.claimed ? 'claimed' : t.waits_on === 'user' ? 'user' : '';
        const who = t.claimed ? `\n${t.claimed.by} is on it` + ((t.leases || []).length ? ': ' + t.leases.join(', ') : '') : '';
        const pin = h('div', { class: 'pin ' + kind, title: `${t.id}: ${String(t.text || '').slice(0, 80)}${who}`,
          'data-pin': t.id, onclick: () => this.openPanel(t.id) }, t.id.slice(1));
        pin.style.left = `${Math.max(10, r.left)}px`;
        pin.style.top = `${Math.max(10, r.top)}px`;
        pins.push(pin);
      }
      // Replaced only when they change, so a pin under the mouse stays clickable.
      const sig = pins.map(p => p.dataset.pin + p.className + p.title + p.style.left + p.style.top).join('|');
      if (sig !== this.pinSig) { this.pins.replaceChildren(...pins); this.pinSig = sig; }
    }

    /** Scroll a thread's element into view and flash it. */
    show(t) {
      const el = findAnchor(t.anchor);
      if (!el) return false;
      el.scrollIntoView({ block: 'center', behavior: 'instant' });
      const r = el.getBoundingClientRect();
      const f = h('div', { class: 'flash' });
      Object.assign(f.style, { left: `${r.left - 3}px`, top: `${r.top - 3}px`, width: `${r.width + 6}px`, height: `${r.height + 6}px` });
      this.layer.append(f);
      setTimeout(() => f.remove(), 1700);
      return true;
    }

    // ---- the service: threads, and hearing of changes

    async refresh() {
      try {
        const view = await api('comments');
        this.threads = view.threads || [];
        this.pictures = view.pictures !== false;
      } catch (e) {
        return;
      }
      this.answerCaptures();
      const open = this.threads.filter(t => !t.resolved).length;
      this.listBtn.textContent = String(open);
      this.listBtn.title = `${open} open comment${open === 1 ? '' : 's'}, ${this.threads.length - open} resolved`;
      if (this.panel) this.fillPanel();
      this.drawPins();
      this.refreshRestart();
      try {
        const l = await api('listening');
        this.dot.classList.toggle('on', !!l.listening);
        this.dot.title = l.listening ? 'An agent is waiting on these comments' : 'No agent is waiting on these comments';
      } catch (e) { /* next time */ }
    }

    async listen() {
      let since = '';
      for (;;) {
        try {
          const ev = await api('events?since=' + encodeURIComponent(since));
          if (ev.signature !== since) { since = ev.signature; await this.refresh(); }
        } catch (e) {
          await new Promise(r => setTimeout(r, 3000));   // the dev server or the service restarts
        }
      }
    }

    // ---- a restart the agent asked for: the user's consent (p-waaxaw s6-4)

    async refreshRestart() {
      let v;
      try { v = await api('restart'); } catch (e) { return; }
      this.restartView = v;
      const asking = v.pending && v.remaining !== null && v.remaining !== undefined;
      this.pendingBtn.hidden = !(v.pending && !asking);
      if (!asking) { this.closeRestart(); return; }
      this.drafts.flush();               // the app may go away in a moment
      this.showRestart(v);
    }

    showRestart(v) {
      const end = Date.now() + v.remaining * 1000;
      if (!this.restartBox) {
        const stop = v.restart === 'stop';
        this.restartSecs = h('span', { class: 'secs' });
        this.restartList = h('ul');
        const now = h('button', { class: 'btn primary' }, stop ? 'Stop now' : 'Restart now');
        const later = h('button', { class: 'btn' }, 'Not now');
        now.addEventListener('click', () => this.answerRestart('now'));
        later.addEventListener('click', () => this.answerRestart('later'));
        this.restartBox = h('div', { class: 'restart', role: 'alertdialog', 'aria-label': 'The app is about to restart' },
          h('h2', {}, stop ? 'Claude needs to stop the app' : 'Claude needs to restart the app'), this.restartList,
          h('div', { class: 'row' }, h('span', { class: 'grow' }, stop ? 'Stopping in ' : 'Restarting in ', this.restartSecs), later, now));
        this.restartBox.addEventListener('keydown', (e) => {
          if (e.key === 'Enter') { e.preventDefault(); this.answerRestart('now'); }
          if (e.key === 'Escape') { e.preventDefault(); this.answerRestart('later'); }
        });
        this.layer.append(this.restartBox);
        now.focus();
      }
      this.restartList.replaceChildren(...(v.reasons || []).map(r => h('li', {}, r.reason || 'a change',
        r.thread ? h('span', { class: 'hint' }, ` (${r.thread})`) : null)));
      clearInterval(this.restartTimer);
      const draw = () => {
        const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
        this.restartSecs.textContent = `${left} s`;
        if (left === 0) { clearInterval(this.restartTimer); this.drafts.flush(); }
      };
      draw();
      this.restartTimer = setInterval(draw, 250);
    }

    closeRestart() {
      clearInterval(this.restartTimer);
      if (this.restartBox) { this.restartBox.remove(); this.restartBox = null; }
    }

    async answerRestart(what) {
      await this.drafts.flush();
      try { await api('restart', 'POST', { answer: what }); } catch (e) { /* it went on already */ }
      this.refreshRestart();
    }

    // ---- captures: an agent asks to see an element (app_look)

    async answerCaptures() {
      let pending = [];
      try { pending = (await api('captures')).captures || []; } catch (e) { return; }
      for (const req of pending) {
        if ((this.answering = this.answering || new Set()).has(req.id)) continue;
        this.answering.add(req.id);
        const el = findAnchor(req.anchor);
        const body = { found: !!el };
        if (!el) body.why = 'not on the page';
        else {
          const d = describe(el);
          body.rect = d.rect;
          body.styles = d.styles;
          if (this.pictures !== false) {
            try { const blob = await picture(el); if (blob) body.picture = await upload(blob, `look-${req.comment}`); }
            catch (e) { body.why = 'no picture: ' + (e && e.message || e); }
          }
        }
        try { await api(`captures/${req.id}`, 'POST', body); } catch (e) { /* it waited too long */ }
      }
    }

    // ---- drafts: nothing typed is lost (p-waaxaw s3-2)

    async restore() {
      const d = await this.drafts.load();
      if (!d) return;
      if (d.box && (d.box.text || '').trim()) {
        const el = findAnchor(d.box.anchor);
        this.compose(el, d.box);
      }
      if (d.replies && Object.values(d.replies).some(v => (v || '').trim())) {
        await this.refresh();
        this.openPanel();
      }
    }

    // ---- the panel: every thread, updated in place

    openPanel(at) {
      if (!this.panel) {
        this.panelList = h('div');
        this.panel = h('div', { class: 'panel', role: 'region', 'aria-label': 'Comments on this app' },
          h('header', {}, h('b', {}, 'Comments'),
            h('button', { class: 'btn', onclick: () => this.closePanel(), title: 'Close (Esc)' }, 'Close')),
          this.panelList);
        this.layer.append(this.panel);
        this.listBtn.classList.add('on');
      }
      // A link to a resolved thread (#waterrise=c3, a pin) shows it, though resolved ones are hidden.
      if (at) this.alsoShow.add(at);
      this.fillPanel();
      const row = at && this.rows.get(at);
      if (row) {
        row.el.scrollIntoView({ block: 'nearest' });
        row.el.classList.add('flashed');
        setTimeout(() => row.el.classList.remove('flashed'), 1600);
      }
    }

    closePanel() {
      if (!this.panel) return;
      this.panel.remove();
      this.panel = null;
      this.rows.clear();
      this.alsoShow.clear();
      this.listBtn.classList.remove('on');
    }

    /** One element per thread, keyed by its id. A refresh redraws a thread's
     *  head and messages only when they changed, and never its reply box.
     *  Resolved threads leave the list (amos, p-waaxaw c4): a line at its end
     *  shows them again, for this page load, to reopen one. */
    fillPanel() {
      const resolved = this.threads.filter(t => t.resolved).length;
      const order = this.threads.filter(t => !t.resolved || this.showResolved || this.alsoShow.has(t.id))
        .sort((a, b) => (a.resolved ? 1 : 0) - (b.resolved ? 1 : 0));
      const keep = new Set(order.map(t => t.id));
      for (const [id, row] of this.rows) if (!keep.has(id)) { row.el.remove(); this.rows.delete(id); }
      let prev = null;
      for (const t of order) {
        let row = this.rows.get(t.id);
        if (!row) { row = this.threadRow(t); this.rows.set(t.id, row); }
        const sig = JSON.stringify([t.replies, t.resolved, t.claimed, t.leases, t.waits_on, t.text, t.question]);
        if (row.sig !== sig) { this.drawThread(row, t); row.sig = sig; }
        // Moved only when out of place: moving an element blurs what is in it.
        const want = prev ? prev.nextSibling : this.panelList.firstChild;
        if (want !== row.el) this.panelList.insertBefore(row.el, want);
        prev = row.el;
      }
      if (!order.length) {
        if (!this.panelEmpty) this.panelEmpty = h('div', { class: 'empty' });
        this.panelEmpty.textContent = resolved ? 'No open comments.' : 'No comments yet. ✎ Comment, then click an element.';
        if (!this.panelEmpty.isConnected) this.panelList.append(this.panelEmpty);
      } else if (this.panelEmpty) this.panelEmpty.remove();
      if (!this.panelMore) {
        this.panelMoreBtn = h('button', { class: 'btn', 'data-show-resolved': '', onclick: () => {
          this.showResolved = !this.showResolved;
          this.fillPanel();
        } });
        this.panelMore = h('div', { class: 'more' }, this.panelMoreBtn);
      }
      if (resolved) {
        this.panelMoreBtn.textContent = this.showResolved ? 'Hide resolved' : `${resolved} resolved · show`;
        this.panelList.append(this.panelMore);   // always last
      } else {
        this.showResolved = false;
        this.panelMore.remove();
      }
    }

    threadRow(t) {
      const head = h('div', { class: 'meta' });
      const body = h('div');
      const ta = h('textarea', { placeholder: 'Reply', 'aria-label': `Reply to ${t.id}` });
      ta.value = this.drafts.reply(t.id);
      const error = h('div', { class: 'error', role: 'alert' });
      const send = async () => {
        if (!ta.value.trim()) return;
        error.textContent = '';
        try {
          await api(`comments/${t.id}/reply`, 'POST', { text: ta.value });
          ta.value = '';
          this.drafts.setReply(t.id, '');
          this.refresh();
        } catch (e) { error.textContent = 'Not sent: ' + (e && e.message || e); }
      };
      ta.addEventListener('input', () => this.drafts.setReply(t.id, ta.value));
      ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
      const ask = h('div');
      const resolveBtn = h('button', { class: 'btn resolve' });
      const showBtn = h('button', { class: 'btn show', title: 'Scroll to the element and flash it' }, 'Show');
      const row = { el: null, head, body, ask, ta, resolveBtn, showBtn, sig: null, t };
      showBtn.addEventListener('click', () => {
        if (!this.show(row.t)) error.textContent = 'Its element is not on the page now.';
      });
      resolveBtn.addEventListener('click', async () => {
        error.textContent = '';
        try {
          await api(`comments/${row.t.id}/resolve`, 'PUT', { resolved: !row.t.resolved });
          if (!row.t.resolved) this.alsoShow.delete(row.t.id);   // resolved now: it leaves the list
          this.refresh();
        } catch (e) { error.textContent = 'Not saved: ' + (e && e.message || e); }
      });
      const reply = h('div', { class: 'reply' }, ta, error,
        h('div', { class: 'row' }, showBtn, resolveBtn, h('span', { class: 'grow hint' }, 'Ctrl+Enter sends'),
          h('button', { class: 'btn primary send', onclick: send }, 'Send')));
      row.el = h('div', { class: 'thread', 'data-thread': t.id }, head, body, ask, reply);
      return row;
    }

    /** The agent's open question with options: answered with a click. */
    drawAsk(row, t) {
      const q = t.question !== undefined ? (t.replies || [])[t.question] : null;
      if (!q || !q.ask || !Array.isArray(q.ask.options)) { row.ask.replaceChildren(); return; }
      const multiple = !!q.ask.multiple;
      const name = `ask-${t.id}-${t.question}`;
      const inputs = q.ask.options.map((o, n) => h('input', { type: multiple ? 'checkbox' : 'radio', name, value: String(n) }));
      const go = h('button', { class: 'btn primary', disabled: true }, 'Send choice');
      inputs.forEach(x => x.addEventListener('change', () => { go.disabled = !inputs.some(y => y.checked); }));
      go.addEventListener('click', async () => {
        const pick = inputs.filter(x => x.checked).map(x => Number(x.value));
        if (!pick.length) return;
        try { await api(`comments/${t.id}/reply`, 'POST', { pick, text: row.ta.value }); row.ta.value = ''; this.drafts.setReply(t.id, ''); this.refresh(); }
        catch (e) { go.textContent = 'Not sent: ' + (e && e.message || e); }
      });
      row.ask.replaceChildren(h('div', { class: 'ask', role: multiple ? 'group' : 'radiogroup' },
        q.ask.options.map((o, n) => h('label', {}, inputs[n], String(o))),
        h('div', { class: 'row' }, h('span', { class: 'grow hint' }, multiple ? 'Pick any, or reply in your own words' : 'Pick one, or reply in your own words'), go)));
    }

    drawThread(row, t) {
      const state = t.resolved ? ['resolved', 'resolved'] : t.claimed ? [`${t.claimed.by} is on it`, 'claimed']
        : t.waits_on === 'agent' ? ['waiting for the agent', 'agent'] : ['the agent answered', 'user'];
      const a = t.anchor || {};
      row.head.replaceChildren(h('span', { class: 'chip ' + state[1] }, state[0]), h('span', {}, t.id),
        a.src ? h('span', { class: 'src' }, a.src) : a.tag ? h('span', { class: 'src' }, `<${a.tag}>`) : null,
        !t.resolved && (t.leases || []).length ? h('span', { class: 'leases', 'data-leases': t.id, title: 'Files its agent holds: no other agent edits them now' },
          'editing ' + t.leases.join(', ')) : null);
      const msgs = [{ by: 'user', text: t.text, at: t.at }].concat(t.replies || []);
      row.body.replaceChildren(...msgs.map((m, i) => {
        const asked = m.ask && Array.isArray(m.ask.options) && i - 1 !== t.question;
        const answer = asked ? msgs.slice(i + 1).find(x => x.by === 'user') : null;
        const picked = new Set((answer && answer.picked) || []);
        return h('div', { class: 'msg ' + (m.by === 'agent' ? 'agent' : 'user') },
          h('div', { class: 'who' }, m.by === 'agent' ? 'agent' : 'you',
            m.proposed === 'wontfix' ? " · won't fix" : m.done ? ' · done' : ''),
          String(m.text || ''),
          asked ? h('ul', { class: 'answered' }, m.ask.options.map((o, n) => h('li', { class: picked.has(n) ? 'picked' : '' }, (picked.has(n) ? '✓ ' : '') + o))) : null);
      }));
      row.t = t;
      row.el.classList.toggle('resolved', !!t.resolved);
      row.resolveBtn.textContent = t.resolved ? 'Reopen' : '✓ Resolve';
      row.resolveBtn.title = t.resolved ? 'Open it again' : 'Done with it: the thread closes';
      row.showBtn.hidden = !t.anchor;
      this.drawAsk(row, t);
    }

    /** The overlay's own events stay its own. */
    fence() {
      for (const type of ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'dblclick', 'contextmenu',
        'keydown', 'keyup', 'keypress', 'beforeinput', 'input', 'wheel', 'touchstart', 'touchend', 'paste', 'copy', 'cut']) {
        this.host.addEventListener(type, (e) => e.stopPropagation());
      }
      // A dialog's focus trap listens for focus leaving it: focus going into
      // the overlay, or coming back out of it, is not the app's business.
      for (const type of ['focusin', 'focusout', 'focus', 'blur']) {
        addEventListener(type, (e) => {
          if (this.ours(e) || e.relatedTarget === this.host) e.stopImmediatePropagation();
        }, true);
      }
      for (const type of ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'dblclick', 'contextmenu']) {
        addEventListener(type, (e) => this.swallow(e), true);
      }
    }

    ours(e) { return e.composedPath().includes(this.host); }

    /** An app that replaces <html>'s children (or the body) must not lose it. */
    keepHost() { if (!this.host.isConnected) document.documentElement.append(this.host); }

    // ---- picking

    setPicking(on) {
      this.picking = on;
      this.pickBtn.classList.toggle('on', on);
      document.documentElement.style.cursor = on ? 'crosshair' : '';
      if (!on) {
        this.hovered = null;
        if (!this.card) this.outline.style.display = 'none';
        this.tip.style.display = 'none';
      }
    }

    onMove(e) {
      if (!this.picking || this.card || this.ours(e)) return;
      const el = document.elementFromPoint(e.clientX, e.clientY);
      if (!el || el === this.host) return;
      this.hovered = el;
      this.draw(el, false);
      const src = el.getAttribute('data-ui-src') || stamped(el, 'data-ui-src');
      const call = stamped(el, 'data-ui-call');
      this.tip.textContent = [
        `<${el.tagName.toLowerCase()}>  ${componentsOf(el).slice(0, 3).join(' ‹ ')}`,
        src || '(no source stamp)',
        call && call !== src ? `used at ${call}` : '',
      ].filter(Boolean).join('\n');
      this.tip.style.display = 'block';
      const r = el.getBoundingClientRect();
      const below = r.bottom + 66 < innerHeight;
      this.tip.style.left = `${Math.max(4, Math.min(r.left, innerWidth - 530))}px`;
      this.tip.style.top = below ? `${r.bottom + 6}px` : `${Math.max(4, r.top - 6 - this.tip.offsetHeight)}px`;
    }

    swallow(e) {
      if (!this.picking || this.ours(e)) return;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      if (e.type === 'click' && !this.card) {
        const el = this.hovered || document.elementFromPoint(e.clientX, e.clientY);
        if (el && el !== this.host) this.compose(el);
      }
    }

    onKey(e) {
      if (e.altKey && e.shiftKey && (e.code === 'KeyC' || e.key === 'C' || e.key === 'c')) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (this.card) { this.repick = this.cardText && this.cardText.value; this.closeCard(false); }
        this.setPicking(!this.picking);
        return;
      }
      if (e.key === 'Escape' && (this.picking || this.card || (this.panel && this.ours(e)))) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (this.card) this.closeCard(true);
        else if (this.picking) this.setPicking(false);
        else this.closePanel();
      }
    }

    draw(el, frozen) {
      const r = el.getBoundingClientRect();
      Object.assign(this.outline.style, { display: 'block', left: `${r.left - 2}px`, top: `${r.top - 2}px`,
        width: `${r.width + 4}px`, height: `${r.height + 4}px` });
      this.outline.classList.toggle('frozen', frozen);
    }

    redraw() {
      if (this.card && this.frozen && this.frozen.isConnected) { this.draw(this.frozen, true); this.place(this.card, this.frozen); }
    }

    place(card, el) {
      const r = el.getBoundingClientRect();
      const w = card.offsetWidth || 400, hgt = card.offsetHeight || 200;
      let top = r.bottom + 8;
      if (top + hgt > innerHeight - 8) top = Math.max(8, r.top - hgt - 8);
      card.style.left = `${Math.max(8, Math.min(r.left, innerWidth - w - 8))}px`;
      card.style.top = `${Math.max(8, Math.min(top, innerHeight - hgt - 8))}px`;
    }

    // ---- the box for one comment

    /** The box for a comment on `el`; `restored` is a draft's box. Without an
     *  element (the draft's is not on the page now) the box is detached: it
     *  keeps the draft's anchor, and Pick again chooses another. */
    compose(el, restored) {
      if (this.card) this.closeCard();
      this.frozen = el || null;
      this.anchor = el ? describe(el) : (restored && restored.anchor) || null;
      this.tip.style.display = 'none';
      if (el) this.draw(el, true);
      const where = h('div', { class: 'where' });
      const text = h('textarea', { placeholder: 'What should change here?', 'aria-label': 'Your comment' });
      if (restored) text.value = restored.text || '';
      const error = h('div', { class: 'error', role: 'alert' });
      const keep = () => this.drafts.setBox({ text: text.value, anchor: this.anchor });
      text.addEventListener('input', keep);
      const fill = () => {
        const el = this.frozen;
        if (!el) {
          const a = this.anchor || {};
          where.replaceChildren(h('div', { class: 'detached' }, 'The element is not on the page now. Saving keeps it as it was; Pick again chooses another.'),
            [`<${a.tag || '?'}> ${(a.components || []).slice(0, 4).join(' ‹ ')}`, a.src || '(no source stamp)',
              a.text ? `“${a.text.slice(0, 80)}”` : ''].filter(Boolean).join('\n'));
          return;
        }
        const src = el.getAttribute('data-ui-src') || stamped(el, 'data-ui-src');
        const call = stamped(el, 'data-ui-call');
        const t = textOf(el);
        where.textContent = [
          `<${el.tagName.toLowerCase()}> ${componentsOf(el).slice(0, 4).join(' ‹ ')}`,
          src || '(no source stamp)',
          call && call !== src ? `used at ${call}` : '',
          t ? `“${t.slice(0, 80)}${t.length > 80 ? '…' : ''}”` : '',
        ].filter(Boolean).join('\n');
        this.draw(el, true);
      };
      const move = (to) => {
        if (to && to !== document.body && to !== document.documentElement && !this.host.contains(to)) {
          this.frozen = to;
          this.anchor = describe(to);
          keep();
          fill();
          this.place(card, to);
        }
      };
      const save = async () => {
        if (!text.value.trim()) { text.focus(); return; }
        error.textContent = '';
        // The element as it is now, if it is there; else as it was when picked.
        const anchor = this.frozen && this.frozen.isConnected ? describe(this.frozen) : this.anchor;
        if (anchor && this.frozen && this.frozen.isConnected && this.pictures !== false) {
          // Without the outline and the box in it: they are in the shadow root, not the clone.
          try { const blob = await picture(this.frozen); if (blob) anchor.picture = await upload(blob, 'comment'); }
          catch (e) { /* a comment without a picture is still a comment */ }
        }
        try {
          await api('comments', 'POST', anchor ? { text: text.value, anchor } : { text: text.value });
        } catch (err) {
          error.textContent = 'Not saved: ' + (err && err.message || err) + '. It is kept here.';
          return;
        }
        this.closeCard(true);
        this.setPicking(false);
        this.refresh();
      };
      const again = () => { this.repick = text.value; this.closeCard(false); this.setPicking(true); };
      text.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); }
      });
      const card = h('div', { class: 'card', role: 'dialog', 'aria-label': 'Comment on this element' },
        where, text, error,
        h('div', { class: 'row' },
          el ? h('button', { class: 'btn', title: 'The element around this one', onclick: () => move(this.frozen.parentElement) }, '↑ Parent') : null,
          el ? h('button', { class: 'btn', title: 'The first element inside this one', onclick: () => move(this.frozen.firstElementChild) }, '↓ Child') : null,
          el ? null : h('button', { class: 'btn', title: 'Choose the element again', onclick: again }, 'Pick again'),
          h('span', { class: 'grow' }),
          h('button', { class: 'btn', onclick: () => this.closeCard(true) }, 'Cancel'),
          h('button', { class: 'btn primary', onclick: () => save() }, 'Save')),
        h('div', { class: 'hint' }, 'Ctrl+Enter saves · Esc cancels'));
      this.card = card;
      this.cardText = text;
      this.layer.append(card);
      if (this.repick && !text.value) { text.value = this.repick; }
      this.repick = null;
      fill();
      if (el) this.place(card, el);
      else Object.assign(card.style, { right: '12px', bottom: '52px' });
      keep();
      text.focus();
    }

    /** `drop`: the draft goes too (Cancel, a confirmed save); otherwise it stays. */
    closeCard(drop) {
      if (this.card) this.card.remove();
      if (drop) this.drafts.setBox(null);
      this.card = null;
      this.cardText = null;
      this.frozen = null;
      this.anchor = null;
      this.outline.style.display = 'none';
    }
  }

  window.__waterriseComments = true;
  const start = () => {
    const overlay = new Overlay();
    addEventListener('pagehide', () => { if (overlay.drafts.timer) overlay.drafts.flush(); });
    if (TEST) window.__waterriseTest = { overlay, root: overlay.root, describe, findAnchor, api, picture };
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
