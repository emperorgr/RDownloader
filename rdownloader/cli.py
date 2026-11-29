"""Command-line interface."""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import sys
import time
from pathlib import Path

from . import __version__
from .checksum import ChecksumError, ChecksumIndex, verify_tree
from .client import RDownloaderClient
from .config import (
    APP_NAME,
    BASE_URL,
    DEFAULT_OUTPUT,
    DEFAULT_TOKEN,
    UPDATE_MANIFEST_URL,
    Options,
)
from .limits import DailyLimits
from .paths import state_dir
from .plan import DownloadOutcome, DownloadPlan
from .sites import DEFAULT_SITE, normalize_start_url, site_for_url
from .update import UpdateError, fetch_manifest, is_newer
from .runlog import RunManifest
from .util import ListingEntry, human_bytes, normalize_user_path, parse_rate


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rdownloader",
        description=f"Robust recursive downloader for {BASE_URL}",
        epilog=("examples:\n"
                '  python rdownloader.py "https://source.invalid/Acorn/Archimedes"\n'
                "  python rdownloader.py URL -o D:\\\\roms -w 4 --filter .7z,.flac\n"
                "  python rdownloader.py URL --list\n"
                "  python rdownloader.py --gui\n"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", nargs="?",
                        help="start URL (a file or a category page); omit to launch the GUI")
    parser.add_argument("-o", "--output", default=str(DEFAULT_OUTPUT),
                        help="output directory (default: %(default)s)")
    parser.add_argument("-w", "--workers", type=int, default=4,
                        help="parallel downloads (default: %(default)s)")
    parser.add_argument("--scan-workers", type=int, default=4,
                        help="parallel listing requests while scanning (default: %(default)s)")
    parser.add_argument("--full-site", action="store_true",
                        help=f"scan all of {BASE_URL} instead of the given URL")
    parser.add_argument("--filter", dest="filter_exts", default="",
                        help="comma-separated extensions to keep, e.g. .7z,.flac (default: all)")
    parser.add_argument("--regions", default="",
                        help="keep only these regions, e.g. USA,Europe,World (default: all)")
    parser.add_argument("--exclude-regions", default="",
                        help="drop files whose only region tags are listed, e.g. Japan")
    parser.add_argument("--languages", default="",
                        help="keep only these language codes, e.g. En (default: all)")
    parser.add_argument("--exclude-languages", default="",
                        help="drop files whose only language tags are listed, e.g. Ja")
    parser.add_argument("--english-only", action="store_true",
                        help="shorthand for --languages En; untagged files are kept")
    parser.add_argument("--sizes", action="store_true",
                        help="fetch each remote file size while scanning (slower)")
    parser.add_argument("--trust-dates", action="store_true",
                        help="also treat a newer server date as an update when "
                             "the file size is unchanged")
    parser.add_argument("--match-by-name", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="match local files by name/size when the folder layout "
                             "differs (default: enabled)")
    parser.add_argument("--proxy", default="",
                        help="HTTP(S) proxy URL, e.g. http://127.0.0.1:8080")
    parser.add_argument("--cookies", metavar="FILE",
                        help="Netscape cookies.txt for sites that require a login "
                             "(RetroRoms)")
    parser.add_argument("--no-recursive", action="store_true",
                        help="do not follow subfolders")
    parser.add_argument("--no-resume", action="store_true",
                        help="do not resume partial files with HTTP Range")
    parser.add_argument("--no-check-size", action="store_true",
                        help="skip existing files without verifying their size")
    parser.add_argument("--timeout", type=int, default=60,
                        help="socket timeout in seconds (default: %(default)s)")
    parser.add_argument("--max-transfer-time", type=float, default=0.0, metavar="SECONDS",
                        help="abort a single transfer after SECONDS and keep the "
                             ".rdpart for resume (default: %(default)s = disabled)")
    parser.add_argument("--limit-rate", type=parse_rate, default=0.0, metavar="RATE",
                        help="download bandwidth cap, e.g. 500K or 2M (default: unlimited)")
    parser.add_argument("--request-rate", type=parse_rate, default=0.0, metavar="RATE",
                        help="maximum HTTP requests per second (default: unlimited)")
    parser.add_argument("--host-request-rate", type=parse_rate, default=0.0, metavar="RATE",
                        help="additional HTTP requests per second cap per host "
                             "(default: unlimited)")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="site token (default: built-in)")
    parser.add_argument("--list", action="store_true",
                        help="only list the files that would be downloaded")
    parser.add_argument("--checksums", metavar="FILE",
                        help="verify downloads against a checksum manifest "
                             "(GNU/BSD sum file, CSV or JSON)")
    parser.add_argument("--gui", action="store_true", help="launch the graphical interface")
    parser.add_argument("--check-updates", action="store_true",
                        help="check the configured update manifest and exit")
    parser.add_argument("--verify-folder", metavar="DIR",
                        help="hash DIR against --checksums and exit")
    parser.add_argument("--login-window", metavar="OUTPUT", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser


def _report(index: int, total: int, outcome: DownloadOutcome, size: int) -> None:
    print(f"[{index}/{total}] {outcome.status:<11} "
          f"{human_bytes(size):>9}  {outcome.dest.name}")


def _report_failure(index: int, total: int, outcome: DownloadOutcome) -> None:
    print(f"[{index}/{total}] {'FAILED':<11} {'':>9}  {outcome.url}\n"
          f"        -> {outcome.error}")


def _download(client: RDownloaderClient, plan: DownloadPlan, index: int, total: int,
              manifest: RunManifest | None = None,
              limits: DailyLimits | None = None,
              site_id: str = "") -> bool:
    try:
        result = client.download_file(plan.url, known_size=plan.expected_size)
    except Exception as error:  # noqa: BLE001 - one bad file must not stop the batch
        outcome = DownloadOutcome(plan.url, plan.dest, plan.expected_size,
                                  "failed", str(error))
        _report_failure(index, total, outcome)
        if manifest is not None:
            manifest.add(outcome.url, outcome.status, error=outcome.error)
        return False
    outcome = DownloadOutcome(plan.url, result.path, plan.expected_size, result.status)
    _report(index, total, outcome, result.size)
    if manifest is not None:
        manifest.add(outcome.url, outcome.status, str(outcome.dest), result.size)
    if limits is not None and outcome.status in ("downloaded", "resumed"):
        limits.record(site_id)
    return True


def run(opts: Options, start_url: str, extra_roots=()) -> int:
    client = RDownloaderClient(opts)
    client.start = start_url

    try:
        files = client.crawl(start_url, scan_workers=opts.scan_workers,
                             extra_starts=extra_roots)
    except Exception as error:  # noqa: BLE001 - surface a clean message, not a traceback
        print(f"Failed to scan {start_url}: {error}", file=sys.stderr)
        return 1

    if not files:
        files = [ListingEntry(start_url, start_url.rsplit("/", 1)[-1], None)]

    selected = [entry for entry in files if opts.name_allowed(entry.name)]
    if len(selected) != len(files):
        print(f"Filtered out {len(files) - len(selected):,} of {len(files):,} "
              "file(s) by region/language/extension rules.")
    files = selected

    site = site_for_url(start_url) or DEFAULT_SITE
    limits = DailyLimits(state_dir() / "limits.json") if site.daily_limit else None
    if limits is not None:
        try:
            server_usage = client.fetch_usage()
        except Exception:  # noqa: BLE001 - fall back to the local ledger
            server_usage = None
        if server_usage is not None:
            used, limit = server_usage
            limits.set_used(site.id, used)
            print(f"{site.name} server reports {used}/{limit} file(s) in the "
                  "last 24 h.")
        used = limits.used(site.id)
        remaining = max(0, site.daily_limit - used)
        print(f"{site.name} allowance: {used}/{site.daily_limit} download(s) in the "
              f"last 24 h, {remaining} left.")
        if remaining <= 0:
            print("No allowance left in the last 24 hours.", file=sys.stderr)
            return 2
        if len(files) > remaining:
            print(f"Limiting this run to {remaining} file(s) to stay within the allowance.")
            files = files[:remaining]

    if opts.list_only:
        print(f"\n{len(files)} file(s) under {start_url}")
        for entry in files:
            stamp = f"  {entry.date}" if entry.date else ""
            print(f"  {entry.url}{stamp}")
        return 0

    print(f"\nDownloading {len(files)} file(s) to '{opts.output}' "
          f"(workers={opts.workers}) ...\n")

    manifest = RunManifest(opts.output, start_url)
    ok = failed = 0
    started = time.time()
    total = len(files)
    plans = [client.plan_download(entry.url, known_size=entry.size)
             for entry in files]

    if opts.workers <= 1:
        for index, plan in enumerate(plans, 1):
            if _download(client, plan, index, total, manifest, limits, site.id):
                ok += 1
            else:
                failed += 1
    else:
        with cf.ThreadPoolExecutor(max_workers=opts.workers) as executor:
            futures = {executor.submit(client.download_file, plan.url,
                                       known_size=plan.expected_size): plan
                       for plan in plans}
            for index, future in enumerate(cf.as_completed(futures), 1):
                plan = futures[future]
                try:
                    result = future.result()
                except Exception as error:  # noqa: BLE001
                    outcome = DownloadOutcome(plan.url, plan.dest, plan.expected_size,
                                              "failed", str(error))
                    _report_failure(index, total, outcome)
                    manifest.add(outcome.url, outcome.status, error=outcome.error)
                    failed += 1
                else:
                    outcome = DownloadOutcome(plan.url, result.path, plan.expected_size,
                                              result.status)
                    _report(index, total, outcome, result.size)
                    manifest.add(outcome.url, outcome.status, str(outcome.dest),
                                 result.size)
                    if limits is not None and outcome.status in ("downloaded", "resumed"):
                        limits.record(site.id)
                    ok += 1

    elapsed = time.time() - started
    print(f"\nFinished in {elapsed:.1f}s \u2014 {ok} ok, {failed} failed. Output: {opts.output}")
    manifest_path = manifest.finish()
    if manifest_path is not None:
        print(f"Run manifest: {manifest_path}")
    return 0 if failed == 0 else 2


def options_from_args(args: argparse.Namespace,
                      checksum_index: ChecksumIndex | None = None) -> Options:
    languages = tuple(ext.strip() for ext in args.languages.split(",") if ext.strip())
    if args.english_only:
        languages = tuple(dict.fromkeys((*languages, "En")))
    return Options(
        output=normalize_user_path(args.output),
        recursive=not args.no_recursive,
        workers=args.workers,
        scan_workers=args.scan_workers,
        filter_exts=tuple(ext.strip() for ext in args.filter_exts.split(",") if ext.strip()),
        resume=not args.no_resume,
        check_size=not args.no_check_size,
        timeout=args.timeout,
        max_transfer_time=args.max_transfer_time,
        token=args.token,
        list_only=args.list,
        full_site=args.full_site,
        checksum_index=checksum_index,
        bandwidth_limit=args.limit_rate,
        request_rate_limit=args.request_rate,
        host_request_rate_limit=args.host_request_rate,
        regions=tuple(part.strip() for part in args.regions.split(",") if part.strip()),
        exclude_regions=tuple(part.strip() for part in args.exclude_regions.split(",")
                              if part.strip()),
        languages=languages,
        exclude_languages=tuple(part.strip() for part in args.exclude_languages.split(",")
                                if part.strip()),
        fetch_sizes=args.sizes,
        trust_dates=args.trust_dates,
        match_by_name=args.match_by_name,
        proxy=args.proxy,
        cookies_path=args.cookies or "",
    )


def check_updates() -> int:
    """CLI helper for ``--check-updates``."""
    if not UPDATE_MANIFEST_URL:
        print("No update channel configured (set RDOWNLOADER_UPDATE_URL).")
        return 1
    try:
        info = fetch_manifest(UPDATE_MANIFEST_URL)
    except UpdateError as error:
        print(str(error), file=sys.stderr)
        return 1
    if is_newer(__version__, info.version):
        print(f"Update available: {info.version} (current {__version__})")
        print(info.url)
        if info.notes:
            print(info.notes)
    else:
        print(f"{APP_NAME} {__version__} is current.")
    return 0


def verify_collection(folder: str, manifest: str | None) -> int:
    if not manifest:
        print("--verify-folder needs --checksums FILE", file=sys.stderr)
        return 2
    try:
        index = ChecksumIndex.load(normalize_user_path(manifest))
    except ChecksumError as error:
        print(f"Failed to read checksum manifest: {error}", file=sys.stderr)
        return 2
    try:
        results = verify_tree(normalize_user_path(folder), index)
    except OSError as error:
        print(f"Could not verify {folder}: {error}", file=sys.stderr)
        return 1
    bad = [item for item in results if not item.ok]
    missing = sum(1 for item in bad if item.missing)
    print(f"Verified {len(results):,} manifest entries in {folder}: "
          f"{len(results) - len(bad):,} ok, {len(bad) - missing:,} mismatch(es), "
          f"{missing:,} missing.")
    for item in bad[:20]:
        if item.missing:
            print(f"  MISSING  {item.relative}")
        else:
            print(f"  MISMATCH {item.relative}  ({item.algorithm}: expected "
                  f"{item.expected}, got {item.actual})")
    if len(bad) > 20:
        print(f"  ... and {len(bad) - 20:,} more")
    return 0 if not bad else 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.login_window:
        from .login import run_login_window

        return run_login_window(Path(args.login_window))

    if args.check_updates:
        return check_updates()
    if args.verify_folder:
        return verify_collection(args.verify_folder, args.checksums)

    if args.gui or not (args.url or args.full_site):
        try:
            from .gui import run_gui
        except Exception as error:  # noqa: BLE001 - no Tk in this Python build
            print(f"GUI unavailable (needs Python with Tk): {error}")
            return 1
        return run_gui()

    checksum_index = None
    if args.checksums:
        try:
            checksum_index = ChecksumIndex.load(normalize_user_path(args.checksums))
        except ChecksumError as error:
            print(f"Failed to read checksum manifest: {error}", file=sys.stderr)
            return 2
        print(f"Verifying downloads against {len(checksum_index):,} checksum(s).")

    site = site_for_url(args.url or "") or DEFAULT_SITE
    start_url = (site.base_url if args.full_site
                 else normalize_start_url(args.url or ""))
    extra_roots = site.full_site_roots if args.full_site else ()
    opts = options_from_args(args, checksum_index)
    try:
        return run(opts, start_url, extra_roots)
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

