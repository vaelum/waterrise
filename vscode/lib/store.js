// What the view reads, kept current from the service's event stream: the
// projects (GET /api/repos).
'use strict';

const fs = require('fs');
const path = require('path');
const vscode = require('vscode');

const GAP = 1000;   // at most one reload of the projects a second, as the pages do
// A failed load is tried again by itself: after 2 s, then 4 s, … at most 30 s
// apart, until one works. Before, a load that failed while the event stream
// stayed open (a slow or restarting service) left the views down until a
// file changed.
const RETRY_FIRST = 2000, RETRY_MOST = 30000;

class Store {
  /** @param {import('./service').Service} service */
  constructor(service) {
    this.service = service;
    this.repos = [];
    this.up = false;
    this.version = null;
    this.instance = null;
    this.error = null;
    this.emitter = new vscode.EventEmitter();
    this.onDidChange = this.emitter.event;
    this.loading = null;
    this.again = false;
    this.last = 0;
    this.timer = null;
    this.stream = null;
    this.retryTimer = null;
    this.retryPause = RETRY_FIRST;
    this.onlyHere = false;    // Projects: only this window's (the view's filter)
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

  dispose() { this.disposed = true; if (this.stream) this.stream.close(); clearTimeout(this.timer); clearTimeout(this.retryTimer); }

  /** The port or state folder changed: start over. */
  reconnect() {
    clearTimeout(this.retryTimer); this.retryTimer = null; this.retryPause = RETRY_FIRST;
    if (this.stream) this.stream.reconnect();
    this.reload();
  }

  heard(name, data) {
    if (name === 'hello') {
      this.version = data && data.version;
      return;
    }
    if (name !== 'change') return;
    const slugs = (data && data.slugs) || [];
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
        this.retryPause = RETRY_FIRST;
        clearTimeout(this.retryTimer); this.retryTimer = null;
      } catch (e) {
        this.down(e.message);
        this.retryLater();
      } finally {
        this.last = Date.now();
        this.loading = null;
      }
      this.emitter.fire();
      if (this.again) { this.again = false; this.schedule(); }
    })();
    return this.loading;
  }

  /** Load again after the current pause, which doubles each time up to RETRY_MOST. */
  retryLater() {
    if (this.disposed || this.retryTimer) return;
    const wait = this.retryPause;
    this.retryPause = Math.min(this.retryPause * 2, RETRY_MOST);
    this.retryTimer = setTimeout(() => { this.retryTimer = null; this.reload(); }, wait);
  }

  down(why) {
    const was = this.up;
    this.up = false;
    this.error = why;
    if (was) this.emitter.fire();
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

module.exports = { Store, gitCommon, RETRY_FIRST, RETRY_MOST };
