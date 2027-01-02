"""An ask of the other site's operator is an automatic wake (docs/designs/v05-exchange-room.md).

The setup, the stand-ins and the simulated clock are those of `test_room_wake.py`, with one more room: a shared room
with an exchange. Its key file is a real file in the folder of the test, written from the record of the fakes
(`exchange_fakes.FakeKeys.record`), and the cut is the real call of the terminal command (`keys.Keys.cut`), which
writes that file and tells the server nothing. An ask arrives through `pipeline.external_post`, as the inbox takes it;
who is asked is the answer of a stand-in for the exchange gate. The modules of the exchange family that own a table
are stand-ins, except the roster, whose tables the room reads.
All sites, members and messages are invented, and nothing here opens a socket.
"""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import exchange
from parlor_room.exchange import keys, records, roster
from parlor_room.room import pipeline, store, wake
from parlor_room.room.pipeline import ExternalContext, Principal
from parlor_room.site_config import RoomConfig, RoomExchange

import exchange_fakes as fakes

try:
    from . import test_room_wake as base
except ImportError:
    import test_room_wake as base

# Only names without tests: a class with tests under a name here would run twice.
WakeCase = base.WakeCase
ROSTER, SOCKETS, CAP, REPEAT = base.ROSTER, base.SOCKETS, base.CAP, base.REPEAT
ACCEPTED, BUSY = base.ACCEPTED, base.BUSY

ROOM = fakes.ROOM
EXTERNAL = records.TRIGGER_SOURCE
SEEN_TABLE = "exchange_seen"
SEEN_COLUMNS = records.TABLES[SEEN_TABLE].columns
OUTSIDE_OPERATOR = Principal(records.OUTSIDE_PREFIX + "c4" * 6, "operator", "outside")
DESK_NAME = "North desk"


class ExternalCase(WakeCase):
    def setUp(self):
        super().setUp()
        self.asks = []  # the local members that the exchange gate names for the next message
        self.gates.exchange_asks = lambda tx, stored, sender, sent: list(self.asks)
        # The room reads its members from the exchange roster, so that module makes its real tables.
        family = patch.object(exchange, "module", lambda name: roster if name == "roster" else
                              SimpleNamespace(ensure_schema=lambda tx: None))
        family.start()
        self.addCleanup(family.stop)
        self.north, _ = fakes.two_sites()
        # The folder of the wake ledger: of this account, with mode 0700.
        self.pair_file = self.ledger.parent / "exchange.pair.json"
        self.local_rooms = tuple(entry.room for entry in store.Database.configured.values())
        self.pair()
        self.open_room()

    def open_room(self, waker="room"):
        """Configure the shared room beside the local ones, as a start of the server does."""
        block = RoomExchange(self.north.site_slug, self.north.repository, str(self.pair_file),
                             str(self.ledger.parent / "carrier.sock"), os.getuid(), DESK_NAME)
        shared = RoomConfig(ROOM, "North and South", str(self.ledger.parent.parent / "rooms" / "exchange.sqlite3"),
                            "/nonexistent/exchange.sock", ROSTER, kind="shared", waker=waker, exchange=block)
        store.configure((*self.local_rooms, shared))

    def pairing(self):
        """The pairing as a terminal command opens it."""
        return keys.Keys(str(self.pair_file), ROOM, self.north.site_slug, DESK_NAME)

    def pair(self):
        """The key file of a confirmed pairing. Its values are made at run time by the fakes."""
        self.pair_file.write_text(json.dumps(fakes.two_sites()[0].keys.record()), encoding="utf-8")
        self.pair_file.chmod(records.PAIR_FILE_MODE)

    def cut(self):
        """`parlor-room exchange cut`: one write of the key file, and no word to the running server."""
        self.pairing().cut()

    def arrive(self, member_id="claude-a"):
        """A message of the other site's operator that asks one local member; return the ID of its trigger."""
        handle = next(member.handle for member in ROSTER if member.member_id == member_id)
        self.count += 1
        self.asks = [member_id]
        ctx = ExternalContext(ROOM, OUTSIDE_OPERATOR, f"{self.count:032x}",
                              f"@{self.north.site_slug}/{handle} please look at the plan", sent=self.now)
        with store.transaction(ROOM) as tx:
            stored = pipeline.external_post(self.gates, tx, ctx)
            tx.execute(f"CREATE TABLE IF NOT EXISTS {SEEN_TABLE} ({', '.join(SEEN_COLUMNS)})")
            seen = dict(fakes.FIXTURE["rows"][SEEN_TABLE], pair=self.pairing().record()["pair"],
                        seq=stored.seq, n=self.count, sent=self.now, taken_at=self.now,
                        seen_epoch=None, seen_n=None)
            tx.execute(f"INSERT INTO {SEEN_TABLE} VALUES ({', '.join('?' for _ in SEEN_COLUMNS)})",
                       tuple(seen[column] for column in SEEN_COLUMNS))
        pipeline.external_wake(self.gates, ctx, stored)
        trigger_id = self.trigger_at(member_id, stored.seq, ROOM)
        self.assertEqual(self.trigger(trigger_id, ROOM)["source"], EXTERNAL)
        return trigger_id

    def look(self, seconds=0, nudged=()):
        self.tick(seconds, ROOM, nudged)

    def state(self, trigger_id):
        """The state of the trigger, and of its wake row or None."""
        return self.trigger(trigger_id, ROOM)["state"], self.states(ROOM).get(trigger_id)


