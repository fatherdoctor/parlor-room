"""Bounded, read-only local transcripts and a narrow owner input client."""

import contextlib
import json
import os
import secrets
import socket
import stat
import time
from pathlib import Path
from uuid import UUID

from . import files
from . import pictures as media
from .local_socket import peer_uid
from .masking import mask_text
from .messages import TERMINAL_MULTILINE, MessageError, display_text, typed_text, validate_message
from .snapshot import (SHORTENED, DecisionRefused, Snapshot, file_changes, line_count, session_context, shown_answer,
                       transcript_detail)
from .terminal_gate_more import CLAUDE_MENU_STATUS, terminal_status
from .transcript_file import HISTORY_SECONDS, event_id, open_transcript
from .transcript_more import (
    CODEX_FORMAT, CODEX_VERSION, GEMINI_PERMISSION_CHOICES, MARK, MAX_ANSWERED_LINES, MAX_ANSWERED_TEXT, MAX_EVENTS,
    MAX_HELD, MAX_HISTORY_SCAN, MAX_PICTURE_SCAN, MAX_RECORD, MAX_SHORT, MAX_TAIL, MIN_MESSAGES, PERMISSION_CHOICES,
    PERMISSION_TOOLS, PERMISSION_WORDS, PICTURE_TEXT, TURN_DURATION, UNSUPPORTED, UNSURE_SECONDS, GateUnreachable,
    HistoryScan, ReadBefore, Receipt, SentMessage, Unsupported, complete_lines_backwards, cursor_place,
    menu_status, permission_card, without_pictures,
)
from .transcript_parts import (
    CLAUDE_INTERRUPTS, CLAUDE_NON_OPERATOR_PREFIXES, CLAUDE_PASTE, GEMINI_ENDED, GEMINI_TIMES,
    GEMINI_TOOLS, MAX_TEXT, PICTURE_NOTICE, PICTURE_SIGNS, RECEIPT_CLOCK_MARGIN, TRANSCRIPT_FORMATS,
    DisplayRow, HiddenPaths, PicturePrompt, TranscriptFormat, claude_context, claude_diff,
    claude_enqueued, claude_hidden, claude_notice_text, claude_operator_text, claude_peer,
    claude_prompt_text, claude_queued, claude_queued_text, claude_receipt_text, claude_text_event,
    claude_typed, claude_user_text, claude_waiting_text, display, display_gemini, gemini_argument,
    gemini_calls, gemini_cut_prompt, gemini_media_names, gemini_message_id, gemini_pictures,
    gemini_result, gemini_shortened, gemini_user_text, input_text, line_feeds, matches_receipt,
    picture_prompt, picture_record, proofs, receipt_text, recorded_time, same_text, starts_turn, text,
    user_text,
)


PICTURE_LEFT = "A picture is still in the box of the terminal. Remove it there."
# How many uncertain sends the server asks the gate of Gemini about at once. The answer must fit in 1024 bytes.
MAX_ASKED = 8
# The longest answer of the send gate, its line end included. Only the answer to `permission_list` may be longer.
MAX_GATE_REPLY = 1024
MAX_PERMISSION_LIST = 72 * 1024
# The answer to `put_file` holds a path, which can be longer than a receipt.
MAX_FILE_REPLY = 16 * 1024
RECEIPT_MARGIN = 5
RECEIPT_IDLE_SAMPLE_GAP = 2.5
# An unconfirmed send keeps looking for its text this long. A message typed during a long tool step is
# recorded only at the next step, so it can land well after the receipt window. The warning ends with
# the watch: a later send, or the terminal, is the place to check after that.
LATE_RECEIPT_SECONDS = 120
ENDED = "The agent has ended."
# In the place of a transcript's device and inode: the conversation has no file yet. Claude Code makes the file with
# the first message, and after `/clear` the same process starts another one.
NEW = "new"
# How many sent messages are followed, and how much of the file one look reads for them.
MAX_FOLLOWED = 20
# The limit of one stop request at the gate, and what the page reads for each word of a refusal.
STOP_SECONDS = 1.5
STOP_ENDED = "The turn ended."
STOP_TEXT_LEFT = "Stopped. There is text in the terminal's box."
STOP_REFUSALS = {
    "ended": STOP_ENDED,
    "dialog": "Could not stop: a question or a menu is open in the terminal.",
    "draft": "Could not stop: there is text in the terminal's box.",
    "busy": "Could not stop: try again in a moment.",
    "again": "Could not stop: Stop works once for a turn, and not within 5 seconds of another.",
    "off": "Could not stop: browser input is off.",
    "unknown": "Could not stop: the terminal could not be checked.",
    "unconfirmed": "Could not stop: the terminal did not confirm the key.",
}
# What stands in the box of the agent: the verbs of the gate (`ShowGate.box`), the limit of one such request, and the
# longest answer. Only the answer to a look is long: it holds the whole draft, and no other place keeps it.
BOX_VERBS = ("box_look", "box_clear", "box_restore")
BOX_SECONDS = 5
MAX_BOX_REPLY = 256 * 1024


