"""Private pairing storage and the terminal invitation protocol (design 3.3).

Only the owner-side code may read record(). Keep the pairing lock across any
room transaction that depends on the record, taking the room writer first.
"""

import base64
import copy
import hmac
import json
import os
import secrets
import stat
import time
from contextlib import contextmanager

from ..access import Access, _unique_fields
from . import records as r


_VALUE, _LOCAL = r.PAIR_FILE_PRIVATE
_INVITED, _ACCEPTED, _CONFIRMED, _CUT = r.PAIR_STATES
# `accepted` remembers which site accepted the first invitation and stays across a key change; older files omit it.
_OPTIONAL = (*r.PAIR_FILE_OPTIONAL, "accepted")


def _require(ok):
    if not ok:
        raise ValueError("exchange_state")


def _number(value, minimum=0):
    return type(value) is int and value >= minimum


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _slug(value):
    return _matches(r.SITE_SLUG, value) and value not in r.RESERVED_HANDLES


def _label(value):
    return isinstance(value, str) and 0 < len(value) <= r.MAX_LABEL and value.isprintable() and value.strip()


def _epoch(row):
    return (_number(row["epoch"], 1) and row["epoch"] <= r.MAX_EPOCH
            and _matches(r.MAC, row[_VALUE]))


def _identity(row):
    return (_matches(r.PAIR_ID, row["pair"]) and _matches(r.SITE_ID, row["site"])
            and _slug(row["site_slug"]) and _epoch(row))


def _validate(row):
    fields = set(r.PAIR_FILE_FIELDS)
    _require(isinstance(row, dict) and fields <= row.keys() <= fields.union(_OPTIONAL))
    _require(_number(row["schema"]) and row["schema"] == r.PAIR_FILE_SCHEMA and _identity(row)
             and _matches(r.MAC, row[_LOCAL]) and row[_LOCAL] != row[_VALUE]
             and row["state"] in r.PAIR_STATES and _number(row["revision"], 1)
             and _number(row["invited"]) and isinstance(row["closed"], list))
    if "accepted" in row:
        _require(type(row["accepted"]) is bool)
    if row["partner"] is None:
        _require(row["state"] in (_INVITED, _CUT) and row["partner_slug"] is row["partner_label"] is None)
    else:
        _require(_matches(r.SITE_ID, row["partner"]) and row["partner"] != row["site"]
                 and _slug(row["partner_slug"]) and row["partner_slug"] != row["site_slug"]
                 and _label(row["partner_label"]))
    if row["state"] in (_INVITED, _ACCEPTED):
        _require(row["epoch"] == 1)
    previous = 0
    for old in row["closed"]:
        _require(isinstance(old, dict) and old.keys() == set(r.PAIR_FILE_CLOSED_FIELDS)
                 and _epoch(old) and previous < old["epoch"] < row["epoch"] and _number(old["last"]))
        previous = old["epoch"]
    if "next" in row:
        change = row["next"]
        _require(row["state"] == _CONFIRMED and isinstance(change, dict)
                 and change.keys() == set(r.PAIR_FILE_NEXT_FIELDS) and _epoch(change)
                 and change["epoch"] == row["epoch"] + 1 and change["state"] in (_INVITED, _ACCEPTED)
                 and type(change["distrust"]) is bool and change[_VALUE] not in (row[_VALUE], row[_LOCAL]))


def _derive(value, label, pair, sites, epoch):
    _require(isinstance(value, bytes) and len(value) == r.PAIRING_BYTES and _matches(r.PAIR_ID, pair)
             and all(_matches(r.SITE_ID, site) for site in sites) and _number(epoch, 1) and epoch <= r.MAX_EPOCH)
    data = (pair + "".join(sorted(sites))).encode("ascii") + epoch.to_bytes(r.EPOCH_BYTES, "big")
    return hmac.digest(value, label + data, "sha256")


def send_key(value, pair, origin, epoch):
    return _derive(value, r.SEND_LABEL, pair, (origin,), epoch)


def check_digits(value, pair, site, partner, epoch):
    digest = _derive(value, r.CHECK_LABEL, pair, (site, partner), epoch)
    width = r.CHECK_DIGIT_GROUP
    size = width * r.CHECK_DIGIT_GROUPS
    digits = str(int.from_bytes(digest, "big")).zfill(size)[-size:]
    return " ".join(digits[i:i + width] for i in range(0, size, width))


def _json(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields,
                          parse_constant=lambda _: _require(False))
    except (ValueError, RecursionError):
        raise ValueError("exchange_state") from None


