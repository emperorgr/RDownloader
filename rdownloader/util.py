"""Small, dependency-free helpers: names, sizes, links and paths."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse

_URL_RE = re.compile(r"""https?://[^\s"'<>]+""")
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_H5AI_DATE_RE = re.compile(r"\b(\d{4})-([A-Za-z]{3})-(\d{2})\b")
_SIZE_RE = re.compile(r"([\d.]+)\s*(B|KB|KiB|MB|MiB|GB|GiB|TB|TiB)\b",
                      re.IGNORECASE)
_MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
# Binary (1024-based) units everywhere: human_bytes() formats with them and the
# sites that list rounded sizes use the same base, so "886 KB" from a listing
# and "886.25 KB" in the app describe the same file.
_SIZE_UNITS = {
    "b": 1,
    "kb": 1024, "kib": 1024,
    "mb": 1024 ** 2, "mib": 1024 ** 2,
    "gb": 1024 ** 3, "gib": 1024 ** 3,
    "tb": 1024 ** 4, "tib": 1024 ** 4,
}
_SKIP_SCHEMES = ("javascript:", "mailto:", "data:", "tel:")
_RATE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b)?(?:/s|ps)?\s*$",
                      re.IGNORECASE)
#: Windows refuses these names even with an extension (``CON.txt`` is reserved).
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul",
     *(f"com{number}" for number in range(1, 10)),
     *(f"lpt{number}" for number in range(1, 10))}
)


# --------------------------------------------------------------------------- #
# formatting
# --------------------------------------------------------------------------- #
def human_bytes(size: float | int | None) -> str:
    """Format a byte count as ``1.23 MB`` (or ``?`` when unknown)."""
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.0f} B"  # pragma: no cover - loop always returns


def format_speed(bytes_per_second: float | None) -> str:
    return f"{bytes_per_second / 1048576:.2f} MB/s" if bytes_per_second else ""


def format_eta(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


# --------------------------------------------------------------------------- #
# names and URLs
# --------------------------------------------------------------------------- #
def sanitize_filename(name: str) -> str:
    """Make *name* safe to use as a Windows file or folder name."""
    cleaned = _BAD_CHARS.sub("_", name).strip().strip(".")
    if not cleaned:
        return "download"
    if cleaned.split(".", 1)[0].lower() in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned


def clean_url(text: str) -> str:
    """Pull the first http(s) URL out of possibly pasted/quoted text."""
    match = _URL_RE.search(text)
    return match.group(0).rstrip(".,;)'") if match else text.strip()


def parse_rate(text: str) -> float:
    """Parse ``500``, ``500K``, ``2M`` or ``1.5MB/s`` into a per-second number."""
    match = _RATE_RE.match(str(text))
    if not match:
        raise ValueError(f"not a valid rate: {text!r}")
    value = float(match.group(1))
    prefix = match.group(2).lower()
    multiplier = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}
    return value * multiplier[prefix]


