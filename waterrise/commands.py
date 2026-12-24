"""`waterrise …` (and `python butler.py planning …`): the command tree.

Everything an agent needs — check, status, list, show, gate — reads files and
works without the service. Only serve, service and forget talk to it.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import ui
from .command import Node, arg
from .context import Project as Ctx
from .context import locate, prog, short
from .errors import WaterriseError
from . import answers as answers_mod
from . import apps as apps_mod
from . import attachments as attachments_mod
from . import boot, central, dirs, layout
from . import check as check_mod
from . import client
from . import convert as convert_mod
from . import folder as folder_mod
from . import install as install_mod
from . import worktrees as worktrees_mod
from .state import (DONE_STEP, app_comment_extra, decision_local, decision_state, execution, execution_lines, paused,
                    plan_approval, step_approval, summarize)
from .types import (APPS_FOLDER, CONFIG_FILE, FORMAT, ID_RE, KINDS, LOCAL_RE, NOTES_FOLDER, REPORTS_FOLDER, SCHEMA_FOLDER, STATE_FOLDERS,
                    json_schema, jsonable, new_id)
from .proc import hidden

HERE = Path(__file__).resolve().parent
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
LIST_WHAT = ("items", "decisions", "steps", "approvals", "comments", "findings")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def planning_dir(ctx: Ctx) -> Path:
    return ctx.planning


def _folder(ctx: Ctx) -> folder_mod.Folder:
    return folder_mod.read(planning_dir(ctx), ctx.git_root or ctx.root)


def _no_folder_hint(ctx: Ctx) -> str:
    """What to run where there is no planning folder. A checkout that is not
    registered may be a fresh clone of a project that plans centrally, and the
    registry is the only thing that would say so."""
    if ctx.registered:
        return f"{prog()} init"
    return (f"{prog()} init, to plan in this repository; or, if it plans centrally:\n"
            f"{prog()} projects add {ctx.root} --home central")


def _typed(ctx: Ctx) -> folder_mod.Folder:
    f = _folder(ctx)
    if not f.exists:
        raise WaterriseError(f"no planning folder at {ctx.disp(f.root)}", hint=_no_folder_hint(ctx))
    return f


def _item(f: folder_mod.Folder, item_id: str) -> folder_mod.Item:
    it = f.get(item_id)
    if it is None:
        near = [i.id for i in f.items if i.id and (item_id in i.id or item_id in i.name)]
        raise WaterriseError(f"no item with the id {item_id}",
                          hint=("did you mean: " + ", ".join(near)) if near else
                          f"{prog()} list")
    return it


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _schema_ref(item_path: Path, root: Path) -> str:
    # Forward slashes on every platform: the line is committed, and editors
    # on Windows read them too.
    return os.path.relpath(root / SCHEMA_FOLDER / f"v{FORMAT}.json", item_path.parent).replace("\\", "/")


def _print_json(obj) -> None:
    ui.plain(json.dumps(jsonable(obj), indent=2, ensure_ascii=False, default=str))


def _git_user(root: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(root), "config", "user.name"], capture_output=True,
                             text=True, timeout=5, encoding="utf-8", stdin=subprocess.DEVNULL, **hidden())
        return out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


# --------------------------------------------------------------------------- #
# init, new, schema, guide
# --------------------------------------------------------------------------- #

def cmd_init(ctx: Ctx, args) -> int:
    root = planning_dir(ctx)
    todo = []
    if not (root / CONFIG_FILE).exists():
        todo.append(CONFIG_FILE)
    for d in (*STATE_FOLDERS, NOTES_FOLDER):
        if not (root / d).is_dir():
            todo.append(d + "/")
    if not (root / SCHEMA_FOLDER / f"v{FORMAT}.json").exists():
        todo.append(f"{SCHEMA_FOLDER}/v{FORMAT}.json")
    if not todo:
        ui.ok("already a typed planning folder", ctx.disp(root))
        return 0
    if ctx.would(f"create {', '.join(todo)} in {ctx.disp(root)}"):
        return 0
    root.mkdir(parents=True, exist_ok=True)
    if not (root / CONFIG_FILE).exists():
        user = _git_user(ctx.root)
        lines = ["# This folder's settings: its presence makes it a typed planning folder.",
                 f"# The rules: {prog()} guide", "", f"format = {FORMAT}"]
        if user:
            lines.append(f"user = {json.dumps(user)}")
        lines.append("plan_approval = true")
        (root / CONFIG_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    for d in (*STATE_FOLDERS, NOTES_FOLDER):
        (root / d).mkdir(exist_ok=True)
        if not any((root / d).iterdir()):
            (root / d / ".gitkeep").touch()
    ignore = root / ".gitignore"
    if not ignore.exists():
        # The answers files are committed; the locks beside them are not.
        ignore.write_text("answers/.*.lock\nprotocols/\n", encoding="utf-8", newline="\n")
    _write_schema(root)
    _ignore_worktrees(ctx)
    ui.ok("typed planning folder", f"{ctx.disp(root)}: {', '.join(todo)}")
    ui.note(f"next: {prog()} new plan <name>")
    return 0


def _ignore_worktrees(ctx: Ctx) -> None:
    path = worktrees_mod.ensure_ignored(ctx)
    if path is not None:
        ui.note(f"{worktrees_mod.ignore_rule(ctx.root)} is now ignored, in {ctx.disp(path)}"
                + ("" if ctx.home == "central" else "; the change is not committed"))


def _write_schema(root: Path) -> Path:
    path = root / SCHEMA_FOLDER / f"v{FORMAT}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json_schema(), indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def cmd_schema(ctx: Ctx, args) -> int:
    root = planning_dir(ctx)
    if ctx.would(f"write {ctx.disp(root / SCHEMA_FOLDER)}/v{FORMAT}.json"):
        return 0
    ui.ok("wrote", ctx.disp(_write_schema(root)))
    return 0


def cmd_guide(ctx: Ctx, args) -> int:
    ui.plain((HERE / "GUIDE.md").read_text(encoding="utf-8").rstrip())
    return 0


def cmd_new(ctx: Ctx, args) -> int:
    f = _folder(ctx)
    if not f.typed:
        raise WaterriseError(f"{ctx.disp(f.root)} is not a typed planning folder",
                          hint=f"{prog()} init")
    if not NAME_RE.match(args.name):
        raise WaterriseError(f"name {args.name!r}: use lowercase letters, digits and dashes",
                          hint="the name is the file's; the id is made for you")
    folder = args.folder or {"note": NOTES_FOLDER, "report": REPORTS_FOLDER, "app": APPS_FOLDER}.get(args.kind, "draft")
    allowed = check_mod.ALLOWED[args.kind]
    if folder not in allowed:
        raise WaterriseError(f"{'an' if args.kind == 'app' else 'a'} {args.kind} lives in {', '.join(allowed)}, not {folder}/")
    # A new item lives where it is made, in a worktree that can hold it.
    made_in = next((h.planning for h in folder_mod.worktree_homes(f.root, f.repo) if h.checkout == ctx.checkout), f.root)
    path = made_in / folder / f"{args.name}.toml"
    if path.exists():
        raise WaterriseError(f"{ctx.disp(path)} exists")
    taken = {i.id for i in f.items} | set(f.answer_files)
    item_id = new_id(args.kind, taken)
    title = args.title or args.name.replace("-", " ").capitalize()
    text = (HERE / "templates" / f"{args.kind}.toml").read_text(encoding="utf-8")
    text = (text.replace("{id}", item_id).replace("{title}", title.replace('"', '\\"'))
            .replace("{today}", _dt.date.today().isoformat())
            .replace("{schema}", _schema_ref(path, made_in)))
    if args.kind == "app":
        urls = getattr(args, "url", None) or ["http://localhost:5173"]
        text = (text.replace("{urls}", ", ".join(json.dumps(u) for u in urls))
                .replace("{root}", (getattr(args, "root", None) or ".").replace("\\", "/").replace('"', '\\"'))
                .replace("{run}", _run_lines(args)))
    doc = path.with_suffix(".html")
    if args.kind == "report" and doc.exists():
        raise WaterriseError(f"{ctx.disp(doc)} exists")
    if ctx.would(f"write {ctx.disp(path)} ({item_id})"):
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    ui.ok(item_id, ctx.disp(path))
    if args.kind == "report":
        # The document beside the sidecar: a starting point that passes check.
        starter = (HERE / "templates" / "report.html").read_text(encoding="utf-8")
        doc.write_text(starter.replace("{title}", _html(title)), encoding="utf-8", newline="\n")
        ui.ok("and", ctx.disp(doc))
    ui.note(f"fill it in, then: {prog()} check")
    return 0


def cmd_app_token(ctx: Ctx, args) -> int:
    """The app's token (p-waaxaw d-transport): the dev server's plugin reads it
    from this file and adds it to what it forwards; the page never has it."""
    f = _typed(ctx)
    it = _item(f, args.id)
    if it.kind != "app":
        raise WaterriseError(f"{it.id} is a {it.kind}; only an app has a token")
    if ctx.would(f"{'rotate' if args.rotate else 'make'} the token of {it.id}"):
        return 0
    _, made = apps_mod.make_token(it.id, ctx.root, rotate=args.rotate)
    where = apps_mod.token_path(it.id)
    ui.ok(it.id, ("a new token in " if made else "its token is in ") + str(where))
    if made and args.rotate:
        ui.note("restart the app's dev server: it reads the token when it starts")
    return 0


def cmd_app_import(ctx: Ctx, args) -> int:
    f = _typed(ctx)
    it = _item(f, args.id)
    if it.kind != "app":
        raise WaterriseError(f"{it.id} is a {it.kind}; comments are imported into an app item")
    where = Path(args.dir).expanduser()
    if not where.is_dir():
        raise WaterriseError(f"{args.dir}: no such folder")
    olds, bad = apps_mod.read_yeet(where)
    if not olds:
        raise WaterriseError(f"no c-….json comments in {args.dir}" + (f" ({len(bad)} unreadable)" if bad else ""))
    if ctx.would(f"import {len(olds)} comments from {args.dir} into {it.id}"):
        return 0
    added: list = []
    answers_mod.update(f.answers_path(it.id), it.id, lambda d: added.extend(apps_mod.import_into(d, olds)))
    ui.ok(it.id, f"{len(added)} imported, {len(olds) - len(added)} already there")
    for name in bad:
        ui.warn(f"{name}: not a comment of yeet's, left out")
    return 0


def _run_lines(args) -> str:
    """An app's run and ready, from `app add --run --ready` (p-waaxaw s6-1)."""
    out = []
    if getattr(args, "run", None):
        out.append("# Started by the service in the main checkout; restarted with your consent in the app.")
        out.append(f"run = {json.dumps(args.run)}")
    if getattr(args, "ready", None):
        out.append(f"ready = {json.dumps(args.ready)}")
    return "".join(x + "\n" for x in out)


