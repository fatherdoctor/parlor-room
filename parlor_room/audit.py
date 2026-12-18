"""Record action metadata without reading operator or provider content."""

import json
import sys
from datetime import datetime, timezone


def audit(action, result):
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "action": action, "result": result}
    print(json.dumps(record, separators=(",", ":")), file=sys.stderr, flush=True)
