"""The `tabctl store` commands. They work on the store's files, so
none of them asks Firefox."""

import argparse
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from tabctl.eidos import find_eidos
from tabctl.store import (
    Directory,
    SavedTab,
    check,
    count_tabs,
    find_directory,
    find_store,
    list_tabs,
)
from tabctl.store_combine import combine, split
from tabctl.store_edit import (
    add_tab,
    canonical_time,
    make_directory,
    remove_directory,
    rename_directory,
)
from tabctl.store_import import import_tree
from tabctl.store_move import move_tab, remove_tab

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


def add_store_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store",
        metavar="FOLDER",
        help="the store's folder (default: $TABCTL_STORE, else `store` "
        "in $XDG_CONFIG_HOME/tab-organizer/config.toml)",
    )


def add_parser(sub) -> None:
    store = sub.add_parser("store", help="saved tabs, kept in Eidos files")
    add_store_option(store)
    actions = store.add_subparsers(dest="action", required=True)

    def action(name: str, *arguments: str, about: str):
        parser = actions.add_parser(name, help=about)
        for argument in arguments:
            parser.add_argument(argument)
        parser.add_argument(
            "--json", action="store_true", help="print the result as JSON"
        )
        return parser

    action("tree", about="every directory and how many tabs it holds")
    action("ls", "directory", about="the tabs in one directory")
    action(
        "check",
        about="files that differ from the standard, and Syncthing "
        "conflict copies",
    )
    add = action(
        "add",
        *("directory", "url"),
        about="save an address in a directory, unless it is there already",
    )
    add.add_argument("--title", help="the tab's title (default: its address)")
    action(
        "mkdir",
        "directory",
        about="make a directory: a board under a combined file, else a "
        "folder with its own tabs.eidos",
    )
    action(
        "rename",
        *("directory", "name"),
        about="give a directory a new last name",
    )
    action("rmdir", "directory", about="remove an empty directory")
    action(
        "move",
        *("directory", "url", "target"),
        about="move a tab, with its picture, to the directory target",
    )
    action(
        "rm",
        *("directory", "url"),
        about="move a tab to Trash; from Trash, delete it for good",
    )
    action(
        "combine",
        "folder",
        about="make a folder and the folders below it one file, "
        "where each subfolder is a board",
    )
    action(
        "split",
        "folder",
        about="make each board of a combined file a folder again",
    )
    action(
        "import",
        "source",
        about="fill an empty store from a tree of TABS.md files",
    )


def run(args: argparse.Namespace, environ: Mapping[str, str]) -> Outcome:
    eidos = find_eidos(environ)
    store = find_store(environ, args.store)
    return ACTIONS[args.action](eidos, store, args)


def show_tree(eidos: Path, store: Path, _args) -> Outcome:
    """One line a directory: its tab count, its path, and (board) for
    a Bucket inside a combined file."""
    counted = count_tabs(eidos, store)
    record = [{**describe(d), "tabs": n} for d, n in counted]
    lines = [
        f"{n:>5}  {d.path or '.'}{' (board)' if d.bucket else ''}"
        for d, n in counted
    ]
    total = sum(n for _, n in counted)
    lines.append(f"{total} tabs in {len(counted)} directories")
    return Outcome(0, record, "\n".join(lines))


def show_tabs(eidos: Path, store: Path, args) -> Outcome:
    directory = find_directory(eidos, store, args.directory)
    tabs = list_tabs(eidos, directory)
    return Outcome(
        0, [asdict(t) for t in tabs], "\n".join(map(markdown_line, tabs))
    )


def markdown_line(tab: SavedTab) -> str:
    """A tab as a Markdown list line: - [title](address)."""
    title = TITLE_SPECIALS.sub(r"\\\1", tab.title) or tab.url
    url = f"<{tab.url}>" if NEEDS_BRACKETS.search(tab.url) else tab.url
    return f"- [{title}]({url})"


def show_check(eidos: Path, store: Path, _args) -> Outcome:
    """Exit status 1 when anything is wrong."""
    problems, files = check(eidos, store)
    record = [asdict(p) for p in problems]
    if not problems:
        return Outcome(0, record, f"no problems in {files} files")
    lines = [f"{p.path or '.'}: {p.text}" for p in problems]
    return Outcome(1, record, "\n".join(lines))


def describe(directory: Directory) -> dict:
    return {
        "path": directory.path,
        "bucket": directory.bucket,
        "file": str(directory.file),
    }


def save(eidos: Path, store: Path, args) -> Outcome:
    directory = find_directory(eidos, store, args.directory)
    now = canonical_time(datetime.now(UTC))
    tab, added = add_tab(eidos, directory, args.url, args.title, now)
    verb = "saved in" if added else "already in"
    record = {"added": added, "tab": asdict(tab)}
    return Outcome(0, record, f"{verb} {directory.path or '.'}: {tab.title}")


def make(eidos: Path, store: Path, args) -> Outcome:
    made = make_directory(eidos, store, args.directory)
    kind = "the board" if made.bucket else "the folder"
    return Outcome(0, describe(made), f"made {kind} {made.path}")


def rename(eidos: Path, store: Path, args) -> Outcome:
    renamed = rename_directory(eidos, store, args.directory, args.name)
    old = args.directory.strip("/")
    return Outcome(0, describe(renamed), f"renamed {old} to {renamed.path}")


def remove(eidos: Path, store: Path, args) -> Outcome:
    removed = remove_directory(eidos, store, args.directory)
    return Outcome(0, describe(removed), f"removed {removed.path}")


def move(eidos: Path, store: Path, args) -> Outcome:
    source = find_directory(eidos, store, args.directory)
    target = find_directory(eidos, store, args.target)
    tab = move_tab(eidos, source, args.url, target)
    return Outcome(0, asdict(tab), f"moved to {target.path}: {tab.title}")


def discard(eidos: Path, store: Path, args) -> Outcome:
    source = find_directory(eidos, store, args.directory)
    tab, for_good = remove_tab(eidos, store, source, args.url)
    verb = "deleted for good" if for_good else "moved to Trash"
    record = {"deleted": for_good, "tab": asdict(tab)}
    return Outcome(0, record, f"{verb}: {tab.title}")


def merge(eidos: Path, store: Path, args) -> Outcome:
    tabs, boards = combine(eidos, store, args.folder)
    record = {"tabs": tabs, "boards": boards}
    folder = args.folder.strip("/")
    return Outcome(
        0, record, f"{folder}: one file, {tabs} tabs on {boards} boards"
    )


def separate(eidos: Path, store: Path, args) -> Outcome:
    tabs, folders = split(eidos, store, args.folder)
    record = {"tabs": tabs, "folders": folders}
    folder = args.folder.strip("/")
    return Outcome(0, record, f"{folder}: {tabs} tabs into {folders} folders")


def bring_in(eidos: Path, store: Path, args) -> Outcome:
    sources = import_tree(eidos, Path(args.source), store)
    record = [{"path": s.path, "tabs": len(s.rows)} for s in sources]
    tabs = sum(len(s.rows) for s in sources)
    return Outcome(
        0, record, f"imported {tabs} tabs into {len(sources)} directories"
    )


ACTIONS = {
    "tree": show_tree,
    "ls": show_tabs,
    "check": show_check,
    "add": save,
    "mkdir": make,
    "rename": rename,
    "rmdir": remove,
    "move": move,
    "rm": discard,
    "combine": merge,
    "split": separate,
    "import": bring_in,
}
