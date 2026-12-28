"""The bounded private listener of the enrolled remote family: TLS 1.3 only, the five POST routes and nothing
else.

`running(settings)` is the context manager the serve path enters from `main.remote_listeners`, and only for a
site whose `remote_runtime` exists. It checks the state folder, the certificate and the key, initializes the
host store and the hub, binds the configured private or loopback addresses and serves them on bounded
threads: at most `protocol.MAX_CONNECTIONS` concurrent connections across all binds, at most
`protocol.MAX_CONNECTIONS_PER_PEER` connections for one peer, and at most `protocol.MAX_CONNECTIONS_PER_HOST`
authenticated connections for one host. Every reservation is released on every exit, and a failed bind or
TLS initialization leaves nothing behind.

One request per connection, within one monotonic deadline of `DEADLINE_SECONDS` from accept that covers the
TLS handshake, the head and the whole body: a slow drip is cut by a deadline timer that shuts the active
socket down. The head is bounded, the body is read to the exact single `Content-Length` the route's raw bound
allows, nothing is kept alive, and there is no upgrade and no 100 Continue. A refusal is one JSON error
object with an `error` word and a nullable `retry_after`, and the HTTP status that fits the word.

Nothing here is logged beyond the audit lines: no TLS or HTTP output, no exception text, no repr of a
request, and no code, key or other value of the request in an answer or an error. The audit lines name an
action and the host ID only - an accepted enrollment, a key change as it takes effect, a leave, and refused
sign-ins at most one line a minute for one peer - and never a value of the request. Authentication is the
exact single `Authorization: Parlor-Remote HOST:KEY`; a failed guess stands in the rolling window of
`enroll_limit.Limit` while a properly authenticated payload error never charges it.

The connector piece that comes next connects with `pins.connect` to one of `service.addresses` under the
pins of the console, and every hello carries `next_pin`: the checked leaf pin of `service.next_pin` when
the site stages one, and null otherwise. The service it finds on `settings.remote_service` while the
listener runs holds `hosts`, `hub`, `addresses` and `next_pin`.
"""

import contextlib
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
from http import HTTPStatus

from .. import enroll_limit
from ..audit import audit
from ..version import version
from . import hosts, hub, pins, protocol
from .hub import Hub


# The deadline of one whole request, from accept: handshake, head and body together. A test patches this name
# short to exercise the cut without waiting ten seconds.
DEADLINE_SECONDS = protocol.READ_DEADLINE_SECONDS

# The bounded head: one request line and the header block, both before any body byte is read.
MAX_LINE_BYTES = 8 * 1024
MAX_HEAD_BYTES = 64 * 1024

# The HTTP status that fits each error word of the family.
STATUS = {"invalid_request": 400, "remote_auth_refused": 401, "chat_not_bound": 403, "unknown_route": 404,
          "stale_epoch": 409, "chat_limit": 409, "body_too_large": 413, "upgrade_required": 426,
          "rate_limited": 429, "console_busy": 503}
_FIELD = re.compile(rb"[!#$%&'\*+.^_`|~0-9A-Za-z-]+")
_DIGITS = re.compile(r"[0-9]+")
_VERSIONS = (b"HTTP/1.1", b"HTTP/1.0")

# The limits one hello answers with: the bounded display and cadence numbers a connector projects against.
LIMITS = {"events": protocol.MAX_EVENTS, "snapshot_seconds": protocol.SNAPSHOT_SECONDS,
          "hello_window_seconds": protocol.HELLO_WINDOW_SECONDS,
          "chats_per_grant": protocol.MAX_CHATS_PER_GRANT, "site_chats": protocol.MAX_SITE_CHATS}

# The five route bodies and their validators, from the protocol module alone.
VALIDATORS = {protocol.ENROLL: protocol.validate_enroll, protocol.HELLO: protocol.validate_hello,
              protocol.STATE: protocol.validate_state, protocol.REKEY: protocol.validate_rekey,
              protocol.LEAVE: protocol.validate_leave}


class Halt(Exception):
    """Stop this connection now, in silence: nothing safe is left to answer with."""


class Framed(Exception):
    """A refusal of the request framing, before any body byte is read."""

    def __init__(self, word):
        super().__init__(word)
        self.word = word


