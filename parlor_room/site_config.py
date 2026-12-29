"""The site settings model: schema version, site defaults, session identifiers and the upgrade path.

Every way a configuration enters Parlor Room (serve, the enrollment commands, and later first setup and the
settings editor) passes through `load_site_config`, so one set of rules validates them all.

The constants, the records of the model and `is_localhost` live in `site_config_parts.py`, split out of this file so
that each file stays at most 600 working lines; every name of that file still imports from here.
"""

import copy
import ipaddress
import os
import posixpath
import re
import subprocess
import unicodedata
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The limits, the records and `is_localhost` lie in the parts module; this module still gives each name it gave
# before the split, also the ones that nothing below reads.
from .site_config_parts import (CATALOG_NAME, CHOSEN_HANDLE, DEFAULT_OPENSSL, DEFAULT_SITE, DELETED_NAME, DENSITIES,
                                DISPLAY_CHOICES, DOMAIN_NAME, EXCHANGE_KEYS, EXCHANGE_OPTIONAL_KEYS, LOOKS,
                                MAX_CHAT_NAME, MAX_CHOSEN_HANDLE, MAX_DIRECT_ROOMS, MAX_EXCHANGE_ROOMS,
                                MAX_GROUP_ROOMS, MAX_LINK_LABEL, MAX_LINK_URL, MAX_NAME, MAX_ROOM_LINKS,
                                MAX_ROOM_LINK_LABEL, MAX_ROOM_MEMBERS, MAX_SESSION_ID, MEMBER_KEYS, MEMBER_SITES,
                                NO_OPENSSL, NO_PASSKEY_NAME, NUMBER_LABEL, OPENSSL_SECONDS, OPENSSL_VERSION,
                                OPERATOR_ID, REPOSITORY, RESERVED_CHAT_NAMES, RESERVED_HANDLES, ROOM_DATA_NAME,
                                ROOM_FORMS, ROOM_HANDLE, ROOM_KEYS, ROOM_KINDS, ROOM_LINK_KIND, ROOM_OPTIONAL_KEYS,
                                ROOM_WAKERS, RUNNER_KEYS, RUNNER_PROVIDERS, SCHEMA_VERSION, SOCKET_NAME, TEXT_SIZES,
                                THEMES, TOKEN_SHA256, WAKE_LEDGER_NAME, DisplayDefaults, Profile, RoomConfig,
                                RoomExchange, RoomLink, RoomMember, SignIn, SiteDefaults, SiteLink, _HOST,
                                _REMOTE_PATH, _USER_AT, is_localhost)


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


def plain_path(path):
    """An absolute path in one spelling, for comparing two of them. It reads no file, so it follows no link."""
    return posixpath.normpath("/" + path.lstrip("/"))


def room_choice(raw, key, choices, what):
    """An optional word of a block; the first choice is the default."""
    value = raw.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"{what} must be one of: {', '.join(choices)}")
    return value


def chat_name_key(name):
    """A chat name as a reader takes it: without regard to case, to a wide or styled form of a letter, or to a
    leading @. Two names with one key would look like one member."""
    return unicodedata.normalize("NFKC", name).casefold().lstrip("@ ")


def handle_from(label):
    """The word that a tmux window, a session or an agent ID takes from a label: small letters, no accents, and a "-" for
    every other character. The default @ name of an agent follows another rule: `default_handle`."""
    plain = "".join(char for char in unicodedata.normalize("NFKD", label.lower()) if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:MAX_CHOSEN_HANDLE].rstrip("-")


def default_handle(name):
    """The @ name that the screen name of an agent suggests: small letters, no accents, and every character that is not a
    letter or a digit removed, so "Juniper Vale" gives "junipervale" and "Dr. Moss-Hill 2" gives "drmosshill2". It is cut
    at the end to the limit of a chosen handle, and can be empty, too short or a reserved word, so `chosen_handle` checks
    it."""
    plain = unicodedata.normalize("NFKD", name.lower())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", plain)[:MAX_CHOSEN_HANDLE]


def chosen_handle(value):
    """A handle that somebody chooses for a room, in small letters. A ValueError when it breaks the rule."""
    # `lower` makes a plain letter of a few signs that are none, so those are refused before it.
    handle = value.lower() if isinstance(value, str) and value.isascii() else ""
    if not CHOSEN_HANDLE.fullmatch(handle) or handle in RESERVED_HANDLES:
        raise ValueError(f"A handle is 2 to {MAX_CHOSEN_HANDLE} characters of a-z, 0-9 and -, with a letter or digit at both "
                         "ends, and not a reserved word")
    return handle


