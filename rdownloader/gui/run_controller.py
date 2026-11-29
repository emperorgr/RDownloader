"""Small idle/scanning/downloading/stopping state machine for the GUI."""

from __future__ import annotations

import threading
from enum import Enum


class RunState(str, Enum):
    IDLE = "idle"
    SCANNING = "scanning"
    DOWNLOADING = "downloading"
    STOPPING = "stopping"


class RunController:
    """Track the current run phase without touching Tk widgets."""

    def __init__(self) -> None:
        self._state = RunState.IDLE
        self._lock = threading.Lock()

    @property
    def state(self) -> RunState:
        with self._lock:
            return self._state

    @property
    def busy(self) -> bool:
        return self.state in (RunState.SCANNING, RunState.DOWNLOADING,
                              RunState.STOPPING)

    def begin_scan(self) -> None:
        with self._lock:
            self._state = RunState.SCANNING

    def begin_download(self) -> None:
        with self._lock:
            self._state = RunState.DOWNLOADING

    def request_stop(self) -> bool:
        with self._lock:
            if self._state in (RunState.SCANNING, RunState.DOWNLOADING):
                self._state = RunState.STOPPING
                return True
            return False

    def finish(self) -> None:
        with self._lock:
            self._state = RunState.IDLE
