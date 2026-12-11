"""The `tabctl store` commands. They work on the store's files, so
none of them asks Firefox."""

import argparse
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from tabctl.eidos import find_eidos
from tabctl.store import (
    SavedTab,
    check,
    count_tabs,
    find_directory,
    find_store,
    list_tabs,
)

# Inside [title](address), these would end the title or the address
# early.
TITLE_SPECIALS = re.compile(r"([\[\]\\])")
NEEDS_BRACKETS = re.compile(r"[\s()]")


@dataclass(frozen=True)
class Outcome:
    """What a command leaves for the command line to print: its exit
    status, the record for --json, and the text otherwise."""

    status: int
    record: object
    text: str


def add_parser(sub) -> None:
    store = sub.add_parser("store", help="saved tabs, kept in Eidos files")
    store.add_argument(
        "--store",
        metavar="FOLDER",
        help="the store's folder (default: $TABCTL_STORE, else `store` "
        "in $XDG_CONFIG_HOME/tab-organizer/config.toml)",
    )
    actions = store.add_subparsers(dest="action", required=True)
    tree = actions.add_parser(
        "tree", help="every directory and how many tabs it holds"
    )
    ls = actions.add_parser("ls", help="the tabs in one directory")
    ls.add_argument("directory", help="its path in the store, as tree prints")
    checked = actions.add_parser(
        "check",
        help="files that differ from the standard, and Syncthing "
        "conflict copies",
    )
    for parser in (tree, ls, checked):
        parser.add_argument(
            "--json", action="store_true", help="print the result as JSON"
        )


def run(args: argparse.Namespace, environ: Mapping[str, str]) -> Outcome:
    eidos = find_eidos(environ)
    store = find_store(environ, args.store)
    if args.action == "tree":
        return show_tree(eidos, store)
    if args.action == "ls":
        directory = find_directory(eidos, store, args.directory)
        return show_tabs(list_tabs(eidos, directory))
    return show_check(eidos, store)


def show_tree(eidos: Path, store: Path) -> Outcome:
    """One line a directory: its tab count, its path, and (board) for
    a Bucket inside a combined file."""
    counted = count_tabs(eidos, store)
    record = [
        {"path": d.path, "bucket": d.bucket, "file": str(d.file), "tabs": n}
        for d, n in counted
    ]
    lines = [
        f"{n:>5}  {d.path or '.'}{' (board)' if d.bucket else ''}"
        for d, n in counted
    ]
    total = sum(n for _, n in counted)
    lines.append(f"{total} tabs in {len(counted)} directories")
    return Outcome(0, record, "\n".join(lines))


def show_tabs(tabs: tuple[SavedTab, ...]) -> Outcome:
    return Outcome(
        0, [asdict(t) for t in tabs], "\n".join(map(markdown_line, tabs))
    )


def markdown_line(tab: SavedTab) -> str:
    """A tab as the Markdown list line a TABS.md file holds."""
    title = TITLE_SPECIALS.sub(r"\\\1", tab.title) or tab.url
    url = f"<{tab.url}>" if NEEDS_BRACKETS.search(tab.url) else tab.url
    return f"- [{title}]({url})"


def show_check(eidos: Path, store: Path) -> Outcome:
    """Exit status 1 when anything is wrong."""
    problems, files = check(eidos, store)
    record = [asdict(p) for p in problems]
    if not problems:
        return Outcome(0, record, f"no problems in {files} files")
    lines = [f"{p.path or '.'}: {p.text}" for p in problems]
    return Outcome(1, record, "\n".join(lines))
