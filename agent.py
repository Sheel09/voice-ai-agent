"""Riverside Family Clinic voice agent: the entry point.

  python agent.py                 talk with your microphone and speaker
  python agent.py --text          type the caller's lines instead (no audio hardware)
  python agent.py --script FILE   replay caller lines from a file (great for Colab)
  python agent.py --verbose       also print every server message type

Everything here is a simulation: the clinic, doctors and callers are fictional.
"""
import argparse
import asyncio
import os
import sys
import threading
from functools import partial
from pathlib import Path

from kit import analytics, memory, sheets
from kit.audio import AudioUnavailable, MicCapture, NullSpeaker, Speaker
from kit.session import (Session, SessionError, Transcript, explain_error, history_from_transcript,
                         latest_transcript)
from kit.settings import DEFAULT_PROMPT, build_settings, load_api_key, resolve_prompt
from kit.sheets import DataError
from kit.settings import AGENT_URL
from kit.tools import CHAOS_MODES, TOOL_TIMEOUT_S, CallState, data_warning, make_chaos, run_tool

QUIT_WORDS = {"/quit", "quit", "exit"}


def env_float(name: str, fallback: float) -> float:
    try:
        return float(os.getenv(name) or fallback)
    except ValueError:
        return fallback  # a typo in .env should not crash start-up


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Riverside Family Clinic voice agent (a fictional demo).")
    parser.add_argument("--text", action="store_true", help="type the caller's lines; no microphone or speaker")
    parser.add_argument("--script", metavar="FILE", help="replay caller lines from a text file")
    parser.add_argument("--caller", metavar="NUMBER", default="",
                        help="MOCK caller ID: stands in for the number a real phone line would give us. "
                             "Digits only, last ten kept. Maya remembers this caller between calls "
                             "(try 9000000001). Leave it out and the caller is unknown: nothing is remembered")
    parser.add_argument("--resume", metavar="FILE",
                        help="continue a dropped call: replay a transcript (a file, or 'last') into Maya's context")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, metavar="V|FILE",
                        help="prompt to use: a version like v1 or v2, or a file path (default: %(default)s)")
    parser.add_argument("--headphones", action="store_true",
                        help="voice mode: you wear headphones, so you may interrupt Maya (barge-in). "
                             "Without it the mic is muted while she speaks, to stop her hearing herself")
    parser.add_argument("--chaos", metavar="MODE", default=os.getenv("CHAOS_MODE"),
                        help="break the tools on purpose: " + ", ".join(CHAOS_MODES) + " (or set CHAOS_MODE)")
    parser.add_argument("--tool-timeout", type=float, metavar="SECONDS",
                        default=env_float("TOOL_TIMEOUT_S", TOOL_TIMEOUT_S),
                        help="give up on a tool after this long (default: %(default)s)")
    parser.add_argument("--think-live", action="store_true",
                        help="turn on Deepgram Think Live (spoken filler during slow tools; untested here)")
    parser.add_argument("--no-tools", action="store_true", help="do not give Maya any tools (compare with phase 1)")
    # Hidden options for tests/run_scenarios.py: point the agent at a copy of the workbook, a fake server, a folder.
    parser.add_argument("--data-file", metavar="FILE", help=argparse.SUPPRESS)
    parser.add_argument("--url", default=os.getenv("DEEPGRAM_AGENT_URL") or AGENT_URL, help=argparse.SUPPRESS)
    parser.add_argument("--transcript-dir", metavar="DIR", help=argparse.SUPPRESS)
    parser.add_argument("--verbose", action="store_true", help="print every server message type")
    return parser.parse_args(argv)


def read_script_lines(path: Path) -> list[str]:
    """One caller line per row. Blank lines and lines starting with # are ignored."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


async def read_line(prompt: str) -> str | None:
    """Read one line from the keyboard without freezing the event loop.

    A daemon thread (instead of run_in_executor) means Ctrl+C can exit at once,
    rather than waiting for you to press Enter.
    """
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def worker():
        try:
            line = input(prompt)
        except EOFError:
            line = None
        try:
            loop.call_soon_threadsafe(lambda: future.done() or future.set_result(line))
        except RuntimeError:
            pass  # loop already closed

    threading.Thread(target=worker, daemon=True).start()
    return await future


# ---------- drivers: each decides when the conversation ends ----------

async def voice_driver(session: Session) -> None:
    """Voice mode: just keep the call open. Ctrl+C or the server ends it."""
    session.info("speak now. Headphones help, or Maya may hear herself. Ctrl+C to hang up")
    await asyncio.Event().wait()


async def text_driver(session: Session) -> None:
    await session.wait_agent_done()  # let the greeting finish first
    session.info("type the caller's lines. Type /quit to end")
    while True:
        line = await read_line("YOU> ")
        if line is None or line.strip().lower() in QUIT_WORDS:
            return
        if line.strip():
            await session.say(line, echo=False)  # you just typed it, no need to print it again


def make_script_driver(lines: list[str]):
    async def script_driver(session: Session) -> None:
        await session.wait_agent_done()
        for line in lines:
            await session.say(line)
    return script_driver


# ---------- wiring ----------

def save_call_analytics(session: Session) -> None:
    """Write this call's row to the calls sheet (it is also in the transcript, in case the sheet is locked)."""
    if not session.call_row:
        return  # the call never started
    try:
        analytics.save_call_row(session.call_row)
    except DataError as error:
        print(f"  [call analytics not saved to the sheet: {error}]")


