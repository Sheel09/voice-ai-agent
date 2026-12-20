# Analytics: what we measure and how

> **Warning: some of these numbers are the agent's own opinion.**
> `intent` and `outcome` come from the `log_call_outcome` tool, which the language model fills in from memory of the
> conversation. Models can be wrong, optimistic, or forget to call it. Treat `completed` as "Maya says it went well",
> not as proof. The measurements we take ourselves (duration, tools, errors, latency, escalation) are more reliable.
> The transcript notes every case where the agent's report disagrees with what the tools show
> (`analytics_note` entries, and an `analytics:` line on screen).

## One row per call (the `calls` sheet)

Written when the call ends, even after Ctrl+C or a dropped connection. A call that never connected writes nothing.
The same row is also saved in the call's transcript (`source: analytics`), in case the sheet is locked.

| Column | What it is | How it is calculated | Reliable? |
|---|---|---|---|
| `call_id` | The call's identifier | Deepgram's `request_id` from the `Welcome` message. The same id is used in the `handoffs` sheet | Yes |
| `caller_phone` | The caller | The mock caller ID from `--caller` (last ten digits), or `unknown` | Yes |
| `started_at` | Start time | Local clock when `Welcome` arrived | Yes |
| `duration_s` | Length of the call | End time minus start time, in seconds (one decimal) | Yes |
| `intent` | What the caller wanted: `book`, `reschedule`, `cancel`, `lookup`, `info`, `other` | What the agent reported, else **observed** (rules below) | **Agent's opinion** |
| `outcome` | How it ended: `completed`, `abandoned`, `escalated`, `failed` | What the agent reported, else **observed** (rules below) | **Agent's opinion** |
| `tools_used` | Every tool call, in order, with its result status | `name:status` joined by commas, for example `check_availability:success,book_appointment:slot_unavailable` | Yes |
| `tool_errors` | Tool calls that failed | Calls with a failure reason: an error status, a timeout, an unreadable answer, or bad arguments. An ordinary refusal such as "closed on Sunday" or "code not found" is **not** an error | Yes |
| `avg_latency_s` | How fast Maya answered | Mean of the `total_latency` values in Deepgram's `LatencyReport` messages for this call. Empty if there were none. The other fields (`stt_latency`, `tts_latency`, ...) stay in the transcript | Yes (as reported by Deepgram) |
| `escalated` | Was the call handed to staff | True if `transfer_to_human` returned success. This is observed, not reported | Yes |
| `turns` | How many times the caller spoke | Count of caller turns (typed or spoken lines) | Yes |

`turns` is a column added in phase 7. If your workbook is older, run `python make_data.py --yes` (this resets all data)
or add a `turns` column by hand; without it the row is still saved, just without that value.

### When the agent does not report intent or outcome

If `log_call_outcome` was never called (or only one of the two values was given), the missing value is filled in from
the tools that ran. Bookkeeping tools (`save_call_summary`, `log_call_outcome`) are ignored.

**Intent** is the intent of the *last* tool call that shows what the caller wanted:

| Last such call | Intent |
|---|---|
| `book_appointment` or `check_availability` | `book` (checking availability counts as the start of a booking) |
| `reschedule_appointment` | `reschedule` |
| `cancel_appointment` | `cancel` |
| `check_appointment` | `lookup` |
| none, and the call was handed to staff | `other` |
| none, and it was not | `info` |

**Outcome** is the first rule that matches:

| # | Rule | Outcome |
|---|---|---|
| 1 | a handoff to staff succeeded | `escalated` |
| 2 | a book, reschedule or cancel call succeeded | `completed` |
| 3 | any tool failed (see `tool_errors`) | `failed` |
| 4 | a look-up of a confirmation code succeeded | `completed` |
| 5 | no tool was needed and the caller said something | `completed` (an information call) |
| 6 | anything else: they only checked availability, a request was refused, or nobody spoke | `abandoned` |

## The report (`python -m analytics.report`)

Prints a summary and saves `data/analytics_report.xlsx` (a summary sheet, a table with a stacked bar chart of outcomes
by intent, and the slowest calls). With no calls recorded it says so and saves a report that says so.

| Metric | How it is calculated |
|---|---|
| Total calls | Number of rows in `calls` |
| Completion rate | Rows with `outcome = completed` divided by total calls |
| Escalation rate | Rows with `escalated = TRUE` divided by total calls |
| Tool error rate | Sum of `tool_errors` divided by the number of tool calls in `tools_used`, over all calls. Counts bookkeeping tools too. `n/a` if no tools were called |
| Average latency | Mean of the per-call `avg_latency_s` values (a call with no latency data is left out). It is an average of averages, so a long call counts the same as a short one |
| 90th percentile latency | The same per-call values, with linear interpolation between the two nearest values (like numpy's default). With few calls this is close to the maximum, so do not read much into it |
| Outcomes by intent | A count of calls for every intent and outcome pair. Labels not in the lists (a hand-edited sheet) are counted under `other` / `failed` so nothing disappears |
| Five slowest calls | The five largest `avg_latency_s` values, with call id, intent and outcome |

A rate with nothing to divide by is shown as `n/a`, never as `0%`.

## Acceptance scenarios (`python -m tests.run_scenarios`)

Scripted callers (`tests/scenarios.yaml`) run through the real `agent.py` in `--script` mode on a **copy** of the workbook.
The runner then checks only **which tools were called** and **what changed in the workbook**, never the agent's
wording, because wording changes from run to run while "a booking was written on a Sunday" is a bug every time.

* Without `--fake` it uses the real Deepgram connection and your API key. Each scenario is a real call.
* With `--fake` it uses a local fake server whose pretend model makes exactly the tool calls each scenario lists. This
  checks our own code (tools, sheets, analytics, the runner), **not the real model**. Use it for CI.
* A scenario fails if an unexpected booking, change, cancellation or handoff succeeds, even if every expected call was made.
