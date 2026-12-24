"""Errors that are shown to the person: always a sentence about what happened and, where possible, what to do."""

from __future__ import annotations

import json

from .texts import t


class ServiceError(Exception):
    """An outside service refused or could not be reached."""

    def __init__(self, message: str, status: int = 0, code: str = "", said: str = "") -> None:
        super().__init__(message)
        self.status = status  # the HTTP status, 0 if there was none
        self.code = code
        self.said = said  # the service's own words

    @classmethod
    def http(cls, service: str, status: int, body: bytes | str) -> ServiceError:
        code, said = _read(body)
        if status == 400 and "api key" in said.lower():  # how Google says it
            status = 401
        if status in (401, 403) and code not in ("insufficient_quota",):
            message = (
                t("{service} did not accept the key.", service=service)
                if status == 401
                else t("{service} refused access.", service=service)
            )
        elif code == "insufficient_quota" or status == 402:
            message = t("The {service} account has no credit left.", service=service)
        elif status == 429:
            message = t("{service} is limiting requests at the moment. Try again shortly.", service=service)
        elif status >= 500:
            message = t(
                "{service} has a problem on its side ({status}). Try again shortly.", service=service, status=status
            )
        else:
            message = t("{service} refused the request ({status}).", service=service, status=status)
        return cls(with_words(message, said if status != 401 and status < 500 else ""), status, code, said)


def with_words(message: str, said: str) -> str:
    """The message, and after it what the service said in its own words."""
    return t("{message} It said: {said}", message=message, said=said) if said else message


def _read(body: bytes | str) -> tuple[str, str]:
    """The code and the message in the error formats of the services this program talks to."""
    try:
        data = json.loads(body)
    except ValueError:
        return "", ""
    if isinstance(data, list) and data:  # Google sends a list
        data = data[0]
    if not isinstance(data, dict):
        return "", ""
    if isinstance(errors := data.get("errors"), list) and errors:  # Telnyx
        first = errors[0]
        return str(first.get("code") or ""), str(first.get("detail") or first.get("title") or "")[:300]
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or error.get("type") or error.get("status") or ""), str(
            error.get("message") or ""
        )[:300]
    return "", str(error or data.get("message") or "")[:300]
