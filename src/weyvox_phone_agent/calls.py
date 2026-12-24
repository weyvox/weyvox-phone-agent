"""A call from the first ring to the note about it: the line, the voice, the brain and the people listening."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from . import texts
from .brain.briefing import brief
from .brain.call_brain import CallBrain
from .brain.llm import Usage
from .brain.mind import Mind
from .brain.prompts import (
    NOBODY_THERE,
    OWNER,
    RESUMED,
    STILL_THERE,
    TIME_IS_UP,
    Occasion,
    opening,
    returned,
    voice_instructions,
)
from .brain.summary import write_note
from .brain.tools import Tool
from .errors import ServiceError
from .line.rtp import AudioStream
from .line.sip import Ending, Leg, LineOffline
from .profile import Profile
from .texts import t
from .voice.services import VoiceService
from .voice.session import VoiceEvents, VoiceSession, VoiceSetup
from .voice.transcribe import Transcriber
from .voice.transcript import AGENT, CALLER, PERSON, Line, Transcript

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Timing:
    """Seconds. In one place, so that they can be tuned, and shortened in tests."""

    tick: float = 0.1
    briefing: float = 5.0  # the brain has this long to prepare the voice while the phone rings
    voice_opens: float = 1.5  # it is called this long before the agent picks up, so that it is ready then
    greet_after: float = 0.8  # a moment for the other side to put the phone to the ear
    greeting_stall: float = 4.0  # no word after this: the voice is replaced
    exchange_over: float = 0.6  # both sides quiet: the brain looks at what was said
    wordless: float = 2.5  # how long sound from the other side counts as speech without any words
    unanswered: float = 5.0  # the voice has not answered the other person's words: the brain looks at that too
    still_there: float = 20.0  # nobody speaks: ask; once more this long: hang up
    longest_hold: float = 300.0
    longest_call: float = 900.0
    warn_before_limit: float = 30.0
    goodbye_starts: float = 6.0  # the goodbye must begin within this time,
    goodbye_lasts: float = 20.0  # and end within this one
    no_packets: float = 45.0  # the line is dead


VOICE_ATTEMPTS = 4  # sessions within one call


@dataclass
class Services:
    """What a call needs from the outside."""

    voice: VoiceService
    voice_key: str
    mind: Callable[[], Mind]
    timing: Timing = field(default_factory=Timing)
    language: str = texts.ENGLISH  # the one the person reads: for messages and notes


@dataclass
class Listener:
    """A browser that listens to the call. Frames are tagged with who speaks: 0 the other person, 1 our side."""

    frames: asyncio.Queue[bytes] = field(default_factory=lambda: asyncio.Queue(100))

    def push(self, side: int, frame: bytes) -> None:
        with contextlib.suppress(asyncio.QueueFull):  # a browser that cannot keep up misses a moment
            self.frames.put_nowait(bytes([side]) + frame)


class Call:
    """One call. `on_change` is called whenever something a person can see has changed."""

    def __init__(
        self,
        leg: Leg | None,
        profile: Profile,
        occasion: Occasion,
        services: Services,
        extra_tools: list[Tool],
        on_change: Callable[[Call, str], None],
        on_line: Callable[[Call, int, Line], None],
    ) -> None:
        self.id = 0
        self.leg = leg
        self.profile, self.occasion = profile, occasion
        self._briefed = occasion  # as the voice is told it
        self._services, self._timing = services, services.timing
        self._on_change = on_change
        self.state = "ringing"  # ringing | talking | ended
        self.holder = "agent"  # agent | person
        self.started_at = time.time()
        self.answered_at: float | None = None
        self.ended_at: float | None = None
        self.ending = Ending("")
        self.messages: list[str] = []
        self.problems: list[str] = []
        self.title = self.summary = self.todo = ""
        self.usage = Usage()
        self.voice_seconds = 0.0
        self._voice_cost = 0.0
        self.transcript = Transcript(lambda index, line: on_line(self, index, line))
        self.stream = AudioStream(self._from_caller, self._key_pressed, self._to_caller, services.voice.paced)
        self.tools = [*self._call_tools(), *extra_tools]
        self._mind: Mind | None = None
        self.brain: CallBrain | None = None
        self._voice: VoiceSession | None = None
        self._voice_opened = 0
        self._voice_opened_at = 0.0
        self._replacing: asyncio.Task | None = None
        self._closings: list[asyncio.Task] = []
        self._backlog: list[bytes] = []  # the caller's words while a new voice is on its way
        self._listeners: list[Listener] = []
        self._holding: Listener | None = None
        self._scribes: dict[str, Transcriber] = {}
        self._goodbye: Ending | None = None  # set when the call should end politely
        self._farewell_at = 0.0  # when the voice was asked to say goodbye
        self._words_after_goodbye = 0
        self._hold_until = 0.0
        self._caller_words_at = self._agent_words_at = 0.0
        self._task_open = False  # the voice asked the brain about the current exchange
        self._task_answered = False  # and has the answer: new words begin a new exchange
        self._exchange_seen = True
        self._keys = ""
        self._keys_at = 0.0
        self._warned = self._asked_there = False
        self._asked_at = 0.0
        self._background: set[asyncio.Task] = set()

    # What people see.

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "incoming": self.occasion.incoming,
            "number": self.occasion.number,
            "name": self.occasion.name,
            "task": self.occasion.task,
            "state": self.state,
            "holder": self.holder,
            "started_at": self.started_at,
            "answered_at": self.answered_at,
            "ended_at": self.ended_at,
            "ending": self.ending.code,
            "detail": self.ending.detail,
            "title": self.title,
            "summary": self.summary,
            "todo": self.todo,
            "messages": self.messages,
            "problems": self.problems,
            "cost": self.cost,
            "voice_seconds": round(self.voice_seconds),
            "lines": [line.as_dict() for line in self.transcript.lines],
        }

    @property
    def cost(self) -> float | None:
        """US dollars for the voice and the brain. The phone line itself is billed by Telnyx."""
        thinking = self._mind.cost(self.usage) if self._mind else 0.0
        return None if thinking is None else round(self._voice_cost + thinking, 4)

    def _changed(self, what: str = "state") -> None:
        self._on_change(self, what)

    def problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)
            self._changed()

    # The life of a call.

    async def run_incoming(self) -> None:
        leg = self.leg
        try:
            await leg.ring()
            briefing = self._spawn(self._brief())
            pick_up = time.monotonic() + self.profile.answer_after
            if await self._gave_up(pick_up - self._timing.voice_opens):
                return
            await briefing
            await self._open_voice(self._opening())
            if not await self._gave_up(pick_up) and await leg.answer(self.stream):
                await self._talk()
        except ServiceError as error:
            self.problem(str(error))
            await leg.reject(480)
            leg.ending = Ending("failed", str(error))
        finally:
            await self._finish()

    async def _brief(self) -> None:
        """The brain reads what the call is about. If it fails or is too slow, the voice gets it as it was written."""
        told = self.profile.knowledge
        if not (told or self.occasion.task or self.occasion.earlier):
            return
        try:
            self._mind = self._services.mind()
            work = brief(self._mind, self.occasion, told)
            self._briefed, usage = await asyncio.wait_for(work, self._timing.briefing)
            self.usage.add(usage)
        except (ServiceError, TimeoutError) as error:
            log.info("the voice begins without a briefing: %s", error or "it took too long")
        log.info("the greeting is in %s", self._briefed.language)

    async def _gave_up(self, until: float) -> bool:
        """Let the phone ring until then. True: the caller has hung up, or the person has."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.leg.ended.wait(), max(0.0, until - time.monotonic()))
        return self.leg.ended.is_set()

    async def run_outgoing(self, dial: Callable[[AudioStream], Awaitable[Leg]]) -> None:
        try:
            briefing = self._spawn(self._brief())
            self.leg = leg = await dial(self.stream)
            # The voice is made ready while the phone rings: whoever answers must not wait in silence.
            await _first(leg.ringing, leg.answered, leg.ended)
            if not leg.ended.is_set():
                await briefing
            if not leg.ended.is_set():
                await self._open_voice(self._opening())
                await _first(leg.answered, leg.ended)
            if leg.answered.is_set() and not leg.ended.is_set():
                await self._talk()
        except LineOffline as error:
            self.ending = Ending("failed", str(error))
        except ServiceError as error:
            self.problem(str(error))
            await self.leg.hang_up(Ending("failed", str(error)))
        finally:
            await self._finish()

    async def _talk(self) -> None:
        self.state, self.answered_at = "talking", time.time()
        self.transcript.start()
        self._mind = self._mind or self._services.mind()
        self.brain = CallBrain(
            self._mind, self.profile, self.occasion, self.tools, self.transcript, self._say, self._tell, self.problem
        )
        self.brain.start()
        self._changed()
        begun = time.monotonic()
        self._agent_words_at = begun  # silence is counted from here
        greeted = 0.0
        leg, timing = self.leg, self._timing
        while not leg.ended.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(leg.ended.wait(), timing.tick)
                break
            now = time.monotonic()
            if self.holder == "person":
                self._agent_words_at = now
                continue
            if not greeted:
                if now - begun >= timing.greet_after:
                    if self._voice:
                        self._voice.begin()
                    greeted = now
                continue
            if (
                not self.stream.first_agent_voice_at
                and now - greeted > timing.greeting_stall * self._services.voice.slowness
                and self._voice_opened < 3
            ):
                greeted = now
                self._replace_voice(self._opening())
            if self._goodbye:
                if await self._said_goodbye():
                    await leg.hang_up(self._goodbye)
                continue
            self._watch_exchange(now)
            await self._watch_time(now, begun)

    def _quiet_for(self, now: float) -> float:
        """Seconds since either side spoke."""
        spoken = max(self._caller_words_at, self._agent_words_at, self._asked_at, self.stream.agent_voice_at)
        # Words reach us a little after the sound. Sound that brings no words is a street, a television or music.
        sound = min(self.stream.caller_voice_at, spoken + self._timing.wordless)
        return max(0.0, now - max(spoken, sound) - self.stream.seconds_ahead)

    def _watch_exchange(self, now: float) -> None:
        """When the voice has answered by itself and both are quiet, the brain hears about it."""
        answered = self._agent_words_at >= self._caller_words_at
        enough = self._timing.exchange_over if answered else self._timing.unanswered
        if self._exchange_seen or self._quiet_for(now) < enough:
            return
        self._exchange_seen = True
        if not self._task_open:
            self.brain.overhear()
        self._task_open = False

    async def _watch_time(self, now: float, begun: float) -> None:
        timing, quiet = self._timing, self._quiet_for(now)
        if self.stream.packet_at and now - self.stream.packet_at > timing.no_packets:
            await self.leg.hang_up(Ending("failed", t("The sound of the call stopped.")))
            return
        self.brain.on_hold = now < self._hold_until
        if self._hold_until and now >= self._hold_until:
            self._hold_until = 0.0
            self.brain.overhear()
        if not self._hold_until and not self.brain.busy:
            if quiet > timing.still_there and self._asked_there:
                self._goodbye = Ending("silence")
                self._say_now(NOBODY_THERE)
                return
            if quiet > timing.still_there:
                self._asked_there = True
                self._asked_at = now
                self._say_now(STILL_THERE)
        limit = timing.longest_call
        if now - begun > limit:
            await self.leg.hang_up(Ending("time_limit"))
        elif now - begun > limit - timing.warn_before_limit and not self._warned:
            self._warned = True
            self._say_now(TIME_IS_UP)

    async def _said_goodbye(self) -> bool:
        """Wait until the last words have left the line. True: hang up now. False: the other person has more to say."""
        timing, begun = self._timing, time.monotonic()
        self._words_after_goodbye = 0
        while not self.leg.ended.is_set():
            await asyncio.sleep(timing.tick)
            now = time.monotonic()
            if self._goodbye is None or self._words_after_goodbye > 3:  # more than a "thank you, bye"
                self._goodbye = None
                return False
            if now - begun > timing.goodbye_lasts:
                return True
            if self.stream.agent_speaking(0.7) or self.stream.seconds_ahead > 0 or now - self._caller_words_at < 1.0:
                continue
            to_come = self.brain.busy or (self._farewell_at and self.stream.agent_voice_at < self._farewell_at)
            if not to_come or now - begun > timing.goodbye_starts:
                return True
        return True

    async def _finish(self) -> None:
        """Whatever happened, everything is closed and the call is written down."""
        self.state = "ended"
        self.ended_at = time.time()
        if self.leg and self.leg.ending:
            self.ending = self.leg.ending
        for listener in self._listeners:
            listener.push(255, b"")  # the end
        if self._replacing:
            self._replacing.cancel()
        for task in self._background:
            task.cancel()
        await self._stop_scribes()
        if self.brain:
            await self.brain.close()
            self.usage.add(self.brain.usage)
        self._close_voice()
        await asyncio.gather(self.stream.close(), *self._closings)
        self._changed()
        if self._mind and self.transcript.lines:
            try:
                note = await write_note(self._mind, self.occasion, self.transcript.text(), self._language)
                self.title, self.summary, self.todo = note.title, note.summary, note.todo
                self.usage.add(note.usage)
            except ServiceError as error:
                self.problem(t("The note about the call could not be written. {problem}", problem=error))
        if self._mind:
            await self._mind.close()
        self._changed("finished")

    # The voice.

    @property
    def _language(self) -> str:
        return texts.IN_ENGLISH[self._services.language]

    def _opening(self) -> str:
        return opening(self.profile, self._briefed)

    async def _open_voice(self, first_words: str) -> None:
        service = self._services.voice
        setup = VoiceSetup(
            instructions=voice_instructions(self.profile, self._briefed, self.tools, service.id),
            first_words=first_words,
            voice=service.speaker(self.profile.voice),
            codec=self.leg.codec,
            language=self._briefed.language,
            history=self.transcript.history(),
        )
        voice: VoiceSession

        def current(action: Callable) -> Callable:
            """A replaced session may still send something. Only the current one counts."""
            return lambda *arguments: action(*arguments) if self._voice is voice else None

        events = VoiceEvents(
            on_audio=current(self.stream.play),
            on_interrupted=current(self.stream.silence_agent),
            on_caller_words=current(self._caller_said),
            on_agent_words=current(self._agent_said),
            on_task=current(self._task_created),
            on_lost=current(self._voice_lost),
        )
        voice = service.session(self._services.voice_key, setup, events, service.url)
        self._voice_opened += 1
        self._voice_opened_at = time.monotonic()
        await voice.open()
        self._voice = voice
        for frame in self._backlog:
            voice.hear(frame)
        self._backlog.clear()

    def _close_voice(self) -> None:
        """Let the current session go. It closes on its own time, so that nobody waits for it."""
        voice, self._voice = self._voice, None

        async def close() -> None:
            await voice.close()
            self.voice_seconds += voice.seconds
            self._voice_cost += voice.cost

        if voice:
            self._closings.append(asyncio.create_task(close(), name="close-voice"))

    def _voice_lost(self, reason: str) -> None:
        log.warning("the voice was lost: %s", reason)
        if reason == "content":
            company = self._services.voice.company
            self.problem(t("{service} ended the voice because of its content rules.", service=company))
        if self.state == "talking" and self.holder == "agent":
            self._replace_voice(RESUMED)

    def _replace_voice(self, first_words: str) -> None:
        if self._replacing and not self._replacing.done():
            return
        self._replacing = asyncio.create_task(self._new_voice(first_words), name="new-voice")

    async def _new_voice(self, first_words: str) -> None:
        """A new session that knows the conversation so far."""
        self.stream.silence_agent()
        self._close_voice()
        if time.monotonic() - self._voice_opened_at > 120:  # it worked well for a while: count anew
            self._voice_opened = 0
        while self._voice_opened < VOICE_ATTEMPTS:
            try:
                await self._open_voice(first_words)
                self._voice.begin()
                if self._goodbye:
                    self._farewell_at = time.monotonic()
                return
            except ServiceError as error:
                self.problem(str(error))
                await asyncio.sleep(0.5)
        await self.leg.hang_up(Ending("failed", t("The voice was lost.")))

    def _say_now(self, text: str) -> None:
        self._say(text, None)

    def _say(self, text: str, task: str | None) -> None:
        self._task_answered = self._task_answered or bool(task)
        if self._voice and self.holder == "agent":
            self._voice.say(text, task)
            if self._goodbye:
                self._farewell_at = time.monotonic()

    def _tell(self, text: str, task: str | None) -> None:
        self._task_answered = self._task_answered or bool(task)
        if self._voice:
            self._voice.tell(text, task)

    # What the voice reports.

    def _caller_said(self, words: str) -> None:
        if words.strip():
            self._caller_words_at = time.monotonic()
            self._exchange_seen = self._asked_there = False
            if self._task_answered:
                self._task_open = self._task_answered = False
            self._words_after_goodbye += len(words.split())
            if self._hold_until:  # music has no words: somebody is there
                self._hold_until = 0.0
        if self.brain:
            self.brain.last_words = time.monotonic()
        self.transcript.add(CALLER, words)

    def _agent_said(self, words: str) -> None:
        if words.strip():
            self._agent_words_at = time.monotonic()
        self.transcript.add(AGENT, words)

    def _task_created(self, task: str, request: str) -> None:
        self._task_open, self._task_answered = True, False
        if self.brain:
            self.brain.ask(task, request)

    # The sound.

    def _from_caller(self, frame: bytes) -> None:
        for listener in self._listeners:
            listener.push(0, frame)
        if self.holder == "person":
            if CALLER in self._scribes:
                self._scribes[CALLER].hear(frame)
        elif self._voice:
            self._voice.hear(frame)
        else:
            self._backlog = [*self._backlog[-250:], frame]

    def _to_caller(self, frame: bytes) -> None:
        for listener in self._listeners:
            listener.push(1, frame)
        if self.holder == "person" and PERSON in self._scribes:
            self._scribes[PERSON].hear(frame)

    def _key_pressed(self, digit: str) -> None:
        now = time.monotonic()
        self._keys = self._keys + digit if now - self._keys_at < 3 else digit
        self._keys_at = now

        async def report(keys: str) -> None:
            await asyncio.sleep(2.0)
            if keys == self._keys and self.brain:
                self._tell(f"The other person pressed keys on the phone: {keys}", None)
                self.transcript.add(CALLER, f" [pressed {keys}] ")
                self.brain.overhear()

        self._spawn(report(self._keys))

    def _spawn(self, work: Awaitable) -> asyncio.Future:
        task = asyncio.ensure_future(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    # A person listens in or takes the call over.

    def add_listener(self) -> Listener:
        listener = Listener()
        self._listeners.append(listener)
        return listener

    async def remove_listener(self, listener: Listener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)
        if self._holding is listener:  # the browser was closed: the other person must not be left alone
            await self.give_back(listener)

    async def take(self, listener: Listener) -> bool:
        """The person speaks from now on. The agent is gone from the line until the call is given back."""
        if self.state != "talking" or self.holder == "person":
            return False
        self.holder, self._holding = "person", listener
        self._goodbye, self._hold_until = None, 0.0
        self.stream.set_agent_open(False)
        if self._replacing:
            self._replacing.cancel()
        service = self._services.voice
        for who in (CALLER, PERSON):
            scribe = service.transcriber(
                self._services.voice_key,
                self.leg.codec,
                lambda words, who=who: self.transcript.add(who, words),
                service.transcribe_url,
            )
            scribe.start()
            self._scribes[who] = scribe
        self._close_voice()
        self._changed()
        return True

    async def give_back(self, listener: Listener) -> bool:
        if self.holder != "person" or self._holding is not listener or self.state != "talking":
            return False
        self._holding = None
        await self._stop_scribes()
        self.holder = "agent"
        self.stream.set_agent_open(True)
        self._voice_opened = 0
        self._changed()
        self._replacing = None
        self._replace_voice(returned(self.profile))
        return True

    def speak(self, listener: Listener, audio: bytes) -> None:
        """The person's microphone, already in the codec of the line."""
        if self._holding is listener:
            self.stream.play_person(audio)

    async def _stop_scribes(self) -> None:
        scribes, self._scribes = list(self._scribes.values()), {}
        await asyncio.gather(*(scribe.close() for scribe in scribes))
        self._voice_cost += sum(scribe.seconds for scribe in scribes) / 60 * self._services.voice.transcribe_minute

    async def hang_up(self) -> None:
        """The person ends the call from the screen."""
        if self.leg:
            await self.leg.hang_up(Ending("hung_up"))

    # What the brain can do in every call.

    def _call_tools(self) -> list[Tool]:
        async def end_call() -> str:
            self._goodbye, self._farewell_at = Ending("agent_hung_up"), 0.0
            return "The call ends as soon as the goodbye has been said."

        async def take_message(message: str) -> str:
            self.messages.append(message)
            self._changed()
            return "The message is saved and will be passed on."

        async def wait_on_hold() -> str:
            self._hold_until = time.monotonic() + self._timing.longest_hold
            self._tell("You are on hold. Stay completely silent until a person speaks to you.", None)
            return "Waiting. You will be asked again when somebody speaks, or when it has taken too long."

        async def press_keys(keys: str) -> str:
            pressed = self.stream.press(str(keys))
            return f"Pressed {pressed}." if pressed else "Not done: only 0-9, * and # can be pressed."

        return [
            Tool("end_call", "End the call. Use it together with a goodbye", end_call),
            Tool(
                "take_message",
                f"Take a message for {OWNER}. Include who it is from and how to reach them. "
                f"Write it in {self._language}, whatever language is spoken",
                take_message,
                {"message": {"type": "string", "description": "The complete message in your own words"}},
                ("message",),
            ),
            Tool("wait_on_hold", "Wait silently while on hold or in a queue", wait_on_hold),
            Tool(
                "press_keys",
                "Press keys on the phone, for recorded menus",
                press_keys,
                {"keys": {"type": "string", "description": "The keys in order, for example 1 or 4321#"}},
                ("keys",),
            ),
        ]


async def _first(*events: asyncio.Event) -> None:
    waits = [asyncio.create_task(event.wait()) for event in events]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
