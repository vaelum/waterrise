"""The planning service: one process per user, every registered repository.

Started detached by `planning serve` (client.py), never by hand:

    python -P -c <boot> <src> <port> <state dir>

Pages (one shell, rendered by app.js):

    /                      every repository, and what waits on the user
    /r/<slug>/             one repository's items by folder
    /r/<slug>/i/<id>       one item, interactive
    /r/<slug>/m/<path>     a Markdown file under planning/, read-only
    /r/<slug>/f/<path>     any file under planning/, as is (sandboxed)
    /r/<slug>/<id>/report.html
                           a report's document, for the frame on its page: its
                           own scripts run, with an opaque origin and nothing
                           remote, so it cannot reach this service or the token.
                           A linked report's is sent on to /a/<its file name>
    /r/<slug>/<id>/a/<path>
                           a linked report's folder (its `source`'s, and below):
                           the document itself, with the picker, and the files
                           it loads, read-only; nothing above that folder, no
                           dot-file, nothing a symlink leads out to

API (JSON):

    GET    /api/health
    GET    /api/events?scope=index|repo&slug=<slug>   Server-Sent Events: `hello`
                                          (the version) and `change`, whenever a
                                          file behind that page changes
    GET    /api/events?scope=all          one stream for every page: `change`
                                          carries {index, slugs}, the repositories
                                          whose files changed. The pages share it
                                          through a SharedWorker (events.js), since
                                          a browser opens six connections per host
                                          and a stream per tab would use them up
    POST   /api/r/<slug>/capture/<a-id>           token: {comment}; what the running app
                                          shows of the comment's element (appserve.py)
    POST   /api/shutdown                          token
    POST   /api/restart                           token: the same process starts again,
                                                  reading its code anew (after an install)
    GET    /api/update[?fetch=1]                  where waterrise was installed from, and
                                                  whether that checkout is behind (selfupdate.py)
    POST   /api/update                            token: pull that checkout, install it, restart
    GET    /api/repos
    POST   /api/repos                             token: register {path, planning, name, home?};
                                                  a central project's planning is placed
                                                  in the central repository
    PUT    /api/repos/<slug>/home                 token: {home, planning}, after `projects home`
                                                  has carried the folder there
    DELETE /api/repos/<slug>                      token, or the header if the path is gone
    GET    /api/r/<slug>                          the repository's items, in lane order,
                                          with what each plan needs and is needed by
    GET    /api/r/<slug>/item/<id>                one item, its answers and its state
    GET    /api/r/<slug>/file/<path>              a file's text
    PUT    /api/r/<slug>/decision/<id>/<local>    {selected, text}
    PUT    /api/r/<slug>/step/<id>/<local>        {state: "done" | "open"}  (user steps)
    PUT    /api/r/<slug>/approval/<id>/<local>    {verdict, note}           (gated steps)
    PUT    /api/r/<slug>/approval/<id>            {verdict, note}           (the plan)
    POST   /api/r/<slug>/comment/<id>             {on, text, anchor?}: a new thread; anchor,
                                          on a report only, is the element it is on:
                                          {selector, text, tag} from report-pick.js
    POST   /api/r/<slug>/comment/<id>/<c…>        {text}: the user's reply; reopens it
    PUT    /api/r/<slug>/comment/<id>/<c…>        {resolved}: the user resolves or reopens it
    POST   /api/r/<slug>/app-run/<a-id>/start     {command}: Start app on an app item's page
    POST   /api/r/<slug>/app-run/<a-id>/stop      Stop app there (appserve.page_request)
    PUT    /api/r/<slug>/worktree/<id>            {name}: assign a plan to a worktree;
                                          null for none
    PUT    /api/r/<slug>/order/<folder>           {ids}: the folder's items, in the
                                          order the user dragged them to
    PUT    /api/r/<slug>/move/<id>                {folder, ids?}: move the item to
                                          another lane if that folder's rules allow
                                          it (409 and why, if not); ids is the new
                                          lane's order with it

A running app's page (p-waaxaw), through its dev server and with the app's
token; appserve.py has the routes and their rules:

    /app/<slug>/<a-id>/…                  client.js, comments, replies, the
                                          user's resolve, uploads, events

Who may do what:

- It binds 127.0.0.1 only, and the Host header must name it (DNS rebinding).
- Every write needs the header X-Waterrise and, if the browser sends an
  Origin, this server's own. A web page elsewhere cannot send a custom header
  without a CORS preflight, and none is ever answered.
- The control API (register, forget, shutdown) needs the token from the 0600
  file, so another account on the machine cannot make the service read one of
  this user's directories.
- Pages carry a Content-Security-Policy without inline script; files under /f/
  are sandboxed. Only files under a registered planning folder are served.
- A body is at most 256 KiB; answers are written atomically, one entry at a time.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import mimetypes
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from . import answers as answers_mod
from . import appserve, supervise
from . import attachments as attachments_mod
from . import central, context, dirs, layout, lock
from . import check as check_mod
from . import folder as folder_mod
from .client import API, HEADER, SERVICE
from .state import (RUN_ON, compare_plans, compare_steps, decision_local, execution, plan_approval, satisfied,
                    step_approval, summarize)
from . import protocol as protocol_mod
from . import selfupdate
from . import worktrees as worktrees_mod
from . import stops as stops_mod
from . import working as working_mod
from .errors import WaterriseError
from .types import (ID_RE, LOCAL_RE, PROTOCOLS_FOLDER, REPORTS_FOLDER, STATE_FOLDERS, jsonable, plan_hash,
                    plan_snapshot, step_hash, step_snapshot)
from .proc import hidden

STATIC = Path(__file__).resolve().parent / "static"
ASSETS = ("app.css", "app.js", "events.js", "marked.min.js", "marked.LICENSE.md",
          "geist.woff2", "geist-mono.woff2", "geist.LICENSE.txt")
MAX_BODY = 256 * 1024
# frame-ancestors: no web page may frame a page (a click it hides would be the
# page's own write); VS Code's webviews may, for the extension's page tab
# (vscode/lib/panel.js). Those schemes are VS Code's own: no site has them.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors vscode-webview: vscode-file:")
# A report's document (report-scripts, amos, 2026-10-18: scripts allowed,
# sandboxed). `sandbox allow-scripts` without allow-same-origin gives it an
# opaque origin wherever it is opened, framed by the page or on its own;
# `default-src 'none'` leaves it no fetch, no remote script, style, font or
# image, and no way to send anything out; only the page may frame it.
# frame-ancestors is checked against every frame above it, not only its parent:
# in the VS Code extension's tab the page is itself framed by VS Code's
# webview, so those schemes are allowed here as in CSP, or every report there
# is a blank frame.
REPORT_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
              "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; "
              "base-uri 'none'; form-action 'none'; frame-ancestors 'self' vscode-webview: vscode-file:")
# A comment's id in its thread's address: c1, c2, …
ID_LOCAL_COMMENT = re.compile(r"^c[0-9]{1,6}$")


def linked_csp(prefix: str) -> str:
    """REPORT_CSP for a linked report (assets = folder, p-ztka5f): its
    scripts, styles, images, fonts and media may also come from its own folder,
    `prefix` (http://host/r/<slug>/<id>/a/), and from nowhere else. The origin
    is spelled out: in a sandboxed document 'self' is not this service."""
    return (f"sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' {prefix}; "
            f"style-src 'unsafe-inline' {prefix}; img-src data: blob: {prefix}; font-src data: {prefix}; "
            f"media-src data: blob: {prefix}; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'self' vscode-webview: vscode-file:")


def report_doc(f: folder_mod.Folder, it: folder_mod.Item) -> tuple[Path | None, str | None]:
    """A report's document as the service may read it: (the file, None), or
    (None, why not): a stored one outside reports/ or missing, a linked one
    whose source is refused (check.linked_source) or missing."""
    if "source" in it.data:
        doc, why = check_mod.linked_source(it, f)
        if doc is None:
            return None, why or "its source is refused"
        if not doc.is_file():
            return None, f"its source {it.data.get('source')} does not exist"
        return doc, None
    doc = check_mod.report_document(it, f).resolve()
    if not doc.is_relative_to(it.path.parent.resolve()):
        return None, f"file = {it.data.get('file')!r} is outside {REPORTS_FOLDER}/"
    if not doc.is_file():
        return None, f"its document {doc.name} does not exist"
    return doc, None


def report_fields(f: folder_mod.Folder, it: folder_mod.Item) -> dict:
    """What a report's entry says of its document, in the item view and in a
    plan's list of reports alike: `linked` (a `source` in the project, not a
    file beside the sidecar), `source` as written, `source_path` (resolved,
    or null when refused), and `document_problem`: null, or why there is
    nothing to show (missing, or a source that is refused)."""
    linked = "source" in it.data
    src = it.data.get("source") if linked else None
    path = check_mod.linked_source(it, f)[0] if linked else None
    _, problem = report_doc(f, it)
    return {"linked": linked, "source": src if isinstance(src, str) else None,
            "source_path": str(path) if path is not None else None, "document_problem": problem}


def with_picker(html: bytes) -> bytes:
    """A report's document with the element picker at its end
    (static/report-pick.js): the frame's half of comments on an element. It is
    inline because REPORT_CSP allows no script from anywhere; after the
    document's own end, so the report's markup is all there when it runs."""
    script = (STATIC / "report-pick.js").read_bytes()
    return html + b"\n<script>\n" + script.replace(b"</", b"<\\/") + b"</script>\n"


def _version() -> str:
    from . import __version__

    h = hashlib.sha256()
    for name in ASSETS:
        h.update((STATIC / name).read_bytes())
    return f"{__version__}-{h.hexdigest()[:8]}"


# --------------------------------------------------------------------------- #
# the registry
# --------------------------------------------------------------------------- #

class Registry:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.repos: list[dict] = []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.repos = [r for r in data.get("repos", []) if isinstance(r, dict) and r.get("path")]
        except (OSError, ValueError, AttributeError):
            self.repos = []

    def save(self) -> None:
        answers_mod.write(self.path, {"repos": self.repos})

    def by_slug(self, slug: str) -> dict | None:
        return next((r for r in self.repos if r.get("slug") == slug), None)

    def register(self, path: str, planning: str, name: str, home: str | None = None) -> dict:
        """Register a project, or update its planning folder. A project keeps
        its home: moving it between homes is `projects home`, not this. A
        linked worktree registers its main checkout: one entry per repository."""
        repo = Path(path).resolve()
        place = context.locate(repo)
        if place and place.linked:
            planning = str(place.in_main(Path(planning).resolve()))
            repo = place.in_main(repo)
        with self.lock:
            for r in self.repos:
                if Path(r["path"]) == repo:
                    have = r.get("home") or "repo"
                    if home and home != have:
                        raise HomeConflict(f"{r['slug']} plans in its {'repository' if have == 'repo' else 'central home'}"
                                           f" already")
                    if have == "repo":
                        r["planning"] = planning
                    r.setdefault("home", have)
                    self.save()
                    return r
            base = re.sub(r"[^a-z0-9-]+", "-", (name or repo.name).lower()).strip("-") or "repo"
            taken = {r.get("slug") for r in self.repos}
            slug = base
            if slug in taken:
                slug = f"{base}-{re.sub(r'[^a-z0-9-]+', '-', repo.name.lower()).strip('-')}"
            n = 2
            while slug in taken:
                slug = f"{base}-{n}"
                n += 1
            home = home or "repo"
            if home == "central":
                central.ensure()
                planning = str(central.planning_for(slug))
            entry = {"path": str(repo), "planning": planning, "name": name or repo.name, "slug": slug,
                     "home": home, "common": _git_common(repo), "added": answers_mod.now()}
            self.repos.append(entry)
            self.save()
            return entry

    def collapse_worktrees(self) -> list[str]:
        """One entry per repository, for a registry written when a linked
        worktree could be its own project. An entry of a linked worktree goes
        if its main checkout is registered; otherwise it becomes the main
        checkout's. Nothing on disk changes. What was done, for the log."""
        said: list[str] = []
        with self.lock:
            paths = {Path(r["path"]) for r in self.repos}
            kept: list[dict] = []
            for r in self.repos:
                old = Path(r["path"])
                place = context.locate(old) if old.is_dir() else None
                if not place or not place.linked:
                    kept.append(r)
                    continue
                main = place.in_main(old)
                if main in paths:
                    if (r.get("home") or "repo") == "central":
                        # Its plans are only here; dropping it would hide them.
                        said.append(f"kept {r.get('slug')}: {old} is a worktree of {main}, "
                                    f"but plans in its own central home")
                        kept.append(r)
                    else:
                        said.append(f"dropped {r.get('slug')}: {old} is a worktree of {main}")
                    continue
                r["path"] = str(main)
                if (r.get("home") or "repo") == "repo" and r.get("planning"):
                    r["planning"] = str(place.in_main(Path(r["planning"])))
                paths.add(main)
                said.append(f"{r.get('slug')} is now {main}: {old} is a worktree of it")
                kept.append(r)
            if said:
                self.repos = kept
                self.save()
        return said

    def set_home(self, slug: str, home: str, planning: str) -> dict | None:
        with self.lock:
            entry = self.by_slug(slug)
            if entry is None:
                return None
            entry["home"], entry["planning"] = home, planning
            self.save()
            return entry

    def set_worktrees(self, slug: str, value: str | None) -> dict | None:
        """This machine's worktree folder for a project, over its planning.toml;
        None removes it, so planning.toml counts again."""
        with self.lock:
            entry = self.by_slug(slug)
            if entry is None:
                return None
            if value is None:
                entry.pop("worktrees", None)
            else:
                entry["worktrees"] = value
            self.save()
            return entry

    def forget(self, slug: str) -> bool:
        with self.lock:
            before = len(self.repos)
            self.repos = [r for r in self.repos if r.get("slug") != slug]
            if len(self.repos) != before:
                self.save()
                return True
            return False


