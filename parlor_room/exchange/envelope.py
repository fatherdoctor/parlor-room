"""The envelope of the exchange room: build, check value, chunk line format, parse and shape
(docs/designs/v05-exchange-room.md, sections 3.2, 3.6 steps 5 and 6, and 3.10).

Pure functions: no clock, no file, no table, no socket. Every shared name comes from `records.py`.

    offer = build(send, payload)                        # records.Offer(origin, epoch, n, line, mac)
    reading = read(send, pair, *offer)                  # reading.verdict is None: good so far
    raw = chunk_line(offer.line, offer.mac)             # b"<mac> <line>\n", one line of a chunk file
    reading = read_chunk_line(send, pair, origin, epoch, n, raw)

`send` is the send value of the envelope's origin for its epoch (section 3.3; `keys.py` makes it). The
caller says which pair, origin, epoch and number it expects, and the bytes must say the same.

The order of `read` is fixed: the size, then the check value over the bytes as they arrived, and only then
the JSON parse. There is no public way to parse a line without its check. Nothing is put into a canonical
form: the bytes that `build` made are the bytes that are checked, stored and sent.
"""

import hashlib
import hmac
import json
from typing import NamedTuple

from . import records


SEND_BYTES = hashlib.sha256().digest_size      # a send value is one HMAC-SHA256 result: 32 bytes


class EnvelopeError(ValueError):
    """A payload that is no envelope, or bytes that are no chunk line. `verdict` is the word of section 3.6
    that fits. The text never holds a part of the payload or of the send value."""

    def __init__(self, verdict):
        super().__init__(f"Not an envelope of the exchange room ({verdict})")
        self.verdict = verdict


class Reading(NamedTuple):
    """What `read` found. `verdict` is None for an envelope that is good up to step 6 of section 3.6, else
    one of `too_large`, `bad_mac`, `newer_format`, `unknown_type`, `unknown_kind` and `shape`.

    `payload` is there only without a verdict. `type`, `sender` and `sent` are for the row of
    `exchange_seen`, also of a refused envelope: a known type word, a crossing ID of a `message` and a
    whole number, or None. They never hold free text of the partner."""

    verdict: object
    payload: object = None
    type: object = None
    sender: object = None
    sent: object = None


# --- The check value (3.2) ---
#
# Adapted from relayledger, src/relayledger/signing.py: validate_secret, sign and verify.
# Source: https://github.com/ABRJrocks/relayledger/blob/5897e24de2707c3a0414e206e425e8d3e75f2277/src/relayledger/signing.py
# Commit: 5897e24de2707c3a0414e206e425e8d3e75f2277. License: MIT. Notice and the list of changes:
# notices/exchange-envelope.txt.

def _send_checked(send):
    if not isinstance(send, bytes) or len(send) != SEND_BYTES:
        raise ValueError(f"The send value of an origin is {SEND_BYTES} bytes")


def check_value(send, line):
    """The check value of line 1 under the send value of its origin, as 64 lowercase hex digits."""
    _send_checked(send)
    if not isinstance(line, bytes) or len(line) > records.MAX_LINE:
        raise EnvelopeError("too_large")
    return hmac.new(send, records.MAC_LABEL + line, hashlib.sha256).hexdigest()


def verified(send, line, mac):
    """True when `mac` is the check value of exactly these bytes. Nothing of `line` is parsed."""
    _send_checked(send)
    if not isinstance(line, bytes) or len(line) > records.MAX_LINE or not isinstance(mac, str):
        return False
    if records.MAC.fullmatch(mac) is None:
        return False
    expected = hmac.new(send, records.MAC_LABEL + line, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, mac)

# --- End of the adapted part ---


# --- The shape of each field (3.2) ---

def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _from(low):
    return lambda value: _whole(value) and value >= low


def _like(pattern):
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _object(value, names):
    return isinstance(value, dict) and set(value) == set(names)


def _list(check, most=None):
    return lambda value: (isinstance(value, list) and (most is None or len(value) <= most)
                          and all(check(item) for item in value))


def _is_text(value):
    return isinstance(value, str)


def _is_flag(value):
    return isinstance(value, bool)


def _is_epoch(value):
    return _whole(value) and 1 <= value <= records.MAX_EPOCH


def _is_label(value):
    return (isinstance(value, str) and 1 <= len(value) <= records.MAX_LABEL and value.strip() != ""
            and value.isprintable())


def _is_body(value):
    """The room's own check: not blank, bounded, printable characters with newline and tab."""
    return (isinstance(value, str) and value.strip() != "" and len(value) <= records.MAX_BODY
            and all(char.isprintable() or char in "\n\t" for char in value))


def _is_place(value):
    return _object(value, records.POSITION_FIELDS) and _is_epoch(value["epoch"]) and _from(0)(value["n"])


def _is_envelope(value):
    """The place of one envelope: its number is from 1."""
    return _is_place(value) and value["n"] >= 1


