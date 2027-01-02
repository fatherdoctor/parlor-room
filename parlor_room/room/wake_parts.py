"""The parts of the wake controller that `wake.py` reads and names: the tables of the other modules (`Tables`),
the rows of `wake_state` (`Rows`), the pairing of a room with an exchange as the controller reads it (`Cut`) and
the table of the next look after a "no" (`Look`), with the constants they use.

A part of `wake.py`, split so that each file stays within the working-line limit of the code. The rules are those
of the room design, section 6.3, and the notices of the origin of the whole controller are in `wake.py`, which
imports every name of this file, so each of them can still be imported from `wake.py`."""

from ..exchange import records as exchange_records


# The next look after `busy` or `unknown`: for a wake that the operator caused, then for every other.
BUSY_LOOKS = (5, 10, 20)
BUSY_LOOK = 30
# After `off`, `unavailable` or no wake socket: for a wake that the operator caused, every OFF_FIRST_LOOK seconds
# in the first OFF_FIRST seconds; then, and for every other wake, every OFF_LOOK seconds.
OFF_FIRST, OFF_FIRST_LOOK, OFF_LOOK = 60, 15, 300
# A trigger with this source is an ask of the other site's operator, in a room with an exchange.
EXTERNAL_SOURCE = exchange_records.TRIGGER_SOURCE
# The one state of a pairing in which such an ask can be open, and the reason of the cancel in every other state.
PAIR_CONFIRMED = exchange_records.PAIR_STATES[2]
CUT_REASON = "stopped"


class Tables:
    """Reads of the tables that other modules own."""

    @staticmethod
    def rows(tx, table, sql, params=()):
        """The rows of a query that needs `table`; none while the owner of the table is a stub."""
        known = tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        return tx.execute(sql, params).fetchall() if known else []

    @classmethod
    def acked(cls, tx):
        """Member ID -> the `seq` that its acknowledgement covers."""
        return {row["member_id"]: row["acked_through"] for row in cls.rows(
            tx, "delivery_marks", "SELECT member_id, acked_through FROM delivery_marks")}

    @classmethod
    def asked(cls, tx):
        """Trigger ID -> the `seq` of the newest operator mention that joined the open trigger."""
        return {row["trigger_id"]: row["asked_seq"] for row in cls.rows(
            tx, "reply_triggers",
            "SELECT trigger_id, asked_seq FROM reply_triggers WHERE state = 'open' AND asked_seq IS NOT NULL")}

    @classmethod
    def unread(cls, tx, member_id, seq):
        """No `read` of the member has returned this message yet."""
        rows = cls.rows(tx, "deliveries", "SELECT state FROM deliveries WHERE member_id = ? AND seq = ?",
                        (member_id, seq))
        return not rows or rows[0]["state"] == "staged"

    @classmethod
    def asked_again(cls, tx, member_id, seq):
        """The step of a turn opened after the member had acknowledged this message, and it did not acknowledge since."""
        return bool(cls.rows(tx, "deliveries", "SELECT 1 FROM deliveries WHERE member_id = ? AND seq = ?"
                             " AND state IN ('staged', 'fetched')", (member_id, seq)))

    @classmethod
    def room_wakes(cls, tx, window):
        """The automatic wakes that the room cap counts now."""
        rows = cls.rows(tx, "rate_buckets", "SELECT COUNT(*) FROM rate_buckets WHERE bucket = ? AND at > ?",
                        (f"room_wake:{tx.room.id}", tx.now - window))
        return rows[0][0] if rows else 0


class Rows:
    """The rows of `wake_state`."""

    @staticmethod
    def get(tx, trigger_id):
        return tx.execute("SELECT * FROM wake_state WHERE trigger_id = ?", (trigger_id,)).fetchone()

    @staticmethod
    def put(tx, trigger, state, **fields):
        """Write the row of a trigger. A column that is not named keeps its value."""
        fields = {"state": state, "member_id": trigger["member_id"], "trigger_seq": trigger["trigger_seq"],
                  **fields}
        tx.execute("INSERT OR IGNORE INTO wake_state (trigger_id, state) VALUES (?, ?)",
                   (trigger["trigger_id"], state))
        # The names are those of this file, never a value of a request.
        assignments = ", ".join(f"{name} = ?" for name in fields)
        tx.execute(f"UPDATE wake_state SET {assignments} WHERE trigger_id = ?",
                   (*fields.values(), trigger["trigger_id"]))

    @staticmethod
    def drop(tx, trigger_id):
        """Back to "no row"."""
        tx.execute("DELETE FROM wake_state WHERE trigger_id = ?", (trigger_id,))

    @staticmethod
    def at(row, now):
        """The time of the state of a row; now for a row that has none."""
        return now if row["at"] is None else row["at"]

    @staticmethod
    def correct(tx):
        """A time that is later than the clock becomes the clock's time, and a look keeps its wait from there.
        So a clock that was set back delays a wake by one window and no more."""
        tx.execute("UPDATE wake_state SET earliest = MIN(earliest, :now + (earliest - at)), at = :now"
                   " WHERE at > :now", {"now": tx.now})
        tx.execute("UPDATE wake_state SET since = :now WHERE since > :now", {"now": tx.now})

    @staticmethod
    def unclear(tx, attempt_id):
        """The attempt ended and nobody knows how: the rows it was made for are `uncertain` for good. A row that
        borrowed the attempt goes back to "no row", so its trigger gets a wake of its own after the floor."""
        tx.execute("UPDATE wake_state SET state = 'uncertain', woken = 1, repeating = 0, earliest = NULL, at = ?"
                   " WHERE state = 'sending' AND attempt_id IS ?", (tx.now, attempt_id))
        tx.execute("DELETE FROM wake_state WHERE state = 'sent' AND borrowed = 1 AND attempt_id IS ?",
                   (attempt_id,))

    @classmethod
    def lost(cls, tx, before=None):
        """End the attempts that are still `sending` with nothing behind them: every one at the start of the
        room, and later those from before `before`. The room cannot tell whether the request left."""
        if before is None:
            found = tx.execute("SELECT DISTINCT attempt_id FROM wake_state WHERE state = 'sending'").fetchall()
        else:
            found = tx.execute("SELECT DISTINCT attempt_id FROM wake_state WHERE state = 'sending' AND at <= ?",
                               (before,)).fetchall()
        for row in found:
            cls.unclear(tx, row["attempt_id"])


