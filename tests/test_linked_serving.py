"""Linked reports in the service (p-ztka5f s2-2): the document is read from
disk, framed inside its folder's route so its relative URLs load its files,
and nothing outside that folder is served."""

import http.client
import json
import os

import pytest

from tests.test_linked_reports import link
from tests.test_reports import new_report, proj, served  # noqa: F401  (fixtures)

LINKED = ("<!doctype html>\n<html><head><title>bench</title><link rel=stylesheet href=style.css></head>"
          "<body><h2>Read throughput</h2><img src=img/a.png></body></html>\n")


def raw(port: int, path: str) -> tuple[int, bytes, dict]:
    """GET a path as written: urllib would neither keep `..` nor leave `%2e` alone."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest("GET", path, skip_accept_encoding=True)
    c.endheaders()
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body, dict(r.getheaders())


@pytest.fixture
def linked(proj):  # noqa: F811
    bench = proj / "bench"
    (bench / "img").mkdir(parents=True)
    (bench / "out.html").write_text(LINKED, encoding="utf-8", newline="\n")
    (bench / "style.css").write_bytes(b"h2 { color: teal }\n")
    (bench / "img" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (bench / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    (proj / "secret.txt").write_text("in the checkout, not in the folder\n", encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "bench/out.html")
    toml.write_text(toml.read_text(encoding="utf-8").replace("source = ", 'about = "p-4k7x2m"\nsource = '),
                    encoding="utf-8")
    return proj, rid


def test_the_view_frames_a_linked_report_inside_its_folder(linked, served):
    from tests.test_planning_service import req

    proj, rid = linked
    status, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert status == 200
    assert view["linked"] is True and view["source"] == "bench/out.html"
    assert view["source_path"] == str((proj / "bench" / "out.html").resolve())
    assert view["document_problem"] is None
    assert view["document"].startswith(f"/r/demo/{rid}/a/out.html?v=")
    # The plan's list says the same.
    status, plan, _ = req(served, "GET", "/api/r/demo/item/p-4k7x2m")
    entry = next(r for r in plan["reports"] if r["id"] == rid)
    assert entry["linked"] is True and entry["source"] == "bench/out.html" and entry["document_problem"] is None


def test_a_stored_report_says_it_is_not_linked(proj, served):  # noqa: F811
    from tests.test_planning_service import req

    toml, doc, rid = new_report(proj)
    status, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert view["linked"] is False and view["source"] is None and view["document_problem"] is None
    doc.unlink()
    status, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert "does not exist" in view["document_problem"]


def test_the_document_and_its_files_are_served(linked, served):
    from tests.test_planning_service import req

    proj, rid = linked
    status, body, headers = raw(served, f"/r/demo/{rid}/a/out.html")
    assert status == 200 and body.startswith(LINKED.encode())
    assert b"postMessage" in body[len(LINKED):]                    # the picker, as for a stored one
    csp = headers["Content-Security-Policy"]
    prefix = f"http://127.0.0.1:{served}/r/demo/{rid}/a/"
    assert csp.startswith("sandbox allow-scripts;") and "allow-same-origin" not in csp
    assert "default-src 'none'" in csp and "connect-src" not in csp and "base-uri 'none'" in csp
    for directive in ("script-src", "style-src", "img-src", "font-src"):
        assert prefix in next(d for d in csp.split(";") if d.strip().startswith(directive))
    assert "*" not in csp and "https:" not in csp
    # report.html sends a linked one on to its folder's route.
    status, _, headers = raw(served, f"/r/demo/{rid}/report.html?v=1")
    assert status == 302 and headers["Location"] == f"/r/demo/{rid}/a/out.html?v=1"
    # Its relative URLs: style.css and img/a.png, beside it and below.
    status, body, headers = raw(served, f"/r/demo/{rid}/a/style.css")
    assert status == 200 and body == b"h2 { color: teal }\n" and headers["Content-Type"].startswith("text/css")
    status, body, headers = raw(served, f"/r/demo/{rid}/a/img/a.png")
    assert status == 200 and headers["Content-Type"] == "image/png"
    # An edit shows on the next load: nothing is kept.
    (proj / "bench" / "out.html").write_text(LINKED.replace("Read", "Write"), encoding="utf-8", newline="\n")
    assert b"Write throughput" in raw(served, f"/r/demo/{rid}/a/out.html")[1]
    assert req(served, "GET", f"/r/demo/{rid}/report.html")[0] == 200     # followed


@pytest.mark.parametrize("path", [
    "../out.html",                         # out of a/ altogether
    "../../../secret.txt",
    "%2e%2e/%2e%2e/secret.txt",            # encoded
    "%2e%2e%2fsecret.txt",                 # an encoded slash inside one part
    "img/%2e%2e/%2e%2e/secret.txt",
    "%2fetc%2fpasswd",                     # absolute
    "/etc/passwd",
    "..%5csecret.txt",                     # a backslash
    ".env",                                # a dot-file in the folder
    "nothing.css",
])
def test_nothing_outside_the_folder_is_served(linked, served, path):
    proj, rid = linked
    status, body, _ = raw(served, f"/r/demo/{rid}/a/{path}")
    assert status in (404, 400) and b"in the checkout" not in body and b"root:" not in body


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_out_of_the_folder_is_not_followed(linked, served, tmp_path_factory):
    proj, rid = linked
    outside = tmp_path_factory.mktemp("elsewhere") / "x.css"
    outside.write_text("outside\n", encoding="utf-8")
    (proj / "bench" / "out.css").symlink_to(outside)
    (proj / "bench" / "up.css").symlink_to(proj / "secret.txt")           # in the checkout, not the folder
    (proj / "bench" / "up").symlink_to(proj)                              # a folder out
    (proj / "bench" / "img" / "b.png").symlink_to(proj / "bench" / "img" / "a.png")   # inside: fine
    assert raw(served, f"/r/demo/{rid}/a/out.css")[0] == 404
    assert raw(served, f"/r/demo/{rid}/a/up.css")[0] == 404
    assert raw(served, f"/r/demo/{rid}/a/up/secret.txt")[0] == 404
    assert raw(served, f"/r/demo/{rid}/a/img/b.png")[0] == 200


def test_a_stored_report_has_no_folder_route(proj, served):  # noqa: F811
    toml, doc, rid = new_report(proj)
    assert raw(served, f"/r/demo/{rid}/a/{doc.name}")[0] == 404
    assert raw(served, f"/r/demo/{rid}/a/{toml.name}")[0] == 404


def test_a_missing_or_refused_source_is_a_problem_not_a_page(linked, served):
    from tests.test_planning_service import req

    proj, rid = linked
    (proj / "bench" / "out.html").unlink()
    status, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert view["linked"] is True and "does not exist" in view["document_problem"]
    assert raw(served, f"/r/demo/{rid}/a/out.html")[0] == 404
    assert raw(served, f"/r/demo/{rid}/a/style.css")[0] == 404           # no document, no folder
    assert raw(served, f"/r/demo/{rid}/report.html")[0] == 404
    toml = proj / "planning" / "reports" / "nas-throughput.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("bench/out.html", "../out.html"), encoding="utf-8")
    status, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert "goes up out of the main checkout" in view["document_problem"] and view["source_path"] is None
    status, plan, _ = req(served, "GET", "/api/r/demo/item/p-4k7x2m")
    assert "goes up" in next(r for r in plan["reports"] if r["id"] == rid)["document_problem"]


def test_a_comment_on_an_element_of_a_linked_report(linked, served):
    from tests.test_planning_service import req

    proj, rid = linked
    anchor = {"selector": "body > h2", "text": "Read throughput", "tag": "h2"}
    status, _, _ = req(served, "POST", f"/api/r/demo/comment/{rid}", {"on": "", "text": "a chart", "anchor": anchor})
    assert status == 200
    ans = json.loads((proj / "planning" / "answers" / f"{rid}.json").read_text(encoding="utf-8"))
    assert ans["comments"][0]["anchor"] == anchor
