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
from .claude_terminal import TEXT_WAIT, ClaudeGate, PictureSend
from .messages import TERMINAL_MULTILINE, typed_text, validate_message
from .snapshot import session_context
from .terminal_gate import DeliveryUnconfirmed
from .terminal_owner import RegisteredGate
from .terminal_readiness import PROMPT_PREFIXES, is_rule_line, picture_box, plain_rows, queued_messages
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


def media_attached(rows, cursor_y):
    """True when a row over the box says that media is attached, also a sign that cannot be read. While the agent writes,
    the cursor can stand outside the box, so the plain sign over any box counts too."""
    return attached_pictures(rows, cursor_y) != 0 or any(
        ATTACHED_ROW.fullmatch(row) and is_rule_line(rule) and prompt.startswith(PROMPT_PREFIXES)
        for row, rule, prompt in zip(rows, rows[1:], rows[2:]))


def upload_digest(transcript, name, uid):
    """The sha256 of one image in the upload folder of this conversation, or None. No step to the file is a link, and the
    file is a plain one of this account with one name and a whole image. The program can save a picture anew, so its
    size may be over that of a picture from the page."""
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
            data = source.read(pictures.SHOW_BYTES + 1)
        if len(data) > pictures.SHOW_BYTES:
            return None
        pictures.image_check.inspect(data)  # A ValueError says that this is no whole image.
    except (OSError, ValueError):
        return None
    finally:
        os.close(folder)
    return hashlib.sha256(data).hexdigest()


class GeminiPictureSend(PictureSend):
    """The facts of Antigravity CLI for the guarded steps of `PictureSend`.

    - The box is empty when the gate's own check says so; its gray hint is no text.
    - The number of attached pictures stands over the box. `look` puts one `SIGN` for each before the text, so every
      comparison of the steps compares the number too.
    - Ctrl+U takes away the text only; in `agy` 1.5.30 the pictures stay attached, so `cleanup` looks after it and
      leaves the reason `"attached"` when they stay. Nobody knows a key that takes out a picture, so none is pressed.
    - A draft cannot be put aside, so a box with anything in it is refused.

    The record of a message does not name our pictures, and `agy` 1.5.30 can save a large PNG as a smaller JPEG, so the
    bytes prove nothing. The gate pasted the pictures itself and looked at the box before Enter: a later record with the
    text and the same number of images is enough. A send that has no receipt is kept on the disk before Enter, for each
    conversation: such a record can be the one of any open send with this text and this number of pictures."""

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
        box = SIGN * count + text
        # The guarded key waits with input off before this last look. A record can arrive during that wait.
        if off and self.content and box == self.ours:
            self.keep_before_enter()
        return box, state, x, y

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
        """One guarded Ctrl+U when the box holds exactly what this send typed and a text is a part of it, and a look after
        it. No other key. A box that cannot be read after a paste counts as one with a picture in it."""
        try:
            box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT), moving=True)[0]
        except (ValueError, OSError, subprocess.SubprocessError):
            if self.pasted or self.paste_uncertain:
                self.attempt.reason = "attached"
            raise
        self.attempt.reason = self.left(box) if box else ""
        if self.ours and self.ours.strip(SIGN) and self.guarded("C-u"):
            self.expect(("",), (self.ours, SIGN * self.ours.count(SIGN)))
            self.attempt.reason = ""

    # The sends without a receipt.

    @staticmethod
    def group_of(row):
        """The hash of the text and the number of pictures. Sends that share both cannot be told apart by a record. A row
        keeps the digests of its pictures, as in earlier versions; only their number counts."""
        return row["text"], len(row["pictures"])

    @staticmethod
    def not_before(stamp, sent):
        """Whether a record's time can be at or after `sent`. The program writes whole seconds, cut off: such a time stands
        for its whole second. A time with a fraction is exact."""
        return stamp >= (int(sent) if stamp == int(stamp) else sent)

    def kept(self):
        raw =self.place.read(self.file, pictures.MIB)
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
        content = {"text": pictures.digest(message),
                   "pictures": [digest.hex() for _, digest in self.attempt.files]}
        size = self.size()
        if size is not None and self.request["transcript"] == NEW:
            return False
        size = size or 0
        # A record from before this Enter belongs to an earlier send. What comes behind `size` can be of this one.
        self.settle(self.group_of(content), size)
        if self.request["transcript"] == NEW and self.generation != NEW:
            return False
        self.content = content
        try:
            return self.guarded("Enter")
        finally:
            if self.attempt.state == "unsent":
                self.content = {}  # The guarded Ctrl+U in cleanup also looks with input off.
                self.keep([row for row in self.kept() if row["id"] != self.request["submission"]])

    def keep_before_enter(self):
        rows = self.kept()
        size = self.size()
        if (size is None) != (self.request["transcript"] == NEW):
            raise ValueError("The transcript changed before Enter")
        rows.append({"id": self.request["submission"], "start": size or 0, "time": time.time(),
                     "generation": self.generation, **self.content})
        self.keep(rows)

    def settle_all(self):
        """`settle` for every open send of this conversation."""
        for wanted in dict.fromkeys(self.group_of(row) for row in self.kept() if "message_id" not in row):
            self.settle(wanted)

    def settle(self, wanted, end=None):
        """Give the records up to `end` to the open sends of the group `wanted`, the oldest to the oldest: the message of
        each send that is proven now. A record from before the Enter of a send is not for it. With fewer records than open
        sends nobody can say whose they are, and nothing changes."""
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
        group = [row for row in current if "message_id" not in row and self.group_of(row) == wanted]
        # One iterator for all sends: each goes on behind the record that the send before it took.
        found = iter(self.records(wanted, group[0]["start"], end, spent) if group else ())
        proven = {}
        for row in group:
            message = next((message for message, stamp, offset in found
                            if offset >= row["start"] and self.not_before(stamp, row["time"])), None)
            if message is None:
                return {}
            proven[row["id"]] = message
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

    def records(self, wanted, start, end, spent):
        """`(message ID, time, offset)` of each message from `start` on whose record has the text and the number of pictures
        of the group `wanted`, oldest first. A step that is written twice is one message."""
        text, count = wanted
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
                if message is None or message in spent or pictures.digest(line_feeds(gemini_user_text(row))) != text:
                    continue
                stamp = recorded_time(row.get("created_at"))
                if (stamp is not None and stamp <= time.time() + RECEIPT_CLOCK_MARGIN
                        and self.has_pictures(row, count)):
                    found.pop(message, None)
                    found[message] = stamp, offset
        return [(message, stamp, offset) for message, (stamp, offset) in reversed(found.items())]

    def has_pictures(self, row, count):
        """Whether the record names this number of pictures, and each is an image in the upload folder."""
        names = gemini_media_names(row)
        return (names is not None and len(names) == count
                and all(upload_digest(self.gate.transcript, name, self.gate.uid) is not None for name in names))

    def receipt(self):
        while time.monotonic() < self.deadline:
            message = self.settle(self.group_of(self.content)).get(self.request["submission"])
            if message is not None:
                self.attempt.state, self.attempt.message = "delivered", message
                return
            if not self.gate.owner_current() or not self.gate.enabled() or self.gate.agent_ended():
                return
            time.sleep(0.1)


