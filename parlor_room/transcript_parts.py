"""Provider transcript formats: Claude and Gemini row parsing, display rows, and receipt matching."""

import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Literal, NamedTuple
from urllib.parse import unquote
from uuid import UUID

from . import files
from . import pictures as media
from .masking import mask_text
from .messages import display_text
from .snapshot import (SHORTENED, diff_counts, file_changes, line_count, session_context, shown_answer,
                       transcript_detail)


# The signs that Claude puts before the text of a prompt with pictures.
PICTURE_SIGNS = re.compile(r"\s*(?:\[Image #\d+\]\s*)+")
PICTURE_NOTICE = "Image not shown"
MAX_TEXT = 6000
RECEIPT_CLOCK_MARGIN = 2
# The jump of a wall clock that a receipt may still survive: when the clock at the look is behind the send, the
# record may read at most this far below the send. A record below that proves nothing, even under a jump.
RECEIPT_CLOCK_STEP = 120

CLAUDE_NON_OPERATOR_PREFIXES = (
    "<system-reminder>", "<local-command-caveat>", "<local-command-stdout>",
    "<local-command-stderr>", "<command-name>", "<command-message>", "<hook-output>",
    "<hook-context>", "<task-notification>", "<synthetic>",
)
# What Claude Code writes into the transcript when a person interrupts a turn.
CLAUDE_INTERRUPTS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
# Claude Code marks a long paste, or one of several lines, for the model. The marks are not a part of the message.
CLAUDE_PASTE = re.compile(r'<pasted_content id="([^"<>]*)">\n(.*?)\n</pasted_content id="\1">', re.DOTALL)

# The rows of Antigravity that hold the answer of a tool. Newer versions write GENERIC for all of them. Other kinds are its own
# notes: checkpoints, memory, messages of the system. They are not shown.
GEMINI_TOOLS = frozenset("""GENERIC RUN_COMMAND SHELL_EXEC COMMAND_STATUS SEND_COMMAND_INPUT READ_TERMINAL VIEW_FILE VIEW_FILE_OUTLINE
    VIEW_CODE_ITEM VIEW_CONTENT_CHUNK LIST_DIRECTORY GREP_SEARCH FIND CODE_SEARCH CODE_ACTION FILE_CHANGE MOVE DELETE_DIRECTORY
    SEARCH_WEB READ_URL_CONTENT MCP_TOOL INVOKE_SUBAGENT GENERATE_IMAGE READ_RESOURCE LIST_RESOURCES TOOL_SEARCH""".split())
GEMINI_ENDED = {"DONE": "Tool result", "ERROR": "Tool failed", "CANCELED": "Tool canceled", "INTERRUPTED": "Tool canceled",
                "HALTED": "Tool canceled"}
# The first lines of each answer: when the tool started and ended. The page shows the time of the step itself.
GEMINI_TIMES = re.compile(r"(?:(?:Created|Completed) At: [^\n]*(?:\n|\Z))+")


def _at(name, default):
    """Look up `name` on `parlor_room.transcript` so patches there take effect."""
    module = sys.modules.get(f"{__package__}.transcript")
    return getattr(module, name, default) if module is not None else default


def text(value):
    return display_text(value, _at("MAX_TEXT", MAX_TEXT))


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
    # Only from Codex: the phase of an agent's message, and which copy of a message or step the row is, for
    # `same_copy`: `(from an item_completed event, item ID, client ID, thread ID, turn ID)`.
    phase: str | None = None
    copy: tuple | None = None


def claude_typed(value):
    """The text as the person sent it."""
    return CLAUDE_PASTE.sub(lambda found: found[2], value) if isinstance(value, str) else value


def claude_text_event(role, body):
    if role == "user":
        body = claude_typed(body)
    if role == "user" and claude_notice_text(body):
        # Masked before the cut: a token shape that the cut divides is no longer a whole one.
        return [DisplayRow("notice", "system", text(_at("mask_text", mask_text)(body)))]
    if role != "user" or claude_operator_text(body):
        return [DisplayRow("message", role, shown_answer(body, _at("MAX_TEXT", MAX_TEXT)))]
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


