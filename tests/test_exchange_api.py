"""Exchange routes over a registered room, temporary pairing files and signed partner envelopes."""

import json
import secrets
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import routes
from parlor_room.exchange import (api, api_members, carrier_socket, envelope, inbox, keys, outbox,
                                  records, retention, roster, running)
from parlor_room.room import api as room_api, catalog, store, triggers, wake
from parlor_room.room.pipeline import Message, Refusal
from parlor_room.routes import Request
from test_exchange_running import configure


ROOM = "exchange"


def call(handler, body=None, role="owner", room=ROOM, settings=None):
    return handler(Request(settings=settings, query={"room": [room]}, body={"room": room, **(body or {})},
                           device=SimpleNamespace(role=role)))


class ApiCase(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        self.enterContext(patch.object(wake.Controller, "signal"))
        self.settings = configure(folder)
        self.addCleanup(store.configure, ())
        self.settings.access.issue()
        self.site = self.enterContext(running.registered(self.settings.rooms[0], self.settings))
        self.other = keys.Keys(folder / "other", ROOM, "south", "Kite")
        self.other.accept(self.site.keys.invite())
        self.addCleanup(carrier_socket.REPORTS.pop, ROOM, None)

    def refused(self, answer, word):
        self.assertEqual((answer.code, answer.data), (records.ERRORS[word], {"error": word}))

    def rows(self, query):
        with store.transaction(ROOM) as tx:
            return [dict(row) for row in tx.execute(query)]

    def outgoing(self):
        return self.rows("SELECT * FROM exchange_outbox ORDER BY epoch,n")

    def messages(self):
        return self.rows("SELECT seq,body,sender_id FROM messages WHERE kind!='notice' ORDER BY seq")

    def offer(self, n, envelope_type, **fields):
        row = self.other.record()
        value = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1)
        payload = dict(v=records.CONTRACT_VERSION, pair=row["pair"], origin=row["site"], epoch=1,
                       n=n, type=envelope_type, sent=int(store.CLOCK()), **fields)
        return envelope.build(value, payload)

    def take(self, offer, verdict="taken"):
        self.assertEqual(inbox.take(ROOM, *offer, pair=self.site.pair), verdict)

    def hello(self):
        partner = self.other.record()
        self.other.confirm(partner["pair"], partner["revision"], through=0, apply=lambda row, intent: None)
        self.take(self.offer(1, "hello", label=self.other.label, site_slug=self.other.slug, release="1", formats=[1],
                             features=[], confirmed=self.other.record()["state"] == "confirmed", prev_last=0))

    def confirm(self):
        self.hello()
        self.assertEqual(call(api_members.confirm, dict(pair=self.site.pair, revision=self.site.revision)).code, 200)

    def ready(self, sender=None):
        self.confirm()
        self.site.need()
        self.sender = sender or secrets.token_hex(6)
        member = dict(id=self.sender, rev=1, role="operator", handle=None, name="Kite", look=None,
                      kind=None, provider=None, model=None)
        with store.transaction(ROOM) as tx:
            local = roster.Roster(tx, self.site.pair).statement()["members"]
        confirmed = [dict(id=m["id"], rev=m["rev"]) for m in local]
        self.take(self.offer(2, "roster", members=[member], confirmed=confirmed, takes=None))

    def incoming(self):
        return self.offer(3, "message", sender=self.sender, msg_id=secrets.token_hex(16), kind="message",
                          body="A note from outside", seen=dict(epoch=1, n=0))

    def local(self):
        with store.transaction(ROOM) as tx:
            stored = store.append(tx, Message("scout", "agent", secrets.token_hex(16), "An answer"))
        self.site.need()
        return next(row for row in self.outgoing() if row["seq"] == stored.seq)

    def status(self):
        return call(api.status, role="viewer").data["exchange"]

    def report(self, result):
        socket = carrier_socket.CarrierSocket(carrier_socket.Site(self.site), self.site.exchange.carrier_socket,
                                              self.site.exchange.carrier_uid)
        action = dict(at=int(store.CLOCK()), result="ok", detail=None)
        request = dict(type="status", api=records.API_VERSION, pair=self.site.pair, fetch=action,
                       push={**action, "result": result}, rewrite_supported=False)
        self.assertTrue(socket.answer(json.dumps(request).encode())["ok"])

    def write(self, handler, **fields):
        return call(handler, dict(revision=self.site.revision, **fields))


