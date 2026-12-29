"""Live agent registration under a scoped owner grant.

The console configuration grants an owner account one registration folder. The owner runs `parlor-room link`
to write a small registration file there, and the room adds that session on its next read, with no restart.

A grant is the whole of what an owner can ask for: the providers, the path roots, the session count and whether
sends may be on. A registration never names a UID or a raw provider socket; the room fills the owner UID from the
grant, so a file cannot borrow another account's gate or app-server. With sends on, the owner of the account may turn
the answers to permission requests on (`approvals`) for a Claude Code or Gemini session of its own, and only the page's operator
or owner answers.
"""

import hashlib
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from pathlib import Path

from .audit import audit
from .site_config import (MAX_NAME, RESERVED_HANDLES, ROOM_HANDLE, TOKEN_SHA256, RoomMember, chosen_handle, handle_from,
                          session_id)
from .transcript import TRANSCRIPT_FORMATS, new_place, process_start


PROVIDERS = ("codex", *TRANSCRIPT_FORMATS)
GRANT_KEYS = {"uid", "dir", "providers", "roots", "max_sessions", "send"}
# What `link --room` adds. The last two belong together, and a handle never comes without them. The folder can be readable
# for a group, so the file has the hash of the token and never the token.
ROOM_KEYS = ("handle", "token_sha256", "wake_socket")
LINK_KEYS = ROOM_KEYS[1:]
# What `join` adds: the link waits for the tap of the person at the page (design first-install.md, section 4). The
# program is for the words of the page, the folder is only shown, and `wake` says whether its owner lets it be woken.
ASK_KEYS = ("program", "folder", "wake")
PROGRAMS = ("claude", "codex", "agy", "gemini")
MAX_FOLDER = 200
FILE_KEYS = {"id", "label", "provider", "transcript", "owner_process", "input_socket", "read_socket", "send",
             "approvals", "asks", *ROOM_KEYS}
# The owner's own files, made once by the first `link --room` of an account.
FILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.json")
LINK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_FILE = 16 * 1024
MAX_SESSIONS = 16
MAX_FILES = 64
SCAN_SECONDS = 1
CONFIRM_LOOKS = 6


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


def room_fields(grant, row):
    """The checked fields of `link --room`, or {}. The rules are those of a member row of the configuration, but the handle
    can be missing: the server then keeps the one that it accepted before, or the agent has none yet."""
    if not any(key in row for key in ROOM_KEYS):
        return {}
    if any(key not in row for key in LINK_KEYS):
        raise ValueError("A registration for the rooms holds " + " and ".join(LINK_KEYS))
    named = {}
    if "handle" in row:
        check_handle(row["handle"])
        named["handle"] = row["handle"]
    digest = row["token_sha256"]
    if not isinstance(digest, str) or not TOKEN_SHA256.fullmatch(digest):
        raise ValueError("The token_sha256 is 64 lower-case hex digits")
    path = absolute(row["wake_socket"], "The wake socket")
    # The endpoint can start later, so there may be nothing yet. What is there must be a socket of the owner. The folder of
    # the registrations is as good a place as a root: only its owner writes there.
    folder = os.path.realpath(grant.dir)
    if not grant.inside(path) and os.path.commonpath([os.path.realpath(path), folder]) != folder:
        raise ValueError("The wake socket must lie inside a grant root or the registration folder")
    if os.path.lexists(path) and not owned_by(path, grant.uid, stat.S_ISSOCK):
        raise ValueError("The wake socket must be a socket of the owner")
    return {**named, "token_sha256": digest, "wake_socket": os.path.realpath(path)}


def check_handle(handle):
    if not isinstance(handle, str) or not ROOM_HANDLE.fullmatch(handle) or handle in RESERVED_HANDLES:
        raise ValueError("A handle is 2 to 24 characters of a-z, 0-9 and -, and not a reserved word")


