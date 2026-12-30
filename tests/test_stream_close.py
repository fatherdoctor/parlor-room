"""An open stream ends at once when its right is lost or when its client goes, and a request from another site is
refused (design sign-in.md, section 8)."""

import http.client
import itertools
import json
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.access import COOKIE, public_id
from parlor_room.routes import ENROLL, Response, Route, Stream
from parlor_room.server_parts import stream_closed
from passkey_fakes import text
from passkey_site import HOST, ORIGIN, PasskeySite

# The old code looks once a second. A busy machine gets half a second, far more than the 50 ms of one look.
LIMIT = 0.5
EVENTS = ("GET", "/api/events")
KEY = "import sys; from parlor_room.access import Access; Access(sys.argv[1]).reset_passkeys(sys.argv[2])"


class StreamCloseTests(PasskeySite):
    def listen(self, cookie):
        """An open stream that has just delivered: each of its snapshots is the time at which it was made."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", EVENTS[1], headers={"Host": HOST, "Cookie": f"{COOKIE}={cookie}"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.next_snapshot(response)
        return response

    def next_snapshot(self, stream):
        while not (line := stream.readline()).startswith(b"data: "):
            self.assertTrue(line, "the stream ended")
        return float(line[6:])

    def act(self, path, data, cookie, device):
        # Turning access off asks for no touch.
        touch = None if data.get("enabled") is False else self.touch_for(path, data, cookie, device)[1]
        self.assertEqual(self.call(path, data, cookie=cookie, touch=touch)[0], 200)

    def test_a_lost_right_ends_the_stream_at_once_and_no_other(self):
        def session():
            return self.access.principal(self.moss).device_id

        def update(**change):
            self.act("/api/accounts/update", {"account": "moss", "revision": 1, **change}, self.cookie, self.owner_key)

        cases = {
            "passkey removed": lambda: self.act("/api/passkeys/remove", {"passkey": public_id(text(self.key.ident))},
                                                self.cookie, self.owner_key),
            "device signed out": lambda: self.act("/api/devices/revoke", {"device": session()}, self.cookie,
                                                  self.owner_key),
            "role changed": lambda: update(role="operator"),
            "account off": lambda: update(enabled=False),
            "a touch of its own session": lambda: self.act("/api/devices/link", {}, self.moss, self.key),
            "key at the terminal": lambda: subprocess.run(
                [sys.executable, "-c", KEY, str(self.access.path), self.owner], check=True,
                cwd=Path(__file__).parent.parent),
        }
        for name, lose in cases.items():
            with self.subTest(name):
                self.setUp()
                self.owner_key, self.cookie = self.turn_on()
                self.key, self.moss = self.add_person("moss", "viewer", 2, second_key=True)
                second = self.device(account="moss", number=3)
                self.enroll_with_link(self.access.issue(account="moss"), second)  # So that one can be removed.
                _, third = self.add_person("pebble", "viewer", 4)  # The other person, whom no act is about.
                self.server.routes[EVENTS] = Route(handler=lambda request: Stream(
                    iter(lambda: str(time.monotonic()).encode(), None)))
                # `key` takes the passkeys of an owner: there the owner is the one who loses.
                other = self.listen(third)
                stream = self.listen(self.cookie if name.startswith("key") else self.moss)
                last = self.next_snapshot(other)
                lose()
                acted = time.monotonic()
                stream.read()
                self.assertLess(time.monotonic() - acted, LIMIT)
                # A write that is not about this person keeps the pace of one snapshot a second.
                while last < acted:
                    before, last = last, self.next_snapshot(other)
                    self.assertGreater(last - before, 0.9)

    def post(self, path, sites, cookie):
        """A POST with one Sec-Fetch-Site header for each value of `sites`."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", path, skip_host=True)
        for name, value in (("Host", HOST), ("Origin", ORIGIN), ("Cookie", f"{COOKIE}={cookie}"),
                            ("Content-Type", "application/json"), ("Content-Length", "2"),
                            *(("Sec-Fetch-Site", site) for site in sites)):
            connection.putheader(name, value)
        connection.endheaders(b"{}")
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_every_post_from_another_site_is_refused(self):
        refused = (403, {"error": "Request origin is not allowed"})
        for sites in (["cross-site"], ["same-site"], ["none"], ["same-origin", "same-origin"], ["same-origin"], []):
            for path, passes in (("/api/passkeys/label", 409), (ENROLL, 401), ("/api/logout", 200)):
                with self.subTest(sites=sites, path=path):
                    answer = self.post(path, sites, self.access.redeem(self.access.issue(reset=True)))
                    if sites in ([], ["same-origin"]):
                        self.assertEqual(answer[0], passes)
                    else:
                        self.assertEqual(answer, refused)

    def test_no_answer_of_any_route_lets_another_origin_read_it(self):
        for method, path in (*self.server.routes, ("POST", ENROLL)):
            for signed_in in (True, False):
                with self.subTest(method=method, path=path, signed_in=signed_in):
                    cookie = self.access.redeem(self.access.issue(reset=True)) if signed_in else "none"
                    connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
                    connection.request(method, path, b"{}" if method == "POST" else None, {
                        "Host": HOST, "Origin": ORIGIN, "Cookie": f"{COOKIE}={cookie}",
                        "Content-Type": "application/json"})
                    names = [name.lower() for name, _ in connection.getresponse().getheaders()]
                    connection.close()
                    self.assertEqual([name for name in names if name.startswith("access-control-")], [])


