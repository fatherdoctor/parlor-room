"""The pictures of the owner's folder and of one send, beside the server's list (`pictures.py`).

- `Owner` is the folder of the account that runs an agent. `issue` fixes there whose picture it is, and `redeem` gives
  the bytes only to the same session and the same tool call.
- One send goes out through `journal` and `attempt`, which write the files it uses, and `checked_paths` reads them back;
  `packet`, `names`, `validate_headers` and `receive` carry the bytes, and `read_reply` takes the answer.
- The checks and the limits that both halves use stand here, so that this module imports nothing from `pictures.py`.

The check of the bytes and the writing of a file are those of the room (`room/images.py`). Every file of the owner's
folder is opened one way only, `Place.read`. No function takes a path or a file name from a caller: an ID is 32 hex
digits, and the name is made here. A no is a `Refusal`, as in the room.
"""

import hashlib
import json
import os
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .onboard.paths import NAME, own_folder
from .pictures_parts import FILE_NAME, Place
from .room import image_check, images
from .room.cli import clean_body
from .room.pipeline import Refusal


# Another place for the owner's folder: for tests, and for a sandbox that cannot write in the usual one.
FOLDER_VARIABLE = "PARLOR_ROOM_PICTURES"

MIB = 1024 ** 2
PAGE_BYTES, SHOW_BYTES = MIB, 5 * MIB
MAX_CAPTION = 200
MAX_PICTURES = 4  # of one submission

MAX_WAITING, WAITING_SECONDS = 8, 3600
# A picture makes room for a new one only when it is older than the first, and none stays longer than the second.
ROOM_SECONDS, KEEP_SECONDS = 24 * 3600, 30 * 24 * 3600
# How often a running server looks for what is too old. Every other call looks too.
SWEEP_SECONDS = 3600

HEX_ID = re.compile(r"[0-9a-f]{32}")
TEMPORARY_NAME = re.compile(r"tmp-[0-9a-f]{32}")
MAX_RECORD = 4096  # a receipt, a caption or the file of a gate, in bytes

# From each state, the states that can follow. `delivered` and `unsent` are final.
MOVES = {"asked": ("delivered", "unsent", "unsure"), "unsure": ("delivered",)}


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
            # The other files of the same folder, each with a try of its own. `files` imports `pictures`.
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
