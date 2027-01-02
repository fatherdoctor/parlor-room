"""Codex events, turn history, and shared protocol values."""

import json
import re
import shlex
import time
from collections import OrderedDict
from dataclasses import dataclass

from . import files, pictures
from .codex_adapter_more import short_line
from .masking import mask_text
from .messages import MAX_TEXT, display_text
from .snapshot import diff_counts, file_changes, line_count, session_context, shown_answer, transcript_detail
from .transcript_parts import (
    COMPACTED, DisplayRow, codex_call, codex_context, codex_ids, codex_item, codex_message, codex_seconds,
    recorded_time,
)


MAX_FRAME = 4 * 1024 * 1024
MAX_EVENTS = 80
# The longest wait to open one connection, from the connect to the end of the upgrade.
OPEN_SECONDS = 4
# The short line for a picture that is too large to show, which the trim of a snapshot line still knows by its ID.
TOO_LARGE_ID = "picture-too-large"
TOO_LARGE_TEXT = "A picture that is too large to show here"


class FrameTooLarge(ConnectionError):
    """The app-server sent one frame of more than `MAX_FRAME` bytes."""


APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
USER_INPUT = "item/tool/requestUserInput"
ELICITATION = "mcpServer/elicitation/request"
# Each request that the terminal asks the person about. The last one never has a card: it grants more than one action.
REQUESTS = APPROVALS | {USER_INPUT, ELICITATION, "item/permissions/requestApproval"}
TOOLS = {"commandExecution": "Command", "fileChange": "File change", "mcpToolCall": "Tool call",
         "dynamicToolCall": "Tool call", "webSearch": "Web search"}
# In the place of a parsed record: it has not the form of a Codex rollout that the transcript reader knows.
UNSUPPORTED = object()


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


def display_events(events, times):
    seen = set()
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


class CodexRejected(RuntimeError):
    """The server explicitly rejected a known request."""


# A picture that Codex showed with `parlor-room show` (`show.py`). The command kept it for no chat yet; the first
# thread whose own finished command item is that command, with the printed line as its output, gets it, once.
SHOWN_LINE = re.compile(r"Shown in the chat: ([0-9a-f]{32})(?: [^\n]*)?")
SHELLS = frozenset(("sh", "bash", "dash", "ksh", "zsh"))
# Match quoted and escaped characters before checking for shell operators and command substitution.
SHOW_SCRIPT = re.compile(r"""(?:'[^']*'|"(?:\\.|[^"\\`$]|\$(?!\())*"|\\.|[^'"\\();<>|&`#])+""")
# How many records after the place of a row are read for the finished item of its command.
SHOW_SCAN = 256
MAX_SHOWN = 1024  # The items whose answer is kept in memory. The oldest one goes first.


def is_show_script(script):
    return "\n" not in script and "\r" not in script and SHOW_SCRIPT.fullmatch(script) is not None


def show_command(command):
    """True when this is one `parlor-room show FILE ["caption"]` and nothing beside it. A command is a text, or the
    list of its words, and a shell with `-c` or `-lc` around it is taken away."""
    try:
        words = shlex.split(command, comments=False) if isinstance(command, str) else command
        if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
            return False
        script = command if isinstance(command, str) else None
        if (len(words) == 3 and words[0].rpartition("/")[2] in SHELLS
                and words[1] in ("-c", "-lc")):
            script = words[2]
            if isinstance(command, str) and not is_show_script(command):
                return False
        if script is not None:
            if not is_show_script(script):
                return False
            words = shlex.split(script, comments=False)
            while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
                words.pop(0)
    except ValueError:
        return False
    return len(words) in (3, 4) and words[0].rpartition("/")[2] == "parlor-room" and words[1] == "show"


def shown_picture(item):
    """The ID that a finished command item printed as its own `parlor-room show`, or None. The item has the form of a
    live `commandExecution` or of a saved `CommandExecution`. A line in a message, in a printed file or in the
    output of another command is none."""
    if item.get("type") not in ("commandExecution", "CommandExecution") or item.get("status") != "completed":
        return None
    if item.get("exitCode", item.get("exit_code")) not in (0, None) or not show_command(item.get("command")):
        return None
    output = item.get("aggregatedOutput", item.get("aggregated_output"))
    lines = [line for line in output.splitlines() if line.strip()] if isinstance(output, str) else []
    found = [SHOWN_LINE.fullmatch(line.rstrip()) for line in lines]
    return found[0][1] if len(found) == 1 and found[0] else None


