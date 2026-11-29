"""Small threaded HTTP fixture for deterministic network-behaviour tests."""

from __future__ import annotations

import http.server
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        """Interrupted transfers close their socket; that is expected here."""


class FakeServer:
    """Serve one mutable file with optional fault injection.

    ``retry_count``, ``truncate_count`` and ``disconnect_count`` apply to the
    next GET requests; set ``retry_after`` to the header value to send with a
    ``429`` response.
    """

    def __init__(self, content: bytes, *, etag: str = '"v1"',
                 last_modified: str = "Wed, 21 Oct 2015 07:28:00 GMT",
                 chunk_size: int = 64 * 1024, chunk_delay: float = 0.0,
                 retry_count: int = 0, retry_after: str = "1",
                 truncate_count: int = 0,
                 disconnect_count: int = 0) -> None:
        self.content = content
        self.etag = etag
        self.last_modified = last_modified
        self.chunk_size = max(1, int(chunk_size))
        self.chunk_delay = max(0.0, float(chunk_delay))
        self.retry_count = max(0, int(retry_count))
        self.retry_after = str(retry_after)
        self.truncate_count = max(0, int(truncate_count))
        self.disconnect_count = max(0, int(disconnect_count))
        self.requests: list[RecordedRequest] = []
        self.lock = threading.Lock()
        self._httpd = _Server(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}/"

    def record(self, method: str, path: str, headers) -> None:  # noqa: ANN001
        with self.lock:
            self.requests.append(RecordedRequest(method, path, dict(headers)))

    def ranges(self) -> list[dict[str, str]]:
        with self.lock:
            return [request.headers for request in self.requests
                    if "Range" in request.headers]

    def clear(self) -> None:
        with self.lock:
            self.requests.clear()

    def start(self) -> FakeServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def __enter__(self) -> FakeServer:
        return self.start()

    def __exit__(self, *exc_info) -> None:  # noqa: ANN002
        self.stop()

    def _consume(self, attribute: str) -> bool:
        with self.lock:
            if getattr(self, attribute) <= 0:
                return False
            setattr(self, attribute, getattr(self, attribute) - 1)
            return True

    def _validator_matches(self, value: str | None) -> bool:
        if not value:
            return True
        return value in (self.etag, self.last_modified)

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        state = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

            def do_HEAD(self) -> None:
                self._serve(head_only=True)

            def do_GET(self) -> None:
                self._serve(head_only=False)

            def _serve(self, head_only: bool) -> None:
                state.record(self.command, self.path, self.headers)

                if not head_only and state._consume("retry_count"):
                    body = b"retry later"
                    self.send_response(429)
                    self.send_header("Retry-After", state.retry_after)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                content = state.content
                start = 0
                ranged = False
                range_header = self.headers.get("Range") or ""
                if range_header.startswith("bytes="):
                    try:
                        start = int(range_header[6:].split("-", 1)[0] or 0)
                    except ValueError:
                        start = 0
                    ranged = state._validator_matches(self.headers.get("If-Range"))

                if ranged and start >= len(content):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(content)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                body = content[start:] if ranged else content
                self.send_response(206 if ranged else 200)
                if ranged:
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(content) - 1}/{len(content)}")
                self.send_header("ETag", state.etag)
                self.send_header("Last-Modified", state.last_modified)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if head_only:
                    return

                if state._consume("truncate_count"):
                    self._write(body[:max(1, len(body) // 2)])
                    self.close_connection = True
                    return
                if state._consume("disconnect_count"):
                    self._write(body[:max(1, len(body) // 4)])
                    self.connection.close()
                    self.close_connection = True
                    return

                for offset in range(0, len(body), state.chunk_size):
                    self._write(body[offset:offset + state.chunk_size])
                    if state.chunk_delay:
                        time.sleep(state.chunk_delay)

            def _write(self, data: bytes) -> None:
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        return Handler
