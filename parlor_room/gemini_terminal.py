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
from .terminal_gate import FIELDS, PANE_FORMAT, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .transcript import MAX_TAIL, gemini_user_text, matches_receipt


# Controls whose target the Gemini terminal cannot identify stably.
UNSUPPORTED = ("stop", "edit", "delete", "run", "steer")
# Active background-task row ("● [time] command") between the composer and a reviewed footer.
ACTIVITY_ROW = re.compile(r"^\s*●\s+\[(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\]\s+\S")
# The rule Antigravity draws under its background-task rows, above the footer.
RULE_ROW = re.compile(r"^\s*─{4,}\s*$")
# The task count Antigravity appends to the footer while a background task is listed.
# Only this exact tail is ignored; the rest of the footer must still match a reviewed one.
TASK_COUNT = re.compile(r" · [1-9][0-9]{0,2} task\(s\)(?P<tasks> · /tasks)?$")
# More task rows than this is not a layout anyone reviewed.
MAX_TASK_ROWS = 8


def _plain(line):
    return isinstance(line, str) and line.isprintable() and "\ufffd" not in line


def _columns(line):
    # The footer is right-aligned to the pane width, so a longer tail shortens the gap
    # between its columns. Compare the columns, never the padding.
    return re.split(r" {2,}", line.strip())


def footer_profile(profiles, line):
    """The reviewed profile for a footer line, or None.

    An exact reviewed line wins. Otherwise the line may differ from exactly one reviewed
    line only by the background-task count at its end (and the padding that count moves).
    Two reviewed lines that both fit leave the footer unknown.
    """
    exact = profiles.get(line)
    if exact is not None:
        return exact
    if not _plain(line):
        return None
    line = line.rstrip()
    match = TASK_COUNT.search(line)
    if not match:
        return None
    bases = [line[:match.start()]]
    if match.group("tasks"):
        bases.append(bases[0] + match.group("tasks"))
    wanted = [_columns(base) for base in bases]
    found = [profile for key, profile in profiles.items()
             if isinstance(key, str) and not TASK_COUNT.search(key.rstrip()) and _columns(key) in wanted]
    return found[0] if len(found) == 1 else None


