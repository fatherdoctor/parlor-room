"""Live input for one registered Gemini (Antigravity CLI) session: send and native queue.

The owner registers the live session with a reviewed screen profile (owner_process tracks
the live agy child PID and start ticks; pane_pid tracks the tmux wrapper pane). This module
adds the Gemini rules to the registered owner gate:

- Send pastes one literal line. During a turn it is accepted only when the registration
  says Antigravity queues typed input; the USER_INPUT record then appears after the active
  reply, so the receipt stays unconfirmed until it does.
- Browser Stop is unsupported. A terminal Escape carries no turn ID, so a transcript check
  cannot bind it to the named turn at dispatch.
- Queue edit, remove, Send now and steer stay off. Antigravity CLI exposes no stable
  queue-item identity the gate could match, so the gate cannot prove a change would reach
  the right item.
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
from .transcript import MAX_TAIL, gemini_user_text, matches_receipt


# Controls whose target the Gemini terminal cannot identify stably.
UNSUPPORTED = ("stop", "edit", "delete", "run", "steer")


def turn_id_for_row(row):
    """Return a stable turn id ('step-<N>') for an operator USER_INPUT row, or None."""
    if not isinstance(row, dict) or gemini_user_text(row) is None:
        return None
    step = row.get("step_index")
    if type(step) is not int or step < 0:
        return None
    return f"step-{step}"


def row_notice_text(row):
    """Plain text of a non-user Gemini transcript row for interrupt-prefix checks."""
    if not isinstance(row, dict):
        return None
    content = row.get("content")
    return content if isinstance(content, str) else None


class GeminiGate(RegisteredGate):
    default_modal_markers = ("upgrade to antigravity cli", "allow?", "allow once?", "do you want to proceed?")

    def __init__(self, config):
        if config.get("provider") != "gemini":
            raise ValueError("Register one Gemini session")
        super().__init__(config)
        stop = self.automatic.get("stop")
        if stop is not None:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.strip() and item.isprintable()
                               for item in prefixes)):
                raise ValueError("Interrupt history needs reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)
        else:
            self.interrupt_prefixes = ()
        # Messages pasted during a turn whose USER_INPUT record has not appeared yet,
        # and exact transcript byte offsets already consumed as receipts across polls.
        self.pending = []
        self.consumed_offsets = set()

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

    def rows_with_offsets(self, source, start=None, *, include_invalid=False):
        """Return (byte_offset, row) pairs for complete JSON rows from start to end."""
        size = os.fstat(source.fileno()).st_size
        tail = start is None
        if tail:
            start = max(0, size - MAX_TAIL)
        source.seek(start)
        raw = source.read(min(max(size - start, 0), MAX_TAIL))
        lines = raw.split(b"\n")
        pos = start
        if tail and start > 0:
            # The tail can start inside a record.
            pos += len(lines[0]) + 1
            lines = lines[1:]
        items = []
        for line in lines[:-1]:
            line_offset = pos
            pos += len(line) + 1
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                if include_invalid:
                    items.append((line_offset, None))
                continue
            if isinstance(row, dict):
                items.append((line_offset, row))
            elif include_invalid:
                items.append((line_offset, None))
        return items

    def rows(self, source, start=None, *, include_invalid=False):
        """Complete JSON rows from start (default: the bounded tail) to the end."""
        return [row for _, row in self.rows_with_offsets(source, start, include_invalid=include_invalid)]

    def interrupted(self, row):
        if not self.interrupt_prefixes:
            return False
        if row.get("status") == "CANCELED":
            return True
        text = row_notice_text(row)
        return text is not None and text.startswith(self.interrupt_prefixes)

    def current_turn(self, source):
        """The step id of the operator USER_INPUT that started the latest turn, or None."""
        turn = None
        for row in self.rows(source, include_invalid=True):
            if row is None or self.interrupted(row):
                turn = None
            elif gemini_user_text(row) is not None:
                turn = turn_id_for_row(row)
        return turn

    def settle_pending(self, source):
        """Drop queued messages one-to-one across polls using exact transcript byte offsets."""
        if not self.pending:
            self.consumed_offsets.clear()
            return
        min_offset = min(entry["offset"] for entry in self.pending)
        items = self.rows_with_offsets(source, min_offset)
        remaining = []
        for entry in self.pending:
            matched_offset = None
            for offset, row in items:
                if offset < entry["offset"] or offset in self.consumed_offsets:
                    continue
                if matches_receipt(row, "gemini", entry["text"], entry["sent_at"]):
                    matched_offset = offset
                    break
            if matched_offset is not None:
                self.consumed_offsets.add(matched_offset)
            else:
                remaining.append(entry)
        self.pending = remaining
        if not self.pending:
            self.consumed_offsets.clear()

    # Requests

    def controls(self):
        result = {"send": True, "queue": False}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def status(self):
        result = super().status()
        if result["reason"] == "unknown":
            result["detail"] = "The registered pane or its Gemini screen could not be verified."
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
                        # Antigravity runs queued messages after the reply; none wait while idle.
                        self.pending.clear()
                        self.consumed_offsets.clear()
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
            # A queued message is recorded after the active reply; track it until settled.
            if self.phase == "busy" and start is not None:
                self.pending.append({"text": request.get("text"), "offset": start, "sent_at": sent_at})
            raise


class GeminiHandler(socketserver.BaseRequestHandler):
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
    with socketserver.UnixStreamServer(str(gate.endpoint), GeminiHandler) as server:
        server.gate = gate
        try:
            gate.endpoint.chmod(0o660)
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("registration", type=Path)
    gate = GeminiGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current() and not gate.rediscover():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
