"""Sign out this device: what ends, what stays, and what is refused."""

import contextlib
import http.client
import io
import json
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import logout_api, sessions
from parlor_room.access import COOKIE, SESSION_SECONDS, digest
from parlor_room.server import Server
from parlor_room.sessions import Settings
from test_routes import GENERATION, ORIGIN, FakeAdapter


DONE = (200, {"ok": True})
UNAUTHORIZED = (401, {"error": "Open a one-time Parlor Room link"})
REFUSED_ORIGIN = (403, {"error": "Request origin is not allowed"})


class ServedCase(unittest.TestCase):
    """A served room with one session and two signed-in devices. test_settings_api.py uses it too."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "access.json"
        self.adapter = FakeAdapter()
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: self.adapter}):
            self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                      "clients": ["127.0.0.1/32"], "access_file": str(self.path),
                                      "sessions": [{"id": "demo", "provider": "fake", "label": "Demo",
                                                    "send": True}]})
        self.access = self.settings.access
        self.token = self.access.redeem(self.access.issue())
        self.other = self.access.redeem(self.access.issue())
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def open(self, method, path, token=None, data=None, origin=ORIGIN):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test"}
        if origin:
            headers["Origin"] = origin
        if token is not None:
            headers["Cookie"] = f"{COOKIE}={token}"
        body = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            body = json.dumps(data or {})
        connection.request(method, path, body, headers)
        return connection.getresponse()

    def call(self, *args, **kwargs):
        response = self.open(*args, **kwargs)
        return response.status, json.loads(response.read())

    def logout(self, token=None, **kwargs):
        return self.call("POST", "/api/logout", token, **kwargs)

    def in_thread(self, action):
        """Run `action` beside the test. The answer waits for it and returns its result."""
        results = []
        worker = threading.Thread(target=lambda: results.append(action()), daemon=True)
        worker.start()

        def result():
            worker.join(5)
            self.assertEqual(len(results), 1, "the request did not end")
            return results[0]
        return result


class LogoutTests(ServedCase):
    def test_only_this_device_is_signed_out(self):
        self.access.issue()  # A link that nobody used yet.
        before = json.loads(self.path.read_text())
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(self.logout(self.token), DONE)
        self.assertEqual(self.call("GET", "/api/sessions", self.token), UNAUTHORIZED)
        self.assertEqual(self.call("GET", "/api/sessions", self.other)[0], 200)
        before["devices"] = [row for row in before["devices"] if row["digest"] != digest(self.token)]
        self.assertEqual(len(before["devices"]), 1)
        self.assertEqual(json.loads(self.path.read_text()), before)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), mode)
        self.assertEqual(mode, 0o600)

    def test_a_link_that_is_not_used_yet_still_works(self):
        key = self.access.issue()
        self.assertEqual(self.logout(self.token), DONE)
        self.assertIsNotNone(self.access.redeem(key))

    def test_sign_out_removes_an_expired_device(self):
        with patch("parlor_room.access.time.time", return_value=time.time() + SESSION_SECONDS):
            self.assertEqual(self.logout(self.token), DONE)
        self.assertFalse(self.access.allows(self.token))
        self.assertTrue(self.access.allows(self.other))

    def test_a_daily_metadata_write_failure_does_not_drop_a_read(self):
        with (patch("parlor_room.access.time.time", return_value=time.time() + 86400),
              patch.object(self.access, "write", side_effect=OSError)):
            self.assertEqual(self.call("GET", "/api/sessions", self.token)[0], 200)

    def test_the_call_cannot_name_another_device(self):
        names = {"session": digest(self.other), "device": digest(self.other), "token": self.other}
        self.assertEqual(self.call("POST", f"/api/logout?session={digest(self.other)}", self.token, names), DONE)
        self.assertFalse(self.access.allows(self.token))
        self.assertTrue(self.access.allows(self.other))

    def test_a_refused_call_changes_nothing(self):
        before = self.path.read_bytes()
        cases = [
            ("no origin", "POST", self.token, None, REFUSED_ORIGIN),
            ("foreign origin", "POST", self.token, "http://unrelated.test", REFUSED_ORIGIN),
            ("no cookie", "POST", None, ORIGIN, UNAUTHORIZED),
            ("empty cookie", "POST", "", ORIGIN, UNAUTHORIZED),
            ("damaged cookie", "POST", "short", ORIGIN, UNAUTHORIZED),
            ("GET", "GET", self.token, ORIGIN, (404, {"error": "Unknown route"})),
        ]
        for name, method, token, origin, expected in cases:
            with self.subTest(name):
                response = self.open(method, "/api/logout", token, origin=origin)
                self.assertIsNone(response.getheader("Set-Cookie"))
                self.assertEqual((response.status, json.loads(response.read())), expected)
                self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.access.allows(self.token))

    def test_a_second_call_answers_the_same_and_writes_nothing(self):
        first = self.open("POST", "/api/logout", self.token)
        answer = (first.status, first.read(), first.getheader("Set-Cookie"))
        self.assertEqual(answer[0], 200)
        before = (self.path.read_bytes(), self.path.stat().st_ino)
        # It does not wait for the lock either: a session that is gone has nothing to end.
        with self.access.locked():
            for token in (self.token, "x" * 43):
                with self.subTest(known=token == self.token):
                    again = self.open("POST", "/api/logout", token)
                    self.assertEqual((again.status, again.read(), again.getheader("Set-Cookie")), answer)
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_ino), before)

    def test_two_calls_at_the_same_time(self):
        locked = self.access.locked
        waiting = threading.Semaphore(0)

        def count_and_lock():
            waiting.release()
            return locked()

        with (patch.object(self.access, "locked", count_and_lock),
              patch.object(self.access, "write", wraps=self.access.write) as write):
            with locked():
                calls = [self.in_thread(lambda: self.logout(self.token)) for _ in range(2)]
                for _ in calls:
                    self.assertTrue(waiting.acquire(timeout=5))
            self.assertEqual([result() for result in calls], [DONE, DONE])
            write.assert_called_once()
        self.assertFalse(self.access.allows(self.token))
        self.assertTrue(self.access.allows(self.other))

    def test_a_send_that_waits_for_a_lock_is_refused(self):
        # The cookie check of the server asks for the principal, and `allows` asks there too.
        principal = self.access.principal
        checked = threading.Event()

        def principal_and_tell(token):
            answer = principal(token)
            checked.set()
            return answer

        draft = {"session": "demo", "text": "Fixture", "generation": GENERATION}
        with patch.object(self.access, "principal", principal_and_tell):
            with self.settings.sessions["demo"].lock:
                send = self.in_thread(lambda: self.call("POST", "/api/send", self.token, draft))
                self.assertTrue(checked.wait(5))
                self.assertEqual(self.logout(self.token), DONE)
            self.assertEqual(send(), UNAUTHORIZED)
        self.assertEqual(self.adapter.calls, [])

    def test_an_open_stream_ends(self):
        stream = self.open("GET", "/api/events?session=demo", self.token)
        self.assertEqual(stream.status, 200)
        while not stream.readline().startswith(b"data: "):
            pass
        started = time.monotonic()
        self.assertEqual(self.logout(self.token), DONE)
        rest = stream.read()
        self.assertLess(time.monotonic() - started, 4)
        self.assertNotIn(b"event: rotate", rest)

    def test_the_cookie_is_cleared_with_the_attributes_it_was_set_with(self):
        for scheme in ("http", "https"):
            with self.subTest(scheme=scheme), patch.object(self.settings, "scheme", scheme):
                origin = f"{scheme}://parlor-room.test"
                enrolled = self.open("POST", "/api/enroll", data={"key": self.access.issue()}, origin=origin)
                enrolled.read()
                made = enrolled.getheader("Set-Cookie")
                token = made.split(";", 1)[0].split("=", 1)[1]
                response = self.open("POST", "/api/logout", token, origin=origin)
                response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual("Secure" in made, scheme == "https")
                self.assertEqual(response.getheader("Set-Cookie"),
                                 made.replace(token, "").replace(f"Max-Age={SESSION_SECONDS}", "Max-Age=0"))

    def test_an_access_folder_that_others_can_write_is_not_reported_as_signed_out(self):
        before = self.path.read_bytes()
        self.folder.chmod(0o777)
        try:
            response = self.open("POST", "/api/logout", self.token)
            self.assertEqual(response.status, 503)
            self.assertIsNone(response.getheader("Set-Cookie"))
        finally:
            self.folder.chmod(0o700)
        self.assertEqual(self.path.read_bytes(), before)

    def test_every_call_leaves_one_audit_line_without_the_session(self):
        # Who signed out is named by the IDs of the account and of the device, once the cookie was looked at.
        known = {"actor_id", "device_id"}
        for token, origin, result, who in ((self.token, None, "origin_refused", set()),
                                           (None, ORIGIN, "unauthorized", set()),
                                           (self.token, ORIGIN, "accepted", known)):
            with self.subTest(result=result):
                self.log.seek(0)
                self.log.truncate()
                self.logout(token, origin=origin)
                record = json.loads(self.log.getvalue())
                self.assertEqual(record.keys(), {"time", "action", "result"} | who)
                self.assertEqual((record["action"], record["result"]), ("sign_out", result))
                self.assertNotIn(self.token, self.log.getvalue())
                self.assertNotIn(digest(self.token), self.log.getvalue())

    def test_no_other_module_can_take_the_route(self):
        with (patch("parlor_room.server.load_table", return_value=dict(logout_api.ROUTES)),
              self.assertRaisesRegex(ValueError, "/api/logout is named twice")):
            Server(self.settings)


if __name__ == "__main__":
    unittest.main()
