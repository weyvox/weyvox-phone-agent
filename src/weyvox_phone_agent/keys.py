"""Where the keys are kept.

The first choice is the system's own safe place: Windows Credential Manager, the macOS Keychain or the Secret Service on
Linux. Where there is none (a server, a container), keys go into a file that only this user can read, and the settings page
says so. A key set as an environment variable wins over both and is never stored.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path

import keyring
import keyring.errors

log = logging.getLogger(__name__)

_SERVICE = "weyvox-phone-agent"
ENVIRONMENT = {
    "telnyx": "TELNYX_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google": "GEMINI_API_KEY",
    "brain": "BRAIN_API_KEY",
}


class KeyStore:
    def __init__(self, folder: Path, use_system: bool = True) -> None:
        self._file = folder / "keys.json"
        self._system = use_system and self._system_works()
        self._cache: dict[str, str] = {}

    @staticmethod
    def _system_works() -> bool:
        if os.environ.get("PHONE_AGENT_KEYS") == "file":
            return False
        try:
            keyring.set_password(_SERVICE, "check", "1")
            works = keyring.get_password(_SERVICE, "check") == "1"
            keyring.delete_password(_SERVICE, "check")
        except Exception as error:  # noqa: BLE001 - every system fails in its own way
            log.info("no system key store: %s", type(error).__name__)
            return False
        return works

    @property
    def place(self) -> str:
        """For the settings page."""
        return "system" if self._system else "file"

    def from_environment(self, name: str) -> bool:
        return bool(os.environ.get(ENVIRONMENT.get(name, ""), ""))

    def get(self, name: str) -> str:
        if self.from_environment(name):
            return os.environ[ENVIRONMENT[name]].strip()
        if name not in self._cache:
            stored = keyring.get_password(_SERVICE, name) if self._system else self._read().get(name)
            self._cache[name] = stored or ""
        return self._cache[name]

    def set(self, name: str, value: str) -> None:
        """Store a key; an empty value removes it."""
        self._cache[name] = value
        if self._system:
            if value:
                keyring.set_password(_SERVICE, name, value)
            else:
                with contextlib.suppress(keyring.errors.PasswordDeleteError):
                    keyring.delete_password(_SERVICE, name)
            return
        keys = self._read()
        if value:
            keys[name] = value
        else:
            keys.pop(name, None)
        self._write(keys)

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self._file.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, keys: dict[str, str]) -> None:
        temporary = self._file.with_suffix(".new")
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(keys, file)
        temporary.replace(self._file)
