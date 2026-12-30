"""Exchange startup and passes over a temporary room, access record and pairing."""

import contextlib
import io
import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import exchange
from parlor_room.exchange import api, api_members, carrier_socket, envelope, inbox, keys, records, running
from parlor_room.room import catalog, members, service, store
from parlor_room.room.pipeline import Message
from parlor_room.routes import Request
from parlor_room.sessions import Settings
from parlor_room.site_config import Profile, RoomConfig, RoomExchange, RoomMember
from parlor_room.version import version


def configure(folder, socket_folder=None):
    settings = Settings(dict(binds=["127.0.0.1"], port=0, hosts=["parlor-room.test"], clients=["127.0.0.1/32"],
                             access_file=str(folder / "access.json"), sessions=[]))
    block = RoomExchange("north", "shared", str(folder / "pair"),
                         str((socket_folder or folder) / "running.sock"), os.getuid(), "Moss")
    agent = RoomMember("scout", "review", secrets.token_hex(32), profile=Profile("Scout", "blue"))
    room = RoomConfig("exchange", "Exchange", str(folder / "data" / "room.db"), str(folder / "room.sock"),
                      (agent,), kind="shared", exchange=block)
    settings.rooms = (room,)
    store.configure(settings.rooms)
    # A site that serves has an access record. Without one no line of the exchange may leave.
    settings.access.issue()
    return settings


class RunningTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        self.folder = folder
        self.settings = configure(folder)
        self.addCleanup(store.configure, ())
        self.room = self.settings.rooms[0].id
        self.file = keys.Keys(folder / "pair", self.room, "north", "Moss")
        self.other = keys.Keys(folder / "other", self.room, "south", "Kite")
        self.path = folder / "running.sock"
        self.sent = 0       # the envelopes of the partner

    def send(self, kind, **fields):
        """The next envelope of the partner, sealed with its own key file and taken by the real inbox."""
        row = self.other.record()
        self.sent += 1
        offer = envelope.build(keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1),
                               dict(v=records.CONTRACT_VERSION, pair=row["pair"], origin=row["site"], epoch=1,
                                    n=self.sent, type=kind, sent=int(store.CLOCK()), **fields))
        self.assertEqual(inbox.take(self.room, *offer, pair=row["pair"]), "taken")

    def hello(self):
        self.send("hello", label="Kite", site_slug="south", release="1", formats=[records.CONTRACT_VERSION],
                  features=[], confirmed=True, prev_last=0)

    def stated(self):
        return [line for line in self.lines() if line["type"] == "roster"][-1]["members"]

    def confirm_stated(self):
        """The partner confirms every member that this site stated last."""
        self.send("roster", members=[], takes=None,
                  confirmed=[{name: member[name] for name in ("id", "rev")} for member in self.stated()])

    def say(self, *texts):
        with store.transaction(self.room) as tx:
            for text in texts:
                store.append(tx, Message("scout", "agent", secrets.token_hex(16), text))

    def offer_from(self, file, kind="hello", **fields):
        """One envelope of another site that took the same invitation, sealed with its own key file."""
        row = file.record()
        return envelope.build(keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1),
                              dict(v=records.CONTRACT_VERSION, pair=row["pair"], origin=row["site"], epoch=1,
                                   n=1, type=kind, sent=int(store.CLOCK()), **fields))

    def bodies(self):
        """The body of every message envelope of the partner, in order."""
        return [line["body"] for line in self.lines() if line["type"] == "message"]

    def run_site(self):
        return carrier_socket.running(self.settings)

    def lines(self):
        with store.transaction(self.room) as tx:
            return [json.loads(row[0]) for row in tx.execute(
                "SELECT line FROM exchange_outbox WHERE pair=? ORDER BY epoch,n", (self.file.record()["pair"],))]

    def test_late_pairing_and_reports_follow_the_current_pair(self):
        with self.run_site():
            site = api.running(self.room)
            self.assertIsNone(api.running("desk"))
            socket = carrier_socket.CarrierSocket(carrier_socket.Site(site), self.path, os.getuid())

            def ask(**request):
                return socket.answer(json.dumps(request).encode())

            self.assertEqual(ask(type="need"), {"error": "unavailable"})
            for state in ("invited", "accepted"):
                with self.subTest(state=state):
                    if state == "invited":
                        self.file.invite()
                    else:
                        self.file.accept(self.other.invite())
                    self.assertFalse(site.reports)
                    self.assertFalse(site.habit_broken)
                    answer = ask(type="need")
                    self.assertEqual(set(answer), set(records.NEED_FIELDS))
                    self.assertEqual(answer["state"], state)
                    self.assertEqual(ask(type="need"), answer)
                    self.assertEqual([(r["n"], r["type"], r["confirmed"]) for r in self.lines()], [(1, "hello", False)])
                    for action in ("fetch", "push", None):
                        results = {k: dict(at=1, detail=None, result="habit_broken" if k == action else "ok")
                                   for k in ("fetch", "push")}
                        self.assertTrue(ask(type="status", api=records.API_VERSION, pair=site.pair,
                                            rewrite_supported=True, **results)["ok"])
                        self.assertEqual(api.carrier(site)["habit_broken"], bool(action))
                        self.assertEqual(len(site.reports), 1)
                    self.file.cut()
        self.assertFalse(self.path.exists())
        self.assertIsNone(api.running(self.room))

    def test_bad_pairing_stops_start(self):
        self.file.invite()
        self.file.file.path.chmod(0o644)
        with self.assertRaises(PermissionError), self.run_site():
            self.fail()
        self.assertIsNone(api.running(self.room))
        self.assertFalse(self.path.exists())

    def pending(self):
        self.file.accept(self.other.invite())
        row = self.file.record()

        def interrupt(*args):
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.file.confirm(row["pair"], row["revision"], through=0, apply=interrupt)
        return row

    def test_confirmation_survives_failed_room_write_and_waits_for_partner(self):
        self.pending()
        with store.transaction(self.room) as tx:
            tx.execute("CREATE TRIGGER reject BEFORE INSERT ON exchange_outbox BEGIN SELECT RAISE(ABORT,'stop'); END")
        with self.assertRaises(sqlite3.IntegrityError), self.run_site():
            self.fail()
        self.assertIsNotNone(self.file.intent_record())
        self.assertEqual(self.file.record()["state"], "accepted")
        with store.transaction(self.room) as tx:
            tx.execute("DROP TRIGGER reject")
        with self.run_site():
            site = api.running(self.room)
            self.assertEqual(site.state, "confirmed")
            site.need()
            self.assertEqual([r["type"] for r in self.lines()], ["hello"])
            self.hello()
            site.need()
            self.assertEqual([r["type"] for r in self.lines()], ["hello", "roster"])

    def test_the_room_service_runs_the_exchange_over_the_room_of_the_catalog(self):
        # The carrier is another program with a card of its own: the server only checks that its files are there.
        self.enterContext(patch.object(exchange, "MODULES", tuple(
            name for name in exchange.MODULES if name not in ("carrier", "carrier_git"))))
        self.pending()
        self.settings.access.issue()
        # Nothing opened the database yet: the start makes the tables of the exchange and finishes the Confirm.
        with service.running(self.settings):
            site = api.running(self.room)
            self.assertEqual((site.state, [line["type"] for line in self.lines()]), ("confirmed", ["hello"]))
            self.hello()
            site.need()
            self.confirm_stated()
            # A change of the room on the page gives the store a new record of it.
            row = catalog.Catalog.current.rename(self.room, 1, "Another name")
            self.say("crossing")
            site.need()
            self.assertEqual([line.get("body", line["type"]) for line in self.lines()], ["hello", "roster", "crossing"])
            with store.transaction(self.room) as tx:
                self.assertEqual((tx.room.kind, tx.room.exchange), ("shared", self.settings.rooms[0].exchange))
            catalog.Catalog.current.delete(self.room, row.revision, False)
            self.assertIsNone(service.closed(self.room))
        # The block of a room that the page deleted stops no start.
        with service.running(self.settings):
            self.assertIsNone(api.running(self.room))
            self.assertFalse(self.path.exists())

    def test_start_and_next_pass_use_current_accounts_and_profiles(self):
        row = self.pending()
        self.hello()
        with self.run_site():
            site = api.running(self.room)
            self.assertEqual([r["type"] for r in self.lines()], ["hello", "roster"])
            self.settings.access.issue()
            with store.transaction(self.room) as tx:
                members.set_profile(tx, "scout", "Rivet", None, None)
            site.need()
            site.need()
            lines = self.lines()
            self.assertEqual([r["type"] for r in lines], ["hello", "roster", "roster"])
            self.assertEqual({r["role"]: r["name"] for r in lines[-1]["members"]},
                             {"agent": "Rivet", "operator": "Moss"})
            self.assertEqual(set(lines[-1]["takes"]), set(records.TAKES_FIELDS))
            self.assertNotIn(self.settings.access.read()["accounts"][0]["id"], json.dumps(lines))
            crossing = secrets.token_hex(6)
            self.send("roster", confirmed=[], takes=None,
                      members=[dict(id=crossing, rev=1, role="operator", handle=None, name="Kite", look=None,
                                    kind=None, provider=None, model=None)])
            site.need()
            self.assertEqual(self.lines()[-1]["confirmed"], [dict(id=crossing, rev=1)])
            for shown in (False, True):
                with self.subTest(show_limits=shown):
                    with store.transaction(self.room) as tx:
                        tx.execute("INSERT OR REPLACE INTO exchange_settings (key,value) VALUES ('show_limits',?)",
                                   (int(shown),))
                    site.need()
                    self.assertEqual(self.lines()[-1]["takes"] is not None, shown)

    def test_only_a_deleted_account_leaves_the_stated_list(self):
        self.pending()
        self.hello()
        access = self.settings.access
        access.issue()
        access.change(lambda record: record["accounts"].extend(
            [dict(label="Kite", role="operator"), dict(label="Juniper", role="viewer")]))
        away = access.path.with_name("away")

        def edit(**change):
            access.change(lambda record: next(
                row for row in record["accounts"] if row["label"] == "Kite").update(change))

        def people():
            return {member["id"] for member in self.stated() if member["role"] == "operator"}

        with self.run_site():
            site = api.running(self.room)
            both = people()
            self.assertEqual(len(both), 2)      # an account that never could write is not stated
            self.confirm_stated()
            count = len(self.lines())
            for name, change in (("disabled", lambda: edit(enabled=False)), ("viewer", lambda: edit(role="viewer")),
                                 ("back", lambda: edit(role="operator", enabled=True))):
                with self.subTest(name):
                    change()
                    site.need()
                    self.assertEqual(self.lines()[count:], [])
            # Without a trusted access file nobody is withdrawn, and a message waits for the check of its text.
            for name, spoil in (("missing", lambda: None), ("damaged", lambda: access.path.write_text("[]"))):
                with self.subTest(name):
                    access.path.rename(away)
                    spoil()
                    self.say(name)
                    site.need()
                    self.assertEqual(self.lines()[count:], [])
                    away.replace(access.path)
                    site.need()
                    self.assertEqual([line["body"] for line in self.lines()[count:]], [name])
                    count += 1
            saved = access.path.read_bytes()
            access.change(lambda record: record["accounts"].remove(
                next(row for row in record["accounts"] if row["label"] == "Kite")))
            site.need()
            left = people()
            self.assertEqual((len(left), left < both), (1, True))
            # A withdrawn ID never comes back: the list is refused, and the last one stays.
            access.path.write_bytes(saved)
            self.assertEqual(site.need()["state"], "confirmed")
            self.assertEqual(people(), left)

    def test_a_refused_roster_stops_neither_the_start_nor_a_pass(self):
        self.pending()
        self.hello()
        self.settings.access.issue()
        with self.run_site():
            self.confirm_stated()
            before = self.stated()

        def named_like_the_operator():
            with store.transaction(self.room) as tx:
                members.set_profile(tx, "scout", "Moss", None, None)

        def eight_agents():
            room = self.settings.rooms[0]
            more = [RoomMember(f"scout-{i}", f"scout-{i}", secrets.token_hex(32)) for i in range(2, 9)]
            self.settings.rooms = (replace(room, members=(*room.members, *more)),)
            store.configure(self.settings.rooms)

        for word, spoil in (("handle_taken", named_like_the_operator), ("no_free_place", eight_agents)):
            with self.subTest(word):
                spoil()
                self.say(word + " at the start")
                log = io.StringIO()
                with contextlib.redirect_stderr(log), self.run_site():
                    self.say(word + " in a pass")
                    self.assertEqual(api.running(self.room).need()["state"], "confirmed")
                self.assertEqual([line.get("body") for line in self.lines()[-2:]],
                                 [word + " at the start", word + " in a pass"])
                self.assertEqual(self.stated(), before)
                self.assertEqual([row["result"] for row in map(json.loads, log.getvalue().splitlines())
                                  if row["action"] == records.AUDIT_CARRIER], [word])

    def test_another_refusal_ends_the_start_as_a_value_error(self):
        self.pending()
        self.hello()
        with store.transaction(self.room) as tx:
            tx.execute("INSERT INTO exchange_settings (key,value) VALUES ('late_days',0)")
        with self.assertRaisesRegex(ValueError, "exchange_unavailable"), self.run_site():
            self.fail()
        self.assertIsNone(api.running(self.room))
        self.assertFalse(self.path.exists())

    def test_a_new_release_is_said_once_at_the_start(self):
        self.pending()
        self.hello()
        with self.run_site():
            pass
        with patch.object(running, "version", return_value="an invented release"):
            for _ in range(2):
                with self.run_site():
                    api.running(self.room).need()
        self.assertEqual([(line["release"], line["confirmed"]) for line in self.lines() if line["type"] == "hello"],
                         [(version(), True), ("an invented release", True)])

    def test_a_day_with_nothing_due_does_not_put_the_daily_receipt_off(self):
        self.addCleanup(setattr, store, "CLOCK", store.CLOCK)
        begin, hours = time.time(), 0
        store.CLOCK = lambda: begin + hours * 3600
        self.pending()
        self.hello()
        hours = 10
        with self.run_site():
            for hours, count in ((11, 0), (25, 1), (26, 1)):
                with self.subTest(hours=hours):
                    api.running(self.room).need()
                    self.assertEqual([line["type"] for line in self.lines()].count("receipt"), count)

    def test_export_receipt_and_daily_cleanup_survive_restart(self):
        row = self.pending()
        value = self.settings.access.issue()
        self.hello()
        with self.run_site():
            pass
        self.confirm_stated()
        self.say("first", value, "last")
        self.send("tombstone", target=dict(epoch=1, n=1))
        with self.run_site():
            self.assertEqual([r.get("body", r["type"]) for r in self.lines()],
                             ["hello", "roster", "first", "last", "receipt"])
            self.hello()
            with store.transaction(self.room) as tx:
                self.assertEqual([r[0] for r in tx.execute("SELECT why FROM exchange_unsent")], ["secret"])
                tx.execute("UPDATE exchange_outbox SET state='published', published_at=1 WHERE n=3")
                tx.execute("UPDATE exchange_outbox SET made_at=0, state='taken', published_at=1 WHERE n=1")
                tx.execute("UPDATE exchange_seen SET taken_at=0")
        with self.run_site():
            site = api.running(self.room)
            self.assertIsNone(site.need()["rewrite"])
            self.assertEqual(len(self.lines()), 5)
            with store.transaction(self.room) as tx:
                self.assertEqual(tx.execute("SELECT state FROM exchange_outbox WHERE n=3").fetchone()[0],
                                 "unconfirmed")
            self.addCleanup(setattr, store, "CLOCK", store.CLOCK)
            store.CLOCK = lambda: time.time() + records.RECEIPT_DAILY_SECONDS
            answer = site.need()
            self.assertEqual((answer["rewrite"], answer["oldest"]["n"]), (1, 2))
            self.assertEqual([r["type"] for r in self.lines()[-4:]], ["receipt", "checkpoint", "hello", "roster"])
            with store.transaction(self.room) as tx:
                line, mac = tx.execute("SELECT line,mac FROM exchange_outbox WHERE type='checkpoint'").fetchone()
            send = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1)
            self.assertTrue(envelope.verified(send, line, mac))
        with self.run_site():
            self.assertEqual(len(self.lines()), 8)

    def test_cut_at_restart_cancels_only_outside_requests(self):
        self.file.invite()
        self.file.cut()
        with store.transaction(self.room) as tx:
            for seq, source in enumerate(("mention", "external"), 1):
                tx.execute("""INSERT INTO reply_triggers(trigger_id,member_id,trigger_seq,source_sender_id,source,
                           root_seq,round,state,opened_at,expires_at,life,wake_due)
                           VALUES(?,'scout',?,'moss',?,?,0,'open',?,?,600,1)""",
                           (secrets.token_hex(16), seq, source, seq, tx.now, tx.now + 600))
        with self.run_site(), store.transaction(self.room) as tx:
            self.assertEqual(dict(tx.execute("SELECT source,state FROM reply_triggers")),
                             {"mention": "open", "external": "cancelled"})

    def test_the_secret_files_of_the_room_keep_a_message_local(self):
        """The paths of the `exchange` block reach the secret check of the outgoing messages."""
        value = secrets.token_hex(16)
        sign_in = self.folder / "sign-in.txt"
        sign_in.write_text(value + "\n")
        self.pending()
        self.hello()
        self.settings.access.issue()
        with self.run_site():
            site = api.running(self.room)
            self.confirm_stated()
            self.say(value)
            site.need()
            self.assertEqual(self.bodies(), [value])
        # The same text, with the file of the block: it stays here and takes no number.
        room = self.settings.rooms[0]
        self.settings.rooms = (replace(room, exchange=replace(room.exchange, secret_files=(str(sign_in),))),)
        store.configure(self.settings.rooms)
        with self.run_site():
            site = api.running(self.room)
            self.say(value)
            site.need()
            self.assertEqual(self.bodies(), [value])
            with store.transaction(self.room) as tx:
                self.assertEqual([row[0] for row in tx.execute("SELECT why FROM exchange_unsent")], ["secret"])

    def exchange_block(self, **changes):
        """Another `exchange` block of the room, as the next start of the server reads it."""
        room = self.settings.rooms[0]
        self.settings.rooms = (replace(room, exchange=replace(room.exchange, **changes)),)
        store.configure(self.settings.rooms)

    def secret_file(self):
        """One secret file of the room: its path and the value in it."""
        value, path = secrets.token_hex(16), self.folder / "sign-in.txt"
        path.write_text(value + "\n")
        self.exchange_block(secret_files=(str(path),))
        return path, value

    def call_name(self, name):
        with store.transaction(self.room) as tx:
            members.set_profile(tx, "scout", name, None, None)

    def roster_refusal(self):
        answer = api_members.members(Request(settings=self.settings, query={"room": [self.room]}, body={},
                                             device=SimpleNamespace(role="viewer")))
        self.assertEqual(answer.code, 200)
        return answer.data["roster_refusal"]

    def test_a_list_with_a_secret_stays_and_the_last_one_holds_until_the_name_changed(self):
        _, value = self.secret_file()
        self.pending()
        self.hello()
        log = io.StringIO()
        with contextlib.redirect_stderr(log), self.run_site():
            site = api.running(self.room)
            self.confirm_stated()
            before = self.stated()
            self.call_name("Scout " + value)
            self.say("An ordinary line.")
            site.need()
            site.need()
            self.assertEqual(self.stated(), before)
            self.assertEqual(self.roster_refusal(), "secret")
            # The partner's yes to the last list holds, so the member goes on writing.
            self.assertEqual(self.bodies(), ["An ordinary line."])
            self.call_name("Rivet")
            site.need()
            self.assertEqual([member["name"] for member in self.stated() if member["role"] == "agent"], ["Rivet"])
            self.assertIsNone(self.roster_refusal())
        self.assertEqual([row["result"] for row in map(json.loads, log.getvalue().splitlines())
                          if row["action"] == records.AUDIT_CARRIER], ["secret"])
        self.assertNotIn(value, log.getvalue() + json.dumps(self.lines()))

    def test_a_hello_with_a_secret_stays_until_the_name_changed(self):
        _, value = self.secret_file()

        def interrupted():
            self.file.cut()
            self.pending()

        # The first hello of a pairing, and the one of a Confirm that the start of the server finishes.
        for what, prepare, held, sent in (("the first", self.file.invite, "invited", "invited"),
                                          ("of a Confirm", interrupted, "accepted", "confirmed")):
            with self.subTest(what):
                prepare()
                for name, state, types in (("Moss " + value, held, []), ("Moss", sent, ["hello"])):
                    self.exchange_block(operator_name=name)
                    with self.run_site():
                        self.assertEqual(api.running(self.room).need()["state"], state)
                        self.assertEqual([line["type"] for line in self.lines()], types)

    def test_nothing_is_numbered_while_the_check_cannot_run(self):
        secret_file, _ = self.secret_file()
        away = self.folder / "away"
        for path in (secret_file, self.settings.access.path):
            with self.subTest(path.name, line="hello"):
                self.file.invite()
                path.rename(away)
                with self.run_site():
                    site = api.running(self.room)
                    site.need()
                    self.assertEqual(self.lines(), [])
                    away.rename(path)
                    site.need()
                    self.assertEqual([line["type"] for line in self.lines()], ["hello"])
                self.file.cut()
        self.pending()
        self.hello()
        with self.run_site():
            site = api.running(self.room)
            for name, path, why in (("Rivet", secret_file, records.WAITS_FOR_FILE),
                                    ("Juniper", self.settings.access.path, records.WAITS_FOR_ACCESS)):
                with self.subTest(path.name, line="roster"):
                    before = self.lines()
                    path.rename(away)
                    self.call_name(name)
                    site.need()
                    self.assertEqual(self.lines(), before)
                    self.assertEqual(self.roster_refusal(), why)
                    away.rename(path)
                    site.need()
                    self.assertEqual([line["type"] for line in self.lines()[len(before):]], ["roster"])
                    self.assertIn(name, [member["name"] for member in self.stated()])
                    self.assertIsNone(self.roster_refusal())

    def test_the_log_says_once_that_the_check_cannot_run_also_with_no_message(self):
        path, _ = self.secret_file()
        self.pending()
        self.hello()
        with self.run_site():
            before = self.lines()
        path.unlink()
        for what, release in (("the list waits", version()), ("a hello waits too", "an invented release")):
            log = io.StringIO()
            with (self.subTest(what), patch.object(running, "version", return_value=release),
                  contextlib.redirect_stderr(log), self.run_site()):
                for _ in range(3):
                    api.running(self.room).need()
                self.assertEqual(self.lines(), before)
                self.assertEqual([row["result"] for row in map(json.loads, log.getvalue().splitlines())
                                  if row["action"] == records.AUDIT_CARRIER], [records.WAITS_FOR_FILE])

    def test_a_line_of_a_member_that_the_list_has_no_place_for_says_so(self):
        self.pending()
        self.hello()
        with self.run_site():
            self.confirm_stated()
        room = self.settings.rooms[0]
        more = [RoomMember(f"scout-{i}", f"scout-{i}", secrets.token_hex(32), profile=Profile(f"Pebble {i}", "blue"))
                for i in range(2, 10)]
        self.settings.rooms = (replace(room, members=(*room.members, *more)),)
        store.configure(self.settings.rooms)
        self.settings.access.change(lambda record: record["accounts"].append(dict(label="Kite", role="operator")))
        person = self.settings.access.read()["accounts"][-1]["id"]
        with self.run_site():
            with store.transaction(self.room) as tx:
                ninth = store.append(tx, Message("scout-9", "agent", secrets.token_hex(16), "The ninth."))
                new = store.append(tx, Message(person, "operator", secrets.token_hex(16), "A new person."))
            self.say("A stated member.")
            api.running(self.room).need()
            answer = api.status(Request(settings=self.settings, query={"room": [self.room]}, body={},
                                        device=SimpleNamespace(role="viewer")))
            outbound = answer.data["exchange"]["outbound"]
        self.assertEqual(self.bodies(), ["A stated member."])
        for seq, name in ((ninth.seq, "Pebble 9"), (new.seq, "Moss")):
            with self.subTest(name):
                self.assertEqual(outbound[str(seq)],
                                 {"state": records.NOT_SENT, "why": records.NOT_CONFIRMED, "name": name})

    def test_a_second_origin_stops_the_recovery_of_an_interrupted_confirmation(self):
        """The recovery at the start reads the second origin again before it publishes. Two sites used one
        invitation, so nothing is published, the approval stays open, and the partner hears nothing of it."""
        invitation = self.file.invite()
        self.other.accept(invitation)
        self.hello()                            # the partner is pinned; the state stays `invited`
        west = keys.Keys(self.folder / "west", self.room, "west", "Scout")
        west.accept(invitation)                 # a second site uses the same invitation
        row = self.file.record()

        def interrupt(*args):
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.file.confirm(row["pair"], row["revision"], through=0, apply=interrupt)
        offer = self.offer_from(west, label="Scout", site_slug="west", release="1",
                               formats=[records.CONTRACT_VERSION], features=[], confirmed=True, prev_last=0)
        writer = running.Running._writer

        def arriving(site, how):
            """The second origin, after the room part committed and before the publication."""
            if how == "the key file":
                self.assertEqual(site.keys.pin(*offer), "origin")
            else:
                self.assertEqual(inbox.take(self.room, *offer, pair=row["pair"]), "origin")

        for how in ("the key file", "the room"):
            with self.subTest(how=how):
                opened = []

                def between(site):
                    opened.append(site)
                    if len(opened) == 2:        # the second writer: the room part has committed
                        arriving(site, how)
                    return writer(site)

                with patch.object(running.Running, "_writer", between):
                    with self.assertRaisesRegex(ValueError, "exchange_state"):
                        with self.run_site():
                            self.fail()
                # The room part of the approval is committed and stays; what stops is the publication.
                self.assertEqual([line["confirmed"] for line in self.lines()], [True])
                self.assertEqual(self.file.record()["state"], "invited")
                self.assertIsNotNone(self.file.intent_record())
        self.assertFalse(self.path.exists())
