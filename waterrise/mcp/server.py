#!/usr/bin/env python3
"""The waterrise MCP server: stdio, newline-delimited JSON-RPC 2.0.

    python3 waterrise/mcp/server.py

description's `agents install claude-code` registers it as `waterrise`, from
its waterrise submodule. In Claude Code it brings the prompts
`/mcp__waterrise__work_plan <plan>` and `/mcp__waterrise__work_comments <item>`
(more easily typed as the `/waterrise-work-plan <plan>` and
`/waterrise-work-comments <item>` skills, which inline the same text) and the tools
`plan_status` and `wait_for_plan`; see waterrise/mcp/__init__.py for what they
do. Run as a script, it finds the waterrise package two levels up, so it needs
nothing installed but the `waterrise` it calls.

Every tool call runs on its own thread, so a wait that blocks for minutes
leaves the server free to answer pings, list tools and take a cancellation.
"""

from __future__ import annotations

import json
import sys
import threading
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from waterrise import mcp as workplan  # noqa: E402  (needs the path above)

NAME = "waterrise"
VERSION = "1"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = """\
Works a plan (`planning/` in a repository, read by waterrise) to the end without the user \
coming back to the chat. `plan_status` says what is for you and what waits on the user; \
`wait_for_plan` blocks until the user acts in the planning page. Start with the \
`work_plan` prompt, or follow it: work, wait, work, until the plan is done."""

PLAN_ARG = {"type": "string",
            "description": "The plan (or, with only = comments, any item: report, note, review): its id "
                           "(p-xxxxxx), repo:id (e.g. myapp:p-32a9sd), or the path to its TOML file."}

ONLY_ARG = {"type": "string", "enum": ["comments"],
            "description": "\"comments\": only the comments that wait on you (on the item and, for a plan, "
                           "on its reports); steps, answers, ticks, approvals and moves are left out. "
                           "For the work_comments prompt."}

