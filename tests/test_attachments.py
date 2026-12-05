"""Files attached to a comment (p-ztka5f s1-4, amos 2026-12-05): uploaded by
the page, kept in the state folder on this machine only (decision
`attachments`), named in the message, and given to the agent by path."""

import json
import urllib.error
import urllib.request

from tests.test_chat import send
from tests.test_planning import run
from tests.test_planning_service import put, repo, server, state  # noqa: F401 (fixtures)
from waterrise import attachments, client, dirs

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def upload(port, data, name="shot.png", item="p-4k7x2m", headers=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}/api/r/demo/upload/{item}", data=data, method="POST")
    for k, v in ({client.HEADER: "1", "X-Filename": name} if headers is None else headers).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def fetch(port, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def thread(port, cid):
    _, item = client.call(port, "GET", "/api/r/demo/item/p-4k7x2m")
    return next(c for c in item["answers"]["comments"] if c["id"] == cid)


def test_an_image_and_a_file_on_a_comment_reach_the_agent_by_path(server, repo, capsys):
    status, img = upload(server, PNG)
    assert status == 200 and img["file"].endswith("-shot.png")
    status, pdf = upload(server, b"%PDF-1.4 hello", name="notes%20v2.pdf")
    assert status == 200 and pdf["file"].endswith("-notes_v2.pdf")
    status, body = client.call(server, "POST", "/api/r/demo/comment/p-4k7x2m",
                               {"on": "", "text": "", "files": [img["file"], pdf["file"]], "names": ["shot.png", "notes v2.pdf"]})
    assert status == 200, "a comment may be only its files"
    c = thread(server, body["id"])
    assert [(a["name"], a["type"], a["size"]) for a in c["files"]] == [
        ("shot.png", "image/png", len(PNG)), ("notes v2.pdf", "application/pdf", 14)]
    where = dirs.state() / "files" / "p-4k7x2m"
    assert (where / img["file"]).read_bytes() == PNG
    capsys.readouterr()
    run(repo, "status", "p-4k7x2m")
    out = capsys.readouterr().out
    assert str(where / img["file"]) in out and str(where / pdf["file"]) in out
    # In a reply as well, and the file is served: an image inline, the rest a download.
    status, more = upload(server, PNG, name="again.png")
    assert client.call(server, "POST", f"/api/r/demo/comment/p-4k7x2m/{body['id']}",
                       {"text": "and this", "files": [more["file"]]})[0] == 200
    assert thread(server, body["id"])["replies"][-1]["files"][0]["name"] == "again.png"
    status, data, headers = fetch(server, f"/api/r/demo/file/p-4k7x2m/{img['file']}")
    assert status == 200 and data == PNG and headers["Content-Type"] == "image/png"
    assert headers["Content-Disposition"].startswith("inline") and "sandbox" in headers["Content-Security-Policy"]
    status, data, headers = fetch(server, f"/api/r/demo/file/p-4k7x2m/{pdf['file']}")
    assert headers["Content-Type"] == "application/octet-stream" and headers["Content-Disposition"].startswith("attachment")
    capsys.readouterr()
    run(repo, "list", "comments", "--json")
    rows = json.loads(capsys.readouterr().out)
    assert [f["path"] for f in rows[0]["files"]] == [str(where / img["file"]), str(where / pdf["file"])]


def test_html_and_svg_are_never_rendered(server, repo):
    for name, data in (("x.html", b"<script>alert(1)</script>"), ("x.svg", b"<svg onload=alert(1)/>")):
        _, up = upload(server, data, name=name)
        _, _, headers = fetch(server, f"/api/r/demo/file/p-4k7x2m/{up['file']}")
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["Content-Disposition"].startswith("attachment")


def test_uploads_that_are_refused(server, repo):
    assert upload(server, PNG, headers={"X-Filename": "a.png"})[0] == 403, "the page's header"
    assert upload(server, PNG, item="p-zzzzzz")[0] == 404
    assert upload(server, b"")[0] == 400
    big = b"0" * (attachments.MAX_SIZE + 1)
    try:
        status = upload(server, big)[0]
    except (ConnectionError, urllib.error.URLError):
        status = 413
    assert status == 413
    # A message can only name this item's uploads.
    for files in (["../../token"], ["u12345678-nothere.png"], "u1.png", [1]):
        assert client.call(server, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": "x", "files": files})[0] == 400
    assert client.call(server, "POST", "/api/r/demo/comment/p-4k7x2m", {"on": "", "text": ""})[0] == 400
    for bad in ("..%2f..%2ftoken", "u12345678-..", "token"):
        assert fetch(server, f"/api/r/demo/file/p-4k7x2m/{bad}")[0] == 404


def test_names_are_made_safe_and_a_missing_file_says_so(tmp_path):
    assert attachments.safe_name("../../etc/passwd") == "passwd"
    assert attachments.safe_name("C:\\Users\\a\\shot 1.png") == "shot_1.png"
    assert attachments.safe_name(".hidden") == "hidden"
    assert attachments.safe_name("") == "file"
    assert len(attachments.safe_name("a" * 300 + ".png")) <= 120
    assert attachments.path("p-4k7x2m", "../x") is None
    msg = {"files": [{"name": "gone.png", "file": "uabcdef12-gone.png"}]}
    assert attachments.line("p-4k7x2m", msg).endswith("gone.png (missing)]")
