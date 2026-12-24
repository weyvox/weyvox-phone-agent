"""The small parts: the models' formats, keys, numbers, the store, and starting the program."""

from __future__ import annotations

import ctypes
import json
import math
import os
import socket
import stat
import subprocess
import sys
import time
from array import array

import httpx2
import pytest

from weyvox_phone_agent.awake import Awake
from weyvox_phone_agent.brain import llm as models
from weyvox_phone_agent.brain.llm import PRICES, PROVIDERS, Llm, Usage, thinkers
from weyvox_phone_agent.brain.tools import Tool
from weyvox_phone_agent.countries import COUNTRIES, LANGUAGES, country_of, find_language, language_of
from weyvox_phone_agent.errors import ServiceError
from weyvox_phone_agent.keys import KeyStore
from weyvox_phone_agent.line.g711 import PCMA, PCMU, Narrowing
from weyvox_phone_agent.numbers import NumberError, normalize
from weyvox_phone_agent.profile import Profile
from weyvox_phone_agent.store import Store
from weyvox_phone_agent.voice.google import price


async def _nothing() -> str:
    return ""


LOOK = Tool("look", "Look something up.", _nothing, {"question": {"type": "string"}}, ("question",))


@pytest.fixture(autouse=True)
def nothing_known_about_the_models():
    models._REFUSED.clear()


def service(*answers):
    """An HTTP client that gives these answers in turn, and the requests it got."""
    left, seen = list(answers), []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        status, body = left.pop(0) if len(left) > 1 else left[0]
        return httpx2.Response(status, json=body)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handle)), seen


async def test_the_openai_format():
    """Its models think and use tools in the format of the Responses API; most take tools in no other."""
    call = {"type": "function_call", "id": "f1", "call_id": "c1", "name": "look", "arguments": '{"question": "x"}'}
    thought = {"type": "reasoning", "id": "r1", "summary": [], "encrypted_content": "sealed"}
    said = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": " Found it. "}]}
    usage = {"input_tokens": 100, "output_tokens": 10, "input_tokens_details": {"cached_tokens": 60}}
    refused = {"code": "unsupported_value", "message": "Unsupported value: 'none' is not supported with this model."}
    http, seen = service(
        (400, {"error": refused}),
        (200, {"status": "completed", "output": [thought, call], "usage": usage}),
        (200, {"status": "completed", "output": [said], "usage": usage}),
    )
    messages = [{"role": "user", "text": "Hello"}]
    reply = await Llm("openai", "k", http=http).reply(
        "Be kind.", messages, [LOOK], quick=True, max_tokens=50, timeout=5
    )
    assert (reply.calls[0].name, reply.calls[0].arguments) == ("look", {"question": "x"})
    assert reply.usage == Usage(40, 10, 60)
    messages += [reply.message(), {"role": "tool", "call": reply.calls[0], "text": "y"}]
    # The next call knows already what this model refused.
    reply = await Llm("openai", "k", http=http).reply(
        "Be kind.", messages, [LOOK], quick=True, max_tokens=50, timeout=5
    )
    assert reply.text == "Found it." and not reply.calls
    first, second, third = (json.loads(request.content) for request in seen)
    assert [body["reasoning"]["effort"] for body in (first, second, third)] == ["none", "minimal", "minimal"]
    assert third["instructions"] == "Be kind." and third["store"] is False
    result = {"type": "function_call_output", "call_id": "c1", "output": "y"}
    assert third["input"] == [{"role": "user", "content": "Hello"}, thought, call, result]
    assert third["tools"][0]["name"] == "look" and third["tools"][0]["strict"] is False
    assert str(seen[0].url) == "https://api.openai.com/v1/responses"
    assert seen[0].headers["authorization"] == "Bearer k"
    http, _ = service((200, {"status": "failed", "error": {"code": "server_error", "message": "It broke."}}))
    with pytest.raises(ServiceError, match="It broke"):
        await Llm("openai", "k", http=http).reply("", messages[:1], [], quick=True, max_tokens=50, timeout=5)