def numbered_handle(handle, is_taken):
    """The handle with the first free number from 2 directly behind it, and no "-" ("junipervale2")."""
    base, number = handle.strip("-") or "agent", 2
    while True:
        end = str(number)
        found = base[:MAX_CHOSEN_HANDLE - len(end)] + end
        if not is_taken(found):
            return found
        number += 1


def parse_room_links(raw):
    if not isinstance(raw, dict) or len(raw) > MAX_ROOM_LINKS:
        raise ValueError(f"The room links are an object of at most {MAX_ROOM_LINKS} kinds")
    links = []
    for kind, row in raw.items():
        if not isinstance(kind, str) or not ROOM_LINK_KIND.fullmatch(kind):
            raise ValueError("A room link kind is 2 to 16 characters of a-z")
        if not isinstance(row, dict) or set(row) != {"label", "url"}:
            raise ValueError("Each room link holds exactly label and url")
        label, url = room_text(row["label"], "A room link label", MAX_ROOM_LINK_LABEL), row["url"]
        if not valid_link_url(url) or not url.startswith(("https://", "http://")):
            raise ValueError("A room link url must be a full http or https URL with no spaces, user name or password")
        # An agent chooses the ID. In the host it would choose where the operator's click goes.
        if url.count("{id}") != 1 or "{id}" in urlsplit(url).netloc:
            raise ValueError("A room link url holds {id} exactly once, after the host")
        links.append(RoomLink(kind, label, url))
    return tuple(links)


def parse_profile(raw):
    if not isinstance(raw, dict) or set(raw) - {"name", "look"}:
        raise ValueError("A room member profile holds only name and look")
    name, look = None, None
    if "name" in raw:
        name = room_text(raw["name"], "A chat name", MAX_CHAT_NAME)
        if chat_name_key(name) in RESERVED_CHAT_NAMES:
            raise ValueError('A chat name cannot be "You" or "operator"')
    if "look" in raw:
        look = raw["look"]
        if look not in LOOKS:
            raise ValueError(f"A room member look must be one of: {', '.join(LOOKS)}")
    return Profile(name, look)


def parse_runner(raw):
    """The fields of a runner member that a live member takes from its session."""
    if not isinstance(raw, dict) or set(raw) != RUNNER_KEYS:
        raise ValueError("A runner holds exactly " + ", ".join(sorted(RUNNER_KEYS)))
    identifier = room_text(raw["id"], "A runner ID", MAX_SESSION_ID)
    label = room_text(raw["label"], "A runner label", MAX_NAME)
    if raw["provider"] not in RUNNER_PROVIDERS:
        raise ValueError(f"A runner provider must be one of: {', '.join(RUNNER_PROVIDERS)}")
    if type(raw["uid"]) is not int or raw["uid"] <= 0:
        raise ValueError("A runner needs one unprivileged owner UID")
    return {"member_id": identifier, "kind": "runner", "label": label, "provider": raw["provider"],
            "uid": raw["uid"]}


def parse_member(row):
    if not isinstance(row, dict) or set(row) - MEMBER_KEYS or not {"handle", "token_sha256"} <= set(row):
        raise ValueError("A room member holds session or runner, handle and token_sha256, and may hold "
                         "wake_socket, site and profile")
    if ("session" in row) == ("runner" in row):
        raise ValueError("A room member holds one of session and runner, never both")
    session, runner = None, {}
    if "runner" in row:
        runner = parse_runner(row["runner"])
    else:
        try:
            session = session_id(row["session"])
        except ValueError:
            raise ValueError("A room member names its session by the session ID") from None
    if OPERATOR_ID in (session, runner.get("member_id")):
        raise ValueError(f'A room member cannot have the ID "{OPERATOR_ID}": it is the operator\'s own')
    handle, token = row["handle"], row["token_sha256"]
    if isinstance(handle, str) and handle.lower() in RESERVED_HANDLES:
        raise ValueError(f"The handle {handle} is reserved")
    if not isinstance(handle, str) or not ROOM_HANDLE.fullmatch(handle):
        raise ValueError("A room member handle is 2 to 24 characters of a-z, 0-9 and -")
    if not isinstance(token, str) or not TOKEN_SHA256.fullmatch(token):
        raise ValueError("A room member token_sha256 is 64 lower-case hex digits")
    wake_socket = row.get("wake_socket")
    if "wake_socket" in row:
        room_path(wake_socket, "A room member wake socket")
    elif runner:
        raise ValueError("A runner needs a wake_socket: the wake is the only way it ever runs")
    site = room_choice(row, "site", MEMBER_SITES, "A room member site")
    if site != "local":
        raise ValueError("A room member of another site is refused: the other site names its own members")
    profile = parse_profile(row["profile"]) if "profile" in row else None
    return RoomMember(session, handle, token, wake_socket, site=site, profile=profile, **runner)


