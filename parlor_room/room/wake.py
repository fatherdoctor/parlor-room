"""The wake controller: who is woken, when, and what the room remembers of each attempt.

The rules are those of the room design, section 6.3. One row of `wake_state` belongs to one reply trigger:

    no row -> deferred -> sending -> sent -> repeated -> stopped
                              \\-> uncertain            (never sent again for this trigger)
    outside                                             (an automatic ask in a room whose waker is a mailbox)
    cancelled                                           (`triggers.py` writes it when the trigger ends)

One attempt is one member and all of its triggers that wait for a wake; of a runner, the oldest ones that one call
can answer (`RUNNER_ASKS`). Its gate order is
`pipeline.wake_attempt`; this module plans the attempt and gives the pipeline the record, the request and the
outcome. `sending` is committed before the endpoint is asked, so a room that stops in between finds the row at
its next start, records `uncertain` and asks nobody. Idea only, no code taken: agent-outbox, `store.py` (MIT), a
lease committed before the act and an unclear attempt that is never tried again.

A pass looks at one room: it cancels the triggers that an active mute hides, runs `triggers.expire`, asks the next
member of each turn in order (`in_order.advance`), reads the open triggers and makes at most one attempt for each member. `consider` and `nudge` only signal
the thread of the room, so no post waits for an endpoint; a nudge of the operator (`Nudge`) reads the tables first,
for its answer. The thread also passes every 5 seconds. It starts with
the first signal, or with `Controller.start(room_id)` from the start code, and its first pass is the start pass.
The helpers are methods, because every function of a room module is part of its interface.

What this module reads outside its own table, each a table for which section 4.7 has no call: `delivery_marks`
(the acknowledgement of a member), `deliveries` (whether a member read since a wake), `reply_triggers.asked_seq`
(the newest operator mention that joined a trigger) and `rate_buckets` (the room cap, for the `allowance` key).
A table that its module does not create yet counts as empty. This module sends the word `wake` and never `stop`.

**An ask of the other site** (exchange design, sections 3.8 and 3.11) is a trigger with the source `external`. Its
wake is automatic in every respect: the cause `auto`, the member's automatic numbers, the room cap, the times of an
automatic look, and in a room whose waker is a mailbox no request of the room at all. Only a trigger of the source
`mention` gives the cause `operator`, and only this site's operator opens one. In a room with an exchange each pass,
and each attempt before recording `sending` and again before the endpoint request, reads the state of the key file
(`Cut`): a pairing that is
not confirmed has no ask open, so every open `external` trigger is cancelled there, and a state that nobody can read
wakes nobody for such a trigger. A confirmed pairing can wake only asks recorded for its pair in `exchange_seen`.
So a cut from the terminal, which writes the key file and nothing else, ends the
asks of the other site with the next pass, or at the final check of an attempt that has yet to reach it.
"""

import math
import secrets
import threading
import time

from ..exchange import records as exchange_records
from . import endpoint, in_order, pipeline
from .pipeline import Decision, Message, Principal, Refusal, WakeAnswer, WakeContext


# The clock of the waits of the controller thread. A time in a table comes from `tx.now`. Tests replace it.
MONOTONIC = time.monotonic

# The fallback timer of a room, and how often it prunes the store.
TIMER_SECONDS = exchange_records.CUT_READ_SECONDS
PRUNE_SECONDS = 3600
# An `idle` note is honored once in this time for a member.
NOTE_SECONDS = 5
# A wake is open until the member reads, and for this long at most. A `sending` row that is older has no
# attempt behind it any more.
OPEN_SECONDS = 60
# One call of a runner answers so many asks, the oldest first (`runner.MAX_TRIGGERS`).
RUNNER_ASKS = 8
# One repeat, then the stop. A runner gets no repeat.
REPEAT_AFTER = 30 * 60
STOP_AFTER = 15 * 60
# The next look after `busy` or `unknown`: for a wake that the operator caused, then for every other.
BUSY_LOOKS = (5, 10, 20)
BUSY_LOOK = 30
# After `off`, `unavailable` or no wake socket: for a wake that the operator caused, every OFF_FIRST_LOOK seconds
# in the first OFF_FIRST seconds; then, and for every other wake, every OFF_LOOK seconds.
OFF_FIRST, OFF_FIRST_LOOK, OFF_LOOK = 60, 15, 300
# A gate that says "no" and names no time, and a member whose wakes are stopped.
DEFAULT_LOOK = 300

# A trigger with this source was opened by an operator message.
OPERATOR_SOURCE = "mention"
# A trigger with this source is an ask of the other site's operator, in a room with an exchange.
EXTERNAL_SOURCE = exchange_records.TRIGGER_SOURCE
# The one state of a pairing in which such an ask can be open, and the reason of the cancel in every other state.
PAIR_CONFIRMED = exchange_records.PAIR_STATES[2]
CUT_REASON = "stopped"
# After this many `unknown` answers in a row for an idle session, the page says that its screen is not recognized.
UNKNOWN_LOOKS = 3
# The answers of an endpoint after which the page says that the member cannot be woken.
CANNOT_WAKE = ("off", "unavailable", "unknown")
# The operator messages that are remembered as sent for a running turn. The oldest go first.
TURNED_KEPT = 4096

