"""The seams of the exchange in the room (docs/designs/v05-exchange-room.md, section 7, task 4): the schema hook of
the store, the trigger source `external`, and the snapshot key `exchange`.

The order of `pipeline.external_post` over a fake of each gate is in tests/test_room_pipeline.py. Here the store, the
rate counter, the fanout and the triggers are the real modules over a database in a temporary folder; the policy, the
members, the mutes and the wake controller are stand-ins that a test sets, and the modules of the exchange family are
stand-ins too, so these tests hold before and after the family is built. All sites, members and messages are invented,
and nothing here opens a socket.
"""

import dataclasses
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import exchange
from parlor_room.exchange import inbox, keys, outbox, records, roster as exchange_roster
from parlor_room.room import api, fanout, members, mutes, pipeline, policy, store, triggers, wake
from parlor_room.room.pipeline import ExternalContext, Message, PostContext, Principal, Refusal
from parlor_room.site_config import RoomConfig, RoomExchange, RoomMember

import exchange_fakes as fakes
from room_fakes import FakeRoom, RoomRecord

NOW = 1797724800.0
ROOM = fakes.ROOM
DIGEST = "ab" * 32
ROSTER = (RoomMember("claude-a", "claude-a", DIGEST), RoomMember("codex-c", "codex-c", DIGEST))
OPERATOR = Principal("operator", "operator")
OUTSIDE_OPERATOR = Principal(records.OUTSIDE_PREFIX + "c4" * 6, "operator", "outside")
OUTSIDE_AGENT = Principal(records.OUTSIDE_PREFIX + "d5" * 6, "agent", "outside")
UNAVAILABLE = (503, "exchange_unavailable")
# The modules of the family that own a table, in the order of the family.
OWNERS = [name for name in exchange.MODULES if name in {table.owner for table in records.TABLES.values()}]


@dataclasses.dataclass(frozen=True)
class SharedRecord(RoomRecord):
    """A room record with the `exchange` block of a shared room."""

    exchange: object = None


def rooms(folder="/nonexistent"):
    """One shared room with an exchange and one local room, with the same agents."""
    north = fakes.FakeSite()
    block = RoomExchange(north.site_slug, north.repository, f"{folder}/pair.json", f"{folder}/carrier.sock",
                         4250, north.label)
    return (SharedRecord(ROOM, "North and South", f"{folder}/exchange.sqlite3", "/nonexistent/exchange.sock", ROSTER,
                         kind="shared", exchange=block),
            RoomRecord("desk", "Desk", f"{folder}/desk.sqlite3", "/nonexistent/desk.sock", ROSTER))


class SeamCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "rooms"
        self.now = NOW
        self.count = 0
        self.settings = {"preset": "mentions", "paused": False, "working_life": 4 * 3600}
        self.handoffs = 0
        self.asks = []  # the local members that the exchange gate names for the next message
        self.asked, self.schema, self.missing = [], [], set()
        self.gates = pipeline.real_gates()
        self.gates.exchange_asks = lambda tx, stored, sender, sent: list(self.asks)
        nothing = lambda *args: None
        for target, name, value in (
                (store, "CLOCK", lambda: self.now),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: any(member.member_id == member_id for member in ROSTER)),
                (mutes, "healthy", lambda tx: True),
                (mutes, "hides", lambda tx, member_id, message: False),
                (mutes, "blocks_post", lambda tx, ctx: False),
                (policy, "healthy", lambda tx: True),
                (policy, "gate_pause", nothing),
                (policy, "gate_window", nothing),
                (policy, "gate_budget", nothing),
                (policy, "allows_handoff", lambda tx, ctx: self.handoffs),
                (policy, "summary", lambda tx: self.settings),
                (wake, "consider", nothing),
                (wake, "ensure_schema", self.wake_schema),
                (exchange, "module", self.family)):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        self.start()

    def start(self):
        """Configure the rooms, as a start of the server does."""
        store.configure(rooms(self.folder))

    @staticmethod
    def wake_schema(tx):
        tx.execute("CREATE TABLE IF NOT EXISTS wake_state (trigger_id TEXT PRIMARY KEY, state TEXT, reason TEXT,"
                   " earliest REAL)")

    def family(self, name):
        """In place of `exchange.module`: a module that notes its `ensure_schema`, or one that is not built."""
        self.asked.append(name)
        if name in self.missing:
            raise exchange.NotBuilt(name)
        return SimpleNamespace(ensure_schema=lambda tx: self.schema.append((tx.room.id, name)))

    def next_id(self):
        self.count += 1
        return f"{self.count:032x}"

    def put(self, room_id, sender, **fields):
        """Write one message straight into the store; return its `seq`."""
        with store.transaction(room_id) as tx:
            return store.append(tx, Message(sender.member_id, sender.role, self.next_id(), "Please look at the plan.",
                                            **fields)).seq

    def say(self, body):
        """One message of this site's operator in the shared room, through its own order."""
        ctx = PostContext(ROOM, OPERATOR, self.next_id(), body, device_owner=f"device-{self.count}")
        return pipeline.operator_post(self.gates, ctx).seq

    def arrive(self, body, sender=OUTSIDE_OPERATOR):
        """One message of the other site, as the inbox takes it; return its `seq`."""
        ctx = ExternalContext(ROOM, sender, self.next_id(), body, sent=self.now)
        with store.transaction(ROOM) as tx:
            stored = pipeline.external_post(self.gates, tx, ctx)
        pipeline.external_wake(self.gates, ctx, stored)
        return stored.seq

    def call(self, room_id, function, *args):
        with store.transaction(room_id) as tx:
            return function(tx, *args)

    def triggers(self, room_id=ROOM):
        with store.transaction(room_id) as tx:
            return [dict(row) for row in tx.execute(
                "SELECT trigger_id, member_id, source, source_sender_id, state, expires_at FROM reply_triggers"
                " ORDER BY rowid")]


class SchemaHookTests(SeamCase):
    def test_only_a_room_with_an_exchange_gets_the_tables_of_the_family(self):
        with store.transaction("desk"):
            pass
        # A local room asks for no module of the family.
        self.assertEqual((self.asked, self.schema), ([], []))
        for _ in range(2):
            with store.transaction(ROOM):
                pass
        # Each owner of a table once, in the order of the family, in the first transaction of the room.
        self.assertEqual(self.schema, [(ROOM, name) for name in OWNERS])
        self.assertEqual(self.asked, OWNERS)

    def test_a_family_that_is_not_built_refuses_the_room_with_the_exchange_alone(self):
        self.missing = {OWNERS[-1]}
        with self.assertRaises(Refusal) as caught:
            with store.transaction(ROOM):
                self.fail("the transaction opened")
        self.assertEqual((caught.exception.code, caught.exception.error), UNAVAILABLE)
        with store.transaction("desk") as tx:
            self.assertEqual(tx.room.id, "desk")


