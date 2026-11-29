"""GUI run-state machine tests (no Tk widgets)."""

from __future__ import annotations

import unittest

from rdownloader.gui.run_controller import RunController, RunState


class RunControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.controller = RunController()

    def test_starts_idle(self) -> None:
        self.assertIs(self.controller.state, RunState.IDLE)
        self.assertFalse(self.controller.busy)

    def test_scan_then_finish(self) -> None:
        self.controller.begin_scan()
        self.assertIs(self.controller.state, RunState.SCANNING)
        self.assertTrue(self.controller.busy)
        self.controller.finish()
        self.assertIs(self.controller.state, RunState.IDLE)

    def test_download_and_stop(self) -> None:
        self.controller.begin_download()
        self.assertTrue(self.controller.request_stop())
        self.assertIs(self.controller.state, RunState.STOPPING)
        self.assertTrue(self.controller.busy)
        self.assertFalse(self.controller.request_stop())
        self.controller.finish()
        self.assertIs(self.controller.state, RunState.IDLE)

    def test_stop_when_idle_is_a_noop(self) -> None:
        self.assertFalse(self.controller.request_stop())
        self.assertIs(self.controller.state, RunState.IDLE)


if __name__ == "__main__":
    unittest.main()
