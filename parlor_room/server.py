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

from .access import COOKIE, SESSION_SECONDS, Access
from .audit import audit
from .codex_adapter import CodexAdapter
from .codex_read_bridge import CodexBridgeAdapter
from .config_store import ConfigError, read_config, validated
from .first_setup import add_arguments as add_setup_arguments, run_check, run_setup
from .held_queue import HeldQueue
from .messages import MAX_JSON, MessageError
from .registry import Registry, link, parse_grants, unlink
from .site_config import load_site_config
from .snapshot import Adapter, Snapshot
from .transcript import TRANSCRIPT_FORMATS, TranscriptAdapter
from .windows_codex import PipeCodexAdapter


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/ui-dom.js": ("ui-dom.js", "text/javascript; charset=utf-8"),
    "/ui-sessions.js": ("ui-sessions.js", "text/javascript; charset=utf-8"),
    "/ui-messages.js": ("ui-messages.js", "text/javascript; charset=utf-8"),
    "/ui-queue.js": ("ui-queue.js", "text/javascript; charset=utf-8"),
    "/ui-composer.js": ("ui-composer.js", "text/javascript; charset=utf-8"),
    "/ui-connection.js": ("ui-connection.js", "text/javascript; charset=utf-8"),
    "/ui-settings.js": ("ui-settings.js", "text/javascript; charset=utf-8"),
    "/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/transcript-view.js": ("transcript-view.js", "text/javascript; charset=utf-8"),
    "/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    "/device-prefs.js": ("device-prefs.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/first-setup.js": ("first-setup.js", "text/javascript; charset=utf-8"),
    "/session-details.js": ("session-details.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/sessions.css": ("sessions.css", "text/css; charset=utf-8"),
    "/messages.css": ("messages.css", "text/css; charset=utf-8"),
    "/queue.css": ("queue.css", "text/css; charset=utf-8"),
    "/composer.css": ("composer.css", "text/css; charset=utf-8"),
    "/settings.css": ("settings.css", "text/css; charset=utf-8"),
    "/layout.css": ("layout.css", "text/css; charset=utf-8"),
    "/markdown.css": ("markdown.css", "text/css; charset=utf-8"),
    "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
}
WEB = Path(__file__).with_name("web")
PRIVATE_NETS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")))
STREAM_SECONDS = 25
STREAM_POLL_SECONDS = 1
POST_ACTIONS = {"/api/enroll": "enroll", "/api/send": "send", "/api/decision": "decision", "/api/control": "turn_control"}


def codex_session(config):
    if "read_pipe" in config:
        if config.get("send") is True or config.get("approvals") is True:
            raise ValueError("The Windows Codex link only reads")
        return PipeCodexAdapter(config["read_pipe"])
    if "read_socket" in config:
        if config.get("approvals") is True:
            raise ValueError("A Codex owner socket cannot send approval decisions")
        return CodexBridgeAdapter(config["read_socket"], config["owner_uid"])
    return CodexAdapter(config["socket"], config["thread"], allow_send=config.get("send") is True,
                        allow_approvals=config.get("approvals") is True, owner_uid=config.get("owner_uid"))


def transcript_session(config):
    endpoint = config["input_socket"] if config.get("send") is True else None
    return TranscriptAdapter(config["transcript"], endpoint, provider=config["provider"],
                             input_uid=config.get("input_uid"), owner_process=config.get("owner_process"),
                             owner_uid=config.get("owner_uid"))


ADAPTERS = {"codex": codex_session, **dict.fromkeys(TRANSCRIPT_FORMATS, transcript_session)}


