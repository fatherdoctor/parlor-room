"""The bounded remote listener: real TLS on ephemeral loopback, the five routes and their refusals, the
admission order, the connection bounds, the deadline cut and the silent close. One table per promise, with
the like cases together.

The certificate is generated at test time with the system `openssl` through the fixture helper of
`test_remote_pins` into a temporary private folder and is never committed; every state file is a fresh one
in its own temporary private folder. Every secret - the keys and the enrollment codes - is synthetic,
captured here and never printed: each refusal asserts that the code, the key and the values of the request
never reach an answer or an error, and the only thing a refusal leaves on the output is the one audit line
of the family its peer owes for the minute - carrying the host ID only when the header named one. Every
socket is a loopback ephemeral one and no test reaches a live session, another target or a primary listener.
"""

import atexit
import contextlib
import io
import ipaddress
import json
import os
import shutil
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.remote import hub as hub_module
from parlor_room.remote import interfaces, listener, pins, protocol
from parlor_room.remote.config import RemoteConfig
from parlor_room.remote.hosts import Conflict, Hosts, Untrusted
from parlor_room.remote.hub import Hub
from parlor_room.version import version
from test_remote_pins import HAS_OPENSSL, make_cert


HOST = "h000000000001"
HOST2 = "h000000000002"
GRANT = interfaces.Grant(HOST, "Bench", ("claude", "codex"), 4)
GRANT2 = interfaces.Grant(HOST2, "Lab", ("claude",), 2)
KEY = "a" * 64  # 64 lower-case hex digits, as a key: a secret, captured here and never printed
KEY2 = "b" * 64
EPOCH = "a" * 32
OTHER_EPOCH = "b" * 32
RELEASE = "0.3.0-beta.1"
SPAN = {"low": 1, "high": 1}
SNAPSHOT = {"status": "idle", "events": [{"id": "event-1", "kind": "message", "role": "agent",
                                          "text": "hi"}]}
AUTH_REFUSED = b'{"error": "remote_auth_refused", "retry_after": null}'


