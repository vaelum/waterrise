// waterrise in VS Code: quick ways into waterrise's own pages (this folder's
// project, any plan, the overview) in an editor tab; in the Comments view, the
// user's comment threads, answered and resolved from there; and, in the Service view,
// what the pages cannot do: update waterrise, start and restart the service,
// show its log, add a workspace. Plans are read and answered in the pages.
'use strict';

const fs = require('fs');
const path = require('path');
const vscode = require('vscode');
const { Service } = require('./lib/service');
const { Store } = require('./lib/store');
const { Tree, ServiceTree, CommentsTree } = require('./lib/trees');
const { Opener } = require('./lib/open');
const { Control } = require('./lib/control');
const panel = require('./lib/panel');
const m = require('./lib/model');

function options() {
  const c = vscode.workspace.getConfiguration('waterrise');
  return { port: c.get('port') || 0, stateDir: c.get('stateDirectory') || '' };
}

function activate(context) {
  const pkg = context.extension.packageJSON || {};
  const service = new Service(options());
  const store = new Store(service);
  const out = vscode.window.createOutputChannel('waterrise');
  const control = new Control(service, store, out, pkg.waterriseVersion || null);
  const opener = new Opener(service, store, control);

  const projects = new Tree(store);
  const view = vscode.window.createTreeView('waterrise.projects', { treeDataProvider: projects, showCollapseAll: true });
  const admin = new ServiceTree(store, () => ({
    base: service.base(), ownVersion: pkg.waterriseVersion || null,
    unregistered: store.up ? control.unregistered().map(f => f.name) : [],
  }));
  const adminView = vscode.window.createTreeView('waterrise.service', { treeDataProvider: admin });
  const threads = new CommentsTree(store);
  const commentsView = vscode.window.createTreeView('waterrise.comments', { treeDataProvider: threads, showCollapseAll: true });
  // Its own filter, like Projects', kept per workspace.
  threads.onlyHere = !!(context.workspaceState && context.workspaceState.get('waterrise.commentsOnlyHere', false));

  const bar = vscode.window.createStatusBarItem('waterrise.status', vscode.StatusBarAlignment.Left, 50);
  bar.name = 'waterrise';

  // The view's filter, kept per workspace.
  store.onlyHere = !!(context.workspaceState && context.workspaceState.get('waterrise.onlyHere', false));

  let offered = false;
  function draw() {
    vscode.commands.executeCommand('setContext', 'waterrise.state', store.up ? 'up' : 'down');
    vscode.commands.executeCommand('setContext', 'waterrise.onlyHere', store.onlyHere);
    const folders = store.workspacePaths();
    const here = store.up ? m.hereOnly(store.repos, folders) : [];
    // The count is this window's projects' when it has any, else every project's.
    const counted = here.length ? here : store.up ? store.repos : [];
    const n = m.waitingCount(counted);
    const shown = store.onlyHere ? here : store.repos;
    const inView = store.up ? m.waitingCount(shown) : 0;
    view.badge = inView ? { value: inView, tooltip: `${inView} waiting on you` } : undefined;
    view.description = store.onlyHere ? 'this folder' : undefined;
    view.message = store.up && store.onlyHere && !here.length ? 'No project of this folder plans with waterrise.' : undefined;
    if (store.up) {
      bar.text = n ? `$(checklist) ${n}` : '$(checklist)';
      bar.tooltip = `waterrise ${m.bareVersion(store.version)} on ${service.base()}\n` +
        (n ? `${n} waiting on you` : 'Nothing waits on you') + (here.length ? ' in this folder' : '') +
        `\nClick: ${here.length === 1 ? `${here[0].name || here[0].slug}'s page` : here.length ? 'this folder\'s projects' : 'the overview'}`;
      bar.backgroundColor = undefined;
      bar.command = 'waterrise.openHere';
    } else {
      bar.text = '$(warning) waterrise';
      bar.tooltip = `The waterrise service does not answer${store.error ? ': ' + store.error : ''}\nClick: start it`;
      bar.backgroundColor = new vscode.ThemeColor('statusBarItem.warningBackground');
      bar.command = 'waterrise.start';
    }
    bar.show();
    const answered = store.up ? m.answeredCount(threads.repos()) : 0;
    commentsView.badge = answered ? { value: answered, tooltip: `${answered} answered by the agent` } : undefined;
    commentsView.description = [threads.onlyHere ? 'this folder' : '', threads.withResolved ? 'with resolved' : ''].filter(Boolean).join(' · ') || undefined;
    commentsView.message = store.up && threads.onlyHere && !here.length ? 'No project of this folder plans with waterrise.' : undefined;
    vscode.commands.executeCommand('setContext', 'waterrise.withResolved', threads.withResolved);
    vscode.commands.executeCommand('setContext', 'waterrise.commentsOnlyHere', threads.onlyHere);
    threads.refresh();
    projects.refresh();
    admin.refresh();
    if (store.up && !offered) {
      offered = true;
      control.offerWorkspace(context.globalState);
      control.compare(context.globalState);
    }
  }
  store.onDidChange(draw);

  const cmd = (id, fn) => context.subscriptions.push(vscode.commands.registerCommand(id, fn));
  const onlyHere = (on) => {
    store.onlyHere = on;
    if (context.workspaceState) context.workspaceState.update('waterrise.onlyHere', on);
    draw();
  };
  cmd('waterrise.onlyHere', () => onlyHere(true));
  cmd('waterrise.showAll', () => onlyHere(false));
  cmd('waterrise.refresh', () => store.reload());
  cmd('waterrise.openHere', () => opener.openHere());
  cmd('waterrise.openPlan', () => opener.openPlan());
  cmd('waterrise.openIndex', () => opener.openIndex());
  cmd('waterrise.open', node => opener.open(node));
  cmd('waterrise.openInBrowser', node => opener.openInBrowser(node));
  cmd('waterrise.openFile', node => opener.openFile(node));
  // "Open in waterrise" on an HTML file: its linked report's page, commentable.
  cmd('waterrise.openHtml', uri => opener.openHtml(uri));
  // "Start work plan" in a plan's page (amos, 2026-11-29): a new Claude Code
  // tab with the waterrise-work-plan skill's command typed in (its short name, not the
  // MCP prompt's /mcp__… one: amos, 2026-12-05); the user sends it. Claude
  // Code's own command takes the prompt as its second argument.
  // A link Ctrl+clicked, middle-clicked or "Open in new tab" in a page: that
  // page in a tab of its own (amos, 2026-12-05).
  panel.onMessage(msg => {
    if (!msg) return;
    if (msg.wr === 'start-plan') return startWorkPlan(msg.slug, msg.id);
    // "Fix" on a project's check findings (p-waaxaw s9-3): the same, with /waterrise-fix-check.
    if (msg.wr === 'fix-check') return startFixCheck(msg.slug);
    // "Work comments" in an app item's page (amos, p-waaxaw c3): /waterrise-work-comments.
    if (msg.wr === 'work-comments') return startWorkComments(msg.slug, msg.id);
    if (msg.wr === 'open') return opener.openPathInNewTab(msg.path, msg.anchor);
    // A linked report's page: its HTML file in an editor, and nothing but an existing .html file.
    if (msg.wr === 'open-file') return openLinkedFile(msg.path);
    // An id right-clicked in a page: the webview's frame has no clipboard of its own.
    if (msg.wr === 'copy' && typeof msg.text === 'string' && /^[\w./-]{1,100}$/.test(msg.text)) return vscode.env.clipboard.writeText(msg.text);
    // A code block's Copy button in a page: its text as it is, up to 200,000 characters.
    if (msg.wr === 'copy-code' && typeof msg.text === 'string' && msg.text.length <= 200000) return vscode.env.clipboard.writeText(msg.text);
  });
  function openLinkedFile(p) {
    if (typeof p !== 'string' || p.length >= 4096 || !path.isAbsolute(p) || !/\.html?$/i.test(p) || !fs.existsSync(p)) return;
    return vscode.window.showTextDocument(vscode.Uri.file(p));
  }
  // Its tabs come back after a restart or Reload Window.
  context.subscriptions.push(vscode.window.registerWebviewPanelSerializer(panel.TYPE, panel.restorer(service)));
  async function startWorkPlan(slug, id) {
    if (typeof id !== 'string' || !/^p-[0-9a-z]{6}$/.test(id)) return;
    const repo = store.repo(slug);
    const it = repo && (repo.items || []).find(i => i.id === id);
    if (!it || it.kind !== 'plan') return vscode.window.showErrorMessage(`waterrise: no plan ${id} in ${slug}`);
    return openClaude(`/waterrise-work-plan ${id}`);  // the skill's short name for the MCP prompt
  }
  async function startWorkComments(slug, id) {
    if (typeof id !== 'string' || !/^a-[0-9a-z]{6}$/.test(id)) return;
    const repo = store.repo(slug);
    const it = repo && (repo.items || []).find(i => i.id === id);
    if (!it || it.kind !== 'app') return vscode.window.showErrorMessage(`waterrise: no app ${id} in ${slug}`);
    return openClaude(`/waterrise-work-comments ${id}`);
  }
  async function startFixCheck(slug) {
    if (typeof slug !== 'string' || !/^[\w.-]{1,100}$/.test(slug)) return;
    if (!store.repo(slug)) return vscode.window.showErrorMessage(`waterrise: no project ${slug}`);
    return openClaude(`/waterrise-fix-check ${slug}`);
  }
  async function openClaude(prompt) {
    const have = await vscode.commands.getCommands(true);
    if (!have.includes(m.CLAUDE_OPEN)) {
      await vscode.env.clipboard.writeText(prompt);
      return vscode.window.showWarningMessage(`Claude Code is not installed in this window. Copied "${prompt}": paste it into Claude Code.`);
    }
    try { await vscode.commands.executeCommand(m.CLAUDE_OPEN, undefined, prompt); }
    catch (e) { vscode.window.showErrorMessage(`Could not open Claude Code: ${e.message}`); }
  }

  // Comment threads: the user's side of them (amos, 2026-11-29).
  const thread = async (node, what, fn) => {
    if (!node || !node.cid) return;
    try { await fn(); } catch (e) { vscode.window.showErrorMessage(`Could not ${what}: ${e.message}`); return; }
    await store.reload();
  };
  cmd('waterrise.replyComment', node => node && thread(node, 'reply', async () => {
    const text = await vscode.window.showInputBox({ title: `Reply to ${node.cid}: ${m.oneLine(node.t.text, 60)}`,
      prompt: node.t.resolved ? 'Replying opens the thread again' : 'The agent answers while it works the plan',
      placeHolder: 'Your reply', ignoreFocusOut: true });
    if (!text || !text.trim()) return;
    await service.replyThread(node.slug, node.id, node.cid, text);
  }));
  cmd('waterrise.resolveComment', node => thread(node, 'resolve it', () => service.resolveThread(node.slug, node.id, node.cid, true)));
  cmd('waterrise.reopenComment', node => thread(node, 'reopen it', () => service.resolveThread(node.slug, node.id, node.cid, false)));
  cmd('waterrise.openComment', node => opener.openComment(node));
  const commentsOnlyHere = (on) => {
    threads.onlyHere = on;
    if (context.workspaceState) context.workspaceState.update('waterrise.commentsOnlyHere', on);
    draw();
  };
  cmd('waterrise.commentsOnlyHere', () => commentsOnlyHere(true));
  cmd('waterrise.commentsShowAll', () => commentsOnlyHere(false));
  cmd('waterrise.showResolved', () => { threads.withResolved = true; draw(); });
  cmd('waterrise.hideResolved', () => { threads.withResolved = false; draw(); });
  cmd('waterrise.update', () => control.update());
  cmd('waterrise.restart', () => control.restart());
  cmd('waterrise.start', () => control.start());
  cmd('waterrise.showLog', () => control.showLog());
  cmd('waterrise.addWorkspace', () => control.addWorkspace());
  cmd('waterrise.menu', async () => {
    const up = store.up;
    const items = up ? [
      { id: 'here', label: '$(repo) Open this folder\'s project' },
      { id: 'plan', label: '$(search) Open a plan…' },
      { id: 'index', label: '$(home) Open the overview', description: service.base() },
      { id: 'browser', label: '$(link-external) Open the overview in the browser' },
      { id: 'update', label: '$(cloud-download) Update waterrise…', description: `${m.bareVersion(store.version)}` },
      { id: 'restart', label: '$(debug-restart) Restart the service' },
      { id: 'log', label: '$(output) Show the service\'s log' },
      { id: 'add', label: '$(add) Add this workspace\'s plans' },
    ] : [
      { id: 'start', label: '$(play) Start the service', description: store.error || '' },
      { id: 'log', label: '$(output) Show the service\'s log' },
    ];
    const pick = await vscode.window.showQuickPick(items, { title: up ? `waterrise ${m.bareVersion(store.version)}` : 'waterrise: not running' });
    if (!pick) return;
    if (pick.id === 'here') return opener.openHere();
    if (pick.id === 'plan') return opener.openPlan();
    if (pick.id === 'index') return opener.openIndex();
    if (pick.id === 'browser') return opener.openInBrowser();
    if (pick.id === 'update') return control.update();
    if (pick.id === 'restart') return control.restart();
    if (pick.id === 'start') return control.start();
    if (pick.id === 'log') return control.showLog();
    if (pick.id === 'add') return control.addWorkspace();
  });

  context.subscriptions.push(vscode.workspace.onDidChangeConfiguration((e) => {
    if (e.affectsConfiguration('waterrise.port') || e.affectsConfiguration('waterrise.stateDirectory')) {
      service.opts = options();
      store.reconnect();
    }
  }));
  context.subscriptions.push(vscode.workspace.onDidChangeWorkspaceFolders(() => draw()));
  context.subscriptions.push(view, adminView, commentsView, bar, out, { dispose: () => store.dispose() });

  draw();
  store.start();
}

function deactivate() {}

module.exports = { activate, deactivate };
