"""Try the restart dialog by hand (p-waaxaw s6-6), with this checkout's code.

    python3 tests/try_restart.py

The installed service and the MCP server Claude Code loads are the installed
waterrise's until this version is released, so this runs everything from
the checkout instead, on ports of its own and a scratch state folder: a
service, a scratch project with an app item whose `run` is the demo app, and
the same calls `app_run` and `app_restart` make. Open the address it prints;
it then asks for four restarts, one per check, and prints how each went.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CHECKOUT))


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def say(text: str) -> None:
    print(text, flush=True)


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="waterrise-try-restart-"))
    state = scratch / "state"
    os.environ["WATERRISE_STATE_DIR"] = str(state)
    os.environ["XDG_STATE_HOME"] = str(scratch / "xdg")      # and no older registry to import
    os.environ.pop("WATERRISE_PORT", None)
    from waterrise import appserve, client, service, supervise
    from waterrise import mcp as tools
    from waterrise.__main__ import main as cli

    srv = service.make_server(0, state)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (state / "service.json").write_text(json.dumps({"port": port}), encoding="utf-8")

    proj = scratch / "demo"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True, stdin=subprocess.DEVNULL)
    app_port = _port()
    cli(["init"], cwd=proj)
    run = f'PYTHONPATH="{CHECKOUT}" "{sys.executable}" -m tests.appdemo {app_port} {port} demo ' + "{id}"
    cli(["app", "add", "demo", "--url", f"http://127.0.0.1:{app_port}", "--run", "placeholder"], cwd=proj)
    toml = proj / "planning" / "apps" / "demo.toml"
    aid = next(line.split('"')[1] for line in toml.read_text(encoding="utf-8").splitlines() if line.startswith("id"))
    toml.write_text(toml.read_text(encoding="utf-8").replace('run = "placeholder"', f"run = {json.dumps(run.format(id=aid))}"),
                    encoding="utf-8")
    status, _ = client.call(port, "POST", "/api/repos", {"path": str(proj), "planning": str(proj / "planning"),
                                                         "name": "demo"}, auth=True)
    assert status == 200, status
    cli(["app", "token", aid], cwd=proj)

    say(tools.tool_app_run(aid, proj))
    say(f"\nOpen http://127.0.0.1:{app_port}/ in your browser now (the planning page of this scratch "
        f"project is http://127.0.0.1:{port}/r/demo/).")
    for _ in range(600):
        if appserve.CAPTURES.open(aid):
            break
        time.sleep(0.5)
    else:
        say("No window opened in 5 minutes; stopping.")
        supervise.stop_all(2)
        return 1
    say("The window is open.\n")

    checks = [
        ("1. Let the countdown run out: it restarts on its own at 0.", 3),
        ("2. Press Not now. The pill shows Restart now; the dialog comes back after 2 minutes. "
         "Then let it run out.", 3),
        ("3. Press Not now, then Restart now in the pill: it restarts at once.", 3),
        ("4. Pick an element and type a comment, but do not save it. The dialog comes in 20 s; let it "
         "restart, and see that your text is back.", 20),
    ]
    for text, pause in checks:
        say(text)
        time.sleep(pause)
        out = tools.tool_app_restart(aid, text.split(":")[0].split(". ", 1)[1], cwd=proj)
        say("   " + out.splitlines()[0] + "\n")
    say(tools.tool_app_stop(aid, "the try is over", proj))
    srv.shutdown()
    say(f"Done. The scratch folder is {scratch}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
