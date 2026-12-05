"""The VS Code extension and what the service does for it: the .vsix, its
install, update and restart through the control API, `service start`, and the
extension's own tests under node against a running service."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from tests.test_planning_service import put, repo, req, server, state  # noqa: F401 (fixtures)
from tests.test_planning import plan_text
from waterrise import __main__ as cli
from waterrise import __version__, boot, client, install, selfupdate, service, vsix, windows

REPO = Path(__file__).resolve().parent.parent
EXT = REPO / "vscode"


# --------------------------------------------------------------------------- #
# the package
# --------------------------------------------------------------------------- #

def test_the_vsix_carries_the_version_and_only_the_extension(tmp_path):
    out = vsix.pack(EXT, tmp_path / "w.vsix", "2026.11.4.dev0")
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        pkg = json.loads(z.read("extension/package.json"))
        manifest = z.read("extension.vsixmanifest").decode()
        types = z.read("[Content_Types].xml").decode()
    assert {"extension/extension.js", "extension/lib/service.js", "extension/README.md",
            "extension/media/waterrise.svg", "extension/LICENSE.txt"} <= names
    assert not any("/test/" in n for n in names), "its tests stay out"
    assert pkg["version"] == "2026.11.4" and pkg["waterriseVersion"] == "2026.11.4.dev0"
    assert pkg["waterriseBuild"] == vsix.build_id(EXT)
    assert 'Id="waterrise"' in manifest and 'Publisher="vaelum"' in manifest and 'Version="2026.11.4"' in manifest
    for ext in {Path(n).suffix for n in names - {"[Content_Types].xml"} if Path(n).suffix}:
        assert f'Extension="{ext}"' in types


def test_the_manifest_declares_every_command_it_uses():
    pkg = json.loads((EXT / "package.json").read_text(encoding="utf-8"))
    declared = {c["command"] for c in pkg["contributes"]["commands"]}
    used = {i["command"] for group in pkg["contributes"]["menus"].values() for i in group}
    assert used <= declared, used - declared
    js = "\n".join(p.read_text(encoding="utf-8") for p in [EXT / "extension.js", *EXT.glob("lib/*.js")])
    registered = set(__import__("re").findall(r"cmd\('(waterrise\.[a-zA-Z]+)'", js))
    assert declared == registered, declared ^ registered
    views = {v["id"] for vs in pkg["contributes"]["views"].values() for v in vs}
    assert all(f"'{v}'" in js for v in views)
    assert pkg["version"] == "0.0.0", "the pack writes the version in"


@pytest.fixture
def fake_code(tmp_path, monkeypatch):
    """A `code` that records its arguments and lists what `installed` holds."""
    log = tmp_path / "code.log"
    listed = tmp_path / "listed"
    listed.write_text("", encoding="utf-8")
    if os.name == "nt":
        script = tmp_path / "code.cmd"
        script.write_text(f'@echo off\r\necho %*>> "{log}"\r\n'
                          f'if "%1"=="--list-extensions" type "{listed}"\r\n', encoding="utf-8")
    else:
        script = tmp_path / "code"
        script.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n"
                          f"if [ \"$1\" = --list-extensions ]; then cat {listed}; fi\n", encoding="utf-8")
        script.chmod(0o755)
    monkeypatch.setattr(vsix, "code_cli", lambda: str(script))
    return log, listed


def test_install_puts_the_extension_in_vscode_when_asked_and_refreshes_it_after(fake_code, capsys):
    from waterrise.context import Project
    log, listed = fake_code
    ctx = Project.__new__(Project)
    ctx.dry_run = False
    vsix.refresh(ctx, REPO, "2026.11.4.dev0", wanted=None)
    assert "--install-extension" not in log.read_text(encoding="utf-8"), "not in VS Code, not asked: left alone"
    vsix.refresh(ctx, REPO, "2026.11.4.dev0", wanted=True)
    assert f"--install-extension {vsix.dirs.data() / 'waterrise.vsix'} --force" in log.read_text(encoding="utf-8").replace('"', "")
    log.write_text("", encoding="utf-8")
    listed.write_text("vaelum.waterrise\n", encoding="utf-8")
    vsix.refresh(ctx, REPO, "2026.11.4.dev0", wanted=None)
    assert "--install-extension" in log.read_text(encoding="utf-8"), "VS Code has it: refreshed"
    log.write_text("", encoding="utf-8")
    vsix.refresh(ctx, REPO, "2026.11.4.dev0", wanted=False)
    assert log.read_text(encoding="utf-8") == ""


# --------------------------------------------------------------------------- #
# update and restart, through the control API
# --------------------------------------------------------------------------- #

def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A remembered "checkout" of waterrise with an upstream one commit ahead."""
    up = tmp_path / "upstream"
    (up / "waterrise").mkdir(parents=True)
    (up / "pyproject.toml").write_text('[project]\nname = "waterrise"\n', encoding="utf-8")
    (up / "waterrise" / "__init__.py").write_text('__version__ = "2026.11.4.dev0"\n', encoding="utf-8")
    git(up, "init", "-q", "-b", "dev")
    git(up, "add", ".")
    git(up, "commit", "-qm", "one")
    src = tmp_path / "src"
    git(tmp_path, "clone", "-q", str(up), str(src))
    (up / "waterrise" / "__init__.py").write_text('__version__ = "2026.11.5"\n', encoding="utf-8")
    git(up, "commit", "-qam", "two")
    monkeypatch.setattr(install, "recorded_source", lambda: src)
    return src


