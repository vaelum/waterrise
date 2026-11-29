// What the view shows, worked out from the service's JSON: no vscode here, so
// the tests run it under plain node. Answering is the pages' job; this only
// finds what to open.
'use strict';

// Claude Code's command for a new tab: (sessionId, initialPrompt, viewColumn).
const CLAUDE_OPEN = 'claude-vscode.editor.open';

// The lanes a plan is worked in, in the order a reader looks for work.
const ACTIVE = ['in-progress', 'todo'];
// Every lane, for the quick pick: done last.
const ORDER = ['in-progress', 'todo', 'draft', 'notes', 'reports', 'done'];

/** Projects, the workspace's own first, then by name; missing ones last. */
function sortRepos(repos, folders = []) {
  const rank = r => (r.missing ? 2 : isHere(r, folders) ? 0 : 1);
  return [...(repos || [])].sort((a, b) => rank(a) - rank(b) || String(a.name || a.slug).localeCompare(String(b.name || b.slug)));
}

function normal(p) { return String(p || '').replace(/[\\/]+$/, '').replace(/\\/g, '/').toLowerCase(); }

function within(child, parent) { return child === parent || child.startsWith(parent + '/'); }

/** Folders as { path, common }; a plain path stands for { path }. */
function asFolders(folders) { return (folders || []).map(f => (typeof f === 'string' ? { path: f } : f)); }

/**
 * Whether a project is open in this window: a folder is the project, lies in
 * it or holds it, or is a worktree of it (the same git common directory).
 * `folders`: [{ path, common? }] (common: the folder's git common directory).
 */
function isHere(repo, folders = []) {
  const at = normal(repo.path), common = normal(repo.common);
  return asFolders(folders).some(f => {
    const p = normal(f.path);
    if (p && at && (within(p, at) || within(at, p))) return true;
    return !!(common && f.common && normal(f.common) === common);
  });
}

/** Only the projects open in this window. */
function hereOnly(repos, folders) { return (repos || []).filter(r => isHere(r, folders)); }

/** What of a project waits on the user: a draft's questions wait until it is put in todo. */
function waitingOf(repo) {
  const folder = new Map((repo.items || []).map(i => [i.id, i.folder]));
  return (repo.waiting || []).filter(w => (w.for_user || []).length && folder.get(w.id) !== 'draft');
}

function waitingCount(repos) {
  return (repos || []).reduce((n, r) => n + waitingOf(r).reduce((m, w) => m + w.for_user.length, 0), 0);
}

/** A project's plans being worked on: in progress, then to do, in the service's order. */
function activeItems(repo) {
  const items = (repo.items || []).filter(i => i.id && ACTIVE.includes(i.folder));
  return ACTIVE.flatMap(f => items.filter(i => i.folder === f));
}

/** Everything worth opening, across projects (this window's first), done last. */
function allItems(repos, folders = []) {
  const out = [];
  for (const repo of sortRepos(repos, folders)) {
    const items = (repo.items || []).filter(i => i.id);
    for (const f of ORDER) for (const it of items.filter(i => i.folder === f)) out.push({ repo, it });
  }
  return out;
}

function itemDescription(it) {
  const parts = [it.id];
  const s = it.steps || {};
  if (s.total) parts.push(`${s.done}/${s.total}`);
  if (it.folder !== 'draft' && (it.for_user || []).length) parts.push(`${it.for_user.length} for you`);
  if (it.paused) parts.push('paused');
  return parts.join(' · ');
}

function itemIcon(it) {
  if (it.broken) return 'warning';
  if (it.paused) return 'debug-pause';
  if (it.folder !== 'draft' && (it.for_user || []).length) return 'bell-dot';
  if (it.folder === 'in-progress') return 'play-circle';
  return { plan: 'checklist', decision: 'question', note: 'note', report: 'graph', review: 'eye' }[it.kind] || 'file';
}

