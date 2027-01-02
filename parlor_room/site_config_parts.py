"""The site settings model that `site_config.py` reads and names: the schema version, the limits and the words of a
site, of a room and of a member; the records of a profile, a member, a link, an exchange, a room, a display and a
site; and `is_localhost`.

A part of `site_config.py`, split out of it so that each file stays at most 600 working lines. It takes nothing from
that module, so every rule of `site_config.py` can read all of it; every name of this file still imports from
`parlor_room.site_config` as well."""

import re
from dataclasses import dataclass


SCHEMA_VERSION = 1
TEXT_SIZES = ("small", "standard", "large", "extra-large")
DENSITIES = ("comfortable", "compact")
THEMES = ("system", "light", "dark")
DISPLAY_CHOICES = {"text_size": TEXT_SIZES, "density": DENSITIES, "theme": THEMES}
DEFAULT_SITE = {"name": "Parlor Room", "time_zone": "UTC",
                "display": {"text_size": "standard", "density": "comfortable", "theme": "system"}}
MAX_NAME = 60
MAX_SESSION_ID = 64
MAX_LINK_LABEL = 60
MAX_LINK_URL = 2048
MAX_ROOM_MEMBERS = 8
# A later version raises this after its whole-room test passes with two rooms. Direct rooms have their own limit.
MAX_GROUP_ROOMS = 1
MAX_DIRECT_ROOMS = 8
# The room that is shared with another site. It takes no place of a local group room.
MAX_EXCHANGE_ROOMS = 1
MAX_ROOM_LINKS = 4
MAX_ROOM_LINK_LABEL = 40
MAX_CHAT_NAME = 40
ROOM_KEYS = frozenset({"id", "label", "database", "member_socket", "members"})
ROOM_OPTIONAL_KEYS = frozenset({"kind", "form", "waker", "links", "notes", "exchange"})
EXCHANGE_KEYS = frozenset({"site_slug", "repository", "pair_file", "carrier_socket", "carrier_uid", "operator_name"})
# The one optional key of the exchange block: the files that a message of the room may not hold.
EXCHANGE_OPTIONAL_KEYS = frozenset({"secret_files"})
MEMBER_KEYS = frozenset({"session", "runner", "handle", "wake_socket", "token_sha256", "site", "profile"})
RUNNER_KEYS = frozenset({"id", "label", "provider", "uid"})
ROOM_KINDS = ("local", "shared")
ROOM_FORMS = ("group", "direct")
ROOM_WAKERS = ("room", "outside")
MEMBER_SITES = ("local", "outside")
RUNNER_PROVIDERS = ("claude", "codex", "gemini")
LOOKS = ("teal", "blue", "violet", "rose", "amber", "green", "slate", "brown")
# The operator's member ID. A message's `sender_id` is a member ID, so no agent may have this one.
OPERATOR_ID = "operator"
RESERVED_HANDLES = frozenset({"everyone", "all", "operator", "you", "room", "notice"})
RESERVED_CHAT_NAMES = frozenset({"you", "operator"})
# Lower case only, so two handles that differ are still different without regard to case.
ROOM_HANDLE = re.compile(r"[a-z0-9-]{2,24}")
# A handle that is chosen in a room is shorter, so that a number fits behind it.
MAX_CHOSEN_HANDLE = 20
CHOSEN_HANDLE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,18}[a-z0-9])")
ROOM_LINK_KIND = re.compile(r"[a-z]{2,16}")
# The remote of an exchange room: https:// with no user, ssh://, or user@host:path. The text goes to the `git` program, so
# no host and no path starts with "-". A user name is as short as an account name, so that no token passes for one.
_HOST = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
_USER_AT = r"[A-Za-z_][A-Za-z0-9_-]{0,31}@"
_REMOTE_PATH = r"[A-Za-z0-9._~%+/-]*[A-Za-z0-9_-]/?"
REPOSITORY = re.compile(rf"(?:https://|ssh://(?:{_USER_AT})?){_HOST}(?::(?P<port>[0-9]{{1,5}}))?/{_REMOTE_PATH}"
                        rf"|{_USER_AT}{_HOST}:(?!-){_REMOTE_PATH}")
