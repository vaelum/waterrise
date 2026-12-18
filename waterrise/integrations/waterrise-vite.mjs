// waterrise-vite {version}
//
// waterrise's comments on a running app, for a Vite + React project
// (p-waaxaw). Written into the project by `waterrise app init --vite`;
// `waterrise check` says when the installed waterrise has a newer one.
//
//   import react from "@vitejs/plugin-react";
//   import { waterriseComments } from "./waterrise-vite.mjs";
//
//   const comments = waterriseComments({ item: "a-xxxxxx" });
//   export default defineConfig({
//     plugins: [react({ babel: comments.babel }), ...comments.plugins],
//   });
//
// On only in `vite serve`, and only with WATERRISE_COMMENTS=1 (or
// `enabled: true`); a build never has any of it. Then:
//
// - every JSX element of the project says where it was written: a host
//   element gets data-ui-src="path:line:col" (last, so no spread replaces it),
//   a component use data-ui-call="path:line:col" (first, so a forwarded one
//   wins), paths relative to the app item's source_root;
// - the page gets <script src="/__waterrise/client.js">, the comment client;
// - the dev server forwards /__waterrise/ to the waterrise service's routes
//   for the item, with the app's token, which the page never sees.
//
// The token is read from the service's state, apps/<item>.json, which
// `waterrise app token <item>` writes; the project's name in the service (its
// slug) from registry.json, and the service's port from service.json, both at
// each request, so a restarted service is found again.
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const PREFIX = "/__waterrise";
const SKIP = /(^|\.)(Fragment|Provider|Consumer|Suspense|StrictMode|Profiler|Activity)$/;
const FORWARD = ["content-type", "content-length", "origin", "x-filename", "sec-fetch-site", "accept"];

function stateDir(env = process.env) {
  if (env.WATERRISE_STATE_DIR) return env.WATERRISE_STATE_DIR;
  if (env.XDG_STATE_HOME) return path.join(env.XDG_STATE_HOME, "waterrise");
  if (process.platform === "win32") {
    return path.join(env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local"), "waterrise", "state");
  }
  return path.join(os.homedir(), ".local", "state", "waterrise");
}

function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, "utf8")); } catch { return null; }
}

/** The app's token record {token, repo}, or why there is none. */
export function readApp(item, env = process.env) {
  const rec = readJson(path.join(stateDir(env), "apps", `${item}.json`));
  if (!rec || typeof rec.token !== "string" || typeof rec.repo !== "string") {
    return { why: `no token for ${item}: run waterrise app token ${item} (in the project)` };
  }
  return { rec };
}

/** The project's slug in the service's registry, by its path. */
function slugOf(repo, env = process.env) {
  const reg = readJson(path.join(stateDir(env), "registry.json"));
  const want = path.resolve(repo);
  for (const r of (reg && reg.repos) || []) {
    if (r && r.slug && r.path && path.resolve(r.path) === want) return r.slug;
  }
  return null;
}

function servicePort(env = process.env) {
  const info = readJson(path.join(stateDir(env), "service.json"));
  return info && Number(info.port) > 0 ? Number(info.port) : 8765;
}

function fail(res, status, error) {
  res.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  res.end(JSON.stringify({ error }));
}

/** The item's source_root, from its file in the project's planning/apps/. */
function sourceRoot(repo, item) {
  const dir = path.join(repo, "planning", "apps");
  let names = [];
  try { names = fs.readdirSync(dir).filter((n) => n.endsWith(".toml")); } catch { return repo; }
  for (const n of names) {
    let text = "";
    try { text = fs.readFileSync(path.join(dir, n), "utf8"); } catch { continue; }
    if (!new RegExp(`^id\\s*=\\s*"${item}"`, "m").test(text)) continue;
    const m = /^source_root\s*=\s*"([^"]*)"/m.exec(text);
    return path.resolve(repo, m ? m[1] : ".");
  }
  return repo;
}

function elementName(t, name) {
  if (t.isJSXIdentifier(name)) return name.name;
  if (t.isJSXMemberExpression(name)) return `${elementName(t, name.object)}.${name.property.name}`;
  return null;
}