class CauseTests(ExternalCase):
    """C2.7, and section 3.8: the wake of an external trigger is always an automatic wake."""

    def test_an_external_ask_waits_for_an_automatic_wake_beside_a_local_mention(self):
        external = self.arrive()
        local = self.ask(room=ROOM)
        self.look()
        self.assertEqual((self.causes(), self.state(local)), (["operator"], ("open", "sent")))
        self.look()
        self.assertEqual(self.state(external), ("open", None))
        self.look(wake.OPEN_SECONDS)
        self.assertEqual((self.causes(), self.row(external, ROOM)["cause"]), (["operator", "auto"], "auto"))

    def test_the_cause_is_auto_for_a_live_member_and_a_runner_and_never_operator(self):
        for member_id, kind in (("claude-a", "live"), ("runner-7", "runner")):
            with self.subTest(member_id):
                charged = self.cap(ROOM)
                trigger_id = self.arrive(member_id)
                self.look()
                request, line, row = self.asked[-1], self.ledger_lines()[-1], self.row(trigger_id, ROOM)
                self.assertEqual((request["socket"], request["word"], request["cause"]),
                                 (SOCKETS[member_id], "wake", "auto"))
                self.assertEqual((line["member"], line["cause"], line["kind"]), (member_id, "auto", kind))
                self.assertEqual((row["state"], row["cause"]), ("sent", "auto"))
                # It uses the room cap, and its reply is counted as the reply to a handoff is.
                self.assertEqual((self.cap(ROOM), self.reply_asked[-1]), (charged + 1, (member_id, "handoff")))
        # A press of this site's operator on "Nudge" and the repeat ask again, and neither has the operator's cause.
        self.now += wake.OPEN_SECONDS
        wake.nudge(ROOM, "claude-a", by_operator=True)
        self.look(nudged=("claude-a",))
        self.look(REPEAT)
        self.assertEqual((self.times("claude-a"), self.causes()), ([0, wake.OPEN_SECONDS, wake.OPEN_SECONDS + REPEAT],
                                                                   ["auto"] * 4))

    def test_the_room_cap_and_the_member_numbers_hold(self):
        # Two automatic wakes of the member in 300 seconds: the third waits, whoever asks.
        for seconds in (100, 50):
            self.ledger_add("codex-c", after=-seconds, action=f"{seconds:032x}")
        limited = self.arrive("codex-c")
        self.look()
        row = self.row(limited, ROOM)
        self.assertEqual((self.asked, row["state"], row["reason"], row["earliest"]),
                         ([], "deferred", "floor", self.now + 200))
        # Not 2 seconds later, as after the operator's own word: only when the member's numbers allow it.
        self.look(199)
        self.assertEqual(self.asked, [])
        self.look(1)
        self.assertEqual((self.times("codex-c", self.now), self.causes(), self.cap(ROOM)), ([0], ["auto"], 1))
        # The room cap is full: no request, and the member's own line is given back.
        self.fill_cap(ROOM)
        capped = self.arrive("claude-a")
        self.look()
        row = self.row(capped, ROOM)
        self.assertEqual((len(self.asked), row["state"], row["reason"], row["earliest"]),
                         (1, "deferred", "room_cap", self.now + pipeline.ROOM_WAKE_WINDOW))
        self.assertEqual((self.cap(ROOM), [line["member"] for line in self.ledger_lines()]),
                         (CAP + 1, ["codex-c"] * 3))
        self.look(pipeline.ROOM_WAKE_WINDOW)
        self.assertEqual((self.times("claude-a", self.now), self.causes()), ([0], ["auto", "auto"]))

    def test_in_a_room_whose_waker_is_a_mailbox_the_room_sends_nothing_for_the_ask(self):
        self.open_room(waker="outside")
        trigger_id = self.arrive()
        for seconds in (0, 30, REPEAT):
            self.look(seconds)
        self.assertEqual((self.asked, self.states(ROOM), self.cap(ROOM), self.ledger_lines()),
                         ([], {trigger_id: "outside"}, 0, []))


