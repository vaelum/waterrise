"""Which plans an agent is working now: the work-plan MCP server's heartbeats,
read by the service for the pages (waterrise/working.py; amos, 2026-12-05)."""

import json
import time

from waterrise import working
from waterrise import mcp as workplan


def test_a_heartbeat_shows_while_its_process_runs(tmp_path):
    working.touch(tmp_path, "p-abc123", "working")
    beats = working.read()
    assert [(b["id"], b["state"]) for b in beats] == [("p-abc123", "working")]
    assert working.for_repo(str(tmp_path), ["p-abc123", "p-other1"], beats) == {
        "p-abc123": {"state": "working", "at": beats[0]["at"]}}
    working.touch(tmp_path, "p-abc123", "waiting")
    assert working.for_repo(str(tmp_path), ["p-abc123"], working.read())["p-abc123"]["state"] == "waiting"


def test_a_done_plan_is_not_worked(tmp_path):
    working.touch(tmp_path, "p-abc123", "working")
    working.clear(tmp_path, "p-abc123")
    assert working.read() == []


def test_a_process_that_ended_is_forgotten_and_its_files_go(tmp_path):
    # No process holds this one's lock: its session closed.
    gone = working.folder() / "999999999.json"
    gone.parent.mkdir(parents=True, exist_ok=True)
    gone.write_text(json.dumps({"plans": [{"repo": str(tmp_path), "id": "p-abc123",
                                           "state": "working", "at": time.time()}]}), encoding="utf-8")
    (working.folder() / "999999999.lock").write_text("", encoding="utf-8")
    assert working.read() == []
    assert not gone.exists() and not (working.folder() / "999999999.lock").exists()


def test_an_old_heartbeat_is_stale(tmp_path):
    working.touch(tmp_path, "p-abc123", "working")
    working.touch(tmp_path, "p-waits1", "waiting")
    now = time.time()
    assert {b["id"] for b in working.read(now + working.WAITING_FOR + 1)} == {"p-abc123"}
    assert working.read(now + working.WORKING_FOR + 1) == []


def test_a_worktree_of_the_project_counts_for_its_plans(tmp_path):
    beats = [{"repo": str(tmp_path / "wt"), "id": "p-abc123", "state": "working", "at": 1}]
    assert "p-abc123" in working.for_repo(str(tmp_path), ["p-abc123"], beats)
    assert working.for_repo(str(tmp_path), ["p-zzz999"], beats) == {}


def test_the_signature_changes_with_the_state_not_with_every_beat(tmp_path):
    working.touch(tmp_path, "p-abc123", "working")
    first = working.signature(working.read())
    working.touch(tmp_path, "p-abc123", "working")
    assert working.signature(working.read()) == first
    working.touch(tmp_path, "p-abc123", "waiting")
    assert working.signature(working.read()) != first


def test_the_mcp_tools_leave_the_heartbeat(monkeypatch, tmp_path):
    plan = workplan.Plan(repo=tmp_path, id="p-abc123")
    monkeypatch.setattr(workplan, "resolve", lambda spec, cwd=None: plan)
    monkeypatch.setattr(workplan, "page_url", lambda p: None)
    from tests.test_workplan import WAITING, _status
    monkeypatch.setattr(workplan, "status", lambda p: _status(for_agent=[("answer", "how", "How?")]))
    workplan.tool_status("p-abc123", None)
    assert [b["state"] for b in working.read()] == ["working"]
    # Waiting on the user: the page says so while the wait lasts.
    seen = []
    monkeypatch.setattr(workplan, "status", lambda p: WAITING)
    workplan.tool_wait("p-abc123", None, 0.5, poll=10, clock=lambda: len(seen) * 10,
                       sleep=lambda s: seen.append([b["state"] for b in working.read()]))
    assert seen and all(s == ["waiting"] for s in seen)


from tests.test_view_cache import page  # noqa: E402,F401 (fixture)
from tests.test_worktrees import entry, env, git, register, repo, wt_folder, wtf  # noqa: E402,F401 (fixtures)
from waterrise import service  # noqa: E402


def test_the_pages_show_the_plan_an_agent_is_on(page):
    repo, e = page
    card = lambda: next(i for i in service.repo_view(e)["items"] if i.get("id") == "p-4k7x2m")  # noqa: E731
    assert "working" not in card()
    assert service.item_view(e, "p-4k7x2m")["working"] is None
    working.touch(repo, "p-4k7x2m", "waiting")
    assert card()["working"]["state"] == "waiting"
    assert service.item_view(e, "p-4k7x2m")["working"]["state"] == "waiting"
