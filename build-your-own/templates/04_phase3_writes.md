TITLE: Phase 3: Write tools behind a confirmation gate
TEACHES: Writes change the world, so they sit behind a read-back, a clear yes, atomic saves and idempotency.
DEMO: Make a request, answer the read-back with "hmm, maybe" (nothing is written), then say yes. Say the same request twice (one row only). Open the workbook and look at the new row.
DONE_WHEN:
- A clear yes creates exactly one row in [[TARGET_SHEET]] with a new code like [[CODE_EXAMPLE]]; "maybe" creates nothing
- The same request twice creates one row, not two
- The demo edge case ([[DEMO_EDGE_CASE]]) is handled as described, with nothing written
- python -m pytest passes, including tests that a failed write leaves the file unchanged
- git commit, then git tag phase-3
---
PHASE 3: write tools. The agent can now change the workbook, carefully.

Create or extend:
- kit/sheets.py: atomic writes. Write to a temporary copy in the same folder, then os.replace over the original, so a crash never half-writes a row. If the workbook is locked (open in Excel on Windows), raise a clear WorkbookLocked error, and the tool returns status error with reason workbook_locked. Several sheets changed by one tool are saved in ONE atomic write.
- kit/tools.py: the write tools below, with "defer_until_eot": true on each (their effect cannot be undone). New confirmation codes continue the sequence ([[PREFIX]]303, [[PREFIX]]304 ...), never reusing one.
- prompts/prompt_v3.md: prompt v2 plus a "Confirmation gate" section (below).
- tests for every status of every write tool, for idempotency, for "invalid input writes nothing", for atomicity (simulate a failure mid-write and check the file is unchanged), and a session test that follows a full confirmed write.

The write tools:

[[WRITE_TOOLS]]

Business rules the tools must enforce (reject with invalid_request and write nothing):
[[BUSINESS_RULES]]

Prompt v3 confirmation gate (a "Confirmation gate" section)
- Before any write, read back every detail aloud, then ask "Is that correct?" and stop.
- Call a write tool only after a clear yes. A maybe, a correction or silence is not a yes: fix the detail and read it back again.
- Say it is done only after the tool returns status success. Never before.
- After a success, read the confirmation code from the result one character at a time, and say once that it is a demonstration.
- If the result says the request was already done, say so and repeat the code. Never call a write tool twice for one request.
- After any success, ask if there is anything else.

The live demo edge case, which must always work: [[DEMO_EDGE_CASE]]

[[CLOSING_RULES]]
