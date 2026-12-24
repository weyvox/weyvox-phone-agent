"""The program behind its web interface: setting up, chat, calls, connections, and who is let in."""

from __future__ import annotations

import asyncio
import json
import sys

import httpx2
import pytest
import uvicorn
import websockets

from weyvox_phone_agent.agent import Outside, PhoneAgent
from weyvox_phone_agent.brain.prompts import Occasion, voice_instructions
from weyvox_phone_agent.keys import KeyStore
from weyvox_phone_agent.store import Store
from weyvox_phone_agent.web.server import create_app

from .fake_ai import TONE, FakeBrain, FakeGoogle, FakeOpenAI, tool
from .test_calls import QUICK, until

TOKEN = "local-token"


class FakeServices(FakeBrain):
    """The brain, the list of models of OpenAI and the account at Telnyx, behind one HTTP client."""

    def __init__(self, telnyx) -> None:
        super().__init__()
        self.telnyx = telnyx
        self.account: list[tuple[str, str, dict]] = []
        self.sign_in: dict = {}
        self.number_fails = False
        self.numbers = {"n1": "+15550100999", "n2": "+15550100998"}
        self.places = {"n1": "old-1", "n2": "old-2"}  # which connection each number points at
        self.credit = "12.30"
        # What the search for American numbers finds: the number, and its price at once and a month.
        self.offers = [("+13125550140", "40.00", "1.00"), ("+13125550142", "1.00", "1.00")]
        self.order: tuple[int, dict] = (200, {"data": {"status": "pending"}})
        self.looks_until_active = 2
        self.only_profile: dict = {}  # the one profile of a trial account

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.openai.com":
            if request.headers["authorization"] != "Bearer voice-key":
                return httpx2.Response(401, json={"error": {"code": "invalid_api_key", "message": "Incorrect API key"}})
            if request.method == "GET":
                return httpx2.Response(200, json={"data": [{"id": "gpt-live-1.1"}, {"id": "gpt-6-luna"}]})
            body = json.loads(request.content)
            if body["model"] != "gpt-6-luna":
                return httpx2.Response(404, json={"error": {"code": "model_not_found", "message": "No such model"}})
            said = {"type": "message", "content": [{"type": "output_text", "text": "OK"}]}
            return httpx2.Response(200, json={"status": "completed", "output": [said]})
        if request.url.host != "api.telnyx.com":
            return super()._handle(request)
        assert request.headers["authorization"] == "Bearer telnyx-key"
        path, body = request.url.path, json.loads(request.content or b"{}")
        self.account.append((request.method, path, body))
        if path == "/v2/balance":
            return httpx2.Response(200, json={"data": {"available_credit": self.credit, "currency": "USD"}})
        if path == "/v2/phone_numbers":
            self.looks_until_active -= "new" in self.numbers
            numbers = [
                {
                    "id": number_id,
                    "phone_number": number,
                    "status": "active" if number_id != "new" or self.looks_until_active <= 0 else "purchase-pending",
                    "connection_id": self.places[number_id],
                    "connection_name": "Old system",
                }
                for number_id, number in self.numbers.items()
            ]
            return httpx2.Response(200, json={"data": numbers, "meta": {"total_pages": 1}})
        if path == "/v2/available_phone_numbers":
            assert request.url.params["filter[country_code]"] == "US"
            offers = [
                {"phone_number": number, "cost_information": {"upfront_cost": once, "monthly_cost": monthly}}
                for number, once, monthly in self.offers
            ]
            return httpx2.Response(200, json={"data": offers})
        if path == "/v2/number_orders":
            if self.order[0] == 200 and self.order[1]["data"]["status"] == "pending":
                self.numbers["new"] = body["phone_numbers"][0]["phone_number"]
                self.places["new"] = body["connection_id"]
            return httpx2.Response(self.order[0], json=self.order[1])
        if path == "/v2/credential_connections":
            self.sign_in = body
            return httpx2.Response(200, json={"data": {"id": "c1"}})
        if path == "/v2/outbound_voice_profiles" and self.only_profile:
            if request.method == "GET":
                return httpx2.Response(200, json={"data": [self.only_profile]})
            return httpx2.Response(403, json={"errors": [{"code": "10038", "title": "Limit", "detail": "Only one."}]})
        if path == "/v2/outbound_voice_profiles":
            return httpx2.Response(200, json={"data": {"id": "p1"}})
        if self.number_fails and request.method == "PATCH":
            return httpx2.Response(
                422, json={"errors": [{"code": "10015", "title": "Bad", "detail": "The number is locked."}]}
            )
        if path.startswith("/v2/phone_numbers/"):
            self.places[path.rsplit("/", 1)[1]] = body["connection_id"]
        return httpx2.Response(200, json={"data": {}})


