"""The common snapshot delivered by all room adapters."""

from typing import Literal, NotRequired, Protocol, TypedDict

from .messages import display_text


class Event(TypedDict):
    id: str
    kind: str
    role: str
    text: str
    timestamp: NotRequired[int]
    time_source: NotRequired[str]
    summary: NotRequired[str]
    call_id: NotRequired[str]
    tool_result: NotRequired[bool]
    failed: NotRequired[bool]
    duration_seconds: NotRequired[float]
    direction: NotRequired[Literal["sent", "received"]]


# The last line of a text that is not whole here: the page, a bridge or the agent's own log cut it.
SHORTENED = "[shortened]"


def shown_answer(value, limit, cut=False):
    """The text of an agent's message, with the mark when this limit or an earlier one (`cut`) took a part of it."""
    body = display_text(value, limit)
    return f"{body}\n\n{SHORTENED}" if body and (cut or len(value) > limit) else body


def transcript_detail(value, block_type="text"):
    """Keep recorded text blocks in order after the provider's bounded read."""
    if isinstance(value, str):
        body = value
    elif isinstance(value, list):
        body = "\n".join(block["text"] for block in value
                         if isinstance(block, dict) and block.get("type") == block_type
                         and isinstance(block.get("text"), str))
    else:
        return ""
    return display_text(body, len(body))


class Approval(TypedDict):
    id: str
    summary: str


class QueuedEntry(TypedDict):
    token: str
    preview: str
    text: str | None


class TurnControls(TypedDict):
    active: bool
    queued: list[str]
    entries: NotRequired[list[QueuedEntry]]
    more: bool
    stop: str | None
    run: str | None
    steer: NotRequired[str | None]


class Snapshot(TypedDict):
    events: list[Event]
    pending: list[Approval]
    status: str
    send: bool
    generation: str | None
    delivery: str | None
    # Which message `delivery` is about: the `id` that the page gave it.
    delivery_id: NotRequired[str | None]
    # Messages of the page that left the queue of the agent and never became a prompt.
    taken_back: NotRequired[list[str]]
    # The `id` that the page gave the message which an event shows, by the ID of the event.
    sent_as: NotRequired[dict[str, str]]
    controls: NotRequired[TurnControls]
    turn_started_at: NotRequired[int]
    # The provider's own phase, from its send gate: "idle", "busy" or absent when unknown.
    phase: NotRequired[str | None]
    # True when Parlor will hold a message until the session is idle.
    hold: NotRequired[bool]


class Adapter(Protocol):
    multiline: bool
    queued_input: bool
    supports_approvals: bool

    def snapshot(self) -> Snapshot: ...
    def send(self, message: str, generation: str, message_id: str | None = None) -> str | None: ...
    def decide(self, approval_id: str, decision: str) -> None: ...
    def control(self, action: str, token: str, generation: str, message: str | None = None) -> None: ...
