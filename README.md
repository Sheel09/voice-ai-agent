# Riverside Family Clinic: Voice AI Agent Starter Kit

A voice receptionist ("Maya") for a **fictional** clinic, built on the Deepgram Voice Agent API.
You talk into your microphone, and Maya talks back. Everything is a **simulation**: all people,
doctors, phone numbers and appointments are made up, and no real booking ever happens.

## What you need
- Python 3.10 or newer
- A Deepgram API key (free signup at deepgram.com)
- For voice mode: a microphone and speakers. No audio hardware (for example Google Colab)? Text
  and script modes work without it.

## Setup

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

**Windows (PowerShell)**
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Then open `.env` in a text editor and paste your key after `DEEPGRAM_API_KEY=`.
The key lives only in `.env`. Never share that file or commit it (`.gitignore` already skips it).

### About PortAudio (microphone and speaker access)
The `sounddevice` package talks to your sound card through a small system library called PortAudio.
On Windows and macOS it is bundled with `pip install`, so nothing extra is needed. On Linux,
install it first: `sudo apt install libportaudio2` (Debian/Ubuntu). If `import sounddevice` fails
with a "PortAudio library not found" error, that is the cause. No microphone? Skip it and use
`--text` or `--script` modes later.

## Create the fictional database
```bash
python make_data.py
```
This builds `data/clinic.xlsx` (doctors, slots for the next 14 days, two sample appointments
BK301 and BK302, three sample customers). You can open it in Excel to look around. Run it again
any time for a fresh copy; it asks first if the file holds extra call data.

## Check your setup (the self-test)
```bash
python -m kit.selftest
```
It prints one line per check:

| Line | Meaning |
|------|---------|
| `PASS` | All good |
| `WARN` | Not a blocker (for example, no microphone, so use text mode) |
| `FAIL` | Fix it. A `-> Fix:` line under it says how |

It checks your Python version, the installed packages, that your key is set (the key is never
printed), the workbook, your audio devices, and finally a real connection to Deepgram.

## Run the tests
```bash
python -m pytest
```
Tests run offline and need no API key.

## Project layout
```
agent.py      entry point (arrives in a later phase)
kit/          the code you will read: settings, session, audio, sheets, tools ...
prompts/      versioned prompts for Maya
data/         clinic.xlsx (generated, not committed)
transcripts/  one .jsonl per call (not committed)
tests/        pytest tests
```
