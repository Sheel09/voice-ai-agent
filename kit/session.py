"""One conversation with the Deepgram Voice Agent over a raw WebSocket.

Flow (developers.deepgram.com/docs/voice-agent-message-flow):
  1. open the socket          -> server sends Welcome
  2. we send Settings first   -> server sends SettingsApplied
  3. audio flows both ways    -> binary frames; JSON events in between

We keep everything visible: each important event prints one readable line,
and every non-audio message is also written to transcripts/<timestamp>.jsonl.
"""
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedError

from kit.analytics import CallAnalytics, disagreement
from kit.settings import AGENT_URL, PROJECT_ROOT, auth_headers
from kit.tools import (HANDOFF_TOOL, TOOL_TIMEOUT_S, CallState, describe_outcome, failure_reason, run_tool,
                       timeout_result)

KEEPALIVE_INTERVAL_S = 8       # Deepgram: one KeepAlive every 8 s while no audio is sent
AUDIO_DONE_TIMEOUT_S = 30      # don't wait forever for a reply in text mode
HANDOFF_CLOSING_TIMEOUT_S = 20 # after a handoff: longest we wait for Maya's goodbye before hanging up
PLAYBACK_DRAIN_MAX_S = 10      # ...and for her audio to finish playing out of the speaker
TRANSCRIPT_DIR = PROJECT_ROOT / "transcripts"

SPEAKER_LABELS = {"user": "CALLER", "assistant": "MAYA"}


class SessionError(RuntimeError):
    """The call could not start, or it ended because of an error. agent.py turns this into exit code 1."""


# What to try for the Error codes a beginner is most likely to meet (codes from Deepgram's docs).
ERROR_HINTS = {
    "INVALID_SETTINGS": "Check the DG_LISTEN_MODEL / DG_THINK_MODEL / DG_SPEAK_MODEL values in .env.",
    "CLIENT_MESSAGE_TIMEOUT": "Deepgram heard nothing from us for too long. Check your connection and try again.",
    "FAILED_TO_THINK": "The language model did not answer. Try again, or try another DG_THINK_MODEL.",
    "FAILED_TO_SPEAK": "The voice did not answer. Try again, or try another DG_SPEAK_MODEL.",
    "MAXIMUM_SESSION_LENGTH_REACHED": "Calls are limited to two hours. Start a new call.",
}


