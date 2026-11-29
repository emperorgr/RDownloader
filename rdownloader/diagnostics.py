"""Rotating log file and a global exception hook for the GUI."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import messagebox

LOGGER_NAME = "rdownloader"
MAX_BYTES = 1_000_000
BACKUPS = 3


def setup_logging(folder: Path) -> Path:
    """Attach a rotating file handler under *folder* and return its path."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "rdownloader.log"
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            return path
    handler = RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS,
                                  encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return path


def install_exception_hook(root) -> None:  # noqa: ANN001
    """Log uncaught exceptions and show a dialog instead of failing silently."""
    logger = logging.getLogger(LOGGER_NAME)

    def handle(exc_type, exc, traceback) -> None:  # noqa: ANN001
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.error("Unhandled exception", exc_info=(exc_type, exc, traceback))
        try:
            messagebox.showerror(
                "RDownloader",
                f"Unexpected error: {exc}\n\nSee Help → Open log file for details.")
        except Exception:  # noqa: BLE001 - never recurse on a UI failure
            pass

    sys.excepthook = handle
    try:
        root.report_callback_exception = handle
    except Exception:  # noqa: BLE001
        pass
