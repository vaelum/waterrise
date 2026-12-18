"""The comment client in a running app (p-waaxaw s3-…), in a real browser.

Headless Chromium over the DevTools protocol (tests/browser/app.mjs) against
the demo app of tests/appdemo.py, which forwards /__waterrise/ to a service on
a test project as the Vite plugin does. Skipped without node or a Chromium.
"""

import json
import os
import subprocess
import tomllib
import urllib.request
from pathlib import Path

import pytest

from tests import appdemo
from tests.test_app_routes import repo, server, state  # noqa: F401 (fixtures)
from tests.test_copy_button import CHROME, NODE
from tests.test_planning import run
from waterrise import answers, appserve

SCRIPT = Path(__file__).parent / "browser" / "app.mjs"
pytestmark = pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")


@pytest.fixture
def app(server, repo):
    """The demo app, running, with an app item whose url is its address."""
    assert run(repo, "app", "add", "demo", "--url", "http://127.0.0.1:1") == 0
    toml = repo / "planning" / "apps" / "demo.toml"
    aid = tomllib.loads(toml.read_text(encoding="utf-8"))["id"]
    assert run(repo, "app", "token", aid) == 0
    srv, port = appdemo.serve(server, "demo", aid)
    toml.write_text(toml.read_text(encoding="utf-8").replace("http://127.0.0.1:1", f"http://127.0.0.1:{port}"),
                    encoding="utf-8")
    yield {"id": aid, "port": port, "url": f"http://127.0.0.1:{port}/", "repo": repo}
    srv.shutdown()
    srv.server_close()


def browse(app: dict, steps: list, path: str = "") -> list:
    r = subprocess.run([NODE, str(SCRIPT), CHROME, app["url"] + path, json.dumps(steps)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])["evals"]


def threads(app: dict) -> list[dict]:
    return answers.read(app["repo"] / "planning" / "answers" / f"{app['id']}.json")["comments"]


# --------------------------------------------------------------------------- #
# s3-1: picker, box, anchor, context hook
# --------------------------------------------------------------------------- #

def test_a_click_and_ctrl_enter_make_a_comment_with_every_anchor_field(app):
    browse(app, [
        ["keys", "Alt+Shift+C"],
        ["hover", "#mounted"],
        ["click", "#mounted"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["type", "Too faint"],
        ["keys", "Control+Enter"],
        ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
    ])
    [c] = threads(app)
    a = c["anchor"]
    assert c["text"] == "Too faint"
    assert a["selector"] == "#mounted" and a["tag"] == "p" and a["text"] == "Mounted on this device"
    assert a["src"] == "src/views/BucketHereView.tsx:92:11"
    assert a["call"] == "src/views/FilesPage.tsx:212:9"
    assert a["chain"] == ["src/views/BucketHereView.tsx:92:11", "src/views/BucketHereView.tsx:85:5", "src/App.tsx:10:5"]
    assert a["components"] == ["BucketHereView", "FilesPage", "App"]
    assert set(a["rect"]) == {"x", "y", "width", "height"} and a["rect"]["width"] > 0
    assert a["styles"]["color"] == "rgb(153, 153, 153)"
    assert a["page"]["url"] == app["url"] and a["page"]["title"] == "Demo app" and a["page"]["theme"] in ("light", "dark")
    assert a["page"]["viewport"]["width"] > 0 and a["page"]["app"] == {"bucket": "photos", "route": "/"}


def test_parent_and_child_move_the_frozen_element_and_the_app_hears_nothing(app):
    got = browse(app, [
        ["keys", "Alt+Shift+C"],
        ["click", "#open"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["clickIn", ".card .row .btn"],                      # ↑ Parent: the section
        ["type", "The whole block"],
        ["keys", "Control+Enter"],
        ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
        ["eval", "JSON.stringify(window.appSaw)"],
    ])
    [c] = threads(app)
    assert c["anchor"]["tag"] == "section" and c["anchor"]["src"] == "src/views/BucketHereView.tsx:85:5"
    # The click that picked the button never reached the app, nor did the
    # chord, the typing or Ctrl+Enter: only the modifiers' own key-downs did.
    saw = json.loads(got[0])
    assert "click" not in saw and set(saw) <= {"key:Alt", "key:Shift", "key:Control"}, saw


def test_escape_cancels_and_nothing_is_saved(app):
    browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#plain"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["type", "never mind"], ["keys", "Escape"],
        ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
    ])
    assert threads(app) == []


