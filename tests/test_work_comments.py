"""The work_comments prompt and /waterrise-work-comments (p-ztka5f s3-2):
comments on an item, and on a plan's reports, worked without its steps."""

import json
import subprocess

from tests.test_planning import run
from tests.test_planning_service import req
from tests.test_linked_serving import linked  # noqa: F401  (fixture)
from tests.test_reports import new_report, proj, served  # noqa: F401  (fixtures)
from tests.test_workplan import BARE, REPO, Clock, _status, _step, fake  # noqa: F401  (fixture)
from waterrise import mcp as workplan
from waterrise.mcp import server


def test_only_comments_count():
    st = _status(folder="in-progress", for_agent=[("answer", "how", "How?"), ("comment", "c1", "shorter?"),
                                                  ("report-comment", "h-abc123 c2", "on the report 'R': bigger")],
                 open_steps=[_step("s1-1")])
    a = workplan.assess_comments(st)
    assert a.verdict == "work"
    assert a.agent == ["comment c1: shorter?", "report-comment h-abc123 c2: on the report 'R': bigger"]
    # A ready step, an answer, a pause, done/: nothing for this prompt.
    quiet = _status(folder="done", for_agent=[("answer", "how", "How?")], open_steps=[_step("s1-1")])
    quiet["paused"] = {"at": "now"}
    assert workplan.assess_comments(quiet).verdict == "waiting"


def test_the_comments_wait_ignores_everything_but_a_comment(fake):  # noqa: F811
    ticked = _status(for_agent=[("tick", "s2-1", "done in the page")])
    fake += [_status(), ticked, ticked, _status(for_agent=[("comment", "c3", "and this?")])]
    clock = Clock()
    out = workplan.tool_wait("p-abc123", None, 5, clock=clock, sleep=clock.sleep, poll=10, only="comments")
    assert out.startswith("NEW COMMENT") and "comment c3: and this?" in out
    assert clock.t == 30
    fake.clear()
    fake += [_status(for_agent=[("comment", "c1", "x")])]
    assert workplan.tool_wait("p-abc123", None, 5, clock=clock, sleep=clock.sleep, only="comments").startswith(
        "NOT WAITING")
    fake.clear()
    fake += [_status(for_agent=[("answer", "how", "How?")])]
    clock = Clock()
    out = workplan.tool_wait("p-abc123", None, 1, clock=clock, sleep=clock.sleep, poll=15, only="comments")
    assert out.startswith("NOTHING YET")


def test_both_prompts_share_the_comment_rules():
    rules = server.comment_rules("p-abc123")
    assert rules in server.prompt_text("p-abc123")
    text = server.comments_prompt_text("h-abc123")
    assert server.comment_rules("h-abc123") in text
    assert "only `comments`" in text and "never" in text and "set a step `active`" in text
    msgs = []
    srv = server.Server(out=type("W", (), {"write": lambda s, x: msgs.append(x), "flush": lambda s: None})())
    srv.handle({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
    assert [p["name"] for p in json.loads(msgs[-1])["result"]["prompts"]] == ["work_plan", "work_comments", "work_app_thread", "fix_check"]
    srv.handle({"jsonrpc": "2.0", "id": 2, "method": "prompts/get",
                "params": {"name": "work_comments", "arguments": {"item": "h-abc123"}}})
    assert json.loads(msgs[-1])["result"]["messages"][0]["content"]["text"] == text
    srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = json.loads(msgs[-1])["result"]["tools"]
    waits = [t for t in tools if t["name"] in ("plan_status", "wait_for_plan")]
    assert len(waits) == 2 and all(t["inputSchema"]["properties"]["only"]["enum"] == ["comments"] for t in waits)


def test_the_work_comments_skill_inlines_the_servers_prompt():
    skill = (REPO / "skills" / "waterrise-work-comments" / "SKILL.md").read_text(encoding="utf-8")
    assert "name: waterrise-work-comments" in skill
    assert '"${CLAUDE_SKILL_DIR}/../../waterrise/mcp/server.py" --prompt work_comments "$ARGUMENTS"' in skill
    out = subprocess.run([BARE, "-I", str(REPO / "waterrise" / "mcp" / "server.py"), "--prompt", "work_comments",
                          "cac:h-zha4jf"], capture_output=True, text=True, timeout=30, check=True, encoding="utf-8")
    assert out.stdout == server.comments_prompt_text("cac:h-zha4jf")


def test_a_plans_status_lists_the_comments_on_its_reports(proj, served, capsys):  # noqa: F811
    toml, doc, rid = new_report(proj)
    toml.write_text(toml.read_text(encoding="utf-8").replace("title = ", 'about = "p-4k7x2m"\ntitle = ', 1),
                    encoding="utf-8")
    assert req(served, "POST", f"/api/r/demo/comment/{rid}", {"on": "", "text": "a bigger chart"})[0] == 200
    capsys.readouterr()
    run(proj, "status", "p-4k7x2m", "--json")
    work = json.loads(capsys.readouterr().out)[0]["for_agent"]
    hit = [w for w in work if w["what"] == "report-comment"]
    assert len(hit) == 1 and hit[0]["local"] == f"{rid} c1" and "a bigger chart" in hit[0]["text"]
    assert "[file: " in hit[0]["text"]
    assert workplan.assess_comments({"for_agent": work}).verdict == "work"
    run(proj, "status", "p-4k7x2m")
    assert f"report-comment {rid} c1" in capsys.readouterr().out


def test_work_plan_gets_the_comments_on_its_linked_reports(linked, served, capsys, monkeypatch):  # noqa: F811
    proj, rid = linked
    assert req(served, "POST", f"/api/r/demo/comment/{rid}", {"on": "", "text": "the heading is too small"})[0] == 200
    capsys.readouterr()
    run(proj, "status", "p-4k7x2m", "--json")
    st = json.loads(capsys.readouterr().out)[0]
    plan = workplan.Plan(repo=proj, id="p-4k7x2m")
    monkeypatch.setattr(workplan, "resolve", lambda spec, cwd=None: plan)
    monkeypatch.setattr(workplan, "status", lambda p: st)
    monkeypatch.setattr(workplan, "page_url", lambda p: None)
    out = workplan.tool_status("p-4k7x2m", None)
    path = str((proj / "bench" / "out.html").resolve())
    assert out.startswith("WORK")
    assert f"report-comment {rid} c1: on the report" in out and f"[linked file: {path}]" in out
    # And work_plan's prompt says how to answer one: with the report's id, by editing that file.
    assert "`report-comment <h-id> <c…>`" in server.prompt_text("p-4k7x2m")