/** The Babel pass: stamps each JSX element with where it was written. */
function stampSource(state) {
  return function waterriseSource({ types: t }) {
    return {
      name: "waterrise-source",
      visitor: {
        JSXOpeningElement(p, file) {
          if (!state.active || !state.root) return;
          const name0 = file.filename;
          if (!name0 || name0.includes(`${path.sep}node_modules${path.sep}`) || !p.node.loc) return;
          const rel = path.relative(state.root, name0);
          if (rel.startsWith("..") || path.isAbsolute(rel)) return;
          const name = elementName(t, p.node.name);
          if (!name || SKIP.test(name)) return;
          const host = /^[a-z]/.test(name) && !name.includes(".");
          const attr = host ? "data-ui-src" : "data-ui-call";
          const attrs = p.node.attributes;
          if (attrs.some((a) => t.isJSXAttribute(a) && a.name.name === attr)) return;
          const { line, column } = p.node.loc.start;
          const value = t.jsxAttribute(t.jsxIdentifier(attr),
            t.stringLiteral(`${rel.split(path.sep).join("/")}:${line}:${column + 1}`));
          if (host) attrs.push(value);
          else attrs.unshift(value);
        },
      },
    };
  };
}

function forward(rec, item, options) {
  return (req, res) => {
    const slug = slugOf(rec.repo);
    if (!slug) return fail(res, 503, `${rec.repo} is not registered with waterrise: run waterrise serve there`);
    const port = options.port || Number(process.env.WATERRISE_PORT) || servicePort();
    const rest = (req.url || "/").replace(/^\/+/, "");
    const headers = { authorization: `Bearer ${rec.token}`, host: `127.0.0.1:${port}` };
    for (const k of FORWARD) if (req.headers[k]) headers[k] = req.headers[k];
    const out = http.request({ host: "127.0.0.1", port, method: req.method,
      path: `/app/${encodeURIComponent(slug)}/${item}/${rest}`, headers }, (back) => {
      res.writeHead(back.statusCode || 502, {
        "content-type": back.headers["content-type"] || "application/octet-stream",
        "cache-control": "no-store",
      });
      back.pipe(res);
    });
    out.on("error", (e) => {
      if (res.headersSent) return res.end();
      fail(res, 502, `the waterrise service is not running on ${port} (${e.code || e.message}): waterrise serve`);
    });
    req.pipe(out);
  };
}

/**
 * @param {{item: string, enabled?: boolean, port?: number, root?: string, test?: boolean}} options
 *   port: the service's, when not the one in its service.json; root: where the
 *   stamped paths start, when not the item's source_root; test: waterrise's own
 *   tests reach into the client
 * @returns {{plugins: object[], babel: {plugins: any[]}}}
 */
export function waterriseComments(options = {}) {
  const item = options.item;
  if (!/^a-[0-9a-z]{6}$/.test(item || "")) throw new Error(`waterriseComments: item must be an app's id (a-…), got ${item}`);
  const enabled = options.enabled ?? process.env.WATERRISE_COMMENTS === "1";
  const state = { active: false, root: null };
  const babel = { plugins: enabled ? [[stampSource(state), {}]] : [] };
  if (!enabled) return { plugins: [], babel };
  const plugin = {
    name: "waterrise-comments",
    apply: "serve",
    configResolved(config) {
      if (config.command !== "serve") return;
      const { rec, why } = readApp(item);
      state.rec = rec;
      state.why = why;
      state.root = options.root ? path.resolve(options.root) : rec ? sourceRoot(rec.repo, item) : null;
      state.active = !!state.root;
    },
    transformIndexHtml() {
      const attrs = { src: `${PREFIX}/client.js`, defer: true };
      if (options.test) attrs["data-test"] = true;
      return [{ tag: "script", attrs, injectTo: "body" }];
    },
    configureServer(server) {
      const log = server.config.logger;
      if (!state.rec) {
        log.warn(`  waterrise comments: off: ${state.why}`);
        server.middlewares.use(PREFIX, (req, res) => fail(res, 503, state.why));
        return;
      }
      log.info(`  waterrise comments: on for ${item} (Alt+Shift+C in the app)`);
      server.middlewares.use(PREFIX, forward(state.rec, item, options));
    },
  };
  return { plugins: [plugin], babel };
}

export default waterriseComments;