class Counter:
    """One bounded count per key, for the connection bounds of the listener: `reserve` takes a place or
    refuses, `release` gives it back, and every exit releases through `release`."""

    def __init__(self, limit):
        self._limit = limit
        self._lock = threading.Lock()
        self._held = {}

    def reserve(self, key):
        with self._lock:
            held = self._held.get(key, 0)
            if held >= self._limit:
                return False
            self._held[key] = held + 1
            return True

    def release(self, key):
        with self._lock:
            held = self._held.get(key, 0)
            if held <= 1:
                self._held.pop(key, None)
            else:
                self._held[key] = held - 1


# The refused sign-in log: at most one audit line a minute for one peer, and the peers stay bounded like the
# enrollment window's - a burst of stranger peers cannot grow the map without end, and the one that waited
# longest leaves when the map is full.
REFUSAL_LINE_SECONDS = 60
REFUSAL_PEERS = enroll_limit.SITE_PLACES


class Refusals:
    """At most one audit line per minute per refused sign-in peer. Request threads share it."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._last = {}  # peer -> the monotonic moment of its last line

    def line(self, peer):
        """True when this peer owes an audit line now: a minute has passed since its last one. The peer is
        the one form the enrollment window uses, so one peer in its mapped and native form owes one line."""
        peer = enroll_limit._one_form(peer)
        with self._lock:
            now = self._clock()
            self._last = {key: at for key, at in self._last.items() if at + REFUSAL_LINE_SECONDS > now}
            if peer in self._last:
                return False
            if len(self._last) >= REFUSAL_PEERS:
                del self._last[min(self._last, key=self._last.get)]
            self._last[peer] = now
            return True


class Service:
    """The running listener: the checked store, the hub, the bound addresses and the bounded reservations.
    `main` leaves it on `settings.remote_service` while it runs, and the later pieces read it there."""

    def __init__(self, runtime, *, release=None):
        self.context = _tls_context(runtime)
        self.next_pin = pins.pem_pin(runtime.next_certificate) if runtime.next_certificate else None
        self.hosts = hosts.Hosts(runtime.state_file, runtime.grants).check()
        self.hub = Hub()
        self.clients = runtime.clients
        self.binds = runtime.binds
        self.port = runtime.port
        self.release = (release if release is not None else version)()
        self.connections = threading.BoundedSemaphore(protocol.MAX_CONNECTIONS)
        self.peers = Counter(protocol.MAX_CONNECTIONS_PER_PEER)
        self.authed = Counter(protocol.MAX_CONNECTIONS_PER_HOST)
        self.enroll = enroll_limit.Limit()
        self.refusals = Refusals()
        self.addresses = ()
        self.sockets = ()
        self._active = {}
        self._socket_lock = threading.Lock()
        self._threads = []
        self._stopped = threading.Event()


@contextlib.contextmanager
def running(settings):
    """The context manager of the remote listeners of one enabled site: the checked service, the bound
    sockets and the accept threads, and a reliable clearing of `settings.remote_service` on the way out.
    Any refusal here is a `ValueError` or an `OSError` with a safe message, and nothing is left running.
    The checks and the binds run when the manager is entered, and `main` enters it through its ExitStack."""
    runtime = getattr(settings, "remote_runtime", None)
    if runtime is None:
        raise ValueError("The remote listener starts only for a site with a remote block")
    try:
        service = Service(runtime)
    except (hosts.HostsError, pins.PinsError) as exc:
        raise ValueError(str(exc)) from None  # both families of message are safe by construction
    sockets = []
    try:
        for address in service.binds:
            family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((str(address), service.port))
                sock.listen(64)
                sock.settimeout(0.25)
            except BaseException:
                sock.close()
                raise
            sockets.append(sock)
    except BaseException:
        for sock in sockets:
            _close(sock)
        raise
    service.sockets = tuple(sockets)
    service.addresses = tuple((sock.getsockname()[0], sock.getsockname()[1]) for sock in sockets)
    settings.remote_service = service
    try:
        for sock in sockets:
            thread = threading.Thread(target=_accept, args=(service, sock), daemon=True)
            service._threads.append(thread)
            thread.start()
        yield service
    finally:
        settings.remote_service = None
        service._stopped.set()
        for sock in service.sockets:
            _close(sock)
        for thread in service._threads:
            try:
                thread.join(timeout=2.0)
            except RuntimeError:
                pass  # a thread that never started has nothing to join
        with service._socket_lock:
            for client in service._active.values():
                _shutdown(client)


def _tls_context(runtime):
    """The server context: TLS 1.3 as the minimum and the maximum, the checked certificate and key loaded
    into it, and no session tickets, so a clean close stays a clean close. The state folder must be an exact
    0700 directory of this process, and the pins helpers check each of the two files as an exact 0600
    single-link regular file of this process. The listener does not itself require the two files to live
    inside that folder; putting them there is what the config record already guarantees."""
    folder = os.path.dirname(runtime.state_file) or "."
    try:
        info = os.lstat(folder)
    except OSError:
        raise ValueError("The remote files need an exact 0700 folder of this process") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("The remote files need an exact 0700 folder of this process")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0
    with contextlib.ExitStack() as files:
        certificate = pins.checked_private(runtime.certificate)
        files.callback(os.close, certificate)
        key = pins.checked_private(runtime.private_key)
        files.callback(os.close, key)
        try:
            # Load the checked files through their open descriptors on the supported Linux host.
            context.load_cert_chain(f"/proc/self/fd/{certificate}", f"/proc/self/fd/{key}", password=lambda: b"")
        except (ssl.SSLError, OSError):
            raise ValueError("The remote certificate and key cannot be loaded") from None
    return context


# The connection: one bounded thread per accepted socket, the deadline timer from accept, and the release of
# every reservation on every exit.

def _accept(service, sock):
    while not service._stopped.is_set():
        try:
            client, peer = sock.accept()
        except (TimeoutError, socket.timeout):
            continue
        except OSError:
            # A temporary resource shortage must not silently disable the listener.
            if service._stopped.wait(0.25):
                return
            continue
        try:
            _admit(service, client, peer[0])
        except Exception:
            _close(client)  # the admission failed before the connection belonged to a thread


def _admit(service, sock, peer):
    """One accepted socket: the peer check before any TLS, the global and per-peer bounds, and the deadline
    timer. Every refusal here closes the socket in silence."""
    if service._stopped.is_set() or not _peer_allowed(peer, service.clients):
        _close(sock)
        return
    if not service.connections.acquire(blocking=False):
        _close(sock)
        return
    placed = False
    timer = None
    try:
        placed = service.peers.reserve(peer)
        if placed:
            sock.settimeout(DEADLINE_SECONDS)
            with service._socket_lock:
                service._active[sock] = sock
            timer = threading.Timer(DEADLINE_SECONDS, _expire, (service, sock))
            timer.daemon = True
            timer.start()
            threading.Thread(target=_serve, args=(service, sock, peer, timer), daemon=True).start()
            timer = None  # the timer now belongs to the connection
    except BaseException:
        if timer is not None:
            timer.cancel()
        _close(sock)
        if placed:
            with service._socket_lock:
                service._active.pop(sock, None)
            service.peers.release(peer)
        service.connections.release()
        raise
    if not placed:
        _close(sock)
        service.connections.release()


def _serve(service, sock, peer, timer):
    """The whole life of one connection inside its deadline: the TLS handshake, the one request, and the
    release of the global and per-peer reservations. Nothing is logged and no exception escapes."""
    secure = None
    try:
        try:
            with service._socket_lock:
                secure = service.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
                service._active[sock] = secure
            secure.do_handshake()
        except (ssl.SSLError, OSError):
            return  # a failed handshake is closed in silence: no HTTP byte, no log
        try:
            _request(service, secure, peer)
        except Exception:
            pass  # bounded: an escaped exception never carries a value of the request
    finally:
        timer.cancel()
        with service._socket_lock:
            service._active.pop(sock, None)
        _close(secure if secure is not None else sock)
        service.peers.release(peer)
        service.connections.release()


def _expire(service, sock):
    with service._socket_lock:
        active = service._active.get(sock)
        if active is not None:
            _shutdown(active)


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


# The request: the bounded head, the method and path admission, the exact framing, the full body within the
# deadline, then auth, version and binding in that order.

def _request(service, secure, peer):
    stream = secure.makefile("rb", -1)
    try:
        try:
            method, target, pairs = _read_head(stream)
        except Halt:
            return  # a truncated or over-bound head: closed in silence
        except Framed as exc:
            _answer(secure, exc.word)
            return
        if method != b"POST":
            _answer(secure, "unknown_route")
            return
        try:
            target = target.decode("utf-8")
        except UnicodeDecodeError:
            target = ""
        if target not in _ROUTES:
            _answer(secure, "unknown_route")
            return
        try:
            length = _framing(pairs, protocol.BODY_LIMITS[target])
        except protocol.Refused as exc:
            _answer(secure, exc.error, retry_after=exc.retry_after)
            return
        held = []
        try:
            raw = _body(stream, length)
            if target == protocol.ENROLL:
                # An enrollment authenticates and redeems in one store transaction, without network I/O there.
                with service.hosts.transaction():
                    if service._stopped.is_set():
                        return
                    answer = _enroll(service, peer, pairs, raw, held)
            else:
                # Authenticate under the lock, then parse and prepare outside it, then take the lock again
                # to check the host and the binding and write. No body is parsed under the store lock.
                with service.hosts.transaction():
                    if service._stopped.is_set():
                        return
                    auth = _authorize(service, peer, pairs)
                    _reserve_host(service, auth, held)
                body = _checked(target, raw)
                # The browser artifacts of one snapshot are prepared once here, outside any lock, and the
                # write below keeps them as they are.
                prepared = hub.prepare(body["snapshot"], projected=True) if target == protocol.STATE else None
                with service.hosts.transaction():
                    if service._stopped.is_set():
                        return
                    # The store may have changed since the first transaction, so the handler gets the host
                    # as it is authenticated now, in the same transaction as its write.
                    auth = _one_auth(service, peer, _values(pairs, "authorization"))
                    if target == protocol.STATE:
                        answer = _state(service, auth, body, prepared)
                    else:
                        answer = _HANDLERS[target](service, auth, body)
            _answer(secure, None, answer)
        except protocol.Refused as exc:
            _answer(secure, exc.error, retry_after=exc.retry_after)
        except (hosts.HostsError, OSError):
            _answer(secure, "console_busy")  # an unexpected store fault: the one generic bounded error
        finally:
            for host in held:
                service.authed.release(host)
    finally:
        stream.close()


_ROUTES = frozenset(protocol.ROUTES)


def _read_head(stream):
    """The request line and the header pairs of one request, bounded. A line that never ends inside the
    bound, an over-bound head or a truncated one is a `Halt`; a shape the family can answer is `Framed`."""
    line = stream.readline(MAX_LINE_BYTES + 1)
    if not line:
        raise Halt
    if len(line) > MAX_LINE_BYTES or not line.endswith((b"\r\n", b"\n")):
        raise Halt
    tokens = line.rstrip(b"\r\n").split()
    if len(tokens) != 3:
        raise Framed("invalid_request")
    method, target, version_line = tokens
    if version_line not in _VERSIONS:
        raise Framed("invalid_request")
    total = len(line)
    pairs = []
    while True:
        line = stream.readline(MAX_LINE_BYTES + 1)
        total += len(line)
        if not line:
            raise Halt  # a truncated head: closed in silence
        if len(line) > MAX_LINE_BYTES or total > MAX_HEAD_BYTES:
            raise Halt
        if line in (b"\r\n", b"\n"):
            break
        if line[:1] in (b" ", b"\t") or b":" not in line:
            raise Framed("invalid_request")
        name, _, value = line.rstrip(b"\r\n").partition(b":")
        if not _FIELD.fullmatch(name) or any(byte < 32 and byte != 9 or byte == 127 for byte in value):
            raise Framed("invalid_request")
        pairs.append((name.decode("latin-1").lower(), value.decode("latin-1").strip()))
    return method, target, pairs


def _framing(pairs, limit):
    """The exact single `Content-Length` of one POST, bounded by the route's raw limit before any body byte
    is read. Anything else - a transfer or content encoding, an expect, an upgrade, a repeated or malformed
    length - is refused as the generic shape error, and a declared length over the limit is `body_too_large`."""
    for name in ("transfer-encoding", "content-encoding", "expect", "upgrade"):
        if _values(pairs, name):
            raise protocol.Refused("invalid_request")
    values = _values(pairs, "content-length")
    if len(values) != 1:
        raise protocol.Refused("invalid_request")
    digits = values[0]
    if not _DIGITS.fullmatch(digits) or len(digits) > 19:
        raise protocol.Refused("invalid_request")
    number = int(digits)
    if number > limit:
        raise protocol.Refused("body_too_large")
    return number


def _body(stream, length):
    """The whole body of one request within the deadline, to the exact declared length, and the checked
    byte limit. Data that ends before the declared length - a short read, or a connection that ends
    mid-body - is truncated data, the one generic shape error."""
    try:
        raw = stream.read(length) if length else b""
    except OSError:
        raw = b""  # the connection ended before the declared body arrived: truncation, not a store fault
    if len(raw) != length:
        raise protocol.Refused("invalid_request")
    return raw


def _checked(target, raw):
    return VALIDATORS[target](protocol.parse_body(raw, protocol.BODY_LIMITS[target]))


def _reserve_host(service, auth, held):
    if not service.authed.reserve(auth.host):
        raise protocol.Refused("rate_limited", retry_after=1)
    held.append(auth.host)


def _authorize(service, peer, pairs):
    """The `Auth` of one request that is not an enrollment: the rolling guess window first, then the exact
    single header. A bad guess stands in the window; a good one gives its place back at once."""
    wait = service.enroll.reserve(peer)
    if wait:
        raise protocol.Refused("rate_limited", retry_after=wait)
    auth = _one_auth(service, peer, _values(pairs, "authorization"))
    service.enroll.give_back(peer)
    return auth


def _enroll(service, peer, pairs, raw, held):
    """One enrollment: the guess window, the optional exact header, the version, then the redemption. A
    failed redemption that is a credential failure stands in the window; every other outcome gives its
    place back, so a properly authenticated payload error never charges the window."""
    wait = service.enroll.reserve(peer)
    if wait:
        raise protocol.Refused("rate_limited", retry_after=wait)
    refund = True
    try:
        values = _values(pairs, "authorization")
        auth = None
        if values:
            try:
                auth = _one_auth(service, peer, values)
            except protocol.Refused:
                refund = False  # a bad guess stands
                raise
            _reserve_host(service, auth, held)
        body = _checked(protocol.ENROLL, raw)
        number = protocol.agree(body["protocol"]["low"], body["protocol"]["high"])
        try:
            binding = service.hosts.redeem(body, auth)
        except hosts.ChatLimit:
            raise protocol.Refused("chat_limit")
        except hosts.Conflict:
            refund = False
            raise protocol.Refused("remote_auth_refused") from None
        audit("remote_enroll", "enrolled", host_id=binding.host)
        return {"host": binding.host, "revision": binding.revision, "chat": binding.id, "protocol": number}
    finally:
        if refund:
            service.enroll.give_back(peer)


def _one_auth(service, peer, values):
    """One header value as an `Auth`: `Parlor-Remote HOST:KEY`, nothing else, and the store's verdict. Every
    bad shape, unknown host and wrong key is the one refusal word, and never a value of the request. A
    refused sign-in owes at most one audit line a minute for its peer, with the host ID only when the header
    named one of the family."""
    try:
        return _checked_auth(service, values)
    except protocol.Refused as exc:
        if exc.error == "remote_auth_refused":
            _refused_sign_in(service, peer, values)
        raise


def _checked_auth(service, values):
    """The header of one request checked and authenticated. A key change is recorded as it takes effect: the
    first valid request under a staged key promotes it, and that one request is the one that names it."""
    if len(values) != 1:
        raise protocol.Refused("remote_auth_refused")
    scheme, _, rest = values[0].partition(" ")
    if scheme != "Parlor-Remote":
        raise protocol.Refused("remote_auth_refused")
    host, separated, key = rest.partition(":")
    if not separated or protocol.HOST_ID.fullmatch(host) is None or protocol.KEY64.fullmatch(key) is None:
        raise protocol.Refused("remote_auth_refused")
    staged = _key_staged(service, host)
    auth = service.hosts.authenticate(host, key)
    if auth is None:
        raise protocol.Refused("remote_auth_refused")
    if staged and not _key_staged(service, host):
        audit("remote_key", "changed", host_id=host)
    return auth


def _key_staged(service, host):
    """Whether the store stages a key for this host right now, as the description shows it."""
    row = next((item for item in service.hosts.describe()["hosts"] if item["id"] == host), None)
    return row is not None and row["key_staged"]


def _refused_sign_in(service, peer, values):
    """One refused sign-in: the peer owes at most one line a minute, and the record carries the host ID
    only when the header named one of the family - never the key or any other value of the request."""
    host = None
    if len(values) == 1:
        name = values[0].partition(" ")[2].partition(":")[0]
        if protocol.HOST_ID.fullmatch(name) is not None:
            host = name
    if service.refusals.line(peer):
        audit("remote_auth", "refused", **({"host_id": host} if host is not None else {}))


def _hello(service, auth, body):
    """One hello: the version first, then every claimed chat as the exact current binding of this host
    revision and provider - an unknown claim is refused and never echoed - and the hub move inside the one
    store transaction, so a concurrent revocation cannot land mid-hello."""
    try:
        number = protocol.agree(body["protocol"]["low"], body["protocol"]["high"])
    except protocol.Refused as error:
        if error.error == "upgrade_required":
            service.hub.incompatible(auth, body["release"])
        raise
    shown = []
    for claim in body["chats"]:
        binding = service.hosts.binding(claim["id"])
        if (binding is None or binding.host != auth.host or binding.revision != auth.revision
                or binding.provider != claim["provider"]):
            raise protocol.Refused("chat_not_bound")
        shown.append({"id": binding.id, "provider": binding.provider})
    service.hub.hello(auth, body["epoch"], body["now"], body["release"])
    rekey = service.hosts.rekey_due(auth)
    return {"protocol": number, "release": service.release, "now": int(time.time()),
            "revision": auth.revision, "chats": shown, "limits": LIMITS, "next_pin": service.next_pin,
            "rekey": rekey}


def _state(service, auth, body, prepared):
    """One projected snapshot: the exact binding of this host revision, the current epoch, and the held `n`
    back. The browser artifacts were prepared once outside the store lock; the binding check and the hub
    write stay inside one store transaction, so a revocation cannot land between them. Before the count of
    held chats is read, the snapshots whose binding is no longer current are dropped: a host removed at the
    command line or a revision that moved leaves bindings the store no longer holds, and their snapshots
    count for nothing."""
    binding = service.hosts.binding(body["chat"])
    if binding is None or binding.host != auth.host or binding.revision != auth.revision:
        raise protocol.Refused("chat_not_bound")
    service.hub.drop_stale(service.hosts.bindings())
    held = service.hub.put_state(binding, body["epoch"], body["n"], body["snapshot"], body["owner_alive"],
                                 prepared=prepared)
    return {"ok": True, "n": held}


def _rekey(service, auth, body):
    """One staged key under the current one. A conflict here is a race the listener cannot fix from the
    request, and the answer is the one generic bounded error."""
    try:
        service.hosts.stage_key(auth, body["new_key"])
    except hosts.Conflict:
        raise protocol.Refused("console_busy")
    return {"ok": True}


def _leave(service, auth, body):
    """One exact scoped binding removed for good, and its hub record dropped with it, inside the one store
    transaction so a concurrent revocation cannot land between the scope check and the removal."""
    try:
        binding = service.hosts.binding(body["chat"])
        if binding is None or binding.host != auth.host or binding.revision != auth.revision:
            raise protocol.Refused("chat_not_bound")
        service.hosts.remove_chat(binding.id, host=auth.host, revision=auth.revision)
        service.hub.drop_chat(binding)
        audit("remote_leave", "left", host_id=auth.host)
    except hosts.Conflict:
        raise protocol.Refused("console_busy")
    return {"ok": True}


# The three authenticated routes and their handlers that need no preparation of their own, bound now that
# every handler exists. The state route is served apart: its artifacts are prepared outside the store lock.
_HANDLERS = {protocol.HELLO: _hello, protocol.REKEY: _rekey, protocol.LEAVE: _leave}


# The answer: one JSON error object or one JSON answer, one connection per request, and no log beyond the
# audit lines of the family.

def _answer(secure, word=None, payload=None, retry_after=None):
    """One response and then the close: `Connection: close` always, `Retry-After` only with a rate limit,
    and a fixed status phrase. A write that fails after the deadline cut is silent."""
    if word is not None:
        shown = {"error": word, "retry_after": None}
        if word == "rate_limited" and retry_after is not None:
            retry_after = max(1, int(retry_after))
            shown["retry_after"] = retry_after
        body = json.dumps(shown).encode("utf-8")
        status = STATUS[word]
    else:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        status = 200
    head = [f"HTTP/1.1 {status} {HTTPStatus(status).phrase}", "Content-Type: application/json",
            f"Content-Length: {len(body)}", "Connection: close"]
    if word == "rate_limited" and retry_after is not None:
        head.append(f"Retry-After: {retry_after}")
    data = "\r\n".join(head).encode("ascii") + b"\r\n\r\n" + body
    try:
        secure.sendall(data)
    except OSError:
        pass  # the deadline cut the socket: the close in the caller is the whole answer left


def _values(pairs, name):
    """Every value of one header name, in order: the duplicate detection of the family."""
    return [value for header, value in pairs if header == name]


def _peer_allowed(peer, nets):
    """The numeric peer inside one of the configured client nets, family checked: an IPv4-mapped peer is
    measured as the IPv4 address it is."""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return any(address.version == net.version and address in net for net in nets)


def _close(sock):
    try:
        sock.close()
    except OSError:
        pass
