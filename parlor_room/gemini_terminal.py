"""Live input for one registered Gemini session.

Send pastes the literal text into the verified foreground session, also a
text of several lines with raw paste. The transcript confirms delivery, which
may happen after the current reply.
Browser Stop is unsupported because Escape cannot target a specific turn.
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
from .local_socket import clear_socket, peer_uid, unix_server
from .messages import MAX_JSON
from .pictures import owner_sweeps
from .snapshot import session_context
from .terminal_gate import AgentEnded, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .terminal_readiness import plain_rows, queued_messages
from .transcript import MAX_FOLLOWED, MAX_TAIL, NEW, Receipt, gemini_user_text


# Controls whose target the Gemini terminal cannot identify stably.
UNSUPPORTED = ("stop", "edit", "delete", "run", "steer")

EFFORTS = ("low", "medium", "high", "xhigh")
MAX_FOOTER_PART = 40
# `exchange` in transcript.py reads no more bytes of an answer, its line end included.
MAX_REPLY = 1024
# A row that starts so names keys, as a menu does. In a narrow pane the hint at the left also runs into the mode.
KEY_HINT = re.compile(r"[?↑↓←→]|\b(?:esc|enter|tab|ctrl|alt|shift|space|press)\b", re.IGNORECASE)


def footer_context(row):
    """The mode, the model and the effort at the right end of Antigravity's last row, or {} for any other row.

    The row is drawn as "? for shortcuts      auto · Gemini Neon · high", and more parts can follow. An older
    version leaves the effort out.
    """
    parts = re.split(r"\s{2,}", row.strip())[-1].split(" · ")
    if (len(parts) < 2 or any(not part or len(part) > MAX_FOOTER_PART or "·" in part or "…" in part or "..." in part
                              for part in parts)
            or any(KEY_HINT.search(part) for part in parts[:2])):
        return {}
    effort = parts[2] if len(parts) > 2 else None
    if effort not in EFFORTS:
        if len(parts) == 3 and any(word.startswith(effort) for word in EFFORTS):
            return {}  # The pane cut the effort.
        effort = None
    return session_context({"permission_mode": parts[0], "model": parts[1], "effort": effort})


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
        self.queued = False
        self.queued_before = 0
        self.folded_pending = []
        self.queue_uncertain = False
        self.last_row = ""  # The last row with text of the screen that `status` read.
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

    # The queue. The record gets a message only at the turn that takes it, so the screen is the only sign before that.

    def shown_in_queue(self, message):
        """How many rows of the queue show the whole message. The queue has one row for a message, so it folds a
        text of several lines, and that row is also the row of another message with the same words on one line. It
        proves nothing: the answer of such a send is `unconfirmed`, and the record confirms the message later."""
        if "\n" in message:
            return 0
        try:
            rows = plain_rows(self.call("capture-pane", "-e", "-p", "-t", self.pane))
        except (OSError, subprocess.SubprocessError):
            return 0
        return queued_messages(rows).count(message)

    def refresh_folded_pending(self):
        """Keep ambiguous sends open until their transcript records arrive."""
        try:
            source = self.open_transcript(None)
        except OSError:
            return NEW, 0
        if source is None:
            return NEW, 0
        with source:
            info = os.fstat(source.fileno())
            generation = f"{info.st_dev}:{info.st_ino}"
            pending = []
            matched = {}
            waiting = set()
            for receipt in self.folded_pending:
                if receipt.generation not in (NEW, generation):
                    continue
                receipt.generation = generation
                if receipt.message in matched:
                    receipt.offset = max(receipt.offset, matched[receipt.message])
                if receipt.message not in waiting and receipt.find(source, "gemini"):
                    matched[receipt.message] = receipt.offset
                else:
                    waiting.add(receipt.message)
                    pending.append(receipt)
            self.folded_pending = pending
            return generation, info.st_size

    def paste(self, message, state, deadline):
        generation, offset = self.refresh_folded_pending()
        self.queued_before = self.shown_in_queue(message)
        self.queued = False
        watch = Receipt(message, generation, offset, time.time()) if "\n" in message else None
        # An uncertain paste can still be in the provider's queue.
        try:
            pasted = super().paste(message, state, deadline)
        except DeliveryUnconfirmed:
            self.watch_folded(watch)
            raise
        if pasted:
            self.watch_folded(watch)
        return pasted

    def watch_folded(self, watch):
        if watch is not None:
            if len(self.folded_pending) >= MAX_FOLLOWED:
                self.queue_uncertain = True
            else:
                self.folded_pending.append(watch)

    def waits_in_queue(self, message):
        folded = " ".join(message.split())
        if self.queue_uncertain or any(" ".join(watch.message.split()) == folded for watch in self.folded_pending):
            return False
        self.queued = self.shown_in_queue(message) > self.queued_before
        return self.queued

    def controls(self):
        result = {"send": True, "queue": False}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def classify_screen(self, lines, cursor_x, cursor_y):
        self.last_row = next((row for row in reversed(lines) if row.strip()), "")
        return super().classify_screen(lines, cursor_x, cursor_y)

    def status(self):
        self.last_row = ""
        result = super().status()
        if result["reason"] == "unknown":
            result["detail"] = "The registered pane or its Gemini screen could not be verified."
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
        # The last row of a dialog or of a screen that nobody knows is not the footer.
        context = footer_context(self.last_row) if result["reason"] in ("ready", "busy", "draft") else {}
        if context:
            shown = {**result, "context": context}
            # The handler adds the id of the request, 32 characters, and the line end.
            if len(json.dumps({"id": "0" * 32, **shown})) + 1 < MAX_REPLY:
                return shown
        return result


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
                    # The session can still end with it in the queue; then the page takes its word back.
                    reply = {"accepted": accepted, **({"queued": True} if accepted and gate.queued is True else {})}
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
    with unix_server(gate.endpoint, GeminiHandler) as server:
        server.gate = gate
        server.service_actions = owner_sweeps()
        try:
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("registration", type=Path)
    gate = GeminiGate(read_registration(parser.parse_args().registration))
    if not gate.owner_current() and not gate.find_again():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
