"""`waterrise open FILE` (p-ztka5f s2-3): the linked report on an HTML file in
the project, found or made, and its URL."""

import os
import signal
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.test_planning import make_project, plan_text, put, run
from waterrise import __main__ as cli
from waterrise import check, client, folder

PAGE = "<!doctype html>\n<html><head><title> Bench &amp; numbers </title></head><body><h2>x</h2></body></html>\n"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


@pytest.fixture
def proj(tmp_path):
    root = make_project(tmp_path / "proj")
    assert run(root, "init") == 0
    put(root, "draft/a.toml", plan_text())
    (root / "bench").mkdir()
    (root / "bench" / "out.html").write_text(PAGE, encoding="utf-8")
    return root


@pytest.fixture
def no_service(monkeypatch):
    """open without starting a service: a fake one at port 1234, registering as the real one would."""
    calls = []

    class Running:
        port = 1234
        version = "test"

    monkeypatch.setattr(client, "ensure", lambda port=None: (Running(), "running"))

    def register(running, repo, planning, name, home=None):
        calls.append((Path(repo), Path(planning), name))
        return {"slug": name}
    monkeypatch.setattr(client, "register", register)
    return calls


def sidecars(root: Path) -> list[dict]:
    return [tomllib.loads(p.read_text(encoding="utf-8")) for p in sorted((root / "planning" / "reports").glob("*.toml"))]


def opened(capsys) -> str:
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("http://")][-1]


def test_open_makes_the_sidecar_and_twice_is_the_same_url(proj, no_service, capsys):
    assert run(proj, "open", str(proj / "bench" / "out.html"), "--about", "p-4k7x2m") == 0
    first = opened(capsys)
    [data] = sidecars(proj)
    assert data["source"] == "bench/out.html" and "file" not in data
    assert data["title"] == "Bench & numbers" and data["about"] == "p-4k7x2m"
    assert first == f"http://127.0.0.1:1234/r/demo/i/{data['id']}"
    assert not (proj / "planning" / "reports" / "out.html").exists(), "no starter page beside it"
    assert no_service == [(proj.resolve(), (proj / "planning").resolve(), "demo")]
    # Again, from elsewhere and by a relative path: the same report.
    os.chdir(proj / "bench")
    assert run(proj, "open", "out.html") == 0
    assert opened(capsys) == first
    assert len(sidecars(proj)) == 1
    # It passes check.
    f = folder.read(proj / "planning", proj)
    assert [x.message for x in check.run(f, git=False).findings if x.level in ("error", "warn")] == []


def test_the_title_falls_back_to_the_name_and_names_do_not_clash(proj, no_service, capsys):
    (proj / "bench" / "plain.html").write_text("<!doctype html><p>no title</p>", encoding="utf-8")
    (proj / "planning" / "reports").mkdir(exist_ok=True)
    (proj / "planning" / "reports" / "plain.toml").write_text("# someone else's\n", encoding="utf-8")
    assert run(proj, "open", str(proj / "bench" / "plain.html")) == 0
    made = tomllib.loads((proj / "planning" / "reports" / "plain-2.toml").read_text(encoding="utf-8"))
    assert made["title"] == "plain" and made["source"] == "bench/plain.html"
    assert run(proj, "open", str(proj / "bench" / "out.html"), "--title", 'My "page"') == 0
    assert tomllib.loads((proj / "planning" / "reports" / "out.toml").read_text(encoding="utf-8"))["title"] == 'My "page"'


def test_refused_files(proj, no_service, tmp_path, capsys):
    assert run(proj, "open", str(proj / "bench" / "gone.html")) == 1
    (proj / "bench" / "notes.txt").write_text("x", encoding="utf-8")
    assert run(proj, "open", str(proj / "bench" / "notes.txt")) == 1
    assert run(proj, "open", str(proj / "bench" / "out.html"), "--about", "p-zzzzzz") == 1
    assert not (proj / "planning" / "reports").exists() or sidecars(proj) == []
    assert no_service == []


