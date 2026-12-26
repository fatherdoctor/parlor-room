"""The shared protocol of the enrolled remote family: its routes and limits, its error words, its validators,
its projection and its seams. One table per promise, with the like cases together.

Every value here is invented. Nothing in this file opens a file, a socket or a database, and no test sends a
message to a real agent.
"""

import json
import unittest
from unittest.mock import patch

from parlor_room import remote
from parlor_room.remote import interfaces, protocol
from parlor_room.remote.protocol import Refused
from remote_fakes import AUTH, BINDING, CONTACT, GRANT, HOST, FakeHostStore, FakeHub


CODE = "a" * 64  # 64 lower-case hex digits: 32 bytes
KEY = "b" * 64
EPOCH = "c" * 32  # 32 lower-case hex digits
RELEASE = "0.3.0-beta.1"
NOW = 1700000000

ENROLL_BASE = {"code": CODE, "provider": "claude", "label": "Lab", "release": RELEASE,
               "protocol": {"low": 1, "high": 1}}

CHAT = {"id": "chat-1", "provider": "claude", "ready": True, "wake": False, "owner_alive": True}
HELLO_BASE = {"protocol": {"low": 1, "high": 1}, "release": RELEASE, "epoch": EPOCH, "now": NOW, "chats": [CHAT]}

# A repository Snapshot with every control surface a projection must strip, and an event with every field.
SNAPSHOT = {
    "events": [{
        "id": "event-1", "kind": "message", "role": "agent", "text": "hello\x07", "timestamp": NOW,
        "pictures": [{"id": "fictional-picture"}],
        "changes": [{"path": "/secret/file.py", "added": 1, "removed": 0}],
        "summary": "a summary", "call_id": "call-1", "time_source": "provider", "duration_seconds": 1.5,
        "diff_unavailable": False, "tool_result": True, "failed": False, "direction": "received",
        "turn_boundary": True, "mid_turn": False, "unknown": {"drop": True},
    }],
    "pending": [{"id": "ap-1", "summary": "act"}],
    "status": "idle",
    "send": True,
    "generation": "gen-1",
    "pictures": True,
    "submissions": [{"id": "s-1"}],
    "delivery": "sent",
    "delivery_id": "m-1",
    "taken_back": ["m-1"],
    "sent_as": {"event-1": "m-1"},
    "controls": {"active": True, "queued": [], "more": False, "stop": None, "run": None},
    "turn_started_at": 1,
    "phase": "busy",
    "hold": True,
    "context": {"model": "secret-model"},
}
PROJECTED = {
    "status": "idle",
    "phase": "busy",
    "send": False,
    "pending": [],
    "delivery": None,
    "events": [{"id": "event-1", "kind": "message", "role": "agent", "text": "hello", "timestamp": NOW,
                "tool_result": True, "failed": False, "direction": "received",
                "turn_boundary": True, "mid_turn": False}],
}
NEUTRAL = {"status": "", "phase": None, "send": False, "pending": [], "delivery": None, "events": []}


# The case changes of a table: each one takes the fresh body and gives the object under test, so a case can also
# replace the object itself ("body not an object").
def with_(**fields):
    return lambda body: {**body, **fields}


def without(*keys):
    return lambda body: {key: value for key, value in body.items() if key not in keys}


def chat(**fields):
    """Set fields on the first chat of a hello."""
    return lambda body: {**body, "chats": [{**body["chats"][0], **fields}]}


def drop_chat(key):
    """Drop one key from the first chat of a hello."""
    return lambda body: {**body, "chats": [{k: v for k, v in body["chats"][0].items() if k != key}]}


def many_chats(count):
    return lambda body: {**body, "chats": [dict(CHAT, id=f"chat-{n}") for n in range(count)]}


def not_an_object(body):
    return []


