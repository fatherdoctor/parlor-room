"""Task 12: removal, tombstones, purge-external, pruning and 14-day checkpoints (design, section 7).

The real `retention` over the real store in a temporary folder, tested against `tests/exchange_fakes.py`:
the pairing, the seals and the partner's envelopes are the fakes', and the room tables are the store's. Every
site, member and text is invented; the pairing values and the message IDs are made at run time; no test
connects to a remote host.
"""

import hashlib
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.exchange import outbox, records, retention
from parlor_room.room import fanout, members, mentions, mutes, store
from parlor_room.room.pipeline import Message, Principal
from parlor_room.site_config import Profile, RoomConfig, RoomMember

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM


NOW = 1797724800.0
DAY = 24 * 60 * 60
CROSSING = FIXTURE["envelopes"]["message"]["sender"]  # "5d2e9a41c07b", the fixture's outside member
OUTSIDE = records.OUTSIDE_PREFIX + CROSSING
ROSTER = (RoomMember("claude-a", "moss", "ab" * 32, profile=Profile("Moss", "teal")),
          RoomMember("codex-b", "kite", "cd" * 32, profile=Profile("Kite", "rose")))
_UNSET = object()


def create_table(tx, name):
    """Create one exchange table from its record in `records.TABLES`, as the owner module's `ensure_schema`
    would; the owners are not built yet (tasks 8, 9, 13), so this test creates the tables it tests against."""
    table = records.TABLES[name]
    columns = ", ".join(table.columns)
    primary = ", ".join(table.primary)
    tx.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns}, PRIMARY KEY ({primary}))")


class RetentionCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "rooms" / "exchange.sqlite3"
        self.hidden = set()
        for target, name, value in (
                (store, "CLOCK", lambda: NOW),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: True),
                (mutes, "hides", lambda tx, member_id, message: member_id in self.hidden),
                (mentions, "parse", lambda body, roster: [])):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig(ROOM, "North and South", str(path), "/nonexistent/exchange.sock", ROSTER,
                                    kind="shared"),))
        self.north, self.south = fakes.two_sites()
        # The seal of `keys.py`, once it is built: the check value of a line of this site.
        self.seal = lambda epoch, line: self.north.seal(self.north.site, epoch, line)
        with store.transaction(ROOM) as tx:
            retention.ensure_schema(tx)
            for name in ("exchange_outbox", "exchange_cursor", "exchange_seen", "exchange_streams",
                         "exchange_settings", "exchange_unsent", "exchange_local_removals"):
                create_table(tx, name)

    def post(self, tx, body, sender="claude-a", role="agent", standing=None):
        """One local message of the room, as the pipeline stores it. Returns its `Stored`."""
        return store.append(tx, Message(sender, role, secrets.token_hex(16), body, standing=standing))

    def envelope(self, site, kind, epoch, n, **changes):
        """The `(line, mac)` of one envelope of `site`, as `outbox.py` numbers the fixture's payload."""
        payload = {**FIXTURE["envelopes"][kind], "pair": site.pair, "origin": site.site,
                   "epoch": epoch, "n": n, "sent": int(site.now)}
        payload.update(changes)
        line = fakes.as_line(payload)
        return line, site.seal(site.site, epoch, line)

    def numbered(self, tx, n, seq, *, kind="message", state="published", made_at=None, published_at=_UNSET,
                 epoch=1, **changes):
        """One row of `exchange_outbox` for an envelope of this site's stream at `(epoch, n)`, with the real
        `seq` (None for a control envelope)."""
        made = int(NOW) if made_at is None else made_at
        if published_at is _UNSET:
            published_at = None if state == "queued" else made
        line, mac = self.envelope(self.north, kind, epoch, n, **changes)
        tx.execute("INSERT INTO exchange_outbox (pair, epoch, n, type, seq, line, mac, state, why, made_at,"
                   " published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                   (self.north.pair, epoch, n, kind, seq, line, mac, state, made, published_at))

    def external(self, tx, n, body="An invented line from South."):
        """One external message of the partner's stream at `(1, n)`, stored here as `inbox.take` would: the
        seen row, the message row and its delivery rows. Returns its `seq`."""
        offer = self.north.from_partner("message", n=n, body=body)
        stored = self.post(tx, body, sender=OUTSIDE)
        fanout.stage(tx, stored, Principal(OUTSIDE, "agent", site="outside"))
        tx.execute("INSERT INTO exchange_seen (pair, origin, epoch, n, digest, type, sender, sender_site, hop,"
                   " verdict, seq, sent, taken_at) VALUES (?, ?, 1, ?, ?, 'message', ?, 'south', 1, 'taken',"
                   " ?, ?, ?)",
                   (self.north.pair, self.south.site, n, hashlib.sha256(offer.line).hexdigest(), CROSSING,
                    stored.seq, FIXTURE["envelopes"]["message"]["sent"], int(NOW)))
        return stored.seq

    def body_of(self, tx, seq):
        return tx.execute("SELECT body FROM messages WHERE seq = ?", (seq,)).fetchone()["body"]

    def deliveries_of(self, tx, seq):
        return {row["member_id"]: row["state"]
                for row in tx.execute("SELECT member_id, state FROM deliveries WHERE seq = ?", (seq,))}

    def cursor(self, tx, key):
        row = tx.execute("SELECT value FROM exchange_cursor WHERE pair = ? AND key = ?",
                         (self.north.pair, key)).fetchone()
        return None if row is None else row["value"]

    def outbox_rows(self, tx, kind=None):
        rule = " WHERE pair = ?" + ("" if kind is None else " AND type = ?")
        params = (self.north.pair,) if kind is None else (self.north.pair, kind)
        return tx.execute("SELECT epoch, n, type, seq, line, mac, state, made_at FROM exchange_outbox"
                          + rule + " ORDER BY epoch, n", params).fetchall()

    def delete(self, tx, seq):
        return retention.delete(tx, seq, pair=self.north.pair, site=self.north.site, epoch=1, seal=self.seal)

    def test_removal_of_an_own_message(self):
        """Task 12: "Removed from the room", never "erased", the `tombstone`, the `gone` row at the same
        number and the raised `rewrite` (section 5.4)."""
        with store.transaction(ROOM) as tx:
            stored = self.post(tx, "An invented line of North.")
            self.numbered(tx, 2, stored.seq, body="An invented line of North.")
            tx.execute("INSERT INTO exchange_cursor (pair, key, value) VALUES (?, 'next_n', 3)", (self.north.pair,))
            partner = self.delete(tx, stored.seq)
            # The tombstone took number 3, so the cursor names 4: no number is given twice (section 5.1, W2).
            self.assertEqual((self.cursor(tx, "epoch"), self.cursor(tx, "next_n")), (1, 4))
            self.assertEqual(partner, "asked")
            # The body is the word of section 5.4, and never "erased".
            self.assertEqual(retention.REMOVED, "Removed from the room")
            self.assertEqual(self.body_of(tx, stored.seq), "Removed from the room")
            # The row of `exchange_deleted`: this site removed it, at its own number.
            row = tx.execute("SELECT * FROM exchange_deleted WHERE pair = ?", (self.north.pair,)).fetchone()
            self.assertEqual(dict(row), {"pair": self.north.pair, "origin": self.north.site, "epoch": 1, "n": 2,
                                         "seq": stored.seq, "by": "local", "at": int(NOW)})
            # The outbox row at the same number is a `gone` envelope, sealed under this site's send value.
            gone = tx.execute("SELECT * FROM exchange_outbox WHERE pair = ? AND epoch = 1 AND n = 2",
                              (self.north.pair,)).fetchone()
            self.assertEqual(gone["type"], "gone")
            self.assertEqual(dict(json.loads(gone["line"])),
                             {"v": records.CONTRACT_VERSION, "pair": self.north.pair, "origin": self.north.site,
                              "epoch": 1, "n": 2, "type": "gone", "sent": int(NOW)})
            self.assertEqual(gone["mac"], self.north.seal(self.north.site, 1, gone["line"]))
            # A `tombstone` is numbered for the partner, naming the removed number.
            stone = tx.execute("SELECT * FROM exchange_outbox WHERE pair = ? AND type = 'tombstone'",
                               (self.north.pair,)).fetchone()
            self.assertEqual(stone["n"], 3)
            self.assertEqual(json.loads(stone["line"])["target"], {"epoch": 1, "n": 2})
            self.assertEqual(stone["mac"], self.north.seal(self.north.site, 1, stone["line"]))
            self.assertEqual(stone["state"], "queued")
            self.assertIsNone(stone["seq"])
            # `rewrite` rose: the carrier must rebuild the branch.
            self.assertEqual(self.cursor(tx, "rewrite"), 1)
            # Done twice: the second removal finds the message already removed and refuses.
            with self.assertRaises(ValueError):
                self.delete(tx, stored.seq)

    def test_delete_refuses_what_is_not_of_this_site(self):
        """The route refuses missing messages and messages of the partner."""
        with store.transaction(ROOM) as tx:
            outside_seq = self.external(tx, n=20)
            with self.assertRaises(ValueError):
                self.delete(tx, outside_seq)
            local = self.post(tx, "An invented line that stays local.")
            self.assertEqual(self.delete(tx, local.seq), "not_sent")
            with self.assertRaises(ValueError):
                self.delete(tx, 999)
            self.assertEqual(self.body_of(tx, outside_seq), "An invented line from South.")
            self.assertEqual(self.body_of(tx, local.seq), retention.REMOVED)

    def test_delete_tells_never_crossed_from_dropped_by_clean_up(self):
        """Task 12: a message the 14-day clean-up dropped is not told "it never crossed" (section 5.4): the
        room no longer knows its number. A message that stayed local without a number (`exchange_unsent`)
        never crossed either."""
        with store.transaction(ROOM) as tx:
            # A queued message: `exported_through` has not reached it, so it never crossed.
            queued = self.post(tx, "An invented line that stays queued.")
            self.assertEqual(self.delete(tx, queued.seq), "not_sent")
            # A message that crossed, and whose confirmed envelope the clean-up dropped: the room no longer
            # knows its number, and the reason says so.
            crossed = self.post(tx, "An invented line that crossed.")
            self.numbered(tx, 4, crossed.seq, body="An invented line that crossed.")
            tx.execute("INSERT INTO exchange_local_removals (seq, why) VALUES (?, NULL)", (crossed.seq,))
            tx.execute("DELETE FROM exchange_outbox WHERE pair = ? AND seq = ?", (self.north.pair, crossed.seq))
            self.assertEqual(self.delete(tx, crossed.seq), "here_only")
            # A message that stayed local without a number: it never crossed either.
            kept = self.post(tx, "Another invented line that stays local.")
            tx.execute("INSERT INTO exchange_unsent (pair, seq, why) VALUES (?, ?, 'secret')",
                       (self.north.pair, kept.seq))
            tx.execute("INSERT INTO exchange_cursor (pair, key, value) VALUES (?, 'exported_through', ?)",
                       (self.north.pair, kept.seq))
            self.assertEqual(self.delete(tx, kept.seq), "not_sent")
            for row in (queued, crossed, kept):
                self.assertEqual(self.body_of(tx, row.seq), retention.REMOVED)

    def test_a_line_that_an_earlier_build_dropped_is_never_called_not_sent(self):
        earlier = secrets.token_hex(8)
        for name, pair in (("the pairing of now", self.north.pair), ("an earlier pairing", earlier)):
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_cursor")
                dropped = self.post(tx, "An invented line that crossed.")
                kept = self.post(tx, "An invented line that stayed local.")
                tx.execute("INSERT INTO exchange_unsent (pair, seq, why) VALUES (?, ?, 'secret')", (pair, kept.seq))
                tx.execute("INSERT INTO exchange_cursor (pair, key, value) VALUES (?, 'legacy_exported_through', ?)",
                           (pair, kept.seq))
                later = self.post(tx, "An invented line of this build.")
                self.assertEqual([self.delete(tx, row.seq) for row in (dropped, kept, later)],
                                 ["here_only", "not_sent", "not_sent"])

    def test_a_row_without_a_twin_or_a_seal_keeps_its_envelope_and_the_partner_is_asked(self):
        def seal(epoch, line):
            if epoch == 1:
                raise ValueError("The seal of this epoch is gone")
            return "0" * records.MAC_HEX

        with store.transaction(ROOM) as tx:
            stored = self.post(tx, "An invented line of an earlier build.")
            self.numbered(tx, 2, stored.seq, body="An invented line of an earlier build.")
            before = self.outbox_rows(tx, "message")
            partner = retention.delete(tx, stored.seq, pair=self.north.pair, site=self.north.site, epoch=2, seal=seal)
            self.assertEqual(partner, "asked")
            self.assertEqual(self.body_of(tx, stored.seq), retention.REMOVED)
            self.assertEqual(self.outbox_rows(tx, "message"), before)
            stone, = self.outbox_rows(tx, "tombstone")
            self.assertEqual((stone["epoch"], json.loads(stone["line"])["target"]), (2, {"epoch": 1, "n": 2}))

    def test_a_message_removed_before_the_partner_took_it(self):
        """Task 12: a `gone` envelope and no gap (section 5.4, F13): the partner settles the number through
        its real inbox rules and its stream goes on."""
        hello = self.north.outbox.add("hello")
        # South takes the hello; the stream of North waits at n = 2.
        self.assertEqual(self.south.inbox.take(ROOM, self.north.site, 1, 1, hello["line"], hello["mac"],
                                               pair=self.south.pair), "taken")
        with store.transaction(ROOM) as tx:
            stored = self.post(tx, "An invented line of North.")
            self.numbered(tx, 2, stored.seq, body="An invented line of North.")
            self.delete(tx, stored.seq)
            gone = tx.execute("SELECT line, mac FROM exchange_outbox WHERE pair = ? AND epoch = 1 AND n = 2",
                              (self.north.pair,)).fetchone()
        self.assertEqual(self.south.stream(self.north.site, 1)["need"], 2)
        self.assertEqual(self.south.inbox.take(ROOM, self.north.site, 1, 2, gone["line"], gone["mac"],
                                               pair=self.south.pair), "taken")
        stream = self.south.stream(self.north.site, 1)
        self.assertEqual((stream["state"], stream["need"]), ("open", 3))
        # The `gone` settles the number and stores no text: no gap, no message.
        settled = self.south.seen[(self.north.site, 1, 2)]
        self.assertEqual((settled["type"], settled["verdict"], settled["seq"]), ("gone", "taken", None))
        self.assertEqual(len(self.south.messages), 0)

    def test_a_tombstone_for_the_partners_own_message(self):
        """Task 12: an unread delivery goes, a read one stays as "Removed from the room by South" (section
        5.4); the row of `exchange_deleted` records the partner's removal."""
        # (name, the number, who read it, the delivery rows that stay)
        cases = [
            ("the member that has not read it loses the delivery", 3, False, {}),
            ("the member that read it keeps the line", 4, True, {"claude-a": "staged"}),
        ]
        for name, n, read, stays in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                seq = self.external(tx, n=n)
                if read:
                    tx.execute("INSERT OR REPLACE INTO delivery_marks (member_id, acked_through)"
                               " VALUES ('claude-a', ?)", (seq,))
                applied = retention.tombstone(tx, self.north.pair, self.south.site, records.Position(1, n),
                                              label="South")
                self.assertIs(applied, True)
                # The body is the wording of section 5.4, and never "erased".
                self.assertEqual(retention.removed_by("South"), "Removed from the room by South")
                self.assertEqual(self.body_of(tx, seq), "Removed from the room by South")
                # The unread deliveries go; a read one stays, with the new body.
                self.assertEqual(self.deliveries_of(tx, seq), stays)
                # The row of `exchange_deleted`: the partner removed it.
                row = tx.execute("SELECT * FROM exchange_deleted WHERE pair = ? AND origin = ? AND epoch = 1"
                                 " AND n = ?", (self.north.pair, self.south.site, n)).fetchone()
                self.assertEqual(dict(row), {"pair": self.north.pair, "origin": self.south.site, "epoch": 1,
                                             "n": n, "seq": seq, "by": "partner", "at": int(NOW)})
                # Done twice: the second tombstone finds the removal already made.
                self.assertIs(retention.tombstone(tx, self.north.pair, self.south.site, records.Position(1, n),
                                                  label="South"), False)

    def test_a_tombstone_for_a_message_the_room_already_pruned(self):
        """Task 12: a tombstone for a message whose room row the room's own pruning removed leaves nothing
        behind: this site holds no copy, so the tombstone applies nothing and writes no row (section 5.4)."""
        with store.transaction(ROOM) as tx:
            seq = self.external(tx, n=6)
            # The room's own pruning takes the row and its deliveries; the provenance stays (section 3.4).
            tx.execute("DELETE FROM messages WHERE seq = ?", (seq,))
            tx.execute("DELETE FROM deliveries WHERE seq = ?", (seq,))
            self.assertIs(retention.tombstone(tx, self.north.pair, self.south.site, records.Position(1, 6),
                                              label="South"), False)
            # No row of `exchange_deleted`: nothing was removed here.
            self.assertIsNone(tx.execute("SELECT 1 FROM exchange_deleted WHERE seq = ?", (seq,)).fetchone())
            # Done twice: the same answer, and the provenance is untouched.
            self.assertIs(retention.tombstone(tx, self.north.pair, self.south.site, records.Position(1, 6),
                                              label="South"), False)
            seen = tx.execute("SELECT verdict FROM exchange_seen WHERE pair = ? AND seq = ?",
                              (self.north.pair, seq)).fetchone()
            self.assertEqual(seen["verdict"], "taken")

    def test_a_tombstone_that_names_this_sites_stream(self):
        """Task 12: a tombstone that names this site's stream is refused (section 5.4); one for a number the
        partner never reached and this site does not hold leaves nothing behind."""
        # (name, the target, what is set up, the result)
        cases = [
            ("a number of this site's own stream", records.Position(1, 7), "own", None),
            ("a number the partner never reached and this site does not hold", records.Position(1, 50),
             "unreached", False),
            ("a number the partner's stream reached here but this site holds no copy of",
             records.Position(1, 50), "reached", False),
            ("a number of this site's own stream that the partner's stream also reached",
             records.Position(1, 9), "both", False),
        ]
        for name, target, setup, result in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_streams WHERE pair = ?", (self.north.pair,))
                if setup == "own":
                    # This site's own stream holds the number; the partner's stream reached only 3 here, so
                    # the number lies above everything verified of it: the tombstone is refused.
                    self.numbered(tx, target.n, 999)
                    verified = 3
                elif setup == "unreached":
                    # The partner's stream reached only 30 here, the number is above it, and this site's own
                    # outbox holds nothing at the number: nothing names this site's stream, nothing is refused.
                    verified = 30
                elif setup == "reached":
                    # The partner's stream reached 60 here, so the number lies on the partner's stream and a
                    # tombstone for it is not refused; this site holds no copy of the message.
                    verified = 60
                else:
                    # Both streams hold the number: the partner's stream reached it, so the tombstone is not
                    # refused because this site's outbox holds it too; this site holds no copy.
                    self.numbered(tx, target.n, 998)
                    verified = 60
                tx.execute("INSERT INTO exchange_streams (pair, origin, epoch, need, newest_verified, state,"
                           " held_why, held_n, oldest_offered) VALUES (?, ?, 1, 1, ?, 'open', NULL, NULL, 1)",
                           (self.north.pair, self.south.site, verified))
                if result is None:
                    with self.assertRaises(ValueError):
                        retention.tombstone(tx, self.north.pair, self.south.site, target, label="South")
                else:
                    self.assertIs(retention.tombstone(tx, self.north.pair, self.south.site, target,
                                                      label="South"), result)
                # Nothing was removed: no row of `exchange_deleted` names this site's stream.
                own = tx.execute("SELECT COUNT(*) FROM exchange_deleted WHERE pair = ? AND origin = ?",
                                 (self.north.pair, self.north.site)).fetchone()[0]
                self.assertEqual(own, 0)
                if setup in ("own", "both"):
                    # The own row still stands as a message.
                    row = tx.execute("SELECT type FROM exchange_outbox WHERE pair = ? AND epoch = 1 AND n = ?",
                                     (self.north.pair, target.n)).fetchone()
                    self.assertEqual(row["type"], "message")

    def test_purge_external(self):
        """Task 12: `purge-external` removes the local copies and sends nothing, before a cut and after one
        (section 5.4, C4.4)."""
        for state in ("confirmed", "cut"):
            with self.subTest(state=state), store.transaction(ROOM) as tx:
                self.north.state = state
                # A different number of the partner's stream in each case: the rows of one case stay in the file.
                n = 3 if state == "confirmed" else 13
                external_seq = self.external(tx, n=n)
                own = self.post(tx, "An invented line of North.")
                tomb_seq = self.external(tx, n=n + 1)
                retention.tombstone(tx, self.north.pair, self.south.site, records.Position(1, n + 1), label="South")
                rows_before = len(self.outbox_rows(tx))
                # The cut itself (tasks 22, 30) lives in the key file; this module reads no state.
                self.assertEqual(retention.purge_external(tx), 1)
                # The local copy is replaced, and the room's own message stays as it stands.
                self.assertEqual(self.body_of(tx, external_seq), "Removed from the room")
                self.assertEqual(self.body_of(tx, own.seq), "An invented line of North.")
                # A message a tombstone already removed keeps its wording and gets no second row.
                self.assertEqual(self.body_of(tx, tomb_seq), "Removed from the room by South")
                row = tx.execute("SELECT * FROM exchange_deleted WHERE pair = ? AND by = 'purge' AND seq = ?",
                                 (self.north.pair, external_seq)).fetchone()
                self.assertEqual(dict(row), {"pair": self.north.pair, "origin": self.south.site, "epoch": 1,
                                             "n": n, "seq": external_seq, "by": "purge", "at": int(NOW)})
                # Sends nothing: no outbox row, no tombstone, no rewrite; the feed keeps its lines.
                self.assertEqual(len(self.outbox_rows(tx)), rows_before)
                self.assertIsNone(self.cursor(tx, "rewrite"))
                self.assertEqual(self.deliveries_of(tx, external_seq), {"claude-a": "staged",
                                                                        "codex-b": "staged"})
                # Done twice: the second purge finds no copy left to remove.
                self.assertEqual(retention.purge_external(tx), 0)

    def test_purge_external_after_a_cut_and_a_new_pairing(self):
        """Task 12 / C4.4: `Remove external messages` works after a cut and after pairing again. The crossing
        settled under the earlier pair keeps its provenance there (section 3.4), the copy is still removed,
        and its row of `purge` records the message under the pair it crossed under."""
        with store.transaction(ROOM) as tx:
            self.north.state = "cut"
            seq = self.external(tx, n=23)
            # The site has paired again since: the earlier `exchange_seen` row keeps the earlier pair ID.
            earlier = secrets.token_hex(8)
            tx.execute("UPDATE exchange_seen SET pair = ? WHERE pair = ? AND seq = ?",
                       (earlier, self.north.pair, seq))
            self.assertEqual(retention.purge_external(tx), 1)
            self.assertEqual(self.body_of(tx, seq), "Removed from the room")
            row = tx.execute("SELECT * FROM exchange_deleted WHERE seq = ?", (seq,)).fetchone()
            self.assertEqual(dict(row), {"pair": earlier, "origin": self.south.site, "epoch": 1, "n": 23,
                                         "seq": seq, "by": "purge", "at": int(NOW)})
            # The room's other rows are untouched: the message keeps its delivery rows (section 5.4).
            self.assertEqual(self.deliveries_of(tx, seq), {"claude-a": "staged", "codex-b": "staged"})

    def test_keep_external_days(self):
        """Task 12: `keep_external_days` prunes the external text an owner keeps fewer days for (section
        5.4); the room's own messages stay, and the provenance stays (section 3.4)."""
        # (name, the setting in days, external?, the age in days, pruned?)
        cases = [
            ("an external message older than the setting", 5, True, 6, True),
            ("a recent external message", 5, True, 1, False),
            ("an old message of the room itself", 5, False, 60, False),
            ("the default keeps external text 30 days", None, True, 31, True),
            ("the default keeps a recent external message", None, True, 29, False),
        ]
        for index, (name, days, external, age, pruned) in enumerate(cases):
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_settings")
                if days is not None:
                    tx.execute("INSERT INTO exchange_settings (key, value) VALUES (?, ?)",
                               (retention.KEEP_DAYS_SETTING, days))
                if external:
                    seq = self.external(tx, n=10 + index)
                else:
                    seq = self.post(tx, "An invented line of the room.").seq
                tx.execute("UPDATE messages SET created_at = ? WHERE seq = ?", (int(NOW) - age * DAY, seq))
                if not external:
                    tx.execute("INSERT INTO deliveries (seq, member_id, state, offline, mentioned)"
                               " VALUES (?, 'codex-b', 'staged', 0, 0)", (seq,))
                result = retention.prune_external(tx, self.north.pair)
                present = tx.execute("SELECT 1 FROM messages WHERE seq = ?", (seq,)).fetchone() is not None
                self.assertEqual(present, not pruned)
                self.assertEqual(result, 1 if pruned else 0)
                # The delivery rows of a pruned message go; the provenance stays (section 3.4).
                delivery = tx.execute("SELECT 1 FROM deliveries WHERE seq = ?", (seq,)).fetchone() is not None
                self.assertEqual(delivery, not pruned)
                if external:
                    seen = tx.execute("SELECT 1 FROM exchange_seen WHERE pair = ? AND seq = ?",
                                      (self.north.pair, seq)).fetchone()
                    self.assertIsNotNone(seen)
        # A setting outside the limits of section 3.9 is refused.
        with store.transaction(ROOM) as tx:
            for value in (0, 31):
                tx.execute("INSERT OR REPLACE INTO exchange_settings (key, value) VALUES (?, ?)",
                           (retention.KEEP_DAYS_SETTING, value))
                with self.assertRaises(ValueError):
                    retention.prune_external(tx, self.north.pair)

    def test_the_14_day_clean_up(self):
        """Task 12: the clean-up drops only a contiguous prefix of confirmed envelopes older than 14 days,
        leaves unconfirmed ones alone, and always keeps the newest published row so `out_after` never falls
        to 0; a `checkpoint` names the oldest remaining row and `rewrite` rises (section 3.10)."""
        # (name, the rows as (n, state, age in days), the dropped numbers, the oldest the checkpoint names,
        #  the expected `out_after` before and after clean-up)
        cases = [
            ("a prefix stops at the first envelope that stays",
             [(1, "taken", 15), (2, "not_taken", 15), (3, "unconfirmed", 15), (4, "taken", 15),
              (5, "taken", 13), (6, "queued", 13)],
             [1, 2], {"epoch": 1, "n": 3}, {"epoch": 1, "n": 5}),
            ("an envelope exactly 14 days old is not older than 14 days",
             [(1, "taken", 14), (2, "queued", 15)],
             [], None, {"epoch": 1, "n": 1}),
            ("three old confirmed rows keep the newest published row so out_after does not fall to 0",
             [(1, "taken", 15), (2, "not_taken", 20), (3, "taken", 15)],
             [1, 2], {"epoch": 1, "n": 3}, {"epoch": 1, "n": 3}),
            ("the newest published row stays even when a queued row follows it",
             [(1, "taken", 15), (2, "not_taken", 20), (3, "taken", 15), (4, "queued", 1)],
             [1, 2], {"epoch": 1, "n": 3}, {"epoch": 1, "n": 3}),
            ("one old confirmed row stays and nothing is numbered",
             [(1, "taken", 15)],
             [], None, {"epoch": 1, "n": 1}),
        ]
        pairing = self.north.keys.record()
        for name, rows, dropped, oldest, out_after in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_outbox WHERE pair = ?", (self.north.pair,))
                tx.execute("DELETE FROM exchange_cursor WHERE pair = ?", (self.north.pair,))
                for n, state, age in rows:
                    self.numbered(tx, n, None, state=state, made_at=int(NOW) - age * DAY)
                self.assertEqual(outbox.need(tx, pairing)["out_after"], out_after)
                result = retention.clean_up(tx, self.north.pair, site=self.north.site, epoch=1, seal=self.seal)
                self.assertEqual(result, len(dropped))
                self.assertEqual(outbox.need(tx, pairing)["out_after"], out_after)
                left = [row["n"] for row in self.outbox_rows(tx) if row["type"] == "message"]
                self.assertEqual(left, [n for n, _, _ in rows if n not in dropped])
                if not dropped:
                    # Nothing eligible: nothing is numbered and no cursor moves.
                    self.assertEqual([row["type"] for row in self.outbox_rows(tx)],
                                     ["message"] * len(rows))
                    self.assertIsNone(self.cursor(tx, "rewrite"))
                    self.assertIsNone(self.cursor(tx, "oldest"))
                    continue
                # The checkpoint: one envelope at the next free number, naming the oldest remaining `n`.
                checkpoint_row = tx.execute("SELECT * FROM exchange_outbox WHERE pair = ? AND type = 'checkpoint'",
                                            (self.north.pair,)).fetchone()
                self.assertEqual(checkpoint_row["n"], max(n for n, _, _ in rows) + 1)
                self.assertEqual(json.loads(checkpoint_row["line"])["oldest"], oldest)
                self.assertEqual(checkpoint_row["mac"],
                                 self.north.seal(self.north.site, 1, checkpoint_row["line"]))
                self.assertEqual(json.loads(self.cursor(tx, "oldest")), oldest)
                # `rewrite` rose, and the checkpoint stands one above the epoch's own highest row.
                self.assertEqual(self.cursor(tx, "rewrite"), 1)

    def test_the_clean_up_reads_the_highest_through_of_each_epoch(self):
        """Section 3.10, task J4: the inbox keeps the highest `through` of each epoch of a receipt of the
        partner in `exchange_cursor` under a key of its own, and `clean_up` settles a row by that number: the
        row leaves the branch with its state still `unconfirmed`, and a row above every `through` stays."""
        # (name, the receipts of the partner in order as (epoch, n), the highest kept for each epoch,
        #  the rows as (n, age in days), the dropped numbers)
        cases = [
            ("no receipt of the partner has come", [], {},
             [(1, 15), (2, 15)], []),
            ("a receipt that does not name the oldest lines settles them too", [(1, 2)], {1: 2},
             [(1, 15), (2, 15), (3, 15)], [1, 2]),
            ("a receipt of a lower number leaves the highest alone", [(1, 3), (1, 2)], {1: 3},
             [(1, 15), (2, 15), (3, 15), (4, 15)], [1, 2, 3]),
            ("the same receipt twice changes nothing", [(1, 2), (1, 2)], {1: 2},
             [(1, 15), (2, 15), (3, 15)], [1, 2]),
            ("a receipt of another epoch keeps its own highest beside the first", [(1, 2), (2, 1)], {1: 2, 2: 1},
             [(1, 15), (2, 15), (3, 15)], [1, 2]),
        ]
        for name, receipts, held, rows, dropped in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_outbox WHERE pair = ?", (self.north.pair,))
                tx.execute("DELETE FROM exchange_cursor WHERE pair = ?", (self.north.pair,))
                for epoch, n in receipts:
                    retention.remember_through(tx, self.north.pair, records.Position(epoch, n))
                self.assertEqual(retention.throughs(tx, self.north.pair), held, name)
                for n, age in rows:
                    self.numbered(tx, n, None, state="unconfirmed", made_at=int(NOW) - age * DAY)
                self.assertEqual(retention.clean_up(tx, self.north.pair, site=self.north.site, epoch=1,
                                                    seal=self.seal), len(dropped), name)
                left = [(row["n"], row["state"]) for row in self.outbox_rows(tx) if row["type"] == "message"]
                self.assertEqual(left, [(n, "unconfirmed") for n, _ in rows if n not in dropped], name)

    def test_the_clean_up_keeps_an_epochs_newest_envelope_until_a_later_receipt(self):
        """Section 3.10: the clean-up keeps the newest envelope of an epoch until a receipt from a later
        epoch has come, also while a key change is confirmed on one side only."""
        # (name, rows as (epoch, n, kind, state, age), call epoch, dropped as (epoch, n), oldest, out_after)
        cases = [
            ("a key change confirmed on one side only keeps the earlier epoch's newest envelope",
             [(1, 1, "message", "taken", 15), (1, 2, "message", "taken", 15), (2, 1, "hello", "published", 1)],
             2, [(1, 1)], {"epoch": 1, "n": 2}, {"epoch": 2, "n": 1}),
            ("a one-sided key change with the new hello still queued keeps the earlier epoch's newest envelope",
             [(1, 1, "message", "taken", 15), (1, 2, "message", "taken", 15), (2, 1, "hello", "queued", 1)],
             2, [(1, 1)], {"epoch": 1, "n": 2}, {"epoch": 1, "n": 2}),
            ("a single old row in an earlier epoch stays until a receipt from the new epoch arrives",
             [(1, 1, "message", "taken", 15), (2, 1, "hello", "published", 1)],
             2, [], None, {"epoch": 2, "n": 1}),
            ("a taken receipt from the later epoch lets the earlier epoch's newest envelope go",
             [(1, 1, "message", "taken", 15), (1, 2, "message", "taken", 15), (2, 1, "hello", "taken", 1)],
             2, [(1, 1), (1, 2)], {"epoch": 2, "n": 1}, {"epoch": 2, "n": 1}),
            ("a not_taken receipt from the later epoch also lets the earlier epoch go",
             [(1, 1, "message", "taken", 15), (1, 2, "message", "taken", 15), (2, 1, "hello", "not_taken", 1)],
             2, [(1, 1), (1, 2)], {"epoch": 2, "n": 1}, {"epoch": 2, "n": 1}),
            ("across three epochs, only an epoch without a later receipt keeps its newest envelope",
             [(1, 1, "message", "taken", 20), (1, 2, "message", "taken", 20), (2, 1, "hello", "taken", 15),
              (2, 2, "message", "taken", 15), (3, 1, "hello", "published", 1)],
             3, [(1, 1), (1, 2), (2, 1)], {"epoch": 2, "n": 2}, {"epoch": 3, "n": 1}),
        ]
        pairing = self.north.keys.record()
        for name, rows, call_epoch, dropped, oldest, out_after in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_outbox WHERE pair = ?", (self.north.pair,))
                tx.execute("DELETE FROM exchange_cursor WHERE pair = ?", (self.north.pair,))
                for row_epoch, n, kind, state, age in rows:
                    self.numbered(tx, n, None, kind=kind, state=state, made_at=int(NOW) - age * DAY,
                                  epoch=row_epoch)
                self.assertEqual(outbox.need(tx, pairing)["out_after"], out_after)
                result = retention.clean_up(tx, self.north.pair, site=self.north.site, epoch=call_epoch,
                                            seal=self.seal)
                self.assertEqual(result, len(dropped))
                self.assertEqual(outbox.need(tx, pairing)["out_after"], out_after)
                left = [(row["epoch"], row["n"]) for row in self.outbox_rows(tx) if row["type"] != "checkpoint"]
                self.assertEqual(left, [(e, n) for e, n, _, _, _ in rows if (e, n) not in dropped])
                if not dropped:
                    self.assertIsNone(self.cursor(tx, "rewrite"))
                    self.assertIsNone(self.cursor(tx, "oldest"))
                    continue
                checkpoint_row = tx.execute("SELECT * FROM exchange_outbox WHERE pair = ? AND type = 'checkpoint'",
                                            (self.north.pair,)).fetchone()
                self.assertEqual((checkpoint_row["epoch"], checkpoint_row["n"]),
                                 (call_epoch, max(n for e, n, _, _, _ in rows if e == call_epoch) + 1))
                self.assertEqual(json.loads(checkpoint_row["line"])["oldest"], oldest)
                self.assertEqual(json.loads(self.cursor(tx, "oldest")), oldest)
                self.assertEqual(checkpoint_row["mac"],
                                 self.north.seal(self.north.site, call_epoch, checkpoint_row["line"]))
                self.assertEqual(self.cursor(tx, "rewrite"), 1)

    def test_the_clean_up_numbers_the_new_epoch_without_a_gap(self):
        """Task 12: after a key change the pair-wide `next_n` cursor can still hold a number of the previous
        epoch; the first envelope of the new epoch is numbered from the epoch's own rows, so no gap appears
        inside the new epoch (section 3.2)."""
        with store.transaction(ROOM) as tx:
            # The old epoch: confirmed and old, the clean-up drops them once a receipt from epoch 2 has come.
            # A stale `next_n` of them stays.
            self.numbered(tx, 1, None, state="taken", made_at=int(NOW) - 15 * DAY)
            self.numbered(tx, 2, None, state="taken", made_at=int(NOW) - 15 * DAY)
            tx.execute("INSERT OR REPLACE INTO exchange_cursor (pair, key, value) VALUES (?, 'next_n', '9')",
                       (self.north.pair,))
            # The new epoch: its `hello` at (2, 1), confirmed by a receipt from epoch 2.
            self.numbered(tx, 1, None, kind="hello", state="taken", epoch=2)
            dropped = retention.clean_up(tx, self.north.pair, site=self.north.site, epoch=2, seal=self.seal)
            # The two old-epoch envelopes were the contiguous confirmed prefix, and the checkpoint is
            # numbered at (2, 2), one above the new epoch's own rows: the stale `next_n` of 9 left no gap.
            self.assertEqual(dropped, 2)
            checkpoint_row = tx.execute("SELECT * FROM exchange_outbox WHERE pair = ? AND type = 'checkpoint'",
                                        (self.north.pair,)).fetchone()
            self.assertEqual((checkpoint_row["epoch"], checkpoint_row["n"]), (2, 2))
            # The stale cursor is put right: it names the number after the checkpoint, in the new epoch.
            self.assertEqual((self.cursor(tx, "epoch"), self.cursor(tx, "next_n")), (2, 3))
            self.assertEqual(json.loads(checkpoint_row["line"])["oldest"], {"epoch": 2, "n": 1})
            gone = tx.execute("SELECT COUNT(*) FROM exchange_outbox WHERE pair = ? AND epoch = 1",
                              (self.north.pair,)).fetchone()[0]
            self.assertEqual(gone, 0)

    def test_a_checkpoint_writes_one_notice_and_skips_nothing(self):
        """Task 12 / F34: a `checkpoint` writes one notice, and `need` never advances past a missing
        number."""
        # (name, the settled numbers, the stream's `need`, `oldest`, the notice, `need` after, the refused)
        cases = [
            ("a missing number: the branch dropped below `need`", range(1, 5), 5, records.Position(1, 8),
             "4 older messages from South are no longer on their branch", 5, frozenset()),
            ("a normal rewrite: the drop is below `need`", range(1, 10), 10, records.Position(1, 8),
             "7 older messages from South are no longer on their branch", 10, frozenset()),
            ("a refused envelope is not a message this site had", range(1, 5), 5, records.Position(1, 5),
             "3 older messages from South are no longer on their branch", 5, frozenset({2})),
        ]
        for name, numbers, need, oldest, notice, need_after, refused in cases:
            with self.subTest(name), store.transaction(ROOM) as tx:
                tx.execute("DELETE FROM exchange_seen WHERE pair = ?", (self.north.pair,))
                tx.execute("DELETE FROM exchange_streams WHERE pair = ?", (self.north.pair,))
                for n in numbers:
                    # A settled message whose room row the room has pruned (section 3.4): the provenance stays.
                    # A refused number keeps its reason of section 3.6, not `taken`.
                    verdict = "muted" if n in refused else "taken"
                    tx.execute("INSERT INTO exchange_seen (pair, origin, epoch, n, digest, type, sender,"
                               " sender_site, hop, verdict, seq, sent, taken_at)"
                               " VALUES (?, ?, 1, ?, ?, 'message', ?, 'south', 1, ?, NULL, ?, ?)",
                               (self.north.pair, self.south.site, n, secrets.token_hex(32), CROSSING, verdict,
                                FIXTURE["envelopes"]["message"]["sent"], int(NOW)))
                tx.execute("INSERT INTO exchange_streams (pair, origin, epoch, need, newest_verified, state,"
                           " held_why, held_n, oldest_offered) VALUES (?, ?, 1, ?, ?, 'open', NULL, NULL, 1)",
                           (self.north.pair, self.south.site, need, max(numbers)))
                notices_before = tx.execute("SELECT COUNT(*) FROM messages WHERE kind = 'notice'").fetchone()[0]
                result = retention.checkpoint(tx, self.north.pair, self.south.site, oldest, label="South")
                # One notice, with the words of F34, from the room itself: the number of the messages of the
                # partner this site took below `oldest`; the refused are not counted.
                self.assertEqual(result, sum(1 for n in numbers if n < oldest.n and n not in refused))
                notices = tx.execute("SELECT seq, sender_id, sender_role, body FROM messages"
                                     " WHERE kind = 'notice'").fetchall()
                self.assertEqual(len(notices), notices_before + 1)
                newest = notices[-1]
                self.assertEqual((newest["sender_id"], newest["sender_role"], newest["body"]),
                                 ("room", "system", notice))
                # The notice reaches every member's feed: one delivery row each, the way the room writes its
                # other notices (`settings_api.notice`, `triggers.notify`).
                fed = tx.execute("SELECT member_id FROM deliveries WHERE seq = ? ORDER BY member_id",
                                 (newest["seq"],)).fetchall()
                self.assertEqual([row["member_id"] for row in fed], ["claude-a", "codex-b"])
                # `need` did not move: a checkpoint cannot advance past a missing number (F34).
                row = tx.execute("SELECT need FROM exchange_streams WHERE pair = ? AND origin = ? AND epoch = 1",
                                 (self.north.pair, self.south.site)).fetchone()
                self.assertEqual(row["need"], need_after)
                # Nothing of the checkpoint crosses back: no outbox row and no rewrite.
                self.assertEqual(len(self.outbox_rows(tx)), 0)
                self.assertIsNone(self.cursor(tx, "rewrite"))


if __name__ == "__main__":
    unittest.main()
