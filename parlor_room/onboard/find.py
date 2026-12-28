"""Find the agents of this account (docs/designs/first-install.md, section 3).

It only looks: it reads `/proc` and the agents' own files, asks tmux for its panes and the Codex app-server for its
loaded threads. It types nothing, starts no agent and writes no file.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .. import client_version
from ..codex_adapter import UnixWebSocket
from ..registry import unique_label
from ..site_config import MAX_NAME
from ..terminal_owner import RUNTIME_WRAPPERS, SHELLS, command_matches


PROGRAMS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity", "gemini": "Gemini"}
# A Codex process with one of these words serves other programs. It is no agent that a person sees.
SERVICES = frozenset({"app-server", "mcp-server"})
COMMAND = "parlor-room"
MAX_READ = 2 * 1024 * 1024
# The end of a conversation file that the search for a word reads: the word that the person typed last stands there.
WORD_TAIL = 64 * 1024
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
APP_SOCKET = Path("app-server-control", "app-server-control.sock")
MAX_THREADS = 64
CODEX_SECONDS = 8
TMUX_SECONDS = 2
# Claude Code shortens the folder name of a longer path in its own way.
MAX_PROJECT = 200

# Why a conversation is not known.
NO_RECORD = "Claude Code keeps no readable record of this session"
OTHER_START = "the record of this process number is of an earlier process"
NO_PLACE = "the transcript does not exist yet"
NOT_NAMED = "this program does not say which file it writes"
NO_SERVER = "no Codex app-server answers"
NO_THREAD = "the Codex app-server has no loaded thread in this folder"
SEVERAL = "more than one Codex agent or thread is in this folder"


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    tty: int
    start_ticks: int
    uid: int | None  # None: its real and its effective account differ, or are not known.
    program: str | None
    argv: tuple[str, ...]

    @property
    def service(self):
        return self.program == "codex" and not SERVICES.isdisjoint(self.argv[1:])

    @property
    def script(self):
        return bool(self.argv) and Path(self.argv[0]).name in RUNTIME_WRAPPERS | SHELLS


@dataclass(frozen=True)
class Agent:
    program: str
    pid: int
    start_ticks: int
    folder: str | None
    name: str
    conversation: str | None  # The path of the transcript; for Codex the ID of the thread.
    reason: str | None  # Why the conversation is not known; None when it is.
    app_socket: str | None  # The app-server that holds the thread; only for Codex.
    pane: str | None
    tmux_socket: str | None
    has_command: bool | None  # `parlor-room` is on the PATH of the process; None: that PATH cannot be read.


def read(path):
    """The start of a regular file, or None. A pipe that lies in its place does not hold the caller."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
            return source.read(MAX_READ) if stat.S_ISREG(os.fstat(source.fileno()).st_mode) else None
    except (OSError, ValueError):
        return None


def read_process(folder, pid):
    try:
        # The command name may contain spaces or parentheses.
        fields = read(folder / "stat").rsplit(b")", 1)[1].split()
        if fields[0] in (b"Z", b"X"):
            return None
        ids = next(line.split()[1:3] for line in read(folder / "status").splitlines() if line.startswith(b"Uid:"))
        comm = (read(folder / "comm") or b"").decode("utf-8", "replace").strip()
        argv = tuple(part.decode("utf-8", "replace") for part in (read(folder / "cmdline") or b"").split(b"\0") if part)
        program = next((name for name in PROGRAMS if command_matches(comm, argv, (name,))), None)
        return Process(pid, int(fields[1]), int(fields[4]), int(fields[19]),
                       int(ids[0]) if ids[0] == ids[1] else None, program, argv)
    except (AttributeError, IndexError, StopIteration, ValueError):
        return None  # It ended while it was read, or the system hides it.


def read_processes(proc):
    try:
        names = [name for name in os.listdir(proc) if name.isdecimal()]
    except OSError:
        return {}
    found = (read_process(Path(proc, name), int(name)) for name in names)
    return {process.pid: process for process in found if process is not None}


