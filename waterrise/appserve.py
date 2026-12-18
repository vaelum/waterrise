"""The routes a running app's page reaches, through its dev server (p-waaxaw).

The app's page never talks to the service itself: its dev server forwards
`/__waterrise/<rest>` to `/app/<slug>/<a-id>/<rest>` and adds the app's token
(apps.py, d-transport). So the service's own origin rule stays as it is, and
these routes answer no CORS.

    GET    client.js                   the comment client (static/app-pick.js)
    GET    comments                    the item's threads, for the panel and the pins
    POST   comments                    {text, anchor?, files?}: a new thread
    POST   comments/<c>/reply          {text, files?}, or {pick, text?}: the user's reply
    PUT    comments/<c>/resolve        {resolved}: the user resolves or reopens a thread
    POST   upload                      raw bytes, X-Filename: an attachment (a picture)
    GET    file/<stored>               an attachment of the item
    GET    events?since=<signature>    returns when what the client shows changed,
                                       or after EVENTS_WAIT seconds: {signature}
    GET    listening                   {listening}: whether an agent waits on the item
    GET    captures                    what agents asked to see: [{id, comment, anchor}] (s2-3)
    POST   captures/<id>               {found, picture?, styles?, rect?}: the answer
    GET    draft                       what the user was typing: {draft, at} (s2-2)
    PUT    draft                       {draft}: kept until a send or a Cancel clears it
    DELETE draft
    GET    restart                     the restart the user is asked about: {pending, reasons,
                                       remaining (s) or asks_again_in (s)} (s6-4)
    POST   restart                     {answer: "now" | "later"}

Who may: the request names a registered project and an app item in it, and
carries that app's token, made for that project. An `Origin`, which the proxy
passes on from the browser, must be one of the item's `urls`; a request a
browser marks `Sec-Fetch-Site: cross-site` is refused. The token reaches this
item's threads and nothing else: no decision, approval, other item or control
route reads it.

The other way round, an agent asks the running app to look at a comment's
element (`app_look`): `POST /api/r/<slug>/capture/<a-id>` {comment}, with the
service's control token, waits until a client in the app has answered it, or
CAPTURE_WAIT seconds and "the app is not open". The requests are kept in
memory only: one the service forgets on a restart was waited on by nobody.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from . import answers as answers_mod
from . import apps as apps_mod
from . import attachments as attachments_mod
from . import central, dirs, lock
from . import folder as folder_mod
from . import working as working_mod
from .types import ID_RE

if TYPE_CHECKING:  # pragma: no cover
    from .service import Handler

STATIC = Path(__file__).resolve().parent / "static"
CLIENT = "app-pick.js"
COMMENT_ID = r"^c\d+$"
EVENTS_WAIT = 25.0        # seconds a long-poll is held when nothing changes
EVENTS_TICK = 0.25
CAPTURE_WAIT = 10.0       # seconds an agent's capture waits for the app to answer
OPEN_FOR = 15.0           # a client that polled this recently has the app open


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- #
# who may
# --------------------------------------------------------------------------- #

def origins(item: folder_mod.Item) -> set[str]:
    """The origins of the item's `urls`: the pages its client is served to."""
    out = set()
    for u in item.data.get("urls") or []:
        if not isinstance(u, str):
            continue
        p = urlsplit(u)
        if p.scheme in ("http", "https") and p.netloc:
            out.add(f"{p.scheme}://{p.netloc}".lower())
            if p.hostname == "localhost":
                out.add(f"{p.scheme}://{p.netloc.lower().replace('localhost', '127.0.0.1', 1)}")
            elif p.hostname == "127.0.0.1":
                out.add(f"{p.scheme}://{p.netloc.lower().replace('127.0.0.1', 'localhost', 1)}")
    return out


