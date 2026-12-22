"""Bounded, read-only local transcripts and a narrow owner input client."""

import contextlib
import json
import os
import re
import secrets
import socket
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, NamedTuple
from uuid import UUID

from .local_socket import peer_uid
from .snapshot import Snapshot, session_context, transcript_detail
from .messages import MessageError, display_text, validate_message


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
# The signs that Claude puts before the text of a prompt with pictures.
PICTURE_SIGNS = re.compile(r"\s*(?:\[Image #\d+\]\s*)+")
PICTURE_NOTICE = "Image not shown"
TURN_DURATION = object()
MAX_EVENTS = 80
MAX_TEXT = 6000
RECEIPT_MARGIN = 5
RECEIPT_IDLE_SAMPLE_GAP = 2.5
RECEIPT_CLOCK_MARGIN = 2
# An unconfirmed send keeps looking for its text this long. A message typed during a long tool step is
# recorded only at the next step, so it can land well after the receipt window. The warning ends with
# the watch: a later send, or the terminal, is the place to check after that.
LATE_RECEIPT_SECONDS = 120
ENDED = "The agent has ended."
# In the place of a transcript's device and inode: the conversation has no file yet. Claude Code makes the file with
# the first message, and after `/clear` the same process starts another one.
NEW = "new"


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


def text(value):
    return display_text(value, MAX_TEXT)


CLAUDE_NON_OPERATOR_PREFIXES = (
    "<system-reminder>", "<local-command-caveat>", "<local-command-stdout>",
    "<local-command-stderr>", "<command-name>", "<command-message>", "<hook-output>",
    "<hook-context>", "<task-notification>", "<synthetic>",
)


def claude_hidden(row):
    return any(row.get(key) for key in ("isMeta", "isCompactSummary", "isSidechain"))


def claude_peer(row):
    origin = row.get("origin")
    return row.get("type") == "user" and isinstance(origin, dict) and origin.get("kind") == "peer"


def claude_context(row):
    """The session fields that this row holds. None stands for a value that the page cannot show: it still ends the
    older value, so a session with no branch checked out does not show the branch from before."""
    if row.get("isSidechain"):
        return {}  # A helper has a model of its own.
    kind, message = row.get("type"), row.get("message")
    held = {"branch": row.get("gitBranch")}
    if kind == "assistant" and isinstance(message, dict) and message.get("model") != "<synthetic>":
        held.update(model=message.get("model"), effort=row.get("effort"))
    elif kind == "permission-mode" or (kind == "user" and not claude_hidden(row) and not claude_peer(row)):
        held["permission_mode"] = row.get("permissionMode")
    shown = session_context(held)
    if shown.get("branch") == "HEAD":
        del shown["branch"]
    return {key: shown.get(key) for key, value in held.items() if value is not None}


# What Claude Code writes into the transcript when a person interrupts a turn.
CLAUDE_INTERRUPTS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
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


def claude_notice_text(value):
    if not isinstance(value, str):
        return False
    body = value.strip()
    return body.startswith(("<bash-input>", "<bash-stdout>", "<bash-stderr>")) or body in CLAUDE_INTERRUPTS


def claude_operator_text(value):
    return (isinstance(value, str) and not claude_notice_text(value)
            and not value.lstrip().startswith(CLAUDE_NON_OPERATOR_PREFIXES))


class DisplayRow(NamedTuple):
    kind: str
    role: str
    text: str
    summary: str = ""
    direction: Literal["sent", "received"] | None = None
    call_id: str | None = None
    failed: bool = False
    tool_result: bool = False


def claude_text_event(role, body):
    if role == "user" and claude_notice_text(body):
        return [DisplayRow("notice", "system", text(body))]
    if role != "user" or claude_operator_text(body):
        return [DisplayRow("message", role, text(body))]
    return []


