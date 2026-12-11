"""The store's readers and `tabctl store`, on scratch stores made
with the real eidos command."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tabctl.cli import main
from tabctl.eidos import EidosError, find_eidos, run
from tabctl.store import (
    FILE_NAME,
    TABLE,
    StoreError,
    check,
    count_tabs,
    create_file,
    directories,
    find_directory,
    find_store,
    list_tabs,
)

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")


def add_rows(file: Path, rows: list[dict]) -> None:
    insert = ("--table", TABLE, "--insert", json.dumps(rows))
    run(EIDOS, "data", "mutate", str(file), *insert)


def tab(title: str, **more) -> dict:
    return {"Title": title, "URL": f"https://{title}.example/", **more}


def make_store(folder: str) -> Path:
    """Inbox, Blueprint with Workflow below it, and Voyage/Places as a
    combined file with two boards."""
    store = Path(folder)
    create_file(EIDOS, store / "Inbox" / FILE_NAME, group=True)
    create_file(EIDOS, store / "Blueprint" / FILE_NAME)
    create_file(EIDOS, store / "Blueprint" / "Workflow" / FILE_NAME)
    places = store / "Voyage" / "Places" / FILE_NAME
    create_file(EIDOS, places, buckets=("Denver", "Berlin"))
    add_rows(store / "Blueprint" / FILE_NAME, [tab("one"), tab("two")])
    add_rows(
        places,
        [tab("d1", Bucket="Denver"), tab("b1", Bucket="Berlin"), tab("p1")],
    )
    return store


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main(list(argv))
    return status, out.getvalue(), err.getvalue()


class FindStore(unittest.TestCase):
    def test_the_named_folder_wins(self):
        with tempfile.TemporaryDirectory() as folder:
            found = find_store({"TABCTL_STORE": "/elsewhere"}, folder)
        self.assertEqual(found, Path(folder))

    def test_reads_the_environment_then_the_config_file(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "tab-organizer" / "config.toml"
            config.parent.mkdir()
            config.write_text(f'store = "{folder}"\n')
            environ = {"XDG_CONFIG_HOME": folder}
            self.assertEqual(find_store(environ), Path(folder))
            environ["TABCTL_STORE"] = str(config.parent)
            self.assertEqual(find_store(environ), config.parent)

    def test_says_how_to_name_a_store_when_none_is_set(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            self.assertRaises(StoreError) as raised,
        ):
            find_store({"XDG_CONFIG_HOME": folder})
        self.assertIn("TABCTL_STORE", str(raised.exception))

    def test_refuses_a_store_that_is_not_a_folder(self):
        with self.assertRaises(StoreError):
            find_store({}, "/nonexistent/store")


@needs_eidos
class Directories(unittest.TestCase):
    def test_lists_folders_then_their_boards_in_tree_order(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            (store / ".stversions" / "Old").mkdir(parents=True)
            (store / ".stversions" / "Old" / FILE_NAME).write_text("x")
            found = directories(EIDOS, store)
        self.assertEqual(
            [(d.path, d.bucket) for d in found],
            [
                ("Blueprint", None),
                ("Blueprint/Workflow", None),
                ("Inbox", None),
                ("Voyage/Places", None),
                ("Voyage/Places/Denver", "Denver"),
                ("Voyage/Places/Berlin", "Berlin"),
            ],
        )

    def test_counts_a_folders_own_tabs_apart_from_its_boards(self):
        with tempfile.TemporaryDirectory() as folder:
            counted = count_tabs(EIDOS, make_store(folder))
        self.assertEqual(
            {d.path: n for d, n in counted},
            {
                "Blueprint": 2,
                "Blueprint/Workflow": 0,
                "Inbox": 0,
                "Voyage/Places": 1,
                "Voyage/Places/Denver": 1,
                "Voyage/Places/Berlin": 1,
            },
        )

    def test_lists_the_tabs_of_a_folder_and_of_a_board(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            plain = find_directory(EIDOS, store, "Blueprint/")
            board = find_directory(EIDOS, store, "Voyage/Places/Denver")
            own = find_directory(EIDOS, store, "Voyage/Places")
            titles = [
                [t.title for t in list_tabs(EIDOS, d)]
                for d in (plain, board, own)
            ]
            with self.assertRaises(StoreError):
                find_directory(EIDOS, store, "Voyage")
        self.assertEqual(titles, [["one", "two"], ["d1"], ["p1"]])


@needs_eidos
class Check(unittest.TestCase):
    def test_finds_nothing_in_a_standard_store(self):
        with tempfile.TemporaryDirectory() as folder:
            problems, files = check(EIDOS, make_store(folder))
        self.assertEqual(problems, [])
        self.assertEqual(files, 4)

    def test_names_what_differs_from_the_standard(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            bare = store / "Bare" / FILE_NAME
            bare.parent.mkdir()
            fields = json.dumps([{"name": "Title", "type": "text"}])
            new = ("--title", "Bare", "--table", TABLE, "--fields", fields)
            run(EIDOS, "file", "new", str(bare), *new)
            places = store / "Voyage" / "Places" / FILE_NAME
            add_rows(places, [tab("o1", Bucket="Oslo")])
            (store / "Broken").mkdir()
            (store / "Broken" / FILE_NAME).write_text("not a database")
            conflict = "tabs.sync-conflict-20261211-010203-ABCDEFG.eidos"
            (store / "Blueprint" / conflict).write_text("x")
            problems, _ = check(EIDOS, store)
        found = {(p.path, p.text.split(":")[0]) for p in problems}
        self.assertEqual(
            found,
            {
                (f"Blueprint/{conflict}", "a Syncthing conflict copy"),
                ("Bare", "no field URL"),
                ("Bare", "no field Picture"),
                ("Bare", "no field Saved"),
                ("Bare", "the first view is not Gallery"),
                ("Broken", "eidos cannot read it"),
                (
                    "Voyage/Places",
                    "Bucket values with no declared option, so no board",
                ),
            },
        )


@needs_eidos
class StoreCommand(unittest.TestCase):
    def test_tree_ls_and_check_print_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            store = str(make_store(folder))
            _, tree, _ = run_cli("store", "--store", store, "tree")
            _, tabs, _ = run_cli("store", "--store", store, "ls", "Blueprint")
            status, checked, _ = run_cli("store", "--store", store, "check")
        self.assertIn("    1  Voyage/Places/Berlin (board)", tree)
        self.assertTrue(tree.endswith("5 tabs in 6 directories\n"))
        self.assertEqual(
            tabs,
            "- [one](https://one.example/)\n- [two](https://two.example/)\n",
        )
        self.assertEqual((status, checked), (0, "no problems in 4 files\n"))

    def test_json_carries_each_tab_and_check_exits_1_on_a_problem(self):
        with tempfile.TemporaryDirectory() as folder:
            store = make_store(folder)
            where = ("store", "--store", str(store))
            _, tabs, _ = run_cli(
                *where, "ls", "Voyage/Places/Berlin", "--json"
            )
            (store / "Inbox" / FILE_NAME).write_text("not a database")
            status, checked, _ = run_cli(*where, "check")
        (only,) = json.loads(tabs)
        self.assertEqual(
            (only["title"], only["bucket"], only["picture"]),
            ("b1", "Berlin", None),
        )
        self.assertEqual(status, 1)
        self.assertIn("Inbox: eidos cannot read it", checked)

    def test_says_what_is_missing_and_exits_1(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": folder}),
        ):
            os.environ.pop("TABCTL_STORE", None)
            status, _, err = run_cli("store", "tree")
            missing = run_cli("store", "--store", folder, "ls", "Nowhere")
        self.assertEqual(status, 1)
        self.assertIn("no store", err)
        self.assertEqual(missing[0], 1)
        self.assertIn("no directory 'Nowhere'", missing[2])


if __name__ == "__main__":
    unittest.main()
