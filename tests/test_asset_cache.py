"""The payload helper of assets.py: its cache keys, the gzip form, the versioned ETag, and the bound of 512 entries."""

import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path

from parlor_room import assets


def tag(raw, suffix=""):
    """The ETag the helper must build from `raw`: the package version, then the first 16 hex digits of its digest."""
    return f'"{assets.VERSION}-{hashlib.sha256(raw).hexdigest()[:16]}{suffix}"'


class AcceptsGzipTests(unittest.TestCase):
    def test_the_header_table(self):
        for value, expected in (
            ("", False),
            ("gzip", True),
            ("gzip, deflate, br", True),
            ("deflate, br", False),
            ("GZIP", True),
            ("gzip;q=0", False),
            ("gzip;q=0.0", False),
            ("gzip;q=00", False),
            ("gzip;q=0.00", False),
            ("gzip;q=x", False),
            ("gzip;q=0.5", True),
            ("identity;q=1, gzip;q=0", False),
            ("gzip, identity;q=0", True),
            ("*", True),
            ("*;q=0", False),
            ("deflate, *", True),
            ("gzip;q=0, *", False),
            ("*, gzip;q=0", False),
            ("gzip, gzip;q=0", False),
            ("gzip;q=0, gzip", False),
        ):
            with self.subTest(value=value):
                self.assertEqual(assets.accepts_gzip(value), expected)


class MatchesEtagTests(unittest.TestCase):
    def test_the_header_table(self):
        tag = '"0.5.0-0123456789abcdef"'
        for sent, expected in (
            ("", False),
            (tag, True),
            (f'W/{tag}', True),
            ("*", True),
            (f"other, {tag}", True),
            (f"{tag}, other", True),
            ("other, thing", False),
            ('"0123456789abcdef"', False),
        ):
            with self.subTest(sent=sent):
                self.assertEqual(assets.matches_etag(sent, tag), expected)


class PayloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        assets.CACHE.clear()

    def write(self, name, text):
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_the_kind_table(self):
        rows = (
            ("page.html", "<p>one</p>", True),
            ("app.js", "console.log(1)", True),
            ("app.css", "p { margin: 0 }", True),
            ("app.webmanifest", "{}", True),
            ("icon.png", "\x89PNG fixture", False),
            ("face.woff2", "wOF2 fixture", False),
        )
        for name, text, compressible in rows:
            with self.subTest(name=name):
                path = self.write(name, text)
                raw = text.encode()
                self.assertEqual(assets.payload(path), (raw, tag(raw), False))
                sent, sent_tag, sent_gz = assets.payload(path, "gzip, deflate")
                self.assertEqual((sent_tag, sent_gz), (tag(raw, "-gz" if compressible else ""), compressible))
                self.assertEqual(gzip.decompress(sent) if compressible else sent, raw)
                self.assertEqual(assets.payload(path, "gzip;q=0"), (raw, tag(raw), False))

    def test_the_cache_holds_the_gzip_form_beside_the_raw(self):
        path = self.write("app.js", "console.log(1)")
        assets.payload(path, "gzip")
        key = (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        raw, gz, digest = assets.CACHE[key]
        self.assertEqual(raw, b"console.log(1)")
        self.assertEqual(gzip.decompress(gz), b"console.log(1)")
        self.assertEqual(gz[4:8], bytes(4))
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest()[:16])

    def test_an_edit_is_served_fresh_at_once(self):
        path = self.write("app.js", "first")
        first, first_tag, _ = assets.payload(path)
        path.write_text("first, and a second", encoding="utf-8")
        self.assertEqual(assets.payload(path)[0], b"first, and a second")
        self.assertNotEqual(assets.payload(path)[1], first_tag)
        self.assertEqual(first, b"first")

    def test_a_gone_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            assets.payload(self.folder / "gone.js")

    def test_the_cache_clears_past_512_entries(self):
        paths = [self.write(f"f{index}.js", f"case {index}") for index in range(assets.CACHE_LIMIT + 1)]
        for path in paths[:assets.CACHE_LIMIT]:
            assets.payload(path)
        self.assertEqual(len(assets.CACHE), assets.CACHE_LIMIT)
        # A hit on the full cache changes nothing.
        assets.payload(paths[0])
        self.assertEqual(len(assets.CACHE), assets.CACHE_LIMIT)
        # One more new file clears the whole cache first, so the first file is out and memory stays bounded.
        assets.payload(paths[assets.CACHE_LIMIT])
        self.assertEqual([key[0] for key in assets.CACHE], [str(paths[assets.CACHE_LIMIT])])


if __name__ == "__main__":
    unittest.main()
