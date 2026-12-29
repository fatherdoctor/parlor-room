"""The image part of the member command: the folder of the fetched images and its index (`_ImageFolder`), and the
functions that find the default folder, check an image answer, write its bytes and copy it: `_image_folder`,
`_image_record`, `_receive_image` and `fetch_image`. They were split out of `cli.py` so that each file stays at most
600 working lines; every name of this file still imports from `parlor_room.room.cli` as well.

The limits and the clock of this part stay in `cli.py`. Tests replace `CLOCK`, the `KEEP_*` limits, `IMAGE_SECONDS`
and `_receive_image` on `cli.py`, so the names of that module are read there at each call, and a replacement reaches
this code as it reached it before the split."""

import hashlib
import json
import math
import os
import re
import secrets
import stat
from contextlib import contextmanager, suppress
from pathlib import Path

from ..onboard.paths import image_folder


class _ImageFolder:
    """The folder that `image` writes to, and what the command knows of its own files there.

    An owner may name a folder that holds work, so the command touches only what it made and wrote down: the names of
    its index file, with their size and time. Any other entry is never opened, counted, replaced or deleted. Every
    step goes through the one descriptor that was checked, so a folder that is exchanged later changes nothing.
    """

    INDEX = "room-images.json"
    NAME = re.compile(r"room-[0-9]{1,19}-[0-9a-f]{16}\.(?:png|jpg|webp)")
    TEMPORARY = re.compile(r"room-tmp-[0-9a-f]{16}")

    def __init__(self, path, create=True):
        # `Path` also drops a slash at the end, behind which a link would be followed.
        self.path = Path(path).absolute()
        if create:
            for folder in (*reversed(self.path.parents), self.path):
                if not os.path.lexists(folder):
                    with suppress(FileExistsError):
                        os.mkdir(folder, 0o700)
        try:
            self.descriptor = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            raise ValueError(f"The image folder {self.path} cannot be opened (a link is refused): "
                             f"{error.strerror}") from None
        info = os.fstat(self.descriptor)
        if info.st_uid != os.geteuid() or info.st_mode & 0o777 != 0o700:
            os.close(self.descriptor)
            raise ValueError(f"The image folder {self.path} must be a folder of this account with mode 0700")

    def __enter__(self):
        return self

    def __exit__(self, *error):
        os.close(self.descriptor)

    @contextmanager
    def locked(self):
        """Two commands at once would each write an index without the file of the other."""
        import fcntl  # Not on Windows, where `run` refuses before it comes here.
        fcntl.flock(self.descriptor, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(self.descriptor, fcntl.LOCK_UN)

    # The files.

    def info(self, name):
        """What stands under a name, without following a link; None when nothing does."""
        try:
            return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def own_file(self, name):
        """The same, for a regular file of this account only."""
        info = self.info(name)
        return info if info and stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() else None

    def is_recorded(self, name, entry):
        """This is still the file that the command wrote under this name."""
        info = entry and self.own_file(name)
        return bool(info) and info.st_size == entry["bytes"]

    @contextmanager
    def temporary(self):
        """A new file under a temporary name, as `(name, file)`. Unless it was moved, it goes at the end."""
        name = f"room-tmp-{secrets.token_hex(8)}"
        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                             dir_fd=self.descriptor)
        try:
            with os.fdopen(descriptor, "wb") as target:
                os.fchmod(descriptor, 0o600)
                yield name, target
        finally:
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=self.descriptor)

    def move(self, name, target, final):
        """Give a temporary file its name, when all of its bytes are on the disk."""
        target.flush()
        os.fsync(target.fileno())
        os.replace(name, final, src_dir_fd=self.descriptor, dst_dir_fd=self.descriptor)
        os.fsync(self.descriptor)

    # The index: name -> `bytes` and `time`, the oldest first. Its callers hold the lock.

    def read_index(self):
        if self.info(self.INDEX) is None:
            return {}
        try:
            files = json.loads(cli._owner_file(self.INDEX, "image index", self.descriptor))["files"]
            entries = {name: {"bytes": entry["bytes"], "time": entry["time"]} for name, entry in files.items()}
        except (json.JSONDecodeError, RecursionError, AttributeError, KeyError, TypeError):
            # It may be a file of the owner. Without an index nothing can be deleted safely.
            raise ValueError(f"{self.path / self.INDEX} is not the index of this command; move it away") from None
        # An entry of another form names no file of this command: it is forgotten, and what it names stays.
        return {name: entry for name, entry in entries.items()
                if self.NAME.fullmatch(name) and type(entry["bytes"]) is int and type(entry["time"]) in (int, float)
                and 0 <= entry["time"] < math.inf}

    def write_index(self, entries):
        with self.temporary() as (name, target):
            target.write(json.dumps({"files": entries}, separators=(",", ":")).encode("ascii") + b"\n")
            self.move(name, target, self.INDEX)

    def sweep(self, entries, everything=False):
        """Delete the recorded files that are too old or too many, or all of them; give the entries that stay."""
        now = cli.CLOCK()
        for name in os.listdir(self.descriptor):
            if self.TEMPORARY.fullmatch(name):
                info = self.own_file(name)
                if info and now - info.st_mtime > cli.TEMPORARY_SECONDS:
                    os.unlink(name, dir_fd=self.descriptor)
        # A file that is gone, or that somebody changed, is not the command's any more: only its entry goes. A time
        # from a clock that ran ahead would never grow old.
        kept = sorted(((name, {**entry, "time": min(entry["time"], now)}) for name, entry in entries.items()
                       if self.is_recorded(name, entry)), key=lambda item: item[1]["time"])
        total = sum(entry["bytes"] for _, entry in kept)
        while kept and (everything or now - kept[0][1]["time"] > cli.KEEP_SECONDS or len(kept) > cli.KEEP_FILES
                        or total > cli.KEEP_BYTES):
            name, entry = kept.pop(0)
            os.unlink(name, dir_fd=self.descriptor)
            total -= entry["bytes"]
        return dict(kept)

    def clean(self, everything=False):
        """One clean-up. A folder in which nothing changes gets no index."""
        with self.locked():
            entries = self.read_index()
            kept = self.sweep(entries, everything)
            if kept != entries:
                self.write_index(kept)

    def keep(self, name, target, final, size):
        """Move a checked temporary file to its name and record it; return its path."""
        with self.locked():
            entries = self.read_index()
            if self.info(final) is not None and not self.is_recorded(final, entries.get(final)):
                raise ValueError(f"{self.path / final} is not a file that this command recorded; it stays as it is. "
                                 "Move it away first")
            entries.pop(final, None)
            entries[final] = {"bytes": size, "time": cli.CLOCK()}
            # Recorded first: a stop between the two leaves an entry without a file, which the next run forgets. The
            # other order would leave a file that no run may delete.
            self.write_index(entries)
            self.move(name, target, final)
            kept = self.sweep(entries)
            if kept != entries:
                self.write_index(kept)
        return self.path / final


