"""Live input for one registered Claude session.

Send pastes one literal line into the verified foreground session. The
transcript confirms delivery, which may happen after the current reply.
Browser Stop is unsupported because Escape cannot target a specific turn.
"""

import argparse
import json
import os
import re
import socketserver
import stat
import subprocess
from pathlib import Path

from .audit import audit
from .local_socket import clear_socket, peer_uid, unix_server
from .messages import MAX_JSON
from .terminal_gate import AgentEnded, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .transcript import MAX_TAIL, claude_hidden, claude_user_text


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
    default_modal_markers = ("do you want to proceed?", "allow?", "allow once?")

    def __init__(self, config):
        if config.get("provider") != "claude":
            raise ValueError("Register one Claude session")
        super().__init__(config)
        stop = self.automatic.get("stop")
        if stop is not None:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.startswith("[") and item.isprintable()
                               for item in prefixes)):
                raise ValueError("Interrupt history needs reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)
        else:
            self.interrupt_prefixes = ()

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

    def controls(self):
        result = {"send": True, "queue": False}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def status(self):
        result = super().status()
        result["controls"] = self.controls()
        result["turn"] = None
        if result["phase"] == "busy":
            try:
                source = self.open_transcript(None)
            except OSError:
                source = None
            if source is not None:
                with source:
                    result["turn"] = self.current_turn(source)
        return result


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
            reply = {"accepted": False, "reason": "unconfirmed"}
            outcome = "unconfirmed"
        except AgentEnded:
            reply = {"accepted": False, "reason": "ended"}
            outcome = "refused"
        except (OSError, RuntimeError, ValueError, KeyError, RecursionError, subprocess.SubprocessError):
            outcome = "error"
        if action:
            audit(action, outcome)
        try:
            self.request.sendall(json.dumps({"id": request_id, **reply}).encode() + b"\n")
        except OSError:
            pass


def serve(gate):
    clear_socket(gate.endpoint)
    with unix_server(gate.endpoint, ClaudeHandler) as server:
        server.gate = gate
        try:
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("registration", type=Path)
    gate = ClaudeGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current() and not gate.rediscover():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
