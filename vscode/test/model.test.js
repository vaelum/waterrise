'use strict';
// node --test vscode/test/ : the extension's pure parts, without VS Code.

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('path');
const m = require('../lib/model');
const { parseSSE, stateDir } = require('../lib/service');

const repos = [
  { slug: 'b', name: 'beta', path: '/w/beta', items: [], waiting: [{ id: 'p-aaaaaa', title: 'B plan', for_user: [{ what: 'decision', local: 'x', text: 'X?' }] }] },
  { slug: 'a', name: 'alpha', path: '/w/alpha', items: [], waiting: [
    { id: 'p-bbbbbb', title: 'A plan', for_user: [{ what: 'approval', local: 's1-1', text: 'Ship' }, { what: 'step', local: 's1-2', text: 'Tick' }] }] },
  { slug: 'z', name: 'gone', path: '/w/gone', missing: true },
];

test('waiting counts every entry, and lists the workspace project first', () => {
  assert.equal(m.waitingCount(repos), 3);
  assert.deepEqual(m.waitingItems(repos).map(w => w.id), ['p-bbbbbb', 'p-aaaaaa']);
  assert.deepEqual(m.waitingItems(repos, ['/w/beta/']).map(w => w.id), ['p-aaaaaa', 'p-bbbbbb']);
  assert.equal(m.sortRepos(repos).at(-1).slug, 'z', 'a missing project goes last');
});

test('a draft does not wait on the user yet', () => {
  const repo = { slug: 'd', path: '/w/d', items: [{ id: 'p-draft1', folder: 'draft' }, { id: 'p-todo01', folder: 'todo' }, { id: 'p-done01', folder: 'done' }],
    waiting: ['p-draft1', 'p-todo01', 'p-done01'].map(id => ({ id, title: id, for_user: [{ what: 'decision', local: 'x' }] })) };
  assert.deepEqual(m.waitingItems([repo]).map(w => w.id), ['p-todo01', 'p-done01']);
  assert.equal(m.waitingCount([repo]), 2);
});

test('a project is here when a folder is it, lies in it, holds it, or is its worktree', () => {
  const repo = { path: '/w/alpha', common: '/w/alpha/.git' };
  assert.ok(m.isHere(repo, ['/w/alpha']));
  assert.ok(m.isHere(repo, ['/w/alpha/sub/dir']));
  assert.ok(m.isHere(repo, ['/w']));
  assert.ok(m.isHere(repo, [{ path: '/elsewhere/alpha-wt', common: '/w/alpha/.git/' }]));
  assert.ok(!m.isHere(repo, ['/w/alphabet', '/x']), 'a name that only starts the same is another folder');
  assert.ok(!m.isHere(repo, []));
  assert.deepEqual(m.hereOnly(repos, ['/w/beta']).map(r => r.slug), ['b']);
  assert.equal(m.waitingCount(m.hereOnly(repos, ['/w/alpha'])), 2);
});

test('lanes come in working order, done only when asked', () => {
  const repo = { items: [
    { id: 'p-1', folder: 'done' }, { id: 'p-2', folder: 'todo' }, { id: 'p-3', folder: 'in-progress' }, { id: 'n-1', folder: 'notes' }] };
  assert.deepEqual(m.lanes(repo).map(l => l.folder), ['in-progress', 'todo', 'notes']);
  assert.deepEqual(m.lanes(repo, { showDone: true }).map(l => l.folder), ['in-progress', 'todo', 'notes', 'done']);
});

