"""The common snapshot delivered by all room adapters."""

from typing import Literal, NotRequired, Protocol, TypedDict

from .masking import mask_text
from .messages import display_text


class FileChange(TypedDict):
    path: str
    added: int
    removed: int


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
    # Of a finished file change: the whole list from `file_changes`, or the mark that its count cannot be read.
    changes: NotRequired[list[FileChange]]
    diff_unavailable: NotRequired[bool]
    # Only from Claude: a prompt that starts a turn, and a prompt that a running turn took in.
    turn_boundary: NotRequired[bool]
    mid_turn: NotRequired[bool]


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
    # Of a question of a terminal: its choices, and what the tool will do, in order. `cut`: not all of it is here.
    choices: NotRequired[list[dict]]
    parts: NotRequired[list[dict]]
    cut: NotRequired[bool]
    # Of an ask that is not a tool permission: `question` or `plan`. Without it the row is a permission, as today.
    kind: NotRequired[str]
    # The controls of a form (`parlor_room/questions.py`); an entry has fields or a link, never both.
    fields: NotRequired[list[dict]]
    # An address to show, with no text to answer: `address` and `host`.
    link: NotRequired[dict]


class Answered(TypedDict):
    """What became of a permission request that the page showed."""

    id: str
    # Of a question or of a plan: `answered`, `approved` and `declined`. The others are the words of a permission.
    word: Literal["answered", "approved", "declined", "allowed", "denied", "expired", "unsure"]
    summary: str
    short: str
    parts: list[dict]
    cut: NotRequired[bool]
    # The label of the account that answered, when the adapter that answered takes a name.
    by: NotRequired[str]
    at: int


class DecisionRefused(ValueError):
    """A decision that did not count, or may not have. `word` is for the page: `closed`, `disabled` or `unsure`."""

    def __init__(self, word):
        super().__init__(word)
        self.word = word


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


MAX_CHANGED_FILES = 20
MAX_CHANGED_PATH = 512
MAX_CHANGED_LINES = 100_000


def file_changes(rows) -> list[FileChange] | None:
    """The list for `Event.changes` from (path, added, removed) rows. One bad row or a passed limit gives None: a part
    of a change is never shown as the whole."""
    if not 1 <= len(rows) <= MAX_CHANGED_FILES:
        return None
    for path, *counts in rows:
        if (not isinstance(path, str) or not path.strip() or len(path) > MAX_CHANGED_PATH or not path.isprintable()
                or any(type(count) is not int or not 0 <= count <= MAX_CHANGED_LINES for count in counts)):
            return None
    return [FileChange(path=mask_text(path), added=added, removed=removed) for path, added, removed in rows]


def diff_counts(diff):
    """The lines (added, removed) after the first hunk mark of a diff text, or None for a text with no such mark."""
    lines = iter(diff.split("\n"))
    if not any(line.startswith("@@") for line in lines):
        return None
    signs = [line[:1] for line in lines]
    return signs.count("+"), signs.count("-")


def line_count(body):
    """The lines of a file with this text. The last one needs no line break."""
    return body.count("\n") + int(bool(body) and not body.endswith("\n"))


class Snapshot(TypedDict):
    events: list[Event]
    pending: list[Approval]
    status: str
    send: bool
    generation: str | None
    pictures: NotRequired[bool]
    # What a page can send as a file (`files.capability`); absent when this session takes none.
    files: NotRequired[dict]
    # Never for a viewer: the viewer's form names the keys that it takes.
    answered: NotRequired[list[Answered]]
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
    setting_offers: NotRequired[dict[str, dict]]


class Adapter(Protocol):
    multiline: bool
    queued_input: bool
    supports_approvals: bool
    # `names_answer` says that the adapter takes the label of the account that answered, as `by`. An adapter without
    # it is called `decide(id, decision)`, as it always was; `Session.decide` reads the attribute with `getattr`.

    def snapshot(self) -> Snapshot: ...
    def send(self, message: str, generation: str, message_id: str | None = None) -> str | None: ...
    def decide(self, approval_id: str, decision: str, values: dict | None = None,
               by: str | None = None) -> None: ...
    def control(self, action: str, token: str, generation: str, message: str | None = None) -> None: ...
