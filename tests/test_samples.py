"""Choosing who the agent is: its name, and a voice that can be heard before it is chosen."""

from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import urlencode

import pytest
import websockets

from weyvox_phone_agent.voice import sample

from .fake_ai import QUIET, TONE
from .test_calls import until
from .test_program import program  # noqa: F401

# ruff: noqa: F811 - a fixture is imported and then asked for by its name


def listen(program, voice: str, name: str = "Emma", **more):
    return program.socket(f"/ws/voice-sample?{urlencode({'voice': voice, 'name': name, **more})}")


async def hear(program, voice: str, **more) -> tuple[list[bytes], str]:
    """The sound in the pieces it came in, and what went wrong."""
    pieces, problem = [], ""
    async with listen(program, voice, **more) as socket:
        async for part in socket:
            if isinstance(part, bytes):
                pieces.append(part)
            else:
                problem = json.loads(part)["error"]
    return pieces, problem


async def test_the_agent_needs_a_name_and_a_voice(program):
    await program.ask("POST", "/api/setup/voice", {"service": "openai", "key": "voice-key"})
    state = await program.ask("GET", "/api/state")
    assert state["profile"]["voice"] == "" and not state["setup"]["agent"]  # nobody chose for the person
    who = {"name": "Emma", "voice": "gleam"}
    for missing in who:
        answer = await program.ask("POST", "/api/profile", {**who, missing: " "}, status=400)
        assert "needs a name" in answer["error"]
    assert not program.agent.setup()["agent"]
    assert (await program.ask("POST", "/api/profile", who))["setup"]["agent"]
    # The other company does not have this voice, and the phone must go on being answered.
    await program.ask("POST", "/api/setup/voice", {"service": "google", "key": "voice-key"})
    assert program.agent.profile.voice == "Sulafat" and program.agent.setup()["agent"]


@pytest.mark.parametrize("company", ["openai", "google"])
async def test_a_voice_is_heard_while_it_speaks(program, company):
    await program.ask("POST", "/api/setup/voice", {"service": company, "key": "voice-key"})
    voice, server = {"openai": ("vesper", program.openai), "google": ("Kore", program.google)}[company]
    await program.ask("POST", "/api/options", {"language": "fr"})
    checks = len(server.all)  # Google's key is tried by opening a session in which nobody speaks
    begun = time.monotonic()
    async with listen(program, voice) as socket:
        first, first_at = await socket.recv(), time.monotonic() - begun
        rest = [part async for part in socket]
        lasted = time.monotonic() - begun
    assert first.startswith(TONE) if company == "openai" else first
    assert rest and first_at < lasted - 0.8  # it did not wait for the end
    session = server.all[checks]
    if company == "openai":
        assert session.start["audio"]["output"]["voice"] == "vesper" and "French" in session.start["instructions"]
        assert "this is Emma" in session.told[0]["content"]
        await until(lambda: session.closed)
        assert b"".join([first, *rest]).count(TONE) == 2 * len(session.told[0]["content"].split())
    else:
        speech = session.setup["generationConfig"]["speechConfig"]
        assert speech["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore" and speech["languageCode"] == "fr"
        assert "this is Emma" in session.instructions
        assert 0.7 < len(b"".join([first, *rest])) / 8000 < 0.9  # four words of 200 ms
    # To hear it again costs nothing. With another name it is another greeting.
    pieces, problem = await hear(program, voice)
    assert not problem and b"".join(pieces) == b"".join([first, *rest]) and len(server.all) == checks + 1
    await hear(program, voice, name="Leo")
    assert len(server.all) == checks + 2


async def test_nobody_listens_any_more(program):
    await program.ask("POST", "/api/setup/voice", {"service": "openai", "key": "voice-key"})
    async with listen(program, "marin") as socket:
        await socket.recv()
    session = program.openai.all[0]
    await until(lambda: session.closed)
    assert session.heard.count(QUIET) < 60 and not program.agent._samples


async def test_when_there_is_no_voice_to_hear(program, monkeypatch):
    assert (await hear(program, "marin")) == ([], "Choose a voice and enter its key first.")
    await program.ask("POST", "/api/setup/voice", {"service": "openai", "key": "voice-key"})
    assert (await hear(program, "Kore")) == ([], "Choose a voice from the list.")
    monkeypatch.setattr(sample, "_FIRST_WORD", 0.3)
    program.openai.mute = True
    assert (await hear(program, "marin")) == ([], "The voice did not speak. Try again.")
    program.openai.refuse = {"code": "voice_retired", "message": "This voice is gone."}
    assert "This voice is gone." in (await hear(program, "marin"))[1]
    # Another page in the same browser does not get to spend the person's money.
    with pytest.raises(websockets.InvalidStatus):
        await websockets.connect(
            f"ws://127.0.0.1:{program.port}/ws/voice-sample?voice=marin",
            origin="http://evil.example",
            additional_headers={"Cookie": "phone_agent=local-token"},
        )
    assert len(asyncio.all_tasks()) < 40
