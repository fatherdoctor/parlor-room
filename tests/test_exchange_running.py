"""Exchange startup and passes over a temporary room, access record and pairing."""

import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from parlor_room.exchange import api, carrier_socket, envelope, keys, outbox, records, roster
from parlor_room.room import members, store
from parlor_room.room.pipeline import Message
from parlor_room.sessions import Settings
from parlor_room.site_config import Profile, RoomConfig, RoomExchange, RoomMember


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
    return settings


class RunningTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        self.settings = configure(folder)
        self.addCleanup(store.configure, ())
        self.room = self.settings.rooms[0].id
        self.file = keys.Keys(folder / "pair", self.room, "north", "Moss")
        self.other = keys.Keys(folder / "other", self.room, "south", "Kite")
        self.path = folder / "running.sock"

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

    def partner(self, tx, pair):
        roster.Roster(tx, pair).hello(dict(confirmed=True, release="1", formats=[records.CONTRACT_VERSION],
                                           features=list(outbox.FEATURES.values())))

    def test_confirmation_survives_failed_room_write_and_waits_for_partner(self):
        row = self.pending()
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
            with store.transaction(self.room) as tx:
                self.partner(tx, row["pair"])
            site.need()
            self.assertEqual([r["type"] for r in self.lines()], ["hello", "roster"])

    def test_start_and_next_pass_use_current_accounts_and_profiles(self):
        row = self.pending()
        with store.transaction(self.room) as tx:
            self.partner(tx, row["pair"])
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
            with store.transaction(self.room) as tx:
                book = roster.Roster(tx, row["pair"])
                book.receive(dict(members=[dict(id=crossing, rev=1, role="operator", handle=None, name="Kite",
                                                look=None, kind=None, provider=None, model=None)],
                                  confirmed=[], takes=None))
                book.decide(crossing, 1, "confirm")
            site.need()
            self.assertEqual(self.lines()[-1]["confirmed"], [dict(id=crossing, rev=1)])

    def test_export_receipt_and_daily_cleanup_survive_restart(self):
        row = self.pending()
        value = self.settings.access.issue()
        path = self.path.with_name("private")
        path.write_text(secrets.token_hex(16))
        self.settings.secret_files = (path,)
        with store.transaction(self.room) as tx:
            self.partner(tx, row["pair"])
        with self.run_site():
            pass
        with store.transaction(self.room) as tx:
            tx.execute("UPDATE exchange_members SET state='confirmed', confirmed_rev=rev WHERE member_id='scout'")
            for text in ("first", value, path.read_text(), "last"):
                store.append(tx, Message("scout", "agent", secrets.token_hex(16), text))
            tx.execute("INSERT INTO exchange_seen(pair,origin,epoch,n,type,verdict,taken_at)"
                       " VALUES(?,?,1,1,'message','taken',?)", (row["pair"], row["partner"], tx.now))
        with self.run_site():
            self.assertEqual([r.get("body", r["type"]) for r in self.lines()],
                             ["hello", "roster", "first", "last", "receipt"])
            with store.transaction(self.room) as tx:
                self.assertEqual([r[0] for r in tx.execute("SELECT why FROM exchange_unsent")], ["secret"] * 2)
                tx.execute("UPDATE exchange_outbox SET state='published', published_at=1 WHERE n=3")
                tx.execute("UPDATE exchange_outbox SET made_at=0, state='taken', published_at=1 WHERE n=1")
                tx.execute("UPDATE exchange_seen SET taken_at=0")
                tx.execute("INSERT INTO exchange_seen(pair,origin,epoch,n,type,verdict,taken_at)"
                           " VALUES(?,?,1,2,'roster','taken',0)", (row["pair"], row["partner"]))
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
