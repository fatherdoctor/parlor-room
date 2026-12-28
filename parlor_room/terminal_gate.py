"""Owner-side terminal input probes for an isolated, tagged pane."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import socketserver
import stat
import subprocess
import time
from pathlib import Path

from parlor_room.audit import audit
from parlor_room.local_socket import clear_socket, peer_uid, unix_server
from parlor_room.messages import MAX_JSON, MessageError, TERMINAL_MULTILINE, typed_text, validate_message
from .pictures import owner_sweeps
from .terminal_readiness import (
    classify_terminal, is_rule_line, on_empty_prompt, on_question, plain_rows, screen_busy,
)
from parlor_room.transcript import NEW, TRANSCRIPT_FORMATS, is_written, matches_receipt, new_place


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


class DeliveryUnconfirmed(RuntimeError):
    """The terminal may have received input before receipt could be verified."""


class AgentEnded(RuntimeError):
    """The agent is no longer in front of the registered pane. Nothing was submitted: a text that was already
    pasted got no Enter."""


class Gate:
    tag_option = "@parlor_room_probe"
    default_modal_markers = ()
    # One send, from the first look to the receipt in the transcript.
    send_seconds = 2.7
    # True for a gate whose helper looks for the session by the clock: `status` then only reads. It takes no other
    # process, and it says `unavailable` when the registered process or pane cannot be verified.
    status_read_only = False

    def owner_current(self):
        return True

    def rediscover(self):
        return False

    def status_switch(self):
        """The switch as `status` reads it. Whoever turns `status_read_only` on gives a function here that only
        looks; without one it is the switch of an input."""
        return self.enabled()

    def before_paste(self):
        """Called right before the tmux command that can paste."""

    def nothing_pasted(self):
        """Called when that command certainly typed nothing."""

    def __init__(self, config):
        self.tmux_socket = Path(config["tmux_socket"])
        self.endpoint = Path(config["gate_socket"])
        self.transcript = Path(config["transcript"])
        self.lock_path = Path(config["input_lock"])
        self.generation = secrets.token_hex(16)
        self.automatic = config.get("automatic")
        self.ticket = Path(config["ticket"]) if self.automatic is None else None
        self.pane = config["pane"]
        self.provider = config.get("provider", "claude")
        self.probe_tag = config["probe_tag"]
        self.caller_uid = config["caller_uid"]
        self.phase = None
        # The last look at a registered pane: `(reason, rows, cursor_x, cursor_y, steady)`, or None. `steady`
        # says that all pane fields, the cursor too, were equal before and after the capture.
        self.look = None
        # After an Escape: what `clear_returned` compares, once.
        self.pressed = None
        self.clear_wait = CLEAR_WAIT
        paths =(self.tmux_socket, self.endpoint, self.transcript, self.lock_path)
        if self.automatic is None:
            self.prompt_row = config["prompt_row"]
            self.prompt = config["prompt_line"]
            if (type(self.prompt_row) is not int or self.prompt_row < 0 or not isinstance(self.prompt, str)
                    or not self.prompt.strip() or not self.ticket.is_absolute()):
                raise ValueError("Configure the scratch prompt and ticket")
        else:
            self.enable_path = Path(self.automatic["enable_file"])
            queues = self.automatic.get("queues_while_busy", False)
            phase_offset = self.automatic.get("phase_offset")
            profiles = self.automatic.get("profiles", {})
            markers = self.automatic.get("modal_markers")
            if (not self.enable_path.is_absolute()
                    or type(self.automatic["pane_pid"]) is not int or self.automatic["pane_pid"] <= 0
                    or type(queues) is not bool
                    or (phase_offset is not None and type(phase_offset) is not int)
                    or not isinstance(profiles, dict)
                    or (markers is not None and (not isinstance(markers, (list, tuple))
                        or any(not isinstance(item, str) or not item.strip() or not item.isprintable()
                               for item in markers)))):
                raise ValueError("Configure the owner switch and pinned pane")
        if (not all(path.is_absolute() for path in paths) or not re.fullmatch(r"[a-f0-9]{32}", self.probe_tag)
                or not re.fullmatch(r"%\d+", self.pane) or self.provider not in TRANSCRIPT_FORMATS
                or type(self.caller_uid) is not int or self.caller_uid <= 0
                or os.geteuid() == 0):
            raise ValueError("Configure a non-root probe with a scratch server tag")

    def call(self, *args, data=None, timeout=0.6):
        result = subprocess.run(["/usr/bin/tmux", "-S", str(self.tmux_socket), *args], input=data,
                                capture_output=True, timeout=timeout, check=True)
        return result.stdout

    def lock(self):
        stream = os.fdopen(os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            raise
        return stream

    def enabled(self):
        try:
            fd = os.open(self.enable_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return False
        with os.fdopen(fd, "rb") as switch:
            info = os.fstat(switch.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and switch.read(9) == b"enabled\n")

    def _read_pane(self):
        tag = self.call("show-options", "-s", "-v", self.tag_option).decode().strip()
        if tag != self.probe_tag:
            return "unknown", None, None
        marker = self.call("display-message", "-p", "-t", self.pane, PANE_FORMAT).decode().strip()
        values = marker.split(":")
        if len(values) != len(FIELDS) or not all(re.fullmatch(r"[0-9]+", value) for value in values):
            return "unknown", None, None
        pane = dict(zip(FIELDS, map(int, values), strict=True))
        return None, marker, pane

    def screen_hints(self):
        markers = list(self.default_modal_markers)
        extra = self.automatic.get("modal_markers")
        if isinstance(extra, (list, tuple)):
            markers.extend(item for item in extra if isinstance(item, str) and item.strip())
        empty_rows = []
        cursor_x = None
        profiles = self.automatic.get("profiles")
        if isinstance(profiles, dict):
            for reviewed in profiles.values():
                composer = reviewed.get("composer") if isinstance(reviewed, dict) else None
                if not isinstance(composer, dict):
                    continue
                group = composer.get("modal_markers")
                if isinstance(group, (list, tuple)):
                    markers.extend(item for item in group if isinstance(item, str) and item.strip())
                rows = composer.get("empty_rows")
                if isinstance(rows, (list, tuple)):
                    empty_rows.extend(item for item in rows if isinstance(item, str) and item.strip())
                if cursor_x is None and type(composer.get("cursor_x")) is int and composer["cursor_x"] >= 0:
                    cursor_x = composer["cursor_x"]
        return tuple(markers), tuple(dict.fromkeys(empty_rows)) or None, cursor_x

    def classify_screen(self, lines, cursor_x, cursor_y):
        markers, empty_rows, prompt_cursor_x = self.screen_hints()
        return classify_terminal(
            lines, cursor_x, cursor_y,
            modal_markers=markers, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x,
        )

    @property
    def registered(self):
        return self.tag_option == "@parlor_room_owner"

    def program(self):
        """The name of the program in front of the pane, or an empty text for a name that cannot be compared."""
        name = self.call("display-message", "-p", "-t", self.pane, PROGRAM_FORMAT).decode("utf-8", "replace").strip()
        return name if PROGRAM_NAME.fullmatch(name) else ""

    def program_accepted(self, name):
        """True for the command names of the registered provider. The name of an interpreter counts only while
        the registered process runs the provider in it. The name of a shell counts only while the registered
        process is alive in the group in front of the terminal: a script that starts the provider and waits for it
        shows as its shell. A shell that a person types into gives each program a group of its own."""
        # terminal_owner.py imports this module.
        from .terminal_owner import RUNTIME_WRAPPERS, SHELLS, command_matches, process_command

        folded = name.casefold()
        if folded in {command.casefold() for command in self.owner_commands}:
            return True
        if folded not in RUNTIME_WRAPPERS and folded not in SHELLS:
            return False
        command = process_command(self.owner_pid, self.uid)
        return (command is not None and command_matches(*command, self.owner_commands)
                and (folded not in SHELLS or self.owner_current()))

    def agent_ended(self):
        """True when tmux shows another program than the provider in front of the registered pane."""
        try:
            return self.registered and not self.program_accepted(self.program())
        except (OSError, subprocess.SubprocessError):
            return False

    def refused(self):
        """The answer of a send that typed nothing: False, or `AgentEnded` when that is the reason."""
        if self.agent_ended():
            raise AgentEnded
        return False

    def find_again(self):
        """`rediscover`, but only for a conversation that has its file. Without one, the process that `rediscover`
        finds in the same session is another agent, and a first message would be typed into it."""
        return is_written(self.transcript) and self.rediscover()

    def inspect(self, *, for_send=False, input_off=False, status=False):
        """One look at the pane: `(word, state)`. `status` marks the look of `status`, which types nothing: with
        `status_read_only` it searches for no other process, and it reads the switch through `status_switch`."""
        self.phase = None
        self.look = None
        rediscovered = False
        find_again = (lambda: False) if status and self.status_read_only else self.find_again
        if not self.owner_current():
            if not find_again():
                return "unavailable", None
            rediscovered = True
        while True:
            try:
                error, marker, pane = self._read_pane()
            except (OSError, subprocess.SubprocessError):
                if not rediscovered and find_again():
                    rediscovered = True
                    continue
                return "unavailable", None
            if error is not None:
                return error, None
            stale_pane = pane["pane_dead"] or (
                self.automatic is not None and pane["pane_pid"] != self.automatic["pane_pid"]
            )
            if stale_pane:
                if not rediscovered and find_again():
                    rediscovered = True
                    continue
                return "unavailable", None
            break
        if pane["pane_in_mode"] or pane["pane_input_off"] != int(input_off):
            return "unknown", None
        if self.automatic is None:
            if any(pane[key] != 1 for key in ("server_sessions", "session_windows", "window_panes")):
                return "unknown", None
        else:
            if not (self.status_switch() if status else self.enabled()):
                return "off", None
        if self.registered:
            # Only target identity and input flags belong in the atomic paste guard.
            state = (":".join(marker.split(":")[:4]), self.generation)
            if for_send:
                name = self.program()
                if not self.program_accepted(name):
                    return "ended", None
                return ("ready", (*state, name)) if self.owner_current() else ("unavailable", None)
        try:
            screen = self.call("capture-pane", "-e", "-p", "-t", self.pane)
        except (OSError, subprocess.SubprocessError):
            if self.registered and self.owner_current():
                return "unknown", state
            raise
        lines = plain_rows(screen)
        after = self.call("display-message", "-p", "-t", self.pane, PANE_FORMAT).decode().strip()
        if self.registered:
            if after.split(":")[:4] != marker.split(":")[:4] or not self.owner_current():
                return "unknown", None
            reason = self.classify_screen(lines, pane["cursor_x"], pane["cursor_y"])
            self.phase = {"ready": "idle", "busy": "busy"}.get(reason)
            self.look = (reason, lines, pane["cursor_x"], pane["cursor_y"], after == marker)
            return reason, state
        if marker != after or not self.owner_current():
            return "unknown", None
        fingerprint = marker, hashlib.sha256("".join(row + "\n" for row in lines).encode()).hexdigest()
        if self.automatic is None:
            if pane["session_attached"]:
                return "terminal_attached", None
            if self.prompt_row >= len(lines) or lines[self.prompt_row].rstrip() != self.prompt:
                return "unknown", None
            return "ready", fingerprint
        reason = self.classify_screen(lines, pane["cursor_x"], pane["cursor_y"])
        if reason == "ready":
            self.phase = "idle"
            return "ready", fingerprint
        if reason == "busy":
            self.phase = "busy"
        return reason, None

    def state(self):
        reason, fingerprint = self.inspect()
        if reason != "ready":
            raise RuntimeError("The tagged test pane does not have the expected empty prompt")
        return fingerprint

    def attached(self):
        attached = self.call("display-message", "-p", "-t", self.pane, "#{session_attached}").decode().strip()
        return attached.isdecimal() and int(attached) > 0

    def status(self):
        if self.automatic is not None:
            state = None
            try:
                reason, state = self.inspect(status=True)
            except (OSError, subprocess.SubprocessError):
                reason = "unavailable"
            result = {"ready": state is not None, "reason": reason, "phase": self.phase,
                      "generation": self.generation, "available": reason != "unavailable"}
            return result
        if self.attached():
            return {"ready": False, "reason": "terminal_attached"}
        try:
            with os.fdopen(os.open(self.ticket, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as ticket:
                record = json.load(ticket)
            ready = record["expires"] > time.monotonic() and record["state"] == list(self.state())
        except (FileNotFoundError, RuntimeError):
            if self.attached():
                return {"ready": False, "reason": "terminal_attached"}
            ready = False
        return {"ready": ready, "reason": "ready" if ready else "terminal_only"}

    def arm(self):
        if self.automatic is not None:
            raise ValueError("Automatic probes use an owner switch")
        with self.lock():
            state = self.state()
            with os.fdopen(os.open(self.ticket, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as ticket:
                json.dump({"state": state, "expires": time.monotonic() + READY_SECONDS}, ticket)

    def disarm(self):
        if self.automatic is not None:
            raise ValueError("Automatic probes use an owner switch")
        with self.lock():
            self.ticket.unlink(missing_ok=True)

    def verify_submission(self):
        """The state that one send may paste with, or None. A gate that reads the screen for a send does it here,
        under the input lock: `GeminiGate` takes no text while the screen says `dialog`."""
        if self.automatic is not None:
            _, state = self.inspect(for_send=True)
            return state
        with os.fdopen(os.open(self.ticket, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as ticket:
            armed = json.load(ticket)
        self.ticket.unlink()
        state = self.state()
        if armed["expires"] <= time.monotonic() or armed["state"] != list(state):
            return None
        return state

    def send(self, request, uid):
        if ("pictures" in request or uid != self.caller_uid or request.get("type") != "send"
                or (self.automatic is not None and request.get("owner_generation") != self.generation)):
            return False
        message = typed_text(request.get("text"))
        try:
            validate_message(message, multiline=TERMINAL_MULTILINE[self.provider])
        except MessageError:
            return False
        deadline = time.monotonic() + self.send_seconds
        sent_at = time.time()
        with self.lock():
            state = self.verify_submission()
            if state is None or (self.automatic is not None and request.get("owner_generation") != self.generation):
                return self.refused()
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                source = os.fdopen(os.open(self.transcript, flags), "rb")
            except FileNotFoundError:
                if not self.registered:
                    raise
                # The first message of a conversation makes its file. The page says that it showed no file, and
                # there is none now: a file that came since then holds rows that the page has not shown.
                if request.get("transcript") != NEW or not new_place(self.transcript, os.geteuid()):
                    return False
                source = None
            with source or contextlib.nullcontext():
                if source is not None:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or request.get("transcript") != f"{info.st_dev}:{info.st_ino}":
                        return False
                    source.seek(info.st_size)
                if not self.paste(message, state, deadline):
                    return False
                # From here on the text is typed, so no failure may read as a refusal: the page would offer to send it again.
                try:
                    if source is None:
                        made = self.first_file(message, deadline)
                        if made is None:
                            seen = True  # It waits in the queue on the screen, as `received` would say.
                        else:
                            with made:
                                seen = self.received(made, message, sent_at, deadline)
                    else:
                        seen = self.received(source, message, sent_at, deadline)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise DeliveryUnconfirmed from exc
                if not seen:
                    raise DeliveryUnconfirmed
                return True

    def first_file(self, message, deadline):
        """Wait for the file that the pasted message makes, and give it open at its first byte. It is a regular
        file of this account at the registered path, and no part of that path is a link. Anything else, and no file
        inside the time limit, is an error: the text is typed, so the caller answers `unconfirmed`. None when the
        provider shows the message in its queue: it makes the file later."""
        look_at = 0
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        while True:
            try:
                source = os.fdopen(os.open(self.transcript, flags), "rb")
                break
            except FileNotFoundError:
                if time.monotonic() >= deadline:
                    raise
                if time.monotonic() >= look_at:
                    look_at = time.monotonic() + 0.25
                    if self.waits_in_queue(message):
                        return None
                time.sleep(0.03)
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or not info.st_nlink
                or not new_place(self.transcript, os.geteuid())):
            source.close()
            raise RuntimeError("The new transcript is not a regular file of the owner")
        return source

    def pane_condition(self, pane_format, marker, name):
        return (f"#{{&&:#{{==:{pane_format}:{PROGRAM_FORMAT},{marker}:{name}}},"
                f"#{{==:#{{{self.tag_option}}},{self.probe_tag}}}}}")

    def unchanged(self, state, deadline):
        """True when a new look finds the pane, the program and the living process of `state`."""
        try:
            self.remaining(deadline)
            return self.inspect(for_send=True) == ("ready", state)
        except (OSError, ValueError, subprocess.SubprocessError):
            return False

    def not_submitted(self):
        """The error for a pasted text that got no Enter."""
        return AgentEnded() if self.agent_ended() else DeliveryUnconfirmed()

    def paste(self, message, state, deadline):
        """Paste the text, look at the program and its process again, then press Enter. False or `AgentEnded`
        before the paste means that nothing was typed. After it, a failure sends no key and tries nothing again.
        The text on the screen of a registered pane is never a reason to stop.

        Raw paste (`-r`) preserves LF even when tmux emits no bracketed paste marks. A text of one line has no LF
        and keeps the plain command. Enter stays a separate key after the program check."""
        flags = "-p -r" if "\n" in message else "-p"
        marker = state[0]
        pane_format = INPUT_FORMAT if self.registered else PANE_FORMAT
        # The state of a registered pane holds the accepted name. A scratch probe has no provider process: its
        # program is the one that stands behind the armed screen, which the look below compares again.
        name = state[2] if self.registered else self.program()
        buffer = f"parlor-room-probe-{os.getpid()}"
        self.call("load-buffer", "-b", buffer, "-", data=message.encode(), timeout=self.remaining(deadline))
        try:
            if self.inspect(for_send=True) != ("ready", state):
                return self.refused()
            timeout = self.remaining(deadline)
            self.before_paste()
            try:
                # One tmux command checks the program in front and pastes, with no wait between the two.
                condition = self.pane_condition(pane_format, marker, name)
                result = self.call("if-shell", "-F", "-t", self.pane, condition,
                                   f"paste-buffer {flags} -b {buffer} -t {self.pane} ; display-message -p pasted",
                                   "display-message -p stale", timeout=timeout).strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise DeliveryUnconfirmed from exc
            if result == b"stale":
                self.nothing_pasted()
                return self.refused()
            if result != b"pasted":
                raise DeliveryUnconfirmed
            # tmux knows only the name in front, and a script that runs the agent has the name of its shell. So
            # the living process is checked here, directly before Enter.
            if self.registered and not self.unchanged(state, deadline):
                raise self.not_submitted()
            # The paste itself moves the cursor and the history, so only the first 4 fields still hold.
            condition = self.pane_condition(INPUT_FORMAT, ":".join(marker.split(":")[:4]), name)
            try:
                result = self.call("if-shell", "-F", "-t", self.pane, condition,
                                   f"send-keys -t {self.pane} Enter ; display-message -p sent",
                                   "display-message -p stale", timeout=self.remaining(deadline)).strip()
            except (OSError, subprocess.SubprocessError) as exc:
                # Enter may have arrived, so this is never `AgentEnded`.
                raise DeliveryUnconfirmed from exc
            if result == b"stale":
                raise self.not_submitted()
            if result != b"sent":
                raise DeliveryUnconfirmed
            return True
        finally:
            try:
                self.call("delete-buffer", "-b", buffer, timeout=0.2)
            except (OSError, subprocess.SubprocessError):
                audit("gate_buffer_cleanup", "failed")

    # Stop

    def at_question(self):
        """True when the last look shows a question of Claude Code that Escape answers with no (`on_question`).

        The word of the look is `dialog` or `busy` for these screens, by the words that the classifier knows. All
        pane fields, the cursor too, were equal before and after the capture: `press_stop` names that cursor to
        tmux.
        """
        if self.look is None:
            return False
        reason, lines, cursor_x, cursor_y, steady = self.look
        return reason in ("dialog", "busy") and steady is True and on_question(lines, cursor_x, cursor_y)

    def stop_word(self):
        """None when the last look allows one Escape for the turn at work, else the word of the refusal.

        Escape is allowed on two screens, and on no other one.

        The first: the look says `busy`, with the cursor on an empty prompt row and a rule line under it. `busy`
        is also the word of a pager, a question and an unknown menu, where Escape answers something else.

        The second: a question of Claude Code that `at_question` knows, with the word `dialog` or `busy`. Such a
        question is open only inside a turn, and the turn waits for its answer. Escape there says no: nothing of
        the asked action runs, and the turn ends (the trial with Claude Code 2.1.356 in
        docs/designs/stop-a-turn.md, section 6: 10 of 10). It never says yes. A screen that only looks like such
        a question, and every other menu, refuses as before.

        The page offers Stop by this same test.
        """
        if self.look is None:
            return "unknown"
        reason, lines, cursor_x, cursor_y, _ = self.look
        if reason == "ready":
            return "ended"
        if self.at_question():
            return None
        if reason != "busy":
            return reason if reason in ("dialog", "draft") else "unknown"
        _, empty_rows, prompt_cursor_x = self.screen_hints()
        if not on_empty_prompt(lines, cursor_x, cursor_y, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x):
            return "dialog"
        # The rows where `classify_terminal` looks for a dialog. In vim INSERT, Escape changes only the mode.
        band = lines[max(0, cursor_y - 3):]
        if any(badge in row for row in band for badge in VIM_BADGES):
            return "unknown"
        if any("compacting" in row.casefold() for row in band):
            return "unknown"
        return None

    def press_stop(self, state, deadline):
        """Press Escape once: `pressed`, `stale` (tmux saw another pane state, program or tag, and no key left)
        or `unclear` (the key may have left). `state` is `(pane fields, generation, program)` of the look that
        `stop_word` allowed. It types no text and uses no buffer. No other place sends this key, and nothing here
        sends it twice.

        At a question the cursor of the look is part of the tmux condition: it stands on the chosen row, and it
        moves when the question is answered in the terminal or the choice changes. Then the answer is `stale`.
        A question has no prompt row, and no message comes back after it: `clear_returned` then does nothing."""
        self.pressed = None
        if self.stop_word() is not None:
            return "stale"
        marker, _, name = state
        _, lines, cursor_x, cursor_y, _ = self.look
        if self.at_question():
            prefix = None
            condition = self.pane_condition(CURSOR_FORMAT, f"{marker}:{cursor_x}:{cursor_y}", name)
        else:
            # The prefix of the prompt row, for the look at a message that came back.
            prefix = lines[cursor_y][:cursor_x].ljust(cursor_x)
            condition = self.pane_condition(INPUT_FORMAT, marker, name)
        try:
            timeout = self.remaining(deadline)
        except TimeoutError:
            return "stale"
        try:
            # One tmux command checks the pane, the program in front and the tag, and presses the key.
            result = self.call("if-shell", "-F", "-t", self.pane, condition,
                               f"send-keys -t {self.pane} Escape ; display-message -p pressed",
                               "display-message -p stale", timeout=timeout).strip()
        except (OSError, subprocess.SubprocessError):
            return "unclear"
        if result == b"stale":
            return "stale"
        if result != b"pressed":
            return "unclear"
        self.pressed = (state, deadline, prefix, time.monotonic())
        return "pressed"

    def clear_returned(self, text):
        """After `press_stop` said `pressed`: look once more, and answer whether a text stands in the box.

        Escape in the first seconds of a turn puts the person's message back into the box, where the next
        message would be glued to it. Ctrl+U is pressed once, and only when the box was empty at the look before
        Escape, now holds exactly `text` on one row with the cursor at its end, and shows no turn. The cursor of
        this look is part of the tmux condition, so a key typed after the look leaves everything in place. Any
        other text stays, and the answer is True; so is it for a screen that this look cannot read. There is no
        second try.

        After an Escape at a question there is no prompt row to compare (`press_stop` kept no prefix): no look, no
        key, and the answer is False.
        """
        pressed, self.pressed = self.pressed, None
        if pressed is None or pressed[2] is None:
            return False
        state, deadline, prefix, at = pressed
        try:
            wait = max(0, at + self.clear_wait - time.monotonic())
            if deadline - time.monotonic() - wait < 0.2:
                return False
            time.sleep(wait)
            reason, seen = self.inspect()
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        if self.look is None:
            return False
        _, lines, cursor_x, cursor_y, steady = self.look
        wanted = prefix + text if isinstance(text, str) and text else None
        # The words of a question can be those of the returned message itself: it is still a text in the box.
        if (reason == "dialog" and wanted is not None and cursor_y < len(lines)
                and lines[cursor_y].rstrip() != prefix.rstrip()
                and any(len(row) > len(prefix) and wanted.startswith(row) for row in lines[:cursor_y + 1])):
            reason = "draft"
        if reason != "draft":
            # `unknown` is also the word of a text over two rows, with the cursor under the prompt row: it
            # stays, and the person is told to look. Every other word shows an empty box or no box.
            return reason == "unknown"
        if (wanted is None or seen != state[:2] or not steady
                or lines[cursor_y] != wanted.rstrip(" ") or cursor_x != len(wanted)
                or cursor_y + 1 >= len(lines) or not is_rule_line(lines[cursor_y + 1])
                or screen_busy(lines, cursor_y=cursor_y)):
            return True
        try:
            return self.guarded_key(state, cursor_x, cursor_y, "C-u", deadline) != b"cleared"
        except (OSError, subprocess.SubprocessError):
            return True

    def guarded_key(self, state, x, y, key, deadline, *, enable=False, rows=None):
        condition = self.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
        if rows is not None:
            prompt = rows_condition(rows, (y,))
            if prompt is None:
                return b"stale"
            condition = f"#{{&&:{condition},{prompt}}}"
        restore = f"select-pane -e -t {self.pane} ; " if enable else ""
        word = {"C-u": "cleared", "Enter": "sent", "C-s": "swapped"}[key]
        return self.call("if-shell", "-F", "-t", self.pane, condition,
                         f"{restore}send-keys -t {self.pane} {key} ; display-message -p {word}",
                         f"{restore}display-message -p stale", timeout=self.remaining(deadline)).strip()

    # The number of one row of a menu

    def pane_size(self):
        """`(columns, rows)` of the pane, or None."""
        found = re.fullmatch(r"([1-9][0-9]{0,4}):([1-9][0-9]{0,4})",
                             self.call("display-message", "-p", "-t", self.pane, SIZE_FORMAT).decode().strip())
        return (int(found[1]), int(found[2])) if found else None

    def menu_condition(self, state, size, places):
        """The condition that the pane, its size, the cursor of the last look, the program, the tag and the rows
        `places` of that look are as they were, or None."""
        if self.look is None or not self.look[4]:
            return None
        _, rows, x, y, _ = self.look
        shown = rows_condition(rows, places)
        if shown is None:
            return None
        pane = self.pane_condition(f"{CURSOR_FORMAT}:{SIZE_FORMAT}", f"{state[0]}:{x}:{y}:{size[0]}:{size[1]}", state[2])
        return f"#{{&&:{pane},{shown}}}"

    def menu_stands(self, state, size, places):
        """True when tmux itself finds these rows at their places. It presses nothing. A tmux that does not know the
        search says no."""
        condition = self.menu_condition(state, size, places)
        return condition is not None and self.call(
            "if-shell", "-F", "-t", self.pane, condition, "display-message -p stands",
            "display-message -p stale").strip() == b"stands"

    def press_number(self, state, size, places, place, number, deadline):
        """Type the one digit `number` as text: `pressed`, `stale` (no key left) or `unclear` (it may have left).

        `place` is the row of the last look that starts with this number. The function reads that row itself: a row with
        another number, with "always" or with "Persist", and every text that is not one digit from 1 to 9, gets no key.
        `places` are the other rows of the menu. One tmux command compares all of them and types the digit. No other
        place types a number, and nothing here does it twice."""
        if self.look is None or not isinstance(number, str) or not re.fullmatch("[1-9]", number):
            return "stale"
        rows = self.look[1]
        row = rows[place] if 0 <= place < len(rows) else ""
        found = NUMBER_ROW.fullmatch(row)
        if found is None or found[1] != number or any(word in row.casefold() for word in NEVER_PRESSED):
            return "stale"
        condition = self.menu_condition(state, size, (*places, place))
        if condition is None:
            return "stale"
        try:
            timeout = self.remaining(deadline)
        except TimeoutError:
            return "stale"
        try:
            result = self.call("if-shell", "-F", "-t", self.pane, condition,
                               f"send-keys -l -t {self.pane} {number} ; display-message -p pressed",
                               "display-message -p stale", timeout=timeout).strip()
        except (OSError, subprocess.SubprocessError):
            return "unclear"
        return {b"pressed": "pressed", b"stale": "stale"}.get(result, "unclear")

    @staticmethod
    def remaining(deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Probe timed out")
        return min(remaining, 0.6)

    def waits_in_queue(self, message):
        """True when the screen of the provider shows the message in its queue. Only Gemini needs it: Claude records it."""
        return False

    def received(self, source, message, sent_at, deadline):
        total = 0
        look_at = 0
        while time.monotonic() < deadline and total < MAX_TRANSCRIPT_DELTA:
            if time.monotonic() >= look_at:
                look_at = time.monotonic() + 0.25
                if self.waits_in_queue(message):
                    return True
            offset = source.tell()
            line = source.readline(MAX_TRANSCRIPT_DELTA - total)
            if not line.endswith(b"\n"):
                source.seek(offset)
                time.sleep(0.03)
                continue
            total += len(line)
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if matches_receipt(row, self.provider, message, sent_at):
                return True
        return False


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--arm", action="store_true", help="arm one input after verifying the idle test pane")
    mode.add_argument("--disarm", action="store_true", help="clear the test pane's pending input ticket")
    args = parser.parse_args()
    gate = Gate(json.loads(args.config.read_text(encoding="utf-8")))
    if args.arm:
        gate.arm()
        return
    if args.disarm:
        gate.disarm()
        return
    serve(gate)


def serve(gate):
    clear_socket(gate.endpoint)
    with unix_server(gate.endpoint, Handler) as server:
        server.gate = gate
        server.service_actions = owner_sweeps()
        try:
            server.serve_forever()
        finally:
            gate.endpoint.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
