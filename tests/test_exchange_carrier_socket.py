"""The server side of the carrier socket (docs/designs/v05-exchange-room.md, section 3.5).

The real socket in a temporary folder, in front of the fakes of the contract. Every site, member and text is
invented, and each pairing value is made at run time.
"""

import base64
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import audit
from parlor_room.exchange import api, carrier_socket, envelope, inbox, keys, outbox, records
from parlor_room.room import store
from test_exchange_running import configure

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM

NEED = {"type": "need"}


class Behind:
    """A fake site that keeps the contract of `carrier_socket.Site`. `between` runs at the start of each call: after
    the socket has checked the request, and before the call has any effect."""

    def __init__(self, fake):
        self.fake, self.room, self.keys = fake, fake.room, fake.keys
        self.inbox = self.outbox = self
        self.between = lambda: None

    def need(self):
        return self.fake.need()

    def check(self, pair, cut=False):
        self.between()
        if pair != self.fake.pair or cut and self.fake.state == "cut":
            raise carrier_socket.StalePair

    def take(self, room, *offer, pair):
        self.check(pair)
        return self.fake.inbox.take(room, *offer, pair=pair)

    def tip(self, room, *offer, pair):
        self.check(pair)
        return self.fake.inbox.tip(room, *offer, pair=pair)

    def streams(self, room, *, pair):
        self.check(pair)
        return {ROOM: self.fake.need()["streams"]}[room]

    def page(self, after, limit, *, pair):
        self.check(pair, cut=True)
        return self.fake.outbox.page(self.room, after, limit, pair=pair)

    def mark_published(self, through, rewrite, *, pair):
        self.check(pair, cut=True)
        rows = self.fake.outbox.rows
        # With nothing numbered yet, the start of the first epoch is the one place there is.
        if through > ((rows[-1]["epoch"], rows[-1]["n"]) if rows else (self.fake.epoch, 0)):
            raise ValueError("Not numbered yet")
        self.fake.outbox.mark_published(self.room, through, rewrite, pair=pair)

    def cursor(self, *, pair):
        self.check(pair)
        return {name: self.fake.need()[name] for name in ("out_after", "oldest", "rewrite", "resume")}


class SocketCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="exchange-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "carrier.sock"
        self.north, self.south = fakes.two_sites()
        self.server = self.serve(self.north, self.path)
        # Every audit record of a test, read back as it was written; an unknown field is an error.
        self.log = io.StringIO()
        for change in (patch("sys.stderr", self.log), patch.object(audit, "_STRICT_FIELDS", True)):
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(carrier_socket.REPORTS.clear)

    def serve(self, site, path, uid=None):
        server = carrier_socket.CarrierSocket(Behind(site), path, os.getuid() if uid is None else uid)
        server.start()
        self.addCleanup(server.stop)
        return server

    def ask(self, request, path=None):
        return fakes.ask(path or self.path, request)

    def page(self, site, after=0, limit=records.OUT_LIMIT):
        return site.request("out", after=fakes.position((1, after)), limit=limit)

    def records(self):
        return [(row["action"], row["result"], row.get("room_id"))
                for row in map(json.loads, self.log.getvalue().splitlines())]

    def stored(self):
        """Everything that a request could change."""
        north = self.north
        return json.dumps([north.need(), sorted(north.seen), north.messages, north.border.counts,
                           [row["state"] for row in north.outbox.rows], carrier_socket.REPORTS], sort_keys=True)


