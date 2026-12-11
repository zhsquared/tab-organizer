"""Carrying a saved tab from one directory to another, with its
picture. Removing a tab is a move to the trash."""

import json
from dataclasses import replace
from pathlib import Path

from tabctl.eidos import read_revision, retry_stale, run
from tabctl.store import (
    BUCKET,
    TABLE,
    Directory,
    SavedTab,
    StoreError,
    find_directory,
    list_tabs,
    read_tabs,
)
from tabctl.store_edit import make_directory

TRASH = "Trash"


def find_tab(eidos: Path, directory: Directory, url: str) -> SavedTab:
    for tab in list_tabs(eidos, directory):
        if tab.url == url:
            return tab
    raise StoreError(f"{directory.path or '.'} has no tab at {url}")


def move_tab(
    eidos: Path, source: Directory, url: str, target: Directory
) -> SavedTab:
    """Move the tab at url from source to target and return it as it
    is there. When target already holds the address, its own tab
    stays and the one in source goes."""
    if (source.file, source.bucket) == (target.file, target.bucket):
        raise StoreError(f"the tab is already in {target.path or '.'}")
    tab = find_tab(eidos, source, url)
    held = [t for t in list_tabs(eidos, target) if t.url == url]
    if source.file == target.file and not held:
        set_bucket(eidos, source.file, tab, target.bucket)
        return replace(tab, bucket=target.bucket)
    moved = held[0] if held else copy_tab(eidos, source, tab, target)
    delete_tab(eidos, source, tab)
    return moved


def remove_tab(
    eidos: Path, store: Path, source: Directory, url: str
) -> tuple[SavedTab, bool]:
    """Move the tab at url to the trash, which is made on first use.
    A tab already in the trash is deleted for good. Returns the tab,
    and whether it is gone for good."""
    if source.path == TRASH:
        tab = find_tab(eidos, source, url)
        delete_tab(eidos, source, tab)
        return tab, True
    try:
        trash = find_directory(eidos, store, TRASH)
    except StoreError:
        trash = make_directory(eidos, store, TRASH)
    return move_tab(eidos, source, url, trash), False


def set_bucket(
    eidos: Path, file: Path, tab: SavedTab, bucket: str | None
) -> None:
    """Put the row in another board of its file; None is the folder
    itself. eidos takes an update only against a named revision."""

    def attempt():
        return run(
            eidos,
            *("data", "mutate", str(file), "--table", TABLE),
            *("--match", json.dumps({"_id": tab.id})),
            *("--set", json.dumps({BUCKET: bucket})),
            *("--expected-revision", read_revision(eidos, file)),
        )

    retry_stale(attempt)


def picture_file(directory: Directory, tab: SavedTab) -> Path | None:
    """The tab's picture on disk, when it has one kept beside the
    file."""
    if not tab.picture:
        return None
    folder = directory.file.parent.resolve()
    picture = (folder / tab.picture).resolve()
    inside = folder in picture.parents
    return picture if inside and picture.is_file() else None


def copy_tab(
    eidos: Path, source: Directory, tab: SavedTab, target: Directory
) -> SavedTab:
    """A new row in target with the tab's title, address and saved
    time, and a copy of its picture."""
    row = {"Title": tab.title, "URL": tab.url}
    if tab.saved:
        row["Saved"] = tab.saved
    if target.bucket:
        row[BUCKET] = target.bucket
    insert = ("--table", TABLE, "--insert", json.dumps(row))
    answer = run(eidos, "data", "mutate", str(target.file), *insert)
    new_id = answer["created"][0]["rowId"]
    picture = picture_file(source, tab)
    if picture:
        attach_picture(eidos, target.file, new_id, picture)
    return next(t for t in read_tabs(eidos, target.file) if t.id == new_id)


def attach_picture(
    eidos: Path, file: Path, row: str, picture: Path, *, replace=False
) -> None:
    """Copy picture into the file's assets and set it on the row; with
    replace, in place of the row's picture rather than beside it."""

    def attempt():
        return run(
            eidos,
            *("data", "asset", str(file), "import", "--table", TABLE),
            *("--row", row, "--field", "Picture"),
            *("--source", str(picture)),
            *(("--replace",) if replace else ()),
            *("--expected-revision", read_revision(eidos, file)),
        )

    retry_stale(attempt)


def delete_tab(eidos: Path, directory: Directory, tab: SavedTab) -> None:
    """Delete the row, and its picture once no row uses it: eidos
    leaves a deleted row's picture in assets."""
    change = {"kind": "delete", "table": TABLE, "rowId": tab.id}
    batch = json.dumps({"changes": [change]})
    run(eidos, "data", "mutate", str(directory.file), "--table", TABLE, batch)
    picture = picture_file(directory, tab)
    left = read_tabs(eidos, directory.file)
    if picture and not any(t.picture == tab.picture for t in left):
        picture.unlink()
