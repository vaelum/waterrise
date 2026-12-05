"""▶ Run on a user step (p-ztka5f s1-7, decision `run-where` = service): a
user step's `run` is run by the service in the plan's checkout, its output in
the step's protocol, only as the page showed it."""

import os
import time

import pytest

from tests.test_planning import plan_text, put, run
from tests.test_planning_service import repo, req, server, state  # noqa: F401 (fixtures)
from waterrise import protocol, service
from waterrise.types import step_hash

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the commands below are POSIX shell")

RUN = "echo hello from $(basename \"$PWD\"); echo second line"


def with_run(command=RUN, by="user"):
    text = plan_text(by_user='  by = "user"')
    return text.replace('  title = "Confirm the phone rings"\n  by = "user"\n',
                        f'  title = "Confirm the phone rings"\n  by = "{by}"\n  run = {command!r}\n'.replace("'", '"')
                        if '"' not in command else
                        f"  title = \"Confirm the phone rings\"\n  by = \"{by}\"\n  run = '{command}'\n")


def view(port):
    return req(port, "GET", "/api/r/demo/item/p-4k7x2m")[1]


def wait_until(fn, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def test_run_runs_the_command_into_the_steps_protocol(server, repo):
    put(repo, "draft/a.toml", with_run())
    v = view(server)
    r = v["runs"]["s1-3"]
    assert r["running"] is False and len(r["sha256"]) == 64
    status, body, _ = req(server, "POST", "/api/r/demo/run/p-4k7x2m/s1-3", {"sha256": r["sha256"]})
    assert status == 200 and body == {"running": True}
    path = protocol.path_for(repo / "planning", "p-4k7x2m", "s1-3")
    assert wait_until(lambda: path.is_file() and "exit 0" in path.read_text(encoding="utf-8"))
    text = path.read_text(encoding="utf-8")
    assert f"hello from {repo.name}\nsecond line\n" in text, "in the plan's checkout"
    assert f"$ {RUN}" in text and "▶ Run in the page" in text
    assert wait_until(lambda: view(server)["runs"]["s1-3"]["running"] is False)
    assert "s1-3" in view(server)["protocols"]


def test_run_refuses_what_the_page_did_not_show(server, repo):
    put(repo, "draft/a.toml", with_run())
    url = "/api/r/demo/run/p-4k7x2m/s1-3"
    assert req(server, "POST", url, {"sha256": "0" * 64})[0] == 409, "a stale or made-up hash"
    assert req(server, "POST", url, {})[0] == 409
    assert req(server, "POST", "/api/r/demo/run/p-4k7x2m/s1-1", {"sha256": "x"})[0] == 409, "an agent step"
    assert req(server, "POST", "/api/r/demo/run/p-4k7x2m/s9-9", {"sha256": "x"})[0] == 404
    assert req(server, "DELETE", url)[0] == 409, "nothing runs"
    assert req(server, "POST", url, {"sha256": view(server)["runs"]["s1-3"]["sha256"]},
               headers={"Content-Type": "application/json"})[0] == 403, "the page's header"


def test_a_running_command_can_be_stopped_and_not_started_twice(server, repo):
    put(repo, "draft/a.toml", with_run("echo started; sleep 30; echo never"))
    sha = view(server)["runs"]["s1-3"]["sha256"]
    url = "/api/r/demo/run/p-4k7x2m/s1-3"
    assert req(server, "POST", url, {"sha256": sha})[0] == 200
    path = protocol.path_for(repo / "planning", "p-4k7x2m", "s1-3")
    assert wait_until(lambda: path.is_file() and "\nstarted\n" in path.read_text(encoding="utf-8"))
    assert view(server)["runs"]["s1-3"]["running"]
    assert req(server, "POST", url, {"sha256": sha})[0] == 409
    t0 = time.monotonic()
    assert req(server, "DELETE", url)[0] == 200
    assert wait_until(lambda: not view(server)["runs"]["s1-3"]["running"])
    assert time.monotonic() - t0 < 5, "the sleep it started ends with it"
    text = path.read_text(encoding="utf-8")
    assert "\nnever\n" not in text and text.rstrip().endswith("stopped in the page")
    assert "\nexit " in text


def test_check_allows_run_only_on_a_user_step(repo, capsys):
    put(repo, "draft/a.toml", with_run(by="agent"))
    assert run(repo, "check") == 1
    assert "only a user step has" in capsys.readouterr().out
    put(repo, "draft/a.toml", with_run(command=" "))
    assert run(repo, "check") == 1
    put(repo, "draft/a.toml", with_run())
    assert run(repo, "check") == 0


def test_the_shell_is_a_login_bash_where_there_is_one():
    argv = service.shell_argv("echo hi")
    assert argv[-1] == "echo hi" and argv[-2] in ("-lc", "-c")


def test_adding_run_changes_the_steps_hash_but_not_another_steps():
    a = {"id": "s1", "title": "t", "by": "user"}
    assert step_hash(a) != step_hash(a | {"run": "x"})
    assert step_hash(a) == step_hash(dict(a))
