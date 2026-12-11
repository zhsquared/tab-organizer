"""Saving tabs and changing directories, on scratch stores made with
the real eidos command."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta, timezone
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
from tabctl.store_edit import (
    add_tab,
    canonical_time,
    clean_path,
    make_directory,
    remove_directory,
    rename_directory,
    web_address,
)

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")
SAVED = "2026-12-11T05:00:00.000Z"


def make_store(folder: str) -> Path:
    """Blueprint with Workflow below it, and Voyage/Places as a
    combined file with the boards Denver, Berlin and Berlin/Mitte."""
    store = Path(folder)
    create_file(EIDOS, store / "Blueprint" / FILE_NAME)
    create_file(EIDOS, store / "Blueprint" / "Workflow" / FILE_NAME)
    boards = ("Denver", "Berlin", "Berlin/Mitte")
    create_file(EIDOS, store / "Voyage" / "Places" / FILE_NAME, buckets=boards)
    return store


def paths(store: Path) -> list[str]:
    return [d.path for d in directories(EIDOS, store)]


def save(store: Path, path: str, name: str):
    directory = find_directory(EIDOS, store, path)
    return add_tab(EIDOS, directory, f"https://{name}.example/", name, SAVED)


def titles(store: Path, path: str) -> list[str]:
    directory = find_directory(EIDOS, store, path)
    return [t.title for t in list_tabs(EIDOS, directory)]


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main(list(argv))
    return status, out.getvalue(), err.getvalue()


class Spellings(unittest.TestCase):
    def test_an_address_is_encoded_as_a_browser_sends_it(self):
        self.assertEqual(
            web_address(" https://x/é a|b%20c?q=[1] "),
            "https://x/%C3%A9%20a%7Cb%20c?q=[1]",
        )

    def test_a_time_is_utc_with_milliseconds(self):
        east = timezone(timedelta(hours=-5))
        moment = datetime(2026, 12, 11, 0, 30, 15, 123456, tzinfo=east)
        self.assertEqual(canonical_time(moment), "2026-12-11T05:30:15.123Z")
        midnight = datetime(2026, 1, 2, tzinfo=UTC)
        self.assertEqual(canonical_time(midnight), "2026-01-02T00:00:00.000Z")

    def test_a_path_loses_its_outer_slashes(self):
        self.assertEqual(clean_path("/Voyage/Places/"), "Voyage/Places")

    def test_refuses_parts_the_tree_cannot_hold(self):
        for path in ("", "a//b", "a/.hidden", "a/assets", "a/b:c", "what?"):
            with self.subTest(path=path), self.assertRaises(StoreError):
                clean_path(path)


@needs_eidos
class AddTab(unittest.TestCase):
    def test_saves_once_in_a_folder_and_in_a_board(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            first, added = save(store, "Blueprint", "one")
            again, added_again = save(store, "Blueprint", "one")
            save(store, "Voyage/Places/Berlin", "one")
            save(store, "Voyage/Places", "one")
            in_board = list_tabs(
                EIDOS, find_directory(EIDOS, store, "Voyage/Places/Berlin")
            )
            own = titles(store, "Voyage/Places")
            problems, _ = check(EIDOS, store)
        self.assertEqual((added, added_again), (True, False))
        self.assertEqual(first.id, again.id)
        self.assertEqual((first.saved, first.bucket), (SAVED, None))
        self.assertEqual([t.bucket for t in in_board], ["Berlin"])
        self.assertEqual(own, ["one"])
        self.assertEqual(problems, [])

    def test_the_title_defaults_to_the_address(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            directory = find_directory(EIDOS, store, "Blueprint")
            tab, _ = add_tab(
                EIDOS, directory, "https://x.example/", None, SAVED
            )
        self.assertEqual(tab.title, "https://x.example/")


@needs_eidos
class MakeDirectory(unittest.TestCase):
    def test_makes_a_folder_with_the_folders_above_it(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            made = make_directory(EIDOS, store, "Media/Movies/")
            inbox = make_directory(EIDOS, store, "Inbox")
            fields = read_schema(EIDOS, inbox.file).fields
            problems, _ = check(EIDOS, store)
            listed = paths(store)
        self.assertEqual((made.path, made.bucket), ("Media/Movies", None))
        self.assertIn("Media/Movies", listed)
        self.assertNotIn("Media", listed)
        self.assertEqual(fields.get("Group"), "text")
        self.assertEqual(problems, [])

    def test_makes_a_board_under_a_combined_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            made = make_directory(EIDOS, store, "Voyage/Places/Oslo")
            save(store, "Voyage/Places/Oslo", "fjord")
            buckets = read_schema(EIDOS, made.file).buckets
            on_disk = (store / "Voyage" / "Places" / "Oslo").exists()
        self.assertEqual(made.bucket, "Oslo")
        self.assertEqual(buckets, ("Denver", "Berlin", "Berlin/Mitte", "Oslo"))
        self.assertFalse(on_disk)

    def test_refuses_a_directory_that_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            for path in ("Blueprint", "Voyage/Places/Denver"):
                with self.subTest(path=path), self.assertRaises(StoreError):
                    make_directory(EIDOS, store, path)


@needs_eidos
class RenameDirectory(unittest.TestCase):
    def test_a_folder_takes_what_is_below_it_along(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Blueprint/Workflow", "mouse")
            renamed = rename_directory(EIDOS, store, "Blueprint", "Projects")
            listed = paths(store)
            moved = titles(store, "Projects/Workflow")
        self.assertEqual(renamed.path, "Projects")
        self.assertEqual(listed[:2], ["Projects", "Projects/Workflow"])
        self.assertEqual(moved, ["mouse"])

    def test_a_board_takes_its_rows_and_the_boards_below_it(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            save(store, "Voyage/Places/Berlin", "wall")
            save(store, "Voyage/Places/Berlin/Mitte", "tower")
            renamed = rename_directory(
                EIDOS, store, "Voyage/Places/Berlin", "Berlin (DE)"
            )
            buckets = read_schema(EIDOS, renamed.file).buckets
            kept = [
                titles(store, "Voyage/Places/Berlin (DE)"),
                titles(store, "Voyage/Places/Berlin (DE)/Mitte"),
            ]
        self.assertEqual(renamed.bucket, "Berlin (DE)")
        self.assertEqual(
            buckets, ("Denver", "Berlin (DE)", "Berlin (DE)/Mitte")
        )
        self.assertEqual(kept, [["wall"], ["tower"]])

    def test_refuses_a_name_in_use_or_with_a_slash(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            make_directory(EIDOS, store, "Media")
            for path, name in (
                ("Media", "Blueprint"),
                ("Voyage/Places/Denver", "Berlin"),
                ("Media", "a/b"),
            ):
                with self.subTest(name=name), self.assertRaises(StoreError):
                    rename_directory(EIDOS, store, path, name)


@needs_eidos
class RemoveDirectory(unittest.TestCase):
    def test_removes_an_empty_folder_and_its_unused_pictures(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            workflow = store / "Blueprint" / "Workflow"
            (workflow / ASSETS).mkdir()
            (workflow / ASSETS / "left.jpg").write_text("x")
            remove_directory(EIDOS, store, "Blueprint/Workflow")
            gone = not workflow.exists()
            listed = paths(store)
        self.assertTrue(gone)
        self.assertNotIn("Blueprint/Workflow", listed)

    def test_removes_an_empty_board(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            removed = remove_directory(EIDOS, store, "Voyage/Places/Denver")
            buckets = read_schema(EIDOS, removed.file).buckets
        self.assertEqual(buckets, ("Berlin", "Berlin/Mitte"))

    def test_refuses_while_anything_is_inside(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            make_directory(EIDOS, store, "Media")
            (store / "Media" / "notes.md").write_text("keep me")
            save(store, "Blueprint/Workflow", "mouse")
            save(store, "Voyage/Places/Denver", "peak")
            for path in (
                "Blueprint/Workflow",
                "Blueprint",
                "Voyage/Places/Denver",
                "Voyage/Places/Berlin",
                "Media",
            ):
                with self.subTest(path=path), self.assertRaises(StoreError):
                    remove_directory(EIDOS, store, path)
            kept = (store / "Media" / FILE_NAME).exists()
        self.assertTrue(kept)


@needs_eidos
class EditCommands(unittest.TestCase):
    def test_the_commands_say_what_they_did(self):
        with tempfile.TemporaryDirectory() as folder:
            where = ("store", "--store", str(make_store(folder)))
            said = [
                run_cli(*where, "mkdir", "Media")[1],
                run_cli(*where, "mkdir", "Voyage/Places/Oslo")[1],
                run_cli(*where, "add", "Media", "https://a.example/")[1],
                run_cli(*where, "add", "Media", "https://a.example/")[1],
                run_cli(*where, "rename", "Media", "Films")[1],
                run_cli(*where, "rmdir", "Voyage/Places/Oslo")[1],
            ]
            _, added, _ = run_cli(
                *where,
                *("add", "Films", "https://b.example/"),
                *("--title", "B", "--json"),
            )
            status, _, err = run_cli(*where, "rmdir", "Films")
        self.assertEqual(
            said,
            [
                "made the folder Media\n",
                "made the board Voyage/Places/Oslo\n",
                "saved in Media: https://a.example/\n",
                "already in Media: https://a.example/\n",
                "renamed Media to Films\n",
                "removed Voyage/Places/Oslo\n",
            ],
        )
        record = json.loads(added)
        self.assertTrue(record["added"])
        self.assertEqual(record["tab"]["title"], "B")
        self.assertRegex(record["tab"]["saved"], r"^20\d\d-.*\.\d{3}Z$")
        self.assertEqual((status, err), (1, "tabctl: Films holds 2 tabs\n"))


if __name__ == "__main__":
    unittest.main()
