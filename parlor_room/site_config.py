"""The site settings model: schema version, site defaults, session identifiers and the upgrade path.

Every way a configuration enters Parlor Room (serve, the enrollment commands, and later first setup and the
settings editor) passes through `load_site_config`, so one set of rules validates them all.
"""

import copy
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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
ROOM_KEYS = frozenset({"id", "label", "database", "member_socket", "members"})
MEMBER_KEYS = frozenset({"session", "handle", "wake_socket", "token_sha256"})
# Lower case only, so two handles that differ are still different without regard to case.
ROOM_HANDLE = re.compile(r"[a-z0-9-]{2,24}")
TOKEN_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class RoomMember:
    session: str
    handle: str
    token_sha256: str
    wake_socket: str | None = None


@dataclass(frozen=True)
class RoomConfig:
    """The `room` block: the one shared room and its roster of agent members."""

    id: str
    label: str
    database: str
    member_socket: str
    members: tuple[RoomMember, ...]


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
class SiteDefaults:
    name: str
    time_zone: str
    display: DisplayDefaults
    links: tuple[SiteLink, ...] = ()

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


def upgrade(config):
    """Return a current-schema copy of a configuration, leaving the caller's copy untouched.

    This is the one place that knows older layouts. Version 0 is every file written before the schema stamp:
    it gains the stamp and the default site block, and keeps its sessions, labels and grants exactly as they
    were. A version newer than this build refuses, so a rollback never runs on settings it cannot read.
    """
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a JSON object")
    version = config.get("schema", 0)
    if type(version) is not int or version < 0:
        raise ValueError("The configuration schema must be a whole number")
    if version > SCHEMA_VERSION:
        raise ValueError("The configuration is from a newer Parlor Room; update before you serve it")
    upgraded = copy.deepcopy(config)
    if version == 0:
        if "site" in upgraded:
            raise ValueError("A configuration with a site block needs a schema number")
        upgraded["site"] = copy.deepcopy(DEFAULT_SITE)
    upgraded["schema"] = SCHEMA_VERSION
    return upgraded


def parse_site(raw):
    if not isinstance(raw, dict) or set(raw) - {"name", "time_zone", "display", "links"}:
        raise ValueError("The site block holds only name, time_zone, display and links")
    name = raw.get("name", DEFAULT_SITE["name"])
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME or name != name.strip() or not name.isprintable():
        raise ValueError(f"The site name is 1 to {MAX_NAME} printable characters")
    time_zone = raw.get("time_zone", DEFAULT_SITE["time_zone"])
    if not valid_time_zone(time_zone):
        raise ValueError("The site time zone must be an IANA name such as America/Chicago")
    return SiteDefaults(name, time_zone, parse_display(raw.get("display", {})), parse_links(raw.get("links", [])))


def parse_links(raw):
    if not isinstance(raw, list):
        raise ValueError("The site links must be a list")
    links = []
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"label", "url"}:
            raise ValueError("Each site link holds exactly label and url")
        label, url = row["label"], row["url"]
        if (not isinstance(label, str) or not 0 < len(label) <= MAX_LINK_LABEL or label != label.strip()
                or not label.isprintable()):
            raise ValueError(f"A site link label is 1 to {MAX_LINK_LABEL} printable characters with no outer spaces")
        if not valid_link_url(url):
            raise ValueError("A site link url must be a full http or https URL with no spaces, user name or password")
        links.append(SiteLink(label, url))
    return tuple(links)