def bind_shown(self, name, item):
    """Bind the picture of this finished item of the registered thread. The ID for `generated`; False when the item
    shows none or its ID is not this item's to take; None when the folder could not say, so a later look asks again."""
    receipt = shown_picture(item)
    if receipt is None or not pictures.is_name(name):
        return False
    try:
        return receipt if pictures.Owner().bind(receipt, self.thread_id, name) else False
    except (OSError, ValueError, RuntimeError, ImportError, pictures.Refusal):
        return None


def keep_shown(self, name, receipt):
    """Name the bound picture of an item in `generated`, beside the pictures that Codex made."""
    self.generated[name] = receipt
    # The read of the saved file judges the newest record of each item of `generated` as a picture that Codex made,
    # and removes the receipt of an item without one (`_saved_page`, `_keep_made`). A place after every record
    # keeps the records of this item from that judgment. `_reset_history` forgets both, and a view gives both again.
    getattr(self, "_made_places", {})[name] = float("inf")


def shown_live(self, item):
    """A finished item that a notification of this thread brought. Only an adapter that keeps receipts binds: the
    bridge of the owner."""
    name = item.get("id")
    if getattr(self, "save_generated", True) is not None or not isinstance(name, str):
        return
    if receipt := bind_shown(self, name, item):
        keep_shown(self, name, receipt)


def saved_item(self, name):
    """The finished command item with this ID in the saved file of the thread, from the place of its row on. None
    when the file has none yet; False when the record belongs to another thread."""
    from . import transcript
    from .codex_adapter_third import open_rollout

    place = self._positions.get(name)
    if type(place) is not int or name in self._placed or not self._thread_path:
        return None
    with open_rollout(self._root, self._thread_path, self._file_owner) as (source, _):
        head = json.loads(source.readline(transcript.MAX_TAIL + 1))
        if head.get("type") != "session_meta" or head["payload"].get("id") != self.thread_id:
            return None
        source.seek(place)
        for _ in range(SHOW_SCAN):
            line = source.readline(transcript.MAX_RECORD + 1)
            if not line.endswith(b"\n"):
                # The end of the file, or a record that is too long to be this one: go to its end.
                while line and not line.endswith(b"\n"):
                    line = source.readline(transcript.MAX_RECORD + 1)
                if not line:
                    return None
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            payload = row.get("payload") if isinstance(row, dict) and row.get("type") == "event_msg" else None
            item = payload.get("item") if isinstance(payload, dict) and payload.get("type") == "item_completed" else None
            if isinstance(item, dict) and item.get("id") == name and item.get("type") == "CommandExecution":
                return item if payload.get("thread_id") == self.thread_id else False
    return None


def shown_saved(self, view):
    """Give `generated` the pictures of the `parlor-room show` rows of this view, from the saved file of the thread;
    the same view. An item is judged once in the life of this adapter, and the binding itself is on the disk, so a
    new bridge finds it again."""
    rows = view.get("events") if isinstance(view, dict) else None
    if not isinstance(rows, list) or getattr(self, "_legacy", True):
        return view
    with self._lock:
        known = vars(self).setdefault("_shown", OrderedDict())
        for row in rows:
            name = row.get("id") if isinstance(row, dict) else None
            if (not isinstance(name, str) or row.get("kind") != "tool" or row.get("failed")
                    or "parlor-room" not in str(row.get("text"))):
                continue
            if name not in known:
                try:
                    item = saved_item(self, name)
                    found = item if item is None else bind_shown(self, name, item) if item else False
                except (OSError, ValueError, RecursionError, TypeError, KeyError, AttributeError):
                    found = None
                if found is None:
                    continue
                known[name] = found
                if len(known) > MAX_SHOWN:
                    known.popitem(last=False)
            if known[name]:
                keep_shown(self, name, known[name])
    return view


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
        elif (found := files.attached(text)) and len(found[1]) <= pictures.MAX_PICTURES:
            # No picture marker here: the message names the pictures of the helper in its own text, and the words
            # before the first of those lines are the message that the send hashed.
            self._remember_pictures(raw, notice or {}, turn_id, found[0], found[1])
    elif item_type == "imageGeneration":
        text = "Picture made"
        encoded = raw.get("result")
        if isinstance(encoded, str) and encoded and item_id not in self.generated:
            self.generated.update(self._keep_made({item_id: encoded}, self.thread_id))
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
            if raw.get("phase") in ("commentary", "final_answer"):
                event["phase"] = raw["phase"]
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


