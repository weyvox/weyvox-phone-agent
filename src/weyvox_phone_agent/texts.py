"""The languages of the program: its page, its messages and the notes about calls.

The English text is the key of its translation, so the code shows what the person reads. The translations are in
`locales/<code>.json`, and the page uses the same files. How to add a language is in CONTRIBUTING.md.
"""

from __future__ import annotations

import functools
import json
import locale
import os
import sys
from pathlib import Path

FOLDER = Path(__file__).parent / "locales"
ENGLISH = "en"
LANGUAGES = {
    ENGLISH: "English",
    "uk": "Українська",
    "fr": "Français",
    "ru": "Русский",
    "de": "Deutsch",
    "es": "Español",
    "nl": "Nederlands",
}
IN_ENGLISH = {  # for the models: what the agent writes its notes in
    ENGLISH: "English",
    "uk": "Ukrainian",
    "fr": "French",
    "ru": "Russian",
    "de": "German",
    "es": "Spanish",
    "nl": "Dutch",
}

_chosen = ENGLISH  # the program serves one person, so it has one language at a time


def language() -> str:
    return _chosen


def choose(code: str) -> None:
    global _chosen
    if code not in LANGUAGES:
        raise ValueError(t("Choose a language from the list."))
    _chosen = code


def t(text: str, /, **values: object) -> str:
    """The text in the language of the program, with the values in place of {their names}."""
    text = _translations(_chosen).get(text, text)
    return text.format(**values) if values else text


@functools.cache
def _translations(code: str) -> dict[str, str]:
    return {} if code == ENGLISH else json.loads((FOLDER / f"{code}.json").read_text("utf-8"))


def match(wanted: str) -> str:
    """The best language for an Accept-Language header or a single tag such as uk-UA."""
    tags = []
    for part in wanted.split(","):
        tag, _, weight = part.partition(";q=")
        try:
            tags.append((-float(weight or 1), tag.strip().lower().split("-")[0]))
        except ValueError:
            continue
    return next((tag for _, tag in sorted(tags, key=lambda item: item[0]) if tag in LANGUAGES), ENGLISH)


def of_this_computer() -> str:
    """The language of the system, for the first words in the program's window."""
    if sys.platform == "win32":
        import ctypes

        name = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    else:
        name = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return match(name.split(".")[0].replace("_", "-"))
