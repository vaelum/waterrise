"""Which plans an agent is working right now (amos, 2026-12-05).

The waterrise MCP server (waterrise/mcp) leaves a heartbeat each time an agent
calls `plan_status` or `wait_for_plan` for a plan; the service reads them and
the pages show "being worked on" or "agent waiting on you".

One file per MCP server process, in the state folder: `working/<pid>.json`
with its plans, and `working/<pid>.lock`, which the process holds for as long
as it runs. A lock the service can take belongs to a process that has ended
(its session closed): its plans are not worked any more, and both files go.
A process that lives on but stopped calling goes stale by age: an agent calls
`plan_status` before every step and a wait refreshes its heartbeat on every
poll, so a heartbeat older than a long step is an agent doing something else.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import dirs, lock

WORKING_FOR = 60 * 60     # seconds a `working` heartbeat counts: the longest step
WAITING_FOR = 3 * 60      # a waiting agent refreshes it on every poll (15 s)
STATES = ("working", "waiting")


def folder() -> Path:
    return dirs.state() / "working"


# ---- the MCP server's side --------------------------------------------------- #

_mine: dict[str, dict] = {}
_held = None                # this process's lock, and the folder it is in
_held_in: Path | None = None
_guard = threading.Lock()


def _file() -> Path:
    return folder() / f"{os.getpid()}.json"


def _write() -> None:
    path = _file()
    tmp = path.with_suffix(".json.tmp")
    # parent: the agent's process (Claude Code starts its MCP servers itself),
    # which the hook finds among its own ancestors (hook.py).
    tmp.write_text(json.dumps({"pid": os.getpid(), "parent": os.getppid(), "plans": list(_mine.values())}),
                   encoding="utf-8", newline="\n")
    lock.replace(tmp, path)


def touch(repo: Path | str, plan_id: str, state: str, shown: list | None = None) -> None:
    """The agent is on `plan_id` of the project at `repo`: `working`, or
    `waiting` on the user. `shown`: what the tool just told it is for it (the
    status's `for_agent`), which the hook does not tell it again. Never fails
    the tool that calls it."""
    global _held, _held_in
    if state not in STATES:
        raise ValueError(state)
    try:
        with _guard:
            if _held_in != folder():
                # The first heartbeat, or the state folder moved (only tests move it).
                if _held is not None:
                    lock.release(_held)
                _held, _held_in = None, None
                _mine.clear()
                _held = lock.acquire(folder() / f"{os.getpid()}.lock", wait=False)
                _held_in = folder()
            key = f"{repo}|{plan_id}"
            if shown is None:
                shown = (_mine.get(key) or {}).get("shown") or []
            _mine[key] = {"repo": str(repo), "id": plan_id, "state": state, "at": time.time(), "shown": shown}
            _write()
    except Exception:  # noqa: BLE001 - a marker on a page is not worth an agent's error
        pass


def clear(repo: Path | str, plan_id: str) -> None:
    """The plan is done: nothing to show for it any more."""
    try:
        with _guard:
            if _mine.pop(f"{repo}|{plan_id}", None) is not None and _held_in == folder():
                _write()
    except Exception:  # noqa: BLE001
        pass


# ---- the service's side ------------------------------------------------------ #

def _alive(pid: str) -> bool:
    """Whether the process that wrote `<pid>.json` still runs: it holds its lock."""
    path = folder() / f"{pid}.lock"
    if not path.exists():
        return False
    try:
        fh = lock.acquire(path, wait=False)
    except (BlockingIOError, OSError):
        return True
    lock.release(fh)
    return False


def read(now: float | None = None, working_for: float = WORKING_FOR) -> list[dict]:
    """Every plan an agent is on now: {repo, id, state, at, pid, parent, shown}.
    Files of processes that ended are removed on the way. `working_for`: how old
    a `working` heartbeat may be (a stop reaches further back, stops.py)."""
    from . import stops
    now = time.time() if now is None else now
    stopped = [e for e in stops.read() if e.get("saved")]
    out: list[dict] = []
    try:
        files = sorted(folder().glob("*.json"))
    except OSError:
        return out
    for f in files:
        pid = f.stem
        if not _alive(pid):
            for gone in (f, f.with_suffix(".lock")):
                try:
                    lock.remove(gone)
                except OSError:
                    pass
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            plans, parent = data.get("plans") or [], data.get("parent")
        except (OSError, ValueError, AttributeError):
            continue
        for p in plans:
            if not isinstance(p, dict) or p.get("state") not in STATES or not isinstance(p.get("id"), str):
                continue
            age = now - float(p.get("at") or 0)
            if age < (working_for if p["state"] == "working" else WAITING_FOR):
                beat = {"repo": str(p.get("repo") or ""), "id": p["id"], "state": p["state"], "at": p["at"],
                        "pid": int(pid) if pid.isdigit() else 0,
                        "parent": parent if isinstance(parent, int) else None,
                        "shown": [x for x in p.get("shown") or [] if isinstance(x, str)]}
                if not stops.over(beat, stopped):     # it said it stopped: not worked any more
                    out.append(beat)
    return out


def _key(path: str) -> str:
    try:
        path = str(Path(path).resolve())
    except OSError:
        pass
    return os.path.normcase(os.path.normpath(path))


def for_repo(entry_path: str, ids, beats: list[dict]) -> dict[str, dict]:
    """What `beats` says of the project at `entry_path`, by plan id: a beat
    from the project itself, or from a worktree of it (any other path) for an
    id the project has. Waiting wins over working when two agents are on one."""
    here = _key(entry_path)
    ids = set(ids)
    out: dict[str, dict] = {}
    for b in beats:
        if b["id"] not in ids:
            continue
        same = _key(b["repo"]) == here
        if not same and any(_key(x["repo"]) == here and x["id"] == b["id"] for x in beats):
            continue
        had = out.get(b["id"])
        if had is None or (had["state"] == "working" and b["state"] == "waiting"):
            out[b["id"]] = {"state": b["state"], "at": b["at"]}
    return out


def signature(beats: list[dict]) -> str:
    """Changes when a plan starts or stops being worked, or its agent starts or
    stops waiting; not on every heartbeat."""
    return ";".join(sorted(f"{b['repo']}|{b['id']}|{b['state']}" for b in beats))
