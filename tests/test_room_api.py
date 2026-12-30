"""The operator's room routes over a real server, a real store and a real rate counter in a temporary folder.

The other room modules are the fakes of tests/room_fakes.py. All rooms, members and messages are invented, and no
test opens a member socket or a wake endpoint.
"""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from parlor_room import audit, room, server
from parlor_room.room import api, fanout, members, pipeline, rate, store
from parlor_room.room.pipeline import Message, Refusal
from parlor_room.routes import Device, Request, Stream
from parlor_room.sessions import Settings
from parlor_room.site_config import RoomExchange

from room_fakes import NOW, FakeRoom
from v03_fakes import FakeAccess

ORIGIN = "http://parlor-room.test"
FIXTURE = json.loads((Path(__file__).resolve().parent / "fixtures" / "room_snapshot.json").read_text("utf-8"))
# Every key of a snapshot, written out and not read from the fixture: a key too many or too few in the fixture
# cannot loosen the check of what the server sends.
KEYS = {"room_generation", "room", "messages", "earlier", "allowance", "automation", "policy", "mute", "members",
        "images", "removed", "offers", "called", "people"}
IMAGE = "5f" * 16
RECORD = {"image_id": IMAGE, "type": "image/png", "bytes": 48213, "width": 1280, "height": 720}
UNKNOWN_ROOM = (404, {"error": "unknown_room", "retry_after": None})


class RealStore:
    """The real store, with what the fakes need: the open transaction of this thread, and its list of changes to
    take back on a rollback."""

    def __init__(self):
        self.local = threading.local()

    def __getattr__(self, name):
        return getattr(store, name)

    @property
    def open(self):
        return getattr(self.local, "tx", None)

    @contextlib.contextmanager
    def transaction(self, room_id):
        with store.transaction(room_id) as tx:
            self.local.tx, tx.undo = tx, []
            try:
                yield tx
            except BaseException:
                for undo in reversed(tx.undo):
                    undo()
                raise
            finally:
                self.local.tx = None


class ApiCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.gates = FakeRoom()
        self.gates.store, self.gates.rate = RealStore(), rate
        self.now = NOW
        for owner, name, value in (
                (room, "WINDOWS", False),(store, "CLOCK", lambda: self.now),
                (members, "roster", lambda tx: tx.room.members), (audit, "_STRICT_FIELDS", True),
                (pipeline, "real_gates", lambda: self.gates), (server, "STREAM_POLL_SECONDS", 0.01)):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        self.settings = Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"),
            "sessions": [{"id": "claude-a", "provider": "claude", "label": "Claude desk",
                          "transcript": "/nonexistent/claude-a.jsonl", "owner_uid": 4242}],
            "rooms": [{"id": "desk", "label": "Desk", "links": FIXTURE["room"]["links"],
                       "database": str(self.folder / "rooms" / "desk.sqlite3"),
                       "member_socket": str(self.folder / "desk.sock"),
                       "members": [
                           {"session": "claude-a", "handle": "claude-a", "token_sha256": "ab" * 32,
                            "profile": {"name": "Reviewer", "look": "teal"}},
                           {"runner": {"id": "planner-b", "label": "Planner", "provider": "codex", "uid": 4243},
                            "handle": "planner-b", "wake_socket": "/nonexistent/runner.sock",
                            "token_sha256": "cd" * 32}]}]})
        self.gates.members.records = self.settings.room.members
        self.access = self.settings.access
        self.token = self.access.redeem(self.access.issue())
        # The audit records of the writes go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = server.Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def use_accounts(self):
        self.access = self.settings.access = FakeAccess([
            {"id": name.lower(), "label": name, "role": role, "enabled": True, "mail": [], "revision": 1}
            for name, role in (("Kite", "owner"), ("Moss", "operator"), ("Pebble", "viewer"))])

    def as_person(self, account):
        return patch.object(self, "token", self.access.sign_in(account))

    def open(self, method, path, data=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Origin": ORIGIN, "Cookie": f"parlor_room_operator={self.token}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, None if data is None else json.dumps(data), headers)
        response = connection.getresponse()
        # The response of a stream outlives its connection object.
        self.addCleanup(response.close)
        return response

    def call(self, method, path, data=None):
        response = self.open(method, path, data)
        return response.status, json.loads(response.read())

    def send(self, number=1, text="Hello.", **fields):
        return self.call("POST", "/api/room/send",
                         {"room": "desk", "text": text, "client_msg_id": f"{number:032x}", **fields})

    def append(self, count=1, first=1, body="Reviewed."):
        """Write messages of an agent straight into the store."""
        with store.transaction("desk") as tx:
            return [store.append(tx, Message("claude-a", "agent", f"{number:032x}", body))
                    for number in range(first, first + count)]

    def stored(self):
        with store.transaction("desk") as tx:
            return store.latest(tx, 1000)

    def snapshot(self):
        return json.loads(api.snapshot(self.gates, "desk"))

    def next_snapshot(self, response):
        """The data of the next snapshot event of an open stream."""
        while line := response.readline():
            if line == b"event: snapshot\n":
                return json.loads(response.readline().removeprefix(b"data: "))
        self.fail("the stream ended")

    def give_summaries(self):
        """Every fake answers with its part of the fixture."""
        for key, module in (("policy", "policy"), ("mute", "mutes"), ("members", "members"),
                            ("images", "images")):
            getattr(self.gates, module).summary = lambda tx, key=key: FIXTURE[key]
        self.gates.wake.summary = lambda tx: {key: FIXTURE[key] for key in ("allowance", "automation")}


