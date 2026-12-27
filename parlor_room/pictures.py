"""The pictures of the one-to-one chats (docs/designs/images-in-a-chat.md, sections 3 to 6): two places, one module.

- `Pictures` is the server's list: `pictures.sqlite` beside the access file, with the files below `images/`. It also
  keeps the submissions, so that one press on Send stays one send, also after a restart.
- `Owner` is the folder of the account that runs an agent. `issue` fixes there whose picture it is, and `redeem` gives
  the bytes only to the same session and the same tool call.

The check of the bytes and the writing of a file are those of the room (`room/images.py`). Both places open a file in
one way only, `Place.read`. No function takes a path or a file name from a caller: an ID is 32 hex digits, and the name
is made here. A no is a `Refusal`, as in the room.
"""

import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from weakref import WeakKeyDictionary

from .onboard.paths import NAME, own_folder
from .room import image_check, images, store
from .room.cli import clean_body
from .room.pipeline import Refusal


DATABASE_NAME = "pictures.sqlite"
# Another place for the owner's folder: for tests, and for a sandbox that cannot write in the usual one.
FOLDER_VARIABLE = "PARLOR_ROOM_PICTURES"

MIB = 1024 ** 2
PAGE_BYTES, SHOW_BYTES = MIB, 5 * MIB
TOTAL_BYTES = 1024 * MIB
MAX_CAPTION = 200
MAX_PICTURES = 4  # of one submission

MAX_WAITING, WAITING_SECONDS = 8, 3600
UPLOAD_LIMIT, UPLOAD_WINDOW = 20, 600
# A picture makes room for a new one only when it is older than the first, and none stays longer than the second.
ROOM_SECONDS, KEEP_SECONDS = 24 * 3600, 30 * 24 * 3600
# How often a running server looks for what is too old. Every other call looks too.
SWEEP_SECONDS = 3600

HEX_ID = re.compile(r"[0-9a-f]{32}")
# The only names that are ever opened: those of this module, and `<pid>.json` of a gate.
FILE_NAME = re.compile(r"[0-9a-f]{32}\.(?:png|jpg|webp|txt|json)|[0-9]{1,10}\.json")
TEMPORARY_NAME = re.compile(r"tmp-[0-9a-f]{32}")
MAX_RECORD = 4096  # a receipt, a caption or the file of a gate, in bytes

# From each state, the states that can follow. `delivered` and `unsent` are final.
MOVES = {"asked": ("delivered", "unsent", "unsure"), "unsure": ("delivered",)}

SCHEMA = (
    # `message_id` of an agent's picture is the ID of its tool call, and `client_id` that of its receipt.
    """CREATE TABLE IF NOT EXISTS pictures (
        id TEXT PRIMARY KEY,
        session TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('person', 'agent')),
        device TEXT NOT NULL,
        client_id TEXT,
        submission TEXT,
        place INTEGER,
        message_id TEXT,
        type TEXT NOT NULL,
        size INTEGER NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        caption TEXT NOT NULL,
        created_at REAL NOT NULL,
        removed_at REAL,
        UNIQUE (session, device, client_id),
        UNIQUE (submission, place))""",
    # `pictures` holds the IDs that the request named, in their order: `unsent` frees the pictures, and the same request
    # must still be known afterwards. The statement below is not the whole of that table: `add_strip_hash` gives
    # `submissions` one more column, `strip_hash`, the hash of the text without the space or the line end around it. A
    # provider can keep the text so, so a receipt confirms the send by either hash.
    """CREATE TABLE IF NOT EXISTS submissions (
        id TEXT PRIMARY KEY,
        session TEXT NOT NULL,
        device TEXT NOT NULL,
        direction TEXT NOT NULL,
        pictures TEXT NOT NULL,
        again TEXT,
        text_hash TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('asked', 'delivered', 'unsent', 'unsure')),
        message_id TEXT,
        created_at REAL NOT NULL,
        UNIQUE (session, message_id))""",
    "CREATE INDEX IF NOT EXISTS picture_messages ON pictures(session, message_id)",
)


def add_strip_hash(connection):
    """Give `submissions` the column of the hash of the text without the ends around it. The first transaction of every
    process calls this; the check below is what keeps it from altering a table that already has the column. The rows
    written before keep no second hash."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(submissions)")}
    if "strip_hash" not in columns:
        connection.execute("ALTER TABLE submissions ADD COLUMN strip_hash TEXT")


def no_picture():
    """The one answer for a picture that is not there, is not the caller's, or has a file that cannot be trusted."""
    return Refusal(404, "no_picture")


