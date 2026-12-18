"""The answers file: what the user decided, ticked, approved and said.

`planning/answers/<id>.json`, one per item, keyed by the item's id so that a
move or a rename of the item moves nothing here. The service is its writer: it
changes one entry per request, under a lock, and replaces the file atomically,
so two tabs (or two repositories) never overwrite each other. The two
commands that also write it — `resolve` and `convert` — go through `update`
too. Agents read it through `status` and `gate`, never by hand.

    {
      "format": 1,
      "item": "p-3p758x",
      "decisions": {"<local>": {"selected": [...], "text": "", "at": "…", "source"?: "…"}},
      "steps":     {"<local>": {"state": "done" | "open", "at": "…"}},
      "approvals": {"<local>": {"verdict": "approved" | "disapproved", "note": "",
                                "at": "…", "sha256": "…", "snapshot": {...}}},
      "plan_approval": {"verdict": …, "note": "", "at": "…", "sha256": "…", "snapshot": [...]},
      "comments":  [{"id": "c1", "on": "<local or ''>", "text": "…", "at": "…", "files"?: [...],
                     "anchor"?: {"selector": "…", "text": "…", "tag": "…"},
                     "replies": [{"by": "agent" | "user", "text": "…", "at": "…", "done"?: true,
                                  "ask"?: {"options": ["…", …], "multiple": false},
                                  "picked"?: [0], "question"?: 1, "files"?: [...]}],
                     "resolved"?: {"at": "…", "by": "user" | "migrated"}}],
      "threads":   2,
      "leases"?:   {"<path>": {"thread": "c3", "by": "…", "at": "…"}},   (an app's: files its agents change)

A comment is a thread (amos, 2026-11-29): the user's first message is its
`text`, then `replies` from either side. Only the user resolves a thread, in
the page; the agent's `resolve` is a reply marked `done`. It waits on the agent
while the last message is the user's. `threads` says the file is in this form:
an older file is read as if it were (`_as_threads`), and written so the next
time it changes.

An agent's reply may `ask` a question with options; the user's answer is their
next message, with `picked` (the options' indexes) and `question` (the index
in `replies` of the question it answers). Any message of the user's after a
question answers it, a pick or their own words.

A message may have `files`: what the user attached to it, kept on this machine
only (attachments.py).

A comment on a report may have an `anchor`: the element of its document the
user clicked, as a CSS selector, the start of its text and its tag. A comment
on an app (p-waaxaw) has a larger one, made in the running app: where the
element's source is (`src`, `call`, `chain`, as `file:line:col`), the React
components around it, its `rect` and computed `styles`, the `page` (url,
title, viewport, theme, and what the app's context hook gave), and its `picture`, an
attachment's stored name (attachments.py).

A thread may be `claimed` ({by, at}) by the agent working it, so no other
session takes it (`waterrise claim`); the agent's next reply or resolve
releases it. An agent's resolve that changed nothing on purpose marks its reply
`"proposed": "wontfix"`, which the user confirms by resolving it.
      "order"?:    {"folder": "todo", "rank": 2, "at": "…"}
    }

`order` is where the user dragged the item in its folder's lane. It counts
only while the item is still in that folder.

Which worktree a plan belongs to is not here. A branch changes a plan's answers
file, so an assignment beside them would make the merge conflict. It has one
file of its own, `planning/assignments.json` in the main checkout, which
branches do not change, written the same way by `assign` and the page:

    {"format": 1, "plans": {"p-3p758x": {"name": "foo", "at": "…", "by": "page"}}}
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from . import lock as lock_mod
from .types import FORMAT

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


THREADS = 2


def empty(item: str) -> dict:
    return {"format": FORMAT, "item": item, "decisions": {}, "steps": {}, "approvals": {},
            "comments": [], "threads": THREADS}


def _as_threads(data: dict) -> None:
    """Comments from before threads, as threads (amos, 2026-11-29): one with an
    answer was dealt with, so it is resolved; one the agent marked handled
    keeps its note as the agent's last reply. One without either stays open."""
    if data.get("threads") == THREADS:
        return
    for c in data.get("comments") or []:
        if not isinstance(c, dict):
            continue
        replies = c.get("replies") if isinstance(c.get("replies"), list) else []
        for r in replies:
            if isinstance(r, dict):
                r.setdefault("by", "agent")
        old = c.get("resolved")
        if isinstance(old, dict):
            replies.append({"by": "agent", "text": str(old.get("note") or "handled"),
                            "at": str(old.get("at") or c.get("at") or ""), "done": True})
        if old or replies:
            last = replies[-1].get("at") if replies and isinstance(replies[-1], dict) else None
            c["resolved"] = {"at": str(last or c.get("at") or ""), "by": "migrated"}
        c["replies"] = replies
    data["threads"] = THREADS


