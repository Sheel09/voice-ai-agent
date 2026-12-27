# Riverside Family Clinic: Voice AI Agent Starter Kit

> **Want to build your own voice agent for a different use case?** See [`build-your-own/`](build-your-own/README.md): describe your problem in one blueprint file and generate the phase-by-phase prompts for Claude Code. This clinic agent is the worked example. Each build phase is also a branch: `phase-0` ... `phase-7`.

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

## Talk to Maya

Put your key in `.env` first (see Setup), then pick a mode:

| Command | What it does |
|---------|--------------|
| `python agent.py` | **Voice.** Speak into your microphone, Maya answers through your speaker. Press Ctrl+C to hang up. The mic is muted while Maya talks (so she cannot hear herself through laptop speakers): wait for her to finish before you speak. |
| `python agent.py --headphones` | Voice with headphones on: the mic stays open, so you can interrupt Maya mid-sentence. |
| `python agent.py --text` | **Typing.** You type what the caller says, Maya's replies print as text. Type `/quit` to end. No audio hardware needed. |
| `python agent.py --script scripts/first_call.txt` | **Replay.** Plays the caller lines from a file, one per line (blank lines and `#` comments are ignored). Works in Google Colab. |
| `--prompt v1` / `--prompt v2` / `--prompt path/to/file.md` | Choose the prompt (default v7). v1 knows no schedule, v2 can only read it, v3 can also book, v4 adds edge-case and failure handling, v5 adds the simulated human handoff, v6 adds memory across calls, v7 adds call logging for analytics. Add `--no-tools` to compare Maya with and without tools. |
| `--caller NUMBER` | A **mock caller ID**: stands in for the number a real phone line would give. Maya remembers callers between calls (try `9000000001`). Without it the caller is unknown and nothing is remembered. |
| `--resume last` | Continue a dropped call: replays the last transcript into Maya's context. |
| `--chaos MODE` | Break the tools on purpose to practise failure handling: `locked`, `slow`, `error`, `flaky` or `garbage` (also settable with the `CHAOS_MODE` environment variable). A banner shows which mode is active. |
| `--tool-timeout SECONDS` | How long to wait for a tool before giving up (default 8). Try `--chaos slow --tool-timeout 2`. |
| `--think-live` | Turns on Deepgram's Think Live (spoken filler while a tool runs). Off by default: it also adds backchannels and presence checks, and it has not been tried against the live server here. |
| add `--verbose` | Also prints the type of every message from Deepgram, which is handy for learning the protocol. |

On screen you will see `CALLER:` and `MAYA:` lines, plus short `[bracketed]` notes for events such as
"settings applied" or "caller started speaking". Every call is also saved as one JSON line per
event in `transcripts/` (this folder is not committed).

### What Maya can do now (phase 3)
Maya has five tools backed by `data/clinic.xlsx`. **Reads:**
- `check_availability`: free times for a doctor on a day (up to five; she offers at most three).
- `check_appointment`: look up an appointment by confirmation code, such as BK301.

**Writes** (she reads the details back and waits for a clear "yes" first):
- `book_appointment`, `reschedule_appointment`, `cancel_appointment`. These change the workbook:
  a new row in `appointments`, and the matching `slots` row flips between `free` and `booked`.
  Confirmation codes continue the sequence (BK303, BK304 ...). Every booking is a **demonstration**.

Run `python make_data.py --yes` any time to reset the workbook. Use `--caller 9000000003` to save a
(fictional) phone number on bookings. **Close `clinic.xlsx` in Excel while a call is running**, or
writes will fail with a "workbook is locked" message (Windows locks open files).
 In the terminal you will see `TOOL ->` (what Maya
asked for) and `TOOL <-` (what the tool answered) lines. Try `python agent.py --script scripts/availability_call.txt` or `scripts/booking_call.txt`.
The schedule covers the next 14 days from the day you ran `make_data.py`; if Maya says the data is out
of date, run `python make_data.py --yes`.

### Analytics and acceptance tests
Every call adds one row to the `calls` sheet (duration, tools used, errors, latency, outcome). Then:

```
python -m analytics.report               # print the numbers and save data/analytics_report.xlsx
python -m tests.run_scenarios --fake     # run the scripted scenarios offline (checks our code, not the model)
python -m tests.run_scenarios            # run them for real against Deepgram (uses your key and the model)
```
`docs/analytics.md` explains every number, and warns which ones are only the agent's own opinion.

### Memory across calls
Run `python agent.py --caller 9000000001` and Maya greets Aarav by name and knows what happened last time.
At the end of each call she saves a one-sentence summary to the `customers` sheet (or the client saves a fallback
if she forgot). `docs/memory.md` shows the three memory layers and what is stored.

### Asking for a person (simulated)
Say "I'd like to talk to someone" and Maya calls `transfer_to_human`. The terminal prints a block starting
`HANDOFF (simulated): no call is transferred and nothing is sent to anyone`, a row is added to the `handoffs`
sheet, and the call ends after she says goodbye. Nobody is contacted. `docs/handoff.md` explains what a real
handoff would need.

### When things go wrong
Failures are made visible: a `!!` line on screen (for example `!! TOOL FAILED (book_appointment): workbook_locked`)
and a `failure` entry in the transcript with the tool name and the reason. If Deepgram sends an error, or the
connection drops, the program says so in plain words and exits with code 1.
`docs/edge_cases.md` is a handout listing every edge case, who handles it, and how to trigger it.

## Run the tests
```bash
python -m pytest
```
Tests run offline and need no API key.

## Project layout
```
agent.py      entry point: voice, --text and --script modes
scripts/      sample caller scripts for --script
kit/          the code you will read: settings, session, audio, sheets (Excel), tools ...
prompts/      versioned prompts for Maya
data/         clinic.xlsx (generated, not committed)
transcripts/  one .jsonl per call (not committed)
tests/        pytest tests
```