def _is_proposal(value):
    return (_object(value, records.ROSTER_CONFIRMED_FIELDS) and _like(records.CROSSING_ID)(value["id"])
            and _from(1)(value["rev"]))


def _is_member(value):
    return (_object(value, records.ROSTER_MEMBER_FIELDS) and value["role"] in records.MEMBER_ROLES
            and _like(records.CROSSING_ID)(value["id"]) and _from(1)(value["rev"])
            and (value["handle"] is None and value["role"] == "operator"
                 or _like(records.ROOM_HANDLE)(value["handle"])
                 and value["handle"] not in records.RESERVED_HANDLES)
            and _is_text(value["name"])
            and all(value[name] is None or _is_text(value[name])
                    for name in ("look", "kind", "provider", "model")))


def _is_answered(value):
    return (_object(value, records.FOR_FIELDS) and _like(records.SITE_ID)(value["origin"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_reference(value):
    return (_object(value, records.REF_FIELDS) and _like(records.REF_KIND)(value["kind"])
            and _like(records.REF_ID)(value["id"]))


def _is_withheld(value):
    return _object(value, ("withheld",)) and value["withheld"] is True


def _is_outcome(value):
    return _object(value, ("state", "key")) and value["state"] == "uncertain" and _is_text(value["key"])


def _is_refusal(value):
    return (_object(value, records.NOT_TAKEN_FIELDS) and _is_text(value["why"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_counts(value):
    return isinstance(value, dict) and all(_from(0)(count) for count in value.values())


def _is_takes(value):
    return value is None or (_is_counts(value) and set(value) <= set(records.TAKES_FIELDS))


FIELD_CHECKS = {
    "hello": {"label": _is_label, "site_slug": _like(records.SITE_SLUG), "release": _is_text,
              "formats": _list(_whole), "features": _list(_is_text), "confirmed": _is_flag,
              "prev_last": _from(0)},
    "roster": {"members": _list(_is_member, records.ROSTER_PEOPLE), "confirmed": _list(_is_proposal),
               "takes": _is_takes},
    "message": {"sender": _like(records.CROSSING_ID), "msg_id": _like(records.MSG_ID), "kind": _is_text,
                "body": _is_body, "seen": _is_place, "for": _is_answered, "ref": _is_reference,
                "image": _is_withheld, "outcome": _is_outcome},
    "receipt": {"through": _is_place, "not_taken": _list(_is_refusal, records.RECEIPT_NOT_TAKEN),
                "listed_from": _is_place, "counts": _is_counts},
    "tombstone": {"target": _is_envelope},
    "checkpoint": {"oldest": _is_envelope},
    "gone": {},
}


# --- Line 1 as JSON (3.2, step 6 of 3.6) ---

def _once(pairs):
    """An object of line 1. A name that comes twice is refused: two readers could take different ones."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name twice")
    return found


def _no_constant(word):
    raise ValueError("no number")


def _loads(line):
    """The JSON value of line 1. Everything else is a ValueError: bytes that are no UTF-8, a name twice, NaN
    and Infinity, half a surrogate pair (text that no UTF-8 file can hold) and nesting without end."""
    try:
        payload = json.loads(line.decode("utf-8"), object_pairs_hook=_once, parse_constant=_no_constant)
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except RecursionError:
        raise ValueError("nested too deep") from None
    return payload


def _forbidden(value):
    """True when a forbidden name is in this value, at any depth."""
    if isinstance(value, dict):
        return any(name in records.FORBIDDEN_FIELDS or _forbidden(item) for name, item in value.items())
    if isinstance(value, list):
        return any(_forbidden(item) for item in value)
    return False


def _has_forbidden(payload):
    """True when a forbidden name is anywhere in line 1 but inside the free object `x`."""
    try:
        return _forbidden({name: item for name, item in payload.items() if name != records.FREE_FIELD})
    except RecursionError:
        return True


def _shape(pair, origin, epoch, n, line):
    """Step 6: `(verdict or None, payload or None)`. The payload is None while the header is not good.
    Only for bytes whose check value passed, and for the bytes that `build` just made."""
    try:
        payload = _loads(line)
    except ValueError:
        return "shape", None
    if not isinstance(payload, dict) or not _whole(payload.get("v")) or payload["v"] < 1:
        return "shape", None
    if payload["v"] > records.CONTRACT_VERSION:
        return "newer_format", None
    header = tuple(payload.get(name) for name in ("pair", "origin", "epoch", "n"))
    if (b"\n" in line or b"\r" in line
            or not _like(records.PAIR_ID)(header[0]) or not _like(records.SITE_ID)(header[1])
            or not _is_epoch(header[2]) or not _from(1)(header[3]) or header != (pair, origin, epoch, n)
            or not set(records.ENVELOPE_FIELDS) <= set(payload) or _has_forbidden(payload)):
        return "shape", None
    if (not isinstance(payload["type"], str) or not _from(0)(payload["sent"])
            or not isinstance(payload.get(records.FREE_FIELD, {}), dict)):
        return "shape", None
    if payload["type"] not in records.TYPE_FIELDS:
        return "unknown_type", payload
    required, optional = records.TYPE_FIELDS[payload["type"]]
    names = set(payload) - set(records.ENVELOPE_FIELDS) - {records.FREE_FIELD}
    if not set(required) <= names or names - set(required) - set(optional):
        return "shape", payload
    if (payload["type"] == "message" and isinstance(payload["kind"], str)
            and payload["kind"] not in records.MESSAGE_KINDS):
        return "unknown_kind", payload
    checks = FIELD_CHECKS[payload["type"]]
    if (not all(checks[name](payload[name]) for name in names)
            or payload["type"] == "roster" and len(line) > records.ROSTER_BYTES):
        return "shape", payload
    if payload["type"] == "tombstone" and payload["target"]["epoch"] > payload["epoch"]:
        return "shape", payload
    return None, payload


def _reading(verdict, payload):
    if payload is None:
        return Reading(verdict)
    kind = payload["type"] if payload["type"] in records.TYPE_FIELDS else None
    sender = payload.get("sender") if kind == "message" else None
    return Reading(verdict, payload if verdict is None else None, kind,
                   sender if _like(records.CROSSING_ID)(sender) else None, payload["sent"])


# --- Build and read ---

def build(send, payload):
    """Line 1 and its check value for one payload, as a `records.Offer`. The payload must be a whole
    envelope of section 3.2: a name outside the table of its type, a forbidden name, an unknown type or kind
    and a higher `v` raise `EnvelopeError`, and so does a line over `MAX_LINE`. So what this site sends is
    what the partner's `read` takes."""
    _send_checked(send)
    if not isinstance(payload, dict):
        raise EnvelopeError("shape")
    try:
        line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise EnvelopeError("shape") from None
    if len(line) > records.MAX_LINE:
        raise EnvelopeError("too_large")
    verdict, _ = _shape(payload.get("pair"), payload.get("origin"), payload.get("epoch"), payload.get("n"), line)
    if verdict is not None:
        raise EnvelopeError(verdict)
    return records.Offer(payload["origin"], payload["epoch"], payload["n"], line, check_value(send, line))


def read(send, pair, origin, epoch, n, line, mac, *, own_slug=None):
    """One envelope as it arrived, against the pair, origin, epoch and number that the caller expects.

    The size comes first, then the check value over the exact bytes, then the parse: a broken line with a
    wrong check value answers `bad_mac` and is never parsed. With `own_slug`, a `hello` that states this
    site's own slug is `shape` (section 3.3)."""
    _send_checked(send)
    if not isinstance(line, bytes):
        return Reading("bad_mac")
    if len(line) > records.MAX_LINE:
        return Reading("too_large")
    if not verified(send, line, mac):
        return Reading("bad_mac")
    reading = _reading(*_shape(pair, origin, epoch, n, line))
    if (reading.verdict is None and own_slug is not None and reading.type == "hello"
            and reading.payload["site_slug"] == own_slug):
        return reading._replace(verdict="shape", payload=None)
    return reading


# --- The chunk line (3.2, 3.10) ---

def chunk_line(line, mac):
    """One line of a chunk file: 64 hex digits, one space, the exact bytes of line 1, one newline."""
    if not isinstance(line, bytes) or len(line) > records.MAX_LINE:
        raise EnvelopeError("too_large")
    if not _like(records.MAC)(mac) or b"\n" in line or b"\r" in line:
        raise EnvelopeError("shape")
    return mac.encode("ascii") + b" " + line + b"\n"


def split_chunk_line(raw):
    """`(line, mac)` of one chunk line with its newline. It checks the form only, never the check value.
    Bytes over the ceiling raise `EnvelopeError` with `too_large`; bytes of another form with `bad_mac`,
    because no check value can be read from them."""
    if not isinstance(raw, bytes):
        raise EnvelopeError("bad_mac")
    if len(raw) > records.MAX_CHUNK_LINE:
        raise EnvelopeError("too_large")
    line = raw[records.MAC_HEX + 1:-1]
    try:
        mac = raw[:records.MAC_HEX].decode("ascii")
    except UnicodeDecodeError:
        raise EnvelopeError("bad_mac") from None
    if (not raw.endswith(b"\n") or raw[records.MAC_HEX:records.MAC_HEX + 1] != b" "
            or records.MAC.fullmatch(mac) is None or b"\n" in line or b"\r" in line):
        raise EnvelopeError("bad_mac")
    return line, mac


def read_chunk_line(send, pair, origin, epoch, n, raw, *, own_slug=None):
    """`read` for one line of a chunk file. A line of another form answers as `split_chunk_line` says."""
    _send_checked(send)
    try:
        line, mac = split_chunk_line(raw)
    except EnvelopeError as error:
        return Reading(error.verdict)
    return read(send, pair, origin, epoch, n, line, mac, own_slug=own_slug)
