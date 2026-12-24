# Working with an agent

waterrise is built so that an agent asks in the plan rather than in a chat,
and stops before anything it cannot take back.

## What the agent follows

`waterrise guide` prints the rulebook for agents: how to write each kind of
item, how to write a decision you can answer without the chat, how to keep a
plan current while working, and how approvals work. Point your agent at it,
or install the skills below.

The heart of it:

- **Questions go into the plan.** Each as a decision with the facts, the
  options and a recommendation. The agent runs `waterrise serve` and gives
  you the address; you answer in the page.
- **Gates are checked, not trusted.** Right before a gated step, the agent
  runs `waterrise gate <id> <step>`. It exits 0 only if you approved that
  step in the page and the step has not changed since, and its output line is
  what a permission hook or a person reading the transcript can check. On any
  other answer the agent stops.
- **The agent never writes your answers.** Only the service writes
  `answers/`; an approval an agent wrote would show in git.
- **Progress is in the file.** Steps go `active` and `done` with the commit
  that did them, with a log entry, as the work happens, so the page is
  current while you watch it.

## With Claude Code

The repository has three skills and an MCP server:

- `skills/waterrise-planning`, the short version of the rules, loaded whenever a
  repository has a `planning/` folder;
- `skills/waterrise-work-plan`, the `/waterrise-work-plan <plan>` command: work a plan to the end
  while you answer in its page;
- `skills/waterrise-work-comments`, the `/waterrise-work-comments <item>` command:
  answer, apply and resolve the comments on a plan, report, note or review as
  you write them, without starting any step; it waits for more until you tell
  it to stop, in the chat or a comment. On an app item (`a-…`) the agent
  becomes the coordinator of an agent per thread ([Comments on a running
  app](07-apps.md#agents-working-the-comments));
- `skills/waterrise-fix-check`, the `/waterrise-fix-check <project>` command:
  fix what `waterrise check` finds in a project, after you approve its plan
  (the **Fix** button on a project's page starts it in VS Code);
- `waterrise/mcp/server.py`, the `waterrise` MCP server, with the prompts
  `work_plan`, `work_comments` and `fix_check` (what the three commands type
  in) and `work_app_thread` (one app thread's agent), and the tools
  `plan_status` (what is for the agent now, and what waits on you),
  `wait_for_plan` (block until you act in the page; with `only = comments`,
  until you comment), `app_look` (a comment's element in the open app) and
  the app's runner: `app_run`, `app_watch`, `app_restart`, `app_stop`,
  `app_logs` and `app_send`.

To use them, link the skill folders from your checkout and register the
server:

```
ln -s "$PWD/skills/waterrise-planning" ~/.claude/skills/waterrise-planning
ln -s "$PWD/skills/waterrise-work-plan" ~/.claude/skills/waterrise-work-plan
ln -s "$PWD/skills/waterrise-work-comments" ~/.claude/skills/waterrise-work-comments
ln -s "$PWD/skills/waterrise-fix-check" ~/.claude/skills/waterrise-fix-check
claude mcp add --scope user waterrise -- python3 "$PWD/waterrise/mcp/server.py"
```

The command skills run the server from their own folder's checkout, so
link them rather than copy them. Before 2026.12, the skills were `planning`
and `work-plan` and the server `work-plan`: remove those links and the old
server (`claude mcp remove work-plan`), and rename `mcp__work-plan__…` in a
permission allow-list to `mcp__waterrise__…`.

So that a comment reaches an agent in the middle of a long step, and not only
before the next one, add waterrise's hook to `~/.claude/settings.json`:

```json
{"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "waterrise hook post-tool-use"}]}]}}
```

It runs after every tool call. While this session's agent works a plan, and
something new for it was done in the plan's page, it adds that to the agent's
context, and the agent deals with it before it goes on; otherwise it says
nothing, and costs a few file reads.

## While it works

A plan's page is where you steer the agent working it with `/waterrise-work-plan`:

- **Pause and Continue**, at the top of the side panel. Paused, the agent
  finishes the step it is on, commits and records it, starts nothing new, and
  waits until you press Continue.
- **More agents in parallel**, below it. The agent then looks before each step
  for everything independent and hands it to agents in the background, instead
  of only being allowed to.
- **Builds and tests run on: This machine or Spawn VM.** With Spawn VM only the
  agents, their edits and git stay on this machine. Every build and every test,
  with the dependencies they install, runs on a VM the agent rents with
  the `spawn-vm` tool, which it needs installed and with a key for the project.
  If it gets no VM, or something cannot run there, it asks you in the plan and
  does not run it here instead. A change of either switch counts from the
  agent's next step.
- **The chat**, at the bottom of the side panel. A message is a comment on the
  whole plan, so the agent gets it at once; it answers under your message
  (`waterrise reply`), makes the change, and marks it done with what changed. A
  message sent while no agent works the plan waits for the next one.
- **Working, or waiting on you**: a plan an agent is on right now has a
  marker on its card and its page, pulsing while the agent works and amber
  while it waits for you. It goes when the agent's session ends.
- **Questions, files and code**: the agent may ask a question with options in a
  thread, which you answer with a click; you can attach screenshots and files
  to any message, which the agent reads; commands come in code blocks with a
  Copy button, and a user step's command may have ▶ Run.
- **Progress, the timeline and the protocols**: the side panel shows each
  phase and step as it goes, the plan's timeline its log and every note newest
  first, and the step being worked on has its protocol open and following.

## Stopping all of them

**■ Stop work and push current state**, on the overview, asks every agent that
works a plan on this machine to stop so that you can resume later. Each one stops
its subagents, writes in its plan's log where it is, commits (as `wip:` if
unfinished), pushes, gives up its spawn VM, and ends its turn. On a repository's main branch, or
one whose push deploys, it pushes to `wip/<plan id>` instead.

The list under the button says how far each is: **asked** (it hears at the end
of the command it is running), **saving**, **saved** with its note, or **session
ended**, if it closed before it had saved. When all are saved, it is safe to
leave. Nothing is killed: an agent in a long command hears of it when that ends.

It reaches the agents started with waterrise's prompts (`/waterrise-work-plan`,
`/waterrise-work-comments`), whose sessions run the waterrise MCP server; one that is working, not
waiting, hears at once only with the hook above installed, and
otherwise before its next step. To resume, start the plan again with
`/waterrise-work-plan <id>`, or tell the same session to go on.

## Several agents

`/waterrise-work-plan` may work independent steps at once. When two or more agent steps
are ready, have no gate and touch different files, the agent hands each to a
subagent, which works that step only: it keeps the step's protocol and commits
its own files by path, and never edits the plan, your answers or another step's
protocol. The agent you started stays the only writer of the plan file: it sets
each step active before handing it off, checks what comes back against the
step's `done_when`, and records it done. Gated steps, your answers, comments and
the chat stay with it, and steps that touch the same files are worked in order.
