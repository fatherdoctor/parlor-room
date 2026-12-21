"""The wake ledger: the per-member floor, in a file that other wake sources on the host can share.

A stub until step R3: no file is read or written, and the floor is never free.
"""

from .pipeline import Decision


BUILT = False


def charge(member_id, action_id, floor_s):
    """Take the member's floor for one wake attempt; a `Decision`. The stub denies."""
    return Decision(False, "unavailable")


def void(action_id):
    """Give back the floor of one attempt after a clean "no". The stub holds none."""