class ShapesTests(unittest.TestCase):
    """The rules every validator shares, in one table: the body is one object, a missing key refuses, a wrong
    type refuses, a bool is not an int, an unknown key is ignored and dropped, and a refusal carries only its
    word."""

    def run_table(self, validate, base, cases):
        for name, change, expected in cases:
            with self.subTest(name):
                body = change(json.loads(json.dumps(base)))
                if isinstance(expected, str):
                    try:
                        validate(body)
                    except Refused as error:
                        self.assertEqual(error.error, expected)
                        self.assertIsNone(error.retry_after)
                        self.assertEqual(str(error), expected)  # the word only, never a value
                    else:
                        self.fail(f"{name} was accepted")
                else:
                    checked = validate(body)
                    self.assertEqual(checked, expected)
                    self.assertIsNot(checked, body)  # a new object, never the one that came

    def test_enroll(self):
        cases = (
            ("valid", with_(key=KEY), {**ENROLL_BASE, "key": KEY}),
            ("valid without the key", lambda body: dict(body), dict(ENROLL_BASE)),
            ("an unknown key is ignored", with_(secret="x"), dict(ENROLL_BASE)),
            ("missing code", without("code"), "invalid_request"),
            ("missing provider", without("provider"), "invalid_request"),
            ("missing label", without("label"), "invalid_request"),
            ("missing release", without("release"), "invalid_request"),
            ("missing protocol", without("protocol"), "invalid_request"),
            ("code upper case", with_(code=CODE.upper()), "invalid_request"),
            ("code one short", with_(code=CODE[:-1]), "invalid_request"),
            ("code a number", with_(code=1), "invalid_request"),
            ("key upper case", with_(key=KEY.upper()), "invalid_request"),
            ("key one long", with_(key=KEY + "0"), "invalid_request"),
            ("provider unknown", with_(provider="cursor"), "invalid_request"),
            ("provider a list", with_(provider=["claude"]), "invalid_request"),
            ("label empty", with_(label=""), "invalid_request"),
            ("label with outer spaces", with_(label=" Lab "), "invalid_request"),
            ("label a control character", with_(label="La\x07b"), "invalid_request"),
            ("release over the limit", with_(release="r" * 65), "invalid_request"),
            ("release a control character", with_(release="re\x00lease"), "invalid_request"),
            ("protocol not an object", with_(protocol=1), "invalid_request"),
            ("protocol span missing low", with_(protocol={"high": 1}), "invalid_request"),
            ("protocol span low a bool", with_(protocol={"low": True, "high": 1}), "invalid_request"),
            ("protocol span low zero", with_(protocol={"low": 0, "high": 1}), "invalid_request"),
            ("protocol span over the limit", with_(protocol={"low": 1, "high": 65536}), "invalid_request"),
            ("protocol span upside down", with_(protocol={"low": 2, "high": 1}), "invalid_request"),
            ("body not an object", not_an_object, "invalid_request"),
        )
        self.run_table(protocol.validate_enroll, ENROLL_BASE, cases)

    def test_hello(self):
        cases = (
            ("valid", lambda body: dict(body), dict(HELLO_BASE, chats=[CHAT])),
            ("valid with no chats", with_(chats=[]), dict(HELLO_BASE, chats=[])),
            ("an unknown key is ignored", with_(secret="x"), dict(HELLO_BASE, chats=[CHAT])),
            ("an unknown chat key is ignored", chat(secret="x"), dict(HELLO_BASE, chats=[CHAT])),
            ("missing protocol", without("protocol"), "invalid_request"),
            ("protocol a string", with_(protocol="1"), "invalid_request"),
            ("protocol a bool", with_(protocol=True), "invalid_request"),
            ("protocol zero", with_(protocol={"low": 0, "high": 1}), "invalid_request"),
            ("missing release", without("release"), "invalid_request"),
            ("missing epoch", without("epoch"), "invalid_request"),
            ("epoch one short", with_(epoch=EPOCH[:-1]), "invalid_request"),
            ("epoch upper case", with_(epoch=EPOCH.upper()), "invalid_request"),
            ("missing now", without("now"), "invalid_request"),
            ("now negative", with_(now=-1), "invalid_request"),
            ("now a bool", with_(now=True), "invalid_request"),
            ("now past the limit", with_(now=protocol.MAX_UNIX + 1), "invalid_request"),
            ("missing chats", without("chats"), "invalid_request"),
            ("chats not a list", with_(chats={}), "invalid_request"),
            ("more chats than the grant holds", many_chats(17), "chat_limit"),
            ("chat missing wake", drop_chat("wake"), "invalid_request"),
            ("chat ready a number", chat(ready=1), "invalid_request"),
            ("chat id with an outer space", chat(id=" chat-1"), "invalid_request"),
            ("chat provider unknown", chat(provider="bash"), "invalid_request"),
            ("body not an object", not_an_object, "invalid_request"),
        )
        self.run_table(protocol.validate_hello, HELLO_BASE, cases)

    def test_state(self):
        base = {"chat": "chat-1", "epoch": EPOCH, "n": 3, "owner_alive": True, "snapshot": {"events": [], "status": ""}}
        expected = {"chat": "chat-1", "epoch": EPOCH, "n": 3, "owner_alive": True, "snapshot": NEUTRAL}
        cases = (
            ("valid", lambda body: dict(body), expected),
            ("an unknown key is ignored", with_(secret="x"), expected),
            ("n at the far end of 64 bits", with_(n=protocol.MAX_N), dict(expected, n=protocol.MAX_N)),
            ("missing chat", without("chat"), "invalid_request"),
            ("chat with an outer space", with_(chat=" chat-1"), "invalid_request"),
            ("missing epoch", without("epoch"), "invalid_request"),
            ("epoch a number", with_(epoch=1), "invalid_request"),
            ("missing n", without("n"), "invalid_request"),
            ("n negative", with_(n=-1), "invalid_request"),
            ("n a bool", with_(n=True), "invalid_request"),
            ("n past 64 bits", with_(n=2 ** 64), "invalid_request"),
            ("missing owner_alive", without("owner_alive"), "invalid_request"),
            ("owner_alive a string", with_(owner_alive="yes"), "invalid_request"),
            ("missing snapshot", without("snapshot"), "invalid_request"),
            ("snapshot not an object", with_(snapshot=[]), "invalid_request"),
            ("body not an object", not_an_object, "invalid_request"),
        )
        self.run_table(protocol.validate_state, base, cases)

    def test_rekey_and_leave(self):
        rekey_cases = (
            ("valid", lambda body: dict(body), {"new_key": KEY}),
            ("an unknown key is ignored", with_(secret="x"), {"new_key": KEY}),
            ("missing new_key", without("new_key"), "invalid_request"),
            ("new_key upper case", with_(new_key=KEY.upper()), "invalid_request"),
            ("new_key one short", with_(new_key=KEY[:-1]), "invalid_request"),
            ("body not an object", not_an_object, "invalid_request"),
        )
        self.run_table(protocol.validate_rekey, {"new_key": KEY}, rekey_cases)
        leave_cases = (
            ("valid", lambda body: dict(body), {"chat": "chat-1"}),
            ("an unknown key is ignored", with_(secret="x"), {"chat": "chat-1"}),
            ("missing chat", without("chat"), "invalid_request"),
            ("chat a number", with_(chat=1), "invalid_request"),
            ("body not an object", not_an_object, "invalid_request"),
        )
        self.run_table(protocol.validate_leave, {"chat": "chat-1"}, leave_cases)

    def test_an_unknown_key_never_reaches_the_answer_and_never_leaves_the_body(self):
        body = json.loads(json.dumps(HELLO_BASE))
        body["secret"] = "keep the body whole"
        checked = protocol.validate_hello(body)
        self.assertNotIn("secret", checked)
        self.assertEqual(body["secret"], "keep the body whole")