SCHEMA = (
    # `triggers.py` and `fanout.py` use the first four columns. `at` is the time of the state. `attempt_id` is the
    # ID of the request; a row with `borrowed` did not cause that request. `woken` says that a wake was sent for
    # the trigger, so every later one is automatic. `repeating` marks a row on its way to `repeated`. `looks` and
    # `since` count the answers of one kind in a row, for the time of the next look.
    """CREATE TABLE IF NOT EXISTS wake_state (
        trigger_id TEXT PRIMARY KEY,
        state TEXT NOT NULL,
        reason TEXT,
        earliest REAL,
        member_id TEXT,
        trigger_seq INTEGER,
        attempt_id TEXT,
        cause TEXT,
        borrowed INTEGER NOT NULL DEFAULT 0,
        woken INTEGER NOT NULL DEFAULT 0,
        repeating INTEGER NOT NULL DEFAULT 0,
        looks INTEGER NOT NULL DEFAULT 0,
        since REAL,
        at REAL)""",
    "CREATE INDEX IF NOT EXISTS wake_state_by_attempt ON wake_state (attempt_id)",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('wake', 1)",
)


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


class Plan:
    """What one attempt covers, and its cause."""

    @staticmethod
    def kind(record):
        return "runner" if record.kind == "runner" else "live"

    @staticmethod
    def covers(row, live, now):
        """An attempt is made for a trigger that has no row yet, that waits, or whose one repeat is due. A row
        that is `uncertain`, `stopped` or `outside` is never among them."""
        if row is None or row["state"] == "deferred":
            return True
        return row["state"] == "sent" and live and now - Rows.at(row, now) >= REPEAT_AFTER

    @staticmethod
    def cause(cover):
        """`operator` when a message of this site's operator opened one of the triggers and no wake was sent for it
        yet. A handoff, an ask of the other site (`external`), a source that this file does not know, the repeat
        and every later wake of a trigger are automatic."""
        for trigger, row in cover:
            if trigger["source"] == OPERATOR_SOURCE and (row is None or not row["woken"]):
                return "operator"
        return "auto"

    @staticmethod
    def turn_pairs(gates, tx, ctx):
        """The operator messages of this attempt that may go into a running turn, each as `(room ID, trigger ID,
        seq of the message)`. Only a wake that the operator's message caused for a live session has any: the
        trigger is a mention and no handoff, its row is `sending` for this attempt and no repeat, and no wake was
        sent for it yet."""
        if ctx.cause != "operator" or ctx.kind != "live":
            return ()
        rows = {row["trigger_id"]: row for row in tx.execute(
            "SELECT * FROM wake_state WHERE attempt_id = ? AND state = 'sending'", (ctx.attempt_id,))}
        asked = Tables.asked(tx)
        pairs = []
        for trigger in gates.triggers.pending(tx):
            row = rows.get(trigger["trigger_id"])
            if (row is None or trigger["member_id"] != ctx.member_id or trigger["source"] != OPERATOR_SOURCE
                    or row["woken"] or row["repeating"] or row["borrowed"]):
                continue
            seq = max(trigger["trigger_seq"], asked.get(trigger["trigger_id"]) or 0)
            pairs.append((ctx.room_id, trigger["trigger_id"], seq))
        return tuple(pairs)


