"""A trial of one agent program in isolation: its version, its identity and the flags that Parlor Room uses.

`Trial` is a context manager. It takes the name of a provider (`claude`, `codex` or `agy`) and the absolute path of the
program that the user chose. It never looks for an installed agent and never starts a shell. The path is resolved once;
the file must be a regular executable that only root or this user can change, and a file that changed between two
probes is refused.

Each trial has its own folder with mode 0700 under a workspace of this user, outside the temporary folders of the
system and of the caller. The folder holds a private home, a project folder and a temporary folder, each apart from the
others, so the current folder of the program is never a temporary one.

The program runs under bubblewrap, without privilege, in new namespaces: no network, no real home, no credentials, no
agent state, no project settings and no socket of the host. It sees the system runtime and its own program read-only,
and the folders of the trial. When that isolation cannot be made, nothing of the program runs. The environment is empty
but for the names in `ENVIRONMENT`, standard input is closed, and time, output, processor time, file size and open
files have a limit. At the end the whole process group is killed, and only the folder of this trial is removed.

`Trial.run` is the bounded runner. It takes only the words in `PROBES`: `--version`, `--help` and, for Codex,
`app-server --help`. No prompt and no resume can be run through it. `probe` gives a `Report` of `Check` results; their
reasons are the fixed words of `REASONS`. Output, paths and exceptions stay inside.

    python3 scripts/version_probe.py claude /absolute/path/of/claude
"""

import argparse
import math
import os
import pwd
import re
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

PROVIDERS = ("claude", "codex", "agy")
# The words that a trial may run, for each provider. Nothing else reaches the program.
PROBES = {
    "claude": (("--version",), ("--help",)),
    "codex": (("--version",), ("--help",), ("app-server", "--help")),
    "agy": (("--version",), ("--help",)),
}
# For each help text, the flags that must stand in its option list. Claude: `--settings` and `--continue`, as
# `parlor_room/onboard/claude_permissions.py` tells the user to start it. Antigravity: `--print` and `--output-format`,
# as `parlor_room/room/runner_cli.py` calls it. Codex: `--listen` of its app-server.
HELP = {
    "claude": ((("--help",), ("--settings", "--continue")),),
    "codex": ((("--help",), ()), (("app-server", "--help"), ("--listen",))),
    "agy": ((("--help",), ("--print", "--output-format")),),
}
# The names that a program gives itself beside its version.
LABELS = {"claude": {"claude"}, "codex": {"codex"}, "agy": {"agy", "antigravity"}}

REASONS = frozenset({
    "ok", "not_run", "unknown_provider", "untrusted_executable", "executable_replaced", "unsafe_parent", "privileged",
    "isolation_unavailable", "argument_refused", "timeout", "output_overflow", "probe_failed", "reap_failed",
    "version_missing", "version_ambiguous", "identity_mismatch", "flag_missing", "cleanup_failed",
})
# The check that a refusal at the start of a trial belongs to.
STAGES = {"unknown_provider": "executable", "untrusted_executable": "executable", "unsafe_parent": "workspace",
          "privileged": "isolation", "isolation_unavailable": "isolation"}

# bubblewrap, at its fixed places under the system runtime. It is never taken from PATH.
ISOLATORS = ("/usr/bin/bwrap", "/usr/local/bin/bwrap")
RUNTIME = "/usr"
RUNTIME_LINKS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
RUNTIME_FILES = ("/etc/ld.so.cache", "/etc/alternatives")
# The places inside the isolation.
IN_PROGRAM, IN_HOME, IN_PROJECT, IN_TEMPORARY = "/opt/program", "/trial/home", "/trial/project", "/tmp"
FOLDERS = ("project", "tmp", "home/.config", "home/.cache", "home/.local/share", "home/.local/state",
           "home/.runtime", "home/.claude", "home/.codex", "home/.gemini")
ENVIRONMENT = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": IN_HOME,
    "XDG_CONFIG_HOME": IN_HOME + "/.config",
    "XDG_CACHE_HOME": IN_HOME + "/.cache",
    "XDG_DATA_HOME": IN_HOME + "/.local/share",
    "XDG_STATE_HOME": IN_HOME + "/.local/state",
    "XDG_RUNTIME_DIR": IN_HOME + "/.runtime",
    "CLAUDE_CONFIG_DIR": IN_HOME + "/.claude",
    "CODEX_HOME": IN_HOME + "/.codex",
    "TMPDIR": IN_TEMPORARY,
    # tmux looks for its default server under this folder, so the child finds none.
    "TMUX_TMPDIR": IN_TEMPORARY,
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "TERM": "dumb",
    "NO_COLOR": "1",
    "DISABLE_AUTOUPDATER": "1",
}
# The workspace under the home of this user when the caller names no parent.
DEFAULT_PARENT = (".local", "state", "parlor-room", "trials")
SYSTEM_TEMPORARY = ("/tmp", "/var/tmp", "/dev/shm", "/run")

