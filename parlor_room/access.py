"""One-use enrollment and a single revocable operator credential."""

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
from pathlib import Path


COOKIE = "parlor_room_operator"
ENROLLMENT_SECONDS = 10 * 60
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_DEVICES = 4


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Access:
    def __init__(self, path):
        self.path = Path(path)
        self._cache_lock = threading.Lock()
        self._cache = None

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
        token = secrets.token_urlsafe(32)
        with self.locked():
            sessions = [] if reset else self.valid_sessions(self.read())
            self.write({"enroll": digest(token), "expires": time.time() + ENROLLMENT_SECONDS, "sessions": sessions})
        return token

    def rotate(self):
        return self.issue(reset=True)

    def redeem(self, key):
        with self.locked():
            record = self.read()
            if not self.matches(record, "enroll", key):
                return None
            session = secrets.token_urlsafe(32)
            sessions = self.valid_sessions(record)[-(MAX_DEVICES - 1):]
            sessions.append({"session": digest(session), "expires": time.time() + SESSION_SECONDS})
            self.write({"sessions": sessions})
            return session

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
        return (isinstance(token, str) and len(token) == 43 and token.isascii()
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

            # Atomic replacement changes the inode even when the timestamp and size match.
            key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, self.read())
            return self._cache[1]

    def allows(self, token):
        return any(self.matches(record, "session", token) for record in self.valid_sessions(self._read_cached()))
