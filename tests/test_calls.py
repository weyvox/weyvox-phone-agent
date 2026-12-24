"""Whole calls: the line, the voice, the brain and the person at the screen, against local stand-ins."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time

import pytest

from weyvox_phone_agent.brain.llm import Llm
from weyvox_phone_agent.brain.mind import ApiMind
from weyvox_phone_agent.brain.prompts import Occasion, brain_system, opening, returned, voice_instructions
from weyvox_phone_agent.calls import Call, Services, Timing
from weyvox_phone_agent.errors import ServiceError
from weyvox_phone_agent.line.sip import Account, Line
from weyvox_phone_agent.profile import Profile

from .fake_ai import TONE, FakeBrain, FakeGoogle, FakeOpenAI, tool
from .fake_telnyx import PASSWORD, USERNAME

QUICK = Timing(
    tick=0.03, greet_after=0.1, greeting_stall=0.8, exchange_over=0.25, wordless=0.6, unanswered=0.8, still_there=2.0,
    longest_hold=3.0, warn_before_limit=30, goodbye_starts=1.5, goodbye_lasts=5.0, no_packets=30,
)  # fmt: skip


class Desk:
    """The program without its web pages: a line, and calls that use the stand-ins."""

    def __init__(self, telnyx, tls, voice: FakeOpenAI | FakeGoogle, brain: FakeBrain) -> None:
        self.telnyx, self.voice, self.brain = telnyx, voice, brain
        self.profile = Profile(
            knowledge="Harbour Café. Open every day from 9 to 18.", voice=voice.service.default_voice
        )
        self.services = Services(
            voice.service, "voice-key", lambda: ApiMind(Llm("anthropic", "brain-key", http=brain.client())), QUICK
        )
        self.calls: list[Call] = []
        self.tasks: list[asyncio.Task] = []
        self.changes: list[str] = []
        self.online = asyncio.Event()
        account = Account(USERNAME, PASSWORD, "127.0.0.1", telnyx.port, ("127.0.0.1", telnyx.stun_port), tls[1])
        self.line = Line(account, self._ring, lambda online, problem: self.online.set() if online else None)

    def _call(self, leg, occasion: Occasion) -> Call:
        call = Call(
            leg,
            self.profile,
            occasion,
            self.services,
            [],
            lambda call, what: self.changes.append(what),
            lambda *line: None,
        )
        self.calls.append(call)
        return call

    async def _ring(self, leg) -> None:
        call = self._call(leg, Occasion(True, leg.number, leg.name))
        self.tasks.append(asyncio.create_task(call.run_incoming()))

    def dial(self, task: str = "Ask whether they have a table for two on Friday.") -> Call:
        call = self._call(None, Occasion(False, "+15550100123", "Ann", task))
        work = call.run_outgoing(lambda stream: self.line.dial("+15550100123", "+15550100999", stream, 5))
        self.tasks.append(asyncio.create_task(work))
        return call

    async def over(self) -> Call:
        await asyncio.wait_for(asyncio.gather(*self.tasks), 15)
        return self.calls[-1]


@pytest.fixture
def brain():
    return FakeBrain()


@contextlib.asynccontextmanager
async def open_desk(telnyx, tls, voice, brain):
    await voice.start()
    desk = Desk(telnyx, tls, voice, brain)
    desk.line.start()
    await asyncio.wait_for(desk.online.wait(), 5)
    yield desk
    await desk.line.stop()
    for task in desk.tasks:
        task.cancel()
    await asyncio.gather(*desk.tasks, return_exceptions=True)
    await voice.stop()


@pytest.fixture
async def desk(telnyx, tls, brain):
    async with open_desk(telnyx, tls, FakeOpenAI(), brain) as desk:
        yield desk


async def ringing(desk, phone):
    """An incoming call up to the moment both sides can speak. The caller's phone sends its silence all along."""
    signal = desk.telnyx.ring_agent(phone)
    session = await desk.voice.session()
    await desk.telnyx.picked_up(signal, phone)
    line = asyncio.create_task(phone.say([b"\xff" * 160] * 2000))
    return signal, session, line


