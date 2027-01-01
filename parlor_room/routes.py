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
from .access_history import ROLES
from .messages import MessageError


# Names, not modules: an API module imports the types below, so it is loaded only when the table is built.
# One name per line, in alphabetical order: two changes that each add a module then rarely meet in one line. The order
# means nothing to the table, because a path belongs to one module (`build_table`).
MODULES = (
    "access_api",
    "approvals_api",
    "connect_api",
    "devices_api",
    "exchange.api",
    "exchange.api_members",
    "exchange.api_settings",
    "files_api",
    "mail_api",
    "onboard.allow_api",
    "onboard.rule_api",
    "passkey_api",
    "pictures_api",
    "room.api",
    "room.api_images",
    "room.rooms_api",
    "room.settings_api",
    "search.api",
    "sessions_api",
    "settings_api",
    "trophies_api",
    "usage_api",
)
# The enrollment has no cookie. It stays in server.py, and no module may name it.
ENROLL = "/api/enroll"
# Only the named passkey and connection ceremonies share the enrollment's cookie exemption.
PASSKEY_OPTIONS = "/api/passkey/options"
PASSKEY_REGISTER = "/api/passkey/register"
PASSKEY_SIGN_IN = "/api/passkey/sign-in"
CONNECT_START = "/api/connect/start"
CONNECT_POLL = "/api/connect/poll"
CONNECT_CANCEL = "/api/connect/cancel"
PASSKEY_CEREMONIES = (PASSKEY_OPTIONS, PASSKEY_REGISTER, PASSKEY_SIGN_IN)
CEREMONIES = (*PASSKEY_CEREMONIES, CONNECT_START, CONNECT_POLL, CONNECT_CANCEL)


@dataclass(frozen=True)
class Route:
    handler: Callable
    # The action word of the audit record of a write; None for a read.
    action: str | None = None
    # "json", or "bytes" for a POST whose raw body has its own size limit and list of types.
    body: str = "json"
    # The limit of a bytes route. A ceremony's JSON body has one too, below the limit of every JSON body.
    max_bytes: int | None = None
    types: tuple = ()  # lower case, without parameters
    # The longest first line that a bytes route takes before its content, with its end. `max_bytes` is then the limit of
    # the content alone, and the server refuses a longer one after that line.
    max_line: int = 0
    # Optional `(request) -> bool | Response` deciding under the access lock whether a touch is needed.
    touch: Callable | None = None

    def __post_init__(self):
        if self.body not in ("json", "bytes"):
            raise ValueError("A route body is json or bytes")
        # A tuple, because `in` on a single string would also match a part of a type.
        if self.body == "bytes" and not (self.max_bytes and self.max_bytes > 0 and self.types
                                         and isinstance(self.types, tuple)):
            raise ValueError("A bytes route needs max_bytes and a tuple of types")


CAPABILITIES = ("read", "write", "administer")  # the columns of the roles, in the order of ROLES

