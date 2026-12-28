"""Input endpoint owned by one registered Claude or Gemini session."""

import argparse
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path

from .audit import audit
from .terminal_gate import Gate, serve
from .transcript import is_written


# The numbers of docs/designs/relink-after-a-restart.md, section 3. They stand here and in no other place.
LOOK_SECONDS = 10  # between two looks of a helper at its session, and of the page at a helper
AWAY_LOOK_SECONDS = 2  # between two looks of a helper in the first 60 seconds that its session is away
LOST_SECONDS = 90  # after so long the row says that the session did not come back
END_WAIT_SECONDS = 20  # the longest wait for the end of an old app-server
STARTS = 5  # the starts of one helper in 300 seconds

# The words of `RegisteredGate.search` (section 4 of that design). Only `found` is a yes.
FOUND = "found"
NO_NAME = "no_name"  # the registration names no session
NONE = "none"  # no pane fits
TWO = "two"  # more than one pane fits
OTHER_CONVERSATION = "other_conversation"  # the process that fits runs another conversation
TMUX_RESTARTED = "tmux_restarted"  # the server is a new one, and the gate may not set its tag
NO_RECEIPT = "no_receipt"  # the one input of a trial got no receipt
SEARCH_WORDS = (FOUND, NO_NAME, NONE, TWO, OTHER_CONVERSATION, TMUX_RESTARTED, NO_RECEIPT)

# The words of a trial, beside None.
OPEN = "open"
USED = "used"

SESSION_OPTION = "@parlor_room_session"
PANE_LIST_FIELDS = ("pane_id", "pane_pid", "pane_dead", "session_name", SESSION_OPTION, "pane_current_command")
PANE_LIST_FORMAT = "\t".join(f"#{{{name}}}" for name in PANE_LIST_FIELDS)
PROVIDER_COMMANDS = {"claude": ("claude",), "gemini": ("agy", "gemini")}
SHELLS = frozenset({"sh", "bash", "dash", "ksh", "zsh"})
RUNTIME_WRAPPERS = frozenset({"node", "nodejs", "python", "python3", "env", "bun", "deno"})


# The bits a registration file may not set: execute for anyone, and any access for group or others. The owner may
# read and write as it likes, so 0400 and 0600 both pass; a mode with anything for group or others, or with any
# execute bit, does not. The special bits (0o7000) pass too on purpose: they grant no access and never apply to
# this file, which is read by its owner and never run.
OWNER_ONLY_MASK = 0o177


def read_registration(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & OWNER_ONLY_MASK):
            raise ValueError("The owner registration must be an owner-only file")
        return json.load(source)


def process_stat(pid, uid):
    """Return (ppid, pgrp, tty_nr, tpgid, start_ticks) for a live process owned by uid."""
    try:
        entry = Path("/proc") / str(pid)
        if entry.stat().st_uid != uid:
            return None
        fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] not in ("Z", "X"):
            return int(fields[1]), int(fields[2]), int(fields[4]), int(fields[5]), int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    return None


def process_identity(pid, uid):
    info = process_stat(pid, uid)
    return (info[0], info[4]) if info is not None else None


def foreground_in_pane(pid, pane_pid, uid):
    """Return True when pid owns the foreground process group on pane_pid's terminal."""
    info = process_stat(pid, uid)
    pane = process_stat(pane_pid, uid)
    if info is None or pane is None:
        return False
    _, pgrp, tty_nr, tpgid, _ = info
    pane_tty = pane[2]
    return pane_tty > 0 and tty_nr == pane_tty and tpgid > 0 and pgrp == tpgid


def process_command(pid, uid):
    try:
        entry = Path("/proc") / str(pid)
        if entry.stat().st_uid != uid:
            return None
        comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        raw = (entry / "cmdline").read_bytes()
        argv = [part.decode("utf-8", errors="replace") for part in raw.split(b"\x00") if part]
        return comm, argv
    except OSError:
        return None


def process_folder(pid, uid):
    """The working folder of a live process owned by uid, or None."""
    try:
        entry = Path("/proc") / str(pid)
        if entry.stat().st_uid != uid:
            return None
        folder = os.readlink(entry / "cwd")
    except OSError:
        return None
    return folder if folder.startswith("/") else None


