"""The Vite plugin (p-waaxaw s4-1): vendored by `app init --vite`, checked for
being behind, and in a real `vite serve` / `vite build` of tests/vite-demo.

The Vite tests need `npm ci` in tests/vite-demo and skip without its
node_modules; the browser one also needs a Chromium.
"""

import json
import os
import shutil
import socket
import subprocess
import time
import tomllib
import urllib.request
from pathlib import Path

import pytest

import waterrise
from tests.test_app_client import SCRIPT, threads
from tests.test_app_routes import repo, server, state  # noqa: F401 (fixtures)
from tests.test_copy_button import CHROME, NODE
from tests.test_planning import run
from waterrise import apps

DEMO = Path(__file__).parent / "vite-demo"
VITE = DEMO / "node_modules" / "vite" / "bin" / "vite.js"
needs_vite = pytest.mark.skipif(NODE is None or not VITE.is_file(), reason="needs node and npm ci in tests/vite-demo")


def _web(repo: Path) -> Path:
    """The demo app in the project's web/, its node_modules linked."""
    web = repo / "web"
    web.mkdir()
    for name in ("index.html", "package.json", "vite.config.mjs"):
        shutil.copy(DEMO / name, web / name)
    shutil.copytree(DEMO / "src", web / "src")
    (web / "node_modules").symlink_to(DEMO / "node_modules", target_is_directory=True)
    return web


def _app(repo: Path, url: str = "http://127.0.0.1:1") -> str:
    assert run(repo, "app", "add", "web", "--url", url, "--root", "web") == 0
    return tomllib.loads((repo / "planning" / "apps" / "web.toml").read_text(encoding="utf-8"))["id"]


# --------------------------------------------------------------------------- #
# app init --vite, and check
# --------------------------------------------------------------------------- #

def test_init_writes_the_plugin_beside_vite_config_records_it_and_makes_the_token(repo, capsys):
    web = repo / "web"
    web.mkdir()
    (web / "vite.config.ts").write_text("export default {}\n", encoding="utf-8")
    aid = _app(repo)
    assert run(repo, "app", "init", aid, "--vite") == 0
    out = capsys.readouterr().out
    plugin = web / "waterrise-vite.mjs"
    assert plugin.read_text(encoding="utf-8").startswith(f"// waterrise-vite {waterrise.__version__}\n")
    item = tomllib.loads((repo / "planning" / "apps" / "web.toml").read_text(encoding="utf-8"))
    assert item["plugin"] == "web/waterrise-vite.mjs"
    assert apps.read_token(aid)["repo"] == str(repo.resolve())
    assert "waterriseComments" in out and aid in out
    assert run(repo, "check", "--strict") == 0
    # Again: nothing to do, nothing lost.
    assert run(repo, "app", "init", aid, "--vite") == 0
    assert "current" in capsys.readouterr().out


def test_check_warns_when_the_vendored_plugin_is_behind_or_gone(repo, capsys):
    (repo / "web").mkdir()
    (repo / "web" / "vite.config.js").write_text("export default {}\n", encoding="utf-8")
    aid = _app(repo)
    assert run(repo, "app", "init", aid, "--vite") == 0
    plugin = repo / "web" / "waterrise-vite.mjs"
    plugin.write_text(plugin.read_text(encoding="utf-8").replace(waterrise.__version__, "2020.1.1", 1),
                      encoding="utf-8")
    capsys.readouterr()
    assert run(repo, "check", "--strict") == 1
    out = capsys.readouterr().out
    assert "is waterrise 2020.1.1's" in out and f"app init --vite {aid}" in out
    assert run(repo, "app", "init", aid, "--vite") == 0            # updates it where it is
    assert "updated" in capsys.readouterr().out
    assert run(repo, "check", "--strict") == 0
    plugin.unlink()
    assert run(repo, "check", "--strict") == 1
    assert "is not there" in capsys.readouterr().out


def test_init_without_a_vite_config_asks_where(repo, capsys):
    aid = _app(repo)
    assert run(repo, "app", "init", aid, "--vite") != 0
    assert "--to" in capsys.readouterr().err
    assert run(repo, "app", "init", aid, "--vite", "--to", str(repo / "tools")) == 0
    assert (repo / "tools" / "waterrise-vite.mjs").is_file()


