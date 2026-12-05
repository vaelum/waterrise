# waterrise for VS Code

A quick way into waterrise's pages from VS Code: this folder's project in one
click, any plan from a pick, each in an editor tab. And what the pages cannot
do: open a plan's file, update waterrise, start and restart the service, show
its log. Plans are read and answered on the pages, not here. The extension
talks to the local waterrise service, the same one `waterrise serve` starts for
the pages, through its API on `127.0.0.1`, and keeps no state of its own.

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

- **Projects.** Every project, this window's first, and under each its plans
  in progress and to do. Click one for its page in an editor tab (or in the
  browser: `waterrise.openItemsIn`); a plan's menu also opens its file. A
  project's row, and the view's badge, say how much waits on you; drafts count
  once they are in todo. The filter in the title bar shows only the projects
  open in this window (worktrees of them included), and each workspace
  remembers it.
- **This folder's project.** The status bar's button opens its page; with
  several projects open, a pick; with none, the overview.
- **Open a Plan…** Any plan of any project, by title, id or project.
- **Open in waterrise**, on an `.html` file in the explorer's or an editor's
  menu: `waterrise open <file>` finds or makes its linked report, and its page
  opens in a tab, to comment on. A linked report's page opens its file in the editor.
- **The service.** The Service view, a flat list under Projects: what runs
  (version and address), and each thing to do to it, one click each:
  - *Update waterrise*: pulls the checkout waterrise was installed from,
    installs it, and restarts the service (`POST /api/update`). It says first
    how far behind its upstream the checkout is, and whether it has local changes.
  - *Restart the service* (`POST /api/restart`): the same process starts again.
  - *Start the service*, when it does not answer: `waterrise service start`.
  - *Show the service's log*: `waterrise service logs`.
  - *Add this workspace's plans*, when a folder has plans waterrise does not know.
  - *Open the overview in the browser*.
- **Live.** The view follows the service's change stream.
- **A new workspace.** A workspace folder with a `planning/` folder that waterrise
  does not know yet is offered once (`waterrise serve` in it).

## Settings

| Setting | Default | |
|---|---|---|
| `waterrise.port` | 0 | the service's port; 0 reads the running service's `service.json`, else 8765 |
| `waterrise.stateDirectory` | | waterrise's state folder, if not the usual one |
| `waterrise.command` | `waterrise` | the command for start, logs, adding a workspace and Open in waterrise |
| `waterrise.openItemsIn` | `editor` | where a page opens: `editor` or `browser` |

## How it reaches the service

Reading is the pages' API (`GET /api/repos`, the event stream); it writes no
plan. Update and restart are the control API, with the token from the 0600
file in waterrise's state folder, so only the user who runs the service can
ask for them. A page in a tab is the service's own page in a frame; the
service lets VS Code's webviews frame its pages, and nothing else.

Through a remote connection (SSH, a container) the extension runs where the
workspace is, and so does the service it talks to.
