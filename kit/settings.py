"""Configuration: where Deepgram lives, how we read the API key, and the Settings message."""
import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPT_DIR = PROJECT_ROOT / "prompts"
DEFAULT_PROMPT = "v6"

# Global Voice Agent endpoint (developers.deepgram.com/docs/build-a-voice-agent)
AGENT_URL = "wss://agent.deepgram.com/v1/agent/converse"

# Deepgram documents a 25,000 character limit for the prompt (managed LLMs)
PROMPT_LIMIT = 25_000

GREETING = ("Hello, thank you for calling Riverside Family Clinic. "
            "This is Maya, the virtual assistant. How can I help you today?")

RESUME_GREETING = "Sorry, we were cut off. Let's pick up where we left off. How can I help?"

# Defaults can be swapped without touching code: set DG_LISTEN_MODEL, DG_THINK_MODEL
# or DG_SPEAK_MODEL in .env or your shell.
DEFAULT_LISTEN_MODEL = "nova-3"
DEFAULT_THINK_MODEL = "gpt-4o-mini"
DEFAULT_SPEAK_MODEL = "aura-2-thalia-en"

# Audio format shared by the mic, the speaker and the Settings message.
SAMPLE_RATE = 24_000


def load_api_key() -> str:
    """Read DEEPGRAM_API_KEY from .env. Returns '' if missing. Never print the result."""
    load_dotenv(PROJECT_ROOT / ".env")
    return os.getenv("DEEPGRAM_API_KEY", "").strip()


def auth_headers(api_key: str) -> dict:
    # Deepgram expects "Token <key>" (not "Bearer") for API keys.
    return {"Authorization": f"Token {api_key}"}


def model_names() -> dict:
    """Model names, with optional overrides from environment variables."""
    load_dotenv(PROJECT_ROOT / ".env")
    return {
        "listen": os.getenv("DG_LISTEN_MODEL") or DEFAULT_LISTEN_MODEL,
        "think": os.getenv("DG_THINK_MODEL") or DEFAULT_THINK_MODEL,
        "speak": os.getenv("DG_SPEAK_MODEL") or DEFAULT_SPEAK_MODEL,
    }


def friendly_date(day: date) -> str:
    """'Saturday, December 19, 2026'. Written by hand so the day has no leading zero."""
    return f"{day:%A}, {day:%B} {day.day}, {day.year}"


def resolve_prompt(choice: str = DEFAULT_PROMPT) -> Path:
    """'v2' or '2' means prompts/prompt_v2.md; anything else is treated as a file path."""
    digits = choice.lower().removeprefix("v")
    return PROMPT_DIR / f"prompt_v{digits}.md" if digits.isdigit() else Path(choice)


def load_prompt(path: Path | None = None, today: date | None = None, caller_memory: str = "") -> str:
    """Read the prompt file and fill in {{PLACEHOLDERS}}."""
    path = path or resolve_prompt()
    if not path.is_file():
        raise ValueError(f"Prompt file not found: {path}")
    text = path.read_text(encoding="utf-8")
    text = text.replace("{{TODAY}}", friendly_date(today or date.today()))
    if "{{CALLER_MEMORY}}" in text:
        from kit.memory import NEW_CALLER_TEXT  # imported here to avoid a circular import
        text = text.replace("{{CALLER_MEMORY}}", caller_memory or NEW_CALLER_TEXT)  # filled last: it is data
    if "{{" in text:
        # Catch typos early: an unfilled placeholder would be read aloud by the model.
        raise ValueError(f"{path.name} still has an unfilled placeholder: {text[text.index('{{'):][:30]}")
    if len(text) > PROMPT_LIMIT:
        raise ValueError(f"Prompt is {len(text)} characters; Deepgram's limit is {PROMPT_LIMIT}.")
    return text


def audio_settings() -> dict:
    return {
        "input": {"encoding": "linear16", "sample_rate": SAMPLE_RATE},
        # container "none" = raw PCM, so we can write the bytes straight to the speaker
        "output": {"encoding": "linear16", "sample_rate": SAMPLE_RATE, "container": "none"},
    }


def greeting_for(memory_row: dict | None) -> str:
    """Personal greeting for a returning caller whose name we know, the standard one otherwise."""
    name = str((memory_row or {}).get("name", "")).split()
    if not name:
        return GREETING
    return f"Hello {name[0]}, welcome back to Riverside Family Clinic. This is Maya. How can I help you today?"


def build_settings(today: date | None = None, prompt_file: Path | None = None, with_tools: bool = True,
                   think_live: bool = False, memory_row: dict | None = None,
                   history: list | None = None) -> dict:
    """The full Settings message: the first thing we send after the WebSocket opens."""
    from kit.memory import memory_prompt_text  # imported here: these modules import from this one
    from kit.tools import tool_definitions
    models = model_names()
    settings = {
        "type": "Settings",
        "tags": ["clinic-demo"],
        "audio": audio_settings(),
        "agent": {
            # agent.language is deprecated in the docs, and the listen model defaults to English.
            "listen": {"provider": {"type": "deepgram", "model": models["listen"]}},
            "think": {
                "provider": {"type": "open_ai", "model": models["think"], "temperature": 0.7},
                "prompt": load_prompt(prompt_file, today, memory_prompt_text(memory_row) if memory_row else ""),
            },
            "speak": {"provider": {"type": "deepgram", "model": models["speak"]}},
            "greeting": RESUME_GREETING if history else greeting_for(memory_row),
        },
    }
    if history:
        # Earlier turns, so a dropped call can continue (developers.deepgram.com/docs/voice-agent-history)
        settings["agent"]["context"] = {"messages": history}
    if with_tools:
        # No "endpoint" key on a function means "client-side": we run it, not Deepgram.
        settings["agent"]["think"]["functions"] = tool_definitions(filler=think_live)
    if think_live:
        # Think Live adds spoken filler during slow tools, but also backchannels, presence checks and
        # frustration detection, so it is opt-in. Needed for the agent_filler_* tool fields.
        settings["agent"]["think_live"] = {"provider": {"type": "deepgram", "version": "v1"}}
    return settings


def minimal_settings() -> dict:
    """The smallest valid Settings message. Used by the self-test to prove the connection works."""
    models = model_names()
    return {
        "type": "Settings",
        "audio": audio_settings(),
        "agent": {
            "listen": {"provider": {"type": "deepgram", "model": models["listen"]}},
            "think": {
                "provider": {"type": "open_ai", "model": models["think"]},
                "prompt": "You are a test agent. Say hello.",
            },
            "speak": {"provider": {"type": "deepgram", "model": models["speak"]}},
        },
    }
