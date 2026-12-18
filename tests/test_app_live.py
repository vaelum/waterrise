"""Who works what, and the app's state, in the overlay and on the page (p-waaxaw s7-4)."""

import datetime as dt
import json
import os
import urllib.request

import pytest

from tests.test_app_client import R, ON_MOUNTED, _anchored, app, browse  # noqa: F401 (fixtures)
from tests.test_app_client import pytestmark as needs_browser
from tests.test_app_routes import repo, server, state  # noqa: F401 (fixtures)
from waterrise import answers, appserve, supervise


def _ago(minutes: float) -> str:
    t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _data() -> dict:
    return {"comments": [
        {"id": "c1", "text": "a", "claimed": {"by": "ui-a-c1", "at": _ago(1)}},
        {"id": "c2", "text": "b", "claimed": {"by": "ui-a-c1", "at": _ago(1)}},
        {"id": "c3", "text": "c", "claimed": {"by": "ui-a-c3", "at": _ago(1)}},
        {"id": "c4", "text": "d", "resolved": {"by": "agent", "at": _ago(2)}},
        {"id": "c5", "text": "e"},
    ], "leases": {
        "src/a.tsx": {"thread": "c1", "by": "ui-a-c1", "at": _ago(1)},
        "src/b.tsx": {"thread": "c2", "by": "ui-a-c1", "at": _ago(1)},
        "src/old.tsx": {"thread": "c3", "by": "ui-a-c3", "at": _ago(answers.LEASE_STALE / 60 + 5)},
    }}


def test_agents_at_work_one_row_per_agent_with_its_threads_and_live_files():
    assert appserve.agents_at_work(_data()) == [
        {"agent": "ui-a-c1", "threads": ["c1", "c2"], "files": ["src/a.tsx", "src/b.tsx"]},
        {"agent": "ui-a-c3", "threads": ["c3"], "files": []},          # its lease went stale
    ]


def test_a_thread_carries_its_leases_only_while_open_and_with_the_answers():
    d = _data()
    assert appserve.thread("a-x", d["comments"][0], d)["leases"] == ["src/a.tsx"]
    assert "leases" not in appserve.thread("a-x", d["comments"][0])          # no answers given
    assert "leases" not in appserve.thread("a-x", d["comments"][2], d)       # stale only
    assert "leases" not in appserve.thread("a-x", d["comments"][4], d)       # nobody's


def _item(port, slug, aid, tag=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}/api/r/{slug}/item/{aid}")
    if tag:
        r.add_header("If-None-Match", tag)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.headers.get("ETag"), json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("ETag"), None


class _Proc:
    pid = 4242

    def poll(self):
        return None


@pytest.fixture
def fake_app(app):
    a = supervise.App(app["repo"], app["id"])
    key = (str(app["repo"]), app["id"])
    with supervise.APPS_LOCK:
        supervise.APPS[key] = a
    yield a
    with supervise.APPS_LOCK:
        supervise.APPS.pop(key, None)


def test_the_item_view_has_the_apps_state_and_its_etag_follows_it(app, server, fake_app):
    status, tag, v = _item(server, "demo", app["id"])
    assert status == 200 and v["app_live"] == {"run": {"state": "stopped", "pid": None, "code": None, "ready": ""},
                                               "agents": []}
    assert _item(server, "demo", app["id"], tag)[0] == 304
    fake_app.state, fake_app.proc = "ready", _Proc()
    status, tag2, v = _item(server, "demo", app["id"], tag)
    assert status == 200 and tag2 != tag and v["app_live"]["run"]["state"] == "ready"
    r = supervise.Restart(0)
    r.phase = "building"
    r.add("vite.config.ts changed", "c1", "ui-a-c1", [])
    fake_app.restart = r
    status, _, v = _item(server, "demo", app["id"], tag2)
    assert status == 200 and v["app_live"]["run"]["restart"] == {"phase": "building", "reasons": ["vite.config.ts changed"]}


def test_an_item_not_run_here_says_not_started(app, server):
    assert _item(server, "demo", app["id"])[2]["app_live"]["run"] == {"state": "not started"}


def _claim(app, c="c1", by="ui-demo-c1", files=("src/views/BucketHereView.tsx",)):
    def change(d):
        x = next(t for t in d["comments"] if t["id"] == c)
        x["claimed"] = {"by": by, "at": answers.now()}
        answers.lease(d, c, by, list(files))
    answers.update(app["repo"] / "planning" / "answers" / f"{app['id']}.json", app["id"], change)


@needs_browser
def test_the_pin_and_the_panel_name_the_agent_and_its_files(app):
    _anchored(app)
    _claim(app)
    got = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.pin.claimed[data-pin=c1]')"],
        ["eval", f"{R}.querySelector('.pin[data-pin=c1]').title"],
        ["clickIn", ".pin[data-pin=c1]"],
        ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] [data-leases=c1]')"],
        ["eval", f"{R}.querySelector('.thread[data-thread=c1] .chip').textContent"],
        ["eval", f"{R}.querySelector('[data-leases=c1]').textContent"],
    ])
    assert got[0].endswith("ui-demo-c1 is on it: src/views/BucketHereView.tsx")
    assert got[1] == "ui-demo-c1 is on it"
    assert got[2] == "editing src/views/BucketHereView.tsx"


@needs_browser
def test_the_app_page_lists_the_agents_and_the_apps_state(app, server, fake_app):
    _anchored(app)
    _anchored(app, "Bigger")
    _claim(app)
    fake_app.state, fake_app.proc = "ready", _Proc()
    page = {**app, "url": f"http://127.0.0.1:{server}/r/demo/i/{app['id']}"}
    got = browse(page, [
        ["waitFor", "!!document.querySelector('[data-app-live] .app-agents li')"],
        ["eval", "document.querySelector('[data-app-live] .badge').textContent"],
        ["eval", "document.querySelector('[data-app-live] .app-agents li').textContent"],
        ["eval", "JSON.stringify([...document.querySelectorAll('.app-who')].map(e => e.textContent))"],
        *([["shot", os.environ["WATERRISE_SHOT"]]] if os.environ.get("WATERRISE_SHOT") else []),
    ])
    assert got[0] == "running"
    assert got[1] == "ui-demo-c1 on c1 · editing src/views/BucketHereView.tsx"
    assert json.loads(got[2]) == ["editing src/views/BucketHereView.tsx"]
