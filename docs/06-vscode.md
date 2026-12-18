# VS Code

The extension in `vscode/` is a quick way into waterrise's own pages from VS
Code, and does what the pages cannot: open a plan's file in the editor, update
waterrise, start and restart the service, show its log, add a workspace. It is
not a second way to answer plans: decisions, approvals, steps and pausing are
answered on the pages, which it opens in an editor tab. Your comment threads
are the exception: the Comments view has them, and you reply in them, resolve
and reopen them there too. It talks to
the same local service the pages use and keeps nothing of its own.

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

- **Projects**, in the activity bar: every project, this window's first, and
  under each its plans in progress and to do. A click opens the project's or
  the plan's page in an editor tab; a row's menu opens it in the browser, or
  the plan's file in the editor. A project's row says how much waits on you
  there, and the view's badge counts it; a draft's questions count once the
  plan is in todo. The filter in the title bar shows only the projects open in
  the window: a folder that is the project, lies in it, holds it or is one of
  its worktrees. Each workspace remembers the choice.
- **Comments**, the second view: every comment thread you started, by the
  plan or report it is on, the ones the agent answered first; under each, its
  messages. A thread waits on the agent while yours is the last word, and on
  you once the agent answered; only you resolve it. Inline on a thread:
  *Reply* (which reopens a resolved one), *Resolve* or *Reopen*, and *Open in
  Its Page*, which opens the page at that thread. The badge counts the threads
  the agent answered; the eye in the title bar shows the resolved ones too, and
  the filter beside it only the threads of the projects open in the window (the
  same rule as Projects', chosen apart from it, and remembered per workspace).
- **Service**, the third view: a flat list of the service's things, each one
  click. What runs (its version and address; a click opens the overview),
  *Update waterrise…*, *Restart the service* (or *Start the service* when it
  does not answer), *Show the service's log*, *Add this workspace's plans* when
  a folder has plans waterrise does not know, and the overview in the browser.
- **Start work plan**, in the header of a plan's page in its tab (not in the
  browser): a new Claude Code tab with `/waterrise-work-plan <id>`
  typed in; press Enter there to start. Without the Claude Code extension the
  prompt is copied to paste where you work. While an agent works the plan, the
  header shows that instead, and nothing offers to start it again.
- **Work comments**, in the same place on an app item's page:
  `/waterrise-work-comments <a-id>`, the coordinator of an agent per thread.
- **Fix**, under a project's check findings on its page:
  `/waterrise-fix-check <project>`, which plans the fixes for you to approve
  and then makes them.
- **Copy** on a code block and a right click on an id copy through the
  extension: the tab's frame has no clipboard of its own.
- **Open This Folder's Project**: the status bar's button, and a command. One
  project here opens its page; several, a pick; none, the overview (and the
  offer to add a folder's `planning/` that waterrise does not know).
- **Open a Plan…**: every plan of every project in one searchable pick, by
  title, id or project.
- **Open the Overview**: the index page, in a tab.
- **Open in waterrise**, in the menu of an `.html` file in the explorer, an
  editor's tab or the editor: runs `waterrise open <file>`, which finds or makes
  the file's linked report, and opens the report's page in a tab, commentable.
  When the file is in no project, or in a linked worktree, the command's message
  is the error. A linked report's page, in its tab, opens its file in the editor.

The view follows the service's change stream, as the pages do.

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
`waterrise.openItemsIn` opens a page in an editor tab (`editor`) or the
browser.

## A page in a tab

The tab frames the service's own page, so the review, the chat, protocols and
dragging all work there. The page's Content-Security-Policy lets VS Code's
webviews frame it (`frame-ancestors vscode-webview: vscode-file:`) and no web
page. Through a remote connection the extension runs where the workspace is;
the views work there, and the tab works when the forwarded port keeps its
number.

- **More than one tab.** Ctrl+click (Cmd+click on a Mac) or a middle click on a
  link to another page opens it in a new tab; a right click on a link offers
  "Open in new tab". A tab's title is `waterrise - <project>`, and the plan's
  title after it on a plan's page; it follows the page you go to in it.
- **Tabs come back** after a restart or Reload Window, on the page each last
  showed.
- **VS Code's keys work in a tab**: Ctrl+Shift+P, Ctrl+P, F1 and the rest. The
  page passes them to VS Code; copy, paste, undo, select all and the keys that
  move in a text box stay with the page.
- **A right click on an id** (a plan's, a step's, a decision's) copies it.
