"""The .xlsx reader runs in a child process with a time limit and a memory cap.

Every workbook here is synthetic and built in tmp_path: no big file is committed.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import zipfile
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook
from openpyxl.styles import PatternFill
from pandas.testing import assert_frame_equal

from gohvio_connectors import files
from gohvio_connectors.base import ConnectorError

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      '<Default Extension="xml" ContentType="application/xml"/>'
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')


def raw_book(path: Path, sheet_data, extra=()) -> Path:
    """A minimal workbook whose sheet XML is written as given (an iterable of byte chunks)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CT)
        z.writestr("_rels/.rels", f'<?xml version="1.0"?><Relationships xmlns="{PR}"><Relationship Id="rId1" '
                                  f'Type="{R}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook xmlns="{NS}" xmlns:r="{R}"><sheets>'
                                      f'<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<?xml version="1.0"?><Relationships xmlns="{PR}"><Relationship '
                                                 f'Id="rId1" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        with z.open("xl/worksheets/sheet1.xml", "w") as f:
            f.write(f'<?xml version="1.0"?><worksheet xmlns="{NS}"><sheetData>'.encode())
            for chunk in sheet_data:
                f.write(chunk)
            f.write(b"</sheetData></worksheet>")
        for name, writer in extra:
            with z.open(name, "w") as f:
                writer(f)
    return path


HEADER = b'<row r="1"><c r="A1" t="inlineStr"><is><t>deal_id</t></is></c><c r="B1" t="inlineStr"><is><t>amount</t></is></c></row>'


def main_read(p: Path) -> pd.DataFrame:
    """What main did before the guard."""
    return pd.read_excel(p, dtype=str).fillna("")


def refused(p: Path, code: str = "TOO_MANY_ROWS") -> str:
    with pytest.raises(ConnectorError) as e:
        files.read_xlsx(p)
    assert e.value.code == code, e.value.message
    return e.value.message


@pytest.fixture
def procs(monkeypatch):
    """Record every reader process so a test can check it is gone afterwards."""
    seen = []
    real = subprocess.Popen

    def popen(*a, **kw):
        p = real(*a, **kw)
        p.kw = kw
        seen.append(p)
        return p
    monkeypatch.setattr(files.subprocess, "Popen", popen)
    return seen


def assert_gone(procs):
    assert procs, "no reader process was started"
    for p in procs:
        assert p.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(p.pid, 0)


# ------------------------------------------------------------------ same result as main

def test_same_dataframe_as_main(tmp_path, procs):
    wb = Workbook()
    ws = wb.active
    ws.append(["Record ID", "Company name", 2024, dt.datetime(2026, 1, 1), 1.5, "Company name"])
    for i in range(300):
        ws.append([i, f"Company {i}", None if i % 3 else i * 2.5, dt.datetime(2026, 1 + i % 12, 1),
                   True if i % 2 else "x", "dup"])
    p = tmp_path / "export.xlsx"
    wb.save(p)
    assert_frame_equal(files.read_xlsx(p), main_read(p))
    assert_gone(procs)


def test_first_sheet_only_even_when_the_second_is_bigger(tmp_path):
    wb = Workbook()
    a = wb.active
    a.append(["deal_id", "amount"])
    for i in range(50):
        a.append([i, i * 10])
    b = wb.create_sheet("log")
    for i in range(20_000):
        b.append([i, f"row {i}"])
    p = tmp_path / "two_sheets.xlsx"
    wb.save(p)
    got = files.read_xlsx(p)
    assert got.shape == (50, 2)
    assert_frame_equal(got, main_read(p))


def test_formatted_empty_rows_below_the_data(tmp_path):
    wb = Workbook()
    a = wb.active
    a.append(["deal_id", "amount"])
    for i in range(20):
        a.append([i, i])
    for r in range(22, 2000):
        for c in (1, 2):
            a.cell(row=r, column=c).fill = PatternFill("solid", fgColor="FFFF00")
    p = tmp_path / "formatted.xlsx"
    wb.save(p)
    assert_frame_equal(files.read_xlsx(p), main_read(p))


def test_read_file_still_returns_the_canonical_table(tmp_path):
    wb = Workbook()
    wb.active.append(["Opportunity ID", "Amount", "Stage"])
    wb.active.append(["006A", 100, "Closed Won"])
    p = tmp_path / "deals.xlsx"
    wb.save(p)
    t = files.read_file(str(p), "deal", [tmp_path])
    assert t.frame.loc[0, "amount"] == "100" and t.meta.loc[0, "source_id"] == "006A"


# ------------------------------------------------------------------ refusals

def test_unzipped_size_over_the_limit_is_refused_before_parsing(tmp_path):
    def zeros(f):
        block = b"\0" * (1 << 20)
        for _ in range(files.XLSX_MAX_UNZIPPED_BYTES // len(block) + 1):
            f.write(block)
    p = raw_book(tmp_path / "bomb.xlsx", [HEADER], extra=[("xl/media/pad.bin", zeros)])
    assert p.stat().st_size < 1_000_000
    assert "unzips to more than 200 MB" in refused(p)


def test_sheet_padded_to_16384_columns_is_refused(tmp_path):
    rows = [f'<row r="{n}"><c r="A{n}"><v>{n}</v></c><c r="XFD{n}"><v>1</v></c></row>'.encode() for n in range(2, 5)]
    p = raw_book(tmp_path / "wide.xlsx", [HEADER, *rows])
    assert "16,384 columns" in refused(p)


def test_more_rows_than_the_record_cap_is_refused(tmp_path):
    last = files.MAX_RECORDS + 10
    p = raw_book(tmp_path / "gap.xlsx", [HEADER, f'<row r="{last}"><c r="A{last}"><v>1</v></c></row>'.encode()])
    assert "more than 10,000 rows" in refused(p, "TOO_MANY_ROWS")


def test_not_a_workbook_is_refused_cleanly(tmp_path):
    p = tmp_path / "broken.xlsx"
    p.write_bytes(b"this is not a zip")
    msg = refused(p, "INVALID_INPUT")
    assert "could not be read as an Excel workbook." in msg and "BadZipFile" not in msg


def test_reader_is_killed_at_the_time_limit(tmp_path, procs, monkeypatch):
    wb = Workbook()
    wb.active.append(["deal_id"])
    p = tmp_path / "slow.xlsx"
    wb.save(p)
    monkeypatch.setattr(files, "XLSX_TIME_LIMIT_S", 0.05)  # less than the reader needs to start
    assert "longer than 0.05 seconds" in refused(p)
    assert_gone(procs)


def test_reader_is_stopped_at_the_memory_cap(tmp_path, procs, monkeypatch):
    # Cells without r= in a 16,384-cell header make openpyxl pad every following row to that width.
    wide = b'<row r="1">' + b'<c t="inlineStr"><is><t>h</t></is></c>' * 16384 + b"</row>"
    p = raw_book(tmp_path / "rless.xlsx", [wide, *([b"<row><c><v>1</v></c></row>"] * 10_000)])
    monkeypatch.setattr(files, "XLSX_MEMORY_BYTES", 600 * 1024 * 1024)
    assert "more than 600 MB of memory" in refused(p)
    assert_gone(procs)


# ------------------------------------------------------------------ shared strings (round 2)

def sst_book(path: Path, rows: int, cols: int, text: str, extra_strings=()) -> Path:
    """Every data cell points at shared string 0 (`text`); the file stays tiny however long it is."""
    strings = [text, *extra_strings]
    letters = [chr(65 + j) for j in range(cols)]
    head = b'<row r="1">' + b"".join(f'<c r="{c}1" t="inlineStr"><is><t>h{c}</t></is></c>'.encode()
                                     for c in letters) + b"</row>"

    def body():
        yield head
        for r in range(2, rows + 2):
            yield (f'<row r="{r}">' + "".join(f'<c r="{c}{r}" t="s"><v>{(r + j) % len(strings)}</v></c>'
                                              for j, c in enumerate(letters)) + "</row>").encode()

    def sst(f):
        f.write(f'<?xml version="1.0"?><sst xmlns="{NS}">'.encode())
        for t in strings:
            f.write(f"<si><t>{t}</t></si>".encode())
        f.write(b"</sst>")
    raw_book(path, body(), extra=[("xl/sharedStrings.xml", sst)])
    src = zipfile.ZipFile(path)
    items = {i.filename: src.read(i.filename) for i in src.infolist()}
    src.close()
    items["xl/_rels/workbook.xml.rels"] = items["xl/_rels/workbook.xml.rels"].replace(
        b"</Relationships>", f'<Relationship Id="rId2" Type="{R}/sharedStrings" Target="sharedStrings.xml"/>'
                             f"</Relationships>".encode())
    items["[Content_Types].xml"] = items["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
                     b'officedocument.spreadsheetml.sharedStrings+xml"/></Types>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in items.items():
            z.writestr(k, v)
    return path


def test_shared_string_cells_come_back_cut_to_the_cell_limit(tmp_path):
    # d442039 handed every cell back at full length: 1,000 cells x 32,000 characters.
    p = sst_book(tmp_path / "fan.xlsx", 200, 5, "A" * 32_000, extra_strings=["short", "B" * 2500])
    got = files.read_xlsx(p)
    assert got.shape == (200, 5)
    assert max(len(v) for v in got.to_numpy().ravel()) == files.MAX_CELL_CHARS
    assert set(got["hA"]) == {"A" * files.MAX_CELL_CHARS, "short", "B" * files.MAX_CELL_CHARS}


def test_the_cut_does_not_change_the_canonical_table(tmp_path):
    wb = Workbook()
    wb.active.append(["Record ID", "Company name", "Notes", "Domain"])
    for i in range(50):
        wb.active.append([f"r{i}", f"Co {i}", ("x" * (1990 + i)) if i % 2 else "short", f"co{i}.example"])
    p = tmp_path / "long.xlsx"
    wb.save(p)
    t = files.read_file(str(p), "account", [tmp_path])
    want = files.canonicalise(main_read(p).replace({"": None}), t.system, "account", t.name, [], system_is_file=True)
    assert_frame_equal(t.frame, want.frame)
    assert_frame_equal(t.meta, want.meta)


def test_shared_string_fan_out_is_refused_before_anything_is_written(tmp_path):
    # 10,000 x 3 cells of one 32,000-character string: 60 MB of text even after the cut.
    p = sst_book(tmp_path / "fan_big.xlsx", 10_000, 3, "A" * 32_000)
    assert p.stat().st_size < 1_000_000
    t = time.monotonic()
    assert "more than 50 MB of text" in refused(p)
    assert time.monotonic() - t < 45


def test_result_writer_stops_at_the_byte_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "XLSX_MAX_RESULT_BYTES", 10_000)
    out = tmp_path / "result.json"
    files._write_result({"ok": True, "columns": [["s", "a"]], "rows": [["x" * 100]] * 1000}, str(out))
    assert json.loads(out.read_text())["code"] == "TOO_LARGE"
    assert out.stat().st_size < 200 and not (tmp_path / "result.json.part").exists()


def child_script(monkeypatch, code: str) -> None:
    monkeypatch.setattr(files, "_CHILD_CODE", textwrap.dedent(code))


def test_unparseable_result_is_a_clean_error(tmp_path, monkeypatch):
    child_script(monkeypatch, """
        import sys
        open(sys.argv[3], "w").write('{"ok": true, "rows": [[')
    """)
    p = tmp_path / "x.xlsx"
    p.write_bytes(b"PK")
    msg = refused(p, "INVALID_INPUT")
    assert "stopped unexpectedly" in msg and "rows" not in msg and "JSON" not in msg


def test_result_is_ignored_after_a_bad_exit_and_stderr_goes_to_the_log(tmp_path, monkeypatch, caplog):
    child_script(monkeypatch, """
        import sys
        open(sys.argv[3], "w").write('{"ok": true, "columns": [], "rows": []}')
        sys.stderr.write("boom: the last thing the reader said")
        sys.exit(3)
    """)
    p = tmp_path / "x.xlsx"
    p.write_bytes(b"PK")
    with caplog.at_level(logging.WARNING, logger="gohvio_connectors.files"):
        msg = refused(p, "INVALID_INPUT")
    assert "stopped unexpectedly" in msg and "unused rows" not in msg
    assert "boom: the last thing the reader said" in caplog.text


def test_reader_gets_no_secrets_in_its_environment(tmp_path, procs, monkeypatch):
    for k in ("HUBSPOT_ACCESS_TOKEN", "SALESFORCE_CLIENT_SECRET", "GOHVIO_OWNER_KEY", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "secret-value")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    wb = Workbook()
    wb.active.append(["deal_id"])
    wb.active.append([1])
    p = tmp_path / "env.xlsx"
    wb.save(p)
    files.read_xlsx(p)
    env = procs[0].kw["env"]
    assert "secret-value" not in env.values()
    assert set(env) <= set(files._CHILD_ENV_KEYS) | {"LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LC_NUMERIC",
                                                     "LC_COLLATE", "LC_MONETARY", "LC_TIME",
                                                     "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                                                     "MKL_NUM_THREADS", "PYTHONDONTWRITEBYTECODE"}
    assert env["LC_ALL"] == "C.UTF-8"


def test_third_reader_is_refused_at_once_with_busy(tmp_path, monkeypatch):
    sem = threading.BoundedSemaphore(2)
    monkeypatch.setattr(files, "_READERS", sem)
    sem.acquire()
    sem.acquire()
    p = tmp_path / "x.xlsx"
    p.write_bytes(b"PK")
    t = time.monotonic()
    msg = refused(p, "BUSY")
    assert time.monotonic() - t < 0.1
    assert "still working on 2 other spreadsheets" in msg and "Nothing was changed" in msg
    sem.release()
    sem.release()


def test_at_most_two_readers_run_at_once(tmp_path, monkeypatch):
    live, peak, lock = [], [0], threading.Lock()
    real = subprocess.Popen

    def popen(*a, **kw):
        p = real(*a, **kw)
        with lock:
            live.append(p)
            peak[0] = max(peak[0], sum(q.poll() is None for q in live))
        return p
    monkeypatch.setattr(files.subprocess, "Popen", popen)
    wb = Workbook()
    wb.active.append(["deal_id"])
    wb.active.append([1])
    p = tmp_path / "x.xlsx"
    wb.save(p)
    busy, read = [], []

    def one() -> None:
        try:
            read.append(files.read_xlsx(p))
        except ConnectorError as e:
            busy.append(e.code)
    ts = [threading.Thread(target=one) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert peak[0] <= 2 and len(live) == len(read) >= 1
    assert len(read) + len(busy) == 5 and set(busy) <= {"BUSY"}


def slow_book(path: Path) -> Path:
    """A workbook that takes the reader several seconds."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    ws.append([f"c{j}" for j in range(200)])
    for i in range(8_000):
        ws.append([f"r{i}c{j}" for j in range(200)])
    wb.save(path)
    return path


def readers_for(path: Path):
    out = subprocess.run(["ps", "-axwwo", "pid=,command="], capture_output=True, text=True).stdout
    return [int(line.split()[0]) for line in out.splitlines() if str(path) in line and "_xlsx_child" in line]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process control")
def test_reader_stops_when_the_server_is_killed(tmp_path):
    p = slow_book(tmp_path / "slow.xlsx")
    server = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import threading, time
        from pathlib import Path
        from gohvio_connectors import files
        threading.Thread(target=files.read_xlsx, args=(Path({str(p)!r}),), daemon=True).start()
        time.sleep(600)
    """)])
    end = time.monotonic() + 20
    while not readers_for(p) and time.monotonic() < end:
        time.sleep(0.1)
    assert readers_for(p), "the reader never started"
    time.sleep(1.5)  # past the reader's imports
    server.send_signal(signal.SIGKILL)
    server.wait()
    gone = time.monotonic()
    while readers_for(p) and time.monotonic() - gone < files.XLSX_TIME_LIMIT_S + 10:
        time.sleep(0.1)
    assert not readers_for(p)
    assert time.monotonic() - gone < 2  # the watcher sees the server gone within 20 ms; the read needs longer


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process control")
def test_reader_stops_itself_at_its_own_deadline(tmp_path):
    p = slow_book(tmp_path / "slow.xlsx")
    out = tmp_path / "result.json"
    src = str(Path(files.__file__).resolve().parents[1])
    t = time.monotonic()
    r = subprocess.run([sys.executable, "-c", files._CHILD_CODE, src, str(p), str(out),
                        str(files.XLSX_MEMORY_BYTES), "2", str(os.getpid())], timeout=60)
    assert time.monotonic() - t < 15
    assert r.returncode == -signal.SIGALRM and not out.exists()


def test_normal_10000_by_300_export_reads_under_the_real_memory_cap(tmp_path, procs):
    """Under the real XLSX_MEMORY_BYTES (on Linux also RLIMIT_AS) and the real time limit."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    ws.append([f"col_{j}" for j in range(300)])
    for i in range(files.MAX_RECORDS):
        ws.append([f"r{i}c{j}" if j % 3 else i * 1.5 for j in range(300)])
    p = tmp_path / "big.xlsx"
    wb.save(p)
    got = files.read_xlsx(p)
    assert got.shape == (files.MAX_RECORDS, 300)
    assert got.iloc[-1, 1] == f"r{files.MAX_RECORDS - 1}c1"
    assert_gone(procs)
