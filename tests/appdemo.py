"""A demo app for the comment client's tests (p-waaxaw): a page with
stamped elements, served by a small dev server that does what waterrise's
Vite plugin does: it forwards /__waterrise/ to the service's app routes with
the app's token, and passes the browser's Origin on."""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from waterrise import apps

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Demo app</title>
<style>body { font: 15px system-ui; margin: 40px; } .files { padding: 12px; border: 1px solid #ccc; }
 .faint { color: #999; } .dialog { position: fixed; right: 40px; top: 40px; padding: 16px; background: #eef; }</style>
</head><body>
<main data-ui-src="src/App.tsx:10:5">
  <h1 data-ui-src="src/App.tsx:11:7">Files</h1>
  <section class="files" data-ui-src="src/views/BucketHereView.tsx:85:5" data-ui-call="src/views/FilesPage.tsx:212:9">
    <p id="mounted" class="faint" data-ui-src="src/views/BucketHereView.tsx:92:11">Mounted on this device</p>
    <button id="open" data-ui-src="src/primitives/button.tsx:40:5" data-ui-call="src/views/BucketHereView.tsx:103:11">Open folder</button>
  </section>
  <p id="plain">No stamp here</p>
  <div id="dialog" class="dialog" hidden><input id="trap" value="in the dialog"></div>
</main>
<script>
  // Fibers as React leaves them, so the client can name the components.
  const fiber = (name, up) => ({ type: Object.defineProperty(function () {}, 'name', { value: name }), return: up });
  const app = fiber('App', null), page = fiber('FilesPage', app), here = fiber('BucketHereView', page);
  document.querySelector('section.files')['__reactFiber$demo'] = { type: 'section', return: here };
  window.__waterriseContext = () => ({ bucket: 'photos', route: location.pathname });
  // What the app itself sees: a click on its button, and a focus trap like a dialog's.
  window.appSaw = [];
  document.getElementById('open').addEventListener('click', () => window.appSaw.push('click'));
  document.addEventListener('keydown', (e) => window.appSaw.push('key:' + e.key));
  window.trapOn = () => {
    const d = document.getElementById('dialog'); d.hidden = false;
    const trap = document.getElementById('trap'); trap.focus();
    document.addEventListener('focusin', (e) => { if (!d.contains(e.target)) { window.appSaw.push('trap'); trap.focus(); } });
  };
</script>
<script src="/__waterrise/client.js" data-test></script>
</body></html>
"""


def serve(service_port: int, slug: str, item_id: str, page: str = PAGE) -> tuple[ThreadingHTTPServer, int]:
    """The demo app on a free port; the caller shuts it down."""
    token = apps.read_token(item_id)["token"]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _proxy(self):
            rest = self.path[len("/__waterrise/"):]
            length = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(length) if length else None
            req = urllib.request.Request(f"http://127.0.0.1:{service_port}/app/{slug}/{item_id}/{rest}",
                                         data=data, method=self.command)
            for k in ("Content-Type", "Origin", "X-Filename", "Sec-Fetch-Site"):
                if self.headers.get(k):
                    req.add_header(k, self.headers[k])
            req.add_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    body, status, ctype = r.read(), r.status, r.headers.get("Content-Type", "")
            except urllib.error.HTTPError as e:
                body, status, ctype = e.read(), e.code, e.headers.get("Content-Type", "")
            try:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass                    # the browser went away during a long-poll

        def do_GET(self):
            if self.path.startswith("/__waterrise/"):
                return self._proxy()
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_PUT = do_DELETE = _proxy

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


# --------------------------------------------------------------------------- #
# standalone, as an app item's `run` (tests/try_restart.py, p-waaxaw s6-6)
# --------------------------------------------------------------------------- #

# A dev server's page reloads when the server comes back after a restart; so
# does this one: it polls the server's boot id and reloads when it changes.
RELOADS = """<script>
  (function () {
    let boot = null;
    setInterval(async () => {
      try {
        const now = await (await fetch('/__demo/boot', { cache: 'no-store' })).text();
        if (boot === null) boot = now; else if (now !== boot) location.reload();
      } catch (e) { /* down for the restart */ }
    }, 1000);
  })();
</script>
"""


def main(argv: list[str]) -> None:
    """python3 -m tests.appdemo PORT SERVICE_PORT SLUG A-ID (the checkout on PYTHONPATH): the demo app on PORT
    until it is stopped, with WATERRISE_STATE_DIR naming the service's state."""
    import os
    import time
    port, service_port, slug, item_id = int(argv[0]), int(argv[1]), argv[2], argv[3]
    boot = f"{os.getpid()}-{time.time()}"
    page = PAGE.replace('<script src="/__waterrise/client.js" data-test></script>',
                        RELOADS + '<script src="/__waterrise/client.js"></script>')
    srv, _ = serve(service_port, slug, item_id, page)
    srv.shutdown()
    srv.server_close()
    H = srv.RequestHandlerClass
    get = H.do_GET

    def do_get(self):
        if self.path == "/__demo/boot":
            body = boot.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        return get(self)
    H.do_GET = do_get
    live = ThreadingHTTPServer(("127.0.0.1", port), H)
    live.daemon_threads = True
    print(f"demo app on http://127.0.0.1:{port}/", flush=True)
    live.serve_forever()


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
