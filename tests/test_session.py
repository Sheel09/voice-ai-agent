"""Session tests against a fake local Deepgram server. No network, no key, no audio hardware."""
import asyncio
import json
from pathlib import Path

import pytest

import agent
from kit import settings
from kit.audio import NullSpeaker, Speaker
from kit.session import Session, SessionError, Transcript
from tests.fake_deepgram import FAKE_AUDIO, FakeDeepgram

API_KEY = "test-key-123"


class RecordingSpeaker(NullSpeaker):
    def __init__(self):
        self.played = 0
        self.flushes = 0

    def play(self, pcm):
        self.played += len(pcm)

    def flush(self):
        self.flushes += 1


class FakeMic:
    """Stands in for the microphone: yields three blocks, then waits."""
    started = stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    async def chunks(self):
        for _ in range(3):
            yield FAKE_AUDIO
        await asyncio.Event().wait()


def make_session(server, tmp_path, **kwargs):
    return Session(settings.build_settings(), API_KEY, kwargs.pop("speaker", RecordingSpeaker()),
                   Transcript(tmp_path), url=server.url, **kwargs)


def run_text_session(tmp_path, lines, **kwargs):
    """Run a scripted text-mode call and return (server, session)."""
    async def scenario():
        async with FakeDeepgram(**kwargs) as server:
            session = make_session(server, tmp_path)
            await session.run(agent.make_script_driver(lines))
            return server, session
    return asyncio.run(scenario())


def transcript_events(tmp_path):
    (path,) = tmp_path.glob("*.jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---------- handshake ----------

def test_settings_is_the_first_message_and_valid(tmp_path):
    server, _ = run_text_session(tmp_path, [])
    first = server.received[0]
    assert first["type"] == "Settings"
    assert FakeDeepgram.validate_settings(first) == ""
    assert first["agent"]["greeting"].startswith("Hello, thank you for calling")


def test_api_key_is_sent_as_token_header_and_never_printed(tmp_path, capsys):
    server, _ = run_text_session(tmp_path, ["hello"])
    assert server.headers["Authorization"] == f"Token {API_KEY}"
    assert API_KEY not in capsys.readouterr().out
    assert API_KEY not in (next(tmp_path.glob("*.jsonl"))).read_text()


def test_rejected_settings_raise_a_clear_error(tmp_path):
    async def scenario():
        async with FakeDeepgram() as server:
            bad = settings.build_settings()
            bad["agent"]["think"]["prompt"] = ""
            session = Session(bad, API_KEY, RecordingSpeaker(), Transcript(tmp_path), url=server.url)
            await session.run(agent.make_script_driver([]))
    with pytest.raises(SessionError, match="prompt"):
        asyncio.run(scenario())


# ---------- printing ----------

def test_greeting_is_printed_as_maya(tmp_path, capsys):
    run_text_session(tmp_path, [])
    out = capsys.readouterr().out
    assert "connected, request_id=fake-request-id" in out
    assert "settings applied" in out
    assert "MAYA: Hello, thank you for calling Riverside Family Clinic." in out


def test_text_mode_sends_inject_user_message(tmp_path, capsys):
    server, _ = run_text_session(tmp_path, ["I need a check-up", "Thanks"])
    injected = [m for m in server.received if m["type"] == "InjectUserMessage"]
    assert [m["content"] for m in injected] == ["I need a check-up", "Thanks"]
    out = capsys.readouterr().out
    assert out.count("CALLER: I need a check-up") == 1  # the server echo is not printed twice
    assert "MAYA: Fake reply to: I need a check-up" in out
    assert out.index("Fake reply to: I need a check-up") < out.index("CALLER: Thanks")  # waited for the reply


def test_caller_line_still_printed_if_server_does_not_echo(tmp_path, capsys):
    run_text_session(tmp_path, ["Hi there"], echo_user_text=False)
    assert capsys.readouterr().out.count("CALLER: Hi there") == 1


def test_verbose_prints_every_message_type(tmp_path, capsys):
    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, verbose=True)
            await session.run(agent.make_script_driver(["hello"]))
    asyncio.run(scenario())
    out = capsys.readouterr().out
    for kind in ("Welcome", "SettingsApplied", "ConversationText", "AgentThinking", "AgentAudioDone"):
        assert f"<- {kind}" in out


