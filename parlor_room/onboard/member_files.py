"""The folders of the linked agents, `~/.config/parlor-room/agents/<id>/` (docs/designs/first-install.md, section 4).

`join` makes one folder for each agent, and the member command, the helper, `leave`, `stop` and `doctor` find it here.
The member command imports this file for each call, so it imports little.

| File | What it is |
|---|---|
| `agent.json` | The ID, the program, the name and the working folder of the agent. Made once |
| `token` | The token of this agent alone. Made once |
| `member.json` | Its member file, with the process that runs the agent now as `owner_process` |
| `session.json` | The registration of its terminal, or the bridge settings of a Codex thread. The helper writes the process, the pane and the conversation that it proved after a restart, and `trial` while a relink is on trial |
| `helper.json` | What the helper is told, and the path of the link |
| `write.stopped`, `wake.stopped` | The stop files of the agent's owner |
| `write.enabled`, `wake.enabled` | The switches of an agent of another account than the page's |
| `permissions.json` | The settings file with the hook for permission requests, for a session that a user starts with it |
| `permissions.on` | The mark that the agent's owner turned the answers from the page on; without it they are off |
| `tag.json`, `rule.json` | What was set outside this folder, so that `leave` takes back that and nothing else |
"""

import contextlib
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from ..config_store import write_atomic
from .paths import owner_folder


MAX_FILE = 64 * 1024
MAX_STEPS = 64
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}")
POWERS = ("write", "wake")
PROCESS_KEYS = {"pid", "start_ticks"}


@dataclass(frozen=True)
class Record:
    """One agent as `join` noted it."""

    folder: Path
    id: str
    program: str
    name: str
    work: str  # its working folder

    def path(self, name):
        return self.folder / name

    def read(self, name):
        return read_private(self.folder / name) or {}

    @property
    def process(self):
        """The process of the last `join`, or None."""
        return checked_process(self.read("member.json").get("owner_process"))

    @property
    def link(self):
        """The path of its link while there is one, else None."""
        path = self.read("helper.json").get("link")
        if not isinstance(path, str) or os.path.basename(path) != f"{self.id}.json" or not os.path.lexists(path):
            return None
        return Path(path)

    def stopped(self, power):
        return os.path.lexists(self.path(f"{power}.stopped"))


def agents_folder():
    return owner_folder() / "agents"


# The process table.

def read_stat(pid, proc="/proc"):
    """The parent and the start ticks of a living process, or None."""
    try:
        # The command name may contain spaces or parentheses.
        fields = Path(proc, str(pid), "stat").read_bytes().rsplit(b")", 1)[1].split()
        return None if fields[0] in (b"Z", b"X") else (int(fields[1]), int(fields[19]))
    except (OSError, IndexError, ValueError):
        return None


def checked_process(value):
    """A process as the files name it, or None for any other form."""
    if (not isinstance(value, dict) or set(value) != PROCESS_KEYS
            or any(type(number) is not int or number <= 0 for number in value.values())):
        return None
    return value


def is_alive(process):
    """Whether this very process lives. Another one can have its number by now, and never its start time too."""
    found = None if process is None else read_stat(process["pid"])
    return found is not None and found[1] == process["start_ticks"]


def processes_above(pid=None, proc="/proc"):
    """`{number: start ticks}` of the process `pid` and those above it; without it, of what started this command."""
    pid, found = os.getppid() if pid is None else pid, {}
    while pid > 0 and pid not in found and len(found) < MAX_STEPS:
        seen = read_stat(pid, proc)
        if seen is None:
            break
        found[pid] = seen[1]
        pid = seen[0]
    return found


# The files.

