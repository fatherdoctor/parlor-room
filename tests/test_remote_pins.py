"""Certificate pinning: TLS 1.3 only with minimum and maximum both at it, the full leaf certificate's DER
SHA-256 pin compared before any HTTP byte is written, the private-destination rules, and the private key
check. One table per promise, with the like cases together.

The certificate is generated at test time with the system `openssl` into a temporary private folder and is
never committed; every socket is a loopback ephemeral one and a mock server, and the server side records
every byte it receives, so "no HTTP byte before the pin" is a real observation and not a comment.
"""

import base64
import hashlib
import http.client
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from parlor_room.remote import pins


HAS_OPENSSL = shutil.which("openssl") is not None
WRONG_PIN = hashlib.sha256(b"not the pinned certificate").hexdigest()


def make_cert(folder):
    """One temporary self-signed certificate and key, made now by the system openssl and never committed."""
    cert, key = Path(folder) / "cert.pem", Path(folder) / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)
    os.chmod(key, 0o600)
    os.chmod(cert, 0o600)
    return cert, key


def pem_der(path):
    """The DER bytes of the first certificate block of one PEM file, decoded by hand."""
    text = Path(path).read_text(encoding="utf-8")
    body = re.search(r"-----BEGIN CERTIFICATE-----\s*(.+?)-----END CERTIFICATE-----", text, re.S).group(1)
    return base64.b64decode(re.sub(r"\s+", "", body))


def serve(context, received):
    """One loopback mock TLS server: accept once, handshake, record every byte the peer sends (or None when
    the handshake itself failed), and close. Returns the port and the thread, so a test can wait for the end.

    Tickets are off: a TLS 1.3 server would otherwise send a session ticket record after the handshake, the
    client never reads it, and the client's close would then reset the connection instead of ending it with
    a clean EOF."""
    context.options |= ssl.OP_NO_TICKET
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def loop():
        try:
            raw, _ = listener.accept()
        except OSError:
            return
        finally:
            listener.close()
        try:
            secure = context.wrap_socket(raw, server_side=True)
        except (ssl.SSLError, OSError):
            received.append(None)
            try:
                raw.close()
            except OSError:
                pass
            return
        data = b""
        try:
            while True:
                chunk = secure.recv(4096)
                if not chunk:
                    break  # a clean EOF: the peer ended the connection
                data += chunk
        except OSError:
            pass  # the peer went away; every byte it delivered before that is already in `data`
        received.append(data)
        try:
            secure.close()
        except OSError:
            pass

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return listener.getsockname()[1], thread