VITE_CONFIGS = ("vite.config.ts", "vite.config.mts", "vite.config.js", "vite.config.mjs")


def _vite_home(ctx: Ctx, it) -> Path | None:
    """The folder of the app's vite.config: its source_root's, the one above
    it, or the checkout's."""
    root, _ = check_mod.app_source_root(it)
    for d in [x for x in (root, root.parent if root else None, ctx.root) if x is not None]:
        if d.is_relative_to(ctx.root) and any((d / n).is_file() for n in VITE_CONFIGS):
            return d
    return None


def _set_key(text: str, key: str, value: str, after: str) -> str:
    """`key = "value"` in an item's TOML: replaced, or put after `after`'s line."""
    line = f"{key} = {json.dumps(value)}"
    pat = re.compile(rf"^{key}\s*=.*$", re.M)
    if pat.search(text):
        return pat.sub(lambda _: line, text, count=1)
    anchor = re.compile(rf"^{after}\s*=.*$", re.M).search(text)
    if anchor is None:
        return text.rstrip("\n") + "\n" + line + "\n"
    return text[:anchor.end()] + "\n" + line + text[anchor.end():]


def cmd_app_init(ctx: Ctx, args) -> int:
    """The dev-server plugin, vendored into the project (d-plugin), and the
    app's token; updates the file when it is already there."""
    f = _typed(ctx)
    it = _item(f, args.id)
    if it.kind != "app":
        raise WaterriseError(f"{it.id} is a {it.kind}; only an app has a dev-server plugin")
    name = apps_mod.PLUGINS["vite"]
    if args.to:
        dest = Path(args.to).expanduser()
        dest = (dest if dest.is_absolute() else Path.cwd() / dest).resolve()
        if dest.is_dir() or dest.suffix not in (".mjs", ".js"):
            dest = dest / name
    elif isinstance(it.data.get("plugin"), str):
        dest = (ctx.root / it.data["plugin"]).resolve()
    else:
        home = _vite_home(ctx, it)
        if home is None:
            raise WaterriseError(f"no {VITE_CONFIGS[0]} (or .js, .mjs, .mts) found by {it.id}'s source_root",
                                 hint="say where with --to DIR")
        dest = home / name
    if not dest.is_relative_to(ctx.root):
        raise WaterriseError(f"{dest}: the plugin goes inside the main checkout, {ctx.root}")
    rel = dest.relative_to(ctx.root).as_posix()
    text = apps_mod.plugin_text("vite")
    before = dest.read_text(encoding="utf-8") if dest.is_file() else None
    if ctx.would(f"write {rel}, set plugin in {it.rel} and make {it.id}'s token"):
        return 0
    if before != text:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", newline="\n")
        ui.ok("wrote" if before is None else "updated", rel)
    else:
        ui.ok("current", rel)
    if it.data.get("plugin") != rel:
        src = it.path.read_text(encoding="utf-8")
        it.path.write_text(_set_key(src, "plugin", rel, "source_root"), encoding="utf-8", newline="\n")
        ui.ok(it.id, f"plugin = {rel!r}")
    _, made = apps_mod.make_token(it.id, ctx.root)
    if made:
        ui.ok(it.id, f"a token in {apps_mod.token_path(it.id)}")
    if before is None:
        imp = "./" + name if dest.parent == (_vite_home(ctx, it) or dest.parent) else rel
        ui.note("in vite.config, then start the dev server with WATERRISE_COMMENTS=1:\n"
                f'  import {{ waterriseComments }} from "{imp}";\n'
                f'  const comments = waterriseComments({{ item: "{it.id}" }});\n'
                "  plugins: [react({ babel: comments.babel }), ...comments.plugins]")
    return 0


def cmd_app_add(ctx: Ctx, args) -> int:
    for u in args.url:
        parts = urlsplit(u)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise WaterriseError(f"--url {u!r}: give an http(s) address, e.g. http://localhost:1420")
    if args.ready:
        parts = urlsplit(args.ready)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise WaterriseError(f"--ready {args.ready!r}: give an http(s) address, e.g. http://localhost:1420")
    if args.run is not None and not args.run.strip():
        raise WaterriseError("--run is empty")
    if args.root and (Path(args.root).is_absolute() or ".." in Path(args.root).parts):
        raise WaterriseError(f"--root {args.root!r}: a folder inside the main checkout, relative to it")
    args.kind, args.folder = "app", None
    return cmd_new(ctx, args)


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #

def cmd_check(ctx: Ctx, args) -> int:
    f = _folder(ctx)
    report = check_mod.run(f, git=not args.no_git)
    if not args.no_git:
        check_mod.worktree_warnings(report, ctx.root, ctx.planning, ctx.checkout)
    if args.json:
        _print_json(report.as_json())
    else:
        shown = [x for x in report.findings if x.level != "info" or args.verbose_info]
        last = None
        for x in shown:
            if x.file != last:
                ui.plain(ui.bold(x.file or ctx.disp(f.root)))
                last = x.file
            where = f"line {x.line}: " if x.line else ""
            text = f"  {x.level:5}  {where}{x.message}"
            if x.level == "error":
                ui.plain(ui._wrap("31", text))
            elif x.level == "warn":
                ui.plain(ui._wrap("33", text))
            else:
                ui.plain(ui.dim(text))
        infos = len(report.of("info"))
        if infos and not args.verbose_info:
            ui.plain(ui.dim(f"({infos} note{'s' if infos != 1 else ''} on what waits on whom: "
                            f"{short()} status, or check --all)"))
        label = "planning ok" if not report.errors else "planning check failed"
        counts = f"{report.errors} error(s), {report.warnings} warning(s) — {report.closing()}"
        (ui.ok if not report.errors else ui.warn)(label, counts)
    if report.errors or (args.strict and report.warnings):
        return 1
    return 0


# --------------------------------------------------------------------------- #
# status, show, list
# --------------------------------------------------------------------------- #

def _worktree_line(root: Path, assigned: str | None) -> str | None:
    at = worktrees_mod.where(root, assigned)
    if at is None:
        return None
    return f"worktree: {at['name']}  {at['path']}" + ("  (gone)" if at["gone"] else "")


def _home_line(f: folder_mod.Folder, it: folder_mod.Item) -> str | None:
    """Where an item is read from, when its assignment does not already say so."""
    assigned = f.assignment(it.id)
    if it.home and it.home.name != assigned:
        return f"lives in the worktree {it.home.name}, {it.home.checkout}, on its branch only"
    if not it.home and assigned and assigned != worktrees_mod.MAIN and assigned in f.copies:
        return f"read from the main checkout: {assigned} has no copy of it"
    return None


def _report_comments(f: folder_mod.Folder, plan: folder_mod.Item) -> list[tuple[str, str, str]]:
    """The comments waiting on the agent on a plan's reports (p-ztka5f s3-2):
    those whose `about` names the plan or one of its steps, and those the plan
    names in `related` or `context`. Each as ("report-comment", "<h-id> <c…>",
    text): the local is what `reply` and `resolve` take."""
    if plan.kind != "plan":
        return []
    named = set()
    for key in ("related", "context"):
        refs = plan.data.get(key) or []
        named |= {r.split("/", 1)[0] for r in refs if isinstance(r, str)} if isinstance(refs, list) else set()
    out = []
    for r in f.items:
        if r.kind != "report" or not r.parsed or not r.id:
            continue
        about = str(r.data.get("about") or "").split("/", 1)[0]
        if about != plan.id and r.id not in named:
            continue
        for what, local, text in summarize(r, f.answers(r.id), plan_approval_required=f.plan_approval).for_agent:
            if what == "comment":
                out.append(("report-comment", f"{r.id} {local}", f"on the report {r.title!r}: {text}"))
    return out


def _status_lines(f: folder_mod.Folder, it: folder_mod.Item, root: Path) -> list[str]:
    ans = f.answers(it.id)
    s = summarize(it, ans, plan_approval_required=f.plan_approval, ids=f.by_id())
    lines = [f"{it.id}  {it.folder}/  {it.title}"]
    for line in (_worktree_line(root, f.assignment(it.id)), _home_line(f, it)):
        if line:
            lines.append(f"  {line}")
    p = paused(ans)
    if p:
        lines.append(f"  paused in the page since {p['at']}: finish the step you are on, then wait "
                     "until it is continued")
    if it.kind == "plan" and it.folder != "done":
        lines += [f"  {line}" for line in execution_lines(execution(ans))]
    for what, local, text in s.for_user:
        lines.append(f"  for {f.user}:  {what} {local}  {text}".rstrip())
    for what, local, text in s.for_agent + _report_comments(f, it):
        extra = ""
        if what == "answer":
            a = ans.get("decisions", {}).get(local, {})
            dec = next((d for d in it.decisions() if decision_local(it, d) == local), {})
            labels = [o.get("label") for o in dec.get("option", []) if o.get("id") in (a.get("selected") or [])]
            parts = labels + ([f"own answer: {a['text'].strip()}"] if (a.get("text") or "").strip() else [])
            extra = " → " + " | ".join(parts)
        lines.append(f"  for the agent:  {what} {local}  {text}{extra}".rstrip())
    if s.steps_total:
        owners = ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in sorted(s.by_owner.items()))
        nxt = f"; next: {s.next_step['id']} ({s.next_step.get('by')}) {s.next_step.get('title', '')}" \
            if s.next_step else ""
        lines.append(f"  steps {s.steps_done}/{s.steps_total} done ({owners}){nxt}")
    return lines


