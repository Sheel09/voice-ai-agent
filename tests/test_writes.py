"""Write tools and safe writes, against a temporary copy of the workbook.
Today is fixed to Saturday 2026-12-19; the first clinic day is Monday 2026-12-21."""
import json
import os
import threading
from datetime import date, datetime

import pytest
from openpyxl import load_workbook

import make_data
from kit import sheets, tools

TODAY = date(2026, 12, 19)
NOW = datetime(2026, 12, 19, 15, 45, 7)


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def call(name, caller="", **args):
    return json.loads(json.dumps(tools.run_tool(name, json.dumps(args), today=TODAY, caller=caller, now=NOW)))


def book(name="Rohan Patel", service="children", day="2026-12-22", time="09:30", **kw):
    return call("book_appointment", patient_name=name, service=service, date=day, time=time, **kw)


def appointments():
    return sheets.load_sheet("appointments")


def slot(doctor_id, day, time):
    (row,) = sheets.find_rows("slots", doctor_id=doctor_id, date=day, time=time)
    return row


def booked_count():
    return len(sheets.find_rows("slots", status="booked"))


def first_free(doctor="doc_mehta", day="2026-12-22"):
    return sorted(r["time"] for r in sheets.find_rows("slots", doctor_id=doctor, date=day, status="free"))[0]


# ---------- booking ----------

def test_booking_appends_one_row_and_flips_one_slot(workbook):
    time = first_free()
    rows_before, booked_before = len(appointments()), booked_count()
    result = book(time=time, caller="9000000003")
    assert result == {"status": "success", "simulation": True, "already_booked": False, "confirmation_code": "BK303",
                      "doctor_name": "Dr. Kabir Mehta", "date": "2026-12-22", "time": time}
    assert len(appointments()) == rows_before + 1
    assert booked_count() == booked_before + 1
    assert slot("doc_mehta", "2026-12-22", time)["status"] == "booked"
    assert appointments()[-1] == {"code": "BK303", "patient_name": "Rohan Patel", "phone": "9000000003",
                                  "doctor_id": "doc_mehta", "date": "2026-12-22", "time": time,
                                  "status": "confirmed", "created_at": "2026-12-19 15:45:07"}


def test_phone_is_empty_when_the_caller_is_unknown(workbook):
    book(time=first_free())
    assert appointments()[-1]["phone"] == ""


def test_codes_continue_after_the_highest_existing_code(workbook):
    sheets.append_row("appointments", {"code": "BK399", "patient_name": "X Y", "status": "cancelled"})
    assert book(time=first_free())["confirmation_code"] == "BK400"


def test_double_booking_is_refused_with_alternatives(workbook):
    time = first_free()
    assert book(time=time)["status"] == "success"
    rows, booked = len(appointments()), booked_count()
    result = book(name="Meera Nair", time=time)
    assert result["status"] == "slot_unavailable" and result["simulation"] is True
    assert 1 <= len(result["alternatives"]) <= 3
    assert all(slot("doc_mehta", a["date"], a["time"])["status"] == "free" for a in result["alternatives"])
    assert (a := result["alternatives"][0])["date"] == "2026-12-22" and a["time"] != time  # same day is nearest
    assert (len(appointments()), booked_count()) == (rows, booked)


def test_raos_ten_oclock_demo_slot_is_unavailable(workbook):
    result = book(service="Dr. Rao", day="2026-12-22", time="10:00")
    assert result["status"] == "slot_unavailable" and result["alternatives"]


def test_repeating_the_same_booking_returns_the_same_code(workbook):
    time = first_free()
    first = book(time=time)
    rows, booked = len(appointments()), booked_count()
    again = book(name="rohan  PATEL", time=time)
    assert again["status"] == "success" and again["already_booked"] is True
    assert again["confirmation_code"] == first["confirmation_code"]
    assert (len(appointments()), booked_count()) == (rows, booked)


def test_rebooking_after_a_cancel_gets_a_new_code(workbook):
    time = first_free()
    first = book(time=time)
    call("cancel_appointment", confirmation_code=first["confirmation_code"])
    second = book(time=time)
    assert second["status"] == "success" and second["already_booked"] is False
    assert second["confirmation_code"] != first["confirmation_code"]