def check_chat_names(members):
    """No member of a room is shown under the name of another one."""
    taken = set()
    for member in members:
        if member.profile is None or member.profile.name is None:
            continue
        key = chat_name_key(member.profile.name)
        if any(other.handle == key for other in members if other is not member):
            raise ValueError("A chat name is the handle of another room member")
        if key in taken:
            raise ValueError("Two room members share one chat name")
        taken.add(key)


def exchange_secret_files(raw):
    """The optional key `secret_files` of the exchange block, under the rules of the runner's key of the same name:
    a list of texts, and each of them an absolute printable path. A refusal names no path of a file."""
    value = raw.get("secret_files", [])
    if not isinstance(value, list) or not all(isinstance(part, str) and "\x00" not in part for part in value):
        raise ValueError("The exchange secret_files must be a list of texts")
    if not all(os.path.isabs(part) and part.isprintable() for part in value):
        raise ValueError("Each path of the exchange secret_files must be absolute")
    return tuple(value)


def parse_exchange(raw):
    """The key `exchange` of a room block. No refusal repeats the repository, which can hold a password by mistake."""
    # Here and not above: the records take names from this module, and a site with local rooms never reads the family.
    from .exchange import records
    if (not isinstance(raw, dict) or not EXCHANGE_KEYS <= set(raw)
            or set(raw) - EXCHANGE_KEYS - EXCHANGE_OPTIONAL_KEYS):
        raise ValueError("The exchange block holds exactly " + ", ".join(sorted(EXCHANGE_KEYS))
                         + "; it may hold " + ", ".join(sorted(EXCHANGE_OPTIONAL_KEYS)))
    slug, repository = raw["site_slug"], raw["repository"]
    if not isinstance(slug, str) or not records.SITE_SLUG.fullmatch(slug) or slug in RESERVED_HANDLES:
        raise ValueError("The exchange site_slug is 2 to 20 characters of a-z, 0-9 and -, with a letter or digit at both "
                         "ends, and not a reserved word")
    remote = REPOSITORY.fullmatch(repository) if isinstance(repository, str) and len(repository) <= MAX_LINK_URL else None
    port = remote.group("port") if remote else None
    if remote is None or port is not None and not 1 <= int(port) <= 65535:
        raise ValueError("The exchange repository is an https:// address with no user name or password, an ssh:// address "
                         "with no password, or git@host:owner/repo.git")
    pair_file = room_path(raw["pair_file"], "The exchange pair_file")
    carrier_socket = room_path(raw["carrier_socket"], "The exchange carrier_socket")
    if type(raw["carrier_uid"]) is not int or raw["carrier_uid"] <= 0:
        raise ValueError("The exchange carrier_uid is one unprivileged UID")
    name = room_text(raw["operator_name"], "The exchange operator_name", records.MAX_LABEL)
    # The roster of an exchange room folds a chat name the same way (`_clash` in `exchange/roster.py`), but that
    # module reads `chat_name_key` from here, so the same folding stands here: `chat_name_key` of the name,
    # stripped, against `RESERVED_HANDLES`, and the empty key such a name can fold to, which `_clash` also refuses.
    key = chat_name_key(name).strip()
    if not key:
        raise ValueError("The exchange operator_name is not only @ and spaces")
    if key in RESERVED_HANDLES:
        raise ValueError("The exchange operator_name cannot be Operator, You, Room, All, Everyone or Notice")
    return RoomExchange(slug, repository, pair_file, carrier_socket, raw["carrier_uid"], name,
                        exchange_secret_files(raw))


def lies_in(path, folder):
    """Whether a path is a folder or lies in it, as both are written or with their links followed."""
    pairs = ((plain_path(path), plain_path(folder)), (os.path.realpath(path), os.path.realpath(folder)))
    return any(one == other or one.startswith(other.rstrip("/") + "/") for one, other in pairs)