def test_warning_is_shown_and_the_call_continues(tmp_path, capsys):
    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path)

            async def driver(s):
                await s.wait_agent_done()
                await server.push({"type": "Warning", "code": "SLOW_THINK_REQUEST", "description": "slow"})
                await asyncio.sleep(0.2)
                await s.say("still here?")
            await session.run(driver)
    asyncio.run(scenario())
    out = capsys.readouterr().out
    assert "!! WARNING SLOW_THINK_REQUEST: slow" in out and "Fake reply to: still here?" in out


# ---------- barge-in, audio, keep-alive ----------

def test_user_started_speaking_flushes_playback(tmp_path):
    speaker = RecordingSpeaker()

    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, speaker=speaker)

            async def driver(s):
                await s.wait_agent_done()
                await server.push({"type": "UserStartedSpeaking"})
                await asyncio.sleep(0.2)
            await session.run(driver)
    asyncio.run(scenario())
    assert speaker.flushes == 1
    assert speaker.played == len(FAKE_AUDIO)  # the greeting audio reached the speaker


def test_microphone_blocks_are_streamed_after_settings(tmp_path):
    mic = FakeMic()

    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, mic=mic)

            async def driver(s):
                await asyncio.sleep(0.3)
            await session.run(driver)
            return server
    server = asyncio.run(scenario())
    assert server.audio_blocks == 3
    assert mic.started and mic.stopped


def test_keepalive_is_sent_in_text_mode(tmp_path):
    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, keepalive_s=0.05)

            async def driver(s):
                await asyncio.sleep(0.3)
            await session.run(driver)
            return server
    server = asyncio.run(scenario())
    assert any(m["type"] == "KeepAlive" for m in server.received)


# ---------- transcript and shutdown ----------

def test_transcript_file_is_written(tmp_path):
    run_text_session(tmp_path, ["I need a check-up"])
    events = transcript_events(tmp_path)
    kinds = [(e["source"], e["message"].get("type")) for e in events]
    assert kinds[0] == ("server", "Welcome")
    assert ("client", "Settings") in kinds
    assert ("client", "InjectUserMessage") in kinds
    assert ("server", "ConversationText") in kinds
    assert kinds[-1] == ("client", "SessionEnd")
    assert all("ts" in e for e in events)
    assert not any(e["message"].get("type") == "KeepAlive" for e in events)


def test_ctrl_c_style_shutdown_is_clean(tmp_path):
    speaker = RecordingSpeaker()
    closed = {}

    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, speaker=speaker, mic=FakeMic())
            task = asyncio.create_task(session.run(agent.voice_driver))
            await asyncio.sleep(0.3)
            task.cancel()  # what asyncio.run does to the main task on Ctrl+C
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(server.connection_closed.wait(), 2)
            closed["leftover"] = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                                  and "_handle" not in repr(t.get_coro())]
    asyncio.run(scenario())
    assert not closed["leftover"]  # no background job left running
    last = transcript_events(tmp_path)[-1]["message"]
    assert last == {"type": "SessionEnd", "reason": "interrupted"}


# ---------- script file and audio buffer ----------

def test_script_file_ignores_blank_lines_and_comments(tmp_path):
    script = tmp_path / "s.txt"
    script.write_text("# a comment\n\nHello there\n   \n  # indented comment\nWhat are your hours?\n")
    assert agent.read_script_lines(script) == ["Hello there", "What are your hours?"]


def test_speaker_buffer_plays_flushes_and_pads_with_silence():
    speaker = Speaker()
    speaker.play(b"\x01\x02\x03\x04\x05")  # odd length: the last byte is held back
    assert speaker.buffered_seconds() == pytest.approx(4 / 48000)
    out = bytearray(6)
    speaker._fill(out, 3, None, None)
    assert bytes(out) == b"\x01\x02\x03\x04\x00\x00"  # two samples, then silence
    speaker.play(b"\x09" * 100)
    speaker.flush()
    assert speaker.buffered_seconds() == 0


