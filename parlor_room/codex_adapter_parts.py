"""Codex events, turn history, and shared protocol values."""

import base64
import json
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass

from . import pictures
from .codex_adapter_more import short_line
from .masking import mask_text
from .messages import MAX_TEXT, approval_field, display_text
from .snapshot import diff_counts, file_changes, line_count, session_context, shown_answer, transcript_detail


MAX_FRAME = 4 * 1024 * 1024
# Only the cursor recovery for a single item can read this much. Allow room for a base64 picture and its envelope.
MAX_ITEM_REPLY = 16 * 1024 * 1024
MAX_EVENTS = 80
# The page size of a history read and the smaller pages to ask for when one page does not fit a frame.
PAGE_LIMITS = (40, 10, 1)
# The first page size of `thread/turns/list`, for rows without items. For a conversation in the older file form the
# app-server reads the whole file again at each call of it, whatever the page size, so one page must reach past the
# newest MAX_EVENTS items.
TURN_PAGE = 100
# The most item pages one read of the newest part walks. The walk ends at the first turn older than the two-hour
# floor, which a conversation reaches within a few pages; a very long conversation whose newest turns have no
# start time of their own, or whose newest items are all recent, would otherwise be walked to its end, one slow
# app-server page per step. The newest part is at most MAX_EVENTS items, and a page carries at least one of them,
# so the budget is one page more than MAX_EVENTS: it always reaches a full newest part, even when a large item
# makes the app-server answer a page with a single item, and it never cuts that part short. The read then keeps
# what it has walked and gives the oldest kept item as the page's position, so the next page starts just past it.
# An earlier read (`before`) is a walk to one known position and takes no budget.
MAX_HISTORY_PAGES = MAX_EVENTS + 1
# After this many seconds a read of the newest part asks for no further page: on a very large file each page is slow, and
# the caller waits 10 seconds for everything, also for the status and for the page that is under way.
HISTORY_SECONDS = 3
# The first page of turns, which is always read, does not count for the item pages, up to this many seconds in all: a
# slow list of turns must not make the page show fewer items.
ITEM_SECONDS = 5
# This long after the start of that read, a snapshot asks for the running turn no more: one call can take 5 seconds.
TURN_SECONDS = 4
# One item that no page can carry, as a short line at its place in the history. The line has the ID of the item when
# the app-server tells it (`TOO_LARGE_TYPE`, a type of this module only), else one that starts with `TOO_LARGE_ID`.
TOO_LARGE_TYPE = "tooLargeToShow"
TOO_LARGE_ID = "picture-too-large"
TOO_LARGE_TEXT = "A picture that is too large to show here"


class FrameTooLarge(ConnectionError):
    """The app-server sent one frame of more than `MAX_FRAME` bytes."""


# One place of a history page that no frame can carry. It is not a row of the app-server.
TOO_LARGE = object()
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


