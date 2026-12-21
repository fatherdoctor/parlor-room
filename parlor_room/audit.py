"""Record action metadata without reading operator or provider content."""

import json
import sys
from datetime import datetime, timezone


_ALLOWED_FIELDS = frozenset({
    "room_id", "member_id", "correlation_id", "code", "duration_ms", "count",
})
# Tests can reject caller mistakes without making service actions fail.
_STRICT_FIELDS = False


def audit(action, result, **fields):
    if _STRICT_FIELDS and fields.keys() - _ALLOWED_FIELDS:
        raise ValueError("Unexpected audit fields: " +
                         ", ".join(sorted(fields.keys() - _ALLOWED_FIELDS)))

    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "action": action, "result": result}
    record.update((key, value) for key, value in fields.items() if key in _ALLOWED_FIELDS)
    print(json.dumps(record, separators=(",", ":")), file=sys.stderr, flush=True)
