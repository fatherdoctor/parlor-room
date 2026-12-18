"""Input endpoint owned by one registered Claude or Gemini session."""

import argparse
import json
import os
import stat
from pathlib import Path

from .terminal_gate import Gate, serve


def read_registration(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("The owner registration must be an owner-only file")
        return json.load(source)


def process_identity(pid, uid):
    try:
        entry = Path("/proc") / str(pid)
        if entry.stat().st_uid != uid:
            return None
        fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] not in ("Z", "X"):
            return int(fields[1]), int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    return None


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
        self.uid = os.geteuid()
        self.tmux_identity = self.socket_identity()
        endpoint_parent = self.endpoint.parent.stat()
        if (not self.tmux_identity or endpoint_parent.st_uid != self.uid
                or stat.S_IMODE(endpoint_parent.st_mode) & 0o027):
            raise ValueError("Use an owner-controlled endpoint directory and tmux socket")

    def socket_identity(self):
        try:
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
                return identity[1] == self.pane_ticks and process_identity(self.owner_pid, self.uid) == owner
            parent = identity[0]
            if parent <= 1 or parent == pid:
                return False
            pid = parent
            identity = process_identity(pid, self.uid)
            if identity is None:
                return False
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registration", type=Path)
    gate = RegisteredGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
