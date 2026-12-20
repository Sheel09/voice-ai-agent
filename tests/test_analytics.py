"""Phase 7: per-call analytics, the intent/outcome fallback rules, and log_call_outcome."""
import asyncio
import json
from datetime import date, datetime, timedelta
from functools import partial

import pytest
from openpyxl import load_workbook

import agent
import make_data
from kit import analytics, settings, sheets, tools
from kit.analytics import CallAnalytics, observe
from kit.session import Session, Transcript
from kit.tools import CallState
from tests.fake_deepgram import FakeDeepgram
from tests.test_session import API_KEY, RecordingSpeaker, request

TODAY = date(2026, 12, 19)
START = datetime(2026, 12, 19, 10, 0, 0)


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def tool(name, status="success", reason=None, outcome=None):
    return {"name": name, "status": status, "reason": reason, "outcome": outcome}


def state_with(*entries, reported=None, call_id="call-1"):
    state = CallState(call_id=call_id)
    state.tools = list(entries)
    state.reported = reported or {}
    return state


def finished(a: CallAnalytics, state, seconds=75.4):
    return a.finish(state, now=START + timedelta(seconds=seconds))


# ---------- the numbers collected ----------

def test_a_row_has_every_measure():
    a = CallAnalytics(caller="+91 90000-00001")
    a.start(START)
    for _ in range(3):
        a.add_caller_turn()
    for report in ({"stt_latency": 0.02}, {"total_latency": 2.0}, {"tts_latency": 1.0}, {"total_latency": 1.5}, {"type": "LatencyReport"}):
        a.add_latency(report)
    state = state_with(tool("check_availability"), tool("book_appointment", "error", "workbook_locked"),
                       tool("book_appointment"), tool("transfer_to_human"))
    assert finished(a, state) == {
        "call_id": "call-1", "caller_phone": "9000000001", "started_at": "2026-12-19 10:00:00", "duration_s": 75.4,
        "intent": "book", "outcome": "escalated",
        "tools_used": "check_availability:success,book_appointment:error,book_appointment:success,transfer_to_human:success",
        "tool_errors": 1, "avg_latency_s": 1.75, "escalated": True, "turns": 3}
    assert a.latency["stt_latency"] == [0.02] and a.latency["tts_latency"] == [1.0]  # the other fields are kept too


def test_unknown_caller_and_no_latency_data():
    a = CallAnalytics()
    a.start(START)
    row = finished(a, state_with())
    assert row["caller_phone"] == "unknown" and row["avg_latency_s"] == "" and row["tools_used"] == ""
    assert row["escalated"] is False and row["tool_errors"] == 0


def test_a_call_that_never_started_has_no_row():
    assert CallAnalytics().finish(state_with()) is None


def test_start_is_only_recorded_once():
    a = CallAnalytics()
    a.start(START)
    a.start(START + timedelta(hours=1))
    assert a.started == START


def test_tool_errors_count_every_kind_of_failure():
    a = CallAnalytics()
    a.start(START)
    state = state_with(tool("a", "error", "timeout"), tool("b", "UNREADABLE", "non_json_result"),
                       tool("c", "invalid_request", "bad_arguments"), tool("d", "invalid_request"), tool("e"))
    assert finished(a, state)["tool_errors"] == 3  # an ordinary refusal (Sunday, unknown code) is not an error


# ---------- the fallback rules (documented in observe) ----------

@pytest.mark.parametrize("entries, turns, expected", [
    ([tool("book_appointment")], 5, ("book", "completed")),
    ([tool("reschedule_appointment")], 5, ("reschedule", "completed")),
    ([tool("cancel_appointment")], 5, ("cancel", "completed")),
    ([tool("check_appointment")], 3, ("lookup", "completed")),
    ([tool("check_appointment", "not_found")], 3, ("lookup", "abandoned")),
    ([tool("check_availability")], 3, ("book", "abandoned")),                       # only looked, never booked
    ([tool("check_availability"), tool("book_appointment", "slot_unavailable")], 4, ("book", "abandoned")),
    ([tool("check_availability", "error", "x"), tool("book_appointment", "error", "x")], 4, ("book", "failed")),
    ([tool("check_availability"), tool("transfer_to_human")], 4, ("book", "escalated")),
    ([tool("transfer_to_human")], 2, ("other", "escalated")),
    ([], 2, ("info", "completed")),                                                  # a question was answered
    ([], 0, ("info", "abandoned")),                                                  # nobody said anything
    ([tool("save_call_summary"), tool("log_call_outcome")], 2, ("info", "completed")),  # bookkeeping is not a request
    ([tool("book_appointment"), tool("cancel_appointment")], 6, ("cancel", "completed")),  # the last request wins
    ([tool("book_appointment", "error", "locked"), tool("book_appointment")], 6, ("book", "completed")),  # retry worked
    ([tool("book_appointment"), tool("transfer_to_human", "error", "x")], 6, ("book", "completed")),  # failed handoff is not one
])
def test_observed_intent_and_outcome(entries, turns, expected):
    assert observe(entries, turns) == expected


