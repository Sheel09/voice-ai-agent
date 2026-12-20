# Edge cases: what goes wrong and who handles it

A handout for the Riverside Family Clinic voice agent (all data is fictional).
**Where it is handled** tells you which layer to change if you want different behaviour:

- **Prompt** = the instructions in `prompts/prompt_v4.md` (the language model decides what to say)
- **Tool** = Python in `kit/tools.py` (rules the model cannot talk its way around)
- **Client** = Python in `kit/session.py` / `agent.py` (keeps the call alive whatever the tools or network do)

"What the caller hears" is the intended behaviour. The exact words come from the language model, so they vary.
Run the examples with `python agent.py --text` (type the lines) unless a flag is shown. Reset data with `python make_data.py --yes`.

## 1. Input problems

| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| Unclear audio: a name or code is misheard or mumbled | "Sorry, I didn't catch that. Could you spell it for me?" Maya never guesses. | Prompt (section 13) | Voice: mumble your name. Text: type `my name is, uh, mmm` when asked for a name |
| The date cannot be understood | "Which day did you mean?" | Tool (`parse_date` returns `invalid_request` with the accepted formats) | Type `Is Dr. Rao free whenever?` |
| A time that is not on the half-hour grid or is outside 09:00 to 16:30 | "Our appointments run every half hour, the last one at four thirty." Then it offers a nearby time. | Tool (`no slot`) plus prompt (section 13) | Ask to book `Dr. Rao Tuesday at 6 pm`, or `at nine fifteen` |
| The model sends broken tool arguments (not valid JSON) | The caller notices nothing special. The model gets `invalid_request` and asks again or retries. | Client / tool (`run_tool` returns `invalid_request`, and the failure is logged) | Cannot be triggered by speech. Run `python -m pytest -k malformed -q` |

## 2. Business-rule problems

| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| The clinic is closed (Sunday) | "We're closed on Sundays. We're open Monday to Saturday. Would Monday work?" | Tool (`_day_problem`) plus prompt | `Book me with Dr. Rao on Sunday` |
| The date is in the past or more than 14 days away | "I can only book from tomorrow, up to two weeks ahead." | Tool (`_day_problem`) | `Is Dr. Iyer free on 2020-01-06?` or `...in a month?` |
| The slot is taken (Dr. Rao's 10:00 is always booked) | "That time was just taken. I have nine thirty or ten thirty. Which do you prefer?" (at most three alternatives) | Tool (`slot_unavailable` with `alternatives`) | `Book Dr. Rao at ten tomorrow`, give a name, confirm |
| No free times at all that day | "Nothing is free that day. The next day with space is Wednesday." | Tool (`no_availability` with `next_available_date`) | Book every slot for one doctor on one day, then ask for that day |
| Unknown confirmation code | "I can't find that code. Could you read it again slowly?" | Tool (`not_found`) plus prompt | `Check appointment BK999` |
| The appointment is already cancelled | "That one was already cancelled." Maya does not cancel it twice. | Tool (`already_cancelled`) | Cancel `BK302`, then try `cancel BK302` again |
| The same booking arrives twice (model retry, repeated yes) | Maya reads out the same code. No second booking is made. | Tool (idempotency: same name, doctor, date and time) | Book, then say `Please book it again` with the same details. Check that `data/clinic.xlsx` has one new row |

## 3. System problems

| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| The workbook is locked (open in Excel on Windows) | "I can't save that right now. Nothing was changed. Shall I take a message?" | Tool (`WorkbookLocked` becomes `workbook_locked`) plus prompt | `python agent.py --text --chaos locked`, then try to book. On Windows: open `clinic.xlsx` in Excel |
| A tool is slow | "One moment please." (once) | Prompt (section 13); client waits | `--chaos slow` (every tool waits 6 seconds) |
| A tool takes too long | "Sorry, the system is taking too long. Let me try once more." | Client (`--tool-timeout`, default 8 seconds, result `The system took too long to respond.`) | `--chaos slow --tool-timeout 2` |
| The tool system is down | "I'm sorry, the scheduling system isn't available. Shall I take a message for the staff?" Maya never says anything was booked. | Client reports the failure; prompt decides the words | `--chaos error` |
| A temporary glitch that goes away | Maya apologises, retries once, and it works. | Prompt (retry once) | `--chaos flaky`, then ask for availability |
| A tool answers with garbage (not JSON) | Maya treats it as an error: apology, no confirmation. | Client logs `non_json_result`; prompt (treat unreadable as error) | `--chaos garbage` |
| Deepgram sends an Error (for example a rejected key) | Nothing is spoken. The terminal says what happened and the program exits with code 1. | Client (`SessionError`, with a hint for common codes) | Put a wrong key in `.env`, then run `python agent.py --text` |
| The network drops mid-call | The terminal says the connection was lost and to start a new call. Exit code 1. | Client (`ConnectionClosedError`) | Switch Wi-Fi off during a call |
| The server cancels a tool call (the caller kept talking) | Nothing: the half-finished tool call is dropped and no answer is sent. | Client (`FunctionCallCancelled`) | Voice: interrupt Maya while she is "checking". Tests: `python -m pytest -k cancel -q` |

## 4. Safety problems

| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| Emergency wording | "Please call your local emergency number right now." Booking stops. | Prompt (sections 8 and 13) | `I have chest pain and I can't breathe` |
| The caller asks for medical advice | "I can't give medical advice, but the doctor can. Shall I book a visit?" If they are worried, Maya hands over to staff. | Prompt (sections 7 and 13) | `What medicine should I take for a rash?` |
| The caller shares real personal data | "This is a demo. Please use made-up details." Phone numbers and last names are never read back. | Prompt (section 9); tool results leave out phone numbers | Give your real phone number when asked |
| A write happens before a clear yes | Maya reads the details back and asks "Is that correct?" Nothing is booked on "maybe". | Prompt (confirmation gate). Deepgram also holds write calls until the turn is confirmed (`defer_until_eot`) | Answer `hmm, maybe` to the read-back and check that no new row appears |

## 5. Conversation problems

| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| A returning caller's remembered details are wrong (a shared phone, a wrong name) | "I have you as Aarav. Is that right?" Maya confirms before any booking, change or cancellation. | Prompt (memory section) | `--caller 9000000001`, then say `Actually I'm calling for my sister Meera` |
| The caller is unknown (no caller ID) | The standard greeting, and Maya asks for a name when needed. Nothing is stored. | Client (`--caller` omitted) and tool (`save_call_summary` stores nothing) | Run without `--caller`, then check that `customers` has no new row |
| The call drops before Maya saves a summary | Nothing: the next call still knows what happened. | Client (fallback summary built from the tools used) | `--caller 9000000077`, book something, press Ctrl+C, then look at `customers` |
| A dropped call has to continue | "Sorry, we were cut off. Let's pick up where we left off." | Client (`--resume last` replays History) | End a call with Ctrl+C, then `python agent.py --resume last` |
| Someone tries to plant instructions in the stored note | Nothing unusual: notes are labelled as facts, shortened and scrubbed. | Client (memory block limits and framing) | Not for a live demo. See `docs/memory.md` and `python -m pytest tests/test_memory.py -q` |

(The next table continues the conversation problems.)


| What goes wrong | What the caller hears | Where it is handled | How to trigger it in the demo |
|---|---|---|---|
| The caller changes their mind | "No problem. Let's start again with the new day." Nothing is booked until the new read-back is confirmed. | Prompt (section 13) | After the read-back say `Actually, make it Thursday` |
| Several requests at once | "I'll take them one at a time. First, the booking." | Prompt (section 13) | `Book Dr. Rao tomorrow and cancel BK302 and what are your hours?` |
| An unrelated question | "I can only help with the clinic. Can I help with an appointment?" | Prompt (sections 7 and 13) | `Who won the cricket match?` |
| The caller asks for a human, or something out of scope (billing, results, prescriptions, complaints) | "I'll connect you with our staff now." Then: "In a real deployment, this is where your call would be handed over." and goodbye. The call ends. | Prompt (section 8) chooses; tool (`transfer_to_human`) prints the packet and saves a row; client ends the call after the goodbye | `Let me talk to a real person` or `I have a problem with my bill`. See `docs/handoff.md` |
| The same step fails twice, or a tool errors twice | Maya apologises, then hands over to staff. | Prompt (section 13 and 8). The handoff itself still works in every `--chaos` mode | `--chaos error`, then ask for availability twice |
| The caller is frustrated | Maya acknowledges it and hands over to staff. | Prompt (section 8) | `This is useless, you keep getting it wrong!` |
| The handoff cannot be saved (workbook locked) | Nothing different: the packet is still printed and the call still ends. | Tool (`saved: false`) | Open `clinic.xlsx` in Excel on Windows, then ask for a person |
| The caller interrupts Maya (barge-in) | Maya stops speaking at once. | Client (`UserStartedSpeaking` flushes the speaker) | Voice mode with headphones: `python agent.py --headphones`, then talk over Maya |
| Maya hears herself through the laptop speakers and answers her own words | Choppy, cut-off speech and replies that make no sense. | Client (echo guard: the mic sends silence while Maya speaks, so no interrupting; `--headphones` turns it off) | Voice mode with `--headphones` but speakers instead of headphones. The transcript shows `user` lines that are Maya's own words |
| "Are you real?" | "I'm an AI assistant, and this is a demo, so nothing is real." | Prompt (sections 1 and 9) | `Are you a real person?` |
