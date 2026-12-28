"""The HTTP server: its limits, the checks of each request, and the dispatch to a route."""

import http.cookies
import ipaddress
import json
import math
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from collections import deque
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from weakref import WeakKeyDictionary

from . import assets, files, link_health, logout_api, pictures, touch
from .access import COOKIE, SESSION_SECONDS, Access
from .audit import audit
from .enroll_limit import Limit
from .logout_api import LOGOUT
from .messages import MAX_JSON
from .room.pipeline import Refusal
from .routes import (CEREMONIES, ENROLL, FAILURES, PERMISSIONS, REMOTE_PERMISSIONS, ROLES, Blob, Device, Request, Response, Stream,
                     build_table, check_permissions, failure, load_table, permission_role, permission_touch, permitted)
from .sessions_api import named_session


# The page files come from the table assets.py scans once at start; WEB stays here so a test can point it elsewhere.
WEB = assets.WEB
STREAM_SECONDS = 25
STREAM_POLL_SECONDS = 1
# How often a waiting stream looks whether the access file was written: a lost right ends it within a tenth of a second.
STREAM_LOOK_SECONDS = 0.05
# The whole request must arrive in this time: the socket timeout alone restarts with every byte.
REQUEST_READ_SECONDS = 10
# The first byte of every TLS connection. Anything else on an https address is a browser that still asks with http.
TLS_HANDSHAKE = b"\x16"
PLAIN_HTTP_READS = 4
# The body of a bytes route has its own time, which starts when its headers have passed every check.
UPLOAD_READ_SECONDS = 60
UPLOAD_PIECE = 64 * 1024
# For all listeners together: each upload holds its whole body in memory.
UPLOADS_AT_ONCE = 2
# Below the shared limit of 16, so one address cannot take every slot.
PER_CLIENT_CONNECTIONS = 12
# The scans of earlier messages one session allows in a window, for all devices together.
HISTORY = "/api/history"
HISTORY_SCANS = 4
HISTORY_WINDOW_SECONDS = 2
# The streams of one account, out of the eight of the site, for all its devices and all listeners together.
STREAMS_PER_ACCOUNT = 3
# The actor of a sign-in that failed: nobody is known yet.
ANONYMOUS = "anonymous"
UNAUTHORIZED = {"error": "Open a one-time Parlor Room link"}


def close_quietly(request):
    try:
        # SSLSocket.shutdown drops its TLS state, which the worker thread may still be using.
        socket.socket.shutdown(request, socket.SHUT_RDWR)
    except OSError:
        pass


def api_table(remote=False):
    """The primary route table, plus host management for a running remote service."""
    modules = [SimpleNamespace(__name__="routes.py", ROUTES=load_table()), logout_api]
    if remote:
        from .remote import api
        modules.append(api)
    return build_table(modules)


class ClientSlots:
    """Count the open connections of each client address, and know which of them have not sent their request yet."""

    def __init__(self):
        self.lock = threading.Lock()
        self.counts = {}
        # For each address, the connections in the read phase, oldest first: the accepted socket -> the socket to close.
        self.reading = {}

    def acquire(self, client, request):
        """Count `request`. At the limit, close the oldest connection of `client` that is still in the read phase
        to make room; return False when it has none."""
        with self.lock:
            count = self.counts.get(client, 0)
            oldest = None
            if count >= PER_CLIENT_CONNECTIONS:
                reading = self.reading.get(client)
                if not reading:
                    return False
                # Its count stays until its thread ends, so the count can pass the limit for a moment.
                oldest = reading.pop(next(iter(reading)))
            self.counts[client] = count + 1
            self.reading.setdefault(client, {})[request] = request
        if oldest is not None:
            close_quietly(oldest)
        return True

    def wrapped(self, client, request, wrapped):
        """Name the TLS socket that took the place of `request`. False: the connection was closed for a new one."""
        with self.lock:
            reading = self.reading.get(client, {})
            if request not in reading:
                return False
            reading[request] = wrapped
            return True

    def read(self, client, request):
        """End the read phase of `request`. False: it was not in it, so it was closed for a new one or left before."""
        with self.lock:
            reading = self.reading.get(client, {})
            if request not in reading:
                return False
            del reading[request]
            if not reading:
                del self.reading[client]
            return True

    def release(self, client, request=None):
        self.read(client, request)
        with self.lock:
            self.counts[client] -= 1
            if not self.counts[client]:
                del self.counts[client]


