"""The written record of a call, built from fragments that arrive while people speak."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

CALLER, AGENT, PERSON = "caller", "agent", "person"  # person: the owner, after taking the call over

_SAME_BREATH = 1.0  # seconds: words this close go on in the speaker's line although the other said "mm-hmm" in between
_MM_HMM = 3  # words at most
_NEW_LINE_AFTER = 6.0  # seconds of silence after which the same speaker starts a new line


@dataclass
class Line:
    who: str
    text: str
    at: float  # seconds from the start of the call
    updated: float

    def as_dict(self) -> dict:
        return {"who": self.who, "text": self.text.strip(), "at": round(self.at, 1)}


class Transcript:
    """`on_change` gets the number of the line that was added or extended, and the line."""

    def __init__(
        self, on_change: Callable[[int, Line], None] | None = None, clock: Callable[[], float] = time.monotonic
    ):
        self._clock, self._started = clock, clock()
        self._on_change = on_change
        self.lines: list[Line] = []

    def start(self) -> None:
        self._started = self._clock()

    def add(self, who: str, words: str) -> None:
        """A fragment exactly as it came, with its own spaces."""
        if not words:
            return
        now = self._clock() - self._started
        index = self._open_line(who, now)
        if index is None:
            if not words.strip():
                return
            self.lines.append(Line(who, words.lstrip(), now, now))
            index = len(self.lines) - 1
        else:
            line = self.lines[index]
            line.text, line.updated = line.text + words, now
        if self._on_change:
            self._on_change(index, self.lines[index])

    def _open_line(self, who: str, now: float) -> int | None:
        if not self.lines:
            return None
        last = len(self.lines) - 1
        if self.lines[last].who == who:
            return last if now - self.lines[last].updated < _NEW_LINE_AFTER else None
        before = self.lines[last - 1] if last else None
        if before and before.who == who and now - before.updated < _SAME_BREATH:
            return last - 1 if len(self.lines[last].text.split()) <= _MM_HMM else None
        return None

    def text(self, since: int = 0) -> str:
        """Lines as plain text, from line number `since`."""
        return "\n".join(f"{line.who}: {line.text.strip()}" for line in self.lines[since:])

    def history(self, limit: int = 60, characters: int = 14_000) -> list[dict[str, str]]:
        """The end of the conversation in the form a new voice session starts with. The owner spoke for the agent's side."""
        chosen, used = [], 0
        for line in reversed(self.lines[-limit:]):
            used += len(line.text)
            if used > characters:
                break
            chosen.append({"role": CALLER if line.who == CALLER else AGENT, "text": line.text.strip()})
        return chosen[::-1]