class CallerTests(SocketCase):
    """Who gets the one place, and for how long."""

    def test_another_account_gets_no_byte_and_one_audit_record(self):
        other = self.folder / "other.sock"
        self.serve(self.north, other, uid=os.getuid() + 1)
        with fakes.Caller(other) as caller:
            # Nothing was sent: the server decides before it reads.
            self.assertEqual(caller.channel.recv(1), b"")
        self.assertIsNone(self.ask(NEED, other))
        self.assertEqual(self.records(), [("exchange_carrier", "peer_refused", ROOM)] * 2)

    def test_another_account_does_not_learn_that_the_place_is_taken(self):
        with fakes.Caller(self.path) as first:
            first.ask(NEED)
            for answer in ({"return_value": os.getuid() + 1}, {"side_effect": OSError}):
                with self.subTest(answer), patch.object(carrier_socket, "peer_uid", **answer):
                    self.assertIsNone(self.ask(NEED))

    def test_a_second_connection_is_busy_and_the_first_goes_on(self):
        with fakes.Caller(self.path) as first:
            self.assertEqual(first.ask(NEED)["api"], 1)
            with fakes.Caller(self.path) as second:
                self.assertEqual(second.answer(), {"error": "busy"})
                self.assertEqual(second.channel.recv(1), b"")
            self.assertEqual(first.ask(NEED)["pair"], self.north.pair)
        self.assertEqual(self.ask(NEED)["api"], 1)

    def test_half_a_line_changes_nothing(self):
        request = json.dumps(self.north.sample_requests()["in"]).encode()
        before = self.stored()
        for end in ("the end", "the timeout"):
            with self.subTest(end), fakes.Caller(self.path) as caller:
                caller.send(request)
                if end == "the end":
                    caller.channel.shutdown(socket.SHUT_WR)
                # The server ends it, with no answer: an error here is the time limit of the caller.
                self.assertEqual(caller.channel.recv(1), b"")
                self.assertEqual(self.stored(), before)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.ask(request + b"\n"), {"verdict": "taken"})

    def test_a_byte_now_and_then_does_not_keep_the_place(self):
        with fakes.Caller(self.path) as caller:
            began = time.monotonic()
            with self.assertRaises(OSError):
                while time.monotonic() < began + 4:
                    caller.channel.sendall(b" ")
                    time.sleep(0.1)
        self.assertEqual(self.ask(NEED)["api"], 1)

    def test_a_caller_that_does_not_read_loses_the_place(self):
        for _ in range(3):
            self.north.outbox.add("message", size=90_000)
        with patch.object(carrier_socket, "WRITE_SECONDS", 0.2), fakes.Caller(self.path) as caller:
            caller.send((json.dumps(self.page(self.north)).encode() + b"\n") * 8)
            deadline = time.monotonic() + 4
            while (answer := self.ask(NEED)) == {"error": "busy"} and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertEqual(answer["api"], 1)