def ancestors(process, table):
    seen = {process.pid}
    while (process := table.get(process.parent)) is not None and process.pid not in seen:
        seen.add(process.pid)
        yield process


def environment(proc, pid):
    raw = read(Path(proc, str(pid), "environ"))
    if raw is None:
        return None
    return dict(os.fsdecode(row).split("=", 1) for row in raw.split(b"\0") if b"=" in row)


def working_folder(proc, pid):
    try:
        folder = os.readlink(Path(proc, str(pid), "cwd"))
    except OSError:
        return None
    return folder if folder.startswith("/") else None


def own_folder(environ, variable, default):
    """The folder in which the program keeps its own files."""
    value = (environ or {}).get(variable, "")
    return Path(value) if value.startswith("/") else default


def has_command(environ):
    if environ is None:
        return None
    places = (os.path.join(entry, COMMAND) for entry in environ.get("PATH", "").split(":") if entry.startswith("/"))
    return any(os.path.isfile(place) and os.access(place, os.X_OK) for place in places)


def suggested_name(folder, program):
    name = "".join(char for char in os.path.basename(folder or "") if char.isprintable()).strip()[:MAX_NAME].strip()
    return name[:1].upper() + name[1:] if name else PROGRAMS[program]


def session_record(base, process):
    """Claude Code's record of this very process, or the reason why there is none. The file is Claude Code's own and
    not documented, so every other form of it only means that the conversation is not known."""
    try:
        record = json.loads(read(base / "sessions" / f"{process.pid}.json") or b"")
    except (ValueError, RecursionError):
        return None, NO_RECORD
    if not isinstance(record, dict) or type(record.get("procStart")) not in (int, str):
        return None, NO_RECORD
    if str(record["procStart"]) != str(process.start_ticks):
        return None, OTHER_START
    # The ID becomes a part of a path and of a search pattern.
    if not isinstance(record.get("sessionId"), str) or not SESSION_ID.fullmatch(record["sessionId"]):
        return None, NO_RECORD
    return record, None


def claude_conversation(base, process, folder):
    record, reason = session_record(base, process)
    if record is None:
        return None, reason
    return record_conversation(base, record, folder)


def record_conversation(base, record, folder):
    """The transcript of the session that a record names, or the reason why its place is not known."""
    name = f"{record['sessionId']}.jsonl"
    try:
        found = [(path.stat().st_mtime, str(path)) for path in base.glob(f"projects/*/{name}") if path.is_file()]
    except OSError:
        found = []
    if found:
        return max(found)[1], None
    # Claude Code creates the file with the first message.
    start = record.get("cwd") if isinstance(record.get("cwd"), str) else folder
    if not start or len(start) > MAX_PROJECT:
        return None, NO_PLACE
    return str(base / "projects" / re.sub(r"[^A-Za-z0-9]", "-", start) / name), None


def claude_folder(proc, pid, home=None):
    """Where the Claude Code of this process keeps its files: its own environment says it, and no other one."""
    home = Path.home() if home is None else Path(home)
    return own_folder(environment(proc, pid), "CLAUDE_CONFIG_DIR", home / ".claude")


def same_conversation(proc, pid, start_ticks, transcript, home=None):
    """What Claude Code's record of exactly this process says of `transcript`. True: it names the session whose
    file that is. False: it names another conversation. None: there is no record of this very process."""
    base = claude_folder(proc, pid, home)
    process = Process(pid, 0, 0, start_ticks, None, "claude", ())
    record, _ = session_record(base, process)
    if record is None:
        return None
    path, _ = record_conversation(base, record, working_folder(proc, pid))
    return path is not None and os.path.realpath(path) == os.path.realpath(transcript)


