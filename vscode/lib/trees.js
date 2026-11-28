// The two views: "Waiting on you" and "Projects". Nodes are plain objects
// ({type, slug, id, local, …}); the commands get the same objects from a
// row's menu, so every action takes one.
'use strict';

const vscode = require('vscode');
const m = require('./model');

const { TreeItem, TreeItemCollapsibleState: Fold, ThemeIcon, ThemeColor, MarkdownString } = vscode;

function icon(name, color) { return new ThemeIcon(name, color ? new ThemeColor(color) : undefined); }

class Tree {
  /** @param {import('./store').Store} store  @param {'waiting'|'projects'} which */
  constructor(store, which) {
    this.store = store;
    this.which = which;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  refresh() { this.emitter.fire(undefined); }

  getChildren(node) {
    if (!this.store.up) return [];
    if (this.which === 'waiting') return this.waiting(node);
    return this.projects(node);
  }

  waiting(node) {
    if (!node) {
      const folders = this.store.workspacePaths();
      const repos = this.store.onlyHere ? m.hereOnly(this.store.repos, folders) : this.store.repos;
      return m.waitingItems(repos, folders).map(w => ({
        type: 'waitItem', slug: w.repo.slug, repoName: w.repo.name, id: w.id, title: w.title, entries: w.entries,
      }));
    }
    if (node.type === 'waitItem') {
      return node.entries.map(e => ({ type: 'entry', slug: node.slug, id: node.id, local: e.local || '', entry: e,
                                       itemTitle: node.title }));
    }
    return [];
  }

  async projects(node) {
    const showDone = vscode.workspace.getConfiguration('waterrise').get('showDone', false);
    if (!node) return m.sortRepos(this.store.repos, this.store.workspacePaths()).map(repo => ({ type: 'repo', slug: repo.slug, repo }));
    if (node.type === 'repo') {
      if (node.repo.missing) return [];
      return m.lanes(node.repo, { showDone }).map(lane => ({ type: 'lane', slug: node.slug, repo: node.repo, lane }));
    }
    if (node.type === 'lane') {
      return node.lane.items.map(it => ({ type: 'item', slug: node.slug, id: it.id, local: '', it }));
    }
    if (node.type === 'item') {
      let view;
      try { view = await this.store.item(node.slug, node.id); } catch (e) {
        return [{ type: 'message', text: e.message }];
      }
      return m.planRows(view).map(r => r.type === 'decision'
        ? { type: 'decision', slug: node.slug, id: node.id, local: r.decision.id, decision: r.decision, view }
        : { type: 'phase', slug: node.slug, id: node.id, local: r.phase.id, phase: r.phase, view });
    }
    if (node.type === 'phase') {
      return (node.phase.step || []).map(step => ({ type: 'step', slug: node.slug, id: node.id, local: step.id, step, view: node.view }));
    }
    return [];
  }

  getTreeItem(node) {
    switch (node.type) {
      case 'waitItem': {
        const t = new TreeItem(node.title, Fold.Expanded);
        t.description = `${node.repoName} · ${node.id}`;
        t.iconPath = icon('bell-dot', 'charts.yellow');
        t.contextValue = 'item openable commentable';
        t.tooltip = `${node.title}\n${node.repoName} · ${node.id}`;
        t.id = `w:${node.slug}:${node.id}`;
        return t;
      }
      case 'entry': {
        const e = node.entry, w = m.WHAT[e.what] || { verb: e.what, icon: 'circle' };
        const t = new TreeItem(e.text || w.verb, Fold.None);
        t.description = [w.verb, e.local].filter(Boolean).join(' · ');
        t.iconPath = icon(w.icon, e.what === 'disapproved' ? 'errorForeground' : undefined);
        t.contextValue = m.entryContext(e);
        t.tooltip = `${w.verb}: ${e.text}\n${node.itemTitle}`;
        t.command = { command: 'waterrise.act', title: 'Answer', arguments: [node] };
        t.id = `w:${node.slug}:${node.id}:${e.what}:${e.local}`;
        return t;
      }
      case 'repo': {
        const r = node.repo;
        const waiting = m.waitingCount([r]);
        const t = new TreeItem(r.name || r.slug, r.missing ? Fold.None : Fold.Collapsed);
        t.description = r.missing ? 'missing' : [r.branch, waiting ? `${waiting} for you` : ''].filter(Boolean).join(' · ');
        t.iconPath = icon(r.missing ? 'warning' : 'repo');
        t.tooltip = r.path;
        t.contextValue = 'repo';
        t.id = `p:${r.slug}`;
        return t;
      }
      case 'lane': {
        const open = node.lane.folder === 'in-progress' || node.lane.folder === 'todo';
        const t = new TreeItem(node.lane.title, open ? Fold.Expanded : Fold.Collapsed);
        t.description = String(node.lane.items.length);
        t.contextValue = 'lane';
        t.id = `p:${node.slug}:${node.lane.folder}`;
        return t;
      }
      case 'item': {
        const it = node.it;
        const expandable = it.kind === 'plan' && !it.broken;
        const t = new TreeItem(it.title || it.file, expandable ? Fold.Collapsed : Fold.None);
        t.description = m.itemDescription(it);
        t.iconPath = icon(m.itemIcon(it), (it.for_user || []).length ? 'charts.yellow' : undefined);
        t.tooltip = new MarkdownString(`**${it.title}** (${it.id}, ${it.kind}, ${it.folder})\n\n${it.summary || ''}`);
        t.contextValue = m.itemContext(it);
        t.command = expandable ? undefined : { command: 'waterrise.open', title: 'Open', arguments: [node] };
        t.id = `p:${node.slug}:${it.id}`;
        return t;
      }
      case 'decision': {
        const d = node.decision;
        const a = ((node.view.answers || {}).decisions || {})[d.id];
        const t = new TreeItem(d.question || d.id, Fold.None);
        t.description = `${d.id} · ${a && ((a.selected || []).length || (a.text || '').trim()) ? 'answered' : 'open'}`;
        t.iconPath = icon('question', 'charts.yellow');
        t.contextValue = 'decision waiting openable commentable';
        t.command = { command: 'waterrise.act', title: 'Answer', arguments: [{ ...node, entry: { what: 'decision', local: d.id } }] };
        t.id = `p:${node.slug}:${node.id}:d:${d.id}`;
        return t;
      }
      case 'phase': {
        const ph = node.phase, s = ph.step || [];
        const busy = s.some(x => x.state === 'active') || (s.some(x => !x.state || x.state === 'open') && s.some(x => x.state === 'done'));
        const t = new TreeItem(ph.title || ph.id, busy ? Fold.Expanded : Fold.Collapsed);
        t.description = m.phaseDescription(ph);
        t.contextValue = 'phase openable commentable';
        t.id = `p:${node.slug}:${node.id}:ph:${ph.id}`;
        return t;
      }
      case 'step': {
        const s = node.step, state = s.state || 'open';
        const t = new TreeItem(s.title || s.id, Fold.None);
        t.description = m.stepDescription(s);
        t.iconPath = icon(m.STEP_ICON[state] || 'circle-large-outline',
          state === 'done' ? 'testing.iconPassed' : state === 'blocked' ? 'list.warningForeground' : undefined);
        t.tooltip = new MarkdownString(m.stepTooltip(s));
        t.contextValue = m.stepContext(node.view, s);
        t.command = { command: 'waterrise.open', title: 'Open', arguments: [node] };
        t.id = `p:${node.slug}:${node.id}:s:${s.id}`;
        return t;
      }
      default: {
        const t = new TreeItem(node.text || '', Fold.None);
        t.iconPath = icon('info');
        return t;
      }
    }
  }
}

module.exports = { Tree };
