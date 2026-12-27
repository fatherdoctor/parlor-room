import contextlib
import http.client
import io
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import socketserver

from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import CodexBridgeAdapter, SnapshotRequest
from parlor_room.gemini_terminal import GeminiHandler
from parlor_room.terminal_gate import Handler

from parlor_room.access import Access
from parlor_room.main import main
from parlor_room.server import Handler as WebHandler
from parlor_room.server import Server
from parlor_room.sessions import Session, Settings
from parlor_room.transcript import TranscriptAdapter


def event(role, content):
    return json.dumps({"type": role, "message": {"role": role, "content": content}}) + "\n"


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() != 0,
                     "requires Linux peer credentials and an unprivileged console user")
class ConsoleUserReachTests(unittest.TestCase):
    """Exercise owner endpoints with real peer credentials, without live resources."""

    def exchange(self, handler, server, payload):
        console, owner = socket.socketpair()
        with console, owner:
            console.settimeout(1)
            console.sendall(payload)
            console.shutdown(socket.SHUT_WR)
            with contextlib.redirect_stderr(io.StringIO()):
                handler(owner, "fixture", server)
            owner.close()
            try:
                with console.makefile("rb") as stream:
                    return stream.readline(4096)
            except ConnectionResetError:
                return b""

    def test_terminal_endpoints_allow_only_the_configured_console_user(self):
        uid = os.geteuid()
        for handler in (Handler, ClaudeHandler, GeminiHandler):
            for caller_uid in (uid, uid + 1):
                for action in ("status", "send"):
                    with self.subTest(handler=handler.__name__, caller_uid=caller_uid, action=action):
                        gate = Mock(caller_uid=caller_uid, uid=caller_uid, turnstile=threading.RLock())
                        gate.status.return_value = {"ready": True, "generation": "fixture"}
                        gate.send.return_value = True
                        request = {"type": action, "id": "a" * 32, "text": "Fixture"}
                        reply = self.exchange(handler, SimpleNamespace(gate=gate),
                                              (json.dumps(request) + "\n").encode())
                        if caller_uid != uid:
                            self.assertEqual(reply, b"")
                            self.assertEqual(gate.mock_calls, [])
                        elif action == "status":
                            self.assertEqual(json.loads(reply), {"id": request["id"], **gate.status.return_value})
                            gate.status.assert_called_once_with()
                            gate.send.assert_not_called()
                        else:
                            self.assertEqual(json.loads(reply), {"id": request["id"], "accepted": True})
                            gate.send.assert_called_once_with(request, uid)
                            gate.status.assert_not_called()

    def test_codex_snapshot_allows_only_the_configured_console_user(self):
        uid = os.geteuid()
        state = {"events": [{"text": "Fixture"}], "status": "Connected",
                 "generation": "a" * 32, "send": False}
        for caller_uid in (uid, uid + 1):
            with self.subTest(caller_uid=caller_uid):
                adapter = Mock()
                adapter.snapshot.return_value = state
                server = SimpleNamespace(caller_uid=caller_uid, adapter=adapter, enable_file=None)
                reply = self.exchange(SnapshotRequest, server, b"snapshot\n")
                if caller_uid == uid:
                    self.assertEqual(json.loads(reply), state)
                    adapter.snapshot.assert_called_once_with()
                    adapter.send.assert_not_called()
                else:
                    self.assertEqual(reply, b"")
                    self.assertEqual(adapter.mock_calls, [])


class CodexEarlierTests(unittest.TestCase):
    def test_read_only_bridge_pages_registered_history_and_rejects_stale_generation(self):
        import time
        now = int(time.time())
        adapter = CodexAdapter("/example/socket", "one-thread")
        adapter._generation = "a" * 32
        turns = [{"id": str(i), "startedAt": now - i * 3600} for i in range(200)]
        items = [{"turnId": str(i), "item": {"type": "agentMessage", "id": str(i), "text": str(i)}}
                 for i in range(200)]

        def pages(method, **options):
            rows = turns if method == "thread/turns/list" else items
            return (rows[start:start + 40] for start in range(0, len(rows), 40))

        with tempfile.TemporaryDirectory() as folder, patch.object(adapter, "_pages", pages), \
                patch.object(adapter, "_status", return_value="idle"), \
                patch("parlor_room.codex_adapter.time.time", return_value=now), \
                patch("parlor_room.codex_read_bridge.peer_uid", return_value=1234):
            path = str(Path(folder) / "bridge.sock")
            with socketserver.UnixStreamServer(path, SnapshotRequest) as server:
                server.caller_uid = 1234
                server.enable_file = None
                server.adapter = adapter
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    client = CodexBridgeAdapter(path, 1234)
                    snapshot = client.snapshot()
                    self.assertFalse(snapshot["send"])
                    first = client.earlier_page(snapshot["generation"], snapshot["earlier"])
                    last = client.earlier_page(snapshot["generation"], first["earlier"])
                    self.assertIsNone(last["earlier"])
                    all_rows = last["events"] + first["events"] + snapshot["events"]
                    self.assertEqual([int(row["id"]) for row in all_rows], list(reversed(range(169))))
                    with self.assertRaises((RuntimeError, ValueError)):
                        client.earlier_page("b" * 32, snapshot["earlier"])
                finally:
                    server.shutdown()
                    thread.join()


