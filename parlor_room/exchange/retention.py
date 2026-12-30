"""Keeping and removal in the exchange room (docs/designs/v05-exchange-room.md, sections 5.4 and 3.10).

What this module owns, as the table of section 3.14 says: removal from the room, tombstones, the
`purge-external` removal of local copies, the pruning of external text, and the 14-day confirmed
checkpoints; with the table `exchange_deleted`. The words are those of section 5.4: "Removed from the room"
and never "erased". A removal here is a request across sites: the partner keeps what it has, and the room
says it was asked (F36).

What this module cannot own until the modules beside it are built, its callers give it:

- the seal of `keys.py`: a callable `seal(epoch, line)` that answers the check value of one line of this
  site under the send value of the pairing, as 64 lowercase hex digits (`records.MAC`);
- the pairing identity: `pair`, this site's ID and the current `epoch`, from the key file;
- the partner's `label`, for the wording of a tombstone and of a checkpoint notice.

The tables `exchange_outbox` and `exchange_cursor` (owned by `outbox.py`), `exchange_seen` and
`exchange_streams` (owned by `inbox.py`) and `exchange_settings` (owned by `border.py`) are read and written
here as sections 5.4 and 3.10 require; each is created by its owner once it is built. The bytes of an
envelope are written here in the order section 3.2 gives; `envelope.py` owns them once it is built. The
numbers of this module's envelopes come from the rows of the epoch itself, because after a key change the
pair-wide `next_n` cursor can still hold a number of the previous epoch (section 3.2 forbids a gap inside an
epoch). The cursor moves past each number in the same transaction (section 5.1, W2), so no number is given twice.

A notice of the room (`checkpoint`, F34) is written the way the room writes its other notices: `store.append`
and then `fanout.stage`, so that every member's feed gets it.

A call that finds a state it cannot act on raises a `ValueError`; the routes map it to an error code (task
22). Nothing here reads the state of the pairing: `purge_external` works before a cut and after one, and
after pairing again (C4.4).
"""

import json
import secrets

from ..room import fanout, store
from ..room.pipeline import Message, Principal

from . import outbox, records


# The words of section 5.4. A member that already read a removed message keeps its line ("Removed from the
# room by South"); the room never erases.
REMOVED = "Removed from the room"

# The states a receipt settles by name. An own envelope older than 14 days is eligible for the
# clean-up (section 3.10) when the partner settled it: by name, with one of these states, or by its
# number, at or below the `through` of one receipt, also a line that receipt does not name. Such a
# line keeps its state `unconfirmed`, and the page keeps "Not confirmed". A line above every
# `through` stays, so a partner that is away loses no chat.
CONFIRMED = ("taken", "not_taken")

# The row of `exchange_settings` that holds the number of days an owner keeps external text
# (`records.BORDER["keep_external_days"]`).
KEEP_DAYS_SETTING = "keep_external_days"

# The keys of `exchange_cursor` this module writes (among `records.CURSOR_NAMES`): the oldest number the
# branch still holds after a rewrite, the rewrite counter itself, and the next free number with its epoch.
CURSOR_OLDEST, CURSOR_REWRITE = "oldest", "rewrite"
CURSOR_NEXT, CURSOR_EPOCH = "next_n", "epoch"
# The key of `exchange_cursor` where the inbox keeps the highest `through` of each epoch of a receipt of the
# partner. `records.CURSOR_NAMES` names no such key: this one is of its own, and only the inbox writes it.
CURSOR_THROUGH = "receipt_through"


def removed_by(label):
    """The wording of a tombstone for the partner's own message: "Removed from the room by South"
    (section 5.4)."""
    return f"Removed from the room by {label}"


def ensure_schema(tx):
    """Create the table this module owns (`records.TABLES`) and keep its row in `schema_versions`."""
    table = records.TABLES["exchange_deleted"]
    columns = ", ".join(f"{name} NOT NULL" if name in table.primary else name for name in table.columns)
    tx.execute(f"CREATE TABLE IF NOT EXISTS exchange_deleted ({columns},"
               f" PRIMARY KEY ({', '.join(table.primary)}))")
    tx.execute("INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('retention', 1)")