class BodyTests(unittest.TestCase):
    """The raw bytes of one body: the size limit first, then UTF-8, then one object with unique keys and only
    finite numbers."""

    def test_valid_within_the_limit(self):
        raw = b'{"a": 1}'
        self.assertEqual(protocol.parse_body(raw, len(raw)), {"a": 1})

    def test_the_exact_size_passes_and_one_byte_over_is_too_large(self):
        raw = b'{"chat": "chat-1"}'
        self.assertEqual(protocol.parse_body(raw, len(raw))["chat"], "chat-1")
        with self.assertRaises(Refused) as caught:
            protocol.parse_body(raw, len(raw) - 1)
        self.assertEqual(caught.exception.error, "body_too_large")

    def test_bytes_over_the_limit_are_refused_before_anything_else(self):
        raw = b"\xff" * (protocol.LEAVE_BYTES + 1)  # over the limit and not UTF-8 at all
        with self.assertRaises(Refused) as caught:
            protocol.parse_body(raw, protocol.LEAVE_BYTES)
        self.assertEqual(caught.exception.error, "body_too_large")

    def test_not_bytes(self):
        # A body that is not bytes is over no limit: it is the generic shape error, and only the bytes over a
        # limit are body_too_large.
        with self.assertRaises(Refused) as caught:
            protocol.parse_body('{"a": 1}', 64)
        self.assertEqual(caught.exception.error, "invalid_request")

    def test_shape_failures(self):
        cases = (
            ("not UTF-8", b"\xff\xfe"),
            ("a repeated key", b'{"a": 1, "a": 2}'),
            ("a repeated key below", b'{"a": {"b": 1, "b": 2}}'),
            ("NaN", b'{"a": NaN}'),
            ("Infinity", b'{"a": Infinity}'),
            ("minus Infinity", b'{"a": -Infinity}'),
            ("not an object", b"[1, 2]"),
            ("a string body", b'"x"'),
            ("a number body", b"42"),
            ("null body", b"null"),
            ("broken JSON", b"{"),
            ("a raw control character", b'{"a": "x\x01y"}'),
            # A decimal that overflows a float becomes inf without any callback of its own, so the family
            # refuses it like the literal tokens.
            ("a float over the limit", b'{"a": 1e400}'),
            ("a negative float over the limit", b'{"a": -1e400}'),
            ("a float over the limit below", b'{"a": {"b": 1e400}}'),
        )
        for name, raw in cases:
            with self.subTest(name):
                with self.assertRaises(Refused) as caught:
                    protocol.parse_body(raw, 4096)
                self.assertEqual(caught.exception.error, "invalid_request")

    def test_a_tiny_float_stays_finite_and_passes(self):
        # The far end of the other side: a decimal under the float limit is zero, and zero is finite.
        self.assertEqual(protocol.parse_body(b'{"a": 1e-400}', 64), {"a": 0.0})


