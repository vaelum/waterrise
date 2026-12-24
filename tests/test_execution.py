"""How a plan is worked, set in its page: parallel agents, and where its
builds and tests run (amos, 2026-12-24)."""

import json

import pytest

from tests.test_planning import run
from tests.test_planning_service import repo, server, state  # noqa: F401 (fixtures)
from tests.test_workplan import Clock, _status, _step, fake  # noqa: F401 (fixture)
from waterrise import client
from waterrise import mcp as workplan
from waterrise.mcp import server as mcp_server
from waterrise.state import execution

ITEM = "p-4k7x2m"


def put_(port, body, item=ITEM):
    return client.call(port, "PUT", f"/api/r/demo/execution/{item}", body)


def test_the_switches_are_kept_and_each_changes_alone(server, repo, capsys):
    assert put_(server, {"parallel": True}) == (200, {"parallel": True, "run_on": "local"})
    assert put_(server, {"run_on": "spawn-vm"}) == (200, {"parallel": True, "run_on": "spawn-vm"})
    capsys.readouterr()
    assert run(repo, "status", ITEM, "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["execution"] == {"parallel": True, "run_on": "spawn-vm"}
    run(repo, "status", ITEM)
    out = capsys.readouterr().out
    assert "parallel agents: on" in out and "builds and tests: on a spawn VM" in out
    assert run(repo, "check") == 0
    assert put_(server, {"parallel": False, "run_on": "local"})[0] == 200
    capsys.readouterr()
    run(repo, "status", ITEM)
    assert "spawn VM" not in capsys.readouterr().out


@pytest.mark.parametrize("body", [{}, {"parallel": "yes"}, {"run_on": "mars"}, {"run_on": None}, {"run_on": []}])
def test_the_route_takes_only_what_it_knows(server, repo, body):
    assert put_(server, body)[0] == 400
    assert put_(server, {"parallel": True}, "p-zzzzzz")[0] == 404


def test_an_odd_answers_file_reads_as_the_default():
    for odd in ({}, {"execution": 3}, {"execution": {"run_on": ["x"], "parallel": "true"}}):
        assert execution(odd) == {"parallel": False, "run_on": "local"}


def test_plan_status_says_how_and_nothing_by_default(fake):
    st = _status(folder="in-progress", open_steps=[_step("s1-1")])
    fake += [st | {"execution": {"parallel": True, "run_on": "spawn-vm"}}]
    said = workplan.tool_status("p-abc123", None)
    assert "parallel agents: on" in said and "in the background" in said
    assert "no build or test load on this machine" in said and "`spawn-vm`" in said
    fake[:] = [st | {"execution": {"parallel": False, "run_on": "local"}}]
    said = workplan.tool_status("p-abc123", None)
    assert "parallel" not in said and "spawn" not in said


def test_a_waiting_agent_hears_of_a_changed_switch(fake):
    waiting = _status(for_user=[("decision", "how", "How?")], open_steps=[_step("s1-1", ready=False)])
    fake += [waiting | {"execution": {"parallel": False, "run_on": "local"}},
             waiting | {"execution": {"parallel": True, "run_on": "local"}}]
    clock = Clock()
    assert workplan.tool_wait("p-abc123", None, 5, clock=clock, sleep=clock.sleep, poll=10).startswith("CHANGED")


def test_the_prompt_names_both():
    text = mcp_server.prompt_text("p-abc123")
    assert "parallel agents: on" in text and "builds and tests: on a spawn VM" in text
