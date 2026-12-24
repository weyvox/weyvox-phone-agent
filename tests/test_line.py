"""The phone line against a stand-in for Telnyx: real TLS, real SIP messages, real encrypted audio."""

from __future__ import annotations

import asyncio
import re

import pytest

from weyvox_phone_agent.line.rtp import AudioStream
from weyvox_phone_agent.line.sip import Account, Leg, Line, LineOffline

from .fake_telnyx import PASSWORD, USERNAME, FakeTelnyx, Phone

TONE = bytes([0x10, 0x90] * 80)  # loud in µ-law and in A-law alike


class Program:
    """The part of the program a line needs: somebody to pick up."""

    def __init__(self, server: FakeTelnyx, tls) -> None:
        self.states: asyncio.Queue[tuple[bool, str]] = asyncio.Queue()
        self.legs: asyncio.Queue[Leg] = asyncio.Queue()
        self.frames: list[bytes] = []
        self.keys: list[str] = []
        self.line = Line(
            Account(USERNAME, PASSWORD, "127.0.0.1", server.port, ("127.0.0.1", server.stun_port), tls[1]),
            self.legs.put,
            lambda online, problem: self.states.put_nowait((online, problem)),
        )

    def stream(self) -> AudioStream:
        return AudioStream(self.frames.append, self.keys.append)

    async def online(self) -> None:
        assert await asyncio.wait_for(self.states.get(), 5) == (True, "")

    async def leg(self) -> Leg:
        return await asyncio.wait_for(self.legs.get(), 5)


@pytest.fixture
async def program(telnyx, tls):
    program = Program(telnyx, tls)
    program.line.start()
    yield program
    await program.line.stop()


async def test_signs_in_like_a_phone_behind_a_router(program, telnyx):
    await program.online()
    assert await telnyx.registered.get() == "600"
    # The contact is the address Telnyx sees, not the private one of this computer.
    assert re.fullmatch(rf"sip:{USERNAME}@203\.0\.113\.7:\d+;transport=tls", telnyx.contact)


async def test_a_wrong_password_is_explained(telnyx, tls):
    telnyx.refuse_sign_in = True
    program = Program(telnyx, tls)
    program.line.start()
    online, problem = await asyncio.wait_for(program.states.get(), 5)
    assert not online
    assert "did not accept" in problem
    with pytest.raises(LineOffline):
        await program.line.dial("+15550100123", "+15550100999", program.stream())
    await program.line.stop()


