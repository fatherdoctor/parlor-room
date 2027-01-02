"""The lines of the accounts of this site in the outbox, also while the site cannot read its access record.

The room, the key file and the partner are those of tests/test_exchange_outbox.py. Every name is invented.
"""

import unittest
from types import SimpleNamespace

from parlor_room.exchange import outbox, records, running
from parlor_room.room.pipeline import Refusal

from exchange_fakes import ROOM
from test_exchange_outbox import OPERATOR, OutboxCase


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


if __name__ == "__main__":
    unittest.main()
