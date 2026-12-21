"""Mutes: scope, time and the suppressed count.

A stub until step R7: no mute exists, because nothing can create one before this module is built.
"""

BUILT = False
SECTION = None


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def hides(tx, member_id, message):
    """The member does not get this message. The stub holds no mute."""
    return False


def blocks_post(tx, ctx):
    """Raise `403 muted` when a mute stops this post. The stub holds no mute."""


def summary(tx):
    return None
