// The planning pages. One shell, three views, no inline script (the CSP forbids it).
// Everything the user says goes to the service one entry at a time; the item's
// file is never written from here.
(function () {
  'use strict';

  const HEADER = { 'X-Waterrise': '1' };
  const main = document.getElementById('main');
  const crumbs = document.getElementById('crumbs');
  const live = document.getElementById('live');
  const here = document.getElementById('here');
  const toastEl = document.getElementById('toast');
  const workBtn = document.getElementById('start-plan');
  const workState = document.getElementById('work-state');
  // In the VS Code extension's tab (vscode/lib/panel.js adds `?in=vscode`):
  // remembered for this frame, so a link followed inside the tab keeps it.
  const IN_VSCODE = (() => {
    const asked = new URLSearchParams(location.search).get('in') === 'vscode';
    try {
      if (asked) sessionStorage.setItem('wr-in', 'vscode');
      return sessionStorage.getItem('wr-in') === 'vscode';
    } catch (e) { return asked; }
  })();
  let timer = null;
  let stream = null;
  // The version this page's script was served as: /static/<version>/app.js.
  const VERSION = ((document.currentScript && document.currentScript.src) || '').split('/static/')[1]?.split('/')[0] || '';

  // ---- small helpers ------------------------------------------------------- //

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = v;
      // Through the CSSOM: the CSP (style-src 'self') blocks a style attribute.
      else if (k === 'style') el.style.cssText = String(v);
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  // Under every box that writes a comment, a reply or a chat message.
  const SEND_HINT = 'Ctrl+Enter sends · ``` fences make a copyable block';

  let markedReady = false;
  function md(text, cls) {
    const div = h('div', { class: 'prose' + (cls ? ' ' + cls : '') });
    if (window.marked && !markedReady) {
      // Raw HTML in a plan is shown as text, never rendered: this page records approvals.
      window.marked.use({ gfm: true, breaks: false,
        renderer: { html(t) { return esc(typeof t === 'string' ? t : (t.raw || t.text || '')); } } });
      markedReady = true;
    }
    if (!text) return div;
    div.innerHTML = window.marked ? window.marked.parse(String(text)) : esc(text);
    div.querySelectorAll('a[href]').forEach(a => {
      const href = a.getAttribute('href');
      if (/^\s*(javascript|data|vbscript):/i.test(href)) a.removeAttribute('href');
      else if (/^https?:/i.test(href)) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
    });
    div.querySelectorAll('pre').forEach(codeBlock);
    return div;
  }

  // A fenced code block gets a Copy button (amos, 2026-12-05): prompts,
  // commands and snippets go back and forth with an agent, and a selection by
  // hand loses indentation or picks up the text around it. Everywhere md()
  // renders: comments, replies, the chat and the item's own prose.
  function codeBlock(pre) {
    const code = pre.querySelector('code') || pre;
    const btn = h('button', { type: 'button', class: 'code-copy', title: 'Copy this block', 'aria-label': 'Copy this block' }, 'Copy');
    btn.addEventListener('click', (e) => {
      e.preventDefault(); e.stopPropagation();
      copyText(code.textContent, 'code').then((ok) => {
        btn.textContent = ok ? 'Copied' : 'Not copied';
        clearTimeout(btn.t); btn.t = setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
      });
    });
    const wrap = h('div', { class: 'code-block' });
    pre.replaceWith(wrap);
    wrap.append(pre, btn);
  }

  // The clipboard, from a click. VS Code's webview gives this frame none: there
  // the extension writes it ('copy' for an id, 'copy-code' for a code block).
  function copyText(text, what) {
    if (IN_VSCODE) {
      window.parent.postMessage(what === 'code' ? { wr: 'copy-code', text } : { wr: 'copy', text }, '*');
      return Promise.resolve(true);
    }
    if (!navigator.clipboard) return Promise.resolve(false);
    return navigator.clipboard.writeText(text).then(() => true, () => false);
  }

  // One line of Markdown (a title, a label): code and emphasis, no blocks.
  function mdi(text) {
    const span = h('span', { class: 'prose' });
    if (!text) return span;
    md('', null);  // configures marked once
    span.innerHTML = window.marked ? window.marked.parseInline(String(text)) : esc(text);
    span.querySelectorAll('a[href]').forEach(a => { if (/^\s*(javascript|data|vbscript):/i.test(a.getAttribute('href'))) a.removeAttribute('href'); });
    return span;
  }

  function toast(msg) {
    toastEl.textContent = msg; toastEl.classList.add('on');
    clearTimeout(toast.t); toast.t = setTimeout(() => toastEl.classList.remove('on'), 2500);
  }

  // The pill in the header: what is being saved, or that the page is live.
  function say(msg, err) { live.textContent = msg || 'live · ' + location.host; live.parentElement.classList.toggle('err', !!err); }

  async function api(method, path, body) {
    const opt = { method, cache: 'no-store', headers: Object.assign({}, HEADER) };
    if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    let data = null;
    try { data = await r.json(); } catch (e) { data = null; }
    if (!r.ok) throw Object.assign(new Error((data && data.error) || ('HTTP ' + r.status)), { status: r.status });
    return data;
  }

  function badge(text, cls) { return h('span', { class: 'badge ' + (cls || '') }, text); }

  // The last part is where the page is; it is marked, not linked. An item's
  // kind and state go in the bubble in the middle of the header instead: the
  // folder for a plan, decision or review, the file's `state` for a note or report.
  const STATE = { draft: 'muted', todo: 'open', 'in-progress': 'warn', done: 'ok', finished: 'ok' };
  function setCrumbs(parts, item) {
    crumbs.replaceChildren(...parts.map((p, i) => h('li', {}, i === parts.length - 1
      ? h('span', { 'aria-current': 'page' }, p.text) : p.href ? h('a', { href: p.href }, p.text) : h('span', {}, p.text))));
    here.replaceChildren(...(item ? [badge(item.kind, 'muted'), badge(item.state, STATE[item.state] || 'muted')] : []));
    here.hidden = !item;
  }

  // "Start work plan" (amos, 2026-11-29): on a plan's page in VS Code, asks
  // the extension for a Claude Code tab with /waterrise-work-plan <id> typed in.
  // While an agent works the plan, its place shows that instead, in VS Code and
  // the browser alike, and nothing offers to start the plan again (amos,
  // 2026-12-05, p-ztka5f c1).
  // On an app item's page the same button is "Work comments" (amos, p-waaxaw
  // c3): /waterrise-work-comments <id>, the coordinator that runs the app and
  // hands each thread to an agent.
  function setWorkPlan(slug, v) {
    const kind = v && (v.kind === 'plan' || v.kind === 'app') ? v.kind : null;
    const working = kind && v.working;
    workState.replaceChildren(...(working ? [workingChip(v.working, true)] : []));
    workState.hidden = !working;
    workBtn.hidden = !!working || !(IN_VSCODE && kind && (kind === 'app' || v.folder !== 'done'));
    workBtn.textContent = kind === 'app' ? '▶ Work comments' : '▶ Start work plan';
    workBtn.title = kind === 'app'
      ? 'A new Claude Code tab with /waterrise-work-comments for this app; press Enter there to start'
      : 'A new Claude Code tab with /waterrise-work-plan for this plan; press Enter there to start';
    workBtn.onclick = workBtn.hidden ? null : () => {
      window.parent.postMessage(kind === 'app' ? { wr: 'work-comments', slug, id: v.id } : { wr: 'start-plan', slug, id: v.id }, '*');
      toast('Opening Claude Code: press Enter there to start');
    };
  }

  // VS Code's keys in its tab (Ctrl+Shift+P, Ctrl+P, F1, …): VS Code hears
  // only the keys pressed in its webview's own document, never in this frame,
  // so shortcut-shaped keys the page leaves alone go to the tab's relay
  // (vscode/lib/panel.js), which presses them there. Editing keys stay here.
  if (IN_VSCODE) {
    const OWN = new Set(['a', 'c', 'v', 'x', 'z', 'y']);
    const EDITING = /^(Arrow\w+|Home|End|PageUp|PageDown|Backspace|Delete|Enter|Tab|Escape)$/;
    const forward = (e) => {
      if (e.defaultPrevented || e.isComposing) return;
      if (['Control', 'Shift', 'Alt', 'AltGraph', 'Meta'].includes(e.key)) return;
      const fkey = /^F\d{1,2}$/.test(e.key);
      if (!fkey && !e.ctrlKey && !e.metaKey && !e.altKey) return;
      // AltGr types characters (@, €, { on many layouts), as does Option on a Mac.
      if (e.getModifierState && e.getModifierState('AltGraph')) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && OWN.has(String(e.key).toLowerCase())) return;
      if (typing() && (EDITING.test(e.key) || (e.altKey && !e.ctrlKey && !e.metaKey))) return;
      window.parent.postMessage({ wr: 'key', type: e.type, key: e.key, code: e.code, keyCode: e.keyCode,
        ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey, repeat: e.repeat }, '*');
      // Not also done here (Ctrl+P would print, Ctrl+S save the page).
      if (e.type === 'keydown') e.preventDefault();
    };
    window.addEventListener('keydown', forward);
    window.addEventListener('keyup', forward);

    // More than one tab (amos, 2026-12-05): Ctrl+click (Cmd on a Mac) or a
    // middle click on a link to another of waterrise's pages opens it in a new
    // VS Code tab; a right click offers the same. The extension opens it.
    const ownPage = (e) => {
      const a = e.target && e.target.closest && e.target.closest('a[href]');
      if (!a || a.target === '_blank') return null;
      const u = new URL(a.href, location.href);
      return u.origin === location.origin && u.pathname !== location.pathname ? u : null;
    };
    const newTab = (u) => window.parent.postMessage({ wr: 'open', path: u.pathname, anchor: u.hash.slice(1) }, '*');
    document.addEventListener('click', (e) => {
      if (!(e.ctrlKey || e.metaKey) || e.button !== 0) return;
      const u = ownPage(e); if (!u) return;
      e.preventDefault(); e.stopPropagation(); newTab(u);
    }, true);
    document.addEventListener('auxclick', (e) => {
      if (e.button !== 1) return;
      const u = ownPage(e); if (!u) return;
      e.preventDefault(); newTab(u);
    }, true);
    let menu = null;
    const closeMenu = () => { if (menu) { menu.remove(); menu = null; } };
    document.addEventListener('contextmenu', (e) => {
      closeMenu();
      const u = ownPage(e); if (!u) return;
      e.preventDefault();
      const item = (label, fn) => h('button', { type: 'button', role: 'menuitem', onclick: () => { closeMenu(); fn(); } }, label);
      menu = h('div', { class: 'link-menu', role: 'menu' },
        item('Open in new tab', () => newTab(u)), item('Open', () => { location.href = u.href; }));
      document.body.append(menu);
      const r = menu.getBoundingClientRect();
      menu.style.left = Math.max(4, Math.min(e.clientX, innerWidth - r.width - 4)) + 'px';
      menu.style.top = Math.max(4, Math.min(e.clientY, innerHeight - r.height - 4)) + 'px';
      menu.querySelector('button').focus();
    });
    document.addEventListener('mousedown', (e) => { if (menu && !menu.contains(e.target)) closeMenu(); }, true);
    document.addEventListener('keydown', (e) => { if (menu && e.key === 'Escape') { e.preventDefault(); closeMenu(); } }, true);
    window.addEventListener('blur', closeMenu);
    window.addEventListener('scroll', closeMenu, true);
  }

  // A right click on an id (a plan's, a step's, a decision's) copies it
  // (amos, 2026-12-05). VS Code's webview gives this frame no clipboard: there
  // the extension copies it.
  const ID_TEXT = /^[\w.\/-]{1,100}$/;
  window.addEventListener('contextmenu', (e) => {
    const t = e.target && e.target.closest && e.target.closest('.id, .crumbs [aria-current="page"]');
    const text = t && t.textContent.trim();
    if (!text || !ID_TEXT.test(text) || (t.matches('.crumbs *') && !/^[a-z]+-[0-9a-z]{6}$/.test(text))) return;
    e.preventDefault(); e.stopPropagation();
    copyText(text, 'id').then(ok => toast(ok ? text + ' copied' : 'Could not copy ' + text));
  }, true);

  // The page's title, and in VS Code its tab's: the tab follows the page
  // shown in it, and comes back on it after a restart.
  function setTitle(t) {
    document.title = t;
    if (IN_VSCODE) window.parent.postMessage({ wr: 'at', path: location.pathname, title: t }, '*');
  }

  // An agent on the plan now (amos, 2026-12-05): the waterrise MCP server's
  // heartbeat, gone when the agent's session ends (waterrise/working.py).
  function workingChip(w, long) {
    if (!w) return null;
    const waiting = w.state === 'waiting';
    const since = w.at ? new Date(w.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    return h('span', { class: 'working-chip ' + w.state,
      title: (waiting ? 'An agent is waiting on you in this plan' : 'An agent is working this plan') + (since ? ` (last heard ${since})` : '') },
      h('span', { class: 'working-dot', 'aria-hidden': 'true' }),
      waiting ? (long ? 'agent waiting on you' : 'waiting on you') : (long ? 'agent working on it' : 'working'));
  }

  function back(href) { return h('a', { class: 'back', href }, 'Back'); }

  function poll(fn, ms) {
    clearInterval(timer);
    timer = setInterval(() => { if (document.visibilityState === 'visible') fn(); }, ms);
  }

  // Reload the moment a file behind this page changes: the service watches them
  // and says so over Server-Sent Events. The timer in poll() stays as a slow
  // fallback, for a stream that is down or a proxy that buffers it.
  //
  // Every tab shares one stream through a SharedWorker (events.js): a browser
  // opens six connections per host, and a stream per tab left the sixth tab
  // none for its own requests. Where there is no SharedWorker, a tab opens its
  // own stream for just its page.
  let watcher = null;  // { raw, fn, scope, slug }: what this page reloads, on which changes
  let shared = null;   // this tab's port to the shared worker

  // A page's reload on a change, one at a time. While an agent's run streams
  // into a protocol, the stream says "changed" every half second; a reload per
  // event piled requests up and kept the page redrawing (79% of the main thread,
  // 2026-11-18). Now a change that comes while a reload runs is done once after
  // it, none starts sooner than GAP after the last ended, and a protocol that
  // only grew waits SLOW. The first change after a quiet spell loads at once.
  const GAP = 1000, SLOW = 4000;
  function calm(fn) {
    let running = false, last = 0, timer = null, due = Infinity, queued = null;
    function request(gap) {
      if (running) { queued = Math.min(queued === null ? Infinity : queued, gap); return; }
      const when = Math.max(Date.now(), last + gap);
      if (timer && due <= when) return;  // one is coming as soon or sooner
      clearTimeout(timer);
      due = when;
      timer = setTimeout(go, when - Date.now());
    }
    async function go() {
      timer = null; due = Infinity; running = true;
      try { await fn(); } catch (e) { /* the page says why */ }
      finally {
        running = false; last = Date.now();
        if (queued !== null) { const g = queued; queued = null; request(g); }
      }
    }
    const now = () => request(GAP);
    now.slow = () => request(SLOW);
    return now;
  }

  function heard(msg) {
    if (msg.type === 'hello') {
      // The service was upgraded under this page: load the new script too.
      if (msg.version && VERSION && msg.version !== VERSION) location.reload();
    } else if (msg.type === 'change') {
      if (!watcher) return;
      if (watcher.scope !== 'repo') { if (msg.index) watcher.fn(); }
      else if ((msg.slugs || []).includes(watcher.slug)) watcher.fn();
      else if ((msg.grew || []).includes(watcher.slug)) watcher.fn.slow();
    } else if (msg.type === 'error') {
      say('live updates paused; retrying', true);
    } else if (msg.type === 'open') {
      say('');
    }
  }

  function ownStream() {
    if (stream) stream.close();
    stream = null;
    if (!window.EventSource || !watcher) return;
    const q = new URLSearchParams({ scope: watcher.scope });
    if (watcher.slug) q.set('slug', watcher.slug);
    stream = new EventSource('/api/events?' + q);
    stream.addEventListener('hello', e => {
      let v = '';
      try { v = JSON.parse(e.data).version; } catch (err) { v = ''; }
      heard({ type: 'hello', version: v });
    });
    stream.addEventListener('change', e => {
      if (!watcher) return;
      let d = {};
      try { d = JSON.parse(e.data) || {}; } catch (err) { d = {}; }
      if (d.grew === true) watcher.fn.slow(); else watcher.fn();
    });
    stream.onerror = () => heard({ type: 'error' });
    stream.onopen = () => heard({ type: 'open' });
  }

  function watch(fn, scope, slug) {
    watcher = { raw: fn, fn: calm(fn), scope, slug };
    if (shared) return;
    if (!window.SharedWorker || !VERSION) return ownStream();
    try {
      const w = new SharedWorker(`/static/${VERSION}/events.js`, { name: 'planning-events' });
      w.onerror = () => { shared = null; ownStream(); };
      shared = w.port;
      shared.onmessage = (e) => heard(e.data || {});
      shared.start();
    } catch (e) {
      shared = null;
      ownStream();
    }
  }

  // Leaving the page (or going into the back-forward cache) gives this tab's
  // share back, so the worker can drop the stream once no tab wants it.
  window.addEventListener('pagehide', () => {
    if (shared) { try { shared.postMessage('bye'); } catch (e) { /* gone already */ } shared = null; }
    if (stream) { stream.close(); stream = null; }
  });
  window.addEventListener('pageshow', (e) => {
    if (e.persisted && watcher) watch(watcher.raw, watcher.scope, watcher.slug);
  });

  function typing() {
    const a = document.activeElement;
    return a && (a.tagName === 'TEXTAREA' || (a.tagName === 'INPUT' && a.type === 'text'));
  }

  // ---- index --------------------------------------------------------------- //

  const openChecks = new Set();      // the overview's open findings, across redraws

  function findingsCount(c) {
    return [c.errors ? `${c.errors} error${c.errors === 1 ? '' : 's'}` : null,
            c.warnings ? `${c.warnings} warning${c.warnings === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ');
  }
  // The project's check findings (p-waaxaw s9-1, amos's comment c2): closed,
  // counted; open, errors first, each linking to the item it is about. On the
  // project's page (amos, p-waaxaw c6), not the overview.
  function checkFindings(r) {
    const c = r.check || {};
    if (!c.errors && !c.warnings) return null;
    const count = 'planning check: ' + findingsCount(c);
    const rows = (c.findings || []).map(x => h('li', { class: 'finding ' + x.level },
      badge(x.level === 'error' ? 'error' : 'warning', x.level === 'error' ? 'gate' : 'warn'), ' ',
      x.item ? h('a', { href: `/r/${r.slug}/i/${x.item}` }, x.item) : null, x.item ? ' ' : null,
      h('span', { class: 'mono small muted' }, (x.file || '') + (x.line ? ':' + x.line : '')), ' ',
      h('span', {}, x.message)));
    if (c.more) rows.push(h('li', { class: 'muted small' }, `and ${c.more} more: waterrise check in the project`));
    // A redraw (every 30 s, and on each change) keeps it open or closed.
    const det = h('details', { id: 'check', class: 'check-findings' + (c.errors ? ' has-errors' : ''), open: openChecks.has(r.slug) || location.hash === '#check' },
      h('summary', {}, count), h('ul', {}, rows), fixCheck(r));
    det.addEventListener('toggle', () => { if (det.open) openChecks.add(r.slug); else openChecks.delete(r.slug); });
    return det;
  }

  // "Fix" (p-waaxaw s9-3, d-fix-launch: as Start work plan): in VS Code, asks
  // the extension for a Claude Code tab with /waterrise-fix-check <project>
  // typed in. While a fix_check session works the project's "Fix check
  // findings" plan, that plan and its agent stand in its place, everywhere.
  function fixCheck(r) {
    const fixing = (r.items || []).find(it => it.kind === 'plan' && it.folder !== 'done' && it.working
      && it.title === 'Fix check findings');
    if (fixing) {
      return h('div', { class: 'fix-check', 'data-fixing': fixing.id }, workingChip(fixing.working), ' ',
        h('a', { href: `/r/${r.slug}/i/${fixing.id}` }, fixing.title));
    }
    if (!IN_VSCODE) return null;
    return h('div', { class: 'fix-check' }, h('button', { class: 'primary small', 'data-fix': r.slug,
      title: 'Open Claude Code with /waterrise-fix-check: it plans the fixes for you to approve, then makes them',
      onclick: () => {
        window.parent.postMessage({ wr: 'fix-check', slug: r.slug }, '*');
        toast('Opening Claude Code: press Enter there to start');
      } }, 'Fix'));
  }

  async function viewIndex() {
    setCrumbs([]);
    setTitle('waterrise');
    // The project the waiting list shows ('' for all). Remembered per browser.
    let only = '';
    let asking = false;    // the stop's question is open, across redraws
    try { only = localStorage.getItem('planning-waiting-only') || ''; } catch (e) { /* private window */ }
    async function load() {
      let data;
      try { data = await api('GET', '/api/repos'); say(''); } catch (e) { say('the service does not answer: ' + e.message, true); return; }
      // Not under an open filter: a redraw would close it.
      if (typing() || (document.activeElement && document.activeElement.closest('.picker'))) return;
      const repos = data.repos || [];
      const rows = repos.flatMap(r => (r.waiting || []).map(w => ({ r, w })));
      const first = rows.length ? `/r/${rows[0].r.slug}/i/${rows[0].w.id}` : null;
      const n = repos.length;
      const intro = h('div', {}, h('h1', {}, 'waterrise'),
        h('p', { class: 'lede' }, 'Typed plans your agent writes, and the pages where you answer them.',
          first ? [' ', h('a', { class: 'quiet', href: first }, 'Answer the first →')] : null),
        n ? h('p', { class: 'muted' }, `${n === 1 ? 'One repository is' : n + ' repositories are'} registered. `,
              'Pick an item to answer its decisions and approve its gated steps; nothing leaves this machine.')
          : h('p', { class: 'muted' }, 'No repository is registered. Run ', h('code', {}, 'waterrise serve'), ' in one.'));
      if (n) intro.append(stopWork(data));
      const side = h('nav', { 'aria-label': 'Waiting on you' });
      if (rows.length) {
        const projects = repos.filter(r => (r.waiting || []).length);
        if (!projects.some(r => r.slug === only)) only = '';
        const label = h('div', { class: 'label' });
        const list = h('div', { class: 'rows waiting' });
        const draw = () => {
          const shown = only ? rows.filter(x => x.r.slug === only) : rows;
          label.textContent = `Waiting on you · ${shown.length}` + (shown.length < rows.length ? ` of ${rows.length}` : '');
          list.replaceChildren(...shown.map(({ r, w }) => h('a', { class: 'row-link', href: `/r/${r.slug}/i/${w.id}` },
            h('span', { class: 'repo' }, r.name),
            h('span', { class: 'what' }, h('span', { class: 't' }, mdi(w.title)),
              h('span', { class: 'tags' }, h('span', { class: 'id' }, w.id), waitTags(w.for_user).map(t => badge(t, 'open')))))));
          list.scrollTop = 0;
        };
        const filter = projects.length > 1 ? picker('Show the items of one project',
          [{ value: '', text: 'All projects', n: rows.length }].concat(projects.map(r => ({ value: r.slug, text: r.name, n: r.waiting.length }))),
          only, value => {
            only = value;
            try { localStorage.setItem('planning-waiting-only', only); } catch (err) { /* private window */ }
            draw();
          }) : null;
        draw();
        side.append(h('div', { class: 'wait-head' }, label, filter), list);
      } else if (n) {
        side.append(h('p', { class: 'lead' }, 'Nothing waits on you.'));
      }
      const out = [h('section', { class: 'intro' }, h('div', { class: 'in' }, intro, side))];
      const grid = h('div', { class: 'grid' });
      for (const r of repos) grid.append(h('div', { class: 'card repo-card' }, repoLine(r)));
      if (n) out.push(h('section', { class: 'repos' }, h('h2', {}, 'Repositories'), grid));
      main.replaceChildren(...out);
    }
    // "Stop work and push current state" (amos, 2026-12-24; waterrise/stops.py):
    // asks every agent working a plan on this machine to save, push and end its
    // turn, and shows what each has said since. Asked for twice, in the page: a
    // browser's confirm() does not open in VS Code's webview.
    function stopWork(data) {
      const agents = data.agents || [], stops = data.stops || [];
      const sessions = list => new Set(list.map(a => a.session)).size;
      const left = agents.filter(a => !a.asked);
      const n = sessions(left);
      const count = k => `${k} agent${k === 1 ? '' : 's'}`;
      const link = x => {
        const it = ((data.repos || []).find(r => r.slug === x.slug)?.items || []).find(i => i.id === x.id);
        const name = [h('span', { class: 'muted' }, x.project + ' · '), it ? mdi(it.title) : x.id];
        return x.slug ? h('a', { class: 'quiet', href: `/r/${x.slug}/i/${x.id}` }, name) : h('span', {}, name);
      };
      const box = h('div', { class: 'stop-work' });
      if (!n) asking = false;
      if (asking) {
        box.append(h('div', { class: 'stop-ask', role: 'group', 'aria-label': 'Stop work' },
          h('p', {}, `Stop ${count(n)} on this machine? Each one saves where it is in its plan, commits, pushes and ends its turn.`),
          h('ul', {}, left.map(a => h('li', {}, link(a)))),
          h('div', { class: 'row' },
            h('button', { class: 'disapprove on', id: 'stop-yes', onclick: async (e) => {
              e.target.disabled = true; asking = false;
              try { const r = await api('POST', '/api/stop', {}); toast(r.asked ? 'Asked; each says here when it has saved' : 'No agent is working a plan'); } catch (err) { toast(err.message); }
              load();
            } }, 'Stop and push'),
            h('button', { onclick: () => { asking = false; load(); } }, 'Cancel'))));
      } else {
        box.append(h('button', { id: 'stop-work', disabled: !n,
          title: n ? `Asks ${count(n)} to save, push and stop, to be resumed later`
            : agents.length ? 'Every agent has been asked' : 'No agent is working a plan on this machine',
          onclick: () => { asking = true; load(); } }, '■ Stop work and push current state'),
          h('span', { class: 'muted small' }, n ? `${count(n)} working` : agents.length ? '' : 'no agent is working'));
      }
      if (stops.length) {
        const STATE_OF = { asked: ['asked', 'open', 'hears it when the command it is running ends'], told: ['saving', 'warn', 'it is saving and pushing'],
                           saved: ['saved', 'ok', ''], ended: ['session ended', 'gate', 'before it said it had saved: look at its checkout'] };
        const safe = stops.every(s => s.state === 'saved');
        box.append(h('div', { class: 'stop-list', 'aria-live': 'polite' },
          h('div', { class: 'stop-head' }, h('span', { class: 'label' }, safe ? 'Stopped, all saved' : 'Stopping'),
            h('button', { class: 'link', title: safe ? 'Clear this list' : 'Clear this list; an agent that has not heard yet carries on',
              onclick: async () => { try { await api('DELETE', '/api/stop'); } catch (err) { toast(err.message); } load(); } }, 'Clear')),
          h('ul', {}, stops.map(s => { const [t, cls, why] = STATE_OF[s.state]; return h('li', { 'data-stop': s.id }, badge(t, cls), ' ', link(s),
            s.note || why ? h('div', { class: 'muted small' }, s.note || why) : null); })),
          safe ? h('p', { class: 'muted small' }, 'To resume one, start its plan again: ', h('code', {}, '/waterrise-work-plan <id>'), '.') : null));
      }
      return box;
    }
    // What a waiting item asks for, counted: "2 decisions", "1 gate".
    function waitTags(list) {
      const names = { decision: ['decision', 'decisions'], approval: ['gate', 'gates'], 'plan-approval': ['plan approval', 'plan approvals'],
                      step: ['step', 'steps'], disapproved: ['disapproved', 'disapproved'] };
      const counts = new Map();
      for (const x of list || []) counts.set(x.what, (counts.get(x.what) || 0) + 1);
      return [...counts].map(([what, c]) => { const nm = names[what] || [what, what]; return `${c} ${c === 1 ? nm[0] : nm[1]}`; });
    }
    // The project's check findings, counted, linking to its page, where they
    // are listed with Fix (amos, p-waaxaw c6).
    function checkCount(r) {
      const c = r.check || {};
      if (!c.errors && !c.warnings) return null;
      return h('a', { class: 'check-count small' + (c.errors ? ' has-errors' : ''), href: `/r/${r.slug}/#check` }, findingsCount(c));
    }

    function repoLine(r) {
      const counts = {};
      for (const it of r.items || []) counts[it.folder] = (counts[it.folder] || 0) + 1;
      const line = h('div', { class: 'name-line' }, h('a', { class: 'name', href: `/r/${r.slug}/` }, r.name),
        r.branch ? h('span', { class: 'muted small' }, r.branch) : null,
        r.home === 'central' ? badge('plans centrally', 'muted') : null);
      const meta = h('div', { class: 'meta' }, h('div', { class: 'path' }, r.path));
      if (r.missing) {
        meta.append(badge('missing', 'warn'), ' ',
          h('button', { class: 'link', onclick: async () => {
            try { await api('DELETE', `/api/repos/${r.slug}`); viewIndex(); } catch (e) { toast(e.message); }
          } }, 'Forget'));
      } else {
        const parts = ['draft', 'todo', 'in-progress', 'done', 'notes'].filter(k => counts[k]).map(k => `${k} ${counts[k]}`);
        if (!r.typed) parts.push('not typed' + ((r.legacy || []).length ? ` · ${r.legacy.length} Markdown` : ''));
        if (r.worktree_count) parts.push(`${r.worktree_count} worktree${r.worktree_count > 1 ? 's' : ''}`);
        if (parts.length) meta.append(h('div', { class: 'counts' }, parts.join(' · ')));
      }
      return h('div', {}, line, meta, checkCount(r));
    }
    await load();
    watch(load, 'index');
    poll(load, 30000);
  }

  // A drop-down in the page's own look: a pill that opens a list. The
  // keyboard works as on a native one: arrows, Home/End, Enter, Escape.
  function picker(label, choices, value, onpick) {
    const name = c => [h('span', { class: 'pick-name' }, c.text), h('span', { class: 'pick-n' }, String(c.n))];
    const current = () => choices.find(c => c.value === value) || choices[0];
    const btn = h('button', { type: 'button', class: 'picker-btn', 'aria-haspopup': 'listbox', 'aria-expanded': 'false', 'aria-label': label });
    const list = h('ul', { class: 'picker-list', role: 'listbox', 'aria-label': label, tabindex: '-1', hidden: true });
    const wrap = h('div', { class: 'picker' }, btn, list);
    let at = 0;
    const opts = choices.map((c, i) => h('li', { role: 'option', id: `pick-${i}`, 'data-value': c.value,
      onmousemove: () => mark(i), onclick: () => choose(i) }, h('span', { class: 'pick-check', 'aria-hidden': 'true' }, '✓'), ...name(c)));
    list.append(...opts);
    function paint() {
      btn.replaceChildren(...name(current()), h('span', { class: 'pick-caret', 'aria-hidden': 'true' }));
      opts.forEach((o, i) => o.setAttribute('aria-selected', String(choices[i].value === value)));
    }
    function mark(i) {
      at = Math.max(0, Math.min(opts.length - 1, i));
      opts.forEach((o, j) => o.classList.toggle('at', j === at));
      list.setAttribute('aria-activedescendant', opts[at].id);
      opts[at].scrollIntoView({ block: 'nearest' });
    }
    function open() {
      list.classList.remove('from-left');
      list.hidden = false; btn.setAttribute('aria-expanded', 'true');
      if (list.getBoundingClientRect().left < 8) list.classList.add('from-left');
      mark(Math.max(0, choices.findIndex(c => c.value === value)));
      list.focus();
      document.addEventListener('pointerdown', outside, true);
    }
    function close(refocus) {
      if (list.hidden) return;
      list.hidden = true; btn.setAttribute('aria-expanded', 'false');
      document.removeEventListener('pointerdown', outside, true);
      if (refocus) btn.focus();
    }
    function outside(e) { if (!wrap.contains(e.target)) close(false); }
    function choose(i) { value = choices[i].value; paint(); close(true); onpick(value); }
    btn.addEventListener('click', () => (list.hidden ? open() : close(true)));
    btn.addEventListener('keydown', e => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); open(); } });
    list.addEventListener('keydown', e => {
      const keys = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: opts.length - 1, PageDown: at + 5, PageUp: at - 5 };
      if (e.key in keys) { e.preventDefault(); mark(keys[e.key]); }
      else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(at); }
      else if (e.key === 'Escape') { e.preventDefault(); close(true); }
      else if (e.key === 'Tab') close(false);
    });
    list.addEventListener('focusout', e => { if (!wrap.contains(e.relatedTarget)) close(false); });
    paint();
    return wrap;
  }

  // ---- one repository ------------------------------------------------------ //

  const LANES = ['draft', 'todo', 'in-progress', 'done'];

  async function viewRepo(slug) {
    let byId = new Map();
    let drag = null;  // a drag in progress: no redraw under it
    // The lanes' filter, remembered per project: back on the page, the same worktree.
    // The worktree filter is this window's own (sessionStorage, not
    // localStorage: one window's choice changed every other's). A window
    // that has not chosen starts on the linked worktree it is opened in: the
    // VS Code extension passes its folders as `?at=`.
    const WT_KEY = 'planning-worktree:' + slug;
    let onlyWorktree = '', chosen = false;
    try {
      const kept = sessionStorage.getItem(WT_KEY);
      if (kept !== null) { onlyWorktree = kept; chosen = true; }
    } catch (e) { /* private window */ }
    const openedAt = new URLSearchParams(location.search).getAll('at').map(normalPath).filter(Boolean);
    function normalPath(p) { return String(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(); }
    function keepWorktree(value) {
      chosen = true;
      try { sessionStorage.setItem(WT_KEY, value); } catch (e) { /* private window */ }
    }
    /** The linked worktree one of the window's folders is in, or ''. */
    function worktreeHere(trees) {
      const w = trees.find(t => !t.main && openedAt.some(p => p === normalPath(t.path) || p.startsWith(normalPath(t.path) + '/')));
      return w ? w.name : '';
    }
    async function load() {
      let r;
      try { r = await api('GET', `/api/r/${slug}`); say(''); } catch (e) { say(e.message, true); return; }
      if (typing() || drag) return;
      setTitle('waterrise - ' + r.name);
      setCrumbs([{ text: r.name }]);
      const out = [back('/'), h('h1', {}, r.name), h('p', { class: 'where' }, r.path + (r.branch ? ' (' + r.branch + ')' : ''))];
      if (r.home === 'central') out.push(h('p', { class: 'muted small' }, 'Plans centrally, in ', h('span', { class: 'mono' }, r.planning), '.'));
      if (r.missing) { out.push(h('p', {}, 'This repository is no longer on disk.')); main.replaceChildren(...out); return; }
      if (!r.typed) {
        out.push(h('div', { class: 'problems warn' }, 'Not a typed planning folder: ',
          h('code', {}, 'waterrise init'), ' makes one. Markdown plans are shown read-only.'));
      } else {
        const found = checkFindings(r);
        if (found) out.push(found);
      }
      const all = r.items || [];
      byId = new Map(all.filter(i => i.id).map(i => [i.id, i]));
      if (all.some(i => i.folder !== 'notes' && i.folder !== 'reports' && i.folder !== 'apps')) {
        const trees = r.worktrees || [];
        const assigned = all.filter(i => i.worktree);
        const gone = [...new Set(assigned.filter(i => i.worktree.gone).map(i => i.worktree.name))];
        if (assigned.length || all.some(i => i.home)) {
          const names = trees.map(w => w.name).concat(gone);
          if (!chosen && openedAt.length) { const at = worktreeHere(trees); if (at) { onlyWorktree = at; keepWorktree(at); } }
          if (!names.includes(onlyWorktree)) onlyWorktree = '';
          out.push(h('div', { class: 'lane-filter' }, picker('Show the plans of one worktree',
            [{ value: '', text: 'Every worktree', n: all.filter(i => LANES.includes(i.folder)).length }]
              .concat(names.map(name => ({ value: name, text: gone.includes(name) ? `${name} (gone)` : name, n: all.filter(i => belongsTo(i, name)).length }))),
            onlyWorktree, value => {
              onlyWorktree = value;
              keepWorktree(value);
              filterLanes();
            })));
        }
        const lanes = h('div', { class: 'lanes' });
        for (const folder of LANES) {
          const items = all.filter(i => i.folder === folder);
          const list = h('ol', { class: 'lane-list', 'data-folder': folder });
          for (const it of items) list.append(itemCard(slug, it, true));
          if (!items.length) list.append(h('li', { class: 'lane-empty muted small' }, 'empty'));
          lanes.append(h('section', { class: 'lane', 'data-folder': folder },
            h('div', { class: 'lane-head' }, h('h2', {}, folder + '/'), h('span', { class: 'count' }, String(items.length))),
            h('div', { class: 'lane-why small', hidden: true }), list));
          dropTarget(list);
        }
        out.push(lanes, h('p', { class: 'muted small lane-hint' },
          'Drag a card, or use its ⠿ handle with the arrow keys, to order a lane or move it to another. ',
          'A move is ', h('code', {}, 'planning move'), ': a lane whose rules the item does not meet says why and takes no drop.'));
        if (trees.length > 1 || gone.length) out.push(h('h2', {}, 'Worktrees'), worktreeList(slug, trees, gone, assigned, r.worktree_folder));
      }
      const notes = all.filter(i => i.folder === 'notes');
      if (notes.length) {
        out.push(h('h2', {}, 'notes/'), h('div', { class: 'rows notes' }, notes.map(it => it.broken
          ? h('div', { class: 'row-link' }, h('span', { class: 'id' }, it.file), h('span', {}, badge('cannot be read', 'warn')))
          : h('a', { class: 'row-link', href: `/r/${slug}/i/${it.id}` }, h('span', { class: 'id' }, it.id), h('span', {}, mdi(it.title))))));
      }
      // The project's reports first, then those about a plan (each also on its plan's page).
      const reports = all.filter(i => i.folder === 'reports').sort((a, b) => (a.about ? 1 : 0) - (b.about ? 1 : 0));
      if (reports.length) {
        out.push(h('h2', {}, 'reports/'));
        const grid = h('div', { class: 'grid' });
        for (const it of reports) {
          const card = itemCard(slug, it, false);
          const plan = it.about && byId.get(it.about);
          if (it.about) card.append(h('div', { class: 'muted small' }, 'about ', plan ? h('a', { href: `/r/${slug}/i/${plan.id}` }, plan.title) : h('code', {}, it.about)));
          grid.append(card);
        }
        out.push(grid);
      }
      // Running apps whose elements are commented on (p-waaxaw).
      const apps = all.filter(i => i.folder === 'apps');
      if (apps.length) {
        out.push(h('h2', {}, 'apps/'));
        out.push(h('div', { class: 'grid' }, apps.map(it => itemCard(slug, it, false))));
      }
      const legacy = (r.legacy || []).concat(r.forms || []);
      if (legacy.length) {
        const d = h('details', {}, h('summary', {}, `Older files (${legacy.length}), read-only`));
        const ul = h('ul');
        for (const p of r.legacy || []) ul.append(h('li', {}, h('a', { href: `/r/${slug}/m/${p}` }, p)));
        for (const p of r.forms || []) ul.append(h('li', {}, h('a', { href: `/r/${slug}/f/${p}` }, p)));
        d.append(ul);
        out.push(h('h2', {}, 'Other files'), d);
      }
      // A redraw (after a move, or when a file changes) keeps the keyboard
      // on the handle it was on.
      const a = document.activeElement;
      const keep = a && a.classList.contains('handle') ? a.closest('.item-card').dataset.id : null;
      // Each lane scrolls by itself (amos, 2026-11-29); a redraw keeps where.
      const laneTop = new Map([...main.querySelectorAll('.lane-list')].map(l => [l.dataset.folder, l.scrollTop]));
      main.replaceChildren(...out);
      for (const l of main.querySelectorAll('.lane-list')) l.scrollTop = laneTop.get(l.dataset.folder) || 0;
      if (keep) { const hd = main.querySelector(`.item-card[data-id="${keep}"] .handle`); if (hd) hd.focus(); }
      filterLanes();
    }

    // Hidden, not left out: a saved order still has to name the whole lane.
    function filterLanes() {
      for (const card of main.querySelectorAll('.lane .item-card[data-id]')) {
        const it = byId.get(card.dataset.id);
        card.hidden = Boolean(onlyWorktree) && !(it && belongsTo(it, onlyWorktree));
      }
    }

    // A plan belongs to its assigned worktree, or to the one it lives in.
    function belongsTo(it, name) {
      return Boolean((it.worktree && it.worktree.name === name) || (it.home && it.home.name === name));
    }
    function worktreeList(slug, trees, gone, assigned, folder) {
      const plansOf = ids => ids.length ? ids.flatMap((id, i) => [i ? ', ' : '', h('a', { href: `/r/${slug}/i/${id}` }, id)]) : [h('span', { class: 'muted' }, 'no plans')];
      return h('div', { class: 'rows worktrees' },
        trees.map(w => h('div', { class: 'worktree-row' },
          h('span', { class: 'wt-name' }, w.name),
          h('span', { class: 'wt-state' }, w.branch || 'detached', ' ',
            w.clean === null || w.clean === undefined ? badge('unknown', 'muted')
              : badge(w.clean === false ? 'dirty' : 'clean', w.clean === false ? 'warn' : 'ok'),
            w.ahead ? ` +${w.ahead}` : '', w.behind ? ` -${w.behind}` : ''),
          h('span', { class: 'wt-plans' }, ...plansOf(w.plans)),
          h('span', { class: 'path wt-path' }, w.path))),
        gone.map(name => h('div', { class: 'worktree-row' },
          h('span', { class: 'wt-name' }, name),
          h('span', { class: 'wt-state' }, badge('gone', 'warn')),
          h('span', { class: 'wt-plans' }, ...plansOf(assigned.filter(i => i.worktree.name === name).map(i => i.id))),
          h('span', { class: 'path wt-path muted' }, assigned.find(i => i.worktree.name === name).worktree.path))),
        folder ? h('div', { class: 'muted wt-folder' }, 'Worktree folder: ', h('span', { class: 'path' }, folder.rel + '/'),
          ` (${folder.source === 'default' ? 'the default' : folder.source === 'registry' ? 'set on this machine' : 'set in planning.toml'})`) : null);
    }

    // ---- order: drag within a lane, or the handle and the arrow keys ---- //

    function laneIds(list) {
      return [...list.querySelectorAll(':scope > .item-card[data-id]')].map(c => c.dataset.id);
    }
    async function saveOrder(list, before) {
      const ids = laneIds(list);
      if (ids.join() === before.join()) return;
      say('saving…');
      try { await api('PUT', `/api/r/${slug}/order/${list.dataset.folder}`, { ids }); say('order saved ' + new Date().toLocaleTimeString()); }
      catch (e) { say('not saved: ' + e.message, true); toast('Order not saved: ' + e.message); }
      load();
    }
    // Why `it` may not go to `folder` (empty: it may). The service says, per
    // lane, from the same rules `planning move` checks.
    function refusal(it, folder) {
      if (folder === it.folder) return [];
      return (it.moves || {})[folder] || ['an item in ' + it.folder + '/ does not move between lanes'];
    }
    async function moveTo(it, list) {
      const folder = list.dataset.folder;
      say('moving…');
      try {
        await api('PUT', `/api/r/${slug}/move/${it.id}`, { folder, ids: laneIds(list) });
        say(`${it.id} moved to ${folder}/ ` + new Date().toLocaleTimeString());
      } catch (e) { say('not moved: ' + e.message, true); toast('Not moved: ' + e.message); }
      load();
    }
    // While a card is dragged, each other lane shows whether it takes it.
    function showLanes(it, on) {
      for (const lane of main.querySelectorAll('.lane[data-folder]')) {
        const why = on ? refusal(it, lane.dataset.folder) : [];
        const list = lane.querySelector('.lane-list'), note = lane.querySelector('.lane-why');
        list.classList.toggle('no-drop', why.length > 0);
        list.classList.toggle('can-drop', on && !why.length && lane.dataset.folder !== it.folder);
        note.hidden = !why.length;
        note.textContent = why.length ? 'Cannot move here: ' + why.join('; ') : '';
      }
    }
    // The whole lane, not only its cards: a short lane's empty part takes a drop too.
    function dropTarget(list) {
      const lane = list.closest('.lane');
      lane.addEventListener('dragover', e => {
        if (!drag) return;
        if (refusal(drag.it, list.dataset.folder).length) return;  // no preventDefault: no drop here
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        const after = [...list.querySelectorAll(':scope > .item-card[data-id]:not(.dragging)')]
          .find(c => { const b = c.getBoundingClientRect(); return e.clientY < b.top + b.height / 2; });
        if (after) { if (after.previousElementSibling !== drag.el) list.insertBefore(drag.el, after); }
        else if (list.lastElementChild !== drag.el) list.append(drag.el);
      });
      lane.addEventListener('drop', e => { if (drag && !refusal(drag.it, list.dataset.folder).length) { e.preventDefault(); drag.dropped = true; } });
    }
    function draggable(card, it) {
      card.draggable = true;
      card.addEventListener('dragstart', e => {
        const list = card.parentElement;
        drag = { el: card, it, list, before: laneIds(list), dropped: false };
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', it.id);
        requestAnimationFrame(() => { card.classList.add('dragging'); showLanes(it, true); });
      });
      card.addEventListener('dragend', () => {
        const d = drag; drag = null;
        card.classList.remove('dragging');
        showLanes(it, false);
        const into = card.parentElement;
        if (d && d.dropped && into !== d.list) moveTo(it, into);
        else if (d && d.dropped) saveOrder(d.list, d.before);
        else load();  // cancelled: put the cards back where the files say
      });
    }
    function handle(it) {
      return h('button', { class: 'handle', type: 'button', title: 'Drag, or use the arrow keys: up and down within the lane, left and right to the next lane',
                           'aria-label': `Move ${it.title}: arrow up or down within the lane, left or right to another`,
                           onkeydown: e => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault();
          const to = LANES[LANES.indexOf(it.folder) + (e.key === 'ArrowLeft' ? -1 : 1)];
          if (!to) return;
          const why = refusal(it, to);
          if (why.length) { toast(`Cannot move to ${to}/: ` + why.join('; ')); return; }
          const list = main.querySelector(`.lane-list[data-folder="${to}"]`), card = e.currentTarget.closest('.item-card');
          list.append(card);
          e.currentTarget.focus();
          moveTo(it, list);
          return;
        }
        if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
        e.preventDefault();
        const card = e.currentTarget.closest('.item-card'), list = card.parentElement, before = laneIds(list);
        const sib = e.key === 'ArrowUp' ? card.previousElementSibling : card.nextElementSibling;
        if (!sib || !sib.dataset.id) return;
        const hd = e.currentTarget;
        if (e.key === 'ArrowUp') list.insertBefore(card, sib); else list.insertBefore(sib, card);
        hd.focus();
        saveOrder(list, before);
      } }, '⠿');
    }

    // ---- dependencies: what a plan needs first, and what waits on it ---- //

    function depChip(id, ref, done) {
      const t = byId.get(id);
      const label = t ? t.title : ref;
      const where = t ? t.folder + '/' : 'not found';
      return h('li', { class: 'dep' + (done ? ' done' : '') },
        h('span', { class: 'dep-mark', 'aria-hidden': 'true' }, done ? '✓' : '○'), ' ',
        t ? h('a', { href: `/r/${slug}/i/${id}`, draggable: 'false' }, mdi(label)) : h('code', {}, ref),
        ref !== id && t ? h('span', { class: 'mono small muted' }, ' ' + ref.split('/')[1]) : null,
        h('span', { class: 'muted small' }, ' · ' + where + (done && where !== 'done/' ? ' · done' : '')));
    }
    function deps(it) {
      const needs = it.needs || [], by = it.needed_by || [];
      if (!needs.length && !by.length) return null;
      const box = h('div', { class: 'deps' });
      if (needs.length) {
        box.append(h('div', { class: 'deps-h' }, 'Needs first'),
          h('ul', { class: 'dep-list' }, needs.map(n => depChip(n.id, n.ref, n.done))));
      }
      if (by.length) {
        box.append(h('div', { class: 'deps-h' }, 'Needed by'),
          h('ul', { class: 'dep-list' }, by.map(id => depChip(id, id, (byId.get(id) || {}).folder === 'done'))));
      }
      return box;
    }
    // Pointing at a card lights up what it needs and what needs it.
    function relate(card, it, on) {
      const mark = (id, cls) => { const c = main.querySelector(`.item-card[data-id="${id}"]`); if (c) c.classList.toggle(cls, on); };
      card.classList.toggle('rel-self', on);
      for (const n of it.needs || []) if (n.id) mark(n.id, 'rel-need');
      for (const id of it.needed_by || []) mark(id, 'rel-dep');
    }

    function itemCard(slug, it, inLane) {
      if (it.broken) {
        return h(inLane ? 'li' : 'div', { class: 'card item-card' }, h('div', {}, it.file), h('div', { class: 'meta' }, badge('cannot be read', 'warn'), ' see planning check'));
      }
      const pct = it.steps.total ? Math.round(100 * it.steps.done / it.steps.total) : 0;
      const pausable = it.kind === 'plan' && (it.folder === 'todo' || it.folder === 'in-progress');
      const toggle = pausable ? h('button', { class: 'card-pause' + (it.paused ? ' on' : ''), draggable: 'false',
        title: it.paused ? 'Paused: let the agent carry on' : 'Pause: the agent finishes the step it is on, then waits',
        'aria-label': it.paused ? 'Continue' : 'Pause',
        onclick: async (e) => {
          e.preventDefault(); e.stopPropagation();
          try { await api('PUT', `/api/r/${slug}/pause/${it.id}`, { paused: !it.paused }); } catch (err) { toast(err.message); }
          load();
        } }, it.paused ? '▶' : '⏸') : null;
      const card = h(inLane ? 'li' : 'div', { class: 'card item-card' + (it.paused ? ' paused' : '') + (it.working ? ' worked ' + it.working.state : ''), 'data-id': it.id },
        h('div', { class: 'card-head' }, inLane ? handle(it) : null, badge(it.kind, 'muted'), it.linked ? badge('linked', 'open') : null,
          workingChip(it.working), h('span', { class: 'id' }, it.id), toggle),
        h('a', { class: 'title', href: `/r/${slug}/i/${it.id}`, draggable: 'false' }, mdi(it.title)),
        it.linked ? h('div', { class: 'linked-source mono small muted', title: 'A linked report: this file, shown from disk' }, it.source) : null);
      if (it.steps.total) {
        card.append(h('div', { class: 'progress-line' }, h('div', { class: 'progress' }, h('span', { style: null })),
          h('span', { class: 'steps-n' }, `${it.steps.done}/${it.steps.total} steps`)));
        card.querySelector('.progress > span').style.width = pct + '%';
      }
      const b = h('div', { class: 'badges' });
      if (it.worktree || it.home) {
        const name = it.worktree ? (it.worktree.gone ? `${it.worktree.name} (gone)` : it.worktree.name) : '';
        const on = it.home ? it.home.branch || it.home.name : '';
        const branch = on && !(it.worktree && it.worktree.name === on) ? `on ${on}` : '';
        const chip = badge([name, branch].filter(Boolean).join(' '), it.worktree && it.worktree.gone ? 'warn' : 'muted');
        chip.classList.add('worktree-chip');
        chip.title = it.home ? it.home.path : it.worktree.path;
        b.append(chip);
      }
      if (it.paused) b.append(badge('paused', 'warn'));
      if (it.for_user.length) b.append(badge(`${it.for_user.length} for you`, 'open'));
      if (it.for_agent.length) b.append(badge(`${it.for_agent.length} for the agent`, 'agent'));
      const open = (it.needs || []).filter(n => !n.done);
      if (it.folder !== 'done' && open.length) b.append(badge(`waits on ${open.length}`, 'warn'));
      else if ((it.folder === 'draft' || it.folder === 'todo') && (it.needs || []).length) b.append(badge('ready to start', 'ok'));
      if (b.childNodes.length) card.append(b);
      // Placed above a plan it needs, in the same lane: the order says "this
      // first", the needs say it cannot start yet.
      if (inLane) {
        const lane = [...byId.values()].filter(x => x.folder === it.folder).map(x => x.id);
        const later = open.filter(n => n.id && lane.indexOf(n.id) > lane.indexOf(it.id));
        if (later.length) card.append(h('div', { class: 'order-warn small' },
          '↓ placed before ', ...later.map((n, i) => [i ? ', ' : '', mdi((byId.get(n.id) || {}).title || n.id)]), ', which it needs first'));
      }
      const dep = deps(it);
      if (dep) card.append(dep);
      if (inLane) {
        draggable(card, it);
        card.addEventListener('mouseenter', () => relate(card, it, true));
        card.addEventListener('mouseleave', () => relate(card, it, false));
        card.addEventListener('focusin', () => relate(card, it, true));
        card.addEventListener('focusout', () => relate(card, it, false));
      }
      return card;
    }
    await load();
    watch(load, 'repo', slug);
    poll(load, 30000);
  }

  // ---- a Markdown file, read-only ------------------------------------------ //

  async function viewMarkdown(slug, path) {
    clearInterval(timer);
    setCrumbs([{ text: slug, href: `/r/${slug}/` }, { text: path }]);
    async function load() {
      try {
        const f = await api('GET', `/api/r/${slug}/file/${path}`);
        main.replaceChildren(back(`/r/${slug}/`), h('p', { class: 'lead' }, badge('read-only', 'muted'), ' a Markdown plan from before format 1'), md(f.text));
      } catch (e) { main.replaceChildren(h('p', {}, e.message)); }
    }
    await load();
    watch(load, 'repo', slug);
  }

  // ---- one item ------------------------------------------------------------ //

  async function viewItem(slug, id) {
    let etag = null, view = null, pendingRender = false;
    // What the user has typed and not yet saved, by box. A re-render (after a
    // save, or when the agent changes the file) rebuilds every box from the
    // server; without this, anything unsent in them would be wiped.
    const drafts = new Map();
    function draftBox(el, key, saved) {
      el.value = drafts.has(key) ? drafts.get(key) : (saved || '');
      el.addEventListener('input', () => drafts.set(key, el.value));
      return el;
    }
    const base = `/api/r/${slug}`;

    // Files attached to a message being written (p-ztka5f s1-4): an image
    // pasted or dropped into the box, or anything picked with Attach. Each is
    // uploaded at once and kept by the service on this machine; the message
    // then names them. Like drafts, they outlive a re-render until sent.
    const attached = new Map();  // draft key -> [{file, name, type}]
    const MAX_ATTACH = 10 * 1024 * 1024;
    function attachable(ta, key) {
      const list = () => attached.get(key) || [];
      const chips = h('span', { class: 'attach-chips' });
      const picker = h('input', { type: 'file', multiple: true, hidden: true });
      const draw = () => chips.replaceChildren(...list().map((a, n) => h('span', { class: 'attach-chip', title: a.name },
        a.type.startsWith('image/') ? '🖼 ' : '📎 ', a.name,
        h('button', { type: 'button', class: 'link', 'aria-label': 'Remove ' + a.name,
          onclick: () => { attached.set(key, list().filter((_, i) => i !== n)); draw(); } }, '×'))));
      async function add(files) {
        for (const file of files) {
          if (file.size > MAX_ATTACH) { toast(file.name + ' is over 10 MB'); continue; }
          try {
            const r = await fetch(`${base}/upload/${view.id}`, { method: 'POST', cache: 'no-store', body: file,
              headers: Object.assign({ 'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name || 'pasted.png') }, HEADER) });
            const data = await r.json().catch(() => null);
            if (!r.ok) throw new Error((data && data.error) || 'HTTP ' + r.status);
            attached.set(key, list().concat([{ file: data.file, name: file.name || data.name, type: file.type || '' }]));
            draw();
          } catch (e) { toast('Not attached: ' + e.message); }
        }
      }
      ta.addEventListener('paste', (e) => {
        const files = [...((e.clipboardData && e.clipboardData.files) || [])];
        if (files.length) { e.preventDefault(); add(files); }
      });
      ta.addEventListener('dragover', (e) => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) e.preventDefault(); });
      ta.addEventListener('drop', (e) => {
        const files = [...((e.dataTransfer && e.dataTransfer.files) || [])];
        if (files.length) { e.preventDefault(); add(files); }
      });
      picker.addEventListener('change', () => { add([...picker.files]); picker.value = ''; });
      draw();
      return {
        button: h('span', { class: 'attach' }, picker,
          h('button', { type: 'button', class: 'attach-btn', title: 'Attach files (or paste an image into the box)', onclick: () => picker.click() }, '📎 Attach'), chips),
        any: () => list().length > 0,
        // The message's body, with what is attached; sent() forgets them.
        body: (b) => list().length ? Object.assign(b, { files: list().map(a => a.file), names: list().map(a => a.name) }) : b,
        sent: () => { attached.delete(key); draw(); },
      };
    }
    // A message's attachments: images inline, other files as a download.
    function filesEl(files) {
      if (!Array.isArray(files) || !files.length) return null;
      return h('div', { class: 'msg-files' }, files.map(a => {
        const url = `${base}/file/${view.id}/${encodeURIComponent(a.file)}`;
        if (/^image\/(png|jpeg|gif|webp)$/.test(a.type || '')) {
          const img = h('img', { src: url, alt: a.name, loading: 'lazy' });
          img.addEventListener('error', () => img.replaceWith(h('span', { class: 'muted small' }, a.name + ' (not on this machine)')));
          return h('a', { href: url, target: '_blank', rel: 'noopener', class: 'msg-image' }, img);
        }
        return h('a', { href: url, download: a.name, class: 'msg-file' }, '📎 ', a.name, a.size ? h('span', { class: 'muted small' }, ' · ' + Math.max(1, Math.round(a.size / 1024)) + ' KB') : null);
      }));
    }

    // A re-render must leave the reader where they are. Every fold keeps the
    // state it has on screen: its default counts once, when it first appears.
    const folds = new Map();
    function fold(det, key, def) {
      det.open = folds.has(key) ? folds.get(key) : !!def;
      folds.set(key, det.open);
      det.addEventListener('toggle', () => folds.set(key, det.open));
      return det;
    }
    // Scroll positions of the boxes that scroll by themselves, by key: where the
    // reader was, and whether that was the end (a box that follows stays there).
    const scrolls = new Map();
    const afterRender = [];
    function keepScroll(el, key, follow) {
      el.addEventListener('scroll', () => scrolls.set(key,
        { top: el.scrollTop, atEnd: el.scrollHeight - el.scrollTop - el.clientHeight < 40 }));
      const place = () => {
        const m = scrolls.get(key);
        if (follow && (!m || m.atEnd)) el.scrollTop = el.scrollHeight;
        else if (m) el.scrollTop = m.top;
      };
      afterRender.push(place);
      return place;
    }
    // The first thing with an id that is on screen, and where it sits: after a
    // re-render the page is scrolled so that it sits there again, whatever
    // grew or shrank above it.
    function anchor() {
      for (const el of main.querySelectorAll('[id]')) {
        const r = el.getBoundingClientRect();
        if (r.bottom > 0 && (r.width || r.height)) return { id: el.id, top: r.top };
      }
      return null;
    }
    let drawn = false;
    const wasActive = new Set();

    // `seq`: a reload that started later wins, whichever answer comes first.
    // `lastText`: what was drawn; a protocol's new lines change the ETag but
    // mostly nothing on this page, and an unchanged answer is not drawn again.
    let seq = 0, lastText = null;
    async function load(force) {
      const mine = ++seq;
      let r, text;
      try {
        r = await fetch(`${base}/item/${id}`, { cache: 'no-store', headers: etag && !force ? { 'If-None-Match': etag } : {} });
        if (r.ok) text = await r.text();
      } catch (e) { if (mine === seq) say('the service does not answer', true); return; }
      if (mine !== seq) return;
      if (r.status === 304) { say(''); return; }
      if (!r.ok) { say('HTTP ' + r.status, true); if (r.status === 404) main.replaceChildren(h('p', {}, 'No such item. It may have been deleted.')); return; }
      etag = r.headers.get('ETag');
      say('');
      if (text === lastText && !force) return;
      lastText = text;
      view = JSON.parse(text);
      if (typing()) { pendingRender = true; return; }
      render();
    }
    document.addEventListener('focusout', (e) => {
      // Leaving a text box for a button: let the click land first, or the
      // re-render would replace the button under the pointer.
      const wait = e.relatedTarget && e.relatedTarget.tagName === 'BUTTON' ? 600 : 50;
      setTimeout(() => { if (pendingRender && !typing()) { pendingRender = false; render(); } }, wait);
    });

    async function save(path, body, what, draftKey) {
      say('saving…');
      try {
        const { __draft, ...payload } = body;  // __draft: what the box held when this was sent
        await api('PUT', `${base}/${path}`, payload);
        if (draftKey && drafts.get(draftKey) === __draft) drafts.delete(draftKey);
        say('saved ' + new Date().toLocaleTimeString()); etag = null; if (what !== 'quiet') load(true);
      }
      catch (e) {
        say('not saved: ' + e.message, true); toast('Not saved: ' + e.message);
        // Refused as outdated: show the newest text; the note stays in `drafts`.
        if (e.status === 409) { review.acted = false; etag = null; load(true); }
      }
    }

    function render() {
      const v = view, d = v.data, ans = v.answers || {};
      setTitle('waterrise - ' + v.repo.name + ' · ' + d.title);
      const state = v.kind === 'app' ? appRunWord(v.app_live)[0]
        : v.kind === 'note' || v.kind === 'report' ? d.state || 'finished' : v.folder;
      setCrumbs([{ text: v.repo.name, href: `/r/${slug}/` }, { text: v.id }], { kind: v.kind, state });
      setWorkPlan(slug, v);
      if (v.kind === 'report') return renderReport(v);
      const out = [back(`/r/${slug}/`)];
      out.push(h('h1', {}, d.title));
      if (d.summary) out.push(h('p', { class: 'lede' }, mdi(d.summary)));
      // The plan's reports, first after the summary (where, amos 2026-10-24):
      // every one of its own, broken and missing ones as such, never left out.
      if (v.kind === 'plan' && (v.reports || []).length) out.push(reportsBlock(v.reports));

      const probs = (v.problems || []);
      if (probs.length) {
        const errs = probs.filter(p => p.level === 'error');
        out.push(h('div', { class: 'problems' + (errs.length ? '' : ' warn') }, h('strong', {}, 'planning check'),
          h('ul', {}, probs.map(p => h('li', {}, (p.line ? `line ${p.line}: ` : '') + p.message)))));
      }

      const kv = [];
      for (const key of ['needs', 'context', 'related']) {
        // A decision's `context` is prose, shown on its card; only lists are references.
        if (Array.isArray(d[key]) && d[key].length) kv.push(h('div', { class: 'kv' }, key + ': ', ...refList(d[key])));
      }
      if ((d.touches || []).length) kv.push(h('div', { class: 'kv' }, 'touches: ', ...d.touches.map((x, i) => [i ? ', ' : '', h('code', {}, x)])));
      if (d.created) kv.push(h('div', { class: 'kv' }, `created ${d.created} · updated ${d.updated}`));
      if (kv.length) out.push(h('div', { class: 'kvs' }, kv));
      if (v.kind === 'plan' && (v.worktrees || []).length) out.push(worktreePicker(v));

      if (v.kind === 'plan' && v.plan_approval_required) out.push(planApproval(v));

      if (v.kind === 'app') out.push(...appAbout(d, v.app_live, appRunButtons(d, v.app_live)));
      if (d.why) out.push(h('h2', { class: 'reading' }, 'Why'), md(d.why, 'reading'));
      if (d.subject) out.push(h('h2', { class: 'reading' }, 'Subject'), md(d.subject, 'reading'));
      if (d.method) out.push(h('h2', { class: 'reading' }, 'Method'), md(d.method, 'reading'));
      if (d.scope && ((d.scope.in || []).length || (d.scope.out || []).length)) {
        out.push(h('h2', { class: 'reading' }, 'Scope'));
        if ((d.scope.in || []).length) out.push(h('h3', { class: 'reading' }, 'In'), h('ul', { class: 'reading' }, d.scope.in.map(x => h('li', {}, md(x)))));
        if ((d.scope.out || []).length) out.push(h('h3', { class: 'reading' }, 'Out'), h('ul', { class: 'reading' }, d.scope.out.map(x => h('li', {}, md(x)))));
      }
      if ((d.acceptance || []).length) out.push(h('h2', { class: 'reading' }, 'Acceptance'), h('ul', { class: 'reading' }, d.acceptance.map(x => h('li', {}, md(x)))));

      if ((d.section || []).length) {
        out.push(h('h2', { class: v.kind === 'note' ? '' : 'reading' }, v.kind === 'note' ? 'Sections' : 'Design'));
        d.section.forEach((s, i) => {
          const det = h('details', { class: 'section card' + (v.kind === 'note' ? '' : ' reading'), id: s.id || null },
            h('summary', {}, s.title), md(s.body), s.id ? comments(s.id) : null);
          out.push(fold(det, 'section:' + (s.id || i), v.kind === 'note'));
        });
      }

      const decisions = v.kind === 'decision' ? [Object.assign({}, d, { id: v.id })] : (d.decision || []);
      if (decisions.length) {
        const open = decisions.filter(x => !(x.resolved || []).length);
        out.push(v.kind === 'decision' ? h('h2', {}, 'The decision')
          : h('h2', {}, 'Decisions ', h('span', { class: 'h-meta' }, `${open.length} open of ${decisions.length}`)));
        for (const dec of decisions) out.push(decisionCard(dec, ans));
      }

      for (const ph of d.phase || []) {
        const steps = ph.step || [];
        const done = steps.filter(s => s.state === 'done' || s.state === 'dropped').length;
        const fin = steps.length && done === steps.length ? ' phase-done' : '';
        out.push(h('h2', { class: 'phase' + fin, id: ph.id }, ph.title, ' ', h('span', { class: 'h-meta mono' }, `${ph.id} · ${done}/${steps.length}`)));
        if (ph.goal) out.push(h('p', { class: 'goal' + fin }, ph.goal));
        const pc = comments(ph.id, true); if (fin) pc.classList.add('phase-done');
        out.push(pc);
        out.push(h('ul', { class: 'steps' + fin }, steps.map(s => stepCard(s, ans))));
      }

      if ((d.finding || []).length) {
        out.push(h('h2', {}, `Findings (${d.finding.filter(f => (f.state || 'open') === 'open').length} open)`));
        for (const f of d.finding) {
          out.push(h('div', { class: 'card', id: f.id },
            h('h3', {}, badge(f.severity, f.severity === 'critical' || f.severity === 'high' ? 'gate' : 'muted'), badge(f.state || 'open', (f.state || 'open') === 'open' ? 'open' : 'ok'), mdi(f.title)),
            h('div', { class: 'kv' }, f.id + (f.area ? ' · ' + f.area : '') + (f.to ? ' · to ' + f.to : '')),
            f.details ? md(f.details) : null,
            f.evidence ? fold(h('details', {}, h('summary', { class: 'small' }, 'Evidence'), md(f.evidence)), 'evidence:' + f.id, false) : null,
            f.reason ? h('p', { class: 'small muted' }, 'Reason: ' + f.reason) : null,
            comments(f.id)));
        }
      }

      if ((d.risk || []).length) {
        out.push(h('h2', { class: 'reading' }, 'Risks'), h('ul', { class: 'reading' }, d.risk.map(r => h('li', {}, md(r.what), r.mitigation ? h('div', { class: 'muted small' }, md(r.mitigation)) : null))));
      }
      if ((v.timeline || []).length) out.push(...timelineBlock(v));
      else if ((d.log || []).length) {
        out.push(h('h2', { class: 'reading' }, 'Log'), h('ul', { class: 'reading' }, d.log.map(l => h('li', {}, h('span', { class: 'mono small' }, l.on), ' ',
          l.step ? h('code', {}, l.step) : null, ' ', mdi(l.text), l.commit ? h('code', {}, ' ' + l.commit) : null))));
      }

      // A plan's whole-item comments are its chat, beside it; an app's are made
      // in the app (p-waaxaw s5-3); other items keep them here.
      if (v.kind === 'app') out.push(...appComments(v));
      else if (v.kind !== 'plan') out.push(h('h2', {}, 'Comments on the whole item'), comments('', true, true));
      // The to-do sits beside the article, and wraps under it when narrow.
      const at = drawn ? anchor() : null, y = window.scrollY;
      const oldAside = main.querySelector('.todo-aside'), asideTop = oldAside ? oldAside.scrollTop : 0;
      afterRender.length = 0;
      const aside = h('aside', { class: 'todo-aside' }, todoPanel(v));
      main.replaceChildren(h('article', { class: 'article' }, out), aside);
      aside.scrollTop = asideTop;
      for (const f of afterRender) f();
      if (drawn) {
        const t = at && document.getElementById(at.id);
        if (t) window.scrollBy(0, t.getBoundingClientRect().top - at.top);
        else window.scrollTo(window.scrollX, y);
      }
      drawn = true;
      if (review.el.open) drawReview();
      if (location.hash && !render.scrolled) {
        const want = decodeURIComponent(location.hash.slice(1));
        const t = document.getElementById(want) || (/^c-[a-z0-9]+-[a-z0-9]+$/.test(want) ? document.querySelector(`[data-legacy="${want}"]`) : null);
        if (t) reveal(t);
        render.scrolled = true;
      }
    }

    // A report (amos, 2026-11-29): its document fills the window, nothing
    // above it but the header. Its comments are in a sheet over the bottom,
    // opened from the bubble; a comment may be on an element the reader clicks
    // in the document. The frame's half is static/report-pick.js, which the
    // service puts at the end of the document; the two talk by postMessage
    // only, the frame having an opaque origin. The frame is made once: a
    // re-render (a new comment, the stream) must not reload the report, only
    // a new version of its document does.
    const rep = { stage: null, frame: null, src: null, sheet: null, bubble: null, hint: null,
                  open: false, picking: false, anchor: null, flash: null, showOnReady: null };
    const REPORT_DRAFT = 'report-comment';
    function toFrame(msg) { if (rep.frame && rep.frame.contentWindow) rep.frame.contentWindow.postMessage(msg, '*'); }
    function commentNo(c) { return String(c.id || '').replace(/^c/, ''); }
    function anchorLabel(a) {
      const t = a.text || '';
      return h('span', { class: 'anchor-label' }, h('code', {}, a.tag || 'element'), ' ', t ? '“' + (t.length > 70 ? t.slice(0, 67) + '…' : t) + '”' : '');
    }

    function renderReport(v) {
      document.body.dataset.view = 'report';
        if (!rep.stage || !main.contains(rep.stage)) {
        rep.frame = h('iframe', { class: 'report-frame', sandbox: 'allow-scripts', referrerpolicy: 'no-referrer' });
        rep.bubble = h('button', { class: 'report-bubble', 'aria-expanded': 'false', onclick: () => setSheet(!rep.open) });
        rep.sheet = h('section', { class: 'report-sheet', 'aria-label': 'Comments on this report', hidden: true });
        rep.hint = h('div', { class: 'report-hint', hidden: true }, h('span', {}, 'Click the element to comment on'),
          h('span', { class: 'muted' }, ' · Esc cancels'), h('button', { onclick: () => setPicking(false) }, 'Cancel'));
        rep.stage = h('div', { class: 'report-stage' }, rep.frame, rep.hint, rep.sheet, rep.bubble);
        main.replaceChildren(rep.stage);
        rep.src = null;
        // Opened at a thread (the extension's Comments view): that thread, in the sheet and the report.
        const at = /^#comment-(c\d+)$/.exec(location.hash);
        if (at) { rep.open = true; rep.flash = rep.showOnReady = at[1]; }
      }
      rep.frame.title = v.data.title;
      // A linked report names its file (p-ztka5f s2-4); in VS Code a click opens
      // it in the editor. One whose document is missing says so where the
      // report would be, and its threads stay readable in the sheet.
      const strip = [];
      if (v.linked) {
        const name = v.source || '';
        strip.push(badge('linked', 'open'), ' ', IN_VSCODE && v.source_path
          ? h('a', { href: '#', class: 'mono', title: 'Open the file in VS Code', onclick: (e) => { e.preventDefault(); window.parent.postMessage({ wr: 'open-file', path: v.source_path }, '*'); } }, name)
          : h('span', { class: 'mono', title: v.source_path || name }, name),
          h('span', { class: 'muted' }, ' · shown from disk; edit the file and reload'));
      }
      if (v.document_problem) strip.push(' ', badge(v.linked ? 'file missing' : 'document missing', 'warn'), ' ', h('span', {}, v.document_problem));
      if (!rep.info || !rep.stage.contains(rep.info)) { rep.info = h('div', { class: 'report-info small' }); rep.stage.prepend(rep.info); }
      rep.info.replaceChildren(...strip);
      rep.info.hidden = !strip.length;
      rep.stage.classList.toggle('has-info', !!strip.length);
      if (v.document_problem) {
        rep.frame.hidden = true;
        if (!rep.gone || !rep.stage.contains(rep.gone)) { rep.gone = h('div', { class: 'report-gone' }); rep.frame.after(rep.gone); }
        rep.gone.replaceChildren(h('h2', {}, v.data.title), h('p', {}, v.document_problem),
          h('p', { class: 'muted' }, 'Its comments are still here: open them with the button at the bottom right.'));
        rep.gone.hidden = false; rep.src = null;
      } else {
        rep.frame.hidden = false;
        if (rep.gone) rep.gone.hidden = true;
        if (rep.src !== v.document) { rep.src = v.document; rep.frame.src = v.document; }
      }
      drawReport(v);
    }

    function drawReport(v) {
      const list = (v.answers || {}).comments || [];
      const open = list.filter(c => !c.resolved).length;
      rep.bubble.replaceChildren(h('span', { class: 'glyph', 'aria-hidden': 'true' }, '💬'),
        ...(open ? [h('span', { class: 'count' }, String(open))] : []));
      rep.bubble.title = open ? `${open} open comment${open === 1 ? '' : 's'}` : 'Comments';
      rep.bubble.setAttribute('aria-label', rep.bubble.title);
      rep.bubble.setAttribute('aria-expanded', String(rep.open));
      rep.bubble.hidden = rep.picking || rep.open;
      rep.sheet.hidden = !rep.open || rep.picking;
      rep.hint.hidden = !rep.picking;
      drawSheet(v, list);
      toFrame({ wr: 'marks', marks: list.filter(c => c.anchor && c.anchor.selector).map(c => ({
        id: c.id, n: commentNo(c), open: !c.resolved,
        selector: c.anchor.selector, text: c.anchor.text || '', tag: c.anchor.tag || '' })) });
    }

    function anchorChip(c) {
      return c.anchor && c.anchor.selector
        ? h('button', { class: 'link anchor-chip', title: 'Show it in the report', onclick: () => toFrame({ wr: 'show', id: c.id }) }, anchorLabel(c.anchor))
        : h('span', { class: 'small muted' }, 'the whole report');
    }

    function drawSheet(v, list) {
      const top = rep.sheet.querySelector('.sheet-list');
      const was = top ? top.scrollTop : 0;
      const openOnes = list.filter(c => !c.resolved), done = list.filter(c => c.resolved);
      const one = c => threadEl(c, { target: anchorChip, flash: rep.flash });
      const items = h('div', { class: 'sheet-list' },
        list.length ? null : h('p', { class: 'muted small' }, 'No comments yet. Pick an element in the report, or comment on the whole of it.'),
        openOnes.map(one),
        done.length ? fold(h('details', { class: 'resolved-threads' }, h('summary', { class: 'small muted' }, `Resolved (${done.length})`), done.map(one)), 'report-handled', false) : null);
      const ta = draftBox(h('textarea', { rows: 2, placeholder: rep.anchor ? 'What about this element?' : 'A comment on the whole report' }), REPORT_DRAFT, '');
      const att = attachable(ta, REPORT_DRAFT);
      const send = async () => {
        if (!ta.value.trim() && !att.any()) return;
        const body = att.body({ on: '', text: ta.value });
        if (rep.anchor) body.anchor = rep.anchor;
        try {
          await api('POST', `${base}/comment/${v.id}`, body);
          // Out of the box first: a page being typed in is not redrawn.
          ta.value = ''; drafts.delete(REPORT_DRAFT); att.sent(); rep.anchor = null; ta.blur(); toast('Comment saved'); etag = null; load(true);
        } catch (e) { toast('Not saved: ' + e.message); }
      };
      ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
      const target = rep.anchor
        ? h('div', { class: 'sheet-target' }, h('span', { class: 'muted small' }, 'on '), anchorLabel(rep.anchor),
            h('button', { class: 'link small', onclick: () => { rep.anchor = null; drawReport(view); } }, 'whole report instead'))
        : h('div', { class: 'sheet-target muted small' }, 'on the whole report');
      rep.sheet.replaceChildren(
        h('header', { class: 'sheet-head' },
          h('h2', {}, 'Comments ', h('span', { class: 'h-meta' }, String(openOnes.length) + ' open')),
          h('button', { class: 'sheet-close', 'aria-label': 'Close the comments', title: 'Close (Esc)', onclick: () => setSheet(false) }, '×')),
        items,
        h('div', { class: 'sheet-compose' }, target, ta,
          h('div', { class: 'row' },
            h('button', { onclick: () => setPicking(true) }, rep.anchor ? 'Pick another element' : 'Pick an element'),
            att.button,
            h('span', { class: 'muted small grow' }, SEND_HINT),
            h('button', { class: 'primary', onclick: send }, 'Comment'))));
      const nl = rep.sheet.querySelector('.sheet-list');
      nl.scrollTop = was;
      if (rep.flash) {
        const el = nl.querySelector(`[data-comment="${CSS.escape(rep.flash)}"]`);
        if (el) { if (el.tagName === 'DETAILS') el.open = true; el.scrollIntoView({ block: 'nearest' }); setTimeout(() => el.classList.remove('flash'), 1600); }
        rep.flash = null;
      }
    }

    function setSheet(on) { rep.open = !!on; if (view) drawReport(view); }
    function setPicking(on) {
      rep.picking = !!on;
      toFrame({ wr: 'pick', on: rep.picking });
      if (view) drawReport(view);
      if (rep.picking) rep.frame.focus();
    }

    window.addEventListener('message', (e) => {
      if (!rep.frame || e.source !== rep.frame.contentWindow || !e.data || typeof e.data.wr !== 'string') return;
      const d = e.data;
      // The report's own scripts can post these too: a pick only fills the
      // box, nothing is sent until the reader writes and sends it.
      if (d.wr === 'ready') {
        if (view) drawReport(view);
        if (rep.picking) toFrame({ wr: 'pick', on: true });
        if (rep.showOnReady) { toFrame({ wr: 'show', id: rep.showOnReady }); rep.showOnReady = null; }
      }
      else if (d.wr === 'picked' && rep.picking && d.anchor && typeof d.anchor.selector === 'string') {
        rep.anchor = { selector: d.anchor.selector.slice(0, 600), text: String(d.anchor.text || '').slice(0, 200), tag: String(d.anchor.tag || '').slice(0, 24) };
        rep.picking = false; rep.open = true; drawReport(view);
        const ta = rep.sheet.querySelector('textarea'); if (ta) ta.focus();
      }
      else if (d.wr === 'pick-off') { rep.picking = false; drawReport(view); }
      else if (d.wr === 'mark' && typeof d.id === 'string') { rep.flash = d.id; rep.open = true; drawReport(view); }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || !rep.stage) return;
      if (rep.picking) setPicking(false);
      else if (rep.open && !typing()) setSheet(false);
    });

    // What the user has to do, and what is not done yet, in one place at the
    // top: nobody should have to read the whole plan to find their part.
    const WHAT = { decision: 'Answer', approval: 'Approve or disapprove', 'plan-approval': 'Approve the plan',
                   step: 'Do', disapproved: 'Disapproved' };
    function jump(local) {
      return (e) => {
        e.preventDefault();
        if (staleApproval(view, local)) return openReview();
        const t = document.getElementById(local || 'plan-approval');
        if (!t) return;
        if (t.tagName === 'DETAILS') t.open = true;
        t.scrollIntoView({ behavior: 'smooth', block: 'center' });
        t.classList.remove('flash'); void t.offsetWidth; t.classList.add('flash');
      };
    }
    // A reference (in `needs`, `context`, `related`, "waits on") as a link: a
    // step, phase or decision of this item jumps there, and Back returns to
    // where the reader was; `p-…` or `p-…/s1-2` opens that item at that place.
    const ITEM_ID = /^[pdrnha]-[0-9a-hjkmnp-tv-z]{6}$/;
    function refTarget(local) {
      const d = view.data || {};
      for (const ph of d.phase || []) {
        const steps = ph.step || [];
        if (ph.id === local) return { title: ph.title, done: steps.length > 0 && steps.every(s => s.state === 'done' || s.state === 'dropped') };
        const s = steps.find(x => x.id === local);
        if (s) return { title: s.title, done: s.state === 'done' || s.state === 'dropped', state: s.state || 'open' };
      }
      const dec = (d.decision || []).find(x => x.id === local);
      if (dec) return { title: dec.question, done: (dec.resolved || []).length > 0 };
      return null;
    }
    function reveal(t) {
      for (let p = t.parentElement; p; p = p.parentElement) if (p.tagName === 'DETAILS') p.open = true;
      if (t.tagName === 'DETAILS') t.open = true;
      t.scrollIntoView({ behavior: 'smooth', block: 'center' });
      t.classList.remove('flash'); void t.offsetWidth; t.classList.add('flash');
    }
    function goTo(local) {
      return (e) => {
        const t = document.getElementById(local);
        if (!t) return;                   // not on the page: the browser's own way
        e.preventDefault();
        // Where the reader is, kept on the entry they leave: Back returns there.
        history.replaceState(Object.assign({}, history.state, { y: window.scrollY }), '');
        history.pushState({ at: local }, '', '#' + local);
        reveal(t);
      };
    }
    window.addEventListener('popstate', (e) => {
      const st = e.state || {};
      if (typeof st.y === 'number') window.scrollTo({ top: st.y, behavior: 'smooth' });
      else if (st.at && document.getElementById(st.at)) reveal(document.getElementById(st.at));
    });
    function refLink(ref) {
      ref = String(ref);
      const cut = ref.indexOf('/');
      const head = cut < 0 ? ref : ref.slice(0, cut), rest = cut < 0 ? '' : ref.slice(cut + 1);
      if (ITEM_ID.test(head) && head !== view.id) {
        return h('a', { class: 'ref mono', href: `/r/${slug}/i/${head}` + (rest ? '#' + encodeURIComponent(rest) : ''), title: 'open ' + ref }, ref);
      }
      const local = ITEM_ID.test(head) ? rest : ref;
      const t = local ? refTarget(local) : null;
      if (!t) return h('code', {}, ref);
      return h('a', { class: 'ref mono' + (t.done ? ' ref-done' : ''), href: '#' + local, onclick: goTo(local),
                      title: (t.title || local) + (t.state ? ` (${t.state})` : t.done ? ' (done)' : '') }, ref);
    }
    function refList(refs) { return refs.map((x, i) => [i ? ', ' : '', refLink(x)]); }

    function todoPanel(v) {
      const s = v.summary, user = v.user || 'you';
      const now = s.for_user || [];
      const open = s.open || [];
      const later = open.filter(x => x.by === 'user' && !x.ready && !x.ticked);
      const panel = h('section', { class: 'todo card', id: 'todo' });
      if (v.kind === 'plan' && v.folder !== 'done') panel.append(pauseRow(v), executionRow(v));
      panel.append(h('h2', {}, now.length ? `For you now (${now.length})` : 'Nothing waits on you right now'));
      if (now.length) {
        panel.append(h('ul', { class: 'todo-list' }, now.map(x => h('li', {},
          h('a', { class: 'todo-now', href: '#' + (x.local || 'plan-approval'), onclick: jump(x.local) },
            h('span', { class: 'todo-what' }, badge(WHAT[x.what] || x.what, x.what === 'step' ? 'user' : x.what === 'decision' ? 'open' : 'gate'),
              x.local ? h('span', { class: 'id' }, x.local) : null),
            mdi(x.text))))));
      }
      if (later.length) {
        panel.append(h('h3', {}, `Coming up for you (${later.length})`),
          h('ul', { class: 'todo-list' }, later.map(x => h('li', {},
            h('a', { href: '#' + x.id, onclick: jump(x.id) }, h('span', { class: 'mono small' }, x.id)), ' ', mdi(x.title),
            h('span', { class: 'muted small' }, ' — waits on ', ...refList(x.waiting_on))))));
      }
      if ((v.data.phase || []).length) panel.append(progress(v));
      if (v.kind === 'plan') panel.append(chatPanel(v));
      else if (s.steps.total && !open.length) panel.append(h('p', { class: 'muted' }, 'Every step is done or dropped.'));
      return panel;
    }

    // Progress beside the plan (p-pw7ft8 s7-1): each phase with done/total and a
    // bar, its steps with their state and a link to each, the active one marked.
    // Folded at phone width, where the panel sits above the plan.
    function progress(v) {
      const open = new Map((v.summary.open || []).map(x => [x.id, x]));
      const phases = v.data.phase || [];
      let done = 0, total = 0;
      const groups = phases.map(ph => {
        const steps = ph.step || [];
        const fin = steps.filter(s => s.state === 'done' || s.state === 'dropped').length;
        done += fin; total += steps.length;
        const active = steps.some(s => s.state === 'active');
        const det = h('details', { class: 'prog-phase' + (active ? ' has-active' : '') + (fin === steps.length ? ' finished' : '') },
          h('summary', {},
            h('span', { class: 'prog-title' }, h('span', { class: 'mono small muted' }, ph.id + ' '), mdi(ph.title)),
            h('span', { class: 'prog-count mono small' }, `${fin}/${steps.length}`),
            h('span', { class: 'prog-bar', 'aria-hidden': 'true' },
              h('span', { style: `width:${steps.length ? Math.round(100 * fin / steps.length) : 0}%` }))),
          h('ul', { class: 'prog-steps' }, steps.map(s => {
            const o = open.get(s.id) || {};
            const state = o.ticked && s.state !== 'done' ? 'ticked' : (s.state || 'open');
            return h('li', { class: 'prog-step ' + state },
              h('span', { class: 'prog-dot', title: state, 'aria-label': state }),
              h('a', { href: '#' + s.id, onclick: jump(s.id) }, h('span', { class: 'mono small' }, s.id), ' ', mdi(s.title)),
              s.state === 'active' ? badge('active', 'open') : null,
              s.by === 'user' && s.state !== 'done' && s.state !== 'dropped' ? badge('yours', 'user') : null);
          })));
        // Open what is being worked on and what is next; finished phases stay folded.
        // After that the reader's folds stand; only a phase that starts opens itself.
        const key = 'progress:' + ph.id;
        if (active && !wasActive.has(ph.id)) folds.delete(key);
        if (active) wasActive.add(ph.id); else wasActive.delete(ph.id);
        return fold(det, key, active || (fin < steps.length && !phases.some(x => (x.step || []).some(s => s.state === 'active'))));
      });
      const wrap = h('details', { class: 'prog', id: 'wr-progress' },
        h('summary', {}, h('h3', {}, 'Progress ', h('span', { class: 'mono small muted' }, `${done}/${total} steps`))),
        ...groups);
      return fold(wrap, 'progress', !window.matchMedia('(max-width: 900px)').matches);
    }

    // The chat beside a plan (p-pw7ft8, decision `chat`): its whole-plan comments
    // as a conversation, the agent's replies and what it did under each. The
    // agent reads it while it works the plan with /waterrise-work-plan.
    function localTime(s) {
      const d = new Date(s || '');
      return isNaN(d) ? (s || '') : d.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
    }

    function chatPanel(v) {
      const list = ((v.answers || {}).comments || []).filter(c => !c.on);
      const open = list.filter(c => !c.resolved), done = list.filter(c => c.resolved);
      // Older, resolved threads first, folded; the open ones under them, newest last.
      const log = h('div', { class: 'chat-log' },
        done.length ? fold(h('details', { class: 'resolved-threads' }, h('summary', { class: 'small muted' }, `Resolved (${done.length})`), done.map(c => threadEl(c))), 'chat-resolved', false) : null,
        open.map(c => threadEl(c)));
      const key = 'chat:' + v.id;
      const ta = draftBox(h('textarea', { rows: 2, placeholder: 'Ask the agent to change the plan, or ask it something…' }), key, '');
      const att = attachable(ta, key);
      const send = async () => {
        if (!ta.value.trim() && !att.any()) return;
        try { await api('POST', `${base}/comment/${v.id}`, att.body({ on: '', text: ta.value })); ta.value = ''; drafts.delete(key); att.sent(); ta.blur(); etag = null; load(true); }
        catch (e) { toast('Not sent: ' + e.message); }
      };
      ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
      const box = h('section', { class: 'chat', id: 'wr-chat' },
        h('h3', {}, 'Chat with the agent'),
        list.length ? log : h('p', { class: 'muted small' }, 'Ask for a change to this plan. The agent answers while it works the plan with /waterrise-work-plan.'),
        ta, h('div', { class: 'row chat-send' }, att.button, h('span', { class: 'muted small grow' }, SEND_HINT), h('button', { class: 'primary', onclick: send }, 'Send')));
      // At the newest message, unless the reader scrolled up to read.
      requestAnimationFrame(keepScroll(log, 'chat', true));
      return box;
    }

    // Pause and Continue (p-pw7ft8, decision `pause`): the agent working the plan
    // finishes the step it is on, then waits until the plan is continued.
    function pauseButton(v) {
      const paused = Boolean(v.summary.paused);
      return h('button', { class: 'pause-btn' + (paused ? ' primary' : ''), title: paused ? 'Let the agent carry on' : 'The agent finishes the step it is on, then waits',
        onclick: async () => {
          try { await api('PUT', `${base}/pause/${v.id}`, { paused: !paused }); } catch (e) { toast(e.message); }
          load(true);
        } }, paused ? '▶ Continue' : '⏸ Pause');
    }

    function pauseRow(v) {
      const p = v.summary.paused;
      const s = v.stopped;
      if (s && s.state === 'saved' && !p) {
        return h('div', { class: 'pause-row stopped' }, h('div', {}, badge('stopped', 'warn'), ' ',
          h('span', { class: 'small' }, `${new Date(s.saved * 1000).toLocaleString()}: ${s.note} Start the plan again to resume it.`)));
      }
      if (p) {
        return h('div', { class: 'pause-row paused' },
          h('div', {}, badge('paused', 'warn'), ' ',
            h('span', { class: 'small' }, `since ${new Date(p.at).toLocaleString()}. The agent finishes the step it is on, then waits.`)),
          pauseButton(v));
      }
      return h('div', { class: 'pause-row' },
        h('span', { class: 'muted small' }, 'The agent working this plan carries on until you pause it.'),
        pauseButton(v));
    }

    // How the plan is worked (amos, 2026-12-24; state.execution): more agents at
    // once, and where its tests run. The agent reads both before every step.
    function executionRow(v) {
      const e = v.summary.execution || {};
      const set = async (change) => {
        try { await api('PUT', `${base}/execution/${v.id}`, change); } catch (err) { toast(err.message); }
        load(true);
      };
      const vm = e.run_on === 'spawn-vm';
      const place = (value, text, title) => h('button', { type: 'button', 'data-run-on': value, title, 'aria-pressed': String((e.run_on || 'local') === value),
        onclick: () => { if ((e.run_on || 'local') !== value) set({ run_on: value }); } }, text);
      return h('div', { class: 'execution', id: 'execution' },
        h('label', { class: 'exec-parallel' },
          h('input', { type: 'checkbox', id: 'exec-parallel', checked: e.parallel === true, onchange: ev => set({ parallel: ev.target.checked }) }),
          h('span', {}, 'More agents in parallel',
            h('span', { class: 'muted small' }, 'The agent hands independent work to agents in the background.'))),
        h('div', { class: 'exec-place', role: 'group', 'aria-label': 'Where builds and tests run' },
          h('span', {}, 'Builds and tests run on',
            h('span', { class: 'muted small' }, vm ? 'Only the agents and their edits stay on this machine.' : 'Everything runs on this machine.')),
          h('span', { class: 'exec-switch' }, place('local', 'This machine', 'Build and test here'),
            place('spawn-vm', 'Spawn VM', 'Rent a VM with spawn-vm for every build and test; only the agents and their edits stay here'))));
    }

    function planApproval(v) {
      const pa = v.plan_approval || { status: 'none' };
      const box = h('div', { class: 'gatebox card ' + (pa.status === 'approved' ? 'approved' : pa.status === 'disapproved' ? 'disapproved' : ''), id: 'plan-approval' });
      const tag = pa.status === 'approved' ? badge('approved', 'ok') : pa.status === 'disapproved' ? badge('disapproved', 'gate') : badge('gate', 'gate');
      box.append(h('div', { class: 'box-head' }, h('h3', {}, 'The plan as a whole'), tag));
      box.append(h('p', { class: 'status' }, statusText(pa, 'these phases and steps')));
      if (pa.status === 'stale') box.append(reviewButton());
      else box.append(approveRow(pa, 'approval/' + v.id, 'Approve plan'));
      return box;
    }

    function statusText(a, what) {
      if (a.status === 'approved') return `You approved ${what} at ${a.at}.` + (a.note ? ` Note: ${a.note}` : '');
      if (a.status === 'disapproved') return `You disapproved ${what} at ${a.at}.` + (a.note ? ` Note: ${a.note}` : '');
      if (a.status === 'stale') {
        const c = a.changes || {};
        return `You ${a.verdict} ${what} at ${a.at}. ` + (c.available ? `Since then: ${c.summary}.` : `It has changed since. ${c.summary || ''}.`);
      }
      return `Not approved yet.`;
    }

    function approveRow(a, path, label) {
      const key = 'note:' + path;
      const note = draftBox(h('input', { type: 'text', placeholder: 'A note for the agent (say why when you disapprove)' }), key, a.note);
      const verdict = (a.status === 'approved' || a.status === 'disapproved') ? a.status : null;
      const hint = h('div', { class: 'kv' }, verdict ? 'The note saves as you type.' : 'The note is sent with Approve or Disapprove.');
      // `sha256`: the text this answer is about; the service refuses it if that has changed.
      const send = (v) => { const body = { verdict: v, note: note.value, sha256: a.current, __draft: note.value }; save(path, body, undefined, key); };
      if (verdict) {
        let t = null;
        note.addEventListener('input', () => { clearTimeout(t); say('typing…'); t = setTimeout(() => {
          save(path, { verdict, note: note.value, sha256: a.current, __draft: note.value }, 'quiet', key); }, 600); });
      }
      const row = h('div', { class: 'row' },
        h('button', { class: 'approve' + (a.status === 'approved' ? ' on' : ''), onclick: () => send('approved') }, a.status === 'approved' ? 'Approved' : (label || 'Approve')),
        h('button', { class: 'disapprove' + (a.status === 'disapproved' ? ' on' : ''), onclick: () => send('disapproved') }, a.status === 'disapproved' ? 'Disapproved' : 'Disapprove'),
        (a.status !== 'none') ? h('button', { class: 'link', onclick: () => save(path, { verdict: null }, undefined, key) }, 'withdraw') : null);
      return h('div', {}, note, hint, row);
    }

    function decisionCard(dec, ans) {
      const local = dec.id;
      const a = (ans.decisions || {})[local] || { selected: [], text: '' };
      const resolved = (dec.resolved || []).length > 0;
      const recs = Array.isArray(dec.recommend) ? dec.recommend : (dec.recommend ? [dec.recommend] : []);
      const answered = (a.selected || []).length || (a.text || '').trim();
      const card = h('section', { class: 'card' + (resolved ? ' resolved' : answered ? ' is-answered' : ''), id: local });
      card.append(h('div', { class: 'card-top' }, resolved ? badge('resolved', 'ok') : answered ? badge('answered', 'ok') : badge('open', 'open'),
        h('span', { class: 'id' }, local)), h('h3', {}, mdi(dec.question)));
      if (dec.context) card.append(md(dec.context, 'context'));
      if (dec.as_of) card.append(h('div', { class: 'kv' }, 'as checked on ' + dec.as_of));
      const fs = h('fieldset', { disabled: resolved || null });
      const type = dec.multiple ? 'checkbox' : 'radio';
      const inputs = [];
      for (const o of dec.option || []) {
        const inp = h('input', { type, name: 'd-' + local, value: o.id });
        inp.checked = (resolved ? dec.resolved : (a.selected || [])).includes(o.id);
        inputs.push(inp);
        fs.append(h('label', { class: 'opt' }, inp, h('span', {}, mdi(o.label),
          recs.includes(o.id) ? h('span', { class: 'rec' }, '★ recommended') : null,
          o.hint ? h('span', { class: 'hint' }, mdi(o.hint)) : null)));
      }
      let ta = null;
      if (dec.own_answer !== false) {
        ta = draftBox(h('textarea', { 'aria-label': 'Your own answer or a note', placeholder: 'Or write your own answer, or add a note' }), 'decision:' + local, a.text);
        fs.append(ta);
      }
      const push = (quiet) => save(`decision/${v_id()}/${local}`, { selected: inputs.filter(i => i.checked).map(i => i.value), text: ta ? ta.value : '', __draft: ta ? ta.value : '' }, quiet, 'decision:' + local);
      inputs.forEach(i => i.addEventListener('change', () => push()));
      if (ta) { let t = null; ta.addEventListener('input', () => { clearTimeout(t); say('typing…'); t = setTimeout(() => push('quiet'), 500); }); }
      card.append(fs);
      if (dec.because) card.append(h('p', { class: 'small muted' }, 'Recommended because: ', mdi(dec.because)));
      if (resolved) card.append(h('div', { class: 'gatebox approved' }, h('strong', {}, 'Outcome'), ' ', dec.resolved_on ? h('span', { class: 'muted small' }, dec.resolved_on) : null, md(dec.outcome || '')));
      if (a.at && !resolved) card.append(h('div', { class: 'kv' }, 'your answer, saved ' + a.at + (a.source ? ' (carried over from ' + a.source + ')' : '')));
      card.append(comments(local));
      return card;
    }

    function v_id() { return view.id; }

    function reportsBlock(reports) {
      const how = { about: 'about this plan', step: 'about a step', named: 'named by this plan' };
      const rows = reports.map(r => {
        if (r.missing) {
          return h('li', { class: 'report-row missing' }, h('code', {}, r.id),
            badge('missing', 'warn'), h('div', { class: 'muted small' }, `${r.named_in} names it, but there is no such report`));
        }
        const title = r.broken ? h('span', {}, r.title || r.file) : h('a', { href: `/r/${slug}/i/${r.id}` }, mdi(r.title));
        const meta = [r.links.map(l => l === 'step' ? `about ${r.step}` : how[l]).join(', ')];
        if (r.linked) meta.push('linked to ' + (r.source || '?'));
        if (r.updated) meta.push(String(r.updated));
        return h('li', { class: 'report-row' + (r.broken ? ' broken' : '') }, title, ' ',
          r.broken ? badge('cannot be read', 'warn') : r.state === 'draft' ? badge('draft', 'muted') : null,
          !r.broken && r.linked ? badge('linked', 'open') : null,
          !r.broken && r.document_problem ? badge(r.linked ? 'file missing' : 'document missing', 'warn') : null,
          r.step ? h('a', { class: 'small', href: '#' + r.step }, ' ', r.step) : null,
          h('div', { class: 'muted small' }, meta.join(' · ')),
          r.broken ? h('div', { class: 'small' }, `${r.file}: ${r.problem}`) : r.summary ? h('div', { class: 'muted small' }, mdi(r.summary)) : null,
          !r.broken && r.document_problem ? h('div', { class: 'small' }, r.document_problem) : null);
      });
      return h('section', { class: 'reports-block card', id: 'reports' },
        h('h2', {}, 'Reports ', h('span', { class: 'h-meta' }, String(reports.length))), h('ul', { class: 'reports' }, rows));
    }

    // The steps whose protocol is open: kept across re-renders, so an open one
    // follows the agent's new entries as the page reloads. An active step's
    // opens by itself (decision `logs`: live) unless the user closed it.
    const openProtocols = new Set();
    const closedProtocols = new Set();
    // Each protocol's text as last loaded: a re-render shows it at once, at its
    // full height, instead of a "loading…" line that makes the page jump.
    const protocolText = new Map();

    // The plan's timeline (decision `logs`): its [[log]] and every step's notes,
    // newest first, as the service merges them.
    function timelineBlock(v) {
      const rows = v.timeline.map(r => h('li', { class: 'tl-row tl-' + r.kind },
        h('div', { class: 'tl-head' },
          h('span', { class: 'mono small muted' }, r.kind === 'log' ? r.day : r.at.slice(0, 16)),
          r.step ? h('a', { class: 'mono small', href: '#' + r.step, onclick: jump(r.step) }, r.step) : null,
          badge(r.kind === 'log' ? 'log' : 'note', r.kind === 'log' ? 'ok' : 'muted'),
          r.commit ? h('code', { class: 'small' }, r.commit) : null),
        md(r.text)));
      const more = v.timeline_older ? h('p', { class: 'muted small' },
        `and ${v.timeline_older} older; each step's protocol has them all.`) : null;
      return [h('h2', { class: 'reading', id: 'wr-timeline' }, 'Timeline ',
                h('span', { class: 'h-meta' }, 'the log and every note, newest first')),
              h('ul', { class: 'timeline' }, rows), more];
    }

    // A user step's command, with ▶ Run (p-ztka5f s1-7, decision `run-where`):
    // the service runs it in the plan's checkout, its output in the step's
    // protocol below, live. Asked once more before it runs; the request carries
    // the step's hash, so only the command shown here can run.
    const runAsk = new Set();
    function stepRun(s) {
      const r = s.by === 'user' && typeof s.run === 'string' && (view.runs || {})[s.id];
      if (!r) return null;
      const url = `${base}/run/${view.id}/${s.id}`;
      const go = async (method, body) => {
        try { await api(method, url, body); runAsk.delete(s.id); etag = null; load(true); }
        catch (e) { toast((method === 'DELETE' ? 'Not stopped: ' : 'Not started: ') + e.message); runAsk.delete(s.id); load(true); }
      };
      let actions;
      if (r.running) {
        actions = [h('span', { class: 'run-state' }, h('span', { class: 'working-dot', 'aria-hidden': 'true' }), 'running: its output is in the protocol below'),
          h('button', { onclick: () => go('DELETE') }, '■ Stop')];
      } else if (runAsk.has(s.id)) {
        actions = [h('span', { class: 'small' }, 'Run this command now, on this machine?'),
          h('button', { class: 'primary', onclick: () => go('POST', { sha256: r.sha256 }) }, 'Run it'),
          h('button', { onclick: () => { runAsk.delete(s.id); render(); } }, 'Cancel')];
      } else {
        actions = [h('button', { class: 'primary run-btn', onclick: () => { runAsk.add(s.id); render(); } }, '▶ Run'),
          h('span', { class: 'muted small' }, 'or copy it and run it yourself. Tick the step once it worked.')];
      }
      return h('div', { class: 'step-run' }, md('```sh\n' + s.run + '\n```'), h('div', { class: 'row' }, actions));
    }

    function stepProtocol(s) {
      const p = (view.protocols || {})[s.id];
      if (!p) return null;
      const body = h('div', { class: 'protocol-body' }, protocolText.has(s.id) ? md(protocolText.get(s.id), 'protocol-text')
        : h('p', { class: 'muted small' }, 'loading…'));
      const when = p.last ? ', last at ' + p.last.slice(11, 16) : '';
      const det = h('details', { class: 'protocol' },
        h('summary', { class: 'small' }, `Protocol (${p.entries} ${p.entries === 1 ? 'entry' : 'entries'}${when})`), body);
      const live = s.state === 'active' || !!((view.runs || {})[s.id] || {}).running;
      if (live) { det.classList.add('protocol-live'); body.classList.add('following'); }
      // Following: stay at the newest line, unless the reader scrolled up.
      const place = keepScroll(body, 'protocol:' + s.id, live);
      async function fill() {
        try {
          const r = await api('GET', `/api/r/${slug}/protocol/${view.id}/${s.id}`);
          if (r.text === protocolText.get(s.id)) return;
          protocolText.set(s.id, r.text);
          body.replaceChildren(md(r.text, 'protocol-text'));
        } catch (e) { protocolText.delete(s.id); body.replaceChildren(h('p', { class: 'small' }, 'cannot load the protocol: ' + e.message)); }
        place();
      }
      det.addEventListener('toggle', () => {
        if (det.open) { openProtocols.add(s.id); closedProtocols.delete(s.id); fill(); }
        else { openProtocols.delete(s.id); if (live) closedProtocols.add(s.id); }
      });
      if (live && !closedProtocols.has(s.id)) openProtocols.add(s.id);
      if (openProtocols.has(s.id)) { det.open = true; fill(); }
      return det;
    }

    function stepReports(s) {
      // A report about this step, also at the step it is about.
      const mine = (view.reports || []).filter(r => r.step === s.id && !r.missing);
      if (!mine.length) return null;
      return h('div', { class: 'kv step-reports' }, 'reports: ', ...mine.map((r, i) => [i ? ', ' : '',
        r.broken ? h('span', {}, r.title || r.file, ' ', badge('cannot be read', 'warn'))
          : h('a', { href: `/r/${slug}/i/${r.id}` }, mdi(r.title))]));
    }

    function stepCard(s, ans) {
      const state = s.state || 'open';
      const tick = (ans.steps || {})[s.id];
      const li = h('li', { class: 'step ' + state, id: s.id });
      const head = h('div', { class: 'head' });
      // Every step gets a real checkbox. The user ticks their own; the agent's
      // are set in the file, so theirs only show the state (active: half-filled).
      const mine = s.by === 'user' && state !== 'dropped';
      const cb = h('input', { type: 'checkbox', class: 'stepbox', 'aria-label': mine ? 'done' : `${state} (set by the agent in the file)`,
                              title: mine ? 'Tick when you have done it' : `${state}: the agent sets this in the file` });
      cb.checked = state === 'done' || (mine && tick && tick.state === 'done');
      cb.indeterminate = state === 'active';
      if (mine) cb.addEventListener('change', () => save(`step/${view.id}/${s.id}`, { state: cb.checked ? 'done' : 'open' }));
      else {
        // Not `disabled`: that greys a done step out. A click just does nothing.
        cb.setAttribute('aria-readonly', 'true');
        cb.addEventListener('click', e => e.preventDefault());
        cb.classList.add('readonly');
      }
      head.append(cb);
      head.append(h('span', { class: 't' }, mdi(s.title)),
        h('span', { class: 'badges' }, badge(s.by, s.by), s.gate ? badge('gate', 'gate') : null,
          state !== 'open' ? badge(state, state === 'done' ? 'ok' : state === 'blocked' ? 'warn' : 'muted') : null,
          h('span', { class: 'mono small muted' }, s.id)));
      li.append(head);
      if (tick && tick.state === 'done' && state !== 'done') li.append(h('div', { class: 'kv' }, 'done in the page; not yet in the file'));
      const meta = [];
      if ((s.needs || []).length) meta.push(['needs ', ...refList(s.needs)]);
      if (s.commit) meta.push('commit ' + s.commit);
      if (meta.length) li.append(h('div', { class: 'kv' }, meta.map((m, i) => [i ? ' · ' : '', m])));
      if (s.reason) li.append(h('div', { class: 'small' }, h('strong', {}, state + ': '), s.reason));
      const proto = (view.protocols || {})[s.id];
      if (state === 'active' && proto && proto.last_note) {
        // What the agent is doing now, in its own last note.
        li.append(h('div', { class: 'kv now' }, h('strong', {}, 'now: '), mdi(proto.last_note.split('\n')[0])));
      }
      if (s.details) li.append(md(s.details, 'small'));
      const runEl = stepRun(s);
      if (runEl) li.append(runEl);
      if (s.done_when) li.append(h('div', { class: 'small muted' }, 'Done when: ', mdi(s.done_when)));
      const reps = stepReports(s);
      if (reps) li.append(reps);
      const protoEl = stepProtocol(s);
      if (protoEl) li.append(protoEl);
      if (s.gate) {
        const a = (view.approvals || {})[s.id] || { status: 'none' };
        const box = h('div', { class: 'gatebox ' + (a.status === 'approved' ? 'approved' : a.status === 'disapproved' ? 'disapproved' : '') });
        const finished = state === 'done' || state === 'dropped';
        // A done step never answered was done without approval: say so.
        const lead = state === 'done' && a.status === 'none' ? 'Done without your approval. ' : 'Needs your approval before it starts. ';
        box.append(h('div', { class: 'small' }, h('strong', {}, lead), statusText(a, 'this step')));
        // A done step whose text changed after its approval is reviewed too, and
        // one never answered is approved afterwards: check asks for that answer,
        // and nothing else could give it.
        if (a.status === 'stale' && state !== 'dropped') box.append(reviewButton());
        else if (!finished || (state === 'done' && a.status === 'none')) box.append(approveRow(a, `approval/${view.id}/${s.id}`));
        li.append(box);
      }
      li.append(comments(s.id));
      return li;
    }

    // ---- reviewing what changed since an answer -------------------------- //

    // In the popup, not on the page: the difference can be longer than the plan
    // is worth scrolling past, and an answer should pass through it. A <dialog>
    // outside `main`, which render() replaces whenever the file changes.
    const review = { el: document.getElementById('review'), seen: '', changed: false, answered: false, acted: false };
    const LAYOUT_KEY = 'planning-review-layout';
    function reviewLayout() {
      try { return localStorage.getItem(LAYOUT_KEY) === 'sides' ? 'sides' : 'inline'; } catch (e) { return 'inline'; }
    }
    function setReviewLayout(value) {
      try { localStorage.setItem(LAYOUT_KEY, value); } catch (e) { /* private window */ }
      drawReview();
    }
    // A dropped step needs no answer; a done one does when it changed since.
    function isReviewable(s) { return s && s.state !== 'dropped'; }
    function allSteps(v) { return (v.data.phase || []).flatMap(ph => ph.step || []); }
    function staleSteps(v) {
      return allSteps(v).filter(s => s.gate && isReviewable(s) && ((v.approvals || {})[s.id] || {}).status === 'stale');
    }
    function stalePlan(v) { return (v.plan_approval || {}).status === 'stale' ? v.plan_approval : null; }
    function staleApproval(v, local) {
      if (!v) return false;
      if (!local) return Boolean(stalePlan(v));
      return staleSteps(v).some(s => s.id === local);
    }
    // What the reader has in front of them: when this changes, the text did.
    function reviewFingerprint(v) {
      const pa = stalePlan(v);
      return JSON.stringify([pa ? pa.current : '', staleSteps(v).map(s => [s.id, v.approvals[s.id].current])]);
    }
    function reviewButton() {
      return h('div', { class: 'row' }, h('button', { class: 'primary', onclick: openReview }, 'Review changes'));
    }
    function openReview() {
      review.seen = reviewFingerprint(view);
      review.changed = false; review.answered = false; review.acted = false;
      drawReview();
      if (!review.el.open) review.el.showModal();
      document.documentElement.classList.add('modal-open');
      const body = review.el.querySelector('.review-body');
      if (body) { body.scrollTop = 0; body.focus(); }
    }
    review.el.addEventListener('close', () => document.documentElement.classList.remove('modal-open'));
    // A click on the backdrop lands on the dialog itself.
    review.el.addEventListener('click', e => { if (e.target === review.el) review.el.close(); });

    const FIELD_NAMES = { title: 'Title', goal: 'Goal', details: 'Details', done_when: 'Done when', by: 'Who does it',
                          gate: 'Gate', needs: 'Needs', state: 'State' };
    function shortValue(x) {
      if (x === null || x === undefined || x === '') return '(none)';
      if (x === true) return 'yes';
      if (x === false) return 'no';
      return Array.isArray(x) ? (x.length ? x.join(', ') : '(none)') : String(x);
    }
    function proseChange(prose) {
      const sides = reviewLayout() === 'sides';
      const pane = (label, nodes) => h('div', { class: 'rv-pane' }, h('div', { class: 'rv-label' }, label), h('div', { class: 'rv-text' }, ...nodes));
      const part = (kind, text) => kind === 'del' ? h('del', {}, text) : kind === 'add' ? h('ins', {}, text) : document.createTextNode(text);
      if (prose.rewritten) {
        return h('div', { class: 'rv-sides' + (sides ? ' two' : '') },
          pane('Before', [h('del', {}, prose.old)]), pane('After', [h('ins', {}, prose.new)]));
      }
      if (!sides) return h('div', { class: 'rv-text' }, ...prose.runs.map(([k, x]) => part(k, x)));
      return h('div', { class: 'rv-sides two' },
        pane('Before', prose.runs.filter(([k]) => k !== 'add').map(([k, x]) => part(k, x))),
        pane('After', prose.runs.filter(([k]) => k !== 'del').map(([k, x]) => part(k, x))));
    }
    function fieldChange(f) {
      const name = FIELD_NAMES[f.field] || f.field;
      if (f.prose) return h('div', { class: 'rv-field' }, h('div', { class: 'rv-name' }, name), proseChange(f.prose));
      return h('div', { class: 'rv-field' }, h('div', { class: 'rv-name' }, name),
        h('div', { class: 'rv-text' }, h('del', {}, shortValue(f.old)), ' → ', h('ins', {}, shortValue(f.new))));
    }
    // A whole step, for one that was added or removed, or when no earlier text was kept.
    function wholeStep(s) {
      const shown = ['details', 'done_when', 'by', 'gate', 'needs'].filter(k => s[k] !== undefined && s[k] !== null && !(k === 'gate' && !s[k]) && !(Array.isArray(s[k]) && !s[k].length));
      return shown.map(k => h('div', { class: 'rv-field' }, h('div', { class: 'rv-name' }, FIELD_NAMES[k] || k), h('div', { class: 'rv-text' }, shortValue(s[k]))));
    }
    function stepHead(id, title, tags) {
      return h('div', { class: 'rv-step-head' }, h('span', { class: 'id' }, id), h('span', { class: 'rv-step-title' }, title || ''), ...tags);
    }
    const STATUS_BADGE = { added: 'ok', removed: 'gate', moved: 'open' };
    // One step's change. A gated step that waits for an answer is compared with
    // that answer, and has its own row here, so it is read and answered once.
    function stepChange(c, v) {
      const a = staleSteps(v).some(s => s.id === c.id) ? v.approvals[c.id] : null;
      const tags = [];
      if (c.status === 'added' || c.status === 'removed') tags.push(badge(c.status, STATUS_BADGE[c.status]));
      if (c.moved) tags.push(badge(c.from_phase ? `moved from ${c.from_phase}` : 'moved', 'open'));
      if (a) tags.push(badge('gate', 'gate'));
      const box = h('section', { class: 'rv-step' }, stepHead(c.id, c.title, tags));
      if (c.step) box.append(...wholeStep(c.step));
      const fields = a && a.changes && a.changes.available ? a.changes.fields : c.fields;
      for (const f of fields || []) box.append(fieldChange(f));
      if (a) box.append(stepAnswer(c.id, a));
      return box;
    }
    function stepAnswer(id, a) {
      const box = h('div', { class: 'rv-answer' }, h('div', { class: 'rv-name' }, `Your answer for this gate (you ${a.verdict} it at ${a.at})`));
      if (a.changes && !a.changes.available) box.append(h('p', { class: 'small muted' }, a.changes.summary + '.'));
      box.append(reviewRow(a, `approval/${view.id}/${id}`));
      return box;
    }
    function reviewRow(a, path, label) {
      const row = approveRow(a, path, label);
      row.addEventListener('click', e => { if (e.target.closest('button')) { review.answered = true; review.acted = true; } });
      return row;
    }
    function samePart(list, what) {
      if (!list.length) return null;
      return h('details', { class: 'rv-same' }, h('summary', {}, `${list.length} ${what}${list.length > 1 ? 's' : ''} did not change`),
        h('ul', {}, list.map(x => h('li', {}, h('span', { class: 'id' }, x.id), ' ', x.title || ''))));
    }
    function planChanges(pa, v) {
      const out = [];
      const c = pa.changes || {};
      if (!c.available) {
        // Never as if nothing changed: the text as it is now, to answer on.
        out.push(h('p', { class: 'rv-note' }, (c.summary || 'The difference is unavailable') + '. This is the text as it is now.'));
        for (const ph of v.data.phase || []) {
          out.push(h('h3', { class: 'rv-phase' }, ph.title || ph.id, ' ', h('span', { class: 'h-meta mono' }, ph.id)));
          if (ph.goal) out.push(h('div', { class: 'rv-field' }, h('div', { class: 'rv-name' }, 'Goal'), h('div', { class: 'rv-text' }, ph.goal)));
          for (const s of ph.step || []) out.push(h('section', { class: 'rv-step' }, stepHead(s.id, s.title, []), ...wholeStep(s)));
        }
        return out;
      }
      if (!c.count) out.push(h('p', { class: 'rv-note' }, 'No field differs from what you answered on. Answer again to record it.'));
      const same = [];
      for (const ph of c.phases || []) {
        if (ph.status === 'same') { same.push(...(ph.same_steps || [])); continue; }
        const tags = [];
        if (ph.status === 'added' || ph.status === 'removed') tags.push(badge(ph.status, STATUS_BADGE[ph.status]));
        if (ph.moved) tags.push(badge('moved', 'open'));
        out.push(h('h3', { class: 'rv-phase' }, ph.title || ph.id, ' ', h('span', { class: 'h-meta mono' }, ph.id), ' ', ...tags));
        for (const f of ph.fields || []) out.push(fieldChange(f));
        for (const s of ph.steps || []) out.push(stepChange(s, v));
        const fold = samePart(ph.same_steps || [], 'step');
        if (fold) out.push(fold);
      }
      const fold = samePart(same, 'other step');
      if (fold) out.push(fold);
      return out;
    }
    function drawReview() {
      const v = view, pa = stalePlan(v), steps = staleSteps(v);
      const now = reviewFingerprint(v);
      // A change that follows the reader's own click is their answer, not a new text.
      if (review.seen !== now) { review.changed = !review.acted; review.seen = now; }
      review.acted = false;
      const body = h('div', { class: 'review-body', tabindex: '-1' });
      const old = review.el.querySelector('.review-body');
      const top = old ? old.scrollTop : 0;
      const hadFocus = old && old.contains(document.activeElement);
      const layout = reviewLayout();
      const choice = (value, label) => h('button', { type: 'button', class: layout === value ? 'on' : '', 'aria-pressed': String(layout === value), onclick: () => setReviewLayout(value) }, label);
      const parts = [];
      if (pa && pa.changes) parts.push(pa.changes.summary);
      const inTree = new Set(pa && pa.changes && pa.changes.available ? pa.changes.phases.flatMap(ph => ph.steps.map(s => s.id)) : []);
      const alone = steps.filter(s => !inTree.has(s.id));
      if (!pa) for (const s of steps) parts.push(`${s.id}: ${v.approvals[s.id].changes.summary}`);
      review.el.replaceChildren(
        h('header', { class: 'review-head' },
          h('div', { class: 'review-title' }, h('h2', { id: 'review-title' }, 'What changed'),
            h('div', { class: 'small muted' }, parts.join(' · ') || v.data.title)),
          h('div', { class: 'review-tools' },
            h('div', { class: 'rv-switch', role: 'group', 'aria-label': 'How to show changed text' }, choice('inline', 'Inline'), choice('sides', 'Side by side')),
            h('button', { type: 'button', class: 'rv-close', onclick: () => review.el.close() }, 'Close'))),
        body);
      if (review.changed && (pa || steps.length)) body.append(h('p', { class: 'rv-note', role: 'status' }, 'The plan changed while you were reading. This is the newest text.'));
      if (!pa && !steps.length) {
        body.append(h('p', { class: 'rv-note', role: 'status' }, review.answered
          ? 'All answered. You can close this.'
          : 'Nothing here waits for an answer any more: the text was changed back, or it was answered elsewhere.'));
      }
      // Gated steps the plan's comparison does not list: their own, each once.
      for (const s of alone) body.append(stepChange({ id: s.id, title: s.title, fields: [] }, v));
      if (pa) {
        body.append(...planChanges(pa, v));
        body.append(h('div', { class: 'rv-answer rv-foot' }, h('div', { class: 'rv-name' }, `Your answer for the plan as a whole (you ${pa.verdict} it at ${pa.at})`),
          reviewRow(pa, 'approval/' + v.id, 'Approve plan')));
      }
      body.scrollTop = top;
      if (hadFocus) body.focus();
    }

    // A comment is a thread (amos, 2026-11-29): the user's message, then
    // replies from both sides; only the user resolves one. One drawing for
    // every place a thread shows: a section, a step, the chat, a report.
    const replying = new Set();
    function threadState(c) {
      if (c.resolved) return ['resolved', 'ok'];
      const msgs = [c].concat(c.replies || []);
      const last = msgs[msgs.length - 1];
      // An agent's resolve that changed nothing on purpose, and a thread an
      // agent has claimed (p-waaxaw d-status).
      if (last.by === 'agent' && last.proposed === 'wontfix') return ["won't fix, proposed", 'open'];
      if (last.by === 'agent') return ['the agent answered', 'open'];
      return c.claimed ? [`${c.claimed.by} is working on it`, 'warn'] : ['waiting for the agent', 'warn'];
    }
    async function threadWrite(method, c, body, done) {
      try { await api(method, `${base}/comment/${view.id}/${c.id}`, body); if (done) done(); etag = null; load(true); }
      catch (e) { toast('Not saved: ' + e.message); }
    }
    // The agent's question with options (p-ztka5f s1-5, amos 2026-12-05):
    // `waterrise reply … --option A --option B`. Open until the user's next
    // message, which a click here writes; their own words answer it as well.
    function askEl(c, m, index, after) {
      const ask = m.by === 'agent' && m.ask;
      if (!ask || !Array.isArray(ask.options)) return null;
      const answer = after.find(x => x.by === 'user');
      const picked = new Set(answer && Array.isArray(answer.picked) && answer.question === index ? answer.picked : []);
      const name = 'ask-' + c.id + '-' + index;
      if (answer) {
        return h('ul', { class: 'ask answered' }, ask.options.map((o, n) =>
          h('li', { class: picked.has(n) ? 'picked' : 'muted' }, picked.has(n) ? '✓ ' : '', mdi(o))));
      }
      const inputs = ask.options.map((o, n) => h('input', { type: ask.multiple ? 'checkbox' : 'radio', name, value: String(n) }));
      const go = h('button', { class: 'primary', disabled: true, onclick: () => {
        const pick = inputs.filter(x => x.checked).map(x => Number(x.value));
        if (pick.length) threadWrite('POST', c, { pick }, () => toast('Sent'));
      } }, 'Send choice');
      inputs.forEach(x => x.addEventListener('change', () => { go.disabled = !inputs.some(y => y.checked); }));
      return h('div', { class: 'ask' },
        h('div', { class: 'ask-options', role: ask.multiple ? 'group' : 'radiogroup' },
          ask.options.map((o, n) => h('label', { class: 'ask-option' }, inputs[n], mdi(o)))),
        h('div', { class: 'thread-actions' },
          h('span', { class: 'muted small grow' }, ask.multiple ? 'Pick any, or reply in your own words' : 'Pick one, or reply in your own words'), go));
    }

    function threadEl(c, opts) {
      opts = opts || {};
      const [label, tone] = threadState(c);
      const msgs = [{ by: 'user', text: c.text, at: c.at, files: c.files }].concat(c.replies || []);
      const log = h('div', { class: 'thread-msgs' }, msgs.map((m, i) => h('div', { class: 'msg ' + (m.by === 'agent' ? 'agent' : 'mine') + (m.done ? ' done' : '') },
        h('div', { class: 'msg-meta' }, h('strong', {}, m.by === 'agent' ? 'agent' : 'you'), m.proposed === 'wontfix' ? " · won't fix" : m.done ? ' · done' : '', ' · ', localTime(m.at)),
        md(m.text), filesEl(m.files), askEl(c, m, i - 1, msgs.slice(i + 1)))));
      const key = 'reply:' + c.id;
      const ta = draftBox(h('textarea', { rows: 2, placeholder: c.resolved ? 'Reply, and open it again' : 'Reply' }), key, '');
      const att = attachable(ta, key);
      const send = () => {
        if (!ta.value.trim() && !att.any()) return;
        threadWrite('POST', c, att.body({ text: ta.value }), () => { ta.value = ''; drafts.delete(key); att.sent(); replying.delete(c.id); ta.blur(); });
      };
      ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
      const box = h('div', { class: 'thread-reply', hidden: replying.has(c.id) || drafts.get(key) || att.any() ? null : true }, ta,
        h('div', { class: 'thread-actions' }, att.button, h('span', { class: 'muted small grow' }, SEND_HINT),
          h('button', { onclick: () => { replying.delete(c.id); box.hidden = true; } }, 'Cancel'),
          h('button', { class: 'primary', onclick: send }, 'Send')));
      const actions = h('div', { class: 'thread-actions' },
        h('button', { onclick: () => { replying.add(c.id); box.hidden = false; ta.focus(); } }, 'Reply'),
        c.resolved
          ? h('button', { onclick: () => threadWrite('PUT', c, { resolved: false }) }, 'Reopen')
          : h('button', { class: 'resolve', title: 'Done with it: the thread closes', onclick: () => threadWrite('PUT', c, { resolved: true }) }, '✓ Resolve'));
      const head = h('div', { class: 'thread-head' }, badge(label, tone),
        opts.target ? opts.target(c) : (c.on && opts.showOn ? h('code', { class: 'small' }, c.on) : null),
        h('span', { class: 'mono small muted thread-id', title: c.legacy ? `imported; it was ${c.legacy}` : null }, c.id + (c.legacy ? ` · ${c.legacy}` : '')));
      const attrs = { class: 'thread' + (c.resolved ? ' resolved' : '') + (opts.flash === c.id ? ' flash' : ''), 'data-comment': c.id, id: 'comment-' + c.id };
      // An imported thread is found by the id it had before too (#c-…, p-waaxaw s1-3).
      if (c.legacy) attrs['data-legacy'] = c.legacy;
      const extra = opts.extra ? opts.extra(c) : null;
      if (!c.resolved) return h('div', attrs, head, extra, log, actions, box);
      // A resolved thread is one line until it is opened.
      const first = String(c.text || '').replace(/\s+/g, ' ');
      return fold(h('details', attrs, h('summary', {}, head, h('span', { class: 'thread-gist muted' }, first.length > 90 ? first.slice(0, 87) + '…' : first),
        h('span', { class: 'small muted' }, ` · ${msgs.length} message${msgs.length === 1 ? '' : 's'}`)), extra, log, actions, box), 'thread:' + c.id, false);
    }

    // An app item (p-waaxaw s5-3): where it runs, and its comments, each with
    // the line its element was written at, its picture, and a way back to it.
    function appAbout(d, live, buttons) {
      const out = [h('div', { class: 'kvs' },
        h('div', { class: 'kv' }, 'runs at: ', ...(d.urls || []).map((u, i) => [i ? ', ' : '', h('a', { href: u, target: '_blank', rel: 'noopener' }, u)])),
        h('div', { class: 'kv' }, 'source paths from: ', h('code', {}, d.source_root || '.')),
        d.plugin ? h('div', { class: 'kv' }, 'dev-server plugin: ', h('code', {}, d.plugin)) : null), appLive(live, buttons)];
      if (d.instructions) out.push(h('h2', { class: 'reading' }, 'For whoever works its comments'), md(d.instructions, 'reading'));
      return out;
    }
    // The app as this service runs it now, and who works which thread.
    function appRunWord(live) {
      const run = (live || {}).run || {};
      if (run.pending) return ['restart pending', 'warn'];
      if (run.restart) return [`restarting: ${run.restart.phase}`, 'warn'];
      const words = { 'not started': ['not started', 'muted'], stopped: ['stopped', 'muted'], starting: ['starting', 'warn'],
        ready: ['running', 'ok'], exited: [`exited${run.code != null ? ' (' + run.code + ')' : ''}`, 'warn'] };
      return words[run.state] || [run.state || 'not started', 'muted'];
    }
    // Start app and Stop app (amos, p-waaxaw c3): this service runs the item's
    // `run` command, as app_run does for an agent; the request carries the
    // command shown here, so only that one runs. Stop is the user's own click,
    // so the app is not asked first, as it is when an agent stops it.
    function appRunButtons(d, live) {
      const run = (live || {}).run || {};
      const url = (what) => `${base}/app-run/${view.id}/${what}`;
      const go = async (what, body, word) => {
        try { await api('POST', url(what), body); toast(word); }
        catch (e) { toast((what === 'stop' ? 'Not stopped: ' : 'Not started: ') + e.message); }
        // It comes up (or goes down) on its own time: look every second until it has.
        const settled = () => {
          const st = ((view.app_live || {}).run || {}).state;
          return what === 'stop' ? st !== 'ready' && st !== 'starting' : st !== 'starting';
        };
        for (let i = 0; i < 60; i++) {
          etag = null; await load(true);
          if (settled()) break;
          await new Promise(r => setTimeout(r, 1000));
        }
      };
      if (run.restart || run.pending) return null;
      if (run.state === 'starting' || run.state === 'ready') {
        return h('button', { class: 'small', 'data-app-stop': '', title: 'Stop the app this service runs',
          onclick: () => go('stop', {}, 'Stopping the app') }, '■ Stop app');
      }
      if (typeof d.run !== 'string' || !d.run.trim()) {
        return h('span', { class: 'muted small' }, ' no run command in its file, so it cannot be started here');
      }
      return h('button', { class: 'primary small', 'data-app-start': '', title: 'Run: ' + d.run,
        onclick: () => go('start', { command: d.run }, 'Starting the app') }, '▶ Start app');
    }
    function appLive(live, buttons) {
      if (!live) return null;
      const run = live.run || {};
      const [word, tone] = appRunWord(live);
      const why = run.pending ? 'asked in the app' : run.restart ? (run.restart.reasons || []).join('; ')
        : run.state === 'not started' ? 'by this service, since it started' : '';
      const agents = live.agents || [];
      return h('div', { class: 'kvs app-live', 'data-app-live': '' },
        h('div', { class: 'kv app-run' }, 'app: ', badge(word, tone), why ? h('span', { class: 'muted' }, ' ' + why) : null,
          buttons ? [' ', buttons] : null),
        h('div', { class: 'kv' }, agents.length ? `agents at work (${agents.length}):` : 'agents at work: none'),
        agents.length ? h('ul', { class: 'app-agents' }, agents.map(a => h('li', { class: 'kv' },
          h('code', {}, a.agent), ' on ' + a.threads.join(', '),
          a.files.length ? [' · editing ', ...a.files.map((f, i) => [i ? ', ' : '', h('code', {}, f)])] : null))) : null);
    }
    function openInApp(c) {
      const url = c.anchor && c.anchor.page && c.anchor.page.url;
      if (!/^https?:\/\//.test(url || '')) return null;
      return url.replace(/#.*$/, '') + '#waterrise=' + encodeURIComponent(c.id);
    }
    function appAnchor(c) {
      const a = c.anchor || {};
      const bits = [];
      const src = a.src || (a.chain || [])[0];
      if (src) {
        bits.push(h('div', { class: 'app-src' },
          h('code', { class: 'app-src-line', title: 'Where the element is written' }, src),
          a.tag ? h('span', { class: 'muted small' }, ` <${a.tag}>`) : null,
          h('button', { class: 'link small', onclick: () => copyText(src, 'source line').then(ok => toast(ok ? src + ' copied' : 'Could not copy')) }, 'copy'),
          a.call ? h('span', { class: 'muted small' }, ' · used at ', h('code', {}, a.call)) : null,
          (a.components || []).length ? h('span', { class: 'muted small' }, ' · in ' + a.components.slice(0, 3).join(' › ')) : null));
      } else if (a.selector) {
        bits.push(h('div', { class: 'app-src' }, h('code', { class: 'small' }, a.selector), h('span', { class: 'muted small' }, ' (no source line)')));
      }
      if (a.picture) {
        const url = `${base}/file/${view.id}/${encodeURIComponent(a.picture)}`;
        const img = h('img', { src: url, alt: 'The element when the comment was made', loading: 'lazy' });
        img.addEventListener('error', () => img.replaceWith(h('span', { class: 'muted small' }, 'picture not on this machine')));
        bits.push(h('a', { href: url, target: '_blank', rel: 'noopener', class: 'msg-image app-picture' }, img));
      }
      const page = a.page || {};
      const meta = [];
      if (page.title || page.url) meta.push(h('span', { class: 'muted small' }, 'on ', page.title || page.url));
      if (page.app && typeof page.app === 'object' && Object.keys(page.app).length) {
        meta.push(h('code', { class: 'small app-context', title: "What the app said about its state" },
          Object.entries(page.app).map(([k, x]) => `${k}: ${typeof x === 'string' ? x : JSON.stringify(x)}`).join(' · ')));
      }
      if (!c.resolved && c.claimed) {
        const row = ((view.app_live || {}).agents || []).find(x => (x.threads || []).includes(c.id));
        if (row && row.files.length) meta.push(h('span', { class: 'small app-who' }, 'editing ' + row.files.join(', ')));
      }
      const go = openInApp(c);
      if (go) meta.push(h('a', { class: 'button small open-in-app', href: go, target: '_blank', rel: 'noopener',
        title: 'Open the page it was made on; the element flashes' }, 'Open in app'));
      if (meta.length) bits.push(h('div', { class: 'row app-meta' }, meta));
      return bits.length ? h('div', { class: 'app-anchor' }, bits) : null;
    }
    function appComments(v) {
      const list = ((v.answers || {}).comments || []);
      const open = list.filter(c => !c.resolved), done = list.filter(c => c.resolved);
      const out = [h('h2', {}, 'Comments in the app ', h('span', { class: 'h-meta' }, `${open.length} open of ${list.length}`))];
      if (!list.length) out.push(h('p', { class: 'muted' }, 'None yet. In the running app, press Alt+Shift+C and click an element.'));
      const wrap = h('div', { class: 'comments app-comments' });
      for (const c of open.concat(done)) wrap.append(threadEl(c, { extra: appAnchor }));
      out.push(wrap);
      return out;
    }

    function comments(on, openBox, alwaysOpen) {
      const list = ((view.answers || {}).comments || []).filter(c => (c.on || '') === on);
      const wrap = h('div', { class: 'comments' });
      for (const c of list) wrap.append(threadEl(c));
      const ckey = 'comment:' + on;
      const ta = draftBox(h('textarea', { placeholder: on ? 'Comment on ' + on + ': split it, add a step, an option is missing…' : 'A comment on the whole item' }), ckey, '');
      const att = attachable(ta, ckey);
      const send = h('button', { class: 'primary', onclick: async () => {
        if (!ta.value.trim() && !att.any()) return;
        try { await api('POST', `${base}/comment/${view.id}`, att.body({ on, text: ta.value })); ta.value = ''; drafts.delete(ckey); att.sent(); ta.blur(); toast('Comment saved'); etag = null; load(true); }
        catch (e) { toast('Not saved: ' + e.message); }
      } }, 'Comment');
      const box = h('div', { class: 'new-thread', hidden: alwaysOpen || drafts.get(ckey) || att.any() ? null : true }, ta, h('div', { class: 'row' }, att.button, h('span', { class: 'muted small grow' }, '``` fences make a copyable block'), send));
      if (!alwaysOpen) wrap.append(h('button', { class: 'link', onclick: () => { box.hidden = !box.hidden; if (!box.hidden) ta.focus(); } }, list.length ? 'new comment' : 'comment'));
      wrap.append(box);
      return wrap;
    }

    // Where this plan is worked on. A worktree that is gone stays a choice until
    // the user picks another: it is reported, never silently unassigned.
    function worktreePicker(v) {
      const at = v.worktree;
      const names = v.worktrees.concat(at && at.gone ? [at.name] : []);
      const choices = [{ value: '', text: 'anywhere', n: '' }]
        .concat(names.map(name => ({ value: name, text: at && at.gone && name === at.name ? `${name} (gone)` : name, n: '' })));
      return h('div', { class: 'worktree-pick' }, h('span', { class: 'kv' }, 'worktree: '),
        picker('The worktree this plan is worked on in', choices, at ? at.name : '', async value => {
          try {
            const done = await api('PUT', `${base}/worktree/${v.id}`, { name: value || null });
            if (done && done.warning) toast(done.warning);
          } catch (e) { toast(e.message); }
          load(true);
        }),
        at ? h('span', { class: 'path' + (at.gone ? ' muted' : '') }, at.path) : null,
        at && at.gone ? badge('gone', 'warn') : null,
        v.home ? h('span', { class: 'kv' }, ` the plan lives there, on ${v.home.branch || v.home.name}`) : null);
    }

    await load(true);
    watch(() => load(false), 'repo', slug);
    poll(() => load(false), 15000);
  }

  // ---- routing ------------------------------------------------------------- //

  function route() {
    const p = location.pathname.split('/').filter(Boolean).map(decodeURIComponent);
    // Each view lays out its own width: the lanes want it, an item reads narrow.
    document.body.dataset.view = !p.length ? 'index' : p[0] === 'r' && p.length === 2 ? 'repo'
      : p[0] === 'r' && p[2] === 'i' ? 'item' : 'page';
    if (!p.length) return viewIndex();
    if (p[0] === 'r' && p.length === 2) return viewRepo(p[1]);
    if (p[0] === 'r' && p[2] === 'i' && p[3]) return viewItem(p[1], p[3]);
    if (p[0] === 'r' && p[2] === 'm' && p.length > 3) return viewMarkdown(p[1], p.slice(3).join('/'));
    main.replaceChildren(h('p', {}, 'Nothing here. ', h('a', { href: '/' }, 'All repositories')));
  }
  route();
})();
