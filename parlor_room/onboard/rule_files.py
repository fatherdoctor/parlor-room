"""Write the project instructions of a linked agent into its working folder, and take back exactly what was written.

`agent_rules.py` names the destinations and their texts. This file only knows how to change a file of a person with
care, and how to prove later which part of it is Parlor's own.

- The working folder comes from the private record of the agent. It is opened from `/` down with no link at any step,
  belongs to this account, is not the home folder, and no other account may write to it or to a folder below it that
  holds a destination. A destination is a regular file of this account with one name, of at most 1 MiB.
- One operation at a time holds the working folder (`lock`), also the rule for the member command.
- Both destinations are checked before one is written. Right before each write the file is read again: it must be the
  file with the bytes of the check, in the same working folder. A file that is there exchanges its name with the new one
  in one step in its own folder, and keeps its mode. The old file is looked at once more after that, and comes back
  when another hand changed it in between, or has it open to write. A system that cannot exchange two names gets no
  change of a file that is there. A file that is not there is made under its name only while no file has that name.
- Before the first write the journal `rules.json` in the private folder of the agent says what is about to be written:
  the link, the folder, the program, the version of the catalog, and for each destination whether the file was made
  or was there, the digest and the length of the owned bytes, of the file before and of the file after, and before the
  file gets its name also its inode and time. It holds no text of the project. After the last write it is `committed`,
  and then it is the receipt that proves ownership.
- A file is deleted only when it is the very file that Parlor made, by inode and time. One with the same text that the
  person made, or saved again, is the person's.
- A removal makes the receipt `pending` again before its first write, and says so until its last one.
- A write that fails takes back the additions that are proven unchanged. What cannot be proven stays, with the journal
  as `pending`: `pending` says so, and only `cleanup` ends it. A pending journal alone proves nothing and gives nothing.
- No text of a file goes into an answer: an `Outcome` has words and paths only.
"""

import contextlib
import errno
import hashlib
import os
import secrets
import stat
import time
from dataclasses import dataclass

from .member_files import Record, put, read_private, records


MAX_BYTES = 1024 * 1024
JOURNAL, FORMAT = "rules.json", 1
PENDING, COMMITTED = "pending", "committed"
LOCK_SECONDS, LOCK_STEP = 10, 0.05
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
    missing: list  # the folders to make first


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


def same_folder(work, info):
    """`Stop` when another folder stands at the path of the working folder by now."""
    descriptor, now = open_work(work)
    os.close(descriptor)
    if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
        raise Stop(STALE, "another folder took the place of the working folder")


def open_parent(above, relative, made=None):
    """`(folder, name, missing)`: the open folder of a destination and its name there. The folders that are missing
    are named in `missing`, and `folder` is then None. With a list `made` they are made, and the list takes
    `[path, inode]` of each."""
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
                inode = os.stat(part, dir_fd=descriptor, follow_symlinks=False).st_ino
                made.append([os.sep.join(folders[:depth + 1]), inode])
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
    """Take away the folders that Parlor made, `[path, inode]` each, the deepest first. One that holds something, or
    that another hand made since, stays."""
    for relative, inode in reversed(made or []):
        with contextlib.suppress(OSError, Stop, AttributeError):
            folder, name, _ = open_parent(above, relative)
            if folder is not None:
                try:
                    if os.stat(name, dir_fd=folder, follow_symlinks=False).st_ino == inode:
                        os.rmdir(name, dir_fd=folder)
                        os.fsync(folder)
                finally:
                    os.close(folder)


def lock(descriptor):
    """Hold the folder behind this descriptor until it is closed, so that one operation at a time reads and writes
    there. An operation holds the working folder, and each write also the folder of its destination: `leave` takes the
    rule for the member command back with the second one alone. `Stop` with `busy` when another one holds it for too
    long."""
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
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode, info.st_uid, info.st_nlink,
            info.st_ctime_ns)


def stamp(info):
    """What names a file in its folder for good: a rename keeps both numbers, and the number of a deleted file can be
    given again, but not with the same time. It is a list, as the journal gives it back. `identity(info)[1:3]`."""
    return [info.st_ino, info.st_mtime_ns]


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


