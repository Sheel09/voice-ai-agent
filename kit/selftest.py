"""Self-test: run `python -m kit.selftest` to check your setup before you start.

Each check prints PASS, WARN or FAIL. A FAIL always comes with a plain-language fix.
The API key is never printed.
"""
import asyncio
import importlib
import json
import sys

from kit.settings import AGENT_URL, PROJECT_ROOT, auth_headers, load_api_key, minimal_settings

CLINIC_FILE = PROJECT_ROOT / "data" / "clinic.xlsx"
REQUIRED_PACKAGES = ["websockets", "sounddevice", "openpyxl", "dotenv", "yaml", "pytest"]
REQUIRED_SHEETS = ["doctors", "slots", "appointments", "customers", "calls", "handoffs"]
HANDSHAKE_TIMEOUT_S = 10

# A check returns (status, message, fix). `fix` is only shown when status is not PASS.
Result = tuple[str, str, str]


def check_python() -> Result:
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info >= (3, 10):
        return "PASS", f"Python {version}", ""
    return "FAIL", f"Python {version} is too old (need 3.10 or newer)", \
        "Install Python 3.10+ from python.org, then recreate your virtual environment."


def check_packages() -> Result:
    broken = []
    for name in REQUIRED_PACKAGES:
        try:
            importlib.import_module(name)
        except Exception as error:  # sounddevice raises OSError when PortAudio is missing
            broken.append(f"{name} ({type(error).__name__})")
    if not broken:
        return "PASS", "All required packages import", ""
    return "FAIL", "Cannot import: " + ", ".join(broken), \
        "Run: pip install -r requirements.txt  (for sounddevice errors see the PortAudio note in README.md)"


def check_websockets_version() -> Result:
    try:
        import websockets
        major = int(websockets.__version__.split(".")[0])
    except Exception:
        return "FAIL", "websockets is not installed", "Run: pip install -r requirements.txt"
    if major >= 14:
        return "PASS", f"websockets {websockets.__version__} (need 14 or newer)", ""
    return "FAIL", f"websockets {websockets.__version__} is too old", "Run: pip install -U 'websockets>=14'"


def check_api_key() -> Result:
    if load_api_key():
        return "PASS", "DEEPGRAM_API_KEY is set in .env (value hidden)", ""
    return "FAIL", "DEEPGRAM_API_KEY is missing or empty", \
        "Copy .env.example to .env, then paste your key after DEEPGRAM_API_KEY= (no quotes, no spaces)."


def check_workbook() -> Result:
    if not CLINIC_FILE.exists():
        return "FAIL", "data/clinic.xlsx not found", "Run: python make_data.py"
    try:
        from openpyxl import load_workbook
        wb = load_workbook(CLINIC_FILE, read_only=True)
        names = wb.sheetnames
        wb.close()
    except Exception as error:
        return "FAIL", f"data/clinic.xlsx cannot be opened ({type(error).__name__})", \
            "Delete it and run: python make_data.py"
    missing = [s for s in REQUIRED_SHEETS if s not in names]
    if missing:
        return "FAIL", "clinic.xlsx is missing sheets: " + ", ".join(missing), \
            "Run: python make_data.py  (answer 'y' to overwrite)"
    return "PASS", f"clinic.xlsx opens with all {len(REQUIRED_SHEETS)} sheets", ""


def check_audio() -> Result:
    """Missing audio is only a WARN: --text and --script modes need no hardware."""
    try:
        import sounddevice as sd
        mic = sd.query_devices(kind="input")["name"]
        speaker = sd.query_devices(kind="output")["name"]
    except Exception as error:
        return "WARN", f"No usable audio device found ({type(error).__name__})", \
            "Fine for --text and --script modes. For voice: plug in a mic and speaker, " \
            "and check the PortAudio note in README.md."
    return "PASS", f"Default microphone: {mic} | Default speaker: {speaker}", ""


async def _handshake(api_key: str) -> None:
    """Connect, wait for Welcome, send Settings, wait for SettingsApplied."""
    from websockets.asyncio.client import connect

    async with connect(AGENT_URL, additional_headers=auth_headers(api_key), open_timeout=HANDSHAKE_TIMEOUT_S) as ws:
        await _wait_for(ws, "Welcome")
        await ws.send(json.dumps(minimal_settings()))
        await _wait_for(ws, "SettingsApplied")


async def _wait_for(ws, wanted: str) -> None:
    """Read messages until `wanted` arrives, or give up after a timeout."""
    # wait_for (not asyncio.timeout) so this also runs on Python 3.10
    await asyncio.wait_for(_read_until(ws, wanted), HANDSHAKE_TIMEOUT_S)


async def _read_until(ws, wanted: str) -> None:
    """Raises if the server sends an Error or closes the connection first."""
    async for message in ws:
        if isinstance(message, bytes):
            continue  # audio frame, not what we are waiting for
        data = json.loads(message)
        if data.get("type") == wanted:
            return
        if data.get("type") == "Error":
            raise RuntimeError(f"Deepgram error {data.get('code')}: {data.get('description')}")
    raise ConnectionError("connection closed before " + wanted)


def check_handshake() -> Result:
    api_key = load_api_key()
    if not api_key:
        return "FAIL", "Deepgram handshake skipped: no API key", "Fix the .env check above first."
    try:
        asyncio.run(_handshake(api_key))
    except Exception as error:
        return "FAIL", "Deepgram handshake failed: " + _explain(error)[0], _explain(error)[1]
    return "PASS", "Deepgram handshake: Welcome and SettingsApplied received", ""


def _explain(error: Exception) -> tuple[str, str]:
    """Turn a networking exception into (what happened, likely fix)."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if status in (401, 403):
        return f"server said HTTP {status} (key rejected)", \
            "Your API key is wrong or expired. Create a new one in the Deepgram console and update .env."
    if status:
        return f"server said HTTP {status}", "Try again in a minute; if it persists check status.deepgram.com."
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "timed out waiting for Deepgram", \
            "Check your internet connection. Firewalls or VPNs sometimes block WebSockets."
    if isinstance(error, OSError):
        return f"cannot reach agent.deepgram.com ({type(error).__name__})", \
            "Check your internet connection, VPN or proxy."
    return f"{type(error).__name__}: {error}", \
        "Re-run with a stable connection. If it repeats, share this line with your instructor."


CHECKS = [check_python, check_packages, check_websockets_version, check_api_key,
          check_workbook, check_audio, check_handshake]


def main() -> int:
    failures = 0
    for check in CHECKS:
        status, message, fix = check()
        print(f"{status:<5} {message}")
        if status != "PASS" and fix:
            print(f"      -> Fix: {fix}")
        failures += status == "FAIL"
    print()
    print("All required checks passed." if not failures else f"{failures} check(s) failed. Fix them in order, top to bottom.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
