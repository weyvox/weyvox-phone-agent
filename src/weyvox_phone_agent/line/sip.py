"""The phone line itself: a small SIP client (RFC 3261) that signs in to Telnyx the way an ordinary IP phone does.

One TLS connection goes out from this computer and carries everything: signing in, incoming and outgoing calls. Nothing
listens for connections, so there is no port to open and no public address to have.

`Line` keeps the connection and the registration alive. `Leg` is one call on it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .. import __version__
from ..texts import t
from . import message as sip
from .g711 import PCMA, PCMU
from .message import Message
from .rtp import AudioStream
from .sdp import DTMF_PAYLOAD_TYPE, Crypto, LocalAudio, RemoteAudio, SdpError, parse

log = logging.getLogger(__name__)

_USER_AGENT = f"weyvox-phone-agent/{__version__}"
_ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS, INFO, UPDATE"
_TRANSACTION_TIMEOUT = 32.0
_PING_EVERY = 25.0
_PING_TIMEOUT = 10.0
_REGISTER_FOR = 600
_BACKOFF = (1, 2, 4, 8, 15, 30, 60)
_REASONS = {
    100: "Trying",
    180: "Ringing",
    200: "OK",
    404: "Not Found",
    405: "Method Not Allowed",
    480: "Temporarily Unavailable",
    481: "Call/Transaction Does Not Exist",
    486: "Busy Here",
    487: "Request Terminated",
    488: "Not Acceptable Here",
    500: "Server Internal Error",
    603: "Decline",
}


@dataclass(frozen=True)
class Account:
    username: str
    password: str = field(repr=False)
    domain: str = "sip.telnyx.com"
    port: int = 5061
    stun: tuple[str, int] = ("stun.telnyx.com", 3478)
    tls: ssl.SSLContext | None = field(default=None, repr=False)  # None: the system's trusted authorities


@dataclass(frozen=True)
class Ending:
    """Why a call ended: a code for the program and, when the network gave one, its own words."""

    code: str  # hung_up | they_hung_up | busy | no_answer | declined | cancelled | refused | failed
    detail: str = ""


class LineOffline(Exception):
    """There is no signed-in line to make a call on."""


class Leg:
    """One call. It is created by `Line`; the program answers, rejects or ends it."""

    def __init__(self, line: Line, *, incoming: bool, call_id: str, local: str, remote: str, target: str) -> None:
        self._line = line
        self.incoming = incoming
        self.call_id = call_id
        self._local, self._remote = local, remote  # the From/To values of this dialog, tags included
        self._target = target
        self._routes: list[str] = []
        self._sequence = 1
        self._invite: Message | None = None
        self._invite_open = True  # the INVITE has no final response yet
        self._local_audio: LocalAudio | None = None
        self._offer: RemoteAudio | None = None
        self._provisional = asyncio.Event()  # something answered our INVITE, so a CANCEL may follow
        self._confirmed = asyncio.Event()
        self._cancelled = False
        self.stream: AudioStream | None = None
        self.number = sip.address_user(remote)
        self.name = sip.address_name(remote)
        self.our_number = sip.address_user(local)
        self.ringing = asyncio.Event()
        self.answered = asyncio.Event()
        self.ended = asyncio.Event()
        self.ending: Ending | None = None

    @property
    def codec(self):
        """The codec this call will use; known before it is answered."""
        if self._offer:
            return self._offer.codec
        return self._local_audio.codecs[0] if self._local_audio else None

    # Answering an incoming call.

    async def ring(self) -> None:
        await self._line.reply(self._invite, 180, tag=sip.parameter(self._local, "tag"), contact=True)

    async def answer(self, stream: AudioStream) -> bool:
        """Pick up. False if the caller gave up in the meantime."""
        address = await self._line.audio_address(stream)
        if self.ended.is_set():
            return False
        self._attach(stream, address, [self._offer.codec], self._offer.dtmf_payload_type, self._offer.crypto)
        self._invite_open = False
        self._start_audio(self._offer)
        self.answered.set()
        self._line.spawn(self._confirm(self._local_audio.render()))
        return True

    async def _confirm(self, body: str) -> None:
        """Repeat the 200 until the ACK arrives (RFC 3261, 13.3.1.4)."""
        wait, waited = 0.5, 0.0
        while not self.ended.is_set() and waited < _TRANSACTION_TIMEOUT:
            await self._line.reply(self._invite, 200, tag=sip.parameter(self._local, "tag"), contact=True, body=body)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._confirmed.wait(), wait)
                return
            waited += wait
            wait = min(wait * 2, 4.0)
        await self.hang_up(Ending("failed", t("The connection of the call was never completed.")))

    async def reject(self, status: int = 486) -> None:
        if self._invite_open and not self.ended.is_set():
            self._invite_open = False
            await self._line.reply(self._invite, status, tag=sip.parameter(self._local, "tag"))
            self.finish(Ending("declined"))

    # Ending any call.

    async def hang_up(self, ending: Ending | None = None) -> None:
        if self.ended.is_set():
            return
        ending = ending or Ending("hung_up")
        if self.answered.is_set():
            self.finish(ending)
            with contextlib.suppress(LineOffline, TimeoutError):
                await self._line.request(self, "BYE")
        elif self.incoming:
            await self.reject(480)
        else:
            self._cancelled = True
            self.finish(Ending("cancelled") if ending.code == "hung_up" else ending)
            await self._line.cancel(self)

    def finish(self, ending: Ending) -> None:
        if not self.ended.is_set():
            self.ending = self.ending or ending
            self.ended.set()
            self._line.forget(self)

    # Shared.

    def _attach(
        self, stream: AudioStream, address: tuple[str, int], codecs: list, dtmf: int | None, theirs: Crypto | None
    ) -> None:
        crypto = Crypto.generate(theirs.tag, theirs.suite) if theirs else Crypto.generate()
        self.stream = stream
        self._local_audio = LocalAudio(*address, codecs, crypto, dtmf)

    def _start_audio(self, remote: RemoteAudio) -> None:
        self.stream.start(
            (remote.address, remote.port),
            remote.codec,
            self._local_audio.crypto,
            remote.crypto,
            remote.dtmf_payload_type,
            self._local_audio.dtmf,
        )

    def _move_audio(self, body: str) -> str:
        """The other side described its audio again. Returns the direction for our answer."""
        remote = parse(body)
        if remote.address != "0.0.0.0" and self.stream:
            self.stream.redirect((remote.address, remote.port), remote.crypto)
        return "recvonly" if remote.on_hold else "sendrecv"


class Line:
    """The connection to Telnyx and the calls on it.

    `on_call` is awaited for every new incoming call. `on_state` gets `online` with True or False, and a sentence about what
    is wrong when it is False.
    """

    def __init__(
        self, account: Account, on_call: Callable[[Leg], Awaitable[None]], on_state: Callable[[bool, str], None]
    ) -> None:
        self._account = account
        self._on_call, self._on_state = on_call, on_state
        self._writer: asyncio.StreamWriter | None = None
        self._send_lock = asyncio.Lock()
        self._local_address = self._public_address = ("0.0.0.0", 0)
        self._waiting: dict[tuple[str, str], asyncio.Queue[Message]] = {}
        self._legs: dict[str, Leg] = {}
        self._tasks: set[asyncio.Task] = set()
        self._runner: asyncio.Task | None = None
        self._reading: asyncio.Task | None = None
        self._registration = (sip.new_tag() + "@phone", sip.new_tag())
        self._register_sequence = 0
        self._registered_for = _REGISTER_FOR
        self.online = False
        self.problem = ""

    # Life of the line.

    def start(self) -> None:
        self._runner = asyncio.create_task(self._run(), name="line")

    async def stop(self) -> None:
        for leg in list(self._legs.values()):
            await leg.hang_up()
        if self._runner:
            if self.online:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._register(0), 2.0)
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        for task in list(self._tasks):
            task.cancel()
        self._drop_connection()

    def spawn(self, work: Awaitable) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.error("line task failed: %s: %s", type(error).__name__, error)

    def _set_state(self, online: bool, problem: str = "") -> None:
        if (online, problem) != (self.online, self.problem):
            self.online, self.problem = online, problem
            log.info("line is %s%s", "online" if online else "offline", f": {problem}" if problem else "")
            self._on_state(online, problem)

    async def _run(self) -> None:
        failures = 0
        while True:
            try:
                await self._connect()
                await self._register(_REGISTER_FOR)
                self._set_state(True)
                failures = 0
                await self._stay()
                problem = t("The connection to Telnyx was lost. Reconnecting.")
            except LineOffline as error:
                problem = str(error)
            except ssl.SSLError:
                problem = t("Telnyx could not be reached securely: the certificate was not accepted.")
            except (OSError, TimeoutError, sip.SipError):
                problem = t("{service} cannot be reached. Check the internet connection.", service="Telnyx")
            finally:
                self._drop_connection()
            self._set_state(False, problem)
            for leg in list(self._legs.values()):
                if not leg.answered.is_set():  # a call in progress goes on: its audio does not need this connection
                    leg.finish(Ending("failed", problem))
            await asyncio.sleep(_BACKOFF[min(failures, len(_BACKOFF) - 1)])
            failures += 1

    async def _connect(self) -> None:
        account = self._account
        context = account.tls or ssl.create_default_context()
        reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(account.domain, account.port, ssl=context, server_hostname=account.domain), 10.0
        )
        self._local_address = self._public_address = self._writer.get_extra_info("sockname")[:2]
        self._reading = asyncio.create_task(self._read(reader), name="line-read")
        response = await self._ping()
        via = response.all("Via")[0] if response.all("Via") else ""
        host, port = sip.parameter(via, "received"), sip.parameter(via, "rport")
        self._public_address = (host or self._local_address[0], int(port) if port.isdigit() else self._local_address[1])

    async def _stay(self) -> None:
        """Keep the connection and the registration fresh until the connection dies."""
        pings_until_renewal = max(1, int(self._registered_for / 2 / _PING_EVERY))
        pings = 0
        while True:
            done, _ = await asyncio.wait({self._reading}, timeout=_PING_EVERY)
            if done:
                return
            pings += 1
            if pings >= pings_until_renewal:
                await self._register(_REGISTER_FOR)
                pings = 0
            else:
                await self._ping()

    def _drop_connection(self) -> None:
        writer, self._writer = self._writer, None
        if writer:
            writer.close()
        if self._reading:
            self._reading.cancel()

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while (message := await sip.read(reader)) is not None:
            try:
                if message.is_response:
                    self._deliver(message)
                else:
                    await self._serve(message)
            except (SdpError, ValueError, KeyError, IndexError) as error:
                log.warning("a message from the line was not understood: %s", error)

    # Sending requests.

    async def _send(self, message: Message) -> None:
        async with self._send_lock:
            if self._writer is None:
                raise LineOffline(t("The line is not connected."))
            try:
                self._writer.write(message.render())
                await self._writer.drain()
            except OSError as error:
                raise LineOffline(t("The connection to Telnyx was lost.")) from error

    def _build(
        self,
        method: str,
        uri: str,
        *,
        call_id: str,
        sequence: int,
        local: str,
        remote: str,
        branch: str,
        routes: list[str] | None = None,
        extra: list[tuple[str, str]] | None = None,
        body: str = "",
    ) -> Message:
        host, port = self._local_address
        headers = [
            ("Via", f"SIP/2.0/TLS {host}:{port};branch={branch};rport"),
            ("Max-Forwards", "70"),
            *[("Route", route) for route in routes or []],
            ("From", local),
            ("To", remote),
            ("Call-ID", call_id),
            ("CSeq", f"{sequence} {method}"),
            ("User-Agent", _USER_AGENT),
            *(extra or []),
        ]
        if body:
            headers.append(("Content-Type", "application/sdp"))
        return Message(f"{method} {uri} SIP/2.0", headers, body)

    @property
    def _contact(self) -> str:
        host, port = self._public_address
        return f"<sip:{self._account.username}@{host}:{port};transport=tls>"

    @contextlib.asynccontextmanager
    async def _transaction(self, message: Message):
        """Send a request and give the queue its responses arrive in."""
        key = (sip.parameter(message.get("Via"), "branch"), message.method)
        responses: asyncio.Queue[Message] = asyncio.Queue()
        self._waiting[key] = responses
        try:
            await self._send(message)
            yield responses
        finally:
            self._waiting.pop(key, None)

    async def _ask(self, message: Message, timeout: float = _TRANSACTION_TIMEOUT) -> Message:
        """The final response to a request that is not an INVITE."""
        async with self._transaction(message) as responses, asyncio.timeout(timeout):
            while True:
                response = await responses.get()
                if response.status >= 200:
                    return response

    async def _ping(self) -> Message:
        address = f"<sip:{self._account.username}@{self._account.domain}>"
        return await self._ask(
            self._build(
                "OPTIONS",
                f"sip:{self._account.domain}",
                call_id=sip.new_tag(),
                sequence=1,
                local=f"{address};tag={sip.new_tag()}",
                remote=f"<sip:{self._account.domain}>",
                branch=sip.new_branch(),
            ),
            _PING_TIMEOUT,
        )

    async def _register(self, expires: int) -> None:
        account = self._account
        uri = f"sip:{account.domain}"
        address = f"<sip:{account.username}@{account.domain}>"
        call_id, tag = self._registration
        authorization: list[tuple[str, str]] = []
        for _ in range(4):
            self._register_sequence += 1
            response = await self._ask(
                self._build(
                    "REGISTER",
                    uri,
                    call_id=call_id,
                    sequence=self._register_sequence,
                    local=f"{address};tag={tag}",
                    remote=address,
                    branch=sip.new_branch(),
                    extra=[("Contact", self._contact), ("Expires", str(expires)), ("Allow", _ALLOW), *authorization],
                ),
                _PING_TIMEOUT,
            )
            if response.status == 200:
                granted = sip.parameter(response.get("Contact"), "expires") or response.get("Expires")
                self._registered_for = int(granted) if granted.isdigit() else expires
                return
            if response.status == 423 and response.get("Min-Expires").isdigit():
                expires = int(response.get("Min-Expires"))
            elif response.status in (401, 407) and (not authorization or "stale=true" in _lower(response)):
                answer = sip.answer_challenge(response, "REGISTER", uri, account.username, account.password)
                if answer is None:
                    raise LineOffline(t("Telnyx asked for a sign-in method this program does not know."))
                authorization = [answer]
            elif response.status in (401, 403, 407):
                raise LineOffline(
                    t("Telnyx did not accept the line's sign-in ({reason}).", reason=response.reason or response.status)
                )
            else:
                break
        raise LineOffline(
            t("Telnyx did not sign the line in ({reason}).", reason=f"{response.status} {response.reason}".strip())
        )

    # Outgoing calls.

    async def audio_address(self, stream: AudioStream) -> tuple[str, int]:
        found = await stream.public_address(self._account.stun)
        if found is None:
            log.warning("the audio address could not be checked from the outside; guessing it")
        return found or (self._public_address[0], stream.local_port)

    async def dial(self, number: str, caller_id: str, stream: AudioStream, ring_for: float = 60.0) -> Leg:
        """Start a call. It returns at once; the leg's events say when it rings, is answered or ends."""
        if not self.online:
            raise LineOffline(self.problem or t("The line is not connected."))
        domain = self._account.domain
        uri = f"sip:{number}@{domain}"
        leg = Leg(
            self,
            incoming=False,
            call_id=sip.new_tag() + sip.new_tag(),
            local=f"<sip:{caller_id}@{domain}>;tag={sip.new_tag()}",
            remote=f"<{uri}>",
            target=uri,
        )
        # One codec, the one native to the caller's side of the world, so the voice can be ready before the answer.
        codec = PCMU if caller_id.startswith("+1") else PCMA
        leg._attach(stream, await self.audio_address(stream), [codec], DTMF_PAYLOAD_TYPE, None)
        self._legs[leg.call_id] = leg
        self.spawn(self._invite(leg, uri, ring_for))
        return leg

    async def _invite(self, leg: Leg, uri: str, ring_for: float) -> None:
        account, body = self._account, leg._local_audio.render()
        authorization: list[tuple[str, str]] = []
        try:
            for _ in range(3):
                leg._invite = self._build(
                    "INVITE",
                    uri,
                    call_id=leg.call_id,
                    sequence=leg._sequence,
                    local=leg._local,
                    remote=leg._remote,
                    branch=sip.new_branch(),
                    body=body,
                    extra=[("Contact", self._contact), ("Allow", _ALLOW), *authorization],
                )
                response = await self._ring(leg, ring_for)
                if response.status < 300:
                    await self._answered(leg, response)
                    return
                await self._send(self._acknowledge_refusal(leg, response))
                if response.status not in (401, 407) or authorization:
                    break
                answer = sip.answer_challenge(response, "INVITE", uri, account.username, account.password)
                if answer is None:
                    break
                authorization = [answer]
                leg._sequence += 1
            leg.finish(_why_refused(response))
        except TimeoutError:
            leg.finish(Ending("no_answer"))
        except LineOffline as error:
            leg.finish(Ending("failed", str(error)))
        except SdpError as error:
            leg.answered.set()
            await leg.hang_up(
                Ending("failed", t("The call was answered, but its sound cannot be used ({reason}).", reason=error))
            )

    async def _ring(self, leg: Leg, ring_for: float) -> Message:
        """The final response to an INVITE. When nobody answers in time, the call is cancelled."""
        loop = asyncio.get_running_loop()
        leg._invite_open = True
        async with self._transaction(leg._invite) as responses:
            deadline = loop.time() + ring_for
            while True:
                try:
                    async with asyncio.timeout_at(deadline):
                        response = await responses.get()
                except TimeoutError:
                    if leg._cancelled:
                        raise
                    leg._cancelled = True
                    leg.ending = Ending("no_answer")
                    await self.cancel(leg)
                    deadline = loop.time() + _TRANSACTION_TIMEOUT / 2
                    continue
                if response.status >= 200:
                    leg._invite_open = False
                    return response
                leg._provisional.set()
                if response.status in (180, 183):
                    leg.ringing.set()

    async def _answered(self, leg: Leg, response: Message) -> None:
        leg._remote = response.get("To")
        leg._target = sip.address_uri(response.get("Contact")) or leg._target
        leg._routes = list(reversed(response.all("Record-Route")))
        await self._acknowledge(leg)
        if leg._cancelled:  # answered in the very moment we gave up
            leg.finish(Ending("no_answer"))
            await self.request(leg, "BYE")
            return
        remote = parse(response.body)
        if remote.codec not in leg._local_audio.codecs:
            raise SdpError("it chose a codec that was not offered")
        leg._start_audio(remote)
        leg.answered.set()

    async def _acknowledge(self, leg: Leg) -> None:
        await self._send(
            self._build(
                "ACK",
                leg._target,
                call_id=leg.call_id,
                sequence=leg._sequence,
                local=leg._local,
                remote=leg._remote,
                branch=sip.new_branch(),
                routes=leg._routes,
            )
        )

    def _acknowledge_refusal(self, leg: Leg, response: Message) -> Message:
        invite = leg._invite
        return self._build(
            "ACK",
            invite.uri,
            call_id=leg.call_id,
            sequence=leg._sequence,
            local=leg._local,
            remote=response.get("To"),
            branch=sip.parameter(invite.get("Via"), "branch"),
        )

    async def cancel(self, leg: Leg) -> None:
        """Give up on a call that was not answered. The INVITE then ends with a 487."""
        if leg._invite is None or not leg._invite_open:
            return
        with contextlib.suppress(TimeoutError):  # a CANCEL may only follow a first response
            await asyncio.wait_for(leg._provisional.wait(), 5.0)
        if leg._invite_open:
            invite = leg._invite
            with contextlib.suppress(LineOffline, TimeoutError):
                await self._ask(
                    self._build(
                        "CANCEL",
                        invite.uri,
                        call_id=leg.call_id,
                        sequence=leg._sequence,
                        local=leg._local,
                        remote=leg._remote,
                        branch=sip.parameter(invite.get("Via"), "branch"),
                    ),
                    5.0,
                )

    async def request(self, leg: Leg, method: str) -> Message:
        """A request inside a call."""
        authorization: list[tuple[str, str]] = []
        while True:
            leg._sequence += 1
            response = await self._ask(
                self._build(
                    method,
                    leg._target,
                    call_id=leg.call_id,
                    sequence=leg._sequence,
                    local=leg._local,
                    remote=leg._remote,
                    branch=sip.new_branch(),
                    routes=leg._routes,
                    extra=authorization,
                ),
                5.0,
            )
            if response.status not in (401, 407) or authorization:
                return response
            answer = sip.answer_challenge(response, method, leg._target, self._account.username, self._account.password)
            if answer is None:
                return response
            authorization = [answer]

    def forget(self, leg: Leg) -> None:
        self._legs.pop(leg.call_id, None)

    # Receiving.

    def _deliver(self, response: Message) -> None:
        via = response.all("Via")
        key = (sip.parameter(via[0], "branch") if via else "", response.cseq[1])
        if key in self._waiting:
            self._waiting[key].put_nowait(response)
        elif (
            response.cseq[1] == "INVITE"
            and 200 <= response.status < 300
            and (leg := self._legs.get(response.get("Call-ID")))
        ):
            self.spawn(self._acknowledge(leg))  # our ACK was lost on the way: say it again

    async def reply(
        self,
        request: Message,
        status: int,
        *,
        tag: str = "",
        contact: bool = False,
        body: str = "",
        extra: list[tuple[str, str]] | None = None,
    ) -> None:
        to = request.get("To")
        if tag and not sip.parameter(to, "tag"):
            to += f";tag={tag}"
        headers = [("Via", via) for via in request.all("Via")]
        headers += [("Record-Route", route) for route in request.all("Record-Route")]
        headers += [
            ("From", request.get("From")),
            ("To", to),
            ("Call-ID", request.get("Call-ID")),
            ("CSeq", request.get("CSeq")),
        ]
        if contact:
            headers += [("Contact", self._contact), ("Allow", _ALLOW)]
        headers += [("User-Agent", _USER_AGENT), *(extra or [])]
        if body:
            headers.append(("Content-Type", "application/sdp"))
        with contextlib.suppress(LineOffline):
            await self._send(Message(f"SIP/2.0 {status} {_REASONS.get(status, 'OK')}", headers, body))

    async def _serve(self, request: Message) -> None:
        method = request.method
        leg = self._legs.get(request.get("Call-ID"))
        in_dialog = bool(sip.parameter(request.get("To"), "tag"))
        if method == "INVITE" and not in_dialog:
            if leg is None:
                await self._incoming(request)
        elif method == "CANCEL":
            await self.reply(request, 200 if leg else 481)
            if leg and leg.incoming and leg._invite_open:
                leg._invite_open = False
                await self.reply(leg._invite, 487, tag=sip.parameter(leg._local, "tag"))
                leg.finish(Ending("they_hung_up"))
        elif method == "OPTIONS":
            await self.reply(request, 200, contact=True)
        elif method == "ACK":
            if leg:
                leg._confirmed.set()
                if request.body:
                    leg._move_audio(request.body)
        elif leg is None or not in_dialog:
            await self.reply(request, 481)
        elif method == "BYE":
            await self.reply(request, 200)
            leg.finish(Ending("they_hung_up"))
        elif method in ("INVITE", "UPDATE"):
            await self._renegotiate(leg, request)
        elif method == "INFO":
            await self.reply(request, 200)
        else:
            await self.reply(request, 405)

    async def _incoming(self, request: Message) -> None:
        await self.reply(request, 100)
        tag = sip.new_tag()
        leg = Leg(
            self,
            incoming=True,
            call_id=request.get("Call-ID"),
            local=f"{request.get('To')};tag={tag}",
            remote=request.get("From"),
            target=sip.address_uri(request.get("Contact")),
        )
        leg._invite = request
        leg._routes = request.all("Record-Route")
        try:
            leg._offer = parse(request.body)
        except SdpError as error:
            log.warning("incoming call refused: %s", error)
            await self.reply(request, 488, tag=tag)
            return
        self._legs[leg.call_id] = leg
        self.spawn(self._on_call(leg))

    async def _renegotiate(self, leg: Leg, request: Message) -> None:
        """A change in the middle of a call: hold, a new address for the audio, or only a sign that the call is alive."""
        if leg._local_audio is None:
            await self.reply(request, 500, extra=[("Retry-After", "1")])
            return
        if not request.body and request.method == "UPDATE":
            await self.reply(request, 200, contact=True)
            return
        try:
            direction = leg._move_audio(request.body) if request.body else "sendrecv"
        except SdpError:
            await self.reply(request, 488)
            return
        if target := sip.address_uri(request.get("Contact")):
            leg._target = target
        await self.reply(request, 200, contact=True, body=leg._local_audio.render(direction))


def _lower(response: Message) -> str:
    return (response.get("WWW-Authenticate") + response.get("Proxy-Authenticate")).lower().replace(" ", "")


def _why_refused(response: Message) -> Ending:
    status, detail = response.status, response.reason
    if status in (486, 600):
        return Ending("busy", detail)
    if status in (408, 480, 487):
        return Ending("no_answer", detail)
    if status in (603, 607, 608):
        return Ending("declined", detail)
    return Ending("refused", f"{status} {detail}".strip())
