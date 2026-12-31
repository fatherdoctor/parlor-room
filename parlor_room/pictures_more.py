"""The pictures of the owner's folder and of one send, beside the server's list (`pictures.py`).

- `Owner` is the folder of the account that runs an agent. `issue` fixes there whose picture it is, and `redeem` gives
  the bytes only to the same session and the same tool call.
- One send goes out through `journal` and `attempt`, which write the files it uses, and `checked_paths` reads them back;
  `packet`, `names`, `validate_headers` and `receive` carry the bytes, and `read_reply` takes the answer.
- The checks and limits shared by both halves are defined here. Runtime lookups use `pictures.py` so replacements
  of names on that module are visible here too.

The check of the bytes and the writing of a file are those of the room (`room/images.py`). Every file of the owner's
folder is opened one way only, `Place.read`. No function takes a path or a file name from a caller: an ID is 32 hex
digits, and the name is made here. A no is a `Refusal`, as in the room.
"""

import re
import time
from contextlib import contextmanager
from dataclasses import dataclass

from .pictures_parts import Place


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
    from . import pictures

    return pictures.Refusal(404, "no_picture")


def is_id(value):
    from . import pictures

    return isinstance(value, str) and pictures.HEX_ID.fullmatch(value) is not None


def is_name(value):
    """Whether this can be the ID of a session, a device, a message or a tool call."""
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable()


def one_line(text):
    """A caption as it is kept: one line without control characters, at most 200 characters."""
    from . import pictures

    return " ".join(pictures.clean_body(text).split())[:pictures.MAX_CAPTION].rstrip()


def cleaned(data, limit, declared=None):
    """The `Image` and the clean bytes. Without a declared type the bytes alone say it."""
    from . import pictures

    if len(data) > limit:
        raise pictures.Refusal(413, "body_too_large")
    if declared is None:
        try:
            declared = pictures.image_check.inspect(data).type
        except ValueError as error:
            raise (pictures.Refusal(415, "image_type") if str(error) == "type"
                   else pictures.Refusal(422, "invalid_image")) from error
    image, clean = pictures.images.Upload.checked(data, declared)
    # The clean block for the orientation can be a few bytes longer than a very short one.
    if len(clean) > limit:
        raise pictures.Refusal(413, "body_too_large")
    return image, clean


# The owner's folder.


def owner_pictures():
    """The folder of this account. A second copy (docs/two-copies.md) has one of its own."""
    from . import pictures

    value = pictures.os.environ.get(pictures.FOLDER_VARIABLE)
    if value:
        if not pictures.os.path.isabs(value):
            raise ValueError(f"{pictures.FOLDER_VARIABLE} must be a whole path")
        return pictures.Path(value)
    own = pictures.own_folder()
    return own / "pictures" if own else pictures.Path.home() / ".local" / "state" / pictures.NAME / "pictures"


def remove_oldest(kept, over, now, remove):
    """The rule of the limit, for the pictures here and for the files (`files.OwnFiles`). `kept` has `(time, size, key)`
    of all that is there, and `over` is what comes, less the limit. While that is too much, the oldest go that are older
    than a day; `remove(key)` says whether one went. Return the bytes that are still over the limit."""
    from . import pictures

    over += sum(size for _, size, _ in kept)
    for written, size, key in sorted(kept):
        if over <= 0 or written > now - pictures.ROOM_SECONDS:
            break
        if remove(key):
            over -= size
    return over


class OwnPlace(Place):
    def __init__(self, path, outer=None):
        from . import pictures

        self.path = pictures.Path(path)
        self.outer = self.path if outer is None else pictures.Path(outer)


