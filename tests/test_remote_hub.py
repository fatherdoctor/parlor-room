"""The snapshot-only hub: one epoch and one contact per host revision, the held `n` of a stale repeat, the
one-per-second update bound, the contested host, the drops and the isolation of two bindings. One table per
promise, with the like cases together.

The clocks are simulated: the hub takes the monotonic and wall callables, and the tests move them by hand, so
freshness, the hello window and the drift limit are exact. No test holds a socket, a queue or a poll.
"""

import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.remote import hub as hub_module
from parlor_room.remote import protocol
from parlor_room.remote.hosts import Hosts
from parlor_room.remote.hub import CONNECTED, NEVER, STALE, Hub
from parlor_room.remote.interfaces import Auth, Binding, Contact, Grant
from parlor_room.remote.protocol import Refused


HOST = "h000000000001"
HOST2 = "h000000000002"
AUTH = Auth(HOST, 1, "a" * 64)
AUTH2 = Auth(HOST2, 1, "b" * 64)
EPOCH_A = "a" * 32
EPOCH_B = "b" * 32
EPOCH_C = "c" * 32
RELEASE = "0.3.0-beta.1"
NOW = 1_700_000_000
BINDING = Binding("chat-1", HOST, 1, "claude", "Lab", NOW)
OTHER = Binding("chat-1", HOST2, 1, "claude", "Lab", NOW)  # the same chat ID on another host
SNAPSHOT = {"status": "idle", "phase": None, "send": False, "pending": [], "delivery": None,
            "events": [{"id": "event-1", "kind": "message", "role": "agent", "text": "hello"}]}


class Clock:
    """The simulated monotonic and wall clocks. `advance` moves the monotonic one, which is the only clock
    freshness reads; the wall clock is the displayed integer the tests move by hand when they need to."""

    def __init__(self, mono=1000.0, wall=NOW):
        self.mono_value = mono
        self.wall_value = wall

    def mono(self):
        return self.mono_value

    def wall(self):
        return int(self.wall_value)

    def advance(self, seconds):
        self.mono_value += seconds


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.hub = Hub(mono=self.clock.mono, wall=self.clock.wall)

    def hello(self, auth=AUTH, epoch=EPOCH_A, now=None, release=RELEASE):
        return self.hub.hello(auth, epoch, self.clock.wall_value if now is None else now, release)


class ContactTests(Base):
    """The contact: never before a hello, connected inside the presence window on the monotonic clock, stale
    after it, the wall time only displayed, and the drift shown over 120 seconds."""

    def test_never_connected(self):
        contact = self.hub.contact(HOST, 1)
        self.assertEqual(contact, Contact(NEVER))
        self.assertEqual((contact.last_contact, contact.release, contact.clock_differs), (None, None, None))

    def test_a_hello_sets_the_contact(self):
        shown = self.hello(now=NOW)
        self.assertEqual(shown.state, CONNECTED)
        self.assertEqual(shown.last_contact, NOW)
        self.assertEqual(shown.release, RELEASE)
        self.assertIsNone(shown.clock_differs)
        self.assertEqual(self.hub.contact(HOST, 1), shown)

    def test_freshness_is_monotonic_and_wall_time_is_display_only(self):
        self.hello()
        self.clock.advance(protocol.PRESENCE_SECONDS)  # exactly forty seconds: still fresh
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)
        self.clock.advance(0.1)
        self.assertEqual(self.hub.contact(HOST, 1).state, STALE)
        # The wall clock racing ahead of the monotonic one changes nothing about freshness.
        self.hello()
        self.clock.wall_value += 10_000
        self.clock.advance(1)
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_the_drift_is_shown_over_120_seconds(self):
        self.assertIsNone(self.hello(now=NOW + 120).clock_differs)  # exactly the limit: shown as none
        self.assertIsNone(self.hello(now=NOW - 120).clock_differs)
        self.assertEqual(self.hello(now=NOW + 121).clock_differs, 121)
        self.assertEqual(self.hello(now=NOW - 300).clock_differs, -300)

    def test_the_hello_shape(self):
        cases = (("epoch short", dict(epoch=EPOCH_A[:-1])),
                 ("epoch upper", dict(epoch=EPOCH_A.upper())),
                 ("epoch a number", dict(epoch=3)),
                 ("now a bool", dict(now=True)),
                 ("now negative", dict(now=-1)),
                 ("now over the limit", dict(now=protocol.MAX_UNIX + 1)),
                 ("release empty", dict(release="")),
                 ("release a control", dict(release="r\x00")),
                 ("release over the limit", dict(release="r" * 65)))
        for name, fields in cases:
            with self.subTest(name), self.assertRaises(Refused) as raised:
                self.hub.hello(AUTH, fields.pop("epoch", EPOCH_A), fields.pop("now", self.clock.wall_value),
                               fields.pop("release", RELEASE))
            self.assertEqual(raised.exception.error, "invalid_request")