@pytest.mark.parametrize("changes, text", [
    ({"name": "A"}, "name"), ({"name": "Rohan 9000000003"}, "name"), ({"name": ""}, "name"),
    ({"service": "cardiologist"}, "don't know"),
    ({"day": "2026-12-27"}, "Sundays"), ({"day": "2026-12-18"}, "past"), ({"day": "2027-01-03"}, "14 days"),
    ({"day": "someday"}, "date"), ({"time": "25:00"}, "time"), ({"time": "noonish"}, "time"),
    ({"time": "08:00"}, "no slot"), ({"time": "09:15"}, "no slot"),
])
def test_invalid_requests_write_nothing(workbook, changes, text):
    before = workbook.read_bytes()
    result = book(**{"time": "09:30", **changes})
    assert result["status"] == "invalid_request" and text in result["message"]
    assert workbook.read_bytes() == before


def test_times_can_be_said_in_12_hour_form(workbook):
    free = first_free(day="2026-12-22")  # make sure we pick a genuinely free afternoon time
    hour = int(free[:2])
    spoken = f"{hour % 12 or 12}:{free[3:]} {'pm' if hour >= 12 else 'am'}"
    assert book(time=spoken)["time"] == free


def test_parse_time():
    cases = {"14:30": "14:30", "9:05": "09:05", "2 pm": "14:00", "2:30 PM": "14:30", "12 am": "00:00",
             "12:00 pm": "12:00", "13:61": None, "0 pm": None, "later": None}
    assert {text: tools.parse_time(text) for text in cases} == cases


def test_concurrent_bookings_of_one_slot_make_exactly_one(workbook):
    time = first_free()
    rows = len(appointments())
    results = []

    def attempt(n):  # eight DIFFERENT people all want the same slot
        results.append(book(name=f"Person{'abcdefgh'[n]} Smith", time=time)["status"])

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("success") == 1 and results.count("slot_unavailable") == 7
    assert len(appointments()) == rows + 1


# ---------- reschedule ----------

def test_reschedule_moves_the_slot(workbook):
    target = first_free("doc_rao", "2026-12-22")
    result = call("reschedule_appointment", confirmation_code="bk-301", new_date="2026-12-22", new_time=target)
    assert result["status"] == "success" and result["already_at_that_time"] is False
    assert (result["previous_date"], result["previous_time"]) == ("2026-12-21", "11:00")
    assert slot("doc_rao", "2026-12-21", "11:00")["status"] == "free"
    assert slot("doc_rao", "2026-12-22", target)["status"] == "booked"
    row = sheets.get_row("appointments", "code", "BK301")
    assert (row["date"], row["time"], row["status"]) == ("2026-12-22", target, "confirmed")
    assert len(appointments()) == 2  # moved, not duplicated


def test_repeating_a_reschedule_changes_nothing(workbook):
    target = first_free("doc_rao", "2026-12-22")
    call("reschedule_appointment", confirmation_code="BK301", new_date="2026-12-22", new_time=target)
    before = workbook.read_bytes()
    again = call("reschedule_appointment", confirmation_code="BK301", new_date="2026-12-22", new_time=target)
    assert again["status"] == "success" and again["already_at_that_time"] is True
    assert workbook.read_bytes() == before


def test_reschedule_to_a_taken_slot_is_unavailable(workbook):
    result = call("reschedule_appointment", confirmation_code="BK301", new_date="2026-12-22", new_time="10:00")  # Rao 10:00
    assert result["status"] == "slot_unavailable" and result["alternatives"]
    assert slot("doc_rao", "2026-12-21", "11:00")["status"] == "booked"  # the old slot is untouched


def test_reschedule_errors(workbook):
    ok = dict(new_date="2026-12-22", new_time="09:30")
    assert call("reschedule_appointment", confirmation_code="BK999", **ok)["status"] == "not_found"
    assert call("reschedule_appointment", confirmation_code="BK301", new_date="2026-12-27", new_time="09:30")["status"] == "invalid_request"
    call("cancel_appointment", confirmation_code="BK301")
    assert call("reschedule_appointment", confirmation_code="BK301", **ok)["status"] == "already_cancelled"


# ---------- cancel ----------

def test_cancel_frees_the_slot(workbook):
    result = call("cancel_appointment", confirmation_code="BK302")
    assert result == {"status": "success", "simulation": True, "confirmation_code": "BK302",
                      "appointment_status": "cancelled", "doctor_name": "Dr. Sana Iyer",
                      "date": "2026-12-21", "time": "14:00"}
    assert slot("doc_iyer", "2026-12-21", "14:00")["status"] == "free"
    assert call("check_appointment", confirmation_code="BK302")["appointment_status"] == "cancelled"
    free = tools.run_tool("check_availability", json.dumps({"doctor_or_service": "skin", "date": "2026-12-21"}), today=TODAY)
    assert free["status"] == "success"  # and the freed 14:00 slot is genuinely free again:
    assert slot("doc_iyer", "2026-12-21", "14:00")["status"] == "free"
    assert len(appointments()) == 2  # history is kept


