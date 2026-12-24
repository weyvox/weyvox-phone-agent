"""Buffers that turn bursty audio into one steady frame every 20 ms.

Neither class knows the time: each call to `next_frame` is one tick of the line's clock. That keeps them simple to test.
"""

from __future__ import annotations

from .g711 import FRAME_BYTES, FRAME_MS, Codec

VOICE_LOUDNESS = 250.0  # louder than this is a voice or music; quieter is line noise


def _frames(milliseconds: int) -> int:
    return milliseconds // FRAME_MS


class Playout:
    """The agent's audio on its way to the line.

    A voice model sends audio in bursts and, at times, a little slower than real time. This buffer starts a phrase only
    with some audio in reserve, hides a short dip in the middle of a word, and uses the pauses between words to win the
    reserve back or to catch up when it has grown too long. Speech itself is never cut.

    `paced`: the model sends at the speed of speech, so a long reserve means that we are late. A model that sends a whole
    answer at once is not late, and its pauses belong to the answer.
    """

    START_DEPTH = _frames(120)
    MAX_DEPTH = _frames(400)
    START_PATIENCE = _frames(460)  # start with less in reserve rather than wait longer than this
    DIP_LIMIT = _frames(400)  # a longer gap is the end of the phrase, not a dip
    CALM = _frames(10_000)  # this much speech without a dip, and the reserve may shrink again

    def __init__(self, codec: Codec, paced: bool = True) -> None:
        self.codec, self.paced = codec, paced
        self.depth = self.START_DEPTH
        self.dips = 0
        self._audio = bytearray()
        self._playing = False
        self._waited = 0
        self._dip = 0
        self._calm = 0
        self._last_voice = b""

    def push(self, audio: bytes) -> None:
        self._audio += audio

    def clear(self) -> None:
        self._audio.clear()
        self._playing = False
        self._waited = 0
        self._last_voice = b""

    @property
    def seconds_ahead(self) -> float:
        """How long the buffered audio will keep sounding, silence at its end not counted."""
        end = len(self._audio)
        quiet = self.codec.silence[0]
        while end >= FRAME_BYTES and self._audio[end - 1] == quiet and self._is_quiet(end - FRAME_BYTES):
            end -= FRAME_BYTES
        return end // FRAME_BYTES * FRAME_MS / 1000

    def _is_quiet(self, start: int) -> bool:
        return self.codec.loudness(bytes(self._audio[start : start + FRAME_BYTES])) < VOICE_LOUDNESS

    def next_frame(self) -> bytes:
        ready = len(self._audio) // FRAME_BYTES
        if not self._playing:
            if not ready:
                self._waited = 0
                return self.codec.silence
            self._waited += 1
            if ready < self.depth and self._waited < self.START_PATIENCE:
                return self.codec.silence
            self._playing = True
            self._waited = self._dip = 0
        if not ready:
            return self._bridge_dip()
        self._dip = 0
        quiet_ahead = self._is_quiet(0) and (ready == 1 or self._is_quiet(FRAME_BYTES))
        if self.paced and quiet_ahead and ready < self.depth:
            return self.codec.silence  # stretch the pause by a frame: nobody hears it, and the reserve grows
        while self.paced and ready > self.MAX_DEPTH and self._is_quiet(0):
            del self._audio[:FRAME_BYTES]
            ready -= 1
        frame = bytes(self._audio[:FRAME_BYTES])
        del self._audio[:FRAME_BYTES]
        if self.codec.loudness(frame) >= VOICE_LOUDNESS:
            self._last_voice = frame
            self._calm += 1
            if self._calm >= self.CALM and self.depth > self.START_DEPTH:
                self.depth -= 1
                self._calm = 0
        else:
            self._last_voice = b""
        return frame

    def _bridge_dip(self) -> bytes:
        """Audio ran out. In the middle of a word, repeat the last frame ever more quietly: the ear hears an abrupt stop,
        not a fading 20 ms."""
        self._dip += 1
        if self._dip > self.DIP_LIMIT:
            self._audio.clear()  # less than a frame: the end of this phrase does not belong to the next one
            self._playing = False
            self._last_voice = b""
            return self.codec.silence
        if not self._last_voice:
            return self.codec.silence
        if self._dip == 1:
            self.dips += 1
            self._calm = 0
            self.depth = min(self.MAX_DEPTH, self.depth + 2)
        self._last_voice = self.codec.fade(self._last_voice)
        return self._last_voice


class Intake:
    """The caller's audio on its way from the line: packets back in order, losses hidden, one frame per tick."""

    START_DEPTH = _frames(60)
    MAX_DEPTH = _frames(300)
    REORDER = 4  # packets to wait for a missing one before calling it lost
    RESYNC = 100  # a jump this long is a new stream, not a loss

    def __init__(self, codec: Codec) -> None:
        self.codec = codec
        self.lost = 0
        self._audio = bytearray()
        self._early: dict[int, bytes] = {}
        self._expected: int | None = None
        self._playing = False
        self._last = b""

    def push(self, sequence: int, payload: bytes) -> None:
        """One packet in its place. An empty payload (a key press, comfort noise) only keeps the order."""
        if self._expected is None:
            self._expected = sequence
        ahead = (sequence - self._expected + 0x8000) % 0x10000 - 0x8000
        if abs(ahead) > self.RESYNC:
            self._early.clear()
            self._expected = sequence
        elif ahead < 0:
            return
        self._early[sequence] = payload
        while self._early:
            if self._expected in self._early:
                self._last = self._early.pop(self._expected)
                self._audio += self._last
            elif len(self._early) >= self.REORDER:
                self.lost += 1
                self._last = self.codec.fade(self._last)
                self._audio += self._last
            else:
                break
            self._expected = (self._expected + 1) % 0x10000
        excess = len(self._audio) - self.MAX_DEPTH * 2 * FRAME_BYTES
        if excess > 0:  # the clock stood still (a sleeping laptop): keep what is recent
            del self._audio[: excess + self.MAX_DEPTH * FRAME_BYTES]

    def next_frame(self) -> bytes:
        ready = len(self._audio) // FRAME_BYTES
        if not self._playing and ready >= self.START_DEPTH:
            self._playing = True
        if not self._playing or not ready:
            self._playing = False
            return self.codec.silence
        frame = bytes(self._audio[:FRAME_BYTES])
        del self._audio[:FRAME_BYTES]
        if ready > self.MAX_DEPTH and self.codec.loudness(frame) < VOICE_LOUDNESS:
            return self.next_frame()  # behind the caller: skip silence until level again
        return frame
