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
import json
import os
import re
import secrets
import socketserver
import stat
import subprocess
import time
from pathlib import Path

from .audit import audit
from .local_socket import clear_socket, peer_uid, unix_server
from .messages import MAX_JSON
from .pictures import owner_sweeps
from .terminal_gate import AgentEnded, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .transcript import CLAUDE_INTERRUPTS, MAX_TAIL, claude_hidden, claude_user_text, is_written, new_place


TURN_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
# Controls whose target the Claude terminal cannot identify.
UNSUPPORTED = ("edit", "delete", "run", "steer")
# Between any two Escapes, and after the start of the gate: Escape twice can open the history of Claude Code.
STOP_PAUSE = 5
# One stop, from the first look to the answer. The server waits 1.5 seconds.
STOP_DEADLINE = 1.3
# How many pressed turns the gate remembers. Only the latest turn of the transcript can be stopped at all.
PRESSED_TURNS = 64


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

    def rediscover(self):
        """The start of a gate and a wake call this with no look before it, so the rule of `find_again` is here too:
        with no file, another process in the session is another agent."""
        return is_written(self.transcript) and super().rediscover()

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
        result = super().status()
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
            and turn not in self.pressed_turns and self.stop_word() is None)
        return result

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
                elif kind == "stop":
                    # The gate writes the one `gate_stop` record itself, with the turn and the word.
                    action = None
                    reply = gate.stop(request, uid)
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
