"""Phase 4: chaos modes, tool timeouts, and failures that must be visible but never fatal (or, when fatal, clear)."""
import asyncio
import json
import time
from datetime import date
from functools import partial

import pytest

import agent
import make_data
from kit import sheets, tools
from kit.session import Session, SessionError, Transcript
from kit.tools import Chaos
from tests.fake_deepgram import FakeDeepgram
from tests.test_session import API_KEY, RecordingSpeaker, request, transcript_events
from kit import settings

TODAY = date(2026, 12, 19)
AVAILABILITY = json.dumps({"doctor_or_service": "rao", "date": "2026-12-21"})
BOOKING = json.dumps({"patient_name": "Rohan Patel", "service": "children", "date": "2026-12-22", "time": "09:30"})
ARGS = {"check_availability": AVAILABILITY, "check_appointment": '{"confirmation_code": "BK301"}', "book_appointment": BOOKING,
        "reschedule_appointment": '{"confirmation_code": "BK301", "new_date": "2026-12-22", "new_time": "09:30"}',
        "cancel_appointment": '{"confirmation_code": "BK302"}'}


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def run(name, chaos=None, arguments=None):
    return tools.run_tool(name, arguments or ARGS[name], today=TODAY, chaos=chaos)


# ---------- chaos modes (tool layer) ----------

def test_chaos_error_fails_every_tool(workbook):
    for name in ARGS:
        result = run(name, Chaos("error"))
        assert result["status"] == "error"
        assert result["message"] == "The scheduling system is temporarily unavailable."


def test_chaos_locked_blocks_writes_only(workbook):
    before = workbook.read_bytes()
    for name in ("book_appointment", "reschedule_appointment", "cancel_appointment"):
        result = run(name, Chaos("locked"))
        assert result["status"] == "error" and result["reason"] == "workbook_locked"
    assert workbook.read_bytes() == before  # nothing was written
    assert run("check_availability", Chaos("locked"))["status"] == "success"
    assert run("check_appointment", Chaos("locked"))["status"] == "success"


def test_chaos_slow_waits_then_answers_normally(workbook):
    chaos = Chaos("slow", slow_s=0.3)
    started = time.perf_counter()
    result = run("check_availability", chaos)
    assert time.perf_counter() - started >= 0.3 and result["status"] == "success"


def test_chaos_slow_can_be_interrupted(workbook):
    chaos = Chaos("slow", slow_s=30)
    chaos.stop()
    started = time.perf_counter()
    run("check_availability", chaos)
    assert time.perf_counter() - started < 1


def test_chaos_flaky_fails_the_first_call_of_each_tool_only(workbook):
    chaos = Chaos("flaky")
    assert run("check_availability", chaos)["status"] == "error"
    assert run("check_availability", chaos)["status"] == "success"
    assert run("check_appointment", chaos)["status"] == "error"  # a different tool has its own first failure
    assert run("check_appointment", chaos)["status"] == "success"
    assert run("check_availability", chaos)["status"] == "success"


def test_flaky_failure_writes_nothing_and_the_retry_books_once(workbook):
    chaos = Chaos("flaky")
    assert run("book_appointment", chaos)["status"] == "error"
    assert len(sheets.load_sheet("appointments")) == 2
    assert run("book_appointment", chaos)["status"] == "success"
    assert len(sheets.load_sheet("appointments")) == 3


def test_chaos_garbage_returns_a_broken_string_once(workbook):
    chaos = Chaos("garbage")
    first = run("check_availability", chaos)
    assert isinstance(first, str)
    with pytest.raises(json.JSONDecodeError):
        json.loads(first)
    assert run("check_availability", chaos)["status"] == "success"


def test_chaos_setup():
    assert tools.make_chaos(None) is None and tools.make_chaos("") is None and tools.make_chaos("off") is None
    assert tools.make_chaos("SLOW").mode == "slow"
    with pytest.raises(ValueError, match="Choose one of"):
        Chaos("explode")
    assert "CHAOS MODE: flaky" in Chaos("flaky").banner()


def test_chaos_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("CHAOS_MODE", "slow")
    assert agent.parse_args([]).chaos == "slow"
    assert agent.parse_args(["--chaos", "error"]).chaos == "error"
    monkeypatch.delenv("CHAOS_MODE")
    assert agent.parse_args([]).chaos is None


