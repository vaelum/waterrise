// Opening waterrise from VS Code: a project's or plan's page in a tab (or the
// browser), this folder's project in one step, any plan from a quick pick, and
// a plan's file in the editor, and an HTML file's linked report (which
// `waterrise open` makes when it has none). Nothing else here writes: the pages answer.
'use strict';

const fs = require('fs');
const path = require('path');
const vscode = require('vscode');
const m = require('./model');
const panel = require('./panel');

class Opener {
  /** @param {import('./service').Service} service  @param {import('./store').Store} store  @param {import('./control').Control} control */
  constructor(service, store, control) {
    this.service = service;
    this.store = store;
    this.control = control;
  }

  /** The page's path: a project's (a repo node) or an item's. */
  pagePath(node) {
    const repo = `/r/${encodeURIComponent(node.slug)}/`;
    return node.id ? `${repo}i/${encodeURIComponent(node.id)}` : repo;
  }

  /**
   * What a project's page is told about this window: its folders in that
   * project (`at=`), so a window opened in a linked worktree starts on that
   * worktree's plans. Each window keeps its own filter after that.
   */
  query(node) {
    if (!node || node.id || !node.repo) return [];
    return this.store.workspacePaths().filter(f => m.isHere(node.repo, [f])).map(f => 'at=' + encodeURIComponent(f.path));
  }

  /** The tab's title: `waterrise - <project>`, and the plan's title after it on a plan's page. */
  title(node) {
    const repo = node.repo || this.store.repo(node.slug);
    const project = (repo && (repo.name || repo.slug)) || node.slug;
    if (node.id) return `waterrise - ${project} · ${(node.it && node.it.title) || node.id}`;
    return `waterrise - ${project}`;
  }

  /** A project's or plan's page, where `waterrise.openItemsIn` says. */
  async open(node) {
    if (!node) return;
    const where = vscode.workspace.getConfiguration('waterrise').get('openItemsIn', 'editor');
    if (where === 'browser') return this.openInBrowser(node);
    return panel.open(this.service, this.pagePath(node), this.title(node), undefined, this.query(node));
  }

  /** A page's tab title, by its path, from what this window knows of the project and the plan. */
  pathTitle(pagePath) {
    const [, slug, , id] = pagePath.match(/^\/r\/([^/]+)\/(?:([imf])\/([^/]+))?/) || [];
    if (!slug) return 'waterrise';
    const s = decodeURIComponent(slug), repo = this.store.repo(s);
    const it = id && repo && (repo.items || []).find(i => i.id === decodeURIComponent(id));
    return this.title({ slug: s, repo, id: id && decodeURIComponent(id), it });
  }

  /**
   * One of waterrise's pages, by its path, in a new tab (asked by a page): its
   * title from what this window knows of the project and the plan.
   */
  async openPathInNewTab(pagePath, anchor) {
    if (typeof pagePath !== 'string' || !/^\/(?!\/)/.test(pagePath)) return;
    return panel.open(this.service, pagePath, this.pathTitle(pagePath), anchor || undefined, [], true);
  }

