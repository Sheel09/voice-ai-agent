"""Phase 5: the simulated human handoff. It prints a packet and saves a row. Nothing is sent anywhere."""
import asyncio
import json
import os
import re
import time
from datetime import date, datetime
from functools import partial

import pytest

import make_data
from kit import settings, sheets, tools
from kit.session import Session, Transcript
from kit.tools import CallState, Chaos
from tests.fake_deepgram import FakeDeepgram
from tests.test_session import API_KEY, RecordingSpeaker

TODAY = date(2026, 12, 19)
NOW = datetime(2026, 12, 19, 16, 5, 9)
CALLER = "9000000003"


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def make_state(call_id="call-1"):
    state = CallState(call_id=call_id)
    for number in range(1, 9):  # eight turns: only the last six may be kept
        state.add_turn("caller" if number % 2 else "maya", f"turn {number}")
    state.record_tool("check_availability", "success", None)
    state.record_tool("book_appointment", "error", "workbook_locked")
    return state


def transfer(reason="frustrated_caller", summary="Caller is frustrated that booking failed.", state=None, caller=CALLER, **kw):
    arguments = json.dumps({"reason": reason, "summary": summary})
    return tools.run_tool("transfer_to_human", arguments, today=TODAY, caller=caller, now=NOW,
                          state=state or make_state(), **kw)


def handoff_rows():
    return sheets.load_sheet("handoffs")


# ---------- the packet ----------

def test_packet_has_everything_staff_need(workbook):
    ctx = tools.Context(TODAY, CALLER, NOW, make_state("call-7"))
    packet = tools.build_handoff_packet(ctx, "tool_error", "Booking keeps failing.")
    assert packet["call_id"] == "call-7" and packet["caller"] == CALLER
    assert packet["reason"] == "tool_error" and packet["summary"] == "Booking keeps failing."
    assert packet["created_at"] == "2026-12-19 16:05:09"
    assert [t["text"] for t in packet["recent_turns"]] == [f"turn {n}" for n in range(3, 9)]  # the last six
    assert packet["recent_turns"][0] == {"role": "caller", "text": "turn 3"}
    assert packet["tools_called"] == [{"name": "check_availability", "status": "success"},
                                      {"name": "book_appointment", "status": "error"}]
    assert packet["errors"] == [{"tool": "book_appointment", "reason": "workbook_locked"}]


def test_unknown_caller_is_written_as_unknown(workbook):
    transfer(caller="")
    assert tools.build_handoff_packet(tools.Context(TODAY, "", NOW, None), "out_of_scope", "x")["caller"] == "unknown"
    assert handoff_rows()[0]["caller_phone"] == "unknown"


def test_the_result_says_it_is_simulated(workbook):
    assert transfer() == {"status": "success", "simulation": True, "note": "SIMULATED handoff"}


def test_a_clear_block_is_printed(workbook, capsys):
    transfer(reason="medical_concern", summary="Worried about a rash.")
    out = capsys.readouterr().out
    assert "HANDOFF (simulated): no call is transferred and nothing is sent to anyone" in out
    for expected in ("call_id : call-1", f"caller  : {CALLER}", "reason  : medical_concern",
                     "summary : Worried about a rash.", "CALLER: turn 3", "MAYA: turn 8",
                     "check_availability (success), book_appointment (error)", "errors: book_appointment: workbook_locked"):
        assert expected in out
    assert "turn 2" not in out  # older than the last six


def test_a_row_is_added_to_the_handoffs_sheet(workbook):
    transfer(reason="caller_requested", summary="Wants to speak to a person.")
    assert handoff_rows() == [{"call_id": "call-1", "caller_phone": CALLER, "reason": "caller_requested",
                               "summary": "Wants to speak to a person.", "created_at": "2026-12-19 16:05:09"}]


def test_the_same_handoff_requested_twice_is_saved_once(workbook, capsys):
    transfer()
    capsys.readouterr()
    assert transfer()["status"] == "success"
    assert len(handoff_rows()) == 1
    assert "HANDOFF (simulated)" not in capsys.readouterr().out  # and not announced twice


# ---------- reasons ----------

@pytest.mark.parametrize("reason", tools.HANDOFF_REASONS)
def test_every_reason_is_accepted(workbook, reason):
    assert transfer(reason=reason)["status"] == "success"
    assert handoff_rows()[-1]["reason"] == reason


