"""One rolling-window counter that other modules charge through the pipeline.

A charge is one row of `rate_buckets`, in the caller's transaction, so it rolls back with the action it counts. It
leaves the window `window_s` seconds after its `at`. All times come from `tx.now`.
"""

import math


BUILT = True

# A charge is deleted when it is older than this and than the window of the call. The longest window of the design
# is one hour, so two calls with different windows can share a bucket.
KEEP_SECONDS = 3600


class Bucket:
    """The charges of one bucket. A helper class, because every function here is part of the interface."""

    @staticmethod
    def count(tx, bucket, window_s):
        """The charges in the window. A charge later than the clock is first written back as the clock's time:
        after the clock was set back, a full bucket is free again one window later."""
        # `keep`, not `execute`: a full bucket refuses the post, and the refusal rolls the transaction back.
        tx.keep("UPDATE rate_buckets SET at = ? WHERE bucket = ? AND at > ?", (tx.now, bucket, tx.now))
        return tx.execute("SELECT COUNT(*) FROM rate_buckets WHERE bucket = ? AND at > ?",
                          (bucket, tx.now - window_s)).fetchone()[0]


def ensure_schema(tx):
    """Create this module's table."""
    tx.execute("CREATE TABLE IF NOT EXISTS rate_buckets (bucket TEXT NOT NULL, action_id TEXT NOT NULL,"
               " at REAL NOT NULL, PRIMARY KEY (bucket, action_id))")
    tx.execute("INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('rate', 1)")


def healthy(tx):
    """The module can read its table."""
    try:
        tx.execute("SELECT bucket, action_id, at FROM rate_buckets LIMIT 1").fetchone()
    except Exception:
        return False
    return True


def charge(tx, bucket, action_id, limit, window_s):
    """Count one action once; False when the window is full. An action that is already in the window is True."""
    count = Bucket.count(tx, bucket, window_s)
    counted = tx.execute("SELECT 1 FROM rate_buckets WHERE bucket = ? AND action_id = ? AND at > ?",
                         (bucket, action_id, tx.now - window_s)).fetchone()
    if counted is not None:
        return True
    if count >= limit:
        return False
    tx.execute("DELETE FROM rate_buckets WHERE bucket = ? AND at <= ?",
               (bucket, tx.now - max(window_s, KEEP_SECONDS)))
    tx.execute("INSERT OR REPLACE INTO rate_buckets (bucket, action_id, at) VALUES (?, ?, ?)",
               (bucket, action_id, tx.now))
    return True


def release(tx, bucket, action_id):
    """Give back the charge of one action. An unknown action changes nothing."""
    tx.execute("DELETE FROM rate_buckets WHERE bucket = ? AND action_id = ?", (bucket, action_id))


def retry_after(tx, bucket, limit, window_s):
    """Whole seconds until the bucket has room again; 0 when it has room now."""
    if limit <= 0:
        return math.ceil(window_s)
    count = Bucket.count(tx, bucket, window_s)
    if count < limit:
        return 0
    # There is room when this charge leaves the window: one fewer than the limit is then left.
    leaves = tx.execute("SELECT at FROM rate_buckets WHERE bucket = ? AND at > ? ORDER BY at LIMIT 1 OFFSET ?",
                        (bucket, tx.now - window_s, count - limit)).fetchone()[0]
    return max(1, math.ceil(leaves + window_s - tx.now))
