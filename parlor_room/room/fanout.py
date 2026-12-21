"""One delivery row per member per message, the member feed, `ack` and the receipt summary.

A stub until step R2: nothing is delivered and no feed holds anything.
"""

BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def stage(tx, stored, sender):
    """Write the delivery rows of a stored message; return them as a list of `Delivery`. The stub delivers
    nothing."""
    return []


def feed(tx, member_id, after_seq, limit):
    return []


def ack(tx, member_id, through_seq):
    """Move the member's acknowledgment mark. The stub does nothing."""


def receipts(tx, since_seq):
    return {}


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The stub holds none."""


def summary(tx):
    return None
