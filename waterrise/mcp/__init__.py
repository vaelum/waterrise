"""waterrise: an MCP server that lets an agent keep working a plan to the end.

The problem it solves: an agent working a plan in `planning/` stops at every
point that needs the user (a decision, an approval, a comment to answer, a step of
the user's own) and ends its turn, and the user has to come back to the chat to say
"go on". This server gives the agent a tool that *waits*: `wait_for_plan`
blocks until the user has done something in the planning page that the agent can
act on, and returns what that is. An agent started with the `work_plan` prompt
loops work → wait → work until the plan is done, so the user answers in the page
and never in the chat.

What it reads, and what it does not:

  * everything it knows comes from `waterrise status <id> --json`, run by the
    installed waterrise for the plan's project. It never reads or writes
    `planning/answers/` and never calls the planning service's API — the same
    rules the agent follows;
  * it changes nothing. Editing the plan, `gate`, `resolve` and `move` stay
    with the agent, where the transcript shows them.

The protocol is MCP over stdio (newline-delimited JSON-RPC), written out by
hand in `server.py` so it runs on a bare interpreter, like the rest of
waterrise. Everything about plans is in this module, as
pure functions of the status JSON where possible; that is what the tests feed.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .. import client
from .. import working
from ..context import locate
from ..folder import worktree_homes
from ..install import command
from ..proc import hidden

# How often a wait asks `planning status`. One status is a fraction of a second
# of Python; the user clicking is minutes apart.
POLL_SECONDS = float(os.environ.get("WORK_PLAN_POLL_SECONDS", "15"))

# How often a wait looks whether the plan's files changed: a stat of a few
# files and folders, so a comment in the page reaches a waiting agent in about
# a second; `planning status` runs only when they changed (and every
# POLL_SECONDS regardless, in case a change hides from the stats).
QUICK_SECONDS = float(os.environ.get("WORK_PLAN_QUICK_SECONDS", "0.5"))

# How long one wait blocks before it returns "nothing yet" and the agent calls
# again. Short enough that no client's tool timeout is near it, long enough
# that a quiet hour costs a handful of calls.
DEFAULT_WAIT_MINUTES = 10
MAX_WAIT_MINUTES = 60

DONE_STATES = ("done", "dropped")


class PlanError(Exception):
    """Something the agent should read and act on, not a crash."""


# --------------------------------------------------------------------------- #
# finding the plan
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Plan:
    repo: Path          # the project's root
    id: str             # p-xxxxxx

    @property
    def label(self) -> str:
        return f"{self.repo.name}:{self.id}"


def _key(path: Path | str) -> str:
    """A path as compared here. On Windows git prints `C:/Users/…` while
    Python resolves to `c:\\Users\\…` or a short `RUNNER~1` name: resolved,
    normalised and case-folded, the two are the same."""
    try:
        path = Path(path).resolve()
    except OSError:
        pass
    return _norm(str(path))


def _norm(path: str, flavour=os.path) -> str:
    return flavour.normcase(flavour.normpath(path))


def known_repos(cwd: Path | None = None) -> list[tuple[str, Path, Path]]:
    """(name, root, planning folder) of the projects to search for a bare id:
    the current one first, then every one `serve` has registered, in its order.

    Names repeat: a deploy tree that is a clone of a repository registers under
    the same name as the working checkout.
    """
    found: list[tuple[str, Path, Path]] = []
    registered = [(r.get("name") or Path(r["path"]).name, Path(r["path"]),
                   Path(r.get("planning") or Path(r["path"]) / "planning"))
                  for r in client.registry() if Path(r["path"]).is_dir()]
    if cwd is not None:
        top = _project_root(cwd)
        if top is not None:
            found.append(next((e for e in registered if _key(e[1]) == _key(top)),
                              (top.name, top, top / "planning")))
    for entry in registered:
        if _key(entry[1]) not in [_key(e[1]) for e in found]:
            found.append(entry)
    return found


def _git_toplevel(path: Path, why: list[str] | None = None) -> Path | None:
    """The repository `path` is in; what git said instead goes into `why`."""
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10, encoding="utf-8",
                             stdin=subprocess.DEVNULL, **hidden())
    except (OSError, subprocess.TimeoutExpired) as e:
        if why is not None:
            why.append(f"git did not run: {e}")
        return None
    if out.returncode != 0:
        if why is not None:
            why.append((out.stderr or out.stdout).strip() or f"git exited {out.returncode}")
        return None
    return Path(out.stdout.strip()).resolve()


def _project_root(path: Path, why: list[str] | None = None) -> Path | None:
    """The project `path` is in: its repository's main checkout, in whichever
    worktree the path is."""
    top = _git_toplevel(path, why)
    if top is None:
        return None
    place = locate(top)
    return place.main if place else top


def _item_id(path: Path) -> str | None:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")).get("id")
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None


def _find_in(planning: Path, item_id: str) -> bool:
    """Is the item in this folder alone? `_find_in_project` also looks in the project's worktree folder."""
    if not planning.is_dir():
        return False
    for folder in ("draft", "todo", "in-progress", "done", "notes", "reports"):
        for f in (planning / folder).glob("*.toml"):
            if item_id in f.read_text(encoding="utf-8", errors="replace") and _item_id(f) == item_id:
                return True
    return False