def cmd_status(ctx: Ctx, args) -> int:
    f = _typed(ctx)
    items = [_item(f, args.id)] if args.id else [i for i in f.items if i.parsed and i.id]
    if args.json:
        rows = []
        for i in items:
            row = summarize(i, f.answers(i.id), plan_approval_required=f.plan_approval, ids=f.by_id()).as_json()
            # A plan's work includes the comments on its reports, stored and linked.
            row["for_agent"] += [dict(zip(("what", "local", "text"), x)) for x in _report_comments(f, i)]
            rows.append(row | {"answers": f.answers(i.id), "worktree": worktrees_mod.where(ctx.root, f.assignment(i.id)),
                               "home": str((i.home.checkout if i.home else ctx.root))})
        _print_json(rows)
        return 0
    if ctx.checkout is not None and ctx.checkout != ctx.root:
        w = worktrees_mod.here(ctx)
        branch = next((x.branch for x in worktrees_mod.read(ctx.root) if x.main), None)
        ui.plain(f"in the worktree {w.name if w else ctx.checkout.name}, {ctx.checkout}; "
                 f"the main checkout is {ctx.root}" + (f", on {branch}" if branch else ""))
        ui.plain(ui.dim(f"worktree folder: {layout.where_set(worktrees_mod.folder_of(ctx.root))}"))
        if w:
            items.sort(key=lambda i: f.worktree_of(i) != w.name)
    if not args.id:
        items = [i for i in items if i.folder != "done" or
                 summarize(i, f.answers(i.id), plan_approval_required=f.plan_approval, ids=f.by_id()).for_agent]
    if not items:
        ui.ok("nothing open", ctx.disp(f.root))
    for it in items:
        for i, line in enumerate(_status_lines(f, it, ctx.root)):
            ui.plain(ui.bold(line) if i == 0 else line)
    broken = [i.rel for i in f.items if not i.parsed or not i.id]
    if broken:
        ui.warn("cannot read", ", ".join(broken) + f" — {short()} check says why")
    return 0


def _thread_id(ans: dict, given: str) -> str:
    """A comment's id from what was given: its own (c3), or the id it had
    before it was imported (yeet's c-…, p-waaxaw s1-3)."""
    for c in ans.get("comments", []):
        if c.get("id") == given:
            return given
    for c in ans.get("comments", []):
        if c.get("legacy") and c.get("legacy") == given:
            return str(c.get("id"))
    return given


def _show_thread(it: folder_mod.Item, c: dict) -> list[str]:
    """One thread, every message, for `show ID COMMENT`."""
    extra = app_comment_extra(it.id, c) if it.kind == "app" else ""
    out = [f"comment {c.get('id')}" + (f" (was {c['legacy']})" if c.get("legacy") else "")
           + f" · {_thread_state(c)} · on {answers_mod.comment_target(c) or 'the item'}{extra}"]
    for m in answers_mod.messages(c):
        done = " (won't fix)" if m.get("proposed") == "wontfix" else " (done)" if m.get("done") else ""
        out += ["", f"{m.get('by', 'agent')}{done}, {m.get('at')}:", str(m.get("text") or "")
                + answers_mod.ask_line(m) + attachments_mod.line(it.id, m)]
    if c.get("resolved"):
        r = c["resolved"]
        out += ["", f"resolved by {r.get('by')} at {r.get('at')}"]
    return out


def cmd_show(ctx: Ctx, args) -> int:
    f = _typed(ctx)
    it = _item(f, args.id)
    if getattr(args, "comment", None):
        ans = f.answers(it.id)
        cid = _thread_id(ans, args.comment)
        c = next((c for c in ans.get("comments", []) if c.get("id") == cid), None)
        if c is None:
            raise WaterriseError(f"{it.id} has no comment {args.comment}", hint=f"{prog()} show {it.id}")
        if args.json:
            _print_json(c)
        else:
            ui.plain("\n".join(_show_thread(it, c)))
        return 0
    if args.json:
        _print_json({"file": it.rel, "folder": it.folder, "data": it.data, "answers": f.answers(it.id),
                     "worktree": worktrees_mod.where(ctx.root, f.assignment(it.id)),
                     "home": str(it.home.checkout if it.home else ctx.root)})
        return 0
    ans = f.answers(it.id)
    d = it.data
    out = [ui.bold(f"{d.get('title')}"), f"{it.kind} {it.id} · {it.folder}/ · {it.rel}"]
    for line in (_worktree_line(ctx.root, f.assignment(it.id)), _home_line(f, it)):
        if line:
            out.append(line)
    copies = [name for name, c in f.copies.items() if c.get(it.id) and not (it.home and it.home.name == name)]
    if copies:
        out.append(f"read from {it.home.name if it.home else 'the main checkout'}, {it.path}; "
                   f"not from the copies in {', '.join(copies)}")
    if d.get("summary"):
        out += ["", d["summary"]]
    for key in ("why", "subject", "method"):
        if d.get(key):
            out += ["", ui.bold(key.capitalize()), d[key].strip()]
    scope = d.get("scope") or {}
    for key in ("in", "out"):
        if scope.get(key):
            out += ["", ui.bold(f"Scope, {key}")] + [f"  - {x}" for x in scope[key]]
    if d.get("acceptance"):
        out += ["", ui.bold("Acceptance")] + [f"  - {x}" for x in d["acceptance"]]
    for s in it.sections():
        out += ["", ui.bold(f"§ {s.get('title')}") + (f"  [{s['id']}]" if s.get("id") else ""),
                s.get("body", "").strip()]
    for dec in it.decisions():
        local = decision_local(it, dec)
        st = decision_state(dec, ans, local)
        out += ["", ui.bold(f"? {dec.get('question')}") + f"  [{local}, {st}]"]
        rec = dec.get("recommend")
        recs = rec if isinstance(rec, list) else [rec]
        chosen = dec.get("resolved") or (ans.get("decisions", {}).get(local, {}).get("selected") or [])
        for o in dec.get("option", []):
            mark = "x" if o.get("id") in chosen else " "
            star = " ★" if o.get("id") in recs else ""
            out.append(f"  [{mark}] {o.get('id')}: {o.get('label')}{star}")
        if dec.get("because"):
            out.append(f"      recommended because: {dec['because']}")
        if dec.get("outcome"):
            out.append(f"      outcome: {dec['outcome']}")
    marks = {"open": "[ ]", "active": "[~]", "done": "[x]", "blocked": "[!]", "dropped": "[-]"}
    for ph in it.phases():
        out += ["", ui.bold(f"{ph.get('id')}: {ph.get('title')}")]
        for s in ph.get("step", []):
            gate = ""
            if s.get("gate"):
                gate = f"  gate: {step_approval(s, ans).status}"
            out.append(f"  {marks.get(s.get('state', 'open'), '[?]')} {s.get('id')} ({s.get('by')}) "
                       f"{s.get('title')}{gate}")
            if s.get("reason"):
                out.append(f"      {s.get('state')}: {s['reason']}")
    for fnd in it.findings():
        out.append(f"  {fnd.get('id')} [{fnd.get('severity')}, {fnd.get('state', 'open')}] {fnd.get('title')}")
    for c in ans.get("comments", []):
        extra = app_comment_extra(it.id, c) if it.kind == "app" else ""
        out.append(f"  comment {c.get('id')} ({_thread_state(c)}) on {answers_mod.comment_target(c) or 'the item'}: "
                   f"{c.get('text')}{attachments_mod.line(it.id, c)}{extra}")
        for r in (c.get("replies") or [])[-3:]:
            done = " (won't fix)" if r.get("proposed") == "wontfix" else " (done)" if r.get("done") else ""
            out.append(f"      {r.get('by', 'agent')}{done}: {r.get('text')}"
                       f"{answers_mod.ask_line(r)}{attachments_mod.line(it.id, r)}")
    ui.plain("\n".join(out))
    return 0


def _picture(it: folder_mod.Item, c: dict) -> str | None:
    """Where an app comment's picture is on this machine, if it has one."""
    a = c.get("anchor") if isinstance(c.get("anchor"), dict) else {}
    if it.kind != "app" or not a.get("picture"):
        return None
    where = attachments_mod.path(it.id, a["picture"])
    return str(where) if where is not None else None


def _thread_state(c: dict) -> str:
    who = answers_mod.waits_on(c)
    return "resolved" if who is None else "for you" if who == "agent" else "answered"


def _folders_for(ctx: Ctx, everywhere: bool) -> list[tuple[str, folder_mod.Folder]]:
    if not everywhere:
        return [(ctx.name, _typed(ctx))]
    out = []
    for r in client.registry():
        planning = Path(r.get("planning") or Path(r["path"]) / "planning")
        if planning.is_dir():
            out.append((r.get("slug") or r.get("name") or r["path"], folder_mod.read(planning, central.git_root(r))))
    if not out:
        raise WaterriseError("no repository is registered", hint=f"{prog()} serve (in each)")
    return out


