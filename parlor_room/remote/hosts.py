"""The private host store of the enrolled remote family: grants, enrollment codes, keys and bindings.

One JSON state file beside its dedicated lock file. Every change is one transaction: one exclusive `flock` on
the lock file, a strict read, the change, and one atomic replace with fsync. The file is trusted only when the
folder is an exact 0700 directory of this process's euid and both files are exact 0600 regular files of the
euid with a single link, opened with `O_NOFOLLOW | O_NONBLOCK` and checked with `fstat`. A missing state file
is the empty record; any malformed file refuses the whole record and is never mutated.

Secrets never leave this module: codes and keys are stored and compared only as SHA-256 digests with
`hmac.compare_digest`, and no error, repr or description ever carries one. Authentication is by key digest
alone; nothing here ever looks at a peer address.
"""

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

from .. import private
from ..registry import LINK_ID, PROVIDERS
from ..site_config import MAX_NAME
from . import interfaces, protocol


SCHEMA = 1
MAX_STATE_BYTES = 64 * 1024  # the bounded state file: every record and every tombstone within it
# The newest removals that the file remembers. A removal takes the keys, the bindings and the codes away, so an ID that is
# forgotten gives nothing back: it is unknown, and needs a new grant and a new code. A removed host that still stands in
# the configuration is remembered beyond this count, because its row there would be a grant again.
MAX_REMOVED_HOSTS = 64
MAX_REMOVED_CHATS = 256
REMOVAL_ROOM = 1024  # what a write that adds something leaves free, so that a removal always fits
MAX_CODES = 64  # the bounded number of issued, not yet expired, enrollment codes
CODE_BYTES = 32  # an enrollment code is 32 random bytes, shown as 64 lower-case hex digits
NEW_CHAT_ID = 16  # a generated chat ID is 16 lower-case hex digits
MIN_REVISION = 1
HOST_FIELDS = {"revision", "grant", "key", "key_made", "pending", "chats"}
GRANT_FIELDS = {"label", "providers", "max_chats"}
CHAT_FIELDS = {"provider", "label", "enrolled"}
CODE_FIELDS = {"digest", "host", "chat", "provider", "label", "issued", "expires", "used"}
TOMB_FIELDS = {"hosts", "chats"}


class HostsError(Exception):
    """A refusal of the host store. The message is safe: it never repeats a code, a key or a digest."""


class Untrusted(HostsError):
    """The file, a mode or the record cannot be trusted: the whole record is refused, never a part of it."""


class Conflict(HostsError):
    """The state or authorization no longer permits a change."""


class ChatLimit(Conflict):
    """The authorized enrollment would exceed a chat bound."""


def digest(secret):
    """The SHA-256 hex digest of one code or key. This is the only form a secret is ever stored in."""
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _same(left, right):
    """A constant-time comparison of two digests or hex values."""
    return hmac.compare_digest(left, right)


class _Exclusive:
    """The one exclusive flock of the store: a re-entrant guard for this process, `flock` for every other
    holder, and the lock descriptor opened checked for the whole block."""

    def __init__(self, hosts):
        self._hosts = hosts
        self._guard = threading.RLock()
        self._depth = 0
        self._descriptor = None

    @contextmanager
    def hold(self):
        with self._guard:
            if self._depth == 0:
                self._hosts._check_folder()
                self._descriptor = self._hosts._open_lock()
                try:
                    fcntl.flock(self._descriptor, fcntl.LOCK_EX)
                except BaseException:
                    os.close(self._descriptor)
                    self._descriptor = None
                    raise
                self._depth = 1
            else:
                self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    os.close(self._descriptor)
                    self._descriptor = None


