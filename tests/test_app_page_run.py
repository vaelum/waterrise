"""Start app and Stop app on an app item's page (p-waaxaw s7-6, amos c3): the
service runs the item's `run` command on the user's click, under the page's
write rules, and only the command the page showed."""

import time

from tests.test_app_routes import repo, server, state  # noqa: F401 (fixtures)
from tests.test_app_tools import app  # noqa: F401 (fixture)
from tests.test_planning_service import req
from waterrise import supervise
import tomllib


def _view(port, aid):
    return req(port, "GET", f"/api/r/demo/item/{aid}")[1]


def _state(port, aid):
    return _view(port, aid)["app_live"]["run"]["state"]


def _until(fn, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


def test_the_page_starts_and_stops_the_app(server, app):
    aid = app["id"]
    command = tomllib.loads((app["repo"] / "planning" / "apps" / "demo.toml").read_text(encoding="utf-8"))["run"]
    url = f"/api/r/demo/app-run/{aid}"
    assert _state(server, aid) == "not started"
    assert req(server, "POST", f"{url}/stop", {})[0] == 409, "nothing runs"
    assert req(server, "POST", f"{url}/start", {"command": "rm -rf /"})[0] == 409, "only what the page showed"
    assert req(server, "POST", f"{url}/start", {"command": command}, headers={})[0] == 403, "the page's header"
    status, body, _ = req(server, "POST", f"{url}/start", {"command": command})
    assert status == 200 and body["state"] in ("starting", "ready")
    assert _until(lambda: _state(server, aid) == "ready")
    assert req(server, "POST", f"{url}/start", {"command": command})[0] == 409, "it runs already"
    status, body, _ = req(server, "POST", f"{url}/stop", {})
    assert status == 200 and body == {"stopping": True}
    assert _until(lambda: _state(server, aid) in ("stopped", "exited"))
    assert not supervise.APPS[next(iter(supervise.APPS))].running()


def test_only_an_app_is_started_from_the_page(server, app):
    assert req(server, "POST", "/api/r/demo/app-run/p-4k7x2m/start", {"command": "x"})[0] == 404
    assert req(server, "POST", f"/api/r/demo/app-run/{app['id']}/bogus", {})[0] in (404, 405)


def test_the_buttons_on_the_items_page_start_and_stop_it(server, app):
    """A real click on ▶ Start app and ■ Stop app in the item's page."""
    import json
    import subprocess

    import pytest

    from tests.test_app_client import SCRIPT
    from tests.test_copy_button import CHROME, NODE
    if NODE is None or CHROME is None:
        pytest.skip("needs node and a Chromium")
    aid = app["id"]
    badge = "[...document.querySelectorAll('[data-app-live] .badge')].map(b => b.textContent).join()"
    steps = [
        ["waitFor", "!!document.querySelector('[data-app-start]')"],
        ["eval", badge],
        ["click", "[data-app-start]"],
        ["waitFor", "!!document.querySelector('[data-app-stop]') && /running/.test(" + badge + ")"],
        ["eval", badge],
        ["click", "[data-app-stop]"],
        ["waitFor", "!!document.querySelector('[data-app-start]') && /stopped|exited/.test(" + badge + ")"],
        ["eval", badge],
    ]
    r = subprocess.run([NODE, str(SCRIPT), CHROME, f"http://127.0.0.1:{server}/r/demo/i/{aid}", json.dumps(steps)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    before, up, down = json.loads(r.stdout.strip().splitlines()[-1])["evals"]
    assert before == "not started" and up == "running" and down in ("stopped", "exited (-15)", "exited")
