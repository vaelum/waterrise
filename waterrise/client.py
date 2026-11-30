"""Find, start, register with, and stop the one planning service per user.

The service's state lives in the state directory (dirs.py:
`$XDG_STATE_HOME/waterrise/`, `%LOCALAPPDATA%\\waterrise\\state` on Windows):

    service.json   pid, port, api level, version, start time, instance id
    registry.json  the projects (written by the service only); its first
                   start fills it from butler's `planning/repos.json`
    token          mode 0600: the control API's credential
    service.log    the service's output, rotated at 1 MB
    start.lock     taken while a `serve` decides whether to start one

`ensure()` is what `planning serve` runs: probe, and only if nothing (or an
older service) answers, take the lock, probe again, and start one detached.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import dirs, lock
from .errors import WaterriseError

API = 2          # 2: PUT /api/repos/<slug>/worktrees
DEFAULT_PORT = 8765
SERVICE = "waterrise"
HEADER = "X-Waterrise"
PORT_ENV = "WATERRISE_PORT"
LOG_LIMIT = 1024 * 1024


REGISTRY = "registry.json"


def _state_home() -> Path:
    return dirs.state_home()


def state_dir() -> Path:
    return dirs.state()


def legacy_registry() -> Path:
    """Where butler's in-tree planning service (v0.9 to v0.11) kept its registry."""
    return _state_home() / "butler" / "planning" / "repos.json"


def token(create: bool = True) -> str | None:
    path = state_dir() / "token"
    try:
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    except FileNotFoundError:
        pass
    if not create:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    return value


