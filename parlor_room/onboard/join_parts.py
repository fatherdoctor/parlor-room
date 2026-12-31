"""A part of `join.py`: the helper of one agent — the environment it gets, the processes that run it, its log and its
sockets — and what `leave` takes back. `join.py` imports back each of them, so all of them can still be imported
from `join.py`. They were split out of this file so that each file stays at most 600 working lines.

The code here reads each name that it calls from `join.py` at the time of the call (`join.ask`, `join.put`), so a
name that a caller sets there counts here too. The names that stand only in this file, and the modules imported above,
are called as they are.
"""

import contextlib
import json
import os
import signal
import socket
import stat
import subprocess
import time
from pathlib import Path

from .. import registry
from . import find, permission_rule, units


# The helper. `helper_command` stays in `join.py`; `helpers` reads it from there, so a patch of it counts here.

def helper_environment():
    environ = {key: os.environ[key] for key in join.KEPT if os.environ.get(key)}
    root = str(Path(__file__).resolve().parents[2])
    environ.update(HOME=str(Path.home()), PYTHONPATH=":".join(filter(None, (root, os.environ.get("PYTHONPATH")))))
    own = join.own_folder()
    if own is not None:
        environ["PARLOR_ROOM_HOME"] = str(own)
    return environ


def running(command):
    """The processes of this account that run this command for this copy. A second copy can have an agent with the same ID;
    its helper is not ours."""
    words, environ = tuple(command[1:]), helper_environment()
    found = []
    for process in find.read_processes("/proc").values():
        if process.uid == os.geteuid() and process.argv[1:] == words:
            theirs = find.environment("/proc", process.pid) or {}
            if all(theirs.get(key, "") == environ.get(key, "") for key in ("HOME", "PARLOR_ROOM_HOME")):
                found.append(process)
    return found


def helpers(identifier):
    return running(join.helper_command(identifier))


def parents(identifier):
    """The small parents that keep a helper in the background."""
    return running(units.parent_command(identifier))


def end_running(identifier):
    """End the small parent and the helper of this agent. The parent first: it would start the helper again."""
    for look in (parents, helpers):
        for word in (signal.SIGTERM, signal.SIGKILL):
            left = look(identifier)
            for process in left:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(process.pid, word)
            end = time.monotonic() + join.END_SECONDS
            while left and time.monotonic() < end:
                time.sleep(0.05)
                left = look(identifier)
            if not left:
                break


def end_helper(identifier, for_good=False):
    """End the helper of this agent. A user unit is stopped, and with `for_good` disabled too."""
    units.end_user_unit(identifier, for_good)
    end_running(identifier)


