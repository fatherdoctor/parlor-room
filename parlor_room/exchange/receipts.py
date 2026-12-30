"""Receipts out and in, the state of an own message, and the `exchange` key of the room snapshot.

Design: docs/designs/v05-exchange-room.md, sections 3.10 and 3.12. Every word, number and field name that
`records.py` gives a name to is taken from it; the two pairs that `records` names nowhere are written here once.

A receipt is made from the rows of `exchange_seen` that a site holds and from the record of the last receipt
that it stored (`reported`). No function of this module keeps memory of a call, so the start pass after a
restart (F10) writes the same receipt from the same stored rows. The rows are plain dictionaries with the
columns of `records.TABLES`: the store of a later task hands them in and takes them back.
"""

from typing import NamedTuple

from . import records


# The two envelope types whose settling says something about a message of the partner (section 3.10). `records`
# gives no name of its own to this pair, so it is named here once.
TRIGGERS = ("message", "tombstone")
# The two carrier results that stop the carrier and say so on the page (F33, F39). The others of
# `records.LINK_REASONS` leave the word of the link to its times.
STOPPED = ("habit_broken", "secret_blocked")

# The stored record of the last receipt that one site made. It is a row of the store, never memory (F10).
REPORTED_FIELDS = ("through", "listed_from", "at", "through_by_epoch")
# The two states of an own row that a receipt never moves again, of the five of `records.OUTBOX_STATES`.
SETTLED_STATES = ("taken", "not_taken")


def place(row):
    """The position of one row of a stream: its epoch and its number (section 3.2)."""
    return records.Position(row["epoch"], row["n"])


def _place(value):
    """One position as a `Position`, from a `Position` or from a `{"epoch", "n"}` object of an envelope."""
    return value if isinstance(value, records.Position) else records.Position(value["epoch"], value["n"])


def reported(through, listed_from, at, previous=None):
    """The record to store beside one receipt that a site made: where it reached, where its coverage starts and
    when. The record also holds the last reported number for each epoch, so alternating between epochs
    preserves both cursors."""
    by_epoch = _reported_epochs(previous)
    through = _place(through)
    by_epoch[str(through.epoch)] = through.n
    return dict(zip(REPORTED_FIELDS, (through, listed_from, at, by_epoch)))


def _reported_epochs(record):
    if record is None:
        return {}
    through = _place(record["through"])
    return {**record.get("through_by_epoch", {}), str(through.epoch): through.n}


class Written(NamedTuple):
    """One receipt that a site made, and the record to store beside it."""

    fields: dict
    record: dict


def _after(position):
    """The position after one: the next number of the same epoch, which exists because an epoch has no gap."""
    return records.Position(position.epoch, position.n + 1)


def _object(position):
    """One position as the `{"epoch", "n"}` object of an envelope."""
    return dict(zip(records.POSITION_FIELDS, (position.epoch, position.n)))


def _refusal(row):
    """One `not_taken` entry of a receipt: a position and the reason of section 3.6."""
    position = place(row)
    return dict(zip(records.NOT_TAKEN_FIELDS, (position.epoch, position.n, row["verdict"])))


def listed_from(rows, through):
    """The first position of the range that one receipt covers completely (section 3.10).

    It goes down from `through`, inside its epoch, and stops above the first missing verdict (section 3.4) and
    above the newest refusal that the receipt cannot name: a receipt names at most `records.RECEIPT_NOT_TAKEN`
    of them. What is below stays not confirmed and is never shown as Taken. With no verdict at `through` the
    range is empty, and `through` plus one says so.
    """
    held = {place(row): row["verdict"] for row in rows}
    start, refused = _after(through), 0
    while (below := records.Position(start.epoch, start.n - 1)) in held:
        refused += held[below] in records.NOT_TAKEN_REASONS
        if refused > records.RECEIPT_NOT_TAKEN:
            break
        start = below
    return start


def _counts(named):
    """The totals by reason of the numbers that one receipt names: the last of `listed_from` to `through`."""
    counts = {}
    for row in named:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return counts