async def until(condition, seconds: float = 6.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


async def test_an_incoming_call_from_ring_to_note(desk, phone):
    def think(said):
        if "table" in said and "waiting" in said:
            return [tool("take_message", message="Ann wants a table for two on Friday.")]
        if "ends as soon" in said:
            return "SAY: Goodbye, Ann!"
        if "saved" in said:
            return "SAY: I have passed that on. Anything else?"
        if "bye" in said:
            return [{"type": "text", "text": "SAY: Goodbye, Ann!"}, tool("end_call")]
        return "NOTHING"

    desk.brain.think = think
    signal, session, line = await ringing(desk, phone)
    # The voice knows who it is and what it may do.
    assert session.start["audio"] == {"format": {"type": "audio/pcmu", "rate": 8000}, "output": {"voice": "marin"}}
    assert "Harbour Café" in session.start["instructions"] and "from 9 to 18" in session.start["instructions"]
    assert "take message" in session.start["instructions"]
    assert session.start["store"] is False
    # It greets first, and the caller hears it.
    await until(lambda: phone.heard.count(TONE) > 10)
    assert "Greet the caller now" in session.told[0]["content"]
    # A request goes to the brain and comes back with the same task number.
    task = await session.caller_says("I would like a table for two on Friday", task=True)
    await until(lambda: any(item["delegation_id"] == task for item in session.told))
    answer = next(item for item in session.told if item["delegation_id"] == task)
    assert (answer["type"], answer["content"]) == ("session.commentary.append", "I have passed that on. Anything else?")
    # The goodbye is heard by the brain although the voice answered alone, and the brain ends the call after it is said.
    await asyncio.sleep(1.5)
    await session.caller_says("No thank you bye", answer="Goodbye!")
    bye = await desk.telnyx.ended()
    assert bye.start.startswith("BYE")
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "agent_hung_up"
    assert call.messages == ["Ann wants a table for two on Friday."]
    assert (call.title, call.summary, call.todo) == ("Ann wants a table", "Ann asked for a table on Friday.", "")
    assert call.problems == []
    said = [(item.who, item.text.strip()) for item in call.transcript.lines]
    assert ("caller", "I would like a table for two on Friday") in said
    assert session.closed and call.voice_seconds > 1
    assert 0 < call.cost < 0.05
    assert desk.changes[-1] == "finished"


async def test_a_goodbye_right_after_an_answer_is_noticed(desk, phone):
    desk.brain.think = lambda said: (
        "SAY: We close at six." if "waiting for you" in said else [tool("end_call")] if "bye" in said else "NOTHING"
    )
    signal, session, line = await ringing(desk, phone)
    await until(lambda: phone.heard.count(TONE) > 5)
    await session.caller_says("When do you close", task=True)
    await until(lambda: any(item["content"] == "We close at six." for item in session.told))
    await session.caller_says("Thanks bye", answer="Goodbye!")
    await desk.telnyx.ended()
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "agent_hung_up"


async def test_an_outgoing_call(desk, phone):
    desk.brain.think = lambda said: [tool("end_call")] if "Yes" in said else "NOTHING"
    call = desk.dial()
    invite = await asyncio.wait_for(desk.telnyx.calls.get(), 5)
    assert desk.voice.all == []  # the voice costs money: it is not opened before the phone rings
    desk.telnyx.respond(invite, 180, "Ringing")
    session = await desk.voice.session()
    assert "Ask whether they have a table" in session.start["instructions"]
    phone.connect(invite.body)
    desk.telnyx.respond(invite, 200, "OK", ["Contact: <sip:gw@192.0.2.10>"], phone.description("0 101"))
    line = asyncio.create_task(phone.say([b"\xff" * 160] * 1000))
    await until(lambda: phone.heard.count(TONE) > 5)
    assert "Speak first" in session.told[0]["content"]
    await until(lambda: call.stream.seconds_ahead == 0 and not call.stream.agent_speaking(0.3))
    await session.caller_says("Yes we have one", answer="Great, thank you, goodbye!")
    await desk.telnyx.ended()
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "agent_hung_up"


async def test_a_busy_number_costs_nothing(desk):
    call = desk.dial()
    desk.telnyx.respond(await asyncio.wait_for(desk.telnyx.calls.get(), 5), 486, "Busy Here")
    await desk.over()
    assert call.ending.code == "busy"
    assert desk.voice.all == [] and desk.brain.requests == []
    assert call.cost == 0


async def test_without_a_voice_the_phone_is_not_picked_up(desk, phone):
    desk.voice.refuse = {"code": "insufficient_quota", "message": "You exceeded your current quota."}
    desk.telnyx.ring_agent(phone)
    await desk.telnyx.reply(480)
    call = await desk.over()
    assert call.ending.code == "failed"
    assert call.problems == ["The OpenAI account has no credit left."]


async def test_a_lost_voice_is_replaced_and_knows_the_conversation(desk, phone):
    signal, first, line = await ringing(desk, phone)
    await until(lambda: first.told)
    await first.caller_says("My name is Ann Lee", answer="Nice to meet you, Ann.")
    await asyncio.sleep(0.2)
    await first.socket.close()
    second = await desk.voice.session()
    history = second.start["input"]
    assert {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "My name is Ann Lee"}],
    } in history
    await until(lambda: second.told)
    assert "Go on from the last words" in second.told[0]["content"]
    await until(lambda: len(second.heard) > 3000)
    desk.telnyx.request("BYE", signal)
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "they_hung_up"