def is_id(value):
    return isinstance(value, str) and HEX_ID.fullmatch(value) is not None


def is_name(value):
    """Whether this can be the ID of a session, a device, a message or a tool call."""
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable()


def one_line(text):
    """A caption as it is kept: one line without control characters, at most 200 characters."""
    return " ".join(clean_body(text).split())[:MAX_CAPTION].rstrip()


def cleaned(data, limit, declared=None):
    """The `Image` and the clean bytes. Without a declared type the bytes alone say it."""
    if len(data) > limit:
        raise Refusal(413, "body_too_large")
    if declared is None:
        try:
            declared = image_check.inspect(data).type
        except ValueError as error:
            raise (Refusal(415, "image_type") if str(error) == "type" else Refusal(422, "invalid_image")) from error
    image, clean = images.Upload.checked(data, declared)
    # The clean block for the orientation can be a few bytes longer than a very short one.
    if len(clean) > limit:
        raise Refusal(413, "body_too_large")
    return image, clean


class Place(images.Folder):
    """A private folder of pictures. Writing is that of the room's images; `read` is the one way to open a file."""

    # The only names that `read` opens. The list of the files (`files.py`) has another.
    names_read = FILE_NAME

    @staticmethod
    def private(info, is_kind):
        if not is_kind(info.st_mode):
            raise ValueError("Another kind of entry")
        store.Database.check_private(info, "entry of the picture folder")

    @contextmanager
    def opened(self):
        """The folder as a descriptor. Neither it nor the one above it, `outer`, is a link or open to others."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        folder = os.open(self.outer, flags)
        try:
            self.private(os.fstat(folder), stat.S_ISDIR)
            if self.path != self.outer:
                above, folder = folder, os.open(self.path.name, flags, dir_fd=folder)
                os.close(above)
                self.private(os.fstat(folder), stat.S_ISDIR)
            yield folder
        finally:
            os.close(folder)

    def read(self, name, limit, after=None):
        """The bytes of one file, or None. Only a plain file of this account with one name, not open to others and not
        over the limit, is read; with `after`, only one that was written later than that time. The checks are made on the
        open file, so nothing can change places after them."""
        if not self.names_read.fullmatch(name):
            return None
        try:
            with self.opened() as folder:
                # O_NONBLOCK: a pipe that somebody put there must not hang the server.
                descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                try:
                    info = os.fstat(descriptor)
                    self.private(info, stat.S_ISREG)
                    if info.st_nlink != 1 or info.st_size > limit or (after is not None and info.st_mtime <= after):
                        return None
                    with open(descriptor, "rb", closefd=False) as source:
                        data = source.read(limit + 1)
                finally:
                    os.close(descriptor)
        except (OSError, ValueError):
            return None
        return data if len(data) <= limit else None


# The server's list.


class ListDatabase(store.Database):
    """The file of the list. Only `store.py` speaks to SQLite, so the connection is that of the room's store."""

    def check_files(self):
        """As for a room, but the folder is that of the access file: others may read it, and none may write it."""
        path = Path(self.room.database)
        with self.files:
            info = os.lstat(path.parent)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise ValueError("The access folder must belong to this account and not be writable by others")
            with suppress(FileExistsError):
                os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("The list of the pictures is a link or not a regular file")
            self.check_private(info, "list of the pictures")


@dataclass
class Work:
    """One open transaction. A file is written before its row commits and deleted after its row is gone, so a stop at
    any point leaves at most a file too many, which the next sweep removes."""

    execute: object
    now: float
    written: list = field(default_factory=list)
    gone: list = field(default_factory=list)


@dataclass(frozen=True)
class Submission:
    id: str
    state: str
    started: bool  # True for the one call that made it: only this one may send
    pictures: tuple  # the IDs that are bound to it, in their order


