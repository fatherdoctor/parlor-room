"""The page files come from a table scanned once at start; only plain page files of the web folder enter it."""

import http.client
import os
import tempfile
import threading
import unittest
from pathlib import Path

from parlor_room import assets
from parlor_room.server import Server
from parlor_room.sessions import Settings

JS = "text/javascript; charset=utf-8"
CSS = "text/css; charset=utf-8"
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
