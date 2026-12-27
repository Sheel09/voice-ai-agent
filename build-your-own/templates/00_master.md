TITLE: Master context (paste once, first)
TEACHES: The fixed rules, protocol facts and project layout that every later phase builds on.
DEMO: Claude Code lists the Phase 0 files it will create and waits. No code is written yet.
DONE_WHEN:
- Claude Code has listed the Phase 0 files and said it is waiting for the phase prompt
- It has written no code yet
---
You are helping me build a starter kit for building voice AI agents.

GOAL
A Python command-line voice agent for a FICTIONAL organisation, "[[ORG]]" ([[DOMAIN]]), with the receptionist persona "[[AGENT_NAME]]", built on the Deepgram Voice Agent API. Users run it on their own laptop: they run a script, talk through the microphone and speaker, and the agent talks back. No browser UI. The database is a local Excel workbook ([[WORKBOOK]]): no cloud, no auth. The kit is built in phases; each phase must work on its own and be committed and tagged (phase-N).

THE PROBLEM
[[PROBLEM]]
Callers: [[TARGET_USERS]]
Tone of the agent: [[PERSONA]]

WHAT THE AGENT MUST DO (requirements, with acceptance and negative cases)
[[REQUIREMENTS]]

HARD CONSTRAINTS
- Python 3.10+, works on Windows, macOS and Linux. Dependencies: websockets (>=14, use websockets.asyncio.client), sounddevice, openpyxl, python-dotenv, pyyaml, pytest. Keep the code simple and readable: users will read it. Short functions, clear names, comments that explain WHY.
- Raw WebSocket to Deepgram (no heavy frameworks) so users can see every message. Print a one-line, human-readable trace of key events.
- Every mode must have a text fallback (--text) with no audio hardware, and a --script file mode that replays caller lines, because some users use Google Colab where no microphone is available.
- Everything is a SIMULATION. All people, organisations, phone numbers and records are fictional. Never imply a real [[RECORD]] was created; confirmation codes look like [[CODE_EXAMPLE]]. Never store or print real personal data.
- Secrets only in .env (DEEPGRAM_API_KEY). Provide .env.example. Never print the key.
- Write tests with pytest. Tests must run offline using a fake local Deepgram WebSocket server that speaks the protocol below. Run the tests and show me the results at the end of every phase. Do not claim anything works until you have run it.
- Do not invent Deepgram features. Verify every message shape against the official docs (developers.deepgram.com/docs/voice-agent and its sub-pages) before coding it, and tell me anything you could not verify.

DEEPGRAM VOICE AGENT FACTS (verify against the docs)
- WebSocket: wss://agent.deepgram.com/v1/agent/converse, header "Authorization: Token <key>" (Token, not Bearer).
- The first client message is a Settings JSON: type "Settings", optional "tags", "audio" (input and output: encoding linear16, sample_rate 24000, output container none), "agent" with "listen.provider" (type deepgram, model nova-3), "think.provider" (type, model, temperature), "think.prompt", "think.functions", "speak.provider" (type deepgram, model aura-2-thalia-en), "greeting", and optionally "context.messages" for earlier history.
- Server messages include Welcome (carries request_id), SettingsApplied, ConversationText (role, content), UserStartedSpeaking, AgentThinking, FunctionCallRequest, AgentStartedSpeaking, AgentAudioDone, LatencyReport, Warning, Error. Binary frames are agent audio.
- Client messages: raw binary audio frames, KeepAlive (send periodically when no audio is flowing; check the docs for the interval), InjectUserMessage (text input for testing), FunctionCallResponse.
- A function with NO "endpoint" key is client-side: the server sends FunctionCallRequest {functions: [{id, name, arguments (a JSON string), client_side}]} and we answer {type: FunctionCallResponse, id, name, content (a JSON string)}. Set "defer_until_eot": true on any function whose effect cannot be undone (writes, ending a call).
- Barge-in: when UserStartedSpeaking arrives, flush the local audio playback buffer.
- Prompt limit 25,000 characters. Prior history can be passed in Settings under agent.context.messages as {type: History, role: user|assistant, content} items.
- Session limit about two hours.

LESSONS LEARNED FROM A REAL RUN OF THIS KIT (check them against the docs too)
- The optional tool fields initial_agent_filler, agent_filler_max_count and agent_filler_interval_ms were rejected by the live server (INVALID_SETTINGS) unless Think Live is also switched on. Leave them out of Settings unless the user passes --think-live.
- Without headphones the microphone picks up the agent's own voice and the agent answers itself. Mute the mic (send silence) while the agent is speaking unless the user passes --headphones.
- Let the model and voice names be overridden from .env (DG_LISTEN_MODEL, DG_THINK_MODEL, DG_SPEAK_MODEL) so nothing is hard-wired.

TOOL DEFINITION FORMAT (use this style for every tool)
{
  "name": "...",
  "description": "Call this to ... (action-oriented, with explicit trigger conditions)",
  "parameters": {"type": "object", "properties": {"x": {"type": "string", "description": "..."}}, "required": ["x"]}
}
(Add the three agent_filler fields only when --think-live is on.)

PROJECT LAYOUT (grow it phase by phase)
  agent.py               entry point: args --text, --script FILE, --caller ID, --chaos MODE, --verbose
  kit/                   package: settings.py, session.py, audio.py, sheets.py, tools.py, memory.py, analytics.py, selftest.py
  prompts/               prompt_v1.md ... versioned prompts, with {{PLACEHOLDERS}}
  [[WORKBOOK]]           generated by make_data.py
  transcripts/           one .jsonl per call (events and function calls)
  tests/                 pytest + scenarios.yaml
  README.md              setup and run instructions for users, in plain language

Confirm you understood, list the files you will create in Phase 0, and wait for my phase prompts. Do not start coding yet.
