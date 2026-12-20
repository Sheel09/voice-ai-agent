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
from websockets.exceptions import ConnectionClosed

from kit.settings import AGENT_URL, PROJECT_ROOT, auth_headers
from kit.tools import run_tool

KEEPALIVE_INTERVAL_S = 8       # Deepgram: one KeepAlive every 8 s while no audio is sent
AUDIO_DONE_TIMEOUT_S = 30      # don't wait forever for a reply in text mode
TRANSCRIPT_DIR = PROJECT_ROOT / "transcripts"

SPEAKER_LABELS = {"user": "CALLER", "assistant": "MAYA"}


class SessionError(RuntimeError):
    """The conversation could not start or the server rejected it."""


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


class Session:
    def __init__(self, settings: dict, api_key: str, speaker, transcript: Transcript, *,
                 mic=None, verbose: bool = False, url: str = AGENT_URL,
                 keepalive_s: float = KEEPALIVE_INTERVAL_S, tool_runner=run_tool):
        self.settings = settings
        self.api_key = api_key
        self.speaker = speaker
        self.transcript = transcript
        self.mic = mic                  # None = text mode (no microphone)
        self.verbose = verbose
        self.url = url
        self.keepalive_s = keepalive_s
        self.tool_runner = tool_runner      # swappable in tests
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

    # ---------- sending ----------

    async def send_json(self, message: dict) -> None:
        if message["type"] != "KeepAlive":  # keep-alives would just be noise in the transcript
            self.transcript.log("client", message)
        await self.ws.send(json.dumps(message))

    async def say(self, text: str, echo: bool = True) -> None:
        """Text mode: pretend the caller said `text`, then wait for the agent to finish talking."""
        self._agent_done.clear()
        self._injected.append(text.strip())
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
        self.info(f"connected, request_id={self.request_id}")

    def on_SettingsApplied(self, data):
        self.info("settings applied, agent is ready")

    def on_ConversationText(self, data):
        label = SPEAKER_LABELS.get(data.get("role"), str(data.get("role")).upper())
        text = data.get("content", "")
        if data.get("role") == "user" and text.strip() in self._injected:
            self._injected.remove(text.strip())  # we already printed this line when we sent it
            return
        self.show(label, text)

    def on_UserStartedSpeaking(self, data):
        # Barge-in: stop talking over the caller by dropping audio we have not played yet.
        self.speaker.flush()
        self.info("caller started speaking, playback flushed")

    def on_AgentAudioDone(self, data):
        self._agent_done.set()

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

    async def _answer_function_call(self, call: dict) -> None:
        name, call_id = call.get("name", "?"), call.get("id")
        raw_arguments = call.get("arguments") or "{}"  # a JSON *string*, not an object
        print(f"TOOL -> {name} {raw_arguments}", flush=True)
        started = time.perf_counter()
        # A thread, because reading the workbook is blocking work.
        result = await asyncio.to_thread(self.tool_runner, name, raw_arguments)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        print(f"TOOL <- {name} {result.get('status')} ({elapsed_ms} ms) {json.dumps(result)[:160]}", flush=True)
        self.transcript.log("tool", {"name": name, "id": call_id, "arguments": raw_arguments,
                                     "result": result, "duration_ms": elapsed_ms})
        await self.send_json({"type": "FunctionCallResponse", "id": call_id, "name": name,
                              "content": json.dumps(result)})  # content must be a string
        self._calls.pop(call_id, None)

    def on_Error(self, data):
        self.problem("ERROR", data)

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
        except ConnectionClosed:
            pass
        self.info("connection closed by the server")

    # ---------- background jobs ----------

    async def mic_loop(self) -> None:
        async for block in self.mic.chunks():
            await self.ws.send(block)

    async def keepalive_loop(self) -> None:
        # In text mode no audio flows, so without this the server would hang up.
        while True:
            await asyncio.sleep(self.keepalive_s)
            await self.send_json({"type": "KeepAlive"})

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
                jobs = [self.receive_loop(), driver(self)]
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
            for task in self._calls.values():
                task.cancel()
            if self.mic:
                self.mic.stop()
            self.speaker.stop()
            self.transcript.log("client", {"type": "SessionEnd", "reason": reason})
            self.transcript.close()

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