def _find_in_project(root: Path, planning: Path, item_id: str) -> bool:
    if _find_in(planning, item_id):
        return True
    try:
        homes = worktree_homes(planning.resolve(), root.resolve())
    except OSError:
        return False
    return any(_find_in(h.planning, item_id) for h in homes)


def resolve(spec: str, cwd: Path | None = None) -> Plan:
    """A plan from what the user typed: `p-xxxxxx`, `repo:p-xxxxxx`, or the path
    to the plan's TOML file."""
    spec = spec.strip()
    if not spec:
        raise PlanError("no plan given: pass its id (p-xxxxxx), repo:id, or the path to its file")

    as_path = Path(spec).expanduser()
    if not as_path.is_absolute() and cwd is not None:
        as_path = cwd / as_path
    if spec.endswith(".toml") and as_path.is_file():
        item_id = _item_id(as_path)
        # A central project's file lives in the central repository: its
        # project is the registry entry whose folder holds it, not that
        # repository's toplevel.
        here = _key(as_path)
        owner = next((e for e in known_repos(cwd) if here.startswith(_key(e[2]) + os.sep)), None)
        why: list[str] = []
        repo = owner[1] if owner else _project_root(as_path.parent, why)
        if not item_id:
            raise PlanError(f"{as_path} is not a planning item: it has no id")
        if repo is None:
            raise PlanError(f"{as_path} is not inside a git repository ({'; '.join(why) or 'git found none'})")
        return Plan(repo=repo, id=item_id)

    repo_name, _, item_id = spec.rpartition(":")
    repos = known_repos(cwd)
    if repo_name and Path(repo_name).expanduser().is_dir():
        root = Path(repo_name).expanduser().resolve()
        root = _project_root(root) or root
        repos = [next((e for e in repos if _key(e[1]) == _key(root)), (root.name, root, root / "planning"))]
    elif repo_name:
        named = [r for r in repos if r[0] == repo_name]
        if not named:
            raise PlanError(f"no registered repository named {repo_name!r}; "
                            f"known: {', '.join(sorted({r[0] for r in repos})) or 'none'} "
                            "(run `waterrise serve` in it once)")
        repos = named
    hits = [r for r in repos if _find_in_project(r[1], r[2], item_id)]
    if not hits:
        raise PlanError(f"no item {item_id} in "
                        f"{', '.join(sorted({r[0] for r in repos})) or 'any known repository'}")
    # The current repository wins, and otherwise the first-registered checkout
    # of a name (the working one, not a deploy tree cloned from it). Only
    # different repositories holding the same id is a real ambiguity.
    if len({h[0] for h in hits}) > 1:
        raise PlanError(f"{item_id} is in several repositories "
                        f"({', '.join(f'{h[0]} at {h[1]}' for h in hits)}); say which as repo:id")
    return Plan(repo=hits[0][1], id=item_id)


