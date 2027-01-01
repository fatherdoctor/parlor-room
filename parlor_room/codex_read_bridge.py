"""Share one registered Codex conversation through an owner socket.

The bridge also answers the room's wake (room design, section 4.4, "The Codex wake in the bridge"): one request
`{"type": "wake", "id": "<32 hex>", "cause": "operator" or "auto"}` that holds no text. The bridge itself supplies
the one fixed line and adds it to the thread's native queue. A wake has its own owner switch (`wake_enable_file`)
and its own adapter flag (`allow_wake`); neither turns on `allow_send` or Stop, and the send switch
does not turn on a wake. The owner's limits by cause are those of `room/wake_stamp.py`, in the same stamp file
form as the wake endpoint of a terminal session.

**A turn that runs** (room design "rooms from the page", section 6). The form is that of the terminal endpoint: a
plain wake of the operator that finds a running turn is answered `busy` with `"turn": true`, and nothing is written.
The room may then ask a second time, in the same attempt, with the key `"turn": true`; the bridge steers the running
turn with the fixed line (`turn/steer` with that turn's ID). A refusal of Codex falls back to one `thread/queue/add`
as before; no answer is `unconfirmed`, and no second line follows. The cause `auto`, and `operator` without a member
file that pins a local room, go to the queue as before, with or without the key.

A room from before sends no key and does not read the answer's key: it would see `busy` for as long as the turn
runs. So the bridge offers the turn once. A plain wake of the operator that comes within `OFFER_SECONDS` after an
offer that nobody took goes to the queue as before: such a room loses one look (5 seconds) and nothing else. A
bridge from before never gets the key, because it never offers.

**One queued send can change** (the optional operation of this bridge). A snapshot with `send` also offers
`"edits": true` while the adapter can change a queued send. A send packet may then carry the name of its one send
under `"edit"`; the answer keeps its existing words and adds whether the adapter registered a handle for that name.
The `edit_queued`, `remove_queued` and `queued_handle` packets then change or ask that one send by the name, and
the answer carries the adapter's own word: "edited", "removed", "gone", "refused" or "uncertain". A bridge from
before offers no change, answers such a packet with `{"accepted": false}`, and a refusal writes nothing, also not
for a second request. Read-only clients, sends without a name and Stop stay on their existing paths.

**A picture that Codex showed** (`parlor-room show`, docs/linking-agents.md). The command keeps the picture in the
folder of this account for no chat yet. The bridge binds its ID to this thread and the item, once and on the disk,
when the finished command item of this thread is that command and its output is the printed line; the `picture`
request then gives the bytes as for a picture that Codex made. A bridge that starts later finds the binding again.

**The reason of `health`** (docs/designs/relink-after-a-restart.md, section 8). `old_server`: the process of the note
`app_server.json` answers at the app-server socket. The note lies beside the member file, and `onboard/attend.py`
writes it. `not_open`: Codex answers, and the thread is not loaded in it. The bridge never loads one. Else None.
"""

import argparse
from contextlib import nullcontext
from copy import copy
import json
import math
import os
import re
import stat
import time
import socket
import socketserver
import threading
import uuid
from bisect import bisect_right
from pathlib import Path

from . import files, pictures
from .audit import audit
from .codex_adapter import CodexAdapter, CodexRejected
from .codex_adapter_parts import shown_saved
# The size limit of a snapshot line and the small checks lie in the parts module; this module still gives each name.
from .codex_read_bridge_parts import (CUT_MARK, SIZE_NOTICE, check_endpoint, checked_events, cut_text, input_enabled,
                                      recent_rows, server_at, snapshot_bytes, stamped_before, stamped_since, wire_json)
# The client of the bridge lies in the more module; this module still gives each of its names.
from .codex_read_bridge_more import MAX_PENDING, CodexBridgeAdapter as BridgeClient, decision_reply, fits
from .codex_adapter_third import Superseded, input_gate
from .local_socket import clear_socket, peer_identity, peer_uid, unix_server
from .masking import mask_text
from .messages import MAX_JSON, validate_message
from .onboard import member_files
from .permission_relay import separated
from .snapshot import DecisionRefused, SHORTENED, Snapshot, session_context

try:
    # The only room file an adapter uses; it imports the standard library only.
    from .room import wake_stamp
