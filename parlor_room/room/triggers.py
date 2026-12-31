"""A reply trigger: open, attach, acknowledge, consume once, decline, cancel, expire.

The rules are those of the room design, section 6.2, with the interface of its section 4.7. A trigger is the one
thing that lets an agent post: one final reply and one acknowledgement before it. Every function runs in the open
transaction of its caller, so a use that a later gate refuses rolls back with that post. The helpers are methods,
because every function of a room module is part of its interface.

What this module reads and writes outside its own table:

- `store.get`, to see who wrote the message that a trigger is opened for. The caller's word alone opens nothing.
- `members.active` and `policy.gate_pause`, before a trigger opens. An answer that is not a clear "yes" opens
  nothing. `policy.summary` gives the preset and the life of an acknowledged trigger, and `policy.allows_handoff`
  the number of handoffs.
- `wake_state`, the table of `wake.py`: the rows of a trigger that ended become `cancelled`, and a new operator
  mention that attaches takes the row away, so the controller looks again. Only the columns `trigger_id` and
  `state` are used, and a table that `wake.py` does not create yet counts as empty.
- `store.find_duplicate`, `store.append` and `fanout.stage`, for the one notice of a chain that reached the
  handoff limit, the one of an ask whose call broke off and the one of an ask whose time ended without an
  answer. `members.roster` gives the handle in the last two.

**Handoffs** (design, section 6.7). A reply may ask another member: that is one trigger with the source `handoff`.
All the handoffs that follow from one operator message share its `root_seq`, and the rows with that `root_seq` are
the count. So the count outlasts a restart, no agent can reset it, and only a new operator message starts a new one.

**An ask from the other site** (exchange design, section 3.8) is one trigger with the source `external`. Only a
stored message of an outside operator in a room with an exchange opens one, and only when `pipeline.external_post`
asks for it. It is never a mention: the wake controller and the budget read every source but `mention` as
automatic. Its reply hands nothing on, so one ask from outside wakes one member and no second one.
"""

# The class `Handoff` is adapted from agentchattr, router.py (the hop cap that only a person's message resets).
# Source: https://github.com/bcurts/agentchattr/blob/54736676d7df/router.py#L6-L113
# License: MIT. Copyright line, license text and the list of changes: notices/room-triggers.txt.

import hashlib
import re
import secrets
from importlib import import_module

from ..exchange import records as exchange_records
from .pipeline import Message, PostContext, Principal, Refusal, outside_id


# The life of a trigger: 60 minutes from the mention that opened or refreshed it.
CHAT_LIFE = 60 * 60
# With an acknowledgement: 4 hours from the acknowledgement, 1 to 12 by the room's setting.
WORKING_LIFE, WORKING_LIFE_MIN, WORKING_LIFE_MAX = 4 * 3600, 1 * 3600, 12 * 3600

# The ceiling of the handoffs for one operator message, whatever the policy answers.
HANDOFFS_MAX = 5
# A trigger that opened later than this after its operator message hands nothing on.
CHAIN_LIFE = 60 * 60

