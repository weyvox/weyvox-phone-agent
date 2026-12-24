"""Phone numbers: reading what people type, and refusing what must never be dialled by a machine."""

from __future__ import annotations

import re

from .texts import t


class NumberError(ValueError):
    """Not a number this program will call. The text is for the person."""


def normalize(text: str) -> str:
    """An international number such as +33639981234. Raises `NumberError`."""
    cleaned = re.sub(r"[\s().\-/\u00a0\u2010-\u2015]", "", text.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if not cleaned.startswith("+"):
        raise NumberError(t("Write the number in the international form, with + and the country code."))
    digits = cleaned[1:]
    if not digits.isdigit():
        raise NumberError(t("This does not look like a phone number."))
    if len(digits) < 8:  # emergency services and short codes
        raise NumberError(t("Short and emergency numbers cannot be called."))
    if len(digits) > 15 or digits[0] == "0":
        raise NumberError(t("This does not look like an international phone number."))
    return "+" + digits
