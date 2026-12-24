"""Writing down one speaker while a person, not the agent, is talking to the caller."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

import websockets

from ..line.g711 import Codec

log = logging.getLogger(__name__)

BATCH_FRAMES = 5  # 100 ms of sound in one message


class Transcriber:
    """Audio goes in frame by frame; finished utterances come out. A service says how in `_run`."""

    def __init__(self, key: str, codec: Codec, on_words: Callable[[str], None], url: str) -> None:
        self._key, self._codec, self._on_words, self._url = key, codec, on_words, url
        self._frames: asyncio.Queue[bytes | None] = asyncio.Queue(1000)  # None: the speaker has finished
        self._task: asyncio.Task | None = None
        self.seconds = 0.0  # what has been sent and is paid for

    def start(self) -> None:
        self._task = asyncio.create_task(self._work(), name="transcriber")

    def hear(self, frame: bytes) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self._frames.put_nowait(frame)

    async def close(self) -> None:
        """Finish the last utterance and stop."""
        if self._task:
            with contextlib.suppress(asyncio.QueueFull):
                self._frames.put_nowait(None)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._task), 4.0)
            self._task.cancel()

    async def _work(self) -> None:
        try:
            await self._run()
        except (OSError, ValueError, websockets.WebSocketException) as error:
            log.warning("transcription stopped: %s", type(error).__name__)

    async def _run(self) -> None:
        raise NotImplementedError