# The third source is the ask of the other site's operator in an exchange room.
EXTERNAL = exchange_records.TRIGGER_SOURCE
SOURCES = ("mention", "handoff", EXTERNAL)
# What a member may say in a `decline`, and why the room cancels.
DECLINE_REASONS = ("declined", "failed", "timeout", "stopped")
# The reasons of a call that broke off, with the end of the notice for each. Any other reason writes no notice.
BROKE_OFF = {"failed": "the call failed.", "timeout": "it ran out of time.", "stopped": "it was stopped."}
CANCEL_REASONS = ("paused", "member_paused", "muted", "removed", "stopped")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS reply_triggers (
        trigger_id TEXT PRIMARY KEY,
        member_id TEXT NOT NULL,
        trigger_seq INTEGER NOT NULL,
        source_sender_id TEXT NOT NULL,
        source TEXT NOT NULL,
        root_seq INTEGER NOT NULL,
        "round" INTEGER NOT NULL,
        state TEXT NOT NULL,
        reason TEXT,
        closed_by TEXT,
        opened_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        life REAL NOT NULL,
        working_at REAL,
        wake_due INTEGER NOT NULL,
        asked_seq INTEGER,
        client_msg_id TEXT,
        reply_seq INTEGER,
        outcome TEXT,
        outcome_key TEXT,
        closed_at REAL,
        UNIQUE (member_id, trigger_seq))""",
    "CREATE INDEX IF NOT EXISTS reply_triggers_by_state ON reply_triggers (state, member_id)",
    "CREATE INDEX IF NOT EXISTS reply_triggers_by_root ON reply_triggers (root_seq)",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('triggers', 1)",
)


class Room:
    """What the other modules say about a member and the room. Each is asked through its own call, and looked up
    when it is needed, so no module has to load before this one."""

    @staticmethod
    def module(name):
        return import_module(f"{__package__}.{name}")

    @classmethod
    def message(cls, tx, seq):
        return cls.module("store").get(tx, seq)

    @classmethod
    def active(cls, tx, member_id):
        try:
            return cls.module("members").active(tx, member_id) is True
        except Exception:
            return False

    @classmethod
    def paused(cls, tx, member_id):
        """The room or this member is paused, or the policy cannot say. `gate_pause` reads the member's row first
        and the room's second; it is asked as for a post of that member and charges nothing."""
        ctx = PostContext(tx.room.id, Principal(member_id, "agent"), "", "")
        try:
            cls.module("policy").gate_pause(tx, ctx)
        except Exception:
            return True
        return False

    @classmethod
    def settings(cls, tx):
        try:
            found = cls.module("policy").summary(tx)
        except Exception:
            found = None
        return found if isinstance(found, dict) else {}

    @classmethod
    def attaches(cls, tx):
        """The preset "Scheduled": a later mention joins the member's open trigger."""
        return cls.settings(tx).get("preset") == "scheduled"

    @classmethod
    def working_life(cls, tx):
        """The seconds an acknowledged trigger lives from its acknowledgement, inside the limits of this file."""
        value = cls.settings(tx).get("working_life")
        if type(value) is not int:
            return WORKING_LIFE
        return min(max(value, WORKING_LIFE_MIN), WORKING_LIFE_MAX)

    @classmethod
    def handoffs(cls, tx, message):
        """The number of handoffs that the room allows for the reply `message`, at most HANDOFFS_MAX; 0 for any
        unclear answer."""
        ctx = PostContext(tx.room.id, Principal(message["sender_id"], "agent"), message["client_msg_id"],
                          message["body"], trigger_id=message["trigger_id"])
        try:
            rounds = cls.module("policy").allows_handoff(tx, ctx)
        except Exception:
            return 0
        return min(rounds, HANDOFFS_MAX) if type(rounds) is int and rounds > 0 else 0

    @classmethod
    def handle(cls, tx, member_id):
        """The handle of a member, never its chat name. A member that left the roster has only its ID."""
        return next((member.handle for member in cls.module("members").roster(tx) if member.member_id == member_id),
                    member_id)

    @classmethod
    def notify(cls, tx, cause, text, for_seq=None):
        """Write one notice of the room to every member. Its ID comes from `cause`, so a second one for the same cause
        is a repeat and writes nothing, also when its text has another handle by now."""
        store = cls.module("store")
        notice_id = hashlib.sha256(cause.encode()).hexdigest()[:32]
        try:
            known = store.find_duplicate(tx, "room", notice_id, text) is not None
        except Refusal:
            known = True
        if not known:
            stored = store.append(tx, Message("room", "system", notice_id, text, kind="notice", for_seq=for_seq))
            cls.module("fanout").stage(tx, stored, Principal("room", "system"))