def messages(c: dict) -> list[dict]:
    """A thread's messages in order: the user's first, then the replies."""
    first = {"by": "user", "text": str(c.get("text") or ""), "at": str(c.get("at") or "")}
    if c.get("files"):
        first["files"] = c["files"]
    return [first] + [r for r in (c.get("replies") or []) if isinstance(r, dict)]


ASK_MAX = 8  # options in one question


def ask_line(m: dict) -> str:
    """An agent's question with options, as the end of its line in `status`:
    " [options: A | B]", or "" for any other message."""
    ask = m.get("ask") if isinstance(m, dict) else None
    if not isinstance(ask, dict) or not isinstance(ask.get("options"), list):
        return ""
    kind = "pick any of" if ask.get("multiple") else "options"
    return f" [{kind}: " + " | ".join(str(o) for o in ask["options"]) + "]"


def open_question(c: dict) -> tuple[int, dict] | None:
    """The agent's question with options that the user has not answered yet:
    its index in `replies` and its `ask`. A question is answered by any message
    of the user's after it, a pick or their own words; only the last one asked
    can be open."""
    replies = [r for r in (c.get("replies") or []) if isinstance(r, dict)]
    for i in range(len(replies) - 1, -1, -1):
        r = replies[i]
        if r.get("by") == "user":
            return None
        ask = r.get("ask")
        if r.get("by", "agent") == "agent" and isinstance(ask, dict) and isinstance(ask.get("options"), list):
            return i, ask
    return None


def pick_message(c: dict, pick, extra: str = "") -> dict:
    """The user's answer to the thread's open question: their next message,
    naming the options picked. Raises ValueError on a pick that does not fit."""
    q = open_question(c)
    if q is None:
        raise ValueError("this thread has no open question")
    i, ask = q
    options = ask["options"]
    if not isinstance(pick, list) or not pick or not all(isinstance(n, int) and not isinstance(n, bool) for n in pick):
        raise ValueError("pick must be a list of option numbers")
    if len(set(pick)) != len(pick) or any(n < 0 or n >= len(options) for n in pick):
        raise ValueError("pick names an option the question does not have")
    if len(pick) > 1 and not ask.get("multiple"):
        raise ValueError("this question takes one option")
    pick = sorted(pick)
    text = "Picked: " + ", ".join(str(options[n]) for n in pick)
    if extra.strip():
        text += "\n\n" + extra.strip()
    return {"by": "user", "text": text, "at": now(), "picked": pick, "question": i}


def waits_on(c: dict) -> str | None:
    """Who a thread waits on: the agent while the last word is the user's, the
    user once the agent has answered; nobody once the user resolved it."""
    if c.get("resolved"):
        return None
    return "agent" if messages(c)[-1].get("by") == "user" else "user"


def read(path: Path, item: str = "") -> dict:
    """The answers at `path`, or an empty set. A file that is not JSON reads as
    empty with an `_error` key, which `check` reports."""
    base = empty(item)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return base
    except (OSError, ValueError) as e:
        base["_error"] = str(e)
        return base
    if not isinstance(data, dict):
        base["_error"] = "not a JSON object"
        return base
    for key, value in base.items():
        if key != "threads":
            data.setdefault(key, value)
    _as_threads(data)
    return data


@contextmanager
def _locked(path: Path, lock_file: Path | None = None):
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        # And across processes: a `planning resolve` in a terminal while the
        # service writes the same file.
        with lock_mod.held(lock_file or path.parent / f".{path.name}.lock"):
            yield


def write(path: Path, data: dict) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        # mkstemp makes the file 0600; answers are committed like any other file.
        os.chmod(tmp, 0o644)
        lock_mod.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update(path: Path, item: str, change: Callable[[dict], None]) -> dict:
    """Read, apply `change` to one part, write — all under the file's lock."""
    with _locked(path):
        data = read(path, item)
        data.pop("_error", None)
        data["item"] = item
        change(data)
        write(path, data)
        return data


def read_assignments(path: Path) -> tuple[dict[str, dict], str | None]:
    """Plan id -> its assignment, from the project's assignments file, and what
    is wrong with the file, if anything. Missing is not wrong."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return {}, str(e)
    plans = data.get("plans") if isinstance(data, dict) else None
    if not isinstance(plans, dict):
        return {}, "no `plans` object in it"
    return {k: v for k, v in plans.items() if isinstance(v, dict)}, None


def update_assignments(path: Path, change: Callable[[dict[str, dict]], None]) -> dict[str, dict]:
    """Read, apply `change`, write, under a lock. The lock is in `answers/`,
    where a planning folder's .gitignore already covers it."""
    lock_file = path.parent / "answers" / f".{path.name}.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path, lock_file):
        plans, _ = read_assignments(path)
        change(plans)
        write(path, {"format": FORMAT, "plans": plans})
        return plans