class EpochTests(Base):
    """One epoch per host revision: a new epoch clears the earlier views of that revision, the same epoch is
    a heartbeat, and revisions never share an epoch or a view."""

    def test_a_new_epoch_clears_the_earlier_views(self):
        self.hello(epoch=EPOCH_A)
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.hello(epoch=EPOCH_B)
        self.assertIsNone(self.hub.newest(BINDING))  # the earlier view is cleared
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True)
        self.assertEqual(raised.exception.error, "stale_epoch")
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_B, 5, SNAPSHOT, True), 5)
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_a_heartbeat_keeps_the_views(self):
        self.hello(epoch=EPOCH_A, now=NOW)
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.clock.advance(5)
        shown = self.hello(epoch=EPOCH_A, now=NOW + 5, release="0.4.0")
        self.assertEqual(shown.last_contact, NOW + 5)
        self.assertEqual(shown.release, "0.4.0")
        self.assertIsNotNone(self.hub.newest(BINDING))  # the heartbeat did not clear anything

    def test_revisions_keep_their_own_epoch_and_contact(self):
        second = Auth(HOST, 2, "c" * 64)
        binding = Binding("chat-2", HOST, 2, "codex", "Lab", NOW)
        self.hello(epoch=EPOCH_A)
        self.hub.hello(second, EPOCH_B, self.clock.wall_value, RELEASE)
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        # A new epoch on one revision clears only that revision's views.
        self.hub.hello(Auth(HOST, 1, "a" * 64), EPOCH_C, self.clock.wall_value, RELEASE)
        self.assertIsNone(self.hub.newest(BINDING))
        self.assertEqual(self.hub.contact(HOST, 2).state, CONNECTED)
        self.assertEqual(self.hub.contact(HOST, 2).release, RELEASE)
        self.hub.put_state(binding, EPOCH_B, 3, SNAPSHOT, True)
        self.assertEqual(self.hub.newest(binding), SNAPSHOT)


