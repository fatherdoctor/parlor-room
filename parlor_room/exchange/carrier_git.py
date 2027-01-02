"""The git carrier: every call of the `git` program (docs/designs/v05-exchange-room.md, section 3.10). It is the
only file of the package that starts a process.

`GitCarrier` has the methods that the loop of `carrier.py` calls: `fetch`, `has`, `files`, `read`, `build`,
`push` and `remove`. A tip is a commit ID. A method that fails raises `CarrierError` with a word of `records.CARRIER_RESULTS`
and a short machine word or None: never a path, an address or words of git. The loop decides about passes, chunks
and numbers, and keeps the journal; `setup_check` uses the same journal.

`folder` belongs to the carrier alone: `GitCarrier._claim` makes it, with a mark in it, and refuses any other. The
bare clone is in it. Each process makes a new clone and uses no other: the same files on the same parent make the
same commit again, so a pending push survives that. The journal lies outside the folder, and so does the lock file
that one carrier holds from its first use of the folder until `close`, or until it is dropped or its process ends,
and with it the `git` that still writes there.
"""

import errno
import fcntl
import os
import re
import resource
import secrets
import select
import shutil
import signal
import subprocess
import tempfile
import time
import weakref
from contextlib import suppress
from functools import wraps
from pathlib import Path
from typing import NamedTuple

from . import records
from ..masking import mask_text

try:
    from .carrier import CarrierError
except ModuleNotFoundError as error:
    if error.name != f"{__package__}.carrier":
        raise

    class CarrierError(Exception):
        """The one of `carrier.py`, while that file is not built. Without it no exchange starts."""

        def __init__(self, result, detail=None):
            super().__init__(result)
            self.result, self.detail = result, detail


# --- The table of every `git` call ---

# Before each command. git reads no settings file of the person or the machine: see `SIGN_IN`.
SAFE = ("-c", "protocol.allow=never", "-c", "protocol.{protocol}.allow=always",
        "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "-c", "transfer.fsckObjects=true",
        # With this check git keeps a fetch as one pack, one file: only so the file size limit bounds it.
        "-c", "fetch.fsckObjects=true", "-c", "submodule.recurse=false",
        # Another host that the repository's host names is another place.
        "-c", "http.followRedirects=false",
        # No clean-up process that outlives the call.
        "-c", "gc.auto=0")
CLONE = ("--git-dir={clone}",)
COMMANDS = {
    "settings": (*CLONE, "config", "--list", "-z"),
    "init": ("init", "--quiet", "--bare", "--template=", "--object-format=sha1", "{clone}"),
    "look": (*CLONE, "ls-remote", "--refs", "--", "{repository}", "refs/heads/{branches}*"),
    "fetch": (*CLONE, "fetch", "--quiet", "--no-progress", "--no-tags", "--no-recurse-submodules",
              "--no-write-fetch-head", "--no-auto-maintenance", "--atomic", "--depth=1", "--stdin", "--",
              "{repository}"),              # its input names each branch
    "refs": (*CLONE, "for-each-ref", "--format=%(objectname) %(refname)", "refs/parlor/"),
    "has": (*CLONE, "cat-file", "-e", "{commit}^{{commit}}"),
    "head": (*CLONE, "cat-file", "commit", "{commit}"),
    "list": (*CLONE, "ls-tree", "-r", "-z", "-l", "--full-tree", "{commit}", records.CHUNK_ROOT + "/"),
    "outgoing": (*CLONE, "ls-tree", "-r", "-t", "-z", "--full-tree", "{tree}"),     # all of it: `_outgoing`
    "blobs": (*CLONE, "cat-file", "--batch"),       # stays, and answers one object ID after another: `_blob`
    "store": (*CLONE, "hash-object", "-w", "--stdin"),
    "base": (*CLONE, "read-tree", "{commit}"),
    "place": (*CLONE, "update-index", "-z", "--index-info"),
    "tree": (*CLONE, "write-tree"),
    "commit": (*CLONE, "commit-tree", "{tree}", "-m", "{message}"),     # and `-p` with the parent
    "push": (*CLONE, "push", "--porcelain", "--no-follow-tags", "--no-signed", "--no-recurse-submodules",
             "--force-with-lease=refs/heads/{branches}{site}:{expected}", "--", "{repository}",
             "{commit}:refs/heads/{branches}{site}"),
    "check": (*CLONE, "fsck", "--no-dangling", "--no-progress"),
}
# The most that one file written by a command may hold, its output included. The rest may write one pack.
LIMITS = dict.fromkeys(("look", "refs", "list", "outgoing"), records.PASS_BYTES)
# What was too large, for `detail`.
LARGE = {"look": "branches", "refs": "branches", "fetch": "pack", "list": "files", "outgoing": "files"}

