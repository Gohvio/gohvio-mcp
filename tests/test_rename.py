"""Lumi MCP became Gohvio MCP (Emily, 14 Dec 2026). Old setups keep working."""
import subprocess
import sys
from pathlib import Path

import pytest

from gohvio_rules import settings
from gohvio_rules.chat_guardrails import ChatGuardrails, local_state_dir
from gohvio_mcp import online

ROOT = Path(__file__).resolve().parent.parent


def test_new_setting_name_wins_over_the_old_one():
    env = {"GOHVIO_MCP_OWNER_KEY": "new", "LUMI_OWNER_KEY": "old"}
    assert settings.setting("OWNER_KEY", env) == "new"


def test_old_lumi_setting_still_works_and_says_it_was_renamed(capsys):
    settings._told.discard("PUBLIC_URL")
    url = online.public_url_from_env({"LUMI_PUBLIC_URL": "https://old.example.com"}, 8000)
    assert url == "https://old.example.com"
    assert "LUMI_PUBLIC_URL is now GOHVIO_MCP_PUBLIC_URL" in capsys.readouterr().err


def test_old_state_dir_name_keeps_chat_guardrails_on_the_volume(tmp_path):
    g = ChatGuardrails.from_env(tmp_path, {"LUMI_STATE_DIR": str(tmp_path / "vol")}, online=True)
    assert g.dir == tmp_path / "vol" and g.volume


def test_old_state_dir_name_also_moves_the_audit_log(tmp_path, monkeypatch):
    """Security plan PR 3: the audit log goes to the state folder when one is set, under either name."""
    import shutil
    import anyio
    from gohvio_mcp import server
    home = tmp_path / "home"
    shutil.copytree(ROOT / "demo" / "home", home, ignore=shutil.ignore_patterns("audit"))
    monkeypatch.delenv("GOHVIO_MCP_STATE_DIR", raising=False)
    monkeypatch.setenv("LUMI_STATE_DIR", str(tmp_path / "vol"))
    anyio.run(lambda: server.build(home).call_tool("get_data_dictionary", {}))
    assert list((tmp_path / "vol" / "audit").glob("audit-*.jsonl"))


def test_new_installation_uses_dot_gohvio(tmp_path):
    assert local_state_dir(tmp_path) == tmp_path / ".gohvio"


def test_installation_from_before_the_rename_keeps_its_dot_lumi_folder(tmp_path):
    (tmp_path / ".lumi").mkdir()
    assert local_state_dir(tmp_path) == tmp_path / ".lumi"
    (tmp_path / ".gohvio").mkdir()
    assert local_state_dir(tmp_path) == tmp_path / ".gohvio"


def test_old_and_new_commands_both_start_the_server():
    bindir = Path(sys.executable).parent
    for cmd in ("gohvio-mcp", "gohvio-lumi-mcp"):
        out = subprocess.run([str(bindir / cmd), "--help"], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and "Gohvio MCP" in out.stdout


def test_installation_from_before_the_rename_is_told_where_its_guardrails_are(tmp_path):
    (tmp_path / ".lumi").mkdir()
    g = ChatGuardrails.from_env(tmp_path, {}, online=False)
    assert ".lumi folder" in g.persistence()


def test_ignored_old_folder_is_named_not_dropped_silently(tmp_path):
    (tmp_path / ".lumi").mkdir()
    (tmp_path / ".lumi" / "chat_guardrails.json").write_text("{}")
    (tmp_path / ".gohvio").mkdir()
    g = ChatGuardrails.from_env(tmp_path, {}, online=False)
    assert ".gohvio folder" in g.persistence() and "they are not used" in g.persistence()


def test_keychain_token_saved_before_the_rename_is_still_found(monkeypatch):
    import types
    from gohvio_connectors import credentials
    store = {("gohvio-lumi-mcp:acme", "hubspot"): "old-token"}
    fake = types.SimpleNamespace(get_password=lambda svc, acct: store.get((svc, acct)))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    assert credentials.resolve({"keyring": "hubspot"}, "acme", "hubspot") == "old-token"
    store[("gohvio-mcp:acme", "hubspot")] = "new-token"
    assert credentials.resolve({"keyring": "hubspot"}, "acme", "hubspot") == "new-token"


# Each file may mention lumi only this many times (lines), for the reason given. A new mention fails.
ALLOWED = {
    "CHANGELOG.md": 7,                          # the rename note
    "src/gohvio_rules/settings.py": 4,          # reads the old LUMI_* names
    "src/gohvio_rules/chat_guardrails.py": 5,   # the old .lumi folder, and "lumi" is not a person's name
    "src/gohvio_rules/engine.py": 1,            # comment on the old .lumi folder
    "src/gohvio_connectors/credentials.py": 2,  # the old keychain name, read only
    "src/gohvio_connectors/base.py": 2,         # version from the old package name until bootstrap is re-run
    "src/gohvio_mcp/online.py": 2,              # sign-in scope and key fingerprint, unchanged so apps stay signed in
    "scripts/online_evidence.py": 1,            # signs in with that scope
    "tests/test_online.py": 1,                  # same
    "README.md": 2,                             # an old .lumi folder and an old keychain entry keep working
    ".gitignore": 4,                            # old folder names stay ignored
    ".gitleaksignore": 1,                       # where PR #10 was
    "pyproject.toml": 1,                        # the old command, kept as an alias until 0.3
}


def test_no_lumi_left_outside_the_core_mirror_except_the_named_exceptions():
    proc = subprocess.run(["git", "grep", "-ic", "lumi", "--", ".", ":!src/gohvio_core", ":!CORE_SOURCE.lock",
                           ":!tests/test_rename.py"], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode in (0, 1), "not a git checkout: this check cannot run here"
    found = dict(line.rsplit(":", 1) for line in proc.stdout.split())
    extra = {f: int(n) for f, n in found.items() if int(n) > ALLOWED.get(f, 0)}
    assert not extra, extra


@pytest.mark.parametrize("name", ["GOHVIO_MCP_OWNER_KEY", "LUMI_OWNER_KEY"])
def test_a_weak_owner_key_stops_the_server_under_either_setting_name(home, tmp_path, monkeypatch, capsys, name):
    from gohvio_mcp.__main__ import main
    for var in ("GOHVIO_MCP_OWNER_KEY", "LUMI_OWNER_KEY", "GOHVIO_MCP_PUBLIC_URL", "LUMI_PUBLIC_URL",
                "RAILWAY_PUBLIC_DOMAIN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GOHVIO_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv(name, "a" * 32)
    assert main(["--home", str(home), "--http"]) == 1
    assert "secrets.token_urlsafe(32)" in capsys.readouterr().err


def test_a_bad_redirect_hosts_value_stops_the_server_with_the_message(home, tmp_path, monkeypatch, capsys):
    """Xavier: main() exits 1 and says what the setting takes."""
    import string
    from gohvio_mcp.__main__ import main
    for var in ("LUMI_OWNER_KEY", "GOHVIO_MCP_PUBLIC_URL", "LUMI_PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GOHVIO_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GOHVIO_MCP_OWNER_KEY", string.ascii_letters[:40])
    monkeypatch.setenv("GOHVIO_MCP_REDIRECT_HOSTS", "https://app.example.com")
    assert main(["--home", str(home), "--http"]) == 1
    err = capsys.readouterr().err
    assert "GOHVIO_MCP_REDIRECT_HOSTS takes exact hostnames" in err and "punycode" in err