def test_the_update_check_says_how_far_behind_the_checkout_is(server, checkout):
    status, st, headers = req(server, "GET", "/api/update?fetch=1")
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert st["source"] == str(checkout) and st["upstream"] == "origin/dev" and st["branch"] == "dev"
    assert (st["behind"], st["ahead"], st["dirty"]) == (1, 0, False)
    assert st["upstream_version"] == "2026.11.5" and st["checkout_version"] == "2026.11.4.dev0"
    assert st["installed"] == __version__ and st["running"] is False


def test_no_update_without_a_remembered_checkout(server, monkeypatch):
    monkeypatch.setattr(install, "recorded_source", lambda: None)
    status, st, _ = req(server, "GET", "/api/update")
    assert status == 200 and "remembers" in st["problem"] and "git clone" in st["hint"]
    status, body = client.call(server, "POST", "/api/update", {}, auth=True)
    assert status == 409


def test_update_and_restart_need_the_token(server):
    for path in ("/api/update", "/api/restart"):
        status, body, _ = req(server, "POST", path, {})
        assert status == 403 and "token" in body["error"]


def test_an_update_pulls_installs_and_then_restarts(server, checkout, monkeypatch):
    ran, restarted = [], threading.Event()
    real = selfupdate._step

    def step(record, name, argv, cwd, env=None):
        if name == "install":
            ran.append((name, argv, Path(cwd), env.get(selfupdate.NO_RESTART)))
            record["steps"].append({"name": name, "exit": 0, "output": "installed"})
            return True
        ran.append((name, argv, Path(cwd), None))
        return real(record, name, argv, cwd, env)
    monkeypatch.setattr(selfupdate, "_step", step)
    monkeypatch.setattr(install, "installed_version", lambda: "2026.11.5")
    monkeypatch.setattr(service, "restart_soon", lambda srv: restarted.set())
    status, record = client.call(server, "POST", "/api/update", {}, auth=True)
    assert status == 202 and record["state"] == "running"
    assert restarted.wait(10), "the service restarts once it installed"
    assert [r[0] for r in ran] == ["pull", "install"]
    assert ran[1][1][1:] == ["-m", "waterrise", "install", "--yes"] and ran[1][2] == checkout and ran[1][3] == "1"
    assert (checkout / "waterrise" / "__init__.py").read_text(encoding="utf-8") == '__version__ = "2026.11.5"\n'
    last = req(server, "GET", "/api/update")[1]["last"]
    assert last["state"] == "done" and last["from"] == __version__ and last["to"] == "2026.11.5"


def test_an_update_stops_where_git_will_not_fast_forward(server, checkout, monkeypatch):
    (checkout / "waterrise" / "__init__.py").write_text('__version__ = "mine"\n', encoding="utf-8")
    git(checkout, "commit", "-qam", "mine")
    monkeypatch.setattr(service, "restart_soon", lambda srv: pytest.fail("no restart after a failed update"))
    status, _ = client.call(server, "POST", "/api/update", {}, auth=True)
    assert status == 202
    for _ in range(100):
        last = req(server, "GET", "/api/update")[1]["last"]
        if last["state"] != "running":
            break
        time.sleep(0.05)
    assert last["state"] == "failed" and "fast-forward" in last["why"]
    assert [s["name"] for s in last["steps"]] == ["pull"] and last["steps"][0]["exit"] != 0


