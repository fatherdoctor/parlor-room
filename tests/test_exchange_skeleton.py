"""The skeleton of the exchange room: the shared records, the start check, the contract fixture, the fakes and
the stand-in server of the carrier socket (docs/designs/v05-exchange-room.md, section 7, task 2).

One table per promise, with the like cases together. Every site, member and text is invented, each pairing
value is made at run time, and the only socket is a Unix socket in a temporary folder.
"""

import inspect
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import exchange
from parlor_room.exchange import records

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM


EXCHANGE_ROOM = {"id": "exchange", "kind": "shared", "exchange": {"site_slug": "north"}}
LOCAL_ROOM = {"id": "desk", "kind": "local"}
# The stand-in of each interface of a site, and the real thing of the branch that replaces it: the name inside
# the module of the class the stand-in stands in for, or `None` for a module of plain functions.
STAND_INS = {"keys": "Keys", "inbox": None, "outbox": None, "border": None, "roster": "Roster",
             "receipts": None, "retention": None}


def shape(function, drop):
    """The parameters of one call as `(name, kind)` pairs, without the first `drop` of them. The kind says whether
    the call takes the value beside it or only behind a `*`, which is half of what a parameter is."""
    parameters = list(inspect.signature(function).parameters.values())[drop:]
    return [(parameter.name, parameter.kind.name) for parameter in parameters]


def package(*, missing=(), unfinished=(), broken=()):
    """The package with some module files missing, some placeholders, and some that fail on another import."""
    def find(full):
        name = full.rsplit(".", 1)[-1]
        if name in missing:
            raise ModuleNotFoundError(f"No module named {full!r}", name=full)
        if name in broken:
            raise ModuleNotFoundError("No module named 'elsewhere'", name="elsewhere")
        found = SimpleNamespace(running=lambda settings: ("running", settings))
        if name in unfinished:
            found.BUILT = False
        return found
    return patch.object(exchange, "import_module", side_effect=find)


class RecordsTests(unittest.TestCase):
    """The records agree with themselves and with the contract fixture."""

    def test_the_sizes_fit_into_each_other(self):
        full = b"a" * records.MAX_LINE
        offer = records.Offer(FIXTURE["sites"]["south"]["site"], 1, 1, full, "0" * records.MAC_HEX)
        request = fakes.FakeSite().request("in", **fakes.offered(offer))
        self.assertEqual(len(request["line"]), records.MAX_BASE64_LINE)
        self.assertLess(len(json.dumps(request)) + 1, records.SOCKET_LINE_MAX)
        self.assertEqual(len(offer.mac.encode() + b" " + full + b"\n"), records.MAX_CHUNK_LINE)
        # One page of `out` is the page size, or one full envelope alone: both fit into one socket line.
        self.assertLess(max(records.OUT_PAGE_BYTES, records.MAX_BASE64_LINE) + 1024, records.SOCKET_LINE_MAX)

    def test_every_table_has_an_owner_among_the_modules_and_a_row_in_the_fixture(self):
        self.assertEqual(set(FIXTURE["rows"]), set(records.TABLES))
        for name, table in records.TABLES.items():
            with self.subTest(table=name):
                self.assertIn(table.owner, exchange.MODULES)
                self.assertEqual(set(FIXTURE["rows"][name]), set(table.columns))
                self.assertLessEqual(set(table.primary), set(table.columns))

    def test_every_envelope_of_the_fixture_has_the_fields_of_its_type(self):
        self.assertEqual({payload["type"] for payload in FIXTURE["envelopes"].values()},
                         set(records.ENVELOPE_TYPES))
        for name, payload in FIXTURE["envelopes"].items():
            with self.subTest(envelope=name):
                required, optional = records.TYPE_FIELDS[payload["type"]]
                names = set(payload) - set(records.ENVELOPE_FIELDS) - {records.FREE_FIELD}
                self.assertLessEqual(set(records.ENVELOPE_FIELDS), set(payload))
                self.assertLessEqual(set(required), names)
                self.assertLessEqual(names, set(required) | set(optional))
                self.assertFalse(set(payload) & set(records.FORBIDDEN_FIELDS))
                self.assertEqual((payload["v"], payload["pair"]), (records.CONTRACT_VERSION, FIXTURE["pair"]))

    def test_every_verb_of_the_fixture_has_the_fields_of_its_request(self):
        examples = {verb: example for verb, example in FIXTURE["socket"].items() if verb != "error"}
        self.assertEqual(set(examples), set(records.SOCKET_VERBS))
        for verb, example in examples.items():
            with self.subTest(verb=verb):
                self.assertEqual(set(example["request"]), set(records.SOCKET_REQUESTS[verb]))
        self.assertEqual(set(FIXTURE["socket"]["need"]["answer"]), set(records.NEED_FIELDS))
        self.assertEqual(set(FIXTURE["snapshot"]), set(records.SNAPSHOT_FIELDS))