class Cut:
    """The pairing of a room with an exchange, as the wake controller reads it (exchange design, section 3.11).

    The terminal command of the cut writes the key file and nothing else, also while the server runs. So the room
    reads the state of that file itself: in each pass, which the timer makes every 5 seconds
    (`records.CUT_READ_SECONDS`), and in each attempt before a row becomes `sending`. The read holds the lock of the
    pairing inside the transaction of the room, in the order that `exchange/keys.py` names: the room first.
    """

    @staticmethod
    def pairing(room):
        """The state and pair ID of this room, read now; None when nobody can say: no key file, one that
        is not private or not valid, one of another room or site slug, or a module that is not built."""
        block = getattr(room, "exchange", None)
        try:
            from ..exchange import keys
            row = keys.Keys(block.pair_file, room.id, block.site_slug, block.operator_name).record()
        except Exception:
            return None
        return row["state"], row["pair"]

    @classmethod
    def checked(cls, gates, tx):
        """True when an ask of the other site may be woken in this room now: only while the pairing is confirmed.

        In every other state that the key file names (`cut`, and `invited` or `accepted` of a pairing that came after
        a cut) no such ask can be open, so every open `external` trigger is cancelled here, in this transaction,
        with its wake rows. A state that nobody can read cancels nothing and wakes nobody: a check that cannot run
        refuses. A room without an exchange has no ask of another site, and the answer is no there too.
        """
        if getattr(tx.room, "exchange", None) is None:
            return False
        pairing = cls.pairing(tx.room)
        if pairing is None:
            return False
        state, pair = pairing
        if state == PAIR_CONFIRMED:
            if not tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'exchange_seen'").fetchone():
                return False
            # The same partner can confirm a new pair before this process next sees the file.
            stale = tx.execute(
                "SELECT trigger_id FROM reply_triggers AS ask WHERE ask.state = 'open' AND ask.source = ?"
                " AND NOT EXISTS (SELECT 1 FROM exchange_seen AS seen"
                " WHERE seen.seq = ask.trigger_seq AND seen.pair = ?)",
                (EXTERNAL_SOURCE, pair)).fetchall()
            for row in stale:
                gates.triggers.cancel(tx, {"trigger": row["trigger_id"]}, CUT_REASON)
            return True
        gates.triggers.cancel(tx, {"source": EXTERNAL_SOURCE}, CUT_REASON)
        return False


class Look:
    """The time of the next look after a "no" (the table of the design, section 6.3)."""

    GROUPS = {"busy": "busy", "unknown": "busy", "floor": "floor"}

    @classmethod
    def group(cls, reason):
        """`busy`, `floor` or `off`. Every other word waits like `off`, which is the longest."""
        return cls.GROUPS.get(reason, "off")

    @staticmethod
    def delay(value, default):
        """A wait in seconds as a gate or an endpoint gave it; `default` for what is not a usable number."""
        # The comparison is false for NaN.
        if type(value) in (int, float) and 0 <= value < float("inf"):
            return max(1.0, float(value))
        return default

    @classmethod
    def after(cls, group, by_operator, looks, waited, retry_after):
        """Seconds until the next look, after the answer number `looks` of this group in a row, `waited`
        seconds after the first of them."""
        if group == "floor":
            return cls.delay(retry_after, BUSY_LOOK)
        if group == "busy":
            return BUSY_LOOKS[looks - 1] if by_operator and looks <= len(BUSY_LOOKS) else BUSY_LOOK
        return OFF_FIRST_LOOK if by_operator and waited < OFF_FIRST else OFF_LOOK