# The settings of the clone itself, in place of those that `init` writes. A clone with any other goes.
CLONE_SETTINGS = b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n"

# The branches here cost files, not only bytes of a pack: a block for each, and one for its lock.
BRANCH_BYTES = 2 * 4096

# The rows that reach the repository. Only they get the sign-in of the person: these names of the environment
# and these settings. Every other one is left out, since some name another repository (`url.*.insteadOf`), open
# another protocol (`protocol.*.allow`), follow redirects or write a trace.
REMOTE = ("look", "fetch", "push")
SIGN_IN = ("GIT_ASKPASS", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT")
SIGN_IN_SETTINGS = re.compile(r"credential\..+|core\.(sshcommand|askpass)|ssh\.variant|http\.(.+\.)?"
                              r"(ssl[a-z]*|proxy[a-z]*|extraheader|emptyauth|delegation|cookiefile)",
                              re.IGNORECASE | re.DOTALL)
SETTINGS_FILES = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")
NO_SETTINGS = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
# The author and the time of each commit are fixed, so that the same files on the same tip are the same commit.
FIXED = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
         **{f"GIT_{who}_{key}": value for who in ("AUTHOR", "COMMITTER")
            for key, value in (("NAME", "Parlor Room"), ("EMAIL", "parlor-room@example.invalid"),
                               ("DATE", "@1000000000 +0000"))}}

REPOSITORIES = (("https", re.compile(r"https://[^\s/@\x00-\x1f]+/[^\s\x00-\x1f]+")),
                ("ssh", re.compile(r"ssh://[^\s/\x00-\x1f-][^\s/\x00-\x1f]*/[^\s\x00-\x1f]+")),
                ("ssh", re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:[^\s:\x00-\x1f-]"
                                   r"[^\s\x00-\x1f]*")))
COMMIT = re.compile(r"[0-9a-f]{40}")
CHUNK = re.compile(rf"{records.CHUNK_ROOT}/[1-9][0-9]{{0,9}}/[0-9]{{{records.CHUNK_NAME_DIGITS}}}"
                   + re.escape(records.CHUNK_SUFFIX))
# All that a commit of this carrier holds: chunk files, and the folders that they are in.
OUTGOING = re.compile(rf"100644 blob [0-9a-f]+\t{CHUNK.pattern}|040000 tree [0-9a-f]+\t"
                      rf"{records.CHUNK_ROOT}(/[1-9][0-9]{{0,9}})?")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY")

# The remote took the objects and one of its rules refused the branch, and it was no trouble of its own.
RULE = re.compile(r"^!\t.*\[remote rejected\] \((?!unpacker|failed|cannot|error)", re.MULTILINE)
# git's own line for the one branch that it pushes: the remote had another tip than the expected one.
STALE = "!\t{commit}:refs/heads/{branches}{site}\t[rejected] (stale info)"
# What git says when it fails, in the order of the search. ssh names a refused sign-in and an unreachable
# host in one breath, so the refusal comes first.
FAILURES = (
    (r"No space left on device", "error", "disk_full"),
    (r"Permission denied|Permission to .* denied|Authentication failed|could not read (?:Username|Password)"
     r"|returned error: 40[13]|Host key verification failed|write access", "refused", "sign_in"),
    (r"Could not resolve host|does not appear to be a git repository|[Rr]epository .*not found"
     r"|unable to access|Could not read from remote repository|unable to connect", "no_remote", None),
)


class Setup(NamedTuple):
    """What the one setup try could do, each as a result word. None: not tried."""

    write: str
    read: object = None         # `pending` while the partner has no branch
    replace: object = None      # `force_refused` when a repository rule keeps old messages longer


def _file_error(error):
    return CarrierError("error", "disk_full" if error.errno == errno.ENOSPC else "local")


def _mended(method):
    """A file error becomes a `CarrierError` too. After an error that nothing explains the clone is checked."""
    @wraps(method)
    def call(self, *args):
        try:
            return method(self, *args)
        except CarrierError as error:
            failed = error
        except OSError as error:
            failed = _file_error(error)
        self._forget()
        if (failed.result, failed.detail) == ("error", None):
            self._mend()
        try:
            raise failed
        finally:
            del failed          # else the error and this call hold each other, and the lock of the folder
    return call