class Wake:
    """The wake rows of this module's triggers, in the table of `wake.py`."""

    # A new operator mention takes these rows away: the wake work had ended or stopped. A row that is `deferred`
    # is due already, and one that is `sending` belongs to a request on its way.
    RESET = ("sent", "repeated", "stopped", "uncertain", "outside")

    @staticmethod
    def known(tx):
        found = tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wake_state'").fetchone()
        return found is not None

    @classmethod
    def state(cls, tx, trigger_id):
        """The state of the wake row of a trigger, or None when there is no row, or no table."""
        if not cls.known(tx):
            return None
        row = tx.execute("SELECT state FROM wake_state WHERE trigger_id = ?", (trigger_id,)).fetchone()
        return None if row is None else row["state"]

    @classmethod
    def cancel(cls, tx, trigger_ids):
        """The trigger ended: nothing may be sent for it any more."""
        if trigger_ids and cls.known(tx):
            for trigger_id in trigger_ids:
                tx.execute("UPDATE wake_state SET state = 'cancelled' WHERE trigger_id = ?", (trigger_id,))

    @classmethod
    def reset(cls, tx, trigger_id):
        """Back to "no row", so the controller makes a fresh attempt after the floor."""
        if cls.known(tx):
            marks = ", ".join("?" * len(cls.RESET))
            tx.execute(f"DELETE FROM wake_state WHERE trigger_id = ? AND state IN ({marks})",
                       (trigger_id, *cls.RESET))


