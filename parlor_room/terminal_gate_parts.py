"""Terminal pane conditions, delivery exceptions and the owner socket server."""

import json
import re
import socketserver
import subprocess
import time

from parlor_room.audit import audit
from parlor_room.local_socket import clear_socket, peer_uid, unix_server
from parlor_room.messages import MAX_JSON
from .pictures import owner_sweeps


READY_SECONDS = 30
# Stop: a row with one of these under the prompt means that Escape changes only the editing mode.
VIM_BADGES = ("-- INSERT --", "-- VISUAL")
# Stop: the wait between Escape and the look for a message that came back into the box.
CLEAR_WAIT = 0.5
# The pane fields of a paste, and the cursor: a key typed after a look moves it.
CURSOR_FORMAT = ":".join(f"#{{{name}}}" for name in ("pane_pid", "pane_dead", "pane_in_mode", "pane_input_off",
                                                      "cursor_x", "cursor_y"))
MAX_TRANSCRIPT_DELTA = 128 * 1024
FIELDS = (
    "pane_pid", "pane_dead", "pane_in_mode", "pane_input_off", "session_attached",
    "server_sessions", "session_windows", "window_panes", "cursor_x", "cursor_y", "history_size",
)
INPUT_FORMAT = ":".join(f"#{{{name}}}" for name in FIELDS[:4])
PANE_FORMAT = ":".join(f"#{{{name}}}" for name in FIELDS)
# The program in front of the pane. `pane_pid` stays the same when a program ends and its shell comes back.
PROGRAM_FORMAT = "#{pane_current_command}"
# The name goes back into a tmux condition, so it holds no character with a meaning there.
PROGRAM_NAME = re.compile(r"[A-Za-z0-9_.+-]+")
SIZE_FORMAT = "#{pane_width}:#{pane_height}"
# The one numbered row whose digit `press_number` may type, and the words that no such row may hold.
NUMBER_ROW = re.compile(r"[> ] ([1-9])\. \S.*")
NEVER_PRESSED = ("always", "persist")
# The signs of an extended regular expression, and the two that end a part of a tmux format.
PATTERN_SIGNS = re.compile(r"[\\.\[()*+?{|^$]")
FORMAT_SIGNS = re.compile(r"[,}]")
# A tmux client sends a whole command in one message of at most 16 KiB.
MAX_CONDITION = 12 * 1024
# What stands in the box of the agent: the verbs of the gate (`AgentBox.box`), the limit of one such request, and the
# longest answer. Only the answer to a look is long: it holds the whole draft, and no other place keeps it.
BOX_VERBS = ("box_look", "box_clear", "box_restore")
BOX_SECONDS = 5
MAX_BOX_REPLY = 256 * 1024


def gate_reply(channel, deadline, limit):
    """The bytes of one answer of the gate, up to its line end, `limit` bytes or the end of the connection."""
    receipt = bytearray()
    while b"\n" not in receipt and len(receipt) < limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("The operator input gate did not reply")
        channel.settimeout(remaining)
        chunk = channel.recv(limit - len(receipt))
        if not chunk:
            break
        receipt.extend(chunk)
    return receipt


def rows_condition(rows, places):
    """The tmux condition that each of these rows stands at its place on the visible screen, or None when it cannot be
    written without doubt. `places` count from 0.

    `#{C/r:PATTERN}` gives the number of the first row that fits, from 1. So a row that also stands higher on the screen
    cannot be named. A row with `#` is refused: tmux reads that sign in a format, and `#(...)` there runs a command."""
    parts = []
    for place in places:
        row = rows[place]
        if not row.strip() or not row.isprintable() or "#" in row or rows.index(row) != place:
            return None
        pattern = FORMAT_SIGNS.sub(r"#\g<0>", PATTERN_SIGNS.sub(r"\\\g<0>", row))
        parts.append(f"#{{==:#{{C/r:^{pattern}$}},{place + 1}}}")
    if not parts:
        return None
    # In pairs, because tmux limits how deep a format goes.
    while len(parts) > 1:
        parts = ["#{&&:" + ",".join(parts[at:at + 2]) + "}" if at + 1 < len(parts) else parts[at]
                 for at in range(0, len(parts), 2)]
    return parts[0] if len(parts[0].encode()) <= MAX_CONDITION else None


