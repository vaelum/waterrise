"""The service runs an app (p-waaxaw s6-2): its `run` command, supervised.

One `App` per app item, in the service's process. It starts the item's `run`
through the shell (service.shell_argv) in the project's main checkout, as a
process group of its own, so a stop ends everything it started: on POSIX a
new session, stopped with SIGTERM to the group and SIGKILL after STOP_GRACE
seconds; on Windows a new process group, stopped with CTRL_BREAK and then
`taskkill /T /F`, as a user step's ▶ Run is.

It keeps the output, the last LOG_LINES lines in memory and the whole run in
`apps/<a-id>.log` in the service's state; waits until `ready` (or the first
of `urls`) answers; and notices the exit. Every change is an event with a
sequence number, which `app_watch` (s6-5) waits on.

The supervision survives no service restart. The group's id is written to
`apps/<a-id>.run.json`; a service that starts (`reap`) stops a group a
service before it left behind and removes the file, so it begins with no app
running, and says so.
"""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import dirs, lock
from .proc import adopt, end_job, hidden, suspended

LOG_LINES = 2000
STOP_GRACE = 5.0
READY_POLL = 0.25
READY_TIMEOUT = 180.0          # a first `tauri dev` compiles for minutes
BUILD_TIMEOUT = 30 * 60.0
BUILD_TAIL = 80
EVENTS_KEPT = 200


def _folder() -> Path:
    return dirs.state() / "apps"


def log_path(item_id: str) -> Path:
    return _folder() / f"{item_id}.log"


def run_record(item_id: str) -> Path:
    return _folder() / f"{item_id}.run.json"


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8", newline="\n")
    lock.replace(tmp, path)


def shell_argv(command: str) -> list[str] | str:
    """A command as the shell runs it: bash as a login shell, so the user's
    PATH is there (the service may have started with less), else sh; on
    Windows cmd, given the command line whole: as a list, Popen would escape
    the command's own quotes as \\" , which cmd does not read, so a command
    that starts with a quoted program (`"C:\\…\\python.exe" app.py`) would not
    run. /s strips only the outer pair of quotes."""
    if os.name == "nt":
        return f'cmd /d /s /c "{command}"'
    import shutil
    bash = shutil.which("bash")
    return [bash, "-lc", command] if bash else ["/bin/sh", "-c", command]


def _own_group() -> dict:
    """Popen keyword arguments for a child in a group of its own; on Windows
    with no console window, and started suspended for proc.adopt() to put in a
    job (one creationflags for all: Popen takes it once)."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | hidden().get("creationflags", 0) | suspended()}
    return {"start_new_session": True}


def group_alive(pgid: int) -> bool:
    """Whether any process of the group is left (POSIX), or the process (Windows)."""
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pgid}", "/NH"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", **hidden())
        return str(pgid) in r.stdout
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_group(pgid: int, proc: subprocess.Popen | None = None, grace: float = STOP_GRACE) -> None:
    """End a group: politely, then for sure after `grace` seconds."""
    if os.name == "nt":
        try:
            os.kill(pgid, signal.CTRL_BREAK_EVENT)
        except OSError:
            pass
        end = time.monotonic() + grace
        while time.monotonic() < end and (proc.poll() is None if proc else group_alive(pgid)):
            time.sleep(0.1)
        subprocess.run(["taskkill", "/PID", str(pgid), "/T", "/F"], stdin=subprocess.DEVNULL,
                       capture_output=True, **hidden())
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    end = time.monotonic() + grace
    while time.monotonic() < end and group_alive(pgid):
        if proc is not None:
            proc.poll()                 # reap the leader, or it stays a zombie of the group
        time.sleep(0.05)
    if group_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc is not None:
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
    # The leader is reaped, but a killed child of the group goes a moment
    # later, once init reaps it: return when the group is gone.
    end = time.monotonic() + 2
    while time.monotonic() < end and group_alive(pgid):
        time.sleep(0.02)


def answers(url: str, timeout: float = 2.0) -> bool:
    """Whether anything answers at `url`: any HTTP status counts."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