def named_prompt(row):
    """The words and the picture names of a user message that only names the pictures of the helper, or None.

    The record has no image block and no `[Image #N]` marker: the message is the text, and every line that names a
    picture of the helper is one of them, in the order in which they were attached. Claude Code puts line ends around
    a text that it records as pasted, so the marks go away before the last line is read."""
    queued = claude_queued(row)
    if queued is not None and queued[0] == "human":
        body = queued[1]
    elif (row.get("type") == "user" and not claude_peer(row) and isinstance(row.get("message"), dict)
          and row["message"].get("role") == "user"):
        content = row["message"].get("content")
        if isinstance(content, str):
            body = content
        elif isinstance(content, list):
            body = "\n".join(block["text"] for block in content
                             if isinstance(block, dict) and block.get("type") == "text"
                             and isinstance(block.get("text"), str))
        else:
            return None
    else:
        return None
    found = files.attached(claude_typed(body).strip()) if isinstance(body, str) else None
    if found is None:
        return None
    question, names = found
    return question, len(names), list(names)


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
    if data is None:
        # A message that only names the pictures of the helper is a message of its own: no image block, and no
        # marker of one. The names go in the order of the attachments, as the send bound them.
        data = named_prompt(row)
    if data is None or claude_hidden(row):
        return None
    body, count, paths = data
    attachment = row.get("attachment")
    value = attachment.get("source_uuid") if isinstance(attachment, dict) else None
    value = value or row.get("uuid")
    if media.is_name(value):
        return PicturePrompt(prompt, None if paths is None else media.names(paths), value, media.digest(body), count,
                             _at("recorded_time", recorded_time)(row.get("timestamp")))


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
        return [DisplayRow("message", "user", shown_answer(taken_in, _at("MAX_TEXT", MAX_TEXT)), mid_turn=True)]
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
    max_text = _at("MAX_TEXT", MAX_TEXT)
    source, kind = row.get("source"), row.get("type")
    user = gemini_user_text(row)
    user = shown_answer(user, max_text) if user is not None else gemini_cut_prompt(row)
    if user is not None:
        pictures = [DisplayRow("notice", "system", PICTURE_NOTICE)] if gemini_pictures(row) else []
        return [DisplayRow("message", "user", user), *pictures]
    if source == "MODEL" and kind == "PLANNER_RESPONSE":
        content = row["content"] if isinstance(row.get("content"), str) else ""
        body = shown_answer(content, max_text, cut=gemini_shortened(row, "content"))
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
    # A format whose records carry their own time, turn marks and session fields reads the whole record here: Codex.
    record: Callable | None = None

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
    margin = _at("RECEIPT_CLOCK_MARGIN", RECEIPT_CLOCK_MARGIN)
    recorded = _at("recorded_time", recorded_time)(row.get(TRANSCRIPT_FORMATS[provider].timestamp_key))
    now = time.time()
    # Only a clock that reads behind the send shows a step back. A small one moves both bounds; with a larger one, or
    # once the clock has caught up with the send, both bounds stay strict.
    step = RECEIPT_CLOCK_STEP if 0 < sent_at - now <= RECEIPT_CLOCK_STEP else 0
    return recorded is None or sent_at - margin - step <= recorded <= (sent_at if step else now) + margin


# The rows of a Codex rollout file. `transcript_more.codex_record` reads one record with them. The format is not in
# TRANSCRIPT_FORMATS: the sessions and the registry take the providers of a terminal from that table.
COMPACTED = "Context compacted"
# What Codex writes for the model in the place of the person: the frames of its context and the notes of a folder.
CODEX_CONTEXT = re.compile(r"\s*(?:<[a-z_]+[ >]|# AGENTS\.md)")
CODEX_ROLES = {"UserMessage": "user", "AgentMessage": "assistant"}
CODEX_STEPS = {"CommandExecution": "Command", "McpToolCall": "Tool call", "FileChange": "File change"}
# The items that show as one quiet line. Their path is never read, and the line holds no data of a picture.
CODEX_MARKS = {"ImageView": "Image viewed", "ImageGeneration": "Picture made", "Extension": "File saved",
               "ContextCompaction": COMPACTED}
