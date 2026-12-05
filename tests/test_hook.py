"""Claude Code's PostToolUse hook: what the user did in a plan's page reaches
the agent working it between two tool calls (waterrise/hook.py; amos, 2026-12-05)."""

import io
import json
import os
import subprocess
import sys

import pytest

from waterrise import hook, working
from waterrise import mcp as workplan


def comment(local, text):
    return {"what": "comment", "local": local, "text": text}


class Page:
    """What `status` and `stamp` say: the test sets them."""
    def __init__(self):
        self.for_agent, self.version, self.asked = [], 0, 0

    def status(self, plan):
        self.asked += 1
        return {"file": "todo/x.toml", "for_agent": list(self.for_agent)}

    def stamp(self, plan, st):
        return [["answers", self.version]]


def tell(page, session="s1", cwd="/nowhere"):
    return hook.news({"session_id": session, "cwd": str(cwd)}, status=page.status, stamp=page.stamp)


def test_nothing_worked_says_nothing_and_asks_nothing(tmp_path):
    page = Page()
    assert tell(page) is None and page.asked == 0


def test_a_comment_written_while_the_agent_works_is_told_once(tmp_path):
    page = Page()
    working.touch(tmp_path, "p-abc123", "working", [])
    # On Windows no ancestor is known, and the session's folder decides: it is in the plan's.
    assert tell(page, cwd=tmp_path) is None         # nothing for the agent yet
    page.for_agent, page.version = [comment("c1", "Why this way?")], 1
    said = tell(page, cwd=tmp_path)
    assert "p-abc123" in said and "comment c1: Why this way?" in said and "plan_status" in said
    assert tell(page, cwd=tmp_path) is None         # nothing changed: no status either
    asked = page.asked
    page.version = 2                                # the files changed, nothing new for it
    assert tell(page, cwd=tmp_path) is None and page.asked == asked + 1


def test_what_a_tool_showed_the_agent_is_not_told_again(tmp_path):
    page = Page()
    page.for_agent, page.version = [comment("c1", "Seen")], 1
    working.touch(tmp_path, "p-abc123", "working", workplan.shown_keys({"for_agent": page.for_agent}))
    assert tell(page) is None


def test_a_waiting_agent_hears_it_from_its_wait(tmp_path):
    page = Page()
    page.for_agent, page.version = [comment("c1", "Hi")], 1
    working.touch(tmp_path, "p-abc123", "waiting", [])
    assert tell(page) is None and page.asked == 0


@pytest.mark.skipif(os.name == "nt", reason="no process ancestry on Windows: the project decides (below)")
def test_another_sessions_plan_is_not_this_ones(tmp_path):
    page = Page()
    page.for_agent, page.version = [comment("c1", "Hi")], 1
    f = working.folder() / "4242.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"pid": 4242, "parent": -5, "plans": [
        {"repo": str(tmp_path), "id": "p-abc123", "state": "working", "at": 9e12, "shown": []}]}), encoding="utf-8")
    working.touch(tmp_path / "other", "p-zzz999", "working", [])   # this process: holds its lock
    # 4242's lock is not held: it is gone anyway; hold one for it to be "alive".
    from waterrise import lock
    held = lock.acquire(working.folder() / "4242.lock")
    try:
        said = tell(page)
    finally:
        lock.release(held)
    # This session's own plan is told; the other session's is not.
    assert "p-zzz999" in said and "p-abc123" not in said


def test_the_hook_prints_claude_codes_json_and_never_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "news", lambda event: "waterrise: hello")
    out = io.StringIO()
    assert hook.run("PostToolUse", io.StringIO('{"session_id": "s"}'), out) == 0
    assert json.loads(out.getvalue()) == {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                                 "additionalContext": "waterrise: hello"}}
    monkeypatch.setattr(hook, "news", lambda event: 1 / 0)
    out = io.StringIO()
    assert hook.run("PostToolUse", io.StringIO("{}"), out) == 0 and out.getvalue() == ""
    assert hook.run("PostToolUse", io.StringIO("not json"), out) == 0 and out.getvalue() == ""


def test_the_command_exits_0_whatever_it_is_given():
    for argv, stdin in ((["post-tool-use"], "garbage"), (["no-such-event"], "{}"), ([], "")):
        done = subprocess.run([sys.executable, "-m", "waterrise", "hook", *argv], input=stdin,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert (done.returncode, done.stdout) == (0, ""), done.stderr


def test_without_ancestors_the_sessions_folder_decides(tmp_path, monkeypatch):
    """Windows: no parent is known, so a plan is this session's when the
    session works in its project (or below it), and only then."""
    monkeypatch.setattr(hook, "_ancestors", lambda pid: set())
    page = Page()
    page.for_agent, page.version = [comment("c1", "Hi")], 1
    working.touch(tmp_path / "proj", "p-abc123", "working", [])
    assert tell(page, cwd=tmp_path / "elsewhere") is None
    said = tell(page, session="s2", cwd=tmp_path / "proj" / "sub")
    assert "p-abc123" in said
