// What the views read, kept current from the service's event stream: the
// projects (GET /api/repos) and the plans opened in Projects (GET item).
'use strict';

const fs = require('fs');
const path = require('path');
const vscode = require('vscode');

const GAP = 1000;   // at most one reload of the projects a second, as the pages do

class Store {
  /** @param {import('./service').Service} service */
  constructor(service) {
    this.service = service;
    this.repos = [];
    this.up = false;
    this.version = null;
    this.instance = null;
    this.error = null;
    this.items = new Map();   // "slug/id" → Promise of the item's view
    this.emitter = new vscode.EventEmitter();
    this.onDidChange = this.emitter.event;
    this.loading = null;
    this.again = false;
    this.last = 0;
    this.timer = null;
    this.stream = null;
    this.onlyHere = false;    // Waiting on you: only this window's projects (the view's filter)
  }

  /** This window's folders, each with its git common directory when it is in a repository. */
  workspacePaths() {
    return (vscode.workspace.workspaceFolders || []).map(f => ({ path: f.uri.fsPath, common: gitCommon(f.uri.fsPath) }));
  }

  start() {
    this.stream = this.service.events((name, data) => this.heard(name, data), (up) => {
      if (up) this.reload();
      else if (this.up) this.down('the event stream dropped');
    });
    this.reload();
  }

  dispose() { if (this.stream) this.stream.close(); clearTimeout(this.timer); }

  /** The port or state folder changed: start over. */
  reconnect() { this.items.clear(); if (this.stream) this.stream.reconnect(); this.reload(); }

  heard(name, data) {
    if (name === 'hello') {
      this.version = data && data.version;
      return;
    }
    if (name !== 'change') return;
    const slugs = (data && data.slugs) || [];
    for (const key of [...this.items.keys()]) {
      if (slugs.includes(key.split('/')[0])) this.items.delete(key);
    }
    // A protocol that only grew changes nothing these views show.
    if ((data && data.index) || slugs.length) this.schedule();
  }

  schedule() {
    if (this.loading) { this.again = true; return; }
    if (this.timer) return;
    const wait = Math.max(0, this.last + GAP - Date.now());
    this.timer = setTimeout(() => { this.timer = null; this.reload(); }, wait);
  }

  async reload() {
    if (this.loading) { this.again = true; return this.loading; }
    this.loading = (async () => {
      try {
        const [health, data] = await Promise.all([this.service.health(), this.service.repos()]);
        this.version = health.version;
        this.instance = health.instance;
        this.repos = data.repos || [];
        this.up = true;
        this.error = null;
      } catch (e) {
        this.down(e.message);
      } finally {
        this.last = Date.now();
        this.loading = null;
      }
      this.emitter.fire();
      if (this.again) { this.again = false; this.schedule(); }
    })();
    return this.loading;
  }

  down(why) {
    const was = this.up;
    this.up = false;
    this.error = why;
    this.items.clear();
    if (was) this.emitter.fire();
  }

  /** An item's view, kept until its project changes. */
  item(slug, id) {
    const key = `${slug}/${id}`;
    if (!this.items.has(key)) {
      const p = this.service.item(slug, id);
      p.catch(() => this.items.delete(key));
      this.items.set(key, p);
    }
    return this.items.get(key);
  }

  /** After a write: the item read fresh, and the projects. */
  async changed(slug, id) {
    this.items.delete(`${slug}/${id}`);
    await this.reload();
  }

  repo(slug) { return this.repos.find(r => r.slug === slug) || null; }
}

const commons = new Map();   // folder → its git common directory, or null

/** The git common directory of the repository `dir` lies in: a worktree's points back to its main one. */
function gitCommon(dir) {
  if (commons.has(dir)) return commons.get(dir);
  let found = null;
  for (let d = dir; ; d = path.dirname(d)) {
    const dot = path.join(d, '.git');
    let st = null;
    try { st = fs.statSync(dot); } catch (e) { /* not here */ }
    if (st && st.isDirectory()) { found = dot; break; }
    if (st && st.isFile()) {
      // "gitdir: <main>/.git/worktrees/<name>", whose commondir says where <main>/.git is.
      try {
        const gitdir = path.resolve(d, fs.readFileSync(dot, 'utf8').replace(/^gitdir:\s*/, '').trim());
        let common = gitdir;
        try { common = path.resolve(gitdir, fs.readFileSync(path.join(gitdir, 'commondir'), 'utf8').trim()); } catch (e) { /* not a worktree */ }
        found = common;
      } catch (e) { /* unreadable */ }
      break;
    }
    if (path.dirname(d) === d) break;
  }
  commons.set(dir, found);
  return found;
}

module.exports = { Store, gitCommon };