class GeminiGate(RegisteredGate):
    """Accept one to four pictures with text, as tried with `agy` 1.5.30.

    Pictures without text are refused. While Gemini works, the page says
    "Send it again in a moment." Set `pictures_tried` to False to turn picture input off.
    """

    default_modal_markers = ("upgrade to antigravity cli", "allow?", "allow once?", "do you want to proceed?")
    pictures_tried = True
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
    # Why the box refused the last send: "draft" for such a digit, "attached" for a picture, or "".
    box_refusal = ""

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

        A picture that is attached would go out with any message, so each send is refused as `attached` until it is
        gone, and a send whose look failed is refused too.

        After a number of `MenuAnswers` the digit can stand in the box, and a message would be glued to it. Until a
        look shows the box empty, or as it was before the number, a send is refused as `draft`."""
        self.box_refusal = ""
        state = super().verify_submission()
        if state is None:
            return None
        reason, _ = self.inspect()
        if reason == "dialog" or self.look is None:
            return None
        if media_attached(self.look[1], self.look[3]):
            self.box_refusal = "attached"
            return None
        if self.digit_left is not None:
            if self.message_box() not in ("", self.digit_left):
                self.box_refusal = "draft"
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
                attempt.reason = "text_needed"  # `agy` 1.5.30 does not send pictures alone. The page has the words.
                return
            validate_message(message, multiline=TERMINAL_MULTILINE[self.provider])
            try:
                held = self.lock()
            except BlockingIOError:
                attempt.reason = "busy"
                return
            with held:
                state = self.verify_submission()
                attempt.reason = self.box_refusal
                # A relink on trial takes one plain line and no other key.
                if (state is None or self.trial.word is not None
                        or request.get("owner_generation") != self.generation):
                    return
                if (request.get("transcript") == NEW
                        and (os.path.lexists(self.transcript) or not new_place(self.transcript, self.uid))):
                    return
                # A turn at work stopped the paste in the middle, so pictures wait for an idle chat. A text in the box
                # is named as a draft below.
                if self.look[0] not in ("ready", "draft") and not self.message_box():
                    attempt.reason = "picture_later"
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
        reason = super().classify_screen(lines, cursor_x, cursor_y)
        # An attached picture is a draft, so no wake of the room types into that box either.
        return "draft" if reason == "ready" and media_attached(lines, cursor_y) else reason

    def status(self):
        self.last_row = ""
        result = super().status()
        if result["reason"] == "unknown":
            result["detail"] = "The registered pane or its Gemini screen could not be verified."
        result["controls"] = self.controls()
        result["pictures"] = self.pictures_tried
        result["files"] = self.files_tried
        # Also while the page sends no pictures: one that a person attached stops every message.
        if self.look and media_attached(self.look[1], self.look[3]):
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
