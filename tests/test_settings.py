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
    assert "functions" not in s["agent"]["think"]  # no tools in this phase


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
    prompt = settings.load_prompt(today=TODAY)
    assert "Saturday, December 5, 2026" in prompt  # no leading zero on the day
    assert "{{" not in prompt
    assert len(prompt) < 6000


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