class Session:
    def __init__(self, config):
        self.id = config["id"]
        self.label = config["label"]
        self.provider = config["provider"]
        self.send_enabled = config.get("send") is True
        factory = ADAPTERS.get(self.provider)
        if factory is None:
            raise ValueError("Unknown provider")
        self.adapter: Adapter = factory(config)
        self.approvals_enabled = self.adapter.supports_approvals and config.get("approvals") is True
        # A provider with a proven native queue keeps it; the others wait in Parlor's queue.
        self.held = None if self.adapter.queued_input else HeldQueue(self.adapter.multiline)
        self.busy = False
        self.generation = None
        self.lock = threading.RLock()
        self.cached = b""
        self.refreshed = 0
        self.last_activity = 0

    def description(self):
        return {"id": self.id, "label": self.label, "provider": self.provider,
                "send": self.send_enabled, "approvals": self.approvals_enabled,
                "multiline": self.adapter.multiline, "queuedInput": self.adapter.queued_input}

    def summary(self):
        snapshot = json.loads(self.snapshot())
        return {"status": snapshot["status"],
                "working": bool(snapshot.get("controls", {}).get("active")),
                "pending": len(snapshot["pending"]),
                "lastActivity": snapshot["last_activity"]}

    def read(self):
        try:
            result = self.adapter.snapshot()
        except (OSError, RuntimeError, ValueError):
            result = Snapshot(events=[], pending=[], status="Provider unavailable", send=False,
                              generation=None, delivery=None)
        if not self.approvals_enabled:
            result["pending"] = []
        result["send"] = self.send_enabled and result.get("send", False)
        if not result["send"]:
            result.pop("controls", None)
        return result

    def show_held(self, result):
        self.busy = result.get("phase") == "busy"
        self.generation = result.get("generation")
        if self.held is None or not self.send_enabled:
            return
        result["hold"] = self.busy or bool(self.held.items)
        if result["hold"]:
            result["controls"] = self.held.controls(self.busy)
        if self.busy:
            result["status"] = "Working"
        elif self.held.blocked():
            result["status"] = "A queued message was not delivered. Edit or remove it."

    def snapshot(self):
        with self.lock:
            if not self.cached or time.monotonic() - self.refreshed >= 1:
                result = self.read()
                if self.held is not None and self.send_enabled and self.held.deliver(result, self.adapter.send):
                    result = self.read()
                self.show_held(result)
                timestamps = [result.get("turn_started_at")]
                timestamps.extend(event.get("timestamp") for event in result["events"] if isinstance(event, dict))
                recent = (stamp for stamp in timestamps if type(stamp) is int and 0 < stamp <= 8_640_000_000_000)
                self.last_activity = max(self.last_activity, max(recent, default=0))
                result["last_activity"] = self.last_activity or None
                self.cached = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
                self.refreshed = time.monotonic()
            return self.cached

    def send(self, message, generation):
        if not self.send_enabled:
            raise ValueError("Send from the terminal")
        with self.lock:
            if self.held is None:
                self.adapter.send(message, generation)
            else:
                self.send_or_hold(message, generation)
            self.refreshed = 0

    def send_or_hold(self, message, generation):
        self.refreshed = 0
        self.snapshot()
        # A message never passes the queue: it waits behind earlier ones, and while a turn runs.
        if not self.held.items and not self.busy:
            self.adapter.send(message, generation)
        elif generation != self.generation:
            raise ValueError("The draft needs a current session")
        else:
            self.held.add(message, generation)

    def control(self, action, token, generation, message=None):
        if not self.send_enabled:
            raise ValueError("Use the terminal controls")
        with self.lock:
            if self.held is not None and self.held.find(token):
                self.change_held(action, token, generation, message)
            elif action in ("edit", "steer"):
                self.adapter.control(action, token, generation, message)
            else:
                self.adapter.control(action, token, generation)
            self.refreshed = 0

    def change_held(self, action, token, generation, message):
        if action == "delete":
            self.held.remove(token)
        elif action == "edit" and generation == self.generation:
            self.held.edit(token, message, generation)
        else:
            raise ValueError("The queued message is no longer current")

    def decide(self, request_id, decision):
        if not self.approvals_enabled:
            raise ValueError("Answer in the terminal")
        with self.lock:
            self.adapter.decide(request_id, decision)
            self.refreshed = 0


