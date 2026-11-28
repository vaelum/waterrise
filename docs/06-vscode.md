# VS Code

The extension in `vscode/` puts waterrise into VS Code: what waits on you,
every project's plans, and the answers they need, without the browser. It
talks to the same local service the pages use, through the same API, and
keeps nothing of its own.

## Install

```
python3 -m waterrise install --vscode
```

`install` packs `vscode/` as a .vsix and installs it with `code
--install-extension`. Once VS Code has the extension, every later `install`
refreshes it, so the extension and the service stay one version. A window
loads a refreshed extension when it is reloaded. `--no-vscode` leaves VS Code
alone. Without `code` on PATH, the .vsix is left in waterrise's data folder,
to install from the Extensions view (… → Install from VSIX).

## What it shows

- **Waiting on you**, in the activity bar: every decision, gate, plan approval
  and step of yours, across projects, with the count on the view and in the
  status bar. A click answers it: an option of a decision or your own answer,
  Approve or Disapprove with a note, Mark done. A gate whose text changed since
  your answer opens its page instead, where the review shows what changed.
  A draft's questions show once the plan is in todo (or later).
  The filter in the view's title bar narrows it, and the counts, to the
  projects open in the window: a folder that is the project, lies in it, holds
  it or is one of its worktrees. Each workspace remembers the choice.
- **Projects**: each project's lanes, plans, open decisions, phases and
  steps. A row's menu approves, ticks, comments, pauses or continues a plan,
  opens its page in an editor tab or the browser, or opens the plan's file at
  the step.
- **The status bar**: the count, and a menu for the service.

The views follow the service's change stream, as the pages do.

## The service from VS Code

| | How |
|---|---|
| Update waterrise | `GET /api/update?fetch=1` says how far the remembered checkout is behind its upstream, and whether it has local changes; `POST /api/update` pulls it (fast-forward only), runs its `python -m waterrise install`, and restarts the service. The extension follows the update and offers to reload the window. |
| Restart the service | `POST /api/restart`: the service closes and starts again in the same process, reading its code anew. Under systemd the unit keeps it. |
| Start the service | when it does not answer: `waterrise service start` |
| Show the log | `waterrise service logs` |
| Add a workspace | a workspace folder with `planning/` that waterrise does not know: `waterrise serve` in it |

Update and restart are the control API: they need the token from the 0600
file in waterrise's state folder, which only the user running the service can
read. The last update's record, with each step's output, is `update.json` in
that folder.

## Settings

`waterrise.port`, `waterrise.stateDirectory` and `waterrise.command` say where
the service and the command are, when they are not where waterrise puts them.
`waterrise.openItemsIn` opens a plan's page in an editor tab (`editor`) or the
browser. `waterrise.showDone` shows the `done/` lane.

## A plan's page in a tab

The tab frames the service's own page, so the review, the chat, protocols and
dragging all work there. The page's Content-Security-Policy lets VS Code's
webviews frame it (`frame-ancestors vscode-webview: vscode-file:`) and no web
page. Through a remote connection the extension runs where the workspace is;
the views work there, and the tab works when the forwarded port keeps its
number.
