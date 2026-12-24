# Commands

`waterrise --help` lists them, and `waterrise <command> --help` explains one.

| Command | Does |
|---|---|
| `waterrise guide` | print the rules and the format, for agents and people |
| `waterrise init` | make `planning/` typed |
| `waterrise new KIND NAME` | a new item with a fresh id |
| `waterrise check [--strict] [--json]` | validate the whole folder; exit 1 on an error |
| `waterrise status [ID] [--json]` | what waits on you and on the agent |
| `waterrise list [items\|decisions\|steps\|approvals\|comments\|findings] [--all] [--by agent\|user] [--everywhere] [--worktree NAME] [--json]` | one line each; open ones unless `--all` |
| `waterrise show ID` | an item as text |
| `waterrise move ID FOLDER` | move it, after checking the folder's rules |
| `waterrise gate ID [STEP]` | exit 0 only if approved and unchanged |
| `waterrise resolve ID COMMENT --note TEXT [--wontfix]` | mark a comment handled; `--wontfix` when nothing was changed on purpose, the note saying why |
| `waterrise claim ID COMMENT [--agent NAME] [--take\|--release]` | an agent takes a thread to work it, so no other agent does |
| `waterrise lease ID COMMENT FILE... [--agent NAME] [--release]` | an agent takes the files a thread's change will touch, so no other thread's agent edits them |
| `waterrise reply ID COMMENT TEXT [--option LABEL ...] [--multiple]` | answer a comment or a chat message, without marking it handled; with options, a question you answer with a click |
| `waterrise app add NAME --url URL [--root DIR] [--run COMMAND] [--ready URL]` | a new app item, for comments on a running app ([Comments on a running app](07-apps.md)) |
| `waterrise app init ID --vite [--to PATH]` | write the Vite plugin into the project, or update it, and make the app's token |
| `waterrise app token ID [--rotate]` | make the app's token for its dev server, or say where it is |
| `waterrise app import ID DIR` | bring in the comments of yeet's UI comments dev mode |
| `waterrise assign ID NAME\|--none` | assign a plan to a worktree, or to none |
| `waterrise worktree add NAME [--branch B] [--from REF] [--plan ID]` | a worktree in the project's worktree folder (`worktrees/` by default) |
| `waterrise worktree list [--all] [--json]` | name, branch, clean or not, ahead/behind, path and plans |
| `waterrise worktree remove NAME` | `git worktree remove`; refused if dirty, holding an open plan, or the only home of an unmerged one |
| `waterrise note ID STEP TEXT` | a dated note in the step's protocol |
| `waterrise run ID STEP -- COMMAND ...` | run a command, its output into the step's protocol and the terminal |
| `waterrise stopped ID --note TEXT` | the agent's answer to **Stop work and push current state**: its work is saved and pushed, and where it stands |
| `waterrise convert FILE` | a typed skeleton from a Markdown plan |
| `waterrise serve [--open]` | start or join the local service, register this repository, print the address |
| `waterrise open FILE [--title T] [--about ID] [--project SLUG\|PATH] [--open]` | a linked report on an HTML file in the project's main checkout (found, or made with a fresh id), and its address; a file in no project, or in a linked worktree, is refused |
| `waterrise service [status\|start\|stop\|restart\|logs\|run]` | the service itself; start and restart go through systemd when `install --boot` set it up |
| `waterrise projects [list\|add\|remove] [PATH] [--home repo\|central]` | the registered projects, and where each plans |
| `waterrise projects worktrees [SLUG\|PATH] [DIR\|--default]` | the project's worktree folder on this machine |
| `waterrise install [--boot\|--no-boot] [--vscode\|--no-vscode] [--no-path] [--uninstall]` | waterrise itself; `--vscode` also its VS Code extension |
