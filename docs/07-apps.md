# Comments on a running app

You can comment on the elements of a web app while it runs in development.
Press Alt+Shift+C in the app, click an element, and write what should change.
The comment lands in the project's planning folder, on an **app item**
(`planning/apps/`, id `a-…`), as a thread like any other. It carries where
the element was written in the source, which components it sits in, its
size, its styles, the page it was on, and a picture of it. An agent works it
like any comment: it changes the source, replies and resolves it.

Nothing of this reaches a build. The comment client is only served by the
dev server, and only when you turn it on.

## Setting up an app

```
waterrise app add web --url http://localhost:5173 --root web
```

`--url` is where the app runs in development; give it again for each further
address. `--root` is the folder that source paths are counted from, relative
to the main checkout. Add `instructions` to the item to tell an agent where
the views live and which tests to run.

### With Vite

```
waterrise app init a-xxxxxx --vite
```

This writes `waterrise-vite.mjs` beside your `vite.config`, records it as
the item's `plugin`, and makes the app's token. Then add it to the config:

```js
import react from "@vitejs/plugin-react";
import { waterriseComments } from "./waterrise-vite.mjs";

const comments = waterriseComments({ item: "a-xxxxxx" });

export default defineConfig({
  plugins: [react({ babel: comments.babel }), ...comments.plugins],
});
```

Start the dev server with `WATERRISE_COMMENTS=1` set. Without it, and in
every `vite build`, the plugin does nothing.

The plugin is a copy in your project, so your project's history shows
exactly what runs in your dev server. When waterrise brings a newer one,
`waterrise check` warns, and running `app init --vite` again updates it.

## Without Vite: any dev server

The Vite plugin does three things. Any dev server can do the same.

1. **The script.** In development only, the page loads the client as a
   classic script, not a module:

   ```html
   <script src="/__waterrise/client.js" defer></script>
   ```