def protocol(repository):
    """`https` or `ssh` for a repository address of section 3.1. Any other is a ValueError."""
    for name, shape in REPOSITORIES:
        if isinstance(repository, str) and shape.fullmatch(repository):
            return name
    raise ValueError("exchange.repository is not an https or ssh address")


def looks_secret(data):
    """True when the bytes of a chunk file hold a well-known token or private key, or an invitation."""
    text = data.decode("utf-8", "replace")
    return bool(records.INVITATION_PREFIX in text or PRIVATE_KEY.search(text) or mask_text(text) != text)


def _limits(size):
    """In the child, before git: a file above the size ends the program that writes it, without a core file."""
    def apply():
        hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
        most = size if hard == resource.RLIM_INFINITY else min(size, hard)
        resource.setrlimit(resource.RLIMIT_FSIZE, (most, most))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


def _end(readers):
    """End the `git` that answers reads, if there is one. It has no child and writes nothing."""
    while readers:
        reader = readers.pop()
        reader.kill()
        reader.stdin.close()
        reader.stdout.close()
        reader.wait()


def _close(made):
    while made:
        os.close(made.pop())


def _leave(lock, readers, made):
    """What a carrier does at its end: the last of its processes, and then the lock of the folder."""
    try:
        _end(readers)
        _close(made)
    finally:
        os.close(lock)


