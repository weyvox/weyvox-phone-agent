"""The note about a finished call."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .llm import Usage
from .mind import Mind
from .prompts import SUMMARY, Occasion


@dataclass(frozen=True)
class Note:
    title: str
    summary: str
    todo: str
    usage: Usage


async def write_note(mind: Mind, occasion: Occasion, transcript: str, language: str) -> Note:
    """`language` is the one the person reads, which need not be the one of the call."""
    talk = mind.talk(SUMMARY.format(language=language), [], quick=False)
    try:
        text = await talk.turn(f"{occasion.describe()}\n\n<transcript>\n{transcript}\n</transcript>")
    finally:
        await talk.close()
    return read_note(text, talk.usage)


def read_note(text: str, usage: Usage) -> Note:
    fields = read_fields(text, "TITLE", "SUMMARY", "TODO")
    summary = fields["SUMMARY"] or ("" if fields["TITLE"] else text.strip())
    return Note(fields["TITLE"][:120], summary, fields["TODO"], usage)


def read_fields(text: str, *names: str) -> dict[str, str]:
    """An answer in the form NAME: value. A field that is missing, or says "none", is empty."""
    fields, name = dict.fromkeys(names, ""), "|".join(names)
    for found, value in re.findall(rf"({name}):[ \t]*(.*?)(?=\n\s*(?:{name}):|\Z)", text, re.DOTALL):
        fields[found] = fields[found] or value.strip()
    return {key: "" if value.strip(" .\"'").lower() in ("none", "nothing") else value for key, value in fields.items()}
