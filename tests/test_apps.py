"""Apps (p-waaxaw): the kind, `app add`, and what check says about them."""

import tomllib
from pathlib import Path

import pytest

from tests.test_planning import plan_text, put, run
from waterrise import check, folder, guide, types


@pytest.fixture
def proj(tmp_path):
    from tests.test_planning import make_project

    root = make_project(tmp_path)
    assert run(root, "init") == 0
    put(root, "draft/a.toml", plan_text())
    return root


def new_app(root: Path, name: str = "demo", *extra: str) -> tuple[Path, str]:
    assert run(root, "app", "add", name, "--url", "http://localhost:5173", *extra) == 0
    toml = root / "planning" / "apps" / f"{name}.toml"
    return toml, tomllib.loads(toml.read_text(encoding="utf-8"))["id"]


def findings(root: Path) -> list[tuple[str, str, str]]:
    rep = check.run(folder.read(root / "planning", root), git=False)
    return [(f.file, f.level, f.message) for f in rep.findings if f.level != "info"]


def test_app_add_makes_an_item_that_passes_strict(proj):
    toml, aid = new_app(proj)
    assert aid.startswith("a-") and types.ID_RE.match(aid)
    data = tomllib.loads(toml.read_text(encoding="utf-8"))
    assert data["kind"] == "app" and data["urls"] == ["http://localhost:5173"] and data["source_root"] == "."
    assert findings(proj) == []
    assert run(proj, "check", "--strict", "--no-git") == 0


def test_new_app_from_the_template_passes(proj):
    assert run(proj, "new", "app", "other") == 0
    assert findings(proj) == []


def test_app_add_takes_several_urls_and_a_root(proj):
    (proj / "app" / "ui").mkdir(parents=True)
    assert run(proj, "app", "add", "ui", "--url", "http://localhost:1420", "--url", "http://127.0.0.1:1420",
               "--root", "app/ui") == 0
    data = tomllib.loads((proj / "planning" / "apps" / "ui.toml").read_text(encoding="utf-8"))
    assert data["urls"] == ["http://localhost:1420", "http://127.0.0.1:1420"] and data["source_root"] == "app/ui"
    assert findings(proj) == []


def test_app_add_refuses_a_bad_url_and_a_root_outside(proj):
    assert run(proj, "app", "add", "x", "--url", "localhost:5173") != 0
    assert run(proj, "app", "add", "x", "--url", "http://localhost:5173", "--root", "../elsewhere") != 0
    assert not (proj / "planning" / "apps" / "x.toml").exists()


@pytest.mark.parametrize("urls, level, says", [
    ('["ftp://localhost"]', "error", "not an http(s) address"),
    ('["http://localhost:port"]', "error", "port that is not a number"),
    ('[]', "error", "urls is empty"),
    ('["http://example.org:1420"]', "warn", "not on this machine"),
])
def test_check_validates_urls(proj, urls, level, says):
    toml, _ = new_app(proj)
    toml.write_text(toml.read_text(encoding="utf-8").replace('urls = ["http://localhost:5173"]', f"urls = {urls}"),
                    encoding="utf-8")
    assert any(lvl == level and says in m for _, lvl, m in findings(proj)), findings(proj)


@pytest.mark.parametrize("root, level, says", [
    ("../out", "error", "goes up out of the main checkout"),
    ("/abs", "error", "is absolute"),
    ("nowhere", "warn", "is not a folder"),
])
def test_check_validates_source_root(proj, root, level, says):
    toml, _ = new_app(proj)
    toml.write_text(toml.read_text(encoding="utf-8").replace('source_root = "."', f'source_root = "{root}"'),
                    encoding="utf-8")
    assert any(lvl == level and says in m for _, lvl, m in findings(proj)), findings(proj)


def test_an_app_lives_in_apps_only(proj):
    toml, _ = new_app(proj)
    toml.rename(proj / "planning" / "draft" / "demo.toml")
    assert any("an app belongs in apps" in m for _, _, m in findings(proj))


def test_a_stray_file_in_apps_is_reported(proj):
    new_app(proj)
    (proj / "planning" / "apps" / "notes.txt").write_text("x", encoding="utf-8")
    assert ("apps/notes.txt", "warn", "does not belong in a planning folder") in findings(proj)


