# waterrise for VS Code

waterrise's plans, inside VS Code: what waits on you, every project's plans,
and the answers they need, without going to the browser. The extension talks to
the local waterrise service, the same one `waterrise serve` starts for the
pages, through its API on `127.0.0.1`. It has no state and no code of its own
beyond that.

## Install

From a checkout of waterrise:

```
python3 -m waterrise install --vscode
```

Once VS Code has the extension, every later `waterrise install` refreshes it,
so the extension and the service stay one version. Without `code` on PATH,
`install --vscode` leaves `waterrise.vsix` in waterrise's data folder; install it
from the Extensions view (… → Install from VSIX).

## What it does

- **Waiting on you.** The decisions, gates and steps that wait on you, across
  every project, with a count on the view and in the status bar. Click one to
  answer it: an option of a decision (or your own answer), Approve or
  Disapprove with a note, Mark done. A gate whose text changed since your answer
  opens its page, where the review shows what changed. Drafts are left out
  until they are put in todo. The filter in the
  view's title bar shows only the projects open in this window (worktrees of
  them included), and each workspace remembers it.
- **Projects.** Each project's lanes, its plans, their open decisions, phases
  and steps, with their state. A step's menu approves it, ticks it, comments on
  it, or opens the plan's file at its line. A plan can be paused and continued.
- **A plan's page in a tab.** Open shows the plan's full page in an editor
  tab (or in the browser: `waterrise.openItemsIn`), for reading, the review of
  changes, the chat and the protocols.
- **The service.** The status bar's menu, and the views' title bars:
  - *Update waterrise*: pulls the checkout waterrise was installed from,
    installs it, and restarts the service (`POST /api/update`). It says first
    how far behind its upstream the checkout is, and whether it has local changes.
  - *Restart the service* (`POST /api/restart`): the same process starts again.
  - *Start the service*, when it does not answer: `waterrise service start`.
  - *Show the service's log*: `waterrise service logs`.
- **Live.** The views follow the service's change stream: an answer in the
  browser, or an agent's edit to a plan, shows at once.
- **A new workspace.** A workspace folder with a `planning/` folder that waterrise
  does not know yet is offered once (`waterrise serve` in it).

## Settings

| Setting | Default | |
|---|---|---|
| `waterrise.port` | 0 | the service's port; 0 reads the running service's `service.json`, else 8765 |
| `waterrise.stateDirectory` | | waterrise's state folder, if not the usual one |
| `waterrise.command` | `waterrise` | the command for start, logs and adding a workspace |
| `waterrise.openItemsIn` | `editor` | where a plan's page opens: `editor` or `browser` |
| `waterrise.showDone` | false | show the `done/` lane in Projects |

## How it reaches the service

Reading is the pages' API (`GET /api/repos`, `GET /api/r/<slug>/item/<id>`, the
event stream). Answers are the pages' writes, with the header the service asks
of every write. Update and restart are the control API, with the token from
the 0600 file in waterrise's state folder, so only the user who runs the service
can ask for them. A plan's page in a tab is the service's own page in a frame;
the service lets VS Code's webviews frame its pages, and nothing else.

Through a remote connection (SSH, a container) the extension runs where the
workspace is, and so does the service it talks to.