class RouteTests(ApiCase):
    def test_the_module_has_four_routes(self):
        self.assertEqual({key: route.action for key, route in api.ROUTES.items()}, {
            ("GET", "/api/room/events"): None, ("GET", "/api/room/history"): None,
            ("POST", "/api/room/send"): "room_send", ("GET", "/api/room/summary"): None})

    def test_an_unknown_room_is_404_on_every_route(self):
        for path in ("events", "history", "summary"):
            for query in ("", "?room=", "?room=attic", "?room=attic&before=5"):
                with self.subTest(path=path, query=query):
                    self.assertEqual(self.call("GET", f"/api/room/{path}{query}"), UNKNOWN_ROOM)
        for room_id in ("attic", "", None, 7, ["desk"], {"id": "desk"}):
            with self.subTest(room_id=room_id):
                self.assertEqual(self.send(room=room_id), UNKNOWN_ROOM)
        self.assertEqual(self.gates.calls, [])
        self.assertFalse((self.folder / "rooms").exists())
        self.assertNotIn("attic", self.log.getvalue())

    def test_a_site_without_a_room_answers_404(self):
        self.settings.rooms = ()
        self.assertEqual(self.call("GET", "/api/room/summary?room=desk"), UNKNOWN_ROOM)
        self.assertEqual(self.send(), UNKNOWN_ROOM)

    def test_a_database_that_cannot_be_used_is_503_on_every_route(self):
        self.append()
        (self.folder / "rooms" / "desk.sqlite3").chmod(0o644)
        refused = (503, {"error": "policy_unavailable", "retry_after": None})
        for path in ("events?room=desk", "history?room=desk&before=5", "summary?room=desk"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", f"/api/room/{path}"), refused)
        self.assertEqual(self.send(), refused)


class AccountTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.use_accounts()

    def test_each_person_has_one_post_budget_and_their_own_message_ids(self):
        for account, numbers, expected in (("moss", range(1, 6), 200), ("moss", [6], 429), ("kite", [1], 200)):
            with self.subTest(account=account, expected=expected), self.as_person(account):
                for number in numbers:
                    self.assertEqual(self.send(number, sender_id="pebble")[0], expected)
                record = json.loads(self.log.getvalue().splitlines()[-1])
                self.assertEqual((record["actor_id"], record["member_id"]), (account, "operator"))
        self.assertEqual([(row["sender_id"], row["sender_role"]) for row in self.stored()],
                         [("moss", "operator")] * 5 + [("kite", "operator")])

    def test_only_the_human_authors_of_each_page_are_named(self):
        with self.as_person("moss"):
            self.assertEqual(self.send()[0], 200)
        with store.transaction("desk") as tx:
            store.append(tx, Message("rivet", "operator", f"{2:032x}", "Hello."))
            store.append(tx, Message("pebble", "agent", f"{3:032x}", "Hello."))
        with self.as_person("kite"):
            self.assertEqual(self.send()[0], 200)
        with self.as_person("pebble"):
            response = self.open("GET", "/api/room/events?room=desk")
            self.assertEqual(self.next_snapshot(response)["people"], {"moss": "Moss", "kite": "Kite"})
            page = self.call("GET", "/api/room/history?room=desk&before=4")[1]
            self.assertEqual(page["people"], {"moss": "Moss"})

    def test_only_a_shared_room_has_the_key_of_the_persons(self):
        with store.transaction("desk") as tx:
            store.append(tx, Message("moss", "operator", f"{1:032x}", "Hello."))
        block = RoomExchange("north", "shared", str(self.folder / "pair"), str(self.folder / "carrier.sock"), 4250,
                             "North desk")
        self.gates.exchange_snapshot = lambda tx: {"state": "invited"}
        for shared in (False, True):
            if shared:
                store.configure((replace(self.settings.room, kind="shared", exchange=block),))
            for role in ("owner", "viewer"):
                with self.subTest(shared=shared, role=role):
                    shown = json.loads(api.snapshot(self.gates, "desk", role, self.access))
                    self.assertEqual("persons" in shown, shared)
                    self.assertEqual(shown["people"], {"moss": "Moss"})

    def test_stream_fields_and_offers_by_role(self):
        self.give_summaries()
        viewer = {"room_generation", "room", "messages", "earlier", "images", "members", "removed",
                  "policy", "mute", "offers", "people"}
        for account, keys, words in (("kite", KEYS, ["nudge", "mute", "remove", "add"]),
                                     ("moss", KEYS, ["nudge"]), ("pebble", viewer, [])):
            with self.subTest(account=account), self.as_person(account):
                response = self.open("GET", "/api/room/events?room=desk")
                snapshot = self.next_snapshot(response)
                self.assertEqual(set(snapshot), keys)
                self.assertEqual(snapshot["offers"], words)
                response.close()

    def test_losing_write_access_ends_the_stream_and_refuses_repeats_and_new_posts(self):
        with self.as_person("moss"):
            self.assertEqual(self.send()[0], 200)
            response = self.open("GET", "/api/room/events?room=desk")
            self.next_snapshot(response)
            self.access.change(lambda record: record["accounts"][1].update(role="viewer"))
            self.append()
            self.assertNotIn(b"event: snapshot", response.read())
            self.gates.fanout.mentioned = ["planner-b"]
            for number, body in ((1, "Hello."), (2, "@planner-b Hello.")):
                self.assertEqual(self.send(number, body)[0], 403)
            self.assertEqual(self.gates.triggers.states, {})
            self.assertEqual(self.gates.wake.considered, [("desk", 1)])

    def test_a_member_reads_only_the_operator_identity(self):
        self.gates.fanout = fanout
        with self.as_person("moss"):
            self.assertEqual(self.send()[0], 200)
        with store.transaction("desk") as tx:
            feed = fanout.feed(tx, "planner-b", None, 10)
        self.assertEqual(feed["items"][0]["from"], "operator")
        self.assertNotIn("moss", json.dumps(feed).lower())


class SnapshotTests(ApiCase):
    def test_recent_calls_follow_the_stored_operator_mentions(self):
        records = [replace(self.settings.room.members[0], member_id=name, handle=name)
                   for name in ("rivet", "moss", "kite", "scout", "pebble", "juniper")]
        cases = [
            ("operator", "message", "@pebble", ["pebble"]),
            ("operator", "message", "@rivet", ["rivet", "pebble"]),
            ("operator", "message", "@moss", ["moss", "rivet", "pebble"]),
            ("operator", "message", "@rivet @scout", ["rivet", "scout", "moss", "pebble"]),
            ("operator", "message", "@everyone", ["rivet", "scout", "moss", "pebble"]),
            ("operator", "message", "`@kite`", ["rivet", "scout", "moss", "pebble"]),
            ("juniper", "message", "@moss", ["rivet", "scout", "moss", "pebble"]),
            ("operator", "note", "For Kite", ["rivet", "scout", "moss", "pebble"]),
        ]
        with patch.object(members, "roster", lambda tx: records):
            for number, (sender, kind, body, expected) in enumerate(cases, 1):
                with self.subTest(body=body):
                    with store.transaction("desk") as tx:
                        role = "operator" if sender == "operator" else "agent"
                        store.append(tx, Message(sender, role, f"{number:032x}", body, kind=kind,
                                                 to="kite" if kind == "note" else None))
                    self.assertEqual(self.snapshot()["called"], expected)

            records.remove(next(member for member in records if member.member_id == "scout"))
            self.gates.members.out = [{"id": "scout"}]
            with store.transaction("desk") as tx:
                for number in range(9, 203):
                    store.append(tx, Message("operator", "operator", f"{number:032x}", "Hello."))
            self.assertEqual(self.snapshot()["called"], ["rivet", "scout", "moss", "pebble"])
            with store.transaction("desk") as tx:
                store.append(tx, Message("operator", "operator", f"{203:032x}", "Hello."))
            self.assertEqual(self.snapshot()["called"], ["rivet", "scout", "moss"])

    def test_the_removed_members_and_the_offers_have_the_form_of_the_fixture(self):
        self.gates.members.out = FIXTURE["removed"]
        snapshot = self.snapshot()
        self.assertEqual((snapshot["removed"], snapshot["offers"]), (FIXTURE["removed"], FIXTURE["offers"]))

    def test_the_snapshot_has_exactly_its_keys(self):
        self.append()
        self.assertEqual(set(self.snapshot()), KEYS)
        self.give_summaries()
        self.assertEqual(set(self.snapshot()), KEYS)

    def test_the_none_of_a_stub_is_the_empty_value_of_its_type(self):
        snapshot = self.snapshot()
        for key in ("allowance","automation", "policy", "mute", "members", "images"):
            with self.subTest(key=key):
                self.assertEqual(snapshot[key], type(FIXTURE[key])())
        self.assertNotIn("turn", snapshot)
        self.assertEqual((snapshot["messages"], snapshot["earlier"]), ([], None))

    def test_each_key_comes_from_the_summary_of_its_module(self):
        self.give_summaries()
        snapshot = self.snapshot()
        for key in ("allowance","automation", "policy", "mute", "members", "images"):
            with self.subTest(key=key):
                self.assertEqual(snapshot[key], FIXTURE[key])
        self.assertEqual(snapshot["members"][0]["profile"], {"name": "Reviewer", "look": "teal"})

    def test_the_room_key_comes_from_the_configuration(self):
        self.assertEqual(self.snapshot()["room"], FIXTURE["room"])

    def test_a_message_keeps_its_reference(self):
        with store.transaction("desk") as tx:
            store.append(tx, Message("claude-a", "agent", "c2" * 16, "Reviewed.", ref_kind="mail", ref_id="t-4821a"))
        self.assertEqual(self.snapshot()["messages"][0]["ref"], {"kind": "mail", "id": "t-4821a"})


class StreamTests(ApiCase):
    def test_a_sent_message_arrives_with_its_client_msg_id(self):
        response = self.open("GET", "/api/room/events?room=desk")
        self.assertEqual((response.status, response.getheader("Content-Type")),
                         (200, "text/event-stream; charset=utf-8"))
        self.assertEqual(self.next_snapshot(response)["messages"], [])
        self.assertEqual(self.send(7, "@claude-a please review the plan")[0], 200)
        message = self.next_snapshot(response)["messages"][0]
        self.assertEqual((message["client_msg_id"], message["standing"], message["mentions"], message["role"]),
                         (f"{7:032x}", "local", ["claude-a"], "user"))

    def test_the_stream_stops_when_the_device_is_revoked(self):
        response = self.open("GET", "/api/room/events?room=desk")
        self.next_snapshot(response)
        self.access.rotate()
        self.append(body="Written after the revocation.")
        # The read ends only when the server closes the stream, long before its rotation.
        rest = response.read()
        self.assertNotIn(b"Written after the revocation.", rest)
        self.assertNotIn(b"event: rotate", rest)

    def test_the_stream_ends_when_the_room_cannot_be_read_any_more(self):
        request = Request(self.settings, {"room": ["desk"]}, None, Device(self.access, self.token))
        stream = api.events(request)
        self.assertIsInstance(stream, Stream)
        self.assertEqual(set(json.loads(next(stream.snapshots))), KEYS)
        store.configure(())
        self.assertIsNone(next(stream.snapshots, None))


class BusyTests(ApiCase):
    """`running` of the members in the snapshot and on the stream, with the real sessions of the server."""

    def setUp(self):
        super().setUp()
        self.gates.members.summary = members.summary
        self.enterContext(patch.object(members.Site, "settings", self.settings))
        self.session = self.settings.sessions["claude-a"]
        self.phase = "idle"
        self.enterContext(patch.object(self.session.adapter, "snapshot", self.provider))

    def provider(self):
        return {"events": [], "pending": [], "status": "Ready", "send": False, "generation": None,
                "delivery": None, "phase": self.phase}

    def turn(self, phase):
        """The provider changes its phase and the chat list reads the session."""
        self.phase, self.session.refreshed = phase, 0
        self.session.summary()

    def call_runner(self):
        with store.transaction("desk") as tx:
            tx.execute("INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source,"
                       ' root_seq, "round", state, opened_at, expires_at, life, wake_due)'
                       " VALUES ('t1', 'planner-b', 1, 'operator', 'mention', 1, 0, 'open', ?, ?, 3600, 1)",
                       (NOW, NOW + 3600))
            tx.execute("INSERT INTO wake_state (trigger_id, state, member_id, trigger_seq, at)"
                       " VALUES ('t1', 'sent', 'planner-b', 1, ?)", (NOW,))

    @staticmethod
    def running(snapshot):
        return [member["running"] for member in snapshot["members"]]

    def next_event(self, response):
        """The name and the data of the next event of an open stream."""
        while line := response.readline():
            if line.startswith(b"event: "):
                return line[7:].strip().decode(), json.loads(response.readline().removeprefix(b"data: "))
        self.fail("the stream ended")

    def test_a_member_runs_during_its_turn_and_names_its_chat(self):
        self.assertEqual(self.running(self.snapshot()), [False, False])
        self.turn("busy")
        self.assertEqual(self.running(self.snapshot()), [True, False])
        self.turn("idle")
        self.assertEqual(self.running(self.snapshot()), [False, False])
        listed = {row["id"] for row in self.call("GET", "/api/sessions")[1]["sessions"]}
        chats = [member["session"] for member in self.snapshot()["members"]]
        self.assertEqual(chats, ["claude-a", None])
        self.assertIn(chats[0], listed)

    def test_a_provider_that_hangs_delays_no_snapshot_and_is_not_busy(self):
        self.turn("busy")
        entered, release = threading.Event(), threading.Event()

        def hang():
            entered.set()
            release.wait(10)
            return self.provider()

        with patch.object(self.session.adapter, "snapshot", hang):
            self.session.refreshed = 0
            reader = threading.Thread(target=self.session.snapshot, daemon=True)
            reader.start()
            self.addCleanup(reader.join, 5)
            self.addCleanup(release.set)
            self.assertTrue(entered.wait(5))
            # The read holds the lock of the session. The word it had is now older than ten seconds.
            self.session.last_working = (True, time.monotonic() - 10.5)
            started = time.monotonic()
            self.assertEqual(self.running(self.snapshot()), [False, False])
            self.assertLess(time.monotonic() - started, 2)
            self.assertTrue(reader.is_alive())

    def test_two_changes_between_two_looks_are_one_snapshot(self):
        # The stream looks once a second; a shorter time keeps the test short.
        self.enterContext(patch.object(server, "STREAM_POLL_SECONDS", 0.5))
        response = self.open("GET", "/api/room/events?room=desk")
        name, data = self.next_event(response)
        self.assertEqual((name, self.running(data)), ("snapshot", [False, False]))
        # Just after a look, so both changes come before the next one.
        self.assertEqual(self.next_event(response)[0], "heartbeat")
        self.turn("busy")
        self.call_runner()
        name, data = self.next_event(response)
        self.assertEqual((name, self.running(data)), ("snapshot", [True, True]))
        self.assertEqual(self.next_event(response)[0], "heartbeat")


class HistoryTests(ApiCase):
    def history(self, before):
        return self.call("GET", f"/api/room/history?room=desk&before={before}")

    def test_the_pages_join_the_snapshot_without_a_hole(self):
        self.append(200)
        snapshot = self.snapshot()
        seqs, earlier = [message["seq"] for message in snapshot["messages"]], snapshot["earlier"]
        pages = 0
        while earlier is not None:
            status, page = self.history(earlier)
            self.assertEqual((status, set(page)), (200, {"messages", "earlier", "images", "people"}))
            seqs = [message["seq"] for message in page["messages"]] + seqs
            earlier = page["earlier"]
            pages += 1
        self.assertEqual((pages, seqs), (2, list(range(1, 201))))

    def test_a_page_has_the_message_form_of_the_snapshot(self):
        self.append(3)
        self.assertEqual(self.history(3)[1]["messages"], self.snapshot()["messages"][:2])

    def test_a_page_holds_the_images_of_its_messages_only(self):
        first, second, third = self.append(3)
        self.gates.images.described = {first.seq: {**RECORD, "sha256": "ab" * 32}, second.seq: {"removed": True}}
        page = self.history(third.seq)[1]
        self.assertEqual(page["images"], {first.msg_id: RECORD, second.msg_id: {"removed": True}})
        self.assertIn(("images.describe", ([first.seq, second.seq],)), self.gates.log)

    def test_a_page_before_the_oldest_message_is_empty(self):
        self.append()
        self.assertEqual(self.history(1), (200, {"messages": [], "earlier": None, "images": {}, "people": {}}))

    def test_a_cursor_that_is_no_number_is_refused(self):
        for before in ("", "-1", "1e3", "1.5", "%D9%A3", "5%0A", "9" * 19):
            with self.subTest(before=before):
                self.assertEqual(self.history(before), (422, {"error": "invalid_cursor", "retry_after": None}))
        self.assertEqual(self.call("GET", "/api/room/history?room=desk")[0], 422)


class SendTests(ApiCase):
    def record(self):
        return json.loads(self.log.getvalue().splitlines()[-1])

    def assert_refused(self, code, error, answer, retry_after=None):
        self.assertEqual(answer, (code, {"error": error, "retry_after": retry_after}))

    def test_a_post_is_stored_and_answered_with_its_seq(self):
        status, answer = self.send(1, "@claude-a please review the plan")
        row, = self.stored()
        self.assertEqual((status, answer), (200, {"ok": True, "seq": 1, "id": row["msg_id"],
                                                  "client_msg_id": f"{1:032x}"}))
        person = self.access.principal(self.token)
        self.assertEqual((row["sender_id"], row["sender_role"], row["body"]),
                         (person.account_id, "operator", "@claude-a please review the plan"))
        record = self.record()
        self.assertEqual({key: record[key] for key in record if key != "time"}, {
            "action": "room_send", "result": "accepted", "room_id": "desk", "member_id": "operator",
            "correlation_id": row["msg_id"], "actor_id": person.account_id, "device_id": person.device_id})

    def test_no_field_of_the_request_sets_the_sender_or_the_standing(self):
        self.send(standing="shared", sender_id="claude-a", sender_role="agent", kind="notice", trigger_id="t" * 32)
        row, = self.stored()
        self.assertEqual((row["standing"], row["sender_id"], row["sender_role"], row["kind"], row["trigger_id"]),
                         ("local", self.access.principal(self.token).account_id, "operator", "message", None))

    def test_a_repeat_gets_the_first_answer_and_stores_nothing(self):
        first = self.send()
        self.assertEqual(self.send(), first)
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual(self.gates.wake.considered, [("desk", 1)])

    def test_a_repeated_id_with_another_text_is_refused(self):
        self.send()
        self.assert_refused(409, "trigger_consumed", self.send(text="Another text."))
        self.assertEqual([row["body"] for row in self.stored()], ["Hello."])

    def test_the_sixth_post_in_a_minute_is_429_with_the_wait(self):
        for number in range(1, 6):
            self.assertEqual(self.send(number)[0], 200)
        self.now += 20
        self.assert_refused(429, "rate_limited", self.send(6), retry_after=40)
        self.assertEqual(len(self.stored()), 5)
        record = self.record()
        self.assertEqual((record["action"], record["code"], record["room_id"]), ("room_send", "rate_limited", "desk"))
        # A repeat of a stored post is not a new one.
        self.assertEqual(self.send(5)[0], 200)
        self.now += 40
        self.assertEqual(self.send(6)[0], 200)

    def test_a_post_waits_on_no_wake(self):
        self.gates.wake.refuse["consider"] = OSError("invented")
        self.assertEqual(self.send(text="@claude-a please review the plan")[0], 200)
        self.assertEqual(len(self.stored()), 1)
        # The controller gets a signal; the route itself asks no endpoint.
        self.assertIn("wake.consider", self.gates.calls)
        self.assertNotIn("wake.ask", self.gates.calls)

    def test_a_malformed_post_is_refused_and_not_charged(self):
        for fields in ({"text": None}, {"text": ["Hello."]}, {"text": " \n"}, {"text": "\x00"}, {"text": "\ud800"},
                       {"text": "x" * 8001}, {"client_msg_id": None}, {"client_msg_id": 7},
                       {"client_msg_id": ["c1" * 16]}, {"client_msg_id": "C1" * 16},
                       {"client_msg_id": "c1" * 16 + "\n"}, {"client_msg_id": "c1"}):
            with self.subTest(fields=fields):
                self.assert_refused(422, "invalid_message", self.send(**fields))
        self.assertEqual(self.stored(), [])
        for number in range(1, 6):
            self.assertEqual(self.send(number)[0], 200)

    def test_an_image_goes_to_the_pipeline(self):
        self.assertEqual(self.send(image=IMAGE)[0], 200)
        self.assertEqual(self.gates.images.attached, [(IMAGE, 1, self.access.principal(self.token).account_id)])
        # A null image is no image.
        self.assertEqual(self.send(2, image=None)[0], 200)
        self.assertEqual(len(self.gates.images.attached), 1)

    def test_a_refused_image_stores_nothing(self):
        for image in ("", 7, [IMAGE], "../desk.sqlite3"):
            with self.subTest(image=image):
                self.assert_refused(422, "invalid_image", self.send(image=image))
        self.assertNotIn("images.attach", self.gates.calls)
        self.gates.images.refuse["attach"] = Refusal(422, "invalid_image")
        self.assert_refused(422, "invalid_image", self.send(image=IMAGE))
        self.assertEqual(self.stored(), [])

    def test_a_device_revoked_while_its_post_waits_stores_nothing(self):
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.send(), (401, {"error": "Open a one-time Parlor Room link"}))
        self.assertEqual(self.stored(), [])


