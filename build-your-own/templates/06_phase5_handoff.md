TITLE: Phase 5: Human handoff (simulated)
TEACHES: Knowing when to give up and handing over with context. Here the handoff is a null handoff: shown, never sent.
DEMO: Ask for a person. A HANDOFF packet prints, a row appears in the handoffs sheet, the call ends politely. Then use --chaos error and watch it escalate after two failures.
DONE_WHEN:
- Asking for a person prints a block starting "HANDOFF (simulated): no call is transferred and nothing is sent to anyone", adds one row to handoffs, and ends the call after the goodbye
- The handoff still works in every --chaos mode
- docs/handoff.md says plainly what a real deployment would add
- python -m pytest passes
- git commit, then git tag phase-5
---
PHASE 5: a simulated human handoff.

Create or extend:
- make_data.py and kit/sheets.py: add the "handoffs" sheet with columns: call_id, caller_id, reason, summary, created_at.
- kit/tools.py: the tool transfer_to_human(reason, summary), "defer_until_eot": true.
  - reason is one of: [[HANDOFF_REASONS]]. Describe each in the parameter description.
  - summary is one short sentence for the person: what the caller needs. No phone numbers.
  - It builds a handoff packet: call id, caller id (or "unknown"), reason, summary, the last six conversation turns, and the tools called so far with any errors. Replace phone numbers in free text with [number removed].
  - It prints a block that starts with "HANDOFF (simulated): no call is transferred and nothing is sent to anyone", saves one row to handoffs (if saving fails the packet is still printed and the tool says saved: false), and returns status success.
- kit/session.py: after the agent has said goodbye following a successful handoff, end the call cleanly. The handoff must still work when every other tool fails (--chaos modes).
- prompts/prompt_v5.md: prompt v4 plus an "Escalation" section (below).
- docs/handoff.md: what the kit does (print, write a row, end the call) and what a real deployment would add (telephony or contact-centre transfer, delivering the packet to the person's screen, queueing and routing, working hours, failure handling, consent and privacy). State that nothing is sent anywhere.
- tests/test_handoff.py.

Escalation section for prompt v5
Hand the caller over with transfer_to_human when:
[[ESCALATION_TRIGGERS]]
- the same step has failed twice, or a tool has given an error twice
- the caller sounds frustrated
Also hand over for anything out of scope:
[[OUT_OF_SCOPE]]
Before the handoff the agent says: "I'll connect you with our team now." Then it calls the tool with the closest reason and a one-sentence summary. After the tool returns it says: "In a real deployment, this is where your call would be handed over." Then goodbye in one short sentence, and nothing else.

Design rule to put in the handout: hand over WITH context. The person should never have to ask the caller to start again.

[[CLOSING_RULES]]
