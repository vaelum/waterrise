"""Stop work and push the current state: every agent on this machine
(waterrise/stops.py; amos, 2026-12-24)."""

import json
import os
import time

import pytest

from tests.test_planning import run
from tests.test_planning_service import repo, req, server, state  # noqa: F401 (fixtures)
from tests.test_workplan import Clock, _status, _step, fake  # noqa: F401 (fixture)
from waterrise import client, hook, lock, service, stops, working
from waterrise import mcp as workplan

ITEM = "p-4k7x2m"
WORK = _status(folder="in-progress", open_steps=[_step("s1-1")])
WAITS = _status(for_user=[("decision", "how", "How?")], open_steps=[_step("s1-1", ready=False)])


def other_agent(repo, plan, pid=4242, parent=-5, state="working", at=None):
    """Another live MCP server's heartbeat; release what it returns to end it."""
    f = working.folder() / f"{pid}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"pid": pid, "parent": parent, "plans": [
        {"repo": str(repo), "id": plan, "state": state, "at": at or time.time(), "shown": []}]}), encoding="utf-8")
    return lock.acquire(working.folder() / f"{pid}.lock")


def tell(cwd, agent=None, session="s1"):
    event = {"session_id": session, "cwd": str(cwd)} | ({"agent_id": agent} if agent else {})
    return hook.news(event, status=lambda plan: {"for_agent": []}, stamp=lambda plan, st: [])


@pytest.fixture
def plan(fake):
    """The plan the canned status is about, as the tools resolve it."""
    return workplan.resolve("p-abc123")


def test_with_no_agent_nothing_is_asked():
    assert stops.request() == [] and stops.view() == [] and not stops.path().exists()


def test_every_agent_is_asked_also_one_long_in_a_step(tmp_path):
    working.touch(tmp_path / "a", "p-aaaaaa", "waiting")
    held = other_agent(tmp_path / "b", "p-bbbbbb", at=time.time() - 3 * 60 * 60)
    try:
        assert working.read()[0]["id"] == "p-aaaaaa" and len(working.read()) == 1   # the pages' hour
        assert {e["id"] for e in stops.request()} == {"p-aaaaaa", "p-bbbbbb"}
        assert {e["state"] for e in stops.view()} == {"asked"}
    finally:
        lock.release(held)
    assert next(e for e in stops.view() if e["id"] == "p-bbbbbb")["state"] == "ended"


def test_the_hook_tells_the_agent_and_each_subagent_once(tmp_path):
    working.touch(tmp_path, "p-abc123", "working", [])
    assert tell(tmp_path) is None
    stops.request()
    # A subagent that hears first does not keep it from the session's agent.
    assert "If you are a subagent" in tell(tmp_path, "agent-1")
    assert stops.view()[0]["state"] == "asked"
    said = tell(tmp_path)
    assert said.startswith("STOP WORK") and "p-abc123" in said and "wip/<plan id>" in said
    assert stops.view()[0]["state"] == "told"
    assert tell(tmp_path) is None and tell(tmp_path, "agent-1") is None
    assert tell(tmp_path, "agent-2") is not None
    assert len(said) < 10_000       # Claude Code cuts a hook's context there


@pytest.mark.skipif(os.name == "nt", reason="no process ancestry on Windows")
def test_the_hook_leaves_other_sessions_alone(tmp_path):
    held = other_agent(tmp_path, "p-abc123")
    try:
        stops.request()
        assert tell(tmp_path) is None and stops.view()[0]["state"] == "asked"
    finally:
        lock.release(held)


def test_a_waiting_agent_hears_at_once_and_a_working_one_at_its_next_status(fake, plan):
    fake += [WAITS]
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 20 and not stops.read():
            stops.request()
    assert workplan.tool_wait("p-abc123", None, 5, clock=clock, sleep=sleep, poll=10).startswith("STOP WORK")
    assert clock.t == 20
    # Until it says it stopped, no tool gives it work.
    assert workplan.tool_status("p-abc123", None).startswith("STOP WORK")
    assert workplan.tool_wait("p-abc123", None, 5, only="comments").startswith("STOP WORK")


