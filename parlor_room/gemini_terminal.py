"""Live input for one registered Gemini session.

Send pastes the literal text into the verified foreground session, also a
text of several lines with raw paste. The transcript confirms delivery, which
may happen after the current reply. A send refuses while the look says
`dialog`: no person has tried a paste into the menus of `agy`
(`GeminiGate.verify_submission`). It also refuses while a picture is attached in
the box, because the picture would go out with the message.

Stop presses Escape once for the turn that the page showed, in the steps of
Claude (`ClaudeGate.try_stop`), and only for the program that passed the trial
of docs/designs/stop-a-turn.md, section 6: `agy`. A question refuses, and no
key clears a text in the box.

A send with pictures takes the guarded steps of Claude (`PictureSend`) with the
sign of Antigravity CLI. The gate takes one to four pictures with text and
refuses pictures without text. While the chat is busy, the page says
"Send it again in a moment." Picture delivery was tried with `agy` 1.5.30
and can be turned off with `GeminiGate.pictures_tried`.

A permission menu of `agy` can be answered from the page by the number of one
row (`MenuAnswers`). It is off while nobody attaches that object.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import socketserver
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import files, pictures, terminal_owner
from .audit import audit
from .claude_terminal import ClaudeGate, PictureSend
from .gemini_menu import SCREENS, Menu, fingerprint, load_menus, read_menu
from .gemini_terminal_parts import (
    ATTACHED_ROW, EFFORTS, GEMINI_INTERRUPTS, KEY_HINT, MAX_FOOTER_PART, MAX_REPLY, SIGN, STOP_PROGRAMS,
    TURN_FOOTER, TURN_ID, UNSUPPORTED, UPLOADS, GeminiGate, GeminiPictureSend, attached_pictures, footer_context,
    row_notice_text, turn_id_for_row, upload_digest,
)
from .local_socket import clear_socket, peer_uid, unix_server
from .masking import mask_text
from .messages import MAX_JSON, TERMINAL_MULTILINE, typed_text, validate_message
from .permission_relay import APPLIED, GONE, UNCERTAIN, VERBS as PERMISSION_VERBS, InnerProducer, permission_reply
from .pictures import owner_sweeps
from .snapshot import session_context
from .terminal_gate import AgentEnded, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .terminal_readiness import is_rule_line, picture_box, plain_rows, queued_messages
from .transcript import (
    HistoryScan, MAX_ASKED, MAX_FOLLOWED, MAX_HISTORY_SCAN, MAX_TAIL, NEW, RECEIPT_CLOCK_MARGIN, Receipt,
    complete_lines_backwards, gemini_media_names, gemini_message_id, gemini_user_text, line_feeds, new_place, recorded_time,
)


# The version of the program behind the registered session.

VERSION_SECONDS = 10
VERSION = re.compile(r"\d+(?:\.\d+)+(?:-[\w.]+)?")
# The marks of a session around the helper, as `probes/screen_check.py` leaves them out.
SESSION_MARKS = ("TMUX", "TMUX_PANE", "GIT_DIR", "GIT_WORK_TREE", "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION",
                 "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")


def process_version(pid, ticks, uid):
    """What the program file of this `agy` process says to `--version`, or None. A file that changed after the process
    started says nothing about the process."""
    command = terminal_owner.process_command(pid, uid)
    if command is None or not command[1] or not terminal_owner.command_matches(*command, STOP_PROGRAMS):
        return None
    argv = command[1]
    try:
        run = [os.readlink(f"/proc/{pid}/exe")]
        if Path(argv[0]).name.casefold() in terminal_owner.RUNTIME_WRAPPERS | terminal_owner.SHELLS:
            script = next((word for word in argv[1:] if not word.startswith("-")), "")
            if not os.path.isabs(script):
                return None
            run.append(script)
        seen = [os.stat(path) for path in run]
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
        started = boot + ticks / os.sysconf("SC_CLK_TCK")
        if any(max(info.st_mtime, info.st_ctime) > started for info in seen):
            return None
        environment = {name: value for name, value in os.environ.items() if name not in SESSION_MARKS}
        done = subprocess.run([*run, "--version"], env={**environment, "DISABLE_AUTOUPDATER": "1"}, cwd="/",
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=VERSION_SECONDS, check=True)
        same = all((now.st_dev, now.st_ino, now.st_ctime_ns) == (info.st_dev, info.st_ino, info.st_ctime_ns)
                   for now, info in zip(map(os.stat, run), seen))
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
        return None
    identity = terminal_owner.process_identity(pid, uid)
    found = VERSION.search(done.stdout.decode("utf-8", "replace"))
    return found[0] if found and same and identity is not None and identity[1] == ticks else None


# The answer to a permission menu.

# The context of the request: its tool, and the name of its one part.
MENU_PARTS = {"command": ("agy Command", "Command"), "create_file": ("agy Create file", "File"),
              "edit_file": ("agy Pending edit", "File"), "file_access": ("agy File access", "File")}
MENU_CHOICES = [{"id": "allow", "label": "Allow once"},
                {"id": "deny", "label": "Deny", "scope": "Gemini stops what it was doing."}]


@dataclass(frozen=True)
class ShownMenu:
    name: str  # the fingerprint
    menu: Menu
    size: tuple
    look: tuple

    @property
    def compared_places(self):
        header, *body = self.menu.places
        # The rule fixes the start of the menu even when a declined menu left the same header above it.
        start = (header + 1,) if self.menu.header in self.menu.above else (header, header + 1)
        return (*start, *body, *self.menu.numbered.values())


class MenuAnswers:
    """The permission menu of `agy` as a producer of the relay, and the one number that answers it: the tables of
    docs/designs/gemini-permission-menu.md, section 5. Whoever makes the gate attaches one as `GeminiGate.menu_answers`;
    without it the gate reads no menu and types no number.

    An episode runs from one look at the message box to the next one. In doubt there is no request, and the question
    stays in the terminal."""

    lock_seconds = 0.3  # the wait for a send that is on its way
    press_seconds = 1
    after_seconds = 0.6
    pause = 0.015

    def __init__(self, gate, relay, screens=SCREENS):
        self.gate, self.relay, self.screens = gate, relay, screens
        self.producer = InnerProducer(self.answer)
        self.lock = threading.RLock()  # Never taken while the lock of the relay is held.
        self.asked = self.version = self.menus = None
        self.generation = None
        self.episode = 0
        self.forget()

    def forget(self):
        self.box = None  # the text of the message box when the episode started; None: no look has shown a box yet
        self.open = None  # the open request
        self.sent = None  # `(request, digit)` of the number that went out in this episode
        self.blocked = False  # no request until the episode ends
        self.tried = set()  # the requests of this episode that got an answer
        self.records = {}  # fingerprint -> the record of the conversation when it was first seen

    def begin(self, box):
        self.forget()
        self.box = box
        self.episode += 1

    # What the last look shows.

    def listed(self):
        """The menus of the version of this process, or None. The program is asked once for each process, beside the
        answers of the gate, because it can take a moment."""
        process = self.gate.owner_pid, self.gate.owner_ticks
        if self.asked != process:
            self.asked, self.version, self.menus = process, None, None
            threading.Thread(target=self.ask_version, args=(process,), daemon=True).start()
        return self.menus

    def ask_version(self, process):
        version = process_version(*process, self.gate.uid)
        menus = load_menus(version, self.screens)
        if self.asked == process:
            self.version = version
            self.menus = menus

    def shown(self):
        """The menu that the last look shows, or None."""
        gate, listed = self.gate, self.listed()
        look = gate.look
        if listed is None or look is None or not look[4]:
            return None
        size = gate.pane_size()
        if size is None:
            return None
        try:
            menu = read_menu(look[1], size[0], listed)
        except (KeyError, TypeError, IndexError, AttributeError):
            return None  # A list with a part missing.
        if menu is None:
            return None
        # A numbered label can contain a command prefix. Keep masked text out of the tmux arguments.
        if any(mask_text(label) != label for label in menu.labels.values()):
            return None
        pane = (gate.pane, gate.pane_fields(), gate.owner_pid, gate.owner_ticks, gate.generation)
        return ShownMenu(fingerprint(menu, pane=pane, version=self.version, columns=size[0], height=size[1]),
                         menu, size, look)

    def same_record(self, name):
        """False when the record of the conversation has another size or file than at the first look at this menu."""
        try:
            info = os.lstat(self.gate.transcript)
            record = info.st_dev, info.st_ino, info.st_size
        except FileNotFoundError:
            record = NEW
        return self.records.setdefault(name, record) == record

    def state(self):
        """The state for a guarded key while `agy` is the program in front, or None."""
        gate = self.gate
        name = gate.program()
        return (gate.pane_fields(), gate.generation, name) if name and gate.stop_program(name) else None

    # The look of `status`.

    def look(self):
        if not self.lock.acquire(blocking=False):
            return  # An answer is on its way, and it looks itself.
        try:
            self.read()
        except (OSError, ValueError, subprocess.SubprocessError):
            self.close(answered=False)
        finally:
            self.lock.release()

    def close(self, *, answered):
        request, self.open = self.open, None
        if request is not None:
            self.relay.withdraw(self.producer, request, answered=answered)

    def read(self):
        gate = self.gate
        if gate.generation != self.generation:
            self.generation = gate.generation
            self.forget()
        box = gate.message_box()
        if box is not None:
            self.box_is_back(box)
            return
        if self.box is None or self.blocked:
            return
        shown = self.shown()
        if shown is None:
            self.close(answered=False)
            return
        request = f"{self.episode}:{shown.name}"
        if self.open not in (None, request):
            self.close(answered=True)
        if not self.same_record(shown.name):
            # Nobody can say whether this is the second of two equal questions.
            self.close(answered=False)
            self.blocked = True
            return
        if self.relay.holds(self.producer, request):
            return
        self.open = None
        if (request not in self.tried and gate.trial.word is None and self.pressable(shown)
                and self.relay.attach(self.producer)
                and self.relay.offer(self.producer, request, self.content(shown.menu))):
            self.open = request

    def pressable(self, shown):
        """True when tmux can compare this menu, and nothing in it is hidden from the page. The rows stand in the
        arguments of a tmux command, which other accounts can read, so a text with a token in it stays here."""
        menu = shown.menu
        if menu.text not in "\n".join(menu.rows):
            return False
        state = self.state()
        return state is not None and self.gate.menu_stands(
            state, shown.size, shown.compared_places, look=shown.look)

    @staticmethod
    def content(menu):
        tool, part = MENU_PARTS[menu.kind]
        return {"context": {"Tool": tool, part: menu.text}, "choices": MENU_CHOICES}

    def box_is_back(self, box):
        """The episode is over, and the next one starts."""
        gate, taken = self.gate, False
        if self.sent is None:
            self.close(answered=True)
        else:
            request, number = self.sent
            if box == number != self.box:
                try:
                    held = gate.lock()
                except BlockingIOError:
                    return  # No key left. The next look does it.
                with held:
                    taken = self.take_digit(number)
            self.relay.withdraw(self.producer, request, answered=taken)
        self.begin("" if taken else box)
        if box in ("", gate.digit_left):
            gate.digit_left = None

    def take_digit(self, number):
        """One guarded Ctrl+U for the digit of the gate that stands alone in the box, with the cursor behind it."""
        try:
            look = self.gate.look
            if look is None or self.gate.message_box(look) != number:
                return False
            state = self.state()
            _, rows, x, y, _ = look
            return state is not None and self.relay.is_wanted() and self.gate.guarded_key(
                state, x, y, "C-u", time.monotonic() + self.after_seconds, rows=rows) == b"cleared"
        except (OSError, subprocess.SubprocessError):
            return False

    # The answer of the page.

    def hold(self):
        """The lock that a send takes, or None."""
        until = time.monotonic() + self.lock_seconds
        while True:
            try:
                return self.gate.lock()
            except BlockingIOError:
                if time.monotonic() >= until:
                    return None
                time.sleep(self.pause)

    def answer(self, request, choice):
        """At most one number for the open request, and the word for the relay."""
        with self.lock:
            if self.open != request or self.blocked:
                return GONE  # A look was faster, and what is open now is another question.
            self.open = None
            self.tried.add(request)
            held = self.hold()
            if held is None:
                return GONE
            with held:
                try:
                    return self.press(request, choice)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return UNCERTAIN if self.sent is not None else GONE

    def press(self, request, choice):
        gate = self.gate
        gate.inspect()
        box = gate.message_box()
        if box is not None:
            self.box_is_back(box)
            return GONE
        shown = self.shown()
        if shown is None or request != f"{self.episode}:{shown.name}" or gate.trial.word is not None:
            return GONE
        if not self.same_record(shown.name):
            self.blocked = True
            return GONE
        state = self.state()
        if state is None or not self.relay.is_wanted():
            return GONE
        menu = shown.menu
        number = {"allow": menu.allow, "deny": menu.deny}[choice]
        left = gate.digit_left
        # Noted before the key: a failure from here on counts as a number that went out.
        self.sent, self.blocked = (request, number), True
        gate.digit_left = self.box if left is None else left
        pressed = gate.press_number(state, shown.size, shown.compared_places, menu.numbered[number], number,
                                    time.monotonic() + self.press_seconds, look=shown.look)
        if pressed == "stale":
            self.sent, self.blocked, gate.digit_left = None, False, left
            return GONE
        return self.after(request, shown.name, number, confirmed=pressed == "pressed")

    def after(self, request, name, number, *, confirmed):
        """The first word that the looks after the number prove. `digit_left` stays until a later look clears it."""
        gate = self.gate
        until = time.monotonic() + self.after_seconds
        while True:
            gate.inspect()
            box = gate.message_box()
            if box is not None:
                break
            shown = self.shown()
            if (shown is not None and shown.name != name) or time.monotonic() >= until:
                return UNCERTAIN  # The next look at a box says what became of the digit.
            time.sleep(self.pause)
        if box in ("", gate.digit_left):
            gate.digit_left = None
        if box == self.box:
            self.begin(box)
            # The terminal can close a menu even when the tmux command never ran.
            if not confirmed:
                self.relay.withdraw(self.producer, request, answered=False)
                return UNCERTAIN
            return APPLIED
        if box == number and self.take_digit(number):
            self.begin("")
            return GONE
        self.begin(box)
        self.relay.withdraw(self.producer, request, answered=False)
        return UNCERTAIN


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
            records = data = None
            with self.request.makefile("rb") as stream:
                line = stream.readline(MAX_JSON + 1)
                request = json.loads(line) if len(line) <= MAX_JSON and line.endswith(b"\n") else None
                kind = request.get("type") if isinstance(request, dict) else None
                if kind == "send_pictures":
                    # Broken pictures leave None, and the send is refused below under the ID of the request.
                    with contextlib.suppress(OSError, ValueError):
                        records = pictures.receive(stream, request.get("pictures"))
                elif kind == "put_file":
                    with contextlib.suppress(OSError, ValueError):
                        data = files.receive(stream, request.get("file"))
            if (isinstance(request, dict) and isinstance(request.get("id"), str)
                    and re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                request_id = request["id"]
                if kind == "send_pictures":
                    action = "gate_send"
                    reply = gate.send_pictures(request, uid, records) if records else {"state": "unsent"}
                    outcome = reply["state"]
                elif kind == "put_file":
                    action = "gate_file"
                    reply = gate.put_file(request, uid, data) if data else {"accepted": False}
                    outcome = "accepted" if reply["accepted"] else "refused"
                elif kind == "status":
                    action = None
                    reply = gate.status()
                elif kind == "picture_receipts":
                    action = None
                    reply = {"receipts": gate.picture_receipts(request)}
                elif kind == "send":
                    action = "gate_send"
                    gate.box_refusal = ""
                    accepted = gate.send(request, uid)
                    # The session can still end with it in the queue; then the page takes its word back.
                    reply = {"accepted": accepted, **({"queued": True} if accepted and gate.queued is True else {}),
                             **({"reason": gate.box_refusal} if not accepted and gate.box_refusal else {})}
                    outcome = "confirmed" if accepted else "refused"
                elif kind == "stop":
                    # The gate writes the one `gate_stop` record itself, with the turn and the word.
                    action = None
                    reply = gate.stop(request, uid)
                elif kind in PERMISSION_VERBS:
                    # The relay writes its own records.
                    action = None
                    reply = permission_reply(gate, request, uid)
        except DeliveryUnconfirmed:
            reply = {"accepted": False, "reason": "unconfirmed"}
            outcome = "unconfirmed"
        except AgentEnded:
            reply = {"accepted": False, "reason": "ended"}
            outcome = "refused"
        except (OSError, RuntimeError, ValueError, KeyError, RecursionError, pictures.Refusal,
                subprocess.SubprocessError):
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
