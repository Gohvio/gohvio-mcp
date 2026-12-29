"""One installation = one business. Its home folder holds everything that is theirs:

<home>/instance.yaml          who this installation belongs to
<home>/sources.yaml           which systems are connected and WHERE credentials live
<home>/business/              layer 2: definitions.yaml, guardrails.yaml, playbooks/
<home>/audit/                 append-only audit log (no secrets, no record values)

Nothing is shared between installations: no global files, no shared database,
no shared credential store. The home is created owner-only (0700).
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import time
from importlib import resources
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from gohvio_connectors import credentials
from gohvio_connectors.base import ConnectorError, Table
from gohvio_connectors.files import from_records, read_file
from gohvio_connectors.hubspot import HubSpot
from gohvio_connectors.salesforce import Salesforce

from .contracts import SourceRef

CACHE_TTL_S = 600


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CredentialRef(_Strict):
    """Where a credential lives. There is deliberately no field for the value."""
    env: Optional[str] = None
    keyring: Optional[str] = None

    @field_validator("env")
    @classmethod
    def _env_name(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", v):
            raise ValueError("must be an environment variable NAME (e.g. GOHVIO_HUBSPOT_TOKEN), not a token")
        return v


class HubSpotCfg(_Strict):
    enabled: bool = False
    credential: Optional[CredentialRef] = None


class SalesforceCfg(_Strict):
    enabled: bool = False
    instance_url: Optional[str] = Field(None, pattern=r"^https://[A-Za-z0-9.-]+$")
    credential: Optional[CredentialRef] = None


class FilesCfg(_Strict):
    allowed_paths: List[str] = Field(default_factory=lambda: ["data"])


class SourcesCfg(_Strict):
    hubspot: HubSpotCfg = HubSpotCfg()
    salesforce: SalesforceCfg = SalesforceCfg()
    files: FilesCfg = FilesCfg()


class InstanceCfg(_Strict):
    instance_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    business_name: str = Field("", max_length=120)


class InstanceError(Exception):
    def __init__(self, message: str, next_step: str = ""):
        super().__init__(message)
        self.message, self.next_step = message, next_step


def _yaml(path: Path) -> Dict[str, Any]:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


class Instance:
    def __init__(self, home: Path, connector_factory: Optional[Callable[[str], Any]] = None):
        self.home = home.expanduser().resolve()
        if not (self.home / "instance.yaml").exists():
            raise InstanceError(f"No installation at {self.home}.",
                                "Run: gohvio-mcp init --home <folder> --id <your-business-id>")
        try:
            self.cfg = InstanceCfg.model_validate(_yaml(self.home / "instance.yaml"))
            self.sources = SourcesCfg.model_validate(_yaml(self.home / "sources.yaml"))
        except ValidationError as e:
            err = e.errors()[0]
            raise InstanceError(f"Config is not valid: {'.'.join(map(str, err['loc']))}: {err['msg']}",
                                "Fix instance.yaml / sources.yaml. Credentials never go in these files.") from None
        self._factory = connector_factory
        self._cache: Dict[Tuple[str, str], Tuple[float, Table]] = {}

    @property
    def tenant(self) -> Dict[str, str]:
        return {"mode": "local", "instance": self.cfg.instance_id, "business": self.cfg.business_name}

    def allowed_roots(self) -> List[Path]:
        return [(self.home / p) if not os.path.isabs(p) else Path(p) for p in self.sources.files.allowed_paths]

    # ---- connectors ----
    def _connector(self, system: str) -> Any:
        if self._factory:
            return self._factory(system)
        if system == "hubspot":
            c = self.sources.hubspot
            token = credentials.resolve(c.credential.model_dump(exclude_none=True) if c.credential else None,
                                        self.cfg.instance_id, "hubspot") if c.enabled else None
            if not token:
                raise ConnectorError("NOT_CONNECTED", "HubSpot is not connected in this installation.",
                                     "Set hubspot.enabled and a read-only private-app token (env var or keychain).")
            return HubSpot(token)
        if system == "salesforce":
            c = self.sources.salesforce
            token = credentials.resolve(c.credential.model_dump(exclude_none=True) if c.credential else None,
                                        self.cfg.instance_id, "salesforce") if c.enabled else None
            if not token or not c.instance_url:
                raise ConnectorError("NOT_CONNECTED", "Salesforce is not connected in this installation.",
                                     "Set salesforce.enabled, instance_url and a read-only token location.")
            return Salesforce(token, c.instance_url)
        raise ConnectorError("INVALID_INPUT", f"Unknown system {system}.", "Use hubspot, salesforce, file or records.")

    def load(self, ref: SourceRef) -> Table:
        if ref.system in ("hubspot", "salesforce"):
            key = (ref.system, ref.object)
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
                return hit[1]
            conn = self._connector(ref.system)
            try:
                table = conn.pull(ref.object)
            finally:
                conn.close()
            self._cache[key] = (time.monotonic(), table)
            return table
        if ref.system == "file":
            if not ref.path:
                raise ConnectorError("INVALID_INPUT", "A file source needs a path.",
                                     "Pass the file name inside an allowed folder, e.g. hubspot_companies.csv.")
            return read_file(ref.path, ref.object, self.allowed_roots(), ref.label or "")
        if ref.system == "records":
            return from_records(ref.records or [], ref.object, ref.label or "records")
        raise ConnectorError("INVALID_INPUT", f"Unknown system {ref.system}.", "Use hubspot, salesforce, file or records.")

    def _read_check(self, system: str, enabled: bool, found: bool, check: bool = True,
                    location: str = "") -> Dict[str, Any]:
        """Contact the CRM with the connector's read-only ping, or say the check did not happen.

        `ready` is only returned after `ping()` succeeds. A credential's presence is not a check.
        """
        label = {"hubspot": "HubSpot", "salesforce": "Salesforce"}.get(system, system)
        if not enabled:
            return {"status": "unverified", "checked": False, "reachable": None,
                    "detail": f"{label} is off in sources.yaml, so this server did not contact it."}
        if not found:
            where = location if location and location != "not configured" else "sources.yaml (none is set)"
            return {"status": "unverified", "checked": False, "reachable": None,
                    "detail": f"No credential found at {where}, so this server did not contact {label}."}
        if not check:
            return {"status": "unverified", "checked": False, "reachable": None,
                    "detail": "A credential is configured but access was not checked here. "
                              "get_connected_sources runs the read check."}
        try:
            conn = self._connector(system)
        except ConnectorError as e:
            return {"status": "unverified", "checked": False, "reachable": None,
                    "detail": e.message, "code": e.code}
        try:
            conn.ping()
        except ConnectorError as e:
            return {"status": "not_ready", "checked": True, "reachable": False,
                    "detail": e.message, "code": e.code}
        else:
            return {"status": "ready", "checked": True, "reachable": True,
                    "detail": "Read check succeeded (GET only). Whether this credential can write is not visible "
                              "to this server; use a read-only credential at the CRM."}
        finally:
            conn.close()

    def connected(self, check: bool = False) -> List[Dict[str, Any]]:
        """Which sources are configured. Only `check=True` contacts the CRM (get_connected_sources)."""
        out = []
        for system, c in (("hubspot", self.sources.hubspot), ("salesforce", self.sources.salesforce)):
            spec = c.credential.model_dump(exclude_none=True) if c.credential else None
            found = bool(credentials.resolve(spec, self.cfg.instance_id, system)) if c.enabled else False
            out.append({"system": system, "enabled": c.enabled, "credential_location": credentials.describe(spec),
                        "credential_found": found, "read_check": self._read_check(system, c.enabled, found, check, credentials.describe(spec)),
                        "objects": ["account", "contact", "deal"],
                        "access": "read only (enforced in code: GET requests only)",
                        "crm_side_permissions": "a successful read check does not show write permission; "
                                                "use a read-only credential at the CRM",
                        "last_pulled": {o: self._cache[(system, o)][1].pulled_at
                                        for (s, o) in self._cache if s == system}})
        out.append({"system": "file", "enabled": True, "allowed_paths": [str(p) for p in self.allowed_roots()],
                    "access": "read only"})
        out.append({"system": "records", "enabled": True,
                    "access": "read only: records passed in by the client from any other system"})
        return out


TEMPLATE_SOURCES = """# Which systems this installation reads. Credentials are NEVER written here:
# name an environment variable, or use the OS keychain.
hubspot:
  enabled: false
  credential: {env: GOHVIO_HUBSPOT_TOKEN}      # private app, read-only scopes only
