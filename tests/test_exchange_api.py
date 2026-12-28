"""The routes of the link of an exchange room: its status, the cut, the removal of external messages, a held
stream, and the removal of an own message (docs/designs/v05-exchange-room.md, section 3.12; task 22 of its
section 7).

One table per promise, with the like cases together. The running exchange of each test is the fake of
`tests/exchange_fakes.py`: every site, member and text is invented, every pairing value is made at run time,
and no request leaves this process.
"""

import json
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import routes
from parlor_room.exchange import api, records
from parlor_room.routes import Request

import exchange_fakes as fakes
from exchange_fakes import ROOM


def call(handler, body=None, query=None, role="owner", room=ROOM):
    """One request to one handler, after the checks of `server.py` (Host, Origin, body size, cookie, and the
    role of the route): the parsed body, the query of the URL, and the role the device holds."""
    body = dict(body or {})
    body.setdefault("room", room)
    return handler(Request(settings=None, query={"room": [room]} if query is None else query,
                           body=body, device=SimpleNamespace(role=role)))


def refused(code, word):
    """The tuple of one refusal of section 3.13: its code and its word, and nothing else."""
    return (code, {"error": word})


class Unreadable(dict):
    """A table whose rows cannot be read: every walk over its values raises OSError."""

    def values(self):
        raise OSError("an invented reason")


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.north, self.south = fakes.two_sites()
        self.run_as(self.north)

    def run_as(self, site):
        """The route table finds this site as the running exchange of the fixture room. Any other room has
        none — the room is unknown, or it has no `exchange` block — and one answer covers both."""
        self.enterContext(patch.object(api, "running",
                                       lambda room_id: site if room_id == ROOM else None))

    def held(self, site, why="bad_mac"):
        """One held stream of the partner at its current `need`, as a hold of section 3.6 sets it."""
        offer = site.from_partner("hello", v=2) if why == "newer_format" else site.from_partner("message")
        if why == "bad_mac":
            offer = offer._replace(mac="0" * records.MAC_HEX)
        self.assertEqual(site.inbox.take(ROOM, *offer), why)
        return site.stream(site.partner, 1)

    def hold_body(self, site, action, **more):
        stream = site.stream(site.partner, 1)
        return {"pair": site.pair, "origin": site.partner, "epoch": stream["epoch"],
                "held_n": stream["held_n"], "action": action, "revision": site.revision, **more}