def test_the_guide_and_schema_know_the_app_kind():
    text = guide.PATH.read_text(encoding="utf-8")
    assert '#### `kind = "app"`' in text and "| `urls` |" in text and "| `source_root` |" in text
    kinds = [b["properties"]["kind"]["const"] for b in types.json_schema()["oneOf"]]
    assert "app" in kinds


# --------------------------------------------------------------------------- #
# s1-4: a plan's title is at most 30 characters (amos, p-waaxaw c1)
# --------------------------------------------------------------------------- #

def _titled(root: Path, title: str) -> None:
    p = root / "planning" / "draft" / "a.toml"
    text = p.read_text(encoding="utf-8")
    old = next(line for line in text.splitlines() if line.startswith("title = "))
    p.write_text(text.replace(old, f'title = "{title}"', 1), encoding="utf-8")


def test_a_plan_title_of_31_characters_is_a_warning_and_fails_strict(proj):
    _titled(proj, "x" * 31)
    assert ("draft/a.toml", "warn", "the title is 31 characters; a plan's title is at most 30") in findings(proj)
    assert run(proj, "check", "--no-git") == 0
    assert run(proj, "check", "--strict", "--no-git") != 0


def test_a_plan_title_of_30_characters_passes(proj):
    _titled(proj, "x" * 30)
    assert not [f for f in findings(proj) if "title" in f[2]]
    assert run(proj, "check", "--strict", "--no-git") == 0


def test_the_guide_states_the_title_limit():
    text = guide.PATH.read_text(encoding="utf-8")
    assert "A plan's title is at most 30 characters" in text
    assert "at most 30 characters (longer is a warning)" in text


# --------------------------------------------------------------------------- #
# s1-2: the app anchor, claim, won't fix, and the listings
# --------------------------------------------------------------------------- #

from waterrise import answers, attachments  # noqa: E402

APP_ANCHOR = {
    "selector": "main > div.files > p:nth-of-type(2)", "text": "Mounted on this device", "tag": "p",
    "src": "app/ui/src/views/files/BucketHereView.tsx:41:7",
    "call": "app/src/components/app/FilesPage.tsx:212:9",
    "chain": ["app/src/components/app/FilesPage.tsx:212:9", "app/src/App.tsx:30:5"],
    "components": ["BucketHereView", "FilesPage"],
    "rect": {"x": 10, "y": 20.25, "width": 300, "height": 18},
    "styles": {"color": "rgb(0, 0, 0)", "font-size": "14px"},
    "page": {"url": "http://localhost:1420/files", "viewport": {"width": 1280, "height": 800}, "theme": "dark",
             "app": {"bucket": "photos"}},
}


def _app_comment(root: Path, aid: str, text: str = "Too faint", anchor: dict | None = None) -> str:
    a, problem = answers.anchor(anchor or APP_ANCHOR, "app")
    assert not problem
    made = {}

    def change(d):
        cid = answers.next_comment_id(d)
        made["id"] = cid
        d["comments"].append({"id": cid, "on": "", "text": text, "at": answers.now(), "anchor": a})
    answers.update(root / "planning" / "answers" / f"{aid}.json", aid, change)
    return made["id"]


def _comments(root: Path, aid: str) -> list[dict]:
    return answers.read(root / "planning" / "answers" / f"{aid}.json", aid)["comments"]


def test_an_app_anchor_round_trips_through_answers(proj):
    _, aid = new_app(proj)
    cid = _app_comment(proj, aid)
    got = _comments(proj, aid)[0]
    assert got["id"] == cid and got["anchor"] == {**APP_ANCHOR, "rect": {"x": 10.0, "y": 20.2, "width": 300.0,
                                                                          "height": 18.0}}
    assert answers.comment_target(got) == 'app/ui/src/views/files/BucketHereView.tsx:41:7 <p> "Mounted on this device"'


def test_an_app_anchor_keeps_only_what_has_its_form():
    a, problem = answers.anchor({**APP_ANCHOR, "src": "not a source line", "components": ["ok", "<bad>"],
                                 "picture": "../../etc/passwd", "page": {"app": {"x": "y" * 5000}}}, "app")
    assert not problem and "src" not in a and a["components"] == ["ok"] and "picture" not in a
    assert set(a["page"]["app"]) == {"_cut"}
    assert answers.anchor({"text": "x", "tag": "p"}, "app")[1] == "anchor.selector is empty"
    # A report's anchor stays as it was: selector, text and tag only.
    assert set(answers.anchor(APP_ANCHOR, "report")[0]) == {"selector", "text", "tag"}
    assert answers.anchor(APP_ANCHOR, "plan")[0] is None