class ExternalTriggerTests(SeamCase):
    def test_local_session_with_an_outside_prefix_can_ask_and_be_asked(self):
        local = RoomMember(records.OUTSIDE_PREFIX + "moss", "moss", DIGEST)
        with patch.object(members, "roster", lambda tx: ROSTER + (local,)), \
                patch.object(members, "active", lambda tx, member_id: True):
            ctx = PostContext("desk", OPERATOR, self.next_id(), "@moss please review")
            pipeline.operator_post(self.gates, ctx)
            self.assertEqual([row["member_id"] for row in self.triggers("desk")], [local.member_id])
            with store.transaction("desk") as tx:
                stored = store.append(tx, Message(local.member_id, "agent", self.next_id(), "@claude-a please review"))
                self.assertEqual(store.get(tx, stored.seq)["mentions"], ["claude-a"])

    def test_an_import_has_only_local_deliveries(self):
        north, _ = fakes.two_sites()
        row = next(row for row in north.roster.rows if row["role"] == "agent")
        outside = RoomMember(None, row["handle"], "", member_id=row["member_id"], site=row["site"])
        with patch.object(members, "roster", lambda tx: ROSTER + (outside,)):
            seq = self.arrive("Please review")
        with store.transaction(ROOM) as tx:
            rows = tx.execute("SELECT member_id FROM deliveries WHERE seq = ?", (seq,))
            self.assertCountEqual([row["member_id"] for row in rows], [member.member_id for member in ROSTER])

    def test_a_suppressed_delivery_cannot_open_an_external_ask(self):
        self.asks = [member.member_id for member in ROSTER]
        with patch.object(mutes, "hides", lambda tx, member_id, message: member_id == "claude-a"):
            self.arrive("@north/claude-a @north/codex-c please review")
        self.assertEqual([row["member_id"] for row in self.triggers()], ["codex-c"])

    def test_only_a_stored_message_of_an_outside_operator_opens_an_external_ask(self):
        self.assertIn(records.TRIGGER_SOURCE, triggers.SOURCES)
        asked = self.put(ROOM, OUTSIDE_OPERATOR)
        by_agent = self.put(ROOM, OUTSIDE_AGENT)
        local = self.put(ROOM, OPERATOR, standing="shared")
        elsewhere = self.put("desk", OUTSIDE_OPERATOR)
        outside = OUTSIDE_OPERATOR.member_id
        cases = {
            "as a mention": (ROOM, "claude-a", asked, outside, "mention"),
            "as a handoff": (ROOM, "claude-a", asked, outside, "handoff"),
            "from an outside agent": (ROOM, "claude-a", by_agent, OUTSIDE_AGENT.member_id, "external"),
            "from the operator of this site": (ROOM, "claude-a", local, OPERATOR.member_id, "external"),
            "in a local room": ("desk", "claude-a", elsewhere, outside, "external"),
            "for a member of the other site": (ROOM, OUTSIDE_AGENT.member_id, asked, outside, "external"),
        }
        for name, (room_id, *args) in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.call(room_id, triggers.open, *args))
        self.assertEqual(self.triggers() + self.triggers("desk"), [])
        trigger_id = self.call(ROOM, triggers.open, "claude-a", asked, outside, "external")
        # The wake controller reads the source: anything but `mention` is an automatic wake.
        self.assertEqual(self.call(ROOM, triggers.pending), [
            {"trigger_id": trigger_id, "member_id": "claude-a", "trigger_seq": asked, "source": "external",
             "root_seq": asked}])

    def test_the_words_of_an_outside_operator_ask_only_whom_the_gate_names_and_hand_nothing_on(self):
        self.settings.update(in_order=True, order=["codex-c", "claude-a"])
        self.asks = ["claude-a"]
        self.handoffs = 5
        seq = self.arrive("@everyone and @codex-c, please look at the plan.")
        # `@everyone` and a short name from outside open no local mention trigger: the one trigger is the gate's.
        opened = self.triggers()
        self.assertEqual([(row["member_id"], row["source"], row["source_sender_id"], row["state"]) for row in opened],
                         [("claude-a", records.TRIGGER_SOURCE, OUTSIDE_OPERATOR.member_id, "open")])
        message = self.call(ROOM, store.get, seq)
        self.assertEqual((message["sender_id"], message["standing"], message["mentions"]),
                         (OUTSIDE_OPERATOR.member_id, None, ["codex-c"]))
        # The one reply names another agent, with handoffs on: the name is text.
        reply = PostContext(ROOM, Principal("claude-a", "agent"), self.next_id(), "@codex-c please check this.",
                            trigger_id=opened[0]["trigger_id"])
        pipeline.member_post(self.gates, reply)
        self.assertEqual([(row["member_id"], row["state"]) for row in self.triggers()], [("claude-a", "consumed")])

    def test_an_external_ask_never_joins_a_trigger_of_this_site(self):
        self.settings["preset"] = "scheduled"
        self.say("@claude-a please review the plan")
        before = self.triggers()
        self.assertEqual([row["source"] for row in before], ["mention"])
        self.now += 30 * 60
        self.asks = ["claude-a"]
        self.arrive("@north/claude-a please look")
        # No second trigger, and no longer life for the one that is open.
        self.assertEqual(self.triggers(), before)

    def test_a_cancel_by_source_ends_the_asks_of_the_other_site_and_no_other(self):
        self.settings["preset"] = "scheduled"
        self.asks = ["claude-a"]
        self.arrive("@north/claude-a please look")
        self.say("@claude-a please look")
        self.say("@claude-a please check the plan")
        external, = [row["trigger_id"] for row in self.triggers() if row["source"] == records.TRIGGER_SOURCE]
        self.assertEqual(self.call(ROOM, triggers.cancel, {"source": records.TRIGGER_SOURCE}, "stopped"),
                         [(external, "claude-a")])
        self.assertEqual([(row["member_id"], row["source"], row["state"]) for row in self.triggers()],
                         [("claude-a", records.TRIGGER_SOURCE, "cancelled"), ("claude-a", "mention", "open")])


