"""Live agent registration under a scoped owner grant.

The console configuration grants an owner account one registration folder. The owner runs `parlor-room link`
to write a small registration file there, and the room adds that session on its next read, with no restart.

A grant is the whole of what an owner can ask for: the providers, the path roots, the session count and whether
sends may be on. A registration never names a UID, an approval switch or a raw provider socket; the room fills the
owner UID from the grant, so a file cannot borrow another account's gate or app-server.
"""

import hashlib
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

from .audit import audit
from .site_config import MAX_NAME, session_id
from .transcript import TRANSCRIPT_FORMATS, process_start


PROVIDERS = ("codex", *TRANSCRIPT_FORMATS)
GRANT_KEYS = {"uid", "dir", "providers", "roots", "max_sessions", "send"}
FILE_KEYS = {"id", "label", "provider", "transcript", "owner_process", "input_socket", "read_socket", "send"}
FILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.json")
LINK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_FILE = 16 * 1024
MAX_SESSIONS = 16
MAX_FILES = 64
SCAN_SECONDS = 1


class Grant:
    def __init__(self, raw):
        if not isinstance(raw, dict) or set(raw) - GRANT_KEYS:
            raise ValueError(f"A registration grant holds only {', '.join(sorted(GRANT_KEYS))}")
        self.uid = raw.get("uid")
        if type(self.uid) is not int or self.uid <= 0:
            raise ValueError("A registration grant needs an unprivileged owner UID")
        self.dir = absolute(raw.get("dir"), "The registration folder")
        providers = raw.get("providers")
        if (not isinstance(providers, list) or not providers or len(set(providers)) != len(providers)
                or any(item not in PROVIDERS for item in providers)):
            raise ValueError(f"A grant names one or more providers from: {', '.join(PROVIDERS)}")
        self.providers = frozenset(providers)
        roots = raw.get("roots")
        if not isinstance(roots, list) or not 1 <= len(roots) <= 8:
            raise ValueError("A grant names one to eight path roots")
        self.roots = tuple(absolute(root, "A grant root") for root in roots)
        self.max_sessions = raw.get("max_sessions", 4)
        if type(self.max_sessions) is not int or not 1 <= self.max_sessions <= MAX_SESSIONS:
            raise ValueError(f"A grant allows 1 to {MAX_SESSIONS} sessions")
        self.send = raw.get("send", False)
        if type(self.send) is not bool:
            raise ValueError("A grant's send switch is true or false")

    def inside(self, path, *, resolved=False):
        real = path if resolved else os.path.realpath(path)
        roots = (os.path.realpath(root) for root in self.roots)
        return any(os.path.commonpath([real, root]) == root for root in roots)


def absolute(value, what):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ValueError(f"{what} must be an absolute path")
    return value


def parse_grants(raw):
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError("Configure registrations as a list of at most eight grants")
    grants = tuple(Grant(item) for item in raw)
    if len({os.path.realpath(grant.dir) for grant in grants}) != len(grants):
        raise ValueError("Each grant needs its own registration folder")
    return grants


def owned_by(path, uid, kind, *, follow_symlinks=True):
    """The path's target is of the given kind and belongs to the grant's owner."""
    try:
        info = os.stat(path) if follow_symlinks else os.lstat(path)
    except OSError:
        return False
    return info.st_uid == uid and kind(info.st_mode)


def process_owner(pid):
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None