def test_the_plugin_module_parses():
    if NODE is None:
        pytest.skip("needs node")
    r = subprocess.run([NODE, "--check", str(Path(apps.__file__).parent / "integrations" / "waterrise-vite.mjs")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


# --------------------------------------------------------------------------- #
# in Vite
# --------------------------------------------------------------------------- #

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _vite(web: Path, aid: str, *args: str, port: int | None = None, comments: bool = True, **kw):
    env = {**os.environ, "WATERRISE_DEMO_ITEM": aid, "WATERRISE_DEMO_CACHE": str(web.parent / ".vite-cache")}
    if comments:
        env["WATERRISE_COMMENTS"] = "1"
    if port:
        env["WATERRISE_PORT"] = str(port)
    return [NODE, str(VITE), *args], {"cwd": web, "env": env, **kw}


@needs_vite
def test_a_build_has_none_of_it(repo):
    web = _web(repo)
    aid = _app(repo)
    assert run(repo, "app", "init", aid, "--vite") == 0
    cmd, kw = _vite(web, aid, "build", "--outDir", str(repo / "dist"))
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120, **kw)
    assert r.returncode == 0, r.stderr
    built = "".join(p.read_text(encoding="utf-8", errors="replace") for p in (repo / "dist").rglob("*")
                    if p.is_file())
    assert "Buckets" in built
    assert "__waterrise" not in built and "data-ui-src" not in built and "data-ui-call" not in built


@pytest.fixture
def vite(server, repo):
    """`vite serve` of the demo, with comments on, for an app item."""
    web = _web(repo)
    port = _free_port()
    aid = _app(repo, f"http://127.0.0.1:{port}")
    assert run(repo, "app", "init", aid, "--vite") == 0
    cmd, kw = _vite(web, aid, "--port", str(port), "--strictPort", "--host", "127.0.0.1", port=server)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", **kw)
    url = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(150):
            try:
                with urllib.request.urlopen(url, timeout=2) as r:
                    page = r.read().decode()
                break
            except OSError:
                if proc.poll() is not None:
                    pytest.fail(proc.stdout.read())
                time.sleep(0.1)
        else:
            pytest.fail("vite did not start")
        yield {"id": aid, "url": url, "repo": repo, "page": page}
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


@needs_vite
def test_serve_injects_the_client_and_forwards_with_the_token(vite):
    assert '<script src="/__waterrise/client.js" defer' in vite["page"], vite["page"]
    with urllib.request.urlopen(vite["url"] + "__waterrise/client.js", timeout=10) as r:
        assert r.status == 200 and b"waterrise" in r.read()
    with urllib.request.urlopen(vite["url"] + "__waterrise/comments", timeout=10) as r:
        assert json.loads(r.read())["threads"] == []
    with urllib.request.urlopen(vite["url"] + "src/App.jsx", timeout=10) as r:
        code = r.read().decode()
    assert '"data-ui-src": "src/App.jsx:' in code and '"data-ui-call": "src/App.jsx:' in code


@needs_vite
@pytest.mark.skipif(CHROME is None, reason="needs a Chromium")
def test_a_comment_in_the_vite_app_carries_where_the_element_was_written(vite):
    r = subprocess.run([NODE, str(SCRIPT), CHROME, vite["url"], json.dumps([
        ["waitFor", "!!document.querySelector('#badge') && !!window.__waterriseTest"],
        ["keys", "Alt+Shift+C"],
        ["hover", "#badge"],
        ["click", "#badge"],
        ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
        ["type", "Say mounted where"],
        ["keys", "Control+Enter"],
        ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
    ])], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    [c] = threads(vite)
    a = c["anchor"]
    assert c["text"] == "Say mounted where", a
    assert a["src"] == "src/App.jsx:2:10" and a["call"] == "src/App.jsx:9:7"
    assert a["components"][:2] == ["Badge", "App"]


# --------------------------------------------------------------------------- #
# docs/07-apps.md: the front proxy, for any dev server (s4-2)
# --------------------------------------------------------------------------- #

DOC = Path(__file__).parent.parent / "docs" / "07-apps.md"


def _front_snippet() -> str:
    text = DOC.read_text(encoding="utf-8")
    start = text.index("```js\n// waterrise-front.mjs")
    return text[start + len("```js\n"):text.index("```", start + 5)]


@pytest.mark.skipif(NODE is None or CHROME is None, reason="needs node and a Chromium")
def test_the_docs_front_proxy_puts_a_plain_page_in_reach(server, repo, tmp_path):
    from tests import appdemo
    script = tmp_path / "waterrise-front.mjs"
    script.write_text(_front_snippet(), encoding="utf-8")
    front = _free_port()
    assert run(repo, "app", "add", "plain", "--url", f"http://127.0.0.1:{front}") == 0
    aid = tomllib.loads((repo / "planning" / "apps" / "plain.toml").read_text(encoding="utf-8"))["id"]
    assert run(repo, "app", "token", aid) == 0
    # The app: the demo page, its own /__waterrise/ never asked (the front answers it).
    srv, app_port = appdemo.serve(1, "nobody", aid)
    proc = subprocess.Popen([NODE, str(script), aid, f"http://127.0.0.1:{app_port}", str(front)],
                            env={**os.environ, "WATERRISE_PORT": str(server)},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    try:
        url = f"http://127.0.0.1:{front}/"
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=2).read()
                break
            except OSError:
                assert proc.poll() is None, proc.stdout.read()
                time.sleep(0.1)
        r = subprocess.run([NODE, str(SCRIPT), CHROME, url, json.dumps([
            ["keys", "Alt+Shift+C"], ["hover", "#mounted"], ["click", "#mounted"],
            ["waitFor", "!!window.__waterriseTest.root.querySelector('.card textarea')"],
            ["type", "Through the front"], ["keys", "Control+Enter"],
            ["waitFor", "!window.__waterriseTest.root.querySelector('.card')"],
        ])], capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0, r.stderr
        [c] = threads({"repo": repo, "id": aid})
        assert c["text"] == "Through the front" and c["anchor"]["src"] == "src/views/BucketHereView.tsx:92:11"
    finally:
        proc.terminate()
        proc.wait(10)
        srv.shutdown()
        srv.server_close()
