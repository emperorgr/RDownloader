"""Name matches must never cross into another scanned remote folder.

The real case: a remote ``spectrum/snakeratnrol.7z`` (170,174 bytes) was matched
by name to ``nes/snakeratnrol.7z`` (another platform's file of the same name),
reported as an Update, and downloaded over that file. The rules below keep a
remote file's local counterpart inside its own folder.
"""

from __future__ import annotations

import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.client import RDownloaderClient
from rdownloader.config import Options
from rdownloader.gui.app import App
from rdownloader.localmatch import HOW_BY_NAME, HOW_MAPPED, resolve_local_file, summarize
from rdownloader.post_run import RunFile, refresh_run_files
from rdownloader.removed import find_removed
from rdownloader.util import (CURRENT, NEW, UPDATE, LocalFileIndex, NameIndex,
                              compare_stat, download_target, is_foreign_folder,
                              scanned_folder_keys)
from tests.fake_server import FakeServer

BASE = "https://lolroms.com/Arcade/FBNeo"
SPEC_URL = BASE + "/spectrum/snakeratnrol.7z"
NES_URL = BASE + "/nes/snakeratnrol.7z"
SPEC_SIZE = 170174
NES_BYTES = b"nes-old" * 40
PAYLOAD = b"abcdefghij" * 500


def _client(output: Path) -> RDownloaderClient:
    return RDownloaderClient(Options(output=output, workers=1, live_bar=False,
                                     quiet=True, timeout=10))


class _Var:
    def __init__(self, value: str) -> None:
        self._value = value

    def get(self) -> str:
        return self._value


class ForeignFolderRuleTests(unittest.TestCase):
    def test_scanned_keys_include_parents_and_base_only_for_root_files(self) -> None:
        keys = scanned_folder_keys([BASE + "/nes/a/x.7z", BASE + "/spectrum/y.7z"], BASE)
        self.assertEqual(keys, frozenset({"nes", "nes/a", "spectrum"}))
        root_keys = scanned_folder_keys([BASE + "/top.7z"], BASE)
        self.assertEqual(root_keys, frozenset({""}))

    def test_other_scanned_folder_is_foreign_own_and_unrelated_are_not(self) -> None:
        scanned = frozenset({"nes", "spectrum", "spectrum/nes"})
        self.assertTrue(is_foreign_folder(("nes",), "spectrum", scanned))
        self.assertTrue(is_foreign_folder(("old", "nes"), "spectrum", scanned))
        self.assertFalse(is_foreign_folder(("nes",), "nes", scanned))
        self.assertFalse(is_foreign_folder(("spectrum", "nes"), "spectrum/nes", scanned))
        self.assertFalse(is_foreign_folder(("_extra",), "spectrum", scanned))
        self.assertFalse(is_foreign_folder((), "spectrum", scanned))
        self.assertFalse(is_foreign_folder(("nes",), "spectrum", None))


class ResolverRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "Output"
        (self.out / "nes").mkdir(parents=True)
        (self.out / "nes" / "snakeratnrol.7z").write_bytes(NES_BYTES)
        self.urls = [SPEC_URL, NES_URL]
        self.scanned = scanned_folder_keys(self.urls, BASE)

    def _resolve(self, url: str, size: int | None, scanned=None):  # noqa: ANN001
        return resolve_local_file(
            url, BASE, self.out, size, index=LocalFileIndex(),
            name_index=NameIndex.build(self.out), scanned_folders=scanned)

    def test_without_the_rule_the_spectrum_file_matches_the_nes_file(self) -> None:
        # Root cause as it was: nothing stopped a by-name match into 'nes'.
        resolution = self._resolve(SPEC_URL, SPEC_SIZE)
        self.assertEqual(resolution.how, HOW_BY_NAME)
        self.assertEqual(resolution.path, self.out / "nes" / "snakeratnrol.7z")

    def test_spectrum_file_is_new_and_nes_file_is_not_a_candidate(self) -> None:
        resolution = self._resolve(SPEC_URL, SPEC_SIZE, self.scanned)
        self.assertFalse(resolution.found)
        self.assertIsNone(resolution.how)
        self.assertEqual(compare_stat(None, SPEC_SIZE, None)[0], NEW)
        self.assertEqual(summarize([resolution]).not_found, 1)

    def test_nes_file_is_mapped_to_its_own_counterpart(self) -> None:
        resolution = self._resolve(NES_URL, len(NES_BYTES), self.scanned)
        self.assertEqual(resolution.how, HOW_MAPPED)
        self.assertEqual(resolution.path, self.out / "nes" / "snakeratnrol.7z")

    def test_flat_reorganised_folder_still_matches_by_name_when_unique(self) -> None:
        flat = self.out / "_Extra"
        flat.mkdir()
        (flat / "game.7z").write_bytes(b"g" * 10)
        game_url = BASE + "/nes/game.7z"
        scanned = scanned_folder_keys([game_url, SPEC_URL], BASE)
        resolution = resolve_local_file(
            game_url, BASE, self.out, 10, index=LocalFileIndex(),
            name_index=NameIndex.build(self.out), scanned_folders=scanned)
        self.assertEqual(resolution.how, HOW_BY_NAME)
        self.assertEqual(resolution.path, flat / "game.7z")

    def test_removed_detection_keeps_the_nes_file_for_its_own_remote_file(self) -> None:
        nes = self._resolve(NES_URL, len(NES_BYTES), self.scanned)
        spec = self._resolve(SPEC_URL, SPEC_SIZE, self.scanned)
        matched = [nes.path, spec.path] + list(nes.candidates) + list(spec.candidates)
        removed = find_removed(self.out, [self.out / "nes", self.out / "spectrum"],
                               [p for p in matched if p is not None])
        self.assertEqual(removed, [])

    def test_nes_file_is_to_delete_only_when_no_remote_nes_file_exists(self) -> None:
        # The scan has a nes folder, but not this file: nothing claims it.
        scan = scanned_folder_keys([SPEC_URL, BASE + "/nes/other.7z"], BASE)
        spec = self._resolve(SPEC_URL, SPEC_SIZE, scan)
        removed = find_removed(self.out, [self.out / "nes", self.out / "spectrum"],
                               [p for p in [spec.path] if p is not None])
        self.assertEqual([item.path for item in removed], [self.out / "nes" / "snakeratnrol.7z"])


class DownloadTargetGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "Output"
        self.scanned = scanned_folder_keys([SPEC_URL, NES_URL], BASE)

    def test_target_in_another_scanned_folder_falls_back_to_the_mapped_path(self) -> None:
        target, warning = download_target(
            self.out, SPEC_URL, BASE, target_override=self.out / "nes" / "snakeratnrol.7z",
            foreign_folders=self.scanned)
        self.assertEqual(target, self.out / "spectrum" / "snakeratnrol.7z")
        self.assertIsNotNone(warning)
        self.assertIn("another scanned remote folder", warning)

    def test_without_the_guard_the_override_is_kept(self) -> None:
        target, warning = download_target(
            self.out, SPEC_URL, BASE, target_override=self.out / "nes" / "snakeratnrol.7z")
        self.assertEqual(target, self.out / "nes" / "snakeratnrol.7z")
        self.assertIsNone(warning)

    def test_flat_folder_and_own_folder_targets_are_kept(self) -> None:
        flat, flat_warning = download_target(
            self.out, SPEC_URL, BASE, target_override=self.out / "_Extra" / "x.7z",
            foreign_folders=self.scanned)
        own, own_warning = download_target(
            self.out, SPEC_URL, BASE, target_override=self.out / "spectrum" / "x.7z",
            foreign_folders=self.scanned)
        self.assertEqual(flat, self.out / "_Extra" / "x.7z")
        self.assertIsNone(flat_warning)
        self.assertEqual(own, self.out / "spectrum" / "x.7z")
        self.assertIsNone(own_warning)

    def test_client_plan_applies_the_guard(self) -> None:
        client = _client(self.out)
        client.start = BASE
        plan = client.plan_download(SPEC_URL, self.out / "nes" / "snakeratnrol.7z",
                                    foreign_folders=self.scanned)
        self.assertEqual(plan.dest, self.out / "spectrum" / "snakeratnrol.7z")


class DownloadLayoutTests(unittest.TestCase):
    def test_download_lands_in_its_own_folder_and_leaves_the_nes_file_alone(self) -> None:
        with FakeServer(PAYLOAD) as server, TemporaryDirectory() as tmp:
            out = Path(tmp) / "Output"
            (out / "nes").mkdir(parents=True)
            nes_file = out / "nes" / "snakeratnrol.7z"
            nes_file.write_bytes(NES_BYTES)
            base = server.url
            spec_url = base + "spectrum/snakeratnrol.7z"
            scanned = scanned_folder_keys(
                [spec_url, base + "nes/snakeratnrol.7z"], base)
            client = _client(out)
            client.start = base
            result = client.download_file(
                spec_url, target_override=nes_file, known_size=len(PAYLOAD),
                foreign_folders=scanned)
            self.assertEqual(result.path, out / "spectrum" / "snakeratnrol.7z")
            self.assertEqual(result.path.read_bytes(), PAYLOAD)
            self.assertEqual(nes_file.read_bytes(), NES_BYTES)


