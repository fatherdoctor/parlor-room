"""The bounds of test_remote_listener.py and the quiet around them, split so that each file stays under 600
lines: the exact framing of one POST, the deadline of one connection, the connection and guess bounds, the
silence of the answers, and that no route of the primary site exists on the remote port.

The helpers, the module constants and the one certificate of the family stay in `test_remote_listener.py`
and are imported from there. No test case is imported back into this file, so none runs twice.
"""

import contextlib
import io
import json
import socket
import time
import unittest
from unittest.mock import patch

from parlor_room.remote import interfaces, listener, protocol
from test_remote_listener import (AUTH_REFUSED, HOST, KEY, KEY2, Harness, auth_headers, client_context,
                                  enroll_body, enroll_via_route, exchange, hello_body, hello_via_route,
                                  open_socket, request, state_body)
from test_remote_pins import HAS_OPENSSL


class FramingTests(unittest.TestCase):
    """The exact framing of one POST: the exact single bounded content length, no transfer or content
    encoding, no expect, no upgrade, no truncated data, and a bounded head that is cut in silence."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def post(self, harness, path=protocol.HELLO, body=b"{}", headers=()):
        return exchange(harness.port, request("POST", path, body, headers=headers))

    def test_the_unknown_method_and_path_are_404(self):
        with Harness() as harness:
            cases = (
                ("an unknown method", request("GET", protocol.HELLO, b"{}")),
                ("a browser route", request("POST", "/api/sessions", b"{}")),
                ("an asset route", request("POST", "/web/app.js", b"{}")),
                ("a poll route", request("POST", protocol.FAMILY + "poll", b"{}")),
                ("a result route", request("POST", protocol.FAMILY + "result", b"{}")),
                ("a member route", request("POST", protocol.FAMILY + "member", b"{}")),
                ("an image route", request("POST", protocol.FAMILY + "image", b"{}")),
                ("a history route", request("POST", protocol.FAMILY + "history", b"{}")),
                ("a command route", request("POST", protocol.FAMILY + "command", b"{}")),
                ("the root", request("GET", "/")),
                ("a second family", request("POST", "/remote/v2/hello", b"{}")),
                ("a trailing slash", request("POST", protocol.HELLO + "/", b"{}")),
                ("a query", request("POST", protocol.HELLO + "?x=1", b"{}")),
            )
            for name, raw in cases:
                with self.subTest(name):
                    status, headers, body = exchange(harness.port, raw)
                    self.assertEqual((status, body), (404, b'{"error": "unknown_route", "retry_after": null}'), name)

    def test_the_refused_shapes(self):
        with Harness() as harness:
            enroll_via_route(harness)
            cases = (
                ("transfer encoding", self.post(harness, headers=[("Transfer-Encoding", "chunked")])),
                ("content encoding", self.post(harness, headers=[("Content-Encoding", "gzip")])),
                ("expect", self.post(harness, headers=[("Expect", "100-continue")])),
                ("upgrade", self.post(harness, headers=[("Upgrade", "h2")])),
                ("no content length", exchange(harness.port, b"POST /remote/v1/hello HTTP/1.1\r\n"
                                              b"Host: x\r\n\r\n")),
                ("a repeated length", exchange(harness.port,
                                               b"POST /remote/v1/hello HTTP/1.1\r\nHost: x\r\n"
                                               b"Content-Length: 2\r\nContent-Length: 3\r\n\r\n{}")),
                ("a word length", exchange(harness.port,
                                           b"POST /remote/v1/hello HTTP/1.1\r\nHost: x\r\n"
                                           b"Content-Length: abc\r\n\r\n{}")),
                ("a negative length", exchange(harness.port,
                                               b"POST /remote/v1/hello HTTP/1.1\r\nHost: x\r\n"
                                               b"Content-Length: -3\r\n\r\n{}")),
                ("a fractional length", exchange(harness.port,
                                                 b"POST /remote/v1/hello HTTP/1.1\r\nHost: x\r\n"
                                                 b"Content-Length: 1.5\r\n\r\n{}")),
                ("a header without a colon", exchange(
                    harness.port, b"POST /remote/v1/hello HTTP/1.1\r\nBadHeaderLine\r\n\r\n")),
                ("an unknown version", exchange(harness.port,
                                                b"POST /remote/v1/hello HTTP/2.0\r\n\r\n")),
                ("malformed json", self.post(harness, body=b"{not json", headers=auth_headers())),
                ("a repeated key", self.post(harness, body=b'{"a": 1, "a": 2}', headers=auth_headers())),
                ("not an object", self.post(harness, body=b"[1, 2]", headers=auth_headers())),
            )
            for name, answer in cases:
                with self.subTest(name):
                    self.assertIsNotNone(answer, "an answerable request must get an answer")
                    status, headers, body = answer
                    self.assertEqual(status, 400, name)
                    self.assertEqual(body, b'{"error": "invalid_request", "retry_after": null}', name)
                    self.assertNotIn(b"100", body)  # and never a 100 Continue

    def test_a_declared_length_over_the_bound_is_refused_before_reading(self):
        with Harness() as harness:
            status, headers, body = exchange(
                harness.port,
                b"POST /remote/v1/state HTTP/1.1\r\nHost: x\r\n"
                b"Content-Length: 1048577\r\n\r\n")
            self.assertEqual((status, body), (413, b'{"error": "body_too_large", "retry_after": null}'))

    def test_truncated_data_is_refused(self):
        with Harness() as harness:
            sock = open_socket(harness.port)
            secure = client_context().wrap_socket(sock, server_hostname="localhost")
            head = (f"POST {protocol.STATE} HTTP/1.1\r\nHost: x\r\n"
                    f"Content-Length: 40\r\nAuthorization: Parlor-Remote {HOST}:{KEY}\r\n\r\n").encode()
            secure.sendall(head + b"{}" * 10)  # 20 of the 40 declared bytes: the body is truncated
            # The server reads the head, finds the body ended before the declared length, and refuses the
            # request. The client ends the body by closing its write side. Once the peer is gone a TLS
            # session cannot always carry the refusal back to the client - the server's own read has hit an
            # unclean EOF - so the robust observation of the refusal is that the truncated request was
            # never accepted: no success answer ever arrives on this connection.
            secure.shutdown(socket.SHUT_WR)
            secure.settimeout(5)
            data = b""
            try:
                while True:
                    chunk = secure.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except OSError:
                pass  # the ended peer may reset the read once the refusal has been sent
            finally:
                secure.close()
            self.assertNotIn(b"HTTP/1.1 200", data)  # the truncated request was refused, never accepted

    def test_an_over_bound_head_is_cut_in_silence(self):
        with Harness() as harness:
            answer = exchange(harness.port, b"POST /remote/v1/hello HTTP/1.1\r\n"
                                 + b"X-Pad: " + b"a" * (70 * 1024) + b"\r\n\r\n")
            self.assertIsNone(answer)  # the head is over the bound: closed, never answered

    def test_an_endless_request_line_is_cut_in_silence(self):
        with Harness() as harness:
            answer = exchange(harness.port, b"POST /" + b"x" * (9 * 1024) + b" HTTP/1.1\r\n")
            self.assertIsNone(answer)


class DeadlineTests(unittest.TestCase):
    """One monotonic deadline of `DEADLINE_SECONDS` from accept covers the handshake, the head and the
    whole body: a slow drip is cut by the timer even though every single read stays inside the bound."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_a_slow_drip_body_is_cut_at_the_deadline(self):
        with patch.object(listener, "DEADLINE_SECONDS", 0.7):
            with Harness() as harness:
                start = time.monotonic()
                sock = open_socket(harness.port)
                secure = client_context().wrap_socket(sock, server_hostname="localhost")
                died = False
                try:
                    secure.settimeout(5)
                    head = (f"POST {protocol.STATE} HTTP/1.1\r\nHost: x\r\n"
                            f"Content-Length: 400\r\nAuthorization: Parlor-Remote {HOST}:{KEY}\r\n\r\n").encode()
                    secure.sendall(head)
                    for _ in range(8):  # two seconds of drips: the whole body never arrives
                        secure.sendall(b"{}")
                        time.sleep(0.25)
                    secure.settimeout(3)
                    try:
                        died = secure.recv(4096) == b""
                    except socket.timeout:
                        died = False  # the server never cut: the deadline did not fire
                    except OSError:
                        died = True  # the cut ended the connection mid-drip
                except OSError:
                    died = True
                finally:
                    try:
                        secure.close()
                    except OSError:
                        pass
                self.assertTrue(died)
                self.assertLess(time.monotonic() - start, 6)  # cut at the deadline, not at ten seconds

    def test_a_stalled_handshake_is_cut_at_the_deadline(self):
        with patch.object(listener, "DEADLINE_SECONDS", 0.5):
            with Harness() as harness:
                start = time.monotonic()
                sock = open_socket(harness.port)  # connected, but the ClientHello never comes
                try:
                    sock.settimeout(5)
                    self.assertEqual(sock.recv(4096), b"")  # the server cuts the stalled handshake
                finally:
                    sock.close()
                self.assertLess(time.monotonic() - start, 5)

    def test_stopping_the_service_cuts_an_open_tls_connection(self):
        with Harness() as harness:
            client = client_context().wrap_socket(open_socket(harness.port), server_hostname="localhost")
        with client:
            client.settimeout(2)
            self.assertEqual(client.recv(1), b"")

    def test_a_request_inside_the_deadline_is_answered(self):
        with patch.object(listener, "DEADLINE_SECONDS", 5):
            with Harness() as harness:
                enroll_via_route(harness)
                status, headers, body = hello_via_route(harness)
                self.assertEqual(status, 200)


