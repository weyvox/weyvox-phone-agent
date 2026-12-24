"""The audio of one call: RTP (RFC 3550) inside SRTP (RFC 3711), with key presses as RFC 4733 events.

Two threads carry it, because an event loop cannot keep 20 ms: on Windows its timers wander between 15 and 32 ms, and the
other side hears that. One thread waits on the socket; the other is the clock, which on every tick sends one frame and
hands one received frame to the program.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable

from pylibsrtp import Error as SrtpError
from pylibsrtp import Policy, Session

from . import stun
from .buffers import VOICE_LOUDNESS, Intake, Playout
from .g711 import FRAME_BYTES, FRAME_MS, Codec
from .sdp import Crypto

log = logging.getLogger(__name__)

DIGITS = "0123456789*#ABCD"
_TICK = FRAME_MS / 1000
_DIGIT_TICKS = 8  # 160 ms: long enough for every phone menu
_DIGIT_PAUSE_TICKS = 6
_PROFILES = {
    "AES_CM_128_HMAC_SHA1_80": Policy.SRTP_PROFILE_AES128_CM_SHA1_80,
    "AES_CM_128_HMAC_SHA1_32": Policy.SRTP_PROFILE_AES128_CM_SHA1_32,
}


def _session(crypto: Crypto, direction: int) -> Session:
    return Session(Policy(key=crypto.key, ssrc_type=direction, srtp_profile=_PROFILES[crypto.suite]))


class AudioStream:
    """The socket, the clock and the buffers of one call.

    `on_frame` receives the caller's audio, one 20 ms frame at a time, and `on_digit` the keys they press; both are called
    in the event loop. `on_sent` is called with every frame that goes to the line, for people listening in. `paced` says how
    the agent's audio arrives: see `Playout`.
    """

    def __init__(
        self,
        on_frame: Callable[[bytes], None],
        on_digit: Callable[[str], None] | None = None,
        on_sent: Callable[[bytes], None] | None = None,
        paced: bool = True,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._on_frame, self._on_digit, self._on_sent = on_frame, on_digit, on_sent
        self._paced = paced
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("0.0.0.0", 0))
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._remote: tuple[str, int] | None = None
        self._receiver: Session | None = None
        self._sender: Session | None = None
        self._codec: Codec | None = None
        self._playout: Playout | None = None
        self._intake: Intake | None = None
        self._send_events_as: int | None = None
        self._receive_events_as: int | None = None
        self._digits: deque[str] = deque()
        self._last_event: tuple[int, int] | None = None
        self.agent_open = True  # False while a person holds the conversation: the agent's audio does not reach the line
        self._person = bytearray()
        # When things were last heard, on the monotonic clock. Zero: never.
        self.packet_at = 0.0
        self.caller_voice_at = 0.0
        self.agent_voice_at = 0.0
        self.first_agent_voice_at = 0.0

    @property
    def local_port(self) -> int:
        return self._socket.getsockname()[1]

    async def public_address(self, server: tuple[str, int]) -> tuple[str, int] | None:
        """This socket's address from the outside. Must be asked before `start`."""
        return await asyncio.to_thread(stun.discover, self._socket, server)

    def start(
        self,
        remote: tuple[str, int],
        codec: Codec,
        ours: Crypto,
        theirs: Crypto,
        send_events_as: int | None,
        receive_events_as: int | None,
    ) -> None:
        self._codec = codec
        self._playout, self._intake = Playout(codec, self._paced), Intake(codec)
        self._sender = _session(ours, Policy.SSRC_ANY_OUTBOUND)
        self._send_events_as, self._receive_events_as = send_events_as, receive_events_as
        self.redirect(remote, theirs)
        self._socket.settimeout(0.25)
        for target, name in ((self._receive, "receive"), (self._clock, "clock")):
            thread = threading.Thread(target=target, name=f"call-audio-{name}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def redirect(self, remote: tuple[str, int], theirs: Crypto) -> None:
        """The other side moved the audio in the middle of the call: a new address, a new key, or both."""
        self._receiver = _session(theirs, Policy.SSRC_ANY_INBOUND)
        self._remote = remote

    async def close(self) -> None:
        self._stop.set()
        for thread in self._threads:
            await asyncio.to_thread(thread.join, 2.0)
        self._socket.close()

    # What the program does with the line.

    def play(self, audio: bytes) -> None:
        """Audio of the agent, any amount of it."""
        with self._lock:
            if self._playout and self.agent_open:
                self._playout.push(audio)

    def play_person(self, audio: bytes) -> None:
        """Audio of the person who took the call over: live, so only a short reserve is kept."""
        with self._lock:
            if not self.agent_open:
                self._person += audio
                excess = len(self._person) - 25 * FRAME_BYTES
                if excess > 0:
                    del self._person[: excess + 15 * FRAME_BYTES]

    def silence_agent(self) -> None:
        with self._lock:
            if self._playout:
                self._playout.clear()

    def set_agent_open(self, is_open: bool) -> None:
        with self._lock:
            self.agent_open = is_open
            self._person.clear()
            if self._playout and not is_open:
                self._playout.clear()

    def press(self, digits: str) -> str:
        """Queue key presses for the line. Returns the ones that were accepted."""
        accepted = "".join(digit for digit in digits.upper() if digit in DIGITS)
        if self._send_events_as is None:
            return ""
        self._digits.extend(accepted)
        return accepted

    @property
    def pressing(self) -> bool:
        return bool(self._digits)

    @property
    def seconds_ahead(self) -> float:
        with self._lock:
            return self._playout.seconds_ahead if self._playout else 0.0

    def agent_speaking(self, within: float) -> bool:
        return bool(self.agent_voice_at) and time.monotonic() - self.agent_voice_at < within

    @property
    def quality(self) -> dict[str, int]:
        return {"lost": self._intake.lost if self._intake else 0, "dips": self._playout.dips if self._playout else 0}

    # The receiving thread.

    def _receive(self) -> None:
        while not self._stop.is_set():
            try:
                data, _ = self._socket.recvfrom(2048)
            except OSError:  # a timeout, or an ICMP error that Windows reports on the next read
                continue
            receiver = self._receiver
            if receiver is None or len(data) < 24 or data[0] >> 6 != 2:
                continue
            try:
                packet = receiver.unprotect(data)
            except SrtpError:  # not from the other side: nobody else has the key
                continue
            self._packet(packet)

    def _packet(self, packet: bytes) -> None:
        first, second, sequence, timestamp, _ = struct.unpack("!BBHII", packet[:12])
        start = 12 + 4 * (first & 0x0F)
        if first & 0x10 and len(packet) >= start + 4:
            start += 4 + 4 * struct.unpack("!H", packet[start + 2 : start + 4])[0]
        end = len(packet) - (packet[-1] if first & 0x20 else 0)
        payload = packet[start:end] if start < end else b""
        payload_type = second & 0x7F
        self.packet_at = time.monotonic()
        if payload_type == self._receive_events_as and len(payload) >= 4:
            self._event(payload, timestamp)
            payload = b""
        elif self._codec is None or payload_type != self._codec.payload_type:
            payload = b""
        with self._lock:
            if self._intake:
                self._intake.push(sequence, payload)

    def _event(self, payload: bytes, timestamp: int) -> None:
        key = (timestamp, payload[0])
        if key == self._last_event or payload[0] >= len(DIGITS):
            return  # every key press arrives as a dozen packets with the same timestamp
        self._last_event = key
        if self._on_digit:
            self._to_loop(self._on_digit, DIGITS[payload[0]])

    # The clock thread.

    def _clock(self) -> None:
        sequence = int.from_bytes(os.urandom(2)) >> 1
        timestamp = int.from_bytes(os.urandom(4))
        ssrc = int.from_bytes(os.urandom(4))
        marker = 0x80
        digit, digit_tick, digit_timestamp = "", 0, 0
        next_tick = time.perf_counter()
        while not self._stop.is_set():
            next_tick += _TICK
            delay = next_tick - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.2:
                next_tick = time.perf_counter()  # the computer slept: go on from now instead of sending a burst
            received, sent = self._exchange()
            packets: list[tuple[int, bytes, int]] = []
            if not digit and self._digits:
                digit, digit_tick, digit_timestamp = self._digits.popleft(), 0, timestamp
            if digit:
                digit_tick += 1
                if digit_tick <= _DIGIT_TICKS:
                    last = digit_tick == _DIGIT_TICKS
                    event = struct.pack("!BBH", DIGITS.index(digit), 0x8A if last else 0x0A, digit_tick * FRAME_BYTES)
                    kind = self._send_events_as | (0x80 if digit_tick == 1 else 0)
                    packets = [(kind, event, digit_timestamp)] * (3 if last else 1)
                elif digit_tick > _DIGIT_TICKS + _DIGIT_PAUSE_TICKS:
                    digit = ""
            if not packets:
                packets = [(self._codec.payload_type | marker, sent, timestamp)]
                marker = 0
            for kind, payload, stamp in packets:
                self._send(struct.pack("!BBHII", 0x80, kind, sequence, stamp, ssrc) + payload)
                sequence = (sequence + 1) % 0x10000
            timestamp = (timestamp + FRAME_BYTES) % 2**32
            self._to_loop(self._on_frame, received)
            if self._on_sent:
                self._to_loop(self._on_sent, sent)

    def _exchange(self) -> tuple[bytes, bytes]:
        """One tick of both buffers: the caller's frame and ours."""
        now = time.monotonic()
        with self._lock:
            received = self._intake.next_frame()
            if self.agent_open:
                sent = self._playout.next_frame()
            elif len(self._person) >= FRAME_BYTES:
                sent = bytes(self._person[:FRAME_BYTES])
                del self._person[:FRAME_BYTES]
            else:
                sent = self._codec.silence
            by_agent = self.agent_open
        if self._codec.loudness(received) >= VOICE_LOUDNESS:
            self.caller_voice_at = now
        if by_agent and self._codec.loudness(sent) >= VOICE_LOUDNESS:
            self.agent_voice_at = now
            self.first_agent_voice_at = self.first_agent_voice_at or now
        return received, sent

    def _send(self, packet: bytes) -> None:
        try:
            self._socket.sendto(self._sender.protect(packet), self._remote)
        except OSError as error:  # the network is away for a moment; the next frame tries again
            log.debug("audio packet not sent: %s", error)

    def _to_loop(self, callback: Callable, argument: object) -> None:
        try:
            self._loop.call_soon_threadsafe(callback, argument)
        except RuntimeError:  # the program is closing
            self._stop.set()