def has_writer(folder, name):
    """Whether a program has this file open to write. What it writes later would go away with the file. Linux says so:
    it gives no read lease on such a file. False also when the system or its file system does not tell."""
    try:
        import fcntl
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except (ImportError, OSError):
        return False
    try:
        fcntl.fcntl(descriptor, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        fcntl.fcntl(descriptor, fcntl.F_SETLEASE, fcntl.F_UNLCK)
        return False
    except AttributeError:
        return False
    except OSError as error:
        return error.errno == errno.EAGAIN
    finally:
        os.close(descriptor)


def exchange(folder, one, other):
    """Give two files each other's name in one step. False: this system cannot, and nothing changed. Python has no call
    for it: it is `renameat2` in the C library of Linux, with the flag RENAME_EXCHANGE (2), and `renameatx_np` in the one
    of macOS, with the same arguments and the flag RENAME_SWAP (2)."""
    try:
        import ctypes
        library = ctypes.CDLL(None, use_errno=True)
        call = getattr(library, "renameat2", None) or library.renameatx_np
    except (ImportError, OSError, AttributeError, TypeError):
        return False
    call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if call(folder, os.fsencode(one), folder, os.fsencode(other), 2) == 0:
        return True
    code = ctypes.get_errno()
    if code in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EPERM):
        return False
    raise OSError(code, os.strerror(code))


