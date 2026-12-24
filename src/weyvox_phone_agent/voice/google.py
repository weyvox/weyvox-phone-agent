"""The voice of Google: Gemini Live.

It takes turns: it hears the other person out, answers, and stops when it is interrupted. A question for this program's
brain is a function the model calls. The sound arrives faster than it is spoken, so this side keeps the time: it knows what
has been heard on the line, gives out the words along with the sound, and waits for a pause before it speaks up for the
program.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections import deque
from dataclasses import dataclass

import websockets

from ..errors import ServiceError, with_words
from ..line.buffers import VOICE_LOUDNESS
from ..line.g711 import FRAME_MS, Narrowing
from ..texts import t
from .session import VoiceSession
from .transcribe import BATCH_FRAMES, Transcriber

log = logging.getLogger(__name__)

URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
MODEL = "gemini-live-1"
TRANSCRIBE_MODEL = "gemini-transcribe-live-1"

# US dollars, https://ai.google.dev/gemini-api/docs/pricing. Google counts tokens and gives these prices for a minute.
HEARD_MINUTE, SPOKEN_MINUTE = 0.005, 0.018
TRANSCRIBE_MINUTE = 0.0064
# For a million tokens: what the model reads, reads again, and writes.
_READ = {"TEXT": 0.75, "AUDIO": 3.00}
_READ_AGAIN = {"TEXT": 0.0375, "AUDIO": 0.15}
_WRITTEN = {"TEXT": 4.50, "AUDIO": 12.00}

ASK = "ask_backend"
PHONE = (
    "[phone system]"  # how the program's own messages begin, so that they are not taken for the other person's words
)
_SOUND = "audio/pcm;rate=8000"  # the model is made for phone lines, too: the sound is not converted up
_PAUSE_MS = 700  # this much silence, and the other person has finished
# With every answer the model reads the whole conversation again, and that is paid for. After about ten minutes the older
# half is dropped; the brain still has all of it in writing.
_MEMORY = {"triggerTokens": "16000", "slidingWindow": {"targetTokens": "8000"}}
_A_WORD = 100 // FRAME_MS  # frames of sound in a row; less is a click
_ANSWER = 2.0  # seconds: when the other person has spoken, the model answers by itself within this time
_PATIENCE = 4.0  # with noise on the line a pause may never come
_STUCK = 5.0  # the end of an answer was never announced


@dataclass
class _Errand:
    """Something the program wants to say or tell as soon as there is a pause."""

    text: str
    aloud: bool
    by: float
    greeting: bool = False


class GoogleVoice(VoiceSession):
    company = "Google"

    def __init__(self, *arguments) -> None:
        super().__init__(*arguments)
        self._narrowing = Narrowing(self._setup.codec)
        self._errands: deque[_Errand] = deque()
        self._questions: set[str] = set()  # function calls that wait for their answer
        self._words: deque[tuple[float, str]] = deque()  # the agent's words and when they are heard
        self._talking = False  # an answer is being generated
        self._last_sound = 0.0
        self._plays_until = 0.0  # when the sound received so far will have been heard
        self._answered_at = self._caller_at = 0.0
        self._loud_frames = 0
        self._leave_by = 0.0
        self._spoken = 0.0  # seconds
        self._usage: dict = {}  # of the current turn
        self._turn_over = False
        self._paid = 0.0  # for the turns before

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self._key}

    def _opening(self) -> dict:
        setup = self._setup
        question = {
            "type": "OBJECT",
            "properties": {
                "request": {
                    "type": "STRING",
                    "description": "What the other person wants or what you need, with every detail they gave",
                }
            },
            "required": ["request"],
        }
        ask = {
            "name": ASK,
            "description": (
                "The only way to look something up, to do something or to end the call. Call it as soon as one of the "
                "conditions in your instructions is met, before you say anything that depends on the result."
            ),
            "parameters": question,
            "behavior": "NON_BLOCKING",
        }
        return {
            "setup": {
                "model": f"models/{MODEL}",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": setup.voice}},
                        "languageCode": setup.language,
                    },
                },
                "systemInstruction": {"parts": [{"text": self._instructions()}]},
                "tools": [{"functionDeclarations": [ask]}],
                "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": _PAUSE_MS}},
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "contextWindowCompression": _MEMORY,
            }
        }

    def _instructions(self) -> str:
        """The model takes no earlier messages at the start, so a conversation that goes on is told in the instructions."""
        setup = self._setup
        parts = [setup.instructions]
        if setup.history:
            names = {"agent": "you", "caller": "caller"}
            said = "\n".join(f"{names[line['role']]}: {line['text']}" for line in setup.history)
            parts.append(f"The call is going on already. What has been said:\n<conversation>\n{said}\n</conversation>")
        parts.append(f"When {PHONE} says that the line is open, do this: {setup.first_words}")
        return "\n\n".join(parts)

    def _is_open(self, event: dict) -> bool:
        return "setupComplete" in event

    def _refusal(self, reason: str) -> ServiceError:
        lower = reason.lower()
        if "api key" in lower and ("not valid" in lower or "expired" in lower):
            return ServiceError(t("{service} did not accept the key.", service="Google"), 401, said=reason)
        if "quota" in lower or "exhausted" in lower or "billing" in lower:
            return ServiceError(with_words(t("The Google account has reached a limit."), reason), 429, said=reason)
        return super()._refusal(reason)

    # To the model.

    def hear(self, frame: bytes) -> None:
        super().hear(frame)
        loud = self._setup.codec.loudness(frame) >= VOICE_LOUDNESS
        self._loud_frames = self._loud_frames + 1 if loud else 0
        if self._loud_frames >= _A_WORD:
            self._caller_at = time.monotonic()

    def _sound(self, audio: bytes) -> dict:
        data = base64.b64encode(self._setup.codec.pcm(audio)).decode()
        return {"realtimeInput": {"audio": {"data": data, "mimeType": _SOUND}}}

    def begin(self) -> None:
        self._wait_for_a_pause("The line is open.", aloud=True, greeting=True)

    def say(self, text: str, task: str | None = None) -> None:
        if not self._answer(task, {"say_now": text}):
            self._wait_for_a_pause(f"Say this now in your own words: {text}", aloud=True)

    def tell(self, text: str, task: str | None = None) -> None:
        rule = "This is for you to know, not to read out. Speak only if the other person is waiting for an answer."
        if not self._answer(task, {"note": text, "rule": rule}):
            self._wait_for_a_pause(f"For you to know, not to say: {text}", aloud=False)

    def _answer(self, task: str | None, result: dict) -> bool:
        """The answer to a function call. False: the model does not wait for this one, or not any more."""
        if task not in self._questions:
            return False
        self._questions.discard(task)
        answer = {"id": task, "name": ASK, "response": result, "scheduling": "WHEN_IDLE"}
        self._post({"toolResponse": {"functionResponses": [answer]}})
        return True

    def _wait_for_a_pause(self, text: str, aloud: bool, greeting: bool = False) -> None:
        self._errands.append(_Errand(f"{PHONE} {text}", aloud, time.monotonic() + _PATIENCE, greeting))

    async def _watch(self) -> None:
        while not self._closing:
            now = time.monotonic()
            while self._words and self._words[0][0] <= now:
                self._events.on_agent_words(self._words.popleft()[1])
            if self._errands and self._errands[0].greeting and self.has_spoken:
                self._errands.popleft()  # the other person spoke first and has been answered: that was the greeting
            if self._errands and self._is_pause(now, self._errands[0].by):
                self._run_errand(self._errands.popleft(), now)
            if self._leave_by and (now >= self._leave_by or self._is_pause(now, self._leave_by)):
                self._lost("Google asked for a new connection")
            await asyncio.sleep(0.04)

    def _is_pause(self, now: float, by: float) -> bool:
        """Whether the model can be addressed now without cutting off anybody. `by`: not later than this, if it is quiet."""
        if now < self._plays_until or (self._talking and now - self._last_sound < _STUCK):
            return False
        return now >= by or self._caller_at <= self._answered_at or now - self._caller_at > _ANSWER

    def _run_errand(self, errand: _Errand, now: float) -> None:
        turn = {"role": "user", "parts": [{"text": errand.text}]}
        self._post({"clientContent": {"turns": [turn], "turnComplete": errand.aloud}})
        if errand.aloud:  # an answer is on its way; the next errand waits for its end
            self._talking, self._last_sound = True, now

    # From the model.

    def _handle(self, event: dict) -> str | None:
        if usage := event.get("usageMetadata"):
            self._usage = usage  # the last report of a turn is the one that counts
        for call in (event.get("toolCall") or {}).get("functionCalls") or []:
            self._questions.add(call["id"])
            self._events.on_task(call["id"], str((call.get("args") or {}).get("request") or ""))
        for task in (event.get("toolCallCancellation") or {}).get("ids") or []:
            self._questions.discard(task)
        if leaving := event.get("goAway"):
            self._leave_by = time.monotonic() + max(0.0, _seconds(leaving.get("timeLeft")) - 3)
        if content := event.get("serverContent"):
            self._content(content)
        return None

    def _content(self, content: dict) -> None:
        now = time.monotonic()
        if words := (content.get("inputTranscription") or {}).get("text"):
            self._events.on_caller_words(words)
        for part in (content.get("modelTurn") or {}).get("parts") or []:
            if data := (part.get("inlineData") or {}).get("data"):
                self._play(base64.b64decode(data), now)
        if words := (content.get("outputTranscription") or {}).get("text"):
            self._words.append((self._plays_until, words))
        if content.get("interrupted"):
            self._words.clear()
            self._narrowing.clear()
            self._plays_until = now
            self._events.on_interrupted()
        if content.get("interrupted") or content.get("generationComplete") or content.get("turnComplete"):
            self._talking = False
            self._answered_at = max(now, self._plays_until)
        self._turn_over = bool(content.get("turnComplete")) or self._turn_over

    def _play(self, pcm: bytes, now: float) -> None:
        if self._turn_over:  # a new turn begins: what the last one cost is final
            self._paid += price(self._usage)
            self._usage, self._turn_over = {}, False
        audio = self._narrowing.feed(pcm)
        seconds = len(audio) / 8000
        self.has_spoken = self._talking = True
        self._last_sound = now
        self._spoken += seconds
        self._plays_until = max(now, self._plays_until) + seconds
        self._events.on_audio(audio)

    @property
    def cost(self) -> float:
        if not self._paid and not self._usage:  # nothing was reported: Google's own prices for a minute
            return self.seconds / 60 * HEARD_MINUTE + self._spoken / 60 * SPOKEN_MINUTE
        return self._paid + price(self._usage)


def _seconds(duration: object) -> float:
    try:
        return float(str(duration).removesuffix("s"))
    except ValueError:
        return 10.0


def price(usage: dict) -> float:
    """US dollars for one turn, from Google's own count of the tokens."""

    def tokens(name: str) -> dict[str, int]:
        return {item.get("modality", "TEXT"): int(item.get("tokenCount") or 0) for item in usage.get(name) or []}

    known = int(usage.get("cachedContentTokenCount") or 0) / max(1, int(usage.get("promptTokenCount") or 0))
    read, written = tokens("promptTokensDetails"), tokens("responseTokensDetails")
    millionths = sum(
        count * ((1 - known) * _READ.get(kind, 0.75) + known * _READ_AGAIN.get(kind, 0.0375))
        for kind, count in read.items()
    )
    millionths += sum(count * _WRITTEN.get(kind, 4.50) for kind, count in written.items())
    millionths += int(usage.get("thoughtsTokenCount") or 0) * _WRITTEN["TEXT"]
    millionths += int(usage.get("toolUsePromptTokenCount") or 0) * _READ["TEXT"]
    return millionths / 1_000_000


