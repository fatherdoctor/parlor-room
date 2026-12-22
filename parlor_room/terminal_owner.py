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


SESSION_OPTION = "@parlor_room_session"
PANE_LIST_FIELDS = ("pane_id", "pane_pid", "pane_dead", "session_name", SESSION_OPTION, "pane_current_command")
PANE_LIST_FORMAT = "\t".join(f"#{{{name}}}" for name in PANE_LIST_FIELDS)
PROVIDER_COMMANDS = {"claude": ("claude",), "gemini": ("agy", "gemini")}
SHELLS = frozenset({"sh", "bash", "dash", "ksh", "zsh"})
RUNTIME_WRAPPERS = frozenset({"node", "nodejs", "python", "python3", "env", "bun", "deno"})


def read_registration(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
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


class RegisteredGate(Gate):
    tag_option = "@parlor_room_owner"

    def __init__(self, config):
        if config.get("provider") not in ("claude", "gemini") or not isinstance(config.get("automatic"), dict):
            raise ValueError("Register one Claude or Gemini session with automatic prompt checks")
        if not isinstance(config.get("owner_tag"), str):
            raise ValueError("Configure a separate live owner tag")
        super().__init__({**config, "probe_tag": config["owner_tag"]})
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
        self.tmux_identity = self.socket_identity()
        endpoint_parent = self.endpoint.parent.stat()
        if (not self.tmux_identity or endpoint_parent.st_uid != self.uid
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

    def owner_current(self):
        if self.socket_identity() != self.tmux_identity:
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
                    and foreground_in_pane(pid, pane_pid, self.uid)):
                return pid, start_ticks
        return None

    def rediscover(self):
        """Find the unique live pane matching the registered owner and session identity."""
        sock_id = self.socket_identity()
        if not sock_id or not (self.session_name or self.session_id):
            return False
        try:
            tag = self.call("show-options", "-s", "-q", "-v", self.tag_option).decode().strip()
            if tag and tag != self.probe_tag:
                return False
            panes = self.list_panes()
        except (OSError, subprocess.SubprocessError):
            return False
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
            owner = self.pane_owner_process(pane_pid, row["pane_current_command"])
            if owner is None:
                continue
            matches.append((pane_id, pane_pid, pane_info[1], owner[0], owner[1], row["session_name"]))
        if len(matches) != 1:
            return False
        pane_id, pane_pid, pane_ticks, owner_pid, owner_ticks, found_session = matches[0]
        old_state = (self.pane, self.pane_pid, self.pane_ticks,
                     self.owner_pid, self.owner_ticks, self.tmux_identity, self.session_name)
        self.pane = pane_id
        self.pane_pid = pane_pid
        self.pane_ticks = pane_ticks
        self.owner_pid = owner_pid
        self.owner_ticks = owner_ticks
        self.tmux_identity = sock_id
        if self.session_name is None and found_session and found_session.isprintable() and "\t" not in found_session:
            self.session_name = found_session
        if not self.owner_current():
            (self.pane, self.pane_pid, self.pane_ticks,
             self.owner_pid, self.owner_ticks, self.tmux_identity, self.session_name) = old_state
            return False
        if not tag:
            try:
                self.call("set-option", "-s", self.tag_option, self.probe_tag)
            except (OSError, subprocess.SubprocessError):
                (self.pane, self.pane_pid, self.pane_ticks,
                 self.owner_pid, self.owner_ticks, self.tmux_identity, self.session_name) = old_state
                return False
        self.automatic["pane_pid"] = pane_pid
        self.automatic["pane_start_ticks"] = pane_ticks
        self.generation = secrets.token_hex(16)
        audit("gate_rediscover", "accepted")
        return True

    def status(self):
        result = super().status()
        if result.get("available"):
            result["owner_process"] = {"pid": self.owner_pid, "start_ticks": self.owner_ticks}
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registration", type=Path)
    gate = RegisteredGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current() and not gate.rediscover():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
