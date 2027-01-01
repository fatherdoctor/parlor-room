"""Write the project instructions of a linked agent into its working folder, and take back exactly what was written.

`agent_rules.py` names the destinations and their texts. This file only knows how to change a file of a person with
care, and how to prove later which part of it is Parlor's own.

- The working folder comes from the private record of the agent. It is opened from `/` down with no link at any step,
  belongs to this account, is not the home folder, and no other account may write to it or to a folder below it that
  holds a destination. A destination is a regular file of this account with one name, of at most 1 MiB.
- One operation at a time holds the working folder (`lock`), also the rule for the member command.
- Both destinations are checked before one is written. Right before each write the file is read again: it must be the
  file with the bytes of the check. A file that is there is replaced in one rename in its own folder and keeps its
  mode. A file that is not there is made under its name only while no file has that name.
- Before the first write the journal `rules.json` in the private folder of the agent says what is about to be written:
  the link, the folder, the program, the version of the catalog, and for each destination whether the file was made
  or was there, the digest and the length of the owned bytes, of the file before and of the file after. It holds no
  text of the project. After the last write it is `committed`, and then it is the receipt that proves ownership.
- A write that fails takes back the additions that are proven unchanged. What cannot be proven stays, with the journal
  as `pending`: `pending` says so, and only `cleanup` ends it. A pending journal alone proves nothing and gives nothing.
- No text of a file goes into an answer: an `Outcome` has words and paths only.
"""

import contextlib
import hashlib
import os
import secrets
import stat
import time
from dataclasses import dataclass

from .member_files import Record, is_private_folder, put, read_private, records


MAX_BYTES = 1024 * 1024
JOURNAL, FORMAT = "rules.json", 1
PENDING, COMMITTED = "pending", "committed"
LOCK_SECONDS, LOCK_STEP = 10, 0.05
BOM = b"\xef\xbb\xbf"
MOUNTS = "/proc/self/mountinfo"
# The file systems of another computer. There a rename and a lock are not what they are on a local disk.
REMOTE = frozenset({"nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "ncpfs", "lustre", "glusterfs",
                    "fuse.sshfs", "fuse.rclone", "fuse.s3fs"})

# The words of an outcome. The first four say that all went well.
ADDED, THERE, REMOVED, NOTHING = "added", "there", "removed", "nothing"
CONFLICT, UNSAFE, DAMAGED, UNFINISHED = "conflict", "unsafe", "damaged", "unfinished"
STALE, WAITS, BUSY, FAILED = "stale", "pending", "busy", "failed"


@dataclass(frozen=True)
class Outcome:
    word: str
    changed: tuple[str, ...] = ()  # the destinations that this call changed
    # The destinations that stay as they are, because nothing proves that their content is Parlor's own, or because
    # they are the reason of a refusal. The person looks at them.
    unresolved: tuple[str, ...] = ()
    reason: str = ""  # fixed words, never the text of a file


class Stop(Exception):
    """The operation ends here, and the destination in question stays as it is."""

    def __init__(self, word, reason, path=None):
        super().__init__(reason)
        self.word, self.reason, self.path = word, reason, path


@dataclass
class Step:
    """One write that the check found necessary."""

    path: str  # below the working folder
    before: bytes | None
    seen: tuple | None
    after: bytes
    entry: dict  # what the journal says about it


def measure(data):
    return {"digest": hashlib.sha256(data).hexdigest(), "length": len(data)}


def owned(target):
    return {"digest": target["digest"], "length": target["length"]}


def proved(proof, data):
    """Whether a receipt says that exactly these bytes are an addition of Parlor."""
    return isinstance(proof, dict) and measure(data) == {key: proof.get(key) for key in ("digest", "length")}


# The folders.

def folder_flags():
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def checked_folder(descriptor, path=None):
    info = os.fstat(descriptor)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise Stop(UNSAFE, "a folder belongs to another account, or another account may write to it", path)
    return info


def is_remote(info):
    """Whether the folder lies on a file system of another computer. A table that cannot be read says nothing."""
    try:
        with open(MOUNTS, encoding="utf-8", errors="replace") as source:
            lines = source.read(MAX_BYTES).splitlines()
    except OSError:
        return False
    device = f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"
    for line in lines:
        left, _, right = line.partition(" - ")
        fields, kind = left.split(), right.split()[:1]
        if len(fields) > 2 and fields[2] == device and kind and kind[0] in REMOTE:
            return True
    return False


