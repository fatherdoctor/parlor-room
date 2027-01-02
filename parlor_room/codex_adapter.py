"""Use an existing Codex app-server over a registered Unix socket.

Without approvals we never resume a thread. With approvals we resume only
for a running turn and unsubscribe when it ends. In five trials with Codex
CLI 0.180.0 this started no work and the conversation unloaded as it did
without Parlor. A peer that stays attached keeps the conversation loaded.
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
from contextvars import ContextVar
from pathlib import Path

from . import client_version, files, pictures
from .local_socket import peer_uid
from .codex_adapter_third import Rollout, WriteDenied, check_write
from .snapshot import Snapshot
from .messages import validate_message
# Other files import `is_wider`, `TOO_LARGE_ID` and `TOO_LARGE_TEXT` from this module.
from .codex_adapter_more import FULL_WARNING, OWN_WARNING, PROFILES, SETTINGS, is_wider, short_line  # noqa: F401
from .codex_adapter_parts import (  # noqa: F401
    MAX_FRAME, OPEN_SECONDS, TOO_LARGE_ID, TOO_LARGE_TEXT, CodexRejected, FrameTooLarge, display_events, keep_diff,
)


WEBSOCKET_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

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
    names_answer = True
    supports_settings = True

    def __init__(self, socket_path, thread_id, allow_send=False, allow_approvals=False, owner_uid=None,
                 allow_controls=False, *, rollout_root=None):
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
        # Receipt checks share a short deadline under this lock; a timeout there keeps the thread.
        self._picture_deadline = None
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
        self._joined = None
        self._answered = []
        self._offered = set()
        self._asks = 0  # The requests to the person that arrived, also those that this adapter does not take.
        self._turn_id = None
        self._context = {}  # The model and the effort of the last `thread/read`, for `Snapshot.context`.
        self._resolved = deque(maxlen=128)
        # Set by `_drop`: the next connect keeps the generation, for a recovery from a frame over the limit.
        self._reopen = False
        self._init_history(rollout_root, False)
        # The saved file is the only history, on each system. `_select_history` still reads the name `_too_long`.
        self._legacy, self._saved, self._too_long = False, True, None

    def _disconnect(self):
        if self._ws is not None:
            self._ws.close()
        self._ws = None
        self._generation = None
        self._reset_history()
        self._queued.clear()
        self._live.clear()
        self._events.clear()
        self._turn_times.clear()
        self._changes.clear()
        self._pending.clear()
        self._turn_id = None
        self._context = {}
        self._resolved.clear()
        self._joined = None
        self._offered.clear()
        self._listed = {}
        self._permissions = None
        self._targets.clear()

    def close(self):
        with self._lock:
            try:
                self._unsubscribe()
            except RuntimeError:
                pass
            finally:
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
        self._revision += 1
        self._turn_id = None
        self._targets.clear()
        self._reopen = True
        # A request of the app-server can be answered only on the connection that brought it.
        self._pending.clear()
        self._changes.clear()
        self._resolved.clear()
        self._joined = None
        self._offered.clear()
        self._permissions = None  # The next connection can miss a change.

    def _call(self, method, params, *, check_connection=True, deadline=None):
        deadline = min(_rpc_deadline.get(), deadline if deadline is not None else math.inf)
        limit = _rpc_deadline.set(deadline)
        generation = self._generation
        try:
            _time_left(deadline)
            if check_connection:
                self._connect(deadline)
            self._next_request += 1
            request_id = self._next_request
            wait = min(time.monotonic() + 5, deadline)
            _time_left(wait)
            check_write(self, method, params, generation)
            self._ws.send({"id": request_id, "method": method, "params": params})
            while True:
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
                    # A completion can arrive during a send too. Finish its RPC before reading another reply.
                    if (self._joined and method not in ("thread/read", "thread/resume")
                            and self._joined != (self.thread_id, self._turn_id)):
                        try:
                            self._unsubscribe(deadline)
                        except RuntimeError:
                            pass  # The connection is closed. The reply to this call still counts.
                    return message["result"]
        except WriteDenied:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            if isinstance(exc, FrameTooLarge) or (self._picture_deadline is not None and isinstance(exc, TimeoutError)):
                # One frame over the limit, or a look for a receipt that its short limit cut off, poisons the
                # connection alone: the thread stays loaded, so the next ask connects again with the same
                # generation and the live events.
                self._drop()
            else:
                self._disconnect()
            raise RuntimeError("Could not confirm the Codex response") from exc
        except CodexRejected:
            if method == "initialize" or (method == "thread/read" and self._joined):
                self._disconnect()
            raise
        finally:
            _rpc_deadline.reset(limit)

    from .codex_approvals import _approval_rows, _ask, _join_turn, _resolve, _select_requests, _unsubscribe, decide
    from .codex_adapter_parts import (
        _remember_pictures, _remember, _event_time, _remember_changes, _event, _status,
        _remember_turn_time, earlier_page, _active_turn, _current_turn,
    )
    from .codex_adapter_third import (_init_history, _reset_history, _saved_page, _select_history, change_setting,
                                      _keep_made, _place_live, _shown_rows, _with_live,
                                      _change_queued, _handle, _offer, _queue_add, _read_choices, _steer, control,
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

    def snapshot(self) -> Snapshot:
        earlier = None
        times = {}
        unsupported = False
        with self._lock:
            try:
                # One budget for the status, the lists and the second status together, below the ten seconds after
                # which the bridge client gives up. The saved file is on the local disk and takes none of it.
                budget = time.monotonic() + SNAPSHOT_SECONDS
                # Only retry a read on a stale connection. Never replay a submission or approval.
                connected = self._ws is not None
                try:
                    status = self._status(deadline=budget - RECOVERY_SECONDS)
                except RuntimeError as exc:
                    if not connected or not isinstance(exc.__cause__, ConnectionError):
                        raise
                    status = self._status(deadline=budget - RECOVERY_SECONDS)
                if status not in {"active", "idle"}:
                    self._disconnect()
                    raise RuntimeError("The registered Codex thread is not loaded")
                if status == "idle" and self.supports_settings and self.allow_send:
                    limit = _rpc_deadline.set(budget)
                    try:
                        status = self._read_choices(status)
                    finally:
                        _rpc_deadline.reset(limit)
                status = self._join_turn(status, budget)
                earlier, unsupported, status = self._saved_page(status)
                times = self._turn_times
                for item_id in self._live.keys() & self._events.keys():
                    stored, live = self._events[item_id], self._live[item_id]
                    keep_diff(live, stored)
                    if stored.get("duration_seconds") is not None and live.get("_reply"):
                        live["duration_seconds"] = stored["duration_seconds"]
                    if live["role"] == "assistant" and len(live["text"]) < len(stored["text"]):
                        # The file has more of this answer than the live copy, so the saved row is shown.
                        stored["_reply"] = live.get("_reply", False)
                        self._live.pop(item_id)
            except RuntimeError:
                status = "unavailable"
                self._pending.clear()
            events = self._shown_rows()
            self._place_live(events)
            turn = self._active_turn() if status == "active" else None
            result: Snapshot = {
                "events": display_events(events, times),
                "pending": [],
                "status": {"active": "Working", "idle": "Connected"}.get(status, "Codex unavailable"),
                "send": self.allow_send and status in {"active", "idle"},
                "generation": self._generation,
                "delivery": None,
            }
            self._approval_rows(result, turn)
            if unsupported:
                result["status"] = "This Codex version is not supported yet."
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
            if self.allow_controls and status in {"active", "idle"}:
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
                if not enabled() or generation != self._generation:
                    return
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
                names, digest = pictures.names(paths), pictures.digest(text)

                def receipt():
                    for item, proof in self.picture_evidence.items():
                        if (pictures.is_name(item) and proof["turn"] == turn and proof["names"] == names
                                and proof["hash"] == digest and sent_at - 2 <= proof["time"] <= time.time() + 2):
                            return item

                def look():
                    item = receipt()
                    if not item and not self._thread_path:
                        self._picture_deadline = deadline
                        try:
                            self._status(deadline=deadline)
                        finally:
                            self._picture_deadline = None
                        item = receipt()
                    if not item and self._thread_path:
                        reader = Rollout(self._thread_path, self.thread_id)
                        try:
                            found = reader.read(self._root, self._file_owner, self._rollout, None,
                                                set(self.generated), self._made_places.copy())
                        except (OSError, ValueError, RecursionError, TypeError, KeyError):
                            found = False
                        if found is False:
                            raise RuntimeError("Codex history unavailable")
                        if found is not None:
                            self.picture_evidence.update(reader.evidence)
                        item = receipt()
                    if item and (self.thread_id, self._generation) == (thread, generation):
                        attempt.state, attempt.message = "delivered", item

                thread = params["threadId"]
                if (self.thread_id, self._generation) != (thread, generation):
                    return
                deadline = time.monotonic() + 3
                look()

            # Snapshots can read the conversation and collect receipts while this send waits.
            while attempt.state == "unsure":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                time.sleep(min(0.2, remaining))
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._lock.acquire(timeout=remaining):
                    return
                try:
                    if (self.thread_id, self._generation) != (thread, generation) or time.monotonic() >= deadline:
                        return
                    look()
                finally:
                    self._lock.release()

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
            if not self.allow_send or status not in {"active", "idle"} or generation != self._generation:
                raise ValueError("Codex input is unavailable")
            self._queued.pop((edit_reference, generation), None)  # The name now belongs to this send.
            # From here an input goes out, so a lost answer is a RuntimeError.
            if turn_id:
                word = self._steer(turn_id, text)
                if word == "taken":
                    return "turn"
                if word != "refused":
                    raise RuntimeError("Could not confirm delivery to the current turn")
            if generation != self._generation or not self.allow_send:
                raise ValueError("Codex input is unavailable")
            return self._queue_add(text, status, edit_reference)