async def test_the_format_of_everybody_else():
    message = {
        "content": None,
        "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "look", "arguments": '{"question": "x"}'}}
        ],
    }
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 60}}
    http, seen = service(
        (400, {"error": {"message": "Unsupported value: 'none' for reasoning_effort"}}),
        (200, {"choices": [{"message": message}], "usage": usage}),
        (200, {"choices": [{"message": {"content": " Found it. "}}], "usage": usage}),
    )
    llm = Llm("google", "k", http=http)
    messages = [{"role": "user", "text": "Hello"}]
    reply = await llm.reply("Be kind.", messages, [LOOK], quick=True, max_tokens=50, timeout=5)
    assert (reply.calls[0].name, reply.calls[0].arguments) == ("look", {"question": "x"})
    assert reply.usage == Usage(40, 10, 60)
    messages += [reply.message(), {"role": "tool", "call": reply.calls[0], "text": "y"}]
    assert (await llm.reply("Be kind.", messages, [LOOK], quick=True, max_tokens=50, timeout=5)).text == "Found it."
    first, second, third = (json.loads(request.content) for request in seen)
    # The setting the model refused is not tried again.
    assert [body["reasoning_effort"] for body in (first, second, third)] == ["none", "minimal", "minimal"]
    assert third["messages"][2]["tool_calls"] == message["tool_calls"]
    assert third["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "y"}
    assert str(seen[0].url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


def test_the_models_to_choose_from():
    """All that can think, the known ones first. Not those that draw or listen, and none twice."""
    names = ["whisper-1", "gpt-7-nova", "gpt-6-luna-2026-09-01", "gpt-6-luna", "gpt-image-3", "gpt-5.5", "gpt-live-1.1"]
    assert thinkers(PROVIDERS["openai"], names) == ["gpt-6-luna", "gpt-5.5", "gpt-7-nova"]
    names = ["gemini-embedding-2", "gemma-4", "gemini-helium", "gemini-3-pro-image", "veo-4"]
    assert thinkers(PROVIDERS["google"], names) == ["gemini-helium", "gemma-4"]
    assert thinkers(PROVIDERS["anthropic"], ["claude-haiku-4-5-20251001"]) == ["claude-haiku-4-5"]
    assert thinkers(PROVIDERS["other"], ["whisper-large", "fast"]) == ["fast", "whisper-large"]  # a stranger's names
    for provider in PROVIDERS.values():
        assert thinkers(provider, list(provider.models)) == list(provider.models)
        assert not set(provider.models) - set(PRICES), "without its price a call would show no cost"


async def test_a_busy_service_is_asked_once_more(monkeypatch):
    monkeypatch.setattr("weyvox_phone_agent.brain.llm.RETRY_AFTER", 0)
    good = {"content": [{"type": "text", "text": "Yes."}], "usage": {}}
    http, seen = service((529, {"error": {"message": "Overloaded"}}), (200, good))
    reply = await Llm("anthropic", "k", http=http).reply(
        "", [{"role": "user", "text": "?"}], [], quick=True, max_tokens=9, timeout=5
    )
    assert reply.text == "Yes." and len(seen) == 2
    http, seen = service((401, {"error": {"message": "invalid x-api-key sk-ant-123"}}))
    with pytest.raises(ServiceError, match="did not accept the key"):
        await Llm("anthropic", "k", http=http).reply(
            "", [{"role": "user", "text": "?"}], [], quick=True, max_tokens=9, timeout=5
        )
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("typed", "number"),
    [
        ("+33 6 39 98 12 34", "+33639981234"),
        ("0044 (20) 7946-0000", "+442079460000"),
        ("+1.555.010.0123", "+15550100123"),
    ],
)
def test_numbers_as_people_type_them(typed, number):
    assert normalize(typed) == number


@pytest.mark.parametrize(
    "typed", ["", "112", "+911", "+44 999", "0639981234", "+0123456789", "+1555CALLNOW", "+1234567890123456"]
)
def test_what_is_not_dialled(typed):
    with pytest.raises(NumberError):
        normalize(typed)


def test_the_language_of_a_number():
    """Of the greeting: the country decides, unless somebody named another one."""
    numbers = ["+380441234567", "+33639981234", "+5511912345678", "+14165550123", "+14185550123", "+999123", ""]
    assert [language_of(number) for number in numbers] == ["uk", "fr", "pt-BR", "en", "fr", "", ""]
    assert not {language for *_, language in COUNTRIES} - set(LANGUAGES)
    told = ["pl", "pl-PL", "Polish", "en-CA", "pt", "zh_Hans", "Cantonese", "Klingon", ""]
    assert [find_language(name) for name in told] == ["pl", "pl", "pl", "en", "pt-BR", "zh-Hans", "zh-Hant", "", ""]


def test_the_country_of_a_number():
    found = [
        country_of(number)
        for number in ("+33639981234", "+15550100123", "+380441234567", "+17875550100", "+99912345678")
    ]
    assert found == ["FR", "US", "UA", "PR", ""] or found == ["FR", "US", "UA", "PR", None]


def test_keys_in_a_file(tmp_path, monkeypatch):
    keys = KeyStore(tmp_path, use_system=False)
    assert keys.place == "file" and keys.get("openai") == ""
    keys.set("openai", "one")
    keys.set("telnyx", "two")
    keys.set("telnyx", "")
    again = KeyStore(tmp_path, use_system=False)
    assert (again.get("openai"), again.get("telnyx")) == ("one", "")
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(tmp_path / "keys.json").st_mode) == 0o600
    monkeypatch.setenv("OPENAI_API_KEY", "from outside")
    assert again.get("openai") == "from outside"
    assert "from outside" not in (tmp_path / "keys.json").read_text()


