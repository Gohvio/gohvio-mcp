"""Files (CSV/XLSX exports from any system) and records handed in by the AI client.

Door 2 and door 3 of "connect any CRM or ERP": anything that can export a file,
or that the client can read through its own MCP server, becomes a canonical table
here without a dedicated connector.

Paths are confined to the installation's allowed folders. Headers from common
HubSpot and Salesforce exports are mapped to canonical names; anything else keeps
its own header (and is still compared when both sides share it).
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pandas as pd

from .base import ConnectorError, MAX_RECORDS, Table, domain_from_website

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_CELL_CHARS = 2000

# An .xlsx is read in a separate Python process so a hostile workbook (zip bomb,
# a sheet that claims a million rows or 16,384 columns) can cost only that
# process. Nothing here predicts what openpyxl or pandas will cost: the read
# runs, and is stopped when it uses too much time or memory.
XLSX_TIME_LIMIT_S = 60.0                     # wall clock for the whole read, start-up included
XLSX_MEMORY_BYTES = 2 * 1024 * 1024 * 1024   # the reading process's memory cap
XLSX_MAX_UNZIPPED_BYTES = 200 * 1024 * 1024  # zip directory total, checked first in the child
XLSX_MAX_ZIP_ENTRIES = 10_000
XLSX_MAX_COLUMNS = 2_000                     # a CRM export is far narrower; a sheet padded to 16,384 is not
XLSX_MAX_CELLS = 3_000_000                   # rows x columns handed back (10,000 rows x 300 columns)
XLSX_MAX_TEXT_CHARS = MAX_FILE_BYTES             # text handed back, after the per-cell cut: what a CSV may hold
XLSX_MAX_RESULT_BYTES = 2 * XLSX_MAX_TEXT_CHARS  # the JSON the child writes, quoting included: a hard stop
_EXIT_MEMORY = 86

# normalised header -> canonical column
# The record's own ID column, by object, best first. An export often carries
# other objects' IDs too (an opportunity export has Account ID): those stay as
# ordinary fields, never as this record's lineage.
ID_COLUMNS: Dict[str, List[str]] = {
    "deal": ["opportunity_id", "deal_id", "record_id", "hs_object_id", "id"],
    "account": ["account_id", "company_id", "record_id", "hs_object_id", "id"],
    "contact": ["contact_id", "lead_id", "record_id", "hs_object_id", "id"],
}
# Signals that a file holds the object it was given as (at least one header).
OBJECT_SIGNALS: Dict[str, set] = {
    "account": {"company_name", "domain", "industry"},
    "deal": {"deal_name", "amount", "stage", "close_date"},
    "contact": {"email", "first_name", "last_name"},
}
ALIASES: Dict[str, str] = {
    # lineage (the record's own ID is chosen per object in canonicalise)
    "last_modified_date": "last_modified", "last_modified": "last_modified",
    "hs_lastmodifieddate": "last_modified", "lastmodifieddate": "last_modified",
    # accounts
    "company_name": "company_name", "name": "company_name", "account_name": "company_name",
    "company_domain_name": "domain", "domain": "domain", "website": "domain",
    "industry": "industry", "company_owner": "owner", "account_owner": "owner",
    "account_owner_email": "owner", "owner_email": "owner", "owner": "owner",
    "annual_revenue": "annual_revenue", "billing_country": "country", "country": "country",
    "country_region": "country", "lifecycle_stage": "lifecycle_stage",
    # deals
    "deal_name": "deal_name", "opportunity_name": "deal_name", "amount": "amount",
    "deal_stage": "stage", "stage": "stage", "close_date": "close_date",
    "deal_owner": "owner", "opportunity_owner": "owner", "type": "type",
    "currency": "currency", "opportunity_currency": "currency",
    # contacts
    "email": "email", "email_address": "email", "first_name": "first_name",
    "last_name": "last_name", "contact_owner": "owner",
}
META_COLUMNS = ("source_id", "last_modified", "url")


def norm_header(h: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def canonicalise(df: pd.DataFrame, system: str, obj: str, name: str, notes: List[str],
                 system_is_file: bool = False) -> Table:
    if len(df) > MAX_RECORDS:
        raise ConnectorError("TOO_MANY_ROWS", f"{name} has more than {MAX_RECORDS:,} rows.",
                             "Split the file (for example by quarter).")
    if len(df) == 0:
        raise ConnectorError("NO_DATA", f"{name} has 0 records.", "Check the export or filter, then try again.")
    heads = {norm_header(c): c for c in df.columns}
    id_col = next((heads[h] for h in ID_COLUMNS.get(obj, []) if h in heads), None)
    other_ids = {h for o, hs in ID_COLUMNS.items() if o != obj for h in hs[:2]}
    if id_col is not None:
        # The record's own ID is lineage AND a match key: two exports from the same
        # system match on it; IDs from different systems never overlap, so the
        # matcher's overlap rule passes over it (discrepancies._comparable).
        df = df.assign(_own_id=df[id_col])
    renamed: Dict[str, str] = {"_own_id": "record_id"} if id_col is not None else {}
    for col in df.columns:
        if col == "_own_id":
            continue
        n = norm_header(col)
        # Another object's ID (an opportunity's Account ID) is context, never this record's key.
        canon = "source_id" if col == id_col else f"related_{n}" if n in other_ids else ALIASES.get(n, n)
        if not canon:
            continue
        if canon in renamed.values():
            kept = next(k for k, v in renamed.items() if v == canon)
            notes.append(f"Column '{col}' was not used: '{kept}' already provides {canon}.")
            continue
        renamed[col] = canon
    df = df[list(renamed)].rename(columns=renamed)
    if not (set(df.columns) & OBJECT_SIGNALS.get(obj, set())):
        notes.append(f"This file has none of the usual {obj} fields ({', '.join(sorted(OBJECT_SIGNALS[obj]))}). "
                     f"Check it really holds {obj} records.")
    df = df.apply(lambda s: s.map(lambda v: v[:MAX_CELL_CHARS] if isinstance(v, str) else v))
    if "domain" in df.columns:
        df["domain"] = df["domain"].map(lambda v: domain_from_website(v) or None if isinstance(v, str) else None)
    if "owner" in df.columns:
        df["owner"] = df["owner"].map(lambda v: v.strip().lower() if isinstance(v, str) else v)
    df = df.reset_index(drop=True)
    meta = pd.DataFrame({c: (df[c] if c in df.columns else None) for c in META_COLUMNS}, index=df.index)
    frame = df.drop(columns=[c for c in META_COLUMNS if c in df.columns])
    if system_is_file:
        frame.attrs["sheet_row_offset"] = 2  # header on row 1, so index 0 is spreadsheet row 2
    return Table(system=system, object=obj, name=name, frame=frame, meta=meta,
                 pulled_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), notes=notes)


KNOWN_SYSTEMS = ("hubspot", "salesforce")


def detect_system(df: pd.DataFrame, label: str = "") -> str:
    """Which system an export came from: the caller's label first, else its headers.
    Salesforce detection is Gohvio's own (salesforce_mapping.looks_like_salesforce)."""
    lab = re.sub(r"[^a-z0-9_-]", "", (label or "").lower())[:40]
    if lab:
        return lab
    from gohvio_core.guardrails import salesforce_mapping as sfm
    try:
        if sfm.looks_like_salesforce(df):
            return "salesforce"
    except Exception:
        pass
    heads = {norm_header(c) for c in df.columns}
    if heads & {"account_id", "opportunity_id", "opportunity_name", "account_owner_email", "stagename",
                "billing_country", "opportunity_owner"}:
        return "salesforce"
    if heads & {"record_id", "hs_object_id", "company_domain_name", "deal_stage", "hubspot_owner_id"}:
        return "hubspot"
    return "file"


