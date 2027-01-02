"""The route of the files over a real server. All sessions, devices, names and contents are invented."""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from parlor_room import files, files_api, pictures, sessions
from parlor_room.room.pipeline import Refusal
from parlor_room.routes import Device
from parlor_room.server import Server
from parlor_room.sessions import Settings

from test_routes import ORIGIN, FakeAdapter

CLIENT = f"{1:032x}"
NAME, CONTENT = "secret-plan.txt", b"invented content\n"


class FileRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: FakeAdapter()}):
            self.settings = Settings({
                "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                "access_file": str(self.folder / "access.json"),
                "sessions": [{"id": "rivet", "provider": "fake", "label": "Rivet", "send": True},
                             {"id": "moss", "provider": "fake", "label": "Moss"}]})
        self.access = self.settings.access
        self.list = files.of(self.access)
        self.cookie = self.sign_in()
        self.log = io.StringIO()
        self.enterContext(contextlib.redirect_stderr(self.log))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def sign_in(self):
        return f"parlor_room_operator={self.access.redeem(self.access.issue())}"

    def upload(self, data=CONTENT, session="rivet", name=NAME, cookie="", kind="application/octet-stream",
               length=None, origin=ORIGIN, method="POST", extra="", whole=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Origin": origin, "Cookie": self.cookie if cookie == "" else cookie,
                   "Content-Type": kind, "Content-Length": length}
        connection.request(method, f"/api/file?session={session}&client_id={CLIENT}{extra}",
                           data if whole or data is None else quote(name).encode() + b"\n" + data,
                           {key: value for key, value in headers.items() if value})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_an_upload_and_its_repeat(self):
        status, answer = self.upload()
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"id": answer["id"], "name": NAME, "kind": "txt", "size": len(CONTENT), "lines": 1,
                                  "cut": False})
        self.assertEqual(self.upload(), (200, answer))
        self.assertEqual(self.upload(b"other")[0], 409)
        records = [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]
        self.assertEqual([(row["action"], row["result"], row.get("correlation_id")) for row in records[:2]],
                         [("file", "accepted", answer["id"])] * 2)
        for word in ("secret-plan", "invented content"):
            self.assertNotIn(word, self.log.getvalue())

    def test_what_an_upload_refuses(self):
        for name, code, fields in (
                ("no sign-in", 401, {"cookie": None}), ("an unknown session", 404, {"session": "attic"}),
                ("another origin", 403, {"origin": "http://elsewhere.test"}), ("no origin", 403, {"origin": None}),
                ("another type", 415, {"kind": "text/plain"}), ("another kind of file", 415, {"name": "secret-plan.exe"}),
                ("content that is not the kind", 415, {"name": "secret-plan.pdf"}), ("a path", 422, {"name": "a/b.txt"}),
                ("a name in the address", 422, {"extra": "&name=b.txt"}), ("no name", 422, {"data": b"text", "whole": True}),
                ("a name that is no UTF-8", 422, {"data": b"%ff.txt\ntext", "whole": True}),
                ("a line end in the name", 422, {"name": "a.txt\nb"}),
                ("a name that never ends", 422, {"data": b"a" * 700 + b".txt\ntext", "whole": True}),
                ("no bytes", 422, {"data": b""}), ("another field", 422, {"extra": "&type=text"}),
                ("a session that takes no send", 409, {"session": "moss"}),
                # Only the name comes: the server refuses before it reads the content.
                ("one byte too many", 413,
                 {"data": b"", "length": str(len(quote(NAME)) + 1 + 20 * 1024 * 1024 + 1)}),
                # The server refuses by the declared length alone, so the body never comes.
                ("too many bytes", 413, {"data": b"", "whole": True, "length": str(20 * 1024 * 1024 + 602)})):
            with self.subTest(name):
                status, answer = self.upload(**fields)
                self.assertEqual(status, code)
                self.assertNotIn("secret-plan", json.dumps(answer))
        self.assertFalse(self.list.exists())
        self.assertNotIn("secret-plan", self.log.getvalue())

    def test_a_file_of_exactly_the_limit_is_kept(self):
        status, answer = self.upload(b"a" * (20 * 1024 * 1024))
        self.assertEqual((status, answer["size"]), (200, 20 * 1024 * 1024))

    def test_write_off_under_a_tap(self):
        tap = type("Tap", (), {"write": False})
        with patch.object(files_api, "under_tap", return_value=tap):
            self.assertEqual(self.upload(), (409, {"error": "write_off", "retry_after": None}))
        self.assertFalse(self.list.exists())

    def test_a_viewer_and_a_revoked_device_store_nothing(self):
        principal = self.access.principal
        with patch.object(self.access, "principal", lambda token: replace(principal(token), role="viewer")):
            self.assertEqual(self.upload(), (403, {"error": "not_allowed"}))
        # The server asks after the read, and the route once more before it stores.
        with patch.object(Device, "allowed", side_effect=[True, False]):
            self.assertEqual(self.upload()[0], 401)
        self.access.rotate()
        self.assertEqual(self.upload()[0], 401)
        self.assertFalse(self.list.exists())

    def test_the_content_is_checked_before_the_lock_of_the_sign_ins(self):
        held, real = [], files.checked

        def checked(name, data):
            held.append(getattr(self.access._local, "locked", False))
            return real(name, data)

        with patch.object(files, "checked", checked):
            self.assertEqual(self.upload()[0], 200)
        self.assertEqual(held, [False])

    def test_no_route_gives_a_file(self):
        self.upload()
        self.assertEqual(self.upload(None, method="GET")[0], 404)
        self.assertNotIn(("GET", "/api/file"), self.server.routes)
        self.assertEqual(self.server.permissions[("POST", "/api/file")], "operator")

    def test_the_server_starts_and_sweeps_the_list_with_its_own_line(self):
        def start_and_sweep():
            server = Server(self.settings)
            self.addCleanup(server.server_close)
            # Not 0: the clock starts with the computer, and a new one is not up for an hour.
            server.looking, server.swept = True, time.monotonic() - pictures.SWEEP_SECONDS
            caller, started = threading.current_thread(), []

            class RecordedThread(threading.Thread):
                # Record only threads started here: another thread may still be starting.
                def start(self):
                    super().start()
                    if threading.current_thread() is caller:
                        started.append(self)

            with patch.object(threading, "Thread", RecordedThread):
                server.service_actions()
            for thread in started:
                thread.join(5)

        with patch.object(files.Files, "start") as start, patch.object(files.Files, "sweep") as sweep:
            start_and_sweep()
            self.assertEqual((start.call_count, sweep.call_count), (1, 1))
        broken = Refusal(503, "files_unavailable")
        with patch.object(files.Files, "start", side_effect=broken), \
                patch.object(files.Files, "sweep", side_effect=broken):
            start_and_sweep()
        self.assertEqual(self.log.getvalue().count("cannot use its list of files"), 2)


if __name__ == "__main__":
    unittest.main()
