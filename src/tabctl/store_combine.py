"""Combining a folder's tree into one file whose subfolders become
boards, and splitting such a file back into folders.

Both build the new files in a hidden folder first and replace the old
ones only once every row has arrived.
"""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from tabctl.eidos import run
from tabctl.store import (
    ASSETS,
    BUCKET,
    FILE_NAME,
    TABLE,
    Directory,
    SavedTab,
    StoreError,
    create_file,
    is_hidden,
    read_schema,
    read_tabs,
    tabs_files,
)
from tabctl.store_edit import clean_path
from tabctl.store_move import attach_picture, picture_file

WORK = ".tabctl-work"
INSERT_ROWS = 200


@dataclass(frozen=True)
class Entry:
    """A tab on its way to a new file: the folder of the file it comes
    from, and the Bucket it gets there."""

    tab: SavedTab
    folder: Path
    bucket: str | None


def store_folder(store: Path, path: str) -> Path:
    folder = store / clean_path(path)
    if not folder.is_dir():
        raise StoreError(f"{path} is not a folder in {store}")
    return folder


def combine(eidos: Path, store: Path, path: str) -> tuple[int, int]:
    """Make the folder at path and every folder below it one file,
    where each subfolder is a board. Returns its tabs and boards."""
    folder = store_folder(store, path)
    sources = [
        f
        for f in tabs_files(store)
        if f.parent == folder or folder in f.parent.parents
    ]
    below = [f for f in sources if f.parent != folder]
    if not below:
        raise StoreError(f"{path} has no folders with tabs below it")
    refuse_strangers(store, folder, sources)
    entries, buckets = [], []
    for file in sources:
        place = "/".join(file.parent.relative_to(folder).parts)
        for board in board_names(eidos, file, place):
            if board not in buckets:
                buckets.append(board)
        entries += [
            Entry(tab, file.parent, join(place, tab.bucket))
            for tab in read_tabs(eidos, file)
        ]
    work = folder / WORK
    write_file(eidos, work / FILE_NAME, entries, buckets)
    for file in sources:
        remove_file(file)
    remove_empty_folders(folder)
    put_in_place(work, folder)
    return len(entries), len(buckets)


def split(eidos: Path, store: Path, path: str) -> tuple[int, int]:
    """Make each board of the combined file at path a folder with its
    own file. Returns the tabs and folders it made."""
    folder = store_folder(store, path)
    file = folder / FILE_NAME
    if not file.is_file() or BUCKET not in read_schema(eidos, file).fields:
        raise StoreError(f"{path} has no combined file")
    tabs = read_tabs(eidos, file)
    boards = list(read_schema(eidos, file).buckets)
    boards += sorted({t.bucket for t in tabs if t.bucket} - set(boards))
    for board in boards:
        clean_path(board)
        taken = folder / board / FILE_NAME
        if taken.exists() or (folder / board / ASSETS).exists():
            raise StoreError(f"{taken} already exists")
    work = folder / WORK
    for board in [None, *boards]:
        place = work / board if board else work
        chosen = [Entry(t, folder, None) for t in tabs if t.bucket == board]
        write_file(eidos, place / FILE_NAME, chosen, [])
    remove_file(file)
    for board in boards:
        put_in_place(work / board, folder / board)
    put_in_place(work, folder)
    if work.exists():
        remove_empty_folders(work)
        work.rmdir()
    return len(tabs), len(boards)


def join(place: str, bucket: str | None) -> str | None:
    parts = [p for p in (place, bucket) if p]
    return "/".join(parts) or None


def board_names(eidos: Path, file: Path, place: str) -> list[str]:
    """The boards a file brings: its own place, and its declared
    boards below that place when it is already combined."""
    found = [place] if place else []
    return found + [join(place, b) for b in read_schema(eidos, file).buckets]


def refuse_strangers(store: Path, folder: Path, sources: list[Path]) -> None:
    """Raise StoreError when the tree holds files of other kinds, which
    combining would leave behind in folders that stop being folders of
    the store."""
    kept = {f for s in sources for f in (s, s.parent / ASSETS)}
    strangers = sorted(
        entry.relative_to(store).as_posix()
        for entry in folder.rglob("*")
        if entry not in kept
        and not entry.is_dir()
        and not is_hidden(store, entry)
        and not any(p in kept for p in entry.parents)
    )
    if strangers:
        raise StoreError(f"move these out first: {', '.join(strangers)}")


def write_file(
    eidos: Path, file: Path, entries: list[Entry], buckets: list[str]
) -> None:
    """A new standard file holding entries, with their pictures.
    Raises StoreError when a row does not arrive."""
    if file.exists():
        raise StoreError(f"{file} is left from an earlier run: remove it")
    create_file(eidos, file, buckets=buckets)
    for start in range(0, len(entries), INSERT_ROWS):
        batch = entries[start : start + INSERT_ROWS]
        answer = run(
            eidos,
            *("data", "mutate", str(file), "--table", TABLE),
            *("--insert", json.dumps([row_of(e) for e in batch])),
        )
        created = [c["rowId"] for c in answer["created"]]
        for entry, row in zip(batch, created, strict=True):
            picture = picture_file_of(entry)
            if picture:
                attach_picture(eidos, file, row, picture)
    if len(read_tabs(eidos, file)) != len(entries):
        raise StoreError(f"{file} did not get all {len(entries)} tabs")


def row_of(entry: Entry) -> dict:
    row = {"Title": entry.tab.title, "URL": entry.tab.url}
    if entry.tab.saved:
        row["Saved"] = entry.tab.saved
    if entry.bucket:
        row[BUCKET] = entry.bucket
    return row


def picture_file_of(entry: Entry) -> Path | None:
    return picture_file(Directory("", entry.folder / FILE_NAME), entry.tab)


def remove_file(file: Path) -> None:
    file.unlink()
    shutil.rmtree(file.parent / ASSETS, ignore_errors=True)


def remove_empty_folders(folder: Path) -> None:
    """Remove the folders below folder that hold nothing now, deepest
    first."""
    below = sorted(
        (d for d in folder.rglob("*") if d.is_dir()),
        key=lambda d: len(d.parts),
        reverse=True,
    )
    for directory in below:
        if not any(directory.iterdir()):
            directory.rmdir()


def put_in_place(work: Path, folder: Path) -> None:
    """Move the file and assets built in work into folder."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in (FILE_NAME, ASSETS):
        built = work / name
        if built.exists():
            built.rename(folder / name)
    if work.is_dir() and not any(work.iterdir()):
        work.rmdir()
