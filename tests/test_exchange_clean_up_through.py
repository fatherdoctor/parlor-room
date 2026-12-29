"""What holds after the card: the 14-day clean-up of an exchange branch reads the `through` of a receipt of the
partner, and not the state of a row alone (docs/designs/v05-exchange-room.md, sections 3.10 and 8, task J4).

A receipt of the partner settles every line of the branch up to its `through`, also a line that receipt does not
name: it names at most `records.RECEIPT_NOT_TAKEN` refusals, and the older ones of them keep the state
`unconfirmed`, so the page keeps "Not confirmed". Such a line leaves the branch with the 14-day clean-up once
it is older than `records.CLEANUP_DAYS` days; a line above every `through` stays, and so do the other stops of
the clean-up: the newest published row, and the newest row of an epoch while no later epoch is confirmed.

The two real sites of `test_exchange_join.py`, and the pairing that file builds. South then stores its lines and
one pass of its carrier numbers them; North is off for eight days from there, so its border refuses every line as
too late. Two settles follow, and then 22 days of ordinary talk, so the old lines are over 14 days. One table
holds the rows and asks, at the end of each, whether the numbered envelopes of South still hold the bytes of the
old lines.

Two settles and not one: a site makes at most one receipt in `records.RECEIPT_EVERY_SECONDS`, and every round of
one `settle` shares the one moment its clock was set to. The first `need` of North runs before North takes the
lines, so its daily pass answers the envelopes it held for those eight days and stores its record; the pass that
answers the lines comes seconds later in the same settle and finds that record too new. The next `settle` sets
the clock `RECEIPT_EVERY_SECONDS + 1` on, and then that receipt is made.

A line goes straight into the store of the site that writes it, so no gate of the pipeline stands between the
line and the exchange, as in `test_exchange_keep_days.py`. The clock of the rooms is the clock of the computer
plus a number that the test raises, as in that file. Every site, member and message is invented, and the values
of a pairing are made at run time.
"""

import secrets

from parlor_room.exchange import records
from parlor_room.room import store
from parlor_room.room.pipeline import Message

from test_exchange_join import JoinTests


DAY = 86400
# The lines of South that North refuses as too late, the bytes that name them, one line of a day of ordinary
# talk, and the one line of South that no receipt of North has passed.
OLD = "old line {}."
BYTES = "old line"
TALK = "An ordinary line of the day."
STAYS = "One line of South that no receipt of North has passed."
ABSENCE = 8          # the days North is off, over the 7 of `records.BORDER["late_days"]`
TALK_DAYS = 22       # the days of ordinary talk after them, over the 14 of `records.CLEANUP_DAYS`


class CleanUpThroughTests(JoinTests):
    # The whole join runs in its own file; here only the pairing that file builds is used.
    test_two_sites_pair_talk_ask_change_keys_and_cut = None

    def pair(self):
        """The two sites pair, both owners confirm, and each site then admits the members of the other."""
        self.start()
        self.invite()
        self.accept()
        self.settle()
        for name in ("north", "south"):
            self.confirm(name)
            self.settle()
        self.admitted()
        self.settle()

    def write(self, name, text):
        """One line of the operator of this site, straight into the store of its room."""
        site = self.sites[name]
        with store.transaction(site.room.id) as tx:
            store.append(tx, Message(site.account, "operator", secrets.token_hex(16), text, standing="shared"))

    def old(self, count):
        """South stores `count` lines of its operator and one pass of its carrier numbers them. North is off for
        `ABSENCE` days from here, so each line is too late for its border."""
        for number in range(1, count + 1):
            self.write("south", OLD.format(number))
        self.carrier_pass("south")
        self.ahead += ABSENCE * DAY

    def day(self, both):
        """One day of ordinary talk: the clock goes on a day, each site writes one line, and the two sites carry
        until they are at rest. A row whose last line must stay carries South alone: then no receipt of North can
        pass that line, and no line of North crosses to South either."""
        self.ahead += DAY
        self.write("south", TALK)
        self.write("north", TALK)
        if both:
            self.settle()
        else:
            self.carrier_pass("south")

    def envelopes(self, text):
        """The `(n, state)` of the envelopes of South whose line 1 holds this text, oldest first. The clean-up
        drops envelopes of the branch, so a row here is one the branch of South still holds."""
        wanted = text.encode("utf-8")
        return [(row["n"], row["state"]) for row in
                self.rows("south", "SELECT epoch, n, state, line FROM exchange_outbox ORDER BY epoch, n")
                if wanted in row["line"]]

    def test_the_clean_up_drops_a_line_a_receipt_settled_without_naming_it(self):
        self.pair()
        # (the name of the row, how many lines of South stores, and whether one more line of South stays because
        #  no receipt of North has passed it)
        table = (
            ("40 lines, and one receipt of the partner names every refusal", 40, False),
            ("60 lines, and one receipt of the partner names the newest 50 of them", 60, False),
            ("60 lines, and one more line of South that no receipt has passed", 60, True),
        )
        for name, count, stays in table:
            with self.subTest(name):
                self.old(count)
                self.settle()      # North refuses every line as too late, and answers the envelopes it held
                self.settle()      # the receipt of the next moment answers the lines themselves
                unnamed = max(0, count - records.RECEIPT_NOT_TAKEN)
                # What stays: a receipt names the newest refusals, and the older lines keep "Not confirmed".
                self.assertEqual([state for _, state in self.envelopes(BYTES)],
                                 ["unconfirmed"] * unnamed + ["not_taken"] * (count - unnamed), name)
                if stays:
                    # One more line of South, above the `through` of that receipt: South carries alone from here,
                    # so North never takes this line and no receipt of its own can pass it.
                    self.write("south", STAYS)
                    self.carrier_pass("south")
                for _ in range(TALK_DAYS):
                    self.day(not stays)
                # What holds after the card: every old line left the branch, also the ones no receipt named.
                self.assertEqual(self.envelopes(BYTES), [], name)
                if stays:
                    self.assertNotEqual(self.envelopes(STAYS), [], name)


# The join of that file runs there once; the name here would run it a second time.
del JoinTests