def delete(tx, seq, *, pair, site, epoch, seal, may_send=lambda: True):
    """Remove a local message and return how far the removal could reach."""
    message = tx.execute("SELECT sender_id, kind FROM messages WHERE seq = ?", (seq,)).fetchone()
    if message is None or message["sender_id"].startswith(records.OUTSIDE_PREFIX):
        raise ValueError("the message is not of this site")
    local = tx.execute("SELECT why FROM exchange_local_removals WHERE seq = ?", (seq,)).fetchone()
    if ((local is not None and local["why"] is not None)
            or tx.execute("SELECT 1 FROM exchange_deleted WHERE seq = ?", (seq,)).fetchone() is not None):
        raise ValueError("the message was already removed")

    tx.execute("UPDATE messages SET body = ? WHERE seq = ?", (REMOVED, seq))
    # An earlier pairing is never sent again and has no clean-up, so its row must lose the text here. A row without
    # a twin gets an empty seal: no carrier can ask for it.
    for old in tx.execute("SELECT pair, epoch, n FROM exchange_outbox WHERE pair != ? AND seq = ?",
                          (pair, seq)).fetchall():
        outbox._remove(tx, old["pair"], records.Position(old["epoch"], old["n"]), lambda epoch, line: "")
    row = tx.execute("SELECT epoch, n FROM exchange_outbox WHERE pair = ? AND seq = ?", (pair, seq)).fetchone()
    if row is None:
        numbered = (local is not None or _was_numbered(tx, seq, message["kind"])
                    or tx.execute("SELECT 1 FROM exchange_outbox WHERE seq = ?", (seq,)).fetchone() is not None)
        partner = "here_only" if numbered else "not_sent"
    else:
        target = records.Position(row["epoch"], row["n"])
        rewritten = outbox._remove(tx, pair, target, seal)
        if may_send() and _ask_partner(tx, pair, site, epoch, seal, target):
            tx.execute("INSERT INTO exchange_deleted (pair, origin, epoch, n, seq, by, at)"
                       " VALUES (?, ?, ?, ?, ?, 'local', ?)", (pair, site, *target, seq, int(tx.now)))
            _raise_rewrite(tx, pair)
            return "asked"
        if rewritten:
            _raise_rewrite(tx, pair)
        partner = "here_only"

    tx.execute("INSERT OR REPLACE INTO exchange_local_removals (seq, why) VALUES (?, ?)", (seq, partner))
    return partner


def _ask_partner(tx, pair, site, epoch, seal, target):
    number = _next_number(tx, pair, epoch)
    line = _line(site, pair, "tombstone", epoch, number, int(tx.now),
                 target=dict(zip(records.POSITION_FIELDS, target)))
    try:
        mac = _seal(seal, epoch, line)
    except ValueError:
        return False
    tx.execute("INSERT INTO exchange_outbox (pair, epoch, n, type, seq, line, mac, state, why, made_at,"
               " published_at) VALUES (?, ?, ?, 'tombstone', NULL, ?, ?, 'queued', NULL, ?, NULL)",
               (pair, epoch, number, line, mac, int(tx.now)))
    _move_next(tx, pair, epoch, number)
    return True


