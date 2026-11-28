// Answering from VS Code: the same writes the page makes (PUT decision, step,
// approval, pause; POST comment), each on a node from a view.
'use strict';

const fs = require('fs');
const path = require('path');
const vscode = require('vscode');
const m = require('./model');
const panel = require('./panel');

class Actions {
  /** @param {import('./service').Service} service  @param {import('./store').Store} store */
  constructor(service, store) {
    this.service = service;
    this.store = store;
  }

  /** What a click on a waiting entry (or an open decision) does: the answer it asks for. */
  async act(node) {
    if (!node) return;
    const e = node.entry || {};
    if (e.what === 'decision') return this.decide(node);
    if (e.what === 'approval' || e.what === 'plan-approval') return this.approval(node);
    if (e.what === 'step') return this.userStep(node);
    return this.open(node);   // disapproved, or anything newer than this extension
  }

  async view(node) { return this.store.item(node.slug, node.id); }

  async write(node, fn, done) {
    try {
      await fn();
      if (done) vscode.window.setStatusBarMessage(`$(check) ${done}`, 4000);
    } catch (e) {
      const again = e.status === 409 ? 'Open it' : null;
      const pick = await vscode.window.showErrorMessage(`waterrise: ${e.message}`, ...(again ? [again] : []));
      if (pick === again) this.open(node);
    } finally {
      await this.store.changed(node.slug, node.id);
    }
  }

  // ---- decisions ------------------------------------------------------------ //

  async decide(node) {
    const view = await this.view(node);
    const dec = m.findDecision(view, node.local || node.entry.local);
    if (!dec) return this.open(node);
    if (!m.decisionOpen(dec)) {
      vscode.window.showInformationMessage(`"${dec.question}" is resolved; comment on it to reopen it.`);
      return;
    }
    const local = view.kind === 'decision' ? view.id : dec.id;
    const answer = ((view.answers || {}).decisions || {})[local] || {};
    const own = dec.own_answer !== false;
    const picks = m.decisionPicks(dec, answer);
    const OWN = { id: '__own', label: '$(edit) My own answer…', description: (answer.text || '').trim() ? 'yours: ' + answer.text.trim().slice(0, 60) : '', alwaysShow: true };
    const MORE = { id: '__open', label: '$(go-to-file) Read the plan first', alwaysShow: true };
    const qp = vscode.window.createQuickPick();
    qp.title = dec.question;
    qp.placeholder = dec.context ? oneLine(dec.context) : 'Pick an answer';
    qp.canSelectMany = !!dec.multiple;
    qp.matchOnDetail = true;
    qp.items = [...picks, ...(own ? [OWN] : []), MORE];
    if (dec.multiple) qp.selectedItems = qp.items.filter(i => i.picked);
    const chosen = await new Promise((resolve) => {
      qp.onDidAccept(() => { resolve(dec.multiple ? [...qp.selectedItems] : [...qp.activeItems]); qp.hide(); });
      qp.onDidHide(() => resolve(null));
      qp.show();
    });
    qp.dispose();
    if (!chosen || !chosen.length) return;
    if (chosen.some(c => c.id === '__open')) return this.open({ ...node, local });
    let text = answer.text || '';
    if (chosen.some(c => c.id === '__own')) {
      const typed = await vscode.window.showInputBox({ title: dec.question, prompt: 'Your own answer: the agent reads it as written',
                                                       value: text, ignoreFocusOut: true });
      if (typed === undefined) return;
      text = typed;
    }
    const selected = chosen.map(c => c.id).filter(id => !id.startsWith('__'));
    if (!selected.length && !text.trim()) return;
    await this.write(node, () => this.service.put(node.slug, 'decision', node.id, local, { selected, text }), 'answer saved');
  }

  // ---- approvals ------------------------------------------------------------ //

  async approval(node) {
    const view = await this.view(node);
    const local = node.entry && node.entry.what === 'plan-approval' ? '' : (node.local || '');
    const a = m.approvalOf(view, local);
    if (a.status === 'stale') return this.open(node, true);   // what changed is read on the page
    const step = local ? m.findStep(view, local) : null;
    const what = step ? `${step.id}: ${step.title}` : `the plan "${view.data.title}"`;
    const pick = await vscode.window.showQuickPick([
      { id: 'approve', label: '$(check) Approve' },
      { id: 'note', label: '$(comment) Approve, with a note…' },
      { id: 'disapprove', label: '$(close) Disapprove…' },
      { id: 'open', label: '$(go-to-file) Read it first' },
    ], { title: `Approve ${what}?`, placeHolder: step && step.details ? oneLine(step.details) : (view.data.summary || '') });
    if (!pick) return;
    if (pick.id === 'open') return this.open(node);
    if (pick.id === 'disapprove') return this.disapprove(node);
    const note = pick.id === 'note' ? await vscode.window.showInputBox({ title: `Approve ${what}`, prompt: 'A note for the agent' }) : '';
    if (note === undefined) return;
    return this.answerApproval(node, view, local, 'approved', note);
  }