class GoogleTranscriber(Transcriber):
    """The service hears by itself where an utterance ends, so it gets everything, silence too."""

    async def _run(self) -> None:
        failures = 0
        while failures < 3:
            begun = time.monotonic()
            try:
                await self._session()
                return
            except (OSError, websockets.WebSocketException) as error:
                failures = 1 if time.monotonic() - begun > 30 else failures + 1
                log.warning("transcription was interrupted: %s", type(error).__name__)
                await asyncio.sleep(0.5)

    async def _session(self) -> None:
        async with websockets.connect(
            self._url, additional_headers={"x-goog-api-key": self._key}, compression=None
        ) as socket:
            setup = {
                "model": f"models/{TRANSCRIBE_MODEL}",
                "generationConfig": {"responseModalities": ["TEXT"]},
                "inputAudioTranscription": {"languageCodes": []},
            }
            await socket.send(json.dumps({"setup": setup}))
            while "setupComplete" not in json.loads(await socket.recv()):
                pass
            self._unwritten = False  # something was said that has not come back as words
            reader = asyncio.create_task(self._read(socket))
            try:
                await self._write(socket)
                while self._unwritten and not reader.done():
                    await asyncio.sleep(0.05)
            finally:
                reader.cancel()

    async def _write(self, socket: websockets.ClientConnection) -> None:
        batch: list[bytes] = []
        while True:
            frame = await self._frames.get()
            if frame is not None:
                batch.append(frame)
                self._unwritten = self._unwritten or self._codec.loudness(frame) >= VOICE_LOUDNESS
            if len(batch) >= BATCH_FRAMES or (frame is None and batch):
                self.seconds += len(batch) * FRAME_MS / 1000
                data = base64.b64encode(self._codec.pcm(b"".join(batch))).decode()
                await socket.send(json.dumps({"realtimeInput": {"audio": {"data": data, "mimeType": _SOUND}}}))
                batch = []
            if frame is None:
                await socket.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                return

    async def _read(self, socket: websockets.ClientConnection) -> None:
        async for raw in socket:
            content = json.loads(raw).get("serverContent") or {}
            if words := ((content.get("inputTranscription") or {}).get("text") or "").strip():
                self._unwritten = False
                self._on_words(words + " ")
