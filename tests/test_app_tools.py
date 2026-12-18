"""The MCP tools that run the app (p-waaxaw s6-5), against a service: one
session starts the app and watches; another asks for a restart with a build."""

import json
import socket
import sys
import threading
import time

import pytest

from tests.test_app_routes import repo, server, state  # noqa: F401 (fixtures)
from tests.test_planning import run
from tests.test_supervise import APP
from waterrise import mcp as workplan
from waterrise import supervise


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def app(server, repo, state, tmp_path):
    (state / "service.json").write_text(json.dumps({"port": server}), encoding="utf-8")
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    port = _port()
    assert run(repo, "app", "add", "demo", "--url", f"http://127.0.0.1:{port}",
               "--run", f'"{sys.executable}" "{script}" {port} "{tmp_path / "pids"}"') == 0
    toml = repo / "planning" / "apps" / "demo.toml"
    built = tmp_path / "built"
    build = f'"{sys.executable}" -c "import pathlib; pathlib.Path(r\'{built}\').write_text(\'yes\')"'
    toml.write_text(toml.read_text(encoding="utf-8").replace("instructions = ", f"build = {json.dumps(build)}\n"
                                                             "instructions = ", 1), encoding="utf-8")
    assert run(repo, "check", "--strict") == 0
    aid = next(line.split('"')[1] for line in toml.read_text(encoding="utf-8").splitlines() if line.startswith("id"))
    workplan._watched.clear()
    yield {"id": aid, "repo": repo, "built": built, "pids": tmp_path / "pids"}
    supervise.stop_all(1)
    supervise.APPS.clear()
    workplan._watched.clear()


def test_run_then_a_restart_with_a_build_is_heard_by_the_watcher(app):
    a, repo = app["id"], app["repo"]
    assert workplan.tool_app_watch(a, cwd=repo).startswith("NOT RUNNING")
    out = workplan.tool_app_run(a, repo)
    assert out.startswith(f"RUNNING: {a} is up at http://127.0.0.1:") and "listening on" in out
    assert workplan.tool_app_run(a, repo).startswith("RUNNING")      # already: nothing new
    assert "listening on" in workplan.tool_app_logs(a, 5, repo)
    caught_up = workplan.tool_app_watch(a, minutes=0, cwd=repo)      # what happened since the first watch
    assert "  - started (pid " in caught_up and "  - ready (http" in caught_up
    heard = []

    def watch():
        while not any("restarted:" in x for x in heard) and len(heard) < 8:
            heard.append(workplan.tool_app_watch(a, minutes=1, cwd=repo))
    w = threading.Thread(target=watch)
    w.start()
    time.sleep(0.3)
    # Another session: no window is open, so it restarts at once (d-no-window).
    done = workplan.tool_app_restart(a, "vite.config changed", build=True, thread="c2", cwd=repo)
    w.join(30)
    assert done.startswith(f"RESTARTED: {a} is up again") and "no window of the app was open" in done
    assert app["built"].read_text(encoding="utf-8") == "yes"
    assert len(app["pids"].read_text(encoding="utf-8").split()) == 2
    everything = "\n".join(heard)
    assert "restart asked by" in heard[0] and "for c2: vite.config changed" in heard[0]
    assert "restarted: vite.config changed" in everything


def test_a_failed_build_is_reported_and_the_app_keeps_running(app):
    a, repo = app["id"], app["repo"]
    toml = repo / "planning" / "apps" / "demo.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text("\n".join('build = "exit 4"' if line.startswith("build =") else line
                              for line in text.splitlines()) + "\n", encoding="utf-8")
    assert workplan.tool_app_run(a, repo).startswith("RUNNING")
    pid = int(app["pids"].read_text(encoding="utf-8").split()[0])
    out = workplan.tool_app_restart(a, "rust changed", build=True, cwd=repo)
    assert out.startswith("BUILD FAILED: `exit 4` exited 4; the app was not stopped")
    assert app["pids"].read_text(encoding="utf-8").split() == [str(pid)]


def test_stop_asks_like_a_restart_and_messages_reach_the_watcher(app):
    a, repo = app["id"], app["repo"]
    assert workplan.tool_app_run(a, repo).startswith("RUNNING")
    workplan.tool_app_watch(a, minutes=0, cwd=repo)                  # start watching from now
    assert workplan.tool_app_send(a, "coordinator", "file Y is leased by c4", thread="c7", cwd=repo).startswith("SENT")
    heard = workplan.tool_app_watch(a, minutes=0.2, cwd=repo)
    assert "message from" in heard and "to coordinator on c7: file Y is leased by c4" in heard
    assert workplan.tool_app_stop(a, "done for today", repo).startswith("STOPPED")
    assert workplan.tool_app_stop(a, "again", repo).startswith("NOT RUNNING")


def test_an_app_without_run_says_how_to_add_it(server, repo, state):
    (state / "service.json").write_text(json.dumps({"port": server}), encoding="utf-8")
    assert run(repo, "app", "add", "bare", "--url", "http://127.0.0.1:1") == 0
    toml = repo / "planning" / "apps" / "bare.toml"
    aid = next(line.split('"')[1] for line in toml.read_text(encoding="utf-8").splitlines() if line.startswith("id"))
    with pytest.raises(workplan.PlanError, match="has no run command"):
        workplan.tool_app_run(aid, repo)


# --------------------------------------------------------------------------- #
# s7-2: messages between two sessions, each its own MCP server
# --------------------------------------------------------------------------- #

class Session:
    """An MCP server process, as an agent tool starts one."""

    def __init__(self, cwd, env):
        import subprocess
        from tests.test_workplan import REPO
        self.p = subprocess.Popen([sys.executable, str(REPO / "waterrise" / "mcp" / "server.py")], cwd=cwd, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.n = 0

    def call(self, name, **args):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": "tools/call",
                                       "params": {"name": name, "arguments": args}}) + "\n")
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") == self.n:
                return msg["result"]["content"][0]["text"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


def test_a_message_from_one_session_reaches_the_others_watch(app, state):
    import os
    a, repo = app["id"], app["repo"]
    base = {**os.environ, "WATERRISE_STATE_DIR": str(state)}
    base.pop("CLAUDE_CODE_SESSION_ID", None)
    coordinator = Session(repo, {**base, "WATERRISE_AGENT": "coordinator"})
    agent = Session(repo, {**base, "WATERRISE_AGENT": "session b"})
    try:
        assert coordinator.call("app_watch", item=a, minutes=0).startswith("NOT RUNNING")
        heard = {}
        t = threading.Thread(target=lambda: heard.update(text=coordinator.call("app_watch", item=a, minutes=0.5)))
        t.start()
        time.sleep(0.3)
        assert agent.call("app_send", item=a, to="coordinator", text="needs a rebuild of the helper",
                          thread="c4", **{"from": f"ui-{a}-c4"}).startswith("SENT to coordinator")
        t.join(40)
        assert f"message from ui-{a}-c4 to coordinator on c4: needs a rebuild of the helper" in heard["text"]
        # Without a name of its own, the sender is its session.
        assert agent.call("app_send", item=a, to="coordinator", text="done").startswith("SENT")
        assert "message from session b to coordinator: done" in coordinator.call("app_watch", item=a, minutes=0.2)
    finally:
        coordinator.close()
        agent.close()
