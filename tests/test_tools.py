"""Tool handler tests. Today is fixed to Saturday 2026-12-19, so 'tomorrow' is a Sunday."""
import json
from datetime import date

import pytest
from openpyxl import load_workbook

import make_data
from kit import sheets, tools

TODAY = date(2026, 12, 19)


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def call(name, **args):
    return json.loads(json.dumps(tools.run_tool(name, json.dumps(args), today=TODAY)))


def availability(doctor, day):
    return call("check_availability", doctor_or_service=doctor, date=day)


# ---------- definitions ----------

def test_definitions_use_the_agreed_format():
    for tool in tools.TOOLS:
        keys = ["name", "description", "parameters", "initial_agent_filler",
                "agent_filler_max_count", "agent_filler_interval_ms"]
        if tool["name"] in ("book_appointment", "reschedule_appointment", "cancel_appointment", "save_call_summary",
                         "log_call_outcome", "transfer_to_human"):
            keys.insert(3, "defer_until_eot")  # irreversible writes wait for end of turn
            assert tool["defer_until_eot"] is True
        assert list(tool) == keys
        assert tool["description"].startswith("Call this to ")
        assert tool["parameters"]["type"] == "object"
        assert set(tool["parameters"]["required"]) <= set(tool["parameters"]["properties"])
        assert (tool["initial_agent_filler"], tool["agent_filler_max_count"],
                tool["agent_filler_interval_ms"]) == (False, 3, 5000)
        assert "endpoint" not in tool  # client-side function


def test_definitions_for_settings_drop_the_filler_fields_unless_asked():
    for tool in tools.tool_definitions():
        assert not any(k in tool for k in ("initial_agent_filler", "agent_filler_max_count", "agent_filler_interval_ms"))
    assert all("agent_filler_max_count" in tool for tool in tools.tool_definitions(filler=True))


def test_definitions_are_copies():
    tools.tool_definitions()[0]["name"] = "changed"
    assert tools.TOOLS[0]["name"] == "check_availability"


# ---------- check_availability ----------

def test_success_returns_up_to_five_free_times_nearest_first(workbook):
    result = availability("Dr. Rao", "2026-12-21")
    assert result["status"] == "success" and result["simulation"] is True
    assert result["doctor_name"] == "Dr. Anita Rao" and result["date"] == "2026-12-21"
    assert result["free_times"] == ["09:30", "10:30", "11:30", "12:00", "12:30"]


def test_raos_ten_oclock_is_never_offered(workbook):
    for day in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-26"):
        assert "10:00" not in availability("rao", day).get("free_times", [])


def test_booked_seed_slot_is_not_offered(workbook):
    assert "11:00" not in availability("rao", "2026-12-21")["free_times"]  # BK301


@pytest.mark.parametrize("said, name", [
    ("General", "Dr. Anita Rao"), ("general medicine", "Dr. Anita Rao"), ("rao", "Dr. Anita Rao"),
    ("children", "Dr. Kabir Mehta"), ("paediatrics", "Dr. Kabir Mehta"), ("Dr Mehta", "Dr. Kabir Mehta"),
    ("skin", "Dr. Sana Iyer"), ("Dermatology", "Dr. Sana Iyer"), ("Dr. Iyer", "Dr. Sana Iyer"),
])
def test_doctor_names_and_services_are_resolved(workbook, said, name):
    assert availability(said, "2026-12-22")["doctor_name"] == name


@pytest.mark.parametrize("said, expected", [
    ("2026-12-21", "2026-12-21"), ("Monday", "2026-12-21"), ("monday", "2026-12-21"), ("next Monday", "2026-12-21"),
    ("day after tomorrow", "2026-12-21"), ("21 December", "2026-12-21"), ("21st December", "2026-12-21"),
    ("December 21", "2026-12-21"), ("Dec 21st", "2026-12-21"), ("21 December 2026", "2026-12-21"),
    ("the 22nd", "2026-12-22"), ("Friday", "2026-12-25"),
])
def test_date_formats(workbook, said, expected):
    assert availability("rao", said)["date"] == expected


def test_tomorrow_is_a_sunday_today(workbook):
    result = availability("rao", "tomorrow")
    assert result["status"] == "invalid_request" and "Sunday" in result["message"]


def test_date_without_year_rolls_into_next_year():
    assert tools.parse_date("3 January", TODAY) == date(2027, 1, 3)
    assert tools.parse_date("31 February", TODAY) is None


def test_sunday_is_invalid(workbook):
    result = availability("rao", "2026-12-27")
    assert result["status"] == "invalid_request" and "closed on Sundays" in result["message"]


