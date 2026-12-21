"""Open Parlor Room without starting a provider process."""

import argparse
import http.cookies
import ipaddress
import json
import os
import socket
import socketserver
import ssl
import sys
import threading
import time
from contextlib import ExitStack, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import assets, sessions
from .access import COOKIE, SESSION_SECONDS, Access
from .audit import audit
from .config_store import ConfigError, read_config, validated
from .first_setup import add_arguments as add_setup_arguments, run_check, run_setup
from .messages import MAX_JSON, MessageError
from .registry import link, unlink


# The page files come from the table assets.py scans once at start; WEB stays here so a test can point it elsewhere.
WEB = assets.WEB
STREAM_SECONDS = 25
STREAM_POLL_SECONDS = 1
# The whole request must arrive in this time: the socket timeout alone restarts with every byte.
REQUEST_READ_SECONDS = 10
# Below the shared limit of 16, so one address cannot take every slot.
PER_CLIENT_CONNECTIONS = 12
POST_ACTIONS = {"/api/enroll": "enroll", "/api/send": "send", "/api/decision": "decision", "/api/control": "turn_control"}


def close_quietly(request):
    try:
        # SSLSocket.shutdown drops its TLS state, which the worker thread may still be using.
        socket.socket.shutdown(request, socket.SHUT_RDWR)
    except OSError:
        pass


class ClientSlots:
    """Count the open connections of each client address."""

    def __init__(self):
        self.lock = threading.Lock()
        self.counts = {}

    def acquire(self, client):
        with self.lock:
            count = self.counts.get(client, 0)
            if count >= PER_CLIENT_CONNECTIONS:
                return False
            self.counts[client] = count + 1
            return True

    def release(self, client):
        with self.lock:
            self.counts[client] -= 1
            if not self.counts[client]:
                del self.counts[client]


