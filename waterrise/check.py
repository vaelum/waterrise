"""`planning check`: everything that can be wrong with a planning folder.

Six groups of rules, in the order the plan (and the guide) lists them:

1. layout        — planning.toml, and nothing in the folder that does not belong
2. each file     — TOML, the kind's keys and types, dates
3. ids           — well formed, unique, unchanged since HEAD
4. references    — every reference resolves, and `needs` has no cycle
5. folder rules  — an item's content fits the folder it is in
6. answers       — the user's answers and approvals agree with the files

It reads files only: no service, so CI can run it.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import layout
from .context import prog, short
from .folder import Folder, Item
from .state import (DONE_STEP, decision_local, decision_state, plan_approval, satisfied,
                    step_approval, summarize)
from .types import (APPS_FOLDER, ASSIGNMENTS_FILE, FORMAT, ID_RE, KIND_OF_LETTER, LOCAL_RE, NOTES_FOLDER, PROTOCOLS_FOLDER, REPORTS_FOLDER,
                    STATE_FOLDERS, TITLE_MAX, Problem)
from .proc import hidden

# kind -> folders it may be in
ALLOWED = {
    "plan": ("draft", "todo", "in-progress", "done"),
    "decision": ("draft", "done"),
    "review": ("draft", "in-progress", "done"),
    "note": (NOTES_FOLDER,),
    "report": (REPORTS_FOLDER,),
    "app": (APPS_FOLDER,),
}

# A report's document is opened in a sandboxed frame whose CSP allows nothing
# remote; a resource from elsewhere would be broken there, and a leak of what
# was read where it was fetched. A plain link (<a href>) cites, and loads nothing.
REPORT_MAX = 16 * 1024 * 1024
REMOTE_RESOURCE = re.compile(
    r"""(?ix)
      <(?:script|img|iframe|frame|embed|object|source|video|audio|track|input)\b[^>]*\s
        (?:src|data|poster|srcset)\s*=\s*["']?\s*(?:https?:)?//
    | <link\b[^>]*\shref\s*=\s*["']?\s*(?:https?:)?//
    | url\(\s*["']?\s*(?:https?:)?//
    | @import\s+(?:url\()?\s*["']?\s*(?:https?:)?//
    | <form\b[^>]*\saction\s*=\s*["']?\s*(?:https?:)?//
    """)
CREDENTIAL = re.compile(
    r"""(?x)
      gh[pousr]_[A-Za-z0-9]{30,} | github_pat_[A-Za-z0-9_]{30,} | glpat-[A-Za-z0-9_-]{20,}
    | \bsk-[A-Za-z0-9_-]{20,} | \bAKIA[0-9A-Z]{16}\b | xox[abprs]-[A-Za-z0-9-]{10,}
    | -----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----
    | (?i:\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\b)
      \s*[:=]\s*["'][^"'\s]{8,}["']
    """)


@dataclass
class Finding:
    file: str
    level: str
    message: str
    line: int | None = None

    def as_json(self) -> dict:
        return {"file": self.file, "level": self.level, "message": self.message, "line": self.line}


@dataclass
class Report:
    folder: Folder
    findings: list[Finding] = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    waiting_user: int = 0
    waiting_agent: int = 0

    def add(self, file: str, level: str, message: str, line: int | None = None) -> None:
        self.findings.append(Finding(file, level, message, line))

    def of(self, level: str) -> list[Finding]:
        return [f for f in self.findings if f.level == level]

    @property
    def errors(self) -> int:
        return len(self.of("error"))

    @property
    def warnings(self) -> int:
        return len(self.of("warn"))

    def closing(self) -> str:
        # Reports only once there are some, so a folder without them reads as it always did.
        folders = (*STATE_FOLDERS, NOTES_FOLDER) + tuple(k for k in (REPORTS_FOLDER, APPS_FOLDER) if self.counts.get(k))
        parts = " · ".join(f"{k} {self.counts.get(k, 0)}" for k in folders)
        user = self.folder.user
        tail = []
        if self.waiting_user:
            tail.append(f"{self.waiting_user} wait on {user}")
        if self.waiting_agent:
            tail.append(f"{self.waiting_agent} wait on the agent")
        return parts + (" — " + ", ".join(tail) if tail else "")

    def as_json(self) -> dict:
        return {"errors": self.errors, "warnings": self.warnings,
                "findings": [f.as_json() for f in self.findings], "counts": self.counts,
                "waiting": {"user": self.waiting_user, "agent": self.waiting_agent},
                "summary": self.closing()}


def _add(report: Report, item: Item, p: Problem) -> None:
    report.add(item.rel, p.level, str(p), item.line_of(p))


# --------------------------------------------------------------------------- #
# references
# --------------------------------------------------------------------------- #

def _resolve(ref: str, item: Item, ids: dict[str, Item]) -> bool:
    if "/" in ref:
        head, local = ref.split("/", 1)
        other = ids.get(head)
        return other is not None and local in other.locals()
    if ID_RE.match(ref):
        return ref in ids
    return ref in item.locals()


def _refs(item: Item) -> list[tuple[str, str, str]]:
    """(field, ref, local) for every reference in the item."""
    out = []
    for key in ("context", "related", "needs"):
        value = item.data.get(key)
        # A standalone decision's `context` is its prose, not a list of references.
        for r in value if isinstance(value, list) else []:
            if isinstance(r, str):
                out.append((key, r, ""))
    for s in item.steps():
        for r in s.get("needs", []) or []:
            if isinstance(r, str):
                out.append(("needs", r, s.get("id", "")))
    for entry in item.data.get("log", []) or []:
        if isinstance(entry, dict) and isinstance(entry.get("step"), str):
            out.append(("log.step", entry["step"], ""))
    for f in item.findings():
        if isinstance(f.get("to"), str):
            out.append(("to", f["to"], f.get("id", "")))
    return out


def _cycle(graph: dict[str, list[str]]) -> list[str] | None:
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        color[n] = GREY
        stack.append(n)
        for m in graph.get(n, []):
            if m not in color:
                continue
            if color[m] == GREY:
                return stack[stack.index(m):] + [m]
            if color[m] == WHITE:
                found = visit(m)
                if found:
                    return found
        stack.pop()
        color[n] = BLACK
        return None

    for n in list(graph):
        if color[n] == WHITE:
            found = visit(n)
            if found:
                return found
    return None


def _step_graph(item: Item) -> dict[str, list[str]]:
    phases = {p.get("id"): [s.get("id") for s in p.get("step", [])] for p in item.phases()}
    graph: dict[str, list[str]] = {}
    for s in item.steps():
        deps = []
        for r in s.get("needs", []) or []:
            if not isinstance(r, str) or "/" in r or ID_RE.match(r):
                continue
            deps.extend(phases.get(r, [r]))
        graph[s.get("id")] = deps
    return graph


# --------------------------------------------------------------------------- #
# HEAD
# --------------------------------------------------------------------------- #

_ID_LINE = re.compile(r'^id\s*=\s*"([^"]*)"', re.M)


def _ids_at_head(folder: Folder) -> dict[str, str] | None:
    """relative path (inside the planning folder) -> id, as committed at HEAD.
    Two git processes however many items there are: `ls-tree` for the names and
    one `cat-file --batch` for their contents (p-pw7ft8 s3-1)."""
    try:
        rel = folder.root.relative_to(folder.repo).as_posix()
    except ValueError:
        return None
    try:
        names = subprocess.run(["git", "-C", str(folder.repo), "ls-tree", "-r", "-z", "--name-only", "HEAD",
                                "--", rel], capture_output=True, timeout=10,
                               stdin=subprocess.DEVNULL, **hidden())
    except (OSError, subprocess.TimeoutExpired):
        return None
    if names.returncode != 0:
        return None
    wanted = [n for n in names.stdout.decode("utf-8", "surrogateescape").split("\0")
              if n.endswith(".toml") and n != "planning.toml" and not n.endswith("/planning.toml") and "\n" not in n]
    if not wanted:
        return {}
    query = "".join(f"HEAD:{n}\n" for n in wanted).encode("utf-8", "surrogateescape")
    try:
        shown = subprocess.run(["git", "-C", str(folder.repo), "cat-file", "--batch"], input=query,
                               capture_output=True, timeout=30, **hidden())
    except (OSError, subprocess.TimeoutExpired):
        return None
    if shown.returncode != 0:
        return None
    out, data, pos = {}, shown.stdout, 0
    for name in wanted:
        end = data.find(b"\n", pos)
        if end < 0:
            break
        header = data[pos:end].split()
        pos = end + 1
        if len(header) != 3 or header[1] != b"blob":
            continue                    # "<name> missing", or not a file
        size = int(header[2])
        body = data[pos:pos + size].decode("utf-8", "replace")
        pos += size + 1                 # the content, and the newline after it
        m = _ID_LINE.search(body)
        if m:
            out[name[len(rel) + 1:] if rel != "." else name] = m.group(1)
    return out


# --------------------------------------------------------------------------- #
# the rules
# --------------------------------------------------------------------------- #

def folder_rules(item: Item, folder_name: str, ans: dict, *, plan_approval_required: bool) -> list[str]:
    """Why `item` may not be in `folder_name` (empty: it may). Also what
    `planning move` asks before it moves anything."""
    why: list[str] = []
    kind = item.kind
    if kind in ALLOWED and folder_name not in ALLOWED[kind]:
        why.append(f"{'an' if kind == 'app' else 'a'} {kind} belongs in {', '.join(ALLOWED[kind])}, not {folder_name}/")
        return why
    open_decisions = [decision_local(item, d) for d in item.decisions() if not d.get("resolved")]
    if kind == "plan":
        if folder_name == "todo":
            # The user's approval of the plan is the agreement todo/ stands for;
            # its decisions may stay open until a step waits on them
            # (in-progress/ checks that). Without approvals, resolved decisions
            # are the only agreement there is.
            if plan_approval_required:
                if plan_approval(item, ans).status not in ("approved", "stale"):
                    why.append("the plan has not been approved (planning.toml: plan_approval = true)")
            elif open_decisions:
                why.append(f"it has open decisions: {', '.join(open_decisions)}")
        elif folder_name == "in-progress":
            waiting = set()
            for s in item.steps():
                waiting.update(r for r in s.get("needs", []) or [] if isinstance(r, str))
            loose = [d for d in open_decisions if d not in waiting]
            if loose:
                why.append(f"open decisions that no step waits on: {', '.join(loose)}")
        elif folder_name == "done":
            unfinished = [s.get("id") for s in item.steps() if s.get("state", "open") not in DONE_STEP]
            if unfinished:
                why.append(f"steps not done or dropped: {', '.join(map(str, unfinished))}")
            if open_decisions:
                why.append(f"decisions not resolved: {', '.join(open_decisions)}")
    elif kind == "decision":
        if folder_name == "draft" and item.data.get("resolved"):
            why.append("it is resolved; a resolved decision is in done/")
        if folder_name == "done" and not item.data.get("resolved"):
            why.append("it is not resolved")
    elif kind == "review":
        if folder_name == "done":
            left = [f.get("id") for f in item.findings() if f.get("state", "open") == "open"]
            if left:
                why.append(f"findings still open: {', '.join(map(str, left))}")
    return why


LINKED_SUFFIXES = (".html", ".htm")


def _planning_of(item: Item) -> Path:
    """The planning folder an item was read from: its path less its `rel`."""
    return item.path.parents[len(Path(item.rel).parts) - 1]


def _is_central(planning: Path) -> bool:
    from . import central
    try:
        return planning.resolve().is_relative_to(central.root().resolve())
    except (OSError, RuntimeError):
        return False


def _main_checkout(planning: Path, repo: Path | None) -> Path | None:
    """What a linked report's relative `source` is read against: the main
    checkout. A repository's planning folder is read with it as its repo; a
    central project's checkout is only in the registry."""
    if _is_central(planning):
        from .client import registry
        here = planning.resolve()
        for e in registry():
            try:
                if e.get("planning") and Path(e["planning"]).resolve() == here:
                    return Path(e["path"]).resolve()
            except (OSError, RuntimeError, TypeError):
                continue
        return None
    if repo is not None:
        return repo.resolve()
    from .context import locate
    place = locate(planning)
    return place.main if place else planning.resolve().parent


def linked_source(item: Item, folder: Folder | None = None) -> tuple[Path | None, str | None]:
    """A linked report's document (`source`): (the file, resolved, None), or
    (None, why it is refused); (None, None) for a stored report. Whether the
    file exists is the caller's: this says only whether it may be read.

    `source` is relative to the main checkout and may not leave it, by `..` or
    through a symlink; absolute only in a central project, whose files are not
    in its (central) repository. It is an .html or .htm file either way."""
    src = item.data.get("source")
    if src is None:
        return None, None
    if not isinstance(src, str) or not src.strip():
        return None, "source is empty; it names an HTML file in the main checkout"
    planning = folder.root if folder is not None else _planning_of(item)
    given = Path(src)
    if given.is_absolute():
        if not _is_central(planning):
            return None, (f"source = {src!r} is absolute; a report's source is relative to the main checkout "
                          "(only a central project's may be absolute)")
        base, target = None, given
    else:
        base = _main_checkout(planning, folder.repo if folder is not None else None)
        if base is None:
            return None, (f"source = {src!r} is relative, but this central project's checkout is not known "
                          "(not registered); name it with an absolute path")
        target = base / given
        if not Path(os.path.normpath(target)).is_relative_to(base):
            return None, f"source = {src!r} goes up out of the main checkout"
    if target.suffix.lower() not in LINKED_SUFFIXES:
        return None, f"source = {src!r} is not an .html file"
    try:
        real = target.resolve()
    except (OSError, RuntimeError):
        return None, f"source = {src!r} cannot be resolved (a symlink loop?)"
    if base is not None and not real.is_relative_to(base):
        return None, f"source = {src!r} is a symlink that leads out of the main checkout"
    if real.suffix.lower() not in LINKED_SUFFIXES:
        return None, f"source = {src!r} is a symlink to a file that is not .html"
    return real, None


def report_document(item: Item, folder: Folder | None = None) -> Path:
    """Where a report's HTML is: `file` beside its sidecar (stored), or its
    `source` (linked). For a linked one whose source is refused this is a path
    nothing may serve: ask `linked_source` before reading one. Pass the folder
    when there is one; without it the main checkout is found from the item's
    path (with git)."""
    if "source" in item.data:
        path, _ = linked_source(item, folder)
        if path is not None:
            return path
        src = item.data.get("source")
        return Path(src) if isinstance(src, str) and src else item.path.with_suffix(".source-refused")
    name = item.data.get("file")
    return item.path.parent / (name if isinstance(name, str) and name else item.path.stem + ".html")


def _check_report(report: Report, folder: Folder, item: Item, ids: dict[str, Item]) -> None:
    rel, data = item.rel, item.data
    about = data.get("about")
    if isinstance(about, str) and about:
        target = ids.get(about.split("/")[0])
        if target is None:
            report.add(rel, "error", f"about = {about!r}, but no item has that id",
                       item.line_of(Problem("error", "", "about")))
        elif target.kind != "plan":
            report.add(rel, "error", f"about = {about!r} is a {target.kind}; a report is about a plan or the project",
                       item.line_of(Problem("error", "", "about")))
        elif "/" in about and about.split("/", 1)[1] not in target.locals():
            # Its plan's page lists it, but at no step.
            report.add(rel, "warn", f"about = {about!r}, but {target.id} has no {about.split('/', 1)[1]!r}",
                       item.line_of(Problem("warn", "", "about")))
    if "source" in data:
        # Linked: the file is the project's, not the planning folder's; what a
        # stored report may not hold is said of it as a warning (strictness,
        # p-ztka5f), so `check --strict` still fails on it.
        src = data.get("source")
        if "file" in data:
            report.add(rel, "error", "source and file are exclusive: a report is stored (file) or linked (source)",
                       item.line_of(Problem("error", "", "source")))
            return
        doc, why = linked_source(item, folder)
        if doc is None:
            report.add(rel, "error", why or "source is refused", item.line_of(Problem("error", "", "source")))
            return
        if not doc.is_file():
            report.add(rel, "error", f"its source {src} does not exist", item.line_of(Problem("error", "", "source")))
            return
        level, at, said = "warn", rel, f"its source {src} "
    else:
        doc = report_document(item)
        if not doc.resolve().is_relative_to(item.path.parent.resolve()):
            report.add(rel, "error", f"file = {data.get('file')!r} is outside {REPORTS_FOLDER}/")
            return
        # A report that lives in a worktree has its document in that worktree's
        # planning folder, not the main one: name it from its own home.
        shown = doc.relative_to(item.home.planning if item.home else folder.root).as_posix()
        if not doc.is_file():
            report.add(rel, "error", f"its document {shown} does not exist")
            return
        level, at, said = "error", shown, ""
    size = doc.stat().st_size
    if size > REPORT_MAX:
        report.add(rel, "error", f"{said or shown + ' '}is {size // (1024 * 1024)} MB; a report is at most 16 MB")
        return
    text = doc.read_text(encoding="utf-8", errors="replace")

    def add(message: str, line: int | None = None) -> None:
        if said:        # the line is the source's, not the sidecar's
            report.add(at, level, said + message + (f" (line {line})" if line else ""))
        else:
            report.add(at, level, message, line)

    head = text[:2048].lstrip().lower()
    if not (head.startswith("<!doctype html") or head.startswith("<html") or "<html" in head):
        add("is not an HTML document (no <!doctype html> or <html> at the start)")
    for m in REMOTE_RESOURCE.finditer(text):
        add(f"loads something from another origin ({m.group(0).strip()[:60]}…); "
            "a report carries everything inline", text.count("\n", 0, m.start()) + 1)
    for m in CREDENTIAL.finditer(text):
        add("has something that looks like a credential; name the variable or the file instead",
            text.count("\n", 0, m.start()) + 1)


# A protocol's scan, kept by its path, size and mtime: protocols only grow, and a
# page asks for its check on every load, so the service reads each once rather
# than on every request (p-pw7ft8 s3-3). Within one command it changes nothing.
_SCANS: dict[Path, tuple[tuple, bool, tuple[int, ...]]] = {}


LOOPBACK = ("localhost", "127.0.0.1", "::1")


def app_source_root(item: Item, folder: Folder | None = None) -> tuple[Path | None, str | None]:
    """An app's `source_root`, resolved against the main checkout: (the
    folder, None), or (None, why it is refused). Like a linked report's
    `source`, it may not leave the checkout."""
    raw = item.data.get("source_root", ".")
    if not isinstance(raw, str) or not raw.strip():
        return None, "source_root is empty; it names a folder in the main checkout (. for the checkout)"
    if Path(raw).is_absolute() or raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        return None, f"source_root = {raw!r} is absolute; it is relative to the main checkout"
    planning = folder.root if folder is not None else _planning_of(item)
    base = _main_checkout(planning, folder.repo if folder is not None else None)
    if base is None:
        return None, f"source_root = {raw!r}: this central project's checkout is not known (not registered)"
    target = Path(os.path.normpath(base / raw))
    if not target.is_relative_to(base):
        return None, f"source_root = {raw!r} goes up out of the main checkout"
    return target, None


def _check_app(report: Report, folder: Folder, item: Item) -> None:
    rel, data = item.rel, item.data
    urls = data.get("urls")
    if isinstance(urls, list):
        line = item.line_of(Problem("error", "", "urls"))
        if not urls:
            report.add(rel, "error", "urls is empty; it names where the app runs (http://localhost:1420)", line)
        for u in urls:
            if not isinstance(u, str):
                continue
            parts = urlsplit(u)
            try:
                parts.port
            except ValueError:
                report.add(rel, "error", f"url {u!r} has a port that is not a number", line)
                continue
            if parts.scheme not in ("http", "https") or not parts.hostname:
                report.add(rel, "error", f"url {u!r} is not an http(s) address with a host", line)
            elif parts.hostname not in LOOPBACK and not parts.hostname.startswith("127."):
                report.add(rel, "warn", f"url {u!r} is not on this machine; comments come only from a dev "
                                        "server on localhost", line)
    where, why = app_source_root(item, folder)
    if why:
        report.add(rel, "error", why, item.line_of(Problem("error", "", "source_root")))
    elif where is not None and not where.is_dir():
        report.add(rel, "warn", f"source_root = {data.get('source_root', '.')!r} is not a folder in the main checkout",
                   item.line_of(Problem("warn", "", "source_root")))
    _check_app_run(report, item)
    _check_app_plugin(report, folder, item)


RESTART_LIMITS = {"restart_countdown": (3, 120), "restart_snooze": (10, 3600), "max_agents": (1, 16)}


def _check_app_run(report: Report, item: Item) -> None:
    """run, build, ready and the restart timings (p-waaxaw s6-1)."""
    d = item.data
    for key in ("run", "ready", "check"):
        v = d.get(key)
        if isinstance(v, str) and not v.strip():
            report.add(item.rel, "error", f"{key} is empty; leave it out instead",
                       item.line_of(Problem("error", "", key)))
    build = d.get("build")
    if isinstance(build, list) and (not build or any(not x.strip() for x in build if isinstance(x, str))):
        report.add(item.rel, "error", "build has an empty command", item.line_of(Problem("error", "", "build")))
    if build and not d.get("run"):
        report.add(item.rel, "warn", "build is set but run is not: a build only happens before a restart",
                   item.line_of(Problem("warn", "", "build")))
    ready = d.get("ready")
    if isinstance(ready, str) and ready.strip():
        parts = urlsplit(ready)
        try:
            parts.port
            ok = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            ok = False
        if not ok:
            report.add(item.rel, "error", f"ready = {ready!r} is not an http(s) address with a host",
                       item.line_of(Problem("error", "", "ready")))
    for key, (lo, hi) in RESTART_LIMITS.items():
        v = d.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and not lo <= v <= hi:
            report.add(item.rel, "error", f"{key} = {v}: give between {lo} and {hi}"
                                          + ("" if key == "max_agents" else " seconds"),
                       item.line_of(Problem("error", "", key)))


def _check_app_plugin(report: Report, folder: Folder, item: Item) -> None:
    """The vendored dev-server plugin: there, and not behind this waterrise."""
    from . import __version__
    from . import apps as apps_mod
    raw = item.data.get("plugin")
    if not isinstance(raw, str) or not raw.strip():
        return
    line = item.line_of(Problem("warn", "", "plugin"))
    base = _main_checkout(folder.root, folder.repo)
    target = Path(os.path.normpath(base / raw)) if base is not None and not Path(raw).is_absolute() else None
    if target is None or not target.is_relative_to(base):
        report.add(item.rel, "error", f"plugin = {raw!r} is not a file in the main checkout", line)
        return
    head = apps_mod.plugin_header(target)
    again = f"{prog()} app init --vite {item.id}"
    if not target.is_file():
        report.add(item.rel, "warn", f"plugin = {raw!r} is not there; {again} writes it", line)
    elif head is None:
        report.add(item.rel, "warn", f"plugin = {raw!r} has no waterrise header, so its version is not known", line)
    elif apps_mod.version_key(head[1]) < apps_mod.version_key(__version__):
        report.add(item.rel, "warn", f"plugin = {raw!r} is waterrise {head[1]}'s; {again} updates it to "
                                     f"{__version__}'s", line)


def _protocol_scan(path: Path) -> tuple[bool, tuple[int, ...]]:
    """(has a note, the lines of what looks like a credential)."""
    try:
        st = path.stat()
    except OSError:
        return False, ()
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _SCANS.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1], hit[2]
    text = path.read_text(encoding="utf-8", errors="replace")
    found = (" note\n" in text, tuple(text.count("\n", 0, m.start()) + 1 for m in CREDENTIAL.finditer(text)))
    if len(_SCANS) > 20000:
        _SCANS.clear()
    _SCANS[path] = (stamp, *found)
    return found


def _check_protocols(report: Report, folder: Folder, item: Item) -> None:
    """A warning for a done agent step with no protocol, or none with a note
    in it (enforce, amos 2026-10-24), and any credential in one. Protocols are
    never committed, so only a plan worked here has them: one without a
    protocols folder of its own (a clone, CI, an older plan) is left alone."""
    base = folder.root / PROTOCOLS_FOLDER / item.id
    if not base.is_dir():
        return
    for s in item.steps():
        if s.get("by") != "agent" or s.get("state") != "done":
            continue
        sid = str(s.get("id"))
        path = base / f"{sid}.md"
        line = item.line_of(Problem("warn", "", local=sid))
        if not path.is_file():
            report.add(item.rel, "warn", f"step {sid} is done, but has no protocol "
                                         f"({short()} note / {short()} run {item.id} {sid})", line)
        elif not _protocol_scan(path)[0]:
            report.add(item.rel, "warn", f"step {sid} is done, but its protocol has no note: what was done, and why",
                       line)
    for path in sorted(base.glob("*.md")):
        for n in _protocol_scan(path)[1]:
            report.add(path.relative_to(folder.root).as_posix(), "error",
                       "has something that looks like a credential; remove it from the protocol", n)


def _check_item_content(report: Report, item: Item, ids: dict[str, Item], ans: dict, today) -> None:
    rel = item.rel
    data = item.data

    for key in ("created", "updated"):
        v = data.get(key)
        if isinstance(v, _dt.date) and v > today:
            report.add(rel, "error", f"{key} = {v} is later than today ({today})",
                       item.line_of(Problem("error", "", key)))
    if isinstance(data.get("created"), _dt.date) and isinstance(data.get("updated"), _dt.date) \
            and data["updated"] < data["created"]:
        report.add(rel, "warn", "updated is earlier than created")

    title = data.get("title")
    if item.kind == "plan" and isinstance(title, str) and len(title) > TITLE_MAX:
        report.add(rel, "warn", f"the title is {len(title)} characters; a plan's title is at most {TITLE_MAX}",
                   item.line_of(Problem("warn", "", "title")))

    # ---- ids ----
    iid = item.id
    m = ID_RE.match(iid) if iid else None
    if iid and not m:
        report.add(rel, "error", f"id {iid!r} is not <letter>-<six base32 characters> "
                                 f"(use `{short()} new` to make one)", 1)
    elif m and item.kind and KIND_OF_LETTER[m.group(1)] != item.kind:
        report.add(rel, "error", f"id {iid!r} is a {KIND_OF_LETTER[m.group(1)]}'s id, but kind = {item.kind!r}")

    seen: dict[str, str] = {}
    groups = [("decision", item.decisions() if item.kind != "decision" else []),
              ("phase", item.phases()), ("step", item.steps()), ("finding", item.findings()),
              ("section", [s for s in item.sections() if "id" in s])]
    for what, group in groups:
        for x in group:
            lid = x.get("id")
            if not isinstance(lid, str):
                continue
            if not LOCAL_RE.match(lid):
                report.add(rel, "error", f"{what} id {lid!r} must be lowercase letters, digits and dashes",
                           item.line_of(Problem("error", "", local=lid)))
            if lid in seen:
                report.add(rel, "error", f"local id {lid!r} is used by a {seen[lid]} and a {what}",
                           item.line_of(Problem("error", "", local=lid)))
            seen[lid] = what

    # ---- references ----
    for key, ref, local in _refs(item):
        if not _resolve(ref, item, ids):
            report.add(rel, "error", f"{key} names {ref!r}, which does not exist",
                       item.line_of(Problem("error", "", key, local)))

    cyc = _cycle(_step_graph(item))
    if cyc:
        report.add(rel, "error", "steps wait on each other in a circle: " + " → ".join(cyc))

    # ---- decisions ----
    for dec in item.decisions():
        local = decision_local(item, dec)
        line = item.line_of(Problem("error", "", local=local)) if item.kind != "decision" else None
        opts = [o for o in dec.get("option", []) if isinstance(o, dict)]
        oids = [o.get("id") for o in opts]
        # The limit keeps an open question answerable. A resolved one is only
        # read, and may keep every option it was answered with (an old form's).
        if len(opts) < 2 or (len(opts) > 4 and not dec.get("resolved")):
            report.add(rel, "error", f"decision {local}: has {len(opts)} options; give two to four", line)
        if len(set(oids)) != len(oids):
            report.add(rel, "error", f"decision {local}: two options share an id", line)
        rec = dec.get("recommend")
        recs = rec if isinstance(rec, list) else ([rec] if rec else [])
        for r in recs:
            if r not in oids:
                report.add(rel, "error", f"decision {local}: recommends {r!r}, which is not an option", line)
        if isinstance(rec, list) and not dec.get("multiple"):
            report.add(rel, "error", f"decision {local}: recommends several options but multiple is false", line)
        if recs and not dec.get("because"):
            report.add(rel, "error", f"decision {local}: recommend needs a because", line)
        res = dec.get("resolved") or []
        for r in res:
            if r != "own" and r not in oids:
                report.add(rel, "error", f"decision {local}: resolved names {r!r}, which is not an option "
                                         "(or \"own\")", line)
        if res and not dec.get("outcome"):
            report.add(rel, "error", f"decision {local}: resolved needs an outcome", line)
        if not res and (dec.get("outcome") or dec.get("resolved_on")):
            report.add(rel, "warn", f"decision {local}: has an outcome but no resolved", line)
        if len([r for r in res if r != "own"]) > 1 and not dec.get("multiple"):
            report.add(rel, "error", f"decision {local}: resolved to several options but multiple is false",
                       line)

    # ---- phases and steps ----
    for ph in item.phases():
        if not ph.get("step"):
            report.add(rel, "warn", f"phase {ph.get('id')} has no steps",
                       item.line_of(Problem("warn", "", local=str(ph.get("id")))))
    for s in item.steps():
        sid = str(s.get("id"))
        line = item.line_of(Problem("error", "", local=sid))
        state = s.get("state", "open")
        if state in ("blocked", "dropped") and not s.get("reason"):
            report.add(rel, "error", f"step {sid} is {state} but says no reason", line)
        if "run" in s and s.get("by") != "user":
            report.add(rel, "error", f"step {sid} has `run`, which only a user step has: "
                                     "an agent runs its commands with `waterrise run`", line)
        elif "run" in s and not str(s.get("run") or "").strip():
            report.add(rel, "error", f"step {sid} has an empty `run`", line)
        if state in ("active", "done"):
            unmet = [r for r in s.get("needs", []) or [] if isinstance(r, str)
                     and _resolve(r, item, ids) and not satisfied(r, item, ids)]
            if unmet:
                report.add(rel, "error", f"step {sid} is {state}, but what it needs is not: "
                                         f"{', '.join(unmet)}", line)

    for f in item.findings():
        fid = str(f.get("id"))
        line = item.line_of(Problem("error", "", local=fid))
        if f.get("state") == "moved" and not f.get("to"):
            report.add(rel, "error", f"finding {fid} is moved but says not where (to)", line)
        if f.get("state") == "rejected" and not f.get("reason"):
            report.add(rel, "warn", f"finding {fid} is rejected but says no reason", line)


def _check_answers(report: Report, item: Item, ans: dict, user: str) -> None:
    rel = f"answers/{item.id}.json"
    if ans.get("_error"):
        report.add(rel, "error", f"cannot read: {ans['_error']}")
        return
    locals_ = item.locals()
    if item.kind == "decision":
        locals_[item.id] = "decision"
    for key in ("decisions", "steps", "approvals"):
        for local in (ans.get(key) or {}):
            if local not in locals_:
                report.add(rel, "warn", f"{key[:-1]} {local!r} is answered, but {item.rel} has no such id")

    for dec in item.decisions():
        local = decision_local(item, dec)
        if decision_state(dec, ans, local) == "answered":
            report.add(item.rel, "info", f"decision {local} is answered; waiting on the agent to act on it")

    ticks = ans.get("steps") or {}
    for s in item.steps():
        sid = str(s.get("id"))
        state = s.get("state", "open")
        line = item.line_of(Problem("error", "", local=sid))
        if s.get("by") == "user" and ticks.get(sid, {}).get("state") == "done" and state != "done":
            report.add(item.rel, "info", f"step {sid} is done in the page, not yet in the file", line)
        if not s.get("gate"):
            continue
        a = step_approval(s, ans)
        if state in ("active", "done") and not a.ok:
            report.add(item.rel, "error",
                       f"step {sid} is gated and {state}, but has no current approval: {a.line(user)}", line)
        elif a.status == "disapproved" and state != "dropped":
            report.add(item.rel, "error", f"step {sid} was disapproved; drop it or rewrite it"
                       + (f" (note: {a.note})" if a.note else ""), line)
        elif a.status == "stale" and state not in DONE_STEP:
            report.add(item.rel, "warn", f"step {sid}: {a.line(user)}", line)

    if item.kind == "plan" and ans.get("plan_approval"):
        pa = plan_approval(item, ans)
        if pa.status == "stale":
            report.add(item.rel, "info", "the phases and steps changed since the plan was approved")

    for c in ans.get("comments", []) or []:
        if not c.get("resolved"):
            report.add(item.rel, "info", f"comment {c.get('id')} is open: {str(c.get('text', ''))[:80]}")


def _git_out(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10,
                             encoding="utf-8", stdin=subprocess.DEVNULL, **hidden())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def edited_copy(root: Path, planning: Path, checkout: Path) -> list[str]:
    """Files of the planning folder's copy in the linked worktree `checkout`
    (paths from its top) that were changed there: uncommitted, or by commits on
    its branch since it left the main checkout's HEAD."""
    try:
        rel = planning.relative_to(root).as_posix()
    except ValueError:
        return []       # a central project's folder is not in the repository
    if not (checkout / rel).is_dir():
        return []
    files: set[str] = set()
    status = _git_out(checkout, "status", "--porcelain", "-z", "--", rel) or ""
    entries = iter(status.split("\0"))
    for e in entries:
        if not e:
            continue
        files.add(e[3:])
        if e[0] in "RC":
            next(entries, None)     # a rename's or a copy's old name follows
    main_head = (_git_out(root, "rev-parse", "HEAD") or "").strip()
    base = (_git_out(checkout, "merge-base", "HEAD", main_head) or "").strip() if main_head else ""
    if base:
        files.update(x for x in (_git_out(checkout, "diff", "--name-only", "-z", base, "HEAD", "--", rel) or "").split("\0") if x)
    return sorted(files)


def worktree_warnings(report: Report, root: Path, planning: Path, checkout: Path | None) -> None:
    """What git's view of the project's worktrees says is out of place: the
    folder not ignored, an open plan assigned to a worktree that is gone, and,
    run inside a linked worktree, what that worktree holds that should be
    elsewhere. Where a worktree is, is never a warning."""
    from . import worktrees

    for it in report.folder.items:
        if it.parsed and it.kind == "plan" and it.id and it.folder != "done":
            at = worktrees.where(root, report.folder.assignment(it.id))
            if at and at["gone"]:
                report.add(it.rel, "warn", f"assigned to the worktree {at['name']}, which no longer exists in this "
                                           f"project's worktree folder, {layout.where_set(worktrees.folder_of(root))}: "
                                           f"`{short()} assign {it.id} <worktree>`, or `--none`; if the folder was "
                                           "changed, `git worktree move` brings a worktree over")
    wt = worktrees.folder_of(root)
    if wt.inside and wt.path.is_dir() and worktrees.ignored(root) is False:
        report.add(f"{wt.rel}/", "warn", "is not ignored by git, so it shows as untracked; "
                                         f"add {worktrees.ignore_rule(root)} to the top .gitignore")
    if checkout is None or checkout == root:
        return
    try:
        prefix = planning.relative_to(root).as_posix() + "/"
    except ValueError:
        return
    copy = next((c for c in report.folder.copies.values() if c.repo == checkout), None)
    by_rel = {it.rel: it for it in copy.items if it.id} if copy else {}
    for name in edited_copy(root, planning, checkout):
        inner = name[len(prefix):] if name.startswith(prefix) else name
        answers = inner[len("answers/"):-len(".json")] if inner.startswith("answers/") and inner.endswith(".json") else None
        item_id = answers or (by_rel[inner].id if inner in by_rel else None)
        real = report.folder.get(item_id) if item_id else None
        if real is None:
            # In a worktree under `worktrees/`, what is only there lives there
            # and was read as such; anything else here has no reader.
            if copy is None or item_id is None:
                report.add(str(checkout / name), "warn", "edited in this worktree's copy, which nothing reads; "
                                                         f"this project's planning folder is {planning}: edit it there")
            continue
        if real.home is not None and real.home.checkout == checkout:
            continue        # its home: where it is edited
        at = report.folder.answers_path(real.id) if answers else real.path
        report.add(str(checkout / name), "warn", f"edited in this worktree's copy of {real.id}, which lives "
                                                 f"elsewhere; nothing reads this one: edit {at} there")


def protocol_findings(folder: Folder) -> list[Finding]:
    """What `run` says about the plans' protocols, alone: the service keeps the
    rest of a check while an agent's output streams into a protocol, and asks
    this (each protocol's scan kept by its size and mtime) on every request."""
    report = Report(folder=folder)
    for it in folder.items:
        if it.parsed and it.kind == "plan" and it.id:
            _check_protocols(report, folder, it)
    return report.findings


def run(folder: Folder, *, today: _dt.date | None = None, git: bool = True, protocols: bool = True) -> Report:
    """Every check on `folder`. Without `protocols`, the plans' protocols are left
    out: `protocol_findings` says those."""
    today = today or _dt.date.today()
    report = Report(folder=folder)

    # 1. layout
    if not folder.exists:
        report.add("", "error", f"no planning folder at {folder.root}")
        return report
    if not folder.typed:
        report.add("planning.toml", "error", "missing: this folder is not a typed planning folder "
                                             f"(`{prog()} init` makes one)")
    else:
        for p in folder.config_problems:
            report.add("planning.toml", p.level, str(p))
        if "worktrees" in folder.config and (why := layout.invalid(folder.config["worktrees"])):
            report.add("planning.toml", "error", f"worktrees {why}; the default, worktrees, is used meanwhile")
        if folder.config.get("format") not in (None, FORMAT) and not folder.config_problems:
            report.add("planning.toml", "error", f"format {folder.config.get('format')} is not one this "
                                                 f"waterrise knows (it knows {FORMAT})")
    for rel in folder.legacy:
        report.add(rel, "warn", f"a Markdown plan (shown read-only); `{short()} convert` makes a typed skeleton")
    for rel in folder.forms:
        report.add(rel, "warn", "a file of the forms prototype (shown read-only); "
                                f"`{short()} convert` reads a form and its answers")
    for rel in folder.stray:
        report.add(rel, "warn", "does not belong in a planning folder")

    for k in (*STATE_FOLDERS, NOTES_FOLDER):
        report.counts[k] = 0

    # 2. each file
    ids: dict[str, Item] = {}
    for it in folder.items:
        report.counts[it.folder] = report.counts.get(it.folder, 0) + 1
        for p in it.problems:
            _add(report, it, p)
        if not it.parsed:
            continue
        if it.id:
            if it.id in ids:
                report.add(it.rel, "error", f"id {it.id} is also the id of {ids[it.id].rel} "
                                            "(a copied file? give one of them a new id)", 1)
            else:
                ids[it.id] = it

    # 3. ids against HEAD
    if git:
        head = _ids_at_head(folder)
        for it in folder.items:
            before = (head or {}).get(it.rel) if it.home is None else None
            if before and it.id and before != it.id:
                report.add(it.rel, "error", f"id changed from {before} (at HEAD) to {it.id}; "
                                            "an id never changes", 1)

    # 4. to 6.
    plan_needs: dict[str, list[str]] = {}
    for it in folder.items:
        if not it.parsed or not it.kind:
            continue
        ans = folder.answers(it.id) if it.id else {}
        _check_item_content(report, it, ids, ans, today)
        for why in folder_rules(it, it.folder, ans, plan_approval_required=folder.plan_approval):
            report.add(it.rel, "error", f"in {it.folder}/, but {why}")
        if it.id:
            _check_answers(report, it, ans, folder.user)
            s = summarize(it, ans, plan_approval_required=folder.plan_approval, ids=ids)
            report.waiting_user += len(s.for_user)
            report.waiting_agent += len(s.for_agent)
        if it.kind == "plan" and it.id:
            plan_needs[it.id] = [r for r in it.data.get("needs", []) or [] if isinstance(r, str)
                                 and ID_RE.match(r)]
        if it.kind == "report":
            _check_report(report, folder, it, ids)
        if it.kind == "app":
            _check_app(report, folder, it)
        if it.kind == "plan" and it.id and protocols:
            _check_protocols(report, folder, it)

    claimed = {doc.relative_to(folder.root).as_posix()
               for doc in (report_document(it, folder) for it in folder.items if it.parsed and it.kind == "report")
               if doc.is_absolute() and doc.is_relative_to(folder.root)}
    for rel in folder.report_files:
        if rel.endswith((".html", ".htm")) and rel not in claimed:
            report.add(rel, "warn", f"a report's document with no sidecar (`{short()} new report` makes the pair)")

    cyc = _cycle(plan_needs)
    if cyc:
        report.add("", "error", "plans need each other in a circle: " + " → ".join(cyc))

    if folder.assignments_problem:
        report.add(ASSIGNMENTS_FILE, "error", f"cannot be read: {folder.assignments_problem}")
    for iid in folder.assignments:
        if iid not in ids:
            report.add(ASSIGNMENTS_FILE, "warn", f"assigns {iid}, but no item has that id")
        elif ids[iid].kind != "plan":
            report.add(ASSIGNMENTS_FILE, "warn", f"assigns {iid}, a {ids[iid].kind}; only a plan can be assigned")

    for iid, path in folder.answer_files.items():
        if iid not in ids:
            report.add(f"answers/{path.name}", "error", f"answers for {iid}, but no item has that id")

    order = {"error": 0, "warn": 1, "info": 2}
    report.findings.sort(key=lambda f: (f.file, order.get(f.level, 3), f.line or 0))
    return report