class Owner:
    """The pictures of the account that runs an agent: `<id>.png`, `.jpg` or `.webp`, the caption in `<id>.txt`, and for
    a picture of the agent the receipt in `<id>.json`."""

    def __init__(self, folder=None, clock=time.time):
        from . import pictures

        self.place = pictures.OwnPlace(pictures.owner_pictures() if folder is None else folder)
        self.clock = clock

    @contextmanager
    def locked(self):
        """The folder for one writer. Several processes of one account write here. From the look at what is there to the
        end of the write only one may go on, or two pictures that fit alone pass the limit together. The close of the
        folder ends the lock."""
        import fcntl  # here, as in `journal`

        from . import pictures

        pictures.os.makedirs(self.place.path.parent, mode=0o700, exist_ok=True)
        self.place.check(create=True)
        with self.place.opened() as folder:
            fcntl.flock(folder, fcntl.LOCK_EX)
            yield

    def write(self, files, keeping=()):
        """Make room for `(name, bytes)` of each file and write them, all or none. The caller holds the lock."""
        self.sweep(sum(len(content) for _, content in files), keeping)
        written = []
        try:
            for name, content in files:
                written.append(name)
                self.place.write(name, content)
        except (OSError, ValueError):
            for name in written:
                self.place.delete(name)
            raise

    def keep(self, data, caption, owner=None):
        from . import pictures

        image, clean = pictures.cleaned(data, pictures.SHOW_BYTES)
        caption = pictures.one_line(caption)
        picture_id = pictures.secrets.token_hex(16)
        # The picture is the last one: before it has its name, the ID is "no such picture".
        files = [(f"{picture_id}.txt", caption.encode()),
                 (f"{picture_id}.{pictures.images.EXTENSIONS[image.type]}", clean)]
        if owner is not None:
            owner = {**owner, "sha256": pictures.hashlib.sha256(clean).hexdigest()}
            files.insert(0, (f"{picture_id}.json", pictures.json.dumps({"id": picture_id, **owner}).encode()))
        try:
            with self.locked():
                known = None if owner is None else self.find(owner, caption)
                if known is None:
                    self.write(files)
        except (OSError, ValueError) as error:
            raise pictures.Refusal(503, "pictures_unavailable") from error
        return known or picture_id

    def receipt(self, picture_id):
        """The receipt of this ID, or {}."""
        from . import pictures

        try:
            found = pictures.json.loads(self.read(f"{picture_id}.json", pictures.MAX_RECORD) or b"null")
        except (ValueError, RecursionError):
            return {}
        return found if isinstance(found, dict) else {}

    def find(self, owner, caption):
        """The ID of a copy that is here already with this receipt and this caption, or None. One whose picture is gone
        or changed does not count."""
        from . import pictures

        for name in self.place.names():
            picture_id, _, extension = name.partition(".")
            if extension != "json" or not pictures.is_id(picture_id):
                continue
            receipt = self.receipt(picture_id)
            if all(receipt.get(key) == value for key, value in owner.items()):
                with pictures.suppress(pictures.Refusal):
                    if self.redeem(picture_id, owner["session"], owner["call"])[1] == caption:
                        return picture_id
        return None

    def read(self, name, limit):
        """The bytes of one file. One that is 30 days old is as if it were not there, also before a sweep removes it."""
        from . import pictures

        return self.place.read(name, limit, after=self.clock() - pictures.KEEP_SECONDS)

    def load(self, picture_id):
        from . import pictures

        caption = self.read(f"{picture_id}.txt", pictures.MAX_RECORD)
        for extension in pictures.images.EXTENSIONS.values():
            data = self.read(f"{picture_id}.{extension}", pictures.SHOW_BYTES)
            if data is not None and caption is not None:
                return data, caption.decode("utf-8", "replace")
        raise pictures.no_picture()

    def put(self, data, caption=""):
        """Check, clean and write one picture; return its new ID."""
        return self.keep(data, caption)

    def get(self, picture_id):
        """The bytes and the caption. A picture with a receipt comes only from `redeem`."""
        from . import pictures

        if not pictures.is_id(picture_id) or pictures.os.path.lexists(self.place.path / f"{picture_id}.json"):
            raise pictures.no_picture()
        return self.load(picture_id)

    def issue(self, data, caption, session, call):
        """Keep a picture that the agent of `session` shows in the tool call `call`; return its ID. The receipt is on the
        disk before this returns, and nothing changes it afterwards. The same picture for the same call again gives the
        first ID, also after a restart: a new process of Codex reads its whole history again."""
        from . import pictures

        if not pictures.is_name(session) or not pictures.is_name(call):
            raise pictures.Refusal(422, "invalid_message")
        return self.keep(data, caption, {"session": session, "call": call})

    def redeem(self, picture_id, session, call):
        """The bytes and the caption for the session and the call of the receipt, and for nobody else. Asking changes nothing,
        so it does not matter who asks first."""
        from . import pictures

        if not pictures.is_id(picture_id):
            raise pictures.no_picture()
        receipt = self.receipt(picture_id)
        if (not pictures.is_name(session) or not pictures.is_name(call)
                or (receipt.get("id"), receipt.get("session"), receipt.get("call")) != (picture_id, session, call)):
            raise pictures.no_picture()
        data, caption = self.load(picture_id)
        if pictures.hashlib.sha256(data).hexdigest() != receipt.get("sha256"):
            raise pictures.no_picture()
        return data, caption

    def sweep(self, incoming=0, keeping=()):
        """Remove the pictures that are 30 days old, and what a write that was cut off left behind. Over the limit the
        oldest pictures older than a day go too; when `incoming` more bytes still do not fit, they are refused. The files
        of one ID go together, and the IDs `keeping`, which are written again now, make no room. No other name is
        touched."""
        from . import pictures

        now, groups = self.clock(), {}
        for name in self.place.names():
            if pictures.TEMPORARY_NAME.fullmatch(name) or pictures.FILE_NAME.fullmatch(name):
                with pictures.suppress(FileNotFoundError):
                    info = pictures.os.lstat(self.place.path / name)
                    groups.setdefault(name.partition(".")[0], []).append((info.st_mtime, info.st_size, name))

        def remove(key):
            # The receipt goes last: without it, a picture that is still there would be for everybody who asks.
            names = sorted((name for _, _, name in groups[key]), key=lambda name: name.endswith(".json"))
            return all([self.place.delete(name) for name in names])

        kept = []
        for key, rows in groups.items():
            seconds = pictures.WAITING_SECONDS if pictures.TEMPORARY_NAME.fullmatch(key) else pictures.KEEP_SECONDS
            # As in `load`, one old file makes the whole picture old.
            written = min(stamp for stamp, _, _ in rows)
            if written <= now - seconds and remove(key):
                continue
            if key not in keeping:
                kept.append((written, sum(size for _, size, _ in rows), key))
        if pictures.remove_oldest(kept, incoming - pictures.TOTAL_BYTES, now, remove) > 0 and incoming:
            raise pictures.Refusal(507, "pictures_full")

    def gate(self, pid):
        """The bytes of `gates/<pid>.json`, in which the gate of the agent with this process names its socket, or None."""
        from . import pictures

        return pictures.OwnPlace(self.place.path / "gates", outer=self.place.path).read(
            f"{pid}.json", pictures.MAX_RECORD)