def save_fallback_summary(state: CallState, caller: str) -> None:
    """If Maya never saved a summary (call dropped, Ctrl+C, a tool failed), save one built from the tools used."""
    try:
        if memory.save_fallback(state, caller):
            print("  [memory: saved a fallback summary from the tools used]")
    except DataError as error:
        print(f"  [memory not saved: {error}]")



async def run(args: argparse.Namespace, api_key: str) -> None:
    text_mode = args.text or args.script
    if args.script:
        driver = make_script_driver(read_script_lines(Path(args.script)))
    else:
        driver = text_driver if args.text else voice_driver

    memory_row, history = None, None
    try:
        memory_row = memory.load_memory(args.caller)
    except DataError as error:
        print(f"[memory unavailable: {error}]")
    if args.resume:
        source = latest_transcript() if args.resume == "last" else Path(args.resume)
        history = history_from_transcript(source) if source else None
        print(f"[resuming from {source}: {len(history or [])} earlier messages]")

    chaos = make_chaos(args.chaos)
    if chaos:
        print(chaos.banner(), flush=True)  # nobody should mistake a broken demo for a real bug
    transcript = Transcript(Path(args.transcript_dir)) if args.transcript_dir else Transcript()
    state = CallState()  # shared: the session fills it (and sets call_id from Deepgram's request_id)
    session = Session(
        build_settings(prompt_file=resolve_prompt(args.prompt), with_tools=not args.no_tools,
                       think_live=args.think_live, memory_row=memory_row, history=history), api_key,
        speaker=NullSpeaker() if text_mode else Speaker(),
        mic=None if text_mode else MicCapture(),
        transcript=transcript, verbose=args.verbose,
        tool_runner=partial(run_tool, caller=args.caller, chaos=chaos, state=state), tool_timeout_s=args.tool_timeout,
        call_state=state, caller=args.caller, url=args.url,
        echo_guard=not text_mode and not args.headphones,
    )
    session.info(f"transcript: {transcript.path}")
    if memory_row:
        session.info(f"memory: returning caller {memory.first_name(memory_row) or '(no name)'}, "
                     f"{memory_row['call_count']} earlier call(s)")
    elif args.caller:
        session.info("memory: new caller, a summary will be saved at the end of the call")
    else:
        session.info("memory: no --caller given, so nothing will be remembered")
    if args.url != AGENT_URL:
        session.info(f"using a custom server URL: {args.url} (tests only; your API key is sent there)")
    if session.echo_guard:
        session.info("echo guard on: the mic is muted while Maya speaks, so wait for her to finish. "
                     "Wearing headphones? Add --headphones to be able to interrupt her")
    if warning := data_warning():
        session.info(f"data: {warning}")
    try:
        await session.run(driver)
    finally:
        if chaos:
            chaos.stop()  # wake any slow tool so Ctrl+C is not held up
        save_fallback_summary(state, args.caller)
        save_call_analytics(session)


def main(argv=None) -> int:
    args = parse_args(argv)
    # Some Windows consoles cannot print every character; show "?" instead of crashing.
    sys.stdout.reconfigure(errors="replace")

    if args.chaos and args.chaos.lower() not in ("off", "none") and args.chaos.lower() not in CHAOS_MODES:
        print(f"Unknown chaos mode '{args.chaos}'. Choose one of: {', '.join(CHAOS_MODES)}.")
        return 2
    if args.tool_timeout <= 0:
        print("--tool-timeout must be more than zero.")
        return 2
    if args.caller and not memory.normalise_phone(args.caller):
        print(f"Ignoring --caller '{args.caller}': it has no digits, so the caller is unknown.")
    args.caller = memory.normalise_phone(args.caller)

    api_key = load_api_key()
    if not api_key:
        print("No API key found. Copy .env.example to .env and add your DEEPGRAM_API_KEY, "
              "then run: python -m kit.selftest")
        return 2
    if args.data_file:
        sheets.DATA_FILE = Path(args.data_file)  # (tests) work on a copy of the workbook
    if args.script and not Path(args.script).is_file():
        print(f"Script file not found: {args.script}")
        return 2

    try:
        resolve_prompt(args.prompt).read_text(encoding="utf-8")  # fail early, before connecting
    except OSError:
        print(f"Prompt not found: {args.prompt}. Try --prompt v1 or --prompt v2.")
        return 2

    try:
        asyncio.run(run(args, api_key))
    except KeyboardInterrupt:
        print("\nCall ended. Goodbye!")
    except AudioUnavailable as error:
        print(f"Audio problem: {error}\nNo microphone? Try:  python agent.py --text")
        return 1
    except SessionError as error:
        print(f"Session problem: {error}")
        return 1
    except Exception as error:  # network errors, rejected key, ...
        print(f"Could not run the call: {explain_error(error)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