def test_past_date_is_invalid(workbook):
    result = availability("rao", "2026-12-18")
    assert result["status"] == "invalid_request" and "past" in result["message"]


def test_more_than_14_days_ahead_is_invalid(workbook):
    assert availability("rao", "2026-12-25")["status"] == "success"
    assert availability("rao", "2027-01-02")["status"] == "success"  # exactly 14 days ahead
    result = availability("rao", "2027-01-03")
    assert result["status"] == "invalid_request" and "14 days" in result["message"]


def test_unreadable_date_is_invalid(workbook):
    result = availability("rao", "whenever")
    assert result["status"] == "invalid_request" and "2026-12-21" in result["message"]


def test_unknown_doctor_lists_the_real_ones(workbook):
    result = availability("cardiologist", "2026-12-21")
    assert result["status"] == "invalid_request" and "Dr. Sana Iyer" in result["message"]


def test_two_doctors_in_one_request_is_ambiguous(workbook):
    assert availability("general or skin", "2026-12-21")["status"] == "invalid_request"


def test_no_availability_suggests_next_day(workbook):
    wb = load_workbook(workbook)
    for row in wb["slots"].iter_rows(min_row=2):
        if row[1].value == "doc_mehta" and row[2].value == "2026-12-22":
            row[4].value = "booked"
    wb.save(workbook)
    result = availability("children", "2026-12-22")
    assert result["status"] == "no_availability" and result["simulation"] is True
    assert result["next_available_date"] == "2026-12-23" and result["next_available_day"] == "Wednesday"
    assert "free_times" not in result


def test_empty_schedule_is_no_availability_not_a_crash(workbook):
    wb = load_workbook(workbook)
    wb["slots"].delete_rows(2, wb["slots"].max_row)
    wb.save(workbook)
    result = availability("rao", "2026-12-21")
    assert result["status"] == "no_availability" and result["next_available_date"] is None


# ---------- check_appointment ----------

@pytest.mark.parametrize("code", ["BK301", "bk301", " bk 301 ", "BK-301", "b.k-3 0 1"])
def test_code_is_normalised(workbook, code):
    result = call("check_appointment", confirmation_code=code)
    assert result["status"] == "success" and result["confirmation_code"] == "BK301"


def test_success_details_and_privacy(workbook):
    result = call("check_appointment", confirmation_code="BK302")
    assert result == {"status": "success", "simulation": True, "confirmation_code": "BK302",
                      "patient_first_name": "Meera", "doctor_name": "Dr. Sana Iyer",
                      "date": "2026-12-21", "time": "14:00", "appointment_status": "confirmed"}
    text = json.dumps(call("check_appointment", confirmation_code="BK301"))
    assert "9000000001" not in text and "Shah" not in text


def test_unknown_code_is_not_found(workbook):
    result = call("check_appointment", confirmation_code="BK999")
    assert result["status"] == "not_found" and result["simulation"] is True


def test_blank_code_is_invalid(workbook):
    assert call("check_appointment", confirmation_code=" - ")["status"] == "invalid_request"


# ---------- run_tool safety ----------

def test_every_result_has_status_and_simulation_flag(workbook):
    for result in (availability("rao", "2026-12-21"), availability("x", "y"),
                   call("check_appointment", confirmation_code="BK301"), call("nope")):
        assert "status" in result and result["simulation"] is True


def test_unknown_tool_is_an_error(workbook):
    assert call("book_everything")["status"] == "error"


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", "42"])
def test_malformed_arguments_are_an_invalid_request_not_a_crash(workbook, arguments):
    result = tools.run_tool("check_availability", arguments, today=TODAY)
    assert result["status"] == "invalid_request" and result["reason"] == "bad_arguments"


def test_empty_arguments_are_an_invalid_request(workbook):
    assert tools.run_tool("check_availability", "", today=TODAY)["status"] == "invalid_request"


def test_missing_workbook_is_an_error_result(tmp_path, monkeypatch):
    monkeypatch.setattr(sheets, "DATA_FILE", tmp_path / "gone.xlsx")
    result = call("check_appointment", confirmation_code="BK301")
    assert result["status"] == "error" and "make_data" in result["message"]


def test_data_warning(workbook, tmp_path, monkeypatch):
    assert tools.data_warning(TODAY) == ""
    assert "out of date" in tools.data_warning(date(2027, 3, 1))
    monkeypatch.setattr(sheets, "DATA_FILE", tmp_path / "gone.xlsx")
    assert "make_data" in tools.data_warning(TODAY)