2. **The forwarding rule.** The dev server forwards every request under
   `/__waterrise/` to the waterrise service, and adds the app's token:

   | from the page | to the service |
   |---|---|
   | `/__waterrise/<rest>` | `http://127.0.0.1:8765/app/<project>/<a-id>/<rest>`, same method and body |
   | header | `Authorization: Bearer <token>`, added by the dev server |
   | headers passed on | `Content-Type`, `Content-Length`, `Origin`, `Sec-Fetch-Site`, `X-Filename`, `Accept` |

   - `<project>` is the project's name on the overview page.
   - The token is in the service's state folder, at `apps/<a-id>.json`
     (`~/.local/state/waterrise/` on Linux and macOS,
     `%LOCALAPPDATA%\waterrise\state\` on Windows). Run `waterrise app token
     <a-id>` to make it or to print where it is. Read it in the dev server,
     never in the page.
   - Keep the browser's `Origin` header. The service accepts a request only
     from an address in the item's `urls`.
   - The service holds a long poll for up to 25 seconds, so don't cut a
     request short before that.

3. **Where each element was written** (optional, but it is what lets an
   agent find the code). Stamp elements with two attributes. The value is a
   path relative to the item's `source_root`, then the line and the column,
   both counted from 1:

   | attribute | on | means |
   |---|---|---|
   | `data-ui-src="src/views/Files.tsx:92:11"` | an element that ends up in the DOM, like `<p>` | where this element is written |
   | `data-ui-call="src/App.tsx:40:7"` | a component use, like `<Files />` | where the component is used |

   With React, the client also reads `data-ui-call` from the component
   itself, so it does not matter whether the component passes the attribute
   on to the DOM. The component names come from React. A page can add its
   own context to each comment with
   `window.__waterriseContext = () => ({ route: location.pathname })`.

### A front proxy, for a dev server you cannot configure

This Node script (Node 18 or later, no packages) sits in front of the dev
server. It forwards `/__waterrise/` to waterrise and everything else to the
app. Add the script tag to the app's page yourself, then open the proxy's
address instead of the app's, and add that address to the item's `urls`.

```js
// waterrise-front.mjs: node waterrise-front.mjs a-xxxxxx http://127.0.0.1:3000 5174
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const [item, app, listen] = process.argv.slice(2);
const env = process.env;
const state = env.WATERRISE_STATE_DIR
  || (env.XDG_STATE_HOME ? path.join(env.XDG_STATE_HOME, "waterrise")
  : process.platform === "win32" ? path.join(env.LOCALAPPDATA, "waterrise", "state")
  : path.join(os.homedir(), ".local", "state", "waterrise"));
const read = (name) => JSON.parse(fs.readFileSync(path.join(state, name), "utf8"));
const { token, repo } = read(`apps/${item}.json`);
const target = new URL(app);

http.createServer((req, res) => {
  const ours = req.url.startsWith("/__waterrise/");
  const slug = ours && read("registry.json").repos.find((r) => path.resolve(r.path) === path.resolve(repo))?.slug;
  const port = ours ? Number(env.WATERRISE_PORT) || read("service.json").port : Number(target.port) || 80;
  const headers = { ...req.headers, host: ours ? `127.0.0.1:${port}` : target.host };
  if (ours) headers.authorization = `Bearer ${token}`;
  const out = http.request({
    host: ours ? "127.0.0.1" : target.hostname, port, method: req.method, headers,
    path: ours ? `/app/${slug}/${item}/${req.url.slice("/__waterrise/".length)}` : req.url,
  }, (back) => { res.writeHead(back.statusCode, back.headers); back.pipe(res); });
  out.on("error", (e) => { res.writeHead(502); res.end(String(e)); });
  req.pipe(out);
}).listen(Number(listen), "127.0.0.1");
```

## In the app

- **Alt+Shift+C**, or **✎ Comment** on the pill at the bottom right, starts picking. Click an element,
  then use **↑ Parent** and **↓ Child** to move to the right one. **Ctrl+Enter**
  saves the comment and **Esc** cancels it. While you pick, the app itself
  sees no clicks and no keys.
- The panel lists the app's open threads. **Show** scrolls to the element and
  flashes it. You can reply and resolve there, as on the planning page. A
  resolved thread leaves the list; **N resolved · show** at its end lists them
  again, to reopen one. **Open in app** on the planning page opens a thread
  here even when it is resolved.
- Each pin and thread says which agent works it and which files it holds.
- A comment you have not saved yet survives a reload of the app.
- The dot on the pill is green while an agent is waiting on the app's comments.
- When an agent's change needs a restart, the app asks: **Restart now**, or
  **Not now** to be asked again later. If you don't answer, it restarts when
  the countdown ends.

## Running the app

Give the item the command that starts the app, and waterrise's service runs
it for you and for the agents:

```
waterrise app add web --url http://localhost:5173 --run "npm run dev"
```

| key | means |
|---|---|
| `run` | the command that starts the app in development, run in the main checkout |
| `ready` | the address that answers once it is up (default: the first of `urls`) |
| `build` | what must be built before a restart, while the old app keeps running: a command, or a list |
| `restart_hints` | for the agents: which changes the dev server picks up by itself, and which need a restart |
| `restart_countdown` | seconds you have to answer the restart dialog (default 10) |
| `restart_snooze` | seconds after **Not now** before it asks again (default 120) |

A restart is never a surprise. An agent asks for one with a reason. If it
needs a build, the build runs first while the old app keeps running, and a
failed build stops nothing. The app then shows the dialog above. Several
requests that arrive together make one restart. With no window of the app
open, it restarts at once.

## The app item's page

The item's page on the planning pages shows where the app runs, whether the
service runs it (not started, starting, running, restarting, a restart
waiting on you, exited), and which agents work which threads, holding which
files. **▶ Start app** and **■ Stop app** start and stop it, with the item's
`run` command. Below are the comments, each with the source line its element
was written at, its picture, and **Open in app**.

In VS Code, the page's header has **▶ Work comments**: a new Claude Code tab
with `/waterrise-work-comments <a-id>` typed in. While an agent works the
app's comments, the header shows that instead.

## Agents working the comments

`/waterrise-work-comments <a-id>` makes the agent the comments'
coordinator. It starts the app, and gives each waiting thread an agent of its
own (at most `max_agents` at once, 4 by default), running side by side in the
same checkout. When you write again in a thread, the coordinator passes it to
that thread's agent. Each agent claims its thread (`waterrise claim`) and
leases the files it will change (`waterrise lease`), so no two agents edit
one file at once. A reply or a resolve releases them. When no agent is busy,
the coordinator runs the item's `check` command once for the batch of changes
(`cd web && npm test`) and hands any failure to the agent whose files are in
it.

Tell the agents what they need in the item's `instructions` and
`restart_hints`. To have one agent work the threads in turn, use
`/waterrise-work-comments <a-id> --serial`. The coordinator stops when you
tell it to, in a comment on the app or in its Claude Code conversation.
