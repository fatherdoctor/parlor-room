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
import stat
import struct
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import client_version, files, pictures
from .local_socket import peer_uid
from .masking import mask_text
from .snapshot import (Snapshot, diff_counts, file_changes, line_count, session_context, shown_answer,
                       transcript_detail)
from .messages import MAX_TEXT, approval_field, display_text, validate_message
from .codex_adapter_more import FULL_WARNING, LIST_RETRY, OWN_WARNING, PROFILES, SETTINGS, is_wider, short_line
from .codex_adapter_parts import (
    APPROVALS, MAX_EVENTS, MAX_FRAME, MAX_ITEM_REPLY, OPEN_SECONDS, PAGE_LIMITS, TOOLS, TOO_LARGE, TOO_LARGE_ID,
    TOO_LARGE_TEXT,TOO_LARGE_TYPE, CodexRejected, FrameTooLarge, TurnTiming, change_row, display_events,
    item_clock, item_diff, keep_diff, large_row, reply_item, tool_detail, turn_timing,
)


WEBSOCKET_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

TOO_LONG_BYTES = 32 * 1024 * 1024
TOO_LONG_STATUS = "This conversation is too long to read. Start a new one."
TOO_LONG_SECONDS = 30
# Leave time for the recovery read and for the helper to return its reply to the bridge.
SNAPSHOT_SECONDS = 9
RECOVERY_SECONDS = 2
_rpc_deadline = ContextVar("codex_rpc_deadline", default=math.inf)


