"""Binary bodies: what is refused before the read, how a body is read, and how bytes are sent back."""

import contextlib
import http.client
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import server as server_module
from parlor_room.main import main
from parlor_room.messages import MAX_JSON
from parlor_room.routes import Blob, Response, Route
from parlor_room.server import Server
from parlor_room.sessions import Settings

ORIGIN = "http://parlor-room.test"
LIMIT = 200_000
UPLOAD = "/api/sample?room=demo"
NOTE = "/api/sample-note"
DONE = (200, {"ok": True})
UNAUTHORIZED = (401, {"error": "Open a one-time Parlor Room link"})
WRONG_ORIGIN = (403, {"error": "Request origin is not allowed"})
TOO_LARGE = (413, {"error": "body_too_large"})
WRONG_TYPE = (415, {"error": "body_type"})
INCOMPLETE = (409, {"error": "The input was invalid, disabled, or no longer current"})
BLOB_HEADERS = (("X-Content-Type-Options", "nosniff"),
                ("Content-Security-Policy", "default-src 'none'; sandbox"),
                ("Cross-Origin-Resource-Policy", "same-origin"),
                ("Cache-Control", "no-store"))


class BytesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                             "clients": ["127.0.0.1/32"], "sessions": [],
                             "access_file": str(Path(temp.name) / "access.json")})
        self.access = settings.access
        self.cookie = f"parlor_room_operator={self.access.redeem(self.access.issue())}"
        # The audit records of the writes go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(settings)
        self.addCleanup(self.server.server_close)
        self.upload = Mock(return_value=Response(200, {"ok": True}))
        self.note = Mock(return_value=Response(200, {"ok": True}))
        self.blob = Mock(return_value=Blob(200, b"\x00invented\xff", "image/webp", BLOB_HEADERS))
        self.server.routes = {
            ("POST", "/api/sample"): Route(self.upload, "sample_upload", body="bytes", max_bytes=LIMIT,
                                           types=("image/png", "image/webp")),
            ("GET", "/api/sample"): Route(self.blob),
            ("POST", NOTE): Route(self.note, "sample_note"),
        }
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def start(self, *headers, path=UPLOAD, length="5", kind="image/png", cookie=True, origin=ORIGIN,
              host="parlor-room.test"):
        """Send the head of a POST and none of its body. A header with the value None is left out."""
        rows = [("Host", host), ("Origin", origin), ("Cookie", self.cookie if cookie else None),
                ("Content-Type", kind), ("Content-Length", length), *headers]
        lines = [f"POST {path} HTTP/1.1", *(f"{name}: {value}" for name, value in rows if value is not None)]
        client = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=3)
        self.addCleanup(client.close)
        client.sendall("\r\n".join([*lines, "", ""]).encode("iso-8859-1"))
        return client

    def answer(self, client):
        # The client waits 3 seconds, less than any wait of the server for a body: a refusal of a request whose
        # body never came shows that the server did not try to read it.
        with contextlib.closing(http.client.HTTPResponse(client)) as response:
            response.begin()
            return response.status, json.loads(response.read())

    def send(self, data, **options):
        client = self.start(length=str(len(data)), **options)
        client.sendall(data)
        return self.answer(client)

    def read(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/sample", headers={"Host": "parlor-room.test", "Cookie": self.cookie})
        response = connection.getresponse()
        return response, response.read()

    def watch_slots(self):
        """A semaphore that is released each time an upload has taken its slot and is about to be read."""
        taken = threading.Semaphore(0)
        acquire = self.server.uploads.acquire

        def recorded(*args, **kwargs):
            got = acquire(*args, **kwargs)
            if got:
                taken.release()
            return got

        self.enterContext(patch.object(self.server.uploads, "acquire", recorded))
        return taken

    def trickle(self, client, count):
        """Send one byte every 0.1 s; return whether the server still took all of them."""
        try:
            for _ in range(count):
                client.sendall(b"x")
                time.sleep(0.1)
        except ConnectionError:
            return False
        return True

    def records(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]

    def test_a_handler_receives_the_bytes_and_the_declared_type(self):
        data = bytes(range(256)) * 600  # more than two pieces of the read
        client = self.start(length=str(len(data)), kind="Image/PNG; name=ignored")
        client.sendall(data[:70_001])
        time.sleep(0.05)
        client.sendall(data[70_001:])
        self.assertEqual(self.answer(client), DONE)
        self.upload.assert_called_once()
        request = self.upload.call_args.args[0]
        self.assertEqual(request.raw, data)
        self.assertIsInstance(request.raw, bytes)
        self.assertEqual((request.content_type, request.body, request.query), ("image/png", None, {"room": ["demo"]}))
        self.assertTrue(request.device.allowed())
        self.assertEqual([(row["action"], row["result"]) for row in self.records()], [("sample_upload", "accepted")])

    def test_the_access_checks_come_before_the_body(self):
        for expected, options in ((UNAUTHORIZED, {"cookie": False}),
                                  (WRONG_ORIGIN, {"origin": "http://unrelated.test"}),
                                  (WRONG_ORIGIN, {"origin": None}),
                                  (WRONG_ORIGIN, {"host": "unrelated.test"}),
                                  # They also come before the checks of the body's own headers.
                                  (UNAUTHORIZED, {"cookie": False, "length": None, "kind": "text/html"})):
            with self.subTest(options=options):
                self.assertEqual(self.answer(self.start(**options)), expected)
        self.upload.assert_not_called()

    def test_a_length_that_is_not_plain_and_in_bounds_is_refused_before_the_read(self):
        for length in (None, "", "0", "-1", "+5", "abc", "5.0", "0x5", "1_0", "5, 5", "\xb2", str(LIMIT + 1),
                       "9" * 5000):
            with self.subTest(length=length and length[:20]):
                self.assertEqual(self.answer(self.start(length=length)), TOO_LARGE)
        with self.subTest("two lengths"):
            self.assertEqual(self.answer(self.start(("Content-Length", "5"))), TOO_LARGE)
        self.upload.assert_not_called()

    def test_a_body_of_exactly_the_limit_is_taken(self):
        self.assertEqual(self.send(b"x" * LIMIT), DONE)
        self.assertEqual(len(self.upload.call_args.args[0].raw), LIMIT)

    def test_a_transfer_encoding_is_refused_before_the_read(self):
        for length in ("5", None):
            for coding in ("chunked", "identity", ""):
                with self.subTest(length=length, coding=coding):
                    self.assertEqual(self.answer(self.start(("Transfer-Encoding", coding), length=length)), TOO_LARGE)
        self.upload.assert_not_called()

    def test_a_type_outside_the_list_is_refused_before_the_read(self):
        for kind in (None, "", "image", "image/pn", "image/svg+xml", "text/plain", "application/json"):
            with self.subTest(kind=kind):
                self.assertEqual(self.answer(self.start(kind=kind)), WRONG_TYPE)
        with self.subTest("two types"):
            self.assertEqual(self.answer(self.start(("Content-Type", "text/html"))), WRONG_TYPE)
        self.upload.assert_not_called()

    def test_a_refusal_leaves_its_word_in_the_audit_record(self):
        self.answer(self.start(length="0"))
        self.answer(self.start(kind="text/plain"))
        self.assertEqual([(row["action"], row["result"], row["code"]) for row in self.records()],
                         [("sample_upload", "invalid_input", "body_too_large"),
                          ("sample_upload", "invalid_input", "body_type")])

    def test_a_body_that_ends_early_reaches_no_handler(self):
        # More than the two slots, so a slot that a cut body kept would show.
        for sent in (0, 1, 70_000):
            with self.subTest(sent=sent):
                client = self.start(length="100000")
                client.sendall(b"x" * sent)
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(self.answer(client), INCOMPLETE)
        self.upload.assert_not_called()
        self.assertEqual(self.send(b"whole"), DONE)

    def test_a_device_revoked_during_the_upload_reaches_no_handler(self):
        taken = self.watch_slots()
        client = self.start()
        self.assertTrue(taken.acquire(timeout=3))
        self.access.rotate()
        client.sendall(b"whole")
        self.assertEqual(self.answer(client), UNAUTHORIZED)
        self.upload.assert_not_called()

    def test_a_third_upload_at_once_is_refused(self):
        taken = self.watch_slots()
        open_uploads = [self.start() for _ in range(2)]
        for _ in open_uploads:
            self.assertTrue(taken.acquire(timeout=3))
        self.assertEqual(self.answer(self.start()), (503, {"error": "Too many uploads"}))
        self.upload.assert_not_called()
        # A JSON route needs no upload slot.
        self.assertEqual(self.send(b"{}", path=NOTE, kind="application/json"), DONE)
        for client in open_uploads:
            client.sendall(b"whole")
            self.assertEqual(self.answer(client), DONE)
        self.assertEqual(self.send(b"whole"), DONE)

    def test_an_upload_keeps_its_slot_until_its_handler_ends(self):
        entered, leave = threading.Semaphore(0), threading.Event()
        self.addCleanup(leave.set)

        def slow(request):
            entered.release()
            leave.wait(5)
            return Response(200, {"ok": True})

        self.upload.side_effect = slow
        clients = [self.start() for _ in range(2)]
        for client in clients:
            client.sendall(b"whole")
        for _ in clients:
            self.assertTrue(entered.acquire(timeout=3))
        self.assertEqual(self.answer(self.start())[0], 503)
        leave.set()
        for client in clients:
            self.assertEqual(self.answer(client), DONE)

    def test_a_handler_that_fails_gives_its_slot_back(self):
        self.upload.side_effect = ValueError("invented")
        for _ in range(3):
            self.assertEqual(self.send(b"whole"), INCOMPLETE)
        self.upload.side_effect = None
        self.assertEqual(self.send(b"whole"), DONE)

    def test_all_listeners_share_the_upload_slots(self):
        with tempfile.TemporaryDirectory() as folder, patch("parlor_room.main.Server") as listener:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps({"binds": ["127.0.0.1", "127.0.0.2"], "port": 0,
                                          "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                                          "sessions": [], "access_file": str(Path(folder) / "access.json")}))
            main(["serve", str(config)])
        first, second = (call.args[6] for call in listener.call_args_list)
        self.assertIs(first, second)
        self.assertTrue(first.acquire(blocking=False) and first.acquire(blocking=False))
        self.assertFalse(first.acquire(blocking=False))

    def test_the_deadlines(self):
        self.assertEqual((server_module.REQUEST_READ_SECONDS, server_module.UPLOAD_READ_SECONDS), (10, 60))

    def test_a_bytes_body_may_take_longer_than_the_deadline_of_a_request(self):
        with patch("parlor_room.server.REQUEST_READ_SECONDS", 1):
            client = self.start(length="16")
            self.assertTrue(self.trickle(client, 16))
            self.assertEqual(self.answer(client), DONE)
        self.assertEqual(self.upload.call_args.args[0].raw, b"x" * 16)

    def test_a_bytes_body_has_its_own_deadline(self):
        with patch("parlor_room.server.UPLOAD_READ_SECONDS", 0.5):
            self.assertFalse(self.trickle(self.start(length="1000"), 30))
        self.upload.assert_not_called()
        self.assertEqual(self.send(b"whole"), DONE)

    def test_a_json_body_keeps_the_deadline_of_a_request(self):
        with patch("parlor_room.server.REQUEST_READ_SECONDS", 1):
            self.assertFalse(self.trickle(self.start(path=NOTE, length="1000", kind="application/json"), 30))
        self.note.assert_not_called()

    def test_a_json_route_keeps_its_own_limit_and_type(self):
        for options in ({"length": str(MAX_JSON + 1), "kind": "application/json"}, {"kind": "image/png"}):
            with self.subTest(options=options):
                self.assertEqual(self.answer(self.start(path=NOTE, **options)), INCOMPLETE)
        self.note.assert_not_called()

    def test_a_blob_is_sent_with_its_own_type_and_headers_only(self):
        response, data = self.read()
        self.assertEqual((response.status, data), (200, b"\x00invented\xff"))
        # The http library puts Server and Date on every answer.
        sent = [(name, value) for name, value in response.getheaders() if name not in ("Server", "Date")]
        self.assertEqual(sent, [("Content-Type", "image/webp"), ("Content-Length", "10"), *BLOB_HEADERS])

    def test_a_blob_read_while_the_device_is_revoked_is_not_sent(self):
        def revoke(request):
            self.access.rotate()
            return Blob(200, b"invented", "image/png", BLOB_HEADERS)

        self.blob.side_effect = revoke
        response, data = self.read()
        self.assertEqual((response.status, json.loads(data)), UNAUTHORIZED)


if __name__ == "__main__":
    unittest.main()