CODEX_PICTURE = "image_gen.generation"  # The kind of an extension that makes a picture.
# How many rows wait for their other copy at a time, and for how many cursors they are kept.
MAX_LOOSE = 32


def codex_seconds(value, scale=1):
    """A whole number of a rollout as seconds, or None."""
    return value / scale if type(value) is int and 0 <= value <= 2**53 - 1 else None


def codex_command(value):
    """A command as one line: a rollout holds it as a text or as a list of words."""
    return " ".join(value) if isinstance(value, list) and all(isinstance(part, str) for part in value) else value


def codex_context(payload):
    """The settings of a `turn_context` record. None stands for a value that the page cannot show: it still ends the
    older value."""
    def word(value):
        if isinstance(value, dict):
            value = next((value[key] for key in ("type", "mode", "id", "name") if isinstance(value.get(key), str)), None)
        return value if isinstance(value, str) and session_context({"model": value}) else None
    profile = payload.get("active_permission_profile", payload.get("permission_profile"))
    return {"model": word(payload.get("model")), "effort": word(payload.get("effort")),
            "approval": word(payload.get("approval_policy")), "permission_mode": word(profile),
            "sandbox": word(payload.get("sandbox_policy"))}


def codex_ids(item, around):
    """The item, client, thread and turn ID that a copy names, in the order of `DisplayRow.copy`."""
    found = [item.get(key, around.get(key)) for key in ("id", "client_id", "thread_id", "turn_id")]
    return tuple(value if isinstance(value, str) and value else None for value in found)