def _time_left(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("App-server response timed out")
    return remaining


class UnixWebSocket:
    """The app-server's local JSON-RPC transport, with bounded reads."""

    def __init__(self, path, owner_uid=None, seconds=OPEN_SECONDS):
        deadline = min(time.monotonic() + seconds, _rpc_deadline.get())
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.buffer = bytearray()
        try:
            self.socket.settimeout(_time_left(deadline))
            self.socket.connect(path)
            if peer_uid(self.socket) != (os.geteuid() if owner_uid is None else owner_uid):
                raise ConnectionError("The Codex socket belongs to a different user")
            self._upgrade(deadline)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.socket.close()

    def _read(self, size, deadline):
        self.socket.settimeout(_time_left(deadline))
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
        self.socket.settimeout(_time_left(deadline))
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
        self.socket.settimeout(min(4, _time_left(_rpc_deadline.get())))
        self.socket.sendall(bytes((0x80 | opcode,)) + size + mask + masked)

    def send(self, message):
        self._send_frame(1, json.dumps(message, separators=(",", ":")).encode())

    def receive(self, deadline, *, item_reply=None):
        parts = bytearray()
        fragmented = False
        limit = MAX_ITEM_REPLY if item_reply is not None else MAX_FRAME
        while True:
            first, second = self._take(2, deadline)
            final = bool(first & 128)
            opcode = first & 15
            length = second & 127
            if first & 0x70 or second & 128:
                raise ConnectionError("Invalid frame from app-server")
            if length in (126, 127):
                length = int.from_bytes(self._take(2 if length == 126 else 8, deadline), "big")
            if length > limit - len(parts):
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
                if len(parts) > MAX_FRAME:
                    if type(message.get("id")) is not int or message["id"] != item_reply or "method" in message:
                        return {}
                    result = message.get("result")
                    if isinstance(result, dict) and isinstance(result.get("data"), list):
                        result["data"] = [large_row(row) for row in result["data"]]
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
        # As the pictures: this process writes the file itself, so only for the own account.
        self.files = self.pictures
        self.picture_evidence = {}
        self.generated = {}
        self.save_generated = None
        self.allow_approvals = allow_approvals
        self.allow_controls = allow_controls and allow_send
        self._targets = {}
        self._queued = OrderedDict()  # The ID that Codex gave a queued send, by its (edit reference, generation).
        self._listed = {}  # The choices by field.
        self._listed_after = {}  # Kept across reconnects, so that a list that hangs does not hang again at once.
        self._cwd = None
        # The ID of the present permissions, only from a report on this connection. No read has it, and this adapter does
        # not join the thread to get it, so it is None wherever the owner's endpoint does not forward the reports.
        self._permissions = None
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
        self._asks = 0  # The approval requests that arrived, also those that this adapter does not take.
        self._turn_id = None
        self._context = {}  # The model and the effort of the last `thread/read`, for `Snapshot.context`.
        self._resolved = deque(maxlen=128)
        # Set by `_drop`: the next connect keeps the generation, for a recovery from a frame over the limit.
        self._reopen = False
        # `_kept` is the view of the last too-long snapshot: its generation, its rows and the times of its turns.
        self._thread_path = self._too_long = self._kept = None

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
        self._listed = {}
        self._permissions = None
        self._targets.clear()

    def close(self):
        with self._lock:
            self._disconnect()

    def _open(self):
        return UnixWebSocket(self.socket_path, owner_uid=self.owner_uid)

    def _connect(self, deadline=None):
        if self._ws is None:
            reopen, self._reopen = self._reopen, False
            self._ws = self._open()
            if not reopen or self._generation is None:
                self._generation = secrets.token_hex(16)
                self._queued.clear()
            self._call("initialize", {
                "clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": client_version()},
                "capabilities": {"experimentalApi": True},
            }, check_connection=False, deadline=deadline)
            self._ws.send({"method": "initialized"})

    def _drop(self):
        """Close the connection but keep the loaded thread: a frame over the limit ends the connection alone. The
        next connect opens again and keeps the generation, so a read the page started still belongs to this
        conversation, and the live events stay."""
        if self._ws is not None:
            self._ws.close()
        self._ws = None
        self._reopen = True
        # A request of the app-server can be answered only on the connection that brought it.
        self._pending.clear()
        self._resolved.clear()
        self._permissions = None  # The next connection can miss a change.

    def _call(self, method, params, *, check_connection=True, recover_item=False, deadline=None):
        deadline = min(_rpc_deadline.get(), deadline if deadline is not None else math.inf)
        limit = _rpc_deadline.set(deadline)
        try:
            _time_left(deadline)
            if check_connection:
                self._connect(deadline)
            self._next_request += 1
            request_id = self._next_request
            wait = min(time.monotonic() + 5, deadline)
            _time_left(wait)
            self._ws.send({"id": request_id, "method": method, "params": params})
            while True:
                if recover_item:
                    message = self._ws.receive(wait, item_reply=request_id)
                else:
                    message = self._ws.receive(wait)
                if "method" in message:
                    self._event(message)
                elif type(message.get("id")) is int and message["id"] == request_id:
                    if "error" in message:
                        refusal = CodexRejected(f"Codex rejected {method}")
                        refusal.error = message["error"]
                        raise refusal
                    if not isinstance(message.get("result"), dict):
                        raise ConnectionError("Invalid result from app-server")
                    _time_left(wait)
                    return message["result"]
        except (OSError, ValueError, RecursionError) as exc:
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
        finally:
            _rpc_deadline.reset(limit)

    from .codex_adapter_parts import (
        _keep_view, _remember_pictures, _remember, _event_time, _remember_changes, _approval_summary, _event, _status,
        _turn_rows, _remember_turn_time, _pages, _history, earlier_page, _active_turn, _current_turn,
    )
    from .codex_adapter_third import (_change_queued, _handle, _offer, _queue_add, _read_choices, _steer, control,
                                      edit_queued, put_file, queued_handle, remove_queued)

    def _token(self, action, target):
        if not target:
            self._targets.pop(action, None)
            return None
        saved = self._targets.get(action)
        if not saved or saved[0] != target:
            saved = self._targets[action] = (target, secrets.token_hex(16))
        return saved[1]

    def _controls(self, status, current_turn):
        """Stop is the only control. `active` is the state of the thread, which the chat list and the page show."""
        return {"active": status == "active", "stop": self._token("stop", current_turn)}

    def _choices(self, field):
        # One page: a server that answers slowly must not hold the session for page after page. Codex lists about ten
        # models, and one that is not in the page is not offered.
        # Over a short connection of its own: a list that does not come must not close the one of the conversation.
        params = {"limit": 100}
        if field == "permission_mode" and isinstance(self._cwd, str):
            params["cwd"] = self._cwd  # A project can have permissions of its own.
        apart = CodexAdapter(self.socket_path, self.thread_id, owner_uid=self.owner_uid)
        apart._open = self._open
        try:
            # In a snapshot, a list that does not come must leave time for the status read after it.
            rows = apart._call(SETTINGS[field][0], params, deadline=_rpc_deadline.get() - RECOVERY_SECONDS).get("data")
        finally:
            apart.close()
        choices = {}
        for row in rows[:100] if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not short_line(name := row.get("id")):
                continue
            if field == "permission_mode":
                if row.get("allowed") is not True:
                    continue
                label, about = PROFILES.get(name, (name, row.get("description")))
                # What a profile of the user's own allows is not known, so it counts as full access.
                choice = {"id": name, "label": label, "full_access": name not in (":read-only", ":workspace")}
                if short_line(about):
                    choice["description"] = about
                if choice["full_access"]:
                    choice["warning"] = FULL_WARNING if name in PROFILES else OWN_WARNING
            else:
                label = row.get("displayName") or name
                if row.get("hidden", False) is not False or not short_line(label):
                    continue
                choice = {"id": name, "label": label, "full_access": False}
            choices.setdefault(name, choice)
        return list(choices.values())

    def change_setting(self, field, offer, choice, deadline=math.inf, confirmed=False):
        """Change the model or the permissions once: "sent", "busy", "gone" (the offer is old), "refused" or "uncertain".
        After `deadline`, of the monotonic clock, nothing is sent: the page gave up on the answer. Each change of the
        permissions needs `confirmed`."""
        with self._lock:
            if field not in SETTINGS or not self.supports_settings or not self.allow_send:
                return "refused"
            saved = self._targets.get(field)
            if not saved or saved[1] != offer:
                return "gone"
            if time.monotonic() > deadline:
                return "refused"
            asks = self._asks
            try:
                # Before the list too: a press while the agent works gets its answer at once.
                if self._status() == "active" or self._turn_id or self._pending:
                    return "busy"
                # Codex accepts even a model that it does not list. A turn can begin during the list, so the looks at the
                # turn are the last thing before the change.
                try:
                    self._listed[field] = self._choices(field)
                except RuntimeError:
                    self._listed_after[field] = time.monotonic() + LIST_RETRY
                    raise
                status, turns = self._status(), self._turn_rows(1)
                if (status not in ("active", "idle") or not isinstance(turns, list)
                        or not all(isinstance(row, dict) and isinstance(row.get("status"), str) for row in turns)):
                    return "refused"
                # A turn that began during these calls is in `_turn_id`.
                if (status == "active" or self._turn_id or self._pending or self._asks != asks
                        or any(row["status"] == "inProgress" for row in turns)):
                    return "busy"
                current = self._offer(field)
                if not current or current["id"] != offer:
                    return "gone"
                row = next((row for row in current["choices"] if row["id"] == choice), None)
                if row is None or time.monotonic() > deadline:
                    return "refused"
                # For a narrower one too: another client can have changed the permissions in a report that is not read yet,
                # so `wider` is for the page to show and decides nothing here.
                if field == "permission_mode" and confirmed is not True:
                    return "refused"
            except (ValueError, RuntimeError):
                return "refused"

            # A second press with this offer must not send the change again.
            self._targets.pop(field, None)
            try:
                self._call("thread/settings/update", {"threadId": self.thread_id, SETTINGS[field][1]: choice})
            except CodexRejected:
                return "refused"
            except RuntimeError:
                return "uncertain"
            finally:
                if field == "permission_mode":
                    # Whatever the answer is, only a later report tells what holds now. One that came during the call
                    # can be from before the change.
                    self._permissions = None
            return "sent"

    def _rollout_too_long(self):
        """True only when the rollout the last light read named is a regular file of `TOO_LONG_BYTES` or more.
        `os.lstat` never follows a symlink, and the file is never opened or read; no path, a denied look or a
        smaller file says nothing about the length of the conversation, so a bare timeout is never this verdict."""
        path = self._thread_path
        if not path or "\x00" in path:
            return False
        try:
            info = os.lstat(path)
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode) and info.st_size >= TOO_LONG_BYTES

    def snapshot(self) -> Snapshot:
        earlier = None
        times = {}
        too_long = False
        with self._lock:
            try:
                # One budget for status, history and the second status together, below the ten seconds after which
                # the bridge client gives up.
                budget = time.monotonic() + SNAPSHOT_SECONDS
                history_budget = budget - RECOVERY_SECONDS
                # Only retry a read on a stale connection. Never replay a submission or approval.
                connected = self._ws is not None
                turn_before = self._turn_id
                try:
                    status = self._status(deadline=history_budget)
                except RuntimeError as exc:
                    if not connected or not isinstance(exc.__cause__, ConnectionError):
                        raise
                    status = self._status(deadline=history_budget)
                if status == "idle" and self._turn_id not in (None, turn_before):
                    status = "active"  # A turn began after Codex wrote the status, and its events came first.
                if status != "active":
                    self._pending.clear()
                    self._changes.clear()
                    self._turn_id = None
                if status not in {"active", "idle"}:
                    self._disconnect()
                    raise RuntimeError("The registered Codex thread is not loaded")
                verdict = self._too_long
                if (verdict is not None and verdict[0] == (self._thread_path, self.thread_id)
                        and self._kept[0] != self._generation):
                    # The connection was lost after the verdict and opened again. It is the same conversation, and no
                    # history call may bring its rows back, so the kept rows and their generation stay.
                    self._generation, rows, turn_times = self._kept
                    self._events, self._turn_times = OrderedDict(rows), {**turn_times, **self._turn_times}
                generation, known_times = self._generation, dict(self._turn_times)
                known = {**self._events, **self._live}
                context = self._context
                if (verdict is not None and verdict[0] == (self._thread_path, self.thread_id)
                        and time.monotonic() < verdict[1] and self._rollout_too_long()):
                    # While the verdict stands on this path: the light read above and this size check are all it
                    # takes, and no history call runs until it expires.
                    too_long, times = True, known_times
                else:
                    # A new path, an expired verdict or a file below the limit clears the verdict at once, and the
                    # first snapshot after the expiry retries the history under the same deadline.
                    self._too_long = None
                    try:
                        self._events, earlier, times, _ = self._history(budget=history_budget)
                    except RuntimeError as exc:
                        # Keep the confirmed status and the last rows when history fails. Check for an unloaded
                        # thread on reconnect, and keep the confirmed view if that check fails too.
                        earlier, times = None, known_times
                        timed_out = isinstance(exc.__cause__, TimeoutError)
                        answered = False
                        if self._ws is None:
                            self._keep_view(generation, known)
                            try:
                                status = self._status(deadline=budget)
                            except RuntimeError as check:
                                if check.__cause__ is None and not isinstance(check, CodexRejected):
                                    raise
                                self._keep_view(generation, known)
                                self._context = context
                            else:
                                answered = True
                            if status not in {"active", "idle"}:
                                self._disconnect()
                                raise RuntimeError("The registered Codex thread is not loaded") from None
                            # Only a timeout of the walk whose light read answers is this verdict; a failed light
                            # read says the provider is slow or down, and keeps the result of today.
                            too_long = timed_out and answered and self._rollout_too_long()
                            if too_long:
                                self._turn_times = known_times
                                self._too_long = ((self._thread_path, self.thread_id),
                                                  time.monotonic() + TOO_LONG_SECONDS)
                    else:
                        if status == "idle" and self.supports_settings and self.allow_send:
                            limit = _rpc_deadline.set(budget)
                            try:
                                status = self._read_choices(status)
                            finally:
                                _rpc_deadline.reset(limit)
                            if status not in {"active", "idle"}:
                                self._disconnect()
                                raise RuntimeError("The registered Codex thread is not loaded")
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
            if too_long:
                self._kept = self._generation, events, dict(self._turn_times)
            if status == "active" and not too_long:
                generation = self._generation
                try:
                    turn = self._active_turn(budget)
                    events = {**self._events, **self._live}
                except (ValueError, RuntimeError):
                    self._keep_view(generation, events)
            result: Snapshot = {
                "events": display_events(events, times),
                "pending": [{"id": key, "summary": row[3]} for key, row in self._pending.items()],
                "status": (TOO_LONG_STATUS if too_long
                           else {"active": "Working", "idle": "Connected"}.get(status, "Codex unavailable")),
                "send": not too_long and self.allow_send and status in {"active", "idle"},
                "generation": self._generation,
                "delivery": None,
            }
            if self.pictures and result["send"]:
                result["pictures"] = True
            if self.files and result["send"]:
                result["files"] = files.capability("codex")
            # The permissions as they are here, where the offers are made too: a report can come after the status.
            context = {**self._context, **({"permission_mode": self._permissions} if self._permissions else {})}
            if context:
                result["context"] = context
            offers = {field: offer for field in SETTINGS if (offer := self._offer(field))} if result["send"] else None
            if offers:
                result["setting_offers"] = offers
            if earlier is not None:
                result["earlier"] = earlier
            if turn and type(turn.get("startedAt")) is int and turn["startedAt"] > 0:
                result["turn_started_at"] = turn["startedAt"]
            if self.allow_controls and not too_long and status in {"active", "idle"}:
                result["controls"] = self._controls(status, turn["id"] if turn else None)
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

    def send(self, text, generation, message_id=None, edit_reference=None):
        """Send one message: "turn" when a turn reads it now, "queue" when it waits for the next turn.

        `edit_reference` is a name from the server for this one send. While the send waits, `edit_queued` and
        `remove_queued` find it by that name.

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
            self._queued.pop((edit_reference, generation), None)  # The name now belongs to this send.
            # From here an input goes out, so a lost answer is a RuntimeError.
            if turn_id:
                word = self._steer(turn_id, text)
                if word == "taken":
                    return "turn"
                if word != "refused":
                    raise RuntimeError("Could not confirm delivery to the current turn")
            return self._queue_add(text, status, edit_reference)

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