def test_the_reasons_are_exactly_the_agreed_seven():
    assert tools.HANDOFF_REASONS == ["caller_requested", "out_of_scope", "frustrated_caller", "repeated_failure",
                                     "tool_error", "medical_concern", "verification_failed"]
    definition = next(t for t in tools.TOOLS if t["name"] == "transfer_to_human")
    assert definition["parameters"]["properties"]["reason"]["enum"] == tools.HANDOFF_REASONS
    assert definition["defer_until_eot"] is True and definition["description"].startswith("Call this to ")


@pytest.mark.parametrize("reason", ["bogus", "", "CALLER_REQUESTED", "caller requested", None])
def test_an_invalid_reason_is_rejected_and_nothing_is_saved(workbook, capsys, reason):
    result = tools.run_tool("transfer_to_human", json.dumps({"reason": reason, "summary": "x"}), today=TODAY, state=make_state())
    assert result["status"] == "invalid_request" and "caller_requested" in result["message"]
    assert handoff_rows() == [] and "HANDOFF" not in capsys.readouterr().out


def test_a_missing_summary_is_rejected(workbook):
    assert transfer(summary="   ")["status"] == "invalid_request"
    assert handoff_rows() == []


# ---------- privacy ----------

def test_no_phone_number_but_the_callers_ever_appears(workbook, capsys):
    state = CallState(call_id="call-9")
    state.add_turn("caller", "My other number is 9876543210, and my friend is +91 98765-43210.")
    state.add_turn("maya", "Your appointment is on 2026-12-21 at 09:30, code BK303.")
    transfer(summary="Call back on 98765 43210 please.", state=state)
    everything = capsys.readouterr().out + json.dumps(handoff_rows()) + json.dumps(
        tools.build_handoff_packet(tools.Context(TODAY, CALLER, NOW, state), "out_of_scope", "x"))
    everything = everything.replace("2026-12-19 16:05:09", "<timestamp>")  # the creation time is not a phone number
    numbers = {re.sub(r"\D", "", m) for m in tools.PHONE_LIKE.findall(everything)
               if sum(c.isdigit() for c in m) >= 7 and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", m)}
    assert numbers <= {CALLER}  # only the caller's own number may appear
    assert "2026-12-21" in everything and "BK303" in everything  # dates and codes are not phone numbers
    assert "[number removed]" in everything


# ---------- robustness ----------

def test_a_locked_workbook_does_not_stop_the_handoff(workbook, monkeypatch, capsys):
    def locked(*args):
        raise PermissionError("open in Excel")
    monkeypatch.setattr(sheets.os, "replace", locked)
    result = transfer()
    assert result["status"] == "success" and result["saved"] is False
    assert capsys.readouterr().out.count("HANDOFF (simulated)") == 1
    assert os.listdir(workbook.parent) == ["clinic.xlsx"]


def test_chaos_never_breaks_the_handoff(workbook):
    for mode in ("error", "flaky", "garbage"):
        result = transfer(state=make_state(f"call-{mode}"), chaos=Chaos(mode))
        assert result["status"] == "success" and result["note"] == "SIMULATED handoff"
    assert transfer(state=make_state("call-locked"), chaos=Chaos("locked"))["status"] == "success"
    assert len(handoff_rows()) == 4


# ---------- the call ends after the goodbye ----------

CLOSING = "In a real deployment, this is where your call would be handed over. Goodbye!"
HANDOFF_ARGS = json.dumps({"reason": "caller_requested", "summary": "Wants a person."})


def run_handoff_call(tmp_path, *, closing=CLOSING, stray_done=False, handoff_timeout_s=5.0, speaker=None, caller_lines=()):
    """A voice-style call (the driver never ends by itself). Returns (server, session, seconds, events)."""
    out = {}

    async def scenario():
        async with FakeDeepgram(closing_reply=closing, stray_done=stray_done) as server:
            state = CallState(call_id="call-live")
            session = Session(settings.build_settings(), API_KEY, speaker or RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, call_state=state, handoff_timeout_s=handoff_timeout_s,
                              tool_runner=partial(tools.run_tool, today=TODAY, caller=CALLER, state=state))

            async def driver(s):  # like voice mode: it would run for ever
                await s.wait_agent_done()
                for line in caller_lines:
                    await s.say(line)
                await server.push({"type": "FunctionCallRequest", "functions": [
                    {"id": "fc_h", "name": "transfer_to_human", "arguments": HANDOFF_ARGS, "client_side": True}]})
                await asyncio.Event().wait()
            started = time.perf_counter()
            await asyncio.wait_for(session.run(driver), 10)  # the test fails if the call never ends
            out.update(server=server, session=session, seconds=time.perf_counter() - started)
    asyncio.run(scenario())
    (path,) = (tmp_path / "t").glob("*.jsonl")
    return out["server"], out["session"], out["seconds"], [json.loads(line) for line in path.read_text().splitlines()]


def test_the_call_ends_by_itself_after_the_goodbye(tmp_path, workbook, capsys):
    server, session, seconds, events = run_handoff_call(tmp_path, caller_lines=["I want to talk to a person"])
    out = capsys.readouterr().out
    assert "MAYA: In a real deployment" in out and "handoff complete (simulated), ending the call" in out
    assert events[-1]["message"] == {"type": "SessionEnd", "reason": "handoff"}
    (response,) = [m for m in server.received if m["type"] == "FunctionCallResponse"]
    assert json.loads(response["content"]) == {"status": "success", "simulation": True, "note": "SIMULATED handoff"}
    assert seconds < 3  # it did not wait for the 5 s safety timeout
    assert len(handoff_rows()) == 1
    row = handoff_rows()[0]
    assert (row["call_id"], row["caller_phone"], row["reason"]) == ("call-live", CALLER, "caller_requested")


def test_the_packet_includes_what_was_said_on_the_call(tmp_path, workbook, capsys):
    run_handoff_call(tmp_path, caller_lines=["I want to talk to a person"])
    out = capsys.readouterr().out
    assert "CALLER: I want to talk to a person" in out.split("HANDOFF (simulated)")[1]  # inside the printed packet


def test_a_goodbye_sentence_is_not_cut_off_by_an_earlier_audio_done(tmp_path, workbook, capsys):
    """AgentAudioDone for the sentence BEFORE the tool call must not end the call early."""
    _, _, seconds, _ = run_handoff_call(tmp_path, stray_done=True)
    assert "MAYA: In a real deployment" in capsys.readouterr().out
    assert seconds >= 0.2


def test_the_safety_timeout_ends_the_call_if_no_goodbye_arrives(tmp_path, workbook, capsys):
    _, _, seconds, events = run_handoff_call(tmp_path, closing=None, handoff_timeout_s=0.4)
    assert 0.4 <= seconds < 3
    assert "no goodbye heard within 0.4s, ending the call anyway" in capsys.readouterr().out
    assert events[-1]["message"]["reason"] == "handoff"


def test_the_call_waits_for_the_speaker_to_finish_playing(tmp_path, workbook):
    class SlowSpeaker(RecordingSpeaker):
        def __init__(self):
            super().__init__()
            self.until = None

        def play(self, pcm):
            super().play(pcm)
            self.until = time.monotonic() + 0.6  # pretend this audio takes 0.6 s to play

        def is_active(self):
            return self.until is not None and time.monotonic() < self.until

    _, _, seconds, _ = run_handoff_call(tmp_path, speaker=SlowSpeaker())
    assert seconds >= 0.5


def test_a_failed_handoff_does_not_end_the_call(tmp_path, workbook):
    async def scenario():
        async with FakeDeepgram(closing_reply=CLOSING) as server:
            state = CallState(call_id="c")
            session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, call_state=state, handoff_timeout_s=0.2,
                              tool_runner=partial(tools.run_tool, today=TODAY, state=state))

            async def driver(s):
                await s.wait_agent_done()
                bad = json.dumps({"reason": "bogus", "summary": "x"})
                await server.push({"type": "FunctionCallRequest", "functions": [
                    {"id": "fc_x", "name": "transfer_to_human", "arguments": bad, "client_side": True}]})
                await asyncio.sleep(0.8)
            await session.run(driver)
            return session
    session = asyncio.run(scenario())
    assert session.handed_off is False  # the call only ended because the driver finished
    (path,) = (tmp_path / "t").glob("*.jsonl")
    assert json.loads(path.read_text().splitlines()[-1])["message"]["reason"] == "finished"
