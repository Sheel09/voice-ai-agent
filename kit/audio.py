"""Microphone capture and speaker playback.

sounddevice is imported lazily (only when you actually start a device), so
--text and --script modes work on machines with no audio libraries at all.

Audio format everywhere: 16-bit signed integers (linear16), 24 kHz, mono.
That matches the audio section of our Settings message.
"""
import asyncio
import threading
import time

from kit.settings import SAMPLE_RATE

CHANNELS = 1
BYTES_PER_SAMPLE = 2
BLOCK_MS = 20                                  # small blocks keep the delay low
BLOCK_FRAMES = SAMPLE_RATE * BLOCK_MS // 1000  # 480 samples = 960 bytes per block
ECHO_TAIL_S = 0.5  # keep the mic muted this long after Maya's last sound (speaker delay + room echo)


class AudioUnavailable(RuntimeError):
    """Raised when the sound library or a device is missing. Text mode still works."""


def _sounddevice():
    try:
        import sounddevice
    except (ImportError, OSError) as error:  # OSError = PortAudio library not found
        raise AudioUnavailable(
            "Cannot load the audio library (sounddevice/PortAudio). See the PortAudio note in README.md."
        ) from error
    return sounddevice


class MicCapture:
    """Reads the microphone and puts 20 ms blocks of PCM bytes on an asyncio queue."""

    def __init__(self, max_blocks: int = 500):
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max_blocks)
        self._loop = None
        self._stream = None

    def start(self) -> None:
        sd = _sounddevice()
        self._loop = asyncio.get_running_loop()
        try:
            self._stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
                blocksize=BLOCK_FRAMES, callback=self._on_audio,
            )
            self._stream.start()
        except Exception as error:
            raise AudioUnavailable(f"Cannot open the microphone: {error}") from error

    def _on_audio(self, indata, frames, time_info, status) -> None:
        # This runs on the sound card's own thread, NOT the asyncio thread,
        # so we must hand the data over with call_soon_threadsafe.
        try:
            self._loop.call_soon_threadsafe(self._put, bytes(indata))
        except RuntimeError:
            pass  # the event loop is already closed; we are shutting down

    def _put(self, block: bytes) -> None:
        try:
            self._queue.put_nowait(block)
        except asyncio.QueueFull:
            pass  # better to drop a block than to let memory grow if the network stalls

    async def chunks(self):
        """Async iterator of PCM blocks."""
        while True:
            yield await self._queue.get()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


class Speaker:
    """Plays agent audio. Keeps our own buffer so flush() can cut the agent off instantly."""

    def __init__(self):
        self._buffer = bytearray()
        self._carry = b""        # a stray odd byte, so 16-bit samples never get split
        self._lock = threading.Lock()  # the sound card thread and asyncio both touch the buffer
        self._stream = None
        self._quiet_after = 0.0  # time.monotonic() value until which we count as "still speaking"

    def start(self) -> None:
        sd = _sounddevice()
        try:
            self._stream = sd.RawOutputStream(
                samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16", callback=self._fill,
            )
            self._stream.start()
        except Exception as error:
            raise AudioUnavailable(f"Cannot open the speaker: {error}") from error

    def _fill(self, outdata, frames, time_info, status) -> None:
        """Called by the sound card whenever it needs more samples. Silence if we have none."""
        wanted = frames * CHANNELS * BYTES_PER_SAMPLE
        with self._lock:
            chunk = bytes(self._buffer[:wanted])
            del self._buffer[:wanted]
            if chunk:
                self._quiet_after = time.monotonic() + ECHO_TAIL_S
        outdata[:len(chunk)] = chunk
        outdata[len(chunk):] = bytes(wanted - len(chunk))

    def play(self, pcm: bytes) -> None:
        with self._lock:
            data = self._carry + pcm
            odd = len(data) % BYTES_PER_SAMPLE
            self._carry = data[len(data) - odd:] if odd else b""
            self._buffer += data[:len(data) - odd]

    def flush(self) -> None:
        """Barge-in: the caller started talking, so drop everything not yet played."""
        with self._lock:
            self._buffer.clear()
            self._carry = b""

    def is_active(self) -> bool:
        """True while Maya is making sound, or just stopped. The mic uses this to avoid hearing her."""
        with self._lock:
            return bool(self._buffer) or time.monotonic() < self._quiet_after

    def buffered_seconds(self) -> float:
        with self._lock:
            return len(self._buffer) / (SAMPLE_RATE * BYTES_PER_SAMPLE)

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


class NullSpeaker:
    """Used by --text and --script: the agent still talks, we simply throw the audio away."""

    def start(self) -> None: ...
    def play(self, pcm: bytes) -> None: ...
    def flush(self) -> None: ...
    def is_active(self) -> bool:
        return False

    def stop(self) -> None: ...