except ImportError:
    # `wake_stamp` needs `fcntl`. The Windows read link imports this module for its read helpers and never
    # wakes; without the stamp every wake is refused with `unavailable`.
    wake_stamp = None


REQUEST = b"snapshot\n"
HEALTH_REQUEST = b"health\n"
MAX_SNAPSHOT = 8 * 1024 * 1024

CLOCK = time.time

# The private note in the folder of an agent that names the old app-server which did not end.
SERVER_NOTE = "app_server.json"
# The reasons of a `health` answer, beside None.
OLD_SERVER = "old_server"
NOT_OPEN = "not_open"

# The only text a wake ever adds to the queue. It is the constant of `room/wake_paste.py` (design section 4.7),
# written again here because an adapter imports no room file but `wake_stamp`; a test holds the two equal.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'
WAKE_KEYS = {"type", "id", "cause"}
# The one key more that a wake request can hold, and only with the value true: the line may go into a running turn.
TURN_FIELD = "turn"
# For this long after an offer of the turn that nobody took, the next plain wake of the operator goes to the queue.
# A room from before looks again 5 to 30 seconds after `busy`.
OFFER_SECONDS = 60
WAKE_CAUSES = ("operator", "auto")
# Every word of a wake answer. `unconfirmed` alone means that the line may be in the queue.
WAKE_REASONS = ("off", "busy", "unavailable", "floor", "unconfirmed")
# The wait of a `floor` answer whose stamp named none: the shortest rule of the stamp file.
FLOOR_SECONDS = 10
# A line that is added to the queue of a loaded, idle thread starts one turn by itself; during a turn it runs in the
# next one. Seen on a scratch thread with app-server 0.179.0. In a thread that is not loaded it would only wait, so such
# a thread is `unavailable`. The wake never calls `thread/queue/start`: the server has taken the line by then.

# The optional change of one queued send: the packets below and their answers are Parlor's envelope, and the one
# question of the row and the one change of it are adapted from `edit_queued_message` and `delete_queued_message`.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/server.py
# Revision: c2d381147c03
# License: MIT, its full text is in NOTICE.
# Copyright (c) 2026 Yoav Mor
# Copyright (c) 2026 The Backshop
# Changed: the row is in the native queue of Codex and is found by the ID Codex gave the send, under the name the
# send packet carried. The peer, the packet shape, the generation and the send switch are the bridge's own.
MUTATIONS = ("edit_queued", "remove_queued", "queued_handle")
# The adapter methods the three packets above use; all three must be there for any of them to run.
MUTATION_METHODS = ("queued_handle", "edit_queued", "remove_queued")
# The key of a negotiated send packet that carries the name of its one send, and the longest such name.
EDIT_KEY = "edit"
MAX_REFERENCE = 64


class CodexBridgeAdapter(BridgeClient):
    read_unlocked = nullcontext
    revision = 0
    seen = None  # The generation of the last snapshot.

    def submit(self, request):
        self.revision += 1
        return super().submit(request)

    def send_pictures(self, *args, **kwargs):
        self.revision += 1
        return super().send_pictures(*args, **kwargs)

    def _read(self, method, *args):
        # The client updates capabilities and receipts while decoding. Publish them together.
        # A page, the read with arguments, discards no refresh and publishes only what belongs to its rows.
        page = bool(args)
        if not page:
            self.revision += 1
        pending = copy(self)
        try:
            with self.read_unlocked():
                result = method(pending, *args)
        finally:
            if (pending.seen != self.seen) if page else (pending.revision != self.revision):
                raise Superseded()
        if page:
            self.picture_evidence, self.generated = pending.picture_evidence, pending.generated
        else:
            self.__dict__.update(vars(pending))
            self.seen = result.get("generation")
        return result

    def snapshot(self):
        return self._read(BridgeClient.snapshot)

    def earlier_page(self, generation, before):
        return self._read(BridgeClient.earlier_page, generation, before)