def read_private(path):
    """The JSON object in a private file of this account, or None. A link and a pipe are never followed."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return None
            value = json.loads(source.read(MAX_FILE))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def make_once(path, text):
    """Make a private file with this text. One that is there stays as it is. The file appears whole or not at all, so a
    command that broke off leaves no empty token behind."""
    if os.path.lexists(path):
        return
    temporary = path.with_name(f".{path.name}-{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(text)
            target.flush()
            os.fsync(target.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def as_text(value):
    return json.dumps(value, indent=2) + "\n"


def is_private_folder(folder):
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077


@contextlib.contextmanager
def locked(wait=True):
    """Two commands at once would take one ID for two agents. `join` and `leave` wait for the lock, and hold it while
    they end or start the helper. So the helper asks with `wait` false for its own writes: a lock that is held is then
    a BlockingIOError, and the helper writes at its next look."""
    import fcntl  # Not on Windows, where the member command imports this file and refuses later.
    folder = agents_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not is_private_folder(folder):
        raise ValueError(f"{folder} must be a folder of this account with mode 0700")
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def put(path, value, ready=None):
    """Give a private file this content in one rename. `ready` is called right before the rename with the `stat` of the
    new file: a rename keeps its inode and its time of change, by which another file can name it."""
    if ready is None:
        write_atomic(path, as_text(value))
        return
    temporary = path.with_name(f".{path.name}-{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(as_text(value))
            target.flush()
            os.fsync(target.fileno())
        ready(os.stat(temporary))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


# The agents.

def private_folders():
    try:
        names = sorted(os.listdir(agents_folder()))
    except OSError:
        return []
    return [agents_folder() / name for name in names if IDENTIFIER.fullmatch(name)
            and is_private_folder(agents_folder() / name)]


def records():
    """Every agent that `join` made a folder for, by ID. A folder of another command has no `agent.json`."""
    found = []
    for folder in private_folders():
        fields = read_private(folder / "agent.json")
        values = [(fields or {}).get(key) for key in ("id", "program", "name", "folder")]
        if all(isinstance(value, str) and value for value in values) and values[0] == folder.name:
            found.append(Record(folder, *values))
    return found


def process_of(agent):
    return {"pid": agent.pid, "start_ticks": agent.start_ticks}


def matched(agents):
    """The record of each running agent (`find.Agent`) that has one, by process number, and no record twice. A record is
    of the agent whose process it names. After a new start it is of one with the same program in the same folder, when
    the noted process ended: first of the one that goes on with the same conversation."""
    free = sorted(records(), key=lambda record: (len(record.id), record.id))
    found = {}

    def same_process(agent, record):
        return record.process == process_of(agent)

    def same_place(agent, record):
        return (record.program, record.work) == (agent.program, agent.folder) and not is_alive(record.process)

    def same_conversation(agent, record):
        if agent.conversation is None or not same_place(agent, record):
            return False
        held = record.read("session.json")
        return (agent.conversation == held.get("thread")
                or os.path.realpath(agent.conversation) == held.get("transcript"))

    for is_its in (same_process, same_conversation, same_place):
        for agent in agents:
            record = None if agent.pid in found else next((record for record in free if is_its(agent, record)), None)
            if record is not None:
                found[agent.pid] = record
                free.remove(record)
    return found


def own_member_files():
    """The member files whose process is above this command."""
    above = processes_above()
    found = []
    for folder in private_folders():
        process = checked_process((read_private(folder / "member.json") or {}).get("owner_process"))
        if process is not None and above.get(process["pid"]) == process["start_ticks"]:
            found.append(folder / "member.json")
    return found


def member_file():
    """The member file for a command that names none: the one of the agent that runs it, else the one file of the account
    from before. A ValueError when neither says which agent asks."""
    found, usual = own_member_files(), owner_folder() / "member.json"
    if len(found) == 1:
        return str(found[0])
    if found:
        raise ValueError(f"{len(found)} agents above this command have a member file. Name one with --member FILE")
    if not os.path.lexists(usual):
        raise ValueError(f"No agent above this command has a member file, and {usual} does not exist. "
                         "Name one with --member FILE")
    return str(usual)