def _inside(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def read_file(path_str: str, obj: str, allowed_roots: Sequence[Path], label: str = "") -> Table:
    roots = [Path(r).expanduser().resolve() for r in allowed_roots]
    raw = Path(path_str).expanduser()
    if raw.is_absolute():
        p = raw.resolve()
    else:
        # A relative path means "inside an allowed folder", never the server's working folder.
        tails = [Path(*raw.parts[i:]) for i in range(len(raw.parts))]
        cands = [(r / t).resolve() for t in tails for r in roots] + [(r.parent / raw).resolve() for r in roots]
        p = next((c for c in cands if c.is_file() and _inside(c, roots)), cands[0] if cands else raw.resolve())
    if not _inside(p, roots):
        raise ConnectorError("PATH_NOT_ALLOWED", "That file is outside the folders this installation may read.",
                             "Allowed folders: " + "; ".join(str(r) for r in roots)
                             + ". Move the file there, or add its folder to files.allowed_paths in sources.yaml.")
    if p.suffix.lower() not in (".csv", ".xlsx"):
        raise ConnectorError("INVALID_INPUT", "Only .csv and .xlsx files are supported.", "Export as CSV or XLSX.")
    if not p.is_file():
        raise ConnectorError("NOT_FOUND", f"No file named {raw.name} in the allowed folders.",
                             "Allowed folders: " + "; ".join(str(r) for r in roots) + ". Check the file name.")
    if p.stat().st_size > MAX_FILE_BYTES:
        raise ConnectorError("TOO_MANY_ROWS", "File is larger than 50 MB.", "Split the file.")
    df = pd.read_csv(p, dtype=str, keep_default_na=False) if p.suffix.lower() == ".csv" else read_xlsx(p)
    df = df.replace({"": None})
    system = detect_system(df, label)
    return canonicalise(df, system, obj, f"{system} ({p.name})", [], system_is_file=True)


# ---------------------------------------------------------------- xlsx in a child process

log = logging.getLogger(__name__)

# At most this many readers run at once (each may use XLSX_MEMORY_BYTES). A further
# read waits for a free slot for up to XLSX_TIME_LIMIT_S, then is refused.
XLSX_MAX_READERS = 2
_READERS = threading.BoundedSemaphore(XLSX_MAX_READERS)

_EXIT_IMPORT = 87     # the reader could not import its own code
_EXIT_STOPPED = 88    # the reader stopped itself: server gone, or its own deadline passed
_CHILD_ENV_KEYS = ("PATH", "HOME", "TMP", "TEMP", "TMPDIR", "SYSTEMROOT", "LANG", "LANGUAGE",
                   "PYTHONPATH", "PYTHONHOME")


def _child_env() -> Dict[str, str]:
    """Only what Python needs to start: never CRM tokens, the owner key or anything else."""
    env = {k: v for k, v in os.environ.items() if k in _CHILD_ENV_KEYS or k.startswith("LC_")}
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               PYTHONDONTWRITEBYTECODE="1")
    return env


