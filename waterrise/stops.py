"""Stop work and push the current state: the overview's button, for every agent
working a plan on this machine (amos, 2026-12-24).

A pause belongs to one plan and keeps its agent waiting; a stop is for all of
them and ends their turns, with everything they had saved and pushed, so that
the work can be resumed in a later session.

The service writes the request into the state folder, `stops.json`: one entry
per plan and agent, from the heartbeats (working.py). An agent hears of it

  * between two of its tool calls, from the PostToolUse hook (hook.py), its
    subagents too;
  * at once while it waits in `wait_for_plan`, and at its next `plan_status`
    or `app_watch`.

It then saves, pushes, and says so with `waterrise stopped <id> --note …`,
which the page shows. Nothing kills a process: an agent in the middle of a long
command hears of the stop when that command ends.

Resuming needs no switch. An entry is for one agent process, so a new session
on the plan is not stopped; and once an agent has said it stopped, its next
`plan_status` (the user told it to go on) clears the entry.

It is kept beside the heartbeats and not in the answers files, since it is
about this machine's processes, and since a write in the repository would leave
it dirty right after the agent pushed it.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from . import dirs, lock, working

# A working agent's heartbeat this old still counts for a stop: the pages drop
# the marker after an hour, but a step may take longer, and "all" means all.
REACH = 12 * 60 * 60
KEEP = 14 * 24 * 60 * 60     # seconds a finished entry is shown at most


def path() -> Path:
    return dirs.state() / "stops.json"


def read() -> list[dict]:
    """{repo, id, pid, parent, at, told, saved, note} each; `told` and `saved`
    are times or None."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        entries = data["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("repo"), str)
            and isinstance(e.get("id"), str) and isinstance(e.get("pid"), int)
            and isinstance(e.get("at"), (int, float))] if isinstance(entries, list) else []


@contextmanager
def _change():
    """The entries, to change in place; written back under a lock."""
    with lock.held(path().with_suffix(".lock")):
        entries = read()
        before = json.dumps(entries)
        yield entries
        if json.dumps(entries) != before:
            tmp = path().with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"entries": entries}, indent=1), encoding="utf-8", newline="\n")
            lock.replace(tmp, path())


def same(e: dict, repo: Path | str, plan_id: str) -> bool:
    return e["id"] == plan_id and working._key(e["repo"]) == working._key(str(repo))


def over(beat: dict, entries: list[dict]) -> bool:
    """Whether the agent of this heartbeat has said it stopped since."""
    return any(e.get("saved") and e["pid"] == beat["pid"] and beat["at"] <= e["saved"]
               and same(e, beat["repo"], beat["id"]) for e in entries)


# ---- the user's side: the page ------------------------------------------------ #

def request(now: float | None = None) -> list[dict]:
    """Ask every agent working a plan on this machine to stop. Returns the
    entries asked now; those of agents that already stopped stay as they are."""
    now = time.time() if now is None else now
    beats = working.read(now, working_for=REACH)
    asked: list[dict] = []
    with _change() as entries:
        for b in beats:
            entries[:] = [e for e in entries if not (e["pid"] == b["pid"] and same(e, b["repo"], b["id"]))]
            e = {"repo": b["repo"], "id": b["id"], "pid": b["pid"], "parent": b["parent"],
                 "at": now, "told": None, "saved": None, "note": ""}
            entries.append(e)
            asked.append(e)
        entries[:] = [e for e in entries if now - (e.get("saved") or e["at"]) < KEEP]
    return asked


def clear() -> None:
    """Drop the list: finished entries go, and agents not yet told are not."""
    with _change() as entries:
        entries.clear()


def signature() -> str:
    """Changes when an agent is asked, told, or has stopped."""
    return ";".join(sorted(f"{e['repo']}|{e['id']}|{e['pid']}|{e['at']}|{e.get('told')}|{e.get('saved')}"
                           f"|{bool(e.get('saved')) or working._alive(str(e['pid']))}" for e in read()))


def view(entries: list[dict] | None = None) -> list[dict]:
    """The entries for the pages, newest first. `state`: asked (not heard
    from), told (saving), saved, or ended (its session closed before it said
    it had saved)."""
    out = []
    for e in read() if entries is None else entries:
        state = ("saved" if e.get("saved") else "ended" if not working._alive(str(e["pid"]))
                 else "told" if e.get("told") else "asked")
        out.append({"repo": e["repo"], "id": e["id"], "state": state, "at": e["at"],
                    "saved": e.get("saved"), "note": str(e.get("note") or "")})
    return sorted(out, key=lambda e: -e["at"])