// ---- comment threads (amos, 2026-11-29) ----------------------------------- //
// Every thread the user started, from the service's `threads` on each item:
// whole while open, a line each once resolved. Only the user resolves one.

/** Who a thread waits on now, as a short phrase. */
function threadState(t) {
  if (t.resolved) return 'resolved';
  return t.waits_on === 'user' ? 'answered' : 'waiting for the agent';
}

/**
 * The items with threads, this window's projects first: [{ repo, it, threads }],
 * each item's threads the open ones first (answered before waiting), then
 * the resolved ones when `withResolved`.
 */
function commentGroups(repos, folders = [], withResolved = false) {
  const rank = t => (t.resolved ? 2 : t.waits_on === 'user' ? 0 : 1);
  const out = [];
  for (const repo of sortRepos(repos, folders)) {
    if (repo.missing) continue;
    for (const it of repo.items || []) {
      const threads = (it.threads || []).filter(t => withResolved || !t.resolved)
        .sort((a, b) => rank(a) - rank(b) || String(b.at || '').localeCompare(String(a.at || '')));
      if (threads.length) out.push({ repo, it, threads });
    }
  }
  return out;
}

/** Threads the agent has answered: they wait on the user. */
function answeredCount(repos) {
  return (repos || []).reduce((n, r) => n + (r.items || []).reduce((m, it) =>
    m + (it.threads || []).filter(t => !t.resolved && t.waits_on === 'user').length, 0), 0);
}

function oneLine(text, most = 80) {
  const s = String(text || '').replace(/\s+/g, ' ').trim();
  return s.length > most ? s.slice(0, most - 1) + '…' : s;
}

/** A thread's messages: the user's first, then the replies. */
function threadMessages(t) {
  return [{ by: 'user', text: t.text, at: t.at }].concat(t.replies || []);
}

function bareVersion(v) { return String(v || '').split('-')[0]; }

/**
 * The Service view's rows, in a flat list: what the service is, then what can
 * be done to it. `unregistered`: names of workspace folders with plans that
 * waterrise does not know.
 */
function serviceRows({ up, version, base, error, ownVersion, unregistered = [] }) {
  if (!up) {
    return [
      { id: 'state', label: 'waterrise is not running', description: error || '', icon: 'error', color: 'errorForeground' },
      { id: 'start', label: 'Start the service', icon: 'play', command: 'waterrise.start' },
      { id: 'log', label: 'Show the service\'s log', icon: 'output', command: 'waterrise.showLog' },
    ];
  }
  const v = bareVersion(version), own = bareVersion(ownVersion);
  const rows = [
    { id: 'state', label: `waterrise ${v}`, description: `running on ${String(base || '').replace(/^https?:\/\//, '')}`,
      icon: 'pass-filled', color: 'testing.iconPassed', command: 'waterrise.openIndex',
      tooltip: 'Click: the overview' + (own && own !== v ? `\nThis extension came with ${own}: an install refreshes it` : '') },
    { id: 'update', label: 'Update waterrise…', description: 'pull, install, restart', icon: 'cloud-download', command: 'waterrise.update' },
    { id: 'restart', label: 'Restart the service', icon: 'debug-restart', command: 'waterrise.restart' },
    { id: 'log', label: 'Show the service\'s log', icon: 'output', command: 'waterrise.showLog' },
  ];
  if (unregistered.length) {
    rows.push({ id: 'add', label: 'Add this workspace\'s plans', description: unregistered.join(', '), icon: 'add', command: 'waterrise.addWorkspace' });
  }
  rows.push({ id: 'browser', label: 'Open the overview in the browser', icon: 'link-external', command: 'waterrise.openInBrowser' });
  return rows;
}

module.exports = {
  CLAUDE_OPEN, ACTIVE, sortRepos, isHere, hereOnly, waitingOf, waitingCount, activeItems, allItems,
  itemDescription, itemIcon, bareVersion, serviceRows,
  threadState, commentGroups, answeredCount, oneLine, threadMessages,
};