def menu_places(menu):
    """The rows of a `gemini_menu.Menu` that tmux compares before the page gets a card and again before a number."""
    places = [*menu.places, *(menu.numbered[number] for number in (menu.allow, menu.deny) if number in menu.numbered)]
    if menu.header in menu.above:
        # `rows_condition` can name only the first of equal rows, and a declined menu leaves its header higher on the
        # screen. The rule under the header then fixes the start of this menu.
        header = len(menu.above) + menu.rows.index(menu.header)
        places = [header + 1 if place == header else place for place in places]
    return tuple(dict.fromkeys(places))


def box_rows_condition(rows, places):
    """Match readable rows at their original positions without interpreting draft text as a tmux format."""
    parts = []
    for place in places:
        row = rows[place]
        # Claude Code draws a no-break space behind its prompt sign.
        if (row and not row.replace("\u00a0", " ").isprintable()) or "\ufffd" in row or rows.index(row) != place:
            return None
        pattern = PATTERN_SIGNS.sub(r"\\\g<0>", row.replace("#", "##"))
        pattern = FORMAT_SIGNS.sub(r"#\g<0>", pattern)
        parts.append(f"#{{==:#{{C/r:^{pattern} *$}},{place + 1}}}")
    while len(parts) > 1:
        parts = ["#{&&:" + ",".join(parts[at:at + 2]) + "}" if at + 1 < len(parts) else parts[at]
                 for at in range(0, len(parts), 2)]
    return parts[0] if parts and len(parts[0].encode()) <= MAX_CONDITION else None


def guarded_box_key(gate, place, key, deadline):
    """Evaluate the row and pane checks in the tmux command that queues the key.

    Feed the command over stdin so the draft is absent from process arguments."""
    state, x, y, size, rows = place
    if rows is None or size is None or not gate.owner_current() or not gate.enabled():
        return b"stale"
    pane = gate.pane_condition(f"{CURSOR_FORMAT}:{SIZE_FORMAT}",
                               f"{state[0]}:{x}:{y}:{size[0]}:{size[1]}", state[2])
    condition = f"#{{&&:{pane},{rows}}}"
    condition = re.sub(r'[\\"$]', lambda sign: "\\" + sign[0], condition)
    command = (f'if-shell -F -t {gate.pane} "{condition}" '
               f'"send-keys -t {gate.pane} {key} ; display-message -p pressed" '
               '"display-message -p stale"\n')
    return gate.call("source-file", "-", data=command.encode(), timeout=gate.remaining(deadline)).strip()


class DeliveryUnconfirmed(RuntimeError):
    """The terminal may have received input before receipt could be verified."""


class AgentEnded(RuntimeError):
    """The agent is no longer in front of the registered pane. Nothing was submitted: a text that was already
    pasted got no Enter."""


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(0.5)
        uid = peer_uid(self.request)
        if uid != self.server.gate.caller_uid:
            audit("gate_request", "peer_refused")
            return
        action = "gate_request"
        outcome = "invalid"
        request_id = None
        reply = {"accepted": False}
        try:
            with self.request.makefile("rb") as stream:
                line = stream.readline(MAX_JSON + 1)
            if len(line) <= MAX_JSON and line.endswith(b"\n"):
                request = json.loads(line)
                if isinstance(request, dict) and isinstance(request.get("id"), str) and re.fullmatch(r"[a-f0-9]{32}", request["id"]):
                    request_id = request["id"]
                    if request.get("type") == "status":
                        action = None
                        reply = self.server.gate.status()
                    elif request.get("type") == "send":
                        action = "gate_send"
                        reply = {"accepted": self.server.gate.send(request, uid)}
                        outcome = "confirmed" if reply["accepted"] else "refused"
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
    with unix_server(gate.endpoint, Handler) as server:
        server.gate = gate
        server.service_actions = owner_sweeps()
        try:
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)