class _LinkParser(HTMLParser):
    """Collect ``<a href>`` values, ignoring anything inside ``<nav>``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        self._nav_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag == "nav":
            self._nav_depth += 1
        elif tag == "a" and not self._nav_depth:
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "nav" and self._nav_depth:
            self._nav_depth -= 1


class _RowParser(HTMLParser):
    """Parse the site's ``<div class="row">`` listing rows and their dates."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self._nav_depth = 0
        self._row: dict[str, str] | None = None
        self._in_link = False
        self._in_meta = False

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        attributes = dict(attrs)
        if tag == "nav":
            self._nav_depth += 1
            return
        if self._nav_depth:
            return
        classes = (attributes.get("class") or "").split()
        if tag == "div" and "row" in classes:
            self._row = {"href": "", "name": "", "meta": "", "meta_seen": "0"}
        elif self._row is not None:
            if tag == "a":
                self._in_link = True
                self._row["href"] = (attributes.get("href") or "").strip()
            elif tag == "span" and "file-meta" in classes:
                self._in_meta = True
                self._row["meta_seen"] = "1"

    def handle_data(self, data: str) -> None:
        if self._nav_depth or self._row is None:
            return
        if self._in_meta:
            self._row["meta"] += data
        elif self._in_link:
            self._row["name"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "nav":
            if self._nav_depth:
                self._nav_depth -= 1
            return
        if self._row is None:
            return
        if tag == "a":
            self._in_link = False
        elif tag == "span":
            self._in_meta = False
        elif tag == "div":
            self.rows.append(self._row)
            self._row = None


class _TableListingParser(HTMLParser):
    """Parse the h5ai-style ``<table id="list">`` used by RetroRoms BDA."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self._in_list = False
        self._table_depth = 0
        self._thead = 0
        self._row: dict[str, str] | None = None
        self._cell = ""
        self._text = ""
        self._href = ""

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        attributes = dict(attrs)
        if tag == "table":
            if not self._in_list and (attributes.get("id") or "").lower() == "list":
                self._in_list = True
                self._table_depth = 1
            elif self._in_list:
                self._table_depth += 1
            return
        if not self._in_list:
            return
        if tag == "thead":
            self._thead += 1
        elif tag == "tr":
            self._row = {"link": "", "href": "", "size": "", "date": ""}
        elif tag == "td" and self._row is not None:
            self._cell = attributes.get("class") or ""
            self._text = ""
            self._href = ""
        elif tag == "a" and self._cell:
            self._href = (attributes.get("href") or "").strip()

    def handle_data(self, data: str) -> None:
        if self._in_list and self._row is not None and self._cell and not self._thead:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._in_list:
            self._table_depth -= 1
            if self._table_depth <= 0:
                self._in_list = False
            return
        if not self._in_list:
            return
        if tag == "thead":
            if self._thead:
                self._thead -= 1
        elif tag == "td" and self._row is not None and self._cell:
            if "link" in self._cell:
                self._row["link"] = self._text.strip()
                self._row["href"] = self._href
            elif "size" in self._cell:
                self._row["size"] = self._text.strip()
            elif "date" in self._cell:
                self._row["date"] = self._text.strip()
            self._cell = ""
            self._text = ""
        elif tag == "tr" and self._row is not None:
            if self._row["link"] and not self._thead:
                self.rows.append(self._row)
            self._row = None


_TABLE_LIST_RE = re.compile(r'<table\b[^>]*\bid=["\']list["\']', re.IGNORECASE)


def _extract_table_listing(page_html: str, page_url: str) -> list[ListingEntry]:
    parser = _TableListingParser()
    parser.feed(page_html)
    parser.close()

    entries: list[ListingEntry] = []
    seen: set[str] = set()
    for row in parser.rows:
        name = row["link"].strip()
        if not name or name.lower().startswith("parent directory"):
            continue
        href = row["href"].strip()
        if href.startswith("#") or href.lower().startswith(_SKIP_SCHEMES):
            continue
        is_dir = name.endswith("/") or href.endswith("/")
        clean = name.rstrip("/").strip()
        if not clean:
            continue
        if not href:
            href = quote(clean, safe="") + ("/" if is_dir else "")
        absolute = urljoin(page_url, href)
        if urlparse(absolute).scheme not in ("http", "https") or absolute in seen:
            continue
        seen.add(absolute)
        exact, hint, tolerance = (None, None, 0) if is_dir else parse_listed_size(row["size"])
        entries.append(ListingEntry(
            absolute,
            clean,
            parse_listing_date(row["date"]),
            "dir" if is_dir else "file",
            exact,
            hint,
            tolerance,
        ))
    return entries


@dataclass(frozen=True, slots=True)
class ListingEntry:
    """One link from a listing page, optionally with the site's date."""

    url: str
    name: str
    date: date | None = None
    kind: str | None = None  # "file" / "dir" when known from the markup
    size: int | None = None  # exact remote byte count (Range probe or exact listing)
    #: Rounded size shown by the listing (e.g. "886 KB"), in bytes. A hint only:
    #: it never proves a file is current, so ``size`` stays None until exact.
    size_hint: int | None = None
    #: Half of the last displayed digit, in bytes: the true size is within
    #: ``size_hint +/- size_tolerance``.
    size_tolerance: int = 0


def parse_listing_date(text: str) -> date | None:
    match = _DATE_RE.search(text or "")
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = _H5AI_DATE_RE.search(text or "")
    if match:
        month = _MONTHS.get(match.group(2).lower())
        if month is not None:
            try:
                return date(int(match.group(1)), month, int(match.group(3)))
            except ValueError:
                return None
    return None


def parse_size(text: str) -> int | None:
    """Parse ``1.0 MiB`` / ``353.6 KiB`` / ``1,234,567 bytes`` into bytes."""
    normalised = re.sub(r"\bbytes?\b", "B", text or "", flags=re.IGNORECASE)
    normalised = normalised.replace(",", "")
    match = _SIZE_RE.search(normalised)
    if not match:
        return None
    try:
        return int(float(match.group(1)) * _SIZE_UNITS[match.group(2).lower()])
    except (KeyError, ValueError):
        return None


def parse_listed_size(text: str) -> tuple[int | None, int | None, int]:
    """Split a listing's size text into ``(exact, hint, tolerance)``.

    ``1,234,567 bytes`` and ``1019 B`` are exact: ``(bytes, None, 0)``.
    A rounded value such as ``886 KB`` or ``1.1 MB`` gives ``(None, hint, tolerance)``
    where *tolerance* is half of the last displayed digit (``886 KB`` is
    +/-512 bytes, ``1.1 MB`` is +/-52429 bytes). Unparseable text gives ``(None, None, 0)``.
    """
    normalised = re.sub(r"\bbytes?\b", "B", text or "", flags=re.IGNORECASE)
    normalised = normalised.replace(",", "")
    match = _SIZE_RE.search(normalised)
    if not match:
        return None, None, 0
    number, unit = match.group(1), match.group(2).lower()
    multiplier = _SIZE_UNITS.get(unit)
    if multiplier is None:
        return None, None, 0
    try:
        value = float(number)
    except ValueError:
        return None, None, 0
    if unit == "b":
        return int(value), None, 0
    decimals = len(number.split(".", 1)[1]) if "." in number else 0
    tolerance = int(round(0.5 * 10 ** -decimals * multiplier))
    return None, int(round(value * multiplier)), tolerance


NEW = "New"
UPDATE = "Update"
SIZE_DIFF = "Size differs"
CURRENT = "Current"
# On disk under the compare folder but not listed by the server (never auto-acted on).
REMOVED = "Removed"


def _folder_key(folder: Path) -> str:
    """Comparable text for a folder path (case-folded on Windows, without the
    extended-length prefix)."""
    text = os.path.normcase(os.path.normpath(str(folder)))
    return text.removeprefix("\\\\?\\")


@dataclass(frozen=True, slots=True)
class LocalStat:
    """Size and modification time of an existing local file."""

    size: int
    mtime: float


class LocalFileIndex:
    """Read local folders once with os.scandir instead of one stat per file.

    Comparing thousands of remote files against a network share otherwise costs
    one round-trip per file; a directory listing costs one round-trip per folder.
    """

    def __init__(self) -> None:
        self._directories: dict[Path, dict[str, LocalStat]] = {}
        self.errors: list[tuple[Path, OSError]] = []

    @staticmethod
    def _name_key(name: str) -> str:
        key = sanitize_filename(name)
        return key.casefold() if os.name == "nt" else key

    def stat(self, path: Path) -> LocalStat | None:
        directory = self._directories.get(path.parent)
        if directory is None:
            directory = {}
            try:
                with os.scandir(fs_path(path.parent)) as entries:
                    for entry in entries:
                        try:
                            if entry.is_file():
                                info = entry.stat()
                                directory[self._name_key(entry.name)] = LocalStat(
                                    info.st_size, info.st_mtime)
                        except OSError:
                            continue
            except OSError as error:
                self.errors.append((path.parent, error))
            self._directories[path.parent] = directory
        return directory.get(self._name_key(path.name))


@dataclass(frozen=True, slots=True)
class NameMatch:
    path: Path
    stat: LocalStat


class NameIndex:
    """One-time recursive name index for layout-tolerant compare matching."""

    def __init__(self) -> None:
        self._by_name: dict[str, list[NameMatch]] = {}
        self.errors: list[tuple[Path, OSError]] = []

    @classmethod
    def build(cls, root: Path) -> NameIndex:
        index = cls()
        root = Path(root)
        index._walk(root)
        return index

    def _walk(self, root: Path) -> None:
        def on_error(error: OSError) -> None:
            path = Path(getattr(error, "filename", root) or root)
            self.errors.append((path, error))

        for dirpath, _dirnames, filenames in os.walk(fs_path(root),
                                                     onerror=on_error):
            directory = Path(dirpath)
            for filename in filenames:
                path = directory / filename
                try:
                    info = os.stat(fs_path(path))
                except OSError as error:
                    self.errors.append((path, error))
                    continue
                self.add_file(path, LocalStat(info.st_size, info.st_mtime))

    def add_file(self, path: Path, stat: LocalStat) -> None:
        """Register one local file under its layout-independent name key."""
        key = LocalFileIndex._name_key(Path(path).name)
        self._by_name.setdefault(key, []).append(NameMatch(Path(path), stat))

    def replace_directories(self, listings: dict[Path, dict[str, LocalStat]]) -> None:
        """Swap the files of the given folders for freshly listed ones.

        Only entries whose folder is in *listings* change; every other folder
        keeps its entries. Used after a download run so compares see the new
        sizes without a full rebuild.
        """
        wanted = {_folder_key(folder) for folder in listings}
        for key in list(self._by_name):
            kept = [item for item in self._by_name[key]
                    if _folder_key(item.path.parent) not in wanted]
            if kept:
                self._by_name[key] = kept
            else:
                del self._by_name[key]
        for folder, files in listings.items():
            for name, stat in files.items():
                self.add_file(Path(folder) / name, stat)

    def entries(self) -> list[NameMatch]:
        """Every indexed file (used to persist the index)."""
        return [item for items in self._by_name.values() for item in items]

    def candidates(self, name: str) -> list[NameMatch]:
        return list(self._by_name.get(LocalFileIndex._name_key(name), ()))

    def has_candidates(self, name: str) -> bool:
        return bool(self.candidates(name))

    def match(self, name: str, remote_size: int | None = None) -> NameMatch | None:
        candidates = self.candidates(name)
        if remote_size is not None:
            candidates = [item for item in candidates
                          if item.stat.size == remote_size]
        if len(candidates) == 1:
            return candidates[0]
        return None


def compare_stat(remote: date | None, remote_size: int | None,
                 local: LocalStat | None,
                 trust_dates: bool = False) -> tuple[str, date | None, int | None]:
    """Compare remote metadata with an indexed local file (``None`` = missing).

    Size is authoritative when known: equal sizes are current even if the
    server date changed. When the size is unavailable, an existing local file
    stays current unless *trust_dates* explicitly opts into date-only updates.
    """
    if local is None:
        return NEW, None, None
    local_date = date.fromtimestamp(local.mtime)
    if remote_size is not None:
        if remote_size != local.size:
            return UPDATE, local_date, local.size
        if trust_dates and remote is not None and local_date < remote:
            return UPDATE, local_date, local.size
        return CURRENT, local_date, local.size
    # Without a reliable remote size, a newer date alone is not enough:
    # server listings change dates without changing the file.
    if trust_dates and remote is not None and local_date < remote:
        return UPDATE, local_date, local.size
    return CURRENT, local_date, local.size


def ignored_date_change(remote: date | None, remote_size: int | None,
                        local: LocalStat | None,
                        trust_dates: bool = False) -> bool:
    """True when only the server date changed but the byte size is identical."""
    if trust_dates or local is None or remote is None or remote_size is None:
        return False
    if remote_size != local.size:
        return False
    return date.fromtimestamp(local.mtime) < remote


def compare_file(remote: date | None, remote_size: int | None,
                 local_path: Path,
                 trust_dates: bool = False) -> tuple[str, date | None, int | None]:
    """Compare remote metadata with a local file.

    Returns ``(status, local_date, local_size)``. Known sizes decide the
    result; dates fall back only when the remote size is unavailable.
    """
    try:
        info = fs_path(local_path).stat()
    except OSError:
        return compare_stat(remote, remote_size, None, trust_dates)
    return compare_stat(remote, remote_size,
                        LocalStat(info.st_size, info.st_mtime), trust_dates)


def compare_dates(remote: date | None, local_path: Path,
                  trust_dates: bool = False) -> tuple[str, date | None]:
    """Compare a remote listing date with the local file's modification date.

    Returns ``(status, local_date)`` where status is ``New`` (no local file),
    ``Update`` (only when *trust_dates* is on and the remote is newer), or
    ``Current``.
    """
    status, local, _ = compare_file(remote, None, local_path, trust_dates)
    return status, local


def path_in(root: Path, file_url: str, base_url: str) -> Path:
    """Map a remote file below *base_url* into *root* mirroring the tree."""
    return Path(root) / local_path_for(file_url, base_url)


def extract_listing(page_html: str, page_url: str) -> list[ListingEntry]:
    """Return listing rows (with dates when the site provides them).

    Supports the site's ``div.row`` rows and the h5ai-style table used by
    RetroRoms BDA, and falls back to plain link extraction for unknown pages.
    """
    if _TABLE_LIST_RE.search(page_html):
        return _extract_table_listing(page_html, page_url)

    parser = _RowParser()
    parser.feed(page_html)
    parser.close()

    entries: list[ListingEntry] = []
    if parser.rows:
        seen: set[str] = set()
        for row in parser.rows:
            href = row["href"]
            if not href or href.startswith("#") or href.lower().startswith(_SKIP_SCHEMES):
                continue
            absolute = urljoin(page_url, href)
            if urlparse(absolute).scheme not in ("http", "https") or absolute in seen:
                continue
            seen.add(absolute)
            name = row["name"].strip() or unquote(os.path.basename(urlparse(absolute).path))
            kind = "file" if row.get("meta_seen") == "1" else "dir"
            exact, hint, tolerance = (parse_listed_size(row["meta"]) if kind == "file"
                                      else (None, None, 0))
            entries.append(ListingEntry(absolute, name, parse_listing_date(row["meta"]),
                                        kind, exact, hint, tolerance))
        return entries

    return [ListingEntry(url, unquote(os.path.basename(urlparse(url).path)))
            for url in extract_links(page_html, page_url)]


def extract_links(page_html: str, page_url: str) -> list[str]:
    """Return de-duplicated absolute http(s) links from a listing page."""
    parser = _LinkParser()
    parser.feed(page_html)
    parser.close()

    seen: set[str] = set()
    links: list[str] = []
    for href in parser.hrefs:
        if not href or href.startswith("#") or href.lower().startswith(_SKIP_SCHEMES):
            continue
        absolute = urljoin(page_url, href)
        if urlparse(absolute).scheme not in ("http", "https"):
            continue
        if absolute not in seen:
            seen.add(absolute)
            links.append(absolute)
    return links


@dataclass(frozen=True, slots=True)
class Link:
    kind: str  # "file" or "dir"
    url: str
    name: str


def classify_link(absolute_url: str, page_url: str) -> Link | None:
    """Classify a link as a child file/folder of *page_url*, else ``None``.

    Only links strictly *below* the current directory are returned, which
    automatically drops breadcrumbs, self-links and unrelated navigation.
    """
    path = urlparse(absolute_url).path.rstrip("/")
    current = urlparse(page_url).path.rstrip("/")
    if not path or path == current or not path.startswith(current + "/"):
        return None
    name = os.path.basename(path)
    kind = "file" if os.path.splitext(name)[1] else "dir"
    return Link(kind, absolute_url, name)


def classify_entry(entry: ListingEntry, page_url: str) -> Link | None:
    """Use the listing markup's file/folder kind, falling back to the extension."""
    child = classify_link(entry.url, page_url)
    if child is None:
        return None
    return Link(entry.kind or child.kind, child.url, child.name)


# --------------------------------------------------------------------------- #
# local path mapping
# --------------------------------------------------------------------------- #
def _site_strip_root(file_url: str) -> str:
    from .sites import site_for_url

    site = site_for_url(file_url)
    return site.strip_root if site is not None else ""


def _relative_parts(file_url: str, base_url: str) -> list[str]:
    file_path = urlparse(file_url).path
    base_path = urlparse(base_url).path.rstrip("/")
    if file_path.startswith(base_path + "/"):
        relative = file_path[len(base_path) + 1:]
        parts = [sanitize_filename(unquote(part))
                 for part in relative.split("/") if part]
    else:
        parts = [sanitize_filename(unquote(os.path.basename(file_path)))]

    strip = _site_strip_root(file_url)
    if strip and len(parts) > 1 and parts[0].casefold() == strip.casefold():
        parts = parts[1:]
    return parts


def base_folder_name(base_url: str) -> str:
    """Name of the last folder in *base_url* (``FBNeo`` for ``.../FBNeo``)."""
    path = urlparse(base_url or "").path.rstrip("/")
    if not path:
        return ""
    return sanitize_filename(unquote(os.path.basename(path)))


def local_path_for(file_url: str, base_url: str) -> Path:
    """Path of a remote file relative to the chosen output folder.

    The path is taken relative to *base_url*, so the base folder's own name
    (``FBNeo`` for ``https://.../Arcade/FBNeo``) is **never** re-created inside
    the output folder. RetroRoms' ``downloads/`` prefix is still stripped by
    :func:`_relative_parts`.
    """
    file_path = urlparse(file_url).path
    base_path = urlparse(base_url).path.rstrip("/")

    if file_path.startswith(base_path + "/"):
        return Path(*_relative_parts(file_url, base_url))
    # The URL *is* the file (single-file download) or lives elsewhere.
    return Path(sanitize_filename(unquote(os.path.basename(file_path))))


def folder_key_parts(folder: Path, root: Path | None = None) -> tuple[str, ...]:
    """Case-folded folder components of *folder*, relative to *root* if inside it."""
    folder = Path(folder)
    if root is not None:
        try:
            folder = folder.relative_to(Path(root))
        except ValueError:
            pass
    return tuple(part.casefold() for part in folder.parts if part not in ("", "."))


def remote_folder_key(file_url: str, base_url: str) -> str:
    """Case-folded remote folder of *file_url* relative to *base_url* ("" = base)."""
    parts = display_path_for(file_url, base_url).split("/")
    return "/".join(part.casefold() for part in parts[:-1] if part)


def scanned_folder_keys(file_urls, base_url: str) -> frozenset[str]:
    """Every remote folder (and its parents) that the scan contains files in.

    ``""`` stands for the base folder and is included only when the scan has
    files directly inside it.
    """
    keys: set[str] = set()
    for file_url in file_urls:
        parts = [part.casefold() for part in
                 display_path_for(file_url, base_url).split("/")[:-1] if part]
        if not parts:
            keys.add("")
        for count in range(1, len(parts) + 1):
            keys.add("/".join(parts[:count]))
    return frozenset(keys)


def is_foreign_folder(folder_parts: tuple[str, ...], own_key: str,
                      scanned: frozenset[str] | None) -> bool:
    """True when a local folder belongs to a scanned remote folder other than *own_key*.

    *folder_parts* are the local folder's components (see :func:`folder_key_parts`).
    A local folder equal to *own_key* is never foreign. Otherwise the folder is
    foreign when one of its trailing components sequences equals a scanned
    remote folder that is not *own_key*, so ``<root>/nes`` is foreign for a
    ``spectrum`` file and ``<root>/_Extra`` (not a remote folder) is not.
    """
    if not scanned:
        return False
    if "/".join(folder_parts) == own_key:
        return False
    if not folder_parts:
        return "" in scanned
    for start in range(len(folder_parts)):
        suffix = "/".join(folder_parts[start:])
        if suffix in scanned and suffix != own_key:
            return True
    return False


def path_key(path: Path | str) -> str:
    """Comparable text for a file path (case-folded on Windows)."""
    return _folder_key(Path(path))


def download_target(output: Path, file_url: str, base_url: str, *,
                    target_override: Path | None = None,
                    matched_path: Path | None = None,
                    prefer_matched: bool = False,
                    foreign_folders: frozenset[str] | None = None
                    ) -> tuple[Path, str | None]:
    """Resolve the final local path for one download.

    Existing files (an Update or a hand-ticked Current row) keep the path they
    were matched at when *prefer_matched* is true; everything else goes to
    ``<output>/<path relative to base_url>``. A target that would re-create the
    URL base folder inside *output* is corrected and a warning is returned.
    A target inside a folder that belongs to another scanned remote folder
    (*foreign_folders*) is replaced by the mapped path, with a warning.
    """
    expected = local_path_for(file_url, base_url)
    candidate: Path | None = None
    if prefer_matched and matched_path is not None:
        candidate = Path(matched_path)
    elif target_override is not None:
        candidate = Path(target_override)
    if candidate is None:
        candidate = Path(output) / expected

    if foreign_folders and Path(candidate) != Path(output) / expected:
        own_key = "/".join(part.casefold() for part in expected.parent.parts)
        folder = folder_key_parts(Path(candidate).parent, Path(output))
        if is_foreign_folder(folder, own_key, foreign_folders):
            corrected = Path(output) / expected
            return corrected, (f"target '{Path(candidate)}' lies in another scanned "
                               f"remote folder; using '{corrected}' instead")

    name = base_folder_name(base_url)
    if name:
        try:
            relative = Path(candidate).relative_to(Path(output))
        except ValueError:
            relative = None
        if (relative is not None and relative.parts
                and relative.parts[0].casefold() == name.casefold()
                and (not expected.parts
                     or expected.parts[0].casefold() != name.casefold())):
            corrected = Path(output) / expected
            return corrected, (f"target would create '{Path(output) / name}' inside "
                               f"the output folder; using '{corrected}' instead")
    return Path(candidate), None


def display_path_for(file_url: str, base_url: str) -> str:
    """Folder-relative name shown in the GUI file list."""
    return "/".join(_relative_parts(file_url, base_url))


def app_dir() -> Path:
    """Folder holding the executable (frozen) or the project root (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def normalize_user_path(value: str | Path) -> Path:
    """Normalise user-entered paths, including forward-slash UNC paths."""
    text = str(value).strip()
    if os.name == "nt" and text.startswith("//") and not text.startswith("///"):
        text = "\\\\" + text[2:].replace("/", "\\")
    return Path(text)


def fs_path(path: Path) -> Path:
    """Extended-length path on Windows so names over 260 characters work."""
    if os.name != "nt":
        return path
    text = os.path.abspath(str(path))
    if text.startswith("\\\\?\\"):
        return path
    if len(text) < 240:
        return path
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def write_atomic(path: Path, text: str) -> None:
    """Write *text* to *path* through a temporary file and ``os.replace``.

    A crash mid-write then leaves either the old or the new content, never a
    half-written settings file, cache or ledger.
    """
    path = fs_path(Path(path))
    temporary = path.with_name(path.name + ".tmp")
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# console progress
# --------------------------------------------------------------------------- #
class ProgressBar:
    """Minimal single-line, carriage-return progress bar."""

    def __init__(self, label: str, total: int | None) -> None:
        self.label = label
        self.total = total
        self.done = 0

    def add(self, amount: int) -> None:
        self.done += amount
        if self.total:
            percent = min(100.0, self.done / self.total * 100)
            message = (f"  {self.label[:46]:<46} "
                       f"{human_bytes(self.done)}/{human_bytes(self.total)} {percent:5.1f}%")
        else:
            message = f"  {self.label[:46]:<46} {human_bytes(self.done)}"
        try:
            print("\r" + message, end="", flush=True)
        except Exception:  # noqa: BLE001 - never break a download over a print
            pass

    def finish(self) -> None:
        try:
            print()
        except Exception:  # noqa: BLE001
            pass
