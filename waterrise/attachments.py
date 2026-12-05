"""Files attached to a comment (p-ztka5f s1-4, amos 2026-12-05): an image
pasted or dropped into a message box, or any file picked with Attach.

They are kept on this machine only, in the state folder (decision
`attachments`): `files/<item id>/<stored name>`, never in git. The page
uploads each file first (`store`), then sends the message naming what it
uploaded; the message records each attachment as

    {"name": "screenshot.png", "file": "u3k9x2ab-screenshot.png", "type": "image/png", "size": 48213}

and `status` and `plan_status` give the agent its path (`path`). On another
machine, or once the state folder is cleared, the record stays and the file is
missing, which the page and `status` say.
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path

from . import dirs, lock

MAX_SIZE = 10 * 1024 * 1024      # bytes in one file
MAX_FILES = 8                    # files in one message
# Shown in the page: everything else is offered as a download.
INLINE_IMAGES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_STORED = re.compile(r"^u[0-9a-z]{8}-[\w.-]{1,120}$")
_ITEM = re.compile(r"^[a-z]-[0-9a-z]{6}$")


def folder(item_id: str) -> Path:
    if not _ITEM.match(item_id or ""):
        raise ValueError("not an item id")
    return dirs.state() / "files" / item_id


def safe_name(name: str) -> str:
    """The file's own name, cut down to letters, digits, dot, dash and
    underscore, never starting with a dot, never empty."""
    base = re.split(r"[\\/]", str(name or ""))[-1]
    base = re.sub(r"[^\w.-]+", "_", base, flags=re.ASCII).strip("._") or "file"
    if len(base) > 120:
        stem, dot, ext = base.rpartition(".")
        base = (stem[:110] + dot + ext[:9]) if dot and len(ext) <= 9 else base[:120]
    return base


def store(item_id: str, name: str, data: bytes) -> str:
    """Keep an upload for the item; returns its stored name."""
    if len(data) > MAX_SIZE:
        raise ValueError(f"a file may be at most {MAX_SIZE // (1024 * 1024)} MB")
    if not data:
        raise ValueError("the file is empty")
    where = folder(item_id)
    where.mkdir(parents=True, exist_ok=True)
    stored = f"u{secrets.token_hex(4)}-{safe_name(name)}"
    tmp = where / (stored + ".tmp")
    tmp.write_bytes(data)
    lock.replace(tmp, where / stored)
    return stored


def path(item_id: str, stored: str) -> Path | None:
    """Where a stored file is, or None for a name that is not one of ours."""
    if not isinstance(stored, str) or not _STORED.match(stored):
        return None
    try:
        return folder(item_id) / stored
    except ValueError:
        return None


def record(item_id: str, uploaded: object, names: object = None) -> list[dict]:
    """The attachments of a new message, from the stored names the page sent
    (and, beside them, the names the user's files had). Raises ValueError on
    one that is not an upload of this item."""
    if uploaded is None:
        return []
    if not isinstance(uploaded, list) or len(uploaded) > MAX_FILES:
        raise ValueError(f"files must be a list of at most {MAX_FILES} uploads")
    out = []
    for n, stored in enumerate(uploaded):
        p = path(item_id, stored)
        if p is None or not p.is_file():
            raise ValueError("files names something that was not uploaded for this item")
        given = names[n] if isinstance(names, list) and n < len(names) and isinstance(names[n], str) else ""
        out.append({"name": (given.strip() or stored.split("-", 1)[1])[:200], "file": stored,
                    "type": guess_type(stored), "size": p.stat().st_size})
    return out


def guess_type(stored: str) -> str:
    import mimetypes
    return mimetypes.guess_type(stored)[0] or "application/octet-stream"


def listed(item_id: str, msg: dict) -> list[dict]:
    """A message's attachments with their path on this machine and whether
    the file is there."""
    out = []
    for a in msg.get("files") or []:
        if not isinstance(a, dict):
            continue
        p = path(item_id, a.get("file", ""))
        out.append({**a, "path": str(p) if p else "", "missing": not (p and p.is_file())})
    return out


def line(item_id: str, msg: dict) -> str:
    """The attachments of a message for `status`: " [files: /path/a.png, …]"."""
    files = listed(item_id, msg)
    if not files:
        return ""
    return " [files: " + ", ".join(f["path"] + (" (missing)" if f["missing"] else "") for f in files) + "]"