class HistoryLimits:
    """Limit the history scans of each session: one scan reads up to 1 MiB under the lock its stream and sends need."""

    def __init__(self):
        # Not session.lock: a refusal must not wait for the scan that filled the window.
        self.lock = threading.Lock()
        self.scans = {}

    def charge(self, session_id):
        """Count one scan and return 0, or return the whole seconds to wait when the window is full."""
        with self.lock:
            now = time.monotonic()
            scans = self.scans.setdefault(session_id, deque())
            while scans and now - scans[0] >= HISTORY_WINDOW_SECONDS:
                scans.popleft()
            if len(scans) >= HISTORY_SCANS:
                return max(1, math.ceil(HISTORY_WINDOW_SECONDS - (now - scans[0])))
            scans.append(now)
            return 0


class AccountStreams:
    """Count the open streams of each account, so that one person cannot hold every stream of the site."""

    def __init__(self):
        self.lock = threading.Lock()
        self.counts = {}

    def acquire(self, account_id):
        """Count one stream; False when the account has all of its own open."""
        with self.lock:
            count = self.counts.get(account_id, 0)
            if count >= STREAMS_PER_ACCOUNT:
                return False
            self.counts[account_id] = count + 1
            return True

    def release(self, account_id):
        with self.lock:
            self.counts[account_id] -= 1
            if not self.counts[account_id]:
                del self.counts[account_id]


_limits, _limits_guard = WeakKeyDictionary(), threading.Lock()


def limits_of(access):
    """The stream counts of the accounts and the counter of failed sign-ins of this access file. All listeners of a
    site share them, as they share the list of `pictures.of`: a second address is no second set of tries."""
    with _limits_guard:
        if access not in _limits:
            _limits[access] = SimpleNamespace(account_streams=AccountStreams(), enroll_limit=Limit())
        return _limits[access]


