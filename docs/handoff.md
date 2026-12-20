# Human handoff: what this kit does, and what a real one would add

## What happens in this kit
When Maya calls `transfer_to_human`, the kit does exactly three things, and nothing else:

1. **Prints a block** in your terminal that starts with
   `HANDOFF (simulated): no call is transferred and nothing is sent to anyone`.
2. **Writes one row** to the `handoffs` sheet of `data/clinic.xlsx`.
3. **Ends the call** after Maya has said goodbye.

The block and the row hold the *handoff packet*: the call id, the caller's number (or `unknown`), the reason
(one of seven: `caller_requested`, `out_of_scope`, `frustrated_caller`, `repeated_failure`, `tool_error`,
`medical_concern`, `verification_failed`), Maya's one-sentence summary, the last six conversation turns, and the
tools called so far with any errors. Phone numbers that appear in the conversation text are replaced by
`[number removed]`. Only the caller's own number is kept, in its own field.

**No person is contacted. No call is moved. No email, message or ticket is created.** Maya's closing line says so:
"In a real deployment, this is where your call would be handed over."

## What a real deployment would have to add
None of the following exists in this kit. It is a list of the things you would need to build or buy.

| Piece | What it would do |
|---|---|
| **Telephony or contact-centre integration** | Move the live call to a person. This is usually a *warm transfer* (the agent stays on the line until a human picks up) or a *cold transfer* (the call is simply forwarded). It needs a phone platform the agent is connected to. |
| **Delivering the packet** | Show the packet on the staff member's screen at the moment they answer, through a helpdesk or contact-centre system, so the caller does not have to repeat themselves. |
| **Queueing and routing** | Decide who gets the call (the right team, language or skill) and what happens when everyone is busy: hold music, a position in line, a callback. |
| **Working hours** | The clinic is closed on Sundays and after 5 PM. A real system needs a different path for those times, such as voicemail, a callback request, or an on-call line for emergencies. |
| **Failure handling** | What happens if nobody answers, the transfer fails, or the line drops. The caller must never be left in silence. |
| **Consent and privacy** | Rules for what may be passed on, how long it is stored, and who may see it. This kit stores only fictional data and removes phone numbers from free text, which is far short of a real policy. |
| **Emergencies** | Maya tells the caller to call their local emergency number. A real deployment would decide this carefully, with clinical and legal advice, and would not rely on an AI receptionist alone. |

## Why simulate it at all
The decision to hand over is the valuable lesson: *when* should an agent give up, *what* should it pass on, and how
does it say goodbye? You can practise all of that safely. Try it with
`python agent.py --script scripts/handoff_call.txt`, or by asking Maya for a person, then open the `handoffs` sheet.
