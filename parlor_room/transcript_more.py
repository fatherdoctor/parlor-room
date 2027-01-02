"""Bounded transcript scanning, receipt and queue tracking, history paging, and permission cards."""

import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import NamedTuple

from .masking import mask_text
from .messages import MessageError
from .permission_cards import (
    GEMINI_PERMISSION_CHOICES, MAX_SHORT, PERMISSION_CHOICES, PERMISSION_TOOLS, PERMISSION_WORDS, QUESTION_WORDS,
    permission_card as tool_card,
)
from .questions import QUESTION_CHOICES, _check_answer, entry_problem
from .snapshot import DecisionRefused
from .transcript_file import HISTORY_SECONDS, event_id, open_transcript
from .transcript_parts import (
    COMPACTED, MAX_LOOSE, PICTURE_NOTICE, DisplayRow, PicturePrompt, TranscriptFormat, _at, claude_context,
    claude_hidden, codex_call, codex_context, codex_ids, codex_item, codex_message, codex_seconds,
    gemini_message_id, matches_receipt, picture_record, proofs, recorded_time, settle_copy,
)


MAX_TAIL = 256 * 1024
MAX_HISTORY_SCAN = 4 * MAX_TAIL
# Claude records a picture as base64 text. The reader takes that text out, so it counts for nothing above. These two
# bound the reading itself: one record with its pictures, and all picture text of one snapshot or page.
MAX_RECORD = 12 * 1024 * 1024
MAX_PICTURE_SCAN = 48 * 1024 * 1024
# The text of finished blocks that an adapter keeps in memory between two snapshots.
MAX_HELD = 2 * MAX_HISTORY_SCAN
# The last bytes of a transcript, compared at the next read: did it only grow?
MARK = 256
# A run is looked at from its start only, so a long text costs one pass.
PICTURE_TEXT = re.compile(rb"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]{16384,}")
TURN_DURATION = object()
# The lines about answered requests, which every snapshot carries: how many, how much text, how long the list is still
# asked about one whose answer is unsure, and how long the line of one is.
MAX_ANSWERED_LINES = 20
MAX_ANSWERED_TEXT = 64_000
UNSURE_SECONDS = 60
MAX_EVENTS = 80
# A view with fewer messages than this reads further back, one bounded pass at each look.
MIN_MESSAGES = 5
CODEX_VERSION = re.compile(r"\d+\.\d+\.\d+(?:[-+.][\w.+-]*)?")
# In the place of a parsed record: it has not the form of a Codex rollout that this reader knows.
UNSUPPORTED = object()


class Unsupported(NamedTuple):
    """What `history` gives in the place of `(events, earlier)` for a file that is not a Codex rollout of a known
    form. For the same file and thread it holds the last view that was verified; for a page it is empty."""
    events: list
    earlier: int | str | None


@dataclass
class Receipt:
    message: str
    generation: str
    offset: int
    sent_at: float
    idle_since: float | None = None
    last_idle_sample: float | None = None
    skipping: bool = False

    def find(self, source, provider):
        max_tail = _at("MAX_TAIL", MAX_TAIL)
        match = _at("matches_receipt", matches_receipt)
        source.seek(self.offset)
        budget = max_tail
        while budget > 0:
            # Allow MAX_TAIL bytes of JSON plus the newline, as the history reader does.
            line = source.readline(max_tail + 1)
            if not line:
                break
            complete = line.endswith(b"\n")
            if not complete and len(line) <= max_tail:
                break
            self.offset += len(line)
            budget -= len(line)
            if self.skipping or not complete:
                self.skipping = not complete
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if match(row, provider, self.message, self.sent_at):
                return True
        return False