def service_info() -> dict | None:
    try:
        data = json.loads((state_dir() / "service.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def registry() -> list[dict]:
    try:
        data = json.loads((state_dir() / REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    repos = data.get("repos") if isinstance(data, dict) else None
    return [r for r in repos or [] if isinstance(r, dict) and r.get("path")]


def wanted_port(flag: int | None) -> int:
    if flag is not None:
        return flag
    env = os.environ.get(PORT_ENV)
    if env:
        try:
            return int(env)
        except ValueError:
            raise WaterriseError(f"{PORT_ENV}={env!r} is not a port number") from None
    return DEFAULT_PORT


# --------------------------------------------------------------------------- #
# talking to it
# --------------------------------------------------------------------------- #

class Other(Exception):
    """Something that is not the planning service answers on the port."""


def call(port: int, method: str, path: str, body: dict | None = None, *,
         auth: bool = False, timeout: float = 30.0) -> tuple[int, object]:
    # 30 s, not 3: registering a central project runs git several times in the
    # service, and on Windows with its virus scanner that took longer (2026-10-21,
    # in the VM). Health checks pass a short limit of their own.
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    req.add_header("Host", f"127.0.0.1:{port}")
    req.add_header(HEADER, "1")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if auth:
        req.add_header("Authorization", f"Bearer {token()}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, raw.decode(errors="replace")


def port_free(port: int) -> bool:
    """Whether nothing listens on 127.0.0.1:`port`: it can be bound. No
    SO_REUSEADDR, which on Windows would let the bind take a port in use."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def health(port: int, timeout: float = 0.6) -> dict | None:
    """The service's health on `port`; None if nothing listens. Raises Other
    when something else answers.

    A connection that fails without an answer is not proof of another program:
    Windows does not refuse a connection to a closed local port at once but
    tries again for about a second, so a short health check times out on a
    free port, and a restart said "port 8765 is taken" with nothing listening.
    A port that can be bound is free, whatever the connection said."""
    try:
        status, body = call(port, "GET", "/api/health", timeout=timeout)
    except (ConnectionRefusedError, ConnectionResetError):
        return None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (ConnectionRefusedError, ConnectionResetError)):
            return None
        if port_free(port):
            return None
        raise Other(str(e.reason)) from None
    except (TimeoutError, OSError) as e:
        if port_free(port):
            return None
        raise Other(str(e)) from None
    if status == 200 and isinstance(body, dict) and body.get("service") == SERVICE:
        return body
    raise Other(f"HTTP {status}")


@dataclass
class Running:
    port: int
    health: dict

    @property
    def api(self) -> int:
        return int(self.health.get("api", 0))

    @property
    def version(self) -> str:
        return str(self.health.get("version", "?"))


def find(port: int | None = None, timeout: float = 0.6) -> Running | None:
    """The running service: at the port service.json names, else at `port`."""
    tried = set()
    info = service_info()
    for p in ([info.get("port")] if info else []) + [wanted_port(port)]:
        if not isinstance(p, int) or p in tried or p == 0:
            continue
        tried.add(p)
        try:
            h = health(p, timeout=timeout)
        except Other:
            continue
        if h:
            return Running(p, h)
    return None


# --------------------------------------------------------------------------- #
# starting and stopping
# --------------------------------------------------------------------------- #

_BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
         "from waterrise.service import main; main(sys.argv[2:])")


def _src() -> Path:
    import waterrise
    return Path(waterrise.__file__).resolve().parent.parent


def _rotate(log: Path) -> None:
    try:
        if log.stat().st_size > LOG_LIMIT:
            lock.replace(log, log.with_suffix(".log.1"))
    except FileNotFoundError:
        pass


# Windows' process creation flags (subprocess has them on Windows only).
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000


def _interpreter() -> str:
    """On Windows pythonw.exe, beside the running python, so no console window opens."""
    if dirs.WINDOWS:
        quiet = Path(sys.executable).with_name("pythonw.exe")
        if quiet.exists():
            return str(quiet)
    return sys.executable


def _detached() -> dict:
    """Popen arguments for a process that outlives the shell that started it."""
    if dirs.WINDOWS:
        return {"creationflags": DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW}
    return {"start_new_session": True}


# Generous: it returns as soon as the service answers, or as soon as it exits. A
# new service asks git about each registered project before it opens its port,
# and on a loaded machine 5 s was too short (2026-11-02, in the Windows VM).
START_WAIT = 30.0


def _spawn(port: int) -> int:
    """Start the service detached and return its real port."""
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    token()
    info = sdir / "service.json"
    lock.remove(info)
    log = sdir / "service.log"
    _rotate(log)
    with open(log, "a", encoding="utf-8") as out, open(os.devnull, encoding="utf-8") as devnull:
        # -P and the state directory as cwd: started from a project root,
        # `import waterrise` could find a checkout's files instead of this
        # package.
        proc = subprocess.Popen(
            [_interpreter(), "-P", "-c", _BOOT, str(_src()), str(port), str(sdir)],
            cwd=sdir, stdin=devnull, stdout=out, stderr=out, close_fds=True, **_detached())
    deadline = time.monotonic() + START_WAIT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-5:]
            raise WaterriseError("the planning service exited as it started",
                              hint="\n".join(tail) or f"see {log}")
        # Not the pid: on Windows a venv's pythonw.exe is a launcher that runs
        # the real interpreter as its child, so proc.pid is the launcher's.
        # service.json was removed above and the start lock is held, so a new
        # one is this service's.
        data = service_info()
        if data and data.get("port"):
            try:
                if health(int(data["port"])):
                    return int(data["port"])
            except Other:
                pass
        time.sleep(0.05)
    raise WaterriseError(f"the planning service did not answer within {START_WAIT:.0f} s", hint=f"see {log}")


def _lock():
    return lock.acquire(state_dir() / "start.lock")


# Generous: it returns as soon as the service is gone, and on a loaded Windows
# machine its way out took longer than 5 s (2026-10-20, in the VM).
def stop(running: Running, wait: float = 15.0) -> None:
    call(running.port, "POST", "/api/shutdown", {}, auth=True)
    instance = running.health.get("instance")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            answering = health(running.port, timeout=0.3) is not None
        except Other:
            answering = False
        # Stopped means both: no longer answering, and its service.json gone
        # (it removes that last, after closing the socket).
        info = service_info()
        if not answering and not (info and info.get("instance") == instance):
            return
        time.sleep(0.05)
    raise WaterriseError(f"the planning service on port {running.port} did not stop")


def ensure(port: int | None = None) -> tuple[Running, str]:
    """A running service at API level API or newer: (it, what happened)."""
    running = find(port)
    if running and running.api >= API:
        return running, "running"
    fh = _lock()
    try:
        # Patient under the lock: a service that is merely busy (a loaded
        # machine, another page's git) must not be taken for none and get a
        # second one beside it (2026-11-02, two at once in the Windows VM). A
        # dead one is refused at once, so this costs nothing then.
        running = find(port, timeout=5.0)
        if running and running.api >= API:
            return running, "running"
        what = "started"
        if running:
            stop(running)
            what = f"replaced {running.version} (api {running.api})"
        want = wanted_port(port)
        if want:
            try:
                if health(want):
                    raise WaterriseError(f"a planning service answers on port {want} but not as expected")
            except Other:
                raise WaterriseError(f"port {want} is taken by something that is not the planning service",
                                  hint=f"start it on another: {PORT_ENV}=<port> or planning serve --port") \
                    from None
        real = _spawn(want)
        h = health(real)
        return Running(real, h or {}), what
    finally:
        lock.release(fh)


def register(running: Running, repo: Path, planning: Path, name: str, home: str | None = None) -> dict:
    """Register (or update) a project. A central project's planning folder is
    the service's to place, in the central repository."""
    body = {"path": str(repo), "planning": str(planning), "name": name}
    if home:
        body["home"] = home
    status, body = call(running.port, "POST", "/api/repos", body, auth=True)
    if status != 200 or not isinstance(body, dict):
        raise WaterriseError(f"the planning service refused to register {repo}: {body}")
    return body


def set_home(running: Running, slug: str, home: str, planning: Path) -> dict:
    status, body = call(running.port, "PUT", f"/api/repos/{slug}/home",
                        {"home": home, "planning": str(planning)}, auth=True)
    if status != 200 or not isinstance(body, dict):
        raise WaterriseError(f"the planning service refused to move {slug} to {home}: {body}")
    return body


def set_worktrees(running: Running, slug: str, value: str | None) -> dict:
    """This machine's worktree folder for a project; None removes it."""
    status, body = call(running.port, "PUT", f"/api/repos/{slug}/worktrees", {"worktrees": value}, auth=True)
    if status != 200 or not isinstance(body, dict):
        raise WaterriseError(f"the planning service refused the worktree folder for {slug}: "
                             f"{body.get('error') if isinstance(body, dict) else body}")
    return body


def forget(running: Running, repo: Path) -> bool:
    for entry in registry():
        if Path(entry["path"]) == repo:
            status, _ = call(running.port, "DELETE", f"/api/repos/{entry['slug']}", auth=True)
            return status in (200, 204)
    return False