def display(row):
    message = row.get("message", row)
    if claude_peer(row) and not (row.get("isSidechain") or row.get("isCompactSummary")):
        content = message.get("content", message.get("text")) if isinstance(message, dict) else None
        body = transcript_detail(content)
        return [DisplayRow("peer", "system", body, "Peer message", "received")] if body else []
    if claude_hidden(row) or row.get("type") not in ("user", "assistant"):
        return []
    if not isinstance(message, dict):
        return []
    role = message.get("role", row.get("type"))
    content = message.get("content", message.get("text"))
    if role in ("human", "model"):
        role = {"human": "user", "model": "assistant"}[role]
    if role != row["type"]:
        return []
    if isinstance(content, str):
        return claude_text_event(role, content)
    if not isinstance(content, list):
        return []
    events = []
    pictures = role == "user" and any(isinstance(block, dict) and block.get("type") == "image" for block in content)
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type", "text")
        body = block.get("text")
        if pictures and isinstance(body, str) and (signs := PICTURE_SIGNS.match(body)):
            body = body[signs.end():]
        if kind == "text" and isinstance(body, str) and not block.get("thought"):
            events.extend(claude_text_event(role, body))
        elif role == "assistant" and kind == "tool_use" and isinstance(block.get("name"), str):
            name = block["name"]
            call_id = block.get("id") if isinstance(block.get("id"), str) else None
            inputs = block.get("input")
            if name == "SendMessage" and isinstance(inputs, dict):
                payload = inputs.get("message")
                if payload is None or payload == "":
                    payload = inputs.get("content")
                body = transcript_detail(payload) or (input_text(payload) if isinstance(payload, (dict, list)) else "")
                if body:
                    events.append(DisplayRow("peer", "system", body, "Peer message", "sent", call_id))
                    continue
            if name in ("Bash", "PowerShell") and isinstance(inputs, dict) and isinstance(inputs.get("command"), str):
                extras = {key: value for key, value in inputs.items() if key != "command"}
                command = transcript_detail(inputs["command"])
                body = "\n".join(filter(None, (command, input_text(extras) if extras else "")))
            else:
                body = input_text(inputs)
            events.append(DisplayRow("tool", "system", body or text(name), name if body else "", call_id=call_id))
        elif role == "user" and kind == "tool_result":
            call_id = block.get("tool_use_id") if isinstance(block.get("tool_use_id"), str) else None
            label = "Tool failed" if block.get("is_error") else "Tool result"
            content = block.get("content")
            body = transcript_detail(content)
            if not body and isinstance(content, list) and any(
                    isinstance(part, dict) and part.get("type") == "image" for part in content):
                body = PICTURE_NOTICE
            events.append(DisplayRow("tool", "system", body or label, label if body else "",
                                     call_id=call_id, failed=bool(block.get("is_error")), tool_result=True))
    if pictures:
        events.append(DisplayRow("notice", "system", PICTURE_NOTICE))
    return events


def input_text(value):
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False)
    except (ValueError, RecursionError):
        return ""


def gemini_user_text(row):
    if row.get("source") != "USER_EXPLICIT" or row.get("type") != "USER_INPUT":
        return None
    content = row.get("content")
    if not isinstance(content, str):
        return None
    prefix = "<USER_REQUEST>\n"
    if not content.startswith(prefix):
        return content
    request, boundary, envelope = content[len(prefix):].partition("\n</USER_REQUEST>\n")
    if not boundary or not envelope.startswith("<ADDITIONAL_METADATA>"):
        return None
    _, end, rest = envelope.partition("</ADDITIONAL_METADATA>")
    if not end:
        return None
    if rest and not (rest.startswith("\n<USER_SETTINGS_CHANGE>")
                     and rest.endswith("</USER_SETTINGS_CHANGE>")):
        return None
    return request


def claude_user_text(row):
    if claude_hidden(row) or claude_peer(row) or row.get("type") != "user":
        return None
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text" and not content[0].get("thought")):
        content = content[0].get("text")
    return content if claude_operator_text(content) else None


def claude_queued_text(row):
    """Text typed while a Claude turn runs: Claude Code records it as a queued_command attachment."""
    if claude_hidden(row) or row.get("type") != "attachment":
        return None
    attachment = row.get("attachment")
    if (not isinstance(attachment, dict) or attachment.get("type") != "queued_command"
            or attachment.get("commandMode", "prompt") != "prompt"):
        return None
    prompt = attachment.get("prompt")
    if (isinstance(prompt, list) and len(prompt) == 1 and isinstance(prompt[0], dict)
            and prompt[0].get("type") == "text"):
        prompt = prompt[0].get("text")
    return prompt if claude_operator_text(prompt) else None


