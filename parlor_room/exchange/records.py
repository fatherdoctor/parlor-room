"""Every shared record, limit and word of the exchange room (docs/designs/v05-exchange-room.md, section 3).

No logic lives here: only names, numbers and plain records. Each module of the package, each fake and the
partner's carrier take a word from this file and never write it a second time. The headings name the section
of the design that a group comes from.
"""

import re
from typing import NamedTuple

from ..messages import MAX_JSON, MAX_MESSAGE
from ..site_config import ROOM_HANDLE as ROOM_HANDLE, RESERVED_HANDLES as RESERVED_HANDLES


# --- Versions (3.2, 3.3, 3.5) ---

CONTRACT_VERSION = 1    # `v` of an envelope. A higher one holds the stream (`newer_format`).
API_VERSION = 1         # `api` of the carrier socket.
PAIR_FILE_SCHEMA = 1    # `schema` of the key file.


# --- The envelope (3.2) ---

MAX_LINE = MAX_JSON                     # the JSON payload of one envelope, in bytes: 97,024
MAX_BODY = MAX_MESSAGE                  # a message body, in characters: 8,000
MAC_HEX = 64                            # the check value, as lowercase hex digits
MAX_CHUNK_LINE = MAC_HEX + 1 + MAX_LINE + 1     # `<mac> <line>\n` in a chunk file: 97,090 bytes

# The fixed first bytes of each use of the pairing value: one label for each use.
MAC_LABEL = b"parlor-exchange/1\n"
SEND_LABEL = b"parlor-exchange/1 send\n"
CHECK_LABEL = b"parlor-exchange/1 check\n"

ENVELOPE_FIELDS = ("v", "pair", "origin", "epoch", "n", "type", "sent")
FREE_FIELD = "x"        # the one object that a reader passes over

# Never a field of any envelope: these belong to the receiving room.
FORBIDDEN_FIELDS = ("hop", "ack", "sender_site", "standing", "mentions", "trigger", "settings", "url", "file")

# For each type: the fields it must have, and the fields it may have, beside ENVELOPE_FIELDS and FREE_FIELD.
TYPE_FIELDS = {
    "hello": (("label", "site_slug", "release", "formats", "features", "confirmed", "prev_last"), ()),
    "roster": (("members", "confirmed", "takes"), ()),
    "message": (("sender", "msg_id", "kind", "body", "seen"), ("for", "ref", "image", "outcome")),
    "receipt": (("through", "not_taken", "listed_from", "counts"), ()),
    "tombstone": (("target",), ()),
    "checkpoint": (("oldest",), ()),
    "gone": ((), ()),
}
ENVELOPE_TYPES = tuple(TYPE_FIELDS)
# Never stopped by `paused_outside`, a mute or a chat limit.
CONTROL_TYPES = ("hello", "roster", "receipt", "tombstone", "checkpoint", "gone")
MESSAGE_KINDS = ("message", "working")

ROSTER_MEMBER_FIELDS = ("id", "rev", "role", "handle", "name", "look", "kind", "provider", "model")
ROSTER_CONFIRMED_FIELDS = ("id", "rev")
MEMBER_ROLES = ("agent", "operator")
POSITION_FIELDS = ("epoch", "n")
FOR_FIELDS = ("origin", "epoch", "n")
REF_FIELDS = ("kind", "id")
NOT_TAKEN_FIELDS = ("epoch", "n", "why")

PAIR_ID = re.compile(r"[0-9a-f]{16}")
SITE_ID = re.compile(r"[0-9a-f]{16}")
CROSSING_ID = re.compile(r"[0-9a-f]{12}")
MSG_ID = re.compile(r"[0-9a-f]{32}")
MAC = re.compile(r"[0-9a-f]{64}")
SITE_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,18}[a-z0-9]")
REF_KIND = re.compile(r"[a-z]{2,16}")
REF_ID = re.compile(r"(?!\.+$)[A-Za-z0-9._-]{1,128}")
MAX_LABEL = 40                  # a site label and `operator_name`, in characters
OUTSIDE_PREFIX = "out."         # the local ID of an outside member: `out.<crossing ID>`
HOP_LOCAL = 0
HOP_INBOUND = 1


class Position(NamedTuple):
    """One place of a stream. Two positions compare as the stream orders them."""

    epoch: int
    n: int


class Offer(NamedTuple):
    """One envelope as a carrier hands it in: the fields of `inbox.take` after the room, in their order."""

    origin: str
    epoch: int
    n: int
    line: bytes
    mac: str


# --- The pairing and the key file (3.3) ---

