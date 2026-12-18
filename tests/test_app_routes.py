"""The routes a running app's page reaches through its dev server (p-waaxaw s2-1)."""

import json
import threading
import tomllib
import urllib.error
import urllib.request

import pytest

from waterrise import answers, apps, client, service
from tests.test_planning import make_project, plan_text, put, run


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv(client.PORT_ENV, raising=False)
    return client.state_dir()


def _app(root, name, url):
    assert run(root, "app", "add", name, "--url", url) == 0
    return tomllib.loads((root / "planning" / "apps" / f"{name}.toml").read_text(encoding="utf-8"))["id"]


@pytest.fixture
def repo(tmp_path, state):
    root = make_project(tmp_path / "repo")
    assert run(root, "init") == 0
    put(root, "draft/a.toml", plan_text())
    return root


@pytest.fixture
def two(repo):
    """Two apps in the project, each with its token."""
    a = _app(repo, "one", "http://localhost:1420")
    b = _app(repo, "two", "http://localhost:5173")
    assert run(repo, "app", "token", a) == 0 and run(repo, "app", "token", b) == 0
    return a, b


@pytest.fixture
def server(state, repo):
    srv = service.make_server(0, state)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    status, entry = client.call(port, "POST", "/api/repos",
                                {"path": str(repo), "planning": str(repo / "planning"), "name": "demo"}, auth=True)
    assert status == 200
    yield port
    srv.shutdown()
    srv.server_close()


