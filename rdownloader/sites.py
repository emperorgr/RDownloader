"""Supported download sites and their per-site settings."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from .config import BASE_URL, DEFAULT_TOKEN, FULL_SITE_EXTRA_ROOTS


@dataclass(frozen=True, slots=True)
class Site:
    id: str
    name: str
    base_url: str            # crawl root / path-mapping base
    public_start: str        # URL shown in the GUI
    full_site_roots: tuple[str, ...] = ()
    rss_url: str = ""
    token: str = ""
    token_header: str = ""
    referer: str = ""
    needs_auth: bool = False
    daily_limit: int = 0     # rolling 24-hour file allowance (0 = unlimited)
    strip_root: str = ""     # leading URL folder not mirrored into the output


LOLROMS = Site(
    id="lolroms",
    name="LoLRoms",
    base_url=BASE_URL.rstrip("/"),
    public_start=BASE_URL,
    full_site_roots=FULL_SITE_EXTRA_ROOTS,
    rss_url=BASE_URL.rstrip("/") + "/rss.xml",
    token=DEFAULT_TOKEN,
    token_header="X-" + "LoL" + "Roms-Token",
)

RETROROMS = Site(
    id="retroroms",
    name="RetroRoms BDA",
    base_url="https://bda.retroroms.info/",
    public_start="https://www.retroroms.info/bda",
    full_site_roots=("https://bda.retroroms.info/downloads/",),
    referer="https://www.retroroms.info/bda",
    needs_auth=True,
    daily_limit=100,
    strip_root="downloads",
)

SITES = (LOLROMS, RETROROMS)
DEFAULT_SITE = LOLROMS


def site_by_id(site_id: str) -> Site | None:
    for site in SITES:
        if site.id == site_id:
            return site
    return None


def site_for_url(url: str) -> Site | None:
    """Detect a supported site from a URL (including the public BDA URL)."""
    parsed = urlparse((url or "").strip())
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    if host == "bda.retroroms.info" or host.endswith(".bda.retroroms.info"):
        return RETROROMS
    if host in ("retroroms.info", "www.retroroms.info") and path.startswith("/bda"):
        return RETROROMS
    if host == "lolroms.com" or host.endswith(".lolroms.com"):
        return LOLROMS
    return None


def normalize_start_url(url: str) -> str:
    """Map public URLs onto the crawl host and add a trailing slash when needed."""
    text = (url or "").strip()
    site = site_for_url(text)
    if site is RETROROMS:
        parsed = urlparse(text)
        path = parsed.path or "/"
        if parsed.netloc.lower() in ("retroroms.info", "www.retroroms.info"):
            if path in ("", "/", "/bda", "/bda/"):
                return RETROROMS.base_url
            if path.startswith("/bda/"):
                path = path[len("/bda"):]
            else:
                return RETROROMS.base_url
        if path in ("", "/"):
            return RETROROMS.base_url
        if not path.endswith("/"):
            last = path.rsplit("/", 1)[-1]
            if "." not in last:
                path += "/"
        return "https://bda.retroroms.info" + path
    return text


def request_headers(site: Site, token: str = "") -> dict[str, str]:
    """Per-site headers for a fresh HTTP session."""
    headers: dict[str, str] = {}
    if site.token_header:
        headers[site.token_header] = token or site.token
    if site.referer:
        headers["Referer"] = site.referer
    return headers