@dataclass
class SentMessage:
    """A message that the session took, until the transcript shows it as a prompt.

    Claude Code confirms a message when it only waits in the queue. The person can still take it out there, and the session
    can end with it inside. Then nobody has read it, and the page has to say so.
    """
    message_id: str
    message: str
    sent_at: float
    # What the gate saw at the send: an enqueue (the text waits in the queue of the provider), not a prompt.
    queued: bool = False
    # Out of the queue and no prompt.
    taken_back: bool = False
    # The key of the entry that shows it (`history` builds the ID of an event on it).
    entry: str | None = None
    # It went to another conversation of the same agent, before `/clear`: no row of the new file is about it.
    over: bool = False

    def replaced_by(self, younger):
        """True when the person sent the text again after it was taken back. The new rows are about the younger message."""
        return self.taken_back and any(sent.message == self.message for sent in younger)

    def see(self, row, provider, entry, others):
        """One row of the transcript, and the ID that the page has for it. `others` are all the messages that this
        page follows, this one among them: one entry proves one send, so an entry that one of them holds is no proof
        for this one, also when Claude Code writes the same entry twice."""
        if self.entry is not None or self.over:
            return
        match = _at("matches_receipt", matches_receipt)
        if provider == "claude" and row.get("type") == "queue-operation":
            from .claude_terminal_parts import follow_queue_operation

            follow_queue_operation(self, row, match)
        elif match(row, provider, self.message, self.sent_at):
            if entry not in {other.entry for other in others}:
                self.entry, self.taken_back = entry, False


@dataclass
class HistoryScan:
    remaining: int
    pictures: int = MAX_PICTURE_SCAN
    earlier: int | str | None = None


def without_pictures(chunk):
    """The chunk without its long base64 runs. The first characters of a run stay: they can end a JSON escape."""
    return PICTURE_TEXT.sub(lambda run: run[0][:16] if len(set(run[0][:4096])) > 32 else run[0], chunk)


class ReadBefore:
    """What the adapter knows of one transcript from earlier reads. A snapshot is taken every few seconds while a page
    is open, and a transcript only grows, so a refresh reads and parses only what is new."""

    def __init__(self):
        self.key = None
        self.size = 0
        self.mark = b""
        self.blocks = {}  # Full blocks by their place: the bytes without picture text, and the places of the newlines.
        self.held = 0
        self.records = {}  # The records of the last snapshot by their place: what `TranscriptAdapter.parsed` gave.
        # The last view as `with_messages` made it: its rows, each with the place of its record, the parts of the file
        # that it did not read, oldest first, as `(start, cursor at the end)`, and the end of what it did read.
        self.rows = self.unread = None
        self.upto = self.spent = 0  # `spent`: the bytes that this look took from the file, without picture text.
        self.places = {}  # The place of each row of the last pass, by the ID of the row.
        self.ended = False  # True when the last pass stopped at a displayable record older than the seven days.
        self.view_week = False  # True when the open view itself ended at the seven days with older records below.
        self.named = {}  # `picture_messages` of the rows that a view showed.
        # Of Codex: the thread of the verified first record, the last verified view, and by the place of a cursor the
        # rows without their other copy.
        self.head = self.view = None
        self.loose = {}

    def use(self, source, key, size, paging):
        """Forget all when this is another file, or when it did not only grow."""
        rewritten = key == self.key and (size < self.size or self.end_of(source, self.size) != self.mark)
        if rewritten and paging:
            raise ValueError("The transcript changed")
        if rewritten or key != self.key:
            self.__init__()
        self.key, self.size, self.mark = key, size, self.end_of(source, size)
        self.spent += 2 * _at("MARK", MARK)
        return rewritten

    def keep_copies(self, cursor, copies):
        """Remember the rows that a pass left without their other copy, for the page that starts at this cursor."""
        if cursor is not None:
            self.loose[cursor_place(cursor)[:2]] = [(entry, None) for entry, _ in copies]
            while len(self.loose) > MAX_LOOSE:
                del self.loose[next(iter(self.loose))]

    @staticmethod
    def end_of(source, size):
        mark = _at("MARK", MARK)
        source.seek(max(0, size - mark))
        return source.read(min(size, mark))

    def read(self, source, start, end):
        """The bytes from start to end without picture text and the offsets of the newlines, or None when the file
        got shorter."""
        kept = self.blocks.get((start, end))
        if kept is not None:
            return kept
        source.seek(start)
        chunk = source.read(end - start)
        if len(chunk) != end - start:
            return None
        short = _at("without_pictures", without_pictures)(chunk)
        self.spent += len(short)
        kept = short, [start + found.start() for found in re.finditer(rb"\n", chunk)]
        max_tail = _at("MAX_TAIL", MAX_TAIL)
        if len(chunk) == max_tail:
            max_held = _at("MAX_HELD", MAX_HELD)
            max_picture_scan = _at("MAX_PICTURE_SCAN", MAX_PICTURE_SCAN)
            self.blocks[start, end] = kept
            self.held += len(short)
            while self.held > max_held or len(self.blocks) > max_picture_scan // max_tail:
                self.held -= len(self.blocks.pop(min(self.blocks))[0])
        return kept


