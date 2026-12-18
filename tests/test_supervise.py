"""The service runs an app (p-waaxaw s6-2): start, ready, log, exit, and a stop
that leaves no process of the group behind."""

import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

from waterrise import supervise

APP = '''
import http.server, os, sys, time
port, pids = int(sys.argv[1]), sys.argv[2]
with open(pids, "a") as f:
    f.write(f"{os.getpid()}\\n")
print("compiling", flush=True)
time.sleep(0.5)
print(f"listening on {port}", flush=True)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("WATERRISE_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _alive(pid: int) -> bool:
    if os.name == "nt":
        return supervise.group_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie is gone but for its parent's wait.
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split(")")[-1].split()[0] != "Z"
    except OSError:
        return True


@pytest.fixture
def demo(tmp_path, state):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    pids = tmp_path / "pids"
    port = _port()
    a = supervise.App(tmp_path, "a-abc123")
    yield a, f'"{sys.executable}" "{script}" {port} "{pids}"', f"http://127.0.0.1:{port}/", pids
    a.stop(1)


def test_ready_is_noticed_and_the_log_kept(demo, state):
    a, cmd, url, _ = demo
    a.start(cmd, url)
    assert a.wait_ready(20) == "ready"
    assert a.tail() == ["compiling", f"listening on {url.split(':')[2].rstrip('/')}"]
    assert supervise.log_path("a-abc123").read_text(encoding="utf-8").startswith("compiling\n")
    assert [e["kind"] for e in a.since(0)] == ["started", "ready"]
    assert json.loads(supervise.run_record("a-abc123").read_text(encoding="utf-8"))["pid"] == a.proc.pid
    a.start(cmd, url)                                   # already running: nothing new
    assert [e["kind"] for e in a.since(0)] == ["started", "ready"]


def test_a_crash_is_reported_with_its_tail(tmp_path, state, dead_port):
    a = supervise.App(tmp_path, "a-abc123")
    code = "import sys; print('starting'); print('Error: port taken', file=sys.stderr); sys.exit(3)"
    url = f"http://127.0.0.1:{dead_port}/"
    a.start(f"\"{sys.executable}\" -u -c \"{code}\"", url)
    got = a.wait_ready(20)
    assert got == "exited", (got, a.since(0), supervise.answers(url))
    ev = a.since(1, wait=5)[-1]
    assert ev["kind"] == "exited" and ev["code"] == 3
    assert ev["tail"] == ["starting", "Error: port taken"]
    assert not supervise.run_record("a-abc123").exists()


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell's background job")
def test_a_stop_leaves_no_process_of_the_group(demo):
    a, cmd, url, pids = demo
    # The app, and a second process the command started beside it.
    a.start(f"{cmd} & sleep 600 & wait", url)
    assert a.wait_ready(20) == "ready"
    app_pid = int(pids.read_text(encoding="utf-8").split()[0])
    leader = a.proc.pid
    assert _alive(app_pid) and supervise.group_alive(leader)
    t = time.monotonic()
    a.stop(2)
    assert time.monotonic() - t < 4
    assert a.state == "stopped" and not supervise.group_alive(leader) and not _alive(app_pid)
    assert [e["kind"] for e in a.since(0)][-1] == "stopped"
    assert not supervise.run_record("a-abc123").exists()


@pytest.mark.skipif(os.name == "nt", reason="SIGTERM")
def test_a_group_that_ignores_sigterm_is_killed_after_the_grace(demo):
    a, _, url, _ = demo
    a.start("trap '' TERM; sleep 600 & wait", url)
    time.sleep(0.5)
    leader = a.proc.pid
    t = time.monotonic()
    a.stop(1)
    assert 0.9 < time.monotonic() - t < 4
    assert not supervise.group_alive(leader)


@pytest.mark.skipif(os.name == "nt", reason="sessions")
def test_a_new_service_stops_what_an_old_one_left_running(demo, state):
    a, cmd, url, pids = demo
    a.start(cmd, url)
    assert a.wait_ready(20) == "ready"
    app_pid = int(pids.read_text(encoding="utf-8").split()[0])
    # The service went away without stopping it; the next one reaps.
    assert supervise.reap() == ["a-abc123"]
    for _ in range(50):
        a.proc.poll()
        if not _alive(app_pid):
            break
        time.sleep(0.1)
    assert not _alive(app_pid) and not supervise.run_record("a-abc123").exists()
    assert supervise.reap() == []


@pytest.mark.skipif(os.name == "nt", reason="sessions")
def test_a_record_of_a_pid_that_is_not_ours_is_dropped(state):
    import subprocess
    other = subprocess.Popen(["sleep", "30"])          # in this session: no group of an app's
    try:
        rec = supervise.run_record("a-zzz999")
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(json.dumps({"pid": other.pid}), encoding="utf-8")
        assert supervise.reap() == []
        assert not rec.exists() and other.poll() is None
    finally:
        other.kill()
        other.wait()


# --------------------------------------------------------------------------- #
# s6-3: restart requests
# --------------------------------------------------------------------------- #

def _kinds(a, since=0):
    return [e["kind"] for e in a.since(since)]


def test_two_requests_in_a_row_restart_once_and_both_return(demo, tmp_path):
    import threading
    a, cmd, url, pids = demo
    a.start(cmd, url)
    assert a.wait_ready(20) == "ready"
    first_pid, seq = a.proc.pid, a.seq
    built = tmp_path / "built"
    got = {}
    build = f'"{sys.executable}" -c "import time, pathlib; time.sleep(0.6); ' \
            f'p = pathlib.Path(r\'{built}\'); p.write_text(p.read_text() + \'x\' if p.exists() else \'x\')"'
    one = threading.Thread(target=lambda: got.update(one=a.request_restart("vite.config changed", thread="c1",
                                                                            build=[build], by="ui-c1")))
    one.start()
    time.sleep(0.2)                       # the first is building; the second joins it
    got["two"] = a.request_restart(".env changed", thread="c2", build=[build], by="ui-c2", timeout=30)
    one.join(30)
    assert got["one"]["outcome"] == got["two"]["outcome"] == "restarted"
    assert got["one"]["restart"] == got["two"]["restart"]
    assert [x["thread"] for x in got["two"]["reasons"]] == ["c1", "c2"]
    assert built.read_text(encoding="utf-8") == "x"       # the same build, once
    kinds = _kinds(a, seq)
    assert kinds.count("restarted") == 1 and kinds.count("started") == 1 and kinds.count("restart-building") == 1
    assert kinds.count("restart-requested") == 2
    assert a.proc.pid != first_pid and a.state == "ready"
    assert len(pids.read_text(encoding="utf-8").split()) == 2


def test_a_failing_build_leaves_the_app_running_and_returns_the_build_log(demo):
    a, cmd, url, _ = demo
    a.start(cmd, url)
    assert a.wait_ready(20) == "ready"
    pid, seq = a.proc.pid, a.seq
    asked = []
    a.consent = lambda r: asked.append(r)
    fail = f'"{sys.executable}" -c "print(\'src/main.rs:3: error: expected ;\'); raise SystemExit(2)"'
    out = a.request_restart("rust changed", build=[fail], timeout=30)
    assert out["outcome"] == "build failed" and out["code"] == 2
    assert out["log"] == ["src/main.rs:3: error: expected ;"]
    assert a.proc.pid == pid and a.running() and a.state == "ready" and asked == []
    assert _kinds(a, seq) == ["restart-requested", "restart-building", "restart-failed"]
    # The next request is a new restart, not the failed one.
    assert a.request_restart("fixed", timeout=30)["outcome"] == "restarted"


def test_a_request_while_the_user_is_asked_joins_that_restart(demo):
    import threading
    a, cmd, url, _ = demo
    a.start(cmd, url)
    assert a.wait_ready(20) == "ready"
    gate = threading.Event()
    a.consent = lambda r: gate.wait(10)       # the first waits on the user
    got = {}
    one = threading.Thread(target=lambda: got.update(one=a.request_restart("one")))
    one.start()
    for _ in range(50):
        if a.restart is not None and a.restart.phase == "asking":
            break
        time.sleep(0.05)
    # Still asking: a second request joins it.
    two = threading.Thread(target=lambda: got.update(two=a.request_restart("two")))
    two.start()
    time.sleep(0.2)
    gate.set()
    one.join(30), two.join(30)
    assert got["one"]["restart"] == got["two"]["restart"] and got["one"]["outcome"] == "restarted"


def test_the_app_is_started_with_one_creationflags(monkeypatch, tmp_path):
    """Windows: its own process group and no console window are one
    creationflags; given twice, Popen refused every app (found in the VM)."""
    from waterrise import supervise as sv
    seen = {}

    class Stop(Exception):
        pass

    def popen(*args, **kwargs):
        seen.update(kwargs)
        raise Stop
    monkeypatch.setattr(sv, "_own_group", lambda: {"creationflags": 0x200 | 0x08000000})
    monkeypatch.setattr(sv, "hidden", lambda: {"creationflags": 0x08000000})
    monkeypatch.setattr(sv.subprocess, "Popen", popen)
    monkeypatch.setenv("WATERRISE_STATE_DIR", str(tmp_path / "state"))
    a = sv.App(tmp_path, "a-zzzzzz")
    with pytest.raises(Stop):
        a.start("true", "http://127.0.0.1:1")
    assert seen["creationflags"] == 0x200 | 0x08000000


def test_cmd_gets_the_command_line_whole_on_windows(monkeypatch):
    """A list would have Popen escape the command's quotes as \\", which cmd
    does not read: a quoted program path would not run (found in the VM)."""
    from waterrise import supervise as sv
    monkeypatch.setattr(sv.os, "name", "nt")
    command = '"C:\\Program Files\\Python\\python.exe" "app.py" 5173'
    assert sv.shell_argv(command) == f'cmd /d /s /c "{command}"'