class App:
    """One app item's process, its log, its state and its events."""

    def __init__(self, repo: Path, item_id: str):
        self.repo, self.item_id = repo, item_id
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"          # stopped, starting, ready, exited
        self.code: int | None = None
        self.command = self.ready_url = ""
        self.started = self.ready_at = None
        self.lines: collections.deque[str] = collections.deque(maxlen=LOG_LINES)
        self.events: list[dict] = []
        self.seq = 0
        self.cond = threading.Condition()
        self._stopping = False
        self.job: int | None = None                  # Windows: the job the app and its children are in
        self.restart: Restart | None = None          # the request that still takes others in
        self._restarting = threading.Lock()          # one restart at a time
        # Asks the user (p-waaxaw s6-4); returns when the restart may go on.
        self.consent = lambda r: None

    # ---- events

    def _event(self, kind: str, **more) -> dict:
        with self.cond:
            self.seq += 1
            ev = {"seq": self.seq, "kind": kind, "at": time.time(), **more}
            self.events.append(ev)
            del self.events[:-EVENTS_KEPT]
            self.cond.notify_all()
            return ev

    def since(self, seq: int, wait: float = 0.0) -> list[dict]:
        """Events after `seq`; waits up to `wait` seconds for one."""
        end = time.monotonic() + wait
        with self.cond:
            while self.seq <= seq and time.monotonic() < end:
                self.cond.wait(end - time.monotonic())
            return [e for e in self.events if e["seq"] > seq]

    def tail(self, n: int = 50) -> list[str]:
        with self.cond:
            return list(self.lines)[-max(0, n):]

    def view(self) -> dict:
        return {"item": self.item_id, "state": self.state, "pid": self.proc.pid if self.proc else None,
                "command": self.command, "ready": self.ready_url, "code": self.code, "seq": self.seq,
                "started": self.started, "ready_at": self.ready_at}

    # ---- running

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, command: str, ready_url: str, env: dict | None = None) -> None:
        """Start `command` unless it runs; returns at once (see wait_ready)."""
        with self.cond:
            if self.running():
                return
            self.command, self.ready_url, self.code = command, ready_url, None
            self.lines.clear()
            self._stopping = False
            end_job(self.job)               # what is left of an app that exited by itself
            self.job = None
            log = log_path(self.item_id)
            log.parent.mkdir(parents=True, exist_ok=True)
            self._log = log.open("w", encoding="utf-8", errors="replace")
            self.proc = subprocess.Popen(shell_argv(command), cwd=self.repo, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         env={**os.environ, **(env or {})}, **_own_group())
            self.job = adopt(self.proc)     # Windows: it and all it starts, to end together
            self.state, self.started, self.ready_at = "starting", time.time(), None
            _write(run_record(self.item_id), {"pid": self.proc.pid, "repo": str(self.repo), "command": command})
        self._event("started", pid=self.proc.pid, command=command)
        proc = self.proc
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()
        threading.Thread(target=self._watch_ready, args=(proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            with self.cond:
                self.lines.append(line)
                try:
                    self._log.write(line + "\n")
                    self._log.flush()
                except (OSError, ValueError):
                    pass
        code = proc.wait()
        with self.cond:
            if proc is not self.proc:
                return
            self.code = code
            stopped = self._stopping
            self.state = "stopped" if stopped else "exited"
            try:
                self._log.close()
            except OSError:
                pass
        lock.remove(run_record(self.item_id))
        if stopped:
            self._event("stopped", code=code)
        else:
            self._event("exited", code=code, tail=self.tail(40))

    def _watch_ready(self, proc: subprocess.Popen) -> None:
        end = time.monotonic() + READY_TIMEOUT
        while time.monotonic() < end and proc.poll() is None and not self._stopping:
            if answers(self.ready_url):
                with self.cond:
                    if proc is not self.proc or proc.poll() is not None:
                        return
                    self.state, self.ready_at = "ready", time.time()
                self._event("ready", url=self.ready_url)
                return
            time.sleep(READY_POLL)
        if proc.poll() is None and not self._stopping:
            self._event("not-ready", url=self.ready_url, tail=self.tail(40))

    def wait_ready(self, timeout: float = READY_TIMEOUT) -> str:
        """Until it is ready or gone: its state then."""
        end = time.monotonic() + timeout
        with self.cond:
            while self.state == "starting" and time.monotonic() < end:
                self.cond.wait(min(1.0, max(0.0, end - time.monotonic())))
            return self.state

    def stop(self, grace: float = STOP_GRACE) -> int | None:
        """Stop the group; its exit code, or None when nothing ran."""
        with self.cond:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                return proc.returncode if proc else None
            self._stopping = True
            job, self.job = self.job, None
        # Windows: no group to signal, and no console to hear CTRL_BREAK; the job ends them all.
        if not end_job(job):
            stop_group(proc.pid, proc, grace)
        with self.cond:
            while self.state not in ("stopped", "exited") and proc.poll() is None:
                self.cond.wait(0.2)
        return proc.returncode


    # ---- restarts (p-waaxaw s6-3)

    def request_restart(self, reason: str, *, thread: str | None = None, build: list[str] | None = None,
                        by: str = "", timeout: float | None = None) -> dict:
        """Ask for a restart, with a build first if named; blocks until it is
        done and returns how it went. A request made while another has not yet
        begun to restart joins it: one restart for all of them."""
        with self.cond:
            r = self.restart
            if r is None or r.phase not in ("queued", "building", "asking"):
                r = self.restart = Restart(self.seq)
                threading.Thread(target=self._work_restart, args=(r,), daemon=True).start()
            r.add(reason, thread, by, build or [])
            pending = list(r.reasons)
        self._event("restart-requested", restart=r.id, reason=reason, thread=thread, by=by, reasons=pending)
        r.done.wait(timeout)
        return r.outcome or {"outcome": "waiting", "why": "the restart has not finished yet", "restart": r.id}

    def _work_restart(self, r: "Restart") -> None:
        with self._restarting:
            r.phase = "building"
            i = 0
            while True:
                with self.cond:
                    if i >= len(r.build):
                        break
                    cmd = r.build[i]
                i += 1
                self._event("restart-building", restart=r.id, command=cmd)
                code, tail = run_build(cmd, self.repo)
                if code != 0:
                    with self.cond:
                        r.phase = "failed"
                    self._finish(r, {"outcome": "build failed", "command": cmd, "code": code, "log": tail,
                                     "why": "the app was not stopped: fix the build, then ask again"})
                    return
            with self.cond:
                r.phase = "asking"
            self._event("restart-asking", restart=r.id, reasons=list(r.reasons))
            answer = self.consent(r)
            with self.cond:
                r.phase = "restarting"          # from here on a new request is a new restart
            if isinstance(answer, dict) and answer.get("outcome"):
                self._finish(r, answer)
                return
            r.asked = answer if isinstance(answer, str) else None
            self.stop()
            if not self.command:
                self._finish(r, {"outcome": "not started", "why": "the app was never started here: app_run"})
                return
            self.start(self.command, self.ready_url)
            state = self.wait_ready()
            if state == "ready":
                self._finish(r, {"outcome": "restarted", "pid": self.proc.pid})
            else:
                self._finish(r, {"outcome": "did not come up", "state": state, "log": self.tail(BUILD_TAIL)})

    def _finish(self, r: "Restart", outcome: dict) -> None:
        r.outcome = {**outcome, "restart": r.id, "reasons": list(r.reasons),
                     **({"asked": r.asked} if r.asked else {})}
        with self.cond:
            if self.restart is r:
                self.restart = None
        self._event("restarted" if outcome.get("outcome") == "restarted" else "restart-failed", **r.outcome)
        r.done.set()


class Restart:
    """One restart, and every request that joined it."""

    def __init__(self, seq: int):
        self.id = f"r{seq + 1}-{int(time.time() * 1000) % 100000}"
        self.phase = "queued"           # queued, building, asking, restarting, failed
        self.reasons: list[dict] = []
        self.build: list[str] = []
        self.outcome: dict | None = None
        self.asked: str | None = None   # how the user's consent went (appserve.Consent.ask)
        self.done = threading.Event()

    def add(self, reason: str, thread: str | None, by: str, build: list[str]) -> None:
        self.reasons.append({"reason": reason, "thread": thread, "by": by, "at": time.time()})
        for cmd in build:
            if cmd not in self.build:
                self.build.append(cmd)


def run_build(command: str, cwd: Path) -> tuple[int, list[str]]:
    """A build before a restart: its exit code and the end of its output."""
    try:
        r = subprocess.run(shell_argv(command), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=BUILD_TIMEOUT, **hidden())
    except subprocess.TimeoutExpired:
        return -1, [f"timed out after {BUILD_TIMEOUT:g} s"]
    except OSError as e:
        return -1, [str(e)]
    out = r.stdout.decode("utf-8", errors="replace").splitlines()
    return r.returncode, out[-BUILD_TAIL:]


# --------------------------------------------------------------------------- #
# the service's apps
# --------------------------------------------------------------------------- #

APPS: dict[tuple[str, str], App] = {}
APPS_LOCK = threading.Lock()


def app(repo: Path, item_id: str) -> App:
    key = (str(repo), item_id)
    with APPS_LOCK:
        if key not in APPS:
            APPS[key] = App(repo, item_id)
        return APPS[key]


def stop_all(grace: float = STOP_GRACE) -> None:
    """When the service ends: none of its apps outlives it."""
    with APPS_LOCK:
        apps = list(APPS.values())
    for a in apps:
        a.stop(grace)


def reap() -> list[str]:
    """When the service starts: stop the groups a service before it left
    running, and forget them. Returns the items whose app was stopped."""
    found = []
    folder = _folder()
    for rec in sorted(folder.glob("a-*.run.json")) if folder.is_dir() else []:
        item_id = rec.name[:-len(".run.json")]
        try:
            pid = int(json.loads(rec.read_text(encoding="utf-8")).get("pid"))
        except (OSError, ValueError, TypeError):
            pid = 0
        if pid > 0 and _ours(pid) and group_alive(pid):
            stop_group(pid)
            found.append(item_id)
        lock.remove(rec)
    return found


def _ours(pid: int) -> bool:
    """A recorded group is still the one we started, not a reused pid: on
    POSIX it leads its own session; on Windows the record is all there is."""
    if os.name == "nt":
        return True
    try:
        return os.getsid(pid) == pid
    except (ProcessLookupError, PermissionError):
        return False