def _image_folder(member, room):
    """The default folder. It is one member's own when the member file names the member. Agents that share a file share the
    folder of a room: they are one account, and its files are open to all of them anyway."""
    digest = hashlib.sha256(f"{room or member.room}\n{member.id}".encode()).hexdigest()
    return str(image_folder() / digest[:16])


def _image_record(answer, seq):
    """The type, the size and the hash that the answer line declares, before a byte of the image is taken."""
    kind, size, sha256 = answer["type"], answer["bytes"], answer["sha256"]
    if answer["seq"] != seq or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise cli.NoAnswer("The room's answer names no image of this message")
    if not isinstance(kind, str) or kind not in cli.IMAGE_TYPES:
        raise cli.NoAnswer("The room's answer names an image type that is not PNG, JPEG or WebP")
    if type(size) is not int or not 0 < size <= cli.MAX_IMAGE:
        raise cli.NoAnswer("The room's answer names an image size outside the limit of 10 MiB")
    return kind, size, sha256


def _receive_image(channel, rest, target, record):
    """Write the bytes behind the answer line to `target`: exactly those that the line declared."""
    kind, size, sha256 = record
    deadline = cli.MONOTONIC() + cli.IMAGE_SECONDS
    digest, head, received, piece = hashlib.sha256(), b"", 0, rest
    while True:
        received += len(piece)
        if received > size:
            raise cli.NoAnswer("The room sent more bytes than it declared; nothing of the image is kept")
        target.write(piece)
        digest.update(piece)
        head += piece[:cli.IMAGE_HEAD - len(head)]
        # To the end of the stream and not only to the size: more bytes would be a wrong answer, and after the end
        # the room is free for this member's next image.
        with cli._room_errors():
            channel.settimeout(max(0.001, deadline - cli.MONOTONIC()))
            piece = channel.recv(65536)
        if not piece:
            break
    if received != size:
        raise cli.NoAnswer("The image did not arrive whole; the same command is safe to run again")
    if digest.hexdigest() != sha256 or not cli.IMAGE_TYPES[kind][1].match(head):
        raise cli.NoAnswer("The bytes are not those of the image that the room declared; nothing of it is kept")


def fetch_image(member, seq, folder, room=None):
    """Copy the image of one message into `folder`; return the path of the file. The bytes are written and compared
    with what the room declared, and never decoded or shown. A copy that differs leaves no file."""
    with _ImageFolder(folder) as images:
        # Before the room is asked: a folder that cannot be used costs no transfer.
        images.clean()
        channel, answer, rest = cli._ask(member, "image", {"seq": seq, "room": room})
        with channel:
            record = kind, size, sha256 = _image_record(answer, seq)
            with images.temporary() as (name, target):
                cli._receive_image(channel, rest, target, record)
                return images.keep(name, target, f"room-{seq}-{sha256[:16]}.{cli.IMAGE_TYPES[kind][0]}", size)


# At the end: cli.py imports the names above, so this module can also be the first of the two to be imported. Tests
# replace `CLOCK`, the `KEEP_*` limits, `IMAGE_SECONDS` and `_receive_image` on cli.py, so the names of that module
# are read there at each call, and a replacement reaches this code as it reached it before the split. They are read
# through the module and not copied here: cli.py imports this module while it is still being imported, so at this
# line those names of cli.py are not bound yet.
from . import cli  # noqa: E402
