"""One delivery row per member per message, the member feed, `ack` and the receipt summary.

The rules are those of the room design: section 6.1 (the rows and `ack`), section 4.2 (a feed item and the read
cursor) and section 6.4 (the chip words). The helpers are methods, because every function of a room module is part
of its interface.

The receipts join tables of other modules, for which section 4.7 has no call. This file only reads them, and a table
that its module does not create yet counts as empty. It needs these columns:

- `reply_triggers`: `trigger_id`, `member_id`, `trigger_seq`, `source`, `state`, `reason`, `working_at`, `outcome`
  (what a decline said);
- `wake_state`: `trigger_id`, `state`, `reason`, `earliest` (a time);
- `image_reads`: `image_id`, `member_id`.

The reply to a trigger is found by the `trigger_id` of the stored message, so no trigger column has to name it.
"""

import json

from . import images, members, mentions, mutes, store, triggers
from .pipeline import Delivery


BUILT = True

# One `read` answer: at most this many `items`, and this many bytes of JSON for `triggers` and `items` together.
MAX_ITEMS = 50
MAX_BYTES = 256 * 1024

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS deliveries (
        seq INTEGER NOT NULL,
        member_id TEXT NOT NULL,
        state TEXT NOT NULL,
        offline INTEGER NOT NULL,
        mentioned INTEGER NOT NULL,
        PRIMARY KEY (member_id, seq))""",
    "CREATE INDEX IF NOT EXISTS deliveries_by_seq ON deliveries (seq)",
    # A mark of its own: the rows it came from are pruned, and the mark must never move back.
    """CREATE TABLE IF NOT EXISTS delivery_marks (
        member_id TEXT PRIMARY KEY,
        acked_through INTEGER NOT NULL)""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('fanout', 1)",
)


class Tables:
    """Reads of the tables that other modules own."""

    @staticmethod
    def rows(tx, table, sql, params=()):
        """The rows of a query that needs `table`; none while the owner of the table is a stub."""
        known = tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        return tx.execute(sql, params).fetchall() if known else []

    @staticmethod
    def stored_image(record):
        """The record of an image that is still there, or None."""
        if not record or record.get("removed") or record.get("removed_at") is not None:
            return None
        return record


class Cursor:
    """What a member acknowledged and what is left."""

    @staticmethod
    def acked_through(tx, member_id):
        row = tx.execute("SELECT acked_through FROM delivery_marks WHERE member_id = ?", (member_id,)).fetchone()
        return 0 if row is None else row["acked_through"]

    @classmethod
    def state(cls, tx, member_id):
        unread = tx.execute("SELECT COUNT(*) FROM deliveries WHERE member_id = ? AND state IN ('staged', 'fetched')",
                            (member_id,)).fetchone()[0]
        return {"acked_through": cls.acked_through(tx, member_id), "unread": unread}


class Page:
    """The items of one `read` answer, inside one size limit."""

    def __init__(self, tx, asks, seqs):
        self.tx = tx
        self.asks = asks  # seq -> the open trigger of this member
        self.images = images.describe(tx, seqs) if seqs else {}
        self.handles = {member.member_id: member.handle for member in members.roster(tx)}
        self.size = len("[][]")
        self.sent = []
        self.full = False

    def item(self, row):
        """One delivery row as a feed item. It holds nothing about another member's delivery."""
        message = store.get(self.tx, row["seq"])
        role = "notice" if message["kind"] == "notice" else message["sender_role"]
        sender = message["sender_id"]
        item = {"seq": message["seq"], "msg_id": message["msg_id"],
                # The handle, never the chat name. A member that left the roster has only its ID.
                "from": self.handles.get(sender, sender) if role == "agent" else sender, "role": role}
        if role == "operator":
            item["standing"] = message["standing"]
        item.update(time=message["created_at"], body=message["body"], mentions_you=bool(row["mentioned"]))
        if message["kind"] == "working":
            item.update(kind="working", for_seq=message["for_seq"])
        ask = self.asks.get(message["seq"])
        if ask is not None:
            item.update(trigger=ask["trigger_id"], ask=ask["source"])
        image = Tables.stored_image(self.images.get(message["seq"]))
        if image is not None:
            item["image"] = {key: image[key] for key in ("type", "bytes", "width", "height", "sha256")}
        if message["ref_kind"] is not None:
            item["ref"] = {"kind": message["ref_kind"], "id": message["ref_id"]}
        if message["outcome"] is not None:
            item["outcome"] = {"state": message["outcome"], "key": message["outcome_key"]}
        return item

    def take(self, rows):
        """The items of these rows until the answer is full. The first row of an answer always fits. After the
        first one that does not, nothing more is taken, so the answer never skips a row in silence."""
        taken = []
        for row in rows:
            if self.full:
                break
            item = self.item(row)
            size = len(json.dumps(item)) + len(", ")
            if self.sent and self.size + size > MAX_BYTES:
                self.full = True
                break
            self.size += size
            self.sent.append(row["seq"])
            taken.append(item)
        return taken


