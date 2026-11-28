'use strict';
// The extension against a real service: tests/test_vscode.py starts one with a
// project "demo" (tests.test_planning.plan_text, p-4k7x2m, moved to todo/) and runs
// this with WATERRISE_TEST_PORT and WATERRISE_STATE_DIR. Without them it skips.

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('path');
const vscode = require('./fake-vscode');
const { Service } = require('../lib/service');

const PORT = Number(process.env.WATERRISE_TEST_PORT || 0);
const skip = !PORT && 'needs a service: tests/test_vscode.py runs this';

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
async function until(what, fn, wait = 5000) {
  const end = Date.now() + wait;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() > end) throw new Error(`waited for ${what}`);
    await sleep(50);
  }
}

test('the extension answers what waits, through the service', { skip }, async (t) => {
  vscode.settings.port = PORT;
  const ext = require('../extension');
  const subscriptions = [];
  // Its event stream stays open: closed whatever the test found.
  t.after(() => { for (const s of subscriptions) if (s && s.dispose) s.dispose(); });
  ext.activate({ subscriptions, extension: { packageJSON: { waterriseVersion: 'test' } },
                 globalState: { get: () => true, update() {} },
                 workspaceState: { get: (k, d) => d, update() {} } });
  const service = new Service({ port: PORT });
  const waiting = vscode.views['waterrise.waiting'].treeDataProvider;
  const projects = vscode.views['waterrise.projects'].treeDataProvider;

  // What waits on the user: the plan's decision, and its gated step.
  const items = await until('the waiting view', async () => (await waiting.getChildren()).length && waiting.getChildren());
  assert.equal(items[0].id, 'p-4k7x2m');
  const entries = await waiting.getChildren(items[0]);
  const whats = entries.map(e => e.entry.what);
  assert.deepEqual(whats.sort(), ['approval', 'decision']);
  assert.equal(vscode.views['waterrise.waiting'].badge.value, entries.length);

  // Only this folder's: none of the window's folders is the project, so nothing.
  await vscode.commands.executeCommand('waterrise.waitingHere');
  assert.deepEqual(await waiting.getChildren(), []);
  assert.match(vscode.views['waterrise.waiting'].message, /Nothing waits on you in this folder \(\d+ elsewhere\)/);
  const project = (await service.repos()).repos.find(r => r.slug === 'demo').path;
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: path.join(project, 'planning') } }];
  assert.equal((await waiting.getChildren()).length, 1, 'a folder inside the project is the project');
  await vscode.commands.executeCommand('waterrise.waitingAll');
  vscode.workspace.workspaceFolders = [];
  assert.equal((await waiting.getChildren()).length, 1);

  // A decision: the second option, picked from the list.
  const decision = entries.find(e => e.entry.what === 'decision');
  assert.equal(waiting.getTreeItem(decision).command.command, 'waterrise.act');
  vscode.answers.push({ kind: 'quickPick', value: 'mail' });
  await vscode.commands.executeCommand('waterrise.act', decision);
  let view = await service.item('demo', 'p-4k7x2m');
  assert.deepEqual(view.answers.decisions.alerts.selected, ['mail']);
  const offered = vscode.shown.filter(s => s.kind === 'quickPick').at(-1).items.map(i => i.id);
  assert.deepEqual(offered, ['ntfy', 'mail', '__own', '__open']);

  // An own answer instead.
  vscode.answers.push({ kind: 'quickPick', value: '__own' }, { kind: 'inputBox', value: 'Signal, please' });
  await vscode.commands.executeCommand('waterrise.act', decision);
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.answers.decisions.alerts.text, 'Signal, please');

  // The gate, approved with a note, on the hash of the text that was shown.
  const gateEntry = entries.find(e => e.entry.what === 'approval');
  vscode.answers.push({ kind: 'quickPick', value: { id: 'note' } }, { kind: 'inputBox', value: 'go ahead' });
  await vscode.commands.executeCommand('waterrise.act', gateEntry);
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.approvals['s1-2'].status, 'approved');
  assert.equal(view.answers.approvals['s1-2'].note, 'go ahead');

  // Disapproved from the menu, with why; the waiting view follows.
  vscode.answers.push({ kind: 'inputBox', value: 'not on a Friday' });
  await vscode.commands.executeCommand('waterrise.disapprove', gateEntry);
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.approvals['s1-2'].status, 'disapproved');

  // The plan as a whole, approved from its entry's menu.
  await vscode.commands.executeCommand('waterrise.approve', { slug: 'demo', id: 'p-4k7x2m', local: '', entry: { what: 'plan-approval' } });
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.plan_approval.status, 'approved');

  // Projects: the plan's phase and steps, the gated step approved from its menu.
  const repo = (await projects.getChildren()).find(n => n.slug === 'demo');
  const lane = (await projects.getChildren(repo)).find(n => n.lane.folder === 'todo');
  const item = (await projects.getChildren(lane)).find(n => n.id === 'p-4k7x2m');
  const rows = await projects.getChildren(item);
  const phase = rows.find(r => r.type === 'phase');
  const stepRows = await projects.getChildren(phase);
  const gate = stepRows.find(s => s.local === 's1-2');
  assert.match(projects.getTreeItem(gate).contextValue, /\bapprovable\b/);
  await vscode.commands.executeCommand('waterrise.approve', gate);
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.approvals['s1-2'].status, 'approved');

  // The user's own step, ticked; and a comment on it.
  const mine = stepRows.find(s => s.local === 's1-3');
  assert.match(projects.getTreeItem(mine).contextValue, /\btickable\b/);
  await vscode.commands.executeCommand('waterrise.tick', mine);
  vscode.answers.push({ kind: 'inputBox', value: 'rang twice' });
  await vscode.commands.executeCommand('waterrise.comment', mine);
  view = await service.item('demo', 'p-4k7x2m');
  assert.equal(view.answers.steps['s1-3'].state, 'done');
  assert.deepEqual(view.answers.comments.map(c => [c.on, c.text]), [['s1-3', 'rang twice']]);

  // A plan's page in a tab: the service's page in a frame.
  await vscode.commands.executeCommand('waterrise.open', mine);
  const tab = vscode.shown.filter(s => s.kind === 'panel').at(-1);
  assert.match(tab.panel.webview.html, new RegExp(`src="http://127\\.0\\.0\\.1:${PORT}/r/demo/i/p-4k7x2m#s1-3"`));
  assert.match(tab.panel.webview.html, new RegExp(`frame-src http://127\\.0\\.0\\.1:${PORT}`));
  // Without it VS Code's sandbox reaches the frame and the page never runs.
  assert.equal(tab.panel.options.enableScripts, true);
  assert.doesNotMatch(tab.panel.webview.html, /<script/);

  // Pause, then continue.
  await vscode.commands.executeCommand('waterrise.pause', item);
  assert.ok((await service.item('demo', 'p-4k7x2m')).answers.paused);
  await vscode.commands.executeCommand('waterrise.resume', item);
  assert.equal((await service.item('demo', 'p-4k7x2m')).answers.paused, undefined);

  // The update check reads the service's answer, and says what it found.
  vscode.answers.push({ kind: 'info', value: undefined });
  await vscode.commands.executeCommand('waterrise.update');
  const said = vscode.shown.filter(s => s.kind === 'info' || s.kind === 'error').at(-1);
  assert.ok(said, 'the update check said something');
});
