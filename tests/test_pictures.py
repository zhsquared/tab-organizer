"""Pictures: reading a page's preview image from a local web server,
shrinking it, and the cache."""

import io
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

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

try:
    from PIL import Image
except ImportError:
    Image = None

needs_pillow = unittest.skipUnless(Image, "Pillow is not installed")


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


if __name__ == "__main__":
    unittest.main()