class StatusTests(ApiCase):
    def test_the_owner_gets_the_revision_and_the_snapshot(self):
        north = self.north
        answer = call(api.status, role="owner")
        self.assertEqual(answer.code, 200)
        self.assertEqual(set(answer.data), {"exchange", "carrier", "revision", "pending_confirm"})
        self.assertEqual(answer.data["exchange"], north.receipts.snapshot())
        # Nothing is open in a confirmed pairing with no key change.
        self.assertIsNone(answer.data["pending_confirm"])
        self.assertEqual(answer.data["revision"], north.revision)
        # The pairing value itself never leaves in an answer of a route.
        record = north.keys.record()
        self.assertNotIn(record[records.PAIR_FILE_PRIVATE[0]], json.dumps(answer.data))
        self.assertNotIn(record[records.PAIR_FILE_PRIVATE[1]], json.dumps(answer.data))

    def test_a_pairing_confirmation_shows_its_digits_to_an_owner_alone(self):
        north, south = fakes.invited_sites()
        self.run_as(north)
        # No partner pinned yet, so no digits to compare.
        self.assertIsNone(call(api.status, role="owner").data["pending_confirm"])
        self.assertEqual(north.inbox.take(ROOM, *south.outbox.offers()[0]), "taken")   # pins South
        pending = call(api.status, role="owner").data["pending_confirm"]
        self.assertEqual(set(pending), set(records.PENDING_CONFIRM_FIELDS))
        self.assertEqual((pending["kind"], pending["pair"], pending["epoch"], pending["partner_label"],
                          pending["partner_slug"], pending["revision"], pending["distrust"]),
                         ("pair", north.pair, 1, "South", "south", north.revision, False))
        groups = pending["digits"].split(" ")
        self.assertEqual(len(groups), records.CHECK_DIGIT_GROUPS)
        self.assertTrue(all(len(group) == records.CHECK_DIGIT_GROUP and group.isdigit() for group in groups))
        # The same digits at both ends, and other digits for another pairing value or another epoch.
        self.assertEqual(api.pending_confirm(south.keys.record())["digits"], pending["digits"])
        other = north.keys.record()
        other[records.PAIR_FILE_PRIVATE[0]] = secrets.token_hex(records.PAIRING_BYTES)
        self.assertNotEqual(api.pending_confirm(other)["digits"], pending["digits"])
        self.assertNotEqual(api.pending_confirm({**north.keys.record(), "epoch": 2})["digits"], pending["digits"])

    def test_a_rekey_opens_its_own_confirmation(self):
        for distrust in (False, True):
            with self.subTest(distrust=distrust):
                north = fakes.FakeSite("north", "south")
                self.run_as(north)
                north.keys.rekey(distrust=distrust)
                pending = call(api.status, role="owner").data["pending_confirm"]
                self.assertEqual((pending["kind"], pending["epoch"], pending["distrust"], pending["pair"]),
                                 ("rekey", 2, distrust, north.pair))
                self.assertEqual(pending["revision"], north.revision)

    def test_viewer_and_operator_get_no_revision_and_no_pending_confirm(self):
        self.north.keys.rekey()
        for role in ("viewer", "operator"):
            with self.subTest(role=role):
                answer = call(api.status, role=role)
                self.assertEqual(answer.code, 200)
                self.assertEqual(set(answer.data), {"exchange", "carrier"})

    def test_the_carrier_part_of_the_status(self):
        north = self.north
        self.assertEqual(call(api.status, role="viewer").data["carrier"],
                         {"fetch": None, "push": None, "rewrite_supported": None, "habit_broken": False})
        report = {"at": north.now, "result": "ok", "detail": None}
        north.reports.append({"fetch": report,
                              "push": {**report, "result": "force_refused", "detail": "rule"},
                              "rewrite_supported": False})
        north.habit_broken = True
        carrier = call(api.status, role="viewer").data["carrier"]
        self.assertEqual((carrier["fetch"]["result"], carrier["push"]["result"],
                          carrier["rewrite_supported"], carrier["habit_broken"]),
                         ("ok", "force_refused", False, True))

    def test_a_key_file_that_cannot_be_read_refuses(self):
        with patch.object(self.north.keys, "record", side_effect=OSError("an invented reason")):
            answer = call(api.status, role="owner")
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))

    def test_an_owner_gets_no_confirmation_for_a_cut_pairing(self):
        north = self.north
        call(api.cut, body={"revision": north.revision})
        answer = call(api.status, role="owner")
        self.assertEqual((answer.code, answer.data["exchange"]["state"], answer.data["pending_confirm"]),
                         (200, "cut", None))