def check_pair_file(path, config):
    """The key file of a pairing stands beside the access file, and in no folder that an agent or a commit can reach."""
    if lies_in(path, str(Path(__file__).resolve().parents[1])):
        raise ValueError("The exchange pair_file must be outside the checkout of Parlor Room")
    # The grants are checked after the rooms (`registry.parse_grants`), so a malformed one is passed over here.
    grants = config.get("registrations")
    folders = []
    for grant in grants if isinstance(grants, list) else ():
        if isinstance(grant, dict):
            roots = grant.get("roots")
            folders += [grant.get("dir"), *(roots if isinstance(roots, list) else ())]
    folders += [posixpath.dirname(row["transcript"]) for row in config["sessions"] if isinstance(row.get("transcript"), str)]
    for folder in folders:
        if isinstance(folder, str) and folder.startswith("/") and "\x00" not in folder and lies_in(path, folder):
            raise ValueError("The exchange pair_file must be outside every grant root, registration folder and "
                             "transcript folder")
    access = config.get("access_file")
    if isinstance(access, str) and "\x00" not in access:
        access = posixpath.abspath(access)
        if os.path.realpath(posixpath.dirname(path)) != os.path.realpath(posixpath.dirname(access)):
            raise ValueError("The exchange pair_file must stand in the folder of the access_file")
        access_paths = (access, str(Path(access).with_suffix(".lock")))
        if any(plain_path(path) == other or os.path.realpath(path) == os.path.realpath(other) for other in access_paths):
            raise ValueError("The exchange pair_file needs a path of its own, not the access_file or its lock")


def parse_room(raw):
    """Check one room block and return it as a RoomConfig. It checks the block alone: what holds between rooms is
    checked by `parse_rooms`, and whether each member's session exists and has an owner is checked where the
    sessions are built (`sessions.Settings`)."""
    if not isinstance(raw, dict) or not ROOM_KEYS <= set(raw) or set(raw) - ROOM_KEYS - ROOM_OPTIONAL_KEYS:
        raise ValueError("A room block holds " + ", ".join(sorted(ROOM_KEYS)) + ", and may hold "
                         + ", ".join(sorted(ROOM_OPTIONAL_KEYS)))
    try:
        identifier = session_id(raw["id"])
    except ValueError:
        raise ValueError(f"The room ID is 1 to {MAX_SESSION_ID} printable characters with no outer spaces") from None
    label = room_text(raw["label"], "The room label", MAX_NAME)
    database = room_path(raw["database"], "The room database")
    member_socket = room_path(raw["member_socket"], "The room member socket")
    if plain_path(database) == plain_path(member_socket):
        raise ValueError("The room database and the member socket need different paths")
    kind = room_choice(raw, "kind", ROOM_KINDS, "The room kind")
    if (kind == "shared") != ("exchange" in raw):
        raise ValueError("A shared room needs an exchange block, and a local room has none")
    form = room_choice(raw, "form", ROOM_FORMS, "The room form")
    if kind == "shared" and form != "group":
        raise ValueError("A shared room is a group room")
    exchange = parse_exchange(raw["exchange"]) if "exchange" in raw else None
    waker = room_choice(raw, "waker", ROOM_WAKERS, "The room waker")
    links = parse_room_links(raw.get("links", {}))
    notes = raw.get("notes", True)
    if type(notes) is not bool:
        raise ValueError("The room notes must be true or false")
    rows = raw["members"]
    if not isinstance(rows, list) or len(rows) > MAX_ROOM_MEMBERS:
        raise ValueError(f"The room members are a list of at most {MAX_ROOM_MEMBERS}")
    members = tuple(parse_member(row) for row in rows)
    if form == "direct" and len(members) != 1:
        raise ValueError("A direct room has exactly one member")
    # Each of these names one member. A repeat would make two members answer to one name, one token or one
    # wake endpoint.
    for field, what in (("member_id", "session or runner ID"), ("handle", "handle"), ("token_sha256", "token"),
                        ("wake_socket", "wake socket")):
        values = [getattr(member, field) for member in members if getattr(member, field) is not None]
        if len(set(values)) != len(values):
            raise ValueError(f"Two room members share one {what}")
    check_chat_names(members)
    return RoomConfig(identifier, label, database, member_socket, members, kind, form, waker, links, notes, exchange)