def launched(process, table, claude_base):
    """The agent itself, when `process` is only the script that starts it, as npm installs one."""
    for _ in range(4):
        if not process.script or (process.program == "claude" and session_record(claude_base, process)[0]):
            break
        below = [other for other in table.values() if other.parent == process.pid and other.uid == process.uid
                 and other.program == process.program and not other.service]
        if len(below) != 1:
            break
        process = below[0]
    return process


def ask_codex(channel, number, method, params, deadline):
    channel.send({"id": number, "method": method, "params": params})
    while True:
        message = channel.receive(deadline)
        if "method" not in message and message.get("id") == number:
            return message["result"] if isinstance(message.get("result"), dict) else {}


def loaded_threads(path):
    """The loaded threads of a Codex app-server as (ID, folder), or None when it does not answer."""
    deadline = time.monotonic() + CODEX_SECONDS
    try:
        channel = UnixWebSocket(str(path))
    except (OSError, ValueError):
        return None
    try:
        ask_codex(channel, 1, "initialize", {"clientInfo": {"name": "parlor-room", "title": "Parlor Room",
                                                          "version": client_version()}}, deadline)
        # The second half of the handshake. It is a notice, not a request.
        channel.send({"method": "initialized"})
        rows = ask_codex(channel, 2, "thread/loaded/list", {}, deadline).get("data")
        if not isinstance(rows, list) or len(rows) > MAX_THREADS:
            return None
        threads = []
        for number, identifier in enumerate(rows, 3):
            thread = ask_codex(channel, number, "thread/read", {"threadId": identifier, "includeTurns": False},
                               deadline).get("thread")
            if not isinstance(thread, dict) or not isinstance(identifier, str) or thread.get("id") != identifier:
                continue  # It was closed since the list.
            source = thread.get("source")
            if isinstance(source, dict) and "subAgent" in source:
                continue  # Started by another thread, so it is no agent of its own.
            if isinstance(thread.get("cwd"), str):
                threads.append((identifier, os.path.realpath(thread["cwd"])))
        return threads
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        channel.close()


def codex_conversations(places):
    """For each Codex process, `places` holds its socket and folder. The app-server does not say which process shows a
    thread, so only the folder joins the two, and only when one process and one thread have it."""
    threads = {path: loaded_threads(path) for path in {path for path, _ in places.values()}}
    folders = {pid: (path, os.path.realpath(folder) if folder else None) for pid, (path, folder) in places.items()}
    result = {}
    for pid, (path, folder) in folders.items():
        found = [identifier for identifier, where in threads[path] or () if where == folder]
        if threads[path] is None:
            result[pid] = None, NO_SERVER
        elif not found:
            result[pid] = None, NO_THREAD
        elif len(found) > 1 or list(folders.values()).count((path, folder)) > 1:
            result[pid] = None, SEVERAL
        else:
            result[pid] = found[0], None
    return result


def tmux_sockets(environs):
    """The sockets of this account's tmux servers: the usual folder, and what the agents themselves name."""
    folder = Path(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.geteuid()}")
    try:
        found = [str(folder / name) for name in sorted(os.listdir(folder))]
    except OSError:
        found = []
    named = ((environ or {}).get("TMUX", "").rsplit(",", 2)[0] for environ in environs)
    return list(dict.fromkeys([*found, *(path for path in named if path.startswith("/"))]))


def own_socket(path):
    """The rule of the send gate (`RegisteredGate.socket_identity`): a pane that it refuses is no place to type."""
    try:
        parent, info = os.stat(os.path.dirname(path)), os.lstat(path)
    except (OSError, ValueError):
        return False
    return (parent.st_uid == os.geteuid() and not parent.st_mode & 0o022
            and stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid())