def test_a_second_claim_fails_naming_the_first(proj, capsys):
    _, aid = new_app(proj)
    cid = _app_comment(proj, aid)
    assert run(proj, "claim", aid, cid, "--agent", "ui-one") == 0
    assert run(proj, "claim", aid, cid, "--agent", "ui-one") == 0          # the same agent again
    capsys.readouterr()
    assert run(proj, "claim", aid, cid, "--agent", "ui-two") != 0
    assert "claimed by ui-one" in capsys.readouterr().err
    assert _comments(proj, aid)[0]["claimed"]["by"] == "ui-one"
    assert run(proj, "claim", aid, cid, "--agent", "ui-two", "--take") == 0
    assert _comments(proj, aid)[0]["claimed"]["by"] == "ui-two"


def test_reply_and_resolve_release_a_claim(proj):
    _, aid = new_app(proj)
    cid = _app_comment(proj, aid)
    assert run(proj, "claim", aid, cid, "--agent", "ui-one") == 0
    assert run(proj, "reply", aid, cid, "Which", "shade?") == 0
    assert "claimed" not in _comments(proj, aid)[0]
    assert run(proj, "claim", aid, cid, "--agent", "ui-two") == 0
    assert run(proj, "resolve", aid, cid, "--note", "darker now") == 0
    assert "claimed" not in _comments(proj, aid)[0]


def test_release_by_another_agent_is_refused(proj):
    _, aid = new_app(proj)
    cid = _app_comment(proj, aid)
    assert run(proj, "claim", aid, cid, "--agent", "ui-one") == 0
    assert run(proj, "claim", aid, cid, "--agent", "ui-two", "--release") != 0
    assert run(proj, "claim", aid, cid, "--agent", "ui-one", "--release") == 0
    assert "claimed" not in _comments(proj, aid)[0]


def test_claim_works_on_a_plans_comments_too(proj):
    pid = tomllib.loads((proj / "planning" / "draft" / "a.toml").read_text(encoding="utf-8"))["id"]
    answers.update(proj / "planning" / "answers" / f"{pid}.json", pid,
                   lambda d: d["comments"].append({"id": "c1", "on": "", "text": "hm", "at": answers.now()}))
    assert run(proj, "claim", pid, "c1", "--agent", "a") == 0
    assert run(proj, "claim", pid, "c1", "--agent", "b") != 0


def test_resolve_wontfix_marks_the_reply(proj, capsys):
    _, aid = new_app(proj)
    cid = _app_comment(proj, aid)
    assert run(proj, "resolve", aid, cid, "--wontfix", "--note", "the faint text is the design") == 0
    last = _comments(proj, aid)[0]["replies"][-1]
    assert last["done"] is True and last["proposed"] == "wontfix"
    capsys.readouterr()
    assert run(proj, "show", aid) == 0
    assert "agent (won't fix): the faint text is the design" in capsys.readouterr().out


def test_status_shows_the_source_line_app_context_and_picture(proj, capsys, fake_home, tmp_path):
    fake_home(tmp_path / "home")
    _, aid = new_app(proj)
    stored = attachments.store(aid, "pick.png", b"\x89PNG fake")
    cid = _app_comment(proj, aid, anchor={**APP_ANCHOR, "picture": stored})
    assert run(proj, "claim", aid, cid, "--agent", "ui-one") == 0
    capsys.readouterr()
    assert run(proj, "status", aid) == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if "app-comment" in x)
    assert f"app-comment {aid} {cid}" in line
    assert 'app/ui/src/views/files/BucketHereView.tsx:41:7 <p> "Mounted on this device": Too faint' in line
    assert '[app: {"bucket": "photos"}]' in line and "[page: http://localhost:1420/files]" in line
    assert "[claimed by ui-one]" in line
    assert f"[picture: {attachments.path(aid, stored)}]" in line
    capsys.readouterr()
    assert run(proj, "list", "comments", "--json") == 0
    import json as _json
    rows = _json.loads(capsys.readouterr().out)
    row = next(r for r in rows if r.get("local") == cid)
    assert row["picture"] == str(attachments.path(aid, stored)) and row["claimed"]["by"] == "ui-one"
    assert row["target"].startswith("app/ui/src/views/files/BucketHereView.tsx:41:7")


