"""Live input for one registered Claude session.

Send pastes one literal line into the verified foreground session. The
transcript confirms delivery, which may happen after the current reply.

Stop presses Escape once for the turn that the page showed. Escape names no
turn, so the gate proves what it can: the screen shows a turn at work with the
cursor on the empty prompt, the transcript's latest turn is the named one, and
tmux compares the pane, the program and the owner tag in the command that
presses the key. One turn gets one Escape, and two Escapes are 5 seconds apart.
A question of Claude Code that the gate knows is the second screen: Escape says
no to it and the turn ends, and tmux compares the cursor on the chosen row too.
A turn that starts, or a menu that opens, in the milliseconds between the look
and the key is not seen (docs/security-model.md, "Input gates").
"""

import argparse
import contextlib
import json
import os
import re
import secrets
import socketserver
import stat
import subprocess
import threading
import time
from pathlib import Path

from . import files, pictures
from .audit import audit
from .local_socket import clear_socket, peer_identity, unix_server
from .messages import MAX_JSON, typed_text, validate_message
from .permission_relay import VERBS as PERMISSION_VERBS, permission_reply
from .pictures import owner_sweeps
from .terminal_gate import AgentEnded, CURSOR_FORMAT, DeliveryUnconfirmed, VIM_BADGES
from .terminal_owner import RegisteredGate, read_registration
from .terminal_readiness import PROMPT_PREFIXES, box_top, cells, is_rule_line, picture_box, shows
from .transcript import (
    CLAUDE_INTERRUPTS, HistoryScan, MAX_HISTORY_SCAN, MAX_RECORD, MAX_TAIL, NEW, claude_enqueued, claude_hidden,
    claude_user_text, complete_lines_backwards, is_written, matches_receipt, new_place, picture_record, proofs,
)


TURN_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
# Controls whose target the Claude terminal cannot identify.
UNSUPPORTED = ("edit", "delete", "run", "steer")
# Between any two Escapes, and after the start of the gate: Escape twice can open the history of Claude Code.
STOP_PAUSE = 5
# One stop, from the first look to the answer. The server waits 1.5 seconds.
STOP_DEADLINE = 1.3
# How many pressed turns the gate remembers. Only the latest turn of the transcript can be stopped at all.
PRESSED_TURNS = 64
# Separate waits let a picture sign and pasted text be verified independently.
TEXT_WAIT = 1.5
SIGN_WAIT = TEXT_WAIT
# The sign of a picture at the end of the box, its row breaks taken out. Claude Code counts the pictures of its whole
# life, also those that were never sent, so the number says nothing about this message.
LAST_SIGN = re.compile(r"\[Image ?#([0-9]{1,6})\] ?\Z")
# The sign of a folded text at the end of the box, its white space taken out. It shares the counter of the pictures.
PASTED_SIGN = re.compile(r"\[Pastedtext#([0-9]+)(?:\+[0-9]+lines?)?\]\Z")


def last_number(box):
    """The number of the picture sign at the end of the box, or None."""
    found = LAST_SIGN.search(box.replace("\n", ""))
    return found[1] if found else None


def shown_number(box):
    """The number the box shows for the pictures of the session: the picture sign or the folded text sign at its end,
    and `0` when it shows none. One sign can stand at the end of a box, so one search is enough."""
    found = LAST_SIGN.search(box.replace("\n", "")) or PASTED_SIGN.search(bare(box))
    return int(found[1]) if found else 0


