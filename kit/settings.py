"""Shared configuration: where Deepgram lives, and how we read the API key."""
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Global Voice Agent endpoint (developers.deepgram.com/docs/build-a-voice-agent)
AGENT_URL = "wss://agent.deepgram.com/v1/agent/converse"


def load_api_key() -> str:
    """Read DEEPGRAM_API_KEY from .env. Returns '' if missing. Never print the result."""
    load_dotenv(PROJECT_ROOT / ".env")
    return os.getenv("DEEPGRAM_API_KEY", "").strip()


def auth_headers(api_key: str) -> dict:
    # Deepgram expects "Token <key>" (not "Bearer") for API keys.
    return {"Authorization": f"Token {api_key}"}


def minimal_settings() -> dict:
    """The smallest valid Settings message: enough to prove the connection works.

    The full version (prompt, tools, greeting) arrives in a later phase.
    """
    return {
        "type": "Settings",
        "audio": {
            "input": {"encoding": "linear16", "sample_rate": 24000},
            "output": {"encoding": "linear16", "sample_rate": 24000, "container": "none"},
        },
        "agent": {
            "language": "en",
            "listen": {"provider": {"type": "deepgram", "model": "nova-3"}},
            "think": {
                "provider": {"type": "open_ai", "model": "gpt-4o-mini", "temperature": 0.7},
                "prompt": "You are a test agent. Say hello.",
            },
            "speak": {"provider": {"type": "deepgram", "model": "aura-2-thalia-en"}},
        },
    }