class OutsideMentionTests(unittest.TestCase):
    """What a name in a message of the other site marks. Here the room and the inbox are the real modules, over a
    real key file that is made at run time; only the border, the clock and the wake are stand-ins. The agents of
    this site are Rivet (`review`) and Moss (`kite`), and both allow asks from outside."""

    AGENT, PERSON = fakes.FIXTURE["envelopes"]["roster"]["members"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)
        self.site = fakes.FakeSite()
        block = RoomExchange("north", self.site.repository, str(path / "pair"), str(path / "carrier.sock"),
                             os.getuid(), "North")
        file = keys.Keys(block.pair_file, ROOM, "north", "North", clock=lambda: fakes.NOW)
        file.invite()
        row = file.record()
        self.pair = self.site.pair = row["pair"]
        self.site.pairings[1] = bytes.fromhex(row[records.PAIR_FILE_PRIVATE[0]])
        room = RoomConfig(ROOM, "North", str(path / "room" / "room.db"), str(path / "member.sock"),
                          (RoomMember("rivet", "review", DIGEST), RoomMember("moss", "kite", DIGEST)),
                          kind="shared", exchange=block)
        store.configure((room,))
        self.room, self.file = room, file
        self.addCleanup(store.configure, ())
        family = exchange.module
        border = SimpleNamespace(ensure_schema=self.border_schema, allow=self.site.border.allow)
        for target, name, value in (
                (exchange, "module", lambda name: border if name == "border" else family(name)),
                (store, "CLOCK", lambda: fakes.NOW),
                (members, "active", lambda tx, member_id: member_id in ("rivet", "moss")),
                (wake, "consider", lambda *args, **more: None),
                (inbox, "audit", lambda *args, **more: None)):
            self.enterContext(patch.object(target, name, value))
        # The pairing is confirmed, both sites know the members of the other, and the owner allowed the asks.
        self.assertEqual(self.take(self.site.from_partner("hello")), "taken")
        file.confirm(self.pair, file.record()["revision"], apply=lambda *_: None, through=0, settled=2, prev_last=0)
        with store.transaction(ROOM) as tx:
            book = exchange_roster.Roster(tx, self.pair)
            book.sync_local([dict(self.AGENT, member_id="rivet", name="Rivet", handle="review"),
                             dict(self.AGENT, member_id="moss", name="Moss", handle="kite")])
            confirmed = [{field: member[field] for field in records.ROSTER_CONFIRMED_FIELDS}
                         for member in book.statement()["members"]]
        self.assertEqual(self.take(self.site.from_partner("roster", n=2, confirmed=confirmed,
                                                         members=[dict(self.AGENT, handle="juniper"), self.PERSON])), "taken")
        with store.transaction(ROOM) as tx:
            book = exchange_roster.Roster(tx, self.pair)
            for member_id in ("rivet", "moss"):
                book.asks(member_id, True)
            position = outbox.number(tx, file.record(), "roster", book.statement())
            self.seen = {"epoch": position.epoch, "n": position.n}

    @staticmethod
    def border_schema(tx):
        for name in ("exchange_settings", "exchange_counts"):
            table = records.TABLES[name]
            tx.execute(f"CREATE TABLE IF NOT EXISTS {name} ({','.join(table.columns)},"
                       f"PRIMARY KEY ({','.join(table.primary)}))")

    def take(self, offer):
        return inbox.take(ROOM, *offer, pair=self.pair)

    def steps(self):
        with store.transaction(ROOM) as tx:
            return [(row["member_id"], row["trigger_seq"], row["round"], row["source"]) for row in tx.execute(
                "SELECT * FROM reply_triggers ORDER BY rowid")]

    def test_the_snapshot_keeps_the_people_of_both_sites_apart_from_the_agents(self):
        """One agent and one person of this site, and one person of the other site."""
        store.configure((dataclasses.replace(self.room, members=self.room.members[:1]),))
        with store.transaction(ROOM) as tx:
            book = exchange_roster.Roster(tx, self.pair)
            book.sync_local([dict(self.AGENT, member_id="rivet", name="Rivet", handle="review"),
                             dict(member_id="kite", role="operator")], pairing=self.file.record())
            confirmed = [{field: member[field] for field in records.ROSTER_CONFIRMED_FIELDS}
                         for member in book.statement()["members"]]
        person = dict(self.PERSON, rev=self.PERSON["rev"] + 1, handle="pebble")
        self.assertEqual(self.take(self.site.from_partner("roster", n=3, confirmed=confirmed, members=[person])), "taken")
        gates = pipeline.real_gates()
        gates.exchange_snapshot = lambda tx: {"state": "confirmed"}
        shown = json.loads(api.snapshot(gates, ROOM, "viewer"))
        self.assertEqual([row["id"] for row in shown["members"]], ["rivet"])
        self.assertEqual([(row["id"], row["handle"], row["site"]) for row in shown["persons"]],
                         [("kite", "north", "local"), (records.OUTSIDE_PREFIX + person["id"], "pebble", "outside")])

    def test_a_member_that_an_outside_turn_passed_over_is_not_asked_later(self):
        with store.transaction(ROOM) as tx:
            tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
            for key, value in (("order", ["rivet", "moss"]), ("preset", "scheduled")):
                tx.execute("INSERT INTO room_policy (member_id,key,value) VALUES (?,?,?)",
                           (policy.ROOM, key, json.dumps(value)))
        # The first message makes `review` busy. The second one asks everybody and names `review` once more.
        for n, body in ((3, "@review"), (4, "@everyone @review")):
            offer = self.site.from_partner(n=n, msg_id=secrets.token_hex(16), sender=self.PERSON["id"], body=body,
                                           seen=self.seen)
            self.assertEqual(self.take(offer), "taken")
        with store.transaction(ROOM) as tx:
            first, second = (row["seq"] for row in tx.execute("SELECT seq FROM messages WHERE kind!='notice' ORDER BY seq"))
            self.assertEqual(store.get(tx, second)["mentions"], ["rivet"])
        source = records.TRIGGER_SOURCE
        asked = [("rivet", first, 0, source), ("moss", second, 1, source)]
        self.assertEqual(self.steps(), asked)
        # Both asks end, so `review` is free again. The next carrier pass still finds nobody left in the turn.
        with store.transaction(ROOM) as tx:
            for row in tx.execute("SELECT trigger_id, member_id FROM reply_triggers ORDER BY rowid").fetchall():
                triggers.decline(tx, row["trigger_id"], row["member_id"], "declined")
        inbox.streams(ROOM, pair=self.pair)
        self.assertEqual(self.steps(), asked)

    def test_the_same_name_marks_and_asks_the_member_for_a_sender_of_this_site_alone(self):
        for name, sender, standing, marked in (("this site", OPERATOR, "shared", ["rivet"]),
                                               ("the other site", OUTSIDE_OPERATOR, None, [])):
            with self.subTest(sender=name):
                with store.transaction(ROOM) as tx:
                    stored = store.append(tx, Message(sender.member_id, sender.role, secrets.token_hex(16),
                                                      "@review please look", standing=standing))
                    deliveries = fanout.stage(tx, stored, sender)
                    named = store.get(tx, stored.seq)["mentions"]
                    opened = [(row["member_id"], row["source"]) for row in tx.execute(
                        "SELECT member_id, source FROM reply_triggers WHERE trigger_seq = ?", (stored.seq,))]
                # The stored message names the member for both senders; only what the name does differs.
                self.assertEqual(named, ["rivet"])
                self.assertLessEqual({"rivet", "moss"}, {row.member_id for row in deliveries})
                self.assertEqual([row.member_id for row in deliveries if row.mentioned], marked)
                self.assertEqual(opened, [(member_id, "mention") for member_id in marked])
        with store.transaction(ROOM) as tx:
            stored = store.append(tx, Message(OPERATOR.member_id, OPERATOR.role, secrets.token_hex(16),
                                              "@north/review please look", standing="shared"))
            self.assertEqual(store.get(tx, stored.seq)["mentions"], [])

    def test_an_old_name_still_asks_the_agent_for_a_sender_of_this_site_alone(self):
        with store.transaction(ROOM) as tx:
            members.set_handle(tx, "rivet", "scout")
        for sender, standing, named in ((OPERATOR, "shared", ["rivet"]), (OUTSIDE_OPERATOR, None, [])):
            with self.subTest(sender=sender.site), store.transaction(ROOM) as tx:
                stored = store.append(tx, Message(sender.member_id, sender.role, secrets.token_hex(16),
                                                  "@review, go on", standing=standing))
                fanout.stage(tx, stored, sender)
                self.assertEqual(store.get(tx, stored.seq)["mentions"], named)
                opened = [row["member_id"] for row in tx.execute(
                    "SELECT member_id FROM reply_triggers WHERE trigger_seq = ?", (stored.seq,))]
                self.assertEqual(opened, named)