salesforce:
  enabled: false
  instance_url: https://yourcompany.my.salesforce.com
  credential: {env: GOHVIO_SALESFORCE_TOKEN}   # integration user with read-only permissions
files:
  allowed_paths: [data]                        # folders (relative to this home) files may be read from
"""


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def init_home(home: Path, instance_id: str, business_name: str = "") -> Path:
    """Create a new installation. Refuses any folder that already has content, and
    only ever sets permissions on what it creates itself."""
    home = home.expanduser().resolve()
    if (home / "instance.yaml").exists():
        raise InstanceError(f"{home} is already an installation.", "Use a different --home.")
    if home.exists() and any(home.iterdir()):
        raise InstanceError(f"{home} already has files in it.", "Choose a new, empty folder for this installation.")
    InstanceCfg(instance_id=instance_id, business_name=business_name)  # validate before creating anything
    for d in (home, home / "business", home / "business" / "playbooks", home / "audit", home / "data"):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)  # mkdir's mode is reduced by umask; these are folders we just created
    _write_private(home / "instance.yaml", yaml.safe_dump({"instance_id": instance_id, "business_name": business_name}))
    _write_private(home / "sources.yaml", TEMPLATE_SOURCES)
    _write_private(home / "business" / "definitions.yaml", "version: 1\nterms: []\n")
    _write_private(home / "business" / "guardrails.yaml", "version: 1\nrules: []\n")
    return home


# Files Finder and Explorer leave in a folder that looks empty.
OS_CLUTTER = (".DS_Store", "desktop.ini", "Thumbs.db")


def ensure_home(home: Path) -> Path:
    """First start of a one-click install: create the installation if there is none.

    An existing installation is never touched. A new one gets Gohvio's demo exports in
    data/ (made-up records, names starting with demo_) and no approved definitions. It is
    built beside its final place and renamed, so two apps starting at once, or a start that
    is cut short, never leave half an installation behind.
    """
    home = home.expanduser().resolve()
    marker = home / "instance.yaml"
    if marker.exists():
        return home
    if _own_files(home) and not marker.exists():  # asked again: another app may have just finished
        raise InstanceError(f"{home} already has files in it, but no Gohvio MCP installation.",
                            "Rename or move that folder, then restart your AI app. Gohvio MCP will create a new one.")
    home.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{home.name}-", dir=home.parent))
    try:
        init_home(tmp, "my-business")
        for f in sorted(resources.files("gohvio_mcp").joinpath("sample").iterdir(), key=lambda f: f.name):
            if f.name.endswith(".csv"):
                (tmp / "data" / f.name).write_bytes(f.read_bytes())  # as shipped, line endings too
                os.chmod(tmp / "data" / f.name, 0o600)
        try:
            # An empty folder goes first: Windows cannot rename onto it.
            for name in OS_CLUTTER:
                if not marker.exists():
                    (home / name).unlink(missing_ok=True)
            with contextlib.suppress(FileNotFoundError):  # none there, or another app removed it
                home.rmdir()
            tmp.rename(home)
        except OSError:
            if not marker.exists():  # not another app that got there first
                raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return home


def _own_files(folder: Path) -> bool:
    try:
        return any(p.name not in OS_CLUTTER for p in folder.iterdir())
    except FileNotFoundError:
        return False


def loose_permissions(home: Path) -> List[str]:
    """Paths in an installation that other users on this machine can read."""
    out = []
    for p in [home, *home.rglob("*")]:
        try:
            if os.stat(p).st_mode & 0o077:
                out.append(str(p))
        except OSError:
            continue
    return out[:10]
