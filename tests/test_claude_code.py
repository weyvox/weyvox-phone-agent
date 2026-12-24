"""Claude Code as the brain, against a stand-in for its program and with the real address of the tools."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx2
import pytest

from weyvox_phone_agent.brain import claude_code, mind
from weyvox_phone_agent.brain.llm import PROVIDERS
from weyvox_phone_agent.brain.tools import Tool
from weyvox_phone_agent.errors import ServiceError

from .test_calls import until
from .test_program import program  # noqa: F401

# ruff: noqa: F811 - a fixture is imported and then asked for by its name

SIGNED_IN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max", "email": "ann@example.com"}


class FakeClaude:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.command = [sys.executable, str(Path(__file__).parent / "fake_claude.py")]
        self.rules()
        self.status(SIGNED_IN)

    def rules(self, *rules: dict) -> None:
        (self.folder / "rules.json").write_text(json.dumps(rules), "utf-8")

    def status(self, answer: dict) -> None:
        (self.folder / "status.json").write_text(json.dumps(answer), "utf-8")

    def seen(self, what: str) -> list:
        file = self.folder / "seen.jsonl"
        lines = file.read_text("utf-8").splitlines() if file.exists() else []
        return [item[what] for line in lines if what in (item := json.loads(line))]


@pytest.fixture
def claude(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", str(tmp_path))
    return FakeClaude(tmp_path)


@pytest.fixture
async def with_claude(program, claude):
    """The program, set up with Claude Code instead of a key for the brain."""
    program.agent.outside.claude_code = lambda: claude.command
    await program.set_up({"provider": "claude_code"})
    return program


def talk(program, tools=(), **options) -> claude_code.ClaudeCodeTalk:
    return program.agent.new_mind().talk("Be brief.", list(tools), **{"quick": True, **options})


async def test_choosing_claude_code(program, claude, monkeypatch):
    chosen = {"provider": "claude_code", "model": "claude-sonnet-5-6"}
    program.agent.outside.claude_code = list
    assert not (await program.ask("GET", "/api/setup/claude-code"))["installed"]
    assert "not on this computer" in (await program.ask("POST", "/api/setup/brain", chosen, 400))["error"]
    program.agent.outside.claude_code = lambda: claude.command
    claude.status({"loggedIn": False, "authMethod": "none"})
    assert "claude auth login" in (await program.ask("POST", "/api/setup/brain", chosen, 400))["error"]
    claude.status(SIGNED_IN)
    found = await program.ask("GET", "/api/setup/claude-code")
    assert found == {"installed": True, "signed_in": True, "plan": "max"}  # and not whose account it is
    # The models known here and those of the plan. If it does not tell, the known ones are enough.
    ask = {"provider": "claude_code"}
    models = (await program.ask("POST", "/api/setup/brain/models", ask))["models"]
    known = PROVIDERS["claude_code"].models
    assert models == [*known, "claude-next-9"] and not claude.seen("message")
    program.agent.outside.claude_code = lambda: [sys.executable, "-c", "print('?')"]
    assert (await program.ask("POST", "/api/setup/brain/models", ask))["models"] == list(known)
    program.agent.outside.claude_code = lambda: claude.command
    # It has to answer once before it is chosen.
    claude.rules({"when": "OK", "fail": "You've hit your session limit · resets 3pm"})
    assert "resets 3pm" in (await program.ask("POST", "/api/setup/brain", chosen, 502))["error"]
    assert not (await program.ask("GET", "/api/state"))["setup"]["brain"]
    claude.rules({"when": "OK", "say": "OK"})
    monkeypatch.setenv("OPENAI_API_KEY", "voice-key")
    setup = (await program.ask("POST", "/api/setup/brain", chosen))["setup"]
    assert setup["brain"] and setup["brain_settings"] == {**chosen, "plan": "max"}
    options = claude.seen("options")[-1]
    assert options[options.index("--model") + 1] == "claude-sonnet-5-6"
    assert claude.seen("keys")[-1] == []  # the keys of this program stay with it
    bad = {**chosen, "model": "--dangerous"}
    assert "not the name" in (await program.ask("POST", "/api/setup/brain", bad, 502))["error"]


async def test_a_conversation_with_tools(with_claude, claude):
    asked, at_once = [], 0

    async def look(question: str) -> str:
        nonlocal at_once
        at_once += 1
        asked.append((question, at_once))
        await asyncio.sleep(0.05)
        at_once -= 1
        return "At seven, by the window."

    tool = Tool("look", "Look something up.", look, {"question": {"type": "string"}}, ("question",))
    claude.rules(
        {"when": "table", "tool": ["look", {"question": "table"}], "say": "SAY: {result}"},
        {"when": "thanks", "say": "NOTHING"},
    )
    conversation = talk(with_claude, [tool])
    assert await conversation.turn("caller: Is there a table?") == "SAY: At seven, by the window."
    assert await conversation.turn("caller: Many thanks.") == "NOTHING"
    assert asked == [("table", 1)] and claude.seen("tools") == [["look"]]
    assert conversation.usage == mind.Usage(30, 14, 180)
    assert with_claude.agent.new_mind().cost(conversation.usage) == 0  # it is in the plan
    # One process for the whole conversation, and its system prompt is ours.
    assert claude.seen("system")[-1] == "Be brief." and claude.seen("message")[-2:] == [
        "caller: Is there a table?",
        "caller: Many thanks.",
    ]
    url = claude.seen("url")[0]
    ended = len(claude.seen("ended"))
    await conversation.close()
    assert len(claude.seen("ended")) == ended + 1
    async with httpx2.AsyncClient() as stranger:
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert (await stranger.post(url, json=listing)).status_code == 404  # the address ended with the conversation
        page = {"Origin": with_claude.origin}
        assert (await stranger.post(url, json=listing, headers=page)).status_code == 401


async def test_after_a_failure_a_new_process_knows_what_was_said(with_claude, claude, monkeypatch):
    monkeypatch.setattr(claude_code, "QUICK_LIMIT", 0.5)
    monkeypatch.setattr(claude_code, "_START_LIMIT", 8.0)
    claude.rules(
        {"when": "Is it raining?", "say": "SAY: It was dry when we spoke."},
        {"when": "limit", "fail": "You've hit your weekly limit"},
        {"when": "sign", "fail": "Not logged in · Please run /login"},
        {"when": "crash", "stop": "error: unknown option"},
        {"when": "slow", "wait": 5},
        {"when": "Hello", "say": "SAY: Good morning."},
    )
    conversation = talk(with_claude, history=[{"role": "user", "text": "Earlier words."}])
    assert await conversation.turn("Hello") == "SAY: Good morning."
    for text, problem in (
        ("slow", "in time"),  # only the first answer of a process gets more time
        ("limit", "weekly limit"),
        ("sign", "claude auth login"),
        ("crash", "unknown option"),
    ):
        with pytest.raises(ServiceError, match=problem):
            await conversation.turn(text)
    assert await conversation.turn("Is it raining?") == "SAY: It was dry when we spoke."
    told = claude.seen("message")[-1]
    assert told.endswith("Now:\nIs it raining?")
    for words in ("To you: Earlier words.", "To you: Hello", "You: SAY: Good morning.", "You: (no answer"):
        assert words in told
    await conversation.close()


async def test_a_call_and_the_chat_with_claude_code(with_claude, claude, phone):
    claude.rules(
        {"when": "What did", "tool": ["list_calls", {}], "say": "Ann called about a table."},
        {"when": "<transcript>", "say": "TITLE: A table\nSUMMARY: Ann wants a table.\nTODO: none"},
        {
            "when": "table",
            "tool": ["take_message", {"message": "Ann wants a table on Friday."}],
            "say": "SAY: I have passed that on.",
        },
    )
    signal = with_claude.services.telnyx.ring_agent(phone)
    session = await with_claude.openai.session()
    await with_claude.services.telnyx.picked_up(signal, phone)
    line = asyncio.create_task(phone.say([b"\xff" * 160] * 2000))
    await until(lambda: with_claude.agent.call and with_claude.agent.call.state == "talking")
    await session.caller_says("I would like a table on Friday.", task=True)
    await until(lambda: any(item["content"] == "I have passed that on." for item in session.told), 15)
    await with_claude.ask("POST", "/api/hang-up", {})
    await until(lambda: any((item["card"] or {}).get("title") for item in with_claude.agent.store.chat()), 15)
    line.cancel()
    call = with_claude.agent.store.calls()[0]
    assert (call["title"], call["messages"]) == ("A table", ["Ann wants a table on Friday."])
    assert call["cost"] is not None  # the voice; the model is in the plan
    await with_claude.ask("POST", "/api/chat", {"text": "What did Ann want?"})
    await until(lambda: with_claude.agent.store.chat()[-1]["text"] == "Ann called about a table.", 15)
    # Each conversation has ended its process and closed its address.
    await until(lambda: len(claude.seen("ended")) == len(claude.seen("options")))
    assert with_claude.agent.toolbox._open == {}


def test_finding_the_program(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code.shutil, "which", lambda _: None)
    monkeypatch.setattr(claude_code.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    isfile = claude_code.os.path.isfile
    monkeypatch.setattr(
        claude_code.os.path, "isfile", lambda place: str(place).startswith(str(tmp_path)) and isfile(place)
    )
    assert claude_code.find() == []
    script = tmp_path / "roaming" / "npm" / "claude.cmd"
    script.parent.mkdir(parents=True)
    script.touch()
    assert claude_code.find() == [str(script)]
    behind = script.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    behind.parent.mkdir(parents=True)
    behind.touch()
    assert claude_code.find() == [str(behind)]
