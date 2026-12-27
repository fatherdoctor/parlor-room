"""Use an existing Codex app-server over a registered Unix socket.

The protocol can queue input after the server has loaded a thread. It has no
atomic loaded-only subscription. Never use resume as a subscription request:
the server can reopen an unloaded thread if the owner disconnects in the gap.
An owner-side connection that forwards live events can supply approval prompts.
"""

import base64
import hashlib
import json
import math
import os
import secrets
import socket
import struct
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path

from . import client_version, pictures
from .local_socket import peer_uid
from .masking import mask_text
from .snapshot import (QueuedEntry, Snapshot, TurnControls, diff_counts, file_changes, line_count, session_context,
                       shown_answer, transcript_detail)
from .messages import MAX_MESSAGE, MAX_TEXT, approval_field, display_text, validate_message


MAX_FRAME = 4 * 1024 * 1024
MAX_EVENTS = 80
# The page size of a history read and the smaller pages to ask for when one page does not fit a frame.
PAGE_LIMITS = (40, 10, 1)
# One item that no page can carry, as a short line at its place in the history. The line has the ID of the item when
# the app-server tells it (`TOO_LARGE_TYPE`, a type of this module only), else one that starts with `TOO_LARGE_ID`.
TOO_LARGE_TYPE = "tooLargeToShow"
TOO_LARGE_ID = "picture-too-large"
TOO_LARGE_TEXT = "A picture that is too large to show here"


class FrameTooLarge(ConnectionError):
    """The app-server sent one frame of more than `MAX_FRAME` bytes."""


# One place of a history page that no frame can carry. It is not a row of the app-server.
TOO_LARGE = object()
WEBSOCKET_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
TOOLS = {"commandExecution": "Command", "fileChange": "File change", "mcpToolCall": "Tool call",
         "dynamicToolCall": "Tool call", "webSearch": "Web search"}


@dataclass(frozen=True)
class TurnTiming:
    started_at: int | None = None
    duration_seconds: float | None = None
    pending: bool = False


def turn_timing(turn, *, pending=False):
    started, completed = turn.get("startedAt"), turn.get("completedAt")
    started = started if type(started) is int and 0 < started <= (1 << 53) - 1 else None
    duration = None
    if (turn.get("status") == "completed" and started is not None
            and type(completed) is int and started <= completed <= (1 << 53) - 1):
        milliseconds = turn.get("durationMs")
        if type(milliseconds) is int and 0 <= milliseconds <= (1 << 53) - 1:
            duration = milliseconds / 1000
        else:
            duration = completed - started
    return TurnTiming(started, duration, pending or turn.get("status") == "inProgress")


def item_clock(*sources):
    """The first time that the app-server itself gives for an item, in seconds, or None. An item or its notification
    has it; an older server and an item whose time was not recorded have none."""
    for source in sources:
        for key in ("startedAtMs", "completedAtMs"):
            stamp = source.get(key)
            if type(stamp) is int and 0 < stamp <= (1 << 53) - 1:
                return stamp / 1000
    return None


def reply_item(raw):
    return (isinstance(raw, dict) and raw.get("type") == "agentMessage"
            and raw.get("phase") in (None, "final_answer")
            and isinstance(raw.get("text"), str) and bool(display_text(raw["text"])))


def display_events(events, times, newer_replies=()):
    seen = set(newer_replies)
    result = []
    for row in reversed(list(events.values())):
        event = row.copy()
        if event.pop("_reply", False):
            turn_id = event.get("turn_id")
            timing = times.get(turn_id, TurnTiming())
            if turn_id not in seen and timing.duration_seconds is not None:
                event["duration_seconds"] = timing.duration_seconds
            seen.add(turn_id)
        result.append(event)
    result.reverse()
    return result


def tool_detail(item, kind):
    if kind == "commandExecution":
        parts = (item.get("command"), item.get("aggregatedOutput"))
    elif kind == "fileChange":
        changes = item.get("changes")
        parts = (change.get(key) for change in changes if isinstance(change, dict)
                 for key in ("path", "diff")) if isinstance(changes, list) else ()
    elif kind == "mcpToolCall":
        result, error = item.get("result"), item.get("error")
        parts = (item.get("tool"),
                 transcript_detail(result.get("content")) if isinstance(result, dict) else None,
                 error.get("message") if isinstance(error, dict) else None)
    elif kind == "dynamicToolCall":
        parts = (item.get("tool"), transcript_detail(item.get("contentItems"), "inputText"))
    else:
        parts = (item.get("query"),)
    # Mask the cleaned text: a control character inside a token must not hide its shape.
    return mask_text(transcript_detail("\n".join(part for part in parts if isinstance(part, str) and part)))


def change_row(change):
    """The (path, added, removed) of one file of a `fileChange` item, or None."""
    if not isinstance(change, dict) or not isinstance(change.get("diff"), str):
        return None
    kind, diff = change.get("kind"), change["diff"]
    word = kind.get("type") if isinstance(kind, dict) else None
    counts = diff_counts(diff)
    # Without a hunk, an addition or deletion carries the full text of the file.
    if counts is None:
        if word == "add":
            counts = line_count(diff), 0
        elif word == "delete":
            counts = 0, line_count(diff)
    return counts and (change.get("path"), *counts)


def item_diff(item):
    """The diff fields of an event for a finished `fileChange` item, and {} for every other item."""
    if item.get("type") != "fileChange" or item.get("status") != "completed":
        return {}
    changes = item.get("changes")
    rows = [change_row(change) for change in changes] if isinstance(changes, list) else []
    found = file_changes(rows) if all(rows) else None
    return {"changes": found} if found else {"diff_unavailable": True}


def keep_diff(event, other):
    """Give this event the diff fields of another copy of the same item when that copy knows more. A list of counts
    is more than the mark that there is none. A failed item gets nothing."""
    if event["kind"] != "tool" or event.get("failed") or "changes" in event:
        return
    if "changes" in other:
        event.pop("diff_unavailable", None)
        event["changes"] = other["changes"]
    elif "diff_unavailable" in other:
        event["diff_unavailable"] = True


def step_past(cursor):
    """The cursor just past the one item at `cursor`, or None when the cursor names no place to step from. This is
    for a server that gives nothing about an item too large (`CodexAdapter._past_large`) and whose cursors are counts
    of items. The start has no cursor, so its step is a guess that the server can refuse."""
    if cursor is None:
        return "1"
    if isinstance(cursor, str) and cursor.isdigit():
        return str(int(cursor) + 1)
    return None