class RequestTests(SocketCase):
    """What is refused before it has an effect."""

    def test_a_line_over_the_limit_is_refused_before_it_is_parsed(self):
        body = b'{"type":"need"}\n'
        fits = b" " * (records.SOCKET_LINE_MAX - len(body)) + body
        self.assertEqual(self.ask(fits)["api"], 1)
        with patch.object(carrier_socket.json, "loads", side_effect=AssertionError("parsed")) as parse:
            for name, line in (("one byte more", b" " + fits), ("no end", b" " * (records.SOCKET_LINE_MAX + 1)),
                               ("far more", b" " * 2_000_000 + body)):
                with self.subTest(name), socket.socket(socket.AF_UNIX) as channel:
                    channel.settimeout(5)
                    channel.connect(str(self.path))
                    channel.sendall(line)       # it is read to its end: no broken pipe
                    self.assertEqual(channel.makefile("rb").readline(), b'{"error":"too_large"}\n')
                    channel.shutdown(socket.SHUT_WR)
                    self.assertEqual(channel.recv(1), b"")
            parse.assert_not_called()

    def test_malformed_requests(self):
        requests = self.north.sample_requests()
        report = requests["status"]["fetch"]
        cases = [b"\n", b"not json\n", b"[]\n", b"\xff\xfe\n", b"[" * 200_000 + b"\n", b'{"type":"take"}\n',
                 b'{"type":[]}\n', {}, {**NEED, "api": 1}]
        changes = {
            "out": [{"limit": 0}, {"limit": 51}, {"limit": True}, {"after": 3}, {"after": {"epoch": 1}},
                    {"after": {"epoch": 1, "n": -1}}, {"api": 2}, {"api": True},
                    {"api": "1"}, {"more": 1}],
            "published": [{"through": None}, {"rewrite": "1"}, {"rewrite": -1}, {"api": 2}],
            # `newest` is never the word of a carrier: it could forge one to drop a backlog.
            "in": [{"newest": 9}, {"line": "YWJj!"}, {"line": "YQ"}, {"line": 1}, {"mac": None}, {"origin": 1},
                   {"n": 0}, {"n": 1.0}, {"n": 2 ** 63}, {"api": 2}],
            "tip": [{"newest": 9}, {"line": "not base64!"}, {"n": 0}, {"api": 2}],
            "status": [{"fetch": None}, {"push": {**report, "result": "fine"}}, {"fetch": {**report, "at": "now"}},
                       {"push": {**report, "path": "x"}}, {"push": {**report, "result": ["ok"]}},
                       {"fetch": {**report, "detail": {}}}, {"rewrite_supported": 1}, {"api": 2}]}
        cases += [{**requests[verb], **change} for verb, rows in changes.items() for change in rows]
        cases += [{name: value for name, value in request.items() if name != "api"} for request in requests.values()]
        before = self.stored()
        for case in cases:
            with self.subTest(case=str(case)[:200]):
                self.assertEqual(self.ask(case), {"error": "bad_request"})
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.records(), [])

    def test_the_cases_of_the_contract(self):
        requests, cases = self.north.sample_requests(), FIXTURE["socket_cases"]
        table = [({**requests["status"], field: {**requests["status"][field], "detail": case["detail"]}}, case["answer"])
                 for case in cases["status_details"] for field in ("fetch", "push")]
        for case in cases["after_need"]:
            for request in requests.values():
                changed = {**request, **case.get("change", {})}
                changed.pop(case.get("without"), None)
                table.append((changed, case["answer"]))
        # A pass that has not fetched yet has no time to give.
        table.append(({**requests["status"], "fetch": {**requests["status"]["fetch"], "at": None}}, {"ok": True}))
        for request, answer in table:
            with self.subTest(request=str(request)[:200]):
                self.assertEqual(self.ask(request), answer)
        for epoch in cases["epochs"]:
            for verb, field in (("in", None), ("tip", None), ("out", "after"), ("published", "through")):
                with self.subTest(verb, epoch=epoch):
                    change = {field: {**requests[verb][field], "epoch": epoch}} if field else {"epoch": epoch}
                    self.assertEqual(self.ask({**requests[verb], **change}) == {"error": "bad_request"},
                                     epoch != records.MAX_EPOCH)

    def test_a_delayed_request_of_an_earlier_pair_changes_nothing(self):
        self.north.outbox.add("hello")
        requests = self.north.sample_requests()
        requests["published"]["through"] = fakes.position((1, 1))
        self.north.pair = "0123456789abcdef"        # a cut and a new pairing came between
        before = self.stored()
        for verb, request in requests.items():
            with self.subTest(verb):
                self.assertEqual(self.ask(request), {"error": "unavailable"})
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.records(), [])
        # Under the pair of now, the same requests do change something.
        self.assertEqual(self.ask({**requests["published"], "pair": self.north.pair}), {"ok": True})
        self.assertNotEqual(self.stored(), before)

    def test_a_new_pairing_between_the_check_and_the_call_changes_nothing(self):
        self.north.outbox.add("hello")
        old = self.north.pair
        requests = self.north.sample_requests()
        requests["published"]["through"] = fakes.position((1, 1))
        called = []

        def replaced():
            called.append(self.north.pair)
            self.north.pair = "0123456789abcdef"

        self.server.site.between = replaced
        before = self.stored().replace(old, "0123456789abcdef")
        for verb in ("out", "published", "tip", "in"):
            with self.subTest(verb):
                self.north.pair = old
                self.assertEqual(self.ask(requests[verb]), {"error": "unavailable"})
                self.assertEqual(self.stored(), before)
        self.assertEqual(called, [old] * 4)         # each request had passed the check
        self.assertEqual(self.records(), [])        # and it is a stale pair, no failure

    def test_before_both_confirmed_the_page_and_its_end_know_only_hello(self):
        north, south = fakes.invited_sites()
        self.server.site = Behind(north)
        hello = south.outbox.offers()[0]
        self.assertEqual(self.ask(north.request("in", **fakes.offered(hello))), {"verdict": "taken"})

        def pages():
            """The numbers, `more` and the end of a page: whole, of one envelope, and after the first one."""
            answers = [self.ask(self.page(north, after, limit)) for after, limit in ((0, 50), (0, 1), (1, 50))]
            return [([row["n"] for row in page["files"]], page["more"], page["through"]["n"]) for page in answers]

        self.assertIsNone(north.outbox.add("message"))
        self.assertEqual(pages(), [([1], False, 1), ([1], False, 1), ([], False, 1)])
        fakes.confirm(north)        # here, and not yet at the partner
        self.assertIsNone(north.outbox.add("message"))
        self.assertEqual(pages(), [([1, 2], False, 2), ([1], True, 2), ([2], False, 2)])
        too_far = north.request("published", through=fakes.position((1, 3)), rewrite=None)
        self.assertEqual(self.ask(too_far), {"error": "unavailable"})
        self.assertEqual([row["state"] for row in north.outbox.rows], ["queued"] * 2)
        # The confirmed `hello` of the partner opens the way.
        south.inbox.take(ROOM, *north.outbox.offers()[0], pair=south.pair)
        fakes.confirm(south)
        hello = south.outbox.offers()[-1]
        self.assertEqual(self.ask(north.request("in", **fakes.offered(hello))), {"verdict": "taken"})
        north.outbox.add("message")
        self.assertEqual(pages(), [([1, 2, 3], False, 3), ([1], True, 3), ([2, 3], False, 3)])
        self.assertEqual(self.ask(too_far), {"ok": True})

    def test_published_never_passes_the_newest_numbered_envelope(self):
        # (how many are numbered, the place, whether it is taken)
        cases = [(0, (1, 0), True), (0, (1, 1), False), (0, (2, 0), False),
                 (2, (1, 0), True), (2, (1, 2), True), (2, (1, 3), False), (2, (2, 0), False)]
        for count, place, taken in cases:
            with self.subTest(count=count, place=place):
                site, _ = fakes.two_sites()
                self.server.site = Behind(site)
                for _ in range(count):
                    site.outbox.add("message")
                request = site.request("published", through=fakes.position(place), rewrite=None)
                self.assertEqual(self.ask(request), {"ok": True} if taken else {"error": "unavailable"})
                self.assertEqual(self.ask(NEED)["out_after"], fakes.position(place if taken else (1, 0)))

    def test_an_outbox_that_numbers_too_much_gives_nothing_before_the_confirm(self):
        for site in fakes.invited_sites():      # the one that invited, and the one that accepted
            with self.subTest(site.state):
                self.server.site = Behind(site)
                site.outbox._number("message", 1)       # past the check of `add`
                self.assertEqual(self.ask(self.page(site)), {"error": "unavailable"})
                site.state = "confirmed"
                self.assertEqual(len(self.ask(self.page(site))["files"]), 2)

    def test_a_report_during_a_new_pairing_is_not_kept(self):
        now = self.north.keys.record()
        for second in ({**now, "pair": "0123456789abcdef"}, OSError("unreadable")):
            with self.subTest(second=second), patch.object(self.north.keys, "record", side_effect=[now, second]):
                carrier_socket.REPORTS[ROOM] = "the one before"
                self.assertEqual(self.ask(self.north.sample_requests()["status"]), {"error": "unavailable"})
                self.assertEqual(carrier_socket.REPORTS[ROOM], "the one before")

    def test_a_cut_between_the_check_and_the_call(self):
        self.north.outbox.add("hello")
        requests = self.north.sample_requests()
        requests["published"]["through"] = fakes.position((1, 1))
        cut = self.north.keys.cut
        for verb, answer in (("out", {"error": "unavailable"}), ("published", {"error": "unavailable"}),
                             ("tip", {"ok": False, "verdict": "cut"}), ("in", {"verdict": "cut"})):
            with self.subTest(verb):
                self.north.state, self.server.site.between = "confirmed", cut
                before = self.stored()
                self.assertEqual(self.ask(requests[verb]), answer)
                self.assertEqual(self.north.state, "cut")       # the socket had seen the state before it
                self.north.state = "confirmed"
                self.assertEqual(self.stored(), before)
        self.assertEqual(self.records(), [])

    def test_after_a_cut(self):
        self.north.outbox.add("hello")
        requests = self.north.sample_requests()
        requests["published"]["through"] = fakes.position((1, 1))
        # Only the key file says so: the socket relies on no other module for it.
        cut = {**self.north.keys.record(), "state": "cut"}
        before = self.stored()
        with patch.object(self.north.keys, "record", return_value=cut):
            for verb, answer in (("in", {"verdict": "cut"}), ("tip", {"ok": False, "verdict": "cut"}),
                                 ("out", {"error": "unavailable"}), ("published", {"error": "unavailable"})):
                with self.subTest(verb):
                    self.assertEqual(self.ask(requests[verb]), answer)
        self.assertEqual(self.stored(), before)
        self.north.keys.cut()
        self.assertEqual(self.ask(NEED)["state"], "cut")


