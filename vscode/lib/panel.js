// A plan's whole page in an editor tab: the service's own page in a frame, so
// everything it does (the review, the chat, protocols, dragging) works here
// as in the browser. The service lets VS Code's webviews frame its pages and
// nothing else (frame-ancestors in service.py's CSP).
'use strict';

const vscode = require('vscode');

const panels = new Map();   // the page's path → its panel: one tab per page
let onAsk = null;           // what the page asks of VS Code: (message) => void

/**
 * What a page may ask of VS Code, by postMessage through this tab's document:
 * only `{wr: 'work-plan', slug, id}` so far (amos, 2026-11-29), handled by
 * extension.js. The page knows it is in VS Code by `?in=vscode`.
 */
function onMessage(fn) { onAsk = fn; }

/**
 * Open (or show) the page at `path` (/r/<slug>/i/<id>, or / for the overview),
 * at `#anchor`, with `query` (["at=…"]) after its own `in=vscode`.
 */
async function open(service, path, title, anchor, query = []) {
  const port = service.port();
  const local = vscode.Uri.parse(`http://127.0.0.1:${port}${path}`);
  // Through a remote connection the port is forwarded; on this machine it is itself.
  const external = await vscode.env.asExternalUri(local);
  const src = external.toString(true) + '?' + ['in=vscode', ...query].join('&') + (anchor ? `#${encodeURIComponent(anchor)}` : '');
  let panel = panels.get(path);
  if (panel) {
    panel.title = title;
    panel.reveal();
  } else {
    // enableScripts: VS Code sandboxes the webview's frame without allow-scripts
    // otherwise, and the page's frame inherits that: it would never get past
    // "loading". This document runs one script of its own: the relay below.
    panel = vscode.window.createWebviewPanel('waterrise.page', title, vscode.ViewColumn.Active,
      { enableScripts: true, retainContextWhenHidden: true });
    panel.iconPath = new vscode.ThemeIcon('checklist');
    panels.set(path, panel);
    panel.onDidDispose(() => panels.delete(path));
    panel.webview.onDidReceiveMessage(msg => { if (onAsk) onAsk(msg); });
  }
  panel.webview.html = html(external, src, title);
}

function html(origin, src, title) {
  const frame = `${origin.scheme}://${origin.authority}`;
  const nonce = require('crypto').randomBytes(16).toString('base64');
  // The relay: a message from the page's own frame, of a known shape, goes on
  // to the extension; nothing else does.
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
  window.addEventListener('message', function (e) {
    const d = e.data;
    if (e.source !== frame.contentWindow || e.origin !== ${JSON.stringify(frame)} || !d || d.wr !== 'work-plan') return;
    if (typeof d.slug === 'string' && typeof d.id === 'string') api.postMessage({ wr: 'work-plan', slug: d.slug, id: d.id });
  });
})();
</script></body></html>`;
}

function escape(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// After a restart a page needs nothing from here: its event stream reconnects
// by itself, and a new version makes it reload itself (app.js, `hello`).
module.exports = { open, onMessage };
