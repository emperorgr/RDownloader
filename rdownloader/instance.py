"""A single background GUI instance, guarded by a localhost socket."""

from __future__ import annotations

import os
import socket

DEFAULT_PORT = 47615


class SingleInstance:
    """Holds a listening socket for the lifetime of the process."""

    def __init__(self, port: int | None = None) -> None:
        if port is None:
            port = int(os.environ.get("RDOWNLOADER_INSTANCE_PORT", DEFAULT_PORT))
        self.port = port
        self._socket: socket.socket | None = None

    def acquire(self) -> bool:
        if self._socket is not None:
            return True
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", self.port))
            sock.listen(1)
        except OSError:
            sock.close()
            return False
        self._socket = sock
        return True

    def release(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            finally:
                self._socket = None

    def __enter__(self) -> "SingleInstance":
        return self

    def __exit__(self, *args) -> None:  # noqa: ANN002
        self.release()
