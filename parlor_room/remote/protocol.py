"""The shared protocol of the enrolled read-only remote snapshot family, `/remote/v1/`.

One enrolled host posts five bodies and reads one view back. The family is read-only by construction: the five
POST routes below are the whole of it, and there is no poll, results, commands, member or image route.

A validator is a pure function of one parsed object. It accepts an object, checks the keys it knows strictly,
ignores the keys it does not, and returns a new object holding only the allowlisted keys. A refusal is a
`Refused` with one error word from `ERRORS` and never a value of the request; the one extra field a refusal may
carry is `retry_after`.

The raw byte limits bound a body before it is parsed, and only there: a projected snapshot is never re-measured
against a limit as a substitute for the raw bound.

Nothing in this module reads a file, a socket or the clock. It is the shape of the family; the seams the later
pieces fill are in `interfaces.py`.
"""

import json
import math
import re

from ..messages import MAX_TEXT, display_text
from ..registry import LINK_ID, PROVIDERS
from ..site_config import MAX_NAME


# The family and its five POST routes. A route outside this tuple does not exist in the family.
FAMILY = "/remote/v1/"
ENROLL, HELLO, STATE, REKEY, LEAVE = (FAMILY + word for word in ("enroll", "hello", "state", "rekey", "leave"))
ROUTES = (ENROLL, HELLO, STATE, REKEY, LEAVE)

# The raw byte limit of each route's POST body, counted before parsing. These are the only size checks of the
# family: nothing measures a serialized body after projection.
ENROLL_BYTES = 4 * 1024
HELLO_BYTES = 16 * 1024
STATE_BYTES = 1024 * 1024
REKEY_BYTES = 4 * 1024
LEAVE_BYTES = 4 * 1024
BODY_LIMITS = {ENROLL: ENROLL_BYTES, HELLO: HELLO_BYTES, STATE: STATE_BYTES, REKEY: REKEY_BYTES, LEAVE: LEAVE_BYTES}

# The shared limits of the family. One site holds at most MAX_GRANTS grants, one grant at most
# MAX_CHATS_PER_GRANT chats, and at most MAX_SITE_CHATS chats belong to a site.
MAX_GRANTS = 8
MAX_CHATS_PER_GRANT = 16
MAX_SITE_CHATS = 32
MAX_EVENTS = 80  # the events one projected snapshot may carry, the most recent ones
READ_DEADLINE_SECONDS = 10
CONNECTOR_TIMEOUT_SECONDS = 35
PRESENCE_SECONDS = 40
SNAPSHOT_SECONDS = 1
MAX_CONNECTIONS = 32
MAX_CONNECTIONS_PER_PEER = 8
MAX_CONNECTIONS_PER_HOST = 4
AUTH_FAILURES_PER_PEER = 5  # per minute, for one peer
AUTH_FAILURES_PER_SITE = 30  # per minute, for the whole site
HELLOS_PER_HOST = 6  # per window below
HELLO_WINDOW_SECONDS = 10 * 60
ENROLL_WINDOW_SECONDS = 10 * 60  # an enrollment lives ten minutes
KEY_ROTATION_SECONDS = 30 * 24 * 3600  # a key rotates every thirty days

# The protocols the family speaks. Negotiation takes the highest supported number in the intersection of the
# two ranges; today there is only one.
SUPPORTED_PROTOCOLS = (1,)
MAX_PROTOCOL_NUMBER = 65535

# The words an answer may carry. `invalid_request` is the one generic shape error, and `retry_after` (in seconds)
# is the one field a refusal may add to its word.
ERRORS = ("invalid_request", "remote_auth_refused", "chat_not_bound", "unknown_route", "stale_epoch",
          "chat_limit", "body_too_large", "upgrade_required", "rate_limited", "console_busy")
SHAPE_ERROR = "invalid_request"
RETRY_AFTER = "retry_after"

# A code or a key is 32 bytes as 64 lower-case hex digits; an epoch is 16 bytes as 32 of them.
KEY64 = re.compile(r"[0-9a-f]{64}")
HOST_ID = re.compile(r"h[0-9a-f]{12}")
EPOCH32 = re.compile(r"[0-9a-f]{32}")

MAX_RELEASE = 64  # a release string is bounded printable text
MAX_STATUS = 64  # a measured status or phase word
MAX_EVENT_ID = 128  # a stable event ID
MAX_EVENT_WORD = 64  # an event kind or role word
MAX_UNIX = 253_402_300_799  # the year 9999: the far end of a bounded Unix time
MAX_N = 2 ** 64 - 1  # the far end of a bounded nonnegative 64-bit counter
DIRECTIONS = ("sent", "received")  # the event directions a projection may keep
EVENT_FLAGS = ("tool_result", "failed", "turn_boundary", "mid_turn")  # the safe turn and tool marks


