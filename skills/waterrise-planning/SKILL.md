---
name: waterrise-planning
description: Plan, decide and track work in a repository with waterrise — typed plans, decisions, reviews and notes in `planning/`, the user's answers and approvals through the local pages, and approval gates. Use whenever a repository has a `planning/` folder, when the user asks for a plan, a decision, a roadmap, an approval or "what is waiting on me", and before acting on any step of a plan.
---

# Planning with waterrise

Plans live in `planning/`. A `planning/planning.toml`
means the folder is typed (format 1): each item is a TOML file with a `kind`
(`plan`, `decision`, `review`, `note`) and an `id` (`p-5cyzm7`) that never
changes. The folder is the state: `draft/`, `todo/`, `in-progress/`, `done/`,
and `notes/` for shared context.

waterrise is the tool that reads, checks and serves these folders. It is
installed once per machine (`waterrise --version`), so every repository is
read by the same version. In a butler project pinned to a calendar version
(v2026.x and later; butler's 0.x versions came before waterrise),
`python butler.py planning <command>` runs the installed `waterrise <command>`
and is the same thing; below, `waterrise` stands for either.

## The rules

1. **Before writing or changing anything in `planning/`, run
   `waterrise guide`.** The guide, not this skill, is the rulebook, and it
   matches the installed waterrise, whichever repository you are in. It has
   the format.
2. `waterrise new <kind> <name>` makes an item with a fresh id. Never invent,
   edit or reuse an id.
3. `waterrise status` (and `waterrise list decisions`, `waterrise list steps
   --by user`) says what the user has answered, commented, ticked and approved.
   Never read or parse `planning/answers/` by hand.
4. To ask the user something, write it as a decision in the item, run
   `waterrise serve`, and give the user the URL it prints. Do not ask the same
   questions in chat. The user's own steps show on the page's to-do only once
   everything in their `needs` is done, so get `needs` right.
5. **Never write anything under `planning/answers/`,** and never call the
   planning service's API with `curl` or a script. Only the user's clicks write
   answers and approvals. The only exceptions are the commands
   `waterrise resolve` (a comment handled), `waterrise reply` (an answer under a
   comment or a chat message) and `waterrise convert`.
   `waterrise assign` writes `planning/assignments.json`; never edit it by hand.
6. **A step with `gate = true` runs only after
   `waterrise gate <id> <step>` exits 0,** run just before the action, with
   its output line quoted. If it fails, stop, say why, and give the user the URL.
   Record progress on a gated step in `[[log]]`, not in the step. An
   approval covers the item's text: once a plan is approved, change only
   `state`, `commit`, `reason` and the `[[log]]` without asking again.
7. After every change, run `waterrise check`. Move items with
   `waterrise move <id> <folder>`, never a bare `git mv`.
8. **Every agent step keeps a protocol:** `waterrise note <id> <step> TEXT`
   before its first command (what and why) and whenever what you see changes
   your course, and every command that matters through
   `waterrise run <id> <step> -- COMMAND ...`, never a hand-built redirect.
   the user reads it at the step, live; the `[[log]]` stays the summary.
9. **All worktrees of a repository are one project, and a plan can live in one.**
   A plan assigned to a worktree with a copy lives there, as does an item only there;
   the rest live in the main checkout. Edit a plan and commit it, answers included,
   in its home (`git -C <its checkout> commit -- <files>`); `show` says where, and
   protocols always stay in the main checkout. If `status` names a worktree for the
   plan, do the work in it; `run` and `note` refuse in any other worktree. New
   worktrees go in the project's worktree folder (`worktrees/` unless its
   planning.toml or `waterrise projects worktrees` says otherwise; `worktree list`
   names it), with `waterrise worktree add NAME`. A central project's plans stay
   central.
10. If `waterrise` is not installed, say so and give the install command
   (`git clone https://github.com/vaelum/waterrise.git && cd waterrise &&
   python3 -m waterrise install`); install it only when asked. A butler
   project pinned to a 0.x version runs its own older planning code under
   `python butler.py planning`; use `waterrise` there, and mention that
   bumping the pin would make the two the same.

## The commands

| command | does |
|---|---|
| `guide` | the rules, the format and its reference tables |
| `new KIND NAME` | a new item from its template, with a fresh id (`--folder`) |
| `check [--strict]` | validate the whole folder; exit 1 on an error |
| `status [ID]` | what waits on the user and on you |
| `list [items\|decisions\|steps\|approvals\|comments\|findings] [--by agent\|user] [--everywhere]` | one line each |
| `show ID` | an item as text |
| `move ID FOLDER` | move it, after checking the target folder's rules |
| `gate ID [STEP]` | exit 0 only on the user's current approval |
| `resolve ID COMMENT --note TEXT` | mark the user's comment handled |
| `reply ID COMMENT TEXT` | answer a comment or a chat message, without marking it handled |
| `claim ID COMMENT` / `lease ID COMMENT FILE…` | an app thread's agent takes its thread, then the files it will change; a reply or resolve releases them |
| `app add\|init\|token\|import` | app items: comments on a running web app (`a-…`) |
| `assign ID NAME\|--none` | a plan's worktree, or none |
| `worktree add\|list\|remove` | the project's worktrees, in its worktree folder |
| `note ID STEP TEXT` | a dated note in the step's protocol |
| `run ID STEP -- COMMAND ...` | a command, its output into the step's protocol |
| `stopped ID --note TEXT` | your answer to STOP WORK, once all is committed and pushed |
| `convert FILE` | a typed skeleton from a Markdown plan or an old HTML form |
| `serve` | start or join the one local service, register this repository, print the URL |
| `open FILE` | a linked report on an HTML file in the project (found or made), and its URL |
| `service [status\|stop\|restart\|logs]` | the service itself |
| `install [--check VERSION] [--boot]` | waterrise itself: its venv, the launcher, the unit |

## The four modes

| mode | the user, in the page | you |
|---|---|---|
| **Decide** | picks an option or writes an own answer | write the decisions, `serve`, give the URL; act on the answers, then record `resolved`, `outcome`, `resolved_on` |
| **Extend** | comments on any part, or writes in a plan's chat | read comments in `status`; answer a chat message with `waterrise reply`; change the item, `waterrise resolve` each |
| **Track** | watches, ticks their own steps | set `state` (`active`, then `done` with `commit`), append `[[log]]`, `waterrise check` |
| **Gate** | approves or disapproves a step, or a plan leaving `draft/` | `waterrise gate` right before the action; stop on a closed gate |

A user step whose manual action is one command that asks nothing gets a
`run` with it: the user runs it with ▶ Run in the page, and its output lands
in the step's protocol.

Gate every step that is hard to undo or visible outside the machine: a push to
a main branch, a deploy, a release, deleting data, rotating credentials,
sending something, spending money. When unsure, gate it.

The full rules, the format and the reference tables are in `waterrise guide`.