class StreamSocketTests(unittest.TestCase):
    """`stream_closed` on a plain socket, and on a stand-in that has no file number to look at."""

    def test_a_plain_socket_is_looked_at(self):
        """One table: the peer is there and the peer is gone. The wait ends at the close, and not at its end."""
        for gone, expected in ((False, False), (True, True)):
            with self.subTest(gone=gone):
                raw, peer = socket.socketpair()
                self.addCleanup(raw.close)
                self.addCleanup(peer.close)
                if gone:
                    peer.close()
                started = time.monotonic()
                self.assertIs(stream_closed(raw, 0.5), expected)
                if gone:
                    self.assertLess(time.monotonic() - started, 0.5, "the close was not seen within the wait")

    def test_a_look_takes_no_byte_out_of_the_stream(self):
        """The peek leaves what the client sent for the reader that follows: a stream that has data is not closed.
        The look still takes its whole time, or the loop of the stream would spin on the unread byte."""
        raw, peer = socket.socketpair()
        self.addCleanup(raw.close)
        self.addCleanup(peer.close)
        peer.sendall(b"x")
        started = time.monotonic()
        self.assertFalse(stream_closed(raw, 0.05))
        self.assertGreaterEqual(time.monotonic() - started, 0.04, "an unread byte ended the wait")
        self.assertEqual(raw.recv(1), b"x")

    def test_a_socket_with_no_number_sleeps(self):
        """A stand-in with no `.fileno()` has nothing to look at: the wait is a plain sleep and the answer is no."""
        stand_in = SimpleNamespace()
        started = time.monotonic()
        self.assertFalse(stream_closed(stand_in, 0.05))
        self.assertGreaterEqual(time.monotonic() - started, 0.04)

    def test_a_closed_socket_is_already_gone(self):
        """A socket whose descriptor is already closed (-1) returns True without raising ValueError."""
        raw, peer = socket.socketpair()
        peer.close()
        raw.close()
        self.assertTrue(stream_closed(raw, 0.5))


class TlsStreamCloseTests(unittest.TestCase):
    """Six rapid cycles over TLS. The look at an `ssl.SSLSocket` cannot peek, so it takes one byte with a zero
    timeout and puts the old one back. The certificate is made now by the system openssl and never committed."""

    @classmethod
    def setUpClass(cls):
        if not shutil.which("openssl"):
            raise unittest.SkipTest("the system openssl makes the temporary certificate")
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        certificate, key = Path(cls.folder.name) / "cert.pem", Path(cls.folder.name) / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(certificate), "-subj", "/CN=localhost"],
                       check=True, capture_output=True)
        cls.server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server_context.load_cert_chain(certificate, key)
        # Tickets are off, as in `test_remote_pins`: a TLS 1.3 server would otherwise send a session ticket record
        # after the handshake, the client never reads it, and the client's close would then reset the connection
        # instead of ending it with a clean EOF.
        cls.server_context.options |= ssl.OP_NO_TICKET
        cls.client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        cls.client_context.check_hostname = False
        cls.client_context.verify_mode = ssl.CERT_NONE

    def pair(self):
        """One handshaked pair over a socketpair, and the server side is the one a stream looks at. A handshake needs
        both ends at once, so the client end runs on a thread of its own; neither wrap does the handshake itself, as
        `parlor_room/remote/listener.py` does it."""
        server_raw, client_raw = socket.socketpair()
        server_side = self.server_context.wrap_socket(server_raw, server_side=True, do_handshake_on_connect=False)
        client_side = self.client_context.wrap_socket(client_raw, do_handshake_on_connect=False)
        self.addCleanup(self.quiet_close, server_side)
        self.addCleanup(self.quiet_close, client_side)
        ended = threading.Event()

        def handshake():
            try:
                client_side.do_handshake()
            finally:
                ended.set()

        threading.Thread(target=handshake, daemon=True).start()
        # A timeout of its own, so that a handshake that cannot finish ends the test instead of hanging it.
        server_side.settimeout(5)
        server_side.do_handshake()
        self.assertTrue(ended.wait(5), "the TLS handshake did not finish")
        return server_side, client_side

    @staticmethod
    def quiet_close(connection):
        """A close that fails no test: the peer may already be gone, and the socket may be shut down."""
        try:
            connection.close()
        except OSError:
            pass

    def test_six_rapid_cycles_notice_a_close(self):
        for number in range(6):
            with self.subTest(cycle=number):
                server_side, client_side = self.pair()
                started = time.monotonic()
                self.assertFalse(stream_closed(server_side, 0.05), "an open TLS stream is not closed")
                self.assertGreaterEqual(time.monotonic() - started, 0.04, "an open TLS look did not wait")
                # The client goes away the way a browser that drops an EventSource does, without waiting for an
                # answer. The short timeout keeps a TLS shutdown from waiting for one the stream never reads.
                client_side.settimeout(1)
                self.quiet_close(client_side)
                self.assertTrue(stream_closed(server_side, 0.5), "the close of a TLS stream is not seen")


if __name__ == "__main__":
    unittest.main()
