"""Stored and linked reports told apart (p-ztka5f s2-4): the repository's
cards say a report is linked and name its file, and a comment on a linked
report names, for the agent, the file on disk to change."""

import json

from tests.test_linked_serving import linked  # noqa: F401  (fixture)
from tests.test_planning import run
from tests.test_planning_service import req
from tests.test_reports import proj, served  # noqa: F401  (fixtures)


def test_cards_and_comments_name_the_linked_file(linked, served, capsys):  # noqa: F811
    proj, rid = linked
    _, repo, _ = req(served, "GET", "/api/r/demo")
    card = next(i for i in repo["items"] if i["id"] == rid)
    assert card["linked"] is True and card["source"] == "bench/out.html"
    status, _, _ = req(served, "POST", f"/api/r/demo/comment/{rid}", {"on": "", "text": "Make the heading bigger"})
    assert status == 200
    path = str((proj / "bench" / "out.html").resolve())
    capsys.readouterr()
    run(proj, "status", rid, "--json")
    work = json.loads(capsys.readouterr().out)[0]["for_agent"]
    assert any(w["what"] == "comment" and f"[linked file: {path}]" in w["text"] for w in work)
    run(proj, "list", "comments")
    assert f"[linked file: {path}]" in capsys.readouterr().out
    run(proj, "list", "comments", "--json")
    assert json.loads(capsys.readouterr().out)[0]["linked_file"] == path


def test_a_missing_linked_file_keeps_its_threads(linked, served):  # noqa: F811
    proj, rid = linked
    req(served, "POST", f"/api/r/demo/comment/{rid}", {"on": "", "text": "still here?"})
    (proj / "bench" / "out.html").unlink()
    _, view, _ = req(served, "GET", f"/api/r/demo/item/{rid}")
    assert view["linked"] and "does not exist" in view["document_problem"]
    assert [c["text"] for c in view["answers"]["comments"]] == ["still here?"]