# The minimum role of every route, or None for the seven routes without a cookie. This is the whole policy: a route
# without a row here is an error (`check_permissions`), so no route is added without a decision about its role.
PERMISSIONS = {
    ("POST", ENROLL): None,
    ("POST", PASSKEY_OPTIONS): None,
    ("POST", PASSKEY_REGISTER): None,
    ("POST", PASSKEY_SIGN_IN): None,
    ("POST", CONNECT_START): None,
    ("POST", CONNECT_POLL): None,
    ("POST", CONNECT_CANCEL): None,

    ("GET", "/api/me"): "viewer",
    ("POST", "/api/logout"): "viewer",
    # The handler: the caller's own device, or the caller is an owner. Another person's device needs a touch.
    ("POST", "/api/devices/revoke"): ("viewer", "touch"),
    ("POST", "/api/devices/link"): ("viewer", "touch"),
    ("POST", "/api/passkeys/label"): "viewer",  # the handler: one of the caller's own passkeys
    ("POST", "/api/passkeys/remove"): ("viewer", "touch"),  # the handler: the caller's own, or the caller is an owner
    ("POST", "/api/accounts/link"): ("owner", "touch"),
    ("POST", "/api/passkeys/lost"): ("viewer", "touch"),  # the handler: one of the caller's own passkeys
    ("POST", "/api/passkeys/lost/clean"): ("viewer", "touch"),  # the handler: a report of the caller's own
    ("GET", "/api/sessions"): "viewer",
    ("GET", "/api/events"): "viewer",
    ("GET", "/api/history"): "viewer",
    ("GET", "/api/search"): "viewer",
    ("GET", "/api/room/events"): "viewer",
    ("GET", "/api/room/history"): "viewer",
    ("GET", "/api/room/summary"): "viewer",
    ("GET", "/api/room/image"): "viewer",
    ("GET", "/api/picture"): "viewer",  # a picture is a part of a transcript
    ("GET", "/api/mail"): "viewer",  # the handlers of mail: the pair is in the caller's grants
    ("GET", "/api/mail/list"): "viewer",
    ("GET", "/api/mail/item"): "viewer",

    ("POST", "/api/send"): "operator",
    ("POST", "/api/control"): "operator",
    ("POST", "/api/decision"): "operator",
    ("POST", "/api/session-setting"): "operator",
    ("POST", "/api/picture"): "operator",  # a picture waits for a send
    ("POST", "/api/file"): "operator",  # and so does a file; no route gives its bytes back
    ("GET", "/api/usage"): "operator",
    ("POST", "/api/room/send"): "operator",
    ("POST", "/api/room/image"): "operator",
    ("POST", "/api/room/nudge"): "operator",

    ("GET", "/api/connect/waiting"): "owner",
    ("POST", "/api/connect/approve"): ("owner", "touch"),
    ("POST", "/api/connect/deny"): "owner",
    ("GET", "/api/accounts"): "owner",
    ("POST", "/api/accounts"): ("owner", "touch"),
    ("POST", "/api/accounts/update"): ("owner", "touch"),  # its rule: only when the change gives something
    ("POST", "/api/room/mute"): "owner",
    ("POST", "/api/room/remove"): "owner",
    ("POST", "/api/room/add"): "owner",
    ("POST", "/api/room/profile"): "owner",
    ("POST", "/api/room/order"): "owner",
    ("POST", "/api/room/limits"): "owner",
    ("POST", "/api/room/without-name"): "owner",
    # Settings of the site and of its rooms, and what an agent may do.
    ("POST", "/api/room/person"): "owner",
    ("POST", "/api/settings/color"): "owner",
    ("POST", "/api/settings/chat"): "owner",
    ("POST", "/api/settings/links"): "owner",
    ("POST", "/api/trophies/give"): "owner",
    ("POST", "/api/trophies/take"): "owner",
    ("GET", "/api/rooms"): "owner",
    ("POST", "/api/rooms"): "owner",
    ("POST", "/api/rooms/rename"): "owner",
    ("POST", "/api/rooms/delete"): "owner",
    ("GET", "/api/agents"): "owner",
    ("POST", "/api/agents/allow"): ("owner", "touch"),
    ("POST", "/api/agents/not-now"): "owner",
    ("POST", "/api/agents/powers"): ("owner", "touch"),  # its rule: only when a switch is turned on
    ("GET", "/api/agents/rules"): "owner",
    ("POST", "/api/agents/rules"): ("owner", "touch"),
    ("POST", "/api/agents/take-back"): "owner",

    # The exchange room (docs/designs/v05-exchange-room.md, section 3.12). The cut never waits for a touch.
    ("GET", "/api/exchange/status"): "viewer",
    ("GET", "/api/exchange/members"): "viewer",
    ("POST", "/api/exchange/delete"): "operator",
    ("POST", "/api/exchange/confirm"): ("owner", "touch"),
    ("POST", "/api/exchange/cut"): "owner",
    ("POST", "/api/exchange/purge-external"): "owner",
    ("POST", "/api/exchange/hold"): "owner",
    ("POST", "/api/exchange/asks"): ("owner", "touch"),  # its rule: only when the switch is turned on
    ("GET", "/api/exchange/settings"): "owner",
    ("POST", "/api/exchange/settings"): "owner",
}

