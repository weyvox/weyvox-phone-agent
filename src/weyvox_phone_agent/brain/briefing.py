"""What the brain tells the voice before a call, while the phone rings."""

from __future__ import annotations

from dataclasses import replace

from ..countries import find_language
from .llm import Usage
from .mind import Mind
from .prompts import BRIEFING, Occasion
from .summary import read_fields


async def brief(mind: Mind, occasion: Occasion, knowledge: str) -> tuple[Occasion, Usage]:
    """The occasion as the voice gets it: in English, because a voice falls into the language of what it reads, and with the
    language to greet in, if the owner has named one."""
    talk = mind.talk(BRIEFING, [], quick=True)
    try:
        text = await talk.turn(
            f"<purpose>\n{occasion.task}\n</purpose>\n<told>\n{knowledge}\n</told>\n<earlier>\n{occasion.earlier}\n</earlier>"
        )
    finally:
        await talk.close()
    said = read_fields(text, "LANGUAGE", "USUALLY", "PURPOSE", "EARLIER")
    language = _ordered(said["LANGUAGE"], occasion.task) or _ordered(said["USUALLY"], knowledge) or occasion.language
    briefed = replace(
        occasion,
        language=language,
        task=said["PURPOSE"] if occasion.task and said["PURPOSE"] else occasion.task,
        earlier=said["EARLIER"] if occasion.earlier and said["EARLIER"] else occasion.earlier,
    )
    return briefed, talk.usage


def _ordered(answer: str, note: str) -> str:
    """A small model likes to name the language it reads. It is believed only if it shows where the owner asked for it."""
    language, _, order = answer.partition("|")
    order = order.strip(" .\"'").lower()
    return find_language(language) if order and order in note.lower() else ""