def test_restart_ends_the_server_for_main_to_start_it_again(state):
    srv = service.make_server(0, state)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_address[1]
    status, body = client.call(port, "POST", "/api/restart", {}, auth=True)
    assert status == 202 and body["restarting"] is True
    t.join(5)
    assert not t.is_alive() and srv.restart is True
    srv.server_close()


def test_the_restart_is_the_same_process_started_again(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "orig_argv", ["python3", "-P", "-c", "boot", "/src", "0", "/state"])
    monkeypatch.setattr(os, "execv", lambda path, argv: seen.append((path, argv)))
    monkeypatch.delenv(service.RESTART_PORT_ENV, raising=False)
    if os.name == "nt":
        pytest.skip("Windows starts a new process instead: the real restart below")
    service._reexec(41234)
    assert seen == [(sys.executable, [sys.executable, "-P", "-c", "boot", "/src", "0", "/state"])]
    assert os.environ.pop(service.RESTART_PORT_ENV) == "41234", "on the port it had, not the 0 it was asked for"


@pytest.fixture
def detached(state):
    """A real service, started the way `serve` starts one; stopped after."""
    yield
    running = client.find()
    if running:
        try:
            client.stop(running)
        except Exception:
            pass


def _answering(port, other_than, wait=60.0):
    """The service on `port` once it is another instance than `other_than`."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            h = client.health(port, timeout=1.0)
            if h and h.get("instance") != other_than:
                return h
        except client.Other:
            pass
        time.sleep(0.1)
    raise AssertionError(f"no new service on port {port} within {wait:.0f} s")


def test_a_running_service_restarts_through_the_control_api(detached, repo, monkeypatch):
    """The real thing, on every system: a detached service (asked for any port),
    POST /api/restart, and the same port answers as a new instance that still
    knows its projects and writes to the same log."""
    monkeypatch.setenv(client.PORT_ENV, "0")
    running, _ = client.ensure(None)
    port, before = running.port, running.health
    assert client.call(port, "POST", "/api/repos", {"path": str(repo), "planning": str(repo / "planning"),
                                                     "name": "demo"}, auth=True)[0] == 200
    status, body = client.call(port, "POST", "/api/restart", {}, auth=True)
    assert status == 202 and body["restarting"] is True
    after = _answering(port, before["instance"])
    info = client.service_info()
    assert info["port"] == port and info["instance"] == after["instance"], "service.json names the new instance"
    if os.name != "nt":
        assert after["pid"] == before["pid"], "POSIX: the same process, exec'd again"
    assert [r["slug"] for r in client.call(port, "GET", "/api/repos")[1]["repos"]] == ["demo"]
    log = (client.state_dir() / "service.log").read_text(encoding="utf-8", errors="replace")
    assert "restarting" in log and log.count("serving on") >= 2, log[-2000:]
    # And once more: a restarted service restarts too.
    status, _ = client.call(port, "POST", "/api/restart", {}, auth=True)
    assert status == 202
    _answering(port, after["instance"])


@pytest.mark.skipif(os.environ.get("WATERRISE_INSTALL_TEST") != "1",
                    reason="two real venv installs; CI sets WATERRISE_INSTALL_TEST=1")
def test_an_update_through_a_running_installed_service(tmp_path, fake_home, monkeypatch):
    """The real update: waterrise installed from a clone of this checkout, its
    service started by the installed command, and POST /api/update pulls the
    upstream's newer version, installs it and restarts into it, on the same port."""
    home = tmp_path / "home"
    fake_home(home)
    # fake_home pointed HOME, USERPROFILE, LOCALAPPDATA and APPDATA there already.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "WATERRISE_"))}
    env["WATERRISE_PORT"] = "0"
    # The update's own install runs `install --yes`, which refreshes the
    # extension in a VS Code that has it: its `code` is one that has none.
    stub = tmp_path / "stub"
    stub.mkdir()
    if os.name == "nt":
        (stub / "code.cmd").write_text("@echo off\r\n", encoding="utf-8")
    else:
        (stub / "code").write_text("#!/bin/sh\n", encoding="utf-8")
        (stub / "code").chmod(0o755)
    env["PATH"] = os.pathsep.join([str(stub), env.get("PATH", "")])
    up, src = tmp_path / "upstream", tmp_path / "src"
    git(tmp_path, "clone", "-q", "--no-local", str(REPO), str(up))
    git(up, "checkout", "-q", "-B", "dev")
    git(tmp_path, "clone", "-q", str(up), str(src))
    newer = "9999.1.1"
    init = up / "waterrise" / "__init__.py"
    init.write_text(init.read_text(encoding="utf-8").replace(f'"{__version__}"', f'"{newer}"'), encoding="utf-8")
    git(up, "commit", "-qam", "newer")

    subprocess.run([sys.executable, "-m", "waterrise", "install", "--no-path", "--no-vscode"],
                   cwd=src, env=env, check=True, timeout=600)
    exe = install.launcher()
    subprocess.run([str(exe), "service", "start"], cwd=home, env=env, check=True, timeout=120)
    try:
        running = client.find()
        assert running and running.version.startswith(__version__)
        port, before = running.port, running.health["instance"]
        status, st = client.call(port, "GET", "/api/update?fetch=1")
        assert status == 200 and st["source"] == str(src) and st["behind"] == 1 and st["upstream_version"] == newer
        status, record = client.call(port, "POST", "/api/update", {}, auth=True)
        assert status == 202 and record["state"] == "running"
        after = _answering(port, before, wait=600.0)
        assert after["version"].startswith(newer), "the restarted service runs the new code"
        last = client.call(port, "GET", "/api/update")[1]["last"]
        assert last["state"] == "done" and [s["name"] for s in last["steps"]] == ["pull", "install"], last
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, env=env, cwd=home, encoding="utf-8")
        assert out.stdout.strip() == f"waterrise {newer}"
    finally:
        running = client.find()
        if running:
            client.stop(running)
        if os.name == "nt":
            # The update's install put the launcher on the user's PATH, which is
            # the registry's, not the fake home's.
            windows.remove_from_user_path(install.launcher().parent)


