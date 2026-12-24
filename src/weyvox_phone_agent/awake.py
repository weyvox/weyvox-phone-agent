"""Keeps the computer awake while a call is going on. Between calls its own settings apply."""

from __future__ import annotations

import ctypes
import logging
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001
# Each of them holds the computer awake as long as `cat` runs, and `cat` ends with this program or with `off`.
_HOLDERS = {
    "darwin": ["caffeinate", "-i", "cat"],
    "linux": ["systemd-inhibit", "--what=idle", "--who=Weyvox Phone Agent", "--why=A phone call", "cat"],
}


class Awake:
    def __init__(self) -> None:
        self._holder: subprocess.Popen | None = None

    def on(self) -> None:
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetThreadExecutionState(_CONTINUOUS | _SYSTEM_REQUIRED)
            return
        command = _HOLDERS.get(sys.platform)
        if self._holder or not command or not shutil.which(command[0]):
            return
        try:
            self._holder = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError as error:
            log.info("the computer may fall asleep during the call: %s", error)

    def off(self) -> None:
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetThreadExecutionState(_CONTINUOUS)
        elif self._holder:
            holder, self._holder = self._holder, None
            holder.terminate()
            holder.stdin.close()
            holder.wait()
