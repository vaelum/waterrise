"""Updating waterrise from its own service: what the VS Code extension's
"Update waterrise" asks for, with the token like the rest of the control API.

    GET  /api/update[?fetch=1]   where the install came from, and whether that
                                 checkout is behind its upstream (fetch=1 asks
                                 the remote first)
    POST /api/update             token: pull the checkout, install it, restart

An update is what one does by hand (install.how_to_install): in the checkout
`install` remembered, `git pull --ff-only`, then `python3 -m waterrise install`
from there, so a new version is installed by its own code. git refuses a pull
that is not a fast-forward or that local changes stand in the way of, and the
update stops there. The service then restarts into what was installed
(service.restart_soon). What happened is kept in update.json in the state
folder, so the page or the extension reads it after the restart.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import __version__, answers, client, install, lock
from .proc import hidden

RECORD = "update.json"
FETCH_TIMEOUT = 30.0        # git fetch, when the extension checks for an update
STEP_TIMEOUT = 600.0        # a pull or an install
OUTPUT = 20000              # characters of a step's output kept in the record
NO_RESTART = "WATERRISE_NO_RESTART"  # set for the install: the service restarts itself afterwards

_job = threading.Lock()


class Busy(Exception):
    pass


class NoSource(Exception):
    pass


def _record_path() -> Path:
    return client.state_dir() / RECORD


def last() -> dict | None:
    """The last update's record, as it was left."""
    try:
        data = json.loads(_record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("state") == "running" and not _job.locked():
        # Its service ended before it did (stopped, or killed by a restart that
        # was not its own): it did not finish.
        data["state"] = "interrupted"
    return data if isinstance(data, dict) else None


def _save(record: dict) -> None:
    answers.write(_record_path(), record)


def _git(src: Path, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, timeout=timeout, **hidden())


def _out(src: Path, *args: str) -> str | None:
    try:
        r = _git(src, *args)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.M)


def _version_in(text: str | None) -> str | None:
    m = VERSION_RE.search(text or "")
    return m.group(1) if m else None


def status(fetch: bool = False) -> dict:
    """What the extension shows before it offers an update."""
    src = install.recorded_source()
    out: dict = {"installed": __version__, "source": str(src) if src else None,
                 "running": _job.locked(), "last": last()}
    if src is None:
        out["problem"] = "waterrise was not installed from a checkout it remembers"
        out["hint"] = install.how_to_install()
        return out
    upstream = _out(src, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    out.update(branch=_out(src, "rev-parse", "--abbrev-ref", "HEAD"), upstream=upstream,
               head=_out(src, "rev-parse", "--short", "HEAD"))
    if fetch and upstream:
        remote = upstream.split("/", 1)[0]
        try:
            r = _git(src, "fetch", "--quiet", "--tags", remote, timeout=FETCH_TIMEOUT)
            if r.returncode != 0:
                out["fetch_error"] = (r.stderr or r.stdout).strip()[-500:] or f"git fetch exited {r.returncode}"
        except (OSError, subprocess.TimeoutExpired) as e:
            out["fetch_error"] = f"git fetch: {e}"
    if upstream:
        counts = _out(src, "rev-list", "--left-right", "--count", "HEAD...@{u}")
        if counts and len(counts.split()) == 2:
            ahead, behind = (int(x) for x in counts.split())
            out.update(ahead=ahead, behind=behind)
        out["upstream_version"] = _version_in(_out(src, "show", "@{u}:waterrise/__init__.py"))
        out["upstream_head"] = _out(src, "rev-parse", "--short", "@{u}")
    try:
        out["checkout_version"] = _version_in((src / "waterrise" / "__init__.py").read_text(encoding="utf-8"))
    except OSError:
        out["checkout_version"] = None
    dirty = _out(src, "status", "--porcelain", "--untracked-files=no")
    out["dirty"] = bool(dirty)
    return out


def start(restart: Callable[[], None]) -> dict:
    """Begin an update on a thread; the record it starts with. `restart` is called
    once it installed, to restart the service into the new code."""
    src = install.recorded_source()
    if src is None:
        raise NoSource(install.how_to_install())
    if not _job.acquire(blocking=False):
        raise Busy()
    record = {"state": "running", "started": answers.now(), "from": __version__, "source": str(src),
              "pid": os.getpid(), "steps": []}
    try:
        _save(record)
    except OSError:
        _job.release()
        raise
    threading.Thread(target=_run, args=(src, record, restart), daemon=True).start()
    return record


def _step(record: dict, name: str, argv: list[str], cwd: Path, env: dict | None = None) -> bool:
    step = {"name": name, "command": argv, "started": answers.now()}
    record["steps"].append(step)
    _save(record)
    began = time.monotonic()
    try:
        r = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=STEP_TIMEOUT, env=env, **hidden())
        step["exit"] = r.returncode
        step["output"] = ((r.stdout or "") + (r.stderr or ""))[-OUTPUT:]
    except (OSError, subprocess.TimeoutExpired) as e:
        step["exit"] = None
        step["output"] = str(e)
    step["seconds"] = round(time.monotonic() - began, 1)
    _save(record)
    return step["exit"] == 0


def _run(src: Path, record: dict, restart: Callable[[], None]) -> None:
    restarting = False
    try:
        if _out(src, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"):
            if not _step(record, "pull", ["git", "pull", "--ff-only"], src):
                record.update(state="failed", why="git could not fast-forward the checkout; see its output")
                return
        else:
            record["note"] = "the checkout's branch has no upstream: installed as it is"
        env = dict(os.environ)
        env[NO_RESTART] = "1"
        # The checkout's own code installs it: `python -m waterrise` from the
        # checkout, with the venv's interpreter, which pip installs into.
        if not _step(record, "install", [sys.executable, "-m", "waterrise", "install", "--yes"], src, env):
            record.update(state="failed", why="the install failed; see its output")
            return
        record.update(state="done", to=install.installed_version() or "?", finished=answers.now())
        restarting = True
    except Exception as e:  # noqa: BLE001 - whatever it was, the record says so
        record.update(state="failed", why=f"{type(e).__name__}: {e}")
    finally:
        record.setdefault("finished", answers.now())
        try:
            _save(record)
        except OSError:
            pass
        _job.release()
    if restarting:
        restart()


def forget() -> None:
    """For the tests."""
    lock.remove(_record_path())
