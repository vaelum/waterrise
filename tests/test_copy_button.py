"""The page in a real browser: a code block's Copy button, the header while an
agent works the plan, a question with options answered with a click, and a
file attached to a chat message (p-ztka5f s1-1, s1-3, s1-5, s1-4).

Drives headless Chromium over the DevTools protocol (tests/browser/copy.mjs)
against a service on a test project. Skipped without node or a Chromium:
WATERRISE_CHROME names one, else one on PATH or in Playwright's cache.
"""

import glob
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from waterrise import working
from tests.test_planning import put, run
from tests.test_planning_service import plan_text, repo, req, server, state  # noqa: F401 (fixtures)

NODE = shutil.which("node")
SCRIPT = Path(__file__).parent / "browser" / "copy.mjs"


def chrome() -> str | None:
    if os.environ.get("WATERRISE_CHROME"):
        return os.environ["WATERRISE_CHROME"]
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        if shutil.which(name):
            return shutil.which(name)
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / ".cache" / "ms-playwright")
    # The test's own HOME is a temporary one (conftest): look in the real one too.
    real = Path(os.path.expanduser("~" + os.environ.get("USER", ""))) / ".cache" / "ms-playwright"
    for root in (cache, real):
        found = sorted(glob.glob(str(root / "chromium-*" / "chrome-linux*" / "chrome")))
        if found:
            return found[-1]
    return None


CHROME = chrome()
pytestmark = pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")

FENCED = '''why = """
Run this:

```sh
  indented line
second <b>line</b>
```
"""'''


def browse(port: int, path: str, *action: str) -> dict:
    r = subprocess.run([NODE, str(SCRIPT), CHROME, f"http://127.0.0.1:{port}{path}", *action],
                       capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_code_blocks_copy_exactly_their_text(server, repo):
    put(repo, "draft/a.toml", plan_text(why=FENCED))
    comment = "Try:\n\n```\nwaterrise open  'a b.html'\n\tdone\n```\n"
    assert req(server, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": comment})[0] == 200
    got = browse(server, "/r/demo/i/p-4k7x2m")
    texts = [b["text"] for b in got["blocks"]]
    # In the plan's own prose and in a chat message alike.
    assert "  indented line\nsecond <b>line</b>\n" in texts
    assert "waterrise open  'a b.html'\n\tdone\n" in texts
    for b in got["blocks"]:
        assert b["copied"] == b["text"] and b["label"] == "Copied"


def test_the_header_shows_the_agent_instead_of_start(server, repo):
    got = browse(server, "/r/demo/i/p-4k7x2m?in=vscode")
    assert got["header"] == "button:▶ Start work plan"
    working.touch(repo, "p-4k7x2m", "working")
    try:
        got = browse(server, "/r/demo/i/p-4k7x2m?in=vscode")
    finally:
        working.clear(repo, "p-4k7x2m")
    assert got["header"] == "state:agent working on it"
    assert got["workingLines"] == 0


def test_a_question_is_answered_with_a_click(server, repo):
    status, body, _ = req(server, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": "Which one?"})
    cid = body["id"]
    assert run(repo, "reply", "p-4k7x2m", cid, "Pick:", "--option", "First", "--option", "Second") == 0
    got = browse(server, "/r/demo/i/p-4k7x2m", "pick")
    assert got["asked"] == ["First", "*Second"]
    _, item, _ = req(server, "GET", "/api/r/demo/item/p-4k7x2m")
    last = next(c for c in item["answers"]["comments"] if c["id"] == cid)["replies"][-1]
    assert last["by"] == "user" and last["picked"] == [1] and last["text"] == "Picked: Second"


def test_an_attached_image_shows_in_the_thread(server, repo, tmp_path):
    from tests.test_attachments import PNG
    shot = tmp_path / "screen shot.png"
    shot.write_bytes(PNG)
    got = browse(server, "/r/demo/i/p-4k7x2m", "attach", str(shot))
    assert got["images"] == ["screen shot.png"]
    _, item, _ = req(server, "GET", "/api/r/demo/item/p-4k7x2m")
    c = item["answers"]["comments"][-1]
    assert c["text"] == "" and c["files"][0]["name"] == "screen shot.png"


def test_run_on_a_user_step_runs_it(server, repo):
    from tests.test_step_run import with_run
    from waterrise import protocol
    put(repo, "draft/a.toml", with_run())
    got = browse(server, "/r/demo/i/p-4k7x2m", "run")
    assert got["ran"] and got["ran"].startswith("Protocol")
    text = protocol.path_for(repo / "planning", "p-4k7x2m", "s1-3").read_text(encoding="utf-8")
    assert f"hello from {repo.name}" in text


def test_the_switches_and_the_stop_work_by_click(server, repo):
    got = browse(server, "/r/demo/i/p-4k7x2m", "execution")
    assert got["execution"] == {"parallel": True, "run_on": "spawn-vm"}
    _, item, _ = req(server, "GET", "/api/r/demo/item/p-4k7x2m")
    assert item["summary"]["execution"] == {"parallel": True, "run_on": "spawn-vm"}
    # The overview's button: off without an agent, a question first with one.
    from waterrise import stops
    assert browse(server, "/", "stop")["stop"] == {"disabled": True}
    working.touch(repo, "p-4k7x2m", "working")
    try:
        got = browse(server, "/", "stop")["stop"]
        assert "Stop 1 agent on this machine?" in got["asked"] and got["list"].startswith("Stopping")
        assert [e["id"] for e in stops.pending()] == ["p-4k7x2m"]
        assert run(repo, "stopped", "p-4k7x2m", "--note", "pushed") == 0
        assert browse(server, "/", "stop")["stop"] == {"disabled": True}
    finally:
        working.clear(repo, "p-4k7x2m")
