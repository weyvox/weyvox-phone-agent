"""A stand-in for Telnyx: a SIP server over TLS, a STUN server and the phone of the other person.

It is written from the standards and not from the program's own code, so that both cannot be wrong in the same way.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import ipaddress
import os
import re
import secrets
import socket
import ssl
import struct
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pylibsrtp import Policy, Session

USERNAME, PASSWORD = "agentline42", "a-test-password"
REALM = "sip.test"


def certificate(folder: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """A throwaway certificate for localhost: contexts for the server and for a client that trusts only it."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .sign(key, hashes.SHA256())
    )
    (folder / "cert.pem").write_bytes(signed.public_bytes(serialization.Encoding.PEM))
    (folder / "test.key").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(folder / "cert.pem", folder / "test.key")
    return server, ssl.create_default_context(cafile=str(folder / "cert.pem"))


class Request:
    def __init__(self, raw: bytes, body: bytes) -> None:
        lines = raw.decode().split("\r\n")
        self.start = lines[0]
        self.headers = [tuple(part.strip() for part in line.split(":", 1)) for line in lines[1:] if ":" in line]
        self.body = body.decode()

    def get(self, name: str) -> str:
        return next((value for key, value in self.headers if key.lower() == name.lower()), "")

    @property
    def method(self) -> str:
        return self.start.split()[0]


class Phone(asyncio.DatagramProtocol):
    """The other person's phone: sends and receives SRTP."""

    def __init__(self, tag: str = "1") -> None:
        self.key = os.urandom(30)
        self.tag = tag
        self.heard: list[bytes] = []
        self.arrivals: list[float] = []
        self.keys_heard: list[int] = []
        self.sources: set[tuple[str, int]] = set()
        self._ssrc, self._sequence, self._stamp = secrets.randbits(32), 65500, 1000  # close to the wrap on purpose
        self._out = Session(Policy(key=self.key, ssrc_type=Policy.SSRC_ANY_OUTBOUND))
        self._in: Session | None = None
        self._last_event: int | None = None

    @classmethod
    async def create(cls) -> Phone:
        phone = cls()
        phone.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: phone, local_addr=("127.0.0.1", 0)
        )
        phone.port = phone.transport.get_extra_info("sockname")[1]
        return phone

    def description(self, payload_types: str = "0 8 101", direction: str = "sendrecv", crypto: bool = True) -> str:
        lines = [
            "v=0",
            "o=FreeSWITCH 1 1 IN IP4 127.0.0.1",
            "s=FreeSWITCH",
            "c=IN IP4 127.0.0.1",
            "t=0 0",
            f"m=audio {self.port} RTP/{'SAVP' if crypto else 'AVP'} {payload_types}",
            "a=rtpmap:0 PCMU/8000",
            "a=rtpmap:8 PCMA/8000",
            "a=rtpmap:101 telephone-event/8000",
            "a=fmtp:101 0-15",
            f"a={direction}",
            "a=ptime:20",
        ]
        if crypto:
            lines.append(f"a=crypto:{self.tag} AES_CM_128_HMAC_SHA1_80 inline:{base64.b64encode(self.key).decode()}")
        return "\r\n".join([*lines, ""])

    def connect(self, description: str) -> None:
        self.target = ("127.0.0.1", int(re.search(r"m=audio (\d+) RTP/SAVP", description)[1]))
        inline = re.search(r"a=crypto:(\d+) AES_CM_128_HMAC_SHA1_80 inline:(\S+)", description)
        self.answered_tag = inline[1]
        self._in = Session(Policy(key=base64.b64decode(inline[2]), ssrc_type=Policy.SSRC_ANY_INBOUND))

    def datagram_received(self, data: bytes, addr) -> None:
        if self._in is None:
            return
        packet = self._in.unprotect(data)
        self.sources.add(addr)
        kind, sequence, stamp = struct.unpack("!xBHI", packet[:8])
        if kind & 0x7F == 101:
            if stamp != self._last_event:
                self._last_event = stamp
                self.keys_heard.append(packet[12])
            return
        self.arrivals.append(asyncio.get_running_loop().time())
        self.heard.append(packet[12:])

    def packet(self, payload: bytes, kind: int = 0, stamp: int | None = None) -> bytes:
        header = struct.pack("!BBHII", 0x80, kind, self._sequence, self._stamp if stamp is None else stamp, self._ssrc)
        self._sequence = (self._sequence + 1) % 65536
        return self._out.protect(header + payload)

    async def say(self, frames: list[bytes], kind: int = 0, lost: tuple = (), swapped: tuple = ()) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        late = None
        for index, frame in enumerate(frames):
            packet = self.packet(frame, kind)
            self._stamp += 160
            if index in swapped:
                late = packet
            elif index not in lost:
                self.transport.sendto(packet, self.target)
                if late:
                    self.transport.sendto(late, self.target)
                    late = None
            await asyncio.sleep(max(0, start + (index + 1) * 0.02 - loop.time()))

    def press(self, digit: int) -> None:
        for step in range(1, 9):
            packet = self.packet(struct.pack("!BBH", digit, 0x8A if step >= 6 else 0x0A, step * 160), 101)
            self.transport.sendto(packet, self.target)
        self._stamp += 1600


