"""Private picture storage for the server and the agent account."""

import os
import re
import stat
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from .room import images, store


# The only names that are ever opened: those of this module, and `<pid>.json` of a gate.
FILE_NAME = re.compile(r"[0-9a-f]{32}\.(?:png|jpg|webp|txt|json)|[0-9]{1,10}\.json")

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
