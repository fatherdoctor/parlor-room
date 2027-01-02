"""Live input for one registered Gemini session.

Send pastes the literal text into the verified foreground session, also a
text of several lines with raw paste. The transcript confirms delivery, which
may happen after the current reply. A send refuses while the look says
`dialog`: no person has tried a paste into the menus of `agy`
(`GeminiGate.verify_submission`).

Stop presses Escape once for the turn that the page showed, in the steps of
Claude (`ClaudeGate.try_stop`), and only for the program that passed the trial
of docs/designs/stop-a-turn.md, section 6: `agy`. An unknown menu has a separate
confirmed Stop that ends the registered instance through its Linux process handle.

A send with pictures takes the guarded steps of Claude (`PictureSend`) with the
sign of Antigravity CLI: a Gemini chat takes one to four pictures with a text,
a picture without a text is refused, and while Gemini works the page says "Gemini
takes no picture in this step. Send it again in a moment." Tried with a real
`agy` 1.5.30. `GeminiGate.pictures_tried` stays the quick switch to turn off.

A permission menu of `agy` can be answered from the page by the number of one
row (`MenuAnswers`). It is off while nobody attaches that object.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import select
import signal
import socketserver
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import files, pictures, terminal_owner
from .audit import audit
from .claude_terminal import BOX_VERBS, STOP_PAUSE, ClaudeGate, PictureSend
from .gemini_menu import (
    PROCESS_STOP_RELEASES, SCREENS, Menu, fingerprint, load_menus, read_menu, read_question, waiting_menu,
)
from .questions import QUESTION_CHOICES
from .gemini_terminal_parts import (
    ATTACHED_ROW, EFFORTS, GEMINI_INTERRUPTS, KEY_HINT, MAX_FOOTER_PART, MAX_REPLY, SIGN, STOP_PROGRAMS,
    TURN_FOOTER, TURN_ID, UNSUPPORTED, UPLOADS, GeminiGate, GeminiPictureSend, attached_pictures, footer_context,
    row_notice_text, turn_id_for_row, upload_digest,
)
from .local_socket import clear_socket, peer_identity, unix_server
from .messages import MAX_JSON, TERMINAL_MULTILINE, typed_text, validate_message
from .permission_relay import APPLIED, GONE, UNCERTAIN, VERBS as PERMISSION_VERBS, InnerProducer, permission_reply
from .pictures import owner_sweeps
from .snapshot import session_context
from .terminal_gate import AgentEnded, DeliveryUnconfirmed
from .terminal_owner import RegisteredGate, read_registration
from .terminal_readiness import is_rule_line, picture_box, plain_rows, queued_messages
from .transcript import (
    HistoryScan, MAX_ASKED, MAX_FOLLOWED, MAX_HISTORY_SCAN, MAX_TAIL, NEW, RECEIPT_CLOCK_MARGIN, Receipt,
    complete_lines_backwards, gemini_argument, gemini_media_names, gemini_message_id, gemini_user_text, line_feeds,
    new_place, recorded_time,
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
    look: tuple  # the look that the places of the menu count in

    @property
    def compared_places(self):
        """The rows that tmux compares before the page gets a card and again before a number."""
        menu = self.menu
        places = [*menu.places, *(menu.numbered[number] for number in (menu.allow, menu.deny) if number in menu.numbered)]
        if menu.header in menu.above:
            # tmux can name only the first of equal rows, and a declined menu leaves its header higher on the screen.
            # The rule under the header then fixes the start of this menu.
            header = len(menu.above) + menu.rows.index(menu.header)
            places = [header + 1 if place == header else place for place in places]
        return tuple(dict.fromkeys(places))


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
        pid = self.gate.owner_pid
        info = os.stat(f"/proc/{pid}/exe")
        process = pid, self.gate.owner_ticks, info.st_dev, info.st_ino, info.st_ctime_ns
        if self.asked != process:
            self.asked, self.version, self.menus = process, None, None
            threading.Thread(target=self.ask_version, args=(process,), daemon=True).start()
        return self.menus

    def ask_version(self, process):
        version = process_version(*process[:2], self.gate.uid)
        menus = load_menus(version, self.screens)
        with self.lock:
            if self.asked == process:
                self.version = version
                self.menus = menus

    def shown(self):
        """The menu that the last look shows, or None."""
        gate, listed = self.gate, self.listed()
        look = gate.look
        if look is None or not look[4]:
            return None
        size = gate.pane_size()
        if size is None:
            return None
        try:
            rows = look[1]
            menu = read_question(rows, size[0], self.version) if len(rows) <= size[1] else None
            menu = menu or read_menu(rows, size[0], listed)
        except (KeyError, TypeError, IndexError, AttributeError):
            return None  # A list with a part missing.
        if menu is None:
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
        if menu.kind == "question":
            options = [{"label": label, "value": digit} for digit, label in menu.labels.items()]
            return {"context": {"Tool": "agy Question", "Question": menu.text}, "kind": "question",
                    "choices": QUESTION_CHOICES, "fields": [{"name": "choice", "label": "Choice",
                                                            "type": "choice", "required": True, "options": options}]}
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

    def answer(self, request, choice, values=None):
        """At most one number for the open request, and the word for the relay."""
        with self.lock:
            if self.open != request or self.blocked:
                return GONE  # A look was faster, and what is open now is another question.
            self.open = None
            self.tried.add(request)
            if hasattr(self.gate, "helper"):
                self.gate.helper.keep_up()
            held = self.hold()
            if held is None:
                return GONE
            with held:
                try:
                    return self.press(request, choice, values)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return UNCERTAIN if self.sent is not None else GONE

    def press(self, request, choice, values):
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
        if (state is None or not gate.enabled() or not gate.owner_current() or not self.relay.is_wanted()
                or self.generation != gate.generation):
            return GONE
        menu = shown.menu
        if menu.kind == "question":
            number = values.get("choice") if isinstance(values, dict) else None
            if not (choice == "answer" and number in menu.labels or choice == "deny" and values is None):
                return GONE
        else:
            number = {"allow": menu.allow, "deny": menu.deny}[choice]
        left = gate.digit_left
        # Noted before the key: a failure from here on counts as a number that went out.
        self.sent, self.blocked = (request, number), True
        if number is None:
            # Escape skips only this complete single-choice menu. Never use the turn Stop path.
            condition = gate.menu_condition(state, shown.size, shown.compared_places, look=shown.look)
            if condition is None:
                pressed = "stale"
            else:
                result = gate.call("if-shell", "-F", "-t", gate.pane, condition,
                                   f"send-keys -t {gate.pane} Escape ; display-message -p pressed",
                                   "display-message -p stale", timeout=self.press_seconds).strip()
                pressed = result.decode()
        else:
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


def native_instance(gate):
    """Require the registered executable itself. A shell, runtime or renamed command line is insufficient."""
    pid = gate.owner_pid
    command = terminal_owner.process_command(pid, gate.uid)
    path = f"/proc/{pid}/exe"
    if (not command or command[0] != "agy" or not command[1] or Path(command[1][0]).name != "agy"
            or Path(os.readlink(path)).name != "agy" or gate.program() != "agy" or not gate.owner_current()):
        return None
    info = os.stat(path)
    return pid, gate.owner_ticks, gate.generation, info.st_dev, info.st_ino, info.st_ctime_ns


def menu_identity(gate, request=None):
    """Bind a Stop to this observation, even for a menu outside a turn such as /model."""
    look = gate.look
    if (not gate.stop_enabled or gate.trial.word is not None or not look or not look[4]
            or look[0] != "dialog" or not waiting_menu(look[1])):
        return None
    instance = native_instance(gate)
    size = gate.pane_size()
    if not instance or not size:
        return None
    source = gate.open_transcript(request)
    if source is None:
        return None
    with source:
        info = os.fstat(source.fileno())
    if not info.st_size:
        return None
    return (instance, gate.tmux_identity, gate.probe_tag, gate.pane, gate.pane_pid, gate.pane_ticks, size,
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            hashlib.sha256(json.dumps(look).encode()).digest())


def menu_status(gate, result):
    previous = getattr(gate, "end_offer", None)
    gate.end_offer = None
    answers = gate.menu_answers
    if answers is not None:
        answers.look()
    if result["reason"] != "dialog" or not gate.look or not waiting_menu(gate.look[1]):
        return
    if answers and answers.open:
        result["question"] = True
        return
    result.update(ready=False, menu="unknown")
    try:
        # Stop is a write capability, independent of whether permission answers are configured.
        if answers is None:
            if not hasattr(gate, "menu_reader"):
                gate.menu_reader = MenuAnswers(gate, None)
            answers = gate.menu_reader
        with answers.lock:
            shown = answers.shown()
            # A known menu is named as known also while Stop is off.
            if shown is not None and answers.pressable(shown):
                result.pop("menu")
                return
            if answers.version not in PROCESS_STOP_RELEASES:
                return
        if not callable(getattr(os, "pidfd_open", None)) or not callable(getattr(signal, "pidfd_send_signal", None)):
            return
        identity = menu_identity(gate)
        if not identity or getattr(gate, "ending", None) == identity[0]:
            return
        handle = os.pidfd_open(gate.owner_pid)
        try:
            if native_instance(gate) != identity[0]:
                return
        finally:
            os.close(handle)
        if not previous or previous[0] != identity:
            previous = identity, "menu-" + secrets.token_hex(16)
        gate.end_offer = previous
        result.update(turn=previous[1], question=True)
        result["controls"]["stop"] = True
    except (OSError, ValueError, subprocess.SubprocessError):
        return


def end_session(gate, request, attempt):
    if set(request) - {"id", "type", "mode", "owner_generation", "transcript", "turn"}:
        return "unknown"
    if hasattr(gate, "helper"):
        gate.helper.keep_up()
    with gate.lock():
        offer = getattr(gate, "end_offer", None)
        if (not offer or offer[1] != request.get("turn") or request.get("owner_generation") != gate.generation
                or not gate.stop_enabled or not gate.enabled() or not gate.owner_current()):
            return "unknown"
        if time.monotonic() - gate.last_escape < STOP_PAUSE:
            return "again"
        identity, _ = offer
        instance = identity[0]
        handle = os.pidfd_open(instance[0])
        try:
            poll = select.poll()
            poll.register(handle, select.POLLIN)
            reason, state = gate.inspect()
            if (reason != "dialog" or state is None or menu_identity(gate, request) != identity
                    or gate.end_offer != offer or not gate.enabled() or native_instance(gate) != instance
                    or not gate.stop_enabled or gate.trial.word is not None or poll.poll(0)):
                return "unknown"
            gate.ending = instance
            gate.last_escape = time.monotonic()
            attempt["armed"] = True
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            return "exited" if any(flags & select.POLLIN for _, flags in poll.poll(900)) else "unconfirmed"
        finally:
            if gate.end_offer == offer:
                gate.end_offer = None
            os.close(handle)


def stop_request(gate, request, uid):
    turn = request.get("turn") if isinstance(request, dict) else None
    formed = isinstance(turn, str) and TURN_ID.fullmatch(turn) is not None
    attempt = {"armed": False}
    word, text_left = "unknown", False
    try:
        if uid == gate.caller_uid and isinstance(request, dict) and request.get("type") == "stop":
            if request.get("mode") == "end_session":
                word = end_session(gate, request, attempt)
            elif formed and "mode" not in request:
                word, text_left = gate.try_stop(request, turn, attempt)
    except Exception:
        word = "unconfirmed" if attempt["armed"] else "unknown"
    outcome = {"pressed": "pressed", "exited": "pressed", "unconfirmed": "unconfirmed"}.get(word, "refused")
    audit("gate_stop", outcome, code=word, **({"correlation_id": turn} if formed else {}))
    if word in ("pressed", "exited"):
        return {"accepted": True, "result": word, "text_left": text_left}
    return {"accepted": False, "reason": word}


def picture_call(path, identity, step):
    """Use the file scope of gemini_message_id for a tool result, which is never a user message."""
    device, inode = identity
    return f"{pictures.digest(str(path))[:16]}:{device}:{inode}:{step}"


def scan_show(gate, lines, info):
    """agy numbers results by position in the planner response. A wake stays in the same user turn."""
    from .codex_adapter_parts import show_command

    calls = set()
    turn = None
    for line in lines:
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError
        step = row.get("step_index")
        kind = row.get("type")
        if kind == "USER_INPUT" or gate.interrupted(row):
            calls.clear()
            turn = turn_id_for_row(row) if row.get("status") != "CANCELED" else None
            continue
        if turn is None or kind == "SYSTEM_MESSAGE":
            continue
        if type(step) is not int or step < 0:
            raise ValueError
        if step in calls:
            if kind != "GENERIC" or row.get("source") != "MODEL":
                raise ValueError
            if row.get("status") != "RUNNING":
                calls.remove(step)
        if kind != "PLANNER_RESPONSE" or row.get("source") != "MODEL" or row.get("status") != "DONE":
            continue
        tools = row.get("tool_calls", [])
        if not isinstance(tools, list):
            raise ValueError
        for number, tool in enumerate(tools, step + 1):
            if not isinstance(tool, dict) or tool.get("name") != "run_command":
                continue
            args = tool.get("args")
            command = gemini_argument(args.get("CommandLine")) if isinstance(args, dict) else None
            if isinstance(command, str) and show_command(command):
                if number in calls:
                    raise ValueError
                calls.add(number)
    return [picture_call(gate.transcript, (info.st_dev, info.st_ino), f"step-{number}") for number in calls]


class GeminiHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(0.5)
        pid, uid = peer_identity(self.request)
        body = b""
        gate = self.server.gate
        if uid not in (gate.caller_uid, gate.uid):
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
                if (not isinstance(request, dict) or not isinstance(request.get("id"), str)
                        or not re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                    raise ValueError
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
                    with contextlib.suppress(OSError, ValueError):
                        records = pictures.receive(stream, request.get("pictures"))
                    action = "gate_send"
                    reply = gate.send_pictures(request, uid, records) if records else {"state": "unsent"}
                    outcome = reply["state"]
                elif kind == "put_file":
                    with contextlib.suppress(OSError, ValueError):
                        data = files.receive(stream, request.get("file"))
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
                    gate.draft_refused = False
                    gate.attached_refused = False
                    accepted = gate.send(request, uid)
                    reason = ("attached" if gate.attached_refused is True else
                              "draft" if gate.draft_refused is True else None)
                    # The session can still end with it in the queue; then the page takes its word back.
                    reply = {"accepted": accepted, **({"queued": True} if accepted and gate.queued is True else {}),
                             **({"reason": reason} if not accepted and reason else {})}
                    outcome = "confirmed" if accepted else "refused"
                elif kind == "stop":
                    # The gate writes the one `gate_stop` record itself, with the turn and the word.
                    action = None
                    reply = gate.stop(request, uid)
                elif kind in BOX_VERBS:
                    # The gate writes its own record, with no word of the box.
                    action = None
                    reply = gate.box(request, uid)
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
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError, pictures.Refusal,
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
    with unix_server(gate.endpoint, GeminiHandler) as server:
        server.gate = gate
        if isinstance(gate, GeminiGate):
            gate.announce()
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
