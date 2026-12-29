"""One delivery row per member per message, the member feed and `ack`.

The rules are those of the room design: section 6.1 (the rows and `ack`) and section 4.2 (a feed item and the read
cursor). The helpers are methods, because every function of a room module is part of its interface.

The feed reads `reply_triggers` (`trigger_id`, `member_id`, `trigger_seq`, `source`, `asked_seq`, `state`), for which
section 4.7 has no call. This file only reads it, and it counts as empty while its module does not create it.
"""

import json
from collections.abc import Mapping

from ..exchange import records as exchange_records
from ..site_config import OPERATOR_ID
from . import images, in_order, members, mentions, mutes, policy, store, triggers
from .pipeline import Delivery, outside_id


# One `read` answer: at most this many `items`, and this many bytes of JSON for `triggers` and `items` together.
MAX_ITEMS = 50
MAX_BYTES = 256 * 1024
# The notes under them: the newest ones, each cut at so many characters.
MAX_NOTES, MAX_NOTE = 10, 200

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


class Origin:
    """The site of the sender of a feed item, in a room with an exchange (exchange design, section 3.8).

    Each answer comes from what the room stored when the message came in, from the room's configuration or from
    the pairing. None comes from the text of a message. A local room has no `exchange` block, and its items gain
    nothing.
    """

    def __init__(self, tx):
        self.tx = tx
        self.block = getattr(tx.room, "exchange", None)
        self.partner = False  # the pairing is not read yet
        self.outside = {}  # pair -> member ID -> the confirmed handle of an outside member

    def setting(self, name):
        """One text of the room's `exchange` block, or None."""
        block = self.block
        value = block.get(name) if isinstance(block, Mapping) else getattr(block, name, None)
        return value if isinstance(value, str) and value else None

    def fields(self, message):
        """What the item of this message gains. For a sender of this site: `sender_site`, this site's slug. For a
        sender of the other site: `sender_site`, the partner's slug as the inbox stamped it from the pairing
        (None when no stamp is stored), `site_label`, and `handle` for a confirmed agent. `site_label` is on
        every item of an outside sender and on no other, so it is what marks the item as external."""
        if self.block is None or message["kind"] == "notice":
            return {}
        if not outside_id(self.tx.room, message["sender_id"]):
            slug = self.setting("site_slug")
            return {"sender_site": slug} if slug else {}
        stamp = Tables.rows(self.tx, "exchange_seen", "SELECT pair, sender_site FROM exchange_seen WHERE seq = ?",
                            (message["seq"],))
        pair, slug = (stamp[0]["pair"], stamp[0]["sender_site"]) if stamp else (None, None)
        slug = slug if isinstance(slug, str) and slug else None
        gained = {"sender_site": slug, "site_label": self.label(pair, slug)}
        handle = self.handle(pair, message["sender_id"])
        return {**gained, "handle": handle} if handle else gained

    def label(self, pair, slug):
        """The partner's label for a message of this pairing. Without it the slug stands in, so the item of an
        outside sender always has its `site_label`."""
        partner = self.pairing()
        if partner and slug and (partner["pair"], partner["partner_slug"]) == (pair, slug):
            return partner["partner_label"]
        return slug or ""

    def pairing(self):
        """The pair, the slug and the label of the partner as the key file holds them now, or None while it
        cannot be read. It is read once for a page, under the pairing lock inside the room's transaction: the
        room writer first, as `exchange/keys.py` asks. Nothing else of the file is kept."""
        if self.partner is False:
            self.partner = None
            path, slug, operator = map(self.setting, ("pair_file", "site_slug", "operator_name"))
            if path and slug and operator:
                from ..exchange import keys
                try:
                    record = keys.Keys(path, self.tx.room.id, slug, operator).record()
                except (OSError, ValueError):
                    # The label is for display. The item stays external without it.
                    record = None
                if record:
                    self.partner = {field: record[field] for field in ("pair", "partner_slug", "partner_label")}
        return self.partner

    def handle(self, pair, member_id):
        """The handle of an outside agent that is confirmed here at its present revision, or None. A proposed new
        handle is not shown before this site's owner confirmed it."""
        if pair not in self.outside:
            found = {}
            # No table: the room runs on stand-ins of the family, and no handle is known.
            if pair and Tables.rows(self.tx, "exchange_members",
                                    "SELECT 1 FROM sqlite_master WHERE name = 'exchange_members'"):
                from ..exchange import roster
                confirmed = exchange_records.MEMBER_STATES[1]
                # Through `Roster.members` and never from the table: only it knows who is confirmed.
                found = {row["member_id"]: row["handle"] for row in roster.Roster(self.tx, pair).members()
                         if row["site"] == exchange_records.MEMBER_SITES[1] and row["state"] == confirmed
                         and row["confirmed_rev"] == row["rev"] and row["handle"]}
            self.outside[pair] = found
        return self.outside[pair].get(member_id)


