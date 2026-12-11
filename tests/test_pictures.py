"""Pictures: reading a page's preview image from a local web server,
shrinking it, the cache, and `tabctl pictures` on scratch stores."""

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest import mock

from tabctl.cli import main
from tabctl.eidos import EidosError, find_eidos, run
from tabctl.pictures import (
    MAX_SIDE,
    Cache,
    PictureError,
    fetch_preview,
    is_local,
    is_small,
    preview_address,
    shrink,
)
from tabctl.store import (
    FILE_NAME,
    TABLE,
    create_file,
    find_directory,
    read_tabs,
)
from tabctl.store_edit import add_tab
from tabctl.store_move import attach_picture

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    EIDOS = find_eidos(os.environ)
except EidosError:
    EIDOS = None

needs_pillow = unittest.skipUnless(Image, "Pillow is not installed")
needs_eidos = unittest.skipUnless(EIDOS, "the eidos command is not installed")
SAVED = "2026-12-11T05:00:00.000Z"


def picture(width: int, height: int, kind: str = "PNG") -> bytes:
    out = io.BytesIO()
    mode = "RGBA" if kind == "PNG" else "RGB"
    Image.new(mode, (width, height), (200, 30, 30, 128)).save(out, kind)
    return out.getvalue()


def size_of(data: bytes) -> tuple[str, tuple[int, int]]:
    with Image.open(io.BytesIO(data)) as image:
        return image.format, image.size


class PreviewAddress(unittest.TestCase):
    def test_prefers_open_graph_and_unescapes(self):
        page = (
            '<meta name="twitter:image" content="/tw.png">'
            '<meta property="og:image" content=" /og.png?a=1&amp;b=2 ">'
        )
        self.assertEqual(preview_address(page), "/og.png?a=1&b=2")

    def test_takes_twitter_when_alone_and_none_without_either(self):
        page = '<META NAME="Twitter:Image" CONTENT="https://x/t.png">'
        self.assertEqual(preview_address(page), "https://x/t.png")
        self.assertIsNone(
            preview_address('<meta property="og:title" content="x">')
        )


class IsLocal(unittest.TestCase):
    def test_tells_this_machine_from_the_internet(self):
        self.assertTrue(is_local("127.0.0.1"))
        self.assertTrue(is_local("10.0.0.240"))
        self.assertFalse(is_local("1.1.1.1"))
        self.assertFalse(is_local("no-such-host.invalid"))