def bare(text):
    """A text with no white space, to compare what a terminal wrapped or spaced."""
    return "".join(text.split())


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
    # The `PermissionRelay` that the helper attached, or None.
    permissions = None

    def __init__(self, config):
        if config.get("provider") != "claude":
            raise ValueError("Register one Claude session")
        super().__init__(config)
        stop = self.automatic.get("stop")
        # The owner turns Stop off alone with `"stop": false`.
        self.stop_enabled = stop is not False
        if stop is None or stop is False:
            # The records of Claude Code that the transcript reader knows.
            self.interrupt_prefixes = CLAUDE_INTERRUPTS
        else:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.startswith("[") and item.isprintable()
                               for item in prefixes)):
                raise ValueError("Interrupt history needs reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)
        # The memory of Stop. It ends with the gate, so the pause also runs from the start of the gate.
        self.pressed_turns = []
        self.last_escape = time.monotonic()
        # Where the conversations of this session lie: `follow` leaves it for no path. Claude Code keeps the files
        # of one project in one folder, so the folder of the registered transcript is the root when none is named.
        root = config.get("transcript_root")
        if root is not None and (not isinstance(root, str) or not Path(root).is_absolute()):
            raise ValueError("The transcript root must be an absolute path")
        self.transcript_root = Path(root) if root is not None else self.transcript.parent
        # Requests of the send socket pass one at a time; only a running picture send lets others go by.
        self.turnstile, self.picturing = threading.RLock(), False

        # An attended gate starts through the helper instead of serve(). Its wake socket is separate.
        if hasattr(self, "helper") and not hasattr(self, "wake"):
            self.announce()

    def rediscover(self):
        """The start of a gate and a wake call this with no look before it, so the rule of `find_again` is here too:
        with no file, another process in the session is another agent."""
        found = is_written(self.transcript) and super().rediscover()
        if found:
            # `search` did this already for the process that it took. A second time changes nothing.
            ClaudeGate.relinked(self)
        return found

    def relinked(self):
        """On the path of `search`, so a helper that asks for the word gets it too: the pictures folder names
        the socket of the new process."""
        super().relinked()
        if getattr(self, "announced", False):
            self.announce()

    def received(self, source, message, sent_at, deadline):
        """`Gate.received`, and whether the row that proved the send was the enqueue at Enter or the prompt itself.
        The word is written here and nowhere else: `waits_in_queue` is False for Claude, so a send that the gate
        accepts always comes through here, and a send that it refuses is no send."""
        start = source.tell()
        seen = super().received(source, message, sent_at, deadline)
        stop = source.tell()
        self.queued = bool(seen) and self.enqueued(source, start, stop, message, sent_at)
        return seen

    def enqueued(self, source, start, stop, message, sent_at):
        """True when the first row between `start` and `stop` that proves `message` is a queue enqueue. The gate has
        read these rows once already, and this pass ends at the row that it matched."""
        source.seek(start)
        while source.tell() < stop:
            try:
                row = json.loads(source.readline())
            except (ValueError, RecursionError):
                continue
            if matches_receipt(row, "claude", message, sent_at):
                return claude_enqueued(row)
        return False

    # The transcript

    def follow(self, path, owner_process=None):
        """Move the gate to the conversation that its process has now: Claude Code after `/clear` writes another
        file. True when the gate is at `path` after the call, and False when it stays where it was.

        The helper names the path; nothing here looks for a file. `owner_process`, the PID and the start ticks of
        the process whose conversation `path` is, must be the registered process when it is given, and the
        registered process must live in front of the pane. The path lies inside the transcript root, no part of it
        is a link, and its folder is a folder of this account. The file may be missing, as before a first message;
        one that is there is a regular file of this account. A send, a stop or a wake that holds the input lock
        refuses the move; the helper asks again.

        Another path gives the gate a new generation: a draft, a receipt and a Stop that the page holds for the old
        conversation name the old generation and are refused. The same path changes nothing, so the helper can
        call this before each input.

        A wake endpoint pins the file itself. A move pins the file of the new conversation; when that file comes
        later, the next call with the same path pins it. A pinned file never changes by a call with the same path.
        """
        try:
            word = self.try_follow(path, owner_process)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            word = "refused"
        if word != "same":
            audit("gate_follow", word)
        return word != "refused"

    def try_follow(self, path, owner_process):
        path = os.fspath(path)
        if not isinstance(path, str) or not os.path.isabs(path) or "\x00" in path:
            return "refused"
        if owner_process is not None and owner_process != {"pid": self.owner_pid, "start_ticks": self.owner_ticks}:
            return "refused"
        if not self.owner_current():
            return "refused"
        root = os.path.realpath(self.transcript_root)
        # `new_place` takes only a path with no link in it, so this compares real paths.
        if not new_place(path, self.uid) or os.path.commonpath([path, root]) != root:
            return "refused"
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            info = None
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid):
            return "refused"
        # Only the wake endpoint (room/wake_owner.py) has a pin.
        pin = getattr(self, "pin", None)
        if Path(path) == self.transcript:
            if callable(pin) and self.transcript_identity is None:
                self.transcript_identity = pin()
            return "same"
        with self.lock():
            self.transcript = Path(path)
            if callable(pin):
                self.transcript_identity = pin()
            self.generation = secrets.token_hex(16)
            self.look = None
            self.pressed = None
        return "accepted"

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

    def latest_turn(self, source):
        """`(id, text)` of the operator prompt that started the latest turn. The ID is None without a turn or
        without a valid ID; the text is None for a prompt that is not one plain text."""
        turn = text = None
        for row in self.rows(source):
            if self.interrupt_prefixes and self.interrupted(row):
                turn = text = None
            elif turn_prompt(row):
                uuid = row.get("uuid")
                turn = uuid if isinstance(uuid, str) and TURN_ID.fullmatch(uuid) else None
                text = claude_user_text(row)
        return turn, text

    def current_turn(self, source):
        """The record id of the operator prompt that started the latest turn, or None."""
        return self.latest_turn(source)[0]

    def controls(self):
        result = {"send": True, "queue": False, "stop": False}
        result.update(dict.fromkeys(UNSUPPORTED, False))
        return result

    def status(self):
        # Only this gate's own picture send hides the screen. A wake in another thread does not, as before.
        if self.picturing:
            return {"ready": False, "reason": "busy", "available": True, "generation": self.generation,
                    "owner_process": {"pid": self.owner_pid, "start_ticks": self.owner_ticks},
                    "pictures": True, "files": True, "controls": dict.fromkeys(self.controls(), False)}
        result = super().status()
        result["pictures"] = result["files"] = True
        result["controls"] = self.controls()
        result["turn"] = None
        # A question that Stop can answer with no is open (`at_question`). The look gives it no phase when its
        # word is `dialog`, and its turn is not over: the turn is read for it too. No other `dialog` has this word.
        question = result["question"] = self.at_question()
        if result["phase"] == "busy" or question:
            try:
                source = self.open_transcript(None)
            except OSError:
                source = None
            if source is not None:
                with source:
                    result["turn"] = self.current_turn(source)
        # The look is the one that `super().status()` made. A turn with no ID, or one that already got its
        # Escape, is not offered.
        turn = result["turn"]
        result["controls"]["stop"] = bool(
            self.stop_enabled and (result["reason"] == "busy" or question) and turn is not None
            and turn not in self.pressed_turns and self.trial.word is None and self.stop_word() is None)
        if self.permissions is not None and self.permissions.offered(result["reason"]):
            result["permissions"] = True
        return result

    def picture_session(self):
        # A tmux tag can be shared by several agents. The endpoint belongs to just this gate.
        member = getattr(getattr(self, "helper", None), "id", None)
        return pictures.digest(json.dumps([str(self.endpoint), self.session_id, member]))

    def announce(self):
        self.announced = True
        with contextlib.suppress(OSError, ValueError):
            owner = pictures.Owner()
            owner.place.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = pictures.OwnPlace(owner.place.path / "gates", owner.place.path)
            name = f"{self.owner_pid}.json"
            data = json.dumps({"socket": str(self.endpoint)}).encode()
            if owner.gate(self.owner_pid) != data:
                folder.write(name, data)

    def show(self, request, stream, pid, uid):
        from .room.members import Identity

        size = request.get("size")
        process = {"pid": self.owner_pid, "start_ticks": self.owner_ticks}
        if (uid != self.uid or not self.owner_current() or not Identity.descends(pid, uid, process)
                or type(size) is not int or not 0 < size <= pictures.SHOW_BYTES
                or not isinstance(request.get("caption"), str)):
            return {"accepted": False}
        data = stream.read(size)
        if len(data) != size:
            return {"accepted": False}
        if hasattr(self, "helper"):
            with self.turnstile:
                self.helper.keep_up()
        calls = {}
        with self.open_transcript(None) as source:
            # A partial tail cannot exclude a second open call.
            if os.fstat(source.fileno()).st_uid != self.uid:
                return {"accepted": False}
            while line := source.readline(MAX_RECORD + 1):
                if len(line) > MAX_RECORD or not line.endswith(b"\n"):
                    return {"accepted": False}
                if b'"tool_use"' not in line and b'"tool_result"' not in line:
                    continue
                row = json.loads(line)
                if not isinstance(row, dict) or claude_hidden(row):
                    continue
                message = row.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                for block in content if isinstance(content, list) else ():
                    if not isinstance(block, dict):
                        continue
                    if row.get("type") == "user" and block.get("type") == "tool_result":
                        calls.pop(block.get("tool_use_id"), None)
                    elif row.get("type") == "assistant" and block.get("type") == "tool_use":
                        inputs = block.get("input")
                        command = inputs.get("command") if isinstance(inputs, dict) else None
                        if (isinstance(command, str) and re.search(r"(?:^|[\s/])parlor-room\s+show(?:\s|$)", command)
                                and pictures.is_name(block.get("id"))):
                            calls[block["id"]] = True
        if len(calls) != 1 or not self.owner_current() or not Identity.descends(pid, uid, process):
            return {"accepted": False, "reason": "Run it alone"}
        caption = pictures.one_line(request["caption"])
        value = pictures.issue(data, caption, self.picture_session(), next(iter(calls)))
        return {"accepted": True, "picture": value, "caption": caption}

    def send_pictures(self, request, uid, records):
        if uid != self.caller_uid:
            return {"state": "unsent"}
        deadline = time.monotonic() + 8

        def submit(attempt):
            message = typed_text(request.get("text"))
            validate_message(message, multiline=True, pictures=True)
            try:
                with self.turnstile:
                    if hasattr(self, "helper"):
                        self.helper.keep_up()
                    held = self.lock()
                    self.picturing = True
            except BlockingIOError:
                attempt.reason = "busy"
                return
            with held, contextlib.ExitStack() as stack:
                stack.callback(setattr, self, "picturing", False)
                state = self.verify_submission()
                # A relink on trial takes one plain line and no other key.
                if (state is None or self.trial.word is not None
                        or request.get("owner_generation") != self.generation):
                    return
                try:
                    source = self.open_transcript(request)
                except FileNotFoundError:
                    if request.get("transcript") != NEW or not new_place(self.transcript, self.uid):
                        return
                    start = 0
                else:
                    if source is None:
                        return
                    with source:
                        info = os.fstat(source.fileno())
                        if info.st_uid != self.uid:
                            return
                        start = info.st_size
                delivery = PictureSend(self, state, deadline, attempt)
                sent_at = time.time()
                with contextlib.suppress(subprocess.SubprocessError):
                    if delivery.type_message(message):
                        delivery.receipt(request, start, sent_at, message)

        return pictures.attempt(request.get("submission"), records, submit)

    def put_file(self, request, uid, data):
        """Keep one file for the agent to read. It types nothing and holds no input lock: the message that names the file
        is an ordinary send that follows."""
        if uid != self.caller_uid:
            return {"accepted": False}
        if hasattr(self, "helper"):
            with getattr(self, "turnstile", None) or contextlib.nullcontext():
                self.helper.keep_up()
        if not self.enabled() or not self.owner_current() or request.get("owner_generation") != self.generation:
            return {"accepted": False}
        header = request["file"]
        return {"accepted": True, "path": files.OwnFiles().keep(header["id"], header["name"], data)}

    # Stop

    def stop(self, request, uid):
        """One stop request: the answer, and one `gate_stop` record with the turn's ID and the word, and nothing
        of the screen. `{"accepted": True, "result": "pressed", "text_left": bool}` after one Escape, else
        `{"accepted": False, "reason": word}`: `ended` (the turn is another one or none), `dialog` (a menu or a
        question that is not one of the known questions; at a known one the Escape says no), `draft`,
        `unknown`, `busy` (a send or a wake holds the lock), `again` (pressed for this turn, or too soon),
        `off`, or `unconfirmed` (the key may have left; the turn counts as pressed)."""
        turn = request.get("turn") if isinstance(request, dict) else None
        formed = isinstance(turn, str) and TURN_ID.fullmatch(turn) is not None
        attempt = {"armed": False}
        text_left = False
        try:
            word = "unknown"
            if formed and uid == self.caller_uid and request.get("type") == "stop":
                word, text_left = self.try_stop(request, turn, attempt)
        except Exception:  # Whatever failed: a clean "no" only while no key can have left.
            word = "unconfirmed" if attempt["armed"] else "unknown"
        result = word if word in ("pressed", "unconfirmed") else "refused"
        fields = {"correlation_id": turn} if formed else {}
        audit("gate_stop", result, code=word, **fields)
        if word == "pressed":
            return {"accepted": True, "result": "pressed", "text_left": text_left}
        return {"accepted": False, "reason": word}

    def gone_or(self, word):
        """`ended` when another program is in front of the pane, else `word`."""
        return "ended" if self.agent_ended() else word

    def try_stop(self, request, turn, attempt):
        """Section 4 of docs/designs/stop-a-turn.md, points 1 to 6 in order: `(word, text_left)`."""
        if not self.stop_enabled:
            return "off", False
        if request.get("owner_generation") != self.generation:
            return "unknown", False
        deadline = time.monotonic() + STOP_DEADLINE
        try:
            held = self.lock()
        except BlockingIOError:
            return "busy", False
        with held:
            # 1 and 2: the switch, the pane, the process and the program, and one look at the screen. The four
            # pane fields are compared inside `inspect`, the program here, before and after the capture.
            name = self.program()
            reason, state = self.inspect()
            if request.get("owner_generation") != self.generation:
                return "unknown", False
            if self.trial.word is not None:
                # A relink on trial takes one plain line and no other key.
                return "unknown", False
            if reason == "off":
                return "off", False
            if state is None or self.look is None:
                return self.gone_or("unknown"), False
            if not self.program_accepted(name) or not self.owner_current():
                return self.gone_or("ended"), False
            if self.program() != name:
                return self.gone_or("unknown"), False
            word = self.stop_word()
            if word is not None:
                return word, False
            # 3: the transcript is the named file, and its latest turn is the named turn.
            try:
                source = self.open_transcript(request)
            except OSError:
                source = None
            if source is None:
                return "ended", False
            with source:
                latest, text = self.latest_turn(source)
            if latest != turn:
                return "ended", False
            # 5 before 4: the memory is taken before the key goes out, so no failure can press again.
            now = time.monotonic()
            if turn in self.pressed_turns or now - self.last_escape < STOP_PAUSE:
                return "again", False
            self.pressed_turns = [*self.pressed_turns[1 - PRESSED_TURNS:], turn]
            self.last_escape = now
            attempt["armed"] = True
            # 4: one tmux command with the pane fields, the program and the owner tag, and one key.
            pressed = self.press_stop((*state, name), deadline)
            if pressed == "stale":
                # tmux pressed nothing, so the turn is free again. The pause stays.
                attempt["armed"] = False
                self.pressed_turns.remove(turn)
                return self.gone_or("unknown"), False
            if pressed != "pressed":
                return "unconfirmed", False
            attempt["armed"] = False
            # 6: a message that came back into the box.
            try:
                return "pressed", self.clear_returned(text)
            except Exception:  # The key is out, and that is the answer.
                return "pressed", False