class Pictures:
    """The list of one server. `of` gives the one object that all requests share.

    `files.Files` is this list for other files: what differs there is in the attributes and small methods below."""

    database_name = DATABASE_NAME
    schema = SCHEMA
    place_class = Place
    most = MAX_PICTURES  # of one submission
    noun = "picture"  # in the words of a refusal
    repeatable = ("unsure",)  # the states of a submission that a person may send once more

    def __init__(self, folder, clock=time.time):
        self.database = ListDatabase(SimpleNamespace(id="", database=str(Path(folder) / self.database_name)))
        self.place = self.place_class(self.database)
        self.clock = clock
        # One transaction at a time in this process, so that `ready` and the database agree.
        self.lock = threading.RLock()
        self.ready = False

    def total(self):
        """The limit of all files of the list together, in bytes."""
        return TOTAL_BYTES

    def missing(self):
        """The one answer for what is not there, is not the caller's, or has a file that cannot be trusted."""
        return Refusal(404, f"no_{self.noun}")

    def unavailable(self):
        return Refusal(503, f"{self.noun}s_unavailable")

    def exists(self):
        """Whether there ever was a picture. Until then no call makes a file."""
        return os.path.lexists(self.database.room.database)

    @contextmanager
    def transaction(self):
        with self.lock:
            if not self.ready:
                with self.step() as work:
                    self.recover(work)
                self.ready = True
            with self.step() as work:
                yield work

    @contextmanager
    def step(self):
        try:
            connection = self.database.connect()
        except store.DATABASE_ERRORS as error:
            raise self.unavailable() from error
        with closing(connection):
            work = Work(connection.execute, 0)
            try:
                connection.execute("BEGIN IMMEDIATE")
                work.now = self.clock()
                if not self.ready:
                    for statement in self.schema:
                        connection.execute(statement)
                    add_strip_hash(connection)
                self.expire(work)
                yield work
                connection.commit()
            except BaseException as error:
                connection.rollback()
                for name in work.written:
                    self.place.delete(name)
                if isinstance(error, store.DATABASE_ERRORS):
                    raise self.unavailable() from error
                raise
        for name in work.gone:
            self.place.delete(name)

    # What goes.

    def recover(self, work):
        """The first transaction of a process. Whoever asked before it is gone, so nobody knows how those sends ended."""
        work.execute("UPDATE submissions SET state = 'unsure' WHERE state = 'asked'")
        self.tidy(work)

    def tidy(self, work):
        """Delete the files that no row has."""
        rows = work.execute("SELECT id, type FROM pictures WHERE removed_at IS NULL")
        known = {self.file_name(row) for row in rows} | set(work.gone)
        # A folder that cannot be trusted says nothing, and nothing in it is touched.
        with suppress(OSError, ValueError):
            for name in self.place.names() - known:
                self.place.delete(name)

    def expire(self, work):
        """The pictures that waited too long go whole; of one that is 30 days old the row stays."""
        for row in work.execute("SELECT id, type FROM pictures WHERE origin = 'person' AND submission IS NULL"
                                " AND message_id IS NULL AND removed_at IS NULL AND created_at <= ?",
                                (work.now - WAITING_SECONDS,)).fetchall():
            work.execute("DELETE FROM pictures WHERE id = ?", (row["id"],))
            work.gone.append(self.file_name(row))
        self.remove(work, work.execute("SELECT id, type FROM pictures WHERE removed_at IS NULL AND created_at <= ?",
                                       (work.now - KEEP_SECONDS,)).fetchall())

    def remove(self, work, rows):
        for row in rows:
            work.execute("UPDATE pictures SET removed_at = ? WHERE id = ?", (work.now, row["id"]))
            work.gone.append(self.file_name(row))

    def make_room(self, work, size):
        """Remove the oldest pictures of messages until `size` more bytes fit. One of the last day stays."""
        used = work.execute("SELECT COALESCE(SUM(size), 0) FROM pictures WHERE removed_at IS NULL").fetchone()[0]
        over, going = used + size - self.total(), []
        for row in work.execute("SELECT id, type, size FROM pictures WHERE removed_at IS NULL AND created_at < ?"
                                " ORDER BY created_at, rowid", (work.now - ROOM_SECONDS,)).fetchall():
            if over <= 0:
                break
            going.append(row)
            over -= row["size"]
        if over > 0:
            raise Refusal(507, f"{self.noun}s_full")
        self.remove(work, going)

    # Rows.

    @staticmethod
    def file_name(row):
        return f"{row['id']}.{images.EXTENSIONS[row['type']]}"

    @staticmethod
    def record(row):
        """What a caller gets of a row: nothing of the device or of the submission."""
        return {**{key: row[key] for key in ("id", "origin", "type", "size", "width", "height", "sha256", "caption")},
                "removed": row["removed_at"] is not None}

    def add(self, work, data, media_type, width, height, **fields):
        """Write one new file and its row."""
        row = {"id": secrets.token_hex(16), "type": media_type, "size": len(data), "width": width, "height": height,
               "sha256": hashlib.sha256(data).hexdigest(), "caption": "", "created_at": work.now, **fields}
        name = self.file_name(row)
        work.written.append(name)
        self.place.write(name, data)
        work.execute(f"INSERT INTO pictures ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        return work.execute("SELECT * FROM pictures WHERE id = ?", (row["id"],)).fetchone()

    def repeated(self, row, **expected):
        """The record of an upload that is here already; other bytes or another owner under its ID are refused."""
        if any(row[key] != value for key, value in expected.items()):
            raise Refusal(409, f"{self.noun}_conflict")
        if row["removed_at"] is not None:
            raise Refusal(410, f"{self.noun}_gone")
        return self.record(row)

    # The calls.

    def check_limits(self, work, device):
        """Refuse a device that has too many uploads that wait, or has made too many in a short time."""
        for limit, seconds, which in (
                (MAX_WAITING, WAITING_SECONDS, "submission IS NULL AND message_id IS NULL AND removed_at IS NULL"),
                # The copies of a second send have no `client_id`: they are no uploads.
                (UPLOAD_LIMIT, UPLOAD_WINDOW, "client_id IS NOT NULL")):
            count, oldest = work.execute(
                f"SELECT COUNT(*), MIN(created_at) FROM pictures WHERE origin = 'person' AND device = ? AND {which}"
                " AND created_at > ?", (device, work.now - seconds)).fetchone()
            if count >= limit:
                raise Refusal(429, "rate_limited", max(1, int(oldest + seconds - work.now) + 1))

    def save(self, session, device, client_id, data, declared):
        """Keep one upload of a page; it waits until a submission takes it. A repeat gets the first record again."""
        if not is_name(session) or not is_name(device) or not is_id(client_id):
            raise Refusal(422, "invalid_message")
        image, clean = cleaned(data, PAGE_BYTES, declared)
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE session = ? AND device = ? AND client_id = ?",
                               (session, device, client_id)).fetchone()
            if row is not None:
                return self.repeated(row, sha256=hashlib.sha256(clean).hexdigest())
            self.check_limits(work, device)
            self.make_room(work, len(clean))
            return self.record(self.add(work, clean, image.type, image.width, image.height, session=session,
                                        origin="person", device=device, client_id=client_id))

    def save_shown(self, session, call, receipt, data, caption):
        """Keep a picture that an agent showed, with what `redeem` gave for this session, this call and this receipt. A
        receipt belongs to one of each for good. A repeat gets the first record again."""
        if not is_name(session) or not is_name(call) or not is_id(receipt):
            raise Refusal(422, "invalid_message")
        image, clean = cleaned(data, SHOW_BYTES)
        with self.transaction() as work:
            # Without the session: the receipt of another one is a conflict and no new picture.
            row = work.execute("SELECT * FROM pictures WHERE origin = 'agent' AND client_id = ?", (receipt,)).fetchone()
            if row is not None:
                return self.repeated(row, session=session, message_id=call, sha256=hashlib.sha256(clean).hexdigest())
            self.make_room(work, len(clean))
            place = work.execute("SELECT COUNT(*) FROM pictures WHERE origin = 'agent' AND session = ? AND message_id = ?",
                                 (session, call)).fetchone()[0]
            return self.record(self.add(work, clean, image.type, image.width, image.height, session=session,
                                        origin="agent", device="", client_id=receipt, message_id=call, place=place,
                                        caption=one_line(caption)))

    def open(self, session, picture_id, device):
        """The record and the bytes of one picture, for a page of this device that shows this session. A picture with a
        message is for every device; one without is only for the device that sent it."""
        if not is_id(picture_id) or not self.exists():
            raise no_picture()
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE id = ? AND session = ?", (picture_id, session)).fetchone()
        if row is None or (row["message_id"] is None and row["device"] != device):
            raise no_picture()
        if row["removed_at"] is not None:
            raise Refusal(410, "picture_gone")
        return self.record(row), self.stored(row)

    def stored(self, row):
        """The bytes of a row, which must be those that were kept."""
        data = self.place.read(self.file_name(row), row["size"])
        if data is None or len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise self.missing()
        return data

    def describe(self, session, message_id):
        """The records of the pictures of one message or one tool call, in their order. A removed one is among them."""
        if not self.exists():
            return []
        with self.transaction() as work:
            return [self.record(row) for row in work.execute(
                "SELECT * FROM pictures WHERE session = ? AND message_id = ? ORDER BY origin, place", (session, message_id))]

    def reconcile(self, session, evidence):
        """Match a receipt by every bound name and by the text, as it was sent or without the ends around it, including
        copies made by an explicit second send."""
        if not evidence or not self.exists():
            return
        with self.transaction() as work:
            pending = {}
            rows = work.execute("""SELECT p.*, s.created_at AS asked, s.text_hash, s.strip_hash FROM pictures p
                JOIN submissions s ON s.id = p.submission WHERE s.session = ? AND s.state = 'unsure'
                ORDER BY s.id, p.place""", (session,))
            for row in rows:
                pending.setdefault(row["submission"], []).append(row)
        if not pending:
            return
        for message, proof in evidence.items():
            if not is_name(message) or not isinstance(proof, dict):
                continue
            stamp = proof.get("time")
            if type(stamp) not in (int, float) or stamp > self.clock() + 2:
                continue
            given = proof.get("hash")
            for submission, group in pending.items():
                # Either hash confirms: a provider can keep the text without the space or the line end around it. A row
                # written before the column came has no second hash, and no text equals None.
                if (group[0]["asked"] - 2 <= stamp and isinstance(given, str)
                        and given in (group[0]["text_hash"], group[0]["strip_hash"])
                        and proof.get("names") == [self.file_name(row) for row in group]):
                    with suppress(Refusal):
                        self.end(submission, "delivered", message)
                    break

    def visible(self, session, messages):
        if not self.exists():
            return [], {}
        with self.transaction() as work:
            recent = [dict(row) for row in work.execute(
                "SELECT id, state, message_id, created_at FROM submissions"
                " WHERE session = ? ORDER BY rowid DESC LIMIT 256", (session,))]
            for row in recent:
                if row["state"] in self.repeatable:
                    row["picture_ids"] = self.bound(work, row["id"])
            attached = {}
            for message in messages:
                rows = work.execute("SELECT * FROM pictures WHERE session = ? AND message_id = ? ORDER BY place",
                                    (session, message))
                for row in rows:
                    visible = {**self.record(row), "client_id": row["client_id"]}
                    attached.setdefault((row["origin"], message), []).append(visible)
        return recent, attached

    def sweep(self):
        """Remove what is too old, and the files that no row has."""
        if self.exists():
            with self.transaction() as work:
                self.tidy(work)

    def start(self):
        """The start of the server: every `asked` of before becomes `unsure`."""
        if self.exists():
            with self.transaction():
                pass

    # The submissions.

    @staticmethod
    def receipt_text(text):
        return text.strip()

    def begin(self, submission_id, session, device, picture_ids, text, again=None):
        """Write one submission before a byte leaves, and bind its pictures. Only an answer with `started` may be sent:
        an ID that is known gives its state and starts nothing.

        `again` names the uncertain submission (`repeatable`) that the person sends a second time. `picture_ids` are then
        the pictures of that one; they stay with it, and the new submission gets copies."""
        if (not is_id(submission_id) or not is_name(session) or not is_name(device) or not isinstance(text, str)
                or not isinstance(picture_ids, (list, tuple)) or not all(map(is_id, picture_ids))
                or not (again is None or is_id(again))):
            raise Refusal(422, "invalid_message")
        if not 0 < len(picture_ids) <= self.most or len(set(picture_ids)) != len(picture_ids):
            raise Refusal(422, f"{self.noun}_count")
        if not self.exists():
            raise Refusal(409, f"{self.noun}_unavailable")
        request = {"session": session, "device": device, "pictures": " ".join(picture_ids), "again": again,
                   "text_hash": digest(text)}
        with self.transaction() as work:
            row = work.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if row is not None:
                if any(row[key] != value for key, value in request.items()):
                    raise Refusal(409, "submission_conflict")
                return Submission(submission_id, row["state"], False, self.bound(work, submission_id))
            if again is None:
                self.bind(work, submission_id, session, device, picture_ids)
            else:
                self.copy(work, submission_id, session, device, picture_ids, again)
            # Both hashes go in: a provider can keep the text without the space or the line end around it. `request`
            # stays without the second one, so that a repeat of a row of an earlier file still compares.
            row = {"id": submission_id, "direction": "person", "state": "asked", "created_at": work.now,
                   "strip_hash": digest(self.receipt_text(text)), **request}
            work.execute(f"INSERT INTO submissions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                         tuple(row.values()))
            return Submission(submission_id, "asked", True, self.bound(work, submission_id))

    @staticmethod
    def bound(work, submission_id):
        return tuple(row["id"] for row in work.execute("SELECT id FROM pictures WHERE submission = ? ORDER BY place",
                                                       (submission_id,)))

    def bind(self, work, submission_id, session, device, picture_ids):
        for place, picture_id in enumerate(picture_ids):
            changed = work.execute("UPDATE pictures SET submission = ?, place = ? WHERE id = ? AND session = ? AND device = ?"
                                   " AND origin = 'person' AND submission IS NULL AND message_id IS NULL"
                                   " AND removed_at IS NULL", (submission_id, place, picture_id, session, device))
            if changed.rowcount != 1:
                raise Refusal(409, f"{self.noun}_unavailable")

    def copied(self, row):
        """What a copy takes from its row, beside the bytes, the type and the sizes."""
        return {"caption": row["caption"]}

    def copy(self, work, submission_id, session, device, picture_ids, again):
        first = work.execute("SELECT state FROM submissions WHERE id = ? AND session = ? AND device = ?",
                             (again, session, device)).fetchone()
        if first is None or first["state"] not in self.repeatable or self.bound(work, again) != tuple(picture_ids):
            raise Refusal(409, "not_unsure")
        rows = work.execute("SELECT * FROM pictures WHERE submission = ? ORDER BY place", (again,)).fetchall()
        if any(row["removed_at"] is not None for row in rows):
            raise Refusal(410, f"{self.noun}_gone")
        # Read before room is made: that can remove the very pictures that are copied.
        copies = [(row, self.stored(row)) for row in rows]
        self.make_room(work, sum(len(data) for _, data in copies))
        for place, (row, data) in enumerate(copies):
            self.add(work, data, row["type"], row["width"], row["height"], session=session, origin="person",
                     device=device, submission=submission_id, place=place, **self.copied(row))

    def end(self, submission_id, state, message_id=None):
        """Write how a submission ended; return its state. `delivered` comes with the ID of the message, which the pictures
        then belong to. The same end twice is no error."""
        if state not in MOVES["asked"] or not (is_name(message_id) if state == "delivered" else message_id is None):
            raise Refusal(422, "invalid_state")
        if not is_id(submission_id) or not self.exists():
            raise Refusal(404, "unknown_submission")
        with self.transaction() as work:
            row = work.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if row is None:
                raise Refusal(404, "unknown_submission")
            if (row["state"], row["message_id"]) == (state, message_id):
                return state
            if state not in MOVES.get(row["state"], ()):
                raise Refusal(409, "submission_ended")
            if state == "delivered":
                if work.execute("SELECT 1 FROM submissions WHERE session = ? AND message_id = ?",
                                (row["session"], message_id)).fetchone():
                    raise Refusal(409, "message_taken")
                work.execute("UPDATE pictures SET message_id = ? WHERE submission = ?", (message_id, submission_id))
            elif state == "unsent":
                work.execute("UPDATE pictures SET submission = NULL, place = NULL WHERE submission = ?", (submission_id,))
            work.execute("UPDATE submissions SET state = ?, message_id = ? WHERE id = ?", (state, message_id, submission_id))
            return state


_lists, _lists_guard = WeakKeyDictionary(), threading.Lock()


def of(access):
    """The list beside this access file. All listeners and requests of a server share it."""
    with _lists_guard:
        if access not in _lists:
            _lists[access] = Pictures(access.path.parent)
        return _lists[access]


# The owner's folder.


def owner_pictures():
    """The folder of this account. A second copy (docs/two-copies.md) has one of its own."""
    value = os.environ.get(FOLDER_VARIABLE)
    if value:
        if not os.path.isabs(value):
            raise ValueError(f"{FOLDER_VARIABLE} must be a whole path")
        return Path(value)
    own = own_folder()
    return own / "pictures" if own else Path.home() / ".local" / "state" / NAME / "pictures"


class OwnPlace(Place):
    def __init__(self, path, outer=None):
        self.path = Path(path)
        self.outer = self.path if outer is None else Path(outer)


class Owner:
    """The pictures of the account that runs an agent: `<id>.png`, `.jpg` or `.webp`, the caption in `<id>.txt`, and for
    a picture of the agent the receipt in `<id>.json`."""

    def __init__(self, folder=None, clock=time.time):
        self.place = OwnPlace(owner_pictures() if folder is None else folder)
        self.clock = clock

    def keep(self, data, caption, owner=None):
        image, clean = cleaned(data, SHOW_BYTES)
        picture_id, written = secrets.token_hex(16), []
        # The picture is the last one: before it has its name, the ID is "no such picture".
        files = [("txt", one_line(caption).encode()), (images.EXTENSIONS[image.type], clean)]
        if owner is not None:
            receipt = {"id": picture_id, **owner, "sha256": hashlib.sha256(clean).hexdigest()}
            files.insert(0, ("json", json.dumps(receipt).encode()))
        try:
            os.makedirs(self.place.path.parent, mode=0o700, exist_ok=True)
            self.sweep()
            for extension, content in files:
                written.append(f"{picture_id}.{extension}")
                self.place.write(written[-1], content)
        except (OSError, ValueError) as error:
            for name in written:
                self.place.delete(name)
            raise Refusal(503, "pictures_unavailable") from error
        return picture_id

    def read(self, name, limit):
        """The bytes of one file. One that is 30 days old is as if it were not there, also before a sweep removes it."""
        return self.place.read(name, limit, after=self.clock() - KEEP_SECONDS)

    def load(self, picture_id):
        caption = self.read(f"{picture_id}.txt", MAX_RECORD)
        for extension in images.EXTENSIONS.values():
            data = self.read(f"{picture_id}.{extension}", SHOW_BYTES)
            if data is not None and caption is not None:
                return data, caption.decode("utf-8", "replace")
        raise no_picture()

    def put(self, data, caption=""):
        """Check, clean and write one picture; return its new ID."""
        return self.keep(data, caption)

    def get(self, picture_id):
        """The bytes and the caption. A picture with a receipt comes only from `redeem`."""
        if not is_id(picture_id) or os.path.lexists(self.place.path / f"{picture_id}.json"):
            raise no_picture()
        return self.load(picture_id)

    def issue(self, data, caption, session, call):
        """Keep a picture that the agent of `session` shows in the tool call `call`; return its new ID. The receipt is on the
        disk before this returns, and nothing changes it afterwards."""
        if not is_name(session) or not is_name(call):
            raise Refusal(422, "invalid_message")
        return self.keep(data, caption, {"session": session, "call": call})

    def redeem(self, picture_id, session, call):
        """The bytes and the caption for the session and the call of the receipt, and for nobody else. Asking changes nothing,
        so it does not matter who asks first."""
        if not is_id(picture_id):
            raise no_picture()
        try:
            receipt = json.loads(self.read(f"{picture_id}.json", MAX_RECORD) or b"null")
        except (ValueError, RecursionError):
            receipt = None
        if (not isinstance(receipt, dict) or not is_name(session) or not is_name(call)
                or (receipt.get("id"), receipt.get("session"), receipt.get("call")) != (picture_id, session, call)):
            raise no_picture()
        data, caption = self.load(picture_id)
        if hashlib.sha256(data).hexdigest() != receipt.get("sha256"):
            raise no_picture()
        return data, caption

    def sweep(self):
        """Remove the files that are 30 days old, and what a write that was cut off left behind. No other name is touched."""
        now = self.clock()
        for name in self.place.names():
            seconds = (KEEP_SECONDS if FILE_NAME.fullmatch(name) else
                       WAITING_SECONDS if TEMPORARY_NAME.fullmatch(name) else None)
            with suppress(FileNotFoundError):
                if seconds is not None and os.lstat(self.place.path / name).st_mtime <= now - seconds:
                    self.place.delete(name)

    def gate(self, pid):
        """The bytes of `gates/<pid>.json`, in which the gate of the agent with this process names its socket, or None."""
        return OwnPlace(self.place.path / "gates", outer=self.place.path).read(f"{pid}.json", MAX_RECORD)


def owner_sweeps():
    """The `service_actions` of a gate, which `serve_forever` calls about twice a second. The first call sweeps the owner's
    folder, and then one call an hour does, so what is too old goes without a new picture."""
    due = 0

    def step():
        nonlocal due
        if time.monotonic() >= due:
            due = time.monotonic() + SWEEP_SECONDS
            # A folder that cannot be used must not end the gate.
            with suppress(OSError, ValueError, RuntimeError):
                Owner().sweep()
            # The other files of the same folder, each with a try of its own. `files` imports this module.
            from . import files
            with suppress(OSError, ValueError, RuntimeError):
                files.OwnFiles().sweep()
    return step


def issue(data, caption, session, call):
    return Owner().issue(data, caption, session, call)


def redeem(picture_id, session, call):
    return Owner().redeem(picture_id, session, call)


def digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def names(paths):
    """Compare only basenames. A transcript is never a source of file paths to open."""
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_PICTURES:
        return []
    result = []
    for path in paths:
        if not isinstance(path, str):
            return []
        name = path.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|webp)", name):
            return []
        result.append(name)
    return result


