"""Bounded transcript scanning, receipt and queue tracking, history paging, and permission cards."""

import json
import re
import sys
import time
from dataclasses import dataclass

from .masking import mask_text
from .snapshot import DecisionRefused
from .transcript_file import HISTORY_SECONDS, event_id, open_transcript
from .transcript_parts import (
    PICTURE_NOTICE, PicturePrompt, claude_context, claude_hidden, claude_typed, gemini_message_id,
    line_feeds, matches_receipt, picture_record, proofs, recorded_time, same_text,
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
# The permission requests that the page can show, by tool: the sentence of the card and the name of its main part.
PERMISSION_TOOLS = {
    "Bash": ("Claude wants to run a command", "Command"),
    "Write": ("Claude wants to write a file", "File"),
    "Edit": ("Claude wants to change a file", "File"),
    "WebFetch": ("Claude wants to read a web page", "Address"),
    "WebSearch": ("Claude wants to search the web", "Search for"),
    "agy Command": ("Gemini wants to run a command", "Command"),
    "agy Create file": ("Gemini wants to create a file", "File"),
    "agy Pending edit": ("Gemini wants to change a file", "File"),
    "agy File access": ("Gemini wants to access a file", "File"),
}
PERMISSION_CHOICES = [{"id": "allow", "label": "Allow once"}, {"id": "deny", "label": "Deny"}]
GEMINI_PERMISSION_CHOICES = [PERMISSION_CHOICES[0], {**PERMISSION_CHOICES[1],
                                                     "scope": "Gemini stops what it was doing."}]
PERMISSION_WORDS = {"allow": "allowed", "deny": "denied"}
# The lines about answered requests, which every snapshot carries: how many, how much text, how long the list is still
# asked about one whose answer is unsure, and how long the line of one is.
MAX_ANSWERED_LINES = 20
MAX_ANSWERED_TEXT = 64_000
UNSURE_SECONDS = 60
MAX_SHORT = 120
MAX_EVENTS = 80
MIN_MESSAGES = 5


def _at(name, default):
    """Look up `name` on `parlor_room.transcript` so patches there take effect."""
    module = sys.modules.get(f"{__package__}.transcript")
    return getattr(module, name, default) if module is not None else default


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

    def is_part_of(self, content, provider):
        """True when the message is the text, or whole lines of it."""
        texts = {self.message, claude_typed(self.message)} if provider == "claude" else {self.message}
        if not isinstance(content, str):
            return False
        return any(f"\n{text}\n" in f"\n{line_feeds(content)}\n" for text in texts)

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
            operation, content = row.get("operation"), row.get("content")
            if operation == "popAll":
                # The whole queue went back into the box: a row for each message, one row for all of them, or no text.
                if self.queued and (content is None or self.is_part_of(claude_typed(content), provider)):
                    self.taken_back = True
            elif not same_text(content, self.message, provider):
                return
            elif operation == "enqueue" and match(row, provider, self.message, self.sent_at):
                self.queued, self.taken_back = True, False
            elif self.queued and operation == "remove" and row.get("reason") != "absorbed_mid_turn":
                self.taken_back = True
        elif match(row, provider, self.message, self.sent_at):
            if entry not in {other.entry for other in others}:
                self.entry, self.taken_back = entry, False


@dataclass
class HistoryScan:
    remaining: int
    pictures: int = MAX_PICTURE_SCAN
    earlier: int | str | None = None


@dataclass
class HistoryView:
    end: int
    events: list
    earlier: int | str | None
    places: dict
    pictures: dict
    evidence: dict


def cursor_place(cursor):
    """The byte position, block limit, and whether the position is inside a record."""
    before = None
    if isinstance(cursor, str) and cursor.startswith("row:"):
        _, cursor, before = cursor.split(":")
        before = int(before)
        if before <= 0:
            raise ValueError("Invalid history block position")
    raw = isinstance(cursor, str) and cursor.startswith("scan:")
    return int(cursor[5:] if raw else cursor), before, raw


def cursor_order(cursor):
    if cursor is None:
        return 0, 0
    end, before, _ = cursor_place(cursor)
    return end, before if before is not None else float("inf")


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
        self.tail = self.view = None
        self.records = {}  # The records of the last snapshot by their place: what `TranscriptAdapter.parsed` gave.

    def use(self, source, key, size):
        """Forget all when this is another file, or when it did not only grow."""
        reset = key != self.key or size < self.size or self.end_of(source, self.size) != self.mark
        if reset:
            self.blocks, self.held, self.records = {}, 0, {}
            self.tail = self.view = None
        self.key, self.size, self.mark = key, size, self.end_of(source, size)
        return reset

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


def permission_card(entry, provider="claude"):
    """`(pending entry, short line)` for one entry of `permission_list`, or None. An entry is taken as a whole or not at
    all: a card with a part or a choice less would be another question."""
    if not isinstance(entry, dict) or set(entry) - {"cut"} != {"id", "context", "choices"}:
        return None
    identifier, context, cut = entry["id"], entry["context"], entry.get("cut", False)
    if (not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier)
            or "cut" in entry and cut is not True or not isinstance(context, dict) or next(iter(context), None) != "Tool"
            or not all(isinstance(value, str) for value in context.values())
            or context["Tool"] not in PERMISSION_TOOLS):
        return None
    summary, main = PERMISSION_TOOLS[context["Tool"]]
    # What is not all there can only be denied.
    gemini = provider == "gemini"
    if gemini != context["Tool"].startswith("agy ") or gemini and cut:
        return None
    choices = GEMINI_PERMISSION_CHOICES if gemini else PERMISSION_CHOICES[1:] if cut else PERMISSION_CHOICES
    whole = context.get(main, "").strip()
    if entry["choices"] != choices or not whole:
        return None
    max_short = _at("MAX_SHORT", MAX_SHORT)
    short = whole.splitlines()[0].rstrip()
    if short != whole or len(short) > max_short:
        short = short[:max_short - 1] + "\u2026"
    card = {"id": identifier, "summary": summary, "choices": [dict(choice) for choice in choices],
            "parts": [{"name": name, "text": value} for name, value in context.items() if name != "Tool"]}
    if cut:
        card["cut"] = True
    return card, short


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
    entries, closed = reply.get("permissions"), reply.get("closed")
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
        if closed.get(identifier) == "expired":
            self.keep_answer(card, short, "expired")
        elif self.provider == "gemini" and closed.get(identifier) == "gone":
            self.keep_answer(card, short, "terminal")
    for identifier, (line, choice) in list(self.answered.items()):
        if line["word"] == "unsure" and closed.get(identifier) == "applied":
            line["word"] = PERMISSION_WORDS[choice]
        elif line["word"] == "unsure" and closed.get(identifier) == "gone":
            if self.provider == "gemini":
                line["word"] = "terminal"
                line.pop("by", None)
            else:
                del self.answered[identifier]  # The terminal was first.
    return [card for card, _ in self.offered.values()]


