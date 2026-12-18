"""A Parlor-side queue for a session whose provider cannot take typed input during a turn.

A message sent while the session is busy waits here, in memory, under the session's
stable id, so a page reload shows it again. It stays editable and removable until it
leaves. When the provider's own send gate passes its idle test, the oldest message goes
to the adapter once. A message the provider refuses stays at the head, marked not
delivered, and is never retried by itself: the operator edits it to try again, or
removes it. A provider with a proven native queue (Codex) does not use this queue.
"""

import secrets
from dataclasses import dataclass

from .messages import MessageError, validate_message
from .snapshot import TurnControls

MAX_HELD = 8
PREVIEW_CHARACTERS = 180


@dataclass
class Held:
    token: str
    text: str
    generation: str
    failure: str | None = None

    def preview(self):
        short = self.text[:PREVIEW_CHARACTERS] + ("…" if len(self.text) > PREVIEW_CHARACTERS else "")
        return f"Not delivered ({self.failure}): {short}" if self.failure else short


def idle(snapshot):
    """The send gate's idle test: the provider takes input now, and no turn runs."""
    return snapshot.get("send") is True and snapshot.get("phase") != "busy"


class HeldQueue:
    def __init__(self, multiline):
        self.multiline = multiline
        self.items: list[Held] = []

    def add(self, text, generation):
        validate_message(text, multiline=self.multiline)
        if len(self.items) >= MAX_HELD:
            raise MessageError(f"{MAX_HELD} messages are already queued. Remove one or wait for delivery.")
        self.items.append(Held(secrets.token_hex(16), text, generation))

    def find(self, token):
        return next((item for item in self.items if item.token == token), None)

    def edit(self, token, text, generation):
        item = self.find(token)
        if item is None:
            raise ValueError("The queued message has already left the queue")
        validate_message(text, multiline=self.multiline)
        # An edit is the operator's choice to try again, in the conversation shown now.
        item.text, item.generation, item.failure = text, generation, None

    def remove(self, token):
        item = self.find(token)
        if item is None:
            raise ValueError("The queued message has already left the queue")
        self.items.remove(item)

    def blocked(self):
        return bool(self.items) and self.items[0].failure is not None

    def deliver(self, snapshot, send):
        """Hand the oldest message to the provider once. Return True when it left the queue."""
        if not self.items or self.blocked() or not idle(snapshot):
            return False
        item = self.items[0]
        if snapshot.get("generation") != item.generation:
            item.failure = "the conversation changed"
            return False
        # Leave the queue before the send, so no later pass can hand the same message over again.
        self.items.pop(0)
        try:
            send(item.text, item.generation)
        except (ValueError, OSError, RuntimeError):
            item.failure = "the session refused it"
            self.items.insert(0, item)
            return False
        return True

    def controls(self, busy) -> TurnControls:
        entries = [{"token": item.token, "preview": item.preview(), "text": item.text} for item in self.items]
        return TurnControls(active=busy, queued=[entry["preview"] for entry in entries], entries=entries,
                            more=False, stop=None, run=None)