def _too_large(name: str, why: str) -> ConnectorError:
    return ConnectorError("TOO_MANY_ROWS", f"{name} was not read: {why}. Nothing was changed.",
                          "Open it in Excel, keep only the sheet with the records (first sheet), "
                          "delete unused rows and columns, and save it again, or export it as CSV.")


def _failed(name: str) -> ConnectorError:
    return ConnectorError("INVALID_INPUT", f"{name} was not read: the reader stopped unexpectedly. "
                          "Nothing was changed.", "Try again. If it fails again, export the sheet as CSV.")


def _kill(proc: "subprocess.Popen[bytes]") -> None:
    """Stop the reader and everything it started (it runs in its own session)."""
    if proc.poll() is None:
        try:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:  # Windows
                proc.kill()
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL is not ignorable
        pass


_CHILD_CODE = (
    "import os, sys\n"
    "from importlib.util import find_spec\n"
    "from pathlib import Path\n"
    "try:\n"
    "    spec = find_spec('gohvio_connectors')\n"
    "    if spec is None or Path(spec.origin).resolve().parents[1] != Path(sys.argv[1]):\n"
    "        sys.path.insert(0, sys.argv[1])  # only when this copy of the package is not importable\n"
    "    from gohvio_connectors.files import _xlsx_child\n"
    "except BaseException:\n"
    "    import traceback; traceback.print_exc()\n"
    f"    os._exit({_EXIT_IMPORT})\n"
    "_xlsx_child(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]))\n"
)


def read_xlsx(p: Path) -> pd.DataFrame:
    """The first sheet as main read it (`pd.read_excel(p, dtype=str).fillna("")`), read in a
    child process that is killed at XLSX_TIME_LIMIT_S or when it passes XLSX_MEMORY_BYTES.
    String cells come back already cut to MAX_CELL_CHARS, the cut canonicalise makes anyway."""
    name = p.name
    if not _READERS.acquire(timeout=XLSX_TIME_LIMIT_S):
        raise ConnectorError("RATE_LIMITED", f"{name} was not read: {XLSX_MAX_READERS} other spreadsheets are "
                             "being read right now. Nothing was changed.", "Try again in a minute.")
    try:
        return _read_xlsx_in_child(p, name)
    finally:
        _READERS.release()


