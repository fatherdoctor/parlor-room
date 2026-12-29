"""Access file fields, upgrades and validation."""

import hashlib
import json
import re
import time
from datetime import date, datetime, timezone

from . import access_history
from .access_history import ROLES, _identifier, _label, _number, _touch
from .challenges import LINK_PURPOSES, LINK_TRIES, TERMINAL


SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_DEVICES = 4
MAX_ACCOUNTS = 16
MAX_PASSKEYS = 8
MODES = ("link", "passkey")
RECORD_FIELDS = {"schema", "sign_in", "accounts", "invitations", "devices", "passkeys", "acts", "reports"}
LINK_FIELDS = {"account", "revision", "digest", "expires", "purpose", "by", "failed"}
DEVICE_FIELDS = {"account", "revision", "digest", "expires", "id", "issued", "last_used_day", "passkey"}
V2_FIELDS = {"invitations": LINK_FIELDS - {"purpose", "by", "failed"},
             "devices": DEVICE_FIELDS - {"passkey"}}
V03_FIELDS = {"sessions", "enroll", "expires"}  # The file of 0.3: the sessions, and with or without the open link.
PASSKEY_FIELDS = {"id", "account", "revision", "label", "algorithm", "key", "count", "backup_eligible", "backed_up",
                  "made", "last_used_day", "by"}
KEY_FIELDS = {-7: {"x", "y"}, -257: {"n", "e"}}  # ES256 and RS256, as `passkey.registration` gives them.
# The devices that a passkey or a sign-in can be named after: the readable name and the kind. A row of a passkey or of
# a device may hold `seen`, one key of this table, and nothing else of what a browser said. A row without it, as every
# row of 0.4.0 and of the first beta of 0.5, has no name. A new session can also record that the device is unknown.
SEEN = {"windows": ("Windows PC", "computer"), "mac": ("Mac", "computer"), "linux": ("Linux computer", "computer"),
        "android-phone": ("Android phone", "phone"), "android-tablet": ("Android tablet", "tablet"),
        "iphone": ("iPhone", "phone"), "ipad": ("iPad", "tablet")}
UNKNOWN_DEVICE = "unknown"


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field")
    return result


def _fields(row, fields):
    """Check the row fields and allow the unknown marker only on a session."""
    return (isinstance(row, dict) and set(row) - {"seen"} == fields
            and ("seen" not in row or isinstance(row["seen"], str)
                 and (row["seen"] in SEEN or fields == DEVICE_FIELDS and row["seen"] == UNKNOWN_DEVICE)))


