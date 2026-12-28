"""The parts of `catalog.py` that stand on their own: the ID of a room of the page, a refusal that tells the page more
than its word, the form of one row of the catalog, one key of two labels, and the moving of the files of a deleted
room. `catalog.py` holds the `Catalog`, opens `catalog.sqlite` and tells the whole design and the order of the steps
(design rooms-from-the-page.md, sections 4, 8, 9 and 10). Nothing here opens that file."""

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