class HomeConflict(Exception):
    """A registration that would change a project's home."""


def _git_common(repo: Path) -> str:
    """The git common directory, so worktrees group under their main checkout."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute",
                              "--git-common-dir"], capture_output=True, text=True, timeout=5, encoding="utf-8",
                              stdin=subprocess.DEVNULL, **hidden())
        if out.returncode == 0:
            return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return str(repo)


def _head_file(repo: Path) -> Path | None:
    """The HEAD file of the checkout `repo` is in: `.git/HEAD`, or in a linked
    worktree the one its `.git` file points to."""
    for d in (repo, *repo.parents):
        dot = d / ".git"
        if dot.is_dir():
            return dot / "HEAD"
        if dot.is_file():
            text = dot.read_text(encoding="utf-8", errors="replace").strip()
            if not text.startswith("gitdir:"):
                return None
            return (d / text[len("gitdir:"):].strip()).resolve() / "HEAD"
    return None


def _branch(repo: Path) -> str:
    """The branch checked out in `repo`, "" when detached or not a repository.

    Read from the HEAD file, not asked of git: every /api/repos asked it for
    every project, and on Windows a git process costs a good part of a second
    (a project list took 1.4–2.2 s, 0.2 s once read). Git only when the file
    says something this does not know."""
    try:
        head = _head_file(repo)
        if head is not None:
            text = head.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("ref: refs/heads/"):
                return text[len("ref: refs/heads/"):]
            if len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text):
                return ""                       # detached, as `git branch --show-current` says
    except OSError:
        pass
    try:
        out = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"],
                             capture_output=True, text=True, timeout=5, encoding="utf-8",
                             stdin=subprocess.DEVNULL, **hidden())
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


# --------------------------------------------------------------------------- #
# views
# --------------------------------------------------------------------------- #

def _folder(entry: dict) -> folder_mod.Folder:
    return folder_mod.read(Path(entry["planning"]), central.git_root(entry))


# ---- what the pages read, kept while nothing behind it changes (p-pw7ft8 s3-3) ---- #
#
# Only what the planning folders decide is kept: the folder as read, and its check
# report. The key is the signature the change events use (every file under the
# watched planning folders, protocols included), the registry entry, the top
# .gitignore and, for the report, today's date. What git says (the branch, the
# worktrees and their state) is asked on every request, since it changes without
# a planning file changing. Writes read the folder fresh. In memory only: one
# entry per project, gone with the service.

_views_lock = threading.Lock()
_kept: dict[tuple[str, str], tuple[tuple, object]] = {}


def _view_key(entry: dict, signature: str | None = None) -> tuple:
    """Without the protocols' bytes: an agent's `waterrise run` appends to one on
    every line of output, and nothing kept here is read from them (the folder
    read skips protocols/, the kept check leaves them out). A protocol that is
    added still counts."""
    root = Path(entry["path"])
    return (json.dumps(entry, sort_keys=True, default=str), signature or _signature(entry, protocols=False),
            layout._stamp(root / ".gitignore"))


def _kept_or(entry: dict, what: str, key: tuple, make):
    slot = (entry["slug"], what)
    with _views_lock:
        hit = _kept.get(slot)
    if hit is not None and hit[0] == key:
        return hit[1]
    value = make()
    with _views_lock:
        _kept[slot] = (key, value)
    return value


def _folder_view(entry: dict, key: tuple | None = None) -> folder_mod.Folder:
    """The folder for a page to read, the same object while nothing changed.
    Never for writing."""
    return _kept_or(entry, "folder", key or _view_key(entry), lambda: _folder(entry))


def _check_view(entry: dict, f: folder_mod.Folder, key: tuple) -> check_mod.Report:
    """The check a page shows: everything but the protocols kept on `key`, and
    what the protocols say asked now, so a credential in a growing protocol
    shows at once without checking the whole folder again per line."""
    kept = _kept_or(entry, "check", (*key, _dt.date.today().isoformat()),
                    lambda: check_mod.run(f, git=False, protocols=False))
    order = {"error": 0, "warn": 1, "info": 2}
    findings = sorted([*kept.findings, *check_mod.protocol_findings(f)],
                      key=lambda x: (x.file, order.get(x.level, 3), x.line or 0))
    return check_mod.Report(folder=f, findings=findings, counts=kept.counts,
                            waiting_user=kept.waiting_user, waiting_agent=kept.waiting_agent)


def forget_views() -> None:
    with _views_lock:
        _kept.clear()


def _watched(entry: dict) -> list[Path]:
    """The planning folders behind a project's pages: its own, and each worktree's
    under `worktrees/`, where a plan can live."""
    planning = Path(entry["planning"])
    if not planning.is_dir():
        return [planning]
    return [planning, *(h.planning for h in folder_mod.worktree_homes(planning.resolve(), central.git_root(entry).resolve()))]


def _signatures(entry: dict, *, protocols: bool = True) -> tuple[str, str]:
    """(the plan's, the plan's with every protocol byte), from one walk; without
    `protocols` the second is the first."""
    pairs = [_tree_signatures(p, protocols=protocols) for p in _watched(entry)]
    return "".join(a for a, _ in pairs), "".join(b for _, b in pairs)


def _signature(entry: dict, *, protocols: bool = True) -> str:
    return _signatures(entry, protocols=protocols)[1]


_ticks: dict[tuple, tuple[float, tuple[str, str]]] = {}
_ticks_lock = threading.Lock()


def _tick_signatures(entry: dict, *, protocols: bool = True) -> tuple[str, str]:
    """`_signatures` for the change streams: computed once for every stream that
    asks within the same half tick, so many open tabs cost one walk. Only for
    the streams: a page's request reads `_signature` itself, so it always sees
    its own write (p-pw7ft8 s3-4)."""
    key = (entry.get("slug"), entry.get("planning"), protocols)
    now = time.monotonic()
    with _ticks_lock:
        hit = _ticks.get(key)
    if hit is not None and now - hit[0] < Handler.EVENT_TICK / 2:
        return hit[1]
    sig = _signatures(entry, protocols=protocols)
    with _ticks_lock:
        _ticks[key] = (now, sig)
    return sig


def _tick_signature(entry: dict, *, protocols: bool = True) -> str:
    return _tick_signatures(entry, protocols=protocols)[1]


class _Watch:
    """One walk of every planning folder per tick, for all of a server's open
    change streams. Each stream used to walk for itself, sharing a walk only
    with one that asked in the same quarter second; with a stream per VS Code
    window beside the pages' one, five streams kept the service at 60% of a core
    (2026-11-28). Now a thread walks while any stream is open and each stream
    reads the latest walk, so the cost does not grow with the streams.

    A walk that takes long waits as long again before the next: on a slow disk
    the walking stays at most half the service's time."""

    def __init__(self, registry: "Registry"):
        self.registry = registry
        self.cond = threading.Condition()
        self.gen = 0
        self.sigs: dict[str, tuple[str, str]] = {}
        self.users = 0
        self.thread: threading.Thread | None = None

    def join(self, server) -> None:
        with self.cond:
            self.users += 1
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, args=(server,), daemon=True)
                self.thread.start()

    def leave(self) -> None:
        with self.cond:
            self.users -= 1

    def walk(self) -> dict[str, tuple[str, str]]:
        sigs = {r["slug"]: _signatures(r) for r in self.registry.repos}
        reg = _etag(self.registry.path)
        # A plan an agent starts or stops working, or waits on: every page
        # looks again (rare: not on every heartbeat, see working.signature).
        # The same for a stop asked of them, told and done (stops.py).
        on = working_mod.signature(working_mod.read())
        stops = stops_mod.signature()
        on = f"{on}|{stops}" if stops else on
        if on:
            sigs = {k: (a + "|" + on, b + "|" + on) for k, (a, b) in sigs.items()}
        sigs[""] = (reg + on, reg + on)
        return sigs

    def _run(self, server) -> None:
        while True:
            with self.cond:
                if self.users <= 0 or getattr(server, "stopping", False):
                    self.thread = None
                    self.cond.notify_all()
                    return
            began = time.monotonic()
            try:
                sigs = self.walk()
            except Exception as e:  # noqa: BLE001 - a registry being rewritten: the next tick reads it
                sys.stderr.write(f"{answers_mod.now()} change walk failed: {type(e).__name__}: {e}\n")
                sigs = self.sigs
            took = time.monotonic() - began
            with self.cond:
                self.sigs, self.gen = sigs, self.gen + 1
                self.cond.notify_all()
            time.sleep(max(server.RequestHandlerClass.EVENT_TICK, took))

    def after(self, gen: int, timeout: float) -> tuple[int, dict[str, tuple[str, str]]]:
        """The first walk after `gen`, or the latest one when `timeout` passes."""
        with self.cond:
            self.cond.wait_for(lambda: self.gen > gen or self.thread is None, timeout)
            return self.gen, self.sigs


