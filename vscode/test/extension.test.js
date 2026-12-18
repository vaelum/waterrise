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

/** A `waterrise` command that runs this checkout's waterrise, for `waterrise.command`. */
function cliOfThisCheckout() {
  const fs = require('fs');
  const dir = fs.mkdtempSync(path.join(require('os').tmpdir(), 'wr-cli-'));
  const src = path.resolve(__dirname, '..', '..');
  const python = process.env.WATERRISE_TEST_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  if (process.platform === 'win32') {
    const f = path.join(dir, 'waterrise.cmd');
    fs.writeFileSync(f, `@echo off\r\nset "PYTHONPATH=${src}"\r\n"${python}" -m waterrise %*\r\n`);
    return f;
  }
  const f = path.join(dir, 'waterrise');
  fs.writeFileSync(f, `#!/bin/sh\nPYTHONPATH='${src}' exec '${python}' -m waterrise "$@"\n`, { mode: 0o755 });
  return f;
}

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

const lastPanel = () => vscode.shown.filter(s => s.kind === 'panel').at(-1);
// The page's address, without the `?in=vscode` that tells it where it is.
const frameOf = (p) => ((p.panel.webview.html.match(/<iframe src="([^"]+)"/) || [])[1] || '')
  .replace(/&amp;/g, '&').replace('?in=vscode&', '?').replace('?in=vscode', '');

test('the extension opens waterrise\'s pages, and answers nothing itself', { skip }, async (t) => {
  vscode.settings.port = PORT;
  const ext = require('../extension');
  const subscriptions = [];
  // Its event stream stays open: closed whatever the test found.
  t.after(() => { for (const s of subscriptions) if (s && s.dispose) s.dispose(); });
  ext.activate({ subscriptions, extension: { packageJSON: { waterriseVersion: 'test' } },
                 globalState: { get: () => true, update() {} },
                 workspaceState: { get: (k, d) => d, update() {} } });
  const service = new Service({ port: PORT });
  const view = vscode.views['waterrise.projects'];
  const projects = view.treeDataProvider;
  const base = `http://127.0.0.1:${PORT}`;

  // Nothing that answers a plan is registered: that is the pages' job. The
  // user's side of their comment threads is the one exception (below).
  for (const gone of ['waterrise.act', 'waterrise.approve', 'waterrise.tick', 'waterrise.comment', 'waterrise.pause']) {
    assert.ok(!vscode.registered.has(gone), `${gone} is not the extension's`);
  }

  // The project, and under it the plan in todo, with what waits on the user.
  const repos = await until('the projects', async () => (await projects.getChildren()).length && projects.getChildren());
  const repo = repos.find(n => n.slug === 'demo');
  assert.match(projects.getTreeItem(repo).description, /\d+ for you/);
  assert.equal(view.badge.value, 2, 'the decision and the gated step');
  const [item] = await projects.getChildren(repo);
  assert.equal(item.id, 'p-4k7x2m');
  assert.deepEqual(await projects.getChildren(item), [], 'a plan is read on its page, not in the tree');

  // A click opens its page in a tab: the service's own page in a frame.
  const click = projects.getTreeItem(item).command;
  await vscode.commands.executeCommand(click.command, ...click.arguments);
  const tab = lastPanel();
  assert.equal(frameOf(tab), `${base}/r/demo/i/p-4k7x2m`);
  assert.match(tab.panel.webview.html, new RegExp(`frame-src http://127\\.0\\.0\\.1:${PORT}`));
  // Without it VS Code's sandbox reaches the frame and the page never runs.
  assert.equal(tab.panel.options.enableScripts, true);
  assert.match(tab.panel.webview.html, /<iframe src="[^"]+\?in=vscode"/, 'the page knows it is in VS Code');
  // One script: the relay for "Start work plan", allowed by its nonce alone.
  const nonce = tab.panel.webview.html.match(/script-src 'nonce-([^']+)'/)[1];
  assert.equal(tab.panel.webview.html.match(/<script/g).length, 1);
  assert.match(tab.panel.webview.html, new RegExp(`<script nonce="${nonce.replace(/[+/=]/g, '\\$&')}">`));
  // VS Code's keys pressed in the page come back through the same relay.
  assert.match(tab.panel.webview.html, /d\.wr === 'key'[^\n]*press\(d\)/);

  // "Start work plan": the page's ask opens Claude Code with the prompt typed in.
  vscode.externalCommands.add('claude-vscode.editor.open');
  await tab.panel.receive({ wr: 'start-plan', slug: 'demo', id: 'p-4k7x2m' });
  const ran = vscode.shown.filter(s => s.kind === 'command').at(-1);
  assert.deepEqual([ran.id, ran.args[1]], ['claude-vscode.editor.open', '/waterrise-work-plan p-4k7x2m']);
  // "Fix" on the overview's findings (p-waaxaw s9-3): the same, with /waterrise-fix-check <project>.
  assert.match(tab.panel.webview.html, /d\.wr === 'fix-check'[^\n]*api\.postMessage\(\{ wr: 'fix-check', slug: d\.slug \}\)/);
  await tab.panel.receive({ wr: 'fix-check', slug: 'demo' });
  const fixed = vscode.shown.filter(s => s.kind === 'command').at(-1);
  assert.deepEqual([fixed.id, fixed.args[1]], ['claude-vscode.editor.open', '/waterrise-fix-check demo']);
  const shownFix = vscode.shown.length;
  await tab.panel.receive({ wr: 'fix-check', slug: 'no such/slug' });
  assert.equal(vscode.shown.length, shownFix, 'not a slug: nothing opens');
  await tab.panel.receive({ wr: 'fix-check', slug: 'elsewhere' });
  assert.equal(vscode.shown.at(-1).kind, 'error', 'a project the service does not know: said so, nothing opens');
  assert.match(vscode.shown.at(-1).msg, /no project elsewhere/);
  // "Work comments" on an app item's page (p-waaxaw s7-6): relayed, and only an app the service knows.
  assert.match(tab.panel.webview.html, /d\.wr === 'work-comments'[^\n]*api\.postMessage\(\{ wr: 'work-comments', slug: d\.slug, id: d\.id \}\)/);
  const shownWork = vscode.shown.length;
  await tab.panel.receive({ wr: 'work-comments', slug: 'demo', id: 'p-4k7x2m' });
  assert.equal(vscode.shown.length, shownWork, 'not an app id: nothing opens');
  await tab.panel.receive({ wr: 'work-comments', slug: 'demo', id: 'a-zzzzzz' });
  assert.equal(vscode.shown.at(-1).kind, 'error');
  assert.match(vscode.shown.at(-1).msg, /no app a-zzzzzz in demo/);
  // Not a plan, or no Claude Code: nothing opens; without it the prompt is copied.
  const before = vscode.shown.length;
  await tab.panel.receive({ wr: 'start-plan', slug: 'demo', id: 'not-an-id' });
  assert.equal(vscode.shown.length, before);
  vscode.externalCommands.delete('claude-vscode.editor.open');
  await tab.panel.receive({ wr: 'start-plan', slug: 'demo', id: 'p-4k7x2m' });
  assert.equal(vscode.shown.filter(s => s.kind === 'clipboard').at(-1).text, '/waterrise-work-plan p-4k7x2m');

  // The project's row opens the project's page.
  const repoClick = projects.getTreeItem(repo).command;
  await vscode.commands.executeCommand(repoClick.command, ...repoClick.arguments);
  assert.equal(frameOf(lastPanel()), `${base}/r/demo/`);
  // Tabs say waterrise and the project; a plan's tab, its title after.
  assert.equal(lastPanel().panel.title, 'waterrise - demo');
  assert.match(tab.panel.title, /^waterrise - demo · ./);

  // After a restart or Reload Window the tab comes back from the state it kept.
  const kept = JSON.parse(lastPanel().panel.webview.html.match(/let state = (.*);/)[1]);
  assert.deepEqual(kept, { path: '/r/demo/', title: 'waterrise - demo', query: [] });
  const fresh = { webview: { html: '', options: {}, onDidReceiveMessage() {} }, onDidDispose() {} };
  fresh.reveal = () => vscode.shown.push({ kind: 'panel', title: fresh.title, panel: fresh });
  await vscode.serializers.get('waterrise.page').deserializeWebviewPanel(fresh, { ...kept, path: '/', title: 'waterrise' });
  const restoredTab = { panel: fresh };
  assert.equal(frameOf(restoredTab), `${base}/`);
  assert.equal(fresh.title, 'waterrise');
  assert.equal(fresh.webview.options.enableScripts, true);

  // A link followed in a tab moves it: its title follows the page, and the
  // project's page opened again from the tree is a new tab, not this one.
  const projectTab = vscode.shown.filter(s => s.kind === 'panel' && frameOf(s) === `${base}/r/demo/`).at(-1).panel;
  projectTab.receive({ wr: 'at', path: '/r/demo/i/p-4k7x2m', title: 'waterrise - demo · moved' });
  assert.equal(projectTab.title, 'waterrise - demo · moved');
  // Ctrl+click, middle click or "Open in new tab" in a page: a tab of its own,
  // even for a page a tab shows already.
  const tabs = () => new Set(vscode.shown.filter(s => s.kind === 'panel').map(s => s.panel)).size;
  const had = tabs();
  await projectTab.receive({ wr: 'open', path: '/r/demo/i/p-4k7x2m', anchor: '' });
  await until('the new tab', () => tabs() === had + 1);
  assert.equal(frameOf(lastPanel()), `${base}/r/demo/i/p-4k7x2m`);
  assert.match(lastPanel().panel.title, /^waterrise - demo · ./);
  await projectTab.receive({ wr: 'open', path: '//elsewhere.example/x', anchor: '' });
  assert.equal(tabs(), had + 1, 'not another site');
  // An id right-clicked in a page: copied by the extension, and nothing but an id.
  await projectTab.receive({ wr: 'copy', text: 'p-4k7x2m' });
  assert.equal(vscode.shown.filter(s => s.kind === 'clipboard').at(-1).text, 'p-4k7x2m');
  await projectTab.receive({ wr: 'copy', text: 'rm -rf /' });
  assert.equal(vscode.shown.filter(s => s.kind === 'clipboard').at(-1).text, 'p-4k7x2m');
  // A code block's Copy button: its text exactly as it is, newlines and all, within a size.
  const block = '  indented\nrm -rf /tmp/x <b>\n';
  await projectTab.receive({ wr: 'copy-code', text: block });
  assert.equal(vscode.shown.filter(s => s.kind === 'clipboard').at(-1).text, block);
  await projectTab.receive({ wr: 'copy-code', text: 'x'.repeat(200001) });
  assert.equal(vscode.shown.filter(s => s.kind === 'clipboard').at(-1).text, block, 'not past the size');

  // This folder's project, in one step; outside every project, the overview.
  const project = (await service.repos()).repos.find(r => r.slug === 'demo').path;
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: path.join(project, 'planning'), scheme: 'file' }, name: 'planning' }];
  await vscode.commands.executeCommand('waterrise.openHere');
  // The window's folder goes with it: in a linked worktree, the page starts on its plans.
  assert.equal(frameOf(lastPanel()), `${base}/r/demo/?at=${encodeURIComponent(path.join(project, 'planning'))}`);
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: '/nowhere/at/all', scheme: 'file' }, name: 'x' }];
  await vscode.commands.executeCommand('waterrise.openHere');
  assert.equal(frameOf(lastPanel()), `${base}/`);

  // Only this folder's projects: none here, so none in the view.
  await vscode.commands.executeCommand('waterrise.onlyHere');
  assert.deepEqual(await projects.getChildren(), []);
  assert.match(view.message, /No project of this folder/);
  await vscode.commands.executeCommand('waterrise.showAll');
  assert.ok((await projects.getChildren()).length);
  vscode.workspace.workspaceFolders = [];

  // Any plan from the quick pick.
  vscode.answers.push({ kind: 'quickPick', value: (info) => info.items.find(i => i.node.id === 'p-4k7x2m') });
  await vscode.commands.executeCommand('waterrise.openPlan');
  assert.equal(frameOf(lastPanel()), `${base}/r/demo/i/p-4k7x2m`);

  // The plan's file, in the editor: what a page cannot do.
  await vscode.commands.executeCommand('waterrise.openFile', item);
  const opened = vscode.shown.filter(s => s.kind === 'document').at(-1);
  assert.equal(opened.file, path.join(project, 'planning', 'todo', 'a.toml'));

  // The Service view: a flat list of the service's things, each a click.
  const admin = vscode.views['waterrise.service'].treeDataProvider;
  const rows = await admin.getChildren();
  assert.deepEqual(rows.map(r => r.id), ['state', 'update', 'restart', 'log', 'browser']);
  assert.match(admin.getTreeItem(rows[0]).description, new RegExp(`running on 127\\.0\\.0\\.1:${PORT}`));
  for (const r of rows) assert.deepEqual(await admin.getChildren(r), [], 'flat: no row has rows under it');
  const state = admin.getTreeItem(rows[0]).command;
  await vscode.commands.executeCommand(state.command, ...state.arguments);
  assert.equal(frameOf(lastPanel()), `${base}/`);
  const browser = admin.getTreeItem(rows.at(-1)).command;
  await vscode.commands.executeCommand(browser.command, ...browser.arguments);
  assert.equal(vscode.shown.filter(s => s.kind === 'external').at(-1).url, `${base}/`);

  // The Comments view: the user's threads, by item, with the messages under each.
  const comments = vscode.views['waterrise.comments'].treeDataProvider;
  const store = () => comments.store;
  const made = await service.json('POST', '/api/r/demo/comment/p-4k7x2m', { on: '', text: 'Split s1-1 in two.' });
  await store().reload();
  const [group] = await comments.getChildren();
  assert.equal(group.id, 'p-4k7x2m');
  let [th] = await comments.getChildren(group);
  assert.equal(th.cid, made.id);
  assert.match(comments.getTreeItem(th).description, /waiting for the agent/);
  assert.equal(comments.getTreeItem(th).contextValue, 'thread-open');
  // The agent answers (as `waterrise reply` would write it); the thread waits on the user.
  const answers = path.join(project, 'planning', 'answers', 'p-4k7x2m.json');
  const fs = require('fs');
  const data = JSON.parse(fs.readFileSync(answers, 'utf8'));
  (data.comments.find(c => c.id === made.id).replies ||= []).push({ by: 'agent', text: 'Will do.', at: '2026-11-29T10:00:00Z' });
  fs.writeFileSync(answers, JSON.stringify(data));
  await store().reload();
  [th] = await comments.getChildren((await comments.getChildren())[0]);
  assert.match(comments.getTreeItem(th).description, /answered/);
  assert.equal(vscode.views['waterrise.comments'].badge.value, 1);
  assert.deepEqual((await comments.getChildren(th)).map(n => comments.getTreeItem(n).label), ['you: Split s1-1 in two.', 'agent: Will do.']);
  // A reply from the view: the thread is the agent's again.
  vscode.answers.push({ kind: 'inputBox', value: 'And s1-2 as well.' });
  await vscode.commands.executeCommand('waterrise.replyComment', th);
  [th] = await comments.getChildren((await comments.getChildren())[0]);
  assert.equal(th.t.count, 3);
  assert.match(comments.getTreeItem(th).description, /waiting for the agent/);
  // Resolved: gone from the view, back with "show resolved", and reopened from there.
  await vscode.commands.executeCommand('waterrise.resolveComment', th);
  assert.deepEqual(await comments.getChildren(), []);
  await vscode.commands.executeCommand('waterrise.showResolved');
  [th] = await comments.getChildren((await comments.getChildren())[0]);
  assert.equal(comments.getTreeItem(th).contextValue, 'thread-resolved');
  await vscode.commands.executeCommand('waterrise.reopenComment', th);
  [th] = await comments.getChildren((await comments.getChildren())[0]);
  assert.equal(comments.getTreeItem(th).contextValue, 'thread-open');
  await vscode.commands.executeCommand('waterrise.hideResolved');
  // Only this folder's threads, a filter of the view's own, as in Projects.
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: '/nowhere/at/all', scheme: 'file' }, name: 'x' }];
  await vscode.commands.executeCommand('waterrise.commentsOnlyHere');
  assert.deepEqual(await comments.getChildren(), []);
  assert.match(vscode.views['waterrise.comments'].message, /No project of this folder/);
  assert.ok((await projects.getChildren()).length, 'the Projects filter is its own');
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: project, scheme: 'file' }, name: 'demo' }];
  await vscode.commands.executeCommand('waterrise.refresh');
  assert.equal((await comments.getChildren()).length, 1);
  await vscode.commands.executeCommand('waterrise.commentsShowAll');
  vscode.workspace.workspaceFolders = [];
  // Open in its page, at the thread.
  await vscode.commands.executeCommand('waterrise.openComment', th);
  assert.equal(frameOf(lastPanel()), `${base}/r/demo/i/p-4k7x2m#comment-${made.id}`);

  // "Open in waterrise" on an HTML file: `waterrise open` (this checkout's)
  // finds or makes its linked report, and its page opens in a tab.
  const fakeCli = cliOfThisCheckout();
  vscode.settings.command = fakeCli;
  const page = path.join(project, 'bench', 'out.html');
  fs.mkdirSync(path.dirname(page), { recursive: true });
  fs.writeFileSync(page, '<!doctype html><html><head><title>Bench</title></head><body><h2>x</h2></body></html>\n');
  await vscode.commands.executeCommand('waterrise.openHtml', vscode.Uri.file(page));
  const report = frameOf(lastPanel());
  assert.match(report, new RegExp(`^${base}/r/demo/i/[a-z]-[0-9a-z]+$`), JSON.stringify(vscode.shown.filter(s => s.kind === 'error').at(-1)));
  assert.match(lastPanel().panel.title, /^waterrise - demo · Bench$/);
  const sidecars = fs.readdirSync(path.join(project, 'planning', 'reports'));
  assert.equal(sidecars.length, 1);
  // Twice: the same report, in the tab that shows it already.
  const panelsBefore = tabs();
  vscode.window.activeTextEditor = { document: { uri: vscode.Uri.file(page) } };
  await vscode.commands.executeCommand('waterrise.openHtml');
  vscode.window.activeTextEditor = undefined;
  assert.equal(frameOf(lastPanel()), report);
  assert.equal(tabs(), panelsBefore, 'not another tab');
  assert.deepEqual(fs.readdirSync(path.join(project, 'planning', 'reports')), sidecars);
  // An HTML file in no project: the command's own message, in an error.
  const outside = path.join(fs.mkdtempSync(path.join(require('os').tmpdir(), 'wr-html-')), 'lost.html');
  fs.writeFileSync(outside, '<p>x</p>\n');
  await vscode.commands.executeCommand('waterrise.openHtml', vscode.Uri.file(outside));
  assert.match(vscode.shown.filter(s => s.kind === 'error').at(-1).msg, /^waterrise: .*lost\.html is in no project/);
  assert.equal(tabs(), panelsBefore);
  // Not an HTML file: nothing runs.
  await vscode.commands.executeCommand('waterrise.openHtml', vscode.Uri.file(path.join(project, 'planning', 'todo', 'a.toml')));
  assert.match(vscode.shown.filter(s => s.kind === 'error').at(-1).msg, /takes an \.html file/);
  delete vscode.settings.command;

  // A linked report's page asks for its HTML file: in an editor, if it is one that exists.
  await lastPanel().panel.receive({ wr: 'open-file', path: page });
  assert.equal(vscode.shown.filter(s => s.kind === 'document').at(-1).file, page);
  const docs = () => vscode.shown.filter(s => s.kind === 'document').length;
  const nDocs = docs();
  for (const p of [path.join(project, 'bench', 'none.html'), path.join(project, 'planning', 'todo', 'a.toml'), 'bench/out.html', 42]) {
    await lastPanel().panel.receive({ wr: 'open-file', path: p });
  }
  assert.equal(docs(), nDocs, 'nothing but an existing .html file by its absolute path');

  // The update check reads the service's answer, and says what it found.
  vscode.answers.push({ kind: 'info', value: undefined });
  await vscode.commands.executeCommand('waterrise.update');
  const said = vscode.shown.filter(s => s.kind === 'info' || s.kind === 'error').at(-1);
  assert.ok(said, 'the update check said something');
});