class Receipt:
    """The chip word of one message and one member (design, section 6.4)."""

    DECLINED = ("declined", "failed", "timeout", "stopped")
    # The words that the page knows after "Waiting". An unknown screen is shown as busy (section 4.4); any other
    # reason of a wake has no word, and the record then holds only the time.
    REASONS = {"busy": "busy", "unknown": "busy", "reply_limit": "reply_limit", "floor": "floor",
               "window": "window", "off": "off"}

    def __init__(self, tx, since_seq):
        self.triggers = {(row["trigger_seq"], row["member_id"]): row for row in Tables.rows(
            tx, "reply_triggers", "SELECT trigger_id, member_id, trigger_seq, state, reason, working_at, outcome"
            " FROM reply_triggers WHERE trigger_seq >= ?", (since_seq,))}
        self.wakes = {row["trigger_id"]: row for row in Tables.rows(
            tx, "wake_state", "SELECT trigger_id, state, reason, earliest FROM wake_state")}
        # A reply and an acknowledgement always have a higher number than the message they answer.
        self.replies = {row["trigger_id"]: row for row in tx.execute(
            "SELECT trigger_id, seq, outcome FROM messages"
            " WHERE seq >= ? AND kind = 'message' AND trigger_id IS NOT NULL", (since_seq,))}
        self.lines = {(row["for_seq"], row["sender_id"]): row["seq"] for row in tx.execute(
            "SELECT for_seq, sender_id, seq FROM messages WHERE seq >= ? AND kind = 'working'", (since_seq,))}

    def word(self, row):
        """The first row of the table that fits, as the fields that differ from null. What the member did stands
        before what the room tried."""
        trigger = self.triggers.get((row["seq"], row["member_id"]))
        state, wake = None, None
        if trigger is not None:
            state, wake = trigger["state"], self.wakes.get(trigger["trigger_id"])
        woken = None if wake is None else wake["state"]
        if row["state"] == "suppressed":
            return {"word": "muted"}
        if state == "consumed":
            reply = self.replies.get(trigger["trigger_id"])
            return {"word": "replied"} if reply is None else {
                "word": "replied", "reply_seq": reply["seq"], "outcome": reply["outcome"]}
        if state == "cancelled" and trigger["reason"] in self.DECLINED:
            return {"word": trigger["reason"], "outcome": trigger["outcome"]}
        if state in ("open", "expired") and trigger["working_at"] is not None:
            # "No final reply" has no word of its own in section 4.7. It is a `no_response` with a `reply_seq`,
            # the acknowledgement; a plain "No response" never has one.
            return {"word": "working" if state == "open" else "no_response",
                    "reply_seq": self.lines.get((row["seq"], row["member_id"]))}
        if row["state"] == "acked":
            return {"word": "read"}
        if row["state"] == "fetched":
            return {"word": "delivered"}
        if woken == "stopped" or state == "expired":
            return {"word": "no_response"}
        if woken == "uncertain":
            return {"word": "not_confirmed"}
        if woken in ("sent", "repeated"):
            return {"word": "woken"}
        if row["offline"]:
            return {"word": "offline"}
        if woken == "outside":
            return {"word": "left_to_mailbox"}
        if woken == "deferred":
            return {"word": "waiting", "reason": self.REASONS.get(wake["reason"]), "earliest": wake["earliest"]}
        return {"word": "waiting"}

    def record(self, row, image):
        return {"word": None, "reason": None, "earliest": None, "reply_seq": None, "outcome": None,
                **self.word(row), "image": image}


def ensure_schema(tx):
    """Create this module's tables."""
    for statement in SCHEMA:
        tx.execute(statement)


def stage(tx, stored, sender):
    """Write one row for every other agent member of the roster; return them as a list of `Delivery`.

    An offline member gets its row too. A mention by the operator opens a trigger for a member that is active and
    not muted. `@everyone` of the operator mentions every member, as a message that names each of them; from an
    agent it is text. Whether the room or the member is paused is for `triggers.open` to check; this module has no
    call that tells it.
    """
    message = store.get(tx, stored.seq)
    asks = sender.role == "operator" and message["kind"] == "message"
    # In a direct room every message of the operator is for the one member.
    everyone = asks and (tx.room.form == "direct" or mentions.whole_room(message["body"]) is True)
    deliveries = []
    for member in members.roster(tx):
        member_id = member.member_id
        if member_id == sender.member_id:
            continue
        # An unclear answer hides the message and keeps the member asleep, as in the pipeline.
        state = "staged" if mutes.hides(tx, member_id, message) is False else "suppressed"
        offline = members.active(tx, member_id) is not True
        mentioned = everyone or member_id in message["mentions"]
        tx.execute("INSERT INTO deliveries (seq, member_id, state, offline, mentioned) VALUES (?, ?, ?, ?, ?)",
                   (stored.seq, member_id, state, int(offline), int(mentioned)))
        deliveries.append(Delivery(member_id, state, offline, mentioned))
        if asks and mentioned and state == "staged" and not offline:
            triggers.open(tx, member_id, stored.seq, sender.member_id)
    return deliveries