class StatusTests(ApiCase):
    def test_room_events_and_status_share_the_public_snapshot(self):
        catalog.open_catalog(self.settings)
        self.addCleanup(catalog.close_catalog)
        self.assertIsNotNone(catalog.usable(self.settings))
        self.ready()
        self.take(self.incoming())
        row = self.local()
        with store.transaction(ROOM) as tx:
            unsent = store.append(tx, Message("scout", "agent", secrets.token_hex(16), records.INVITATION_PREFIX))
        self.site.need()
        self.report("ok")
        outbox.mark_published(ROOM, (1, row["n"]), None, pair=self.site.pair)
        events = room_api.ROUTES["GET", "/api/room/events"].handler
        with patch.object(store, "CLOCK", return_value=store.CLOCK() + records.UNCONFIRMED_SECONDS + 1):
            stream = call(events, role="viewer", settings=self.settings)
            shown = json.loads(next(stream.snapshots))["exchange"]
        self.assertEqual(shown["outbound"][str(row["seq"])], {"state": "unconfirmed"})
        self.assertEqual(shown["outbound"][str(unsent.seq)], {"state": records.NOT_SENT, "why": "secret"})
        stored = next(item for item in self.outgoing() if item["seq"] == row["seq"])
        self.assertEqual(stored["state"], "unconfirmed")
        self.assertEqual(shown["external"][str(self.messages()[0]["seq"])]["origin_n"], 3)
        self.assertEqual(shown["partner"], dict(site=self.site.partner, slug="south", label="Kite"))
        self.assertEqual(set(shown), set(records.SNAPSHOT_FIELDS))
        answer = call(api.status)
        self.assertEqual(answer.code, 200)
        self.assertEqual(set(answer.data), {"exchange", "carrier", "revision", "pending_confirm", "repository"})
        self.assertEqual(answer.data["exchange"], json.loads(next(stream.snapshots))["exchange"])
        self.assertEqual(answer.data["exchange"]["outbound"], shown["outbound"])
        self.assertIsNone(answer.data["pending_confirm"])
        self.assertEqual(answer.data["revision"], self.site.revision)
        for name in records.PAIR_FILE_PRIVATE:
            self.assertNotIn(self.site.keys.record()[name], json.dumps([answer.data, shown]))

    def test_an_older_outside_message_keeps_its_site_and_its_removal_after_a_new_pairing(self):
        catalog.open_catalog(self.settings)
        self.addCleanup(catalog.close_catalog)
        self.assertIsNotNone(catalog.usable(self.settings))
        events = room_api.ROUTES["GET", "/api/room/events"].handler

        def both():
            stream = call(events, role="viewer", settings=self.settings)
            return (("status", self.status()), ("events", json.loads(next(stream.snapshots))["exchange"]))

        self.ready()
        prior = self.local()
        outbox.mark_published(ROOM, (prior["epoch"], prior["n"]), None, pair=self.site.pair)
        first = self.incoming()
        self.take(first)
        older = self.messages()[-1]["seq"]
        mark = self.status()["external"][str(older)]
        self.assertEqual((mark["sender_site"], mark["origin_n"]), ("south", 3))
        self.assertEqual(mark["crossed"], 1)
        self.local()
        self.assertEqual(self.write(api.cut).code, 200)
        self.other = keys.Keys(self.site.keys.file.path.parent / "third", ROOM, "west", "Juniper")
        self.other.accept(self.site.keys.invite())
        for route, shown in both():
            with self.subTest(route=route, state="invited"):
                self.assertEqual((shown["external"], shown["outbound"]), ({str(older): mark}, {}))

        # The new partner uses the same crossing ID, and its first message has the epoch and number of the older one.
        self.ready(sender=self.sender)
        own = self.local()
        outbox.mark_published(ROOM, (own["epoch"], own["n"]), None, pair=self.site.pair)
        self.take(self.incoming())
        newer = self.messages()[-1]["seq"]
        # A repeat of the older message is the same row of the room, and does not move it to the new site.
        repeated = json.loads(first.line)
        self.take(self.offer(4, "message", **{name: repeated[name] for name in
                                              ("sender", "msg_id", "kind", "body", "seen")}))
        self.assertEqual(self.messages()[-1]["seq"], newer)
        for removed in ([], [older, newer]):
            if removed:
                self.assertEqual(self.write(api.purge).data, {"removed": len(removed)})
            for route, shown in both():
                with self.subTest(route=route, removed=removed):
                    self.assertEqual({seq: (row["sender_site"], row["origin_n"], row["crossed"])
                                      for seq, row in shown["external"].items()},
                                     {str(older): ("south", 3, 1), str(newer): ("west", 3, 1)})
                    self.assertEqual(shown["external"][str(older)], mark)
                    self.assertEqual(shown["partner"]["slug"], "west")
                    self.assertEqual(shown["outbound"], {str(own["seq"]): {"state": "published"}})
                    self.assertEqual(shown["removed"], removed)

    def test_pairing_digits_and_owner_fields(self):
        self.assertIsNone(call(api.status).data["pending_confirm"])
        self.hello()
        pending = call(api.status).data["pending_confirm"]
        self.assertEqual(set(pending), set(records.PENDING_CONFIRM_FIELDS))
        self.assertEqual(pending, dict(kind="pair", pair=self.site.pair, epoch=1, partner_label="Kite",
                                       partner_slug="south", revision=self.site.revision, distrust=False,
                                       digits=self.other.digits()))
        self.assertRegex(pending["digits"], r"\A[0-9]{3} [0-9]{3}\Z")
        # Fixed values: two random pairings show the same six digits once in a million runs.
        private = records.PAIR_FILE_PRIVATE[0]
        record = {**self.site.keys.record(), "pair": "1" * 16, "site": "2" * 16, "partner": "3" * 16,
                  private: "01" * records.PAIRING_BYTES}
        shown = api.pending_confirm(record)["digits"]
        for change in ({"epoch": 2}, {private: "02" * records.PAIRING_BYTES}, {"pair": "4" * 16},
                       {"site": "5" * 16}, {"partner": "6" * 16}):
            with self.subTest(change=list(change)):
                self.assertNotEqual(api.pending_confirm({**record, **change})["digits"], shown)
        for role in ("viewer", "operator"):
            with self.subTest(role=role):
                answer = call(api.status, role=role)
                self.assertEqual(answer.code, 200)
                self.assertEqual(set(answer.data), {"exchange", "carrier"})

    def test_both_writings_of_the_number_agree_and_keep_leading_zeros(self):
        value = b"\x01" * records.PAIRING_BYTES
        north, south = "2" * 16, "3" * 16
        numbers = []
        for epoch in range(1, 301):
            number = api.digits(value.hex(), "1" * 16, north, south, epoch)
            self.assertEqual(number, keys.check_digits(value, "1" * 16, south, north, epoch))
            self.assertRegex(number, r"\A[0-9]{3} [0-9]{3}\Z")
            numbers.append(number)
        self.assertTrue(any(number.startswith("0") for number in numbers))

    def test_only_an_owner_reads_the_name_of_the_repository_and_nobody_a_sign_in(self):
        self.ready()
        self.local()
        # Made here, so that no file of the repository holds the shape of a private value.
        value = "x" * 40
        both = ":".join(("git", value))
        elsewhere = "git.example.org/both/record"
        for address, shown in (
            ("https://github.com/both/record.git", "both/record"),
            ("https://github.com/both/record", "both/record"),
            ("ssh://git@github.com/both/record.git", "both/record"),
            ("git@github.com:both/record.git", "both/record"),
            ("https://git.example.org:8443/both/record.git", elsewhere),
            ("ssh://git@git.example.org:2222/both/record.git", elsewhere),
            ("git@git.example.org:both/record.git", elsewhere),
            (f"https://{both}@github.com/both/record.git", "both/record"),
            (f"https://github.com/both/record.git?access={value}#{value}", "both/record"),
            (f"ssh://{both}@git.example.org/both/record.git", elsewhere),
            (f"{both}@git.example.org:both/record.git", elsewhere),
            ("shared", None),
        ):
            self.site.exchange = replace(self.site.exchange, repository=address)
            with self.subTest(address=address):
                answer = call(api.status).data
                self.assertEqual(answer["repository"], shown)
                self.assertNotIn("repository", answer["exchange"])
                self.assertNotIn(value, json.dumps(answer))
                for role in ("viewer", "operator"):
                    data = call(api.status, role=role).data
                    self.assertNotIn("repository", data)
                    self.assertNotIn("both/record", json.dumps(data))
                self.site.need()
                self.assertNotIn("both/record", str(self.outgoing()))

    def test_rekey_confirmation(self):
        for distrust in (False, True):
            with self.subTest(distrust=distrust):
                self.confirm()
                self.site.keys.rekey(distrust=distrust)
                pending = call(api.status).data["pending_confirm"]
                self.assertEqual((pending["kind"], pending["epoch"], pending["distrust"], pending["pair"],
                                  pending["revision"]), ("rekey", 2, distrust, self.site.pair, self.site.revision))
                self.site.keys.cut()
                self.other.cut()
                self.other.accept(self.site.keys.invite())

    def test_carrier(self):
        self.confirm()
        self.assertEqual(call(api.status, role="viewer").data["carrier"],
                         dict(fetch=None, push=None, rewrite_supported=None, habit_broken=False))
        for result in ("force_refused", "habit_broken"):
            with self.subTest(result=result):
                self.report(result)
                data = call(api.status, role="viewer").data
                carrier = data["carrier"]
                self.assertEqual((carrier["fetch"]["result"], carrier["push"]["result"],
                                  carrier["rewrite_supported"], carrier["habit_broken"]),
                                 ("ok", result, False, result == "habit_broken"))
                self.assertFalse(data["exchange"]["rewrite_supported"])

    def test_unreadable_pairing(self):
        revision = self.site.revision
        path = self.site.keys.file.path
        path.chmod(0o644)
        for handler in (api.status, api.cut):
            with self.subTest(route=handler.__name__):
                self.refused(call(handler, {"revision": revision}), "exchange_unavailable")
        answer = call(room_api.events, settings=self.settings, role="viewer")
        self.assertEqual((answer.code, answer.data["error"]), (503, "exchange_unavailable"))
        path.chmod(0o600)
        self.assertEqual(self.site.state, "invited")


