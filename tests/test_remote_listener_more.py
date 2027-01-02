"""The five routes end to end and what they leave behind, from test_remote_listener.py, split so that each
file stays under 600 lines: the routes themselves, the audit lines of the family, the refused sign-in log,
the snapshot a removal leaves, the two locks around one state request, and the order of a refusal.

The helpers, the module constants and the one certificate of the family stay in `test_remote_listener.py`
and are imported from there. No test case is imported back into this file, so none runs twice.
"""

import contextlib
import io
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.remote import hub as hub_module
from parlor_room.remote import listener, pins, protocol
from parlor_room.remote.hosts import Conflict, Hosts, Untrusted
from parlor_room.version import version
from test_remote_listener import (AUTH_REFUSED, GRANT, GRANT2, HOST, HOST2, KEY, KEY2, OTHER_EPOCH,
                                  Harness, auth_headers, enroll_body, enroll_via_route, exchange, hello_body,
                                  hello_via_route, request, state_body)
from test_remote_pins import HAS_OPENSSL


class RouteTests(unittest.TestCase):
    """The five routes end to end on real TLS: enrollment, hello, state, rekey and leave, with the exact
    answers, the binding scopes, the epochs and the version negotiation."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_enroll_holds_the_exact_answer(self):
        with Harness() as harness:
            status, answer = enroll_via_route(harness)
            self.assertEqual(status, 200)
            self.assertEqual(set(answer), {"host", "revision", "chat", "protocol"})
            self.assertEqual((answer["host"], answer["revision"], answer["chat"]),
                             (HOST, 1, "chat-one"))

    def test_hello_answers_the_checked_surface(self):
        with Harness(with_next=True) as harness:
            enroll_via_route(harness)
            start = time.time()
            status, headers, body = hello_via_route(harness)
            end = time.time()
            answer = json.loads(body)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("connection"), "close")
            self.assertEqual(set(answer), {"protocol", "release", "now", "revision", "chats",
                                           "limits", "next_pin", "rekey"})
            self.assertEqual(answer["protocol"], 1)
            self.assertEqual(answer["release"], version())
            self.assertTrue(int(start) <= answer["now"] <= end + 1)  # the server reports a whole second
            self.assertEqual(answer["revision"], 1)
            self.assertEqual(answer["chats"], [])  # nothing claimed, nothing shown
            self.assertEqual(answer["limits"], listener.LIMITS)
            self.assertEqual(answer["next_pin"], pins.pem_pin(harness.next_path))
            self.assertFalse(answer["rekey"])
            for forbidden in ("send", "command", "open", "approve", "key", "code"):
                self.assertNotIn(forbidden, answer)

    def test_hello_shows_only_the_verified_claims(self):
        with Harness() as harness:
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST, "codex", chat="chat-two")
            status, headers, body = exchange(
                harness.port,
                request("POST", protocol.ENROLL, enroll_body(code, None, provider="codex"),
                        headers=auth_headers()))
            self.assertEqual(status, 200)
            status, headers, body = hello_via_route(
                harness, chats=[
                    {"id": "chat-one", "provider": "claude", "ready": True, "wake": False,
                     "owner_alive": True},
                    {"id": "chat-two", "provider": "codex", "ready": False, "wake": True,
                     "owner_alive": False}])
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["chats"],
                             [{"id": "chat-one", "provider": "claude"},
                              {"id": "chat-two", "provider": "codex"}])

    def test_an_unknown_claim_is_refused_and_never_echoed(self):
        with Harness() as harness:
            enroll_via_route(harness)
            cases = (
                ("unknown chat", {"id": "chat-nowhere", "provider": "claude", "ready": True,
                                  "wake": False, "owner_alive": True}),
                ("another provider", {"id": "chat-one", "provider": "codex", "ready": True,
                                      "wake": False, "owner_alive": True}),
            )
            for name, claim in cases:
                with self.subTest(name):
                    status, headers, body = hello_via_route(harness, chats=[claim])
                    self.assertEqual(status, 403)
                    self.assertEqual(body, b'{"error": "chat_not_bound", "retry_after": null}')
                    self.assertNotIn(b"chat-nowhere", body)

    def test_the_version_is_negotiated_and_426_when_it_cannot_be(self):
        with Harness() as harness:
            enroll_via_route(harness)
            status, headers, body = hello_via_route(harness, protocol={"low": 2, "high": 5})
            self.assertEqual((status, body), (426, b'{"error": "upgrade_required", "retry_after": null}'))
            # A span the shape itself refuses is the generic error, before any negotiation.
            status, headers, body = hello_via_route(harness, protocol={"low": 4, "high": 2})
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))
            status, headers, body = hello_via_route(harness, protocol={"low": 1, "high": 65535})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["protocol"], 1)

    def test_state_verifies_the_scope_and_the_epoch_and_holds_n(self):
        with Harness(grants=(GRANT, GRANT2)) as harness:  # HOST2 needs its own grant to issue a code
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST2, "claude", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)))
            self.assertEqual(hello_via_route(harness)[0], 200)  # the epoch is set
            cases = (
                ("a chat of another host", state_body("chat-two"), 403, "chat_not_bound"),
                ("an unbound chat", state_body("chat-nowhere"), 403, "chat_not_bound"),
                ("a stale epoch", state_body("chat-one", epoch=OTHER_EPOCH), 409, "stale_epoch"),
            )
            for name, body, expected, word in cases:
                with self.subTest(name):
                    status, headers, answer = exchange(
                        harness.port, request("POST", protocol.STATE, body, headers=auth_headers()))
                    self.assertEqual(status, expected)
                    self.assertEqual(json.loads(answer), {"error": word, "retry_after": None})
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one"), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A stale repeat answers with the held `n` and never replaces the snapshot.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", n=1), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A second update inside the second is rate limited with the seconds to wait.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", n=2), headers=auth_headers()))
            self.assertEqual(status, 429)
            answer = json.loads(body)
            self.assertEqual(answer["error"], "rate_limited")
            self.assertGreaterEqual(answer["retry_after"], 1)
            self.assertEqual(headers.get("retry-after"), str(answer["retry_after"]))

    def test_state_keeps_only_the_projection(self):
        rich = {"status": "idle", "phase": "busy", "send": True, "pending": [{"id": "ap-1"}],
                "delivery": "sent", "controls": {"active": True},
                "events": [{"id": "event-1", "kind": "message", "role": "agent", "text": "hi",
                            "pictures": [{"id": "fictional"}], "controls": {"stop": None}}]}
        with Harness() as harness:
            enroll_via_route(harness)
            hello_via_route(harness)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one", snapshot=rich), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            # A phase outside the family is the generic shape error, and never a value of the body.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE,
                state_body("chat-one", n=5, snapshot={"status": "idle", "phase": "weird", "events": []}),
                headers=auth_headers()))
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))

    def test_rekey_stages_and_the_first_valid_request_promotes(self):
        with Harness() as harness:
            enroll_via_route(harness)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            self.assertEqual(status, 200)  # the staged key promotes on its first valid request
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(), headers=auth_headers(key=KEY)))
            self.assertEqual((status, body), (401, AUTH_REFUSED))  # the old key is dropped
            # A bad shape is the generic error and never a value of the body.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": "nope"}).encode(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))

    def test_leave_removes_the_exact_scoped_binding(self):
        with Harness() as harness:
            enroll_via_route(harness, chat="chat-one")
            code = harness.service.hosts.issue_code(HOST, "codex", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL,
                                           enroll_body(code, None, provider="codex"),
                                           headers=auth_headers()))
            self.assertEqual(hello_via_route(harness)[0], 200)
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.LEAVE, json.dumps({"chat": "chat-one"}).encode(), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            # Gone for good: the scope refuses it now, and the other chat is untouched.
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-one"), headers=auth_headers()))
            self.assertEqual((status, body), (403, b'{"error": "chat_not_bound", "retry_after": null}'))
            status, headers, body = exchange(harness.port, request(
                "POST", protocol.STATE, state_body("chat-two", n=1), headers=auth_headers()))
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))

    def test_hello_rekey_flag_follows_the_key_age(self):
        with Harness() as harness:
            enroll_via_route(harness)
            state = Path(harness.settings.remote_runtime.state_file)
            record = json.loads(state.read_text())
            record["hosts"][HOST]["key_made"] -= 31 * 24 * 3600  # thirty-one days: the key is due
            state.write_text(json.dumps(record, separators=(",", ":")))
            status, headers, body = hello_via_route(harness)
            self.assertEqual((status, json.loads(body)["rekey"]), (200, True))

    def test_an_unexpected_store_fault_is_the_generic_bounded_error(self):
        with Harness() as harness:
            enroll_via_route(harness)
            # A corrupted or otherwise untrusted private store surfaces inside an authenticated handler as a
            # HostsError. The listener answers the one generic bounded error and never the fault text. The
            # rekey and leave handlers fold their own Conflict into the same word, and the outer clause folds
            # any other HostsError or OSError into it too.
            fault = "the state file is untrusted and cannot be read"
            with patch.object(Hosts, "stage_key", side_effect=Untrusted(fault)):
                status, headers, body = exchange(harness.port, request(
                    "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, body), (503, b'{"error": "console_busy", "retry_after": null}'))
            self.assertNotIn(fault.encode(), body)  # the fault text never leaves

    def test_a_handler_conflict_is_the_same_generic_bounded_error(self):
        with Harness() as harness:
            enroll_via_route(harness)
            # A race the request cannot fix surfaces as a store Conflict inside the handler; the answer is the
            # one generic bounded error, never the conflict text.
            with patch.object(Hosts, "stage_key", side_effect=Conflict("The host revision moved")):
                status, headers, body = exchange(harness.port, request(
                    "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            self.assertEqual((status, body), (503, b'{"error": "console_busy", "retry_after": null}'))


class AuditTests(unittest.TestCase):
    """The audit lines of the family: one for an accepted enrollment, one for a key change as it takes
    effect, one for a leave, and refused sign-ins at most one line a minute for one peer. Each record
    carries the host ID only, and never a value of the request."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def setUp(self):
        self.captured = io.StringIO()

    def records(self):
        return [json.loads(line) for line in self.captured.getvalue().splitlines() if line.strip()]

    def test_enroll_key_and_leave_each_leave_one_line_with_the_host_id(self):
        with Harness() as harness, contextlib.redirect_stderr(self.captured):
            enroll_via_route(harness)
            hello_via_route(harness)  # an ordinary hello under the current key is no change
            exchange(harness.port, request(
                "POST", protocol.REKEY, json.dumps({"new_key": KEY2}).encode(), headers=auth_headers()))
            # The staged key takes effect on its first valid request: that one request names the change.
            exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            # A later request under the same key is no second change.
            exchange(harness.port, request(
                "POST", protocol.HELLO, hello_body(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
            exchange(harness.port, request(
                "POST", protocol.LEAVE, json.dumps({"chat": "chat-one"}).encode(),
                headers=[("Authorization", f"Parlor-Remote {HOST}:{KEY2}")]))
        records = self.records()
        self.assertEqual([(record["action"], record["result"]) for record in records],
                         [("remote_enroll", "enrolled"), ("remote_key", "changed"), ("remote_leave", "left")])
        for record in records:
            self.assertEqual(set(record), {"time", "action", "result", "host_id"})
            self.assertEqual(record["host_id"], HOST)
        text = self.captured.getvalue()
        self.assertNotIn(KEY, text)
        self.assertNotIn(KEY2, text)

    def test_refused_sign_ins_are_one_line_a_minute_for_one_peer(self):
        with Harness(clients=("127.0.0.0/8",)) as harness, contextlib.redirect_stderr(self.captured):
            refused = request("POST", protocol.HELLO, hello_body(), headers=auth_headers(key=KEY2))
            for _ in range(3):  # three bad guesses from one peer: the one line stands
                exchange(harness.port, refused)
            exchange(harness.port, refused, source="127.0.0.2")  # another peer: its own line
            exchange(harness.port, request("POST", protocol.HELLO, hello_body(),
                                           headers=[("Authorization", "Bearer something")]),
                     source="127.0.0.3")  # a header without a family host ID: the line names no host
        records = self.records()
        self.assertEqual([(record["action"], record["result"]) for record in records],
                         [("remote_auth", "refused")] * 3)
        self.assertEqual([record.get("host_id") for record in records], [HOST, HOST, None])
        for record in records:
            self.assertTrue(set(record) <= {"time", "action", "result", "host_id"})
        text = self.captured.getvalue()
        self.assertNotIn(KEY, text)
        self.assertNotIn(KEY2, text)


class RefusalLogTests(unittest.TestCase):
    """The refused sign-in log on its own: one line a minute for one peer, and the peers stay bounded."""

    def test_the_minute_and_the_bound(self):
        moments = [1000.0]
        refusals = listener.Refusals(clock=lambda: moments[0])
        self.assertTrue(refusals.line("127.0.0.1"))
        self.assertFalse(refusals.line("127.0.0.1"))  # inside the minute
        self.assertFalse(refusals.line("::ffff:127.0.0.1"))  # the mapped form is the same peer
        self.assertTrue(refusals.line("::ffff:127.0.0.2"))  # and another peer owes its own line
        moments[0] += 59
        self.assertFalse(refusals.line("127.0.0.1"))
        moments[0] += 1  # exactly one minute later: the line is owed again
        self.assertTrue(refusals.line("127.0.0.1"))
        for number in range(listener.REFUSAL_PEERS):
            self.assertTrue(refusals.line(f"10.0.0.{number + 10}"))
        self.assertLessEqual(len(refusals._last), listener.REFUSAL_PEERS)


class StaleSnapshotTests(unittest.TestCase):
    """Snapshots of a host whose binding is no longer current are dropped before the count of held chats,
    after `host remove` at the command line too: the live listener reads the store on every state
    request, so a removal the hub was never told about leaves with the next one."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_a_state_request_drops_the_snapshots_the_store_no_longer_holds(self):
        with Harness(grants=(GRANT, GRANT2)) as harness:
            enroll_via_route(harness, chat="chat-one")
            hello_via_route(harness)
            exchange(harness.port, request("POST", protocol.STATE, state_body("chat-one"),
                                           headers=auth_headers()))
            service = harness.service
            held = service.hosts.binding("chat-one")
            self.assertTrue(service.hub.has_snapshot(held))
            # The command line removed the host: the store no longer holds its binding, and the hub was
            # never told. The next state request of another host reads the count after the drop.
            service.hosts.remove_host(HOST)
            issued = service.hosts.issue_code(HOST2, "claude", chat="chat-two")
            exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(issued, KEY2)))
            headers = [("Authorization", f"Parlor-Remote {HOST2}:{KEY2}")]
            exchange(harness.port, request("POST", protocol.HELLO, hello_body(), headers=headers))
            exchange(harness.port, request("POST", protocol.STATE, state_body("chat-two"), headers=headers))
            self.assertFalse(service.hub.has_snapshot(held))


class LockTests(unittest.TestCase):
    """The shape of the store lock on one state request: authentication under the lock, the parse and the
    preparation of the snapshot outside it, and the binding check and the hub write under the lock taken
    again. Neither the store lock nor the hub lock is held for the preparation work."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def test_a_state_request_parses_and_prepares_outside_the_store_lock(self):
        with Harness() as harness:
            enroll_via_route(harness)
            hello_via_route(harness)
            service = harness.service
            depth = []
            real_transaction = Hosts.transaction

            @contextlib.contextmanager
            def traced_transaction(store):
                depth.append(True)
                try:
                    with real_transaction(store):
                        yield
                finally:
                    depth.pop()

            observed = []
            real_prepare = hub_module.prepare

            def traced_prepare(snapshot, **options):
                # No store transaction is open and the hub's lock is free: the work runs without either.
                self.assertFalse(depth)
                self.assertTrue(service.hub._lock.acquire(blocking=False))
                service.hub._lock.release()
                observed.append("prepare")
                return real_prepare(snapshot, **options)

            real_checked = listener._checked

            def traced_checked(target, raw):
                self.assertFalse(depth)  # the parse of the body runs outside the store lock too
                observed.append("parse")
                return real_checked(target, raw)

            with (patch.object(Hosts, "transaction", traced_transaction),
                  patch.object(hub_module, "prepare", traced_prepare),
                  patch.object(listener, "_checked", traced_checked),
                  patch.object(protocol, "project_snapshot", wraps=protocol.project_snapshot) as project):
                status, headers, body = exchange(
                    harness.port, request("POST", protocol.STATE, state_body("chat-one"),
                                          headers=auth_headers()))
            # The binding check and the write still land: the request is accepted under the lock taken again.
            self.assertEqual((status, json.loads(body)), (200, {"ok": True, "n": 1}))
            self.assertEqual(observed, ["parse", "prepare"])
            project.assert_called_once()

    def change_while_parsing(self, harness, route, raw, change):
        """One authenticated request whose body is parsed just before `change` runs, between the two locks."""
        real_checked = listener._checked

        def checked(target, data):
            body = real_checked(target, data)
            change()
            return body

        with patch.object(listener, "_checked", checked):
            return exchange(harness.port, request("POST", route, raw, headers=auth_headers()))

    def test_a_host_removed_between_the_locks_is_refused_and_leaves_no_contact(self):
        for route, raw in ((protocol.HELLO, hello_body()), (protocol.STATE, state_body("chat-one"))):
            with self.subTest(route), Harness() as harness:
                enroll_via_route(harness)
                hello_via_route(harness)
                service = harness.service

                def remove():
                    service.hosts.remove_host(HOST)
                    service.hub.drop(HOST)

                status, headers, body = self.change_while_parsing(harness, route, raw, remove)
                self.assertEqual((status, body), (401, AUTH_REFUSED))
                self.assertEqual(service.hub.contact(HOST, 1).state, "never_connected")

    def test_a_stop_between_the_locks_writes_nothing(self):
        with Harness() as harness:
            enroll_via_route(harness)
            service = harness.service
            raw = json.dumps({"chat": "chat-one"}).encode()
            answer = self.change_while_parsing(harness, protocol.LEAVE, raw, service._stopped.set)
            self.assertIsNone(answer)
            self.assertIsNotNone(service.hosts.binding("chat-one"))


class AuthTests(unittest.TestCase):
    """The one refusal word for every credential failure, and the admission order: peer, TLS, framing and
    full read, auth, version, binding. Each case gets its own peer so the guess windows stay apart."""

    @classmethod
    def setUpClass(cls):
        if not HAS_OPENSSL:
            raise unittest.SkipTest("the system openssl makes the temporary certificate")

    def setUp(self):
        self.harness = Harness(clients=("127.0.0.0/8",), grants=(GRANT, GRANT2))
        self.harness.__enter__()
        self.addCleanup(self.harness.__exit__)
        self.source = 2

    def next_source(self):
        self.source += 1
        return f"127.0.0.{self.source}"

    def refused_hello(self, headers=(), **fields):
        return exchange(self.harness.port,
                        request("POST", protocol.HELLO, hello_body(**fields), headers=headers),
                        source=self.next_source())

    def enroll_refused(self, code, source=None):
        return exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
                        source=source if source is not None else self.next_source())

    def test_every_credential_failure_is_the_one_word(self):
        cases = (
            ("no header", self.refused_hello()),
            ("a repeated header", self.refused_hello(headers=auth_headers() * 2)),
            ("another scheme", self.refused_hello(headers=[("Authorization", f"Bearer {HOST}:{KEY}")])),
            ("no key", self.refused_hello(headers=[("Authorization", f"Parlor-Remote {HOST}")],
                                          )),
            ("a short host", self.refused_hello(headers=auth_headers(host="h1234"))),
            ("an upper-case key", self.refused_hello(headers=auth_headers(key=KEY.upper()))),
            ("a wrong key", self.refused_hello(headers=auth_headers(key=KEY2))),
            ("an unknown host", self.refused_hello(headers=auth_headers(host=HOST2))),
            ("an unknown code", self.enroll_refused("0" * 64)),
            ("an expired code", self.enroll_refused_expired()),
        )
        for name, (status, headers, body) in cases:
            with self.subTest(name):
                self.assertEqual(status, 401)
                self.assertEqual(body, AUTH_REFUSED)  # byte-identical, and never a value of the request
        # And the word is the same one the store-level failures use, without a single secret in it.
        for secret in (KEY, KEY2):
            self.assertNotIn(secret.encode(), AUTH_REFUSED)

    def enroll_refused_expired(self):
        harness = self.harness
        code = harness.service.hosts.issue_code(HOST, "claude", chat="chat-expired")
        state = Path(harness.settings.remote_runtime.state_file)
        record = json.loads(state.read_text())
        record["codes"][-1]["issued"], record["codes"][-1]["expires"] = 1, 2  # expired, still a valid record
        state.write_text(json.dumps(record, separators=(",", ":")))
        return exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
                        source=self.next_source())

    def test_a_revoked_host_is_refused_like_every_other_failure(self):
        harness = self.harness
        code = harness.service.hosts.issue_code(HOST2, "claude", chat="chat-two")
        exchange(harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)))
        harness.service.hosts.remove_host(HOST2)
        status, headers, body = exchange(
            harness.port, request("POST", protocol.HELLO, hello_body(),
                                  headers=[("Authorization", f"Parlor-Remote {HOST2}:{KEY2}")]),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))

    def test_the_order_is_framing_then_auth_then_version_then_binding(self):
        # Framing comes before auth: a transfer encoding with no header at all is the shape error.
        status, headers, body = exchange(
            self.harness.port,
            request("POST", protocol.HELLO, hello_body(), headers=[("Transfer-Encoding", "chunked")]),
            source=self.next_source())
        self.assertEqual((status, body), (400, b'{"error": "invalid_request", "retry_after": null}'))
        # The full read comes before auth, but an unauthenticated caller cannot submit a payload.
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.HELLO, b"{not json"),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # Enroll the host so the version case below carries a real authentication.
        enroll_via_route(self.harness, source=self.next_source())
        # Auth comes before version: an unauthenticated hello with a bad span is the refusal word.
        status, headers, body = self.refused_hello(protocol={"low": 2, "high": 5})
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # Version comes before binding: an authenticated hello with a bad span is the upgrade.
        status, headers, body = hello_via_route(self.harness, protocol={"low": 2, "high": 5})
        self.assertEqual((status, body), (426, b'{"error": "upgrade_required", "retry_after": null}'))
        # Binding comes last: an authenticated hello with a good version and an unknown claim.
        status, headers, body = hello_via_route(
            self.harness, chats=[{"id": "chat-nowhere", "provider": "claude", "ready": True,
                                  "wake": False, "owner_alive": True}])
        self.assertEqual((status, body), (403, b'{"error": "chat_not_bound", "retry_after": null}'))

    def test_enroll_needs_no_header_only_for_its_own_key_or_replay(self):
        # A first enrollment with the key in the body needs no header.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-first")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
            source=self.next_source())
        self.assertEqual((status, json.loads(body)), (200, {"host": HOST, "revision": 1,
                                                            "chat": "chat-first", "protocol": 1}))
        # A second chat of the same host needs the exact header: without it the redemption is refused.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-second")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code)),
            source=self.next_source())
        self.assertEqual((status, body), (401, AUTH_REFUSED))
        # With the exact header and no key in the body it lands.
        code = self.harness.service.hosts.issue_code(HOST, "claude", chat="chat-third")
        status, headers, body = exchange(
            self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, None),
                                       headers=auth_headers()),
            source=self.next_source())
        self.assertEqual((status, json.loads(body)["chat"]), (200, "chat-third"))
        # A lost initial response can be replayed with the matching key and no header: the exact binding
        # comes back rather than a refusal. A host of its own, so this first enrollment is truly a first.
        code = self.harness.service.hosts.issue_code(HOST2, "claude", chat="chat-replay")
        first = exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)),
                         source=self.next_source())
        self.assertEqual(first[0], 200)
        replay = exchange(self.harness.port, request("POST", protocol.ENROLL, enroll_body(code, KEY2)),
                          source=self.next_source())
        self.assertEqual((replay[0], json.loads(replay[2])),
                         (200, {"host": HOST2, "revision": 1, "chat": "chat-replay", "protocol": 1}))