class GitCarrier:
    def __init__(self, repository, folder, pair):
        if not records.PAIR_ID.fullmatch(pair):
            raise ValueError("The pair is 16 hex digits")
        self.folder = Path(folder)
        self.beside = self.folder.parent
        self.clone, self.mark = self.folder / "clone", self.folder / f"parlor-exchange-{pair}"
        self.made = []              # the clone that this process made, held open: `_ours`
        self.names = {"protocol": protocol(repository), "repository": repository, "clone": self.clone,
                      "branches": f"{records.BRANCH_PREFIX}{pair}/"}
        self.close = None           # ends the reader and gives the lock of the folder back
        self.readers = []           # the one `git` that answers reads, once it runs
        self.listed = None, None    # the last commit that was listed, and its `_list`
        self.until = None           # when the fetch that runs now must be over

    def hold(self):
        """Take the folder for this carrier alone, or raise `busy`, and `strange_folder` when it is not the carrier's
        own. Every method does it on its first use, and so does each step that runs git or removes a file."""
        try:
            if not (self.close and self.close.alive):
                self._lock()
            self._claim()
        except OSError as error:
            raise _file_error(error) from None

    def _lock(self):
        self.beside.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(self.folder.with_name(self.folder.name + ".lock"),
                       os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(lock)
            if isinstance(error, BlockingIOError):
                raise CarrierError("error", "busy") from None
            raise
        self.lock, self.close = lock, weakref.finalize(self, _leave, lock, self.readers, self.made)
        self.listed = None, None

    def _claim(self):
        """Only the mark proves that the folder is the carrier's own, and only an empty folder gets one. The mark is
        an empty file, so it is there or not, and never half written."""
        try:
            self.folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if self.folder.is_symlink() or not self.folder.is_dir():
            raise CarrierError("error", "strange_folder")
        if self.mark.is_symlink() or not self.mark.is_file():
            if any(self.folder.iterdir()):
                raise CarrierError("error", "strange_folder")
            os.close(os.open(self.mark, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))

    # --- What the loop calls ---

    def fetch(self, site, known):
        """Bring every branch of the pairing here, at its tip and without history: `{site ID: tip}`. The own
        branch is that of `site`, and `known` holds the tips that the journal permits for it; None is no branch.
        Any other is `habit_broken`, as the remote names it and again as it came, before another step can fail
        and hide it. The branches here move only by a finished fetch, all of them or none. All its steps share
        one time limit. Two things of a moment go unseen when they are undone before the next pass: the own branch
        deleted between the look and the transfer, which ends as a failed fetch, and a strange tip that came just
        before this program was killed. `push` still moves nothing but the tip it expects."""
        self.until = time.monotonic() + records.FETCH_SECONDS
        try:
            return self._fetch(site, known)
        finally:
            self.until = None

    @_mended
    def _fetch(self, site, known):
        self._ready()
        there = self._own(self._there(), site, known)
        here = self._here()
        if all(here.get(site) == tip for site, tip in there.items()):
            return there
        self._ready(len(there))
        self._git("fetch", data="".join(f"+refs/heads/{self.names['branches']}{name}:refs/parlor/{name}\n"
                                        for name in there).encode("ascii"))
        self.until = None               # what came is looked at, also when the time is over
        here = self._here()             # a branch that is gone from the remote may still be here
        came = self._own({name: here[name] for name in there}, site, known)
        if self._used() > records.CLONE_BYTES:
            self._discard()
            raise CarrierError("too_large", "clone")
        return came

    @staticmethod
    def _own(tips, site, known):
        if tips.get(site) not in known:
            raise CarrierError("habit_broken", "own_branch")
        return tips

    def has(self, tip):
        self.hold()
        try:
            self._use()
            self._git("has", commit=self._commit(tip))
        except (CarrierError, OSError):
            return False
        return True

    @_mended
    def files(self, tip):
        """`{path: size}` of the chunk files of a commit. Everything else is passed over: another name or
        place, a link, a submodule."""
        return {path: size for path, (_, size) in self._list(tip).items()}

    @_mended
    def read(self, tip, path):
        """The bytes of one of `files`. One above the read limit is `too_large`."""
        if not CHUNK.fullmatch(path):
            raise CarrierError("error", "no_chunk")
        blob, size = self._list(tip).get(path, (None, 0))
        if not blob:
            raise CarrierError("error", "no_chunk")
        # The size first: git unpacks a whole blob in memory before it writes a byte.
        if size > records.CHUNK_READ_MAX:
            raise CarrierError("too_large", "chunk")
        return self._blob(blob, size)

    def build(self, parent, files):
        """A local commit of `files` over the files of `parent`, or of `files` alone and with no history. Bytes
        that look like a secret make none, so the journal never holds a push that `push` would block."""
        for path, data in files.items():
            if not CHUNK.fullmatch(path) or len(data) > records.CHUNK_READ_MAX:
                raise CarrierError("error", "no_chunk")
        if any(looks_secret(data) for data in files.values()):
            raise CarrierError("secret_blocked")
        return self._build(parent, parent, files, "Exchange messages")

    @_mended
    def push(self, site, tip, expected, force):
        """Move the branch of `site` from `expected` (None: no branch) to `tip`. The remote compares its tip
        with `expected` for every push, so nothing is overwritten that this carrier did not make."""
        if not records.SITE_ID.fullmatch(site):
            raise ValueError("The site is 16 hex digits")
        self._use()
        # One commit goes out and nothing behind it: on `expected`, or with no parent when the branch starts or is
        # replaced. Its own words count: in a clone without history git's walk ends early.
        head = self._git("head", commit=self._commit(tip)).partition(b"\n\n")[0].decode("utf-8", "replace")
        parents = [line[7:] for line in head.split("\n") if line.startswith("parent ")]
        if parents != ([expected] if expected and not force else []):
            raise CarrierError("refused", "not_forward")
        self._outgoing(tip)
        # The secret check of every push, whoever made the commit: each chunk file that `expected` does not
        # have, or with `force` each one.
        known = self._list(expected) if expected and not force else {}
        for path, blob in self._list(tip).items():
            if known.get(path) != blob and looks_secret(self.read(tip, path)):
                raise CarrierError("secret_blocked")
        old = force                     # whatever is known of a forced push: the replaced text does not stay here
        try:
            self._git("push", site=site, commit=self._commit(tip), expected=expected or "")
        except CarrierError as error:
            if error.result == "habit_broken":
                raise                   # git met a strange tip, and nothing that comes after takes that back
            # What the remote holds decides, not the words of git: the reply of an accepted push can be lost.
            try:
                now = self._there().get(site)
            except CarrierError:
                raise error from None
            if now == tip:
                return
            if now != expected:
                raise CarrierError("habit_broken", "own_branch") from None
            if force and error.detail == "rule":
                old = False             # nothing was replaced, and the next push needs what this clone has
                raise CarrierError("force_refused", "rule") from None
            raise
        finally:
            if old:
                with suppress(CarrierError, OSError):       # what could not be removed, the next `_ready` removes
                    self._discard()

    @_mended
    def remove(self, ended):
        """The folder goes, clone and mark, when it is the carrier's own, nobody holds it, and `ended()` says under this
        hold that its pairing is over. The lock file stays."""
        self.hold()
        if ended():
            self._discard()
            self.mark.unlink()
            self.folder.rmdir()

    # --- The setup try ---

    def setup_check(self, site, partner, journal, resume, *, check=None):
        """Write a commit to the own branch, read the partner's, replace the own branch once: a `Setup`. The files
        of the branch stay. `journal` is the `carrier.Journal` of the pairing, read after `hold`, and `resume`
        the number of `need`. A branch that is not where the journal has it is a stop, which the journal keeps
        until a higher `resume`: before anything is written it raises `habit_broken`."""
        def stop(why="own_branch"):
            journal.save(pending=None, stopped={"why": why, "at": int(time.time())}, resume=resume)
            return "habit_broken"

        self.hold()
        if journal.stopped:
            raise CarrierError("habit_broken", journal.stopped["why"])
        if journal.pending:
            raise CarrierError("error", "pending_push")     # the loop must settle it, and tell the server
        try:
            if check:
                check()
            self.fetch(site, {journal.expected})
        except CarrierError as error:
            if error.result != "habit_broken":
                raise
            why = "own_branch" if journal.known else "journal_lost"
            raise CarrierError(stop(why), why) from None
        write = self._try(site, journal, "Setup check", False, check)
        if write == "habit_broken":
            return Setup(stop())
        # After an unclear write the branch may be at the pending commit.
        known = {journal.expected, *([journal.pending["candidate"]] if journal.pending else ())}
        try:
            if check:
                check()
            others = set(self.fetch(site, known)) - {site}
            read = "ok" if (partner in others if partner else others) else "pending"
        except CarrierError as error:
            if error.result == "habit_broken":
                return Setup(write, stop())
            read = error.result
        replace = self._try(site, journal, "Setup check, replaced", True, check) if write == "ok" else None
        return Setup(write, read, stop() if replace == "habit_broken" else replace)

    def _try(self, site, journal, title, force, check):
        """One push of the setup try, with the files that the branch has: its result word."""
        old = journal.expected
        try:
            # The site is in the message: two sites with no files yet still make two commits, with no history
            # in common. The random word makes each try a new commit: git cuts the history of one that it has
            # fetched before, and would then not push it as a step forward.
            tip = self._build(old, None if force else old, {}, f"{title}: {site} {secrets.token_hex(4)}")
            if check:
                check()
            # No rewrite of the server has the number 0: a loop that finds this push not arrived drops it.
            journal.save(pending={"candidate": tip, "through": [1, 0], "rewrite": None, "generation": 0})
            self.push(site, tip, old, force)
        except CarrierError as error:
            if error.result in ("refused", "force_refused", "secret_blocked"):
                journal.save(pending=None)      # it surely did not arrive
            return error.result
        journal.save(expected=tip, pending=None)
        return "ok"

    # --- The parts ---

    @staticmethod
    def _commit(tip):
        if not isinstance(tip, str) or not COMMIT.fullmatch(tip):
            raise CarrierError("error", "no_commit")
        return tip

    def _list(self, tip):
        """`{path: (blob, size)}` of the chunk files of a commit. The last one is kept: many reads follow."""
        self._use()
        if self.listed[0] == self._commit(tip):
            return self.listed[1]
        found = {}
        for entry in self._git("list", commit=tip).split(b"\0"):
            about, _, path = entry.decode("utf-8", "replace").partition("\t")
            if CHUNK.fullmatch(path) and about.startswith("100644 "):
                _, _, blob, size = about.split()
                if not size.isdigit():
                    raise CarrierError("error")     # a damaged object: the clone is checked and goes
                found[path] = blob, int(size)
        self.listed = tip, found
        return found

    def _outgoing(self, tree):
        """Refuse a tree, or the tree of a commit, that holds anything but chunk files in their places."""
        for entry in self._git("outgoing", tree=tree).split(b"\0"):
            if entry and not OUTGOING.fullmatch(entry.decode("utf-8", "replace")):
                raise CarrierError("refused", "strange_file")

    def _blob(self, blob, size):
        """The bytes of one blob, whose size the listing gave. One `git` answers one question after another. After
        anything but a whole and right answer it ends, so no answer is ever taken for that of another question.
        It does not hold the lock: it only reads, and ends by itself when this process is gone."""
        try:
            if not self.readers:
                self.readers.append(self._start("blobs", self._words("blobs"), stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0))
            reader, until = self.readers[0], time.monotonic() + self._left()
            reader.stdin.write(f"{blob}\n".encode("ascii"))
            head, answer = f"{blob} blob {size}\n".encode("ascii"), bytearray()
            waiting = select.poll()             # `select` refuses a file number above 1023
            waiting.register(reader.stdout, select.POLLIN)
            whole = len(head) + size + 1
            while len(answer) < whole:
                left = until - time.monotonic()
                if left <= 0 or not waiting.poll(left * 1000):
                    raise CarrierError("timeout")
                piece = reader.stdout.read(whole - len(answer))
                answer += piece
                if not piece or answer[:len(head)] != head[:len(answer)]:
                    raise CarrierError("error")
            if answer[-1:] != b"\n":
                raise CarrierError("error")
            return bytes(answer[len(head):-1])
        except BaseException:
            _end(self.readers)
            raise

    def _there(self):
        return self._tips("look", "refs/heads/" + self.names["branches"])

    def _here(self):
        return self._tips("refs", "refs/parlor/")

    def _tips(self, row, prefix):
        tips = {}
        for line in self._git(row).decode("ascii", "replace").splitlines():
            commit, _, name = line.replace("\t", " ").partition(" ")
            site = name.removeprefix(prefix)
            if name.startswith(prefix) and records.SITE_ID.fullmatch(site) and COMMIT.fullmatch(commit):
                tips[site] = commit
        return tips

    @_mended
    def _build(self, base, parent, files, message):
        self._ready()
        folder = Path(tempfile.mkdtemp(prefix="index-", dir=self.clone))
        try:
            index = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
            if base:
                self._git("base", env=index, commit=self._commit(base))
            rows = b"".join(b"100644 %s\t%s\0" % (self._git("store", data=data).strip(), path.encode("ascii"))
                            for path, data in sorted(files.items()))
            self._git("place", env=index, data=rows)
            tree = self._git("tree", env=index).decode("ascii").strip()
        finally:
            self._remove(folder)
        self._outgoing(tree)
        return self._git("commit", *(("-p", parent) if parent else ()), tree=tree,
                         message=message).decode("ascii").strip()

    # --- The clone and the program ---

    def _used(self):
        """What the clone takes on the disk: many small files take more than their bytes."""
        return sum(item.lstat().st_blocks * 512 for item in self.clone.rglob("*"))

    def _ours(self):
        """The clone is the very folder that this process made, not only one with its name. It is held open, since
        the number of a folder that is gone goes to the next file."""
        try:
            return bool(self.made) and os.path.samestat(os.fstat(self.made[0]), self.clone.lstat())
        except FileNotFoundError:
            return False

    def _use(self):
        """Whichever method comes first in a process, it finds a clone of this process."""
        self.hold()
        if not self._ours():
            self._ready()

    def _ready(self, branches=0):
        """A clone of this process that is whole, and small enough for one more fetch of so many branches. One of an
        earlier process goes unread. So does all that a killed git left behind."""
        self.hold()
        self._forget()
        # One pack and its index, and the branches.
        need = 2 * records.FETCH_PACK_BYTES + branches * BRANCH_BYTES
        if need > records.CLONE_BYTES:
            raise CarrierError("too_large", "branches")
        # No git of this carrier makes a link in the clone. With one, what is below may lie anywhere.
        if not self._ours() or any(item.is_symlink() for item in self.clone.rglob("*")):
            self._discard()
        else:
            for left in (*self.clone.rglob("*.lock"), *self.clone.glob("objects/pack/tmp_*"),
                         *self.clone.glob("objects/??/tmp_obj_*"), *self.clone.glob("index-*")):
                self._remove(left)
            settings = self.clone / "config"
            if (not settings.is_file() or settings.read_bytes() != CLONE_SETTINGS
                    or self._used() + need > records.CLONE_BYTES):
                self._discard()
        if not self.made:
            self.clone.mkdir(mode=0o700)
            self._git("init")
            (self.clone / "config").write_bytes(CLONE_SETTINGS)
            self.made.append(os.open(self.clone, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))

    def _forget(self):
        """Nothing that was opened or listed in the clone outlives a change of it."""
        _end(self.readers)
        self.listed = None, None

    def _discard(self):
        """From here on nothing uses the clone, also when its removal fails: then the next `_ready` tries again."""
        _close(self.made)
        self._forget()
        self._remove(self.clone)

    def _remove(self, path):
        """Every removal of a file by name: the clone, or what is in the one that this process made, in the carrier's
        own folder. A link goes itself, never what it leads to. A failure is an OSError."""
        self.hold()
        if path != self.clone and not self._ours():
            raise CarrierError("error", "local")
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)

    def _mend(self):
        """After an error: a clone that fails git's own check goes, and the next pass fetches a new one."""
        try:
            try:
                self._git("check")
            except CarrierError as stop:
                if (stop.result, stop.detail) == ("error", None):
                    self._discard()
        except OSError:
            pass                        # the first error is told

    def _sign_in(self):
        """The settings of the person that belong to the sign-in, as `(name, value)` in their order."""
        found = []
        for entry in self._git("settings").decode("utf-8", "surrogateescape").split("\0"):
            name, has_value, value = entry.partition("\n")
            if SIGN_IN_SETTINGS.fullmatch(name):
                found.append((name, value if has_value else "true"))
        return found

    def _environment(self, row):
        """The environment of one row. The settings go in here: an argument list is open to every account."""
        kept = SETTINGS_FILES if row == "settings" else SIGN_IN if row in REMOTE else ()
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith("GIT_") or name in kept or row in REMOTE and name.startswith("GIT_SSL_")}
        if row != "settings":
            clean.update(NO_SETTINGS)
        if row in REMOTE:
            settings = self._sign_in()
            clean["GIT_CONFIG_COUNT"] = str(len(settings))
            for index, (name, value) in enumerate(settings):
                clean.update({f"GIT_CONFIG_KEY_{index}": name, f"GIT_CONFIG_VALUE_{index}": value})
        return {**clean, **FIXED}

    def _words(self, row, **values):
        return [word.format(**self.names, **values) if "{" in word else word for word in (*SAFE, *COMMANDS[row])]

    def _start(self, row, words, env=None, **options):
        if row != "init" and not self._ours():
            raise CarrierError("error", "local")
        return subprocess.Popen(["git", *words], cwd=self.beside, env={**self._environment(row), **(env or {})},
                                start_new_session=True,
                                preexec_fn=_limits(LIMITS.get(row, records.FETCH_PACK_BYTES)), **options)

    def _left(self):
        """The seconds that the next call may take: the rest of the fetch that runs, or as many as a fetch has."""
        return max(self.until - time.monotonic(), 0) if self.until else records.FETCH_SECONDS

    def _git(self, row, *more, data=None, env=None, **values):
        """Run one row of the table and return its output. Any failure is a `CarrierError`."""
        words = self._words(row, **values)
        self.hold()
        # A git that writes here holds the lock too, and so outlives a killed carrier without company. The other
        # two change nothing here, and may start a helper that keeps a password for longer than this process.
        shared = () if row in ("look", "push") else (self.lock,)
        source = {"stdin": subprocess.DEVNULL} if data is None else {"stdin": subprocess.PIPE}
        with tempfile.TemporaryFile(dir=self.beside) as out, tempfile.TemporaryFile(dir=self.beside) as errors:
            process = self._start(row, [*words, *more], env, stdout=out, stderr=errors, pass_fds=shared, **source)
            try:
                process.communicate(data, timeout=self._left())
            except subprocess.TimeoutExpired:
                raise CarrierError("timeout") from None
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)      # with its ssh or https helper
                    process.wait()
            out.seek(0)
            errors.seek(0)
            if process.returncode == 0:
                return out.read()
            # git says nothing of a pack that its own child stopped writing at the limit: the file shows it.
            if process.returncode == -signal.SIGXFSZ or row == "fetch" and any(
                    left.stat().st_size >= records.FETCH_PACK_BYTES
                    for left in self.clone.glob("objects/pack/tmp_*")):
                raise CarrierError("too_large", LARGE.get(row))
            told = out.read(65536).decode("utf-8", "replace")
            said = told + errors.read(65536).decode("utf-8", "replace")
        if row == "push" and STALE.format(**self.names, **values) in told.split("\n"):
            raise CarrierError("habit_broken", "own_branch")    # git saw another tip than `expected`
        if row == "push" and RULE.search(said):
            raise CarrierError("refused", "rule")
        for words, result, detail in FAILURES:
            if re.search(words, said):
                raise CarrierError(result, detail)
        raise CarrierError("error")