class StartTests(unittest.TestCase):
    """A configuration with an `exchange` block starts only when the whole family is built."""

    def test_an_exchange_room_is_refused_while_any_module_is_not_built(self):
        record = SimpleNamespace(id="exchange", exchange=SimpleNamespace(site_slug="north"))
        for name in exchange.MODULES:
            for how in ("missing", "unfinished"):
                with self.subTest(module=name, how=how), package(**{how: (name,)}):
                    for rooms in ([LOCAL_ROOM, EXCHANGE_ROOM], [record]):
                        with self.assertRaises(ValueError) as refused:
                            exchange.start_check(rooms)
                        self.assertIn(name, str(refused.exception))
                    with self.assertRaises(ValueError):
                        exchange.start(SimpleNamespace(rooms=[EXCHANGE_ROOM]))

    def test_a_local_room_starts_all_the_same(self):
        local = [LOCAL_ROOM, SimpleNamespace(id="desk"), {"id": "attic", "exchange": None}]
        # Nothing of the family is there, and nothing of it is asked for.
        with package(missing=exchange.MODULES) as finder:
            for rooms in (local, [], None):
                with self.subTest(rooms=rooms):
                    self.assertIsNone(exchange.start_check(rooms))
            with exchange.start(SimpleNamespace(rooms=local)) as running:
                self.assertIsNone(running)
        finder.assert_not_called()

    def test_a_built_family_starts(self):
        settings = SimpleNamespace(rooms=[LOCAL_ROOM, EXCHANGE_ROOM])
        with package():
            self.assertIsNone(exchange.start_check(settings.rooms))
            self.assertEqual(exchange.start(settings), ("running", settings))

    def test_a_broken_module_is_never_read_as_not_built(self):
        with package(broken=("inbox",)), self.assertRaises(ModuleNotFoundError):
            exchange.start_check([EXCHANGE_ROOM])

    def test_only_an_approved_name_is_a_module(self):
        self.assertIs(exchange.module("records"), records)
        for name in ("store", "", None, "records.py"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                exchange.module(name)
        with package(missing=("inbox",)), self.assertRaises(exchange.NotBuilt):
            exchange.module("inbox")


class SocketCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="exchange-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = str(self.folder / "carrier.sock")
        self.north, self.south = fakes.two_sites()
        self.server = fakes.StandInServer(self.north, self.path).start()
        self.addCleanup(self.server.stop)

    def ask(self, request):
        return fakes.ask(self.path, request)

    def new_site(self):
        """A new North behind the same socket."""
        self.north, self.south = fakes.two_sites()
        self.server.site = self.north
        return self.north

    def stored(self):
        """Everything that a request could change."""
        north = self.north
        return json.dumps([north.need(), sorted(north.seen), north.messages, north.reports,
                           north.border.counts, [row["state"] for row in north.outbox.rows]], sort_keys=True)


class ContractTests(SocketCase):
    """Each fake and the stand-in server answer with the shape of the contract fixture."""

    def assert_shape(self, name, example, value):
        with self.subTest(shape=name):
            self.assertEqual(fakes.shape_errors(example, value), [])

    def test_the_comparison_finds_another_shape(self):
        example = FIXTURE["socket"]["out"]["answer"]
        for name, change in (("a name too many", {"newest": 1}), ("another kind", {"more": 1}),
                             ("no object", {"through": 3})):
            with self.subTest(name):
                self.assertNotEqual(fakes.shape_errors(example, {**example, **change}), [])
        self.assertNotEqual(fakes.shape_errors(example, {"files": [{"epoch": 1}], "more": True, "through": None}), [])

    def test_the_socket_answers(self):
        north, socket_examples = self.north, FIXTURE["socket"]
        north.outbox.add("hello")
        north.outbox.add("message")
        offer = north.from_partner("hello")
        requests = north.sample_requests(offer)
        forged = north.request("tip", **fakes.offered(offer._replace(mac="0" * records.MAC_HEX)))
        self.assert_shape("tip refused", socket_examples["tip"]["refused"], self.ask(forged))
        for verb in records.SOCKET_VERBS:
            answer = self.ask(requests.get(verb, {"type": "need"}))
            self.assert_shape(verb, socket_examples[verb]["answer"], answer)
            self.assert_shape(verb + " request", socket_examples[verb]["request"],
                              requests.get(verb, {"type": "need"}))
        self.assertEqual(self.server.requests, ["tip", *records.SOCKET_VERBS])
        self.assertEqual(len(self.ask(requests["out"])["files"]), 2)
        self.assertEqual(len(self.ask({"type": "need"})["streams"]), 1)

    def test_the_fakes(self):
        north, rows = self.north, FIXTURE["rows"]
        north.outbox.add("message")
        # What South seals, North takes: the two fakes hold one pairing.
        hello = self.south.outbox.add("hello")
        self.assertEqual(north.inbox.take(ROOM, self.south.site, 1, 1, hello["line"], hello["mac"]), "taken")
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")
        north.retention.remove(1)
        self.assert_shape("outbox", rows["exchange_outbox"], north.outbox.rows[0])
        self.assert_shape("seen", rows["exchange_seen"], north.seen[(north.partner, 1, 2)])
        self.assert_shape("stream", rows["exchange_streams"], north.stream(north.partner, 1))
        self.assert_shape("member", rows["exchange_members"], north.roster.rows[0])
        self.assert_shape("deleted", rows["exchange_deleted"], north.retention.rows[0])
        self.assert_shape("snapshot", FIXTURE["snapshot"], north.receipts.snapshot())
        self.assertEqual(set(north.keys.record()), set(records.PAIR_FILE_FIELDS))
        self.assertEqual(set(north.border.settings), set(records.BORDER))


class SocketLimitTests(SocketCase):
    """The limits of the carrier socket, as the stand-in server keeps them."""

    def test_the_envelope_limit_is_for_the_decoded_bytes(self):
        cases = FIXTURE["socket_cases"]["decoded_size"]
        self.assertEqual([case["bytes"] for case in cases], [records.MAX_LINE, records.MAX_LINE + 1])
        for case in cases:
            size, verdict = case["bytes"], case["answer"]["verdict"]
            after = "held" if case["stream"] == "held" else "taken"
            with self.subTest(size=size):
                north = self.new_site()
                offer = north.from_partner("message", size=size)
                self.assertEqual(len(offer.line), size)
                self.assertEqual(self.ask(north.request("in", **fakes.offered(offer))), {"verdict": verdict})
                stream = north.stream(north.partner, 1)
                self.assertEqual((stream["state"], stream["need"], len(north.messages)),
                                 ("open", 2, 1) if verdict == "taken" else ("held", 1, 0))
                # A verified tip leaves a hold in place.
                following = north.from_partner("message")
                tip = self.ask(north.request("tip", **fakes.offered(following)))
                self.assertEqual(tip, {"ok": True, "newest": following.n})
                self.assertEqual((stream["need"], stream["state"]), (following.n, case["stream"]))
                self.assertEqual(self.ask(north.request("in", **fakes.offered(following))), {"verdict": after})

    def test_a_line_over_the_socket_limit_is_refused_before_it_is_parsed(self):
        body = b'{"type":"need"}\n'
        for size, error in ((records.SOCKET_LINE_MAX, None), (records.SOCKET_LINE_MAX + 1, "too_large")):
            with self.subTest(size=size):
                answer = self.ask(b" " * (size - len(body)) + body)
                self.assertEqual(answer.get("error"), error)
                self.assertEqual("api" in answer, error is None)

    def test_a_stale_pair_and_another_version_change_nothing(self):
        self.north.outbox.add("hello")
        requests = self.north.sample_requests()
        before = self.stored()
        for case in FIXTURE["socket_cases"]["after_need"]:
            for verb, request in requests.items():
                with self.subTest(case["name"], verb=verb):
                    changed = {**request, **case.get("change", {})}
                    changed.pop(case.get("without"), None)
                    self.assertEqual(self.ask(changed), case["answer"])
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.server.requests, [])
        # The same requests as they are do change something: the check above was no empty one.
        self.assertEqual(self.ask(requests["in"]), {"verdict": "taken"})
        self.assertNotEqual(self.stored(), before)

    def test_requests_that_are_no_request(self):
        requests = self.north.sample_requests()
        cases = [b"\n", b"not json\n", b"[]\n", b'{"type":"take"}\n', b"\xff\xfe\n",
                 b"[" * 200_000 + b"\n", {"type": ["need"]}, {"type": {}}, {"type": None},
                 {"type": "need", "api": 1},
                 {**requests["status"], "push": {"at": 1, "result": ["ok"], "detail": None}},
                 {**requests["status"], "push": {"at": 1, "result": "ok", "detail": {}}},
                 {**requests["out"], "limit": records.OUT_LIMIT + 1}, {**requests["out"], "limit": 0},
                 {**requests["out"], "after": 3}, {**requests["in"], "line": "not base64!"},
                 {**requests["in"], "newest": 9}, {**requests["tip"], "n": 0},
                 {**requests["status"], "fetch": {"at": 1, "result": "fine", "detail": None}}]
        for case in cases:
            with self.subTest(case=str(case)[:80]):
                self.assertEqual(self.ask(case), {"error": "bad_request"})
        # A check value that is text, and no check value, is for the inbox: it gets a verdict.
        for value in ("\u00e9" * records.MAC_HEX, ""):
            with self.subTest(value=value):
                self.new_site()
                request = {**self.north.sample_requests()["in"], "mac": value}
                self.assertEqual(self.ask(request), {"verdict": "bad_mac"})

    def test_socket_positions_fit_the_four_byte_epoch(self):
        requests = self.north.sample_requests()
        for epoch in FIXTURE["socket_cases"]["epochs"]:
            for verb, field in (("in", None), ("tip", None), ("out", "after"), ("published", "through")):
                with self.subTest(epoch=epoch, verb=verb):
                    request = requests[verb]
                    changed = {field: {**request[field], "epoch": epoch}} if field else {"epoch": epoch}
                    answer = self.ask({**request, **changed})
                    if epoch == 4294967295:
                        self.assertNotIn("error", answer)
                    else:
                        self.assertEqual(answer, {"error": "bad_request"})

    def test_status_detail_is_a_short_machine_word_or_null(self):
        request = self.north.sample_requests()["status"]
        for case in FIXTURE["socket_cases"]["status_details"]:
            for field in ("fetch", "push"):
                with self.subTest(detail=case["detail"], field=field):
                    before = len(self.north.reports)
                    report = {**request[field], "detail": case["detail"]}
                    self.assertEqual(self.ask({**request, field: report}), case["answer"])
                    self.assertEqual(len(self.north.reports) - before, int("ok" in case["answer"]))

    def test_a_page_of_out_never_passes_its_bytes_on_the_wire(self):
        counts = set()
        for step in range(20):
            north = self.new_site()
            # Two envelopes that together end just under, at or just over the page size.
            north.outbox.add("message", size=75_000)
            north.outbox.add("message", size=78_390 + 3 * step)
            both = fakes.wire({"files": [{"epoch": offer.epoch, "n": offer.n, "mac": offer.mac,
                                          "line": fakes.offered(offer)["line"]} for offer in north.outbox.offers()],
                               "more": False, "through": {"epoch": 1, "n": 2}})
            page = self.ask(north.request("out", after=fakes.position((1, 0)), limit=records.OUT_LIMIT))
            with self.subTest(step=step):
                self.assertLessEqual(len(fakes.wire(page)), records.OUT_PAGE_BYTES)
                self.assertEqual(len(page["files"]), 2 if len(both) <= records.OUT_PAGE_BYTES else 1)
            counts.add(len(page["files"]))
        self.assertEqual(counts, {1, 2})        # the table does cross the limit

    def test_one_page_of_out_stops_at_the_count_and_at_the_size(self):
        north = self.north
        for _ in range(60):
            north.outbox.add("gone")
        page = self.ask(north.request("out", after=fakes.position((1, 0)), limit=records.OUT_LIMIT))
        self.assertEqual(([entry["n"] for entry in page["files"]], page["more"], page["through"]),
                         (list(range(1, 51)), True, {"epoch": 1, "n": 60}))
        page = self.ask(north.request("out", after=fakes.position((1, 50)), limit=records.OUT_LIMIT))
        self.assertEqual(([entry["n"] for entry in page["files"]], page["more"]), (list(range(51, 61)), False))
        north = self.new_site()
        for _ in range(3):
            north.outbox.add("message", x={"pad": "a" * 90_000})
        page = self.ask(north.request("out", after=fakes.position((1, 0)), limit=records.OUT_LIMIT))
        self.assertEqual(([entry["n"] for entry in page["files"]], page["more"]), ([1], True))

    def test_one_caller_at_a_time_and_only_the_carrier(self):
        with fakes.Caller(self.path) as first:
            self.assertEqual(first.ask({"type": "need"})["api"], records.API_VERSION)
            self.assertEqual(self.ask({"type": "need"}), {"error": "busy"})
            self.assertEqual(first.ask({"type": "need"})["pair"], self.north.pair)
        other = str(self.folder / "other.sock")
        with fakes.StandInServer(self.north, other, carrier_uid=os.getuid() + 1) as closed:
            self.assertIsNone(fakes.ask(other, {"type": "need"}))
            self.assertEqual((closed.refused, closed.requests), (1, []))

    def test_after_a_cut(self):
        north = self.north
        north.outbox.add("hello")
        requests = north.sample_requests()
        north.keys.cut()
        self.assertEqual({verb: self.ask(request) for verb, request in requests.items() if verb != "status"},
                         {"out": {"error": "unavailable"}, "published": {"error": "unavailable"},
                          "tip": {"ok": False, "verdict": "cut"}, "in": {"verdict": "cut"}})
        self.assertEqual(self.ask({"type": "need"})["state"], "cut")
        self.assertIsNone(north.outbox.add("message"))


