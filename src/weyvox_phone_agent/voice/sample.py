"""A voice to listen to before choosing it: a real greeting, spoken by the service, with the sound of the phone line."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator

from ..errors import ServiceError
from ..line.buffers import VOICE_LOUDNESS
from ..line.g711 import BYTES_PER_SECOND, FRAME_BYTES, FRAME_MS, PCMU
from ..texts import t
from .services import VoiceService
from .session import VoiceEvents, VoiceSession, VoiceSetup

_FIRST_WORD = 10.0  # seconds to wait for it
_NOTHING_MORE = 1.5  # this long without sound, and the service has said everything
_PAUSE = 1.0  # this much silence after the words is the end, too: some services go on sending it
_LONGEST = 12.0

_INSTRUCTIONS = (
    "You are an AI phone agent. A person is choosing your voice and wants to hear it. Speak {language} only, warmly "
    "and naturally, the way you greet a caller. Say what you are asked to say once, and then stay silent."
)
_GREETING = "Say this once, in {language}, as you pick up the phone: Hello, this is {name}. How can I help you?"


async def greeting(service: VoiceService, key: str, speaker: str, language: tuple[str, str], name: str):
    """The sound as it comes, in G.711. `language` is its name and its code. Raises `ServiceError`."""
    spoken, code = language
    sounds: asyncio.Queue[bytes | None] = asyncio.Queue()
    events = VoiceEvents(sounds.put_nowait, *[lambda *_: None] * 4, lambda _: sounds.put_nowait(None))
    first_words = _GREETING.format(language=spoken, name=name or "your AI agent")
    setup = VoiceSetup(_INSTRUCTIONS.format(language=spoken), first_words, speaker, PCMU, code)
    session = service.session(key, setup, events, service.url)
    listening = None
    try:
        await session.open()
        listening = asyncio.create_task(_silence(session))
        session.begin()
        async for sound in _until_the_end(sounds):
            yield sound
    finally:
        if listening:
            listening.cancel()
        await session.close()


async def _silence(session: VoiceSession) -> None:
    """Nobody speaks on this side, but the model keeps its time by what it hears."""
    begun, sent = time.monotonic(), 0
    while True:
        while sent * FRAME_MS / 1000 <= time.monotonic() - begun:
            session.hear(PCMU.silence)
            sent += 1
        await asyncio.sleep(FRAME_MS / 1000)


async def _until_the_end(sounds: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    by = time.monotonic() + _FIRST_WORD
    length = quiet = 0  # bytes: what has been passed on, and the silence at its end
    while length < _LONGEST * BYTES_PER_SECOND and (not length or quiet < _PAUSE * BYTES_PER_SECOND):
        sound = None
        with contextlib.suppress(TimeoutError):
            sound = await asyncio.wait_for(sounds.get(), _NOTHING_MORE if length else max(0.0, by - time.monotonic()))
        if sound is None:
            break
        starts = range(0, len(sound), FRAME_BYTES)
        loud = [at for at in starts if PCMU.loudness(sound[at : at + FRAME_BYTES]) >= VOICE_LOUDNESS]
        quiet = max(0, len(sound) - loud[-1] - FRAME_BYTES) if loud else quiet + len(sound)
        if not length:  # what comes before the first word is not worth waiting for
            sound = sound[loud[0] :] if loud else b""
        if sound:
            length += len(sound)
            yield sound
    if not length:
        raise ServiceError(t("The voice did not speak. Try again."))