class Pass:
    """One look at the wake work of one room, in one transaction."""

    def __init__(self, gates, tx, nudged=(), asks=True):
        self.gates, self.tx, self.now = gates, tx, tx.now
        self.nudged = set(nudged)  # the members whose `idle` note arrived
        # The answer of `Cut.checked` where a wake can follow. A pass that only reads shows every trigger.
        self.asks = asks
        self.roster = {member.member_id: member for member in gates.members.roster(tx)}

    def clear(self):
        """Before any wake: a mute that became active cancels what it hides, a trigger past its life ends, and
        the next member of a turn is asked."""
        gates, tx = self.gates, self.tx
        for trigger in gates.triggers.pending(tx):
            message = gates.store.get(tx, trigger["trigger_seq"])
            if message is not None and gates.mutes.hides(tx, trigger["member_id"], message) is True:
                gates.triggers.cancel(tx, {"trigger": trigger["trigger_id"]}, "muted")
        gates.triggers.expire(tx)
        in_order.advance(tx)

    def waiting(self):
        """Member ID -> its open triggers that still have wake work, each as `(trigger, row)`.

        An `ack` that covers the message of a trigger ends the wake work for it; a `read` alone does not. In a room
        whose waker is a mailbox every automatic ask, a handoff and an ask of the other site alike, gets the row
        `outside` here, and nothing is sent for it: there the room wakes for its own operator's word and for nothing
        else. An ask of the other site is not among them while nobody can say that the pairing stands (`Cut`).
        """
        tx = self.tx
        acked, asked = Tables.acked(tx), Tables.asked(tx)
        outside = getattr(tx.room, "waker", "room") == "outside"
        found = {}
        for trigger in self.gates.triggers.pending(tx):
            if trigger["source"] == EXTERNAL_SOURCE and self.asks is not True:
                continue
            row = Rows.get(tx, trigger["trigger_id"])
            covered = max(trigger["trigger_seq"], asked.get(trigger["trigger_id"]) or 0)
            if (acked.get(trigger["member_id"], 0) >= covered
                    and not Tables.asked_again(tx, trigger["member_id"], trigger["trigger_seq"])):
                # The member acknowledged: its wakes are no longer stopped.
                if row is not None and row["state"] == "stopped":
                    Rows.drop(tx, trigger["trigger_id"])
                continue
            if row is None and outside and trigger["source"] != OPERATOR_SOURCE:
                Rows.put(tx, trigger, "outside", at=self.now)
                row = Rows.get(tx, trigger["trigger_id"])
            found.setdefault(trigger["member_id"], []).append((trigger, row))
        return found

    def cover(self, member_id, cause):
        """What an attempt for this member covers now."""
        record = self.roster.get(member_id)
        if record is None:
            return []
        return self.covered(record, self.wakeable(record, self.waiting().get(member_id, ())), cause)

    def covered(self, record, found, cause):
        """Those of the member's triggers that one attempt covers. A runner gets its oldest asks, as many as one call
        answers. External asks wait for an automatic attempt so they use its room cap and member limits."""
        if cause == "operator":
            found = [(trigger, row) for trigger, row in found if trigger["source"] != EXTERNAL_SOURCE]
        if Plan.kind(record) == "live":
            return found
        return sorted(found, key=lambda pair: pair[0]["trigger_seq"])[:RUNNER_ASKS]

    def wakeable(self, record, mine):
        """All of the member's triggers that wait for a wake. The cause of an attempt comes from these: an operator's
        ask behind the oldest ones of a runner needs their call first."""
        live = Plan.kind(record) == "live"
        return [(trigger, row) for trigger, row in mine if Plan.covers(row, live, self.now)]

    def missed(self, member_id, mine):
        """A runner says that it is idle, so no call of it will read an ask that is `sent` and still unread: that ask
        waits for a wake again. `woken` stays, so this wake is automatic. Returns the triggers with their rows as they
        are now."""
        asked = Tables.asked(self.tx)
        for trigger, row in mine:
            newest = max(trigger["trigger_seq"], asked.get(trigger["trigger_id"]) or 0)
            if row is not None and row["state"] == "sent" and Tables.unread(self.tx, member_id, newest):
                Rows.put(self.tx, trigger, "deferred", reason=None, earliest=None, attempt_id=None, borrowed=0,
                         at=self.now)
        return [(trigger, Rows.get(self.tx, trigger["trigger_id"])) for trigger, _ in mine]

    def stopped(self):
        """A member got its repeat and did not answer: the room stopped waking it."""
        return any(row is not None and row["state"] == "stopped" and row["reason"] is None
                   for mine in self.waiting().values() for _, row in mine)

    def asleep(self):
        """The members with an ask that no wake reached, and that only their owner can make wakeable again.

        The last answer of an endpoint is the one that `agents.state` shows as `no_wake`. An ask without a row is new:
        its first wake can still arrive, so it says nothing of a member that has a wake socket."""
        from . import agents
        found = []
        for member_id, mine in self.waiting().items():
            record = self.roster.get(member_id)
            if record is None:
                continue
            states = {None if row is None else row["state"] for _, row in mine}
            if not record.wake_socket:
                sleeps = bool(states & {None, "deferred", "sending"})
            else:
                # `sending` counts, or the word would go for a moment at each new look.
                sleeps = (bool(states & {"deferred", "sending"})
                          and Controller.answers.get(member_id) in agents.NO_WAKE)
            if sleeps:
                found.append(member_id)
        return found

    def notice(self, record):
        """The one notice of a stop, for the operator and for the feeds."""
        stored = self.gates.store.append(self.tx, Message(
            "room", "system", secrets.token_hex(16), f"Wakes stopped for @{record.handle}: no response.",
            kind="notice"))
        self.gates.fanout.stage(self.tx, stored, Principal("room", "system"))

    def ends(self, record, mine):
        """Stop the wake work that got no acknowledgement: 15 minutes after the repeat, and for a runner, which
        gets no repeat, 30 minutes after the wake. Returns the triggers with their rows as they are now."""
        live = Plan.kind(record) == "live"
        stopped = False
        for trigger, row in mine:
            if row is None:
                continue
            age = self.now - Rows.at(row, self.now)
            if ((row["state"] == "repeated" and age >= STOP_AFTER)
                    or (row["state"] == "sent" and not live and age >= REPEAT_AFTER)):
                Rows.put(self.tx, trigger, "stopped", reason=None, earliest=None, at=self.now)
                stopped = True
        if not stopped:
            return mine
        self.notice(record)
        return [(trigger, Rows.get(self.tx, trigger["trigger_id"])) for trigger, _ in mine]

    def open_wake(self, member_id, mine):
        """The attempt ID of the member's open wake, or None. A wake is open from `sending` until the member's
        next `read`, and for 60 seconds at most: that `read` returns every open trigger."""
        for trigger, row in mine:
            if (row is not None and row["state"] in ("sending", "sent", "repeated") and not row["borrowed"]
                    and row["attempt_id"] and self.now - Rows.at(row, self.now) < OPEN_SECONDS
                    and Tables.unread(self.tx, member_id, trigger["trigger_seq"])):
                return row["attempt_id"]
        return None

    def open_seconds(self, member_id, mine):
        """How long the member's open wake stays open when nobody reads; 0 without an open wake."""
        opened = self.open_wake(member_id, mine)
        return max((OPEN_SECONDS - (self.now - Rows.at(row, self.now)) for _, row in mine
                    if opened is not None and row is not None and row["attempt_id"] == opened
                    and not row["borrowed"]), default=0)

    def due(self, member_id, row):
        """This trigger is a reason to look now. An `idle` note makes a waiting wake due, whatever its time."""
        if row is None or row["state"] != "deferred" or row["earliest"] is None:
            return True
        return row["earliest"] <= self.now or member_id in self.nudged

    def plan(self, member_id, mine):
        """The attempt to make for one member now, as a `WakeContext`, or None."""
        tx = self.tx
        record = self.roster.get(member_id)
        if record is None:
            return None
        live = Plan.kind(record) == "live"
        if not live and member_id in self.nudged:
            mine = self.missed(member_id, mine)
        mine = self.ends(record, mine)
        wakeable = self.wakeable(record, mine)
        cause = Plan.cause(wakeable)
        cover = self.covered(record, wakeable, cause)
        # An operator's ask behind the cover does not wait for the time of an automatic look. After one attempt with its
        # cause the rows hold that cause, and their own times count again.
        raised = cause != Plan.cause(cover) and any(row is not None and row["cause"] != cause for _, row in cover)
        if not raised and not any(self.due(member_id, row) for _, row in cover):
            return None
        opened = self.open_wake(member_id, mine)
        if opened is not None:
            # No second request: the read that the open wake causes returns the new trigger too. The call of a runner
            # takes only as many as it has places left.
            joined = sum(row is not None and row["attempt_id"] == opened for _, row in mine)
            if any(row is not None and row["attempt_id"] == opened and row["cause"] == "operator"
                   for _, row in mine):
                cover = [(trigger, row) for trigger, row in cover if trigger["source"] != EXTERNAL_SOURCE]
            for trigger, row in cover if live else cover[:max(0, RUNNER_ASKS - joined)]:
                if row is None:
                    Rows.put(tx, trigger, "sent", attempt_id=opened, borrowed=1, woken=1, at=self.now)
            return None
        halted = [(trigger, row) for trigger, row in mine
                  if row is not None and row["state"] == "stopped" and row["reason"] is None]
        if cause == "operator":
            # The operator mentions the member again: its wakes are no longer stopped.
            for trigger, _ in halted:
                Rows.put(tx, trigger, "stopped", reason="lifted")
        elif halted:
            for trigger, row in cover:
                if row is None or row["state"] == "deferred":
                    Rows.put(tx, trigger, "deferred", reason="stopped", earliest=self.now + DEFAULT_LOOK,
                             at=self.now)
            return None
        messages = (self.gates.store.get(tx, trigger["trigger_seq"]) for trigger, _ in cover)
        return WakeContext(tx.room.id, member_id, secrets.token_hex(16),
                           tuple(message for message in messages if message is not None), cause,
                           Plan.kind(record))

    def plans(self):
        """At most one attempt for each member."""
        found = (self.plan(member_id, mine) for member_id, mine in self.waiting().items())
        return [ctx for ctx in found if ctx is not None]