class Refused(ValueError):
    """A refusal of the family: one error word, and for `rate_limited` the seconds to wait. Never a value of the
    request: an answer repeats the word only."""

    def __init__(self, error, retry_after=None):
        if error not in ERRORS:
            raise ValueError(f"An error word of the family is one of: {', '.join(ERRORS)}")
        super().__init__(error)
        self.error = error
        self.retry_after = retry_after


def parse_body(raw, limit):
    """The JSON object of one raw POST body, within the route's byte limit. The limit counts the raw bytes and is
    checked first. A refusal is `body_too_large` when the bytes are over the limit, and the generic shape error
    when they are not bytes, not UTF-8, not one object, hold a repeated key or a number that is not finite."""
    if not isinstance(raw, (bytes, bytearray)):
        raise Refused(SHAPE_ERROR)
    if len(raw) > limit:
        raise Refused("body_too_large")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(SHAPE_ERROR) from None
    try:
        body = json.loads(text, object_pairs_hook=_unique_pairs, parse_constant=_not_a_number,
                          parse_float=_finite_float)
    except (ValueError, RecursionError):
        raise Refused(SHAPE_ERROR) from None
    return _object(body)


def _unique_pairs(pairs):
    """One object of `json.loads`, refusing a repeated key at every depth."""
    seen = set()
    for key, _ in pairs:
        if key in seen:
            raise ValueError("A repeated key")
        seen.add(key)
    return dict(pairs)


def _not_a_number(name):
    """`json.loads` calls this for NaN and Infinity: a number of the family is always finite."""
    raise ValueError(f"A number that is not finite: {name}")


def _finite_float(text):
    """`json.loads` calls this for a number with a fraction or an exponent. A decimal that overflows a float
    becomes inf without any callback of its own, so the family checks it here: a number of the family is always
    finite, and a literal that is not is refused like NaN."""
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("A number that is not finite")
    return number


def negotiate(low, high):
    """The highest supported protocol number in the intersection of the two ranges, or None when they do not
    meet. Both ends are the caller's checked integers."""
    shared = [number for number in SUPPORTED_PROTOCOLS if low <= number <= high]
    return max(shared, default=None)


def agree(low, high):
    """The protocol both sides speak, or a `Refused` of `upgrade_required` when they have none in common."""
    number = negotiate(low, high)
    if number is None:
        raise Refused("upgrade_required")
    return number


def validate_enroll(body):
    """The checked body of an enrollment: a code and an optional key of 64 lower-case hex digits, a provider from
    the registry, a label of safe display text, a bounded printable release, and the protocol span as
    `{"low": ..., "high": ...}`. Whether the host is already enrolled is the auth's business, not this
    validator's: it checks the shape only."""
    body = _object(body)
    code = _hex(_require(body, "code"), KEY64)
    provider = _provider(_require(body, "provider"))
    label = _label(_require(body, "label"))
    release = _release(_require(body, "release"))
    checked = {"code": code, "provider": provider, "label": label, "release": release,
               "protocol": _span(_require(body, "protocol"))}
    if "key" in body:
        checked["key"] = _hex(body["key"], KEY64)
    return checked


def validate_hello(body):
    """The checked body of a hello: the protocol span, the release, the 32-hex-digit epoch, a bounded integer
    Unix `now`, and at most `MAX_CHATS_PER_GRANT` chats of `{id, provider, ready, wake, owner_alive}`, each
    boolean. More chats than the grant holds is `chat_limit`, not a shape error."""
    body = _object(body)
    protocol = _span(_require(body, "protocol"))
    release = _release(_require(body, "release"))
    epoch = _hex(_require(body, "epoch"), EPOCH32)
    now = _whole(_require(body, "now"), 0, MAX_UNIX)
    chats = _require(body, "chats")
    if not isinstance(chats, list):
        raise Refused(SHAPE_ERROR)
    if len(chats) > MAX_CHATS_PER_GRANT:
        raise Refused("chat_limit")
    checked = []
    for chat in chats:
        row = _object(chat)
        checked.append({"id": _chat(_require(row, "id")), "provider": _provider(_require(row, "provider")),
                        "ready": _flag(_require(row, "ready")), "wake": _flag(_require(row, "wake")),
                        "owner_alive": _flag(_require(row, "owner_alive"))})
    if len({row["id"] for row in checked}) != len(checked):
        raise Refused(SHAPE_ERROR)
    return {"protocol": protocol, "release": release, "epoch": epoch, "now": now, "chats": checked}