def open_log(record):
    """The log of the helper. Made here, so that it is private whoever writes it."""
    return os.open(record.path("helper.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)


def start_helper(record):
    """Start the helper in the background under its small parent, away from this terminal and from the agent that may run
    this command."""
    log = open_log(record)
    try:
        subprocess.Popen(units.parent_command(record.id), cwd="/", env=helper_environment(), stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    finally:
        os.close(log)


def listens(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(path)
        except (OSError, ValueError):
            return False
    return True


# What `leave` takes back. `run_leave` stays in `join.py` and calls these from there.

def load_link(path):
    """The fields of a link, or {} for JSON that is no object. The error of a failed read is the caller's."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        row = json.loads(source.read(registry.MAX_FILE))
    return row if isinstance(row, dict) else {}


def take_back_link(record):
    """Take the link away when it is of this agent. An absent one is no fault. One that cannot be read is a `Stop`, before
    the caller drops what a second try needs."""
    # Not `record.link`: that is None too for a link in a folder that cannot be searched now.
    path = record.read("helper.json").get("link")
    if not isinstance(path, str) or os.path.basename(path) != f"{record.id}.json":
        return
    try:
        digest = join.digest_of(record)
    except ValueError:
        digest = None  # The token is gone, so only the ID says whose link it is.
    try:
        row = load_link(path)
    except (FileNotFoundError, NotADirectoryError):
        return
    except (OSError, ValueError, RecursionError) as error:
        reason = getattr(error, "strerror", None) or "its content is not valid"
        raise join.Stop(join.say("link_unread", name=record.name, path=path, reason=reason,
                                 short=join.short(record.name))) from None
    if row.get("id") == record.id and digest in (None, row.get("token_sha256")):
        Path(path).unlink(missing_ok=True)


def take_back_sockets(record):
    """The sockets that an ended helper left behind."""
    session = record.read("session.json")
    wake = record.read("helper.json").get("wake")
    for path in (session.get("gate_socket"), session.get("read_socket"),
                 wake.get("wake_socket") if isinstance(wake, dict) else None):
        if isinstance(path, str) and os.path.basename(path).startswith(f"{record.id}-"):
            with contextlib.suppress(OSError):
                info = os.lstat(path)
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                    os.unlink(path)


def take_back_tag(record):
    """Our owner tag goes with the last linked agent of its tmux server."""
    note = record.read("tag.json")
    where, tag = note.get("tmux_socket"), note.get("tag")
    if note.get("made") is True and isinstance(where, str) and isinstance(tag, str):
        others = [other.read("tag.json") for other in join.records() if other.id != record.id and other.link is not None]
        if not any((other.get("tmux_socket"), other.get("tag")) == (where, tag) for other in others):
            # A server that ended took its options along.
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                if join.present_tag(where) == tag:
                    join.tmux(where, "set-option", "-s", "-u", join.TAG_OPTION)
    record.path("tag.json").unlink(missing_ok=True)


def take_back_rule(record):
    """The rule that the helper added and noted. Without a note the rule is the person's own."""
    note = record.read("rule.json")
    path = permission_rule.settings_path(record.work)
    if (note.get("file"), note.get("rule")) != (path, permission_rule.RULE):
        return
    other = next((other for other in join.records() if other.id != record.id and other.link is not None
                  and (other.program, other.work) == (record.program, record.work)), None)
    if other is not None:
        # The other agent of this folder needs it still, and takes it back when it leaves.
        join.put(other.path("rule.json"), note)
    else:
        try:
            gone = remove_rule(record.work)
        except FileNotFoundError:
            gone = True
        except (OSError, ValueError, TypeError, permission_rule.Stays):
            gone = False
        if not gone:
            print(join.say("rule_stays", path=path))
            return
    record.path("rule.json").unlink(missing_ok=True)


def remove_rule(work):
    """Take the rule out of the settings file with the care of `permission_rule.add`: no link is followed, and a file that
    Claude Code wrote in between is read again. False when it was written again at each try."""
    folder = permission_rule.open_folder(work, make=False)
    try:
        for _ in range(permission_rule.TRIES):
            settings, seen, mode = permission_rule.read(folder)
            allowed = permission_rule.allow_list(settings) or []
            if permission_rule.RULE not in allowed:
                return True
            allowed.remove(permission_rule.RULE)
            if permission_rule.replace(folder, settings, seen, mode):
                return True
        return False
    finally:
        os.close(folder)


def asks_anew(record):
    """Whether the token goes with the link, so that the next `join` asks again. Only a refusal of the page keeps it, also
    the one that `join` noted when the page gives no answer now. So a refusal holds after `leave`."""
    # Save the keep decision before removing the link, so a repeated leave can use it until join writes a new link.
    note = record.path(join.KEEP_VALUE)
    told = record.read("helper.json")
    if told and "page_decides" not in told:
        join.make_once(note, "keep\n")
        return False  # The page of another account.
    if record.link is None:
        return not any(map(os.path.lexists, (note, record.path(join.REFUSED))))
    try:
        answer = join.ask(record, join.LEAVE_SECONDS)
    except (ValueError, OSError):
        answer = None
    join.note_refusal(record, answer)
    if os.path.lexists(record.path(join.REFUSED)):
        join.make_once(note, "keep\n")
        return False
    note.unlink(missing_ok=True)
    return True


# At the end: `join.py` imports the names above from this file, so they must be there first. `join.py` imports this
# file at its top, and the module object is enough: every read of a name from it happens at the time of the call.
from . import join  # noqa: E402
