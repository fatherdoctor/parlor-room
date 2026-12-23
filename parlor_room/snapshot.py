"""The common snapshot delivered by all room adapters."""

from typing import Literal, NotRequired, Protocol, TypedDict

from .messages import display_text


class Event(TypedDict):
    id: str
    kind: str
    role: str
    text: str
    pictures: NotRequired[list[dict]]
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


class SessionContext(TypedDict, total=False):
    model: str
    effort: str
    permission_mode: str
    branch: str


# The page leaves out a longer value (web/menu/session-details.js).
MAX_CONTEXT_VALUE = 120


def session_context(values) -> SessionContext:
    """The values that the page can show: the known keys with one short line of printable text, and nothing else."""
    if not isinstance(values, dict):
        return {}
    return {key: value for key in SessionContext.__annotations__
            if isinstance(value := values.get(key), str) and value.strip()
            and len(value) <= MAX_CONTEXT_VALUE and value.isprintable()}


class Snapshot(TypedDict):
    events: list[Event]
    pending: list[Approval]
    status: str
    send: bool
    generation: str | None
    pictures: NotRequired[bool]
    submissions: NotRequired[list[dict]]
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
    # What the provider says about the session now, from `session_context`; absent when it says nothing.
    context: NotRequired[SessionContext]


class Adapter(Protocol):
    multiline: bool
    queued_input: bool
    supports_approvals: bool

    def snapshot(self) -> Snapshot: ...
    def send(self, message: str, generation: str, message_id: str | None = None) -> str | None: ...
    def decide(self, approval_id: str, decision: str) -> None: ...
    def control(self, action: str, token: str, generation: str, message: str | None = None) -> None: ...