def test_a_missing_report_is_filled_in_from_the_tools():
    a = CallAnalytics()
    a.start(START)
    a.add_caller_turn()
    row = finished(a, state_with(tool("book_appointment")))
    assert (row["intent"], row["outcome"]) == ("book", "completed")


def test_a_partial_report_fills_only_the_gap():
    a = CallAnalytics()
    a.start(START)
    row = finished(a, state_with(tool("book_appointment"), reported={"intent": "other"}))
    assert (row["intent"], row["outcome"]) == ("other", "completed")  # the agent's intent, the observed outcome


def test_what_the_agent_reports_wins_but_a_disagreement_is_noted():
    a = CallAnalytics()
    a.start(START)
    a.add_caller_turn()
    state = state_with(tool("check_availability"), reported={"intent": "book", "outcome": "completed"})
    row = finished(a, state)
    assert row["outcome"] == "completed"  # as reported...
    assert "agent said completed, tools suggest abandoned" in analytics.disagreement(row, state)  # ...but flagged
    assert analytics.disagreement(row, state_with(tool("check_availability"))) is None  # nothing reported, nothing to compare
    honest = state_with(tool("book_appointment"), reported={"intent": "book", "outcome": "completed"})
    assert analytics.disagreement(finished(a, honest), honest) is None


# ---------- the log_call_outcome tool ----------

def log_outcome(state, **args):
    return tools.run_tool("log_call_outcome", json.dumps(args), today=TODAY, state=state)


def test_log_call_outcome_records_the_agents_report():
    state = CallState()
    assert log_outcome(state, intent="cancel", outcome="completed") == {"status": "success", "simulation": True, "recorded": True}
    assert state.reported == {"intent": "cancel", "outcome": "completed"}
    log_outcome(state, intent="book", outcome="failed")
    assert state.reported == {"intent": "book", "outcome": "failed"}  # the last report wins


@pytest.mark.parametrize("intent", analytics.INTENTS)
@pytest.mark.parametrize("outcome", analytics.OUTCOMES)
def test_every_intent_and_outcome_is_accepted(intent, outcome):
    assert log_outcome(CallState(), intent=intent, outcome=outcome)["status"] == "success"


@pytest.mark.parametrize("args", [{"intent": "book"}, {"outcome": "completed"}, {"intent": "buy", "outcome": "completed"},
                                  {"intent": "book", "outcome": "great"}, {"intent": "BOOK", "outcome": "completed"}, {}])
def test_bad_intents_and_outcomes_are_refused(args):
    state = CallState()
    assert log_outcome(state, **args)["status"] == "invalid_request" and state.reported == {}


def test_the_tool_definition():
    definition = next(t for t in tools.TOOLS if t["name"] == "log_call_outcome")
    assert definition["defer_until_eot"] is True and definition["description"].startswith("Call this to ")
    properties = definition["parameters"]["properties"]
    assert properties["intent"]["enum"] == ["book", "reschedule", "cancel", "lookup", "info", "other"]
    assert properties["outcome"]["enum"] == ["completed", "abandoned", "escalated", "failed"]
    assert definition["parameters"]["required"] == ["intent", "outcome"]


def test_the_prompt_asks_for_the_log():
    raw = settings.resolve_prompt("v7").read_text()
    assert "log_call_outcome" in raw and "Report honestly" in raw and settings.DEFAULT_PROMPT == "v7"


# ---------- writing the calls sheet ----------

ROW = {"call_id": "r1", "caller_phone": "9000000001", "started_at": "2026-12-19 10:00:00", "duration_s": 12.0,
       "intent": "info", "outcome": "completed", "tools_used": "", "tool_errors": 0, "avg_latency_s": 1.2,
       "escalated": False, "turns": 2}


def test_the_row_is_appended_once(workbook):
    assert analytics.save_call_row(ROW) is True
    assert analytics.save_call_row(ROW) is False  # the same call_id again: no second row
    assert sheets.load_sheet("calls") == [ROW]


