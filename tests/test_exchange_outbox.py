"""The outbox of the exchange room and its check for secrets (docs/designs/v05-exchange-room.md).

The room is a real one in a temporary folder, with a real key file, and the partner is the fake South, which holds
the same pairing: what North numbers, South takes. Sites, members and text are invented, and every private value is
made at run time.
"""

import base64
import contextlib
import fcntl
import hashlib
import io
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.exchange import carrier_socket, keys, outbox, records, roster, running
from parlor_room.room import cli, images, store
from parlor_room.room.pipeline import Message, Refusal
from parlor_room.site_config import Profile, RoomConfig, RoomExchange, RoomMember

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, NOW, ROOM


# What may stand in no envelope: it is part of the names that belong to this site only.
MARK = "stays-here"
AGENT, OPERATOR = MARK + "-session", "operator"
MEMBERS = (AGENT, OPERATOR)
# The agent has the ID of its roster row. The operator has the keyed one of the pairing: `OutboxCase.crossing`.
CROSSING = {AGENT: "5d2e9a41c07b"}
SECOND_PAIR = "00ff" * 4


class OutboxCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="outbox-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = NOW
        clock = patch.object(store, "CLOCK", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(store.configure, ())
        # The store would make the whole exchange family for a room with the block, and the family is not all
        # built yet: the hook is held, and the test makes the tables it needs from the record of each table.
        hook = patch.object(store.Exchange, "ensure_schema", lambda tx: None)
        hook.start()
        self.addCleanup(hook.stop)
        self.member_value, self.device_value = secrets.token_hex(32), secrets.token_urlsafe(32)
        member = RoomMember(AGENT, "review", hashlib.sha256(self.member_value.encode()).hexdigest(),
                            label=MARK + " label", profile=Profile(name="Juniper " + MARK))
        self.north, self.south = fakes.two_sites()
        self.room = RoomConfig(ROOM, "North and South", str(self.folder / MARK / "exchange.sqlite3"),
                               str(self.folder / "member.sock"), (member,), kind="shared",
                               exchange=RoomExchange(self.north.site_slug,
                                                     FIXTURE["socket"]["need"]["answer"]["repository"],
                                                     str(self.folder / "pair"), str(self.folder / "carrier.sock"),
                                                     os.getuid(), self.north.label))
        self.check = outbox.SecretCheck(digests=[hashlib.sha256(self.device_value.encode()).hexdigest()])
        # The real key file of the room, and the fake sites hold the pair of it: one pairing runs the whole test.
        self.keys = keys.Keys(self.room.exchange.pair_file, ROOM, self.north.site_slug, self.north.label,
                              clock=lambda: self.now)
        self.keys.invite()
        self.north.pair = self.south.pair = self.keys.record()["pair"]
        self.start()
        with self.tx() as tx:
            for name in ("exchange_partner", "exchange_seen", "exchange_members"):
                table = records.TABLES[name]
                tx.execute(f"CREATE TABLE {name} ({', '.join(table.columns)}, PRIMARY KEY ({', '.join(table.primary)}))")

    def start(self):
        """What a start of the server does: nothing is remembered but the file."""
        store.configure((self.room,))
        with self.tx() as tx:
            outbox.ensure_schema(tx)

    def tx(self):
        return store.transaction(ROOM)

    def insert(self, name, row):
        with self.tx() as tx:
            tx.execute(f"INSERT OR REPLACE INTO {name} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values()))

    def partner(self, confirmed=1, formats=(1,), features=()):
        self.insert("exchange_partner", {"pair": self.north.pair, "confirmed": confirmed, "release": "0.5.0",
                                         "formats": json.dumps(formats), "features": json.dumps(features)})

    def crossing(self, member_id):
        """The crossing ID under which a member of North is on its roster."""
        if member_id in CROSSING:
            return CROSSING[member_id]
        return outbox.account_crossing_id(self.north.keys.record(), member_id)

    def member(self, member_id, **changes):
        self.insert("exchange_members", {"pair": self.north.pair, "site": "local",
                                         "crossing_id": self.crossing(member_id), "member_id": member_id,
                                         "rev": 2, "confirmed_rev": 2, "state": "confirmed",
                                         "role": "agent" if member_id == AGENT else "operator", **changes})

    def outside(self, seq, n, **changes):
        """The row of a message that came from the partner."""
        self.insert("exchange_seen", {"pair": self.north.pair, "origin": self.north.partner, "epoch": 1, "n": n,
                                      "type": "message", "hop": 1, "verdict": "taken", "seq": seq, **changes})

    def confirm(self, through=None):
        """The first Confirm of North, in the order of the design: the cursor first, and then the key file."""
        self.north.state = "accepted"
        with self.tx() as tx:
            stored = outbox.confirm(tx, self.north.keys.record(), through)
        self.north.state = "confirmed"
        return stored

    def decided(self, *confirmed):
        """The statement of the partner that confirms these members of North at their first revision."""
        with self.tx() as tx:
            roster.Roster(tx, self.north.pair).receive({
                "members": [], "takes": None,
                "confirmed": [{"id": self.crossing(member_id), "rev": 2} for member_id in confirmed]})

    def pair_up(self):
        self.confirm()
        self.partner()
        for member_id in MEMBERS:
            self.member(member_id)

    def post(self, body="The draft is ready.", sender=OPERATOR, role=None, **fields):
        role = role or ("operator" if sender == OPERATOR else "agent")
        with self.tx() as tx:
            return store.append(tx, Message(sender, role, secrets.token_hex(16), body, **fields)).seq

    def export(self):
        with self.tx() as tx:
            return [tuple(place) for place in outbox.export(tx, self.north.keys.record(), self.check)]

    def number(self, kind, **fields):
        with self.tx() as tx:
            return outbox.number(tx, self.north.keys.record(), kind, fields)

    def hello(self):
        return {"label": self.north.label, "site_slug": self.north.site_slug, "release": "0.5.0", "formats": [1],
                "features": []}

    def rows(self, pair=None, after=(0, 0)):
        with self.tx() as tx:
            return outbox.envelopes(tx, pair or self.north.pair, after)

    def payloads(self):
        return [json.loads(row["line"]) for row in self.rows()]

    def outbound(self):
        with self.tx() as tx:
            return outbox.outbound(tx, self.north.pair)

    def need(self):
        with self.tx() as tx:
            return outbox.need(tx, self.north.keys.record())

    def published(self, through, rewrite=None):
        return outbox.mark_published(ROOM, through, rewrite, pair=self.north.pair)

    def stored(self):
        """Every row of the outbox and of the cursor, as a call that raises must leave them."""
        with self.tx() as tx:
            rows = [dict(row) for row in tx.execute("SELECT * FROM exchange_outbox ORDER BY epoch, n")]
            marks = [dict(row) for row in tx.execute("SELECT * FROM exchange_cursor ORDER BY key")]
        return (rows, marks)

    def assert_south_takes(self, rows):
        # South confirmed the operator entry that North states. Its ID is made for each pairing, so no fixture has it.
        entry = next(row for row in self.south.roster.rows if row["role"] == "operator")
        entry["crossing_id"] = self.crossing(OPERATOR)
        for row in rows:
            with self.subTest(n=row["n"]):
                self.assertEqual(self.south.inbox.take(ROOM, self.north.site, *(row[name] for name in
                                                                                records.OUT_FILE_FIELDS),
                                                       pair=self.south.pair), "taken")


class RestartTests(OutboxCase):
    def test_a_stop_after_each_write_leaves_one_number_and_the_same_bytes(self):
        self.pair_up()
        first, second = self.post("One."), self.post("Two.", AGENT)
        self.start()                                            # after W1: the messages are stored
        with self.assertRaises(InterruptedError), self.tx() as tx:
            self.assertEqual(len(outbox.export(tx, self.north.keys.record(), self.check)), 2)
            raise InterruptedError                              # inside W2: all of it, or none
        self.start()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.export(), [(1, 1), (1, 2)])
        stored = self.rows()
        self.now += 60
        self.start()                                            # after W2: nothing is built again
        self.assertEqual(self.export(), [])
        self.assertEqual(self.rows(), stored)
        self.assertEqual(self.outbound(), {str(seq): {"state": "queued"} for seq in (first, second)})
        self.assertEqual([payload["body"] for payload in self.payloads()], ["One.", "Two."])
        self.assert_south_takes(stored)

    def test_a_second_pairing_starts_at_its_own_first_number(self):
        self.pair_up()
        self.post("For the first pairing.")
        self.outside(self.post("From the first partner.", AGENT), 1)
        self.export()
        before, first_pair = self.rows(), self.north.pair
        self.north, self.south = fakes.two_sites()
        self.north.pair = self.south.pair = SECOND_PAIR
        self.pair_up()
        self.assertEqual(self.export(), [])                     # nothing from before the pairing
        self.post("For the second pairing.")
        self.assertEqual(self.export(), [(1, 1)])
        self.assertEqual([payload["body"] for payload in self.payloads()], ["For the second pairing."])
        self.assertEqual(self.rows(first_pair), before)
        self.assert_south_takes(self.rows())


class ConfirmTests(OutboxCase):
    def test_only_hello_before_both_confirmed_and_nothing_after_a_cut(self):
        roster = {"members": [], "confirmed": [], "takes": None}
        self.north.state = "accepted"
        self.post("Before the pairing.")
        self.assertEqual((self.number("roster", **roster), self.export()), (None, []))
        self.assertEqual(self.number("hello", **self.hello(), confirmed=False), (1, 1))
        self.confirm()
        for member_id in MEMBERS:
            self.member(member_id)
        self.post("After the Confirm here.")
        for confirmed in (None, 0):                             # no hello of the partner yet, then one without Confirm
            if confirmed is not None:
                self.partner(confirmed)
            with self.subTest(partner=confirmed):
                self.assertEqual((self.number("roster", **roster), self.export()), (None, []))
        self.partner()
        self.assertEqual(self.number("roster", **roster), (1, 2))
        self.assertEqual(self.export(), [(1, 3)])               # what waited is sent, and nothing from before
        self.assertEqual(self.payloads()[-1]["body"], "After the Confirm here.")
        self.assert_south_takes(self.rows())
        self.north.keys.cut()
        self.keys.cut()                                          # the real key file says so too
        self.post("After the cut.")
        self.assertEqual((self.number("hello", **self.hello(), confirmed=True), self.export()), (None, []))
        with self.assertRaises(records.StalePair):
            self.published((1, 3))
        self.assertEqual(len(self.rows()), 3)

    def test_the_first_confirm_moves_the_cursor_once(self):
        newest = self.post()
        self.assertEqual(self.confirm(newest), newest)
        later = self.post()
        # A restart finishes the same intent; also another number changes nothing any more.
        self.assertEqual((self.confirm(newest), self.confirm(later)), (newest, newest))
        self.north.pair = SECOND_PAIR                           # confirmed, and its cursor is lost
        with self.tx() as tx, self.assertRaises(ValueError):
            outbox.confirm(tx, self.north.keys.record())

    def test_a_key_change_loses_no_message(self):
        self.pair_up()
        self.post("In the old epoch.")
        self.export()
        self.post("Stored before the Confirm.")
        self.north.keys.rekey()

        def start_epoch():
            with self.tx() as tx:
                return outbox.start_epoch(tx, self.north.keys.record(), self.hello())
        self.assertEqual(start_epoch(), (2, 1))
        stored = self.rows()
        self.post("Stored during the change.")
        self.start()
        self.assertEqual(start_epoch(), (2, 1))                 # the restart resumes, with the same one hello
        self.assertEqual((self.export(), self.number("hello", **self.hello(), confirmed=True)), ([], None))
        self.assertEqual(self.rows(), stored)
        self.north.keys.switch(self.north.pair, 2, 0, settled=0)
        self.assertEqual(self.export(), [(2, 2), (2, 3)])
        hello, *chat = self.payloads()[1:]
        self.assertEqual((hello["type"], hello["confirmed"], hello["prev_last"]), ("hello", True, 1))
        self.assertEqual([payload["body"] for payload in chat],
                         ["Stored before the Confirm.", "Stored during the change."])
        for row in self.rows():
            self.assertEqual(row["mac"], self.north.seal(self.north.site, row["epoch"], row["line"]))


class ContentTests(OutboxCase):
    def test_only_chat_of_confirmed_local_members_of_this_room(self):
        self.pair_up()
        self.outside(self.post("Taken from outside.", AGENT), 1)
        self.outside(self.post("Of an earlier pairing.", AGENT), 1, pair=SECOND_PAIR)
        self.post("From an outside sender.", "out." + CROSSING[AGENT])
        self.post("A note.", AGENT, kind="note")
        self.post("A notice.", AGENT, kind="notice")
        self.post("From nobody on the roster.", "session-kite")
        self.assertEqual((self.export(), self.outbound()), ([], {}))
        self.decided(OPERATOR)
        for changes in ({"confirmed_rev": 1}, {"confirmed_rev": None}, {"state": "proposed"}, {"state": "withdrawn"},
                        {"site": "outside"}, {"pair": SECOND_PAIR}):
            with self.subTest(member=changes):
                with self.tx() as tx:
                    tx.execute("DELETE FROM exchange_members WHERE member_id = ?", (AGENT,))
                self.member(AGENT, name="Juniper", **changes)
                seq = self.post(sender=AGENT)
                self.assertEqual(self.export(), [])
                # The name of the statement, or the one in the room for a member that is not on the list.
                name = ("Juniper" if "confirmed_rev" in changes or changes.get("state") == "proposed"
                        else "Juniper " + MARK)
                self.assertEqual(self.outbound().get(str(seq)),
                                 {"state": "not_sent", "why": "not_confirmed", "name": name})
        self.member(AGENT)
        self.decided(AGENT)
        self.post(sender=AGENT)
        self.assertEqual(self.export(), [(1, 1)])
        with self.tx() as tx, self.assertRaises(ValueError):
            outbox.export(tx, {**self.north.keys.record(), "room": "desk"}, self.check)

    def test_only_a_chat_line_of_a_member_off_the_list_says_that_it_stayed(self):
        self.confirm()
        self.partner()
        self.member(OPERATOR)
        self.decided(OPERATOR)
        own = self.post("Of a member off the list.", AGENT)
        self.outside(self.post("Taken from outside.", AGENT), 1)
        self.post("From an outside member.", "out." + CROSSING[AGENT])
        self.post("A note.", AGENT, kind="note")
        self.post("A notice.", AGENT, kind="notice")
        self.post("From nobody of this site.", "session-kite")
        self.assertEqual(self.export(), [])
        self.assertEqual(self.outbound(), {
            str(own): {"state": "not_sent", "why": "not_confirmed", "name": "Juniper " + MARK}})
        self.post("Of a stated member.")
        self.assertEqual(self.export(), [(1, 1)])

    def test_the_wait_of_the_first_day_never_comes_back(self):
        def state_all(rev):
            for member_id in MEMBERS:
                self.member(member_id, name="Juniper", rev=rev, confirmed_rev=None, state="proposed")

        # The next statement of the partner drops the confirmation, or the names change; a pass came before, or none.
        for pair, pass_between, dropped in (
                (SECOND_PAIR, True, True), ("11ee" * 4, False, False), ("22dd" * 4, False, True)):
            with self.subTest(pass_between=pass_between, dropped=dropped):
                self.north, self.south = fakes.two_sites()
                self.north.pair = self.south.pair = pair
                self.confirm()
                self.partner()
                state_all(2)
                self.decided(OPERATOR)
                if pass_between:
                    self.assertEqual(self.export(), [])
                state_all(3)
                if dropped:
                    self.decided()
                passed_over = [self.post(sender=member_id) for member_id in MEMBERS]
                self.assertEqual(self.export(), [])
                self.assertEqual(self.outbound(), {
                    str(seq): {"state": "not_sent", "why": "not_confirmed", "name": "Juniper"} for seq in passed_over})
                self.member(OPERATOR, name="Juniper", rev=3, confirmed_rev=3)
                self.post("After the new confirmation.")
                self.assertEqual(self.export(), [(1, 1)])
                self.assertEqual([payload["body"] for payload in self.payloads()], ["After the new confirmation."])

    def test_an_envelope_holds_its_fields_and_nothing_else_of_the_room(self):
        self.pair_up()
        with_image = self.post("With an image.")
        with self.tx() as tx:
            image = images.save(tx, MARK, secrets.token_hex(16),
                                SimpleNamespace(type="image/png", width=1, height=1), MARK.encode())
            tx.execute("UPDATE images SET seq = ? WHERE image_id = ?", (with_image, image["image_id"]))
        from_south = self.post("A question.", "out." + CROSSING[AGENT])
        self.outside(from_south, 7)
        action = "k-" + secrets.token_hex(16)
        self.post("Reading it.", AGENT, kind="working", for_seq=from_south)
        self.post("Reading that.", AGENT, kind="working", for_seq=with_image)
        self.post("Done.", AGENT, ref_kind="record", ref_id="card-12", outcome="uncertain", outcome_key=action)
        written, self.now = self.now, self.now + 3600           # the server was away for an hour
        self.assertEqual(len(self.export()), 4)
        picture, outside, own, done = self.payloads()
        self.assertEqual(picture["image"], {"withheld": True})
        self.assertEqual((picture["seen"], outside["seen"]), ({"epoch": 1, "n": 0}, {"epoch": 1, "n": 7}))
        self.assertEqual(outside["for"], {"origin": self.north.partner, "epoch": 1, "n": 7})
        self.assertEqual(own["for"], {"origin": self.north.site, "epoch": 1, "n": 1})
        self.assertEqual((done["ref"], done["outcome"]),
                         ({"kind": "record", "id": "card-12"}, {"state": "uncertain", "key": action}))
        self.assertEqual([payload["sender"] for payload in (picture, done)],
                         [self.crossing(OPERATOR), CROSSING[AGENT]])
        self.assertEqual({payload["sent"] for payload in self.payloads()}, {written})
        for row in self.rows():
            self.assertNotIn(MARK.encode(), row["line"])
        # South refuses every field that the contract does not have.
        self.assert_south_takes(self.rows())

    def test_a_statement_with_other_fields_is_refused(self):
        self.pair_up()
        for kind, fields in (("receipt", {}), ("tombstone", {"target": {"epoch": 1, "n": 1}, "hop": 1}),
                             ("message", {"body": "Past the check."}), ("gone", {}), ("halt", {})):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.number(kind, **fields)
        self.assertEqual(self.rows(), [])


class UnsentTests(OutboxCase):
    def test_what_looks_like_a_secret_stays_here(self):
        in_file, in_json = secrets.token_hex(16), secrets.token_hex(16)
        plain, structured = self.folder / "sign-in.txt", self.folder / "sign-in.json"
        plain.write_text(f"NAME={in_file}\n")
        structured.write_text(json.dumps({"account": {"value": in_json}}))
        self.check = outbox.SecretCheck((plain, structured), self.check.digests)
        self.pair_up()
        self.north.keys.rekey()                                 # the pending epoch has a value of its own
        record, run = self.north.keys.record(), "a1" * 20
        table = {
            "the pairing": record["secret"], "in capitals": record["secret"].upper(),
            "the local value": record["local_secret"], "the pending epoch": record["next"]["secret"],
            "an invitation": records.INVITATION_PREFIX + "x" * 8, "a member": self.member_value,
            "a device": self.device_value, "inside a longer run": "x" + self.device_value + "x",
            "a line of a file": in_file, "a value of a JSON file": in_json,
            "a GitHub shape": "gh" + "p_" + run, "a provider shape": "s" + "k-" + run,
            "a private block": "-----BEGIN " + "RSA PRIVATE" + " KEY-----"}
        for name, value in table.items():
            with self.subTest(name):
                seq = self.post(f"Look: {value} is it.")
                self.assertEqual(self.export(), [])
                self.assertEqual(self.outbound()[str(seq)], {"state": "not_sent", "why": "secret"})
        in_reference = self.post("See the card.", ref_kind="record", ref_id=self.member_value)
        self.assertEqual(self.export(), [])
        sent = self.post("The value is in the usual place.")
        self.assertEqual(self.export(), [(1, 1)])               # what stayed took no number
        self.start()
        self.assertEqual(self.export(), [])
        states = self.outbound()
        self.assertEqual(states.pop(str(sent)), {"state": "queued"})
        self.assertEqual(states[str(in_reference)], {"state": "not_sent", "why": "secret"})
        self.assertEqual(len(states), len(table) + 1)
        self.assertEqual({state["state"] for state in states.values()}, {"not_sent"})

    def test_a_hello_and_a_roster_with_a_secret_take_no_number(self):
        self.pair_up()
        private = records.INVITATION_PREFIX + "x" * 8
        member = {"id": CROSSING[AGENT], "rev": 1, **dict.fromkeys(records.ROSTER_MEMBER_FIELDS[2:]), "role": "agent"}
        for field in ("name", "handle"):
            with self.subTest(field):
                self.assertIsNone(self.number("roster", members=[{**member, field: private}], confirmed=[], takes=None))
        with self.subTest("label"):
            self.assertIsNone(self.number("hello", **{**self.hello(), "label": private}, confirmed=True))
        self.north.keys.rekey()
        before = self.stored()
        with self.subTest("a key change"), self.assertRaises(Refusal), self.tx() as tx:
            outbox.start_epoch(tx, self.north.keys.record(), {**self.hello(), "label": private})
        self.assertEqual((self.rows(), self.stored()), ([], before))

    def test_a_check_that_cannot_run_settles_nothing(self):
        path = self.folder / "sign-in.txt"
        self.check = outbox.SecretCheck([path])
        self.pair_up()
        self.post()
        with self.assertRaises(Refusal) as refused:
            self.export()
        self.assertEqual((refused.exception.code, refused.exception.error), (503, "exchange_unavailable"))
        self.assertEqual((self.rows(), self.outbound()), ([], {}))
        path.write_text("")
        self.assertEqual(self.export(), [(1, 1)])

    def test_nothing_is_sent_that_the_partner_does_not_read(self):
        self.pair_up()
        not_read = {"state": "not_sent", "why": "unsupported"}
        with patch.dict(outbox.FEATURES, {"ref": "references"}):
            for name, formats, features, reference, expected in (
                    ("another format", [2], [], False, not_read),
                    ("a feature it does not list", [1], ["other"], True, not_read),
                    ("a feature that is not used", [1], [], False, {"state": "queued"}),
                    ("a feature it lists", [1, 2], ["references"], True, {"state": "queued"})):
                with self.subTest(name):
                    self.partner(formats=formats, features=features)
                    seq = self.post(**({"ref_kind": "record", "ref_id": "card-12"} if reference else {}))
                    self.export()
                    self.start()
                    self.assertEqual(self.outbound()[str(seq)], expected)
        self.assertEqual([row["n"] for row in self.rows()], [1, 2])


class CarrierTests(OutboxCase):
    def test_a_removal_asks_for_a_rewrite_until_the_newest_is_published(self):
        self.pair_up()
        for body in ("One.", "Two.", "Three."):
            self.post(body)
        self.export()
        self.assertEqual(self.need(), {"out_after": {"epoch": 1, "n": 0}, "oldest": {"epoch": 1, "n": 1},
                                       "rewrite": None, "resume": 0})
        self.assertTrue(self.published((1, 2)))
        self.assertEqual([state["state"] for state in self.outbound().values()], ["published", "published", "queued"])

        def remove(n):
            with self.tx() as tx:
                return outbox.remove(tx, self.north.keys.record(), (1, n))
        self.assertTrue(remove(1))
        self.assertEqual(self.need()["rewrite"], 1)
        self.assertTrue(remove(2))                              # while the first rewrite is on its way
        self.published((1, 3), 1)
        self.assertEqual((self.need()["rewrite"], self.need()["out_after"]), (2, {"epoch": 1, "n": 3}))
        self.start()
        self.assertEqual((remove(1), remove(9), self.need()["rewrite"]), (False, False, 2))
        self.published((1, 3), 2)
        self.assertIsNone(self.need()["rewrite"])
        self.assertEqual([(payload["n"], payload["type"], payload.get("body")) for payload in self.payloads()],
                         [(1, "gone", None), (2, "gone", None), (3, "message", "Three.")])
        self.assertEqual(len(self.outbound()), 1)
        self.assert_south_takes(self.rows())

    def test_an_outbox_of_an_earlier_build_is_upgraded_once(self):
        self.pair_up()
        seq = self.post("One.")
        self.export()
        with self.tx() as tx:
            for name in ("gone_line", "gone_mac"):
                tx.execute(f"ALTER TABLE exchange_outbox DROP COLUMN {name}")
            tx.execute("UPDATE exchange_cursor SET value = ? WHERE key = 'oldest'",
                       (json.dumps({"epoch": 1, "n": 2}),))
        self.start()
        self.post("Two.")
        self.export()
        self.start()
        rows, marks = self.stored()
        self.assertEqual([row["gone_line"] is not None for row in rows], [False, True])
        self.assertEqual({row["key"]: row["value"] for row in marks}["legacy_exported_through"], seq)

    def test_the_envelopes_after_one_place_come_in_order(self):
        self.pair_up()
        for _ in range(3):
            self.post()
        self.export()
        with self.tx() as tx:
            page = outbox.envelopes(tx, self.north.pair, (1, 1), 1)
        self.assertEqual([(row["epoch"], row["n"]) for row in page], [(1, 2)])
        self.assertEqual(set(page[0]), set(records.OUT_FILE_FIELDS))
        self.assertEqual([row["n"] for row in self.rows(after=(1, 1))], [2, 3])

    def test_clearing_a_habit_stop_raises_both_numbers(self):
        self.pair_up()
        with self.tx() as tx:
            outbox.raise_by_one(tx, self.north.pair, "resume", "rewrite")
        self.assertEqual((self.need()["resume"], self.need()["rewrite"]), (1, 1))


class SocketCallsTests(OutboxCase):
    """The three calls of the carrier socket, on the real store and the real key file of the room."""

    def test_the_page_and_its_end_speak_of_the_numbered_envelopes_alone(self):
        self.north.state = "accepted"
        self.post("Before the pairing.")
        self.assertEqual(self.number("hello", **self.hello(), confirmed=False), (1, 1))
        self.assertEqual(self.export(), [])                      # only the hello may leave

        def pages():
            """The numbers, `more` and the end of a page: whole, of one envelope, and after the first one."""
            answers = [outbox.page(ROOM, records.Position(1, 0), limit, pair=self.north.pair) for limit in (50, 1)]
            answers.append(outbox.page(ROOM, records.Position(1, 1), 50, pair=self.north.pair))
            return [([row["n"] for row in answer["files"]], answer["more"], answer["through"]) for answer in answers]

        self.assertEqual(pages(), [([1], False, {"epoch": 1, "n": 1}), ([1], False, {"epoch": 1, "n": 1}),
                                   ([], False, {"epoch": 1, "n": 1})])
        self.confirm()
        self.partner()
        for member_id in MEMBERS:
            self.member(member_id)
        self.post("After the Confirm here.")
        self.assertEqual(self.export(), [(1, 2)])
        self.assertEqual(pages(), [([1, 2], False, {"epoch": 1, "n": 2}), ([1], True, {"epoch": 1, "n": 2}),
                                   ([2], False, {"epoch": 1, "n": 2})])
        # The shape of one page: the fields of a file, and the bytes of its line.
        file, row = outbox.page(ROOM, records.Position(1, 1), 50, pair=self.north.pair)["files"][0], self.rows()[1]
        self.assertEqual(set(file), set(records.OUT_FILE_FIELDS))
        self.assertEqual((file["epoch"], file["n"], base64.b64decode(file["line"]), file["mac"]),
                         (row["epoch"], row["n"], row["line"], row["mac"]))

    def test_a_page_stops_at_its_size_when_the_count_is_far_off(self):
        self.pair_up()
        for _ in range(24):
            self.post("x" * 8000)
        self.assertEqual(len(self.export()), 24)
        # Only 24 are numbered and the count limit is 50, so only the size can stop this page.
        answer = outbox.page(ROOM, records.Position(1, 0), records.OUT_LIMIT, pair=self.north.pair)
        self.assertLessEqual(len(outbox._wire(answer)), records.OUT_PAGE_BYTES)
        self.assertTrue(answer["more"])
        self.assertLess(len(answer["files"]), 24)

    def test_the_cursor_gives_the_four_keys_of_need(self):
        self.pair_up()
        self.post()
        self.export()
        self.published((1, 1))
        answer = outbox.cursor(ROOM, pair=self.north.pair)
        self.assertEqual(set(answer), {"out_after", "oldest", "rewrite", "resume"})
        self.assertEqual(answer, self.need())
        self.assertEqual((answer["out_after"], answer["oldest"], answer["rewrite"], answer["resume"]),
                         ({"epoch": 1, "n": 1}, {"epoch": 1, "n": 1}, None, 0))

    def test_a_stale_pair_raises_and_the_cut_still_answers_the_cursor(self):
        self.pair_up()
        self.post()
        self.export()
        calls = {"page": lambda: outbox.page(ROOM, records.Position(1, 0), 50, pair=self.north.pair),
                 "cursor": lambda: outbox.cursor(ROOM, pair=self.north.pair),
                 "mark_published": lambda: outbox.mark_published(ROOM, records.Position(1, 1), None,
                                                                 pair=self.north.pair)}
        # (what came to the pairing, and what each call gives: `records.StalePair`, or a key of its answer)
        table = (("the pairing of now", {"page": "files", "cursor": "out_after", "mark_published": True}),
                 ("a cut", {"page": records.StalePair, "cursor": "out_after", "mark_published": records.StalePair}),
                 ("a cut and a new pairing after it", {"page": records.StalePair, "cursor": records.StalePair,
                                                       "mark_published": records.StalePair}))
        for what, expected in table:
            with self.subTest(what):
                if what != "the pairing of now":
                    self.keys.cut()
                if what.startswith("a cut and"):
                    self.keys.invite()                           # a new pairing, with a pair of its own
                for name, call in calls.items():
                    with self.subTest(call=name):
                        if expected[name] is records.StalePair:
                            with self.assertRaises(records.StalePair):
                                call()
                        elif expected[name] is True:
                            self.assertIs(call(), True)
                        else:
                            self.assertIn(expected[name], call())

    def test_each_call_holds_the_lock_of_the_pairing_at_every_row(self):
        self.pair_up()
        self.post()
        self.export()
        lock_file = Path(self.room.exchange.pair_file).with_suffix(".lock")
        execute, held = store.Transaction.execute, []

        def watched(tx, sql, params=()):
            """Before each statement on the rows of the outbox: try the lock, as a cut in another process does."""
            if "exchange_outbox" in sql or "exchange_cursor" in sql:
                with open(lock_file, "r+") as other:
                    try:
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        held.append(False)
                    except BlockingIOError:
                        held.append(True)
            return execute(tx, sql, params)

        for name, values in (("page", (records.Position(1, 0), 50)), ("cursor", ()),
                             ("mark_published", (records.Position(1, 1), 0))):
            with self.subTest(call=name), patch.object(store.Transaction, "execute", watched):
                held.clear()
                getattr(outbox, name)(ROOM, *values, pair=self.north.pair)
                self.assertEqual(set(held), {True})

    def test_published_never_passes_the_newest_numbered_envelope(self):
        # (how many are numbered, the place, whether it is taken)
        cases = [(0, (1, 0), True), (0, (1, 1), False), (0, (2, 0), False),
                 (2, (1, 0), True), (2, (1, 3), False), (2, (2, 0), False), (2, (1, 2), True)]
        self.pair_up()
        numbered = 0
        for count, place, taken in cases:
            with self.subTest(count=count, place=place):
                if count and not numbered:
                    for _ in range(count):
                        self.post()
                    numbered = count
                    self.assertEqual(self.export(), [(1, 1), (1, 2)])
                before = self.stored()
                try:
                    answer = outbox.mark_published(ROOM, records.Position(*place), None, pair=self.north.pair)
                except ValueError:
                    self.assertFalse(taken)
                    self.assertEqual(self.stored(), before)     # a call that raises changes nothing
                else:
                    self.assertTrue(taken)
                    self.assertIs(answer, True)

    def test_a_room_without_an_exchange_is_refused(self):
        # The guard of `_of_now`: an exchange call on a room with no `exchange` block is refused, not an AttributeError.
        plain = RoomConfig("plain", "Plain", str(self.folder / "plain.sqlite3"),
                           str(self.folder / "plain.sock"), (), kind="local")
        store.configure((plain,))
        with self.assertRaises(ValueError):
            outbox.page("plain", records.Position(1, 0), 50, pair=self.north.pair)

    def test_stale_pair_is_the_one_the_socket_imports(self):
        self.assertIs(carrier_socket.StalePair, records.StalePair)


class AccountsTests(OutboxCase):
    """One export of a line of an account of this site, as `running.Running.people` gives the accounts of the site."""

    def site(self, accounts):
        """Register the site of this room with these accounts; `None` is what `people` gives when it cannot read
        the access record."""
        outbox.SITES[ROOM] = SimpleNamespace(people=lambda: accounts)
        self.addCleanup(outbox.SITES.pop, ROOM, None)

    def settled(self):
        """The mark of the export, and every line of this pair that stays here without a number."""
        with self.tx() as tx:
            return (tx.execute("SELECT value FROM exchange_cursor WHERE pair = ? AND key = 'exported_through'",
                               (self.north.pair,)).fetchone()[0],
                    [tuple(row) for row in tx.execute("SELECT seq, why FROM exchange_unsent ORDER BY seq")])

    def test_a_line_of_this_site_waits_while_the_accounts_are_unknown(self):
        self.pair_up()
        self.decided(OPERATOR)                    # the partner confirmed a member of this site once
        person = "kite-account"
        line = self.post("A line of the person.", sender=person, role="operator")
        # (what the site says about its accounts, what the export gives, the mark and the lines that stay)
        table = ((None, Refusal, (0, [])),        # it cannot read the record: nothing is settled, and the line waits
                 ((person,), [], (line, [(line, records.NOT_CONFIRMED)])),   # it may write: it waits for the partner
                 ((), [], (line, [])))            # it read the record: this account is not one of its writers
        for accounts, answer, expected in table:
            with self.subTest(accounts=accounts):
                self.site(accounts)
                with self.tx() as tx:             # the pairing as it was before this line
                    tx.execute("DELETE FROM exchange_unsent")
                    tx.execute("UPDATE exchange_cursor SET value = ? WHERE pair = ? AND key = 'exported_through'",
                               (0, self.north.pair))
                if answer is Refusal:
                    with self.assertRaises(Refusal) as refused:
                        self.export()
                    self.assertEqual((refused.exception.code, refused.exception.error), (503, "exchange_unavailable"))
                else:
                    self.assertEqual(self.export(), answer)
                self.assertEqual(self.settled(), expected)

    def test_the_page_shows_the_line_that_the_export_left_waiting(self):
        """What the snapshot gets of this line while the check cannot run, which is how `api` asks
        `local_outbound`: the pairing of the room, and the reason that the export could not run. The rules of these
        two rows stand as they stood before; the test above holds the new promise, that the line is never passed
        over while the accounts of the site are unknown."""
        self.pair_up()                                # the pairing is confirmed, and its mark stands at seq 0
        person = "kite-account"
        line = self.post("A line of the person.", sender=person, role="operator")
        # (what the site says about its accounts, the rows that the page gets of this line)
        table = (((person,), [{"seq": line, "state": records.WAITING, "why": records.WAITS_FOR_ACCESS}]),
                 ((), []))                            # it read the record: this account is not one of its writers
        for accounts, expected in table:
            with self.subTest(accounts=accounts):
                self.site(accounts)
                with self.tx() as tx:
                    shown = list(outbox.local_outbound(tx, self.north.pair, self.north.keys.record(),
                                                       {"why": records.WAITS_FOR_ACCESS}))
                self.assertEqual(shown, expected)


class PeopleTests(unittest.TestCase):
    """What `running.Running.people` gives the outbox: the accounts that may write here, or None while the site
    cannot read its access record and no account of it is known."""

    def people(self, record, *, private=True, broken=False):
        """One `Running` of a room of this site, with this access record; return what its `people` gives."""
        def read():
            if broken:
                raise OSError("The record cannot be read")
            return record
        room = SimpleNamespace(id=ROOM, exchange=SimpleNamespace(pair_file="/nowhere/pair", site_slug="north",
                                                                 operator_name="Moss"))
        settings = SimpleNamespace(access=SimpleNamespace(private=lambda: private, read=read))
        return running.Running(room, settings).people()

    def test_nobody_may_write_is_said_only_when_the_record_was_read(self):
        record = {"accounts": [{"id": "kite", "role": "operator"}, {"id": "pebble", "role": "operator"},
                               {"id": "moss", "role": "viewer"}]}
        # (the record, whether it is private, whether it cannot be read, what `people` gives)
        table = ((record, True, False, ["kite", "pebble"]),
                 (record, False, False, None),        # not private: nothing of it is read
                 (None, True, False, None),           # no record at all
                 (record, True, True, None))          # it cannot be read
        for access, private, broken, expected in table:
            with self.subTest(private=private, broken=broken):
                self.assertEqual(self.people(access, private=private, broken=broken), expected)


class MemberStopTests(unittest.TestCase):
    """The member command says to stop when the room ends its work. It stands here: the card of this change holds
    one test file."""

    def refused(self, code, error):
        """Run one command whose answer is this refusal; return its status and its standard error."""
        def stop(_args):
            raise cli.Refused(code, error)
        with contextlib.redirect_stderr(said := io.StringIO()):
            status = cli.run(SimpleNamespace(verb="post", action=stop))
        return status, said.getvalue()

    def test_a_refusal_that_ends_the_work_says_to_stop(self):
        # (what the room answers, whether the line says to stop)
        table = (((403, "muted"), True), ((403, "member_not_active"), True), ((409, "trigger_cancelled"), True),
                 ((409, "trigger_consumed"), False), ((429, "reply_rate_limited"), False))
        for (code, error), says in table:
            with self.subTest(error=error):
                status, said = self.refused(code, error)
                self.assertEqual((status, f"{code} {error}" in said), (1, True))
                self.assertEqual("stop" in said, says)


if __name__ == "__main__":
    unittest.main()