class NegotiationTests(unittest.TestCase):
    """The highest supported protocol in the intersection, and the refusal when there is none."""

    def test_one_supported_protocol_today(self):
        self.assertEqual(protocol.SUPPORTED_PROTOCOLS, (1,))

    def test_the_intersection_table(self):
        cases = (((1, 1), 1), ((1, 5), 1), ((1, 2), 1), ((2, 3), None), ((5, 9), None))
        for (low, high), expected in cases:
            with self.subTest(low=low, high=high):
                self.assertEqual(protocol.negotiate(low, high), expected)

    def test_a_mismatch_is_upgrade_required(self):
        self.assertEqual(protocol.agree(1, 2), 1)
        with self.assertRaises(Refused) as caught:
            protocol.agree(2, 3)
        self.assertEqual(caught.exception.error, "upgrade_required")


class FamilyTests(unittest.TestCase):
    """The shape of the family: its five POST routes and their byte limits, its shared limits, its error words."""

    def test_the_routes_and_their_limits(self):
        cases = ((protocol.ENROLL, "/remote/v1/enroll", 4 * 1024),
                 (protocol.HELLO, "/remote/v1/hello", 16 * 1024),
                 (protocol.STATE, "/remote/v1/state", 1024 * 1024),
                 (protocol.REKEY, "/remote/v1/rekey", 4 * 1024),
                 (protocol.LEAVE, "/remote/v1/leave", 4 * 1024))
        self.assertEqual(protocol.ROUTES, tuple(route for route, _, _ in cases))
        for route, path, limit in cases:
            with self.subTest(route=path):
                self.assertTrue(route.startswith(protocol.FAMILY))
                self.assertEqual(route, path)
                self.assertEqual(protocol.BODY_LIMITS[route], limit)

    def test_no_route_beyond_the_five(self):
        for word in ("poll", "result", "command", "member", "image"):
            with self.subTest(word):
                self.assertFalse(any(word in path for path in protocol.ROUTES))

    def test_the_shared_limits(self):
        cases = (("MAX_GRANTS", 8), ("MAX_CHATS_PER_GRANT", 16), ("MAX_SITE_CHATS", 32), ("MAX_EVENTS", 80),
                 ("READ_DEADLINE_SECONDS", 10), ("CONNECTOR_TIMEOUT_SECONDS", 35), ("PRESENCE_SECONDS", 40),
                 ("SNAPSHOT_SECONDS", 1), ("MAX_CONNECTIONS", 32), ("MAX_CONNECTIONS_PER_PEER", 8),
                 ("MAX_CONNECTIONS_PER_HOST", 4), ("AUTH_FAILURES_PER_PEER", 5), ("AUTH_FAILURES_PER_SITE", 30),
                 ("HELLOS_PER_HOST", 6), ("HELLO_WINDOW_SECONDS", 600), ("ENROLL_WINDOW_SECONDS", 600),
                 ("KEY_ROTATION_SECONDS", 30 * 24 * 3600))
        for name, expected in cases:
            with self.subTest(name):
                self.assertEqual(getattr(protocol, name), expected)

    def test_the_error_words(self):
        self.assertEqual(set(protocol.ERRORS), {"invalid_request", "remote_auth_refused", "chat_not_bound",
                                                "unknown_route", "stale_epoch", "chat_limit", "body_too_large",
                                                "upgrade_required", "rate_limited", "console_busy"})
        self.assertIn(protocol.SHAPE_ERROR, protocol.ERRORS)
        self.assertEqual(protocol.RETRY_AFTER, "retry_after")

    def test_a_refusal_carries_only_its_word_and_may_wait(self):
        refusal = Refused("rate_limited", 30)
        self.assertEqual(refusal.error, "rate_limited")
        self.assertEqual(refusal.retry_after, 30)
        self.assertEqual(str(refusal), "rate_limited")
        with self.assertRaises(ValueError):
            Refused("not_a_word")


