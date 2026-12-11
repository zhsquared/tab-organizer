"""The tab store: a tree of folders, each with a tabs.eidos.

A directory is a bucket of saved tabs: a folder with its own
tabs.eidos, or one Bucket inside a combined file, whose Bucket field
shows what would be subfolders as boards.
"""

import json
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tabctl.eidos import EidosError, query_rows, run

FILE_NAME = "tabs.eidos"
ASSETS = "assets"
TABLE = "Tabs"
INBOX = "Inbox"
BUCKET = "Bucket"
GROUP = "Group"
STANDARD_FIELDS = {
    "Title": "text",
    "URL": "url",
    "Picture": "file",
    "Saved": "datetime",
}
# Syncthing names the losing copy of a file changed on two devices
# name.sync-conflict-DATE-TIME-DEVICE.ext.
CONFLICT_MARK = ".sync-conflict-"
CONFLICT_TEXT = "a Syncthing conflict copy"


class StoreError(Exception):
    """A store that cannot be found, or a directory it does not have."""


@dataclass(frozen=True)
class Directory:
    """A bucket of tabs: path is its place in the store, file the
    tabs.eidos that holds it, and bucket its Bucket value when it is a
    board in a combined file."""

    path: str
    file: Path
    bucket: str | None = None


@dataclass(frozen=True)
class SavedTab:
    """One row. picture is its path beside the file, when it has one."""

    id: str
    title: str
    url: str
    picture: str | None
    saved: str | None
    bucket: str | None
    group: str | None


@dataclass(frozen=True)
class Schema:
    """The Tabs table of one file: its own fields by name, the field
    that labels a row, the declared Bucket options, and the views in
    order as (name, type)."""

    fields: dict[str, str]
    label: str | None
    buckets: tuple[str, ...]
    views: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Problem:
    path: str
    text: str


def config_path(environ: Mapping[str, str]) -> Path:
    base = environ.get("XDG_CONFIG_HOME") or (
        Path(environ.get("HOME", "~")).expanduser() / ".config"
    )
    return Path(base) / "tab-organizer" / "config.toml"


def find_store(environ: Mapping[str, str], named: str | None = None) -> Path:
    """The store's folder: the one named, else TABCTL_STORE's, else
    `store` in config.toml. Raises StoreError when none is set or it
    is not a folder."""
    config = config_path(environ)
    chosen = named or environ.get("TABCTL_STORE")
    if not chosen and config.is_file():
        chosen = tomllib.loads(config.read_text()).get("store")
    if not chosen:
        raise StoreError(
            "no store: pass --store, set TABCTL_STORE, "
            f'or put store = "FOLDER" in {config}'
        )
    store = Path(chosen).expanduser()
    if not store.is_dir():
        raise StoreError(f"the store {store} is not a folder")
    return store


def tabs_files(store: Path) -> Iterator[Path]:
    """Every tabs.eidos in the store, parents before children. Hidden
    folders (Syncthing's, an app's) are not part of the tree."""
    files = (
        file
        for file in store.rglob(FILE_NAME)
        if not is_hidden(store, file) and ASSETS not in file.parts
    )
    yield from sorted(files, key=lambda f: f.parent.relative_to(store).parts)


def is_hidden(store: Path, path: Path) -> bool:
    return any(p.startswith(".") for p in path.relative_to(store).parts)


def folder_path(store: Path, file: Path) -> str:
    """The store path of the folder a tabs.eidos sits in; the store's
    own folder is the empty path."""
    return "/".join(file.parent.relative_to(store).parts)


def read_schema(eidos: Path, file: Path) -> Schema:
    dump = run(eidos, "schema", "dump", str(file))
    table = next((t for t in dump["tables"] if t["name"] == TABLE), None)
    if table is None:
        raise StoreError(f"{file} has no table named {TABLE}")
    own = [f for f in table["fields"] if not f.get("systemRole")]
    names = {f["id"]: f["name"] for f in own}
    bucket = next((f for f in own if f["name"] == BUCKET), {})
    options = bucket.get("settings", {}).get("options", [])
    views = sorted(
        (v for v in dump["views"] if v["tableId"] == table["id"]),
        key=lambda v: int(v["position"]),
    )
    return Schema(
        fields={f["name"]: f["type"] for f in own},
        label=names.get(table.get("labelFieldId")),
        buckets=tuple(o["name"] for o in options),
        views=tuple((v["name"], v["type"]) for v in views),
    )


def directories(eidos: Path, store: Path) -> list[Directory]:
    """Every directory in tree order; a combined file's boards follow
    its folder in the order its Bucket options are declared."""
    found = []
    for file in tabs_files(store):
        folder = folder_path(store, file)
        found.append(Directory(folder, file))
        for bucket in read_schema(eidos, file).buckets:
            path = f"{folder}/{bucket}" if folder else bucket
            found.append(Directory(path, file, bucket))
    return found


def find_directory(eidos: Path, store: Path, path: str) -> Directory:
    wanted = path.strip("/")
    for directory in directories(eidos, store):
        if directory.path == wanted:
            return directory
    raise StoreError(
        f"no directory {wanted!r} in {store}: tabctl store tree lists them"
    )


def parse_tab(row: dict) -> SavedTab:
    pictures = row.get("Picture") or []
    return SavedTab(
        id=row["_id"],
        title=row.get("Title") or "",
        url=row.get("URL") or "",
        picture=pictures[0]["uri"] if pictures else None,
        saved=row.get("Saved"),
        bucket=row.get(BUCKET) or None,
        group=row.get(GROUP) or None,
    )