_watches_lock = threading.Lock()


def _watch(server) -> _Watch:
    with _watches_lock:
        w = getattr(server, "watch", None)
        if w is None:
            w = server.watch = _Watch(server.RequestHandlerClass.registry)
        return w


def _home_view(home: folder_mod.Home | None, known: list) -> dict | None:
    """Where a plan lives, when that is a worktree: its name, branch and path."""
    if home is None:
        return None
    branch = next((w.branch for w in known if w.path == home.checkout), None)
    return {"name": home.name, "branch": branch, "path": str(home.checkout)}


def thread_view(c: dict) -> dict:
    out = {"id": c.get("id"), "on": c.get("on") or "", "target": answers_mod.comment_target(c),
           "text": c.get("text"), "at": c.get("at"), "waits_on": answers_mod.waits_on(c),
           "resolved": c.get("resolved"), "count": len(answers_mod.messages(c))}
    if c.get("claimed") and not c.get("resolved"):
        out["claimed"] = c["claimed"]
    if c.get("legacy"):
        out["legacy"] = c["legacy"]
    if not c.get("resolved"):
        out["replies"] = c.get("replies") or []
    return out


def repo_view(entry: dict, *, deep: bool = True) -> dict:
    missing = not Path(entry["planning"]).is_dir()
    out = {"slug": entry["slug"], "name": entry.get("name"), "path": entry["path"],
           "common": entry.get("common"), "missing": missing, "home": entry.get("home") or "repo",
           "planning": entry["planning"]}
    root = Path(entry["path"])
    out["worktree_count"] = worktrees_mod.count(root)
    if missing:
        return out
    key = _view_key(entry)
    f = _folder_view(entry, key)
    known = worktrees_mod.read(root) if deep else None
    out["typed"] = f.typed
    out["user"] = f.user
    out["branch"] = _branch(Path(entry["path"]))
    items, waiting = [], []
    ids = f.by_id()
    needed_by: dict[str, list[str]] = {}
    for it in f.items:
        for ref in _needs(it):
            needed_by.setdefault(ref.split("/", 1)[0], []).append(it.id)
    for it in f.items:
        if not it.parsed or not it.id:
            items.append({"id": it.id, "file": it.rel, "folder": it.folder, "title": it.title,
                          "kind": it.kind, "broken": True})
            continue
        ans = f.answers(it.id)
        s = summarize(it, ans, plan_approval_required=f.plan_approval, ids=ids).as_json()
        s["rank"] = folder_mod.rank(ans, it.folder)
        if it.kind == "report" and isinstance(it.data.get("source"), str):
            # A linked report (p-ztka5f s2-4): its card says so, and names the file.
            s["linked"], s["source"] = True, it.data["source"]
        if known is not None:
            s["worktree"] = worktrees_mod.where(root, f.assignment(it.id), known)
            s["home"] = _home_view(it.home, known)
        # What has to be done before this plan can start, and what waits on it.
        s["needs"] = []
        for ref in _needs(it):
            target = ids.get(ref.split("/", 1)[0])
            s["needs"].append({"ref": ref, "id": target.id if target else None,
                               "title": target.title if target else None,
                               "folder": target.folder if target else None,
                               "done": satisfied(ref, it, ids)})
        s["needed_by"] = list(dict.fromkeys(needed_by.get(it.id, [])))
        if it.kind == "report":
            s["about"] = str(it.data.get("about") or "").split("/")[0] or None
        # The user's threads, for the extension's Comments view: whole while
        # open, a line each once resolved.
        s["threads"] = [thread_view(c) for c in ans.get("comments", []) if isinstance(c, dict)]
        # The lanes it may be dragged to, and why not the others: the same
        # rules `planning move` checks, so the page can refuse a drop up front.
        if it.folder in STATE_FOLDERS:
            s["moves"] = {lane: check_mod.folder_rules(it, lane, ans, plan_approval_required=f.plan_approval)
                          for lane in STATE_FOLDERS if lane != it.folder}
        items.append(s)
        if s["for_user"]:
            waiting.append({"id": it.id, "title": it.title, "for_user": s["for_user"]})
    # An agent on a plan now (working.py): from the waterrise MCP server's heartbeats.
    on = working_mod.for_repo(entry["path"], [s.get("id") for s in items if s.get("id")], working_mod.read())
    for s in items:
        if s.get("id") in on:
            s["working"] = on[s["id"]]
    out["items"] = items
    out["waiting"] = waiting
    out["legacy"] = f.legacy
    out["forms"] = f.forms
    if known is not None:
        wf = worktrees_mod.folder_of(root)
        states = worktrees_mod.states(root, [w for w in known if w.assignable])
        out["worktree_folder"] = {"rel": wf.rel, "path": str(wf.path), "source": wf.source, "problem": wf.problem}
        out["worktrees"] = [
            {"name": w.name, "path": str(w.path), "branch": w.branch, "main": w.main,
             **states[w.path],
             "plans": [i["id"] for i in items if w.name in ((i.get("worktree") or {}).get("name"),
                                                             (i.get("home") or {}).get("name"))]}
            for w in known if w.assignable]
    rep = _check_view(entry, f, key) if f.typed else None
    if deep and rep is not None:
        out["errors"] = rep.errors
        out["warnings"] = rep.warnings
    out["check"] = check_summary(f, rep)
    return out


def stop_view(repos: list[dict]) -> dict:
    """For the overview's "Stop work and push current state": the agents it
    would reach now, and what came of the last one, each with its project's slug."""
    known = {working_mod._key(r["path"]): r for r in repos}

    def named(x: dict) -> dict:
        r = known.get(working_mod._key(x["repo"])) or {}
        return {"slug": r.get("slug"), "project": r.get("name") or Path(x["repo"]).name, "id": x["id"]}
    beats = working_mod.read(working_for=stops_mod.REACH)
    open_ = stops_mod.pending()
    return {"agents": [{**named(b), "state": b["state"], "session": b["pid"],
                        "asked": any(e["pid"] == b["pid"] and stops_mod.same(e, b["repo"], b["id"]) for e in open_)}
                       for b in beats],
            "stops": [{**named(e), **{k: e[k] for k in ("state", "at", "saved", "note")}} for e in stops_mod.view()]}


CHECK_SHOWN = 200


def check_summary(f: folder_mod.Folder, rep: check_mod.Report | None) -> dict:
    """A project's check findings for the overview (p-waaxaw s9-1): its errors
    and warnings, errors first, each with the item it is about."""
    if rep is None:
        return {"errors": 0, "warnings": 0, "findings": [], "more": 0}
    by_file = {it.rel: it.id for it in f.items if it.id}
    rows = []
    for x in rep.findings:
        if x.level not in ("error", "warn"):
            continue
        item = by_file.get(x.file)
        m = re.match(r"^answers/([a-z]-[0-9a-z]{6})\.json$", x.file or "")
        if item is None and m:
            item = m.group(1)
        rows.append({**x.as_json(), "item": item})
    rows.sort(key=lambda r: (r["level"] != "error", r["file"] or "", r["line"] or 0))
    return {"errors": sum(r["level"] == "error" for r in rows), "warnings": sum(r["level"] == "warn" for r in rows),
            "findings": rows[:CHECK_SHOWN], "more": max(0, len(rows) - CHECK_SHOWN)}


def _needs(it: folder_mod.Item) -> list[str]:
    """An item's references to other items in its `needs`: whole plans, or
    a step or phase in one (`p-4k7x2m/s2-1`)."""
    if not it.parsed or not it.id:
        return []
    return [r for r in it.data.get("needs", []) or []
            if isinstance(r, str) and ID_RE.match(r.split("/", 1)[0])]


# What a broken sidecar still says plainly: read with a pattern, not TOML, so a
# typo elsewhere in the file doesn't take the report off its plan's page.
_RAW_FIELD = {k: re.compile(rf'^\s*{k}\s*=\s*"([^"\n]*)"', re.M) for k in ("id", "about", "title")}


def _raw(text: str, key: str) -> str:
    m = _RAW_FIELD[key].search(text)
    return m.group(1) if m else ""


