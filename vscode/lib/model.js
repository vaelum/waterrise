// What the views show, worked out from the service's JSON: no vscode here,
// so the tests run it under plain node.
'use strict';

// The lanes in the order a reader looks for work; done last, and only when asked.
const LANES = [
  { folder: 'in-progress', title: 'In progress' },
  { folder: 'todo', title: 'To do' },
  { folder: 'draft', title: 'Draft' },
  { folder: 'notes', title: 'Notes' },
  { folder: 'reports', title: 'Reports' },
  { folder: 'done', title: 'Done' },
];

const WHAT = {
  decision: { verb: 'Answer', icon: 'question' },
  approval: { verb: 'Approve or disapprove', icon: 'shield' },
  'plan-approval': { verb: 'Approve the plan', icon: 'shield' },
  step: { verb: 'Do', icon: 'person' },
  disapproved: { verb: 'Disapproved', icon: 'error' },
};

const STEP_ICON = {
  done: 'pass-filled', active: 'sync', blocked: 'warning', dropped: 'circle-slash', open: 'circle-large-outline',
};

/** Projects, the workspace's own first, then by name; missing ones last. */
function sortRepos(repos, folders = []) {
  const rank = r => (r.missing ? 2 : isHere(r, asFolders(folders)) ? 0 : 1);
  return [...(repos || [])].sort((a, b) => rank(a) - rank(b) || String(a.name || a.slug).localeCompare(String(b.name || b.slug)));
}

function normal(p) { return String(p || '').replace(/[\\/]+$/, '').replace(/\\/g, '/').toLowerCase(); }

function within(child, parent) { return child === parent || child.startsWith(parent + '/'); }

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

/** Folders as { path, common }; a plain path stands for { path }. */
function asFolders(folders) { return (folders || []).map(f => (typeof f === 'string' ? { path: f } : f)); }

/** Only the projects open in this window. */
function hereOnly(repos, folders) { return (repos || []).filter(r => isHere(r, folders)); }

/** What of a project waits on the user: a draft's questions wait until it is put in todo. */
function waitingOf(repo) {
  const folder = new Map((repo.items || []).map(i => [i.id, i.folder]));
  return (repo.waiting || []).filter(w => (w.for_user || []).length && folder.get(w.id) !== 'draft');
}

/** Every item that waits on the user, with its entries, across projects. */
function waitingItems(repos, folders = []) {
  const out = [];
  for (const repo of sortRepos(repos, folders)) {
    for (const w of waitingOf(repo)) out.push({ repo, id: w.id, title: w.title, entries: w.for_user });
  }
  return out;
}

function waitingCount(repos) {
  return (repos || []).reduce((n, r) => n + waitingOf(r).reduce((m, w) => m + w.for_user.length, 0), 0);
}

/** A project's lanes that have items, each with them, in the service's order. */
function lanes(repo, { showDone = false } = {}) {
  const items = (repo.items || []).filter(i => !i.broken || i.folder);
  return LANES.filter(l => showDone || l.folder !== 'done')
    .map(l => ({ ...l, items: items.filter(i => i.folder === l.folder) }))
    .filter(l => l.items.length);
}

function itemDescription(it) {
  const parts = [it.id];
  const s = it.steps || {};
  if (s.total) parts.push(`${s.done}/${s.total}`);
  if ((it.for_user || []).length) parts.push(`${it.for_user.length} for you`);
  if (it.paused) parts.push('paused');
  return parts.join(' · ');
}

function itemIcon(it) {
  if (it.broken) return 'warning';
  if (it.paused) return 'debug-pause';
  if ((it.for_user || []).length) return 'bell-dot';
  return { plan: 'checklist', decision: 'question', note: 'note', report: 'graph', review: 'eye' }[it.kind] || 'file';
}

function steps(view) {
  return ((view && view.data && view.data.phase) || []).flatMap(ph => ph.step || []);
}

function findStep(view, local) { return steps(view).find(s => s.id === local) || null; }

/** A decision of the item: the item itself for a decision item. */
function findDecision(view, local) {
  if (!view) return null;
  if (view.kind === 'decision') return { ...view.data, id: view.id };
  return ((view.data && view.data.decision) || []).find(d => d.id === local) || null;
}