class SessionsModuleTests(unittest.TestCase):
    """Session, Settings and their helpers live in sessions.py; server.py only uses them."""

    def test_the_classes_and_helpers_are_defined_in_sessions(self):
        from parlor_room import sessions
        for name in ("Session", "Settings", "codex_session", "transcript_session"):
            self.assertEqual(getattr(sessions, name).__module__, "parlor_room.sessions", name)
        self.assertEqual(set(sessions.ADAPTERS), {"codex", "claude", "gemini"})
        self.assertIs(sessions.ADAPTERS["codex"], sessions.codex_session)

    def test_server_defines_none_of_them(self):
        from parlor_room import server
        for name in ("Session", "Settings", "codex_session", "transcript_session", "ADAPTERS", "PRIVATE_NETS"):
            self.assertFalse(hasattr(server, name), name)

    def test_a_session_reads_its_provider_from_the_sessions_table(self):
        from parlor_room import sessions
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample"})
        self.assertEqual(session.description()["provider"], "sample")
        with self.assertRaises(ValueError):
            sessions.Session({"id": "two", "label": "Two", "provider": "missing"})

    def test_the_last_working_word_is_kept_for_ten_seconds_and_read_without_the_provider(self):
        from parlor_room import sessions
        state = {"events": [], "pending": [], "status": "Ready", "send": True, "generation": None, "delivery": None}
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample", "send": True})
        clock = self.enterContext(patch("parlor_room.sessions.time.monotonic", return_value=1000.0))
        # Nothing was read yet, and asking reads nothing.
        self.assertIs(session.working_now(), False)
        adapter.snapshot.assert_not_called()
        for fields, working in (({"phase": "busy"}, True), ({"phase": "idle"}, False),
                                ({"controls": {"active": True}}, True), ({}, False)):
            with self.subTest(fields=fields):
                adapter.snapshot.return_value = {**state, **fields}
                clock.return_value += 60
                self.assertIs(session.summary()["working"], working)
                self.assertIs(session.working_now(), working)
        adapter.snapshot.return_value = {**state, "phase": "busy"}
        clock.return_value += 60
        session.snapshot()
        reads = adapter.snapshot.call_count
        clock.return_value += 10
        self.assertIs(session.working_now(), True)
        clock.return_value += 0.5
        self.assertIs(session.working_now(), False)
        self.assertEqual(adapter.snapshot.call_count, reads)
        # A provider that cannot be read is not busy.
        session.snapshot()
        self.assertIs(session.working_now(), True)
        adapter.snapshot.side_effect = OSError("invented")
        clock.return_value += 2
        session.snapshot()
        self.assertIs(session.working_now(), False)


