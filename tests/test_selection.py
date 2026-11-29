"""Tests for remembered selections and download-action status rules."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rdownloader.selection import (ACTION_ALL, ACTION_NEW, ACTION_UPDATES,
                                   SelectionStore, restore_selection,
                                   select_with_status, selection_key,
                                   urls_for_action, urls_to_overwrite)
from rdownloader.util import CURRENT, NEW, SIZE_DIFF, UPDATE

CHECKING = "Checking"  # same text as rdownloader.gui.common.CHECKING
STATUSES = {"a": NEW, "b": UPDATE, "c": CURRENT, "d": SIZE_DIFF, "e": NEW}


def status_of(url: str) -> str | None:
    return STATUSES.get(url)


class SelectionKeyTests(unittest.TestCase):
    def test_key_depends_on_url_and_output(self) -> None:
        one = selection_key("https://x/a", "D:/out")
        self.assertEqual(one, selection_key("https://x/a", "D:/out"))
        self.assertNotEqual(one, selection_key("https://x/b", "D:/out"))
        self.assertNotEqual(one, selection_key("https://x/a", "D:/other"))


class SelectionStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "selection.json"

    def test_missing_file_gives_empty_selection(self) -> None:
        self.assertEqual(SelectionStore(self.path).get("k"), [])

    def test_round_trip_and_replace(self) -> None:
        store = SelectionStore(self.path)
        self.assertTrue(store.set("k", ["https://x/b", "https://x/a"]))
        self.assertEqual(store.get("k"), ["https://x/a", "https://x/b"])
        store.set("k", ["https://x/c"])
        self.assertEqual(store.get("k"), ["https://x/c"])

    def test_empty_selection_removes_key(self) -> None:
        store = SelectionStore(self.path)
        store.set("k", ["https://x/a"])
        store.set("k", [])
        self.assertEqual(store.get("k"), [])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("k", data["selections"])

    def test_keys_are_independent(self) -> None:
        store = SelectionStore(self.path)
        store.set("one", ["https://x/a"])
        store.set("two", ["https://x/b"])
        self.assertEqual(store.get("one"), ["https://x/a"])
        self.assertEqual(store.get("two"), ["https://x/b"])

    def test_corrupt_or_wrong_version_is_ignored(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(SelectionStore(self.path).get("k"), [])
        self.path.write_text(json.dumps({"version": 99, "selections": {"k": ["x"]}}),
                             encoding="utf-8")
        self.assertEqual(SelectionStore(self.path).get("k"), [])

    def test_non_string_entries_are_dropped(self) -> None:
        self.path.write_text(json.dumps({"version": 1, "selections": {
            "k": ["https://x/a", 5, None]}}), encoding="utf-8")
        self.assertEqual(SelectionStore(self.path).get("k"), ["https://x/a"])


class RestoreSelectionTests(unittest.TestCase):
    statuses = {"a": NEW, "b": UPDATE, "c": CURRENT, "d": SIZE_DIFF, "e": CHECKING}

    def restore(self, saved, present):  # noqa: ANN001
        return restore_selection(saved, present, lambda url: self.statuses.get(url))

    def test_only_urls_still_present_are_restored(self) -> None:
        self.assertEqual(self.restore(["a", "gone"], ["a", "b"]), {"a"})

    def test_no_saved_selection_starts_empty(self) -> None:
        self.assertEqual(self.restore([], ["a", "b"]), set())

    def test_new_and_update_are_restored(self) -> None:
        self.assertEqual(self.restore(["a", "b", "d"], ["a", "b", "d"]), {"a", "b", "d"})

    def test_current_and_unknown_status_are_dropped(self) -> None:
        self.assertEqual(self.restore(["a", "c", "e"], ["a", "c", "e"]), {"a"})


class DownloadActionTests(unittest.TestCase):
    urls = ["a", "b", "c", "d", "e", "z"]

    def test_new_only_matches_new(self) -> None:
        self.assertEqual(urls_for_action(ACTION_NEW, self.urls, status_of),
                         ["a", "e"])

    def test_updates_include_legacy_size_differs(self) -> None:
        self.assertEqual(urls_for_action(ACTION_UPDATES, self.urls, status_of),
                         ["b", "d"])

    def test_all_is_new_plus_updates(self) -> None:
        self.assertEqual(urls_for_action(ACTION_ALL, self.urls, status_of),
                         ["a", "b", "d", "e"])

    def test_current_and_unknown_are_never_downloaded(self) -> None:
        for action in (ACTION_NEW, ACTION_UPDATES, ACTION_ALL):
            picked = urls_for_action(action, ["c", "z"], status_of)
            self.assertEqual(picked, [])

    def test_unknown_action_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            urls_for_action("selected", self.urls, status_of)

    def test_overwrite_set_is_updates_only(self) -> None:
        self.assertEqual(urls_to_overwrite(["a", "b", "d"], status_of), {"b", "d"})

    def test_select_with_status(self) -> None:
        self.assertEqual(select_with_status(self.urls, status_of, [NEW]), ["a", "e"])


if __name__ == "__main__":
    unittest.main()
