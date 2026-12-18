"""Live input for one registered Claude Code session: send and native queue.

The owner registers the live session with a reviewed screen profile. This
module adds the Claude rules to the registered owner gate:

- Send pastes one literal line. During a turn it is accepted only when the
  registration says Claude queues typed input. Claude Code then records it
  either mid-turn (a queued_command attachment) or as a user record after the
  active reply; the receipt stays unconfirmed until one of them appears.
- Browser Stop is unsupported. A terminal Escape carries no turn ID, so
  a transcript check cannot bind it to the named turn at dispatch.
- Queue edit, remove, Send now and steer stay off. Claude Code shows queued
  input on screen only, with no identity the gate could match to the same
  item, so the gate cannot prove that a change would reach the right one.
"""

import argparse
import json
import os
import re
import socketserver
import stat
import subprocess
import time
from pathlib import Path

from .audit import audit
from .local_socket import peer_uid
from .messages import MAX_JSON
from .terminal_gate import DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .transcript import MAX_TAIL, claude_hidden, claude_user_text, matches_receipt


TURN_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
# Controls whose target the Claude terminal cannot identify.
UNSUPPORTED = ("stop", "edit", "delete", "run", "steer")


def record_text(row):
    """The plain text of a Claude user record, including provider notices."""
    if not isinstance(row, dict) or claude_hidden(row) or row.get("type") != "user":
        return None
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text"):
        content = content[0].get("text")
    return content if isinstance(content, str) else None


def turn_prompt(row):
    """Recognize operator text or image input without changing receipt matching."""
    if claude_user_text(row) is not None:
        return True
    if claude_hidden(row) or row.get("type") != "user":
        return False
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image":
            return True
        part = {**row, "message": {**message, "content": [block]}}
        if claude_user_text(part) is not None:
            return True
    return False


class ClaudeGate(RegisteredGate):
    def __init__(self, config):
        if config.get("provider") != "claude":
            raise ValueError("Register one Claude session")
        super().__init__(config)
        profiles = self.automatic["profiles"]
        phases = set()
        for line, reviewed in profiles.items():
            if (not isinstance(line, str) or not line.strip() or not isinstance(reviewed, dict)
                    or reviewed.get("phase") not in ("idle", "busy")
                    or not isinstance(reviewed.get("composer"), dict)):
                raise ValueError("Each reviewed Claude profile needs a status line, a phase and a composer")
            phases.add(reviewed["phase"])
        if "idle" not in phases or (self.automatic["queues_while_busy"] and "busy" not in phases):
            raise ValueError("Review an idle profile, and a busy profile before queued input")
        stop = self.automatic.get("stop")
        if stop is not None:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.startswith("[") and item.isprintable()
                               for item in prefixes)
                    or "busy" not in phases):
                raise ValueError("Interrupt history needs a busy profile and reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)
        else:
            self.interrupt_prefixes = ()
        # Messages pasted during a turn whose user record has not appeared yet.
        self.pending = []

    # The transcript

    def open_transcript(self, request):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        source = os.fdopen(os.open(self.transcript, flags), "rb")
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or (
                request is not None and request.get("transcript") != f"{info.st_dev}:{info.st_ino}"):
            source.close()
            return None
        return source

    def rows(self, source, start=None):
        """Complete JSON rows from start (default: the bounded tail) to the end."""
        size = os.fstat(source.fileno()).st_size
        tail = start is None
        if tail:
            start = max(0, size - MAX_TAIL)
        source.seek(start)
        lines = source.read(min(max(size - start, 0), MAX_TAIL)).split(b"\n")
        if tail and start > 0:
            # The tail can start inside a record.
            lines = lines[1:]
        rows = []
        for line in lines[:-1]:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def interrupted(self, row):
        text = record_text(row)
        return text is not None and text.startswith(self.interrupt_prefixes) if self.interrupt_prefixes else False

    def current_turn(self, source):
        """The record id of the operator prompt that started the latest turn, or None."""
        turn = None
        for row in self.rows(source):
            if self.interrupt_prefixes and self.interrupted(row):
                turn = None
            elif turn_prompt(row):
                uuid = row.get("uuid")
                turn = uuid if isinstance(uuid, str) and TURN_ID.fullmatch(uuid) else None
        return turn

    def settle_pending(self, source):
        """Drop queued messages whose user record appeared."""
        if not self.pending:
            return
        rows = self.rows(source, min(entry["offset"] for entry in self.pending))
        self.pending = [entry for entry in self.pending
                        if not any(matches_receipt(row, "claude", entry["text"], entry["sent_at"])
                                   for row in rows)]

    # Requests

    def controls(self):
        result = {"send": True, "queue": self.automatic["queues_while_busy"]}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def status(self):
        result = super().status()
        result["controls"] = self.controls()
        result["turn"] = None
        result["queued"] = len(self.pending)
        if result["available"]:
            try:
                source = self.open_transcript(None)
            except OSError:
                source = None
            if source is not None:
                with source:
                    self.settle_pending(source)
                    if result["phase"] == "idle":
                        # Claude runs a queued message after the reply; none can wait while idle.
                        self.pending.clear()
                    elif result["phase"] == "busy":
                        result["turn"] = self.current_turn(source)
                result["queued"] = len(self.pending)
        return result

    def send(self, request, uid):
        start = None
        try:
            source = self.open_transcript(None)
        except OSError:
            source = None
        if source is not None:
            with source:
                start = os.fstat(source.fileno()).st_size
        sent_at = time.time()
        try:
            return super().send(request, uid)
        except DeliveryUnconfirmed:
            # A queued message is recorded after the active reply; remember it so
            # Stop cannot act while it waits.
            if self.phase == "busy" and start is not None:
                self.pending.append({"text": request.get("text"), "offset": start, "sent_at": sent_at})
            raise


class ClaudeHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(0.5)
        uid = peer_uid(self.request)
        gate = self.server.gate
        if uid != gate.caller_uid:
            audit("gate_request", "peer_refused")
            return
        action, outcome, request_id = "gate_request", "invalid", None
        reply = {"accepted": False}
        try:
            with self.request.makefile("rb") as stream:
                line = stream.readline(MAX_JSON + 1)
            request = json.loads(line) if len(line) <= MAX_JSON and line.endswith(b"\n") else None
            kind = request.get("type") if isinstance(request, dict) else None
            if (isinstance(request, dict) and isinstance(request.get("id"), str)
                    and re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                request_id = request["id"]
                if kind == "status":
                    action = None
                    reply = gate.status()
                elif kind == "send":
                    action = "gate_send"
                    accepted = gate.send(request, uid)
                    reply = {"accepted": accepted}
                    outcome = "confirmed" if accepted else "refused"
                elif kind in UNSUPPORTED:
                    action = f"gate_{kind}"
                    reply = {"accepted": False, "reason": "unsupported"}
                    outcome = "unsupported"
        except DeliveryUnconfirmed:
            reply = {"accepted": False, "reason": "unconfirmed", "queued": gate.phase == "busy"}
            outcome = "unconfirmed"
        except (OSError, RuntimeError, ValueError, KeyError, RecursionError, subprocess.SubprocessError):
            outcome = "error"
        if action:
            audit(action, outcome)
        try:
            self.request.sendall(json.dumps({"id": request_id, **reply}).encode() + b"\n")
        except OSError:
            pass


def serve(gate):
    with socketserver.UnixStreamServer(str(gate.endpoint), ClaudeHandler) as server:
        server.gate = gate
        try:
            gate.endpoint.chmod(0o660)
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("registration", type=Path)
    gate = ClaudeGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
