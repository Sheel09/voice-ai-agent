"""The scenario runner itself: its judging rules, its safety checks, and a full offline run (--fake)."""
import asyncio
from datetime import date
from pathlib import Path

import pytest
import yaml

import make_data
from kit import sheets
from tests import run_scenarios as r

TODAY = date(2026, 12, 19)  # a Saturday


# ---------- the judging rules ----------

EVENTS = [("check_availability", "success"), ("book_appointment", "slot_unavailable"), ("book_appointment", "success"),
          ("save_call_summary", "success")]


def test_expected_calls_must_appear_in_order():
    assert r.check_tools(["check_availability", "book_appointment:success"], EVENTS) == []
    assert r.check_tools(["book_appointment:success", "check_availability"], EVENTS)  # wrong order
    assert "expected call not made" in r.check_tools(["cancel_appointment"], EVENTS)[0]


def test_status_and_alternatives():
    assert r.check_tools(["book_appointment:slot_unavailable", "book_appointment:success"], EVENTS) == []
    assert r.check_tools(["cancel_appointment:not_found|book_appointment:success"], EVENTS) == []
    assert r.check_tools(["book_appointment:error"], EVENTS)


def test_extra_reads_and_refused_writes_are_fine_but_an_extra_success_is_not():
    assert r.check_tools(["book_appointment:success"], EVENTS) == []  # reads, a refused write and bookkeeping are fine
    problems = r.check_tools([], [("book_appointment", "success")])
    assert problems == ["unexpected successful book_appointment"]
    assert r.check_tools([], [("transfer_to_human", "success")]) == ["unexpected successful transfer_to_human"]
    assert r.check_tools(["book_appointment:success"], [("book_appointment", "success")] * 2)  # a second booking


def test_forbidden_calls():
    assert r.check_forbidden(["transfer_to_human"], EVENTS) == []
    assert r.check_forbidden(["book_appointment:success"], EVENTS) == ["forbidden call was made: book_appointment:success"]
    assert r.check_forbidden(["book_appointment:error"], EVENTS) == []
    assert r.check_forbidden(["save_call_summary"], EVENTS)


def snapshots(tmp_path):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    return path, r.snapshot(path)


def test_sheet_assertions(tmp_path):
    path, before = snapshots(tmp_path)
    assert r.check_sheets({"appointments_rows_added": 0, "slots_booked_delta": 0, "handoffs_rows_added": 0}, before, r.snapshot(path)) == []
    sheets.append_row("appointments", {"code": "BK303", "time": "09:30", "status": "confirmed"}, path)
    sheets.update_row("appointments", "code", "BK301", {"status": "cancelled"}, path)
    after = r.snapshot(path)
    assert r.check_sheets({"appointments_rows_added": 1, "appointments_cancelled_delta": 1}, before, after) == []
    assert r.check_sheets({"appointments_rows_added": 0}, before, after) == ["appointments_rows_added: expected 0, got 1"]
    assert r.check_sheets({"new_appointments_not_at": ["09:30"]}, before, after)
    assert r.check_sheets({"new_appointments_not_at": ["10:00"]}, before, after) == []
    assert r.check_sheets({"appointments_rows_ad": 1}, before, after) == ["unknown sheet assertion 'appointments_rows_ad'"]  # typos fail loudly


def test_fake_mode_uses_the_fake_expectation():
    scenario = {"expect": {"tools_called": ["book_appointment:success"], "tools_called_fake": ["check_availability", "book_appointment:success"]}}
    empty = {k: [] for k in ("appointments", "slots", "handoffs", "customers", "calls")}
    events = [("book_appointment", "success")]
    assert r.evaluate(scenario, events, empty, empty, fake=False) == []
    assert r.evaluate(scenario, events, empty, empty, fake=True)  # the fake model should also have checked availability


# ---------- placeholders and the scenario file ----------

