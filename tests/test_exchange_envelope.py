"""The envelope and the chunk line of the exchange room (docs/designs/v05-exchange-room.md, section 7,
task 6): sections 3.2 and 3.10, and steps 5 and 6 of section 3.6.

One table per promise, over the envelopes of the contract fixture. Every site, member and text is invented,
and each pairing value is made at run time by the fakes.
"""

import hmac
import unittest

from parlor_room.exchange import envelope, records
from parlor_room.site_config import LOOKS, MAX_CHAT_NAME, RUNNER_PROVIDERS

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM


NAMES = tuple(FIXTURE["envelopes"])
OTHER_PAIR = "0" * 16


def sending(site, origin, epoch=1, pair=None):
    """The send value of one origin, made as the fakes make it."""
    return hmac.digest(site.pairings.get(epoch, site.pairing),
                       records.SEND_LABEL + (pair or site.pair).encode("ascii") + origin.encode("ascii")
                       + epoch.to_bytes(records.EPOCH_BYTES, "big"), "sha256")


class EnvelopeCase(unittest.TestCase):
    def setUp(self):
        self.north, self.south = fakes.two_sites()
        self.send = sending(self.north, self.south.site)

    def answer(self, offer, *, send=None, pair=None, epoch=None, n=None, raw=None):
        """The reading of one offer at North, asked in both forms: the two must agree."""
        expected = (pair or self.north.pair, offer.origin, epoch or offer.epoch, n or offer.n)
        send = send or self.send
        single = envelope.read(send, *expected, offer.line, offer.mac)
        if raw is None:
            raw = offer.mac.encode("ascii") + b" " + offer.line + b"\n"
        self.assertEqual(envelope.read_chunk_line(send, *expected, raw), single)
        return single


class RoundTripTests(EnvelopeCase):
    """Each type builds and reads back, as `(line, mac)` and as one line of a chunk file."""

    def test_each_type_builds_and_reads_back_in_both_forms(self):
        self.assertEqual({FIXTURE["envelopes"][name]["type"] for name in NAMES}, set(records.ENVELOPE_TYPES))
        for name in NAMES:
            with self.subTest(envelope=name):
                north, _ = fakes.two_sites()
                payload = FIXTURE["envelopes"][name]
                send = sending(north, payload["origin"])
                offer = envelope.build(send, payload)
                expected = (north.pair, offer.origin, offer.epoch, offer.n)
                self.assertEqual(expected[1:], (payload["origin"], payload["epoch"], payload["n"]))
                reading = envelope.read(send, *expected, offer.line, offer.mac)
                self.assertEqual((reading.verdict, reading.payload, reading.type, reading.sent),
                                 (None, payload, payload["type"], payload["sent"]))
                self.assertEqual(reading.sender, payload.get("sender"))
                # The chunk line is the check value, one space, the bytes, one newline.
                raw = envelope.chunk_line(offer.line, offer.mac)
                self.assertEqual(raw, offer.mac.encode("ascii") + b" " + offer.line + b"\n")
                self.assertLessEqual(len(raw), records.MAX_CHUNK_LINE)
                self.assertEqual(envelope.split_chunk_line(raw), (offer.line, offer.mac))
                self.assertEqual(envelope.read_chunk_line(send, *expected, raw), reading)
                # The contract's own inbox takes what was built here.
                north.stream(offer.origin, offer.epoch)["need"] = offer.n
                self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), "taken")

    def test_each_type_of_the_fakes_reads_good(self):
        for name in NAMES:
            with self.subTest(envelope=name):
                offer = self.north.from_partner(name)
                reading = self.answer(offer)
                self.assertIsNone(reading.verdict)
                self.assertEqual(reading.payload, fakes.json.loads(offer.line))