def cmd_list(ctx: Ctx, args) -> int:
    rows: list[dict] = []
    for repo, f in _folders_for(ctx, args.everywhere):
        for it in f.items:
            if not it.parsed or not it.id:
                continue
            ans = f.answers(it.id)
            if args.worktree and f.worktree_of(it) != args.worktree:
                continue
            base = {"repo": repo, "item": it.id, "folder": it.folder}
            if args.what == "items":
                s = summarize(it, ans, plan_approval_required=f.plan_approval, ids=f.by_id())
                if not args.all and it.folder == "done":
                    continue
                rows.append(base | {"worktree": f.worktree_of(it), "kind": it.kind, "title": it.title,
                                    "done": s.steps_done,
                                    "total": s.steps_total, "for_user": len(s.for_user),
                                    "for_agent": len(s.for_agent)})
            elif args.what == "decisions":
                for dec in it.decisions():
                    local = decision_local(it, dec)
                    st = decision_state(dec, ans, local)
                    if st == "resolved" and not args.all:
                        continue
                    a = ans.get("decisions", {}).get(local, {})
                    rec = dec.get("recommend")
                    rows.append(base | {"local": local, "state": st, "question": dec.get("question"),
                                        "options": [{"id": o.get("id"), "label": o.get("label")}
                                                    for o in dec.get("option", [])],
                                        "recommend": rec if isinstance(rec, list) else ([rec] if rec else []),
                                        "because": dec.get("because"), "answer": a or None,
                                        "resolved": dec.get("resolved"), "outcome": dec.get("outcome")})
            elif args.what in ("steps", "approvals"):
                for s in it.steps():
                    state = s.get("state", "open")
                    if args.by and s.get("by") != args.by:
                        continue
                    if args.what == "approvals":
                        if not s.get("gate"):
                            continue
                        a = step_approval(s, ans)
                        if not args.all and (state in DONE_STEP or a.ok):
                            continue
                        rows.append(base | {"local": s.get("id"), "state": state, "title": s.get("title"),
                                            "approval": a.status, "line": a.line(f.user)})
                    else:
                        if not args.all and state in DONE_STEP:
                            continue
                        rows.append(base | {"local": s.get("id"), "state": state, "by": s.get("by"),
                                            "gate": bool(s.get("gate")), "title": s.get("title")})
            elif args.what == "comments":
                # A linked report's comments name its file on disk (p-ztka5f s2-4).
                linked_file = None
                if it.kind == "report" and "source" in it.data and ans.get("comments"):
                    path = check_mod.linked_source(it, f)[0]
                    linked_file = str(path) if path is not None else None
                for c in ans.get("comments", []):
                    if c.get("resolved") and not args.all:
                        continue
                    rows.append(base | {"local": c.get("id"), "on": c.get("on"), "text": c.get("text"),
                                        "anchor": c.get("anchor"), "target": answers_mod.comment_target(c),
                                        "files": attachments_mod.listed(it.id, c),
                                        "linked_file": linked_file,
                                        "replies": c.get("replies") or [], "waits_on": answers_mod.waits_on(c),
                                        "state": _thread_state(c), "resolved": c.get("resolved"),
                                        "claimed": c.get("claimed"),
                                        "picture": _picture(it, c)})
            elif args.what == "findings":
                for fnd in it.findings():
                    if fnd.get("state", "open") != "open" and not args.all:
                        continue
                    rows.append(base | {"local": fnd.get("id"), "state": fnd.get("state", "open"),
                                        "severity": fnd.get("severity"), "title": fnd.get("title")})
    if args.json:
        _print_json(rows)
        return 0
    if not rows:
        ui.ok(f"no {'' if args.all else 'open '}{args.what}")
        return 0
    prefix = (lambda r: f"{r['repo']}:") if args.everywhere else (lambda r: "")
    for r in rows:
        ref = prefix(r) + r["item"] + (f"/{r['local']}" if r.get("local") else "")
        if args.what == "items":
            waits = []
            if r["for_user"]:
                waits.append(f"{r['for_user']} for the user")
            if r["for_agent"]:
                waits.append(f"{r['for_agent']} for the agent")
            prog = f"{r['done']}/{r['total']}" if r["total"] else "-"
            ui.plain(f"{ref:24} {r['folder']:12} {r['kind']:9} {prog:>6}  {r['title']}"
                     + (f"  [{r['worktree']}]" if r["worktree"] else "")
                     + (ui.dim("  (" + ", ".join(waits) + ")") if waits else ""))
        elif args.what == "decisions":
            ui.plain(ui.bold(f"{ref}  [{r['state']}]  {r['question']}"))
            chosen = r["resolved"] or ((r["answer"] or {}).get("selected") or [])
            for o in r["options"]:
                star = " ★" if o["id"] in r["recommend"] else ""
                mark = "x" if o["id"] in chosen else " "
                ui.plain(f"    [{mark}] {o['id']}: {o['label']}{star}")
            if r["because"] and r["state"] != "resolved":
                ui.plain(ui.dim(f"        recommended because: {r['because']}"))
            if r["answer"] and (r["answer"].get("text") or "").strip():
                ui.plain(f"        own answer: {r['answer']['text'].strip()}")
            if r["outcome"]:
                ui.plain(ui.dim(f"        outcome: {r['outcome']}"))
        elif args.what == "steps":
            gate = " gate" if r["gate"] else ""
            ui.plain(f"{ref:28} {r['state']:8} {r['by']:5}{gate:5}  {r['title']}")
        elif args.what == "approvals":
            ui.plain(f"{ref:28} {r['approval']:11} {r['title']}")
        elif args.what == "comments":
            ui.plain(f"{ref:28} {r['state']:8} on {r['target'] or 'the item'}: {r['text']}"
                     f"{' [linked file: ' + r['linked_file'] + ']' if r.get('linked_file') else ''}"
                     f"{attachments_mod.line(r['item'], {'files': r['files']})}")
            for m in r["replies"][-2:]:
                ui.plain(ui.dim(f"{'':28}   {m.get('by', 'agent')}{' (done)' if m.get('done') else ''}: {m.get('text')}"
                                f"{answers_mod.ask_line(m)}{attachments_mod.line(r['item'], m)}"))
        elif args.what == "findings":
            ui.plain(f"{ref:28} {r['severity']:8} {r['state']:9} {r['title']}")
    return 0


# --------------------------------------------------------------------------- #
# move, gate, resolve, convert
# --------------------------------------------------------------------------- #

def cmd_move(ctx: Ctx, args) -> int:
    f = _typed(ctx)
    it = _item(f, args.id)
    if args.folder == it.folder:
        ui.ok(f"{it.id} is already in {it.folder}/")
        return 0
    why = check_mod.folder_rules(it, args.folder, f.answers(it.id), plan_approval_required=f.plan_approval)
    if why:
        raise WaterriseError(f"{it.id} cannot move to {args.folder}/: " + "; ".join(why),
                          hint=f"{prog()} status " + it.id)
    target = f.move_target(it, args.folder)
    if target.exists():
        raise WaterriseError(f"{ctx.disp(target)} exists")
    if ctx.would(f"move {ctx.disp(it.path)} to {ctx.disp(target)}"):
        return 0
    f.move(it, args.folder)
    ui.ok(f"{it.id} → {args.folder}/", ctx.disp(target))
    return 0


def cmd_gate(ctx: Ctx, args) -> int:
    f = _typed(ctx)
    it = _item(f, args.id)
    ans = f.answers(it.id)
    if args.step:
        step = next((s for s in it.steps() if s.get("id") == args.step), None)
        if step is None:
            raise WaterriseError(f"{it.id} has no step {args.step}")
        if not step.get("gate"):
            ui.ok(f"{it.id}/{args.step}", "has no gate; it needs no approval")
            return 0
        a = step_approval(step, ans)
        what = f"{it.id}/{args.step}"
    else:
        if it.kind != "plan":
            raise WaterriseError(f"{it.id} is a {it.kind}; only a plan is approved as a whole")
        a = plan_approval(it, ans)
        what = f"{it.id} (the plan)"
    line = f"{what}: {a.line(f.user)}"
    at = worktrees_mod.where(ctx.root, f.assignment(it.id))
    if at and ctx.checkout is not None:
        ui.note(f"run in {ctx.checkout}; {it.id} is assigned to {at['name']}, {at['path']}")
    if a.ok:
        ui.ok("gate open", line)
        return 0
    ui.warn("gate closed", line)
    ui.note(f"stop here and ask; the approval is given in the page ({prog()} serve)")
    return 1


def cmd_resolve(ctx: Ctx, args) -> int:
    """Say a comment is dealt with: a reply marked done, with what was done.
    The thread stays open until the user resolves it in the page."""
    f = _typed(ctx)
    it = _item(f, args.id)
    ans = f.answers(it.id)
    args.comment = _thread_id(ans, args.comment)
    if not any(c.get("id") == args.comment for c in ans.get("comments", [])):
        raise WaterriseError(f"{it.id} has no comment {args.comment}", hint=f"{prog()} status {it.id}")
    note = (args.note or "").strip()
    if not note:
        raise WaterriseError("say what was done about it: --note TEXT")
    if ctx.would(f"mark comment {args.comment} of {it.id} as handled"):
        return 0

    msg = {"by": "agent", "text": note, "at": answers_mod.now(), "done": True}
    if getattr(args, "wontfix", False):
        # Changed nothing on purpose (p-waaxaw d-status): the user sees it as
        # "won't fix" and confirms it by resolving the thread.
        msg["proposed"] = "wontfix"

    def change(d: dict) -> None:
        for c in d.get("comments", []):
            if c.get("id") == args.comment:
                c.setdefault("replies", []).append(msg)
                answers_mod.release(c)
                answers_mod.release_leases(d, args.comment)
    answers_mod.update(f.answers_path(it.id), it.id, change)
    ui.ok(f"{it.id} {args.comment}", ("won't fix, proposed" if msg.get("proposed") else "handled")
          + "; the user resolves it in the page")
    return 0


def cmd_claim(ctx: Ctx, args) -> int:
    """Take a thread to work it, so no other agent does (p-waaxaw d-status).
    Refused while another agent holds it, unless --take; `reply` and `resolve`
    release it, as --release does."""
    f = _typed(ctx)
    it = _item(f, args.id)
    ans = f.answers(it.id)
    args.comment = _thread_id(ans, args.comment)
    if not any(c.get("id") == args.comment for c in ans.get("comments", [])):
        raise WaterriseError(f"{it.id} has no comment {args.comment}", hint=f"{prog()} status {it.id}")
    who = (args.agent or "").strip() or answers_mod.claimer()
    if ctx.would(f"{'release' if args.release else 'claim'} comment {args.comment} of {it.id}"):
        return 0
    taken: dict = {}

    def change(d: dict) -> None:
        for c in d.get("comments", []):
            if c.get("id") != args.comment:
                continue
            if args.release:
                held = c.get("claimed") or {}
                if held and held.get("by") != who and not args.take:
                    raise answers_mod.Claimed(f"{args.comment} is claimed by {held.get('by')}, not {who}")
                answers_mod.release(c)
                answers_mod.release_leases(d, args.comment)
            else:
                taken["from"] = answers_mod.claim(c, who, take=args.take)
    try:
        answers_mod.update(f.answers_path(it.id), it.id, change)
    except answers_mod.Claimed as e:
        raise WaterriseError(str(e), hint="work another thread, or --take it over if that agent is gone") from None
    except ValueError as e:
        raise WaterriseError(str(e)) from None
    if args.release:
        ui.ok(f"{it.id} {args.comment}", "released")
    else:
        prev = taken.get("from")
        ui.ok(f"{it.id} {args.comment}", f"claimed by {who}" + (f", taken over from {prev.get('by')}" if prev else ""))
    return 0


def cmd_lease(ctx: Ctx, args) -> int:
    """Lease files for a thread before changing them (p-waaxaw d-parallel):
    the agents of an app's threads share one checkout. Refused while another
    thread holds one; reply and resolve release them, as --release does."""
    f = _typed(ctx)
    it = _item(f, args.id)
    ans = f.answers(it.id)
    args.comment = _thread_id(ans, args.comment)
    if not any(c.get("id") == args.comment for c in ans.get("comments", [])):
        raise WaterriseError(f"{it.id} has no comment {args.comment}", hint=f"{prog()} status {it.id}")
    paths = []
    for raw in args.files:
        p = Path(raw).expanduser()
        p = Path(os.path.normpath(p if p.is_absolute() else Path.cwd() / p))
        if not p.is_relative_to(ctx.root):
            raise WaterriseError(f"{raw}: not a file in the main checkout, {ctx.root}")
        paths.append(p.relative_to(ctx.root).as_posix())
    if not paths and not args.release:
        raise WaterriseError("name the files to lease", hint=f"{prog()} lease {it.id} {args.comment} src/App.tsx")
    who = (args.agent or "").strip() or answers_mod.claimer()
    if ctx.would(f"{'release' if args.release else 'lease'} {', '.join(paths) or 'every lease'} for {args.comment}"):
        return 0
    got: dict = {}

    def change(d: dict) -> None:
        if args.release:
            got["gone"] = answers_mod.release_leases(d, args.comment, paths or None)
        else:
            got["taken"] = answers_mod.lease(d, args.comment, who, paths)
            got["all"] = answers_mod.leases_of(d, args.comment)
    try:
        answers_mod.update(f.answers_path(it.id), it.id, change)
    except answers_mod.Leased as e:
        raise WaterriseError(str(e), hint="wait for that thread, or tell the coordinator, which queues this "
                                          "thread behind it") from None
    if args.release:
        ui.ok(f"{it.id} {args.comment}", "released " + (", ".join(got["gone"]) or "nothing: it held no lease"))
        return 0
    for old in got["taken"]:
        ui.note(f"{old['path']}: taken over from {old.get('thread')} ({old.get('by')}), whose lease had lapsed")
    ui.ok(f"{it.id} {args.comment}", f"{who} holds " + ", ".join(got["all"]))
    return 0