def plan_reports(f: folder_mod.Folder, plan: folder_mod.Item) -> list[dict]:
    """Every report that belongs to `plan`, for its page (which, amos
    2026-10-24): those whose `about` names it or one of its steps, and those
    the plan names in `related` or `context`. A sidecar that doesn't parse is
    listed as broken, never left out; a report the plan names that doesn't
    exist is listed as missing."""
    named = {}
    for key in ("related", "context"):
        refs = plan.data.get(key) or []
        for ref in refs if isinstance(refs, list) else []:
            if isinstance(ref, str) and ref.startswith("h-"):
                named.setdefault(ref.split("/", 1)[0], key)
    out, seen = [], set()
    for r in f.items:
        if r.folder != REPORTS_FOLDER or not r.rel.endswith(".toml"):
            continue
        rid = r.id if r.parsed else _raw(r.text, "id")
        about = str(r.data.get("about") or "") if r.parsed else _raw(r.text, "about")
        links = []
        if about.split("/", 1)[0] == plan.id:
            links.append("step" if "/" in about else "about")
        if rid in named:
            links.append("named")
        if not links:
            continue
        seen.add(rid)
        entry = {"id": rid or None, "links": links, "step": about.split("/", 1)[1] if "/" in about else None,
                 "file": r.rel, "broken": not r.parsed}
        if r.parsed:
            entry |= {"title": r.title, "summary": r.data.get("summary", ""),
                      "updated": jsonable(r.data.get("updated")), "state": r.data.get("state", "finished"),
                      **report_fields(f, r)}
        else:
            entry |= {"title": _raw(r.text, "title") or r.name,
                      "problem": next((p.message for p in r.problems), "cannot be read")}
        out.append(entry)
    for rid, key in named.items():
        if rid not in seen:
            out.append({"id": rid, "links": ["named"], "missing": True, "file": None, "broken": False,
                        "title": None, "step": None, "named_in": key})
    return out


def _approval_view(a, compare) -> dict:
    """An approval as the page reads it: what changed instead of both snapshots,
    which would send a whole plan twice on every load."""
    view = {k: getattr(a, k) for k in ("status", "verdict", "at", "note", "sha256", "current")}
    if a.status == "stale":
        view["changes"] = compare(a.snapshot, a.now)
    return view


TIMELINE = 200      # entries a plan's page shows; the rest are counted


def timeline(it: folder_mod.Item, notes: list[dict]) -> tuple[list[dict], int]:
    """A plan's `[[log]]` and its steps' protocol notes, newest first
    (p-pw7ft8, decision `logs`). A log entry has a day but no time; it goes at
    the time of its step's last note that day, which is when it was written,
    or, without one, just after the log entry before it. The newest TIMELINE
    entries, and how many more."""
    last: dict[tuple[str, str], str] = {}
    for n in notes:
        key = (n["step"], n["at"][:10])
        last[key] = max(last.get(key, ""), n["at"])
    rows = [{"kind": "note", **n} for n in notes]
    before = ""                 # the log is written in order: no entry is older than the one above it
    for i, entry in enumerate(it.data.get("log") or []):
        if not isinstance(entry, dict):
            continue
        day = str(entry.get("on") or "")
        step = str(entry.get("step") or "")
        at = last.get((step, day)) or (before if before[:10] == day else f"{day} 00:00:00")
        at = max(at, before) if before[:10] == day else at
        before = at
        rows.append({"kind": "log", "at": at, "day": day, "step": step or None,
                     "text": str(entry.get("text") or ""), "commit": entry.get("commit"), "n": i})
    # Newest first; at the same moment the log, written after the note, first.
    rows.sort(key=lambda r: (r["at"], r["kind"] == "log", r.get("n", 0)), reverse=True)
    return rows[:TIMELINE], max(0, len(rows) - TIMELINE)


# A user step's `run`, started by its ▶ Run (p-ztka5f s1-7, decision
# `run-where` = service): (main checkout, item id, step) -> its process.
RUNS: dict[tuple[str, str, str], subprocess.Popen | None] = {}
RUNS_LOCK = threading.Lock()
STOPPED: set[tuple[str, str, str]] = set()


