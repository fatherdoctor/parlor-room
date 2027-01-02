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

This file holds the helpers, the module constants and the certificate of the family, so that the other two
parts import them from here and each file stays under 600 lines: the routes end to end, the audit lines,
the refused sign-in log, the locks and the order of a refusal stand in `test_remote_listener_more.py`; the
framing, the deadline, the bounds, the guess windows, the silence and the primary routes stand in
`test_remote_listener_third.py`. No test case is imported back into a second file, so none runs twice.
"""

import atexit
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

from parlor_room.remote import interfaces, listener, protocol
from parlor_room.remote.config import RemoteConfig
from parlor_room.remote.hosts import Hosts
from parlor_room.remote.hub import Hub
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


if __name__ == "__main__":
    unittest.main()
