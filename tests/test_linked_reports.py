"""Linked reports: a sidecar whose `source` names an HTML file in the project,
never copied, and what check says about it (p-ztka5f s2-1)."""

import os
from pathlib import Path

import pytest

from tests.test_planning import put, run
from tests.test_reports import findings, new_report, proj  # noqa: F401  (a fixture)
from waterrise import central, check, folder

HEAD = ('id = "h-4k7x2m"\nkind = "report"\ntitle = "Bench"\nsummary = "numbers"\n'
        'created = 2026-12-01\nupdated = 2026-12-01\n')
PAGE = "<!doctype html>\n<html><head><title>bench</title></head><body><main>numbers</main></body></html>\n"


def link(toml: Path, doc: Path, source: str) -> None:
    """Turn the stored pair `new report` made into a linked report."""
    doc.unlink()
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text.replace('# about = "p-xxxxxx"', f'source = "{source}"'), encoding="utf-8")
    assert "source = " in toml.read_text(encoding="utf-8")


def errors(root: Path) -> list[str]:
    return [m for _, lvl, m in findings(root) if lvl == "error"]


def test_a_linked_report_is_accepted(proj):
    put_page = proj / "bench" / "out.html"
    put_page.parent.mkdir()
    put_page.write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "bench/out.html")
    assert findings(proj) == []
    f = folder.read(proj / "planning", proj)
    it = f.get(rid)
    assert check.report_document(it, f) == put_page.resolve()
    assert check.report_document(it) == put_page.resolve()      # without the folder, as the service calls it
    assert check.linked_source(it, f) == (put_page.resolve(), None)


def test_a_missing_source_is_an_error(proj):
    toml, doc, rid = new_report(proj)
    link(toml, doc, "bench/gone.html")
    assert ("reports/nas-throughput.toml", "error", "its source bench/gone.html does not exist") in findings(proj)


def test_source_with_file_is_an_error(proj):
    (proj / "out.html").write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    toml.write_text(toml.read_text(encoding="utf-8") + 'file = "nas-throughput.html"\n', encoding="utf-8")
    assert any("source and file are exclusive" in m for m in errors(proj))


def test_going_up_out_of_the_checkout_is_refused(proj, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere") / "x.html"
    outside.write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, os.path.relpath(outside, proj).replace(os.sep, "/"))
    assert any("goes up out of the main checkout" in m for m in errors(proj))


def test_up_and_back_in_is_fine(proj):
    (proj / "out.html").write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "planning/../out.html")
    assert findings(proj) == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_out_of_the_checkout_is_refused(proj, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere") / "x.html"
    outside.write_text(PAGE, encoding="utf-8")
    (proj / "out.html").symlink_to(outside)
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    assert any("symlink that leads out of the main checkout" in m for m in errors(proj))
    f = folder.read(proj / "planning", proj)
    assert check.linked_source(f.get(rid), f)[0] is None


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_inside_the_checkout_is_fine(proj):
    (proj / "real.html").write_text(PAGE, encoding="utf-8")
    (proj / "out.html").symlink_to(proj / "real.html")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    assert findings(proj) == []


def test_an_absolute_source_is_refused_in_a_repository_project(proj):
    (proj / "out.html").write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, str((proj / "out.html").resolve()).replace(os.sep, "/"))
    assert any("is absolute" in m for m in errors(proj))


def test_a_source_that_is_not_html_is_refused(proj):
    (proj / "out.txt").write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.txt")
    assert any("is not an .html file" in m for m in errors(proj))


@pytest.mark.parametrize("snippet, said", [
    ('<script src="https://cdn.example.org/chart.js"></script>', "loads something from another origin"),
    ('<p>token ghp_' + "a" * 36 + "</p>", "looks like a credential"),
])
def test_remote_resources_and_credentials_in_a_linked_file_are_warnings(proj, snippet, said):
    (proj / "out.html").write_text(PAGE.replace("</main>", snippet + "</main>"), encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    got = findings(proj)
    assert not [m for _, lvl, m in got if lvl == "error"], got
    warns = [(f, m) for f, lvl, m in got if lvl == "warn" and said in m]
    assert warns and warns[0][0] == "reports/nas-throughput.toml" and "its source out.html" in warns[0][1]
    assert run(proj, "check", "--no-git") == 0
    assert run(proj, "check", "--no-git", "--strict") != 0


def test_not_html_in_a_linked_file_is_a_warning(proj):
    (proj / "out.html").write_text("just text\n", encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    got = findings(proj)
    assert [lvl for _, lvl, m in got if "is not an HTML document" in m] == ["warn"], got


def test_a_linked_file_outside_the_planning_folder_is_not_a_stray_document(proj):
    put(proj, "reports/other.html", PAGE)       # a document with no sidecar still is one
    (proj / "out.html").write_text(PAGE, encoding="utf-8")
    toml, doc, rid = new_report(proj)
    link(toml, doc, "out.html")
    assert [(f, lvl) for f, lvl, _ in findings(proj)] == [("reports/other.html", "warn")]


def test_an_absolute_source_in_a_central_project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = central.root()
    planning = repo / "demo" / "planning"
    (planning / "reports").mkdir(parents=True)
    (planning / "planning.toml").write_text("format = 1\n", encoding="utf-8")
    page = tmp_path / "project" / "out.html"
    page.parent.mkdir()
    page.write_text(PAGE, encoding="utf-8")
    (planning / "reports" / "bench.toml").write_text(
        HEAD + f'source = "{page.as_posix()}"\n', encoding="utf-8")
    f = folder.read(planning, repo)
    rep = check.run(f, git=False)
    assert [(x.file, x.level, x.message) for x in rep.findings if x.level != "info"] == []
    assert check.report_document(f.get("h-4k7x2m"), f) == page.resolve()
    # Relative, with no registered checkout to read it against: refused.
    (planning / "reports" / "bench.toml").write_text(
        HEAD + 'source = "out.html"\n',
        encoding="utf-8")
    rep = check.run(folder.read(planning, repo), git=False)
    assert any("checkout is not known" in x.message for x in rep.findings if x.level == "error")