class CutTests(ApiCase):
    def test_the_cut_is_at_once_and_cancels_the_open_external_triggers(self):
        north = self.north
        north.outbox.add("message")                    # numbered before the cut
        cancelled = []
        north.cancel_external = lambda: cancelled.append(True)
        answer = call(api.cut, body={"revision": north.revision})
        self.assertEqual((answer.code, answer.data), (200, {"state": "cut"}))
        self.assertEqual(north.state, "cut")
        self.assertEqual(cancelled, [True])            # C4.3: the open `external` triggers go with the cut
        # C4.1: the next `in` answers `cut`, the next `need` answers `cut`, and no envelope is numbered.
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "cut")
        self.assertEqual(north.need()["state"], "cut")
        self.assertIsNone(north.outbox.add("message"))
        self.assertEqual(len(north.outbox.rows), 1)
        # A cut ends only by a new pairing, and a second cut answers the same.
        self.assertEqual(call(api.cut, body={"revision": north.revision}).code, 200)

    def test_the_cut_works_alone_from_the_page(self):
        # No passkey touch: the route row of the cut is the owner's, without a touch (C4.2).
        self.assertEqual(routes.PERMISSIONS[("POST", "/api/exchange/cut")], "owner")
        # The partner silent and the carrier stopped: an invited site that knows no partner, and nothing of
        # the partner or of the outbox changed by the cut.
        north, south = fakes.invited_sites()
        self.run_as(north)
        before = (south.state, dict(south.seen), list(south.outbox.rows), len(north.outbox.rows))
        self.assertEqual(call(api.cut, body={"revision": north.revision}).data, {"state": "cut"})
        self.assertEqual(north.state, "cut")
        self.assertEqual((south.state, dict(south.seen), list(south.outbox.rows), len(north.outbox.rows)),
                         before)

    def test_the_room_stays_readable_and_its_copies_go_after_the_cut(self):
        north = self.north
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")
        # A copy of each message row: a cut that changed a body would show in the comparison below.
        kept, external = [dict(message) for message in north.messages], north.receipts.snapshot()["external"]
        self.assertEqual(call(api.cut, body={"revision": north.revision}).code, 200)
        # History, the stream and the feed return the same messages, and the external row keeps its chip.
        self.assertEqual(north.messages, kept)
        self.assertEqual(north.receipts.snapshot()["external"], external)
        # The purge still works after the cut, and sends nothing (C4.4).
        rows, rewrite = list(north.outbox.rows), north.outbox.rewrite
        self.assertEqual(call(api.purge, body={"revision": north.revision}).data, {"removed": 1})
        self.assertEqual([message["body"] for message in north.messages], [api.REMOVED_WORDS])
        self.assertEqual((north.outbox.rows, north.outbox.rewrite), (rows, rewrite))

    def test_f11_a_start_after_the_cut_write_cancels_again(self):
        north = self.north
        cancelled = []
        north.cancel_external = lambda: cancelled.append(True)
        # The cut's write happened, and the server stopped before its transaction: the start reads `cut`.
        north.keys.cut()
        self.assertEqual(api.start_pass(north), "cut")
        self.assertEqual(cancelled, [True])
        # A start that finds no cut cancels nothing.
        other, _ = fakes.two_sites()
        self.assertEqual(api.start_pass(other), "confirmed")
        self.assertEqual(len(cancelled), 1)

    def test_the_cut_refuses_what_it_must(self):
        north = self.north
        # A role below owner: the caller's role is checked before the handler does anything (section 3.13).
        for role in ("viewer", "operator"):
            with self.subTest(role=role):
                answer = call(api.cut, body={"revision": north.revision}, role=role)
                self.assertEqual((answer.code, answer.data), refused(403, "exchange_not_owner"))
        # A key file that cannot be read: nothing is assumed.
        with patch.object(north.keys, "cut", side_effect=OSError("an invented reason")):
            answer = call(api.cut, body={"revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertEqual(north.state, "confirmed")


class PurgeTests(ApiCase):
    def test_purge_removes_the_local_copies_and_sends_nothing(self):
        north = self.north
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("receipt")), "taken")
        rows, rewrite = list(north.outbox.rows), north.outbox.rewrite
        answer = call(api.purge, body={"revision": north.revision})
        self.assertEqual((answer.code, answer.data), (200, {"removed": 1}))
        self.assertEqual([message["body"] for message in north.messages], [api.REMOVED_WORDS])
        # Nothing was sent: no envelope numbered, no rewrite raised, and the seen rows keep their place.
        self.assertEqual((north.outbox.rows, north.outbox.rewrite), (rows, rewrite))
        self.assertEqual(sorted(row["verdict"] for row in north.seen.values()), ["taken", "taken"])
        # Safe to repeat.
        self.assertEqual(call(api.purge, body={"revision": north.revision}).data, {"removed": 1})

    def test_a_site_with_no_external_messages_removes_none(self):
        self.assertEqual(call(api.purge, body={"revision": self.north.revision}).data, {"removed": 0})

    def test_purge_when_a_table_cannot_be_read_refuses(self):
        north = self.north
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")
        kept = [message["body"] for message in north.messages]
        with patch.object(north, "seen", Unreadable()):
            answer = call(api.purge, body={"revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        # Nothing was assumed: no local copy was replaced.
        self.assertEqual([message["body"] for message in north.messages], kept)

    def test_purge_after_a_cut_refuses_nothing(self):
        north = self.north
        call(api.cut, body={"revision": north.revision})
        self.assertEqual(call(api.purge, body={"revision": north.revision}).data, {"removed": 0})


class HoldTests(ApiCase):
    def test_again_opens_a_held_stream_and_the_number_can_come_again(self):
        north = self.north
        self.held(north, "bad_mac")
        answer = call(api.hold, body=self.hold_body(north, "again"))
        self.assertEqual((answer.code, answer.data["state"], answer.data["need"]), (200, "open", 1))
        self.assertIsNone(north.stream(north.partner, 1)["held_n"])
        # The repaired envelope of the same number passes now.
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")

    def test_skip_settles_the_current_number(self):
        north = self.north
        self.held(north, "bad_mac")
        answer = call(api.hold, body=self.hold_body(north, "skip"))
        self.assertEqual((answer.code, answer.data["state"], answer.data["need"]), (200, "open", 2))
        self.assertEqual(north.seen[(north.partner, 1, 1)]["verdict"], "skipped")

    def test_skip_is_unavailable_for_a_newer_format_and_again_still_opens_it(self):
        north = fakes.FakeSite("north", "south")
        self.run_as(north)
        self.held(north, "newer_format")
        answer = call(api.hold, body=self.hold_body(north, "skip"))
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        answer = call(api.hold, body=self.hold_body(north, "again"))
        self.assertEqual((answer.code, answer.data["state"]), (200, "open"))

    def test_resume_habit_clears_a_break_of_habit(self):
        north = self.north
        north.habit_broken = True
        body = {"pair": north.pair, "origin": north.partner, "epoch": 1, "held_n": None,
                "action": "resume_habit", "revision": north.revision}
        answer = call(api.hold, body=body)
        self.assertEqual((answer.code, answer.data), (200, {"resume": 1, "rewrite": 1}))
        self.assertEqual((north.outbox.resume, north.outbox.rewrite), (1, 1))

    def test_hold_refuses_a_state_that_the_action_does_not_fit(self):
        north = self.north
        self.held(north, "bad_mac")
        body = self.hold_body(north, "skip")
        cases = [("a stale pair", {**body, "pair": "0" * 16}),
                 ("a stream that is not there", {**body, "origin": "7" * 16}),
                 ("a later epoch", {**body, "epoch": 2}),
                 ("a held number that is not there", {**body, "held_n": 9}),
                 ("an action of none of the three", {**body, "action": "again_and_skip"}),
                 ("a held number with resume_habit", {**body, "action": "resume_habit"}),
                 ("resume_habit while the carrier goes on", {**body, "action": "resume_habit", "held_n": None})]
        for name, changed in cases:
            with self.subTest(name):
                answer = call(api.hold, body=changed)
                self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        # A stream that is not held refuses `again` too.
        fresh = fakes.FakeSite("north", "south")
        self.run_as(fresh)
        answer = call(api.hold, body={"pair": fresh.pair, "origin": fresh.partner, "epoch": 1, "held_n": None,
                                      "action": "again", "revision": fresh.revision})
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))

    def test_skip_refuses_a_hold_at_an_older_number(self):
        north = self.north
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")   # `need` is 2 now
        # An envelope over the limit at an older number holds at that number, below `need`.
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message", n=1,
                                                                    size=records.MAX_LINE + 1)), "too_large")
        stream = north.stream(north.partner, 1)
        self.assertEqual((stream["state"], stream["held_why"], stream["held_n"], stream["need"]),
                         ("held", "too_large", 1, 2))
        # The route refuses before it calls the inbox: a hold whose number is not the `need` is not settled.
        with patch.object(north.inbox, "skip") as skip:
            answer = call(api.hold, body=self.hold_body(north, "skip"))
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        skip.assert_not_called()

    def test_hold_after_a_cut_refuses(self):
        north = self.north
        call(api.cut, body={"revision": north.revision})
        answer = call(api.hold, body=self.hold_body(north, "again"))
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_cut"))

    def test_hold_when_a_table_cannot_be_read_refuses(self):
        north = self.north
        self.held(north, "bad_mac")
        with patch.object(north.inbox, "again", side_effect=OSError("an invented reason")):
            answer = call(api.hold, body=self.hold_body(north, "again"))
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertEqual(north.stream(north.partner, 1)["state"], "held")