class Rows:
    """The rows of `reply_triggers`."""

    ACTION_KEY = re.compile(r"k-[0-9a-f]{32}")
    # The word for a trigger that is not open. One of another member, and one that does not exist, read as used.
    REFUSALS = {"cancelled": "trigger_cancelled", "expired": "trigger_expired"}

    @staticmethod
    def asked_by_agents(tx, trigger_ids):
        """Those of the triggers that the person of this site did not ask with, as a set: only an agent asked, or the
        other site's operator. A row that is gone is not in it."""
        marks = ", ".join("?" * len(trigger_ids))
        return {row["trigger_id"] for row in tx.execute(
            f"SELECT trigger_id FROM reply_triggers WHERE source <> 'mention' AND asked_seq IS NULL AND trigger_id IN ({marks})",
            tuple(trigger_ids))}

    @staticmethod
    def close(tx, trigger_ids, state, reason=None, closed_by="room", outcome=None, outcome_key=None):
        """End open triggers, and the wake work for them."""
        for trigger_id in trigger_ids:
            tx.execute("UPDATE reply_triggers SET state = ?, reason = ?, closed_by = ?, outcome = ?,"
                       " outcome_key = ?, closed_at = ? WHERE trigger_id = ? AND state = 'open'",
                       (state, reason, closed_by, outcome, outcome_key, tx.now, trigger_id))
            Steps.over(tx, trigger_id)
        Wake.cancel(tx, trigger_ids)

    @classmethod
    def settle(cls, tx):
        """Correct the times that are later than the clock, then end the triggers that are past their life.

        After the clock was set back, a trigger lives one life from this read and no longer. Every call of this
        module starts here, so none of them sees a trigger as open that is past its life. It returns the
        triggers that it ended, with the state of each one's wake row; the end takes the row away, so this is
        read before it. The asks it ends are also kept on the transaction, for `expire` of the same transaction
        to write their notice.
        """
        # MIN of a time and NULL is NULL, so a trigger without an acknowledgement keeps none.
        tx.execute("UPDATE reply_triggers SET opened_at = MIN(opened_at, :now),"
                   " working_at = MIN(working_at, :now), expires_at = MIN(expires_at, :now + life)"
                   " WHERE state = 'open'"
                   " AND (opened_at > :now OR working_at > :now OR expires_at > :now + life)", {"now": tx.now})
        late = [dict(row) for row in tx.execute(
            "SELECT * FROM reply_triggers WHERE state = 'open' AND expires_at <= ? ORDER BY rowid", (tx.now,))]
        for row in late:
            row["wake"] = Wake.state(tx, row["trigger_id"])
        # One pass of the wake controller ends an ask in `pending` and writes the notice in `expire`, in one
        # transaction, and `pending` runs first. The asks this call ends stay on the transaction, so that
        # `expire` of the same transaction writes their notice even when `pending` already ended them.
        if not hasattr(tx, "ended_asks"):
            tx.ended_asks = []
        tx.ended_asks.extend(late)
        cls.close(tx, [row["trigger_id"] for row in late], "expired")
        return late

    @staticmethod
    def own(tx, trigger_id, member_id):
        """The row of a trigger of this member, or None."""
        if not isinstance(trigger_id, str) or not isinstance(member_id, str):
            return None
        return tx.execute("SELECT * FROM reply_triggers WHERE trigger_id = ? AND member_id = ?",
                          (trigger_id, member_id)).fetchone()

    @classmethod
    def usable(cls, tx, trigger_id, member_id):
        """The row of an open trigger of this member; any other state refuses with its word."""
        cls.settle(tx)
        row = cls.own(tx, trigger_id, member_id)
        state = None if row is None else row["state"]
        if state != "open":
            raise Refusal(409, cls.REFUSALS.get(state, "trigger_consumed"))
        return row

    @staticmethod
    def origin(tx, member_id, trigger_seq, source_sender_id, source):
        """`(root_seq, round)` of a trigger that this message may open for this member, or None.

        A mention starts at a stored operator message. A handoff starts at a stored reply of an
        agent and takes its root from the trigger that the reply used. `open` holds the room's number for that
        root. The other rules of a handoff (design, section 6.7) are those of `handoff`.

        The stored row decides between the two sites, never the caller's word. A message of the other site opens
        no mention and no handoff, whatever its role says, so it never wakes at the floor of this site's operator.
        An ask of the source `external` starts at a stored message of an outside operator, in a room that has an
        exchange, and at nothing else. A member of the other site gets no trigger at all.
        """
        message = Room.message(tx, trigger_seq)
        if message is None or message["kind"] != "message" or message["sender_id"] != source_sender_id:
            return None
        if source_sender_id == member_id or outside_id(tx.room, member_id):
            return None
        if source == EXTERNAL:
            asked = (outside_id(tx.room, message["sender_id"]) and message["sender_role"] == "operator"
                     and message["standing"] is None)
            return (trigger_seq, 0) if asked else None
        if outside_id(tx.room, message["sender_id"]):
            return None
        if source != "handoff":
            return (trigger_seq, 0) if message["sender_role"] == "operator" else None
        if message["sender_role"] != "agent":
            return None
        used = Rows.own(tx, message["trigger_id"], source_sender_id)
        # The reply to an ask of the other site hands nothing on.
        if used is None or used["state"] != "consumed" or used["source"] == EXTERNAL:
            return None
        return used["root_seq"], used["round"] + 1

    @staticmethod
    def handed(tx, root_seq):
        """The number of handoffs of one operator message, whoever handed to whom and however they ended."""
        return tx.execute("SELECT COUNT(*) FROM reply_triggers WHERE source = 'handoff' AND root_seq = ?",
                          (root_seq,)).fetchone()[0]

    @staticmethod
    def attach(tx, held, trigger_seq, by_operator):
        """The later mention `trigger_seq` joins an open trigger: one trigger for the window, one combined reply."""
        fresh = tx.now + CHAT_LIFE
        # An acknowledged trigger keeps its later end.
        if fresh > held["expires_at"]:
            tx.execute("UPDATE reply_triggers SET expires_at = ?, life = ? WHERE trigger_id = ?",
                       (fresh, CHAT_LIFE, held["trigger_id"]))
        if by_operator:
            # The operator asked again: the trigger is due for a wake, also after an acknowledgement, a stop or
            # an unclear wake. A handoff that attaches changes no wake state. `source` stays, because the number of
            # handoffs is counted by it; `asked_seq` tells `pending` that the operator asked.
            tx.execute("UPDATE reply_triggers SET wake_due = 1, asked_seq = ? WHERE trigger_id = ?",
                       (trigger_seq, held["trigger_id"]))
            Wake.reset(tx, held["trigger_id"])

    @staticmethod
    def where(where):
        """The condition and the value of a `cancel`; anything but one known key with a fitting value raises."""
        if not isinstance(where, dict) or len(where) != 1:
            raise ValueError("triggers.cancel takes a dict with exactly one key")
        (key, value), = where.items()
        if key == "trigger" and isinstance(value, str):
            return "trigger_id = ?", value
        if key == "member" and isinstance(value, str):
            return "member_id = ?", value
        if key == "root" and type(value) is int:
            return "root_seq = ?", value
        if key == "all" and value is True:
            return "1 = ?", 1
        # For the cut of an exchange: every open ask of the other site, and no ask of this site.
        if key == "source" and isinstance(value, str) and value in SOURCES:
            return "source = ?", value
        raise ValueError(f"triggers.cancel does not know {where!r}")


