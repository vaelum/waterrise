// The service itself: update, restart, start, its log, and adding a workspace.
// Update and restart go through the service's control API (with the token);
// only what a service that is down cannot do runs the waterrise command.
'use strict';

const cp = require('child_process');
const fs = require('fs');
const path = require('path');
const vscode = require('vscode');
const m = require('./model');

class Control {
  /**
   * @param {import('./service').Service} service  @param {import('./store').Store} store
   * @param {vscode.OutputChannel} out  @param {string} ownVersion  the waterrise version this extension came with
   */
  constructor(service, store, out, ownVersion) {
    this.service = service;
    this.store = store;
    this.out = out;
    this.ownVersion = ownVersion;
  }

  // ---- update ----------------------------------------------------------- //

  async update() {
    let st;
    try {
      st = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: 'waterrise: looking for an update…' },
        () => this.service.updateStatus(true));
    } catch (e) { return this.failed(e); }
    if (st.problem) {
      vscode.window.showErrorMessage(`waterrise: ${st.problem}. By hand: ${st.hint}`);
      return;
    }
    if (st.running) {
      vscode.window.showInformationMessage('waterrise: an update is running already.');
      return;
    }
    const lines = [`Installed: waterrise ${st.installed}, from ${st.source} (${st.branch} at ${st.head}).`];
    if (st.fetch_error) lines.push(`Could not ask ${st.upstream}: ${st.fetch_error}`);
    if (!st.upstream) lines.push('Its branch has no upstream: an update installs the checkout as it is.');
    else if (st.behind) lines.push(`${st.upstream} is ${st.behind} commit${st.behind === 1 ? '' : 's'} ahead` +
      (st.upstream_version ? `, at ${st.upstream_version}.` : '.'));
    else lines.push(`Up to date with ${st.upstream}.`);
    if (st.ahead) lines.push(`The checkout has ${st.ahead} commit${st.ahead === 1 ? '' : 's'} of its own.`);
    if (st.dirty) lines.push('It has uncommitted changes: they are installed too.');
    const go = st.behind ? 'Update and restart' : 'Reinstall and restart';
    const pick = await vscode.window.showInformationMessage(
      st.behind ? `waterrise: an update is there (${st.upstream_version || st.upstream_head}).` : `waterrise ${st.installed} is up to date.`,
      { modal: true, detail: lines.join('\n') }, go);
    if (pick !== go) return;
    return this.runUpdate();
  }

  async runUpdate() {
    const before = this.store.instance;
    let started;
    try { started = await this.service.update(); } catch (e) { return this.failed(e); }
    const record = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: 'waterrise: updating' },
      async (progress) => {
        const end = Date.now() + 15 * 60 * 1000;
        let seen = '';
        while (Date.now() < end) {
          await sleep(1000);
          let st;
          try { st = await this.service.updateStatus(false); } catch (e) { progress.report({ message: 'restarting…' }); continue; }
          const last = st.last || {};
          if (last.started !== started.started) continue;
          const step = (last.steps || []).slice(-1)[0];
          const now = last.state === 'done' ? 'restarting…' : step ? `${step.name}…` : 'starting…';
          if (now !== seen) { progress.report({ message: now }); seen = now; }
          if (last.state === 'failed' || last.state === 'interrupted') return last;
          if (last.state === 'done') {
            try {
              const h = await this.service.waitFor(before, { timeout: 60000 });
              return { ...last, health: h };
            } catch (e) { return { ...last, state: 'failed', why: e.message }; }
          }
        }
        return { state: 'failed', why: 'the update took more than 15 minutes' };
      });
    this.log(record);
    await this.store.reload();
    if (record.state !== 'done') {
      const pick = await vscode.window.showErrorMessage(`waterrise: the update ${record.state}: ${record.why || ''}`, 'Show what it did');
      if (pick) this.out.show(true);
      return;
    }
    const to = m.bareVersion((record.health && record.health.version) || record.to);
    const pick = await vscode.window.showInformationMessage(
      `waterrise ${record.from === to ? 'reinstalled' : `updated: ${record.from} → ${to}`}, and the service restarted. ` +
      'Reload the window to load the extension that came with it.', 'Reload Window', 'Show what it did');
    if (pick === 'Reload Window') vscode.commands.executeCommand('workbench.action.reloadWindow');
    else if (pick) this.out.show(true);
  }

  log(record) {
    this.out.appendLine(`---- update ${record.started || ''}: ${record.state}${record.why ? ' — ' + record.why : ''}`);
    for (const s of record.steps || []) {
      this.out.appendLine(`$ ${(s.command || []).join(' ')}   (exit ${s.exit}, ${s.seconds} s)`);
      if (s.output) this.out.appendLine(s.output.trimEnd());
    }
  }

  // ---- restart and start ------------------------------------------------ //

  async restart() {
    if (!this.store.up) return this.start();
    const before = this.store.instance;
    try {
      await this.service.restart();
      const h = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: 'waterrise: restarting the service…' },
        () => this.service.waitFor(before, { timeout: 30000 }));
      await this.store.reload();
      vscode.window.setStatusBarMessage(`$(check) waterrise ${m.bareVersion(h.version)} restarted`, 5000);
    } catch (e) { return this.failed(e); }
  }

  async start() {
    const r = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: 'waterrise: starting the service…' },
      () => this.cli(['service', 'start']));
    if (r.code !== 0) return this.cliFailed('service start', r);
    this.store.reconnect();
  }

  async showLog() {
    const r = await this.cli(['service', 'logs', '--lines', '400']);
    this.out.appendLine(`---- waterrise service logs (${new Date().toLocaleTimeString()})`);
    this.out.appendLine((r.stdout + r.stderr).trimEnd() || '(empty)');
    this.out.show(true);
  }

  // ---- adding a workspace ----------------------------------------------- //

  /** Workspace folders with a planning/ folder that the service does not know. */
  unregistered() {
    const known = new Set(this.store.repos.map(r => norm(r.path)));
    return (vscode.workspace.workspaceFolders || []).filter(f =>
      f.uri.scheme === 'file' && fs.existsSync(path.join(f.uri.fsPath, 'planning', 'planning.toml')) && !known.has(norm(f.uri.fsPath)));
  }

  async addWorkspace(folders) {
    const list = folders || this.unregistered();
    if (!list.length) {
      vscode.window.showInformationMessage('waterrise: every workspace folder with a planning/ folder is added already.');
      return;
    }
    for (const f of list) {
      // `waterrise serve` registers a project the way the CLI does: its home,
      // a worktree's main checkout, a central project's planning.
      const r = await this.cli(['serve'], f.uri.fsPath);
      if (r.code !== 0) return this.cliFailed(`serve in ${f.name}`, r);
      this.out.appendLine(r.stdout.trimEnd());
    }
    await this.store.reload();
  }

  async offerWorkspace(memento) {
    const list = this.unregistered().filter(f => !memento.get(`declined:${f.uri.fsPath}`));
    if (!list.length) return;
    const names = list.map(f => f.name).join(', ');
    const pick = await vscode.window.showInformationMessage(`waterrise: ${names} plans in planning/. Add it to waterrise?`, 'Add', 'Not now', 'Never');
    if (pick === 'Add') return this.addWorkspace(list);
    if (pick === 'Never') for (const f of list) memento.update(`declined:${f.uri.fsPath}`, true);
  }

  // ---- the version this extension came with -------------------------------- //

  /** Say once when the service runs another waterrise than this extension came with. */
  async compare(memento) {
    const service = m.bareVersion(this.store.version);
    if (!service || !this.ownVersion || service === this.ownVersion) return;
    const key = `told:${service}:${this.ownVersion}`;
    if (memento.get(key)) return;
    memento.update(key, true);
    const pick = await vscode.window.showInformationMessage(
      `waterrise: the service runs ${service}, and this extension came with ${this.ownVersion}. ` +
      '`waterrise install` refreshes the extension; a reload loads it.', 'Reload Window');
    if (pick) vscode.commands.executeCommand('workbench.action.reloadWindow');
  }

  // ---- the command line ---------------------------------------------------- //

  cli(args, cwd) {
    const cmd = vscode.workspace.getConfiguration('waterrise').get('command', 'waterrise') || 'waterrise';
    this.out.appendLine(`$ ${cmd} ${args.join(' ')}${cwd ? `   (in ${cwd})` : ''}`);
    return new Promise((resolve) => {
      cp.execFile(cmd, args, { cwd: cwd || undefined, timeout: 120000, shell: process.platform === 'win32',
                               env: { ...process.env, NO_COLOR: '1' } },
        (err, stdout, stderr) => resolve({ code: err ? (typeof err.code === 'number' ? err.code : 127) : 0,
                                           stdout: String(stdout || ''), stderr: String(stderr || ''), error: err }));
    });
  }

  async cliFailed(what, r) {
    this.out.appendLine((r.stdout + r.stderr).trimEnd());
    const missing = r.error && r.error.code === 'ENOENT';
    const msg = missing
      ? 'waterrise: the `waterrise` command is not on PATH. Install waterrise (python3 -m waterrise install in its checkout), or set waterrise.command.'
      : `waterrise: \`${what}\` failed (exit ${r.code}).`;
    const pick = await vscode.window.showErrorMessage(msg, 'Show output');
    if (pick) this.out.show(true);
  }

  async failed(e) {
    const down = e.status === 0;
    const pick = await vscode.window.showErrorMessage(`waterrise: ${e.message}`, ...(down ? ['Start the service'] : []));
    if (pick) return this.start();
  }
}

function norm(p) { return String(p || '').replace(/[\\/]+$/, '').toLowerCase(); }
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

module.exports = { Control };