  /**
   * "Open in waterrise" on an HTML file (the explorer's or an editor's menu, or
   * the active editor's file): `waterrise open FILE` finds or makes its linked
   * report, and the report's page opens in a tab, where it is commented on.
   */
  async openHtml(uri) {
    const target = uri && uri.fsPath ? uri
      : vscode.window.activeTextEditor && vscode.window.activeTextEditor.document.uri;
    if (!target || target.scheme !== 'file' || !/\.html?$/i.test(target.fsPath || '')) {
      return vscode.window.showErrorMessage('waterrise: Open in waterrise takes an .html file on this machine.');
    }
    const file = target.fsPath;
    const r = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `waterrise: opening ${path.basename(file)}…` },
      () => this.control.cli(['open', file, '--port', String(this.service.port())], path.dirname(file)));
    if (r.error && r.error.code === 'ENOENT') return this.control.cliFailed('open', r);
    // Its last line is the report page's URL; this window shows its path.
    const lines = r.stdout.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    const at = r.code === 0 && (lines.at(-1) || '').match(/^https?:\/\/[^/\s]+(\/r\/\S+)$/);
    if (!at) {
      this.control.out.appendLine((r.stdout + r.stderr).trimEnd());
      const why = (r.stderr.trim() || r.stdout.trim() || `exit ${r.code}`).replace(/^error:\s*/, '').replace(/\s*\n\s*/g, ' ');
      const pick = await vscode.window.showErrorMessage(`waterrise: ${why}`, 'Show output');
      if (pick) this.control.out.show(true);
      return;
    }
    try { await this.store.reload(); } catch (e) { /* the title then falls back to the id */ }
    return panel.open(this.service, at[1], this.pathTitle(at[1]));
  }

  /** An item's page at one of its comment threads. */
  async openComment(node) {
    if (!node) return;
    const page = { type: 'item', slug: node.slug, id: node.id, it: node.it };
    const anchor = `comment-${node.cid}`;
    const where = vscode.workspace.getConfiguration('waterrise').get('openItemsIn', 'editor');
    if (where === 'browser') {
      const uri = vscode.Uri.parse(`${this.service.base()}${this.pagePath(page)}#${anchor}`);
      return vscode.env.openExternal(await vscode.env.asExternalUri(uri));
    }
    return panel.open(this.service, this.pagePath(page), this.title(page), anchor);
  }

  async openInBrowser(node) {
    const q = this.query(node);
    const uri = vscode.Uri.parse(`${this.service.base()}${node ? this.pagePath(node) : '/'}${q.length ? '?' + q.join('&') : ''}`);
    return vscode.env.openExternal(await vscode.env.asExternalUri(uri));
  }

  openIndex() { return panel.open(this.service, '/', 'waterrise'); }

  /** This window's project: its page; a pick when there are several; the overview when none. */
  async openHere() {
    if (!this.store.up) return this.control.start();
    const here = m.sortRepos(m.hereOnly(this.store.repos, this.store.workspacePaths()));
    if (here.length === 1) return this.open({ type: 'repo', slug: here[0].slug, repo: here[0] });
    if (here.length > 1) {
      const pick = await vscode.window.showQuickPick(here.map(r => ({
        label: r.name || r.slug, description: r.path, repo: r,
      })), { title: 'Open which project?' });
      if (pick) return this.open({ type: 'repo', slug: pick.repo.slug, repo: pick.repo });
      return;
    }
    const unregistered = this.control.unregistered();
    if (unregistered.length) {
      const add = await vscode.window.showInformationMessage(
        'waterrise does not know this folder\'s plans yet.', 'Add them', 'Open the overview');
      if (add === 'Add them') {
        await this.control.addWorkspace(unregistered);
        const now = m.hereOnly(this.store.repos, this.store.workspacePaths());
        if (now.length) return this.open({ type: 'repo', slug: now[0].slug, repo: now[0] });
      }
      if (add !== 'Open the overview') return;
    }
    return this.openIndex();
  }

  /** Any item of any project, by its title or id: this window's projects first, done last. */
  async openPlan() {
    if (!this.store.up) return this.control.start();
    const items = m.allItems(this.store.repos, this.store.workspacePaths()).map(({ repo, it }) => ({
      label: `$(${m.itemIcon(it)}) ${it.title || it.file}`,
      description: `${repo.name || repo.slug} · ${it.folder}`,
      detail: m.itemDescription(it),
      node: { type: 'item', slug: repo.slug, id: it.id, it, repo },
    }));
    const pick = await vscode.window.showQuickPick(items, { title: 'Open a plan', matchOnDescription: true, matchOnDetail: true,
                                                            placeHolder: 'A title, id or project' });
    if (pick) return this.open(pick.node);
  }

  /** The item's file in the editor: in its worktree when it lives in one. */
  async openFile(node) {
    if (!node || !node.it) return;
    const repo = node.repo || this.store.repo(node.slug);
    const it = node.it;
    const places = [];
    if (it.home && it.home.path) places.push(path.join(it.home.path, path.relative(repo.path, repo.planning), it.file));
    places.push(path.join(repo.planning, it.file));
    const file = places.find(p => fs.existsSync(p));
    if (!file) return vscode.window.showErrorMessage(`waterrise: ${it.file} is not where it should be (${places.join(', ')})`);
    const doc = await vscode.workspace.openTextDocument(file);
    await vscode.window.showTextDocument(doc);
  }
}

module.exports = { Opener };