# ---------- function calls (phase 2) ----------

def function_call_scenario(tmp_path, monkeypatch, requests, cancel_first=False):
    """Server sends FunctionCallRequest(s) after the greeting; returns the FunctionCallResponses it got."""
    from datetime import date
    from functools import partial

    import make_data
    from kit import sheets, tools
    workbook = tmp_path / "clinic.xlsx"
    make_data.build_workbook(date(2026, 12, 19)).save(workbook)
    monkeypatch.setattr(sheets, "DATA_FILE", workbook)

    async def scenario():
        async with FakeDeepgram() as server:
            session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, tool_runner=partial(tools.run_tool, today=date(2026, 12, 19)))

            async def driver(s):
                await s.wait_agent_done()
                await server.push({"type": "FunctionCallRequest", "functions": requests})
                if cancel_first:
                    await server.push({"type": "FunctionCallCancelled", "functions": [{"id": requests[0]["id"], "name": requests[0]["name"]}]})
                await asyncio.sleep(0.5)
            await session.run(driver)
            return server
    server = asyncio.run(scenario())
    return [m for m in server.received if m["type"] == "FunctionCallResponse"]


def request(call_id, name, arguments, client_side=True):
    return {"id": call_id, "name": name, "arguments": arguments, "client_side": client_side}


def test_function_call_is_answered_with_json_string_content(tmp_path, monkeypatch, capsys):
    (response,) = function_call_scenario(tmp_path, monkeypatch, [
        request("fc_1", "check_availability", json.dumps({"doctor_or_service": "rao", "date": "2026-12-21"}))])
    assert response["type"] == "FunctionCallResponse" and response["id"] == "fc_1"
    assert response["name"] == "check_availability"
    assert isinstance(response["content"], str)  # Deepgram wants a string, not an object
    result = json.loads(response["content"])
    assert result["status"] == "success" and result["free_times"][0] == "09:30" and result["simulation"] is True
    out = capsys.readouterr().out
    assert 'TOOL -> check_availability {"doctor_or_service": "rao"' in out
    assert "TOOL <- check_availability success" in out


def test_function_call_is_logged_in_the_transcript(tmp_path, monkeypatch):
    function_call_scenario(tmp_path, monkeypatch, [request("fc_2", "check_appointment", '{"confirmation_code": "bk-301"}')])
    (path,) = (tmp_path / "t").glob("*.jsonl")
    events = [json.loads(line) for line in path.read_text().splitlines()]
    (tool_event,) = [e for e in events if e["source"] == "tool"]
    assert tool_event["message"]["name"] == "check_appointment"
    assert tool_event["message"]["result"]["patient_first_name"] == "Aarav"
    assert ("client", "FunctionCallResponse") in [(e["source"], e["message"].get("type")) for e in events]
    assert "9000000001" not in path.read_text()  # no phone numbers in transcripts


def test_unknown_tool_gets_an_error_response(tmp_path, monkeypatch):
    (response,) = function_call_scenario(tmp_path, monkeypatch, [request("fc_3", "delete_clinic", "{}")])
    assert json.loads(response["content"])["status"] == "error"


def test_garbage_arguments_do_not_crash_the_call(tmp_path, monkeypatch):
    (response,) = function_call_scenario(tmp_path, monkeypatch, [request("fc_4", "check_appointment", "{oops")])
    assert json.loads(response["content"])["status"] == "invalid_request"


def test_server_side_functions_are_ignored(tmp_path, monkeypatch):
    assert function_call_scenario(tmp_path, monkeypatch, [request("fc_5", "end_call", "{}", client_side=False)]) == []


def test_cancelled_function_call_gets_no_response(tmp_path, monkeypatch):
    responses = function_call_scenario(tmp_path, monkeypatch, [request("fc_6", "check_availability", "{}")],
                                       cancel_first=True)
    assert responses == []