def test_main_rejects_an_unknown_chaos_mode(monkeypatch, capsys):
    monkeypatch.setattr(agent, "load_api_key", lambda: "k")
    assert agent.main(["--text", "--chaos", "explode"]) == 2
    assert "Unknown chaos mode" in capsys.readouterr().out


def test_run_prints_the_chaos_banner(tmp_path, monkeypatch, capsys):
    async def fake_run(self, driver):
        pass
    monkeypatch.setattr(Session, "run", fake_run)
    monkeypatch.setattr("kit.session.TRANSCRIPT_DIR", tmp_path)
    monkeypatch.setattr(agent, "Transcript", lambda: Transcript(tmp_path))
    asyncio.run(agent.run(agent.parse_args(["--text", "--chaos", "garbage"]), "key"))
    assert "CHAOS MODE: garbage" in capsys.readouterr().out


# ---------- the session around the tools ----------

def run_session(tmp_path, runner, calls, *, timeout=8.0, after_calls=0.4, server_kwargs=None, then=None):
    """Greeting, then the server sends each FunctionCallRequest in `calls`. Returns (server, transcript events)."""
    out = {}

    async def scenario():
        async with FakeDeepgram(**(server_kwargs or {})) as server:
            session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, tool_runner=runner, tool_timeout_s=timeout)

            async def driver(s):
                await s.wait_agent_done()
                for call in calls:
                    await server.push({"type": "FunctionCallRequest", "functions": [call]})
                if then:
                    await then(server, session)
                await asyncio.sleep(after_calls)
            try:
                await session.run(driver)
            finally:
                out["server"] = server
    try:
        asyncio.run(scenario())
    finally:
        (path,) = (tmp_path / "t").glob("*.jsonl")
        out["events"] = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return out["server"], out["events"]


def responses(server):
    return [m for m in server.received if m["type"] == "FunctionCallResponse"]


def failures(events):
    return [e["message"] for e in events if e["source"] == "failure"]


def test_timeout_is_enforced(tmp_path, workbook, capsys):
    chaos = Chaos("slow", slow_s=1.5)
    runner = partial(tools.run_tool, today=TODAY, chaos=chaos)
    try:
        server, events = run_session(tmp_path, runner, [request("fc_1", "check_availability", AVAILABILITY)],
                                     timeout=0.2, after_calls=0.6)
    finally:
        chaos.stop()  # as agent.py does, so the abandoned slow thread does not hold things up
    (tool_event,) = [e["message"] for e in events if e["source"] == "tool"]
    assert tool_event["duration_ms"] < 800  # we answered after ~0.2 s, not after the tool's 1.5 s
    (response,) = responses(server)
    assert json.loads(response["content"]) == {"status": "error", "simulation": True,
                                               "message": "The system took too long to respond."}
    (failure,) = failures(events)
    assert failure["tool"] == "check_availability" and failure["reason"].startswith("timeout")
    assert "!! TOOL FAILED (check_availability): timeout" in capsys.readouterr().out


def test_a_tool_exception_never_crashes_the_session(tmp_path):
    calls_seen = []

    def runner(name, arguments):
        calls_seen.append(name)
        if len(calls_seen) == 1:
            raise ValueError("bug in a tool")
        return tools.run_tool(name, arguments, today=TODAY)

    server, events = run_session(tmp_path, runner, [request("fc_1", "check_appointment", ARGS["check_appointment"]),
                                                    request("fc_2", "check_appointment", ARGS["check_appointment"])])
    first, second = sorted(responses(server), key=lambda r: r["id"])
    assert json.loads(first["content"])["status"] == "error"
    assert json.loads(second["content"])["status"] == "success"  # the call carried on
    assert events[-1]["message"] == {"type": "SessionEnd", "reason": "finished"}
    assert any("ValueError" in f["reason"] for f in failures(events))


def test_malformed_argument_string_is_handled_and_logged(tmp_path, workbook):
    runner = partial(tools.run_tool, today=TODAY)
    server, events = run_session(tmp_path, runner, [request("fc_1", "book_appointment", "{not json at all")])
    (response,) = responses(server)
    assert json.loads(response["content"])["status"] == "invalid_request"
    assert failures(events) == [{"kind": "tool_failed", "reason": "bad_arguments", "tool": "book_appointment"}]
    assert len(sheets.load_sheet("appointments")) == 2  # nothing was booked


