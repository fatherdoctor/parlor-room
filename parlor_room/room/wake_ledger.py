"""The wake ledger: the wake rules of each member, in a file that other wake sources on the host can share.

A stub until step R3: no file is read or written, and no wake is ever allowed.
"""

from .pipeline import Decision


BUILT = False


def configure(path):
    """Name the ledger file. The stub keeps nothing."""


def charge(member_id, action_id, cause, kind, source, now):
    """Apply the member's wake rules for this cause ("operator" or "auto") and kind, and add the ledger line of
    one wake attempt when they allow it; a `Decision`. The stub denies."""
    return Decision(False, "unavailable")


def void(action_id):
    """Give back one attempt after a clean "no": take out its ledger line and no other. The stub holds none."""


def next_allowed(member_id, cause, kind, now):
    """Seconds until the member's next wake of this cause, for the `allowance` key. The stub answers 0: it holds
    no line, and `charge` still denies."""
    return 0