TOKEN_SHA256 = re.compile(r"[0-9a-f]{64}")
WAKE_LEDGER_NAME = "wake-ledger.jsonl"
# The folder of the rooms that the page makes, beside the access file, and what stands in it.
ROOM_DATA_NAME, CATALOG_NAME, DELETED_NAME, SOCKET_NAME = "rooms", "catalog.sqlite", "deleted", "agents.sock"
# Sign-in with a passkey (docs/designs/sign-in.md, section 5).
DEFAULT_OPENSSL = "/usr/bin/openssl"
OPENSSL_SECONDS = 5
OPENSSL_VERSION = re.compile(r"OpenSSL (\d+)\.(\d+)\.(\d+)")
# Small letters only: a browser writes a host so, and a passkey is bound to exactly these letters.
DOMAIN_NAME = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
# A browser reads a host with such a last part as an IP address, also in a short form such as 127.1.
NUMBER_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
NO_PASSKEY_NAME = ("Passkeys are off: this site has no name that a passkey can use (HTTPS with a trusted certificate, or "
                   "parlor.localhost)")
NO_OPENSSL = "Passkeys are off: they need the program openssl, version 1.1.1 or newer, at {path}"


@dataclass(frozen=True)
class Profile:
    """How a member is shown in one room. Display only: it never says who the member is."""

    name: str | None = None
    look: str | None = None


@dataclass(frozen=True)
class RoomMember:
    """One agent of a room. A live member names its session, and that is its `member_id`. A runner member has no
    session: `session` is None, and `member_id`, `label`, `provider` and `uid` come from its row.

    `handle` is None only for an agent that is linked without one; no room has such a member. `former` holds the old
    handles that still name this member in its room."""

    session: str | None
    handle: str | None
    token_sha256: str
    wake_socket: str | None = None
    member_id: str = ""
    kind: str = "live"
    site: str = "local"
    label: str | None = None
    provider: str | None = None
    uid: int | None = None
    profile: Profile | None = None
    former: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.member_id and self.session is not None:
            object.__setattr__(self, "member_id", self.session)


@dataclass(frozen=True)
class RoomLink:
    """Where a reference of one kind points: `url` holds `{id}` once, after the host."""

    kind: str
    label: str
    url: str


@dataclass(frozen=True)
class RoomExchange:
    """The key `exchange` of a shared room: this site's side of the link to the other site. No browser gets it."""

    site_slug: str
    repository: str
    pair_file: str
    carrier_socket: str
    carrier_uid: int
    operator_name: str
    # The files whose lines no message of this room may hold. The rules are the runner's key of the same name.
    secret_files: tuple = ()


@dataclass(frozen=True)
class RoomConfig:
    """One room block: the room and its roster of agent members."""

    id: str
    label: str
    database: str
    member_socket: str
    members: tuple[RoomMember, ...]
    kind: str = "local"
    form: str = "group"
    waker: str = "room"
    links: tuple[RoomLink, ...] = ()
    # Whether the members can write notes. Off, the room takes none, gives none to a member and shows none.
    notes: bool = True
    # Set if and only if `kind` is "shared".
    exchange: RoomExchange | None = None

    @property
    def paths(self):
        """Every path that the room has for itself."""
        own = (self.database, self.member_socket)
        return own if self.exchange is None else (*own, self.exchange.pair_file, self.exchange.carrier_socket)


@dataclass(frozen=True)
class DisplayDefaults:
    text_size: str
    density: str
    theme: str


@dataclass(frozen=True)
class SiteLink:
    label: str
    url: str


@dataclass(frozen=True)
class SignIn:
    """The block `sign_in`: the name that a passkey belongs to, and the program that checks a signature."""

    name: str
    # The one canonical origin, as a browser writes it. A printed link and the check of a passkey both take it here.
    origin: str
    openssl: str = DEFAULT_OPENSSL

    @property
    def is_local(self):
        return is_localhost(self.name)


@dataclass(frozen=True)
class SiteDefaults:
    name: str
    time_zone: str
    display: DisplayDefaults
    links: tuple[SiteLink, ...] = ()
    # The key `room_data` of the configuration, which stands beside the site block. No browser gets it.
    room_data: str | None = None
    # The path of the one member socket of the site, or None: no room of the page can have an agent then.
    agent_socket: str | None = None
    # The key `sign_in`, or None for a site from before. No browser gets it.
    sign_in: SignIn | None = None

    def description(self):
        """The defaults a signed-in browser needs; a device preference overrides each display value.

        The links appear only when the owner set some, so a site without them answers as it always did.
        """
        described = {"name": self.name, "timeZone": self.time_zone,
                     "display": {"textSize": self.display.text_size, "density": self.display.density,
                                 "theme": self.display.theme}}
        if self.links:
            described["links"] = [{"label": link.label, "url": link.url} for link in self.links]
        return described


def is_localhost(name):
    return name == "localhost" or name.endswith(".localhost")