async def test_a_voice_that_never_speaks_is_replaced(desk, phone):
    desk.voice.mute = True
    signal, first, line = await ringing(desk, phone)
    second = await desk.voice.session()
    await until(lambda: second.told)
    assert "Greet the caller now" in second.told[0]["content"]
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_a_person_takes_the_call_over_and_gives_it_back(desk, phone):
    signal, first, line = await ringing(desk, phone)
    await until(lambda: phone.heard.count(TONE) > 5)
    call = desk.calls[0]
    listener = call.add_listener()
    await asyncio.sleep(0.2)
    assert {frame[0] for frame in [listener.frames.get_nowait() for _ in range(10)]} == {0, 1}
    assert await call.take(listener)
    assert not await call.take(call.add_listener())  # one person at a time
    await until(lambda: first.closed)  # the agent cannot hear or say anything now
    phone.heard.clear()
    person = bytes([0x20, 0xA0] * 80)
    for _ in range(40):
        call.speak(listener, person)
        await asyncio.sleep(0.02)
    await until(lambda: phone.heard.count(person) >= 30)
    assert TONE not in phone.heard
    await until(lambda: any(item.who == "person" for item in call.transcript.lines))
    assert await call.give_back(listener)
    second = await desk.voice.session()
    texts = [message["content"][0]["text"] for message in second.start["input"]]
    assert "This is the owner speaking." in texts
    await until(lambda: second.told)
    assert "handed it back to you" in second.told[0]["content"]
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()
    assert 0.5 < desk.voice.committed[0] < 3


async def test_a_closed_browser_does_not_leave_the_caller_alone(desk, phone):
    signal, first, line = await ringing(desk, phone)
    await until(lambda: phone.heard.count(TONE) > 5)
    call = desk.calls[0]
    listener = call.add_listener()
    await call.take(listener)
    await call.remove_listener(listener)
    await desk.voice.session()
    assert call.holder == "agent"
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_noise_in_the_background_is_not_speech(desk, phone):
    """A street behind the caller never stops, and the brain still hears that the conversation is over."""
    desk.brain.think = lambda said: [tool("end_call")] if "That is all" in said else "NOTHING"
    signal = desk.telnyx.ring_agent(phone)
    session = await desk.voice.session()
    await desk.telnyx.picked_up(signal, phone)
    street = asyncio.create_task(phone.say([TONE] * 1000))
    await until(lambda: phone.heard.count(TONE) > 5)
    await session.caller_says("That is all", answer="Thank you for calling, goodbye!")
    await desk.telnyx.ended()
    call = await desk.over()
    street.cancel()
    assert call.ending.code == "agent_hung_up"


async def test_silence_ends_the_call_after_a_question(desk, phone):
    desk.services.timing = dataclasses.replace(QUICK, still_there=0.9)
    signal, session, line = await ringing(desk, phone)
    await desk.telnyx.ended(within=12)
    call = await desk.over()
    line.cancel()
    told = [item["content"] for item in session.told]
    assert "whether they are still there" in told[1] and "ending the call" in told[2]
    assert call.ending.code == "silence"


async def test_the_caller_has_more_to_say_after_the_goodbye(desk, phone):
    desk.brain.think = lambda said: (
        [tool("end_call")] if "bye" in said else "SAY: We close at six." if "waiting for you" in said else "NOTHING"
    )
    signal, session, line = await ringing(desk, phone)
    await until(lambda: phone.heard.count(TONE) > 5)
    await asyncio.sleep(1.5)
    await session.caller_says("bye", answer="Goodbye and have a wonderful day my dear friend!")
    call = desk.calls[0]
    await until(lambda: call._goodbye)
    await session.caller_says("wait one more thing when do you close", task=True)
    await until(lambda: any(item["content"] == "We close at six." for item in session.told))
    assert not call.leg.ended.is_set()
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_a_failing_brain_is_admitted(desk, phone):
    import httpx2

    signal, session, line = await ringing(desk, phone)
    await until(lambda: session.told)
    desk.brain.fail = [
        httpx2.Response(401, json={"error": {"type": "authentication_error", "message": "invalid x-api-key"}})
    ]
    task = await session.caller_says("Can you check my booking", task=True)
    await until(lambda: any(item["delegation_id"] == task for item in session.told))
    answer = next(item for item in session.told if item["delegation_id"] == task)
    assert "technical problem" in answer["content"]
    # The next question works again.
    desk.brain.think = lambda said: "SAY: It is on Friday."
    await asyncio.sleep(1)
    await session.caller_says("And when is it", task=True)
    await until(lambda: any(item["content"] == "It is on Friday." for item in session.told))
    desk.telnyx.request("BYE", signal)
    call = await desk.over()
    line.cancel()
    assert call.problems == ["Anthropic (Claude) did not accept the key."]


