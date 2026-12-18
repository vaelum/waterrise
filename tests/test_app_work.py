"""Agents on app comments (p-waaxaw s5-1): status and plan_status name the
app's brief and its comments, the prompts say how to work one, and an agent
waiting on an app lights the client's dot."""

import json

from tests.test_app_routes import bearer, repo, req, server, state, two  # noqa: F401 (fixtures)
from tests.test_planning import run
from waterrise import mcp as workplan
from waterrise.mcp import server as prompts


def _setup(repo, a, monkeypatch, capsys):
    toml = next((repo / "planning" / "apps").glob("one.toml"))
    toml.write_text(toml.read_text(encoding="utf-8").replace(
        "What an agent working these comments should know", "Views live in src/views; run npm test.\nWhat"),
        encoding="utf-8")
    plan = workplan.Plan(repo=repo, id=a)

    def status(_):
        capsys.readouterr()
        run(repo, "status", a, "--json")
        return json.loads(capsys.readouterr().out)[0]

    monkeypatch.setattr(workplan, "resolve", lambda spec, cwd=None: plan)
    monkeypatch.setattr(workplan, "status", status)
    monkeypatch.setattr(workplan, "page_url", lambda p: None)
    return status


def test_plan_status_on_an_app_gives_its_brief_and_the_comment_by_its_source(server, repo, two, monkeypatch,
                                                                             capsys):
    a, _ = two
    status = _setup(repo, a, monkeypatch, capsys)
    anchor = {"selector": "#x", "text": "Mounted", "tag": "p", "src": "src/views/Here.tsx:4:7"}
    assert req(server, "POST", f"/app/demo/{a}/comments", {"text": "too faint", "anchor": anchor}, bearer(a))[0] == 200
    st = status(None)
    assert st["app"]["urls"] == ["http://localhost:1420"] and st["app"]["source_root"] == "."
    assert st["app"]["max_agents"] == 4
    assert st["app"]["instructions"].startswith("Views live in src/views; run npm test.")
    out = workplan.tool_status(a, None)
    assert out.startswith("WORK")
    assert "app: runs at http://localhost:1420; the paths in its comments are from . in the main checkout" in out
    assert "the app's instructions:\n  Views live in src/views; run npm test." in out
    assert f'app-comment {a} c1: src/views/Here.tsx:4:7 <p> "Mounted": too faint' in out


def test_the_prompts_say_how_to_work_an_app_comment():
    rules = prompts.comment_rules("a-abc123")
    for words in ("`app-comment <a-id> <c…>`", "`waterrise claim <a-id> <c…>`", "`waterrise show <a-id> <c…>`",
                  "`waterrise lease <a-id> <c…> FILE…`",
                  "`source_root`", "instructions", "--wontfix"):
        assert words in rules
    assert prompts.comment_rules("p-abc123") in prompts.prompt_text("p-abc123")
    serial = prompts.comments_prompt_text("a-abc123 --serial")
    assert rules in serial and "an app's source" in serial and "coordinator" not in serial


def test_an_apps_comments_get_a_coordinator_and_an_agent_per_thread():
    text = prompts.comments_prompt_text("demo:a-abc123")
    assert text.startswith("Work the comments on the running app `demo:a-abc123` as their coordinator")
    for words in ("`app_run`", "`app_watch`", "Agent tool", "`ui-a-abc123-<c…>`", "max_agents", "SendMessage",
                  "--take", "`check` command", "NOTHING YET"):
        assert words in text, words
    # It carries the thread agent's prompt, which is an MCP prompt of its own.
    assert prompts.thread_prompt_text("demo:a-abc123", "<c…>") in text
    one = prompts.thread_prompt_text("a-abc123", "c3")
    for words in ("You are `ui-a-abc123-c3`", "waterrise claim a-abc123 c3 --agent ui-a-abc123-c3",
                  "waterrise lease a-abc123 c3 FILE… --agent ui-a-abc123-c3", "`app_restart`", "`app_look` c3",
                  "git commit -- FILE…", "--wontfix", "End your turn"):
        assert words in one, words
    # A plan, note or report keeps the one-agent loop.
    assert "coordinator" not in prompts.comments_prompt_text("h-abc123")
    assert prompts.is_app("planning/apps/web.toml") and not prompts.is_app("p-abc123")


def test_work_app_thread_is_served_and_printed():
    import subprocess
    import sys
    from pathlib import Path
    srv = Path(prompts.__file__)
    out = subprocess.run([sys.executable, str(srv), "--prompt", "work_app_thread", "a-abc123", "c3"],
                         capture_output=True, text=True, encoding="utf-8", check=True, stdin=subprocess.DEVNULL)
    assert out.stdout == prompts.thread_prompt_text("a-abc123", "c3")
    msgs = []
    server = prompts.Server(out=type("W", (), {"write": lambda s, x: msgs.append(x), "flush": lambda s: None})())
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "prompts/get",
                   "params": {"name": "work_app_thread", "arguments": {"item": "a-abc123", "thread": "c3"}}})
    assert json.loads(msgs[-1])["result"]["messages"][0]["content"]["text"] == out.stdout


def test_an_agent_waiting_on_the_apps_comments_lights_the_dot(server, repo, two, monkeypatch, capsys):
    a, _ = two
    _setup(repo, a, monkeypatch, capsys)

    def listening():
        return req(server, "GET", f"/app/demo/{a}/listening", None, bearer(a))[1]["listening"]

    assert listening() is False
    assert req(server, "POST", f"/app/demo/{a}/comments", {"text": "x"}, bearer(a))[0] == 200
    assert workplan.tool_wait(a, None, 0, only="comments").startswith("NOT WAITING")
    assert listening() is False                            # a comment waits: the agent is working
    assert run(repo, "resolve", a, "c1", "--note", "done") == 0
    out = workplan.tool_wait(a, None, 0, only="comments", poll=0)
    assert out.startswith("NOTHING YET")
    assert listening() is True


def test_app_look_over_stdio_returns_the_picture_as_image_content(monkeypatch):
    from waterrise.mcp import server as srv_mod
    monkeypatch.setattr(workplan, "tool_look", lambda item, comment, cwd=None: ("a-abc123 c1, as …", b"\x89PNGx"))
    msgs = []
    srv = srv_mod.Server(out=type("W", (), {"write": lambda s, x: msgs.append(x), "flush": lambda s: None})())
    srv.call(1, {"name": "app_look", "arguments": {"item": "a-abc123", "comment": "c1"}}, __import__("threading").Event())
    content = json.loads(msgs[-1])["result"]["content"]
    assert content[0] == {"type": "text", "text": "a-abc123 c1, as …"}
    assert content[1] == {"type": "image", "data": "iVBOR3g=", "mimeType": "image/png"}


def test_app_look_is_for_app_items_only(repo, monkeypatch):
    monkeypatch.setattr(workplan, "resolve", lambda spec, cwd=None: workplan.Plan(repo=repo, id="p-4k7x2m"))
    import pytest
    with pytest.raises(workplan.PlanError, match="not an app"):
        workplan.tool_look("p-4k7x2m", "c1")