# What the exchange room fixes about a touch (docs/designs/v05-exchange-room.md, section 3.12 and C4.2). A table
# that differs does not start (`check_permissions`), so no later edit of a row or of a route changes it unseen:
#   "always"  the row names `touch`, and the route has no rule of its own that could let a request pass without;
#   "rule"    the row names `touch`, and the rule of the route says when: only when the switch is turned on;
#   "never"   the row names no touch: an owner cuts the partner off at once, with any session that is the owner's.
EXCHANGE_TOUCH = {
    ("POST", "/api/exchange/confirm"): "always",
    ("POST", "/api/exchange/asks"): "rule",
    ("POST", "/api/exchange/cut"): "never",
}


# Only a server with the opt-in service loads these routes or includes their permission rows.
REMOTE_PERMISSIONS = {
    ("GET", "/api/hosts"): "owner",
    ("POST", "/api/hosts"): "owner",
    ("POST", "/api/hosts/update"): "owner",
    ("GET", "/api/hosts/preview"): "owner",
    ("POST", "/api/hosts/remove"): "owner",
    ("POST", "/api/hosts/chat/remove"): "owner",
}


def _rank(role):
    """The place of a role in ROLES, or None for every other value."""
    return ROLES.index(role) if isinstance(role, str) and role in ROLES else None


def capabilities(role):
    """The words of what a role may do. Every value that is no role gets none, so an unknown role may do nothing."""
    rank = _rank(role)
    return () if rank is None else CAPABILITIES[:rank + 1]


def permitted(role, minimum):
    """Whether `role` is at least `minimum`. A value that is no role is never enough, and nothing is enough for one:
    the route without a cookie (minimum None) is not asked here."""
    have, need = _rank(role), _rank(minimum)
    return have is not None and need is not None and have >= need


def permission_role(row):
    """The role word of a PERMISSIONS row, or None when the row has no role."""
    if isinstance(row, tuple) and len(row) == 2 and row[1] == "touch":
        return row[0]
    return row


def permission_touch(row):
    """Whether a PERMISSIONS row names the word `touch`."""
    return isinstance(row, tuple) and len(row) == 2 and row[1] == "touch"


def check_permissions(table, permissions=PERMISSIONS):
    """Raise ValueError that names the route when `table` and PERMISSIONS do not hold the same routes, or a row has
    a role that is none of the three words. Only ENROLL has a row and no route. Its row is None, and so are the
    rows of the six CEREMONIES, by name: no other route can be without a cookie. The touches of EXCHANGE_TOUCH
    are held to as well."""
    def no(key, problem):
        return ValueError(f"The route {key[0]} {key[1]} {problem}")

    enroll = ("POST", ENROLL)
    ceremonies = [("POST", path) for path in CEREMONIES]
    for key in (*table, enroll, *ceremonies):
        if key not in permissions:
            raise no(key, "has no row in PERMISSIONS")
    for key, row in permissions.items():
        if key == enroll:
            if row is not None or key in table:
                raise no(key, "is the enrollment without a cookie: its row is None and it is in no table")
        elif key not in table:
            raise no(key, "has a row in PERMISSIONS and is in no module")
        elif key in ceremonies:
            if row is not None:
                raise no(key, "is a ceremony without a cookie: its row is None")
        elif _rank(permission_role(row)) is None:
            raise no(key, "has a role in PERMISSIONS that is not viewer, operator or owner")
        elif permission_touch(row) and (key[0] != "POST" or key[1] == "/api/logout" or table[key].body != "json"):
            raise no(key, "must use the regular JSON POST dispatcher to require a touch")
    for key, word in EXCHANGE_TOUCH.items():
        if key not in permissions or key not in table:
            continue  # a table without the exchange has nothing to hold to
        named = permission_touch(permissions[key])
        if word == "never" and named:
            raise no(key, "is the cut of the exchange: it never waits for a touch")
        if word != "never" and not named:
            raise no(key, "gives something to the partner: its row must name a touch")
        if word == "always" and table[key].touch is not None:
            raise no(key, "always needs its touch: the route may have no rule that lets one pass")


