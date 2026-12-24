#!/usr/bin/env python3
"""The waterrise MCP server: stdio, newline-delimited JSON-RPC 2.0.

    python3 waterrise/mcp/server.py

description's `agents install claude-code` registers it as `waterrise`, from
its waterrise submodule. In Claude Code it brings the prompts
`/mcp__waterrise__work_plan <plan>`, `/mcp__waterrise__work_comments <item>` and
`/mcp__waterrise__fix_check <project>` (more easily typed as the
`/waterrise-work-plan <plan>`, `/waterrise-work-comments <item>` and
`/waterrise-fix-check <project>` skills, which inline the same text) and the tools
`plan_status`, `wait_for_plan`, `app_look` and the app tools (`app_run`, `app_watch`,
`app_restart`, `app_stop`, `app_logs`, `app_send`); see waterrise/mcp/__init__.py for what they
do. Run as a script, it finds the waterrise package two levels up, so it needs
nothing installed but the `waterrise` it calls.

Every tool call runs on its own thread, so a wait that blocks for minutes
leaves the server free to answer pings, list tools and take a cancellation.
"""

from __future__ import annotations

import base64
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

APP_ITEM = {"type": "string", "description": "The app item: its id (a-xxxxxx), repo:id, or the path to its TOML file."}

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
    {
        "name": "app_look",
        "title": "Look at a comment's element in the running app",
        "description": "Ask the running app (an app item, a-…) for what a comment's element looks like now: "
                       "a fresh picture, its size and its styles, or NOT ON THE PAGE. Its window must be open "
                       "with the dev server running, else NOT OPEN after 10 s. Use it to check a change "
                       "before you resolve the comment. Changes nothing.",
        "inputSchema": {"type": "object", "properties": {
            "item": {"type": "string", "description": "The app item: its id (a-xxxxxx), repo:id, or the path to "
                                                      "its TOML file."},
            "comment": {"type": "string", "description": "The comment's id in the item, e.g. c3."},
        }, "required": ["item", "comment"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "app_run",
        "title": "Start the app",
        "description": "Start the app item's `run` command, supervised by the planning service, unless it runs. "
                       "Returns once its `ready` address answers, or with the end of its log if it exits first.",
        "inputSchema": {"type": "object", "properties": {"item": APP_ITEM}, "required": ["item"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "app_watch",
        "title": "Wait for something in the app",
        "description": "Block until something happens on the app item: a new thread or message from the user, "
                       "a restart asked or done, the app exiting, a message from another agent. The first call "
                       "starts from now. After `minutes` with nothing it returns NOTHING YET: call it again.",
        "inputSchema": {"type": "object", "properties": {
            "item": APP_ITEM,
            "minutes": {"type": "number", "minimum": 0, "maximum": workplan.MAX_WAIT_MINUTES,
                        "description": "How long to block at most (default 10)."},
            "since": {"type": "integer", "minimum": 0, "description": "Start after this event instead of where "
                                                                      "this server's last watch got to."},
        }, "required": ["item"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "app_stop",
        "title": "Stop the app",
        "description": "Stop the app, asking the user in its window first, as for a restart.",
        "inputSchema": {"type": "object", "properties": {
            "item": APP_ITEM, "reason": {"type": "string", "description": "Why: the user reads it."}},
            "required": ["item", "reason"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
    },
    {
        "name": "app_restart",
        "title": "Restart the app",
        "description": "Ask for a restart, when a change needs one (the item's restart_hints say which). With "
                       "build, the item's build commands run first, while the old app keeps running; a failed "
                       "build stops nothing and returns its log. The user is asked in the app (a 10 s "
                       "countdown). Requests from other agents meanwhile join the same restart. Blocks until it "
                       "is done and says how it went.",
        "inputSchema": {"type": "object", "properties": {
            "item": APP_ITEM,
            "reason": {"type": "string", "description": "Why, in a few words: the user reads it in the dialog."},
            "build": {"type": "boolean", "description": "Run the item's build commands first."},
            "thread": {"type": "string", "description": "The comment thread it is for (c3)."},
        }, "required": ["item", "reason"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "app_logs",
        "title": "The app's log",
        "description": "The end of the running app's output.",
        "inputSchema": {"type": "object", "properties": {
            "item": APP_ITEM, "lines": {"type": "integer", "minimum": 1, "maximum": 2000,
                                        "description": "How many lines (default 100)."}},
            "required": ["item"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "app_send",
        "title": "Message another agent",
        "description": "A message to the coordinator or to a thread's agent working this app's comments, "
                       "through the planning service: it arrives in their app_watch.",
        "inputSchema": {"type": "object", "properties": {
            "item": APP_ITEM,
            "to": {"type": "string", "description": "coordinator, or the agent's name (ui-<a-id>-<c…>)."},
            "text": {"type": "string"},
            "thread": {"type": "string", "description": "The thread it is about (c3)."},
            "from": {"type": "string", "description": "Your own name, when you are a thread's agent "
                                                    "(ui-<a-id>-<c…>); else this session's."},
        }, "required": ["item", "to", "text"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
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

THREAD_PROMPT = {
    "name": "work_app_thread",
    "title": "Work one thread of a running app",
    "description": "The prompt for one comment thread's agent on a running app: claim it, lease the files, "
                   "change them, restart if needed, reply or resolve. The coordinator of work_comments uses it.",
    "arguments": [{"name": "item", "description": "The app item (a-…).", "required": True},
                  {"name": "thread", "description": "The thread (c3).", "required": True}],
}

FIX_PROMPT = {
    "name": "fix_check",
    "title": "Fix a project's check findings",
    "description": "Plan the fixes for what `waterrise check` finds in a project, as a draft plan the user "
                   "approves in its page, then work that plan to the end.",
    "arguments": [{"name": "project", "description": "The project: its slug or name as the overview shows it, "
                                                     "or the path to its checkout.", "required": True}],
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
the file on disk the line names. A comment on a running app is listed as `app-comment <a-id> <c…>`, \
with the source line its element was written at first: `waterrise claim <a-id> <c…>` before you start, \
and leave it if someone else has it; `waterrise show <a-id> <c…>` gives the whole anchor and its picture; \
`waterrise lease <a-id> <c…> FILE…` the files before you change them (others share the checkout; \
if one is leased, wait or work another thread); change the source it names (paths from the app's `source_root`), as the app's instructions say; \
with the app open, the `app_look` tool shows the element as it is now; then reply and resolve with the \
app's id. One you should not do gets `waterrise resolve <a-id> <c…> --wontfix \
--note WHY`: the user confirms it. Files the user attached to a message are listed with their paths: read \
them, they are part of what the user said. `{item}` is the item these comments are on"""


APP_ID = __import__("re").compile(r"(^|:)a-[0-9a-z]{6}$")


def is_app(item: str) -> bool:
    """Whether `item` names an app item: its id, repo:id, or a file in planning/apps/."""
    item = item.strip()
    return bool(APP_ID.search(item)) or "/apps/" in item.replace("\\", "/")


def thread_prompt_text(item: str, thread: str) -> str:
    """One thread of a running app, for its own agent (p-waaxaw s7-3)."""
    name = f"ui-{item.rsplit(':', 1)[-1]}-{thread}"
    return f"""\
You are `{name}`, the agent for one comment thread, `{thread}`, on the running app `{item}`. Other agents work \
the app's other threads in the same checkout at the same time, and a coordinator hands out the threads. Run \
every planning command as `waterrise <command>` in the app's repository.

1. `waterrise claim {item} {thread} --agent {name}`. If another agent holds it, do nothing else: tell the \
coordinator with `app_send` (to `coordinator`, from `{name}`) and end your turn.
2. `waterrise show {item} {thread}`: the thread, its anchor with the source line its element was written at \
first, and its picture. `plan_status` with plan `{item}` and only `comments` gives the app's instructions and \
restart_hints; follow them.
3. Choose the files you will change and lease them first: `waterrise lease {item} {thread} FILE… --agent \
{name}`. If one is leased by another thread, `app_send` the coordinator which file and thread, and end your \
turn; it writes to you when the file is free.
4. Change them, and nothing else. The dev server picks most changes up by itself; when restart_hints say a \
change needs a restart, `app_restart` with a reason, the thread, and `build` if it needs one (a failed build \
stops nothing: fix it and ask again). With the app open, `app_look` {thread} shows the element as it is now. \
Do not run the whole test suite: the coordinator runs the checks once per batch; a quick check of your own \
file is fine. Commit only your files: `git commit -- FILE…`.
5. `waterrise reply {item} {thread} TEXT` with what you changed or a question (`--option` for one the user \
answers with a click), or `waterrise resolve {item} {thread} --note TEXT` when it is done; `--wontfix` with \
why, when it should not be done. Either releases your claim and leases.
6. End your turn. When the user writes again in your thread, or the coordinator sends you a check's failure in \
your files, the coordinator passes it to you: work it the same way, claiming and leasing again.
"""


def coordinator_prompt_text(item: str) -> str:
    """The comments of a running app, one agent per thread (p-waaxaw s7-3)."""
    a_id = item.rsplit(":", 1)[-1]
    template = thread_prompt_text(item, "<c…>")
    return f"""\
Work the comments on the running app `{item}` as their coordinator, without the user having to come back to \
this conversation. You change no code yourself: each thread gets an agent of its own, and you hand out the \
threads, pass on what the user writes, and run the checks.

1. Load the `waterrise-planning` skill and run `waterrise guide`. Run every planning command as \
`waterrise <command>` in the app's repository (`plan_status` names it). Follow the guide and the \
repository's own rules; this prompt changes none of them. Never write `planning/answers/`.
2. Call `plan_status` with plan `{item}` and only `comments`: the app's brief (where it runs, its \
instructions, max_agents, check, restart_hints) and the threads that wait on an agent.
3. `app_run` `{item}`. If it does not come up, read `app_logs`; when the cause is in the code, start an agent \
for it as for a thread, without a thread; else wait (step 5), the user sees the app is down.
4. For each thread that waits and has no agent: start one in the background with the Agent tool, named \
`ui-{a_id}-<c…>`, with the thread agent's prompt below, <c…> filled in. At most `max_agents` (default 4) at \
once; the rest wait, oldest first. A thread whose source line names a file another agent is working on goes to \
that agent instead, after its current one (SendMessage), so one file is never edited by two at once.
5. Call `app_watch` with item `{item}`, and act on what it returns:
   - the threads changed: `plan_status` with only `comments`. A new thread: step 4. The user wrote again in \
a thread: SendMessage it to `ui-{a_id}-<c…>`; if that agent is gone (a new session, a crash), start a new one \
with the same name and prompt, adding that it takes over the claim with `waterrise claim {item} <c…> --take`. \
A thread the user resolved: tell its agent to stop, and start the next waiting one.
   - a message to `coordinator`: act on it. A file leased by another thread: queue the thread behind that \
one and tell its agent you did. A rebuild asked for: `app_restart` with `build`.
   - the app exited: `app_logs`; give the error to the agent whose files are in it, then `app_run`.
   - restarts and messages between others: nothing to do.
   - STOP WORK: the user is stopping every agent on this machine. Do what it says, in its order, and end your turn.
   - when no agent is busy and files changed since the last check: run the app's `check` command in the main \
checkout, if it has one. On a failure send the output to the agents whose files are in it (or start one for it).
   - NOTHING YET: call `app_watch` again, at once. Do not end your turn because the user is quiet; waiting \
is the job.
6. Stop only when the user tells you to, in a comment on the app or here: tell the agents to stop, answer \
that comment, resolve it, and say here what was done, with the commits.

Keep your output in this conversation short: one line per thread started, passed on or finished.

The thread agent's prompt (also the MCP prompt `work_app_thread`):

{template}"""


def comments_prompt_text(item: str) -> str:
    # An app's comments get a coordinator and an agent per thread (p-waaxaw
    # s7-3); `--serial` after the item keeps one agent working them in turn.
    item = item.strip()
    serial = item.endswith("--serial")
    if serial:
        item = item[:-len("--serial")].strip()
    if is_app(item) and not serial:
        return coordinator_prompt_text(item)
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
options, a note's sections, a review's findings), a report's HTML, a linked report's file on disk, \
the files those name, and an app's source, as the comment asks. Commit each change. Run `waterrise check` after every edit \
of the item.
   What you never do here: set a step `active` or `done`, run a step's work, `waterrise gate`, \
`waterrise move`, resolve a decision, or write `planning/answers/`. A comment that asks for a step's \
work to be done gets a reply saying that is `/waterrise-work-plan`'s job; on a plan, you may turn it \
into a new step.
4. When nothing is left, call `wait_for_plan` with plan `{item}` and only `comments`.
   - NEW COMMENT: go back to 2.
   - NOTHING YET: call it again, at once, without writing anything. Do not end your turn because the \
user is quiet; waiting is the job.
   - STOP WORK: the user is stopping every agent on this machine. Do what it says, in its order, and end \
your turn.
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
   `plan_status` also names how the user wants the plan worked, when they set it in the page: `parallel agents: on` makes several agents (below) the way you work, not an option, for parts of one step too; `builds and tests: on a spawn VM` means every build and every test runs on a rented VM (load the `spawn-vm` skill) and none on this machine, where only you, your subagents, the edits and git stay. Tell each subagent the same.
   A step that is `active` when you start was begun by an earlier session: read its protocol and the newest `[[log]]` entry first, and go on from what they say.
   If a tool, or a note between two tool calls, says STOP WORK, the user is stopping every agent on this machine: do what it says, in its order, and end your turn. It is the one case besides 6 in which you do.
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


def fix_prompt_text(project: str) -> str:
    return f"""\
Fix what `waterrise check` finds in the project `{project}`: first plan it, changing nothing, and show the plan \
to the user; work it only once they approve it. The user talks to you only through the plan's page.

1. Load the `waterrise-planning` skill and run `waterrise guide`. Find the project's main checkout: \
`waterrise projects list --json` lists every project with its `slug`, `name` and `path`; `{project}` is one \
of those, or a path. Run every planning command there as `waterrise <command>`. Follow the guide and the \
repository's own rules throughout; this prompt changes none of them.
2. Run `waterrise check --json` there. Its findings at levels `error` and `warn` are the work; `info` lines \
are notes, not findings. If there are none, say so in one line and stop.
3. Plan, changing nothing else: `waterrise new plan fix-check-findings` (in `draft/`), titled \
"Fix check findings", with one step per finding, or per group of alike findings (the same message in several files is one step that names them all):
   - an agent step for what you can fix in the files: a title that is too long, an unknown or misspelt key, \
a missing `reason`, a broken `needs`. Its `details` name each file and line and say what the change will be \
(the new title, the key's right name). If the fix changes the text of an approved item, say so: the user's \
approval of this plan is their consent to that change;
   - a user step for what only the user can do: answer a decision, approve or disapprove, a file outside \
the repository, a choice between two fixes that changes what an item says. Its `details` are exact \
instructions: which page, which button, which file, what to write. Put a decision in the plan instead when \
the user only has to choose;
   - never a step that fixes a finding by turning its check off (a setting in `planning.toml`, a lower \
limit, deleting or moving an item to silence it), or by writing `planning/answers/`.
   If the project's `planning.toml` has `plan_approval = false`, the plan would leave `draft/` unasked: \
give its first step `gate = true`, and change nothing before `waterrise gate` on it exits 0.
   `waterrise check` must pass on the new plan itself. Commit it. Then `waterrise serve`, and tell the \
user once, briefly, that the plan waits on their approval, with the page URL.
4. Call `wait_for_plan` with the new plan's id until the user acts. Approved: carry on with 5. Comments: \
answer and apply them as below, and wait again. Disapproved, or told to stop: stop, and change nothing.
5. Now work the plan to the end, exactly as the `work_plan` prompt says; its text follows, with \
`<plan>` standing for the new plan's id. The user does their own steps in the page and ticks them. \
When it is DONE, run `waterrise check` once more and say in one line what is left, if anything, and why.

{prompt_text("<plan>")}"""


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
            self.reply(rid, {"prompts": [PROMPT, COMMENTS_PROMPT, THREAD_PROMPT, FIX_PROMPT]})
        elif method == "prompts/get":
            name, args = params.get("name"), params.get("arguments") or {}
            if name == PROMPT["name"]:
                desc, text = PROMPT["description"], prompt_text(args.get("plan", ""))
            elif name == COMMENTS_PROMPT["name"]:
                desc, text = COMMENTS_PROMPT["description"], comments_prompt_text(args.get("item", ""))
            elif name == THREAD_PROMPT["name"]:
                desc, text = THREAD_PROMPT["description"], thread_prompt_text(args.get("item", ""),
                                                                              args.get("thread", ""))
            elif name == FIX_PROMPT["name"]:
                desc, text = FIX_PROMPT["description"], fix_prompt_text(args.get("project", ""))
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
            image = None
            if name == "plan_status":
                text = workplan.tool_status(args.get("plan", ""), self.cwd, only=only)
            elif name == "app_look":
                text, image = workplan.tool_look(args.get("item", ""), args.get("comment", ""), self.cwd)
            elif name == "app_run":
                text = workplan.tool_app_run(args.get("item", ""), self.cwd)
            elif name == "app_watch":
                text = workplan.tool_app_watch(args.get("item", ""), args.get("minutes"), args.get("since"),
                                               self.cwd, cancelled=ev.is_set, progress=progress)
            elif name == "app_stop":
                text = workplan.tool_app_stop(args.get("item", ""), args.get("reason", ""), self.cwd)
            elif name == "app_restart":
                text = workplan.tool_app_restart(args.get("item", ""), args.get("reason", ""),
                                                 bool(args.get("build")), args.get("thread"), self.cwd)
            elif name == "app_logs":
                text = workplan.tool_app_logs(args.get("item", ""), args.get("lines"), self.cwd)
            elif name == "app_send":
                text = workplan.tool_app_send(args.get("item", ""), args.get("to", ""), args.get("text", ""),
                                              args.get("thread"), self.cwd, sender=args.get("from"))
            elif name == "wait_for_plan":
                text = workplan.tool_wait(args.get("plan", ""), self.cwd, args.get("minutes"),
                                          cancelled=ev.is_set, progress=progress, only=only)
            else:
                self.reply(rid, error={"code": -32602, "message": f"unknown tool {name!r}"})
                return
            content = [{"type": "text", "text": text}]
            if image:
                content.append({"type": "image", "data": base64.b64encode(image).decode("ascii"),
                                "mimeType": "image/png"})
            result = {"content": content, "isError": False}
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
    # `--prompt work_comments <item>` the other one, for /waterrise-work-comments,
    # and `--prompt fix_check <project>` /waterrise-fix-check's.
    if len(sys.argv) == 3 and sys.argv[1] == "--prompt":
        sys.stdout.write(prompt_text(sys.argv[2]))
    elif len(sys.argv) == 5 and sys.argv[1] == "--prompt" and sys.argv[2] == THREAD_PROMPT["name"]:
        sys.stdout.write(thread_prompt_text(sys.argv[3], sys.argv[4]))
    elif len(sys.argv) == 4 and sys.argv[1] == "--prompt" and sys.argv[2] == FIX_PROMPT["name"]:
        sys.stdout.write(fix_prompt_text(sys.argv[3]))
    elif len(sys.argv) == 4 and sys.argv[1] == "--prompt" and sys.argv[2] in (PROMPT["name"], COMMENTS_PROMPT["name"]):
        sys.stdout.write((prompt_text if sys.argv[2] == PROMPT["name"] else comments_prompt_text)(sys.argv[3]))
    else:
        Server().serve()
