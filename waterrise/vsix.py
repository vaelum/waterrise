"""The VS Code extension, from the checkout's `vscode/` folder into VS Code.

`waterrise install --vscode` packs that folder as a .vsix and installs it with
`code --install-extension`. A later `install` (and so an update from the
extension itself) refreshes it whenever VS Code has it, so the extension and
the service stay one version. `--no-vscode` leaves VS Code alone.

A .vsix is a zip: `extension.vsixmanifest`, `[Content_Types].xml`, and the
extension's files under `extension/`. Made here with the stdlib, like the rest
of waterrise: no node, no vsce. Its package.json carries "0.0.0"; the pack
writes the version in, as VS Code's x.y.z (2026.11.4.dev0 is 2026.11.4) and
whole as `waterriseVersion`.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import dirs, ui
from .context import Project
from .proc import hidden

PUBLISHER = "vaelum"
NAME = "waterrise"
EXTENSION_ID = f"{PUBLISHER}.{NAME}"
FOLDER = "vscode"
# What goes into the package: the extension's own files, never its tests.
INCLUDE = ("package.json", "extension.js", "README.md", "LICENSE.txt", "lib/*.js", "media/*")
CONTENT_TYPES = {".json": "application/json", ".js": "application/javascript", ".md": "text/markdown",
                 ".txt": "text/plain", ".svg": "image/svg+xml", ".png": "image/png",
                 ".vsixmanifest": "text/xml"}


def folder(checkout: Path) -> Path:
    return checkout / FOLDER


def semver(version: str) -> str:
    """VS Code's x.y.z for a waterrise version: 2026.11.4.dev0 → 2026.11.4."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
    return ".".join(m.groups()) if m else "0.0.0"


def files(src: Path) -> list[Path]:
    seen: dict[str, Path] = {}
    for pattern in INCLUDE:
        for p in sorted(src.glob(pattern)):
            if p.is_file():
                seen[p.relative_to(src).as_posix()] = p
    return [seen[k] for k in sorted(seen)]


def build_id(src: Path) -> str:
    """A hash of what is packed: the extension tells a refreshed copy of itself by it."""
    h = hashlib.sha256()
    for p in files(src):
        h.update(p.relative_to(src).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def _manifest(pkg: dict) -> str:
    engine = (pkg.get("engines") or {}).get("vscode", "^1.90.0")
    kind = ",".join(pkg.get("extensionKind") or ["workspace"])
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{escape(pkg['name'])}" Version="{escape(pkg['version'])}" Publisher="{escape(pkg['publisher'])}" />
    <DisplayName>{escape(pkg.get('displayName') or pkg['name'])}</DisplayName>
    <Description xml:space="preserve">{escape(pkg.get('description', ''))}</Description>
    <Tags></Tags>
    <Categories>{escape(','.join(pkg.get('categories') or ['Other']))}</Categories>
    <GalleryFlags>Public</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{escape(engine)}" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value="" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value="" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="{escape(kind)}" />
      <Property Id="Microsoft.VisualStudio.Code.LocalizedLanguages" Value="" />
      <Property Id="Microsoft.VisualStudio.Services.GitHubFlavoredMarkdown" Value="true" />
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true" />
  </Assets>
</PackageManifest>
"""


def _content_types(names: list[str]) -> str:
    exts = sorted({Path(n).suffix for n in names if Path(n).suffix} | {".vsixmanifest"})
    rows = "".join(f'<Default Extension="{e}" ContentType="{CONTENT_TYPES.get(e, "application/octet-stream")}"/>'
                   for e in exts)
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            f'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{rows}</Types>\n')


def pack(src: Path, out: Path, version: str) -> Path:
    """`src` (the checkout's vscode/) as a .vsix at `out`, carrying `version`."""
    pkg = json.loads((src / "package.json").read_text(encoding="utf-8"))
    pkg["version"] = semver(version)
    pkg["waterriseVersion"] = version
    pkg["waterriseBuild"] = build_id(src)
    names = []
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files(src):
            rel = p.relative_to(src).as_posix()
            name = f"extension/{rel}"
            names.append(name)
            if rel == "package.json":
                z.writestr(name, json.dumps(pkg, indent=2) + "\n")
            else:
                z.write(p, name)
        z.writestr("extension.vsixmanifest", _manifest(pkg))
        z.writestr("[Content_Types].xml", _content_types(names))
    tmp.replace(out)
    return out


def code_cli() -> str | None:
    """VS Code's command line: `code`, or the Insiders/OSS builds'."""
    for name in ("code", "code-insiders", "codium", "code-oss"):
        path = shutil.which(name)
        if path:
            return path
    return None


def _code(cli: str, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    return subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout, **hidden())


def in_vscode(cli: str) -> bool:
    try:
        r = _code(cli, "--list-extensions", timeout=60.0)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return EXTENSION_ID.lower() in {line.strip().lower() for line in r.stdout.splitlines()}


def refresh(ctx: Project, checkout: Path, version: str, *, wanted: bool | None) -> None:
    """After an install: put the extension into VS Code when asked (`wanted`),
    refresh it when VS Code has it already (None), leave it alone on False."""
    src = folder(checkout)
    if wanted is False or not (src / "package.json").is_file():
        return
    cli = code_cli()
    if cli is None:
        if wanted:
            ui.warn("VS Code:", "no `code` on PATH; install the extension from VS Code: "
                                f"Extensions → … → Install from VSIX, {dirs.data() / 'waterrise.vsix'}")
            pack(src, dirs.data() / "waterrise.vsix", version)
        return
    if not wanted and not in_vscode(cli):
        return
    if ctx.would(f"install the VS Code extension {EXTENSION_ID} {version}"):
        return
    path = pack(src, dirs.data() / "waterrise.vsix", version)
    try:
        r = _code(cli, "--install-extension", str(path), "--force")
    except (OSError, subprocess.TimeoutExpired) as e:
        ui.warn("VS Code:", f"could not install {path}: {e}")
        return
    if r.returncode != 0:
        ui.warn("VS Code:", f"`code --install-extension` exited {r.returncode}: "
                            f"{(r.stderr or r.stdout).strip()[-300:]}")
        return
    ui.ok(f"VS Code extension {version}", "installed; a window loads it when reloaded")
