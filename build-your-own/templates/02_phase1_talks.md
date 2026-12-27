TITLE: Phase 1: A voice agent that only talks
TEACHES: The whole loop with no tools: WebSocket, Settings, audio in and out, a prompt that sets the persona and the limits.
DEMO: Talk to the agent, then ask it for something it cannot do. It must say it has no access.
DONE_WHEN:
- python agent.py --text works with no microphone, and shows CALLER: and [[AGENT_NAME]]: lines
- python agent.py --script scripts/first_call.txt replays a call
- A .jsonl transcript appears in transcripts/
- python -m pytest passes (offline, against the fake Deepgram server)
- git commit, then git tag phase-1
---
PHASE 1: a voice agent that only talks. No tools yet.

Create or extend:
- kit/session.py: open the WebSocket, send Settings, run the receive loop, send KeepAlive when no audio is flowing, print a one-line trace for key events (the greeting, CALLER:/[[AGENT_NAME]]: text, "[bracketed]" notes such as settings applied or caller started speaking), and write every event as one JSON line to transcripts/. With --verbose also print the type of every server message.
- kit/audio.py: microphone capture and speaker playback with sounddevice (linear16, 24000 Hz). On UserStartedSpeaking flush the playback buffer (barge-in).
- agent.py: modes voice (default), --text (you type the caller's lines, sent with InjectUserMessage), --script FILE (one caller line per line; blank lines and # comments ignored). Also --prompt vN or a file path, --verbose. Ctrl+C hangs up cleanly. Give a plain-English message for Deepgram errors and dropped connections, and exit with code 1.
- prompts/prompt_v1.md with {{TODAY}} filled in at load time (error if any other {{...}} is left, and if the prompt is over 25,000 characters). Sections: role (an AI assistant, says so if asked), organisation context, objective, voice style, boundaries, demo honesty, closing.
- scripts/first_call.txt
- tests/fake_deepgram.py: a local WebSocket server that speaks the protocol (Welcome, SettingsApplied, ConversationText, agent audio, and scripted function calls for later phases). tests/test_session.py and tests/test_settings.py use it.

The agent's identity
- Name: [[AGENT_NAME]]. Tone: [[PERSONA]]
- Greeting (exactly): [[GREETING]]
- Organisation facts. These are the ONLY facts the agent may state without a tool:
[[FACTS]]
- Out of scope. The agent must refuse politely or (from phase 5) hand over:
[[OUT_OF_SCOPE]]
- Extra safety rules:
[[SAFETY_RULES]]

Prompt v1 rules
- Voice style: one or two short sentences at a time, one question at a time, no lists, symbols or emoji, say numbers and times in words.
- The agent has NO access to records or schedules yet. If asked to look something up or create a [[RECORD]], it says plainly that it cannot do that yet. It never invents data.
- It says this is a demonstration and nothing is real.

Do not add any tools in this phase.

[[CLOSING_RULES]]
