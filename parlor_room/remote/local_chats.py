"""Read bounded snapshots of explicitly registered local sessions."""

import os
import stat
from pathlib import Path

from .. import files, registry
from ..codex_read_bridge import CodexBridgeAdapter
from ..transcript import TranscriptAdapter
from . import protocol


class LocalChats:
    send = False
    providers = registry.PROVIDERS
    inside = registry.Grant.inside

    def __init__(self, folder, roots):
        self.dir = Path(folder) / "registrations"
        self.uid = os.geteuid()
        if not 1 <= len(roots) <= 8:
            raise ValueError("Choose one to eight local roots")
        self.roots = tuple(registry.absolute(os.fspath(root), "A local root") for root in roots)
        self.adapters = {}  # registration ID -> (its checked row, the adapter of that row), the last read one last

    def adapter(self, identifier, row):
        """The one adapter of a binding, which keeps what it read before. A registration that changed gets a new one.
        The one that was not read for the longest time goes when there are more than one connector can bind."""
        held = self.adapters.pop(identifier, None)
        if held is None or held[0] != row:
            if row["provider"] == "codex":
                made = CodexBridgeAdapter(row["read_socket"], self.uid)
            else:
                made = TranscriptAdapter(row["transcript"], provider=row["provider"],
                                         owner_uid=self.uid, owner_process=row["owner_process"])
            held = (row, made)
        self.adapters[identifier] = held
        while len(self.adapters) > protocol.MAX_CHATS_PER_GRANT:
            del self.adapters[next(iter(self.adapters))]
        return held[1]

    def registration(self, identifier):
        if not isinstance(identifier, str) or not registry.LINK_ID.fullmatch(identifier):
            raise ValueError("Invalid local registration ID")
        info = os.stat(self.dir, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != self.uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Registrations need a private folder owned by this account")
        data = registry.read_file(self, self.dir / (identifier + ".json"))
        if data is None:
            raise ValueError("Local registration unavailable")
        raw = protocol.parse_body(data, registry.MAX_FILE)
        if raw.get("id") != identifier or any(key in raw for key in registry.ROOM_KEYS):
            raise ValueError("Choose a read-only local registration")
        row = registry.verify(self, raw)
        if row["provider"] != "codex" and not row.get("owner_process"):
            raise ValueError("The registration needs a live owner process")
        return row

    def read(self, binding):
        try:
            try:
                row = self.registration(binding["local_id"])
            except (OSError, ValueError):
                self.adapters.pop(binding["local_id"], None)  # what it read goes with its registration
                raise
            if row["provider"] != binding["provider"]:
                raise ValueError("The registered provider changed")
            result = self.adapter(binding["local_id"], row).snapshot()
            if self.registration(binding["local_id"]) != row:
                raise ValueError("The registration changed during the read")
            events = []
            for event in result["events"][-protocol.MAX_EVENTS:]:
                # The path of a file stays on this host.
                if event.get("role") == "user" and (found := files.shown(event.get("text"))):
                    event = {**event, "text": found[0]}
                if event.get("kind") != "picture":
                    try:
                        events.append(protocol.project_event(event))
                    except protocol.Refused:
                        continue
            phase = result.get("phase")
            shown = protocol.project_snapshot({"events": events, "status": result["status"],
                                               "phase": phase if phase in ("idle", "busy") else None})
            return True, shown
        except (OSError, ValueError, RuntimeError, KeyError, protocol.Refused):
            return False, {"events": [], "status": "Local session unavailable"}