def owner_sweeps():
    """The `service_actions` of a gate, which `serve_forever` calls about twice a second. The first call sweeps the owner's
    folder, and then one call an hour does, so what is too old goes without a new picture."""
    from . import pictures

    due = 0

    def step():
        nonlocal due
        if pictures.time.monotonic() >= due:
            due = pictures.time.monotonic() + pictures.SWEEP_SECONDS
            # A folder that cannot be used must not end the gate.
            with pictures.suppress(OSError, ValueError, RuntimeError):
                pictures.Owner().sweep()
            # The other files of the same folder, each with a try of its own. `files` imports `pictures`.
            from . import files
            with pictures.suppress(OSError, ValueError, RuntimeError):
                files.OwnFiles().sweep()
    return step


def issue(data, caption, session, call):
    from . import pictures

    return pictures.Owner().issue(data, caption, session, call)


def redeem(picture_id, session, call):
    from . import pictures

    return pictures.Owner().redeem(picture_id, session, call)


def digest(text):
    from . import pictures

    return pictures.hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def names(paths):
    """Compare only basenames. A transcript is never a source of file paths to open."""
    from . import pictures

    if not isinstance(paths, list) or not 1 <= len(paths) <= pictures.MAX_PICTURES:
        return []
    result = []
    for path in paths:
        if not isinstance(path, str):
            return []
        name = path.rsplit("/", 1)[-1]
        if not pictures.re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|webp)", name):
            return []
        result.append(name)
    return result