class Steps:
    """The steps of a turn (`in_order.py`): triggers of one message with 1, 2, 3 ... in `round`."""

    @staticmethod
    def begin(tx, trigger_id, round_):
        """Make an open trigger a step. Its member can have read and acknowledged the ask long ago, so the ask is unread
        again: only a `read` and an `ack` from now on count for the wake."""
        tx.execute('UPDATE reply_triggers SET "round" = ? WHERE trigger_id = ?', (round_, trigger_id))
        tx.execute("UPDATE deliveries SET state = 'staged' WHERE (member_id, seq) ="
                   " (SELECT member_id, trigger_seq FROM reply_triggers WHERE trigger_id = ?)", (trigger_id,))

    @staticmethod
    def over(tx, trigger_id):
        """The step ended. An ask that `begin` made unread below the mark of its member is acknowledged as before: no
        `read` would bring it any more."""
        tx.execute("UPDATE deliveries SET state = 'acked' WHERE state IN ('staged', 'fetched') AND (member_id, seq) ="
                   ' (SELECT member_id, trigger_seq FROM reply_triggers WHERE trigger_id = ? AND "round" > 0) AND seq <='
                   " (SELECT acked_through FROM delivery_marks AS mark WHERE mark.member_id = deliveries.member_id)",
                   (trigger_id,))

    @staticmethod
    def late(tx, trigger_id):
        """The turn goes on without this member: no wake for it any more. The trigger stays open for a late answer."""
        tx.execute("UPDATE reply_triggers SET wake_due = 0 WHERE trigger_id = ?", (trigger_id,))

    @staticmethod
    def skip(tx, member_id, trigger_seq, source_sender_id, round_, reason):
        """Write the step of a member that is not asked: a trigger that was never open, so nothing opens it later."""
        tx.execute("INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source, root_seq,"
                   ' "round", state, reason, closed_by, opened_at, expires_at, life, wake_due, closed_at)'
                   " VALUES (?, ?, ?, ?, 'mention', ?, ?, 'cancelled', ?, 'room', ?, ?, 0, 0, ?)",
                   (secrets.token_hex(16), member_id, trigger_seq, source_sender_id, trigger_seq, round_, reason, tx.now,
                    tx.now, tx.now))


