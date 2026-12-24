"""SDP (RFC 8866): what the two sides of a call tell each other about the audio.

Only encrypted audio is offered and accepted: SRTP with keys exchanged inside the TLS signalling (RFC 4568).
"""

from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass

from .g711 import CODECS, Codec

SUITES = ("AES_CM_128_HMAC_SHA1_80", "AES_CM_128_HMAC_SHA1_32")
_KEY_BYTES = 30  # a 16-byte key and a 14-byte salt
DTMF_PAYLOAD_TYPE = 101


class SdpError(ValueError):
    """The other side's description cannot be used for a call."""


@dataclass(frozen=True)
class Crypto:
    tag: int
    suite: str
    key: bytes

    @classmethod
    def generate(cls, tag: int = 1, suite: str = SUITES[0]) -> Crypto:
        return cls(tag, suite, os.urandom(_KEY_BYTES))

    def line(self) -> str:
        return f"a=crypto:{self.tag} {self.suite} inline:{base64.b64encode(self.key).decode()}"

    def __repr__(self) -> str:  # never let a key reach a log
        return f"Crypto(tag={self.tag}, suite={self.suite})"


@dataclass(frozen=True)
class RemoteAudio:
    """What we need from the other side's description."""

    address: str
    port: int
    codec: Codec
    dtmf_payload_type: int | None
    crypto: Crypto
    on_hold: bool  # they stopped listening or sending: music on hold, a transfer


def parse(body: str) -> RemoteAudio:
    address = media_address = ""
    port = 0
    encrypted = in_audio = False
    payload_types: list[int] = []
    names: dict[int, str] = {}
    offers: list[Crypto] = []
    direction = "sendrecv"
    for line in body.replace("\r\n", "\n").split("\n"):
        kind, _, value = line.partition("=")
        if kind == "m":
            fields = value.split()
            in_audio = len(fields) > 3 and fields[0] == "audio" and not port
            if in_audio:
                port = int(fields[1].split("/")[0])
                encrypted = "SAVP" in fields[2]
                payload_types = [int(item) for item in fields[3:] if item.isdigit()]
        elif kind == "c" and value.startswith("IN IP4 "):
            host = value.split()[2].split("/")[0]
            if in_audio:
                media_address = host
            elif not port:
                address = host
        elif kind == "a":
            name, _, rest = value.partition(":")
            if name in ("sendrecv", "sendonly", "recvonly", "inactive") and (in_audio or not port):
                direction = name
            elif not in_audio:
                continue
            elif name == "rtpmap":
                payload_type, _, encoding = rest.partition(" ")
                if payload_type.isdigit():
                    names[int(payload_type)] = encoding.upper()
            elif name == "crypto":
                offer = _parse_crypto(rest)
                if offer:
                    offers.append(offer)
    host = media_address or address
    if not host or not port:
        raise SdpError("no audio in the description")
    if not encrypted or not offers:
        raise SdpError("the audio is not encrypted")
    codec = next((CODECS[item] for item in payload_types if item in CODECS), None)
    if codec is None:
        raise SdpError("no G.711 codec in common")
    dtmf = next((item for item in payload_types if names.get(item, "").startswith("TELEPHONE-EVENT/8000")), None)
    crypto = min(offers, key=lambda item: SUITES.index(item.suite))
    return RemoteAudio(host, port, codec, dtmf, crypto, direction in ("sendonly", "inactive") or host == "0.0.0.0")


def _parse_crypto(value: str) -> Crypto | None:
    fields = value.split()
    if len(fields) < 3 or not fields[0].isdigit() or fields[1] not in SUITES or not fields[2].startswith("inline:"):
        return None
    parts = fields[2][len("inline:") :].split("|")
    if any(
        ":" in part for part in parts[1:]
    ):  # a master key identifier changes the packet format; none of ours has one
        return None
    try:
        key = base64.b64decode(parts[0], validate=True)
    except ValueError:
        return None
    return Crypto(int(fields[0]), fields[1], key) if len(key) == _KEY_BYTES else None


class LocalAudio:
    """Our side of the description. It stays the same for the whole call; only the version number grows."""

    def __init__(self, address: str, port: int, codecs: list[Codec], crypto: Crypto, dtmf: int | None) -> None:
        self.address, self.port, self.codecs, self.crypto, self.dtmf = address, port, codecs, crypto, dtmf
        self._session = secrets.randbelow(2**31)
        self._version = 0

    def render(self, direction: str = "sendrecv") -> str:
        self._version += 1
        payload_types = [str(codec.payload_type) for codec in self.codecs]
        lines = [f"a=rtpmap:{codec.payload_type} {codec.name}/8000" for codec in self.codecs]
        if self.dtmf is not None:
            payload_types.append(str(self.dtmf))
            lines += [f"a=rtpmap:{self.dtmf} telephone-event/8000", f"a=fmtp:{self.dtmf} 0-16"]
        return "\r\n".join(
            [
                "v=0",
                f"o=- {self._session} {self._version} IN IP4 {self.address}",
                "s=-",
                f"c=IN IP4 {self.address}",
                "t=0 0",
                f"m=audio {self.port} RTP/SAVP {' '.join(payload_types)}",
                *lines,
                "a=ptime:20",
                f"a={direction}",
                self.crypto.line(),
                "",
            ]
        )