def open_work(work):
    """`(descriptor, stat)` of the working folder, opened from `/` down with no link at any step."""
    if (not isinstance(work, str) or not work.isprintable() or not os.path.isabs(work) or work.startswith("//")
            or os.path.normpath(work) != work or work == "/"):
        raise Stop(UNSAFE, "the working folder is not the whole path of a project folder")
    try:
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        raise Stop(UNSAFE, "the working folder cannot be opened") from None
    try:
        for part in work.split("/")[1:]:
            try:
                below = os.open(part, folder_flags(), dir_fd=descriptor)
            except OSError:
                raise Stop(UNSAFE, "the working folder is missing, or a link stands on the way to it") from None
            os.close(descriptor)
            descriptor = below
        info = checked_folder(descriptor)
        with contextlib.suppress(OSError):
            home = os.stat(os.path.expanduser("~"))
            if (home.st_dev, home.st_ino) == (info.st_dev, info.st_ino):
                raise Stop(UNSAFE, "the working folder is the home folder")
        if is_remote(info):
            raise Stop(UNSAFE, "the working folder is not on a disk of this computer")
        return descriptor, info
    except BaseException:
        os.close(descriptor)
        raise


def open_parent(above, relative, made=None):
    """`(folder, name, missing)`: the open folder of a destination and its name there. The folders that are missing
    are named in `missing`, and `folder` is then None. With a list `made` they are made, and the list takes them."""
    *folders, name = relative.split(os.sep)
    descriptor = os.dup(above)
    try:
        for depth, part in enumerate(folders):
            try:
                below = os.open(part, folder_flags(), dir_fd=descriptor)
            except FileNotFoundError:
                if made is None:
                    os.close(descriptor)
                    descriptor = None
                    return None, name, [os.sep.join(folders[:end]) for end in range(depth + 1, len(folders) + 1)]
                # Never group-writable, whatever the mask of this process is.
                os.mkdir(part, 0o755, dir_fd=descriptor)
                made.append(os.sep.join(folders[:depth + 1]))
                os.fsync(descriptor)
                below = os.open(part, folder_flags(), dir_fd=descriptor)
            except OSError:
                raise Stop(UNSAFE, "a folder on the way is a link or cannot be opened", relative) from None
            os.close(descriptor)
            descriptor = below
            checked_folder(descriptor, relative)
        return descriptor, name, []
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        raise


def remove_folders(above, made):
    """Take away the folders that Parlor made, the deepest first. One that holds something stays."""
    for relative in reversed(made if isinstance(made, list) else []):
        with contextlib.suppress(OSError, Stop, AttributeError):
            folder, name, _ = open_parent(above, relative)
            if folder is not None:
                try:
                    os.rmdir(name, dir_fd=folder)
                    os.fsync(folder)
                finally:
                    os.close(folder)


def lock(descriptor):
    """Hold the working folder behind this descriptor until it is closed, so that one operation at a time reads and
    writes there. `Stop` with `busy` when another one holds it for too long."""
    try:
        import fcntl
    except ImportError:
        return  # A host without `fcntl`: no helper and no link runs there.
    end = time.monotonic() + LOCK_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= end:
                raise Stop(BUSY, "another command works in this folder") from None
            time.sleep(LOCK_STEP)
        except OSError:
            return  # This file system knows no lock. The check before each write still holds.


# The files.

