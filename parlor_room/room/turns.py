"""A whole-room turn: the order, one step at a time, skip, stop and the end.

A stub until step R3: no turn opens.
"""

from .pipeline import Refusal


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def open(tx, stored, deliveries):
    """Start a whole-room turn for a stored operator message, and its first step. The stub refuses."""
    raise Refusal(503, "policy_unavailable")


def advance(tx, trigger_id):
    """A step ended by a reply or a decline: open the next step. The stub holds no turn."""


def extend(tx, trigger_id):
    """A step was acknowledged: it may take longer. The stub holds no turn."""


def tick(tx):
    """Apply the limits of the running step. The stub holds no turn."""


def skip(tx, turn_id):
    """The operator skips the running step. The stub holds no turn."""


def stop(tx, turn_id):
    """The operator stops the turn; return what it cancelled as a list of `(trigger_id, member_id)`. The stub
    holds no turn."""
    return []


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The stub holds none."""


def summary(tx):
    return None