@needs_pillow
class Shrink(unittest.TestCase):
    def test_makes_a_small_jpeg_on_white(self):
        small = shrink(picture(2000, 1000))
        self.assertEqual(size_of(small), ("JPEG", (MAX_SIDE, MAX_SIDE // 2)))
        self.assertTrue(is_small(small))

    def test_never_makes_a_picture_larger(self):
        self.assertEqual(size_of(shrink(picture(40, 30)))[1], (40, 30))

    def test_refuses_what_is_not_a_picture(self):
        with self.assertRaises(PictureError):
            shrink(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        self.assertFalse(is_small(picture(MAX_SIDE + 1, 10, "JPEG")))
        self.assertFalse(is_small(picture(10, 10)))


class Site(BaseHTTPRequestHandler):
    """Answers from pages, a dict of path to (status, type, body)."""

    pages: ClassVar[dict] = {}

    def do_GET(self):
        status, kind, body = self.pages.get(self.path, (404, "text/html", b""))
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@needs_pillow
class FetchPreview(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        Site.pages = {
            "/page": (
                200,
                "text/html; charset=utf-8",
                b'<head><meta property="og:image" content="/pic.png"></head>',
            ),
            "/plain": (200, "text/html", b"<p>no meta</p>"),
            "/pdf": (200, "application/pdf", b"%PDF"),
            "/pic.png": (200, "image/png", picture(1600, 1200)),
        }

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_fetches_and_shrinks_the_preview_image(self):
        data = fetch_preview(f"{self.base}/page", local_ok=True)
        self.assertEqual(size_of(data), ("JPEG", (MAX_SIDE, 480)))

    def test_refuses_a_picture_too_large_to_read_whole(self):
        with (
            mock.patch("tabctl.pictures.PICTURE_BYTES", 1000),
            self.assertRaises(PictureError) as refused,
        ):
            fetch_preview(f"{self.base}/page", local_ok=True)
        self.assertEqual(
            str(refused.exception), "picture larger than 1,000 bytes"
        )

    def test_names_why_there_is_no_picture(self):
        for path, reason in (
            ("/plain", "no preview image"),
            ("/pdf", "not a web page"),
            ("/gone", "page refused: HTTP 404"),
        ):
            with (
                self.subTest(path=path),
                self.assertRaises(PictureError) as no,
            ):
                fetch_preview(self.base + path, local_ok=True)
            self.assertEqual(str(no.exception), reason)
        with self.assertRaises(PictureError) as skipped:
            fetch_preview(f"{self.base}/page")
        self.assertEqual(str(skipped.exception), "a local address, skipped")


class CacheFile(unittest.TestCase):
    def test_keeps_pictures_and_reasons_across_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Cache(Path(folder) / "pictures")
            cache.put("https://a/", b"jpeg bytes", "ok")
            cache.put("https://b/", None, "no preview image")
            cache.save()
            again = Cache(Path(folder) / "pictures")
            kept = again.picture("https://a/").read_bytes()
            reason = again.get("https://b/").status
            nothing = again.picture("https://b/")
        self.assertEqual(
            (kept, reason, nothing), (b"jpeg bytes", "no preview image", None)
        )


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main(list(argv))
    return status, out.getvalue(), err.getvalue()


@needs_pillow
@needs_eidos
class PicturesCommand(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        patched = mock.patch.dict(
            os.environ, {"XDG_CACHE_HOME": str(self.root / "cache")}
        )
        patched.start()
        self.addCleanup(patched.stop)
        self.addCleanup(self.folder.cleanup)

    def make_store(self, name: str, urls: list[str]) -> Path:
        store = self.root / name
        create_file(EIDOS, store / "Media" / FILE_NAME)
        media = find_directory(EIDOS, store, "Media")
        for url in urls:
            add_tab(EIDOS, media, url, url, SAVED)
        return store

    def test_fill_asks_the_page_when_the_other_stores_picture_is_broken(self):
        donor = self.make_store("donor", ["https://a.example/"])
        file = donor / "Media" / FILE_NAME
        cut_short = self.root / "cut.png"
        cut_short.write_bytes(picture(1200, 900)[:500])
        attach_picture(EIDOS, file, read_tabs(EIDOS, file)[0].id, cut_short)
        store = self.make_store("store", ["https://a.example/"])
        fetched = mock.patch(
            "tabctl.pictures_cli.fetch_preview",
            return_value=shrink(picture(100, 100)),
        )
        where = ("pictures", "--store", str(store))
        with fetched as fetch:
            _, filled, _ = run_cli(
                *where, "fill", "--from", str(donor), "--json"
            )
        self.assertEqual(
            json.loads(filled), {"pages asked": 1, "pictures added": 1}
        )
        fetch.assert_called_once_with("https://a.example/")

    def test_fill_takes_pictures_from_another_store_then_from_pages(self):
        """The store keeps a duplicate row, as the Firefox export did;
        both rows of an address get its picture."""
        donor = self.make_store("donor", ["https://a.example/"])
        file = donor / "Media" / FILE_NAME
        big = self.root / "big.png"
        big.write_bytes(picture(1200, 900))
        attach_picture(EIDOS, file, read_tabs(EIDOS, file)[0].id, big)
        store = self.make_store(
            "store", ["https://a.example/", "https://b.example/"]
        )
        twice = json.dumps({"Title": "again", "URL": "https://a.example/"})
        target = store / "Media" / FILE_NAME
        run(
            EIDOS,
            "data",
            "mutate",
            str(target),
            "--table",
            TABLE,
            "--insert",
            twice,
        )
        fetched = mock.patch(
            "tabctl.pictures_cli.fetch_preview",
            side_effect=PictureError("no preview image"),
        )
        where = ("pictures", "--store", str(store))
        with fetched as fetch:
            _, filled, _ = run_cli(
                *where, "fill", "--from", str(donor), "--json"
            )
            run_cli(*where, "fill")
        _, reported, _ = run_cli(*where, "report")
        tabs = read_tabs(EIDOS, target)
        self.assertEqual(
            json.loads(filled),
            {"pages asked": 1, "pictures added": 2, "still blank": 1},
        )
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual([bool(t.picture) for t in tabs], [True, False, True])
        self.assertEqual(
            reported,
            "2 of 3 tabs have a picture (66%)\n     1  no preview image\n",
        )

    def test_shrink_replaces_a_large_picture_and_deletes_it(self):
        store = self.make_store("store", ["https://a.example/"])
        file = store / "Media" / FILE_NAME
        big = self.root / "big.png"
        big.write_bytes(picture(1200, 900))
        attach_picture(EIDOS, file, read_tabs(EIDOS, file)[0].id, big)
        _, said, _ = run_cli("pictures", "--store", str(store), "shrink")
        _, again, _ = run_cli("pictures", "--store", str(store), "shrink")
        (tab,) = read_tabs(EIDOS, file)
        assets = sorted(p.name for p in (store / "Media" / "assets").iterdir())
        kept = (store / "Media" / tab.picture).read_bytes()
        self.assertEqual(
            (said, again),
            ("1 pictures shrunk\n", "every picture is already small\n"),
        )
        self.assertEqual(assets, [Path(tab.picture).name])
        self.assertEqual(size_of(kept), ("JPEG", (MAX_SIDE, 480)))


if __name__ == "__main__":
    unittest.main()
