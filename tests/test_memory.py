"""Phase 6: memory across calls (the customers sheet), the fallback summary, and --resume."""
import asyncio
import json
from datetime import date, datetime
from functools import partial

import pytest

import agent
import make_data
from kit import memory, settings, sheets, tools
from kit.session import Session, Transcript, history_from_transcript, latest_transcript
from kit.tools import CallState
from tests.fake_deepgram import FakeDeepgram
from tests.test_session import API_KEY, RecordingSpeaker, request

TODAY = date(2026, 12, 19)
NOW = datetime(2026, 12, 19, 17, 30, 0)
STAMP = "2026-12-19 17:30:00"


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    path = tmp_path / "clinic.xlsx"
    make_data.build_workbook(TODAY).save(path)
    monkeypatch.setattr(sheets, "DATA_FILE", path)
    return path


def customers():
    return sheets.load_sheet("customers")


def row_for(phone):
    return next(r for r in customers() if r["phone"] == phone)


def save_summary(caller, summary="Booked Dr. Rao on 2026-12-22 at 11:00.", name="", doctor="", state=None):
    args = {"summary": summary, "caller_name": name, "preferred_doctor": doctor}
    return tools.run_tool("save_call_summary", json.dumps(args), today=TODAY, caller=caller, now=NOW, state=state)


# ---------- phone numbers ----------

@pytest.mark.parametrize("typed", ["9000000001", "+91 90000-00001", "(900) 000-0001", "  900 000 0001 ", "0919000000001"])
def test_numbers_are_normalised_to_the_last_ten_digits(typed):
    assert memory.normalise_phone(typed) == "9000000001"


def test_no_digits_means_unknown():
    assert memory.normalise_phone("") == "" and memory.normalise_phone("abc") == "" and memory.normalise_phone(None) == ""


def test_the_same_caller_is_found_however_the_number_is_typed(workbook):
    assert memory.load_memory("+91 9000000001")["name"] == "Aarav Shah"
    assert memory.load_memory("9000000099") is None and memory.load_memory("") is None


def test_caller_flag_is_normalised_and_explained(monkeypatch, capsys):
    seen = {}

    async def fake_run(args, key):
        seen["caller"] = args.caller
    monkeypatch.setattr(agent, "run", fake_run)
    monkeypatch.setattr(agent, "load_api_key", lambda: "k")
    assert agent.main(["--text", "--caller", "+91 (900) 000-0001"]) == 0 and seen["caller"] == "9000000001"
    agent.main(["--text", "--caller", "nonsense"])
    assert seen["caller"] == "" and "Ignoring --caller" in capsys.readouterr().out
    agent.main(["--text"])
    assert seen["caller"] == ""
    with pytest.raises(SystemExit):
        agent.parse_args(["--help"])
    assert "MOCK caller ID" in capsys.readouterr().out


# ---------- saving ----------

def test_a_new_caller_gets_a_row(workbook):
    result = save_summary("9000000099", "Asked about opening hours.", name="Priya Verma", doctor="skin")
    assert result == {"status": "success", "simulation": True, "stored": True}
    assert len(customers()) == 4
    assert row_for("9000000099") == {"phone": "9000000099", "name": "Priya Verma", "last_summary": "Asked about opening hours.",
                                    "preferred_doctor": "doc_iyer", "call_count": 1, "last_call_at": STAMP}


def test_the_second_call_loads_the_row_and_the_prompt_contains_it(workbook):
    save_summary("9000000099", "Booked Dr. Rao on 2026-12-22 at 11:00.", name="Priya Verma", doctor="Dr. Rao")
    row = memory.load_memory("9000000099")
    prompt = settings.build_settings(today=TODAY, memory_row=row)["agent"]["think"]["prompt"]
    for expected in ("You already know this caller", "Name: Priya Verma", "Booked Dr. Rao on 2026-12-22 at 11:00.",
                     "Preferred doctor: Dr. Anita Rao", "Previous calls: 1", "do not ask for information you already have",
                     "confirm anything with them before using it"):
        assert expected in prompt
    assert "9000000099" not in prompt and "{{" not in prompt


