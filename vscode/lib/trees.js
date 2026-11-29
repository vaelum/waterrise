// The two views. "Projects": each project (this window's first), and under it
// the plans in progress and to do; a click opens waterrise's own page for it in
// a tab, where plans are read and answered. "Service": a flat list of what the
// service is and what can be done to it.
'use strict';

const vscode = require('vscode');
const m = require('./model');

const { TreeItem, TreeItemCollapsibleState: Fold, ThemeIcon, ThemeColor, MarkdownString } = vscode;

function icon(name, color) { return new ThemeIcon(name, color ? new ThemeColor(color) : undefined); }

class Tree {
  /** @param {import('./store').Store} store */
  constructor(store) {
    this.store = store;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  refresh() { this.emitter.fire(undefined); }

  /** The projects the view shows: only this window's when filtered. */
  repos() {
    const folders = this.store.workspacePaths();
    const repos = this.store.onlyHere ? m.hereOnly(this.store.repos, folders) : this.store.repos;
    return m.sortRepos(repos, folders);
  }

  getChildren(node) {
    if (!this.store.up) return [];
    if (!node) return this.repos().map(repo => ({ type: 'repo', slug: repo.slug, repo }));
    if (node.type === 'repo' && !node.repo.missing) {
      return m.activeItems(node.repo).map(it => ({ type: 'item', slug: node.slug, id: it.id, it, repo: node.repo }));
    }
    return [];
  }

  getTreeItem(node) {
    if (node.type === 'repo') {
      const r = node.repo, waiting = m.waitingCount([r]);
      const active = r.missing ? 0 : m.activeItems(r).length;
      const t = new TreeItem(r.name || r.slug, active ? Fold.Collapsed : Fold.None);
      t.description = r.missing ? 'missing' : [r.branch, waiting ? `${waiting} for you` : ''].filter(Boolean).join(' · ');
      t.iconPath = icon(r.missing ? 'warning' : 'repo', waiting ? 'charts.yellow' : undefined);
      t.tooltip = `${r.name || r.slug}\n${r.path}\nClick: its page`;
      t.contextValue = 'repo';
      t.command = r.missing ? undefined : { command: 'waterrise.open', title: 'Open', arguments: [node] };
      t.id = `p:${r.slug}`;
      return t;
    }
    const it = node.it;
    const t = new TreeItem(it.title || it.file, Fold.None);
    t.description = m.itemDescription(it);
    t.iconPath = icon(m.itemIcon(it), it.folder !== 'draft' && (it.for_user || []).length ? 'charts.yellow' : undefined);
    t.tooltip = new MarkdownString(`**${it.title}** (${it.id}, ${it.kind}, ${it.folder})\n\n${it.summary || ''}`);
    t.contextValue = 'item';
    t.command = { command: 'waterrise.open', title: 'Open', arguments: [node] };
    t.id = `p:${node.slug}:${it.id}`;
    return t;
  }
}

/** The Service view: a flat list of what the service is and what can be done to it. */
class ServiceTree {
  /** @param {import('./store').Store} store  @param {() => object} facts  what serviceRows needs, besides the store */
  constructor(store, facts) {
    this.store = store;
    this.facts = facts;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  refresh() { this.emitter.fire(undefined); }

  getChildren(node) {
    if (node) return [];
    return m.serviceRows({ up: this.store.up, version: this.store.version, error: this.store.error, ...this.facts() });
  }

  getTreeItem(row) {
    const t = new TreeItem(row.label, Fold.None);
    t.description = row.description || undefined;
    t.iconPath = icon(row.icon, row.color);
    t.tooltip = row.tooltip || row.label;
    if (row.command) t.command = { command: row.command, title: row.label, arguments: [] };
    t.contextValue = 'service-' + row.id;
    t.id = 's:' + row.id;
    return t;
  }
}

/**
 * The Comments view (amos, 2026-11-29): every thread the user started, by the
 * item it is on, and under each its messages. Reply, resolve and reopen are
 * inline on a thread; the page has the rest.
 */
class CommentsTree {
  /** @param {import('./store').Store} store */
  constructor(store) {
    this.store = store;
    this.withResolved = false;
    this.onlyHere = false;     // only the threads of this window's projects (the view's filter)
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  refresh() { this.emitter.fire(undefined); }

  /** The projects whose threads show: only this window's when filtered, as in Projects. */
  repos() {
    return this.onlyHere ? m.hereOnly(this.store.repos, this.store.workspacePaths()) : this.store.repos;
  }

  getChildren(node) {
    if (!this.store.up) return [];
    if (!node) {
      return m.commentGroups(this.repos(), this.store.workspacePaths(), this.withResolved)
        .map(g => ({ type: 'citem', slug: g.repo.slug, id: g.it.id, it: g.it, repo: g.repo, threads: g.threads }));
    }
    if (node.type === 'citem') {
      return node.threads.map(t => ({ type: 'thread', slug: node.slug, id: node.id, it: node.it, repo: node.repo, cid: t.id, t }));
    }
    if (node.type === 'thread' && !node.t.resolved) {
      return m.threadMessages(node.t).map((msg, i) => ({ type: 'msg', key: `${node.slug}:${node.id}:${node.cid}:${i}`, msg }));
    }
    return [];
  }

  getTreeItem(node) {
    if (node.type === 'citem') {
      const open = node.threads.filter(t => !t.resolved), answered = open.filter(t => t.waits_on === 'user').length;
      const t = new TreeItem(node.it.title || node.id, Fold.Expanded);
      t.description = [node.repo.name || node.slug, answered ? `${answered} answered` : '', `${open.length} open`].filter(Boolean).join(' · ');
      t.iconPath = icon(m.itemIcon({ ...node.it, for_user: [] }), answered ? 'charts.yellow' : undefined);
      t.tooltip = `${node.it.title} (${node.id})\nClick: its page`;
      t.contextValue = 'citem';
      t.command = { command: 'waterrise.open', title: 'Open', arguments: [{ type: 'item', slug: node.slug, id: node.id, it: node.it }] };
      t.id = `c:${node.slug}:${node.id}`;
      return t;
    }
    if (node.type === 'thread') {
      const th = node.t, state = m.threadState(th);
      const t = new TreeItem(m.oneLine(th.text), th.resolved ? Fold.None : Fold.Collapsed);
      t.description = [state, th.target ? `on ${m.oneLine(th.target, 40)}` : '', th.count > 1 ? `${th.count} messages` : ''].filter(Boolean).join(' · ');
      t.iconPath = th.resolved ? icon('pass', 'testing.iconPassed')
        : th.waits_on === 'user' ? icon('comment-unresolved', 'charts.yellow') : icon('comment-draft');
      const md = new MarkdownString();
      for (const msg of m.threadMessages(th)) md.appendMarkdown(`**${msg.by === 'agent' ? 'agent' : 'you'}**${msg.done ? ' (done)' : ''}: ${msg.text}\n\n`);
      if (th.resolved) md.appendMarkdown('_resolved_');
      t.tooltip = md;
      t.contextValue = th.resolved ? 'thread-resolved' : 'thread-open';
      t.id = `c:${node.slug}:${node.id}:${node.cid}`;
      return t;
    }
    const msg = node.msg;
    const t = new TreeItem(`${msg.by === 'agent' ? 'agent' : 'you'}: ${m.oneLine(msg.text, 120)}`, Fold.None);
    t.iconPath = msg.done ? icon('check', 'testing.iconPassed') : icon(msg.by === 'agent' ? 'hubot' : 'account');
    t.tooltip = new MarkdownString(String(msg.text || ''));
    t.description = msg.at ? String(msg.at).replace('T', ' ').replace(/:\d\dZ?$/, '') : '';
    t.contextValue = 'msg';
    t.id = `c:${node.key}`;
    return t;
  }
}

module.exports = { Tree, ServiceTree, CommentsTree };