def receipt(seen, record, now, daily=False):
    """One cumulative receipt for the partner of this pairing, as the four fields of a `receipt` envelope
    (section 3.2), or None when there is nothing to say.

    `seen` are the rows of `exchange_seen` that this site holds for the partner, in any order, and `record` is
    the stored record of the last receipt it made, or None. A receipt is made when a `message` or a
    `tombstone` was settled since that record, at most one in `records.RECEIPT_EVERY_SECONDS`. Taking a
    statement makes none, so two sites never answer each other's receipts at once. `daily` is the daily pass
    of section 3.10: it reports any envelope but a `receipt` that is unreported for
    `records.RECEIPT_DAILY_SECONDS`. An isolated receipt at the tail stays until a later one covers it.
    A receipt covers one epoch, the oldest that is due, because no row says where an epoch ended.
    """
    rows = sorted(seen, key=place)
    # The old epoch can still advance after the new epoch's hello has settled.
    by_epoch = _reported_epochs(record)
    unreported = [row for row in rows if row["n"] > by_epoch.get(str(row["epoch"]), 0)]
    # A statement says nothing about a message of the partner, so taking one makes no receipt of its own.
    due = [row for row in unreported if row["type"] in TRIGGERS]
    if daily:
        due = [row for row in unreported if row["type"] != "receipt"
               and now - row["taken_at"] >= records.RECEIPT_DAILY_SECONDS]
    if not due or record is not None and now - record["at"] < records.RECEIPT_EVERY_SECONDS:
        return None
    through = max(place(row) for row in rows if row["epoch"] == due[0]["epoch"])
    start = listed_from(rows, through)
    refusals = [row for row in rows if start <= place(row) <= through
                and row["verdict"] in records.NOT_TAKEN_REASONS]
    named = refusals[-records.RECEIPT_NOT_TAKEN:]
    return {"through": _object(through), "not_taken": [_refusal(row) for row in named],
            "listed_from": _object(start), "counts": _counts(named)}


def start_pass(seen, record, now, daily=False):
    """The start pass of section 5.1 F10: the newest verdict that this site holds of the partner, beside the
    record that is stored, and one receipt when that verdict is above it. Nothing is kept between calls, so a
    restart writes the same receipt from the same rows: a receipt is made from stored state and never from
    memory."""
    fields = receipt(seen, record, now, daily=daily)
    if fields is None:
        return None
    return Written(fields, reported(fields["through"], _place(fields["listed_from"]), now, record))


def published(rows, through, now):
    """The carrier's `published` verb in the words of section 3.10: every own row up to `through` that the push
    accepted moves from `queued` to `published`. Safe to say twice (F4), and a row that a receipt already
    settled does not move back."""
    bound = tuple(through)
    moved = []
    for row in rows:
        if row["state"] == "queued" and tuple(place(row)) <= bound:
            row.update(state="published", published_at=now, why=None)
            moved.append(row)
    return moved


def unconfirmed(rows, now):
    """Every own row that has been published for `records.UNCONFIRMED_SECONDS` and that no receipt has answered
    moves to `unconfirmed`. Nothing is sent because of it: the envelope is in the shared repository and a later
    receipt moves the row on (section 3.10, F15)."""
    moved = []
    for row in rows:
        if (row["state"] == "published" and row["published_at"] is not None
                and now - row["published_at"] >= records.UNCONFIRMED_SECONDS):
            row["state"] = "unconfirmed"
            moved.append(row)
    return moved


def apply(rows, fields):
    """Move the rows of this site's own stream that one receipt of the partner settles (section 3.10).

    A row that is `taken` or `not_taken` does not change again. A row outside `listed_from`..`through` is not
    decided by this receipt: a receipt says nothing about a single number below `listed_from` and nothing above
    `through`, so such a row stays as it is and a later pass shows it as not confirmed instead of Taken.
    """
    through = _place(fields["through"])
    start = _place(fields["listed_from"])
    if start.epoch != through.epoch:
        return []
    # A reason that this release does not know is not shown, but the row is still not taken.
    named = {_place(item): item["why"] if item["why"] in records.NOT_TAKEN_REASONS else None
             for item in fields["not_taken"]}
    moved = []
    for row in rows:
        if row["state"] in SETTLED_STATES:
            continue
        position = place(row)
        # Only a number between `listed_from` and `through` is decided by this receipt, whatever else the
        # receipt holds: a number outside the range keeps its state (section 3.2).
        if not start <= position <= through:
            continue
        row.update(state="not_taken" if position in named else "taken", why=named.get(position))
        moved.append(row)
    return moved


def crossed(seen_place, rows, at):
    """How many envelopes of this site were above `seen_place` when the partner wrote its message and had not
    taken them: the row then says "Written before your last N messages arrived there" (F23).

    Only an envelope that this site published at or before the arrival counts: one that was still queued had
    not arrived there at all.
    """
    return sum(1 for row in rows
               if row["seq"] is not None and place(row) > seen_place
               and row["published_at"] is not None and row["published_at"] <= at)


