"""Live input for one registered Claude session.

Send pastes one literal line into the verified foreground session. The
transcript confirms delivery, which may happen after the current reply.
The paste and its Enter each name the cursor of a look that saw no open menu:
a question or a plan that opens after the look moves it, and no key goes out.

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
import hashlib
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
from types import SimpleNamespace

from . import files, pictures
from .audit import audit
from .claude_terminal_parts import (
    LAST_SIGN, PASTED_SIGN, SIGN_WAIT, TEXT_WAIT, PictureBoxRedrawing, PictureSend, PictureWaitExpired,
    bare, claude_screen_for_send, drawn_row, last_number, shown_number,
)
from .latest_turn import NO_TURN, LatestTurn
from .local_socket import clear_socket, peer_identity, unix_server
from .messages import MAX_JSON, typed_text, validate_message
from .permission_relay import VERBS as PERMISSION_VERBS, permission_reply
from .pictures import owner_sweeps
from .terminal_gate import AgentEnded, CURSOR_FORMAT, DeliveryUnconfirmed, VIM_BADGES
from .terminal_owner import RegisteredGate, read_registration
from .terminal_readiness import PROMPT_PREFIXES, box_top, cells, is_rule_line, picture_box, screen_busy, shows
from .transcript import (
    BOX_VERBS, CLAUDE_INTERRUPTS, HistoryScan, MAX_HISTORY_SCAN, MAX_RECORD, NEW, claude_enqueued, claude_hidden,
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
# How much of the end of the transcript `show` reads. The agent waits for this command, so its open call of the
# command stands in the end; a history of gigabytes before it costs no read.
SHOW_TAIL = 16 * 1024 * 1024
# What stands in the box of the agent (`ShowGate.box`). One request, from the first look to the answer: the server
# waits 5 seconds.
BOX_DEADLINE = 4
# The most keys of one clear. Antigravity CLI takes a draft away line by line, with two keys for a line.
BOX_KEYS = 64
# The value that the page makes for a look, and the fingerprint that the look answers with.
BOX_MARK = re.compile(r"[a-f0-9]{32}")
# Claude Code 2.1.358 ends the line over its box with these words while a draft is put aside. The trial read them in
# a pane of 100 columns. A narrower pane cuts the line, and nobody tried how: there the gate presses no key.
STASHED, STASH_COLUMNS = "draft stashed", 100
# The sign of a picture in the box of Claude Code. It holds no pixel, and its number names no picture.
IMAGE_SIGN = re.compile(r"\[Image #[0-9]{1,6}\] ?")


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


class ShowGate(RegisteredGate):
    """The command and its receipt are the same for both terminal programs."""

    show_tried = True

    def show_caller(self, pid, uid, process):
        from .room.members import Identity

        return Identity.descends(pid, uid, process)

    def relinked(self):
        """On the path of `search`, so a helper that asks for the word gets it too: the pictures folder names
        the socket of the new process."""
        super().relinked()
        if getattr(self, "announced", False):
            self.announce()

    def picture_session(self):
        # A tmux tag can be shared by several agents. The endpoint belongs to just this gate.
        member = getattr(getattr(self, "helper", None), "id", None)
        return pictures.digest(json.dumps([str(self.endpoint), self.session_id, member]))

    def announce(self):
        if not self.show_tried:
            return
        self.announced = True
        with contextlib.suppress(OSError, ValueError):
            owner = pictures.Owner()
            owner.place.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = pictures.OwnPlace(owner.place.path / "gates", owner.place.path)
            name = f"{self.owner_pid}.json"
            data = json.dumps({"socket": str(self.endpoint)}).encode()
            if owner.gate(self.owner_pid) != data:
                folder.write(name, data)

    @staticmethod
    def show_lines(source, info):
        # The open call stands in the end of the transcript, because the agent waits for this command:
        # only the last SHOW_TAIL bytes are read, and an open call older than them does not count. They
        # are read line by line, because a cut record must refuse here, not be skipped.
        start = max(0, info.st_size - SHOW_TAIL)
        source.seek(start)
        if start > 0:
            # The end can start inside a record; the first piece of a cut line is no whole line.
            source.readline()
        while line := source.readline(MAX_RECORD + 1):
            # A last line without its end can hold a second open call, so it refuses; a record over
            # MAX_RECORD refuses too.
            if len(line) > MAX_RECORD or not line.endswith(b"\n"):
                raise ValueError("Incomplete or oversized transcript record")
            yield line

    def show(self, request, stream, pid, uid):
        size = request.get("size")
        process = {"pid": self.owner_pid, "start_ticks": self.owner_ticks}
        if (not self.show_tried or uid != self.uid or not self.owner_current() or not self.show_caller(pid, uid, process)
                or type(size) is not int or not 0 < size <= pictures.SHOW_BYTES
                or not isinstance(request.get("caption"), str)):
            return {"accepted": False}
        data = stream.read(size)
        if len(data) != size:
            return {"accepted": False}
        if hasattr(self, "helper"):
            with getattr(self, "turnstile", contextlib.nullcontext()):
                self.helper.keep_up()
        with self.open_transcript(None) as source:
            info = os.fstat(source.fileno())
            if info.st_uid != self.uid:
                return {"accepted": False}
            try:
                calls = self.show_calls(self.show_lines(source, info), info)
            except ValueError:
                return {"accepted": False}
        if (len(calls) != 1 or (self.owner_pid, self.owner_ticks) != (process["pid"], process["start_ticks"])
                or not self.owner_current() or not self.show_caller(pid, uid, process)):
            return {"accepted": False, "reason": "Run it alone"}
        caption = pictures.one_line(request["caption"])
        try:
            value = pictures.issue(data, caption, self.picture_session(), next(iter(calls)))
        except pictures.Refusal as error:
            if error.error != pictures.OWNER_FULL:
                raise
            return {"accepted": False, "reason": pictures.OWNER_FULL}
        return {"accepted": True, "picture": value, "caption": caption}

    # What stands in the box of the agent. The steps are the same for both programs. The keys are those of the hand
    # trials: Claude Code 2.1.358 puts the whole draft aside with one Ctrl+S, and never gets Ctrl+C, which would stop
    # an agent at work. The keys of Antigravity CLI are in `GeminiGate.box_key`.

    # The value of the last look, and `(submission, box)` of a send of this gate whose pictures stayed in the box.
    box_salt = box_left = None

    def box_reader(self, state, deadline, attempt, request):
        """The verified capture of the box: the one of a send with pictures."""
        return PictureSend(self, state, deadline, attempt)

    def box_parts(self, box):
        """`(text, pictures)` of a box as its reader gives it."""
        return IMAGE_SIGN.sub("", box), len(IMAGE_SIGN.findall(box))

    def box_key(self, box):
        """The key that takes the next part out of a box that holds something."""
        return "C-s"

    def keep_left(self, submission, attempt, box):
        """Remember the box of a send that typed all of its pictures and could not take them out again. A look that
        finds exactly this box names the submission, so the page can show the pictures that it still has."""
        whole = attempt.state == "unsent" and attempt.reason == "attached" and isinstance(box, str)
        self.box_left = (submission, box) if whole and self.box_parts(box)[1] == len(attempt.files) else None

    def read_box(self, reader, salt):
        """One verified look: `(box, fingerprint, aside, place)`. The fingerprint is of the pane, the generation, the
        rows of the box with the two rows over it, and the cursor, with the value of the look. `aside` says that
        Claude Code shows a draft that is put aside. `place` is what the tmux command of a key compares. A turn at
        work, a menu and a box that cannot be read whole raise `ValueError`."""
        box, state, x, y = reader.read_draft(min(reader.deadline, time.monotonic() + TEXT_WAIT))
        rows = self.look[1]
        top = box_top(rows, y)
        # The draft can hold the words of a turn at work, so only the rows outside the box count.
        if screen_busy([*rows[:top + 1], ">", *rows[y + 1:]], cursor_y=top + 1):
            reader.attempt.reason = "picture_later"
            raise ValueError
        above = rows[max(0, top - 2):top]
        aside = self.provider == "claude" and any(row.rstrip().endswith(STASHED) for row in above)
        shown = json.dumps([salt, state[0], state[1], above, rows[top:y + 2], x, y])
        return box, hashlib.sha256(shown.encode()).hexdigest()[:32], aside, (state, x, y)

    def press_box(self, place, key, deadline):
        """One key, in the tmux command that first compares the pane, the cursor, the program and the owner tag with
        the look of `place`: `pressed`, `stale` (no key left) or any other answer (the key may have left). The draft
        is in no argument of tmux, which other accounts can read."""
        state, x, y = place
        return self.call("if-shell", "-F", "-t", self.pane,
                         self.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2]),
                         f"send-keys -t {self.pane} {key} ; display-message -p pressed",
                         "display-message -p stale", timeout=self.remaining(deadline)).strip()

    def box_refusal(self, attempt):
        """The word of a look that gave no box."""
        if attempt.reason == "picture_later":
            return "busy"
        menu = attempt.reason in ("question", "plan") or (self.look is not None and self.look[0] == "dialog")
        return "menu" if menu else "unreadable"

    def box(self, request, uid):
        """One request about the box of the agent, under the input lock.

        `box_look` types nothing. Its `mark` is a value of the page, and it answers `{"accepted": True, "text",
        "pictures", "fingerprint", "aside", "clear", "restore"}`, with `submission` when the box is exactly the one
        that a send of this gate left. `box_clear` and `box_restore` name the fingerprint of a look as their `mark`,
        and answer `{"accepted": True, "fingerprint", "aside"}` when the look after the keys proves the change.

        Every other answer is `{"accepted": False, "reason": word}`: `busy` (a turn at work, or a send holds the
        lock), `menu`, `unreadable`, `stale` (the box is not the one of the look; no key left), `empty`, `draft`,
        `aside` (another draft is put aside, and a second one would delete it), `narrow`, `off`, `unknown`, or
        `unconfirmed` (a key may have left, and the box may hold all or a part of what it held).

        A clear and a restore write one `gate_box` record with the word, and nothing of the box."""
        verb, mark = request.get("type"), request.get("mark")
        attempt = SimpleNamespace(aside=True, reason="", state="unsent", armed=False)
        word = "unknown"
        try:
            if (uid == self.caller_uid and verb in BOX_VERBS and isinstance(mark, str)
                    and BOX_MARK.fullmatch(mark)):
                if hasattr(self, "helper"):
                    self.helper.keep_up()
                with self.lock():
                    word = self.try_box(request, verb, mark, attempt)
        except BlockingIOError:
            word = "busy"
        except Exception:  # Whatever failed: a clean "no" only while no key can have left.
            word = "unconfirmed" if attempt.armed else self.box_refusal(attempt)
        done = isinstance(word, dict)
        if verb != "box_look":
            audit("gate_box", "pressed" if done else "unconfirmed" if word == "unconfirmed" else "refused",
                  code={"box_clear": "cleared", "box_restore": "restored"}.get(verb, "unknown") if done else word)
        return {"accepted": True, **word} if done else {"accepted": False, "reason": word}

    def try_box(self, request, verb, mark, attempt):
        """The steps of `box`: the answer of a look or of a proven change, or the word of a refusal."""
        if not self.enabled():
            return "off"
        # A relink on trial takes one plain line and no other key.
        if request.get("owner_generation") != self.generation or self.trial.word is not None:
            return "unknown"
        deadline = time.monotonic() + BOX_DEADLINE
        state = RegisteredGate.verify_submission(self)
        if state is None:
            return "unknown"
        reader = self.box_reader(state, deadline, attempt, request)
        salt = mark if verb == "box_look" else self.box_salt
        box, fingerprint, aside, place = self.read_box(reader, salt)
        wide = self.provider != "claude" or (self.pane_size() or (0, 0))[0] >= STASH_COLUMNS
        restore = verb == "box_restore"
        if verb == "box_look":
            self.box_salt = mark
            text, pictures = self.box_parts(box)
            left = self.box_left
            return {"text": text, "pictures": pictures, "fingerprint": fingerprint, "aside": aside,
                    "clear": bool(box) and not aside and wide, "restore": not box and aside and wide,
                    **({"submission": left[0]} if pictures and left and left[1] == box else {})}
        if salt is None or not secrets.compare_digest(fingerprint, mark):
            return "stale"
        # A clear needs something in the box and nothing aside. A restore needs the empty box and the draft aside:
        # with a text in the box, Ctrl+S would put that text in the place of the saved draft.
        if bool(box) == restore:
            return "draft" if restore else "empty"
        if aside != restore:
            return "empty" if restore else "aside"
        if not wide:
            return "narrow"
        sent = 0
        while bool(box) != restore and sent < (1 if self.provider == "claude" else BOX_KEYS):
            attempt.armed = True
            pressed = self.press_box(place, "C-s" if restore else self.box_key(box), deadline)
            if pressed == b"stale" and not sent:
                attempt.armed = False
                return "stale"
            if pressed != b"pressed":
                return "unconfirmed"
            sent += 1
            reader.ours = before = box
            reader.expect(lambda seen: seen != before, (before,))
            box, fingerprint, aside, place = self.read_box(reader, salt)
            # Each key of a clear only takes away: what is left stood at the start or at the end of the box before it.
            if not restore and not (bare(before).startswith(bare(box)) or bare(before).endswith(bare(box))):
                return "unconfirmed"
        # The proof of Claude Code: the empty box with the words of the saved draft, or the draft with no such words.
        if bool(box) != restore or (self.provider == "claude" and aside == restore):
            return "unconfirmed"
        self.box_left = None
        return {"fingerprint": fingerprint, "aside": aside}


class ClaudeGate(ShowGate):
    default_modal_markers = ("do you want to proceed?", "allow?", "allow once?")
    # The guards of a send name the cursor, and the output of a turn moves it.
    looks = 8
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
        self.turns = LatestTurn(self.turn_in)
        # Where the conversations of this session lie: `follow` leaves it for no path. Claude Code keeps the files
        # of one project in one folder, so the folder of the registered transcript is the root when none is named.
        root = config.get("transcript_root")
        if root is not None and (not isinstance(root, str) or not Path(root).is_absolute()):
            raise ValueError("The transcript root must be an absolute path")
        self.transcript_root = Path(root) if root is not None else self.transcript.parent
        # Requests of the send socket pass one at a time; only a running picture send lets others go by.
        self.turnstile, self.picturing = threading.RLock(), False
        self.menu_refusal = None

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

    def verify_submission(self):
        """The state of `RegisteredGate.verify_submission`, and None while a Claude menu is open."""
        self.menu_refusal = None
        state = super().verify_submission()
        # The cursor can move here, as it does in a turn: the guards of the paste and of Enter compare it.
        if state is None or claude_screen_for_send(self, state, require_steady=False) is None:
            return None
        return state

    def paste_guard(self, state):
        """Bind a Claude paste to the cursor of a look that saw no open menu."""
        cursor = claude_screen_for_send(self, state)
        return (CURSOR_FORMAT, f"{state[0]}:{cursor[0]}:{cursor[1]}") if cursor is not None else None

    def enter_guard(self, state, deadline):
        """The same for Enter: on a menu that opened after the look, Enter would take the marked choice."""
        try:
            self.remaining(deadline)
            return self.paste_guard(state)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def moved(self):
        return self.menu_refusal is None and self.look is not None and not self.cursor_steady

    def refused(self):
        if self.agent_ended():
            raise AgentEnded
        if self.menu_refusal is None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self.inspect()
                self.menu_refusal = self.open_menu()
        return False

    def send(self, request, uid):
        self.menu_refusal = None
        return super().send(request, uid)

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

    def interrupted(self, row):
        text = record_text(row)
        return text is not None and text.startswith(self.interrupt_prefixes) if self.interrupt_prefixes else False

    def latest_turn(self, source):
        """`(id, text)` of the operator prompt that started the latest turn. The ID is None without a turn or
        without a valid ID; the text is None for a prompt that is not one plain text. The offer of Stop and the
        press both ask here."""
        return self.turns.read(source)

    def turn_in(self, line):
        """What one row says about the latest turn, for `LatestTurn`."""
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(row, dict):
            return None
        if self.interrupted(row):
            return NO_TURN
        if not turn_prompt(row):
            return None
        uuid = row.get("uuid")
        return uuid if isinstance(uuid, str) and TURN_ID.fullmatch(uuid) else None, claude_user_text(row)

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
        menu = self.open_menu()
        if menu is not None:
            result["ready"] = False
            result["menu"] = menu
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

    def show_calls(self, lines, info):
        calls = {}
        for line in lines:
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
        return calls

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
                if self.menu_refusal is not None:
                    attempt.reason = self.menu_refusal
                    return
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
                try:
                    with contextlib.suppress(subprocess.SubprocessError):
                        if delivery.type_message(message):
                            delivery.receipt(request, start, sent_at, message)
                finally:
                    self.keep_left(request.get("submission"), attempt, delivery.ours)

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
                        elif not accepted and getattr(gate, "menu_refusal", None):
                            reply["reason"] = gate.menu_refusal
                    outcome = "confirmed" if accepted else "refused"
                elif kind == "stop":
                    # The gate writes the one `gate_stop` record itself, with the turn and the word.
                    action = None
                    with turn:
                        reply = gate.stop(request, uid)
                elif kind in BOX_VERBS:
                    # The gate writes its own record, with no word of the box.
                    action = None
                    with turn:
                        reply = gate.box(request, uid)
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