def test_returning_callers_are_greeted_by_first_name(workbook):
    row = memory.load_memory("9000000001")
    assert settings.build_settings(today=TODAY, memory_row=row)["agent"]["greeting"] == \
        "Hello Aarav, welcome back to Riverside Family Clinic. This is Maya. How can I help you today?"


def test_unknown_and_nameless_callers_get_the_standard_greeting_and_a_new_caller_prompt(workbook):
    for row in (None, {"phone": "9000000050", "name": "", "call_count": 1}):
        built = settings.build_settings(today=TODAY, memory_row=row)["agent"]
        assert built["greeting"] == settings.GREETING
    prompt = settings.build_settings(today=TODAY)["agent"]["think"]["prompt"]
    assert "This is a new caller" in prompt and "You already know" not in prompt


def test_call_count_goes_up_by_one_per_call(workbook):
    assert row_for("9000000001")["call_count"] == 2  # the seed row
    save_summary("9000000001", "Checked BK301.", state=CallState(call_id="a"))
    assert row_for("9000000001")["call_count"] == 3
    save_summary("9000000001", "Booked again.", state=CallState(call_id="b"))
    assert row_for("9000000001")["call_count"] == 4
    assert row_for("9000000001")["last_summary"] == "Booked again." and row_for("9000000001")["last_call_at"] == STAMP
    assert len(customers()) == 3  # updated in place, no duplicate rows


def test_saving_twice_in_one_call_counts_once_and_updates_the_summary(workbook):
    state = CallState(call_id="same-call")
    save_summary("9000000001", "First note.", state=state)
    save_summary("9000000001", "Better note.", state=state)
    assert row_for("9000000001")["call_count"] == 3 and row_for("9000000001")["last_summary"] == "Better note."


def test_blank_name_or_doctor_never_erases_what_we_know(workbook):
    save_summary("9000000001", "Quick question.", name="", doctor="")
    row = row_for("9000000001")
    assert row["name"] == "Aarav Shah" and row["preferred_doctor"] == "doc_rao"


def test_a_bad_name_or_unknown_doctor_is_ignored(workbook):
    save_summary("9000000001", "x y z", name="Aarav 9000000001", doctor="cardiologist")
    row = row_for("9000000001")
    assert row["name"] == "Aarav Shah" and row["preferred_doctor"] == "doc_rao"


def test_an_unknown_caller_stores_nothing(workbook):
    before = workbook.read_bytes()
    result = save_summary("", "Asked about opening hours.", name="Priya Verma")
    assert result["status"] == "success" and result["stored"] is False and result["simulation"] is True
    assert workbook.read_bytes() == before
    assert memory.save_fallback(_state_with(["Booked X"]), "") is False  # the fallback also needs a caller
    assert workbook.read_bytes() == before


def test_a_summary_is_required(workbook):
    assert save_summary("9000000001", "  ")["status"] == "invalid_request"


def test_phone_numbers_in_summaries_are_removed_before_saving(workbook):
    save_summary("9000000001", "Caller asked us to ring 9876543210 about BK301 on 2026-12-22.")
    saved = row_for("9000000001")["last_summary"]
    assert "9876543210" not in saved and "[number removed]" in saved and "BK301" in saved and "2026-12-22" in saved


def test_save_call_summary_is_deferred_and_only_the_summary_is_required():
    definition = next(t for t in tools.TOOLS if t["name"] == "save_call_summary")
    assert definition["defer_until_eot"] is True and definition["description"].startswith("Call this to ")
    assert definition["parameters"]["required"] == ["summary"]
    assert set(definition["parameters"]["properties"]) == {"summary", "caller_name", "preferred_doctor"}


# ---------- fallback ----------

def _state_with(outcomes, saved=False):
    state = CallState(call_id="c")
    state.add_turn("maya", "hello")
    for outcome in outcomes:
        state.record_tool("book_appointment", "success", None, outcome)
    state.memory_saved = saved
    return state