TOOLS = [
    {
        "name": "plan_status",
        "title": "Plan status",
        "description": "What a plan needs now: the steps, answers, comments and moves that are "
                       "for you, what waits on the user, and the plan's page. Reads `waterrise status`; "
                       "changes nothing.",
        "inputSchema": {"type": "object", "properties": {"plan": PLAN_ARG, "only": ONLY_ARG}, "required": ["plan"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "wait_for_plan",
        "title": "Wait for the user",
        "description": "Block until the user does something in the plan's page that you can act on (answers "
                       "a decision, approves or disapproves a gate or the plan, ticks a step, comments), "
                       "then return it. Returns at once if there is already work for you. After "
                       "`minutes` with nothing new it returns NOTHING YET: call it again. Use this "
                       "instead of ending your turn or asking the user in chat.",
        "inputSchema": {"type": "object", "properties": {
            "plan": PLAN_ARG,
            "minutes": {"type": "number", "minimum": 0, "maximum": workplan.MAX_WAIT_MINUTES,
                        "description": f"How long to block at most (default {workplan.DEFAULT_WAIT_MINUTES})."},
            "only": ONLY_ARG,
        }, "required": ["plan"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]

COMMENTS_PROMPT = {
    "name": "work_comments",
    "title": "Work an item's comments",
    "description": "Answer, apply and resolve the comments on a plan, report, note or review as the user "
                   "writes them in its page, without starting any of a plan's steps.",
    "arguments": [{"name": "item", "description": "The item: its id (p-…, h-…, n-…, r-…), repo:id, or the path "
                                                  "to its TOML file.", "required": True}],
}

PROMPT = {
    "name": "work_plan",
    "title": "Work a plan to the end",
    "description": "Work a plan continuously: do every step you can, then wait in the planning "
                   "page for the user's answers, approvals and comments, and carry on — no chat needed.",
    "arguments": [{"name": "plan", "description": PLAN_ARG["description"], "required": True}],
}


def comment_rules(item: str) -> str:
    """How to handle comments: one text for both prompts, so they never drift."""
    return f"""each is a thread, and yours while the user had the last word in it. \
Answer in it with `waterrise reply <id> <c…> TEXT` (what you will do, or a question back; \
add `--option A --option B` to ask a question the user answers with a click), change what it asks to change, \
and `waterrise resolve <id> <c…> --note` with what changed. Only the user closes a thread; \
if they write again, it is yours again. A comment on the whole plan is a message in the chat beside it. \
A comment on one of the plan's reports is listed as `report-comment <h-id> <c…>`: reply and resolve it \
with that report's id; to change a stored report, edit its HTML in `planning/reports/`, and a linked one, \
the file on disk the line names. Files the user attached to a message are listed with their paths: read \
them, they are part of what the user said. `{item}` is the item these comments are on"""


def comments_prompt_text(item: str) -> str:
    return f"""\
Work the comments on `{item}`, without the user having to come back to this conversation, and start none \
of its steps.

The user talks to you only through the item's page: comments, replies, and the chat beside a plan. You \
answer there too. So this is one loop:

1. Load the `waterrise-planning` skill and run `waterrise guide`. Run every planning command as \
`waterrise <command>` in the item's repository (`plan_status` names it). Follow the guide and the \
repository's own rules; this prompt changes none of them. Edit and commit the item's file and its answers \
where `plan_status` says they live, with `git -C <that checkout> commit -- <files>`.
2. Call `plan_status` with plan `{item}` and only `comments`.
3. For every comment it lists: {comment_rules(item)}.
   What you may change: the item's text (its why, sections, steps' text, a decision's wording and \
options, a note's sections, a review's findings), a report's HTML, a linked report's file on disk, and \
the files those name, as the comment asks. Commit each change. Run `waterrise check` after every edit \
of the item.
   What you never do here: set a step `active` or `done`, run a step's work, `waterrise gate`, \
`waterrise move`, resolve a decision, or write `planning/answers/`. A comment that asks for a step's \
work to be done gets a reply saying that is `/waterrise-work-plan`'s job; on a plan, you may turn it \
into a new step.
4. When nothing is left, call `wait_for_plan` with plan `{item}` and only `comments`.
   - NEW COMMENT: go back to 2.
   - NOTHING YET: call it again, at once, without writing anything. Do not end your turn because the \
user is quiet; waiting is the job.
   - ERROR: look at it, fix what is yours to fix, and wait again.
5. Stop only when the user tells you to stop, in a comment (the chat beside a plan) or here: answer \
that comment, resolve it, and say here what you changed, with commits.

Keep your output in this conversation short: one line per comment handled.
"""


def prompt_text(plan: str) -> str:
    return f"""\
Work the plan `{plan}` to the end, without the user having to come back to this conversation.

The user talks to you only through the plan's page (decisions, approvals, ticks, comments). \
You talk to the user only through the plan file. So this is one long loop:

1. Load the `waterrise-planning` skill and run `waterrise guide`. Run every planning command as \
`waterrise <command>` in the plan's repository (`plan_status` names it); in a butler \
project pinned to a calendar version (v2026.x), `python butler.py planning <command>` is the same command. \
Follow the guide and the repository's own rules throughout; this prompt changes none of them. \
If `plan_status` names a worktree, do the work and commit the code there. `plan_status` also says where \
the plan's file and its answers live: edit and commit them there, with `git -C <that checkout> commit -- <files>`, \
and try again if git's index is locked. They are in the repository's main checkout unless it names another. \
Protocols stay in the main checkout whatever you do.
2. Call the `plan_status` tool with plan `{plan}`.
3. If it says WORK, do all of it, in this order:
   - answers: act on each answered decision, then record `resolved`, `outcome`, `resolved_on`;
   - disapprovals: drop the step with the user's note as `reason`, or rewrite it (which asks again);
   - comments: {comment_rules(plan)};
   - ticked user steps: set them `done`;
   - ready steps: `state = "active"`, do the work, commit, `state = "done"` with `commit`, \
a `[[log]]` entry, `updated`, `waterrise check`. Keep the step's protocol as you go: \
`waterrise note <id> <step> TEXT` before its first command and whenever what you see changes your course, \
and every command that matters through `waterrise run <id> <step> -- COMMAND ...`, never a hand-built \
redirect; the user reads it at the step, live. A gated step only right after \
`waterrise gate <id> <step>` exits 0, with its line quoted; on a closed gate, never work around it;
   - folder moves with `waterrise move`.
   Commit as you go, as the repository's conventions say. Never write `planning/answers/`.
   Keep the page current: the user watches it live, and it shows only what is in the file. \
Write each change the moment it happens, never saved up for the end of a phase or of \
the session: `active` when you start a step, `done` with its `commit` and `[[log]]` \
entry as soon as it is finished and before you start the next, a ticked user step \
`done` as soon as you see it, a resolved decision or comment the same way, and \
`waterrise check` after every edit.
   Call `plan_status` again before you start each step: the user can pause the plan in its \
page at any time. If it says PAUSED, finish the step you are on (commit it and record it \
done), start nothing new, tell the user once that you have stopped, and call \
`wait_for_plan` until it says CONTINUED.
   Several agents: when two or more agent steps are ready, have no gate and touch different \
files, you may hand each to a subagent and work them at once. Set each `active` first. Tell \
each subagent the plan id and its step's title, `details` and `done_when`, the repository, \
the files it may change, and to keep the step's protocol with `waterrise note` and \
`waterrise run` for that step only; that it must not edit the plan file, anything in \
`planning/answers/`, or another step's protocol; and that it commits only its own files, \
by path (`git commit -- <files>`), and reports the commit. You alone write the plan file: \
when a subagent reports, check its work against `done_when`, then set the step `done` \
with its `commit` and a `[[log]]` entry. Keep gated steps, answers, comments, the chat and \
the page to yourself, and steps that touch the same files in order.
4. Anything you need from the user becomes part of the plan, never a question in this conversation: a new \
`[[decision]]` placed in the `needs` of the steps it holds up, a `gate = true` on a risky \
step, a user step for what only the user can do. If a step cannot go on for a reason \
outside the plan, set it `blocked` with a `reason` and add what would unblock it.
5. When `plan_status` says WAITING, tell the user once, briefly, what you need and give the \
page URL (send a push notification too if you have a tool for it). Then call \
`wait_for_plan` with plan `{plan}`.
   - USER ACTED, CONTINUED or CHANGED: go back to 2.
   - PAUSED: start nothing new, and call `wait_for_plan` again.
   - NOTHING YET: call `wait_for_plan` again, at once, without writing anything. Do not \
end your turn because the user is quiet; waiting is the job.
   - ERROR: look at it, fix what is yours to fix, and wait again.
6. Stop only when the plan is DONE (summarise what was done, with commits), or the user tells \
you to stop in a comment or here.

Keep your output in this conversation short: one line per finished step or handled answer. The detail \
belongs in the plan's log.
"""


# --------------------------------------------------------------------------- #
# the protocol
# --------------------------------------------------------------------------- #


class Server:
    def __init__(self, out=sys.stdout, cwd: Path | None = None):
        self.out = out
        self.cwd = cwd or Path.cwd()
        self.lock = threading.Lock()
        self.cancelled: dict = {}       # request id -> threading.Event

    def send(self, msg: dict) -> None:
        line = json.dumps(msg, ensure_ascii=False)
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def reply(self, rid, result=None, error=None) -> None:
        msg = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    def handle(self, msg: dict) -> None:
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method is None:
            return                      # a response to something we never ask
        if method == "notifications/cancelled":
            ev = self.cancelled.get(params.get("requestId"))
            if ev is not None:
                ev.set()
            return
        if rid is None:
            return                      # any other notification: nothing to do
        if method == "initialize":
            asked = params.get("protocolVersion")
            self.reply(rid, {
                "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}, "prompts": {}},
                "serverInfo": {"name": NAME, "version": VERSION},
                "instructions": INSTRUCTIONS,
            })
        elif method == "ping":
            self.reply(rid, {})
        elif method == "tools/list":
            self.reply(rid, {"tools": TOOLS})
        elif method == "prompts/list":
            self.reply(rid, {"prompts": [PROMPT, COMMENTS_PROMPT]})
        elif method == "prompts/get":
            name, args = params.get("name"), params.get("arguments") or {}
            if name == PROMPT["name"]:
                desc, text = PROMPT["description"], prompt_text(args.get("plan", ""))
            elif name == COMMENTS_PROMPT["name"]:
                desc, text = COMMENTS_PROMPT["description"], comments_prompt_text(args.get("item", ""))
            else:
                self.reply(rid, error={"code": -32602, "message": f"no prompt {name!r}"})
                return
            self.reply(rid, {"description": desc, "messages": [
                {"role": "user", "content": {"type": "text", "text": text}}]})
        elif method == "tools/call":
            ev = threading.Event()
            self.cancelled[rid] = ev
            threading.Thread(target=self.call, args=(rid, params, ev), daemon=True).start()
        else:
            self.reply(rid, error={"code": -32601, "message": f"unknown method {method}"})

    def call(self, rid, params: dict, ev: threading.Event) -> None:
        name, args = params.get("name"), params.get("arguments") or {}
        token = (params.get("_meta") or {}).get("progressToken")

        def progress(done: float, total: float) -> None:
            if token is not None:
                self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": token, "progress": round(done),
                                      "total": round(total), "message": "waiting on the user"}})
        try:
            only = args.get("only") if args.get("only") == "comments" else None
            if name == "plan_status":
                text = workplan.tool_status(args.get("plan", ""), self.cwd, only=only)
            elif name == "wait_for_plan":
                text = workplan.tool_wait(args.get("plan", ""), self.cwd, args.get("minutes"),
                                          cancelled=ev.is_set, progress=progress, only=only)
            else:
                self.reply(rid, error={"code": -32602, "message": f"unknown tool {name!r}"})
                return
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except workplan.PlanError as e:
            result = {"content": [{"type": "text", "text": f"ERROR: {e}"}], "isError": True}
        except Exception:                # noqa: BLE001 — the agent should see it, not lose the server
            result = {"content": [{"type": "text", "text": "ERROR:\n" + traceback.format_exc()}],
                      "isError": True}
        finally:
            self.cancelled.pop(rid, None)
        if not ev.is_set():
            self.reply(rid, result)

    def serve(self, inp=sys.stdin) -> None:
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self.send({"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32700, "message": "parse error"}})
                continue
            for m in msg if isinstance(msg, list) else [msg]:
                self.handle(m)


def utf8_stdio() -> None:
    """JSON-RPC over stdio is UTF-8, whatever the console's code page: before
    Python 3.15, Windows' stdio is cp1252 by default, and a reply with an em
    dash reached the client as a byte it could not decode (2026-10-20, in the
    Windows VM). Newlines stay \\n: one message per line, no CR."""
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n" if stream is sys.stdout else None)


if __name__ == "__main__":
    utf8_stdio()
    # `--prompt <plan>` prints the prompt instead of serving, for the
    # `/waterrise-work-plan` skill (skills/waterrise-work-plan), which inlines it;
    # `--prompt work_comments <item>` the other one, for /waterrise-work-comments.
    if len(sys.argv) == 3 and sys.argv[1] == "--prompt":
        sys.stdout.write(prompt_text(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == "--prompt" and sys.argv[2] in (PROMPT["name"], COMMENTS_PROMPT["name"]):
        sys.stdout.write((prompt_text if sys.argv[2] == PROMPT["name"] else comments_prompt_text)(sys.argv[3]))
    else:
        Server().serve()