def _event(self, message):
    method, params = message["method"], message.get("params")
    if not isinstance(method, str) or not isinstance(params, dict) or params.get("threadId") != self.thread_id:
        return
    if method in ("thread/closed", "turn/started", "turn/completed", "thread/status/changed"):
        self._revision += 1
        self._targets.pop("stop", None)
    if method in REQUESTS:
        self._ask(message, params)
    elif method == "serverRequest/resolved":
        self._resolve(params.get("requestId"))
    elif method == "thread/settings/updated":
        settings = params.get("threadSettings")
        profile = settings.get("activePermissionProfile") if isinstance(settings, dict) else None
        profile = profile.get("id") if isinstance(profile, dict) else None
        profile = profile if short_line(profile) else None
        if profile != self._permissions:
            self._targets.pop("permission_mode", None)  # Even when a later report brings the old value back.
        self._permissions = profile
    elif method == "thread/closed":
        self._live_status = "notLoaded"
        self._permissions = None
        self._pending.clear()
        self._live.clear()
        self._changes.clear()
        self._turn_id = None
    elif method == "thread/status/changed":
        status = params.get("status")
        self._live_status = status.get("type") if isinstance(status, dict) else None
        if not isinstance(status, dict) or status.get("type") != "active":
            self._pending.clear()
            self._changes.clear()
            self._turn_id = None
    elif method in {"turn/completed", "turn/started"}:
        turn = params.get("turn", {})
        if isinstance(turn, dict) and (method == "turn/completed" or turn.get("id") != self._ended):
            self._remember_turn_time(turn, pending=method == "turn/started")
            if method == "turn/completed":
                self._pending = {key: row for key, row in self._pending.items() if row.turn != turn.get("id")}
                if isinstance(turn.get("id"), str) and turn["id"]:
                    self._ended = turn["id"]
                if turn.get("id") == self._turn_id:
                    self._changes.clear()
                    self._turn_id = None
                if not self._turn_id and self._live_status == "active":
                    self._live_status = None  # That word was for the turn that ended now.
            elif isinstance(turn.get("id"), str) and turn["id"]:
                self._live_status = "active"
                self._started_during_read = turn["id"]
                if turn["id"] != self._turn_id:
                    self._select_requests(turn["id"])
                self._turn_id = turn["id"]
    elif method in {"item/started", "item/completed"}:
        item = params.get("item")
        self._remember(item, self._live, params.get("turnId"), params)
        if (method == "item/started" and isinstance(params.get("turnId"), str)
                and self._turn_id in (None, params["turnId"])
                and isinstance(item, dict) and item.get("type") == "fileChange" and isinstance(item.get("id"), str)):
            self._remember_changes((params["turnId"], item["id"]), item.get("changes"))
        if method == "item/completed" and isinstance(item, dict):
            shown_live(self, item)
            for row in list(self._pending.values()):
                if (row.turn, row.item) == (params.get("turnId"), item.get("id")):
                    self._resolve(row.request)
    elif method == "item/agentMessage/delta":
        item_id, delta = params.get("itemId"), params.get("delta")
        if isinstance(item_id, str) and isinstance(delta, str):
            existing = self._live.get(item_id, self._events.get(item_id, {}))
            phase = "commentary" if existing.get("_reply") is False else None
            self._remember({"id": item_id, "type": "agentMessage", "phase": phase,
                            "text": existing.get("text", "") + delta},
                           self._live, params.get("turnId"))


