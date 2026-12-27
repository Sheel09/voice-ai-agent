TITLE: Phase 4: Failures and edge cases
TEACHES: Break the agent on purpose. Every failure needs a safe, honest response, and each one is handled in a known layer: prompt, tool or client.
DEMO: Run --chaos error, then --chaos locked, and watch the agent apologise without claiming anything was done.
DONE_WHEN:
- Each chaos mode (locked, slow, error, flaky, garbage) behaves as listed below and shows a banner
- A failure prints a !! line on screen and a failure entry in the transcript
- docs/edge_cases.md lists every edge case, who handles it and how to trigger it
- Without --headphones the mic is muted while the agent speaks
- python -m pytest passes
- git commit, then git tag phase-4
---
PHASE 4: when things break.

Create or extend:
- Chaos switch: `--chaos MODE` (also settable with the CHAOS_MODE environment variable), implemented in the client so tools can be broken on purpose. Print a banner naming the active mode.
  - locked: writes fail as if the workbook were open in Excel (status error, reason workbook_locked)
  - slow: every tool waits six seconds
  - error: every tool returns status error
  - flaky: the first call fails, a retry works
  - garbage: one tool answer is not valid JSON
- `--tool-timeout SECONDS` (default 8): if a tool is too slow, answer with an error result saying the system took too long.
- Make failures visible: a "!! TOOL FAILED (tool_name): reason" line, and a "failure" entry in the transcript.
- Handle broken tool arguments (invalid_request), a FunctionCallCancelled message (drop the half-finished call, send nothing), a Deepgram Error message (plain-English hint, exit code 1) and a dropped connection (plain message, exit code 1).
- Echo guard: unless --headphones is given, send silence instead of microphone audio while the agent is speaking, so it does not hear itself. With --headphones the mic stays open and the caller can interrupt.
- prompts/prompt_v4.md: prompt v3 plus an "Edge cases and failure handling" section (below).
- docs/edge_cases.md: a teaching handout with the table below, plus the generic rows underneath it. Say for each which layer handles it (Prompt = the language model decides the words; Tool = Python rules the model cannot talk its way around; Client = Python that keeps the call alive).
- tests for every chaos mode, the timeout, malformed arguments, cancel, the error message and the echo guard.

Domain edge cases (put these in the table and in the prompt or tool as the "Where" column says):

[[EDGE_CASE_TABLE]]

Generic edge cases to add to the same handout:
- Unclear audio: never guess a name, date or code; ask the caller to repeat or spell it. (Prompt)
- The caller changes their mind: accept it, forget the old details, read back the new ones. (Prompt)
- Several requests at once: take them one at a time. (Prompt)
- An unrelated question: politely redirect. (Prompt)
- A tool is slow: say "one moment please" once. (Prompt)
- A result with an error status or one that cannot be read: apologise, never say anything was done, retry the same request once without asking the caller to confirm again; if it fails again, offer a person (a real handoff arrives in phase 5). (Prompt)
- Real personal data shared by the caller: ask kindly for made-up details. (Prompt)
- "Are you a person?" It says plainly it is an AI assistant and that this is a demo. (Prompt)

Prompt v4 section "Edge cases and failure handling": turn the rows above into short rules.

[[CLOSING_RULES]]
