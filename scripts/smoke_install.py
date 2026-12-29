"""Install Gohvio MCP the way a new customer does, then ask it the demo question.

    python scripts/smoke_install.py dist/gohvio-mcp.mcpb --uv /path/to/uv    # Claude Desktop route
    python scripts/smoke_install.py dist/gohvio_mcp-X-py3-none-any.whl       # Cursor / VS Code route

Clean each time: an empty home folder, an empty download cache, and uv told to ignore any
Python on this computer. The commands come from installer/manifest.json (inside the .mcpb)
and build_installer.server_config(), so this tests what is shipped. It does not test the
apps' own install windows. Standard library only. Exit 1 on any failure.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

import build_installer

TOOLS = 12
EXPECTED = {"matched": 40, "only in HubSpot": 6, "only in Salesforce": 4}
LIMIT_S = 240
FIRST_ANSWER_S = 60  # .mcpb only: Claude Desktop downloads during install, so a start should be quick


def clean_env(tmp: Path) -> dict:
    keep = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "LANG", "PROCESSOR_ARCHITECTURE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    path = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32") if os.name == "nt" else "/usr/bin:/bin"
    home = tmp / "home"
    home.mkdir()
    return {**env, "PATH": path, "HOME": str(home), "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData/Roaming"), "LOCALAPPDATA": str(home / "AppData/Local"),
            "UV_CACHE_DIR": str(tmp / "cache"), "UV_PYTHON_INSTALL_DIR": str(tmp / "python"),
            "UV_PYTHON_PREFERENCE": "only-managed", "UV_NO_CONFIG": "1"}


def command(artifact: Path, uv: str, tmp: Path, env: dict) -> list:
    """Install the artifact and return the command the AI app would start."""
    if artifact.suffix == ".mcpb":
        ext = tmp / "extension"
        with zipfile.ZipFile(artifact) as z:
            z.extractall(ext)
        subprocess.run([uv, "sync", "--frozen", "--quiet"], cwd=ext, env=env, check=True, timeout=LIMIT_S)
        cfg = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))["server"]["mcp_config"]
        args = [a.replace("${__dirname}", str(ext)).replace("${HOME}", env["HOME"]) for a in cfg["args"]]
        return [uv, *args]
    cfg = build_installer.server_config()  # `uvx` is `uv tool run`; the release URL becomes the local wheel
    args = [str(artifact.resolve()) if a.startswith("https://") else a for a in cfg["args"]]
    if args == cfg["args"]:
        raise SystemExit("server_config() has no release URL to test")
    return [uv, "tool", "run", *args]


class Client:
    def __init__(self, cmd: list, env: dict, log: Path):
        self.log = log
        self.p = subprocess.Popen(cmd, env=env, cwd=env["HOME"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=log.open("wb"), text=True, encoding="utf-8")
        self.timer = threading.Timer(LIMIT_S, self.p.kill)
        self.timer.start()
        self.n = 0

    def send(self, method: str, params: dict | None = None, reply: bool = True):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if reply:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        while reply:
            line = self.p.stdout.readline()
            if not line:
                raise SystemExit(f"FAIL server stopped during {method}:\n"
                                 + self.log.read_text(encoding="utf-8", errors="replace")[-2000:])
            got = json.loads(line)
            if got.get("id") == self.n:
                if "error" in got:
                    raise SystemExit(f"FAIL {method}: {got['error']}")
                return got["result"]

    def close(self) -> None:
        self.timer.cancel()
        self.p.stdin.close()
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()


def ask(cmd: list, env: dict, log: Path) -> tuple:
    c = Client(cmd, env, log)
    try:
        c.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "smoke-install", "version": "1"}})
        c.send("notifications/initialized", reply=False)
        tools = len(c.send("tools/list")["tools"])

        def src(f: str) -> dict:
            return {"system": "file", "object": "account", "path": f}
        r = c.send("tools/call", {"name": "identify_discrepancies", "arguments": {
            "source_a": src("demo_hubspot_companies.csv"), "source_b": src("demo_salesforce_accounts.csv")}})
        return tools, r["structuredContent"]
    finally:
        c.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("artifact", type=Path)
    ap.add_argument("--uv", default=shutil.which("uv"))
    a = ap.parse_args()
    if not a.uv:
        ap.error("uv not found: pass --uv")
    tmp = Path(tempfile.mkdtemp(prefix="gohvio-smoke-"))
    try:
        env = clean_env(tmp)
        t0 = time.monotonic()
        cmd = command(a.artifact, str(Path(a.uv).resolve()), tmp, env)
        installed = time.monotonic() - t0
        t0 = time.monotonic()
        tools, res = ask(cmd, env, tmp / "first.log")
        first = time.monotonic() - t0
        marker = Path(env["HOME"], "gohvio-home", "business", "definitions.yaml")
        marker.write_text("version: 1\nterms: []\n# mine\n", encoding="utf-8")
        t0 = time.monotonic()
        again = ask(cmd, env, tmp / "second.log")[1]
        second = time.monotonic() - t0
        got = counts(res)
        checks = [(f"{TOOLS} tools load", tools == TOOLS, tools), ("demo answer", got == EXPECTED, got),
                  ("second start gives the same answer", counts(again) == got, counts(again)),
                  ("second start keeps your files", "# mine" in marker.read_text(encoding="utf-8"), "")]
        if a.artifact.suffix == ".mcpb":
            checks.append((f"first answer within {FIRST_ANSWER_S}s", first <= FIRST_ANSWER_S, f"{first:.0f}s"))
        for name, ok, detail in checks:
            print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
        print(f"{a.artifact.name} on {sys.platform}: install {installed:.0f}s, first answer {first:.0f}s, "
              f"next start to answer {second:.1f}s")
        if not all(ok for _, ok, _ in checks):
            print(res.get("summary"))
            return 1
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def counts(res: dict) -> dict:
    kinds = [f["kind"] for f in res["findings"]]
    return {"matched": res["certainty"]["matched_records"],
            "only in HubSpot": kinds.count("missing_in_b"), "only in Salesforce": kinds.count("missing_in_a")}


if __name__ == "__main__":
    sys.exit(main())