def identity(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode, info.st_uid, info.st_nlink


def present(folder, name):
    try:
        return identity(os.stat(name, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        return None


def read_target(folder, name):
    """`(bytes, identity, mode)` of a destination in its open folder; `(None, None, None)` when there is none."""
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None, None, None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise Stop(UNSAFE, "the destination is a link, no regular file, a file with a second name, or of another account")
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(descriptor, "rb") as source:
        opened = os.fstat(source.fileno())
        raw = source.read(MAX_BYTES + 1)
    if identity(opened) != identity(info):
        raise Stop(STALE, "the destination changed while it was read")
    if len(raw) > MAX_BYTES:
        raise Stop(DAMAGED, "the destination is longer than 1 MiB")
    return raw, identity(info), stat.S_IMODE(info.st_mode)


def put_target(folder, name, data, seen, mode):
    """Give a destination these bytes while it is still the file `seen`; None: while there is no file of that name."""
    temporary = f".{name}.{secrets.token_hex(6)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=folder)
    try:
        with os.fdopen(descriptor, "wb") as target:
            if mode is not None:
                os.fchmod(target.fileno(), mode)
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        if seen is None:
            try:
                # A second name for the whole file. It fails when the name is taken, and replaces nothing.
                os.link(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
            except FileExistsError:
                raise Stop(STALE, "a file appeared at the destination") from None
        elif present(folder, name) != seen:
            raise Stop(STALE, "the destination changed since it was checked")
        else:
            os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=folder)
    os.fsync(folder)


def drop_target(folder, name, seen):
    if present(folder, name) != seen:
        raise Stop(STALE, "the destination changed since it was checked")
    os.unlink(name, dir_fd=folder)
    os.fsync(folder)


# What a destination is. `add(raw, proof)` gives `(the new bytes, the owned bytes, more for the journal)`, or None
# when the addition stands there already. `take(raw, target)` gives the bytes without the addition, or None when
# nothing of it is there. Both raise `Stop` and change nothing.

def check_text(raw):
    try:
        if b"\0" in raw:
            raise ValueError
        raw.decode("utf-8")
    except ValueError:
        raise Stop(DAMAGED, "the destination is no text in UTF-8") from None


class Whole:
    """A file that is Parlor's own as a whole. One that is there is the person's, also with the same text, unless a
    receipt says that Parlor made it."""

    kind = "file"

    def __init__(self, text):
        self.data = text.encode("utf-8")

    def add(self, raw, proof):
        if raw is None:
            return self.data, self.data, {}
        if raw == self.data and proved(proof, raw):
            return None
        raise Stop(CONFLICT, "the file exists, and no receipt says that Parlor made it as it is")

    def take(self, raw, target):
        if measure(raw) != owned(target):
            raise Stop(CONFLICT, "the file is not as Parlor made it")
        return b""


class Block:
    """A part between two marks at the end of a file that the person shares with other programs."""

    kind = "block"

    def __init__(self, text, begin, end):
        self.forms = [text.replace("\n", newline).encode("utf-8") for newline in ("\n", "\r\n")]
        self.marks = [begin.encode("utf-8"), end.encode("utf-8")]

    def place(self, raw):
        """`(start, bytes)` of the one whole block, or None when no mark stands in the file."""
        counts = [raw.count(mark) for mark in self.marks]
        if counts == [0, 0]:
            return None
        for form in self.forms:
            start = raw.find(form)
            if counts == [1, 1] and start >= 0 and (raw[:start] in (b"", BOM) or raw[start - 1:start] == b"\n"):
                return start, form
        raise Stop(CONFLICT, "the marks of Parlor stand there in part, more than once or with another text")

    def add(self, raw, proof):
        if raw is None:
            return self.forms[0], self.forms[0], {}
        check_text(raw)
        found = self.place(raw)
        if found is not None:
            if proved(proof, found[1]):
                return None
            raise Stop(CONFLICT, "the block stands there, and no receipt says that Parlor wrote it")
        body = raw[len(BOM):] if raw.startswith(BOM) else raw
        if body and not body.endswith(b"\n"):
            raise Stop(UNFINISHED, "the last line has no end: finish that line, and Parlor adds its block after it")
        form = self.forms[body.endswith(b"\r\n")]
        return raw + form, form, {}

    def take(self, raw, target):
        found = self.place(raw)
        if found is None:
            return None
        start, form = found
        if measure(form) != owned(target):
            raise Stop(CONFLICT, "the block is not the one that Parlor wrote")
        return raw[:start] + raw[start + len(form):]


# The journal.

def receipt(record):
    """The journal of this agent, or None when there is none or it has another form."""
    note = read_private(record.path(JOURNAL))
    if (note is None or note.get("format") != FORMAT or not isinstance(note.get("targets"), list)
            or not all(isinstance(target, dict) for target in note["targets"])):
        return None
    return note


def pending(record):
    """Whether a change of this agent is not checked yet: its journal is there and is no receipt."""
    path = record.path(JOURNAL)
    return os.path.lexists(path) and (receipt(record) or {}).get("state") != COMMITTED


def folder_note(record, info):
    return {"path": record.work, "device": info.st_dev, "inode": info.st_ino}


def generation(record):
    """Which link of the agent this is: a new link is a new file."""
    try:
        info = os.lstat(record.link)
    except (OSError, TypeError):
        raise Stop(UNSAFE, "the agent is not linked") from None
    return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}"


def others(record, linked=False):
    """The other agents of this account in the same working folder."""
    return [other for other in records() if other.id != record.id and other.work == record.work
            and (other.link is not None or not linked)]


def proofs(holders, folder):
    """`{path: target}` of what the receipts of these agents prove for this very folder, the first agent first."""
    found = {}
    for holder in holders:
        note = receipt(holder)
        if note is not None and note.get("state") == COMMITTED and note.get("folder") == folder:
            for target in note["targets"]:
                found.setdefault(target.get("path"), target)
    return found


def commit(path, note):
    """After the last write: the journal becomes the receipt."""
    targets = [{key: value for key, value in target.items() if key != "new"} for target in note["targets"]]
    put(path, {**note, "state": COMMITTED, "targets": targets})


def forget(path, before=None):
    """The journal says again what it said before; None: it goes."""
    if before is not None:
        put(path, before)
        return
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


# The operations.

def full(record, names):
    return tuple(os.path.join(record.work, name) for name in names)


def held(record, run):
    """Run one operation on the checked working folder of the agent while this process holds it."""
    try:
        if not isinstance(record, Record) or not is_private_folder(record.folder):
            raise Stop(UNSAFE, "the private folder of the agent is not known")
        above, info = open_work(record.work)
        try:
            lock(above)
            return run(above, info)
        finally:
            os.close(above)
    except Stop as stop:
        return Outcome(stop.word, (), full(record, [stop.path] if stop.path else []), stop.reason)
    except (OSError, ValueError):
        return Outcome(FAILED, reason="a file could not be read or written")


def preflight(above, relative, handler, proof, planned):
    """The write that this destination needs, or None when the addition stands there. Nothing is changed."""
    try:
        folder, name, missing = open_parent(above, relative)
        raw = seen = None
        if folder is not None:
            try:
                raw, seen, _ = read_target(folder, name)
            finally:
                os.close(folder)
        change = handler.add(raw, proof)
    except Stop as stop:
        stop.path = stop.path or relative
        raise
    if change is None:
        return None
    after, addition, more = change
    # A folder that an earlier destination makes is not made twice, and goes with that destination.
    missing = [folder for folder in missing if folder not in planned]
    planned.update(missing)
    entry = {"path": relative, "kind": handler.kind, "file": "created" if raw is None else "borrowed",
             **measure(addition), "before": None if raw is None else measure(raw), "result": measure(after),
             "made": missing, **more}
    return Step(relative, raw, seen, after, entry)


def write_step(above, step):
    """Write one destination, when it is still what the check saw."""
    made = []
    try:
        folder, name, _ = open_parent(above, step.path, made)
        try:
            if made != step.entry["made"]:
                raise Stop(STALE, "a folder appeared since the check")
            raw, seen, mode = read_target(folder, name)
            if raw != step.before or seen != step.seen:
                raise Stop(STALE, "the destination changed since it was checked")
            put_target(folder, name, step.after, seen, mode)
        finally:
            os.close(folder)
    except BaseException as error:
        remove_folders(above, made)
        if isinstance(error, Stop):
            error.path = error.path or step.path
        raise


def reverse_one(above, target, handler, strict):
    """Take one addition back; whether the destination changed. `strict` is for a journal that is no receipt: the
    whole file must be what the journal meant to write. `Stop`: nothing proves that the content is Parlor's own."""
    relative = target["path"]
    if handler is None or handler.kind != target["kind"]:
        raise Stop(CONFLICT, "the destination is not in the catalog")
    folder, name, _ = open_parent(above, relative)
    if folder is None:
        return False
    try:
        raw, seen, mode = read_target(folder, name)
        if raw is None or strict and measure(raw) == target["before"]:
            return False  # It was never written, or it is gone.
        if strict and measure(raw) != target["result"]:
            raise Stop(CONFLICT, "the destination changed after the write")
        after = handler.take(raw, target)
        if after is None:
            return False
        gone = after == b"" and target["before"] is None
        if gone:
            # Parlor made the file, and it holds the addition only. A file that was empty before stays, empty.
            drop_target(folder, name, seen)
        else:
            put_target(folder, name, after, seen, mode)
    finally:
        os.close(folder)
    if gone:
        remove_folders(above, target.get("made"))
    return True


def take_back(above, targets, handlers, strict):
    """Reverse these targets, the last first. `(changed, unresolved, failed)`, each a list of paths: `failed` are the
    ones that a later run can try again."""
    changed, unresolved, failed = [], [], []
    for target in reversed(targets):
        relative = str(target.get("path"))
        try:
            if reverse_one(above, target, handlers.get(relative), strict):
                changed.append(relative)
        except (Stop, KeyError, TypeError, ValueError) as error:
            (failed if getattr(error, "word", None) in (STALE, BUSY) else unresolved).append(relative)
        except OSError:
            failed.append(relative)
    return changed, unresolved, failed


def add(record, version, plans, fresh):
    """Write the additions `plans`, `(path below the working folder, handler)` each, for the agent of `record`.
    `fresh()` says under the lock whether the preview that the person answered still holds."""
    def run(above, info):
        path, before = record.path(JOURNAL), receipt(record)
        if pending(record):
            raise Stop(WAITS, "an earlier change is not checked yet")
        link = generation(record)
        if not fresh():
            raise Stop(STALE, "the preview is not of this state of the folder")
        folder = folder_note(record, info)
        proven = proofs([record, *others(record)], folder)
        steps, kept, planned = [], [], set()
        for relative, handler in plans:
            step = preflight(above, relative, handler, proven.get(relative), planned)
            if step is not None:
                steps.append(step)
            elif relative in proven:
                kept.append(dict(proven[relative]))
        note = {"format": FORMAT, "state": COMMITTED, "link": link, "folder": folder, "program": record.program,
                "version": version, "targets": kept}
        if not steps:
            if kept and (before is None or before["targets"] != kept):
                put(path, note)
            return Outcome(THERE)
        note.update(state=PENDING, targets=kept + [{**step.entry, "new": True} for step in steps])
        put(path, note)
        begun = []
        try:
            for step in steps:
                begun.append(step.path)
                write_step(above, step)
            commit(path, note)
        except Exception as error:
            if isinstance(error, Stop):
                begun.pop()  # A refusal comes before the write, so that destination is as the person has it.
            new = [target for target in note["targets"] if target.get("new") and target["path"] in begun]
            _, unresolved, failed = take_back(above, new, dict(plans), True)
            stop = error if isinstance(error, Stop) else Stop(FAILED, "a file could not be written")
            left = unresolved + failed
            if not left:
                with contextlib.suppress(OSError):
                    forget(path, before)
            if left or pending(record):
                return Outcome(WAITS, (), full(record, left), stop.reason)
            return Outcome(stop.word, (), full(record, [stop.path] if stop.path else []), stop.reason)
        return Outcome(ADDED, full(record, [step.path for step in steps]))

    return held(record, run)


def remove(record, plans):
    """Take back what the receipt of this agent proves. What another linked agent of the folder holds too stays."""
    def run(above, info):
        path, note = record.path(JOURNAL), receipt(record)
        if pending(record):
            raise Stop(WAITS, "an earlier change is not checked yet")
        if note is None:
            return Outcome(NOTHING)
        folder = folder_note(record, info)
        if note.get("folder") != folder:
            raise Stop(CONFLICT, "the working folder is not the folder of the receipt")
        shared = proofs(others(record, linked=True), folder)
        mine = [target for target in note["targets"]
                if shared.get(target.get("path"), {}).get("digest") != target.get("digest")]
        changed, unresolved, failed = take_back(above, mine, dict(plans), False)
        if failed:
            put(path, {**note, "targets": [target for target in mine if target.get("path") in failed]})
            return Outcome(FAILED, full(record, changed), full(record, unresolved + failed),
                           "a destination could not be read or written")
        forget(path)
        return Outcome(REMOVED if changed else NOTHING, full(record, changed), full(record, unresolved))

    return held(record, run)


def cleanup(record, plans):
    """End a pending journal, when the person asks for it: take back the writes that are proven unchanged, name the
    others, and keep the part that was a receipt before."""
    def run(above, info):
        path, note = record.path(JOURNAL), receipt(record)
        if not pending(record):
            return Outcome(NOTHING)
        if note is None:
            # A journal that cannot be read proves nothing, so nothing in the project is touched.
            forget(path)
            return Outcome(NOTHING, reason="the journal could not be read, so no file was changed")
        new = [target for target in note["targets"] if target.get("new")]
        kept = [target for target in note["targets"] if not target.get("new")]
        if note.get("folder") != folder_note(record, info):
            changed, unresolved, failed = [], [str(target.get("path")) for target in new], []
        else:
            changed, unresolved, failed = take_back(above, new, dict(plans), True)
        if failed:
            return Outcome(WAITS, full(record, changed), full(record, unresolved + failed),
                           "a destination could not be read or written")
        forget(path, {**note, "state": COMMITTED, "targets": kept} if kept else None)
        return Outcome(REMOVED if changed else NOTHING, full(record, changed), full(record, unresolved))

    return held(record, run)
