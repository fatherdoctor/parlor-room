"""The parts of the Codex adapter kept in their own file so that each file stays under 600 working lines:
reading the setting lists, controlling the running turn, keeping the bytes of one file, and changing one queued send."""

import time
import uuid

from . import files
from .codex_adapter_more import LIST_RETRY, SETTINGS, is_wider
from .codex_adapter_parts import CodexRejected
from .messages import validate_message

MAX_HANDLES = 64  # The queued sends that stay editable. The oldest one goes first.
INVALID_REQUEST = -32600


def put_file(self, generation, record, data):
    """Keep the bytes of one file where Codex can read them, and return the path."""
    with self._lock:
        if not self.files or not self.allow_send or not generation or generation != self._generation:
            raise ValueError("This session takes no file")
    return files.OwnFiles().keep(record["id"], record["name"], data)


def control(self, action, token, generation, message=None):
    """Stop the turn that the last snapshot offered. Every other action, and a text, is refused."""
    if action != "stop" or message is not None:
        raise ValueError("Codex has no such control")
    with self._lock:
        if not self.allow_controls or generation != self._generation:
            raise ValueError("The Codex control is no longer current")
        expected = self._targets.get(action)
        if not expected or token != expected[1]:
            raise ValueError("The Codex control is no longer current")
        if self._status() != "active":
            raise ValueError("The Codex control is no longer current")
        target = self._current_turn()
        if target != expected[0] or generation != self._generation:
            raise ValueError("The Codex control is no longer current")
        self._targets.pop(action, None)
        try:
            self._call("turn/interrupt", {"threadId": self.thread_id, "turnId": target})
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


def _queue_add(self, text, status, reference):
    """Add one text to the native queue and return the word of `send`. The caller holds the lock and made its checks.
    A text that waits keeps the ID that Codex gave it, under `reference`; without a usable ID only that is missing."""
    result = self._call("thread/queue/add", {
        "threadId": self.thread_id,
        "clientUserMessageId": str(uuid.uuid4()),
        "input": [{"type": "text", "text": text, "text_elements": []}],
    })
    if status == "idle":
        return "turn"  # In an idle thread the queue starts a turn at once, so nothing waits there.
    queued = result.get("queuedSubmission")
    target = queued.get("id") if isinstance(queued, dict) else None
    if reference and isinstance(target, str) and 0 < len(target) <= 256:
        self._queued[reference, self._generation] = target
        while len(self._queued) > MAX_HANDLES:
            self._queued.popitem(last=False)
    return "queue"


# The locked change of one row, found by its ID, in `queued_handle`, `edit_queued`, `remove_queued` and
# `_change_queued` is adapted from `edit_queued_message` and `delete_queued_message`.
# Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/server.py
# Revision: c2d381147c03
# License: MIT, its full text is in NOTICE.
# Copyright (c) 2026 Yoav Mor
# Copyright (c) 2026 The Backshop
# Changed: the row is in the native queue of Codex and not in a list with a file. The two requests and the checks of
# their replies are those that Parlor Room had at 2fa2dff34d50, before 35065b954ec6 removed them.

def _handle(self, reference, generation):
    """The ID of the queued send, or None. The caller holds the lock."""
    if not generation or generation != self._generation or not isinstance(reference, str):
        return None
    return self._queued.get((reference, generation))


def queued_handle(self, reference, generation):
    """True while the send with this reference has an ID to change it by. Codex can have taken it since."""
    with self._lock:
        return self._handle(reference, generation) is not None


def edit_queued(self, reference, generation, text):
    """Give a queued send another text: "edited", or a word of `_change_queued`. A text that no send takes is a
    MessageError."""
    validate_message(text, multiline=self.multiline)
    return self._change_queued("thread/queue/update", reference, generation,
                               input=[{"type": "text", "text": text, "text_elements": []}])


def remove_queued(self, reference, generation):
    """Take a queued send out of the queue: "removed", or a word of `_change_queued`."""
    return self._change_queued("thread/queue/delete", reference, generation)


def _change_queued(self, method, reference, generation, **change):
    """Change one queued send once. Besides the word for done:

    "gone": the send has left the queue, or this reference has no ID (any more). "refused": nothing was asked of the
    queue, because writing is off or the thread cannot be read. "uncertain": Codex may have made the change. Nothing
    here asks a second time."""
    with self._lock:
        if not self.allow_send:
            return "refused"
        if self._handle(reference, generation) is None:
            return "gone"
        try:
            status = self._status()
        except RuntimeError:
            return "refused"
        # The read can open a new connection, and with it a new generation.
        target = self._handle(reference, generation)
        if target is None:
            return "gone"
        if not self.allow_send or status not in ("active", "idle"):
            return "refused"
        try:
            result = self._call(method, {"threadId": self.thread_id, "queuedSubmissionId": target, **change})
        except CodexRejected as exc:
            # Only the exact words for this ID prove that it is absent.
            if not _says_absent(getattr(exc, "error", None), target):
                return "uncertain"
        except RuntimeError:
            return "uncertain"
        else:
            if method == "thread/queue/update":
                edited = result.get("queuedSubmission")
                return "edited" if isinstance(edited, dict) and edited.get("id") == target else "uncertain"
            if not isinstance(result.get("deleted"), bool):
                return "uncertain"
            if result["deleted"]:
                self._queued.pop((reference, generation), None)
                return "removed"
        self._queued.pop((reference, generation), None)
        return "gone"


def _says_absent(error, target):
    return (isinstance(error, dict) and error.get("code") == INVALID_REQUEST
            and error.get("message") == f"queued submission not found: {target}")


def _read_choices(self, status):
    """Ask for each list once for each connection, and only while the agent is idle: a list that does not come takes
    seconds. Returns the status, read again: a turn can begin during the list."""
    asked = False
    for field in SETTINGS:
        if field in self._listed or time.monotonic() < self._listed_after.get(field, 0):
            continue
        asked = True
        try:
            self._listed[field] = self._choices(field)
        except CodexRejected:  # An older server can still show the conversation.
            self._listed_after[field] = time.monotonic() + LIST_RETRY
        except RuntimeError:
            self._listed_after[field] = time.monotonic() + LIST_RETRY
            break  # One slow list for each look.
    return self._status() if asked else status


def _offer(self, field):
    # The value of now is a part: an offer from before a change in the terminal must not undo that change.
    choices = self._listed.get(field)
    if field == "permission_mode":
        now = self._permissions
        choices = [{**row, "wider": is_wider(row["id"], now)} for row in choices or []]
    else:
        now = self._context.get("model")
        choices = choices if now else None
    token = self._token(field, (now, choices) if choices else None)
    return {"id": token, "choices": choices} if token else None