def read_tabs(eidos: Path, file: Path) -> tuple[SavedTab, ...]:
    return tuple(map(parse_tab, query_rows(eidos, file, TABLE).rows))


def list_tabs(eidos: Path, directory: Directory) -> tuple[SavedTab, ...]:
    """The tabs of one directory. In a combined file, the folder's own
    tabs are the rows with no Bucket."""
    tabs = read_tabs(eidos, directory.file)
    return tuple(t for t in tabs if t.bucket == directory.bucket)


def count_tabs(eidos: Path, store: Path) -> list[tuple[Directory, int]]:
    """Every directory with its number of tabs, one read a file."""
    counts: dict[Path, Counter] = {}
    counted = []
    for directory in directories(eidos, store):
        if directory.file not in counts:
            tabs = read_tabs(eidos, directory.file)
            counts[directory.file] = Counter(t.bucket for t in tabs)
        counted.append((directory, counts[directory.file][directory.bucket]))
    return counted


def create_file(
    eidos: Path,
    file: Path,
    *,
    buckets: Sequence[str] = (),
    group: bool = False,
) -> None:
    """A new tabs.eidos with the standard fields and views. buckets
    makes it a combined file with those boards; group adds the Group
    field the inbox keeps."""
    fields = dict(STANDARD_FIELDS)
    if buckets:
        fields[BUCKET] = "select"
    if group:
        fields[GROUP] = "text"
    described = [{"name": n, "type": t} for n, t in fields.items()]
    file.parent.mkdir(parents=True, exist_ok=True)
    run(
        eidos,
        *("file", "new", str(file), "--title", file.parent.name),
        *("--table", TABLE, "--label-field", "Title"),
        *("--fields", json.dumps(described)),
    )
    if buckets:
        declare_buckets(eidos, file, buckets)
    add_views(eidos, file, combined=bool(buckets))


def declare_buckets(eidos: Path, file: Path, buckets: Sequence[str]) -> None:
    """Set the Bucket options: a board is drawn only for a declared
    option, whatever values the rows hold."""
    settings = {"options": [{"name": b} for b in buckets]}
    run(
        eidos,
        *("schema", "field", str(file), "update", BUCKET),
        *("--table", TABLE, "--settings", json.dumps(settings)),
    )


def add_views(eidos: Path, file: Path, *, combined: bool) -> None:
    """Gallery first, Board in a combined file, and Grid, the view
    eidos makes with the file, last."""
    view = ("schema", "view", str(file))
    cards = ("--cover-by", "Picture", "--card-size", "medium")
    gallery = ["--name", "Gallery", "--type", "gallery", "--position", "0"]
    gallery += ["--card-fields", f"{BUCKET},URL" if combined else "URL"]
    if combined:
        by_bucket = [{"field": BUCKET, "direction": "asc"}]
        gallery += ["--sort", json.dumps(by_bucket)]
    run(eidos, *view, "create", "--table", TABLE, *gallery, *cards)
    if combined:
        board = ["--name", "Board", "--type", "kanban", "--position", "1"]
        board += ["--group-by", BUCKET, "--card-fields", "URL"]
        run(eidos, *view, "create", "--table", TABLE, *board, *cards)
    run(eidos, *view, "update", "Grid", "--position", "2")


def check(eidos: Path, store: Path) -> tuple[list[Problem], int]:
    """What is wrong in the store, and how many files were looked at."""
    problems = [
        Problem(extra.relative_to(store).as_posix(), CONFLICT_TEXT)
        for extra in sorted(store.rglob(f"*{CONFLICT_MARK}*"))
        if not is_hidden(store, extra)
    ]
    files = list(tabs_files(store))
    for file in files:
        folder = folder_path(store, file)
        texts = check_file(eidos, file, inbox=folder == INBOX)
        problems += [Problem(folder, text) for text in texts]
    return problems, len(files)


def check_file(eidos: Path, file: Path, *, inbox: bool) -> list[str]:
    try:
        valid = run(eidos, "file", "validate", str(file)).get("valid")
        schema = read_schema(eidos, file)
    except (EidosError, StoreError) as error:
        return [f"eidos cannot read it: {error}"]
    texts = [] if valid else ["eidos file validate finds it invalid"]
    wanted = STANDARD_FIELDS | ({GROUP: "text"} if inbox else {})
    if BUCKET in schema.fields:
        wanted = wanted | {BUCKET: "select"}
    for name, kind in wanted.items():
        have = schema.fields.get(name)
        if have is None:
            texts.append(f"no field {name}")
        elif have != kind:
            texts.append(f"field {name} is {have}, not {kind}")
    if schema.label != "Title":
        texts.append("the row label is not Title")
    if schema.views[:1] != (("Gallery", "gallery"),):
        texts.append("the first view is not Gallery")
    if schema.fields.get(BUCKET) == "select":
        texts += check_buckets(eidos, file, schema)
    return texts


def check_buckets(eidos: Path, file: Path, schema: Schema) -> list[str]:
    texts = []
    used = {t.bucket for t in read_tabs(eidos, file) if t.bucket}
    undeclared = sorted(used - set(schema.buckets))
    if undeclared:
        texts.append(
            "Bucket values with no declared option, so no board: "
            + ", ".join(undeclared)
        )
    if ("Board", "kanban") not in schema.views:
        texts.append("no Board view")
    return texts