def codex_message(role, content, copy, phase=None):
    """The rows of a message: its text, and one quiet line for its pictures. Of a `response_item` the text that Codex
    wrote for the model is left out."""
    parts = [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []
    kinds = [str(part.get("type")).lower() for part in parts]
    texts = [part["text"] for part, kind in zip(parts, kinds)
             if kind.endswith("text") and isinstance(part.get("text"), str)
             and (copy[0] or role != "user" or not CODEX_CONTEXT.match(part["text"]))]
    body = shown_answer("\n".join(texts), _at("MAX_TEXT", MAX_TEXT))
    phase = phase if phase in ("commentary", "final_answer") else None
    rows = [DisplayRow("message", role, body, phase=phase, copy=copy)] if body else []
    if any("image" in kind for kind in kinds):
        rows.append(DisplayRow("notice", "system", PICTURE_NOTICE, copy=copy))
    return rows


def codex_tool(label, body, copy, status=None, code=None, diff=None):
    """One step without what it printed: its command, tool or files, masked. The label keeps a status that is no
    success and an exit code that is not 0."""
    stopped = status in ("failed", "declined")
    if stopped:
        label = f"Tool {status}: {label}"
    if type(code) is int and code:
        label = f"{label}, exit code {code}"
    body = _at("mask_text", mask_text)(transcript_detail(body))
    return DisplayRow("tool", "system", body or label, label if body else "", call_id=copy[1],
                      failed=stopped or type(code) is int and code != 0, changes=diff, copy=copy)


def codex_step(kind, item, copy):
    """The step of a finished command, MCP call or file change. The counts of a file change are those of its diffs;
    with a diff that has none, no count is set."""
    status, diff = item.get("status"), None
    if kind == "CommandExecution":
        body = codex_command(item.get("command"))
    elif kind == "McpToolCall":
        body = ".".join(part for part in (item.get("server"), item.get("tool")) if isinstance(part, str))
    else:
        changes = item.get("changes") if isinstance(item.get("changes"), dict) else {}
        body = "\n".join(changes)
        counts = [diff_counts(change["unified_diff"]) if isinstance(change, dict)
                  and isinstance(change.get("unified_diff"), str) else None for change in changes.values()]
        if all(counts) and status in (None, "completed"):
            diff = file_changes([(path, *count) for path, count in zip(changes, counts)])
    return codex_tool(CODEX_STEPS[kind], body, copy, status, item.get("exit_code"), diff)


def codex_call(payload):
    """The step of an older `function_call` or `custom_tool_call` record, known by its name and its call ID. Of its
    arguments only a command is shown."""
    name, call = payload.get("name"), payload.get("call_id")
    if not isinstance(name, str) or not isinstance(call, str) or not name or not call:
        return []
    copy = (False, call, None, None, None)
    if name == "view_image":
        return [DisplayRow("notice", "system", CODEX_MARKS["ImageView"], copy=copy)]
    inputs = gemini_argument(payload.get("arguments"))
    command = codex_command(inputs.get("command", inputs.get("cmd"))) if isinstance(inputs, dict) else None
    return [codex_tool("Command" if command else "Tool call", command or name, copy)]


# The choice of the items in `codex_makes` and `codex_made`, and the cut of a data address, are adapted from
# `image_generation_items`, `collect_generated_images` and `_inline_result`.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/uploads.py
# Revision: d4751b91d30e
# License: MIT, its full text is in NOTICE.
# Copyright (c) 2026 Yoav Mor
# Copyright (c) 2026 The Backshop
# Changed: the older item type counts too, and the saved file is never opened: only the bytes in the record are used.

def codex_makes(item):
    """True for the item of a picture that Codex made: a type of its own, or an extension (seen in 0.180.0)."""
    return item.get("type") == "ImageGeneration" or (
        item.get("type") == "Extension" and item.get("kind") == CODEX_PICTURE)


def codex_made(item):
    """Return the inline picture for a completed item. The old form can omit the status."""
    if not codex_makes(item):
        return None
    default_status = "completed" if item["type"] == "ImageGeneration" else None
    if item.get("status", default_status) != "completed" or item.get("failure"):
        return None
    result = item.get("result")
    if not isinstance(result, str):
        return None
    return (result.split(",", 1)[-1] if result.startswith("data:") else result) or None


def codex_item(payload):
    """The rows of an `item_completed` event: a message with its phase, a step, or a quiet line. Every other kind of
    item has no row. An extension shows only when it made a picture or saved something."""
    item = payload.get("item")
    kind = item.get("type") if isinstance(item, dict) else None
    if not isinstance(kind, str):
        return []
    copy = (True, *codex_ids(item, payload))
    if kind in CODEX_ROLES:
        return codex_message(CODEX_ROLES[kind], item.get("content"), copy, item.get("phase"))
    if kind in CODEX_STEPS:
        return [codex_step(kind, item, copy)]
    if codex_makes(item):
        return [DisplayRow("notice", "system", CODEX_MARKS["ImageGeneration"], copy=copy)]
    if kind in CODEX_MARKS and (kind != "Extension" or item.get("saved_path") or item.get("savedPath")):
        return [DisplayRow("notice", "system", CODEX_MARKS[kind], copy=copy)]
    return []


def same_copy(mine, theirs):
    """True when two rows of Codex are the two copies of one message or step: one from an `item_completed` event and
    one from a `response_item`. The thread and the turn agree where both name them. The item or the client ID
    decides where both name one; without them the kind, the role and the text do."""
    if mine.copy[0] == theirs.copy[0] or (mine.kind == "message") != (theirs.kind == "message"):
        return False
    names = [one == other for one, other in zip(mine.copy[1:3], theirs.copy[1:3]) if one and other]
    turns = [one == other for one, other in zip(mine.copy[3:], theirs.copy[3:]) if one and other]
    return all(turns) and (all(names) if names else mine[:3] == theirs[:3])


def settle_copy(copies, entry, event):
    """Whether this row of Codex is shown. `copies` are the rows of the turn that wait for their other copy, each
    with its event, or with None when a newer page showed it. The other copy of a waiting row is not shown again;
    the copy from an `item_completed` event gives its content to the event of this pass that shows the other one."""
    for place, (other, shown) in enumerate(copies):
        if same_copy(entry, other):
            del copies[place]
            if entry.copy[0] and shown is not None:
                shown.update(event)
            return False
    copies.append((entry, event))
    del copies[:-MAX_LOOSE]
    return True