WALL_SECONDS = 20.0
PREFLIGHT_SECONDS = 10.0
REAP_SECONDS = 5.0
MAX_OUTPUT = 256 * 1024
LIMITS = ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 60), (resource.RLIMIT_FSIZE, 64 * 1024 * 1024),
          (resource.RLIMIT_NOFILE, 1024), (resource.RLIMIT_NPROC, 256),
          (resource.RLIMIT_AS, 16 * 1024 ** 3))

VERSION = re.compile(
    r"(?<![\w.+-])v?([0-9]{1,9}(?:\.[0-9]{1,9}){1,3}"
    r"(?:-[0-9A-Za-z.-]{1,48})?(?:\+[0-9A-Za-z.-]{1,48})?)(?![\w.+-])"
)
USAGE = re.compile(r"^\s*usage:\s*(.*)$", re.I | re.M)
OPEN = stat.S_IWGRP | stat.S_IWOTH


class TrialError(Exception):
    """A refusal. It holds one word of `REASONS` and nothing else."""

    def __init__(self, reason):
        if reason not in REASONS:
            raise ValueError("no word of REASONS")
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class Outcome:
    """What one bounded run gave: a word of `REASONS`, and the text of standard output when the word is `ok`."""
    reason: str
    text: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True)
class Report:
    provider: str
    version: str | None
    checks: tuple[Check, ...]

    @property
    def passed(self):
        return bool(self.checks) and all(check.passed for check in self.checks)

    def failures(self):
        """`(name, reason)` of each check that did not pass."""
        return tuple((check.name, check.reason) for check in self.checks if not check.passed)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def _trusted(path, kind):
    """The status of the resolved `path` when only root or this user can change it or a folder above it, else None.
    Every ancestor must also be a directory that those owners control."""
    owners = (0, os.getuid())
    info = os.lstat(path)
    if not kind(info.st_mode) or info.st_uid not in owners or info.st_mode & OPEN:
        return None
    while path != "/":
        path = os.path.dirname(path)
        above = os.lstat(path)
        if not stat.S_ISDIR(above.st_mode) or above.st_uid not in owners or above.st_mode & OPEN:
            return None
    return info


def _mark(path):
    """What tells one file from its replacement, or None when it is no regular file now."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return _fingerprint(info)


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mode, info.st_mtime_ns, info.st_ctime_ns)


def _resolved(path, kind):
    """The real path of an absolute `path` of the right kind that is trusted. One resolution, and no second."""
    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        raise TrialError("untrusted_executable")
    try:
        real = os.path.realpath(path, strict=True)
        info = _trusted(real, kind)
    except (OSError, ValueError):
        raise TrialError("untrusted_executable") from None
    if info is None:
        raise TrialError("untrusted_executable")
    return real, info


def _temporary_roots():
    names = {*SYSTEM_TEMPORARY, tempfile.gettempdir()}
    names.update(os.environ[name] for name in ("TMPDIR", "TEMP", "TMP") if os.environ.get(name))
    return {os.path.realpath(name) for name in names if os.path.isabs(name)}


def _workspace(path):
    if (not isinstance(path, str) or not os.path.isabs(path) or "\0" in path or ".." in path.split("/")
            or os.path.realpath(path, strict=True) != os.path.normpath(path)):
        raise TrialError("unsafe_parent")
    path = os.path.normpath(path)
    info = _trusted(path, stat.S_ISDIR)
    if info is None or info.st_uid != os.getuid() or any(_inside(path, root) for root in _temporary_roots()):
        raise TrialError("unsafe_parent")
    return path


def _safe_parent(parent):
    """Validate each default workspace component before creating anything below it."""
    try:
        if parent is not None:
            return _workspace(parent)
        path = _workspace(pwd.getpwuid(os.getuid()).pw_dir)
        for name in DEFAULT_PARENT:
            path = os.path.join(path, name)
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass
            path = _workspace(path)
        return path
    except (OSError, ValueError, KeyError):
        raise TrialError("unsafe_parent") from None


def _check_bundle(root):
    """A read-only mount can still expose a live socket, so admit only ordinary program files."""
    def refused(_error):
        raise TrialError("untrusted_executable")

    try:
        home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
        if _inside(home, root):
            raise TrialError("untrusted_executable")
        for folder, dirs, files in os.walk(root, onerror=refused):
            for name in (*dirs, *files):
                path = os.path.join(folder, name)
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    if not _inside(os.path.realpath(path, strict=True), root):
                        raise TrialError("untrusted_executable")
                elif (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                      or info.st_uid not in (0, os.getuid()) or info.st_mode & OPEN):
                    raise TrialError("untrusted_executable")
    except (OSError, ValueError, KeyError):
        raise TrialError("untrusted_executable") from None


def _isolator():
    """The bubblewrap of the system: a file of root under the runtime that runs without a privilege of its own."""
    for path in ISOLATORS:
        try:
            real = os.path.realpath(path, strict=True)
            info = _trusted(real, stat.S_ISREG)
        except (OSError, ValueError):
            continue
        if (info is not None and info.st_uid == 0 and info.st_mode & stat.S_IXOTH and _inside(real, RUNTIME)
                and not info.st_mode & (stat.S_ISUID | stat.S_ISGID)):
            return real
    raise TrialError("isolation_unavailable")


# Set limits in a fresh interpreter because a pre-exec callback can deadlock in a threaded caller.
LIMIT_PROGRAM = """
import ast
import os
import resource
import sys