def admit(h: "Handler", slug: str, item_id: str) -> tuple[dict, folder_mod.Folder, folder_mod.Item]:
    """The project, its folder and the app item a request may reach, or Refused."""
    entry = h.registry.by_slug(slug)
    if entry is None:
        raise Refused(404, "no such repository")
    if not ID_RE.match(item_id or "") or not item_id.startswith("a-"):
        raise Refused(404, "no such app")
    f = folder_mod.read(Path(entry["planning"]), central.git_root(entry))
    it = f.get(item_id)
    if it is None or it.kind != "app" or not it.parsed:
        raise Refused(404, "no such app")
    rec = apps_mod.read_token(item_id)
    if rec is None or Path(rec.get("repo") or "") != Path(entry["path"]).resolve():
        raise Refused(403, f"this app has no token for this project: waterrise app token {item_id}")
    given = h.headers.get("Authorization", "")
    if not secrets.compare_digest(given.encode(), f"Bearer {rec['token']}".encode()):
        raise Refused(403, "this route needs the app's token")
    if (h.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        raise Refused(403, "a cross-site request")
    origin = (h.headers.get("Origin") or "").lower()
    if origin and origin not in origins(it):
        raise Refused(403, "wrong Origin: not one of the app's urls")
    return entry, f, it


# --------------------------------------------------------------------------- #
# views
# --------------------------------------------------------------------------- #

def thread(item_id: str, c: dict, data: dict | None = None) -> dict:
    """A thread as the client shows it; with the item's answers `data`, also
    the files its agent has leased."""
    out = {k: c[k] for k in ("id", "text", "at", "anchor", "resolved", "claimed", "legacy", "files") if k in c}
    if data is not None and not c.get("resolved"):
        held = live_leases(data, c.get("id", ""))
        if held:
            out["leases"] = held
    out["replies"] = [r for r in (c.get("replies") or []) if isinstance(r, dict)]
    out["waits_on"] = answers_mod.waits_on(c)
    q = answers_mod.open_question(c)
    if q is not None:
        out["question"] = q[0]
    a = out.get("anchor")
    if isinstance(a, dict) and a.get("picture"):
        out["anchor"] = {**a, "picture_url": f"file/{a['picture']}"}
    return out


def live_leases(data: dict, thread_id: str) -> list[str]:
    """The files `thread_id` holds now: a lease older than LEASE_STALE holds nothing."""
    return [p for p in answers_mod.leases_of(data, thread_id)
            if answers_mod._age((data["leases"][p] or {}).get("at", "")) <= answers_mod.LEASE_STALE]


def agents_at_work(data: dict) -> list[dict]:
    """Who works which open thread, and the files each holds, one row per agent."""
    rows: dict[str, dict] = {}
    for c in data.get("comments", []):
        if not isinstance(c, dict) or c.get("resolved") or not isinstance(c.get("claimed"), dict):
            continue
        by = str(c["claimed"].get("by") or "agent")
        row = rows.setdefault(by, {"agent": by, "threads": [], "files": []})
        row["threads"].append(c.get("id"))
        row["files"] += [p for p in live_leases(data, c.get("id", "")) if p not in row["files"]]
    return list(rows.values())


def live_view(entry: dict, item_id: str, data: dict) -> dict:
    """What the app item's page shows of the app now: whether this service
    runs it, a restart under way or waiting on the user, and the agents."""
    from . import supervise
    with supervise.APPS_LOCK:
        a = supervise.APPS.get((str(Path(entry["path"])), item_id))
    run = {"state": "not started"}
    if a is not None:
        v = a.view()
        run = {"state": v["state"], "pid": v["pid"], "code": v["code"], "ready": v["ready"]}
        r = a.restart
        if r is not None and not r.done.is_set():
            run["restart"] = {"phase": r.phase, "reasons": [x.get("reason") for x in r.reasons]}
    asked = CONSENT.view(item_id)
    if asked.get("pending"):
        run["pending"] = True
    return {"run": run, "agents": agents_at_work(data)}


def live_signature(entry: dict, item_id: str) -> str:
    v = live_view(entry, item_id, {})["run"]
    return "-".join(str(x) for x in (v["state"], (v.get("restart") or {}).get("phase", ""), "P" if v.get("pending") else ""))


def listening(entry: dict, item_id: str) -> bool:
    on = working_mod.for_repo(entry["path"], [item_id], working_mod.read()).get(item_id)
    return bool(on and on.get("state") == "waiting")


def signature(entry: dict, f: folder_mod.Folder, it: folder_mod.Item) -> str:
    """Changes whenever what the client shows changes: the threads, the item's
    file, whether an agent listens."""
    parts = []
    for p in (f.answers_path(it.id), it.path):
        try:
            st = p.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    parts.append("L" if listening(entry, it.id) else "l")
    parts.append(CAPTURES.signature(it.id))
    parts.append(CONSENT.signature(it.id))
    return "|".join(parts)


# --------------------------------------------------------------------------- #
# captures: an agent's look at the running app (p-waaxaw s2-3)
# --------------------------------------------------------------------------- #

class Captures:
    """Requests to look at an element, per app item, until a client answers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, dict]] = {}
        self._seen: dict[str, float] = {}

    def seen(self, item_id: str) -> None:
        """A client of the app polled: it is open in a window."""
        with self._lock:
            self._seen[item_id] = time.monotonic()

    def open(self, item_id: str, within: float = OPEN_FOR) -> bool:
        with self._lock:
            at = self._seen.get(item_id)
        return at is not None and time.monotonic() - at < within

    def ask(self, item_id: str, comment: str, anchor: dict) -> dict:
        req = {"id": "k" + secrets.token_hex(4), "comment": comment, "anchor": anchor,
               "event": threading.Event(), "result": None}
        with self._lock:
            self._pending.setdefault(item_id, {})[req["id"]] = req
        return req

    def drop(self, item_id: str, req_id: str) -> None:
        with self._lock:
            self._pending.get(item_id, {}).pop(req_id, None)

    def pending(self, item_id: str) -> list[dict]:
        with self._lock:
            return [{"id": r["id"], "comment": r["comment"], "anchor": r["anchor"]}
                    for r in self._pending.get(item_id, {}).values() if r["result"] is None]

    def answer(self, item_id: str, req_id: str, result: dict) -> bool:
        with self._lock:
            req = self._pending.get(item_id, {}).get(req_id)
            if req is None or req["result"] is not None:
                return False
            req["result"] = result
        req["event"].set()
        return True

    def signature(self, item_id: str) -> str:
        with self._lock:
            return "k" + ",".join(sorted(k for k, r in self._pending.get(item_id, {}).items() if r["result"] is None))


CAPTURES = Captures()


# --------------------------------------------------------------------------- #
# consent: the user is asked in the app before a restart (p-waaxaw s6-4)
# --------------------------------------------------------------------------- #

class Consent:
    """The restart the app's window asks about, per app item. The clock is
    the service's, so a reload of the page keeps the time left."""

    def __init__(self, clock=time.monotonic, tick: float = 0.1) -> None:
        self.clock, self.tick = clock, tick
        self.cond = threading.Condition()
        self._asks: dict[str, dict] = {}
        self._gen: dict[str, int] = {}

    def _bump(self, item_id: str) -> None:
        self._gen[item_id] = self._gen.get(item_id, 0) + 1
        self.cond.notify_all()

    def ask(self, item_id: str, restart, countdown: float = 10, snooze: float = 120,
            is_open=None) -> str:
        """Until the restart may go on; how it was decided: "no window",
        "now" (Restart now), "countdown" (no answer in time) or "closed"."""
        is_open = is_open or (lambda: CAPTURES.open(item_id))
        if not is_open():
            return "no window"
        with self.cond:
            st = {"restart": restart.id, "reasons": [dict(r) for r in restart.reasons], "answer": None,
                  "countdown": countdown, "snooze": snooze, "deadline": self.clock() + countdown, "next": None}
            self._asks[item_id] = st
            self._bump(item_id)
        how = "countdown"
        try:
            while True:
                with self.cond:
                    st["reasons"] = [dict(r) for r in restart.reasons]      # later requests join
                    t = self.clock()
                    if st["answer"] == "now":
                        how = "now"
                        break
                    if st["next"] is not None and t >= st["next"]:
                        st["next"], st["deadline"] = None, t + countdown
                        self._bump(item_id)
                    if st["deadline"] is not None and t >= st["deadline"]:
                        break
                    self.cond.wait(self.tick)
                if not is_open():
                    how = "closed"
                    break
        finally:
            with self.cond:
                if self._asks.get(item_id) is st:
                    del self._asks[item_id]
                self._bump(item_id)
        return how

    def answer(self, item_id: str, what: str) -> bool:
        with self.cond:
            st = self._asks.get(item_id)
            if st is None:
                return False
            if what == "now":
                st["answer"] = "now"
            elif what == "later":
                st["deadline"], st["next"] = None, self.clock() + st["snooze"]
            else:
                raise ValueError("answer is now or later")
            self._bump(item_id)
            return True

    def view(self, item_id: str) -> dict:
        with self.cond:
            st = self._asks.get(item_id)
            if st is None:
                return {"pending": False}
            t = self.clock()
            return {"pending": True, "restart": st["restart"], "reasons": st["reasons"],
                    "countdown": st["countdown"],
                    "remaining": max(0.0, st["deadline"] - t) if st["deadline"] is not None else None,
                    "asks_again_in": max(0.0, st["next"] - t) if st["next"] is not None else None}

    def signature(self, item_id: str) -> str:
        with self.cond:
            return f"R{self._gen.get(item_id, 0)}"


CONSENT = Consent()


def restart_settings(it: folder_mod.Item) -> tuple[float, float]:
    d = it.data
    countdown = d.get("restart_countdown", 10)
    snooze = d.get("restart_snooze", 120)
    return (float(countdown) if isinstance(countdown, int) and not isinstance(countdown, bool) else 10.0,
            float(snooze) if isinstance(snooze, int) and not isinstance(snooze, bool) else 120.0)


def consent_hook(item_id: str, it: folder_mod.Item):
    """What an App asks before it restarts: the user, in the app's window."""
    countdown, snooze = restart_settings(it)
    return lambda restart: CONSENT.ask(item_id, restart, countdown, snooze)


# --------------------------------------------------------------------------- #
# control: agents start, watch, restart and stop the app (p-waaxaw s6-5)
# --------------------------------------------------------------------------- #

WATCH_WAIT = 25.0
CONTROL = ("run", "watch", "stop", "restart", "logs", "send")


def threads_signature(f: folder_mod.Folder, item_id: str) -> str:
    try:
        st = f.answers_path(item_id).stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return "-"


def app_of(entry: dict, it: folder_mod.Item):
    """The item's App in this service, with its consent hook as the item says now."""
    from . import supervise
    a = supervise.app(Path(entry["path"]), it.id)
    a.consent = consent_hook(it.id, it)
    return a


def _ready_url(it: folder_mod.Item) -> str:
    ready = it.data.get("ready")
    if isinstance(ready, str) and ready.strip():
        return ready
    urls = [u for u in it.data.get("urls") or [] if isinstance(u, str)]
    return urls[0] if urls else ""


def _build(it: folder_mod.Item) -> list[str]:
    b = it.data.get("build")
    return [b] if isinstance(b, str) and b.strip() else [x for x in b or [] if isinstance(x, str) and x.strip()]


def control_request(h: "Handler", method: str, slug: str, item_id: str, action: str) -> None:
    """The control routes, with the service's token:

        POST run        {}: start the app unless it runs; returns when ready or gone
        GET  watch      ?since=<seq>&threads=<signature>&wait=<s>: events after `since`,
                        or a change of the threads; {seq, events, threads, threads_changed}
        POST stop       {reason, by}: asks the user as for a restart, then stops it
        POST restart    {reason, thread?, build?: bool, by}: returns how it went
        GET  logs       ?lines=<n>: the end of the log
        POST send       {to, text, thread?, by}: a message to another agent (s7-2)
    """
    if not h._authorized():
        return h._error(403, "the control API needs the token")
    entry = h.registry.by_slug(slug)
    if entry is None:
        return h._error(404, "no such repository")
    f = folder_mod.read(Path(entry["planning"]), central.git_root(entry))
    it = f.get(item_id) if ID_RE.match(item_id or "") else None
    if it is None or it.kind != "app":
        return h._error(404, "no such app")
    if action not in CONTROL or (method == "GET") != (action in ("watch", "logs")):
        return h._error(405, f"{method} {action} is not a route")
    a = app_of(entry, it)
    body: dict = {}
    if method == "POST":
        try:
            body = json.loads(h._raw or b"{}")
        except ValueError:
            return h._error(400, "not JSON")
        if not isinstance(body, dict):
            return h._error(400, "send an object")
    q = parse_qs(urlsplit(h.path).query)

    def num(name: str, default: float) -> float:
        try:
            return float((q.get(name) or [default])[0])
        except ValueError:
            return default

    if action == "run":
        run = it.data.get("run")
        if not isinstance(run, str) or not run.strip():
            return h._error(409, f"{it.id} has no run command: add `run = \"…\"` to its file")
        a.start(run, _ready_url(it))
        a.wait_ready()
        return h._json(200, {**a.view(), "log": a.tail(40)})
    if action == "logs":
        return h._json(200, {**a.view(), "log": a.tail(int(max(1, min(2000, num("lines", 100)))))})
    if action == "watch":
        since = int(num("since", 0))
        known = (q.get("threads") or [""])[0]
        end = time.monotonic() + max(0.0, min(WATCH_WAIT, num("wait", WATCH_WAIT)))
        while True:
            events = a.since(since, wait=min(0.25, max(0.0, end - time.monotonic())))
            sig = threads_signature(f, it.id)
            changed = bool(known) and sig != known
            if events or changed or time.monotonic() >= end:
                return h._json(200, {"seq": max([since, *(e["seq"] for e in events)]), "events": events,
                                     "threads": sig, "threads_changed": changed, "app": a.view()})
    reason = str(body.get("reason") or "").strip()
    by = str(body.get("by") or "").strip()
    if action == "send":
        text, to = str(body.get("text") or "").strip(), str(body.get("to") or "").strip()
        if not text or not to:
            return h._error(400, "to and text are needed")
        ev = a._event("message", to=to, text=text[:8000], by=by, thread=body.get("thread"))
        return h._json(200, {"sent": True, "seq": ev["seq"]})
    if not reason:
        return h._error(400, "give a reason: the user reads it")
    if action == "restart":
        if not a.running() and not a.command:
            return h._error(409, "the app is not running: app_run starts it")
        out = a.request_restart(reason, thread=body.get("thread"), build=_build(it) if body.get("build") else None,
                                by=by)
        return h._json(200, out)
    # stop: the user is asked as for a restart
    if not a.running():
        return h._json(200, {"outcome": "not running", **a.view()})
    class _Ask:  # noqa: N801 - the shape Consent.ask reads
        id = "stop"
        reasons = [{"reason": reason, "thread": body.get("thread"), "by": by}]
    how = a.consent(_Ask())
    code = a.stop()
    return h._json(200, {"outcome": "stopped", "asked": how, "code": code})


def page_request(h: "Handler", entry: dict, it: folder_mod.Item, action: str, body: dict) -> None:
    """Start app and Stop app on the app item's page (p-waaxaw s7-6, amos c3):
    the page's own write rules (X-Waterrise, its origin), like ▶ Run on a step.

        POST start  {command}: the run command as the page showed it; starts the
                    app unless it runs, and answers at once (the page shows
                    starting, then running)
        POST stop   {}: the user's own click, so nobody is asked; answers at once
    """
    if it.kind != "app":
        return h._error(404, "no such app")
    a = app_of(entry, it)
    if action == "start":
        run = it.data.get("run")
        if not isinstance(run, str) or not run.strip():
            return h._error(409, f"{it.id} has no run command: add `run = \"…\"` to its file")
        if body.get("command") != run:
            return h._error(409, "the run command changed since the page showed it: reload and look again")
        if a.running():
            return h._error(409, "it runs already")
        a.start(run, _ready_url(it))
        return h._json(200, a.view())
    if action == "stop":
        if not a.running():
            return h._error(409, "it is not running")
        r = a.restart
        if r is not None and not r.done.is_set():
            return h._error(409, "a restart is under way: stop it when that is done")
        threading.Thread(target=a.stop, daemon=True).start()
        return h._json(200, {"stopping": True})
    return h._error(404, "not a route")


def capture_request(h: "Handler", slug: str, item_id: str) -> None:
    """An agent's request (control token): look at a comment's element in the
    running app. Answers with what the client found, or 503 "the app is not
    open" when no client answers in CAPTURE_WAIT seconds."""
    if not h._authorized():
        return h._error(403, "the control API needs the token")
    entry = h.registry.by_slug(slug)
    if entry is None:
        return h._error(404, "no such repository")
    f = folder_mod.read(Path(entry["planning"]), central.git_root(entry))
    it = f.get(item_id) if ID_RE.match(item_id or "") else None
    if it is None or it.kind != "app":
        return h._error(404, "no such app")
    try:
        body = json.loads(h._raw or b"{}")
    except ValueError:
        return h._error(400, "not JSON")
    local = body.get("comment") if isinstance(body, dict) else None
    c = next((c for c in f.answers(it.id).get("comments", []) if c.get("id") == local), None)
    if c is None:
        return h._error(404, "no such comment")
    anchor = c.get("anchor") if isinstance(c.get("anchor"), dict) else {}
    try:
        wait = min(CAPTURE_WAIT, max(0.1, float(body.get("wait", CAPTURE_WAIT))))
    except (TypeError, ValueError):
        wait = CAPTURE_WAIT
    req = CAPTURES.ask(it.id, local, {k: anchor.get(k) for k in ("selector", "text", "tag", "src", "components")
                                      if anchor.get(k) is not None})
    try:
        if not req["event"].wait(wait):
            return h._error(503, "the app is not open: no window of it answered in "
                                 f"{wait:g} s (open it, with the dev server running)")
        result = dict(req["result"])
    finally:
        CAPTURES.drop(it.id, req["id"])
    pic = result.get("picture")
    if isinstance(pic, str):
        where = attachments_mod.path(it.id, pic)
        result["picture_path"] = str(where) if where is not None and where.is_file() else None
    return h._json(200, {"comment": local, **result})


# --------------------------------------------------------------------------- #
# the routes
# --------------------------------------------------------------------------- #

def handle(h: "Handler", method: str, parts: list[str]) -> None:
    """`parts` is the path: ["app", slug, a-id, ...]. A write's body is in h._raw."""
    if len(parts) < 4:
        return h._error(404, "not found")
    try:
        entry, f, it = admit(h, parts[1], parts[2])
        return _route(h, method, parts[3:], entry, f, it)
    except Refused as e:
        return h._error(e.status, str(e))


def _body(h: "Handler") -> dict:
    try:
        data = json.loads(h._raw or b"{}")
    except ValueError:
        raise Refused(400, "not JSON") from None
    if not isinstance(data, dict):
        raise Refused(400, "not a JSON object")
    return data


def _route(h: "Handler", method: str, rest: list[str], entry: dict, f: folder_mod.Folder,
           it: folder_mod.Item) -> None:
    path = f.answers_path(it.id)
    if rest == ["client.js"] and method == "GET":
        p = STATIC / CLIENT
        if not p.is_file():
            raise Refused(404, "no client")
        return h._send(200, p.read_bytes(), "text/javascript; charset=utf-8")
    if rest == ["restart"] and method == "GET":
        return h._json(200, CONSENT.view(it.id))
    if rest == ["restart"] and method == "POST":
        what = _body(h).get("answer")
        try:
            ok = CONSENT.answer(it.id, what)
        except ValueError as e:
            raise Refused(400, str(e)) from None
        return h._json(200 if ok else 404, {"answered": ok} if ok else {"error": "no restart is asked about"})
    if rest == ["listening"] and method == "GET":
        return h._json(200, {"listening": listening(entry, it.id)})
    if rest == ["events"] and method == "GET":
        CAPTURES.seen(it.id)
        q = parse_qs(urlsplit(h.path).query)
        since = (q.get("since") or [""])[0]
        wait = EVENTS_WAIT
        try:
            wait = min(EVENTS_WAIT, max(0.0, float((q.get("wait") or [EVENTS_WAIT])[0])))
        except ValueError:
            pass
        end = time.monotonic() + wait
        sig = signature(entry, f, it)
        while sig == since and time.monotonic() < end:
            time.sleep(EVENTS_TICK)
            CAPTURES.seen(it.id)        # held open by the client: the app is open
            sig = signature(entry, f, it)
        return h._json(200, {"signature": sig, "changed": sig != since})
    if rest == ["comments"] and method == "GET":
        ans = f.answers(it.id)
        return h._json(200, {"item": it.id, "title": it.data.get("title"), "pictures": it.data.get("pictures", True),
                             "threads": [thread(it.id, c, ans) for c in ans.get("comments", []) if isinstance(c, dict)]})
    if rest == ["comments"] and method == "POST":
        body = _body(h)
        text = body.get("text") or ""
        if not isinstance(text, str):
            raise Refused(400, "text must be a string")
        try:
            files = attachments_mod.record(it.id, body.get("files"), body.get("names"))
        except ValueError as e:
            raise Refused(400, str(e)) from None
        if not text.strip() and not files:
            raise Refused(400, "a comment needs text")
        anchor = None
        if body.get("anchor") is not None:
            anchor, problem = answers_mod.anchor(body["anchor"], "app")
            if problem:
                raise Refused(400, problem)
            pic = body["anchor"].get("picture") if isinstance(body["anchor"], dict) else None
            if pic and (anchor.get("picture") is None or attachments_mod.path(it.id, pic) is None
                        or not attachments_mod.path(it.id, pic).is_file()):
                raise Refused(400, "anchor.picture is not a file uploaded for this app")
        made = {}

        def change(d: dict) -> None:
            cid = answers_mod.next_comment_id(d)
            entry_ = {"id": cid, "on": "", "text": text.strip(), "at": answers_mod.now()}
            if files:
                entry_["files"] = files
            if anchor:
                entry_["anchor"] = anchor
            d.setdefault("comments", []).append(entry_)
            made["c"] = entry_
        answers_mod.update(path, it.id, change)
        return h._json(200, thread(it.id, made["c"]))
    if len(rest) == 3 and rest[0] == "comments" and rest[2] in ("reply", "resolve"):
        if not re.match(COMMENT_ID, rest[1]):
            raise Refused(404, "no such comment")
        local = rest[1]
        if not any(c.get("id") == local for c in f.answers(it.id).get("comments", [])):
            raise Refused(404, "no such comment")
        body = _body(h)
        if rest[2] == "reply" and method == "POST":
            return _reply(h, f, it, local, body)
        if rest[2] == "resolve" and method == "PUT":
            if not isinstance(body.get("resolved"), bool):
                raise Refused(400, "resolved must be true or false")
            got = {}

            def change(d: dict) -> None:
                c = next((c for c in d.get("comments", []) if c.get("id") == local), None)
                if c is None:
                    return
                if body["resolved"]:
                    c["resolved"] = {"at": answers_mod.now(), "by": "user"}
                    answers_mod.release(c)
                else:
                    c.pop("resolved", None)
                got["c"] = c
            answers_mod.update(path, it.id, change)
            return h._json(200, thread(it.id, got["c"]))
    if rest == ["draft"]:
        return _draft(h, method, it)
    if rest == ["captures"] and method == "GET":
        CAPTURES.seen(it.id)
        return h._json(200, {"captures": CAPTURES.pending(it.id)})
    if len(rest) == 2 and rest[0] == "captures" and method == "POST":
        body = _body(h)
        result = {"found": bool(body.get("found"))}
        if isinstance(body.get("picture"), str):
            p = attachments_mod.path(it.id, body["picture"])
            if p is None or not p.is_file():
                raise Refused(400, "picture is not a file uploaded for this app")
            result["picture"] = body["picture"]
        rect = answers_mod.anchor({"selector": "x", "rect": body.get("rect"), "styles": body.get("styles")}, "app")[0]
        for k in ("rect", "styles"):
            if rect and k in rect:
                result[k] = rect[k]
        if isinstance(body.get("why"), str):
            result["why"] = body["why"][:300]
        if not CAPTURES.answer(it.id, rest[1], result):
            raise Refused(404, "no such capture, or answered already")
        return h._json(200, {"ok": True})
    if rest == ["upload"] and method == "POST":
        from urllib.parse import unquote
        name = unquote(h.headers.get("X-Filename") or "")
        try:
            stored = attachments_mod.store(it.id, name, h._raw or b"")
        except ValueError as e:
            raise Refused(400, str(e)) from None
        return h._json(200, {"file": stored, "name": name or stored.split("-", 1)[1]})
    if len(rest) == 2 and rest[0] == "file" and method == "GET":
        return h._attachment(it.id, rest[1])
    raise Refused(404, "not found")


# --------------------------------------------------------------------------- #
# drafts: what the user is typing, kept by the service (p-waaxaw s2-2)
# --------------------------------------------------------------------------- #

DRAFT_MAX = 64 * 1024


def draft_path(item_id: str) -> Path:
    return dirs.state() / "drafts" / f"{item_id}.json"


def read_draft(item_id: str) -> dict | None:
    try:
        data = json.loads(draft_path(item_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _draft(h: "Handler", method: str, it: folder_mod.Item) -> None:
    """The client's draft for this app: the box it had open (text, anchor,
    where), and the replies being written, by thread. The client keeps the
    same in localStorage; this copy outlives a new origin, port or profile."""
    path = draft_path(it.id)
    if method == "GET":
        return h._json(200, read_draft(it.id) or {"draft": None, "at": None})
    if method == "DELETE":
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return h._json(200, {"draft": None, "at": None})
    if method != "PUT":
        raise Refused(404, "not found")
    if len(h._raw or b"") > DRAFT_MAX:
        raise Refused(413, f"a draft is at most {DRAFT_MAX // 1024} KiB")
    body = _body(h)
    if "draft" not in body or not isinstance(body["draft"], (dict, type(None))):
        raise Refused(400, "draft must be an object or null")
    record = {"draft": body["draft"], "at": answers_mod.now()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8", newline="\n")
    lock.replace(tmp, path)
    return h._json(200, record)


def _reply(h: "Handler", f: folder_mod.Folder, it: folder_mod.Item, local: str, body: dict) -> None:
    pick = body.get("pick")
    text = body.get("text") or ""
    if not isinstance(text, str):
        raise Refused(400, "text must be a string")
    files: list = []
    if pick is None:
        try:
            files = attachments_mod.record(it.id, body.get("files"), body.get("names"))
        except ValueError as e:
            raise Refused(400, str(e)) from None
        if not text.strip() and not files:
            raise Refused(400, "a reply needs text")
    got: dict = {}

    def change(d: dict) -> None:
        c = next((c for c in d.get("comments", []) if c.get("id") == local), None)
        if c is None:
            return
        if pick is not None:
            try:
                msg = answers_mod.pick_message(c, pick, text)
            except ValueError as e:
                got["error"] = str(e)
                return
        else:
            msg = {"by": "user", "text": text.strip(), "at": answers_mod.now()}
            if files:
                msg["files"] = files
        c.setdefault("replies", []).append(msg)
        c.pop("resolved", None)
        got["c"] = c
    answers_mod.update(f.answers_path(it.id), it.id, change)
    if "error" in got:
        raise Refused(409 if "no open question" in got["error"] or "answered" in got["error"] else 400, got["error"])
    return h._json(200, thread(it.id, got["c"]))