def comment_target(c: dict) -> str:
    """What a comment is on, for a line an agent reads: the element of a
    report or an app, a local id, or "" for the whole item. An app's element
    starts with its source line, which is what the agent changes."""
    a = c.get("anchor")
    if isinstance(a, dict) and a.get("selector"):
        text = str(a.get("text") or "")
        text = text if len(text) <= 60 else text[:57] + "..."
        if a.get("src"):
            return f"{a['src']} <{a.get('tag') or 'element'}> \"{text}\""
        return f"<{a.get('tag') or 'element'}> \"{text}\" ({a['selector']})"
    return str(c.get("on") or "")


# --------------------------------------------------------------------------- #
# anchors: the element a comment is on
# --------------------------------------------------------------------------- #

_SRC = re.compile(r"^[^\s]{1,400}:\d{1,7}(?::\d{1,7})?$")
_COMPONENT = re.compile(r"^[\w$.:-]{1,80}$")
APP_CONTEXT_MAX = 4096      # bytes of the app's own context, as JSON
STYLES_MAX = 60             # computed style properties kept


def _flat(val: object, most: int) -> str:
    return " ".join(str(val).split())[:most]


def _numbers(raw: object, keys: tuple[str, ...]) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in keys:
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e7:
            out[k] = round(float(v), 1)
    return out or None