class StandInTests(SocketCase):
    """What the stand-in server does wrong on purpose, and the order of its inbox."""

    def test_half_a_line_changes_nothing(self):
        request = json.dumps(self.north.sample_requests()["in"]).encode("utf-8")
        before = self.stored()
        with fakes.Caller(self.path) as caller:
            caller.send(request)        # no newline: the end comes first
            caller.channel.shutdown(fakes.socket.SHUT_WR)
            self.assertIsNone(caller.answer())
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.ask(request + b"\n"), {"verdict": "taken"})

    def test_a_lost_answer_and_a_restart(self):
        north = self.north
        north.outbox.add("hello")
        request = north.sample_requests()["in"]
        self.server.lose = 1
        self.assertIsNone(self.ask(request))
        self.assertEqual(self.ask(north.request("published", through=fakes.position((1, 1)), rewrite=None)),
                         {"ok": True})
        self.server.restart()
        # The work of the lost answer was done, and the site kept it over the restart.
        self.assertEqual(self.ask(request), {"verdict": "duplicate"})
        need = self.ask({"type": "need"})
        self.assertEqual((need["streams"][0]["need"], need["out_after"]), (2, {"epoch": 1, "n": 1}))

    def test_short_reads_and_an_unknown_version(self):
        self.server.piece = 7
        self.north.api = records.API_VERSION + 1
        need = self.ask({"type": "need"})
        self.assertEqual((need["api"], need["pair"]), (records.API_VERSION + 1, self.north.pair))

    def test_a_removal_asks_for_a_rewrite_until_it_is_published(self):
        north = self.north
        north.outbox.add("hello")
        north.outbox.add("message", body="An invented line that is removed.")
        north.retention.remove(2)
        self.assertEqual(self.ask({"type": "need"})["rewrite"], 1)
        page = self.ask(north.request("out", after=fakes.position((1, 0)), limit=records.OUT_LIMIT))
        self.assertNotIn(b"removed", b"".join(fakes.base64.b64decode(entry["line"]) for entry in page["files"]))
        for rewrite, pending in ((0, 1), (1, None)):
            self.ask(north.request("published", through=fakes.position((1, 2)), rewrite=rewrite))
            self.assertEqual(self.ask({"type": "need"})["rewrite"], pending)

    def test_the_verdicts_of_the_inbox(self):
        def other_mac(north):
            return north.from_partner("hello")._replace(mac="0" * records.MAC_HEX)

        def own_origin(north):
            return north.from_partner("hello")._replace(origin=north.site)

        def unknown_sender(north):
            return north.from_partner("message", sender="0" * 12)

        def over_the_limit(north):
            north.border.refuse[FIXTURE["envelopes"]["message"]["sender"]] = "rate"
            return north.from_partner("message")

        def paused(north):
            north.border.settings["paused_outside"] = True
            return north.from_partner("message")

        def paused_control(north):
            north.border.settings["paused_outside"] = True
            return north.from_partner("tombstone")

        def unconfirmed(north):
            north.state = "accepted"
            return north.from_partner("message")

        def unreadable_table(north):
            north.broken = True
            return north.from_partner("hello")

        # (name, the offer, the verdict, the stream state, `need`, stored messages)
        cases = [("a hello", lambda north: north.from_partner("hello"), "taken", "open", 2, 0),
                 ("a message", lambda north: north.from_partner("message"), "taken", "open", 2, 1),
                 ("a later number", lambda north: north.from_partner("message", n=2), "gap", "open", 1, 0),
                 ("another check value", other_mac, "bad_mac", "held", 1, 0),
                 ("this site as the origin", own_origin, "origin", "open", 1, 0),
                 ("a closed epoch", lambda north: north.from_partner("hello", epoch=2), "epoch_closed", "open", 1, 0),
                 ("a newer format", lambda north: north.from_partner("hello", v=2), "newer_format", "held", 1, 0),
                 ("a forbidden field", lambda north: north.from_partner("message", hop=1), "shape", "open", 2, 0),
                 ("a field too many", lambda north: north.from_partner("gone", body="x"), "shape", "open", 2, 0),
                 ("an unknown type", lambda north: north.from_partner("gone", type="poll"), "unknown_type",
                  "open", 2, 0),
                 ("an unknown kind", lambda north: north.from_partner("message", kind="poll"), "unknown_kind",
                  "open", 2, 0),
                 ("an unknown sender", unknown_sender, "unknown_member", "open", 2, 0),
                 ("over the border number", over_the_limit, "rate", "open", 2, 0),
                 ("outside messages paused", paused, "paused", "open", 2, 0),
                 ("a control envelope while paused", paused_control, "taken", "open", 2, 0),
                 ("before the confirmation", unconfirmed, "unpaired", "open", 1, 0),
                 ("a table that cannot be read", unreadable_table, "full", "open", 1, 0)]
        for name, make, verdict, state, need, stored in cases:
            with self.subTest(name):
                north = self.new_site()
                offer = make(north)
                self.assertEqual(north.inbox.take(ROOM, *offer), verdict)
                stream = north.stream(north.partner, 1)
                self.assertEqual((stream["state"], stream["need"], len(north.messages)), (state, need, stored))
                # No text of a message that was not taken stays anywhere.
                if not stored:
                    self.assertNotIn(FIXTURE["envelopes"]["message"]["body"], self.stored())

    def test_a_field_outside_its_limits_is_settled_as_shape(self):
        message, roster = FIXTURE["envelopes"]["message"], FIXTURE["envelopes"]["roster"]
        member = roster["members"][0]
        # (name, the envelope, its changes, the verdict)
        cases = [("a body at the limit", "message", {"body": "a" * records.MAX_BODY}, "taken"),
                 ("a body over the limit", "message", {"body": "a" * (records.MAX_BODY + 1)}, "shape"),
                 ("a blank body", "message", {"body": " \n"}, "shape"),
                 ("a control character", "message", {"body": "a\x1b[0m"}, "shape"),
                 ("a body that is no text", "message", {"body": ["a"]}, "shape"),
                 ("a sender that is no text", "message", {"sender": {}}, "shape"),
                 ("a kind that is no text", "message", {"kind": []}, "shape"),
                 ("a reference of dots", "message", {"ref": {**message["ref"], "id": ".."}}, "shape"),
                 ("a free object that is none", "message", {"x": 1}, "shape"),
                 ("a full roster", "roster", {"members": [member] * records.ROOM_MEMBERS}, "taken"),
                 *[(f"a handle of length {len(handle)}", "roster", {"members": [{**member, "handle": handle}]},
                    expected) for handle, expected in (("a", "shape"), ("ab", "taken"), ("a" * 24, "taken"),
                                                        ("a" * 25, "shape"), ("everyone", "shape"))],
                 ("a member too many", "roster", {"members": [member] * (records.ROOM_MEMBERS + 1)}, "shape"),
                 ("a roster over its bytes", "roster", {"size": records.ROSTER_BYTES + 1}, "shape"),
                 ("a target without a number", "tombstone", {"target": {"epoch": 1}}, "shape"),
                 ("no JSON", "message", {"line": b"{"}, "shape"),
                 ("nesting without end", "message", {"line": b"[" * 90_000}, "shape")]
        for name, envelope, changes, verdict in cases:
            with self.subTest(name):
                north = self.new_site()
                offer = north.from_partner(envelope, **changes)
                self.assertEqual(self.ask(north.request("in", **fakes.offered(offer))), {"verdict": verdict})
                self.assertEqual(north.stream(north.partner, 1)["need"], 2)
                self.assertEqual(len(north.messages), int(verdict == "taken" and envelope == "message"))

    def offer(self, offer):
        """The verdict of one offer, over the socket."""
        return self.ask(self.north.request("in", **fakes.offered(offer)))["verdict"]

    def test_the_inviter_learns_its_partner_from_the_first_hello(self):
        def invited(**changes):
            self.north, self.south = fakes.invited_sites()
            self.server.site = self.north
            vars(self.north).update(changes)
            return self.north

        north = invited()
        need = self.ask({"type": "need"})
        self.assertEqual((need["state"], need["partner"], need["streams"]), ("invited", None, []))
        hello = north.from_partner("hello")
        late = fakes.NOW + records.INVITATION_SECONDS
        # (name, the change of the site, the offer, the verdict): none of them pins a partner.
        cases = [("another check value", {}, hello._replace(mac="0" * records.MAC_HEX), "bad_mac"),
                 ("no hello", {}, {"name": "message"}, "unpaired"),
                 ("a later number", {}, {"name": "hello", "n": 2}, "gap"),
                 ("the slug of this site", {}, {"name": "hello", "site_slug": "north"}, "shape"),
                 ("after the invitation", {"now": late}, {"name": "hello"}, "unpaired"),
                 ("this site itself", {}, {"name": "hello", "origin": north.site}, "origin")]
        for name, changes, offer, verdict in cases:
            with self.subTest(name):
                north = invited(**changes)
                if isinstance(offer, dict):
                    offer = north.from_partner(**offer)
                self.assertEqual(self.offer(offer), verdict)
                self.assertEqual((north.partner, north.streams), (None, {}))
                with self.assertRaises(ValueError):
                    north.keys.confirm()

        north = invited()
        self.assertEqual(self.offer(self.south.outbox.offers()[0]), "taken")
        self.assertEqual((north.partner, north.partner_slug, north.partner_label),
                         (self.south.site, self.south.site_slug, self.south.label))
        self.assertEqual(self.ask({"type": "need"})["streams"][0]["need"], 2)
        # A second site with the same invitation is refused, and known to the page.
        self.assertEqual(self.offer(north.from_partner("hello", origin="7" * 16)), "origin")
        self.assertEqual((north.partner, north.second_origin), (self.south.site, "7" * 16))
        self.assertEqual(self.offer(north.from_partner("message")), "unpaired")
        north.keys.confirm()
        self.assertEqual(self.ask({"type": "need"})["state"], "confirmed")
        self.assertEqual(self.offer(north.from_partner("message")), "taken")
        # The other site takes what the Confirm numbered.
        for hello in north.outbox.offers():
            self.assertEqual(self.south.inbox.take(ROOM, *hello), "taken")

    def test_both_sites_exchange_hellos_before_the_first_message(self):
        north, south = fakes.invited_sites()
        paths = (self.path, str(self.folder / "partner.sock"))
        self.server.site = north
        self.assertEqual(len(north.pairing), 32)

        def read_out(site, path, after):
            request = site.request("out", after=fakes.position((1, after)), limit=records.OUT_LIMIT)
            return fakes.ask(path, request)["files"]

        with fakes.StandInServer(south, paths[1]):
            directions = ((north, south, *paths), (south, north, *reversed(paths)))

            def cross(after, expected_type, confirmed=None):
                for sender, receiver, send_path, receive_path in directions:
                    with self.subTest(site=sender.site_slug, after=after):
                        [entry] = read_out(sender, send_path, after)
                        payload = json.loads(fakes.base64.b64decode(entry["line"]))
                        self.assertEqual((entry["n"], payload["type"]), (after + 1, expected_type))
                        if confirmed is not None:
                            self.assertIs(payload["confirmed"], confirmed)
                        request = receiver.request("in", origin=sender.site, **entry)
                        self.assertEqual(fakes.ask(receive_path, request), {"verdict": "taken"})

            for site, _, path, _ in directions:
                site.outbox.add("message")
                self.assertEqual(read_out(site, path, 1), [])
            cross(0, "hello", False)
            for site, _, path, _ in directions:
                site.keys.confirm()
                for name in ("roster", "message"):
                    site.outbox.add(name)
                self.assertEqual(read_out(site, path, 2), [])
            cross(1, "hello", True)
            for site, _, _, _ in directions:
                site.outbox.add("roster")
            cross(2, "roster")
            for site, _, _, _ in directions:
                site.outbox.add("message")
            cross(3, "message")

    def test_a_key_change_drains_the_old_epoch_first(self):
        north, south = self.north, self.south
        south.outbox.add("message")
        south.keys.accept(north.keys.rekey())
        self.assertEqual(set(north.keys.record()["next"]), set(records.PAIR_FILE_NEXT_FIELDS))
        south.keys.confirm()
        self.assertIsNone(south.outbox.add("message"))      # it waits for the new epoch
        last, hello = south.outbox.offers()
        self.assertEqual((hello.epoch, hello.n), (2, 1))
        self.assertEqual(self.offer(hello), "unpaired")     # not before the Confirm here
        north.keys.confirm()
        self.assertEqual([(row["epoch"], row["need"]) for row in self.ask({"type": "need"})["streams"]],
                         [(1, 1), (2, 1)])
        # The pending epoch takes the confirmed `hello` and nothing else.
        for offer in (north.from_partner("message", epoch=2), north.from_partner("hello", epoch=2, confirmed=False)):
            self.assertEqual(self.offer(offer), "unpaired")
        self.assertEqual((self.offer(hello), north.epoch), ("taken", 2))
        self.assertEqual(self.offer(north.from_partner("message")), "gap")      # the old epoch is not drained
        self.assertEqual(self.offer(last), "taken")
        self.assertEqual(north.stream(south.site, 1)["state"], "closed")
        self.assertEqual(self.offer(north.from_partner("message", epoch=1)), "epoch_closed")
        self.assertEqual(self.offer(last), "duplicate")
        self.assertEqual(set(north.keys.record()["closed"][0]), set(records.PAIR_FILE_CLOSED_FIELDS))
        # South switches in its turn, and the message that waited gets the next number.
        self.assertEqual(south.inbox.take(ROOM, *north.outbox.offers()[0]), "taken")
        waited = south.outbox.offers()[-1]
        self.assertEqual((waited.epoch, waited.n, self.offer(waited)), (2, 2, "taken"))

    def test_a_key_change_with_distrust_closes_the_old_epoch_at_once(self):
        north, south = self.north, self.south
        south.outbox.add("message")
        south.keys.accept(north.keys.rekey(distrust=True))
        south.keys.confirm()
        north.keys.confirm()
        last, hello = south.outbox.offers()
        self.assertEqual([self.offer(offer) for offer in (last, hello, last)], ["distrusted", "taken", "distrusted"])
        self.assertEqual(self.offer(north.from_partner("message")), "taken")
        self.assertEqual(len(north.messages), 1)

    def test_the_same_number_twice(self):
        north = self.north
        first = north.from_partner("message")
        self.assertEqual(north.inbox.take(ROOM, *first), "taken")
        self.assertEqual(north.inbox.take(ROOM, *first), "duplicate")
        gone = north.from_partner("gone", n=1)
        self.assertEqual(north.inbox.take(ROOM, *gone), "duplicate")
        other = north.from_partner("message", n=1, body="Another invented line.")
        self.assertEqual(north.inbox.take(ROOM, *other), "fork")
        stream = north.stream(north.partner, 1)
        self.assertEqual((stream["state"], stream["held_why"], len(north.messages)), ("held", "fork", 1))
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "held")
        north.inbox.again(ROOM, north.partner, 1, pair=north.pair, held_n=stream["held_n"])
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message")), "taken")