def test_a_focus_trap_does_not_pull_focus_out_of_the_box(app):
    got = browse(app, [
        ["eval", "window.trapOn()"],
        ["keys", "Alt+Shift+C"], ["click", "#mounted"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["type", "typed past the trap"],
        ["eval", "window.__waterriseTest.root.querySelector('.card textarea').value"],
        ["eval", "JSON.stringify(window.appSaw)"],
    ])
    assert got[1] == "typed past the trap"
    assert "trap" not in json.loads(got[2])


# --------------------------------------------------------------------------- #
# s3-2: drafts restored after any reload; the panel updated in place
# --------------------------------------------------------------------------- #

import threading  # noqa: E402

R = "window.__waterriseTest.root"
OPEN_BOX = ["waitFor", f"!!{R}.querySelector('.card textarea')"]


def _seed(app, n=2):
    for i in range(n):
        answers.update(app["repo"] / "planning" / "answers" / f"{app['id']}.json", app["id"],
                       lambda d, i=i: d["comments"].append({"id": f"c{i + 1}", "on": "", "text": f"thread {i + 1}",
                                                            "at": answers.now()}))


def test_a_reload_reopens_the_box_with_its_text_and_element(app):
    got = browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#mounted"], OPEN_BOX,
        ["type", "half a thought"],
        ["reload"],
        OPEN_BOX,
        ["eval", f"{R}.querySelector('.card textarea').value"],
        ["eval", f"!!{R}.querySelector('.card .detached')"],
        ["eval", "window.__waterriseTest.overlay.frozen && window.__waterriseTest.overlay.frozen.id"],
    ])
    assert got == ["half a thought", False, "mounted"]
    assert threads(app) == []


def test_the_service_keeps_the_draft_when_the_storage_is_gone(app):
    got = browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#mounted"], OPEN_BOX,
        ["type", "kept by the service"],
        ["wait", 900],                                   # the throttled PUT
        ["eval", "localStorage.clear()"],
        ["reload"],
        OPEN_BOX,
        ["eval", f"{R}.querySelector('.card textarea').value"],
    ])
    assert got[-1] == "kept by the service"


def test_a_draft_whose_element_is_gone_opens_detached_and_still_saves(app):
    draft = {"box": {"text": "about the old banner",
                     "anchor": {"selector": "#banner", "text": "Old banner", "tag": "div", "src": "src/Banner.tsx:3:5"}},
             "replies": {}, "at": "2999-01-01T00:00:00Z"}
    got = browse(app, [
        ["eval", f"localStorage.setItem('waterrise:draft:/__waterrise/', {json.dumps(json.dumps(draft))}); true"],
        ["reload"],
        OPEN_BOX,
        ["eval", f"!!{R}.querySelector('.card .detached')"],
        ["clickIn", ".card .btn.primary"],
        ["waitFor", f"!{R}.querySelector('.card')"],
        ["eval", "localStorage.getItem('waterrise:draft:/__waterrise/')"],
    ])
    assert got[1] is True, "detached"
    [c] = threads(app)
    assert c["text"] == "about the old banner" and c["anchor"]["src"] == "src/Banner.tsx:3:5"
    assert got[2] is None, "a confirmed save clears the draft"


def test_cancel_clears_the_draft(app):
    got = browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#mounted"], OPEN_BOX, ["type", "no"],
        ["clickIn", ".card .row .btn:not(.primary):nth-last-child(2)"],
        ["wait", 900],
        ["reload"], ["wait", 500],
        ["eval", f"!!{R}.querySelector('.card')"],
    ])
    assert got == [False]


def test_a_refresh_keeps_a_reply_boxs_value_focus_and_caret(app):
    _seed(app)
    later = threading.Timer(3.0, lambda: run(app["repo"], "reply", app["id"], "c2", "An", "answer", "meanwhile"))
    later.start()
    try:
        got = browse(app, [
            ["clickIn", ".pill .count"],
            ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] textarea')"],
            ["clickIn", ".thread[data-thread=c1] textarea"],
            ["type", "half a reply"],
            ["eval", f"(() => {{ const t = {R}.querySelector('.thread[data-thread=c1] textarea'); t.setSelectionRange(4, 4); return true; }})()"],
            ["waitFor", f"{R}.querySelector('.thread[data-thread=c2]').textContent.includes('An answer meanwhile')"],
            ["eval", f"{R}.querySelector('.thread[data-thread=c1] textarea').value"],
            ["eval", f"{R}.activeElement === {R}.querySelector('.thread[data-thread=c1] textarea')"],
            ["eval", f"{R}.querySelector('.thread[data-thread=c1] textarea').selectionStart"],
        ])
    finally:
        later.join()
    assert got[1:] == ["half a reply", True, 4]