def test_every_failed_tool_is_logged_with_its_name_and_reason(tmp_path, workbook):
    runner = partial(tools.run_tool, today=TODAY, chaos=Chaos("error"))
    server, events = run_session(tmp_path, runner, [request("fc_1", "check_availability", AVAILABILITY),
                                                    request("fc_2", "cancel_appointment", ARGS["cancel_appointment"])])
    assert {(f["tool"], f["reason"]) for f in failures(events)} == {
        ("check_availability", "The scheduling system is temporarily unavailable."),
        ("cancel_appointment", "The scheduling system is temporarily unavailable.")}


def test_unreadable_tool_output_is_passed_on_and_flagged(tmp_path, workbook):
    runner = partial(tools.run_tool, today=TODAY, chaos=Chaos("garbage"))
    server, events = run_session(tmp_path, runner, [request("fc_1", "check_availability", AVAILABILITY)])
    (response,) = responses(server)
    assert isinstance(response["content"], str)
    with pytest.raises(json.JSONDecodeError):
        json.loads(response["content"])
    assert failures(events)[0]["reason"] == "non_json_result"


def test_cancelled_call_gets_no_response_and_the_client_stays_healthy(tmp_path, workbook):
    runner = partial(tools.run_tool, today=TODAY, chaos=Chaos("slow", slow_s=0.4))

    async def then(server, session):
        await server.push({"type": "FunctionCallCancelled", "functions": [{"id": "fc_1", "name": "check_availability"}]})
        await asyncio.sleep(0.7)  # long enough for the abandoned tool to have finished
        await server.push({"type": "FunctionCallRequest", "functions": [request("fc_2", "check_appointment", ARGS["check_appointment"])]})
        await asyncio.sleep(0.8)

    server, events = run_session(tmp_path, runner, [request("fc_1", "check_availability", AVAILABILITY)], then=then)
    assert [r["id"] for r in responses(server)] == ["fc_2"]  # nothing for the cancelled call
    assert events[-1]["message"]["reason"] == "finished"
    assert failures(events) == []


# ---------- fatal problems end the call clearly ----------

def test_a_server_error_ends_the_call_with_a_clear_message(tmp_path, capsys):
    async def then(server, session):
        await server.push({"type": "Error", "code": "INVALID_SETTINGS", "description": "bad model"})
        await asyncio.sleep(1)

    with pytest.raises(SessionError, match=r"INVALID_SETTINGS.*DG_THINK_MODEL"):
        run_session(tmp_path, tools.run_tool, [], then=then)
    assert "!! ERROR INVALID_SETTINGS: bad model" in capsys.readouterr().out
    (path,) = (tmp_path / "t").glob("*.jsonl")
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert {"kind": "server_error", "reason": "INVALID_SETTINGS: bad model"} in failures(events)
    assert events[-1]["message"]["reason"] == "error: SessionError"


def test_a_dropped_connection_prints_a_short_explanation(tmp_path, capsys):
    async def then(server, session):
        server.drop()
        await asyncio.sleep(1)

    with pytest.raises(SessionError, match="connection to Deepgram was lost"):
        run_session(tmp_path, tools.run_tool, [], then=then)
    assert "!! CONNECTION LOST" in capsys.readouterr().out


def test_main_exits_with_code_1_when_the_call_fails(monkeypatch, capsys):
    async def failing_run(args, key):
        raise SessionError("Deepgram ended the call with an error (FAILED_TO_THINK).")
    monkeypatch.setattr(agent, "load_api_key", lambda: "k")
    monkeypatch.setattr(agent, "run", failing_run)
    assert agent.main(["--text"]) == 1
    assert "FAILED_TO_THINK" in capsys.readouterr().out


def test_main_exits_with_code_1_on_a_network_error(monkeypatch, capsys):
    async def failing_run(args, key):
        raise ConnectionRefusedError("nope")
    monkeypatch.setattr(agent, "load_api_key", lambda: "k")
    monkeypatch.setattr(agent, "run", failing_run)
    assert agent.main(["--text"]) == 1
    assert "internet connection" in capsys.readouterr().out
