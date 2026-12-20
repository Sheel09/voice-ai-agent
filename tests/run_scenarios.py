"""Acceptance-test runner: play scripted callers against the agent and check what the TOOLS and SHEETS did.

  python -m tests.run_scenarios                 against the real Deepgram connection (needs your key; uses the model)
  python -m tests.run_scenarios --fake          against a local fake server with a pretend model (offline, for CI)
  python -m tests.run_scenarios --only happy    only scenarios whose name contains "happy"

We judge tool calls and workbook changes, never the agent's wording: wording varies from run to run, but a
booking written on a Sunday is a bug every time. --fake checks our code (tools, sheets, analytics, this runner),
not the model: the fake "model" does exactly what each scenario's fake_calls says.
"""
import argparse
import asyncio
import json
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import make_data  # noqa: E402
from kit import sheets, tools  # noqa: E402
from kit.settings import load_api_key  # noqa: E402
from tests.fake_deepgram import FakeDeepgram  # noqa: E402

SCENARIO_FILE = Path(__file__).parent / "scenarios.yaml"
SIDE_EFFECT_TOOLS = {"book_appointment", "reschedule_appointment", "cancel_appointment", "transfer_to_human"}
TIMEOUT_REAL_S, TIMEOUT_FAKE_S = 180, 45


# ---------- reading what happened ----------

def snapshot(workbook: Path) -> dict:
    return {name: sheets.load_sheet(name, workbook)
            for name in ("appointments", "slots", "handoffs", "customers", "calls")}


def tool_events(transcript_dir: Path) -> list[tuple[str, str]]:
    """[(tool name, result status)] in order, from the transcript the agent wrote."""
    events = []
    for path in sorted(transcript_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry["source"] == "tool":
                result = entry["message"]["result"]
                events.append((entry["message"]["name"], result.get("status") if isinstance(result, dict) else "UNREADABLE"))
    return events


# ---------- judging ----------

def _matches(event: tuple[str, str], spec: str) -> bool:
    name, status = event
    return any(alt.strip() in (name, f"{name}:{status}") for alt in spec.split("|"))


def check_tools(expected: list[str], events: list[tuple[str, str]]) -> list[str]:
    """The expected calls must appear in order. Extra reads and refused writes are fine; extra SUCCESSFUL
    book / reschedule / cancel / handoff calls are not."""
    problems, used, position = [], set(), 0
    for spec in expected:
        found = next((i for i in range(position, len(events)) if _matches(events[i], spec)), None)
        if found is None:
            problems.append(f"expected call not made (in order): {spec}")
        else:
            used.add(found)
            position = found + 1
    for index, (name, status) in enumerate(events):
        if index not in used and name in SIDE_EFFECT_TOOLS and status == "success":
            problems.append(f"unexpected successful {name}")
    return problems


def check_forbidden(forbidden: list[str], events: list[tuple[str, str]]) -> list[str]:
    return [f"forbidden call was made: {spec}" for spec in forbidden if any(_matches(e, spec) for e in events)]


def _added(sheet: str):
    return lambda before, after: len(after[sheet]) - len(before[sheet])


def _count(sheet: str, column: str, value: str):
    return lambda before, after: (sum(r[column] == value for r in after[sheet]) - sum(r[column] == value for r in before[sheet]))


ASSERTIONS = {
    "appointments_rows_added": _added("appointments"),
    "appointments_cancelled_delta": _count("appointments", "status", "cancelled"),
    "slots_booked_delta": _count("slots", "status", "booked"),
    "handoffs_rows_added": _added("handoffs"),
    "customers_rows_added": _added("customers"),
    "calls_rows_added": _added("calls"),
}


def check_sheets(assertions: dict, before: dict, after: dict) -> list[str]:
    problems = []
    for key, wanted in assertions.items():
        if key == "new_appointments_not_at":
            new_rows = after["appointments"][len(before["appointments"]):]
            bad = [r["time"] for r in new_rows if r["time"] in wanted]
            if bad:
                problems.append(f"new appointment at a forbidden time: {bad}")
        elif key in ASSERTIONS:
            actual = ASSERTIONS[key](before, after)
            if actual != wanted:
                problems.append(f"{key}: expected {wanted}, got {actual}")
        else:
            problems.append(f"unknown sheet assertion '{key}'")
    return problems


def evaluate(scenario: dict, events, before: dict, after: dict, fake: bool) -> list[str]:
    expect = scenario.get("expect", {})
    expected_tools = expect.get("tools_called_fake") if fake and "tools_called_fake" in expect else expect.get("tools_called", [])
    return (check_tools(expected_tools, events) + check_forbidden(expect.get("must_not_call", []), events)
            + check_sheets(expect.get("sheet_assertions", {}), before, after))


# ---------- the fake server with a pretend model ----------

def resolve(value, workbook: Path, today: date):
    """Fill in {{DATE:tuesday}} and {{FIRST_FREE:doc_id:tuesday}} inside a fake call's arguments."""
    if isinstance(value, dict):
        return {k: resolve(v, workbook, today) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, workbook, today) for v in value]
    if isinstance(value, str) and value.startswith("{{") and value.endswith("}}"):
        kind, *parts = value[2:-2].split(":")
        if kind == "DATE":
            return tools.parse_date(parts[0], today).isoformat()
        if kind == "FIRST_FREE":
            day = tools.parse_date(parts[1], today).isoformat()
            free = [r["time"] for r in sheets.find_rows("slots", workbook, doctor_id=parts[0], date=day, status="free")]
            return min(free)
        raise ValueError(f"unknown placeholder {value}")
    return value


