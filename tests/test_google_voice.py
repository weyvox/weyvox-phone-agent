"""The other voice: whole calls with Google's model, which takes turns and sends its sound all at once."""

from __future__ import annotations

import asyncio
import dataclasses
from array import array

import pytest

from weyvox_phone_agent.errors import ServiceError
from weyvox_phone_agent.line.g711 import PCMA, PCMU
from weyvox_phone_agent.voice.google import GoogleVoice, price
from weyvox_phone_agent.voice.session import VoiceEvents, VoiceSetup

from .fake_ai import FakeBrain, FakeGoogle, tool
from .test_calls import QUICK, open_desk, ringing, until


@pytest.fixture
async def desk(telnyx, tls, brain):
    async with open_desk(telnyx, tls, FakeGoogle(), brain) as desk:
        yield desk


@pytest.fixture
def brain():
    return FakeBrain()


def seconds_of_voice(phone) -> float:
    """How much of what the phone has heard is a voice."""
    return sum(PCMU.loudness(frame) > 250 for frame in phone.heard) * 0.02


async def test_a_call_from_ring_to_note(desk, phone):
    def think(said):
        if "waiting for you. It asks: Reserve a table for two on Friday" in said:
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
    speech = session.setup["generationConfig"]["speechConfig"]
    assert speech == {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Sulafat"}}, "languageCode": "en"}
    assert "Harbour Café" in session.instructions and "Call ask_backend at once when" in session.instructions
    assert "Greet the caller now" in session.instructions and "Backchannel" not in session.instructions
    # It greets first. The caller hears all of it, at the speed of speech.
    await until(lambda: seconds_of_voice(phone) >= 0.75)
    assert session.told == ["[phone system] The line is open."]
    await asyncio.sleep(0.3)
    assert 0.75 <= seconds_of_voice(phone) <= 0.9
    # The brain reads what the voice asks for, and its answer goes back to the same question.
    task = await session.caller_says("I would like a table for two", request="Reserve a table for two on Friday")
    await until(lambda: task in session.answers)
    assert session.answers[task] == {"say_now": "I have passed that on. Anything else?"}
    await until(lambda: seconds_of_voice(phone) >= 2.3)
    await session.caller_says("No thank you bye", answer="Goodbye!")
    bye = await desk.telnyx.ended()
    assert bye.start.startswith("BYE")
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "agent_hung_up" and call.problems == []
    assert call.messages == ["Ann wants a table for two on Friday."]
    said = [(item.who, item.text.strip()) for item in call.transcript.lines]
    assert ("agent", "Hello from the agent") in said and ("caller", "I would like a table for two") in said
    # Google's own count of the tokens is what the call costs: here at least three answers of the voice.
    answer = price(
        {
            "promptTokenCount": 1000,
            "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 600}, {"modality": "AUDIO", "tokenCount": 400}],
            "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 100}],
        }
    )
    assert answer == pytest.approx(0.00285)
    answers = round(call._voice_cost / answer)
    assert answers >= 3 and call._voice_cost == pytest.approx(answers * answer)
    assert session.cut_off == 0
    assert len(session.heard) > 2 * 8000  # plain samples, silence included


async def test_an_interruption_drops_what_was_not_heard(desk, phone):
    signal, session, line = await ringing(desk, phone)
    await until(lambda: seconds_of_voice(phone) >= 0.75)
    await session.caller_says("What are your hours", answer="We are open " + "every single day " * 10)
    await asyncio.sleep(1.0)
    heard = seconds_of_voice(phone)
    await session.caller_says("Stop")
    await asyncio.sleep(0.8)
    assert seconds_of_voice(phone) - heard < 0.3
    said = " ".join(item.text for item in desk.calls[0].transcript.lines if item.who == "agent")
    assert "We are open" in said and said.count("every") <= 3
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_a_caller_who_speaks_first_is_not_greeted_again(desk, phone):
    desk.services.timing = dataclasses.replace(QUICK, greet_after=0.4)
    signal = desk.telnyx.ring_agent(phone)
    session = await desk.voice.session()
    await desk.telnyx.picked_up(signal, phone)
    loud = bytes([0x10] * 80 + [0x90] * 80)
    line = asyncio.create_task(phone.say([loud] * 30 + [b"\xff" * 160] * 500))
    await until(lambda: len(session.heard) > 8000)
    assert max(map(abs, array("h", session.heard))) > 1000
    await session.caller_says("Hello is this the café", answer="Yes, this is the assistant of Harbour Café.")
    await asyncio.sleep(3.0)
    assert not [text for text in session.told if "line is open" in text]
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_the_program_waits_for_a_pause(desk, phone):
    """What the program wants said never cuts off an answer the caller is hearing."""
    signal, session, line = await ringing(desk, phone)
    await until(lambda: seconds_of_voice(phone) >= 0.75)
    await session.caller_says("Tell me about the café", answer="It is a small place near the harbour with good cake")
    await asyncio.sleep(0.2)
    call = desk.calls[0]
    call._say_now("Say that the call is almost over.")
    call._tell("The kitchen closes at nine.", None)
    assert len(session.told) == 1 and not session.silent
    await until(lambda: len(session.told) == 2 and session.silent)
    assert "almost over" in session.told[1] and "kitchen closes" in session.silent[0]
    assert session.cut_off == 0
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_a_lost_voice_is_replaced_and_knows_the_conversation(desk, phone):
    signal, first, line = await ringing(desk, phone)
    await until(lambda: seconds_of_voice(phone) >= 0.75)
    await first.caller_says("My name is Ann Lee", answer="Nice to meet you.")
    await asyncio.sleep(1.0)
    await first.send(goAway={"timeLeft": "1s"})  # Google closes a connection after a while and says so before
    second = await desk.voice.session()
    assert "caller: My name is Ann Lee" in second.instructions and "you: Nice to meet you." in second.instructions
    assert "Go on from the last words" in second.instructions
    await until(lambda: second.told)
    desk.telnyx.request("BYE", signal)
    call = await desk.over()
    line.cancel()
    assert call.ending.code == "they_hung_up" and call.problems == []


async def test_a_person_takes_the_call_over_and_gives_it_back(desk, phone):
    signal, first, line = await ringing(desk, phone)
    await until(lambda: seconds_of_voice(phone) >= 0.75)
    call = desk.calls[0]
    listener = call.add_listener()
    assert await call.take(listener)
    person = bytes([0x20] * 80 + [0xA0] * 80)
    for _ in range(40):
        call.speak(listener, person)
        await asyncio.sleep(0.02)
    await until(lambda: phone.heard.count(person) >= 30)
    assert await call.give_back(listener)
    second = await desk.voice.session()
    assert any(item.who == "person" and "owner speaking" in item.text for item in call.transcript.lines)
    assert "This is the owner speaking." in second.instructions
    assert "handed it back to you" in second.instructions
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


async def test_a_voice_that_never_speaks_is_replaced(desk, phone):
    desk.voice.mute = True
    signal, _, line = await ringing(desk, phone)
    second = await desk.voice.session()
    await until(lambda: second.told)
    assert "Greet the caller now" in second.instructions
    desk.telnyx.request("BYE", signal)
    await desk.over()
    line.cancel()


@pytest.mark.parametrize(
    ("key", "refuse", "sentence"),
    [
        ("wrong", None, "Google did not accept the key."),
        ("voice-key", (1011, "You exceeded your current quota"), "The Google account has reached a limit."),
        ("voice-key", (1008, "Model not found"), "Google did not start the voice. It said: Model not found"),
    ],
)
async def test_why_the_voice_does_not_start(key, refuse, sentence):
    google = FakeGoogle()
    await google.start()
    google.refuse = refuse
    events = VoiceEvents(*[lambda *_: None] * 6)
    voice = GoogleVoice(key, VoiceSetup("x", "x", "Kore", PCMA), events, google.service.url)
    with pytest.raises(ServiceError, match=sentence):
        await voice.open()
    await google.stop()


def test_the_settings_of_a_session():
    setup = VoiceSetup("Be kind.", "Greet.", "Kore", PCMU, "uk")
    opening = GoogleVoice("k", setup, VoiceEvents(*[print] * 6), "")._opening()["setup"]
    assert opening["realtimeInputConfig"]["automaticActivityDetection"] == {"silenceDurationMs": 700}
    assert opening["generationConfig"]["speechConfig"]["languageCode"] == "uk"
    assert "historyConfig" not in opening  # this model refuses it