class ProjectionTests(unittest.TestCase):
    """The view-only projection: what it keeps, the 80-event limit, the sanitized text, and every control
    surface it strips."""

    def test_the_whole_snapshot(self):
        self.assertEqual(protocol.project_snapshot(SNAPSHOT), PROJECTED)

    def test_no_private_identifier_beyond_the_event_ids(self):
        shown = json.dumps(protocol.project_snapshot(SNAPSHOT))
        for word in ("secret", "ap-1", "gen-1", "m-1", "call-1", "/secret/file.py", "secret-model"):
            with self.subTest(word):
                self.assertNotIn(word, shown)

    def test_the_event_limit_keeps_the_most_recent(self):
        events = [{"id": f"event-{n}", "kind": "message", "role": "agent", "text": "x"} for n in range(90)]
        shown = protocol.project_snapshot({"status": "idle", "events": events})
        self.assertEqual(len(shown["events"]), protocol.MAX_EVENTS)
        self.assertEqual(shown["events"][0]["id"], "event-10")
        self.assertEqual(shown["events"][-1]["id"], "event-89")

    def test_the_text_is_sanitized_and_bounded(self):
        event = {"id": "event-1", "kind": "message", "role": "agent", "text": "ok\x07 " + "a" * 20000}
        shown = protocol.project_event(event)
        self.assertLessEqual(len(shown["text"]), protocol.MAX_TEXT)
        self.assertNotIn("\x07", shown["text"])
        self.assertTrue(all(char.isprintable() for char in shown["text"]))

    def test_wrong_type_in_a_supported_snapshot_field_refuses(self):
        base = PROJECTED["events"][0]
        for event in (None, {}, dict(base, timestamp=True), dict(base, direction="sideways"),
                      dict(base, tool_result=1), dict(base, id=""), dict(base, text=[])):
            with self.subTest(event=event), self.assertRaisesRegex(Refused, "invalid_request"):
                protocol.project_snapshot(dict(PROJECTED, events=[event]))
        with self.assertRaisesRegex(Refused, "invalid_request"):
            protocol.project_snapshot(dict(PROJECTED, events=[base, base]))

    def test_the_status_and_phase_stay_for_view_only(self):
        shown = protocol.project_snapshot({"status": "busy\x07", "phase": "idle", "events": []})
        self.assertEqual(shown["status"], "busy")
        self.assertEqual(shown["phase"], "idle")
        self.assertIsNone(protocol.project_snapshot({"status": "idle", "events": []})["phase"])

    def test_the_state_validator_projects_the_snapshot_it_carries(self):
        body = {"chat": "chat-1", "epoch": EPOCH, "n": 0, "owner_alive": True, "snapshot": SNAPSHOT}
        self.assertEqual(protocol.validate_state(body)["snapshot"], PROJECTED)