def large_row(row):
    """The history row of an item that is too large to show: its place and its turn, without its content."""
    item = row.get("item") if isinstance(row, dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return TOO_LARGE
    return {"turnId": row.get("turnId"), "item": {"id": item["id"], "type": TOO_LARGE_TYPE}}


# Seconds without a new try after the list of models did not come.
MODELS_RETRY = 600


class CodexRejected(RuntimeError):
    """The server explicitly rejected a known request."""


class UnixWebSocket:
    """The app-server's local JSON-RPC transport, with bounded reads."""

    def __init__(self, path, owner_uid=None):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.buffer = bytearray()
        try:
            self.socket.settimeout(4)
            self.socket.connect(path)
            if peer_uid(self.socket) != (os.geteuid() if owner_uid is None else owner_uid):
                raise ConnectionError("The Codex socket belongs to a different user")
            self._upgrade(time.monotonic() + 4)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.socket.close()

    def _read(self, size, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("App-server response timed out")
        self.socket.settimeout(remaining)
        data = self.socket.recv(size)
        if not data:
            raise ConnectionError("App-server connection closed")
        return data

    def _take(self, size, deadline):
        while len(self.buffer) < size:
            self.buffer.extend(self._read(min(size - len(self.buffer), 65_536), deadline))
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def _upgrade(self, deadline):
        key = base64.b64encode(secrets.token_bytes(16))
        self.socket.sendall(
            b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + key + b"\r\n\r\n"
        )
        while (end := self.buffer.find(b"\r\n\r\n")) < 0:
            if len(self.buffer) >= 16_384:
                raise ConnectionError("App-server upgrade header exceeded its limit")
            self.buffer.extend(self._read(1024, deadline))
        head = self._take(end + 4, deadline).split(b"\r\n")
        if head[0].split()[:2] != [b"HTTP/1.1", b"101"]:
            raise ConnectionError("App-server refused the WebSocket upgrade")
        headers = {}
        for row in head[1:-2]:
            name, separator, value = row.partition(b":")
            if not separator or name.lower() in headers:
                raise ConnectionError("Invalid app-server upgrade header")
            headers[name.lower()] = value.strip()
        expected = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
        connection_tokens = headers.get(b"connection", b"").lower().split(b",")
        if (headers.get(b"upgrade", b"").lower() != b"websocket"
                or b"upgrade" not in [token.strip() for token in connection_tokens]
                or headers.get(b"sec-websocket-accept") != expected):
            raise ConnectionError("App-server did not acknowledge the WebSocket upgrade")

    def _send_frame(self, opcode, data):
        length = len(data)
        if length < 126:
            size = bytes((0x80 | length,))
        elif length < 65_536:
            size = b"\xfe" + struct.pack("!H", length)
        else:
            size = b"\xff" + struct.pack("!Q", length)
        mask = secrets.token_bytes(4)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(data))
        self.socket.settimeout(4)
        self.socket.sendall(bytes((0x80 | opcode,)) + size + mask + masked)

    def send(self, message):
        self._send_frame(1, json.dumps(message, separators=(",", ":")).encode())

    def receive(self, deadline):
        parts = bytearray()
        fragmented = False
        while True:
            first, second = self._take(2, deadline)
            final = bool(first & 128)
            opcode = first & 15
            length = second & 127
            if first & 0x70 or second & 128:
                raise ConnectionError("Invalid frame from app-server")
            if length in (126, 127):
                length = int.from_bytes(self._take(2 if length == 126 else 8, deadline), "big")
            if length > MAX_FRAME - len(parts):
                raise FrameTooLarge("App-server frame exceeded its limit")
            if opcode >= 8 and (not final or length > 125):
                raise ConnectionError("App-server frame exceeded its limit")
            data = self._take(length, deadline)
            if opcode == 8:
                raise ConnectionError("App-server closed the WebSocket")
            if opcode == 9:
                self._send_frame(10, data)
                continue
            if opcode == 10:
                continue
            if opcode != (0 if fragmented else 1):
                raise ConnectionError("Unexpected app-server frame")
            parts.extend(data)
            if final:
                message = json.loads(parts)
                if not isinstance(message, dict):
                    raise ConnectionError("Invalid app-server JSON-RPC message")
                return message
            fragmented = True


class CodexAdapter:
    multiline = True
    queued_input = True
    supports_approvals = True
    supports_settings = True

    def __init__(self, socket_path, thread_id, allow_send=False, allow_approvals=False, owner_uid=None,
                 allow_controls=False):
        if not Path(socket_path).is_absolute() or not isinstance(thread_id, str) or not thread_id.strip():
            raise ValueError("The Codex adapter requires an absolute socket path and registered thread")
        if owner_uid is not None and (type(owner_uid) is not int or owner_uid <= 0):
            raise ValueError("Configure the Codex owner's unprivileged UID")
        self.owner_uid = owner_uid
        self.socket_path = str(socket_path)
        self.thread_id = thread_id
        self.allow_send = allow_send
        self.pictures = allow_send and hasattr(os, "geteuid") and owner_uid in (None, os.geteuid())
        self.picture_evidence = {}
        self.generated = {}
        self.save_generated = None
        self.allow_approvals = allow_approvals
        self.allow_controls = allow_controls and allow_send
        self._targets = {}
        self._queue_targets = {}
        self._models = None
        self._models_after = 0  # Kept across reconnects, so that a list that hangs does not hang again at once.
        self._lock = threading.Lock()
        self._ws = None
        self._next_request = 0
        self._generation = None
        self._events = OrderedDict()
        self._live = OrderedDict()
        self._turn_times = {}
        # Kept across reconnects on purpose: item ids belong to the one registered thread.
        self._received = OrderedDict()
        # The diff fields of the live file changes by (turn, item), kept the same way: the live copy itself goes away
        # when the history has the item, and the history copy can lack them.
        self._diffs = OrderedDict()
        self._changes = OrderedDict()
        self._pending = {}
        self._turn_id = None
        self._context = {}  # The model and the effort of the last `thread/read`, for `Snapshot.context`.
        self._resolved = deque(maxlen=128)
        # Set by `_drop`: the next connect keeps the generation, for a recovery from a frame over the limit.
        self._reopen = False

    def _disconnect(self):
        if self._ws is not None:
            self._ws.close()
        self._ws = None
        self._generation = None
        self._live.clear()
        self._events.clear()
        self._turn_times.clear()
        self._changes.clear()
        self._pending.clear()
        self._turn_id = None
        self._context = {}
        self._resolved.clear()
        self._models = None
        self._targets.clear()
        self._queue_targets.clear()

    def close(self):
        with self._lock:
            self._disconnect()

    def _open(self):
        return UnixWebSocket(self.socket_path, owner_uid=self.owner_uid)

    def _connect(self):
        if self._ws is None:
            reopen = self._reopen
            self._reopen = False
            self._ws = self._open()
            if not reopen or self._generation is None:
                self._generation = secrets.token_hex(16)
            self._call("initialize", {
                "clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": client_version()},
                "capabilities": {"experimentalApi": True},
            }, check_connection=False)
            self._ws.send({"method": "initialized"})

    def _drop(self):
        """Close the connection but keep the loaded thread: a frame over the limit ends the connection alone. The
        next connect opens again and keeps the generation, so a read the page started still belongs to this
        conversation, and the live events stay."""
        if self._ws is not None:
            self._ws.close()
        self._ws = None
        self._reopen = True

    def _keep_view(self, generation, events):
        """After a failed read of the history: when it closed the connection, the next connect still belongs to this
        conversation, and `events` stay to be shown. A new generation would make the text in the message box an old
        draft at each failed read."""
        if self._ws is None and generation is not None:
            self._generation = generation
            self._events = OrderedDict(events)
            self._reopen = True

    def _call(self, method, params, *, check_connection=True):
        try:
            if check_connection:
                self._connect()
            self._next_request += 1
            request_id = self._next_request
            self._ws.send({"id": request_id, "method": method, "params": params})
            deadline = time.monotonic() + 5
            while True:
                message = self._ws.receive(deadline)
                if "method" in message:
                    self._event(message)
                elif type(message.get("id")) is int and message["id"] == request_id:
                    if "error" in message:
                        raise CodexRejected(f"Codex rejected {method}")
                    if not isinstance(message.get("result"), dict):
                        raise ConnectionError("Invalid result from app-server")
                    return message["result"]
        except (OSError, ValueError) as exc:
            if isinstance(exc, FrameTooLarge):
                # One frame over the limit poisons the connection alone: the thread stays loaded, so the next
                # ask connects again with the same generation and the live events.
                self._drop()
            else:
                self._disconnect()
            raise RuntimeError("Could not confirm the Codex response") from exc
        except CodexRejected:
            if method == "initialize":
                self._disconnect()
            raise

    def _remember_pictures(self, raw, notice, turn_id, text, names):
        """Keep what a receipt compares. The time is that of the message, never that of this look: an old item can be
        read for the first time after a send. Without a clock of its own it counts as old as its turn, so a doubt stays
        `unsure`. An item with no time at all proves nothing."""
        clock = item_clock(raw, notice)
        if clock is None and raw["id"] in self.picture_evidence:
            return
        turn = self._turn_times.get(turn_id, TurnTiming()) if isinstance(turn_id, str) else TurnTiming()
        stamp = turn.started_at if clock is None else clock
        if stamp is not None:
            self.picture_evidence[raw["id"]] = {"hash": pictures.digest(text), "names": names, "time": stamp,
                                                "turn": turn_id}

    def _remember(self, raw, events, turn_id=None, notice=None):
        """Keep one item. `notice` is the notification that brought it, if one did."""
        if not isinstance(raw, dict):
            return
        item_id, item_type = raw.get("id"), raw.get("type")
        if not isinstance(item_id, str) or len(item_id) > 256 or not isinstance(item_type, str):
            return
        role, kind = "system", "tool"
        summary = None
        direction = None
        if item_type == "userMessage":
            role, kind = "user", "message"
            content = raw.get("content")
            if not isinstance(content, list):
                return
            text = "\n".join(part["text"] for part in content
                             if isinstance(part, dict) and part.get("type") == "text"
                             and isinstance(part.get("text"), str))
            images = [part for part in content if isinstance(part, dict) and part.get("type") in ("localImage", "image")]
            if images:
                names = pictures.names([part.get("path") if part["type"] == "localImage" else None for part in images])
                if names:
                    self._remember_pictures(raw, notice or {}, turn_id, text, names)
                text = (text + "\n" if text else "") + "Image not shown"
        elif item_type == "imageGeneration":
            text = "Picture made"
            encoded = raw.get("result")
            if isinstance(encoded, str) and encoded and item_id not in self.generated:
                try:
                    data = base64.b64decode(encoded, validate=True)
                    _, clean = pictures.cleaned(data, pictures.SHOW_BYTES, "image/png")
                    if self.save_generated is not None:
                        self.save_generated(item_id, clean)
                        self.generated[item_id] = None
                    else:
                        self.generated[item_id] = pictures.issue(clean, "", self.thread_id, item_id)
                except (ValueError, OSError, pictures.Refusal):
                    pass
        elif item_type == TOO_LARGE_TYPE:
            kind, text = "notice", TOO_LARGE_TEXT
        elif item_type == "agentMessage":
            role, kind, text = "assistant", "message", raw.get("text")
        elif item_type in TOOLS:
            label = TOOLS[item_type]
            if raw.get("status") in ("declined", "failed"):
                label = f"Tool {raw['status']}: {label}"
            text = tool_detail(raw, item_type)
            summary = label if text else None
            text = text or label
        elif item_type == "collabAgentToolCall" and raw.get("tool") in ("sendInput", "sendMessage", "followupTask"):
            kind, summary = "peer", "Peer message"
            sender, receivers = raw.get("senderThreadId"), raw.get("receiverThreadIds")
            if sender == self.thread_id or (sender is None and receivers is None):
                direction = "sent"
            elif isinstance(receivers, list) and self.thread_id in receivers and raw.get("status") == "completed":
                direction = "received"
            else:
                return
            text = transcript_detail(raw.get("prompt")) if isinstance(raw.get("prompt"), str) else ""
        else:
            return
        if isinstance(text, str) and text:
            event = {"id": item_id, "kind": kind, "role": role,
                     "text": shown_answer(text, MAX_TEXT) if kind == "message" else text}
            if summary:
                event["summary"] = summary
            if direction:
                event["direction"] = direction
            if kind == "tool" and raw.get("status") in ("declined", "failed"):
                event["failed"] = True
            if role == "assistant":
                event["_reply"] = reply_item(raw)
            event.update(self._event_time(item_id, turn_id, events))
            if isinstance(turn_id, str):
                event["turn_id"] = turn_id
            if diff := item_diff(raw):
                event.update(diff)
                if events is self._live:
                    keep_diff(event, self._diffs.pop((event.get("turn_id"), item_id), {}))
                    self._diffs[event.get("turn_id"), item_id] = {key: event[key] for key in ("changes", "diff_unavailable")
                                                                  if key in event}
                    if len(self._diffs) > 2 * MAX_EVENTS:
                        self._diffs.popitem(last=False)
            events[item_id] = event
            if events is self._live and len(events) > MAX_EVENTS:
                events.popitem(last=False)

    def _event_time(self, item_id, turn_id, events):
        # This is for the page only, never for a receipt (`item_clock`).
        # A live item is stamped once, when the bridge first receives it, and that stamp outlives snapshots and reconnects; otherwise every step of a long turn would show the turn
        # start. Only a row known from history alone falls back to its turn start.
        if events is self._live and item_id not in self._received:
            self._received[item_id] = int(time.time())
            if len(self._received) > 2 * MAX_EVENTS:
                self._received.popitem(last=False)
        if item_id in self._received:
            return {"timestamp": self._received[item_id], "time_source": "received"}
        stamp = self._turn_times.get(turn_id, TurnTiming()).started_at if isinstance(turn_id, str) else None
        if stamp is None:
            stamp = events.get(item_id, {}).get("timestamp")
        return {} if stamp is None else {"timestamp": stamp, "time_source": "turn_start"}

    def _remember_changes(self, item_id, changes):
        self._changes.pop(item_id, None)
        if not isinstance(changes, list) or not changes:
            return
        content_length = 0
        for row in changes:
            if not isinstance(row, dict):
                return
            path, diff = row.get("path"), row.get("diff")
            if not isinstance(path, str) or not path or not isinstance(diff, str) or not diff:
                return
            content_length += len(path) + len(diff)
            if content_length > MAX_TEXT:
                return
        detail = "Proposed file changes:\n" + json.dumps(changes, ensure_ascii=True, indent=2)
        if len(detail) <= MAX_TEXT:
            self._changes[item_id] = detail
            if len(self._changes) > MAX_EVENTS:
                self._changes.popitem(last=False)

    def _approval_summary(self, method, params):
        if method == "item/commandExecution/requestApproval":
            if any(params.get(key) for key in ("additionalPermissions", "networkApprovalContext",
                                                "proposedExecpolicyAmendment", "proposedNetworkPolicyAmendments")):
                return None
            allowed = params.get("availableDecisions")
            if allowed is not None and (not isinstance(allowed, list)
                                        or "accept" not in allowed or "decline" not in allowed):
                return None
            command = approval_field(params.get("command"), 2048)
            cwd = approval_field(params.get("cwd"), 512)
            if command and cwd:
                return f"Command: {command}\nDirectory: {cwd}"
            return None
        if params.get("grantRoot"):
            return None
        return self._changes.get((params["turnId"], params["itemId"]))

    def _event(self, message):
        method, params = message["method"], message.get("params")
        if not isinstance(method, str) or not isinstance(params, dict) or params.get("threadId") != self.thread_id:
            return
        if method in APPROVALS:
            item_id, turn_id, request_id = params.get("itemId"), params.get("turnId"), message.get("id")
            if (not self.allow_approvals or not isinstance(item_id, str) or not item_id
                    or not isinstance(turn_id, str) or turn_id != self._turn_id or type(request_id) not in (int, str)
                    or request_id in self._resolved or len(self._pending) >= 32
                    or any(row[0] == request_id for row in self._pending.values())):
                return
            summary = self._approval_summary(method, params)
            if summary is not None and len(summary) <= MAX_TEXT:
                self._pending[uuid.uuid4().hex] = (request_id, item_id, turn_id, summary)
        elif method == "serverRequest/resolved":
            request_id = params.get("requestId")
            if type(request_id) in (int, str):
                self._resolved.append(request_id)
                self._pending = {key: row for key, row in self._pending.items() if row[0] != request_id}
        elif method == "thread/closed":
            self._pending.clear()
            self._live.clear()
            self._changes.clear()
            self._turn_id = None
        elif method == "thread/status/changed":
            status = params.get("status")
            if not isinstance(status, dict) or status.get("type") != "active":
                self._pending.clear()
                self._changes.clear()
                self._turn_id = None
        elif method in {"turn/completed", "turn/started"}:
            turn = params.get("turn", {})
            if isinstance(turn, dict):
                self._remember_turn_time(turn, pending=method == "turn/started")
                if method == "turn/completed":
                    self._pending = {key: row for key, row in self._pending.items() if row[2] != turn.get("id")}
                    if turn.get("id") == self._turn_id:
                        self._changes.clear()
                        self._turn_id = None
                elif isinstance(turn.get("id"), str) and turn["id"] != self._turn_id:
                    self._pending.clear()
                    self._changes.clear()
                    self._turn_id = turn["id"]
        elif method in {"item/started", "item/completed"}:
            item = params.get("item")
            self._remember(item, self._live, params.get("turnId"), params)
            if (method == "item/started" and self._turn_id and params.get("turnId") == self._turn_id
                    and isinstance(item, dict) and item.get("type") == "fileChange" and isinstance(item.get("id"), str)):
                self._remember_changes((self._turn_id, item["id"]), item.get("changes"))
            if method == "item/completed" and isinstance(item, dict):
                self._pending = {key: row for key, row in self._pending.items() if row[1] != item.get("id")}
        elif method == "item/agentMessage/delta":
            item_id, delta = params.get("itemId"), params.get("delta")
            if isinstance(item_id, str) and isinstance(delta, str):
                existing = self._live.get(item_id, self._events.get(item_id, {}))
                phase = "commentary" if existing.get("_reply") is False else None
                self._remember({"id": item_id, "type": "agentMessage", "phase": phase,
                                "text": existing.get("text", "") + delta},
                               self._live, params.get("turnId"))

    def _status(self):
        self._context = {}
        response = self._call("thread/read", {"threadId": self.thread_id, "includeTurns": False})
        thread = response.get("thread")
        if not isinstance(thread, dict) or thread.get("id") != self.thread_id:
            self._disconnect()
            raise RuntimeError("App-server returned a different conversation")
        # No branch: `gitInfo` holds that of the moment when the thread was created. This answer has no permissions.
        self._context = session_context({"model": thread.get("model"), "effort": thread.get("reasoningEffort")})
        status = thread.get("status")
        return status.get("type") if isinstance(status, dict) else None

    def _turn_rows(self, limit):
        return self._call("thread/turns/list", {"threadId": self.thread_id, "sortDirection": "desc",
                                               "limit": limit, "itemsView": "notLoaded"}).get("data")

    def _remember_turn_time(self, row, *, pending=False):
        turn_id = row.get("id")
        if isinstance(turn_id, str):
            timing = turn_timing(row, pending=pending)
            previous = self._turn_times.get(turn_id, TurnTiming())
            self._turn_times[turn_id] = TurnTiming(timing.started_at or previous.started_at,
                                                   timing.duration_seconds, timing.pending)
            if len(self._turn_times) > 2 * MAX_EVENTS:
                self._turn_times.pop(next(iter(self._turn_times)))

    def _past_large(self, params):
        """The rows for the one item at this cursor that no frame can carry, and the cursor just past it or None.

        The app-server can give the item without the data of its pictures, and with it the item's ID, its turn and
        the next cursor, whatever the form of its cursors. An older server ignores or refuses `deferImages`, and an
        item can be large without a picture: then only a cursor that is a count can be stepped."""
        try:
            result = self._call("thread/items/list", {**params, "limit": 1, "deferImages": True})
        except RuntimeError as exc:
            if not isinstance(exc, CodexRejected) and not isinstance(exc.__cause__, FrameTooLarge):
                raise
            return [TOO_LARGE], step_past(params.get("cursor"))
        rows, cursor = result.get("data"), result.get("nextCursor")
        if not isinstance(rows, list):
            raise RuntimeError("App-server returned an invalid history page")
        return [large_row(row) for row in rows], cursor if isinstance(cursor, str) and cursor else None

    def _pages(self, method, **options):
        params = {"threadId": self.thread_id, "sortDirection": "desc", "limit": PAGE_LIMITS[0], **options}
        seen = set()
        limits = list(PAGE_LIMITS)
        guessed = False  # The cursor is a count of `step_past`, not one that the app-server gave.
        while True:
            while limits:
                params["limit"] = limits[0]
                try:
                    result = self._call(method, params.copy())
                    guessed = False
                    break
                except RuntimeError as exc:
                    if guessed and isinstance(exc, CodexRejected):
                        return  # This server does not count its items: what was read stays.
                    if not isinstance(exc.__cause__, FrameTooLarge):
                        raise
                    # The call already closed the connection; the next ask connects again and asks the same
                    # cursor with a smaller page.
                    del limits[0]
            else:
                # Even one item does not fit a frame. A turn page ends here: its turns keep their place-less
                # timing. An item page shows a short line at the item's place, and the walk goes on past it.
                if method != "thread/items/list":
                    return
                rows, cursor = self._past_large(params)
                yield rows
                if cursor is None or cursor in seen:
                    return
                guessed = rows == [TOO_LARGE]
                seen.add(cursor)
                params["cursor"] = cursor
                limits = list(PAGE_LIMITS)
                continue
            rows = result.get("data")
            if not isinstance(rows, list):
                raise RuntimeError("App-server returned an invalid history page")
            yield rows
            cursor = result.get("nextCursor")
            if not cursor:
                return
            if not isinstance(cursor, str) or cursor in seen:
                raise RuntimeError("App-server returned an invalid history cursor")
            seen.add(cursor)
            params["cursor"] = cursor
            # A new cursor starts at the full page again: a small page was needed for one item, not for the walk.
            limits = list(PAGE_LIMITS)

    def _history(self, before=None):
        now = time.time()
        week = now - 7 * 86400
        cutoff = now - 7200
        looking_for = before
        earlier = None
        toos = set()
        times = dict(self._turn_times)
        checked = {turn_id for turn_id, timing in times.items() if not timing.pending}
        newer_replies = set()
        turns = self._pages("thread/turns/list", itemsView="notLoaded")
        events = OrderedDict()
        for page in self._pages("thread/items/list"):
            missing = {row["turnId"] for row in page
                       if isinstance(row, dict) and isinstance(row.get("turnId"), str)} - checked
            while missing:
                try:
                    rows = next(turns, None)
                except CodexRejected:
                    rows = None
                if rows is None:
                    for turn_id in missing:
                        times.setdefault(turn_id, TurnTiming())
                    checked.update(missing)
                    break
                for turn in rows:
                    if isinstance(turn, dict) and isinstance(turn.get("id"), str):
                        turn_id = turn["id"]
                        if turn_id not in checked:
                            times[turn_id] = turn_timing(turn)
                            checked.add(turn_id)
                missing.difference_update(checked)
            for row in page:
                if row is TOO_LARGE:
                    # One item that no frame can carry: a short line at its place, and the rest of the page still
                    # reads. While a `before` read has not reached its position, the line is not part of it.
                    if looking_for is None and len(events) < MAX_EVENTS:
                        # The page drops a row whose ID it already has, so each history page has IDs of its own.
                        item_id = TOO_LARGE_ID if before is None else f"{TOO_LARGE_ID}-{before}"
                        if toos:
                            item_id += f"-{len(toos)}"
                        toos.add(item_id)
                        events[item_id] = {"id": item_id, "kind": "notice", "role": "system",
                                           "text": TOO_LARGE_TEXT}
                    continue
                if not isinstance(row, dict):
                    continue
                turn_id = row.get("turnId")
                item = row.get("item")
                timing = times.get(turn_id, TurnTiming()) if isinstance(turn_id, str) else TurnTiming()
                stamp = timing.started_at
                if before is not None:
                    if stamp is not None and stamp < week:
                        break
                    if looking_for is not None:
                        if isinstance(turn_id, str) and reply_item(item):
                            newer_replies.add(turn_id)
                        if isinstance(item, dict) and item.get("id") == looking_for:
                            looking_for = None
                        continue
                    if stamp is None:
                        continue
                if len(events) >= MAX_EVENTS:
                    if stamp is None:
                        continue
                    if before is not None or stamp < cutoff:
                        places = [item_id for item_id in events if item_id not in toos]
                        if stamp >= week and places:
                            # A line without a place is no position to read on from. The lines after the oldest
                            # real row go to the next page, which starts just past that row.
                            earlier = places[-1]
                            while next(reversed(events)) != earlier:
                                events.popitem()
                        break
                if isinstance(turn_id, str):
                    if self._turn_times.get(turn_id, TurnTiming()).duration_seconds is None:
                        self._turn_times[turn_id] = timing
                self._remember(item, events, turn_id)
            else:
                continue
            break
        while len(self._turn_times) > 2 * MAX_EVENTS:
            self._turn_times.pop(next(iter(self._turn_times)))
        if looking_for is not None:
            raise ValueError("The history position is no longer available")
        times.update((turn_id, timing) for turn_id, timing in self._turn_times.items()
                     if timing.duration_seconds is not None)
        for item_id, event in events.items():
            keep_diff(event, self._diffs.get((event.get("turn_id"), item_id), {}))
        return OrderedDict(reversed(events.items())), earlier, times, newer_replies

    def earlier_page(self, generation, before):
        if not isinstance(before, str) or not 0 < len(before) <= 256:
            raise ValueError("Invalid history position")
        with self._lock:
            if (not generation or generation != self._generation or self._status() not in {"active", "idle"}
                    or generation != self._generation):
                raise ValueError("The conversation changed")
            known = {**self._events, **self._live}
            try:
                events, earlier, times, newer_replies = self._history(before)
            except RuntimeError:
                self._keep_view(generation, known)
                raise
            if generation != self._generation:
                raise ValueError("The conversation changed")
            return {"events": display_events(events, times, newer_replies), "earlier": earlier}

    def _active_turn(self):
        rows = self._turn_rows(1)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            row = rows[0]
            if row.get("status") == "inProgress" and isinstance(row.get("id"), str):
                self._remember_turn_time(row)
                return row
        return None

    def _current_turn(self):
        turn = self._active_turn()
        return turn["id"] if turn else None

    def _queue(self, limit):
        page = self._call("thread/queue/list", {"threadId": self.thread_id, "limit": limit})
        rows = page.get("data")
        if not isinstance(rows, list):
            raise RuntimeError("Codex did not return a queue")
        return [row for row in rows[:limit] if isinstance(row, dict) and isinstance(row.get("id"), str)], bool(page.get("nextCursor"))

    def _token(self, action, target):
        if not target:
            self._targets.pop(action, None)
            return None
        saved = self._targets.get(action)
        if not saved or saved[0] != target:
            saved = self._targets[action] = (target, secrets.token_hex(16))
        return saved[1]

    @staticmethod
    def _revision(item):
        return hashlib.sha256(json.dumps(item.get("input"), sort_keys=True).encode()).digest()

    @staticmethod
    def _editable_text(parts):
        if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
            part = parts[0]
            text = part.get("text")
            if (part.get("type") == "text" and not part.get("text_elements")
                    and isinstance(text, str) and len(text) <= MAX_MESSAGE):
                return text
        return None

    def _controls(self, status, current_turn) -> TurnControls:
        queue, more = self._queue(8)
        entries = []
        targets = {}
        previews = []
        for item in queue:
            parts = item.get("input")
            preview = "\n".join(part["text"] for part in parts
                                if isinstance(part, dict) and part.get("type") == "text"
                                and isinstance(part.get("text"), str)) if isinstance(parts, list) else ""
            shortened = display_text(preview, 180) + ("…" if len(preview) > 180 else "") or "Queued input"
            previews.append(shortened)
            revision = self._revision(item)
            saved = self._queue_targets.get(item["id"])
            token = saved[1] if saved and saved[0] == revision else secrets.token_hex(16)
            targets[item["id"]] = (revision, token)
            entries.append(QueuedEntry(token=token, preview=shortened, text=self._editable_text(parts)))
        self._queue_targets = targets
        return TurnControls(active=status == "active", queued=previews, entries=entries, more=more,
                            stop=self._token("stop", current_turn),
                            steer=self._token("steer", current_turn),
                            run=self._token("run", queue[0]["id"] if queue and status == "idle" else None))

    def _model_choices(self):
        # One page: a server that answers slowly must not hold the session for page after page. Codex lists about ten
        # models, and one that is not in the page is not offered.
        # Over a short connection of its own: a list that does not come must not close the one of the conversation.
        apart = CodexAdapter(self.socket_path, self.thread_id, owner_uid=self.owner_uid)
        apart._open = self._open
        try:
            rows = apart._call("model/list", {"limit": 100}).get("data")
        finally:
            apart.close()
        choices = {}
        for row in rows[:100] if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("hidden", False) is not False:
                continue
            model = row.get("id")
            label = row.get("displayName") or model
            if all(isinstance(text, str) and text.strip() and text.isprintable() and len(text) <= 120
                   for text in (model, label)):
                choices.setdefault(model, {"id": model, "label": label, "full_access": False})
        return list(choices.values())

    def _read_models(self, status):
        """Ask for the list once for each connection, and only while the agent is idle: a list that does not come takes
        seconds. Returns the status, read again: a turn can begin during the list."""
        if self._models is not None or time.monotonic() < self._models_after:
            return status
        try:
            self._models = self._model_choices()
        except (CodexRejected, RuntimeError):  # An older server can still show the conversation.
            self._models_after = time.monotonic() + MODELS_RETRY
        return self._status()

    def _model_offer(self):
        # The model of now is a part: an offer from before a change in the terminal must not undo that change.
        model = self._context.get("model")
        token = self._token("model", (model, self._models) if model and self._models else None)
        return {"id": token, "choices": self._models} if token else None

    def change_setting(self, field, offer, choice, deadline=math.inf):
        """Change the model once: "sent", "busy", "gone" (the offer is old), "refused" or "uncertain". After `deadline`,
        of the monotonic clock, nothing is sent: the page gave up on the answer."""
        with self._lock:
            if field != "model" or not self.supports_settings or not self.allow_send:
                return "refused"
            saved = self._targets.get("model")
            if not saved or saved[1] != offer:
                return "gone"
            if time.monotonic() > deadline:
                return "refused"
            try:
                # Before the list too: a press while the agent works gets its answer at once.
                if self._status() == "active" or self._turn_id or self._pending:
                    return "busy"
                # Codex accepts even a model that it does not list. A turn can begin during the list, so the looks at the
                # turn are the last thing before the change.
                try:
                    self._models = self._model_choices()
                except RuntimeError:
                    self._models_after = time.monotonic() + MODELS_RETRY
                    raise
                status, turns = self._status(), self._turn_rows(1)
                if (status not in ("active", "idle") or not isinstance(turns, list)
                        or not all(isinstance(row, dict) and isinstance(row.get("status"), str) for row in turns)):
                    return "refused"
                # A turn that began during these calls is in `_turn_id`.
                if (status == "active" or self._turn_id or self._pending
                        or any(row["status"] == "inProgress" for row in turns)):
                    return "busy"
                current = self._model_offer()
                if not current or current["id"] != offer:
                    return "gone"
                if all(row["id"] != choice for row in self._models) or time.monotonic() > deadline:
                    return "refused"
            except (ValueError, RuntimeError):
                return "refused"

            # A second press with this offer must not send the change again.
            self._targets.pop("model", None)
            try:
                self._call("thread/settings/update", {"threadId": self.thread_id, "model": choice})
            except CodexRejected:
                return "refused"
            except RuntimeError:
                return "uncertain"
            return "sent"

    def _change_queued(self, action, token, generation, message):
        target = next((key for key, value in self._queue_targets.items() if value[1] == token), None)
        if target is None or self._status() not in {"active", "idle"} or generation != self._generation:
            raise ValueError("The queued message is no longer current")
        rows, _ = self._queue(8)
        current = next((row for row in rows if row["id"] == target), None)
        saved = self._queue_targets.get(target)
        if (current is None or not saved or self._revision(current) != saved[0]
                or generation != self._generation):
            raise ValueError("The queued message is no longer current")
        params = {"threadId": self.thread_id, "queuedSubmissionId": target}
        if action == "edit":
            if self._editable_text(current.get("input")) is None:
                raise ValueError("Only a plain text queued message can be edited")
            validate_message(message, multiline=self.multiline)
            params["input"] = [{"type": "text", "text": message, "text_elements": []}]
        self._queue_targets.pop(target, None)
        try:
            result = self._call("thread/queue/update" if action == "edit" else "thread/queue/delete", params)
        except CodexRejected as exc:
            raise ValueError("The queued message could not be changed") from exc
        if action == "delete" and result.get("deleted") is not True:
            raise ValueError("The queued message has already left the queue")
        if action == "edit":
            edited = result.get("queuedSubmission")
            if not isinstance(edited, dict) or edited.get("id") != target:
                raise RuntimeError("Codex did not confirm the edit")

    def control(self, action, token, generation, message=None):
        if action == "steer":
            validate_message(message, multiline=self.multiline)
        with self._lock:
            if not self.allow_controls or generation != self._generation:
                raise ValueError("The Codex control is no longer current")
            if action in ("edit", "delete"):
                return self._change_queued(action, token, generation, message)
            expected = self._targets.get(action)
            if not expected or token != expected[1]:
                raise ValueError("The Codex control is no longer current")
            status = self._status()
            params = {"threadId": self.thread_id}
            if action in ("stop", "steer") and status == "active":
                target = self._current_turn()
                method = "turn/interrupt"
                params["turnId"] = target
            elif action == "run" and status == "idle":
                queue, _ = self._queue(1)
                target = queue[0]["id"] if queue else None
                method = "thread/queue/start"
                params["queuedSubmissionId"] = target
            else:
                raise ValueError("The Codex control is no longer current")
            if target != expected[0] or generation != self._generation:
                raise ValueError("The Codex control is no longer current")
            self._targets.pop(action, None)
            if action == "steer":
                word = self._steer(target, message)
                if word == "refused":
                    raise ValueError("Codex declined this control")
                if word != "taken":
                    raise RuntimeError("Could not confirm delivery to the current turn")
                return
            try:
                self._call(method, params)
            except CodexRejected as exc:
                raise ValueError("Codex declined this control") from exc

    def _steer(self, turn_id, text):
        """Give the running turn `turn_id` a text: "taken", "refused" or "no answer".

        "refused" alone means that Codex certainly has nothing. After "no answer" the text may have arrived, so the
        caller must not send it again. The caller holds the lock and has checked its own switch, the thread and the
        text; this method does not look at `allow_send`.
        """
        try:
            result = self._call("turn/steer", {
                "threadId": self.thread_id,
                "expectedTurnId": turn_id,
                "clientUserMessageId": str(uuid.uuid4()),
                "input": [{"type": "text", "text": text, "text_elements": []}],
            })
        except CodexRejected:
            return "refused"
        except RuntimeError:
            return "no answer"
        return "taken" if result.get("turnId") == turn_id else "no answer"

    def snapshot(self) -> Snapshot:
        earlier = None
        times = {}
        with self._lock:
            try:
                # Only retry a read on a stale connection. Never replay a submission or approval.
                connected = self._ws is not None
                turn_before = self._turn_id
                try:
                    status = self._status()
                except RuntimeError as exc:
                    if not connected or not isinstance(exc.__cause__, ConnectionError):
                        raise
                    status = self._status()
                if self.supports_settings and self.allow_send and status == "idle":
                    status = self._read_models(status)
                if status == "idle" and self._turn_id not in (None, turn_before):
                    status = "active"  # A turn began after Codex wrote the status, and its events came first.
                if status != "active":
                    self._pending.clear()
                    self._changes.clear()
                    self._turn_id = None
                if status not in {"active", "idle"}:
                    self._disconnect()
                    raise RuntimeError("The registered Codex thread is not loaded")
                generation, known_times = self._generation, dict(self._turn_times)
                known = {**self._events, **self._live}
                try:
                    self._events, earlier, times, _ = self._history()
                except RuntimeError:
                    # A failed history is not an unavailable thread: the status, the send box and the rows of the
                    # last read stay. A lost connection opens again here, because the page can only send with a
                    # generation; the thread itself must still answer.
                    earlier, times = None, known_times
                    if self._ws is None:
                        self._keep_view(generation, known)
                        status = self._status()
                        if status not in {"active", "idle"}:
                            self._disconnect()
                            raise RuntimeError("The registered Codex thread is not loaded") from None
                for item_id in self._live.keys() & self._events.keys():
                    stored, live = self._events[item_id], self._live[item_id]
                    more_live_text = (stored["role"] == live["role"] == "assistant"
                                      and live["text"].startswith(stored["text"])
                                      and stored["text"] != live["text"])
                    same_turn = stored.get("turn_id") == live.get("turn_id")
                    more_live_detail = (same_turn and stored["kind"] == live["kind"] == "tool"
                                        and "summary" in live and ("summary" not in stored
                                            or (live["text"] != stored["text"]
                                                and live["text"].startswith(stored["text"]))))
                    if not (more_live_text or more_live_detail):
                        self._live.pop(item_id)
                    elif same_turn:
                        keep_diff(live, stored)
            except RuntimeError:
                status = "unavailable"
                self._pending.clear()
            turn = None
            events = {**self._events, **self._live}
            if status == "active":
                generation = self._generation
                try:
                    turn = self._active_turn()
                    events = {**self._events, **self._live}
                except (ValueError, RuntimeError):
                    self._keep_view(generation, events)
            result: Snapshot = {
                "events": display_events(events, times),
                "pending": [{"id": key, "summary": row[3]} for key, row in self._pending.items()],
                "status": {"active": "Working", "idle": "Connected"}.get(status, "Codex unavailable"),
                "send": self.allow_send and status in {"active", "idle"},
                "generation": self._generation,
                "delivery": None,
            }
            if self.pictures and result["send"]:
                result["pictures"] = True
            if self._context:
                result["context"] = self._context
            offer = self._model_offer() if result["send"] else None
            if offer:
                result["setting_offers"] = {"model": offer}
            if earlier is not None:
                result["earlier"] = earlier
            if turn and type(turn.get("startedAt")) is int and turn["startedAt"] > 0:
                result["turn_started_at"] = turn["startedAt"]
            if self.allow_controls and status in {"active", "idle"}:
                try:
                    result["controls"] = self._controls(status, turn["id"] if turn else None)
                except (ValueError, RuntimeError):
                    self._targets.clear()
                    self._queue_targets.clear()
            return result

    def send_pictures(self, text, generation, submission, records, enabled=lambda: True):
        def submit(attempt):
            validate_message(text, multiline=True, pictures=True)
            with self._lock:
                if not self.pictures or not self.allow_send or not generation or generation != self._generation:
                    return
                status = self._status()
                active = status == "active"
                turn = self._current_turn() if active else None
                if status not in ("idle", "active") or (active and not turn) or generation != self._generation:
                    attempt.reason = "picture_later"
                    return
                params = {"threadId": self.thread_id, "clientUserMessageId": str(uuid.UUID(submission))}
                if active:
                    params["expectedTurnId"] = turn
                if not enabled():
                    return
                paths = pictures.checked_paths(attempt)
                parts = [{"type": "localImage", "path": path} for path in paths]
                if text:
                    parts.append({"type": "text", "text": text, "text_elements": []})
                params["input"] = parts
                sent_at = time.time()
                attempt.state = "unsure"
                try:
                    result = self._call("turn/steer" if active else "turn/start", params)
                except CodexRejected:
                    attempt.state, attempt.reason = "unsent", "picture_later"
                    return
                if active:
                    if result.get("turnId") != turn:
                        return
                else:
                    started = result.get("turn")
                    if not isinstance(started, dict) or not pictures.is_name(started.get("id")):
                        return
                    turn = started["id"]
                    self._remember_turn_time(started, pending=True)
                    for item in started.get("items") or []:
                        self._remember(item, self._live, turn)
                # An acknowledgement alone proves no attachment. The notification can precede it,
                # otherwise look once at the newest thread items. Later snapshots also match them.
                def receipt():
                    for item, proof in self.picture_evidence.items():
                        if (proof["turn"] == turn and proof["names"] == pictures.names(paths)
                                and proof["hash"] == pictures.digest(text)
                                and sent_at - 2 <= proof["time"] <= time.time() + 2):
                            return item

                item = receipt()
                if not item:
                    for row in next(self._pages("thread/items/list")):
                        if isinstance(row, dict) and row.get("turnId") == turn:
                            self._remember(row.get("item"), {}, turn)
                    item = receipt()
                if item:
                    attempt.state, attempt.message = "delivered", item

        return pictures.attempt(submission, records, submit)

    def send(self, text, generation, message_id=None):
        """Send one message: "turn" when a turn reads it now, "queue" when it waits for the next turn.

        The queue gets the text only when Codex certainly did not take it for the running turn. A ValueError means that
        nothing was sent: every read and check before the first input ends in one. A RuntimeError that is not
        CodexRejected can mean that the message arrived.
        """
        validate_message(text, multiline=self.multiline)
        with self._lock:
            if not self.allow_send or not generation or generation != self._generation:
                raise ValueError("Codex input is unavailable")
            turn_id = None
            try:
                status = self._status()
                if status == "active":
                    try:
                        turn_id = self._current_turn()
                    except CodexRejected:
                        pass  # Only the read was refused: the queue takes the message.
            except RuntimeError as exc:
                raise ValueError("Codex input is unavailable") from exc
            if status not in {"active", "idle"} or generation != self._generation:
                raise ValueError("Codex input is unavailable")
            # From here an input goes out, so a lost answer is a RuntimeError.
            if turn_id:
                word = self._steer(turn_id, text)
                if word == "taken":
                    return "turn"
                if word != "refused":
                    raise RuntimeError("Could not confirm delivery to the current turn")
            self._call("thread/queue/add", {
                "threadId": self.thread_id,
                "clientUserMessageId": str(uuid.uuid4()),
                "input": [{"type": "text", "text": text, "text_elements": []}],
            })
            # In an idle thread the queue starts a turn at once, so nothing waits there.
            return "turn" if status == "idle" else "queue"

    def decide(self, approval_id, decision):
        if not isinstance(approval_id, str) or decision not in ("accept", "decline"):
            raise ValueError("Invalid decision")
        with self._lock:
            if not self.allow_approvals or approval_id not in self._pending or self._status() != "active":
                raise RuntimeError("The approval is no longer available")
            pending = self._pending.pop(approval_id, None)
            if pending is None or pending[2] != self._turn_id:
                raise RuntimeError("The approval is no longer available")
            self._resolved.append(pending[0])
            try:
                self._ws.send({"id": pending[0], "result": {"decision": decision}})
            except OSError as exc:
                self._disconnect()
                raise RuntimeError("Could not confirm delivery of the decision") from exc
