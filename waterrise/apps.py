"""Apps (p-waaxaw): running web apps whose elements are commented on.

This module holds what concerns an app item beyond its kind (types.py) and
its threads (answers.py): its token, and bringing in the comments of yeet's UI
comments dev mode, the tool waterrise's apps were generalised from.

**The token** (d-transport): the app's page reaches the service only through
its dev server, which forwards `/__waterrise/` to `/app/<slug>/<a-id>/` with
`Authorization: Bearer <token>`. The token is the app's alone, kept in the
service's state as `apps/<a-id>.json` (0600, with the project it belongs to),
read by the dev server's plugin at start, and never in the page. It reaches
that item's comments, drafts and captures, and nothing else (appserve.py).

yeet kept one JSON file per comment in `tmp/ui-comments/`:

    {"id": "c-mxrdvs50-e54ir", "created": "…", "updated": "…",
     "status": "open" | "working" | "waiting" | "review" | "done" | "wontfix",
     "proposed"?: "done" | "wontfix", "text": "…",
     "target": {"src", "call", "chain": ["<tag> file:line:col", …], "components",
                "selector", "tag", "text", "html", "rect", "styles"},
     "page": {"url", "title", "heading", "viewport", "theme", "userAgent"},
     "thread": [{"at", "by": "amos" | "claude", "text"}]}

Each becomes a thread with `legacy` = its old id, so `show`, `reply`,
`resolve`, `claim` and the page find it by either id.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path

from . import answers as answers_mod
from . import dirs, lock

# --------------------------------------------------------------------------- #
# the app's token
# --------------------------------------------------------------------------- #

def token_path(item_id: str) -> Path:
    if not re.match(r"^a-[0-9a-z]{6}$", item_id or ""):
        raise ValueError("not an app's id")
    return dirs.state() / "apps" / f"{item_id}.json"


def read_token(item_id: str) -> dict | None:
    """The app's token record, {token, repo, at}, or None."""
    try:
        data = json.loads(token_path(item_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("token"), str) or not data["token"]:
        return None
    return data


def make_token(item_id: str, repo: Path, *, rotate: bool = False) -> tuple[dict, bool]:
    """The app's token record, made if there is none (or `rotate`); and
    whether it was made now. `repo` is the main checkout of its project."""
    have = read_token(item_id)
    if have is not None and not rotate and Path(have.get("repo") or "") == repo.resolve():
        return have, False
    record = {"token": secrets.token_urlsafe(32), "repo": str(repo.resolve()), "at": answers_mod.now()}
    path = token_path(item_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record) + "\n")
    lock.replace(tmp, path)
    return record, True


# --------------------------------------------------------------------------- #
# the dev-server plugins (d-plugin: vendored into the project)
# --------------------------------------------------------------------------- #

PLUGINS = {"vite": "waterrise-vite.mjs"}
_HEADER = re.compile(r"^// waterrise-(\w+) (\S+)")


def plugin_text(name: str) -> str:
    """The plugin as this waterrise vendors it: its version in the header."""
    from . import __version__
    src = Path(__file__).parent / "integrations" / PLUGINS[name]
    return src.read_text(encoding="utf-8").replace("{version}", __version__, 1)


def plugin_header(path: Path) -> tuple[str, str] | None:
    """(which plugin, its version) from a vendored file's first line."""
    try:
        with path.open(encoding="utf-8") as f:
            m = _HEADER.match(f.readline())
    except (OSError, UnicodeDecodeError):
        return None
    return (m.group(1), m.group(2)) if m else None


def version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.+-]", v))


# --------------------------------------------------------------------------- #
# importing yeet's comments
# --------------------------------------------------------------------------- #

LEGACY_ID = re.compile(r"^c-[a-z0-9]+-[a-z0-9]+$")
_CHAIN = re.compile(r"^(?:<[^>]*>\s+)?(\S+:\d+(?::\d+)?)$")


def _anchor(old: dict) -> dict | None:
    target = old.get("target") if isinstance(old.get("target"), dict) else {}
    page = old.get("page") if isinstance(old.get("page"), dict) else {}
    chain = []
    for x in target.get("chain") or []:
        m = _CHAIN.match(x.strip()) if isinstance(x, str) else None
        if m:
            chain.append(m.group(1))
    raw = {k: target.get(k) for k in ("selector", "text", "tag", "src", "call", "components", "rect", "styles")}
    raw = {k: v for k, v in raw.items() if v is not None}
    raw["chain"] = chain
    raw["page"] = {k: page.get(k) for k in ("url", "title", "viewport", "theme")}
    if page.get("heading"):
        raw["page"]["app"] = {"heading": page["heading"]}
    if not raw.get("selector"):
        return None
    a, problem = answers_mod.anchor(raw, "app")
    return a if not problem else None


def thread_of(old: dict) -> dict:
    """One yeet comment as a waterrise thread (without its `id`)."""
    created = str(old.get("created") or "")
    updated = str(old.get("updated") or created)
    c: dict = {"on": "", "text": str(old.get("text") or ""), "at": created, "legacy": str(old.get("id") or "")}
    a = _anchor(old)
    if a:
        c["anchor"] = a
    replies = []
    for m in old.get("thread") or []:
        if not isinstance(m, dict):
            continue
        replies.append({"by": "user" if m.get("by") == "amos" else "agent", "text": str(m.get("text") or ""),
                        "at": str(m.get("at") or "")})
    c["replies"] = replies
    status = old.get("status")
    last_agent = next((r for r in reversed(replies) if r["by"] == "agent"), None)
    if status in ("review", "done", "wontfix") and last_agent is not None and replies[-1] is last_agent:
        # Claude's last word finished it: the agent's done reply.
        last_agent["done"] = True
        if status == "wontfix" or old.get("proposed") == "wontfix":
            last_agent["proposed"] = "wontfix"
    if status in ("done", "wontfix"):
        c["resolved"] = {"at": updated, "by": "migrated"}
    elif status == "working":
        c["claimed"] = {"by": "migrated", "at": updated}
    return c


def read_yeet(folder: Path) -> tuple[list[dict], list[str]]:
    """yeet's comments in `folder`, oldest first, and the files it could not read."""
    found, bad = [], []
    for p in sorted(folder.glob("c-*.json")):
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad.append(p.name)
            continue
        if not isinstance(old, dict) or not LEGACY_ID.match(str(old.get("id") or "")):
            bad.append(p.name)
            continue
        found.append(old)
    found.sort(key=lambda o: (str(o.get("created") or ""), str(o.get("id"))))
    return found, bad


def import_into(data: dict, olds: list[dict]) -> list[tuple[str, str]]:
    """Add the threads of `olds` to an answers file's `data`, skipping those
    already there (by legacy id). Returns (new id, legacy id) of each added."""
    have = {c.get("legacy") for c in data.get("comments", []) if isinstance(c, dict)}
    added = []
    for old in olds:
        if old.get("id") in have:
            continue
        c = thread_of(old)
        c = {"id": answers_mod.next_comment_id(data), **c}
        data.setdefault("comments", []).append(c)
        added.append((c["id"], c["legacy"]))
    return added
