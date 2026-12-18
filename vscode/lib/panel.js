// A plan's whole page in an editor tab: the service's own page in a frame, so
// everything it does (the review, the chat, protocols, dragging) works here
// as in the browser. The service lets VS Code's webviews frame its pages and
// nothing else (frame-ancestors in service.py's CSP).
'use strict';

const vscode = require('vscode');

const TYPE = 'waterrise.page';
const panels = new Set();   // the open tabs; each knows the page it shows (`wrPath`)
let onAsk = null;           // what the page asks of VS Code: (message) => void

/**
 * What a page may ask of VS Code, by postMessage through this tab's document:
 * `{wr: 'start-plan', slug, id}` (amos, 2026-11-29) and `{wr: 'open', path,
 * anchor}`, a page in a new tab (amos, 2026-12-05), and `{wr: 'open-file', path}`,
 * a linked report's HTML file in an editor, handled by extension.js.
 * The page knows it is in VS Code by `?in=vscode`.
 */
function onMessage(fn) { onAsk = fn; }

/**
 * Show the page at `path` (/r/<slug>/i/<id>, or / for the overview), at
 * `#anchor`, with `query` (["at=…"]) after its own `in=vscode`: in the tab
 * that shows it already, else a new one; with `fresh`, always a new one.
 */
async function open(service, path, title, anchor, query = [], fresh = false) {
  let panel = fresh ? null : [...panels].find(p => p.wrPath === path);
  if (panel) {
    panel.title = title;
    panel.reveal();
  } else {
    // enableScripts: VS Code sandboxes the webview's frame without allow-scripts
    // otherwise, and the page's frame inherits that: it would never get past
    // "loading". This document runs one script of its own: the relay below.
    panel = vscode.window.createWebviewPanel(TYPE, title, vscode.ViewColumn.Active,
      { enableScripts: true, retainContextWhenHidden: true });
    adopt(panel, path);
  }
  await show(service, panel, { path, title, query }, anchor);
}

/**
 * A new or restored tab: its icon, its messages. A link followed in it moves
 * it to another page: the page says which (`at`), and the tab's title follows.
 */
function adopt(panel, path) {
  panel.iconPath = new vscode.ThemeIcon('checklist');
  panel.wrPath = path;
  panels.add(panel);
  panel.onDidDispose(() => panels.delete(panel));
  panel.webview.onDidReceiveMessage(msg => {
    if (msg && msg.wr === 'at') {
      panel.wrPath = msg.path;
      if (msg.title && panel.title !== msg.title) panel.title = msg.title;
    } else if (onAsk) onAsk(msg);
  });
}

/** The tab's document for `state` ({path, title, query}), kept in the tab for a restart. */
async function show(service, panel, state, anchor) {
  const local = vscode.Uri.parse(`http://127.0.0.1:${service.port()}${state.path}`);
  // Through a remote connection the port is forwarded; on this machine it is itself.
  const external = await vscode.env.asExternalUri(local);
  const src = external.toString(true) + '?' + ['in=vscode', ...state.query].join('&') + (anchor ? `#${encodeURIComponent(anchor)}` : '');
  panel.webview.html = html(external, src, state.title, state);
}

/**
 * Tabs open when VS Code closed or the window reloaded come back, each on
 * the page it last showed: VS Code keeps each one's state (`show`'s, then
 * the relay's) and hands it to this. The port is looked up again, as the
 * service may have moved.
 */
function restorer(service) {
  return {
    async deserializeWebviewPanel(panel, state) {
      const path = state && typeof state.path === 'string' && /^\/(?!\/)/.test(state.path) ? state.path : null;
      if (!path) { panel.dispose(); return; }
      const title = typeof state.title === 'string' ? state.title : 'waterrise';
      const query = Array.isArray(state.query) ? state.query.filter(q => typeof q === 'string') : [];
      panel.title = title;
      panel.webview.options = { enableScripts: true };
      adopt(panel, path);
      await show(service, panel, { path, title, query });
    },
  };
}

