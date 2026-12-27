TITLE: Phase 0: Scaffold, fictional workbook, self-test
TEACHES: Fix the environment before you start. A workbook is a whole backend, and a self-test makes every setup problem visible with its fix.
DEMO: Run the self-test, then open the workbook in Excel and look at the sheets.
DONE_WHEN:
- python -m kit.selftest prints PASS or WARN for every line, and a FAIL line says how to fix it
- python make_data.py creates [[WORKBOOK]] with the sheets listed below
- python -m pytest passes
- git commit, then git tag phase-0
---
PHASE 0: scaffold, workbook and self-test. No Deepgram connection beyond a handshake check.

Create:
- .env.example (DEEPGRAM_API_KEY=), .gitignore (.env, .venv, __pycache__, .pytest_cache, transcripts/* except .gitkeep, the generated workbook), requirements.txt, pytest.ini, data/.gitkeep, transcripts/.gitkeep, prompts/.gitkeep
- kit/settings.py: read the key from .env (never print it), Deepgram URL and auth header, model names with .env overrides (defaults nova-3, a small OpenAI model, aura-2-thalia-en), friendly date helper
- make_data.py: builds [[WORKBOOK]]. Python 3.10+, openpyxl, bold header row, sensible column widths. Deterministic: running it twice on the same day gives the same file. Dates are relative to today so the demo never goes stale. `--yes` overwrites without asking; without it, ask first if the file holds extra call data.
- kit/selftest.py: one line per check, PASS / WARN / FAIL, and a "-> Fix:" line under every FAIL. Checks: Python version, installed packages, key set (never print it), workbook exists and has the right sheets, audio devices (WARN only if missing: text mode still works; on Linux mention libportaudio2), and a real connection to Deepgram (open the socket, wait for Welcome, close).
- tests/test_make_data.py
- README.md: plain-language setup for macOS/Linux and Windows PowerShell, the PortAudio note, how to run the self-test.

The workbook (create exactly these sheets now; later phases add handoffs, customers and calls):

[[SHEETS_TABLE]]

The "target" sheet ([[TARGET_SHEET]]) receives new [[RECORD]] rows. Its columns are: [[TARGET_COLUMNS]]. Seed it with a few fictional rows whose codes continue a sequence like [[CODE_EXAMPLE]], [[PREFIX]]302. Every row is fictional.

One case must be reproducible live in every demo: [[DEMO_EDGE_CASE]]. Make make_data.py seed the data so that case is always true, and add a test that proves it.

Business rules the data and later tools must respect:
[[BUSINESS_RULES]]

[[CLOSING_RULES]]
