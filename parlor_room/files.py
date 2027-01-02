"""The files that a person sends in a one-to-one chat: two places, one module.

- `Files` is the server's list: `files.sqlite` beside the access file, with the bytes below `images/`. It is the list of
  `pictures.py` with other files: transactions, expiry, room and submissions are the same. No route gives a byte back.
- `OwnFiles` is the folder of the account that runs an agent. The agent reads the file there, at a path that one line
  of an ordinary message names (`reference`).

A name is what the person's file has: it is checked and never changed. No word of a refusal holds a name or content.
"""

import hashlib
import io
import os
import re
import secrets
import stat
import threading
import time
import zipfile
from contextlib import contextmanager, suppress
from pathlib import Path
from weakref import WeakKeyDictionary

from . import pictures
from .messages import display_text
from .room.pipeline import Refusal


KINDS = ("txt", "md", "csv", "pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp")
TEXT_KINDS = ("txt", "md", "csv")
# The one part that an Office file of each kind must have, and the type that an OpenDocument file names.
OFFICE_PARTS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
OPEN_TYPES = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}

MAX_BYTES = 20 * pictures.MIB
TOTAL_BYTES = 1024 * pictures.MIB
MAX_NAME, MAX_NAME_BYTES = 120, 200
# A question and the line of its file fit into what a transcript shows of one message (`transcript.MAX_TEXT`).
MAX_QUESTION = 4800
PREVIEW_CHARS = 4000
MAX_ENTRIES = 5000  # of a zip
MAX_REFERENCE = 1000

# What the page says before the send: what the agent does first with a file that is no plain text.
NOTES = {"claude": "asks", "codex": "tool"}
ASKS_OVER = {"claude": 200_000}

