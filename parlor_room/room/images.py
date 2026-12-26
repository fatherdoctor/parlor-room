"""The image files of a room: one image for each message, the total limit, and which member took an image.

The rules are those of the room design, section 3.4. A row and its file cannot part: a file is renamed into place
before its row commits, and it is deleted only in a later transaction, which can see that the row is gone. So a
rollback never loses a file, and a stop at any point leaves at most a file too many, which the next start removes.

The bytes are checked before the transaction opens, so an upload never holds a post:

    image, data = images.Upload.checked(raw, content_type)
    with store.transaction(room_id) as tx:
        record = images.save(tx, device_id, client_msg_id, image, data)

The helpers are methods, because every function of a room module is part of its interface.
"""

import hashlib
import math
import os
import secrets
import stat
import weakref
from contextlib import suppress
from pathlib import Path

from . import image_check, store
from .pipeline import Refusal


# The stored images of one room, in bytes.
TOTAL_BYTES = 1024 ** 3
# An image makes room for a new one only when it is older than this.
KEEP_SECONDS = 24 * 3600

# The uploads of one device owner that no message uses yet, and how long each one is kept.
MAX_WAITING, WAITING_SECONDS = 4, 3600

EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
RECORD_KEYS = ("image_id", "type", "bytes", "width", "height", "sha256")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS images (
        image_id TEXT PRIMARY KEY,
        uploader TEXT NOT NULL,
        client_msg_id TEXT NOT NULL,
        seq INTEGER UNIQUE,
        type TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        removed_at INTEGER,
        UNIQUE (uploader, client_msg_id))""",
    """CREATE TABLE IF NOT EXISTS image_reads (
        image_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        fetched_at INTEGER NOT NULL,
        PRIMARY KEY (image_id, member_id))""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('images', 1)",
)


class Upload:
    """The part of an upload that runs outside any transaction."""

    @staticmethod
    def checked(data, declared_type):
        """The `Image` and the clean bytes of a raw upload, as `save` takes them."""
        try:
            image = image_check.inspect(data)
            if image.type != declared_type:
                raise ValueError("type")
            return image, image_check.clean(data)
        except ValueError as error:
            if str(error) == "type":
                raise Refusal(415, "image_type") from error
            raise Refusal(422, "invalid_image") from error


