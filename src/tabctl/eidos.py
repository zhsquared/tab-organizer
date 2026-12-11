"""The eidos command, which reads and writes .eidos files.

eidos answers on stdout in JSON. When it refuses, it exits 1 and
writes {"error": {"code": ..., "message": ...}} to stderr.
"""

import json
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

RUN_TIMEOUT_S = 60.0
PAGE_ROWS = 200
PAGING_TRIES = 3
STALE_REVISION = "stale-revision"

T = TypeVar("T")


class EidosError(Exception):
    """A request eidos refused, or one that never reached it.

    code is eidos's own (not-found, stale-revision, invalid-request)
    or one of ours: no-eidos, timeout, failed.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Rows:
    """A table's rows as eidos returned them, and the file's revision
    when they were read."""

    rows: tuple[dict, ...]
    revision: str


def find_eidos(environ: Mapping[str, str]) -> Path:
    """Where the eidos command is: TABCTL_EIDOS's path when set, else
    the one on PATH, else ~/.local/bin/eidos.

    A command started without a login shell has no ~/.local/bin on
    its PATH, so that place is also tried by name. Raises EidosError
    (no-eidos) when none exists.
    """
    named = environ.get("TABCTL_EIDOS")
    if named:
        return Path(named)
    search = environ.get("PATH")
    found = shutil.which("eidos", path=search) if search else None
    if found:
        return Path(found)
    home = environ.get("HOME")
    if home:
        local = Path(home) / ".local" / "bin" / "eidos"
        if local.is_file():
            return local
    raise EidosError("no-eidos", "no eidos command on PATH (set TABCTL_EIDOS)")


def run(eidos: Path, *args: str, timeout: float = RUN_TIMEOUT_S) -> Any:
    """Run eidos with these arguments and return its JSON answer.

    Raises EidosError with eidos's own code when it refuses.
    """
    try:
        done = subprocess.run(
            [str(eidos), "--json", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise EidosError("no-eidos", f"no eidos command at {eidos}") from None
    except subprocess.TimeoutExpired:
        raise EidosError(
            "timeout", f"eidos gave no answer within {timeout:g} s"
        ) from None
    if done.returncode != 0:
        raise refusal(done.stderr or done.stdout, done.returncode)
    return json.loads(done.stdout) if done.stdout.strip() else None


def refusal(text: str, status: int) -> EidosError:
    """The error eidos reported in text, or what it printed when that
    is not its error JSON."""
    try:
        error = json.loads(text)["error"]
        code, message = str(error["code"]), str(error["message"])
    except (ValueError, KeyError, TypeError):
        reason = text.strip() or f"exit status {status}"
        return EidosError("failed", f"eidos: {reason}")
    return EidosError(code, message)


def read_revision(eidos: Path, file: Path) -> str:
    """The file's revision now; eidos raises it by one on each write."""
    return run(eidos, "file", "inspect", str(file))["revision"]


def retry_stale(attempt: Callable[[], T]) -> T:
    """attempt(), and once more when eidos says the file moved on.

    attempt must read the revision it writes against, so that its
    second run starts from what the other writer left.
    """
    try:
        return attempt()
    except EidosError as error:
        if error.code != STALE_REVISION:
            raise
    return attempt()


def query_rows(
    eidos: Path,
    file: Path,
    table: str,
    *,
    where: dict | None = None,
    fields: Sequence[str] = (),
) -> Rows:
    """Every row of table that matches where, read page by page.

    The pages must share one revision. When a writer lands between
    two pages the read starts over; after PAGING_TRIES it raises
    EidosError (stale-revision).
    """
    query = ["data", "query", str(file), "--table", table]
    query += ["--limit", str(PAGE_ROWS)]
    if where is not None:
        query += ["--where", json.dumps(where)]
    if fields:
        query += ["--fields", ",".join(fields)]
    for _ in range(PAGING_TRIES):
        rows = read_pages(eidos, query)
        if rows is not None:
            return rows
    raise EidosError(STALE_REVISION, f"{file} kept changing while being read")


def read_pages(eidos: Path, query: list[str]) -> Rows | None:
    """All pages of one query, or None when the file's revision moved
    between two of them."""
    rows: list[dict] = []
    revision = None
    while True:
        page = run(eidos, *query, "--offset", str(len(rows)))
        if revision is None:
            revision = page["revision"]
        elif page["revision"] != revision:
            return None
        rows.extend(page["rows"])
        if len(page["rows"]) < PAGE_ROWS:
            return Rows(tuple(rows), revision)