def complete_lines_backwards(source, end, scan, blocks=None):
    """Yield complete JSONL records, newest first, in bounded reads: the offset of each, the offset of its newline,
    and its bytes without picture text."""
    blocks = blocks or _at("ReadBefore", ReadBefore)()
    max_tail = _at("MAX_TAIL", MAX_TAIL)
    max_record = _at("MAX_RECORD", MAX_RECORD)
    suffix = b""
    stop = end
    skip_line = True  # Ignore an unfinished final record until its newline arrives.
    while end and scan.remaining > 0 and scan.pictures > 0:
        # Blocks start at fixed places, so the same block is found again after the file has grown.
        start = max((end - 1) // max_tail * max_tail, end - scan.remaining)
        block = blocks.read(source, start, end)
        if block is None:
            return  # A truncate raced the read. The next snapshot opens the file again.
        chunk, places = block
        scan.remaining -= len(chunk)
        scan.pictures -= end - start - len(chunk)
        parts = chunk.split(b"\n")
        for part, place in zip(reversed(parts[1:]), reversed(places), strict=True):
            if not skip_line and len(part) + len(suffix) <= max_tail and stop - place - 1 <= max_record:
                yield place + 1, stop, part + suffix
            stop = place
            suffix = b""
            skip_line = False
        if not skip_line:
            if len(parts[0]) + len(suffix) > max_tail or stop - start > max_record:
                suffix = b""
                skip_line = True
            else:
                suffix = parts[0] + suffix
        end = start
    if end:
        # Re-read a bounded partial record on the next page. An oversized record
        # uses a raw offset so even a file without newlines makes progress.
        scan.earlier = stop + 1 if not skip_line else f"scan:{end}"
    elif not skip_line and suffix:
        yield 0, stop, suffix


def cursor_place(cursor):
    """`(end, before, raw)` of an earlier cursor: the place where its page ends, how many rows of the record there
    are still to show (None: the page starts at a whole record), and whether the place is inside a record."""
    before = None
    if isinstance(cursor, str) and cursor.startswith("row:"):
        _, cursor, before = cursor.split(":")
        before = int(before)
        if before <= 0:
            raise ValueError("Invalid history block position")
    raw = isinstance(cursor, str) and cursor.startswith("scan:")
    return int(cursor[5:] if raw else cursor), before, raw


def codex_record(row, thread):
    """`(time, rows, session fields)` of one record of a Codex rollout. A turn mark stands in the place of the rows
    for the start or the end of a turn: `(start, when, seconds)`. UNSUPPORTED for a record without the time, the
    kind and the payload of a rollout. A kind that this reader does not know has no rows; reasoning, the context of
    the model, what a tool printed and the items of another thread are among them."""
    recorded, kind, payload = recorded_time(row.get("timestamp")), row.get("type"), row.get("payload")
    if recorded is None or not isinstance(kind, str) or not isinstance(payload, dict):
        return UNSUPPORTED
    word, rows, context = payload.get("type"), [], {}
    if kind == "turn_context":
        context = codex_context(payload)
    elif kind == "compacted":
        # Its `replacement_history` is context of the model and is not read.
        rows = [DisplayRow("notice", "system", COMPACTED, copy=(False, None, None, None, None))]
    elif kind == "event_msg" and word in ("task_started", "task_complete", "turn_aborted"):
        started, ended = codex_seconds(payload.get("started_at")), codex_seconds(payload.get("completed_at"))
        seconds = codex_seconds(payload.get("duration_ms"), 1000)
        if seconds is None and started and ended and ended >= started:
            seconds = ended - started
        start = word == "task_started"
        return recorded, (start, (started if start else ended) or recorded, seconds), {}
    elif kind == "event_msg" and word == "item_completed" and payload.get("thread_id") in (None, thread):
        rows = codex_item(payload)
        # The time of the item itself, where the event has one.
        recorded = (codex_seconds(payload.get("completed_at_ms"), 1000)
                    or codex_seconds(payload.get("started_at_ms"), 1000) or recorded)
    elif kind == "response_item" and word == "message" and payload.get("role") in ("user", "assistant"):
        rows = codex_message(payload["role"], payload.get("content"), (False, *codex_ids(payload, {})),
                             payload.get("phase"))
    elif kind == "response_item" and word in ("function_call", "custom_tool_call"):
        rows = codex_call(payload)
    return recorded, rows, context


CODEX_FORMAT = TranscriptFormat(lambda row: [], lambda row: None, "timestamp", record=codex_record)


class GateUnreachable(OSError, RuntimeError):
    """The input gate is gone, refuses, or belongs to another user, so no byte of the request left.

    It is also a RuntimeError because callers already see a gate of a different user as one.
    """


def end_queue(self):
    """The session is gone, or has another conversation: what waited in its queue is lost."""
    for sent in self.followed:
        if sent.queued and sent.entry is None:
            sent.taken_back = True


def follow_sent(self, source, info):
    """Look at the new rows of the transcript for the messages that the page sent."""
    if all(sent.over for sent in self.followed):
        return
    if self.follow_from > info.st_size:
        self.end_queue()
        self.follow_from = info.st_size
    source.seek(self.follow_from)
    max_tail = _at("MAX_TAIL", MAX_TAIL)
    make_id = _at("event_id", event_id)
    budget = max_tail
    while budget > 0:
        start = source.tell()
        line = source.readline(max_tail + 1)
        if not line.endswith(b"\n"):
            # The end of the file, or a row that is too long to be a message: pass over it once it is whole.
            if len(line) > max_tail:
                while line and not line.endswith(b"\n"):
                    line = source.readline(max_tail + 1)
                if line:
                    self.follow_from = source.tell()
            return
        self.follow_from = source.tell()
        budget -= len(line)
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            step = self.format.step(row, start)
            # One entry shows one message: of two with the same text, the older one that is not taken back;
            # `see` keeps the other from taking the same entry a second time.
            for index, sent in enumerate(self.followed):
                if sent.replaced_by(self.followed[index + 1:]):
                    continue
                before = sent.entry, sent.queued, sent.taken_back
                sent.see(row, self.provider, make_id(info, step), self.followed)
                if before != (sent.entry, sent.queued, sent.taken_back) and row.get("operation") != "popAll":
                    break


def followed_words(self):
    """What the page needs: which of its messages were taken back, and which entry shows which message."""
    words = {"taken_back": [sent.message_id for sent in self.followed if sent.taken_back],
             "sent_as": {sent.entry: sent.message_id for sent in self.followed if sent.entry is not None}}
    return {key: value for key, value in words.items() if value}


def menu_status(gate, pending, status, can_send, stop):
    if gate and gate.get("menu") == "unknown":
        # Session.read retains controls only for writable views. The gate refuses paste.
        return "Gemini waits for an answer that Parlor does not know", bool(stop)
    if pending and gate and gate.get("question"):
        return "A question is open in the terminal.", can_send
    return status, can_send


def permission_card(entry, provider="claude"):
    if provider != "gemini" or not isinstance(entry, dict) or entry.get("kind") != "question":
        return tool_card(entry, provider)
    context = entry.get("context")
    if (set(entry) != {"id", "context", "kind", "fields", "choices"}
            or not isinstance(entry["id"], str) or not re.fullmatch("[0-9a-f]{32}", entry["id"])
            or not isinstance(context, dict) or set(context) != {"Tool", "Question"}
            or context["Tool"] != "agy Question" or entry["choices"] != QUESTION_CHOICES):
        return None
    prompt = context["Question"]
    card = {k: v for k, v in entry.items() if k != "context"}
    card.update(summary="Gemini has a question.", parts=[{"name": "Question", "text": prompt}])
    if (entry_problem(card) or len(card["fields"]) != 1 or not isinstance(prompt, str)
            or not prompt.strip() or not prompt.isprintable() or mask_text(prompt) != prompt):
        return None
    field = card["fields"][0]
    options = field.get("options", [])
    if (field != {"name": "choice", "label": "Choice", "required": True, "type": "choice", "options": options}
            or not 1 <= len(options) <= 8 or any(option != {"label": mask_text(option["label"]), "value": str(i)}
                                                for i, option in enumerate(options, 1))):
        return None
    return card, prompt if len(prompt) <= MAX_SHORT else prompt[:MAX_SHORT - 1] + "…"


def permission_requests(self, gate):
    """The pending cards of this snapshot. `gate` is the status of the send gate, or None when it gave none. With no
    list there are no cards, and what is known of the shown requests stays for the next look."""
    if gate is None or not self.supports_approvals or not self.registered_input:
        return []
    now = time.time()
    unsure_seconds = _at("UNSURE_SECONDS", UNSURE_SECONDS)
    # A request that was shown can have ended after the owner or the producer went, so the list is asked then too.
    if (gate.get("permissions") is not True and not self.asked
            and not any(line["word"] == "unsure" and now - line["at"] < unsure_seconds
                        for line, _ in self.answered.values())):
        return []
    try:
        reply = self.exchange({"type": "permission_list"}, timeout=0.7)
    except (OSError, RuntimeError, ValueError, RecursionError):
        return []
    entries, closed, seconds = (reply.get(key) for key in ("permissions", "closed", "closed_at"))
    if (reply.get("accepted") is not True or reply.get("owner_generation") != self.owner_generation
            or not isinstance(entries, list) or not isinstance(closed, dict)):
        return []
    parse_card = _at("permission_card", permission_card)
    for entry in entries:
        parsed = parse_card(entry, self.provider)
        if parsed is not None:
            card, short = parsed
            if self.provider == "gemini" and card["id"] in self.answered:
                continue
            self.offered[card["id"]] = self.asked[card["id"]] = card, short
    for identifier in [identifier for identifier in self.asked if identifier not in self.offered]:
        card, short = self.asked.pop(identifier)
        word = "terminal" if self.provider == "gemini" and closed.get(identifier) == "gone" else "expired"
        if word == "terminal" or closed.get(identifier) == "expired":
            # The line stands at the end of the request. An older helper gives no second: then the time of this read.
            at = seconds.get(identifier) if isinstance(seconds, dict) else None
            self.keep_answer(card, short, word, at=at if type(at) is int and 0 < at <= time.time() else None)
    for identifier, (line, confirmed_word) in list(self.answered.items()):
        if line["word"] == "unsure" and closed.get(identifier) == "applied":
            line["word"] = confirmed_word
        elif line["word"] == "unsure" and closed.get(identifier) == "gone":
            if self.provider == "gemini":
                line["word"] = "terminal"
                line.pop("by", None)
            else:
                del self.answered[identifier]  # The terminal was first.
    return [card for card, _ in self.offered.values()]


def keep_answer(self, card, short, word, confirmed_word=None, at=None, *, by=None, values=None):
    line = {"id": card["id"], "word": word, "summary": card["summary"], "short": short, "parts": card["parts"],
            "at": int(time.time() if at is None else at)}
    if card.get("cut"):
        line["cut"] = True
    if by is not None and (self.provider == "gemini" or "kind" in card):
        line["by"] = by
    if values:
        mask = _at("mask_text", mask_text)
        line["parts"] = line["parts"] + [
            {"name": mask(field["label"]), "text": mask(
                value["other"] if isinstance(value, dict) else
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))}
            for field in card["fields"] if (value := values.get(field["name"])) is not None
        ]
    self.answered[card["id"]] = line, confirmed_word
    max_lines = _at("MAX_ANSWERED_LINES", MAX_ANSWERED_LINES)
    max_text = _at("MAX_ANSWERED_TEXT", MAX_ANSWERED_TEXT)
    while (len(self.answered) > max_lines
           or sum(len(part["text"]) for kept, _ in self.answered.values()
                  for part in kept["parts"]) > max_text):
        del self.answered[next(iter(self.answered))]


