"""Receiving room limits (exchange design, sections 3.6 and 3.9).

The inbox calls allow inside its transaction after authentication, shape and
membership checks. It calls count once for each refusal it settles or holds,
including refusals before the border. A full result requires rollback.
"""

from collections import deque

from ..room import mutes, policy, rate, store
from ..room.pipeline import Refusal
from . import api_settings, records


DAY = 24 * policy.HOUR


def ensure_schema(tx):
    tx.execute("""CREATE TABLE IF NOT EXISTS exchange_settings (
        key TEXT PRIMARY KEY, value INTEGER NOT NULL)""")
    tx.execute("""CREATE TABLE IF NOT EXISTS exchange_counts (
        reason TEXT NOT NULL, day INTEGER NOT NULL, count INTEGER NOT NULL,
        PRIMARY KEY (reason, day))""")
    tx.execute("INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('exchange.border', 1)")


def settings(tx):
    """Use the same stored value checks and defaults as the owner's settings page."""
    return api_settings.read(tx)[0]


def count(tx, reason):
    """One daily total even for a flood. Never accept text as a reason."""
    if reason not in records.NOT_TAKEN_REASONS + records.VERDICTS_HOLDING:
        raise ValueError("Unknown refusal")
    day = int(tx.now // DAY)
    tx.execute("DELETE FROM exchange_counts WHERE day <= ?", (day - records.COUNT_DAYS,))
    tx.execute("INSERT INTO exchange_counts (reason, day, count) VALUES (?, ?, 1)"
               " ON CONFLICT(reason, day) DO UPDATE SET count = count + 1", (reason, day))


def counts(tx):
    return dict(tx.execute("SELECT reason, SUM(count) FROM exchange_counts WHERE day > ? GROUP BY reason",
                           (int(tx.now // DAY) - records.COUNT_DAYS,)))


def _backlog(tx, payload, limits, hourly, gap):
    pair, origin, sent = payload["pair"], payload["origin"], payload["sent"]
    # A series of small tips must not reset the allowance for invented send times.
    taken = tx.execute(
        "SELECT COUNT(*) FROM exchange_seen WHERE pair = ? AND origin = ? AND type = 'message'"
        " AND verdict = 'taken' AND taken_at > ? AND sent < taken_at - ?",
        (pair, origin, tx.now - DAY, records.BACKLOG_SECONDS)).fetchone()[0]
    if taken >= limits["long_absence"]:
        return "late"

    # The sender's clock can run backward. Check every rolling window containing
    # this arrival, including rows on either side of sent, regardless of verdict.
    partner = ((60, limits["partner_per_minute"], deque()),
               (policy.HOUR, limits["partner_per_hour"], deque()))
    member = (*partner, (policy.HOUR, hourly, deque()))
    if any(limit == 0 for _, limit, _ in member):
        return "rate"
    span = max(policy.HOUR, gap)
    rows = tx.execute("SELECT sender, sent FROM exchange_seen WHERE pair = ? AND origin = ?"
                      " AND type = 'message' AND sent > ? AND sent < ? ORDER BY sent",
                      (pair, origin, sent - span, sent + span))
    for sender, at in rows:
        own = sender == payload["sender"]
        distance = abs(sent - at)
        if own and distance < gap:
            return "rate"
        for seconds, limit, times in (member if own else partner):
            if distance >= seconds:
                continue
            while times and times[0] <= at - seconds:
                times.popleft()
            times.append(at)
            if len(times) >= limit:
                return "rate"
    return None


def _live(tx, payload, limits, hourly):
    action = "/".join(str(payload[key]) for key in ("pair", "origin", "epoch", "n"))
    # The inbox commits refusals. Return any earlier charges if a later bucket is full. A savepoint would also
    # undo the times that rate corrects after the clock was set back.
    charged = []
    for bucket, limit, seconds in (
            ("exchange/member/" + payload["sender"], hourly, policy.HOUR),
            ("exchange/hour", limits["partner_per_hour"], policy.HOUR),
            ("exchange/minute", limits["partner_per_minute"], 60)):
        if not rate.charge(tx, bucket, action, limit, seconds):
            for earlier in charged:
                rate.release(tx, earlier, action)
            return "rate"
        charged.append(bucket)
    return None


def allow(tx, payload):
    """Return None for admission or an inbox verdict. Only the local stream supplies the verified tip."""
    try:
        limits = settings(tx)
        tx.execute("SELECT reason, day, count FROM exchange_counts LIMIT 1").fetchone()
        if payload["type"] in records.CONTROL_TYPES:
            return None
        if payload["type"] != "message":
            return "unknown_type"
        place = payload["pair"], payload["origin"], payload["epoch"]
        stream = tx.execute("SELECT newest_verified FROM exchange_streams"
                            " WHERE pair = ? AND origin = ? AND epoch = ?", place).fetchone()
        if stream is None or type(stream[0]) is not int or stream[0] < 0:
            return "full"
        tx.execute("SELECT sender, sent, taken_at, verdict FROM exchange_seen LIMIT 1").fetchone()
        member = records.OUTSIDE_PREFIX + payload["sender"]
        muted = mutes.hides(tx, member, None)
        decision = policy.inbound_allowed(tx, member)
        if muted is None or decision.reason == "policy_unavailable" or not rate.healthy(tx):
            return "full"
        if limits["paused_outside"] or decision.reason in ("room_paused", "member_paused"):
            return "paused"
        if muted:
            return "muted"
        if not decision.allowed and decision.reason != "rate":
            return "window" if decision.reason == "window" else "full"

        sent = payload["sent"]
        if tx.now - sent > limits["late_days"] * DAY or stream[0] - payload["n"] > limits["long_absence"]:
            return "late"
        rules = policy.Rules.read(tx)
        own = rules.own_inbound(member)
        hourly = own.get(policy.INBOUND_PER_HOUR) or limits["member_per_hour"]
        if tx.now - sent > records.BACKLOG_SECONDS:
            reason = _backlog(tx, payload, limits, hourly, own.get(policy.INBOUND_GAP) or 0)
            # An older arrival cannot move the live gap backward.
            last = rules.last_reply(member, policy.INBOUND_REPLY)
            at = max(sent, last) if last is not None else sent
        else:
            if not decision.allowed:
                return "rate"
            reason = _live(tx, payload, limits, hourly)
            at = tx.now
        if reason is None:
            policy.mark_inbound(tx, member, at)
        return reason
    except (Refusal, *store.DATABASE_ERRORS):
        return "full"
