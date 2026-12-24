// Drives a headless Chromium over the DevTools protocol: opens a page, clicks
// each code block's Copy button with a real mouse click (the clipboard wants a
// user gesture) and reads the clipboard back. Prints one JSON line:
// {blocks: [{text, copied}], header: "..."}. Used by tests/test_copy_button.py.
//
//   node copy.mjs CHROME URL [pick | attach FILE | run | execution | stop]
//
// With `pick`, it first clicks the second option of the first open question
// in a thread and its Send choice, and reports what the page then shows
// (`asked`: the options of the answered question, the picked one marked).
// With `attach FILE`, it attaches FILE through the chat's Attach picker, sends
// the message, and reports the images then shown in the thread (`images`).
// With `run`, it clicks the first ▶ Run, then Run it, and reports the run's
// state line once one shows (`ran`). With `execution`, it turns on a plan's
// parallel agents and Spawn VM, and reports the switches (`execution`). With
// `stop`, it clicks the overview's Stop work button and its question's yes (`stop`).
// WATERRISE_SHOT=DIR keeps a picture of the page after `execution` and `stop`.
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [chrome, url, action, actionArg] = process.argv.slice(2);
const profile = mkdtempSync(join(tmpdir(), 'wr-chrome-'));
const proc = spawn(chrome, ['--headless=new', '--no-sandbox', '--disable-gpu', '--no-first-run',
  '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--window-size=1200,900', 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  const portFile = join(profile, 'DevToolsActivePort');
  for (let i = 0; i < 100 && !existsSync(portFile); i++) await sleep(100);
  const [port, path] = readFileSync(portFile, 'utf8').split('\n');
  const ws = new WebSocket(`ws://127.0.0.1:${port}${path}`);
  await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
  let seq = 0; const waiting = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && waiting.has(d.id)) { waiting.get(d.id)(d); waiting.delete(d.id); } };
  const send = (method, params = {}, sessionId) => new Promise((ok, bad) => {
    const id = ++seq; waiting.set(id, d => d.error ? bad(new Error(method + ': ' + d.error.message)) : ok(d.result));
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const origin = new URL(url).origin;
  await send('Browser.grantPermissions', { origin, permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite'] });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const s = (m, p) => send(m, p, sessionId);
  await s('Page.enable'); await s('Runtime.enable');
  await s('Page.navigate', { url });
  const ev = async (expr) => (await s('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true, userGesture: true })).result.value;
  for (let i = 0; i < 100 && !(await ev(`!!document.querySelector('main h1, main .report-frame')`)); i++) await sleep(100);
  await sleep(500);
  const click = async (sel, nth = 0) => {
    const box = await ev(`(() => { const b = document.querySelectorAll(${JSON.stringify(sel)})[${nth}]; if (!b) return null;
      b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`);
    if (!box) throw new Error('nothing to click: ' + sel);
    for (const type of ['mousePressed', 'mouseReleased'])
      await s('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  };
  const until = async (expr) => { let v; for (let t = 0; t < 60 && !(v = await ev(expr)); t++) await sleep(100); return v; };
  const shot = async (name) => {
    if (!process.env.WATERRISE_SHOT) return;
    const { data } = await s('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(process.env.WATERRISE_SHOT, name + '.png'), Buffer.from(data, 'base64'));
  };
  let execution = null, stop = null;
  if (action === 'execution') {
    await click('#exec-parallel');
    await until(`document.querySelector('#exec-parallel').checked`);
    await sleep(400);
    await click('[data-run-on="spawn-vm"]');
    await until(`document.querySelector('[data-run-on="spawn-vm"]').getAttribute('aria-pressed') === 'true'`);
    await sleep(400);
    execution = await ev(`({ parallel: document.querySelector('#exec-parallel').checked,
      run_on: document.querySelector('[data-run-on][aria-pressed="true"]').dataset.runOn })`);
    await shot('execution');
  }
  if (action === 'stop') {
    if (await ev(`document.querySelector('#stop-work').disabled`)) { stop = { disabled: true }; await shot('stop-off'); }
    else {
      await click('#stop-work');
      const asked = await until(`document.querySelector('.stop-ask')?.textContent`);
      await shot('stop-ask');
      await click('#stop-yes');
      stop = { asked, list: await until(`document.querySelector('.stop-list')?.textContent`) };
      await shot('stop-list');
    }
  }
  let asked = null;
  if (action === 'pick') {
    await click('.ask .ask-option', 1);
    await sleep(100);
    await click('.ask button.primary');
    for (let t = 0; t < 50 && !(asked = await ev(`(() => { const a = document.querySelector('.ask.answered');
      return a && [...a.querySelectorAll('li')].map(li => (li.classList.contains('picked') ? '*' : '') + li.textContent.replace('✓ ', '')); })()`)); t++) await sleep(100);
  }
  let images = null;
  if (action === 'attach') {
    await s('DOM.enable');
    const { root } = await s('DOM.getDocument', { depth: -1 });
    const { nodeId } = await s('DOM.querySelector', { nodeId: root.nodeId, selector: '#wr-chat > .chat-send .attach input[type=file]' });
    await s('DOM.setFileInputFiles', { nodeId, files: [actionArg] });
    for (let t = 0; t < 50 && !(await ev(`document.querySelectorAll('#wr-chat > .chat-send .attach-chip').length`)); t++) await sleep(100);
    await click('#wr-chat .chat-send button.primary');
    for (let t = 0; t < 50 && !(images = await ev(`(() => { const i = [...document.querySelectorAll('#wr-chat .msg-image img')];
      return i.length && i.every(x => x.complete && x.naturalWidth > 0) ? i.map(x => x.alt) : null; })()`)); t++) await sleep(100);
  }
  let ran = null;
  if (action === 'run') {
    await click('.step-run .run-btn');
    for (let t = 0; t < 30 && !(await ev(`!!document.querySelector('.step-run button.primary:not(.run-btn)')`)); t++) await sleep(100);
    await click('.step-run button.primary:not(.run-btn)');
    for (let t = 0; t < 80 && !(ran = await ev(`(() => { const p = document.querySelector('.step-run'); const d = p && p.parentElement.querySelector('details.protocol summary');
      return d ? d.textContent : null; })()`)); t++) await sleep(100);
  }
  const n = await ev(`document.querySelectorAll('.code-copy').length`);
  const blocks = [];
  for (let i = 0; i < n; i++) {
    const box = await ev(`(() => { const b = document.querySelectorAll('.code-copy')[${i}]; b.scrollIntoView({block: 'center'});
      const r = b.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2,
      text: b.closest('.code-block').querySelector('pre').textContent }; })()`);
    await ev(`navigator.clipboard.writeText('')`);
    for (const type of ['mousePressed', 'mouseReleased'])
      await s('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
    let label = '';
    for (let t = 0; t < 50 && (label = await ev(`document.querySelectorAll('.code-copy')[${i}].textContent`)) === 'Copy'; t++) await sleep(100);
    blocks.push({ text: box.text, copied: await ev(`navigator.clipboard.readText()`), label });
  }
  const header = await ev(`(() => { const w = document.getElementById('work-state'), b = document.getElementById('start-plan');
    return (w && !w.hidden ? 'state:' + w.textContent : '') + (b && !b.hidden ? ' button:' + b.textContent : ''); })()`);
  const lines = await ev(`document.querySelectorAll('.working-line').length`);
  console.log(JSON.stringify({ execution, stop, blocks, header: header.trim(), workingLines: lines, asked, images, ran }));
  ws.close();
}

async function quit(code) {
  const gone = new Promise(r => proc.once('exit', r));
  proc.kill(); await Promise.race([gone, sleep(3000)]);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch (e) { /* a temporary folder */ }
  process.exit(code);
}
main().then(() => quit(0), (e) => { console.error(e.message); return quit(1); });
