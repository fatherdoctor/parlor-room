"""Certificate pinning for the remote connector: standard-library TLS 1.3 only, and the full leaf
certificate's SHA-256 DER compared before any HTTP byte is written.

`connect` takes one or two validated 64-hex-digit pins of the full leaf certificate, opens a TLS 1.3 socket
with minimum and maximum both at TLS 1.3, and compares the peer's DER digest with `hmac.compare_digest` before
any request is made. A mismatch closes the socket and raises `PinMismatch`, a safe typed error. By design
there is no trust in a certificate authority, a name or a time: no CA bundle is consulted, no hostname is
checked, and no certificate validity dates are read. The destination must be an HTTPS private or loopback
numeric address, or `localhost`, on a port from 1 to 65535, with no userinfo, query, fragment or non-root
path; a public destination is refused even with a good pin. `http.client` never follows a redirect, so there
is none here either.

`checked_private` is the safe PEM and key check the listener reuses: an exact 0600 regular file of this
process with a single link, opened with `O_NOFOLLOW | O_NONBLOCK`, so a symlinked or hard-linked key is never
loaded. Production uses the standard library only.
"""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import stat
import os
import re
import socket
import ssl
import urllib.parse

from .. import private
from . import protocol


# The leaf certificate block of a PEM file: the base64 body is exactly the DER the pin is taken of.
_PEM_CERT = re.compile(
    r"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)-----END CERTIFICATE-----", re.S)


class PinsError(Exception):
    """A refusal of the pinning module. The message is safe: it never repeats a pin, a key or peer data."""


class PinMismatch(PinsError):
    """The peer certificate is not the pinned one: the socket is closed and no HTTP byte was written."""


def pin(der):
    """The SHA-256 hex pin of one DER certificate: the whole leaf, in its exact encoding."""
    if not isinstance(der, (bytes, bytearray)):
        raise PinsError("A certificate pin is taken of DER bytes")
    return hashlib.sha256(bytes(der)).hexdigest()


def pem_pin(path):
    """The pin of the first certificate block of one PEM file: the base64 body decoded is the DER itself."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise PinsError("The PEM file must be a real file") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise PinsError("The PEM file must be regular")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            data = source.read(512 * 1024 + 1)
    finally:
        os.close(descriptor)
    if len(data) > 512 * 1024:
        raise PinsError("The PEM file is over its bound")
    match = _PEM_CERT.search(data.decode("utf-8", errors="replace"))
    if match is None:
        raise PinsError("The PEM file holds no certificate block")
    try:
        der = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
    except ValueError:
        raise PinsError("The PEM certificate block is not base64") from None
    return pin(der)


def pins_of(values):
    """One or two validated 64-hex-digit pins, as a tuple of lower-case strings."""
    if not isinstance(values, (tuple, list)) or not 1 <= len(values) <= 2:
        raise PinsError("The connector pins one or two certificates")
    checked = []
    for value in values:
        if not isinstance(value, str) or not protocol.KEY64.fullmatch(value):
            raise PinsError("A pin is 64 lower-case hex digits")
        checked.append(value)
    if len(set(checked)) != len(checked):
        raise PinsError("The connector pins two different certificates")
    return tuple(checked)


def checked_private(path):
    """One private PEM or key file of the listener, as a checked descriptor for the caller to close: an exact
    0600 regular file of this process with a single link, opened with `O_NOFOLLOW | O_NONBLOCK`. A symlinked
    or hard-linked key is never loaded."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise PinsError("The private file must be a real file") from None
    try:
        info = os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    if not private.file(info) or info.st_nlink != 1:
        os.close(descriptor)
        raise PinsError("The private file must be an exact 0600 single-link file of this process")
    return descriptor


def connect(url, pins, timeout):
    """A connected, pinned `http.client.HTTPSConnection` to one private loopback destination, or a refusal.

    The TLS 1.3 handshake finishes and the leaf pin is compared before this returns, so the caller holds a
    connection that has written no HTTP byte and can only speak to the pinned certificate. Any failure is a
    `PinsError`, and a mismatch closes the socket first."""
    host, port = _destination(url)
    allowed = pins_of(pins)
    if type(timeout) not in (int, float) or not 0 < timeout <= protocol.CONNECTOR_TIMEOUT_SECONDS:
        raise PinsError("The connector timeout is a positive number of seconds")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3  # TLS 1.3 only: the minimum and the maximum are both it
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False  # by design: no trust in a name, a CA or a time; the leaf pin is the trust
    context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    try:
        address = "127.0.0.1" if host == "localhost" else host
        raw = socket.create_connection((address, port), timeout=timeout)
    except OSError:
        raise PinsError("The remote site cannot be reached") from None
    secure = None
    try:
        secure = context.wrap_socket(raw, server_hostname=host)
        der = secure.getpeercert(binary_form=True)
        if not der or not any(hmac.compare_digest(pin(der), value) for value in allowed):
            raise PinMismatch("The peer certificate is not the pinned one")
    except (OSError, PinsError) as exc:
        (secure or raw).close()
        if isinstance(exc, PinsError):
            raise
        raise PinsError("The remote site did not complete TLS 1.3") from None
    connection.sock = secure
    # HTTPConnection.send would otherwise reopen a socket after a response closes it.
    connection.auto_open = False
    return connection


# The private numeric networks of the destination rule: RFC1918 for v4 and the unique local address for v6.
# `is_private` alone would also call the documentation ranges private, and a documentation range is public.
_PRIVATE_V4 = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
               ipaddress.ip_network("192.168.0.0/16"))
_PRIVATE_V6 = (ipaddress.ip_network("fd00::/8"),)


def _destination(url):
    """The host and port of one allowed URL: HTTPS, a private or loopback numeric address or `localhost`, a
    port from 1 to 65535, and no userinfo, query, fragment or non-root path."""
    if not isinstance(url, str) or not url:
        raise PinsError("The remote destination is one HTTPS URL")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise PinsError("The remote destination is one HTTPS URL") from None
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        raise PinsError("The remote destination is an HTTPS URL with no userinfo")
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise PinsError("The remote destination has no query, fragment or non-root path")
    host = parts.hostname
    if host is None or "%" in host:
        raise PinsError("The remote destination names a host")
    try:
        port = parts.port  # None when the URL carries no port: the standard HTTPS port
    except ValueError:
        raise PinsError("The remote destination port is between 1 and 65535") from None
    if port is None:
        port = 443
    if not 1 <= port <= 65535:
        raise PinsError("The remote destination port is between 1 and 65535")
    if host == "localhost":
        return host, port
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise PinsError("The remote destination is a private numeric address or localhost") from None
    networks = _PRIVATE_V4 if address.version == 4 else _PRIVATE_V6
    if not (address.is_loopback or any(address in network for network in networks)):
        raise PinsError("The remote destination is a private numeric address or localhost")
    return host, port