def claude_receipt_text(row):
    """Operator text that proves a send arrived: a new prompt, or input absorbed mid-turn."""
    prompt = claude_user_text(row)
    return prompt if prompt is not None else claude_queued_text(row)


def display_gemini(row):
    if type(row.get("step_index")) is not int:
        return []
    source, kind, status = row.get("source"), row.get("type"), row.get("status")
    body = row.get("content")
    user = gemini_user_text(row)
    if user is not None:
        return [DisplayRow("message", "user", text(user))]
    if source == "MODEL" and kind == "PLANNER_RESPONSE" and isinstance(body, str):
        return [DisplayRow("message", "assistant", text(body))]
    if source == "MODEL" and kind == "GENERIC" and status in ("DONE", "ERROR", "RUNNING"):
        label = {"DONE": "Tool step completed", "ERROR": "Tool step failed", "RUNNING": "Tool step in progress"}[status]
        return [DisplayRow("notice" if status == "ERROR" else "tool", "system", label)]
    return []


@dataclass(frozen=True)
class TranscriptFormat:
    display: Callable[[dict], list[DisplayRow]]
    user_text: Callable[[dict], str | None]
    timestamp_key: str
    step_key: str | None = None
    # Receipts also accept forms the view does not show as a new prompt (Claude's mid-turn input).
    receipt_text: Callable[[dict], str | None] | None = None

    def step(self, row, offset):
        if self.step_key:
            return row.get(self.step_key)
        native_id = row.get("uuid")
        if isinstance(native_id, str):
            try:
                return str(UUID(native_id))
            except ValueError:
                pass
        return offset


TRANSCRIPT_FORMATS = {
    "claude": TranscriptFormat(display, claude_user_text, "timestamp", receipt_text=claude_receipt_text),
    "gemini": TranscriptFormat(display_gemini, gemini_user_text, "created_at", "step_index"),
}


def user_text(row, provider):
    return TRANSCRIPT_FORMATS[provider].user_text(row) if isinstance(row, dict) else None


def receipt_text(row, provider):
    if not isinstance(row, dict):
        return None
    form = TRANSCRIPT_FORMATS[provider]
    return (form.receipt_text or form.user_text)(row)


def recorded_time(value):
    if not isinstance(value, str):
        return None
    try:
        recorded = datetime.fromisoformat(value)
        return recorded.timestamp() if recorded.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def matches_receipt(row, provider, message, sent_at):
    if receipt_text(row, provider) != message:
        return False
    recorded = recorded_time(row.get(TRANSCRIPT_FORMATS[provider].timestamp_key))
    return recorded is None or sent_at - RECEIPT_CLOCK_MARGIN <= recorded <= time.time() + RECEIPT_CLOCK_MARGIN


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
        source.seek(self.offset)
        budget = MAX_TAIL
        while budget > 0:
            # Allow MAX_TAIL bytes of JSON plus the newline, as the history reader does.
            line = source.readline(MAX_TAIL + 1)
            if not line:
                break
            complete = line.endswith(b"\n")
            if not complete and len(line) <= MAX_TAIL:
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
            if matches_receipt(row, provider, self.message, self.sent_at):
                return True
        return False



def process_start(pid):
    try:
        # The command name may contain spaces or parentheses.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[19]) if fields[0] not in ("Z", "X") else None
    except (OSError, ValueError, IndexError):
        return None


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

    def use(self, source, key, size):
        """Forget all when this is another file, or when it did not only grow."""
        if key != self.key or size < self.size or self.end_of(source, self.size) != self.mark:
            self.blocks, self.held, self.records = {}, 0, {}
        self.key, self.size, self.mark = key, size, self.end_of(source, size)

    @staticmethod
    def end_of(source, size):
        source.seek(max(0, size - MARK))
        return source.read(min(size, MARK))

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
        short = without_pictures(chunk)
        kept = short, [start + found.start() for found in re.finditer(rb"\n", chunk)]
        if len(chunk) == MAX_TAIL:
            self.blocks[start, end] = kept
            self.held += len(short)
            while self.held > MAX_HELD or len(self.blocks) > MAX_PICTURE_SCAN // MAX_TAIL:
                self.held -= len(self.blocks.pop(min(self.blocks))[0])
        return kept


