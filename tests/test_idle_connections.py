"""A client at its connection limit gives up its oldest connection that has sent no complete request."""

import contextlib
import http.client
import io
import itertools
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import server as server_module
from parlor_room.routes import Response, Route, Stream
from parlor_room.server import Server
from parlor_room.sessions import Settings

ORIGIN = "http://parlor-room.test"
CLIENT = "127.0.0.1"
LIMIT = "parlor_room.server.PER_CLIENT_CONNECTIONS"


class IdleConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                  "clients": ["127.0.0.1/32"], "sessions": [],
                                  "access_file": str(Path(self.temp.name) / "access.json")})
        access = self.settings.access
        self.cookie = f"parlor_room_operator={access.redeem(access.issue())}"
        # A cut write leaves its audit record and a "connection failed" line on standard error.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.slots = self.server.client_slots

    def idle(self):
        client = socket.create_connection((CLIENT, self.server.server_port), timeout=3)
        self.addCleanup(client.close)
        return client

    def page(self):
        """The status of `GET /`; a refused connection raises ConnectionError."""
        connection = http.client.HTTPConnection(CLIENT, self.server.server_port, timeout=3)
        try:
            connection.request("GET", "/", headers={"Host": "parlor-room.test"})
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()

    def wait_for(self, done, seconds=3):
        deadline = time.monotonic() + seconds
        while not done() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(done())

    def wait_for_free_slots(self):
        self.wait_for(lambda: not self.slots.counts and not self.slots.reading)
        self.assertEqual((self.slots.counts, self.slots.reading), ({}, {}))

    def test_idle_connections_at_the_limit_do_not_keep_the_page_out(self):
        self.assertEqual(server_module.PER_CLIENT_CONNECTIONS, 12)
        idle = [self.idle() for _ in range(12)]
        self.assertEqual(self.page(), 200)
        # Only the oldest one was closed for it.
        self.assertEqual(idle[0].recv(1), b"")
        self.wait_for(lambda: self.slots.counts == {CLIENT: 11})
        for client in idle:
            client.close()
        self.wait_for_free_slots()

    def test_open_streams_are_not_closed_and_the_next_request_is_refused(self):
        self.server.routes = {**self.server.routes,
                              ("GET", "/api/events"): Route(handler=lambda request: Stream(itertools.repeat(b"{}")))}
        with patch(LIMIT, 2), patch("parlor_room.server.STREAM_POLL_SECONDS", 0.05):
            streams = []
            for _ in range(2):
                connection = http.client.HTTPConnection(CLIENT, self.server.server_port, timeout=3)
                self.addCleanup(connection.close)
                connection.request("GET", "/api/events?session=demo",
                                   headers={"Host": "parlor-room.test", "Cookie": self.cookie})
                response = connection.getresponse()
                self.addCleanup(response.close)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.readline(), b"retry: 500\n")
                streams.append((connection, response))
            self.assertEqual((self.slots.counts, self.slots.reading), ({CLIENT: 2}, {}))
            with self.assertRaises(ConnectionError):
                self.page()
            # Both streams still deliver after the refusal.
            for connection, response in streams:
                for _ in range(6):
                    self.assertTrue(response.readline())
            self.assertEqual(self.slots.counts, {CLIENT: 2})
            for connection, response in streams:
                # close() of the connection alone leaves the socket open while the response still holds its file.
                response.close()
                connection.close()
            self.wait_for_free_slots()
            self.assertEqual(self.page(), 200)

    def test_the_closed_connection_reads_end_of_file_and_every_slot_comes_back(self):
        with patch(LIMIT, 2):
            first, second = self.idle(), self.idle()
            self.assertEqual(self.page(), 200)
            self.assertEqual(first.recv(1), b"")
            # The newer one keeps its place.
            second.settimeout(0.2)
            with self.assertRaises(TimeoutError):
                second.recv(1)
            self.wait_for(lambda: self.slots.counts == {CLIENT: 1})
            second.close()
            self.wait_for_free_slots()

    def test_a_post_with_half_its_body_can_be_closed_and_no_handler_runs(self):
        handler = Mock(return_value=Response(200, {"ok": True}))
        self.server.routes = {key: Route(handler=handler, action=route.action)
                              for key, route in self.server.routes.items()}
        body = json.dumps({"session": "demo", "text": "Hello"}).encode()
        head = (b"POST /api/send HTTP/1.1\r\nHost: parlor-room.test\r\nOrigin: " + ORIGIN.encode()
                + b"\r\nCookie: " + self.cookie.encode()
                + b"\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body))
        # The whole request does reach the handler.
        whole = self.idle()
        whole.sendall(head + body)
        self.assertTrue(whole.recv(4096).startswith(b"HTTP/1.0 200 "))
        handler.assert_called_once()
        handler.reset_mock()
        self.wait_for_free_slots()
        with patch(LIMIT, 1):
            half = self.idle()
            half.sendall(head + body[:len(body) // 2])
            # Time for the server to read the headers and wait for the rest of the body.
            time.sleep(0.2)
            self.assertEqual(self.slots.counts, {CLIENT: 1})
            self.assertEqual(self.page(), 200)
            self.assertEqual(half.recv(4096), b"")
            self.wait_for_free_slots()
        handler.assert_not_called()

    def test_the_page_loads_while_idle_connections_keep_coming(self):
        started = time.monotonic()
        idle = []

        def flood():
            for _ in range(40):
                idle.append(socket.create_connection((CLIENT, self.server.server_port), timeout=3))
                time.sleep(0.01)

        flooder = threading.Thread(target=flood, daemon=True)
        flooder.start()
        try:
            statuses = []
            # Each request waits for its share of the idle connections, so the address is full at every one.
            for opened in (12, 18, 24, 30, 36):
                self.wait_for(lambda: len(idle) >= opened)
                statuses.append(self.page())
            flooder.join(3)
            self.assertEqual(len(idle), 40)
        finally:
            for client in idle:
                client.close()
        self.assertEqual(statuses, [200] * 5)
        self.wait_for_free_slots()
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