class HealthCodexAdapter(CodexAdapter):
    supports_settings = False
    _answer_switch = None  # The approvals switch, only while `answer` runs.

    def __init__(self, socket_path, thread_id, *args, allow_wake=False, **kwargs):
        super().__init__(socket_path, thread_id, *args, **kwargs)
        # Its own flag: `allow_send` and `allow_controls` neither set it nor follow it.
        self.allow_wake = allow_wake is True
        self.health_reason = None  # the word of the last `health_available`

        # Decisions hold the generation check across the adapter's own locking decide call.
        self._lock = threading.RLock()

    # A view also binds the pictures of its finished `parlor-room show` commands to this thread (`shown_saved`).

    def snapshot(self):
        return shown_saved(self, super().snapshot())

    def earlier_page(self, generation, before):
        return shown_saved(self, super().earlier_page(generation, before))

    def _status(self, deadline=None):
        status = super()._status(deadline)
        # A decision can spend seconds waiting for the current turn. Check again after that read.
        if self._answer_switch is not None and not self._answer_switch():
            raise DecisionRefused("disabled")
        return status

    def answer(self, request, enabled):
        with self._lock:
            if not enabled():
                return {"accepted": False, "reason": "disabled"}
            self._answer_switch = enabled
            try:
                return decision_reply(self, request)
            finally:
                self._answer_switch = None

    def _ask(self, message, params):
        super()._ask(message, params)
        # A repeated request can acquire its first card. Never displace an earlier offer to make room.
        cards = [(key, row) for key, row in self._pending.items() if row.card]
        for key, row in cards:
            if row.request == message.get("id") and (len(cards) > MAX_PENDING or not fits(row.card)):
                self._pending[key] = row._replace(card=None)

    def health_available(self):
        """Use the existing metadata read without fetching turns or a snapshot."""
        with self._lock:
            self.health_reason = None
            try:
                status = self._status()
                if status == "notLoaded":
                    self.health_reason = NOT_OPEN
                return status in {"active", "idle"}
            except (OSError, RuntimeError, ValueError, RecursionError):
                self._disconnect()
                return False

    def wake(self, fixed_line, take_stamp, give_back_stamp, turn=None):
        """Add the one wake line to the thread's native queue; `(word, retry_after)`.

        The word is `accepted` or a reason of the wake contract. `take_stamp()` gives a `wake_stamp.Taken` and
        is called once, after the thread state is known and before the line is written; `give_back_stamp(line)`
        is called only when the app-server itself refused the line. This method takes no other text and does
        not look at `allow_send`.

        `turn` says what to do when a turn runs. None: the queue, as always. "offer": write nothing and answer
        the word `offer`. "steer": give the running turn the line with its ID; when Codex refuses that, the
        queue gets the line once; when no answer comes, the word is `unconfirmed` and nothing more is written.
        Without a running turn all three add the line to the queue.
        """
        if fixed_line != WAKE_LINE:
            raise ValueError("A wake adds the fixed line only")
        if turn not in (None, "offer", "steer"):
            raise ValueError("A wake knows the turn words offer and steer")
        if self.allow_wake is not True:
            return "off", None
        with self._lock:
            try:
                status = self._status()
            except RuntimeError:
                # No connection, a refused read or another thread: nothing was written.
                return "unavailable", None
            except Exception:
                self._disconnect()
                return "unavailable", None
            if status not in ("active", "idle"):
                return "unavailable", None
            turn_id = None
            if turn is not None and status == "active":
                try:
                    turn_id = self._current_turn()
                except CodexRejected:
                    turn_id = None  # Only the read was refused: the queue takes the line as before.
                except RuntimeError:
                    return "unavailable", None  # The connection was lost at a read: nothing was written.
                except Exception:
                    self._disconnect()
                    return "unavailable", None
            if turn == "offer" and turn_id:
                return "offer", None
            try:
                taken = take_stamp()
            except Exception:  # The stamp could not be taken, so no line goes out.
                return "unavailable", None
            if getattr(taken, "allowed", None) is not True or not isinstance(getattr(taken, "line", None), str):
                if getattr(taken, "reason", None) == "floor":
                    return "floor", getattr(taken, "retry_after", None)
                if getattr(taken, "reason", None) == "off":
                    # A switch that is a function said no at its second question: nothing was written.
                    return "off", None
                return "unavailable", None
            # From here the stamp line is written and synced: a crash or a restart gives no free wake.
            if turn == "steer" and turn_id:
                word = self._steer(turn_id, WAKE_LINE)
                if word == "taken":
                    return "accepted", None
                if word != "refused":
                    # The turn may have the line: never a second one.
                    return "unconfirmed", None
                # Codex certainly has nothing: the turn ended, or it is a review or a compaction.
            try:
                self._call("thread/queue/add", {
                    "threadId": self.thread_id,
                    "clientUserMessageId": str(uuid.uuid4()),
                    "input": [{"type": "text", "text": WAKE_LINE, "text_elements": []}],
                })
            except CodexRejected:
                # The app-server answered this request with an error: the line is not in the queue.
                try:
                    give_back_stamp(taken.line)
                except Exception:  # The place stays used: one wake fewer, never one more.
                    audit("wake_stamp", "give_back_failed")
                return "unavailable", None
            except Exception:
                # A lost connection, a timeout or a bad answer: the line may be in the queue. The stamp stays.
                return "unconfirmed", None
            return "accepted", None


