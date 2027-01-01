"""The Codex bridge and the consent of the owner of its thread."""

import json
import os
from pathlib import Path

from .. import codex_read_bridge as bridge
from ..audit import audit
from ..config_store import write_atomic
from ..permission_relay import separated
from . import find, member_files
from .claude_permissions import MARK


class CodexHelper:
    """The Codex side of the helper. A thread has no terminal gate or transcript."""

    def open_bridge(self, session):
        """The bridge connects on its own, even when the agent is away at startup."""
        self.caller_uid = session["caller_uid"]
        self.read_socket = session["read_socket"]
        self.switches = {"write": session.get("send_enable_file"), "wake": session.get("wake_enable_file")}
        self.make_socket_folder(self.read_socket)
        server = bridge.open_bridge(session, send_switch=lambda: self.allowed("write"), wake_switch=self.wake_allowed,
                                    approvals_switch=self.approvals_switch)
        self.adapter = server.adapter
        self.thread = (session.get("thread"), session.get("app_socket"))
        self.add(server, self.read_socket)

    def approvals_switch(self):
        return separated(self.caller_uid, os.geteuid()) and os.path.lexists(self.folder / MARK)

    def renew_codex_link(self):
        """Keep the other fields of the joined thread intact. Retry on the next look if join or leave holds the lock."""
        try:
            with self.files():
                target = self.told.get("link")
                if not isinstance(target, str) or os.path.basename(target) != f"{self.id}.json":
                    return
                row = self.read_link(target)
                if not row or row.get("provider") != "codex" or row.get("read_socket") != self.read_socket:
                    return
                wanted = dict(row)
                if row.get("send") is True and self.approvals_switch():
                    wanted["approvals"] = True
                else:
                    wanted.pop("approvals", None)
                if wanted != row:
                    write_atomic(target, json.dumps(wanted, indent=2) + "\n", mode=0o640)
                    audit("helper_follow", "linked")
        except (OSError, ValueError):
            return

    def look_codex(self):
        """True while the process of `member.json` lives. When it ended: the one agent that `find.agents` gives for
        this thread and this app-server socket is the same thread in a new process, and `member.json` gets that
        process. `find` names a thread only when one process and one thread have the folder. In every other case
        nothing is written."""
        held = member_files.read_private(self.member_file) or {}
        if member_files.is_alive(member_files.checked_process(held.get("owner_process"))):
            return True
        found = [agent for agent in find.agents() if agent.program == "codex"
                 and (agent.conversation, agent.app_socket) == self.thread]
        if len(found) != 1:
            return False
        try:
            with self.files():
                held = member_files.read_private(self.member_file)
                if held is None:
                    return False
                if member_files.is_alive(member_files.checked_process(held.get("owner_process"))):
                    return True  # `join` wrote it while this look searched.
                process = member_files.process_of(found[0])
                if not member_files.is_alive(process):
                    return False
                member_files.put(Path(self.member_file), {**held, "owner_process": process})
        except (OSError, ValueError):
            return False
        audit("helper_relink", "member")
        return True