def large_row(row):
    """The history row of an item that is too large to show: its place and its turn, without its content."""
    item = row.get("item") if isinstance(row, dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return TOO_LARGE
    return {"turnId": row.get("turnId"), "item": {"id": item["id"], "type": TOO_LARGE_TYPE}}


class CodexRejected(RuntimeError):
    """The server explicitly rejected a known request."""


def _keep_view(self, generation, events):
    """After a failed read of the history: when it closed the connection, the next connect still belongs to this
        conversation, and `events` stay to be shown. A new generation would make the text in the message box an old
        draft at each failed read."""
    if self._ws is None and generation is not None:
        self._generation = generation
        self._events = OrderedDict(events)
        self._reopen = True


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
            # A token in the command or in the directory must not reach the browser while the prompt waits.
            return mask_text(f"Command: {command}\nDirectory: {cwd}")
        return None
    if params.get("grantRoot"):
        return None
    # The detail holds the path and the diff of the change; a finished tool step shows those same two, so both
    # are masked the same way.
    return mask_text(self._changes.get((params["turnId"], params["itemId"])))


def _event(self, message):
    method, params = message["method"], message.get("params")
    if not isinstance(method, str) or not isinstance(params, dict) or params.get("threadId") != self.thread_id:
        return
    if method in APPROVALS:
        self._asks += 1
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
    elif method == "thread/settings/updated":
        settings = params.get("threadSettings")
        profile = settings.get("activePermissionProfile") if isinstance(settings, dict) else None
        profile = profile.get("id") if isinstance(profile, dict) else None
        profile = profile if short_line(profile) else None
        if profile != self._permissions:
            self._targets.pop("permission_mode", None)  # Even when a later report brings the old value back.
        self._permissions = profile
    elif method == "thread/closed":
        self._permissions = None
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
    self._cwd = thread.get("cwd")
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


def _pages(self, method, more=None, **options):
    """The pages of a list, newest first. `more` is asked before each further page, only when there is one."""
    params = {"threadId": self.thread_id, "sortDirection": "desc", **options}
    seen = set()
    limits = (TURN_PAGE, *PAGE_LIMITS) if method == "thread/turns/list" else PAGE_LIMITS
    while True:
        for limit in limits:
            try:
                result = self._call(method, dict(params, limit=limit))
                break
            except RuntimeError as exc:
                if not isinstance(exc.__cause__, FrameTooLarge):
                    raise
        else:
            if method != "thread/items/list":
                return
            # Recover the real item ID and continuation cursor from the single-item reply.
            try:
                result = self._call(method, dict(params, limit=1), recover_item=True)
            except RuntimeError as exc:
                if not isinstance(exc.__cause__, FrameTooLarge):
                    raise
                # Above the ceiling (`MAX_ITEM_REPLY`) the cursor to the older items cannot be read, so the
                # history ends here on purpose, with the short line as its oldest row.
                yield [TOO_LARGE]
                return
        rows = result.get("data")
        if not isinstance(rows, list):
            raise RuntimeError("App-server returned an invalid history page")
        yield rows
        cursor = result.get("nextCursor")
        if not cursor:
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise RuntimeError("App-server returned an invalid history cursor")
        if more is not None and not more():
            return
        seen.add(cursor)
        params["cursor"] = cursor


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
    pages, cut, asked = 0, False, False
    begun = time.monotonic()
    deadline = item_deadline = begun + HISTORY_SECONDS
    if before is None:
        self._newest_turns, self._turn_until = None, begun + TURN_SECONDS

    def more():
        nonlocal pages, cut
        pages += 1
        cut = pages >= MAX_HISTORY_PAGES or time.monotonic() >= item_deadline
        return not cut

    for page in self._pages("thread/items/list", more=more if before is None else None):
        missing = {row["turnId"] for row in page
                   if isinstance(row, dict) and isinstance(row.get("turnId"), str)} - checked
        while missing:
            # The first page of turns is always read: it has the newest ones.
            late = before is None and asked and time.monotonic() >= deadline
            first, asked = not asked, True
            turns_begun = time.monotonic()
            try:
                rows = None if late else next(turns, None)
            except CodexRejected:
                rows = None
            if first:
                item_deadline = min(item_deadline + time.monotonic() - turns_begun, begun + ITEM_SECONDS)
            if rows is None:
                for turn_id in missing:
                    # A turn that was not reached in time stays pending, so the next read asks for it again.
                    times.setdefault(turn_id, TurnTiming(pending=late))
                checked.update(missing)
                break
            if before is None and self._newest_turns is None:
                self._newest_turns = rows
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
    if cut:
        # The budget ran out before the walk met a turn older than the floor: the newest part is what there is to
        # show, and the oldest kept item becomes the page's position, so the next page starts just past it. An
        # earlier read stops at a turn older than a week, so past one there is no position.
        places = [item_id for item_id in events if item_id not in toos]
        starts = [times.get(event.get("turn_id"), TurnTiming()).started_at for event in events.values()]
        if places and all(start is None or start >= week for start in starts):
            earlier = places[-1]
            while next(reversed(events)) != earlier:
                events.popitem()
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


def _shown_turn(self):
    """The running turn for a snapshot, right after its `_history`. The page of turns that this same read got has it;
    another call would cost a long conversation one more read of its whole file. A control reads the turn again."""
    if self._newest_turns is None and time.monotonic() >= self._turn_until:
        return None
    return self._active_turn(self._newest_turns)


def _active_turn(self, rows=None):
    if rows is None:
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