class PictureBoxRedrawing(ValueError):
    """The composer is visible but its cursor does not agree with its text."""


class PictureWaitExpired(ValueError):
    """The expected composer did not become readable and ready in time."""


def drawn_row(rows, y):
    """The last text row of the drawn composer, or None. The cursor can still stand on a row of the box from before,
    but a cursor on a prompt outside the composer belongs to something else."""
    if box_top(rows, y) is not None:
        return y
    last = next((at for at in range(len(rows) - 2, 0, -1) if is_rule_line(rows[at + 1])), None)
    top = None if last is None else box_top(rows, last)
    if top is None or (not top < y <= last and y < len(rows) and rows[y].lstrip().startswith(PROMPT_PREFIXES)):
        return None
    return last


class PictureSend:
    """One locked sequence. Every wait accepts only the previous box or the expected next box."""

    def __init__(self, gate, state, deadline, attempt):
        self.gate, self.state, self.deadline, self.attempt = gate, state, deadline, attempt
        self.ours = ""
        self.pasted = False
        self.wait_until = deadline
        self.pane = gate.pane

    def look(self, off=False):
        gate = self.gate
        gate.remaining(self.deadline)
        if not gate.owner_current() or gate.program() != self.state[2]:
            raise ValueError
        reason, seen = gate.inspect(input_off=off)
        marker = self.state[0].rsplit(":", 1)[0] + f":{int(off)}"
        if (seen != (marker, self.state[1]) or not gate.look
                or gate.pane != self.pane or reason == "dialog" or not gate.program_accepted(self.state[2])
                or gate.program() != self.state[2] or not gate.owner_current() or not gate.enabled()):
            raise ValueError
        _, rows, x, y, steady = gate.look
        # The session name and draft can contain status words. Scan outside the composer.
        last = drawn_row(rows, y)
        top = box_top(rows, last) if last is not None else None
        above = rows[max(0, top - 2):top] if top is not None else rows[:1]
        band = "\n".join(above + rows[(y if last is None else last) + 1:])
        if any(badge in band for badge in VIM_BADGES) or "compacting" in band.casefold():
            raise ValueError
        aside = r"stashed|saved prompt|prompt saved|ctrl\+s.*(?:restore|bring back|swap)|draft.*aside"
        if not self.attempt.aside and re.search(aside, band, re.I):
            self.attempt.reason = "draft"
            raise ValueError
        _, empty, cursor = gate.screen_hints()
        box = picture_box(rows, x, y, empty_rows=empty, prompt_cursor_x=cursor)
        if box is None:
            # A cursor at the drawn end can identify the composer for polling only.
            if last is not None and picture_box(rows, cells(rows[last]) or 2, last,
                                                empty_rows=empty, prompt_cursor_x=cursor) is not None:
                raise PictureBoxRedrawing
            raise ValueError
        if not steady:
            raise ValueError
        return box, (marker, *self.state[1:]), x, y

    def whole_box(self, until, *, off=False):
        while time.monotonic() < until:
            try:
                look = self.look(off)
            except PictureBoxRedrawing:
                pause = until - time.monotonic()
                if pause > 0:
                    time.sleep(min(0.025, pause))
            else:
                if time.monotonic() < until:
                    return look
                break
        raise PictureWaitExpired

    def text_fits(self, box, before, message):
        """True when the box holds `before` and the text, with at most one space between them: Claude Code 2.1.358 puts
        one there. It folds a long text into a sign with the number of its line breaks."""
        number = last_number(before)
        if number is None:
            return shows(box, before + message)
        if any(shows(box, before + gap + message) for gap in ("", " ")):
            return True
        folded = PASTED_SIGN.search(bare(box))
        if not folded or int(folded[1]) <= int(number):
            return False
        breaks = message.count("\n")
        lines = f" +{breaks} line{'s' if breaks > 1 else ''}" if breaks else ""
        sign = f"[Pasted text #{folded[1]}{lines}]"
        return any(shows(box, before + gap + sign) for gap in ("", " "))

    def new_sign(self, number):
        """A box that holds what we typed, one space at most before it, and one picture sign whose number is larger
        than `number`, and nothing else. Claude Code counts the pictures of its whole session, so the gate takes the
        number that the box shows."""
        ours = self.ours

        def fits(box):
            found = LAST_SIGN.search(box.replace("\n", ""))
            if found is None or int(found[1]) <= number:
                return False
            return (shows(box, ours + found[0])
                    or (bool(ours) and not ours.endswith(" ") and shows(box, ours + " " + found[0])))

        return fits

    def expect(self, wanted, previous, wait=TEXT_WAIT):
        """Wait for the next box. `wanted` holds the boxes that fit, or is a function that knows one."""
        fits = wanted if callable(wanted) else lambda box: any(shows(box, value) for value in wanted)
        until = min(self.wait_until, time.monotonic() + wait)
        while time.monotonic() < until:
            box = self.whole_box(until)[0]
            if fits(box):
                self.ours = box
                return
            if not any(shows(box, value) for value in previous):
                raise ValueError
            time.sleep(min(0.025, max(0, until - time.monotonic())))
        raise PictureWaitExpired

    def paste(self, value, wanted, wait=TEXT_WAIT, picture=False):
        gate = self.gate
        name = "parlor-" + secrets.token_hex(8)
        gate.call("load-buffer", "-b", name, "-", data=value.encode(), timeout=gate.remaining(self.deadline))
        try:
            box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
            if box != self.ours:
                raise ValueError
            condition = gate.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
            flags = "-p -r" if "\n" in value else "-p"
            result = gate.call("if-shell", "-F", "-t", self.pane, condition,
                               f"paste-buffer {flags} -b {name} -t {self.pane} ; display-message -p pasted",
                               "display-message -p stale", timeout=gate.remaining(self.deadline))
            if result.strip() != b"pasted":
                raise ValueError
            self.pasted = True
        finally:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                gate.call("delete-buffer", "-b", name, timeout=0.2)
        plain = self.ours + value
        try:
            self.expect(wanted, (self.ours, plain, f"{self.ours} {value}"), wait)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            # What stands there now is ours when it is the box from before, with or without what was pasted. Claude Code
            # can add white space, and a path can stay a path. The one sign of a pasted picture is ours with any number.
            # Any other box is not ours, and `cleanup` leaves it alone.
            seen = None
            try:
                if isinstance(error, PictureWaitExpired):
                    box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))[0]
                else:
                    box = self.look()[0]
                fits = wanted(box) if callable(wanted) else any(shows(box, value) for value in wanted)
                if fits or bare(box) in (bare(self.ours), bare(plain)) or (picture and self.new_sign(-1)(box)):
                    seen = box
            finally:
                self.ours = seen
            raise

    def guarded(self, key):
        gate = self.gate
        box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
        if box != self.ours or not box:
            return False
        condition = gate.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
        enable = f"select-pane -e -t {self.pane}"
        # Arm the independent timer first, in the same tmux command that disables input.
        freeze = (f'run-shell -b -d 2 -C "{enable}" ; select-pane -d -t {self.pane} ; '
                  'display-message -p frozen')
        if gate.call("if-shell", "-F", "-t", self.pane, condition, freeze, "display-message -p stale",
                     timeout=gate.remaining(self.deadline)).strip() != b"frozen":
            return False
        restored = False
        try:
            time.sleep(0.1)
            # Keep the retry well inside the independent input restore timer.
            box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + 0.5), off=True)
            if box != self.ours:
                return False
            gate.remaining(self.deadline)
            if key == "Enter":
                self.attempt.state = "unsure"
            result = gate.guarded_key(state, x, y, key, self.deadline, enable=True)
            restored = result in (b"sent", b"cleared", b"stale")
            if result == b"stale":
                self.attempt.state = "unsent"
            return result == (b"sent" if key == "Enter" else b"cleared")
        finally:
            if not restored:
                gate.call("select-pane", "-e", "-t", self.pane)

    def type_message(self, message):
        attempt = self.attempt
        box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
        try:
            # Claude Code counts the pictures of its whole session, so the sign of this send takes the number that
            # comes after the number that the box shows before it.
            number = shown_number(box)
            if box:
                attempt.reason = "draft"
                if "[Image #" in box or self.gate.guarded_key(state, x, y, "C-s", self.deadline) != b"swapped":
                    return False
                attempt.aside = True
                self.expect(("",), (box,))
                attempt.reason = ""
            for path in pictures.checked_paths(attempt):
                if not path.isprintable():
                    return False
                self.paste(path, self.new_sign(number), SIGN_WAIT, picture=True)
                number = shown_number(self.ours)
            if message:
                before = self.ours
                self.paste(message, lambda box: self.text_fits(box, before, message))
            sent = self.guarded("Enter")
            if sent:
                attempt.aside = False
            return sent
        finally:
            if attempt.state == "unsent":
                try:
                    self.cleanup()
                finally:
                    if self.pasted:
                        with contextlib.suppress(Exception):
                            if self.gate.program() == self.state[2]:
                                attempt.reason = "attached"

    def cleanup(self):
        self.wait_until = self.deadline
        if not self.pasted and not self.attempt.aside:
            return
        if self.ours is None:
            # Without an identified paste, only an already empty box permits restoring a draft.
            box = self.look()[0]
        else:
            box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))[0]
        while box and box == self.ours and time.monotonic() < self.deadline:
            if not self.guarded("C-u"):
                return
            previous = box
            self.expect(lambda seen: seen != previous, (previous,))
            box = self.ours
            if not bare(previous).startswith(bare(box)):
                self.ours = None
                return
        if not box:
            self.pasted = False
        if not box and self.attempt.aside:
            box, state, x, y = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))
            if not box and self.gate.guarded_key(state, x, y, "C-s", self.deadline) == b"swapped":
                self.attempt.aside = False

    def receipt(self, request, start, sent_at, message):
        expected = [Path(path).name for path, _ in self.attempt.files]
        hashes = {pictures.digest(message), pictures.digest(message.strip())}
        last = start
        while time.monotonic() < self.deadline:
            try:
                source = self.gate.open_transcript(None if request["transcript"] == NEW else request)
            except FileNotFoundError:
                source = None
            if source:
                with source:
                    info = os.fstat(source.fileno())
                    if info.st_uid != self.gate.uid:
                        return
                    size = info.st_size
                    if size > last:
                        last = size
                        records = []
                        for offset, _, line in complete_lines_backwards(source, size, HistoryScan(MAX_HISTORY_SCAN)):
                            if offset < start:
                                break
                            row = json.loads(line)
                            if isinstance(row, dict) and (record := picture_record(row)):
                                records.append(record)
                        for value, proof in proofs(records[::-1]).items():
                            if (proof["names"] == expected and proof["hash"] in hashes
                                    and sent_at - 2 <= proof["time"] <= time.time() + 2):
                                self.attempt.state, self.attempt.message = "delivered", value
                                return
            if not self.gate.owner_current() or not self.gate.enabled() or self.gate.agent_ended():
                return
            time.sleep(0.05)