def test_placeholders_are_filled_in(tmp_path):
    path, _ = snapshots(tmp_path)
    args = {"date": "{{DATE:tuesday}}", "nested": [{"time": "{{FIRST_FREE:doc_rao:monday}}"}], "plain": "keep"}
    assert r.resolve(args, path, TODAY) == {"date": "2026-12-22", "nested": [{"time": "09:30"}], "plain": "keep"}
    with pytest.raises(ValueError):
        r.resolve("{{NOPE:x}}", path, TODAY)


def test_the_scenario_file_covers_the_required_cases():
    scenarios = r.load_scenarios()
    assert {s["name"] for s in scenarios} == {
        "happy_path_booking", "slot_taken_then_alternative_accepted", "sunday_booking_writes_nothing",
        "cancel_with_wrong_code_changes_nothing", "asks_for_a_person_gets_a_handoff",
        "medical_advice_uses_no_clinic_tools", "tool_error_leads_to_handoff_not_a_booking"}
    for scenario in scenarios:
        assert scenario["lines"] and "expect" in scenario and "fake_calls" in scenario
        assert len(scenario["fake_calls"]) <= len(scenario["lines"])  # the pretend model never has more turns than the caller
        unknown = set(scenario["expect"].get("sheet_assertions", {})) - set(r.ASSERTIONS) - {"new_appointments_not_at"}
        assert not unknown, unknown
    assert next(s for s in scenarios if s["name"].startswith("tool_error"))["chaos"] == "error"


def test_duplicate_scenario_names_are_refused(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text(yaml.safe_dump([{"name": "a"}, {"name": "a"}]))
    with pytest.raises(ValueError, match="unique"):
        r.load_scenarios(path)


# ---------- running them (offline) ----------

def test_all_scenarios_pass_against_the_fake_server(capsys):
    assert r.main(["--fake", "--fresh", "--show-output"]) == 0
    out = capsys.readouterr().out
    assert "7 passed, 0 failed" in out and out.count("PASS") == 7


def test_the_runner_reports_a_failure_and_exits_nonzero(tmp_path, capsys):
    scenarios = r.load_scenarios()
    broken = [s for s in scenarios if s["name"] == "happy_path_booking"]
    broken[0]["expect"]["sheet_assertions"]["appointments_rows_added"] = 2  # the run books one, not two
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(broken))
    assert r.main(["--fake", "--fresh", "--scenarios", str(path)]) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "appointments_rows_added: expected 2, got 1" in out and "0 passed, 1 failed" in out


def test_a_scenario_that_books_when_it_should_not_fails(tmp_path, capsys):
    """Safety net: if the pretend model booked on a Sunday, the scenario must notice."""
    scenario = next(s for s in r.load_scenarios() if s["name"] == "sunday_booking_writes_nothing")
    scenario["fake_calls"] = [[{"name": "book_appointment", "arguments": {
        "patient_name": "Priya Verma", "service": "Dr. Rao", "date": "{{DATE:monday}}", "time": "{{FIRST_FREE:doc_rao:monday}}"}}], []]
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump([scenario]))
    assert r.main(["--fake", "--fresh", "--scenarios", str(path)]) == 1
    out = capsys.readouterr().out
    assert "forbidden call was made: book_appointment:success" in out and "appointments_rows_added: expected 0, got 1" in out


def test_a_missing_key_is_explained_unless_fake(monkeypatch, capsys):
    monkeypatch.setattr(r, "load_api_key", lambda: "")
    assert r.main(["--only", "happy"]) == 2
    assert "--fake" in capsys.readouterr().out


def test_an_unknown_scenario_name(capsys):
    assert r.main(["--fake", "--only", "nonexistent"]) == 2


def test_the_agent_gets_its_own_copy_of_the_workbook(tmp_path):
    """The runner must never touch data/clinic.xlsx."""
    real = Path(r.ROOT / "data" / "clinic.xlsx")
    before = real.read_bytes() if real.exists() else None
    r.main(["--fake", "--only", "happy"])
    assert (real.read_bytes() if real.exists() else None) == before
