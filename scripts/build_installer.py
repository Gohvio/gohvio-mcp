"""Build the one-click installers into dist/, and print the install links.

    python scripts/build_installer.py            # dist/gohvio-mcp.mcpb (Claude Desktop)
    python scripts/build_installer.py --links    # the Cursor and VS Code links in the README

Standard library only. The .mcpb holds tracked files only, so nothing private on this
computer can end up in it. Version comes from pyproject.toml.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Gohvio/gohvio-mcp"
SHIPPED = ["pyproject.toml", "uv.lock", "README.md", "LICENSE", "NOTICE", "src"]


def version() -> str:
    return re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)


def server_config() -> dict:
    """How Cursor and VS Code start the server: uv's `uvx`, from the wheel of this release."""
    v = version()
    wheel = f"{REPO}/releases/download/v{v}/gohvio_mcp-{v}-py3-none-any.whl"
    return {"command": "uvx", "args": ["--python", "3.13", "--from", wheel, "gohvio-mcp",
                                       "--home", "~/gohvio-home", "--create-home"]}


def links() -> dict:
    compact = {"separators": (",", ":")}
    cursor = base64.b64encode(json.dumps(server_config(), **compact).encode()).decode()
    vscode = json.dumps({"name": "gohvio-mcp", **server_config()}, **compact)
    return {
        "claude": f"{REPO}/releases/latest/download/gohvio-mcp.mcpb",
        "cursor": f"https://cursor.com/install-mcp?name=gohvio-mcp&config={quote(cursor, safe='')}",
        "vscode": "https://vscode.dev/redirect?url=" + quote("vscode:mcp/install?" + quote(vscode, safe=""), safe=""),
    }


def build(out: Path) -> Path:
    manifest = json.loads((ROOT / "installer/manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = version()
    listed = subprocess.run(["git", "ls-files", "-z", "--", *SHIPPED], cwd=ROOT, check=True, capture_output=True)
    files = sorted(f for f in listed.stdout.decode().split("\0") if f)
    missing = [s for s in SHIPPED if not any(f == s or f.startswith(s + "/") for f in files)]
    if missing:
        raise SystemExit(f"Not tracked by git, so not shipped: {missing}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        def add(name: str, data: bytes) -> None:  # fixed date and mode: same commit, same bytes
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(info, data)
        add("manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
        for f in files:
            add(f, (ROOT / f).read_bytes())
    return out


if __name__ == "__main__":
    if "--links" in sys.argv:
        print("\n".join(f"{k}: {v}" for k, v in links().items()))
    else:
        print(build(ROOT / "dist" / "gohvio-mcp.mcpb"))