def tombstone(tx, pair, origin, target, *, label):
    """Apply one received `tombstone` of the partner (section 5.4): the partner removed its own message at
    `target` and asks this site to do the same. The stored copy's body becomes `removed_by(label)`; the
    delivery rows of the members that have not read it go, and the row of a member that read it stays (that
    member has the text in its own transcript). A row of `exchange_deleted` records the removal.

    A tombstone can name only its sender's own stream: a `ValueError` when the target names this site's
    stream. False when this site holds no copy of the message (it never took it, already removed it, or the
    room has pruned its row): the partner's request is then met as it stands, and nothing is numbered or
    woken for it."""
    place = (pair, origin, target.epoch, target.n)
    if tx.execute("SELECT 1 FROM exchange_deleted WHERE pair = ? AND origin = ? AND epoch = ? AND n = ?",
                  place).fetchone() is not None:
        return False    # already removed here
    seen = tx.execute("SELECT type, verdict, seq FROM exchange_seen WHERE pair = ? AND origin = ? AND epoch = ?"
                      " AND n = ?", place).fetchone()
    if seen is None:
        _refuse_own_stream(tx, pair, origin, target)
        return False
    if seen["verdict"] != "taken" or seen["type"] != "message" or seen["seq"] is None:
        return False    # nothing of the partner's envelope was stored here
    seq = seen["seq"]
    if tx.execute("SELECT 1 FROM messages WHERE seq = ?", (seq,)).fetchone() is None:
        return False    # the room has pruned the row: this site holds no copy (section 5.4)
    tx.execute("UPDATE messages SET body = ? WHERE seq = ?", (removed_by(label), seq))
    _drop_unread(tx, seq)
    tx.execute("INSERT INTO exchange_deleted (pair, origin, epoch, n, seq, by, at)"
               " VALUES (?, ?, ?, ?, ?, 'partner', ?)", (*place, seq, int(tx.now)))
    return True


def purge_external(tx):
    """Replace the local copies of the external messages with `REMOVED` and write a row of `purge` for each
    (section 5.4, C4.4). This sends nothing: no outbox row, no tombstone and no rewrite. It is allowed
    before a cut, after one, and after pairing again, and it reads no state: a message that crossed under an
    earlier pairing keeps its provenance under that earlier pair (section 3.4), and its row of `purge`
    records the message under the pair it crossed under. A message a tombstone or an earlier purge already
    removed is left as it stands. Returns the number of copies removed."""
    removed = 0
    for row in tx.execute("SELECT seq FROM messages WHERE sender_id LIKE ? ORDER BY seq",
                          (records.OUTSIDE_PREFIX + "%",)).fetchall():
        seq = row["seq"]
        if tx.execute("SELECT 1 FROM exchange_deleted WHERE seq = ?", (seq,)).fetchone() is not None:
            continue    # a tombstone or an earlier purge already removed this copy
        place = tx.execute("SELECT pair, origin, epoch, n FROM exchange_seen WHERE seq = ?", (seq,)).fetchone()
        if place is None:
            continue    # the room never settled a crossing for this row; there is nothing to record it against
        tx.execute("UPDATE messages SET body = ? WHERE seq = ?", (REMOVED, seq))
        tx.execute("INSERT INTO exchange_deleted (pair, origin, epoch, n, seq, by, at)"
                   " VALUES (?, ?, ?, ?, ?, 'purge', ?)",
                   (place["pair"], place["origin"], place["epoch"], place["n"], seq, int(tx.now)))
        removed += 1
    return removed


def prune_external(tx, pair):
    """Prune the external text an owner keeps for fewer days (section 5.4): the messages of outside senders
    older than `keep_external_days` leave the room, with their delivery rows. Their provenance in
    `exchange_seen` stays (section 3.4), and no row of `exchange_deleted` is written: this is pruning, not a
    removal request. The room's own messages are pruned by the room itself (`store.prune`). Returns the
    number of messages pruned."""
    limit = records.BORDER[KEEP_DAYS_SETTING]
    days = limit.default
    if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'exchange_settings'").fetchone():
        row = tx.execute("SELECT value FROM exchange_settings WHERE key = ?", (KEEP_DAYS_SETTING,)).fetchone()
        if row is not None:
            days = int(row["value"])
    if not isinstance(days, int) or not limit.floor <= days <= limit.ceiling:
        raise ValueError(f"{KEEP_DAYS_SETTING} is {days!r}, outside its limits {limit.floor} to {limit.ceiling}")
    cutoff = tx.now - days * 86400
    rule = "sender_id LIKE ? AND created_at < ?"
    params = (records.OUTSIDE_PREFIX + "%", cutoff)
    pruned = tx.execute(f"SELECT COUNT(*) FROM messages WHERE {rule}", params).fetchone()[0]
    tx.execute(f"DELETE FROM deliveries WHERE seq IN (SELECT seq FROM messages WHERE {rule})", params)
    tx.execute(f"DELETE FROM messages WHERE {rule}", params)
    return pruned