class Hosts:
    """The grants, codes, keys and bindings of one site, in one state file."""

    def __init__(self, state_file, grants, *, now=time.time):
        self._path = _absolute(state_file)
        self._folder = os.path.dirname(self._path) or "."
        self._lock_path = self._path + ".lock"  # the lock name never overlaps the state name or its temp file
        self._now = now
        self._grants = _grants(grants)
        self._by_id = {grant.id: grant for grant in self._grants}
        self._hold = _Exclusive(self).hold

    # The reads. Each one takes the lock, reads the file fresh and refuses a malformed record as a whole.

    def check(self):
        """Verify the folder, both files and the record, and persist a grant drift: a changed grant moves the
        host to a new revision and drops the bindings outside it. A missing file is the empty record."""
        with self._hold():
            self._check_folder()
            record = self._read()
            changed = self._reconcile(record)
            if len(self._active_ids(record)) > protocol.MAX_GRANTS:
                raise Conflict("The configured and owner grants together exceed the host limit")
            if changed:
                self._write(record)
        return self

    def grant(self, host):
        """The configured grant of one host, or None: for an unknown ID, a tombstone, or a dropped grant."""
        if not _host_id(host):
            return None
        with self._hold():
            self._check_folder()
            record = self._read()
            if host in record["tombstones"]["hosts"]:
                return None
            return self._grant_for(host, record["hosts"].get(host))

    def authenticate(self, host, key):
        """The `Auth` of one host and key, or None. The first valid request under a staged key promotes it:
        the staged digest becomes the key, the old key is dropped, and the key age restarts."""
        if not _host_id(host) or not isinstance(key, str) or not protocol.KEY64.fullmatch(key):
            return None
        with self._hold():
            self._check_folder()
            record = self._read()
            row = record["hosts"].get(host)
            if (row is None or host in record["tombstones"]["hosts"]
                    or not self._matches(host, row)):
                return None  # a host whose grant was dropped fails closed: no authentication, ever
            made = digest(key)
            if row["key"] is not None and _same(row["key"], made):
                return interfaces.Auth(host, row["revision"], row["key"])
            if row["pending"] is not None and _same(row["pending"], made):
                row["key"], row["pending"], row["key_made"] = made, None, int(self._now())
                self._write(record)
                return interfaces.Auth(host, row["revision"], made)
            return None

    def binding(self, chat):
        """The exact binding of one chat ID, or None. A chat of a host without a current grant is never shown."""
        if not isinstance(chat, str) or not LINK_ID.fullmatch(chat):
            return None
        with self._hold():
            self._check_folder()
            record = self._read()
            for host, row in record["hosts"].items():
                if not self._matches(host, row):
                    continue
                chat_row = row["chats"].get(chat)
                if chat_row is not None:
                    return _binding(host, row, chat, chat_row)
            return None

    def bindings(self):
        """Every current binding, oldest enrollment first. Bindings of a removed host or a dropped grant, and
        the chats of a tombstone, are never shown."""
        with self._hold():
            self._check_folder()
            record = self._read()
            shown = []
            for host, row in record["hosts"].items():
                if not self._matches(host, row):
                    continue
                for chat, chat_row in row["chats"].items():
                    if chat not in record["tombstones"]["chats"]:
                        shown.append(_binding(host, row, chat, chat_row))
            return tuple(sorted(shown, key=lambda item: (item.enrolled, item.id)))

    def describe(self):
        """The whole store as plain JSON data, without a single digest, code or key: hosts that hold a current
        grant, with their revision and chats, whether a key is enrolled or staged, the issued codes of those
        hosts with their expiry, and the tombstones. A dropped grant hides its host here as everywhere."""
        with self._hold():
            self._check_folder()
            record = self._read()
            hosts = []
            for host in sorted(record["hosts"]):
                if not self._matches(host, record["hosts"][host]):
                    continue  # a host whose grant was dropped is hidden everywhere: describe included
                row = record["hosts"][host]
                hosts.append({"id": host, "label": row["grant"]["label"], "revision": row["revision"],
                              "key_enrolled": row["key"] is not None, "key_staged": row["pending"] is not None,
                              "chats": [{"id": chat, "provider": chat_row["provider"],
                                         "label": chat_row["label"], "enrolled": chat_row["enrolled"]}
                                        for chat, chat_row in sorted(row["chats"].items())]})
            live = {host for host, row in record["hosts"].items() if self._matches(host, row)}
            return {"schema": SCHEMA, "hosts": hosts,
                    "codes": [{"host": code["host"], "chat": code["chat"], "provider": code["provider"],
                               "expires": code["expires"]}
                              for code in sorted((code for code in record["codes"] if code["host"] in live),
                                                 key=lambda item: (item["expires"], item["host"]))],
                    "removed_hosts": sorted(record["tombstones"]["hosts"]),
                    "removed_chats": sorted(record["tombstones"]["chats"])}

    def revision(self, host):
        """The current revision of one host, or None when it has no record: the listener rechecks a host
        revision under its own transaction so a concurrent revocation cannot land mid-operation."""
        with self._hold():
            self._check_folder()
            row = self._read()["hosts"].get(host)
            return None if row is None else row["revision"]

    # The writes. Each one is one transaction under the lock: read, validate, change, one atomic replace.

    def issue_code(self, host, provider, chat=None, label=None):
        """One new enrollment code for one host, as 64 lower-case hex digits: 32 random bytes, valid for ten
        minutes, one valid code per chat. The first code of a host creates the host's record, so every code
        always names a host that holds one. The code itself is returned once and stored only as a digest."""
        if not _host_id(host):
            raise Conflict("An enrollment code needs a host ID of the family")
        if provider not in PROVIDERS:
            raise Conflict("An enrollment code names one provider of the family")
        if chat is not None and (not isinstance(chat, str) or not LINK_ID.fullmatch(chat)):
            raise Conflict("An enrollment chat ID is one to 64 letters, digits, dashes or underscores")
        if label is not None and not _label(label):
            raise Conflict("An enrollment code label is printable text without outer spaces")
        with self._hold():
            self._check_folder()
            record = self._read()
            if host in record["tombstones"]["hosts"]:
                raise Conflict("A removed host ID stays removed")
            grant = self._grant_for(host, record["hosts"].get(host))
            if grant is None:
                raise Conflict("An enrollment code needs a current grant for the host")
            if provider not in grant.providers:
                raise Conflict("The grant of the host does not allow that provider")
            now = int(self._now())
            if chat is None:
                chat = secrets.token_hex(NEW_CHAT_ID // 2)
            if (chat in record["tombstones"]["chats"]
                    or any(chat in row["chats"] for row in record["hosts"].values())):
                raise Conflict("The chat ID is already used")
            if any(code["chat"] == chat and code["expires"] > now for code in record["codes"]):
                raise Conflict("One chat holds one valid code at a time")
            # Expired codes never come back, so this transaction prunes them before the bound: the bound then
            # counts only codes that are issued and not yet expired, which is what it and its message promise.
            record["codes"] = [code for code in record["codes"] if code["expires"] > now]
            if len(record["codes"]) >= MAX_CODES:
                raise Conflict("The store holds no more unexpired codes")
            # The first code of a host creates its record, so every code always names a host that holds one:
            # a code without a record is then always a dangling one, and refuses the whole file.
            if host not in record["hosts"]:
                record["hosts"][host] = _new_host(grant)
            if not self._matches(host, record["hosts"][host]):
                raise Conflict("The configured host grant has changed")
            code = secrets.token_hex(CODE_BYTES)
            record["codes"].append({"digest": digest(code), "host": host, "chat": chat, "provider": provider,
                                    "label": label if label is not None else grant.label, "issued": now,
                                    "expires": now + protocol.ENROLL_WINDOW_SECONDS, "used": None})
            self._write(record, REMOVAL_ROOM)
            return code

    def redeem(self, body, auth=None):
        """Trade one enrollment code for one binding. The body is a checked enrollment of the protocol; `auth`
        is required for adding a chat to an already enrolled host. A first enrollment presents a new key. A
        replay returns the exact binding only if the enrollment key is still current and the caller proves it."""
        if not isinstance(body, dict) or set(body) - {"code", "provider", "label", "release", "protocol", "key"}:
            raise Conflict("An enrollment body holds only the keys of the protocol")
        code = body.get("code")
        if not isinstance(code, str) or not protocol.KEY64.fullmatch(code):
            raise Conflict("An enrollment code is 64 lower-case hex digits")
        provider = body.get("provider")
        if provider not in PROVIDERS:
            raise Conflict("An enrollment names one provider of the family")
        presented = body.get("key")
        if presented is not None and (not isinstance(presented, str) or not protocol.KEY64.fullmatch(presented)):
            raise Conflict("An enrollment key is 64 lower-case hex digits")
        label = body.get("label")
        if not _label(label):
            raise Conflict("An enrollment label is printable text without outer spaces")
        with self._hold():
            self._check_folder()
            record = self._read()
            now = int(self._now())
            wanted = digest(code)
            entry = next((item for item in record["codes"] if _same(item["digest"], wanted)), None)
            if entry is None or not _host_id(entry["host"]):
                raise Conflict("The enrollment code is unknown")
            if provider != entry["provider"]:
                # The protocol requires the provider in the body: a redeemer claiming another provider than the
                # code was issued for is refused, never silently re-bound under the code's provider.
                raise Conflict("The enrollment names a provider the code was not issued for")
            if entry["expires"] <= now:
                raise Conflict("The enrollment code has expired")
            grant = self._grant_for(entry["host"], record["hosts"].get(entry["host"]))
            if grant is None or entry["host"] in record["tombstones"]["hosts"]:
                raise Conflict("The grant of the host is gone: the code cannot enroll")
            if entry["provider"] not in grant.providers:
                raise Conflict("The grant of the host does not allow that provider")
            if entry["chat"] in record["tombstones"]["chats"]:
                raise Conflict("A removed chat ID stays removed")
            host = entry["host"]
            row = record["hosts"][host]
            if not self._matches(host, row):
                raise Conflict("The configured host grant has changed")
            current = row["key"]
            authenticated = (auth is not None and auth.host == host and auth.revision == row["revision"]
                             and current is not None and _same(current, auth.key_digest))
            offered = digest(presented) if presented is not None else None
            if auth is not None and not authenticated:
                raise Conflict("The enrollment needs the current host authentication")
            if entry["used"] is not None:
                # A lost initial response can be retried with the original key in the body.
                key = current if authenticated else offered
                chat_row = row["chats"].get(entry["chat"])
                if (key is None or current is None or not _same(current, key)
                        or not _same(entry["used"], key) or chat_row is None):
                    raise Conflict("The enrollment cannot be repeated")
                return _binding(host, row, entry["chat"], chat_row)
            if current is None:
                if offered is None:
                    raise Conflict("The first enrollment needs a host key")
                row["key"], row["key_made"] = offered, now
            elif not authenticated or offered is not None:
                raise Conflict("The enrollment needs the current host authentication")
            if len(row["chats"]) >= grant.max_chats:
                raise ChatLimit("The grant of the host holds no more chats")
            if sum(len(host_row["chats"]) for host_row in record["hosts"].values()) >= protocol.MAX_SITE_CHATS:
                raise ChatLimit("The site holds no more chats")
            row["chats"][entry["chat"]] = {"provider": entry["provider"], "label": entry["label"], "enrolled": now}
            entry["used"] = row["key"]
            self._write(record, REMOVAL_ROOM)
            return _binding(entry["host"], row, entry["chat"], row["chats"][entry["chat"]])

    def remove_host(self, host, revision=None):
        """Remove one host for good: its keys, its staged key and its bindings are gone, its chat IDs and its
        own ID stay as tombstones, and its codes die with it. `revision` is the host revision the remover
        saw; a moved revision is a conflict, never a silent removal."""
        if not _host_id(host):
            raise Conflict("A removed host needs a host ID of the family")
        with self._hold():
            self._check_folder()
            record = self._read()
            row = record["hosts"].get(host)
            if row is None:
                if revision is not None:
                    if (type(revision) is not int or revision != MIN_REVISION or host not in self._by_id
                            or host in record["tombstones"]["hosts"]):
                        raise Conflict("The host revision moved: the removal is refused")
                elif host not in record["tombstones"]["hosts"]:
                    raise Conflict("The host has no record to remove")
            elif revision is not None and (type(revision) is not int or row["revision"] != revision):
                raise Conflict("The host revision moved: the removal is refused")
            record["hosts"].pop(host, None)
            _bury(record, "hosts", (host,))
            record["codes"] = [code for code in record["codes"] if code["host"] != host]
            if row is not None:
                _bury(record, "chats", row["chats"])
            self._write(record)

    def remove_chat(self, chat, host=None, revision=None):
        """Remove one chat binding for good: its ID stays a tombstone, its codes die, and the host record
        keeps its key. `host` and `revision` check what the remover saw; a mismatch is a conflict."""
        if not isinstance(chat, str) or not LINK_ID.fullmatch(chat):
            raise Conflict("A removed chat needs a chat ID of the family")
        if host is not None and not _host_id(host):
            raise Conflict("A host check needs a host ID of the family")
        if revision is not None and type(revision) is not int:
            raise Conflict("A revision check is a whole number")
        with self._hold():
            self._check_folder()
            record = self._read()
            owner = next((name for name, row in record["hosts"].items() if chat in row["chats"]), None)
            if owner is None and chat not in record["tombstones"]["chats"]:
                raise Conflict("The chat has no binding to remove")
            if owner is not None:
                if host is not None and owner != host:
                    raise Conflict("The chat belongs to another host")
                if revision is not None and record["hosts"][owner]["revision"] != revision:
                    raise Conflict("The host revision moved: the removal is refused")
            _bury(record, "chats", (chat,))
            if owner is not None:
                del record["hosts"][owner]["chats"][chat]
            record["codes"] = [code for code in record["codes"] if code["chat"] != chat]
            self._write(record)

    def rekey_due(self, auth):
        """Whether the key of one authenticated host is due to rotate: thirty days since it was enrolled or
        last promoted. A stale authentication is never due."""
        if (auth is None or not _host_id(auth.host) or not isinstance(auth.key_digest, str)
                or not protocol.KEY64.fullmatch(auth.key_digest)):
            return False
        with self._hold():
            self._check_folder()
            record = self._read()
            row = record["hosts"].get(auth.host)
            if (row is None or row["revision"] != auth.revision or row["key"] is None
                    or not self._matches(auth.host, row)):
                return False
            if not _same(row["key"], auth.key_digest):
                return False
            return self._now() - row["key_made"] >= protocol.KEY_ROTATION_SECONDS

    def stage_key(self, auth, new_key):
        """Stage a new key under the current one: the staged digest is stored, the old key stays until the
        first valid request under the new key promotes it and drops the old. A retry of the same stage is
        accepted; a second, different stage is a conflict."""
        if auth is None or not _host_id(auth.host):
            raise Conflict("A staged key needs the host authentication")
        if not isinstance(new_key, str) or not protocol.KEY64.fullmatch(new_key):
            raise Conflict("A staged key is 64 lower-case hex digits")
        staged = digest(new_key)
        with self._hold():
            self._check_folder()
            record = self._read()
            row = record["hosts"].get(auth.host)
            if (row is None or auth.host in record["tombstones"]["hosts"]
                    or not self._matches(auth.host, row)):
                raise Conflict("The host has no current grant to stage a key under")
            if row["revision"] != auth.revision:
                raise Conflict("The host revision moved: stage the key again")
            if row["key"] is None or not isinstance(auth.key_digest, str) \
                    or not _same(row["key"], auth.key_digest):
                raise Conflict("The staged key needs the current key authentication")
            if row["pending"] is not None and not _same(row["pending"], staged):
                raise Conflict("A staged key stands until it is used")
            row["pending"] = staged
            self._write(record, REMOVAL_ROOM)

    # The file: checked descriptors, one bounded read, one atomic replace per transaction.

    def _check_folder(self):
        try:
            info = os.lstat(self._folder)
        except OSError:
            raise Untrusted("The remote state folder must exist as a real directory of this process") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Untrusted("The remote state folder must be an exact 0700 directory of this process")

    def _open_lock(self):
        """The lock descriptor: exact 0600, a real regular file of this process with a single link. A lock this
        process creates is made at exact 0600 whatever the umask says; a lock that already exists is only ever
        checked, never repaired, so a wrong mode refuses the store. The name is the state name plus `.lock`,
        so it can never overlap the state or its temp file."""
        try:
            descriptor = os.open(self._lock_path,
                                 os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except FileExistsError:
            descriptor = None
        except OSError:
            raise Untrusted("The remote state lock must be a real file of this process") from None
        if descriptor is not None:
            try:
                os.fchmod(descriptor, 0o600)  # the umask never decides the mode of a lock this process made
            except OSError:
                os.close(descriptor)
                raise Untrusted("The remote state lock cannot be checked") from None
        else:
            try:
                descriptor = os.open(self._lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                raise Untrusted("The remote state lock must be a real file of this process") from None
        try:
            info = os.fstat(descriptor)
        except OSError:
            os.close(descriptor)
            raise Untrusted("The remote state lock cannot be checked") from None
        if not _own_file(info):
            os.close(descriptor)
            raise Untrusted("The remote state lock must be an exact 0600 single-link file of this process")
        return descriptor

    def _read(self):
        """The record, strictly. A missing file is the empty one; anything else must pass every check, or the
        whole record is refused and the file is left exactly as it is."""
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return _empty()
        except OSError:
            raise Untrusted("The remote state file must be a real file of this process") from None
        try:
            if not _own_file(os.fstat(descriptor)):
                raise Untrusted("The remote state file must be an exact 0600 single-link file of this process")
            data = b""
            while len(data) <= MAX_STATE_BYTES:
                chunk = os.read(descriptor, MAX_STATE_BYTES + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(descriptor)
        if len(data) > MAX_STATE_BYTES:
            raise Untrusted("The remote state file is over its bound")
        try:
            record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_not_a_number)
        except (ValueError, RecursionError, UnicodeDecodeError):
            raise Untrusted("The remote state file is not one bounded JSON object") from None
        if not _valid(record):
            raise Untrusted("The remote state record is not one of the family")
        return record

    def _bounded(self, record, limit):
        """The bytes of the record in at most `limit`, with the oldest removals forgotten: first those over the
        counts, then as many as the size needs, the chats before the hosts. A removed host of the configuration
        is never forgotten."""
        removed = record["tombstones"]
        removed["chats"] = removed["chats"][-MAX_REMOVED_CHATS:]
        free = [host for host in removed["hosts"] if host not in self._by_id]
        old, free = free[:-MAX_REMOVED_HOSTS], free[-MAX_REMOVED_HOSTS:]
        removed["hosts"] = [host for host in removed["hosts"] if host not in old]
        while True:
            data = json.dumps(record, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if len(data) <= limit:
                return data
            if removed["chats"]:
                del removed["chats"][0]
            elif free:
                removed["hosts"].remove(free.pop(0))
            else:
                raise Conflict("The remote state file would be over its bound")

    def _write(self, record, room=0):
        """One atomic replace of the whole record: a temp file of exact mode in the same folder, fsync,
        replace, and the folder fsync, so a crash leaves the old record or the new one, never half of one.
        `room` is what the write leaves free below the bound of the file."""
        if not _valid(record):
            raise Untrusted("The remote state record is not one of the family")
        data = self._bounded(record, MAX_STATE_BYTES - room)
        descriptor, temporary = tempfile.mkstemp(prefix="." + os.path.basename(self._path) + "-",
                                                 dir=self._folder)
        try:
            with os.fdopen(descriptor, "wb") as target:
                os.fchmod(target.fileno(), 0o600)
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self._path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        folder = os.open(self._folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    # Grant drift: a changed grant moves the host to a new revision and drops what is outside it.

    def _grant_for(self, host, row):
        configured = self._by_id.get(host)
        if row is None or "base_grant" not in row:
            return configured
        anchor = row["base_grant"]
        if configured is None and anchor is None:
            return interfaces.Grant(host, **_grant_arguments(row["grant"]))
        if anchor is None:
            return None  # a configured ID cannot inherit an independently created host's key
        if configured is not None and anchor == _grant_snapshot(configured):
            return interfaces.Grant(host, **_grant_arguments(row["grant"]))
        return configured

    def _matches(self, host, row):
        grant = self._grant_for(host, row)
        return grant is not None and row["grant"] == _grant_snapshot(grant)

    def _reconcile(self, record):
        """Apply the configured grants without reviving retired bindings or enrollment codes."""
        changed = False
        for host, row in tuple(record["hosts"].items()):
            grant = self._grant_for(host, row)
            configured = self._by_id.get(host)
            anchor_changed = (configured is not None and row.get("base_grant") is not None
                              and row["base_grant"] != _grant_snapshot(configured))
            if self._matches(host, row) and not anchor_changed:
                continue
            if grant is None:
                _bury(record, "hosts", (host,))
                _bury(record, "chats", row["chats"])
                record["codes"] = [code for code in record["codes"] if code["host"] != host]
                del record["hosts"][host]
            else:
                self._replace_grant(record, host, row, grant)
                if anchor_changed:
                    row.pop("base_grant")
            changed = True
        return changed

    @staticmethod
    def _replace_grant(record, host, row, grant):
        if row["revision"] >= protocol.MAX_N:
            raise Conflict("The host revision is at its limit")
        eligible = [(chat, data) for chat, data in row["chats"].items() if data["provider"] in grant.providers]
        kept = dict(sorted(eligible, key=lambda item: (item[1]["enrolled"], item[0]))[-grant.max_chats:])
        _bury(record, "chats", row["chats"].keys() - kept.keys())
        record["codes"] = [code for code in record["codes"] if code["host"] != host]
        row.update(revision=row["revision"] + 1, grant=_grant_snapshot(grant), chats=kept)

    def owner_hosts(self):
        """Read the current grants and safe binding metadata under a single version of the store."""
        with self._hold():
            self._check_folder()
            record = self._read()
            shown = {}
            for host in sorted(self._active_ids(record)):
                row = record["hosts"].get(host)
                grant = self._grant_for(host, row)
                if grant is not None and (row is None or self._matches(host, row)):
                    shown[host] = {"id": host, **_grant_snapshot(grant),
                                   "revision": row["revision"] if row else MIN_REVISION,
                                   "chats": tuple(_binding(host, row, chat, data)
                                                  for chat, data in sorted(row["chats"].items())) if row else ()}
            return shown

    def _active_ids(self, record):
        return (self._by_id.keys() | record["hosts"].keys()) - set(record["tombstones"]["hosts"])

    def save_grant(self, grant, revision=None):
        """Atomically create an owner grant, or update one at its current revision."""
        _grants((grant,))
        host = grant.id
        with self._hold():
            self._check_folder()
            record = self._read()
            row = record["hosts"].get(host)
            configured = self._by_id.get(host)
            if host in record["tombstones"]["hosts"]:
                raise Conflict("A removed host ID stays removed")
            if revision is None:
                if row is not None or configured is not None or len(self._active_ids(record)) >= protocol.MAX_GRANTS:
                    raise Conflict("The site has no room for this grant")
                made = _new_host(grant)
                made["base_grant"] = None
                record["hosts"][host] = made
            else:
                current = self._grant_for(host, row)
                if current is None or (row is not None and not self._matches(host, row)):
                    raise Conflict("The host has no current grant")
                made = row if row is not None else _new_host(current)
                if type(revision) is not int or made["revision"] != revision or revision >= protocol.MAX_N:
                    raise Conflict("The host revision moved")
                self._replace_grant(record, host, made, grant)
                made["base_grant"] = _grant_snapshot(configured) if configured is not None else None
                record["hosts"][host] = made
            self._write(record, REMOVAL_ROOM)
            return made["revision"]

    def transaction(self):
        """Hold the one exclusive flock for the block, for a listener or adapter operation that must not see
        a concurrent revocation land in the middle of it. Re-entrant in this process; blocking elsewhere."""
        return self._hold()

    def stamp(self):
        """What changes with every write of any process: each one puts a new file in place. None without a file."""
        try:
            info = os.lstat(self._path)
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_mtime_ns, info.st_size


def _bury(record, kind, ids):
    """Remember removed IDs, the newest last."""
    new = sorted(ids)
    record["tombstones"][kind] = [item for item in record["tombstones"][kind] if item not in new] + new


def _binding(host, row, chat, chat_row):
    return interfaces.Binding(chat, host, row["revision"], chat_row["provider"], chat_row["label"],
                              chat_row["enrolled"])


def _grant_snapshot(grant):
    return {"label": grant.label, "providers": list(grant.providers), "max_chats": grant.max_chats}


def _grant_arguments(snapshot):
    return {**snapshot, "providers": tuple(snapshot["providers"])}


def _new_host(grant):
    return {"revision": MIN_REVISION, "grant": _grant_snapshot(grant), "key": None,
            "key_made": None, "pending": None, "chats": {}}


def _valid_grant(snapshot):
    return (isinstance(snapshot, dict) and set(snapshot) == GRANT_FIELDS
            and _label(snapshot["label"]) and type(snapshot["max_chats"]) is int
            and 1 <= snapshot["max_chats"] <= protocol.MAX_CHATS_PER_GRANT
            and isinstance(snapshot["providers"], list) and bool(snapshot["providers"])
            and all(isinstance(item, str) and item in PROVIDERS for item in snapshot["providers"])
            and len(set(snapshot["providers"])) == len(snapshot["providers"]))


def _empty():
    return {"schema": SCHEMA, "hosts": {}, "codes": [],
            "tombstones": {"hosts": [], "chats": []}}


def _own_file(info):
    """An exact 0600 regular file of this process with a single link: no symlink (the open refused it), no
    hard link, and no other reader or writer."""
    return private.file(info) and info.st_nlink == 1


def _absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ValueError("The remote state file must be an absolute path")
    return value


def _host_id(value):
    return isinstance(value, str) and protocol.HOST_ID.fullmatch(value) is not None


def _label(value):
    return (isinstance(value, str) and 0 < len(value) <= MAX_NAME and value == value.strip()
            and value.isprintable())


def _grants(grants):
    if not isinstance(grants, (tuple, list)) or len(grants) > protocol.MAX_GRANTS:
        raise ValueError("The remote family holds at most eight grants")
    seen = set()
    for grant in grants:
        if (not isinstance(grant, interfaces.Grant) or not _host_id(grant.id) or grant.id in seen
                or not _label(grant.label) or not grant.providers
                or any(item not in PROVIDERS for item in grant.providers)
                or type(grant.max_chats) is not int or not 1 <= grant.max_chats <= protocol.MAX_CHATS_PER_GRANT):
            raise ValueError("A remote grant is a family ID, a label, providers of the family and a chat count")
        seen.add(grant.id)
    return tuple(grants)


def _unique(pairs):
    """One object of `json.loads`, refusing a repeated key at every depth."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("A repeated key")
    return result


def _not_a_number(name):
    """`json.loads` calls this for NaN and Infinity: the record holds only finite numbers."""
    raise ValueError("A number that is not finite")


def _hex64(value):
    return isinstance(value, str) and protocol.KEY64.fullmatch(value) is not None


def _valid(record):
    """Every check of the record before any part of it is trusted. An unknown schema, a duplicate ID, a bad
    field type or a dangling reference refuses the whole record."""
    if not isinstance(record, dict) or set(record) != {"schema", "hosts", "codes", "tombstones"}:
        return False
    if type(record["schema"]) is not int or record["schema"] != SCHEMA:
        return False
    hosts = record["hosts"]
    if not isinstance(hosts, dict) or len(hosts) > protocol.MAX_GRANTS:
        return False
    chats_seen = set()
    for host, row in hosts.items():
        if not _host_id(host) or not isinstance(row, dict) or set(row) - {"base_grant"} != HOST_FIELDS:
            return False
        if type(row["revision"]) is not int or not MIN_REVISION <= row["revision"] <= protocol.MAX_N:
            return False
        snapshot = row["grant"]
        anchor = row.get("base_grant")
        if not _valid_grant(snapshot) or (anchor is not None and not _valid_grant(anchor)):
            return False
        if row["key"] is not None and not _hex64(row["key"]):
            return False
        if (row["key"] is None) != (row["key_made"] is None):
            return False
        if row["key_made"] is not None and (type(row["key_made"]) is not int or row["key_made"] < 0):
            return False
        if row["pending"] is not None and not _hex64(row["pending"]):
            return False
        chats = row["chats"]
        if not isinstance(chats, dict) or len(chats) > snapshot["max_chats"] or (chats and row["key"] is None):
            return False
        for chat, chat_row in chats.items():
            if (not isinstance(chat, str) or not LINK_ID.fullmatch(chat) or chat in chats_seen
                    or not isinstance(chat_row, dict) or set(chat_row) != CHAT_FIELDS
                    or chat_row["provider"] not in snapshot["providers"] or not _label(chat_row["label"])
                    or type(chat_row["enrolled"]) is not int or chat_row["enrolled"] < 0):
                return False
            chats_seen.add(chat)
    if len(chats_seen) > protocol.MAX_SITE_CHATS:
        return False
    codes = record["codes"]
    if not isinstance(codes, list) or len(codes) > MAX_CODES:
        return False
    digests = set()
    tombstones = record["tombstones"]
    if not isinstance(tombstones, dict) or set(tombstones) != TOMB_FIELDS:
        return False
    for kind in TOMB_FIELDS:
        listed = tombstones[kind]
        if not isinstance(listed, list):
            return False
        shape = _host_id if kind == "hosts" else (lambda item: isinstance(item, str) and LINK_ID.fullmatch(item))
        if not all(shape(item) for item in listed):
            return False  # shape first: a dict or list item is unhashable, and the duplicate check needs hashes
        if len(set(listed)) != len(listed):
            return False
    for code in codes:
        if (not isinstance(code, dict) or set(code) != CODE_FIELDS
                or not _hex64(code["digest"]) or code["digest"] in digests
                or not _host_id(code["host"]) or not isinstance(code["chat"], str)
                or not LINK_ID.fullmatch(code["chat"]) or code["provider"] not in PROVIDERS
                or not _label(code["label"]) or type(code["issued"]) is not int or type(code["expires"]) is not int
                or code["expires"] <= code["issued"]
                or (code["used"] is not None and not _hex64(code["used"]))):
            return False
        digests.add(code["digest"])
        # A dangling code refuses the record: its host must hold a record, and its chat must not be removed.
        row = hosts.get(code["host"])
        if row is None or code["chat"] in tombstones["chats"]:
            return False
    if set(tombstones["chats"]) & chats_seen:
        return False
    if set(tombstones["hosts"]) & set(hosts):
        return False
    return True