for name, value in ast.literal_eval(sys.argv[1]):
    hard = resource.getrlimit(name)[1]
    if hard != resource.RLIM_INFINITY:
        value = min(value, hard)
    resource.setrlimit(name, (value, value))
os.execv(sys.argv[2], sys.argv[2:])
"""


def _read(process, deadline, kept):
    """Read both streams to their end and wait for the process. Only standard output is kept, and both streams
    count for the limit. The word of `REASONS` for how it went."""
    total = 0
    with selectors.DefaultSelector() as selector:
        for stream in (process.stdout, process.stderr):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                return "timeout"
            for ready, _ in selector.select(left):
                try:
                    data = os.read(ready.fd, 65536)
                except BlockingIOError:
                    continue
                if not data:
                    selector.unregister(ready.fileobj)
                    continue
                total += len(data)
                if total > MAX_OUTPUT:
                    return "output_overflow"
                if ready.fileobj is process.stdout:
                    kept.extend(data)
    # Both streams ended; the isolator ends with them, and its status is the status of the program.
    try:
        return "ok" if process.wait(max(deadline - time.monotonic(), 0)) == 0 else "probe_failed"
    except subprocess.TimeoutExpired:
        return "timeout"


def _end(process):
    """Kill the process group and wait for it. The isolator takes every process of its namespace with it, and a
    stream that ends shows that none of them holds it any more. True when all of that happened in time."""
    done = True
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            process.wait(REAP_SECONDS)
        except subprocess.TimeoutExpired:
            done = False
    limit = time.monotonic() + REAP_SECONDS
    for stream in (process.stdout, process.stderr):
        os.set_blocking(stream.fileno(), False)
        while done:
            if time.monotonic() >= limit:
                done = False
                break
            try:
                if not os.read(stream.fileno(), 65536):
                    break
            except BlockingIOError:
                time.sleep(0.02)
        stream.close()
    return done


def _version(outcome):
    """`(version, reason)`: the one version that the output holds."""
    if outcome.reason != "ok":
        return None, outcome.reason
    found = VERSION.findall(outcome.text)
    if len(found) != 1:
        return None, "version_ambiguous" if found else "version_missing"
    return found[0], "ok"


OPTION_HEADING = re.compile(r"(?:[\w -]+ )?(?:options|flags):", re.I)
OPTION = re.compile(r"(--[a-zA-Z0-9][a-zA-Z0-9-]*|-[a-zA-Z0-9])(?=$|[\s,=\[<])")


def _flags(text):
    """Read option declarations in option sections. Only commas join aliases."""
    found = set()
    in_options = False
    for line in text.splitlines():
        stripped = line.strip()
        if OPTION_HEADING.fullmatch(stripped):
            in_options = True
        elif stripped and not line[0].isspace():
            in_options = False
        if not in_options:
            continue
        while match := OPTION.match(stripped):
            found.add(match[1])
            stripped = stripped[match.end():]
            if not stripped.startswith(","):
                break
            stripped = stripped[1:].lstrip()
    return found


def _first(reason, new):
    return new if reason == "ok" else reason


class Trial:
    """One trial of one program. `scratch_parent` is the folder for the trial's own folder. `bundle` is the folder
    of the program when it needs more than its one file; it is shown read-only and must hold the program."""

    def __init__(self, provider, executable, scratch_parent=None, bundle=None, seconds=WALL_SECONDS):
        self.provider = provider if provider in PROVIDERS else "unknown"
        self.cleanup = Check("cleanup", False, "not_run")
        self._asked = (provider, executable, scratch_parent, bundle)
        seconds = float(seconds)
        self._seconds = min(max(seconds, 1.0), WALL_SECONDS) if math.isfinite(seconds) else WALL_SECONDS
        self._tree = self._tree_mark = None

    def __enter__(self):
        if self._tree is not None:
            raise TrialError("argument_refused")
        try:
            self._open()
        except BaseException:
            self._remove()
            raise
        return self

    def __exit__(self, kind, error, trace):
        self._remove()
        if kind is None and not self.cleanup.passed:
            raise TrialError("cleanup_failed")
        return False

    def _open(self):
        provider, executable, parent, bundle = self._asked
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise TrialError("unknown_provider")
        if os.getuid() == 0 or os.geteuid() != os.getuid() or os.getegid() != os.getgid():
            raise TrialError("privileged")
        self._program, info = _resolved(executable, stat.S_ISREG)
        if info.st_mode & (stat.S_ISUID | stat.S_ISGID) or not os.access(self._program, os.X_OK):
            raise TrialError("untrusted_executable")
        self._program_mark = _fingerprint(info)
        parent = _safe_parent(parent)
        shown, self._target = self._program, f"{IN_PROGRAM}/{provider}"
        if bundle is not None:
            shown = _resolved(bundle, stat.S_ISDIR)[0]
            if not _inside(self._program, shown) or _inside(parent, shown):
                raise TrialError("untrusted_executable")
            _check_bundle(shown)
            self._target = IN_PROGRAM + self._program[len(shown):]
        isolator = _isolator()
        self._make_tree(parent)
        self._isolation = self._arguments(isolator, shown)
        ready = self._spawn([*self._isolation, isolator, "--version"], PREFLIGHT_SECONDS)
        if ready.reason != "ok" or not VERSION.search(ready.text):
            raise TrialError("isolation_unavailable")

    def _make_tree(self, parent):
        try:
            tree = tempfile.mkdtemp(prefix="trial-", dir=parent)
            info = os.lstat(tree)
            self._tree, self._tree_mark = tree, (info.st_dev, info.st_ino)
            if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid()
                    or os.path.realpath(tree) != tree):
                raise TrialError("unsafe_parent")
            os.mkdir(os.path.join(tree, "home"), 0o700)
            for name in FOLDERS:
                os.makedirs(os.path.join(tree, name), 0o700)
        except OSError:
            raise TrialError("unsafe_parent") from None

    def _arguments(self, isolator, shown):
        """The isolator with its words, up to the program. The root is empty; what follows is all that is there."""
        words = [isolator, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--hostname", "trial",
                 "--ro-bind", RUNTIME, RUNTIME]
        for path in RUNTIME_LINKS:
            if os.path.islink(path):
                words += ["--symlink", os.readlink(path), path]
            elif os.path.isdir(path):
                words += ["--ro-bind", path, path]
        for path in RUNTIME_FILES:
            if os.path.exists(path):
                words += ["--ro-bind", path, path]
        words += ["--proc", "/proc", "--dev", "/dev", "--ro-bind", shown,
                  IN_PROGRAM if shown != self._program else self._target]
        for name, place in (("tmp", IN_TEMPORARY), ("home", IN_HOME), ("project", IN_PROJECT)):
            words += ["--bind", os.path.join(self._tree, name), place]
        return [*words, "--remount-ro", "/", "--chdir", IN_PROJECT, "--"]

    def _spawn(self, words, seconds):
        deadline = time.monotonic() + seconds
        try:
            command = [sys.executable, "-I", "-S", "-c", LIMIT_PROGRAM, repr(LIMITS), *words]
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=dict(ENVIRONMENT), cwd="/", close_fds=True,
                                       start_new_session=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            return Outcome("isolation_unavailable")
        kept, reaped = bytearray(), False
        try:
            reason = _read(process, deadline, kept)
        finally:
            reaped = _end(process)
        if not reaped:
            return Outcome("reap_failed")
        return Outcome(reason, kept.decode("utf-8", "replace") if reason == "ok" else "")

    def run(self, arguments):
        """Run one allowed probe and return its status without its output."""
        return Outcome(self._run(arguments).reason)

    def _run(self, arguments):
        if self._tree is None:
            return Outcome("not_run")
        try:
            arguments = tuple(arguments)
        except TypeError:
            return Outcome("argument_refused")
        if arguments not in PROBES[self.provider]:
            return Outcome("argument_refused")
        if _mark(self._program) != self._program_mark:
            return Outcome("executable_replaced")
        outcome = self._spawn([*self._isolation, self._target, *arguments], self._seconds)
        if _mark(self._program) != self._program_mark:
            return Outcome("executable_replaced")
        return outcome

    def probe(self):
        """`(version, checks)` of the program: its one version, its identity, and the flags of `HELP`."""
        checks = [Check(name, True, "ok") for name in ("executable", "workspace", "isolation")]
        said = self._run(("--version",))
        version, reason = _version(said)
        checks.append(Check("version", reason == "ok", reason))
        identity = flags = "ok"
        others = set().union(*(names for provider, names in LABELS.items() if provider != self.provider))
        labels = set(re.findall(r"[a-z]+", VERSION.sub("", said.text.lower())))
        if others & labels or (version and self.provider != "agy" and not LABELS[self.provider] & labels):
            identity = "identity_mismatch"
        for arguments, needed in HELP[self.provider]:
            outcome = self._run(arguments)
            if outcome.reason != "ok":
                identity, flags = _first(identity, outcome.reason), _first(flags, outcome.reason)
                continue
            usage = USAGE.search(outcome.text)
            words = usage[1].lower().split() if usage else []
            if not words or words[0] not in LABELS[self.provider] or words[1:len(arguments)] != list(arguments[:-1]):
                identity = _first(identity, "identity_mismatch")
            if not set(needed) <= _flags(outcome.text):
                flags = _first(flags, "flag_missing")
        checks += [Check("identity", identity == "ok", identity), Check("flags", flags == "ok", flags)]
        return version, checks

    def _remove(self):
        """Remove the folder of this trial, and only that one: a folder that is not the one made here is left."""
        tree, self._tree = self._tree, None
        if tree is None:
            if self.cleanup.reason == "not_run":
                self.cleanup = Check("cleanup", True, "ok")
            return
        try:
            info = os.lstat(tree)
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != self._tree_mark:
                raise OSError
            # A folder that the child closed to its owner opens again; `os.walk` follows no link.
            for folder, names, _ in os.walk(tree):
                for name in names:
                    path = os.path.join(folder, name)
                    if not os.path.islink(path):
                        os.chmod(path, 0o700)
            shutil.rmtree(tree)
            done = not os.path.lexists(tree)
        except OSError:
            done = False
        self.cleanup = Check("cleanup", done, "ok" if done else "cleanup_failed")


def probe(provider, executable, scratch_parent=None, bundle=None, seconds=WALL_SECONDS):
    """The report of one trial. It never raises for what the program or the system did."""
    try:
        trial = Trial(provider, executable, scratch_parent, bundle, seconds)
    except (TypeError, ValueError, OverflowError):
        return Report(provider if provider in PROVIDERS else "unknown", None, (Check("trial", False, "argument_refused"),))
    version, checks = None, []
    try:
        with trial:
            version, checks = trial.probe()
    except TrialError as refusal:
        if refusal.reason != "cleanup_failed":
            checks = [Check(STAGES.get(refusal.reason, "trial"), False, refusal.reason)]
    except (OSError, ValueError, subprocess.SubprocessError):
        version, checks = None, [Check("trial", False, "probe_failed")]
    return Report(trial.provider, version, (*checks, trial.cleanup))


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Try one agent program in isolation and print each check.")
    parser.add_argument("provider", choices=PROVIDERS)
    parser.add_argument("executable", help="the absolute path of the program")
    parser.add_argument("--scratch-parent", metavar="DIR", help="a folder of yours, outside the temporary folders")
    parser.add_argument("--bundle", metavar="DIR", help="the folder of the program, when it needs more than one file")
    asked = parser.parse_args(arguments)
    report = probe(asked.provider, asked.executable, asked.scratch_parent, asked.bundle)
    if report.version:
        print(f"version: {report.version}")
    for check in report.checks:
        print(f"{check.name}: {check.reason}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