class TranscriptTimestampTests(unittest.TestCase):
    def test_provider_timestamps_are_normalized_without_inventing_missing_times(self):
        fixtures = {
            "claude": {"type": "user", "timestamp": "2023-11-14T16:13:20-06:00",
                       "message": {"role": "user", "content": "Draft"}},
            "gemini": {"type": "USER_INPUT", "source": "USER_EXPLICIT", "step_index": 1,
                       "created_at": "2023-11-14T22:13:20.200Z", "content": "Draft"},
        }
        for provider, row in fixtures.items():
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "fixture.jsonl"
                key = "timestamp" if provider == "claude" else "created_at"
                older = {**row, key: "not a timestamp"}
                older["step_index"] = 0
                path.write_text(json.dumps(older) + "\n" + json.dumps(row) + "\n")
                first, latest = TranscriptAdapter(path, provider=provider).snapshot()["events"]
                self.assertNotIn("timestamp", first)
                self.assertEqual(latest["timestamp"], 1700000000)
                self.assertNotIn("time_source", latest)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        transcript = root / "synthetic.jsonl"
        transcript.write_text(event("assistant", "Fixture message"), encoding="utf-8")
        self.access = Access(root / "access.json")
        self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                  "clients": ["127.0.0.1/32"], "access_file": str(root / "access.json"),
                                  "sessions": [{"id": "demo", "provider": "claude", "label": "Demo",
                                                "transcript": str(transcript)}]})
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, data=None, cookie=None, origin="http://parlor-room.test", host="parlor-room.test",
                content_type="application/json", timeout=2):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=timeout)
        headers = {"Host": host}
        if origin is not None:
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = cookie
        if data is not None:
            headers["Content-Type"] = content_type
        connection.request(method, path, json.dumps(data) if data is not None else None, headers)
        return connection, connection.getresponse()

    def check(self, expected, method, path, **kwargs):
        connection, response = self.request(method, path, **kwargs)
        try:
            response.read()
            self.assertEqual(response.status, expected)
            return response.getheader("Set-Cookie")
        finally:
            connection.close()

    def test_one_use_enrollment_boundaries_and_reset(self):
        self.check(401, "GET", "/api/sessions")
        self.check(403, "GET", "/", host="unrelated.test")
        key = self.access.rotate()
        self.check(403, "POST", "/api/enroll", data={"key": key}, origin="http://unrelated.test")
        cookie = self.check(200, "POST", "/api/enroll", data={"key": key}).split(";", 1)[0]
        self.check(401, "POST", "/api/enroll", data={"key": key})
        self.check(200, "GET", "/api/sessions", cookie=cookie)
        second = self.check(200, "POST", "/api/enroll", data={"key": self.access.issue()}).split(";", 1)[0]
        self.check(200, "GET", "/api/sessions", cookie=cookie)
        self.check(200, "GET", "/api/sessions", cookie=second)
        self.check(409, "POST", "/api/send", data={"session": "demo", "text": "Hello"}, cookie=cookie)
        self.check(409, "POST", "/api/decision", data={"session": "demo", "id": "1", "decision": "accept"}, cookie=cookie)
        self.access.rotate()
        self.check(401, "GET", "/api/sessions", cookie=cookie)
        self.check(401, "GET", "/api/sessions", cookie=second)

    def test_unauthenticated_actions_do_not_wait_for_locks(self):
        session = self.settings.sessions["demo"]
        for path, lock in (("/api/send", session.lock), ("/api/control", self.access.locked())):
            with self.subTest(path=path):
                held = threading.Event()
                release = threading.Event()

                def hold_lock():
                    with lock:
                        held.set()
                        release.wait()

                worker = threading.Thread(target=hold_lock)
                worker.start()
                try:
                    self.assertTrue(held.wait(2))
                    self.check(401, "POST", path, data={"session": "demo"}, timeout=1)
                finally:
                    release.set()
                    worker.join()

    def test_unauthenticated_actions_do_not_read_body(self):
        with patch.object(WebHandler, "body") as body:
            for path in ("/api/send", "/api/decision", "/api/control", "/api/session-setting"):
                self.check(401, "POST", path, data={"session": "demo"})
            body.assert_not_called()

    def test_send_rechecks_access_after_revocation(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.issue()}).split(";", 1)[0]
        session = self.settings.sessions["demo"]
        authorized = WebHandler.authorized

        body = Mock(wraps=WebHandler.body)

        def revoke_after_authorizing(handler):
            allowed = authorized(handler)
            if allowed and not body.called:
                self.access.rotate()
            return allowed

        with (patch.object(WebHandler, "body", lambda handler: body(handler)),
              patch.object(WebHandler, "authorized", revoke_after_authorizing),
              patch.object(session, "send") as send):
            self.check(401, "POST", "/api/send", cookie=cookie,
                       data={"session": "demo", "text": "Fixture", "generation": "a" * 32})
            send.assert_not_called()

    def history_fixture(self):
        """Enroll a device, count the scans of the demo session, and stop the clock."""
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.issue()}).split(";", 1)[0]
        scan = self.enterContext(patch.object(self.settings.sessions["demo"].adapter, "earlier_page",
                                              return_value={"events": [], "earlier": None}))
        clock = self.enterContext(patch("parlor_room.server.time.monotonic", return_value=time.monotonic()))
        return cookie, scan, clock

    def test_history_scans_are_limited_until_the_window_passes(self):
        cookie, scan, clock = self.history_fixture()
        path = "/api/history?session=demo"
        for _ in range(4):
            self.check(200, "GET", path, cookie=cookie)
        connection, response = self.request("GET", path, cookie=cookie)
        try:
            self.assertEqual(response.status, 429)
            self.assertEqual(response.getheader("Retry-After"), "2")
            self.assertEqual(json.load(response), {"error": "Too many history requests", "retry_after": 2})
        finally:
            connection.close()
        self.assertEqual(scan.call_count, 4)
        clock.return_value += 1.9
        connection, response = self.request("GET", path, cookie=cookie)
        try:
            self.assertEqual((response.status, response.getheader("Retry-After")), (429, "1"))
            response.read()
        finally:
            connection.close()
        self.assertEqual(scan.call_count, 4)
        clock.return_value += 0.2
        self.check(200, "GET", path, cookie=cookie)
        self.assertEqual(scan.call_count, 5)

    def test_history_limits_are_separate_for_each_session(self):
        cookie, scan, _ = self.history_fixture()
        other = Session({"id": "other", "provider": "claude", "label": "Other",
                         "transcript": str(Path(self.temp.name) / "synthetic.jsonl")})
        self.settings.static_sessions["other"] = other
        for _ in range(4):
            self.check(200, "GET", "/api/history?session=demo", cookie=cookie)
        self.check(429, "GET", "/api/history?session=demo", cookie=cookie)
        with patch.object(other.adapter, "earlier_page", return_value={"events": [], "earlier": None}) as second:
            self.check(200, "GET", "/api/history?session=other", cookie=cookie)
            second.assert_called_once()
        self.assertEqual(scan.call_count, 4)

    def test_unauthenticated_history_does_not_charge_the_limit(self):
        cookie, scan, _ = self.history_fixture()
        for _ in range(5):
            self.check(401, "GET", "/api/history?session=demo")
        scan.assert_not_called()
        for _ in range(4):
            self.check(200, "GET", "/api/history?session=demo", cookie=cookie)
        self.assertEqual(scan.call_count, 4)

    def test_a_full_history_window_is_refused_without_the_session_lock(self):
        cookie, scan, _ = self.history_fixture()
        for _ in range(4):
            self.check(200, "GET", "/api/history?session=demo", cookie=cookie)
        # The server answers on its own thread, so this lock would block it.
        with self.settings.sessions["demo"].lock:
            self.check(429, "GET", "/api/history?session=demo", cookie=cookie)
        self.assertEqual(scan.call_count, 4)

    def test_access_cache_tracks_writes_and_expiry(self):
        token = self.access.redeem(self.access.issue())
        access = self.settings.access
        with patch.object(access, "read", wraps=access.read) as read:
            self.assertTrue(access.allows(token))
            self.assertTrue(access.allows(token))
            self.assertEqual(read.call_count, 1)
            with patch("parlor_room.access.time.time", return_value=float("inf")):
                self.assertFalse(access.allows(token))
            self.assertEqual(read.call_count, 1)
            self.access.issue()
            self.assertTrue(access.allows(token))
            self.assertEqual(read.call_count, 2)
            self.access.rotate()
            self.assertFalse(access.allows(token))
            self.assertEqual(read.call_count, 3)

    def test_access_cache_refuses_symlink_after_valid_read(self):
        token = self.access.redeem(self.access.issue())
        access = self.settings.access
        self.assertTrue(access.allows(token))
        target = access.path.with_name("other.json")
        access.path.rename(target)
        access.path.symlink_to(target)
        for _ in range(2):
            with self.assertRaises(OSError):
                access.allows(token)

    def test_sessions_carry_the_site_defaults(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        for path in ("/api/sessions", "/api/sessions?summary=1"):
            with self.subTest(path=path):
                connection, response = self.request("GET", path, cookie=cookie)
                try:
                    body = json.loads(response.read())
                finally:
                    connection.close()
                self.assertEqual(body["site"], {"name": "Parlor Room", "timeZone": "UTC",
                                                "display": {"textSize": "standard", "density": "comfortable",
                                                            "theme": "system"}})
                self.assertEqual([row["id"] for row in body["sessions"]], ["demo"])

    def test_device_preferences_script_is_served(self):
        self.check(200, "GET", "/device-prefs.js")

    def test_theme_script_is_served(self):
        self.check(200, "GET", "/theme.js")

    def test_session_details_script_is_served(self):
        self.check(200, "GET", "/session-details.js")

    def test_enrollment_requires_same_origin_and_json(self):
        key = self.access.rotate()
        for origin in (None, "http://parlor-room.test:81"):
            with self.subTest(origin=origin):
                self.check(403, "POST", "/api/enroll", data={"key": key}, origin=origin)
        self.check(409, "POST", "/api/enroll", data={"key": key}, content_type="text/plain")
        self.check(200, "POST", "/api/enroll", data={"key": key})

    def test_send_requires_authentication_and_safe_request_headers(self):
        self.check(401, "POST", "/api/send", data={"session": "demo", "text": "fixture", "generation": "0" * 32})
        self.check(403, "GET", "/api/sessions", host="unrelated.test", origin=None)
        self.check(403, "GET", "/", origin="http://parlor-room.test:81")
        connection, response = self.request("GET", "/", origin=None)
        try:
            self.assertEqual(response.status, 200)
            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy", ""))
            response.read()
        finally:
            connection.close()

    def test_every_kind_of_answer_has_the_whole_content_policy(self):
        policy = ("default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                  "form-action 'self'; manifest-src 'self'")
        for url, status in (("/", 200), ("/theme.js", 200), ("/api/sessions", 401)):
            with self.subTest(url=url):
                connection, response = self.request("GET", url, origin=None)
                try:
                    response.read()
                    self.assertEqual(response.status, status)
                    self.assertEqual(response.headers.get_all("Content-Security-Policy"), [policy])
                finally:
                    connection.close()

    def test_turn_control_checks_origin_and_authentication(self):
        payload = {"session": "demo", "action": "stop", "token": "a" * 32, "generation": "b" * 32}
        self.check(401, "POST", "/api/control", data=payload)
        self.check(403, "POST", "/api/control", data=payload, origin=None)
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        session = self.settings.sessions["demo"]
        session.send_enabled = True
        with patch.object(session.adapter, "control") as control:
            self.check(200, "POST", "/api/control", data=payload, cookie=cookie)
            control.assert_called_once_with("stop", "a" * 32, "b" * 32)
            control.reset_mock()
            for action in ("steer", "run", "edit", "delete"):
                payload.update(action=action, text="Draft")
                self.check(409, "POST", "/api/control", data=payload, cookie=cookie)
            control.assert_not_called()

    def test_standalone_assets_are_served_from_the_same_origin(self):
        def read_asset(url, kind):
            connection, response = self.request("GET", url, origin=None)
            try:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type").split(";")[0], kind)
                self.assertIn("manifest-src 'self'", response.getheader("Content-Security-Policy"))
                return response.read()
            finally:
                connection.close()

        page = read_asset("/", "text/html")
        self.assertIn(b'<link rel="manifest" href="/app.webmanifest">', page)
        self.assertIn(b'name="apple-mobile-web-app-capable" content="yes"', page)
        # Every script and stylesheet in the web folder is served: a new module cannot ship unreachable.
        web = Path(__file__).resolve().parents[1] / "parlor_room" / "web"
        for asset, kind in [(path.name, "text/javascript") for path in sorted(web.glob("*.js"))] + [
                (path.name, "text/css") for path in sorted(web.glob("*.css"))]:
            with self.subTest(asset=asset):
                self.assertTrue(read_asset("/" + asset, kind))
        manifest = json.loads(read_asset("/app.webmanifest", "application/manifest+json"))
        self.assertEqual((manifest["display"], manifest["start_url"], manifest["scope"]),
                         ("standalone", "/", "/"))
        self.assertEqual({(row["purpose"], row["sizes"]) for row in manifest["icons"]},
                         {("any", "192x192"), ("any", "512x512"), ("maskable", "512x512")})
        for icon in manifest["icons"]:
            with self.subTest(icon=icon["src"]):
                image = read_asset(icon["src"], "image/png")
                self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
                dimensions = [int.from_bytes(image[offset:offset + 4], "big") for offset in (16, 20)]
                self.assertEqual("x".join(map(str, dimensions)), icon["sizes"])
        self.check(403, "GET", "/app.webmanifest", host="unrelated.test", origin=None)

    def test_recovery_notice_and_account_selection(self):
        config = Path(self.temp.name) / "cli.json"
        config.write_text(json.dumps({"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                                     "clients": ["127.0.0.1/32"], "access_file": str(self.access.path),
                                     "sessions": []}))
        self.access.path.write_text(json.dumps({"schema": 1, "sessions": []}))
        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("parlor_room.main.Server"), patch("parlor_room.room.service.running"),
              patch("parlor_room.main.need_person")):
            main(["serve", str(config)])
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(len(err.getvalue().splitlines()), 1)
            self.assertIn("key", err.getvalue())
            args = [str(config), "http://parlor-room.test"]
            with self.assertRaises(SystemExit):
                main(["enroll-device", *args])
            self.assertEqual(out.getvalue(), "")
            main(["key", *args])
            self.access.change(lambda data: data["accounts"].append({"label": "Moss"}))
            owner, viewer = self.access.accounts()["accounts"]
            for command, person in (("enroll-device", viewer), ("key", owner)):
                out.seek(0)
                out.truncate()
                main([command, *args, "--account", person["id"]])
                link, = out.getvalue().splitlines()
                value = link.split("=", 1)[1]
                self.assertNotIn(value, err.getvalue())
                browser = self.access.redeem(value)
                self.assertEqual(self.access.principal(browser).account_id, person["id"])

    def test_enrollment_cli_refuses_non_tty_output(self):
        config = Path(self.temp.name) / "cli.json"
        config.write_text(json.dumps({"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                                     "clients": ["127.0.0.1/32"], "access_file": str(Path(self.temp.name) / "cli-access"),
                                     "sessions": []}))
        stdout = io.StringIO()
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()),
              patch("parlor_room.access.Access.issue") as issue):
            with self.assertRaises(SystemExit):
                main(["key", str(config), "http://parlor-room.test"])
        issue.assert_not_called()
        self.assertEqual(stdout.getvalue(), "")

    def test_enrollment_cli_checks_configured_uid_and_origin_without_tty(self):
        config = Path(self.temp.name) / "cli.json"
        config.write_text(json.dumps({"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                                     "clients": ["127.0.0.1/32"], "access_file": str(Path(self.temp.name) / "cli-access"),
                                     "enrollment_uid": 999, "sessions": []}))
        args = ["key", str(config)]
        origin = "http://parlor-room.test"
        stdout = io.StringIO()
        # An agent may run these tests, so what is above this process does not count here.
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()),
              patch("parlor_room.onboard.person.agent_above", return_value=False),
              patch("parlor_room.access.Access.issue", return_value="synthetic-link") as issue):
            with patch("parlor_room.main.os.geteuid", return_value=1000):
                with self.assertRaises(SystemExit):
                    main([*args, origin])
            with patch("parlor_room.main.os.geteuid", return_value=999):
                with self.assertRaises(SystemExit):
                    main([*args, "http://unrelated.test"])
                main([*args, origin])
        issue.assert_called_once_with(reset=True, account=None, purpose="session")
        self.assertEqual(stdout.getvalue(), origin + "/#key=synthetic-link\n")

    @unittest.skipUnless(hasattr(os, "openpty"), "needs a pseudo terminal")
    def test_the_link_stands_alone_on_standard_output(self):
        config = Path(self.temp.name) / "cli.json"
        config.write_text(json.dumps({"binds": ["127.0.0.1"], "port": 0, "hosts": ["parlor-room.test"],
                                     "clients": ["127.0.0.1/32"], "access_file": str(Path(self.temp.name) / "cli-access"),
                                     "sessions": []}))
        # The check for a person is not the subject here, and an agent may run these tests.
        code = ("import sys; from unittest.mock import patch; from parlor_room.main import main; "
                "patch('parlor_room.main.need_person').start(); main(sys.argv[1:])")

        def run(command, **streams):
            return subprocess.run([sys.executable, "-B", "-c", code, command, str(config), "http://parlor-room.test"],
                                  cwd=Path(__file__).resolve().parents[1], check=True, timeout=30, **streams)

        def in_a_pipe(command):
            done = run(command, capture_output=True, text=True)
            return done.stdout, done.stderr

        def in_a_terminal(command):
            # One terminal for each output stream, so that each is read alone.
            pairs = [os.openpty(), os.openpty()]
            try:
                try:
                    run(command, stdin=pairs[0][1], stdout=pairs[0][1], stderr=pairs[1][1])
                finally:
                    # Before the read: a stream with nothing in it then ends, and does not wait.
                    for _, child_end in pairs:
                        os.close(child_end)
                return tuple(everything(main_end) for main_end, _ in pairs)
            finally:
                for main_end, _ in pairs:
                    os.close(main_end)

        def everything(end):
            data = b""
            # Linux ends a terminal without a child side with an error.
            with contextlib.suppress(OSError):
                while piece := os.read(end, 65536):
                    data += piece
            return data.decode().replace("\r\n", "\n")

        for command, action in (("enroll-device", "create_enrollment"), ("key", "reset_access")):
            for where in (in_a_pipe, in_a_terminal):
                with self.subTest(command=command, where=where.__name__):
                    out, err = where(command)
                    self.assertRegex(out, r"\Ahttp://parlor-room\.test/#\S+\n\Z")
                    self.assertEqual(json.loads(err)["action"], action)

    def test_unchanged_stream_snapshot_still_reports_liveness(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        with (patch("parlor_room.server.STREAM_SECONDS", 0.09),
              patch("parlor_room.server.STREAM_POLL_SECONDS", 0.02)):
            connection, response = self.request("GET", "/api/events?session=demo", cookie=cookie)
            try:
                body = response.read()
            finally:
                connection.close()
        self.assertEqual(body.count(b"event: snapshot"), 1)
        self.assertIn(b"event: heartbeat\ndata: {}\n\n", body)

    def test_stream_sends_rotation_before_planned_close(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        with patch("parlor_room.server.STREAM_SECONDS", 0.05):
            connection, response = self.request("GET", "/api/events?session=demo", cookie=cookie)
            try:
                body = response.read()
            finally:
                connection.close()
        self.assertTrue(body.startswith(b"retry: 500\n\nevent: snapshot\n"))
        self.assertTrue(body.endswith(b"event: rotate\ndata: {}\n\n"))

    def test_audit_records_outcome_without_enrollment_data(self):
        key = self.access.rotate()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.check(200, "POST", "/api/enroll", data={"key": key})
        self.assertNotIn(key, stderr.getvalue())
        record = json.loads(stderr.getvalue())
        self.assertEqual(set(record), {"action", "result", "time"})
        self.assertEqual(record["action"], "enroll")
        self.assertEqual(record["result"], "accepted")

    def test_terminal_provider_takes_several_lines_and_refuses_other_controls(self):
        # Before #307 a line break was refused here with "accepts one line". Now the text rule takes a line feed
        # (CR LF as one) and a tab, and keeps refusing every other control with a sentence (422). The session of
        # this test has no gate, so a text that passes the rule ends as "not current" (409).
        self.assertIs(self.settings.sessions["demo"].description()["multiline"], True)
        self.settings.sessions["demo"].send_enabled = True
        key = self.access.rotate()
        cookie = self.check(200, "POST", "/api/enroll", data={"key": key}).split(";", 1)[0]
        end_mark = "[201~"
        for text, status in (("Line one\nLine two", 409), ("Line one\r\nLine two", 409), ("One\ttwo", 409),
                             ("Line one\rLine two", 422), (f"Line one\n\x1b{end_mark}Line two", 422)):
            with self.subTest(text=ascii(text)):
                connection, response = self.request("POST", "/api/send", cookie=cookie,
                                                    data={"session": "demo", "generation": "0" * 32, "text": text})
                try:
                    self.assertEqual(response.status, status)
                    self.assertTrue(json.load(response)["error"])
                finally:
                    connection.close()

    def test_event_stream_delivers_snapshot_and_ends_on_reset(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        connection, response = self.request("GET", "/api/events?session=demo", cookie=cookie)
        try:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.readline(), b"retry: 500\n")
            self.assertEqual(response.readline(), b"\n")
            self.assertEqual(response.readline(), b"event: snapshot\n")
            self.assertIn(b"Fixture message", response.readline())
            self.assertEqual(response.readline(), b"\n")
            self.access.rotate()
            self.assertEqual(response.read(), b"")
        finally:
            connection.close()

    def connect(self):
        client = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2)
        self.addCleanup(client.close)
        return client

    def closed_while_trickling(self, client, piece, seconds=3):
        """Send one piece every 0.2 s; return how long the server kept the connection, or None if it still does."""
        client.settimeout(0.2)
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            try:
                client.sendall(piece)
                if not client.recv(4096):
                    return time.monotonic() - started
            except TimeoutError:
                continue
            except ConnectionError:
                return time.monotonic() - started
        return None

    def wait_for_free_slots(self):
        deadline = time.monotonic() + 2
        while self.server.client_slots.counts and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.server.client_slots.counts, {})

    def test_deadline_closes_slow_headers(self):
        with patch("parlor_room.server.REQUEST_READ_SECONDS", 1):
            client = self.connect()
            client.sendall(b"GET /api/sessions HTTP/1.1\r\n")
            elapsed = self.closed_while_trickling(client, b"X")
        self.assertIsNotNone(elapsed)
        self.assertGreater(elapsed, 0.5)
        self.assertLess(elapsed, 2)
        self.wait_for_free_slots()

    def test_deadline_covers_the_tls_handshake(self):
        self.settings.certificate = "unused: the handshake never gets that far"
        self.server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with patch("parlor_room.server.REQUEST_READ_SECONDS", 1):
            client = self.connect()
            # The header of a 512-byte handshake record that never completes.
            client.sendall(b"\x16\x03\x01\x02\x00")
            elapsed = self.closed_while_trickling(client, b"\x01")
        self.assertIsNotNone(elapsed)
        self.assertGreater(elapsed, 0.5)
        self.assertLess(elapsed, 2)
        self.wait_for_free_slots()

    def test_http_on_the_https_port_gets_one_sentence_and_no_page(self):
        self.settings.certificate = "unused: nothing here speaks TLS"
        self.server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        address = "%s:%d" % self.server.server_address[:2]
        for hosts, words in ((frozenset({address}), f"moved to https://{address}\n"),
                             (frozenset({"parlor-room.test"}), "with https:// in place of http://\n")):
            with patch.object(self.settings, "hosts", hosts), self.connect() as client:
                client.sendall(b"GET /secret-path HTTP/1.1\r\nHost: other.test\r\n\r\n")
                answer = b"".join(iter(lambda: client.recv(4096), b"")).decode()
            self.assertTrue(answer.startswith("HTTP/1.1 400 "), answer)
            self.assertTrue(answer.endswith(words), answer)
            for unwanted in ("secret-path", "other.test", "parlor-room.test"):
                self.assertNotIn(unwanted, answer)
        with patch("parlor_room.server.REQUEST_READ_SECONDS", 1):
            silent = self.connect()
            silent.settimeout(3)
            self.assertEqual(silent.recv(1), b"")
        self.wait_for_free_slots()

    def test_deadline_closes_a_stalled_body_without_acting_on_it(self):
        key = self.access.issue()
        # The part that arrives is valid JSON by itself, so only the length shows that it is cut.
        part = json.dumps({"key": key}).encode()
        with (patch("parlor_room.server.REQUEST_READ_SECONDS", 1),
              patch.object(self.settings.access, "redeem") as redeem):
            client = self.connect()
            client.settimeout(3)
            started = time.monotonic()
            client.sendall(b"POST /api/enroll HTTP/1.1\r\nHost: parlor-room.test\r\n"
                           b"Origin: http://parlor-room.test\r\nContent-Type: application/json\r\n"
                           b"Content-Length: %d\r\n\r\n" % (len(part) + 50) + part)
            self.assertEqual(client.recv(4096), b"")
            self.assertLess(time.monotonic() - started, 2)
            self.wait_for_free_slots()
            redeem.assert_not_called()

    def test_deadline_does_not_cut_an_open_stream(self):
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        with (patch("parlor_room.server.REQUEST_READ_SECONDS", 0.5),
              patch("parlor_room.server.STREAM_SECONDS", 1.2),
              patch("parlor_room.server.STREAM_POLL_SECONDS", 0.1)):
            connection, response = self.request("GET", "/api/events?session=demo", cookie=cookie)
            try:
                body = response.read()
            finally:
                connection.close()
        self.assertIn(b"event: heartbeat\ndata: {}\n\n", body)
        self.assertTrue(body.endswith(b"event: rotate\ndata: {}\n\n"))

    def test_one_address_cannot_take_every_connection(self):
        self.settings.clients = (ipaddress.ip_network("127.0.0.0/8"),)
        second = Server(self.settings, connections=self.server.connections, streams=self.server.streams,
                        client_slots=self.server.client_slots)
        self.addCleanup(second.server_close)
        threading.Thread(target=second.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(second.shutdown)

        def status(port, source):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2, source_address=(source, 0))
            try:
                connection.request("GET", "/", headers={"Host": "parlor-room.test"})
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        ports = (self.server.server_port, second.server_port)
        cookie = self.check(200, "POST", "/api/enroll", data={"key": self.access.rotate()}).split(";", 1)[0]
        # The slot of the enrollment comes back a moment after its answer.
        self.wait_for_free_slots()
        with (patch("parlor_room.server.PER_CLIENT_CONNECTIONS", 2),
              patch("parlor_room.server.STREAM_POLL_SECONDS", 0.1)):
            # Open streams hold the slots: idle connections would be closed for the new one (tests/test_idle_connections.py).
            streams = [self.request("GET", "/api/events?session=demo", cookie=cookie) for _ in range(2)]
            for connection, response in streams:
                self.addCleanup(connection.close)
                self.assertEqual(response.readline(), b"retry: 500\n")
            for port in ports:
                with self.subTest(listener=ports.index(port)):
                    with self.assertRaises(ConnectionError):
                        status(port, "127.0.0.1")
                    self.assertEqual(status(port, "127.0.0.2"), 200)
            for connection, response in streams:
                # close() alone leaves the socket open while the response still holds its file.
                response.close()
                connection.close()
            self.wait_for_free_slots()
            self.assertEqual(status(ports[0], "127.0.0.1"), 200)

    def test_a_full_room_gives_the_client_slot_back(self):
        held = 0
        while self.server.connections.acquire(blocking=False):
            held += 1
        try:
            with self.assertRaises(ConnectionError):
                self.request("GET", "/")
            self.wait_for_free_slots()
        finally:
            self.server.connections.release(held)
        self.check(200, "GET", "/")

    def test_public_binding_and_public_clients_are_rejected(self):
        whole = {"bind": "127.0.0.1", "port": 0, "clients": ["127.0.0.1/32"], "hosts": ["127.0.0.1:1"],
                 "access_file": str(Path(self.temp.name) / "other-access.json"), "sessions": []}
        Settings(whole)
        for change, refusal in (
            ({"bind": "0.0.0.0"}, "Bind to an explicit private"), ({"bind": "::"}, "Bind to an explicit private"),
            ({"bind": "198.51.100.7"}, "Bind to an explicit private"),
            ({"clients": ["0.0.0.0/0"]}, "Allow only explicit private"),
            ({"clients": ["198.51.100.0/24"]}, "Allow only explicit private"), ({"clients": []}, "Allow only"),
            ({"bind": "10.0.0.0"}, "Private HTTP requires"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, refusal):
                Settings({**whole, **change})

    def test_a_client_outside_the_ranges_gets_no_answer(self):
        self.check(200, "GET", "/")
        allowed = self.server.settings.clients
        self.server.settings.clients = (ipaddress.ip_network("10.0.0.0/8"),)
        self.addCleanup(setattr, self.server.settings, "clients", allowed)
        with self.assertRaises(ConnectionError):
            self.request("GET", "/")
