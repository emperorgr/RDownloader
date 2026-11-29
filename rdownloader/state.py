"""Persisted GUI state: window settings and the 'already downloaded' registry."""

from __future__ import annotations

import configparser
import re
import threading
from io import StringIO
from pathlib import Path

from .util import write_atomic

STATE_FILE = ".rdownloader_state.cfg"
DONE_FILE = ".rdownloader_done.cfg"


def setting_enabled(values: dict[str, str], key: str, default: bool = False) -> bool:
    """Read a persisted on/off setting, using *default* when it is absent."""
    value = values.get(key, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def valid_window_geometry(text: str, screen_width: int, screen_height: int) -> bool:
    """Whether a saved ``WxH+X+Y`` geometry still intersects the screen."""
    match = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", str(text).strip())
    if not match:
        return False
    width, height, x, y = (int(value) for value in match.groups())
    if width < 900 or height < 600:
        return False
    return (x < screen_width - 100 and x + width > 100
            and y < screen_height - 50 and y + height > 50)


class GuiSettings:
    """URL/output and preference fields saved between sessions."""

    KEYS = ("url", "output", "regions", "languages", "limit_rate", "cache_age",
            "theme", "accent", "font_scale", "row_density", "follow_system",
            "proxy", "auto_rss", "fetch_sizes", "trust_dates", "match_by_name",
            "content_check",
            "remember_login", "workers", "skip", "use_cache", "max_transfer_time",
            "host_request_rate",
            "geometry", "maximized", "tree_columns", "cookies_path",
            "compare_folder", "cache_local_index", "detect_removed")

    def __init__(self, path: Path) -> None:
        self.path = path

    def load_values(self) -> dict[str, str]:
        values = {key: "" for key in self.KEYS}
        parser = configparser.ConfigParser(interpolation=None)
        if not self.path.exists():
            return values
        try:
            parser.read(self.path, encoding="utf-8")
            for key in self.KEYS:
                values[key] = parser.get("settings", key, fallback="").strip()
        except (configparser.Error, OSError):
            return {key: "" for key in self.KEYS}
        return values

    def load(self) -> tuple[str, str]:
        values = self.load_values()
        return values["url"], values["output"]

    def save_values(self, values: dict[str, str]) -> None:
        merged = self.load_values()
        merged.update({key: str(value) for key, value in values.items()
                       if key in self.KEYS})
        parser = configparser.ConfigParser(interpolation=None)
        parser["settings"] = {key: merged[key].strip() for key in self.KEYS}
        buffer = StringIO()
        parser.write(buffer)
        try:
            write_atomic(self.path, buffer.getvalue())
        except OSError:
            pass

    def save(self, url: str, output: str) -> None:
        values = self.load_values()
        values.update(url=url, output=output)
        self.save_values(values)


class DoneRegistry:
    """Tracks file URLs that were fully downloaded into a given folder."""

    def __init__(self, output_dir: Path) -> None:
        self.path = Path(output_dir) / DONE_FILE
        self._lock = threading.Lock()
        self._cache: set[str] | None = None

    def _load(self) -> set[str]:
        if self._cache is None:
            self._cache = self._read_file()
        return self._cache

    def _read_file(self) -> set[str]:
        if not self.path.exists():
            return set()
        try:
            return {line.strip() for line in self.path.read_text(encoding="utf-8").splitlines()
                    if line.strip()}
        except OSError:
            return set()

    def read(self) -> set[str]:
        with self._lock:
            return set(self._load())

    def add(self, url: str) -> None:
        """Record *url* once; duplicate entries are ignored."""
        url = url.strip()
        if not url:
            return
        with self._lock:
            seen = self._load()
            if url in seen:
                return
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8", newline="\n") as handle:
                    handle.write(url + "\n")
            except OSError:
                return
            seen.add(url)

    def reset(self) -> bool:
        """Delete the registry. Returns ``True`` when a file was removed."""
        with self._lock:
            self._cache = set()
            try:
                self.path.unlink()
                return True
            except FileNotFoundError:
                return False
            except OSError:
                return False