# --------------------------------------------------------------------------- #
# s1-3: importing yeet's tmp/ui-comments/
# --------------------------------------------------------------------------- #

import json  # noqa: E402

from waterrise import apps  # noqa: E402


def _yeet(dir_: Path, cid: str, status: str, thread: list, **extra) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{cid}.json").write_text(json.dumps({
        "id": cid, "created": f"2026-12-0{len(list(dir_.glob('*.json'))) + 1}T09:00:00.000Z",
        "updated": "2026-12-10T10:00:00.000Z", "status": status, "text": f"comment {cid}",
        "target": {"src": "app/ui/src/views/X.tsx:85:5", "call": None,
                   "chain": ["<section> app/ui/src/views/X.tsx:85:5", "<div> app/ui/src/Shell.tsx:24:5"],
                   "components": ["X", "Shell"], "selector": "#root > section", "tag": "section",
                   "text": "Available on this device", "html": "<section>…</section>",
                   "rect": {"x": 1, "y": 2, "width": 3, "height": 4}, "styles": {"display": "block"}},
        "page": {"url": "http://localhost:1420/", "title": "Yeet", "heading": "files",
                 "viewport": {"width": 2880, "height": 1544, "dpr": 2}, "theme": "light", "userAgent": "x"},
        "thread": thread, **extra}), encoding="utf-8")


@pytest.fixture
def yeet_dir(tmp_path):
    d = tmp_path / "ui-comments"
    _yeet(d, "c-aaa-done", "done", [{"at": "2026-12-01T10:00:00Z", "by": "claude", "text": "Changed it."}])
    _yeet(d, "c-bbb-review", "review", [{"at": "2026-12-02T10:00:00Z", "by": "claude", "text": "Left it."}],
          proposed="wontfix")
    _yeet(d, "c-ccc-working", "working", [])
    _yeet(d, "c-ddd-open", "open", [{"at": "2026-12-03T10:00:00Z", "by": "claude", "text": "Which one?"},
                                    {"at": "2026-12-03T11:00:00Z", "by": "amos", "text": "The left one."}])
    _yeet(d, "c-eee-wontfix", "wontfix", [{"at": "2026-12-04T10:00:00Z", "by": "claude", "text": "By design."}])
    (d / "c-fff-broken.json").write_text("{not json", encoding="utf-8")
    return d


def test_import_maps_yeets_statuses(proj, yeet_dir):
    _, aid = new_app(proj)
    assert run(proj, "app", "import", aid, str(yeet_dir)) == 0
    by = {c["legacy"]: c for c in _comments(proj, aid)}
    assert set(by) == {"c-aaa-done", "c-bbb-review", "c-ccc-working", "c-ddd-open", "c-eee-wontfix"}
    done = by["c-aaa-done"]
    assert done["resolved"] == {"at": "2026-12-10T10:00:00.000Z", "by": "migrated"}
    assert done["replies"] == [{"by": "agent", "text": "Changed it.", "at": "2026-12-01T10:00:00Z", "done": True}]
    review = by["c-bbb-review"]
    assert "resolved" not in review and review["replies"][-1]["done"] and review["replies"][-1]["proposed"] == "wontfix"
    assert answers.waits_on(review) == "user"
    assert by["c-ccc-working"]["claimed"]["by"] == "migrated" and answers.waits_on(by["c-ccc-working"]) == "agent"
    open_ = by["c-ddd-open"]
    assert [r["by"] for r in open_["replies"]] == ["agent", "user"] and answers.waits_on(open_) == "agent"
    assert by["c-eee-wontfix"]["resolved"]["by"] == "migrated" and by["c-eee-wontfix"]["replies"][-1]["proposed"] == "wontfix"
    a = done["anchor"]
    assert a["src"] == "app/ui/src/views/X.tsx:85:5" and a["chain"] == ["app/ui/src/views/X.tsx:85:5", "app/ui/src/Shell.tsx:24:5"]
    assert a["page"] == {"url": "http://localhost:1420/", "title": "Yeet", "viewport": {"width": 2880.0, "height": 1544.0},
                         "theme": "light", "app": {"heading": "files"}}
    assert "call" not in a and "html" not in a
    # In the order they were made, with fresh ids.
    assert [c["id"] for c in _comments(proj, aid)] == ["c1", "c2", "c3", "c4", "c5"]
    assert findings(proj) == []