class PutStateTests(Base):
    """The snapshot rules: accepted only for the current epoch and only while `n` increases, one update per
    second per binding, and a stale repeat answers with the held `n` without replacing the snapshot."""

    def setUp(self):
        super().setUp()
        self.hello()

    def test_increasing_n_is_accepted(self):
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 0, SNAPSHOT, True), 0)
        self.assertEqual(self.hub.newest(BINDING), SNAPSHOT)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 5, SNAPSHOT, True), 5)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, protocol.MAX_N, SNAPSHOT, True),
                         protocol.MAX_N)

    def test_a_stale_repeat_answers_with_the_held_n(self):
        self.hub.put_state(BINDING, EPOCH_A, 5, SNAPSHOT, True)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 3, SNAPSHOT, True), 5)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 5, SNAPSHOT, True), 5)
        self.assertEqual(self.hub.newest(BINDING), SNAPSHOT)  # the snapshot was never replaced

    def test_one_update_per_second_per_binding(self):
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.clock.advance(0.5)
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True)
        self.assertEqual((raised.exception.error, raised.exception.retry_after), ("rate_limited", 1))
        self.clock.advance(0.5)  # exactly one second after the last accepted update
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True), 2)

    def test_a_repeat_is_never_fresh_state(self):
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.clock.advance(0.5)
        with self.assertRaises(Refused):
            self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True)  # fresh, and too soon
        # A repeat of the held `n` is not a fresh update: it answers, even inside the second.
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True), 1)
        self.clock.advance(0.49)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 0, SNAPSHOT, True), 1)
        # And the next fresh update still waits for the full second from the last accepted one.
        with self.assertRaises(Refused):
            self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True)

    def test_the_epoch_comes_first(self):
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(BINDING, EPOCH_B, 1, SNAPSHOT, True)
        self.assertEqual(raised.exception.error, "stale_epoch")
        self.assertIsNone(self.hub.newest(BINDING))

    def test_a_host_without_a_hello_is_stale(self):
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(OTHER, EPOCH_A, 1, SNAPSHOT, True)
        self.assertEqual(raised.exception.error, "stale_epoch")

    def test_the_shape_of_the_state(self):
        for fields in (dict(n=True), dict(n=-1), dict(n=protocol.MAX_N + 1), dict(n="3"),
                       dict(snapshot=[]), dict(owner_alive="yes")):
            with self.subTest(fields):
                bad = dict(n=1, snapshot=SNAPSHOT, owner_alive=True)
                bad.update(fields)
                with self.assertRaises(Refused) as raised:
                    self.hub.put_state(BINDING, EPOCH_A, bad["n"], bad["snapshot"], bad["owner_alive"])
                self.assertEqual(raised.exception.error, "invalid_request")

    def test_the_hub_is_bounded_by_its_chat_count(self):
        for number in range(protocol.MAX_SITE_CHATS):
            host = f"h{number:012x}"
            auth = Auth(host, 1, "a" * 64)
            binding = Binding(f"chat-{number}", host, 1, "claude", "Lab", NOW)
            self.hub.hello(auth, EPOCH_A, self.clock.wall_value, RELEASE)
            self.hub.put_state(binding, EPOCH_A, 1, SNAPSHOT, True)
        # The hub is full: a new binding is refused, while a held one still updates.
        late = Auth("h0000000000ff", 1, "a" * 64)
        self.hub.hello(late, EPOCH_A, self.clock.wall_value, RELEASE)
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(Binding("chat-32", "h0000000000ff", 1, "claude", "Lab", NOW), EPOCH_A,
                               1, SNAPSHOT, True)
        self.assertEqual(raised.exception.error, "chat_limit")
        self.clock.advance(2)
        first = Binding("chat-0", "h000000000000", 1, "claude", "Lab", NOW)
        self.assertEqual(self.hub.put_state(first, EPOCH_A, 2, SNAPSHOT, True), 2)

    def test_no_snapshot_alias_escapes(self):
        carried = dict(SNAPSHOT, events=[dict(SNAPSHOT["events"][0])])
        self.hub.put_state(BINDING, EPOCH_A, 1, carried, True)
        carried["events"][0]["text"] = "changed after the put"  # the hub holds its own copy
        self.assertEqual(self.hub.newest(BINDING)["events"][0]["text"], "hello")
        shown = self.hub.newest(BINDING)
        shown["events"].append({"id": "event-2"})  # and the answer is a fresh copy, not the held record
        self.assertEqual(len(self.hub.newest(BINDING)["events"]), 1)


class ContestedTests(Base):
    """More than six distinct epoch starts of one host inside the hello window make the host contested: every
    hello fails closed until `drop`, and a same-epoch heartbeat is never a start."""

    def test_seven_starts_contest_the_host(self):
        for number in range(protocol.HELLOS_PER_HOST):
            self.clock.advance(60)
            self.hello(epoch=f"{number:032x}")  # a distinct start each time, all inside the window
        with self.assertRaises(Refused) as raised:
            self.hello(epoch="fff" * 10 + "f" * 2)  # the seventh distinct start
        self.assertEqual(raised.exception.error, "remote_auth_refused")
        # Contested means fail closed: even a heartbeat of the last epoch is refused now.
        with self.assertRaises(Refused):
            self.hello(epoch="fff" * 10 + "f" * 2)
        self.assertEqual(self.hub.contact(HOST, 1), Contact(NEVER))
        # Only `drop` clears the contest.
        self.hub.drop(HOST)
        self.hello(epoch=EPOCH_A)
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_a_contest_is_cleared_only_by_drop(self):
        for number in range(protocol.HELLOS_PER_HOST):
            self.clock.advance(60)
            self.hello(epoch=f"{number:032x}")  # six distinct starts, all accepted
        with self.assertRaises(Refused):
            self.hello(epoch="a" * 32)  # the seventh distinct start contests the host
        self.clock.advance(protocol.HELLO_WINDOW_SECONDS + 1)  # every stored start ages past the window
        with self.assertRaises(Refused):
            self.hello(epoch=EPOCH_B)  # the window aging out never lets a contested host back in
        self.hub.drop(HOST)
        self.hello(epoch=EPOCH_B)
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_heartbeats_never_contest_a_connector(self):
        self.hello(epoch=EPOCH_A)
        # A periodic connector: one heartbeat every thirty seconds for the whole window, all of one epoch.
        for _ in range(20):
            self.clock.advance(30)
            shown = self.hello(epoch=EPOCH_A, now=self.clock.wall_value)
            self.assertEqual(shown.state, CONNECTED)
        # The window has passed with a single recorded start: a new epoch is welcome.
        self.clock.advance(60)
        self.hello(epoch=EPOCH_B)
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_the_window_expires_the_starts(self):
        for number in range(protocol.HELLOS_PER_HOST):
            self.clock.advance(10)
            self.hello(epoch=f"{number:032x}")
        self.clock.advance(protocol.HELLO_WINDOW_SECONDS + 1)  # every start left the window
        self.hello(epoch=EPOCH_A)  # and a new start is accepted again
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_a_contested_host_is_isolated_from_another(self):
        self.hub.hello(AUTH2, EPOCH_A, self.clock.wall_value, RELEASE)
        for number in range(protocol.HELLOS_PER_HOST):
            self.clock.advance(60)
            self.hello(epoch=f"{number:032x}")  # the six starts are all accepted
        self.clock.advance(60)
        with self.assertRaises(Refused):
            self.hello(epoch="fff" * 10 + "f" * 2)  # the seventh contests HOST alone
        self.hub.hello(AUTH2, EPOCH_A, self.clock.wall_value, RELEASE)  # the other connector heartbeats
        self.assertEqual(self.hub.contact(HOST2, 1).state, CONNECTED)  # and the other host stands


