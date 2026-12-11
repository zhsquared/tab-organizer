"""The eidos wrapper, against the real command on scratch files.

Tests that need eidos skip themselves where it is not installed.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tabctl.eidos import (
    PAGE_ROWS,
    PAGING_TRIES,
    STALE_REVISION,
    EidosError,
    find_eidos,
    query_rows,
    read_revision,
    retry_stale,
    run,
)

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")

FIELDS = [
    {"name": "Title", "type": "text"},
    {"name": "URL", "type": "url"},
]


def make_file(folder: str) -> Path:
    file = Path(folder) / "tabs.eidos"
    run(
        EIDOS,
        "file",
        "new",
        str(file),
        *("--title", "Scratch", "--table", "Tabs"),
        *("--label-field", "Title", "--fields", json.dumps(FIELDS)),
    )
    return file


def insert(file: Path, titles, *, expected_revision: str | None = None):
    rows = [{"Title": t, "URL": f"https://{t}.example/"} for t in titles]
    args = ["data", "mutate", str(file), "--table", "Tabs"]
    args += ["--insert", json.dumps(rows)]
    if expected_revision is not None:
        args += ["--expected-revision", expected_revision]
    return run(EIDOS, *args)


def make_command(folder: str, name: str = "eidos") -> Path:
    command = Path(folder) / name
    command.parent.mkdir(parents=True, exist_ok=True)
    command.write_text("#!/bin/sh\n")
    command.chmod(0o755)
    return command


class FindEidos(unittest.TestCase):
    def test_takes_the_named_path(self):
        found = find_eidos({"TABCTL_EIDOS": "/opt/x/eidos", "PATH": "/bin"})
        self.assertEqual(found, Path("/opt/x/eidos"))

    def test_looks_on_the_path(self):
        with tempfile.TemporaryDirectory() as folder:
            command = make_command(folder)
            self.assertEqual(find_eidos({"PATH": folder}), command)

    def test_falls_back_to_local_bin(self):
        with tempfile.TemporaryDirectory() as home:
            command = make_command(f"{home}/.local/bin")
            empty = f"{home}/empty"
            Path(empty).mkdir()
            found = find_eidos({"PATH": empty, "HOME": home})
            self.assertEqual(found, command)

    def test_says_when_there_is_none(self):
        with (
            tempfile.TemporaryDirectory() as home,
            self.assertRaises(EidosError) as raised,
        ):
            find_eidos({"PATH": home, "HOME": home})
        self.assertEqual(raised.exception.code, "no-eidos")


class Run(unittest.TestCase):
    @needs_eidos
    def test_returns_the_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            file = make_file(folder)
            answer = run(EIDOS, "file", "inspect", str(file))
        self.assertEqual(answer["revision"], "1")

    @needs_eidos
    def test_raises_with_the_code_eidos_gave(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            self.assertRaises(EidosError) as raised,
        ):
            run(EIDOS, "file", "inspect", f"{folder}/none.eidos")
        self.assertEqual(raised.exception.code, "not-found")
        self.assertIn("none.eidos", str(raised.exception))

    def test_says_when_the_command_is_missing(self):
        with self.assertRaises(EidosError) as raised:
            run(Path("/nonexistent/eidos"), "file", "inspect", "x.eidos")
        self.assertEqual(raised.exception.code, "no-eidos")

    def test_keeps_output_that_is_not_error_json(self):
        """A crash prints no error JSON; its text is the message."""
        with tempfile.TemporaryDirectory() as folder:
            command = make_command(folder)
            command.write_text("#!/bin/sh\necho broken >&2\nexit 3\n")
            with self.assertRaises(EidosError) as raised:
                run(command, "file", "inspect", "x.eidos")
        self.assertEqual(raised.exception.code, "failed")
        self.assertIn("broken", str(raised.exception))


class QueryRows(unittest.TestCase):
    @needs_eidos
    def test_reads_past_one_page(self):
        titles = [f"t{n}" for n in range(2 * PAGE_ROWS + 50)]
        with tempfile.TemporaryDirectory() as folder:
            file = make_file(folder)
            insert(file, titles)
            got = query_rows(EIDOS, file, "Tabs")
            inspected = run(EIDOS, "file", "inspect", str(file))
        self.assertEqual([r["Title"] for r in got.rows], titles)
        self.assertEqual(got.revision, inspected["revision"])

    @needs_eidos
    def test_filters_rows_and_picks_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            file = make_file(folder)
            insert(file, ["a", "b", "c"])
            got = query_rows(
                EIDOS,
                file,
                "Tabs",
                where={"field": "Title", "op": "eq", "value": "b"},
                fields=("Title",),
            )
        self.assertEqual(len(got.rows), 1)
        self.assertEqual(got.rows[0]["Title"], "b")
        self.assertNotIn("URL", got.rows[0])

    def test_starts_over_when_the_file_moves_between_pages(self):
        full = [{"Title": str(n)} for n in range(PAGE_ROWS)]
        pages = [
            {"revision": "4", "rows": full},
            {"revision": "5", "rows": []},
            {"revision": "5", "rows": full},
            {"revision": "5", "rows": [{"Title": "last"}]},
        ]
        with mock.patch("tabctl.eidos.run", side_effect=pages) as ran:
            got = query_rows(Path("eidos"), Path("f.eidos"), "Tabs")
        self.assertEqual(got.revision, "5")
        self.assertEqual(len(got.rows), PAGE_ROWS + 1)
        self.assertEqual(ran.call_count, len(pages))

    def test_gives_up_on_a_file_that_keeps_moving(self):
        full = [{"Title": str(n)} for n in range(PAGE_ROWS)]
        pages = []
        for attempt in range(PAGING_TRIES):
            pages += [
                {"revision": str(2 * attempt), "rows": full},
                {"revision": str(2 * attempt + 1), "rows": []},
            ]
        with (
            mock.patch("tabctl.eidos.run", side_effect=pages),
            self.assertRaises(EidosError) as raised,
        ):
            query_rows(Path("eidos"), Path("f.eidos"), "Tabs")
        self.assertEqual(raised.exception.code, STALE_REVISION)


class RetryStale(unittest.TestCase):
    @needs_eidos
    def test_writes_on_the_second_try_after_another_writer(self):
        """The first try names revision 1, which the earlier insert
        has left behind; the second reads the revision again."""
        tried = []

        def attempt():
            revision = read_revision(EIDOS, file) if tried else "1"
            tried.append(revision)
            return insert(file, ["second"], expected_revision=revision)

        with tempfile.TemporaryDirectory() as folder:
            file = make_file(folder)
            insert(file, ["first"])
            retry_stale(attempt)
            got = query_rows(EIDOS, file, "Tabs")
        self.assertEqual(tried, ["1", "2"])
        self.assertEqual([r["Title"] for r in got.rows], ["first", "second"])

    def test_lets_other_refusals_through_at_once(self):
        attempt = mock.Mock(side_effect=EidosError("not-found", "no file"))
        with self.assertRaises(EidosError) as raised:
            retry_stale(attempt)
        self.assertEqual(raised.exception.code, "not-found")
        self.assertEqual(attempt.call_count, 1)

    def test_tries_twice_at_most(self):
        attempt = mock.Mock(side_effect=EidosError(STALE_REVISION, "moved"))
        with self.assertRaises(EidosError) as raised:
            retry_stale(attempt)
        self.assertEqual(raised.exception.code, STALE_REVISION)
        self.assertEqual(attempt.call_count, 2)


if __name__ == "__main__":
    unittest.main()
