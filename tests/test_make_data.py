"""Tests for the seeded workbook. They build the workbook in memory with a fixed date."""
from datetime import date

import pytest

import make_data
from kit import selftest

# A Saturday, so "tomorrow" is a Sunday: the tricky case.
TODAY = date(2026, 12, 19)


@pytest.fixture(scope="module")
def wb():
    return make_data.build_workbook(TODAY)


def rows(wb, sheet):
    return [dict(zip(make_data.SHEETS[sheet], r)) for r in wb[sheet].iter_rows(min_row=2, values_only=True)]


def test_all_sheets_and_headers(wb):
    assert wb.sheetnames == list(make_data.SHEETS)
    for name, headers in make_data.SHEETS.items():
        assert [c.value for c in wb[name][1]] == headers
        assert wb[name][1][0].font.bold and wb[name].freeze_panes == "A2"


def test_no_sunday_slots_and_14_day_window(wb):
    dates = {date.fromisoformat(s["date"]) for s in rows(wb, "slots")}
    assert all(d.weekday() != 6 for d in dates)
    assert min(dates) > TODAY and (max(dates) - TODAY).days <= 14


def test_slot_grid_is_30_minutes_from_0900_to_1630(wb):
    times = sorted({s["time"] for s in rows(wb, "slots")})
    assert times[0] == "09:00" and times[-1] == "16:30" and len(times) == 16


def test_about_a_quarter_booked(wb):
    slots = rows(wb, "slots")
    share = sum(s["status"] == "booked" for s in slots) / len(slots)
    assert 0.24 <= share <= 0.28


def test_rao_1000_always_booked(wb):
    rao_10 = [s for s in rows(wb, "slots") if s["doctor_id"] == "doc_rao" and s["time"] == "10:00"]
    assert rao_10 and all(s["status"] == "booked" for s in rao_10)


def test_seed_appointments_occupy_their_slots(wb):
    appointments = rows(wb, "appointments")
    assert [a["code"] for a in appointments] == ["BK301", "BK302"]
    booked = {(s["doctor_id"], s["date"], s["time"]) for s in rows(wb, "slots") if s["status"] == "booked"}
    for a in appointments:
        assert (a["doctor_id"], a["date"], a["time"]) in booked
        assert date.fromisoformat(a["date"]).weekday() != 6  # never a Sunday


def test_customers_are_fictional_numbers(wb):
    assert [c["phone"] for c in rows(wb, "customers")] == ["9000000001", "9000000002", "9000000003"]


def test_deterministic():
    assert rows(make_data.build_workbook(TODAY), "slots") == rows(make_data.build_workbook(TODAY), "slots")


def test_overwrite_guard_detects_extra_calls(tmp_path):
    path = tmp_path / "clinic.xlsx"
    wb = make_data.build_workbook(TODAY)
    wb.save(path)
    assert make_data.count_user_data(path) == {}
    wb["calls"].append(["c1"])
    wb.save(path)
    assert make_data.count_user_data(path) == {"calls": 1}


def test_selftest_reports_missing_key(monkeypatch):
    monkeypatch.setattr(selftest, "load_api_key", lambda: "")
    status, message, fix = selftest.check_api_key()
    assert status == "FAIL" and ".env" in fix


def test_selftest_never_prints_key(monkeypatch, capsys):
    monkeypatch.setattr(selftest, "load_api_key", lambda: "SECRET-KEY-123")
    selftest.check_api_key()
    assert "SECRET-KEY-123" not in capsys.readouterr().out
    assert "SECRET-KEY-123" not in selftest.check_api_key()[1]