class Page:
    """The items of one `read` answer, inside one size limit."""

    def __init__(self, tx, asks, seqs):
        self.tx = tx
        self.asks = asks  # seq -> the open trigger of this member
        self.images = images.describe(tx, seqs) if seqs else {}
        self.handles = {member.member_id: member.handle for member in members.roster(tx)}
        self.origin = Origin(tx)
        self.size = len("[][]")
        self.sent = []
        self.full = False

    def item(self, row):
        """One delivery row as a feed item. It holds nothing about another member's delivery."""
        message = store.get(self.tx, row["seq"])
        role = "notice" if message["kind"] == "notice" else message["sender_role"]
        sender = message["sender_id"]
        origin = self.origin.fields(message)
        handle = origin.pop("handle", None)
        if "site_label" in origin:
            # A sender of the other site is never "operator" here: that name is this site's person alone. An
            # outside operator keeps its stored ID, and an outside agent has its confirmed handle.
            if role == "agent":
                sender = self.handles.get(sender) or handle or sender
        elif message["sender_role"] == "operator":
            # A person is always "operator" to an agent, whatever ID is stored.
            sender = OPERATOR_ID
        elif role == "agent":
            # The handle, never the chat name. A member that left the roster has only its ID.
            sender = self.handles.get(sender, sender)
        item = {"seq": message["seq"], "msg_id": message["msg_id"], "from": sender, "role": role}
        if role == "operator":
            item["standing"] = message["standing"]
        item.update(origin)
        item.update(time=message["created_at"], body=message["body"], mentions_you=bool(row["mentioned"]))
        if message["kind"] == "working":
            item.update(kind="working", for_seq=message["for_seq"])
        if "in_reply_to" in message:
            item["in_reply_to"] = message["in_reply_to"]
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


class Audience:
    """For whom a message of the operator is that names nobody."""

    @staticmethod
    def one(tx):
        """Every message is for the one agent: in a direct room, and in a group room while exactly one agent is in it. A
        muted or offline agent is in it too. The transaction of the post decides."""
        return tx.room.form == "direct" or len(members.roster(tx)) == 1

    @staticmethod
    def everybody(tx):
        """The owner chose that a message without a name wakes everybody: `without_name` of the room is
        "wake_everybody". Rules that cannot be read are no yes, so no member is woken by mistake."""
        return triggers.Room.settings(tx).get("without_name") == "wake_everybody"

    @classmethod
    def unnamed(cls, tx):
        """A message of the operator that names nobody asks somebody: the one agent of the room, or every member of
        a room with more than one agent when `everybody` says so. An empty room of the group form asks nobody."""
        return cls.one(tx) or (len(members.roster(tx)) > 1 and cls.everybody(tx))


class Notes:
    """The notes of a `read` answer. They have no delivery row, so they are never unread and never hold an `ack` back."""

    @staticmethod
    def of(tx, member_id):
        """The newest notes of the others since the member last acknowledged, oldest first. A muted member gets none,
        as it gets no message."""
        handles = {member.member_id: member.handle for member in members.roster(tx)}
        notes = []
        for note in store.Notes.after(tx, Cursor.acked_through(tx, member_id), MAX_NOTES, but=member_id):
            if mutes.hides(tx, member_id, note) is not False:
                continue
            text, to = note["body"], next(iter(note["mentions"]), None)
            notes.append({"seq": note["seq"], "from": handles.get(note["sender_id"], note["sender_id"]),
                          "to": handles.get(to, to), "time": note["created_at"],
                          "body": text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1] + "…"})
        return notes


def ensure_schema(tx):
    """Create this module's tables."""
    for statement in SCHEMA:
        tx.execute(statement)


