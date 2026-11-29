"""Single-instance socket guard tests."""

from __future__ import annotations

import socket
import unittest

from rdownloader.instance import SingleInstance


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class SingleInstanceTests(unittest.TestCase):
    def test_second_instance_is_rejected_and_release_allows_again(self) -> None:
        port = free_port()
        first = SingleInstance(port)
        second = SingleInstance(port)
        try:
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(second.acquire())
        finally:
            first.release()
            second.release()

    def test_acquire_is_idempotent(self) -> None:
        instance = SingleInstance(free_port())
        try:
            self.assertTrue(instance.acquire())
            self.assertTrue(instance.acquire())
        finally:
            instance.release()


if __name__ == "__main__":
    unittest.main()