def test_a_reply_being_written_comes_back_after_a_reload(app):
    _seed(app, 1)
    got = browse(app, [
        ["clickIn", ".pill .count"],
        ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] textarea')"],
        ["clickIn", ".thread[data-thread=c1] textarea"],
        ["type", "not sent yet"],
        ["reload"],
        ["waitFor", f"!!{R}.querySelector('.panel .thread[data-thread=c1] textarea')"],
        ["eval", f"{R}.querySelector('.thread[data-thread=c1] textarea').value"],
        ["clickIn", ".thread[data-thread=c1] .btn.primary"],
        ["waitFor", f"{R}.querySelector('.thread[data-thread=c1]').textContent.includes('not sent yet') && !{R}.querySelector('.thread[data-thread=c1] textarea').value"],
    ])
    assert got == ["not sent yet"]
    assert threads(app)[0]["replies"][-1] == {**threads(app)[0]["replies"][-1], "by": "user", "text": "not sent yet"}


# --------------------------------------------------------------------------- #
# s3-3: pins, Show, reply, resolve, questions, the listening dot
# --------------------------------------------------------------------------- #

from waterrise import working  # noqa: E402

ON_MOUNTED = {"selector": "#mounted", "text": "Mounted on this device", "tag": "p",
              "src": "src/views/BucketHereView.tsx:92:11"}


def _anchored(app, text="Too faint", anchor=ON_MOUNTED):
    a, _ = answers.anchor(anchor, "app")
    answers.update(app["repo"] / "planning" / "answers" / f"{app['id']}.json", app["id"],
                   lambda d: d["comments"].append({"id": answers.next_comment_id(d), "on": "", "text": text,
                                                   "at": answers.now(), "anchor": a}))


def test_a_pin_on_the_element_opens_its_thread_and_show_flashes_it(app):
    _anchored(app)
    got = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.pin[data-pin=c1]')"],
        ["eval", f"(() => {{ const p = {R}.querySelector('.pin[data-pin=c1]').getBoundingClientRect(),"
                 " e = document.getElementById('mounted').getBoundingClientRect();"
                 " return Math.abs(p.left + 10 - e.left) < 3 && Math.abs(p.top + 10 - e.top) < 3; })()"],
        ["clickIn", ".pin[data-pin=c1]"],
        ["waitFor", f"!!{R}.querySelector('.panel .thread.flashed[data-thread=c1]')"],
        ["clickIn", ".thread[data-thread=c1] .btn.show"],
        ["eval", f"!!{R}.querySelector('.flash')"],
    ])
    assert got == [True, True]


def test_the_users_resolve_and_reopen(app):
    """A resolved thread leaves the panel (amos, p-waaxaw c4); 'N resolved · show'
    brings it back, to reopen it."""
    _anchored(app)
    got = browse(app, [
        ["clickIn", ".pill .count"],
        ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] .btn.resolve')"],
        ["clickIn", ".thread[data-thread=c1] .btn.resolve"],
        ["waitFor", f"!{R}.querySelector('.thread[data-thread=c1]')"],
        ["waitFor", f"!{R}.querySelector('.pin[data-pin=c1]')"],
        ["eval", f"{R}.querySelector('.pill .count').textContent"],
        ["eval", f"{R}.querySelector('.panel .empty').textContent"],
        ["eval", f"{R}.querySelector('[data-show-resolved]').textContent"],
    ])
    assert got == ["0", "No open comments.", "1 resolved · show"]
    assert threads(app)[0]["resolved"]["by"] == "user"
    got = browse(app, [
        ["clickIn", ".pill .count"],
        ["waitFor", f"!!{R}.querySelector('[data-show-resolved]')"],
        ["eval", f"!{R}.querySelector('.thread[data-thread=c1]')"],
        ["clickIn", "[data-show-resolved]"],
        ["waitFor", f"!!{R}.querySelector('.thread.resolved[data-thread=c1] .btn.resolve')"],
        ["eval", f"{R}.querySelector('.thread[data-thread=c1] .btn.resolve').textContent"],
        ["clickIn", ".thread[data-thread=c1] .btn.resolve"],
        ["waitFor", f"!{R}.querySelector('.thread[data-thread=c1]').classList.contains('resolved')"],
        ["eval", f"!{R}.querySelector('[data-show-resolved]')"],
    ])
    assert got == [True, "Reopen", True]
    assert "resolved" not in threads(app)[0]


