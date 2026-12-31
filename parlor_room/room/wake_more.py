"""One pass of the wake controller. Methods import from wake at call time so replacements there still apply."""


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
        from .wake import in_order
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
        from .wake import EXTERNAL_SOURCE, OPERATOR_SOURCE, Rows, Tables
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
        from .wake import EXTERNAL_SOURCE, Plan, RUNNER_ASKS
        if cause == "operator":
            found = [(trigger, row) for trigger, row in found if trigger["source"] != EXTERNAL_SOURCE]
        if Plan.kind(record) == "live":
            return found
        return sorted(found, key=lambda pair: pair[0]["trigger_seq"])[:RUNNER_ASKS]

    def wakeable(self, record, mine):
        """All of the member's triggers that wait for a wake. The cause of an attempt comes from these: an operator's
        ask behind the oldest ones of a runner needs their call first."""
        from .wake import Plan
        live = Plan.kind(record) == "live"
        return [(trigger, row) for trigger, row in mine if Plan.covers(row, live, self.now)]

    def missed(self, member_id, mine):
        """A runner says that it is idle, so no call of it will read an ask that is `sent` and still unread: that ask
        waits for a wake again. `woken` stays, so this wake is automatic. Returns the triggers with their rows as they
        are now."""
        from .wake import Rows, Tables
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
        from .wake import Controller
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
        from .wake import Message, Principal, secrets
        stored = self.gates.store.append(self.tx, Message(
            "room", "system", secrets.token_hex(16), f"Wakes stopped for @{record.handle}: no response.",
            kind="notice"))
        self.gates.fanout.stage(self.tx, stored, Principal("room", "system"))

    def ends(self, record, mine):
        """Stop the wake work that got no acknowledgement: 15 minutes after the repeat, and for a runner, which
        gets no repeat, 30 minutes after the wake. Returns the triggers with their rows as they are now."""
        from .wake import Plan, REPEAT_AFTER, Rows, STOP_AFTER
        live = Plan.kind(record) == "live"
        stopped = []
        for trigger, row in mine:
            if row is None:
                continue
            age = self.now - Rows.at(row, self.now)
            if ((row["state"] == "repeated" and age >= STOP_AFTER)
                    or (row["state"] == "sent" and not live and age >= REPEAT_AFTER)):
                Rows.put(self.tx, trigger, "stopped", reason=None, earliest=None, at=self.now)
                stopped.append(trigger["trigger_id"])
        if not stopped:
            return mine
        self.tx.execute("CREATE TABLE IF NOT EXISTS wake_stops (trigger_id TEXT PRIMARY KEY)")
        for trigger_id in stopped:
            self.tx.execute("INSERT OR IGNORE INTO wake_stops (trigger_id) VALUES (?)", (trigger_id,))
        self.notice(record)
        return [(trigger, Rows.get(self.tx, trigger["trigger_id"])) for trigger, _ in mine]

    def open_wake(self, member_id, mine):
        """The attempt ID of the member's open wake, or None. A wake is open from `sending` until the member's
        next `read`, and for 60 seconds at most: that `read` returns every open trigger."""
        from .wake import OPEN_SECONDS, Rows, Tables
        for trigger, row in mine:
            if (row is not None and row["state"] in ("sending", "sent", "repeated") and not row["borrowed"]
                    and row["attempt_id"] and self.now - Rows.at(row, self.now) < OPEN_SECONDS
                    and Tables.unread(self.tx, member_id, trigger["trigger_seq"])):
                return row["attempt_id"]
        return None

    def open_seconds(self, member_id, mine):
        """How long the member's open wake stays open when nobody reads; 0 without an open wake."""
        from .wake import OPEN_SECONDS, Rows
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
        from .wake import DEFAULT_LOOK, EXTERNAL_SOURCE, Plan, RUNNER_ASKS, Rows, WakeContext, secrets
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