class Server(ThreadingHTTPServer):
    # A cold page opens a burst of short connections for separate assets.
    request_queue_size = 32
    # Whether this server has asked for the thread of `link_health`.
    looking = False

    def __init__(self, settings, address=None, connections=None, streams=None, client_slots=None,
                 history_limits=None, uploads=None, account_streams=None, enroll_limit=None):
        self.settings = settings
        # Before the socket opens: a table with a path named twice, or a route without a role, must stop the start.
        remote = getattr(settings, "remote_service", None) is not None
        self.routes = api_table(remote)
        self.permissions = {**PERMISSIONS, **REMOTE_PERMISSIONS} if remote else PERMISSIONS
        check_permissions(self.routes, self.permissions)
        shared = limits_of(settings.access)
        self.account_streams = account_streams or shared.account_streams
        self.enroll_limit = enroll_limit or shared.enroll_limit
        self.bind_address = address or settings.binds[0]
        self.address_family = socket.AF_INET6 if self.bind_address.version == 6 else socket.AF_INET
        self.connections = connections or threading.BoundedSemaphore(16)
        self.streams = streams or threading.BoundedSemaphore(8)
        self.client_slots = client_slots or ClientSlots()
        self.history_limits = history_limits or HistoryLimits()
        self.uploads = uploads or threading.BoundedSemaphore(UPLOADS_AT_ONCE)
        self.reading = threading.local()
        super().__init__((str(self.bind_address), settings.port), Handler)
        # After the bind: a second server that cannot have the port must not end the open sends of the first.
        self.swept = time.monotonic()
        self.keep_pictures(pictures.of(settings.access).start)
        self.keep_files(files.of(settings.access).start)
        # A direct Codex connection writes its copies as this account, and no gate has to run there.
        pictures.owner_sweeps()()

    def service_actions(self):
        """`serve_forever` calls this about twice a second."""
        super().service_actions()
        if not self.looking:
            # The looks at the helpers of the linked sessions: one thread for the site, with or without an open page.
            self.looking = True
            link_health.start(self.settings)
        if time.monotonic() - self.swept >= pictures.SWEEP_SECONDS:
            self.swept = time.monotonic()
            # On a thread of its own, because this one accepts the connections.
            threading.Thread(target=self.keep_pictures, args=(pictures.of(self.settings.access).sweep,), daemon=True).start()
            threading.Thread(target=self.keep_files, args=(files.of(self.settings.access).sweep,), daemon=True).start()
            # A new step sweeps at its first call.
            threading.Thread(target=pictures.owner_sweeps(), daemon=True).start()

    def server_close(self):
        # A server that could not bind closes too, before it has looked.
        if self.looking:
            link_health.stop(self.settings)
        super().server_close()

    @staticmethod
    def keep_pictures(step):
        """A list that cannot be used refuses each picture, and the next request tries again. The chats go on."""
        try:
            step()
        except Refusal:
            print("Parlor Room cannot use its list of pictures", file=sys.stderr)

    @staticmethod
    def keep_files(step):
        """The same for the list of the files, which has a line of its own."""
        try:
            step()
        except Refusal:
            print("Parlor Room cannot use its list of files", file=sys.stderr)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.bind_address)
        self.server_port = self.server_address[1]

    def verify_request(self, request, address):
        request.settimeout(5)
        return any(ipaddress.ip_address(address[0]) in network for network in self.settings.clients)

    def process_request(self, request, address):
        # An address at its limit gives up its oldest connection that has sent no complete request, so idle
        # connections cannot keep the page out. It is refused only when every one is a stream or runs a handler.
        if not self.client_slots.acquire(address[0], request):
            self.shutdown_request(request)
            return
        # Allow a short response to finish without raising the worker limit.
        if self.connections.acquire(timeout=0.25):
            try:
                super().process_request(request, address)
            except BaseException:
                self.connections.release()
                self.client_slots.release(address[0], request)
                raise
        else:
            self.client_slots.release(address[0], request)
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        # The accepted socket names the connection in client_slots, also after TLS wraps it.
        accepted = request
        self.reading.connection = (address[0], accepted)
        try:
            if self.settings.certificate:
                started = time.monotonic()
                self.start_deadline(request, REQUEST_READ_SECONDS)
                try:
                    if request.recv(1, socket.MSG_PEEK) not in (b"", TLS_HANDSHAKE):
                        self.answer_plain_http(request)
                        self.close_request(request)
                        return
                    # Wrapping detaches the plain socket, so the deadline needs the wrapped one before the handshake.
                    request = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
                    self.start_deadline(request, max(0, REQUEST_READ_SECONDS - (time.monotonic() - started)))
                    if not self.client_slots.wrapped(address[0], accepted, request):
                        # Closed for a new connection while the detached plain socket was the one on record.
                        close_quietly(request)
                    request.do_handshake()
                except OSError:
                    self.close_request(request)
                    return
            else:
                self.start_deadline(request, REQUEST_READ_SECONDS)
            super().process_request_thread(request, address)
        finally:
            self.cancel_deadline()
            self.connections.release()
            self.client_slots.release(address[0], accepted)

    @staticmethod
    def plain_http_answer(host, hosts):
        """One sentence for a browser that still asks with http. It names an address only when the configuration has it,
        and nothing of the request, which is never parsed."""
        words = (f"This address moved to https://{host}" if host in hosts else
                 "This address uses https now. Open it again with https:// in place of http://")
        body = f"{words}\n".encode()
        return (b"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain; charset=utf-8\r\nCache-Control: no-store\r\n"
                b"X-Content-Type-Options: nosniff\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode() + b"\r\n\r\n" + body)

    def answer_plain_http(self, request):
        address, port = request.getsockname()[:2]
        name = f"[{address}]" if self.address_family == socket.AF_INET6 else address
        request.sendall(self.plain_http_answer(f"{name}:{port}", self.settings.hosts))
        # Unread bytes at the close would reset the connection, and the browser would drop the sentence.
        request.shutdown(socket.SHUT_WR)
        request.settimeout(1)
        for _ in range(PLAIN_HTTP_READS):
            if not request.recv(4096):
                break

    def start_deadline(self, request, seconds):
        """Close the connection this thread serves after `seconds`, in place of its earlier deadline."""
        self.stop_timer()
        timer = threading.Timer(seconds, close_quietly, (request,))
        timer.daemon = True
        timer.start()
        self.reading.deadline = timer

    def stop_timer(self):
        timer = getattr(self.reading, "deadline", None)
        if timer:
            timer.cancel()

    def cancel_deadline(self):
        """Stop the read deadline of the connection this thread serves and end its read phase: from here no new
        connection can close it. False: a new connection closed it first, so the caller must not act on the request."""
        self.stop_timer()
        connection = getattr(self.reading, "connection", None)
        if not connection:
            return True
        self.reading.connection = None
        return self.client_slots.read(*connection)

    def handle_error(self, request, address):
        # An exception message or traceback can contain a request or private path.
        labels = {BrokenPipeError: "client closed", ConnectionResetError: "reset",
                  TimeoutError: "timeout", PermissionError: "permission", ssl.SSLError: "TLS",
                  ssl.SSLEOFError: "TLS closed", FileNotFoundError: "missing file"}
        reason = labels.get(sys.exc_info()[0], "unexpected")
        print(f"Parlor Room connection failed ({reason})", file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    # The action word of the audit record that this request still owes, and who asked. A handler serves one request.
    post_audit = None
    actor = {}
    json_bytes = b""  # the body as it came, once `body` has checked it

    def log_message(self, *_):
        pass

    @property
    def settings(self):
        return self.server.settings

    def headers_for(self, code, kind, length=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; manifest-src 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if length is not None:
            self.send_header("Content-Length", str(length))

    def json_response(self, code, data, token=None, fields=None, retry_after=None, result=None, max_age=None):
        """Send `data`. A `token` sets the cookie, "" clears it, and None leaves it alone."""
        # An answer 204 has no body and no length.
        raw = b"" if code == 204 else json.dumps(data, ensure_ascii=True).encode()
        self.audit_response(code, fields, result)
        self.headers_for(code, "application/json; charset=utf-8", None if code == 204 else len(raw))
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        if token is not None:
            secure = "; Secure" if self.settings.scheme == "https" else ""
            seconds = (SESSION_SECONDS if max_age is None else max_age) if token else 0
            self.send_header("Set-Cookie", f"{COOKIE}={token}; Path=/api; HttpOnly; SameSite=Strict; Max-Age={seconds}{secure}")
        self.end_headers()
        self.wfile.write(raw)

    def blob_response(self, blob):
        self.audit_response(blob.code)
        # Not headers_for: its page policy would stand beside the policy of the handler.
        self.send_response(blob.code)
        self.send_header("Content-Type", blob.content_type)
        self.send_header("Content-Length", str(len(blob.data)))
        for name, value in blob.headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(blob.data)

    def answer(self, response, result=None):
        if isinstance(response, Blob):
            response = response.instead() or response
        if isinstance(response, Blob):
            self.blob_response(response)
        else:
            # A new session comes as `token`, and the cookie gets the attributes of every other one.
            self.json_response(response.code, response.data, token=response.token, fields=response.audit,
                               retry_after=response.retry_after, result=result, max_age=response.max_age)

    def same_origin_fetch(self):
        """Where the browser says from which site a request that changes something comes, it is this origin (design
        sign-in.md, section 8). A browser that sends no such header has passed the check of the Origin."""
        sent = self.headers.get_all("Sec-Fetch-Site", [])
        if sent and sent != ["same-origin"]:
            self.json_response(403, {"error": "Request origin is not allowed"}, result="origin_refused")
            return False
        return True

    def valid_request(self, write=False):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if (len(self.headers.get_all("Host", [])) != 1 or len(self.headers.get_all("Origin", [])) > 1
                or host not in self.settings.hosts or ((write or origin) and origin != f"{self.settings.scheme}://{host}")):
            self.json_response(403, {"error": "Request origin is not allowed"}, result="origin_refused")
            return False
        return True

    def session_token(self):
        try:
            cookie = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return ""
        return cookie[COOKIE].value if COOKIE in cookie else ""

    def principal(self):
        """Who the cookie stands for at this moment, or None. Each call asks the access file again."""
        return self.settings.access.principal(self.session_token())

    def authorized(self):
        """The principal of the cookie, who is the actor of this request from here on. None: the answer 401 is sent."""
        principal = self.principal()
        self.name_actor(principal)
        self.admitted(principal is not None)
        return principal

    def may_sign_out(self):
        """A session that is gone passes too: a second sign-out gets the answer of the first. No cookie is refused.
        The role is not asked: every role may leave."""
        self.name_actor(self.principal())
        return self.admitted(Access.well_formed(self.session_token()))

    def admitted(self, allowed):
        if not allowed:
            self.json_response(401, UNAUTHORIZED)
        return allowed

    def name_actor(self, principal):
        # The IDs of the access file only: never the cookie, its digest or the address.
        self.actor = {"actor_id": principal.account_id, "device_id": principal.device_id} if principal else {}

    def not_allowed(self, route):
        """The answer to a role below the minimum of `route`, and the action word of its audit record."""
        # A read has no action word of its own.
        self.post_audit = route.action or ("read" if self.command == "GET" else "write")
        return Response(403, {"error": "not_allowed"}, audit={"code": "not_allowed"})

    def role_allows(self, principal, url, route):
        """Whether the role reaches the route. The row has the key under which the route itself was found, so no other
        method, query or body finds a row with a lower role."""
        # Only a table that a test replaced by hand can hold a route without a row: it asks for the highest role.
        minimum = permission_role(self.server.permissions.get((self.command, url.path))) or ROLES[-1]
        if permitted(principal.role, minimum):
            return True
        self.answer(self.not_allowed(route))
        return False

    @staticmethod
    def stands_for(now, principal):
        """Whether `now`, a later look at the same cookie (a Principal, a Device or None), is still `principal`."""
        return (now is not None and now.account_id is not None
                and (now.account_id, now.role, now.revision)
                == (principal.account_id, principal.role, principal.revision))

    def moved(self, principal, now, route):
        """The refusal for a cookie that no longer stands for `principal`, or None while it does. Gone is 401, and
        another account, role or revision is 403, because what a handler makes is made for the role that it was given."""
        if now is None or now.account_id is None:
            return Response(401, UNAUTHORIZED)
        return None if self.stands_for(now, principal) else self.not_allowed(route)

    def do_GET(self):
        # A GET has no body: the request is read, and a stream may outlast the deadline.
        if not self.server.cancel_deadline() or not self.valid_request():
            return
        url = urlsplit(self.path)
        route = self.server.routes.get(("GET", url.path))
        if url.path in assets.TABLE:
            name, content_type = assets.TABLE[url.path]
            try:
                raw = (WEB / name).read_bytes()
            except FileNotFoundError:
                self.json_response(404, {"error": "Asset unavailable"})
                return
            self.headers_for(200, content_type, len(raw))
            self.end_headers()
            self.wfile.write(raw)
        elif not route:
            self.json_response(404, {"error": "Unknown route"})
        else:
            principal = self.authorized()
            if principal and self.role_allows(principal, url, route):
                self.answer_read(url, route, principal)

    def answer_read(self, url, route, principal):
        request = self.checked_request(url)
        # The device of the request is a second look at the cookie: the handler gets the role that was checked.
        refusal = self.moved(principal, request.device, route)
        if refusal:
            self.answer(refusal)
            return
        if url.path == HISTORY and not self.history_allowed(request):
            return
        response = route.handler(request)
        if isinstance(response, Stream):
            self.events(response.snapshots, principal)
        elif response.code != 200:
            self.answer(response)
        else:
            # A read can take long enough for the device to be revoked or its role to change, so content needs a
            # second look. The handler has returned: no lock of it is held here.
            self.answer(self.moved(principal, self.principal(), route) or response)

    def history_allowed(self, request):
        session = named_session(request)
        # An unknown session scans nothing; its handler answers 404.
        wait = self.server.history_limits.charge(session.id) if session else 0
        if wait:
            self.json_response(429, {"error": "Too many history requests", "retry_after": wait}, retry_after=wait)
        return not wait

    def events(self, snapshots, principal):
        # The account first: a person at their own limit takes no stream of the site, not even for a moment.
        if not self.server.account_streams.acquire(principal.account_id):
            self.json_response(503, {"error": "Too many streams"})
            return
        try:
            if not self.server.streams.acquire(blocking=False):
                self.json_response(503, {"error": "Too many streams"})
                return
            try:
                self.stream(snapshots, lambda: self.stands_for(self.principal(), principal))
            except OSError:
                pass
            finally:
                self.server.streams.release()
        finally:
            self.server.account_streams.release(principal.account_id)

    def stream(self, snapshots, same):
        """Send the snapshots while `same()` says that the cookie stands for the principal of the start. It is asked
        before and after each snapshot, also one that is only a heartbeat: the snapshots are made for one role, so a
        changed role ends the stream, and nothing made after the change is sent. During the wait it is asked again only
        when the access file was written. No lock is held across the wait."""
        self.headers_for(200, "text/event-stream; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"retry: 500\n\n")
        previous = None
        deadline = time.monotonic() + STREAM_SECONDS
        stamp = self.settings.access.stamp
        while time.monotonic() < deadline:
            # Taken before the answer of `same` that it belongs to, so that no write falls between.
            seen = stamp()
            if not same():
                break
            snapshot = next(snapshots, None)
            if snapshot is None or not same():
                break
            self.wfile.write(b"event: snapshot\ndata: " + snapshot + b"\n\n" if snapshot != previous else b"event: heartbeat\ndata: {}\n\n")
            self.wfile.flush()
            previous = snapshot
            following = min(time.monotonic() + STREAM_POLL_SECONDS, deadline)
            while (left := following - time.monotonic()) > 0:
                time.sleep(min(STREAM_LOOK_SECONDS, left))
                if (moved := stamp()) != seen:
                    seen = moved
                    if not same():
                        return
        if time.monotonic() >= deadline and same():
            self.wfile.write(b"event: rotate\ndata: {}\n\n")
            self.wfile.flush()

    def body(self, limit=None):
        """The JSON object of the body. `limit` is the lower limit of a route that has one. The exact bytes stay in
        `json_bytes`, because a touch is bound to their hash."""
        length = int(self.headers.get("Content-Length", 0))
        if self.headers.get_content_type() != "application/json" or not 0 < length <= min(limit or MAX_JSON, MAX_JSON):
            raise ValueError("A bounded JSON request is required")
        raw = self.rfile.read(length)
        if not self.server.cancel_deadline() or len(raw) != length:
            # The deadline, a new connection or the client cut the body; never act on the part that arrived.
            raise ValueError("The request body is incomplete")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        self.json_bytes = raw
        return body

    def upload(self, url, route, principal):
        """Check, read and handle the body of a bytes route. The length, the type and a free slot are checked before the read."""
        length = self.declared_length(route.max_line + route.max_bytes)
        if length is None:
            return Response(413, {"error": "body_too_large"}, audit={"code": "body_too_large"})
        content_type = self.headers.get_content_type()
        if len(self.headers.get_all("Content-Type", [])) != 1 or content_type not in route.types:
            return Response(415, {"error": "body_type"}, audit={"code": "body_type"})
        if not self.server.uploads.acquire(blocking=False):
            return Response(503, {"error": "Too many uploads"}, audit={"code": "too_many_uploads"})
        # Held until the handler is done with the bytes, not only while they arrive.
        try:
            raw = self.raw_body(length, route)
            if raw is None:
                return Response(413, {"error": "body_too_large"}, audit={"code": "body_too_large"})
            request = self.checked_request(url, raw=raw, content_type=content_type)
            # The read can take long enough for the device to be revoked or its role to change. The device was
            # made after the read, so its fields are the look of now.
            refusal = self.moved(principal, request.device, route)
            if refusal:
                return refusal
            # The device itself is asked too, as each handler asks it again before it stores.
            if not request.device.allowed():
                return Response(401, UNAUTHORIZED)
            return route.handler(request)
        finally:
            self.server.uploads.release()

    def declared_length(self, limit):
        """The one plain Content-Length from 1 to `limit`, or None when the size is not known or not allowed."""
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            return None
        # int() alone also takes a sign, an underscore and other digits, and raises on a very long number.
        if not re.fullmatch(r"[0-9]{1,18}", lengths[0].strip(" \t")):
            return None
        length = int(lengths[0])
        return length if 0 < length <= limit else None

    def raw_body(self, length, route):
        """The bytes of the body, or None when its first line shows that the content after it is over the limit."""
        # A signed-in upload that holds one of the upload slots is past the read phase: no new connection closes it.
        if not self.server.cancel_deadline():
            raise ValueError("The request body is incomplete")
        self.server.start_deadline(self.request, UPLOAD_READ_SECONDS)
        pieces = []
        left = length
        try:
            if route.max_line:
                pieces.append(self.rfile.readline(min(route.max_line, left)))
                left -= len(pieces[0])
                # The declared length holds the line too, so only now the size of the content is known.
                if left > route.max_bytes:
                    return None
            while left:
                piece = self.rfile.read(min(UPLOAD_PIECE, left))
                if not piece:
                    break
                pieces.append(piece)
                left -= len(piece)
        except OSError:
            # A stalled or reset upload is a cut body, not a provider failure.
            pass
        finally:
            self.server.cancel_deadline()
        if left:
            raise ValueError("The request body is incomplete")
        return b"".join(pieces)

    def checked_request(self, url, body=None, raw=None, content_type=None, peer=None):
        """What a handler receives, once the Host, the Origin, the cookie and the body have passed."""
        return Request(settings=self.settings, query=parse_qs(url.query), body=body,
                       device=Device(self.settings.access, self.session_token(), identify=peer is None),
                       raw=raw, content_type=content_type, peer=peer)

    def audit_response(self, code, fields=None, result=None):
        """Write the record that this request owes, once. A 403 is a refused role or a refusal of a handler; the
        refusal of an Origin and a throttled sign-in name their own `result`. `fields` as a tuple is one record each."""
        action = self.post_audit
        if action:
            self.post_audit = None
            result = result or {200: "accepted", 201: "accepted", 204: "accepted", 401: "unauthorized", 403: "refused",
                                409: "refused", 413: "invalid_input", 415: "invalid_input", 422: "invalid_input",
                                503: "unconfirmed"}.get(code, "error")
            # The actor last: a handler cannot name another one.
            for each in fields if isinstance(fields, tuple) else (fields,):
                audit(action, result, **{**(each or {}), **self.actor})

    def do_POST(self):
        url = urlsplit(self.path)
        route = self.server.routes.get(("POST", url.path))
        # Set before the checks, so a refused write leaves its record too.
        self.post_audit = "enroll" if url.path == ENROLL else route and route.action
        try:
            if self.valid_request(write=True) and self.same_origin_fetch():
                self.post_action(url, route)
        finally:
            self.audit_response(500)

    def post_action(self, url, route):
        try:
            if url.path == ENROLL:
                self.enroll()
            elif not route:
                self.json_response(404, {"error": "Unknown route"})
            elif url.path in CEREMONIES:
                self.ceremony(url, route)
            elif url.path == LOGOUT:
                if self.may_sign_out():
                    response = route.handler(self.checked_request(url, self.body()))
                    self.json_response(response.code, response.data, token="")
            else:
                principal = self.authorized()
                # The role comes before the body: a refused write is not read and reaches no handler.
                if not principal or not self.role_allows(principal, url, route):
                    return
                if route.body == "bytes":
                    self.answer(self.upload(url, route, principal))
                else:
                    request = self.checked_request(url, self.body())
                    # The device was made after the body came: the handler gets the role that was checked.
                    refusal = self.moved(principal, request.device, route)
                    if refusal:
                        self.answer(refusal)
                        return
                    if permission_touch(self.server.permissions.get((self.command, url.path))):
                        response = touch.authorize(
                            request, route, url.path, self.json_bytes, actor=principal, token=self.session_token(),
                            proofs=self.headers.get_all(touch.HEADER, []), peer=self.client_address[0],
                            enroll_limit=self.server.enroll_limit,
                        )
                        self.answer(response, result="throttled" if response.code == 429 else None)
                    else:
                        self.answer(route.handler(request))
        except FAILURES as exc:
            self.answer(failure(exc))

    def place_taken(self, peer):
        """Take the place of a sign-in try in the two throttles, of the peer and of the site. False: the answer 429
        is sent. The peer is the address of the connection: no header names it."""
        wait = self.server.enroll_limit.reserve(peer)
        if wait:
            self.json_response(429, {"error": "Too many sign-in attempts", "retry_after": wait}, retry_after=wait,
                               result="throttled")
        return not wait

    def browser(self):
        """For the time of a sign-in: the access file names the new passkey and session after the kind of device that
        this browser reports. The header goes to `access.browser` and nowhere else: it is not stored and not logged."""
        named = getattr(self.settings.access, "browser", None)
        return named(self.headers.get("User-Agent")) if callable(named) else nullcontext()

    def ceremony(self, url, route):
        """One step of a passkey ceremony, without a cookie. As for the enrollment, a try takes its place before the
        key or the passkey is looked at, and a refusal (401) keeps it: guesses at the same moment cannot all pass."""
        self.actor = {"actor_id": ANONYMOUS}
        body = self.body(route.max_bytes)
        peer = self.client_address[0]
        if not self.place_taken(peer):
            return
        with self.browser():
            response = route.handler(self.checked_request(url, body, peer=peer))
            if response.code == 200 and response.data.get("purpose") == "prove":
                # A new passkey now waits for its proof, which is another request: this browser is the one that made it.
                made, = response.data["publicKey"]["allowCredentials"]
                self.settings.access.registered(body["key"], made["id"])
        if response.code != 401:
            self.server.enroll_limit.give_back(peer)
        if response.token:
            # The person who signed in, by the IDs of the access file.
            self.name_actor(self.settings.access.principal(response.token))
        self.json_response(response.code, response.data, token=response.token, fields=response.audit,
                           result="throttled" if response.code == 429 else None)

    def enroll(self):
        """Redeem a sign-in key. A try takes its place before the key is looked at, and only a success gives it back,
        so guesses at the same moment cannot all pass."""
        self.actor = {"actor_id": ANONYMOUS}
        offered = self.body().get("key")
        peer = self.client_address[0]
        if not self.place_taken(peer):
            return
        # The cookie of this browser goes too: a link for another account ends the old session in the same write.
        with self.browser():
            token = self.settings.access.redeem(offered, previous=self.session_token())
        if not token:
            # One body for a key that is unknown, used, expired or of a disabled account: a guess learns nothing.
            self.json_response(401, {"error": "Enrollment link expired or was already used"})
            return
        self.server.enroll_limit.give_back(peer)
        # The new device made no request yet: the record of a success names no actor.
        self.actor = {}
        self.json_response(200, {"ok": True}, token)
