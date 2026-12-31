"""State cadence and recovery using synthetic connector replies."""

import contextlib
import io
import itertools
import re
import secrets
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.remote import connector, connector_cli, protocol
from parlor_room.remote.connector_file import Store


class ConnectorTests(unittest.TestCase):
    def test_projection_fits_wire_budget(self):
        events = [{"id": str(n), "kind": "message", "role": "assistant", "text": "🦉" * 16384}
                  for n in range(80)]
        body = connector.state_body("chat", "a" * 32, 1, True, {"events": events, "status": "ready"})
        self.assertLessEqual(len(connector.encoded(body)), protocol.STATE_BYTES)
        self.assertEqual(body["snapshot"]["events"][-1]["id"], "79")

    def test_rotation_is_durable_before_new_key_and_auth_refusal_stops(self):
        with tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
            store.initialize("https://127.0.0.1:1", [secrets.token_hex(32)])
            state = store.read()
            state.update(host="h000000000001", revision=1, key=secrets.token_hex(32))
            old = state["key"]
            state["chats"]["chat"] = {"local_id": "chatter", "provider": "claude"}
            store.write(state)
            calls = []

            def post(_state, route, body, *, key):
                calls.append(route)
                if route == protocol.HELLO:
                    if key != old:
                        self.assertTrue(store.read()["rekey"]["ack"])
                    return {"protocol": 1, "revision": 1, "chats": [], "rekey": key == old}
                if route == protocol.REKEY:
                    self.assertTrue(key == old and store.read()["rekey"]["ack"] is False)
                    return {"ok": True}
                return {"ok": True, "n": body["n"]}

            local = SimpleNamespace(read=lambda binding: (True, {"events": [], "status": "ready"}))
            connector.Connector(store, local, request=post).step()
            connector.Connector(store, local, request=post).step()
            self.assertEqual(calls, [protocol.HELLO, protocol.STATE, protocol.REKEY, protocol.HELLO, protocol.STATE])
            self.assertTrue(store.read()["key"] != old)
            self.assertIsNone(store.read()["rekey"])

            def no(*args, **kwargs):
                raise connector.RemoteError("remote_auth_refused")

            with self.assertRaisesRegex(connector.RemoteError, "remote_auth_refused"):
                connector.Connector(store, local, request=no).run()

    def test_another_chat_enrolls_after_a_grant_edit_and_never_at_an_older_revision(self):
        host, pin, url = "h000000000001", secrets.token_hex(32), "https://127.0.0.1:1"
        local = SimpleNamespace(registration=lambda identifier: {"provider": "claude", "label": None})
        with tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
            def enroll(identifier, revision):
                def post(_state, route, body, *, key):
                    return {"host": host, "protocol": 1, "revision": revision, "chat": f"chat-{identifier}"}
                connector.enroll(store, url, pin, host, secrets.token_hex(32), local, identifier, request=post)

            enroll("first", 1)
            enroll("second", 2)
            self.assertEqual(store.read()["revision"], 2)
            with self.assertRaisesRegex(connector.RemoteError, "invalid_reply"):
                enroll("third", 1)
            self.assertEqual(set(store.bindings()), {"chat-first", "chat-second"})

    def test_certificates_rotate_twice_and_an_unused_staged_one_is_replaced(self):
        first, second, third, fourth = (secrets.token_hex(32) for _ in range(4))
        with tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
            store.initialize("https://127.0.0.1:1", [first])
            state = store.read()
            state.update(host="h000000000001", revision=1, key=secrets.token_hex(32))
            store.write(state)

            def hello(served, staged):
                def post(_state, route, body, *, key):
                    return dict(protocol=1, revision=1, chats=[], rekey=False, served_pin=served, next_pin=staged)
                connector.Connector(store, None, request=post).step()
                return store.read()["pins"]

            self.assertEqual(hello(first, second), [first, second])
            self.assertEqual(hello(second, None), [second])
            self.assertEqual(hello(second, third), [second, third])
            self.assertEqual(hello(second, fourth), [second, fourth])
            self.assertEqual(hello(fourth, third), [fourth, third])
            # With the served certificate unknown, a third pin is refused.
            with self.assertRaisesRegex(connector.RemoteError, "unexpected_pin"):
                hello(None, first)
            self.assertEqual(store.read()["pins"], [fourth, third])

    def test_a_staged_certificate_is_dropped_when_none_is_staged_next(self):
        first, second, third = (secrets.token_hex(32) for _ in range(3))
        with tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
            store.initialize("https://127.0.0.1:1", [first])
            state = store.read()
            state.update(host="h000000000001", revision=1, key=secrets.token_hex(32))
            store.write(state)

            def hello(served, staged):
                def post(_state, route, body, *, key):
                    return dict(protocol=1, revision=1, chats=[], rekey=False, served_pin=served, next_pin=staged)
                connector.Connector(store, None, request=post).step()
                return store.read()["pins"]

            self.assertEqual(hello(first, second), [first, second])  # the second one is staged
            # The next certificate is null and the served one is the first: the second one is dropped.
            self.assertEqual(hello(first, None), [first])
            # A new one stages again over the single current certificate.
            self.assertEqual(hello(first, third), [first, third])
            # With the served certificate unknown, nothing is dropped.
            self.assertEqual(hello(None, None), [first, third])
            # And the served second one still retires the first over a null next, as before.
            self.assertEqual(hello(third, None), [third])
            self.assertEqual(store.read()["pins"], [third])

    def test_a_changed_failure_reason_is_reported_once_with_its_action_and_delay(self):
        class FakeStop:
            """Records every wait instead of taking it, so the loop runs without real waits, and stops after
            a fixed count of waits."""
            def __init__(self, waits):
                self.waits = waits
                self.delays = []

            def is_set(self):
                return len(self.delays) >= self.waits

            def wait(self, delay):
                self.delays.append(delay)

        def scripted(script):
            """One reply per attempt of the loop: `ok` answers a hello, a pair raises its RemoteError."""
            queue = list(script)

            def post(_state, route, body, *, key):
                step = queue.pop(0)
                if step == "ok":
                    return {"protocol": 1, "revision": 1, "chats": [], "rekey": False}
                raise connector.RemoteError(step[0], step[1])
            return post

        # (name, the scripted attempts, the waits the loop takes, one (word, action, delay) per report, and
        # one (low, high) pair per recorded delay). A report delay is the exact text it must carry, or None
        # for the jittered backoff, which is checked by its range.
        cases = (
            ("repeated outages report once", [("unreachable", None)] * 3, 3,
             [("unreachable", "check that the console is reachable", None)],
             [(1, 1.2), (2, 2.4), (4, 4.8)]),
            ("an upgrade response reports once", [("upgrade_required", None)] * 2, 2,
             [("upgrade_required", "update the incompatible installation", "3600 seconds.")],
             [(3600, 3600), (3600, 3600)]),
            ("a changed reason reports again", [("unreachable", None), ("upgrade_required", None)], 2,
             [("unreachable", "check that the console is reachable", None),
              ("upgrade_required", "update the incompatible installation", "3600 seconds.")],
             [(1, 1.2), (3600, 3600)]),
            ("recovery forgets the reason", [("unreachable", None), "ok", ("unreachable", None)], 3,
             [("unreachable", "check that the console is reachable", None),
              ("unreachable", "check that the console is reachable", None)], [(1, 1.2), (1, 1.2), (1, 1.2)]),
            ("a refusal gives its own delay", [("rate_limited", 7)] * 2, 2,
             [("rate_limited", None, "7 seconds.")], [(7, 7), (7, 7)]),
        )
        for name, script, waits, reports, delays in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
                store.initialize("https://127.0.0.1:1", [secrets.token_hex(32)])
                state = store.read()
                state.update(host="h000000000001", revision=1, key=secrets.token_hex(32))
                store.write(state)
                shown = []
                stop = FakeStop(waits)
                # The clock steps past the hello window, so every attempt after a recovery says hello again.
                clock = itertools.count(0, connector.HELLO_SECONDS + 5)
                connector.Connector(store, None, request=scripted(script), mono=lambda: next(clock),
                                    notice=shown.append).run(stop)
                self.assertEqual(len(shown), len(reports))
                for text, (word, action, delay) in zip(shown, reports):
                    self.assertIn(word, text)
                    if action is not None:
                        self.assertIn(action, text)
                    # Every report carries the retry delay; a jittered backoff is checked by its range.
                    found = re.search(r"next attempt in ([0-9.]+) seconds\.", text)
                    self.assertIsNotNone(found, text)
                    if delay is None:
                        self.assertGreaterEqual(float(found.group(1)), 1)
                        self.assertLessEqual(float(found.group(1)), 1.2)
                    else:
                        self.assertEqual(found.group(1) + " seconds.", delay)
                    self.assertNotIn("https://", text)  # the report omits the connection details
                self.assertEqual(len(stop.delays), len(delays))
                for got, (low, high) in zip(stop.delays, delays):
                    self.assertGreaterEqual(got, low - 1e-9)
                    self.assertLessEqual(got, high + 1e-9)
        # The module-level run carries the notice into the loop: a real run over the closed loopback port
        # reports the unreachable reason once, with no connection detail and no real wait.
        with self.subTest(case="the module run carries the notice"):
            with tempfile.TemporaryDirectory() as tmp:
                with Store(tmp) as store:
                    store.initialize("https://127.0.0.1:1", [secrets.token_hex(32)])
                    state = store.read()
                    value = secrets.token_hex(32)
                    state.update(host="h000000000001", revision=1, key=value)
                    store.write(state)
                shown = []
                stop = FakeStop(1)
                connector.run(tmp, [tmp], stop=stop, notice=shown.append)
                self.assertEqual(len(shown), 1)
                self.assertIn("unreachable", shown[0])
                self.assertIn("check that the console is reachable", shown[0])
                self.assertNotIn("https://", shown[0])
                self.assertNotIn("127.0.0.1", shown[0])
                self.assertNotIn(value, shown[0])
                found = re.search(r"next attempt in ([0-9.]+) seconds\.", shown[0])
                self.assertIsNotNone(found, shown[0])
                self.assertGreaterEqual(float(found.group(1)), 1)
                self.assertLessEqual(float(found.group(1)), 1.2)
                self.assertEqual(len(stop.delays), 1)
                self.assertGreaterEqual(stop.delays[0], 1 - 1e-9)
                self.assertLessEqual(stop.delays[0], 1.2 + 1e-9)
        # With no notice, the library default: the loop retries in silence and never crashes on it.
        with self.subTest(case="no notice stays silent"):
            with tempfile.TemporaryDirectory() as tmp, Store(tmp) as store:
                store.initialize("https://127.0.0.1:1", [secrets.token_hex(32)])
                state = store.read()
                state.update(host="h000000000001", revision=1, key=secrets.token_hex(32))
                store.write(state)
                stop = FakeStop(2)
                connector.Connector(store, None, request=scripted([("unreachable", None)] * 2)).run(stop)
                self.assertEqual(len(stop.delays), 2)  # both failures retried, no report asked of None
        # The command line shows the report on standard error.
        with self.subTest(case="the command line shows the report"):
            def fake_run(folder, roots, stop=None, notice=None):
                notice(connector.retry_notice("unreachable", 1))
            command = SimpleNamespace(connector_action="run", folder=None, root=None)
            with patch.object(connector_cli.connector, "run", fake_run), \
                 contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(connector_cli.run(command), 0)
            self.assertIn("check that the console is reachable", err.getvalue())
            self.assertIn("next attempt in 1 seconds.", err.getvalue())
