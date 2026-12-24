"""The voice of OpenAI: GPT-Live.

It listens while it talks, stops when it is interrupted, and answers small talk by itself. When something has to be looked
up or done it opens a task, and this program's brain answers it. The audio is G.711, the codec of the phone network, so it
goes through without conversion.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time

import websockets

from ..errors import ServiceError, with_words
from ..line.buffers import VOICE_LOUDNESS
from ..line.g711 import FRAME_MS
from ..texts import t
from .session import VoiceSession
from .transcribe import BATCH_FRAMES, Transcriber

log = logging.getLogger(__name__)

URL = "wss://api.openai.com/v1/live/sessions"
MODEL = "gpt-live-1.1"
MINUTE = 0.05  # US dollars, https://developers.openai.com/api/docs/pricing

TRANSCRIBE_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
TRANSCRIBE_MODEL = "gpt-live-transcribe"
TRANSCRIBE_MINUTE = 0.017

_SERVER_SILENCE = 3.0  # audio flows from the server all the time once it has spoken; this long without it: a dead line
_APPEND_LIMIT = 900  # characters: safely within the 500 tokens one append may carry, in any language


class OpenAiVoice(VoiceSession):
    company = "OpenAI"

    def __init__(self, *arguments) -> None:
        super().__init__(*arguments)
        self._billed = 0.0  # seconds, as the service counts them

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    def _opening(self) -> dict:
        setup = self._setup
        kinds = {"caller": ("user", "input_text"), "agent": ("assistant", "output_text")}
        history = [
            {"type": "message", "role": role, "content": [{"type": kind, "text": line["text"]}]}
            for line in setup.history
            for role, kind in [kinds[line["role"]]]
        ]
        session = {
            "model": MODEL,
            "instructions": setup.instructions,
            "input": history,
            "audio": {"format": {"type": setup.codec.live_format, "rate": 8000}, "output": {"voice": setup.voice}},
            "speech_eagerness": "medium",
            "delegation": {"type": "client"},
            "store": False,
        }
        return {"type": "session.start", "session": session}

    def _is_open(self, event: dict) -> bool:
        if event.get("type") == "error":
            error = event.get("error") or {}
            code, said = str(error.get("code") or ""), str(error.get("message") or "")[:300]
            if status := {"invalid_api_key": 401, "insufficient_quota": 402}.get(code):
                raise ServiceError.http(self.company, status, "")
            message = t("{service} did not start the voice.", service=self.company)
            raise ServiceError(with_words(message, said or code), 0, code, said)
        return event.get("type") == "session.started"

    def _sound(self, audio: bytes) -> dict:
        return {"type": "session.input_audio.append", "audio": base64.b64encode(audio).decode()}

    def begin(self) -> None:
        self.say(self._setup.first_words)

    def say(self, text: str, task: str | None = None) -> None:
        self._append("commentary", text, task)

    def tell(self, text: str, task: str | None = None) -> None:
        self._append("thinking", text, task)

    def _append(self, kind: str, text: str, task: str | None) -> None:
        for part in split(text, _APPEND_LIMIT):
            self._post({"type": f"session.{kind}.append", "delegation_id": task, "content": part})

    def _handle(self, event: dict) -> str | None:
        match event.get("type"):
            case "session.output_audio.delta":
                self.has_spoken = True
                self._events.on_audio(base64.b64decode(event["delta"]))
            case "session.input_transcript.delta":
                self._events.on_caller_words(event.get("delta") or "")
            case "session.output_transcript.delta":
                self._events.on_agent_words(event.get("delta") or "")
            case "session.delegation.created":
                self._events.on_task(event["delegation"]["id"], "")
            case "session.usage.updated" | "session.closed" as kind:
                self._billed = max(self._billed, float((event.get("usage") or {}).get("seconds") or 0))
                if kind == "session.closed":
                    return event.get("reason") or "the session was closed"
            case "error":
                error = event.get("error") or {}
                log.warning("voice error: %s %s", error.get("code"), error.get("message"))
        return None

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            if self.has_spoken and time.monotonic() - self._last_message > _SERVER_SILENCE:
                self._lost("the voice went silent")
                return

    async def _say_goodbye(self) -> None:
        """The answer tells the final length of the session."""
        await self._socket.send(json.dumps({"type": "session.close"}))
        await self._ended.wait()

    @property
    def seconds(self) -> float:
        return self._billed or super().seconds  # if the service did not report: what was sent is close

    @property
    def cost(self) -> float:
        return self.seconds / 60 * MINUTE


def split(text: str, limit: int) -> list[str]:
    """Pieces of a text no longer than `limit`, cut at the end of a sentence or at least between words."""
    text = text.strip()
    pieces = []
    while len(text) > limit:
        head = text[:limit]
        ends = [match.end() for match in re.finditer(r"[.!?…。！？]\s|\n", head)]
        cut = ends[-1] if ends and ends[-1] > limit // 3 else head.rfind(" ") + 1 or limit
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    return [*pieces, text] if text else pieces


_QUIET_FRAMES = 1200 // FRAME_MS  # this much silence ends an utterance
_LONGEST_FRAMES = 30_000 // FRAME_MS  # a monologue is written down in parts


class OpenAiTranscriber(Transcriber):
    """The program cuts the audio into utterances itself. Silence between them is not sent and costs nothing."""

    async def _run(self) -> None:
        async with websockets.connect(
            self._url, additional_headers={"Authorization": f"Bearer {self._key}"}, compression=None
        ) as socket:
            audio = {
                "format": {"type": "audio/pcm", "rate": 24000},
                "transcription": {"model": TRANSCRIBE_MODEL},
                "turn_detection": None,
            }
            session = {"type": "transcription", "audio": {"input": audio}}
            await socket.send(json.dumps({"type": "session.update", "session": session}))
            waiting: set[int] = set()
            reader = asyncio.create_task(self._read(socket, waiting))
            try:
                await self._write(socket, waiting)
                while waiting and not reader.done():
                    await asyncio.sleep(0.05)
            finally:
                reader.cancel()

    async def _write(self, socket: websockets.ClientConnection, waiting: set[int]) -> None:
        batch: list[bytes] = []
        voiced = quiet = length = utterances = 0
        while True:
            frame = await self._frames.get()
            if frame is not None:
                if self._codec.loudness(frame) >= VOICE_LOUDNESS:
                    voiced, quiet = voiced + 1, 0
                else:
                    quiet += 1
                if not voiced:
                    batch = [*batch, frame][-BATCH_FRAMES:]  # keep the breath before the first word
                    continue
                batch.append(frame)
                length += 1
            if voiced and batch and (frame is None or len(batch) >= BATCH_FRAMES):
                pcm = b"".join(self._codec.pcm24(item) for item in batch)
                self.seconds += len(batch) * FRAME_MS / 1000
                batch = []
                await socket.send(
                    json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()})
                )
            if voiced and (frame is None or quiet >= _QUIET_FRAMES or length >= _LONGEST_FRAMES):
                if length >= BATCH_FRAMES:  # the shortest piece the service accepts as an utterance
                    utterances += 1
                    waiting.add(utterances)
                    await socket.send(json.dumps({"type": "input_audio_buffer.commit"}))
                voiced = quiet = length = 0
            if frame is None:
                return

    async def _read(self, socket: websockets.ClientConnection, waiting: set[int]) -> None:
        async for raw in socket:
            event = json.loads(raw)
            if event.get("type") == "conversation.item.input_audio_transcription.completed":
                waiting.discard(min(waiting, default=0))
                if words := (event.get("transcript") or "").strip():
                    self._on_words(words + " ")
            elif event.get("type") in ("error", "conversation.item.input_audio_transcription.failed"):
                waiting.discard(min(waiting, default=0))
                log.warning("transcription error: %s", (event.get("error") or {}).get("message"))
