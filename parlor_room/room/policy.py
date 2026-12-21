"""The reply policy: the preset, the active window, the reply caps, the handoff number and the policy revision.

A stub until step R5: every member reply is refused, every wake is denied and no handoff is allowed.
"""

from .pipeline import Decision, Refusal


BUILT = False
SECTION = None


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def gate_pause(tx, ctx):
    raise Refusal(503, "policy_unavailable")


def gate_window(tx, ctx):
    raise Refusal(503, "policy_unavailable")


def gate_budget(tx, ctx):
    raise Refusal(503, "policy_unavailable")


def allows_wake(tx, ctx):
    """Pause, window and schedule for a wake; a `Decision`. The stub denies."""
    return Decision(False, "policy_unavailable")


def allows_handoff(tx, ctx):
    """The number of handoffs allowed for each operator message in this room: 0 to 5. The stub allows none."""
    return 0


def reply_allowed(tx, member_id, source):
    """Would a reply to a trigger of this source pass the budget now; a `Decision`, with no charge. The stub
    denies."""
    return Decision(False, "policy_unavailable")


def summary(tx):
    return None