class CodexWake:
    """The owner's wake settings of one bridge: the wake switch, the stamp file and the member file."""

    KEYS = ("wake_enable_file", "stamp_file", "member_file", "operator_wakes_per_hour")

    def __init__(self, enable_file, stamp_file, member_file=None, operator_wakes_per_hour=120,
                 send_enable_file=None, switch=None):
        if switch is not None and not callable(switch):
            raise ValueError("The wake switch is a function or the enable file")
        # The wake switch as a function with no argument, or None for the enable file. Only the helper of an agent
        # (`onboard/attend.py`) gives one; the function is then asked and the file is never read.
        self.switch = switch
        paths = [enable_file, stamp_file] + ([] if member_file is None else [member_file])
        if any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
            raise ValueError("Each path of the wake settings must be absolute")
        others = paths if send_enable_file is None else [*paths, send_enable_file]
        if any(self.same(first, second) for index, first in enumerate(others) for second in others[index + 1:]):
            raise ValueError("The wake switch, the stamp file, the member file and the send switch are four files")
        if type(operator_wakes_per_hour) is not int:
            raise ValueError("The operator wakes of an hour must be 1 to 336")
        if wake_stamp is None:
            raise ValueError("This host has no wake stamp, so the bridge cannot wake")
        folder = os.lstat(Path(stamp_file).parent)
        if (not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid()
                or stat.S_IMODE(folder.st_mode) & 0o077):
            raise ValueError("The stamp file must lie in an owner-only folder")
        self.enable_file = enable_file
        self.stamp_file = stamp_file
        self.member_file = member_file
        self.limits = wake_stamp.Limits(operator_per_hour=operator_wakes_per_hour)
        self.offered = None  # the time of an offer of the turn that nobody took yet; in memory only

    @classmethod
    def from_config(cls, config, send_enable_file=None, switch=None):
        """The settings of a bridge file, or None for a bridge whose owner named no wake switch. `switch` is a
        function in the place of that switch."""
        if config.get("wake_enable_file") is None:
            if any(config.get(key) is not None for key in cls.KEYS):
                raise ValueError("The wake keys need wake_enable_file")
            return None
        if config.get("stamp_file") is None:
            raise ValueError("A wake switch needs stamp_file")
        return cls(config["wake_enable_file"], config["stamp_file"], config.get("member_file"),
                   config.get("operator_wakes_per_hour", 120), send_enable_file, switch)

    def on(self):
        """The wake switch now: the enable file, or the answer of the function, where only True means yes."""
        if self.switch is None:
            return input_enabled(self.enable_file)
        return self.switch() is True

    @staticmethod
    def same(first, second):
        if os.path.abspath(first) == os.path.abspath(second):
            return True
        try:
            return os.path.samefile(first, second)
        except OSError:
            return False

    def honors_operator(self):
        """`operator` counts only when the owner's own member file pins a local room; else the wake is `auto`."""
        if self.member_file is None:
            return False
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            with os.fdopen(os.open(self.member_file, flags), "rb") as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    return False
                raw = source.read(MAX_JSON + 1)
            member = json.loads(raw) if len(raw) <= MAX_JSON else None
        except (OSError, ValueError, RecursionError):
            return False
        return isinstance(member, dict) and member.get("kind") == "local"

    def attempt(self, adapter, cause, turn=False):
        """One wake attempt; `(word, retry_after)`. The switch comes first, so a wake that is off reads nothing.

        `turn` is the key of the request. The word `offer` means: a turn runs, nothing was written, and a second
        request with the key would steer it. Only a cause `operator` that the owner honors offers or steers.
        """
        if not self.on() or getattr(adapter, "allow_wake", None) is not True:
            return "off", None
        if wake_stamp is None:
            return "unavailable", None
        cause = "operator" if cause == "operator" and self.honors_operator() else "auto"

        def take_stamp():
            # The adapter calls this right before it writes the line. A function is asked again here: its first
            # answer is not kept. An enable file is read once, as before.
            if self.switch is not None and not self.on():
                return wake_stamp.Taken(False, "off")
            return wake_stamp.take(self.stamp_file, cause, "live", self.limits, CLOCK())

        def give_back_stamp(line):
            wake_stamp.give_back(self.stamp_file, line)

        if cause != "operator":
            # An agent's message, a handoff and a repeat never reach a running turn.
            return adapter.wake(WAKE_LINE, take_stamp, give_back_stamp)
        offered, self.offered = self.offered, None
        if turn is True:
            way = "steer"
        elif offered is not None and 0 <= CLOCK() - offered < OFFER_SECONDS:
            # The last offer got no second request: the room is one from before, or it did not want the turn.
            way = None
        else:
            way = "offer"
        word, retry_after = adapter.wake(WAKE_LINE, take_stamp, give_back_stamp, way)
        if word == "offer":
            self.offered = CLOCK()
        return word, retry_after


