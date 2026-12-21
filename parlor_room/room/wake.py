"""The wake controller: the wake limits, the room cap, one repeat, then warn and stop.

A stub until step R3: nothing wakes. The gate order of a wake is `pipeline.wake_attempt`; this module gives it
the record, the request and the outcome.
"""

from .pipeline import WakeAnswer


BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def consider(room_id, seq):
    """After the commit of a post or of a decline: signal the controller of that room. The stub does nothing."""


def nudge(room_id, member_id):
    """An `idle` note arrived: look at that member's waiting wake now. The stub does nothing."""


def record(tx, ctx, decision):
    """Write the decision of step 1: `sending` when allowed, else `deferred`. The stub records nothing."""


def ask(ctx):
    """Write the one wake request and wait for its answer. The stub asks nobody: a clean "no"."""
    return WakeAnswer("refused", "unavailable")


def settle(tx, ctx, answer):
    """Write the outcome of an attempt. The stub records nothing."""


def prune(tx, below_seq):
    """Delete the rows of the messages below `below_seq`; `store.prune` calls this. The stub holds none."""


def summary(tx):
    return None