def test_a_file_in_no_project_is_refused(no_service, tmp_path, capsys, monkeypatch):
    # outside = refuse (p-ztka5f): no project to put it in, so exit 1 and say how.
    lone = tmp_path / "lone"
    lone.mkdir()
    (lone / "x.html").write_text(PAGE, encoding="utf-8")
    monkeypatch.delenv("WATERRISE_PROJECT", raising=False)
    monkeypatch.chdir(lone)
    assert cli.main(["--no-color", "open", "x.html"], cwd=lone) == 1
    err = capsys.readouterr().err
    assert "is in no project" in err and "--project" in err
    assert no_service == [] and not (lone / "planning").exists()


def test_a_file_outside_the_project_it_runs_in_is_refused(proj, no_service, tmp_path, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.html").write_text(PAGE, encoding="utf-8")
    assert run(proj, "open", str(elsewhere / "x.html")) == 1
    assert "outside demo's checkout" in capsys.readouterr().err
    assert run(proj, "open", str(elsewhere / "x.html"), "--project", str(proj)) == 1


def test_project_names_the_project(proj, no_service, tmp_path, capsys, monkeypatch):
    lone = tmp_path / "lone"
    lone.mkdir()
    monkeypatch.delenv("WATERRISE_PROJECT", raising=False)
    monkeypatch.chdir(lone)
    # By path, from a directory that is no project.
    assert cli.main(["--no-color", "open", str(proj / "bench" / "out.html"), "--project", str(proj)], cwd=lone) == 0
    url = opened(capsys)
    assert [d["source"] for d in sidecars(proj)] == ["bench/out.html"]
    # By slug, once registered.
    monkeypatch.setattr(client, "registry", lambda: [{"slug": "demo", "path": str(proj), "name": "demo",
                                                     "planning": str(proj / "planning")}])
    assert cli.main(["--no-color", "open", str(proj / "bench" / "out.html"), "--project", "demo"], cwd=lone) == 0
    assert opened(capsys) == url
    assert cli.main(["--no-color", "open", str(proj / "bench" / "out.html"), "--project", "nope"], cwd=lone) == 1


def test_the_files_own_git_project_is_found(tmp_path, no_service, capsys, monkeypatch):
    root = make_project(tmp_path / "repo")
    git(root, "init", "-q")
    assert run(root, "init") == 0
    (root / "out.html").write_text(PAGE, encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.delenv("WATERRISE_PROJECT", raising=False)
    monkeypatch.chdir(other)
    assert cli.main(["--no-color", "open", str(root / "out.html")], cwd=other) == 0
    assert [d["source"] for d in sidecars(root)] == ["out.html"]


def test_a_file_in_a_linked_worktree_is_refused(tmp_path, no_service, capsys):
    root = make_project(tmp_path / "repo")
    git(root, "init", "-q", "-b", "main")
    assert run(root, "init") == 0
    (root / "out.html").write_text(PAGE, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")
    git(root, "worktree", "add", "-q", str(root / "worktrees" / "w"), "-b", "w")
    wt = root / "worktrees" / "w"
    assert run(root, "open", str(wt / "out.html")) == 1
    err = capsys.readouterr().err
    assert "is in the worktree" in err and f"open {root / 'out.html'}" in err
    (wt / "new.html").write_text(PAGE, encoding="utf-8")
    assert run(root, "open", str(wt / "new.html")) == 1
    assert "merge it into the main checkout" in capsys.readouterr().err
    assert not (root / "planning" / "reports").exists() or sidecars(root) == []


@pytest.mark.skipif(os.name == "nt", reason="a detached service per test is slow on Windows")
def test_open_with_the_real_service(proj, capsys, monkeypatch):
    monkeypatch.setenv(client.PORT_ENV, "0")
    try:
        assert run(proj, "open", str(proj / "bench" / "out.html")) == 0
        first = opened(capsys)
        assert run(proj, "open", str(proj / "bench" / "out.html")) == 0
        assert opened(capsys) == first
        from tests.test_planning_service import req
        port = int(first.split(":")[2].split("/")[0])
        rid = first.rsplit("/", 1)[1]
        status, view, _ = req(port, "GET", f"/api/r/demo/item/{rid}")
        assert status == 200 and view["linked"] is True and view["source"] == "bench/out.html"
    finally:
        info = client.service_info()
        if info:
            try:
                os.kill(info["pid"], signal.SIGTERM)
            except OSError:
                pass