class AnswerTests(SocketCase):
    """What an answer holds, and what it never holds."""

    def test_every_answer_has_the_shape_of_the_contract(self):
        self.north.outbox.add("hello")
        self.north.stream(self.south.site, 1)
        requests = {"need": NEED, **self.north.sample_requests()}
        for verb, example in FIXTURE["socket"].items():
            if verb != "error":
                with self.subTest(verb):
                    answer = self.ask(requests[verb])
                    self.assertEqual(fakes.shape_errors(example["answer"], answer), [])
                    self.assertNotIn("error", answer)
        self.assertEqual(self.ask(NEED)["api"], 1)
        self.assertEqual(carrier_socket.REPORTS[ROOM],
                         {name: requests["status"][name] for name in ("pair", "fetch", "push", "rewrite_supported")})

    def test_tip_takes_nothing_and_believes_only_the_inbox(self):
        offer = self.north.from_partner("message", n=7)
        # All of it is right but the check value.
        forged = self.north.from_partner("message", n=900)._replace(mac="0" * records.MAC_HEX)
        for name, sent, answer, newest in (("forged", forged, {"ok": False, "verdict": "bad_mac"}, 0),
                                           ("real", offer, {"ok": True, "newest": 7}, 7)):
            with self.subTest(name):
                self.assertEqual(self.ask(self.north.request("tip", **fakes.offered(sent))), answer)
                stream = self.north.stream(self.south.site, 1)
                self.assertEqual((stream["newest_verified"], stream["need"], self.north.messages), (newest, 1, []))

    def test_no_answer_holds_a_key_or_a_text_of_the_partner(self):
        north, text = self.north, "An invented line of the partner."
        north.outbox.add("message", body="A line of this site.")
        taken = north.from_partner("message", body=text)
        north.keys.rekey()
        record = north.keys.record()
        private = [*(record[name] for name in records.PAIR_FILE_PRIVATE), record["next"]["secret"]]
        # Modules that hand over far more than they were asked for.
        need, page, tip = north.need, north.outbox.page, north.inbox.tip
        extra = {**record, "body": text}

        def place(value):
            return value and {**extra, **value}

        north.need = lambda: {**extra, **need(), "streams": [{**extra, **row} for row in need()["streams"]],
                              "out_after": place(need()["out_after"]), "oldest": place(need()["oldest"])}
        north.outbox.page = lambda room, after, limit, *, pair: {
            **extra, **page(room, after, limit, pair=pair),
            "files": [{**extra, **row} for row in page(room, after, limit, pair=pair)["files"]],
            "through": place(page(room, after, limit, pair=pair)["through"])}
        north.inbox.tip = lambda *offer, **kwargs: {**extra, **tip(*offer, **kwargs)}
        requests = {"need": NEED, **north.sample_requests(taken)}
        for verb in ("in", *records.SOCKET_VERBS):
            for request in (requests[verb], {**requests[verb], "extra": 1}):
                answer = self.ask(request)
                lines = b"".join(base64.b64decode(row["line"]) for row in answer.get("files", ()))
                with self.subTest(verb, answer=str(answer)[:200]):
                    for secret in (*private, text):
                        self.assertNotIn(secret, json.dumps(answer) + lines.decode())
        self.assertEqual(north.messages[0]["body"], text)       # it was there to be told

    def test_an_error_behind_the_socket_is_unavailable_and_tells_nothing(self):
        requests = {"need": NEED, **self.north.sample_requests()}
        broken = patch.object(self.north.keys, "record", side_effect=OSError("/invented/key.json"))
        with broken, patch.object(self.north, "need", side_effect=OSError("/invented/key.json")):
            for verb, request in requests.items():
                with self.subTest(verb):
                    self.assertEqual(self.ask(request), {"error": "unavailable"})
        self.assertEqual(self.records(), [("exchange_carrier", "failed", ROOM)] * len(requests))
        self.assertNotIn("invented", self.log.getvalue())
        # A word outside the contract never reaches the carrier.
        with patch.object(self.north.inbox, "take", return_value="fine"):
            self.assertEqual(self.ask(requests["in"]), {"error": "unavailable"})
        with patch.object(self.north.inbox, "tip", return_value={"ok": False, "verdict": "fine"}):
            self.assertEqual(self.ask(requests["tip"]), {"error": "unavailable"})
        self.assertEqual(self.ask(requests["in"]), {"verdict": "taken"})