class Nudge:
    """The operator's press on "Nudge": wake a member once more for the asks that it has not read.

    A press works like a new mention of the operator: it takes the rows of a wake that ended away, so the
    controller makes a fresh attempt through every gate. It opens no trigger, so messages that ask the member
    nothing cause no wake. The answer says what the room knows at once; no endpoint is asked here.
    """

    # As in `triggers.Wake`, without `outside`: there the room wakes nobody for a handoff.
    RESET = ("sent", "repeated", "stopped", "uncertain")

    @classmethod
    def press(cls, room_id, member_id):
        gates = pipeline.real_gates()
        with gates.store.transaction(room_id) as tx:
            Rows.correct(tx)
            answer, look = cls.decide(gates, tx, member_id)
        if look:
            Controller.signal(room_id, member_id)
        return answer

    @classmethod
    def decide(cls, gates, tx, member_id):
        """The answer, and whether the controller has to look now."""
        room = Pass(gates, tx)
        record = room.roster.get(member_id)
        if record is None:
            raise Refusal(404, "unknown_member")
        hidden = gates.mutes.hides(tx, member_id, None)
        if hidden is not False:
            raise Refusal(409, "muted") if hidden is True else Refusal(503, "policy_unavailable")
        mine = room.waiting().get(member_id, [])
        asked = Tables.asked(tx)
        cover = [(trigger, row) for trigger, row in mine
                 if (row is None or row["state"] != "outside") and Tables.unread(
                     tx, member_id, max(trigger["trigger_seq"], asked.get(trigger["trigger_id"]) or 0))]
        cause = Plan.cause([(trigger, None if cls.ended(row) else row) for trigger, row in cover])
        kind = Plan.kind(record)
        allowed = cls.allowed(gates, tx, WakeContext(tx.room.id, member_id, secrets.token_hex(16), (), cause, kind))
        if allowed.allowed is not True and allowed.reason in ("room_paused", "member_paused"):
            raise Refusal(409, allowed.reason)
        if not cover:
            return {"state": "nothing"}, False
        if allowed.allowed is not True and allowed.reason == "policy_unavailable":
            raise Refusal(503, "policy_unavailable")
        if not record.wake_socket or gates.members.active(tx, member_id) is not True:
            raise Refusal(503, "unavailable")
        wait = cls.wait(gates, tx, room, mine, allowed, member_id, cause, kind)
        running = any(row["id"] == member_id and row["running"] for row in gates.members.summary(tx) or ())
        busy = running or any(row is not None and row["state"] == "deferred" and Look.group(row["reason"]) == "busy"
                              for _, row in cover)
        # The open call of a runner is known by its row `sent`, so that row stays.
        look = not wait and not (running and kind == "runner")
        if look:
            for trigger, row in cover:
                if cls.ended(row):
                    Rows.drop(tx, trigger["trigger_id"])
        if busy:
            return {"state": "busy"}, look
        if wait:
            return {"state": "later", "retry_after": math.ceil(wait)}, False
        return {"state": "sent"}, True

    @classmethod
    def ended(cls, row):
        return row is not None and row["state"] in cls.RESET

    @staticmethod
    def allowed(gates, tx, ctx):
        """The answer of the policy, as in `pipeline.wake_decision`. Nothing is charged."""
        decision = gates.policy.allows_wake(tx, ctx)
        if isinstance(decision, Decision) and decision.allowed is True:
            decision = gates.policy.reply_allowed(tx, ctx.member_id,
                                                  "mention" if ctx.cause == "operator" else "handoff")
        return decision if isinstance(decision, Decision) else Decision(False, "policy_unavailable")

    @staticmethod
    def wait(gates, tx, room, mine, allowed, member_id, cause, kind):
        """Seconds until the gates let a wake of this member through; 0 when they do now."""
        waits = [room.open_seconds(member_id, mine),
                 gates.wake_ledger.next_allowed(member_id, cause, kind, tx.now)]
        if allowed.allowed is not True:
            waits.append(Look.delay(allowed.earliest, DEFAULT_LOOK))
        if cause != "operator":
            waits.append(gates.rate.retry_after(tx, f"room_wake:{tx.room.id}",
                                                pipeline.ROOM_WAKE_LIMIT + len(room.roster),
                                                pipeline.ROOM_WAKE_WINDOW))
        return max(waits)