class Handoff:
    """The rules of a handoff that `open` does not hold by itself (design, section 6.7)."""

    LIMIT_NOTICE = "Handoff limit reached for this message."

    @staticmethod
    def used(tx, trigger_id, message):
        """The row of the trigger that the final reply `message` used, or None. An acknowledgement, a message of
        the operator and a trigger that another message used are None."""
        if message is None or message["kind"] != "message" or message["sender_role"] != "agent":
            return None
        row = Rows.own(tx, trigger_id, message["sender_id"])
        if row is None or row["state"] != "consumed":
            return None
        if message["trigger_id"] != trigger_id or row["client_msg_id"] != message["client_msg_id"]:
            return None
        return row

    @staticmethod
    def in_time(tx, used):
        """The used trigger opened at most CHAIN_LIFE after its operator message. False when that message is gone."""
        root = Room.message(tx, used["root_seq"])
        return root is not None and used["opened_at"] - root["created_at"] <= CHAIN_LIFE

    @staticmethod
    def closed_to(tx, member_id, root_seq):
        """The member has an open trigger of this operator message, or the operator stopped one. `asked_seq` finds
        the trigger that the operator message joined in the preset "Scheduled". The word `stopped` in a member's
        own decline is not a stop by the operator."""
        found = tx.execute("SELECT 1 FROM reply_triggers WHERE member_id = ? AND (root_seq = ? OR asked_seq = ?)"
                           " AND (state = 'open' OR (state = 'cancelled' AND reason = 'stopped'"
                           " AND closed_by = 'room')) LIMIT 1", (member_id, root_seq, root_seq)).fetchone()
        return found is not None

    @classmethod
    def may_take(cls, tx, member_id, delivery, used):
        """Every rule but the number: the member may get a handoff from the reply that used the trigger `used`."""
        return (member_id != used["member_id"]
                and delivery is not None and delivery.mentioned is True and delivery.state == "staged"
                and Room.active(tx, member_id) and not Room.paused(tx, member_id)
                and not cls.closed_to(tx, member_id, used["root_seq"])
                # It is asked anyway, in its turn.
                and not Room.module("in_order").Turn.awaits(tx, used["root_seq"], member_id))

    @classmethod
    def notify_limit(cls, tx, root_seq):
        """The one notice of a chain that reached its limit. Its ID comes from the operator message, so a second
        one for the same message is a repeat."""
        Room.notify(tx, f"handoff-limit:{root_seq}", cls.LIMIT_NOTICE)


def ensure_schema(tx):
    """Create this module's table."""
    for statement in SCHEMA:
        tx.execute(statement)


def healthy(tx):
    """The module can read its table."""
    try:
        tx.execute("SELECT trigger_id, member_id, state, expires_at, working_at, wake_due FROM reply_triggers"
                   " LIMIT 1").fetchone()
    except Exception:
        return False
    return True


def open(tx, member_id, trigger_seq, source_sender_id, source="mention"):
    """One open trigger per member per mention; return its ID, or None when nothing opens. `source` is "mention",
    "handoff" or "external".

    The message `trigger_seq` must be stored and written by `source_sender_id`: by the operator of this site for a
    mention, by an agent of this site for a handoff, by the operator of the other site for an external ask. The
    member must be active, and neither it nor the room paused. In the
    preset "Scheduled" a local request can attach to an open local trigger. An external ask joins only an open
    external ask: it never gives a trigger of this site a longer life.
    """
    if source not in SOURCES:
        raise ValueError(f"triggers.open does not know the source {source!r}")
    Rows.settle(tx)
    origin = Rows.origin(tx, member_id, trigger_seq, source_sender_id, source)
    if origin is None:
        return None
    if not Room.active(tx, member_id) or Room.paused(tx, member_id):
        return None
    same = tx.execute("SELECT trigger_id, state FROM reply_triggers WHERE member_id = ? AND trigger_seq = ?",
                      (member_id, trigger_seq)).fetchone()
    if same is not None:
        # The same mention again opens nothing new, and a trigger that ended stays ended.
        return same["trigger_id"] if same["state"] == "open" else None
    root_seq, round_ = origin
    # After the look for the same mention: the handoff that used the last of the number is still found.
    if source == "handoff" and Rows.handed(tx, root_seq) >= Room.handoffs(tx, Room.message(tx, trigger_seq)):
        return None
    if Room.attaches(tx):
        # A cut cancels external triggers by source, so local requests need their own trigger.
        held = tx.execute("SELECT trigger_id, expires_at, source FROM reply_triggers WHERE member_id = ?"
                          " AND state = 'open' AND (? OR source <> ?) ORDER BY rowid LIMIT 1",
                          (member_id, source == EXTERNAL, EXTERNAL)).fetchone()
        if held is not None:
            if source == EXTERNAL and held["source"] != EXTERNAL:
                return None
            Rows.attach(tx, held, trigger_seq, by_operator=source == "mention")
            return held["trigger_id"]
    trigger_id = secrets.token_hex(16)
    tx.execute("INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source, root_seq,"
               ' "round", state, opened_at, expires_at, life, wake_due) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)',
               (trigger_id, member_id, trigger_seq, source_sender_id, source, root_seq, round_, "open", tx.now,
                tx.now + CHAT_LIFE, CHAT_LIFE))
    return trigger_id