def valid_link_url(url):
    # Browsers drop tabs and line breaks and read "\" as "/", so a URL with them could open another address
    # than the one checked here.
    if (not isinstance(url, str) or not 0 < len(url) <= MAX_LINK_URL or not url.isprintable()
            or " " in url or "\\" in url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # Reading the port is what checks it.
    except ValueError:
        return False
    # Every signed-in browser receives the links, so a URL must not carry a credential.
    return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc


def parse_display(raw):
    if not isinstance(raw, dict) or set(raw) - set(DISPLAY_CHOICES):
        raise ValueError("The display defaults hold only text_size, density and theme")
    values = {}
    for field, choices in DISPLAY_CHOICES.items():
        value = raw.get(field, DEFAULT_SITE["display"][field])
        if value not in choices:
            raise ValueError(f"The display {field} must be one of: {', '.join(choices)}")
        values[field] = value
    return DisplayDefaults(**values)


def valid_time_zone(name):
    # UTC needs no time zone data, so a host without tzdata still loads the default site.
    if name == "UTC":
        return True
    if not isinstance(name, str) or not 0 < len(name) <= 64 or not name.isprintable():
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def session_id(value):
    """Check a stable session ID. Links, drafts, history, receipts and queues all key on it, so it is never
    rewritten: an ID that fails here must be fixed by the owner, not renamed by an upgrade."""
    if (not isinstance(value, str) or not 0 < len(value) <= MAX_SESSION_ID or value != value.strip()
            or not value.isprintable()):
        raise ValueError(f"A session ID is 1 to {MAX_SESSION_ID} printable characters with no outer spaces")
    return value


def room_text(value, what, limit):
    if (not isinstance(value, str) or not 0 < len(value) <= limit or value != value.strip()
            or not value.isprintable()):
        raise ValueError(f"{what} is 1 to {limit} printable characters with no outer spaces")
    return value


def room_path(value, what):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ValueError(f"{what} must be an absolute path")
    return value


def parse_room(raw):
    """Check the `room` block and return it as a RoomConfig. It checks the block alone: whether each member's
    session exists and has an owner is checked where the sessions are built (`sessions.Settings`)."""
    if not isinstance(raw, dict) or set(raw) != ROOM_KEYS:
        raise ValueError("The room block holds exactly " + ", ".join(sorted(ROOM_KEYS)))
    try:
        identifier = session_id(raw["id"])
    except ValueError:
        raise ValueError(f"The room ID is 1 to {MAX_SESSION_ID} printable characters with no outer spaces") from None
    label = room_text(raw["label"], "The room label", MAX_NAME)
    database = room_path(raw["database"], "The room database")
    member_socket = room_path(raw["member_socket"], "The room member socket")
    if database == member_socket:
        raise ValueError("The room database and the member socket need different paths")
    rows = raw["members"]
    if not isinstance(rows, list) or len(rows) > MAX_ROOM_MEMBERS:
        raise ValueError(f"The room members are a list of at most {MAX_ROOM_MEMBERS}")
    members = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) - MEMBER_KEYS
                or not {"session", "handle", "token_sha256"} <= set(row)):
            raise ValueError("A room member holds session, handle and token_sha256, and may hold wake_socket")
        try:
            session = session_id(row["session"])
        except ValueError:
            raise ValueError("A room member names its session by the session ID") from None
        handle, token = row["handle"], row["token_sha256"]
        if not isinstance(handle, str) or not ROOM_HANDLE.fullmatch(handle):
            raise ValueError("A room member handle is 2 to 24 characters of a-z, 0-9 and -")
        if not isinstance(token, str) or not TOKEN_SHA256.fullmatch(token):
            raise ValueError("A room member token_sha256 is 64 lower-case hex digits")
        wake_socket = row.get("wake_socket")
        if "wake_socket" in row:
            room_path(wake_socket, "A room member wake socket")
        members.append(RoomMember(session, handle, token, wake_socket))
    # Each of these names one member. A repeat would make two members answer to one name, one token or one
    # wake endpoint.
    for field, what in (("session", "session"), ("handle", "handle"), ("token_sha256", "token"),
                        ("wake_socket", "wake socket")):
        values = [getattr(member, field) for member in members if getattr(member, field) is not None]
        if len(set(values)) != len(values):
            raise ValueError(f"Two room members share one {what}")
    return RoomConfig(identifier, label, database, member_socket, tuple(members))


def load_site_config(config):
    """Upgrade a configuration and validate its site block, session IDs and room block; return the upgraded
    configuration and the site."""
    upgraded = upgrade(config)
    site = parse_site(upgraded.get("site", {}))
    sessions = upgraded.get("sessions")
    if not isinstance(sessions, list):
        raise ValueError("Configure sessions as a list")
    seen = set()
    for row in sessions:
        if not isinstance(row, dict):
            raise ValueError("Each session must be a JSON object")
        identifier = session_id(row.get("id"))
        if identifier in seen:
            raise ValueError("Repeated session ID")
        seen.add(identifier)
    # A configuration without a room block runs as it did before the room existed.
    if "room" in upgraded and parse_room(upgraded["room"]).id in seen:
        raise ValueError("The room ID repeats a session ID")
    return upgraded, site