class StandInShapeTests(unittest.TestCase):
    """Each stand-in takes the parameters the real module of the branch gives the same call."""

    def test_each_stand_in_takes_what_its_real_module_takes(self):
        """A route built against a stand-in must work on the real module too, so every public method of a
        stand-in that the real module also names takes the same parameters, in the same order, each in the same
        place: beside the call or only behind a `*`.

        The defaults are not compared. A stand-in gives one the real module leaves out, so the calls the tests
        still make work: `keys.confirm` takes `apply` from its caller, and the calls here give it none.

        A stand-in stays for a part that is not built yet. `StandInServer` is the other end of the socket that
        `carrier_socket` implements, not a stand-in for it, and the carrier it stands in for (`carrier`,
        `carrier_git`) has no module on this branch, so it is not compared. A call of a stand-in that the real
        thing has no name for is the stand-in's own, and is not compared either: `FakeRetention.remove` is one,
        and `retention` names `delete`, which takes the transaction the stand-in does not hold."""
        site = fakes.FakeSite()
        stood = {name for name in exchange.MODULES
                 if getattr(site, name, None).__class__.__module__ == fakes.__name__}
        self.assertEqual(stood, set(STAND_INS))
        for name in exchange.MODULES:
            if name not in stood:
                continue
            try:
                module = exchange.module(name)
            except exchange.NotBuilt:
                continue                       # a part that is not built yet keeps its stand-in as it is
            holder = STAND_INS[name]
            real = getattr(module, holder) if holder else module
            stand_in = getattr(site, name)
            for call, method in inspect.getmembers(type(stand_in), inspect.isfunction):
                if call.startswith("_"):
                    continue
                other = getattr(real, call, None)
                if not callable(other):
                    continue                   # the real thing has no name for this call
                own = shape(method, 1)                            # without `self`
                theirs = shape(other, 1 if holder else 0)         # a real class method takes `self` too
                with self.subTest(module=name, call=call):
                    self.assertEqual(own, theirs)


class StandInRefusalTests(unittest.TestCase):
    """A stand-in refuses a call the way the real module refuses it, for the values it holds itself."""

    def test_a_stand_in_refuses_what_its_real_module_refuses(self):
        """One table of two calls. `keys.Keys.switch` refuses a pair, an epoch or a call with no change pending
        with `ValueError("exchange_state")` (`keys.py`, `_require`), so the stand-in must refuse the same and not
        fail on the state it holds. `receipts.snapshot` answers a `link` word behind the `state` it gives
        (`receipts.py`, `link`), so a stand-in that takes a `state` must move the word with it."""
        site = fakes.FakeSite()
        for state, word in (("cut", "cut"), ("invited", "pending"), ("confirmed", "current")):
            with self.subTest(call="receipts.snapshot", state=state):
                answer = site.receipts.snapshot(state=state)
                self.assertEqual((answer["state"], answer["link"]), (state, word))
        with self.subTest(call="keys.switch"), self.assertRaises(ValueError) as raised:
            site.keys.switch(site.pair, site.epoch, 0, settled=0)
        self.assertEqual(raised.exception.args, ("exchange_state",))


if __name__ == "__main__":
    unittest.main()
