"""One-use enrollment and a single revocable operator credential.

`principal(token)` names who a valid cookie stands for. Today that is always the one owner."""

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


COOKIE = "parlor_room_operator"
ENROLLMENT_SECONDS = 10 * 60
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_DEVICES = 4
# The account of every cookie while the file holds no accounts: the sender of the room's human posts today
# (`OPERATOR_ID` in site_config.py, which a test compares with this).
FIRST_ACCOUNT = "operator"
# A device is named by the start of its session digest. The name is public and cannot authenticate a request.
DEVICE_ID_LENGTH = 12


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
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
        with os.fdopen(os.open(self.path.with_suffix(".lock"), flags, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self):
        """The stored record; a damaged one counts as empty, so it admits nobody and a new link repairs it."""
        try:
            source = os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8")
        except FileNotFoundError:
            return {}
        with source:
            try:
                record = json.load(source)
            except (ValueError, RecursionError):  # Not UTF-8, not JSON, or nested too deeply.
                return {}
        return record if isinstance(record, dict) else {}

    def write(self, record):
        descriptor, path = tempfile.mkstemp(prefix="access-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(record, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(path, self.path)
        finally:
            Path(path).unlink(missing_ok=True)

    def issue(self, *, reset=False):
        if self._refused():
            raise ValueError("The access folder must belong to this account and not be writable by others")
        token = secrets.token_urlsafe(32)
        with self.locked():
            sessions = [] if reset else self.valid_sessions(self.read())
            self.write({"enroll": digest(token), "expires": time.time() + ENROLLMENT_SECONDS, "sessions": sessions})
        return token

    def rotate(self):
        return self.issue(reset=True)

    def redeem(self, key):
        if self._refused():
            return None
        with self.locked():
            record = self.read()
            if not self.matches(record, "enroll", key):
                return None
            session = secrets.token_urlsafe(32)
            sessions = self.valid_sessions(record)[-(MAX_DEVICES - 1):]
            sessions.append({"session": digest(session), "expires": time.time() + SESSION_SECONDS})
            self.write({"sessions": sessions})
            return session

    def sign_out(self, session):
        """End the one session with this digest. The other devices and a link that is not used yet stay.
        With no such session it writes nothing."""
        if self._refused():
            # The session would work again once the folder is private, so this must not look like a sign-out.
            raise PermissionError("The access folder must belong to this account and not be writable by others")

        def others(record):
            rows = self.valid_sessions(record)
            kept = [row for row in rows if row["session"] != session]
            return kept if len(kept) < len(rows) else None

        # A session that is gone never comes back, so a request without one need not wait for the lock.
        if others(self._read_cached()) is None:
            return
        with self.locked():
            record = self.read()
            sessions = others(record)
            if sessions is None:
                return
            link = {}
            if isinstance(record.get("enroll"), str) and self.current(record):
                link = {"enroll": record["enroll"], "expires": record["expires"]}
            self.write({**link, "sessions": sessions})

    @staticmethod
    def well_formed(token):
        """Whether `token` has the shape of the tokens made here. It says nothing about access."""
        return isinstance(token, str) and len(token) == 43 and token.isascii()

    @staticmethod
    def current(record):
        expires = record.get("expires")
        return isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > time.time()

    @classmethod
    def valid_sessions(cls, record):
        rows = record.get("sessions")
        # Only the two known fields are kept: a stray, deeply nested one could make write() fail.
        return [{"session": row["session"], "expires": row["expires"]}
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict) and isinstance(row.get("session"), str) and cls.current(row)]

    @classmethod
    def matches(cls, record, kind, token):
        stored = record.get(kind)
        # compare_digest raises TypeError for text that is not ASCII.
        return (cls.well_formed(token)
                and isinstance(stored, str) and stored.isascii()
                and cls.current(record)
                and hmac.compare_digest(stored, digest(token)))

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
            key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, self.read())
            return self._cache[1]

    def principal(self, token):
        """Who a cookie stands for, or None when it is not valid now. The one place that decides it: `allows` asks here.

        This file holds no accounts, so every valid cookie is the one owner."""
        # The same rule as private(), with the record's part on the stat that _read_cached makes anyway.
        if not self._folder_private():
            return None
        if not any(self.matches(record, "session", token) for record in self.valid_sessions(self._read_cached())):
            return None
        return Principal(device_id=digest(token)[:DEVICE_ID_LENGTH], account_id=FIRST_ACCOUNT, role="owner",
                         revision=0, mail=())

    def allows(self, token):
        return self.principal(token) is not None