def req(port, method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            got = resp.read()
            return resp.status, (json.loads(got) if resp.headers.get_content_type() == "application/json" else got)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def bearer(item_id):
    return {"Authorization": f"Bearer {apps.read_token(item_id)['token']}"}


ROUTES = [("GET", "client.js", None), ("GET", "comments", None), ("POST", "comments", {"text": "hi"}),
          ("POST", "comments/c1/reply", {"text": "more"}), ("PUT", "comments/c1/resolve", {"resolved": True}),
          ("POST", "upload", None), ("GET", "file/u12345678-x.png", None), ("GET", "events?wait=0", None),
          ("GET", "listening", None), ("GET", "draft", None), ("PUT", "draft", {"draft": {"text": "x"}}),
          ("DELETE", "draft", None), ("GET", "restart", None), ("POST", "restart", {"answer": "now"})]


def _seed(repo, item_id):
    answers.update(repo / "planning" / "answers" / f"{item_id}.json", item_id,
                   lambda d: d["comments"].append({"id": "c1", "on": "", "text": "x", "at": answers.now()}))


@pytest.mark.parametrize("method, rest, body", ROUTES)
def test_every_app_route_refuses_without_the_apps_own_token(server, repo, two, method, rest, body):
    a, b = two
    _seed(repo, a)
    path = f"/app/demo/{a}/{rest}"
    raw = b"png" if rest == "upload" else None
    assert req(server, method, path, body, raw=raw)[0] == 403, "no token"
    assert req(server, method, path, body, bearer(b), raw=raw)[0] == 403, "another app's token"
    control = {"Authorization": f"Bearer {client.token()}", client.HEADER: "1"}
    assert req(server, method, path, body, control, raw=raw)[0] == 403, "the control token"
    assert req(server, method, path, body, {**control, "Origin": "http://localhost:1420"}, raw=raw)[0] == 403
    assert req(server, method, path, body, {**bearer(a), "Origin": "http://evil.example"}, raw=raw)[0] == 403
    assert req(server, method, path, body, {**bearer(a), "Origin": "http://localhost:5173"}, raw=raw)[0] == 403, \
        "the other app's origin"
    assert req(server, method, path, body, {**bearer(a), "Sec-Fetch-Site": "cross-site"}, raw=raw)[0] == 403
    status, _ = req(server, method, path, body, {**bearer(a), "Origin": "http://localhost:1420"}, raw=raw)
    assert status in (200, 404), status      # 404: the attachment that is not there


def test_with_its_token_it_reaches_only_its_item(server, repo, two):
    a, b = two
    h = {**bearer(a), "Origin": "http://localhost:1420"}
    status, made = req(server, "POST", f"/app/demo/{a}/comments",
                       {"text": "too faint", "anchor": {"selector": "p", "text": "Mounted", "tag": "p",
                                                        "src": "src/X.tsx:4:7"}}, h)
    assert status == 200 and made["id"] == "c1" and made["anchor"]["src"] == "src/X.tsx:4:7"
    assert answers.read(repo / "planning" / "answers" / f"{a}.json")["comments"][0]["text"] == "too faint"
    # Not the other app, not a plan, not a decision, not the page's API.
    assert req(server, "GET", f"/app/demo/{b}/comments", headers=h)[0] == 403
    assert req(server, "GET", "/app/demo/p-4k7x2m/comments", headers=h)[0] == 404
    assert req(server, "PUT", "/api/r/demo/decision/p-4k7x2m/alerts", {"selected": ["mail"]},
               {**h, client.HEADER: "1"})[0] == 403
    assert req(server, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": "x"}, {**h, client.HEADER: "1"})[0] == 403
    assert req(server, "POST", "/api/shutdown", {}, {**bearer(a), client.HEADER: "1"})[0] == 403
    assert req(server, "GET", f"/app/nope/{a}/comments", headers=h)[0] == 404


def test_the_users_reply_and_resolve(server, repo, two):
    a, _ = two
    h = bearer(a)
    assert req(server, "POST", f"/app/demo/{a}/comments", {"text": "one"}, h)[0] == 200
    assert run(repo, "reply", a, "c1", "Which?", "--option", "Left", "--option", "Right") == 0
    status, t = req(server, "POST", f"/app/demo/{a}/comments/c1/reply", {"pick": [1]}, h)
    assert status == 200 and t["replies"][-1]["text"] == "Picked: Right" and t["waits_on"] == "agent"
    assert req(server, "POST", f"/app/demo/{a}/comments/c1/reply", {"pick": [0]}, h)[0] == 409
    assert run(repo, "claim", a, "c1", "--agent", "ui-x") == 0
    status, t = req(server, "PUT", f"/app/demo/{a}/comments/c1/resolve", {"resolved": True}, h)
    assert status == 200 and t["resolved"]["by"] == "user" and "claimed" not in t
    status, view = req(server, "GET", f"/app/demo/{a}/comments", headers=h)
    assert [x["id"] for x in view["threads"]] == ["c1"] and view["threads"][0]["resolved"]
    assert req(server, "POST", f"/app/demo/{a}/comments/c9/reply", {"text": "x"}, h)[0] == 404


def test_a_picture_is_uploaded_then_named_by_the_comment(server, repo, two):
    a, b = two
    h = bearer(a)
    status, up = req(server, "POST", f"/app/demo/{a}/upload", headers={**h, "X-Filename": "pick.png"},
                     raw=b"\x89PNG\r\n\x1a\nfake")
    assert status == 200
    anchor = {"selector": "p", "text": "t", "tag": "p", "picture": up["file"]}
    status, t = req(server, "POST", f"/app/demo/{a}/comments", {"text": "look", "anchor": anchor}, h)
    assert status == 200 and t["anchor"]["picture"] == up["file"] and t["anchor"]["picture_url"] == f"file/{up['file']}"
    status, data = req(server, "GET", f"/app/demo/{a}/file/{up['file']}", headers=h)
    assert status == 200 and data == b"\x89PNG\r\n\x1a\nfake"
    # A picture that was not uploaded for this app is refused.
    bad = {**anchor, "picture": "u00000000-other.png"}
    assert req(server, "POST", f"/app/demo/{a}/comments", {"text": "look", "anchor": bad}, h)[0] == 400


def test_events_return_when_the_threads_change(server, repo, two):
    a, _ = two
    h = bearer(a)
    _, first = req(server, "GET", f"/app/demo/{a}/events?wait=0", headers=h)
    status, same = req(server, "GET", f"/app/demo/{a}/events?wait=0.3&since={first['signature']}", headers=h)
    assert status == 200 and same["changed"] is False
    t = threading.Timer(0.3, lambda: run(repo, "claim", a, "c1", "--agent", "x"))
    _seed(repo, a)
    _, now = req(server, "GET", f"/app/demo/{a}/events?wait=0", headers=h)
    assert now["signature"] != first["signature"]
    t.start()
    status, later = req(server, "GET", f"/app/demo/{a}/events?wait=5&since={now['signature']}", headers=h)
    t.join()
    assert later["changed"] is True


def test_a_token_is_never_printed_and_rotates(repo, two, capsys):
    a, _ = two
    before = apps.read_token(a)["token"]
    capsys.readouterr()
    assert run(repo, "app", "token", a) == 0
    out = capsys.readouterr()
    assert before not in out.out + out.err and str(apps.token_path(a)) in out.out
    assert run(repo, "app", "token", a, "--rotate") == 0
    assert apps.read_token(a)["token"] != before
    import os, stat
    if os.name == "posix":
        assert stat.S_IMODE(apps.token_path(a).stat().st_mode) == 0o600


# --------------------------------------------------------------------------- #
# s2-2: drafts
# --------------------------------------------------------------------------- #

def test_a_draft_survives_a_service_restart_and_delete_clears_it(state, repo, two):
    a, _ = two
    h = bearer(a)
    draft = {"box": {"text": "half a thought", "anchor": {"selector": "p", "src": "src/X.tsx:4:7"}},
             "replies": {"c1": "and a reply"}}

    def serve():
        srv = service.make_server(0, state)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        assert client.call(port, "POST", "/api/repos", {"path": str(repo), "planning": str(repo / "planning"),
                                                        "name": "demo"}, auth=True)[0] == 200
        return srv, port

    srv, port = serve()
    assert req(port, "GET", f"/app/demo/{a}/draft", headers=h)[1]["draft"] is None
    status, got = req(port, "PUT", f"/app/demo/{a}/draft", {"draft": draft}, h)
    assert status == 200 and got["draft"] == draft
    srv.shutdown()
    srv.server_close()

    srv, port = serve()
    try:
        status, got = req(port, "GET", f"/app/demo/{a}/draft", headers=h)
        assert status == 200 and got["draft"] == draft and got["at"]
        assert req(port, "DELETE", f"/app/demo/{a}/draft", headers=h)[0] == 200
        assert req(port, "GET", f"/app/demo/{a}/draft", headers=h)[1]["draft"] is None
        assert req(port, "PUT", f"/app/demo/{a}/draft", {"draft": "text"}, h)[0] == 400
        assert req(port, "PUT", f"/app/demo/{a}/draft", {"draft": {"t": "x" * 70000}}, h)[0] == 413
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------------------------------- #
# s2-3: captures
# --------------------------------------------------------------------------- #

from waterrise import appserve  # noqa: E402


def _comment(port, a):
    anchor = {"selector": "main > p", "text": "Mounted", "tag": "p", "src": "src/X.tsx:4:7"}
    assert req(port, "POST", f"/app/demo/{a}/comments", {"text": "look", "anchor": anchor}, bearer(a))[0] == 200


def test_a_client_answers_a_capture(server, repo, two):
    a, _ = two
    _comment(server, a)
    got = {}
    asker = threading.Thread(target=lambda: got.update(
        r=client.call(server, "POST", f"/api/r/demo/capture/{a}", {"comment": "c1"}, auth=True)))
    asker.start()
    h = bearer(a)
    # The client hears of it through events, then takes it.
    _, ev = req(server, "GET", f"/app/demo/{a}/events?wait=0", headers=h)
    pending = []
    for _ in range(40):
        pending = req(server, "GET", f"/app/demo/{a}/captures", headers=h)[1]["captures"]
        if pending:
            break
        threading.Event().wait(0.05)
    assert len(pending) == 1 and pending[0]["comment"] == "c1" and pending[0]["anchor"]["src"] == "src/X.tsx:4:7"
    _, up = req(server, "POST", f"/app/demo/{a}/upload", headers={**h, "X-Filename": "look.png"}, raw=b"\x89PNGlook")
    status, _ = req(server, "POST", f"/app/demo/{a}/captures/{pending[0]['id']}",
                    {"found": True, "picture": up["file"], "rect": {"x": 1, "y": 2, "width": 3, "height": 4},
                     "styles": {"color": "red"}}, h)
    assert status == 200
    asker.join(10)
    status, result = got["r"]
    assert status == 200 and result["found"] is True and result["styles"] == {"color": "red"}
    assert result["picture_path"] and open(result["picture_path"], "rb").read() == b"\x89PNGlook"
    # Answered once only, and gone from the queue.
    assert req(server, "POST", f"/app/demo/{a}/captures/{pending[0]['id']}", {"found": True}, h)[0] == 404
    assert req(server, "GET", f"/app/demo/{a}/captures", headers=h)[1]["captures"] == []


def test_with_no_client_a_capture_ends_the_app_is_not_open(server, repo, two):
    a, _ = two
    _comment(server, a)
    assert appserve.CAPTURE_WAIT == 10.0
    status, body = client.call(server, "POST", f"/api/r/demo/capture/{a}", {"comment": "c1", "wait": 0.3}, auth=True)
    assert status == 503 and "the app is not open" in body["error"]


def test_a_capture_needs_the_control_token_and_a_comment(server, repo, two):
    a, _ = two
    _comment(server, a)
    assert client.call(server, "POST", f"/api/r/demo/capture/{a}", {"comment": "c1"})[0] == 403
    assert req(server, "POST", f"/api/r/demo/capture/{a}", {"comment": "c1"}, {**bearer(a), client.HEADER: "1"})[0] == 403
    assert client.call(server, "POST", f"/api/r/demo/capture/{a}", {"comment": "c9", "wait": 0.1}, auth=True)[0] == 404
    assert client.call(server, "POST", "/api/r/demo/capture/p-4k7x2m", {"comment": "c1"}, auth=True)[0] == 404
