"""The reply policy: the preset, the active window, the reply caps and the policy revision.

A stub until step R5: every member reply is refused and every wake is denied.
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


def summary(tx):
    return None
