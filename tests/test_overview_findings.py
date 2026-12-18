"""The projects overview shows each project's check findings (p-waaxaw s9-1)."""

import json
import subprocess

import pytest

from tests.test_app_routes import req
from tests.test_copy_button import CHROME, NODE
from tests.test_planning import make_project, plan_text, put, run
from waterrise import client, service

LONG = "A title that is longer than thirty"           # 34 characters: a warning


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv(client.PORT_ENV, raising=False)
    messy = make_project(tmp_path / "messy")
    assert run(messy, "init") == 0
    # A title over 30 characters (a warning), and a decision recommending an
    # option it does not have (an error).
    put(messy, "draft/a.toml", plan_text(title=f'title = "{LONG}"', recommend='recommend = "pigeon"'))
    clean = make_project(tmp_path / "clean")
    assert run(clean, "init") == 0
    put(clean, "draft/a.toml", plan_text())
    import threading
    state = client.state_dir()
    srv = service.make_server(0, state)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    for root, name in ((messy, "messy"), (clean, "clean")):
        assert client.call(port, "POST", "/api/repos", {"path": str(root), "planning": str(root / "planning"),
                                                         "name": name}, auth=True)[0] == 200
    yield port
    srv.shutdown()
    srv.server_close()


def test_the_findings_route_lists_errors_first_with_their_items(two):
    status, got = req(two, "GET", "/api/r/messy/findings", headers={client.HEADER: "1"})
    assert status == 200
    assert got["errors"] == 1 and got["warnings"] == 1
    first, second = got["findings"]
    assert first["level"] == "error" and first["item"] == "p-4k7x2m" and "pigeon" in first["message"]
    assert second["level"] == "warn" and second["item"] == "p-4k7x2m" and "30" in second["message"]
    assert first["file"] == "draft/a.toml" and first["line"]
    assert req(two, "GET", "/api/r/clean/findings", headers={client.HEADER: "1"})[1] == \
        {"errors": 0, "warnings": 0, "findings": [], "more": 0}
    # The overview's list has the same, per project.
    repos = {r["slug"]: r for r in req(two, "GET", "/api/repos", headers={client.HEADER: "1"})[1]["repos"]}
    assert repos["messy"]["check"] == got and repos["clean"]["check"]["findings"] == []


@pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")
def test_the_overview_counts_the_findings_and_links_to_the_project(two):
    """The expander and Fix are on the project's page (amos, p-waaxaw c6)."""
    got = _overview(two, "?in=vscode", [
        ["waitFor", "document.querySelectorAll('.repo-card').length === 2"],
        ["eval", "document.querySelectorAll('.check-findings, [data-fix]').length"],
        ["eval", "JSON.stringify([...document.querySelectorAll('.check-count')].map(a => [a.textContent, a.getAttribute('href')]))"],
        ["eval", "document.querySelector('.check-count').closest('.repo-card').querySelector('.name').textContent"],
    ])
    assert got == [0, '[["1 error · 1 warning","/r/messy/#check"]]', "messy"]


@pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")
def test_the_projects_page_shows_an_expander_only_where_there_are_findings(two):
    steps = [
        ["waitFor", "!!document.querySelector('.lanes')"],
        ["eval", "document.querySelectorAll('.check-findings').length"],
        ["eval", "document.querySelector('.check-findings summary').textContent"],
        ["eval", "document.querySelector('.check-findings').open"],
        ["eval", "JSON.stringify([...document.querySelectorAll('.check-findings li a')].map(a => a.getAttribute('href')))"],
    ]
    import os
    if os.environ.get("WATERRISE_SHOT"):
        steps += [["click", ".check-findings summary"], ["wait", 300], ["shot", os.environ["WATERRISE_SHOT"]]]
    got = _overview(two, "r/messy/", steps)
    assert got == [1, "planning check: 1 error · 1 warning", False, '["/r/messy/i/p-4k7x2m","/r/messy/i/p-4k7x2m"]']
    assert _overview(two, "r/messy/#check", steps[:1] + [["eval", "document.querySelector('.check-findings').open"]]) == [True]
    assert _overview(two, "r/clean/", steps[:2]) == [0]


# --------------------------------------------------------------------------- #
# s9-3: the Fix button, and a fix being worked in its place
# --------------------------------------------------------------------------- #

def _overview(port, query, steps):
    from tests.test_app_client import SCRIPT
    r = subprocess.run([NODE, str(SCRIPT), CHROME, f"http://127.0.0.1:{port}/{query}", json.dumps(steps)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])["evals"]


@pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")
def test_fix_is_offered_in_vscode_only_and_posts_the_project(two):
    steps = [
        ["waitFor", "!!document.querySelector('.lanes')"],
        ["eval", "JSON.stringify([...document.querySelectorAll('[data-fix]')].map(b => b.dataset.fix))"],
    ]
    assert _overview(two, "r/messy/", steps) == ["[]"]
    got = _overview(two, "r/messy/?in=vscode", steps + [
        ["eval", "(() => { window.__posted = []; window.parent.postMessage = (m) => window.__posted.push(m); return true; })()"],
        ["click", ".check-findings summary"],
        ["click", "[data-fix=messy]"],
        ["eval", "JSON.stringify(window.__posted)"],
    ])
    assert got[0] == '["messy"]'
    assert json.loads(got[2]) == [{"wr": "fix-check", "slug": "messy"}]


@pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")
def test_a_fix_being_worked_stands_in_place_of_the_button(two, tmp_path):
    from waterrise import working
    messy = tmp_path / "messy"
    put(messy, "draft/fix.toml", plan_text(title='title = "Fix check findings"').replace('id = "p-4k7x2m"', 'id = "p-fx2x2m"', 1))
    working.touch(messy, "p-fx2x2m", "waiting")
    try:
        got = _overview(two, "r/messy/?in=vscode", [
            ["waitFor", "!!document.querySelector('[data-fixing]')"],
            ["eval", "document.querySelector('[data-fixing]').dataset.fixing"],
            ["eval", "document.querySelector('[data-fixing] .working-chip').textContent"],
            ["eval", "document.querySelectorAll('[data-fix]').length"],
        ])
    finally:
        working.clear(messy, "p-fx2x2m")
    assert got == ["p-fx2x2m", "waiting on you", 0]