class SizeTests(SocketCase):
    def test_a_page_of_out_stops_at_the_count_and_at_the_size(self):
        # (name, the bytes of each envelope, or None as it is, `after`, `limit`, the numbers of the page, `more`)
        cases = [("the count", [None] * 60, 0, 50, range(1, 51), True), ("the rest", [None] * 60, 50, 50, range(51, 61), False),
                 ("exactly the count", [None] * 50, 0, 50, range(1, 51), False), ("a lower limit", [None] * 3, 0, 2, (1, 2), True),
                 ("the size", [60_000] * 4, 0, 50, (1, 2), True), ("large ones", [90_000] * 3, 0, 50, (1,), True),
                 ("nothing", [], 0, 50, (), False)]
        for name, sizes, after, limit, numbers, more in cases:
            for bounded in (True, False):
                with self.subTest(name, bounded=bounded):
                    site, _ = fakes.two_sites()
                    self.server.site = Behind(site)
                    for size in sizes:
                        site.outbox.add("message", size=size)
                    if not bounded:         # an outbox that gives all it has
                        page = site.outbox.page
                        with patch.object(records, "OUT_PAGE_BYTES", 10 ** 9):
                            everything = page(ROOM, (1, after), 10 ** 9, pair=site.pair)
                        site.outbox.page = lambda room, after, limit, *, pair: everything
                    answer = self.ask(self.page(site, after, limit))
                    self.assertEqual(([row["n"] for row in answer["files"]], answer["more"]), (list(numbers), more))
                    self.assertEqual(answer["through"], fakes.position((1, len(sizes))) if sizes else None)
                    if len(numbers) > 1:
                        self.assertLessEqual(len(fakes.wire(answer)), records.OUT_PAGE_BYTES)

    def test_the_size_of_a_page_is_that_of_its_line_on_the_wire(self):
        counts = set()
        for step in range(20):
            site, _ = fakes.two_sites()
            self.server.site = Behind(site)
            # Two envelopes that together end just under, at or just over the page size.
            site.outbox.add("message", size=75_000)
            site.outbox.add("message", size=78_390 + 3 * step)
            with patch.object(records, "OUT_PAGE_BYTES", 10 ** 9):
                both = site.outbox.page(ROOM, (1, 0), 50, pair=site.pair)
            site.outbox.page = lambda room, after, limit, *, pair: both
            answer = self.ask(self.page(site))
            with self.subTest(step):
                self.assertEqual(len(answer["files"]), 2 if len(fakes.wire(both)) <= records.OUT_PAGE_BYTES else 1)
            counts.add(len(answer["files"]))
        self.assertEqual(counts, {1, 2})

    def test_an_envelope_that_no_page_can_hold_is_refused(self):
        for size in (records.MAX_LINE + 1, 160_000):
            with self.subTest(size):
                self.north.outbox.rows.clear()
                self.north.outbox.add("message", size=size)
                self.assertEqual(self.ask(self.page(self.north)), {"error": "unavailable"})

    def test_no_answer_is_longer_than_a_line(self):
        need = self.north.need()
        room = records.SOCKET_LINE_MAX - 1 - len(json.dumps({**need, "repository": ""}, separators=(",", ":")))
        for size, fits in ((room, True), (room + 1, False)):
            with self.subTest(size), patch.object(self.north, "repository", "a" * size):
                answer = self.ask(NEED)
                self.assertEqual(answer.get("error"), None if fits else "unavailable")

    def test_a_full_envelope_crosses_and_one_byte_more_reaches_the_inbox(self):
        self.serve(self.south, self.folder / "south.sock")
        row = self.north.outbox.add("message", size=records.MAX_LINE)
        self.assertEqual(len(row["line"]), records.MAX_LINE)
        entry = self.ask(self.page(self.north))["files"][0]
        self.assertEqual((len(entry["line"]), base64.b64decode(entry["line"])), (records.MAX_BASE64_LINE, row["line"]))
        request = self.south.request("in", origin=self.north.site, **entry)
        self.assertLess(len(json.dumps(request)) + 1, records.SOCKET_LINE_MAX)
        self.assertEqual(self.ask(request, self.folder / "south.sock"), {"verdict": "taken"})
        # The limit is for the decoded bytes, and it is the inbox that holds the stream.
        over = self.north.from_partner("message", size=records.MAX_LINE + 1)
        self.assertEqual(self.ask(self.north.request("in", **fakes.offered(over))), {"verdict": "too_large"})
        stream = self.north.stream(self.south.site, 1)
        self.assertEqual((stream["state"], stream["held_why"], stream["need"]), ("held", "too_large", 1))
        self.assertEqual(self.north.border.counts, {"too_large": 1})

    def test_damaged_bytes_reach_the_inbox_as_they_are(self):
        offer = self.north.from_partner("hello")._replace(line=b"\xff\x00 {", mac="no check value")
        with patch.object(self.north.inbox, "take", return_value="bad_mac") as take:
            self.assertEqual(self.ask(self.north.request("in", **fakes.offered(offer))), {"verdict": "bad_mac"})
        take.assert_called_once_with(ROOM, *offer, pair=self.north.pair)

    def test_base64_in_another_spelling_never_reaches_the_inbox(self):
        offer = self.north.from_partner("hello")
        with patch.object(self.north.inbox, "take") as take:
            for line in ("YWJj=", "YWJj==", "YWJ=", "YWJj\n", "YWJ", "-_-_"):
                with self.subTest(line=line):
                    self.assertEqual(self.ask(self.north.request("in", **{**fakes.offered(offer), "line": line})),
                                     {"error": "bad_request"})
        take.assert_not_called()