class Controller:
    """The wake controller of one room: one thread, one pass at a time, and one attempt at a time for a member
    whatever room asks."""

    rooms = {}  # room ID -> Controller
    locks = {}  # member ID -> the lock of its attempts
    opened = {}  # live member ID -> its newest wake: (room ID, the newest message that it was for, the time)
    answers = {}  # member ID -> the word of the last answer of its endpoint; None after an accepted wake
    unknown = {}  # member ID -> its `unknown` answers in a row while its session did not work
    turned = {}  # (room ID, trigger ID, the `seq` of the operator's message) that was once sent for a running turn
    guard = threading.Lock()

    def __init__(self, room_id):
        self.room_id = room_id
        self.signalled = threading.Event()
        self.passing = threading.Lock()
        self.nudged = set()
        self.notes = {}  # member ID -> when its last `idle` note was honored
        self.recovered = False  # the start pass ran
        self.pruned = MONOTONIC()
        self.thread = None
        self.stopping = False

    @classmethod
    def of(cls, room_id):
        with cls.guard:
            if room_id not in cls.rooms:
                cls.rooms[room_id] = cls(room_id)
            return cls.rooms[room_id]

    @classmethod
    def lock(cls, member_id):
        with cls.guard:
            return cls.locks.setdefault(member_id, threading.Lock())

    @classmethod
    def signal(cls, room_id, member_id=None):
        """Ask the thread of the room for a pass and return at once. The caller never waits for an endpoint."""
        room = cls.of(room_id)
        with cls.guard:
            if member_id is not None:
                room.nudged.add(member_id)
            if room.thread is None:
                room.thread = threading.Thread(target=room.loop, name=f"parlor-room-wake-{room_id}", daemon=True)
                room.thread.start()
        room.signalled.set()

    @classmethod
    def note(cls, room_id, member_id):
        """An `idle` note of a member. It causes a pass at once, at most one in 5 seconds. A note that comes sooner
        waits for the next pass of the timer: a session often turns idle twice, and the second time is the true one."""
        room = cls.of(room_id)
        now = MONOTONIC()
        with cls.guard:
            last = room.notes.get(member_id)
            if last is not None and 0 <= now - last < NOTE_SECONDS:
                room.nudged.add(member_id)
                return
            room.notes[member_id] = now
        cls.signal(room_id, member_id)

    @classmethod
    def start(cls, room_id):
        """Start the thread of a room. Its first pass is the start pass, and from then the timer runs."""
        cls.signal(room_id)

    @classmethod
    def stop(cls):
        """End every thread and forget what this process knows. The tables stay, so the next pass of a room is a
        start pass again."""
        with cls.guard:
            rooms, cls.rooms, cls.locks = list(cls.rooms.values()), {}, {}
            cls.opened, cls.answers, cls.unknown, cls.turned = {}, {}, {}, {}
        for room in rooms:
            room.stopping = True
            room.signalled.set()
            if room.thread is not None and room.thread is not threading.current_thread():
                room.thread.join(timeout=10)

    @classmethod
    def answered(cls, ctx, answer, now, working=False):
        """Keep what the endpoint of a member said. A wake that may have been typed is open, whatever room it was for.

        `unknown` is counted while the session does not work (`working` false): its idle screen is not recognized. An
        `unknown` in a turn and every other answer start the count again."""
        with cls.guard:
            cls.answers[ctx.member_id] = None if answer.result == "accepted" else answer.reason
            if answer.result == "refused" and answer.reason == "unknown" and not working:
                cls.unknown[ctx.member_id] = cls.unknown.get(ctx.member_id, 0) + 1
            else:
                cls.unknown.pop(ctx.member_id, None)
            if answer.result != "refused" and ctx.kind == "live" and ctx.messages:
                cls.opened[ctx.member_id] = (ctx.room_id, max(message["seq"] for message in ctx.messages), now)

    @classmethod
    def unrecognized(cls, member_id):
        """The endpoint of this agent said `unknown` three times in a row while its session did not work."""
        with cls.guard:
            return cls.unknown.get(member_id, 0) >= UNKNOWN_LOOKS

    @classmethod
    def turn_once(cls, pairs):
        """True when one of these operator messages was not yet sent for a running turn; all of them count as sent
        from now. So one message goes into a turn once at most, whatever the answer is and however often the
        operator presses Nudge. The pairs are kept in memory."""
        with cls.guard:
            fresh = [pair for pair in pairs if pair not in cls.turned]
            for pair in fresh:
                cls.turned[pair] = True
            while len(cls.turned) > TURNED_KEPT:
                cls.turned.pop(next(iter(cls.turned)))
            return bool(fresh)

    @classmethod
    def open_elsewhere(cls, gates, ctx):
        """A wake for another room is open: the member did not read that room since, and it is not a minute old. One wake
        serves every room, because the member reads the room that waits longest. A runner starts one call for each ask, so it
        is no part of this.

        This runs outside any transaction: two rooms that each hold their own and ask for the other's would wait for ever.
        """
        with cls.guard:
            opened = cls.opened.get(ctx.member_id)
        if opened is None or ctx.kind != "live":
            return False
        room_id, seq, at = opened
        if room_id == ctx.room_id:
            return False
        try:
            with gates.store.transaction(room_id) as tx:
                return 0 <= tx.now - at < OPEN_SECONDS and Tables.unread(tx, ctx.member_id, seq)
        except Refusal:
            # The room was deleted or cannot be read: nothing is open there.
            return False

    @staticmethod
    def wait_for_other(gates, ctx):
        """The member is busy with the wake of another room: look again as after that answer. Nothing was asked, so no wake
        is charged."""
        with gates.store.transaction(ctx.room_id) as tx:
            room = Pass(gates, tx, asks=Cut.checked(gates, tx))
            for trigger, row in room.cover(ctx.member_id, ctx.cause):
                same = row is not None and row["looks"] and Look.group(row["reason"]) == "busy"
                looks, since = (row["looks"] + 1, row["since"]) if same else (1, tx.now)
                delay = Look.after("busy", ctx.cause == "operator", looks, 0, None)
                Rows.put(tx, trigger, "deferred", reason="busy", earliest=tx.now + delay, attempt_id=None, borrowed=0,
                         repeating=int(row is not None and (row["state"] == "sent" or bool(row["repeating"]))),
                         looks=looks, since=since, at=tx.now)

    @classmethod
    def run(cls, room_id, nudged=()):
        """One pass of a room now, in the thread of the caller."""
        cls.of(room_id).look(nudged)

    def loop(self):
        while not self.stopping:
            self.signalled.wait(TIMER_SECONDS)
            self.signalled.clear()
            if self.stopping:
                break
            with self.guard:
                nudged, self.nudged = self.nudged, set()
            try:
                self.look(nudged)
            except Exception:
                # Nothing is lost: the tables hold every trigger, and the next pass reads them again.
                pass

    def look(self, nudged=()):
        """One pass: the start pass first, then the room's own rules, then one attempt for each member."""
        gates = pipeline.real_gates()
        with self.passing:
            with gates.store.transaction(self.room_id) as tx:
                # Before anything else, in the start pass too: after a cut no ask of the other site stays open.
                asks = Cut.checked(gates, tx)
                # Before anything is asked: a row that is `sending` with no attempt behind it is `uncertain`.
                Rows.lost(tx, tx.now - OPEN_SECONDS if self.recovered else None)
                Rows.correct(tx)
                room = Pass(gates, tx, nudged, asks)
                room.clear()
                plans = room.plans()
            self.recovered = True
            for ctx in plans:
                with self.lock(ctx.member_id):
                    try:
                        if self.open_elsewhere(gates, ctx):
                            self.wait_for_other(gates, ctx)
                        else:
                            pipeline.wake_attempt(gates, ctx)
                    except Exception:
                        # The rows say where the attempt stopped. One that stays `sending` becomes `uncertain`.
                        continue
            self.prune(gates)

    def prune(self, gates):
        """Once an hour, in a transaction of its own."""
        now = MONOTONIC()
        if 0 <= now - self.pruned < PRUNE_SECONDS:
            return
        self.pruned = now
        with gates.store.transaction(self.room_id) as tx:
            gates.store.prune(tx)