class CutTests(ExternalCase):
    """F9 and C4.3: the ask is committed before any wake, and after a cut nothing asked stays open."""

    def test_a_cut_after_sending_commits_prevents_the_endpoint_request(self):
        trigger_id = self.arrive()
        ask = wake.ask

        def cut_before_ask(ctx):
            self.assertEqual(self.state(trigger_id), ("open", "sending"))
            self.cut()
            return ask(ctx)

        with patch.object(wake, "ask", side_effect=cut_before_ask):
            self.look()
        self.assertEqual((self.asked, self.state(trigger_id)), ([], ("cancelled", "cancelled")))
        self.assertEqual((self.cap(ROOM), self.ledger_lines()), (0, []))

    def unsignalled(self, member_id):
        """The server stops between the commit of the inbox and the wake: nothing signals the controller."""
        with patch.object(wake, "consider", side_effect=RuntimeError("the room stopped here")):
            trigger_id = self.arrive(member_id)
        self.assertEqual((self.signals, self.states(ROOM).get(trigger_id)), ([], None))
        wake.Controller.stop()
        return trigger_id

    def test_a_stop_between_the_commit_and_the_wake_loses_no_ask_and_outlasts_no_cut(self):
        found = self.unsignalled("claude-a")
        self.look()
        self.assertEqual((self.causes(), self.state(found)), (["auto"], ("open", "sent")))
        # The same stop, and the owner cuts at the terminal before the server starts again.
        ended = self.unsignalled("codex-c")
        self.cut()
        self.look()
        self.assertEqual((len(self.asked), self.trigger(ended, ROOM)["state"]), (1, "cancelled"))

    def test_after_a_cut_from_the_terminal_with_the_server_running_an_open_ask_wakes_nobody(self):
        def waiting():
            self.answer = BUSY
            trigger_id = self.arrive("codex-c")
            self.look()
            self.assertEqual(self.state(trigger_id), ("open", "deferred"))
            self.cut()
            return trigger_id

        def in_the_attempt():
            trigger_id = self.arrive()
            # Inside the gates of the attempt: after the pass read the key file, before anything is `sending`.
            self.on_decide = lambda tx, ctx: self.cut()
            return trigger_id

        def cut_now(member_id="claude-a"):
            trigger_id = self.arrive(member_id)
            self.cut()
            return trigger_id

        def invited_again():
            trigger_id = cut_now()
            self.pairing().invite()
            return trigger_id

        def confirmed_again():
            trigger_id = invited_again()
            pairing = self.pairing()
            row = pairing.record()
            partner = fakes.FakeSite(state="invited", pairing=bytes.fromhex(row[records.PAIR_FILE_PRIVATE[0]]))
            partner.pair = row["pair"]
            self.assertIsNone(pairing.pin(*partner.from_partner("hello")))
            row = pairing.record()
            pairing.confirm(row["pair"], row["revision"], through=0, apply=lambda *_: None)
            return trigger_id

        cases = (("before the first pass", cut_now), ("while the ask waits for its next look", waiting),
                 ("between the pass and the request", in_the_attempt),
                 ("with a new invitation before the next pass", invited_again),
                 ("with a new confirmation before the next pass", confirmed_again))
        for name, arrange in cases:
            with self.subTest(name):
                self.pair()
                self.answer, self.on_decide = ACCEPTED, None
                trigger_id = arrange()
                requests = len(self.asked)
                self.answer = ACCEPTED
                for seconds in (0, wake.TIMER_SECONDS, wake.BUSY_LOOK, wake.OFF_LOOK):
                    self.look(seconds, nudged=("claude-a", "codex-c"))
                self.assertEqual(len(self.asked), requests)
                self.assertEqual(self.trigger(trigger_id, ROOM)["state"], "cancelled")
                self.assertIn(self.states(ROOM).get(trigger_id), (None, "cancelled"))
        fresh = self.arrive()
        self.look()
        self.assertEqual((self.causes()[-1], self.state(fresh)), ("auto", ("open", "sent")))
        # The room stays: this site's operator still asks its own agents, at its own floor.
        self.on_decide = None
        mention = self.ask("@codex-c please look", "codex-c", room=ROOM)
        self.look()
        self.assertEqual((self.causes()[-1], self.state(mention)), ("operator", ("open", "sent")))

    def test_a_state_that_nobody_can_read_wakes_nobody_and_cancels_nothing(self):
        trigger_id = self.arrive()
        # Readable by other accounts: the key file is not trusted, and its state is not known.
        self.pair_file.chmod(0o644)
        for seconds in (0, wake.TIMER_SECONDS, wake.OFF_LOOK):
            self.look(seconds)
        self.assertEqual((self.asked, self.state(trigger_id)), ([], ("open", None)))
        self.pair_file.chmod(records.PAIR_FILE_MODE)
        self.look()
        self.assertEqual((self.causes(), self.state(trigger_id)), (["auto"], ("open", "sent")))


if __name__ == "__main__":
    unittest.main()
