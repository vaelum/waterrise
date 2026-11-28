// waterrise in VS Code: what waits on you, and the projects' plans, answered
// through the local waterrise service (its JSON API and event stream, the same
// the pages use). Update and restart go through the service's control API.
'use strict';

const vscode = require('vscode');
const { Service } = require('./lib/service');
const { Store } = require('./lib/store');
const { Tree } = require('./lib/trees');
const { Actions } = require('./lib/actions');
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
  const actions = new Actions(service, store);
  const control = new Control(service, store, out, pkg.waterriseVersion || null);

  const waiting = new Tree(store, 'waiting');
  const projects = new Tree(store, 'projects');
  const waitingView = vscode.window.createTreeView('waterrise.waiting', { treeDataProvider: waiting, showCollapseAll: true });
  const projectsView = vscode.window.createTreeView('waterrise.projects', { treeDataProvider: projects, showCollapseAll: true });

  const bar = vscode.window.createStatusBarItem('waterrise.status', vscode.StatusBarAlignment.Left, 50);
  bar.name = 'waterrise';
  bar.command = 'waterrise.menu';

  // The Waiting view's filter, kept per workspace.
  store.onlyHere = !!(context.workspaceState && context.workspaceState.get('waterrise.onlyHere', false));

  let offered = false;
  function draw() {
    vscode.commands.executeCommand('setContext', 'waterrise.state', store.up ? 'up' : 'down');
    vscode.commands.executeCommand('setContext', 'waterrise.onlyHere', store.onlyHere);
    const all = store.up ? m.waitingCount(store.repos) : 0;
    const n = store.up && store.onlyHere ? m.waitingCount(m.hereOnly(store.repos, store.workspacePaths())) : all;
    const elsewhere = all - n;
    waitingView.badge = n ? { value: n, tooltip: `${n} waiting on you` + (store.onlyHere ? ' here' : '') } : undefined;
    waitingView.description = store.onlyHere ? 'this folder' : undefined;
    waitingView.message = store.up && store.onlyHere && !n
      ? `Nothing waits on you in this folder${elsewhere ? ` (${elsewhere} elsewhere)` : ''}.` : undefined;
    if (store.up) {
      bar.text = n ? `$(checklist) ${n}` : '$(checklist)';
      bar.tooltip = `waterrise ${m.bareVersion(store.version)} on ${service.base()}\n` +
        (n ? `${n} waiting on you` : 'Nothing waits on you') +
        (store.onlyHere ? ` in this folder${elsewhere ? `, ${elsewhere} elsewhere` : ''}` : '') + '\nClick: the service';
      bar.backgroundColor = undefined;
    } else {
      bar.text = '$(warning) waterrise';
      bar.tooltip = `The waterrise service does not answer${store.error ? ': ' + store.error : ''}\nClick: start it`;
      bar.backgroundColor = new vscode.ThemeColor('statusBarItem.warningBackground');
    }
    bar.show();
    waiting.refresh();
    projects.refresh();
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
  cmd('waterrise.waitingHere', () => onlyHere(true));
  cmd('waterrise.waitingAll', () => onlyHere(false));
  cmd('waterrise.refresh', () => { store.items.clear(); return store.reload(); });
  cmd('waterrise.update', () => control.update());
  cmd('waterrise.restart', () => control.restart());
  cmd('waterrise.start', () => control.start());
  cmd('waterrise.showLog', () => control.showLog());
  cmd('waterrise.addWorkspace', () => control.addWorkspace());
  cmd('waterrise.openIndex', () => panel.open(service, '/', 'waterrise'));
  cmd('waterrise.act', node => actions.act(node));
  cmd('waterrise.open', node => actions.open(node));
  cmd('waterrise.openInBrowser', node => actions.openInBrowser(node));
  cmd('waterrise.openFile', node => actions.openFile(node));
  cmd('waterrise.approve', node => actions.approve(node));
  cmd('waterrise.disapprove', node => actions.disapprove(node));
  cmd('waterrise.tick', node => actions.tick(node, 'done'));
  cmd('waterrise.untick', node => actions.tick(node, 'open'));
  cmd('waterrise.comment', node => actions.comment(node));
  cmd('waterrise.pause', node => actions.pause(node, true));
  cmd('waterrise.resume', node => actions.pause(node, false));
  cmd('waterrise.menu', async () => {
    const up = store.up;
    const items = up ? [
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
    if (pick.id === 'index') return panel.open(service, '/', 'waterrise');
    if (pick.id === 'browser') return vscode.env.openExternal(await vscode.env.asExternalUri(vscode.Uri.parse(service.base() + '/')));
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
    if (e.affectsConfiguration('waterrise.showDone')) projects.refresh();
  }));
  context.subscriptions.push(vscode.workspace.onDidChangeWorkspaceFolders(() => draw()));
  context.subscriptions.push(waitingView, projectsView, bar, out, { dispose: () => store.dispose() });

  draw();
  store.start();
}

function deactivate() {}

module.exports = { activate, deactivate };