def packet(records):
    return ([{key: row[key] for key in ("id", "type", "size")} for row, _ in records],
            b"".join(data for _, data in records))


def validate_headers(headers):
    if not isinstance(headers, list) or not 1 <= len(headers) <= MAX_PICTURES:
        raise ValueError
    seen = set()
    for row in headers:
        if (not isinstance(row, dict) or not is_id(row.get("id")) or row["id"] in seen
                or type(row.get("size")) is not int or not 0 < row["size"] <= PAGE_BYTES
                or row.get("type") not in tuple(images.EXTENSIONS)):
            raise ValueError
        seen.add(row["id"])


def receive(stream, headers):
    """The sender half-closes its socket so even one extra byte refuses the entire batch."""
    validate_headers(headers)
    records = []
    for row in headers:
        data = stream.read(row["size"])
        if len(data) != row["size"]:
            raise ValueError
        records.append((row, data))
    if stream.read(1):
        raise ValueError
    return records


@dataclass
class Attempt:
    files: list
    state: str = "unsent"
    reason: str = ""
    aside: bool = False
    message: str | None = None

    def result(self):
        result = {"state": self.state}
        if self.reason:
            result["reason"] = self.reason
        if self.aside:
            result["aside"] = True
        if self.message:
            result["message_id"] = self.message
        return result