def _read_xlsx_in_child(p: Path, name: str) -> pd.DataFrame:
    with tempfile.TemporaryDirectory(prefix="gohvio-xlsx-") as tmp:
        out, err = Path(tmp) / "result.json", Path(tmp) / "stderr.txt"
        # The child stops itself a little after the parent would kill it: if the server is
        # gone it cannot be killed, so it must not outlive XLSX_TIME_LIMIT_S by much.
        own_limit = int(XLSX_TIME_LIMIT_S) + 5
        cmd = [sys.executable, "-c", _CHILD_CODE, str(Path(__file__).resolve().parents[1]),
               str(p.resolve()), str(out), str(XLSX_MEMORY_BYTES), str(own_limit), str(os.getpid())]
        with open(err, "wb") as errf:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf,
                                    env=_child_env(), cwd=tmp, start_new_session=True)
            try:
                proc.wait(timeout=XLSX_TIME_LIMIT_S)
            except subprocess.TimeoutExpired:
                raise _too_large(name, f"reading it took longer than {XLSX_TIME_LIMIT_S:g} seconds, "
                                       "so it was stopped")
            finally:
                _kill(proc)
        rc = proc.returncode
        if rc == _EXIT_MEMORY or rc == -getattr(signal, "SIGKILL", 9):
            raise _too_large(name, f"reading it needed more than {XLSX_MEMORY_BYTES // (1024 * 1024):,} MB "
                                   "of memory, so it was stopped")
        if rc != 0 or not out.is_file() or out.stat().st_size > XLSX_MAX_RESULT_BYTES:
            _log_child_failure(name, rc, err)
            raise _failed(name)
        try:
            res = json.loads(out.read_text(encoding="utf-8"))
            if not res.get("ok"):
                code, why = res.get("code"), res.get("why", "")
            else:
                cols = pd.Index([_label_in(c) for c in res["columns"]])
                return pd.DataFrame(res["rows"], columns=cols, dtype=object)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("xlsx reader for %s returned an unusable result: %s", name, type(e).__name__)
            raise _failed(name)
    if code == "TOO_MANY_ROWS":
        raise ConnectorError("TOO_MANY_ROWS", f"{name} has more than {MAX_RECORDS:,} rows.",
                             "Split the file (for example by quarter).")
    if code == "UNREADABLE":
        raise ConnectorError("INVALID_INPUT", f"{name} could not be read as an Excel workbook.",
                             "Open it in Excel and save it as .xlsx again, or export it as CSV.")
    raise _too_large(name, why or "it holds more data than this server reads from one file")


def _log_child_failure(name: str, rc: Any, err: Path) -> None:
    try:
        tail = err.read_bytes()[-2000:].decode("utf-8", "replace").strip()
    except OSError:
        tail = ""
    log.warning("xlsx reader for %s stopped (exit %s). Last output:\n%s", name, rc, tail or "(none)")


def _label_out(v: Any) -> List[Any]:
    """A column label as JSON, keeping its type (a header cell can be a number or a date)."""
    if isinstance(v, bool):
        return ["b", v]
    if isinstance(v, int):
        return ["i", v]
    if isinstance(v, float):
        return ["f", repr(v)]
    if isinstance(v, datetime):
        return ["dt", v.isoformat()]
    if isinstance(v, date):
        return ["d", v.isoformat()]
    if isinstance(v, str):
        return ["s", v]
    return ["s", str(v)]  # any other header type arrives as its text


def _label_in(t: List[Any]) -> Any:
    kind, v = t
    return {"f": float, "dt": datetime.fromisoformat, "d": date.fromisoformat}.get(kind, lambda x: x)(v)


def _watch(limit: int, deadline_s: int, parent: int) -> None:
    """Exit when this process's peak resident memory passes `limit` (works where RLIMIT_AS is
    not enforced, macOS; checked every 20 ms, so one large allocation can overshoot), when the
    server that started it (pid `parent`) is gone, or when `deadline_s` has passed."""
    import resource
    scale = 1 if sys.platform == "darwin" else 1024  # ru_maxrss: bytes on macOS, KB on Linux
    end = time.monotonic() + deadline_s

    def run() -> None:
        while True:
            if os.getppid() != parent or time.monotonic() > end:
                os._exit(_EXIT_STOPPED)
            if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale > limit:
                os._exit(_EXIT_MEMORY)
            time.sleep(0.02)
    threading.Thread(target=run, daemon=True).start()


def _hard_limits(mem_limit: int, deadline_s: int) -> None:
    """Kernel-enforced limits, set after the imports so they guard the parse, not start-up.
    SIGALRM and SIGXCPU kill the process even when Python code cannot run."""
    import resource
    signal.alarm(deadline_s)
    resource.setrlimit(resource.RLIMIT_CPU, (deadline_s, deadline_s + 5))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))