class ModuleTests(unittest.TestCase):
    """The one lookup of the family: approved names only, an absent module is not built, a broken one is not
    hidden."""

    def test_an_approved_module(self):
        self.assertIs(remote.module("protocol"), protocol)
        self.assertIs(remote.module("interfaces"), interfaces)

    def test_an_unapproved_name(self):
        for name in ("", "server", "os", "../protocol", 1, None):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    remote.module(name)

    def test_an_absent_module_is_not_built(self):
        with patch.object(remote, "MODULES", remote.MODULES + ("later",)):
            with self.assertRaises(remote.NotBuilt):
                remote.module("later")

    def test_a_broken_import_is_not_hidden(self):
        broken = ModuleNotFoundError("no such thing", name="parlor_room.remote.something")
        with patch.object(remote, "import_module", side_effect=broken):
            with self.assertRaises(ModuleNotFoundError):
                remote.module("protocol")
        boom = RuntimeError("broken")
        with patch.object(remote, "import_module", side_effect=boom):
            with self.assertRaises(RuntimeError):
                remote.module("protocol")


class SeamTests(unittest.TestCase):
    def test_host_identity_and_revision_select_the_fixture(self):
        store = FakeHostStore(grants=(GRANT,), bindings=(BINDING,), credentials={(HOST, KEY): AUTH})
        self.assertIs(store.grant(HOST), GRANT)
        self.assertIs(store.authenticate(HOST, KEY), AUTH)
        self.assertIsNone(store.authenticate("h000000000002", KEY))
        self.assertIs(store.binding(BINDING.id), BINDING)
        self.assertEqual(store.bindings(), (BINDING,))

        hub = FakeHub()
        hub.contacts[(HOST, 1)] = CONTACT
        hub.states[BINDING] = PROJECTED
        self.assertEqual(hub.newest(BINDING), PROJECTED)
        self.assertIs(hub.contact(HOST, 1), CONTACT)
        self.assertEqual(hub.contact(HOST, 2).state, "never_connected")
