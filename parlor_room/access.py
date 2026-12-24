"""One-use invitations and revocable devices for individual accounts."""

import copy
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path


COOKIE = "parlor_room_operator"
ENROLLMENT_SECONDS = 10 * 60
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_DEVICES = 4
MAX_ACCOUNTS = 16
PRIVATE_ERROR = "The access folder must belong to this account and not be writable by others"
RECOVERY = "Run parlor-room key to replace the old or damaged access file"


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field")
    return result


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value)


def _number(value):
    return type(value) in (int, float) and 0 <= value < 253402300800


def _valid(record):
    """Check every row before trusting even one digest."""
    if (not isinstance(record, dict) or set(record) != {"schema", "accounts", "invitations", "devices"}
            or type(record["schema"]) is not int or record["schema"] != 2):
        return False
    accounts = {}
    rows = record["accounts"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ACCOUNTS:
        return False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "label", "role", "enabled", "revision", "mail"}:
            return False
        label, mail = row["label"], row["mail"]
        if (not _identifier(row["id"]) or row["id"] in accounts
                or not isinstance(label, str) or not 1 <= len(label) <= 60 or not label.isprintable() or not label.strip()
                or row["role"] not in ("owner", "operator", "viewer") or type(row["enabled"]) is not bool
                or type(row["revision"]) is not int or row["revision"] < 1
                or not isinstance(mail, list) or not all(map(_identifier, mail)) or len(set(mail)) != len(mail)):
            return False
        accounts[row["id"]] = row
    if not any(row["enabled"] and row["role"] == "owner" for row in rows):
        return False

    digests = set()
    device_ids = set()
    fields = {"account", "revision", "digest", "expires"}
    for kind, limit in (("invitations", 1), ("devices", MAX_DEVICES)):
        counts = {}
        if kind == "devices":
            fields |= {"id", "issued", "last_used_day"}
        if not isinstance(record[kind], list):
            return False
        for row in record[kind]:
            if not isinstance(row, dict) or set(row) != fields:
                return False
            who, value = row["account"], row["digest"]
            if (not isinstance(who, str) or who not in accounts or type(row["revision"]) is not int
                    or not 1 <= row["revision"] <= accounts[who]["revision"]
                    or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                    or value in digests or not _number(row["expires"])):
                return False
            digests.add(value)
            counts[who] = counts.get(who, 0) + 1
            if counts[who] > limit:
                return False
            if kind == "devices":
                day = row["last_used_day"]
                if (not _identifier(row["id"]) or row["id"] in device_ids
                        or not _number(row["issued"])
                        or row["expires"] != row["issued"] + SESSION_SECONDS
                        or not isinstance(day, str) or date.fromisoformat(day).isoformat() != day):
                    return False
                device_ids.add(row["id"])
    return True


def _day(now):
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def _active(record, kind, now):
    accounts = {row["id"]: row for row in record["accounts"] if row["enabled"]}
    return [row for row in record[kind]
            if row["account"] in accounts and row["revision"] == accounts[row["account"]]["revision"]
            and row.get("issued", 0) <= now < row["expires"]]


def _find(rows, value):
    return next((row for row in rows if hmac.compare_digest(row["digest"], value)), None)


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Principal:
    """The person behind a valid cookie, as the access file has it at this moment."""

    device_id: str
    account_id: str
    role: str  # "owner", "operator" or "viewer"
    revision: int
    mail: tuple  # the IDs of the granted mailbox pairs