def verify(grant, row, check_process=True):
    """Turn one registration into a session row, or raise ValueError with the reason.

    Paths are stored resolved, so a later swap of a link inside a root cannot point the room elsewhere, and the
    room checks them again on every read. The owner process is checked when the registration is new: after it
    exits, the transcript adapter withholds the transcript until the owner links the replacement.
    """
    if not isinstance(row, dict) or set(row) - FILE_KEYS:
        raise ValueError("A registration holds only " + ", ".join(sorted(FILE_KEYS)))
    identifier = session_id(row.get("id"))
    label = row.get("label")
    if label is not None and (not isinstance(label, str) or not 0 < len(label) <= MAX_NAME
                              or label != label.strip() or not label.isprintable()):
        raise ValueError(f"A label is 1 to {MAX_NAME} printable characters")
    provider = row.get("provider")
    # A JSON list or object is unhashable: check the type before the set lookup, or one bad file stops every read.
    if not isinstance(provider, str) or provider not in grant.providers:
        raise ValueError("The grant does not cover this provider")
    send = row.get("send", False)
    if type(send) is not bool or (send and not grant.send):
        raise ValueError("The grant does not allow sends")
    # A missing label stays None here; the registry names the row from its family when it adds it.
    session = {"id": identifier, "label": label, "provider": provider, "send": send}
    if provider == "codex":
        # Only the owner-filtered read endpoint: a raw app-server socket could carry approvals.
        if "transcript" in row or "owner_process" in row or "input_socket" in row:
            raise ValueError("A Codex registration names only its read socket")
        session.update(read_socket=checked_socket(grant, row.get("read_socket")), owner_uid=grant.uid)
        return session
    if "read_socket" in row:
        raise ValueError("A transcript registration has no read socket")
    transcript = os.path.realpath(absolute(row.get("transcript"), "The transcript"))
    if (not grant.inside(transcript, resolved=True)
            or not owned_by(transcript, grant.uid, stat.S_ISREG, follow_symlinks=False)):
        raise ValueError("The transcript must be an existing file of the owner inside a grant root")
    session.update(transcript=transcript, owner_uid=grant.uid)
    owner = row.get("owner_process")
    if owner is not None:
        if (not isinstance(owner, dict) or set(owner) != {"pid", "start_ticks"}
                or any(type(owner[key]) is not int or owner[key] <= 0 for key in owner)):
            raise ValueError("The owner process is a PID and its start ticks")
        if check_process and (process_owner(owner["pid"]) != grant.uid
                              or process_start(owner["pid"]) != owner["start_ticks"]):
            raise ValueError("The owner process is not a live process of the grant's owner")
        session["owner_process"] = dict(owner)
    if send:
        session.update(input_socket=checked_socket(grant, row.get("input_socket")), input_uid=grant.uid)
    elif "input_socket" in row:
        raise ValueError("An input socket needs send on")
    return session


def checked_socket(grant, path):
    path = absolute(path, "The socket")
    if not grant.inside(path) or not owned_by(path, grant.uid, stat.S_ISSOCK):
        raise ValueError("The socket must be a live socket of the owner inside a grant root")
    return os.path.realpath(path)


def unique_label(wanted, used):
    """The wanted label, numbered from 2 when another row already shows it ("Claude", "Claude 2")."""
    label, number = wanted, 1
    while label.casefold() in used:
        number += 1
        suffix = f" {number}"
        label = wanted[:MAX_NAME - len(suffix)].rstrip() + suffix
    used.add(label.casefold())
    return label


def family_name(provider):
    return provider.capitalize()