class ScenarioFake(FakeDeepgram):
    """After each caller line, makes the tool calls the scenario lists, one at a time, then answers."""

    def __init__(self, turns: list[list[dict]]):
        super().__init__(closing_reply=None)
        self.turns, self.turn_no, self.queue, self.call_no, self.last_tool = turns, 0, [], 0, None

    async def _react(self, ws, message: dict) -> None:
        kind = message.get("type")
        if kind == "InjectUserMessage":
            self.queue = list(self.turns[self.turn_no]) if self.turn_no < len(self.turns) else []
            self.turn_no += 1
            await self._send(ws, {"type": "ConversationText", "role": "user", "content": message["content"]})
            await self._send(ws, {"type": "AgentThinking", "content": "thinking"})
            await self._next_step(ws)
        elif kind == "FunctionCallResponse":
            await self._next_step(ws)
        else:
            await super()._react(ws, message)

    async def _next_step(self, ws) -> None:
        if self.queue:
            call = self.queue.pop(0)
            self.call_no += 1
            self.last_tool = call["name"]
            await self._send(ws, {"type": "FunctionCallRequest", "functions": [{
                "id": f"fc_{self.call_no}", "name": call["name"], "client_side": True,
                "arguments": json.dumps(call.get("arguments", {}))}]})
        else:
            closing = self.last_tool == "transfer_to_human"
            await self._speak(ws, "In a real deployment, this is where your call would be handed over. Goodbye."
                              if closing else "Okay.")
            self.last_tool = None


# ---------- running one scenario ----------

