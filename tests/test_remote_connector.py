"""State cadence and recovery using synthetic connector replies."""

import secrets
import tempfile
import unittest
from types import SimpleNamespace

from parlor_room.remote import connector, protocol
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