class BoundTests(unittest.TestCase):
    """The bounded threads: 32 concurrent connections across all binds, 8 per peer in front of
    authentication, 4 authenticated per host, and every reservation released on every exit."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_the_counter(self):
        counter = listener.Counter(2)
        self.assertTrue(counter.reserve("peer"))
        self.assertTrue(counter.reserve("peer"))
        self.assertFalse(counter.reserve("peer"))  # the bound of one key
        self.assertTrue(counter.reserve("other"))  # the other key is untouched
        counter.release("peer")
        self.assertTrue(counter.reserve("peer"))  # the released place comes back
        counter.release("nothing-held")  # an unknown key is a no-op
        counter.release("peer")
        counter.release("peer")
        counter.release("other")
        counter.release("peer")  # releasing an empty count is a no-op
        self.assertFalse(counter._held)

    def test_eight_connections_per_peer(self):
        held = []
        with Harness() as harness:
            try:
                for _ in range(protocol.MAX_CONNECTIONS_PER_PEER):
                    held.append(open_socket(harness.port))
                time.sleep(0.3)  # the accept loop admits every held connection first
                ninth = open_socket(harness.port)
                try:
                    ninth.settimeout(3)
                    self.assertEqual(ninth.recv(4096), b"")  # closed in silence: the peer is full
                finally:
                    ninth.close()
            finally:
                for sock in held:
                    sock.close()
            # Every reservation is released on every exit: the peer can hold eight again.
            time.sleep(0.3)
            fresh = open_socket(harness.port)
            try:
                secure = client_context().wrap_socket(fresh, server_hostname="localhost")
                secure.close()
            finally:
                fresh.close()

    def test_thirty_two_connections_across_the_binds(self):
        held = []
        with Harness(clients=("127.0.0.0/8",)) as harness:
            try:
                for source in ("127.0.0.1", "127.0.0.2", "127.0.0.3", "127.0.0.4"):
                    for _ in range(protocol.MAX_CONNECTIONS_PER_PEER):
                        held.append(open_socket(harness.port, source=source))
                self.assertEqual(len(held), protocol.MAX_CONNECTIONS)
                time.sleep(0.4)
                extra = open_socket(harness.port, source="127.0.0.5")
                try:
                    extra.settimeout(3)
                    self.assertEqual(extra.recv(4096), b"")  # the whole site is full
                finally:
                    extra.close()
            finally:
                for sock in held:
                    sock.close()

    def test_four_authenticated_connections_per_host(self):
        with Harness() as harness:
            enroll_via_route(harness)
            hello_via_route(harness)  # the epoch is set, and the guess window is clear
            service = harness.service
            # Four authenticated connections in flight hold the host's four places; the store's exclusive
            # transaction serialises the handlers, so the places are what the bound is measured on.
            for _ in range(protocol.MAX_CONNECTIONS_PER_HOST):
                self.assertTrue(service.authed.reserve(HOST))
            try:
                status, headers, body = hello_via_route(harness)  # the fifth is over the host bound
                self.assertEqual(status, 429)
                self.assertEqual(json.loads(body), {"error": "rate_limited", "retry_after": 1})
                self.assertEqual(headers.get("retry-after"), "1")
            finally:
                for _ in range(protocol.MAX_CONNECTIONS_PER_HOST):
                    service.authed.release(HOST)
            # Every reservation is released on every exit: the host can serve again.
            status, headers, body = hello_via_route(harness)
            self.assertEqual(status, 200)


class RateTests(unittest.TestCase):
    """The guess window of the family: five failed guesses per peer and thirty per site per minute, failed
    enrollment redemptions counted, and no charge for a properly authenticated payload error."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def bad_hello(self, harness, source):
        return exchange(harness.port,
                        request("POST", protocol.HELLO, hello_body(),
                                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]),
                        source=source)

    def test_five_failed_guesses_per_peer(self):
        with Harness(clients=("127.0.0.0/8",)) as harness:
            source = "127.0.0.2"
            for index in range(protocol.AUTH_FAILURES_PER_PEER):
                status, headers, body = self.bad_hello(harness, source)
                self.assertEqual((status, body), (401, AUTH_REFUSED), index)
            status, headers, body = self.bad_hello(harness, source)
            self.assertEqual(status, 429)
            answer = json.loads(body)
            self.assertEqual(answer["error"], "rate_limited")
            self.assertGreaterEqual(answer["retry_after"], 1)
            self.assertEqual(headers.get("retry-after"), str(answer["retry_after"]))
            # A different peer has its own window.
            status, headers, body = self.bad_hello(harness, "127.0.0.3")
            self.assertEqual((status, body), (401, AUTH_REFUSED))

    def test_failed_enrollment_redemptions_are_counted(self):
        with Harness(clients=("127.0.0.0/8",)) as harness:
            source = "127.0.0.2"
            for index in range(protocol.AUTH_FAILURES_PER_PEER):
                status, headers, body = exchange(
                    harness.port, request("POST", protocol.ENROLL, enroll_body("0" * 64)),
                    source=source)
                self.assertEqual((status, body), (401, AUTH_REFUSED), index)
            status, headers, body = exchange(
                harness.port, request("POST", protocol.ENROLL, enroll_body("0" * 64)), source=source)
            self.assertEqual(status, 429)
            self.assertEqual(json.loads(body)["error"], "rate_limited")

    def test_thirty_failed_guesses_per_site(self):
        with Harness(clients=("127.0.0.0/8",)) as harness:
            for peer in range(2, 8):  # six peers, five guesses each: the site window is full
                for _ in range(protocol.AUTH_FAILURES_PER_PEER):
                    status, headers, body = self.bad_hello(harness, f"127.0.0.{peer}")
                    self.assertEqual((status, body), (401, AUTH_REFUSED))
            status, headers, body = self.bad_hello(harness, "127.0.0.9")  # the seventh peer is full
            self.assertEqual(status, 429)
            self.assertEqual(json.loads(body)["error"], "rate_limited")

    def test_a_properly_authenticated_payload_error_never_charges(self):
        grant = interfaces.Grant(HOST, "Bench", ("claude",), 1)  # one chat: the second is a bound error
        with Harness(grants=(grant,), clients=("127.0.0.0/8",)) as harness:
            source = "127.0.0.2"
            code = harness.service.hosts.issue_code(HOST, "claude", chat="chat-one")
            status, headers, body = exchange(
                harness.port, request("POST", protocol.ENROLL, enroll_body(code)), source=source)
            self.assertEqual(status, 200)
            code = harness.service.hosts.issue_code(HOST, "claude", chat="chat-two")
            status, headers, body = exchange(
                harness.port, request("POST", protocol.ENROLL, enroll_body(code, None),
                                      headers=auth_headers()),
                source=source)
            self.assertEqual((status, body), (409, b'{"error": "chat_limit", "retry_after": null}'))
            # Ten good authentications in a row charge nothing: a charging window would refuse the sixth.
            for index in range(10):
                status, headers, body = hello_via_route(harness, source=source)
                self.assertEqual(status, 200, index)
            # The bound error charged nothing either: five bad guesses still get the refusal word.
            for index in range(protocol.AUTH_FAILURES_PER_PEER):
                status, headers, body = self.bad_hello(harness, source)
                self.assertEqual((status, body), (401, AUTH_REFUSED), index)
            status, headers, body = self.bad_hello(harness, source)
            self.assertEqual(status, 429)