def test_an_install_for_an_update_leaves_the_restart_to_the_service(monkeypatch):
    monkeypatch.setenv(selfupdate.NO_RESTART, "1")
    monkeypatch.setattr(boot, "active", lambda: pytest.fail("not even asked"))
    boot.restart_if_older(None, "2099.1.1")


# --------------------------------------------------------------------------- #
# start and restart from the command line, by systemd when it runs the service
# --------------------------------------------------------------------------- #

class FakeRunning:
    def __init__(self, instance):
        self.port, self.version, self.api = 8765, "v", 2
        self.health = {"instance": instance}


@pytest.mark.skipif(os.name == "nt", reason="systemd")
def test_service_start_and_restart_go_through_the_unit(monkeypatch, capsys):
    calls, instance = [], {"now": "a"}
    monkeypatch.setattr(boot, "installed", lambda: True)
    monkeypatch.setattr(boot, "active", lambda: True)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)

    def systemctl(*args, check=True):
        calls.append(args)
        instance["now"] = "b"
    monkeypatch.setattr(boot, "systemctl", systemctl)
    found = iter([None])
    monkeypatch.setattr(client, "find", lambda port=None, timeout=0.6: next(found, FakeRunning(instance["now"])))
    monkeypatch.setattr(client, "stop", lambda r: pytest.fail("the unit's service is not stopped behind systemd's back"))
    monkeypatch.setattr(client, "ensure", lambda port=None: pytest.fail("nor started detached"))
    assert cli.main(["--no-color", "service", "start"]) == 0
    assert calls == [("start", boot.UNIT)]
    instance["now"] = "a"
    assert cli.main(["--no-color", "service", "restart"]) == 0
    assert calls[-1] == ("restart", boot.UNIT)
    assert "restarted" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# the extension's own tests, under node
# --------------------------------------------------------------------------- #

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_extensions_pure_parts():
    r = subprocess.run([NODE, "--test", *(str(EXT / "test" / f) for f in ("model.test.js", "store.test.js"))],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_extension_against_a_running_service(server, state, repo, monkeypatch):
    monkeypatch.setattr(install, "recorded_source", lambda: None)
    # In todo: a draft's questions are not yet in Waiting on you.
    plans = repo / "planning"
    (plans / "todo").mkdir(exist_ok=True)
    (plans / "draft" / "a.toml").rename(plans / "todo" / "a.toml")
    env = {**os.environ, "WATERRISE_TEST_PORT": str(server), "WATERRISE_STATE_DIR": str(state),
           "WATERRISE_TEST_PYTHON": sys.executable}   # "Open in waterrise" runs this checkout's CLI with it
    r = subprocess.run([NODE, "--test", "--test-reporter=tap", "--test-timeout=60000", str(EXT / "test" / "extension.test.js")], capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=120)
    assert r.returncode == 0 and "# pass 1" in r.stdout, r.stdout + r.stderr