class SummaryTests(ApiCase):
    def summary(self):
        status, answer = self.call("GET", "/api/room/summary?room=desk")
        self.assertEqual(status, 200)
        return answer

    def test_the_row_of_an_empty_room(self):
        self.assertEqual(self.summary(), {"room_generation": self.snapshot()["room_generation"], "last_seq": 0,
                                          "last_note": 0, "last_at": None, "member_count": 2, "paused": False})

    def test_the_time_is_the_one_of_the_newest_message_and_no_other_line_moves_it(self):
        lines = (("note", None), ("message", NOW + 60), ("note", NOW + 60), ("notice", NOW + 60), ("message", NOW + 240))
        for number, (kind, last_at) in enumerate(lines):
            with self.subTest(number=number, kind=kind):
                self.now = NOW + 60 * number
                with store.transaction("desk") as tx:
                    store.append(tx, Message("claude-a", "agent", f"{number + 1:032x}", f"Line {number}.", kind=kind))
                self.assertEqual(self.summary()["last_at"], last_at)

    def test_a_removed_member_is_not_counted(self):
        self.gates.members.records = self.settings.room.members[:1]
        self.assertEqual(self.summary()["member_count"], 1)

    def test_the_last_seq_is_the_newest_message(self):
        self.append(90)
        self.assertEqual(self.summary()["last_seq"], 90)

    def test_paused_is_that_of_the_room(self):
        self.give_summaries()
        self.assertIs(self.summary()["paused"], False)
        self.gates.policy.summary = lambda tx: {**FIXTURE["policy"], "paused": True}
        self.assertIs(self.summary()["paused"], True)


if __name__ == "__main__":
    unittest.main()