def test_a_call_cut_off_by_closing_the_program(tmp_path):
    store = Store(tmp_path / "a.db")
    call_id = store.new_call(False, "+15550100123", "Ann", "Ask")
    store.set_line(call_id, 0, {"who": "agent", "text": "100% sure", "at": 1.0})
    store.close()
    store = Store(tmp_path / "a.db")
    store.end_open_calls("The program was closed.")
    assert (store.call(call_id)["ending"], store.call(call_id)["detail"]) == ("failed", "The program was closed.")
    assert [call["id"] for call in store.calls(query="100%")] == [call_id]
    assert store.calls(query="100_") == []
    store.delete_all_calls()
    store.close()
    assert b"100% sure" not in (tmp_path / "a.db").read_bytes()


@pytest.mark.parametrize("wrong", [{"voice": "nobody"}, {"name": "x" * 61}, {"answer_after": 7}, {"answer_after": "x"}])
def test_settings_are_checked(wrong):
    with pytest.raises(ValueError):
        Profile().changed(wrong)


@pytest.mark.parametrize("codec", [PCMU, PCMA])
def test_sound_for_the_phone_line(codec):
    """A voice passes as it is, what the line cannot carry is left out, and the pieces it comes in make no difference."""

    def loudness(tone: int) -> float:
        samples = array("h", (int(10000 * math.sin(math.tau * tone * i / 24000)) for i in range(12000)))
        whole = Narrowing(codec).feed(samples.tobytes())
        narrowing, pcm = Narrowing(codec), samples.tobytes()
        assert b"".join(narrowing.feed(pcm[i : i + 777]) for i in range(0, len(pcm), 777)) == whole
        assert abs(len(whole) - 4000) <= 1
        return codec.loudness(whole[320:480])

    voice = loudness(700)
    assert 5000 < voice < 8000
    assert loudness(6000) < voice / 200


def test_what_a_turn_of_google_costs():
    text, audio = ({"modality": kind, "tokenCount": 1_000_000} for kind in ("TEXT", "AUDIO"))
    new = {"promptTokenCount": 2_000_000, "promptTokensDetails": [text, audio]}
    assert price(new) == pytest.approx(0.75 + 3.00)
    assert price({**new, "cachedContentTokenCount": 2_000_000}) == pytest.approx(0.0375 + 0.15)
    assert price({"responseTokensDetails": [text, audio]}) == pytest.approx(4.50 + 12.00)
    assert price({}) == 0


def test_starting_the_program(tmp_path):
    """The real command: it starts, answers only with the link, and a second start finds the first."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = {**os.environ, "PHONE_AGENT_HOME": str(tmp_path), "PHONE_AGENT_KEYS": "file", "PYTHONUNBUFFERED": "1"}
    command = [sys.executable, "-m", "weyvox_phone_agent", "--no-browser", "--port", str(port)]
    program = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        address = f"http://localhost:{port}"
        until = time.monotonic() + 20
        while True:
            try:
                assert httpx2.get(address + "/health").json()["program"] == "weyvox-phone-agent"
                break
            except httpx2.HTTPError:
                assert time.monotonic() < until and program.poll() is None
                time.sleep(0.1)
        link = json.loads((tmp_path / "local.json").read_text())["link"]
        with httpx2.Client() as browser:
            assert browser.get(address + "/").status_code == 401
            assert browser.get(link).status_code == 200
            state = browser.get(address + "/api/state").json()
            assert not state["setup"]["line"]
        second = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=20)
        assert second.returncode == 0 and link in second.stdout
        with socket.socket() as outside:  # nothing listens for the network, only for this computer
            outside.settimeout(1)
            address = socket.gethostbyname(socket.gethostname())
            assert address.startswith("127.") or outside.connect_ex((address, port)) != 0
    finally:
        program.terminate()
        program.wait(10)
    assert link in program.stdout.read()


def test_the_computer_stays_awake_during_a_call():
    awake = Awake()
    awake.on()
    awake.on()
    if sys.platform == "win32":  # the answer is the state before
        assert ctypes.windll.kernel32.SetThreadExecutionState(0x80000001) & 0xFFFFFFFF == 0x80000001
    holder = awake._holder
    awake.off()
    awake.off()
    if sys.platform == "win32":
        assert ctypes.windll.kernel32.SetThreadExecutionState(0x80000000) & 0xFFFFFFFF == 0x80000000
    assert holder is None or holder.returncode is not None
