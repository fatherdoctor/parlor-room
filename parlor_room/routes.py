"""The route table: every API route, collected from a fixed tuple of modules when a server starts.

An API module exports `ROUTES = {(method, path): Route(handler, action)}`. `server.py` checks the Host, the Origin,
the cookie and the body first and only then calls `handler(request)`, so a handler never sees a request that failed
a check.
"""

from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from importlib import import_module

from .access import digest


# Names, not modules: an API module imports the types below, so it is loaded only when the table is built.
MODULES = ("sessions_api", "approvals_api", "settings_api", "usage_api", "room.api", "room.settings_api",
           "room.api_images", "room.rooms_api", "onboard.allow_api", "pictures_api")
# The one route without a cookie. It stays in server.py, and no module may name it.
ENROLL = "/api/enroll"


@dataclass(frozen=True)
class Route:
    handler: Callable
    # The action word of the audit record of a write; None for a read.
    action: str | None = None
    # "json", or "bytes" for a POST whose raw body has its own size limit and list of types.
    body: str = "json"
    max_bytes: int | None = None
    types: tuple = ()  # lower case, without parameters

    def __post_init__(self):
        if self.body not in ("json", "bytes"):
            raise ValueError("A route body is json or bytes")
        # A tuple, because `in` on a single string would also match a part of a type.
        if self.body == "bytes" and not (self.max_bytes and self.max_bytes > 0 and self.types
                                         and isinstance(self.types, tuple)):
            raise ValueError("A bytes route needs max_bytes and a tuple of types")


class Device:
    """The enrolled device that sent a request. It never shows its cookie to a handler."""

    def __init__(self, access, token):
        self.id = digest(token)
        self._access = access
        self._token = token

    def allowed(self):
        """Whether the device is still enrolled now: it can be revoked while a request waits for a lock."""
        return self._access.allows(self._token)


@dataclass(frozen=True)
class Request:
    settings: object
    query: dict  # as parse_qs returns it: each name has a list of values
    body: dict | None  # the parsed JSON object of a POST; None for a GET and for a bytes route
    device: Device
    raw: bytes | None = None  # the whole body of a bytes route
    content_type: str | None = None  # its declared type, one of the route's `types`; the content is not checked


@dataclass(frozen=True)
class Response:
    code: int
    data: dict
    audit: dict | None = None  # extra audit fields, from the allowed names only


@dataclass(frozen=True)
class Blob:
    """An answer in bytes. server.py writes its type, its length and `headers`, and adds no protection of its own:
    the handler names every header that its content needs."""

    code: int
    data: bytes
    content_type: str
    headers: tuple = ()  # (name, value) pairs
    # Asked last, just before the bytes go: the Response to send in their place, or None.
    instead: Callable = lambda: None


@dataclass(frozen=True)
class Stream:
    """An event stream. Each item is one JSON snapshot in bytes; server.py paces, repeats and ends the stream."""

    snapshots: Iterator[bytes]


def on_session(request, act):
    """Run `act(session)` on the session the body names, under its lock, for a device that is still enrolled.

    What `act` returns, a dict or None, joins the answer.
    """
    session_id = request.body.get("session")
    session = request.settings.sessions.get(session_id) if isinstance(session_id, str) else None
    with session.lock if session else nullcontext(), request.settings.access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        if not session:
            return Response(404, {"error": "Unknown session"})
        answer = act(session)
    return Response(200, {"ok": True, **(answer or {})})


def build_table(modules):
    """Join the ROUTES of the modules. A path belongs to one module; a second one that names it is an error."""
    table = {}
    owners = {ENROLL: "server.py"}
    for module in modules:
        for path in {path for _, path in module.ROUTES}:
            if path in owners:
                raise ValueError(f"The route {path} is named twice: by {owners[path]} and {module.__name__}")
            owners[path] = module.__name__
        table.update(module.ROUTES)
    return table


def load_table():
    return build_table([import_module(f"{__package__}.{name}") for name in MODULES])
