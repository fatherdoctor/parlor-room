"""The page files come from a table scanned once at start; only plain page files of the web folder enter it. Served
files carry a versioned ETag, `no-cache`, and a gzip form for the static text kinds only."""

import gzip
import hashlib
import http.client
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import assets
from parlor_room.access import COOKIE
from parlor_room.server import Server
from parlor_room.sessions import Settings

JS = "text/javascript; charset=utf-8"
CSS = "text/css; charset=utf-8"


def etag(raw, suffix=""):
    """The ETag the server must build: the package version, then the first 16 hex digits of the content digest."""
    return f'"{assets.VERSION}-{hashlib.sha256(raw).hexdigest()[:16]}{suffix}"'

# The v0.1 table, as server.py listed it by hand. Each route must still answer with the same file and type.
V01 = {
    "/": ("index.html", "text/html; charset=utf-8"),
    **{f"/{name}": (name, JS) for name in (
        "app.js", "ui-dom.js", "ui-sessions.js", "ui-messages.js", "ui-composer.js", "ui-connection.js",
        "ui-settings.js", "markdown.js", "transcript-view.js", "settings.js", "device-prefs.js", "theme.js",
        "first-setup.js", "session-details.js")},
    **{f"/{name}": (name, CSS) for name in (
        "app.css", "sessions.css", "messages.css", "queue.css", "composer.css", "settings.css", "layout.css",
        "markdown.css")},
    "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
    **{f"/{name}": (name, "image/png") for name in ("icon-192.png", "icon-512.png", "icon-maskable-512.png")},
}


class ScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.web = self.root / "web"
        self.outside = self.root / "outside"
        for folder in (self.web / "core", self.web / "vendor" / "deeper", self.web / ".hidden", self.outside):
            folder.mkdir(parents=True)
        for name in ("index.html", "main.js", "core/store.js", "vendor/kit.js", "vendor/look.css",
                     "app.webmanifest", "icon.png", "vendor/math.woff2", ".secret.js", ".hidden/inside.js", "assets.py", "notes.txt",
                     "with space.js", "vendor/deeper/three.js", "core/.cache.css"):
            (self.web / name).write_text("fixture\n")
        (self.outside / "private.js").write_text("fixture\n")

    def link(self, target, name):
        try:
            os.symlink(target, self.web / name)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")

    def test_only_plain_page_files_two_levels_deep_enter_the_table(self):
        table = assets.scan(self.web)
        self.assertEqual(table, {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/main.js": ("main.js", JS),
            "/core/store.js": ("core/store.js", JS),
            "/vendor/kit.js": ("vendor/kit.js", JS),
            "/vendor/look.css": ("vendor/look.css", CSS),
            "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
            "/icon.png": ("icon.png", "image/png"),
            "/vendor/math.woff2": ("vendor/math.woff2", "font/woff2"),
        })

    def test_a_link_never_enters_the_table(self):
        self.link(self.outside / "private.js", "linked.js")
        self.link(self.outside, "linked-folder")
        self.link(self.web / "main.js", "core/alias.js")
        table = assets.scan(self.web)
        self.assertFalse([route for route in table if "linked" in route or "alias" in route], table)
        self.assertFalse([name for name, _ in table.values() if "private" in name])

    def test_a_dot_file_never_enters_the_table(self):
        table = assets.scan(self.web)
        self.assertFalse([route for route in table if "/." in route], table)
        self.assertNotIn("/.hidden/inside.js", table)

    def test_a_python_file_never_enters_the_table(self):
        table = assets.scan(self.web)
        self.assertNotIn("/assets.py", table)
        self.assertFalse([name for name, _ in table.values() if not name.endswith(tuple(assets.TYPES))])

    def test_the_packaged_table_holds_no_link_dot_or_python_file(self):
        for route, (name, _) in assets.TABLE.items():
            with self.subTest(route=route):
                self.assertFalse((assets.WEB / name).is_symlink())
                self.assertFalse(any(part.startswith(".") for part in name.split("/")))
                self.assertFalse(name.endswith(".py"))

    def test_every_v01_route_keeps_its_file_and_type(self):
        for route, row in V01.items():
            with self.subTest(route=route):
                self.assertEqual(assets.TABLE.get(route), row)


class ServedTypeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                             "clients": ["127.0.0.1/32"], "access_file": str(Path(temp.name) / "access.json"),
                             "sessions": []})
        self.server = Server(settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            connection.request("GET", path, headers={"Host": "parlor-room.test"})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def request(self, path, *fields, **headers):
        """`(status, headers, body)` of a GET with extra request headers."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            connection.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", "parlor-room.test")
            for name, value in (*fields, *headers.items()):
                connection.putheader(name, value)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_static_rows_in_one_table(self):
        rows = (("/", True), ("/app.js", True), ("/app.css", True), ("/app.webmanifest", True), ("/icon-192.png", False))
        for route, compressible in rows:
            raw = (assets.WEB / assets.TABLE[route][0]).read_bytes()
            for accept, gzipped in (("", False), ("gzip, deflate, br", compressible), ("gzip;q=0", False)):
                with self.subTest(route=route, accept=accept):
                    sent = {"Accept-Encoding": accept} if accept else {}
                    status, headers, body = self.request(route, **sent)
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Content-Type"], assets.TABLE[route][1])
                    self.assertEqual(headers["Cache-Control"], "no-cache")
                    self.assertEqual(headers["Vary"], "Accept-Encoding")
                    self.assertEqual(headers.get("Content-Encoding"), "gzip" if gzipped else None)
                    self.assertEqual(headers["ETag"], etag(raw, "-gz" if gzipped else ""))
                    self.assertEqual(gzip.decompress(body) if gzipped else body, raw)

    def test_if_none_match_answers_304_with_an_empty_body(self):
        for route in ("/", "/app.js", "/icon-192.png"):
            with self.subTest(route=route):
                raw = (assets.WEB / assets.TABLE[route][0]).read_bytes()
                _, headers, _ = self.request(route, **{"Accept-Encoding": "gzip"})
                status, again, body = self.request(route, **{"Accept-Encoding": "gzip", "If-None-Match": headers["ETag"]})
                self.assertEqual((status, body), (304, b""))
                self.assertEqual(again["ETag"], headers["ETag"])
                self.assertEqual(again["Cache-Control"], "no-cache")
                # The plain tag never matches a gzip answer: the two encodings never collide.
                if route != "/icon-192.png":
                    status, _, body = self.request(route, **{"Accept-Encoding": "gzip", "If-None-Match": etag(raw)})
                    self.assertEqual(status, 200)
                    self.assertEqual(gzip.decompress(body), raw)

    def test_if_none_match_star_and_a_list_answer_304(self):
        for route in ("/", "/app.js"):
            raw = (assets.WEB / assets.TABLE[route][0]).read_bytes()
            own = etag(raw)
            for sent in ("*", f'"other", {own}', f'{own}, "other"', f'W/{own}'):
                with self.subTest(route=route, sent=sent):
                    status, _, body = self.request(route, **{"If-None-Match": sent})
                    self.assertEqual((status, body), (304, b""))
            with self.subTest(route=route, sent='"other", "thing"'):
                status, _, body = self.request(route, **{"If-None-Match": '"other", "thing"'})
                self.assertEqual((status, body), (200, raw))

    def test_repeated_negotiation_and_validator_fields(self):
        status, headers, _ = self.request("/app.js", ("Accept-Encoding", "gzip"), ("Accept-Encoding", "gzip;q=0"))
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Encoding", headers)
        status, headers, raw = self.request("/app.js", ("Accept-Encoding", "*"), ("Accept-Encoding", "gzip;q=0"))
        self.assertEqual(status, 200)
        self.assertEqual(raw, (assets.WEB / assets.TABLE["/app.js"][0]).read_bytes())
        self.assertNotIn("Content-Encoding", headers)
        status, _, body = self.request("/app.js", ("If-None-Match", '"other"'), ("If-None-Match", headers["ETag"]))
        self.assertEqual((status, body), (304, b""))

    def test_an_edit_moves_the_etag_and_answers_200_again(self):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "page.js"
            page.write_text("first", encoding="utf-8")
            with patch.object(assets, "TABLE", {"/page.js": ("page.js", JS)}), patch("parlor_room.server.WEB", Path(folder)):
                status, headers, body = self.request("/page.js")
                self.assertEqual((status, body), (200, b"first"))
                first = headers["ETag"]
                status, _, body = self.request("/page.js", **{"If-None-Match": first})
                self.assertEqual((status, body), (304, b""))
                page.write_text("first, and a second", encoding="utf-8")
                status, headers, body = self.request("/page.js")
                self.assertEqual((status, body), (200, b"first, and a second"))
                self.assertNotEqual(headers["ETag"], first)
                status, _, body = self.request("/page.js", **{"If-None-Match": first})
                self.assertEqual((status, body), (200, b"first, and a second"))

    def test_api_routes_stay_no_store_without_etag_or_encoding(self):
        access = self.server.settings.access
        value = access.redeem(access.issue())
        cases = (("/api/me", (), 401), ("/api/nope", (), 404), ("/api/me", (("Cookie", f"{COOKIE}={value}"),), 200))
        for path, fields, expected in cases:
            with self.subTest(path=path):
                status, headers, body = self.request(path, *fields, **{"Accept-Encoding": "gzip"})
                self.assertEqual(status, expected)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
                self.assertNotIn("ETag", headers)
                self.assertNotIn("Content-Encoding", headers)
                self.assertNotIn("Vary", headers)
                self.assertTrue(body)

    def test_every_v01_route_answers_with_the_same_type(self):
        for route, (name, kind) in V01.items():
            with self.subTest(route=route):
                status, content_type, body = self.get(route)
                self.assertEqual((status, content_type), (200, kind))
                self.assertEqual(body, (assets.WEB / name).read_bytes())

    def test_a_path_outside_the_table_is_not_read(self):
        # http.server itself folds a leading "//" into "/" before the handler sees the path, so "//app.js" is
        # the table's "/app.js"; these paths reach the lookup as written and are not keys of the table.
        for path in ("/assets.py", "/../server.py", "/core/../app.js", "/%2e%2e/server.py", "/app.js/", "/./app.js",
                     "/APP.JS", "/app.js%00", "/.hidden.js"):
            with self.subTest(path=path):
                status, content_type, _ = self.get(path)
                self.assertEqual((status, content_type), (404, "application/json; charset=utf-8"))


if __name__ == "__main__":
    unittest.main()