class Stun(asyncio.DatagramProtocol):
    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        port = struct.pack("!H", addr[1] ^ 0x2112)
        address = bytes(a ^ b for a, b in zip(socket.inet_aton(addr[0]), b"\x21\x12\xa4\x42", strict=True))
        value = b"\x00\x01" + port + address
        self.transport.sendto(b"\x01\x01" + struct.pack("!H", 12) + data[4:20] + b"\x00\x20\x00\x08" + value, addr)


class FakeTelnyx:
    """The SIP side. A test drives it: `ring_agent` places a call to the program, `calls` receives the ones it makes."""

    def __init__(self) -> None:
        self.registered: asyncio.Queue[str] = asyncio.Queue()
        self.calls: asyncio.Queue[Request] = asyncio.Queue()
        self.log: list[str] = []
        self.requests: list[Request] = []
        self.refuse_sign_in = False
        self.answer_with: tuple[int, str] | None = None
        self._replies: asyncio.Queue[Request] = asyncio.Queue()
        self._writer: asyncio.StreamWriter | None = None
        self._ended: asyncio.Queue[Request] = asyncio.Queue()
        self._cancelled: asyncio.Queue[Request] = asyncio.Queue()

    async def start(self, context: ssl.SSLContext) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=context)
        self.port = self._server.sockets[0].getsockname()[1]
        self._stun, _ = await asyncio.get_running_loop().create_datagram_endpoint(Stun, local_addr=("127.0.0.1", 0))
        self.stun_port = self._stun.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        self._server.close()
        self._stun.close()
        self.disconnect()

    def disconnect(self) -> None:
        if self._writer:
            self._writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).lstrip(b"\r\n")
                length = re.search(rb"content-length:\s*(\d+)", head, re.IGNORECASE)
                message = Request(head[:-4], await reader.readexactly(int(length[1])))
                self.log.append(message.start)
                if message.start.startswith("SIP/2.0"):
                    self._replies.put_nowait(message)
                else:
                    self.requests.append(message)
                    self._answer(message)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    def respond(
        self,
        request: Request,
        status: int,
        reason: str,
        extra: list[str] | None = None,
        body: str = "",
        tag: str = "far",
    ) -> None:
        peer = self._writer.get_extra_info("peername")
        lines = [f"SIP/2.0 {status} {reason}"]
        for key, value in request.headers:
            if key.lower() == "via":
                lines.append(f"Via: {value.replace(';rport', f';rport={peer[1]}')};received=203.0.113.7")
            elif key.lower() == "to" and "tag=" not in value and status > 100:
                lines.append(f"To: {value};tag={tag}")
            elif key.lower() in ("from", "to", "call-id", "cseq"):
                lines.append(f"{key}: {value}")
        lines += extra or []
        if body:
            lines.append("Content-Type: application/sdp")
        self._writer.write(("\r\n".join([*lines, f"Content-Length: {len(body)}", "", ""]) + body).encode())

    def _authorized(self, request: Request, proxy: bool) -> bool:
        header = request.get("Proxy-Authorization" if proxy else "Authorization")
        fields = dict(re.findall(r'(\w+)="?([^",]+)"?', header))
        if not fields:
            return False

        def md5(text: str) -> str:
            return hashlib.md5(text.encode()).hexdigest()

        first = md5(f"{USERNAME}:{REALM}:{PASSWORD}")
        second = md5(f"{request.method}:{request.start.split()[1]}")
        want = md5(f"{first}:{fields['nonce']}:{fields['nc']}:{fields['cnonce']}:auth:{second}")
        return fields["response"] == want and not self.refuse_sign_in

    def _challenge(self, request: Request, proxy: bool) -> None:
        name = "Proxy-Authenticate" if proxy else "WWW-Authenticate"
        self.respond(
            request,
            407 if proxy else 401,
            "Unauthorized",
            [f'{name}: Digest realm="{REALM}", nonce="{secrets.token_hex(8)}", algorithm=MD5, qop="auth"'],
        )

    def _answer(self, request: Request) -> None:
        method = request.method
        if method == "OPTIONS":
            self.respond(request, 200, "Keepalive")
        elif method == "REGISTER":
            if self._authorized(request, False):
                self.contact = re.search(r"<([^>]+)>", request.get("Contact"))[1]
                self.respond(
                    request, 200, "OK", [f"Contact: {request.get('Contact')};expires={request.get('Expires')}"]
                )
                self.registered.put_nowait(request.get("Expires"))
            elif self.refuse_sign_in and request.get("Authorization"):
                self.respond(request, 403, "Forbidden R16")
            else:
                self._challenge(request, False)
        elif method == "INVITE" and "tag=" not in request.get("To"):
            if self._authorized(request, True):
                self.respond(request, 100, "Trying")
                self.calls.put_nowait(request)
            else:
                self._challenge(request, True)
        elif method == "CANCEL":
            self.respond(request, 200, "OK")
            self._cancelled.put_nowait(request)
        elif method == "BYE":
            self.respond(request, 200, "OK")
            self._ended.put_nowait(request)

    async def ended(self, within: float = 5) -> Request:
        return await asyncio.wait_for(self._ended.get(), within)

    async def cancelled(self) -> Request:
        return await asyncio.wait_for(self._cancelled.get(), 5)

    async def reply(self, status: int) -> Request:
        while True:
            message = await asyncio.wait_for(self._replies.get(), 8)
            if message.start.split()[1] == str(status):
                return message

    # Calls to the program.

    def request(self, method: str, call: dict, body: str = "", sequence: int | None = None, branch: str = "") -> None:
        call["cseq"] = sequence or call["cseq"] + 1
        lines = [
            f"{method} {self.contact} SIP/2.0",
            f"Via: SIP/2.0/TLS 192.0.2.10:5061;branch={branch or 'z9hG4bK' + secrets.token_hex(6)}",
            "Record-Route: <sip:192.0.2.10:5061;transport=tls;lr>",
            "Max-Forwards: 30",
            f'From: "{call["name"]}" <sip:{call["from"]}@sip.test>;tag=caller',
            f"To: <sip:{call['to']}@sip.test>{call['tag']}",
            f"Call-ID: {call['id']}",
            f"CSeq: {call['cseq']} {method}",
            "Contact: <sip:gateway@192.0.2.10:5061;transport=tls>",
        ]
        if body:
            lines.append("Content-Type: application/sdp")
        self._writer.write(("\r\n".join([*lines, f"Content-Length: {len(body)}", "", ""]) + body).encode())

    def ring_agent(
        self,
        phone: Phone,
        number: str = "+15550100123",
        to: str = "+15550100999",
        name: str = 'Ann \\"A\\" Lee',
        **description,
    ) -> dict:
        call = {
            "id": secrets.token_hex(6),
            "from": number,
            "to": to,
            "name": name,
            "tag": "",
            "cseq": 100,
            "branch": "z9hG4bK" + secrets.token_hex(6),
        }
        self.request("INVITE", call, phone.description(**description), 101, call["branch"])
        return call

    async def picked_up(self, call: dict, phone: Phone) -> Request:
        answer = await self.reply(200)
        call["tag"] = ";tag=" + re.search(r"tag=([^;\s]+)", answer.get("To"))[1]
        phone.connect(answer.body)
        self.request("ACK", call, sequence=101)
        return answer