def remember_through(tx, pair, position):
    """Keep the highest `through` of one epoch of a receipt of the partner, as the inbox calls it when it takes
    one (`inbox._Session.control`). `receipts.apply` settles the lines such a receipt names; every other line up
    to its `through` is settled as well and keeps its state. `throughs` is what `clean_up` reads."""
    held = throughs(tx, pair)
    if position.n <= held.get(position.epoch, 0):
        return
    held[position.epoch] = position.n
    _set_cursor(tx, pair, CURSOR_THROUGH,
                json.dumps({str(epoch): number for epoch, number in held.items()}))


def throughs(tx, pair):
    """The highest `through` of each epoch that the receipts of the partner have settled here, as
    {epoch: number}; empty when no receipt has come."""
    value = _cursor(tx, pair, CURSOR_THROUGH)
    return {} if value is None else {int(epoch): int(number) for epoch, number in json.loads(value).items()}


def clean_up(tx, pair, *, site, epoch, seal):
    """The 14-day clean-up (sections 3.10 and 5.4): drop a contiguous prefix of envelopes older than
    `records.CLEANUP_DAYS` days that the partner settled: a receipt took it (`taken` or `not_taken`), or its
    number is at or below the `through` of one receipt of the partner, also when that receipt does not name it.
    An envelope the partner has not settled stays, and so does every envelope after the first one that stays,
    so a partner that is away does not lose unread chat. Two further envelopes always stay, stopping the prefix
    before each: the newest published row (so `out_after` never falls to 0 before the checkpoint is published),
    and the newest envelope of an epoch until a receipt from a later epoch has come (also while a key change is
    confirmed on one side only, so the partner still has an envelope it can verify as proof).

    When eligible envelopes exist, number a `checkpoint` at the next free number of `epoch` naming the
    oldest remaining row, set the `oldest` cursor and raise `rewrite`; the carrier rebuilds the branch from
    it, and the partner's site shows the notice when it takes the checkpoint (F34). Section 3.10 numbers a
    new `hello` and `roster` there too; their content belongs to `roster.py`, which is not built, so this
    module numbers only the `checkpoint` and the caller numbers the other two with it. A number a clean-up
    dropped below a kept row is never given back. Returns the number of envelopes dropped; 0 when none is
    eligible, and then nothing is numbered and no cursor moves."""
    tx.execute("DELETE FROM exchange_local_removals WHERE seq NOT IN (SELECT seq FROM messages)")
    cutoff = tx.now - records.CLEANUP_DAYS * 86400
    number = _next_number(tx, pair, epoch)    # before the drop: the highest row still stands here
    rows = tx.execute("SELECT epoch, n, seq, state, made_at, published_at FROM exchange_outbox WHERE pair = ?"
                      " ORDER BY epoch, n", (pair,)).fetchall()
    newest_published = _newest_published(rows)
    # Keep the newest envelope of an epoch until a receipt from a later epoch has come.
    epoch_newest = {row["epoch"]: row["n"] for row in rows}
    confirmed_epoch = max((row["epoch"] for row in rows if row["state"] in CONFIRMED), default=0)
    settled_through = throughs(tx, pair)
    dropped = 0
    for row in rows:
        place = records.Position(row["epoch"], row["n"])
        settled = row["state"] in CONFIRMED or row["n"] <= settled_through.get(row["epoch"], 0)
        if (not settled or row["made_at"] >= cutoff or place == newest_published
                or (row["n"] == epoch_newest[row["epoch"]] and confirmed_epoch <= row["epoch"])):
            break
        # Keep the fact that this message had a number after its envelope is gone.
        if row["seq"] is not None:
            tx.execute("INSERT OR IGNORE INTO exchange_local_removals (seq, why)"
                       " SELECT seq, NULL FROM messages WHERE seq = ?", (row["seq"],))
        tx.execute("DELETE FROM exchange_outbox WHERE pair = ? AND epoch = ? AND n = ?",
                   (pair, row["epoch"], row["n"]))
        dropped += 1
    if not dropped:
        return 0
    kept = tx.execute("SELECT epoch, n FROM exchange_outbox WHERE pair = ? ORDER BY epoch, n LIMIT 1",
                      (pair,)).fetchone()
    oldest = records.Position(kept["epoch"], kept["n"]) if kept is not None else records.Position(epoch, number)
    line = _line(site, pair, "checkpoint", epoch, number, int(tx.now),
                 oldest=dict(zip(records.POSITION_FIELDS, (oldest.epoch, oldest.n))))
    tx.execute("INSERT INTO exchange_outbox (pair, epoch, n, type, seq, line, mac, state, why, made_at,"
               " published_at) VALUES (?, ?, ?, 'checkpoint', NULL, ?, ?, 'queued', NULL, ?, NULL)",
               (pair, epoch, number, line, _seal(seal, epoch, line), int(tx.now)))
    _move_next(tx, pair, epoch, number)
    _set_cursor(tx, pair, CURSOR_OLDEST, json.dumps(dict(zip(records.POSITION_FIELDS, (oldest.epoch, oldest.n)))))
    _raise_rewrite(tx, pair)
    return dropped


