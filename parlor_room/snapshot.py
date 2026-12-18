"""The common snapshot delivered by all room adapters."""

from typing import NotRequired, Protocol, TypedDict


class Event(TypedDict):
    id: str
    kind: str
    role: str
    text: str
    timestamp: NotRequired[int]
    time_source: NotRequired[str]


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
    def send(self, message: str, generation: str) -> None: ...
    def decide(self, approval_id: str, decision: str) -> None: ...
    def control(self, action: str, token: str, generation: str, message: str | None = None) -> None: ...
