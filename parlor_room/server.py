"""Open Parlor Room without starting a provider process."""

import argparse
import http.cookies
import ipaddress
import json
import math
import os
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from . import assets, logout_api, sessions
from .access import COOKIE, SESSION_SECONDS, Access
from .audit import audit
from .config_store import ConfigError, read_served_config, validated
from .first_setup import add_arguments as add_setup_arguments, run_check, run_setup
from .logout_api import LOGOUT
from .messages import MAX_JSON, MessageError
from .registry import confirm, join, link, unlink
from .room import cli as member_cli
from .routes import ENROLL, Blob, Device, Request, Response, Stream, build_table, load_table
from .sessions_api import named_session


# The page files come from the table assets.py scans once at start; WEB stays here so a test can point it elsewhere.
WEB = assets.WEB
STREAM_SECONDS = 25
STREAM_POLL_SECONDS = 1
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


def close_quietly(request):
    try:
        # SSLSocket.shutdown drops its TLS state, which the worker thread may still be using.
        socket.socket.shutdown(request, socket.SHUT_RDWR)
    except OSError:
        pass


def api_table():
    """The table of routes.py with the sign-out, whose cookie check and cookie are handled here as for ENROLL."""
    return build_table([SimpleNamespace(__name__="routes.py", ROUTES=load_table()), logout_api])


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