def _encode(row, label, now):
    active = row.get("next", row)
    invitation = dict(zip(r.INVITATION_FIELDS, (row["pair"], row["site"], row["site_slug"],
                                                active["epoch"], active[_VALUE], label,
                                                now + r.INVITATION_SECONDS)))
    data = json.dumps(invitation, separators=(",", ":")).encode()
    return r.INVITATION_PREFIX + base64.b32encode(data).decode().rstrip("=")


def _decode(text, now):
    _require(isinstance(text, str) and text.startswith(r.INVITATION_PREFIX) and len(text) <= r.MAX_LINE)
    body = text[len(r.INVITATION_PREFIX):]
    try:
        data = base64.b32decode(body + "=" * (-len(body) % 8))
    except ValueError:
        raise ValueError("exchange_state") from None
    _require(base64.b32encode(data).decode().rstrip("=") == body)
    row = _json(data)
    _require(isinstance(row, dict) and row.keys() == set(r.INVITATION_FIELDS) and _identity(row)
             and _label(row["label"]) and _number(row["expires"])
             and now < row["expires"] <= now + r.INVITATION_SECONDS)
    return row


def _hello(row, offer):
    """Verify the unpinned origin before trusting any fields of its first line."""
    origin, epoch, n, line, mac = offer
    if not _matches(r.SITE_ID, origin) or origin == row["site"]:
        return "origin", None
    if not isinstance(line, bytes):
        return "shape", None
    if len(line) > r.MAX_LINE:
        return "too_large", None
    if not _number(epoch) or epoch != row["epoch"]:
        return "epoch_closed", None
    if not _number(n) or n != 1:
        return "gap", None
    send = send_key(bytes.fromhex(row[_VALUE]), row["pair"], origin, epoch)
    if not _matches(r.MAC, mac) or not hmac.compare_digest(
            hmac.new(send, r.MAC_LABEL + line, "sha256").hexdigest(), mac):
        return "bad_mac", None
    try:
        payload = _json(line)
    except ValueError:
        return "shape", None
    if not isinstance(payload, dict) or not _number(payload.get("v"), 1):
        return "shape", None
    if payload["v"] > r.CONTRACT_VERSION:
        return "newer_format", None
    if payload.get("type") != "hello":
        return "unpaired", None
    required, optional = r.TYPE_FIELDS["hello"]
    fields = set(r.ENVELOPE_FIELDS).union(required)
    if (not fields <= payload.keys() <= fields.union(optional, (r.FREE_FIELD,))
            or b"\n" in line or b"\r" in line or not isinstance(payload.get(r.FREE_FIELD, {}), dict)
            or payload["pair"] != row["pair"] or payload["origin"] != origin
            or not _number(payload["epoch"]) or payload["epoch"] != epoch
            or not _number(payload["n"]) or payload["n"] != n or not _number(payload["sent"])
            or not _label(payload["label"]) or not _slug(payload["site_slug"])
            or payload["site_slug"] == row["site_slug"] or not isinstance(payload["release"], str)
            or not isinstance(payload["formats"], list) or not all(type(x) is int for x in payload["formats"])
            or not isinstance(payload["features"], list) or not all(isinstance(x, str) for x in payload["features"])
            or type(payload["confirmed"]) is not bool or not _number(payload["prev_last"])
            or (epoch == 1 and payload["prev_last"] != 0)):
        return "shape", None
    return None, payload


