"""Tkinter user interface package.

The former ``rdownloader.gui`` module now lives in this package. These
re-exports keep existing imports such as ``from rdownloader.gui import App``
working, including the names patched by the GUI tests.
"""

from __future__ import annotations

from ..client import RDownloaderClient
from .common import *  # noqa: F401,F403
from .run_controller import RunController, RunState
from .app import *  # noqa: F401,F403