def _xlsx_read_child(path: str) -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        return {"ok": False, "code": "UNREADABLE"}
    if len(infos) > XLSX_MAX_ZIP_ENTRIES:
        return {"ok": False, "code": "TOO_LARGE", "why": f"it holds more than {XLSX_MAX_ZIP_ENTRIES:,} parts"}
    if sum(i.file_size for i in infos) > XLSX_MAX_UNZIPPED_BYTES:
        return {"ok": False, "code": "TOO_LARGE",
                "why": f"it unzips to more than {XLSX_MAX_UNZIPPED_BYTES // (1024 * 1024)} MB"}
    try:
        df = pd.read_excel(path, dtype=str).fillna("")
    except MemoryError:
        raise
    except Exception:  # the workbook is malformed: say so, never crash the server
        return {"ok": False, "code": "UNREADABLE"}
    if len(df) > MAX_RECORDS:  # the same refusal canonicalise makes, before the rows cross to the server
        return {"ok": False, "code": "TOO_MANY_ROWS", "why": f"{len(df):,} rows"}
    if df.shape[1] > XLSX_MAX_COLUMNS:
        return {"ok": False, "code": "TOO_LARGE",
                "why": f"its first sheet has {df.shape[1]:,} columns, more than {XLSX_MAX_COLUMNS:,}"}
    if df.size > XLSX_MAX_CELLS:
        return {"ok": False, "code": "TOO_LARGE",
                "why": f"its first sheet has {len(df):,} rows x {df.shape[1]:,} columns, "
                       f"more than {XLSX_MAX_CELLS:,} cells"}
    rows = df.values.tolist()
    # One shared string can fill every cell: count what would be handed back, each string cut
    # to MAX_CELL_CHARS as canonicalise cuts it, before any copy or JSON is made.
    labels = [_label_out(c) for c in df.columns]
    total = sum(len(v) if len(v) < MAX_CELL_CHARS else MAX_CELL_CHARS
                for r in rows for v in r if isinstance(v, str))
    total += sum(len(str(c[1])) for c in labels)
    if total > XLSX_MAX_TEXT_CHARS:
        return {"ok": False, "code": "TOO_LARGE",
                "why": f"it holds more than {XLSX_MAX_TEXT_CHARS // (1024 * 1024)} MB of text"}
    cut: Dict[int, str] = {}  # by object: a shared string is one object, so it is cut once
    for r in rows:
        for j, v in enumerate(r):
            if isinstance(v, str) and len(v) > MAX_CELL_CHARS:
                r[j] = cut.get(id(v)) or cut.setdefault(id(v), v[:MAX_CELL_CHARS])
    return {"ok": True, "columns": labels, "rows": rows}


class _ResultTooLarge(Exception):
    pass


class _CappedWriter:
    """A file writer that stops at XLSX_MAX_RESULT_BYTES instead of filling the disk."""

    def __init__(self, f: Any) -> None:
        self.f, self.n = f, 0

    def write(self, s: str) -> None:
        self.n += len(s.encode("utf-8"))
        if self.n > XLSX_MAX_RESULT_BYTES:
            raise _ResultTooLarge()
        self.f.write(s)


def _write_result(res: Dict[str, Any], out: str) -> None:
    """Written to a .part file and renamed, so the server never reads half a result."""
    part = out + ".part"
    try:
        with open(part, "w", encoding="utf-8") as f:
            json.dump(res, _CappedWriter(f), ensure_ascii=False)
    except _ResultTooLarge:
        with open(part, "w", encoding="utf-8") as f:
            json.dump({"ok": False, "code": "TOO_LARGE",
                       "why": "it holds more data than this server reads from one file"}, f)
    os.replace(part, out)


def _xlsx_child(path: str, out: str, mem_limit: int, deadline_s: int, parent: int) -> None:
    """Entry point of the reading process. Writes one JSON result file; never pickles."""
    try:
        _watch(mem_limit, deadline_s, parent)
        _hard_limits(mem_limit, deadline_s)
    except (ImportError, AttributeError, ValueError, OSError):  # Windows: the parent's time limit applies
        pass
    try:
        _write_result(_xlsx_read_child(path), out)
    except MemoryError:  # RLIMIT_AS on Linux; the parent reports it as the memory cap
        os._exit(_EXIT_MEMORY)


def from_records(records: List[Dict[str, Any]], obj: str, label: str) -> Table:
    if not records:
        raise ConnectorError("NO_DATA", "No records were provided.", "Pass at least one record.")
    clean = []
    for r in records:
        if not isinstance(r, dict):
            raise ConnectorError("INVALID_INPUT", "Each record must be an object of field: value.",
                                     "Pass records as a list of objects, e.g. [{\"Domain\": \"acme.example\"}].")
        clean.append({str(k)[:120]: (v if v is None or isinstance(v, (str, int, float, bool)) else str(v))
                      for k, v in r.items()})
    df = pd.DataFrame(clean).replace({"": None})  # blank means missing, the same as in a file
    system = detect_system(df, label)
    return canonicalise(df, system, obj, f"{system} (records)", [])
