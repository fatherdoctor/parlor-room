"""The answers in order: a message of the person that asks two or more members asks them one after another.

The room setting `in_order` turns this on, and `order` holds the order for `@everyone` (`policy.py`). It is off at the
start, and a message that names one member, a room with one agent, a direct room and the preset "scheduled" never use it.

One message is one **turn**, and each member that it asks is one step. A step is the ordinary reply trigger of that
member for that message, with 1, 2, 3 ... in its column `round`; an ask outside a turn has 0, and so has the step of a
member that left the room before its turn came. No other place holds a turn:

- **Who is asked, and in which order:** the rows of `deliveries` with `mentioned`. `fanout.stage` writes them in the order
  of the turn, so a change of the setting counts from the next message on.
- **Where the turn is:** the trigger with the highest `round`. A member that is passed over at once gets a trigger too,
  which is closed from the start. So a restart finds the turn again, and nobody is asked twice for one message.

`advance` looks at every turn. The wake controller calls it in each pass, before it plans a wake.
"""

from . import mutes, triggers


BUILT = True

# A member that said "I work on it" has this long from then. Without that, it has `reply_wait` of the room.
WORKING_WAIT = 60 * 60

# Why a member was passed over, with the end of its notice. A pause of the whole room has none.
SKIPPED = {"muted": "it was muted.", "member_paused": "it was paused.", "away": "it was offline."}


class Order:
    """The setting, as `policy.summary` gives it."""

    @staticmethod
    def on(settings):
        """Rules that cannot be read are no yes."""
        return settings.get("in_order") is True and settings.get("preset") != "scheduled"

    @staticmethod
    def arranged(roster, wanted):
        """The members in the order of the IDs `wanted`. The others come after them, in the order of the room."""
        return sorted(roster, key=lambda member: wanted.index(member.member_id) if member.member_id in wanted
                      else len(wanted))


class Turn:
    """The turn of one message of the person."""

    # The members that the message asks and that had no step yet.
    LEFT = ("SELECT d.member_id, d.state FROM deliveries AS d WHERE d.seq = {seq} AND d.mentioned = 1 AND NOT EXISTS"
            " (SELECT 1 FROM reply_triggers AS t WHERE t.member_id = d.member_id AND t.trigger_seq = d.seq)")
    # The last step of each turn that is not over. SQLite takes the other columns from the row of the MAX.
    LAST = ("SELECT * FROM (SELECT *, MAX(\"round\") FROM reply_triggers WHERE source = 'mention' AND \"round\" > 0"
            " GROUP BY trigger_seq) AS last WHERE state IN ('open', 'expired') OR EXISTS ("
            + LEFT.format(seq="last.trigger_seq") + ") ORDER BY trigger_seq")

    def __init__(self, tx, seq, sender_id, round_=0):
        self.tx, self.seq, self.sender_id, self.round = tx, seq, sender_id, round_

    @staticmethod
    def known(tx, seq):
        """The message is asked in order, whatever the setting says now."""
        return tx.execute("SELECT 1 FROM reply_triggers WHERE trigger_seq = ? AND source = 'mention' AND \"round\" > 0"
                          " LIMIT 1", (seq,)).fetchone() is not None

    @classmethod
    def awaits(cls, tx, seq, member_id):
        """The member has its step of this message still before it."""
        return cls.known(tx, seq) and any(row["member_id"] == member_id for row in cls(tx, seq, None).left())

    @classmethod
    def unfinished(cls, tx):
        """Each turn that is not over, with its last step."""
        return [(cls(tx, step["trigger_seq"], step["source_sender_id"], step["round"]), step)
                for step in tx.execute(cls.LAST).fetchall()]

    @classmethod
    def end_all(cls, tx, reason):
        for turn, _ in cls.unfinished(tx):
            turn.end(reason)

    @classmethod
    def leave(cls, tx, member_id):
        """The member is out of the room: it is not asked for any message from before, also when it comes back. These
        steps have no place in the order, so the last step of each turn stays the last one."""
        for turn, _ in cls.unfinished(tx):
            if any(row["member_id"] == member_id for row in turn.left()):
                triggers.Steps.skip(tx, member_id, turn.seq, turn.sender_id, 0, "removed")

    def left(self):
        return self.tx.execute(self.LEFT.format(seq="?") + " ORDER BY d.rowid", (self.seq,)).fetchall()

    def ask_next(self, settings):
        """Ask the next member that can be asked now. One that is muted, paused or offline is passed over for good, with
        one notice, and in a paused room everybody is, without one."""
        for row in self.left():
            member_id, trigger_id, reason = row["member_id"], None, "away"
            if settings.get("paused") is True:
                reason = "paused"
            elif row["state"] == "suppressed" or mutes.hides(self.tx, member_id, None) is not False:
                reason = "muted"
            else:
                trigger_id = triggers.open(self.tx, member_id, self.seq, self.sender_id)
                if trigger_id is None and triggers.Room.paused(self.tx, member_id):
                    reason = "member_paused"
            self.round += 1
            if trigger_id is not None:
                return triggers.Steps.begin(self.tx, trigger_id, self.round)
            triggers.Steps.skip(self.tx, member_id, self.seq, self.sender_id, self.round, reason)
            if reason in SKIPPED:
                triggers.Room.notify(self.tx, f"skipped:{self.seq}:{member_id}",
                                     f"@{triggers.Room.handle(self.tx, member_id)} was skipped: {SKIPPED[reason]}", self.seq)

    def end(self, reason):
        """Nobody else is asked for this message. An open step stays open: its member can still answer."""
        for row in self.left():
            self.round += 1
            triggers.Steps.skip(self.tx, row["member_id"], self.seq, self.sender_id, self.round, reason)

    @staticmethod
    def is_silent(step, settings, now):
        """The member was asked and did not end its step in time."""
        if step["state"] == "open":
            if step["working_at"] is not None:
                return now >= step["working_at"] + WORKING_WAIT
            return now >= step["opened_at"] + settings["reply_wait"]
        return step["state"] == "expired"


def advance(tx):
    """Ask the next member of each turn whose last step is over: by a reply, a pass, a call that broke off, or silence."""
    settings = triggers.Room.settings(tx)
    if not settings:
        # The rules cannot be read now. The next look finds the same turns.
        return
    for turn, step in Turn.unfinished(tx):
        if not Order.on(settings):
            if turn.left():
                turn.end("off")
                triggers.Room.notify(tx, f"order-off:{turn.seq}",
                                     "Answers in order was turned off. Nobody else is asked for this message.", turn.seq)
        elif Turn.is_silent(step, settings, tx.now):
            # The cause of `triggers.decline`: a call that breaks off after this writes no second notice.
            triggers.Room.notify(tx, f"broke-off:{step['trigger_id']}",
                                 f"@{triggers.Room.handle(tx, step['member_id'])} did not answer in time.", turn.seq)
            triggers.Steps.late(tx, step["trigger_id"])
            turn.ask_next(settings)
        elif step["state"] != "open":
            turn.ask_next(settings)
