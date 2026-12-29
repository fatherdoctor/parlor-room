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
from urllib.parse import unquote
from uuid import UUID

from . import files
from . import pictures as media
from .local_socket import peer_uid
from .masking import mask_text
from .snapshot import (SHORTENED, DecisionRefused, Snapshot, file_changes, line_count, session_context, shown_answer,
                       transcript_detail)
from .messages import TERMINAL_MULTILINE, MessageError, display_text, typed_text, validate_message
from .transcript_file import HISTORY_SECONDS, event_id, open_transcript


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
PICTURE_LEFT = "A picture is still in the box of the terminal. Remove it there."
# How many uncertain sends the server asks the gate of Gemini about at once. The answer must fit in 1024 bytes.
MAX_ASKED = 8
# The longest answer of the send gate, its line end included. Only the answer to `permission_list` may be longer.
MAX_GATE_REPLY = 1024
MAX_PERMISSION_LIST = 72 * 1024
# The answer to `put_file` holds a path, which can be longer than a receipt.
MAX_FILE_REPLY = 16 * 1024
TURN_DURATION = object()
# The permission requests that the page can show, by tool: the sentence of the card and the name of its main part.
PERMISSION_TOOLS = {
    "Bash": ("Claude Code asks to run a command.", "Command"),
    "Write": ("Claude Code asks to write a file.", "File"),
    "Edit": ("Claude Code asks to change a file.", "File"),
    "WebFetch": ("Claude Code asks to read a web page.", "Address"),
    "WebSearch": ("Claude Code asks to search the web.", "Search for"),
    "agy Command": ("Gemini asks to run a command.", "Command"),
    "agy Create file": ("Gemini asks to create a file.", "File"),
    "agy Pending edit": ("Gemini asks to change a file.", "File"),
    "agy File access": ("Gemini asks to access a file.", "File"),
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


def claude_queued(row):
    """What a running turn of Claude took in, a queued_command attachment: (who, the raw text) or None.

    Not only the person writes there: a peer or a program can, and the row names it in "origin". Older records name nobody."""
    attachment = row.get("attachment") if row.get("type") == "attachment" else None
    if (not isinstance(attachment, dict) or attachment.get("type") != "queued_command"
            or attachment.get("commandMode", "prompt") != "prompt"):
        return None
    origin = attachment.get("origin")
    if isinstance(origin, dict):
        who = "human" if attachment.get("humanTurn") is True else origin.get("kind")
    else:
        who = "human" if origin is None and not attachment.get("isMeta") else None
    prompt = attachment.get("prompt")
    if (isinstance(prompt, list) and len(prompt) == 1 and isinstance(prompt[0], dict)
            and prompt[0].get("type") == "text"):
        prompt = prompt[0].get("text")
    return who, prompt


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
    # The optional fields of `snapshot.Event` with the same names.
    changes: list | None = None
    diff_unavailable: bool = False
    turn_boundary: bool = False
    mid_turn: bool = False


# Claude Code marks a long paste, or one of several lines, for the model. The marks are not a part of the message.
CLAUDE_PASTE = re.compile(r'<pasted_content id="([^"<>]*)">\n(.*?)\n</pasted_content id="\1">', re.DOTALL)


def claude_typed(value):
    """The text as the person sent it."""
    return CLAUDE_PASTE.sub(lambda found: found[2], value) if isinstance(value, str) else value


def claude_text_event(role, body):
    if role == "user":
        body = claude_typed(body)
    if role == "user" and claude_notice_text(body):
        # Masked before the cut: a token shape that the cut divides is no longer a whole one.
        return [DisplayRow("notice", "system", text(mask_text(body)))]
    if role != "user" or claude_operator_text(body):
        return [DisplayRow("message", role, shown_answer(body, MAX_TEXT))]
    return []


def picture_prompt(row):
    queued = claude_queued(row)
    if queued and queued[0] == "human" and row["attachment"].get("inlinedImagePaths"):
        content = queued[1]
        paths = row["attachment"]["inlinedImagePaths"]
    elif (row.get("type") == "user" and not claude_peer(row) and isinstance(row.get("message"), dict)
          and row["message"].get("role") == "user"):
        content = row["message"].get("content")
        paths = None
    else:
        return None
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
    if not all(isinstance(b, dict) and b.get("type") in ("text", "image") for b in blocks):
        return None
    count = sum(b["type"] == "image" for b in blocks)
    if not count and not paths:
        return None
    body = "\n".join(b["text"] for b in blocks if b["type"] == "text" and isinstance(b.get("text"), str))
    signs = PICTURE_SIGNS.match(body)
    numbers = re.findall(r"\[Image #\d+\]", signs[0]) if signs else []
    if signs:
        body = body[signs.end():]
        if body.endswith("\n") and CLAUDE_PASTE.fullmatch(body, 0, len(body) - 1):
            body = body[:-1]
    body = claude_typed(body)
    if not count and isinstance(paths, list):
        count = len(numbers) or len(paths)
    if numbers and len(numbers) != count:
        count = -1
    return body, count, paths


class HiddenPaths(NamedTuple):
    prompt: str
    names: list


class PicturePrompt(NamedTuple):
    prompt: str | None
    names: list | None
    message: str
    hashed: str
    count: int
    recorded: float | None


def picture_record(row):
    """Keep only matching fields, even in the cache of parsed records."""
    prompt = row.get("promptId")
    prompt = prompt if media.is_name(prompt) else None
    if row.get("isSidechain") or row.get("isCompactSummary"):
        return None
    if row.get("isMeta") and prompt:
        message = row.get("message")
        body = transcript_detail(message.get("content")) if isinstance(message, dict) else ""
        paths = row.get("inlinedImagePaths")
        if paths is None:
            paths = re.findall(r"\[Image(?: #\d+)?: (?:source: )?([^\]\n]+)\]", body)
        return HiddenPaths(prompt, media.names(paths))
    data = picture_prompt(row)
    if data is None or claude_hidden(row):
        return None
    body, count, paths = data
    attachment = row.get("attachment")
    value = attachment.get("source_uuid") if isinstance(attachment, dict) else None
    value = value or row.get("uuid")
    if media.is_name(value):
        return PicturePrompt(prompt, None if paths is None else media.names(paths), value, media.digest(body), count,
                             recorded_time(row.get("timestamp")))


def proofs(records):
    """The hidden path record can be on either side of its visible prompt."""
    hidden = {}
    for record in records:
        if isinstance(record, HiddenPaths):
            hidden.setdefault(record.prompt, []).extend(record.names)
    result = {}
    for record in records:
        if isinstance(record, PicturePrompt):
            paths = hidden.get(record.prompt, []) if record.names is None else record.names
            if paths and len(paths) == record.count and record.recorded is not None:
                result[record.message] = {"names": paths, "hash": record.hashed, "time": record.recorded}
    return result


def claude_diff(row):
    """The diff fields of `DisplayRow` for the one successful tool result of this record; {} when it changed no file.

    The form is that of FileEditOutput and FileWriteOutput (https://code.claude.com/docs/en/agent-sdk/typescript). An
    empty patch is normal for a created file. On any other write it can also mean that Claude Code made no diff (a file
    that is too large, or a diff that took too long), so the count is unknown there."""
    result = row.get("toolUseResult")
    if not isinstance(result, dict):
        return {}
    kind, patch = result.get("type"), result.get("structuredPatch")
    # Other tools record a `filePath` too, such as the one of a plan.
    if "structuredPatch" not in result and not (kind in ("create", "update") and "filePath" in result):
        return {}
    changes = None
    if patch == [] and kind == "create" and isinstance(result.get("content"), str):
        changes = file_changes([(result.get("filePath"), line_count(result["content"]), 0)])
    elif patch and isinstance(patch, list) and all(
            isinstance(hunk, dict) and isinstance(hunk.get("lines"), list)
            and all(isinstance(line, str) for line in hunk["lines"]) for hunk in patch):
        signs = [line[:1] for hunk in patch for line in hunk["lines"]]
        changes = file_changes([(result.get("filePath"), signs.count("+"), signs.count("-"))])
    return {"changes": changes} if changes else {"diff_unavailable": True}


def starts_turn(rows):
    """Mark the rows of a prompt: its messages and the notice of its pictures, but no other notice."""
    return [row._replace(turn_boundary=True) if row.kind == "message" or row.text == PICTURE_NOTICE else row
            for row in rows]


def display(row):
    if not claude_hidden(row) and claude_queued(row) and (data := picture_prompt(row)):
        rows = [*claude_text_event("user", data[0]), DisplayRow("notice", "system", PICTURE_NOTICE)]
        return [entry._replace(mid_turn=True) for entry in rows]

    message = row.get("message", row)
    if claude_peer(row) and not (row.get("isSidechain") or row.get("isCompactSummary")):
        content = message.get("content", message.get("text")) if isinstance(message, dict) else None
        body = transcript_detail(content)
        return [DisplayRow("peer", "system", body, "Peer message", "received")] if body else []
    taken_in = claude_queued_text(row)
    if taken_in is not None:
        # The person wrote it while a turn ran, and the turn took it in.
        return [DisplayRow("message", "user", shown_answer(taken_in, MAX_TEXT), mid_turn=True)]
    queued = claude_queued(row)
    if queued and queued[0] == "peer" and not (row.get("isSidechain") or row.get("isCompactSummary")):
        body = transcript_detail(queued[1])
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
        rows = claude_text_event(role, content)
        return starts_turn(rows) if role == "user" else rows
    if not isinstance(content, list):
        return []
    events = []
    results = sum(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)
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
            # `toolUseResult` belongs to the record, so with two results nothing says whose it is.
            diff = claude_diff(row) if results == 1 and not block.get("is_error") else {}
            events.append(DisplayRow("tool", "system", body or label, label if body else "",
                                     call_id=call_id, failed=bool(block.get("is_error")), tool_result=True, **diff))
    if pictures:
        events.append(DisplayRow("notice", "system", PICTURE_NOTICE))
    # A record with the result of a tool belongs to the turn that runs.
    return starts_turn(events) if role == "user" and not results else events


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
    # The last end mark is the program's own. An earlier one is a line of the message, and a text cut there would be the
    # receipt of another, shorter message.
    request, boundary, envelope = content[len(prefix):].rpartition("\n</USER_REQUEST>\n")
    if not boundary or not envelope.startswith("<ADDITIONAL_METADATA>"):
        return None
    _, end, rest = envelope.partition("</ADDITIONAL_METADATA>")
    if not end:
        return None
    if rest and not (rest.startswith("\n<USER_SETTINGS_CHANGE>")
                     and rest.endswith("</USER_SETTINGS_CHANGE>")):
        return None
    return request


def claude_user_text(row, *, raw=False):
    if claude_hidden(row) or claude_peer(row) or row.get("type") != "user":
        return None
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text" and not content[0].get("thought")):
        content = content[0].get("text")
    decoded = claude_typed(content)
    return (content if raw else decoded) if claude_operator_text(decoded) else None


def claude_queued_text(row, *, raw=False):
    """Text typed while a Claude turn runs: Claude Code records it as a queued_command attachment."""
    queued = None if claude_hidden(row) else claude_queued(row)
    if not queued or queued[0] != "human":
        return None
    prompt = queued[1]
    decoded = claude_typed(prompt)
    return (prompt if raw else decoded) if claude_operator_text(decoded) else None


def claude_enqueued(row):
    """True for the row that Claude Code writes at Enter while a turn runs: the text waits in its queue until the
    turn ends. It proves a send, but the turn can still lose it."""
    return (isinstance(row, dict) and row.get("type") == "queue-operation"
            and row.get("operation") == "enqueue")


def claude_waiting_text(row, *, raw=False):
    """Text that waits in the queue of Claude Code: recorded at Enter, long before the turn that takes it."""
    if not claude_enqueued(row):
        return None
    content = row.get("content")
    decoded = claude_typed(content)
    return (content if raw else decoded) if claude_operator_text(decoded) else None


def claude_prompt_text(row):
    """Operator text that the model gets: a new prompt, or input absorbed mid-turn."""
    prompt = claude_user_text(row)
    return prompt if prompt is not None else claude_queued_text(row)


def claude_receipt_text(row):
    """Operator text that proves a send arrived in the session, also while it only waits in the queue."""
    for read in (claude_user_text, claude_queued_text, claude_waiting_text):
        value = read(row, raw=True)
        if value is not None:
            return value
    return None


# The rows of Antigravity that hold the answer of a tool. Newer versions write GENERIC for all of them. Other kinds are its own
# notes: checkpoints, memory, messages of the system. They are not shown.
GEMINI_TOOLS = frozenset("""GENERIC RUN_COMMAND SHELL_EXEC COMMAND_STATUS SEND_COMMAND_INPUT READ_TERMINAL VIEW_FILE VIEW_FILE_OUTLINE
    VIEW_CODE_ITEM VIEW_CONTENT_CHUNK LIST_DIRECTORY GREP_SEARCH FIND CODE_SEARCH CODE_ACTION FILE_CHANGE MOVE DELETE_DIRECTORY
    SEARCH_WEB READ_URL_CONTENT MCP_TOOL INVOKE_SUBAGENT GENERATE_IMAGE READ_RESOURCE LIST_RESOURCES TOOL_SEARCH""".split())
GEMINI_ENDED = {"DONE": "Tool result", "ERROR": "Tool failed", "CANCELED": "Tool canceled", "INTERRUPTED": "Tool canceled",
                "HALTED": "Tool canceled"}
# The first lines of each answer: when the tool started and ended. The page shows the time of the step itself.
GEMINI_TIMES = re.compile(r"(?:(?:Created|Completed) At: [^\n]*(?:\n|\Z))+")


def gemini_shortened(row, name):
    """Whether Antigravity itself cut this field when it wrote the record."""
    fields = row.get("truncated_fields")
    return isinstance(fields, (list, dict)) and any(
        isinstance(field, str) and re.split(r"[.\[]", field, maxsplit=1)[0] == name for field in fields)


def gemini_cut_prompt(row):
    """A long message of the person that Antigravity cut in its record, so the end of its frame can be missing, or None. Only
    for the page: no receipt is taken from it."""
    content, prefix = row.get("content"), "<USER_REQUEST>\n"
    if (row.get("source") != "USER_EXPLICIT" or row.get("type") != "USER_INPUT" or not gemini_shortened(row, "content")
            or not isinstance(content, str) or not content.startswith(prefix)):
        return None
    request = content[len(prefix):].partition("\n</USER_REQUEST>")[0]
    return f"{text(request)}\n\n{SHORTENED}"


def gemini_pictures(row):
    media = row.get("media")
    return isinstance(media, list) and any(
        isinstance(item, dict) and str(item.get("mime_type")).startswith("image/") for item in media)


def gemini_media_names(row):
    """The last part of each name in the `media` of a prompt, in order, or None when one of them has no plain name.
    The folder that a record names is never used."""
    names = []
    items = row.get("media")
    for item in items if isinstance(items, list) else ():
        uri = item.get("uri") if isinstance(item, dict) else None
        if not isinstance(uri, str):
            return None
        name = uri.rsplit("/", 1)[-1]
        name = unquote(name) if uri.startswith("file:") else name
        if name in ("", ".", "..") or "/" in name or "\0" in name:
            return None
        names.append(name)
    return names or None


def gemini_message_id(path, row, info):
    """The ID of a prompt that pictures are bound to, or None. The steps count from the start in each conversation, so the
    transcript is a part of it. The gate and the server both make it here."""
    step = row.get("step_index") if isinstance(row, dict) and gemini_user_text(row) is not None else None
    if type(step) is not int or step < 0:
        return None
    return f"{media.digest(str(path))[:16]}:{info.st_dev}:{info.st_ino}:step-{step}"


def gemini_calls(row):
    """The tools that one answer of the model starts. Their answers are the next steps, in the same order: that number is what
    a call and its answer have in common."""
    calls = row.get("tool_calls")
    rows = []
    for number, call in enumerate(calls if isinstance(calls, list) else (), row["step_index"] + 1):
        if not isinstance(call, dict) or not isinstance(call.get("name"), str) or not call["name"]:
            continue
        inputs = call.get("args")
        if isinstance(inputs, dict):
            inputs = {key: gemini_argument(value) for key, value in inputs.items()}
        command = inputs.pop("CommandLine") if isinstance(inputs, dict) and isinstance(inputs.get("CommandLine"), str) else ""
        body = "\n".join(filter(None, (transcript_detail(command), input_text(inputs) if inputs else "",
                                       SHORTENED if gemini_shortened(row, "tool_calls") else "")))
        name = text(call["name"])
        rows.append(DisplayRow("tool", "system", body or name, name if body else "", call_id=f"step-{number}"))
    return rows


def gemini_argument(value):
    """Antigravity writes each argument as JSON inside a text."""
    try:
        return json.loads(value) if isinstance(value, str) else value
    except (ValueError, RecursionError):
        return value


def gemini_result(row):
    status, code = row.get("status"), row.get("exit_code")
    # A failed step can have its text in "error" alone.
    for field in ("content", "error"):
        body = transcript_detail(row.get(field))
        body = body[found.end():] if (found := GEMINI_TIMES.match(body)) else body
        if body.strip():
            break
    if gemini_pictures(row) and (not body.strip() or body.startswith("Showing binary file")):
        body = PICTURE_NOTICE
    if status == "RUNNING":
        if not body.strip():
            return []  # The call stands above it and names the tool that runs.
        label = "Tool output so far"
    elif status in GEMINI_ENDED:
        label = GEMINI_ENDED[status]
    else:
        return []
    failed = status == "ERROR" or status == "DONE" and type(code) is int and code != 0
    if failed:
        label = "Tool failed" if type(code) is not int or code == 0 else f"Tool failed, exit code {code}"
    if body.strip() and gemini_shortened(row, field):
        body = f"{body.rstrip()}\n{SHORTENED}"
    return [DisplayRow("tool", "system", body if body.strip() else label, label if body.strip() else "",
                       call_id=f"step-{row['step_index']}", failed=failed, tool_result=True)]


def display_gemini(row):
    if type(row.get("step_index")) is not int:
        return []
    source, kind = row.get("source"), row.get("type")
    user = gemini_user_text(row)
    user = shown_answer(user, MAX_TEXT) if user is not None else gemini_cut_prompt(row)
    if user is not None:
        pictures = [DisplayRow("notice", "system", PICTURE_NOTICE)] if gemini_pictures(row) else []
        return [DisplayRow("message", "user", user), *pictures]
    if source == "MODEL" and kind == "PLANNER_RESPONSE":
        content = row["content"] if isinstance(row.get("content"), str) else ""
        body = shown_answer(content, MAX_TEXT, cut=gemini_shortened(row, "content"))
        # An empty message keeps its place in the list, so the number of a tool does not depend on it. It is not shown.
        # The person stopped the reply: the same notice that Claude Code writes into its own transcript.
        stopped = [DisplayRow("notice", "system", CLAUDE_INTERRUPTS[0])] if row.get("status") == "CANCELED" else []
        return [DisplayRow("message", "assistant", body), *gemini_calls(row), *stopped]
    if source == "MODEL" and kind in GEMINI_TOOLS:
        return gemini_result(row)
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
        attachment = row.get("attachment")
        # A message that a running turn took in can be written twice, each time with the ID that it had in the queue.
        native_id = attachment.get("source_uuid") if isinstance(attachment, dict) else None
        native_id = native_id or row.get("uuid")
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


def line_feeds(found):
    """Normalize line endings in a provider record."""
    return found.replace("\r\n", "\n").replace("\r", "\n")


def same_text(found, message, provider):
    """Compare a record without changing the submitted text.

    A record of Claude that is one text in paste marks has one reading: the paste of the text inside. It never proves
    a message that holds those marks itself, because the paste of the inner text looks the same."""
    if not isinstance(found, str):
        return False
    found = line_feeds(found)
    wrapped = CLAUDE_PASTE.fullmatch(found) if provider == "claude" else None
    return (wrapped[2] if wrapped else found) == message


def matches_receipt(row, provider, message, sent_at):
    if not same_text(receipt_text(row, provider), message, provider):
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



# How many sent messages are followed, and how much of the file one look reads for them.
MAX_FOLLOWED = 20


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
        if provider == "claude" and row.get("type") == "queue-operation":
            operation, content = row.get("operation"), row.get("content")
            if operation == "popAll":
                # The whole queue went back into the box: a row for each message, one row for all of them, or no text.
                if self.queued and (content is None or self.is_part_of(claude_typed(content), provider)):
                    self.taken_back = True
            elif not same_text(content, self.message, provider):
                return
            elif operation == "enqueue" and matches_receipt(row, provider, self.message, self.sent_at):
                self.queued, self.taken_back = True, False
            elif self.queued and operation == "remove" and row.get("reason") != "absorbed_mid_turn":
                self.taken_back = True
        elif matches_receipt(row, provider, self.message, self.sent_at):
            if entry not in {other.entry for other in others}:
                self.entry, self.taken_back = entry, False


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
    short = whole.splitlines()[0].rstrip()
    if short != whole or len(short) > MAX_SHORT:
        short = short[:MAX_SHORT - 1] + "\u2026"
    card = {"id": identifier, "summary": summary, "choices": [dict(choice) for choice in choices],
            "parts": [{"name": name, "text": value} for name, value in context.items() if name != "Tool"]}
    if cut:
        card["cut"] = True
    return card, short


class GateUnreachable(OSError, RuntimeError):
    """The input gate is gone, refuses, or belongs to another user, so no byte of the request left.

    It is also a RuntimeError because callers already see a gate of a different user as one.
    """


class TranscriptAdapter:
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
        self.multiline = TERMINAL_MULTILINE[provider]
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
        self.format = TRANSCRIPT_FORMATS[provider]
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
        self.answered = {}  # ID -> (the line of `Snapshot.answered`, the choice that went out), oldest first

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
        budget = MAX_TAIL
        while budget > 0:
            start = source.tell()
            line = source.readline(MAX_TAIL + 1)
            if not line.endswith(b"\n"):
                # The end of the file, or a row that is too long to be a message: pass over it once it is whole.
                if len(line) > MAX_TAIL:
                    while line and not line.endswith(b"\n"):
                        line = source.readline(MAX_TAIL + 1)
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
                    sent.see(row, self.provider, event_id(info, step), self.followed)
                    if before != (sent.entry, sent.queued, sent.taken_back) and row.get("operation") != "popAll":
                        break

    def followed_words(self):
        """What the page needs: which of its messages were taken back, and which entry shows which message."""
        words = {"taken_back": [sent.message_id for sent in self.followed if sent.taken_back],
                 "sent_as": {sent.entry: sent.message_id for sent in self.followed if sent.entry is not None}}
        return {key: value for key, value in words.items() if value}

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
                can_send = gate.get("ready") is True
                self.pictures = gate.get("pictures") is True
                self.files = gate.get("files") is True
                phase = gate.get("phase") if gate.get("phase") in ("idle", "busy") else None
                stop = self.stop_token(gate, phase) if self.registered_input else None
                self.check_receipt_deadline(phase)
                if can_send:
                    if gate.get("reason") == "dialog" or (stop and gate.get("question") is True):
                        # It blocks nothing: a message still sends, and the question stays open. A question
                        # with a Stop to offer is named also when the word of its screen is `busy`.
                        status = "A question is open in the terminal."
                    elif gate.get("attached") is True and phase != "busy":
                        status = PICTURE_LEFT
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

    def permission_requests(self, gate):
        """The pending cards of this snapshot. `gate` is the status of the send gate, or None when it gave none. With no
        list there are no cards, and what is known of the shown requests stays for the next look."""
        if gate is None or not self.supports_approvals or not self.registered_input:
            return []
        now = time.time()
        # A request that was shown can have ended after the owner or the producer went, so the list is asked then too.
        if (gate.get("permissions") is not True and not self.asked
                and not any(line["word"] == "unsure" and now - line["at"] < UNSURE_SECONDS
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
        for entry in entries:
            parsed = permission_card(entry, self.provider)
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
        while (len(self.answered) > MAX_ANSWERED_LINES
               or sum(len(part["text"]) for kept, _ in self.answered.values()
                      for part in kept["parts"]) > MAX_ANSWERED_TEXT):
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
        recorded = recorded_time(row.get(self.format.timestamp_key))
        context = claude_context(row) if self.provider == "claude" else {}
        if (self.provider == "claude" and row.get("type") == "system"
                and row.get("subtype") == "turn_duration" and not claude_hidden(row)):
            milliseconds = row.get("durationMs")
            known = type(milliseconds) in (int, float) and 0 <= milliseconds <= 2**53 - 1
            return recorded, TURN_DURATION, milliseconds / 1000 if known else None, context, None
        proof = picture_record(row) if self.provider == "claude" else None
        if self.provider == "gemini" and info is not None and row.get("media") and (message := gemini_message_id(self.path, row, info)):
            # It names the message and proves nothing: only the gate can compare the copies.
            proof = PicturePrompt(None, None, message, "", 0, None)
        rows = [item._replace(text=mask_text(item.text)) if item.kind in ("tool", "notice") else item
                for item in self.format.display(row)]
        return recorded, self.format.step(row, offset), rows, context, proof

    def history(self, source, info, end, *, paging=False, before=None):
        cutoff = time.time() - 2 * 60 * 60
        week = time.time() - HISTORY_SECONDS
        newest_first = []
        self.picture_messages = {}
        records = []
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
                    self.picture_evidence = proofs(records[::-1])
                    newest_first.reverse()
                    return newest_first, cursor if recorded is not None and recorded >= week else None
                seen.add((step, index))
                event = {"id": event_id(info, step, index), "kind": entry.kind,
                         "role": entry.role, "text": entry.text}
                if isinstance(proof, PicturePrompt) and (entry.role == "user" or entry.text == PICTURE_NOTICE):
                    self.picture_messages[event["id"]] = proof.message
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
        self.picture_evidence = proofs(records[::-1])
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
        source, info = open_transcript(self.path, self.owner_uid)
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
                return self.exchange({"type": "send_pictures", "transcript": self.generation, "text": message,
                                      "owner_generation": self.owner_generation, "submission": submission,
                                      "pictures": headers}, timeout=9, body=body)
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
        else:
            raise ValueError("The operator input gate did not accept the message")
        if message_id:
            if all(sent.over for sent in self.followed):
                self.follow_from = info.st_size if info is not None else 0
            self.followed = [*self.followed[1 - MAX_FOLLOWED:], SentMessage(message_id, message, sent_at,
                                                                               queued=result.get("queued") is True)]
        return self.delivery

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
            limit = {"permission_list": MAX_PERMISSION_LIST, "put_file": MAX_FILE_REPLY}.get(request["type"],
                                                                                         MAX_GATE_REPLY)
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