def explain_error(error: Exception) -> str:
    """Turn a connection problem into one beginner-friendly sentence."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if status in (401, 403):
        return f"Deepgram rejected the API key (HTTP {status}). Check DEEPGRAM_API_KEY in .env."
    if status:
        return f"Deepgram answered HTTP {status}. Try again in a minute."
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "Timed out talking to Deepgram. Check your internet connection, VPN or firewall."
    if isinstance(error, OSError):
        return f"Cannot reach agent.deepgram.com ({type(error).__name__}). Check your internet connection."
    return f"{type(error).__name__}: {error}"


class Transcript:
    """Appends one JSON object per line: {"ts": ..., "source": ..., "message": {...}}."""

    def __init__(self, folder: Path = TRANSCRIPT_DIR):
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = folder / f"{stamp}.jsonl"
        counter = 1
        while self.path.exists():  # two calls in the same second
            self.path = folder / f"{stamp}-{counter}.jsonl"
            counter += 1
        self._file = open(self.path, "w", encoding="utf-8", buffering=1)  # line-buffered: survives a crash

    def log(self, source: str, message: dict) -> None:
        line = {"ts": datetime.now().isoformat(timespec="milliseconds"), "source": source, "message": message}
        self._file.write(json.dumps(line, ensure_ascii=False) + "\n")

    def close(self) -> None:
        self._file.close()


MAX_RESUME_MESSAGES = 30  # keep a resumed call's history short: it all goes into the model's context


def latest_transcript(folder: Path = TRANSCRIPT_DIR) -> Path | None:
    files = sorted(folder.glob("*.jsonl"))
    return files[-1] if files else None


def history_from_transcript(path: Path) -> list[dict]:
    """Turn an earlier call's transcript into History items for Settings (agent.context.messages).

    Shapes, from Deepgram's History docs:
      {"type": "History", "role": "user" | "assistant", "content": "..."}
      {"type": "History", "function_calls": [{"id", "name", "client_side", "arguments", "response"}]}
    """
    messages, last_injected = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # a half-written last line after a crash
        message = event.get("message", {})
        kind = message.get("type")
        if event.get("source") == "client" and kind == "InjectUserMessage":
            last_injected = message["content"]  # text mode: the caller's line, maybe never echoed back
            messages.append({"type": "History", "role": "user", "content": last_injected})
        elif event.get("source") == "server" and kind == "ConversationText" \
                and message.get("role") in ("user", "assistant") and message.get("content"):
            if message["role"] == "user" and message["content"].strip() == (last_injected or "").strip():
                last_injected = None  # the echo of a line we already added
                continue
            messages.append({"type": "History", "role": message["role"], "content": message["content"]})
        elif event.get("source") == "tool":
            result = message["result"]
            messages.append({"type": "History", "function_calls": [{
                "id": str(message.get("id")), "name": message["name"], "client_side": True,
                "arguments": message["arguments"],
                "response": result if isinstance(result, str) else json.dumps(result)}]})
    return messages[-MAX_RESUME_MESSAGES:]


class Session:
    def __init__(self, settings: dict, api_key: str, speaker, transcript: Transcript, *,
                 mic=None, verbose: bool = False, url: str = AGENT_URL,
                 keepalive_s: float = KEEPALIVE_INTERVAL_S, tool_runner=run_tool,
                 tool_timeout_s: float = TOOL_TIMEOUT_S, echo_guard: bool = False,
                 call_state: CallState | None = None, handoff_timeout_s: float = HANDOFF_CLOSING_TIMEOUT_S,
                 caller: str = ""):
        self.settings = settings
        self.api_key = api_key
        self.speaker = speaker
        self.transcript = transcript
        self.mic = mic                  # None = text mode (no microphone)
        self.verbose = verbose
        self.url = url
        self.keepalive_s = keepalive_s
        self.tool_runner = tool_runner      # swappable in tests
        self.tool_timeout_s = tool_timeout_s
        self.state = call_state or CallState()   # shared with the tools (see agent.py)
        self.analytics = CallAnalytics(caller)
        self.call_row: dict | None = None        # the calls-sheet row, filled in when the call ends
        self.handoff_timeout_s = handoff_timeout_s
        self._handoff_pending = False            # a handoff was requested; its goodbye has not been heard yet
        self._handoff_sent = asyncio.Event()     # we sent the handoff result to Deepgram
        self._closing_done = asyncio.Event()     # Maya finished her goodbye (AgentAudioDone after her words)
        self._closing_text_seen = False
        self.handed_off = False
        self.echo_guard = echo_guard        # mute the mic while Maya speaks (for laptop speakers)
        self.server_error: dict | None = None  # set when Deepgram sends an Error
        self._calls: dict[str, asyncio.Task] = {}  # function calls we are working on, by id
        self.ws = None
        self.request_id = None
        self._agent_done = asyncio.Event()   # set whenever AgentAudioDone arrives
        self._injected: list[str] = []       # text we typed, so we don't print it twice
        self._in_audio_burst = False

    # ---------- printing ----------

    def show(self, label: str, text: str) -> None:
        print(f"{label}: {text}", flush=True)

    def info(self, text: str) -> None:
        print(f"  [{text}]", flush=True)

    def problem(self, kind: str, data: dict) -> None:
        print(f"!! {kind} {data.get('code', '')}: {data.get('description', data)}", flush=True)

    def failure(self, kind: str, reason: str, **details) -> None:
        """Make a failure visible: one '!!' line on screen and one entry in the transcript."""
        self.transcript.log("failure", {"kind": kind, "reason": reason, **details})
        tool = details.get("tool")
        print(f"!! {kind.upper().replace('_', ' ')}{f' ({tool})' if tool else ''}: {reason}", flush=True)

    # ---------- sending ----------

    async def send_json(self, message: dict) -> None:
        if message["type"] != "KeepAlive":  # keep-alives would just be noise in the transcript
            self.transcript.log("client", message)
        await self.ws.send(json.dumps(message))

    async def say(self, text: str, echo: bool = True) -> None:
        """Text mode: pretend the caller said `text`, then wait for the agent to finish talking."""
        self._agent_done.clear()
        self._injected.append(text.strip())
        self._note_turn("caller", text)
        if echo:
            self.show("CALLER", text)
        await self.send_json({"type": "InjectUserMessage", "content": text})
        await self.wait_agent_done()

    async def wait_agent_done(self) -> None:
        """Wait for AgentAudioDone: the server has sent the last audio of this reply."""
        try:
            await asyncio.wait_for(self._agent_done.wait(), AUDIO_DONE_TIMEOUT_S)
        except asyncio.TimeoutError:
            self.info(f"no AgentAudioDone after {AUDIO_DONE_TIMEOUT_S}s, continuing")

    # ---------- receiving ----------

    def handle(self, message) -> dict | None:
        """Handle one WebSocket frame. Returns the parsed JSON for text frames."""
        if isinstance(message, bytes):
            self._handle_audio(message)
            return None
        self._in_audio_burst = False
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            self.info("ignored a text frame that was not JSON")
            return None
        kind = data.get("type", "?")
        self.transcript.log("server", data)
        if self.verbose:
            self.info(f"<- {kind}")
        getattr(self, f"on_{kind}", self.on_other)(data)
        return data

    def _handle_audio(self, pcm: bytes) -> None:
        self.speaker.play(pcm)
        if self.verbose and not self._in_audio_burst:
            self.info(f"<- audio frames ({len(pcm)} bytes in the first)")
        self._in_audio_burst = True

    def on_Welcome(self, data):
        self.request_id = data.get("request_id")
        if self.state.call_id == "unknown" and self.request_id:
            self.state.call_id = self.request_id  # one id for the calls row, the handoff and the transcript
        self.analytics.start()
        self.info(f"connected, request_id={self.request_id}")

    def on_SettingsApplied(self, data):
        self.info("settings applied, agent is ready")

    def on_ConversationText(self, data):
        label = SPEAKER_LABELS.get(data.get("role"), str(data.get("role")).upper())
        text = data.get("content", "")
        if data.get("role") == "user" and text.strip() in self._injected:
            self._injected.remove(text.strip())  # we already printed this line when we sent it
            return
        self._note_turn("caller" if data.get("role") == "user" else "maya", text)
        if self._handoff_pending and data.get("role") == "assistant":
            self._closing_text_seen = True  # this is her goodbye, not the sentence before the tool call
        self.show(label, text)

    def _note_turn(self, role: str, text: str) -> None:
        self.state.add_turn(role, text)
        if role == "caller":
            self.analytics.add_caller_turn()

    def on_LatencyReport(self, data):
        self.analytics.add_latency(data)  # the full report is already in the transcript

    def on_UserStartedSpeaking(self, data):
        # Barge-in: stop talking over the caller by dropping audio we have not played yet.
        self.speaker.flush()
        self.info("caller started speaking, playback flushed")

    def on_AgentAudioDone(self, data):
        self._agent_done.set()
        if self._handoff_pending and self._closing_text_seen:
            self._closing_done.set()

    def on_FunctionCallRequest(self, data):
        for call in data.get("functions", []):
            if not call.get("client_side"):
                self.info(f"server-side function {call.get('name')} (nothing for us to do)")
                continue
            # A separate task, so a slow tool never stops us reading audio.
            self._calls[call["id"]] = asyncio.ensure_future(self._answer_function_call(call))

    def on_FunctionCallCancelled(self, data):
        # The caller kept talking, so the request is void: do the work no more, send no response.
        for call in data.get("functions", []):
            task = self._calls.pop(call.get("id"), None)
            if task:
                task.cancel()
            self.info(f"function call {call.get('name')} cancelled by the server")

    async def _run_tool_safely(self, name: str, raw_arguments: str):
        """Run the tool in a thread with a time limit.

        Always returns (result, failure_reason_or_None), whatever happens, so there is something to send back.
        """
        try:
            # A thread, because reading or writing the workbook is blocking work.
            result = await asyncio.wait_for(asyncio.to_thread(self.tool_runner, name, raw_arguments),
                                            self.tool_timeout_s)
            return result, failure_reason(result)
        except asyncio.TimeoutError:
            # The thread cannot be killed; it may finish later. Writes are idempotent, so a retry is safe.
            return timeout_result(), f"timeout after {self.tool_timeout_s:g}s"
        except Exception as error:  # run_tool never raises, but a custom runner might
            return ({"status": "error", "simulation": True, "message": "The tool failed unexpectedly."},
                    f"{type(error).__name__} in the tool runner")

    async def _answer_function_call(self, call: dict) -> None:
        name, call_id = call.get("name", "?"), call.get("id")
        raw_arguments = call.get("arguments") or "{}"  # a JSON *string*, not an object
        print(f"TOOL -> {name} {raw_arguments}", flush=True)
        started = time.perf_counter()
        result, reason = await self._run_tool_safely(name, raw_arguments)
        elapsed_ms = round((time.perf_counter() - started) * 1000)

        content = result if isinstance(result, str) else json.dumps(result)  # content must be a string
        status = result.get("status") if isinstance(result, dict) else "UNREADABLE"
        print(f"TOOL <- {name} {status} ({elapsed_ms} ms) {content[:160]}", flush=True)
        self.transcript.log("tool", {"name": name, "id": call_id, "arguments": raw_arguments,
                                     "result": result, "duration_ms": elapsed_ms})
        if reason:
            self.failure("tool_failed", reason, tool=name)
        self.state.record_tool(name, status, reason, describe_outcome(name, result))
        handoff_ok = name == HANDOFF_TOOL and status == "success"
        if handoff_ok:
            self._handoff_pending = True  # from now on, listen for Maya's goodbye
        try:
            await self.send_json({"type": "FunctionCallResponse", "id": call_id, "name": name, "content": content})
            if handoff_ok:
                self._handoff_sent.set()
        except ConnectionClosed:
            self.failure("connection_lost", "could not send the tool result", tool=name)
        self._calls.pop(call_id, None)

    def on_Error(self, data):
        self.problem("ERROR", data)
        self.server_error = data  # Error is fatal: receive_loop ends the call

    def on_Warning(self, data):
        self.problem("WARNING", data)

    def on_other(self, data):
        pass  # AgentThinking, LatencyReport ... only shown with --verbose

    async def _next_message(self):
        return await asyncio.wait_for(self.ws.recv(), 15)

    async def receive_loop(self) -> None:
        try:
            async for message in self.ws:
                self.handle(message)
                if self.server_error:
                    code = self.server_error.get("code", "?")
                    self.failure("server_error", f"{code}: {self.server_error.get('description')}")
                    hint = ERROR_HINTS.get(code, "")
                    raise SessionError(f"Deepgram ended the call with an error ({code}). {hint}".strip())
        except ConnectionClosedError as error:
            # No proper goodbye from the server: the network dropped or Deepgram crashed.
            self.failure("connection_lost", str(error))
            raise SessionError("The connection to Deepgram was lost, so the call has ended. "
                               "Check your internet connection, then start a new call.") from error
        self.info("Deepgram closed the connection")

    # ---------- background jobs ----------

    async def mic_loop(self) -> None:
        try:
            async for block in self.mic.chunks():
                if self.echo_guard and self.speaker.is_active():
                    # Laptop speakers feed Maya's voice back into the mic, and she would answer herself.
                    # Send silence of the same length, so the audio stream stays continuous.
                    block = bytes(len(block))
                await self.ws.send(block)
        except ConnectionClosed:
            await asyncio.Event().wait()  # let receive_loop explain what happened

    async def keepalive_loop(self) -> None:
        # In text mode no audio flows, so without this the server would hang up.
        try:
            while True:
                await asyncio.sleep(self.keepalive_s)
                await self.send_json({"type": "KeepAlive"})
        except ConnectionClosed:
            await asyncio.Event().wait()  # let receive_loop explain what happened

    async def handoff_watcher(self) -> None:
        """After a handoff: let Maya say goodbye, then end the call (it is only a simulation)."""
        await self._handoff_sent.wait()
        try:
            await asyncio.wait_for(self._closing_done.wait(), self.handoff_timeout_s)
        except asyncio.TimeoutError:
            self.info(f"no goodbye heard within {self.handoff_timeout_s:g}s, ending the call anyway")
        # AgentAudioDone only means the server has SENT the audio; wait until the speaker has played it.
        waited = 0.0
        while self.speaker.is_active() and waited < PLAYBACK_DRAIN_MAX_S:
            await asyncio.sleep(0.1)
            waited += 0.1
        self.handed_off = True
        self.info("handoff complete (simulated), ending the call")

    # ---------- lifecycle ----------

    async def _handshake(self) -> None:
        """Wait for Welcome, send Settings, wait for SettingsApplied."""
        await self._wait_for("Welcome")
        await self.send_json(self.settings)
        await self._wait_for("SettingsApplied")

    async def _wait_for(self, wanted: str) -> None:
        while True:
            data = self.handle(await self._next_message())
            if data is None:
                continue
            if data.get("type") == wanted:
                return
            if data.get("type") == "Error":
                raise SessionError(f"Deepgram refused to start the session: {data.get('description')}")

    async def run(self, driver) -> None:
        """Run one conversation. `driver` is an async function(session) that ends it by returning."""
        reason = "finished"
        try:
            self.speaker.start()
            async with connect(self.url, additional_headers=auth_headers(self.api_key), open_timeout=15) as ws:
                self.ws = ws
                await self._handshake()
                jobs = [self.receive_loop(), driver(self), self.handoff_watcher()]
                if self.mic:
                    self.mic.start()
                    jobs.append(self.mic_loop())
                else:
                    jobs.append(self.keepalive_loop())
                await self._run_until_one_finishes(jobs)
        except asyncio.CancelledError:
            reason = "interrupted"  # Ctrl+C
            raise
        except Exception as error:
            reason = f"error: {type(error).__name__}"
            raise
        finally:
            if self.handed_off and reason == "finished":
                reason = "handoff"
            self._finish_analytics()
            for task in self._calls.values():
                task.cancel()
            if self.mic:
                self.mic.stop()
            self.speaker.stop()
            self.transcript.log("client", {"type": "SessionEnd", "reason": reason})
            self.transcript.close()

    def _finish_analytics(self) -> None:
        """Build the calls-sheet row and keep a copy in the transcript (agent.py writes it to the sheet)."""
        self.call_row = self.analytics.finish(self.state)
        if self.call_row:
            self.transcript.log("analytics", self.call_row)
            if note := disagreement(self.call_row, self.state):
                self.transcript.log("analytics_note", {"disagreement": note})
                self.info(f"analytics: {note}")

    @staticmethod
    async def _run_until_one_finishes(coroutines) -> None:
        """Like a task group, but works on Python 3.10: when one job ends, stop the rest."""
        tasks = [asyncio.ensure_future(c) for c in coroutines]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()  # re-raise a job's error, if it had one
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
