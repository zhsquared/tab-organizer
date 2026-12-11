"""Building a store from a tree of TABS.md files: one folder a
directory, one `- [title](address)` line a tab, and `## headings` that
name the group a tab came from."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from tabctl.eidos import run
from tabctl.store import (
    FILE_NAME,
    GROUP,
    INBOX,
    TABLE,
    StoreError,
    create_file,
    is_hidden,
    read_tabs,
    tabs_files,
)
from tabctl.store_edit import web_address

SOURCE_NAME = "TABS.md"
TAB_LINE = re.compile(r"^\s*[-*]\s+\[((?:\\.|[^\]\\])*)\]\((.*)\)\s*$")
LIST_LINE = re.compile(r"^\s*[-*]\s+\S")
ESCAPED = re.compile(r"\\(.)")
INSERT_ROWS = 200


@dataclass(frozen=True)
class Source:
    """One TABS.md: its directory's path in the store and its rows."""

    path: str
    rows: tuple[dict, ...]
    grouped: bool


def parse_tabs(text: str) -> tuple[list[dict], list[int]]:
    """The rows a TABS.md holds, and the numbers of list lines that are
    not a tab, which an import must not drop silently."""
    rows, odd = [], []
    heading = None
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            heading = line[3:].strip() or None
            continue
        match = TAB_LINE.match(line)
        if match is None:
            if LIST_LINE.match(line):
                odd.append(number)
            continue
        url = match[2].strip()
        if url.startswith("<") and url.endswith(">"):
            url = url[1:-1]
        url = web_address(url)
        title = ESCAPED.sub(r"\1", match[1]).strip() or url
        row = {"Title": title, "URL": url}
        if heading:
            row[GROUP] = heading
        rows.append(row)
    return rows, odd


def read_sources(source: Path) -> list[Source]:
    """Every TABS.md under source, parents first. Raises StoreError
    naming the lines it cannot read, before anything is written."""
    found, odd = [], []
    files = sorted(
        (f for f in source.rglob(SOURCE_NAME) if not is_hidden(source, f)),
        key=lambda f: f.parent.relative_to(source).parts,
    )
    for file in files:
        rows, numbers = parse_tabs(file.read_text(encoding="utf-8"))
        place = "/".join(file.parent.relative_to(source).parts)
        odd += [f"{file.relative_to(source)}:{n}" for n in numbers]
        grouped = place == INBOX or any(GROUP in r for r in rows)
        found.append(Source(place, tuple(rows), grouped))
    if odd:
        raise StoreError(f"not tab lines: {', '.join(odd)}")
    if not found:
        raise StoreError(f"no {SOURCE_NAME} under {source}")
    return found


def import_tree(eidos: Path, source: Path, store: Path) -> list[Source]:
    """One file per TABS.md under source, in an empty store, and a check
    that every tab arrived once. Pictures come after, from tabctl
    pictures fill."""
    if next(tabs_files(store), None) is not None:
        raise StoreError(
            f"{store} already holds tabs: import into an empty store"
        )
    sources = read_sources(source)
    for found in sources:
        file = store / found.path / FILE_NAME
        create_file(eidos, file, group=found.grouped)
        for start in range(0, len(found.rows), INSERT_ROWS):
            batch = json.dumps(list(found.rows[start : start + INSERT_ROWS]))
            insert = ("--table", TABLE, "--insert", batch)
            run(eidos, "data", "mutate", str(file), *insert)
        arrived = Counter(
            (t.title, t.url, t.group) for t in read_tabs(eidos, file)
        )
        wanted = Counter(
            (r["Title"], r["URL"], r.get(GROUP)) for r in found.rows
        )
        if arrived != wanted:
            where = found.path or "."
            raise StoreError(f"{where}: the tabs that arrived differ")
    return sources
