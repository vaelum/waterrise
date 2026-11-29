// The waterrise service, as this extension reaches it: the same JSON API and
// event stream the pages use, on 127.0.0.1. No vscode import here, so the
// tests run it under plain node.
'use strict';

const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const HEADER = 'X-Waterrise';   // every write carries it (service.py, "Who may do what")
const DEFAULT_PORT = 8765;

/** waterrise's state folder, found the way dirs.py finds it. */
function stateDir(override, env = process.env, platform = process.platform) {
  if (override) return override;
  if (env.WATERRISE_STATE_DIR) return env.WATERRISE_STATE_DIR;
  if (env.XDG_STATE_HOME) return path.join(env.XDG_STATE_HOME, 'waterrise');
  if (platform === 'win32') {
    return path.join(env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local'), 'waterrise', 'state');
  }
  return path.join(os.homedir(), '.local', 'state', 'waterrise');
}

class ServiceError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;   // 0: no answer at all
  }
}

class Service {
  /** @param {{ stateDir?: string, port?: number }} opts */
  constructor(opts = {}) {
    this.opts = opts;
  }

  dir() { return stateDir(this.opts.stateDir); }

  /** The port: configured, else the one the running service wrote, else the default. */
  port() {
    if (this.opts.port) return this.opts.port;
    try {
      const info = JSON.parse(fs.readFileSync(path.join(this.dir(), 'service.json'), 'utf8'));
      if (Number.isInteger(info.port) && info.port > 0) return info.port;
    } catch (e) { /* not running, or never was */ }
    return Number(process.env.WATERRISE_PORT) || DEFAULT_PORT;
  }

  base() { return `http://127.0.0.1:${this.port()}`; }

  /** The control API's token, from the 0600 file beside service.json. */
  token() {
    try { return fs.readFileSync(path.join(this.dir(), 'token'), 'utf8').trim() || null; } catch (e) { return null; }
  }

  /** One request; resolves {status, data} for any HTTP answer, rejects with status 0 for none. */
  request(method, p, body, { auth = false, timeout = 15000 } = {}) {
    return new Promise((resolve, reject) => {
      const headers = { Accept: 'application/json' };
      let data = null;
      if (method !== 'GET' && method !== 'HEAD') {
        headers[HEADER] = '1';
        data = Buffer.from(JSON.stringify(body || {}));
        headers['Content-Type'] = 'application/json';
        headers['Content-Length'] = String(data.length);
      }
      if (auth) {
        const t = this.token();
        if (!t) return reject(new ServiceError(0, `no token in ${this.dir()}: is waterrise installed for this user?`));
        headers.Authorization = `Bearer ${t}`;
      }
      const req = http.request({ host: '127.0.0.1', port: this.port(), path: p, method, headers, timeout }, (res) => {
        const chunks = [];
        res.on('data', c => chunks.push(c));
        res.on('end', () => {
          const raw = Buffer.concat(chunks).toString('utf8');
          let parsed = raw;
          if ((res.headers['content-type'] || '').startsWith('application/json')) {
            try { parsed = raw ? JSON.parse(raw) : null; } catch (e) { parsed = raw; }
          }
          resolve({ status: res.statusCode, data: parsed, headers: res.headers });
        });
      });
      req.on('timeout', () => req.destroy(new Error(`no answer within ${timeout / 1000} s`)));
      req.on('error', e => reject(new ServiceError(0, `the waterrise service does not answer on ${this.base()}: ${e.message}`)));
      if (data) req.write(data);
      req.end();
    });
  }

  /** The answer's JSON, or a ServiceError with the service's own reason. */
  async json(method, p, body, opts) {
    const r = await this.request(method, p, body, opts);
    if (r.status >= 400) {
      const why = r.data && typeof r.data === 'object' && r.data.error ? r.data.error : `HTTP ${r.status}`;
      throw new ServiceError(r.status, why);
    }
    return r.data;
  }

  health() { return this.json('GET', '/api/health', null, { timeout: 3000 }); }
  repos() { return this.json('GET', '/api/repos'); }
  updateStatus(fetch) { return this.json('GET', '/api/update' + (fetch ? '?fetch=1' : ''), null, { timeout: 60000 }); }
  update() { return this.json('POST', '/api/update', {}, { auth: true }); }
  restart() { return this.json('POST', '/api/restart', {}, { auth: true }); }
  /** The user's side of a comment thread: a reply (which reopens it), or resolving and reopening it. */
  replyThread(slug, id, cid, text) {
    return this.json('POST', `/api/r/${encodeURIComponent(slug)}/comment/${encodeURIComponent(id)}/${encodeURIComponent(cid)}`, { text });
  }
  resolveThread(slug, id, cid, resolved) {
    return this.json('PUT', `/api/r/${encodeURIComponent(slug)}/comment/${encodeURIComponent(id)}/${encodeURIComponent(cid)}`, { resolved });
  }


  /** Wait until a service answers whose instance is not `other` (a restart's new one). */
  async waitFor(other, { timeout = 60000, every = 500 } = {}) {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      try {
        const h = await this.health();
        if (h && h.instance && h.instance !== other) return h;
      } catch (e) { /* down for the moment */ }
      await sleep(every);
    }
    throw new ServiceError(0, `the waterrise service did not come back within ${timeout / 1000} s`);
  }

  /**
   * The service's event stream (scope=all), kept open: `onEvent(name, data)`
   * for hello and change, `onState(up)` when it opens or drops. Reconnects
   * with a growing pause. Returns { close() }.
   */
  events(onEvent, onState) {
    let closed = false, req = null, pause = 1000, timer = null;
    const connect = () => {
      if (closed) return;
      let buffer = '';
      req = http.get({ host: '127.0.0.1', port: this.port(), path: '/api/events?scope=all',
                       headers: { Accept: 'text/event-stream' } }, (res) => {
        if (res.statusCode !== 200) { res.resume(); return retry(); }
        pause = 1000;
        onState(true);
        res.setEncoding('utf8');
        res.on('data', (chunk) => {
          const { events, rest } = parseSSE(buffer + chunk);
          buffer = rest;
          for (const e of events) onEvent(e.event, e.data);
        });
        res.on('end', retry);
        res.on('error', retry);
      });
      req.on('error', retry);
    };
    const retry = () => {
      if (closed || timer) return;
      onState(false);
      timer = setTimeout(() => { timer = null; connect(); }, pause);
      pause = Math.min(pause * 2, 15000);
    };
    connect();
    return {
      close() { closed = true; clearTimeout(timer); if (req) req.destroy(); },
      reconnect() { pause = 1000; if (req) req.destroy(); },
    };
  }
}

/** Server-Sent Events from a buffer: the complete events, and what is left. */
function parseSSE(text) {
  const events = [];
  const blocks = text.replace(/\r\n/g, '\n').split('\n\n');
  const rest = blocks.pop();
  for (const block of blocks) {
    let event = 'message';
    const data = [];
    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      const at = line.indexOf(':');
      const field = at < 0 ? line : line.slice(0, at);
      const value = at < 0 ? '' : line.slice(at + 1).replace(/^ /, '');
      if (field === 'event') event = value;
      else if (field === 'data') data.push(value);
    }
    if (!data.length && event === 'message') continue;
    let parsed = data.join('\n');
    try { parsed = JSON.parse(parsed); } catch (e) { /* plain text */ }
    events.push({ event, data: parsed });
  }
  return { events, rest };
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

module.exports = { Service, ServiceError, stateDir, parseSSE, HEADER, DEFAULT_PORT };