def new_place(path, uid):
    """True when a transcript that does not exist yet may come at this path: no part of the path is a link, and the
    folder that will hold the file is a real folder of the account `uid` (None: of any account)."""
    path = os.fspath(path)
    try:
        folder = os.lstat(os.path.dirname(path))
    except OSError:
        return False
    return (os.path.realpath(path) == path and stat.S_ISDIR(folder.st_mode)
            and (uid is None or folder.st_uid == uid))


def is_written(path):
    """True when the transcript is there as a regular file. Only then can a process that took the place of the pinned
    one be the same conversation, started again: with no file, nothing connects the two."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def process_start(pid):
    try:
        # The command name may contain spaces or parentheses.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[19]) if fields[0] not in ("Z", "X") else None
    except (OSError, ValueError, IndexError):
        return None


def _process_start_owned(pid, uid):
    if uid is not None:
        try:
            if (Path("/proc") / str(pid)).stat().st_uid != uid:
                return None
        except OSError:
            return None
    return process_start(pid)


class TranscriptAdapter:
    queued_input = False
    supports_approvals = False
    names_answer = True

    def __init__(self, path, input_socket=None, provider="claude", input_uid=None, owner_process=None, owner_uid=None):
        if input_socket and (type(input_uid) is not int or input_uid <= 0):
            raise ValueError("The input gate requires an unprivileged owner UID")
        if owner_process is not None and (not isinstance(owner_process, dict)
                or any(type(owner_process.get(key)) is not int or owner_process[key] <= 0
                       for key in ("pid", "start_ticks"))):
            raise ValueError("Configure a pinned owner process identity")
        self.owner_process = owner_process
        self.owner_uid = owner_uid
        self.path = Path(path)
        # The path that `follow` named; `adopt` makes it the path of this adapter.
        self.wanted = self.path
        # `relink` gave another owner process, and `adopt` has not started the new view yet.
        self.renewed = False
        # This adapter has opened the file of its path. A file that was there and is gone has moved; one that was
        # never there is a conversation with no message yet.
        self.existed = False
        self.pictures = self.files = False
        self.picture_messages = {}
        self.picture_evidence = {}
        self.input_socket = input_socket
        self.input_uid = input_uid
        self.provider = provider
        # Of Codex only the rollout file is read here, for `history` and its pages: it takes no input, and
        # `sessions_parts.ADAPTERS` gives the live view of Codex to `CodexAdapter` as before.
        if provider == "codex" and input_socket:
            raise ValueError("The transcript of Codex is read only")
        self.multiline = TERMINAL_MULTILINE.get(provider, False)
        self.receipt = None
        self.delivery = None
        # After a receipt times out: the same receipt keeps looking (late), and the warning ends at warn_until.
        self.late = None
        self.warn_until = None
        # The messages of the page (SentMessage), oldest first, and where the next look at the file starts.
        self.followed = []
        self.follow_from = 0
        self.follow_file = None  # The file that `follow_from` is a place in.
        self.owner_generation = None
        self.registered_input = False
        self.format = CODEX_FORMAT if provider == "codex" else TRANSCRIPT_FORMATS[provider]
        self.generation = None
        self.view = None
        self.context = {}  # The newest session fields of this generation, for `Snapshot.context`.
        self.before = ReadBefore()
        # Stop: `(turn, owner generation, token)` of the last offer, and whether the last snapshot showed it.
        self.stop_offer = None
        self.stop_shown = False
        self.supports_approvals = provider in ("claude", "gemini") and bool(input_socket)
        # The permission requests, each `(pending entry, short line)` by ID: `asked` were shown and have no end yet,
        # `offered` are in the last snapshot, and only those take a decision.
        self.asked = {}
        self.offered = {}
        self.answered = {}  # ID -> (the line of `Snapshot.answered`, the word on confirmation), oldest first

    from .transcript_more import (
        decide, earlier_page, end_queue, follow_sent, followed_words, history, keep_answer, parsed,
        permission_requests, scan_back,
    )

    def codex_head(self, source, size, scan):
        """The thread of a Codex rollout from its first record, which is read once for a file and counts for the
        scan: the ID of `session_meta`, None while that record has no line end yet, or False when its ID, its
        version of the CLI or its time is not of a known form."""
        block = self.before.read(source, 0, min(size, MAX_TAIL))
        first = block[0].split(b"\n", 1) if block is not None else [b""]
        if len(first) < 2:
            return None if size < MAX_TAIL else False
        scan.remaining -= len(block[0])
        try:
            row = json.loads(first[0])
            payload = row["payload"] if row["type"] == "session_meta" else {}
            known = recorded_time(row["timestamp"]) is not None and CODEX_VERSION.fullmatch(payload["cli_version"])
            return str(UUID(payload["id"])) if known else False
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return False

    def with_messages(self, source, info, events, earlier):
        """The view of a transcript: the rows of its tail, and with fewer than MIN_MESSAGES messages also older ones.
        The rows of the last view stay, with no new read. The first view is given as it is; each later look reads
        one more bounded pass, within what the tail left of MAX_HISTORY_SCAN: first what came between the last view
        and this tail, then further back until the messages are enough or the history ends.

        The view gets no longer than the last one or MAX_EVENTS rows: the oldest rows go and the cursor follows them.
        When a message would be missed, the oldest steps give way instead. The rows of the tail all stay."""
        known, edge = self.before, cursor_place(earlier or 0)[0]
        tail = [(known.places[event["id"]], event) for event in events]
        # The end of the newest whole record. The next look goes on from there.
        upto = next((stop + 1 for _, stop in known.records), edge)
        wanted = MIN_MESSAGES - sum(event["kind"] == "message" for event in events)
        rows, unread = tail, [(0, earlier)] if earlier else []
        if wanted > 0 and earlier and known.rows is not None:
            shown = {event["id"] for event in events}
            older = [row for row in known.rows if row[0] < edge and row[1]["id"] not in shown]
            missing = wanted - sum(event["kind"] == "message" for _, event in older)
            room = max(MAX_EVENTS, len(known.rows)) - len(events)
            # The tail can go further back than the last look read.
            unread = [(low, cursor if cursor_place(cursor)[0] <= edge else earlier)
                      for low, cursor in known.unread if low < edge]
            if edge > known.upto:
                unread.append((known.upto, earlier))
            # A pass with less than one record left to read would not get on.
            if (unread and (unread[-1][0] or missing > 0)
                    and known.spent + MAX_TAIL + 2 < MAX_HISTORY_SCAN):
                low, cursor = unread.pop()
                end, before, _ = cursor_place(cursor)
                found, cursor = self.scan_back(source, info, end, True, before, 0 if low else missing)
                older = [(known.places[event["id"]], event) for event in found
                         if known.places[event["id"]] >= low] + older
                if cursor and cursor_place(cursor)[0] > low:
                    unread.append((low, cursor))
            kept = []
            for place, event in sorted(older, key=lambda row: row[0])[::-1]:
                if event["id"] in shown:
                    continue
                if wanted <= 0 and len(kept) >= room and place != kept[-1][0]:
                    unread = [(0, kept[-1][0]), *(part for part in unread if part[0] > kept[-1][0])]
                    break
                shown.add(event["id"])
                kept.append((place, event))
                wanted -= event["kind"] == "message"
            steps = [event["id"] for _, event in kept[::-1] if event["kind"] != "message"]
            gone = steps[:max(0, len(kept) - room)]
            rows = [row for row in kept[::-1] if row[1]["id"] not in gone] + tail
        known.rows, known.unread, known.upto = rows, unread, upto
        self.picture_messages = known.named = {**known.named, **self.picture_messages}
        # Until a gap between visible rows is read, the last published view still has a usable paging cursor.
        if known.view is not None and rows and any(low > rows[0][0] for low, _ in unread):
            return known.view
        # All unread parts are below the oldest row here. Paging starts at the newest one, so it skips none of them.
        return [event for _, event in rows], unread[-1][1] if unread else None

    def stop_token(self, gate, phase):
        """The token of the turn that the gate offers to stop, or None. One token for one pair of turn and owner
        generation; the turn's ID itself stays here.

        The turn is at work (phase `busy`), or the gate says `question`: a question that Stop answers with no is
        open in it. The word of such a screen can be `dialog`, which has no phase; no other `dialog` passes."""
        controls, turn = gate.get("controls"), gate.get("turn")
        at_work = phase == "busy" or gate.get("question") is True
        self.stop_shown = (at_work and isinstance(controls, dict) and controls.get("stop") is True
                           and isinstance(turn, str) and bool(turn) and bool(self.owner_generation))
        if not self.stop_shown:
            return None
        if self.stop_offer is None or self.stop_offer[:2] != (turn, self.owner_generation):
            # A plain echo from a page without the confirmation must never end a session.
            ending = self.provider == "gemini" and turn.startswith("menu-")
            value = "?" + secrets.token_hex(16)[1:] if ending else secrets.token_hex(16)
            self.stop_offer = (turn, self.owner_generation, value)
        return self.stop_offer[2]

    def owner_current(self):
        owner = self.owner_process
        return owner is None or process_start(owner["pid"]) == owner["start_ticks"]

    def refresh_owner(self, gate):
        """Adopt a live same-UID owner process reported by the authenticated owner gate. Never for a conversation with
        no file: the process that ended before its first message left nothing that another one could go on with."""
        if not self.input_socket or not isinstance(gate, dict) or not gate.get("available"):
            return False
        if not is_written(self.path):
            return False
        owner = gate.get("owner_process")
        if (not isinstance(owner, dict)
                or any(type(owner.get(key)) is not int or owner[key] <= 0 for key in ("pid", "start_ticks"))):
            return False
        expected_uid = self.input_uid if self.input_uid is not None else self.owner_uid
        if _process_start_owned(owner["pid"], expected_uid) != owner["start_ticks"]:
            return False
        self.owner_process = {"pid": owner["pid"], "start_ticks": owner["start_ticks"]}
        self.update_owner(gate.get("generation"))
        return True

    def follow(self, path):
        """The same agent and the same process have another conversation: Claude Code after `/clear`. The registry
        calls this for a registration whose transcript alone changed. The next call of the adapter starts the new
        conversation with a new view, so a draft, a receipt and a Stop of the old one are refused."""
        self.wanted = Path(path)

    def relink(self, owner_process):
        """The same agent runs the same conversation in another process: its session started again. The registry
        calls this for a registration whose pinned process alone changed, after it saw that the process lives. The
        process counts at once, for the caller check of a room. The next call of the adapter starts a new view, so a
        draft, a receipt and a Stop of the old process are refused. Nothing happens when the adapter has that
        process from its gate already (`refresh_owner`)."""
        if owner_process != self.owner_process:
            self.owner_process = {"pid": owner_process["pid"], "start_ticks": owner_process["start_ticks"]}
            self.renewed = True

    def adopt(self):
        """Go to the path that `follow` named, and to the process that `relink` named. Every call that reads or
        sends starts with it, under the session's lock."""
        path, renewed = self.wanted, self.renewed
        if path == self.path and not renewed:
            return
        self.renewed = False
        self.generation = None
        self.view = None
        self.context = {}
        self.stop_offer = None
        self.stop_shown = False
        if self.receipt:
            self.finish_receipt("unconfirmed")
        self.end_queue()
        if path == self.path:
            # The same file goes on: what was read of it stays, and a late look still finds its text there.
            return
        self.path = path
        self.asked, self.offered, self.answered = {}, {}, {}
        self.existed = False
        self.before = ReadBefore()
        # A late look would read the new file for a text that went to the old conversation.
        self.late = None
        self.follow_file = None
        for sent in self.followed:
            sent.over = True

    def moved(self) -> Snapshot:
        self.generation = None
        self.view = None
        self.stop_shown = False
        if self.receipt:
            self.finish_receipt("unconfirmed")
        self.end_queue()
        return Snapshot(events=[], pending=[], status="Session moved. Ask the administrator to reconnect it.",
                        send=False, generation=None, delivery=self.delivery, **self.followed_words())

    def snapshot(self) -> Snapshot:
        self.pictures = self.files = False
        self.picture_evidence = {}
        self.picture_messages = {}
        self.offered = {}
        self.adopt()
        self.expire_warning()
        prefetched_gate = None
        if not self.owner_current() and self.input_socket:
            try:
                prefetched_gate = self.exchange({"type": "status"}, timeout=0.7)
                self.refresh_owner(prefetched_gate)
            except GateUnreachable:
                self.end_unreachable_receipt()
            except (TimeoutError, OSError, RuntimeError, ValueError):
                prefetched_gate = None
        if not self.owner_current():
            return self.moved()
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            source = os.fdopen(os.open(self.path, flags), "rb")
        except FileNotFoundError:
            # Without a pinned process the rule is the old one: a transcript exists.
            if not self.owner_process:
                raise
            if self.existed:
                return self.moved()
            if not new_place(self.path, self.owner_uid):
                raise
            # The process lives and has written no message yet: an empty conversation.
            source = None
        events, earlier = [], None
        with source or contextlib.nullcontext():
            if source is None:
                generation, size = NEW, 0
            else:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise RuntimeError("Transcript is not a regular file")
                if self.owner_uid is not None and info.st_uid != self.owner_uid:
                    raise RuntimeError("Transcript owner changed")
                if not info.st_nlink and self.owner_process:
                    return self.moved()
                generation, size = f"{info.st_dev}:{info.st_ino}", info.st_size
                self.existed = True
            if generation != self.generation:
                # The first file of a conversation that was shown as empty goes on in the same view, so a draft
                # of the page stays valid.
                came = self.generation == NEW and self.view is not None
                if source is not None:
                    if self.follow_file not in (None, generation):
                        # Another file is another conversation, also when the session had moved in between.
                        self.end_queue()
                        self.follow_from = size
                    self.follow_file = generation
                self.generation = generation
                if not came:
                    self.view = secrets.token_hex(16)
                self.context = {}
            for held in (self.receipt, self.late):
                # A message that went out before the file was there waits for the file of this same path.
                if held and held.generation == NEW:
                    held.generation = generation
            if self.receipt:
                if self.receipt.generation != generation or self.receipt.offset > size:
                    self.finish_receipt("unconfirmed")
                elif source is not None and self.receipt.find(source, self.provider):
                    self.finish_receipt("confirmed")
            if self.late:
                if self.late.generation != generation or self.late.offset > size:
                    self.late = None
                elif source is not None and self.late.find(source, self.provider):
                    self.finish_receipt("confirmed")
            if source is not None:
                self.follow_sent(source, info)
                events, earlier = self.history(source, info, size)
        can_send = False
        phase = None
        stop = None
        self.stop_shown = False
        status = "View only. Send from the terminal."
        gate = None
        if self.input_socket:
            try:
                gate = prefetched_gate if prefetched_gate is not None else self.exchange({"type": "status"}, timeout=0.7)
                reported = gate.get("owner_process")
                if source is None and isinstance(reported, dict) and any(
                        reported.get(key) != self.owner_process[key] for key in ("pid", "start_ticks")):
                    # The gate types into another process than the one whose empty conversation this is.
                    return self.moved()
                owner = gate.get("generation") if gate.get("available", True) else None
                self.update_owner(owner)
                if not self.owner_current():
                    self.refresh_owner(gate)
                # Only a registered gate reports a live owner. Scratch probes
                # still wait for a receipt before accepting another submission.
                self.registered_input = bool(owner) and isinstance(gate.get("owner_process"), dict)
                if self.provider == "gemini":
                    # Its transcript does not hold these fields.
                    self.context = session_context(gate.get("context"))
                menu = gate.get("menu") if self.provider == "claude" and gate.get("menu") in ("question", "plan") else None
                can_send = gate.get("ready") is True or menu is not None
                self.pictures = gate.get("pictures") is True
                self.files = gate.get("files") is True
                phase = gate.get("phase") if gate.get("phase") in ("idle", "busy") else None
                stop = self.stop_token(gate, phase) if self.registered_input else None
                self.check_receipt_deadline(phase)
                status = terminal_status(gate, menu, can_send, phase, stop, status, self.provider, PICTURE_LEFT)
            except TimeoutError:
                gate = None
                status = "Terminal status is slow."
                self.check_receipt_deadline(None)
            except (OSError, RuntimeError, ValueError) as exc:
                if isinstance(exc, GateUnreachable):
                    # Before update_owner, which would end the receipt without the late watch.
                    self.end_unreachable_receipt()
                gate = None
                self.update_owner(None)
                status = "Terminal unavailable."
                self.check_receipt_deadline(None)
        if not self.owner_current():
            return self.moved()
        pending = self.permission_requests(gate)
        if self.provider == "gemini":
            status, can_send = menu_status(gate, pending, status, can_send, stop)
        result = {"events": events, "pending": pending, "status": status,
                  "send": can_send and (self.receipt is None or self.registered_input), "generation": self.view,
                  "delivery": self.delivery, "earlier": earlier, "phase": phase, **self.followed_words()}
        if self.answered:
            result["answered"] = [dict(line) for line, _ in self.answered.values()]
        if self.pictures:
            result["pictures"] = True
        if self.files:
            result["files"] = files.capability(self.provider)
        if self.context:
            result["context"] = dict(self.context)
        if self.stop_shown and stop:
            # Only with a stop to offer; the other keys of `TurnControls` stay empty for a terminal. A turn that
            # can be stopped is not over, also while a question is open in it and the look gives no phase.
            result["controls"] = {"active": True, "queued": [], "more": False, "stop": stop, "run": None}
        return result

    def update_owner(self, generation):
        if generation != self.owner_generation:
            if self.receipt:
                self.finish_receipt("unconfirmed")
            self.owner_generation = generation
            self.view = secrets.token_hex(16)

    def finish_receipt(self, status, *, late=False):
        """End the receipt. A timed-out one (late) keeps looking, so a slow transcript still turns it Delivered."""
        self.late = self.receipt if late and status == "unconfirmed" else None
        self.receipt = None
        self.delivery = status
        self.warn_until = time.monotonic() + LATE_RECEIPT_SECONDS if status == "unconfirmed" else None

    def end_unreachable_receipt(self):
        """The receipt time limit runs only on an idle gate, so a gate that is gone ends the wait itself."""
        if self.receipt:
            self.finish_receipt("unconfirmed", late=True)

    def expire_warning(self):
        if self.warn_until is not None and time.monotonic() >= self.warn_until:
            self.late = None
            self.warn_until = None
            if self.delivery == "unconfirmed":
                self.delivery = None

    def check_receipt_deadline(self, phase):
        if not self.receipt:
            return
        if phase != "idle":
            self.receipt.idle_since = None
            self.receipt.last_idle_sample = None
            return
        now = time.monotonic()
        last_idle = self.receipt.last_idle_sample
        if last_idle is None or now - last_idle > RECEIPT_IDLE_SAMPLE_GAP:
            self.receipt.idle_since = now
        self.receipt.last_idle_sample = now
        if now - self.receipt.idle_since >= RECEIPT_MARGIN:
            self.finish_receipt("unconfirmed", late=True)

    def picture(self, receipt, call):
        if not self.input_socket or self.provider != "claude":
            raise ValueError
        reply = self.exchange({"type": "picture", "picture": receipt, "call": call}, timeout=2)
        return reply["data"], reply["caption"]

    def late_receipts(self, submissions):
        """The message ID of each of these sends that the gate of Gemini has proven by now. It types nothing."""
        if not self.input_socket or self.provider != "gemini" or not self.pictures:
            return {}
        try:
            reply = self.exchange({"type": "picture_receipts", "transcript": self.generation,
                                   "submissions": submissions}, timeout=0.7)
        except (OSError, RuntimeError, ValueError):
            return {}
        found = reply.get("receipts")
        if not isinstance(found, dict):
            return {}
        return {key: value for key, value in found.items() if key in submissions and media.is_name(value)}

    def send_pictures(self, message, generation, submission, records):
        if not self.pictures:
            return {"state": "unsent"}
        try:
            return self.send(message, generation, batch=(submission, records))
        except (GateUnreachable, ValueError):
            return {"state": "unsent"}

    def put_file(self, generation, record, data):
        """Give the helper of the owner the bytes of one file, and return the path that it kept them at."""
        if not self.files or not self.input_socket:
            raise ValueError("This session takes no file")
        self.adopt()
        if not self.owner_current() or not self.view or generation != self.view or not self.generation:
            raise ValueError("The transcript changed. Wait for the live view to refresh.")
        reply = self.exchange({"type": "put_file", "transcript": self.generation,
                               "owner_generation": self.owner_generation, "file": files.packet(record)},
                              timeout=8, body=data)
        if reply.get("accepted") is not True or not isinstance(reply.get("path"), str):
            raise ValueError("The file was not kept")
        return reply["path"]

    def send(self, message, generation, message_id=None, *, batch=None):
        # The page, this server and the gate agree on the text: the gate does the same before its own check.
        message = typed_text(message)
        validate_message(message, multiline=self.multiline, pictures=batch is not None)
        if not self.input_socket:
            raise ValueError("This session accepts input in the terminal")
        self.adopt()
        if not self.owner_current():
            raise MessageError(ENDED)
        if self.receipt and not self.registered_input:
            raise ValueError("Wait for the receipt of the previous message.")
        try:
            info = self.path.stat(follow_symlinks=False)
        except FileNotFoundError:
            # The first message of a conversation makes its file. Only a snapshot that showed the empty
            # conversation sets NEW, so for every other state the comparison below refuses.
            info = None
        current = NEW if info is None else f"{info.st_dev}:{info.st_ino}"
        if (not self.view or generation != self.view or self.generation != current
                or (info is not None and not stat.S_ISREG(info.st_mode))):
            raise ValueError("The transcript changed. Wait for the live view to refresh.")
        if batch:
            submission, records = batch
            headers, body = media.packet(records)
            try:
                reply = self.exchange({"type": "send_pictures", "transcript": self.generation, "text": message,
                                      "owner_generation": self.owner_generation, "submission": submission,
                                      "pictures": headers}, timeout=9, body=body)
                if (self.provider == "claude" and reply.get("state") == "unsent"
                        and reply.get("reason") in ("question", "plan")):
                    return {**reply, "reason": "picture_later"}
                return reply
            except GateUnreachable:
                return {"state": "unsent"}
            except (OSError, RuntimeError, ValueError):
                return {"state": "unsure"}
        sent_at = time.time()
        try:
            result = self.exchange({"type": "send", "transcript": self.generation, "text": message,
                                    "owner_generation": self.owner_generation}, timeout=3.5)
        except GateUnreachable as exc:
            # Nothing left, so there is no receipt to wait for.
            raise RuntimeError("Terminal unavailable") from exc
        except (OSError, RuntimeError, ValueError):
            result = {"reason": "unconfirmed"}
        if result.get("accepted") is True:
            self.finish_receipt("confirmed")
        elif result.get("reason") == "unconfirmed":
            self.receipt = Receipt(message, self.generation, info.st_size if info is not None else 0, sent_at)
            self.delivery = "pending"
            self.late = None
            self.warn_until = None
        elif result.get("reason") == "ended":
            # The page shows the words of a MessageError and puts the text back into the field.
            raise MessageError(ENDED)
        elif result.get("reason") == "attached":
            raise MessageError(PICTURE_LEFT)
        elif self.provider == "claude" and result.get("reason") in ("question", "plan"):
            raise MessageError(CLAUDE_MENU_STATUS[result["reason"]])
        elif result.get("reason") == "draft":
            raise MessageError("The terminal has a draft.")
        else:
            raise ValueError("The operator input gate did not accept the message")
        if message_id:
            if all(sent.over for sent in self.followed):
                self.follow_from = info.st_size if info is not None else 0
            self.followed = [*self.followed[1 - MAX_FOLLOWED:], SentMessage(message_id, message, sent_at,
                                                                               queued=result.get("queued") is True)]
        return self.delivery

    def control(self, action, token, generation, message=None):
        """Stop the turn that the last snapshot offered: one request to the gate, never a second one.

        It returns when the gate pressed the key. Every refusal is a `MessageError` whose sentence the page shows
        as it is. An answer that did not come is a `RuntimeError`; the stream then shows what happened.
        """
        self.adopt()
        if action in BOX_VERBS:
            return self.box(action, token, generation, message)
        offer = self.stop_offer
        if (action != "stop" or message is not None or not self.input_socket or not self.stop_shown
                or offer is None or not self.owner_current()):
            raise ValueError("Use the terminal controls")
        turn, owner, current = offer
        ending = current.startswith("?")
        if ending:
            current = "!" + current[1:]
        if (not isinstance(token, str) or not secrets.compare_digest(token.encode(), current.encode())
                or not self.view or generation != self.view or owner != self.owner_generation
                or not self.generation):
            raise ValueError("The turn changed. Wait for the live view to refresh.")
        try:
            result = self.exchange({"type": "stop", "transcript": self.generation, "turn": turn,
                                    "owner_generation": owner, **({"mode": "end_session"} if ending else {})},
                                   timeout=STOP_SECONDS)
        except GateUnreachable as exc:
            raise RuntimeError("Terminal unavailable") from exc
        except (OSError, RuntimeError, ValueError) as exc:
            # The key may have left. The offer ends here, so this press cannot go out again.
            self.stop_shown = False
            raise RuntimeError("Could not stop: no answer") from exc
        if result.get("accepted") is True and result.get("result") == ("exited" if ending else "pressed"):
            self.stop_shown = False
            if result.get("text_left") is True:
                raise MessageError(STOP_TEXT_LEFT)
            return
        reason = result.get("reason")
        if reason in ("unconfirmed", "again", "ended"):
            self.stop_shown = False
        if ending and reason == "unconfirmed":
            raise MessageError("Could not confirm that the Gemini session ended.")
        raise MessageError(STOP_REFUSALS.get(reason if isinstance(reason, str) else None,
                                             "Could not stop: the terminal did not accept it."))

    def box(self, action, token, generation, message=None):
        """One request to the gate about what stands in the box of the agent, and its answer as the gate gave it.

        `token` is the page's own value for a look, and the fingerprint of that look for a clear or a restore: the
        gate compares it, under its input lock and in the tmux command that presses the key. The view must be the
        one that the page shows, as for a send. A refusal here is a `ValueError` and asks the gate nothing. An answer
        that did not come raises what `exchange` raises: the key of a clear may have left then."""
        if (message is not None or not self.input_socket or not self.owner_current() or not self.view
                or generation != self.view or not self.generation):
            raise ValueError("The box changed. Wait for the live view to refresh.")
        return self.exchange({"type": action, "transcript": self.generation, "mark": token,
                              "owner_generation": self.owner_generation}, timeout=BOX_SECONDS)

    def exchange(self, request, *, timeout, body=None):
        request_id = secrets.token_hex(16)
        request = {**request, "id": request_id}
        deadline = time.monotonic() + timeout
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(timeout)
            # Every GateUnreachable is raised before sendall; the with block closes the socket on the way out.
            try:
                channel.connect(self.input_socket)
                owner = peer_uid(channel)
            except OSError as exc:
                raise GateUnreachable("The operator input gate is not reachable") from exc
            if owner != self.input_uid:
                raise GateUnreachable("The input gate belongs to a different user")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("The operator input gate did not reply")
            channel.settimeout(remaining)
            channel.sendall(json.dumps(request).encode() + b"\n")
            if body is not None:
                channel.sendall(body)
                channel.shutdown(socket.SHUT_WR)
            if request["type"] == "picture":
                return media.read_reply(channel, request_id)
            limit = {"permission_list": MAX_PERMISSION_LIST, "put_file": MAX_FILE_REPLY,
                     "box_look": MAX_BOX_REPLY}.get(request["type"], MAX_GATE_REPLY)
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
            if limit == MAX_PERMISSION_LIST and len(receipt) >= limit and not receipt.endswith(b"\n"):
                raise RuntimeError("The list of permission requests is larger than 72 KiB")
            result = json.loads(receipt) if receipt.endswith(b"\n") else None
        if not isinstance(result, dict) or result.get("id") != request_id:
            raise RuntimeError("The operator input gate did not return a matching receipt")
        return result
