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

test('waiting counts every entry, and the workspace project comes first', () => {
  assert.equal(m.waitingCount(repos), 3);
  assert.deepEqual(m.sortRepos(repos).map(r => r.slug), ['a', 'b', 'z']);
  assert.deepEqual(m.sortRepos(repos, ['/w/beta/']).map(r => r.slug), ['b', 'a', 'z']);
  assert.equal(m.sortRepos(repos).at(-1).slug, 'z', 'a missing project goes last');
});

test('a draft does not wait on the user yet', () => {
  const repo = { slug: 'd', path: '/w/d', items: [{ id: 'p-draft1', folder: 'draft' }, { id: 'p-todo01', folder: 'todo' }, { id: 'p-done01', folder: 'done' }],
    waiting: ['p-draft1', 'p-todo01', 'p-done01'].map(id => ({ id, title: id, for_user: [{ what: 'decision', local: 'x' }] })) };
  assert.deepEqual(m.waitingOf(repo).map(w => w.id), ['p-todo01', 'p-done01']);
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

test('a project lists its plans in progress, then to do; the quick pick has everything', () => {
  const repo = { slug: 'r', name: 'r', path: '/w/r', items: [
    { id: 'p-1', folder: 'done' }, { id: 'p-2', folder: 'todo' }, { id: 'p-3', folder: 'in-progress' }, { id: 'n-1', folder: 'notes' },
    { id: 'p-4', folder: 'draft' }, { folder: 'todo', broken: true }] };
  assert.deepEqual(m.activeItems(repo).map(i => i.id), ['p-3', 'p-2']);
  assert.deepEqual(m.allItems([repo]).map(x => x.it.id), ['p-3', 'p-2', 'p-4', 'n-1', 'p-1']);
});

test("a draft's questions do not ring the bell", () => {
  const ask = [{ what: 'decision' }];
  assert.equal(m.itemIcon({ kind: 'plan', folder: 'draft', for_user: ask }), 'checklist');
  assert.equal(m.itemIcon({ kind: 'plan', folder: 'todo', for_user: ask }), 'bell-dot');
  assert.doesNotMatch(m.itemDescription({ id: 'p-1', folder: 'draft', for_user: ask }), /for you/);
});

test('the Service view is a flat list: what runs, then what can be done to it', () => {
  const up = m.serviceRows({ up: true, version: '2026.11.5-abc', base: 'http://127.0.0.1:8765', ownVersion: '2026.11.5' });
  assert.deepEqual(up.map(r => r.id), ['state', 'update', 'restart', 'log', 'browser']);
  assert.equal(up[0].label, 'waterrise 2026.11.5');
  assert.equal(up[0].description, 'running on 127.0.0.1:8765');
  assert.doesNotMatch(up[0].tooltip, /came with/);
  assert.match(m.serviceRows({ up: true, version: '2026.11.5', ownVersion: '2026.11.4' })[0].tooltip, /came with 2026\.11\.4/);
  const add = m.serviceRows({ up: true, version: '1', unregistered: ['app', 'lib'] });
  assert.deepEqual(add.find(r => r.id === 'add').description, 'app, lib');
  const down = m.serviceRows({ up: false, error: 'connection refused' });
  assert.deepEqual(down.map(r => r.id), ['state', 'start', 'log']);
  assert.equal(down[0].description, 'connection refused');
  assert.ok(down.slice(1).every(r => r.command), 'every action row does something when clicked');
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

test('comment threads: open ones by item, the answered ones first; resolved only when asked', () => {
  const repos = [{ slug: 'a', name: 'a', items: [
    { id: 'p-1', threads: [
      { id: 'c1', text: 'waiting', at: '2', waits_on: 'agent' },
      { id: 'c2', text: 'answered', at: '1', waits_on: 'user' },
      { id: 'c3', text: 'done', at: '3', resolved: { by: 'user' } },
    ] },
    { id: 'p-2', threads: [{ id: 'c1', text: 'old', resolved: { by: 'migrated' } }] },
  ] }];
  const open = m.commentGroups(repos);
  assert.deepEqual(open.map(g => [g.it.id, g.threads.map(t => t.id)]), [['p-1', ['c2', 'c1']]]);
  assert.deepEqual(m.commentGroups(repos, [], true).map(g => g.threads.length), [3, 1]);
  assert.equal(m.answeredCount(repos), 1);
  assert.equal(m.threadState(repos[0].items[0].threads[1]), 'answered');
  assert.equal(m.threadState(repos[0].items[0].threads[2]), 'resolved');
  assert.deepEqual(m.threadMessages({ text: 'q', at: 't', replies: [{ by: 'agent', text: 'a' }] }).map(x => x.by), ['user', 'agent']);
  assert.equal(m.oneLine('a\n  b', 80), 'a b');
});