function html(origin, src, title, state) {
  const frame = `${origin.scheme}://${origin.authority}`;
  const nonce = require('crypto').randomBytes(16).toString('base64');
  // The relay: a message from the page's own frame, of a known shape, goes on
  // to the extension (start-plan, work-comments, fix-check, open, open-file, at, copy, copy-code) or to VS Code's keybindings (key); nothing
  // else does.
  return `<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src ${frame}; style-src 'unsafe-inline'; script-src 'nonce-${nonce}'">
<title>${escape(title)}</title>
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden;background:var(--vscode-editor-background)}
iframe{border:0;width:100%;height:100%;display:block}</style>
</head><body><iframe src="${escape(src)}" title="${escape(title)}"></iframe>
<script nonce="${nonce}">
(function () {
  const api = acquireVsCodeApi(), frame = document.querySelector('iframe');
  let state = ${JSON.stringify(state).replace(/</g, '\\u003c')};
  api.setState(state);
  // One of waterrise's pages: a path on the page's own origin.
  function page(p) { return typeof p === 'string' && p.length < 500 && /^\\/(?!\\/)/.test(p); }
  window.addEventListener('message', function (e) {
    const d = e.data;
    if (e.source !== frame.contentWindow || e.origin !== ${JSON.stringify(frame)} || !d) return;
    if (d.wr === 'start-plan' && typeof d.slug === 'string' && typeof d.id === 'string') api.postMessage({ wr: 'start-plan', slug: d.slug, id: d.id });
    if (d.wr === 'work-comments' && typeof d.slug === 'string' && typeof d.id === 'string') api.postMessage({ wr: 'work-comments', slug: d.slug, id: d.id });
    if (d.wr === 'fix-check' && typeof d.slug === 'string' && d.slug.length <= 100) api.postMessage({ wr: 'fix-check', slug: d.slug });
    if (d.wr === 'open' && page(d.path)) api.postMessage({ wr: 'open', path: d.path, anchor: typeof d.anchor === 'string' ? d.anchor.slice(0, 200) : '' });
    if (d.wr === 'at' && page(d.path) && typeof d.title === 'string') {
      const title = d.title.slice(0, 200);
      // Where the tab comes back after a restart; the window's folders (query)
      // only go with the page the tab was opened on.
      state = { path: d.path, title: title, query: d.path === state.path ? state.query : [] };
      api.setState(state);
      api.postMessage({ wr: 'at', path: d.path, title: title });
    }
    // A linked report's page: its HTML file, by its absolute path, in an editor (the extension checks it is one).
    if (d.wr === 'open-file' && typeof d.path === 'string' && d.path.length < 4096 && /^(\\/|[A-Za-z]:[\\\\\\/])/.test(d.path)) api.postMessage({ wr: 'open-file', path: d.path });
    if (d.wr === 'copy' && typeof d.text === 'string' && /^[\\w.\\/-]{1,100}$/.test(d.text)) api.postMessage({ wr: 'copy', text: d.text });
    // A code block's Copy button (amos, 2026-12-05): its text, whatever it is, within a size.
    if (d.wr === 'copy-code' && typeof d.text === 'string' && d.text.length <= 200000) api.postMessage({ wr: 'copy-code', text: d.text });
    if (d.wr === 'key' && (d.type === 'keydown' || d.type === 'keyup') && typeof d.key === 'string' && typeof d.code === 'string') press(d);
  });
  // A key pressed in the page, pressed again here, where VS Code listens for
  // its keybindings (the page's frame is another origin: VS Code hears nothing
  // from it). keyCode is set by hand: KeyboardEvent's constructor ignores it.
  function press(d) {
    const ev = new KeyboardEvent(d.type, { key: d.key, code: d.code, bubbles: true, cancelable: true, repeat: !!d.repeat,
      ctrlKey: !!d.ctrlKey, shiftKey: !!d.shiftKey, altKey: !!d.altKey, metaKey: !!d.metaKey });
    const keyCode = Number(d.keyCode) || 0;
    Object.defineProperty(ev, 'keyCode', { get: function () { return keyCode; } });
    Object.defineProperty(ev, 'which', { get: function () { return keyCode; } });
    window.dispatchEvent(ev);
  }
})();
</script></body></html>`;
}

function escape(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// After a restart a page needs nothing from here: its event stream reconnects
// by itself, and a new version makes it reload itself (app.js, `hello`).
module.exports = { open, onMessage, restorer, TYPE };