def parse_rooms(config):
    """Every room of a configuration, in the order of the file: the `rooms` list, or its short form `room`. The
    session rows must be checked before this call (`load_site_config`)."""
    if "room" in config and "rooms" in config:
        raise ValueError("Configure room or rooms, never both")
    raw = [config["room"]] if "room" in config else config.get("rooms", [])
    if not isinstance(raw, list):
        raise ValueError("Configure rooms as a list of room blocks")
    rooms = tuple(parse_room(block) for block in raw)
    shared = [room for room in rooms if room.exchange is not None]
    groups = sum(room.form == "group" for room in rooms) - len(shared)
    if groups > MAX_GROUP_ROOMS:
        raise ValueError(f"This version opens at most {MAX_GROUP_ROOMS} group room")
    if len(shared) > MAX_EXCHANGE_ROOMS:
        raise ValueError(f"This version opens at most {MAX_EXCHANGE_ROOMS} exchange room")
    if len(rooms) - groups - len(shared) > MAX_DIRECT_ROOMS:
        raise ValueError(f"Configure at most {MAX_DIRECT_ROOMS} direct rooms")
    # The file is the room and the socket is its door. A repeat would mix two rosters.
    databases = {plain_path(room.database) for room in rooms}
    sockets = {plain_path(room.member_socket) for room in rooms}
    for values, what in (({room.id for room in rooms}, "ID"), (databases, "database"), (sockets, "member socket")):
        if len(values) != len(rooms):
            raise ValueError(f"Two rooms share one {what}")
    if databases & sockets:
        raise ValueError("The database of one room is the member socket of another")
    used = [plain_path(path) for room in rooms for path in room.paths]
    if len(set(used)) != len(used):
        raise ValueError("The exchange pair_file and carrier_socket need paths of their own")
    for room in shared:
        check_pair_file(room.exchange.pair_file, config)
    check_room_ids(rooms, {row["id"] for row in config["sessions"]})
    return rooms


def check_room_ids(rooms, sessions):
    """One ID is one agent in every room: the limits a member has across rooms are counted by its ID."""
    if any(room.id in sessions for room in rooms):
        raise ValueError("The room ID repeats a session ID")
    known = {}
    for member in (member for room in rooms for member in room.members):
        first = known.setdefault(member.member_id, member)
        if first.kind != member.kind or (member.kind == "runner" and member.member_id in sessions):
            raise ValueError("A runner ID repeats a session ID")
        if (first.provider, first.uid) != (member.provider, member.uid):
            raise ValueError("One runner ID in two rooms needs the same provider and uid")


def parse_wake_ledger(config, rooms):
    """The path of the wake ledger: the key `wake_ledger`, or a file beside the first room's database. None for a
    configuration with neither."""
    if "wake_ledger" in config:
        path = room_path(config["wake_ledger"], "The wake_ledger")
    elif rooms:
        path = posixpath.join(posixpath.dirname(rooms[0].database), WAKE_LEDGER_NAME)
    else:
        return None
    # The ledger is written whole and renamed into place, which would replace a room's file.
    if plain_path(path) in {plain_path(used) for room in rooms for used in room.paths}:
        raise ValueError("The wake_ledger needs a path of its own, not a room's database, socket or key file")
    return path


def parse_room_data(config, rooms):
    """The folder for the rooms that the page makes: the key `room_data`, or `rooms` beside the access file. None for a
    configuration with neither."""
    if "room_data" in config:
        folder = plain_path(room_path(config["room_data"], "The room_data"))
    elif isinstance(config.get("access_file"), str):
        folder = posixpath.join(posixpath.dirname(posixpath.abspath(config["access_file"])), ROOM_DATA_NAME)
    else:
        return None
    # The catalog and the files of a deleted room are the server's own. No room, socket or ledger may lie on them.
    own, deleted = posixpath.join(folder, CATALOG_NAME), posixpath.join(folder, DELETED_NAME)
    ledger = parse_wake_ledger(config, rooms)
    for path in [used for room in rooms for used in room.paths] + ([ledger] if ledger else []):
        if plain_path(path) == own or plain_path(path) == deleted or plain_path(path).startswith(deleted + "/"):
            raise ValueError("A path of the configuration lies on the catalog or the deleted rooms of room_data")
    return folder