class AcceptRecoveryTest(unittest.TestCase):
    def test_temporary_accept_error_does_not_stop_listener(self):
        stopped = threading.Event()
        service = SimpleNamespace(_stopped=stopped)
        client = object()

        class Socket:
            calls = 0

            def accept(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError("temporary resource shortage")
                return client, ("127.0.0.1", 1234)

        sock = Socket()
        with patch.object(listener, "_admit", side_effect=lambda *args: stopped.set()) as admit:
            listener._accept(service, sock)
        self.assertEqual(sock.calls, 2)
        admit.assert_called_once_with(service, client, "127.0.0.1")

_CERTIFICATE = None


def make_certificate():
    """The one self-signed certificate and key of the module, made once by the fixture helper of
    `test_remote_pins` and removed with the process. The name avoids any parameter shadowing it."""
    global _CERTIFICATE
    if _CERTIFICATE is None:
        folder = tempfile.mkdtemp(prefix="remote-listener-certs-")
        os.chmod(folder, 0o700)
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        cert, key = make_cert(folder)
        _CERTIFICATE = (str(cert), str(key))
    return _CERTIFICATE


def settings_for(folder, *, binds=("127.0.0.1",), clients=("127.0.0.1/32",), port=0, grants=(GRANT,),
                 certificate=None, private_key=None, next_certificate=None):
    """The settings the serve path would carry: the checked remote record and the inert service seam."""
    cert, key = make_certificate()
    return SimpleNamespace(
        remote_runtime=RemoteConfig(
            binds=tuple(ipaddress.ip_address(item) for item in binds), port=port,
            clients=tuple(ipaddress.ip_network(item) for item in clients),
            certificate=certificate if certificate is not None else cert,
            private_key=private_key if private_key is not None else key,
            next_certificate=next_certificate,
            state_file=str(Path(folder) / "state.json"), grants=grants),
        remote_service=None)


class Harness:
    """One running listener: a fresh private state folder, the module certificate, and the real
    `listener.running` context manager. `with_next` stages a copy of the certificate as the next one."""

    def __init__(self, *, binds=("127.0.0.1",), clients=("127.0.0.1/32",), port=0, grants=(GRANT,),
                 with_next=False, settings=None):
        self.folder = tempfile.TemporaryDirectory(prefix="remote-listener-")
        os.chmod(self.folder.name, 0o700)
        self.next_path = None
        if with_next:
            self.next_path = str(Path(self.folder.name) / "next.pem")
            shutil.copyfile(make_certificate()[0], self.next_path)
        self.settings = settings if settings is not None else settings_for(
            self.folder.name, binds=binds, clients=clients, port=port, grants=grants,
            next_certificate=self.next_path)

    def __enter__(self):
        self.context = listener.running(self.settings)
        try:
            self.service = self.context.__enter__()
        except BaseException:
            self.folder.cleanup()
            raise
        self.port = self.service.addresses[0][1]
        return self

    def __exit__(self, exc_type=None, exc_value=None, exc_tb=None):
        # Callable with no arguments (addCleanup) or with the three `with` arguments.
        try:
            return self.context.__exit__(exc_type, exc_value, exc_tb)
        finally:
            self.folder.cleanup()


def client_context(low=ssl.TLSVersion.TLSv1_3, high=ssl.TLSVersion.TLSv1_3):
    """A client context for the tests: TLS 1.3 only. The family's trust is the leaf pin, not a CA, a name
    or a time, so this client consults none of them."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = low
    context.maximum_version = high
    return context


def open_socket(port, source=None, host="127.0.0.1", timeout=10):
    sock = socket.socket()
    try:
        sock.settimeout(timeout)
        if source is not None:
            sock.bind((source, 0))
        sock.connect((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def exchange(port, raw, source=None, context=None, host="127.0.0.1"):
    """One raw request on a fresh TLS connection: `(status, headers, body)`, or None when the server
    closed without answering (a refusal in silence)."""
    sock = open_socket(port, source, host)
    try:
        secure = (context if context is not None else client_context()).wrap_socket(sock,
                                                                                    server_hostname="localhost")
    except OSError:
        sock.close()
        raise
    secure.settimeout(10)
    try:
        try:
            secure.sendall(raw)
        except OSError:
            return None  # the server cut the connection while the request was still going out
        data = b""
        while True:
            chunk = secure.recv(65536)
            if not chunk:
                break
            data += chunk
    except OSError:
        return None
    finally:
        try:
            secure.close()
        except OSError:
            pass
    if not data:
        return None
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(b":")
        headers[name.decode("latin-1").strip().lower()] = value.decode("latin-1").strip()
    return status, headers, body


def request(method, path, body=b"", headers=(), version_line="HTTP/1.1"):
    """One raw request: the request line, a host, one content length of the body, then the extra headers."""
    lines = [f"{method} {path} {version_line}", "Host: 127.0.0.1", f"Content-Length: {len(body)}"]
    lines.extend(f"{name}: {value}" for name, value in headers)
    return "\r\n".join(lines).encode("ascii") + b"\r\n\r\n" + body


def auth_headers(host=HOST, key=KEY):
    return [("Authorization", f"Parlor-Remote {host}:{key}")]


def hello_body(**fields):
    body = {"protocol": dict(SPAN), "release": RELEASE, "epoch": EPOCH, "now": 1_700_000_000, "chats": []}
    body.update(fields)
    return json.dumps(body).encode("utf-8")


def enroll_body(code, key=KEY, **fields):
    body = {"code": code, "provider": "claude", "label": "Lab", "release": RELEASE, "protocol": dict(SPAN)}
    if key is not None:
        body["key"] = key
    body.update(fields)
    return json.dumps(body).encode("utf-8")


def state_body(chat, epoch=EPOCH, n=1, snapshot=None, **fields):
    body = {"chat": chat, "epoch": epoch, "n": n, "owner_alive": True,
            "snapshot": SNAPSHOT if snapshot is None else snapshot}
    body.update(fields)
    return json.dumps(body).encode("utf-8")


def enroll_via_route(harness, host=HOST, chat="chat-one", key=KEY, provider="claude", source=None):
    """Issue one code on the console side and redeem it through the real route. The code is a secret."""
    code = harness.service.hosts.issue_code(host, provider, chat=chat)
    status, headers, body = exchange(harness.port,
                                     request("POST", protocol.ENROLL, enroll_body(code, key)),
                                     source=source)
    return status, json.loads(body)


def hello_via_route(harness, source=None, **fields):
    return exchange(harness.port,
                    request("POST", protocol.HELLO, hello_body(**fields), headers=auth_headers()),
                    source=source)


def occupy(address):
    """One live listening socket on `address` at an ephemeral port, and that port."""
    sock = socket.socket()
    sock.bind((address, 0))
    sock.listen(1)
    return sock, sock.getsockname()[1]


class StartupTests(unittest.TestCase):
    """`running` for an absent runtime, the checked files and folder, and a reliable clearing of
    `settings.remote_service`; a failed bind leaves nothing behind."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="remote-listener-start-")
        self.addCleanup(self.folder.cleanup)
        os.chmod(self.folder.name, 0o700)

    def test_without_a_runtime_it_refuses_and_sets_no_service(self):
        settings = SimpleNamespace(remote_runtime=None)
        with self.assertRaises(ValueError):
            with listener.running(settings):
                pass
        self.assertIsNone(getattr(settings, "remote_service", None))

    def test_the_checked_files_and_folder(self):
        cert, key = make_certificate()
        for name, settings in (
                ("loose folder", self.settings_with("loose-folder", folder_mode=0o755)),
                ("loose key", self.settings_with("loose-key", key_mode=0o644)),
                ("loose certificate", self.settings_with("loose-certificate", certificate_mode=0o644)),
                ("symlinked key", self.settings_with("symlinked-key", symlink_key=key)),
                ("hard-linked key", self.settings_with("hard-linked-key", hardlink_key=True)),
                ("missing certificate", self.settings_with("missing-certificate",
                                                           certificate=str(Path(cert).parent / "nowhere.pem"))),
                ("missing next certificate", self.settings_with("missing-next-certificate",
                                                                next_certificate=str(Path(cert).parent / "nowhere.pem"))),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                with listener.running(settings):
                    pass
            self.assertIsNone(settings.remote_service)

    def settings_with(self, name, *, folder_mode=0o700, certificate_mode=0o600, key_mode=0o600,
                      certificate=None, private_key=None, next_certificate=None, symlink_key=None,
                      hardlink_key=False):
        """One staged state folder with copies of the module certificate and key, so each case fails for
        its own reason alone."""
        folder = tempfile.TemporaryDirectory(prefix=f"remote-listener-{name}-")
        self.addCleanup(folder.cleanup)
        os.chmod(folder.name, folder_mode)
        cert, key = make_certificate()
        staged_cert = str(Path(folder.name) / "cert.pem")
        staged_key = str(Path(folder.name) / "key.pem")
        shutil.copyfile(cert, staged_cert)
        shutil.copyfile(key, staged_key)
        os.chmod(staged_cert, certificate_mode)
        os.chmod(staged_key, key_mode)
        if symlink_key is not None:
            link = Path(folder.name) / "link.pem"
            os.symlink(symlink_key, link)
            private_key = str(link)
        if hardlink_key:
            # A second link to the key makes it a multi-link file, which the single-link check refuses.
            link = Path(folder.name) / "hardlink.pem"
            os.link(staged_key, link)
            private_key = str(link)
        return settings_for(folder.name, certificate=certificate or staged_cert,
                            private_key=private_key or staged_key, next_certificate=next_certificate)

    def test_a_taken_port_refuses_and_leaves_nothing(self):
        held, port = occupy("127.0.0.1")
        self.addCleanup(held.close)
        settings = settings_for(self.folder.name, port=port)
        with self.assertRaises(OSError):
            with listener.running(settings):
                pass
        self.assertIsNone(settings.remote_service)

    def test_a_partial_bind_closes_what_it_opened(self):
        held, port = occupy("127.0.0.2")
        self.addCleanup(held.close)
        settings = settings_for(self.folder.name, binds=("127.0.0.1", "127.0.0.2"), port=port,
                                clients=("127.0.0.0/8",))
        with self.assertRaises(OSError):
            with listener.running(settings):
                pass
        self.assertIsNone(settings.remote_service)
        with self.assertRaises(OSError):  # the first address was released with the rest
            open_socket(port)

    def test_it_sets_the_service_and_clears_it_reliably(self):
        with Harness(binds=("127.0.0.1", "127.0.0.2"), clients=("127.0.0.0/8",)) as harness:
            service = harness.settings.remote_service
            self.assertIsNotNone(service)
            self.assertIsInstance(service.hosts, Hosts)
            self.assertIsInstance(service.hub, Hub)
            self.assertEqual([host for host, _ in service.addresses], ["127.0.0.1", "127.0.0.2"])
            self.assertTrue(all(port > 0 for _, port in service.addresses))
            self.assertIsNone(service.next_pin)
        self.assertIsNone(harness.settings.remote_service)

    def test_a_missing_next_certificate_refuses_the_start(self):
        settings = settings_for(self.folder.name,
                                next_certificate=str(Path(self.folder.name) / "nowhere.pem"))
        with self.assertRaises(ValueError):
            with listener.running(settings):
                pass
        self.assertIsNone(settings.remote_service)


class TlsTests(unittest.TestCase):
    """Real TLS on the ephemeral loopback port: plain HTTP and the wrong TLS version are refused before any
    HTTP byte, and the numeric peer is checked inside the configured client nets, family included, before
    the handshake."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_plain_http_gets_no_answer(self):
        with (patch.object(listener, "_request") as route,
              patch.object(listener, "_HANDLERS") as handlers,
              Harness() as harness):
            with open_socket(harness.port, timeout=5) as sock:
                sock.sendall(b"POST /remote/v1/hello HTTP/1.1\r\nHost: x\r\n\r\n")
                deadline = time.monotonic() + 5
                data = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    self.assertGreater(remaining, 0, "plaintext connection did not close")
                    sock.settimeout(remaining)
                    try:
                        chunk = sock.recv(256)
                    except ConnectionResetError:
                        break
                    if not chunk:
                        break
                    data.extend(chunk)
                    self.assertLessEqual(len(data), 256, "oversized plaintext response")

        route.assert_not_called()
        self.assertEqual(handlers.mock_calls, [])
        self.assertNotIn(b"HTTP/", data)
        # TLS libraries can send a cleartext alert before closing. Each record
        # carries exactly the alert level and description, with no leftover bytes.
        self.assertRegex(bytes(data), rb"\A(?:\x15\x03[\x01-\x03]\x00\x02[\x01\x02][\x00-\xff])*\Z")

    def test_tls_12_is_refused(self):
        with Harness() as harness:
            context = client_context(ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_2)
            with self.assertRaises((ssl.SSLError, OSError)):
                exchange(harness.port, request("POST", protocol.HELLO, hello_body()), context=context)

    def test_a_peer_outside_the_client_nets_is_closed_before_tls(self):
        with Harness(clients=("127.0.0.1/32",)) as harness:
            sock = open_socket(harness.port, source="127.0.0.2")
            try:
                with self.assertRaises((ssl.SSLError, OSError)):
                    client_context().wrap_socket(sock, server_hostname="localhost")
            finally:
                try:
                    sock.close()
                except OSError:
                    pass

    def test_the_family_of_the_peer_and_the_nets(self):
        cases = (
            ("v4 peer in a v4 net", "127.0.0.1", ("127.0.0.1/32",), True),
            ("v4 peer outside the v4 net", "127.0.0.2", ("127.0.0.1/32",), False),
            ("v6 peer in a v4 net", "::1", ("127.0.0.1/32",), False),
            ("v4 peer in a v6 net", "127.0.0.1", ("::1/128",), False),
            ("mapped v4 peer in a v4 net", "::ffff:127.0.0.1", ("127.0.0.1/32",), True),
            ("v4 peer in a subnet", "127.0.0.2", ("127.0.0.0/24",), True),
            ("v4 peer outside a subnet", "127.0.1.2", ("127.0.0.0/24",), False),
            ("not an address", "localhost", ("127.0.0.1/32",), False),
        )
        for name, peer, nets, expected in cases:
            with self.subTest(name):
                networks = tuple(ipaddress.ip_network(item) for item in nets)
                self.assertEqual(listener._peer_allowed(peer, networks), expected)


class RouteTests(unittest.TestCase):
    """The five routes end to end on real TLS: enrollment, hello, state, rekey and leave, with the exact
    answers, the binding scopes, the epochs and the version negotiation."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_enroll_holds_the_exact_answer(self):
        with Harness() as harness:
            status, answer = enroll_via_route(harness)
            self.assertEqual(status, 200)
            self.assertEqual(set(answer), {"host", "revision", "chat", "protocol"})
            self.assertEqual((answer["host"], answer["revision"], answer["chat"]),
                             (HOST, 1, "chat-one"))

    def test_hello_answers_the_checked_surface(self):
        with Harness(with_next=True) as harness:
            enroll_via_route(harness)
            start = time.time()
            status, headers, body = hello_via_route(harness)
            end = time.time()
            answer = json.loads(body)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("connection"), "close")
            self.assertEqual(set(answer), {"protocol", "release", "now", "revision", "chats",
                                           "limits", "next_pin", "rekey"})
            self.assertEqual(answer["protocol"], 1)
            self.assertEqual(answer["release"], version())
            self.assertTrue(int(start) <= answer["now"] <= end + 1)  # the server reports a whole second
            self.assertEqual(answer["revision"], 1)
            self.assertEqual(answer["chats"], [])  # nothing claimed, nothing shown
            self.assertEqual(answer["limits"], listener.LIMITS)
            self.assertEqual(answer["next_pin"], pins.pem_pin(harness.next_path))
            self.assertFalse(answer["rekey"])
            for forbidden in ("send", "command", "open", "approve", "key", "code"):
                self.assertNotIn(forbidden, answer)

    def test_hello_shows_only_the_verified_claims(self):
        with Harness() as harness:
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST, "codex", chat="chat-two")
            status, headers, body = exchange(
                harness.port,
                request("POST", protocol.ENROLL, enroll_body(code, None, provider="codex"),
                        headers=auth_headers()))
            self.assertEqual(status, 200)
            status, headers, body = hello_via_route(
                harness, chats=[
                    {"id": "chat-one", "provider": "claude", "ready": True, "wake": False,
                     "owner_alive": True},
                    {"id": "chat-two", "provider": "codex", "ready": False, "wake": True,
                     "owner_alive": False}])
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["chats"],
                             [{"id": "chat-one", "provider": "claude"},
                              {"id": "chat-two", "provider": "codex"}])

    def test_an_unknown_claim_is_refused_and_never_echoed(self):
        with Harness() as harness:
            enroll_via_route(harness)
            cases = (
                ("unknown chat", {"id": "chat-nowhere", "provider": "claude", "ready": True,
                                  "wake": False, "owner_alive": True}),
                ("another provider", {"id": "chat-one", "provider": "codex", "ready": True,
                                      "wake": False, "owner_alive": True}),
            )
            for name, claim in cases:
                with self.subTest(name):
                    status, headers, body = hello_via_route(harness, chats=[claim])
                    self.assertEqual(status, 403)
                    self.assertEqual(body, b'{"error": "chat_not_bound", "retry_after": null}')
                    self.assertNotIn(b"chat-nowhere", body)

    def test_the_version_is_negotiated_and_426_when_it_cannot_be(self):
        with Harness() as harness:
            enroll_via_route(harness)
            status, headers, body = hello_via_route(harness, protocol={"low": 2, "high": 5})
            self.assertEqual((status, body), (426, b'{"error": "upgrade_required", "retry_after": null}'))
            # A span the shape itself refuses is the generic error, before any negotiation.
            status, headers, body = hello_via_route(harness, protocol={"low": 4, "high": 2})
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))
            status, headers, body = hello_via_route(harness, protocol={"low": 1, "high": 65535})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["protocol"], 1)

    def test_state_verifies_the_scope_and_the_epoch_and_holds_n(self):
        with Harness(grants=(GRANT, GRANT2)) as harness:  # HOST2 needs its own grant to issue a code
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST2, "claude", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)))
            self.assertEqual(hello_via_route(harness)[0], 200)  # the epoch is set
            cases = (
                ("a chat of another host", state_body("chat-two"), 403, "chat_not_bound"),
                ("an unbound chat", state_body("chat-nowhere"), 403, "chat_not_bound"),
                ("a stale epoch", state_body("chat-one", epoch=OTHER_EPOCH), 409, "stale_epoch"),
            )
            for name, body, expected, word in cases:
                with self.subTest(name):
                    status, headers, answer = exchange(
                        harness.port, request("POST", protocol.STATE, body, headers=auth_headers()))
                    self.assertEqual(status, expected)
                    self.assertEqual(json.loads(answer), {"error": word, "retry_after": None})
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one"), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A stale repeat answers with the held `n` and never replaces the snapshot.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", n=1), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A second update inside the second is rate limited with the seconds to wait.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", n=2), headers=auth_headers()))
            self.assertEqual(status, 429)
            answer = json.loads(body)
            self.assertEqual(answer["error"], "rate_limited")
            self.assertGreaterEqual(answer["retry_after"], 1)
            self.assertEqual(headers.get("retry-after"), str(answer["retry_after"]))

    def test_state_keeps_only_the_projection(self):
        rich = {"status": "idle", "phase": "busy", "send": True, "pending": [{"id": "ap-1"}],
                "delivery": "sent", "controls": {"active": True},
                "events": [{"id": "event-1", "kind": "message", "role": "agent", "text": "hi",
                            "pictures": [{"id": "fictional"}], "controls": {"stop": None}}]}
        with Harness() as harness:
            enroll_via_route(harness)
            hello_via_route(harness)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", snapshot=rich), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A phase outside the family is the generic shape error, and never a value of the body.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE,
                state_body("chat-one", n=5, snapshot={"status": "idle", "phase": "weird", "events": []}),
                headers=auth_headers()))
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))

    def test_rekey_stages_and_the_first_valid_request_promotes(self):
        with Harness() as harness:
            enroll_via_route(harness)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            self.assertEqual(status, 200)  # the staged key promotes on its first valid request
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(), headers=auth_headers(key=KEY)))
            self.assertEqual((status, body), (401, AUTH_REFUSED))  # the old key is dropped
            # A bad shape is the generic error and never a value of the body.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": "nope"}).encode(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))

    def test_leave_removes_the_exact_scoped_binding(self):
        with Harness() as harness:
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST, "codex", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL,
                                           enroll_body(code, None, provider="codex"),
                                           headers=auth_headers()))
            self.assertEqual(hello_via_route(harness)[0], 200)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.LEAVE, json.dumps({"chat": "chat-one"}).encode(), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            # Gone for good: the scope refuses it now, and the other chat is untouched.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one"), headers=auth_headers()))
            self.assertEqual((status, body), (403, b'{"error": "chat_not_bound", "retry_after": null}'))
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-two", n=1), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))

    def test_hello_rekey_flag_follows_the_key_age(self):
        with Harness() as harness:
            enroll_via_route(harness)
            state = Path(harness.settings.remote_runtime.state_file)
            record = json.loads(state.read_text())
            record["hosts"][HOST]["key_made"] -= 31 * 24 * 3600  # thirty-one days: the key is due
            state.write_text(json.dumps(record, separators=(",", ":")))
            status, headers, body = hello_via_route(harness)
            self.assertEqual((status, json.loads(body)["rekey"]), (200, True))

    def test_an_unexpected_store_fault_is_the_generic_bounded_error(self):
        with Harness() as harness:
            enroll_via_route(harness)
            # A corrupted or otherwise untrusted private store surfaces inside an authenticated handler as a
            # HostsError. The listener answers the one generic bounded error and never the fault text. The
            # rekey and leave handlers fold their own Conflict into the same word, and the outer clause folds
            # any other HostsError or OSError into it too.
            fault = "the state file is untrusted and cannot be read"
            with patch.object(Hosts, "stage_key", side_effect=Untrusted(fault)):
                status, headers, body = exchange(harness.port, request(
                    "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, body), (503, b'{"error": "console_busy", "retry_after": null}'))
            self.assertNotIn(fault.encode(), body)  # the fault text never leaves

    def test_a_handler_conflict_is_the_same_generic_bounded_error(self):
        with Harness() as harness:
            enroll_via_route(harness)
            # A race the request cannot fix surfaces as a store Conflict inside the handler; the answer is the
            # one generic bounded error, never the conflict text.
            with patch.object(Hosts, "stage_key", side_effect=Conflict("The host revision moved")):
                status, headers, body = exchange(harness.port, request(
                    "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, body), (503, b'{"error": "console_busy", "retry_after": null}'))


class AuditTests(unittest.TestCase):
    """The audit lines of the family: one for an accepted enrollment, one for a key change as it takes
    effect, one for a leave, and refused sign-ins at most one line a minute for one peer. Each record
    carries the host ID only, and never a value of the request."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def setUp(self):
        self.captured = io.StringIO()

    def records(self):
        return [json.loads(line) for line in self.captured.getvalue().splitlines() if line.strip()]

    def test_enroll_key_and_leave_each_leave_one_line_with_the_host_id(self):
        with Harness() as harness, contextlib.redirect_stderr(self.captured):
            enroll_via_route(harness)
            hello_via_route(harness)  # an ordinary hello under the current key is no change
            exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            # The staged key takes effect on its first valid request: that one request names the change.
            exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            # A later request under the same key is no second change.
            exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            exchange(harness.port, request(
                "POST", protocol.LEAVE, json.dumps({"chat": "chat-one"}).encode(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
        records = self.records()
        self.assertEqual([(record["action"], record["result"]) for record in records],
                         [("remote_enroll", "enrolled"), ("remote_key", "changed"), ("remote_leave", "left")])
        for record in records:
            self.assertEqual(set(record), {"time", "action", "result", "host_id"})
            self.assertEqual(record["host_id"], HOST)
        text = self.captured.getvalue()
        self.assertNotIn(KEY, text)
        self.assertNotIn(KEY2, text)

    def test_refused_sign_ins_are_one_line_a_minute_for_one_peer(self):
        with Harness(clients=("127.0.0.0/8",)) as harness, contextlib.redirect_stderr(self.captured):
            refused = request("POST", protocol.HELLO, hello_body(), headers=auth_headers(key=KEY2))
            for _ in range(3):  # three bad guesses from one peer: the one line stands
                exchange(harness.port, refused)
            exchange(harness.port, refused, source="127.0.0.2")  # another peer: its own line
            exchange(harness.port, request("POST", protocol.HELLO, hello_body(),
                                           headers=[("Authorization", "Bearer something")]),
                     source="127.0.0.3")  # a header without a family host ID: the line names no host
        records = self.records()
        self.assertEqual([(record["action"], record["result"]) for record in records],
                         [("remote_auth", "refused")] * 3)
        self.assertEqual([record.get("host_id") for record in records], [HOST, HOST, None])
        for record in records:
            self.assertTrue(set(record) <= {"time", "action", "result", "host_id"})
        text = self.captured.getvalue()
        self.assertNotIn(KEY, text)
        self.assertNotIn(KEY2, text)


class RefusalLogTests(unittest.TestCase):
    """The refused sign-in log on its own: one line a minute for one peer, and the peers stay bounded."""

    def test_the_minute_and_the_bound(self):
        moments = [1000.0]
        refusals = listener.Refusals(clock=lambda: moments[0])
        self.assertTrue(refusals.line("127.0.0.1"))
        self.assertFalse(refusals.line("127.0.0.1"))  # inside the minute
        self.assertFalse(refusals.line("::ffff:127.0.0.1"))  # the mapped form is the same peer
        self.assertTrue(refusals.line("::ffff:127.0.0.2"))  # and another peer owes its own line
        moments[0] += 59
        self.assertFalse(refusals.line("127.0.0.1"))
        moments[0] += 1  # exactly one minute later: the line is owed again
        self.assertTrue(refusals.line("127.0.0.1"))
        for number in range(listener.REFUSAL_PEERS):
            self.assertTrue(refusals.line(f"10.0.0.{number + 10}"))
        self.assertLessEqual(len(refusals._last), listener.REFUSAL_PEERS)


class StaleSnapshotTests(unittest.TestCase):
    """Snapshots of a host whose binding is no longer current are dropped before the count of held chats,
    after `host remove` at the command line too: the live listener reads the store on every state
    request, so a removal the hub was never told about leaves with the next one."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_a_state_request_drops_the_snapshots_the_store_no_longer_holds(self):
        with Harness(grants=(GRANT, GRANT2)) as harness:
            enroll_via_route(harness, chat="chat-one")
            hello_via_route(harness)
            exchange(harness.port, request("POST", protocol.STATE, state_body("chat-one"),
                                           headers=auth_headers()))
            service = harness.service
            held = service.hosts.binding("chat-one")
            self.assertTrue(service.hub.has_snapshot(held))
            # The command line removed the host: the store no longer holds its binding, and the hub was
            # never told. The next state request of another host reads the count after the drop.
            service.hosts.remove_host(HOST)
            issued = service.hosts.issue_code(HOST2, "claude", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(issued, KEY2)))
            headers = [("Authorization", f"Parlor-Remote {HOST2}:{KEY2}")]
            exchange(harness.port, request("POST", protocol.HELLO, hello_body(), headers=headers))
            exchange(harness.port, request("POST", protocol.STATE, state_body("chat-two"), headers=headers))
            self.assertFalse(service.hub.has_snapshot(held))


class LockTests(unittest.TestCase):
    """The shape of the store lock on one state request: authentication under the lock, the parse and the
    preparation of the snapshot outside it, and the binding check and the hub write under the lock taken
    again. Neither the store lock nor the hub lock is held for the preparation work."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_a_state_request_parses_and_prepares_outside_the_store_lock(self):
        with Harness() as harness:
            enroll_via_route(harness)
            hello_via_route(harness)
            service = harness.service
            depth = []
            real_transaction = Hosts.transaction

            @contextlib.contextmanager
            def traced_transaction(store):
                depth.append(True)
                try:
                    with real_transaction(store):
                        yield
                finally:
                    depth.pop()

            observed = []
            real_prepare = hub_module.prepare

            def traced_prepare(snapshot, **options):
                # No store transaction is open and the hub's lock is free: the work runs without either.
                self.assertFalse(depth)
                self.assertTrue(service.hub._lock.acquire(blocking=False))
                service.hub._lock.release()
                observed.append("prepare")
                return real_prepare(snapshot, **options)

            real_checked = listener._checked

            def traced_checked(target, raw):
                self.assertFalse(depth)  # the parse of the body runs outside the store lock too
                observed.append("parse")
                return real_checked(target, raw)

            with (patch.object(Hosts, "transaction", traced_transaction),
                  patch.object(hub_module, "prepare", traced_prepare),
                  patch.object(listener, "_checked", traced_checked),
                  patch.object(protocol, "project_snapshot", wraps=protocol.project_snapshot) as project):
                status, headers, body = exchange(
                    harness.port, request("POST", protocol.STATE, state_body("chat-one"),
                                          headers=auth_headers()))
            # The binding check and the write still land: the request is accepted under the lock taken again.
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            self.assertEqual(observed, ["parse", "prepare"])
            project.assert_called_once()

    def change_while_parsing(self, harness, route, raw, change):
        """One authenticated request whose body is parsed just before `change` runs, between the two locks."""
        real_checked = listener._checked

        def checked(target, data):
            body = real_checked(target, data)
            change()
            return body

        with patch.object(listener, "_checked", checked):
            return exchange(harness.port, request("POST", route, raw, headers=auth_headers()))

    def test_a_host_removed_between_the_locks_is_refused_and_leaves_no_contact(self):
        for route, raw in ((protocol.HELLO, hello_body()), (protocol.STATE, state_body("chat-one"))):
            with self.subTest(route), Harness() as harness:
                enroll_via_route(harness)
                hello_via_route(harness)
                service = harness.service

                def remove():
                    service.hosts.remove_host(HOST)
                    service.hub.drop(HOST)

                status, headers, body = self.change_while_parsing(harness, route, raw, remove)
                self.assertEqual((status, body), (401, AUTH_REFUSED))
                self.assertEqual(service.hub.contact(HOST, 1).state, "never_connected")

    def test_a_stop_between_the_locks_writes_nothing(self):
        with Harness() as harness:
            enroll_via_route(harness)
            service = harness.service
            raw = json.dumps({"chat": "chat-one"}).encode()
            answer = self.change_while_parsing(harness, protocol.LEAVE, raw, service._stopped.set)
            self.assertIsNone(answer)
            self.assertIsNotNone(service.hosts.binding("chat-one"))


class AuthTests(unittest.TestCase):
    """The one refusal word for every credential failure, and the admission order: peer, TLS, framing and
    full read, auth, version, binding. Each case gets its own peer so the guess windows stay apart."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def setUp(self):
        self.harness = Harness(clients=("127.0.0.0/8",), grants=(GRANT, GRANT2))
        self.harness.__enter__()
        self.addCleanup(self.harness.__exit__)
        self.source = 2

    def next_source(self):
        self.source += 1
        return f"127.0.0.{self.source}"

    def refused_hello(self, headers=(), **fields):
        return exchange(self.harness.port,
                        request("POST", protocol.HELLO, hello_body(**fields), headers=headers),
                        source=self.next_source())

    def enroll_refused(self, code, source=None):
        return exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
                        source=source if source is not None else self.next_source())

    def test_every_credential_failure_is_the_one_word(self):
        cases = (
            ("no header", self.refused_hello()),
            ("a repeated header", self.refused_hello(headers=auth_headers() * 2)),
            ("another scheme", self.refused_hello(headers=[("Authorization", f"Bearer {HOST}:{KEY}")])),
            ("no key", self.refused_hello(headers=[("Authorization", f"Parlor-Remote {HOST}")],
                                          )),
            ("a short host", self.refused_hello(headers=auth_headers(host="h1234"))),
            ("an upper-case key", self.refused_hello(headers=auth_headers(key=KEY.upper()))),
            ("a wrong key", self.refused_hello(headers=auth_headers(key=KEY2))),
            ("an unknown host", self.refused_hello(headers=auth_headers(host=HOST2))),
            ("an unknown code", self.enroll_refused("0" * 64)),
            ("an expired code", self.enroll_refused_expired()),
        )
        for name, (status, headers, body) in cases:
            with self.subTest(name):
                self.assertEqual(status, 401)
                self.assertEqual(body, AUTH_REFUSED)  # byte-identical, and never a value of the request
        # And the word is the same one the store-level failures use, without a single secret in it.
        for secret in (KEY, KEY2):
            self.assertNotIn(secret.encode(), AUTH_REFUSED)

    def enroll_refused_expired(self):
        harness = self.harness
        code = harness.service.hosts.issue_code(HOST, "claude", chat="chat-expired")
        state = Path(harness.settings.remote_runtime.state_file)
        record = json.loads(state.read_text())
        record["codes"][-1]["issued"], record["codes"][-1]["expires"] = 1, 2  # expired, still a valid record
        state.write_text(json.dumps(record, separators=(",", ":")))
        return exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
                        source=self.next_source())

    def test_a_revoked_host_is_refused_like_every_other_failure(self):
        harness = self.harness
        code = harness.service.hosts.issue_code(HOST2, "claude", chat="chat-two")
        exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)))
        harness.service.hosts.remove_host(HOST2)
        status, headers, body = exchange(
            harness.port, request("POST", protocol.HELLO, hello_body(),
                                  headers=[("Authorization", f"Parlor-Remote {HOST2}:{KEY2}")]),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))

    def test_the_order_is_framing_then_auth_then_version_then_binding(self):
        # Framing comes before auth: a transfer encoding with no header at all is the shape error.
        status, headers, body = exchange(
            self.harness.port,
            request("POST", protocol.HELLO, hello_body(), headers=[("Transfer-Encoding", "chunked")]),
            source=self.next_source())
        self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))
        # The full read comes before auth, but an unauthenticated caller cannot submit a payload.
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.HELLO, b"{not json"),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # Enroll the host so the version case below carries a real authentication.
        enroll_via_route(self.harness, source=self.next_source())
        # Auth comes before version: an unauthenticated hello with a bad span is the refusal word.
        status, headers, body = self.refused_hello(protocol={"low": 2, "high": 5})
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # Version comes before binding: an authenticated hello with a bad span is the upgrade.
        status, headers, body = hello_via_route(self.harness, protocol={"low": 2, "high": 5})
        self.assertEqual((status, body), (426, b'{"error": "upgrade_required", "retry_after": null}'))
        # Binding comes last: an authenticated hello with a good version and an unknown claim.
        status, headers, body = hello_via_route(
            self.harness, chats=[{"id": "chat-nowhere", "provider": "claude", "ready": True,
                                  "wake": False, "owner_alive": True}])
        self.assertEqual((status, body), (403, b'{"error": "chat_not_bound", "retry_after": null}'))

    def test_enroll_needs_no_header_only_for_its_own_key_or_replay(self):
        # A first enrollment with the key in the body needs no header.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-first")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
            source=self.next_source())
        self.assertEqual((status, json.loads(body)), (200, {"host": HOST, "revision": 1,
                                                            "chat": "chat-first", "protocol": 1}))
        # A second chat of the same host needs the exact header: without it the redemption is refused.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-second")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # With the exact header and no key in the body it lands.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-third")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, None),
                                       headers=auth_headers()),
            source=self.next_source())
        self.assertEqual((status, json.loads(body)["chat"]), (200, "chat-third"))
        # A lost initial response can be replayed with the matching key and no header: the exact binding
        # comes back rather than a refusal. A host of its own, so this first enrollment is truly a first.
        code = self.harness.service.hosts.issue_code(HOST2, "claude", chat="chat-replay")
        first = exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)),
                         source=self.next_source())
        self.assertEqual(first[0], 200)
        replay = exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)),
                          source=self.next_source())
        self.assertEqual((replay[0], json.loads(replay[2])),
                         (200, {"host": HOST2, "revision": 1, "chat": "chat-replay", "protocol": 1}))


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


if __name__ == "__main__":
    unittest.main()