def keep_answer(self, card, short, word, choice=None, at=None, *, by=None):
    line = {"id": card["id"], "word": word, "summary": card["summary"], "short": short, "parts": card["parts"],
            "at": int(time.time() if at is None else at)}
    if card.get("cut"):
        line["cut"] = True
    if by is not None:
        line["by"] = by
    self.answered[card["id"]] = line, choice
    max_lines = _at("MAX_ANSWERED_LINES", MAX_ANSWERED_LINES)
    max_text = _at("MAX_ANSWERED_TEXT", MAX_ANSWERED_TEXT)
    while (len(self.answered) > max_lines
           or sum(len(part["text"]) for kept, _ in self.answered.values()
                  for part in kept["parts"]) > max_text):
        del self.answered[next(iter(self.answered))]


def parsed(self, line, offset, info=None):
    """The time, step, display rows, session fields and picture receipt fields of one record; for the record of a turn's
    length the mark TURN_DURATION and the seconds in place of step and rows; None for a line that is no record."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict):
        return None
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
    known = self.before
    same_file = known.key == (info.st_dev, info.st_ino)
    if known.use(source, (info.st_dev, info.st_ino), info.st_size) and same_file:
        self.reset_history_view()
        if paging:
            raise ValueError("The transcript changed")
    scan = history_scan(paging)
    if paging:
        view = self.scan_back(source, info, end, scan, paging=True, before=before)
    else:
        view = filled_history(self, source, info, end, scan)
    self.picture_messages, self.picture_evidence = dict(view.pictures), dict(view.evidence)
    return [dict(event) for event in view.events], view.earlier


def filled_history(self, source, info, end, scan):
    known = self.before
    tail = known.tail
    # Finish crossing an unread interval before starting another tail scan.
    if tail is None or (tail.end != end and tail is known.view):
        tail = self.scan_back(source, info, end, scan)
    view = self.with_messages(source, info, tail, scan)
    known.view = view
    return view


def history_scan(paging=False):
    return _at("HistoryScan", HistoryScan)(
        _at("MAX_HISTORY_SCAN", MAX_HISTORY_SCAN) - 2 * _at("MARK", MARK) - int(paging)
    )


def scan_back(self, source, info, end, scan, *, paging=False, before=None, wanted=0):
    cutoff = time.time() - 2 * 60 * 60
    week = time.time() - _at("HISTORY_SECONDS", HISTORY_SECONDS)
    max_events = _at("MAX_EVENTS", MAX_EVENTS)
    make_id = _at("event_id", event_id)
    make_proofs = _at("proofs", proofs)
    newest_first = []
    pictures, places = {}, {}
    records = []
    seen = set()
    met = set()  # The session fields that a newer row of this read has settled.
    earlier = None
    duration = None
    known = self.before
    parsed_before = known.records
    if not paging:
        known.records = {}
    for offset, stop, line in _at("complete_lines_backwards", complete_lines_backwards)(source, end, scan, known):
        place = offset, stop
        record = parsed_before[place] if place in parsed_before else self.parsed(line, offset, info)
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
            duration = entries
            continue
        if paging:
            if recorded is None:
                continue
            if recorded < week:
                break
        display = [
            (index, entry)
            for index, entry in enumerate(entries)
            if entry.text and (step, index) not in seen
            and (before is None or stop + 1 != end or index < before)
        ]
        if not display:
            continue
        if len(newest_first) >= max_events:
            if recorded is None:
                continue
            if paging or recorded < cutoff:
                if recorded >= week:
                    earlier = stop + 1
                break
        for index, entry in reversed(display):
            if len(newest_first) >= max_events and (paging or (recorded is not None and recorded < cutoff)):
                cursor = f"row:{stop + 1}:{index + 1}"
                earlier = cursor if recorded is not None and recorded >= week else None
                return HistoryView(end, newest_first[::-1], earlier, places, pictures, make_proofs(records[::-1]))
            seen.add((step, index))
            event = {"id": make_id(info, step, index), "kind": entry.kind,
                     "role": entry.role, "text": entry.text}
            if isinstance(proof, PicturePrompt) and (entry.role == "user" or entry.text == PICTURE_NOTICE):
                pictures[event["id"]] = proof.message
            if entry.summary:
                event["summary"] = entry.summary
            if entry.direction:
                event["direction"] = entry.direction
            if entry.call_id:
                event["call_id"] = entry.call_id
            if entry.failed:
                event["failed"] = True
            if entry.tool_result:
                event["tool_result"] = True
            for key in ("changes", "diff_unavailable", "turn_boundary", "mid_turn"):
                if value := getattr(entry, key):
                    event[key] = value
            if entry.kind == "message":
                if entry.role == "assistant" and duration is not None:
                    event["duration_seconds"] = duration
                duration = None
            if recorded is not None and recorded >= 1:
                event["timestamp"] = int(recorded)
            newest_first.append(event)
            places[event["id"]] = stop + 1, index
            if paging and entry.kind == "message" and (wanted := wanted - 1) == 0:
                max_events = len(newest_first)
    cursor = earlier if earlier is not None else scan.earlier
    return HistoryView(end, newest_first[::-1], cursor, places, pictures, make_proofs(records[::-1]))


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
        events, earlier = self.history(source, info, end, paging=True, before=before)
    if not self.owner_current():
        raise ValueError("The conversation changed")
    return {"events": events, "earlier": earlier}


def decide(self, approval_id, decision, *, by=None):
    """Answer a request that the last snapshot showed: one `permission_answer`, never a second one. It returns when
    the provider confirmed the choice. `DecisionRefused` says why it did not, or that nobody knows."""
    self.adopt()
    if approval_id not in self.offered:
        kept = self.answered.get(approval_id)
        if self.provider == "gemini" and kept is not None and kept[1] is not None:
            raise DecisionRefused("unsure")
        raise DecisionRefused("closed")
    card, short = self.offered[approval_id]
    if decision not in [choice["id"] for choice in card["choices"]]:
        raise ValueError("This choice was not offered")
    del self.offered[approval_id]
    # Capture the author and time with this reservation before the gate can act.
    # A confirmation can come after the next reply, and the line belongs before that reply.
    attempt = {"at": time.time(), "by": by}
    try:
        reply = self.exchange({"type": "permission_answer", "permission": approval_id, "choice": decision,
                               "owner_generation": self.owner_generation}, timeout=3.5)
    except GateUnreachable as exc:
        raise RuntimeError("Terminal unavailable") from exc  # Nothing left.
    except (OSError, RuntimeError, ValueError, RecursionError):
        reply = {}
    word = reply.get("result")
    if word == "applied" and reply.get("accepted") is True:
        del self.asked[approval_id]
        self.keep_answer(card, short, PERMISSION_WORDS[decision], decision, **attempt)
    elif word in ("gone", "unavailable", "stale"):
        if self.provider == "gemini" and word == "gone":
            del self.asked[approval_id]
            self.keep_answer(card, short, "terminal", decision, attempt["at"])
        raise DecisionRefused("closed")
    elif word == "off":
        raise DecisionRefused("disabled")
    elif (self.provider == "gemini" and reply.get("accepted") is False
          and (word == "refused" or word is None and reply.get("reason") == "unavailable")):
        raise DecisionRefused("closed")
    else:
        del self.asked[approval_id]
        self.keep_answer(card, short, "unsure", decision, **attempt)
        raise DecisionRefused("unsure")