def _newest_published(rows):
    """The newest published row of the pairing (`published_at` set, matching `outbox.need`), or the newest
    row that left `queued` if no row records `published_at`."""
    for row in reversed(rows):
        if row["published_at"] is not None:
            return records.Position(row["epoch"], row["n"])
    for row in reversed(rows):
        if row["state"] != "queued":
            return records.Position(row["epoch"], row["n"])
    return None


def checkpoint(tx, pair, origin, oldest, *, label):
    """One received `checkpoint` (F34): the partner's branch dropped its older confirmed envelopes below
    `oldest`. Write one notice of how many older messages of the partner this site took are no longer on
    their branch: only the envelopes this site took count, not the ones the border refused (section 3.6),
    for this site never had them.

    A checkpoint never skips a missing number (F34): this module moves no `need`. The numbers between the
    stream's `need` and `oldest` stay missing, and the inbox shows the gap when the carrier offers the next
    number; a verdict that moves `need` is final, and only the inbox gives one (section 3.6). Returns the
    number the notice names; 0 writes no notice (nothing of the partner was taken below `oldest`)."""
    count = tx.execute("SELECT COUNT(*) FROM exchange_seen WHERE pair = ? AND origin = ? AND type = 'message'"
                       " AND verdict = 'taken' AND (epoch < ? OR (epoch = ? AND n < ?))",
                       (pair, origin, oldest.epoch, oldest.epoch, oldest.n)).fetchone()[0]
    if count:
        _notice(tx, f"{count} older messages from {label} are no longer on their branch")
    return count


def _line(site, pair, kind, epoch, n, sent, **fields):
    """Line 1 of one envelope of this site, in the order section 3.2 gives its fields. The bytes `envelope.py`
    writes once it is built; until then these are the bytes the fakes of the contract write."""
    payload = {"v": records.CONTRACT_VERSION, "pair": pair, "origin": site, "epoch": epoch, "n": n,
               "type": kind, "sent": sent}
    payload.update(fields)
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _seal(seal, epoch, line):
    """The check value of one line of this site under the send value of the pairing, as `keys.py` gives it:
    64 lowercase hex digits or a `ValueError`."""
    mac = seal(epoch, line)
    if not isinstance(mac, str) or records.MAC.fullmatch(mac) is None:
        raise ValueError("the seal of the envelope is not 64 hex digits")
    return mac