def cmd_reply(ctx: Ctx, args) -> int:
    """The agent's answer in a comment's thread. The thread waits on the user
    then, who answers in it or resolves it."""
    f = _typed(ctx)
    it = _item(f, args.id)
    ans = f.answers(it.id)
    args.comment = _thread_id(ans, args.comment)
    if not any(c.get("id") == args.comment for c in ans.get("comments", [])):
        raise WaterriseError(f"{it.id} has no comment {args.comment}", hint=f"{prog()} status {it.id}")
    text = " ".join(args.text).strip() if isinstance(args.text, list) else str(args.text or "").strip()
    if not text:
        raise WaterriseError("a reply needs text")
    # A question with options (amos, 2026-12-05, p-ztka5f c3): the user picks
    # in the page, and the pick comes back as their next message.
    options = [o.strip() for o in (getattr(args, "option", None) or [])]
    multiple = bool(getattr(args, "multiple", False))
    if multiple and not options:
        raise WaterriseError("--multiple needs options: --option LABEL --option LABEL")
    if options and (len(options) < 2 or not all(options)):
        raise WaterriseError("a question needs two or more options, none empty")
    if len(set(options)) != len(options):
        raise WaterriseError("two options have the same label")
    if len(options) > answers_mod.ASK_MAX:
        raise WaterriseError(f"at most {answers_mod.ASK_MAX} options")
    if ctx.would(f"reply to comment {args.comment} of {it.id}"):
        return 0
    msg = {"text": text, "at": answers_mod.now(), "by": "agent"}
    if options:
        msg["ask"] = {"options": options, "multiple": multiple}

    def change(d: dict) -> None:
        for c in d.get("comments", []):
            if c.get("id") == args.comment:
                c.setdefault("replies", []).append(msg)
                answers_mod.release(c)
                answers_mod.release_leases(d, args.comment)
    answers_mod.update(f.answers_path(it.id), it.id, change)
    ui.ok(f"{it.id} {args.comment}", "asked; the user picks in the page" if options else "answered")
    return 0


def _agent_step(f: folder_mod.Folder, item_id: str, step: str) -> folder_mod.Item:
    """The plan and its agent step a protocol belongs to, or an error naming what is wrong."""
    it = _item(f, item_id)
    if it.kind != "plan":
        raise WaterriseError(f"{it.id} is a {it.kind}; protocols belong to a plan's steps")
    s = next((s for s in it.steps() if s.get("id") == step), None)
    if s is None:
        raise WaterriseError(f"{it.id} has no step {step}",
                             hint="its steps: " + ", ".join(str(x.get("id")) for x in it.steps()))
    if s.get("by") != "agent":
        raise WaterriseError(f"{it.id}/{step} is the user's; protocols are the agent's",
                             hint="the user reports on their steps in comments")
    return it


def _in_place(ctx: Ctx, f: folder_mod.Folder, it: folder_mod.Item) -> None:
    """Stop or warn when an assigned plan is worked on from the wrong place."""
    warning = worktrees_mod.placed(ctx, it, f.assignment(it.id))
    if warning:
        ui.warn("elsewhere", warning)


def cmd_note(ctx: Ctx, args) -> int:
    from . import protocol
    f = _typed(ctx)
    it = _agent_step(f, args.id, args.step)
    _in_place(ctx, f, it)
    text = " ".join(args.text) if args.text and args.text != ["-"] else sys.stdin.read()
    if not text.strip():
        raise WaterriseError("nothing to note", hint=f"{prog()} note {it.id} {args.step} TEXT, or the text on stdin")
    if ctx.would(f"note in {ctx.disp(protocol.path_for(f.root, it.id, args.step))}"):
        return 0
    protocol.Protocol(f.root, it.id, args.step).note(text)
    return 0


def cmd_stopped(ctx: Ctx, args) -> int:
    """The agent's answer to the overview's "Stop work and push current state"."""
    from . import hook, stops
    it = _item(_typed(ctx), args.id)
    note = args.note.strip()
    if not note:
        raise WaterriseError("say where the work stands: --note TEXT")
    if not any(stops.same(e, ctx.root, it.id) for e in stops.pending()):
        raise WaterriseError(f"nobody asked the agent on {it.id} to stop",
                             hint="it answers \"Stop work and push current state\" on the overview")
    if ctx.would(f"say that the work on {it.id} is saved"):
        return 0
    stops.stopped(ctx.root, it.id, note, hook._ancestors(os.getpid()))
    ui.ok(f"{it.id} stopped", "the page says its state is saved")
    return 0


def cmd_run(ctx: Ctx, args) -> int:
    from . import protocol
    f = _typed(ctx)
    it = _agent_step(f, args.id, args.step)
    _in_place(ctx, f, it)
    argv = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not argv:
        raise WaterriseError("no command to run", hint=f"{prog()} run {it.id} {args.step} -- COMMAND ...")
    if ctx.would(f"run {' '.join(argv)} into {ctx.disp(protocol.path_for(f.root, it.id, args.step))}"):
        return 0
    return protocol.Protocol(f.root, it.id, args.step).run(argv)


def _state_and_subdir(src: Path, root: Path) -> tuple[str, str]:
    """The state folder a source sits in, and the subfolders below it: done/coverage/x.md → done, coverage."""
    try:
        parts = src.parent.relative_to(root).parts
    except ValueError:
        return "draft", ""
    if parts and parts[0] in STATE_FOLDERS:
        return parts[0], "/".join(parts[1:])
    return "draft", ""


def cmd_convert(ctx: Ctx, args) -> int:
    f = _folder(ctx)
    if not f.typed:
        raise WaterriseError(f"{ctx.disp(f.root)} is not a typed planning folder", hint=f"{prog()} init")
    src = Path(args.file).expanduser()
    src = (src if src.is_absolute() else Path.cwd() / src).resolve()
    if not src.is_file():
        raise WaterriseError(f"no such file: {args.file}")
    try:
        rel_src = src.relative_to(f.root).as_posix()
    except ValueError:
        rel_src = str(src)
    name = src.stem
    if src.suffix == ".md":
        draft = convert_mod.from_markdown(src.read_text(encoding="utf-8"), name)
    elif src.suffix == ".html":
        answers_file = src.with_name(f"{name}.answers.json")
        raw = None
        if answers_file.is_file():
            try:
                raw = json.loads(answers_file.read_text(encoding="utf-8"))
            except ValueError:
                ui.warn("ignored", f"{ctx.disp(answers_file)} is not JSON")
        draft = convert_mod.from_form(src.read_text(encoding="utf-8"), name,
                                      raw, answers_file.name if raw else "",
                                      done_by=f.user if "done" in _state_and_subdir(src, f.root)[0] else "")
    else:
        raise WaterriseError("convert reads a Markdown plan (.md) or a prototype form (.html)")
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-") or "converted"
    folder, subdir = _state_and_subdir(src, f.root)
    target = f.root / folder / subdir / f"{slug}.toml"
    if target.exists():
        raise WaterriseError(f"{ctx.disp(target)} exists")
    item_id = new_id("plan", {i.id for i in f.items} | set(f.answer_files))
    text = draft.render(item_id, _dt.date.today(), rel_src, _schema_ref(target, f.root))
    if ctx.would(f"write {ctx.disp(target)}" + (f" and answers/{item_id}.json" if draft.answers else "")):
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    if draft.answers:
        def change(d: dict) -> None:
            d.setdefault("decisions", {}).update(draft.answers)
        answers_mod.update(f.answers_path(item_id), item_id, change)
    ui.ok(item_id, f"{ctx.disp(target)} from {ctx.disp(src)}")
    if draft.answers:
        ui.ok("answers carried over", f"{len(draft.answers)} into answers/{item_id}.json, each marked with its source")
    ui.note("a skeleton: read it against the source, fill in recommendations, owners and gates, run "
            f"{short()} check, then delete the source")
    return 0


# --------------------------------------------------------------------------- #
# serve, service, forget
# --------------------------------------------------------------------------- #

def cmd_serve(ctx: Ctx, args) -> int:
    root = planning_dir(ctx)
    if not root.is_dir():
        raise WaterriseError(f"no planning folder at {ctx.disp(root)}", hint=_no_folder_hint(ctx))
    if ctx.would(f"make sure the planning service runs, and register {ctx.root}"):
        return 0
    running, what = client.ensure(args.port)
    entry = client.register(running, ctx.root, root, ctx.name, home=ctx.home)
    url = f"http://127.0.0.1:{running.port}/r/{entry['slug']}/"
    if what != "running":
        ui.ok(f"planning service {what}", f"port {running.port}, {running.version}")
    ui.ok(ctx.name, url)
    f = folder_mod.read(root, ctx.git_root or ctx.root)
    waiting = [(it, summarize(it, f.answers(it.id), plan_approval_required=f.plan_approval, ids=f.by_id()))
               for it in f.items if it.parsed and it.id]
    for it, s in waiting:
        if s.for_user:
            ui.plain(f"  {len(s.for_user)} waiting on {f.user}: "
                     f"http://127.0.0.1:{running.port}/r/{entry['slug']}/i/{it.id}  {it.title}")
    if args.open:
        import webbrowser

        webbrowser.open(url)
    return 0


# --------------------------------------------------------------------------- #
# open: a linked report for an HTML file in the project (p-ztka5f s2-3)
# --------------------------------------------------------------------------- #

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)


def _html_title(path: Path) -> str | None:
    """The file's <title>, unescaped and on one line; None without one."""
    import html

    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = fh.read(65536)
    except OSError:
        return None
    m = _TITLE_RE.search(head)
    title = " ".join(html.unescape(m.group(1)).split()) if m else ""
    return title[:200] or None