PAIR_STATES = ("invited", "accepted", "confirmed", "cut")
PAIRING_BYTES = 32
EPOCH_BYTES = 4
MAX_EPOCH = (1 << (8 * EPOCH_BYTES)) - 1
PAIR_FILE_FIELDS = ("schema", "pair", "room", "site", "site_slug", "partner", "partner_slug", "partner_label",
                    "state", "epoch", "secret", "local_secret", "closed", "invited", "revision")
PAIR_FILE_OPTIONAL = ("next",)
PAIR_FILE_NEXT_FIELDS = ("epoch", "secret", "state", "distrust")    # the pending epoch of an open key change
PAIR_FILE_CLOSED_FIELDS = ("epoch", "secret", "last")   # an earlier epoch; `last` is the last `n` still taken
# Never in a settings backup, a preview, an answer of a route or an audit record.
PAIR_FILE_PRIVATE = ("secret", "local_secret")
PAIR_FILE_MODE = 0o600
INVITATION_PREFIX = "parlor-exchange-1."
INVITATION_FIELDS = ("pair", "site", "site_slug", "epoch", "secret", "label", "expires")
INVITATION_SECONDS = 24 * 60 * 60
CHECK_DIGIT_GROUPS = 2
CHECK_DIGIT_GROUP = 3
PIN_OFFERS = 4                  # the first envelopes of other branches offered while `partner` is null


# --- Tables (3.4) ---

class Table(NamedTuple):
    owner: str                  # the module of the package that creates it
    columns: tuple
    primary: tuple


TABLES = {
    "exchange_outbox": Table("outbox", ("pair", "epoch", "n", "type", "seq", "line", "mac", "state", "why",
                                        "made_at", "published_at", "gone_line", "gone_mac"), ("pair", "epoch", "n")),
    "exchange_cursor": Table("outbox", ("pair", "key", "value"), ("pair", "key")),
    "exchange_local_removals": Table("outbox", ("seq", "why"), ("seq",)),
    "exchange_unsent": Table("outbox", ("pair", "seq", "why", "name"), ("pair", "seq")),
    "exchange_partner": Table("roster", ("pair", "confirmed", "release", "formats", "features", "takes"),
                              ("pair",)),
    "exchange_seen": Table("inbox", ("pair", "origin", "epoch", "n", "digest", "type", "sender", "sender_site",
                                     "hop", "verdict", "seq", "sent", "taken_at", "seen_epoch", "seen_n"),
                           ("pair", "origin", "epoch", "n")),
    "exchange_streams": Table("inbox", ("pair", "origin", "epoch", "need", "newest_verified", "state",
                                        "held_why", "held_n", "oldest_offered", "newer"), ("pair", "origin", "epoch")),
    "exchange_counts": Table("border", ("reason", "day", "count"), ("reason", "day")),
    "exchange_members": Table("roster", ("pair", "site", "crossing_id", "member_id", "rev", "confirmed_rev",
                                         "role", "handle", "name", "look", "kind", "provider", "model", "state",
                                         "asks", "changed_at"), ("pair", "site", "crossing_id")),
    "exchange_settings": Table("border", ("key", "value"), ("key",)),
    "exchange_deleted": Table("retention", ("pair", "origin", "epoch", "n", "seq", "by", "at"),
                              ("pair", "origin", "epoch", "n")),
}
CURSOR_NAMES = ("exported_through", "next_n", "epoch", "oldest", "rewrite", "rewritten", "resume",
                "legacy_exported_through")
SETTINGS_REVISION = "revision"          # the one row of `exchange_settings` that is no border number
OUTBOX_STATES = ("queued", "published", "taken", "not_taken", "unconfirmed")
NOT_CONFIRMED = "not_confirmed"
UNSENT_REASONS = ("secret", "unsupported", NOT_CONFIRMED)
STREAM_STATES = ("open", "held", "closed")
MEMBER_SITES = ("local", "outside")
MEMBER_STATES = ("proposed", "confirmed", "refused", "withdrawn")
DELETED_BY = ("local", "partner", "purge")
VERDICTS_KEPT = 2_000           # verdicts of one stream that outlast their room row
COUNT_DAYS = 30                 # the daily counts


# --- The carrier socket (3.5) ---

