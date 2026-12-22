"""Read-only observation state machine for the Windows Claude Code gate (#17).

Synthetic observation only: a native Windows verifier must supply every sample
(named-pipe peer identity, reparse-safe path check, prompt state, and bounded
transcript snapshot bytes). Fails closed on any mismatch or non-status action.
"""
import json
from dataclasses import dataclass

from parlor_room.transcript import claude_receipt_text

MAX_SNAPSHOT_BYTES = 65536


@dataclass(frozen=True)
class Binding:
    pid: int
    started: int
    sid: str
    generation: str
    file_id: str
    session: str


class Observer:
    def __init__(self):
        self.bound = None
        self.tail = self.partial = b""
        self.count = 0
        self.proven = False  # a row of this session was read
        self.invalid = False

    def sample(self, registrations, peer, safe_path, prompt, snapshot, audit, action="status"):
        try:
            return self._sample(registrations, peer, safe_path, prompt, snapshot, audit, action)
        except (TypeError, AttributeError):  # a sample of a wrong type is a fault, as any other
            self.invalid = True
            return "unavailable"

    def _sample(self, registrations, peer, safe_path, prompt, snapshot, audit, action):
        if peer != "verified":
            audit("peer_refused")
            return "unavailable"
        if self.invalid or action != "status":
            return "unavailable"
        if prompt == "exited" or len(registrations) != 1 or safe_path is not True:
            self.invalid = True
            return "unavailable"
        key = registrations[0]
        if (
            not isinstance(key, Binding)
            or not all(vars(key).values())
            or self.bound not in (None, key)
        ):
            self.invalid = True
            return "unavailable"
        self.bound = key
        try:
            data = snapshot(MAX_SNAPSHOT_BYTES + 1)
            if len(data) > MAX_SNAPSHOT_BYTES or not data.startswith(self.tail + self.partial):
                raise ValueError
            complete, sep, partial = data[len(self.tail):].rpartition(b"\n")
            if sep:
                for line in complete.split(b"\n"):
                    if line.endswith(b"\r"):
                        line = line[:-1]
                    if not line:
                        continue
                    row = json.loads(line.decode("utf8"))
                    if not isinstance(row, dict) or row.get("sessionId") != key.session:
                        raise ValueError
                    self.proven = True
                    if claude_receipt_text(row):
                        self.count += 1
            self.tail = data[: len(data) - len(partial)]
            self.partial = partial
        except (OSError, ValueError, RecursionError):
            self.invalid = True
            return "unavailable"
        return "ready" if self.proven and not partial and prompt == "empty_idle" else "unavailable"
