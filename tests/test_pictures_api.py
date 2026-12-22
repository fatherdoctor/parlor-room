"""The routes of the pictures over a real server, and the real `serve` before the first picture. All sessions, devices and
pictures are invented."""

import contextlib
import copy
import http.client
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures, sessions
from parlor_room.routes import Device
from parlor_room.server import Server
from parlor_room.sessions import Settings

from test_room_images import png
from test_routes import ORIGIN, FakeAdapter

ROOT = Path(__file__).resolve().parents[1]
PATH = "/api/picture"
SUBMISSION = f"{1:032x}"


class PictureRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: FakeAdapter()}):
            self.settings = Settings({
                "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                "access_file": str(self.folder / "access.json"),
                "sessions": [{"id": name, "provider": "fake", "label": name.title(), "send": True}
                             for name in ("rivet", "moss")]})
        self.access = self.settings.access
        self.list = pictures.of(self.access)
        self.cookie = self.sign_in()
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def sign_in(self):
        return f"parlor_room_operator={self.access.redeem(self.access.issue())}"

    def call(self, method, query, data=None, cookie="", kind="image/png", length=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Origin": ORIGIN, "Cookie": self.cookie if cookie == "" else cookie,
                   "Content-Type": kind, "Content-Length": length}
        connection.request(method, f"{PATH}?{query}", data, {key: value for key, value in headers.items() if value})
        response = connection.getresponse()
        return response, response.read()

    def upload(self, value=1, session="rivet", **fields):
        response, body = self.call("POST", f"session={session}&client_id={value:032x}",
                                   **{"data": png(value), **fields})
        return response.status, json.loads(body)

    def fetch(self, picture_id, session="rivet", **fields):
        return self.call("GET", f"session={session}&id={picture_id}", **fields)[0].status

    def deliver(self, picture_id):
        self.assertTrue(self.list.begin(SUBMISSION, "rivet", self.device(picture_id), [picture_id], "Look").started)
        self.list.end(SUBMISSION, "delivered", "message-1")

    def device(self, picture_id):
        with self.list.transaction() as work:
            return work.execute("SELECT device FROM pictures WHERE id = ?", (picture_id,)).fetchone()[0]

    def test_a_picture_is_served_as_a_picture_and_nothing_else(self):
        status, record = self.upload()
        self.assertEqual(status, 200)
        response, body = self.call("GET", f"session=rivet&id={record['id']}&type=text/html")
        self.assertEqual((response.status, body), (200, png(1)))
        for name, value in (("Content-Type", "image/png"), ("X-Content-Type-Options", "nosniff"),
                            ("Content-Security-Policy", "default-src 'none'; sandbox"),
                            ("Cross-Origin-Resource-Policy", "same-origin"), ("Cache-Control", "no-store")):
            self.assertEqual(response.headers.get_all(name), [value])

    def test_what_an_upload_refuses(self):
        for name, code, fields in (
                ("no sign-in", 401, {"cookie": None}), ("an unknown session", 404, {"session": "attic"}),
                ("a page", 415, {"kind": "text/html"}), ("a page that says it is a picture", 415, {"data": b"<html>"}),
                # The server refuses by the length alone, so the body never comes.
                ("too many bytes", 413, {"data": b"", "length": str(pictures.PAGE_BYTES + 1)})):
            with self.subTest(name):
                self.assertEqual(self.upload(**fields)[0], code)
        # The server asks after the read, and the route once more before it stores.
        with patch.object(Device, "allowed", side_effect=[True, False]):
            self.assertEqual(self.upload()[0], 401)
        self.assertFalse(self.list.exists())

    def test_who_gets_a_picture(self):
        picture_id = self.upload()[1]["id"]
        other = self.sign_in()
        self.assertEqual(self.fetch(picture_id), 200)
        for name, code, fields in (("no sign-in", 401, {"cookie": None}), ("another session", 404, {"session": "moss"}),
                                   ("an unknown session", 404, {"session": "attic"}),
                                   ("another device, while it waits", 404, {"cookie": other})):
            with self.subTest(name):
                self.assertEqual(self.fetch(picture_id, **fields), code)
        for value in ("", "x", "../access.json", f"{7:032x}"):
            self.assertEqual(self.fetch(value), 404)
        self.deliver(picture_id)
        self.assertEqual(self.fetch(picture_id, cookie=other), 200)
        self.assertEqual(self.fetch(picture_id, session="moss"), 404)

    def test_an_earlier_fetch_allows_nothing(self):
        picture_id = self.upload()[1]["id"]
        self.deliver(picture_id)
        self.assertEqual(self.fetch(picture_id), 200)
        self.access.rotate()
        self.assertEqual(self.fetch(picture_id), 401)
        self.cookie = self.sign_in()
        self.assertEqual(self.fetch(picture_id), 200)
        del self.settings.static_sessions["rivet"]
        self.assertEqual(self.fetch(picture_id), 404)
        self.assertEqual(self.fetch(picture_id, session="moss"), 404)

    def test_a_session_that_goes_during_the_read_gives_nothing(self):
        picture_id = self.upload()[1]["id"]
        self.deliver(picture_id)
        table, stored = self.settings.static_sessions, self.list.stored
        session = table["rivet"]
        for name, change in (("removed", lambda: table.pop("rivet")),
                             ("replaced", lambda: table.update(rivet=copy.copy(session)))):
            def read(row):
                data = stored(row)
                change()
                return data

            with self.subTest(name), patch.object(self.list, "stored", read):
                response, body = self.call("GET", f"session=rivet&id={picture_id}")
                self.assertEqual(response.status, 404)
                self.assertEqual(json.loads(body)["error"], "no_picture")
            table["rivet"] = session
        self.assertEqual(self.fetch(picture_id), 200)

    def test_a_removed_picture_is_gone(self):
        picture_id = self.upload()[1]["id"]
        self.deliver(picture_id)
        self.list.clock = lambda: time.time() + pictures.KEEP_SECONDS
        self.assertEqual(self.fetch(picture_id), 410)
        self.assertEqual(self.fetch(picture_id, session="moss"), 404)


class ServeTests(unittest.TestCase):
    def test_serve_makes_no_file_before_the_first_picture(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
            config = folder / "config.json"
            config.write_text(json.dumps({"bind": "127.0.0.1", "port": port, "hosts": [f"127.0.0.1:{port}"],
                                          "clients": ["127.0.0.1/32"], "sessions": [],
                                          "access_file": str(folder / "access.json")}))
            server = subprocess.Popen([sys.executable, "-B", "-m", "parlor_room", "serve", str(config)], cwd=ROOT,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                self.assertEqual(self.status(port, server), 401)
            finally:
                server.kill()
                server.wait(10)
            self.assertFalse((folder / "pictures.sqlite").exists() or (folder / "images").exists())

    def status(self, port, server):
        deadline = time.monotonic() + 20
        while True:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("GET", f"{PATH}?session=rivet&id={SUBMISSION}")
                return connection.getresponse().status
            except OSError:
                if server.poll() is not None or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