def test_a_link_opens_a_resolved_thread_all_the_same(app):
    _anchored(app)
    # The user resolved it (an agent's resolve only answers it).
    answers.update(app["repo"] / "planning" / "answers" / f"{app['id']}.json", app["id"],
                   lambda d: d["comments"][0].update(resolved={"by": "user", "at": answers.now()}))
    got = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.panel .thread.resolved[data-thread=c1]')"],
        ["eval", f"{R}.querySelector('[data-show-resolved]').textContent"],
    ], path="#waterrise=c1")
    assert got == ["1 resolved · show"]


def test_a_question_is_answered_with_a_click(app):
    _anchored(app)
    assert run(app["repo"], "reply", app["id"], "c1", "Which?", "--option", "Lighter", "--option", "Darker") == 0
    got = browse(app, [
        ["clickIn", ".pill .count"],
        ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] .ask input')"],
        ["clickIn", ".thread[data-thread=c1] .ask label:nth-of-type(2) input"],
        ["clickIn", ".thread[data-thread=c1] .ask .btn.primary"],
        ["waitFor", f"!!{R}.querySelector('.thread[data-thread=c1] .answered li.picked')"],
        ["eval", f"{R}.querySelector('.thread[data-thread=c1] .answered li.picked').textContent"],
    ])
    assert got == ["✓ Darker"]
    last = threads(app)[0]["replies"][-1]
    assert last["by"] == "user" and last["picked"] == [1] and last["text"] == "Picked: Darker"


def test_the_listening_dot_follows_a_waiting_agent(app):
    on = threading.Timer(2.0, lambda: working.touch(app["repo"], app["id"], "waiting"))
    off = threading.Timer(6.0, lambda: working.clear(app["repo"], app["id"]))
    on.start(), off.start()
    try:
        got = browse(app, [
            ["eval", f"{R}.querySelector('.dot').classList.contains('on')"],
            ["waitFor", f"{R}.querySelector('.dot').classList.contains('on')"],
            ["eval", "true"],
            ["waitFor", f"!{R}.querySelector('.dot').classList.contains('on')"],
            ["eval", "true"],
        ])
    finally:
        on.join(), off.join()
        working.clear(app["repo"], app["id"])
    assert got == [False, True, True]


def test_open_in_app_opens_the_thread_and_flashes_its_element(app):
    _anchored(app)
    got = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.panel .thread[data-thread=c1]')"],
        ["eval", f"!!{R}.querySelector('.flash')"],
    ], path="#waterrise=c1")
    assert got == [True]


# --------------------------------------------------------------------------- #
# s3-4: a picture of the element, and captures
# --------------------------------------------------------------------------- #

from waterrise import attachments, client  # noqa: E402


def _png(path) -> "object":
    from PIL import Image
    img = Image.open(path)
    img.load()
    return img


def test_a_comment_has_a_picture_of_its_element(app):
    browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#open"], OPEN_BOX,
        ["clickIn", ".card .row .btn"],                      # ↑ Parent: the section, with text and a button
        ["type", "This block"], ["keys", "Control+Enter"],
        ["waitFor", f"!{R}.querySelector('.card')"],
    ])
    [c] = threads(app)
    a = c["anchor"]
    assert a["picture"].endswith(".png")
    img = _png(attachments.path(app["id"], a["picture"]))
    # The element and 24 px around it, at the page's pixel ratio (1 here).
    assert abs(img.width - (a["rect"]["width"] + 48)) <= 2 and abs(img.height - (a["rect"]["height"] + 48)) <= 2
    colours = img.convert("RGB").getcolors(maxcolors=100000)
    assert colours and len(colours) > 20, "more than a blank box: text and a button"


def test_no_picture_when_the_app_turns_them_off(app):
    toml = app["repo"] / "planning" / "apps" / "demo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + "pictures = false\n", encoding="utf-8")
    browse(app, [
        ["keys", "Alt+Shift+C"], ["click", "#mounted"], OPEN_BOX,
        ["type", "no picture"], ["keys", "Control+Enter"],
        ["waitFor", f"!{R}.querySelector('.card')"],
    ])
    [c] = threads(app)
    assert "picture" not in c["anchor"]