class SnapshotKeyTests(unittest.TestCase):
    """The key `exchange` of the stream snapshot, over the fakes of both families."""

    def setUp(self):
        self.gates = FakeRoom()
        self.gates.store.configure(rooms())
        self.gates.store.summary = lambda tx: {"room_generation": "0" * 32, "messages": [], "earlier": None}
        for target, name, value in ((fanout.Audience, "unnamed", lambda tx: False),
                                    (api, "called_members", lambda tx: [])):
            self.enterContext(patch.object(target, name, value))
        self.north, _ = fakes.two_sites()
        self.assertEqual(self.north.inbox.take(ROOM, *self.north.from_partner("message"), pair=self.north.pair),
                         "taken")
        self.read = []  # the rooms that the gate was asked for
        self.answer = self.exchange_snapshot
        self.gates.exchange_snapshot = self.gate

    def exchange_snapshot(self):
        north = self.north
        partner = {"site": north.partner, "slug": north.partner_slug, "label": north.partner_label}
        return north.receipts.snapshot(north.seen.values(), north.streams.values(), north.outbox.rows,
                                       north.border.counts, north.reports, north.now, pair=north.pair,
                                       state=north.state, site_slug=north.site_slug, partner=partner,
                                       removed=north.retention.rows)

    def gate(self, tx):
        self.read.append(tx.room.id)
        return self.answer()

    def snapshot(self, room_id, role="owner"):
        return json.loads(api.snapshot(self.gates, room_id, role))

    def test_the_key_is_there_for_a_room_with_an_exchange_and_absent_in_a_local_room(self):
        expected = self.exchange_snapshot()
        self.assertEqual(fakes.shape_errors(fakes.FIXTURE["snapshot"], expected), [])
        for role in ("owner", "viewer"):
            with self.subTest(role=role):
                local, shared = self.snapshot("desk", role), self.snapshot(ROOM, role)
                self.assertNotIn("exchange", local)
                self.assertEqual(shared["exchange"], expected)
                # Nobody is confirmed without a pairing, so the list of the people is there and empty.
                self.assertEqual(shared["persons"], [])
                self.assertEqual(set(shared) - set(local), {"exchange", "persons"})
        # Nothing of the exchange is read for a local room.
        self.assertEqual(self.read, [ROOM, ROOM])

    def test_a_state_that_cannot_be_read_refuses_the_snapshot_of_that_room_alone(self):
        def refused():
            with self.assertRaises(Refusal) as caught:
                self.snapshot(ROOM)
            self.assertEqual((caught.exception.code, caught.exception.error), UNAVAILABLE)

        for answer in (None, []):
            with self.subTest(answer=answer):
                self.answer = lambda: answer
                refused()
        # Without a gate the family gives the key, and a family that is not built gives none.
        del self.gates.exchange_snapshot
        with patch.object(exchange, "module", side_effect=exchange.NotBuilt("receipts")) as finder:
            self.assertNotIn("exchange", self.snapshot("desk"))
            finder.assert_not_called()
            refused()


if __name__ == "__main__":
    unittest.main()