class DropTests(Base):
    """The drops: a host drop clears every revision of it, a chat drop clears only its exact binding, and
    neither touches the other host."""

    def test_drop_host(self):
        self.hello()
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.hub.drop(HOST)
        self.assertEqual(self.hub.contact(HOST, 1), Contact(NEVER))
        self.assertIsNone(self.hub.newest(BINDING))
        with self.assertRaises(Refused):
            self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True)  # the epoch is gone
        self.hello()  # and the host may start again from a hello
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_drop_chat(self):
        self.hello()
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.hub.drop_chat(BINDING)
        self.assertIsNone(self.hub.newest(BINDING))
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)  # the epoch and the contact stand
        self.hello(epoch=EPOCH_A)  # the heartbeat still works
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 9, SNAPSHOT, True), 9)  # and the chat again

    def test_the_drops_are_isolated(self):
        self.hello()
        self.hub.hello(AUTH2, EPOCH_B, self.clock.wall_value, RELEASE)
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.hub.put_state(OTHER, EPOCH_B, 1, SNAPSHOT, True)
        self.hub.drop(HOST)
        self.assertEqual(self.hub.contact(HOST2, 1).state, CONNECTED)
        self.assertEqual(self.hub.newest(OTHER), SNAPSHOT)
        self.hub.drop_chat(OTHER)
        self.assertIsNone(self.hub.newest(OTHER))
        self.assertEqual(self.hub.contact(HOST2, 1).state, CONNECTED)

    def test_drop_stale_clears_only_the_bindings_the_store_no_longer_holds(self):
        self.hello()
        self.hub.hello(AUTH2, EPOCH_B, self.clock.wall_value, RELEASE)
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)
        self.hub.put_state(OTHER, EPOCH_B, 1, SNAPSHOT, True)
        self.hub.drop_stale((BINDING,))  # the store holds only this binding now
        self.assertEqual(self.hub.newest(BINDING), SNAPSHOT)
        self.assertIsNone(self.hub.newest(OTHER))
        # The epoch and the contact of the other host stand; only its snapshot went.
        self.assertEqual(self.hub.contact(HOST2, 1).state, CONNECTED)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(OTHER, EPOCH_B, 2, SNAPSHOT, True), 2)  # and it may stand again
        self.hub.drop_stale(())  # an empty table clears every held snapshot
        self.assertIsNone(self.hub.newest(BINDING))
        self.assertEqual(self.hub.contact(HOST, 1).state, CONNECTED)

    def test_drop_stale_frees_the_count_before_a_new_binding(self):
        for number in range(protocol.MAX_SITE_CHATS):
            host = f"h{number:012x}"
            self.hub.hello(Auth(host, 1, "a" * 64), EPOCH_A, self.clock.wall_value, RELEASE)
            self.hub.put_state(Binding(f"chat-{number}", host, 1, "claude", "Lab", NOW), EPOCH_A, 1,
                              SNAPSHOT, True)
        # The hub is full: a new binding is refused while every held one counts.
        late = Auth("h0000000000ff", 1, "a" * 64)
        self.hub.hello(late, EPOCH_A, self.clock.wall_value, RELEASE)
        with self.assertRaises(Refused) as raised:
            self.hub.put_state(Binding("chat-32", "h0000000000ff", 1, "claude", "Lab", NOW), EPOCH_A, 1,
                               SNAPSHOT, True)
        self.assertEqual(raised.exception.error, "chat_limit")
        # The store no longer holds the last three bindings: their snapshots are dropped before the count.
        kept = tuple(Binding(f"chat-{n}", f"h{n:012x}", 1, "claude", "Lab", NOW) for n in range(protocol.MAX_SITE_CHATS - 3))
        self.hub.drop_stale(kept)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(Binding("chat-32", "h0000000000ff", 1, "claude", "Lab", NOW),
                                            EPOCH_A, 1, SNAPSHOT, True), 1)  # the freed place takes it
        self.assertIsNone(self.hub.newest(Binding(f"chat-{protocol.MAX_SITE_CHATS - 1}",
                                                  f"h{protocol.MAX_SITE_CHATS - 1:012x}", 1, "claude", "Lab",
                                                  NOW)))  # and the dropped one is gone