const view = {
  id: 'p-bbbbbb', kind: 'plan',
  data: {
    title: 'A plan',
    decision: [
      { id: 'x', question: 'X?', option: [{ id: 'a', label: 'A', hint: 'first' }, { id: 'b', label: 'B' }], recommend: 'b' },
      { id: 'y', question: 'Y?', option: [{ id: 'a', label: 'A' }], resolved: ['a'] },
    ],
    phase: [{ id: 'p1', title: 'One', step: [
      { id: 's1-1', title: 'Ship', by: 'agent', gate: true },
      { id: 's1-2', title: 'Tick', by: 'user', needs: ['s1-1'] },
      { id: 's1-3', title: 'Done gated', by: 'agent', gate: true, state: 'done' }] }],
  },
  answers: { decisions: { x: { selected: ['a'], text: '' } }, steps: {} },
  approvals: { 's1-1': { status: 'none', current: 'h1' }, 's1-3': { status: 'approved', current: 'h3' } },
  plan_approval: { status: 'approved', current: 'hp' },
};

test('a decision is found, and its options marked', () => {
  assert.equal(m.findDecision(view, 'x').question, 'X?');
  assert.equal(m.findDecision({ id: 'd-cccccc', kind: 'decision', data: { question: 'Q?' } }, 'whatever').id, 'd-cccccc');
  const picks = m.decisionPicks(m.findDecision(view, 'x'), view.answers.decisions.x);
  assert.deepEqual(picks.map(p => [p.id, p.description, p.picked]), [['a', 'your answer', true], ['b', 'recommended', false]]);
  assert.equal(picks[0].detail, 'first');
});

test('a plan shows its open decisions, then its phases', () => {
  assert.deepEqual(m.planRows(view).map(r => r.type + ':' + (r.decision || r.phase).id), ['decision:x', 'phase:p1']);
  assert.equal(m.phaseDescription(view.data.phase[0]), 'p1 · 1/3');
});

test("a step's menu offers what the service would take", () => {
  const [gated, user, doneGated] = view.data.phase[0].step;
  assert.match(m.stepContext(view, gated), /\bapprovable\b/);
  assert.doesNotMatch(m.stepContext(view, gated), /\btickable\b/);
  assert.match(m.stepContext(view, user), /\btickable\b/);
  assert.doesNotMatch(m.stepContext(view, doneGated), /\bapprovable\b/, 'done and approved: nothing to answer');
  const ticked = { ...view, answers: { steps: { 's1-2': { state: 'done' } } } };
  assert.match(m.stepContext(ticked, user), /\buntickable\b/);
  const stale = { ...view, approvals: { 's1-1': { status: 'stale' } } };
  assert.doesNotMatch(m.stepContext(stale, gated), /\bapprovable\b/, 'a changed gate is reviewed on its page');
});

test('an entry whose text changed since the answer is not approved blind', () => {
  assert.match(m.entryContext({ what: 'approval', text: 'Ship' }), /\bapprovable\b/);
  assert.doesNotMatch(m.entryContext({ what: 'approval', text: 'Ship (changed since your approved answer)' }), /\bapprovable\b/);
  assert.match(m.entryContext({ what: 'step', text: 'Tick' }), /\btickable\b/);
});

test('versions compare without the assets hash', () => {
  assert.equal(m.bareVersion('2026.11.4.dev0-2f99b697'), '2026.11.4.dev0');
});

test('server-sent events are read across chunks', () => {
  let { events, rest } = parseSSE('event: hello\ndata: {"version": "1"}\n\n: still here\n\nevent: change\ndata: {"slu');
  assert.deepEqual(events, [{ event: 'hello', data: { version: '1' } }]);
  ({ events, rest } = parseSSE(rest + 'gs": ["a"], "index": true}\n\n'));
  assert.deepEqual(events, [{ event: 'change', data: { slugs: ['a'], index: true } }]);
  assert.equal(rest, '');
});

test('the state folder is found the way waterrise finds it', () => {
  assert.equal(stateDir('', { XDG_STATE_HOME: '/x' }, 'linux'), path.join('/x', 'waterrise'));
  assert.equal(stateDir('', { WATERRISE_STATE_DIR: '/s', XDG_STATE_HOME: '/x' }, 'linux'), '/s');
  assert.equal(stateDir('', { LOCALAPPDATA: 'C:\\L' }, 'win32'), path.join('C:\\L', 'waterrise', 'state'));
  assert.equal(stateDir('/given', {}, 'linux'), '/given');
});
