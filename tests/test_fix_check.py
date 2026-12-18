"""The fix_check prompt and /waterrise-fix-check (p-waaxaw s9-2): plan the
fixes for a project's check findings, show the plan, then work it."""

import io
import json
import subprocess

from tests.test_workplan import BARE, REPO
from waterrise.mcp import server


def _get(name, args):
    out = io.StringIO()
    srv = server.Server(out=out)
    srv.handle({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
    srv.handle({"jsonrpc": "2.0", "id": 2, "method": "prompts/get", "params": {"name": name, "arguments": args}})
    msgs = [json.loads(x) for x in out.getvalue().splitlines()]
    return msgs[0]["result"]["prompts"], msgs[1]["result"]


def test_the_server_lists_and_gives_fix_check():
    prompts, got = _get("fix_check", {"project": "demo"})
    fix = next(p for p in prompts if p["name"] == "fix_check")
    assert fix["arguments"] == [{"name": "project", "description": fix["arguments"][0]["description"], "required": True}]
    assert got["messages"][0]["content"]["text"] == server.fix_prompt_text("demo")


def test_it_plans_first_and_works_only_after_approval():
    text = server.fix_prompt_text("demo")
    plan, work = text.split("Work the plan `<plan>` to the end", 1)
    # It finds the project, runs check, and writes a draft plan before anything else.
    for must in ("`waterrise projects list --json`", "`waterrise check --json`",
                 '`waterrise new plan fix-check-findings` (in `draft/`), titled "Fix check findings"', "changing nothing else",
                 "an agent step", "a user step", "exact instructions", "`wait_for_plan`",
                 "never a step that fixes a finding by turning its check off", "`planning/answers/`",
                 "`plan_approval = false`", "`gate = true`"):
        assert must in plan, must
    # Then the work_plan loop, word for word, for the new plan.
    assert "Work the plan `<plan>` to the end" + work == server.prompt_text("<plan>")


def test_the_skill_inlines_the_servers_prompt():
    skill = (REPO / "skills" / "waterrise-fix-check" / "SKILL.md").read_text(encoding="utf-8")
    assert "name: waterrise-fix-check" in skill and "argument-hint: <project>" in skill
    assert '"${CLAUDE_SKILL_DIR}/../../waterrise/mcp/server.py" --prompt fix_check "$ARGUMENTS"' in skill
    out = subprocess.run([BARE, "-I", str(REPO / "waterrise" / "mcp" / "server.py"), "--prompt", "fix_check", "my-app"],
                         capture_output=True, text=True, timeout=30, check=True, encoding="utf-8",
                         stdin=subprocess.DEVNULL)
    assert out.stdout == server.fix_prompt_text("my-app")