class Folder:
    """The image files of one room: `images/<name of the database file>/` beside the database.

    Each room has a folder of its own, because the databases of two rooms may lie side by side and a start removes
    every file that its room does not know.
    """

    # Folder -> file name -> the transaction that wrote the file or removed its row. Whether the file stays is known
    # only when that transaction has ended. The write lock of the room's database guards the entries of its folder.
    unsettled = {}

    def __init__(self, tx):
        database = Path(tx.room.database)
        self.outer = database.parent / "images"
        self.path = self.outer / database.name

    def check(self, create=False):
        """Refuse a folder that is a link, belongs to another account or is open to one."""
        for path in (self.outer, self.path):
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("The image folder is a link or not a folder")
            store.Database.check_private(info, "image folder")

    def names(self):
        """The files of the folder; none when there is no folder yet."""
        try:
            self.check()
        except FileNotFoundError:
            return set()
        with os.scandir(self.path) as entries:
            return {entry.name for entry in entries if not entry.is_dir(follow_symlinks=False)}

    def write(self, name, data):
        """Write one new file. It has its name only when all of its bytes are on the disk."""
        self.check(create=True)
        temporary = self.path / f"tmp-{secrets.token_hex(16)}"
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(os.open(temporary, flags, 0o600), "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path / name)
        except BaseException:
            with suppress(OSError):
                temporary.unlink()
            raise
        descriptor = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def private_file(self, name):
        """The path of a stored file, after the checks that the store makes of its database."""
        self.check()
        path = self.path / name
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("The image is a link or not a regular file")
        store.Database.check_private(info, "image file")
        return str(path)

    def delete(self, name):
        """Delete one file; False when it is still there and has to be tried again."""
        try:
            self.check()
            (self.path / name).unlink()
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return False
        return True

    def unsettle(self, tx, name):
        self.unsettled.setdefault(str(self.path), {})[name] = weakref.ref(tx)

    def settle(self, tx):
        """Delete the files that ended transactions left without a row. A file that this transaction touched stays:
        its own change can still roll back."""
        names = self.unsettled.get(str(self.path), {})
        for name, owner in list(names.items()):
            if owner() is tx:
                continue
            stored = tx.execute("SELECT 1 FROM images WHERE image_id = ? AND removed_at IS NULL",
                                (name.partition(".")[0],)).fetchone()
            if stored is not None or self.delete(name):
                del names[name]


class Row:
    """One row of `images`."""

    @staticmethod
    def file_name(row):
        return f"{row['image_id']}.{EXTENSIONS[row['type']]}"

    @staticmethod
    def record(row):
        return {key: row[key] for key in RECORD_KEYS}

    @classmethod
    def open(cls, tx, row):
        """The record and the path of the file of a row, or of None."""
        if row is None:
            raise Refusal(404, "no_image")
        if row["removed_at"] is not None:
            raise Refusal(410, "image_gone")
        try:
            return cls.record(row), Folder(tx).private_file(cls.file_name(row))
        except FileNotFoundError as error:
            raise Refusal(410, "image_gone") from error
        except (OSError, ValueError) as error:
            raise Refusal(503, "policy_unavailable") from error

    @classmethod
    def open_id(cls, tx, image_id):
        """The record and the path of one image by its ID, for the operator's image route."""
        return cls.open(tx, tx.execute("SELECT * FROM images WHERE image_id = ?", (image_id,)).fetchone())


class Limits:
    """What makes an image go, and what keeps a new one out. A file goes with `Folder.settle`, after the commit."""

    @staticmethod
    def forget(tx, rows):
        """Delete rows, and leave their files to the next transaction."""
        folder = Folder(tx)
        for row in rows:
            tx.execute("DELETE FROM image_reads WHERE image_id = ?", (row["image_id"],))
            tx.execute("DELETE FROM images WHERE image_id = ?", (row["image_id"],))
            folder.unsettle(tx, Row.file_name(row))

    @classmethod
    def expire(cls, tx):
        """Delete the waiting uploads that no message took in time."""
        # An image from a clock that ran ahead would never grow old.
        tx.execute("UPDATE images SET created_at = ? WHERE created_at > ?", (int(tx.now), int(tx.now)))
        cls.forget(tx, tx.execute("SELECT image_id, type FROM images WHERE seq IS NULL AND created_at <= ?",
                                  (tx.now - WAITING_SECONDS,)).fetchall())

    @staticmethod
    def check_waiting(tx, uploader):
        """Refuse one more waiting upload of a device owner that has the most it may have."""
        count, oldest = tx.execute("SELECT COUNT(*), MIN(created_at) FROM images WHERE uploader = ? AND seq IS NULL",
                                   (uploader,)).fetchone()
        if count >= MAX_WAITING:
            raise Refusal(429, "rate_limited", max(1, math.ceil(oldest + WAITING_SECONDS - tx.now)))

    @staticmethod
    def make_room(tx, size):
        """Remove the images of the oldest messages until `size` more bytes fit under the total. The messages stay."""
        used = tx.execute("SELECT COALESCE(SUM(bytes), 0) FROM images WHERE removed_at IS NULL").fetchone()[0]
        over = used + size - TOTAL_BYTES
        if over <= 0:
            return
        going = []
        for row in tx.execute("SELECT image_id, type, bytes FROM images WHERE removed_at IS NULL AND seq IS NOT NULL"
                              " AND created_at < ? ORDER BY seq", (tx.now - KEEP_SECONDS,)):
            going.append(row)
            over -= row["bytes"]
            if over <= 0:
                break
        if over > 0:
            raise Refusal(507, "image_store_full")
        folder = Folder(tx)
        for row in going:
            tx.execute("UPDATE images SET removed_at = ? WHERE image_id = ?", (int(tx.now), row["image_id"]))
            folder.unsettle(tx, Row.file_name(row))


def ensure_schema(tx):
    """Create this module's tables, then make the rows and the files agree. The store calls this at the start of the
    first transaction after a start, so every row here is committed and no upload is under way."""
    for statement in SCHEMA:
        tx.execute(statement)
    folder = Folder(tx)
    rows = tx.execute("SELECT image_id, type, seq FROM images WHERE removed_at IS NULL").fetchall()
    if any(row["seq"] is not None for row in rows) and not os.path.lexists(folder.path):
        # Messages have images, so there was a folder, and it can come back: a restore in steps, or a disk that is not
        # mounted. Until then a read answers `410 image_gone`.
        return
    try:
        names = folder.names()
    except (OSError, ValueError):
        # A folder that cannot be trusted says nothing about the images. The image calls refuse; the text goes on.
        return
    for row in rows:
        name = Row.file_name(row)
        if name in names:
            names.discard(name)
        elif row["seq"] is None:
            # No message shows it, and without the row the same upload can come again.
            tx.execute("DELETE FROM images WHERE image_id = ?", (row["image_id"],))
        else:
            tx.execute("UPDATE images SET removed_at = ? WHERE image_id = ?", (int(tx.now), row["image_id"]))
    for name in names:
        folder.delete(name)


def healthy(tx):
    """The module can read its tables, and its folder is private or not there yet."""
    try:
        tx.execute("SELECT image_id, seq, removed_at FROM images LIMIT 1").fetchone()
        tx.execute("SELECT image_id, member_id FROM image_reads LIMIT 1").fetchone()
        Folder(tx).check()
    except FileNotFoundError:
        return True
    except Exception:
        return False
    return True


def save(tx, uploader, client_msg_id, image, data):
    """Store one checked and cleaned upload (`Upload.checked`); return its record as a dict. `uploader` is the
    device owner, as in `PostContext.device_owner`. A repeat with the same bytes returns the first record."""
    sweep(tx)
    sha256 = hashlib.sha256(data).hexdigest()
    row = tx.execute("SELECT * FROM images WHERE uploader = ? AND client_msg_id = ?",
                     (uploader, client_msg_id)).fetchone()
    if row is not None:
        if row["sha256"] != sha256:
            raise Refusal(409, "image_conflict")
        return Row.record(row)
    Limits.check_waiting(tx, uploader)
    Limits.make_room(tx, len(data))
    record = {"image_id": secrets.token_hex(16), "type": image.type, "bytes": len(data), "width": image.width,
              "height": image.height, "sha256": sha256}
    folder, name = Folder(tx), Row.file_name(record)
    folder.unsettle(tx, name)
    try:
        folder.write(name, data)
    except (OSError, ValueError) as error:
        raise Refusal(503, "policy_unavailable") from error
    tx.execute("INSERT INTO images (image_id, uploader, client_msg_id, type, bytes, width, height, sha256, created_at)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (record["image_id"], uploader, client_msg_id, image.type, len(data), image.width, image.height, sha256,
                int(tx.now)))
    return record