class DeleteTests(ApiCase):
    def test_delete_answers_removed_and_asked(self):
        north = self.north
        north.outbox.add("message")
        row = north.outbox.rows[0]
        answer = call(api.delete, body={"seq": row["seq"]}, role="operator")
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": "asked"}))
        # A `gone` envelope takes the place of the row, a rewrite is asked, and the removal is recorded.
        self.assertEqual(row["type"], "gone")
        self.assertEqual(north.outbox.rewrite, 1)
        self.assertEqual([entry["by"] for entry in north.retention.rows], ["local"])

    def test_a_message_that_is_not_of_this_site_is_refused(self):
        north = self.north
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")
        outside = next(row["seq"] for row in north.seen.values())     # a message that came from outside
        cases = [("an external message", outside), ("no message at all", 999_999),
                 ("a seq that is none", None), ("a seq as text", "400"), ("a seq that is a flag", True)]
        for name, seq in cases:
            with self.subTest(name):
                answer = call(api.delete, body={"seq": seq}, role="operator")
                self.assertEqual((answer.code, answer.data), refused(422, "not_own_message"))

    def test_delete_after_a_cut_refuses(self):
        north = self.north
        north.outbox.add("message")
        row = north.outbox.rows[0]
        call(api.cut, body={"revision": north.revision})
        answer = call(api.delete, body={"seq": row["seq"]}, role="operator")
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_cut"))

    def test_delete_when_a_table_cannot_be_written_refuses(self):
        north = self.north
        north.outbox.add("message")
        row = north.outbox.rows[0]
        with patch.object(north.retention, "remove", side_effect=OSError("an invented reason")):
            answer = call(api.delete, body={"seq": row["seq"]}, role="operator")
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertEqual(row["type"], "message")     # nothing was assumed