def asked(row):
    """The checked field `asks` as `{"asks": ...}`, or {} for a link without it. Such a link waits for the tap, and the
    server keeps the answer by the hash of its token, so it holds the fields of the rooms too."""
    if "asks" not in row:
        return {}
    asks = row["asks"]
    if not isinstance(asks, dict) or set(asks) != set(ASK_KEYS):
        raise ValueError("The field asks holds exactly " + ", ".join(ASK_KEYS))
    program, folder, wake = (asks[key] for key in ASK_KEYS)
    if not isinstance(program, str) or program not in PROGRAMS:
        raise ValueError(f"The program of a link that asks is one of: {', '.join(PROGRAMS)}")
    if (not isinstance(folder, str) or not 0 < len(folder) <= MAX_FOLDER or folder != folder.strip()
            or not folder.isprintable()):
        raise ValueError(f"The folder of a link that asks is 1 to {MAX_FOLDER} printable characters")
    if type(wake) is not bool:
        raise ValueError("The wake word of a link that asks is true or false")
    if any(key not in row for key in LINK_KEYS):
        raise ValueError("A link that asks holds " + " and ".join(LINK_KEYS))
    return {"asks": {"program": program, "folder": folder, "wake": wake}}


def verify(grant, row, check_process=True, away=False):
    """Turn one registration into a session row, or raise ValueError with the reason.

    Paths are stored resolved, so a later swap of a link inside a root cannot point the room elsewhere, and the
    room checks them again on every read. The owner process is checked when the registration is new: after it
    exits, the transcript adapter withholds the transcript until the owner links the replacement.

    With `away` the row passes also when its process ended or a socket of it is gone; every other check is the same.
    Such a row opens no session: the registry keeps the session that it has, or shows an away row.
    """
    check_process = check_process and not away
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
    approvals = row.get("approvals", False)
    if type(approvals) is not bool:
        raise ValueError("The approvals word of a registration is true or false")
    if approvals and not (send and provider in ("claude", "gemini")):
        raise ValueError("Answers to permission requests need a Claude Code or Gemini session with sends on")
    # A missing label stays None here; the registry names the row from its family when it adds it.
    session = {"id": identifier, "label": label, "provider": provider, "send": send, **room_fields(grant, row), **asked(row)}
    if approvals:
        session["approvals"] = True
    if provider == "codex":
        # Only the owner-filtered read endpoint: a raw app-server socket could carry approvals.
        if "transcript" in row or "owner_process" in row or "input_socket" in row:
            raise ValueError("A Codex registration names only its read socket")
        session.update(read_socket=checked_socket(grant, row.get("read_socket"), away), owner_uid=grant.uid)
        return session
    if "read_socket" in row:
        raise ValueError("A transcript registration has no read socket")
    given = absolute(row.get("transcript"), "The transcript")
    transcript = os.path.realpath(given)
    owner = row.get("owner_process")
    # A pinned process that has no message yet has no file yet: Claude Code makes it with the first message, and
    # another one after `/clear`. Then the path is written with no link in it, and the folder that will hold the
    # file is the owner's. Without a pinned process nobody could say whose file comes, so a file must exist.
    unborn = owner is not None and given == transcript and not os.path.lexists(transcript)
    if not grant.inside(transcript, resolved=True) or not (
            new_place(transcript, grant.uid) if unborn
            else owned_by(transcript, grant.uid, stat.S_ISREG, follow_symlinks=False)):
        raise ValueError("The transcript must be a file of the owner inside a grant root; only with an owner process "
                         "it can be a file that comes later, in a folder of the owner and with no link in its path")
    session.update(transcript=transcript, owner_uid=grant.uid)
    if owner is not None:
        if (not isinstance(owner, dict) or set(owner) != {"pid", "start_ticks"}
                or any(type(owner[key]) is not int or owner[key] <= 0 for key in owner)):
            raise ValueError("The owner process is a PID and its start ticks")
        if check_process and (process_owner(owner["pid"]) != grant.uid
                              or process_start(owner["pid"]) != owner["start_ticks"]):
            raise ValueError("The owner process is not a live process of the grant's owner")
        session["owner_process"] = dict(owner)
    if send:
        session.update(input_socket=checked_socket(grant, row.get("input_socket"), away), input_uid=grant.uid)
    elif "input_socket" in row:
        raise ValueError("An input socket needs send on")
    return session


