"""Lumi MCP became Gohvio MCP (Emily, 14 Dec 2026). Old setups keep working."""
import subprocess
import sys
from pathlib import Path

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


def test_no_lumi_left_outside_the_core_mirror_except_the_named_exceptions():
    allowed = {
        "CHANGELOG.md",                         # history, plus the rename note
        "src/gohvio_rules/settings.py",         # reads the old LUMI_* names
        "src/gohvio_rules/chat_guardrails.py",  # the old .lumi folder, and "lumi" is not a person's name
        "src/gohvio_rules/engine.py",           # comment on the old .lumi folder
        "src/gohvio_mcp/online.py",             # sign-in scope and key fingerprint, unchanged so apps stay signed in
        "scripts/online_evidence.py",           # signs in with that scope
        "tests/test_online.py",                 # same
        "tests/test_rename.py",                 # this file
        "README.md",                            # says an old .lumi folder keeps working
        ".gitignore",                           # private copies made before the rename may still have lumi-home/
        "pyproject.toml",                       # the old command, kept as an alias until 0.3
    }
    files = subprocess.run(["git", "grep", "-il", "lumi", "--", ".", ":!src/gohvio_core", ":!CORE_SOURCE.lock"],
                           cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert set(files) <= allowed, sorted(set(files) - allowed)