def ensure_schema(tx):
    """Create this module's table."""
    for statement in SCHEMA:
        tx.execute(statement)


def consider(room_id, seq):
    """After the commit of a post or of a decline: signal the controller of that room and return at once. The
    pass reads the open triggers from the tables, so `seq` only says that something changed."""
    Controller.signal(room_id)


def nudge(room_id, member_id, by_operator=False):
    """An `idle` note arrived: look at that member's waiting wake now. A member with no waiting wake gets
    nothing, except a runner with an ask that was `sent` and that it did not read (`Pass.missed`).

    With `by_operator` the operator asks for one more wake (`Nudge`), and the answer says what happens, before any
    endpoint is asked: `{"state": "sent"}` when the controller was asked for a wake, `{"state": "busy"}`,
    `{"state": "nothing"}` when no ask is unread, or `{"state": "later", "retry_after": seconds}`. A mute or a pause
    refuses with 409 and its word, and a member that cannot be woken with `503 unavailable`. An `idle` note never
    sets it: a member must not cause a second wake with the operator's cause for itself.
    """
    if by_operator:
        return Nudge.press(room_id, member_id)
    Controller.note(room_id, member_id)


def record(tx, ctx, decision):
    """Write the decision of step 1 on every trigger that the attempt covers: `sending` with the attempt ID when
    allowed, else `deferred` with the reason and the time of the next look.

    The triggers are read here again, in the transaction of the gates. When they are gone, or the operator's
    trigger that gave the attempt its cause is, nothing becomes `sending`, and `ask` then asks nobody. The state of
    the pairing is read here again too (`Cut`), so a cut that came after the pass ends the asks of the other site
    before any wake for them.
    """
    gates = pipeline.real_gates()
    room = Pass(gates, tx, asks=Cut.checked(gates, tx))
    cover = room.cover(ctx.member_id, ctx.cause)
    if not cover:
        return
    repeats = {trigger["trigger_id"]: int(row is not None and (row["state"] == "sent" or bool(row["repeating"])))
               for trigger, row in cover}
    if decision.allowed is True:
        waiting = room.wakeable(room.roster[ctx.member_id], room.waiting()[ctx.member_id])
        if ctx.cause == "operator" and Plan.cause(waiting) != "operator":
            return
        for trigger, _ in cover:
            Rows.put(tx, trigger, "sending", attempt_id=ctx.attempt_id, cause=ctx.cause, borrowed=0,
                     repeating=repeats[trigger["trigger_id"]], earliest=None, at=tx.now)
        return
    earliest = tx.now + Look.delay(decision.earliest, DEFAULT_LOOK)
    for trigger, _ in cover:
        Rows.put(tx, trigger, "deferred", reason=decision.reason, earliest=earliest, attempt_id=None, borrowed=0,
                 cause=ctx.cause, repeating=repeats[trigger["trigger_id"]], looks=0, since=None, at=tx.now)