def validate_state(body):
    """The checked body of a state: the chat, the epoch, a nonnegative bounded 64-bit counter, whether its owner
    is alive, and the snapshot as the view-only projection of `project_snapshot`. The raw bound of the route is
    the only size check here: the projection is never measured against a limit again."""
    body = _object(body)
    chat = _chat(_require(body, "chat"))
    epoch = _hex(_require(body, "epoch"), EPOCH32)
    n = _whole(_require(body, "n"), 0, MAX_N)
    owner_alive = _flag(_require(body, "owner_alive"))
    snapshot = project_snapshot(_object(_require(body, "snapshot")))
    return {"chat": chat, "epoch": epoch, "n": n, "owner_alive": owner_alive, "snapshot": snapshot}


def validate_rekey(body):
    """The checked body of a rekey: one new key of 64 lower-case hex digits."""
    body = _object(body)
    return {"new_key": _hex(_require(body, "new_key"), KEY64)}


def validate_leave(body):
    """The checked body of a leave: the chat it leaves."""
    body = _object(body)
    return {"chat": _chat(_require(body, "chat"))}


def project_snapshot(snapshot):
    """Return the bounded display fields that can cross the remote connection."""
    snapshot = _object(snapshot)
    events = _require(snapshot, "events")
    if not isinstance(events, list):
        raise Refused(SHAPE_ERROR)
    shown = [project_event(event) for event in events[-MAX_EVENTS:]]
    if len({event["id"] for event in shown}) != len(shown):
        raise Refused(SHAPE_ERROR)
    status = _shown(_require(snapshot, "status"), MAX_STATUS)
    phase = snapshot.get("phase")
    if phase is not None and (not isinstance(phase, str) or phase not in ("idle", "busy")):
        raise Refused(SHAPE_ERROR)
    return {"status": status, "phase": phase, "send": False,
            "pending": [], "delivery": None, "events": shown}


def project_event(event):
    """Retain display fields and stable IDs from one event."""
    event = _object(event)
    identifier = _require(event, "id")
    if not isinstance(identifier, str) or not 0 < len(identifier) <= MAX_EVENT_ID or not identifier.isprintable():
        raise Refused(SHAPE_ERROR)
    shown = {"id": identifier,
             "kind": _shown(_require(event, "kind"), MAX_EVENT_WORD),
             "role": _shown(_require(event, "role"), MAX_EVENT_WORD),
             "text": _shown(_require(event, "text"), MAX_TEXT)}
    if "timestamp" in event:
        shown["timestamp"] = _whole(event["timestamp"], 0, MAX_UNIX)
    for flag in EVENT_FLAGS:
        if flag in event:
            shown[flag] = _flag(event[flag])
    if "direction" in event:
        if event["direction"] not in DIRECTIONS:
            raise Refused(SHAPE_ERROR)
        shown["direction"] = event["direction"]
    return shown


def _span(value):
    span = _object(value)
    low = _whole(_require(span, "low"), 1, MAX_PROTOCOL_NUMBER)
    high = _whole(_require(span, "high"), low, MAX_PROTOCOL_NUMBER)
    return {"low": low, "high": high}


def _object(value):
    if not isinstance(value, dict):
        raise Refused(SHAPE_ERROR)
    return value


def _require(body, key):
    if key not in body:
        raise Refused(SHAPE_ERROR)
    return body[key]


def _flag(value):
    if type(value) is not bool:
        raise Refused(SHAPE_ERROR)
    return value


def _whole(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Refused(SHAPE_ERROR)
    return value


def _hex(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(SHAPE_ERROR)
    return value


def _provider(value):
    if not isinstance(value, str) or value not in PROVIDERS:
        raise Refused(SHAPE_ERROR)
    return value


def _chat(value):
    return _hex(value, LINK_ID)


def _label(value):
    """The same shape as a registration label: printable text with no outer spaces, within the site limit."""
    if (not isinstance(value, str) or not 0 < len(value) <= MAX_NAME or value != value.strip()
            or not value.isprintable()):
        raise Refused(SHAPE_ERROR)
    return value


def _release(value):
    if not isinstance(value, str) or not 0 < len(value) <= MAX_RELEASE or not value.isprintable():
        raise Refused(SHAPE_ERROR)
    return value


def _shown(value, limit):
    """Text that is only shown, sanitized through the repository's own limits."""
    if not isinstance(value, str):
        raise Refused(SHAPE_ERROR)
    return display_text(value, limit)