def journal(owner, submission, result=None):
    """Serialize claims across processes. An unfinished claim always reads as unsure."""
    import fcntl

    folder = OwnPlace(owner.place.path / "submissions", owner.place.path)
    folder.check(create=True)
    with folder.opened() as descriptor:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        name = "0.json"
        entries = {}
        try:
            os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raw = folder.read(name, MIB)
            if raw is None:
                raise ValueError
            entries = json.loads(raw)
            if not isinstance(entries, dict) or not all(
                    is_id(value) and isinstance(entry, dict) and entry.get("state") in MOVES["asked"]
                    for value, entry in entries.items()):
                raise ValueError
        if result is None:
            if submission in entries:
                return entries[submission]
            entries[submission] = {"state": "unsure"}
            if len(entries) > 256:
                del entries[next(iter(entries))]
        elif submission in entries:
            entries[submission] = result
        folder.write(name, json.dumps(entries).encode())


def attempt(submission, records, send):
    """Claim before writing any file used for input. Only the callback can cross the submission boundary."""
    if not is_id(submission):
        return {"state": "unsent"}
    try:
        owner = Owner()
        owner.place.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        known = journal(owner, submission)
        if known is not None:
            return known
    except (OSError, ValueError):
        return {"state": "unsent"}
    current = Attempt([])
    try:
        validate_headers([row for row, _ in records])
        for row, data in records:
            if len(data) != row["size"]:
                raise ValueError
            image, clean = cleaned(data, PAGE_BYTES, row["type"])
            name = f"{row['id']}.{images.EXTENSIONS[image.type]}"
            owner.place.write(name, clean)
            current.files.append((str(owner.place.path / name), hashlib.sha256(clean).digest()))
        send(current)
    except (ValueError, OSError, RuntimeError, Refusal):
        # The callback sets unsure immediately before Enter or the RPC, even when its reply never comes.
        pass
    result = current.result()
    with suppress(OSError, ValueError):
        journal(owner, submission, result)
    return result


def checked_paths(attempt):
    owner = Owner()
    paths = []
    for path, expected in attempt.files:
        data = owner.read(Path(path).name, PAGE_BYTES)
        if data is None or hashlib.sha256(data).digest() != expected:
            raise no_picture()
        paths.append(path)
    return paths


def read_reply(channel, request_id):
    with channel.makefile("rb") as stream:
        header = stream.readline(MAX_RECORD)
        if not header.endswith(b"\n"):
            raise ValueError
        reply = json.loads(header)
        if not isinstance(reply, dict) or reply.get("id") != request_id:
            raise ValueError
        if reply.get("accepted") is False:
            raise no_picture()
        if (reply.get("accepted") is not True or type(reply.get("size")) is not int or not 0 < reply["size"] <= SHOW_BYTES
                or not isinstance(reply.get("caption"), str)):
            raise ValueError
        data = stream.read(reply["size"] + 1)
        if len(data) != reply["size"]:
            raise ValueError
        return {"data": data, "caption": reply["caption"]}