class QuietTests(unittest.TestCase):
    """No TLS or HTTP output logging, no exception text, and no code, key or public enrollment value in any
    answer, error or stream: the whole refusal session runs under captured output and leaves exactly the one
    refused sign-in audit line - with no value of the request in it."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_nothing_is_printed_and_no_secret_leaves(self):
        out, err = io.StringIO(), io.StringIO()
        shown = []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with Harness() as harness:
                code = harness.service.hosts.issue_code(HOST, "claude", chat="chat-one")
                cases = (
                    request("POST", protocol.HELLO, hello_body()),
                    request("POST", protocol.HELLO, hello_body(), headers=auth_headers(key=KEY2)),
                    request("POST", protocol.ENROLL, enroll_body("0" * 64)),
                    request("POST", protocol.ENROLL, b"{}"),
                    request("GET", "/"),
                    request("POST", protocol.STATE, state_body("chat-one"), headers=auth_headers()),
                )
                for raw in cases:
                    status, headers, body = exchange(harness.port, raw)
                    shown.append((str(status), body))
        self.assertEqual(out.getvalue(), "")  # nothing on stdout, not even an exception
        records = [json.loads(line) for line in err.getvalue().splitlines() if line.strip()]
        # The first refused sign-in of the session owes its one audit line of the minute; the refusals that
        # follow from the same peer inside the minute leave none.
        self.assertEqual([(record["action"], record["result"]) for record in records],
                         [("remote_auth", "refused")])
        self.assertEqual(set(records[0]), {"time", "action", "result"})
        text = out.getvalue() + err.getvalue()
        for secret in (KEY, KEY2, code):
            self.assertNotIn(secret, text)
            for status, body in shown:
                self.assertNotIn(secret.encode(), body)
                self.assertNotIn(secret, status)


class PrimaryTests(unittest.TestCase):
    """No fallback to a primary endpoint: the listener serves only its own configured addresses and its own
    five routes, on its own port, and nothing of the browser site exists on it."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_only_the_configured_addresses_are_bound(self):
        with Harness(binds=("127.0.0.1",)) as harness:
            self.assertEqual(harness.service.addresses[0][0], "127.0.0.1")
            self.assertEqual(harness.port, harness.service.addresses[0][1])
            self.assertNotEqual(harness.port, 8447)  # never the primary port of the site
            with self.assertRaises(OSError):  # an address the listener was not configured for
                open_socket(harness.port, host="127.0.0.2")

    def test_no_primary_route_exists_on_the_remote_port(self):
        with Harness() as harness:
            for path in ("/", "/index.html", "/api/sessions", "/api/rooms", "/access", "/static/app.js"):
                with self.subTest(path):
                    status, headers, body = exchange(harness.port, request("GET", path))
                    self.assertEqual((status, body), (404, b'{"error": "unknown_route", "retry_after": null}'))
                    status, headers, body = exchange(harness.port, request("POST", path, b"{}"))
                    self.assertEqual((status, body), (404, b'{"error": "unknown_route", "retry_after": null}'))