class Program:
    def __init__(
        self, agent: PhoneAgent, port: int, services: FakeServices, openai: FakeOpenAI, google: FakeGoogle
    ) -> None:
        self.agent, self.port, self.services, self.openai, self.google = agent, port, services, openai, google
        self.origin = f"http://127.0.0.1:{port}"
        self.http = httpx2.AsyncClient(
            base_url=self.origin, headers={"Origin": self.origin}, cookies={"phone_agent": TOKEN}, timeout=20
        )

    async def ask(self, method: str, path: str, body: dict | None = None, status: int = 200) -> dict:
        response = await self.http.request(method, path, json=body)
        assert response.status_code == status, response.text
        return response.json()

    async def set_up(self, brain: dict | None = None) -> None:
        found = await self.ask("POST", "/api/setup/telnyx", {"key": "telnyx-key"})
        assert found["numbers"][0]["country"] == "US"
        await self.ask("POST", "/api/setup/line", {"number_id": "n1", "countries": ["US"], "daily_limit": 5})
        await self.ask("POST", "/api/setup/voice", {"service": "openai", "key": "voice-key"})
        await self.ask("POST", "/api/setup/brain", brain or {"provider": "anthropic", "key": "brain-key"})
        await self.ask("POST", "/api/profile", {"name": "Emma", "voice": "marin"})
        await until(lambda: self.agent.line_online)

    def socket(self, path: str):
        return websockets.connect(
            f"ws://127.0.0.1:{self.port}{path}",
            origin=self.origin,
            additional_headers={"Cookie": f"phone_agent={TOKEN}"},
        )


@pytest.fixture
async def program(telnyx, tls, tmp_path):
    from . import fake_telnyx

    openai, google = FakeOpenAI(), FakeGoogle()
    await openai.start()
    await google.start()
    services = FakeServices(telnyx)
    outside = Outside(
        {"openai": openai.service, "google": google.service},
        http=services.client,
        line={
            "username": fake_telnyx.USERNAME,
            "password": fake_telnyx.PASSWORD,
            "domain": "127.0.0.1",
            "port": telnyx.port,
            "stun": ("127.0.0.1", telnyx.stun_port),
            "tls": tls[1],
        },
        activation=(0.3, 0.02),
        timing=QUICK,
    )
    agent = PhoneAgent(Store(tmp_path / "test.db"), KeyStore(tmp_path, use_system=False), outside)
    config = uvicorn.Config(None, host="127.0.0.1", port=0, log_level="warning", ws="websockets-sansio")
    server = uvicorn.Server(config)
    sockets = [config.bind_socket()]
    port = sockets[0].getsockname()[1]
    config.app = create_app(agent, TOKEN, {f"127.0.0.1:{port}"})
    await agent.start(f"http://127.0.0.1:{port}")
    running = asyncio.create_task(server.serve(sockets))
    await until(lambda: server.started)
    program = Program(agent, port, services, openai, google)
    yield program
    await program.http.aclose()
    await agent.stop()
    server.should_exit = True
    await asyncio.wait_for(running, 10)
    await openai.stop()
    await google.stop()


async def test_only_the_programs_own_page_is_let_in(program):
    async with httpx2.AsyncClient(base_url=program.origin) as stranger:
        cookie = {"Cookie": f"phone_agent={TOKEN}"}
        assert (await stranger.get("/api/state")).status_code == 401
        assert (await stranger.get("/")).status_code == 401
        assert (await stranger.get("/api/state", headers={"Cookie": "phone_agent=wrong"})).status_code == 401
        # A foreign name that points to this computer (DNS rebinding).
        assert (await stranger.get("/api/state", headers={**cookie, "Host": "evil.example"})).status_code == 421
        # A page of another site, even in a browser that has the cookie.
        foreign = {**cookie, "Origin": "https://evil.example"}
        assert (await stranger.post("/api/hang-up", headers=foreign)).status_code == 403
        assert (await stranger.post("/api/hang-up", headers=cookie)).status_code == 403
        with pytest.raises(websockets.InvalidStatus):
            await websockets.connect(
                f"ws://127.0.0.1:{program.port}/ws/events", origin="https://evil.example", additional_headers=cookie
            )
        # The link from the program's window.
        assert (await stranger.get("/open?token=wrong")).status_code == 401
        opened = await stranger.get(f"/open?token={TOKEN}")
        assert "HttpOnly" in opened.headers["set-cookie"] and "SameSite=strict" in opened.headers["set-cookie"]
        page = await stranger.get("/", headers=cookie)
        assert page.status_code == 200
        assert "default-src 'none'" in page.headers["content-security-policy"]
        # Another program on this computer, with the token from the private file.
        assert (await stranger.get("/api/state", headers={"Authorization": f"Bearer {TOKEN}"})).status_code == 200