class RemovedElsewhereTests(unittest.TestCase):
    """A removal by another process, as `host remove` in a terminal makes it, clears the memory of the server
    with no request of a connector or a browser. A host that keeps its grant keeps its state, a contest too."""

    def test_a_removal_of_another_process_clears_the_views(self):
        with tempfile.TemporaryDirectory(prefix="remote-hub-") as folder:
            path = str(Path(folder) / "state.json")
            grants = tuple(Grant(host, "Bench", ("claude",)) for host in (HOST, HOST2))
            server, terminal = Hosts(path, grants), Hosts(path, grants)
            hub, held = Hub(), {}
            for host in (HOST, HOST2):
                presented = secrets.token_hex(32)
                held[host] = server.redeem({"code": server.issue_code(host, "claude"), "provider": "claude",
                                            "label": "Lab", "key": presented})
                hub.hello(server.authenticate(host, presented), EPOCH_A, NOW, RELEASE)
                hub.put_state(held[host], EPOCH_A, 1, SNAPSHOT, True)

            def settled(ready):
                deadline = time.monotonic() + 5
                while not ready() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready())

            with patch.object(hub_module, "WATCH_SECONDS", 0.01), \
                    hub_module.watching(SimpleNamespace(hosts=server, hub=hub)):
                terminal.remove_host(HOST)
                settled(lambda: hub.contact(HOST, 1).state == NEVER)
                self.assertFalse(hub.has_snapshot(held[HOST]))
                self.assertEqual(hub.contact(HOST2, 1).state, CONNECTED)
                self.assertTrue(hub.has_snapshot(held[HOST2]))
                terminal.remove_chat(held[HOST2].id)
                settled(lambda: not hub.has_snapshot(held[HOST2]))
                self.assertEqual(hub.contact(HOST2, 1).state, CONNECTED)

    def test_a_contest_goes_only_with_the_grant(self):
        hub = Hub()
        with self.assertRaises(Refused):
            for number in range(protocol.HELLOS_PER_HOST + 1):
                hub.hello(AUTH, f"{number:032x}", NOW, RELEASE)
        hub.drop_removed({HOST}, ())
        self.assertEqual(hub.owner_contact(HOST, 1).state, "contested")
        hub.drop_removed(set(), ())
        self.assertEqual(hub.owner_contact(HOST, 1).state, NEVER)


class ThreadTests(unittest.TestCase):
    """One lock guards the hub: threads racing on one binding land in order and none sees a half record."""

    def setUp(self):
        self.clock = Clock()
        self.hub = Hub(mono=self.clock.mono, wall=self.clock.wall)
        self.hub.hello(AUTH, EPOCH_A, self.clock.wall_value, RELEASE)

    def test_racing_writers_on_one_binding(self):
        self.hub.put_state(BINDING, EPOCH_A, 1, SNAPSHOT, True)  # held at this very moment
        outcomes = []

        def writer():
            try:
                outcomes.append(self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True))
            except Refused as error:
                outcomes.append(error.error)

        threads = [threading.Thread(target=writer) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        # The clock never moved: every racer is fresh state inside the held second, so all are rate limited
        # and the held snapshot is the one the first put made.
        self.assertEqual(outcomes, ["rate_limited"] * 8)
        self.assertEqual(self.hub.newest(BINDING), SNAPSHOT)
        self.clock.advance(2)
        self.assertEqual(self.hub.put_state(BINDING, EPOCH_A, 2, SNAPSHOT, True), 2)


if __name__ == "__main__":
    unittest.main()