def test_import_twice_adds_only_the_new_ones(proj, yeet_dir, capsys):
    _, aid = new_app(proj)
    assert run(proj, "app", "import", aid, str(yeet_dir)) == 0
    _yeet(yeet_dir, "c-ggg-new", "open", [])
    capsys.readouterr()
    assert run(proj, "app", "import", aid, str(yeet_dir)) == 0
    assert "1 imported, 5 already there" in capsys.readouterr().out
    assert len(_comments(proj, aid)) == 6


def test_a_thread_is_found_by_its_legacy_id(proj, yeet_dir, capsys):
    _, aid = new_app(proj)
    assert run(proj, "app", "import", aid, str(yeet_dir)) == 0
    capsys.readouterr()
    assert run(proj, "show", aid, "c-ddd-open") == 0
    out = capsys.readouterr().out
    assert "comment c4 (was c-ddd-open)" in out and "The left one." in out and "app/ui/src/views/X.tsx:85:5" in out
    assert run(proj, "reply", aid, "c-ddd-open", "Done", "on", "the", "left.") == 0
    assert _comments(proj, aid)[3]["replies"][-1]["text"] == "Done on the left."
    assert run(proj, "claim", aid, "c-aaa-done") != 0          # resolved: nothing to claim


def test_import_refuses_a_plan_and_an_empty_folder(proj, yeet_dir, tmp_path):
    pid = tomllib.loads((proj / "planning" / "draft" / "a.toml").read_text(encoding="utf-8"))["id"]
    assert run(proj, "app", "import", pid, str(yeet_dir)) != 0
    _, aid = new_app(proj)
    (tmp_path / "empty").mkdir()
    assert run(proj, "app", "import", aid, str(tmp_path / "empty")) != 0


# --------------------------------------------------------------------------- #
# s6-1: run, build, ready and the restart timings
# --------------------------------------------------------------------------- #

def test_app_add_takes_run_and_ready_and_check_accepts_them(proj, capsys):
    root = proj
    assert run(root, "app", "add", "web", "--url", "http://localhost:5173", "--run", 'npm run dev -- --port "5173"',
               "--ready", "http://localhost:5173/health") == 0
    data = tomllib.loads((root / "planning" / "apps" / "web.toml").read_text(encoding="utf-8"))
    assert data["run"] == 'npm run dev -- --port "5173"' and data["ready"] == "http://localhost:5173/health"
    assert run(root, "check", "--strict") == 0
    assert run(root, "app", "add", "bad", "--url", "http://localhost:1", "--ready", "localhost:1") != 0
    assert "--ready" in capsys.readouterr().err


def test_check_refuses_bad_run_settings(proj, capsys):
    root = proj
    assert run(root, "app", "add", "web", "--url", "http://localhost:5173") == 0
    toml = root / "planning" / "apps" / "web.toml"
    base = toml.read_text(encoding="utf-8")
    cases = [('ready = "tcp://x"\n', "is not an http(s) address"),
             ('run = ""\n', "run is empty"),
             ('run = "npm run dev"\nbuild = ["npm run build", ""]\n', "build has an empty command"),
             ('build = "make"\n', "build is set but run is not"),
             ('restart_countdown = 1\n', "restart_countdown = 1: give between 3 and 120 seconds"),
             ('max_agents = 40\n', "max_agents = 40: give between 1 and 16"),
             ('check = ""\n', "check is empty"),
             ('restart_snooze = 99999\n', "restart_snooze = 99999"),
             ('restart_countdown = "10"\n', "must be an integer")]
    for line, says in cases:
        toml.write_text(base.replace("instructions = ", line + "instructions = ", 1), encoding="utf-8")
        capsys.readouterr()
        assert run(root, "check", "--strict") == 1, line
        assert says in capsys.readouterr().out, line
    toml.write_text(base.replace("instructions = ", 'run = "npm run dev"\nbuild = ["npm run build:a", "npm run '
                                 'build:b"]\nrestart_countdown = 5\nrestart_snooze = 60\nrestart_hints = """\nvite '
                                 'reloads src/ itself.\n"""\ninstructions = ', 1), encoding="utf-8")
    assert run(root, "check", "--strict") == 0