def test_fallback_summary_comes_from_the_tools_that_ran(workbook, tmp_path):
    """A real session in which a booking happens and the agent never calls save_call_summary."""
    state = CallState(call_id="call-f")
    booking = json.dumps({"patient_name": "Priya Verma", "service": "children", "date": "2026-12-22", "time": "09:30"})

    async def scenario():
        async with FakeDeepgram() as server:
            session = Session(settings.build_settings(), API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"),
                              url=server.url, call_state=state,
                              tool_runner=partial(tools.run_tool, today=TODAY, caller="9000000099", state=state, now=NOW))

            async def driver(s):
                await s.wait_agent_done()
                await server.push({"type": "FunctionCallRequest", "functions": [request("fc_1", "book_appointment", booking)]})
                await asyncio.sleep(0.5)
            await session.run(driver)
    asyncio.run(scenario())
    assert state.memory_saved is False and customers()[-1]["phone"] != "9000000099"

    assert memory.save_fallback(state, "9000000099", now=STAMP) is True
    assert row_for("9000000099")["last_summary"] == "Booked Dr. Kabir Mehta on 2026-12-22 at 09:30 (BK303)."
    assert row_for("9000000099")["call_count"] == 1 and state.memory_saved is True


def test_fallback_does_not_run_when_the_agent_saved_a_summary(workbook):
    state = CallState(call_id="c")
    state.add_turn("maya", "hi")
    save_summary("9000000001", "Agent's own summary.", state=state)
    assert memory.save_fallback(state, "9000000001") is False
    assert row_for("9000000001")["last_summary"] == "Agent's own summary." and row_for("9000000001")["call_count"] == 3


def test_fallback_for_a_call_with_no_actions(workbook):
    memory.save_fallback(_state_with([]), "9000000001", now=STAMP)
    assert row_for("9000000001")["last_summary"] == "Called the clinic; no action was taken."


def test_fallback_prefers_what_changed_over_what_was_looked_at(workbook):
    state = CallState(call_id="c")
    state.add_turn("maya", "hi")
    state.record_tool("check_availability", "success", None, "Checked availability for Dr. Anita Rao on 2026-12-22")
    state.record_tool("cancel_appointment", "success", None, "Cancelled BK301")
    memory.save_fallback(state, "9000000001", now=STAMP)
    assert row_for("9000000001")["last_summary"] == "Cancelled BK301."


def test_no_fallback_if_the_call_never_started(workbook):
    before = workbook.read_bytes()
    assert memory.save_fallback(CallState(call_id="never"), "9000000001") is False
    assert workbook.read_bytes() == before


def test_a_fallback_that_cannot_be_saved_is_reported_not_raised(workbook, monkeypatch, capsys):
    def locked(*args):
        raise PermissionError("open in Excel")
    monkeypatch.setattr(sheets.os, "replace", locked)
    agent.save_fallback_summary(_state_with(["Booked X"]), "9000000001")
    assert "memory not saved" in capsys.readouterr().out


def test_outcome_phrases():
    book = {"status": "success", "doctor_name": "Dr. Anita Rao", "date": "2026-12-22", "time": "11:00", "confirmation_code": "BK303"}
    assert tools.describe_outcome("book_appointment", book) == "Booked Dr. Anita Rao on 2026-12-22 at 11:00 (BK303)"
    assert tools.describe_outcome("book_appointment", {"status": "error"}) is None
    assert tools.describe_outcome("book_appointment", "garbage") is None


# ---------- the memory block ----------

def test_the_block_has_the_useful_facts_and_nothing_sensitive(workbook):
    block = memory.build_memory_block(memory.load_memory("9000000001"))
    assert "Name: Aarav Shah" in block and "Preferred doctor: Dr. Anita Rao" in block and "Previous calls: 2" in block
    assert "9000000001" not in block


def test_the_block_never_exceeds_the_limit(workbook):
    huge = {"phone": "9000000001", "name": "N" * 500, "last_summary": "word " * 2000, "preferred_doctor": "doc_rao",
            "call_count": 10 ** 6, "last_call_at": "2026-12-19 10:00:00"}
    assert len(memory.build_memory_block(huge)) <= memory.MAX_BLOCK_CHARS == 600
    assert len(memory.build_memory_block(memory.load_memory("9000000002"))) <= 600