class Server(ThreadingHTTPServer):
    # A cold page opens a burst of short connections for separate assets.
    request_queue_size = 32

    def __init__(self, settings, address=None, connections=None, streams=None, client_slots=None):
        self.settings = settings
        self.bind_address = address or settings.binds[0]
        self.address_family = socket.AF_INET6 if self.bind_address.version == 6 else socket.AF_INET
        self.connections = connections or threading.BoundedSemaphore(16)
        self.streams = streams or threading.BoundedSemaphore(8)
        self.client_slots = client_slots or ClientSlots()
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
        if not self.client_slots.acquire(address[0]):
            self.shutdown_request(request)
            return
        # Allow a short response to finish without raising the worker limit.
        if self.connections.acquire(timeout=0.25):
            try:
                super().process_request(request, address)
            except BaseException:
                self.connections.release()
                self.client_slots.release(address[0])
                raise
        else:
            self.client_slots.release(address[0])
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            if self.settings.certificate:
                try:
                    # Wrapping detaches the plain socket, so the deadline needs the wrapped one before the handshake.
                    request = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
                    self.start_deadline(request)
                    request.do_handshake()
                except OSError:
                    self.close_request(request)
                    return
            else:
                self.start_deadline(request)
            super().process_request_thread(request, address)
        finally:
            self.cancel_deadline()
            self.connections.release()
            self.client_slots.release(address[0])

    def start_deadline(self, request):
        timer = threading.Timer(REQUEST_READ_SECONDS, close_quietly, (request,))
        timer.daemon = True
        timer.start()
        self.reading.deadline = timer

    def cancel_deadline(self):
        """Stop the read deadline of the connection this thread serves."""
        timer = getattr(self.reading, "deadline", None)
        if timer:
            timer.cancel()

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

    def json_response(self, code, data, token=None):
        raw = json.dumps(data, ensure_ascii=True).encode()
        self.audit_response(code)
        self.headers_for(code, "application/json; charset=utf-8", len(raw))
        if token:
            secure = "; Secure" if self.settings.scheme == "https" else ""
            self.send_header("Set-Cookie", f"{COOKIE}={token}; Path=/api; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}{secure}")
        self.end_headers()
        self.wfile.write(raw)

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
        if self.settings.access.allows(self.session_token()):
            return True
        self.json_response(401, {"error": "Open a one-time Parlor Room link"})
        return False

    def do_GET(self):
        # A GET has no body: the request is read, and a stream may outlast the deadline.
        self.server.cancel_deadline()
        if not self.valid_request():
            return
        route = urlsplit(self.path)
        if route.path in assets.TABLE:
            name, content_type = assets.TABLE[route.path]
            try:
                raw = (WEB / name).read_bytes()
            except FileNotFoundError:
                self.json_response(404, {"error": "Asset unavailable"})
                return
            self.headers_for(200, content_type, len(raw))
            self.end_headers()
            self.wfile.write(raw)
        elif route.path in ("/api/sessions", "/api/events", "/api/history") and self.authorized():
            if route.path == "/api/sessions":
                include_summary = parse_qs(route.query).get("summary") == ["1"]
                sessions = []
                for item in self.settings.sessions.values():
                    description = item.description()
                    if include_summary:
                        description["summary"] = item.summary()
                    sessions.append(description)
                if not include_summary or self.authorized():
                    self.json_response(200, {"sessions": sessions, "site": self.settings.site.description()})
            else:
                session = self.settings.sessions.get(parse_qs(route.query).get("session", [""])[0])
                if session and route.path == "/api/history":
                    params = parse_qs(route.query)
                    try:
                        with session.lock:
                            page = session.adapter.earlier_page(params.get("generation", [""])[0],
                                                                params.get("before", [""])[0])
                    except (ValueError, OSError, RuntimeError):
                        self.json_response(409, {"error": "Refresh the conversation"})
                        return
                    if self.authorized():
                        self.json_response(200, page)
                elif session:
                    self.events(session)
                else:
                    self.json_response(404, {"error": "Unknown session"})
        elif route.path not in ("/api/sessions", "/api/events", "/api/history"):
            self.json_response(404, {"error": "Unknown route"})

    def events(self, session):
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
                snapshot = session.snapshot()
                if not self.settings.access.allows(token):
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
        self.server.cancel_deadline()
        if len(raw) != length:
            # The deadline or the client cut the body; never act on the part that arrived.
            raise ValueError("The request body is incomplete")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        return body

    def audit_response(self, code):
        action = getattr(self, "post_audit", None)
        if action:
            self.post_audit = None
            result = {200: "accepted", 401: "unauthorized", 403: "origin_refused",
                      409: "refused", 422: "invalid_input", 503: "unconfirmed"}.get(code, "error")
            audit(action, result)

    def do_POST(self):
        path = urlsplit(self.path).path
        self.post_audit = POST_ACTIONS.get(path)
        try:
            if self.valid_request(write=True):
                self.post_action(path)
        finally:
            self.audit_response(500)

    def post_action(self, path):
        try:
            if path == "/api/enroll":
                token = self.settings.access.redeem(self.body().get("key"))
                if token:
                    self.json_response(200, {"ok": True}, token)
                else:
                    self.json_response(401, {"error": "Enrollment link expired or was already used"})
                return
            if path not in ("/api/send", "/api/decision", "/api/control"):
                self.json_response(404, {"error": "Unknown route"})
                return
            if not self.authorized():
                return
            body = self.body()
            session_id = body.get("session")
            session = self.settings.sessions.get(session_id) if isinstance(session_id, str) else None
            with session.lock if session else nullcontext(), self.settings.access.locked():
                if not self.authorized():
                    return
                if not session:
                    self.json_response(404, {"error": "Unknown session"})
                    return
                if path == "/api/send":
                    message, generation = body.get("text"), body.get("generation")
                    if not isinstance(generation, str) or len(generation) != 32:
                        raise ValueError("The draft needs a current session")
                    session.send(message, generation)
                elif path == "/api/control":
                    action, token, generation = body.get("action"), body.get("token"), body.get("generation")
                    if (action != "stop" or
                            any(not isinstance(field, str) or len(field) != 32 for field in (token, generation))):
                        raise ValueError("Invalid turn control")
                    session.control(action, token, generation)
                else:
                    request_id, decision = body.get("id"), body.get("decision")
                    if not isinstance(request_id, str) or len(request_id) > 256 or decision not in ("accept", "decline"):
                        raise ValueError("Invalid decision")
                    session.decide(request_id, decision)
            self.json_response(200, {"ok": True})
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
    unlinker = commands.add_parser("unlink", help="as an agent's owner, remove its registration")
    unlinker.add_argument("folder", type=Path)
    unlinker.add_argument("id")
    add_setup_arguments(commands)
    args = parser.parse_args(argv)
    if args.command in ("link", "unlink"):
        try:
            if args.command == "unlink":
                unlink(args.folder, args.id)
                print(f"Removed {args.id}. Parlor Room drops it on its next read.")
            else:
                identifier = link(args.folder, args.provider, transcript=args.transcript,
                                  read_socket=args.read_socket, input_socket=args.input_socket, pid=args.pid,
                                  identifier=args.id, label=args.label, send=args.send)
                print(f"Linked {identifier}. Parlor Room verifies it and adds it on its next read.")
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
        settings = validated(read_config(args.config), sessions.Settings)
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
    with ExitStack() as listeners:
        servers = [listeners.enter_context(Server(settings, address, connections, streams, client_slots))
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
