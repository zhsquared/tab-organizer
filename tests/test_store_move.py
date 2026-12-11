"""Moving and removing tabs, on scratch stores made with the real
eidos command."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tabctl.cli import main
from tabctl.eidos import EidosError, find_eidos
from tabctl.store import (
    ASSETS,
    FILE_NAME,
    StoreError,
    check,
    create_file,
    find_directory,
    list_tabs,
)
from tabctl.store_edit import add_tab
from tabctl.store_move import TRASH, attach_picture, move_tab, remove_tab

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")
SAVED = "2026-12-11T05:00:00.000Z"
URL = "https://one.example/"


def make_store(folder: str) -> Path:
    """Blueprint and Media as plain folders, Voyage/Places as a
    combined file with the boards Denver and Berlin."""
    store = Path(folder) / "store"
    create_file(EIDOS, store / "Blueprint" / FILE_NAME)
    create_file(EIDOS, store / "Media" / FILE_NAME)
    places = store / "Voyage" / "Places" / FILE_NAME
    create_file(EIDOS, places, buckets=("Denver", "Berlin"))
    return store


def at(store: Path, path: str):
    return find_directory(EIDOS, store, path)


def save(store: Path, path: str, *, picture: bool = False):
    """Save URL in the directory at path, with a picture when asked."""
    directory = at(store, path)
    tab, _ = add_tab(EIDOS, directory, URL, "one", SAVED)
    if picture:
        source = store.parent / "shot.jpg"
        source.write_text("not really a picture")
        attach_picture(EIDOS, directory.file, tab.id, source)
    return tab


def tabs(store: Path, path: str):
    return list_tabs(EIDOS, at(store, path))


def pictures(store: Path, folder: str) -> list[str]:
    assets = store / folder / ASSETS
    return sorted(p.name for p in assets.iterdir()) if assets.is_dir() else []


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main(list(argv))
    return status, out.getvalue(), err.getvalue()


@needs_eidos
class MoveTab(unittest.TestCase):
    def test_carries_the_row_and_its_picture_to_another_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint", picture=True)
            moved = move_tab(
                EIDOS, at(store, "Blueprint"), URL, at(store, "Media")
            )
            left = tabs(store, "Blueprint")
            (arrived,) = tabs(store, "Media")
            kept = (pictures(store, "Blueprint"), pictures(store, "Media"))
            problems, _ = check(EIDOS, store)
        self.assertEqual(left, ())
        self.assertEqual(arrived, moved)
        self.assertEqual((arrived.title, arrived.saved), ("one", SAVED))
        self.assertEqual(kept, ([], [Path(arrived.picture).name]))
        self.assertEqual(problems, [])

    def test_changes_only_the_bucket_within_a_combined_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            saved = save(store, "Voyage/Places/Denver", picture=True)
            denver, berlin, own = (
                at(store, "Voyage/Places/Denver"),
                at(store, "Voyage/Places/Berlin"),
                at(store, "Voyage/Places"),
            )
            first = move_tab(EIDOS, denver, URL, berlin)
            second = move_tab(EIDOS, berlin, URL, own)
            (now,) = tabs(store, "Voyage/Places")
            still_there = pictures(store, "Voyage/Places")
        self.assertEqual((first.id, first.bucket), (saved.id, "Berlin"))
        self.assertEqual((second.id, second.bucket), (saved.id, None))
        self.assertEqual(now.picture, f"{ASSETS}/{still_there[0]}")

    def test_sets_the_bucket_when_the_target_is_a_board(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint")
            target = at(store, "Voyage/Places/Berlin")
            moved = move_tab(EIDOS, at(store, "Blueprint"), URL, target)
        self.assertEqual(moved.bucket, "Berlin")

    def test_keeps_the_targets_own_tab_when_it_has_the_address(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint", picture=True)
            there = save(store, "Media")
            moved = move_tab(
                EIDOS, at(store, "Blueprint"), URL, at(store, "Media")
            )
            counts = (len(tabs(store, "Blueprint")), len(tabs(store, "Media")))
            left_pictures = pictures(store, "Blueprint")
        self.assertEqual(moved.id, there.id)
        self.assertEqual(counts, (0, 1))
        self.assertEqual(left_pictures, [])

    def test_refuses_a_move_to_itself_or_of_no_tab(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint")
            blueprint, media = at(store, "Blueprint"), at(store, "Media")
            with self.assertRaises(StoreError):
                move_tab(EIDOS, blueprint, URL, blueprint)
            with self.assertRaises(StoreError):
                move_tab(EIDOS, media, URL, blueprint)


@needs_eidos
class RemoveTab(unittest.TestCase):
    def test_goes_to_the_trash_then_for_good(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint", picture=True)
            _, gone = remove_tab(EIDOS, store, at(store, "Blueprint"), URL)
            (binned,) = tabs(store, TRASH)
            in_trash = pictures(store, TRASH)
            _, gone_for_good = remove_tab(EIDOS, store, at(store, TRASH), URL)
            after = (tabs(store, TRASH), pictures(store, TRASH))
            problems, _ = check(EIDOS, store)
        self.assertEqual((gone, gone_for_good), (False, True))
        self.assertEqual(binned.title, "one")
        self.assertEqual(len(in_trash), 1)
        self.assertEqual(after, ((), []))
        self.assertEqual(problems, [])


@needs_eidos
class MoveCommands(unittest.TestCase):
    def test_move_and_rm_say_where_the_tab_went(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint")
            where = ("store", "--store", str(store))
            said = [
                run_cli(*where, "move", "Blueprint", URL, "Media")[1],
                run_cli(*where, "rm", "Media", URL)[1],
                run_cli(*where, "rm", TRASH, URL, "--json")[1],
            ]
            status, _, err = run_cli(*where, "rm", "Media", URL)
        self.assertEqual(
            said[:2], ["moved to Media: one\n", "moved to Trash: one\n"]
        )
        self.assertTrue(json.loads(said[2])["deleted"])
        self.assertEqual(
            (status, err), (1, f"tabctl: Media has no tab at {URL}\n")
        )


if __name__ == "__main__":
    unittest.main()
