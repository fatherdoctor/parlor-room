"""Find the agents that run as this account (docs/designs/first-install.md, section 3).

It only looks: it reads `/proc` and small files, lists the panes of tmux and asks a Codex app-server for its loaded
threads. It types, starts and writes nothing. The files of the agents' programs are their own and can change, so
any form that is not known here gives an agent with no conversation and the reason, never an error.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .. import client_version
from ..codex_adapter import CodexRejected, UnixWebSocket
from ..terminal_owner import SHELLS, command_matches


TITLES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "gemini": "Gemini"}
# A Codex process with one of these words serves other programs. It is no conversation of its own.
CODEX_SERVICES = frozenset({"app-server", "mcp-server"})
SESSION_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
MAX_SESSION_FILE = 64 * 1024
# Claude Code cuts a longer folder name and adds a hash, so its place cannot be told from the path.
MAX_PROJECT_NAME = 200
MAX_THREADS = 64
APP_SERVER_SECONDS = 5
TMUX_SECONDS = 2


@dataclass(frozen=True)
class Conversation:
    """`transcript` is the file of a Claude Code session, which may not exist yet. `app_socket` is the app-server
    that has the Codex thread `id` loaded."""

    id: str
    transcript: str | None = None
    app_socket: str | None = None


@dataclass(frozen=True)
class Agent:
    program: str
    pid: int
    start_ticks: int
    folder: str | None
    name: str
    conversation: Conversation | None
    reason: str | None  # Why the conversation is not known; None when it is.
    pane: str | None
    tmux_socket: str | None
    on_path: bool | None  # Whether its process finds `parlor-room`; None when its PATH cannot be read.


@dataclass(frozen=True)
class _Process:
    pid: int
    parent: int
    ticks: int
    uids: frozenset
    argv: tuple
    program: str | None


def _program(comm, argv):
    # A script with the name of an agent only starts it; the agent is its child.
    if argv and Path(argv[0]).name.lstrip("-") in SHELLS:
        return None
    return next((name for name in TITLES if command_matches(comm, argv, (name,))), None)


def _process(folder):
    """One process of a `/proc` folder, or None when it has ended or cannot be read."""
    try:
        # The command name may contain spaces or parentheses.
        fields = (folder / "stat").read_bytes().rsplit(b")", 1)[1].split()
        if fields[0] in (b"Z", b"X"):
            return None
        uids = next((line.split()[1:3] for line in (folder / "status").read_bytes().splitlines()
                     if line.startswith(b"Uid:")), ())
        comm = (folder / "comm").read_text(encoding="utf-8", errors="replace").strip()
        argv = tuple(os.fsdecode(part) for part in (folder / "cmdline").read_bytes().split(b"\0") if part)
        return _Process(int(folder.name), int(fields[1]), int(fields[19]), frozenset(map(int, uids)), argv,
                        _program(comm, argv))
    except (OSError, ValueError, IndexError):
        return None


def _processes(proc):
    try:
        folders = [entry for entry in proc.iterdir() if entry.name.isdecimal()]
    except OSError:
        return {}
    return {process.pid: process for process in map(_process, folders) if process}


def _ancestors(process, table):
    seen = {process.pid}
    while (process := table.get(process.parent)) and process.pid not in seen:
        seen.add(process.pid)
        yield process


def _folder(entry):
    try:
        return os.readlink(entry / "cwd").removesuffix(" (deleted)")
    except OSError:
        return None


def _environment(entry):
    try:
        rows = (entry / "environ").read_bytes().split(b"\0")
    except OSError:
        return None
    return {os.fsdecode(key): os.fsdecode(value) for key, _, value in (row.partition(b"=") for row in rows) if key}


def _finds_command(environment):
    if environment is None or "PATH" not in environment:
        return None
    # A relative part would be read from our folder, not from the one of the agent.
    parts = [part for part in environment["PATH"].split(os.pathsep) if os.path.isabs(part)]
    return shutil.which("parlor-room", path=os.pathsep.join(parts)) is not None


def _name(program, folder, taken):
    base = "".join(char for char in Path(folder or "").name if char.isprintable()).strip() or TITLES[program]
    base = base[0].upper() + base[1:]
    name, number = base, 1
    while name.casefold() in taken:
        number += 1
        name = f"{base} {number}"
    taken.add(name.casefold())
    return name


# Claude Code

def _small_json(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return None
            return json.loads(source.read(MAX_SESSION_FILE))
    except (OSError, ValueError, RecursionError):
        return None


def _project(home, folder):
    """The folder where Claude Code keeps the transcripts of one working folder, or None when it cannot be told."""
    name = re.sub(r"[^A-Za-z0-9]", "-", folder or "")
    return home / ".claude" / "projects" / name if 0 < len(name) <= MAX_PROJECT_NAME else None


def _claude_conversation(process, folder, home):
    record = _small_json(home / ".claude" / "sessions" / f"{process.pid}.json")
    if not isinstance(record, dict):
        return None, "Claude Code has no readable session file for this process"
    started = record.get("procStart")
    if type(started) not in (str, int) or str(started) != str(process.ticks):
        return None, "The session file is not of this process: its start time is another one"
    identifier = record.get("sessionId")
    if not isinstance(identifier, str) or not SESSION_ID.fullmatch(identifier):
        return None, "The session file names no session ID"
    cwd = record.get("cwd")
    project = _project(home, cwd if isinstance(cwd, str) and os.path.isabs(cwd) else folder)
    expected = project / f"{identifier}.jsonl" if project else None
    try:
        found = list((home / ".claude" / "projects").glob(f"*/{identifier}.jsonl"))
    except OSError:
        found = []
    if len(found) == 1:
        expected = found[0]
    elif found and expected not in found:
        return None, "More than one transcript has this session ID"
    if expected is None:
        return None, "The place of the transcript is not known"
    return Conversation(identifier, transcript=str(expected)), None


# The second way: the file that gets longer

def candidates(agent, home=None):
    """The transcripts that can be the one of this agent, for `grows`."""
    home = Path(home) if home else Path.home()
    if agent.program == "claude":
        folder, pattern = _project(home, agent.folder), "*.jsonl"
    elif agent.program == "agy":
        # The program does not document this place. A version that uses another one gives no candidate.
        folder, pattern = (home / ".gemini" / "antigravity-cli" / "brain",
                           "*/.system_generated/logs/transcript.jsonl")
    else:
        return []
    try:
        return sorted(folder.glob(pattern)) if folder else []
    except OSError:
        return []


def _size(path):
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        return 0  # A new conversation makes its file with the first word.
    except OSError:
        return None


def grows(candidates, seconds):
    """The one file of `candidates` that gets longer in this time; None when no file does, or more than one."""
    before = {path: _size(path) for path in candidates}
    time.sleep(seconds)
    longer = [path for path, size in before.items()
              if size is not None and (now := _size(path)) is not None and now > size]
    return longer[0] if len(longer) == 1 else None


# Codex

def _codex_socket(environment, home):
    own = (environment or {}).get("CODEX_HOME", "")
    base = Path(own) if os.path.isabs(own) else home / ".codex"
    return base / "app-server-control" / "app-server-control.sock"


def _threads(path):
    """The loaded threads of an app-server as (ID, folder), or None when it does not answer as expected. No call
    here loads, resumes or changes a thread."""
    number = 0

    def ask(method, params):
        nonlocal number
        number += 1
        channel.send({"id": number, "method": method, "params": params})
        deadline = time.monotonic() + APP_SERVER_SECONDS
        while True:
            message = channel.receive(deadline)
            if "method" in message or message.get("id") != number:
                continue
            if "error" in message:
                raise CodexRejected(f"Codex rejected {method}")
            if not isinstance(message.get("result"), dict):
                raise ValueError("Invalid result from app-server")
            return message["result"]

    threads, seen, cursor = [], set(), None
    try:
        with closing(UnixWebSocket(str(path))) as channel:
            ask("initialize", {
                "clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": client_version()},
                "capabilities": {"experimentalApi": True}})
            # The second half of the handshake: a notification, which has no answer.
            channel.send({"method": "initialized"})
            while len(seen) < MAX_THREADS:
                page = ask("thread/loaded/list", {"cursor": cursor} if cursor else {})
                rows = page.get("data")
                if not isinstance(rows, list):
                    return None
                new = [row for row in rows if isinstance(row, str) and row not in seen]
                for identifier in new:
                    seen.add(identifier)
                    try:
                        thread = ask("thread/read", {"threadId": identifier, "includeTurns": False}).get("thread")
                    except CodexRejected:
                        continue  # It was closed after the list was made.
                    if not isinstance(thread, dict) or thread.get("id") != identifier:
                        continue
                    source = thread.get("source")
                    if thread.get("parentThreadId") or (isinstance(source, dict) and "subAgent" in source):
                        continue  # An agent that an agent started.
                    if isinstance(thread.get("cwd"), str):
                        threads.append((identifier, thread["cwd"]))
                cursor = page.get("nextCursor")
                if not new or not isinstance(cursor, str) or not cursor:
                    break
    except (OSError, ValueError, RecursionError, CodexRejected):
        return None
    return threads


def _codex_conversation(process, folder, socket_path, threads, same_folder):
    if "--no-daemon" in process.argv:
        return None, "This Codex runs without its app-server"
    if threads is None:
        return None, "The app-server of Codex does not answer"
    here = [identifier for identifier, cwd in threads if cwd == folder]
    if not here:
        return None, "The app-server of Codex has no loaded thread in this folder"
    if len(here) > 1 or same_folder > 1:
        return None, "More than one Codex conversation is open in this folder"
    return Conversation(here[0], app_socket=str(socket_path)), None


# tmux

def ask_tmux(socket_path, *arguments):
    """The answer of one tmux command in bytes, or None. A command that only reads starts no server."""
    try:
        return subprocess.run([shutil.which("tmux") or "/usr/bin/tmux", "-S", str(socket_path), *arguments],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=TMUX_SECONDS, check=True).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _own_socket(path):
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid()


def _default_sockets():
    folder = Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.geteuid()}"
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _panes(sockets):
    """The live panes of these tmux servers: the first process of the pane -> (pane, socket)."""
    panes = {}
    for path in dict.fromkeys(map(str, sockets)):
        # Spaces, not tabs: tmux replaces a tab when the locale is not UTF-8.
        listing = ask_tmux(path, "list-panes", "-a", "-F", "#{pane_id} #{pane_pid} #{pane_dead}") \
            if _own_socket(path) else None
        for row in (listing or b"").decode("ascii", "replace").splitlines():
            fields = row.split()
            if len(fields) == 3 and re.fullmatch(r"%\d+", fields[0]) and fields[1].isdecimal() and fields[2] == "0":
                panes.setdefault(int(fields[1]), (fields[0], path))
    return panes


def agents(proc="/proc", home=None, tmux=None):
    """One record for each agent of this account, the oldest first. `tmux` lists the sockets of the tmux servers to
    ask; the default is the account's own folder of them. The server that an agent itself names is always asked."""
    proc, home = Path(proc), Path(home) if home else Path.home()
    table = _processes(proc)
    found = []
    for process in sorted(table.values(), key=lambda item: (item.ticks, item.pid)):
        if (process.program is None or process.uids != {os.geteuid()}
                or (process.program == "codex" and CODEX_SERVICES & set(process.argv[1:]))
                or any(parent.program for parent in _ancestors(process, table))):
            continue
        entry = proc / str(process.pid)
        folder, environment = _folder(entry), _environment(entry)
        # The number may have gone to another process while its files were read.
        now = _process(entry)
        if now is not None and now.ticks == process.ticks:
            found.append((process, folder, environment))

    sockets = list(_default_sockets() if tmux is None else tmux)
    # TMUX is "socket,server process,session".
    sockets += [environment["TMUX"].rsplit(",", 2)[0] for _, _, environment in found
                if environment and environment.get("TMUX")]
    panes = _panes(sockets) if found else {}

    codex = {process.pid: _codex_socket(environment, home)
             for process, _, environment in found if process.program == "codex"}
    threads = {path: _threads(path) for path in set(codex.values())}
    crowd = Counter((codex[process.pid], folder) for process, folder, _ in found if process.pid in codex)

    records, taken = [], set()
    for process, folder, environment in found:
        if process.program == "claude":
            conversation, reason = _claude_conversation(process, folder, home)
        elif process.program == "codex":
            path = codex[process.pid]
            conversation, reason = _codex_conversation(process, folder, path, threads[path], crowd[path, folder])
        else:
            conversation, reason = None, f"{TITLES[process.program]} does not say which conversation this process has"
        pane, socket_path = next((panes[item.pid] for item in (process, *_ancestors(process, table))
                                  if item.pid in panes), (None, None))
        records.append(Agent(process.program, process.pid, process.ticks, folder,
                             _name(process.program, folder, taken), conversation, reason, pane, socket_path,
                             _finds_command(environment)))
    return records
