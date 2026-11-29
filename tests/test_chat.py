"""The chat beside a plan: whole-plan comments, answered with `waterrise reply`
(p-pw7ft8 s7-3, decision `chat`)."""

import json

from tests.test_planning import run
from tests.test_planning_service import put, repo, server, state  # noqa: F401 (fixtures)
from waterrise import client
from waterrise import mcp as workplan
from waterrise.mcp import server as mcp_server


def send(port, text):
    status, body = client.call(port, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": text})
    assert status == 200
    return body["id"]


def agent_work(repo, capsys):
    capsys.readouterr()
    run(repo, "status", "p-4k7x2m", "--json")
    return [x for x in json.loads(capsys.readouterr().out)[0]["for_agent"] if x["what"] == "comment"]


def test_a_message_is_work_until_it_is_answered(server, repo, capsys):
    cid = send(server, "Please split s1-1 in two.")
    assert [x["local"] for x in agent_work(repo, capsys)] == [cid]
    assert run(repo, "reply", "p-4k7x2m", cid, "Will do:", "s1-1a", "and", "s1-1b.") == 0
    assert agent_work(repo, capsys) == [], "answered: it waits on the user now"
    _, item = client.call(server, "GET", "/api/r/demo/item/p-4k7x2m")
    c = next(c for c in item["answers"]["comments"] if c["id"] == cid)
    assert c["replies"][0]["text"] == "Will do: s1-1a and s1-1b." and c["replies"][0]["by"] == "agent"
    assert not c.get("resolved"), "a reply does not mark it handled"
    assert run(repo, "resolve", "p-4k7x2m", cid, "--note", "split as asked") == 0
    _, item = client.call(server, "GET", "/api/r/demo/item/p-4k7x2m")
    c = next(c for c in item["answers"]["comments"] if c["id"] == cid)
    assert not c.get("resolved"), "only the user resolves a thread"
    assert c["replies"][-1] == {"by": "agent", "text": "split as asked", "at": c["replies"][-1]["at"], "done": True}
    assert agent_work(repo, capsys) == []


def reply(port, cid, text):
    status, body = client.call(port, "POST", f"/api/r/demo/comment/p-4k7x2m/{cid}", {"text": text})
    assert status == 200, body
    return body


def test_a_thread_goes_back_and_forth_until_the_user_resolves_it(server, repo, capsys):
    cid = send(server, "Rename the plan.")
    run(repo, "reply", "p-4k7x2m", cid, "To what?")
    assert agent_work(repo, capsys) == []
    assert reply(server, cid, "To Watching.")["waits_on"] == "agent"
    work = agent_work(repo, capsys)
    assert [x["local"] for x in work] == [cid] and "now: To Watching." in work[0]["text"]
    run(repo, "resolve", "p-4k7x2m", cid, "--note", "renamed")
    status, body = client.call(server, "PUT", f"/api/r/demo/comment/p-4k7x2m/{cid}", {"resolved": True})
    assert status == 200 and body["resolved"] is True and body["waits_on"] is None
    _, item = client.call(server, "GET", "/api/r/demo/item/p-4k7x2m")
    c = next(c for c in item["answers"]["comments"] if c["id"] == cid)
    assert [m["by"] for m in c["replies"]] == ["agent", "user", "agent"] and c["resolved"]["by"] == "user"
    # A reply reopens it, and it is the agent's again.
    reply(server, cid, "One more thing.")
    assert [x["local"] for x in agent_work(repo, capsys)] == [cid]
    # The repository's view carries the threads, for the extension.
    _, r = client.call(server, "GET", "/api/r/demo")
    t = next(i for i in r["items"] if i["id"] == "p-4k7x2m")["threads"][0]
    assert t["id"] == cid and t["waits_on"] == "agent" and t["count"] == 5 and len(t["replies"]) == 4


def test_a_thread_refuses_what_it_cannot_take(server, repo):
    cid = send(server, "hi")
    assert client.call(server, "POST", "/api/r/demo/comment/p-4k7x2m/c99", {"text": "x"})[0] == 404
    assert client.call(server, "POST", f"/api/r/demo/comment/p-4k7x2m/{cid}", {"text": " "})[0] == 400
    assert client.call(server, "PUT", f"/api/r/demo/comment/p-4k7x2m/{cid}", {"resolved": "yes"})[0] == 400


def test_old_comments_are_resolved_threads_when_they_were_answered(tmp_path):
    from waterrise import answers

    path = tmp_path / "p-4k7x2m.json"
    path.write_text(json.dumps({"format": 1, "item": "p-4k7x2m", "comments": [
        {"id": "c1", "on": "", "text": "answered", "at": "a", "replies": [{"text": "ok", "at": "b", "by": "agent"}]},
        {"id": "c2", "on": "s1", "text": "handled", "at": "a", "resolved": {"at": "c", "note": "did it"}},
        {"id": "c3", "on": "", "text": "untouched", "at": "a"},
    ]}), encoding="utf-8")
    c1, c2, c3 = answers.read(path)["comments"]
    assert c1["resolved"] == {"at": "b", "by": "migrated"}
    assert c2["resolved"]["by"] == "migrated" and c2["replies"] == [{"by": "agent", "text": "did it", "at": "c", "done": True}]
    assert not c3.get("resolved") and answers.waits_on(c3) == "agent"
    # Written in the new form on the next change, and read the same again.
    answers.update(path, "p-4k7x2m", lambda d: None)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["threads"] == 2 and data["comments"][1]["replies"][0]["done"] is True
    assert answers.read(path)["comments"] == data["comments"]


def test_reply_refuses_an_unknown_comment_and_empty_text(server, repo, capsys):
    assert run(repo, "reply", "p-4k7x2m", "c99", "hello") == 1
    cid = send(server, "hi")
    assert run(repo, "reply", "p-4k7x2m", cid, " ") == 1


def test_wait_for_plan_returns_a_message_at_once(server, repo, monkeypatch):
    # the real status of the fixture's plan, through the command, as the MCP tools read it
    plan = workplan.Plan(repo=repo, id="p-4k7x2m")
    monkeypatch.setattr(workplan, "resolve", lambda spec, cwd=None: plan)
    monkeypatch.setattr(workplan, "page_url", lambda p: None)
    before = workplan.status(plan)
    send(server, "Add a step for backups.")
    after = workplan.status(plan)
    assert workplan.assess(after).verdict == "work"
    assert any("Add a step for backups." in a for a in workplan.assess(after).agent)
    assert workplan.assess(before).verdict == "waiting"
    out = workplan.tool_wait("p-4k7x2m", None, 1, poll=0.01)
    assert out.startswith("NOT WAITING") and "Add a step for backups." in out, out


def test_the_prompt_says_to_answer_every_chat_message():
    text = mcp_server.prompt_text("p-abc123")
    assert "waterrise reply" in text and "chat beside it" in text
