"""The brain during a call. It reads the transcript, uses the tools and tells the voice what to say."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable

from ..errors import ServiceError
from ..profile import Profile
from ..voice.transcript import Transcript
from .llm import Usage
from .mind import Mind, Talk
from .prompts import CANNOT_CHECK, Occasion, brain_system, brain_turn
from .tools import Tool

log = logging.getLogger(__name__)

_SETTLE = 0.35  # seconds without new words before the transcript is read
_SETTLE_LIMIT = 1.0
_ANSWER = re.compile(r"^\W*(SAY|NOTE|NOTHING)\b[:\s]*", re.IGNORECASE)


class CallBrain:
    """`say` and `tell` reach the voice. Work is done one piece at a time: a new question waits for the previous answer, so
    that no action is carried out twice."""

    def __init__(
        self,
        mind: Mind,
        profile: Profile,
        occasion: Occasion,
        tools: list[Tool],
        transcript: Transcript,
        say: Callable[[str, str | None], None],
        tell: Callable[[str, str | None], None],
        on_problem: Callable[[str], None],
    ) -> None:
        self._transcript = transcript
        self._say, self._tell, self._on_problem = say, tell, on_problem
        self._talk: Talk = mind.talk(brain_system(profile, occasion), tools, quick=True)
        self._read_to = 0  # lines of the transcript the brain has seen
        self._read_length = 0  # characters it has seen of the last of them
        self._tasks: list[tuple[str, str]] = []
        self._overheard = False
        self._wake = asyncio.Event()
        self._runner: asyncio.Task | None = None
        self._started = time.monotonic()
        self.last_words = 0.0  # when the transcript last grew; the call keeps it up to date
        self.on_hold = False
        self.busy = False

    @property
    def usage(self) -> Usage:
        return self._talk.usage

    def start(self) -> None:
        self._started = time.monotonic()
        self._runner = asyncio.create_task(self._run(), name="brain")

    async def close(self) -> None:
        if self._runner:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        await self._talk.close()

    def ask(self, task: str, request: str = "") -> None:
        """The voice needs an answer; the other person is waiting. `request`: what for, if the voice says so."""
        self._tasks.append((task, request))
        self._wake.set()

    def overhear(self) -> None:
        """The voice handled an exchange alone. The brain looks at it in case something is needed."""
        self._overheard = True
        self._wake.set()

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._tasks or self._overheard:
                await self._settle()
                tasks, self._tasks, self._overheard = self._tasks, [], False
                lines = self._new_lines()
                if not tasks and not lines:
                    continue
                self.busy = True
                try:
                    await self._answer(*(tasks[-1] if tasks else (None, "")), lines)
                finally:
                    self.busy = False

    async def _settle(self) -> None:
        """The words that led to the question may still be on their way. Wait for them, but not long."""
        begun = time.monotonic()
        while time.monotonic() - begun < _SETTLE_LIMIT and time.monotonic() - self.last_words < _SETTLE:
            await asyncio.sleep(0.05)

    def _new_lines(self) -> str:
        lines = self._transcript.lines
        found = []
        for index in range(max(0, self._read_to - 1), len(lines)):
            line = lines[index]
            text = line.text[self._read_length :] if index == self._read_to - 1 else line.text
            if text.strip():
                mark = "(goes on) " if index == self._read_to - 1 else ""
                found.append(f"{line.who}: {mark}{text.strip()}")
        self._read_to = len(lines)
        self._read_length = len(lines[-1].text) if lines else 0
        return "\n".join(found)

    async def _answer(self, task: str | None, request: str, lines: str) -> None:
        elapsed = time.monotonic() - self._started
        begun = time.monotonic()
        try:
            text = await self._talk.turn(brain_turn(lines, task is not None, elapsed, self.on_hold, request))
        except ServiceError as error:
            log.warning("the brain could not answer: %s", error)
            self._on_problem(str(error))
            if task:
                self._say(CANNOT_CHECK, task)
            return
        kind, words = read_answer(text, waiting=task is not None)
        why = "the voice asked" if task else "it only listened"
        log.info("the brain answered in %.1f s (%s): %s", time.monotonic() - begun, why, kind)
        if kind == "say" and words:
            self._say(words, task)
        elif kind == "note" and words:
            self._tell(words, task)
        elif task:
            self._tell("Nothing to add. Go on with the conversation.", task)


def read_answer(text: str, waiting: bool) -> tuple[str, str]:
    """What the brain wants: ("say", words), ("note", fact) or ("nothing", "")."""
    match = _ANSWER.match(text)
    if not match:  # it forgot the form: words for a waiting person are still words
        return ("say", text.strip()) if waiting and text.strip() else ("nothing", "")
    kind, words = match[1].lower(), text[match.end() :].strip()
    # Several answers in one: the first one of each kind is enough.
    words = re.split(r"\n\s*(?:SAY|NOTE|NOTHING)\b", words)[0].strip()
    return ("nothing", "") if kind == "nothing" else (kind, words)
