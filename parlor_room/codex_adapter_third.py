"""The parts of the Codex adapter kept in their own file so that each file stays under 600 working lines:
reading the setting lists, controlling the running turn, and keeping the bytes of one file."""

import time
import uuid

from . import files
from .codex_adapter_more import LIST_RETRY, SETTINGS, is_wider
from .codex_adapter_parts import CodexRejected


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