async def test_hold_keeps_the_call_alive_and_quiet(desk, phone):
    asked = []

    def think(said):
        asked.append(said)
        return [tool("wait_on_hold")] if "please hold" in said else "NOTHING"

    desk.brain.think = think
    signal, session, line = await ringing(desk, phone)
    await until(lambda: phone.heard.count(TONE) > 5)
    await asyncio.sleep(1)
    await session.caller_says("please hold the line", task=True)
    await until(lambda: any("Stay completely silent" in item["content"] for item in session.told))
    count = len([item for item in session.told if item["type"] == "session.commentary.append"])
    await asyncio.sleep(2.3)  # longer than `still_there`
    assert len([item for item in session.told if item["type"] == "session.commentary.append"]) == count
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_the_phone_rings_before_the_agent_answers(desk, phone):
    desk.profile = dataclasses.replace(desk.profile, answer_after=1)
    desk.services.timing = dataclasses.replace(QUICK, voice_opens=0.5)
    begun = time.monotonic()
    signal = desk.telnyx.ring_agent(phone)
    await desk.voice.session()
    assert 0.4 < time.monotonic() - begun < 0.95  # the voice is called shortly before
    await desk.telnyx.picked_up(signal, phone)
    assert time.monotonic() - begun >= 0.95
    desk.telnyx.request("BYE", signal)
    await desk.over()


async def test_a_caller_who_gives_up_while_it_rings_costs_nothing(desk, phone):
    desk.profile = dataclasses.replace(desk.profile, answer_after=5)
    signal = desk.telnyx.ring_agent(phone)
    await until(lambda: desk.calls)
    desk.telnyx.request("CANCEL", signal, sequence=signal["cseq"], branch=signal["branch"])
    call = await desk.over()
    assert call.ending.code == "they_hung_up" and not call.answered_at
    assert desk.voice.sessions.empty()


async def test_the_time_limit(desk, phone):
    desk.services.timing = dataclasses.replace(QUICK, longest_call=60, warn_before_limit=59.2, still_there=90)
    signal, session, line = await ringing(desk, phone)
    await until(lambda: any("longest time" in item["content"] for item in session.told))
    await desk.calls[0].hang_up()
    await desk.telnyx.ended()
    call = await desk.over()
    with contextlib.suppress(asyncio.CancelledError):
        line.cancel()
    assert call.ending.code == "hung_up"


@pytest.mark.parametrize(
    "answer", ["Sorry, I cannot.", "LANGUAGE: Klingon | Ask", "LANGUAGE: Polish | speak Polish", None]
)
async def test_a_call_goes_on_without_the_briefing(desk, monkeypatch, answer):
    """The brain says something else, names a language nobody speaks or nobody asked for, or cannot be reached."""

    async def fails(*_):
        raise ServiceError("The brain is away.")

    if answer is None:
        monkeypatch.setattr("weyvox_phone_agent.calls.brief", fails)
    desk.brain.briefing = answer
    call = desk.dial("Ask about Friday.")
    desk.telnyx.respond(await asyncio.wait_for(desk.telnyx.calls.get(), 5), 180, "Ringing")
    told = (await desk.voice.session()).start["instructions"]
    assert "Ask about Friday." in told and "Greet in English" in told and not call.problems
    await call.hang_up()


def test_whether_the_agent_says_that_it_is_an_ai():
    task = "Book a table. Introduce yourself as Emma, an AI agent."  # as a model once wrote it
    calls = [Occasion(True, "+15550100123"), Occasion(False, "+15550100123", task=task)]
    on, off = Profile(name="Emma"), Profile(name="Emma", says_ai=False)
    for call in calls:
        assert "Emma, an AI agent" in opening(on, call) and "Emma, an AI" not in opening(off, call)
    assert "AI" in returned(on) and "AI" not in returned(off)
    for told in (voice_instructions(off, calls[1], [], "openai"), brain_system(off, calls[1])):
        assert told.count("Emma, an AI") == 1  # only in the task, and the switch comes after it
        assert told.index("With your name only") > told.index("Emma, an AI")
        assert "say truthfully that you are an AI" in told  # when somebody asks
    assert "Emma, an AI agent" in voice_instructions(on, calls[0], [], "google")