async def test_an_incoming_call_carries_sound_both_ways(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    assert (leg.number, leg.name, leg.our_number, leg.codec.name) == (
        "+15550100123",
        'Ann "A" Lee',
        "+15550100999",
        "PCMU",
    )
    await leg.ring()
    await telnyx.reply(180)
    stream = program.stream()
    assert await leg.answer(stream)
    await telnyx.picked_up(call, phone)
    stream.play(TONE * 100)
    await phone.say([TONE] * 100)
    await asyncio.sleep(0.3)
    assert program.frames.count(TONE) >= 98
    assert phone.heard.count(TONE) == 100
    gaps = [after - before for before, after in zip(phone.arrivals[5:], phone.arrivals[6:], strict=False)]
    assert 0.0195 < sum(gaps) / len(gaps) < 0.0205
    telnyx.request("BYE", call)
    await telnyx.reply(200)
    assert leg.ending.code == "they_hung_up"
    await stream.close()


async def test_sound_survives_lost_and_swapped_packets(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    stream = program.stream()
    await leg.answer(stream)
    await telnyx.picked_up(call, phone)
    await phone.say([TONE] * 60, lost=(20, 21, 40), swapped=(30,))
    await asyncio.sleep(0.4)
    assert program.frames.count(TONE) == 57
    assert stream.quality["lost"] == 3
    await leg.hang_up()
    await telnyx.ended()
    await stream.close()


async def test_keys_are_heard_and_pressed(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    stream = program.stream()
    await leg.answer(stream)
    await telnyx.picked_up(call, phone)
    phone.press(5)
    phone.press(11)
    assert stream.press("12#x") == "12#"
    await asyncio.sleep(1.2)
    assert program.keys == ["5", "#"]
    assert phone.keys_heard == [1, 2, 11]
    assert not stream.pressing
    await stream.close()


async def test_the_caller_gives_up_before_the_answer(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    telnyx.request("CANCEL", call, sequence=101, branch=call["branch"])
    await telnyx.reply(487)
    assert leg.ending.code == "they_hung_up"
    stream = program.stream()
    assert not await leg.answer(stream)
    await stream.close()


async def test_a_call_without_encryption_is_refused(program, telnyx, phone):
    await program.online()
    telnyx.ring_agent(phone, crypto=False)
    await telnyx.reply(488)
    assert program.legs.empty()


async def test_hold_and_a_moved_audio_address(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    stream = program.stream()
    await leg.answer(stream)
    await telnyx.picked_up(call, phone)
    telnyx.request("INVITE", call, phone.description(direction="sendonly"))
    assert "a=recvonly" in (await telnyx.reply(200)).body
    telnyx.request("ACK", call, sequence=call["cseq"])
    second = await Phone.create()
    telnyx.request("INVITE", call, second.description())
    second.connect((await telnyx.reply(200)).body)
    telnyx.request("ACK", call, sequence=call["cseq"])
    stream.play(TONE * 50)
    await second.say([TONE] * 50)
    await asyncio.sleep(0.3)
    assert second.heard.count(TONE) == 50
    assert program.frames.count(TONE) >= 48
    second.transport.close()
    await stream.close()


async def test_an_outgoing_call(program, telnyx, phone):
    await program.online()
    stream = program.stream()
    leg = await program.line.dial("+33536490123", "+33536490999", stream)
    invite = await asyncio.wait_for(telnyx.calls.get(), 5)
    assert invite.start == "INVITE sip:+33536490123@127.0.0.1 SIP/2.0"
    assert "+33536490999@" in invite.get("From")
    assert "RTP/SAVP 8 101" in invite.body  # a European number: A-law
    telnyx.respond(invite, 180, "Ringing")
    await asyncio.wait_for(leg.ringing.wait(), 5)
    phone.connect(invite.body)
    telnyx.respond(
        invite,
        200,
        "OK",
        ["Contact: <sip:gw@192.0.2.10:5061;transport=tls>", "Record-Route: <sip:one;lr>, <sip:two;lr>"],
        phone.description("8 101"),
    )
    await asyncio.wait_for(leg.answered.wait(), 5)
    stream.play(TONE * 30)
    await phone.say([TONE] * 30, kind=8)
    await asyncio.sleep(0.4)
    assert phone.heard.count(TONE) == 30
    assert program.frames.count(TONE) >= 28
    await leg.hang_up()
    bye = await telnyx.ended()
    assert bye.start == "BYE sip:gw@192.0.2.10:5061;transport=tls SIP/2.0"
    assert [value for key, value in bye.headers if key == "Route"] == ["<sip:two;lr>", "<sip:one;lr>"]
    assert "tag=far" in bye.get("To")
    ack = next(item for item in telnyx.requests if item.method == "ACK" and item.start.startswith("ACK sip:gw@"))
    assert ack.get("CSeq") == invite.get("CSeq").replace("INVITE", "ACK")
    await stream.close()


@pytest.mark.parametrize(
    ("status", "reason", "code"),
    [(486, "Busy Here", "busy"), (603, "Decline", "declined"), (403, "Forbidden D35", "refused")],
)
async def test_a_refused_call_says_why(program, telnyx, status, reason, code):
    await program.online()
    stream = program.stream()
    leg = await program.line.dial("+15550100123", "+15550100999", stream)
    telnyx.respond(await asyncio.wait_for(telnyx.calls.get(), 5), status, reason)
    await asyncio.wait_for(leg.ended.wait(), 5)
    assert leg.ending.code == code
    assert reason in leg.ending.detail
    await stream.close()


async def test_nobody_answers(program, telnyx):
    await program.online()
    stream = program.stream()
    leg = await program.line.dial("+15550100123", "+15550100999", stream, ring_for=0.5)
    invite = await asyncio.wait_for(telnyx.calls.get(), 5)
    telnyx.respond(invite, 183, "Session Progress")
    cancel = await telnyx.cancelled()
    assert cancel.get("CSeq") == invite.get("CSeq").replace("INVITE", "CANCEL")
    telnyx.respond(invite, 487, "Request Terminated")
    await asyncio.wait_for(leg.ended.wait(), 5)
    assert leg.ending.code == "no_answer"
    await stream.close()


async def test_answered_in_the_moment_of_giving_up(program, telnyx, phone):
    await program.online()
    stream = program.stream()
    leg = await program.line.dial("+15550100123", "+15550100999", stream)
    invite = await asyncio.wait_for(telnyx.calls.get(), 5)
    telnyx.respond(invite, 180, "Ringing")
    await asyncio.wait_for(leg.ringing.wait(), 5)
    await leg.hang_up()
    telnyx.respond(invite, 200, "OK", ["Contact: <sip:gw@192.0.2.10>"], phone.description("0 101"))
    await telnyx.ended()  # nobody is left on a line with no one at the other end
    assert leg.ending.code == "cancelled"
    await stream.close()


async def test_the_line_comes_back_after_a_broken_connection(program, telnyx, phone):
    await program.online()
    call = telnyx.ring_agent(phone)
    leg = await program.leg()
    stream = program.stream()
    await leg.answer(stream)
    await telnyx.picked_up(call, phone)
    telnyx.disconnect()
    online, problem = await asyncio.wait_for(program.states.get(), 5)
    assert not online and "Reconnecting" in problem
    assert await asyncio.wait_for(program.states.get(), 5) == (True, "")
    assert not leg.ended.is_set()  # the call went on; it can still be ended over the new connection
    await leg.hang_up()
    await telnyx.ended()
    await stream.close()