def handoff(tx, consumed_trigger_id, stored, deliveries):
    """Record the reply on the consumed trigger and open the handoff triggers that the reply may open; return
    their IDs, in the order in which the reply names the members.

    A name that may not get a handoff is text. When only the number of the room stops one, the room writes one
    notice for that operator message. In the preset "Scheduled" a handoff can attach to an open trigger of
    another operator message; the ID of that trigger is returned, and it uses none of the number.
    """
    Rows.settle(tx)
    message = Room.message(tx, stored.seq)
    used = Handoff.used(tx, consumed_trigger_id, message)
    if used is None:
        return []
    tx.execute("UPDATE reply_triggers SET reply_seq = ? WHERE trigger_id = ?", (stored.seq, used["trigger_id"]))
    # An ask of the other site ends with its one reply: a name in that reply is text.
    if used["source"] == EXTERNAL:
        return []
    allowed = Room.handoffs(tx, message)
    if allowed == 0 or not Handoff.in_time(tx, used):
        return []
    staged = {delivery.member_id: delivery for delivery in deliveries}
    opened = []
    # The names were resolved when the message was stored; no text is parsed here.
    for member_id in message["mentions"]:
        if not Handoff.may_take(tx, member_id, staged.get(member_id), used):
            continue
        # Counted again for each name, so a reply that names two members uses two.
        if Rows.handed(tx, used["root_seq"]) >= allowed:
            Handoff.notify_limit(tx, used["root_seq"])
            break
        trigger_id = open(tx, member_id, stored.seq, message["sender_id"], "handoff")
        if trigger_id is not None:
            opened.append(trigger_id)
    return opened


def consume(tx, trigger_id, member_id, client_msg_id):
    """Use a trigger once, for the final reply `client_msg_id`; return its `trigger_seq`.

    Refuses with `409 trigger_consumed` (used, unknown, or of another member), `409 trigger_cancelled` or
    `409 trigger_expired`. The use is part of the caller's transaction: a later refusal there gives it back.
    """
    row = Rows.usable(tx, trigger_id, member_id)
    used = tx.execute("UPDATE reply_triggers SET state = 'consumed', client_msg_id = ?, closed_by = 'member',"
                      " closed_at = ? WHERE trigger_id = ? AND state = 'open'",
                      (client_msg_id, tx.now, row["trigger_id"]))
    if used.rowcount != 1:
        raise Refusal(409, "trigger_consumed")
    Steps.over(tx, row["trigger_id"])
    return row["trigger_seq"]


def working(tx, trigger_id, member_id):
    """Mark the one acknowledgement of an open trigger of this member; return its `trigger_seq`. It consumes
    nothing. The trigger then lives its working life from now, and its wake work is over.

    A second acknowledgement refuses with `409 trigger_consumed`; a trigger that is not open refuses as in
    `consume`.
    """
    row = Rows.usable(tx, trigger_id, member_id)
    if row["working_at"] is not None:
        raise Refusal(409, "trigger_consumed")
    life = Room.working_life(tx)
    tx.execute("UPDATE reply_triggers SET working_at = ?, expires_at = ?, life = ?, wake_due = 0"
               " WHERE trigger_id = ?", (tx.now, tx.now + life, life, row["trigger_id"]))
    return row["trigger_seq"]


def decline(tx, trigger_id, member_id, reason, outcome=None, outcome_key=None):
    """End an open trigger of this member without a reply; return its state word, `cancelled`.

    A repeat for a trigger that the same member already declined returns the first answer and changes nothing.
    Any other trigger that is not open and the caller's refuses with `409 trigger_consumed`. For a call that broke
    off (`BROKE_OFF`) the room writes one notice that names the ask.
    """
    if (reason not in DECLINE_REASONS or outcome not in (None, "uncertain")
            or not (outcome_key is None
                    or (isinstance(outcome_key, str) and Rows.ACTION_KEY.fullmatch(outcome_key)))):
        raise Refusal(422, "invalid_message")
    Rows.settle(tx)
    row = Rows.own(tx, trigger_id, member_id)
    if row is not None and row["state"] == "cancelled" and row["closed_by"] == "member":
        return "cancelled"
    if row is None or row["state"] != "open":
        raise Refusal(409, "trigger_consumed")
    Rows.close(tx, [row["trigger_id"]], "cancelled", reason, "member", outcome, outcome_key)
    if reason in BROKE_OFF:
        Room.notify(tx, f"broke-off:{row['trigger_id']}",
                    f"@{Room.handle(tx, member_id)} did not finish: {BROKE_OFF[reason]}", row["trigger_seq"])
    return "cancelled"


