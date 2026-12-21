"""The room's database files, the transaction, messages, duplicate posts, pages and pruning.

A stub until step R1: no database is opened, and every write refuses.

The transaction of the real module gives `tx` with three things: `tx.room` (the `RoomConfig` of that room),
`tx.now` (the clock, read once when the transaction opened) and `tx.execute(sql, params=())`. Only this file
imports `sqlite3`.
"""

from .pipeline import Refusal


BUILT = False


def configure(rooms):
    """Keep the records of the configured rooms by their `id`. The stub keeps nothing."""


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def transaction(room_id):
    """The one open transaction of a room, which every room call takes as `tx` (`BEGIN IMMEDIATE`). The stub
    refuses."""
    raise Refusal(503, "policy_unavailable")


def find_duplicate(tx, sender_id, client_msg_id, body):
    """The earlier copy of a repeated post, or None. The stub holds no message."""
    return None


def append(tx, message):
    """Write one message; return `Stored(seq, msg_id)`. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def get(tx, seq):
    """The row of one message as a dict of its columns, or None. The stub holds no message."""
    return None


def page(tx, before_seq, limit):
    return []


def latest(tx, limit):
    return []


def prune(tx):
    """Delete the oldest messages over the limit, after the `prune(tx, below_seq)` of `images`, `fanout`,
    `triggers`, `wake` and `turns`, in the order of `room.MODULES`. The stub holds nothing."""


def summary(tx):
    return None
