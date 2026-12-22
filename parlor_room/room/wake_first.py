"""What the wake endpoint of a Claude session keeps on disk of a registration that had no transcript yet.

Claude Code makes the transcript with the first message. The endpoint trusts such a file only when a wake of its own
made it (`wake_paste.FirstFile`), and a restart must not turn an unproven file into a proven one. So beside the stamp
file lies one note, `<stamp_file>.first`, mode `0600`:

- `open`: this registration had no file when the endpoint started. A file that is there later is not proven.
- `proven`: the number of the wake, the session ID and the identity of the file in which its row was found.

The note names the registration file by its inode and its time of change. A person who saves the registration again,
as each new connection does, names the transcript that is there by then, and the old note counts no more.
"""

import json
import os
import stat
import tempfile

from ..transcript import recorded_time


BUILT = True

# How much of a transcript is read for its first time. Claude Code writes some rows without one before it.
FIRST_ROWS = 1024 * 1024
MAX_NOTE = 8192

UNPROVEN = ("The transcript came after the registration, and no wake of this endpoint made it, so wakes are refused. "
            "Look that the registration names the right session, save it again, and start the endpoint again.")


class FirstNote:
    """The note of one registration and one transcript."""

    def __init__(self, registration, stamp_file, transcript):
        self.path = f"{stamp_file}.first"
        info = os.stat(registration)
        self.saved_at = info.st_mtime
        self.about = {"registration": [info.st_dev, info.st_ino, info.st_mtime_ns], "transcript": str(transcript)}

    def read(self):
        """The note about this registration, or None when there is none. A note that cannot be trusted is an error."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > MAX_NOTE):
                raise ValueError("The note of the first wake must be a small owner-only file")
            note = json.loads(source.read())
        if not isinstance(note, dict) or note.get("state") not in ("open", "proven"):
            raise ValueError("The note of the first wake cannot be read")
        return note if all(note.get(key) == value for key, value in self.about.items()) else None

    def write(self, state, **proof):
        """Write the note, safe against a crash. The folder is the one of the stamp file, the owner's alone."""
        folder, name = os.path.split(self.path)
        fd, made = tempfile.mkstemp(prefix=f".{name}.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump({**self.about, "state": state, **proof}, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(made, self.path)
        except BaseException:
            os.unlink(made)
            raise
        held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(held)
        finally:
            os.close(held)

    def pin(self, fd, identity, session):
        """The identity that the endpoint may pin at its start for the open file `fd`, or None when it is not proven."""
        note = self.read()
        if note is not None:
            return identity if note["state"] == "proven" and note.get("file") == list(identity) else None
        # No note: the endpoint never saw this registration without a file. The file must be as old as that.
        return identity if self.was_there(fd, session) else None

    def was_there(self, fd, session):
        """True when the first row with a time is older than the registration, and is a row of this session."""
        with os.fdopen(os.dup(fd), "rb") as source:
            source.seek(0)
            lines = source.read(FIRST_ROWS).split(b"\n")
        for line in lines[:-1]:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            recorded = recorded_time(row.get("timestamp")) if isinstance(row, dict) else None
            if recorded is not None:
                return recorded <= self.saved_at and row.get("sessionId") == session
        return False