def wake_request(request):
    """True for exactly `{"type": "wake", "id": "<32 hex>", "cause": "operator" or "auto"}`, and for the same
    request with the one key more `"turn": true`."""
    if not isinstance(request, dict) or set(request) - {TURN_FIELD} != WAKE_KEYS:
        return False
    if TURN_FIELD in request and request[TURN_FIELD] is not True:
        return False
    kind, request_id, cause = request["type"], request["id"], request["cause"]
    return (isinstance(kind, str) and kind == "wake"
            and isinstance(request_id, str) and re.fullmatch(r"[a-f0-9]{32}", request_id) is not None
            and isinstance(cause, str) and cause in WAKE_CAUSES)


def is_reference(value):
    """True for a name of one send that a packet can carry: a text of 1 to `MAX_REFERENCE` characters."""
    return isinstance(value, str) and 0 < len(value) <= MAX_REFERENCE


# The longest answer to `put_file`, which holds a path.
MAX_FILE_REPLY = 16 * 1024


class SnapshotRequest(socketserver.BaseRequestHandler):
    concurrent = True

    def handle(self):
        with self.request.makefile("rb") as stream:
            self.respond(stream)

    def respond(self, stream):
        self.request.settimeout(1)
        page = False
        try:
            caller = peer_uid(self.request)
            if caller not in {0, self.server.caller_uid}:
                return
            request = stream.readline(MAX_JSON + 1 if caller == self.server.caller_uid else len(HEALTH_REQUEST) + 1)
            if request == HEALTH_REQUEST:
                data = self.health_state()
            elif caller != self.server.caller_uid:
                return
            elif request == REQUEST:
                approvals = self.approvals_on()
                state = self.snapshot_state()
                data = {key: state[key] for key in ("events", "status", "generation")}
                if approvals and self.approvals_on():
                    data.update(pending=state["pending"], answered=state["answered"])
                if "earlier" in state:
                    data["earlier"] = state["earlier"]
                if "turn_started_at" in state:
                    data["turn_started_at"] = state["turn_started_at"]
                if "context" in state:
                    data["context"] = state["context"]
                data["send"] = state["send"] is True and self.send_on()
                if data["send"] and state.get("pictures") is True:
                    data["pictures"] = True
                if data["send"] and state.get("files"):
                    data["files"] = True
                if data["send"] and "controls" in state:
                    data["controls"] = state["controls"]
                # The optional change of a queued send is this helper's alone while its adapter can change one.
                if data["send"] and callable(getattr(self.server.adapter, "edit_queued", None)):
                    data["edits"] = True
            elif len(request) <= MAX_JSON and request.endswith(b"\n"):
                payload = json.loads(request)
                if isinstance(payload, dict) and payload.get("type") == "history" and set(payload) == {"type", "generation", "before"}:
                    data = self.server.adapter.earlier_page(payload["generation"], payload["before"])
                    page = True
                elif isinstance(payload, dict) and payload.get("type") == "send_pictures":
                    records = pictures.receive(stream, payload.get("pictures"))
                    data = {"state": "unsent"}
                    if self.send_on() and pictures.is_id(payload.get("generation")):
                        data = self.server.adapter.send_pictures(payload.get("text"), payload["generation"],
                                                                 payload.get("submission"), records, self.send_on)
                elif isinstance(payload, dict) and payload.get("type") == "put_file":
                    data = self.put_file(payload, files.receive(stream, payload.get("file")))
                elif isinstance(payload, dict) and payload.get("type") == "picture":
                    adapter = self.server.adapter
                    value, call = payload.get("picture"), payload.get("call")
                    if not pictures.is_id(value) or not pictures.is_name(call) or adapter.generated.get(call) != value:
                        return
                    body, caption = pictures.redeem(value, adapter.thread_id, call)
                    head = {"id": payload.get("id"), "accepted": True, "caption": caption, "size": len(body)}
                    self.request.sendall(wire_json(head) + b"\n" + body)
                    return
                elif isinstance(payload, dict) and payload.get("type") == "wake":
                    # Never `submit`: that path takes a text, and it follows the send switch.
                    data = self.wake(payload)
                elif isinstance(payload, dict):
                    guard = input_gate.set((payload.get("generation"), self.send_on))
                    try:
                        data = self.mutate(payload) if payload.get("type") in MUTATIONS else self.submit(payload)
                    finally:
                        input_gate.reset(guard)
                else:
                    data = {"accepted": False}
            else:
                return
            if page or request == REQUEST:
                for field in ("picture_evidence", "generated"):
                    known = getattr(self.server.adapter, field, None)
                    if isinstance(known, dict) and known:
                        data[field] = {row["id"]: known[row["id"]] for row in data["events"] if row.get("id") in known}
                raw = snapshot_bytes(data, MAX_SNAPSHOT, page)
            else:
                raw = wire_json(data) + b"\n"
            self.request.sendall(raw)
        except (OSError, RuntimeError, ValueError, RecursionError, pictures.Refusal):
            return

    def health_state(self):
        available = self.server.adapter.health_available()
        if not available:
            self.count_snapshot_error()
        return {"up": True, "codex_available": available,
                "last_event_time": getattr(self.server, "last_event_time", None),
                "error_count": getattr(self.server, "snapshot_errors", 0),
                "reason": OLD_SERVER if self.old_server() else self.server.adapter.health_reason}

    def old_server(self):
        """True only while exactly the process of the note answers at the app-server socket."""
        member_file = getattr(getattr(self.server, "wake", None), "member_file", None)
        if member_file is None:
            return False
        noted = member_files.checked_process(member_files.read_private(Path(member_file).with_name(SERVER_NOTE)))
        return member_files.is_alive(noted) and server_at(self.server.adapter.socket_path)[1] == noted

    def snapshot_state(self):
        try:
            state = self.server.adapter.snapshot()
            if state["status"] == "Codex unavailable":
                self.count_snapshot_error()
            times = (event.get("timestamp") for event in state["events"])
            latest = max((stamp for stamp in times if type(stamp) is int and stamp > 0), default=0)
            previous = getattr(self.server, "last_event_time", 0) or 0
            self.server.last_event_time = max(previous, latest) or None
            return state
        except (OSError, RuntimeError, ValueError, RecursionError):
            self.count_snapshot_error()
            raise

    def count_snapshot_error(self):
        self.server.snapshot_errors = getattr(self.server, "snapshot_errors", 0) + 1

    def wake(self, request):
        """The answer to one wake request, with its `id`; one `gate_wake` record with the word and no text."""
        if not wake_request(request):
            audit("gate_request", "invalid")
            return {"id": None, "accepted": False}
        settings = getattr(self.server, "wake", None)
        offer = False
        try:
            if isinstance(settings, CodexWake):
                reason, retry_after = settings.attempt(self.server.adapter, request["cause"],
                                                       request.get(TURN_FIELD) is True)
            else:
                reason, retry_after = "off", None
        except Exception:  # Whatever failed, the queue may hold the line: never a clean "no".
            reason, retry_after = "unconfirmed", None
        if reason == "offer":
            # A turn runs and nothing was written. A room from before reads the plain `busy`.
            reason, offer = "busy", True
        if reason != "accepted" and reason not in WAKE_REASONS:
            reason = "unconfirmed"
        audit("gate_wake", reason)
        if reason == "accepted":
            return {"id": request["id"], "accepted": True}
        reply = {"id": request["id"], "accepted": False, "reason": reason}
        if offer:
            reply[TURN_FIELD] = True
        if reason == "floor":
            if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
                retry_after = FLOOR_SECONDS
            reply["retry_after"] = retry_after
        return reply

    def send_on(self):
        """The send switch now: the enable file, or the answer of the server's function, where only True means yes.
        It also stands before Stop."""
        switch = getattr(self.server, "send_switch", None)
        if switch is None:
            return input_enabled(self.server.enable_file)
        return switch() is True

    def approvals_on(self):
        switch = getattr(self.server, "approvals_switch", None)
        if switch is None:
            return False
        adapter = self.server.adapter
        with adapter._lock:
            try:
                enabled = (separated(self.server.caller_uid, os.geteuid()) and adapter.allow_send
                           and switch() is True and self.send_on())
            except Exception:
                enabled = False
            if adapter.allow_approvals and not enabled:
                adapter._disconnect()
            adapter.allow_approvals = enabled
            return enabled

    def still_on(self):
        """Right before the adapter is told to write: a function is asked again, and its first answer is not kept. An
        enable file was read at the start of the request, as before."""
        return getattr(self.server, "send_switch", None) is None or self.send_on()

    def put_file(self, request, body):
        """Keep one file while input is on. It adds nothing to the thread."""
        reply, outcome = {"accepted": False}, "refused"
        try:
            if self.send_on() and pictures.is_id(request.get("generation")):
                header = request["file"]
                reply = {"accepted": True, "path": self.server.adapter.put_file(request["generation"], header, body)}
                outcome = "accepted"
        except (OSError, ValueError, pictures.Refusal):
            outcome = "error"
        audit("gate_file", outcome)
        return reply

    def submit(self, request):
        if isinstance(request, dict) and request.get("type") == "decide":
            if getattr(self.server, "approvals_switch", None) is None:
                return {"accepted": False, "reason": "disabled"}
            return self.server.adapter.answer(request, self.approvals_on)
        if not isinstance(request, dict) or not self.send_on():
            return {"accepted": False}
        action, generation = request.get("type"), request.get("generation")
        if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
            return {"accepted": False}
        send_keys = {"type", "text", "generation"}
        try:
            if action == "send" and set(request) in (send_keys, {*send_keys, EDIT_KEY}):
                validate_message(request["text"], multiline=True)
                reference = request.get(EDIT_KEY)
                if EDIT_KEY in request:
                    # The negotiated path: the packet carries the name of this one send. A helper that cannot
                    # keep a handle refuses the packet before any write, and a second request writes nothing.
                    if not is_reference(reference) or not callable(getattr(self.server.adapter, "edit_queued", None)):
                        return {"accepted": False}
                    if not self.send_on():
                        return {"accepted": False}
                    word = self.server.adapter.send(request["text"], generation, edit_reference=reference)
                    reply = {"accepted": True}
                    if word == "queue":
                        reply["queued"] = True
                    handle = getattr(self.server.adapter, "queued_handle", None)
                    reply["handle"] = callable(handle) and handle(reference, generation) is True
                    return reply
                if not self.still_on():
                    return {"accepted": False}
                if self.server.adapter.send(request["text"], generation) == "queue":
                    return {"accepted": True, "queued": True}
            elif action == "stop" and set(request) == {"type", "token", "generation"}:
                token = request["token"]
                if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
                    return {"accepted": False}
                if not self.still_on():
                    return {"accepted": False}
                self.server.adapter.control(action, token, generation)
            else:
                return {"accepted": False}
        except (ValueError, CodexRejected):
            return {"accepted": False}
        except RuntimeError:
            return {"accepted": False, "unconfirmed": True}
        return {"accepted": True}

    def mutate(self, request):
        """One question or change of a queued send, by the name its send gave it. The peer is checked above; the
        packet shape, the generation and the send switch are checked here, and the switch again right before the
        adapter is told to write. The answer holds the adapter's own word in "result", or "handle" for the question;
        a refusal of the bridge is `{"accepted": False}`, and nothing is written for it, also not for a second
        request."""
        action = request.get("type")
        keys = {"type", "generation", "reference"} | ({"text"} if action == "edit_queued" else set())
        generation, reference = request.get("generation"), request.get("reference")
        if set(request) != keys:
            return {"accepted": False}
        if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
            return {"accepted": False}
        if not is_reference(reference):
            return {"accepted": False}
        if action == "edit_queued":
            try:
                validate_message(request["text"], multiline=True)
            except ValueError:
                return {"accepted": False}
        if not self.send_on():
            return {"accepted": False}
        adapter = self.server.adapter
        if not all(callable(getattr(adapter, name, None)) for name in MUTATION_METHODS):
            return {"accepted": False}  # A helper from before cannot change a queued send: nothing is written.
        try:
            if action == "queued_handle":
                return {"accepted": True, "handle": adapter.queued_handle(reference, generation) is True}
            if not self.send_on():
                return {"accepted": False}
            word = (adapter.edit_queued(reference, generation, request["text"]) if action == "edit_queued"
                    else adapter.remove_queued(reference, generation))
        except ValueError:
            return {"accepted": False}
        return {"accepted": True, "result": word}