def _is_day(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def _maker(by):
    """Who made a link, a passkey or the mode: the terminal, or the account, session and passkey of a touch."""
    return by == TERMINAL or _touch(by)


def _of_account(row, accounts):
    """Whether the row names a known account and a revision that this account has had."""
    who = row["account"]
    return (isinstance(who, str) and who in accounts and type(row["revision"]) is int
            and 1 <= row["revision"] <= accounts[who]["revision"])


def _session_of_03(row):
    """One session of the file of 0.3: the digest of its cookie and the time the sign-in ends, and nothing else."""
    return (isinstance(row, dict) and set(row) == {"session", "expires"}
            and isinstance(row["session"], str) and re.fullmatch("[0-9a-f]{64}", row["session"])
            and _number(row["expires"]))


def _from_03(record):
    """The access file of 0.3 in the form of version 3, or it unchanged when it is no such file: no field of it names
    a version. The sessions are the browsers that are signed in; each one that has not expired becomes one device of
    the one owner that `parlor-room key` makes for a file without accounts: its digest stays, so the cookie of that
    browser goes on working, and its id comes from the digest, so it is the same at each read. `issued` is the old
    `expires` less 30 days, and `expires` is that plus `SESSION_SECONDS`, which `_valid` compares exactly. A row that
    is wrong or expired is left out; of more than four, the four that end last stay. The open link, `enroll` with its
    `expires`, is dropped: it lived ten minutes. A file with no session left stays as it is: the page asks for a
    link."""
    if not isinstance(record, dict) or "sessions" not in record or not isinstance(record["sessions"], list):
        return record
    if set(record) - V03_FIELDS:
        return record  # Any other field: the file is no record of 0.3.
    if set(record) != {"sessions"}:
        # The open link: its digest and its time. A half of it is no such file.
        if (set(record) != V03_FIELDS or not isinstance(record["enroll"], str)
                or not re.fullmatch("[0-9a-f]{64}", record["enroll"]) or not _number(record["expires"])):
            return record
    now = time.time()
    live = sorted((row for row in record["sessions"] if _session_of_03(row) and row["expires"] > now),
                  key=lambda row: row["expires"], reverse=True)[:MAX_DEVICES]
    if not live:
        return record
    # Reading writes nothing, so the id must be the same at each read: a request compares two looks at its cookie. It
    # comes from all the rows, not from the live ones, so it also stays when one of them expires.
    owner = {"id": digest(json.dumps(record["sessions"]))[:12], "label": "Owner", "role": "owner",
             "enabled": True, "revision": 1, "mail": []}
    devices = []
    for row in live:
        issued = row["expires"] - SESSION_SECONDS
        devices.append({"id": digest(row["session"])[:12], "account": owner["id"], "revision": 1,
                        "digest": row["session"], "issued": issued, "expires": issued + SESSION_SECONDS,
                        "last_used_day": _day(now), "passkey": None})
    return {"schema": 3, "sign_in": {"mode": "link", "changed": now, "by": TERMINAL}, "accounts": [owner],
            "invitations": [], "devices": devices, "passkeys": [], "acts": [], "reports": []}


def _upgraded(record):
    """An old record in the form of version 3: the mode `link`, no passkey, and each link a `session` link of the
    terminal. A version-2 record gains these; a file of 0.3 goes to `_from_03`, which keeps each browser signed in.
    So the update changes no sign-in, and the first write stores version 3. Any other record stays as it is."""
    # The history and the reports came to version 3 before its release (0.4), so the number stays: a record without
    # one of them has none.
    if (isinstance(record, dict) and RECORD_FIELDS - {"acts", "reports"} <= set(record) < RECORD_FIELDS
            and record["schema"] == 3):
        return {"acts": [], "reports": [], **record}
    if (not isinstance(record, dict) or set(record) != {"schema", "accounts", "invitations", "devices"}
            or type(record["schema"]) is not int or record["schema"] != 2
            or not all(isinstance(record[kind], list)
                       and all(isinstance(row, dict) and set(row) == fields for row in record[kind])
                       for kind, fields in V2_FIELDS.items())):
        return _from_03(record)
    return {**record, "schema": 3, "sign_in": {"mode": "link", "changed": time.time(), "by": TERMINAL}, "passkeys": [],
            "acts": [], "reports": [],
            "invitations": [{**row, "purpose": "session", "by": TERMINAL, "failed": 0} for row in record["invitations"]],
            "devices": [{**row, "passkey": None} for row in record["devices"]]}


def _valid(record):
    """Check every row before trusting even one digest. An unknown mode or purpose refuses the whole file."""
    if (not isinstance(record, dict) or set(record) != RECORD_FIELDS
            or type(record["schema"]) is not int or record["schema"] != 3):
        return False
    sign_in = record["sign_in"]
    if (not isinstance(sign_in, dict) or set(sign_in) != {"mode", "changed", "by"}
            or sign_in["mode"] not in MODES or not _number(sign_in["changed"]) or not _maker(sign_in["by"])):
        return False
    accounts = {}
    rows = record["accounts"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ACCOUNTS:
        return False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "label", "role", "enabled", "revision", "mail"}:
            return False
        mail = row["mail"]
        if (not _identifier(row["id"]) or row["id"] in accounts or not _label(row["label"])
                or row["role"] not in ROLES or type(row["enabled"]) is not bool
                or type(row["revision"]) is not int or row["revision"] < 1
                or not isinstance(mail, list) or not all(map(_identifier, mail)) or len(set(mail)) != len(mail)):
            return False
        accounts[row["id"]] = row
    if not any(row["enabled"] and row["role"] == "owner" for row in rows):
        return False

    passkeys, held = set(), {}
    if not isinstance(record["passkeys"], list):
        return False
    for row in record["passkeys"]:
        if not _fields(row, PASSKEY_FIELDS):
            return False
        key, algorithm = row["key"], row["algorithm"]
        if (not _identifier(row["id"]) or len(row["id"]) > 1364 or row["id"] in passkeys
                or not _of_account(row, accounts) or not _label(row["label"])
                or type(algorithm) is not int or not isinstance(key, dict) or set(key) != KEY_FIELDS.get(algorithm)
                or not all(map(_identifier, key.values()))
                or type(row["count"]) is not int or not 0 <= row["count"] < 2 ** 32
                or type(row["backup_eligible"]) is not bool or type(row["backed_up"]) is not bool
                or row["backed_up"] and not row["backup_eligible"]
                or not _number(row["made"]) or not _is_day(row["last_used_day"]) or not _maker(row["by"])):
            return False
        passkeys.add(row["id"])
        held[row["account"]] = held.get(row["account"], 0) + 1
        if held[row["account"]] > MAX_PASSKEYS:
            return False

    if (not access_history.valid(record["acts"], accounts)
            or not access_history.valid_reports(record["reports"], accounts)):
        return False

    digests = set()
    device_ids = set()
    for kind, limit, fields in (("invitations", 1, LINK_FIELDS), ("devices", MAX_DEVICES, DEVICE_FIELDS)):
        counts = {}
        if not isinstance(record[kind], list):
            return False
        for row in record[kind]:
            # Only a device says where it was seen: a link is of no browser.
            if not isinstance(row, dict) or (set(row) != fields if kind == "invitations" else not _fields(row, fields)):
                return False
            who, value = row["account"], row["digest"]
            if (not _of_account(row, accounts)
                    or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                    or value in digests or not _number(row["expires"])):
                return False
            digests.add(value)
            counts[who] = counts.get(who, 0) + 1
            if counts[who] > limit:
                return False
            if kind == "invitations":
                if (row["purpose"] not in LINK_PURPOSES or not _maker(row["by"])
                        or type(row["failed"]) is not int or not 0 <= row["failed"] <= LINK_TRIES):
                    return False
            else:
                # A device may name a passkey that is gone: such a device has ended, as `_active` says.
                if (not _identifier(row["id"]) or row["id"] in device_ids
                        or not _number(row["issued"])
                        or row["expires"] != row["issued"] + SESSION_SECONDS
                        or not _is_day(row["last_used_day"])
                        or row["passkey"] is not None and not _identifier(row["passkey"])):
                    return False
                device_ids.add(row["id"])
    return True


def _day(now):
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()
