"""The languages of the program. Every text the person can read must be there in each of them."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from weyvox_phone_agent import texts
from weyvox_phone_agent.voice.services import SERVICES

SOURCE = Path(texts.__file__).parent
_IN_THE_PAGE = re.compile(r'\b(?:t|parts)\(\s*("(?:[^"\\]|\\.)*")')


def used() -> set[str]:
    """Every English text that is translated somewhere."""
    found = {voice.origin for service in SERVICES.values() for voice in service.voices if voice.origin}
    found.add("another AI agent")  # how the server for other agents introduces them
    for file in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "t":
                found |= {
                    part.value
                    for part in ast.walk(node.args[0])
                    if isinstance(part, ast.Constant) and isinstance(part.value, str)
                }
    for file in (SOURCE / "web" / "static" / "js").glob("*.js"):
        found |= {json.loads(text) for text in _IN_THE_PAGE.findall(file.read_text("utf-8"))}
    for file in (SOURCE / "web" / "static").glob("*.html"):
        found |= set(re.findall(r"\{\{(.+?)\}\}", file.read_text("utf-8"))) - {"language"}
    return found


def _names(text: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", text))


@pytest.mark.parametrize("code", [code for code in texts.LANGUAGES if code != texts.ENGLISH])
def test_nothing_is_left_in_english(code):
    translations = json.loads((texts.FOLDER / f"{code}.json").read_text("utf-8"))
    wanted = used()
    assert wanted - set(translations) == set(), "without a translation"
    assert set(translations) - wanted == set(), "not used any more"
    for text, translation in translations.items():
        assert translation.strip() == translation != "", text
        assert _names(text) == _names(translation), text
        if text != "Southern U.S.":
            assert text.endswith(".") == translation.endswith("."), text


def test_the_best_language_of_a_browser():
    assert texts.match("uk-UA,uk;q=0.9,en-US;q=0.8") == "uk"
    assert texts.match("pl,de;q=0.5,fr;q=0.7") == "fr"
    assert texts.match("pl-PL,*;q=0.1") == texts.match("") == "en"
    assert texts.of_this_computer() in texts.LANGUAGES


def test_the_models_are_told_every_language_of_the_page():
    assert set(texts.LANGUAGES) == set(texts.IN_ENGLISH)
