"""One-click installs: the first start, the installer file and the README links.
The full install on a clean setup is scripts/check_installers.sh (CI, every pull request)."""
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from conftest import DATA, ROOT
from gohvio_rules.instance import Instance, InstanceError, ensure_home

sys.path.insert(0, str(ROOT / "scripts"))
import build_installer  # noqa: E402


def test_first_start_creates_a_private_home_with_demo_files_and_nothing_approved(tmp_path):
    home = ensure_home(tmp_path / "deep" / "gohvio-home")
    assert sorted(p.name for p in (home / "data").iterdir()) == sorted(f"demo_{p.name}" for p in DATA.glob("*.csv"))
    for p in DATA.glob("*.csv"):
        assert (home / "data" / f"demo_{p.name}").read_bytes() == p.read_bytes()
    assert "terms: []" in (home / "business/definitions.yaml").read_text()
    assert Instance(home).cfg.instance_id == "my-business"
    if os.name != "nt":
        assert all(p.stat().st_mode & 0o077 == 0 for p in [home, *home.rglob("*")])
    assert [p.name for p in home.parent.iterdir()] == ["gohvio-home"]  # no temporary folder left


def test_an_existing_installation_is_not_touched(home):
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    ensure_home(home)
    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before


def test_a_folder_with_other_files_is_refused(tmp_path):
    (tmp_path / "mine.txt").write_text("keep")
    with pytest.raises(InstanceError):
        ensure_home(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["mine.txt"]


def test_the_refusal_says_how_to_recover(tmp_path):
    (tmp_path / "data").mkdir()
    with pytest.raises(InstanceError) as e:
        ensure_home(tmp_path)
    assert "Rename or move that folder" in e.value.next_step


def test_a_folder_that_only_looks_empty_is_used(tmp_path):
    home = tmp_path / "gohvio-home"
    home.mkdir()
    for name in (".DS_Store", "desktop.ini", "Thumbs.db"):
        (home / name).write_bytes(b"x")
    ensure_home(home)
    assert (home / "instance.yaml").exists() and not (home / ".DS_Store").exists()


def test_another_app_finishing_between_the_two_checks_is_not_an_error(tmp_path, monkeypatch):
    from gohvio_rules import instance
    home, real = tmp_path / "gohvio-home", instance._own_files

    def other_app_finishes_first(folder):
        monkeypatch.setattr(instance, "_own_files", real)
        ensure_home(home)
        return real(folder)
    monkeypatch.setattr(instance, "_own_files", other_app_finishes_first)
    assert ensure_home(home) == home and len(list((home / "data").iterdir())) == 4


@pytest.mark.parametrize("empty_folder_there", [False, True])
def test_two_apps_starting_at_once_share_one_complete_home(tmp_path, empty_folder_there):
    home = tmp_path / "gohvio-home"
    if empty_folder_there:
        home.mkdir()
    code = f"from pathlib import Path; from gohvio_rules.instance import ensure_home; ensure_home(Path({str(home)!r}))"
    procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(4)]
    assert [p.wait(60) for p in procs] == [0] * 4
    assert len(list((home / "data").iterdir())) == 4 and [p.name for p in tmp_path.iterdir()] == ["gohvio-home"]


def test_without_create_home_a_missing_home_is_still_an_error(tmp_path, capsys):
    from gohvio_mcp.__main__ import main
    assert main(["--home", str(tmp_path / "none")]) == 1
    assert "No installation" in capsys.readouterr().err and not (tmp_path / "none").exists()


def test_installer_has_the_package_version_and_only_shipped_files(tmp_path):
    a, b = build_installer.build(tmp_path / "a.mcpb"), build_installer.build(tmp_path / "b.mcpb")
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a) as z:
        names = z.namelist()
        m = json.loads(z.read("manifest.json"))
    assert m["version"] == build_installer.version() and m["server"]["entry_point"] in names
    assert {"pyproject.toml", "uv.lock", "src/gohvio_mcp/sample/demo_hubspot_companies.csv"} <= set(names)
    allowed = {"manifest.json", *(s for s in build_installer.SHIPPED if s != "src")}
    assert all(n in allowed or n.startswith("src/") for n in names)


def test_readme_links_install_this_version():
    links, readme = build_installer.links(), (ROOT / "README.md").read_text(encoding="utf-8")
    for app, url in links.items():
        assert f"({url})" in readme, f"README {app} link is stale: python scripts/build_installer.py --links"
    import base64
    cursor = json.loads(base64.b64decode(parse_qs(urlparse(links["cursor"]).query)["config"][0]))
    inner = parse_qs(urlparse(links["vscode"]).query)["url"][0]
    vscode = json.loads(unquote(inner.removeprefix("vscode:mcp/install?")))
    assert vscode.pop("name") == "gohvio-mcp" and cursor == vscode == build_installer.server_config()
    assert f"/v{build_installer.version()}/" in " ".join(cursor["args"])