def command_matches(comm, argv, allowed):
    wanted = {name.casefold() for name in allowed if isinstance(name, str) and name.strip()}
    if not wanted:
        return False
    if isinstance(comm, str) and comm.strip().casefold() in wanted:
        return True
    if not argv:
        return False
    first = Path(argv[0]).name.casefold()
    if first in wanted:
        return True
    if first in RUNTIME_WRAPPERS:
        for arg in argv[1:4]:
            if arg.startswith("-"):
                continue
            if Path(arg).name.casefold() in wanted:
                return True
            break
    return False


def pane_descendants(pane_pid, uid):
    """Return live (pid, start_ticks, depth) entries in pane_pid's tree owned by uid."""
    root = process_identity(pane_pid, uid)
    if root is None:
        return []
    identities = {pane_pid: root}
    children = {}
    try:
        for name in os.listdir("/proc"):
            if not name.isdecimal():
                continue
            pid = int(name)
            info = process_identity(pid, uid)
            if info is None:
                continue
            identities[pid] = info
            children.setdefault(info[0], []).append(pid)
    except OSError:
        return [(pane_pid, root[1], 0)]
    found = []
    queue = [(pane_pid, 0)]
    seen = {pane_pid}
    while queue:
        pid, depth = queue.pop(0)
        info = identities.get(pid)
        if info is not None:
            found.append((pid, info[1], depth))
        if depth >= 32:
            continue
        for child in children.get(pid, ()):
            if child not in seen:
                seen.add(child)
                queue.append((child, depth + 1))
    return found


def _session_field(value, what):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or "\t" in value:
        raise ValueError(f"{what} must be a non-empty printable string")
    return value


class Trial:
    """The state of a relink that no record of the program proved. It has one word: None, `open` after the relink,
    `used` right before the paste of the first input after it. The receipt of that input gives None, and a paste that
    certainly typed nothing gives `open` again. A `used` that stays is the end: the input got no receipt, and nothing
    more is typed until a new registration.

    `changed`, when there is one, is called with the new word at each change. Both gates of one agent hold one
    object, so the two together type one line. `typing` is true only between the paste and its answer, in the
    process that pastes: a `used` that is loaded from a file is one whose receipt did not come."""

    def __init__(self, word=None, changed=None):
        self.word = word
        self.changed = changed
        self.typing = False

    def set(self, word):
        if word != self.word:
            self.word = word
            if self.changed is not None:
                self.changed(word)

    def begin(self):
        self.typing = True
        self.set(USED)

    def end(self, word):
        self.set(word)
        self.typing = False

    @property
    def failed(self):
        return self.word == USED and not self.typing


