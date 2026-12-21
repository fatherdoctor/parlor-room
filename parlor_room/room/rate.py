"""One rolling-window counter that other modules charge through the pipeline.

A stub until step R1: every window counts as full, so nothing that needs a charge passes.
"""

BUILT = False


def ensure_schema(tx):
    """Create this module's tables. The stub has none."""


def healthy(tx):
    """The module can read its state. True for a stub with no table."""
    return True


def charge(tx, bucket, action_id, limit, window_s):
    """Count one action once; False when the window is full. The stub always answers False."""
    return False


def release(tx, bucket, action_id):
    """Give back the charge of one action. The stub holds none."""


def retry_after(tx, bucket, limit, window_s):
    """Whole seconds until the bucket has room again. The stub answers the whole window."""
    return window_s