/** The approval the page reads for a gated step, or for the plan (no local). */
function approvalOf(view, local) {
  return (local ? (view.approvals || {})[local] : view.plan_approval) || { status: 'none' };
}

function decisionOpen(dec) { return !(dec.resolved || []).length; }

/** The options of a decision as picks, the recommended and the answered marked. */
function decisionPicks(dec, answer) {
  const rec = new Set(Array.isArray(dec.recommend) ? dec.recommend : dec.recommend ? [dec.recommend] : []);
  const chosen = new Set((answer && answer.selected) || []);
  return (dec.option || []).map(o => ({
    id: o.id,
    label: o.label || o.id,
    description: [rec.has(o.id) ? 'recommended' : '', chosen.has(o.id) ? 'your answer' : ''].filter(Boolean).join(' · '),
    detail: o.hint || o.details || o.summary || undefined,
    picked: chosen.has(o.id),
  }));
}

/** What a step's line says beside its title. */
function stepDescription(step) {
  const parts = [step.id, step.by];
  if (step.gate) parts.push('gate');
  if (step.state && step.state !== 'open') parts.push(step.state);
  return parts.filter(Boolean).join(' · ');
}

function stepTooltip(step) {
  const out = [`**${step.title || step.id}** (${step.id}, ${step.by || '?'}${step.state ? ', ' + step.state : ''})`];
  if (step.details) out.push(step.details);
  if (step.done_when) out.push(`*Done when:* ${step.done_when}`);
  if ((step.needs || []).length) out.push(`*Needs:* ${step.needs.join(', ')}`);
  if (step.reason) out.push(`*${step.state}:* ${step.reason}`);
  return out.join('\n\n');
}

/**
 * contextValue words for a tree row: the menus in package.json match them.
 * `answers` is the item's answers, for a user step ticked in the page.
 */
function stepContext(view, step) {
  const words = ['step', 'openable', 'commentable'];
  const state = step.state || 'open';
  const finished = state === 'done' || state === 'dropped';
  if (step.by === 'user' && !finished) {
    const tick = ((view.answers || {}).steps || {})[step.id];
    words.push(tick && tick.state === 'done' ? 'untickable' : 'tickable');
  }
  if (step.gate && state !== 'dropped') {
    const a = approvalOf(view, step.id);
    if (a.status !== 'stale' && (!finished || a.status === 'none')) words.push('approvable');
  }
  return words.join(' ');
}

function entryContext(entry) {
  const words = ['waiting', 'openable', 'commentable'];
  if (entry.what === 'step') words.push('tickable');
  if ((entry.what === 'approval' || entry.what === 'plan-approval') && !/changed since/.test(entry.text || '')) words.push('approvable');
  return words.join(' ');
}

function itemContext(it) {
  const words = ['item', 'openable', 'commentable'];
  if (it.kind === 'plan' && it.folder !== 'done') words.push(it.paused ? 'resumable' : 'pausable');
  return words.join(' ');
}

/** A plan's rows under its item: open decisions first, then its phases. */
function planRows(view) {
  const rows = [];
  const decisions = view.kind === 'decision' ? [] : ((view.data && view.data.decision) || []).filter(decisionOpen);
  for (const d of decisions) rows.push({ type: 'decision', decision: d });
  for (const ph of (view.data && view.data.phase) || []) rows.push({ type: 'phase', phase: ph });
  return rows;
}

function phaseDescription(ph) {
  const s = ph.step || [];
  const done = s.filter(x => x.state === 'done' || x.state === 'dropped').length;
  return `${ph.id} · ${done}/${s.length}`;
}

/** waterrise's version without the assets' hash: 2026.11.4.dev0-2f99b697 → 2026.11.4.dev0. */
function bareVersion(v) { return String(v || '').split('-')[0]; }

module.exports = {
  isHere, hereOnly, waitingOf,
  LANES, WHAT, STEP_ICON, sortRepos, waitingItems, waitingCount, lanes, itemDescription, itemIcon, steps,
  findStep, findDecision, approvalOf, decisionOpen, decisionPicks, stepDescription, stepTooltip, stepContext,
  entryContext, itemContext, planRows, phaseDescription, bareVersion,
};
