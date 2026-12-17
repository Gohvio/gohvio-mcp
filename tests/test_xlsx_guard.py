"""The .xlsx reader runs in a child process with a time limit and a memory cap.

Every workbook here is synthetic and built in tmp_path: no big file is committed.
"""
from __future__ import annotations

import datetime as dt
import os
import subprocess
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


def refused(p: Path, code: str = "INVALID_INPUT") -> str:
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
    assert "could not be read as an Excel workbook" in refused(p)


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