class RunningTests(SocketCase):
    """The server context uses the registered room and its pairing file."""

    def setUp(self):
        super().setUp()
        private = self.folder / "private"
        private.mkdir(mode=0o700)
        self.settings = configure(private, self.folder)
        self.addCleanup(store.configure, ())
        self.room = self.settings.rooms[0].id
        self.other = self.folder / "running.sock"
        self.partner = keys.Keys(self.folder / "other", self.room, "south", "Kite")
        self.file = keys.Keys(private / "pair", self.room, "north", "Moss")
        self.file.accept(self.partner.invite())

    def test_need_never_mixes_two_pairings(self):
        with carrier_socket.running(self.settings):
            for name, expected in (("streams", ["streams"]), ("cursor", ["streams", "cursor"])):
                with self.subTest(name=name):
                    calls = []

                    def record_read(read, field):
                        def between(*args, **kwargs):
                            calls.append(field)
                            if field == name:
                                self.file.cut()
                                self.file.invite()
                            return read(*args, **kwargs)
                        return between

                    with (patch.object(inbox, "streams", record_read(inbox.streams, "streams")),
                          patch.object(outbox, "cursor", record_read(outbox.cursor, "cursor"))):
                        self.assertEqual(self.ask(NEED, self.other), {"error": "unavailable"})
                    self.assertEqual(calls, expected)
                    self.assertEqual(self.ask(NEED, self.other)["pair"], self.file.record()["pair"])

    def test_need_still_answers_after_a_cut(self):
        streams = inbox.streams

        def between(*args, **kwargs):
            result = streams(*args, **kwargs)
            self.file.cut()
            return result

        with carrier_socket.running(self.settings):
            with patch.object(inbox, "streams", between):
                self.assertEqual(self.ask(NEED, self.other)["state"], "cut")
            self.assertEqual(self.ask(NEED, self.other)["state"], "cut")

    def test_every_verb_and_the_end(self):
        row = self.partner.record()
        send = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1)
        hello = envelope.build(send, dict(v=records.CONTRACT_VERSION, pair=row["pair"], origin=row["site"],
                                          epoch=1, n=1, type="hello", sent=int(time.time()), label="Kite",
                                          site_slug="south", release="1", formats=[1], features=[],
                                          confirmed=False, prev_last=0))
        report = dict(at=1, result="ok", detail=None)
        requests = {"out": dict(after=dict(epoch=1, n=0), limit=1),
                    "published": dict(through=dict(epoch=1, n=1), rewrite=None),
                    "tip": fakes.offered(hello), "in": fakes.offered(hello),
                    "status": dict(fetch=report, push=report, rewrite_supported=True)}
        with socket.socket(socket.AF_UNIX) as left:
            left.bind(str(self.other))
        with carrier_socket.running(self.settings):
            self.assertEqual(self.other.stat().st_mode & 0o777, 0o660)
            local = self.file.record()
            self.assertEqual(self.ask(NEED, self.other), dict(
                api=records.API_VERSION, state="accepted", pair=local["pair"], site=local["site"],
                partner=row["site"], repository=self.settings.rooms[0].exchange.repository,
                streams=[dict(origin=row["site"], epoch=1, need=1, newest_verified=0, state="open", newer=None)],
                out_after=dict(epoch=1, n=0), oldest=dict(epoch=1, n=1), rewrite=None, resume=0))
            for verb, fields in requests.items():
                with self.subTest(verb):
                    request = dict(type=verb, api=records.API_VERSION, pair=row["pair"], **fields)
                    answer = self.ask(request, self.other)
                    self.assertEqual(fakes.shape_errors(FIXTURE["socket"][verb]["answer"], answer), [])
                    if verb == "in":
                        self.assertEqual(answer["verdict"], "taken")
            self.assertIn(self.room, carrier_socket.REPORTS)
        self.assertFalse(self.other.exists())
        self.assertNotIn(self.room, carrier_socket.REPORTS)
        self.assertNotIn("parlor-exchange-carrier", [thread.name for thread in threading.enumerate()
                                                     if thread is not self.server.thread])

    def test_the_end_waits_for_a_request_that_is_being_worked(self):
        inside, finish, ended = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(finish.set)

        def between():
            inside.set()
            finish.wait(20)

        def end():
            server.stop()
            ended.set()

        server = carrier_socket.CarrierSocket(Behind(self.north), self.other, os.getuid())
        server.start()
        server.site.between = between
        caller = fakes.Caller(self.other)
        self.addCleanup(caller.channel.close)
        with patch.object(carrier_socket, "WRITE_SECONDS", 0.01):
            caller.send(self.north.sample_requests()["in"])
            self.assertTrue(inside.wait(5))
            threading.Thread(target=end, daemon=True).start()
            self.assertFalse(ended.wait(0.5))       # far beyond the write timeout
            self.assertEqual(self.north.seen, {})
            finish.set()
            self.assertTrue(ended.wait(5))
        self.assertEqual(len(self.north.seen), 1)

    def test_a_caller_that_goes_on_asking_does_not_outlast_the_end(self):
        asked, answers = threading.Event(), []

        def go_on():
            until = time.monotonic() + 3
            with fakes.Caller(self.other) as caller:
                while time.monotonic() < until and (not answers or answers[-1] is not None):
                    answers.append(caller.ask(NEED))
                    asked.set()

        asking = threading.Thread(target=go_on, daemon=True)
        with carrier_socket.running(self.settings):
            asking.start()
            self.assertTrue(asked.wait(5))
        asking.join(5)
        self.assertIsNone(answers[-1])

    def test_a_folder_that_others_can_write_stops_the_start(self):
        self.folder.chmod(0o770)
        with self.assertRaises(ValueError), carrier_socket.running(self.settings):
            pass
        self.assertFalse(self.other.exists())
        self.assertIsNone(api.running(self.room))


if __name__ == "__main__":
    unittest.main()