def outbound(row):
    """What the page shows of one own message (section 3.10): its state, and its reason when it has one -- the
    refusal of the partner, a message that stayed local (`records.NOT_SENT`), or what a message waits for
    (`records.WAITING`). A secret file is named by its place in the settings, never by its path."""
    shown = {"state": row["state"]}
    for field in ("why", "name", "file", "of"):
        if row.get(field) is not None:
            shown[field] = row[field]
    return shown


def link(reports, now, *, state="confirmed", held=None):
    """The `link` word of the snapshot and the `link_reason` behind it (section 3.12).

    `reports` are the `status` reports of the carrier, oldest first. The newest one names the reason; the
    times of the fetches that worked say how healthy the link is.
    """
    if state == "cut":
        return "cut", None
    if state != "confirmed":
        return "pending", None
    newest = reports[-1] if reports else None
    reason = None
    if newest is not None:
        results = (newest["fetch"]["result"], newest["push"]["result"])
        reason = next((word for word in (*STOPPED, *records.LINK_REASONS) if word in results), None)
    if reason in STOPPED:
        return "stopped", reason
    if held is not None:
        return "held", reason
    return _healthy(reports, now), reason


def _healthy(reports, now):
    """`current`, `slow` or `away` from the fetches that worked (section 3.12)."""
    good = [report["fetch"]["at"] for report in reports
            if report["fetch"]["result"] == "ok" and report["fetch"]["at"] is not None]
    if not good:
        return "away"
    newest = max(good)
    if now - newest >= records.AWAY_SECONDS:
        return "away"
    return "current" if now - newest < 2 * records.FETCH_SECONDS else "slow"


def rewrite_supported(reports):
    """The newest word the carrier gave about a clean-up rewrite (section 3.5). A site that heard nothing from
    the carrier yet assumes that rewrites are allowed."""
    return bool(reports[-1]["rewrite_supported"]) if reports else True


def _last(reports, name):
    """The time of the newest report of one side, or None when no report of that side carries a time. A time
    that never happened is never shown as one: the word of the link says `away` for the same reports."""
    times = [report[name]["at"] for report in reports if report[name]["at"] is not None]
    return max(times) if times else None


def _external(seen, rows, crossings):
    """The `external` key: what the page shows of each message of the partner that this site took, and how many
    of this site's own messages the partner had not taken when it wrote each one (F23)."""
    found = {}
    for row in sorted(seen, key=place):
        if row["seq"] is None:
            continue
        seen_place = (crossings or {}).get(row["seq"])
        found[str(row["seq"])] = {
            "origin_n": row["n"], "sender_site": row["sender_site"], "sent": row["sent"],
            "crossed": 0 if seen_place is None else crossed(seen_place, rows, row["taken_at"])}
    return found


def snapshot(seen, streams, rows, counts, reports, now, *, pair, state, site_slug, partner, removed=(),
             crossings=None, unsent=()):
    """The `exchange` key of the room snapshot (section 3.12), and no other key of it.

    `seen` are the rows of `exchange_seen` of this partner, `streams` the rows of `exchange_streams`, `rows`
    the rows of `exchange_outbox` of this site, `counts` the daily numbers of `exchange_counts` by reason,
    `reports` the `status` reports of the carrier (oldest first), `removed` the rows of `exchange_deleted`
    that carry a local sequence, and `crossings` maps the sequence of one taken message of the partner to the
    position of this site's stream that its `seen` named.
    `unsent` are the lines that stayed local, were removed locally, or are waiting for the first confirmations or
    for the secret check.

    A room with no exchange block has no such key at all, and the caller leaves it out (section 3.12).
    """
    removed_seqs = dict.fromkeys(row["seq"] for row in removed if row["seq"] is not None)
    held = next((stream for stream in streams if stream["state"] == "held"), None)
    word, reason = link(reports, now, state=state, held=held)
    return {
        "pair": pair,
        "state": state,
        "site_slug": site_slug,
        "partner": {name: partner[name] for name in records.SNAPSHOT_PARTNER_FIELDS},
        "link": word,
        "link_reason": reason,
        "rewrite_supported": rewrite_supported(reports),
        "last_in": _last(reports, "fetch"),
        "last_out": _last(reports, "push"),
        "held": None if held is None else {"origin": held["origin"], "epoch": held["epoch"],
                                           "n": held["held_n"], "why": held["held_why"]},
        "external": _external(seen, rows, crossings),
        "outbound": {str(row["seq"]): outbound(row) for row in rows
                     if row["seq"] is not None and row["seq"] not in removed_seqs and row["type"] != "gone"}
        | {str(row["seq"]): outbound({"state": records.NOT_SENT, **row}) for row in unsent},
        "not_taken_here": dict(counts or {}),
        "removed": list(removed_seqs),
    }
