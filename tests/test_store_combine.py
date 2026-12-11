"""Combining folders into boards and splitting them back, on scratch
stores made with the real eidos command."""

import io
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
    directories,
    find_directory,
    list_tabs,
    read_schema,
)
from tabctl.store_combine import WORK, combine, split
from tabctl.store_edit import add_tab
from tabctl.store_move import attach_picture

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")
SAVED = "2026-12-11T05:00:00.000Z"


def save(store: Path, path: str, name: str, *, picture: bool = False):
    directory = find_directory(EIDOS, store, path)
    tab, _ = add_tab(EIDOS, directory, f"https://{name}.example/", name, SAVED)
    if picture:
        source = store.parent / f"{name}.jpg"
        source.write_text(f"picture of {name}")
        attach_picture(EIDOS, directory.file, tab.id, source)
    return tab


def make_store(folder: str) -> Path:
    """Voyage with its own tab, Places below it with a tab, and
    Denver and Berlin below Places, each with a tab and a picture."""
    store = Path(folder) / "store"
    for path in (
        "Voyage",
        "Voyage/Places",
        "Voyage/Places/Denver",
        "Voyage/Places/Berlin",
    ):
        create_file(EIDOS, store / path / FILE_NAME)
    save(store, "Voyage", "trip")
    save(store, "Voyage/Places", "map")
    save(store, "Voyage/Places/Denver", "peak", picture=True)
    save(store, "Voyage/Places/Berlin", "wall", picture=True)
    return store


def snapshot(store: Path) -> dict[str, list[tuple[str, str | None, bool]]]:
    """Each directory's tabs as (title, saved, picture on disk)."""
    shot = {}
    for directory in directories(EIDOS, store):
        folder = directory.file.parent
        shot[directory.path] = [
            (
                t.title,
                t.saved,
                bool(t.picture and (folder / t.picture).is_file()),
            )
            for t in list_tabs(EIDOS, directory)
        ]
    return shot


@needs_eidos
class CombineAndSplit(unittest.TestCase):
    def test_combine_keeps_every_tab_as_a_board_then_split_restores_folders(
        self,
    ):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            before = snapshot(store)
            tabs, boards = combine(EIDOS, store, "Voyage/Places")
            combined = snapshot(store)
            buckets = read_schema(
                EIDOS, store / "Voyage/Places" / FILE_NAME
            ).buckets
            gone = not (store / "Voyage/Places/Denver").exists()
            problems, _ = check(EIDOS, store)
            split_tabs, folders = split(EIDOS, store, "Voyage/Places")
            after = snapshot(store)
            leftovers = (store / "Voyage/Places" / WORK).exists()
            problems_after, _ = check(EIDOS, store)
        self.assertEqual((tabs, boards), (3, 2))
        self.assertEqual(combined, before)
        self.assertEqual(buckets, ("Berlin", "Denver"))
        self.assertTrue(gone)
        self.assertEqual(problems, [])
        self.assertEqual((split_tabs, folders), (3, 2))
        self.assertEqual(after, before)
        self.assertFalse(leftovers)
        self.assertEqual(problems_after, [])

    def test_combining_higher_up_keeps_the_boards_of_a_combined_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            combine(EIDOS, store, "Voyage/Places")
            combine(EIDOS, store, "Voyage")
            boards = read_schema(EIDOS, store / "Voyage" / FILE_NAME).buckets
            berlin = snapshot(store)["Voyage/Places/Berlin"]
            files = sorted(p.parent.name for p in store.rglob(FILE_NAME))
        self.assertEqual(boards, ("Places", "Places/Berlin", "Places/Denver"))
        self.assertEqual(berlin, [("wall", SAVED, True)])
        self.assertEqual(files, ["Voyage"])

    def test_refuses_what_it_cannot_do_safely(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            (store / "Voyage/Places/Denver/notes.md").write_text("keep")
            with self.assertRaises(StoreError) as strangers:
                combine(EIDOS, store, "Voyage/Places")
            for path in ("Voyage/Places/Berlin", "Nowhere"):
                with self.subTest(path=path), self.assertRaises(StoreError):
                    combine(EIDOS, store, path)
            with self.assertRaises(StoreError):
                split(EIDOS, store, "Voyage")
            untouched = snapshot(store)
        self.assertIn(
            "Voyage/Places/Denver/notes.md", str(strangers.exception)
        )
        self.assertEqual(len(untouched), 4)

    def test_split_will_not_overwrite_a_folder_that_has_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            combine(EIDOS, store, "Voyage/Places")
            create_file(EIDOS, store / "Voyage/Places/Berlin" / FILE_NAME)
            with self.assertRaises(StoreError):
                split(EIDOS, store, "Voyage/Places")
            still = (store / "Voyage/Places" / FILE_NAME).is_file()
            assets = (store / "Voyage/Places" / ASSETS).is_dir()
        self.assertTrue(still and assets)


@needs_eidos
class CombineCommands(unittest.TestCase):
    def test_the_commands_say_what_they_made(self):
        with tempfile.TemporaryDirectory() as folder:
            where = ("store", "--store", str(make_store(folder)))
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                main([*where, "combine", "Voyage/Places/"])
                main([*where, "split", "Voyage/Places"])
        self.assertEqual(
            out.getvalue(),
            "Voyage/Places: one file, 3 tabs on 2 boards\n"
            "Voyage/Places: 3 tabs into 2 folders\n",
        )


if __name__ == "__main__":
    unittest.main()
