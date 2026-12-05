'use strict';
// A stand-in for the `vscode` module: just what the extension uses, with every
// dialog answered from a script (`answers`) and everything shown recorded
// (`shown`), so a test drives the extension against a real service.

const Module = require('module');

const externalCommands = new Set();   // other extensions' commands that exist
const answers = [];      // what the next dialog returns, in order: { kind, value }
const shown = [];        // { kind, ...what was shown }
const commands = new Map();
const settings = {};
const views = {};
const serializers = new Map();   // webview type → what restores its tabs

function next(kind, info) {
  shown.push({ kind, ...info });
  const i = answers.findIndex(a => a.kind === kind);
  if (i < 0) return undefined;
  const [a] = answers.splice(i, 1);
  return typeof a.value === 'function' ? a.value(info) : a.value;
}

class EventEmitter {
  constructor() { this.listeners = []; this.event = (fn) => { this.listeners.push(fn); return { dispose() {} }; }; }
  fire(x) { for (const fn of this.listeners) fn(x); }
}

class TreeItem { constructor(label, state) { this.label = label; this.collapsibleState = state; } }
class ThemeIcon { constructor(id, color) { this.id = id; this.color = color; } }
class ThemeColor { constructor(id) { this.id = id; } }
class MarkdownString { constructor(v) { this.value = v || ''; } appendMarkdown(v) { this.value += v; return this; } }
class Uri {
  constructor(s) { this.s = s; const u = new URL(s); this.scheme = u.protocol.replace(':', ''); this.authority = u.host; }
  static parse(s) { return new Uri(s); }
  static file(p) { const u = new Uri('file:///'); u.s = 'file://' + p; u.fsPath = p; return u; }
  toString() { return this.s; }
}

const vscode = {
  EventEmitter, TreeItem, ThemeIcon, ThemeColor, MarkdownString, Uri,
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  StatusBarAlignment: { Left: 1, Right: 2 },
  ViewColumn: { Active: -1 },
  ProgressLocation: { Notification: 15 },
  TextEditorRevealType: { InCenter: 2 },
  Selection: class {}, Range: class {},
  window: {
    createTreeView(id, opts) { const v = { id, ...opts, dispose() {} }; views[id] = v; return v; },
    createStatusBarItem() { return { show() {}, dispose() {} }; },
    createOutputChannel() { const lines = []; return { lines, appendLine: l => lines.push(l), show() {}, dispose() {} }; },
    showQuickPick: async (items, opts) => next('quickPick', { items, title: opts && opts.title }),
    createQuickPick() {
      const qp = { items: [], selectedItems: [], activeItems: [], accept: [], hide_: [] };
      qp.onDidAccept = fn => qp.accept.push(fn);
      qp.onDidHide = fn => qp.hide_.push(fn);
      qp.hide = () => qp.hide_.forEach(f => f());
      qp.dispose = () => {};
      qp.show = () => {
        const pick = next('quickPick', { items: qp.items, title: qp.title });
        if (pick === undefined) return qp.hide();
        const chosen = (Array.isArray(pick) ? pick : [pick]).map(id => qp.items.find(i => i.id === id));
        qp.activeItems = chosen; qp.selectedItems = chosen;
        qp.accept.forEach(f => f());
      };
      return qp;
    },
    showInputBox: async (opts) => next('inputBox', { title: opts && opts.title }),
    showInformationMessage: async (msg, ...rest) => next('info', { msg, buttons: rest.filter(x => typeof x === 'string') }),
    showErrorMessage: async (msg, ...rest) => next('error', { msg, buttons: rest }),
    showWarningMessage: async (msg, ...rest) => { shown.push({ kind: 'warning', msg }); },
    setStatusBarMessage: (msg) => { shown.push({ kind: 'status', msg }); },
    activeTextEditor: undefined,
    showTextDocument: async (doc) => { shown.push({ kind: 'document', file: doc.file || doc.fsPath }); return {}; },
    withProgress: async (opts, fn) => fn({ report() {} }),
    registerWebviewPanelSerializer(type, s) { serializers.set(type, s); return { dispose() {} }; },
    createWebviewPanel(type, title, column, options) {
      const p = { title, options, webview: { html: '', onDidReceiveMessage(fn) { p.receive = fn; } }, onDidDispose() {}, dispose() { p.disposed = true; } };
      p.reveal = () => shown.push({ kind: 'panel', title: p.title, panel: p });   // an open tab, shown again
      shown.push({ kind: 'panel', title, panel: p });
      return p;
    },
  },
  commands: {
    registerCommand(id, fn) { commands.set(id, fn); return { dispose() {} }; },
    getCommands: async () => [...commands.keys(), ...externalCommands],
    executeCommand: async (id, ...args) => (commands.has(id) ? commands.get(id)(...args) : shown.push({ kind: 'command', id, args })),
  },
  workspace: {
    workspaceFolders: [],
    openTextDocument: async (file) => ({ file }),
    getConfiguration: () => ({ get: (k, d) => (k in settings ? settings[k] : d) }),
    onDidChangeConfiguration: () => ({ dispose() {} }),
    onDidChangeWorkspaceFolders: () => ({ dispose() {} }),
  },
  env: {
    asExternalUri: async u => u,
    clipboard: { writeText: async t => { shown.push({ kind: 'clipboard', text: t }); } },
    openExternal: async u => { shown.push({ kind: 'external', url: u.toString() }); return true; },
  },
};

// `require('vscode')` from the extension gets this.
const resolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) {
  if (request === 'vscode') return require.resolve('./fake-vscode.js');
  return resolve.call(this, request, ...rest);
};

module.exports = Object.assign(vscode, { answers, shown, registered: commands, settings, views, externalCommands, serializers });