def test_cancelling_twice_is_already_cancelled(workbook):
    call("cancel_appointment", confirmation_code="BK302")
    before = workbook.read_bytes()
    again = call("cancel_appointment", confirmation_code="BK302")
    assert again["status"] == "already_cancelled" and again["simulation"] is True
    assert workbook.read_bytes() == before


def test_cancel_unknown_or_blank_code(workbook):
    assert call("cancel_appointment", confirmation_code="BK999")["status"] == "not_found"
    assert call("cancel_appointment", confirmation_code="")["status"] == "invalid_request"


# ---------- safe writes ----------

def test_locked_workbook_gives_an_error_and_writes_nothing(workbook, monkeypatch):
    def locked(*args, **kwargs):
        raise PermissionError("file is open in Excel")
    monkeypatch.setattr(sheets.os, "replace", locked)
    before = workbook.read_bytes()
    result = book(time=first_free())
    assert result["status"] == "error" and result["reason"] == "workbook_locked" and result["simulation"] is True
    assert "nothing was changed" in result["message"]
    assert workbook.read_bytes() == before
    assert os.listdir(workbook.parent) == ["clinic.xlsx"]  # temp file cleaned up


def test_workbook_that_cannot_be_opened_for_writing_is_locked(workbook, monkeypatch):
    def locked(*args, **kwargs):
        raise PermissionError("sharing violation")
    monkeypatch.setattr(sheets, "load_workbook", locked)
    with pytest.raises(sheets.WorkbookLocked, match="Excel"):
        sheets.append_row("calls", {"call_id": "c1"})


def test_lock_is_released_after_a_failure(workbook, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(sheets.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError()))
        assert book(time=first_free())["status"] == "error"
    assert book(time=first_free())["status"] == "success"  # a stuck lock would hang or fail here


def test_atomic_write_leaves_no_temp_file(workbook):
    book(time=first_free())
    assert os.listdir(workbook.parent) == ["clinic.xlsx"]


def test_crash_while_saving_keeps_the_original(workbook, monkeypatch):
    from openpyxl import Workbook

    def crash(self, filename):
        open(filename, "wb").write(b"half a file")  # a partial temp file, then the crash
        raise OSError("disk full")
    monkeypatch.setattr(Workbook, "save", crash)
    before = workbook.read_bytes()
    assert book(time=first_free())["status"] == "error"
    assert workbook.read_bytes() == before
    assert os.listdir(workbook.parent) == ["clinic.xlsx"]
    monkeypatch.undo()
    assert load_workbook(workbook).sheetnames[0] == "doctors"  # still a valid workbook


def test_errors_inside_a_transaction_save_nothing(workbook):
    before = workbook.read_bytes()
    with pytest.raises(RuntimeError):
        with sheets.transaction() as tx:
            tx.append_row("calls", {"call_id": "c1"})
            raise RuntimeError("boom")
    assert workbook.read_bytes() == before


def test_a_transaction_that_changes_nothing_does_not_rewrite_the_file(workbook):
    before = workbook.stat().st_mtime_ns
    with sheets.transaction() as tx:
        tx.find_rows("slots", status="free")
    assert workbook.stat().st_mtime_ns == before


def test_append_and_update_row_helpers(workbook):
    sheets.append_row("calls", {"call_id": "c1", "intent": "booking"})
    assert sheets.get_row("calls", "call_id", "c1")["intent"] == "booking"
    sheets.update_row("calls", "call_id", "c1", {"outcome": "booked"})
    assert sheets.get_row("calls", "call_id", "c1")["outcome"] == "booked"


def test_typos_in_column_names_fail_loudly(workbook):
    with pytest.raises(sheets.DataError, match="no column"):
        sheets.append_row("calls", {"call_idd": "c1"})
    with pytest.raises(sheets.DataError, match="no column"):
        sheets.update_row("calls", "call_id", "x", {"nope": 1})
    with pytest.raises(sheets.DataError, match="no row"):
        sheets.update_row("calls", "call_id", "missing", {"outcome": "x"})


def test_styles_and_widths_survive_a_write(workbook):
    book(time=first_free())
    ws = load_workbook(workbook)["appointments"]
    assert ws["A1"].font.bold and ws.freeze_panes == "A2" and ws.column_dimensions["B"].width > 10