def _own_group() -> dict:
    """A run starts its own process group, so Stop ends what it started too."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _stop(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdin=subprocess.DEVNULL, capture_output=True, **hidden())
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        proc.terminate()


def _run_key(entry: dict, item_id: str, step: str) -> tuple[str, str, str]:
    return (str(Path(entry["path"])), item_id, step)


def running_steps(entry: dict, item_id: str) -> list[str]:
    with RUNS_LOCK:
        return sorted(k[2] for k in RUNS if k[:2] == (str(Path(entry["path"])), item_id))


from .supervise import shell_argv  # noqa: E402  (a step's run and an app's, alike)


def run_views(entry: dict, it: folder_mod.Item) -> dict:
    """Each user step with a `run`: the hash the page sends back with ▶ Run, so
    only the command it shows runs, and whether it runs now."""
    now = set(running_steps(entry, it.id))
    return {s["id"]: {"sha256": step_hash(s), "running": s["id"] in now}
            for s in it.steps() if s.get("by") == "user" and isinstance(s.get("run"), str) and s.get("id")}


def item_view(entry: dict, item_id: str) -> dict | None:
    key = _view_key(entry)
    f = _folder_view(entry, key)
    it = f.get(item_id)
    if it is None:
        return None
    ans = f.answers(item_id)
    approvals = {}
    for s in it.steps():
        if s.get("gate"):
            a = step_approval(s, ans)
            approvals[s.get("id")] = _approval_view(a, compare_steps)
    view = {
        "repo": {"slug": entry["slug"], "name": entry.get("name")},
        "id": it.id, "kind": it.kind, "folder": it.folder, "file": it.rel,
        "data": jsonable(it.data), "answers": ans, "user": f.user,
        "plan_approval_required": f.plan_approval,
        "approvals": jsonable(approvals),
        "summary": summarize(it, ans, plan_approval_required=f.plan_approval, ids=f.by_id()).as_json(),
        "problems": [x.as_json() for x in _check_view(entry, f, key).findings
                     if x.file in (it.rel, f"answers/{it.id}.json") and x.level != "info"],
    }
    if it.kind == "app":
        view["app_live"] = appserve.live_view(entry, it.id, ans)
        # Who works its comments, as for a plan: the header shows it in place of Work comments.
        view["working"] = working_mod.for_repo(entry["path"], [it.id], working_mod.read()).get(it.id)
    if it.kind == "plan":
        view["working"] = working_mod.for_repo(entry["path"], [it.id], working_mod.read()).get(it.id)
        view["stopped"] = next((e for e in stops_mod.view() if stops_mod.same(e, entry["path"], it.id)), None)
        root = Path(entry["path"])
        known = worktrees_mod.read(root)
        view["worktree"] = worktrees_mod.where(root, f.assignment(item_id), known)
        view["home"] = _home_view(it.home, known)
        view["worktrees"] = [w.name for w in known if w.assignable]
        view["reports"] = plan_reports(f, it)
        view["protocols"] = protocol_mod.summaries(f.root, it.id)
        view["runs"] = run_views(entry, it)
        view["timeline"], view["timeline_older"] = timeline(it, protocol_mod.notes(f.root, it.id))
    if it.kind == "report":
        doc, _ = report_doc(f, it)
        version = int(doc.stat().st_mtime) if doc is not None else 0
        view |= report_fields(f, it)
        # A linked one is framed inside its asset route, so that the relative
        # URLs in it (style.css, img/a.png) are its folder's files.
        view["document"] = (f"/r/{entry['slug']}/{it.id}/a/{quote(doc.name)}?v={version}"
                            if view["linked"] and doc is not None
                            else f"/r/{entry['slug']}/{it.id}/report.html?v={version}")
        about = str(it.data.get("about") or "").split("/")[0]
        target = f.get(about) if about else None
        view["about"] = {"id": target.id, "title": target.title} if target else None
    if it.kind == "plan":
        pa = plan_approval(it, ans)
        view["plan_approval"] = jsonable(_approval_view(pa, compare_plans))
    return view


def _tree_signature(root: Path, *, protocols: bool = True) -> str:
    return _tree_signatures(root, protocols=protocols)[1]


def _tree_signatures(root: Path, *, protocols: bool = True) -> tuple[str, str]:
    """Names, sizes and mtimes of everything under `root`: changes when any
    file is written, added, moved or deleted. Polled, not inotify: stdlib-only.
    One `scandir` walk, which stats as it lists (p-pw7ft8 s3-4).

    Two hashes from the one walk. The first counts the protocols folder by the
    mtimes of its plan folders only: a protocol that is added shows, one that
    grows does not. The second also has every protocol's size and mtime, so a
    plan's page can tell "the plan changed" from "an agent's output grew" (what
    `waterrise run` writes on every line). Without `protocols` only the first is
    walked, and returned twice."""
    plan, full = hashlib.sha256(), hashlib.sha256()
    stack = [(str(root), False)]
    top = os.path.join(str(root), protocol_mod.FOLDER)
    seen = False
    while stack:
        d, inside = stack.pop()
        try:
            entries = sorted(os.scandir(d), key=lambda x: x.name)
        except OSError:
            continue
        seen = True
        for x in entries:
            if x.name.endswith(".lock") or x.name.endswith(".tmp"):
                continue
            try:
                # A real stat, not x.stat(): on Windows that is the listing's
                # cached copy, which lags a write and changes a folder's entry
                # when a file in it grows (p-pw7ft8 s5-2). On POSIX the two are
                # the same lstat.
                st = os.stat(x.path, follow_symlinks=False)
                is_dir = x.is_dir(follow_symlinks=False)
            except OSError:
                continue
            line = f"{x.path}:{st.st_mtime_ns}:{st.st_size};".encode()
            full.update(line)
            if not inside:
                plan.update(line)
            if is_dir:
                below = inside or d == top
                if not below or protocols:
                    stack.append((x.path, below))
    if not seen:
        plan.update(b"missing")
        full.update(b"missing")
    if not protocols:
        return plan.hexdigest(), plan.hexdigest()
    return plan.hexdigest(), full.hexdigest()


def _etag(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        try:
            st = p.stat()
            h.update(f"{p}:{st.st_mtime_ns}:{st.st_size};".encode())
        except OSError:
            h.update(f"{p}:-;".encode())
    return '"' + h.hexdigest()[:20] + '"'


# --------------------------------------------------------------------------- #
# the handler
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    server_version = "waterrise"
    registry: Registry
    port: int
    token: str
    version: str
    instance: str
    shell: bytes

    # ---- plumbing ---------------------------------------------------------- #

    def log_message(self, fmt: str, *args) -> None:
        # Writes and errors only; a line per poll would bury them.
        if self.command in ("PUT", "POST", "DELETE") or (len(args) > 1 and str(args[1])[:1] in "45"):
            sys.stderr.write(f"{_dt.datetime.now():%Y-%m-%d %H:%M:%S} {self.command} {self.path} "
                             f"{args[1] if len(args) > 1 else ''}\n")

    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json",
              extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        try:
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # It went away while it waited: a long-poll whose dev server restarted.
            self.close_connection = True

    def _json(self, status: int, obj: object, extra: dict | None = None) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode(), extra=extra)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _write_ok(self) -> bool:
        if self.headers.get(HEADER) != "1":
            self._error(403, f"missing {HEADER}")
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            self._error(403, "wrong Origin")
            return False
        return True

    def _authorized(self) -> bool:
        given = self.headers.get("Authorization", "")
        return secrets.compare_digest(given, f"Bearer {self.token}")

    def _read_body(self) -> bytes | None:
        """The request's body, read before anything is answered: on Windows a
        socket closed with unread data in it is reset, and the client gets a
        ConnectionAbortedError instead of the answer."""
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._error(400, "bad Content-Length")
            return None
        # An attachment's upload is its raw bytes, and may be larger (p-ztka5f s1-4).
        most = attachments_mod.MAX_SIZE if self._is_upload() else MAX_BODY
        if length > most:
            self.close_connection = True
            self._error(413, "body too large")
            return None
        return self.rfile.read(length) if length > 0 else b""

    def _is_upload(self) -> bool:
        parts = self._route()
        return self.command == "POST" and (len(parts) == 5 and parts[:2] == ["api", "r"] and parts[3] == "upload"
                                           or len(parts) == 4 and parts[0] == "app" and parts[3] == "upload")

    def _upload(self, entry: dict, item_id: str) -> None:
        """One file for a message the user is writing: kept in the state folder,
        its stored name returned; the message then names it."""
        if not ID_RE.match(item_id):
            return self._error(404, "no such item")
        if _folder(entry).get(item_id) is None:
            return self._error(404, "no such item")
        name = unquote(self.headers.get("X-Filename") or "")
        try:
            stored = attachments_mod.store(item_id, name, self._raw or b"")
        except ValueError as e:
            return self._error(400, str(e))
        return self._json(200, {"file": stored, "name": name or stored.split("-", 1)[1]})

    def _attachment(self, item_id: str, stored: str) -> None:
        """A comment's attached file. Only the plain image types are shown
        inline; everything else is a download, never rendered on this origin."""
        p = attachments_mod.path(item_id, stored) if ID_RE.match(item_id) else None
        if p is None or not p.is_file():
            return self._error(404, "no such file")
        ctype = attachments_mod.guess_type(stored)
        inline = ctype in attachments_mod.INLINE_IMAGES
        name = stored.split("-", 1)[1]
        return self._send(200, p.read_bytes(), ctype if inline else "application/octet-stream",
                          {"Content-Security-Policy": "default-src 'none'; sandbox",
                           "Content-Disposition": ("inline" if inline else "attachment") + f'; filename="{name}"'})

    def _body(self) -> dict | None:
        try:
            data = json.loads(self._raw or b"{}")
        except ValueError:
            self._error(400, "not JSON")
            return None
        if not isinstance(data, dict):
            self._error(400, "not a JSON object")
            return None
        return data

    def _route(self) -> list[str]:
        return [unquote(p) for p in urlsplit(self.path).path.split("/") if p]

    # ---- GET ---------------------------------------------------------------- #

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._error(403, "wrong Host")
        parts = self._route()
        if parts and parts[0] == "app":
            return appserve.handle(self, "GET", parts)
        if not parts or parts[0] == "r" and (len(parts) == 2 or len(parts) >= 3 and parts[2] in ("i", "m")):
            return self._send(200, self.shell, "text/html; charset=utf-8",
                              {"Content-Security-Policy": CSP})
        if parts[0] == "static" and len(parts) == 3 and parts[1] == self.version and parts[2] in ASSETS:
            data = (STATIC / parts[2]).read_bytes()
            ext = parts[2].rsplit(".", 1)[-1]
            ctype = ("font/woff2" if ext == "woff2" else
                     {"js": "text/javascript", "css": "text/css"}.get(ext, "text/plain") + "; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return None
        if parts[0] == "r" and len(parts) >= 4 and parts[2] == "f":
            return self._file(parts[1], parts[3:], raw=True)
        if parts[0] == "r" and len(parts) == 4 and parts[3] == "report.html" and ID_RE.match(parts[2]):
            return self._report(parts[1], parts[2])
        if parts[0] == "r" and len(parts) >= 5 and parts[3] == "a" and ID_RE.match(parts[2]):
            return self._linked(parts[1], parts[2], parts[4:])
        if parts[0] != "api":
            return self._error(404, "not found")
        api = parts[1:]
        if api == ["update"]:
            fetch = "fetch=1" in (urlsplit(self.path).query or "").split("&")
            return self._json(200, selfupdate.status(fetch=fetch), {"Cache-Control": "no-store"})
        if api == ["health"]:
            return self._json(200, {"service": SERVICE, "api": API, "version": self.version,
                                    "instance": self.instance, "pid": os.getpid(), "port": self.port})
        if len(api) == 5 and api[0] == "r" and api[2] == "app":
            return appserve.control_request(self, "GET", api[1], api[3], api[4])
        if api == ["repos"]:
            return self._json(200, {"repos": [repo_view(r, deep=False) for r in self.registry.repos],
                                    **stop_view(self.registry.repos)})
        if api == ["events"]:
            return self._events()
        if len(api) >= 2 and api[0] == "r":
            entry = self.registry.by_slug(api[1])
            if entry is None:
                return self._error(404, "no such repository")
            if len(api) == 2:
                return self._json(200, repo_view(entry))
            if api[2:] == ["findings"]:
                if not Path(entry["planning"]).is_dir():
                    return self._json(200, {"errors": 0, "warnings": 0, "findings": [], "missing": True})
                key = _view_key(entry)
                f = _folder_view(entry, key)
                return self._json(200, check_summary(f, _check_view(entry, f, key) if f.typed else None))
            if len(api) == 5 and api[2] == "file":
                return self._attachment(api[3], api[4])
            if len(api) == 4 and api[2] == "item":
                if not ID_RE.match(api[3]):
                    return self._error(404, "no such item")
                f = Path(entry["planning"])
                fold = folder_mod.read(f, central.git_root(entry))
                it = fold.get(api[3])
                if it is None:
                    return self._error(404, "no such item")
                paths = [it.path, fold.answers_path(it.id), fold.assignments_path, f, worktrees_mod.folder_of(Path(entry["path"])).path,
                         *(h.planning / it.folder for h in folder_mod.worktree_homes(fold.root, fold.repo))]
                if it.kind == "plan":
                    # Its page lists its reports and its steps' protocols: a
                    # new, changed or removed one must not be answered with a 304.
                    reports = f / REPORTS_FOLDER
                    protocols = f / PROTOCOLS_FOLDER / it.id
                    paths += [reports, *sorted(reports.glob("*.toml")), protocols, *sorted(protocols.glob("*.md"))]
                    # A linked report's source, made or removed, is in the list too.
                    paths += [check_mod.report_document(r, fold) for r in fold.items
                              if r.kind == "report" and r.parsed and "source" in r.data]
                if it.kind == "report":
                    paths.append(check_mod.report_document(it, fold))
                tag = _etag(*paths)
                # An agent starting, stopping or waiting on it changes no file here.
                on = working_mod.for_repo(entry["path"], [it.id], working_mod.read()).get(it.id)
                if on:
                    tag = tag[:-1] + "-" + on["state"] + '"'
                # Nor does a step's ▶ Run starting or ending.
                # Nor does an app this service runs starting, restarting or stopping.
                if it.kind == "app":
                    tag = tag[:-1] + "-app-" + appserve.live_signature(entry, it.id) + '"'
                runs = running_steps(entry, it.id)
                if runs:
                    tag = tag[:-1] + "-run-" + "-".join(runs) + '"'
                if self.headers.get("If-None-Match") == tag:
                    return self._send(304, extra={"ETag": tag})
                view = item_view(entry, api[3])
                return self._json(200, view, {"ETag": tag})
            if len(api) == 5 and api[2] == "protocol":
                # A step's protocol, as text: read-only, and only a name the
                # pattern allows, so nothing outside protocols/ can be asked for.
                if not ID_RE.match(api[3]) or not LOCAL_RE.match(api[4]):
                    return self._error(404, "no such protocol")
                path = protocol_mod.path_for(Path(entry["planning"]), api[3], api[4])
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    return self._error(404, "no such protocol")
                return self._json(200, {"text": text, "summary": protocol_mod.summary(path)},
                                  {"ETag": _etag(path)})
            if len(api) >= 4 and api[2] == "file":
                return self._file(api[1], api[3:], raw=False)
        return self._error(404, "not found")

    # How often an open page's files are looked at, and how often a quiet
    # stream says it is still there (proxies and browsers drop idle ones).
    EVENT_TICK = 0.5
    EVENT_PING = 15.0

    def _events(self) -> None:
        """A Server-Sent Events stream: `change` whenever a file behind the page
        changes. The page reloads its data on it; `hello` carries the version, so
        a page served by an older service reloads itself after an upgrade."""
        from urllib.parse import parse_qs

        q = parse_qs(urlsplit(self.path).query)
        scope, slug = (q.get("scope") or ["index"])[0], (q.get("slug") or [""])[0]

        def signatures(walk: dict[str, tuple[str, str]]) -> dict[str, tuple[str, str]]:
            """What this stream watches, out of the shared walk (_Watch):
            (plan, with protocols) per repository, and "" for the registry."""
            if scope == "repo":
                return {slug: walk[slug]} if slug in walk else {}
            # scope=all is what the shared worker and the VS Code extension hold,
            # plan pages with their live protocols included; an index page's own
            # stream heeds only what its page shows, a protocol added and not one
            # that grows.
            if scope == "index":
                return {k: (v[0], v[0]) for k, v in walk.items()}
            return dict(walk)

        def change(last: dict, now: dict) -> bytes:
            """`slugs`: the projects whose plans changed. `grew`: those where only
            a protocol grew, which a page may follow at a slower pace (an agent's
            run writes a line at a time). `index`: whether the index changed."""
            keys = last.keys() | now.keys()
            plan = {k for k in keys if (last.get(k) or ("", ""))[0] != (now.get(k) or ("", ""))[0]}
            grew = {k for k in keys if k not in plan and last.get(k) != now.get(k)}
            if scope == "repo":
                return json.dumps({"grew": not plan}).encode()
            return json.dumps({"index": bool(plan), "slugs": sorted(k for k in plan if k),
                               "grew": sorted(k for k in grew if k)}).encode()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        # The stream stays open, so the connection must not be reused afterwards.
        self.close_connection = True
        try:
            self.wfile.write(f"event: hello\ndata: {json.dumps({'version': self.version})}\n\n".encode())
            self.wfile.flush()
            watch = _watch(self.server)
            watch.join(self.server)
            try:
                # The latest walk, or the first one when this is the first stream.
                gen, walk = watch.after(0, 30.0)
                last, quiet = signatures(walk), 0.0
                while not getattr(self.server, "stopping", False):
                    began = time.monotonic()
                    gen, walk = watch.after(gen, self.EVENT_PING)
                    now = signatures(walk)
                    waited = time.monotonic() - began
                    if now != last:
                        data = change(last, now)
                        last, quiet = now, 0.0
                        self.wfile.write(b"event: change\ndata: " + data + b"\n\n")
                        self.wfile.flush()
                    else:
                        quiet += waited
                        if quiet >= self.EVENT_PING:
                            quiet = 0.0
                            self.wfile.write(b": still here\n\n")
                            self.wfile.flush()
            finally:
                watch.leave()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _report(self, slug: str, item_id: str) -> None:
        entry = self.registry.by_slug(slug)
        if entry is None:
            return self._error(404, "no such repository")
        f = _folder(entry)
        it = f.get(item_id)
        if it is None or it.kind != "report":
            return self._error(404, "no such report")
        doc, why = report_doc(f, it)
        if doc is None:
            return self._error(404, why or "the report's document is missing")
        if "source" in it.data:
            # Framed from inside its folder's route, where its relative URLs work.
            query = urlsplit(self.path).query
            return self._send(302, extra={"Location": f"/r/{slug}/{item_id}/a/{quote(doc.name)}"
                                                      + (f"?{query}" if query else "")})
        return self._send(200, with_picker(doc.read_bytes()), "text/html; charset=utf-8",
                          {"Content-Security-Policy": REPORT_CSP, "Referrer-Policy": "no-referrer",
                           "Cache-Control": "no-store"})

    def _linked(self, slug: str, item_id: str, rel: list[str]) -> None:
        """A linked report's folder (assets = folder, p-ztka5f): its document,
        with the picker, and the files it loads from its folder and below.
        Every part is a plain name: no `..` or `.` (encoded or not, the route
        is unquoted first), no dot-file, no separator inside one; what it
        resolves to, symlinks followed, must still be in that folder."""
        entry = self.registry.by_slug(slug)
        if entry is None:
            return self._error(404, "no such repository")
        f = _folder(entry)
        it = f.get(item_id)
        if it is None or it.kind != "report" or "source" not in it.data:
            return self._error(404, "no such linked report")
        doc, why = report_doc(f, it)
        if doc is None:
            return self._error(404, why or "the report's source is missing")
        for part in rel:
            if (not part or part.startswith(".") or "/" in part or "\\" in part or "\0" in part
                    or Path(part).is_absolute() or Path(part).drive):
                return self._error(404, "no such file")
        top = doc.parent
        try:
            target = top.joinpath(*rel).resolve()
        except (OSError, RuntimeError):
            return self._error(404, "no such file")
        if not target.is_relative_to(top) or not target.is_file():
            return self._error(404, "no such file")
        host = self.headers.get("Host") or f"127.0.0.1:{self.port}"     # _host_ok: one of ours
        csp = linked_csp(f"http://{host}/r/{quote(slug)}/{item_id}/a/")
        headers = {"Content-Security-Policy": csp, "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
        if target == doc:
            return self._send(200, with_picker(doc.read_bytes()), "text/html; charset=utf-8", headers)
        # A font or a module script from the sandboxed frame (origin "null") is
        # a CORS request; it alone is let read, not a fetch() from anywhere.
        if (self.headers.get("Origin") == "null"
                and self.headers.get("Sec-Fetch-Dest") in ("font", "script", "style")):
            headers["Access-Control-Allow-Origin"] = "null"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        return self._send(200, target.read_bytes(), ctype, headers)

    def _file(self, slug: str, rel: list[str], *, raw: bool) -> None:
        entry = self.registry.by_slug(slug)
        if entry is None:
            return self._error(404, "no such repository")
        root = Path(entry["planning"]).resolve()
        target = (root / "/".join(rel)).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return self._error(404, "no such file")
        data = target.read_bytes()
        if raw:
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or target.suffix in (".md", ".toml", ".json"):
                ctype = ("text/html" if target.suffix == ".html" else "text/plain") + "; charset=utf-8"
            return self._send(200, data, ctype, {"Content-Security-Policy": "sandbox"})
        return self._json(200, {"path": "/".join(rel), "text": data.decode("utf-8", errors="replace")})

    # ---- writes ------------------------------------------------------------- #

    def do_POST(self) -> None:  # noqa: N802
        self._write("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._write("DELETE")

    def _write(self, method: str) -> None:
        self._raw = self._read_body()
        if self._raw is None:
            return None
        if not self._host_ok():
            return self._error(403, "wrong Host")
        parts = self._route()
        if parts and parts[0] == "app":
            # A running app's page, through its dev server, with the app's
            # token: its own rules (appserve.py, p-waaxaw d-transport).
            return appserve.handle(self, method, parts)
        if not self._write_ok():
            return None
        if len(parts) < 2 or parts[0] != "api":
            return self._error(404, "not found")
        api = parts[1:]

        if api == ["shutdown"] and method == "POST":
            if not self._authorized():
                return self._error(403, "the control API needs the token")
            self._json(200, {"stopping": True})
            self.server.stopping = True
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        if api == ["restart"] and method == "POST":
            if not self._authorized():
                return self._error(403, "the control API needs the token")
            self._json(202, {"restarting": True, "instance": self.instance})
            restart_soon(self.server)
            return None
        if api == ["stop"] and method in ("POST", "DELETE"):
            # The overview's button (stops.py): the user's click, as an answer is.
            if method == "DELETE":
                stops_mod.clear()
                return self._json(200, {"cleared": True})
            return self._json(200, {"asked": len(stops_mod.request())})
        if api == ["update"] and method == "POST":
            if not self._authorized():
                return self._error(403, "the control API needs the token")
            server = self.server
            try:
                record = selfupdate.start(lambda: restart_soon(server))
            except selfupdate.NoSource as e:
                return self._error(409, f"waterrise was not installed from a checkout it remembers: {e}")
            except selfupdate.Busy:
                return self._error(409, "an update is running already")
            return self._json(202, record)
        if len(api) == 5 and api[0] == "r" and api[2] == "app":
            # Agents run the app (p-waaxaw s6-5): the service's token.
            return appserve.control_request(self, method, api[1], api[3], api[4])
        if len(api) == 4 and api[0] == "r" and api[2] == "capture" and method == "POST":
            # An agent's look at a running app (p-waaxaw s2-3): waits for its client.
            return appserve.capture_request(self, api[1], api[3])
        if api == ["repos"] and method == "POST":
            if not self._authorized():
                return self._error(403, "the control API needs the token")
            body = self._body()
            if body is None:
                return None
            path, planning, home = body.get("path"), body.get("planning"), body.get("home")
            if not isinstance(path, str) or not isinstance(planning, str) or not Path(path).is_absolute():
                return self._error(400, "path and planning must be absolute paths")
            if home is not None and home not in central.HOMES:
                return self._error(400, f"home must be one of {', '.join(central.HOMES)}")
            known = next((r for r in self.registry.repos if Path(r["path"]) == Path(path).resolve()), None)
            if (home or (known or {}).get("home") or "repo") == "repo" and \
                    not Path(planning).resolve().is_relative_to(Path(path).resolve()):
                return self._error(400, "the planning folder must be inside the repository")
            if not Path(path).is_dir():
                return self._error(400, "no such directory")
            try:
                return self._json(200, self.registry.register(path, str(Path(planning).resolve()),
                                                              str(body.get("name") or ""), home))
            except HomeConflict as e:
                return self._error(409, str(e))
        if len(api) == 3 and api[0] == "repos" and api[2] == "home" and method == "PUT":
            if not self._authorized():
                return self._error(403, "a project's home is changed by `waterrise projects home`")
            body = self._body()
            if body is None:
                return None
            home, planning = body.get("home"), body.get("planning")
            if home not in central.HOMES or not isinstance(planning, str) or not Path(planning).is_absolute():
                return self._error(400, f"home must be one of {', '.join(central.HOMES)}, planning an absolute path")
            entry = self.registry.set_home(api[1], home, str(Path(planning).resolve()))
            if entry is None:
                return self._error(404, "no such repository")
            return self._json(200, entry)
        if len(api) == 3 and api[0] == "repos" and api[2] == "worktrees" and method == "PUT":
            if not self._authorized():
                return self._error(403, "a project's worktree folder is set by `waterrise projects worktrees`")
            body = self._body()
            if body is None:
                return None
            value = body.get("worktrees")
            if value is not None and (why := layout.invalid(value)):
                return self._error(400, f"worktrees {why}")
            entry = self.registry.set_worktrees(api[1], value)
            if entry is None:
                return self._error(404, "no such repository")
            return self._json(200, entry)
        if len(api) == 2 and api[0] == "repos" and method == "DELETE":
            entry = self.registry.by_slug(api[1])
            if entry is None:
                return self._error(404, "no such repository")
            if not self._authorized() and Path(entry["path"]).exists():
                return self._error(403, "only a repository that no longer exists can be forgotten from the page")
            self.registry.forget(api[1])
            return self._json(200, {"forgotten": api[1]})

        if len(api) >= 4 and api[0] == "r":
            entry = self.registry.by_slug(api[1])
            if entry is None:
                return self._error(404, "no such repository")
            if api[2] == "upload" and method == "POST" and len(api) == 4:
                return self._upload(entry, api[3])
            body = self._body()
            if body is None:
                return None
            try:
                if api[2] == "order" and method == "PUT" and len(api) == 4:
                    return self._order_write(entry, api[3], body)
                if api[2] == "move" and method == "PUT" and len(api) == 4:
                    return self._move(entry, api[3], body)
                return self._item_write(entry, method, api[2], api[3], api[4] if len(api) > 4 else None, body)
            finally:
                # The central repository is the record of a central project's
                # answers; a click is committed like any command.
                if central.is_central(entry):
                    central.commit(entry["slug"], f"{entry['slug']}: {api[2]} {'/'.join(api[3:])} (the page)")
        return self._error(404, "not found")

    def _order_write(self, entry: dict, folder: str, body: dict) -> None:
        """The user's order of one folder's items. The page sends the whole
        lane, so an item added or moved away since it was drawn is a conflict
        rather than a guess; each item whose place changed gets its rank in its
        own answers file."""
        if folder not in STATE_FOLDERS:
            return self._error(400, f"only {', '.join(STATE_FOLDERS)} have an order")
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            return self._error(400, "ids must be a list of item ids, each once")
        f = _folder(entry)
        here = [it.id for it in f.items if it.folder == folder and it.parsed and it.id]
        if sorted(here) != sorted(ids):
            return self._error(409, f"{folder}/ has changed since the page was drawn; reload it")
        changed = 0
        for n, iid in enumerate(ids, 1):
            ans = f.answers(iid)
            if folder_mod.rank(ans, folder) == n:
                continue

            def change(d: dict, n=n) -> None:
                d["order"] = {"folder": folder, "rank": n, "at": answers_mod.now()}
            answers_mod.update(f.answers_path(iid), iid, change)
            changed += 1
        return self._json(200, {"saved": True, "changed": changed})

    def _move(self, entry: dict, item_id: str, body: dict) -> None:
        """Move an item to another lane, if that folder's rules allow it: what
        `planning move` does. `ids`, if given, is the new lane's order with the
        item in it, saved as the drag left it; otherwise the item goes last."""
        to, ids = body.get("folder"), body.get("ids")
        if to not in STATE_FOLDERS:
            return self._error(400, f"folder must be one of {', '.join(STATE_FOLDERS)}")
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
                                or len(set(ids)) != len(ids)):
            return self._error(400, "ids must be a list of item ids, each once")
        f = _folder(entry)
        it = f.get(item_id) if ID_RE.match(item_id) else None
        if it is None:
            return self._error(404, "no such item")
        if it.folder == to:
            return self._json(200, {"moved": False, "folder": to})
        if it.folder not in STATE_FOLDERS:
            return self._error(400, f"an item in {it.folder}/ does not move between lanes")
        why = check_mod.folder_rules(it, to, f.answers(it.id), plan_approval_required=f.plan_approval)
        if why:
            return self._error(409, f"{it.id} cannot move to {to}/: " + "; ".join(why))
        if ids is not None:
            here = [x.id for x in f.items if x.folder == to and x.parsed and x.id]
            if sorted(here + [it.id]) != sorted(ids):
                return self._error(409, f"{to}/ has changed since the page was drawn; reload it")
        try:
            target = f.move(it, to)
        except FileExistsError:
            return self._error(409, f"{to}/ already has a file named {it.rel.split('/', 1)[1]}")
        except (OSError, subprocess.SubprocessError) as e:
            return self._error(500, f"the move failed: {e}")
        if ids is not None:
            for n, iid in enumerate(ids, 1):
                if iid != it.id and folder_mod.rank(f.answers(iid), to) == n:
                    continue

                def change(d: dict, n=n) -> None:
                    d["order"] = {"folder": to, "rank": n, "at": answers_mod.now()}
                answers_mod.update(f.answers_path(iid), iid, change)
        return self._json(200, {"moved": True, "folder": to, "file": target.relative_to(it.home.planning if it.home else f.root).as_posix()})

    def _run_step(self, entry: dict, f: folder_mod.Folder, it: folder_mod.Item, local: str,
                  method: str, body: dict) -> None:
        """▶ Run on a user step (POST, with the step's hash as the page drew it)
        and Stop (DELETE)."""
        step = next((s for s in it.steps() if s.get("id") == local), None)
        if step is None:
            return self._error(404, "no such step")
        key = _run_key(entry, it.id, local)
        if method == "DELETE":
            with RUNS_LOCK:
                proc = RUNS.get(key)
            if proc is None:
                return self._error(409, "it is not running")
            with RUNS_LOCK:
                STOPPED.add(key)
            _stop(proc)
            return self._json(200, {"stopping": True})
        if step.get("by") != "user":
            return self._error(409, "only a user step is run from the page")
        if not isinstance(step.get("run"), str) or not step["run"].strip():
            return self._error(409, "this step has no command to run")
        if body.get("sha256") != step_hash(step):
            return self._error(409, "the step changed since the page showed it: reload and look again")
        with RUNS_LOCK:
            if key in RUNS:
                return self._error(409, "it is running already")
            RUNS[key] = None        # taken, until its process has started
        _start_run(entry, f, it, step)
        return self._json(200, {"running": True})

    def _item_write(self, entry: dict, method: str, what: str, item_id: str, local: str | None,
                    body: dict) -> None:
        f = _folder(entry)
        it = f.get(item_id) if ID_RE.match(item_id) else None
        if it is None:
            return self._error(404, "no such item")
        path = f.answers_path(it.id)

        if what == "run" and local and method in ("POST", "DELETE"):
            return self._run_step(entry, f, it, local, method, body)

        if what == "app-run" and method == "POST" and local in ("start", "stop"):
            return appserve.page_request(self, entry, it, local, body)

        if what == "worktree" and method == "PUT" and local is None:
            name = body.get("name")
            if name is not None and not isinstance(name, str):
                return self._error(400, "name must be a worktree's name, or null")
            try:
                warning = worktrees_mod.assign(Path(entry["path"]), f, it, name, by="page")
            except WaterriseError as e:
                return self._error(409, e.message)
            return self._json(200, {"worktree": worktrees_mod.where(Path(entry["path"]), f.assignment(it.id)),
                                    "warning": warning})

        if what == "decision" and method == "PUT" and local:
            dec = next((d for d in it.decisions() if decision_local(it, d) == local), None)
            if dec is None:
                return self._error(404, "no such decision")
            if dec.get("resolved"):
                return self._error(409, "this decision is resolved; comment to reopen it")
            selected = body.get("selected") or []
            text = body.get("text") or ""
            oids = [o.get("id") for o in dec.get("option", [])]
            if not isinstance(selected, list) or any(s not in oids for s in selected):
                return self._error(400, "selected must name options of this decision")
            if len(selected) > 1 and not dec.get("multiple"):
                return self._error(400, "this decision takes one option")
            if not isinstance(text, str):
                return self._error(400, "text must be a string")
            if text and dec.get("own_answer") is False:
                return self._error(400, "this decision takes no own answer")

            def change(d: dict) -> None:
                d.setdefault("decisions", {})[local] = {"selected": selected, "text": text,
                                                        "at": answers_mod.now()}
            answers_mod.update(path, it.id, change)
            return self._json(200, {"saved": True})

        if what == "step" and method == "PUT" and local:
            step = next((s for s in it.steps() if s.get("id") == local), None)
            if step is None:
                return self._error(404, "no such step")
            if step.get("by") != "user":
                return self._error(403, "only the user's own steps are ticked in the page")
            state = body.get("state")
            if state not in ("done", "open"):
                return self._error(400, "state must be done or open")

            def change(d: dict) -> None:
                d.setdefault("steps", {})[local] = {"state": state, "at": answers_mod.now()}
            answers_mod.update(path, it.id, change)
            return self._json(200, {"saved": True})

        if what == "approval" and method == "PUT":
            verdict = body.get("verdict")
            note = body.get("note") or ""
            if verdict not in ("approved", "disapproved", None) or not isinstance(note, str):
                return self._error(400, "verdict must be approved, disapproved or null")
            shown = body.get("sha256")      # the text the user was looking at
            if shown is not None and not isinstance(shown, str):
                return self._error(400, "sha256 must be a string")
            if local:
                step = next((s for s in it.steps() if s.get("id") == local), None)
                if step is None:
                    return self._error(404, "no such step")
                if not step.get("gate"):
                    return self._error(400, "this step has no gate")
                if verdict is not None and shown is not None and shown != step_hash(step):
                    return self._error(409, "this step has changed since it was drawn; look at it again")
                record = {"verdict": verdict, "note": note, "at": answers_mod.now(),
                          "sha256": step_hash(step), "snapshot": jsonable(step_snapshot(step))}

                def change(d: dict) -> None:
                    if verdict is None:
                        d.setdefault("approvals", {}).pop(local, None)
                    else:
                        d.setdefault("approvals", {})[local] = record
            else:
                if it.kind != "plan":
                    return self._error(400, "only a plan is approved as a whole")
                if verdict is not None and shown is not None and shown != plan_hash(it.data):
                    return self._error(409, "this plan has changed since it was drawn; look at it again")
                record = {"verdict": verdict, "note": note, "at": answers_mod.now(),
                          "sha256": plan_hash(it.data), "snapshot": jsonable(plan_snapshot(it.data))}

                def change(d: dict) -> None:
                    if verdict is None:
                        d.pop("plan_approval", None)
                    else:
                        d["plan_approval"] = record
            answers_mod.update(path, it.id, change)
            return self._json(200, {"saved": True})

        if what == "pause" and method == "PUT" and local is None:
            if it.kind != "plan":
                return self._error(400, "only a plan is paused")
            want = body.get("paused")
            if not isinstance(want, bool):
                return self._error(400, "paused must be true or false")

            def change(d: dict) -> None:
                if want:
                    d["paused"] = {"at": answers_mod.now(), "by": "page"}
                else:
                    d.pop("paused", None)
            answers_mod.update(path, it.id, change)
            return self._json(200, {"paused": want})

        if what == "execution" and method == "PUT" and local is None:
            # How the plan is worked (state.execution): either switch alone, or both.
            if it.kind != "plan":
                return self._error(400, "only a plan is executed")
            want = {k: body[k] for k in ("parallel", "run_on") if k in body}
            if not want:
                return self._error(400, "nothing to set: parallel or run_on")
            if not isinstance(want.get("parallel", False), bool):
                return self._error(400, "parallel must be true or false")
            if want.get("run_on", RUN_ON[0]) not in RUN_ON:
                return self._error(400, f"run_on must be one of {', '.join(RUN_ON)}")

            def change(d: dict) -> None:
                d["execution"] = {**execution(d), **want, "at": answers_mod.now(), "by": "page"}
            return self._json(200, execution(answers_mod.update(path, it.id, change)))

        if what == "comment" and local is not None:
            # The user's side of a thread (amos, 2026-11-29): a reply, which
            # reopens a resolved thread, or resolving and reopening it.
            if not ID_LOCAL_COMMENT.match(local):
                return self._error(404, "no such comment")
            pick = body.get("pick") if method == "POST" else None
            if method == "POST" and pick is not None:
                # The user's pick in the agent's question with options (p-ztka5f s1-5).
                text = body.get("text") or ""
                if not isinstance(text, str):
                    return self._error(400, "text must be a string")
                c0 = next((c for c in f.answers(it.id).get("comments", []) if c.get("id") == local), None)
                try:
                    answers_mod.pick_message(c0 or {}, pick, text)
                except ValueError as e:
                    return self._error(409 if "no open question" in str(e) else 400, str(e))
            elif method == "POST":
                text = body.get("text")
                try:
                    files = attachments_mod.record(it.id, body.get("files"), body.get("names"))
                except ValueError as e:
                    return self._error(400, str(e))
                if not isinstance(text, str) or not (text.strip() or files):
                    return self._error(400, "a reply needs text")
            elif method == "PUT":
                if not isinstance(body.get("resolved"), bool):
                    return self._error(400, "resolved must be true or false")
            else:
                return self._error(404, "not found")
            found = {}

            def change(d: dict) -> None:
                c = next((c for c in d.get("comments", []) if c.get("id") == local), None)
                if c is None:
                    return
                found["c"] = c
                if method == "POST" and pick is not None:
                    try:  # again under the lock: another tab may have answered it since
                        msg = answers_mod.pick_message(c, pick, text)
                    except ValueError:
                        found["late"] = True
                        return
                    c.setdefault("replies", []).append(msg)
                    c.pop("resolved", None)
                elif method == "POST":
                    msg = {"by": "user", "text": text.strip(), "at": answers_mod.now()}
                    if files:
                        msg["files"] = files
                    c.setdefault("replies", []).append(msg)
                    c.pop("resolved", None)
                elif body["resolved"]:
                    c["resolved"] = {"at": answers_mod.now(), "by": "user"}
                else:
                    c.pop("resolved", None)
            if not any(c.get("id") == local for c in f.answers(it.id).get("comments", [])):
                return self._error(404, "no such comment")
            answers_mod.update(path, it.id, change)
            if found.get("late"):
                return self._error(409, "this question was answered already")
            c = found.get("c") or {}
            return self._json(200, {"id": local, "resolved": bool(c.get("resolved")),
                                    "waits_on": answers_mod.waits_on(c) if c else None})

        if what == "comment" and method == "POST":
            on = body.get("on") or ""
            text = (body.get("text") or "").strip()
            if not isinstance(on, str) or (on and on not in it.locals()):
                return self._error(400, "on must be empty or a local id of this item")
            try:
                files = attachments_mod.record(it.id, body.get("files"), body.get("names"))
            except ValueError as e:
                return self._error(400, str(e))
            if not text and not files:
                return self._error(400, "a comment needs text")
            anchor = body.get("anchor")
            if anchor is not None:
                anchor, problem = _anchor(anchor, it.kind)
                if problem:
                    return self._error(400, problem)
            created = {}

            def change(d: dict) -> None:
                cid = answers_mod.next_comment_id(d)
                created["id"] = cid
                entry = {"id": cid, "on": on, "text": text, "at": answers_mod.now()}
                if files:
                    entry["files"] = files
                if anchor:
                    entry["anchor"] = anchor
                d.setdefault("comments", []).append(entry)
            answers_mod.update(path, it.id, change)
            return self._json(200, {"id": created["id"]})

        return self._error(404, "not found")


def _start_run(entry: dict, f: folder_mod.Folder, it: folder_mod.Item, step: dict) -> None:
    """Run a user step's command in the background, into its protocol."""
    key = _run_key(entry, it.id, step["id"])
    checkout = it.home.checkout if it.home else Path(entry["path"])
    proto = protocol_mod.Protocol(f.root, it.id, step["id"])
    command = str(step["run"])

    def started(proc: subprocess.Popen) -> None:
        with RUNS_LOCK:
            RUNS[key] = proc

    def work() -> None:
        try:
            proto.note(f"▶ Run in the page, in {checkout}")
            proto.run(shell_argv(command), echo=False, shown=command, cwd=checkout,
                      stdin=subprocess.DEVNULL, started=started, popen=_own_group())
        except Exception as e:  # noqa: BLE001 - said in the protocol, never lost
            proto.note(f"the run failed: {e}")
        finally:
            with RUNS_LOCK:
                RUNS.pop(key, None)
                stopped = key in STOPPED
                STOPPED.discard(key)
            if stopped:
                proto.note("stopped in the page")
            try:  # the page sees it has ended, even if the last line came first
                os.utime(proto.path)
            except OSError:
                pass

    threading.Thread(target=work, daemon=True, name=f"run {it.id}/{step['id']}").start()


def _anchor(raw: object, kind: str) -> tuple[dict | None, str]:
    """The element a comment is on, as a picker described it (answers.anchor)."""
    return answers_mod.anchor(raw, kind)


# --------------------------------------------------------------------------- #
# running
# --------------------------------------------------------------------------- #

def _registry(state: Path) -> Registry:
    """The registry, filled on the first start from butler's, every entry
    planning in its repository. butler's file stays, for an older harness
    that still runs."""
    from .client import REGISTRY, legacy_registry

    reg = Registry(state / REGISTRY)
    if not reg.path.exists():
        old = Registry(legacy_registry())
        if old.repos:
            reg.repos = [r | {"home": r.get("home", "repo")} for r in old.repos]
            reg.save()
            sys.stderr.write(f"{answers_mod.now()} imported {len(reg.repos)} project(s) "
                             f"from {old.path}\n")
    for line in reg.collapse_worktrees():
        sys.stderr.write(f"{answers_mod.now()} registry: {line}\n")
    return reg


def make_server(port: int, state: Path) -> ThreadingHTTPServer:
    state.mkdir(parents=True, exist_ok=True)
    from .client import token as _token

    os.environ[dirs.STATE_ENV] = str(state)
    version = _version()
    shell = (STATIC / "app.html").read_text(encoding="utf-8").replace("{{V}}", version).encode()
    handler = type("H", (Handler,), {
        "registry": _registry(state), "port": port, "token": _token(),
        "version": version, "instance": secrets.token_hex(8), "shell": shell,
    })
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    handler.port = server.server_address[1]
    return server


def restart_soon(server: ThreadingHTTPServer) -> None:
    """End the server; `main` then starts this process again (`_reexec`). For
    POST /api/restart and after an update: the code is read anew from what is
    installed now."""
    server.restart = True
    server.stopping = True
    threading.Thread(target=server.shutdown, daemon=True).start()


# The port a restarted service binds again: the one it had, not the one asked
# for (0, "any", would give it another and leave every page on the old one).
RESTART_PORT_ENV = "WATERRISE_RESTART_PORT"


def _reexec(port: int | None = None) -> None:
    """This process again, with the arguments it was started with, on `port`.
    On POSIX in place: the pid stays, so systemd's unit and service.json still
    name it and no supervisor takes the exit for a stop. Windows has no such
    exec: a new detached process, the way `serve` starts one, writing to the
    same log, and this one ends."""
    argv = [sys.executable, *(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])[1:]]
    if port:
        os.environ[RESTART_PORT_ENV] = str(port)
    sys.stderr.write(f"{answers_mod.now()} restarting: {' '.join(argv)}\n")
    sys.stderr.flush()
    if os.name == "nt":
        from . import client as client_mod
        out = {k: stream for k, stream in (("stdout", sys.stdout), ("stderr", sys.stderr))
               if stream is not None and _has_fileno(stream)}
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, close_fds=True, **out, **client_mod._detached())
        os._exit(0)
    os.execv(sys.executable, argv)