SOCKET_LINE_MAX = 256 * 1024            # one request or answer line, with its newline: 262,144 bytes
MAX_BASE64_LINE = 4 * ((MAX_LINE + 2) // 3)     # a full envelope as base64 on the socket: 129,368 bytes
SOCKET_READ_SECONDS = 0.5
OUT_LIMIT = 50                          # envelopes in one page of `out`
OUT_PAGE_BYTES = 200 * 1024             # serialized JSON in one page of `out`

# For each verb: the fields of its request. Every request after `need` carries `api` and the `pair` of `need`.
SOCKET_REQUESTS = {
    "need": ("type",),
    "out": ("type", "api", "pair", "after", "limit"),
    "published": ("type", "api", "pair", "through", "rewrite"),
    "tip": ("type", "api", "pair", "origin", "epoch", "n", "line", "mac"),
    "in": ("type", "api", "pair", "origin", "epoch", "n", "line", "mac"),
    "status": ("type", "api", "pair", "fetch", "push", "rewrite_supported"),
}
SOCKET_VERBS = tuple(SOCKET_REQUESTS)
NEED_FIELDS = ("api", "state", "pair", "site", "partner", "repository", "streams", "out_after", "oldest",
               "rewrite", "resume")
NEED_STREAM_FIELDS = ("origin", "epoch", "need", "newest_verified", "state", "newer")
OUT_FIELDS = ("files", "more", "through")
OUT_FILE_FIELDS = ("epoch", "n", "line", "mac")
REPORT_FIELDS = ("at", "result", "detail")
STATUS_DETAIL = re.compile(r"[a-z][a-z0-9_]{0,31}")
CARRIER_RESULTS = ("ok", "timeout", "refused", "too_large", "no_remote", "force_refused", "habit_broken",
                   "secret_blocked", "error")
# `{"error": word}`: the one shape of every socket-level error.
SOCKET_ERRORS = ("bad_request", "too_large", "busy", "unavailable")


class StalePair(Exception):
    """The pairing of a call is not the one of now, or it is cut. The exchange modules raise it."""


# --- Verdicts (3.6, 3.13) ---

VERDICTS = ("held", "taken", "duplicate", "gap", "old", "cut", "unpaired", "too_large", "origin", "epoch_closed",
            "distrusted", "fork", "bad_mac", "shape", "unknown_type", "unknown_kind", "newer_format",
            "unknown_member", "rate", "paused", "muted", "window", "late", "full", "skipped")
# What a verdict does to its stream. Each verdict is in exactly one of the three.
VERDICTS_UNCHANGED = ("held", "duplicate", "gap", "old", "cut", "unpaired", "origin", "epoch_closed",
                      "distrusted", "full")
VERDICTS_HOLDING = ("too_large", "bad_mac", "fork", "newer_format")     # the stream becomes `held`
VERDICTS_SETTLING = ("taken", "shape", "unknown_type", "unknown_kind", "unknown_member", "rate", "paused",
                     "muted", "window", "late", "skipped")              # `need` moves; final
HELD_REASONS = VERDICTS_HOLDING
NOT_TAKEN_REASONS = tuple(word for word in VERDICTS_SETTLING if word != "taken")
HOLD_ACTIONS = ("again", "skip", "resume_habit")
UNSKIPPABLE = ("newer_format",)

AUDIT_IN = "exchange_in"
AUDIT_CARRIER = "exchange_carrier"
AUDIT_PEER_REFUSED = "peer_refused"
TRIGGER_SOURCE = "external"


# --- The border (3.8, 3.9) ---

class Limit(NamedTuple):
    """One number that an owner sets: lowered freely, raised to its ceiling. `None` is "none"."""

    default: object
    ceiling: object
    floor: object = 0


# The rows of `exchange_settings`.
BORDER = {
    "member_per_hour": Limit(12, 60),           # messages of one outside member
    "partner_per_hour": Limit(40, 120),         # messages of the partner in all
    "partner_per_minute": Limit(10, 30),
    "max_outside_members": Limit(4, 7),
    "late_days": Limit(7, 30, 1),               # an older message is `late`
    "long_absence": Limit(500, 2_000, 1),       # numbers below `newest_verified`
    "asks_per_member_hour": Limit(4, 12),       # external asks
    "asks_room_hour": Limit(12, 40),
    "keep_external_days": Limit(30, 30, 1),
    "paused_outside": Limit(False, True, False),        # `message` envelopes only
    "outside_everyone": Limit(False, True, False),
    "show_limits": Limit(True, True, False),            # "Show my limits to the partner"
}
# What `takes` of a roster tells the partner. It is shown there, and nothing else.
TAKES_FIELDS = ("member_per_hour", "partner_per_hour", "partner_per_minute", "late_days", "long_absence")
# The two numbers of one outside member, in `room_policy` under its member ID.
INBOUND_POLICY = ("inbound_per_hour", "inbound_gap")

ROOM_MEMBERS = 8                        # agent members over both sites
ROSTER_PEOPLE = 32                     # agents and accounts stated by one site
ROSTER_BYTES = 16 * 1024                # one roster statement
ASK_FRESH_SECONDS = 15 * 60             # `sent` within this of the local clock, or the mention is text
BACKLOG_SECONDS = 15 * 60               # an older `sent` is counted in its own time
OUTSIDE_EVERYONE_SECONDS = 10 * 60      # one `@everyone` from outside
EXTERNAL_KEPT = 2_000                   # stored external messages

# The carrier's own limits. All are fixed.
CHUNK_ENVELOPES = 100                   # a new chunk file after this many
CHUNK_BYTES = 64 * 1024                 # or after this many bytes
CHUNK_READ_MAX = 256 * 1024             # a chunk file is not read above this
CHUNK_ROOT = "v1"
CHUNK_NAME_DIGITS = 10                  # `v1/<epoch>/<first_n, ten digits>.jsonl`
CHUNK_SUFFIX = ".jsonl"
BRANCH_PREFIX = "parlor-exchange/"      # `parlor-exchange/<pair>/<site ID>`
FETCH_SECONDS = 60
FETCH_PACK_BYTES = 32 * 1024 * 1024
PASS_ENVELOPES = 200                    # handed in for each pass
PASS_BYTES = 4 * 1024 * 1024
CLONE_BYTES = 256 * 1024 * 1024
PUSH_EVERY_SECONDS = 5
FETCH_BUSY_SECONDS = 20                 # for FETCH_BUSY_FOR after any message
FETCH_BUSY_FOR = 5 * 60
FETCH_QUIET_SECONDS = 300
CUT_READ_SECONDS = 5                    # a running server reads the state of the key file this often


# --- Receipts and the state of the link (3.10, 3.12) ---

RECEIPT_EVERY_SECONDS = 30
RECEIPT_NOT_TAKEN = 50                  # the newest refusals that one receipt names
RECEIPT_DAILY_SECONDS = 24 * 60 * 60
UNCONFIRMED_SECONDS = 10 * 60
CLEANUP_DAYS = 14                       # confirmed envelopes older than this leave the branch
AWAY_SECONDS = 15 * 60

LINK_WORDS = ("current", "slow", "away", "held", "stopped", "cut", "pending")
LINK_REASONS = ("too_large", "force_refused", "habit_broken", "secret_blocked")
SNAPSHOT_FIELDS = ("pair", "state", "site_slug", "partner", "link", "link_reason", "rewrite_supported",
                   "last_in", "last_out", "held", "external", "outbound", "not_taken_here", "removed")
SNAPSHOT_PARTNER_FIELDS = ("site", "slug", "label")
WAITING = "waiting"                     # `outbound` of a message that has no number yet, with `why`
# The `why` of a waiting message while the secret check cannot run, beside NOT_CONFIRMED.
WAITS_FOR_FILE = "secret_files"         # a file of the settings, with `file` (its place, from 1) and `of` (how many)
WAITS_FOR_ACCESS = "access"             # the list of devices and invitations
NOT_SENT = "not_sent"                   # `outbound` of a message that stayed local, with `why`
PENDING_CONFIRM_FIELDS = ("pair", "epoch", "digits", "partner_label", "partner_slug", "revision", "kind",
                          "distrust")
CONFIRM_KINDS = ("pair", "rekey")


# --- Routes and error words (3.12, 3.13) ---

# (method, path, the lowest role).
ROUTES = (
    ("GET", "/api/exchange/status", "viewer"),
    ("POST", "/api/exchange/confirm", "owner"),
    ("POST", "/api/exchange/cut", "owner"),
    ("POST", "/api/exchange/purge-external", "owner"),
    ("POST", "/api/exchange/hold", "owner"),
    ("POST", "/api/exchange/delete", "operator"),
    ("GET", "/api/exchange/members", "viewer"),
    ("POST", "/api/exchange/asks", "owner"),
    ("GET", "/api/exchange/settings", "owner"),
    ("POST", "/api/exchange/settings", "owner"),
)
ERRORS = {
    "exchange_not_owner": 403,
    "no_exchange": 404,
    "stale_revision": 409,
    "exchange_state": 409,
    "exchange_cut": 409,
    "handle_taken": 409,
    "no_free_place": 409,
    "invalid_setting": 422,
    "not_own_message": 422,
    "exchange_unavailable": 503,
}
