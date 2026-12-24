"""The program as a whole: settings, the phone line, the call that is going on, the chat."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx2

from . import connections, texts
from .awake import Awake
from .brain import claude_code
from .brain.llm import CLAUDE_CODE, PRICES, PROVIDERS, Llm, thinkers
from .brain.mind import ApiMind, Mind
from .brain.prompts import Occasion
from .brain.tools import Tool
from .calls import Call, Services, Timing
from .chat import Chat, new_card
from .countries import CODES, COUNTRIES, country_of, language_of
from .errors import ServiceError
from .keys import KeyStore
from .line.g711 import PCMU
from .line.sip import Account, Leg, Line
from .numbers import normalize
from .profile import ANSWER_AFTER, Profile
from .store import Store
from .telnyx import API, MONTHLY, ONCE, Telnyx
from .texts import t
from .voice import sample
from .voice.services import RECOMMENDED, SERVICES, VoiceService
from .voice.session import VoiceEvents, VoiceSetup

log = logging.getLogger(__name__)


@dataclass
class Outside:
    """The addresses of the services. Tests put local stand-ins here."""

    voices: dict[str, VoiceService] = field(default_factory=lambda: SERVICES)
    telnyx_api: str = API
    http: Callable[[], httpx2.AsyncClient] | None = None
    claude_code: Callable[[], list[str]] = claude_code.find  # the command that starts it
    line: dict = field(default_factory=dict)  # fields of `Account` to replace
    activation: tuple[float, float] = (40.0, 2.0)  # how long to wait for a new number, and between two looks
    timing: Timing = field(default_factory=Timing)


class Refused(Exception):
    """The program cannot do what was asked. The text is for the person."""


class PhoneAgent:
    def __init__(self, store: Store, keys: KeyStore, outside: Outside | None = None) -> None:
        self.store, self.keys = store, keys
        if self.language:
            texts.choose(self.language)
        store.end_open_calls(t("The program was closed during the call."))
        self.outside = outside or Outside()
        self.profile = Profile().changed(store.get("profile", {}))
        self.profile = self.profile.changed({"voice": self._speaker(self.voice_service)})
        self.line: Line | None = None
        self.line_online = False
        self.line_problem = ""
        self.call: Call | None = None
        self.chat = Chat(self)
        self.toolbox = claude_code.Toolbox()
        self._awake = Awake()
        self._subscribers: set[asyncio.Queue[dict]] = set()
        self._tasks: set[asyncio.Task] = set()
        self._saved_lines: set[int] = set()
        self._getting_number = asyncio.Lock()
        self._samples: dict[tuple[str, ...], bytes] = {}

    # Life of the program.

    async def start(self, address: str) -> None:
        """`address` is where this computer reaches the web application, for example http://127.0.0.1:4780."""
        self.toolbox.address = address
        self._start_line()

    async def stop(self) -> None:
        if self.line:
            await self.line.stop()
        if self._tasks:  # a call that has just ended still writes its note
            await asyncio.wait(self._tasks, timeout=5.0)
        for task in self._tasks:
            task.cancel()
        self._awake.off()
        self.store.close()

    def spawn(self, work) -> asyncio.Task:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.error("a task failed", exc_info=error)

    # Telling the browser what happens.

    def subscribe(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(1000)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        self._subscribers.discard(queue)

    def publish(self, kind: str, data: object) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait({"type": kind, "data": data})
            except asyncio.QueueFull:  # a browser that is asleep; it asks for everything when it wakes up
                self._subscribers.discard(queue)

    def show_chat(self, message: dict | None) -> None:
        if message:
            self.publish("chat", message)

    def state(self) -> dict:
        return {
            "setup": self.setup(),
            "profile": self.profile.as_dict(),
            "line": self.line_state(),
            "call": self.call.as_dict() if self.call else None,
            "chat": self.store.chat(),
            "thinking": self.chat.thinking,
            "options": {
                "program_languages": texts.LANGUAGES,
                "answer_after": ANSWER_AFTER,
                "voices": [
                    {
                        "id": item.id,
                        "company": item.company,
                        "name": item.name,
                        "model": item.model,
                        "key_page": item.key_page,
                        "prices": item.prices,
                        "voices": [voice.__dict__ for voice in item.voices],
                    }
                    for item in self.outside.voices.values()
                ],
                "recommended_voice": RECOMMENDED,
                "countries": [code for code, *_ in COUNTRIES],
                "first_number": {"once": ONCE, "monthly": MONTHLY},
                "providers": [
                    {"id": item.id, "models": item.models, "key_page": item.key_page} for item in PROVIDERS.values()
                ],
                "prices": {name: {"input": price[0], "output": price[1]} for name, price in PRICES.items()},
            },
        }

    # The language of the program.

    @property
    def language(self) -> str:
        """The one the person has chosen, or that of their browser once they have opened the page."""
        return self.store.get("language", "")

    def set_language(self, code: str) -> None:
        texts.choose(code)
        self.store.set("language", code)
        self.publish("language", code)

    # Settings: which steps are done.

    @property
    def line_settings(self) -> dict:
        return self.store.get("line", {})

    @property
    def brain_settings(self) -> dict:
        return self.store.get("brain", {})

    @property
    def voice_service(self) -> VoiceService:
        """The one the person has chosen; before that, the one there is a key for."""
        services = self.outside.voices
        chosen = self.store.get("voice", {}).get("service")
        with_key = [name for name in services if self.keys.get(name)]
        return services[chosen if chosen in services else with_key[0] if with_key else RECOMMENDED]

    def setup(self) -> dict:
        line, brain = self.line_settings, self.brain_settings
        return {
            "line": bool(line and self.keys.get("line")),
            "voice": bool(self.keys.get(self.voice_service.id)),
            "brain": bool(brain and (brain["provider"] == CLAUDE_CODE or self._brain_key())),
            "agent": self.profile.complete,
            "telnyx_key": bool(self.keys.get("telnyx")),
            "voice_service": self.voice_service.id,
            "voice_keys": {name: bool(self.keys.get(name)) for name in self.outside.voices},
            "line_settings": {key: line.get(key) for key in ("number", "countries", "daily_limit")} if line else None,
            "brain_settings": brain or None,
            "calls_without_asking": self.store.get("calls_without_asking", False),
        }

    def _brain_key(self) -> str:
        return self.keys.get("brain") or self._voice_key_of(self.brain_settings.get("provider", ""))

    def _voice_key_of(self, provider: str) -> str:
        """A company whose voice is used here can think with the same key; it need not be entered twice."""
        return self.keys.get(provider) if provider in self.outside.voices else ""

    def _http(self) -> httpx2.AsyncClient | None:
        return self.outside.http() if self.outside.http else None

    def telnyx(self, key: str = "") -> Telnyx:
        key = key or self.keys.get("telnyx")
        if not key:
            raise Refused(t("Enter the Telnyx key first."))
        return Telnyx(key, self._http(), self.outside.telnyx_api)

    async def check_telnyx(self, key: str) -> dict:
        """The numbers of the account. The key is stored once it has worked."""
        async with self.telnyx(key) as telnyx:
            numbers = await telnyx.numbers()
        if key:
            self.keys.set("telnyx", key)
        ours = self.line_settings.get("connection_id")
        for number in numbers:
            number["ours"] = bool(ours and number["connection_id"] == ours)
            number["country"] = country_of(number["number"])
        self.publish("setup", self.setup())
        return {"numbers": numbers}

    async def set_line(self, number_id: str, countries: list[str], daily_limit: float) -> None:
        """Point a number of the account at this program."""
        countries, daily_limit = self._limits(countries, daily_limit)
        async with self.telnyx() as telnyx:
            number = next((item for item in await telnyx.numbers() if item["id"] == number_id), None)
            if number is None:
                raise Refused(t("This number is not in the Telnyx account any more."))
            line = self.line_settings
            same = line and line["number"] == number["number"]
            before = line["before"] if same else number["connection_id"]
            if line and self.keys.get("line"):
                await telnyx.set_limits(line["profile_id"], countries, daily_limit)
                if not same:
                    await telnyx.move_number(number_id, line["connection_id"])
                    await self._give_back(telnyx, line)
            else:
                line = await telnyx.create_line(countries, daily_limit)
                try:
                    await telnyx.move_number(number_id, line["connection_id"])
                except ServiceError:
                    await telnyx.remove_line(line)
                    raise
        place = {"number": number["number"], "number_id": number_id, "before": before}
        await self._use_line({**line, **place, "countries": countries, "daily_limit": daily_limit})

    async def _use_line(self, line: dict) -> None:
        if password := line.pop("password", ""):
            self.keys.set("line", password)
        self.store.set("line", line)
        await self._restart_line()

    async def get_number(self, home: str) -> dict:
        """The account has no number yet: buy an American one and connect it, so that the person can begin at once.

        Only the first one; more numbers the person buys at Telnyx. `home` is the country of the person, which the agent
        may call from the start. If there is nothing to buy, the answer says `why`.
        """
        async with self._getting_number, self.telnyx() as telnyx:
            account = hashlib.sha256(self.keys.get("telnyx").encode()).hexdigest()[:16]
            bought = self.store.get("first_number", {}).get("account") == account
            if bought or self.line_settings or await telnyx.numbers():
                return {"number": "", "why": "not the first"}
            offers, kept = await telnyx.american_numbers()
            if not offers:
                return {"number": "", "why": "country" if kept else "none"}
            balance = await telnyx.balance()
            if balance["amount"] is not None and float(balance["amount"]) < ONCE + MONTHLY:
                raise Refused(
                    t(
                        "The number costs {price}, but the Telnyx account has {amount}. Add some credit there.",
                        price=f"${ONCE + MONTHLY:.2f}",
                        amount=f"{balance['amount']} {balance['currency']}",
                    )
                )
            number = offers[0]
            countries, daily_limit = self._limits(["US", home], 5)
            line = await telnyx.create_line(countries, daily_limit)  # before the order: it costs nothing
            self.store.set("first_number", {"account": account, "number": number})
            try:
                await telnyx.order(number, line["connection_id"])
            except ServiceError as error:
                if 400 <= error.status < 500:  # refused, so nothing was bought. After other errors nobody knows
                    self.store.set("first_number", {})
                await telnyx.remove_line(line)
                raise
            log.info("a number was ordered at Telnyx")
            place = {"number": number, "number_id": "", "before": ""}
            await self._use_line({**line, **place, "countries": countries, "daily_limit": daily_limit})
            return {"number": number, "active": await self._activated(telnyx, number, line["connection_id"])}

    async def _activated(self, telnyx: Telnyx, number: str, connection_id: str) -> bool:
        """Telnyx switches a new number on within seconds. If it takes longer, the program goes on without waiting."""
        longest, pause = self.outside.activation
        until = time.monotonic() + longest
        while self.line_settings.get("connection_id") == connection_id:
            try:
                found = next((item for item in await telnyx.numbers() if item["number"] == number), None)
                if found and found["connection_id"] != connection_id:
                    await telnyx.move_number(found["id"], connection_id)
                if found:
                    self.store.set("line", {**self.line_settings, "number_id": found["id"]})
                if found and found["active"]:
                    return True
            except ServiceError as error:  # it is bought; the next look may work
                log.info("the new number could not be looked at: %s", error)
            if time.monotonic() > until:
                break
            await asyncio.sleep(pause)
        return False

    @staticmethod
    def _limits(countries: list[str], daily_limit: float) -> tuple[list[str], float]:
        countries = [code for code in dict.fromkeys(countries) if code in CODES]
        if not countries:
            raise Refused(t("Choose at least one country the agent may call."))
        if not 1 <= daily_limit <= 1000:
            raise Refused(t("The daily limit is from 1 to 1,000 US dollars."))
        return countries, round(daily_limit, 2)

    async def set_limits(self, countries: list[str], daily_limit: float) -> None:
        line = self.line_settings
        if not line:
            raise Refused(t("Set up the phone line first."))
        countries, daily_limit = self._limits(countries, daily_limit)
        async with self.telnyx() as telnyx:
            await telnyx.set_limits(line["profile_id"], countries, daily_limit)
        self.store.set("line", {**line, "countries": countries, "daily_limit": daily_limit})
        self.publish("setup", self.setup())

    @staticmethod
    async def _give_back(telnyx: Telnyx, line: dict) -> None:
        """Point the number at whatever used it before this program."""
        if line["before"] and line["before"] != line["connection_id"]:
            try:
                await telnyx.move_number(line["number_id"], line["before"])
            except ServiceError as error:  # what used it may be gone by now
                log.warning("the number could not go back to where it was: %s", error)

    async def remove_line(self) -> None:
        """Take the line down and clean up in the Telnyx account. The number stays there and goes back to where it was."""
        line = self.line_settings
        if self.line:
            await self.line.stop()
            self.line = None
        if line:
            async with self.telnyx() as telnyx:
                await self._give_back(telnyx, line)
                await telnyx.remove_line(line)
        self.store.set("line", {})
        self.keys.set("line", "")
        self._line_changed(False, "")
        self.publish("setup", self.setup())

    async def set_voice(self, service_id: str, key: str) -> None:
        """Choose who speaks. A key that is stored already need not be entered again."""
        service = self.outside.voices.get(service_id)
        if not service:
            raise Refused(t("Choose a voice from the list."))
        entered, key = bool(key), key or self.keys.get(service_id)
        if not key:
            raise Refused(t("Enter the key."))
        speaker = self._speaker(service)
        await self._try_voice(service, key, speaker or service.default_voice)
        if entered:
            self.keys.set(service_id, key)
        self.store.set("voice", {"service": service_id})
        self.set_profile({"voice": speaker})

    def _speaker(self, service: VoiceService) -> str:
        """The chosen voice, or the first one of the service if it does not have that. Nothing if none is chosen yet."""
        return self.profile.voice and service.speaker(self.profile.voice)

    async def _try_voice(self, service: VoiceService, key: str, speaker: str) -> None:
        """Whether the key works and may use the voice. Costs nothing: nobody speaks."""
        if service.id == "openai":
            llm = Llm("openai", key, http=self._http())
            try:
                models = await llm.models()
            finally:
                await llm.close()
            if service.model not in models:
                raise Refused(
                    t(
                        "This OpenAI account has no access to {model}. Check the project of the key.",
                        model=service.model,
                    )
                )
            return
        events = VoiceEvents(*[lambda *_: None] * 6)
        session = service.session(key, VoiceSetup("Be silent.", "", speaker, PCMU), events, service.url)
        try:
            await session.open()
        finally:
            await session.close()

    async def set_brain(self, provider: str, key: str, model: str, base_url: str) -> None:
        """Choose who thinks. It is stored once it has worked."""
        if provider == CLAUDE_CODE:
            found = await self.claude_code_status()
            if not found.signed_in:
                raise Refused(claude_code.not_signed_in() if found.installed else claude_code.not_found())
            brain = {"provider": provider, "model": model or PROVIDERS[provider].model, "plan": found.plan}
            await _try_out(self._mind(brain, ""), quick=True)
        else:
            llm, key = self._llm(provider, key, model, base_url)
            brain = {"provider": provider, "model": llm.model, "base_url": llm.base_url if provider == "other" else ""}
            if not llm.model:
                raise Refused(t("Write the name of the model."))
            try:
                await _try_out(ApiMind(llm), quick=False)
            except ServiceError as error:
                if error.status != 404 or provider == "other":
                    raise
                message = t("The key works, but it has no access to {model}. Choose another model.", model=llm.model)
                raise Refused(message) from error
        self.keys.set("brain", key)
        self.store.set("brain", brain)
        self.publish("setup", self.setup())

    async def claude_code_status(self) -> claude_code.Status:
        return await claude_code.status(self.outside.claude_code())

    async def brain_models(self, provider: str, key: str, base_url: str) -> list[str]:
        """The models a person can choose from: those of the key, or those Claude Code has on their plan."""
        if provider == CLAUDE_CODE:
            known = PROVIDERS[provider].models
            offered = await claude_code.models(self.outside.claude_code())
            return thinkers(PROVIDERS[provider], [*known, *offered])
        llm, _ = self._llm(provider, key, "", base_url)
        try:
            return thinkers(PROVIDERS[provider], await llm.models())
        finally:
            await llm.close()

    def _llm(self, provider: str, key: str, model: str, base_url: str) -> tuple[Llm, str]:
        """A client for a service the person has entered, and the key to store for it."""
        if provider not in PROVIDERS or provider == CLAUDE_CODE:
            raise Refused(t("Choose a service from the list."))
        if provider == "other":
            base_url = connections.check_url(base_url).rstrip("/")
        before = self.brain_settings
        same = before.get("provider") == provider and (provider != "other" or before["base_url"] == base_url)
        if not key and (same or self.keys.from_environment("brain")):
            key = self.keys.get("brain")
        if not key and provider == "other":
            key = "none"
        if not key and (voice_key := self._voice_key_of(provider)):
            return Llm(provider, voice_key, model, http=self._http()), ""  # found again by `_brain_key`
        if not key:
            raise Refused(t("Enter the key."))
        return Llm(provider, key, model, base_url if provider == "other" else "", http=self._http()), key

    def new_mind(self) -> Mind:
        brain = self.brain_settings
        if not self.setup()["brain"]:
            raise ServiceError(t("Choose who thinks for the agent in the settings."))
        return self._mind(brain, self._brain_key())

    def _mind(self, brain: dict, key: str) -> Mind:
        if brain["provider"] == CLAUDE_CODE:
            return claude_code.ClaudeCode(self.outside.claude_code(), brain["model"], brain["plan"], self.toolbox)
        return ApiMind(Llm(brain["provider"], key, brain["model"], brain["base_url"], http=self._http()))

    async def change_profile(self, values: dict) -> None:
        """What the person saves on the page. A new speaker is tried now, not by the next caller."""
        if not all(str(values.get(key, "?")).strip() for key in ("name", "voice")):
            raise ValueError(t("The agent needs a name and a voice."))
        speaker, service = values.get("voice"), self.voice_service
        if speaker != self.profile.voice and speaker == service.speaker(speaker) and (key := self.keys.get(service.id)):
            await self._try_voice(service, key, speaker)
        self.set_profile(values)

    def set_profile(self, values: dict) -> None:
        profile = self.profile.changed(values)
        service = self.voice_service
        if profile.voice and service.speaker(profile.voice) != profile.voice:
            raise ValueError(t("This voice does not belong to {service}.", service=service.name))
        self.profile = profile
        self.store.set("profile", self.profile.as_dict())
        self.publish("profile", self.profile.as_dict())
        self.publish("setup", self.setup())

    async def preview(self, speaker: str, name: str) -> AsyncIterator[bytes]:
        """How a voice sounds on the phone, as it comes. What was heard to the end is kept: to hear it again is free."""
        service = self.voice_service
        if not (key := self.keys.get(service.id)):
            raise Refused(t("Choose a voice and enter its key first."))
        if service.speaker(speaker) != speaker:
            raise Refused(t("Choose a voice from the list."))
        language, name = texts.language(), name.strip()[:60]
        about = (service.id, speaker, language, name)
        if about in self._samples:
            yield self._samples[about]
            return
        heard = b""
        async with contextlib.aclosing(
            sample.greeting(service, key, speaker, (texts.IN_ENGLISH[language], language), name)
        ) as sounds:
            async for sound in sounds:
                heard += sound
                yield sound
        self._samples[about] = heard
        if len(self._samples) > 100:
            del self._samples[next(iter(self._samples))]

    # The line.

    def _start_line(self) -> None:
        line, password = self.line_settings, self.keys.get("line")
        if not line or not password:
            return
        self._line_changed(False, t("Connecting to Telnyx."))
        account = Account(**{"username": line["username"], "password": password, **self.outside.line})
        self.line = Line(account, self._incoming, self._line_changed)
        self.line.start()

    async def _restart_line(self) -> None:
        if self.line:
            await self.line.stop()
        self._start_line()
        self.publish("setup", self.setup())

    def _line_changed(self, online: bool, problem: str) -> None:
        self.line_online, self.line_problem = online, problem
        self.publish("line", self.line_state())

    def line_state(self) -> dict:
        return {
            "online": self.line_online,
            "problem": self.line_problem if self.line_settings else t("The phone line is not set up yet."),
            "number": self.line_settings.get("number", ""),
        }

    # Calls.

    def _services(self) -> Services:
        voice = self.voice_service
        return Services(voice, self.keys.get(voice.id), self.new_mind, self.outside.timing, texts.language())

    def _ready(self) -> str:
        """Why no call can be made, or an empty string."""
        setup = self.setup()
        if not setup["voice"]:
            return t("Choose a voice and enter its key first.")
        if not setup["brain"]:
            return t("Choose who thinks for the agent first.")
        if self.call:
            return t("Another call is going on. This program makes one call at a time.")
        return ""

    def _new_call(self, leg: Leg | None, occasion: Occasion) -> Call:
        about = {"number": occasion.number, "incoming": occasion.incoming, "id": 0}
        tools = self.own_tools("on_calls", about)
        call = Call(leg, self.profile, occasion, self._services(), tools, self._call_changed, self._line_said)
        call.id = about["id"] = self.store.new_call(occasion.incoming, occasion.number, occasion.name, occasion.task)
        self.call = call
        self._awake.on()
        self._saved_lines.clear()
        self.publish("call", call.as_dict())
        return call

    def _known(self, number: str) -> dict[str, str]:
        """What a number tells: the last five calls with it, also those nobody answered (they may be returning one),
        and the language of its country, to greet in. If it is hidden, that of our own number."""
        return {
            "earlier": "\n".join(map(_before, self.store.calls(limit=5, number=number))) if number else "",
            "language": language_of(number) or language_of(self.line_settings["number"]) or "en",
        }

    async def _incoming(self, leg: Leg) -> None:
        reason = self._ready()
        if reason or not self.profile.answer_calls:
            log.info("incoming call not taken: %s", reason or "answering is switched off")
            call_id = self.store.new_call(True, leg.number, leg.name, "")
            detail = reason if reason and not self.call else t("The agent was on another call.") if self.call else ""
            self.store.update_call(call_id, ended_at=time.time(), ending="missed", detail=detail)
            await leg.reject(486 if self.call else 480)
            self.publish("calls", None)
            return
        name = leg.name if leg.name.lstrip("+") != leg.number.lstrip("+") else ""
        call = self._new_call(leg, Occasion(True, leg.number, name, **self._known(leg.number)))
        await call.run_incoming()

    def place(self, number: str, task: str) -> Call:
        """Start a call a person has asked for. It goes on by itself; the call reports its state."""
        number = normalize(number)
        if not task.strip():
            raise Refused(t("Write what the call is about."))
        if reason := self._ready():
            raise Refused(reason)
        if not self.line or not self.line_online:
            raise Refused(t("The phone line is not working. {problem}", problem=self.line_state()["problem"]))
        if (country := country_of(number)) and country not in self.line_settings.get("countries", []):
            raise Refused(
                t(
                    "{number} is in a country the agent may not call. You can allow the country in the settings.",
                    number=number,
                )
            )
        occasion = Occasion(False, number, task=task.strip()[:4000], **self._known(number))
        call = self._new_call(None, occasion)
        caller_id = self.line_settings["number"]
        self.spawn(call.run_outgoing(lambda stream: self.line.dial(number, caller_id, stream)))
        return call

    def request_call(self, number: str, task: str, source: str) -> dict:
        """Another program asks for a call. A person confirms it, unless they have decided otherwise in the settings."""
        card = new_card(normalize(number), task, t(source or "another program"))
        if not card["task"]:
            raise Refused(t("The task is empty."))
        message = self.store.add_chat("agent", "", card)
        self.show_chat(message)
        if self.store.get("calls_without_asking", False):
            return self.approve(message["id"])
        return message

    def approve(self, message_id: int, changes: dict | None = None) -> dict:
        """The person pressed Call on a card, perhaps after correcting it."""
        message = self.store.chat_message(message_id)
        card = message and message["card"]
        if not card or card["type"] != "call" or card["state"] != "waiting":
            raise Refused(t("This call has already been made or dismissed."))
        for key in ("number", "task"):
            if changes and isinstance(changes.get(key), str):
                card[key] = changes[key].strip()
        call = self.place(card["number"], card["task"])
        message = self.store.set_card(
            message_id, {**card, "number": call.occasion.number, "state": "called", "call_id": call.id}
        )
        self.show_chat(message)
        return message

    def dismiss(self, message_id: int) -> None:
        message = self.store.chat_message(message_id)
        if message and (message["card"] or {}).get("state") == "waiting":
            self.show_chat(self.store.set_card(message_id, {**message["card"], "state": "dismissed"}))

    async def hang_up(self) -> None:
        if self.call:
            await self.call.hang_up()

    def _call_changed(self, call: Call, what: str) -> None:
        if not call.id:
            return
        data = call.as_dict()
        saved = (
            "answered_at",
            "ended_at",
            "detail",
            "title",
            "summary",
            "todo",
            "messages",
            "problems",
            "cost",
            "voice_seconds",
        )
        if call.state == "ended":
            # The lines were saved while they were spoken; the last words of each may have come later.
            for index, line in enumerate(data["lines"]):
                self.store.set_line(call.id, index, line)
            self.store.update_call(call.id, ending=data["ending"], **{key: data[key] for key in saved})
            if self.call is call:
                self.call = None
                self._awake.off()
        self.publish("call", data)
        if what == "finished":
            self.show_chat(self.store.add_chat("call", "", {"type": "call_result", "call_id": call.id, **_short(data)}))
            self.publish("calls", None)

    def _line_said(self, call: Call, index: int, line) -> None:
        data = line.as_dict()
        self.publish("words", {"call_id": call.id, "index": index, **data})
        if index and index - 1 not in self._saved_lines:  # a line is complete when the next one begins
            self.store.set_line(call.id, index - 1, call.transcript.lines[index - 1].as_dict())
            self._saved_lines.add(index - 1)

    # Tools that calls and the chat share.

    def own_tools(self, place: str, call: dict | None = None) -> list[Tool]:
        return connections.tools(
            self.store.connections(), lambda number: self.keys.get(f"connection-{number}"), place, call
        )

    def save_connection(self, data: dict) -> int:
        connection_id = int(data["id"]) if data.get("id") else None
        name, settings = connections.check(
            str(data.get("kind")), str(data.get("name") or ""), data.get("settings") or {}
        )
        secret = str(data.get("secret") or "").strip() or self.connection_secret(connection_id, settings["url"])
        connection_id = self.store.save_connection(str(data["kind"]), name, settings, connection_id)
        self.keys.set(f"connection-{connection_id}", secret)
        return connection_id

    def connection_secret(self, connection_id: int | None, url: str) -> str:
        """The stored key of a connection. It only goes to the host it was entered for."""
        for item in self.store.connections():
            if item["id"] == connection_id and urlsplit(item["settings"]["url"]).netloc == urlsplit(url).netloc:
                return self.keys.get(f"connection-{connection_id}")
        return ""

    def delete_connection(self, connection_id: int) -> None:
        self.store.delete_connection(connection_id)
        self.keys.set(f"connection-{connection_id}", "")

    def list_connections(self) -> list[dict]:
        return [
            {**item, "has_secret": bool(self.keys.get(f"connection-{item['id']}"))} for item in self.store.connections()
        ]


async def _try_out(mind: Mind, quick: bool) -> None:
    """One short question. Whatever is wrong, the person should hear it now and not on the first call. The tool is there
    because not every model takes tools."""
    tool = Tool("wait", "Not needed now.", _nothing)
    talk = mind.talk("You are being tested. Reply with one word.", [tool], quick=quick)
    try:
        await talk.turn("Reply with OK.")
    finally:
        await talk.close()
        await mind.close()


async def _nothing() -> str:
    return "Go on."


def _before(call: dict) -> str:
    """An earlier call, for the agent that has the same number on the line again."""
    text = f"- {time.strftime('%d %B %Y, %H:%M', time.localtime(call['started_at']))}: "
    text += "they called you" if call["incoming"] else "you called them"
    if not call["answered_at"]:
        text += ", nobody answered"
    for label, value in (("Purpose", call["task"][:1000]), ("What was said", call["summary"])):
        if value:
            text += f". {label}: {value.rstrip('.')}"
    return text


def _short(call: dict) -> dict:
    keys = ("incoming", "number", "name", "ending", "detail", "title", "summary", "todo", "messages", "started_at")
    short = {key: call[key] for key in keys}
    short["seconds"] = round(call["ended_at"] - call["answered_at"]) if call["answered_at"] else 0
    return short
