"""The pictures of the owner's folder and of one send, beside the server's list (`pictures.py`).

- `Owner` is the folder of the account that runs an agent. `issue` fixes there whose picture it is, and `redeem` gives
  the bytes only to the same session and the same tool call. `show` keeps a picture for no chat yet, and `bind` gives
  it to one session and one call, once; a picture that nobody bound in an hour goes.
- One send goes out through `journal` and `attempt`, which write the files it uses, and `checked_paths` reads them back;
  `packet`, `names`, `validate_headers` and `receive` carry the bytes, and `read_reply` takes the answer.
- The checks and limits shared by both halves are defined here. Runtime lookups use `pictures.py` so replacements
  of names on that module are visible here too.

The check of the bytes and the writing of a file are those of the room (`room/images.py`). Every file of the owner's
folder is opened one way only, `Place.read`. No function takes a path or a file name from a caller: an ID is 32 hex
digits, and the name is made here. A no is a `Refusal`, as in the room.
"""

import re
import stat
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
OWNER_FULL = "The agent account's picture folder is full."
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
    def locked(self, create=False):
        import fcntl

        if create:
            self.place.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.place.check(create=create)
        with self.place.opened() as folder:
            fcntl.flock(folder, fcntl.LOCK_EX)
            yield folder

    def keep(self, data, caption, owner=None, reuse=False):
        from . import pictures

        image, clean = pictures.cleaned(data, pictures.SHOW_BYTES)
        picture_id = pictures.secrets.token_hex(16)
        # The picture is the last one: before it has its name, the ID is "no such picture".
        files = [(f"{picture_id}.txt", pictures.one_line(caption).encode()),
                 (f"{picture_id}.{pictures.images.EXTENSIONS[image.type]}", clean)]
        if owner is not None:
            receipt = {"id": picture_id, **owner, "sha256": pictures.hashlib.sha256(clean).hexdigest()}
            files.insert(0, (f"{picture_id}.json", pictures.json.dumps(receipt).encode()))
        try:
            with self.locked(create=True) as folder:
                if reuse and owner:
                    known = self.find_receipt(folder, owner["session"], owner["call"])
                    if known is not None:
                        return known
                self.write(folder, files)
        except (OSError, ValueError) as error:
            raise pictures.Refusal(503, "pictures_unavailable") from error
        return picture_id

    def write(self, folder, files):
        """Admit a whole batch before writing any of it. The caller holds the folder lock."""
        from . import pictures

        existing = set(pictures.os.listdir(folder))
        written = []
        try:
            self.trim(folder, {name: len(content) for name, content in files})
            for name, content in files:
                if name not in existing:
                    written.append(name)
                self.place.write(name, content)
        except (OSError, ValueError):
            for name in written:
                self.place.delete(name)
            raise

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

    def issue(self, data, caption, session, call, *, reuse=False):
        """Keep a picture for this session and call and return its receipt ID.

        With reuse, a valid receipt for the same session and call keeps its original ID.
        """
        from . import pictures

        if not pictures.is_name(session) or not pictures.is_name(call):
            raise pictures.Refusal(422, "invalid_message")
        return self.keep(data, caption, {"session": session, "call": call}, reuse)

    def show(self, data, caption):
        """Keep a picture that a `show` command of Codex took, for no chat yet, and return its new ID. Its receipt
        names no session and no call, so neither `get` nor `redeem` gives it to anybody before `bind`."""
        return self.keep(data, caption, {})

    def unbound(self, picture_id, after=None):
        """The receipt of a picture of `show` that no chat has yet, or None."""
        from . import pictures

        try:
            receipt = pictures.json.loads(self.place.read(f"{picture_id}.json", pictures.MAX_RECORD, after) or b"null")
        except (ValueError, RecursionError):
            return None
        if not isinstance(receipt, dict) or set(receipt) != {"id", "sha256"} or receipt["id"] != picture_id:
            return None
        return receipt

    def bind(self, picture_id, session, call):
        """Give a picture of `show` that no chat has yet to this session and this call, once and on the disk. True
        when it is theirs now, also when it was before; False for every other ID, and for one that waited an hour.
        A folder that cannot be used is a `Refusal`, so the caller can ask again."""
        from . import pictures

        if not pictures.is_id(picture_id) or not pictures.is_name(session) or not pictures.is_name(call):
            return False
        try:
            with self.locked():
                with pictures.suppress(pictures.Refusal):
                    self.redeem(picture_id, session, call)
                    return True
                receipt = self.unbound(picture_id, self.clock() - pictures.WAITING_SECONDS)
                if receipt is None:
                    return False
                with pictures.suppress(pictures.Refusal):
                    if pictures.hashlib.sha256(self.load(picture_id)[0]).hexdigest() == receipt["sha256"]:
                        bound = {"id": picture_id, "session": session, "call": call, "sha256": receipt["sha256"]}
                        self.place.write(f"{picture_id}.json", pictures.json.dumps(bound).encode())
                        return True
                return False
        except FileNotFoundError:
            return False  # No folder: no picture.
        except (OSError, ValueError) as error:
            raise pictures.Refusal(503, "pictures_unavailable") from error

    def redeem(self, picture_id, session, call):
        """The bytes and the caption for the session and the call of the receipt, and for nobody else. Asking changes nothing,
        so it does not matter who asks first."""
        from . import pictures

        if not pictures.is_id(picture_id):
            raise pictures.no_picture()
        try:
            receipt = pictures.json.loads(self.read(f"{picture_id}.json", pictures.MAX_RECORD) or b"null")
        except (ValueError, RecursionError):
            receipt = None
        if (not isinstance(receipt, dict) or not pictures.is_name(session) or not pictures.is_name(call)
                or (receipt.get("id"), receipt.get("session"), receipt.get("call")) != (picture_id, session, call)):
            raise pictures.no_picture()
        data, caption = self.load(picture_id)
        if pictures.hashlib.sha256(data).hexdigest() != receipt.get("sha256"):
            raise pictures.no_picture()
        return data, caption

    def find_receipt(self, folder, session, call):
        from . import pictures

        for name in sorted(pictures.os.listdir(folder)):
            picture_id, _, extension = name.partition(".")
            if extension == "json" and pictures.is_id(picture_id):
                with pictures.suppress(pictures.Refusal):
                    self.redeem(picture_id, session, call)
                    return picture_id
        return None

    def sweep(self):
        """Remove expired entries and make room by removing the oldest eligible pictures."""
        from . import pictures

        with pictures.suppress(FileNotFoundError), self.locked() as folder:
            self.trim(folder, {})

    def trim(self, folder, incoming):
        from . import pictures
        from .files import trim_owner_space

        now = self.clock()
        groups = {}
        for name in pictures.os.listdir(folder):
            if not (pictures.FILE_NAME.fullmatch(name) or pictures.TEMPORARY_NAME.fullmatch(name)):
                continue
            with pictures.suppress(FileNotFoundError):
                info = pictures.os.stat(name, dir_fd=folder, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    groups.setdefault(name.partition(".")[0], {})[name] = info

        def remove(names):
            removed = True
            for name in names:
                try:
                    pictures.os.unlink(name, dir_fd=folder)
                except FileNotFoundError:
                    pass
                except OSError:
                    removed = False
            return removed

        available = pictures.TOTAL_BYTES - sum(incoming.values())
        reserved = {name.partition(".")[0] for name in incoming}
        kept = []
        for group, entries in groups.items():
            names = tuple(sorted(entries))
            # The picture dates the group, even when its caption or receipt has a newer timestamp.
            times = [info.st_mtime for name, info in entries.items()
                     if name.rpartition(".")[2] in pictures.images.EXTENSIONS.values()]
            written = min(times or [info.st_mtime for info in entries.values()])
            temporary = pictures.TEMPORARY_NAME.fullmatch(group)
            lifetime = pictures.WAITING_SECONDS if temporary else pictures.KEEP_SECONDS
            # A picture of `show` that no chat took waits as long as a temporary file, and then goes.
            if (not temporary and written <= now - pictures.WAITING_SECONDS and f"{group}.json" in entries
                    and self.unbound(group) is not None):
                lifetime = pictures.WAITING_SECONDS
            if group not in reserved and written <= now - lifetime and remove(names):
                continue
            size = sum(info.st_size for name, info in entries.items() if name not in incoming)
            if group in reserved or temporary:
                available -= size
            else:
                kept.append((written, size, names))
        over = trim_owner_space(kept, available, now - pictures.ROOM_SECONDS, remove)
        if incoming and over > 0:
            raise pictures.Refusal(507, pictures.OWNER_FULL)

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
            name = f"{row['id']}.{pictures.images.EXTENSIONS[image.type]}"
            files.append((name, clean))
            current.files.append((str(owner.place.path / name), pictures.hashlib.sha256(clean).digest()))
        with owner.locked(create=True) as folder:
            owner.write(folder, files)
        send(current)
    except pictures.Refusal as error:
        if error.error == pictures.OWNER_FULL:
            current.reason = pictures.OWNER_FULL
    except (ValueError, OSError, RuntimeError):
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