def _is_project(c: Ctx) -> bool:
    """A project `open` may write to: registered, or with a typed planning folder."""
    return c.registered or folder_mod.read(c.planning, c.git_root or c.root).typed


def _open_project(ctx: Ctx, file: Path, given: str | None) -> Ctx:
    """The project a linked report on `file` belongs to: --project's (a slug or
    a path); else the file's own (the registered project it is in, or the git
    checkout it is in when that has a planning folder); else the one the
    command runs in. In none of them: refused (outside = refuse, p-ztka5f)."""
    if given:
        entry = next((e for e in client.registry() if e.get("slug") == given), None)
        if entry is not None:
            return context_resolve(Path(entry["path"]))
        path = Path(given).expanduser()
        if not path.is_dir():
            raise WaterriseError(f"--project {given}: no registered project has that slug, and it is no directory",
                                 hint=f"{prog()} projects lists them")
        c = context_resolve(_project_path(path.resolve()))
        if not _is_project(c):
            raise WaterriseError(f"--project {given}: {c.root} is not a project (no planning folder, not registered)",
                                 hint=f"{prog()} init there, or {prog()} projects add")
        return c
    entry = _registered_entry(file)
    if entry is not None:
        return context_resolve(Path(entry["path"]))
    place = locate(file.parent)
    if place is not None:
        c = context_resolve(place.main)
        if _is_project(c):
            return c
    if _is_project(ctx):
        return ctx
    raise WaterriseError(f"{file} is in no project",
                         hint=f"pass --project SLUG|PATH, or run it inside a project ({prog()} projects lists them)")


def context_resolve(path: Path) -> Ctx:
    from .context import resolve

    return resolve(path, env=False)


def _registered_entry(path: Path) -> dict | None:
    """The deepest registered project whose checkout holds `path`."""
    best = None
    for e in client.registry():
        try:
            root = Path(e["path"]).resolve()
        except (OSError, RuntimeError):
            continue
        if path.is_relative_to(root) and (best is None or len(root.parts) > len(Path(best["path"]).parts)):
            best = e
    return best


