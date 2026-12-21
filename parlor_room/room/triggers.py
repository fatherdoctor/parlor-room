"""A reply trigger: open, acknowledge, consume once, decline, hand off, cancel, expire.

A stub until step R2: no trigger opens, so no wake and no reply can follow, and every use is refused.
"""

from .pipeline import Refusal


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def open(tx, member_id, trigger_seq, source_sender_id, source="mention"):
    """One open trigger per member per mention; return its ID. `source` is "mention", "turn" or "handoff". The
    stub opens none."""
    return None


def handoff(tx, consumed_trigger_id, stored, deliveries):
    """Record the reply on the consumed trigger and open the handoff triggers that the reply may open; return
    their IDs. The stub opens none."""
    return []


def consume(tx, trigger_id, member_id, client_msg_id):
    """Use a trigger once. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def working(tx, trigger_id, member_id):
    """Mark the one acknowledgement of an open trigger of this member; return its `trigger_seq`. It consumes
    nothing. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def decline(tx, trigger_id, member_id, reason, outcome=None, outcome_key=None):
    """End an open trigger of this member without a reply; return its state word. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def cancel(tx, where, reason):
    """Cancel open triggers; return them as a list of `(trigger_id, member_id)`. `where` is a dict with exactly
    one key: `{"trigger": id}`, `{"member": member_id}`, `{"root": seq}` or `{"all": True}`. The stub holds
    none."""
    return []


def pending(tx):
    """The open triggers that the wake controller may look at, as dicts with `trigger_id`, `member_id`,
    `trigger_seq`, `source` and `root_seq`. The stub holds none."""
    return []


def expire(tx):
    """End the open triggers that are past their life. The stub holds none."""


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The stub holds none."""


def summary(tx):
    return None