async def test_the_language_of_the_program(program, phone):
    browser = {"Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"}
    async with httpx2.AsyncClient(base_url=program.origin, headers=browser) as stranger:
        locked = await stranger.get("/")
        assert locked.status_code == 401 and '<html lang="en">' in locked.text  # a stranger changes nothing
    page = await program.http.get("/", headers=browser)
    assert '<html lang="uk">' in page.text and "{{" not in page.text
    assert (await program.http.get("/static/locales/uk.json")).json()["Calls"] == "Дзвінки"
    refused = await program.ask("POST", "/api/setup/voice", {"service": "openai", "key": "wrong"}, status=502)
    assert refused["error"].startswith("OpenAI: ключ не прийнято.")
    await program.set_up()
    # Another browser of the same person does not change the choice.
    await program.http.get("/", headers={"Accept-Language": "fr"})
    assert program.agent.language == "uk"
    await program.ask("POST", "/api/options", {"language": "de"})
    state = await program.ask("GET", "/api/state")
    assert not state["setup"]["calls_without_asking"]
    assert '<html lang="de">' in (await program.http.get("/")).text
    answer = await program.ask("POST", "/api/options", {"language": "xx"}, status=400)
    assert answer["error"] == "Wählen Sie eine Sprache aus der Liste."
    # The note about a call is in the language of the page. The agent greets in the one of the country of the number.
    signal = program.services.telnyx.ring_agent(phone)
    session = await program.openai.session()
    await program.services.telnyx.picked_up(signal, phone)
    line = asyncio.create_task(phone.say([TONE] * 2000))
    await until(lambda: session.told)
    assert "Greet in American English" in session.start["instructions"]
    assert "in American English" in session.told[0]["content"]
    await session.caller_says("Доброго дня")
    program.services.telnyx.request("BYE", signal)
    await until(lambda: any("TITLE:" in body["system"] for body in program.services.requests))
    note = next(body["system"] for body in program.services.requests if "TITLE:" in body["system"])
    assert "Write in German" in note
    line.cancel()


async def test_setting_up_the_line(program):
    await program.set_up()
    made = {(method, path): body for method, path, body in program.services.account}
    limits = made["POST", "/v2/outbound_voice_profiles"]
    assert limits["whitelisted_destinations"] == ["US"]
    assert (limits["daily_spend_limit"], limits["daily_spend_limit_enabled"]) == ("5.00", True)
    connection = made["POST", "/v2/credential_connections"]
    assert connection["encrypted_media"] == "SRTP" and connection["sip_uri_calling_preference"] == "disabled"
    assert 4 <= len(connection["user_name"]) <= 32 and connection["user_name"].isalnum()
    assert made["PATCH", "/v2/phone_numbers/n1"] == {"connection_id": "c1"}
    state = await program.ask("GET", "/api/state")
    assert state["setup"]["line"] and state["setup"]["voice"] and state["setup"]["brain"] and state["setup"]["agent"]
    assert state["line"] == {"online": True, "problem": "", "number": "+15550100999"}
    # No key and no password ever goes to the browser.
    text = json.dumps(state)
    for secret in ("telnyx-key", "voice-key", "brain-key", connection["password"]):
        assert secret not in text
    await program.ask("DELETE", "/api/setup/line", {})
    assert ("DELETE", "/v2/credential_connections/c1", {}) in program.services.account
    assert not program.agent.setup()["line"]


async def test_a_number_goes_back_to_what_used_it_before(program):
    await program.set_up()
    places = program.services.places
    assert places == {"n1": "c1", "n2": "old-2"}
    choice = {"countries": ["US"], "daily_limit": 5}
    await program.ask("POST", "/api/setup/line", {"number_id": "n1", **choice})  # the same number once more
    await program.ask("POST", "/api/setup/line", {"number_id": "n2", **choice})
    assert places == {"n1": "old-1", "n2": "c1"}
    await program.ask("DELETE", "/api/setup/line", {})
    assert places == {"n1": "old-1", "n2": "old-2"}


async def test_a_failed_setup_leaves_nothing_behind(program):
    program.services.number_fails = True
    await program.ask("POST", "/api/setup/telnyx", {"key": "telnyx-key"})
    answer = await program.ask(
        "POST", "/api/setup/line", {"number_id": "n1", "countries": ["US"], "daily_limit": 5}, status=502
    )
    assert "The number is locked." in answer["error"]
    deleted = {path for method, path, _ in program.services.account if method == "DELETE"}
    assert deleted == {"/v2/credential_connections/c1", "/v2/outbound_voice_profiles/p1"}
    assert not program.agent.setup()["line"]


def account_without_numbers(program) -> FakeServices:
    program.services.numbers.clear()
    program.services.places.clear()
    return program.services


async def get_number(program, status: int = 200) -> dict:
    await program.ask("POST", "/api/setup/telnyx", {"key": "telnyx-key"})
    return await program.ask("POST", "/api/setup/number", {"country": "FR"}, status=status)


def changes(services: FakeServices) -> list[tuple[str, str]]:
    return [(method, path.removeprefix("/v2/")) for method, path, _ in services.account if method != "GET"]