def test_a_capture_returns_a_fresh_picture(app, server):
    _anchored(app)
    got = {}
    asker = threading.Timer(1.5, lambda: got.update(
        r=client.call(server, "POST", f"/api/r/demo/capture/{app['id']}", {"comment": "c1"}, auth=True)))
    asker.start()
    try:
        browse(app, [["wait", 1000], ["waitFor", "true"], ["wait", 3500]])
    finally:
        asker.join(15)
    status, result = got["r"]
    assert status == 200 and result["found"] is True, result
    assert result["styles"]["color"] == "rgb(153, 153, 153)" and result["rect"]["width"] > 0
    img = _png(result["picture_path"])
    assert abs(img.width - (result["rect"]["width"] + 48)) <= 2


def test_a_capture_of_an_element_that_is_gone(app, server):
    _anchored(app, anchor={"selector": "#banner", "text": "Old", "tag": "div", "src": "src/Banner.tsx:3:5"})
    got = {}
    asker = threading.Timer(1.5, lambda: got.update(
        r=client.call(server, "POST", f"/api/r/demo/capture/{app['id']}", {"comment": "c1"}, auth=True)))
    asker.start()
    try:
        browse(app, [["wait", 4000]])
    finally:
        asker.join(15)
    status, result = got["r"]
    assert status == 200 and result["found"] is False and result["why"] == "not on the page"


# --------------------------------------------------------------------------- #
# s5-2: app_look, through the open app
# --------------------------------------------------------------------------- #

def test_app_look_sees_the_element_in_the_open_app_and_says_when_it_is_closed(app, server, state, monkeypatch):
    import threading
    from waterrise import client, mcp as workplan
    (state / "service.json").write_text(json.dumps({"port": server}), encoding="utf-8")
    monkeypatch.setattr(appserve, "CAPTURE_WAIT", 2.0)
    anchor = {"selector": "#mounted", "text": "Mounted on this device", "tag": "p",
              "src": "src/views/BucketHereView.tsx:92:11"}
    gone = {"selector": "#nowhere", "text": "Gone", "tag": "p"}
    for text, a in (("faint", anchor), ("gone", gone)):
        req = urllib.request.Request(app["url"] + "__waterrise/comments", method="POST",
                                     data=json.dumps({"text": text, "anchor": a}).encode(),
                                     headers={"Content-Type": "application/json"})
        assert urllib.request.urlopen(req, timeout=10).status == 200
    # Closed: no window answers.
    text, png = workplan.tool_look(app["id"], "c1", app["repo"])
    assert text.startswith("NOT OPEN") and "the app is not open" in text and png is None
    # Open: the client answers with a fresh picture, the rect and the styles.
    opened = threading.Thread(target=browse, args=(app, [["wait", 9000]]))
    opened.start()
    try:
        for _ in range(3):
            text, png = workplan.tool_look(app["id"], "c1", app["repo"])
            if not text.startswith("NOT OPEN"):
                break
        assert text.startswith(f"{app['id']} c1, as the app shows it now"), text
        assert "color: rgb(153, 153, 153)" in text and "× " in text
        assert png and png.startswith(b"\x89PNG")
        text, png = workplan.tool_look(app["id"], "c2", app["repo"])
        assert text.startswith("NOT ON THE PAGE") and png is None
    finally:
        opened.join(30)
    assert client.service_info()["port"] == server


# --------------------------------------------------------------------------- #
# s5-3: the app item's page in the planning service
# --------------------------------------------------------------------------- #

YEET = {"id": "c-mxrdvs50-e54ir", "created": "2026-11-02T10:00:00Z", "updated": "2026-11-02T10:00:00Z",
        "status": "open", "text": "Spacing is off here",
        "target": {"src": "src/views/FilesPage.tsx:40:5", "chain": ["<div> src/views/FilesPage.tsx:40:5"],
                   "components": ["FilesPage"], "selector": "#open", "tag": "button", "text": "Open folder"},
        "page": {"url": "http://localhost:1420/files", "title": "Files"},
        "thread": []}


