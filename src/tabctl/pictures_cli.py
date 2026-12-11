"""The `tabctl pictures` commands: a picture for every saved tab."""

import argparse
import tempfile
from collections import Counter
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tabctl.eidos import find_eidos
from tabctl.pictures import (
    MAX_SIDE,
    OK,
    Cache,
    PictureError,
    cache_folder,
    fetch_preview,
    is_small,
    picture_name,
    pillow,
    shrink,
)
from tabctl.store import (
    SavedTab,
    find_directory,
    find_store,
    list_tabs,
    read_tabs,
    tabs_files,
)
from tabctl.store_cli import Outcome, add_store_option
from tabctl.store_move import attach_picture

FETCHERS = 8
FROM_ELSEWHERE = "ok, from another store"
NOT_TRIED = "not tried yet"


def add_parser(sub) -> None:
    pictures = sub.add_parser("pictures", help="pictures for saved tabs")
    add_store_option(pictures)
    actions = pictures.add_subparsers(dest="action", required=True)
    fill = actions.add_parser(
        "fill",
        help="a picture for every tab without one: the preview image "
        "its page offers, shrunk",
    )
    fill.add_argument(
        "--from",
        dest="donor",
        metavar="STORE",
        help="first take the picture the same address has in this store",
    )
    fill.add_argument(
        "--retry",
        action="store_true",
        help="ask again the pages that gave no picture before",
    )
    shrink = actions.add_parser(
        "shrink",
        help=f"make every picture a JPEG of at most {MAX_SIDE} pixels",
    )
    report = actions.add_parser(
        "report", help="how many tabs have a picture, and why the rest do not"
    )
    for parser in (fill, shrink, report):
        parser.add_argument(
            "directory",
            nargs="?",
            help="only this directory (default: the whole store)",
        )
        parser.add_argument(
            "--json", action="store_true", help="print the result as JSON"
        )


def run(args: argparse.Namespace, environ: Mapping[str, str]) -> Outcome:
    eidos = find_eidos(environ)
    store = find_store(environ, args.store)
    cache = Cache(cache_folder(environ))
    chosen = choose(eidos, store, args.directory)
    if args.action == "report":
        return report(chosen, cache)
    pillow()
    if args.action == "fill":
        donor = Path(args.donor) if args.donor else None
        return fill(eidos, chosen, cache, donor=donor, retry=args.retry)
    return shrink_all(eidos, chosen, cache)


def choose(
    eidos: Path, store: Path, path: str | None
) -> list[tuple[Path, tuple[SavedTab, ...]]]:
    """The tabs to work on, by the file that holds them."""
    if path is None:
        return [(f, read_tabs(eidos, f)) for f in tabs_files(store)]
    directory = find_directory(eidos, store, path)
    return [(directory.file, list_tabs(eidos, directory))]


def donor_pictures(eidos: Path, donor: Path) -> dict[str, Path]:
    """The picture file of each address that has one in donor."""
    found = {}
    for file in tabs_files(donor):
        for tab in read_tabs(eidos, file):
            picture = file.parent / tab.picture if tab.picture else None
            if picture and picture.is_file():
                found.setdefault(tab.url, picture)
    return found


def fetch_one(url: str) -> tuple[str, bytes | None, str]:
    try:
        return url, fetch_preview(url), OK
    except PictureError as error:
        return url, None, str(error)


def fill(
    eidos: Path,
    chosen: list[tuple[Path, tuple[SavedTab, ...]]],
    cache: Cache,
    *,
    donor: Path | None,
    retry: bool,
) -> Outcome:
    """Attach a picture to every tab without one: from the cache, else
    from donor, else from the page. Each page is asked once; --retry
    asks again those that gave none."""
    donors = donor_pictures(eidos, donor) if donor else {}
    counts = Counter()
    for file, tabs in chosen:
        bare = [t for t in tabs if not t.picture]
        for url in sorted({t.url for t in bare} & donors.keys()):
            if cache.picture(url) is None:
                store_donated(cache, url, donors[url])
        wanted = sorted(
            {
                t.url
                for t in bare
                if cache.picture(t.url) is None
                and (retry or cache.get(t.url) is None)
            }
        )
        with ThreadPoolExecutor(FETCHERS) as pool:
            for url, data, status in pool.map(fetch_one, wanted):
                cache.put(url, data, status)
        counts["pages asked"] += len(wanted)
        cache.save()
        for tab in bare:
            picture = cache.picture(tab.url)
            if picture:
                attach_picture(eidos, file, tab.id, picture)
            counts["pictures added" if picture else "still blank"] += 1
    text = ", ".join(f"{n} {what}" for what, n in sorted(counts.items()))
    return Outcome(0, dict(counts), text or "nothing to do")


def store_donated(cache: Cache, url: str, picture: Path) -> None:
    """Cache the other store's picture of url. When it does not open,
    nothing is cached, so the page itself is asked."""
    try:
        cache.put(url, shrink_file(picture), FROM_ELSEWHERE)
    except PictureError:
        return


def shrink_file(picture: Path) -> bytes:
    return shrink(picture.read_bytes())


def shrink_all(
    eidos: Path, chosen: list[tuple[Path, tuple[SavedTab, ...]]], cache: Cache
) -> Outcome:
    """Put a small JPEG in place of every picture that is larger, or
    not a JPEG, and delete the old file once no row uses it."""
    counts = Counter()
    for file, tabs in chosen:
        for tab in tabs:
            old = file.parent / tab.picture if tab.picture else None
            if old is None or not old.is_file() or is_small(old.read_bytes()):
                continue
            try:
                small = shrink_file(old)
            except PictureError:
                counts["not pictures, left as they were"] += 1
                continue
            with tempfile.TemporaryDirectory() as folder:
                fresh = Path(folder) / picture_name(tab.url)
                fresh.write_bytes(small)
                attach_picture(eidos, file, tab.id, fresh, replace=True)
            cache.put(tab.url, small, OK)
            if not any(
                t.picture == tab.picture for t in read_tabs(eidos, file)
            ):
                old.unlink()
            counts["pictures shrunk"] += 1
    cache.save()
    text = ", ".join(f"{n} {what}" for what, n in sorted(counts.items()))
    return Outcome(0, dict(counts), text or "every picture is already small")


def report(
    chosen: list[tuple[Path, tuple[SavedTab, ...]]], cache: Cache
) -> Outcome:
    tabs = [t for _, ts in chosen for t in ts]
    have = sum(1 for t in tabs if t.picture)
    reasons = Counter(
        (cache.get(t.url).status if cache.get(t.url) else NOT_TRIED)
        for t in tabs
        if not t.picture
    )
    share = f" ({100 * have // len(tabs)}%)" if tabs else ""
    lines = [f"{have} of {len(tabs)} tabs have a picture{share}"]
    lines += [f"{n:>6}  {why}" for why, n in reasons.most_common()]
    record = {"tabs": len(tabs), "pictures": have, "blank": dict(reasons)}
    return Outcome(0, record, "\n".join(lines))