class Access:
    def __init__(self, path):
        self.path = Path(path)
        self._local = threading.local()
        self._cache_lock = threading.Lock()
        self._cache = None

    @staticmethod
    def _own(info, is_kind):
        """The right kind of entry, of this account, that no other account can write."""
        return is_kind(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022

    def _folder_private(self):
        try:
            return self._own(os.lstat(self.path.parent), stat.S_ISDIR)
        except OSError:
            return False

    def private(self):
        """Whether only this account can change the record. Others may read the folder: that admits nobody."""
        if not self._folder_private():
            return False
        try:
            return self._own(os.lstat(self.path), stat.S_ISREG)
        except FileNotFoundError:
            return True
        except OSError:
            return False

    def _refused(self):
        """Not private. In a private folder, a link at the record's path stays the OSError that read() raises."""
        if self.private():
            return False
        if self._folder_private() and self.path.is_symlink():
            self.read()
        return True

    @contextmanager
    def locked(self):
        # A request can recheck a cookie under this lock at the first use of a new day.
        if getattr(self._local, "locked", False):
            yield
            return
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
        with os.fdopen(os.open(self.path.with_suffix(".lock"), flags, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._local.locked = True
            try:
                yield
            finally:
                self._local.locked = False

    def read(self):
        """Return {} for a missing file and None for any untrusted format."""
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            source = os.fdopen(os.open(self.path, flags), encoding="utf-8")
        except FileNotFoundError:
            return {}
        with source:
            # Check the opened file too, since another process can replace the path after the initial check.
            if not self._own(os.fstat(source.fileno()), stat.S_ISREG):
                raise PermissionError(PRIVATE_ERROR)
            try:
                record = json.load(source, object_pairs_hook=_unique_fields)
                return record if _valid(record) else None
            except (ValueError, RecursionError):  # Not UTF-8, not JSON, or nested too deeply.
                return None

    def write(self, record):
        if not _valid(record):
            raise ValueError("Invalid access file or no enabled owner")
        descriptor, path = tempfile.mkstemp(prefix="access-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(record, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(path, self.path)
        finally:
            Path(path).unlink(missing_ok=True)

    def needs_recovery(self):
        return self.private() and self.read() is None

    def issue(self, *, reset=False, account=None):
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if record is None and not reset:
                raise ValueError(RECOVERY)
            if not record:
                owner = {"id": secrets.token_hex(6), "label": "Owner", "role": "owner",
                         "enabled": True, "revision": 1, "mail": []}
                record = {"schema": 2, "accounts": [owner], "invitations": [], "devices": []}
            choices = [row for row in record["accounts"] if row["enabled"]
                       and (not reset or row["role"] == "owner") and (account is None or account == row["id"])]
            if len(choices) != 1:
                raise ValueError("Choose an enabled account with --account ID (an owner for key)")
            person, = choices
            now = time.time()
            record["devices"] = [] if reset else _active(record, "devices", now)
            record["invitations"] = [] if reset else [
                row for row in _active(record, "invitations", now) if row["account"] != person["id"]]
            value = secrets.token_urlsafe(32)
            record["invitations"].append({"account": person["id"], "revision": person["revision"],
                                          "digest": digest(value), "expires": now + ENROLLMENT_SECONDS})
            self.write(record)
            return value

    def rotate(self):
        """Keep the reset entry point used by the standalone test servers."""
        return self.issue(reset=True)

    def redeem(self, key, previous=None):
        """Consume one invitation and replace a different account's cookie in the same write."""
        if self._refused() or not self.well_formed(key):
            return None
        with self.locked():
            record = self.read()
            if not record:
                return None
            now = time.time()
            links = _active(record, "invitations", now)
            link = _find(links, digest(key))
            if not link:
                return None
            devices = _active(record, "devices", now)
            who = link["account"]
            if sum(row["account"] == who for row in devices) >= MAX_DEVICES:
                return None
            if self.well_formed(previous):
                old = _find(devices, digest(previous))
                if old and old["account"] != who:
                    devices.remove(old)
            links.remove(link)
            value = secrets.token_urlsafe(32)
            devices.append({"id": secrets.token_hex(6), "account": who, "revision": link["revision"],
                            "digest": digest(value), "issued": now, "expires": now + SESSION_SECONDS,
                            "last_used_day": _day(now)})
            self.write({**record, "devices": devices, "invitations": links})
            return value

    def sign_out(self, session):
        if self._refused():
            raise PermissionError(PRIVATE_ERROR)
        # An absent cookie need not wait for a writer.
        if not isinstance(session, str) or not session.isascii():
            return
        record = self._read_cached()
        if not record or not _find(record["devices"], session):
            return
        with self.locked():
            record = self.read()
            device = _find(record["devices"], session) if record else None
            if device:
                record["devices"].remove(device)
                self.write(record)

    @staticmethod
    def well_formed(token):
        return isinstance(token, str) and len(token) == 43 and token.isascii()

    @staticmethod
    def valid_sessions(record):
        return _active(record, "devices", time.time()) if record else []

    def accounts(self):
        record = self._read_cached() if self._folder_private() else None
        return {"accounts": copy.deepcopy(record["accounts"]) if record else [],
                "devices": [{k: v for k, v in row.items() if k != "digest"}
                            for row in self.valid_sessions(record)]}

    def change(self, edit):
        """Apply an account edit or revocation and invalidate affected credentials before publishing."""
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if not record:
                raise ValueError(RECOVERY)
            now = time.time()
            for kind in ("devices", "invitations"):
                record[kind] = _active(record, kind, now)
            before = {row["id"]: copy.deepcopy(row) for row in record["accounts"]}
            edit(record)
            for row in record["accounts"]:
                if "id" not in row:
                    row["id"] = secrets.token_hex(6)
                old = before.get(row["id"])
                if old is None:
                    row.setdefault("role", "viewer")
                    row.setdefault("mail", [])
                    row.setdefault("enabled", True)
                    row.setdefault("revision", 1)
                    continue
                changed = (row["role"] != old["role"] or row["enabled"] != old["enabled"]
                           or sorted(row["mail"]) != sorted(old["mail"]))
                # The API can already have incremented the revision in its answer.
                row["revision"] = old["revision"] + int(changed)
            for kind in ("devices", "invitations"):
                record[kind] = _active(record, kind, now)
            self.write(record)

    def _read_cached(self):
        with self._cache_lock:
            try:
                info = os.stat(self.path, follow_symlinks=False)
            except FileNotFoundError:
                if self._cache is None or self._cache[0] is not None:
                    self._cache = (None, {})
                return self._cache[1]
            except OSError:
                self._cache = None
                return self.read()

            if stat.S_ISLNK(info.st_mode):
                self._cache = None
                return self.read()

            # Checked on every call: a change of mode or owner does not change the cache key below.
            if not self._own(info, stat.S_ISREG):
                self._cache = None
                return {}

            # Atomic replacement changes the inode even when the timestamp and size match.
            key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, self.read())
            return self._cache[1]

    def principal(self, token):
        if not self._folder_private() or not self.well_formed(token):
            return None
        value = digest(token)
        record = self._read_cached()
        device = _find(self.valid_sessions(record), value)
        if not device:
            return None
        if device["last_used_day"] < _day(time.time()):
            try:
                with self.locked():
                    record = self.read()
                    device = _find(self.valid_sessions(record), value)
                    if not device:
                        return None
                    today = _day(time.time())
                    if device["last_used_day"] < today:
                        device["last_used_day"] = today
                        self.write(record)
            except OSError:
                # A metadata update can wait. Check the cookie against what is on disk now.
                record = self._read_cached()
                device = _find(self.valid_sessions(record), value)
                if not device:
                    return None
        person = next(row for row in record["accounts"] if row["id"] == device["account"])
        return Principal(device["id"], person["id"], person["role"], person["revision"], tuple(person["mail"]))

    def allows(self, token):
        return self.principal(token) is not None