class ClaudeHandler(socketserver.BaseRequestHandler):
    # A Stop must be able to reach the input lock during a picture send.
    concurrent = True

    def handle(self):
        with self.request.makefile("rb") as stream:
            self.respond(stream)

    def respond(self, stream):
        self.request.settimeout(0.5)
        pid, uid = peer_identity(self.request)
        body = b""
        gate = self.server.gate
        turn = getattr(gate, "turnstile", None) or contextlib.nullcontext()
        if uid not in (gate.caller_uid, gate.uid):
            audit("gate_request", "peer_refused")
            return
        action, outcome, request_id = "gate_request", "invalid", None
        reply = {"accepted": False}
        try:
            line = stream.readline(MAX_JSON + 1)
            request = json.loads(line) if len(line) <= MAX_JSON and line.endswith(b"\n") else None
            kind = request.get("type") if isinstance(request, dict) else None
            if (isinstance(request, dict) and isinstance(request.get("id"), str)
                    and re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                request_id = request["id"]
                if kind == "show":
                    action = "gate_show"
                    reply = gate.show(request, stream, pid, uid)
                    outcome = "accepted" if reply["accepted"] else "refused"
                elif uid != gate.caller_uid:
                    return
                elif kind == "picture":
                    body, caption = pictures.redeem(request.get("picture"), gate.picture_session(), request.get("call"))
                    reply = {"accepted": True, "size": len(body), "caption": caption}
                    action = None
                elif kind == "send_pictures":
                    action = "gate_send"
                    try:
                        records = pictures.receive(stream, request.get("pictures"))
                    except ValueError:
                        reply = {"state": "unsent"}
                        raise
                    reply = gate.send_pictures(request, uid, records)
                    outcome = reply["state"]
                elif kind == "put_file":
                    action = "gate_file"
                    reply = gate.put_file(request, uid, files.receive(stream, request.get("file")))
                    outcome = "accepted" if reply["accepted"] else "refused"
                elif kind == "status":
                    action = None
                    with turn:
                        reply = gate.status()
                elif kind == "send":
                    action = "gate_send"
                    with turn:
                        accepted = gate.send(request, uid)
                    # A gate that reports the word says that the text only waits in the queue of Claude Code: that
                    # is no proof that the turn read it, so the page can take it back when the session ends.
                    reply = {"accepted": accepted}
                    if accepted and getattr(gate, "queued", False) is True:
                        reply["queued"] = True
                    outcome = "confirmed" if accepted else "refused"
                elif kind == "stop":
                    # The gate writes the one `gate_stop` record itself, with the turn and the word.
                    action = None
                    with turn:
                        reply = gate.stop(request, uid)
                elif kind in PERMISSION_VERBS:
                    # The relay writes its own records. An answer waits for the provider, so it holds no turn here.
                    action = None
                    reply = permission_reply(gate, request, uid)
        except DeliveryUnconfirmed:
            reply = {"accepted": False, "reason": "unconfirmed"}
            outcome = "unconfirmed"
        except AgentEnded:
            reply = {"accepted": False, "reason": "ended"}
            outcome = "refused"
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, pictures.Refusal, RecursionError,
                subprocess.SubprocessError):
            outcome = "error"
        if action:
            audit(action, outcome)
        try:
            self.request.sendall(json.dumps({"id": request_id, **reply}).encode() + b"\n" + body)
        except OSError:
            pass


def serve(gate):
    clear_socket(gate.endpoint)
    with unix_server(gate.endpoint, ClaudeHandler) as server:
        server.gate = gate
        if isinstance(gate, ClaudeGate):
            gate.announce()
        server.service_actions = owner_sweeps()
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