class PinValueTests(unittest.TestCase):
    """`pin`, `pem_pin` and `pins_of`: the digest of the whole leaf DER, the PEM block decoded, and one or
    two validated pins and nothing else."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")
        cls.folder = tempfile.TemporaryDirectory(prefix="remote-pins-")
        cls.addClassCleanup(cls.folder.cleanup)
        os.chmod(cls.folder.name, 0o700)
        cls.cert, cls.key = make_cert(cls.folder.name)

    def test_pin_is_the_sha256_of_the_der(self):
        der = pem_der(self.cert)
        self.assertEqual(pins.pin(der), hashlib.sha256(der).hexdigest())
        self.assertRegex(pins.pin(der), r"^[0-9a-f]{64}$")

    def test_pem_pin_reads_the_block_and_refuses_the_rest(self):
        self.assertEqual(pins.pem_pin(str(self.cert)), pins.pin(pem_der(self.cert)))
        broken = Path(self.folder.name) / "broken.pem"
        broken.write_text("-----BEGIN CERTIFICATE-----\n!!!!not base64!!!!\n-----END CERTIFICATE-----\n",
                          encoding="utf-8")
        cases = (("missing", str(Path(self.folder.name) / "nowhere.pem")),
                 ("a key file", str(self.key)),
                 ("broken base64", str(broken)))
        for name, path in cases:
            with self.subTest(name), self.assertRaises(pins.PinsError):
                pins.pem_pin(path)

    def test_pin_takes_bytes_only(self):
        for bad in ("a" * 64, None, 3, "x"):
            with self.subTest(bad=bad), self.assertRaises(pins.PinsError):
                pins.pin(bad)

    def test_pins_of_one_table(self):
        good = pins.pem_pin(str(self.cert))
        for value in ((good,), (good, WRONG_PIN), (WRONG_PIN, good)):
            with self.subTest(value):
                self.assertEqual(pins.pins_of(value), tuple(value))
        for bad in ((), (good, good, good), (good.upper(),), (good[:-1],), (good + "0",), (None,), (3,),
                    (good, good)):
            with self.subTest(bad):
                with self.assertRaises(pins.PinsError):
                    pins.pins_of(bad)


class DestinationTests(unittest.TestCase):
    """The destination table: HTTPS, a private or loopback numeric address or `localhost`, a port from 1 to
    65535, and no userinfo, query, fragment or non-root path. A public destination is refused even with a
    good pin, and every refusal comes before any socket is opened."""

    userinfo = ":".join(("fixture", "example"))
    refusals = (
        ("not a url", "notaurl"),
        ("empty", ""),
        ("a name", "https://parlor-room.test:8443/"),
        ("http", "http://127.0.0.1:8443/"),
        ("userinfo", f"https://{userinfo}@127.0.0.1:8443/"),
        ("query", "https://127.0.0.1:8443/?x=1"),
        ("fragment", "https://127.0.0.1:8443/#frag"),
        ("non-root path", "https://127.0.0.1:8443/api"),
        ("public numeric", "https://[2001:db8::1]:8443/"),
        ("public v6", "https://[2001:db8::1]:8443/"),
        ("documentation v4", "https://0.0.0.0:8443/"),
        ("port zero", "https://127.0.0.1:0/"),
        ("port over the range", "https://127.0.0.1:65536/"),
        ("port a word", "https://127.0.0.1:https/"),
    )

    allowed = (
        ("https://127.0.0.1:8443/", ("127.0.0.1", 8443)),
        ("https://127.0.0.1:8443", ("127.0.0.1", 8443)),
        ("https://localhost:8443/", ("localhost", 8443)),
        ("https://127.0.0.2:1/", ("127.0.0.2", 1)),
        ("https://[::1]:8443/", ("::1", 8443)),
    )

    def test_the_refusals_come_before_any_socket(self):
        for name, url in self.refusals:
            with self.subTest(name), self.assertRaises(pins.PinsError) as raised:
                pins.connect(url, (WRONG_PIN,), 5)
            self.assertNotIn(WRONG_PIN, str(raised.exception))  # the safe message repeats no pin

    def test_the_allowed_destinations(self):
        for url, expected in self.allowed:
            with self.subTest(url):
                self.assertEqual(pins._destination(url), expected)

    def test_the_timeout_is_a_positive_number(self):
        for bad in (0, -1, True, "5"):
            with self.subTest(bad=bad), self.assertRaises(pins.PinsError):
                pins.connect("https://127.0.0.1:8443/", (WRONG_PIN,), bad)


class ConnectTests(unittest.TestCase):
    """The real loopback handshake: the pin is compared before any HTTP byte, a mismatch closes the socket
    and raises the safe typed error, TLS 1.2 is refused, and the connected object is an `HTTPSConnection`."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")
        cls.folder = tempfile.TemporaryDirectory(prefix="remote-pins-connect-")
        cls.addClassCleanup(cls.folder.cleanup)
        os.chmod(cls.folder.name, 0o700)
        cls.cert, cls.key = make_cert(cls.folder.name)
        cls.good = pins.pem_pin(str(cls.cert))

    def setUp(self):
        self.received = []

    def server(self, low, high):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(self.cert), str(self.key))
        context.minimum_version = low
        context.maximum_version = high
        return serve(context, self.received)

    def test_connect_compares_the_pin_before_any_http_byte(self):
        port, thread = self.server(ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3)
        connection = pins.connect(f"https://127.0.0.1:{port}/", (self.good,), 10)
        self.assertIsInstance(connection, http.client.HTTPSConnection)
        connection.sock.close()
        thread.join(10)
        self.assertEqual(self.received, [b""])  # the handshake and nothing else: no HTTP byte was written

    def test_two_pins_and_one_match(self):
        port, thread = self.server(ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3)
        connection = pins.connect(f"https://localhost:{port}/", (WRONG_PIN, self.good), 10)
        connection.sock.close()
        thread.join(10)
        self.assertEqual(self.received, [b""])

    def test_a_closed_connection_cannot_reconnect_without_a_pin_check(self):
        port, thread = self.server(ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_3)
        connection = pins.connect(f"https://127.0.0.1:{port}/", (self.good,), 10)
        connection.close()
        with self.assertRaises(http.client.NotConnected):
            connection.request("POST", "/remote/v1/hello", b"{}")
        thread.join(10)

    def test_a_wrong_pin_closes_and_raises_the_typed_error(self):
        port, thread = self.server(ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3)
        with self.assertRaises(pins.PinMismatch) as raised:
            pins.connect(f"https://127.0.0.1:{port}/", (WRONG_PIN,), 10)
        self.assertNotIn(WRONG_PIN, str(raised.exception))  # the safe message repeats no pin
        thread.join(10)
        self.assertEqual(self.received, [b""])  # the socket closed before any byte: the peer saw an EOF

    def test_tls_12_is_refused(self):
        port, thread = self.server(ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_2)
        with self.assertRaises(pins.PinsError) as raised:
            pins.connect(f"https://127.0.0.1:{port}/", (self.good,), 10)
        self.assertNotIsInstance(raised.exception, pins.PinMismatch)
        self.assertNotIn(self.good, str(raised.exception))
        thread.join(10)
        self.assertEqual(self.received, [None])  # the handshake itself failed: the server never got a session

    def test_a_public_destination_is_refused_even_with_a_good_pin(self):
        with self.assertRaises(pins.PinsError):
            pins.connect("https://[2001:db8::1]/", (self.good,), 10)


class PrivateFileTests(unittest.TestCase):
    """`checked_private`: an exact 0600 regular file of this process with a single link, opened checked. A
    symlinked or hard-linked key is never loaded, and the listener reuses this one check."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary key")
        cls.folder = tempfile.TemporaryDirectory(prefix="remote-pins-private-")
        cls.addClassCleanup(cls.folder.cleanup)
        os.chmod(cls.folder.name, 0o700)
        cls.cert, cls.key = make_cert(cls.folder.name)

    def test_the_private_key_passes(self):
        descriptor = pins.checked_private(str(self.key))
        try:
            self.assertTrue(stat.S_ISREG(os.fstat(descriptor).st_mode))
        finally:
            os.close(descriptor)

    def test_the_refusals(self):
        loose = Path(self.folder.name) / "loose.pem"
        loose.write_bytes(self.key.read_bytes())
        os.chmod(loose, 0o644)
        link = Path(self.folder.name) / "link.pem"
        os.symlink(self.key, link)
        hard = Path(self.folder.name) / "hard.pem"
        os.link(self.key, hard)
        cases = (("loose mode", loose), ("symlink", link), ("hard link", hard),
                 ("missing", Path(self.folder.name) / "nowhere.pem"))
        for name, path in cases:
            with self.subTest(name), self.assertRaises(pins.PinsError):
                pins.checked_private(str(path))
        os.unlink(hard)


if __name__ == "__main__":
    unittest.main()