class Server(ThreadingHTTPServer):
    # A cold page opens a burst of short connections for separate assets.
    request_queue_size = 32

    def __init__(self, settings, address=None, connections=None, streams=None, client_slots=None,
                 history_limits=None, uploads=None):
        self.settings = settings
        # Before the socket opens: a table with a path named twice must stop the start.
        self.routes = api_table()
        self.bind_address = address or settings.binds[0]
        self.address_family = socket.AF_INET6 if self.bind_address.version == 6 else socket.AF_INET
        self.connections = connections or threading.BoundedSemaphore(16)
        self.streams = streams or threading.BoundedSemaphore(8)
        self.client_slots = client_slots or ClientSlots()
        self.history_limits = history_limits or HistoryLimits()
        self.uploads = uploads or threading.BoundedSemaphore(UPLOADS_AT_ONCE)
        self.reading = threading.local()
        super().__init__((str(self.bind_address), settings.port), Handler)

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

    def json_response(self, code, data, token=None, fields=None, retry_after=None):
        """Send `data`. A `token` sets the cookie, "" clears it, and None leaves it alone."""
        # An answer 204 has no body and no length.
        raw = b"" if code == 204 else json.dumps(data, ensure_ascii=True).encode()
        self.audit_response(code, fields)
        self.headers_for(code, "application/json; charset=utf-8", None if code == 204 else len(raw))
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        if token is not None:
            secure = "; Secure" if self.settings.scheme == "https" else ""
            seconds = SESSION_SECONDS if token else 0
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

    def answer(self, response):
        if isinstance(response, Blob):
            self.blob_response(response)
        else:
            self.json_response(response.code, response.data, fields=response.audit)

    def valid_request(self, write=False):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if (len(self.headers.get_all("Host", [])) != 1 or len(self.headers.get_all("Origin", [])) > 1
                or host not in self.settings.hosts or ((write or origin) and origin != f"{self.settings.scheme}://{host}")):
            self.json_response(403, {"error": "Request origin is not allowed"})
            return False
        return True

    def session_token(self):
        try:
            cookie = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return ""
        return cookie[COOKIE].value if COOKIE in cookie else ""

    def authorized(self):
        return self.admitted(self.settings.access.allows(self.session_token()))

    def may_sign_out(self):
        """A session that is gone passes too: a second sign-out gets the answer of the first. No cookie is refused."""
        return self.admitted(Access.well_formed(self.session_token()))

    def admitted(self, allowed):
        if not allowed:
            self.json_response(401, {"error": "Open a one-time Parlor Room link"})
        return allowed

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
        elif self.authorized():
            request = self.checked_request(url)
            if url.path == HISTORY and not self.history_allowed(request):
                return
            response = route.handler(request)
            if isinstance(response, Stream):
                self.events(response.snapshots)
            # A read can take long enough for the device to be revoked, so content needs a second look.
            elif response.code != 200 or self.authorized():
                self.answer(response)

    def history_allowed(self, request):
        session = named_session(request)
        # An unknown session scans nothing; its handler answers 404.
        wait = self.server.history_limits.charge(session.id) if session else 0
        if wait:
            self.json_response(429, {"error": "Too many history requests", "retry_after": wait}, retry_after=wait)
        return not wait

    def events(self, snapshots):
        if not self.server.streams.acquire(blocking=False):
            self.json_response(503, {"error": "Too many streams"})
            return
        token = self.session_token()
        try:
            self.headers_for(200, "text/event-stream; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"retry: 500\n\n")
            previous = None
            deadline = time.monotonic() + STREAM_SECONDS
            while time.monotonic() < deadline and self.settings.access.allows(token):
                snapshot = next(snapshots, None)
                if snapshot is None or not self.settings.access.allows(token):
                    break
                self.wfile.write(b"event: snapshot\ndata: " + snapshot + b"\n\n" if snapshot != previous else b"event: heartbeat\ndata: {}\n\n")
                self.wfile.flush()
                previous = snapshot
                time.sleep(min(STREAM_POLL_SECONDS, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline and self.settings.access.allows(token):
                self.wfile.write(b"event: rotate\ndata: {}\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            self.server.streams.release()

    def body(self):
        length = int(self.headers.get("Content-Length", 0))
        if self.headers.get_content_type() != "application/json" or not 0 < length <= MAX_JSON:
            raise ValueError("A bounded JSON request is required")
        raw = self.rfile.read(length)
        if not self.server.cancel_deadline() or len(raw) != length:
            # The deadline, a new connection or the client cut the body; never act on the part that arrived.
            raise ValueError("The request body is incomplete")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        return body

    def upload(self, url, route):
        """Check, read and handle the body of a bytes route. The length, the type and a free slot are checked before the read."""
        length = self.declared_length(route.max_bytes)
        if length is None:
            return Response(413, {"error": "body_too_large"}, audit={"code": "body_too_large"})
        content_type = self.headers.get_content_type()
        if len(self.headers.get_all("Content-Type", [])) != 1 or content_type not in route.types:
            return Response(415, {"error": "body_type"}, audit={"code": "body_type"})
        if not self.server.uploads.acquire(blocking=False):
            return Response(503, {"error": "Too many uploads"}, audit={"code": "too_many_uploads"})
        # Held until the handler is done with the bytes, not only while they arrive.
        try:
            request = self.checked_request(url, raw=self.raw_body(length), content_type=content_type)
            # The read can take long enough for the device to be revoked.
            if not request.device.allowed():
                return Response(401, {"error": "Open a one-time Parlor Room link"})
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

    def raw_body(self, length):
        # A signed-in upload that holds one of the upload slots is past the read phase: no new connection closes it.
        if not self.server.cancel_deadline():
            raise ValueError("The request body is incomplete")
        self.server.start_deadline(self.request, UPLOAD_READ_SECONDS)
        pieces = []
        left = length
        try:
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

    def checked_request(self, url, body=None, raw=None, content_type=None):
        """What a handler receives, once the Host, the Origin, the cookie and the body have passed."""
        return Request(settings=self.settings, query=parse_qs(url.query), body=body,
                       device=Device(self.settings.access, self.session_token()), raw=raw, content_type=content_type)

    def audit_response(self, code, fields=None):
        action = getattr(self, "post_audit", None)
        if action:
            self.post_audit = None
            result = {200: "accepted", 201: "accepted", 204: "accepted", 401: "unauthorized", 403: "origin_refused",
                      409: "refused", 413: "invalid_input", 415: "invalid_input", 422: "invalid_input", 503: "unconfirmed"}.get(code, "error")
            audit(action, result, **(fields or {}))

    def do_POST(self):
        url = urlsplit(self.path)
        route = self.server.routes.get(("POST", url.path))
        # Set before the checks, so a refused write leaves its record too.
        self.post_audit = "enroll" if url.path == ENROLL else route and route.action
        try:
            if self.valid_request(write=True):
                self.post_action(url, route)
        finally:
            self.audit_response(500)

    def post_action(self, url, route):
        try:
            if url.path == ENROLL:
                token = self.settings.access.redeem(self.body().get("key"))
                if token:
                    self.json_response(200, {"ok": True}, token)
                else:
                    self.json_response(401, {"error": "Enrollment link expired or was already used"})
            elif not route:
                self.json_response(404, {"error": "Unknown route"})
            elif url.path == LOGOUT:
                if self.may_sign_out():
                    response = route.handler(self.checked_request(url, self.body()))
                    self.json_response(response.code, response.data, token="")
            elif self.authorized():
                if route.body == "bytes":
                    self.answer(self.upload(url, route))
                else:
                    self.answer(route.handler(self.checked_request(url, self.body())))
        except MessageError as exc:
            self.json_response(422, {"error": str(exc)})
        except (ValueError, RecursionError):
            self.json_response(409, {"error": "The input was invalid, disabled, or no longer current"})
        except (OSError, RuntimeError):
            self.json_response(503, {"error": "Provider unavailable or delivery unconfirmed"})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="parlor-room", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="serve the configured private room").add_argument("config", type=Path)
    for command, help_text in (("key", "reset access and create a one-use link"),
                               ("enroll-device", "create an additional one-use device link")):
        enrollment = commands.add_parser(command, help=help_text)
        enrollment.add_argument("config", type=Path)
        enrollment.add_argument("origin")
    linker = commands.add_parser("link", help="as an agent's owner, register its session in a grant folder")
    linker.add_argument("folder", type=Path)
    linker.add_argument("--provider", required=True)
    linker.add_argument("--transcript")
    linker.add_argument("--read-socket")
    linker.add_argument("--input-socket")
    linker.add_argument("--pid", type=int, help="the provider process, pinned by its start time")
    linker.add_argument("--id", help="a unique session ID; the default is the next free <provider>-<folder tag>-<n>")
    linker.add_argument("--label")
    linker.add_argument("--send", action="store_true", help="ask for sends; the grant must allow them")
    linker.add_argument("--room", action="store_true", help="also let the agent into the rooms of the site; needs --id and --handle")
    linker.add_argument("--handle", help="with --room: the name after the @, 2 to 24 characters of a-z, 0-9 and -")
    linker.add_argument("--no-wake", action="store_true", help="with --room: make no wake switch at the first link")
    linker.add_argument("--wake-socket", help="with --room: the socket of its wake endpoint; the default is FOLDER/ID.wake.sock, for Codex the read socket")
    linker.add_argument("--socket", help="with the first --room of an account: the member socket of the site")
    linker.add_argument("--console-uid", type=int, help="with the first --room of an account: the UID that runs Parlor Room")
    unlinker = commands.add_parser("unlink", help="as an agent's owner, remove its registration")
    unlinker.add_argument("folder", type=Path)
    unlinker.add_argument("id")
    add_setup_arguments(commands)
    member_cli.add_arguments(commands)
    args = parser.parse_args(argv)
    if args.command == "member":
        # The member command runs as an agent's own account. It reads no console configuration; room/cli.py
        # owns its options and its exit status.
        status = member_cli.run(args)
        if status:
            parser.exit(status)
        return
    if args.command in ("link", "unlink"):
        try:
            if args.command == "unlink":
                unlink(args.folder, args.id)
                print(f"Removed {args.id}. Parlor Room drops it on its next read.")
            else:
                room, lines = None, []
                if args.room:
                    member_file, room, lines = join(args.folder, args.id, args.handle, pinned=args.pid is not None,
                                                    wake_socket=args.wake_socket, read_socket=args.read_socket,
                                                    member_socket=args.socket, console_uid=args.console_uid, wake=not args.no_wake)
                identifier = link(args.folder, args.provider, transcript=args.transcript,
                                  read_socket=args.read_socket, input_socket=args.input_socket, pid=args.pid,
                                  identifier=args.id, label=args.label, send=args.send, room=room)
                print(f"Linked {identifier}. Parlor Room verifies it and adds it on its next read.")
                if args.room:
                    lines.append(confirm(member_file, args.id, args.handle))
                for line in filter(None, lines):
                    print(line)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        return
    if args.command in ("setup", "check"):
        try:
            (run_setup if args.command == "setup" else run_check)(args, sessions.Settings)
        except (OSError, ConfigError) as exc:
            parser.exit(1, f"parlor-room: {exc}\n")
        return
    try:
        settings = validated(read_served_config(args.config), sessions.Settings)
    except ConfigError as exc:
        parser.exit(1, f"parlor-room: Refused: {exc}. Run: parlor-room check {args.config}\n")
    if args.command != "serve":
        origin = args.origin
        can_enroll = (sys.stdout.isatty() if settings.enrollment_uid is None
                      else os.geteuid() == settings.enrollment_uid)
        if not can_enroll or origin not in {f"{settings.scheme}://{host}" for host in settings.hosts}:
            parser.error("Use the configured enrollment account and origin")
        action = "reset_access" if args.command == "key" else "create_enrollment"
        try:
            key = settings.access.issue(reset=args.command == "key")
        except (OSError, ValueError):
            audit(action, "failed")
            raise
        audit(action, "accepted")
        print(f"{origin}/#key={key}")
        return
    tls = None
    if settings.certificate:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(settings.certificate, settings.private_key)
    connections = threading.BoundedSemaphore(16)
    streams = threading.BoundedSemaphore(8)
    client_slots = ClientSlots()
    history_limits = HistoryLimits()
    uploads = threading.BoundedSemaphore(UPLOADS_AT_ONCE)
    with ExitStack() as listeners:
        # A site without a room can make its first one on the page. A Windows host runs no room at all.
        from . import room
        if not room.WINDOWS:
            from .room import service
            try:
                listeners.enter_context(service.running(settings))
            except (OSError, ValueError) as exc:
                parser.exit(1, f"parlor-room: The room does not start: {exc}\n")
        servers = [listeners.enter_context(Server(settings, address, connections, streams, client_slots,
                                                  history_limits, uploads))
                   for address in settings.binds]
        for server in servers:
            server.tls = tls
        for server in servers[1:]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            servers[0].serve_forever()
        finally:
            for server in servers[1:]:
                server.shutdown()


if __name__ == "__main__":
    main()
