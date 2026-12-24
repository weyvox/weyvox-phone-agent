"""SIP messages (RFC 3261): reading them from the connection, writing them, and answering a digest challenge."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from dataclasses import dataclass, field

_COMPACT = {
    "a": "accept-contact",
    "b": "referred-by",
    "c": "content-type",
    "e": "content-encoding",
    "f": "from",
    "i": "call-id",
    "k": "supported",
    "l": "content-length",
    "m": "contact",
    "o": "event",
    "s": "subject",
    "t": "to",
    "u": "allow-events",
    "v": "via",
    "x": "session-expires",
}
_LIST_HEADERS = {"via", "route", "record-route", "contact"}
_MAX_HEADERS = 64 * 1024
_MAX_BODY = 256 * 1024


class SipError(Exception):
    """A malformed message, or a connection that is no longer usable."""


@dataclass
class Message:
    start: str
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: str = ""

    @property
    def is_response(self) -> bool:
        return self.start.startswith("SIP/2.0 ")

    @property
    def status(self) -> int:
        return int(self.start.split(" ", 2)[1])

    @property
    def reason(self) -> str:
        parts = self.start.split(" ", 2)
        return parts[2] if len(parts) > 2 else ""

    @property
    def method(self) -> str:
        return self.start.split(" ", 1)[0]

    @property
    def uri(self) -> str:
        return self.start.split(" ")[1]

    def get(self, name: str) -> str:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), "")

    def all(self, name: str) -> list[str]:
        """Every value of a header, with comma-separated lists taken apart where the header is a list."""
        name = name.lower()
        values = [value for key, value in self.headers if key.lower() == name]
        return [item for value in values for item in split_list(value)] if name in _LIST_HEADERS else values

    @property
    def cseq(self) -> tuple[int, str]:
        number, _, method = self.get("CSeq").partition(" ")
        return (int(number) if number.isdigit() else 0), method.strip()

    def render(self) -> bytes:
        body = self.body.encode()
        lines = [
            self.start,
            *(f"{name}: {value}" for name, value in self.headers),
            f"Content-Length: {len(body)}",
            "",
            "",
        ]
        return "\r\n".join(lines).encode() + body


def split_list(value: str) -> list[str]:
    """Split on commas that are outside quotes and angle brackets."""
    items, current, quoted, depth = [], "", False, 0
    for char in value:
        if char == '"':
            quoted = not quoted
        elif char in "<>" and not quoted:
            depth += 1 if char == "<" else -1
        if char == "," and not quoted and depth <= 0:
            items.append(current.strip())
            current = ""
        else:
            current += char
    return [item for item in [*items, current.strip()] if item]


def parse(head: str, body: str = "") -> Message:
    lines = re.sub(r"\r\n[ \t]+", " ", head).split("\r\n")
    headers = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if colon:
            name = name.strip()
            headers.append((_COMPACT.get(name.lower(), name), value.strip()))
    message = Message(lines[0].strip(), headers, body)
    if not re.fullmatch(r"SIP/2\.0 \d{3}( .*)?|[A-Z]+ \S+ SIP/2\.0", message.start):
        raise SipError("not a SIP message")
    return message


async def read(reader: asyncio.StreamReader) -> Message | None:
    """The next message on the connection; None when the other side closed it."""
    try:
        while True:
            head = await reader.readuntil(b"\r\n")
            if head != b"\r\n":  # empty lines between messages are keep-alives
                break
        while not head.endswith(b"\r\n\r\n"):
            head += await reader.readuntil(b"\r\n")
            if len(head) > _MAX_HEADERS:
                raise SipError("headers are too long")
        message = parse(head[:-4].decode("utf-8", "replace"))
        length = message.get("Content-Length") or "0"
        if not length.isdigit() or int(length) > _MAX_BODY:
            raise SipError("bad content length")
        message.body = (await reader.readexactly(int(length))).decode("utf-8", "replace")
        return message
    except (asyncio.IncompleteReadError, ConnectionError, TimeoutError):
        return None
    except asyncio.LimitOverrunError as error:
        raise SipError("a header line is too long") from error


# Addresses.

_URI = re.compile(r"sips?:(?:([^@;>\s]*)@)?([^;>\s?]+)", re.IGNORECASE)


def address_uri(value: str) -> str:
    """The URI of an address header: what is inside <…>, or the part before the parameters."""
    match = re.search(r"<([^>]*)>", value)
    return match[1] if match else value.split(";")[0].strip()


def address_user(value: str) -> str:
    match = _URI.search(address_uri(value))
    return (match[1] or "") if match else ""


def address_name(value: str) -> str:
    match = re.match(r'\s*"((?:[^"\\]|\\.)*)"\s*<|\s*([^"<]*?)\s*<', value)
    return re.sub(r"\\(.)", r"\1", (match[1] or match[2] or "")).strip() if match else ""


def parameter(value: str, name: str) -> str:
    """A parameter of an address or Via header, not of the URI inside it."""
    tail = value.rsplit(">", 1)[-1] if ">" in value else value
    match = re.search(rf';\s*{re.escape(name)}\s*=\s*"?([^;,"\s]*)', tail, re.IGNORECASE)
    return match[1] if match else ""


def new_tag() -> str:
    return secrets.token_hex(8)


def new_branch() -> str:
    return "z9hG4bK" + secrets.token_hex(12)


# Digest authentication (RFC 7616, RFC 8760).

_HASHES = {"MD5": hashlib.md5, "SHA-256": hashlib.sha256}


def _challenge(value: str) -> dict[str, str]:
    scheme, _, rest = value.strip().partition(" ")
    if scheme.lower() != "digest":
        return {}
    pairs = re.findall(r'(\w+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))', rest)
    return {name.lower(): quoted or plain for name, quoted, plain in pairs}


def answer_challenge(response: Message, method: str, uri: str, username: str, password: str) -> tuple[str, str] | None:
    """The header that answers a 401 or 407: its name and value. None if we support none of the offered algorithms."""
    proxy = response.status == 407
    challenges = [_challenge(value) for value in response.all("Proxy-Authenticate" if proxy else "WWW-Authenticate")]
    usable = [item for item in challenges if item.get("nonce") and item.get("algorithm", "MD5").upper() in _HASHES]
    if not usable:
        return None
    challenge = max(usable, key=lambda item: item.get("algorithm", "MD5").upper() == "SHA-256")
    algorithm = challenge.get("algorithm", "MD5").upper()

    def digest(text: str) -> str:
        return _HASHES[algorithm](text.encode()).hexdigest()

    realm, nonce = challenge.get("realm", ""), challenge["nonce"]
    first, second = digest(f"{username}:{realm}:{password}"), digest(f"{method}:{uri}")
    fields = [
        f'username="{username}"',
        f'realm="{realm}"',
        f'nonce="{nonce}"',
        f'uri="{uri}"',
        f"algorithm={algorithm}",
    ]
    if "auth" in [item.strip() for item in challenge.get("qop", "").split(",")]:
        client_nonce = secrets.token_hex(8)
        result = digest(f"{first}:{nonce}:00000001:{client_nonce}:auth:{second}")
        fields += ["qop=auth", "nc=00000001", f'cnonce="{client_nonce}"']
    else:
        result = digest(f"{first}:{nonce}:{second}")
    fields.append(f'response="{result}"')
    if challenge.get("opaque"):
        fields.append(f'opaque="{challenge["opaque"]}"')
    return ("Proxy-Authorization" if proxy else "Authorization"), "Digest " + ", ".join(fields)