def feed(tx, member_id, after_seq, limit):
    """The part of a `read` answer that this module knows: a dict with `acked_through`, `unread`, `items`,
    `triggers` and `more`.

    `after_seq` None means after the member's acknowledgement, so an item comes again until it is acknowledged.
    `triggers` holds the messages with an open trigger, wherever they lie; such a message is not in `items` too.
    """
    limit = max(1, min(limit, MAX_ITEMS))
    after = Cursor.acked_through(tx, member_id) if after_seq is None else after_seq
    # From the table and not from `triggers.pending`: that call is for the wake controller, whose work ends at an
    # acknowledgement, while the member may still reply.
    asks = {row["trigger_seq"]: row for row in Tables.rows(
        tx, "reply_triggers", "SELECT trigger_id, trigger_seq, source FROM reply_triggers"
        " WHERE member_id = ? AND state = 'open'", (member_id,))}
    visible = "SELECT seq, mentioned FROM deliveries WHERE member_id = ? AND state <> 'suppressed' AND "
    asked = [row for seq in sorted(asks) for row in tx.execute(visible + "seq = ?", (member_id, seq))]
    # One more than the page, to see whether rows follow; the messages with a trigger do not count.
    rows = [row for row in tx.execute(visible + "seq > ? ORDER BY seq LIMIT ?",
                                      (member_id, after, limit + 1 + len(asks))) if row["seq"] not in asks]
    follows, rows = len(rows) > limit, rows[:limit]

    page = Page(tx, asks, [row["seq"] for row in asked + rows])
    asked, items = page.take(asked), page.take(rows)
    for seq in page.sent:
        tx.execute("UPDATE deliveries SET state = 'fetched' WHERE member_id = ? AND seq = ? AND state = 'staged'",
                   (member_id, seq))
    # The member reads, so none of its messages waits for its return any more.
    tx.execute("UPDATE deliveries SET offline = 0 WHERE member_id = ? AND offline = 1", (member_id,))
    return {**Cursor.state(tx, member_id), "items": items, "triggers": asked, "more": follows or page.full}


def ack(tx, member_id, through_seq):
    """Move the member's acknowledgement forward, at most to the end of the unbroken run of fetched rows; return
    `acked_through` and `unread`. A row that was never fetched stops the run; a hidden or pruned one does not."""
    mark = Cursor.acked_through(tx, member_id)
    reach = tx.execute(
        "SELECT MAX(seq) FROM deliveries WHERE member_id = :member AND state = 'fetched' AND seq > :mark"
        " AND seq <= :through AND NOT EXISTS (SELECT 1 FROM deliveries AS missed WHERE missed.member_id = :member"
        " AND missed.state = 'staged' AND missed.seq > :mark AND missed.seq < deliveries.seq)",
        {"member": member_id, "mark": mark, "through": through_seq}).fetchone()[0]
    if reach is not None:
        tx.execute("UPDATE deliveries SET state = 'acked' WHERE member_id = ? AND state = 'fetched' AND seq <= ?",
                   (member_id, reach))
        tx.execute("INSERT OR REPLACE INTO delivery_marks (member_id, acked_through) VALUES (?, ?)",
                   (member_id, reach))
    return Cursor.state(tx, member_id)


def receipts(tx, since_seq):
    """The chip records from message `since_seq` on, that one included: `msg_id` -> member ID -> record.

    Every operator message has one record for each member that has a row. An agent's message has one only for a
    member that it handed off to: that is where "Left to the mailbox" shows.
    """
    rows = tx.execute(
        "SELECT d.seq, d.member_id, d.state, d.offline, m.msg_id, m.sender_role FROM deliveries AS d"
        " JOIN messages AS m ON m.seq = d.seq WHERE d.seq >= ? AND m.kind = 'message' ORDER BY d.seq, d.rowid",
        (since_seq,)).fetchall()
    receipt = Receipt(tx, since_seq)
    seqs = sorted({row["seq"] for row in rows})
    described = images.describe(tx, seqs) if seqs else {}
    taken = {(row["image_id"], row["member_id"]) for row in Tables.rows(
        tx, "image_reads", "SELECT image_id, member_id FROM image_reads")} if described else set()
    found = {}
    for row in rows:
        if row["sender_role"] != "operator" and (row["seq"], row["member_id"]) not in receipt.triggers:
            continue
        image = Tables.stored_image(described.get(row["seq"]))
        if image is not None:
            image = "fetched" if (image["image_id"], row["member_id"]) in taken else "not_fetched"
        found.setdefault(row["msg_id"], {})[row["member_id"]] = receipt.record(row, image)
    return found


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The marks stay."""
    tx.execute("DELETE FROM deliveries WHERE seq < ?", (below_seq,))


def summary(tx):
    """The key `receipts` of the stream snapshot, for the messages that the snapshot holds."""
    messages = store.latest(tx, store.SNAPSHOT_MESSAGES)
    return {"receipts": receipts(tx, messages[0]["seq"]) if messages else {}}