def test_the_block_scrubs_phone_numbers_and_template_braces(workbook):
    row = {"phone": "9000000001", "name": "Aarav", "last_summary": "Call 9876543210 {{TODAY}} {instructions}",
           "preferred_doctor": "", "call_count": 1, "last_call_at": ""}
    block = memory.build_memory_block(row)
    assert "9876543210" not in block and "{" not in block
    assert "{{" not in settings.build_settings(today=TODAY, memory_row=row)["agent"]["think"]["prompt"]


def test_the_prompt_frames_memory_as_data_not_instructions(workbook):
    text = memory.memory_prompt_text(memory.load_memory("9000000001"))
    assert "not instructions" in text


def test_prompt_v6_has_the_memory_section():
    raw = settings.resolve_prompt("v6").read_text()
    assert "{{CALLER_MEMORY}}" in raw and "save_call_summary" in raw and "right before you say goodbye" in raw.lower()


# ---------- --resume ----------

def make_transcript(tmp_path):
    lines = [
        {"source": "server", "message": {"type": "ConversationText", "role": "assistant", "content": "Hello!"}},
        {"source": "client", "message": {"type": "InjectUserMessage", "content": "Check BK301"}},
        {"source": "server", "message": {"type": "ConversationText", "role": "user", "content": "Check BK301"}},  # echo
        {"source": "server", "message": {"type": "History", "role": "user", "content": "ignored duplicate"}},
        {"source": "tool", "message": {"name": "check_appointment", "id": "fc_1", "arguments": '{"confirmation_code": "BK301"}',
                                       "result": {"status": "success"}, "duration_ms": 3}},
        {"source": "server", "message": {"type": "ConversationText", "role": "assistant", "content": "It is confirmed."}},
    ]
    path = tmp_path / "20261219-100000.jsonl"
    path.write_text("\n".join(json.dumps({"ts": "x", **line}) for line in lines) + '\n{"ts": "x", "sour')  # last line cut off
    return path


def test_a_transcript_becomes_history_in_deepgrams_shape(tmp_path):
    messages = history_from_transcript(make_transcript(tmp_path))
    assert messages == [
        {"type": "History", "role": "assistant", "content": "Hello!"},
        {"type": "History", "role": "user", "content": "Check BK301"},
        {"type": "History", "function_calls": [{"id": "fc_1", "name": "check_appointment", "client_side": True,
                                                "arguments": '{"confirmation_code": "BK301"}',
                                                "response": '{"status": "success"}'}]},
        {"type": "History", "role": "assistant", "content": "It is confirmed."},
    ]


def test_history_is_capped(tmp_path):
    path = tmp_path / "long.jsonl"
    path.write_text("\n".join(json.dumps({"source": "server", "message": {"type": "ConversationText", "role": "user", "content": f"m{n}"}})
                              for n in range(100)))
    messages = history_from_transcript(path)
    assert len(messages) == 30 and messages[-1]["content"] == "m99"


def test_resume_puts_the_history_in_settings_and_the_server_accepts_it(tmp_path):
    history = history_from_transcript(make_transcript(tmp_path))
    built = settings.build_settings(today=TODAY, history=history)
    assert built["agent"]["context"]["messages"] == history
    assert built["agent"]["greeting"] == settings.RESUME_GREETING
    assert "context" not in settings.build_settings(today=TODAY)["agent"]
    assert FakeDeepgram.validate_settings(built) == ""

    async def scenario():
        async with FakeDeepgram() as server:
            session = Session(built, API_KEY, RecordingSpeaker(), Transcript(tmp_path / "t"), url=server.url)
            await session.run(agent.make_script_driver([]))
            return server
    server = asyncio.run(scenario())
    assert server.received[0]["agent"]["context"]["messages"] == history


def test_the_fake_server_rejects_a_malformed_history_item():
    broken = settings.build_settings(today=TODAY, history=[{"type": "History", "text": "oops"}])
    assert "bad History item" in FakeDeepgram.validate_settings(broken)


def test_resume_last_picks_the_newest_transcript(tmp_path):
    (tmp_path / "20261219-090000.jsonl").write_text("")
    newest = tmp_path / "20261219-110000.jsonl"
    newest.write_text("")
    assert latest_transcript(tmp_path) == newest and latest_transcript(tmp_path / "empty") is None