def packet(records):
    return ([{key: row[key] for key in ("id", "type", "size")} for row, _ in records],
            b"".join(data for _, data in records))


def validate_headers(headers):
    from . import pictures

    if not isinstance(headers, list) or not 1 <= len(headers) <= pictures.MAX_PICTURES:
        raise ValueError
    seen = set()
    for row in headers:
        if (not isinstance(row, dict) or not pictures.is_id(row.get("id")) or row["id"] in seen
                or type(row.get("size")) is not int or not 0 < row["size"] <= pictures.PAGE_BYTES
                or row.get("type") not in tuple(pictures.images.EXTENSIONS)):
            raise ValueError
        seen.add(row["id"])


def receive(stream, headers):
    """The sender half-closes its socket so even one extra byte refuses the entire batch."""
    from . import pictures

    pictures.validate_headers(headers)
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
    from . import pictures

    import fcntl

    folder = pictures.OwnPlace(owner.place.path / "submissions", owner.place.path)
    folder.check(create=True)
    with folder.opened() as descriptor:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        name = "0.json"
        entries = {}
        try:
            pictures.os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raw = folder.read(name, pictures.MIB)
            if raw is None:
                raise ValueError
            entries = pictures.json.loads(raw)
            if not isinstance(entries, dict) or not all(
                    pictures.is_id(value) and isinstance(entry, dict) and entry.get("state") in pictures.MOVES["asked"]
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
        folder.write(name, pictures.json.dumps(entries).encode())


def attempt(submission, records, send):
    """Claim before writing any file used for input. Only the callback can cross the submission boundary."""
    from . import pictures

    if not pictures.is_id(submission):
        return {"state": "unsent"}
    try:
        owner = pictures.Owner()
        owner.place.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        known = pictures.journal(owner, submission)
        if known is not None:
            return known
    except (OSError, ValueError):
        return {"state": "unsent"}
    current = pictures.Attempt([])
    try:
        pictures.validate_headers([row for row, _ in records])
        files = []
        for row, data in records:
            if len(data) != row["size"]:
                raise ValueError
            image, clean = pictures.cleaned(data, pictures.PAGE_BYTES, row["type"])
            files.append((f"{row['id']}.{pictures.images.EXTENSIONS[image.type]}", clean))
        try:
            with owner.locked():
                # A picture of a send that ended as unsent can be here already, and comes again under its ID.
                owner.write(files, [row["id"] for row, _ in records])
        except pictures.Refusal as refusal:
            current.reason = refusal.error
            raise
        current.files.extend((str(owner.place.path / name), pictures.hashlib.sha256(clean).digest())
                             for name, clean in files)
        send(current)
    except (ValueError, OSError, RuntimeError, pictures.Refusal):
        # The callback sets unsure immediately before Enter or the RPC, even when its reply never comes.
        pass
    result = current.result()
    with pictures.suppress(OSError, ValueError):
        pictures.journal(owner, submission, result)
    return result


def checked_paths(attempt):
    from . import pictures

    owner = pictures.Owner()
    paths = []
    for path, expected in attempt.files:
        data = owner.read(pictures.Path(path).name, pictures.PAGE_BYTES)
        if data is None or pictures.hashlib.sha256(data).digest() != expected:
            raise pictures.no_picture()
        paths.append(path)
    return paths


def read_reply(channel, request_id):
    from . import pictures

    with channel.makefile("rb") as stream:
        header = stream.readline(pictures.MAX_RECORD)
        if not header.endswith(b"\n"):
            raise ValueError
        reply = pictures.json.loads(header)
        if not isinstance(reply, dict) or reply.get("id") != request_id:
            raise ValueError
        if reply.get("accepted") is False:
            raise pictures.no_picture()
        if (reply.get("accepted") is not True or type(reply.get("size")) is not int
                or not 0 < reply["size"] <= pictures.SHOW_BYTES
                or not isinstance(reply.get("caption"), str)):
            raise ValueError
        data = stream.read(reply["size"] + 1)
        if len(data) != reply["size"]:
            raise ValueError
        return {"data": data, "caption": reply["caption"]}