class AppTargetRuleTests(unittest.TestCase):
    """Drive App._resolved_download_targets without a Tk window."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "Output"
        self.scanned = scanned_folder_keys([SPEC_URL, NES_URL], BASE)

    def _app(self, status: dict, matched: dict):  # noqa: ANN201
        fake = types.SimpleNamespace(
            _scan_base_url=BASE, url=_Var(BASE), out=_Var(str(self.out)),
            _file_update=dict(status), _file_local_path={k: Path(v) for k, v in matched.items()},
            _scanned_folder_keys=self.scanned, logs=[])
        fake._append = fake.logs.append
        fake._expected_download_path = types.MethodType(App._expected_download_path, fake)
        return fake

    def test_stale_spectrum_match_into_nes_is_redirected_to_spectrum(self) -> None:
        nes_path = self.out / "nes" / "snakeratnrol.7z"
        fake = self._app({SPEC_URL: UPDATE, NES_URL: CURRENT},
                         {SPEC_URL: nes_path, NES_URL: nes_path})
        resolved = App._resolved_download_targets(fake, [SPEC_URL], {})
        self.assertEqual(resolved[SPEC_URL], self.out / "spectrum" / "snakeratnrol.7z")
        self.assertTrue(any("another scanned remote folder" in line for line in fake.logs))

    def test_two_remote_files_for_one_local_path_write_it_once(self) -> None:
        first = BASE + "/nes/snakeratnrol.7z"
        second = BASE + "/nes/snakeratnrol%2e7z"
        fake = self._app({first: NEW, second: NEW}, {})
        resolved = App._resolved_download_targets(fake, [first, second], {})
        written = [url for url, target in resolved.items() if target is not None]
        self.assertEqual(len(written), 1)
        self.assertEqual(fake._target_conflicts, {first, second} - set(written))
        self.assertTrue(any("also the target of another remote file" in line
                            for line in fake.logs))

    def test_file_matched_by_another_remote_file_is_not_overwritten(self) -> None:
        flat = self.out / "_Extra" / "game.7z"
        other = BASE + "/nes/game.7z"
        mine = BASE + "/spectrum/game.7z"
        fake = self._app({other: CURRENT, mine: UPDATE},
                         {other: flat, mine: flat})
        resolved = App._resolved_download_targets(fake, [mine], {})
        self.assertIsNone(resolved[mine])
        self.assertTrue(any("matched local file of another remote file" in line
                            for line in fake.logs))


class PostRunWrongLocationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "Output"

    def test_written_elsewhere_than_expected_is_wrong_location(self) -> None:
        nes_file = self.out / "nes" / "snakeratnrol.7z"
        nes_file.parent.mkdir(parents=True)
        nes_file.write_bytes(PAYLOAD)
        row_file = RunFile(
            url=SPEC_URL, target=nes_file, remote_size=len(PAYLOAD), remote_date=None,
            previous_status=NEW, reported_ok=True,
            expected=self.out / "spectrum" / "snakeratnrol.7z")
        row = refresh_run_files([row_file], compare_root=None).rows[SPEC_URL]
        self.assertTrue(row.incomplete)
        self.assertIn("Wrong location", row.reason)
        self.assertEqual(row.status, NEW)

    def test_written_at_expected_place_is_not_flagged(self) -> None:
        spec_file = self.out / "spectrum" / "snakeratnrol.7z"
        spec_file.parent.mkdir(parents=True)
        spec_file.write_bytes(PAYLOAD)
        row_file = RunFile(
            url=SPEC_URL, target=spec_file, remote_size=len(PAYLOAD), remote_date=None,
            previous_status=NEW, reported_ok=True, expected=spec_file)
        row = refresh_run_files([row_file], compare_root=None).rows[SPEC_URL]
        self.assertFalse(row.incomplete)
        self.assertEqual(row.reason, "")


if __name__ == "__main__":
    unittest.main()
