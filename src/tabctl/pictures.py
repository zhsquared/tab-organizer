"""Pictures for saved tabs: the image a page offers for link previews,
shrunk to a small JPEG and kept in a cache outside the store.

Only this module needs Pillow, and it imports it when a picture is
shrunk, so every other command runs on the standard library alone.
"""

import hashlib
import http.client
import io
import ipaddress
import json
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from tabctl import __version__

MAX_SIDE = 640
JPEG_QUALITY = 80
PAGE_BYTES = 1_500_000
PICTURE_BYTES = 30_000_000
FETCH_TIMEOUT_S = 12.0
# Where sites put the picture for link previews, best first.
PREVIEW_KEYS = (
    "og:image:secure_url",
    "og:image",
    "twitter:image",
    "twitter:image:src",
)
USER_AGENT = (
    f"tab-organizer/{__version__} "
    "(link previews; +https://github.com/zhsquared/tab-organizer)"
)
WEB_PAGES = ("text/html", "application/xhtml+xml")
OK = "ok"


class PictureError(Exception):
    """Why a tab got no picture. The message is what the cache keeps
    and the report counts."""


@dataclass(frozen=True)
class Cached:
    status: str
    file: str | None


def cache_folder(environ: Mapping[str, str]) -> Path:
    base = environ.get("XDG_CACHE_HOME") or (
        Path(environ.get("HOME", "~")).expanduser() / ".cache"
    )
    return Path(base) / "tab-organizer" / "pictures"


def picture_name(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:20] + ".jpg"


class Cache:
    """Pictures by address, and the reason for each address that gave
    none, so no page is asked twice. index.json maps an address to its
    status and its file in the same folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.index = folder / "index.json"
        try:
            raw = json.loads(self.index.read_text())
        except FileNotFoundError:
            raw = {}
        self.entries = {
            url: Cached(entry["status"], entry.get("file"))
            for url, entry in raw.items()
        }

    def get(self, url: str) -> Cached | None:
        return self.entries.get(url)

    def picture(self, url: str) -> Path | None:
        entry = self.entries.get(url)
        if entry is None or entry.file is None:
            return None
        path = self.folder / entry.file
        return path if path.is_file() else None

    def put(self, url: str, data: bytes | None, status: str) -> None:
        file = None
        if data is not None:
            file = picture_name(url)
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / file).write_bytes(data)
        self.entries[url] = Cached(status, file)

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        record = {
            url: {"status": e.status, "file": e.file}
            for url, e in sorted(self.entries.items())
        }
        partial = self.index.with_suffix(".partial")
        partial.write_text(json.dumps(record, indent=1) + "\n")
        partial.replace(self.index)


class PreviewReader(HTMLParser):
    """Collects the preview keys of a page's meta tags; the parser has
    already turned &amp; and the like back into characters."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: dict[str, str] = {}

    def handle_starttag(self, tag, attrs) -> None:
        if tag != "meta":
            return
        named = dict(attrs)
        key = (named.get("property") or named.get("name") or "").lower()
        content = (named.get("content") or "").strip()
        if key in PREVIEW_KEYS and content:
            self.found.setdefault(key, content)


def preview_address(page: str) -> str | None:
    reader = PreviewReader()
    reader.feed(page)
    return next(
        (reader.found[k] for k in PREVIEW_KEYS if k in reader.found), None
    )


def is_local(host: str) -> bool:
    """Whether host is this machine or a private network: tabs such as
    127.0.0.1:8420 are skipped. A name that does not resolve is not
    local; fetching it reports the failure."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    addresses = (info[4][0].split("%")[0] for info in infos)
    return not all(ipaddress.ip_address(a).is_global for a in addresses)


def fetch(
    url: str, limit: int, what: str, *, whole: bool = False
) -> tuple[str, str, bytes]:
    """The final address, content type and first limit bytes of url.
    With whole, a reply longer than limit is refused: a picture cut
    short does not open. Raises PictureError naming what failed."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as reply:
            kind = reply.headers.get_content_type()
            body = reply.read(limit + 1)
            if whole and len(body) > limit:
                raise PictureError(f"{what} larger than {limit:,} bytes")
            return reply.geturl(), kind, body[:limit]
    except urllib.error.HTTPError as error:
        error.close()
        raise PictureError(f"{what} refused: HTTP {error.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        reason = type(getattr(error, "reason", error)).__name__
        raise PictureError(f"{what} failed: {reason}") from None


def fetch_preview(url: str, *, local_ok: bool = False) -> bytes:
    """The preview picture of the page at url, shrunk. Raises
    PictureError with the reason when there is none."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PictureError("not a web address")
    if not local_ok and is_local(parts.hostname):
        raise PictureError("a local address, skipped")
    final, kind, page = fetch(url, PAGE_BYTES, "page")
    if kind not in WEB_PAGES:
        raise PictureError("not a web page")
    found = preview_address(page.decode("utf-8", "replace"))
    if found is None:
        raise PictureError("no preview image")
    picture_url = urljoin(final, found)
    host = urlsplit(picture_url).hostname or ""
    if not local_ok and is_local(host):
        raise PictureError("the preview image is at a local address")
    return shrink(fetch(picture_url, PICTURE_BYTES, "picture", whole=True)[2])


def pillow():
    """Pillow's Image and ImageOps. Raises ImportError with how to
    install it."""
    try:
        from PIL import Image, ImageOps  # noqa: PLC0415
    except ImportError:
        raise ImportError(
            "tabctl pictures needs Pillow: sudo apt install python3-pil"
        ) from None
    return Image, ImageOps


def is_small(data: bytes) -> bool:
    """Whether data is already a JPEG no larger than MAX_SIDE."""
    image_module, _ = pillow()
    try:
        with image_module.open(io.BytesIO(data)) as image:
            return image.format == "JPEG" and max(image.size) <= MAX_SIDE
    except (OSError, image_module.DecompressionBombError):
        return False


def shrink(data: bytes) -> bytes:
    """data as a JPEG at most MAX_SIDE pixels on its long side, on
    white where it was transparent. Raises PictureError when data is
    not a picture Pillow reads (SVG is not)."""
    image_module, image_ops = pillow()
    try:
        with image_module.open(io.BytesIO(data)) as opened:
            image = image_ops.exif_transpose(opened)
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            if image.mode not in ("RGB", "L"):
                rgba = image.convert("RGBA")
                image = image_module.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            out = io.BytesIO()
            image.convert("RGB").save(
                out, "JPEG", quality=JPEG_QUALITY, optimize=True
            )
    except (OSError, ValueError, image_module.DecompressionBombError):
        raise PictureError("not a picture") from None
    return out.getvalue()
