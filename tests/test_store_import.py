"""Importing a TABS.md tree, on scratch stores made with the real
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
    FILE_NAME,
    SavedTab,
    StoreError,
    check,
    count_tabs,
    find_directory,
    list_tabs,
)
from tabctl.store_cli import markdown_line
from tabctl.store_import import import_tree, parse_tabs

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")

INBOX = """# Inbox

## drone

- [Frame \\[5 inch\\]](https://a.example/frame)
- [Frame \\[5 inch\\]](https://a.example/frame)

## Saved at 2021-01-15 18:05

- [Spaced](<https://b.example/a file (1).pdf>)
"""
MEDIA = "# Media\n\n- [Film](https://c.example/)\n* [](https://d.example/)\n"


def write_tree(root: Path, files: dict[str, str]) -> Path:
    for path, text in files.items():
        file = root / path / "TABS.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    return root


class ParseTabs(unittest.TestCase):
    def test_reads_titles_addresses_and_groups(self):
        rows, odd = parse_tabs(INBOX)
        self.assertEqual(odd, [])
        self.assertEqual(
            rows,
            [
                {
                    "Title": "Frame [5 inch]",
                    "URL": "https://a.example/frame",
                    "Group": "drone",
                },
                {
                    "Title": "Frame [5 inch]",
                    "URL": "https://a.example/frame",
                    "Group": "drone",
                },
                {
                    "Title": "Spaced",
                    "URL": "https://b.example/a%20file%20(1).pdf",
                    "Group": "Saved at 2021-01-15 18:05",
                },
            ],
        )

    def test_an_empty_title_becomes_the_address(self):
        rows, _ = parse_tabs(MEDIA)
        self.assertEqual(
            rows[1],
            {"Title": "https://d.example/", "URL": "https://d.example/"},
        )

    def test_names_list_lines_that_are_not_tabs(self):
        _, odd = parse_tabs(
            "- [ok](https://x/)\n- a note\n\ntext\n* [broken(https://y/)\n"
        )
        self.assertEqual(odd, [2, 5])

    def test_reads_back_what_store_ls_prints(self):
        tab = SavedTab(
            "id", "A [b] \\c", "https://x/(y)?q=1", None, None, None, None
        )
        rows, _ = parse_tabs(markdown_line(tab))
        self.assertEqual(rows, [{"Title": tab.title, "URL": tab.url}])

    def test_encodes_what_an_address_cannot_hold(self):
        rows, _ = parse_tabs("- [x](<https://x/é a|b%20c>)\n")
        self.assertEqual(rows[0]["URL"], "https://x/%C3%A9%20a%7Cb%20c")


@needs_eidos
class ImportTree(unittest.TestCase):
    def test_every_tab_arrives_once_in_its_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            source = write_tree(
                Path(folder) / "Tabs",
                {
                    "Inbox": INBOX,
                    "Media": MEDIA,
                    "Media/Books": "# Books\n",
                    "Voyage": "",
                },
            )
            store = Path(folder) / "store"
            store.mkdir()
            import_tree(EIDOS, source, store)
            counted = {d.path: n for d, n in count_tabs(EIDOS, store)}
            inbox = list_tabs(EIDOS, find_directory(EIDOS, store, "Inbox"))
            problems, files = check(EIDOS, store)
        self.assertEqual(
            counted, {"Inbox": 3, "Media": 2, "Media/Books": 0, "Voyage": 0}
        )
        self.assertEqual(
            [t.group for t in inbox],
            ["drone", "drone", "Saved at 2021-01-15 18:05"],
        )
        self.assertEqual([t.saved for t in inbox], [None, None, None])
        self.assertEqual((problems, files), ([], 4))

    def test_refuses_odd_lines_and_a_store_that_holds_tabs(self):
        with tempfile.TemporaryDirectory() as folder:
            source = write_tree(Path(folder) / "Tabs", {"Media": MEDIA})
            store = Path(folder) / "store"
            store.mkdir()
            import_tree(EIDOS, source, store)
            with self.assertRaises(StoreError) as full:
                import_tree(EIDOS, source, store)
            odd = write_tree(Path(folder) / "Odd", {"Notes": "- a note\n"})
            empty = Path(folder) / "empty"
            empty.mkdir()
            with self.assertRaises(StoreError) as noted:
                import_tree(EIDOS, odd, empty)
            nothing = list(empty.rglob(FILE_NAME))
        self.assertIn("already holds tabs", str(full.exception))
        self.assertIn("Notes/TABS.md:1", str(noted.exception))
        self.assertEqual(nothing, [])


@needs_eidos
class ImportCommand(unittest.TestCase):
    def test_says_how_many_tabs_arrived(self):
        with tempfile.TemporaryDirectory() as folder:
            source = write_tree(
                Path(folder) / "Tabs", {"Inbox": INBOX, "Media": MEDIA}
            )
            store = Path(folder) / "store"
            store.mkdir()
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                status = main(
                    [
                        "store",
                        "--store",
                        str(store),
                        "import",
                        str(source),
                        "--json",
                    ]
                )
        self.assertEqual(status, 0)
        self.assertEqual(
            json.loads(out.getvalue()),
            [{"path": "Inbox", "tabs": 3}, {"path": "Media", "tabs": 2}],
        )


if __name__ == "__main__":
    unittest.main()