def _next_number(tx, pair, epoch):
    """The next free number of one epoch: one above its highest row. The pair-wide `next_n` cursor is not
    read: after a key change it can still hold a number of the previous epoch, and taking it would leave a
    gap inside the new epoch (section 3.2 forbids a gap). An epoch whose rows the clean-up cleared entirely
    may restart at 1; the partner's durable `need` still rejects older offers as `old` (section 3.4)."""
    return tx.execute("SELECT COALESCE(MAX(n), 0) FROM exchange_outbox WHERE pair = ? AND epoch = ?",
                      (pair, epoch)).fetchone()[0] + 1


def _cursor(tx, pair, key):
    row = tx.execute("SELECT value FROM exchange_cursor WHERE pair = ? AND key = ?", (pair, key)).fetchone()
    return None if row is None else row["value"]


def _set_cursor(tx, pair, key, value):
    tx.execute("INSERT OR REPLACE INTO exchange_cursor (pair, key, value) VALUES (?, ?, ?)", (pair, key, value))


def _move_next(tx, pair, epoch, number):
    """The numbering cursor moves past `number` with its row (section 5.1, W2): the next envelope that
    `outbox.py` numbers does not get a number that this module gave."""
    _set_cursor(tx, pair, CURSOR_EPOCH, epoch)
    _set_cursor(tx, pair, CURSOR_NEXT, number + 1)


def _raise_rewrite(tx, pair):
    """`rewrite` rises by one: the carrier must rebuild the branch from the outbox (section 3.10)."""
    current = _cursor(tx, pair, CURSOR_REWRITE)
    _set_cursor(tx, pair, CURSOR_REWRITE, (int(current) + 1) if current is not None else 1)


def _refuse_own_stream(tx, pair, origin, target):
    """A tombstone can name only its sender's own stream (section 5.4). This site knows the sender's stream
    from what it settled of it: when the target is above everything this site verified of the sender's stream
    (`exchange_streams.newest_verified`), the number cannot lie on the sender's branch here; if this site's
    own outbox holds it, the target names this site's stream, and the tombstone is refused."""
    stream = tx.execute("SELECT newest_verified FROM exchange_streams WHERE pair = ? AND origin = ? AND epoch = ?",
                        (pair, origin, target.epoch)).fetchone()
    if stream is not None and target.n <= stream["newest_verified"]:
        return    # the sender's stream reached the number here; a copy may be pruned or never taken
    own = tx.execute("SELECT 1 FROM exchange_outbox WHERE pair = ? AND epoch = ? AND n = ?",
                     (pair, target.epoch, target.n)).fetchone()
    if own is not None:
        raise ValueError("a tombstone names only its sender's stream;"
                         f" ({target.epoch},{target.n}) names this site's")


def _drop_unread(tx, seq):
    """The delivery rows of the members that have not read the message go; the row of a member that read it
    stays, and its feed keeps the line with the new body (section 5.4). Read means the member acknowledged
    through the message: `fanout`'s `delivery_marks`."""
    tx.execute("DELETE FROM deliveries WHERE seq = ? AND member_id NOT IN"
               " (SELECT member_id FROM delivery_marks WHERE acked_through >= ?)", (seq, seq))


def _notice(tx, text):
    """One line of the room itself, written the way `settings_api.notice` and `triggers.notify` write theirs:
    `store.append`, then `fanout.stage`, so that every member of the room gets it in the feed. It asks nobody
    and wakes nobody. The client ID is made at run time, 32 hex digits."""
    stored = store.append(tx, Message("room", "system", secrets.token_hex(16), text, kind="notice"))
    fanout.stage(tx, stored, Principal("room", "system"))


def _was_numbered(tx, seq, kind):
    """Infer whether an older build numbered a message that its clean-up already dropped, in any pairing. That build
    kept no row for such a message, so a line it may have sent counts as numbered: "not sent" is never a guess."""
    if (kind not in records.MESSAGE_KINDS
            or tx.execute("SELECT 1 FROM exchange_unsent WHERE seq = ?", (seq,)).fetchone() is not None):
        return False
    return tx.execute("SELECT 1 FROM exchange_cursor WHERE key = 'legacy_exported_through'"
                      " AND CAST(value AS INTEGER) >= ?", (seq,)).fetchone() is not None