def list_panes(sockets):
    """Every living pane as {process: (pane, socket)}. `list-panes` never starts a server."""
    program = shutil.which("tmux")
    panes = {}
    for path in map(str, sockets) if program else ():
        if not own_socket(path):
            continue
        try:
            result = subprocess.run([program, "-S", path, "list-panes", "-a", "-F",
                                     "#{pane_id} #{pane_pid} #{pane_dead}"],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=TMUX_SECONDS)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in result.stdout.decode("utf-8", "replace").splitlines() if result.returncode == 0 else ():
            row = re.fullmatch(r"(%\d+) (\d+) 0", line.strip())
            if row:
                panes.setdefault(int(row[2]), (row[1], path))
    return panes


def pane_of(process, table, panes):
    for holder in (process, *ancestors(process, table)):
        # A window that was opened from a pane has that pane above it, but a terminal of its own.
        if holder.pid in panes and process.tty and holder.tty == process.tty:
            return panes[holder.pid]
    return None, None


def agents(proc="/proc", home=None, tmux=None):
    """One record for each agent of this account, the oldest first. `tmux` names the sockets to ask; without it they
    are looked for."""
    home = Path.home() if home is None else Path(home)
    table = read_processes(proc)
    found, environs = [], {}
    for process in table.values():
        if process.program is None or process.uid != os.geteuid() or process.service:
            continue
        # What an agent starts belongs to that agent, also behind a shell or an app-server.
        if any(above.program for above in ancestors(process, table)):
            continue
        base = own_folder(environment(proc, process.pid), "CLAUDE_CONFIG_DIR", home / ".claude")
        process = launched(process, table, base)
        environs[process.pid] = environment(proc, process.pid)
        found.append(process)
    found.sort(key=lambda process: (process.start_ticks, process.pid))
    folders = {process.pid: working_folder(proc, process.pid) for process in found}
    codex = {process.pid: (str(own_folder(environs[process.pid], "CODEX_HOME", home / ".codex") / APP_SOCKET),
                           folders[process.pid]) for process in found if process.program == "codex"}
    threads = codex_conversations(codex)
    panes = {}
    if found:
        panes = list_panes(tmux_sockets(environs.values()) if tmux is None else tmux)

    result, used = [], set()
    for process in found:
        environ, folder = environs[process.pid], folders[process.pid]
        app_socket = None
        if process.program == "claude":
            base = own_folder(environ, "CLAUDE_CONFIG_DIR", home / ".claude")
            conversation, reason = claude_conversation(base, process, folder)
        elif process.program == "codex":
            conversation, reason = threads[process.pid]
            app_socket = codex[process.pid][0] if conversation else None
        else:
            conversation, reason = None, NOT_NAMED
        pane, tmux_socket = pane_of(process, table, panes)
        result.append(Agent(process.program, process.pid, process.start_ticks, folder,
                            unique_label(suggested_name(folder, process.program), used), conversation, reason,
                            app_socket, pane, tmux_socket, has_command(environ)))
    return result


def file_size(path):
    try:
        return os.stat(path).st_size
    except OSError:
        return 0  # It may come with the first word.


def grows(candidates, seconds):
    """The one file of `candidates` that gets longer within `seconds`, or None when none or several do. It always
    waits the whole time: another agent at work could be the first one that writes."""
    before = {str(path): file_size(path) for path in candidates}
    time.sleep(seconds)
    longer = [path for path, size in before.items() if file_size(path) > size]
    return longer[0] if len(longer) == 1 else None


def tail(path):
    """The end of a regular file as text, or "" when it cannot be read. A pipe that lies in its place does not hold
    the caller, as `read` does."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return ""
            source.seek(0, os.SEEK_END)
            size = source.tell()
            source.seek(max(0, size - WORD_TAIL))
            return source.read(WORD_TAIL).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def said(candidates, word):
    """The one file of `candidates` that holds `word`, or None when no single file holds it. Growth alone is no
    evidence of the chosen agent: another agent at work makes its own file longer."""
    if not word:
        return None
    found, seen = None, set()
    for path in candidates:
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        if word in tail(path):
            if found is not None:
                return None  # More than one holds it, so none of them is the conversation of the chosen agent.
            found = path
    return found