def ask(ctx):
    """Write the one wake request and wait for its answer. A "no" before a byte left is `refused`; an answer of
    `unconfirmed`, and no answer, are `uncertain`.

    One case has a second request in the same attempt: the endpoint answered `busy` and said that it can put the
    line into the running turn, and the attempt is for a message of the operator that was not yet sent so
    (`Plan.turn_pairs`, `Controller.turn_once`). That request holds the key `turn`. An endpoint that did not offer
    it never gets the key, so an endpoint from before sees the request of before. The attempt was charged once.
    """
    gates = pipeline.real_gates()
    try:
        with gates.store.transaction(ctx.room_id) as tx:
            # A terminal cut can land after the sending rows commit.
            asks = Cut.checked(gates, tx)
            sending = tx.execute(
                "SELECT reply_triggers.source FROM wake_state JOIN reply_triggers USING (trigger_id)"
                " WHERE wake_state.attempt_id = ? AND wake_state.state = 'sending'",
                (ctx.attempt_id,)).fetchall()
            if not asks and any(row["source"] == EXTERNAL_SOURCE for row in sending):
                return WakeAnswer("refused", "unavailable")
            member = next((item for item in gates.members.roster(tx) if item.member_id == ctx.member_id), None)
            owner_uid = gates.members.owner_uid(tx, ctx.member_id)
            try:
                pairs = Plan.turn_pairs(gates, tx, ctx) if sending else ()
            except Exception:
                # What cannot be read is not asked for: the wake stays the plain one.
                pairs = ()
    except Exception:
        # The room could not read its own rows. No socket was opened, so this is a clean "no".
        return WakeAnswer("refused", "unavailable")
    if not sending:
        # Every trigger of the attempt ended first: there is nothing to wake for.
        return WakeAnswer("refused", "cancelled")
    if member is None or not member.wake_socket or type(owner_uid) is not int:
        return WakeAnswer("refused", "unavailable")
    cause = "operator" if ctx.cause == "operator" else "auto"
    try:
        answer = endpoint.ask(member.wake_socket, owner_uid, "wake", ctx.attempt_id, cause)
    except ValueError:
        # The request had another form, and no socket was opened.
        return WakeAnswer("refused", "unavailable")
    if isinstance(answer, endpoint.Offered) and pairs and Controller.turn_once(pairs):
        # Nothing was typed so far. The pairs are marked before the request: whatever comes back, no second one.
        try:
            answer = endpoint.ask(member.wake_socket, owner_uid, "wake", ctx.attempt_id, cause, turn=True)
        except ValueError:
            return WakeAnswer("refused", "unavailable")
    if answer.result == "accepted":
        return WakeAnswer("accepted")
    if answer.result == "refused" and answer.reason != "unconfirmed":
        return WakeAnswer("refused", answer.reason, answer.retry_after)
    return WakeAnswer("uncertain", answer.reason)