def _has_fileno(stream) -> bool:
    try:
        stream.fileno()
        return True
    except (OSError, ValueError, AttributeError):
        return False


def main(argv: list[str]) -> None:
    port, state = int(os.environ.pop(RESTART_PORT_ENV, "") or argv[0]), Path(argv[1])
    server = make_server(port, state)
    h = server.RequestHandlerClass
    info = {"service": SERVICE, "pid": os.getpid(), "port": h.port, "api": API, "version": h.version,
            "instance": h.instance, "started": answers_mod.now()}
    answers_mod.write(state / "service.json", info)
    sys.stderr.write(f"{info['started']} serving on http://127.0.0.1:{h.port}/ "
                     f"(waterrise {h.version}, pid {os.getpid()})\n")
    sys.stderr.flush()

    def stop(*_):
        server.stopping = True
        threading.Thread(target=server.shutdown, daemon=True).start()

    # SIGTERM from systemd; SIGBREAK is Ctrl+Break in a Windows console. A
    # detached Windows service gets neither and stops through /api/shutdown.
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    left = supervise.reap()
    if left:
        sys.stderr.write(f"{answers_mod.now()} stopped apps a service before left running: {', '.join(left)}\n")
    try:
        server.serve_forever()
    finally:
        supervise.stop_all()
        server.server_close()
        try:
            current = json.loads((state / "service.json").read_text(encoding="utf-8"))
            if current.get("instance") == h.instance:
                lock.remove(state / "service.json")
        except (OSError, ValueError):
            pass
        if getattr(server, "restart", False):
            _reexec(h.port)
        sys.stderr.write(f"{answers_mod.now()} stopped\n")
