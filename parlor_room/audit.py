"""Record action metadata without reading operator or provider content."""

import json
import sys
import threading
from datetime import datetime, timezone


_ALLOWED_FIELDS = frozenset({
    "room_id", "member_id", "correlation_id", "code", "duration_ms", "count",
})
# Tests can reject caller mistakes without making service actions fail.
_STRICT_FIELDS = False
# The number of failed writes since the last "lost" record. Request threads share it.
_lost = 0
_lost_lock = threading.Lock()


def audit(action, result, **fields):
    """Write one record. A failed write is counted and never raises: the action is already done."""
    global _lost
    if _STRICT_FIELDS and fields.keys() - _ALLOWED_FIELDS:
        raise ValueError("Unexpected audit fields: " +
                         ", ".join(sorted(fields.keys() - _ALLOWED_FIELDS)))

    line = _line(action, result, fields)
    with _lost_lock:
        try:
            if _lost:
                # A buffered stream keeps the text of a failed flush. Flush that first, so that a
                # stream that still fails does not collect one "lost" record for each call.
                print(end="", file=sys.stderr, flush=True)
                print(_line("audit", "lost", {"count": _lost}), file=sys.stderr, flush=True)
                _lost = 0
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):  # ValueError: the stream is closed.
            _lost += 1


def _line(action, result, fields):
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "action": action, "result": result}
    record.update((key, value) for key, value in fields.items() if key in _ALLOWED_FIELDS)
    return json.dumps(record, separators=(",", ":"))