async def test_the_first_number_comes_by_itself(program):
    services = account_without_numbers(program)
    answer = await get_number(program)
    assert answer["first_number"] == {"number": "+13125550142", "active": True}  # not the expensive one
    assert answer["setup"]["line_settings"] == {"number": "+13125550142", "countries": ["US", "FR"], "daily_limit": 5}
    made = {(method, path): body for method, path, body in services.account}
    order = made["POST", "/v2/number_orders"]
    assert order["phone_numbers"] == [{"phone_number": "+13125550142"}] and order["connection_id"] == "c1"
    await until(lambda: program.agent.line_online)
    assert program.agent.line_settings["number_id"] == "new"
    assert program.agent.keys.get("line") == services.sign_in["password"]
    # Only the first one. The next numbers the person buys, also when the first is not there any more.
    assert (await get_number(program))["first_number"] == {"number": "", "why": "not the first"}
    await program.ask("DELETE", "/api/setup/line", {})
    account_without_numbers(program)
    assert (await get_number(program))["first_number"] == {"number": "", "why": "not the first"}
    assert changes(services).count(("POST", "number_orders")) == 1


async def test_pressing_twice_buys_one_number(program):
    services = account_without_numbers(program)
    first, second = await asyncio.gather(get_number(program), get_number(program))
    assert sorted([first["first_number"]["number"], second["first_number"]["number"]]) == ["", "+13125550142"]
    assert changes(services).count(("POST", "number_orders")) == 1


async def test_a_number_that_is_not_active_yet_is_connected_anyway(program):
    services = account_without_numbers(program)
    services.looks_until_active = 1000
    answer = await get_number(program)
    assert answer["first_number"] == {"number": "+13125550142", "active": False}
    assert answer["setup"]["line"]


async def test_no_number_is_bought_for_an_account_that_has_one(program):
    assert (await get_number(program))["first_number"] == {"number": "", "why": "not the first"}
    assert changes(program.services) == []


async def test_no_order_is_tried_when_telnyx_keeps_american_numbers_from_the_account(program):
    services = account_without_numbers(program)
    services.offers = [("+1312555xxxx", "1.00", "1.00")]
    assert (await get_number(program))["first_number"] == {"number": "", "why": "country"}
    services.offers = [("+13125550140", "40.00", "1.00")]
    assert (await get_number(program))["first_number"] == {"number": "", "why": "none"}
    services.offers, services.credit = [("+13125550142", "1.00", "1.00")], "1.99"
    answer = await get_number(program, status=400)
    assert answer["error"] == "The number costs $2.00, but the Telnyx account has 1.99 USD. Add some credit there."
    assert changes(services) == [] and not program.agent.setup()["line"]


async def test_a_refused_order_leaves_nothing_behind(program):
    services = account_without_numbers(program)
    good = services.order
    services.order = (422, {"errors": [{"code": "10015", "title": "Bad", "detail": "Verify your phone first."}]})
    answer = await get_number(program, status=502)
    assert "Verify your phone first." in answer["error"]
    assert changes(services)[-2:] == [("DELETE", "credential_connections/c1"), ("DELETE", "outbound_voice_profiles/p1")]
    assert not program.agent.setup()["line"]
    services.order = good  # nothing was bought, so it may be tried again
    assert (await get_number(program))["first_number"]["number"] == "+13125550142"


async def test_an_order_with_an_unknown_end_is_not_repeated(program):
    services = account_without_numbers(program)
    for order in ((500, {}), (200, {"data": {"status": "failure"}})):
        program.agent.store.set("first_number", {})
        services.order = order
        await get_number(program, status=502)
        assert not program.agent.setup()["line"]
        orders = changes(services).count(("POST", "number_orders"))
        assert (await get_number(program))["first_number"] == {"number": "", "why": "not the first"}
        assert changes(services).count(("POST", "number_orders")) == orders


async def test_the_only_profile_of_a_trial_account_is_borrowed(program):
    services = account_without_numbers(program)
    before = {
        "whitelisted_destinations": ["US", "CA"],
        "daily_spend_limit": "20.00",
        "daily_spend_limit_enabled": False,
        "concurrent_call_limit": None,
    }
    services.only_profile = {"id": "p9", "name": "Default", "connections_count": 0, **before}
    await get_number(program)
    bodies = {(method, path): body for method, path, body in services.account}
    assert bodies["PATCH", "/v2/outbound_voice_profiles/p9"]["whitelisted_destinations"] == ["US", "FR"]
    assert services.sign_in["outbound"] == {"outbound_voice_profile_id": "p9"}
    await program.ask("DELETE", "/api/setup/line", {})
    assert services.account[-1] == ("PATCH", "/v2/outbound_voice_profiles/p9", before)
    # One that something else uses is left alone.
    account_without_numbers(program)
    program.agent.store.set("first_number", {})
    services.only_profile["connections_count"] = 1
    seen = len(services.account)
    answer = await get_number(program, status=502)
    assert "Only one." in answer["error"]
    assert [(method, path) for method, path, _ in services.account[seen:] if method != "GET"] == [
        ("POST", "/v2/outbound_voice_profiles")
    ]