def parsed(self, line, offset, info=None):
    """The time, step, display rows, session fields and picture receipt fields of one record; for the record of a turn's
    length the mark TURN_DURATION and the seconds in place of step and rows; None for a line that is no record. Of
    Codex the place of the record is its step, a turn mark stands for the seconds, and a record of an unknown form
    is UNSUPPORTED."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict):
        return None
    if self.format.record:
        found = self.format.record(row, self.before.head)
        if found is UNSUPPORTED:
            return found
        recorded, rows, context = found
        return recorded, TURN_DURATION if isinstance(rows, tuple) else offset, rows, context, None
    recorded = _at("recorded_time", recorded_time)(row.get(self.format.timestamp_key))
    context = _at("claude_context", claude_context)(row) if self.provider == "claude" else {}
    if (self.provider == "claude" and row.get("type") == "system"
            and row.get("subtype") == "turn_duration" and not claude_hidden(row)):
        milliseconds = row.get("durationMs")
        known = type(milliseconds) in (int, float) and 0 <= milliseconds <= 2**53 - 1
        return recorded, TURN_DURATION, milliseconds / 1000 if known else None, context, None
    proof = _at("picture_record", picture_record)(row) if self.provider == "claude" else None
    if (self.provider == "gemini" and info is not None and row.get("media")
            and (message := _at("gemini_message_id", gemini_message_id)(self.path, row, info))):
        # It names the message and proves nothing: only the gate can compare the copies.
        proof = PicturePrompt(None, None, message, "", 0, None)
    mask = _at("mask_text", mask_text)
    rows = [item._replace(text=mask(item.text)) if item.kind in ("tool", "notice") else item
            for item in self.format.display(row)]
    return recorded, self.format.step(row, offset), rows, context, proof


def history(self, source, info, end, *, paging=False, before=None):
    """The rows before `end`, oldest first, and the cursor of the page before them. `Unsupported` stands in their
    place for a file that is not a Codex rollout of a known form. A view, which is no page, also holds the older
    messages that `with_messages` keeps or reads for it."""
    known = self.before
    known.spent = 0
    if known.use(source, (info.st_dev, info.st_ino), info.st_size, paging):
        self.view = secrets.token_hex(16)
        self.context = {}
    self.picture_messages, self.picture_evidence = {}, {}
    found = self.scan_back(source, info, end, paging, before)
    if not paging and not isinstance(found, Unsupported):
        events, earlier = self.with_messages(source, info, *found)
        known.view = events, earlier
        known.view_week = False if earlier is not None else (known.ended or known.view_week)
        # The session adds fields to snapshot rows. Keep the cached rows private.
        return [event.copy() for event in events], earlier
    return found


def scan_back(self, source, info, end, paging, before, wanted=0):
    """One bounded pass over the records before `end`, newest first. With `wanted`, the pass ends at that many
    messages. All passes of one look share MAX_HISTORY_SCAN."""
    cutoff = time.time() - 2 * 60 * 60
    week = time.time() - _at("HISTORY_SECONDS", HISTORY_SECONDS)
    max_events = _at("MAX_EVENTS", MAX_EVENTS)
    make_id = _at("event_id", event_id)
    make_proofs = _at("proofs", proofs)
    newest_first = []
    records = []
    seen = set()
    met = set()  # The session fields that a newer row of this read has settled.
    earlier = None
    duration = None
    known = self.before
    scan = _at("HistoryScan", HistoryScan)(
        _at("MAX_HISTORY_SCAN", MAX_HISTORY_SCAN) - int(paging) - known.spent
    )
    # `ended`: this pass met a record older than the seven days, so its page is the last one and not the start.
    known.places, known.ended = {}, False
    if self.format.record and not known.head:
        known.head = self.codex_head(source, info.st_size, scan)
        if not known.head:
            # None: the first record has no line end yet. False: it is no `session_meta` of a known form.
            return ([], None) if known.head is None else Unsupported([], None)
    # Codex: the rows of this turn that wait for their other copy, and the end of a turn whose length is not known
    # yet, with the event that gets it at the start of the turn.
    copies = list(known.loose.get((end, before), ())) if paging else []
    ended = timed = None
    parsed_before = known.records
    if not paging:
        known.records = {}
    for offset, stop, line in _at("complete_lines_backwards", complete_lines_backwards)(source, end, scan, known):
        place = offset, stop
        record = parsed_before[place] if place in parsed_before else self.parsed(line, offset, info)
        if record is UNSUPPORTED:
            if not paging:
                known.records = parsed_before
            events, earlier = known.view if not paging and known.view else ([], None)
            return Unsupported([event.copy() for event in events], earlier)
        if not paging:
            known.records[place] = record
        if record is None:
            continue
        recorded, step, entries, context, proof = record
        if proof:
            records.append(proof)
        if not paging:
            for key, value in context.items():
                if key in met:
                    continue
                met.add(key)
                if value is None:
                    self.context.pop(key, None)
                else:
                    self.context[key] = value
        if step is TURN_DURATION:
            if not isinstance(entries, tuple):
                duration = entries
            elif entries[0]:
                # The start of a Codex turn: its end gave no length, so the two times do.
                if timed is not None and timed[1] >= entries[1]:
                    timed[0]["duration_seconds"] = timed[1] - entries[1]
                ended = timed = None
            else:
                # The end of a Codex turn. A copy of an older turn is never the other copy of a row after it.
                del copies[:]
                duration, timed = entries[2], None
                ended = entries[1] if duration is None else None
            continue
        if paging and recorded is None:
            continue
        display = [
            (index, entry)
            for index, entry in enumerate(entries)
            if entry.text and (step, index) not in seen
            and (before is None or stop + 1 != end or index < before)
        ]
        if not display:
            continue
        if paging and recorded < week:
            known.ended = True
            break
        if len(newest_first) >= max_events:
            if recorded is None:
                continue
            if paging or recorded < cutoff:
                if recorded >= week:
                    earlier = stop + 1
                else:
                    known.ended = True
                break
        for index, entry in reversed(display):
            if len(newest_first) >= max_events and (paging or (recorded is not None and recorded < cutoff)):
                cursor = f"row:{stop + 1}:{index + 1}"
                self.picture_evidence.update(make_proofs(records[::-1]))
                newest_first.reverse()
                known.keep_copies(cursor, copies)
                if recorded is not None and recorded >= week:
                    return newest_first, cursor
                known.ended = recorded is not None
                return newest_first, None
            seen.add((step, index))
            event = {"id": make_id(info, step, index), "kind": entry.kind,
                     "role": entry.role, "text": entry.text}
            known.places[event["id"]] = offset
            if isinstance(proof, PicturePrompt) and (entry.role == "user" or entry.text == PICTURE_NOTICE):
                self.picture_messages[event["id"]] = proof.message
            for key in ("summary", "direction", "call_id", "failed", "tool_result", "changes", "diff_unavailable",
                        "turn_boundary", "mid_turn", "phase"):
                if value := getattr(entry, key):
                    event[key] = value
            if recorded is not None and recorded >= 1:
                event["timestamp"] = int(recorded)
            if entry.copy is not None and not settle_copy(copies, entry, event):
                continue
            # The length of a turn belongs to its last message. A commentary of Codex is not that one.
            if entry.kind == "message" and entry.phase != "commentary":
                if entry.role == "assistant" and duration is not None:
                    event["duration_seconds"] = duration
                elif entry.role == "assistant" and ended is not None:
                    timed = event, ended
                duration = ended = None
            newest_first.append(event)
            if entry.kind == "message" and (wanted := wanted - 1) == 0:
                # The page is full here: the next row gives the cursor.
                max_events = len(newest_first)
    self.picture_evidence.update(make_proofs(records[::-1]))
    newest_first.reverse()
    earlier = earlier if earlier is not None else scan.earlier
    known.keep_copies(earlier, copies)
    return newest_first, earlier


def earlier_page(self, generation, end):
    end, before, raw_position = cursor_place(end)
    self.adopt()
    if not self.owner_current() or not self.view or generation != self.view:
        raise ValueError("The conversation changed")
    source, info = _at("open_transcript", open_transcript)(self.path, self.owner_uid)
    with source:
        if f"{info.st_dev}:{info.st_ino}" != self.generation or not 0 < end <= info.st_size:
            raise ValueError("The transcript changed")
        source.seek(end - 1)
        if source.read(1) != b"\n" and not raw_position:
            raise ValueError("Invalid history position")
        found = self.history(source, info, end, paging=True, before=before)
    if not self.owner_current():
        raise ValueError("The conversation changed")
    # Only of Codex: the page is of a file that is no rollout of a known form, and has no rows.
    unsupported = {"unsupported": True} if isinstance(found, Unsupported) else {}
    # `week`: the page ends at the seven days, and older messages are not shown.
    return {"events": found[0], "earlier": found[1], "week": self.before.ended, **unsupported}


def reopened(self, approval_id):
    """The pair of one request that this adapter holds no memory of, taken from the gate itself and put back into
    `offered` and `asked`: after a restart of the server both are empty while the page still holds its card. None when
    the gate holds no such request. A gate that gives no list says nothing about the request, so that is a
    RuntimeError and never the word that it closed."""
    try:
        reply = self.exchange({"type": "permission_list"}, timeout=2)
    except (OSError, RuntimeError, ValueError, RecursionError) as exc:
        raise RuntimeError("Terminal unavailable") from exc  # No answer left.
    if isinstance(entries := reply.get("permissions"), list) and (given := reply.get("owner_generation")):
        # The gate names the generation of its owner; a server that has just started has no status of its own yet.
        self.owner_generation = self.owner_generation or given
        for entry in entries:
            parsed = _at("permission_card", permission_card)(entry, self.provider)
            if parsed is not None and parsed[0]["id"] == approval_id:
                self.offered[approval_id] = self.asked[approval_id] = parsed
                return parsed


def decide(self, approval_id, decision, values=None, *, by=None):
    """Answer a request that the last snapshot showed, or one that the gate holds open with that ID: a single
    `permission_answer`, never a second one. It returns when the provider confirmed the choice. `DecisionRefused` says
    why it did not, or that nobody knows."""
    self.adopt()
    if approval_id not in self.offered:
        kept = self.answered.get(approval_id)
        if self.provider == "gemini" and kept is not None and kept[1] is not None:
            raise DecisionRefused("unsure")
        # This memory cannot say that a request it never showed and never answered has closed: after a restart of the
        # server it is empty while the gate still holds the request, so the gate has the last word.
        if approval_id in self.asked or approval_id in self.answered or reopened(self, approval_id) is None:
            raise DecisionRefused("closed")
    card, short = self.offered[approval_id]
    if decision not in [choice["id"] for choice in card["choices"]]:
        raise ValueError("This choice was not offered")
    if decision == "answer":
        _check_answer(card, values)
    elif values is not None:
        raise MessageError("Values belong to a question answer.")
    confirmed_word = (QUESTION_WORDS if "kind" in card else PERMISSION_WORDS)[decision]
    del self.offered[approval_id]
    # Capture the author and time with this reservation before the gate can act.
    # A confirmation can come after the next reply, and the line belongs before that reply.
    attempt = {"at": time.time(), "by": by, "values": values}
    request = {"type": "permission_answer", "permission": approval_id, "choice": decision,
               "owner_generation": self.owner_generation, **({"values": values} if values is not None else {})}
    try:
        reply = self.exchange(request, timeout=3.5)
    except GateUnreachable as exc:
        raise RuntimeError("Terminal unavailable") from exc  # Nothing left.
    except (OSError, RuntimeError, ValueError, RecursionError):
        reply = {}
    word = reply.get("result")
    if word == "applied" and reply.get("accepted") is True:
        del self.asked[approval_id]
        self.keep_answer(card, short, confirmed_word, confirmed_word, **attempt)
    elif word == "invalid":
        self.offered[approval_id] = card, short
        raise MessageError("The values do not fit the question.")
    elif word in ("gone", "unavailable", "stale"):
        if self.provider == "gemini" and word == "gone":
            del self.asked[approval_id]
            self.keep_answer(card, short, "terminal", confirmed_word, attempt["at"])
        raise DecisionRefused("closed")
    elif word == "off":
        raise DecisionRefused("disabled")
    elif (self.provider == "gemini" and reply.get("accepted") is False
          and (word == "refused" or word is None and reply.get("reason") == "unavailable")):
        raise DecisionRefused("closed")
    else:
        del self.asked[approval_id]
        self.keep_answer(card, short, "unsure", confirmed_word, **attempt)
        raise DecisionRefused("unsure")