class Keys:
    def __init__(self, path, room, site_slug, label, *, clock=time.time):
        _require(_slug(site_slug) and _label(label) and isinstance(room, str) and room)
        self.file = Access(path)
        _require(self.file.path.suffix != ".lock")
        self.intent = Access(str(path) + ".intent")
        self.used = Access(str(path) + ".used")
        self.room, self.slug, self.label = room, site_slug, label
        self.clock = clock
        self.second_origin = None

    @contextmanager
    def locked(self):
        if not self.file._folder_private():
            raise PermissionError("exchange_unavailable")
        with self.file.locked():
            yield

    @staticmethod
    def _private_json(path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise PermissionError("exchange_unavailable") from None
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != r.PAIR_FILE_MODE):
                raise PermissionError("exchange_unavailable")
            data = _json(source.read())
            _require(isinstance(data, dict))
            return data

    def _read(self, any_slug=False):
        row = self._private_json(self.file.path)
        if row is None:
            return None
        _validate(row)
        # A changed slug ends the use of a pairing, but never its cut or a new pairing after it.
        _require(row["room"] == self.room
                 and (any_slug or row["state"] == _CUT or row["site_slug"] == self.slug))
        return row

    def _used(self):
        """Pairs that were cut and replaced, each with the time when its invitation expires."""
        used = self._private_json(self.used.path) or {}
        _require(all(_matches(r.PAIR_ID, pair) and _number(end) for pair, end in used.items()))
        return used

    def _retire(self, row):
        """Bar reuse of a cut pair before replacing it, even if the clock moves backward."""
        used = {**self._used(), row["pair"]: row["invited"] + r.INVITATION_SECONDS}
        self._publish(self.used, used)

    def peek(self):
        """The pairing as the file holds it now, or None without a file. No lock is taken, so a caller that
        may already stand under the pairing lock of another object can use it: the file is replaced
        atomically, and one read gives one whole record. Only for a look: a caller that writes after it, or
        that needs the record to hold, uses `record` under `locked`."""
        if not self.file._folder_private():
            raise PermissionError("exchange_unavailable")
        return self._read()

    def record(self):
        with self.locked():
            row = self._read()
            _require(row is not None)
            return row

    @staticmethod
    def _publish(target, row):
        target._replace(json.dumps(row).encode())
        # Make the rename durable before the next transaction relies on it.
        directory = os.open(target.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _save(self, row):
        row["revision"] += 1
        _validate(row)
        self._publish(self.file, row)
        if row["state"] == _CUT or row["revision"] == 1:
            self.second_origin = None

    def _new(self, now, invitation=None):
        other = invitation or {}
        row = dict(schema=r.PAIR_FILE_SCHEMA, room=self.room, site=secrets.token_hex(8), site_slug=self.slug,
                   pair=other.get("pair") or secrets.token_hex(8), partner=other.get("site"),
                   partner_slug=other.get("site_slug"), partner_label=other.get("label"),
                   state=_ACCEPTED if invitation else _INVITED, epoch=1, closed=[], invited=now, revision=0)
        row[_VALUE] = other.get(_VALUE) or secrets.token_hex(r.PAIRING_BYTES)
        row[_LOCAL] = secrets.token_hex(r.PAIRING_BYTES)
        if invitation:
            row["accepted"] = True
        return row

    def invite(self):
        with self.locked():
            old = self._read()
            _require(old is None or old["state"] == _CUT)
            now = int(self.clock())
            if old is not None:
                self._retire(old)
            row = self._new(now)
            self._save(row)
            return _encode(row, self.label, now)

    def accept(self, invitation):
        with self.locked():
            row = self._read()
            now = int(self.clock())
            other = _decode(invitation, now)
            if other["epoch"] == 1:
                _require(row is None or (row["state"] == _CUT and row["pair"] != other["pair"]))
                _require(other["pair"] not in self._used())
                if row is not None:
                    self._retire(row)
                row = self._new(other["expires"] - r.INVITATION_SECONDS, other)
            else:
                _require(row is not None and row["state"] == _CONFIRMED and "next" not in row
                         and other["pair"] == row["pair"] and other["site"] == row["partner"]
                         and other["site_slug"] == row["partner_slug"] and other["epoch"] == row["epoch"] + 1)
                row["next"] = dict(zip(r.PAIR_FILE_NEXT_FIELDS, (other["epoch"], other[_VALUE], _ACCEPTED, False)))
            self._save(row)

    def pin(self, origin, epoch, n, line, mac):
        """None on first pin, otherwise an inbox refusal. Never replace a pinned identity."""
        with self.locked():
            row = self.record()
            if row["state"] == _CUT:
                return _CUT
            if row["state"] == _CONFIRMED or self.clock() >= row["invited"] + r.INVITATION_SECONDS:
                return "origin" if row["partner"] else "unpaired"
            verdict, payload = _hello(row, r.Offer(origin, epoch, n, line, mac))
            if row["partner"] is not None:
                if verdict is None and row["partner"] != origin:
                    self.second_origin = origin
                return "origin"
            if verdict is None:
                row.update(partner=origin, partner_slug=payload["site_slug"], partner_label=payload["label"])
                self._save(row)
            return verdict

    def digits(self):
        row = self.record()
        _require(row["state"] != _CUT and row["partner"] is not None)
        active = row.get("next", row)
        return check_digits(bytes.fromhex(active[_VALUE]), row["pair"], row["site"], row["partner"], active["epoch"])

    def rekey(self, distrust=False):
        with self.locked():
            row = self.record()
            _require(row["state"] == _CONFIRMED and "next" not in row and row["epoch"] < r.MAX_EPOCH)
            now = int(self.clock())
            value = secrets.token_hex(r.PAIRING_BYTES)
            row["next"] = dict(zip(r.PAIR_FILE_NEXT_FIELDS, (row["epoch"] + 1, value, _INVITED, distrust)))
            self._save(row)
            return _encode(row, self.label, now)

    def cut(self):
        with self.locked():
            row = self._read(any_slug=True)
            _require(row is not None)
            if row["state"] != _CUT:
                row.pop("next", None)
                row["state"] = _CUT
                self._save(row)

    def _intent(self, row):
        # A crash after publication may leave the previous intent beside the file.
        # Its pair and target epoch must still match before it can authorize work.
        if row["state"] == _CUT or (row["state"] == _CONFIRMED and "next" not in row):
            return None
        saved = self._private_json(self.intent.path)
        if saved is None or saved.get("pair") != row["pair"]:
            return None
        target = row.get("next", row)["epoch"]
        if saved.get("epoch") != target:
            return None
        _require(saved.keys() == {"pair", "epoch", "revision", "through", "prev_last", "settled"}
                 and all(_number(saved[name]) for name in saved if name != "pair")
                 and row["revision"] in (saved["revision"], saved["revision"] + 1))
        return saved

    def intent_record(self):
        """The frozen boundary for the room writer, including during restart."""
        with self.locked():
            return self._intent(self.record())

    def confirm(self, pair, revision, *, apply, through=None, prev_last=None, settled=None):
        """Record approval under the room writer. apply(row, intent) must be idempotent.

        For first confirmation insert the export cursor at through. For a change,
        freeze the old outbox at prev_last and number the confirmed hello once.
        With distrust also close the old input stream at settled in that transaction,
        and any earlier stream that still drains at its own settled number.
        """
        with self.locked():
            row = self.record()
            if row["pair"] != pair or not _number(revision) or row["revision"] != revision:
                raise ValueError("stale_revision")
            _require(row["state"] != _CUT and row["partner"] is not None and self._intent(row) is None
                     and (row["state"] != _CONFIRMED or "next" in row))
            if "next" in row:
                _require(_number(prev_last) and _number(settled))
                through = 0
            else:
                _require(_number(through))
                prev_last = settled = 0
            saved = dict(pair=pair, epoch=row.get("next", row)["epoch"], revision=revision,
                         through=through, prev_last=prev_last, settled=settled)
            self._publish(self.intent, saved)
            self._finish(row, saved, apply)

    def recover(self, apply):
        """Before serving, finish an interrupted Confirm under the room writer."""
        with self.locked():
            row = self.record()
            saved = self._intent(row)
            if saved is not None and row["revision"] == saved["revision"]:
                self._finish(row, saved, apply)

    def _finish(self, row, saved, apply):
        apply(copy.deepcopy(row), saved.copy())
        _require(self._read() == row)
        row["state"] = _CONFIRMED
        self._save(row)
        if "next" not in row:
            self.intent.path.unlink(missing_ok=True)

    def switch(self, pair, epoch, last, *, settled):
        """After the inbox commits the confirmed hello, publish its epoch in one replace.

        last is its authenticated prev_last. Only an unfinished drain needs
        the old value. With distrust the stream already ended at local Confirm.
        """
        with self.locked():
            row = self.record()
            saved = self._intent(row)
            _require(saved is not None and "next" in row and saved["revision"] + 1 == row["revision"]
                     and pair == row["pair"] and _number(epoch) and epoch == saved["epoch"]
                     and _number(last) and _number(settled))
            change = row.pop("next")
            if change["distrust"]:
                row["closed"] = []  # A stolen file held these values too.
            elif settled < last:
                row["closed"].append(dict(zip(r.PAIR_FILE_CLOSED_FIELDS, (row["epoch"], row[_VALUE], last))))
            row["epoch"] = epoch
            row[_VALUE] = change[_VALUE]
            self._save(row)
            self.intent.path.unlink(missing_ok=True)

    def drained(self, pair, epoch, settled):
        """Forget an earlier value once its authenticated bound has been settled."""
        with self.locked():
            row = self.record()
            _require(self._intent(row) is None and row["pair"] == pair and row["state"] == _CONFIRMED
                     and _number(epoch) and _number(settled))
            for old in row["closed"]:
                if old["epoch"] == epoch:
                    _require(settled >= old["last"])
                    row["closed"].remove(old)
                    self._save(row)
                    return

    def receive_key(self, origin, epoch, n):
        """For a pinned site. The inbox still checks the pending hello before committing it."""
        with self.locked():
            row = self.record()
            _require(row["state"] != _CUT and origin is not None and origin == row["partner"]
                     and _number(epoch, 1) and _number(n, 1))
            saved = self._intent(row)
            # A confirmed distrust ends every earlier value, also one that still drains.
            _require(epoch > row["epoch"] or not (saved and row.get("next", {}).get("distrust")))
            if epoch == row["epoch"]:
                active = row
            elif epoch > row["epoch"]:
                _require(saved and saved["revision"] + 1 == row["revision"] and epoch == saved["epoch"] and n == 1)
                active = row["next"]
            else:
                active = next((old for old in row["closed"] if old["epoch"] == epoch), None)
                _require(active and n <= active["last"])
            return send_key(bytes.fromhex(active[_VALUE]), row["pair"], origin, epoch)