async def test_a_wrong_key_is_not_kept(program):
    answer = await program.ask("POST", "/api/setup/voice", {"service": "openai", "key": "sk-secret-wrong"}, status=502)
    assert answer["error"] == "OpenAI did not accept the key."
    assert not program.agent.setup()["voice"]


async def test_choosing_the_other_voice(program):
    await program.set_up()
    options = (await program.ask("GET", "/api/state"))["options"]["voices"]
    assert [item["id"] for item in options] == ["openai", "google"]
    assert program.agent.profile.voice == "marin"
    google = {"service": "google"}
    answer = await program.ask("POST", "/api/setup/voice", google, status=400)
    assert answer["error"] == "Enter the key."
    answer = await program.ask("POST", "/api/setup/voice", {**google, "key": "AIza-wrong"}, status=502)
    assert answer["error"] == "Google did not accept the key."
    setup = (await program.ask("GET", "/api/state"))["setup"]
    assert setup["voice_service"] == "openai" and setup["voice_keys"] == {"openai": True, "google": False}
    await program.ask("POST", "/api/setup/voice", {**google, "key": "voice-key"})
    state = await program.ask("GET", "/api/state")
    assert state["setup"]["voice_service"] == "google" and state["profile"]["voice"] == "Sulafat"
    # A speaker of the other company is refused, and the way back needs no key.
    answer = await program.ask("POST", "/api/profile", {"voice": "marin"}, status=400)
    assert answer["error"] == "This voice does not belong to Gemini Live."
    program.google.retired = "Puck"
    answer = await program.ask("POST", "/api/profile", {"voice": "Puck"}, status=502)
    assert "Voice Puck is not available" in answer["error"] and program.agent.profile.voice == "Sulafat"
    await program.ask("POST", "/api/profile", {"voice": "Kore"})
    await program.ask("POST", "/api/setup/voice", {"service": "openai"})
    state = await program.ask("GET", "/api/state")
    assert state["setup"]["voice_service"] == "openai" and state["profile"]["voice"] == "marin"


async def test_the_key_of_the_voice_is_enough_for_the_brain(program):
    await program.set_up()
    await program.ask("POST", "/api/setup/brain", {"provider": "openai", "key": ""})
    assert program.agent.setup()["brain"] and program.agent._brain_key() == "voice-key"
    models = await program.ask("POST", "/api/setup/brain/models", {"provider": "openai"})
    assert models == {"models": ["gpt-6-luna"]}
    answer = await program.ask("POST", "/api/setup/brain", {"provider": "openai", "model": "gpt-5.5"}, 400)
    assert "no access to gpt-5.5" in answer["error"]
    # Not when that company does not speak here.
    answer = await program.ask("POST", "/api/setup/brain", {"provider": "google", "key": ""}, status=400)
    assert answer["error"] == "Enter the key."


async def test_a_call_with_the_voice_of_google(program, phone):
    await program.set_up()
    await program.ask("POST", "/api/setup/voice", {"service": "google", "key": "voice-key"})
    await program.google.session()  # the one that tried the key
    signal = program.services.telnyx.ring_agent(phone)
    session = await program.google.session()
    speech = session.setup["generationConfig"]["speechConfig"]
    assert speech["voiceConfig"]["prebuiltVoiceConfig"] == {"voiceName": "Sulafat"}
    assert speech["languageCode"] == "en-US"  # as the number of the caller
    await program.services.telnyx.picked_up(signal, phone)
    await until(lambda: session.told and any(set(frame) != {0xFF} for frame in phone.heard))
    program.services.telnyx.request("BYE", signal)
    await until(lambda: program.agent.call is None)