def test_the_app_items_page_shows_source_picture_and_open_in_app(app, server, tmp_path):
    # One made in the app, with its picture; one imported from yeet.
    browse(app, [
        ["keys", "Alt+Shift+C"], ["hover", "#mounted"], ["click", "#mounted"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["type", "Too faint"], ["keys", "Control+Enter"],
        ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
    ])
    old = tmp_path / "ui-comments"
    old.mkdir()
    (old / "c-mxrdvs50-e54ir.json").write_text(json.dumps(YEET), encoding="utf-8")
    assert run(app["repo"], "app", "import", app["id"], str(old)) == 0
    page = {**app, "url": f"http://127.0.0.1:{server}/r/demo/i/{app['id']}"}
    got = browse(page, [
        ["waitFor", "document.querySelectorAll('.app-comments .thread').length === 2"],
        ["eval", "JSON.stringify([...document.querySelectorAll('.app-src-line')].map(e => e.textContent))"],
        ["waitFor", "[...document.querySelectorAll('.app-picture img')].some(i => i.complete && i.naturalWidth > 0)"],
        ["eval", "JSON.stringify([...document.querySelectorAll('a.open-in-app')].map(a => a.getAttribute('href')))"],
        ["eval", "document.querySelector('[data-legacy=\"c-mxrdvs50-e54ir\"]') !== null"],
        *([["shot", os.environ["WATERRISE_SHOT"]]] if os.environ.get("WATERRISE_SHOT") else []),
    ])
    assert json.loads(got[0]) == ["src/views/BucketHereView.tsx:92:11", "src/views/FilesPage.tsx:40:5"]
    hrefs = json.loads(got[1])
    assert hrefs == [app["url"] + "#waterrise=c1", "http://localhost:1420/files#waterrise=c2"]
    assert got[2] is True
    # Open in app: the demo app at that address flashes the element.
    flashed = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.panel .thread[data-thread=c1]')"],
        ["eval", f"!!{R}.querySelector('.flash')"],
    ], path=hrefs[0][len(app["url"]):])
    assert flashed == [True]


# --------------------------------------------------------------------------- #
# s6-4: the restart dialog in the app
# --------------------------------------------------------------------------- #

class _Restart:
    id = "r1"
    reasons = [{"reason": "vite.config.ts changed", "thread": "c3"}]


def _ask_in_background(app, **kw):
    import threading
    got = {}
    t = threading.Thread(target=lambda: got.update(how=appserve.CONSENT.ask(app["id"], _Restart(), **kw)))
    t.start()
    return t, got


def test_the_dialog_counts_down_and_enter_is_restart_now(app):
    t, got = _ask_in_background(app, countdown=10, is_open=lambda: True)
    out = browse(app, [
        ["waitFor", f"!!{R}.querySelector('.restart')"],
        ["eval", f"{R}.querySelector('.restart h2').textContent"],
        ["eval", f"{R}.querySelector('.restart li').textContent"],
        ["eval", f"parseInt({R}.querySelector('.restart .secs').textContent)"],
        *([["shot", os.environ["WATERRISE_SHOT"]]] if os.environ.get("WATERRISE_SHOT") else []),
        ["reload"],                                  # the time left is the service's
        ["waitFor", f"!!window.__waterriseTest && !!{R}.querySelector('.restart')"],
        ["eval", f"parseInt({R}.querySelector('.restart .secs').textContent)"],
        ["keys", "Enter"],
        ["waitFor", f"!{R}.querySelector('.restart')"],
    ])
    t.join(10)
    assert got["how"] == "now"
    assert out[0] == "Claude needs to restart the app" and out[1].startswith("vite.config.ts changed")
    assert 8 <= out[2] <= 10 and out[3] <= out[2]


def test_not_now_hides_it_and_the_pill_restarts_at_once(app):
    t, got = _ask_in_background(app, countdown=10, snooze=120, is_open=lambda: True)
    out = browse(app, [
        ["waitFor", f"!!window.__waterriseTest && !!{R}.querySelector('.restart')"],
        ["clickIn", ".restart .btn:not(.primary)"],
        ["waitFor", f"!{R}.querySelector('.restart') && !{R}.querySelector('.pill .pending').hidden"],
        ["eval", f"{R}.querySelector('.pill .pending').textContent"],
        ["clickIn", ".pill .pending"],
        ["waitFor", f"{R}.querySelector('.pill .pending').hidden"],
    ])
    t.join(10)
    assert out == ["Restart pending · Restart now"] and got["how"] == "now"