def test_the_guide_lists_the_run_settings():
    text = guide.PATH.read_text(encoding="utf-8")
    for key in ("run", "build", "ready", "restart_hints", "restart_countdown", "restart_snooze", "max_agents", "check"):
        assert f"| `{key}` |" in text, key


# --------------------------------------------------------------------------- #
# s7-1: leases on files
# --------------------------------------------------------------------------- #

def _leases(root: Path, aid: str) -> dict:
    return answers.read(root / "planning" / "answers" / f"{aid}.json", aid).get("leases", {})


def test_a_second_lease_on_a_file_is_refused_naming_the_first(proj, capsys, monkeypatch):
    _, aid = new_app(proj)
    c1, c2 = _app_comment(proj, aid), _app_comment(proj, aid, "and this")
    monkeypatch.chdir(proj / "planning")                  # paths count from here, stored from the top
    assert run(proj, "lease", aid, c1, "../src/views/Files.tsx", "../src/App.tsx", "--agent", "ui-one") == 0
    assert set(_leases(proj, aid)) == {"src/views/Files.tsx", "src/App.tsx"}
    capsys.readouterr()
    assert run(proj, "lease", aid, c2, str(proj / "src" / "App.tsx"), str(proj / "src" / "Other.tsx"),
               "--agent", "ui-two") == 1
    err = capsys.readouterr().err
    assert "src/App.tsx is leased by c1 (ui-one)" in err
    assert "src/Other.tsx" not in _leases(proj, aid)        # all or none
    # Its own thread may lease again; status names the leases.
    assert run(proj, "lease", aid, c1, "../src/App.tsx", "--agent", "ui-one") == 0
    capsys.readouterr()
    run(proj, "status", aid)
    assert "[leases: src/App.tsx, src/views/Files.tsx]" in capsys.readouterr().out
    assert run(proj, "check", "--strict") == 0
    assert run(proj, "lease", aid, c1, "/etc/passwd") == 1


@pytest.mark.parametrize("how", ["resolve", "reply", "release"])
def test_resolve_reply_and_release_free_the_files(proj, how):
    _, aid = new_app(proj)
    c1, c2 = _app_comment(proj, aid), _app_comment(proj, aid, "and this")
    assert run(proj, "lease", aid, c1, str(proj / "src" / "App.tsx")) == 0
    args = {"resolve": ["resolve", aid, c1, "--note", "done"], "reply": ["reply", aid, c1, "on it"],
            "release": ["lease", aid, c1, "--release"]}[how]
    assert run(proj, *args) == 0
    assert _leases(proj, aid) == {}
    assert run(proj, "lease", aid, c2, str(proj / "src" / "App.tsx")) == 0


def test_a_stale_lease_or_one_of_a_resolved_thread_is_taken_over(proj, capsys):
    _, aid = new_app(proj)
    c1, c2, c3 = (_app_comment(proj, aid, t) for t in ("one", "two", "three"))
    path = proj / "planning" / "answers" / f"{aid}.json"
    assert run(proj, "lease", aid, c1, str(proj / "src" / "A.tsx"), "--agent", "gone") == 0
    answers.update(path, aid, lambda d: d["leases"]["src/A.tsx"].update(at="2020-01-01T00:00:00Z"))
    capsys.readouterr()
    assert run(proj, "lease", aid, c2, str(proj / "src" / "A.tsx"), "--agent", "new") == 0
    assert "taken over from c1 (gone)" in capsys.readouterr().out
    assert _leases(proj, aid)["src/A.tsx"]["thread"] == c2
    # The user resolved c2 in the page: its lease holds nothing.
    answers.update(path, aid, lambda d: next(c for c in d["comments"] if c["id"] == c2).update(
        resolved={"at": answers.now(), "by": "user"}))
    assert run(proj, "lease", aid, c3, str(proj / "src" / "A.tsx")) == 0