def checked_socket(grant, path, away=False):
    """The resolved path of a socket of the owner inside a grant root. With `away` nothing has to be at the path: a
    helper that starts again takes its socket away for some seconds. What is there is still a socket of the owner."""
    path = absolute(path, "The socket")
    gone = away and not os.path.lexists(path)
    if not grant.inside(path) or not (gone or owned_by(path, grant.uid, stat.S_ISSOCK)):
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
    """Read one registration without following a link; return its bytes, or None when it is not a file of the owner or
    cannot be read. The descriptor is closed on every way out."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # Checked before `fdopen`, which raises for a folder and then leaves the descriptor open.
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != grant.uid
                    or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or info.st_size > MAX_FILE):
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                return source.read(MAX_FILE + 1)
        finally:
            os.close(descriptor)
    except OSError:
        return None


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
        self.holders = {}  # session ID -> the key of the file that has it, also while that file is refused for a time
        self.reported = {}
        self.links = {}  # session ID -> the RoomMember of a registration for the rooms
        self.taken = {}  # the same for one whose handle another agent has: its session is shown, and it is not linked
        self.handles = {}  # the handles of the configuration -> member ID; the start of the rooms sets it
        self.kept = {}  # session ID -> the handle that was accepted before; the catalog of the rooms sets it
        # session ID -> the checked row of each registration for the rooms, and of each other one whose ID is in `tapped`;
        # `onboard.powers` reads it.
        self.checked = {}
        self.tapped = {}  # agent ID -> the handle that the page gave it, or None; `onboard.powers` sets it
        self.rows = {}  # session ID -> the checked row of every registration; `link_health` asks its sockets

    def linked(self):
        """The agents that registered for the rooms, by session ID."""
        self.current()
        return self.links

    def handle_of(self, row):
        """The handle of a registration for the rooms: its own, or the one that was accepted before. A link that asks only
        suggests one, and so does the link of an agent that the page has answered: it takes no handle from anybody, and
        its record has none."""
        if "token_sha256" not in row or "asks" in row or row["id"] in self.tapped:
            return None
        return row.get("handle") or self.kept.get(row["id"])

    def is_free(self, row, rows):
        """Whether no other agent has the handle of this row: one of the configuration, one that is linked already, one that
        was linked before, one that the page gave, or one that was read before in this scan. The one that has it keeps it,
        whatever the names of the files are."""
        handle = self.handle_of(row)
        if handle is None:
            return True
        holders = {self.handles.get(handle), *(member_id for member_id, member in self.links.items() if member.handle == handle),
                   *(member_id for member_id, kept in self.kept.items() if kept == handle),
                   *(member_id for member_id, given in self.tapped.items() if given == handle),
                   *(other["id"] for other in rows if self.handle_of(other) == handle and other["id"] not in self.refused)}
        return not holders - {None, row["id"]}

    def current(self):
        return self.snapshot()[0]

    def snapshot(self):
        """The sessions, the links, the taken ones and the checked rows of one and the same read, so that nobody is in
        one of them and not yet in another."""
        if not self.grants:
            return self.sessions, self.links, self.taken, self.checked
        with self.lock:
            if self.scanned is None or time.monotonic() - self.scanned >= SCAN_SECONDS:
                self.scan()
                self.scanned = time.monotonic()
            return self.sessions, self.links, self.taken, self.checked

    def scan(self):
        found, seen = [], set()
        self.refused = set()  # the session IDs of this scan with a handle of another agent
        self.named = {}  # the key of each file of this scan that passed its checks -> the session ID in it
        for index, grant in enumerate(self.grants):
            found.extend(self.read_grant(index, grant, seen, [row[2] for row in found]))
        self.add_sessions(found)
        # A file keeps its ID through a temporary refusal, including when its folder cannot be read.
        self.holders = {**{identifier: key for identifier, key in self.holders.items()
                           if self.named.get(key, identifier) == identifier
                           and (key in seen or self.holder_exists(key))},
                        **{identifier: key for key, (_, identifier, _) in self.fingerprints.items()}}
        folder_keys = {(kind, index) for kind in ("folder", "files") for index in range(len(self.grants))}
        for key in set(self.reported) - seen - folder_keys:
            if self.reported.pop(key)[0] in ("accepted", "handle_taken"):
                audit("register_agent", "removed")

    def is_held(self, identifier, key):
        """Whether another file, of this folder or of another grant, has this session ID and is still there. The one that
        has it keeps it, whatever the order of the grants and of the names is."""
        holder = self.holders.get(identifier)
        return holder not in (None, key) and self.holder_exists(holder)

    def holder_exists(self, key):
        """Keep the reservation when access fails and the file's absence cannot be confirmed."""
        index, name = key
        try:
            os.lstat(os.path.join(self.grants[index].dir, name))
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        return True

    def read_grant(self, index, grant, seen, before):
        """The verified rows of one grant folder as (key, fingerprint, row, kept session or None), in name order. `before`
        are the rows of the folders that were read first."""
        ids = {row["id"] for row in before}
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
        # The files whose sessions are listed come first, so a new file gets only a place that is left.
        for name in sorted(names[:MAX_FILES], key=lambda name: (index, name) not in self.fingerprints):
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
                held = self.sessions.get(previous[1]) if previous is not None else None
                # An away row is never known: each scan makes the full check, so the full session comes as soon as
                # the link passes it, also when the file did not change.
                full = held is not None and not getattr(held, "away", False)
                known = full and previous[0] == fingerprint
                data, stays = json.loads(raw), False
                try:
                    row = verify(grant, data, check_process=not known)
                    if known and previous[2] != row:
                        known = False
                        row = verify(grant, data)
                except ValueError:
                    row = self.away_row(verify(grant, data, away=True), previous[2] if full else None)
                    known, stays = False, held is not None and previous[2] == row
                self.named[key] = row["id"]
                if row["id"] in self.static_ids or row["id"] in ids or self.is_held(row["id"], key):
                    raise ValueError("Repeated session ID")
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                self.report(key, "refused", fingerprint)
                continue
            free = self.is_free(row, before + [other for _, _, other, _ in rows])
            if not free:
                self.refused.add(row["id"])
            ids.add(row["id"])
            rows.append((key, fingerprint, row, held if known or stays else self.same_agent(previous, row)))
            self.report(key, "accepted" if free else "handle_taken", fingerprint)
        # The page lists them in name order, whichever was read first.
        return sorted(rows, key=lambda found: found[0])

    def away_row(self, row, before):
        """What a scan does with a registration that passed every check but those of its process and its sockets
        (design relink-after-a-restart.md, section 9). `before` is the row of the full session that the page has for
        it, or None.

        The same row is returned as it is: the session stays the same object while only its process or its sockets
        are gone, as when its helper starts again. Else a link of `join` (with `asks`) of an agent that has an answer
        of the person gives an away row, marked `away`: its ID, its name and its program, and no transcript and no
        socket. `Settings.sessions` shows it only when that answer is "allowed". Every other link is refused, as
        before."""
        if before == row:
            return row
        if "asks" not in row or row["id"] not in self.tapped:
            raise ValueError("The owner process or a socket of the registration is gone")
        return {**row, "away": True}

    def same_agent(self, previous, row):
        """The session of a registration with the same ID in which one thing alone changed, and every other field,
        the hash of the agent's value too, is the same. The session stays, so its name stays, and its rooms and powers
        go by its ID. `verify` has just seen that the process lives. None for every other change: that is a new
        session, as before. An away row is never kept.

        The transcript, with the same pinned process: the agent started another conversation (Claude Code after
        `/clear`). The pinned process: the session started again and its helper wrote the new process into the link.
        The adapter takes it with a new view, and nothing is sent again."""
        session = self.sessions.get(previous[1]) if previous is not None else None
        if session is None or getattr(session, "away", False):
            return None
        before = previous[2]
        changed = [key for key in ("transcript", "owner_process") if before.get(key) != row.get(key)]
        if (len(changed) != 1 or before.get("owner_process") is None or row.get("owner_process") is None
                or {**before, changed[0]: None} != {**row, changed[0]: None}):
            return None
        change = getattr(getattr(session, "adapter", None), "follow" if changed[0] == "transcript" else "relink", None)
        if not callable(change):
            return None
        change(row[changed[0]])
        return session

    def add_sessions(self, found):
        """Keep unchanged sessions as they are and label the new ones so that no two rows show one name.

        Kept sessions hold their labels first, so a row that is already on a page never changes its name.
        """
        used = set(self.static_labels) | {kept.label.casefold() for *_, kept in found if kept is not None}
        sessions, fingerprints, links, taken, checked, rows = {}, {}, {}, {}, {}, {}
        for key, fingerprint, row, kept in found:
            verified = dict(row)
            if kept is None:
                row["label"] = unique_label(row["label"] or family_name(row["provider"]), used)
            # A row with the mark `away` gives an away row and no session with an adapter.
            session = kept or self.make_session(row)
            sessions[session.id] = session
            fingerprints[key] = (fingerprint, session.id, verified)
            rows[session.id] = verified
            if "token_sha256" in verified:
                checked[session.id] = verified
                (taken if session.id in self.refused else links)[session.id] = RoomMember(
                    session.id, self.handle_of(verified), *(verified[key] for key in LINK_KEYS))
            elif session.id in self.tapped:
                # A link without the fields of the rooms takes no answered agent away from the tap.
                checked[session.id] = verified
        self.sessions, self.fingerprints, self.links, self.taken, self.checked = sessions, fingerprints, links, taken, checked
        self.rows = rows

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


