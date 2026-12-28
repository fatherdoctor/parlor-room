"""Record action metadata without reading operator or provider content."""

import json
import re
import sys
import threading
from datetime import datetime, timezone


# The IDs are opaque. Never add a field for a key, a digest, a link, a cookie, a label, a peer address or text, and
# never put one of these in a field that is here.
_ALLOWED_FIELDS = frozenset({
    "room_id", "member_id", "correlation_id", "code", "duration_ms", "count",
    "actor_id", "subject_id", "device_id", "pair_id", "old_role", "new_role", "passkey",
    "host_id", "session_id", "permissions",
})
_ROLE_FIELDS = frozenset({"old_role", "new_role"})
_ROLES = ("owner", "operator", "viewer", None)
# `passkey` is the short public ID of `access.public_id`: never the credential ID, and never a key.
_PASSKEY = re.compile(r"[0-9a-f]{12}")
# `code` is a fixed error reason word, never a value of the request, and stays without a shape of its own.
# `host_id` is the opaque ID of the remote family; `session_id` the opaque shape of a linked session. A key
# or a code is 64 lower-case hex digits: the host_id shape can never match one, and the session_id shape
# could, so `_SECRET` excludes it there; strict audit refuses a key or a code in either field.
_HOST_ID = re.compile(r"h[0-9a-f]{12}")
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# `permissions` is the name of a permission profile that the agent itself listed.
_PERMISSIONS = re.compile(r":?[A-Za-z0-9._-]{1,63}")
_SECRET = re.compile(r"[0-9a-f]{64}")
# Tests can reject caller mistakes without making service actions fail.
_STRICT_FIELDS = False
# The number of failed writes since the last "lost" record. Request threads share it.
_lost = 0
_lost_lock = threading.Lock()


def audit(action, result, **fields):
    """Write one record. A failed write is counted and never raises: the action is already done."""
    global _lost
    refused = sorted(key for key, value in fields.items() if not _accepted(key, value))
    if _STRICT_FIELDS and refused:
        # Names only: a refused value can be a secret.
        raise ValueError("Unexpected audit fields: " + ", ".join(refused))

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


def _accepted(key, value):
    if key == "passkey":
        return isinstance(value, str) and _PASSKEY.fullmatch(value) is not None
    if key == "host_id":
        return isinstance(value, str) and _HOST_ID.fullmatch(value) is not None
    if key == "session_id":
        return (isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None
                and _SECRET.fullmatch(value) is None)
    if key == "permissions":
        return isinstance(value, str) and _PERMISSIONS.fullmatch(value) is not None
    return key in _ALLOWED_FIELDS and (key not in _ROLE_FIELDS or value in _ROLES)


def _line(action, result, fields):
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "action": action, "result": result}
    record.update((key, value) for key, value in fields.items() if _accepted(key, value))
    return json.dumps(record, separators=(",", ":"))
