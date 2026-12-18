// Drives headless Chromium over the DevTools protocol against the demo app of
// tests/appdemo.py (p-waaxaw): the comment client in a running app. Prints one
// JSON line with what it saw. Used by tests/test_app_client.py, and on an app
// item's planning page by tests/test_app_page_run.py.
//
//   node app.mjs CHROME URL STEPS_JSON
//
// STEPS_JSON is a list of steps, run in order:
//   ["keys", "Alt+Shift+C"]           a key chord, through the input pipeline
//   ["hover", "#css"] / ["click", "#css"]   a real mouse on a page element
//   ["clickIn", ".css"]               a real mouse on an element in the overlay
//   ["type", "text"]                  text into what has focus
//   ["eval", "js expression"]         its value goes into `evals`
//   ["wait", ms]
//   ["waitFor", "js expression"]      until it is truthy (10 s)
//   ["reload"]
//   ["shot", "/path.png"]             a screenshot of the whole page
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, existsSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [chrome, url, stepsJson] = process.argv.slice(2);
const steps = JSON.parse(stepsJson || '[]');
const profile = mkdtempSync(join(tmpdir(), 'wr-chrome-'));
const proc = spawn(chrome, ['--headless=new', '--no-sandbox', '--disable-gpu', '--no-first-run',
  '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--window-size=1200,900', 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const KEYS = { Alt: [1, 'AltLeft', 18], Control: [2, 'ControlLeft', 17], Meta: [4, 'MetaLeft', 91], Shift: [8, 'ShiftLeft', 16] };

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
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const s = (m, p) => send(m, p, sessionId);
  await s('Page.enable'); await s('Runtime.enable');
  const ev = async (expr) => {
    const r = await s('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error('eval: ' + (r.exceptionDetails.exception && r.exceptionDetails.exception.description || r.exceptionDetails.text));
    return r.result.value;
  };
  // The comment client's test hook; a planning page (/r/…) has none, and its steps wait for what they need.
  const ready = async () => { for (let i = 0; i < 100 && !(await ev("!!window.__waterriseTest || /^\\/r\\//.test(location.pathname)")); i++) await sleep(100); };
  await s('Page.navigate', { url });
  await ready();
  const centre = async (expr) => {
    const box = await ev(`(() => { const b = ${expr}; if (!b) return null; b.scrollIntoView({block: 'center'});
      const r = b.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`);
    if (!box) throw new Error('nothing at ' + expr);
    return box;
  };
  const mouse = async (box, click) => {
    await s('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box.x, y: box.y });
    if (click) for (const type of ['mousePressed', 'mouseReleased'])
      await s('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  };
  const chord = async (spec) => {
    const parts = spec.split('+'); const key = parts.pop(); let mods = 0;
    for (const m of parts) { mods |= KEYS[m][0]; await s('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: m, code: KEYS[m][1], windowsVirtualKeyCode: KEYS[m][2], modifiers: mods }); }
    const code = key.length === 1 ? 'Key' + key.toUpperCase() : key;
    const vk = key.length === 1 ? key.toUpperCase().charCodeAt(0) : ({ Enter: 13, Escape: 27, Tab: 9 })[key] || 0;
    await s('Input.dispatchKeyEvent', { type: 'rawKeyDown', key, code, windowsVirtualKeyCode: vk, modifiers: mods });
    await s('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: vk, modifiers: mods });
    for (const m of parts.reverse()) { mods &= ~KEYS[m][0]; await s('Input.dispatchKeyEvent', { type: 'keyUp', key: m, code: KEYS[m][1], windowsVirtualKeyCode: KEYS[m][2], modifiers: mods }); }
  };
  const evals = [];
  for (const [what, arg] of steps) {
    if (what === 'keys') await chord(arg);
    else if (what === 'hover') await mouse(await centre(`document.querySelector(${JSON.stringify(arg)})`), false);
    else if (what === 'click') { const b = await centre(`document.querySelector(${JSON.stringify(arg)})`); await mouse(b, false); await sleep(50); await mouse(b, true); }
    else if (what === 'clickIn') await mouse(await centre(`window.__waterriseTest.root.querySelector(${JSON.stringify(arg)})`), true);
    else if (what === 'type') await s('Input.insertText', { text: arg });
    else if (what === 'eval') evals.push(await ev(arg));
    else if (what === 'wait') await sleep(arg);
    else if (what === 'waitFor') { let ok = false; for (let i = 0; i < 100 && !(ok = await ev(arg)); i++) await sleep(100); if (!ok) throw new Error('never: ' + arg); }
    else if (what === 'shot') writeFileSync(arg, Buffer.from((await s('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true })).data, 'base64'));
    else if (what === 'reload') { await s('Page.reload', {}); await sleep(300); await ready(); }
    else throw new Error('no such step: ' + what);
    await sleep(60);
  }
  process.stdout.write(JSON.stringify({ evals }) + '\n');
}

// Chrome writes to its profile until it has exited: remove it only then.
const done = async (code) => {
  const gone = new Promise(r => proc.once('exit', r));
  proc.kill();
  await Promise.race([gone, sleep(3000)]);
  try { rmSync(profile, { recursive: true, force: true }); } catch (e) { /* the OS cleans tmp */ }
  process.exit(code);
};
main().then(() => done(0), (e) => { console.error(e && e.stack || e); done(1); });