# ---- the agent's side ---------------------------------------------------------- #

def pending() -> list[dict]:
    """The entries whose agents have not said they stopped."""
    return [e for e in read() if not e.get("saved")]


def asked_of(repo: Path | str, plan_id: str, pid: int | None = None) -> dict | None:
    """The request this MCP server's agent has not finished, for this plan."""
    pid = os.getpid() if pid is None else pid
    return next((e for e in pending() if e["pid"] == pid and same(e, repo, plan_id)), None)


def told(asked: list[dict], now: float | None = None) -> None:
    """These agents have been given the request."""
    now = time.time() if now is None else now
    keys = {(e["repo"], e["id"], e["pid"], e["at"]) for e in asked if not e.get("told")}
    if not keys:
        return
    with _change() as entries:
        for e in entries:
            if (e["repo"], e["id"], e["pid"], e["at"]) in keys:
                e["told"] = now


def stopped(repo: Path | str, plan_id: str, note: str, parents: set[int], now: float | None = None) -> int:
    """`waterrise stopped`: the agent saved its state. Its own entry, found by
    the session among `parents`; every open one of the plan where no parent
    matches. Returns how many it closed."""
    now = time.time() if now is None else now
    with _change() as entries:
        mine = [e for e in entries if not e.get("saved") and same(e, repo, plan_id)]
        mine = [e for e in mine if e.get("parent") in parents] or mine
        for e in mine:
            e.update(told=e.get("told") or now, saved=now, note=note)
        return len(mine)


def resumed(repo: Path | str, plan_id: str, pid: int | None = None) -> None:
    """An agent is on the plan again: what is finished for it is forgotten, by
    whichever session. A request another live agent has yet to finish stays."""
    pid = os.getpid() if pid is None else pid
    if not any(same(e, repo, plan_id) for e in read()):
        return
    with _change() as entries:
        entries[:] = [e for e in entries if not same(e, repo, plan_id) or
                      (not e.get("saved") and (e["pid"] == pid or working._alive(str(e["pid"]))))]


def text(asked: list[dict]) -> str:
    """What the agent is told, the same through the hook and the tools."""
    plans = ", ".join(f"{e['id']} ({Path(e['repo']).name})" for e in asked)
    ids = list(dict.fromkeys(e["id"] for e in asked))
    done = "; ".join(f'`waterrise stopped {i} --note "<branch, commit, what is next>"`' for i in ids)
    return f"""\
STOP WORK: the user pressed "Stop work and push current state" in waterrise's page, for every agent on this \
machine. It covers your work on {plans}. The user resumes it later, in another session that knows only what \
you write down now.

If you are a subagent: start nothing new, stop at the next safe point, commit only your own files (a message \
starting `wip:` if they are unfinished), and end your turn by reporting to the agent that started you what is \
done, what is not, and the commit. Leave the rest of this list to that agent.

Otherwise, for each plan, now and in this order:
1. Start nothing new. Tell your subagents to stop and to report as above, and wait for them. Stop the \
commands you left running in the background for this work.
2. Do not rush the step to its end: leave it `active` unless it already is done. Add a `[[log]]` entry to the \
plan: what is done, what is half done and in which files, what to do next, what you learned that is not \
written down, the branch, and any VM snapshot. Run `waterrise check`. (No plan file of yours, as for an \
app's or a report's comments: say it with `waterrise reply` in the thread you are on.)
3. If you rented a spawn VM for this: copy off what is needed, then `spawn-vm delete <vm> --snapshot` when \
its disk is worth resuming (put the snapshot's id in the log), else `--discard`. Its lease ends without you.
4. Commit all your work, unfinished too (`wip: …`), in the checkout it is in, with the plan's file and its \
answers. Only your own changes, by path; never a secret, never what others left there.
5. Push it, so that it is not on this machine alone. If the branch is the repository's main one, or a push \
to it deploys or releases something, push to a branch of its own instead: \
`git push origin HEAD:refs/heads/wip/<plan id>` (add a number if that one exists and has diverged). Never force, never a tag. This is not an approval of any \
gated step. No remote, or a refused push: leave it committed and say so in the note.
6. {done}. It tells the user that it is safe to leave.
7. Say in one line where things stand, and end your turn. Do not call `plan_status`, `wait_for_plan` or \
`app_watch` again unless the user tells you to go on: that is what resumes the plan."""
