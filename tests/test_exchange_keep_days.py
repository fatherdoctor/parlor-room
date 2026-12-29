"""The text of the partner that an owner keeps for fewer days leaves the room in the daily part of a carrier
pass (docs/designs/v05-exchange-room.md, sections 5.4 and 8.2).

The two real sites of `test_exchange_join.py`, and the pairing that file builds: North and South pair, both
owners confirm, and each site admits the members of the other. South then stores one line of its operator and
the two sites carry it, so North holds the text of the partner. Every row of the table lets a number of days
of ordinary talk go by, runs what the server runs in the room each hour (`store.prune`), and asks whether
North still holds the line the row names.

The clock of the rooms is the clock of the computer plus a number that the test raises, as in that file, so a
receipt and the daily part are due in each day. A line goes straight into the store of the site that writes
it, so no gate of the pipeline stands between the line and the exchange. Every site, member and message is
invented, and the values of a pairing are made at run time.
"""

import secrets

from parlor_room.exchange import api_settings, retention
from parlor_room.room import store
from parlor_room.room.pipeline import Message

from test_exchange_join import JoinTests


DAY = 86400
# The line of South that North keeps, the line of North's own operator, and an ordinary line of a day.
TEXT = "A line of South that North keeps for a while."
OWN = "A line of North's own operator."
TALK = "An ordinary line of the day."


class KeepDaysTests(JoinTests):
    # The whole join runs in its own file; here only the pairing that file builds is used.
    test_two_sites_pair_talk_ask_change_keys_and_cut = None

    def pair(self):
        """The two sites pair, both owners confirm, and each site admits the members of the other."""
        self.start()
        self.invite()
        self.accept()
        self.settle()
        for name in ("north", "south"):
            self.confirm(name)
            self.settle()
        self.admit()
        self.settle()

    def write(self, name, text):
        """One line of the operator of this site, straight into the store of its room."""
        site = self.sites[name]
        with store.transaction(site.room.id) as tx:
            store.append(tx, Message(site.account, "operator", secrets.token_hex(16), text, standing="shared"))

    def keep(self, days):
        """The owner of North sets the number of days it keeps the text of the partner (section 3.9)."""
        read = self.call("north", api_settings.read_route)
        self.assertEqual(read.code, 200, read.data)
        answer = self.call("north", api_settings.write_route, change={"keep_external_days": days},
                           revision=read.data["revision"])
        self.assertEqual(answer.code, 200, answer.data)

    def default(self):
        """No row of the setting at all, as before an owner touched it: the room keeps the text the number of
        days of `records.BORDER`."""
        with store.transaction(self.sites["north"].room.id) as tx:
            tx.execute("DELETE FROM exchange_settings WHERE key = ?", (retention.KEEP_DAYS_SETTING,))

    def day(self, south, north):
        """One day of ordinary talk: the clock goes on a day, each site writes one line, and the two carry it."""
        self.ahead += DAY
        self.write("south", south)
        self.write("north", north)
        self.settle()

    def holds(self, name, text):
        """Whether the messages of this site still hold a line with this text. The copy a site takes of the
        partner's line has the `seq` of its own room, so the text is the one key the two rooms share."""
        return any(row["body"] == text for row in self.messages(name))

    def room_pruned(self):
        """What the server runs in the room of North each hour: the oldest messages over the limit leave."""
        with store.transaction(self.sites["north"].room.id) as tx:
            store.prune(tx)

    def test_the_daily_part_prunes_the_text_an_owner_keeps_for_fewer_days(self):
        self.pair()
        # (the name of the row, the days an owner keeps, the days of talk, the line of the row, and whether
        #  North holds it afterwards)
        table = (
            ("an owner keeps the text 1 day, and 3 days have gone by", 1, 3, TEXT, False),
            ("the default keeps it, and 33 days have gone by", None, 33, TEXT, False),
            ("the default keeps it, and 20 days have gone by", None, 20, TEXT, True),
            ("an owner keeps the text 1 day, and the room's own line stays", 1, 3, OWN, True),
        )
        for number, (name, days, talk, which, held) in enumerate(table, 1):
            with self.subTest(name):
                # Every row writes its own two lines, so a text names one row and one row alone.
                text, own = f"{TEXT} number {number}.", f"{OWN} number {number}."
                if days is None:
                    self.default()
                else:
                    self.keep(days)
                self.write("south", text)
                self.settle()                     # North holds the text of the partner from here
                self.assertTrue(self.holds("north", text), name)
                self.day(TALK, own)               # the first day of this row carries the line of North
                for _ in range(talk - 1):
                    self.day(TALK, TALK)
                self.room_pruned()
                lines = {TEXT: text, OWN: own}
                self.assertEqual(self.holds("north", lines[which]), held, name)


# The join of that file runs there once; the name here would run it a second time.
del JoinTests