def test_an_older_workbook_without_the_turns_column_still_works(workbook):
    wb = load_workbook(workbook)
    wb["calls"].delete_cols(11)  # drop `turns`
    wb.save(workbook)
    assert analytics.save_call_row(ROW) is True
    saved = sheets.load_sheet("calls")[0]
    assert "turns" not in saved and saved["call_id"] == "r1"


def test_a_locked_workbook_is_reported_not_crashed(workbook, monkeypatch, capsys):
    monkeypatch.setattr(sheets.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError()))

    class Done:
        call_row = ROW
    agent.save_call_analytics(Done())
    assert "not saved to the sheet" in capsys.readouterr().out
    agent.save_call_analytics(type("Never", (), {"call_row": None})())  # a call that never started: silent


# ---------- inside a real session ----------

def run_call(tmp_path, workbook, lines=(), calls=(), reports=(), caller="9000000003"):
    out = {}

    async def scenario():
        async with FakeDeepgram() as server:
            state = CallState()
            session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, call_state=state, caller=caller,
                              tool_runner=partial(tools.run_tool, today=TODAY, caller=caller, state=state))

            async def driver(s):
                await s.wait_agent_done()
                for report in reports:
                    await server.push({"type": "LatencyReport", **report})
                for line in lines:
                    await s.say(line)
                for number, (name, arguments) in enumerate(calls):
                    await server.push({"type": "FunctionCallRequest", "functions": [request(f"fc_{number}", name, json.dumps(arguments), True)]})
                    await asyncio.sleep(0.15)
                await asyncio.sleep(0.2)
            await session.run(driver)
            out["session"], out["state"] = session, state
    asyncio.run(scenario())
    (path,) = (tmp_path / "t").glob("*.jsonl")
    return out["session"], out["state"], [json.loads(line) for line in path.read_text().splitlines()]


def test_a_session_produces_the_row_and_logs_it(tmp_path, workbook):
    booking = {"patient_name": "Rohan Patel", "service": "children", "date": "2026-12-22", "time": "09:30"}
    session, state, events = run_call(tmp_path, workbook, lines=["hello", "book please"], reports=[{"total_latency": 2.0}, {"total_latency": 1.0}],
                                      calls=[("book_appointment", booking), ("log_call_outcome", {"intent": "book", "outcome": "completed"})])
    row = session.call_row
    assert row["call_id"] == "fake-request-id" == state.call_id  # the Welcome request_id is the call id everywhere
    assert row["caller_phone"] == "9000000003" and row["turns"] == 2 and row["avg_latency_s"] == 1.5
    assert (row["intent"], row["outcome"]) == ("book", "completed")
    assert row["tools_used"] == "book_appointment:success,log_call_outcome:success" and row["escalated"] is False
    assert row["duration_s"] > 0
    logged = [e["message"] for e in events if e["source"] == "analytics"]
    assert logged == [row]  # also in the transcript, in case the sheet cannot be written
    assert not [e for e in events if e["source"] == "analytics_note"]


def test_a_dishonest_report_is_flagged_in_the_transcript(tmp_path, workbook, capsys):
    session, _, events = run_call(tmp_path, workbook, lines=["hi"], calls=[
        ("check_availability", {"doctor_or_service": "rao", "date": "2026-12-22"}),
        ("log_call_outcome", {"intent": "book", "outcome": "completed"})])
    assert session.call_row["outcome"] == "completed"  # as reported
    (note,) = [e["message"] for e in events if e["source"] == "analytics_note"]
    assert "agent said completed, tools suggest abandoned" in note["disagreement"]
    assert "analytics: outcome: agent said completed" in capsys.readouterr().out


def test_handoff_sets_escalated_and_the_call_id_matches_the_handoff_row(tmp_path, workbook):
    handoff = {"reason": "caller_requested", "summary": "Wants a person."}
    session, state, _ = run_call(tmp_path, workbook, lines=["a person please"], calls=[("transfer_to_human", handoff)])
    assert session.call_row["escalated"] is True and session.call_row["outcome"] == "escalated"
    assert sheets.load_sheet("handoffs")[0]["call_id"] == session.call_row["call_id"] == "fake-request-id"


def test_a_failed_connection_makes_no_row(tmp_path, workbook):
    async def scenario():
        session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                          url="ws://127.0.0.1:9", call_state=CallState())
        with pytest.raises(Exception):
            await session.run(agent.make_script_driver([]))
        return session
    assert asyncio.run(scenario()).call_row is None