def task_block_footer(lines, start):
    """Index of the footer below background-task rows that begin at start, or None.

    The block is one or more task rows, then an optional rule; the footer is the next row
    and the last non-empty row on the screen. Anything else is not this layout.
    """
    row = start
    while row < len(lines) and row - start < MAX_TASK_ROWS and _plain(lines[row]) \
            and ACTIVITY_ROW.match(lines[row]):
        row += 1
    if row == start:
        return None
    if row < len(lines) and RULE_ROW.match(lines[row]):
        row += 1
    if row >= len(lines) or not lines[row].strip() or any(line.strip() for line in lines[row + 1:]):
        return None
    return row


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
    def __init__(self, config):
        if config.get("provider") != "gemini":
            raise ValueError("Register one Gemini session")
        super().__init__(config)
        profiles = self.automatic["profiles"]
        phases = set()
        for line, reviewed in profiles.items():
            if (not isinstance(line, str) or not line.strip() or not isinstance(reviewed, dict)
                    or reviewed.get("phase") not in ("idle", "busy")
                    or not isinstance(reviewed.get("composer"), dict)):
                raise ValueError("Each reviewed Gemini profile needs a status line, a phase and a composer")
            phases.add(reviewed["phase"])
        if "idle" not in phases or (self.automatic["queues_while_busy"] and "busy" not in phases):
            raise ValueError("Review an idle profile, and a busy profile before queued input")
        stop = self.automatic.get("stop")
        if stop is not None:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.strip() and item.isprintable()
                               for item in prefixes)
                    or "busy" not in phases):
                raise ValueError("Interrupt history needs a busy profile and reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)
        else:
            self.interrupt_prefixes = ()
        # Messages pasted during a turn whose USER_INPUT record has not appeared yet,
        # and exact transcript byte offsets already consumed as receipts across polls.
        self.pending = []
        self.consumed_offsets = set()

    def inspect(self):
        reason, fingerprint = super().inspect()
        if reason == "unknown":
            reason = self.command_pane_state()
            if reason == "busy":
                self.phase = "busy"
        return reason, fingerprint

    def phase_profile(self, lines, phase_row):
        """Find the reviewed footer while Antigravity lists background tasks.

        A listed task adds a count to the footer, and its rows (with a rule under them)
        push the footer down below the composer. The composer itself is still proved by
        the reviewed above, below and cursor checks, so only the footer lookup widens.
        """
        profiles = self.automatic["profiles"]
        reviewed = profiles.get(lines[phase_row])
        if reviewed is not None:
            return reviewed
        footer = task_block_footer(lines, phase_row)
        if footer is None:
            if any(line.strip() for line in lines[phase_row + 1:]):
                return None
            footer = phase_row
        return footer_profile(profiles, lines[footer])

    def command_pane_state(self):
        """Recognize a reviewed busy footer or background-task rows without authorizing input.

        A command can hide the composer and move the cursor into its output, or leave
        background-task rows ("● [time] command", with an optional rule under them) above a
        reviewed footer. Only a reviewed busy footer, or those rows above a reviewed footer,
        proves this state. The ordinary composer check remains the only path that permits a
        native send; with the composer in place, a background task alone reads idle.
        """
        if not self.owner_current() or not self.enabled():
            return "unknown"
        tag = self.call("show-options", "-s", "-v", self.tag_option).decode().strip()
        if tag != self.probe_tag:
            return "unknown"
        marker = self.call("display-message", "-p", "-t", self.pane, PANE_FORMAT).decode().strip()
        values = marker.split(":")
        if len(values) != len(FIELDS) or not all(re.fullmatch(r"[0-9]+", value) for value in values):
            return "unknown"
        pane = dict(zip(FIELDS, map(int, values), strict=True))
        if (pane["pane_pid"] != self.pane_pid
                or any(pane[key] for key in ("pane_dead", "pane_in_mode", "pane_input_off"))
                or any(pane[key] != 1 for key in ("server_sessions", "session_windows", "window_panes"))):
            return "unknown"
        screen = self.call("capture-pane", "-p", "-t", self.pane).decode("utf-8", errors="replace")
        after = self.call("display-message", "-p", "-t", self.pane, PANE_FORMAT).decode().strip()
        if marker != after or not self.owner_current() or not self.enabled():
            return "unknown"
        lines = screen.splitlines()
        if not lines or any("\ufffd" in line or (line and not line.isprintable()) for line in lines):
            return "unknown"
        profiles = self.automatic["profiles"]
        marker_groups = [profile["composer"].get("modal_markers") for profile in profiles.values()]
        if any(not isinstance(group, (list, tuple)) or not group
               or any(not isinstance(item, str) or not item.strip() or not item.isprintable() for item in group)
               for group in marker_groups):
            return "unknown"
        markers = [marker.casefold() for group in marker_groups for marker in group]
        if any(marker in line.casefold() for line in lines for marker in markers):
            return "dialog"
        non_empty = [line for line in lines if line.strip()]
        if not non_empty:
            return "unknown"
        footer = non_empty[-1]
        profile = footer_profile(profiles, footer)
        if not isinstance(profile, dict):
            return "unknown"
        if profile["phase"] == "busy":
            return "busy"
        above = non_empty[:-1]
        if above and RULE_ROW.match(above[-1]):
            above = above[:-1]
        tasks = 0
        while above and ACTIVITY_ROW.match(above[-1]):
            above, tasks = above[:-1], tasks + 1
        if 0 < tasks <= MAX_TASK_ROWS:
            return "busy"
        return "unknown"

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
        result = {"send": True, "queue": self.automatic["queues_while_busy"]}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def status(self):
        result = super().status()
        if result["reason"] == "unknown":
            result["detail"] = "The registered pane or its reviewed Gemini screen could not be verified."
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
    if not gate.owner_current():
        raise SystemExit("The registered owner session moved")
    serve(gate)


if __name__ == "__main__":
    main()