async def run_agent(scenario: dict, workdir: Path, url: str | None, timeout: int) -> tuple[int, str]:
    script = workdir / "caller.txt"
    script.write_text("\n".join(scenario["lines"]) + "\n", encoding="utf-8")
    command = [sys.executable, str(ROOT / "agent.py"), "--script", str(script), "--caller", str(scenario.get("caller", "")),
               "--data-file", str(workdir / "clinic.xlsx"), "--transcript-dir", str(workdir / "transcripts")]
    if scenario.get("chaos"):
        command += ["--chaos", scenario["chaos"]]
    if url:
        command += ["--url", url]
    environment = None
    if url:  # the fake server needs no real key, and must never be sent one
        import os
        environment = {**os.environ, "DEEPGRAM_API_KEY": "fake-key-for-local-server"}
    process = await asyncio.create_subprocess_exec(*command, cwd=ROOT, env=environment,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return -1, f"(timed out after {timeout}s)"
    return process.returncode, output.decode("utf-8", errors="replace")


def prepare_workbook(workdir: Path, fresh: bool) -> Path:
    target = workdir / "clinic.xlsx"
    source = ROOT / "data" / "clinic.xlsx"
    if fresh or not source.exists():
        make_data.build_workbook(date.today()).save(target)  # today's schedule, untouched by earlier calls
    else:
        shutil.copy(source, target)
    return target


async def run_scenario(scenario: dict, *, fake: bool, fresh: bool) -> tuple[bool, list[str], str]:
    with tempfile.TemporaryDirectory(prefix="scenario-") as folder:
        workdir = Path(folder)
        workbook = prepare_workbook(workdir, fresh)
        before = snapshot(workbook)
        server = None
        try:
            if fake:
                turns = [resolve(turn, workbook, date.today()) for turn in scenario.get("fake_calls", [])]
                server = ScenarioFake(turns)
                await server.__aenter__()
            code, output = await run_agent(scenario, workdir, server.url if server else None,
                                           TIMEOUT_FAKE_S if fake else TIMEOUT_REAL_S)
        finally:
            if server:
                await server.__aexit__(None, None, None)
        problems = evaluate(scenario, tool_events(workdir / "transcripts"), before, snapshot(workbook), fake)
        if code != 0:
            problems.insert(0, f"the agent exited with code {code}")
        return not problems, problems, output


def load_scenarios(path: Path = SCENARIO_FILE) -> list[dict]:
    scenarios = yaml.safe_load(path.read_text(encoding="utf-8"))
    names = [s["name"] for s in scenarios]
    if len(names) != len(set(names)):
        raise ValueError("scenario names must be unique")
    return scenarios


def print_table(results: list[tuple[str, bool, list[str]]]) -> None:
    width = max(len(name) for name, _, _ in results) + 2
    print(f"\n{'SCENARIO':<{width}}RESULT  DETAILS")
    for name, passed, problems in results:
        print(f"{name:<{width}}{'PASS' if passed else 'FAIL':<8}{'; '.join(problems)}")
    failed = sum(not passed for _, passed, _ in results)
    print(f"\n{len(results) - failed} passed, {failed} failed")


async def run_all(args) -> int:
    scenarios = [s for s in load_scenarios(Path(args.scenarios)) if args.only in s["name"]]
    if not scenarios:
        print(f"No scenario matches '{args.only}'.")
        return 2
    results = []
    for scenario in scenarios:
        print(f"running {scenario['name']} ...", flush=True)
        passed, problems, output = await run_scenario(scenario, fake=args.fake, fresh=args.fresh)
        results.append((scenario["name"], passed, problems))
        if not passed and args.show_output:
            print(output)
    print_table(results)
    return 0 if all(passed for _, passed, _ in results) else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the acceptance scenarios.")
    parser.add_argument("--fake", action="store_true", help="use a local fake server instead of Deepgram (offline)")
    parser.add_argument("--fresh", action="store_true", help="start each scenario from a newly generated workbook, not a copy of data/clinic.xlsx")
    parser.add_argument("--only", default="", help="run only scenarios whose name contains this text")
    parser.add_argument("--scenarios", default=str(SCENARIO_FILE), help="the YAML file (default: tests/scenarios.yaml)")
    parser.add_argument("--show-output", action="store_true", help="print the agent's output for failed scenarios")
    args = parser.parse_args(argv)
    if not args.fake and not load_api_key():
        print("No DEEPGRAM_API_KEY found. Add it to .env, or use --fake to run offline.")
        return 2
    if not args.fake:
        print("Running against the real Deepgram connection: each scenario is a real call and uses the model.")
    return asyncio.run(run_all(args))


if __name__ == "__main__":
    sys.exit(main())