# ---------- write tools over the wire (phase 3) ----------

def test_settings_on_the_wire_defer_the_write_tools(tmp_path):
    server, _ = run_text_session(tmp_path, [])
    functions = {f["name"]: f for f in server.received[0]["agent"]["think"]["functions"]}
    assert len(functions) == 8
    assert all(functions[n].get("defer_until_eot") for n in ("book_appointment", "reschedule_appointment", "cancel_appointment", "save_call_summary", "log_call_outcome", "transfer_to_human"))
    assert not any(functions[n].get("defer_until_eot") for n in ("check_availability", "check_appointment"))


def test_booking_over_the_wire_writes_the_workbook_and_replies_with_the_code(tmp_path, monkeypatch):
    from kit import sheets
    args = json.dumps({"patient_name": "Rohan Patel", "service": "children", "date": "2026-12-22", "time": "09:30"})
    (response,) = function_call_scenario(tmp_path, monkeypatch, [request("fc_9", "book_appointment", args)])
    result = json.loads(response["content"])
    assert result["status"] == "success" and result["confirmation_code"] == "BK303"
    assert sheets.get_row("appointments", "code", "BK303")["patient_name"] == "Rohan Patel"
    assert sheets.get_row("appointments", "code", "BK303")["phone"] == ""  # no --caller given


def test_the_same_request_arriving_twice_books_once(tmp_path, monkeypatch):
    from kit import sheets
    args = json.dumps({"patient_name": "Rohan Patel", "service": "children", "date": "2026-12-22", "time": "09:30"})
    responses = function_call_scenario(tmp_path, monkeypatch, [request("fc_a", "book_appointment", args),
                                                                request("fc_b", "book_appointment", args)])
    codes = {json.loads(r["content"])["confirmation_code"] for r in responses}
    assert len(responses) == 2 and codes == {"BK303"}
    assert len(sheets.load_sheet("appointments")) == 3


# ---------- echo guard ----------

class EchoSpeaker(RecordingSpeaker):
    def __init__(self, active):
        super().__init__()
        self.active = active

    def is_active(self):
        return self.active()


class LoudMic(FakeMic):
    async def chunks(self):
        for _ in range(4):
            yield b"\x07\x00" * 480
            await asyncio.sleep(0.02)
        await asyncio.Event().wait()


def blocks_sent_to_server(tmp_path, echo_guard, speaking):
    async def scenario():
        async with FakeDeepgram() as server:
            session = make_session(server, tmp_path, speaker=EchoSpeaker(lambda: speaking), mic=LoudMic(), echo_guard=echo_guard)

            async def driver(s):
                await asyncio.sleep(0.3)
            await session.run(driver)
            return server
    return asyncio.run(scenario())


def test_echo_guard_sends_silence_while_maya_is_speaking(tmp_path):
    server = blocks_sent_to_server(tmp_path, echo_guard=True, speaking=True)
    assert server.audio_blocks == 4  # the stream stays continuous...
    assert server.audio_bytes == 4 * 960 and server.loud_bytes == 0  # ...but it is all silence


def test_echo_guard_lets_the_caller_through_when_maya_is_quiet(tmp_path):
    server = blocks_sent_to_server(tmp_path, echo_guard=True, speaking=False)
    assert server.loud_bytes == 4 * 960


def test_headphone_mode_never_mutes_the_mic(tmp_path):
    server = blocks_sent_to_server(tmp_path, echo_guard=False, speaking=True)
    assert server.loud_bytes == 4 * 960


def test_speaker_reports_activity_until_the_echo_tail_ends(monkeypatch):
    from kit import audio
    speaker = Speaker()
    assert not speaker.is_active()
    speaker.play(b"\x01\x00" * 100)
    assert speaker.is_active()  # audio waiting to be played
    out = bytearray(200)
    speaker._fill(out, 100, None, None)  # played it all
    assert speaker.is_active()  # still inside the echo tail
    monkeypatch.setattr(audio.time, "monotonic", lambda: speaker._quiet_after + 0.01)
    assert not speaker.is_active()