def parse_agent_socket(config, rooms, room_data):
    """The member socket for every room but the direct ones: the key `agent_socket`, or the member socket of the
    configured group room, so that the member files of before keep their path. The local one goes before the exchange
    room, in any order of the file. A site with neither has it in `room_data`, which only agents of the server's own
    account can reach."""
    group = min((room for room in rooms if room.form == "group"), key=lambda room: room.exchange is not None, default=None)
    if "agent_socket" not in config:
        if group is not None:
            return group.member_socket
        return None if room_data is None else posixpath.join(room_data, SOCKET_NAME)
    path = plain_path(room_path(config["agent_socket"], "The agent_socket"))
    used = [other for room in rooms for other in room.paths if room is not group or other != room.member_socket]
    ledger = parse_wake_ledger(config, rooms)
    if (path in {plain_path(other) for other in used + ([ledger] if ledger else [])}
            or room_data is not None and (path == room_data or path.startswith(room_data + "/"))):
        raise ValueError("The agent_socket needs a path of its own")
    return path


def parse_sign_in(config):
    """The block `sign_in` as a SignIn, or None for a configuration without it. A real name without a certificate is
    taken: that site starts, and `passkeys_missing` says why it can have no passkey."""
    if "sign_in" not in config:
        return None
    raw = config["sign_in"]
    if not isinstance(raw, dict) or "name" not in raw or set(raw) - {"name", "openssl"}:
        raise ValueError("The sign_in block holds name, and may hold openssl")
    name, hosts = raw["name"], config["hosts"]
    if (not isinstance(name, str) or not DOMAIN_NAME.fullmatch(name)
            or NUMBER_LABEL.fullmatch(name.rpartition(".")[2])):
        raise ValueError("The sign_in name is a domain name in small letters, never an IP address")
    if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
        raise ValueError("Configure hosts as a list of texts")
    scheme, usual_port = ("https", 443) if config.get("certificate") else ("http", 80)
    origins = set()
    for host in hosts:
        if host.partition(":")[0] == name:
            port = urlsplit(f"//{host}").port
            # A browser leaves the usual port out of an origin.
            origins.add(f"{scheme}://{name}" + ("" if port in (None, usual_port) else f":{port}"))
    if len(origins) != 1:
        raise ValueError("The sign_in name must be the host part of exactly one entry of hosts")
    if is_localhost(name):
        binds = map(ipaddress.ip_address, config.get("binds", [config.get("bind")]))
        clients = map(ipaddress.ip_network, config["clients"])
        if not all(place.is_loopback for place in (*binds, *clients)):
            raise ValueError("A site whose sign_in name ends in localhost has only loopback addresses in binds and clients")
    return SignIn(name, origins.pop(), room_path(raw.get("openssl", DEFAULT_OPENSSL), "The sign_in openssl"))


def openssl_is_fit(path):
    """Whether the program at `path` says that it is OpenSSL 1.1.1 or newer. Every doubt is a no."""
    try:
        done = subprocess.run([path, "version"], stdin=subprocess.DEVNULL, capture_output=True, env={}, cwd="/",
                              timeout=OPENSSL_SECONDS)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    found = OPENSSL_VERSION.match(done.stdout.decode("ascii", "replace"))
    return done.returncode == 0 and found is not None and tuple(map(int, found.groups())) >= (1, 1, 1)


def passkeys_missing(site):
    """None when the site is fit for a passkey, else the one sentence that names what is missing. It starts `openssl`, so
    ask it for a command or a page and not for each request. Whether a browser trusts the certificate is not seen here."""
    sign_in = site.sign_in
    if sign_in is None or not (sign_in.is_local or sign_in.origin.startswith("https://")):
        return NO_PASSKEY_NAME
    return None if openssl_is_fit(sign_in.openssl) else NO_OPENSSL.format(path=sign_in.openssl)


def load_site_config(config):
    """Upgrade a configuration and validate its site block, session IDs, rooms and sign-in name; return the upgraded
    configuration and the site. An exchange room is refused while a module of `parlor_room.exchange` is not built."""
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
    # A configuration without a room runs as it did before the room existed: both calls then find nothing.
    rooms = parse_rooms(upgraded)
    parse_wake_ledger(upgraded, rooms)
    room_data = parse_room_data(upgraded, rooms)
    site = replace(site, room_data=room_data, agent_socket=parse_agent_socket(upgraded, rooms, room_data),
                   sign_in=parse_sign_in(upgraded))
    if any(room.exchange is not None for room in rooms):
        # Last, so a mistake in the block is named first. A site with local rooms never reads the family.
        from . import exchange
        exchange.start_check(rooms)
    return upgraded, site