def bridge_adapter(config, enable_file, wake, send_switch=None, approvals_switch=None):
    """The owner's adapter. Sends and Stop follow the send switch only, and wakes the wake switch only. A
    send switch is the enable file or a function."""
    sends = enable_file is not None or send_switch is not None
    return HealthCodexAdapter(config["app_socket"], config["thread"], allow_send=sends,
                              allow_controls=sends, allow_wake=wake is not None,
                              allow_approvals=sends and approvals_switch is not None
                              and separated(config["caller_uid"], os.geteuid()))


def open_bridge(config, send_switch=None, wake_switch=None, approvals_switch=None):
    """The bound server of one bridge file, which does not serve yet. A ValueError says why the file is refused.

    `send_switch` and `wake_switch` are functions with no argument in the place of the two enable files: the helper
    of an agent gives them. Without them the bridge reads the files, as before. The caller serves, and at the end
    closes `server.adapter` and removes the socket. Only an explicit `approvals_switch` can enable answers,
    while sends are on and the two accounts are separate.
    """
    endpoint = Path(config["read_socket"])
    caller = config["caller_uid"]
    check_endpoint(endpoint, caller)
    if os.geteuid() == 0:
        raise ValueError("Run the bridge under the registered Codex owner")
    if any(switch is not None and not callable(switch) for switch in (send_switch, wake_switch, approvals_switch)):
        raise ValueError("A switch is a function or the enable file")
    enable_file = config.get("send_enable_file")
    if enable_file is not None and not Path(enable_file).is_absolute():
        raise ValueError("Configure an absolute owner switch path")
    try:
        wake = CodexWake.from_config(config, enable_file, wake_switch)
    except (OSError, ValueError) as error:
        raise ValueError(f"The wake settings are refused: {error}") from error
    adapter = bridge_adapter(config, enable_file, wake, send_switch, approvals_switch)
    clear_socket(endpoint)
    server = unix_server(endpoint, SnapshotRequest)
    server.caller_uid = caller
    server.enable_file = enable_file
    server.send_switch = send_switch
    server.approvals_switch = approvals_switch
    server.wake = wake
    server.adapter = adapter
    # The bridge writes pictures and files for Codex as this account, and no gate has to run beside it.
    server.service_actions = pictures.owner_sweeps()
    return server


def main():
    # Here and not at the top: `terminal_owner` needs `fcntl`, and the Windows read link imports this module.
    from .terminal_owner import read_registration

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        config = read_registration(args.config)
    except (OSError, ValueError) as error:
        parser.error(f"The bridge file is refused: {error}")
    try:
        server = open_bridge(config)
    except ValueError as error:
        parser.error(str(error))
    with server:
        try:
            server.serve_forever()
        finally:
            server.adapter.close()
            Path(config["read_socket"]).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
