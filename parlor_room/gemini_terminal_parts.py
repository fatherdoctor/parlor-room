"""The registered Gemini input gate and its picture delivery checks."""

import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

from . import pictures, terminal_owner
from .audit import audit
from .claude_terminal import ClaudeGate, PictureSend, ShowGate
from .claude_terminal_parts import join_box_rows
from .latest_turn import NO_TURN, LatestTurn
from .messages import TERMINAL_MULTILINE, typed_text, validate_message
from .room import image_check
from .snapshot import session_context
from .terminal_gate import DeliveryUnconfirmed
from .terminal_owner import RegisteredGate
from .terminal_readiness import box_top, is_rule_line, picture_box, plain_rows, queued_messages, screen_busy
from .transcript import (
    HistoryScan, MAX_ASKED, MAX_FOLLOWED, MAX_HISTORY_SCAN, NEW, RECEIPT_CLOCK_MARGIN, Receipt,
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
ATTACHED_ROW = re.compile(
    r"[ \t]*(?:▸[ \t]+📎[ \t]+)?([1-9][0-9]{0,2}) media attached"
    r"(?:[ \t]+\((?:file, [^()\r\n]+, image/[\w.+-]+|[^()\r\n]+\.[a-zA-Z0-9]+)\))?"
    r"(?:[ \t]+\(ctrl\+o to expand\))?[ \t]*"
)
# Stands for one attached picture in what `GeminiPictureSend` compares. A terminal row never holds this character.
SIGN = "\x01"
# Beside `.system_generated/logs/` of the conversation. Read in reports of other people and not in a document of the
# program. In a wrong folder no copy is found, so the send stays `unsure`.
UPLOADS = ".user_uploaded"


def is_edge(row):
    """True for a rule line of the box. A draft row starts with the prompt sign or two spaces, so a `---` in it is none."""
    return is_rule_line(row) and not row[0].isspace()


def attached_pictures(rows, cursor_y):
    """The number in the sign over the box, 0 without a sign, or None for a sign that cannot be read. The rows of sent
    messages, `1 image(s) (...)`, stand higher and never count."""
    top = min(cursor_y, len(rows)) - 1
    while top >= 0 and not is_edge(rows[top]):
        top -= 1
    if top < 1:
        return 0
    found = ATTACHED_ROW.fullmatch(rows[top - 1])
    if found:
        return int(found[1])
    return None if "media attached" in rows[top - 1] else 0


def in_box(reason, rows, cursor_y):
    """True when `cursor_y` stands inside the input box, where a `media attached` sign counts."""
    if reason in ("ready", "draft", "dialog"):
        return reason != "dialog"
    # The cursor can stand on any row of a draft, so the lower edge can be further down.
    bottom = next((at for at in range(cursor_y + 1, len(rows)) if is_edge(rows[at])), None)
    top = None if bottom is None else box_top(rows, bottom - 1)
    return top is not None and top < cursor_y


def upload_digest(transcript, name, uid, *, inspect=None):
    """Read a bounded, account-owned upload without following links. Return its digest by default, or the
    result of inspecting its bytes. An unreadable or rejected file gives None."""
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
            if len(data) > pictures.PAGE_BYTES:
                return None
            return inspect(data) if inspect else hashlib.sha256(data).hexdigest()
    except (OSError, ValueError):
        return None
    finally:
        os.close(folder)


class GeminiPictureSend(PictureSend):
    """The facts of Antigravity CLI for the guarded steps of `PictureSend`.

    - The box is empty when the gate's own check says so; its gray hint is no text.
    - The number of attached pictures stands over the box. `look` puts one `SIGN` for each before the text, so every
      comparison of the steps compares the number too.
    - Ctrl+U empties the box. Whether it also takes the pictures away is not tried, so `cleanup` looks after it.
    - A draft cannot be put aside, so a box with anything in it is refused.

    Gemini may save the pictures under new names and in another format. The gate checks the box before Enter
    and keeps the send on disk. Later records with the same text and picture count are matched in send order."""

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
        rows = self.gate.look[1]
        # The message in the box can hold words such as "esc to cancel", so only the rows outside the box count.
        top = box_top(rows, y)
        if screen_busy([*rows[:top + 1], ">", *rows[y + 1:]], cursor_y=top + 1):
            if not self.pasted and not self.attempt.reason:
                self.attempt.reason = "picture_later"
            raise ValueError
        count = attached_pictures(rows, y)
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
            if not attempt.reason and self.gate.look and self.gate.look[0] == "draft":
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
            if attempt.state == "unsent" and self.pasted:
                try:
                    self.cleanup()
                finally:
                    if self.pasted:
                        with contextlib.suppress(Exception):
                            if self.gate.program() == self.state[2]:
                                attempt.reason = "attached"

    def cleanup(self):
        """One guarded Ctrl+U when the box holds text that this send typed, and a look after it. No other key."""
        box = self.look()[0]
        if not box:
            self.pasted = False
            return
        self.attempt.reason = self.left(box)
        if self.ours and self.ours.strip(SIGN) and self.guarded("C-u"):
            self.expect(("",), (self.ours, SIGN * self.ours.count(SIGN)))
            self.pasted = False
            self.attempt.reason = ""

    # The sends without a receipt.

    def kept(self):
        raw = self.place.read(self.file, pictures.MIB)
        if raw is None:
            if os.path.lexists(self.place.path / self.file):
                raise ValueError("The list of open sends cannot be read")
            return []
        return [dict(row, picture_count=row.get("picture_count", len(row.get("pictures", ()))))
                for row in json.loads(raw) if row["time"] > time.time() - pictures.KEEP_SECONDS]

    def keep(self, rows):
        if rows:
            self.place.write(self.file, json.dumps(rows).encode())
        else:
            self.place.delete(self.file)

    def enter(self, message):
        self.content = {"text": pictures.digest(message),
                        "picture_count": len(self.attempt.files)}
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
            content = {key: row[key] for key in ("text", "picture_count")}
            if "message_id" not in row and content not in contents:
                contents.append(content)
        for content in contents:
            self.settle(content)

    def settle(self, content, end=None):
        """Give the records up to `end` to the open sends with this text and picture count: the message of each send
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
        """Return matching records as (message ID, time, offset), oldest first. A repeated step is one message."""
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
                names = gemini_media_names(row)
                if (stamp is not None and stamp <= time.time() + RECEIPT_CLOCK_MARGIN
                        and names is not None and len(names) == content["picture_count"]
                        and all(upload_digest(self.gate.transcript, name, self.gate.uid, inspect=image_check.inspect)
                                for name in names)):
                    found.pop(message, None)
                    found[message] = stamp, offset
        return [(message, stamp, offset) for message, (stamp, offset) in reversed(found.items())]

    def receipt(self):
        while time.monotonic() < self.deadline:
            message = self.settle(self.content).get(self.request["submission"])
            if message is not None:
                self.attempt.state, self.attempt.message = "delivered", message
                return
            if not self.gate.owner_current() or not self.gate.enabled() or self.gate.agent_ended():
                return
            time.sleep(0.1)


class GeminiGate(ShowGate):
    default_modal_markers = ("upgrade to antigravity cli", "allow?", "allow once?", "do you want to proceed?")
    # Tried with a real `agy` 1.5.30: 20 of 20 pictures arrived, idle and while it worked, also two at once and a JPEG.
    # A Gemini chat takes one to four pictures with a text, and a picture without a text is refused; while Gemini works
    # the page says "Gemini takes no picture in this step. Send it again in a moment." This stays the quick switch: a
    # person sets it to `False` to turn pictures off again, and the gate then refuses such a send.
    pictures_tried = True
    show_tried = True  # agy 1.5.30 records run_command before its child finishes.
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
    attached_refused = False  # the last send met a `media attached` row over the box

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
        self.turns = LatestTurn(self.turn_in)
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

        if hasattr(self, "helper") and not hasattr(self, "wake"):
            self.announce()

    def show_calls(self, lines, info):
        from .gemini_terminal import scan_show

        return scan_show(self, lines, info)

    def show_caller(self, pid, uid, process):
        from .room.members import Identity

        agent = process["pid"]
        if pid == agent or not super().show_caller(pid, uid, process):
            return False
        # A nested session can address the outer socket directly, skipping command discovery.
        owner = pictures.Owner()
        for _ in range(Identity.WALK_STEPS):
            if pid == agent:
                return True
            current = terminal_owner.process_identity(pid, uid)
            if current is None or owner.gate(pid) is not None:
                return False
            pid = current[0]
        return False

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

    def interrupted(self, row):
        if row.get("status") == "CANCELED":
            return True
        if gemini_user_text(row) is not None:
            return False  # A person can write the words of the notice.
        text = row_notice_text(row)
        return text is not None and text.startswith(self.interrupt_prefixes)

    def current_turn(self, source):
        """The step id of the operator USER_INPUT that started the latest turn, or None."""
        return self.turns.read(source)[0]

    def turn_in(self, line):
        """What one row says about the latest turn, for `LatestTurn`. A row that cannot be read ends the turn."""
        if not line.strip():
            return None
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return NO_TURN
        if not isinstance(row, dict) or self.interrupted(row):
            return NO_TURN
        return (turn_id_for_row(row), None) if gemini_user_text(row) is not None else None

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

    def has_attached(self, look=None):
        """True when the look shows a `media attached` row directly over the input box."""
        look = self.look if look is None else look
        if look is None:
            return False
        reason, rows, _, y, steady = look
        if in_box(reason, rows, y) and attached_pictures(rows, y) != 0:
            return True
        # A new attachment can move the prompt between the cursor read and the capture.
        # On a moving screen also check the visible prompt independently of that cursor.
        return not steady and any(
            rows[at].startswith((">", "❯")) and is_edge(rows[at - 1]) and attached_pictures(rows, at) != 0
            for at in range(2, len(rows)))

    def verify_submission(self):
        """The state of `Gate.verify_submission`, and None while the look says `dialog` or shows attached media.
        No person has tried a paste into the menus of `agy`, so the gate takes no text and no key on such a screen,
        and a leftover picture must never go out with another message. The look is the one that this send makes,
        under the input lock: a screen of an earlier request proves nothing.

        After a number of `MenuAnswers` the digit can stand in the box, and a message would be glued to it. Until a
        look shows the box empty, or as it was before the number, a send is refused as `draft`."""
        self.draft_refused = self.attached_refused = False
        state = super().verify_submission()
        if state is None:
            return None
        reason, _ = self.inspect()
        if reason == "dialog" or not self.look:
            return None
        if self.has_attached():
            self.attached_refused = True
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
            if not isinstance(message, str) or not message.strip():
                attempt.reason = "no_text"  # `agy` takes pictures only with a text.
                return
            validate_message(message, multiline=TERMINAL_MULTILINE[self.provider])
            try:
                held = self.lock()
            except BlockingIOError:
                attempt.reason = "busy"
                return
            with held:
                # A relink on trial takes one plain line and no other key.
                if request.get("owner_generation") != self.generation or self.trial.word is not None:
                    return
                state = self.verify_submission()
                if request.get("owner_generation") != self.generation or self.trial.word is not None:
                    return
                if state is None:
                    if self.attached_refused:
                        attempt.reason = "attached"
                    elif self.draft_refused:
                        attempt.reason = "draft"
                    return
                if self.look and self.look[0] == "busy":
                    attempt.reason = "picture_later"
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

    # What stands in the box: the steps of `AgentBox.box`, with the facts of the trial with `agy` 1.5.30. It puts no
    # draft aside, so there is nothing to restore.

    def box_reader(self, state, deadline, attempt, request):
        return GeminiPictureSend(self, state, deadline, attempt, request)

    def box_parts(self, box, width):
        # The pictures stand over the box and take no cell of its rows.
        return join_box_rows(box.lstrip(SIGN), width), box.count(SIGN)

    def box_key(self, box):
        """One Escape takes all attached pictures away and leaves the text, and it goes out only while the look shows
        their row: on an empty box it would offer a rewind. Ctrl+U then clears the last line, from the cursor at its
        end, and Backspace joins the empty line to the one before it. Ctrl+C would end `agy`, and never goes out."""
        return "Escape" if SIGN in box else "BSpace" if box.endswith("\n") else "C-u"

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
        from .gemini_terminal import stop_request

        return stop_request(self, request, uid)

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
        from .gemini_menu import waiting_menu

        if waiting_menu(lines):
            return "dialog"
        self.last_row = next((row for row in reversed(lines) if row.strip()), "")
        reason = super().classify_screen(lines, cursor_x, cursor_y)
        if in_box(reason, lines, cursor_y) and attached_pictures(lines, cursor_y) != 0:
            return "draft"
        return reason

    def status(self):
        self.last_row = ""
        result = super().status()
        if result["reason"] == "unknown":
            result["detail"] = "The registered pane or its Gemini screen could not be verified."
        result["controls"] = self.controls()
        result["pictures"] = self.pictures_tried
        result["files"] = self.files_tried
        if self.has_attached():
            result["attached"] = True
        if self.box_waits():
            result["box"] = True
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
        from .gemini_terminal import menu_status

        menu_status(self, result)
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