async def test_from_the_chat_to_a_call_and_back(program, phone):
    await program.set_up()

    def think(said):
        if "Call Ann" in said and "The card is shown" not in said:
            return [tool("propose_call", number="+1 555 010 0123", task="Ask about Friday.")]
        if "The card is shown" in said:
            return "I have prepared the call."
        if "Fine with me" in said:
            return [tool("end_call")]
        return "NOTHING"

    program.services.think = think
    async with program.socket("/ws/events") as events:
        await program.ask("POST", "/api/chat", {"text": "Call Ann and ask about Friday"})
        seen = []

        async def message(kind, test=lambda data: True):
            while True:
                event = json.loads(await asyncio.wait_for(events.recv(), 8))
                seen.append(event)
                if event["type"] == kind and test(event["data"]):
                    return event["data"]

        card = await message("chat", lambda data: data["card"])
        assert card["text"] == "I have prepared the call."
        assert (card["card"]["state"], card["card"]["number"]) == ("waiting", "+15550100123")
        assert program.agent.call is None  # nothing is dialled without the person
        program.services.briefing = (
            "LANGUAGE: Polish | польською\nPURPOSE: Ask about Friday evening, in Polish.\nEARLIER: none"
        )
        await program.ask("POST", f"/api/chat/{card['id']}/approve", {"task": "Запитай польською про вечір п'ятниці."})
        invite = await asyncio.wait_for(program.agent.line and phone_rings(program), 5)
        program.services.telnyx.respond(invite, 180, "Ringing")
        session = await program.openai.session()
        # The voice gets the purpose in English, or it would fall into the language of the owner.
        assert "Запитай польською про вечір" in program.services.briefed[-1]
        assert "Ask about Friday evening, in Polish." in session.start["instructions"]
        assert "Greet in Polish" in session.start["instructions"] and "Запитай" not in session.start["instructions"]
        phone.connect(invite.body)
        program.services.telnyx.respond(invite, 200, "OK", ["Contact: <sip:gw@192.0.2.10>"], phone.description("0 101"))
        line = asyncio.create_task(phone.say([b"\xff" * 160] * 1000))
        await until(lambda: phone.heard.count(TONE) > 5)
        await asyncio.sleep(1.5)
        # A second call at the same time is refused.
        answer = await program.ask("POST", "/api/calls", {"number": "+15550100124", "task": "x"}, status=400)
        assert "one call at a time" in answer["error"]
        await session.caller_says("Fine with me", answer="Great, goodbye!")
        result = await message("chat", lambda data: data["card"] and data["card"]["type"] == "call_result")
        line.cancel()
    assert result["card"]["summary"] == "Ann asked for a table on Friday."
    assert result["card"]["ending"] == "agent_hung_up"
    words = [event["data"] for event in seen if event["type"] == "words"]
    assert any(item["who"] == "caller" and item["text"] == "Fine with me" for item in words)
    saved = await program.ask("GET", f"/api/calls/{result['card']['call_id']}")
    assert [line["text"] for line in saved["lines"] if line["who"] == "caller"] == ["Fine with me"]
    assert saved["cost"] > 0
    found = await program.ask("GET", "/api/calls?q=fine with")
    assert len(found["calls"]) == 1
    # The next question to the agent includes what happened.
    program.services.think = lambda said: "She agreed." if "Ann asked for a table" in said else "?"
    await program.ask("POST", "/api/chat", {"text": "What did she say?"})
    await until(lambda: program.agent.store.chat()[-1]["text"] == "She agreed.")
    await program.ask("DELETE", "/api/calls")
    assert (await program.ask("GET", "/api/calls"))["calls"] == []


async def phone_rings(program):
    return await program.services.telnyx.calls.get()


@pytest.mark.parametrize(
    ("number", "words"),
    [
        ("0639981234", "with + and the country code"),
        ("+112", "Short and emergency numbers"),
        ("+33639981234", "in a country the agent may not call"),
        ("+1555call", "does not look like"),
    ],
)
async def test_numbers_that_are_not_dialled(program, number, words):
    if "country the agent" in words:
        await program.set_up()
    else:
        program.agent.keys.set("openai", "x")
        program.agent.keys.set("brain", "x")
        program.agent.store.set("brain", {"provider": "anthropic", "model": "m"})
    answer = await program.ask("POST", "/api/calls", {"number": number, "task": "Say hello"}, status=400)
    assert words in answer["error"]
    assert program.agent.call is None


async def test_your_own_model(program):
    asked, before = [], program.services._handle

    def handle(request: httpx2.Request) -> httpx2.Response:
        if not request.url.host.endswith("own.example"):
            return before(request)
        body = json.loads(request.content or b"{}")
        key = request.headers["authorization"].removeprefix("Bearer ")
        asked.append((request.url.host, request.url.path, key, body.get("model")))
        if key != "own-key":
            return httpx2.Response(401, json={"error": {"message": "Unknown key"}})
        if request.method == "GET":
            return httpx2.Response(200, json={"data": [{"id": "large"}, {"id": "fast"}]})
        if body["model"] != "fast":
            return httpx2.Response(404, json={"error": {"message": "No such model"}})
        return httpx2.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    program.services._handle = handle
    own = {"provider": "other", "base_url": "https://own.example/v1", "key": "own-key"}
    assert (await program.ask("POST", "/api/setup/brain/models", own))["models"] == ["fast", "large"]
    assert (
        "http://"
        in (await program.ask("POST", "/api/setup/brain", {**own, "base_url": "http://own.example"}, 400))["error"]
    )
    assert "name of the model" in (await program.ask("POST", "/api/setup/brain", own, 400))["error"]
    # It is stored once it has answered.
    for wrong, problem in (({"key": "x", "model": "fast"}, "did not accept"), ({"model": "slow"}, "No such model")):
        assert problem in (await program.ask("POST", "/api/setup/brain", {**own, **wrong}, 502))["error"]
    assert not (await program.ask("GET", "/api/state"))["setup"]["brain"]
    setup = (await program.ask("POST", "/api/setup/brain", {**own, "model": "fast"}))["setup"]
    assert setup["brain"] and setup["brain_settings"]["model"] == "fast"
    # The stored key goes to the address it was entered for and to no other.
    keyless = {**own, "key": "", "model": "fast", "base_url": "https://own.example/v1/"}
    await program.ask("POST", "/api/setup/brain", keyless)
    assert asked[-1] == ("own.example", "/v1/chat/completions", "own-key", "fast")
    await program.ask("POST", "/api/setup/brain", {**keyless, "base_url": "https://not-own.example/v1"}, 502)
    assert asked[-1][2] == "none"