  async approve(node) {
    const view = await this.view(node);
    const local = node.entry && node.entry.what === 'plan-approval' ? '' : (node.local || '');
    return this.answerApproval(node, view, local, 'approved', '');
  }

  async disapprove(node) {
    const view = await this.view(node);
    const local = node.entry && node.entry.what === 'plan-approval' ? '' : (node.local || '');
    const note = await vscode.window.showInputBox({ title: `Disapprove ${local || 'the plan'}`, prompt: 'Why? The agent reads this and rewrites or drops it',
                                                    ignoreFocusOut: true });
    if (note === undefined) return;
    return this.answerApproval(node, view, local, 'disapproved', note);
  }

  answerApproval(node, view, local, verdict, note) {
    const a = m.approvalOf(view, local);
    // The hash of the text that was shown: the service refuses the answer
    // (409) if the agent changed it meanwhile.
    const body = { verdict, note: note || '', sha256: a.current || undefined };
    return this.write(node, () => this.service.put(node.slug, 'approval', node.id, local || null, body), verdict);
  }

  // ---- the user's own steps ----------------------------------------------- //

  async userStep(node) {
    const view = await this.view(node);
    const step = m.findStep(view, node.local);
    if (!step) return this.open(node);
    const detail = [step.details, step.done_when ? `Done when: ${step.done_when}` : ''].filter(Boolean).join('\n\n');
    const pick = await vscode.window.showInformationMessage(`${step.id}: ${step.title}`, { modal: true, detail }, 'Mark done', 'Open the plan');
    if (pick === 'Mark done') return this.tick(node, 'done');
    if (pick === 'Open the plan') return this.open(node);
  }

  tick(node, state = 'done') {
    return this.write(node, () => this.service.put(node.slug, 'step', node.id, node.local, { state }),
      state === 'done' ? `${node.local} done` : `${node.local} open again`);
  }

  // ---- talking ------------------------------------------------------------- //

  async comment(node) {
    const on = node.type === 'waitItem' || node.type === 'item' ? '' : (node.local || '');
    const text = await vscode.window.showInputBox({ title: `Comment on ${on || node.id}`, prompt: 'The agent reads it and answers in the plan',
                                                    ignoreFocusOut: true });
    if (!text || !text.trim()) return;
    return this.write(node, () => this.service.comment(node.slug, node.id, on, text.trim()), 'comment sent');
  }

  pause(node, paused) {
    return this.write(node, () => this.service.put(node.slug, 'pause', node.id, null, { paused }),
      paused ? 'paused: the agent stops after its step' : 'continued');
  }

  // ---- opening ------------------------------------------------------------ //

  pagePath(node) { return `/r/${encodeURIComponent(node.slug)}/i/${encodeURIComponent(node.id)}`; }

  async open(node, review) {
    const where = vscode.workspace.getConfiguration('waterrise').get('openItemsIn', 'editor');
    const anchor = review ? undefined : (node.local || (node.entry && node.entry.what === 'plan-approval' ? 'plan-approval' : undefined));
    if (where === 'browser') return this.openInBrowser(node, anchor);
    const title = node.title || node.itemTitle || (node.it && node.it.title) || node.id;
    return panel.open(this.service, this.pagePath(node), title, anchor);
  }

  async openInBrowser(node, anchor) {
    const a = anchor === undefined ? node.local : anchor;
    const uri = vscode.Uri.parse(`${this.service.base()}${this.pagePath(node)}${a ? '#' + encodeURIComponent(a) : ''}`);
    return vscode.env.openExternal(await vscode.env.asExternalUri(uri));
  }

  async openFile(node) {
    const view = await this.view(node);
    const repo = this.store.repo(node.slug);
    const places = [];
    if (view.home && view.home.path) places.push(path.join(view.home.path, path.relative(repo.path, repo.planning), view.file));
    places.push(path.join(repo.planning, view.file));
    const file = places.find(p => fs.existsSync(p));
    if (!file) return vscode.window.showErrorMessage(`waterrise: ${view.file} is not where it should be (${places.join(', ')})`);
    const doc = await vscode.workspace.openTextDocument(file);
    const ed = await vscode.window.showTextDocument(doc);
    if (node.local) {
      // To the line that names the step, decision or phase.
      const re = new RegExp(`^\\s*id\\s*=\\s*"${node.local.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}"`, 'm');
      const at = doc.getText().search(re);
      if (at >= 0) {
        const pos = doc.positionAt(at);
        ed.selection = new vscode.Selection(pos, pos);
        ed.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter);
      }
    }
  }
}

function oneLine(s) { return String(s || '').replace(/\s+/g, ' ').trim().slice(0, 200); }

module.exports = { Actions };