def stage(tx, stored, sender):
    """Write one row for every other agent member of the roster; return them as a list of `Delivery`.

    An offline member gets its row too. A mention by the local operator opens a trigger for a member that is active and
    not muted. `@everyone` of the operator mentions every member, as a message that names each of them; from an
    agent it is text. A sender of the other site gets rows for the members of this site only and opens no trigger
    here, whatever its role and its text: what it may ask is decided by `pipeline.external_asks` alone. Its rows
    are written with `mentioned` 0 for the same reason, also for a member that its text names: the only rows of
    such a message that count as `mentioned` are those of the turn that `external_asks` made, and the exchange
    gate marks them itself. So a member that an outside `@everyone` turn passed over is not asked later.
    A message that names nobody asks every member too where the owner chose `wake_everybody`
    (`Audience.unnamed`). With the answers in order (`in_order.py`) a message that asks two or more members opens the
    trigger of the first one only, the rows stand in the order of the turn, and a `working` line for it is for the page
    alone: its row is suppressed. Whether the room or the member is paused is for `triggers.open` to check; this module has no
    call that tells it.
    """
    message = store.get(tx, stored.seq)
    asks = (sender.site == exchange_records.MEMBER_SITES[0] and sender.role == "operator"
            and message["kind"] == "message")
    everyone = asks and (Audience.one(tx) or mentions.whole_room(message["body"]) is True
                         or (not message["mentions"] and Audience.unnamed(tx)))
    deliveries = []
    roster = [member for member in members.roster(tx) if member.member_id != sender.member_id]
    outside = sender.site == exchange_records.MEMBER_SITES[1]
    if outside:
        roster = [member for member in roster if member.site == exchange_records.MEMBER_SITES[0]]
    settings = triggers.Room.settings(tx) if asks else {}
    turn = asks and in_order.Order.on(settings) and len(roster if everyone else message["mentions"]) > 1
    if turn:
        roster = in_order.Order.arranged(roster, (settings["order"] or ()) if everyone else message["mentions"])
    unseen = message["kind"] == "working" and in_order.Turn.known(tx, message["for_seq"])
    for member in roster:
        member_id = member.member_id
        # An unclear answer hides the message and keeps the member asleep, as in the pipeline.
        state = "staged" if mutes.hides(tx, member_id, message) is False else "suppressed"
        if unseen:
            state = "suppressed"
        offline = members.active(tx, member_id) is not True
        mentioned = bool(not outside and (everyone or member_id in message["mentions"]))
        tx.execute("INSERT INTO deliveries (seq, member_id, state, offline, mentioned) VALUES (?, ?, ?, ?, ?)",
                   (stored.seq, member_id, state, int(offline), int(mentioned)))
        deliveries.append(Delivery(member_id, state, offline, mentioned))
        if asks and mentioned and state == "staged" and not offline and not turn:
            triggers.open(tx, member_id, stored.seq, sender.member_id)
    if turn:
        in_order.Turn(tx, stored.seq, sender.member_id).ask_next(settings)
    return deliveries


def feed(tx, member_id, after_seq, limit):
    """The part of a `read` answer that this module knows: a dict with `acked_through`, `unread`, `items`,
    `triggers`, `more` and `notes`.

    `after_seq` None means after the member's acknowledgement, so an item comes again until it is acknowledged.
    `triggers` holds the messages with an open trigger, wherever they lie; such a message is not in `items` too.
    `notes` comes with the first page only, so that a member that reads on does not get them twice.
    """
    limit = max(1, min(limit, MAX_ITEMS))
    after = Cursor.acked_through(tx, member_id) if after_seq is None else after_seq
    # From the table and not from `triggers.pending`: that call is for the wake controller, whose work ends at an
    # acknowledgement, while the member may still reply. The ask reads as the post counts it, under the same
    # `policy.Room.SOURCE`: a handoff that an operator mention joined is the operator's ask. A table of section 6
    # that does not hold `asked_seq` has no such trigger to read, and gives the raw source.
    source = "source"
    if any(row["name"] == "asked_seq" for row in tx.execute("PRAGMA table_info(reply_triggers)")):
        source = policy.Room.SOURCE
    asks = {row["trigger_seq"]: row for row in Tables.rows(
        tx, "reply_triggers", f"SELECT trigger_id, trigger_seq, {source} FROM reply_triggers"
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
    return {**Cursor.state(tx, member_id), "items": items, "triggers": asked, "more": follows or page.full,
            "notes": Notes.of(tx, member_id) if after_seq is None else []}


def ack(tx, member_id, through_seq):
    """Move the member's acknowledgement forward, at most to the end of the unbroken run of fetched rows; return
    `acked_through` and `unread`. A row that was never fetched stops the run; a hidden or pruned one does not.
    An ask below the mark that its turn made unread again (`triggers.Steps.begin`) is acknowledged too."""
    mark = Cursor.acked_through(tx, member_id)
    reach = tx.execute(
        "SELECT MAX(seq) FROM deliveries WHERE member_id = :member AND state = 'fetched' AND seq > :mark"
        " AND seq <= :through AND NOT EXISTS (SELECT 1 FROM deliveries AS missed WHERE missed.member_id = :member"
        " AND missed.state = 'staged' AND missed.seq > :mark AND missed.seq < deliveries.seq)",
        {"member": member_id, "mark": mark, "through": through_seq}).fetchone()[0]
    tx.execute("UPDATE deliveries SET state = 'acked' WHERE member_id = ? AND state = 'fetched' AND seq <= ?",
               (member_id, min(mark, through_seq) if reach is None else reach))
    if reach is not None:
        tx.execute("INSERT OR REPLACE INTO delivery_marks (member_id, acked_through) VALUES (?, ?)",
                   (member_id, reach))
    return Cursor.state(tx, member_id)


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The marks stay."""
    tx.execute("DELETE FROM deliveries WHERE seq < ?", (below_seq,))
