# Build your own voice agent (prompt-pack generator)

You describe **your** problem in one short file (a *blueprint*). One command turns it into nine ready-to-paste prompts. You paste them into [Claude Code](https://claude.com/claude-code), one phase at a time, and it builds a working voice agent for your use case on the Deepgram Voice Agent API, with tests.

The method is the one used to build the clinic receptionist in this repo, so you can compare your result with a finished example at every step.

```
blueprint.yaml  --make_prompts.py-->  PROMPT_PACK.md + 9 prompt files  --paste, one at a time-->  Claude Code  -->  your agent
```

## Before you start

You need Python 3.10+, [Claude Code](https://claude.com/claude-code), and a [Deepgram](https://deepgram.com) API key (free signup) for the built agent. No microphone? Every phase also works in a text mode.

## Quick start (5 steps)

1. `pip install pyyaml`
2. `cp blueprint.template.yaml my_blueprint.yaml`, then replace every `<<fill me>>`. Copy ideas from `blueprint.clinic.yaml` and `blueprint.helpdesk.yaml`. See "How to fill the blueprint" below.
3. `python make_prompts.py my_blueprint.yaml --check` until it prints `Blueprint OK`. It tells you exactly what is missing or inconsistent.
4. `python make_prompts.py my_blueprint.yaml` writes `out/<slug>/PROMPT_PACK.md` (annotated: what each phase teaches, a demo line, and a "Done when" checklist) and `out/<slug>/prompts/00_master.txt` ... `08_phase7_analytics.txt` (plain text, one per phase).
5. Make an **empty folder**, `git init`, and start Claude Code in it.
   - Paste `00_master.txt` once. Claude Code should list its plan and wait.
   - Paste `01_...` (phase 0). When it finishes, check its "Done when" list, then `git commit` and `git tag phase-0`.
   - Repeat for `02_...` to `08_...`. **One phase at a time. Do not skip the checks.**

Want to see the result before writing anything? Open `examples/clinic-demo/PROMPT_PACK.md` or `examples/helpdesk-demo/PROMPT_PACK.md`.

## What you build, phase by phase

| Phase | Adds | You will see |
|---|---|---|
| 0 | Fictional Excel workbook, setup self-test | Every setup problem listed with its fix |
| 1 | A voice agent that only talks | Talk to it (`--text`, `--script` or voice) |
| 2 | Read tools | The agent looks real rows up (`TOOL ->` / `TOOL <-`) |
| 3 | Write tools behind a confirmation gate | Read-back, a clear yes, one row, no duplicates |
| 4 | Failures and edge cases (a chaos switch) | The agent stays honest when tools break |
| 5 | Human handoff (simulated, nothing is sent) | A handoff packet and a `handoffs` row |
| 6 | Memory across calls | A returning caller is greeted by name |
| 7 | Analytics and acceptance tests | A report, and your cases as runnable scenarios |

Everything is a simulation with fictional data. No real call is transferred and no real record is created.

## How to fill the blueprint

| Your material | Blueprint section | Becomes |
|---|---|---|
| The problem and who calls | `problem`, `business` | The master prompt and the phase 1 system prompt |
| 2 or 3 requirements | `requirements[].flow` | The caller journey in the master prompt |
| Acceptance cases | `requirements[].acceptance` | One passing scenario each in phase 7 |
| Negative cases | `requirements[].negative` | One "must not happen" scenario each in phase 7 |
| The data you need | `sheets` | The workbook built in phase 0 (exactly one sheet is the `target` that receives new records) |
| The actions you need | `tools` (`kind: read` or `write`) | Phase 2 (reads) and phase 3 (writes with a confirmation gate) |
| What breaks | `edge_cases`, `business_rules` | Phase 4 rules, the edge-case handout and tests |
| When a person takes over | `escalation` | Phase 5 handoff |
| What to remember about a caller | `memory` | Phase 6 |

Tips for good answers:
- Keep it **short and concrete**. The prompts are only as good as the blueprint.
- Pick one domain with a clear "record" the agent creates: a booking, a ticket, an order.
- Write acceptance cases you could check by looking at a spreadsheet ("exactly one new row, slot flipped to booked").
- Write at least one **negative** case per requirement ("no row is written when the date is invalid").
- Make up all data. Never put real people, numbers or customers in a blueprint.

## Rules the checker enforces

- 1 to 5 requirements (2 or 3 is ideal), each with a flow, at least one acceptance case and at least one negative case.
- Exactly one `target` sheet, at least one read tool and one write tool, and a write tool that writes to the target sheet.
- Every tool a requirement mentions exists, every sheet a tool mentions exists, and every tool has a `success` status.
- `code_prefix` is 2 or 3 capital letters, and `greeting_returning` contains `{name}`.
- No `<<fill me>>` left. A value that contains a colon must be in double quotes.
- The tools `transfer_to_human`, `save_call_summary`, `log_call_outcome` and the sheets `customers`, `calls`, `handoffs` are added for you in phases 5 to 7, so do not define them yourself.

It only warns (does not stop) when a write tool has no idempotency rule, no `error` status, or no "Only after ..." trigger.

## What is in this folder

| File | What it is |
|---|---|
| `blueprint.template.yaml` | The blank form. Copy it. |
| `blueprint.clinic.yaml` | A finished example: clinic appointment booking (the agent in the rest of this repo). |
| `blueprint.helpdesk.yaml` | A second finished example: IT helpdesk tickets, to show the method works for another domain. |
| `make_prompts.py` | The generator. It only fills templates: no API call, and it runs no generated code. |
| `templates/` | The nine phase prompts with `[[PLACEHOLDERS]]`. Edit them to change the method for everyone. |
| `examples/` | Generated output for both examples. |
| `tests/` | Tests for the generator (`python -m pytest tests -q`). |

Regenerate the examples after editing a template: `python make_prompts.py blueprint.clinic.yaml --out examples` (and the same for helpdesk). A test fails if they are out of date.

## Limits to remember

- The prompts tell Claude Code to verify Deepgram message shapes against the official docs and to report what it could not verify. Read that report, and run `python -m kit.selftest` in your built project before trying a live call.
- The generated prompts include a few lessons learned from a real run (for example, Deepgram rejects the tool "filler" fields unless Think Live is on, and without headphones the agent can hear itself). Deepgram's API can change, so the docs win over these notes.
- The result is a simulation for learning. Turning it into a real phone agent needs telephony, privacy, security and clinical or legal review that this kit does not cover.
- Editing `templates/*.md` changes the method. Keep the `[[NAME]]` placeholders. A name the generator does not know stops the run with an error.