def anchor(raw: object, kind: str) -> tuple[dict | None, str]:
    """The element a comment is on, as a picker described it, checked and cut
    to size: (the anchor, "") or (None, what is wrong). A report's is a CSS
    selector, the start of its text and its tag. An app's adds what the app's
    client saw at the click (see the module's docstring); a part that is not
    of its form is left out rather than refused, so one odd value never loses
    a comment, but the selector, text and tag must be there."""
    if kind not in ("report", "app"):
        return None, "only a comment on a report or an app is on an element"
    if not isinstance(raw, dict):
        return None, "anchor must be {selector, text, tag}"
    out: dict = {}
    for key, most in (("selector", 600), ("text", 200), ("tag", 24)):
        val = raw.get(key, "")
        if not isinstance(val, str):
            return None, f"anchor.{key} must be text"
        out[key] = " ".join(val.split())[:most]
    if not out["selector"]:
        return None, "anchor.selector is empty"
    if kind != "app":
        return out, ""
    for key in ("src", "call"):
        v = raw.get(key)
        if isinstance(v, str) and _SRC.match(v.strip()):
            out[key] = v.strip().replace("\\", "/")
    chain = raw.get("chain")
    if isinstance(chain, list):
        kept = [x.strip().replace("\\", "/") for x in chain if isinstance(x, str) and _SRC.match(x.strip())][:16]
        if kept:
            out["chain"] = kept
    comps = raw.get("components")
    if isinstance(comps, list):
        kept = [x for x in comps if isinstance(x, str) and _COMPONENT.match(x)][:12]
        if kept:
            out["components"] = kept
    rect = _numbers(raw.get("rect"), ("x", "y", "width", "height"))
    if rect:
        out["rect"] = rect
    styles = raw.get("styles")
    if isinstance(styles, dict):
        kept = {_flat(k, 60): _flat(v, 200) for k, v in list(styles.items())[:STYLES_MAX]
                if isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool)}
        if kept:
            out["styles"] = kept
    page = raw.get("page")
    if isinstance(page, dict):
        p: dict = {}
        if isinstance(page.get("url"), str):
            p["url"] = page["url"].strip()[:500]
        if isinstance(page.get("title"), str) and page["title"].strip():
            p["title"] = _flat(page["title"], 200)
        vp = _numbers(page.get("viewport"), ("width", "height"))
        if vp:
            p["viewport"] = vp
        if isinstance(page.get("theme"), str):
            p["theme"] = _flat(page["theme"], 20)
        if "app" in page and page["app"] is not None:
            try:
                text = json.dumps(page["app"], ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                text = ""
            if text and len(text.encode("utf-8")) <= APP_CONTEXT_MAX:
                p["app"] = page["app"]
            elif text:
                p["app"] = {"_cut": text[:APP_CONTEXT_MAX // 2]}
        if p:
            out["page"] = p
    pic = raw.get("picture")
    if isinstance(pic, str) and re.match(r"^u[0-9a-z]{8}-[\w.-]{1,120}$", pic):
        out["picture"] = pic
    return out, ""


# --------------------------------------------------------------------------- #
# claims: the agent working a thread
# --------------------------------------------------------------------------- #

class Claimed(Exception):
    """Another agent holds the thread."""


def claimer() -> str:
    """Who claims when no name is given: the agent tool's session if it says
    which (Claude Code does), else this process's parent."""
    for name in ("WATERRISE_AGENT", "CLAUDE_CODE_SESSION_ID"):
        v = (os.environ.get(name) or "").strip()
        if v:
            return v if name == "WATERRISE_AGENT" else f"session {v[:8]}"
    return f"process {os.getppid()}"


def claim(c: dict, who: str, *, take: bool = False) -> dict | None:
    """Claim the thread `c` for `who`; returns the claim it replaced, if it
    was someone else's (only with `take`). Raises Claimed, naming the holder,
    when another agent has it and `take` is not given, and ValueError on a
    thread the user resolved."""
    if c.get("resolved"):
        raise ValueError(f"{c.get('id')} is resolved")
    held = c.get("claimed") if isinstance(c.get("claimed"), dict) else None
    if held and held.get("by") != who and not take:
        raise Claimed(f"{c.get('id')} is claimed by {held.get('by')} since {held.get('at')}")
    c["claimed"] = {"by": who, "at": now()}
    return held if held and held.get("by") != who else None


def release(c: dict) -> None:
    c.pop("claimed", None)


# --------------------------------------------------------------------------- #
# leases on files (p-waaxaw s7-1, d-parallel): the agents of an app's threads
# share one checkout, so each takes the files it will change first.
#   "leases": {"src/views/Files.tsx": {"thread": "c3", "by": "ui-a-…-c3", "at": "…"}}
# --------------------------------------------------------------------------- #

LEASE_STALE = 30 * 60      # seconds: an agent that went quiet this long has let go


class Leased(Exception):
    """Another thread holds a file."""


def _age(at: str, at_now: _dt.datetime | None = None) -> float:
    try:
        t = _dt.datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    return ((at_now or _dt.datetime.now(_dt.timezone.utc)) - t).total_seconds()


def lease_holder(data: dict, path: str, thread: str, at_now: _dt.datetime | None = None) -> dict | None:
    """The live lease another thread has on `path`, or None: a lease of a
    resolved thread, or one older than LEASE_STALE, holds nothing."""
    held = (data.get("leases") or {}).get(path)
    if not isinstance(held, dict) or held.get("thread") == thread:
        return None
    c = next((c for c in data.get("comments", []) if c.get("id") == held.get("thread")), None)
    if c is None or c.get("resolved") or _age(held.get("at", ""), at_now) > LEASE_STALE:
        return None
    return held


def lease(data: dict, thread: str, who: str, paths: list[str]) -> list[dict]:
    """Lease `paths` for `thread`, all or none. Returns the stale or ended
    leases it took over; raises Leased naming the first live holder."""
    for p in paths:
        held = lease_holder(data, p, thread)
        if held is not None:
            raise Leased(f"{p} is leased by {held.get('thread')} ({held.get('by')}) since {held.get('at')}")
    leases = data.setdefault("leases", {})
    taken = [dict(leases[p], path=p) for p in paths
             if isinstance(leases.get(p), dict) and leases[p].get("thread") != thread]
    for p in paths:
        leases[p] = {"thread": thread, "by": who, "at": now()}
    return taken


def release_leases(data: dict, thread: str, paths: list[str] | None = None) -> list[str]:
    """Drop `thread`'s leases (only `paths`, if given); returns what was dropped."""
    leases = data.get("leases") or {}
    gone = [p for p, x in leases.items()
            if isinstance(x, dict) and x.get("thread") == thread and (paths is None or p in paths)]
    for p in gone:
        del leases[p]
    if "leases" in data and not leases:
        del data["leases"]
    return gone


def leases_of(data: dict, thread: str) -> list[str]:
    return sorted(p for p, x in (data.get("leases") or {}).items() if isinstance(x, dict) and x.get("thread") == thread)


def next_comment_id(data: dict) -> str:
    n = 0
    for c in data.get("comments", []):
        cid = str(c.get("id", ""))
        if cid.startswith("c") and cid[1:].isdigit():
            n = max(n, int(cid[1:]))
    return f"c{n + 1}"


def answered(entry: dict | None) -> bool:
    return bool(entry) and (bool(entry.get("selected")) or bool((entry.get("text") or "").strip()))