class Device:
    """The enrolled device that sent a request. It never shows its cookie to a handler.

    The six fields are those of `access.principal` when the request came, read once. They are all None for a
    missing or expired cookie and on a cookie-free ceremony. `allowed()` asks again before a write."""

    def __init__(self, access, token, *, identify=True, touched=None):
        self.id = digest(token)
        self._touched = touched  # the credential ID of the touch that came with this request, from `touch.authorize`
        self._access = access
        self._token = token
        # Cookie-free ceremonies carry the token for session replacement without updating its last-used date.
        principal = access.principal(token) if identify else None
        self.device_id = principal and principal.device_id
        self.account_id = principal and principal.account_id
        self.role = principal and principal.role
        self.revision = principal and principal.revision
        self.mail = principal and principal.mail
        self.mode = principal and principal.mode  # how the site signs in: "link" or "passkey"

    def allowed(self):
        """Whether the device is still enrolled now: it can be revoked while a request waits for a lock."""
        return self._access.allows(self._token)

    def still_owner(self):
        """Recheck the owner and its revision under the access lock before a host mutation."""
        principal = self._access.principal(self._token)
        return (self.role == "owner" and principal is not None and principal.role == self.role
                and principal.account_id == self.account_id and principal.revision == self.revision)

    def replaced_by(self, commit):
        """Run `commit(previous)` with the cookie that came, and return its answer: a sign-in ends the session that
        the browser presents in the write of the new one. The handler still never sees the cookie."""
        return commit(self._token)

    def session_passkey(self):
        """The passkey that made this session, or None."""
        return self._access.session_passkey(self._token) if hasattr(self._access, "session_passkey") else None

    def maker(self):
        """The `by` record of the touch of this request, or None without one."""
        if not self._touched or not self.account_id or not self.device_id:
            return None
        return {"account": self.account_id, "session": self.device_id, "passkey": self._touched}


@dataclass(frozen=True)
class Request:
    settings: object
    query: dict  # as parse_qs returns it: each name has a list of values
    body: dict | None  # the parsed JSON object of a POST; None for a GET and for a bytes route
    device: Device
    raw: bytes | None = None  # the whole body of a bytes route
    content_type: str | None = None  # its declared type, one of the route's `types`; the content is not checked
    peer: str | None = None  # the address of the connection, for a ceremony only: no header names it


@dataclass(frozen=True)
class Response:
    code: int
    data: dict
    # Extra audit fields, from the allowed names only; a tuple of such dicts for one record each.
    audit: dict | tuple | None = None
    token: str | None = None  # the value of a new session: server.py sets the cookie, and no body carries it
    max_age: int | None = None  # cookie Max-Age in seconds when `token` is set; None uses SESSION_SECONDS
    retry_after: int | None = None  # Retry-After header in seconds, for 429


# What a write may raise in the place of an answer; `failure` makes the answer of each.
FAILURES = (ValueError, RecursionError, OSError, RuntimeError)


def failure(exc):
    """The answer to a write that raised one of FAILURES. Only a MessageError has words for the person."""
    if isinstance(exc, MessageError):
        return Response(422, {"error": str(exc)})
    if isinstance(exc, (ValueError, RecursionError)):
        return Response(409, {"error": "The input was invalid, disabled, or no longer current"})
    return Response(503, {"error": "Provider unavailable or delivery unconfirmed"})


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