async def test_a_message_sent_during_an_answer_gets_its_own(program):
    await program.set_up()
    before = program.agent.outside.http

    class Slow(httpx2.AsyncClient):
        async def request(self, *arguments, **options):
            await asyncio.sleep(0.2)
            return await before().request(*arguments, **options)

    program.agent.outside.http = Slow
    program.services.think = lambda said: f"You wrote: {said[-7:].strip()}"
    await program.ask("POST", "/api/chat", {"text": "First."})
    await until(lambda: program.agent.chat.thinking)
    await program.ask("POST", "/api/chat", {"text": "Second."})
    await until(lambda: [item["role"] for item in program.agent.store.chat()].count("agent") == 2)
    said = [item["text"] for item in program.agent.store.chat()]
    assert said == ["First.", "Second.", "You wrote: First.", "You wrote: Second."]
    assert program.services.requests[-1]["messages"][-1]["role"] == "user"


async def test_a_new_brain_goes_on_where_the_last_one_was(program):
    await program.set_up()
    program.services.think = lambda said: "Noted."
    await program.ask("POST", "/api/chat", {"text": "The meeting is at three."})
    await until(lambda: len(program.agent.store.chat()) == 2)
    program.agent.set_profile({"knowledge": "Open from 9 to 18."})
    await program.ask("POST", "/api/setup/brain", {"provider": "google", "key": "brain-key", "model": "gemini-helium"})
    await program.ask("POST", "/api/chat", {"text": "When is it?"})
    await until(lambda: len(program.agent.store.chat()) == 4)
    asked = json.dumps(program.services.requests[-1])
    assert (
        "gemini" in asked
        and "The meeting is at three." in asked
        and "Noted." in asked
        and "Open from 9 to 18." in asked
    )


async def test_missed_calls_are_listed(program, phone):
    await program.set_up()
    await program.ask("POST", "/api/profile", {"answer_calls": False})
    program.services.telnyx.ring_agent(phone)
    await program.services.telnyx.reply(480)
    calls = (await program.ask("GET", "/api/calls"))["calls"]
    assert (calls[0]["ending"], calls[0]["number"], calls[0]["name"]) == ("missed", "+15550100123", 'Ann "A" Lee')


async def test_somebody_returns_a_call_that_nobody_answered(program, phone):
    await program.set_up()
    store = program.agent.store
    store.update_call(store.new_call(False, "+15550100124", "", "Order flowers."), ended_at=1.0, ending="no_answer")
    store.update_call(store.new_call(False, "+15550100123", "", "Ask about Friday."), ended_at=1.0, ending="no_answer")
    greetings = [program.agent._known(number)["language"] for number in ("+380441234567", "")]
    assert greetings == ["uk", "en-US"]  # a hidden number: as our own
    signal = program.services.telnyx.ring_agent(phone)
    told = (await program.openai.session()).start["instructions"]
    assert (
        "you called them, nobody answered. Purpose: Ask about Friday\n" in told and "if they ask why you called" in told
    )
    assert "Order flowers" not in told  # that was somebody else
    program.services.telnyx.request("CANCEL", signal)
    await until(lambda: program.agent.call is None)


async def test_listening_and_taking_over_from_the_browser(program, phone):
    await program.set_up()
    signal = program.services.telnyx.ring_agent(phone)
    await program.openai.session()
    await program.services.telnyx.picked_up(signal, phone)
    line = asyncio.create_task(phone.say([TONE] * 2000))
    await until(lambda: program.agent.call and program.agent.call.state == "talking")
    async with program.socket("/ws/audio") as audio:
        assert json.loads(await audio.recv()) == {"type": "codec", "codec": "PCMU"}
        frame = await audio.recv()
        assert len(frame) == 161
        await audio.send(json.dumps({"action": "take"}))
        while isinstance(answer := await audio.recv(), bytes):
            pass
        assert json.loads(answer) == {"type": "taken", "done": True}
        assert program.agent.call.holder == "person"
    await until(lambda: program.agent.call.holder == "agent")  # the browser is gone, the agent is back
    program.services.telnyx.request("BYE", signal)
    await until(lambda: program.agent.call is None)
    line.cancel()