class ProofTests(EnvelopeCase):
    """C1.5 and F18: an envelope passes only under the send value of its origin, pair and epoch, with the
    bytes and the number that were sealed."""

    def test_what_was_not_sealed_so_fails(self):
        north = self.north

        def flipped(offer):
            line = bytearray(offer.line)
            line[len(line) // 2] ^= 1
            return {"offer": offer._replace(line=bytes(line))}

        def other_digit(offer):
            return {"offer": offer._replace(mac=("1" if offer.mac[0] == "0" else "0") + offer.mac[1:])}

        # (name, what changes, the verdict)
        cases = [("a changed byte", flipped, "bad_mac"),
                 ("a changed digit of the check value", other_digit, "bad_mac"),
                 ("the send value of the other direction", lambda offer: {"send": sending(north, north.site)},
                  "bad_mac"),
                 ("the send value of another pair",
                  lambda offer: {"send": sending(north, offer.origin, pair=OTHER_PAIR)}, "bad_mac"),
                 ("the send value of another epoch", lambda offer: {"send": sending(north, offer.origin, 2)},
                  "bad_mac"),
                 ("another pair than the one expected", lambda offer: {"pair": OTHER_PAIR}, "shape"),
                 ("another epoch than the one expected", lambda offer: {"epoch": 2}, "shape"),
                 ("another number than the one expected", lambda offer: {"n": offer.n + 1}, "shape")]
        for name in NAMES:
            sealed = north.from_partner(name)
            self.assertIsNone(self.answer(sealed).verdict)
            for case, change, verdict in cases:
                with self.subTest(case, envelope=name):
                    changes = change(sealed)
                    offer = changes.pop("offer", sealed)
                    reading = self.answer(offer, **changes)
                    self.assertEqual((reading.verdict, reading.payload), (verdict, None))

    def test_the_check_comes_before_the_parse(self):
        north = self.north
        full = north.from_partner("message", size=records.MAX_LINE)
        # (name, the offer, the verdict)
        cases = [("a broken line 1 and another check value",
                  north.from_partner("message", line=b"{")._replace(mac="0" * records.MAC_HEX), "bad_mac"),
                 ("a broken line 1 that was sealed", north.from_partner("message", line=b"{"), "shape"),
                 ("bytes that are no text, sealed", north.from_partner("message", line=b"\xff\xfe"), "shape"),
                 ("nesting without end, sealed", north.from_partner("message", line=b"[" * 90_000), "shape"),
                 ("a check value that is no hex", north.from_partner("gone")._replace(mac="G" * records.MAC_HEX),
                  "bad_mac"),
                 ("a line at the limit", full, None),
                 ("a line over the limit", north.from_partner("message", size=records.MAX_LINE + 1), "too_large")]
        for name, offer, verdict in cases:
            with self.subTest(name):
                self.assertEqual(self.answer(offer).verdict, verdict)
        self.assertEqual(len(envelope.chunk_line(full.line, full.mac)), records.MAX_CHUNK_LINE)

    def test_bytes_of_another_form_are_no_chunk_line(self):
        offer = self.north.from_partner("gone")
        good = envelope.chunk_line(offer.line, offer.mac)
        mac = offer.mac.encode("ascii")
        cases = [("no newline at the end", good[:-1]),
                 ("no space", mac + offer.line + b"\n"),
                 ("capital digits", mac.upper() + b" " + offer.line + b"\n"),
                 ("a short check value", mac[:-1] + b" " + offer.line + b"\n"),
                 ("two lines", good + good),
                 ("a carriage return", good[:-1] + b"\r\n"),
                 ("nothing", b"")]
        self.assertIsNone(self.answer(offer, raw=good).verdict)
        for name, raw in cases:
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    envelope.split_chunk_line(raw)
                reading = envelope.read_chunk_line(self.send, self.north.pair, offer.origin, offer.epoch,
                                                   offer.n, raw)
                self.assertIn(reading.verdict, records.VERDICTS_HOLDING)
                self.assertIsNone(reading.payload)
        for line, value in ((b"a\nb", offer.mac), (offer.line, offer.mac.upper()), (offer.line, None)):
            with self.subTest(line=line[:8], value=value), self.assertRaises(ValueError):
                envelope.chunk_line(line, value)


class ShapeTests(EnvelopeCase):
    """Step 6 of section 3.6, for envelopes whose check value passes; and `build` refuses the same."""

    def test_the_names_of_line_1(self):
        member = FIXTURE["envelopes"]["roster"]["members"][0]
        # (name, the envelopes it is tried on, the changes of the payload, the verdict)
        cases = [*[(f"the forbidden name {word}", NAMES, {word: value}, "shape")
                   for word, value in (("hop", 1), ("ack", True), ("sender_site", "north"))],
                 ("an unknown name", NAMES, {"later": 1}, "shape"),
                 ("names inside the free object", NAMES, {"x": {"hop": 1, "later": [{"ack": True}]}}, None),
                 ("a free object that is none", NAMES, {"x": 1}, "shape"),
                 ("a member with a name too many", ("roster",), {"members": [{**member, "voice": "value"}]},
                  "shape"),
                 ("an unknown type", NAMES, {"type": "poll"}, "unknown_type"),
                 ("an unknown kind", ("message", "working"), {"kind": "poll"}, "unknown_kind"),
                 ("a kind that is no text", ("message",), {"kind": ["message"]}, "shape"),
                 ("a higher version", NAMES, {"v": records.CONTRACT_VERSION + 1}, "newer_format"),
                 ("no version", NAMES, {"v": None}, "shape"),
                 ("a number that is no whole number", NAMES, {"n": 1.0}, "shape"),
                 ("a body over the limit", ("message",), {"body": "a" * (records.MAX_BODY + 1)}, "shape")]
        for case, names, changes, verdict in cases:
            for name in names:
                with self.subTest(case, envelope=name):
                    north, _ = fakes.two_sites()
                    offer = north.from_partner(name, **changes)
                    send = sending(north, offer.origin)
                    reading = self.answer(offer, send=send)
                    self.assertEqual(reading.verdict, verdict)
                    self.assertEqual(reading.payload is None, verdict is not None)
                    # The contract's own inbox says the same word.
                    self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), verdict or "taken")
                    payload = {**fakes.json.loads(offer.line), **changes}
                    if verdict is None:
                        self.assertEqual(envelope.build(send, payload), offer)
                    else:
                        with self.assertRaises(ValueError):
                            envelope.build(send, payload)

    def test_roster_people_limit(self):
        # Use the widest fields emitted for a local agent, including four-byte chat name characters.
        revision = 2**63 - 1
        members = [
            dict(id=f"{index:012x}", rev=revision, role="agent", handle=f"scout-{index:018d}",
                 name="🌿" * MAX_CHAT_NAME, look=max(LOOKS, key=len), kind="runner",
                 provider=max(RUNNER_PROVIDERS, key=len), model=None)
            for index in range(33)
        ]
        confirmed = [dict(id=f"{index + 33:012x}", rev=revision) for index in range(32)]
        for count, verdict in ((8, None), (32, None), (33, "shape")):
            with self.subTest(count=count):
                offer = self.north.from_partner("roster", members=members[:count], confirmed=confirmed[:count])
                self.assertLess(len(offer.line), records.ROSTER_BYTES)
                reading = self.answer(offer)
                self.assertEqual(reading.verdict, verdict)
                if verdict is None:
                    self.assertEqual(envelope.build(self.send, reading.payload), offer)

    def test_sealed_lines_that_this_reader_refuses_beyond_the_stand_in(self):
        north = self.north
        gone = north.from_partner("gone").line
        # (name, the envelope, the bytes of line 1): each is sealed, and each is `shape`.
        cases = [("a name twice", "gone", gone[:-1] + b',"n":2}'),
                 ("a line break between two names", "gone", gone.replace(b",", b",\n", 1)),
                 ("half a surrogate pair", "gone", gone[:-1] + b',"x":{"a":"\\ud800"}}'),
                 ("no number", "gone", gone[:-1] + b',"x":{"a":NaN}}'),
                 ("a forbidden name deeper in", "roster",
                  north.from_partner("roster", takes={"url": "value"}).line)]
        for name, kind, line in cases:
            with self.subTest(name):
                offer = north.from_partner(kind, line=line)
                reading = envelope.read(self.send, north.pair, *offer)
                self.assertEqual((reading.verdict, reading.payload), ("shape", None))

    def test_control_payloads_stay_within_their_fields_and_epoch(self):
        north = self.north
        field = records.TAKES_FIELDS[0]
        cases = [
            ("roster", {"takes": {"later": 1}}, "shape"),
            ("roster", {"takes": {field: "many"}}, "shape"),
            ("roster", {"takes": {field: 12}}, None),
            ("roster", {"takes": None}, None),
            ("tombstone", {"target": {"epoch": 3, "n": 1}}, "shape"),
            ("tombstone", {"target": {"epoch": 2, "n": 1}}, None),
            ("tombstone", {"target": {"epoch": 1, "n": 1}}, None),
        ]
        for kind, changes, verdict in cases:
            with self.subTest(kind=kind, changes=changes):
                offer = north.from_partner(kind, epoch=2, n=2, **changes)
                send = sending(north, offer.origin, offer.epoch)
                payload = fakes.json.loads(offer.line)
                self.assertEqual(self.answer(offer, send=send).verdict, verdict)
                if verdict is None:
                    self.assertEqual(envelope.build(send, payload), offer)
                else:
                    with self.assertRaises(envelope.EnvelopeError) as refused:
                        envelope.build(send, payload)
                    self.assertEqual(refused.exception.verdict, verdict)

    def test_a_hello_with_the_slug_of_this_site(self):
        north = self.north
        offer = north.from_partner("hello")
        for slug, verdict in ((north.site_slug, None), (north.partner_slug, "shape")):
            with self.subTest(slug=slug):
                reading = envelope.read(self.send, north.pair, *offer, own_slug=slug)
                self.assertEqual(reading.verdict, verdict)

    def test_a_send_value_of_another_size_is_refused_and_not_shown(self):
        offer = self.north.from_partner("gone")
        value = self.send + b"\x00"
        for call in (lambda: envelope.check_value(value, offer.line),
                     lambda: envelope.read(value, self.north.pair, *offer),
                     lambda: envelope.build(value.hex(), FIXTURE["envelopes"]["gone"])):
            with self.assertRaises(ValueError) as refused:
                call()
            self.assertNotIn(self.send.hex(), str(refused.exception))


if __name__ == "__main__":
    unittest.main()
