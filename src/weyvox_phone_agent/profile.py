"""Who the agent is and how it behaves: everything about it that the person sets on the page."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields

from .texts import t
from .voice.services import VOICES

ANSWER_AFTER = (0, 5, 10, 20, 30)  # seconds that an incoming call may ring before the agent answers


@dataclass(frozen=True)
class Profile:
    name: str = ""
    says_ai: bool = True  # introduces itself as an AI. Asked about it, it tells the truth either way
    voice: str = ""  # one of the chosen service; empty until the person has chosen it
    answer_calls: bool = True
    answer_after: int = 0  # one of `ANSWER_AFTER`
    knowledge: str = ""  # what the person told it in the chat to remember, a fact on each line

    @property
    def complete(self) -> bool:
        """Whether the agent has what every agent needs."""
        return bool(self.name and self.voice)

    def as_dict(self) -> dict:
        return asdict(self)

    def changed(self, values: dict) -> Profile:
        """A copy with new values, each checked. Raises `ValueError` with a sentence for the person."""
        known = {item.name: item.type for item in fields(self)}
        merged = self.as_dict()
        for key, value in values.items():
            if key not in known:
                continue
            if known[key] == "str":
                value = str(value).strip()
            elif known[key] == "bool":
                value = bool(value)
            else:
                value = int(value)
            merged[key] = value
        new = Profile(**merged)
        if len(new.name) > 60:
            raise ValueError(t("The name is too long."))
        if new.voice and new.voice not in VOICES:
            raise ValueError(t("Choose a voice from the list."))
        if new.answer_after not in ANSWER_AFTER:
            raise ValueError(t("Choose how quickly the agent answers."))
        return new
