"""Pairing between two invented sites, with no carrier or running room."""

import base64
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import traceback
import unittest
from unittest.mock import patch

from exchange_fakes import FakeSite, NOW, ROOM, shape_errors
from parlor_room.exchange import keys, records as r


_VALUE, _LOCAL = r.PAIR_FILE_PRIVATE


class PairingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = NOW
        self.north = self.open_site("north")
        self.south = self.open_site("south")

    def open_site(self, slug):
        return keys.Keys(self.root / slug, ROOM, slug, slug.title(), clock=lambda: self.now)

    def offer_site(self):
        row = self.north.record()
        fake = FakeSite(state="invited", pairing=bytes.fromhex(row[_VALUE]))
        fake.pair, fake.site = row["pair"], row["site"]
        return fake

    def start_pair(self):
        invitation = self.north.invite()
        self.south.accept(invitation)
        offer = self.offer_site().from_partner("hello", origin=self.south.record()["site"])
        self.assertIsNone(self.north.pin(*offer))
        return invitation, offer

    def approve(self, site, apply=lambda row, saved: None):
        row = site.record()
        bounds = dict(prev_last=9, settled=3) if "next" in row else dict(through=42)
        site.confirm(row["pair"], row["revision"], apply=apply, **bounds)

    def test_invitation_and_first_offer_expire_at_the_same_boundary(self):
        invitation = self.north.invite()
        self.assertTrue(invitation.startswith(r.INVITATION_PREFIX))
        body = invitation[len(r.INVITATION_PREFIX):]
        self.assertNotIn("=", body)
        fields = json.loads(base64.b32decode(body + "=" * (-len(body) % 8)))
        self.assertEqual(set(fields), set(r.INVITATION_FIELDS))
        self.assertEqual(fields["expires"], NOW + r.INVITATION_SECONDS)
        for name, value in (("site_slug", "south"), ("epoch", True), ("expires", fields["expires"] + 1),
                            (_VALUE, "x" * r.PAIRING_BYTES), ("label", " "), ("extra", 1)):
            with self.subTest(field=name):
                data = json.dumps({**fields, name: value}).encode()
                invalid = r.INVITATION_PREFIX + base64.b32encode(data).decode().rstrip("=")
                with self.assertRaises(ValueError):
                    self.south.accept(invalid)
        self.now = fields["expires"] - 1
        self.south.accept(invitation)
        with self.assertRaises(ValueError):
            self.open_site("south").accept(invitation)
        self.now += 1
        with self.assertRaises(ValueError):
            self.open_site("west").accept(invitation)
        self.assertEqual(self.north.pin(*self.offer_site().from_partner("hello")), "unpaired")
        self.assertIsNone(self.north.record()["partner"])

    def test_pin_only_the_first_authenticated_hello_and_report_a_second_origin(self):
        self.north.invite()
        fake = self.offer_site()
        offer = fake.from_partner("hello")
        for name, bad in (
                ("number", fake.from_partner("hello", n=2)),
                ("epoch", fake.from_partner("hello", epoch=2)),
                ("other type", fake.from_partner("message")),
                ("same slug", fake.from_partner("hello", site_slug=fake.site_slug)),
                ("label", fake.from_partner("hello", label=" ")),
                ("shape", fake.from_partner("hello", confirmed=1)),
                ("previous epoch", fake.from_partner("hello", prev_last=1)),
                ("extra", fake.from_partner("hello", trigger=True)),
                ("own", fake.from_partner("hello", origin=fake.site)),
                ("wrong direction", offer._replace(mac=fake.seal(fake.site, 1, offer.line))),
                ("header", fake.from_partner("hello", line=fake.from_partner("hello", n=2).line))):
            with self.subTest(name=name):
                self.assertIsNotNone(self.north.pin(*bad))
                self.assertIsNone(self.north.record()["partner"])
        before = self.north.record()["revision"]
        self.assertIsNone(self.north.pin(*offer))
        fake.inbox.take(ROOM, *offer, pair=fake.pair)
        other = fake.from_partner("hello", origin=secrets.token_hex(8))
        self.assertEqual(self.north.pin(*other), "origin")
        self.assertEqual(self.north.second_origin, other.origin)
        row = self.open_site("north").record()
        self.assertEqual(shape_errors(fake.keys.record(), row), [])
        self.assertEqual(row["revision"], before + 1)
        for name in ("partner", "partner_label", "partner_slug"):
            self.assertEqual(row[name], getattr(fake, name))

    def test_digits_bind_both_sites_pair_value_and_epoch(self):
        self.start_pair()
        row = self.north.record()
        self.assertTrue(row[_LOCAL] != self.south.record()[_LOCAL])
        digits = self.north.digits()
        self.assertEqual(digits, self.south.digits())
        self.assertRegex(digits, r"\A[0-9]{3} [0-9]{3}\Z")
        # Fixed values: two random pairings show the same six digits once in a million runs.
        args = dict(value=b"\x01" * r.PAIRING_BYTES, pair="1" * 16, site="2" * 16, partner="3" * 16, epoch=1)
        digits = keys.check_digits(**args)
        self.assertEqual(digits, keys.check_digits(**{**args, "site": args["partner"], "partner": args["site"]}))
        for field, value in (("value", b"\x02" * r.PAIRING_BYTES), ("pair", "4" * 16),
                             ("epoch", 2), ("site", "5" * 16), ("partner", "6" * 16)):
            with self.subTest(field=field):
                self.assertNotEqual(digits, keys.check_digits(**{**args, field: value}))

    def test_unsafe_files_refuse_reads_and_updates(self):
        self.north.invite()
        path = self.root / "north"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), r.PAIR_FILE_MODE)
        for mode in (0o640, 0o604):
            with self.subTest(mode=mode):
                path.chmod(mode)
                self.refused()
        path.chmod(r.PAIR_FILE_MODE)
        real = os.fstat

        def foreign(fd):
            fields = list(real(fd))
            fields[stat.ST_UID] += 1
            return os.stat_result(fields)

        with patch("os.fstat", foreign):
            self.refused()
        target = path.rename(self.root / "original")
        path.symlink_to(target)
        self.refused()
        path.unlink()
        path.hardlink_to(target)
        self.refused()

    def test_the_read_without_a_lock_gives_the_record_of_the_file(self):
        self.assertIsNone(self.north.peek())
        self.north.invite()
        row = self.north.record()
        # Another object of the same file holds the pairing lock, as the inbox does around a room transaction.
        with self.north.locked(), patch.object(keys.Keys, "locked", side_effect=AssertionError("a lock was taken")):
            self.assertEqual(self.open_site("north").peek(), row)
        renamed = keys.Keys(self.root / "north", ROOM, "west", "West", clock=lambda: self.now)
        with self.assertRaises(ValueError):
            renamed.peek()

    def refused(self):
        for operation in (self.north.record, self.north.cut, self.north.peek):
            with self.assertRaises(PermissionError):
                operation()

    def test_cut_survives_restart_and_only_a_new_pair_can_start_again(self):
        invitation, offer = self.start_pair()
        old = self.north.record()["pair"]
        for site in (self.north, self.south):
            self.approve(site)
        change = self.north.rekey()
        for slug in ("north", "south"):
            self.open_site(slug).cut()
            site = self.open_site(slug)
            self.assertEqual(site.pin(*offer), "cut")
            for operation in (site.rekey, lambda: site.accept(invitation), lambda: site.accept(change)):
                with self.assertRaises(ValueError):
                    operation()
            self.assertEqual(site.record()["state"], "cut")
        self.start_pair()
        self.assertNotEqual(self.north.record()["pair"], old)
        self.south.cut()
        with self.assertRaises(ValueError):
            self.open_site("south").accept(invitation)
        self.assertEqual(self.south.record()["state"], "cut")

    def test_retired_invitation_stays_used_after_clock_correction(self):
        invitation = self.north.invite()
        self.south.accept(invitation)
        self.south.cut()
        self.now = NOW + r.INVITATION_SECONDS
        self.south.invite()
        self.south.cut()
        self.now = NOW + 1
        reopened = self.open_site("south")
        with self.assertRaises(ValueError):
            reopened.accept(invitation)
        self.assertEqual(reopened.record()["state"], "cut")

    def test_a_changed_slug_still_allows_the_cut_and_a_new_pair(self):
        self.north.invite()
        renamed = keys.Keys(self.root / "north", ROOM, "west", "West", clock=lambda: self.now)
        with self.assertRaises(ValueError):
            renamed.record()
        renamed.cut()
        renamed.invite()
        self.assertEqual(renamed.record()["site_slug"], "west")

    def test_distrust_also_ends_an_older_unfinished_drain(self):
        self.start_pair()
        self.approve(self.north)
        row = self.north.record()
        self.north.rekey()
        self.approve(self.north)
        self.north.switch(row["pair"], 2, 9, settled=3)
        self.north.rekey(distrust=True)
        self.north.receive_key(row["partner"], 1, 4)
        self.approve(self.north)
        with self.assertRaises(ValueError):
            self.north.receive_key(row["partner"], 1, 4)
        self.north.switch(row["pair"], 3, 9, settled=3)
        self.assertEqual(self.north.record()["closed"], [])

    def test_confirmation_resumes_at_the_approved_boundary(self):
        self.start_pair()
        row = self.north.record()
        with self.assertRaises(ValueError):
            self.north.confirm(row["pair"], row["revision"] - 1, through=1, apply=self.fail)

        def interrupted(row, saved):
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.approve(self.north, interrupted)
        self.assertEqual(self.north.record()["state"], "invited")
        calls = []
        for _ in range(2):
            self.open_site("north").recover(lambda row, saved: calls.append(saved["through"]))
        self.assertEqual(calls, [42])
        self.assertEqual(self.north.record()["state"], "confirmed")

    def test_epoch_switch_is_atomic_and_only_keeps_an_unfinished_drain(self):
        for distrust in (False, True):
            with self.subTest(distrust=distrust):
                self.start_pair()
                north, south = self.north, self.south
                for site in (north, south):
                    self.approve(site)
                old = north.record()
                origin = old["partner"]
                before = north.digits()
                change = north.rekey(distrust=distrust)
                south.accept(change)
                with self.assertRaises(ValueError):
                    south.accept(change)
                self.assertEqual(north.digits(), south.digits())
                self.assertNotEqual(north.digits(), before)
                with self.assertRaises(ValueError):
                    north.receive_key(origin, 2, 1)
                self.approve(south)

                def interrupted(row, saved):
                    raise InterruptedError

                with self.assertRaises(InterruptedError):
                    self.approve(north, interrupted)
                north = self.open_site("north")
                resumed = []
                north.recover(lambda row, saved: resumed.append((saved["prev_last"], saved["settled"])))
                self.assertEqual(resumed, [(9, 3)])
                if distrust:
                    with self.assertRaises(ValueError):
                        north.receive_key(origin, 1, 4)
                value = north.receive_key(origin, 2, 1)
                fake = self.offer_site()
                fake.pairings[2] = bytes.fromhex(south.record()["next"][_VALUE])
                hello = fake.from_partner("hello", origin=origin, epoch=2, confirmed=True, prev_last=9)
                self.assertTrue(hmac.compare_digest(hello.mac, hmac.new(
                    value, r.MAC_LABEL + hello.line, "sha256").hexdigest()))

                def switch():
                    self.open_site("north").switch(old["pair"], 2, 9, settled=3)

                with patch("os.replace", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                    switch()
                self.assertEqual(north.record()["epoch"], 1)
                self.assertEqual(north.digits(), south.digits())
                with patch("os.replace", wraps=os.replace) as replace:
                    switch()
                    self.assertEqual(replace.call_count, 1)
                row = north.record()
                self.assertEqual(row["epoch"], 2)
                self.assertNotIn("next", row)
                self.assertEqual(north.digits(), south.digits())
                self.assertTrue(old[_LOCAL] == row[_LOCAL])
                if not distrust:
                    self.assertEqual(row["closed"][0]["last"], 9)
                    north.receive_key(origin, 1, 9)
                    with self.assertRaises(ValueError):
                        north.receive_key(origin, 1, 10)
                    north.drained(old["pair"], 1, 9)
                self.assertFalse(north.record()["closed"])
                with self.assertRaises(ValueError):
                    north.receive_key(origin, 1, 4)
                north.cut()
                south.cut()

    def test_errors_do_not_disclose_private_values(self):
        invitation = self.north.invite()
        row = self.north.record()
        path = self.root / "north"
        path.write_text(json.dumps(row) + row[_LOCAL])
        for operation in (self.north.record, lambda: self.south.accept(invitation + "!"),
                          lambda: self.south.accept(r.INVITATION_PREFIX + row[_VALUE])):
            with self.assertRaises(ValueError) as caught:
                operation()
            report = "".join(traceback.format_exception(caught.exception))
            self.assertFalse(any(value in report for value in (invitation, row[_VALUE], row[_LOCAL])))