def settle(tx, ctx, answer):
    """Write the outcome of an attempt on its rows: `sent` (or `repeated`), `deferred` after a clean "no", else
    `uncertain`. A row that a cancel reached in between stays `cancelled`."""
    working = False
    if answer.result == "refused" and answer.reason == "unknown":
        # Only this answer needs the state of the session: `unknown` in a turn says nothing of the idle screen.
        try:
            working = any(row["id"] == ctx.member_id and row["running"]
                          for row in pipeline.real_gates().members.summary(tx) or ())
        except Exception:
            # What cannot be read is not counted: the page must not say "not recognized" on a guess.
            working = True
    Controller.answered(ctx, answer, tx.now, working)
    rows = tx.execute("SELECT * FROM wake_state WHERE attempt_id = ? AND state = 'sending'",
                      (ctx.attempt_id,)).fetchall()
    if answer.result == "accepted":
        for row in rows:
            tx.execute("UPDATE wake_state SET state = ?, woken = 1, repeating = 0, reason = NULL, earliest = NULL,"
                       " looks = 0, since = NULL, at = ? WHERE trigger_id = ?",
                       ("repeated" if row["repeating"] else "sent", tx.now, row["trigger_id"]))
        return
    if answer.result != "refused":
        Rows.unclear(tx, ctx.attempt_id)
        return
    # A clean "no": nothing was typed, and the pipeline gave the charges back.
    group = Look.group(answer.reason)
    same = [row for row in rows if row["looks"] and Look.group(row["reason"]) == group]
    looks = 1 + max((row["looks"] for row in same), default=0)
    since = min((row["since"] for row in same if row["since"] is not None), default=tx.now)
    delay = Look.after(group, ctx.cause == "operator", looks, tx.now - since, answer.retry_after)
    tx.execute("UPDATE wake_state SET state = 'deferred', reason = ?, earliest = ?, looks = ?, since = ?, at = ?,"
               " attempt_id = NULL WHERE attempt_id = ? AND state = 'sending'",
               (answer.reason, tx.now + delay, looks, since, tx.now, ctx.attempt_id))
    tx.execute("DELETE FROM wake_state WHERE state = 'sent' AND borrowed = 1 AND attempt_id = ?",
               (ctx.attempt_id,))


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this."""
    tx.execute("DELETE FROM wake_state WHERE trigger_seq < ?", (below_seq,))


def summary(tx):
    """The keys `allowance` and `automation` of the stream snapshot: the automatic wakes left under the room
    cap, for each member the whole seconds until its next wake of each cause and, after a refusal of its endpoint, the
    word in `refused`, and whether the room stopped waking a member that did not answer.

    `asleep` has the IDs of the members that only their owner can make wakeable again (`Pass.asleep`), and `reachable`
    says whether the socket through which the agents of this room come is served. Both are facts of now: nothing is
    stored for them and no endpoint is asked."""
    from . import members as sockets
    gates = pipeline.real_gates()
    roster = gates.members.roster(tx)
    left = pipeline.ROOM_WAKE_LIMIT + len(roster) - Tables.room_wakes(tx, pipeline.ROOM_WAKE_WINDOW)
    room = Pass(gates, tx)
    stopped, waiting = room.stopped(), room.waiting()
    members = {}
    for member in roster:
        waits = {}
        for key, cause in (("operator_in", "operator"), ("auto_in", "auto")):
            wait = gates.wake_ledger.next_allowed(member.member_id, cause, Plan.kind(member), tx.now)
            waits[key] = math.ceil(Look.delay(wait, 0)) if wait else 0
        # What the endpoint of the member said at the last look, when it cannot wake: the page shows it in the menu.
        words = [row["reason"] for _, row in waiting.get(member.member_id, ())
                 if row is not None and row["state"] == "deferred" and row["reason"] in CANNOT_WAKE]
        if words:
            waits["refused"] = words[-1]
        members[member.member_id] = waits
    # A direct room has a socket of its own; every other room shares the one of the site (`service.Door`).
    socket_key = tx.room.id if tx.room.form == "direct" else sockets.Listener.SITE
    return {"allowance": {"room_auto_left": max(0, left), "members": members},
            "automation": {"state": "stopped" if stopped else "on", "reason": "no_response" if stopped else None,
                           "asleep": room.asleep(), "reachable": socket_key in sockets.Listener.serving}}