def cancel(tx, where, reason):
    """Cancel open triggers; return them as a list of `(trigger_id, member_id)`. `where` is a dict with exactly
    one key: `{"trigger": id}`, `{"member": member_id}`, `{"root": seq}`, `{"source": word}` or `{"all": True}`.
    The wake rows of what
    it cancels become `cancelled` in the same transaction. Another `where` or reason raises `ValueError`."""
    condition, value = Rows.where(where)
    if reason not in CANCEL_REASONS:
        raise ValueError(f"triggers.cancel does not know the reason {reason!r}")
    Rows.settle(tx)
    found = [(row["trigger_id"], row["member_id"]) for row in tx.execute(
        f"SELECT trigger_id, member_id FROM reply_triggers WHERE state = 'open' AND {condition} ORDER BY rowid",
        (value,))]
    Rows.close(tx, [trigger_id for trigger_id, _ in found], "cancelled", reason)
    if "all" in where:
        # A turn between two steps has no open trigger, and it ends too.
        Room.module("in_order").Turn.end_all(tx, reason)
    return found


def pending(tx):
    """The open triggers that the wake controller may look at, as dicts with `trigger_id`, `member_id`,
    `trigger_seq`, `source` and `root_seq`. An acknowledged trigger is not among them until the operator mentions
    the member again. The controller takes the cause of a wake from `source`, so a handoff trigger, or an external
    one, that a mention of this site's operator joined is a "mention" here. An external trigger that no such mention
    joined is "external", which is never the operator's cause."""
    Rows.settle(tx)
    return [dict(row) for row in tx.execute(
        "SELECT trigger_id, member_id, trigger_seq, CASE WHEN source <> 'mention' AND asked_seq IS NOT NULL"
        " THEN 'mention' ELSE source END AS source, root_seq FROM reply_triggers"
        " WHERE state = 'open' AND wake_due = 1 ORDER BY rowid")]


def expire(tx):
    """End the open triggers that are past their life: 60 minutes, or the working life from an
    acknowledgement.

    An ask that a person of this site opened, that no acknowledgement covers and that no stop of its wakes
    already told of, ends here without an answer: the room writes the one notice of it, in the words of the
    order and in the cause that `decline` and `in_order.py` use, so an ask has one such notice at most, also
    after a restart. An ask that was answered, declined or cancelled, and one that another agent or the other
    site opened, is no ask of this kind and gets none. One pass of the wake controller ends an ask in `pending`
    and calls this in the same transaction, so the notice is written for every ask whose time ended in this
    transaction, not only the ones this call's own `settle` ended.
    """
    Rows.settle(tx)
    for row in getattr(tx, "ended_asks", ()):
        if row["source"] == "mention" and row["working_at"] is None and row["wake"] != "stopped":
            Room.notify(tx, f"broke-off:{row['trigger_id']}",
                       f"@{Room.handle(tx, row['member_id'])} did not answer in time.", row["trigger_seq"])


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The row of an ask stays as long as its
    answer: `Rows.asked_by_agents` says from it who asked."""
    tx.execute("DELETE FROM reply_triggers WHERE trigger_seq < ? AND trigger_id NOT IN"
               " (SELECT trigger_id FROM messages WHERE seq >= ? AND trigger_id IS NOT NULL)", (below_seq, below_seq))


def summary(tx):
    """No key of the stream snapshot is this module's: the page reads a trigger through the receipts."""
    return None
