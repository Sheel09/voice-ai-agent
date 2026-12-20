"""A fake Deepgram Voice Agent server for offline tests.

It speaks just enough of the protocol (docs: developers.deepgram.com/docs/voice-agent):
  server -> Welcome; after Settings: SettingsApplied, then the greeting as
  ConversationText + binary audio + AgentAudioDone.
  client InjectUserMessage -> ConversationText(user), AgentThinking,
  ConversationText(assistant), audio, AgentAudioDone.
It rejects a first message that is not Settings, like the real server.
"""
import asyncio
import json

from websockets.asyncio.server import serve

FAKE_AUDIO = b"\x01\x00" * 480  # 20 ms of "audio"


class FakeDeepgram:
    def __init__(self, echo_user_text: bool = True, closing_reply: str | None = None, stray_done: bool = False):
        self.echo_user_text = echo_user_text
        self.closing_reply = closing_reply  # what Maya says after a transfer_to_human result (None = silence)
        self.stray_done = stray_done        # send an AgentAudioDone for the sentence BEFORE the tool call first
        self.received: list[dict] = []      # every JSON message from the client, in order
        self.audio_blocks = 0               # binary frames from the client (microphone)
        self.audio_bytes = 0
        self.loud_bytes = 0                 # bytes that were not silence
        self.headers: dict = {}
        self.connection_closed = asyncio.Event()
        self._ws = None
        self._server = None
        self.url = ""

    async def __aenter__(self):
        self._server = await serve(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc):
        self._server.close()
        await self._server.wait_closed()

    async def push(self, message: dict) -> None:
        """Send an extra server event to the connected client (e.g. UserStartedSpeaking)."""
        await self._ws.send(json.dumps(message))

    def drop(self) -> None:
        """Cut the TCP connection without a proper WebSocket goodbye (like a network failure)."""
        self._ws.transport.abort()

    async def _send(self, ws, message: dict) -> None:
        await ws.send(json.dumps(message))

    async def _speak(self, ws, text: str) -> None:
        await self._send(ws, {"type": "ConversationText", "role": "assistant", "content": text})
        await ws.send(FAKE_AUDIO)
        await self._send(ws, {"type": "AgentAudioDone"})

    async def _handle(self, ws):
        self._ws = ws
        self.headers = {"Authorization": ws.request.headers.get("Authorization")}  # Headers lookup ignores case
        await self._send(ws, {"type": "Welcome", "request_id": "fake-request-id"})
        try:
            async for frame in ws:
                if isinstance(frame, bytes):
                    self.audio_blocks += 1
                    self.audio_bytes += len(frame)
                    self.loud_bytes += len(frame) if any(frame) else 0
                    continue
                message = json.loads(frame)
                self.received.append(message)
                await self._react(ws, message)
        except Exception:
            pass
        finally:
            self.connection_closed.set()

    async def _react(self, ws, message: dict) -> None:
        kind = message.get("type")
        if len(self.received) == 1 and kind != "Settings":
            await self._send(ws, {"type": "Error", "code": "NON_SETTINGS_MESSAGE_BEFORE_SETTINGS",
                                  "description": "Send Settings first"})
            await ws.close()
        elif kind == "Settings":
            problem = self.validate_settings(message)
            if problem:
                await self._send(ws, {"type": "Error", "code": "INVALID_SETTINGS", "description": problem})
                return
            await self._send(ws, {"type": "SettingsApplied"})
            if message["agent"].get("greeting"):
                await self._speak(ws, message["agent"]["greeting"])
        elif kind == "FunctionCallResponse" and message.get("name") == "transfer_to_human" and self.closing_reply:
            if self.stray_done:
                await self._send(ws, {"type": "AgentAudioDone"})
                await asyncio.sleep(0.2)
            await self._speak(ws, self.closing_reply)
        elif kind == "InjectUserMessage":
            if self.echo_user_text:
                await self._send(ws, {"type": "ConversationText", "role": "user", "content": message["content"]})
            await self._send(ws, {"type": "AgentThinking", "content": "thinking"})
            await self._speak(ws, f"Fake reply to: {message['content']}")

    @staticmethod
    def validate_settings(settings: dict) -> str:
        """Return a problem description, or '' if the Settings look valid."""
        agent = settings.get("agent", {})
        for part in ("listen", "think", "speak"):
            if "provider" not in agent.get(part, {}):
                return f"agent.{part}.provider is missing"
        if not agent["think"].get("prompt"):
            return "agent.think.prompt is missing"
        if "language" in agent["speak"]["provider"]:
            return "Deepgram voices reject a language field"
        for function in agent["think"].get("functions", []):
            if not {"name", "description", "parameters"} <= function.keys():
                return f"function {function.get('name')} is incomplete"
            # A real server said exactly this when we sent the filler fields without Think Live.
            if "think_live" not in agent and any(k.startswith(("initial_agent_filler", "agent_filler")) for k in function):
                return f"Function '{function['name']}': agent filler needs agent.think_live"
        for item in agent.get("context", {}).get("messages", []):  # History items, as in Deepgram's docs
            conversational = item.get("role") in ("user", "assistant") and "content" in item
            if item.get("type") != "History" or not (conversational or "function_calls" in item):
                return f"bad History item: {item}"
        audio = settings.get("audio", {})
        if audio.get("input", {}).get("encoding") != "linear16":
            return "audio.input.encoding must be linear16"
        return ""
