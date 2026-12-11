"""Changes to the store: saving a tab, and making, renaming and
removing directories."""

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from tabctl.eidos import query_rows, retry_stale, run
from tabctl.store import (
    ASSETS,
    BUCKET,
    FILE_NAME,
    INBOX,
    TABLE,
    Directory,
    SavedTab,
    StoreError,
    create_file,
    declare_buckets,
    directories,
    find_directory,
    list_tabs,
    parse_tab,
    read_schema,
)

# Android's shared storage refuses these in a file name, and the store
# is synced to a phone.
UNSYNCABLE = re.compile(r'[:?*"<>|\\]')
# Characters a URI may hold as they are; eidos refuses an address
# with any other (a space, |, ^, a letter outside ASCII) unencoded.
URI_SAFE = "!#$%&'()*+,/:;=?@[]~"


def canonical_time(moment: datetime) -> str:
    """moment as eidos takes a datetime: UTC with milliseconds and Z.
    It refuses every other spelling as not canonical."""
    utc = moment.astimezone(UTC).isoformat(timespec="milliseconds")
    return utc.replace("+00:00", "Z")


def web_address(url: str) -> str:
    """url with every character a URI cannot hold percent-encoded, as
    a browser sends it; encodings already there stay."""
    return quote(url.strip(), safe=URI_SAFE)


def clean_path(path: str) -> str:
    """path without its outer slashes. Raises StoreError when a part
    is empty, hidden, unsyncable, or `assets`, where a file keeps its
    pictures."""
    parts = path.strip("/").split("/")
    for part in parts:
        bad = not part.strip() or part.startswith(".") or part == ASSETS
        if bad or UNSYNCABLE.search(part):
            raise StoreError(f"{path!r} cannot be a directory path")
    return "/".join(parts)


def add_tab(
    eidos: Path,
    directory: Directory,
    url: str,
    title: str | None,
    saved: str,
) -> tuple[SavedTab, bool]:
    """Save url in directory unless it is there already. Returns the
    tab, and whether this call added it."""
    url = web_address(url)

    def attempt() -> tuple[SavedTab, bool]:
        rows = query_rows(eidos, directory.file, TABLE)
        for tab in map(parse_tab, rows.rows):
            if tab.url == url and tab.bucket == directory.bucket:
                return tab, False
        row = {"Title": title or url, "URL": url, "Saved": saved}
        if directory.bucket:
            row[BUCKET] = directory.bucket
        answer = run(
            eidos,
            *("data", "mutate", str(directory.file), "--table", TABLE),
            *("--insert", json.dumps(row)),
            *("--expected-revision", rows.revision),
        )
        new = {**row, "_id": answer["created"][0]["rowId"]}
        return parse_tab(new), True

    return retry_stale(attempt)


def is_combined(eidos: Path, file: Path) -> bool:
    return read_schema(eidos, file).fields.get(BUCKET) == "select"


def make_directory(eidos: Path, store: Path, path: str) -> Directory:
    """A new directory at path. Under a combined file it is a new
    board there; anywhere else it is a folder with its own tabs.eidos,
    and the folders above it are made as needed."""
    wanted = clean_path(path)
    existing = directories(eidos, store)
    if any(d.path == wanted for d in existing):
        raise StoreError(f"{wanted} is already a directory")
    hosts = [
        d
        for d in existing
        if d.bucket is None
        and wanted.startswith(f"{d.path}/")
        and is_combined(eidos, d.file)
    ]
    if hosts:
        host = max(hosts, key=lambda d: len(d.path))
        bucket = wanted[len(host.path) + 1 :]
        declared = read_schema(eidos, host.file).buckets
        declare_buckets(eidos, host.file, [*declared, bucket])
        return Directory(wanted, host.file, bucket)
    file = store / wanted / FILE_NAME
    create_file(eidos, file, group=wanted == INBOX)
    return Directory(wanted, file)


def rename_directory(
    eidos: Path, store: Path, path: str, name: str
) -> Directory:
    """Give the directory at path a new last name. A folder takes
    everything below it along; a board takes the boards below it."""
    directory = find_directory(eidos, store, path)
    if "/" in name or not directory.path:
        raise StoreError(f"{name!r} is not a name for {path!r}")
    parent = directory.path.rpartition("/")[0]
    renamed = clean_path(f"{parent}/{name}")
    if any(d.path == renamed for d in directories(eidos, store)):
        raise StoreError(f"{renamed} is already a directory")
    if directory.bucket is None:
        target = directory.file.parent.with_name(name)
        if target.exists():
            raise StoreError(f"{target} already exists")
        directory.file.parent.rename(target)
        return Directory(renamed, target / FILE_NAME)
    old = directory.bucket
    new = old.rpartition("/")[0]
    new = f"{new}/{name}" if new else name
    rename_boards(eidos, directory.file, old, new)
    return Directory(renamed, directory.file, new)


def rename_boards(eidos: Path, file: Path, old: str, new: str) -> None:
    """Rename the Bucket option old and every option below it; eidos
    rewrites the rows that hold them."""
    declared = read_schema(eidos, file).buckets
    renames = [
        {"from": b, "to": new + b[len(old) :]}
        for b in declared
        if b == old or b.startswith(f"{old}/")
    ]
    run(
        eidos,
        *("schema", "field", str(file), "update", BUCKET, "--table", TABLE),
        *("--rename-options", json.dumps(renames)),
    )


def remove_directory(eidos: Path, store: Path, path: str) -> Directory:
    """Remove an empty directory: a board's option, or a folder's
    tabs.eidos with the pictures no row uses. Raises StoreError when
    it holds tabs, directories, or files of another kind."""
    directory = find_directory(eidos, store, path)
    held = len(list_tabs(eidos, directory))
    if held:
        raise StoreError(f"{directory.path} holds {held} tabs")
    below = [
        d.path
        for d in directories(eidos, store)
        if d.path.startswith(f"{directory.path}/")
    ]
    if below or not directory.path:
        raise StoreError(f"{directory.path or '.'} has directories below it")
    if directory.bucket is not None:
        declared = read_schema(eidos, directory.file).buckets
        kept = [b for b in declared if b != directory.bucket]
        declare_buckets(eidos, directory.file, kept)
        return directory
    folder = directory.file.parent
    others = sorted(
        e.name for e in folder.iterdir() if e.name not in (FILE_NAME, ASSETS)
    )
    if others:
        raise StoreError(f"{folder} also holds {', '.join(others)}")
    directory.file.unlink()
    shutil.rmtree(folder / ASSETS, ignore_errors=True)
    folder.rmdir()
    return directory
