TITLE: Phase 7: Analytics and acceptance tests
TEACHES: Measure behaviour, not wording. Every call becomes a row, and your acceptance and negative cases become runnable scenarios.
DEMO: Make a few calls, run the report, then run the scenarios offline and (with your key) against the real model.
DONE_WHEN:
- Every call adds one row to the calls sheet
- python -m analytics.report prints the numbers and saves data/analytics_report.xlsx
- python -m tests.run_scenarios --fake passes offline, with no key
- python -m tests.run_scenarios runs the same scenarios against Deepgram and reports PASS or FAIL per scenario
- docs/analytics.md says which numbers are only the agent's own opinion
- python -m pytest passes
- git commit, then git tag phase-7
---
PHASE 7: analytics and acceptance tests.

Create or extend:
- make_data.py and kit/sheets.py: add the "calls" sheet with columns: call_id, caller_id, started_at, duration_s, intent, outcome, tools_used, tool_errors, avg_latency_s, escalated, turns.
- kit/analytics.py: build one calls row per call from the events the client saw (turns, tool calls and their errors, LatencyReport values, whether a handoff happened). Write it when the call ends, also after Ctrl+C or a dropped connection.
- kit/tools.py: log_call_outcome(intent, outcome), "defer_until_eot": true. intent is one of: [[INTENTS]]. outcome is one of completed, abandoned, escalated, failed. The agent calls it once, quietly, right before goodbye and before a handoff, and reports honestly (completed only if a tool result said success). The transcript must flag when the logged outcome disagrees with the tool results.
- prompts/prompt_v7.md: prompt v6 plus the logging instruction (never mention the logging; say nothing if it fails).
- analytics/report.py: `python -m analytics.report` prints completion rate, escalation rate, average duration, average latency, tool error rate and counts by intent, and saves data/analytics_report.xlsx with a chart.
- docs/analytics.md: explain every number, and warn which are the agent's own opinion (intent and outcome) and which the client measured itself.
- tests/scenarios.yaml and tests/run_scenarios.py:
  - A scenario has: name, caller, optional chaos, caller lines (one per turn), and an expectation: tools_called (in order; extra reads between are fine; "name" matches any result, "name:status" a specific one, "a|b" either), must_not_call, and sheet_assertions (for example rows added to [[TARGET_SHEET]], handoffs rows added).
  - The runner judges ONLY tool calls and workbook changes, never the agent's wording. An unexpected successful write or handoff always fails a scenario.
  - `--fake` runs against the local fake server with a pretend model that does exactly what each scenario's fake_calls say. That checks our code (tools, sheets, analytics, the runner), not the model. Without --fake it uses the real connection and your key.
  - Each run uses a temporary copy of the workbook so your own data is untouched.

Turn these cases into scenarios, one acceptance or negative scenario each (the blueprint's own cases):

[[SCENARIO_CASES]]

Plus these fixed scenarios:
- the live demo edge case: [[DEMO_EDGE_CASE]]
- the caller asks for a person: transfer_to_human succeeds, one handoffs row, no [[RECORD]] written
- a returning caller ([[CALLER_KEY_EXAMPLE]]) is greeted and nothing else is written
- --chaos error: the agent escalates after the second failure and writes no [[RECORD]]
- an out-of-scope request uses no tools that change anything

[[CLOSING_RULES]]
