TITLE: Phase 2: Read tools
TEACHES: Client-side function calls. The model asks, our code answers from the workbook. Reads are safe to repeat.
DEMO: Ask for something that needs a lookup, and watch the TOOL -> and TOOL <- lines.
DONE_WHEN:
- The agent answers lookups with real rows from the workbook, and never with invented data
- TOOL -> and TOOL <- lines appear in the terminal and each call is in the transcript
- python agent.py --text --prompt v1 --no-tools shows the phase 1 behaviour for comparison
- python -m pytest passes
- git commit, then git tag phase-2
---
PHASE 2: read-only tools. The agent can look things up but cannot change anything.

Create or extend:
- kit/sheets.py: load a sheet as a list of dicts from [[WORKBOOK]]. Clear error if the file is missing ("run python make_data.py").
- kit/tools.py: tool definitions (in the format from the master prompt) and run_tool(name, arguments_json). Every result is a JSON object with a "status" field (and "reason" when it is not success). Malformed arguments return status invalid_request, never a crash. Never put sensitive fields (such as phone numbers) in a tool result.
- kit/session.py: handle FunctionCallRequest, run the tool, answer with FunctionCallResponse, print "TOOL -> name(args)" and "TOOL <- result", and record both in the transcript. Add --no-tools to leave the functions out of Settings.
- prompts/prompt_v2.md: prompt v1 plus the tool rules below.
- scripts for a sample call that uses a tool, and tests: one for every status of every tool, plus a session test with the fake server issuing a FunctionCallRequest.

The read tools:

[[READ_TOOLS]]

Business rules every tool must enforce (a tool rejects bad input with invalid_request and a plain reason; the prompt is not the safety net):
[[BUSINESS_RULES]]

Prompt v2 tool rules (put them in a "Tool rules" section)
- Before stating anything that lives in the workbook, call the matching tool. Never guess or invent data.
- Offer at most three options from a result, and never one the tool did not return.
- Speak codes one character at a time, for example the letters and digits of [[CODE_EXAMPLE]].
- If a result is invalid_request or not_found, explain in plain words and ask for a different value. If a tool fails, apologise briefly.
- Never mention tools, functions or databases. "Let me check" is fine.
- Read tools only: the agent still cannot create or change a [[RECORD]], and says so.

[[CLOSING_RULES]]