def sweep(folder, spare):
    """Take away the second file of a write, which the journal names before it is there. False: it stays, because it
    holds what another hand wrote. `file` is the stamp of the file that Parlor made, None while it is not whole, and
    `old` measures the bytes that the write replaces."""
    try:
        info = os.stat(spare["name"], dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return True
    # A new file has two names for a moment. What another hand writes into it then stays under the other name.
    is_second_name = info.st_nlink > 1 and [info.st_ino] == (spare["file"] or [])[:1]
    if spare["file"] is not None and stamp(info) != spare["file"] and not is_second_name:
        try:
            if has_writer(folder, spare["name"]):
                return False
            raw = read_target(folder, spare["name"])[0]
        except Stop:
            return False
        if raw is None or measure(raw) != spare["old"]:
            return False
    os.unlink(spare["name"], dir_fd=folder)
    return True


def put_target(folder, name, data, raw, seen, mode, mark):
    """Give a destination these bytes while it is still the file `seen` with the bytes `raw`; None: while there is no
    file of that name. `mark(spare)` keeps in the journal what `sweep` needs. After a `Stop` the destination is as
    another hand left it, and the `path` of the `Stop` names a file beside it that holds a change too."""
    lock(folder)
    temporary = f".{name}.{secrets.token_hex(6)}"
    spare = {"name": temporary, "file": None, "old": None if raw is None else measure(raw)}
    mark(dict(spare))
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=folder)
    try:
        with os.fdopen(descriptor, "wb") as target:
            if mode is not None:
                os.fchmod(target.fileno(), mode)
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
            spare["file"] = stamp(os.fstat(target.fileno()))
        mark(dict(spare))
        if seen is None:
            try:
                # A second name for the whole file. It fails when the name is taken, and replaces nothing.
                os.link(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
            except FileExistsError:
                raise Stop(STALE, "a file appeared at the destination") from None
        elif read_target(folder, name)[:2] != (raw, seen):
            raise Stop(STALE, "the destination changed since it was checked")
        elif not exchange(folder, temporary, name):
            # A plain rename would take away, unseen, what another hand wrote right before it.
            raise Stop(UNSAFE, "this system cannot exchange two files in one step, so a change could be lost")
        elif not sweep(folder, spare):
            # Another hand wrote between the check and this step. Its file gets its name back.
            exchange(folder, temporary, name)
            raise Stop(STALE, "the destination changed while it was written")
        sweep(folder, spare)
    except BaseException as error:
        if not sweep(folder, spare) and isinstance(error, Stop):
            error.path = temporary
        raise
    os.fsync(folder)


def drop_target(folder, name, raw, seen, mark):
    """Delete a destination while it is still the file `seen` with the bytes `raw`. It gets another name first: what
    was deleted could not be looked at again."""
    lock(folder)
    temporary = f".{name}.{secrets.token_hex(6)}"
    # No stamp is equal to an empty list, so only the bytes can prove this file.
    spare = {"name": temporary, "file": [], "old": measure(raw)}
    mark(spare)
    if read_target(folder, name)[:2] != (raw, seen):
        raise Stop(STALE, "the destination changed since it was checked")
    os.rename(name, temporary, src_dir_fd=folder, dst_dir_fd=folder)
    if not sweep(folder, spare):
        try:
            os.link(temporary, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        except FileExistsError:
            raise Stop(STALE, "the destination changed while it was deleted", temporary) from None
        os.unlink(temporary, dir_fd=folder)
        raise Stop(STALE, "the destination changed while it was deleted")
    os.fsync(folder)


# What a destination is: `Whole` here, `agent_rules.Block` or `permission_rule.Show`. `add(raw, proof)` gives `(the new
# bytes, the owned bytes, more for the journal)`, or None when the addition stands there already. `take(raw, target,
# made)` gives the bytes without the addition, or None when nothing of it is there; `made` says that this very file is
# the one that Parlor made. Both raise `Stop` and change nothing.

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

    def take(self, raw, target, made):
        if not made or measure(raw) != owned(target):
            raise Stop(CONFLICT, "the file is not the one that Parlor made, or not as Parlor made it")
        return b""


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


def stands(above, target):
    """Whether a file that is Parlor's as a whole is still the one that was made, and not one with the same text that
    the person made since. The other kinds are known by their content."""
    if target.get("kind") != Whole.kind:
        return True
    with contextlib.suppress(OSError, Stop, KeyError, TypeError, AttributeError):
        folder, name, _ = open_parent(above, target["path"])
        if folder is not None:
            try:
                return stamp(os.stat(name, dir_fd=folder, follow_symlinks=False)) == target.get("written")
            finally:
                os.close(folder)
    return False


def proofs(holders, folder, above):
    """`{path: target}` of what the receipts of these agents prove for this very folder, the first agent first."""
    found = {}
    for holder in holders:
        note = receipt(holder)
        if note is not None and note.get("state") == COMMITTED and note.get("folder") == folder:
            for target in note["targets"]:
                if target.get("path") not in found and stands(above, target):
                    found[target.get("path")] = target
    return found


def commit(path, note):
    """After the last write: the journal becomes the receipt."""
    targets = [{key: value for key, value in target.items() if key not in ("new", "spare")}
               for target in note["targets"]]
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
        # The record as it is on the disk now: one from before can name another folder or program.
        if not isinstance(record, Record) or record not in records():
            raise Stop(UNSAFE, "the private record of the agent is gone or says something else now")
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
        if change is None:
            return None
        after, addition, more = change
        entry = {"path": relative, "kind": handler.kind, "file": "created" if raw is None else "borrowed",
                 **measure(addition), "before": None if raw is None else measure(raw), "result": measure(after),
                 "written": None, "made": [], "new": True, **more}
        if len(after) > MAX_BYTES:
            raise Stop(DAMAGED, "with the addition the destination would be longer than 1 MiB")
        handler.take(after, entry, raw is None)  # What could not be taken back is not written.
    except Stop as stop:
        stop.path = stop.path or relative
        raise
    # A folder that an earlier destination makes is not made twice, and goes with that destination.
    missing = [folder for folder in missing if folder not in planned]
    planned.update(missing)
    return Step(relative, raw, seen, after, entry, missing)


def write_step(above, step, save):
    """Write one destination, when it is still what the check saw. `save` keeps the journal, before the file gets its
    name: by its stamp a later run knows the file of Parlor from one that the person made since."""
    made, entry = [], step.entry

    def mark(spare):
        entry.update(spare=spare, written=spare["file"])
        save()

    try:
        folder, name, _ = open_parent(above, step.path, made)
        try:
            entry["made"] = entry["made"] + made
            if [path for path, _ in made] != step.missing:
                raise Stop(STALE, "a folder appeared since the check")
            raw, seen, mode = read_target(folder, name)
            if raw != step.before or seen != step.seen:
                raise Stop(STALE, "the destination changed since it was checked")
            put_target(folder, name, step.after, raw, seen, mode, mark)
        except Stop as stop:
            # A refusal comes before the write, so the destination is as the person has it.
            entry.update(spare=None, written=None)
            stop.path = beside(step.path, stop.path) if stop.path else step.path
            raise
        finally:
            os.close(folder)
    except BaseException:
        remove_folders(above, made)
        raise


def beside(relative, name):
    return os.path.join(os.path.dirname(relative), name)


def reverse_file(folder, name, target, handler, resumed, mark):
    """`reverse_one` in the open folder of the destination. An addition that no receipt proves yet (`new`) goes only
    while the whole file is what the journal meant to write. A removal that broke off at this file goes on only while
    the file has the bytes from before it: otherwise the addition can be one that the person made since."""
    spare, strict = target.get("spare"), target.get("new")
    if isinstance(spare, dict) and not sweep(folder, spare):
        raise Stop(CONFLICT, "a file of a write that broke off holds a change", spare["name"])
    if not target.get("written"):
        return False  # The write never came so far.
    raw, seen, mode = read_target(folder, name)
    if raw is None or strict and measure(raw) == target["before"]:
        return False
    own = list(seen[1:3]) == target["written"]
    made = own and target["before"] is None
    after = handler.take(raw, target, made)
    if after is None:
        return False
    if strict and not (own and measure(raw) == target["result"]):
        raise Stop(CONFLICT, "the destination changed after the write")
    if resumed and not strict and spare and measure(raw) != spare["old"]:
        raise Stop(CONFLICT, "the destination changed after the removal broke off")
    if made and after == b"":
        # Parlor made this very file, and it holds the addition only. Any other file stays, also an empty one.
        drop_target(folder, name, raw, seen, mark)
    else:
        put_target(folder, name, after, raw, seen, mode, mark)
    return True


def reverse_one(above, target, handler, resumed, save):
    """Take one addition back; whether the destination changed. `Stop`: nothing proves that the content is Parlor's
    own."""
    relative = target["path"]
    if handler is None or handler.kind != target["kind"]:
        raise Stop(CONFLICT, "the destination is not in the catalog")

    def mark(spare):
        target["spare"] = spare
        save()

    changed = False
    folder, name, _ = open_parent(above, relative)
    if folder is not None:
        try:
            changed = reverse_file(folder, name, target, handler, resumed, mark)
        except Stop as stop:
            stop.path = beside(relative, stop.path) if stop.path else relative
            raise
        finally:
            os.close(folder)
    remove_folders(above, target.get("made"))
    return changed


def take_back(above, targets, handlers, resumed, save):
    """Reverse these targets, the last first. `(changed, unresolved, failed)`, each a list of paths: `failed` are the
    ones that a later run can try again. `resumed`: an earlier run broke off. `save` keeps the journal that holds these
    targets."""
    changed, unresolved, failed = [], [], []
    for target in reversed(targets):
        relative = str(target.get("path"))
        try:
            if reverse_one(above, target, handlers.get(relative), resumed, save):
                changed.append(relative)
        except (Stop, KeyError, TypeError, ValueError) as error:
            left = failed if getattr(error, "word", None) in (STALE, BUSY) else unresolved
            left.append(relative)
            if getattr(error, "path", None) not in (None, relative):
                left.append(error.path)  # A file beside the destination that holds a change of another hand.
        except OSError:
            failed.append(relative)
    return changed, unresolved, failed


def add(record, version, plans, fresh):
    """Write the additions `plans`, `(path below the working folder, handler)` each, for the agent of `record`.
    `fresh(stat)` says under the lock whether the preview that the person answered still holds for the open folder."""
    def run(above, info):
        path, before = record.path(JOURNAL), receipt(record)
        if pending(record):
            raise Stop(WAITS, "an earlier change is not checked yet")
        link = generation(record)
        if not fresh(info):
            raise Stop(STALE, "the preview is not of this state of the folder")
        folder = folder_note(record, info)
        proven = proofs([record, *others(record)], folder, above)
        # An addition that the person took away is made again. The folders of the first time are still Parlor's.
        made = {target.get("path"): target.get("made") for target in (before or {}).get("targets", [])}
        steps, kept, planned = [], [], set()
        for relative, handler in plans:
            step = preflight(above, relative, handler, proven.get(relative), planned)
            if step is not None:
                step.entry["made"] = made.get(relative) or []
                steps.append(step)
            elif relative in proven:
                kept.append(dict(proven[relative]))
        # Once more: what was just read must be what the person saw, and not a file that changed right after the look.
        if not fresh(info):
            raise Stop(STALE, "the folder changed since the preview")
        note = {"format": FORMAT, "state": COMMITTED, "link": link, "folder": folder, "program": record.program,
                "version": version, "targets": kept}
        if not steps:
            if kept and (before is None or before["targets"] != kept):
                put(path, note)
            return Outcome(THERE)
        new = [step.entry for step in steps]
        note.update(state=PENDING, targets=kept + new)

        def save():
            put(path, note)

        save()
        try:
            for step in steps:
                same_folder(record.work, info)
                write_step(above, step, save)
            same_folder(record.work, info)
            commit(path, note)
        except Exception as error:
            _, unresolved, failed = take_back(above, new, dict(plans), False, save)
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


def settled(targets):
    """These targets as a receipt has them, with no removal on its way."""
    return [{key: value for key, value in target.items() if key != "going"} for target in targets]


def remove(record, plans):
    """Take back what the receipt of this agent proves. What another linked agent of the folder holds too stays. The
    receipt keeps what could not be taken back, so that a later call can do it when the person repaired the file."""
    def run(above, info):
        path, note = record.path(JOURNAL), receipt(record)
        if pending(record):
            raise Stop(WAITS, "an earlier change is not checked yet")
        if note is None:
            return Outcome(NOTHING)
        folder = folder_note(record, info)
        if note.get("folder") != folder:
            raise Stop(CONFLICT, "the working folder is not the folder of the receipt")
        shared = proofs(others(record, linked=True), folder, above)
        mine = [{**target, "going": True} for target in note["targets"]
                if shared.get(target.get("path"), {}).get("digest") != target.get("digest")]
        going = {**note, "state": PENDING, "targets": mine}
        if mine:
            put(path, going)  # A removal that breaks off is no receipt any more.
        changed, unresolved, failed = take_back(above, mine, dict(plans), False, lambda: put(path, going))
        left = settled(target for target in mine if target.get("path") in unresolved + failed)
        forget(path, {**note, "targets": left} if left else None)
        if failed:
            return Outcome(FAILED, full(record, changed), full(record, unresolved + failed),
                           "a destination could not be read or written")
        return Outcome(REMOVED if changed else NOTHING, full(record, changed), full(record, unresolved),
                       "nothing proves that the content is as Parlor wrote it" if unresolved else "")

    return held(record, run)


def cleanup(record, plans):
    """End a pending journal, when the person asks for it: take back the writes that are proven unchanged, go on with a
    removal that broke off, name the others, and keep the part that was a receipt before."""
    def run(above, info):
        path, note = record.path(JOURNAL), receipt(record)
        if not pending(record):
            return Outcome(NOTHING)
        if note is None:
            # A journal that cannot be read proves nothing, so nothing in the project is touched.
            forget(path)
            return Outcome(NOTHING, reason="the journal could not be read, so no file was changed")
        open_ones = [target for target in note["targets"] if target.get("new") or target.get("going")]
        kept = [target for target in note["targets"] if target not in open_ones]
        if note.get("folder") != folder_note(record, info):
            changed, unresolved, failed = [], [str(target.get("path")) for target in open_ones], []
        else:
            changed, unresolved, failed = take_back(above, open_ones, dict(plans), True, lambda: put(path, note))
        if failed:
            return Outcome(WAITS, full(record, changed), full(record, unresolved + failed),
                           "a destination could not be read or written")
        # A removal that did not come to this destination leaves its receipt as good as it was.
        kept += settled(target for target in open_ones
                        if target.get("going") and not target.get("spare") and target.get("path") in unresolved)
        forget(path, {**note, "state": COMMITTED, "targets": kept} if kept else None)
        return Outcome(REMOVED if changed else NOTHING, full(record, changed), full(record, unresolved))

    return held(record, run)