def test_once_stopped_it_is_not_worked_and_the_next_status_resumes(fake, plan):
    fake += [WORK]
    workplan.tool_status("p-abc123", None)
    stops.request()
    assert stops.stopped(plan.repo, plan.id, "on wip/p-abc123", {os.getppid()}) == 1
    assert working.read() == []
    assert (stops.view()[0]["state"], stops.view()[0]["note"]) == ("saved", "on wip/p-abc123")
    assert stops.request() == [] and stops.view()[0]["state"] == "saved"    # pressed again: not asked again
    assert workplan.tool_status("p-abc123", None).startswith("WORK")
    assert stops.read() == [] and len(working.read()) == 1


def test_a_new_session_is_not_stopped_and_leaves_a_live_ones_request(tmp_path):
    held = other_agent(tmp_path, "p-abc123")
    try:
        stops.request()
        assert stops.asked_of(tmp_path, "p-abc123") is None
        stops.resumed(tmp_path, "p-abc123")
        assert len(stops.read()) == 1
    finally:
        lock.release(held)
    stops.resumed(tmp_path, "p-abc123")
    assert stops.read() == []


def test_two_agents_on_one_plan_each_answer_for_themselves(tmp_path):
    one, two = other_agent(tmp_path, "p-abc123", 4242, -5), other_agent(tmp_path, "p-abc123", 4243, -6)
    try:
        stops.request()
        assert stops.stopped(tmp_path, "p-abc123", "mine", {-6}) == 1
        assert [e["pid"] for e in stops.pending()] == [4242]
    finally:
        lock.release(one), lock.release(two)


def test_a_broken_file_reads_as_no_stop():
    stops.path().parent.mkdir(parents=True, exist_ok=True)
    for text in ("not json", "[]", '{"entries": 3}', '{"entries": [1, {"id": "x"}]}'):
        stops.path().write_text(text, encoding="utf-8")
        assert stops.read() == [] and stops.view() == []


def test_the_page_stops_them_and_shows_what_came_of_it(server, repo, capsys):
    assert client.call(server, "POST", "/api/stop", {}) == (200, {"asked": 0})
    working.touch(repo, ITEM, "working")
    _, data = client.call(server, "GET", "/api/repos")
    assert [(a["project"], a["slug"], a["id"], a["asked"]) for a in data["agents"]] == [("demo", "demo", ITEM, False)]
    assert client.call(server, "POST", "/api/stop", {}) == (200, {"asked": 1})
    _, data = client.call(server, "GET", "/api/repos")
    assert data["agents"][0]["asked"] is True
    assert (data["stops"][0]["slug"], data["stops"][0]["state"]) == ("demo", "asked")
    assert run(repo, "stopped", ITEM, "--note", " ") != 0
    assert run(repo, "stopped", ITEM, "--note", "pushed dev, s1-2 next") == 0
    _, data = client.call(server, "GET", "/api/repos")
    assert data["agents"] == [] and data["stops"][0]["note"] == "pushed dev, s1-2 next"
    _, item = client.call(server, "GET", f"/api/r/demo/item/{ITEM}")
    assert item["stopped"]["state"] == "saved" and item["working"] is None
    assert run(repo, "stopped", ITEM, "--note", "again") != 0
    assert client.call(server, "DELETE", "/api/stop") == (200, {"cleared": True})
    assert stops.read() == []


def test_the_stop_takes_the_pages_header(server, repo):
    working.touch(repo, ITEM, "working")
    assert req(server, "POST", "/api/stop", {}, headers={})[0] == 403
    assert stops.read() == []


def test_the_pages_hear_of_each_change(tmp_path):
    working.touch(tmp_path, "p-abc123", "working")
    seen = [stops.signature()]
    stops.request()
    seen.append(stops.signature())
    stops.told(stops.pending())
    seen.append(stops.signature())
    stops.stopped(tmp_path, "p-abc123", "x", set())
    seen.append(stops.signature())
    assert len(set(seen)) == 4 and seen[0] == ""