class BeforePairingTests(unittest.TestCase):
    """A site that started with an `exchange` block before any owner made an invitation."""

    def test_no_pairing_is_an_answer_and_an_unreadable_one_is_a_refusal(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        self.enterContext(patch.object(wake.Controller, "signal"))
        settings = configure(folder)
        self.addCleanup(store.configure, ())
        room = settings.rooms[0]
        room = replace(room, exchange=replace(room.exchange, repository="https://github.com/both/record.git"))
        site = self.enterContext(running.registered(room, settings))
        catalog.open_catalog(settings)
        self.addCleanup(catalog.close_catalog)
        self.assertIsNotNone(catalog.usable(settings))
        path = site.keys.file.path
        owner_fields = {"exchange", "carrier", "revision", "pending_confirm", "repository"}
        for name, prepare, state in (("no file", lambda: self.assertFalse(path.exists()), "unpaired"),
                                     ("an invitation made", site.keys.invite, "invited"),
                                     ("a file that cannot be read", lambda: path.chmod(0o644), None)):
            prepare()
            status, viewed = call(api.status), call(api.status, role="viewer")
            members = call(api_members.members, role="viewer")
            events = call(room_api.events, settings=settings, role="viewer")
            with self.subTest(name):
                if state is None:
                    for answer in (status, viewed, members, events):
                        self.assertEqual((answer.code, answer.data["error"]), (503, "exchange_unavailable"))
                    continue
                pair, revision = (None, None) if state == "unpaired" else (site.pair, site.revision)
                self.assertEqual((status.code, viewed.code, members.code), (200, 200, 200))
                self.assertEqual((set(status.data), set(viewed.data)), (owner_fields, {"exchange", "carrier"}))
                self.assertEqual((status.data["revision"], status.data["pending_confirm"], status.data["repository"]),
                                 (revision, None, "both/record"))
                shown = json.loads(next(events.snapshots))["exchange"]
                for exchange in (status.data["exchange"], viewed.data["exchange"], shown):
                    self.assertEqual((exchange["state"], exchange["pair"]), (state, pair))
                    self.assertEqual(set(exchange), set(records.SNAPSHOT_FIELDS))
                self.assertEqual((members.data["pair"], members.data["local"], members.data["outside"]),
                                 (pair, [], []))


class CutTests(ApiCase):
    def ask(self):
        # A live agent without a session is offline. A runner can receive a trigger without a live session.
        room, = self.settings.rooms
        runner = replace(room.members[0], session=None, kind="runner", uid=1001, label="Scout")
        store.configure((replace(room, members=(runner,)),))
        self.ready()
        self.take(self.incoming())
        message = self.messages()[0]
        with store.transaction(ROOM) as tx:
            self.assertTrue(triggers.open(tx, "scout", message["seq"], message["sender_id"], records.TRIGGER_SOURCE))

    def states(self):
        return [row["state"] for row in self.rows("SELECT state FROM reply_triggers")]

    def test_cut_stops_both_directions_and_cancels_external_triggers(self):
        self.ask()
        self.local()
        before = self.outgoing()
        answer = self.write(api.cut)
        self.assertEqual((answer.code, answer.data), (200, {"state": "cut"}))
        self.assertEqual(self.states(), ["cancelled"])
        self.take(self.incoming(), "cut")
        self.assertEqual(self.site.need()["state"], "cut")
        with store.transaction(ROOM) as tx:
            self.assertIsNone(outbox.number(tx, self.site.keys.record(), "roster", {}))
        self.assertEqual(self.outgoing(), before)
        self.assertEqual(self.write(api.cut).code, 200)
        data = call(api.status).data
        self.assertEqual((data["exchange"]["state"], data["pending_confirm"]), ("cut", None))

    def test_cut_without_a_partner_or_a_touch(self):
        self.assertEqual(routes.PERMISSIONS["POST", "/api/exchange/cut"], "owner")
        before = self.other.record(), self.outgoing()
        self.assertEqual(self.write(api.cut).data, {"state": "cut"})
        self.assertEqual(self.site.state, "cut")
        self.assertEqual(self.write(api.purge).data, {"removed": 0})
        self.assertEqual((self.other.record(), self.outgoing()), before)

    def test_restart_retries_cancellation_only_after_cut(self):
        self.ask()
        self.assertEqual(api.start_pass(self.site), "confirmed")
        self.assertEqual(self.states(), ["open"])
        self.site.keys.cut()
        self.assertEqual(api.start_pass(self.site), "cut")
        self.assertEqual(self.states(), ["cancelled"])

    def test_cut_holds_when_cancellation_meets_a_busy_room(self):
        self.ask()
        with store.transaction(ROOM), patch.object(store, "BUSY_SECONDS", 0):
            with self.assertRaises(Refusal) as caught:
                with store.transaction(ROOM):
                    self.fail("The writer should be unavailable")
            self.assertEqual(caught.exception.error, "policy_unavailable")
            self.refused(self.write(api.cut), "exchange_unavailable")
            self.assertEqual(self.site.state, "cut")
        self.assertEqual(self.states(), ["open"])

    def test_cut_holds_when_cancellation_meets_a_deleted_room(self):
        self.ask()
        store.Database.configured[ROOM].close()
        with self.assertRaises(Refusal) as caught:
            with store.transaction(ROOM):
                self.fail("The deleted room should refuse the writer")
        self.assertEqual(caught.exception.error, "room_deleted")
        self.refused(self.write(api.cut), "exchange_unavailable")
        self.assertEqual(self.site.state, "cut")

    def test_cut_refuses_when_the_pairing_file_cannot_be_replaced(self):
        self.ask()
        before = self.site.keys.record()
        with patch("parlor_room.access.os.replace", side_effect=OSError("write refused")):
            self.refused(self.write(api.cut), "exchange_unavailable")
        self.assertEqual(self.site.keys.record(), before)
        self.assertEqual(self.states(), ["open"])


class PurgeTests(ApiCase):
    def test_local_removal_preserves_provenance_before_and_after_cut(self):
        self.ready()
        self.assertEqual(self.write(api.purge).data, {"removed": 0})
        self.take(self.incoming())
        place = dict(epoch=1, n=1)
        self.take(self.offer(4, "receipt", through=place, listed_from=place, not_taken=[], counts={}))
        before = self.outgoing(), outbox.cursor(ROOM, pair=self.site.pair)
        kept, external = self.messages(), self.status()["external"]
        seen = self.rows("SELECT * FROM exchange_seen ORDER BY n")
        with store.transaction(ROOM), patch.object(store, "BUSY_SECONDS", 0):
            self.refused(self.write(api.purge), "exchange_unavailable")
        with store.transaction(ROOM) as tx:
            tx.execute("ALTER TABLE exchange_seen RENAME TO unavailable_seen")
        try:
            self.refused(self.write(api.purge), "exchange_unavailable")
        finally:
            with store.transaction(ROOM) as tx:
                tx.execute("ALTER TABLE unavailable_seen RENAME TO exchange_seen")
        self.assertEqual(self.messages(), kept)
        self.assertEqual(self.write(api.cut).code, 200)
        self.assertEqual((self.messages(), self.status()["external"]), (kept, external))
        for count in (1, 0):
            answer = self.write(api.purge)
            self.assertEqual((answer.code, answer.data), (200, {"removed": count}))
        self.assertEqual([m["body"] for m in self.messages()], [retention.REMOVED])
        self.assertEqual(self.status()["removed"], [kept[0]["seq"]])
        self.assertEqual(self.rows("SELECT * FROM exchange_seen ORDER BY n"), seen)
        self.assertEqual((self.outgoing(), outbox.cursor(ROOM, pair=self.site.pair)), before)

    def test_purge_before_cut(self):
        self.ready()
        self.take(self.incoming())
        before = self.outgoing(), outbox.cursor(ROOM, pair=self.site.pair)
        self.assertEqual(self.write(api.purge).data, {"removed": 1})
        self.assertEqual(self.messages()[0]["body"], retention.REMOVED)
        self.assertEqual((self.outgoing(), outbox.cursor(ROOM, pair=self.site.pair)), before)


class HoldTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.offer3 = self.incoming()
        self.body = dict(pair=self.site.pair, origin=self.site.partner, epoch=1, held_n=3,
                         action="skip", revision=self.site.revision)

    def damage(self):
        self.take(self.offer3._replace(mac="0" * records.MAC_HEX), "bad_mac")

    def test_again_opens_the_same_number(self):
        self.damage()
        body = {**self.body, "action": "again"}
        with store.transaction(ROOM), patch.object(store, "BUSY_SECONDS", 0):
            self.refused(call(api.hold, body), "exchange_unavailable")
        with store.transaction(ROOM) as tx:
            tx.execute("CREATE TRIGGER block_release BEFORE INSERT ON exchange_streams"
                       " BEGIN SELECT RAISE(ABORT, 'write refused'); END")
        self.refused(call(api.hold, body), "exchange_unavailable")
        self.assertEqual(self.status()["held"]["n"], 3)
        with store.transaction(ROOM) as tx:
            tx.execute("DROP TRIGGER block_release")
        answer = call(api.hold, body)
        self.assertEqual((answer.code, answer.data["state"], answer.data["need"]), (200, "open", 3))
        self.assertIsNone(answer.data["held_n"])
        self.assertIsNone(self.status()["held"])
        self.take(self.offer3)

    def test_skip_settles_the_current_number(self):
        self.damage()
        answer = call(api.hold, self.body)
        self.assertEqual((answer.code, answer.data["state"], answer.data["need"]), (200, "open", 4))
        self.assertEqual(self.rows("SELECT verdict FROM exchange_seen WHERE n=3"), [{"verdict": "skipped"}])
        self.assertEqual(self.status()["not_taken_here"]["skipped"], 1)

    def test_only_again_can_release_a_newer_format_or_an_older_number(self):
        row = self.other.record()
        value = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1)
        line = json.dumps({**json.loads(self.offer3.line), "v": records.CONTRACT_VERSION + 1}).encode()
        newer = self.offer3._replace(line=line, mac=envelope.check_value(value, line))
        older = self.offer3._replace(n=2, line=b"x" * (records.MAX_LINE + 1))
        for offer, why in ((newer, "newer_format"), (older, "too_large")):
            with self.subTest(reason=why):
                self.take(offer, why)
                body = {**self.body, "held_n": offer.n}
                self.refused(call(api.hold, body), "exchange_state")
                self.assertEqual(self.status()["held"]["why"], why)
                answer = call(api.hold, {**body, "action": "again"})
                self.assertEqual((answer.code, answer.data["state"], answer.data["need"]), (200, "open", 3))

    def test_resume_raises_both_counters(self):
        self.report("habit_broken")
        self.assertEqual(self.status()["link"], "stopped")
        for count in (1, 2):
            answer = call(api.hold, {**self.body, "action": "resume_habit", "held_n": None})
            self.assertEqual((answer.code, answer.data), (200, dict(resume=count, rewrite=count)))
            cursor = outbox.cursor(ROOM, pair=self.site.pair)
            self.assertEqual((cursor["resume"], cursor["rewrite"]), (count, count))

    def test_hold_checks_state_before_release(self):
        self.refused(call(api.hold, {**self.body, "action": "again", "held_n": None}), "exchange_state")
        self.damage()
        for change in (dict(pair="0" * 16), dict(origin="7" * 16), dict(epoch=2), dict(held_n=9),
                       dict(epoch=True), dict(action="again_and_skip"), dict(action="resume_habit"),
                       dict(action="resume_habit", held_n=None)):
            with self.subTest(change=change):
                self.refused(call(api.hold, {**self.body, **change}), "exchange_state")
        self.assertEqual(self.status()["held"]["n"], 3)
        self.write(api.cut)
        self.refused(call(api.hold, {**self.body, "action": "again"}), "exchange_cut")


