"""Tests for the Excel data layer, using a temporary copy of the workbook."""
from datetime import date

import pytest
from openpyxl import load_workbook

import make_data
from kit import sheets

TODAY = date(2026, 12, 19)


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def test_load_sheet_returns_dict_rows(workbook):
    doctors = sheets.load_sheet("doctors")
    assert doctors[0] == {"doctor_id": "doc_rao", "name": "Dr. Anita Rao", "specialty": "General Medicine"}
    assert len(doctors) == 3


def test_find_rows_and_get_row(workbook):
    assert len(sheets.find_rows("slots", doctor_id="doc_rao", date="2026-12-21")) == 16
    assert sheets.get_row("appointments", "code", "BK301")["patient_name"] == "Aarav Shah"
    assert sheets.get_row("appointments", "code", "NOPE") is None


def test_reading_does_not_modify_the_file(workbook):
    before = (workbook.read_bytes(), workbook.stat().st_mtime_ns)
    sheets.load_sheet("slots")
    sheets.find_rows("appointments", code="BK301")
    assert (workbook.read_bytes(), workbook.stat().st_mtime_ns) == before


def test_missing_file_explains_the_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(sheets, "DATA_FILE", tmp_path / "nope.xlsx")
    with pytest.raises(sheets.DataError, match="python make_data.py"):
        sheets.load_sheet("doctors")


def test_missing_sheet_explains_the_fix(workbook):
    with pytest.raises(sheets.DataError, match="Sheet 'ghosts' is missing.*make_data"):
        sheets.load_sheet("ghosts")


def test_missing_column_explains_the_fix(workbook):
    with pytest.raises(sheets.DataError, match="no column 'colour'.*make_data"):
        sheets.find_rows("doctors", colour="red")


def test_corrupt_file_is_a_data_error(tmp_path, monkeypatch):
    bad = tmp_path / "clinic.xlsx"
    bad.write_text("not a workbook")
    monkeypatch.setattr(sheets, "DATA_FILE", bad)
    with pytest.raises(sheets.DataError, match="could not be opened"):
        sheets.load_sheet("doctors")


def test_excel_dates_and_times_become_plain_strings(workbook):
    wb = load_workbook(workbook)
    wb["slots"]["C2"] = date(2026, 12, 21)  # someone retyped a date in Excel
    wb.save(workbook)
    assert sheets.load_sheet("slots")[0]["date"] == "2026-12-21"
