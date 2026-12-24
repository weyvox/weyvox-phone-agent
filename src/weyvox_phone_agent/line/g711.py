"""G.711, the codec of the phone network, done with lookup tables.

A voice that speaks G.711 itself needs no conversion. Everything else that has to do with samples is here: measuring
loudness, fading a frame, and the conversions for services that want plain 16-bit samples.
"""

from __future__ import annotations

import functools
import math
import sys
from array import array
from dataclasses import dataclass

FRAME_MS = 20
FRAME_BYTES = 160  # 20 ms at 8,000 one-byte samples per second
BYTES_PER_SECOND = 8000


def _ulaw_to_linear(byte: int) -> int:
    byte = ~byte & 0xFF
    magnitude = (((byte & 0x0F) << 3) + 0x84) << ((byte & 0x70) >> 4)
    return 0x84 - magnitude if byte & 0x80 else magnitude - 0x84


def _alaw_to_linear(byte: int) -> int:
    byte ^= 0x55
    segment = (byte & 0x70) >> 4
    value = ((byte & 0x0F) << 4) + 8
    if segment:
        value = (value + 0x100) << (segment - 1)
    return value if byte & 0x80 else -value


@dataclass(frozen=True)
class Codec:
    """One of the two G.711 variants."""

    name: str  # the name in SDP
    payload_type: int  # the static RTP payload type
    live_format: str  # the name the voice model uses
    silence: bytes  # one 20 ms frame of silence
    linear: tuple[int, ...]  # byte -> 16-bit sample
    squares: tuple[int, ...]  # byte -> sample squared
    faded: bytes  # byte -> the same sample at half the amplitude

    def loudness(self, frame: bytes) -> float:
        """Root mean square of the samples, on the 16-bit scale."""
        if not frame:
            return 0.0
        return math.sqrt(sum(map(self.squares.__getitem__, frame)) / len(frame))

    def fade(self, frame: bytes) -> bytes:
        return frame.translate(self.faded)

    def pcm(self, frame: bytes) -> bytes:
        """The frame as 16-bit samples at its own 8 kHz."""
        return _little_endian(array("h", map(self.linear.__getitem__, frame)))

    def pcm24(self, frame: bytes) -> bytes:
        """The frame as 16-bit samples at 24 kHz, for a service that takes nothing less."""
        samples = [self.linear[byte] for byte in frame]
        wide = array("h")
        for this, following in zip(samples, [*samples[1:], samples[-1]] if samples else [], strict=True):
            step = (following - this) // 3
            wide.extend((this, this + step, this + 2 * step))
        return _little_endian(wide)


def _little_endian(samples: array) -> bytes:
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def _codec(name: str, payload_type: int, live_format: str, silence_byte: int, decode) -> Codec:
    linear = [decode(byte) for byte in range(256)]
    halves = bytes(min(range(256), key=lambda other, want=value / 2: abs(linear[other] - want)) for value in linear)
    return Codec(
        name=name,
        payload_type=payload_type,
        live_format=live_format,
        silence=bytes([silence_byte]) * FRAME_BYTES,
        linear=tuple(linear),
        squares=tuple(value * value for value in linear),
        faded=halves,
    )


PCMU = _codec("PCMU", 0, "audio/pcmu", 0xFF, _ulaw_to_linear)
PCMA = _codec("PCMA", 8, "audio/pcma", 0xD5, _alaw_to_linear)
CODECS = {codec.payload_type: codec for codec in (PCMU, PCMA)}


@functools.cache
def _nearest(codec_name: str) -> bytes:
    """16-bit sample -> the byte that comes closest to it. Negative samples are at the end, where Python looks for them."""
    codec = next(item for item in CODECS.values() if item.name == codec_name)
    levels = sorted((value, byte) for byte, value in enumerate(codec.linear))
    table, at = bytearray(65536), 0
    for sample in range(-32768, 32768):
        while at + 1 < len(levels) and abs(levels[at + 1][0] - sample) <= abs(levels[at][0] - sample):
            at += 1
        table[sample] = levels[at][1]
    return bytes(table)


def _low_pass(length: int, cutoff: float) -> tuple[float, ...]:
    """A windowed sinc filter. `cutoff` is a share of the sample rate."""
    middle = (length - 1) / 2
    taps = []
    for index in range(length):
        distance = index - middle
        sinc = 2 * cutoff if not distance else math.sin(2 * math.pi * cutoff * distance) / (math.pi * distance)
        taps.append(sinc * (0.54 - 0.46 * math.cos(2 * math.pi * index / (length - 1))))
    total = sum(taps)
    return tuple(tap / total for tap in taps)


class Narrowing:
    """A stream of 16-bit samples at 24 kHz on its way to the phone line: every third sample, in G.711.

    Tones above 4 kHz would fold back into the voice as a metallic hiss, so they are filtered out first.
    """

    _TAPS = _low_pass(96, 3550 / 24000)

    def __init__(self, codec: Codec) -> None:
        self._table = _nearest(codec.name)
        self.clear()

    def clear(self) -> None:
        self._odd = b""
        self._line = [0] * (len(self._TAPS) - 3)  # what the filter still needs of the samples before

    def feed(self, pcm: bytes) -> bytes:
        pcm = self._odd + pcm
        whole = len(pcm) - len(pcm) % 2
        self._odd = pcm[whole:]
        samples = array("h", pcm[:whole])
        if sys.byteorder == "big":
            samples.byteswap()
        line, taps, table, length = self._line + samples.tolist(), self._TAPS, self._table, len(self._TAPS)
        narrow = bytearray()
        at = 0
        while at + length <= len(line):
            sample = round(math.sumprod(taps, line[at : at + length]))
            narrow.append(table[max(-32768, min(32767, sample))])
            at += 3
        self._line = line[at:]
        return bytes(narrow)
