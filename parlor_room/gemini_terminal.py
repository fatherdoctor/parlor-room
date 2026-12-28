"""Live input for one registered Gemini session.

Send pastes the literal text into the verified foreground session, also a
text of several lines with raw paste. The transcript confirms delivery, which
may happen after the current reply. A send refuses while the look says
`dialog`: no person has tried a paste into the menus of `agy`
(`GeminiGate.verify_submission`).

Stop presses Escape once for the turn that the page showed, in the steps of
Claude (`ClaudeGate.try_stop`), and only for the program that passed the trial
of docs/designs/stop-a-turn.md, section 6: `agy`. A question refuses, and no
key clears a text in the box.

A send with pictures takes the guarded steps of Claude (`PictureSend`) with the
sign of Antigravity CLI. It is off until a person has tried it with a real
`agy`: `GeminiGate.pictures_tried`.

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
from .local_socket import clear_socket, peer_uid, unix_server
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


# Controls whose target the Gemini terminal cannot identify stably.
UNSUPPORTED = ("edit", "delete", "run", "steer")

# Stop: the ID of a turn, as `turn_id_for_row` makes it.
TURN_ID = re.compile(r"step-[0-9]{1,18}")
# The programs of the provider that passed the trial. `gemini` was not tried.
STOP_PROGRAMS = ("agy",)
# The last row of the screen starts so while a turn runs. A loading screen has a spinner and not this row.
TURN_FOOTER = "esc to cancel"
# What Antigravity CLI 1.5.30 writes for a step that Escape ended, beside the status CANCELED.
GEMINI_INTERRUPTS = ("Step was canceled",)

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


# The sign of attached pictures: the one row directly over the rule line of the box.
ATTACHED_ROW = re.compile(r"\s*(\d{1,3}) media attached(?: \(.*)?")
# Stands for one attached picture in what `GeminiPictureSend` compares. A terminal row never holds this character.
SIGN = "\x01"
# Beside `.system_generated/logs/` of the conversation. Read in reports of other people and not in a document of the
# program. In a wrong folder no copy is found, so the send stays `unsure`.
UPLOADS = ".user_uploaded"


def attached_pictures(rows, cursor_y):
    """The number in the sign over the box, 0 without a sign, or None for a sign that cannot be read. The rows of sent
    messages, `1 image(s) (...)`, stand higher and never count."""
    top = min(cursor_y, len(rows)) - 1
    while top >= 0 and not is_rule_line(rows[top]):
        top -= 1
    if top < 1:
        return 0
    found = ATTACHED_ROW.fullmatch(rows[top - 1])
    if found:
        return int(found[1])
    return None if "media attached" in rows[top - 1] else 0


def upload_digest(transcript, name, uid):
    """The sha256 of one copy in the upload folder of this conversation, or None. No step to the file is a link, and the
    file is a plain one of this account with one name and at most the size of a picture from the page."""
    logs = Path(transcript).parent
    if not logs.is_absolute() or logs.parts[-2:] != (".system_generated", "logs"):
        return None
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    folder = os.open("/", flags)
    try:
        for part in (*logs.parts[1:-2], UPLOADS):
            above, folder = folder, os.open(part, flags, dir_fd=folder)
            os.close(above)
        if os.fstat(folder).st_uid != uid:
            return None
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1:
                return None
            data = source.read(pictures.PAGE_BYTES + 1)
    except (OSError, ValueError):
        return None
    finally:
        os.close(folder)
    return hashlib.sha256(data).hexdigest() if len(data) <= pictures.PAGE_BYTES else None


class GeminiPictureSend(PictureSend):
    """The facts of Antigravity CLI for the guarded steps of `PictureSend`.

    - The box is empty when the gate's own check says so; its gray hint is no text.
    - The number of attached pictures stands over the box. `look` puts one `SIGN` for each before the text, so every
      comparison of the steps compares the number too.
    - Ctrl+U empties the box. Whether it also takes the pictures away is not tried, so `cleanup` looks after it.
    - A draft cannot be put aside, so a box with anything in it is refused.

    The record of a message does not name our pictures. A send that has no receipt is therefore kept on the disk before
    Enter, for each conversation: a later record with the same text and the same bytes can be the one of either send."""

    def __init__(self, gate, state, deadline, attempt, request):
        super().__init__(gate, state, deadline, attempt)
        self.request = request
        self.generation = request["transcript"]
        self.owner = pictures.Owner()
        self.place = pictures.OwnPlace(self.owner.place.path / "gemini", self.owner.place.path)
        self.file = pictures.digest(str(gate.transcript))[:32] + ".json"
        self.content = {}

    def look(self, off=False):
        text, state, x, y = super().look(off)
        count = attached_pictures(self.gate.look[1], y)
        if count is None:
            raise ValueError
        return SIGN * count + text, state, x, y

    @staticmethod
    def left(box):
        return "attached" if SIGN in box else "draft"

    def type_message(self, message):
        attempt = self.attempt
        try:
            box = self.look()[0]
        except ValueError:
            if self.gate.look and self.gate.look[0] == "draft":
                attempt.reason = "draft"
            raise
        if box:
            attempt.reason = self.left(box)
            return False
        try:
            for path in pictures.checked_paths(attempt):
                if not path.isprintable():
                    return False
                self.paste(path, {self.ours + SIGN})
            if message:
                self.paste(message, {self.ours + message})
            return self.enter(message)
        finally:
            if attempt.state == "unsent":
                self.cleanup()

    def cleanup(self):
        """One guarded Ctrl+U when the box holds exactly what this send typed, and a look after it. No other key."""
        box = self.look()[0]
        if not box:
            return
        self.attempt.reason = self.left(box)
        if self.ours and self.guarded("C-u"):
            self.expect(("",), (self.ours, SIGN * self.ours.count(SIGN)))
            self.attempt.reason = ""

    # The sends without a receipt.

    def kept(self):
        raw = self.place.read(self.file, pictures.MIB)
        if raw is None:
            if os.path.lexists(self.place.path / self.file):
                raise ValueError("The list of open sends cannot be read")
            return []
        return [row for row in json.loads(raw) if row["time"] > time.time() - pictures.KEEP_SECONDS]

    def keep(self, rows):
        if rows:
            self.place.write(self.file, json.dumps(rows).encode())
        else:
            self.place.delete(self.file)

    def enter(self, message):
        self.content = {"text": pictures.digest(message),
                        "pictures": [digest.hex() for _, digest in self.attempt.files]}
        size = self.size()
        if size is not None and self.request["transcript"] == NEW:
            return False
        size = size or 0
        # A record from before this Enter belongs to an earlier send. What comes behind `size` can be of this one.
        self.settle(self.content, size)
        if self.request["transcript"] == NEW and self.generation != NEW:
            return False
        current = {"id": self.request["submission"], "start": size, "time": time.time(),
                   "generation": self.generation, **self.content}
        self.keep([*self.kept(), current])
        try:
            return self.guarded("Enter")
        finally:
            if self.attempt.state == "unsent":
                self.keep([row for row in self.kept() if row["id"] != current["id"]])

    def settle_all(self):
        """`settle` for every open send of this conversation."""
        contents = []
        for row in self.kept():
            content = {key: row[key] for key in ("text", "pictures")}
            if "message_id" not in row and content not in contents:
                contents.append(content)
        for content in contents:
            self.settle(content)

    def settle(self, content, end=None):
        """Give the records up to `end` to the open sends with this text and these pictures: the message of each send
        that is proven now. With fewer records than open sends nobody can say whose they are, and nothing changes."""
        if self.size() is None:
            return {}
        rows = self.kept()
        current = [row for row in rows if row.get("generation") in (NEW, self.generation)]
        unbound = [row for row in current if row["generation"] == NEW]
        if unbound:
            for row in unbound:
                row["generation"] = self.generation
            self.keep(rows)
        spent = {row["message_id"] for row in current if "message_id" in row}
        group = [row for row in current if "message_id" not in row
                 and all(row[key] == value for key, value in content.items())]
        found = self.records(content, group[0]["start"], end, spent) if group else []
        if len(found) != len(group) or any(offset < row["start"] or stamp < row["time"] - RECEIPT_CLOCK_MARGIN
                                           for row, (_, stamp, offset) in zip(group, found)):
            return {}
        proven = {row["id"]: message for row, (message, _, _) in zip(group, found)}
        for submission, message in proven.items():
            pictures.journal(self.owner, submission, {"state": "delivered", "message_id": message})
        if proven:
            for row in group:
                row["message_id"] = proven[row["id"]]
            self.keep(rows)
        return proven

    # The receipt.

    def transcript(self):
        """The open transcript of the request, or None while it has no file."""
        try:
            source = self.gate.open_transcript(None if self.request["transcript"] == NEW else self.request)
        except FileNotFoundError:
            return None
        if source is None:
            raise ValueError("The transcript changed")
        info = os.fstat(source.fileno())
        generation = f"{info.st_dev}:{info.st_ino}"
        if info.st_uid != self.gate.uid or self.generation not in (NEW, generation):
            source.close()
            raise ValueError("The transcript identity changed")
        self.generation = generation
        return source

    def size(self):
        source = self.transcript()
        if source is None:
            return None
        with source:
            return os.fstat(source.fileno()).st_size

    def records(self, content, start, end, spent):
        """`(message ID, time, offset)` of each message from `start` on whose record proves this text and these pictures, oldest
        first. A step that is written twice is one message."""
        source = self.transcript()
        if source is None:
            return []
        found = {}
        with source:
            info = os.fstat(source.fileno())
            size = info.st_size
            scan = HistoryScan(MAX_HISTORY_SCAN)
            for offset, _, line in complete_lines_backwards(source, size if end is None else min(end, size), scan):
                if offset < start:
                    break
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                message = gemini_message_id(self.gate.transcript, row, info)
                if message is None or message in spent or pictures.digest(line_feeds(gemini_user_text(row))) != content["text"]:
                    continue
                stamp = recorded_time(row.get("created_at"))
                if (stamp is not None and stamp <= time.time() + RECEIPT_CLOCK_MARGIN
                        and self.same_pictures(row, content["pictures"])):
                    found.pop(message, None)
                    found[message] = stamp, offset
        return [(message, stamp, offset) for message, (stamp, offset) in reversed(found.items())]

    def same_pictures(self, row, wanted):
        names = gemini_media_names(row)
        return (names is not None and len(names) == len(wanted)
                and all(upload_digest(self.gate.transcript, name, self.gate.uid) == digest
                        for name, digest in zip(names, wanted)))

    def receipt(self):
        while time.monotonic() < self.deadline:
            message = self.settle(self.content).get(self.request["submission"])
            if message is not None:
                self.attempt.state, self.attempt.message = "delivered", message
                return
            if not self.gate.owner_current() or not self.gate.enabled() or self.gate.agent_ended():
                return
            time.sleep(0.1)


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
        if listed is None or gate.look is None or not gate.look[4]:
            return None
        size = gate.pane_size()
        if size is None:
            return None
        try:
            menu = read_menu(gate.look[1], size[0], listed)
        except (KeyError, TypeError, IndexError, AttributeError):
            return None  # A list with a part missing.
        if menu is None:
            return None
        pane = (gate.pane, gate.pane_fields(), gate.owner_pid, gate.owner_ticks, gate.generation)
        return ShownMenu(fingerprint(menu, pane=pane, version=self.version, columns=size[0], height=size[1]), menu, size)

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
            state, shown.size, (*menu.places, menu.numbered[menu.allow], menu.numbered[menu.deny]))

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
        pressed = gate.press_number(state, shown.size, menu.places, menu.numbered[number], number,
                                    time.monotonic() + self.press_seconds)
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


class GeminiGate(RegisteredGate):
    default_modal_markers = ("upgrade to antigravity cli", "allow?", "allow once?", "do you want to proceed?")
    # True only after a person has tried the open rows of docs/linking-agents.md, "Send pictures to an agent", with a
    # real `agy`. Until then the "+" for Gemini only says that it takes none, and the gate refuses such a send.
    pictures_tried = False
    # Nobody has tried a file with a real `agy`: whether it reads the file that the line names. Until a person has, the
    # page offers no file for Gemini, and the gate keeps none.
    files_tried = False
    # One send with pictures. The server waits 9 seconds.
    picture_seconds = 8
    # The `PermissionRelay` that the helper attached, or None.
    permissions = None
    # The `MenuAnswers` beside it, or None: then every permission menu stays in the terminal.
    menu_answers = None
    # The text of the message box before a number went out, while the digit can still stand in the box.
    digit_left = None
    draft_refused = False  # the last send met such a box

    def __init__(self, config):
        if config.get("provider") != "gemini":
            raise ValueError("Register one Gemini session")
        super().__init__(config)
        self.queued = False
        self.queued_before = 0
        self.folded_pending = []
        self.queue_uncertain = False
        self.last_row = ""  # The last row with text of the screen that `status` read.
        # The memory of Stop, as in `ClaudeGate`: it ends with the gate, so the pause also runs from its start.
        self.pressed_turns = []
        self.last_escape = time.monotonic()
        stop = self.automatic.get("stop")
        # The owner turns Stop off alone with `"stop": false`.
        self.stop_enabled = stop is not False
        if stop is None or stop is False:
            self.interrupt_prefixes = GEMINI_INTERRUPTS
        else:
            prefixes = stop.get("interrupt_prefixes") if isinstance(stop, dict) else None
            if (not isinstance(prefixes, list) or not prefixes
                    or not all(isinstance(item, str) and item.strip() and item.isprintable()
                               for item in prefixes)):
                raise ValueError("Interrupt history needs reviewed record prefixes")
            self.interrupt_prefixes = tuple(prefixes)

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
        if row.get("status") == "CANCELED":
            return True
        if gemini_user_text(row) is not None:
            return False  # A person can write the words of the notice.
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

    def latest_turn(self, source):
        """`(id, None)` for the shared steps of Stop. The text is what they may clear from the box with Ctrl+U. In the
        trial no message came back into the box and that key was not tried, so there is none: a text that stands in the
        box after Escape stays, and the page says so."""
        return self.current_turn(source), None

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
        # On trial only the record is a receipt: a row of the queue is on the screen, and no proof reads the screen.
        if self.tried or self.queue_uncertain or any(" ".join(watch.message.split()) == folded for watch in self.folded_pending):
            return False
        self.queued = self.shown_in_queue(message) > self.queued_before
        return self.queued

    # The send.

    def verify_submission(self):
        """The state of `Gate.verify_submission`, and None while the look says `dialog`. No person has tried a
        paste into the menus of `agy`, so the gate takes no text and no key on such a screen. The look is the one
        that this send makes, under the input lock: a screen of an earlier request proves nothing.

        After a number of `MenuAnswers` the digit can stand in the box, and a message would be glued to it. Until a
        look shows the box empty, or as it was before the number, a send is refused as `draft`."""
        state = super().verify_submission()
        if state is None:
            return None
        reason, _ = self.inspect()
        if reason == "dialog":
            return None
        if self.digit_left is not None:
            if self.message_box() not in ("", self.digit_left):
                self.draft_refused = True
                return None
            self.digit_left = None
        return state

    def pane_fields(self):
        """The first four pane fields of every look that `inspect` accepts."""
        return f"{self.pane_pid}:0:0:0"

    def message_box(self, look=None):
        """The text of the message box in the last steady look, or None when it shows no box that can be read."""
        look = self.look if look is None else look
        if look is None or not look[4]:
            return None
        _, rows, cursor_x, cursor_y, _ = look
        _, empty_rows, prompt_cursor_x = self.screen_hints()
        return picture_box(rows, cursor_x, cursor_y, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x)

    def send_pictures(self, request, uid, records):
        if uid != self.caller_uid or not self.pictures_tried:
            return {"state": "unsent"}
        deadline = time.monotonic() + self.picture_seconds

        def submit(attempt):
            message = typed_text(request.get("text"))
            validate_message(message, multiline=TERMINAL_MULTILINE[self.provider], pictures=True)
            try:
                held = self.lock()
            except BlockingIOError:
                attempt.reason = "busy"
                return
            with held:
                state = self.verify_submission()
                # A relink on trial takes one plain line and no other key.
                if (state is None or self.trial.word is not None
                        or request.get("owner_generation") != self.generation):
                    return
                if (request.get("transcript") == NEW
                        and (os.path.lexists(self.transcript) or not new_place(self.transcript, self.uid))):
                    return
                delivery = GeminiPictureSend(self, state, deadline, attempt, request)
                if delivery.size() is None and request.get("transcript") != NEW:
                    return
                with contextlib.suppress(subprocess.SubprocessError):
                    if delivery.type_message(message):
                        delivery.receipt()

        return pictures.attempt(request.get("submission"), records, submit)

    def put_file(self, request, uid, data):
        if not self.files_tried:
            return {"accepted": False}
        return ClaudeGate.put_file(self, request, uid, data)

    def picture_receipts(self, request):
        """The message ID of each asked submission that is proven by now: a record can come long after the time limit of its
        send. This only reads the terminal's files and presses no key."""
        asked = request.get("submissions")
        if (not self.pictures_tried or not isinstance(asked, list) or not 1 <= len(asked) <= MAX_ASKED
                or not all(map(pictures.is_id, asked))):
            return {}
        with self.lock():
            GeminiPictureSend(self, None, 0, None, request).settle_all()
        folder = pictures.Owner().place.path
        raw = pictures.OwnPlace(folder / "submissions", folder).read("0.json", pictures.MIB)
        entries = json.loads(raw) if raw else {}
        return {key: entries[key]["message_id"] for key in asked
                if key in entries and entries[key].get("state") == "delivered" and "message_id" in entries[key]}

    # Stop. The order, the words and the memory are those of Claude: the same functions, not a copy.

    gone_or = ClaudeGate.gone_or
    try_stop = ClaudeGate.try_stop

    def stop(self, request, uid):
        """One stop request, with the answers and the one `gate_stop` record of `ClaudeGate.stop`. Only the form of the
        turn's ID differs."""
        turn = request.get("turn") if isinstance(request, dict) else None
        formed = isinstance(turn, str) and TURN_ID.fullmatch(turn) is not None
        attempt = {"armed": False}
        word, text_left = "unknown", False
        try:
            if formed and uid == self.caller_uid and request.get("type") == "stop":
                word, text_left = self.try_stop(request, turn, attempt)
        except Exception:  # Whatever failed: a clean "no" only while no key can have left.
            word = "unconfirmed" if attempt["armed"] else "unknown"
        audit("gate_stop", word if word in ("pressed", "unconfirmed") else "refused", code=word,
              **({"correlation_id": turn} if formed else {}))
        if word == "pressed":
            return {"accepted": True, "result": "pressed", "text_left": text_left}
        return {"accepted": False, "reason": word}

    def at_question(self):
        """The known questions are those of Claude Code. Every question of this provider refuses."""
        return False

    def stop_program(self, name=None):
        """True when the program in front is one that passed the trial. An interpreter or the shell of a script says
        nothing by its name, so the registered process decides."""
        name = (self.program() if name is None else name).casefold()
        if name in terminal_owner.RUNTIME_WRAPPERS or name in terminal_owner.SHELLS:
            command = terminal_owner.process_command(self.owner_pid, self.uid)
            return command is not None and terminal_owner.command_matches(*command, STOP_PROGRAMS)
        return name in STOP_PROGRAMS

    def stop_word(self):
        """The shared test of the screen, then two of this provider: the last row says that Escape cancels, which a
        loading screen does not, and the program is one that passed the trial."""
        word = super().stop_word()
        if word is not None:
            return word
        if not self.last_row.strip().casefold().startswith(TURN_FOOTER):
            return "unknown"
        try:
            return None if self.stop_program() else "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    def controls(self):
        result = {"send": True, "queue": False, "stop": False}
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
        result["pictures"] = self.pictures_tried
        result["files"] = self.files_tried
        if self.pictures_tried and self.look and attached_pictures(self.look[1], self.look[3]):
            result["attached"] = True
        result["turn"] = None
        if result["phase"] == "busy":
            try:
                source = self.open_transcript(None)
            except OSError:
                source = None
            if source is not None:
                with source:
                    result["turn"] = self.current_turn(source)
        # A turn with no ID, or one that already got its Escape, is not offered.
        turn = result["turn"]
        result["controls"]["stop"] = bool(self.stop_enabled and turn is not None and turn not in self.pressed_turns
                                          and self.trial.word is None and self.stop_word() is None)
        if self.menu_answers is not None:
            self.menu_answers.look()
        if self.permissions is not None and self.permissions.offered(result["reason"]):
            result["permissions"] = True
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
                    gate.draft_refused = False
                    accepted = gate.send(request, uid)
                    # The session can still end with it in the queue; then the page takes its word back.
                    reply = {"accepted": accepted, **({"queued": True} if accepted and gate.queued is True else {}),
                             **({"reason": "draft"} if not accepted and gate.draft_refused is True else {})}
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