def _sidecar_name(file: Path, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", file.stem.lower()).strip("-") or "report"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def cmd_open(ctx: Ctx, args) -> int:
    given = Path(args.file).expanduser()
    if not given.is_absolute():
        given = Path.cwd() / given
    if not given.is_file():
        raise WaterriseError(f"{args.file}: no such file")
    file = given.resolve()
    if file.suffix.lower() not in check_mod.LINKED_SUFFIXES:
        raise WaterriseError(f"{args.file} is not an .html file; a linked report is an HTML page")
    # A linked report's source is read from the main checkout. A file in a
    # linked worktree is that worktree's, which the main checkout may not have
    # or may have otherwise: refused rather than linked to another file.
    for p in dict.fromkeys((given, file)):
        place = locate(p.parent)
        if place is not None and place.linked:
            there = place.in_main(p)
            raise WaterriseError(
                f"{args.file} is in the worktree {place.top}; a linked report's source is read from the main checkout",
                hint=(f"open it there: {prog()} open {there}" if there.is_file()
                      else "merge it into the main checkout first, then open it there"))
    c = _open_project(ctx, file, args.project)
    c.dry_run, c.verbose, c.args = ctx.dry_run, ctx.verbose, args
    f = _folder(c)
    if not f.typed:
        raise WaterriseError(f"{c.disp(f.root)} is not a typed planning folder", hint=f"{prog()} init")
    root = c.root.resolve()
    if file.is_relative_to(root):
        source = file.relative_to(root).as_posix()
    elif c.home == "central":
        source = str(file)
    else:
        raise WaterriseError(f"{file} is outside {c.name}'s checkout ({root}); a linked report's source is in it",
                             hint="pass --project for the project it is in, or copy it into this one")
    # The report whose source is this file already, else a new one.
    it = next((r for r in f.items if r.kind == "report" and r.parsed and "source" in r.data
               and check_mod.linked_source(r, f)[0] == file), None)
    if it is not None:
        item_id = it.id
        ui.ok(item_id, f"{c.disp(it.path)} (exists)")
    else:
        plan = f.get(args.about.split("/")[0]) if args.about else None
        local = args.about.split("/", 1)[1] if args.about and "/" in args.about else None
        if args.about and (plan is None or plan.kind != "plan" or (local is not None and not LOCAL_RE.match(local))):
            raise WaterriseError(f"--about {args.about}: no plan has that id", hint=f"{prog()} list")
        reports = f.root / REPORTS_FOLDER
        taken_names = {p.stem for p in reports.glob("*")} if reports.is_dir() else set()
        name = _sidecar_name(file, taken_names)
        path = reports / f"{name}.toml"
        item_id = new_id("report", {i.id for i in f.items} | set(f.answer_files))
        title = args.title or _html_title(file) or file.stem
        text = (HERE / "templates" / "report.toml").read_text(encoding="utf-8")
        text = (text.replace("{id}", item_id).replace("{title}", title.replace("\\", "\\\\").replace('"', '\\"'))
                .replace("{today}", _dt.date.today().isoformat())
                .replace("{schema}", _schema_ref(path, f.root)))
        about = f'about = "{args.about}"' if args.about else '# about = "p-xxxxxx"'
        text = text.replace('# about = "p-xxxxxx"', about + "\n# The page, in the project: read from disk, never copied.\n"
                            f"source = {json.dumps(source, ensure_ascii=False)}")
        if c.would(f"write {c.disp(path)} ({item_id}), linked to {source}"):
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        again = folder_mod.read(f.root, f.repo)
        made = again.get(item_id)
        doc, why = check_mod.linked_source(made, again) if made is not None else (None, "it cannot be read back")
        if doc != file:
            path.unlink()
            raise WaterriseError(f"{args.file} cannot be linked: {why or 'its source resolves elsewhere'}")
        ui.ok(item_id, f"{c.disp(path)}, linked to {source}")
        if c.home == "central" and c.slug:
            central.commit(c.slug, f"{c.slug}: open {source}")
    if c.dry_run:
        return 0
    running, what = client.ensure(args.port)
    entry = client.register(running, c.root, f.root, c.name, home=c.home)
    url = f"http://127.0.0.1:{running.port}/r/{entry['slug']}/i/{item_id}"
    if what != "running":
        ui.ok(f"planning service {what}", f"port {running.port}, {running.version}")
    ui.plain(url)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    return 0


def cmd_service(ctx: Ctx, args) -> int:
    action = args.action or "status"
    running = client.find(args.port)
    if action == "status":
        if not running:
            ui.note(f"the planning service is not running ({prog()} serve starts it)")
            return 1
        info = client.service_info() or {}
        ui.ok("planning service", f"http://127.0.0.1:{running.port}/  {running.version}, api {running.api}, "
                                  f"pid {running.health.get('pid')}, since {info.get('started', '?')}")
        for r in client.registry():
            gone = "" if Path(r["path"]).exists() else "  (missing)"
            ui.plain(f"  {r.get('slug'):28} {r['path']}{gone}")
        return 0
    if action == "run":
        # In the foreground, for the systemd unit and Windows' Run value: the
        # same service `serve` starts detached, with its log on stderr.
        if running:
            raise WaterriseError(f"the planning service already runs on port {running.port}",
                                 hint=f"{prog()} service stop, first")
        from . import service as service_mod

        client.token()
        if sys.stderr is None:
            # pythonw.exe, as the Run value starts it at logon, has no stdout
            # or stderr: the log goes where `serve`'s goes, or the service's
            # first line would end it (2026-10-21, in the Windows VM).
            log = client.state_dir() / "service.log"
            client._rotate(log)
            sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)
        service_mod.main([str(client.wanted_port(args.port)), str(client.state_dir())])
        return 0
    if action == "logs":
        log = client.state_dir() / "service.log"
        if not log.exists():
            ui.note("no log yet")
            return 0
        ui.plain("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-args.lines:]))
        return 0
    if action == "stop":
        if not running:
            ui.note("the planning service is not running")
            return 0
        if ctx.would(f"stop the planning service on port {running.port}"):
            return 0
        client.stop(running)
        ui.ok("stopped", f"port {running.port}")
        return 0
    if action == "start":
        if running:
            ui.ok("planning service", f"runs already: http://127.0.0.1:{running.port}/  {running.version}")
            return 0
        if ctx.would("start the planning service"):
            return 0
        if _by_systemd():
            boot.systemctl("start", boot.UNIT)
            running = _answering(args.port)
        else:
            running, _ = client.ensure(args.port)
        ui.ok("started", f"http://127.0.0.1:{running.port}/  {running.version}")
        return 0
    if action == "restart":
        if ctx.would("restart the planning service"):
            return 0
        if _by_systemd() and (running is None or boot.active()):
            # The unit's service is restarted by the unit: stopped and started
            # here, it came back detached and systemd took it for stopped
            # (2026-11-18).
            before = running.health.get("instance") if running else None
            boot.systemctl("restart", boot.UNIT)
            running = _answering(args.port, other_than=before)
        else:
            port = running.port if running else args.port
            if running:
                client.stop(running)
            running, _ = client.ensure(port)
        ui.ok("restarted", f"http://127.0.0.1:{running.port}/  {running.version}")
        return 0
    raise WaterriseError(f"unknown action {action}")


def _by_systemd() -> bool:
    """Whether the service is systemd's to start and stop: `install --boot` wrote its unit."""
    return not dirs.WINDOWS and boot.installed() and shutil.which("systemctl") is not None


def _answering(port: int | None, other_than: str | None = None, wait: float = 20.0) -> client.Running:
    """The service, once it answers (and is not the instance it was before)."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        running = client.find(port)
        if running and running.health.get("instance") != other_than:
            return running
        time.sleep(0.2)
    raise WaterriseError(f"{boot.UNIT} did not answer within {wait:.0f} s",
                         hint=f"{prog()} service logs, or journalctl --user -u {boot.UNIT}")


def _project_path(path: Path) -> Path:
    """A path a user named as a project: a linked worktree means its main checkout."""
    place = locate(path) if path.is_dir() else None
    return place.in_main(path) if place else path


def cmd_forget(ctx: Ctx, args) -> int:
    repo = _project_path(Path(args.path).resolve()) if args.path else ctx.root
    running = client.find()
    if not running:
        raise WaterriseError("the planning service is not running")
    if ctx.would(f"unregister {repo}"):
        return 0
    if client.forget(running, repo):
        ui.ok("forgotten", str(repo))
        return 0
    raise WaterriseError(f"{repo} is not registered", hint=f"{prog()} service")


# --------------------------------------------------------------------------- #
# worktrees
# --------------------------------------------------------------------------- #

def cmd_assign(ctx: Ctx, args) -> int:
    if bool(args.name) == bool(args.none):
        raise WaterriseError("say where: a worktree's name, or --none",
                             hint=f"{prog()} worktree list")
    f = _typed(ctx)
    it = _item(f, args.id)
    if ctx.would(f"assign {it.id} to {args.name or 'no worktree'}"):
        return 0
    warning = worktrees_mod.assign(ctx.root, f, it, args.name, by="command")
    ui.ok(it.id, f"assigned to {args.name}" if args.name else "can be worked on anywhere")
    if warning:
        ui.warn("another copy", warning)
    return 0


def cmd_worktree_add(ctx: Ctx, args) -> int:
    if ctx.would(f"add the worktree {worktrees_mod.folder_of(ctx.root).rel}/{args.name}"):
        return 0
    f = plan = None
    if args.plan:
        f = _typed(ctx)
        plan = _item(f, args.plan)
        if plan.kind != "plan":
            raise WaterriseError(f"{plan.id} is a {plan.kind}; only a plan can be assigned to a worktree")
    w, new = worktrees_mod.add(ctx, args.name, args.branch, args.from_)
    if plan is not None:
        f = _typed(ctx)         # again: the new worktree has a copy now
        warning = worktrees_mod.assign(ctx.root, f, _item(f, plan.id), w.name, by="command")
        ui.ok(plan.id, f"assigned to {w.name}")
        if warning:
            ui.warn("another copy", warning)
    _ignore_worktrees(ctx)
    ui.ok(w.name, f"{w.path} on {'a new branch ' if new else ''}{w.branch}")
    return 0


def cmd_worktree_list(ctx: Ctx, args) -> int:
    f = folder_mod.read(planning_dir(ctx), ctx.git_root or ctx.root)
    rows = []
    shown = [w for w in worktrees_mod.read(ctx.root) if w.assignable or args.all]
    states = worktrees_mod.states(ctx.root, shown)
    for w in shown:
        plans = worktrees_mod.plans_of(f, w.name) if f.exists and w.assignable else []
        rows.append({"name": w.name, "path": str(w.path), "branch": w.branch, "assignable": w.assignable,
                     "here": w.path == ctx.checkout, **states[w.path],
                     "plans": [p.id for p in plans]})
    if args.json:
        _print_json(rows)
        return 0
    s = worktrees_mod.folder_of(ctx.root)
    ui.plain(ui.dim(f"worktree folder: {layout.where_set(s)}, {s.path}"))
    if s.problem:
        ui.warn(s.problem)
    for r in rows:
        state = "unknown" if r["clean"] is None else "clean" if r["clean"] else "dirty"
        apart = "".join((f" +{r['ahead']}" if r["ahead"] else "", f" -{r['behind']}" if r["behind"] else ""))
        ui.plain(f"{'*' if r['here'] else ' '} {r['name']:20} {r['branch'] or '(detached)':24} {state}{apart}  {r['path']}"
                 + (f"  {', '.join(r['plans'])}" if r["plans"] else "")
                 + ("" if r["assignable"] else ui.dim("  (not assignable)")))
    return 0


def cmd_worktree_remove(ctx: Ctx, args) -> int:
    if ctx.would(f"remove the worktree {args.name}"):
        return 0
    f = folder_mod.read(planning_dir(ctx), ctx.git_root or ctx.root)
    w = worktrees_mod.remove(ctx, args.name, f)
    ui.ok("removed", f"{w.path}; the branch {w.branch} stays")
    return 0


# --------------------------------------------------------------------------- #
# projects
# --------------------------------------------------------------------------- #

def cmd_projects(ctx: Ctx, args) -> int:
    action = args.action or "list"
    if action == "list":
        rows = client.registry()
        if args.json:
            _print_json(rows)
            return 0
        if not rows:
            ui.ok("no project is registered", f"({prog()} serve, or {prog()} projects add, in each)")
            return 0
        for r in rows:
            gone = "" if Path(r["path"]).exists() else "  (missing)"
            home = r.get("home") or "repo"
            where = r.get("planning") if home == "central" else ""
            ui.plain(f"{r.get('slug'):28} {home:8} {r['path']}{gone}" + (ui.dim(f"  plans in {where}") if where else ""))
        return 0
    if action == "add":
        path = Path(args.path or ctx.root).expanduser().resolve()
        if not path.is_dir():
            raise WaterriseError(f"no such directory: {path}")
        path = _project_path(path)
        home = args.home or "repo"
        if home == "repo" and not (path / "planning").is_dir():
            raise WaterriseError(f"{path} has no planning/ to register",
                                 hint=f"{prog()} init there first, or --home central")
        name = args.name or (ctx.name if path == ctx.root else path.name)
        if ctx.would(f"register {path} ({home})"):
            return 0
        running, _ = client.ensure(args.port)
        entry = client.register(running, path, path / "planning", name, home=home)
        planning = Path(entry["planning"])
        if home == "central" and not (planning / "planning.toml").exists():
            sub = Ctx(root=path, planning=planning, name=name, home="central", slug=entry["slug"],
                      git_root=central.root())
            cmd_init(sub, args)
            central.commit(entry["slug"], f"{entry['slug']}: a typed planning folder")
        ui.ok(entry["slug"], f"{home}: {ctx.disp(planning) if home == 'repo' else planning}")
        return 0
    if action == "home":
        return _projects_home(ctx, args)
    if action == "worktrees":
        return _projects_worktrees(ctx, args)
    if action == "remove":
        target = args.path or str(ctx.root)
        entry = next((r for r in client.registry() if r.get("slug") == target), None)
        args.path = entry["path"] if entry else target
        return cmd_forget(ctx, args)
    raise WaterriseError(f"unknown action {action}")


def _projects_worktrees(ctx: Ctx, args) -> int:
    """`projects worktrees [SLUG|PATH] [DIR] [--default]`: this machine's worktree
    folder for a project, over its planning.toml; without DIR, the one in use."""
    if args.to is None and args.path is not None and not args.default:
        # `projects worktrees DIR`, for this project, unless it names a project
        rows = client.registry()
        named = any(r.get("slug") == args.path for r in rows) or \
            any(Path(r["path"]) == Path(args.path).expanduser().resolve() for r in rows if Path(args.path).is_absolute())
        if not named:
            args.path, args.to = None, args.path
    rows = client.registry()
    want = args.path or str(ctx.root)
    entry = next((r for r in rows if r.get("slug") == want), None) or \
        next((r for r in rows if Path(r["path"]) == _project_path(Path(want).expanduser().resolve())), None)
    if args.to is None and not args.default:
        root = Path(entry["path"]) if entry else ctx.root
        s = layout.setting(root, Path(entry["planning"]) if entry else ctx.planning)
        if args.json:
            _print_json({"worktrees": s.rel, "path": str(s.path), "source": s.source, "problem": s.problem})
            return 0
        ui.ok(layout.where_set(s), str(s.path))
        if s.problem:
            ui.warn(s.problem)
        return 0
    if args.to is not None and args.default:
        raise WaterriseError("give a folder or --default, not both")
    if entry is None:
        raise WaterriseError(f"{want} is not a registered project; this machine's setting lives in its registry",
                             hint=f"{prog()} projects add, or set worktrees in planning.toml")
    if args.to is not None and (why := layout.invalid(args.to)):
        raise WaterriseError(f"{args.to!r} {why}")
    value = None if args.default else args.to.strip()
    if ctx.would(f"set {entry['slug']}'s worktree folder on this machine to {value or 'its planning.toml or the default'}"):
        return 0
    running, _ = client.ensure(args.port)
    client.set_worktrees(running, entry["slug"], value)
    s = layout.setting(Path(entry["path"]), Path(entry["planning"]))
    ui.ok(entry["slug"], f"worktrees in {layout.where_set(s)}: {s.path}")
    return 0


def _projects_home(ctx: Ctx, args) -> int:
    """`projects home [SLUG|PATH] repo|central`: carry the folder to the other home."""
    if args.to is None and args.path in central.HOMES:
        args.path, args.to = None, args.path        # `projects home central`, for this project
    if args.to not in central.HOMES:
        raise WaterriseError("say where to: projects home [SLUG|PATH] repo|central")
    rows = client.registry()
    want = args.path or str(ctx.root)
    entry = next((r for r in rows if r.get("slug") == want), None) or \
        next((r for r in rows if Path(r["path"]) == _project_path(Path(want).expanduser().resolve())), None)
    if entry is None:
        raise WaterriseError(f"{want} is not a registered project", hint=f"{prog()} projects add")
    have = entry.get("home") or "repo"
    if have == args.to:
        ui.ok(entry["slug"], f"already plans in its {'repository' if have == 'repo' else 'central home'}")
        return 0
    root = Path(entry["path"])
    env_dir = os.environ.get("WATERRISE_PLANNING_DIR") if root == ctx.root else None
    back = root / (env_dir or "planning")
    target = central.planning_for(entry["slug"]) if args.to == "central" else back
    if ctx.would(f"move {entry['planning']} to {target}"):
        return 0
    running, _ = client.ensure(args.port)
    try:
        dst = central.move_home(entry, args.to, back,
                                lambda home, planning: client.set_home(running, entry["slug"], home, planning))
    except (central.Busy, FileExistsError, FileNotFoundError) as e:
        raise WaterriseError(str(e)) from None
    ui.ok(entry["slug"], f"plans in {'its repository' if args.to == 'repo' else 'the central home'}: {dst}")
    if args.to == "central":
        ui.plain(ui.dim(f"committed in {root} (the folder's removal) and in {central.root()}"))
    else:
        ui.plain(ui.dim(f"committed in {root} (the folder) and in {central.root()} (its removal)"))
    return 0


# --------------------------------------------------------------------------- #
# the tree
# --------------------------------------------------------------------------- #

def nodes() -> list[Node]:
    json_flag = arg("--json", action="store_true", help="machine-readable output")
    return [
        Node("init", "make planning/ a typed planning folder (planning.toml, the folders, the schema)",
             func=cmd_init),
        Node("new", "a new item with a fresh id, from its kind's template",
             args=[arg("kind", choices=KINDS, help="plan, decision, review, note, report or app"),
                   arg("name", help="the file's name: lowercase words with dashes"),
                   arg("--title", help="the item's title (default: from the name)"),
                   arg("--folder", choices=(*STATE_FOLDERS, NOTES_FOLDER, REPORTS_FOLDER, APPS_FOLDER),
                       help="where (default: draft/; notes/ for a note, reports/ for a report, apps/ for an app)")],
             func=cmd_new),
        Node("app", "running web apps whose elements are commented on: add one",
             children=[
                 Node("token", "make the app's token for its dev server, or say where it is; never prints it",
                      args=[arg("id", help="the app item"),
                            arg("--rotate", action="store_true", help="replace it; restart the dev server after")],
                      func=cmd_app_token),
                 Node("init", "write the dev server's plugin into the project, or update it; and the token",
                      args=[arg("id", help="the app item"),
                            arg("--vite", action="store_true", required=True,
                                help="Vite (with @vitejs/plugin-react): the only kind so far"),
                            arg("--to", metavar="PATH",
                                help="the file or folder (default: the item's plugin, else beside vite.config)")],
                      func=cmd_app_init),
                 Node("import", "bring in the comments of yeet's UI comments dev mode (tmp/ui-comments/)",
                      args=[arg("id", help="the app item"), arg("dir", help="the folder of c-….json files")],
                      func=cmd_app_import),
                 Node("add", "a new app item in apps/, with where it runs",
                      args=[arg("name", help="the file's name: lowercase words with dashes"),
                            arg("--url", action="append", required=True, metavar="URL",
                                help="where it runs in development, e.g. http://localhost:1420 (repeat for more)"),
                            arg("--root", metavar="DIR",
                                help="the folder stamped source paths are relative to, from the main checkout "
                                     "(default: the checkout)"),
                            arg("--run", metavar="COMMAND",
                                help="the command that starts it in development, run in the main checkout"),
                            arg("--ready", metavar="URL",
                                help="the address that answers once it is up (default: the first --url)"),
                            arg("--title", help="the item's title (default: from the name)")],
                      func=cmd_app_add),
             ]),
        Node("check", "validate the whole planning folder (exit 1 on an error)",
             args=[arg("--strict", action="store_true", help="count warnings as errors"),
                   arg("--all", dest="verbose_info", action="store_true",
                       help="also print the notes on what waits on whom"),
                   arg("--no-git", action="store_true", help="skip comparing ids with HEAD"),
                   json_flag],
             func=cmd_check),
        Node("status", "what waits on the user and on the agent, item by item",
             args=[arg("id", nargs="?", help="one item"), json_flag], func=cmd_status),
        Node("list", "one line per decision, step, approval, comment, finding or item",
             args=[arg("what", nargs="?", default="items", choices=LIST_WHAT),
                   arg("--all", action="store_true", help="include what is finished"),
                   arg("--by", choices=("agent", "user"), help="steps of one owner"),
                   arg("--everywhere", action="store_true", help="every registered repository"),
                   arg("--worktree", metavar="NAME", help="only what is assigned to this worktree"),
                   json_flag],
             func=cmd_list),
        Node("show", "an item as text, or one of its comment threads",
             args=[arg("id"), arg("comment", nargs="?", help="one thread: c3, or the id it was imported with"),
                   json_flag], func=cmd_show),
        Node("move", "move an item to another folder, after checking that folder's rules",
             args=[arg("id"), arg("folder", choices=(*STATE_FOLDERS, NOTES_FOLDER))], func=cmd_move),
        Node("gate", "exit 0 only if the step (or the plan) is approved and unchanged since",
             args=[arg("id"), arg("step", nargs="?", help="the gated step; without it, the plan")],
             func=cmd_gate),
        Node("reply", "answer in a comment's thread, or a message in the page's chat",
             args=[arg("id"), arg("comment", help="c1, c2, …"), arg("text", nargs="+", help="the answer"),
                   arg("--option", action="append", metavar="LABEL",
                       help="ask a question with this option (two or more); the user picks in the page"),
                   arg("--multiple", action="store_true", help="the user may pick more than one option")],
             func=cmd_reply),
        Node("resolve", "say a comment is handled, with what was done; the user resolves the thread",
             args=[arg("id"), arg("comment", help="c1, c2, …"),
                   arg("--note", required=True, help="what was done about it"),
                   arg("--wontfix", action="store_true",
                       help="nothing was changed on purpose; the note says why, and the user confirms it")],
             func=cmd_resolve),
        Node("claim", "take a comment's thread to work it, so no other agent does; reply and resolve release it",
             args=[arg("id"), arg("comment", help="c1, c2, …"),
                   arg("--agent", metavar="NAME", help="who claims (default: this agent session)"),
                   arg("--take", action="store_true", help="take it over from another agent that is gone"),
                   arg("--release", action="store_true", help="give it back without replying")],
             func=cmd_claim),
        Node("lease", "take the files a thread's change will touch, so no other thread's agent edits them; "
                      "reply and resolve release them",
             args=[arg("id"), arg("comment", help="c1, c2, …"),
                   arg("files", nargs="*", metavar="FILE", help="the files, from here or the main checkout's top"),
                   arg("--agent", metavar="NAME", help="who holds them (default: this agent session)"),
                   arg("--release", action="store_true", help="give them back (all of the thread's, or the FILEs)")],
             func=cmd_lease),
        Node("note", "add a dated note to an agent step's protocol",
             args=[arg("id"), arg("step"),
                   arg("text", nargs="*", help="the note; none or - reads it from stdin")],
             func=cmd_note),
        Node("stopped", "say that a plan's work is saved and pushed, after the user's \"Stop work and push current state\"",
             args=[arg("id"), arg("--note", required=True, help="the branch, the commit, and what is next")],
             func=cmd_stopped),
        Node("run", "run a command for an agent step, its output into the step's protocol and the terminal",
             args=[arg("id"), arg("step"),
                   arg("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")],
             func=cmd_run),
        Node("convert", "a typed skeleton from a Markdown plan or a prototype HTML form (with its answers)",
             args=[arg("file")], func=cmd_convert),
        Node("schema", "write the JSON Schema editors validate against", func=cmd_schema),
        Node("guide", "print the agent guide of this waterrise version", func=cmd_guide),
        Node("hook", "Claude Code's PostToolUse hook: tells the agent working a plan what the user did in its "
                     "page meanwhile (reads the event on stdin; __main__ runs it before parsing)",
             args=[arg("event", choices=("post-tool-use",))], func=lambda ctx, args: 0),
        Node("serve", "start the local service if needed, register this repository, print its URL",
             args=[arg("--port", type=int, help=f"only when starting it (default {client.DEFAULT_PORT}, "
                                                 f"or ${client.PORT_ENV})"),
                   arg("--open", action="store_true", help="open the page in a browser")],
             func=cmd_serve),
        Node("open", "a linked report on an HTML file in the project: found, or made with a fresh id; prints its URL",
             args=[arg("file", help="the HTML file, in the project's main checkout"),
                   arg("--title", help="a new report's title (default: the file's <title>, else its name)"),
                   arg("--about", metavar="ID", help="a new report's plan (p-…, or p-…/s1-2)"),
                   arg("--project", metavar="SLUG|PATH",
                       help="the project (default: the one the file is in, else the one this runs in)"),
                   arg("--port", type=int, help="only when starting the service"),
                   arg("--open", action="store_true", help="open the page in a browser")],
             func=cmd_open),
        Node("service", "the service itself: status, start, stop, restart, logs, run (in the foreground)",
             args=[arg("action", nargs="?", choices=("status", "start", "stop", "restart", "logs", "run")),
                   arg("--port", type=int, help="where to look, or start"),
                   arg("--lines", type=int, default=40, help="log lines to show")],
             func=cmd_service),
        Node("forget", "unregister a repository (default: this one)",
             args=[arg("path", nargs="?")], func=cmd_forget),
        Node("projects", "the registered projects and where each plans: list, add, remove, home, worktrees",
             args=[arg("action", nargs="?", choices=("list", "add", "remove", "home", "worktrees")),
                   arg("path", nargs="?", help="the project (default: this one); for remove and home, its slug too"),
                   arg("to", nargs="?", metavar="HOME|DIR",
                       help="for home: repo or central; for worktrees: the folder, relative to the main checkout"),
                   arg("--default", action="store_true",
                       help="for worktrees: drop this machine's setting, so planning.toml's (or worktrees/) counts"),
                   arg("--home", choices=central.HOMES,
                       help="where its plans live: repo (<project>/planning/) or central (default repo)"),
                   arg("--name", help="its name in the pages (default: butler.toml's, or the directory's)"),
                   arg("--port", type=int, help="where the service is, or starts"),
                   json_flag],
             func=cmd_projects),
        Node("assign", "assign a plan to one of this project's worktrees, or to none",
             args=[arg("id"), arg("name", nargs="?", help="main, or a worktree's name"),
                   arg("--none", action="store_true", help="it can be worked on anywhere")],
             func=cmd_assign),
        Node("worktree", "this project's worktrees, in its worktree folder (worktrees/ unless planning.toml or "
                         "projects worktrees says otherwise)",
             children=[
                 Node("add", "make one; its branch defaults to its name",
                      args=[arg("name"), arg("--branch", help="the branch (default: NAME, the existing one if any)"),
                            arg("--from", dest="from_", metavar="REF", help="where a new branch starts (default: the main checkout's HEAD)"),
                            arg("--plan", metavar="ID", help="assign this plan to it")],
                      func=cmd_worktree_add),
                 Node("list", "name, branch, clean or not, ahead/behind, path and plans",
                      args=[arg("--all", action="store_true", help="also those outside the folder"), json_flag],
                      func=cmd_worktree_list),
                 Node("remove", "git worktree remove: refused if dirty, holding an open plan, or the only home of an unmerged one; the branch stays",
                      args=[arg("name")], func=cmd_worktree_remove),
             ]),
        Node("install", "install this checkout into waterrise's own venv, with a launcher on PATH",
             args=[arg("--from", dest="from_", metavar="CHECKOUT",
                       help="the checkout (default: the one this runs from, else the last one)"),
                   arg("--check", metavar="VERSION",
                       help="only say whether this waterrise serves a pin of VERSION (at least it, and not older than it still serves)"),
                   arg("--uninstall", action="store_true",
                       help="remove the unit, the launcher and the venv; the registry and the plans stay"),
                   arg("--boot", action="store_true",
                       help="also start the service at login: a systemd user unit, or on Windows a Run value"),
                   arg("--no-boot", action="store_true", help="only remove that"),
                   arg("--no-path", action="store_true",
                       help="Windows: write the launcher, but leave the user's PATH alone"),
                   arg("--vscode", action="store_true", default=None,
                       help="also install the VS Code extension (it is refreshed anyway once VS Code has it)"),
                   arg("--no-vscode", dest="vscode", action="store_false",
                       help="leave VS Code alone, even when it has the extension")],
             func=install_mod.cmd_install),
    ]