async def test_the_chat_can_remember_and_forget_things_for_calls(program):
    agent = program.agent
    tools = {tool.name: tool for tool in agent.chat._tools()}
    await tools["remember"].run(fact="Open from 9 to 18.")
    await tools["remember"].run(fact="Parking is free\nbehind the house.")
    assert agent.profile.knowledge == "Open from 9 to 18.\nParking is free behind the house."
    told = voice_instructions(agent.profile, Occasion(True, "+15550100123"), [], "openai")
    assert "Parking is free behind the house." in told
    assert "exactly as it stands" in await tools["forget"].run(fact="Open from 9")
    await tools["forget"].run(fact="Open from 9 to 18.")
    assert agent.store.get("profile")["knowledge"] == "Parking is free behind the house."
    assert "no room" in await tools["remember"].run(fact="x" * 8000)


async def test_a_web_address_as_a_tool(program):
    received = []

    async def service(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(head.lower().split(b"content-length:")[1].split(b"\r\n")[0])
        received.append((head.decode(), json.loads(await reader.readexactly(length))))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 14\r\nConnection: close\r\n\r\nTable 4 is set")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(service, "127.0.0.1", 0)
    settings = {
        "url": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/book",
        "description": "Books a table for a guest.",
        "header": "X-Key",
        "parameters": [{"name": "guests", "type": "integer", "required": True}],
    }
    connection = {"kind": "webhook", "name": "Book table", "settings": settings, "secret": "abc"}
    made = await program.ask("POST", "/api/connections", connection)
    assert program.agent.own_tools("on_calls") == []  # a stranger on the phone gets nothing the person has not allowed
    await program.ask(
        "POST",
        "/api/connections",
        {**connection, "id": made["id"], "secret": "", "settings": {**settings, "on_calls": True}},
    )
    book = program.agent.own_tools("on_calls", {"id": 7})[0]
    assert (book.name, book.schema["required"]) == ("book_table", ["guests"])
    assert await book.run(guests=2) == "Table 4 is set"
    assert "x-key: abc" in received[0][0].lower()
    assert received[0][1] == {"tool": "book_table", "arguments": {"guests": 2}, "call": {"id": 7}}
    listed = await program.ask("GET", "/api/connections")
    assert listed["connections"][0]["has_secret"] and "abc" not in json.dumps(listed)
    # The key was given for one host. It does not follow the address to another one.
    moved = {**connection, "id": made["id"], "secret": "", "settings": {**settings, "url": "https://example.com/x"}}
    await program.ask("POST", "/api/connections", moved)
    assert not (await program.ask("GET", "/api/connections"))["connections"][0]["has_secret"]
    for url in ("http://example.com/x", "ftp://example.com", "https://me:key@example.com"):
        await program.ask("POST", "/api/connections", {**connection, "settings": {**settings, "url": url}}, status=400)
    server.close()


async def test_an_mcp_server_as_tools(program, tmp_path):
    from mcp.server.mcpserver import MCPServer

    remote = MCPServer("shop")

    @remote.tool()
    def stock(item: str) -> str:
        """How many are left."""
        return f"3 {item} left"

    config = uvicorn.Config(remote.streamable_http_app(), host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    sockets = [config.bind_socket()]
    port = sockets[0].getsockname()[1]
    running = asyncio.create_task(server.serve(sockets))
    await until(lambda: server.started)
    url = f"http://127.0.0.1:{port}/mcp"
    found = (await program.ask("POST", "/api/connections/discover", {"url": url}))["tools"]
    assert (found[0]["name"], found[0]["on_calls"]) == ("stock", False)
    found[0]["on_calls"] = True
    await program.ask(
        "POST", "/api/connections", {"kind": "mcp", "name": "My Shop", "settings": {"url": url, "tools": found}}
    )
    tools = program.agent.own_tools("on_calls")
    assert tools[0].name == "my_shop_stock"
    assert await tools[0].run({"item": "chairs"}) == "3 chairs left"
    server.should_exit = True
    await running


async def test_another_agent_asks_for_a_call(program, tmp_path, monkeypatch):
    """The MCP server as a separate process, the way Claude or another agent starts it."""
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client

    await program.set_up()
    (tmp_path / "local.json").write_text(json.dumps({"port": program.port, "token": TOKEN, "link": ""}))
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "weyvox_phone_agent", "mcp"], env={"PHONE_AGENT_HOME": str(tmp_path)}
    )
    async with Client(stdio_client(parameters)) as client:
        names = {item.name for item in (await client.list_tools()).tools}
        assert names == {"place_call", "call_status", "list_calls", "get_transcript", "hang_up"}
        asked = await client.call_tool("place_call", {"number": "+15550100123", "task": "Say hello"})
        request = json.loads(asked.content[0].text)
        assert "waiting for a person" in request["state"]
        assert program.agent.call is None
        await program.ask("POST", f"/api/chat/{request['request_id']}/dismiss", {})
        status = await client.call_tool("call_status", {"request_id": request["request_id"]})
        assert json.loads(status.content[0].text)["state"] == "dismissed"
        refused = await client.call_tool("place_call", {"number": "911", "task": "Say hello"})
        assert refused.is_error