# --------------------------------------------------------------------------- #
# reading its state through waterrise
# --------------------------------------------------------------------------- #


def _waterrise(plan: Plan, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """The installed waterrise, for the plan's project: the one version that
    reads every project, whatever its butler pins."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("WATERRISE_PROG", "WATERRISE_PLANNING_DIR", "WATERRISE_PROJECT_NAME")}
    env["WATERRISE_PROJECT"] = str(plan.repo)
    try:
        return subprocess.run([*command(), "--no-color", *args], cwd=plan.repo, env=env,
                              capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, encoding="utf-8", **hidden())
    except subprocess.TimeoutExpired:
        raise PlanError(f"`waterrise {' '.join(args)}` took longer than {timeout:.0f}s") from None
    except OSError as e:
        raise PlanError(f"waterrise does not run: {e}") from None


def status(plan: Plan) -> dict:
    """`waterrise status <id> --json` for the one item."""
    out = _waterrise(plan, "status", plan.id, "--json")
    if out.returncode != 0:
        raise PlanError((out.stderr or out.stdout).strip() or f"planning status exited {out.returncode}")
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        raise PlanError(f"planning status did not print JSON: {out.stdout[:200]!r}") from None
    if isinstance(data, list):
        data = next((d for d in data if d.get("id") == plan.id), None)
    if not data:
        raise PlanError(f"planning status said nothing about {plan.id}")
    return data


_urls: dict[Path, str] = {}


def page_url(plan: Plan) -> str | None:
    """The item's page. `serve` starts the service if it is down,
    which is what the user needs to answer at all; its URL is cached per repo."""
    base = _urls.get(plan.repo)
    if base is None:
        out = _waterrise(plan, "serve")
        # The first URL is the repository's; later lines link items.
        for word in (out.stdout + "\n" + out.stderr).split():
            if word.startswith(("http://", "https://")):
                base = word
                break
        if base is None:
            return None
        _urls[plan.repo] = base
    return base.rstrip("/") + f"/i/{plan.id}"


# --------------------------------------------------------------------------- #
# what the state means for the agent
# --------------------------------------------------------------------------- #


@dataclass
class Assessment:
    verdict: str                           # "work", "waiting", "paused" or "done"
    agent: list[str] = field(default_factory=list)
    user: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = []
        if self.agent:
            out.append("For you, now:")
            out += [f"  - {a}" for a in self.agent]
        if self.user:
            out.append("Waiting on the user:")
            out += [f"  - {u}" for u in self.user]
        return out


COMMENT_WORK = ("comment", "report-comment")


def assess_comments(st: dict) -> Assessment:
    """Only the comments (the `work_comments` prompt, p-ztka5f s3-2): the
    threads where the user had the last word, on the item and, for a plan, on
    its reports. Steps, answers, moves, a pause and done/ do not count."""
    agent = [f"{x['what']} {x.get('local') or ''}: {x.get('text', '')}".replace(" :", ":")
             for x in st.get("for_agent", []) if x.get("what") in COMMENT_WORK]
    return Assessment("work" if agent else "waiting", agent,
                      [] if agent else ["no comment waits on you: the user comments in the page"])


def assess(st: dict) -> Assessment:
    """Whether the agent has something to do now, from one item's status.

    The agent has work when status lists anything `for_agent` (an answer to act
    on, a ticked user step, a disapproval, a comment, an open finding), when one
    of its steps is ready and either has no gate or an approved one, and when
    the item only needs moving between folders.
    """
    folder = st.get("folder", "")
    if folder == "done":
        return Assessment("done")
    p = st.get("paused")
    if isinstance(p, dict) and p.get("at"):
        # Paused in the page (p-pw7ft8, decision `pause`: after the current step).
        active = [s for s in st.get("open", []) if s.get("by") == "agent" and s.get("state") == "active"]
        agent = [f"step {s['id']}: {s.get('title', '')} is active: finish it, commit it and record it "
                 "done, then start nothing else" for s in active]
        return Assessment("paused", agent, [f"paused in the page since {p['at']}: press Continue there"])

    agent = [f"{x['what']} {x.get('local') or ''}: {x.get('text', '')}".replace(" :", ":")
             for x in st.get("for_agent", [])]
    user = [f"{x['what']} {x.get('local') or ''}: {x.get('text', '')}".replace(" :", ":")
            for x in st.get("for_user", [])]

    whats = {x["what"] for x in st.get("for_user", [])}
    open_steps = st.get("open", [])
    # A draft's steps start once the user has approved it and it has moved to
    # todo; until then the work in it is answers, comments and the move.
    for s in [] if folder == "draft" else open_steps:
        if s.get("by") != "agent" or not s.get("ready") or s.get("state") not in ("open", "active"):
            continue
        if s.get("gate") and s.get("approval") != "approved":
            continue
        gated = " (gated and approved: run `planning gate` first)" if s.get("gate") else ""
        agent.append(f"step {s['id']}: {s.get('title', '')}{gated}")

    steps = st.get("steps", {})
    total, done = steps.get("total", 0), steps.get("done", 0)
    if st.get("kind") == "plan":
        if folder == "draft" and total and not whats & {"decision", "plan-approval"}:
            agent.append("the plan is approved (or needs no approval): `planning move` it to todo")
        if total and done == total and not st.get("for_agent"):
            agent.append("every step is done: finish the log and `planning move` it to done")

    return Assessment("work" if agent else "waiting", agent, user)


def fingerprint(st: dict) -> tuple:
    """What the user has done so far, as far as it shows in status. A wait ends
    when this changes even if no new work came of it (an approval of a step
    that still waits on another, say), so the agent can look."""
    return (
        tuple(sorted((x["what"], x.get("local") or "", x.get("text", "")) for x in st.get("for_user", []))),
        tuple(sorted((s.get("id"), s.get("approval"), s.get("ticked")) for s in st.get("open", []))),
        st.get("folder"),
        bool(st.get("paused")),
    )


def worktree_lines(plan: Plan, at: dict | None, home: str | None = None) -> list[str]:
    """Where the plan's work belongs, and where its file is edited and committed.
    Nothing for a plan on the main checkout that can be worked on anywhere."""
    away = home is not None and _key(home) != _key(plan.repo)
    if not at:
        return [f"lives in {home}, on that worktree's branch only. Work there, and edit and commit the plan's "
                f"file and answers there: git -C {home} commit -- <files>."] if away else []
    if at.get("gone"):
        return [f"worktree: {at['name']} was assigned, at {at['path']}, and no longer exists. Say so in the "
                f"plan's log; `waterrise assign {plan.id} <worktree>` or `--none` changes it."]
    if away:
        return [f"worktree: {at['name']}. Work in {at['path']}. The plan lives there too: edit and commit its "
                f"file and answers there, with the code: git -C {home} commit -- <files>."]
    return [f"worktree: {at['name']}. Work in {at['path']}. The plan is read from the main checkout, because "
            f"that worktree has no copy of it: edit it there, and commit it with git -C {plan.repo} commit -- <files>."]


def _file_of(plan: Plan, st: dict) -> str:
    """The plan's file, from the repository if it lives on the main checkout."""
    rel = f"planning/{st.get('file', '')}"
    home = st.get("home")
    return str(Path(home) / rel) if home and _key(home) != _key(plan.repo) else rel


def describe(plan: Plan, st: dict, a: Assessment, url: str | None, head: str) -> str:
    steps = st.get("steps", {})
    lines = [head, "",
             f"{plan.label} — {st.get('title', '')}",
             f"repository: {plan.repo}   file: {_file_of(plan, st)}",
             f"folder: {st.get('folder')}   steps: {steps.get('done', 0)}/{steps.get('total', 0)} done"
             + (f"   next: {st['next']}" if st.get("next") else "")]
    if url:
        lines.append(f"page: {url}")
    lines += worktree_lines(plan, st.get("worktree"), st.get("home"))
    lines.append("")
    lines += a.lines() or ["Nothing open on either side."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# the two tools
# --------------------------------------------------------------------------- #


STATE_FOLDERS = ("draft", "todo", "in-progress", "done")


def _planning_folders(plan: Plan, st: dict) -> list[Path]:
    """Where the plan's file and its answers can be: the project's planning
    folder as registered, and its worktree's when it lives in one."""
    found = [next((e[2] for e in known_repos() if _key(e[1]) == _key(plan.repo)), plan.repo / "planning")]
    if st.get("home"):
        found.append(Path(st["home"]) / "planning")
    return list(dict.fromkeys(found))


def stamp(plan: Plan, st: dict) -> tuple:
    """The plan's files as the disk has them: changes when the user does
    anything in the page (answers/<id>.json is replaced on every write, a
    card dragged to another lane is a rename) and when the plan is edited."""
    out = []
    try:
        folders = _planning_folders(plan, st)
    except Exception:  # noqa: BLE001 - no registry: the slow poll still runs
        folders = [plan.repo / "planning"]
    for top in folders:
        for p in [top / "answers", top / "answers" / f"{plan.id}.json",
                  *(top / f for f in STATE_FOLDERS), top / str(st.get("file") or "")]:
            try:
                r = os.stat(p)
                out.append((str(p), r.st_mtime_ns, r.st_size))
            except OSError:
                out.append((str(p), None))
    return tuple(out)


def tool_status(spec: str, cwd: Path | None, only: str | None = None) -> str:
    plan = resolve(spec, cwd)
    st = status(plan)
    a = assess_comments(st) if only == "comments" else assess(st)
    head = {"work": "WORK: there is something for you to do now.",
            "waiting": "WAITING: everything left waits on the user; call wait_for_plan.",
            "paused": "PAUSED: the user paused this plan in its page. Finish the step you are on, if any, "
                      "then start nothing new and call wait_for_plan until it is continued.",
            "done": "DONE: the plan is in done/."}[a.verdict]
    _beat(plan, a.verdict, "working", st)
    return describe(plan, st, a, page_url(plan), head)


def shown_keys(st: dict) -> list[str]:
    """What the status says is for the agent, one string each: what the hook
    compares to tell the agent only what is new (waterrise/hook.py)."""
    return [f"{x.get('what')}|{x.get('local') or ''}|{x.get('text', '')}" for x in st.get("for_agent", [])]


def _beat(plan: Plan, verdict: str, state: str, st: dict | None = None) -> None:
    """Tell the pages an agent is on this plan (waterrise/working.py), and
    the hook what the agent has been shown of it."""
    if verdict == "done":
        working.clear(plan.repo, plan.id)
    else:
        working.touch(plan.repo, plan.id, state, shown_keys(st) if st is not None else None)


def tool_wait(spec: str, cwd: Path | None, minutes: float | None,
              cancelled=lambda: False, progress=lambda done, total: None,
              poll: float | None = None, clock=time.monotonic, sleep=time.sleep,
              only: str | None = None) -> str:
    plan = resolve(spec, cwd)
    minutes = DEFAULT_WAIT_MINUTES if minutes is None else max(0.0, min(float(minutes), MAX_WAIT_MINUTES))
    poll = POLL_SECONDS if poll is None else poll
    if only == "comments":
        return _wait_comments(plan, minutes, poll, cancelled, progress, clock, sleep)
    st = status(plan)
    a = assess(st)
    _beat(plan, a.verdict, "waiting" if a.verdict in ("waiting", "paused") else "working", st)
    if a.verdict not in ("waiting", "paused"):
        head = ("NOT WAITING: there is already something for you to do; do it, then wait."
                if a.verdict == "work" else "DONE: the plan is in done/; there is nothing to wait for.")
        return describe(plan, st, a, page_url(plan), head)

    url = page_url(plan)
    before = fingerprint(st)
    start = clock()
    deadline = start + minutes * 60
    failures = 0
    quick = min(QUICK_SECONDS, poll) if poll > 0 else 0.0
    seen, asked = stamp(plan, st), clock()
    while clock() < deadline:
        if cancelled():
            return "CANCELLED: the wait was cancelled by the client."
        sleep(min(quick or poll, max(0.0, deadline - clock())))
        now = stamp(plan, st)
        if now == seen and clock() - asked < poll and clock() < deadline:
            continue
        seen, asked = now, clock()
        progress(clock() - start, minutes * 60)
        try:
            st = status(plan)
            failures = 0
        except PlanError as e:
            # A status that fails once is usually a file mid-save; three in a
            # row is something the agent has to look at.
            failures += 1
            if failures >= 3:
                return f"ERROR: planning status keeps failing for {plan.label}:\n{e}"
            continue
        a = assess(st)
        _beat(plan, a.verdict, "working" if a.verdict == "work" else "waiting", st)
        if a.verdict == "done":
            return describe(plan, st, a, url, "DONE: the plan moved to done/.")
        if a.verdict == "work":
            head = ("CONTINUED: the user continued the plan in its page; carry on." if before[-1]
                    else "USER ACTED: there is something for you to do now.")
            return describe(plan, st, a, url, head)
        if a.verdict == "paused" and not before[-1]:
            return describe(plan, st, a, url, "PAUSED: the user paused this plan in its page. "
                            "Start nothing new; call wait_for_plan until it is continued.")
        if fingerprint(st) != before:
            return describe(plan, st, a, url,
                            "CHANGED: the user did something in the page, but nothing is ready for you yet. "
                            "Look, then wait again.")
    return describe(plan, st, a, url,
                    f"NOTHING YET after {minutes:g} min: still waiting on the user. Call wait_for_plan again.")


def _wait_comments(plan: Plan, minutes: float, poll: float, cancelled, progress, clock, sleep) -> str:
    """wait_for_plan with only = "comments": returns on a comment waiting on the
    agent, and on nothing else (answers, ticks, approvals, a pause)."""
    st = status(plan)
    a = assess_comments(st)
    _beat(plan, "work", "working" if a.verdict == "work" else "waiting", st)
    url = page_url(plan)
    if a.verdict == "work":
        return describe(plan, st, a, url, "NOT WAITING: a comment waits on you; answer it, then wait.")
    start = clock()
    deadline = start + minutes * 60
    quick = min(QUICK_SECONDS, poll) if poll > 0 else 0.0
    seen, asked = stamp(plan, st), clock()
    failures = 0
    while clock() < deadline:
        if cancelled():
            return "CANCELLED: the wait was cancelled by the client."
        sleep(min(quick or poll, max(0.0, deadline - clock())))
        now = stamp(plan, st)
        if now == seen and clock() - asked < poll and clock() < deadline:
            continue
        seen, asked = now, clock()
        progress(clock() - start, minutes * 60)
        try:
            st = status(plan)
            failures = 0
        except PlanError as e:
            failures += 1
            if failures >= 3:
                return f"ERROR: planning status keeps failing for {plan.label}:\n{e}"
            continue
        a = assess_comments(st)
        _beat(plan, "work", "working" if a.verdict == "work" else "waiting", st)
        if a.verdict == "work":
            return describe(plan, st, a, url, "NEW COMMENT: the user commented in the page; answer it.")
    return describe(plan, st, a, url,
                    f"NOTHING YET after {minutes:g} min: no new comment. Call wait_for_plan again.")