class Settings:
    def __init__(self, config):
        config, self.site = load_site_config(config)
        values = config.get("binds", [config.get("bind")])
        if not isinstance(values, list) or not 1 <= len(values) <= 4 or len(set(values)) != len(values):
            raise ValueError("Configure one to four explicit addresses")
        self.binds = tuple(map(ipaddress.ip_address, values))
        if any(not (address.is_loopback or any(address in network for network in PRIVATE_NETS)) for address in self.binds):
            raise ValueError("Bind to an explicit private or loopback address")
        self.port = config["port"]
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError("The port is a whole number from 0 to 65535")
        self.clients = tuple(map(ipaddress.ip_network, config["clients"]))
        if not self.clients or any(not (net.is_loopback or any(
                net.version == allowed.version and net.subnet_of(allowed) for allowed in PRIVATE_NETS
        )) for net in self.clients):
            raise ValueError("Allow only explicit private or loopback client ranges")
        self.hosts = frozenset(config["hosts"])
        if not self.hosts or any(urlsplit(f"//{host}").netloc != host or "@" in host for host in self.hosts):
            raise ValueError("Configure exact allowed Host headers")
        self.certificate = config.get("certificate")
        self.private_key = config.get("private_key")
        if bool(self.certificate) != bool(self.private_key):
            raise ValueError("TLS requires both certificate and key")
        if not self.certificate and any(not address.is_loopback for address in self.binds) and config.get("allow_private_http_trial") is not True:
            raise ValueError("Private HTTP requires explicit trial configuration")
        self.scheme = "https" if self.certificate else "http"
        self.enrollment_uid = config.get("enrollment_uid")
        if self.enrollment_uid is not None and (type(self.enrollment_uid) is not int or self.enrollment_uid <= 0):
            raise ValueError("Configure an unprivileged enrollment UID")
        self.access = Access(config["access_file"])
        self.static_sessions = {}
        for row in config["sessions"]:
            session = Session(row)
            self.static_sessions[session.id] = session
        self.registry = Registry(parse_grants(config.get("registrations")), self.static_sessions, Session)

    @property
    def sessions(self):
        """The configured sessions, then the ones owners linked at run time; read again at most once a second."""
        return {**self.static_sessions, **self.registry.current()}


class Server(ThreadingHTTPServer):
    def __init__(self, settings, address=None, connections=None, streams=None):
        self.settings = settings
        self.bind_address = address or settings.binds[0]
        self.address_family = socket.AF_INET6 if self.bind_address.version == 6 else socket.AF_INET
        self.connections = connections or threading.BoundedSemaphore(16)
        self.streams = streams or threading.BoundedSemaphore(8)
        super().__init__((str(self.bind_address), settings.port), Handler)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.bind_address)
        self.server_port = self.server_address[1]

    def verify_request(self, request, address):
        request.settimeout(5)
        return any(ipaddress.ip_address(address[0]) in network for network in self.settings.clients)

    def process_request(self, request, address):
        if self.connections.acquire(blocking=False):
            try:
                super().process_request(request, address)
            except BaseException:
                self.connections.release()
                raise
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            if self.settings.certificate:
                try:
                    request = self.tls.wrap_socket(request, server_side=True)
                except OSError:
                    self.close_request(request)
                    return
            super().process_request_thread(request, address)
        finally:
            self.connections.release()

    def handle_error(self, request, address):
        print("Parlor Room connection failed", file=sys.stderr)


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
        if not self.valid_request():
            return
        route = urlsplit(self.path)
        if route.path in ASSETS:
            name, content_type = ASSETS[route.path]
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
        body = json.loads(self.rfile.read(length))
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
                    if (action not in ("stop", "run", "edit", "delete", "steer") or
                            any(not isinstance(field, str) or len(field) != 32 for field in (token, generation))):
                        raise ValueError("Invalid turn control")
                    session.control(action, token, generation, body.get("text"))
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


def deliver_held(settings):
    """Read sessions that hold messages, so delivery does not wait for an open page."""
    while True:
        try:
            poll_held(settings)
        except Exception:
            audit("deliver_held", "failed")
        time.sleep(STREAM_POLL_SECONDS)


def poll_held(settings):
    """Isolate each session's failure so another session can still deliver its queue."""
    for session in settings.sessions.values():
        try:
            if session.held is not None and session.held.items:
                session.snapshot()
        except Exception:
            audit("deliver_held", "failed")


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
            (run_setup if args.command == "setup" else run_check)(args, Settings)
        except (OSError, ConfigError) as exc:
            parser.exit(1, f"parlor-room: {exc}\n")
        return
    try:
        settings = validated(read_config(args.config), Settings)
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
    with ExitStack() as listeners:
        servers = [listeners.enter_context(Server(settings, address, connections, streams)) for address in settings.binds]
        for server in servers:
            server.tls = tls
        for server in servers[1:]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=deliver_held, args=(settings,), daemon=True).start()
        try:
            servers[0].serve_forever()
        finally:
            for server in servers[1:]:
                server.shutdown()


if __name__ == "__main__":
    main()