class RoleAndRevisionTests(ApiCase):
    def test_a_role_below_owner_is_refused_on_every_write_but_delete(self):
        north = self.north
        bodies = [(api.cut, {"revision": north.revision}),
                  (api.purge, {"revision": north.revision}),
                  (api.hold, {"pair": north.pair, "origin": north.partner, "epoch": 1, "held_n": None,
                              "action": "again", "revision": north.revision})]
        for handler, body in bodies:
            for role in ("viewer", "operator"):
                with self.subTest(handler=handler.__name__, role=role):
                    answer = call(handler, body=body, role=role)
                    self.assertEqual((answer.code, answer.data), refused(403, "exchange_not_owner"))
        # `delete` is the operator's: `server.py` checks its role before the handler (section 3.13), so this
        # handler checks no role, and an operator's delete works.
        north.outbox.add("message")
        row = north.outbox.rows[0]
        self.assertEqual(call(api.delete, body={"seq": row["seq"]}, role="operator").code, 200)

    def test_a_stale_revision_changes_nothing(self):
        north = self.north
        bodies = [{"revision": north.revision + 1},
                  {"revision": north.revision + 1, "action": "again"},
                  {"revision": north.revision + 1, "action": "resume_habit", "held_n": None}]
        for handler in (api.cut, api.purge, api.hold):
            for body in bodies:
                with self.subTest(handler=handler.__name__):
                    answer = call(handler, body=body)
                    self.assertEqual((answer.code, answer.data), refused(409, "stale_revision"))
        # Not `==` alone: True is no revision.
        answer = call(api.cut, body={"revision": True})
        self.assertEqual((answer.code, answer.data), refused(409, "stale_revision"))
        self.assertEqual((north.state, len(north.outbox.rows)), ("confirmed", 0))

    def test_every_route_answers_no_exchange_for_a_room_with_none(self):
        cases = [(api.status, "viewer"), (api.cut, "owner"), (api.purge, "owner"), (api.hold, "owner"),
                 (api.delete, "operator")]
        for handler, role in cases:
            with self.subTest(handler=handler.__name__):
                answer = call(handler, body={}, role=role, room="nowhere")
                self.assertEqual((answer.code, answer.data), refused(404, "no_exchange"))


if __name__ == "__main__":
    unittest.main()