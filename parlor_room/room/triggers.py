"""A reply trigger: open, attach, consume once, cancel, expire.

A stub until step R2: no trigger opens, so no wake and no reply can follow, and every use is refused.
"""

from .pipeline import Refusal


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def open(tx, member_id, trigger_seq, source_sender_id):
    """One open trigger per member per mention; return its ID. The stub opens none."""
    return None


def consume(tx, trigger_id, member_id, client_msg_id):
    """Use a trigger once. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def cancel(tx, where, reason):
    """Cancel open triggers. The stub holds none."""


def summary(tx):
    return None
