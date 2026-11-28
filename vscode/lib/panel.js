// A plan's whole page in an editor tab: the service's own page in a frame, so
// everything it does (the review, the chat, protocols, dragging) works here
// as in the browser. The service lets VS Code's webviews frame its pages and
// nothing else (frame-ancestors in service.py's CSP).
'use strict';

const vscode = require('vscode');

const panels = new Map();   // the page's path → its panel: one tab per page

/** Open (or show) the page at `path` (/r/<slug>/i/<id>, or / for the overview), at `#anchor`. */
async function open(service, path, title, anchor) {
  const port = service.port();
  const local = vscode.Uri.parse(`http://127.0.0.1:${port}${path}`);
  // Through a remote connection the port is forwarded; on this machine it is itself.
  const external = await vscode.env.asExternalUri(local);
  const src = external.toString(true) + (anchor ? `#${encodeURIComponent(anchor)}` : '');
  let panel = panels.get(path);
  if (panel) {
    panel.title = title;
    panel.reveal();
  } else {
    // enableScripts: VS Code sandboxes the webview's frame without allow-scripts
    // otherwise, and the page's frame inherits that: it would never get past
    // "loading". This document itself runs nothing (default-src 'none').
    panel = vscode.window.createWebviewPanel('waterrise.page', title, vscode.ViewColumn.Active,
      { enableScripts: true, retainContextWhenHidden: true });
    panel.iconPath = new vscode.ThemeIcon('checklist');
    panels.set(path, panel);
    panel.onDidDispose(() => panels.delete(path));
  }
  panel.webview.html = html(external, src, title);
}

function html(origin, src, title) {
  const frame = `${origin.scheme}://${origin.authority}`;
  return `<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src ${frame}; style-src 'unsafe-inline'">
<title>${escape(title)}</title>
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden;background:var(--vscode-editor-background)}
iframe{border:0;width:100%;height:100%;display:block}</style>
</head><body><iframe src="${escape(src)}" title="${escape(title)}"></iframe></body></html>`;
}

function escape(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// After a restart a page needs nothing from here: its event stream reconnects
// by itself, and a new version makes it reload itself (app.js, `hello`).
module.exports = { open };
