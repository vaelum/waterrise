"""`waterrise hook post-tool-use`: what the user did in a plan's page, told to
the agent working it between two of its tool calls (amos, 2026-12-05).

An agent working a plan with `/waterrise-work-plan` hears from the page only when it
calls `plan_status` or `wait_for_plan`: before a step, and while it waits. A
comment written while it is in the middle of a long step waited for the step
to end. Claude Code runs this after every tool call (a `PostToolUse` hook);
when the plan this session's agent is on has something new for it, the hook
adds it to the agent's context, and the agent deals with it at once.

It has to cost nothing in every other case:

  * no agent works a plan on this machine (no heartbeat, working.py): it reads
    one folder and ends;
  * a plan is worked, but by another session (its MCP server is not a child of
    this session's Claude Code): ends;
  * this session's plan, but its files did not change since the last call:
    a few stats, and ends;
  * they changed: one `waterrise status` (a tenth of a second), and the agent
    is told only what it has not been told, by a tool or by this hook.

It also carries the overview's "Stop work and push current state" (stops.py) to
the agents it is for, and to each of their subagents, once each.

It never fails the tool call: anything wrong, and it says nothing.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import lock, stops, working

KEEP_SESSIONS = 2 * 24 * 60 * 60  # seconds a session's file is kept after its last use


def _ancestors(pid: int, limit: int = 12) -> set[int]:
    """This process's parents, up to `limit` of them. Linux reads /proc,
    elsewhere `ps`; on Windows none are known, and the project decides."""
    out: set[int] = set()
    for _ in range(limit):
        parent = None
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                # pid (comm) state ppid …: comm may hold spaces and parentheses.
                parent = int(fh.read().rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            if os.name == "nt":
                return out
            try:
                import subprocess
                from .proc import hidden
                said = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                                      encoding="utf-8", stdin=subprocess.DEVNULL, timeout=2, **hidden()).stdout.strip()
                parent = int(said) if said else None
            except (OSError, ValueError, subprocess.SubprocessError):
                return out
        if not parent or parent in out or parent == pid:
            return out
        out.add(parent)
        pid = parent
    return out


def _mine(beats: list[dict], cwd: str) -> list[dict]:
    """The beats of this session's agent: its MCP server's parent is one of
    this hook's ancestors. Where no ancestor is known (Windows), those of the
    project the session is in."""
    if not beats:
        return []
    up = _ancestors(os.getpid())
    if up:
        return [b for b in beats if b.get("parent") in up]
    here = working._key(cwd) if cwd else ""
    return [b for b in beats if here and (here == working._key(b["repo"])
                                          or here.startswith(working._key(b["repo"]) + os.sep))]


def _state_file(session: str) -> Path:
    safe = "".join(c for c in session if c.isalnum() or c in "-_")[:80] or "unknown"
    return working.folder() / "hook" / f"{safe}.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8", newline="\n")
    lock.replace(tmp, path)
    # Sessions long over.
    for old in path.parent.glob("*.json"):
        try:
            if time.time() - old.stat().st_mtime > KEEP_SESSIONS:
                old.unlink()
        except OSError:
            pass


def _stop(asked: list[dict], path: Path, agent: str) -> str | None:
    """The stop, told once to the session's agent (unless a tool told it) and
    once to each subagent of it, which Claude Code names in `agent_id`."""
    seen = _load(path)
    new = [e for e in asked if f"stop|{e['at']}|{e['repo']}|{e['id']}|{agent}" not in seen
           and (agent or not e.get("told"))]
    if not new:
        return None
    for e in new:
        seen[f"stop|{e['at']}|{e['repo']}|{e['id']}|{agent}"] = {}
    try:
        _save(path, seen)
    except OSError:
        pass
    if not agent:
        stops.told(new)
    return stops.text(new)


def news(event: dict, *, status=None, stamp=None) -> str | None:
    """What to tell the agent of `event`'s session, or None. `status` and
    `stamp` are the waterrise MCP server's (tests give their own)."""
    from . import mcp
    status = status or mcp.status
    stamp = stamp or mcp.stamp
    cwd = str(event.get("cwd") or "")
    path = _state_file(str(event.get("session_id") or ""))
    asked = _mine(stops.pending(), cwd)
    if asked:
        # Nothing else is told meanwhile: the agent is to finish, not to start.
        return _stop(asked, path, str(event.get("agent_id") or ""))
    beats = _mine(working.read(), cwd)
    if not beats:
        return None
    seen = _load(path)
    told: list[str] = []
    changed = False
    for b in beats:
        if b["state"] != "working":
            continue                    # waiting: wait_for_plan hears it itself
        plan = mcp.Plan(repo=Path(b["repo"]), id=b["id"])
        key = f"{b['repo']}|{b['id']}"
        mine = seen.get(key) or {}
        now = [list(x) for x in stamp(plan, {"file": mine.get("file") or ""})]
        if now == mine.get("stamp"):
            continue
        changed = True
        try:
            st = status(plan)
        except Exception:  # noqa: BLE001 - the next call tries again
            continue
        stamp_now = [list(x) for x in stamp(plan, st)]
        keys = mcp.shown_keys(st)
        new = [k for k in keys if k not in b.get("shown", []) and k not in (mine.get("told") or [])]
        # Told once: what is no longer for the agent drops out, so a thread
        # that comes back to it later is told again.
        seen[key] = {"stamp": stamp_now, "file": st.get("file") or "", "told": [k for k in keys if k not in b.get("shown", [])]}
        if new:
            lines = []
            for k in new:
                what, local, text = (k.split("|", 2) + ["", ""])[:3]
                lines.append(f"  - {what}{' ' + local if local else ''}: {text}".rstrip(": "))
            told.append(f"Plan {b['id']} ({Path(b['repo']).name}): the user did this in its page while you work:\n"
                        + "\n".join(lines))
    if changed:
        try:
            _save(path, seen)
        except OSError:
            pass
    if not told:
        return None
    return ("waterrise: " + "\n\n".join(told) + "\n\nDeal with it now, before you go on with the step: call "
            "plan_status for the plan, answer each comment in its thread (`waterrise reply`), and act on what "
            "the user asked. Then carry on where you were.")


def run(event_name: str, stdin=None, stdout=None) -> int:
    """The hook's entry: Claude Code's event JSON on stdin; on stdout, the
    context to add, or nothing. Always exit 0."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:
        event = json.loads(stdin.read() or "{}")
        if not isinstance(event, dict):
            return 0
        said = news(event)
    except Exception:  # noqa: BLE001 - a hook must never get in the agent's way
        return 0
    if said:
        stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": said}}))
        stdout.flush()
    return 0


EVENTS = {"post-tool-use": "PostToolUse"}


def main(argv: list[str]) -> int:
    """`waterrise hook <event>`; an event it does not know says nothing."""
    name = EVENTS.get(argv[0]) if argv else None
    return run(name) if name else 0
