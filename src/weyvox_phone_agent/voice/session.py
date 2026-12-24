"""What every voice has in common: a model that hears the other person and speaks, reached over one web socket."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import websockets

from ..errors import ServiceError, with_words
from ..line.g711 import BYTES_PER_SECOND, Codec
from ..texts import t

log = logging.getLogger(__name__)

_START_TIMEOUT = 10.0
_CLOSE_TIMEOUT = 3.0
_BACKLOG = 250  # messages waiting to be sent, about 10 s of audio
_PULSE = 5.0  # a connection that does not answer a ping within this time is dead
BATCH = 320  # bytes: 40 ms of audio in one message


@dataclass(frozen=True)
class VoiceSetup:
    """What a session starts with."""

    instructions: str
    first_words: str  # what to do as soon as the line is open, usually the greeting
    voice: str
    codec: Codec
    language: str = "en"  # the language of the first words, as a BCP-47 code
    history: list[dict[str, str]] = field(default_factory=list)  # {"role": "caller" | "agent", "text": …}


@dataclass
class VoiceEvents:
    """What the session reports. Every function is called in the event loop."""

    on_audio: Callable[[bytes], None]
    on_interrupted: Callable[[], None]  # the other person spoke: audio that has not been played is not wanted any more
    on_caller_words: Callable[[str], None]
    on_agent_words: Callable[[str], None]
    on_task: Callable[[str, str], None]  # the model needs the brain: the id of the task and, perhaps, what it asks
    on_lost: Callable[[str], None]  # the session ended by itself; the argument says why


class VoiceSession:
    """The part that is the same for every service: the connection, what waits to be sent, and the end.

    A service says how a session is opened, what its events mean, and how to `begin`, `say` and `tell`.
    """

    company = ""

    def __init__(self, key: str, setup: VoiceSetup, events: VoiceEvents, url: str) -> None:
        self._key, self._setup, self._events, self._url = key, setup, events, url
        self._socket: websockets.ClientConnection | None = None
        self._outbox: asyncio.Queue[dict] = asyncio.Queue(_BACKLOG)
        self._audio = bytearray()
        self._tasks: list[asyncio.Task] = []
        self._ended = asyncio.Event()
        self._closing = False
        self._heard = 0  # bytes
        self._last_message = 0.0
        self.has_spoken = False

    # What a service fills in.

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _opening(self) -> dict:
        """The first message of a session."""
        raise NotImplementedError

    def _is_open(self, event: dict) -> bool:
        """Whether this event says that the session has started. Raises `ServiceError` if it says the opposite."""
        raise NotImplementedError

    def _refusal(self, reason: str) -> ServiceError:
        """The service closed the connection instead of starting."""
        return ServiceError(with_words(t("{service} did not start the voice.", service=self.company), reason))

    def _sound(self, audio: bytes) -> dict:
        """The message that carries audio of the other person."""
        raise NotImplementedError

    def _handle(self, event: dict) -> str | None:
        """An event of the running session. Returns a reason if it was the last one."""
        raise NotImplementedError

    async def _watch(self) -> None:
        """Work that goes on besides sending and receiving."""

    async def _say_goodbye(self) -> None:
        """Whatever the service wants to hear before the connection is closed."""

    def begin(self) -> None:
        """The line is open: greet, or go on where the last session stopped."""
        raise NotImplementedError

    def say(self, text: str, task: str | None = None) -> None:
        """Something to say aloud. The model puts it in its own words."""
        raise NotImplementedError

    def tell(self, text: str, task: str | None = None) -> None:
        """Something to know without saying it."""
        raise NotImplementedError

    @property
    def seconds(self) -> float:
        """How long the session has lasted, measured in audio."""
        return self._heard / BYTES_PER_SECOND

    @property
    def cost(self) -> float:
        """US dollars so far."""
        raise NotImplementedError

    # What is the same everywhere.

    async def open(self) -> None:
        """Connect and start. Raises `ServiceError` with a sentence a person can act on."""
        try:
            async with asyncio.timeout(_START_TIMEOUT):
                self._socket = await websockets.connect(
                    self._url,
                    additional_headers=self._headers(),
                    max_size=8 * 1024 * 1024,
                    compression=None,
                    ping_interval=_PULSE,
                    ping_timeout=_PULSE,
                )
                await self._socket.send(json.dumps(self._opening()))
                while not self._is_open(json.loads(await self._socket.recv())):
                    pass
        except websockets.InvalidStatus as error:
            raise ServiceError.http(self.company, error.response.status_code, error.response.body or b"") from error
        except websockets.ConnectionClosed as error:
            raise self._refusal(error.rcvd.reason if error.rcvd else "") from error
        except TimeoutError as error:
            await self._drop()
            raise ServiceError(t("{service} did not start the voice in time.", service=self.company)) from error
        except (OSError, websockets.WebSocketException, ValueError) as error:
            await self._drop()
            raise ServiceError(
                t("{service} cannot be reached. Check the internet connection.", service=self.company)
            ) from error
        except ServiceError:
            await self._drop()
            raise
        self._last_message = time.monotonic()
        self._tasks = [asyncio.create_task(work, name="voice") for work in (self._read(), self._write(), self._watch())]

    def hear(self, frame: bytes) -> None:
        """One frame of the caller's audio. Silence must be sent too: the model keeps its time by it."""
        self._audio += frame
        self._heard += len(frame)
        if len(self._audio) >= BATCH:
            self._post(self._sound(bytes(self._audio)))
            self._audio.clear()

    def _post(self, message: dict) -> None:
        if self._closing:
            return
        try:
            self._outbox.put_nowait(message)
        except asyncio.QueueFull:
            self._lost("the network stands still")

    async def _write(self) -> None:
        with contextlib.suppress(websockets.ConnectionClosed):
            while True:
                await self._socket.send(json.dumps(await self._outbox.get()))

    async def _read(self) -> None:
        reason = "the connection closed"
        try:
            async for raw in self._socket:
                self._last_message = time.monotonic()
                if last := self._handle(json.loads(raw)):
                    reason = last
                    break
        except websockets.ConnectionClosedError as error:
            reason = (error.rcvd and error.rcvd.reason) or reason
        except (websockets.WebSocketException, OSError, ValueError) as error:
            reason = type(error).__name__
        self._ended.set()
        self._lost(reason)

    def _lost(self, reason: str) -> None:
        if not self._closing:
            self._closing = True
            self._events.on_lost(reason)

    async def close(self) -> None:
        self._closing = True
        if self._socket and self._tasks and not self._ended.is_set():
            with contextlib.suppress(TimeoutError, websockets.WebSocketException, OSError):
                async with asyncio.timeout(_CLOSE_TIMEOUT):
                    await self._say_goodbye()
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        await self._drop()

    async def _drop(self) -> None:
        if self._socket:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(1.0):
                    await self._socket.close()
