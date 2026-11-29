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
      "comments":  [{"id": "c1", "on": "<local or ''>", "text": "…", "at": "…",
                     "anchor"?: {"selector": "…", "text": "…", "tag": "…"},
                     "replies": [{"by": "agent" | "user", "text": "…", "at": "…", "done"?: true}],
                     "resolved"?: {"at": "…", "by": "user" | "migrated"}}],
      "threads":   2,

A comment is a thread (amos, 2026-11-29): the user's first message is its
`text`, then `replies` from either side. Only the user resolves a thread, in
the page; the agent's `resolve` is a reply marked `done`. It waits on the agent
while the last message is the user's. `threads` says the file is in this form:
an older file is read as if it were (`_as_threads`), and written so the next
time it changes.

A comment on a report may have an `anchor`: the element of its document the
user clicked, as a CSS selector, the start of its text and its tag.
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
    return [first] + [r for r in (c.get("replies") or []) if isinstance(r, dict)]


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
    report, a local id, or "" for the whole item."""
    a = c.get("anchor")
    if isinstance(a, dict) and a.get("selector"):
        text = str(a.get("text") or "")
        text = text if len(text) <= 60 else text[:57] + "..."
        return f"<{a.get('tag') or 'element'}> \"{text}\" ({a['selector']})"
    return str(c.get("on") or "")


def next_comment_id(data: dict) -> str:
    n = 0
    for c in data.get("comments", []):
        cid = str(c.get("id", ""))
        if cid.startswith("c") and cid[1:].isdigit():
            n = max(n, int(cid[1:]))
    return f"c{n + 1}"


def answered(entry: dict | None) -> bool:
    return bool(entry) and (bool(entry.get("selected")) or bool((entry.get("text") or "").strip()))