# Control characters, but for tab, line feed, form feed and carriage return.
CONTROLS = re.compile("[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
# The words after the path are needed: at the end of a message Claude Code opens its list of suggestions, and that
# takes the Enter.
REFERENCE = re.compile(r'Attached file: @?"[^"]*/files/([0-9a-f]{32})/([^/"]+)" \(sent from the chat\)')
# The line of a picture that the helper of the agent keeps in its own folder: the folder, the ID and the image
# extension, and nothing beside them. A picture has no kind of `checked_name`, so its line has another form.
PICTURE_REFERENCE = re.compile(r'Attached file: @?"[^"]*/([0-9a-f]{32})\.(png|jpg|webp)" \(sent from the chat\)')
FILE_NAME = re.compile(r"[0-9a-f]{32}\.bin")


def capability(provider):
    """What a page is told about the files of a session of this provider."""
    note = NOTES.get(provider)
    return {"kinds": list(KINDS), "asks_over": ASKS_OVER.get(provider),
            "notes": {kind: note for kind in KINDS if note and kind not in TEXT_KINDS}}


def checked_name(name):
    """The kind of a file name that can be a file and can stand between quotes in one line."""
    # `isprintable` refuses control characters and those that turn the direction of the text.
    if (not isinstance(name, str) or not name.isprintable() or any(mark in name for mark in '/\\"')
            or name.startswith((".", "-", " ")) or name.endswith(" ")
            or not 0 < len(name) <= MAX_NAME or len(name.encode()) > MAX_NAME_BYTES):
        raise Refusal(422, "file_name")
    _, dot, extension = name.rpartition(".")
    if not dot or extension.lower() not in KINDS:
        raise Refusal(415, "file_type")
    return extension.lower()


def office(kind, data):
    """Whether the bytes are a zip with the parts of this kind. The directory is read, and of an OpenDocument file the
    entry that names its type. Nothing is unpacked."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if len(names) > MAX_ENTRIES:
                return False
            if kind in OPEN_TYPES:
                if "content.xml" not in names or not archive.getinfo("content.xml").file_size:
                    return False
                # The format demands this entry without compression. A compressed one can unpack to gigabytes at the
                # first read, so it is refused by the directory alone.
                info = archive.getinfo("mimetype")
                if info.compress_type != zipfile.ZIP_STORED or info.file_size > 200:
                    return False
                with archive.open(info) as entry:
                    return entry.read(200) == f"application/vnd.oasis.opendocument.{OPEN_TYPES[kind]}".encode()
            # A macro project has no place in these kinds.
            return (all(archive.getinfo(part).file_size > 0 for part in ("[Content_Types].xml", OFFICE_PARTS[kind]))
                    and not any(name.rsplit("/", 1)[-1].lower() == "vbaproject.bin" for name in names))
    # A broken zip raises errors of many kinds (the zip, its compression, its encryption); each means the same.
    except Exception:
        return False


def checked_content(kind, data):
    """`(preview, lines, cut)` of bytes that are what their kind says. Only a text kind has a preview."""
    if not data:
        raise Refusal(422, "file_empty")
    wrong = Refusal(415, "file_content")
    if kind in TEXT_KINDS:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise wrong from None  # the error would carry the content
        if CONTROLS.search(text):
            raise wrong
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.count("\n") + (bool(text) and not text.endswith("\n"))
        return text[:PREVIEW_CHARS], lines, len(text) > PREVIEW_CHARS
    if not (data.startswith(b"%PDF-") if kind == "pdf" else office(kind, data)):
        raise wrong
    return "", 0, False


def checked(name, data):
    """`(kind, preview, lines, cut)` of one file that may be kept."""
    kind = checked_name(name)
    if len(data) > MAX_BYTES:
        raise Refusal(413, "body_too_large")
    return (kind, *checked_content(kind, data))


# The server's list.


class ListPlace(pictures.Place):
    names_read = FILE_NAME


class Files(pictures.Pictures):
    """The list of one server. `of` gives the one object that all requests share."""

    database_name = "files.sqlite"
    # The table of the pictures, with the columns of a file: the statements of `Pictures` serve both.
    schema = (pictures.SCHEMA[0].replace(
        "caption TEXT NOT NULL,",
        "caption TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, preview TEXT NOT NULL,"
        " lines INTEGER NOT NULL, cut INTEGER NOT NULL,"), *pictures.SCHEMA[1:])
    place_class = ListPlace
    most = 1
    noun = "file"
    # A good send of a file stays "asked" until the transcript shows its line, and that line can stay away.
    repeatable = ("unsure", "asked")
    # The policy of an ordinary file, which the picture store does not share: it waits an hour, and it makes no room
    # for one that waits. `Pictures` sets its own, for `Files` inherits both `expire` and `make_room`.
    waiting_seconds = pictures.WAITING_SECONDS
    keep_waiting = False
    # No method gives the bytes to a page, and no agent puts a file here.
    open = save_shown = None

    @staticmethod
    def receipt_text(text):
        return display_text(text).strip()

    def total(self):
        return TOTAL_BYTES

    @staticmethod
    def file_name(row):
        return f"{row['id']}.bin"

    @staticmethod
    def record(row):
        return {**{key: row[key] for key in ("id", "name", "kind", "size", "lines", "preview")},
                "cut": bool(row["cut"]), "removed": row["removed_at"] is not None}

    def copied(self, row):
        return {key: row[key] for key in ("caption", "name", "kind", "preview", "lines", "cut")}

    def remove(self, work, rows):
        super().remove(work, rows)
        # The preview is content, and goes with the bytes.
        for row in rows:
            work.execute("UPDATE pictures SET preview = '' WHERE id = ?", (row["id"],))

    def save(self, session, device, client_id, name, data, found=None):
        """Keep one upload of a page; it waits until a submission takes it. A repeat gets the first record again.
        `found` is the answer of `checked` for this name and these bytes, when the caller has it."""
        if not pictures.is_name(session) or not pictures.is_name(device) or not pictures.is_id(client_id):
            raise Refusal(422, "invalid_message")
        kind, preview, lines, cut = found or checked(name, data)
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE session = ? AND device = ? AND client_id = ?",
                               (session, device, client_id)).fetchone()
            if row is not None:
                return self.repeated(row, sha256=hashlib.sha256(data).hexdigest(), name=name)
            self.check_limits(work, device)
            self.make_room(work, len(data))
            return self.record(self.add(work, data, kind, 0, 0, session=session, origin="person", device=device,
                                        client_id=client_id, name=name, kind=kind, preview=preview, lines=lines,
                                        cut=int(cut)))

    def take(self, session, file_id, device):
        """The record and the bytes of one file, for the send by the device that uploaded it."""
        if not pictures.is_id(file_id) or not self.exists():
            raise self.missing()
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE id = ? AND session = ? AND device = ?",
                               (file_id, session, device)).fetchone()
        if row is None:
            raise self.missing()
        if row["removed_at"] is not None:
            raise Refusal(410, "file_gone")
        return self.record(row), self.stored(row)

    def seen(self, session, events):
        """Attachment records for transcript events with a matching question and file reference.

        A file bound to a message shows on that event only. A text match serves a send that is still open, and one
        open send answers one event only, so two events with the same words do not both show the file."""
        if not events or not self.exists():
            return {}
        found, open_sends, claimed = {}, [], set()
        with self.transaction() as work:
            for event, (question, file_id, name) in events.items():
                row = work.execute("SELECT p.*, s.state, s.strip_hash, s.text_hash FROM pictures p"
                                   " JOIN submissions s ON s.id = p.submission"
                                   " WHERE p.id = ? AND p.session = ?", (file_id, session)).fetchone()
                if row is None or name != display_text(row["name"]):
                    continue
                if row["message_id"] is not None:
                    # The file belongs to one message; no other event shows it, whatever the text says.
                    if event != row["message_id"]:
                        continue
                elif (pictures.digest(self.receipt_text(question)) not in (row["strip_hash"], row["text_hash"])
                        or row["submission"] in claimed):
                    # The text confirms a send that is still open, and one open send answers the first event only.
                    continue
                else:
                    claimed.add(row["submission"])
                found[event] = self.record(row)
                if row["state"] in pictures.MOVES and pictures.is_name(event):
                    open_sends.append((row["submission"], event))
        for submission, event in open_sends:
            # Another event can have ended it a moment ago.
            with suppress(Refusal):
                self.end(submission, "delivered", event)
        return found


_lists, _lists_guard = WeakKeyDictionary(), threading.Lock()


def of(access):
    """The list beside this access file. All listeners and requests of a server share it."""
    with _lists_guard:
        if access not in _lists:
            _lists[access] = Files(access.path.parent)
        return _lists[access]


# The owner's folder.


@contextmanager
def private_folder(name, parent=None, create=False):
    """A folder of this account that is no link and is closed to others, as a descriptor. `name` is below `parent`."""
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
    descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        pictures.Place.private(os.fstat(descriptor), stat.S_ISDIR)
        yield descriptor
    finally:
        os.close(descriptor)


def held(folder, name, limit):
    """The bytes of a private file that is there already, at most one more than `limit`."""
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with open(descriptor, "rb") as source:
        info = os.fstat(descriptor)
        pictures.Place.private(info, stat.S_ISREG)
        if info.st_nlink != 1:
            raise ValueError("The file has another name")
        return source.read(limit + 1)


def trim_owner_space(kept, available, cutoff, remove):
    """Fit stored entries in the available bytes, starting with the oldest eligible entry."""
    over = sum(size for _, size, _ in kept) - available
    for written, size, entry in sorted(kept):
        if over <= 0 or written > cutoff:
            break
        if remove(entry):
            over -= size
    return over


class OwnFiles:
    """The files of the account that runs an agent: `files/<id>/<name>` below its folder of pictures."""

    def __init__(self, folder=None, clock=time.time):
        self.root = Path(pictures.owner_pictures() if folder is None else folder)
        self.clock = clock

    def keep(self, file_id, name, data):
        """Write one file, checked again here, and return its path. The same bytes a second time change nothing."""
        if not pictures.is_id(file_id):
            raise ValueError("The ID of a file is 32 hex digits")
        import fcntl  # here, as in `pictures.journal`

        checked(name, data)
        path = str(self.root / "files" / file_id / name)
        # The longest form of the line. The folder is from the environment of the account, so it is checked too.
        if not path.isprintable() or '"' in path or len(reference(path, "claude")) > MAX_REFERENCE:
            raise ValueError("The folder of the files cannot stand in one line of a message")
        os.makedirs(self.root.parent, mode=0o700, exist_ok=True)
        with private_folder(self.root, create=True) as root, private_folder("files", root, create=True) as files:
            # Several helpers of one account write here. From the look at the total to the end of the write only one
            # may go on, or two files that fit alone pass the limit together. The close of the folder ends the lock.
            fcntl.flock(files, fcntl.LOCK_EX)
            self.sweep(incoming=len(data), keeping=file_id)
            with private_folder(file_id, files, create=True) as folder:
                present = [entry for entry in os.listdir(folder) if not pictures.TEMPORARY_NAME.fullmatch(entry)]
                if present:
                    if present != [name] or held(folder, name, len(data)) != data:
                        raise ValueError("The ID has another file")
                    return path
                temporary = f"tmp-{secrets.token_hex(16)}"
                try:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    with os.fdopen(os.open(temporary, flags, 0o600, dir_fd=folder), "wb") as target:
                        target.write(data)
                        target.flush()
                        os.fsync(target.fileno())
                    os.rename(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
                    os.fsync(folder)
                finally:
                    with suppress(FileNotFoundError):
                        os.unlink(temporary, dir_fd=folder)
        # The message names this path, so this account must be able to open it before anything is sent.
        if Path(path).read_bytes() != data:
            raise ValueError("The path has another file")
        return path

    def sweep(self, incoming=0, keeping=None):
        """Remove the files that are 30 days old and what a cut write left. Over the limit the oldest files older than a
        day go too; when `incoming` more bytes still do not fit, they are refused. Only plain files in folders that
        are named by an ID are touched, and the ID `keeping` stays."""
        now, available = self.clock(), TOTAL_BYTES - incoming
        over = -available
        # Without the folder there is nothing to remove.
        with suppress(FileNotFoundError), private_folder(self.root) as root, private_folder("files", root) as files:
            kept, emptied = [], set()
            for file_id in filter(pictures.is_id, os.listdir(files)):
                # One folder that cannot be trusted does not stop the sweep of the others.
                with suppress(OSError, ValueError), private_folder(file_id, files) as folder:
                    for name in os.listdir(folder):
                        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                        seconds = (pictures.WAITING_SECONDS if pictures.TEMPORARY_NAME.fullmatch(name)
                                   else pictures.KEEP_SECONDS)
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        if info.st_mtime <= now - seconds:
                            os.unlink(name, dir_fd=folder)
                            emptied.add(file_id)
                        elif file_id != keeping:
                            kept.append((info.st_mtime, info.st_size, (file_id, name)))

            def remove(entry):
                file_id, name = entry
                with suppress(OSError, ValueError), private_folder(file_id, files) as folder:
                    os.unlink(name, dir_fd=folder)
                    emptied.add(file_id)
                    return True
                return False

            over = trim_owner_space(kept, available, now - pictures.ROOM_SECONDS, remove)
            for file_id in filter(pictures.is_id, os.listdir(files)):
                # Only an empty folder goes. A new one that lost nothing can be that of a write that runs now.
                with suppress(OSError):
                    info = os.stat(file_id, dir_fd=files, follow_symlinks=False)
                    if file_id != keeping and (file_id in emptied or info.st_mtime <= now - pictures.WAITING_SECONDS):
                        os.rmdir(file_id, dir_fd=files)
        if incoming and over > 0:
            raise Refusal(507, "files_full")


# The bytes on their way from the server to the helper of the owner.


def packet(record):
    return {key: record[key] for key in ("id", "name", "size")}


def receive(stream, header):
    """The bytes of the file of `header`. The sender half-closes its socket, so even one extra byte refuses them."""
    if (not isinstance(header, dict) or not pictures.is_id(header.get("id")) or not isinstance(header.get("name"), str)
            or type(header.get("size")) is not int or not 0 < header["size"] <= MAX_BYTES):
        raise ValueError
    data = stream.read(header["size"])
    if len(data) != header["size"] or stream.read(1):
        raise ValueError
    return data


# The line of a message.


def reference(path, provider):
    mention = "" if provider == "codex" else "@"
    return f'Attached file: {mention}"{path}" (sent from the chat)'


def references(text, paths, provider):
    """The message with the references of its attachments: one line after a blank line for each path, in the order in
    which they were attached. The form of one file and of many pictures is this one form."""
    lines = [reference(path, provider) for path in paths]
    return "\n\n".join((text, *lines) if text else lines)


def shown(text):
    """`split` of the text of an event. Claude Code puts line ends around a text that it records as pasted."""
    return split(text.strip("\n")) if isinstance(text, str) else None


def split(text, picture=False):
    """`(question, file_id, name)` of a text whose last line is a reference, or None.

    With `picture`, the last line names a picture of the helper by its ID and its image extension, and the answer gives
    that name; the words of a file kind are not checked then, for a picture is no kind of `checked_name`."""
    question, _, last = text.rpartition("\n")
    match = (PICTURE_REFERENCE if picture else REFERENCE).fullmatch(last)
    if match is None:
        return None
    if picture:
        return question.removesuffix("\n"), match[1], f"{match[1]}.{match[2]}"
    file_id, name = match.groups()
    try:
        checked_name(name)
    except Refusal:
        return None
    # One line end went with the split; this is the blank line.
    return question.removesuffix("\n"), file_id, name


def attached(text, picture=True):
    """`(question, names)` of a text whose last lines are references, one after a blank line each, in the order in
    which they were attached; None when its last line is no reference. The suffix goes in reverse order, one line at
    a time, so the question is the exact text that went before the first reference and the names come back in the
    order of the attachments."""
    if not isinstance(text, str):
        return None
    names, question = [], text
    while (found := split(question, picture)) is not None:
        question, _, name = found
        names.append(name)
    return (question, list(reversed(names))) if names else None


def hide_references(event, names):
    """Take the lines that name the pictures of a message of the person out of its text, when they name exactly
    `names`, in their order. Any other text stays as it is: what it names is not the picture of this message."""
    if event.get("role") == "user" and isinstance(event.get("text"), str):
        found = attached(event["text"].strip("\n"))
        if found and found[1] == names:
            event["text"] = found[0]