def _status(self, deadline=None):
    if self.thread_id != self._registered:
        self._disconnect()
        self._answered.clear()
        self._registered = self.thread_id
        self._ended = None
        self._received.clear()
        self._diffs.clear()
    self._live_status = None
    self._started_during_read = None
    self._context = {}
    waiting = set(self._pending)
    response = self._call("thread/read", {"threadId": self.thread_id, "includeTurns": False}, deadline=deadline)
    thread = response.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != self.thread_id:
        self._disconnect()
        raise RuntimeError("App-server returned a different conversation")
    # No branch: `gitInfo` holds that of the moment when the thread was created. This answer has no permissions.
    self._context = session_context({"model": thread.get("model"), "effort": thread.get("reasoningEffort")})
    self._cwd = thread.get("cwd")
    self._select_history(thread)
    status = thread.get("status")
    state = status.get("type") if isinstance(status, dict) else None
    # Only the owner or a notification on this connection can identify a running turn.
    if self._live_status is not None:
        state = self._live_status
    self._answer_failed = state == "systemError"
    if self._answer_failed:
        # The last answer failed for good. Codex keeps this word until the next turn starts: no turn runs, and a
        # message starts one. `_queue_add` gives that message to the queue.
        state = "idle"
    active = thread.get("activeTurn")
    current = thread.get("activeTurnId")
    if isinstance(active, dict):
        current = active.get("id")
    if not current and isinstance(status, dict):
        current = status.get("turnId") or status.get("activeTurnId")
    # A status notification alone cannot confirm a cached ID over a different ID in the reply.
    if self._live_status == "active" and self._turn_id and self._turn_id == self._started_during_read:
        current = self._turn_id
    if current and current == self._ended:
        # The reply is from before the end of this turn. Only a later event can say that another one runs.
        current = None
        if state == "active" and self._live_status is None and not self._turn_id:
            state = "idle"
    if state != "active":
        self._targets.pop("stop", None)
        self._turn_id = self._stopped = None
        if state != "idle":  # Only a live event ends a request that waits: until then a setting stays as it is.
            self._pending.clear()
        self._changes.clear()
    else:
        if isinstance(current, str) and current and current != self._turn_id:
            self._select_requests(current)
            self._targets.pop("stop", None)
            self._turn_id = current
        if isinstance(active, dict) and active.get("id") == self._turn_id:
            self._remember_turn_time(active, pending=True)
    if not self._turn_id:
        # An existing request still blocks a setting until a live event ends it.
        # Never carry an unconfirmed request into another read.
        self._pending = {key: row for key, row in self._pending.items() if key in waiting}
    if self._joined and (not self.allow_approvals or self._joined != (self.thread_id, self._turn_id)):
        self._unsubscribe(deadline)
    return state


def _remember_turn_time(self, row, *, pending=False):
    turn_id = row.get("id")
    if isinstance(turn_id, str):
        timing = turn_timing(row, pending=pending)
        previous = self._turn_times.get(turn_id, TurnTiming())
        self._turn_times[turn_id] = TurnTiming(timing.started_at or previous.started_at,
                                               timing.duration_seconds, timing.pending)
        if len(self._turn_times) > 2 * MAX_EVENTS:
            self._turn_times.pop(next(iter(self._turn_times)))


def earlier_page(self, generation, before):
    if not isinstance(before, str) or not 0 < len(before) <= 256:
        raise ValueError("Invalid history position")
    with self._lock:
        if (not generation or generation != self._generation or (status := self._status()) not in {"active", "idle"}
                or generation != self._generation):
            raise ValueError("The conversation changed")
        return self._saved_page(status, before)


def _active_turn(self):
    """The turn that a reply or a notification of this connection named, and that no Stop has ended."""
    if not self._turn_id or self._turn_id == self._stopped:
        return None
    timing = self._turn_times.get(self._turn_id, TurnTiming())
    return {"id": self._turn_id, "startedAt": timing.started_at}


def _current_turn(self):
    turn = self._active_turn()
    return turn["id"] if turn else None