def attach(tx, image_id, stored, sender):
    """Bind one waiting image to one message of the device owner that uploaded it.

    `sender` is the operator on every device. Which device posts is in the charge that the operator pipeline made
    for this message in this transaction: `human_post:<device owner>`, with the `client_msg_id` of the message.
    """
    found = sender.role == "operator" and tx.execute(
        "SELECT 1 FROM images AS i JOIN messages AS m ON m.seq = ?"
        " JOIN rate_buckets AS r ON r.bucket = 'human_post:' || i.uploader AND r.action_id = m.client_msg_id"
        " WHERE i.image_id = ? AND i.seq IS NULL AND i.removed_at IS NULL AND i.created_at > ?"
        " AND NOT EXISTS (SELECT 1 FROM images WHERE seq = m.seq)",
        (stored.seq, image_id, tx.now - WAITING_SECONDS)).fetchone()
    if not found:
        raise Refusal(422, "invalid_image")
    tx.execute("UPDATE images SET seq = ? WHERE image_id = ?", (stored.seq, image_id))


def describe(tx, seqs):
    """The images of these messages by `seq`: the record, or `{"removed": True}`."""
    seqs = list(seqs)
    rows = tx.execute(f"SELECT * FROM images WHERE seq IN ({', '.join('?' * len(seqs))}) ORDER BY seq", seqs)
    return {row["seq"]: Row.record(row) if row["removed_at"] is None else {"removed": True} for row in rows}


def open_for_member(tx, member_id, seq):
    """The record and the path of the image of a message that the member has, and a note that the member took it.
    A message that is hidden from the member answers as one without an image."""
    row = tx.execute("SELECT i.* FROM images AS i JOIN deliveries AS d ON d.seq = i.seq"
                     " WHERE i.seq = ? AND d.member_id = ? AND d.state <> 'suppressed'", (seq, member_id)).fetchone()
    record, path = Row.open(tx, row)
    tx.execute("INSERT OR IGNORE INTO image_reads (image_id, member_id, fetched_at) VALUES (?, ?, ?)",
               (record["image_id"], member_id, int(tx.now)))
    return record, path


def sweep(tx):
    """Delete the uploads that no message took in time, and the files whose rows went in an earlier transaction."""
    Folder(tx).settle(tx)
    Limits.expire(tx)


def prune(tx, below_seq):
    """Delete the images of the messages below `below_seq`; `store.prune` calls this."""
    sweep(tx)
    Limits.forget(tx, tx.execute("SELECT image_id, type FROM images WHERE seq < ?", (below_seq,)).fetchall())


def summary(tx):
    """The key `images` of the stream snapshot: `msg_id` -> the image, for the messages that the snapshot holds."""
    # The stream asks once a second while a page is open, so a removed file goes soon after its row.
    Folder(tx).settle(tx)
    names = {message["seq"]: message["msg_id"] for message in store.latest(tx, store.SNAPSHOT_MESSAGES)}
    return {names[seq]: {key: value for key, value in record.items() if key != "sha256"}
            for seq, record in describe(tx, names).items()}