def at_terminal():
    """A person can read a question of this command and answer it."""
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def suggestion(*names):
    """The first of these names that gives a handle, as that handle, or None."""
    for name in names:
        try:
            return chosen_handle(handle_from(name or ""))
        except ValueError:
            continue
    return None


def ask_handle(label, identifier):
    """The handle that the person at the terminal says yes to, or None. The label can come from the agent, so nothing is
    taken from it without that yes: Enter, the end of the input and a script all mean no."""
    if not at_terminal():
        return None
    suggested = suggestion(label, identifier)
    question = f"Use @{suggested}? [y/N, or another name] " if suggested else "The @ name of this agent? [Enter for none] "
    while True:
        try:
            answer = input(question).strip().removeprefix("@")
        except EOFError:
            return None
        if answer.lower() in ("", "n", "no"):
            return None
        if answer.lower() in ("y", "yes"):
            if suggested:
                return suggested
            continue
        try:
            check_handle(answer)
        except ValueError as error:
            print(error)
            continue
        return answer


def accepted_handle(target):
    """The handle in the registration that this link replaces, or None. It got there by --handle or by a yes."""
    try:
        with open(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            handle = json.loads(source.read(MAX_FILE))["handle"]
        check_handle(handle)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None
    return handle


def link(folder, provider, *, transcript=None, read_socket=None, input_socket=None, pid=None,
         identifier=None, label=None, send=False, room=None):
    """Write a registration as the owner and return its session ID; the room verifies it on its next read. `room` has the
    values of ROOM_KEYS (`join`). When it has no handle, the one of the registration before stays, or the person at the
    terminal is asked."""
    folder = Path(absolute(str(folder), "The registration folder"))
    if provider not in PROVIDERS:
        raise ValueError(f"Choose a provider from: {', '.join(PROVIDERS)}")
    if identifier is None:
        identifier = default_id(folder, provider)
    if not LINK_ID.fullmatch(identifier):
        raise ValueError("A linked session ID is 1 to 64 letters, digits, hyphens or underscores")
    row = {"id": identifier, "provider": provider, "send": send, **(room or {})}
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
    target = folder / f"{identifier}.json"
    if room is not None and "handle" not in room:
        handle = accepted_handle(target) or ask_handle(label, identifier)
        if handle is not None:
            row["handle"] = handle
        else:
            print("No @ name was given. An agent that has none yet can join no room: link it once with --handle.")
    raw = json.dumps(row, indent=2).encode() + b"\n"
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


def own_file(path, text):
    """Make one new file of the owner with mode 0600. One that is there stays, and the answer is then False."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as target:
        os.fchmod(target.fileno(), 0o600)
        target.write(text)
        target.flush()
        os.fsync(target.fileno())
    return True


def join(folder, identifier, handle, *, pinned=True, wake_socket=None, read_socket=None, member_socket=None, console_uid=None, wake=True):
    """What `link --room` does as the owner: return the member file, the values of ROOM_KEYS and the lines to print. Without a
    handle the values have none, and `link` asks for one.

    The first time, while the account has no member file, it makes three files: the token, the wake switch (not with `wake`
    false) and last the member file. With a member file nothing of the owner is changed. The link runs at every start of a
    session, and an owner who removed the switch has stopped the wakes: no later link starts them again.

    Agents of one account share that file and its token, because the server can walk from a caller to its session. A session
    with no pinned process (`pinned` false, every Codex session) has nothing to walk to, so it gets a member file and a token
    of its own.
    """
    from .onboard.paths import owner_folder
    from .room import cli
    if not identifier or not LINK_ID.fullmatch(identifier):
        raise ValueError("--room needs --id: a room remembers an agent by it, so it must be the same at each start")
    if handle is not None:
        check_handle(handle)
    home = owner_folder()
    name = ("member", "agent") if pinned else (f"agent-{identifier}",) * 2
    member_file, token_file, switch = home / f"{name[0]}.json", home / f"{name[1]}.token", home / "wake.enabled"
    lines = []
    if not os.path.lexists(member_file):
        if member_socket is None or console_uid is None:
            raise ValueError("The first link of this account, and of each agent without --pid, needs --socket, the member socket of the site, and "
                             "--console-uid, the number of the account that runs Parlor Room")
        if type(console_uid) is not int or console_uid <= 0:
            raise ValueError("--console-uid is the number of an unprivileged account")
        absolute(member_socket, "The member socket")
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Any member file says that the owner has decided about the wakes before.
        first = not any(home.glob("*.json"))
        own_file(token_file, secrets.token_hex(32) + "\n")
        if wake and first:
            own_file(switch, "enabled\n")
        own_file(member_file, json.dumps({**({} if pinned else {"id": identifier}), "kind": "local", "socket": member_socket, "console_uid": console_uid,
                                          "token_file": str(token_file)}, indent=2) + "\n")
        lines.append(f"Made {member_file} and its token.")
    member = cli.load_member(str(member_file), shared=True)
    if not pinned:
        lines.append("This session has no pinned process, so it has a member file of its own. Start it with "
                     f"PARLOR_ROOM_MEMBER={member_file}")
    if not os.path.lexists(switch):
        lines.append(f"Wakes are off. To turn them on: (umask 077; printf 'enabled\\n' > {switch})")
    if wake_socket is None and read_socket is not None:
        # The bridge of a Codex session answers the wake on its read socket.
        wake_socket = read_socket
        lines.append(f'Its bridge answers the wakes: give its owner config "wake_enable_file": "{switch}" '
                     f'and "member_file": "{member_file}".')
    else:
        wake_socket = wake_socket or str(Path(folder) / f"{identifier}.wake.sock")
        lines.append("Start its wake endpoint with: python3 -m parlor_room.room.wake_owner WAKE_FILE, where the wake file has "
                     f'"wake_socket": "{wake_socket}" and "enable_file": "{switch}".')
    digest = hashlib.sha256(cli.read_token(member.token_file).encode()).hexdigest()
    named = {} if handle is None else {"handle": handle}
    return member_file, {**named, "token_sha256": digest, "wake_socket": absolute(wake_socket, "The wake socket")}, lines


def confirm(member_file, identifier, handle):
    """Ask the site whether it took the link, with the one request that needs no session: an `idle` note, which only asks for
    a look. A handle of another agent is a ValueError. Otherwise return a line for the owner, or None when all is well."""
    from .room import cli
    file = cli.load_member(str(member_file), shared=True)
    for attempt in range(CONFIRM_LOOKS):
        if attempt:
            time.sleep(SCAN_SECONDS / 2)
        try:
            cli.call(file, "idle", member=identifier)
            return None
        except cli.Refused as refusal:
            if refusal.error == "handle_taken":
                raise ValueError(f"The handle {handle or 'of this link'} belongs to another agent of the site. The session is "
                                 "shown, but it can join no room: link it again with another --handle") from None
            if refusal.error == "member_not_active":
                return None  # Known, and in no room yet.
        except cli.NoAnswer:
            return "The site does not answer now, so this link is not checked."
    return "The site did not take this link for the rooms. Its administrator finds the reason in the audit log."


def unlink(folder, identifier):
    if not LINK_ID.fullmatch(identifier or ""):
        raise ValueError("Name a linked session ID")
    (Path(absolute(str(folder), "The registration folder")) / f"{identifier}.json").unlink()