def safe_folder(grant):
    """The folder is a real directory that only its owner or root can change."""
    try:
        info = os.lstat(grant.dir)
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid in (0, grant.uid)
            and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def read_file(grant, path):
    """Read one registration without following a link; return its bytes, or None when it is not the owner's."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != grant.uid
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or info.st_size > MAX_FILE):
            return None
        return source.read(MAX_FILE + 1)


class Registry:
    """The sessions that owners registered at run time, read again at most once a second."""

    def __init__(self, grants, static_sessions, make_session):
        self.grants = grants
        self.static_ids = frozenset(static_sessions)
        self.static_labels = frozenset(session.label.casefold() for session in static_sessions.values())
        self.make_session = make_session
        self.lock = threading.Lock()
        self.scanned = None
        self.sessions = {}
        self.fingerprints = {}
        self.reported = {}

    def current(self):
        if not self.grants:
            return self.sessions
        with self.lock:
            if self.scanned is None or time.monotonic() - self.scanned >= SCAN_SECONDS:
                self.scan()
                self.scanned = time.monotonic()
            return self.sessions

    def scan(self):
        found, seen = [], set()
        for index, grant in enumerate(self.grants):
            found.extend(self.read_grant(index, grant, seen, {row[2]["id"] for row in found}))
        self.add_sessions(found)
        folder_keys = {(kind, index) for kind in ("folder", "files") for index in range(len(self.grants))}
        for key in set(self.reported) - seen - folder_keys:
            if self.reported.pop(key)[0] == "accepted":
                audit("register_agent", "removed")

    def read_grant(self, index, grant, seen, ids):
        """The verified rows of one grant folder as (key, fingerprint, row, kept session or None)."""
        if not safe_folder(grant):
            self.report(("folder", index), "refused")
            return []
        try:
            names = sorted(name for name in os.listdir(grant.dir) if FILE_NAME.fullmatch(name))
        except OSError:
            self.report(("folder", index), "refused")
            return []
        # A file past the limit is never opened and counts as absent, so its session leaves the list.
        if len(names) > MAX_FILES:
            self.report(("files", index), "refused")
        else:
            self.reported.pop(("files", index), None)
        rows = []
        for name in names[:MAX_FILES]:
            key = (index, name)
            seen.add(key)
            raw = read_file(grant, os.path.join(grant.dir, name))
            fingerprint = hashlib.sha256(raw).hexdigest() if raw is not None else None
            try:
                if raw is None or len(raw) > MAX_FILE:
                    raise ValueError("Not a registration file of the owner")
                if len(rows) >= grant.max_sessions:
                    raise ValueError("The grant's session count is used")
                previous = self.fingerprints.get(key)
                known = previous is not None and previous[0] == fingerprint and previous[1] in self.sessions
                row = verify(grant, json.loads(raw), check_process=not known)
                if known and previous[2] != row:
                    known = False
                    row = verify(grant, json.loads(raw))
                if row["id"] in self.static_ids or row["id"] in ids:
                    raise ValueError("Repeated session ID")
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                self.report(key, "refused", fingerprint)
                continue
            ids.add(row["id"])
            rows.append((key, fingerprint, row, self.sessions[previous[1]] if known else None))
            self.report(key, "accepted", fingerprint)
        return rows

    def add_sessions(self, found):
        """Keep unchanged sessions as they are and label the new ones so that no two rows show one name.

        Kept sessions hold their labels first, so a row that is already on a page never changes its name.
        """
        used = set(self.static_labels) | {kept.label.casefold() for *_, kept in found if kept is not None}
        sessions, fingerprints = {}, {}
        for key, fingerprint, row, kept in found:
            verified = dict(row)
            if kept is None:
                row["label"] = unique_label(row["label"] or family_name(row["provider"]), used)
            session = kept or self.make_session(row)
            sessions[session.id] = session
            fingerprints[key] = (fingerprint, session.id, verified)
        self.sessions, self.fingerprints = sessions, fingerprints

    def report(self, key, result, fingerprint=None):
        """Write one audit record when a registration's outcome changes, never one per scan."""
        if self.reported.get(key) != (result, fingerprint):
            self.reported[key] = (result, fingerprint)
            audit("register_agent", result)


def folder_tag(folder):
    """A short stable tag of the grant folder. Each grant has its own folder, so the tag keeps default IDs of
    different grants apart; the owner command can see only its own folder, never the others or the configuration."""
    return hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:8]


def default_id(folder, provider):
    """The next free `<provider>-<folder tag>-<n>` in this folder."""
    stem = f"{provider}-{folder_tag(folder)}"
    number = 1
    while (Path(folder) / f"{stem}-{number}.json").exists():
        number += 1
    return f"{stem}-{number}"


def link(folder, provider, *, transcript=None, read_socket=None, input_socket=None, pid=None,
         identifier=None, label=None, send=False):
    """Write a registration as the owner and return its session ID; the room verifies it on its next read."""
    folder = Path(absolute(str(folder), "The registration folder"))
    if provider not in PROVIDERS:
        raise ValueError(f"Choose a provider from: {', '.join(PROVIDERS)}")
    if identifier is None:
        identifier = default_id(folder, provider)
    if not LINK_ID.fullmatch(identifier):
        raise ValueError("A linked session ID is 1 to 64 letters, digits, hyphens or underscores")
    row = {"id": identifier, "provider": provider, "send": send}
    if label:
        row["label"] = label
    if provider == "codex":
        row["read_socket"] = absolute(read_socket, "The read socket")
    else:
        row["transcript"] = absolute(transcript, "The transcript")
        if input_socket:
            row["input_socket"] = absolute(input_socket, "The input socket")
        if pid is not None:
            ticks = process_start(pid)
            if ticks is None:
                raise ValueError("The owner process is not running")
            row["owner_process"] = {"pid": pid, "start_ticks": ticks}
    raw = json.dumps(row, indent=2).encode() + b"\n"
    target = folder / f"{identifier}.json"
    temporary = folder / f".{identifier}.{os.getpid()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return identifier


def unlink(folder, identifier):
    if not LINK_ID.fullmatch(identifier or ""):
        raise ValueError("Name a linked session ID")
    (Path(absolute(str(folder), "The registration folder")) / f"{identifier}.json").unlink()