class DeleteTests(ApiCase):
    def test_removing_an_own_numbered_message_is_atomic(self):
        self.ready()
        self.take(self.incoming())
        outside = self.messages()[0]["seq"]
        row = self.local()
        for seq in (outside, 999999, None, "400", True, 2 ** 64):
            with self.subTest(seq=seq):
                self.refused(call(api.delete, {"seq": seq}, role="operator"), "not_own_message")
        body = {"seq": row["seq"]}
        with store.transaction(ROOM), patch.object(store, "BUSY_SECONDS", 0):
            self.refused(call(api.delete, body, role="operator"), "exchange_unavailable")
        before = self.outgoing(), self.messages(), outbox.cursor(ROOM, pair=self.site.pair)
        with store.transaction(ROOM) as tx:
            tx.execute("CREATE TRIGGER block_removal BEFORE UPDATE OF body ON messages"
                       " BEGIN SELECT RAISE(ABORT, 'write refused'); END")
        self.refused(call(api.delete, body, role="operator"), "exchange_unavailable")
        self.assertEqual((self.outgoing(), self.messages(), outbox.cursor(ROOM, pair=self.site.pair)), before)
        self.assertEqual(self.rows("SELECT seq FROM exchange_deleted"), [])
        with store.transaction(ROOM) as tx:
            tx.execute("DROP TRIGGER block_removal")
        answer = call(api.delete, body, role="operator")
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": "asked"}))
        after = self.outgoing()
        gone = next(item for item in after if item["seq"] == row["seq"])
        request = after[-1]
        self.assertEqual((gone["type"], gone["n"], request["type"]), ("gone", row["n"], "tombstone"))
        self.assertEqual(json.loads(request["line"])["target"], dict(epoch=row["epoch"], n=row["n"]))
        record = self.site.keys.record()
        value = keys.send_key(bytes.fromhex(record["secret"]), record["pair"], record["site"], 1)
        for item in (gone, request):
            self.assertTrue(envelope.verified(value, item["line"], item["mac"]))
        self.assertEqual(outbox.cursor(ROOM, pair=self.site.pair)["rewrite"], 1)
        self.assertEqual(self.rows("SELECT by FROM exchange_deleted"), [{"by": "local"}])
        self.assertEqual(self.messages()[-1]["body"], retention.REMOVED)
        self.assertEqual(self.status()["removed"], [row["seq"]])
        self.assertNotIn(str(row["seq"]), self.status()["outbound"])
        self.refused(call(api.delete, body), "not_own_message")

    def test_delete_numbers_nothing_in_an_epoch_that_a_key_change_froze(self):
        self.ready()
        row = self.local()
        self.site.keys.rekey()
        last = self.outgoing()[-1]["n"]
        with self.site._writer() as (tx, record):
            self.site.keys.confirm(record["pair"], record["revision"], prev_last=last, settled=2,
                                   apply=api_members.room_part(tx, self.site))
        before = self.outgoing()
        self.assertEqual((before[-1]["epoch"], before[-1]["type"]), (2, "hello"))
        self.assert_local_removal(row)
        self.assertEqual([(item["epoch"], item["n"]) for item in self.outgoing()],
                         [(item["epoch"], item["n"]) for item in before])

    def test_delete_after_cut(self):
        self.ready()
        row = self.local()
        self.write(api.cut)
        self.assert_local_removal(row)

    def test_delete_after_a_new_pairing(self):
        self.ready()
        row = self.local()
        self.write(api.cut)
        self.other = keys.Keys(self.site.keys.file.path.parent / "third", ROOM, "west", "Juniper")
        self.other.accept(self.site.keys.invite())
        self.ready()
        self.assertNotEqual(self.site.pair, row["pair"])
        self.assert_local_removal(row)

    def assert_local_removal(self, row):
        answer = call(api.delete, {"seq": row["seq"]}, role="operator")
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": "here_only"}))
        self.assertEqual(self.messages()[-1]["body"], retention.REMOVED)
        self.assertNotIn("tombstone", [item["type"] for item in self.outgoing()])
        self.assertFalse(any(b"An answer" in item["line"] for item in self.outgoing()))
        self.assertEqual(self.status()["outbound"][str(row["seq"])], {"state": "removed", "why": "here_only"})
        self.refused(call(api.delete, {"seq": row["seq"]}, role="operator"), "not_own_message")


class RoleAndRevisionTests(ApiCase):
    def test_owner_writes_require_current_revision_and_role(self):
        self.confirm()
        before = self.outgoing()
        for handler in (api.cut, api.purge, api.hold):
            for role in ("viewer", "operator"):
                with self.subTest(route=handler.__name__, role=role):
                    self.refused(call(handler, {"revision": self.site.revision}, role), "exchange_not_owner")
            for revision in (True, self.site.revision + 1):
                for action in (None, "again", "resume_habit"):
                    with self.subTest(route=handler.__name__, revision=revision, action=action):
                        self.refused(call(handler, dict(revision=revision, action=action)), "stale_revision")
        self.assertEqual((self.site.state, self.outgoing()), ("confirmed", before))

    def test_every_route_answers_no_exchange_for_a_room_with_none(self):
        for handler, role in ((api.status, "viewer"), (api.cut, "owner"), (api.purge, "owner"),
                              (api.hold, "owner"), (api.delete, "operator")):
            with self.subTest(route=handler.__name__):
                self.refused(call(handler, room="nowhere", role=role), "no_exchange")


if __name__ == "__main__":
    unittest.main()