class RegisteredGate(Gate):
    tag_option = "@parlor_room_owner"
    # What the gate cannot know. Whoever makes the gate sets them; with None the proof that needs one is left out.
    # The folder in which the registered process works: a found process must work there too.
    work_folder = None
    # A function of a PID and its start ticks. True: the program's own record of that process names the registered
    # transcript. False: it names another conversation. None: there is no record.
    same_conversation = None
    # True when `join` itself made the owner tag for this socket. Only then the gate sets it on a new server.
    own_tag = None
    # What a relink changes, and what `take_back` puts back.
    LINK = ("pane", "pane_pid", "pane_ticks", "owner_pid", "owner_ticks", "tmux_identity", "session_name")

    def __init__(self, config):
        if config.get("provider") not in ("claude", "gemini") or not isinstance(config.get("automatic"), dict):
            raise ValueError("Register one Claude or Gemini session with automatic prompt checks")
        if not isinstance(config.get("owner_tag"), str):
            raise ValueError("Configure a separate live owner tag")
        super().__init__({**config, "probe_tag": config["owner_tag"]})
        # The word of the last search that said no, and None while the session is there.
        self.away = None
        self.trial = Trial()
        self.tried = False  # this gate pasted the one input of the trial, and its answer is not there yet
        self.relinked_from = None
        owner = config.get("owner_process")
        pane_ticks = self.automatic.get("pane_start_ticks")
        if (not isinstance(owner, dict) or any(type(owner.get(key)) is not int or owner[key] <= 0
                                               for key in ("pid", "start_ticks"))
                or type(pane_ticks) is not int or pane_ticks <= 0):
            raise ValueError("Register the pane and provider process identities")
        self.owner_pid = owner["pid"]
        self.owner_ticks = owner["start_ticks"]
        self.pane_pid = self.automatic["pane_pid"]
        self.pane_ticks = pane_ticks
        self.session_name = _session_field(
            config.get("session_name") if "session_name" in config else self.automatic.get("session_name"),
            "The session name",
        )
        self.session_id = _session_field(
            config.get("session_id") if "session_id" in config else self.automatic.get("session_id"),
            "The session id",
        )
        raw_commands = (config.get("owner_commands") if "owner_commands" in config
                        else self.automatic.get("owner_commands"))
        if raw_commands is None:
            self.owner_commands = PROVIDER_COMMANDS[self.provider]
        else:
            if (not isinstance(raw_commands, (list, tuple)) or not raw_commands
                    or any(not isinstance(item, str) or not item.strip() or not item.isprintable()
                           for item in raw_commands)):
                raise ValueError("Configure valid owner command names")
            self.owner_commands = tuple(raw_commands)
        self.uid = os.geteuid()
        # After a reboot nothing lies at the path: the session is away, and the gate has no socket identity.
        self.tmux_identity = self.socket_identity()
        endpoint_parent = self.endpoint.parent.stat()
        if ((not self.tmux_identity and not self.socket_absent()) or endpoint_parent.st_uid != self.uid
                or stat.S_IMODE(endpoint_parent.st_mode) & 0o027):
            raise ValueError("Use an owner-controlled endpoint directory and tmux socket")
        if self.session_name is None and self.owner_current():
            try:
                name = self.call("display-message", "-p", "-t", self.pane, "#{session_name}").decode("utf-8", errors="replace").strip()
                if name and name.isprintable() and "\t" not in name:
                    self.session_name = name
            except (OSError, subprocess.SubprocessError):
                pass

    def socket_identity(self):
        try:
            parent = self.tmux_socket.parent.stat()
            if parent.st_uid != self.uid or stat.S_IMODE(parent.st_mode) & 0o022:
                return None
            info = self.tmux_socket.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == self.uid:
                return info.st_dev, info.st_ino
        except OSError:
            pass
        return None

    def socket_absent(self):
        """True when nothing lies at the path of the tmux socket. A folder that is there belongs to this account
        and no other can write in it; a file of a wrong kind or owner is not "nothing"."""
        try:
            self.tmux_socket.lstat()
        except FileNotFoundError:
            try:
                parent = self.tmux_socket.parent.stat()
            except FileNotFoundError:
                return True
            except OSError:
                return False
            return parent.st_uid == self.uid and not stat.S_IMODE(parent.st_mode) & 0o022
        except OSError:
            pass
        return False

    def owner_current(self):
        """True while the registered process is in front of the registered pane, and no trial has failed."""
        return not self.trial.failed and self.owner_there()

    def owner_there(self):
        # Two missing identities are not equal: a gate that was made with no socket has no session.
        identity = self.socket_identity()
        if identity is None or identity != self.tmux_identity:
            return False
        owner = process_identity(self.owner_pid, self.uid)
        if owner is None or owner[1] != self.owner_ticks:
            return False
        pid, identity = self.owner_pid, owner
        for _ in range(32):
            if pid == self.pane_pid:
                return (identity[1] == self.pane_ticks
                        and foreground_in_pane(self.owner_pid, self.pane_pid, self.uid)
                        and process_identity(self.owner_pid, self.uid) == owner)
            parent = identity[0]
            if parent <= 1 or parent == pid:
                return False
            pid = parent
            identity = process_identity(pid, self.uid)
            if identity is None:
                return False
        return False

    def list_panes(self):
        output = self.call("list-panes", "-a", "-F", PANE_LIST_FORMAT).decode("utf-8", errors="replace")
        panes = []
        for line in output.splitlines():
            parts = line.split("\t")
            if len(parts) == len(PANE_LIST_FIELDS):
                panes.append(dict(zip(PANE_LIST_FIELDS, parts, strict=True)))
        return panes

    def pane_owner_process(self, pane_pid, pane_command=""):
        for pid, start_ticks, _ in pane_descendants(pane_pid, self.uid):
            cmd = process_command(pid, self.uid)
            if (cmd is not None and command_matches(cmd[0], cmd[1], self.owner_commands)
                    and foreground_in_pane(pid, pane_pid, self.uid)
                    and (self.work_folder is None
                         or process_folder(pid, self.uid) == os.fspath(self.work_folder))):
                return pid, start_ticks
        return None

    # The search for a session that started again (docs/designs/relink-after-a-restart.md, section 4).

    def rediscover(self):
        """True when `search` found the session again."""
        return self.search() == FOUND

    def search(self):
        """Look for the registered session and take what the seven proofs allow: one of `SEARCH_WORDS`. The word
        of a no stays in `away`."""
        word = self.search_guard() or self.proofs()
        if word == FOUND:
            self.relinked()
        self.away = None if word == FOUND else word
        return word

    def search_guard(self):
        """The word of a search that may not start, or None. A trial that failed stays failed. With no file,
        nothing says that another process goes on with this conversation (`Gate.find_again`)."""
        if self.trial.failed:
            return NO_RECEIPT
        if not is_written(self.transcript):
            return NONE
        return None

    def relinked(self):
        """What a gate class does for the process that `search` just took."""

    def link(self):
        return tuple(getattr(self, name) for name in self.LINK)

    def set_link(self, state):
        for name, value in zip(self.LINK, state, strict=True):
            setattr(self, name, value)
        self.automatic["pane_pid"] = self.pane_pid
        self.automatic["pane_start_ticks"] = self.pane_ticks

    def ask_conversation(self, pid, start_ticks):
        """The answer of `same_conversation` for one process: True, False, or None for no record and no function."""
        if self.same_conversation is None:
            return None
        try:
            answer = self.same_conversation(pid, start_ticks)
        except (OSError, ValueError):
            return None
        return answer if answer is True or answer is False else None

    def proofs(self):
        """The seven proofs. Proof 1, the account, is in each read of a process. No proof reads the screen."""
        # 3: the session name, or the session's own option.
        if not (self.session_name or self.session_id):
            return NO_NAME
        # 2: the socket at the registered path. 4: the owner tag of the server.
        sock_id = self.socket_identity()
        if not sock_id:
            return NONE
        try:
            tag = self.call("show-options", "-s", "-q", "-v", self.tag_option).decode().strip()
            if tag and tag != self.probe_tag:
                return NONE
            panes = self.list_panes()
        except (OSError, subprocess.SubprocessError):
            return NONE
        matches = []
        for row in panes:
            pane_id = row["pane_id"]
            if not re.fullmatch(r"%\d+", pane_id) or row["pane_dead"] != "0":
                continue
            if not row["pane_pid"].isdecimal():
                continue
            pane_pid = int(row["pane_pid"])
            if pane_pid <= 0:
                continue
            if self.session_id and row[SESSION_OPTION] != self.session_id:
                continue
            if self.session_name and row["session_name"] != self.session_name:
                continue
            pane_info = process_identity(pane_pid, self.uid)
            if pane_info is None:
                continue
            # 5: the program, in front of the terminal of that pane, and its working folder.
            owner = self.pane_owner_process(pane_pid, row["pane_current_command"])
            if owner is None:
                continue
            matches.append((pane_id, pane_pid, pane_info[1], owner[0], owner[1], row["session_name"]))
        # 7: exactly one fits. With two, none is taken: there is no "the newest wins".
        if not matches:
            return NONE
        if len(matches) > 1:
            return TWO
        pane_id, pane_pid, pane_ticks, owner_pid, owner_ticks, found_session = matches[0]
        # 6: the conversation, by the program's own record of exactly this process.
        answer = self.ask_conversation(owner_pid, owner_ticks)
        if answer is False:
            # A search on the process of an open trial is a look too: its relink goes back.
            if self.trial.word == OPEN and (owner_pid, owner_ticks) == (self.owner_pid, self.owner_ticks):
                self.take_back(OTHER_CONVERSATION)
            return OTHER_CONVERSATION
        # 2 and 4 for a server that started again: its tag is gone, or its socket is a new file. The gate takes
        # the new socket and sets the tag only where `join` made the tag and a record proves the conversation.
        restarted = not tag or sock_id != self.tmux_identity
        if restarted and not (self.own_tag is True and answer is True):
            return TMUX_RESTARTED
        old_state = self.link()
        # One tmux question that failed is enough for a search, and then it can find the process that is linked already.
        moved = (owner_pid, owner_ticks) != (self.owner_pid, self.owner_ticks)
        name = self.session_name
        if name is None and found_session and found_session.isprintable() and "\t" not in found_session:
            name = found_session
        self.set_link((pane_id, pane_pid, pane_ticks, owner_pid, owner_ticks, sock_id, name))
        if not self.owner_there():
            self.set_link(old_state)
            return NONE
        if not tag:
            try:
                self.call("set-option", "-s", self.tag_option, self.probe_tag)
            except (OSError, subprocess.SubprocessError):
                self.set_link(old_state)
                return TMUX_RESTARTED
        if moved:
            self.relinked_from = old_state
        # A relink sends nothing: every draft and receipt of the old process ends, and so does the last look.
        self.generation = secrets.token_hex(16)
        self.look = None
        self.pressed = None
        # Without a record the relink is on trial; the process that was linked already keeps its word. So does an input
        # of the other gate, on its way or without its receipt: only the receipt ends `used`.
        if self.trial.word != USED and (moved or answer is True):
            self.trial.set(None if answer is True else OPEN)
        audit("gate_rediscover", "accepted")
        return FOUND

    # The trial of a relink that no record proved.

    def proven(self):
        """While the trial is open, ask the record of the linked process again: a new process writes it a moment
        after its start. True ends the trial. False takes the relink back, and then the answer here is False."""
        if self.trial.word != OPEN or self.trial.typing or not self.owner_there():
            return True
        answer = self.ask_conversation(self.owner_pid, self.owner_ticks)
        if answer is True:
            self.trial.set(None)
        elif answer is False:
            self.take_back(OTHER_CONVERSATION)
            return False
        return True

    def take_back(self, word):
        """Undo the relink: the gate has no session again, and `away` says why. The trial stays open, so the
        other gate of the agent asks the record at its next look too."""
        if self.relinked_from is not None:
            self.set_link(self.relinked_from)
            self.relinked_from = None
        else:
            # This gate was made for the process, with a trial that was open already. No process starts at tick 0.
            self.owner_ticks = 0
        self.generation = secrets.token_hex(16)
        self.look = None
        self.pressed = None
        self.away = word
        audit("gate_rediscover", "taken_back", code=word)

    def inspect(self, *, status=False, **how):
        if not (status and self.status_read_only):
            self.proven()
        return super().inspect(status=status, **how)

    def verify_submission(self):
        """On trial a send is taken only when the screen shows an idle session: a line that waits in the queue of
        a busy one has no record yet, so it could not be the receipt."""
        if self.trial.word is not None:
            reason, _ = self.inspect()
            if self.trial.word is not None and reason != "ready":
                return None
        return super().verify_submission()

    def before_paste(self):
        if self.trial.word == OPEN:
            self.tried = True
            self.trial.begin()

    def nothing_pasted(self):
        if self.tried:
            self.tried = False
            self.trial.end(OPEN)

    def trial_over(self, receipt):
        """The end of an input that this gate typed on trial. Without its receipt the word stays `used`."""
        if not self.tried:
            return
        self.tried = False
        if receipt:
            self.trial.end(None)
        else:
            self.trial.end(USED)
            self.away = NO_RECEIPT
            audit("gate_trial", NO_RECEIPT)

    def send(self, request, uid):
        try:
            sent = super().send(request, uid)
        except Exception:
            self.trial_over(False)
            raise
        self.trial_over(sent is True)
        return sent

    def status(self):
        result = super().status()
        if result.get("available"):
            self.away = None
            result["owner_process"] = {"pid": self.owner_pid, "start_ticks": self.owner_ticks}
        else:
            if self.trial.failed:
                self.away = NO_RECEIPT
            if self.away is not None:
                result["away"] = self.away
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registration", type=Path)
    gate = RegisteredGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current() and not gate.find_again():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
