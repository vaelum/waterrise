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
