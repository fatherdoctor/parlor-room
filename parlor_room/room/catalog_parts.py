"""Parts of `catalog.py`, split out of it so that each file stays at most 600 working lines: the catalog schema
(`SCHEMA`), the room row and its checks (`PAGE_ID`, `Row`, `No`, `label_key`), and moving the files of a deleted
room (`Files`).

`catalog.py` still gives every name of this file. `Catalog`, the open file and the server calls are there.
Nothing here imports that module or opens `catalog.sqlite`.
"""

import errno
import filecmp
import os
import re
import shutil
import stat
import unicodedata
from dataclasses import dataclass, field

from ..site_config import MAX_NAME, plain_path, room_path, room_text, session_id
from . import store
from .pipeline import Refusal


PAGE_ID = re.compile(r"r-[0-9a-f]{8}")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        state TEXT NOT NULL,
        database TEXT,
        revision INTEGER NOT NULL,
        created_at REAL NOT NULL,
        deleted_at REAL,
        erase INTEGER NOT NULL DEFAULT 0,
        files TEXT NOT NULL DEFAULT 'here')""",
    # The handle is the default of the agent in this room, the last one that is known: an agent that is not linked any more
    # keeps its place and its name. `room_handles` of the room says what the owner chose instead.
    """CREATE TABLE IF NOT EXISTS room_agents (
        room_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        handle TEXT NOT NULL,
        added_at REAL NOT NULL,
        PRIMARY KEY (room_id, agent_id))""",
    # The handle that was accepted for each agent that linked itself. It stays when the registration goes.
    """CREATE TABLE IF NOT EXISTS agent_handles (
        agent_id TEXT PRIMARY KEY,
        handle TEXT NOT NULL)""",
    # The one chat name, look and face of each agent over all rooms. Every open room holds its own copy in
    # `room_profile`, and `unify_profiles` keeps the two in one at each start.
    """CREATE TABLE IF NOT EXISTS agent_profiles (
        agent_id TEXT PRIMARY KEY,
        name TEXT,
        look TEXT,
        face TEXT)""",
    # The agents that the page asks no name for any more: one that got a chat name, one with "Skip", and one that was
    # there before this table (`Catalog.change`). A name that is cleared later does not ask again.
    "CREATE TABLE IF NOT EXISTS agent_name_answers (agent_id TEXT PRIMARY KEY)",
)


class No(Refusal):
    """A refusal that tells the page more than its word."""

    def __init__(self, code, error, **more):
        super().__init__(code, error)
        self.more = more


@dataclass(frozen=True)
class Row:
    """One room of the catalog."""

    id: str
    label: str
    state: str  # "open" or "deleted"
    database: str | None
    revision: int
    erase: bool
    files: str  # "here", or "gone" when a deletion is finished
    agents: tuple = field(default=())  # (agent ID, handle) of everybody who was ever added, in that order

    def __post_init__(self):
        session_id(self.id)
        room_text(self.label, "The room label", MAX_NAME)
        if self.state not in ("open", "deleted") or self.files not in ("here", "gone") or type(self.revision) is not int:
            raise ValueError("The catalog holds a row of another form")
        if self.database is None:
            if not PAGE_ID.fullmatch(self.id):
                raise ValueError("The catalog holds a room without a database")
        elif plain_path(room_path(self.database, "The room database")) != self.database:
            raise ValueError("The catalog holds a path of another form")


def label_key(label):
    """Two labels with one key read as one name."""
    return unicodedata.normalize("NFKC", label).casefold()


class Files:
    """Moving the files of a deleted room. Each step can be done again after a stop."""

    @staticmethod
    def sync(folder):
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def private_folder(path):
        """Make a folder of this account with mode 0700; refuse a link and one that is open to others."""
        path.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{path} is a link or not a folder")
        store.Database.check_private(info, "folder of the deleted rooms")

    @classmethod
    def move(cls, source, target):
        """Move one regular file. On another disk the copy has its name only when it is whole. A target that is there stays
        as it is: only when it holds the same bytes, the copy of a move that a stop cut off, the source goes."""
        if not stat.S_ISREG(os.lstat(source).st_mode):
            raise ValueError(f"{source} is a link or not a regular file")
        if os.path.lexists(target):
            if not stat.S_ISREG(os.lstat(target).st_mode) or not filecmp.cmp(source, target, shallow=False):
                raise ValueError(f"{target} is there already, and it is another file")
            os.unlink(source)
            cls.sync(source.parent)
            return
        try:
            os.rename(source, target)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            partial = target.with_name(f"{target.name}.part")
            with open(source, "rb") as old, open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600),
                                                 "wb") as new:
                shutil.copyfileobj(old, new)
                new.flush()
                os.fsync(new.fileno())
            os.replace(partial, target)
            cls.sync(target.parent)
            os.unlink(source)
        cls.sync(target.parent)
        cls.sync(source.parent)

    @classmethod
    def aside(cls, database, folder):
        """Move the images of a room and then its database into its folder below `deleted`; return how many entries of the
        image folder stay. The room writes only regular files there. Anything else is not its own: it stays where it is,
        and it does not keep the deletion from its end."""
        images, strange = database.parent / "images" / database.name, 0
        if os.path.lexists(images):
            if stat.S_ISDIR(os.lstat(images).st_mode):
                for path in (folder / "images", folder / "images" / database.name):
                    cls.private_folder(path)
                for name in sorted(os.listdir(images)):
                    if stat.S_ISREG(os.lstat(images / name).st_mode):
                        cls.move(images / name, folder / "images" / database.name / name)
                    else:
                        strange += 1
                if not strange:
                    os.rmdir(images)
            else:
                strange = 1
        # A journal that a stop left behind belongs to the database, so it goes first.
        for end in ("-journal", "-wal", "-shm", ""):
            source = database.with_name(database.name + end)
            if os.path.lexists(source):
                cls.move(source, folder / source.name)
        return strange