def complete_lines_backwards(source, end, scan, blocks=None):
    """Yield complete JSONL records, newest first, in bounded reads: the offset of each, the offset of its newline,
    and its bytes without picture text."""
    blocks = blocks or ReadBefore()
    suffix = b""
    stop = end
    skip_line = True  # Ignore an unfinished final record until its newline arrives.
    while end and scan.remaining > 0 and scan.pictures > 0:
        # Blocks start at fixed places, so the same block is found again after the file has grown.
        start = max((end - 1) // MAX_TAIL * MAX_TAIL, end - scan.remaining)
        block = blocks.read(source, start, end)
        if block is None:
            return  # A truncate raced the read. The next snapshot opens the file again.
        chunk, places = block
        scan.remaining -= len(chunk)
        scan.pictures -= end - start - len(chunk)
        parts = chunk.split(b"\n")
        for part, place in zip(reversed(parts[1:]), reversed(places), strict=True):
            if not skip_line and len(part) + len(suffix) <= MAX_TAIL and stop - place - 1 <= MAX_RECORD:
                yield place + 1, stop, part + suffix
            stop = place
            suffix = b""
            skip_line = False
        if not skip_line:
            if len(parts[0]) + len(suffix) > MAX_TAIL or stop - start > MAX_RECORD:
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


def _process_start_owned(pid, uid):
    if uid is not None:
        try:
            if (Path("/proc") / str(pid)).stat().st_uid != uid:
                return None
        except OSError:
            return None
    return process_start(pid)


class GateUnreachable(OSError, RuntimeError):
    """The input gate is gone, refuses, or belongs to another user, so no byte of the request left.

    It is also a RuntimeError because callers already see a gate of a different user as one.
    """


class TranscriptAdapter:
    multiline = False
    queued_input = False
    supports_approvals = False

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
        # This adapter has opened the file of its path. A file that was there and is gone has moved; one that was
        # never there is a conversation with no message yet.
        self.existed = False
        self.input_socket = input_socket
        self.input_uid = input_uid
        self.provider = provider
        self.receipt = None
        self.delivery = None
        # After a receipt times out: the same receipt keeps looking (late), and the warning ends at warn_until.
        self.late = None
        self.warn_until = None
        self.owner_generation = None
        self.registered_input = False
        self.format = TRANSCRIPT_FORMATS[provider]
        self.generation = None
        self.view = None
        self.context = {}  # The newest session fields of this generation, for `Snapshot.context`.
        self.before = ReadBefore()
        # Stop: `(turn, owner generation, token)` of the last offer, and whether the last snapshot showed it.
        self.stop_offer = None
        self.stop_shown = False

    def stop_token(self, gate, phase):
        """The token of the turn that the gate offers to stop, or None. One token for one pair of turn and owner
        generation; the turn's ID itself stays here."""
        controls, turn = gate.get("controls"), gate.get("turn")
        self.stop_shown = (phase == "busy" and isinstance(controls, dict) and controls.get("stop") is True
                           and isinstance(turn, str) and bool(turn) and bool(self.owner_generation))
        if not self.stop_shown:
            return None
        if self.stop_offer is None or self.stop_offer[:2] != (turn, self.owner_generation):
            self.stop_offer = (turn, self.owner_generation, secrets.token_hex(16))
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

    def adopt(self):
        """Go to the path that `follow` named. Every call that reads or sends starts with it, under the session's
        lock."""
        path = self.wanted
        if path == self.path:
            return
        self.path = path
        self.existed = False
        self.generation = None
        self.view = None
        self.context = {}
        self.before = ReadBefore()
        self.stop_offer = None
        self.stop_shown = False
        if self.receipt:
            self.finish_receipt("unconfirmed")
        # A late look would read the new file for a text that went to the old conversation.
        self.late = None

    def moved(self) -> Snapshot:
        self.generation = None
        self.view = None
        self.stop_shown = False
        if self.receipt:
            self.finish_receipt("unconfirmed")
        return Snapshot(events=[], pending=[], status="Session moved. Ask the administrator to reconnect it.",
                        send=False, generation=None, delivery=self.delivery)

    def snapshot(self) -> Snapshot:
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
                events, earlier = self.history(source, info, size)
        can_send = False
        phase = None
        stop = None
        self.stop_shown = False
        status = "View only. Send from the terminal."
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
                can_send = gate.get("ready") is True
                phase = gate.get("phase") if gate.get("phase") in ("idle", "busy") else None
                stop = self.stop_token(gate, phase) if self.registered_input else None
                self.check_receipt_deadline(phase)
                if can_send:
                    if gate.get("reason") == "dialog":
                        # It blocks nothing: a message still sends, and the question stays open.
                        status = "A question is open in the terminal."
                    else:
                        status = "Working" if phase == "busy" else "Connected"
                else:
                    status = {
                        "terminal_attached": "Terminal attached. Send from there or detach it.",
                        "off": "Browser input is off.",
                        "draft": "The terminal has a draft.",
                        "dialog": "Respond to the dialog in the terminal.",
                        "busy": "Working",
                        "unknown": "Terminal state is unknown. Send from the terminal.",
                        "unavailable": "Terminal unavailable.",
                    }.get(gate.get("reason"), status)
                    if gate.get("reason") == "unknown" and self.provider == "gemini":
                        status += " " + str(gate.get("detail") or "The reviewed Gemini screen could not be verified.")
            except TimeoutError:
                status = "Terminal status is slow."
                self.check_receipt_deadline(None)
            except (OSError, RuntimeError, ValueError) as exc:
                if isinstance(exc, GateUnreachable):
                    # Before update_owner, which would end the receipt without the late watch.
                    self.end_unreachable_receipt()
                self.update_owner(None)
                status = "Terminal unavailable."
                self.check_receipt_deadline(None)
        if not self.owner_current():
            return self.moved()
        result = {"events": events, "pending": [], "status": status,
                  "send": can_send and (self.receipt is None or self.registered_input), "generation": self.view,
                  "delivery": self.delivery, "earlier": earlier, "phase": phase}
        if self.context:
            result["context"] = dict(self.context)
        if self.stop_shown and stop:
            # Only with a stop to offer; the other keys of `TurnControls` stay empty for a terminal.
            result["controls"] = {"active": phase == "busy", "queued": [], "more": False, "stop": stop, "run": None}
        return result

    def parsed(self, line, offset):
        """The time, the step, the display rows and the session fields of one record; for the record of a turn's
        length the mark TURN_DURATION and the seconds in place of step and rows; None for a line that is no record."""
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(row, dict):
            return None
        recorded = recorded_time(row.get(self.format.timestamp_key))
        context = claude_context(row) if self.provider == "claude" else {}
        if (self.provider == "claude" and row.get("type") == "system"
                and row.get("subtype") == "turn_duration" and not claude_hidden(row)):
            milliseconds = row.get("durationMs")
            known = type(milliseconds) in (int, float) and 0 <= milliseconds <= 2**53 - 1
            return recorded, TURN_DURATION, milliseconds / 1000 if known else None, context
        return recorded, self.format.step(row, offset), self.format.display(row), context

    def history(self, source, info, end, *, paging=False, before=None):
        cutoff = time.time() - 2 * 60 * 60
        week = time.time() - 7 * 86400
        newest_first = []
        seen = set()
        met = set()  # The session fields that a newer row of this read has settled.
        earlier = None
        duration = None
        scan = HistoryScan(MAX_HISTORY_SCAN - 2 * MARK - int(paging))
        known = self.before
        known.use(source, (info.st_dev, info.st_ino), info.st_size)
        parsed_before = known.records
        if not paging:
            known.records = {}
        for offset, stop, line in complete_lines_backwards(source, end, scan, known):
            place = offset, stop
            record = parsed_before[place] if place in parsed_before else self.parsed(line, offset)
            if not paging:
                known.records[place] = record
            if record is None:
                continue
            recorded, step, entries, context = record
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
            if len(newest_first) >= MAX_EVENTS:
                if recorded is None:
                    continue
                if paging or recorded < cutoff:
                    if recorded >= week:
                        earlier = stop + 1
                    break
            for index, entry in reversed(display):
                if len(newest_first) >= MAX_EVENTS and (paging or (recorded is not None and recorded < cutoff)):
                    cursor = f"row:{stop + 1}:{index + 1}"
                    newest_first.reverse()
                    return newest_first, cursor if recorded is not None and recorded >= week else None
                seen.add((step, index))
                event = {"id": f"{info.st_ino}:{step}:{index}", "kind": entry.kind,
                         "role": entry.role, "text": entry.text}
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
                if entry.kind == "message":
                    if entry.role == "assistant" and duration is not None:
                        event["duration_seconds"] = duration
                    duration = None
                if recorded is not None and recorded >= 1:
                    event["timestamp"] = int(recorded)
                newest_first.append(event)
        newest_first.reverse()
        return newest_first, earlier if earlier is not None else scan.earlier

    def earlier_page(self, generation, end):
        before = None
        if isinstance(end, str) and end.startswith("row:"):
            _, end, before = end.split(":")
            before = int(before)
            if before <= 0:
                raise ValueError("Invalid history block position")
        raw_position = isinstance(end, str) and end.startswith("scan:")
        end = int(end[5:] if raw_position else end)
        self.adopt()
        if not self.owner_current() or not self.view or generation != self.view:
            raise ValueError("The conversation changed")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(self.path, flags), "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or not info.st_nlink
                    or (self.owner_uid is not None and info.st_uid != self.owner_uid)
                    or f"{info.st_dev}:{info.st_ino}" != self.generation or not 0 < end <= info.st_size):
                raise ValueError("The transcript changed")
            source.seek(end - 1)
            if source.read(1) != b"\n" and not raw_position:
                raise ValueError("Invalid history position")
            events, earlier = self.history(source, info, end, paging=True, before=before)
        if not self.owner_current():
            raise ValueError("The conversation changed")
        return {"events": events, "earlier": earlier}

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

    def send(self, message, generation):
        validate_message(message, multiline=self.multiline)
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
        else:
            raise ValueError("The operator input gate did not accept the message")
        return self.delivery

    def decide(self, approval_id, decision):
        raise ValueError("Answer in the terminal")

    def control(self, action, token, generation, message=None):
        """Stop the turn that the last snapshot offered: one request to the gate, never a second one.

        It returns when the gate pressed the key. Every refusal is a `MessageError` whose sentence the page shows
        as it is. An answer that did not come is a `RuntimeError`; the stream then shows what happened.
        """
        self.adopt()
        offer = self.stop_offer
        if (action != "stop" or message is not None or not self.input_socket or not self.stop_shown
                or offer is None or not self.owner_current()):
            raise ValueError("Use the terminal controls")
        turn, owner, current = offer
        if (not isinstance(token, str) or not secrets.compare_digest(token.encode(), current.encode())
                or not self.view or generation != self.view or owner != self.owner_generation
                or not self.generation):
            raise ValueError("The turn changed. Wait for the live view to refresh.")
        try:
            result = self.exchange({"type": "stop", "transcript": self.generation, "turn": turn,
                                    "owner_generation": owner}, timeout=STOP_SECONDS)
        except GateUnreachable as exc:
            raise RuntimeError("Terminal unavailable") from exc
        except (OSError, RuntimeError, ValueError) as exc:
            # The key may have left. The offer ends here, so this press cannot go out again.
            self.stop_shown = False
            raise RuntimeError("Could not stop: no answer") from exc
        if result.get("accepted") is True and result.get("result") == "pressed":
            self.stop_shown = False
            if result.get("text_left") is True:
                raise MessageError(STOP_TEXT_LEFT)
            return
        reason = result.get("reason")
        if reason in ("unconfirmed", "again", "ended"):
            self.stop_shown = False
        raise MessageError(STOP_REFUSALS.get(reason if isinstance(reason, str) else None,
                                             "Could not stop: the terminal did not accept it."))

    def exchange(self, request, *, timeout):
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
            receipt = bytearray()
            while b"\n" not in receipt and len(receipt) < 1024:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("The operator input gate did not reply")
                channel.settimeout(remaining)
                chunk = channel.recv(1024 - len(receipt))
                if not chunk:
                    break
                receipt.extend(chunk)
            result = json.loads(receipt) if receipt.endswith(b"\n") else None
        if not isinstance(result, dict) or result.get("id") != request_id:
            raise RuntimeError("The operator input gate did not return a matching receipt")
        return result
