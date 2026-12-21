"""The room's database file, its transaction, messages, duplicate posts, pages and pruning.

A stub until step R1: no database is opened, and every write refuses.
"""

from .pipeline import Refusal


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def transaction():
    """The one open transaction every room call takes as `tx` (`BEGIN IMMEDIATE`). The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def find_duplicate(tx, sender_id, client_msg_id, body):
    """The earlier copy of a repeated post, or None. The stub holds no message."""
    return None


def append(tx, message):
    """Write one message; return `Stored(seq, msg_id)`. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def page(tx, before_seq, limit):
    return []


def latest(tx, limit):
    return []


def summary(tx):
    return None
