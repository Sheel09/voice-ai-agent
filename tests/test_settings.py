"""Tests for the Settings message and the prompt file."""
from datetime import date

import pytest

from kit import settings

TODAY = date(2026, 12, 5)


def test_settings_shape():
    s = settings.build_settings(today=TODAY)
    assert s["type"] == "Settings"
    assert s["tags"] == ["clinic-demo"]
    assert s["audio"]["input"] == {"encoding": "linear16", "sample_rate": 24000}
    assert s["audio"]["output"] == {"encoding": "linear16", "sample_rate": 24000, "container": "none"}
    assert s["agent"]["greeting"].startswith("Hello, thank you for calling Riverside Family Clinic.")
    names = [f["name"] for f in s["agent"]["think"]["functions"]]
    assert names == ["check_availability", "check_appointment", "book_appointment",
                     "reschedule_appointment", "cancel_appointment", "save_call_summary", "log_call_outcome", "transfer_to_human"]
    assert all("endpoint" not in f for f in s["agent"]["think"]["functions"])  # no endpoint = client-side


def test_tools_can_be_left_out():
    assert "functions" not in settings.build_settings(today=TODAY, with_tools=False)["agent"]["think"]


def test_prompt_choice_by_version_or_path(tmp_path):
    assert settings.resolve_prompt("v1").name == "prompt_v1.md"
    assert settings.resolve_prompt("2").name == "prompt_v2.md"
    assert settings.resolve_prompt(str(tmp_path / "x.md")) == tmp_path / "x.md"
    assert settings.DEFAULT_PROMPT == "v7"


def test_v2_prompt_has_tool_rules_and_no_schedule_denial():
    prompt = settings.load_prompt(settings.resolve_prompt("v2"), TODAY)
    assert "TOOL RULES" in prompt.upper() and len(prompt) < 6000
    assert "NO access to schedules" not in prompt
    assert "NO access to schedules" in settings.load_prompt(settings.resolve_prompt("v1"), TODAY)


def test_default_models(monkeypatch):
    for name in ("DG_LISTEN_MODEL", "DG_THINK_MODEL", "DG_SPEAK_MODEL"):
        monkeypatch.setenv(name, "")
    agent = settings.build_settings(today=TODAY)["agent"]
    assert agent["listen"]["provider"]["model"] == "nova-3"
    assert agent["think"]["provider"]["model"] == "gpt-4o-mini"
    assert agent["speak"]["provider"]["model"] == "aura-2-thalia-en"


def test_models_can_be_overridden_by_env(monkeypatch):
    monkeypatch.setenv("DG_LISTEN_MODEL", "nova-x")
    monkeypatch.setenv("DG_THINK_MODEL", "think-x")
    monkeypatch.setenv("DG_SPEAK_MODEL", "speak-x")
    agent = settings.build_settings(today=TODAY)["agent"]
    assert agent["listen"]["provider"]["model"] == "nova-x"
    assert agent["think"]["provider"]["model"] == "think-x"
    assert agent["speak"]["provider"]["model"] == "speak-x"


def test_prompt_is_filled_and_short():
    prompt = settings.load_prompt(settings.resolve_prompt("v1"), TODAY)  # phase 1's limit: 6,000 characters
    assert "Saturday, December 5, 2026" in prompt  # no leading zero on the day
    assert "{{" not in prompt
    assert len(prompt) < 6000
    assert len(settings.load_prompt(today=TODAY)) < 8000  # the current default stays well under Deepgram's 25,000


def test_prompt_contains_the_required_facts():
    prompt = settings.load_prompt(today=TODAY)
    for fact in ("12 Riverside Road", "Dr. Anita Rao", "Dr. Kabir Mehta", "Dr. Sana Iyer",
                 "AI assistant", "demo", "emergency number", "thirty minutes"):
        assert fact in prompt


def test_unfilled_placeholder_is_rejected(tmp_path):
    bad = tmp_path / "p.md"
    bad.write_text("Hello {{NOPE}}")
    with pytest.raises(ValueError, match="placeholder"):
        settings.load_prompt(bad, TODAY)


def test_overlong_prompt_is_rejected(tmp_path):
    long = tmp_path / "p.md"
    long.write_text("x" * (settings.PROMPT_LIMIT + 1))
    with pytest.raises(ValueError, match="limit"):
        settings.load_prompt(long, TODAY)


def test_auth_header_uses_token_scheme():
    assert settings.auth_headers("abc") == {"Authorization": "Token abc"}


def test_write_tools_are_deferred_and_read_tools_are_not():
    functions = {f["name"]: f for f in settings.build_settings(today=TODAY)["agent"]["think"]["functions"]}
    for name in ("book_appointment", "reschedule_appointment", "cancel_appointment", "save_call_summary",
                 "log_call_outcome", "transfer_to_human"):
        assert functions[name]["defer_until_eot"] is True
    for name in ("check_availability", "check_appointment"):
        assert "defer_until_eot" not in functions[name]


def test_v3_prompt_has_the_confirmation_gate():
    prompt = settings.load_prompt(settings.resolve_prompt("v3"), TODAY)
    assert len(prompt) < 6000 and "{{" not in prompt
    for phrase in ("Confirmation gate", "Is that correct?", "clear yes", "only after the tool returns success",
                   "demonstration booking", "Tool rules"):
        assert phrase in prompt


FILLER = ("initial_agent_filler", "agent_filler_max_count", "agent_filler_interval_ms")


def test_default_settings_leave_out_agent_filler():
    """Regression: a real Deepgram server rejected these fields (INVALID_SETTINGS) without think_live."""
    agent = settings.build_settings(today=TODAY)["agent"]
    assert "think_live" not in agent
    for function in agent["think"]["functions"]:
        assert not any(key in function for key in FILLER)


def test_think_live_is_opt_in_and_brings_the_filler_fields_with_it():
    agent = settings.build_settings(today=TODAY, think_live=True)["agent"]
    assert agent["think_live"] == {"provider": {"type": "deepgram", "version": "v1"}}
    for function in agent["think"]["functions"]:
        assert (function["initial_agent_filler"], function["agent_filler_max_count"],
                function["agent_filler_interval_ms"]) == (False, 3, 5000)


def test_the_fake_server_rejects_filler_without_think_live():
    from tests.fake_deepgram import FakeDeepgram
    broken = settings.build_settings(today=TODAY, think_live=True)
    del broken["agent"]["think_live"]
    assert "needs agent.think_live" in FakeDeepgram.validate_settings(broken)
    assert FakeDeepgram.validate_settings(settings.build_settings(today=TODAY, think_live=True)) == ""
    assert FakeDeepgram.validate_settings(settings.build_settings(today=TODAY)) == ""
